"""Build STL Drive's versioned static vector and elevation tiles."""
import argparse
import csv
import gzip
import hashlib
import json
import math
import shutil
import sys
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen

import numpy as np
import osmium
import pyogrio
import rasterio
import shapely
from pyproj import Transformer
from pyproj.exceptions import ProjError
from rasterio.warp import Resampling, reproject
from shapely.errors import GEOSException
from shapely.geometry import box, shape
from shapely.ops import transform
from shapely.strtree import STRtree

SIZE = 500
STEP = 25
SIDE = SIZE // STEP
CRS = "EPSG:26915"
PROJECT = Transformer.from_crs("EPSG:4326", CRS, always_xy=True)
SPAWNS = [
    ("Hudson Ave", -90.3754, 38.6088),
    ("Downtown", -90.1929, 38.6272),
]
ORIGIN = tuple(round(v) for v in PROJECT.transform(*SPAWNS[0][1:]))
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


class MapData(osmium.SimpleHandler):
    def __init__(self, boundary, tiles):
        super().__init__()
        self.boundary = boundary
        shapely.prepare(boundary)
        self.tiles = tiles
        self.buildings = []
        self.skipped_osm_areas = 0
        self.skipped_osm_ways = 0
        self.wkb = osmium.geom.WKBFactory()

    def add(self, key, geometry, layer, record, margin=0):
        for tile in tiles_for(geometry.bounds, margin):
            if tile in self.tiles and geometry.intersects(self.tiles[tile]["extent"].buffer(margin, cap_style="square", join_style="mitre")):
                self.tiles[tile][layer].append([key, *record])

    def way(self, way):
        kind = way.tags.get("highway")
        if kind not in ROAD_TYPES or way.tags.get("area") == "yes" or way.tags.get("tunnel") not in (None, "no"):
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
        ) if k in way.tags}
        for index, line in enumerate(parts(geometry.intersection(self.boundary), "LineString")):
            if not line.is_empty and line.length > 0.05:
                # Restore OSM direction if GEOS reversed the clipped line.
                if geometry.project(shapely.Point(line.coords[0])) > geometry.project(shapely.Point(line.coords[-1])):
                    line = line.reverse()
                self.add(f"r{way.id}:{index}", line, "roads", [kind, tags, points(line)], 26)

    def area(self, area):
        tags = area.tags
        building = tags.get("building") not in (None, "no")
        zone = (
            3 if tags.get("natural") == "water" or tags.get("waterway") == "riverbank" or tags.get("landuse") == "reservoir"
            else 2 if tags.get("natural") == "wood" or tags.get("landuse") == "forest"
            else 1 if tags.get("leisure") in ("park", "pitch", "golf_course") or tags.get("landuse") in ("grass", "meadow", "recreation_ground")
            else 0
        )
        if not building and not zone:
            return
        try:
            geometry = project(shapely.from_wkb(self.wkb.create_multipolygon(area)))
            if not self.boundary.intersects(geometry):
                return
            geometry = shapely.make_valid(geometry)
        except (osmium.InvalidLocationError, RuntimeError, GEOSException, ProjError):
            self.skipped_osm_areas += 1
            return
        for index, polygon in enumerate(parts(geometry, "Polygon")):
            if building:
                self.buildings.append(polygon)
                height = {k: tags[k] for k in ("height", "building:levels") if k in tags}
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


def write_json(path, obj):
    path.write_text(json.dumps(obj, separators=(",", ":"), allow_nan=False) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path(".data-cache"))
    parser.add_argument("--out", type=Path, default=Path("public/world"))
    parser.add_argument("--microsoft-catalog", default=MICROSOFT)
    args = parser.parse_args()
    args.cache.mkdir(parents=True, exist_ok=True)
    sources = {}
    boundary = district(fetch(COUNTIES, args.cache / "counties.zip", sources))
    tiles = {
        key: {"extent": extent(key), "roads": [], "buildings": [], "land": []}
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
    microsoft_count = add_microsoft(world, args.cache, sources, args.microsoft_catalog)
    elevation(fetch(DEM, args.cache / "n39w091.tif", sources), tiles)
    builder = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    provenance = {"builder": builder, "sha256": sources}
    snapshot = hashlib.sha256(json.dumps(provenance, sort_keys=True).encode()).hexdigest()[:16]
    directory = args.out / snapshot
    directory.mkdir(parents=True, exist_ok=True)
    for (x, z), tile in tiles.items():
        tile.pop("extent")
        write_json(directory / f"{x}_{z}.json", tile)
    spawns = []
    for name, lon, lat in SPAWNS:
        point = project(shapely.Point(lon, lat))
        if (math.floor(point.x / SIZE), math.floor(point.y / SIZE)) not in tiles:
            raise RuntimeError(f"Missing spawn tile for {name}")
        spawns.append({"name": name, "x": point.x, "z": point.y})
    write_json(args.out / "sources.json", {
        "snapshot": snapshot, **provenance,
        "skipped_osm_areas": world.skipped_osm_areas,
        "skipped_osm_ways": world.skipped_osm_ways,
    })
    temporary = args.out / "index.json.tmp"
    write_json(temporary, {
        "version": 1, "snapshot": snapshot, "tileSize": SIZE, "step": STEP,
        "coverage": "St. Louis County and St. Louis City, Missouri (GEOIDs 29189, 29510)",
        "tiles": sorted(tiles), "spawns": spawns,
    })
    temporary.replace(args.out / "index.json")
    print(f"{snapshot}: {len(tiles)} tiles, {len(world.buildings)} OSM and {microsoft_count} Microsoft footprint polygons")


if __name__ == "__main__":
    main()
