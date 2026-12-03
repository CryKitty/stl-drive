import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import laspy
import numpy as np
from pyproj import CRS
from shapely.geometry import box

from data.surface import cached_products, canopy_trees, download_raw_lidar, measured_building_height, raw_lidar_uri, read_surface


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


class LidarSourceTest(unittest.TestCase):
    tile_name = "USGS_LPC_MO_Saint_Louis_Lidar_2017_B17_7223_4271.laz"
    tnm_url = ("https://rockyweb.usgs.gov/vdelivery/Datasets/Staged/Elevation/LPC/Projects/"
               "MO_Saint_Louis_Lidar_2017_B17/MO_StLouis_2017/LAZ/" + tile_name)

    def test_original_aws_key_uses_tnm_project_and_exact_filename(self):
        self.assertEqual(raw_lidar_uri(self.tnm_url),
                         "s3://usgs-lidar/Projects/MO_Saint_Louis_Lidar_2017_B17/" + self.tile_name)

    def test_cached_rockyweb_tile_and_aws_transfer_use_the_same_cache_key(self):
        catalog = {"items": [{"downloadURL": self.tnm_url}], "total": 1}
        digest = hashlib.sha256(self.tnm_url.encode()).hexdigest()[:20]
        with tempfile.TemporaryDirectory() as temporary, patch.dict("os.environ", {"GATEWAY_LIDAR_SOURCE": "aws"}):
            cache = Path(temporary)
            tile = cache / f"lpc-{digest}.laz"

            def fetch(url, path, sources):
                if path.suffix == ".json":
                    path.write_text(json.dumps(catalog))
                self.assertTrue(path.is_file())
                return path

            transfer = Mock(side_effect=lambda uri, path, projects: path.write_bytes(b"fixture"))
            with patch("data.surface.download_raw_lidar", transfer):
                self.assertEqual(list(cached_products((-91, 38, -90, 39), cache, {}, fetch)), [tile])
                self.assertEqual(list(cached_products((-91, 38, -90, 39), cache, {}, fetch)), [tile])
            transfer.assert_called_once_with(raw_lidar_uri(self.tnm_url), tile, {})

    def test_paid_download_requires_opt_in(self):
        with patch.dict("os.environ", clear=True), patch("data.surface.subprocess.run") as run:
            with self.assertRaisesRegex(RuntimeError, "Requester Pays"):
                download_raw_lidar(raw_lidar_uri(self.tnm_url), Path("fixture.laz"), {})
            run.assert_not_called()


    def test_aws_download_resolves_nested_object_without_renaming_the_tile(self):
        key = "Projects/MO_Saint_Louis_Lidar_2017_B17/MO_StLouis_2017/LAZ/" + self.tile_name
        with tempfile.TemporaryDirectory() as temporary, patch.dict("os.environ", {"GATEWAY_LIDAR_REQUESTER_PAYS": "1"}):
            tile = Path(temporary) / "cached.laz"

            def aws(args, **kwargs):
                if args[1] == "s3api":
                    return Mock(stdout=json.dumps([key]))
                Path(args[4]).write_bytes(b"fixture")

            with patch("data.surface.subprocess.run", side_effect=aws) as run:
                download_raw_lidar(raw_lidar_uri(self.tnm_url), tile, {})
            self.assertEqual(tile.read_bytes(), b"fixture")
            self.assertEqual(run.call_args.args[0][3], "s3://usgs-lidar/" + key)
