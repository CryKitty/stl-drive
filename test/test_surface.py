import tempfile
import unittest
from pathlib import Path

import laspy
import numpy as np
from pyproj import CRS
from shapely.geometry import box

from data.surface import canopy_trees, measured_building_height, read_surface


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
