"""Visual measurements from 3DEP first returns and National Map aerial pixels."""
import hashlib
import json
import math
import os
import re
import subprocess
from collections import Counter
from urllib.parse import unquote, urlencode, urlparse

import laspy
import numpy as np
from PIL import Image
from pyproj import Transformer
from rasterio.features import rasterize
from rasterio.transform import Affine
from scipy.ndimage import maximum_filter, uniform_filter
from shapely import contains_xy
from shapely.geometry import LineString, Polygon

TNM = "https://tnmaccess.nationalmap.gov/api/v1/products"
# The anonymous usgs-lidar-public bucket contains reorganized Entwine tiles.
# The Requester Pays bucket preserves the original LAZ objects selected by TNM.
RAW_LIDAR_BUCKET = "usgs-lidar"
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


def raw_lidar_uri(tnm_url):
    path = unquote(urlparse(tnm_url).path)
    match = re.fullmatch(
        r"/vdelivery/Datasets/Staged/Elevation/LPC/Projects/([^/]+)/(?:[^/]+/)*laz/([^/]+\.laz)",
        path, flags=re.IGNORECASE,
    )
    if not match:
        raise RuntimeError(f"No original AWS LAZ mapping for TNM product {tnm_url}")
    project, filename = match.groups()
    project = project.removeprefix("USGS_LPC_")
    return f"s3://{RAW_LIDAR_BUCKET}/Projects/{project}/{filename}"


def download_raw_lidar(uri, path, project_objects):
    if os.environ.get("GATEWAY_LIDAR_REQUESTER_PAYS") != "1":
        raise RuntimeError(
            "Uncached original AWS LAZ files use Requester Pays. "
            "Set GATEWAY_LIDAR_REQUESTER_PAYS=1 with a configured AWS CLI to accept charges, "
            "or set GATEWAY_LIDAR_SOURCE=rockyweb to use the USGS download server."
        )
    project, filename = urlparse(uri).path.lstrip("/").rsplit("/", 1)
    temporary = path.with_suffix(path.suffix + ".part")
    try:
        if project not in project_objects:
            listing = subprocess.run([
                "aws", "s3api", "list-objects-v2", "--bucket", RAW_LIDAR_BUCKET,
                "--prefix", f"{project}/", "--request-payer", "requester", "--region", "us-west-2",
                "--query", "Contents[].Key", "--output", "json",
            ], check=True, capture_output=True, text=True)
            keys = json.loads(listing.stdout) or []
            project_objects[project] = keys
        matches = [key for key in project_objects[project] if key.rsplit("/", 1)[-1] == filename]
        if len(matches) != 1:
            raise RuntimeError(f"Expected one original LAZ object for {uri}, found {len(matches)}")
        uri = f"s3://{RAW_LIDAR_BUCKET}/{matches[0]}"
        subprocess.run([
            "aws", "s3", "cp", uri, str(temporary), "--request-payer", "requester",
            "--region", "us-west-2", "--only-show-errors",
        ], check=True)
        temporary.replace(path)
    except (OSError, subprocess.CalledProcessError) as error:
        raise RuntimeError(f"Could not download original lidar object {uri}: {error}") from error
    finally:
        temporary.unlink(missing_ok=True)


def cached_products(bounds, cache, sources, fetch):
    source = os.environ.get("GATEWAY_LIDAR_SOURCE", "aws")
    if source not in ("aws", "rockyweb"):
        raise ValueError("GATEWAY_LIDAR_SOURCE must be aws or rockyweb")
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
    project_objects = {}
    for url in sorted(urls):
        suffix = urlparse(url).path.rsplit(".", 1)[-1].lower()
        name = f"lpc-{hashlib.sha256(url.encode()).hexdigest()[:20]}.{suffix}"
        path = cache / name
        # Keep both the old TNM catalog cache and hashes of the original URLs
        # so tiles already fetched from Rockyweb are reusable without billing.
        if path.exists() or source == "rockyweb":
            yield fetch(url, path, sources)
            continue
        uri = raw_lidar_uri(url)
        download_raw_lidar(uri, path, project_objects)
        yield fetch(url, path, sources)


def new_surface(cells):
    return np.full((cells, cells), -np.inf, np.float32)


def read_surface(paths, keys, tile_size, origin, crs):
    """Rasterize the highest valid first return and canopy return into 1 m cells."""
    cells = tile_size // CELL_METERS
    rasters = {}
    for path in paths:
        print(f"Rasterizing lidar {path.name}", flush=True)
        with laspy.open(path) as source:
            native = source.header.parse_crs()
            if native is None or not native.axis_info:
                raise RuntimeError(f"Lidar file has no usable CRS: {path}")
            horizontal = native.sub_crs_list[0] if native.is_compound else native
            # USGS projects commonly supply a compound CRS. Files with only a
            # horizontal CRS use the project's horizontal linear unit for Z.
            z_axis = native.axis_info[2] if len(native.axis_info) >= 3 else horizontal.axis_info[0]
            if horizontal.is_geographic and len(native.axis_info) < 3:
                raise RuntimeError(f"Lidar file has no linear vertical unit: {path}")
            unit = z_axis.unit_conversion_factor
            convert = Transformer.from_crs(horizontal, crs, always_xy=True)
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
                visual[ident] = ([measured, roof_samples.pop(ident, None)], height_source)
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
