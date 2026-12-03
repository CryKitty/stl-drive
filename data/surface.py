"""Visual measurements from 3DEP first returns and National Map aerial pixels."""
import gzip
import hashlib
import json
import math
import re
from collections import Counter
from urllib.parse import urlencode, urlparse

import laspy
import numpy as np
from PIL import Image
from pyproj import CRS, Transformer
from rasterio.features import rasterize
from rasterio.transform import Affine
from scipy.ndimage import maximum_filter, uniform_filter
from shapely import contains_xy
from shapely.geometry import LineString, Polygon

TNM = "https://tnmaccess.nationalmap.gov/api/v1/products"
EPT_PROJECT = "USGS_LPC_MO_StLouis_2017_LAS_2018"
EPT_URL = f"https://usgs-lidar-public.s3.us-west-2.amazonaws.com/{EPT_PROJECT}"
CELL_METERS = 1
CORE_METERS = 4800


def measured_building_height(surface, ground, minimum_coverage=0.35):
    """Estimate roof height using P90 of interior first returns above the DEM."""
    above = np.asarray(surface, dtype=float) - ground
    valid = above[np.isfinite(above) & (above >= -2) & (above <= 320)]
    if len(valid) < max(6, math.ceil(above.size * minimum_coverage)):
        return None
    height = float(np.percentile(valid, 90))
    # Require most samples to be above ground so a tree next to a missing roof
    # cannot on its own create a measured building height.
    if height < 2.2 or np.median(valid) < 1.8:
        return None
    return round(height, 2)


def cached_products(bounds, cache, sources, fetch):
    offset = 0
    page_size = 100
    urls = set()
    while True:
        params = {
            "datasets": "Lidar Point Cloud (LPC)", "prodFormats": "LAZ,LAS",
            "bbox": ",".join(f"{coord:.7f}" for coord in bounds), "max": page_size,
            "offset": offset, "outputFormat": "JSON",
        }
        url = f"{TNM}?{urlencode(params)}"
        name = f"lpc-catalog-{hashlib.sha256(url.encode()).hexdigest()[:20]}.json"
        catalog = json.loads(fetch(url, cache / name, sources).read_text())
        items = catalog.get("items")
        if not isinstance(items, list) or catalog.get("errors"):
            raise RuntimeError(f"Invalid USGS lidar catalog response: {catalog.get('errors')}")
        for product in items:
            download = product.get("downloadURL") or ""
            if urlparse(download).path.lower().endswith((".laz", ".las")):
                urls.add(download)
        offset += len(items)
        if not items or offset >= int(catalog.get("total", offset)):
            break
    if not urls:
        raise RuntimeError("USGS lidar catalog has no LAS/LAZ products covering the requested area")
    for url in sorted(urls):
        suffix = urlparse(url).path.rsplit(".", 1)[-1].lower()
        name = f"lpc-{hashlib.sha256(url.encode()).hexdigest()[:20]}.{suffix}"
        yield fetch(url, cache / name, sources)


def ept_nodes(bounds, bbox, hierarchy):
    """Return all positive-count nodes overlapping the horizontal query."""
    root = "0-0-0-0"
    pages = [root]
    visited = set()
    nodes = {}
    while pages:
        page = pages.pop()
        if page in visited:
            raise RuntimeError(f"Repeated EPT hierarchy page {page}")
        visited.add(page)
        for key, count in hierarchy(page).items():
            depth, x, y, _ = map(int, key.split("-"))
            width = (bounds[3] - bounds[0]) / 2 ** depth
            height = (bounds[4] - bounds[1]) / 2 ** depth
            left, bottom = bounds[0] + x * width, bounds[1] + y * height
            if left > bbox[2] or left + width < bbox[0] or bottom > bbox[3] or bottom + height < bbox[1]:
                continue
            if count == -1:
                pages.append(key)
            elif count > 0:
                nodes[key] = count
    return sorted(nodes, key=lambda key: tuple(map(int, key.split("-"))))


def ept_srs(metadata):
    srs = metadata["srs"]
    authority = srs.get("authority", "EPSG")
    native = CRS.from_user_input(srs.get("wkt") or f"{authority}:{srs['horizontal']}")
    horizontal = native.sub_crs_list[0] if native.is_compound else native
    vertical = srs.get("vertical")
    if vertical:
        meters = CRS.from_user_input(f"{authority}:{vertical}").axis_info[0].unit_conversion_factor
    elif len(native.axis_info) >= 3:
        meters = native.axis_info[2].unit_conversion_factor
    else:
        # This USGS EPT project uses meter elevations. A chunk with an
        # explicit vertical CRS can supply its unit when the index omits it.
        meters = None
    return horizontal, meters


def cached_ept(bounds, crs, cache, sources, fetch):
    cache = cache / EPT_PROJECT

    def get(relative):
        path = cache / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        return fetch(f"{EPT_URL}/{relative}", path, sources)

    metadata = json.loads(get("ept.json").read_text())
    dimensions = {dimension["name"] for dimension in metadata["schema"]}
    if metadata["dataType"] != "laszip" or not {"X", "Y", "Z", "ReturnNumber", "Classification"} <= dimensions:
        raise RuntimeError("The EPT project must provide LAZ with XYZ, return numbers, and classifications")
    hierarchy_type = metadata.get("hierarchyType", "json")
    if hierarchy_type not in ("gzip", "json"):
        raise RuntimeError(f"Unsupported EPT hierarchy type: {hierarchy_type}")

    def hierarchy(page):
        if hierarchy_type == "gzip":
            with gzip.open(get(f"ept-hierarchy/{page}.json.gz"), "rt") as file:
                return json.load(file)
        return json.loads(get(f"ept-hierarchy/{page}.json").read_text())

    horizontal, meters = ept_srs(metadata)
    bbox = Transformer.from_crs(crs, horizontal, always_xy=True).transform_bounds(*bounds, densify_pts=21)
    nodes = ept_nodes(metadata["bounds"], bbox, hierarchy)
    if not nodes:
        raise RuntimeError("The EPT project contains no nodes overlapping the lidar bounds")
    max_depth = max(int(key.split("-", 1)[0]) for key in nodes)
    spacing = (metadata["bounds"][3] - metadata["bounds"][0]) / (metadata["span"] * 2 ** max_depth)
    print(f"EPT Rock Hill query: {len(nodes):,} LAZ chunks, depths 0–{max_depth}, "
          f"deepest nominal spacing {spacing:.3f} in source horizontal units", flush=True)

    def paths():
        total = 0
        for key in nodes:
            path = get(f"ept-data/{key}.laz")
            total += path.stat().st_size
            yield path
        print(f"EPT Rock Hill payload: {len(nodes):,} LAZ chunks, {total:,} bytes", flush=True)

    return paths(), (horizontal, meters)


def new_surface(cells):
    return np.full((cells, cells), -np.inf, np.float32)


def read_surface(paths, keys, tile_size, origin, crs, ept=None):
    """Rasterize the highest valid first return and canopy return into 1 m cells."""
    cells = tile_size // CELL_METERS
    rasters = {}
    for path in paths:
        print(f"Rasterizing lidar {path.name}", flush=True)
        with laspy.open(path) as source:
            native = source.header.parse_crs()
            if ept:
                horizontal, unit = ept
                if unit is None:
                    unit = native.axis_info[2].unit_conversion_factor if native and len(native.axis_info) >= 3 else 1.0
            else:
                if native is None or not native.axis_info:
                    raise RuntimeError(f"Lidar file has no usable CRS: {path}")
                horizontal = native.sub_crs_list[0] if native.is_compound else native
                # Files with only a projected CRS normally use its linear unit for Z.
                if horizontal.is_geographic and len(native.axis_info) < 3:
                    raise RuntimeError(f"Lidar file has no linear vertical unit: {path}")
                z_axis = native.axis_info[2] if len(native.axis_info) >= 3 else horizontal.axis_info[0]
                unit = z_axis.unit_conversion_factor
            convert = Transformer.from_crs(horizontal, crs, always_xy=True)
            # laspy applies the LAS header's scale and offset per chunk.
            for points in source.chunk_iterator(500_000):
                classification = np.asarray(points.classification)
                first = (np.asarray(points.return_number) == 1) & ~np.isin(classification, [7, 9, 18])
                if not first.any():
                    continue
                cls = classification[first]
                east, north = convert.transform(np.asarray(points.x)[first], np.asarray(points.y)[first])
                x, z = east - origin[0], origin[1] - north
                y = np.asarray(points.z)[first] * unit
                valid = np.isfinite(x) & np.isfinite(z) & np.isfinite(y) & (y > 30) & (y < 650)
                if not valid.any():
                    continue
                x, z, y, cls = x[valid], z[valid], y[valid], cls[valid]
                i, j = np.floor(x / tile_size).astype(int), np.floor(z / tile_size).astype(int)
                pairs, group = np.unique(np.column_stack((i, j)), axis=0, return_inverse=True)
                for index, (a, b) in enumerate(pairs):
                    key = (int(a), int(b))
                    if key not in keys:
                        continue
                    if key not in rasters:
                        rasters[key] = new_surface(cells), new_surface(cells)
                    dsm, canopy = rasters[key]
                    members = group == index
                    col = ((x[members] - a * tile_size) / CELL_METERS).astype(int)
                    row = ((z[members] - b * tile_size) / CELL_METERS).astype(int)
                    values = y[members]
                    np.maximum.at(dsm, (row, col), values)
                    # Class 1 is frequently used for trees in datasets without
                    # detailed vegetation classification. Road/roof masks follow.
                    vegetation = np.isin(cls[members], [1, 3, 4, 5])
                    np.maximum.at(canopy, (row[vegetation], col[vegetation]), values[vegetation])
    return rasters


def ground_raster(tile, cells, tile_size, dem_step):
    """The existing DEM's triangular interpolation at the DSM cell centers."""
    coords = ((np.arange(cells) + 0.5) * tile_size / cells) / dem_step
    cell = coords.astype(int)
    fraction = coords - cell
    grid_size = tile_size // dem_step + 1
    grid = np.asarray(tile["heights"], dtype=np.float32).reshape(grid_size, grid_size) / 100
    a, b = grid[np.ix_(cell, cell)], grid[np.ix_(cell, cell + 1)]
    c, d = grid[np.ix_(cell + 1, cell)], grid[np.ix_(cell + 1, cell + 1)]
    u, v = fraction[None, :], fraction[:, None]
    return np.where(u + v <= 1, a + u * (b - a) + v * (c - a), d + (1 - u) * (c - d) + (1 - v) * (b - d))


def pixels_inside(geometry, key, tile_size, pixels):
    x0, z0, x1, z1 = geometry.bounds
    x, z = (value * tile_size for value in key)
    density = pixels / tile_size
    left = max(0, math.floor((x0 - x) * density))
    right = min(pixels, math.ceil((x1 - x) * density))
    top = max(0, math.floor((z0 - z) * density))
    bottom = min(pixels, math.ceil((z1 - z) * density))
    if left >= right or top >= bottom:
        return slice(0, 0), slice(0, 0), np.zeros((0, 0), bool)
    x_centers = x + (np.arange(left, right) + 0.5) / density
    z_centers = z + (np.arange(top, bottom) + 0.5) / density
    return slice(top, bottom), slice(left, right), contains_xy(geometry, x_centers[None, :], z_centers[:, None])


def height_fallback(tags):
    height = str(tags.get("height", ""))
    meters = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(m|ft|feet|')?\s*", height, re.I)
    imperial = re.fullmatch(r"""\s*(\d+)\s*'\s*(\d+(?:\.\d+)?)\s*"\s*""", height)
    return ((meters is not None and float(meters.group(1)) > 0)
            or (imperial is not None and (int(imperial.group(1)) > 0 or float(imperial.group(2)) > 0))
            or positive_level(tags))


def positive_level(tags):
    try:
        return float(tags.get("building:levels", 0)) > 0
    except (ValueError, TypeError):
        return False


def road_buffer(kind, tags):
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*m?\s*", str(tags.get("width", "")))
    if match:
        width = np.clip(float(match.group(1)), 2, 32)
    elif str(tags.get("lanes", "")).isdigit() and int(tags["lanes"]) > 0:
        width = np.clip(int(tags["lanes"]) * 3.3 + 0.6, 3, 32)
    elif kind in ("motorway", "trunk"):
        width = 10
    else:
        width = 4.5 if kind == "service" or kind.endswith("_link") else 6.8
    return width / 2 + 1.0


def canopy_trees(surface, key, tile_size, ground, obstructions):
    x0, z0 = (value * tile_size for value in key)
    affine = Affine(CELL_METERS, 0, x0, 0, CELL_METERS, z0)
    canopy = surface - ground
    blocked = rasterize(obstructions, out_shape=canopy.shape, transform=affine, all_touched=True) if obstructions else False
    possible = (canopy >= 3) & (canopy <= 45) & ~np.asarray(blocked, dtype=bool)
    heights = np.where(possible, canopy, 0)
    dense = uniform_filter(possible.astype(np.float32), size=5, mode="constant") >= 0.28
    peaks = (heights == maximum_filter(heights, size=5, mode="constant")) & possible & dense
    rows, cols = np.where(peaks)
    occupied = np.zeros(canopy.shape, bool)
    records = []
    for index in np.argsort(-heights[rows, cols], kind="stable"):
        j, i = rows[index], cols[index]
        if occupied[j, i]:
            continue
        height = float(heights[j, i])
        radius = min(5.4, max(1.5, height * 0.27))
        reach = math.ceil(radius * 1.25)
        lo, hi = max(0, j - reach), min(canopy.shape[0], j + reach + 1)
        left, right = max(0, i - reach), min(canopy.shape[1], i + reach + 1)
        dz = np.arange(lo, hi)[:, None] - j
        dx = np.arange(left, right)[None, :] - i
        occupied[lo:hi, left:right] |= dx * dx + dz * dz <= (radius * 1.25) ** 2
        records.append([x0 + (i + 0.5) * CELL_METERS, z0 + (j + 0.5) * CELL_METERS, round(height, 1), round(radius, 1)])
    return records


def enrich_visuals(tiles, rasters, images, core, tile_size, dem_step):
    counts, core_counts = Counter(), Counter()
    measurements = {}
    roof_samples = {}
    wall_samples = {}
    wall_crossovers = {}
    crossovers = {}
    trees = 0
    for key, tile in tiles.items():
        if key in rasters:
            dsm, canopy = rasters.pop(key)
            ground = ground_raster(tile, dsm.shape[0], tile_size, dem_step)
        else:
            canopy = None
        image = None
        if key in images:
            with Image.open(images[key]) as file:
                image = np.asarray(file.convert("RGB"))
        obstacles = []
        for entry in tile["buildings"]:
            ident, _, tags, rings, _ = entry
            outer, *holes = rings
            polygon = Polygon(outer, holes)
            if polygon.is_empty or polygon.area <= 0:
                continue
            if canopy is not None:
                obstacles.append((polygon.buffer(1.35), 1))
                interior = polygon.buffer(-0.55)
                if interior.is_empty or interior.area < 6:
                    interior = polygon
                rr, cc, mask = pixels_inside(interior, key, tile_size, dsm.shape[0])
                if mask.any():
                    measurements.setdefault(ident, []).append((dsm[rr, cc][mask], ground[rr, cc][mask]))
            if image is not None:
                rr, cc, mask = pixels_inside(polygon, key, tile_size, image.shape[0])
                if mask.any():
                    pixels = image[rr, cc][mask]
                    if tile["extent"].covers(polygon):
                        roof_samples[ident] = np.rint(np.median(pixels, axis=0)).astype(int).tolist()
                    else:
                        crossovers.setdefault(ident, []).append(pixels)
                edge = polygon.buffer(1.4).difference(polygon.buffer(-0.65))
                rr, cc, mask = pixels_inside(edge, key, tile_size, image.shape[0])
                if mask.any():
                    pixels = image[rr, cc][mask]
                    # Prefer parcel/roof edge tones to bright vegetation and deep shadows.
                    neutral = pixels[(pixels[:, 0].astype(float) >= pixels[:, 1] * 0.88)
                                     & (pixels.mean(axis=1) > 40)]
                    selected = neutral if len(neutral) >= 5 else pixels
                    if tile["extent"].covers(edge):
                        wall_samples[ident] = np.rint(np.median(selected, axis=0)).astype(int).tolist()
                    else:
                        wall_crossovers.setdefault(ident, []).append(selected)
        if canopy is not None:
            for _, kind, tags, points in tile["roads"]:
                if len(points) >= 2:
                    obstacles.append((LineString(points).buffer(road_buffer(kind, tags)), 1))
            tile["trees"] = canopy_trees(canopy, key, tile_size, ground, obstacles)
            trees += len(tile["trees"])
        else:
            tile["trees"] = tile.pop("osm_trees", [])
            trees += len(tile["trees"])
        tile.pop("osm_trees", None)
        if not tile["trees"]:
            del tile["trees"]
    for ident, samples in crossovers.items():
        if ident not in roof_samples:
            roof_samples[ident] = np.rint(np.median(np.concatenate(samples), axis=0)).astype(int).tolist()

    for ident, samples in wall_crossovers.items():
        if ident not in wall_samples:
            wall_samples[ident] = np.rint(np.median(np.concatenate(samples), axis=0)).astype(int).tolist()

    visual = {}
    core_seen = set()
    core_roof_heights = []
    for key, tile in tiles.items():
        for entry in tile["buildings"]:
            ident, _, tags, rings, _ = entry
            if ident not in visual:
                visits = measurements.pop(ident, [])
                measured = measured_building_height(np.concatenate([item[0] for item in visits]),
                                                     np.concatenate([item[1] for item in visits])) if visits else None
                height_source = "measured" if measured is not None else "tagged" if height_fallback(tags) else "default"
                counts[height_source] += 1
                visual[ident] = ([measured, roof_samples.pop(ident, None), wall_samples.pop(ident, None)], height_source)
            detail, height_source = visual[ident]
            if key in core and ident not in core_seen:
                core_seen.add(ident)
                core_counts[height_source] += 1
                if detail[0] is not None:
                    core_roof_heights.append(detail[0])
            if any(value is not None for value in detail):
                entry.append(detail)
    labels = ("measured", "tagged", "default")
    return {"height_counts": {label: counts[label] for label in labels},
            "core_height_counts": {label: core_counts[label] for label in labels},
            "core_measured_height_median_m": round(float(np.median(core_roof_heights)), 2) if core_roof_heights else None,
            "trees": trees}
