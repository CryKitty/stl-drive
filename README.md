# GATEWAY

Drive a sedan through St. Louis County and St. Louis City, Missouri. The starting point is the driveable centerline of Hudson Ave nearest 38.6087, −90.3720 in Rock Hill, facing toward Manchester Road. Downtown is available from the location menu (Esc or click the street plate).

Use a DualSense in a browser that exposes its standard Gamepad mapping. Press a controller button to let the browser detect it. Steer with the left stick, accelerate with R2, brake/reverse with L2, and use Circle for the handbrake. With no standard gamepad connected, use WASD or arrows and Space. C cycles the four chase offsets (10.5, 12.2, 13.9, 15.8 m) and hood view.

## Run locally

Use Node 20.19+ or 22.12+ and Python 3.12. The first snapshot downloads the Missouri OSM extract and regional footprint, elevation, lidar, and aerial imagery files, so allow time and disk space.

```sh
python -m venv .venv
. .venv/bin/activate
pip install -r data/requirements.txt
python data/build_world.py
npm ci
npm run dev
```

Open the URL printed by Vite. `npm test` runs the geometry and vehicle checks. `npm run build` creates `dist/`, including the snapshot from `public/world/`. Serve that directory over HTTP(S). The application uses relative asset and tile URLs, including on a GitHub Pages repository subpath. The **Build playable snapshot** GitHub Actions workflow uploads the same directory as the `stl-drive-static` artifact. To serve that artifact locally, extract it and run `python -m http.server 3000 --directory path/to/extracted`.

## Refresh the map

Run `python data/build_world.py --cache .data-cache/2026-12-02 --out public/world`, replacing the date with a fresh cache directory for each refresh. A reused cache retains its source files. To update Microsoft data, pass `--microsoft-catalog URL` with the new catalog from the [GlobalML repository](https://github.com/microsoft/GlobalMLBuildingFootprints). Source URLs and SHA-256 digests are recorded in `public/world/sources.json`. The manifest reports tile count, the byte sizes of the tile files and imagery, and the count of aerial blocks skipped after retries. Affected cells retain their vector layers and vertex-colored terrain. Retain that manifest and the source cache to reproduce a snapshot with the same code and inputs.

The builder writes the full snapshot to a versioned directory before switching `index.json` to it. When publishing incrementally, upload the new tile directory before the index, and retain older tile directories while clients may still be using them. The index can use a short cache lifetime, while versioned tile files can be cached longer.

| Layer | Source and conversion |
| --- | --- |
| Boundary | US Census TIGER/Line 2025 county geography, GEOIDs 29189 and 29510. Coverage includes every 500 m cell that touches either jurisdiction. Terrain squares can extend past the boundary. |
| Roads and land | Geofabrik's Missouri OpenStreetMap extract. Driveable road centerlines are clipped to the coverage boundary with their original tags. Land-use and water polygon rings color the ground mesh. |
| Buildings | Full polygon rings, including holes, from OSM areas and multipolygons, plus Microsoft GlobalML level-9 shards. OSM footprints take precedence when they overlap a Microsoft polygon. Heights come from `height`, then `building:levels`, then a visual default when no estimate is available. |
| Aerial imagery | USGS / USDA National Map NAIP Plus natural-color orthophotography. The builder caches grid-aligned UTM exports. Within 4.8 km of Rock Hill it writes 1,024 × 1,024 WebP tiles (0.488 m per output pixel). Elsewhere it keeps 512 × 512 (0.977 m/px). Native detail depends on the source photograph. |
| Building surfaces and canopy | The National Map's USGS 3DEP LAS/LAZ products. First returns build a 1 m surface. Roof heights use the 90th percentile of returns minus the existing DEM inside each footprint. Sparse or ground-dominated samples fall back to source heights or the 5.8 m default. Canopies come from elevated vegetation and unclassified returns outside buffered buildings and roads. Named and unnamed OSM tree nodes supply locations where lidar is unavailable. |
| Place names | OSM named nodes and areas, including parks, water, quarries, schools, churches, major stores, and other mapped POIs. |
| Terrain | USGS 3DEP 1 arc-second elevation, reprojected to NAD83 / UTM zone 15N and sampled every 25 m. Neighboring cells share the same elevation vertices. |

The index lists tile coordinates and spawn points. The client fetches tiles nearest the car first within 2.2 km (1.37 mi), with up to five downloads or decoded tiles waiting for construction. It builds Three.js ground, road and building meshes at runtime and disposes meshes outside 2.8 km (1.74 mi). A separately bounded queue fetches the paired WebP files for loaded tiles. The map and terrain share the decoded imagery, and unloading a tile frees its texture. With the built site on a local static server, neither view makes internet requests for map data. The heading-up map combines road names and nearby places with speed, limit, and the current street. Large places also get in-world labels. Vehicle ground height is interpolated over the same terrain triangles used by the renderer. The sedan intersects actual building rings, including courtyard boundaries. Roads are draped on the DEM, so bridges are represented at terrain level and tunnels are omitted.

The cap and HUD use the nearest road segment under the car. A numeric directional `maxspeed` takes precedence over the general tag. Explicit mph values stay in mph, while bare OSM values and explicit km/h values are converted from km/h. Defaults are 25 mph for neighborhood roads or off-road, 35–40 for arterials, 60 for trunks and 65 for motorways.

Data attribution and licenses are linked in the game. OpenStreetMap and Microsoft GlobalML footprint data are available under the ODbL. USGS and Census data are public domain.

Map services and data available from U.S. Geological Survey, National Geospatial Program.


## Hudson visual review

The default lidar search covers the Rock Hill core. The catalog responses and LAS/LAZ downloads live in the same source cache as the other map inputs. Keep that cache on refresh if you want the same imagery and surveyed returns, or pass `--lidar-directory PATH` to use a directory of existing USGS point-cloud files. Use `--lidar-radius-km` to extend the lidar search or set it to zero for an imagery-only build. The lidar layer changes visual roof peaks and adds instanced trees. Driveable height still uses the original DEM.

Lidar defaults to anonymous HTTPS from the [USGS St. Louis 2017 EPT project](https://usgs-lidar-public.s3.us-west-2.amazonaws.com/USGS_LPC_MO_StLouis_2017_LAS_2018/ept.json) in `usgs-lidar-public`. The builder traverses all intersecting hierarchy levels through their deepest leaves, since EPT levels contain disjoint subsets of the original returns. It reads the horizontal CRS from `ept.json` and projects coordinates to EPSG:26915. Laspy applies each LAZ chunk's scales and offsets, and vertical units come from the EPT or chunk CRS when provided. The St. Louis project's elevations are treated as meters when neither CRS specifies vertical units.

The EPT metadata and chunks are cached under `.data-cache/USGS_LPC_MO_StLouis_2017_LAS_2018/`. The builder prints the selected depth, nominal spacing, chunk count, and compressed LAZ bytes. Set `GATEWAY_LIDAR_SOURCE=rockyweb` to use TNM discovery, the original USGS downloads, and their existing cache. That fallback can cover areas outside this EPT project.

`sources.json` records unique measured, tagged, and default building counts for the full snapshot and core, tree count, and the imagery byte increase for the high-resolution core versus downsampling those same exports to 512 px. For a before/after acceptance check, use Hudson Ave at the same chase-camera setting in both builds. Compare house height and brick facades, roof slopes and colors, and tree canopy along the first drive toward Manchester Road.

Run `python -m unittest discover -s test -p 'test_*.py'` in the Python environment for the pipeline tests.
