import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from shapely.geometry import LineString, box

from data.build_world import MapData, extent, project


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
    def test_snaps_to_connected_hudson_segments_and_faces_manchester(self):
        from math import cos
        from shapely.geometry import Point
        from data.build_world import hudson_spawn

        roads = {
            "hudson": [
                LineString([(0, 50), (0, 0)]),
                LineString([(0, -50), (0, 0)]),
                LineString([(90, -50), (90, 50)]),
            ],
            "manchester": [LineString([(-40, -50), (40, -50)])],
        }
        point, heading = hudson_spawn(Point(8, 25), roads)
        self.assertEqual(point, Point(0, 25))
        self.assertAlmostEqual(cos(heading), -1)
