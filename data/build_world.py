"""Build STL Drive's versioned static vector and elevation tiles."""
import argparse
import csv
import gzip
import hashlib
import heapq
import json
import math
import os
import shutil
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import numpy as np
import osmium
import pyogrio
import rasterio
import shapely
from PIL import Image
from pyproj import Transformer
from pyproj.exceptions import ProjError
from rasterio.warp import Resampling, reproject
from shapely.errors import GEOSException
from shapely.geometry import box, shape
from shapely.ops import transform
from shapely.strtree import STRtree

if __package__:
    from . import surface, transport
else:
    import surface
    import transport

SIZE = 500
IMAGE_PIXELS = 512
IMAGE_BLOCK = 6
CORE_IMAGE_PIXELS = 833
CORE_IMAGE_BLOCK = 4
DETAIL_PIXELS = 3333
DETAIL_IMAGERY = ("https://stateimagery.msdis.missouri.edu/arcgis/rest/services/"
                  "Missouri_6inch_Statewide_2023_2024_Dynamic/ImageServer/exportImage")
IMAGERY = "https://imagery.nationalmap.gov/arcgis/rest/services/USGSNAIPPlus/ImageServer/exportImage"
STEP = 25
SIDE = SIZE // STEP
CRS = "EPSG:26915"
PROJECT = Transformer.from_crs("EPSG:4326", CRS, always_xy=True)
SPAWNS = [
    ("Hudson Ave", -90.3720, 38.6087),
    ("Downtown", -90.1929, 38.6272),
]
# Preserve the tile grid when spawn locations change.
ORIGIN = tuple(round(v) for v in PROJECT.transform(-90.3754, 38.6088))
OSM = "https://download.geofabrik.de/north-america/us/missouri-latest.osm.pbf"
COUNTIES = "https://www2.census.gov/geo/tiger/TIGER2025/COUNTY/tl_2025_us_county.zip"
MICROSOFT = "https://bfppub.blob.core.windows.net/%24web/2026-11-12/dataset-links.csv"
DEM = "https://prd-tnm.s3.amazonaws.com/StagedProducts/Elevation/1/TIFF/current/n39w091/USGS_1_n39w091.tif"
ROAD_TYPES = {
    "motorway", "trunk", "primary", "secondary", "tertiary", "unclassified",
    "residential", "living_street", "service", "road",
    "motorway_link", "trunk_link", "primary_link", "secondary_link", "tertiary_link",
}


def fetch(url, path, sources):
    if not path.exists():
        temporary = path.with_suffix(path.suffix + ".part")
        print(f"Downloading {url}", flush=True)
        request = Request(url, headers={"User-Agent": "STL-Drive snapshot builder/1.0"})
        try:
            with urlopen(request, timeout=120) as response, temporary.open("wb") as target:
                shutil.copyfileobj(response, target)
            temporary.replace(path)
        except (URLError, OSError) as error:
            raise RuntimeError(f"Could not download {url}: {error}") from error
    with path.open("rb") as source:
        sources[url] = hashlib.file_digest(source, "sha256").hexdigest()
    return path


def project(geometry):
    def local(lon, lat, *_):
        east, north = PROJECT.transform(lon, lat)
        return np.asarray(east) - ORIGIN[0], ORIGIN[1] - np.asarray(north)

    return transform(local, geometry)


def parts(geometry, kind):
    if geometry.is_empty:
        return
    if geometry.geom_type == kind:
        yield geometry
    elif hasattr(geometry, "geoms"):
        for child in geometry.geoms:
            yield from parts(child, kind)


def rings(polygon):
    return [points(ring)[:-1] for ring in [polygon.exterior, *polygon.interiors]]


def points(line):
    return [[round(x, 2), round(z, 2)] for x, z in line.coords]


def district(path):
    metadata, table = pyogrio.read_arrow(
        f"/vsizip/{path.resolve()}", columns=["GEOID"], where="GEOID IN ('29189','29510')",
        return_fids=False,
    )
    if set(table["GEOID"].to_pylist()) != {"29189", "29510"}:
        raise RuntimeError("Expected both St. Louis County and St. Louis City")
    to_wgs84 = Transformer.from_crs(metadata["crs"], "EPSG:4326", always_xy=True)
    geometries = table[metadata["geometry_name"] or "wkb_geometry"].to_pylist()
    return shapely.union_all([
        shapely.make_valid(project(transform(to_wgs84.transform, shapely.from_wkb(wkb))))
        for wkb in geometries
    ])


def tiles_for(bounds, margin=0):
    x0, z0, x1, z1 = bounds
    for z in range(math.floor((z0 - margin) / SIZE), math.floor((z1 + margin) / SIZE) + 1):
        for x in range(math.floor((x0 - margin) / SIZE), math.floor((x1 + margin) / SIZE) + 1):
            yield x, z


def extent(key):
    x, z = key
    return box(x * SIZE, z * SIZE, (x + 1) * SIZE, (z + 1) * SIZE)


def place_style(tags):
    if tags.get("landuse") == "quarry":
        return "quarry", True
    if tags.get("natural") in ("water", "bay", "wetland") or tags.get("waterway") == "riverbank":
        return "water", True
    if tags.get("leisure") in ("park", "nature_reserve", "garden", "stadium", "golf_course"):
        return "park", True
    if tags.get("amenity") in ("school", "college", "university"):
        return "school", True
    if tags.get("amenity") == "place_of_worship":
        return "church", True
    if tags.get("shop") in ("supermarket", "department_store", "mall", "wholesale"):
        return "store", True
    if any(tags.get(key) for key in ("amenity", "shop", "tourism", "historic", "leisure")):
        return "poi", tags.get("tourism") in ("attraction", "museum", "zoo") or tags.get("historic") == "monument"
    return None


def hudson_spawn(point, roads):
    graph = defaultdict(list)
    destinations = set()
    closest = None
    for name, line in roads:
        vertices = [tuple(vertex) for vertex in points(line)]
        if name in ("manchester road", "manchester rd"):
            destinations.update(vertices)
        on_hudson = name in ("hudson avenue", "hudson ave")
        for a, b in zip(vertices, vertices[1:]):
            length = math.dist(a, b)
            if length < 0.01:
                continue
            graph[a].append((b, length))
            graph[b].append((a, length))
            if on_hudson:
                fraction = ((point.x - a[0]) * (b[0] - a[0]) + (point.y - a[1]) * (b[1] - a[1])) / length**2
                offset = min(1, max(0, fraction))
                x = a[0] + (b[0] - a[0]) * offset
                z = a[1] + (b[1] - a[1]) * offset
                distance = math.hypot(point.x - x, point.y - z)
                if closest is None or distance < closest[0]:
                    closest = distance, x, z, a, b, offset * length, (1 - offset) * length

    if closest is None or not destinations:
        raise RuntimeError("Cannot locate Hudson Avenue and Manchester Road for the primary spawn")

    # Hudson and Manchester can run parallel. Route through shared OSM road
    # vertices so whichever end is geometrically closer does not decide the heading.
    _, x, z, a, b, to_a, to_b = closest
    costs = {vertex: 0 for vertex in destinations}
    queue = [(0, vertex) for vertex in sorted(destinations)]
    heapq.heapify(queue)
    while queue:
        cost, vertex = heapq.heappop(queue)
        if cost != costs[vertex]:
            continue
        for neighbor, length in graph[vertex]:
            attempt = cost + length
            if attempt < costs.get(neighbor, math.inf):
                costs[neighbor] = attempt
                heapq.heappush(queue, (attempt, neighbor))

    if a not in costs and b not in costs:
        raise RuntimeError("No driveable route from the Hudson Avenue spawn to Manchester Road")
    sign = 1 if to_b + costs.get(b, math.inf) <= to_a + costs.get(a, math.inf) else -1
    return shapely.Point(x, z), math.atan2(sign * (b[0] - a[0]), sign * (b[1] - a[1]))


def aerial_url(i, j, block=None, resolution=None):
    block = IMAGE_BLOCK if block is None else block
    resolution = IMAGE_PIXELS if resolution is None else resolution
    left = ORIGIN[0] + i * SIZE
    top = ORIGIN[1] - j * SIZE
    side = block * SIZE
    pixels = block * resolution
    return IMAGERY + "?" + urlencode({
        "bbox": f"{left},{top - side},{left + side},{top}",
        "bboxSR": 26915, "imageSR": 26915, "size": f"{pixels},{pixels}",
        "format": "png", "renderingRule": '{"rasterFunction":"NaturalColor"}',
        "interpolation": "RSP_BilinearInterpolation", "f": "image",
    })


class AerialBlockError(Exception):
    """An aerial export could not be fetched or decoded after retries."""


def imagery_block(i, j, keys, cache, block, resolution):
    url = aerial_url(i, j, block, resolution)
    cache_key = hashlib.sha256(url.encode()).hexdigest()[:20]
    path = cache / f"naip-{cache_key}.png"
    hashes = {}
    for attempt in range(4):
        try:
            fetch(url, path, hashes)
            with Image.open(path) as source:
                pixels = block * resolution
                if source.size != (pixels, pixels):
                    raise ValueError(f"unexpected image dimensions {source.size}")
                image = source.convert("RGB")
                if not image.getbbox():
                    raise ValueError("empty aerial image")
            break
        except (OSError, RuntimeError, ValueError) as error:
            path.unlink(missing_ok=True)
            if attempt == 3:
                raise AerialBlockError(f"Could not cache aerial imagery for block {i},{j}: {error}") from error
            cause = error.__cause__
            retry_after = cause.headers.get("Retry-After", "") if isinstance(cause, HTTPError) else ""
            time.sleep(int(retry_after) if retry_after.isdigit() else 2 ** (attempt + 1))

    delta = 0
    for x, z in keys:
        left, top = (x - i) * resolution, (z - j) * resolution
        tile = image.crop((left, top, left + resolution, top + resolution))
        target = cache / f"naip-{cache_key}-{x}_{z}.webp"
        tile.save(target, quality=84, method=3)
        if resolution > IMAGE_PIXELS:
            baseline = BytesIO()
            tile.resize((IMAGE_PIXELS, IMAGE_PIXELS), Image.Resampling.LANCZOS).save(baseline, format="WEBP", quality=84, method=3)
            delta += target.stat().st_size - baseline.tell()
    return hashes, cache_key, keys, delta


def build_imagery(tiles, cache, sources, high_resolution=()):
    blocks = defaultdict(list)
    for x, z in sorted(tiles):
        core = (x, z) in high_resolution
        block, pixels = (CORE_IMAGE_BLOCK, CORE_IMAGE_PIXELS) if core else (IMAGE_BLOCK, IMAGE_PIXELS)
        blocks[x // block * block, z // block * block, block, pixels].append((x, z))
    print(f"Fetching or restoring {len(blocks)} USGS aerial image blocks", flush=True)
    images = {}
    skipped = 0
    core_delta = 0
    with ThreadPoolExecutor(max_workers=4) as executor:
        jobs = [executor.submit(imagery_block, i, j, keys, cache, block, pixels)
                for (i, j, block, pixels), keys in blocks.items()]
        for job in as_completed(jobs):
            try:
                hashes, cache_key, keys, delta = job.result()
            except AerialBlockError as error:
                skipped += 1
                print(f"Warning: {error}; affected tiles will use vertex-colored ground", file=sys.stderr, flush=True)
                continue
            core_delta += delta
            sources.update(hashes)
            for x, z in keys:
                images[x, z] = cache / f"naip-{cache_key}-{x}_{z}.webp"
    if skipped:
        print(f"Warning: skipped {skipped} of {len(blocks)} aerial blocks", file=sys.stderr, flush=True)
    return images, skipped, core_delta


def detail_imagery(i, j, cache):
    left = ORIGIN[0] + i * SIZE
    top = ORIGIN[1] - j * SIZE
    url = DETAIL_IMAGERY + "?" + urlencode({
        "bbox": f"{left},{top - SIZE},{left + SIZE},{top}",
        "bboxSR": 26915, "imageSR": 26915, "size": f"{DETAIL_PIXELS},{DETAIL_PIXELS}",
        "format": "jpg", "compressionQuality": 95, "bandIds": "0,1,2", "f": "image",
    })
    name = hashlib.sha256(url.encode()).hexdigest()[:20]
    path = cache / f"msdis-{name}.jpg"
    hashes = {}
    for attempt in range(3):
        try:
            fetch(url, path, hashes)
            with Image.open(path) as source:
                image = source.convert("RGB")
                if image.size != (DETAIL_PIXELS, DETAIL_PIXELS) or not image.getbbox():
                    raise ValueError("empty or unexpectedly sized MSDIS export")
            detail = cache / f"msdis-{name}-{DETAIL_PIXELS}.webp"
            base = cache / f"msdis-{name}-{CORE_IMAGE_PIXELS}.webp"
            image.save(detail, quality=81, method=3)
            image.resize((CORE_IMAGE_PIXELS, CORE_IMAGE_PIXELS), Image.Resampling.LANCZOS).save(base, quality=84, method=3)
            return (i, j), (base, detail), hashes
        except (OSError, RuntimeError, ValueError) as error:
            path.unlink(missing_ok=True)
            if attempt == 2:
                raise AerialBlockError(f"Missouri detail unavailable for tile {i},{j}: {error}") from error
            cause = error.__cause__
            wait = cause.headers.get("Retry-After", "") if isinstance(cause, HTTPError) else ""
            time.sleep(int(wait) if wait.isdigit() else 2 ** (attempt + 1))


def build_detail(core, cache, sources):
    images = {}
    skipped = 0
    with ThreadPoolExecutor(max_workers=3) as executor:
        jobs = [executor.submit(detail_imagery, i, j, cache) for i, j in sorted(core)]
        for job in as_completed(jobs):
            try:
                key, pair, hashes = job.result()
                images[key] = pair
                sources.update(hashes)
            except AerialBlockError as error:
                skipped += 1
                print(f"Warning: {error}. Keeping the NAIP base.", file=sys.stderr, flush=True)
    return images, skipped


def payload_stats(sizes):
    if not sizes:
        return {"median": 0, "p90": 0}
    return {"median": int(np.median(sizes)), "p90": int(np.percentile(sizes, 90))}


class MapData(osmium.SimpleHandler):
    def __init__(self, boundary, tiles):
        super().__init__()
        self.boundary = boundary
        shapely.prepare(boundary)
        self.tiles = tiles
        self.buildings = []
        self.spawn_roads = []
        self.power_nodes = {}
        self.power_lines = []
        self.primary_spawn = project(shapely.Point(*SPAWNS[0][1:]))
        self.skipped_osm_areas = 0
        self.skipped_osm_ways = 0
        self.wkb = osmium.geom.WKBFactory()

    def add(self, key, geometry, layer, record, margin=0):
        for tile in tiles_for(geometry.bounds, margin):
            if tile in self.tiles and geometry.intersects(self.tiles[tile]["extent"].buffer(margin, cap_style="square", join_style="mitre")):
                self.tiles[tile][layer].append([key, *record])

    def add_place(self, identifier, name, style, point):
        key = math.floor(point.x / SIZE), math.floor(point.y / SIZE)
        if key in self.tiles and self.boundary.covers(point):
            kind, large = style
            self.tiles[key]["places"].append([
                identifier, name, kind, large, round(point.x, 2), round(point.y, 2),
            ])

    def node(self, node):
        name = node.tags.get("name")
        tree = node.tags.get("natural") == "tree"
        power = node.tags.get("power")
        if not (name or tree or power in ("tower", "pole")) or not node.location.valid():
            return
        if power in ("tower", "pole"):
            point = project(shapely.Point(node.location.lon, node.location.lat))
            if self.boundary.covers(point):
                default = 23 if power == "tower" else 10
                tag = node.tags.get("height", "")
                try:
                    length = float(tag.removesuffix("m").strip())
                except ValueError:
                    length = default
                self.power_nodes[node.id] = point.x, point.y, power, round(max(4, min(100, length)), 2)
        if tree:
            point = project(shapely.Point(node.location.lon, node.location.lat))
            key = math.floor(point.x / SIZE), math.floor(point.y / SIZE)
            if key in self.tiles and self.boundary.covers(point):
                self.tiles[key].setdefault("osm_trees", []).append([round(point.x, 2), round(point.y, 2), 9, 2.7])
        if not name:
            return
        style = place_style(node.tags)
        if style:
            point = project(shapely.Point(node.location.lon, node.location.lat))
            self.add_place(f"n{node.id}", name, style, point)

    def way(self, way):
        if way.tags.get("power") == "line":
            self.power_lines.append([node.ref for node in way.nodes])
        kind = way.tags.get("highway")
        if kind not in ROAD_TYPES or way.tags.get("area") == "yes" or way.tags.get("tunnel") not in transport.TRUE_NEGATIVE:
            return
        try:
            geometry = project(shapely.from_wkb(self.wkb.create_linestring(way)))
        except (osmium.InvalidLocationError, RuntimeError, GEOSException, ProjError):
            self.skipped_osm_ways += 1
            return
        if not self.boundary.intersects(geometry):
            return
        tags = {k: way.tags[k] for k in (
            "maxspeed", "maxspeed:forward", "maxspeed:backward", "width", "lanes", "name",
            "bridge", "layer", "tunnel", "ref",
        ) if k in way.tags}
        for index, line in enumerate(parts(geometry.intersection(self.boundary), "LineString")):
            if not line.is_empty and line.length > 0.05:
                # Restore OSM direction if GEOS reversed the clipped line.
                if geometry.project(shapely.Point(line.coords[0])) > geometry.project(shapely.Point(line.coords[-1])):
                    line = line.reverse()
                self.add(f"r{way.id}:{index}", line, "roads", [kind, tags, points(line)], 26)
                if line.distance(self.primary_spawn) < 3000 and way.tags.get("access") not in ("no", "private"):
                    street = tags.get("name", "").lower().replace(".", "")
                    self.spawn_roads.append((street, line))

    def area(self, area):
        tags = area.tags
        building = tags.get("building") not in (None, "no")
        zone = (
            3 if tags.get("natural") == "water" or tags.get("waterway") == "riverbank" or tags.get("landuse") == "reservoir"
            else 2 if tags.get("natural") == "wood" or tags.get("landuse") == "forest"
            else 1 if tags.get("leisure") in ("park", "pitch", "golf_course") or tags.get("landuse") in ("grass", "meadow", "recreation_ground")
            else 0
        )
        name = tags.get("name")
        style = place_style(tags) if name else None
        if not building and not zone and not style:
            return
        try:
            geometry = project(shapely.from_wkb(self.wkb.create_multipolygon(area)))
            if not self.boundary.intersects(geometry):
                return
            geometry = shapely.make_valid(geometry)
        except (osmium.InvalidLocationError, RuntimeError, GEOSException, ProjError):
            self.skipped_osm_areas += 1
            return
        polygons = list(parts(geometry, "Polygon"))
        if style and polygons:
            self.add_place(f"a{area.id}", name, style, max(polygons, key=lambda polygon: polygon.area).representative_point())
        for index, polygon in enumerate(polygons):
            if building:
                self.buildings.append(polygon)
                height = {k: tags[k] for k in ("height", "building:levels", "building", "building:material", "shop", "amenity") if k in tags}
                self.add(f"o{area.id}:{index}", polygon, "buildings", ["osm", height, rings(polygon)])
            if zone:
                for tile in tiles_for(polygon.bounds):
                    if tile in self.tiles and polygon.intersects(self.tiles[tile]["extent"]):
                        clipped = polygon.intersection(self.tiles[tile]["extent"])
                        for part in parts(clipped, "Polygon"):
                            self.tiles[tile]["land"].append([zone, rings(part)])


def quadkeys(bounds, zoom):
    west, south, east, north = bounds
    scale = 2 ** zoom

    def grid(lon, lat):
        return (
            math.floor((lon + 180) / 360 * scale),
            math.floor((1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * scale),
        )

    x0, y0 = grid(west, north)
    x1, y1 = grid(east, south)
    return {
        "".join(str(((x >> bit) & 1) + 2 * ((y >> bit) & 1)) for bit in reversed(range(zoom)))
        for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)
    }


def add_microsoft(map_data, cache, sources, catalog_url):
    inverse = Transformer.from_crs(CRS, "EPSG:4326", always_xy=True)
    left, top, right, bottom = map_data.boundary.bounds
    bounds = inverse.transform_bounds(left + ORIGIN[0], ORIGIN[1] - bottom,
                                      right + ORIGIN[0], ORIGIN[1] - top)
    keys = quadkeys(bounds, 9)
    catalog_id = hashlib.sha256(catalog_url.encode()).hexdigest()[:12]
    catalog = fetch(catalog_url, cache / f"dataset-links-{catalog_id}.csv", sources)
    tree = STRtree(map_data.buildings)
    used = 0
    namespaces = set()
    with catalog.open(encoding="utf-8-sig", newline="") as source:
        for row in csv.DictReader(source):
            key = row["QuadKey"].zfill(9)
            if key not in keys:
                continue
            location = row["Location"]
            # Country shards for the same quadkey may coexist.
            shard = hashlib.sha256(row["Url"].encode()).hexdigest()[:12]
            if shard in namespaces:
                continue
            namespaces.add(shard)
            path = fetch(row["Url"], cache / f"microsoft-{location}-{key}-{shard}.geojsonl.gz", sources)
            with gzip.open(path, "rt", encoding="utf-8") as records:
                for index, record in enumerate(records):
                    feature = json.loads(record)
                    geom = shape(feature["geometry"])
                    x0, y0, x1, y1 = geom.bounds
                    if x1 < bounds[0] or x0 > bounds[2] or y1 < bounds[1] or y0 > bounds[3]:
                        continue
                    for number, polygon in enumerate(parts(shapely.make_valid(project(geom)), "Polygon")):
                        if not polygon.intersects(map_data.boundary):
                            continue
                        # Positive footprint overlap represents an existing OSM building.
                        if any(polygon.intersection(map_data.buildings[i]).area > 0
                               for i in tree.query(polygon, predicate="intersects")):
                            continue
                        height = (feature.get("properties") or {}).get("height")
                        tags = {"height": height} if isinstance(height, (int, float)) and height > 0 else {}
                        map_data.add(f"m{shard}:{index}:{number}", polygon, "buildings", ["microsoft", tags, rings(polygon)])
                        used += 1
    if not namespaces:
        raise RuntimeError("Microsoft catalog returned no shards for the coverage area")
    return used


def elevation(path, tiles):
    x0 = min(x for x, _ in tiles) * SIDE
    z0 = min(z for _, z in tiles) * SIDE
    x1 = (max(x for x, _ in tiles) + 1) * SIDE
    z1 = (max(z for _, z in tiles) + 1) * SIDE
    # Pixel centers are the shared grid vertices in the game.
    affine = rasterio.Affine(STEP, 0, ORIGIN[0] + (x0 - 0.5) * STEP,
                             0, -STEP, ORIGIN[1] - (z0 - 0.5) * STEP)
    result = np.full((z1 - z0 + 1, x1 - x0 + 1), np.nan, dtype=np.float32)
    with rasterio.open(path) as dataset:
        reproject(rasterio.band(dataset, 1), result, dst_crs=CRS, dst_transform=affine,
                  dst_nodata=np.nan, resampling=Resampling.bilinear)
    def height(x, z):
        col, row = x / STEP - x0, z / STEP - z0
        i, j = math.floor(col), math.floor(row)
        if not (0 <= i < result.shape[1] - 1 and 0 <= j < result.shape[0] - 1):
            return None
        u, v = col - i, row - j
        a, b, c, d = (result[j, i], result[j, i + 1], result[j + 1, i], result[j + 1, i + 1])
        return a + u * (b - a) + v * (c - a) if u + v <= 1 else d + (1-u) * (c-d) + (1-v) * (b-d)

    foundations = {}
    for (x, z), tile in tiles.items():
        col, row = x * SIDE - x0, z * SIDE - z0
        samples = result[row:row + SIDE + 1, col:col + SIDE + 1]
        if not np.isfinite(samples).all():
            raise RuntimeError(f"DEM is missing samples for tile {x},{z}")
        tile["heights"] = np.rint(samples * 100).astype(np.int32).ravel().tolist()
        for building in tile["buildings"]:
            key, _, _, footprint = building
            if key not in foundations:
                samples = [height(*point) for point in footprint[0]]
                valid = [value for value in samples if value is not None and np.isfinite(value)]
                foundations[key] = round(float(min(valid) if valid else height(x * SIZE + SIZE / 2, z * SIZE + SIZE / 2)), 2)
            building.append(foundations[key])
    return height


def write_json(path, obj):
    path.write_text(json.dumps(obj, separators=(",", ":"), allow_nan=False) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path(".data-cache"))
    parser.add_argument("--out", type=Path, default=Path("public/world"))
    parser.add_argument("--microsoft-catalog", default=MICROSOFT)
    parser.add_argument("--lidar-radius-km", type=float, default=surface.CORE_METERS / 1000,
                        help="lidar search radius around Rock Hill (0 disables it)")
    parser.add_argument("--lidar-directory", type=Path, help="use previously downloaded LAS/LAZ files")
    args = parser.parse_args()
    if not math.isfinite(args.lidar_radius_km) or args.lidar_radius_km < 0:
        parser.error("--lidar-radius-km must be finite and nonnegative")
    args.cache.mkdir(parents=True, exist_ok=True)
    sources = {}
    boundary = district(fetch(COUNTIES, args.cache / "counties.zip", sources))
    tiles = {
        key: {"extent": extent(key), "roads": [], "buildings": [], "land": [], "places": []}
        for key in tiles_for(boundary.bounds) if boundary.intersects(extent(key))
    }
    world = MapData(boundary, tiles)
    world.apply_file(str(fetch(OSM, args.cache / "missouri.osm.pbf", sources)), locations=True)
    if world.skipped_osm_areas or world.skipped_osm_ways:
        print(
            f"Warning: skipped {world.skipped_osm_areas} malformed OSM areas and "
            f"{world.skipped_osm_ways} malformed OSM road ways while parsing the extract",
            file=sys.stderr,
            flush=True,
        )
    if not world.buildings or not any(tile["roads"] for tile in tiles.values()):
        raise RuntimeError("OSM extract is missing roads or buildings in the coverage area")
    spawns = []
    for name, lon, lat in SPAWNS:
        point = project(shapely.Point(lon, lat))
        heading = None
        if name == "Hudson Ave":
            point, heading = hudson_spawn(point, world.spawn_roads)
        if (math.floor(point.x / SIZE), math.floor(point.y / SIZE)) not in tiles:
            raise RuntimeError(f"Missing spawn tile for {name}")
        spawn = {"name": name, "x": point.x, "z": point.y}
        if heading is not None:
            spawn["heading"] = heading
        spawns.append(spawn)
    microsoft_count = add_microsoft(world, args.cache, sources, args.microsoft_catalog)
    height = elevation(fetch(DEM, args.cache / "n39w091.tif", sources), tiles)
    decks = transport.profiles(tiles, height, lambda kind, tags: 2 * (surface.road_buffer(kind, tags) - 1), SIZE)
    poles, spans = transport.power_records(tiles, world.power_nodes, world.power_lines, height, SIZE)
    core = {key for key, tile in tiles.items() if world.primary_spawn.distance(tile["extent"].centroid) <= surface.CORE_METERS}
    lidar_keys = {key for key, tile in tiles.items()
                  if args.lidar_radius_km and world.primary_spawn.distance(tile["extent"]) <= args.lidar_radius_km * 1000}
    rasters = {}
    if lidar_keys:
        ept = None
        if args.lidar_directory:
            paths = sorted(path for path in args.lidar_directory.rglob("*") if path.suffix.lower() in (".las", ".laz"))
            if not paths:
                parser.error("--lidar-directory contains no LAS or LAZ files")
            for path in paths:
                with path.open("rb") as source:
                    sources[f"local-lidar:{path.relative_to(args.lidar_directory)}"] = hashlib.file_digest(source, "sha256").hexdigest()
        else:
            left = ORIGIN[0] + min(i for i, _ in lidar_keys) * SIZE
            right = ORIGIN[0] + (max(i for i, _ in lidar_keys) + 1) * SIZE
            bottom = ORIGIN[1] - (max(j for _, j in lidar_keys) + 1) * SIZE
            top = ORIGIN[1] - min(j for _, j in lidar_keys) * SIZE
            source = os.environ.get("GATEWAY_LIDAR_SOURCE", "ept")
            bounds = left, bottom, right, top
            if source == "ept":
                paths, ept = surface.cached_ept(bounds, CRS, args.cache, sources, fetch)
            elif source == "rockyweb":
                inverse = Transformer.from_crs(CRS, "EPSG:4326", always_xy=True)
                paths = surface.cached_products(inverse.transform_bounds(*bounds), args.cache, sources, fetch)
            else:
                parser.error("GATEWAY_LIDAR_SOURCE must be ept or rockyweb")
        rasters = surface.read_surface(paths, lidar_keys, SIZE, ORIGIN, CRS, ept=ept)
    lidar_tiles = len(rasters)
    images, skipped_aerial_blocks, core_imagery_delta = build_imagery(tiles, args.cache, sources, core)
    visual = surface.enrich_visuals(tiles, rasters, images, core, SIZE, STEP)
    detail, skipped_detail = build_detail(core, args.cache, sources)
    base_images = {**images, **{key: pair[0] for key, pair in detail.items()}}
    builder = hashlib.sha256(Path(__file__).read_bytes() + Path(surface.__file__).read_bytes() +
                             Path(transport.__file__).read_bytes()).hexdigest()
    provenance = {"builder": builder, "sha256": sources, "lidar_radius_km": args.lidar_radius_km}
    snapshot = hashlib.sha256(json.dumps(provenance, sort_keys=True).encode()).hexdigest()[:16]
    directory = args.out / snapshot
    directory.mkdir(parents=True, exist_ok=True)
    for (x, z), tile in tiles.items():
        tile.pop("extent")
        write_json(directory / f"{x}_{z}.json", tile)
        if (x, z) in base_images:
            shutil.copyfile(base_images[x, z], directory / f"{x}_{z}.webp")
        if (x, z) in detail:
            shutil.copyfile(detail[x, z][1], directory / f"{x}_{z}-detail.webp")
    payload = {
        "tile_json_bytes": payload_stats([path.stat().st_size for path in directory.glob("*.json")]),
        "base_webp_bytes": payload_stats([path.stat().st_size for path in base_images.values()]),
        "detail_webp_bytes": payload_stats([pair[1].stat().st_size for pair in detail.values()]),
    }
    detail_bytes = sum(pair[1].stat().st_size for pair in detail.values())
    write_json(args.out / "sources.json", {
        "snapshot": snapshot, **provenance,
        "skipped_osm_areas": world.skipped_osm_areas,
        "skipped_osm_ways": world.skipped_osm_ways,
        "skipped_aerial_blocks": skipped_aerial_blocks,
        "lidar_tiles": lidar_tiles,
        "elevated_ways": decks, "power_supports": poles, "power_spans": spans,
        "core_imagery_pixels": CORE_IMAGE_PIXELS,
        "core_imagery_tiles": len(core & base_images.keys()),
        "detail_imagery_pixels": DETAIL_PIXELS, "detail_imagery_tiles": len(detail),
        "detail_imagery_skipped": skipped_detail, "detail_imagery_bytes": detail_bytes,
        **payload,
        "core_imagery_delta_bytes": core_imagery_delta,
        **visual,
        "tile_count": len(tiles),
        "tile_bytes": sum(path.stat().st_size for path in directory.iterdir() if path.suffix in (".json", ".webp")),
        "imagery_bytes": sum(path.stat().st_size for path in base_images.values()) + detail_bytes,
    })
    temporary = args.out / "index.json.tmp"
    write_json(temporary, {
        "version": 1, "snapshot": snapshot, "tileSize": SIZE, "step": STEP, "imagery": "webp", "surfaces": 1, "imageryPixels": IMAGE_PIXELS,
        "coverage": "St. Louis County and St. Louis City, Missouri (GEOIDs 29189, 29510)",
        "tiles": sorted(tiles), "spawns": spawns,
        "missingImagery": sorted(tiles.keys() - base_images.keys()),
        "highResolutionImagery": sorted(core & base_images.keys()),
        "detailImagery": sorted(detail), "detailImageryPixels": DETAIL_PIXELS,
    })
    temporary.replace(args.out / "index.json")
    total = sum(path.stat().st_size for path in directory.iterdir()) + sum(
        (args.out / name).stat().st_size for name in ("index.json", "sources.json")
    )
    print(f"Snapshot payload: {total:,} bytes ({total / 2**20:.1f} MiB) across {len(tiles):,} tiles", flush=True)
    print(f"Tile payload median/p90 bytes: {payload}; {detail_bytes:,} bytes optional native detail", flush=True)
    count = visual["core_height_counts"]
    measured = count.get("measured", 0)
    coverage = measured / max(1, sum(count.values()))
    if args.lidar_radius_km and coverage < 0.90:
        print(f"Warning: core measured height coverage {coverage:.1%} is below the 90% target",
              file=sys.stderr, flush=True)
    print(f"Visual coverage: {measured:,}/{sum(count.values()):,} core roofs measured ({coverage:.1%}); "
          f"{visual['trees']:,} trees; core imagery adds {core_imagery_delta:,} bytes over 512 px", flush=True)
    print(f"{snapshot}: {len(tiles)} tiles, {len(world.buildings)} OSM and {microsoft_count} Microsoft footprint polygons")


if __name__ == "__main__":
    main()
