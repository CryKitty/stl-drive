import unittest
from math import cos
from types import SimpleNamespace
from unittest.mock import Mock

from shapely.geometry import LineString, Point, box

from data.build_world import MapData, extent, hudson_spawn, project


class MalformedOsmGeometryTest(unittest.TestCase):
    def setUp(self):
        self.tile = {"extent": extent((0, 0)), "roads": [], "buildings": [], "land": []}
        self.handler = MapData(self.tile["extent"], {(0, 0): self.tile})
        self.handler.wkb = Mock()

    def test_invalid_area_is_counted_and_next_building_is_written(self):
        footprint = box(-90.3752, 38.6085, -90.3750, 38.6087)
        self.assertTrue(self.tile["extent"].contains(project(footprint)))
        self.handler.wkb.create_multipolygon.side_effect = [
            RuntimeError("invalid area (area_id=37887163)"),
            footprint.wkb,
        ]

        self.handler.area(SimpleNamespace(id=37887163, tags={"building": "yes"}))
        self.handler.area(SimpleNamespace(id=42, tags={"building": "yes"}))

        self.assertEqual(self.handler.skipped_osm_areas, 1)
        self.assertEqual(len(self.handler.buildings), 1)
        self.assertEqual([record[0] for record in self.tile["buildings"]], ["o42:0"])

    def test_invalid_road_geometry_is_counted_and_next_road_is_written(self):
        line = LineString([(-90.3752, 38.6085), (-90.3752, 38.6087)])
        self.handler.wkb.create_linestring.side_effect = [
            RuntimeError("need at least two points for linestring"),
            line.wkb,
        ]

        self.handler.way(SimpleNamespace(id=1, tags={"highway": "residential"}))
        self.handler.way(SimpleNamespace(id=2, tags={"highway": "residential"}))

        self.assertEqual(self.handler.skipped_osm_ways, 1)
        self.assertEqual([record[0] for record in self.tile["roads"]], ["r2:0"])


class HudsonSpawnTest(unittest.TestCase):
    def test_parallel_roads_require_a_driveable_connection_to_choose_heading(self):
        roads = [
            ("hudson avenue", LineString([(0, 50), (0, 0)])),
            ("hudson avenue", LineString([(0, -50), (0, 0)])),
            ("hudson avenue", LineString([(90, -50), (90, 50)])),
            ("connector", LineString([(0, -50), (30, -50)])),
            ("manchester road", LineString([(30, -50), (30, 25), (30, 50)])),
        ]
        point, heading = hudson_spawn(Point(8, 25), roads)
        self.assertEqual(point, Point(0, 25))
        self.assertAlmostEqual(cos(heading), -1)


class AerialBlockTest(unittest.TestCase):
    def test_exhausted_block_does_not_prevent_another_block_from_being_built(self):
        from collections import Counter
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch

        from PIL import Image

        from data import build_world as pipeline

        attempts = Counter()
        with TemporaryDirectory() as temporary:
            cache = Path(temporary)
            with patch.multiple(pipeline, IMAGE_BLOCK=2, IMAGE_PIXELS=8):
                unavailable = pipeline.aerial_url(0, 0)
                available = pipeline.aerial_url(2, 0)

                def fetch(url, path, sources):
                    attempts[url] += 1
                    if url == unavailable:
                        path.write_bytes(b"Export failed")
                    else:
                        Image.new("RGB", (16, 16), "#567844").save(path)
                    sources[url] = "fixture"
                    return path

                sources = {}
                with patch.object(pipeline, "fetch", fetch), patch.object(pipeline.time, "sleep"):
                    images, skipped, delta = pipeline.build_imagery([(0, 0), (1, 0), (2, 0)], cache, sources)

            self.assertEqual(attempts, {unavailable: 4, available: 1})
            self.assertEqual(skipped, 1)
            self.assertEqual(delta, 0)
            self.assertEqual(set(images), {(2, 0)})
            self.assertEqual(sources, {available: "fixture"})
            with Image.open(images[2, 0]) as image:
                self.assertEqual(image.size, (8, 8))
