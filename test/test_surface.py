import json
import tempfile
import unittest
from pathlib import Path

import laspy
import numpy as np
from pyproj import CRS, Transformer
from shapely.geometry import box

from data.surface import EPT_PROJECT, EPT_URL, cached_ept, canopy_trees, ept_nodes, ept_srs, measured_building_height, read_surface


class SurfaceStatisticTest(unittest.TestCase):
    def test_roof_percentile_uses_local_ground_and_rejects_sparse_returns(self):
        ground = np.linspace(115, 118, 100)
        differences = np.array([4.2] * 30 + [5.1] * 65 + [25] * 3 + [np.nan] * 2)
        self.assertEqual(measured_building_height(ground + differences, ground), 5.1)

        sparse = np.full(100, np.nan)
        sparse[:5] = 5
        self.assertIsNone(measured_building_height(ground + sparse, ground))
        mostly_ground = np.array([0.1] * 89 + [12] * 11)
        self.assertIsNone(measured_building_height(ground + mostly_ground, ground))

    def test_las_first_returns_separate_the_roof_from_vegetation(self):
        header = laspy.LasHeader(point_format=6, version="1.4")
        header.scales = [0.01] * 3
        header.add_crs(CRS.from_epsg(26915))
        lidar = laspy.LasData(header)
        lidar.x = [728001.3, 728001.4, 728003.2, 728003.1]
        lidar.y = [4270008.7, 4270008.8, 4270006.7, 4270006.9]
        lidar.z = [124, 119, 151, 130]
        lidar.classification = [6, 2, 5, 3]
        lidar.return_number = [1, 2, 1, 2]
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "surface.laz"
            lidar.write(path)
            dsm, plants = read_surface([path], {(0, 0)}, 10, (728000, 4270010), "EPSG:26915")[0, 0]
        self.assertEqual(dsm[1, 1], 124)
        self.assertTrue(np.isneginf(plants[1, 1]))
        self.assertEqual(plants[3, 3], 151)

    def test_canopy_skips_obstructions_and_clusters_tall_returns(self):
        terrain = np.full((20, 20), 100)
        canopy = np.full((20, 20), -np.inf)
        canopy[2:7, 2:7] = 110
        canopy[4, 4] = 116
        canopy[12:17, 12:17] = 108
        canopy[14, 14] = 112
        trees = canopy_trees(canopy, (0, 0), 20, terrain, [(box(0, 0, 9, 9), 1)])
        self.assertEqual(trees, [[14.5, 14.5, 12.0, 3.2]])


class EptSourceTest(unittest.TestCase):
    def test_bbox_selects_ancestors_and_leaf_pages_but_skips_other_quadrants(self):
        pages = {
            "0-0-0-0": {"0-0-0-0": 10, "1-0-0-0": -1, "1-1-1-0": -1},
            "1-0-0-0": {"1-0-0-0": 8, "2-0-0-0": 6, "2-0-0-1": 9, "2-1-1-0": 12},
        }
        self.assertEqual(
            ept_nodes([0, 0, 0, 80, 80, 80], (3, 2, 9, 14), pages.__getitem__),
            ["0-0-0-0", "1-0-0-0", "2-0-0-0", "2-0-0-1"],
        )

    def test_scaled_laz_coordinates_reproject_with_the_ept_srs(self):
        inverse = Transformer.from_crs(26915, 3857, always_xy=True)
        easting, northing = inverse.transform(728003.5, 4270007.5)
        header = laspy.LasHeader(point_format=6, version="1.4")
        header.scales = [0.02, 0.03, 0.05]
        header.offsets = [easting - 8, northing - 9, 300]
        # EPT's authoritative horizontal CRS must win over the chunk header.
        header.add_crs(CRS.from_epsg(26915))
        lidar = laspy.LasData(header)
        lidar.x, lidar.y, lidar.z = np.array([easting]), np.array([northing]), np.array([400.0])
        lidar.classification, lidar.return_number = [5], [1]
        reference = ept_srs({"srs": {"authority": "EPSG", "horizontal": "3857", "vertical": "6360"}})
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "2-1-1-0.laz"
            lidar.write(path)
            dsm, canopy = read_surface([path], {(0, 0)}, 10, (728000, 4270010), "EPSG:26915",
                                       ept=reference)[0, 0]
        self.assertAlmostEqual(float(dsm[2, 3]), 121.92024, places=4)
        self.assertEqual(np.count_nonzero(np.isfinite(dsm)), 1)
        self.assertEqual(dsm[2, 3], canopy[2, 3])

    def test_ept_metadata_hierarchy_and_chunks_share_cache_across_runs(self):
        metadata = {
            "bounds": [0, 0, 0, 80, 80, 80], "span": 128, "dataType": "laszip",
            "srs": {"authority": "EPSG", "horizontal": "3857"},
            "schema": [{"name": name} for name in ["X", "Y", "Z", "ReturnNumber", "Classification"]],
        }
        downloads = []
        remote = {
            "ept.json": json.dumps(metadata).encode(),
            "ept-hierarchy/0-0-0-0.json": b'{"0-0-0-0": 5, "1-1-1-0": 9}',
            "ept-data/0-0-0-0.laz": b"LASFfixture",
        }

        def fetch(url, path, sources):
            if not path.exists():
                downloads.append(url)
                path.write_bytes(remote[url.removeprefix(EPT_URL + "/")])
            return path

        with tempfile.TemporaryDirectory() as temporary:
            cache = Path(temporary)
            first, _ = cached_ept((4, 4, 12, 12), "EPSG:3857", cache, {}, fetch)
            self.assertEqual(list(first), [cache / EPT_PROJECT / "ept-data/0-0-0-0.laz"])
            second, _ = cached_ept((4, 4, 12, 12), "EPSG:3857", cache, {}, fetch)
            self.assertEqual(len(list(second)), 1)
        self.assertEqual(downloads, [f"{EPT_URL}/{key}" for key in remote])
