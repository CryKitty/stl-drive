import unittest

from data.transport import power_records, profiles, road_layer


class TransportTest(unittest.TestCase):
    def test_layer_and_tunnel_precedence(self):
        self.assertEqual(road_layer({"tunnel": "yes", "layer": "1"}), -1)
        self.assertEqual(road_layer({"bridge": "viaduct"}), 1)
        self.assertEqual(road_layer({"layer": "2"}), 2)
        self.assertEqual(road_layer({"bridge": "no", "layer": "unknown"}), 0)

    def test_profiles_clear_lower_roads_and_use_connected_approaches(self):
        roads = [
            ["bridge", "primary", {"bridge": "yes"}, [[250, 190], [250, 310]]],
            ["approach-a", "primary", {}, [[250, 190], [250, 155]]],
            ["approach-b", "primary", {}, [[250, 155], [250, 75]]],
            ["approach-c", "primary", {}, [[250, 450], [250, 310]]],
            ["lower", "primary", {}, [[0, 250], [500, 250]]],
            ["top", "motorway", {"bridge": "yes", "layer": "2"}, [[90, 250], [410, 250]]],
        ]
        tiles = {(0, 0): {"roads": roads}}
        self.assertEqual(profiles(tiles, lambda x, z: 100, lambda kind, tags: 8, 500), 2)
        records = tiles[0, 0]["decks"]
        bridge = [record for record in records if record[0] == "bridge"]
        height_by_z = {z: y for record in bridge for _, z, y in record[-1]}
        self.assertEqual(height_by_z[190], 105.5)
        self.assertEqual(height_by_z[250], 105.5)
        self.assertEqual(height_by_z[85], 100)
        self.assertTrue(any(record[3].get("deckReverse") for record in bridge))
        self.assertTrue(any(y == 111 for record in records if record[0] == "top" for _, _, y in record[-1]))

    def test_power_spans_require_two_mapped_supports(self):
        tiles = {(0, 0): {}, (1, 0): {}}
        supports = {1: (420, 45, "tower", 21), 2: (570, 45, "pole", 9)}
        self.assertEqual(power_records(tiles, supports, [[1, 2], [2, 3]], lambda x, z: 100, 500), (2, 1))
        self.assertEqual(len(tiles[0, 0]["poles"]), 1)
        self.assertEqual(tiles[0, 0]["wires"], tiles[1, 0]["wires"])
