"""Build visual and driveable profiles for mapped elevated roads and utilities."""
import math
from collections import defaultdict

import numpy as np
from shapely.geometry import LineString, box
from shapely.ops import substring
from shapely.strtree import STRtree

CLEARANCE = 5.5
RAMP = 105
TRUE_NEGATIVE = (None, "", "no", "false", "0")


def road_layer(tags):
    if tags.get("tunnel") not in TRUE_NEGATIVE:
        return -1
    try:
        layer = int(tags.get("layer", 0))
    except ValueError:
        layer = 0
    if tags.get("bridge") not in TRUE_NEGATIVE:
        return max(1, layer)
    return layer


def distance_key(points, width, tiles, size):
    line = LineString(points)
    candidates = line.buffer(width, cap_style="square")
    x0, z0, x1, z1 = candidates.bounds
    for j in range(math.floor(z0 / size), math.floor(z1 / size) + 1):
        for i in range(math.floor(x0 / size), math.floor(x1 / size) + 1):
            key = i, j
            if key in tiles and candidates.intersects(box(i * size, j * size, (i + 1) * size, (j + 1) * size)):
                yield key


def samples(coords, height):
    xy = list(LineString(coords).segmentize(6).coords)
    offsets = np.r_[0, np.cumsum([math.dist(a, b) for a, b in zip(xy, xy[1:])])]
    ground = np.array([height(x, z) for x, z in xy], float)
    valid = np.isfinite(ground)
    if not valid.any():
        return None
    ground = np.interp(offsets, offsets[valid], ground[valid])
    return xy, offsets, ground


def pack(xy, elevations):
    return [[round(x, 2), round(z, 2), round(float(y), 2)] for (x, z), y in zip(xy, elevations)]


def ramp_weight(value):
    return value * value * (3 - 2 * value)


def profiles(tiles, height, width_for, size):
    unique = {road[0]: road for tile in tiles.values() for road in tile["roads"]}
    endpoints = defaultdict(list)
    for ident, kind, tags, coords in unique.values():
        if len(coords) < 2 or coords[0] == coords[-1]:
            continue
        for end in (0, -1):
            oriented = coords if end == 0 else coords[::-1]
            endpoints[tuple(oriented[0])].append((ident, kind, tags if end == 0 else {**tags, "deckReverse": True}, oriented))

    def approach(excluded, kind, tags, point, inward):
        outgoing = np.subtract(point, inward)
        choices = []
        for candidate in endpoints[tuple(point)]:
            other, road, tag, coords = candidate
            if other in excluded or road_layer(tag) != 0:
                continue
            direction = np.subtract(coords[1], point)
            lengths = np.linalg.norm(outgoing) * np.linalg.norm(direction)
            if not lengths:
                continue
            dot = float(np.dot(outgoing, direction) / lengths)
            if dot >= 0.56:
                similar = road.removesuffix("_link") == kind.removesuffix("_link")
                same_name = any(tags.get(k) and tags[k] == tag.get(k) for k in ("ref", "name"))
                choices.append((dot + similar * 0.16 + same_name * 0.18, other, candidate))
        return max(choices)[2] if choices else None

    def save(record):
        *tags, w, deck = record
        covered = defaultdict(list)
        for index in range(1, len(deck)):
            a, b = deck[index - 1], deck[index]
            if a[:2] == b[:2]:
                continue
            for key in distance_key([a[:2], b[:2]], w, tiles, size):
                covered[key].append(index)

        # Store one neighbor at each end for continuous joins across cell seams.
        for key, indices in covered.items():
            start = end = indices[0]
            for index in [*indices[1:], None]:
                if index is not None and index <= end + 2:
                    end = index
                    continue
                local = deck[max(0, start - 2):min(len(deck), end + 2)]
                tiles[key].setdefault("decks", []).append([*tags, w, local])
                start = end = index

    main_spans = []
    for ident, kind, tags, coords in unique.values():
        layer = road_layer(tags)
        if layer <= 0 or len(coords) < 2:
            continue
        profile = samples(coords, height)
        if profile is None:
            continue
        xy, offsets, ground = profile
        length = offsets[-1]
        if length <= 0:
            continue
        # A straight profile across ravines and rivers, with a lower bound for
        # local terrain clearance. Use the same vertical datum as the ground.
        lift = CLEARANCE * layer
        deck = np.maximum(np.interp(offsets, [0, length], ground[[0, -1]]), ground) + lift
        # Match shared raised endpoints. At a dead end without a connected
        # approach, ease toward the DEM within the mapped way.
        for side, coords_at_end in enumerate((coords, coords[::-1])):
            point, inward = coords_at_end[:2]
            adjacent = [road_layer(tag) for other, _, tag, _ in endpoints[tuple(point)] if other != ident]
            highest = max([layer, *adjacent])
            distance = offsets if side == 0 else length - offsets
            if any(other > 0 for other in adjacent):
                if highest > layer:
                    deck += CLEARANCE * (highest - layer) * ramp_weight(np.clip(1 - distance / min(70, length * 0.48), 0, 1))
                continue
            visited = {ident}
            connection = approach(visited, kind, tags, point, inward)
            target = max(RAMP, lift * 17)
            sections = []
            accumulated = 0
            while connection and accumulated < target:
                next_id, ramp_kind, ramp_tags, ramp_coords = connection
                visited.add(next_id)
                route = LineString(ramp_coords)
                ramp_length = min(route.length, target - accumulated)
                if ramp_length < 0.1:
                    break
                ramp = samples(list(substring(route, 0, ramp_length).coords), height)
                if ramp is None or ramp[1][-1] <= 0:
                    break
                ramp_xy, run, ramp_ground = ramp
                sections.append((ramp_kind, ramp_tags, ramp_xy, accumulated + run, ramp_ground))
                accumulated += run[-1]
                connection = approach(visited, ramp_kind, ramp_tags, ramp_coords[-1], ramp_coords[-2])
            if sections and accumulated >= 12:
                for ramp_kind, ramp_tags, ramp_xy, run, ramp_ground in sections:
                    ramp_y = ramp_ground + lift * ramp_weight(1 - run / accumulated)
                    save([ident, layer, ramp_kind, ramp_tags, width_for(ramp_kind, ramp_tags),
                          pack(ramp_xy, ramp_y)])
                continue
            easing = ramp_weight(np.clip(distance / min(RAMP, length * 0.49), 0, 1))
            deck = np.minimum(deck, ground + (deck - ground) * easing)
        main_spans.append((ident, layer, kind, tags, xy, offsets, deck))

    lines = [LineString(span[4]) for span in main_spans]
    tree = STRtree(lines)
    final = {}
    for index in sorted(range(len(lines)), key=lambda index: main_spans[index][1]):
        ident, layer, kind, tags, xy, offsets, deck = main_spans[index]
        line = lines[index]
        for other in tree.query(line, predicate="intersects"):
            if other not in final or main_spans[other][1] >= layer:
                continue
            _, below = final[other]
            overlap = line.intersection(lines[other])
            for point in crossing_points(overlap):
                run = line.project(point)
                if run < 3 or run > offsets[-1] - 3:
                    continue  # Shared endpoints are treated as connected junctions.
                lower = np.interp(lines[other].project(point), main_spans[other][5], below)
                needed = lower + CLEARANCE - np.interp(run, offsets, deck)
                if needed <= 0:
                    continue
                # Blend the added lift back into the ramps and connected ends.
                fade = np.where(offsets <= run,
                                np.clip((run - offsets) / min(135, run), 0, 1),
                                np.clip((offsets - run) / min(135, offsets[-1] - run), 0, 1))
                influence = 1 - ramp_weight(fade)
                weight = np.interp(run, offsets, influence)
                if weight > 0:
                    deck += influence * (needed / weight)
        final[index] = layer, deck
        save([ident, layer, kind, tags, width_for(kind, tags), pack(xy, deck)])
    return len(main_spans)


def crossing_points(geometry):
    if geometry.is_empty:
        return
    if geometry.geom_type == "Point":
        yield geometry
    elif geometry.geom_type == "LineString":
        for offset in (0.15, 0.5, 0.85):
            yield geometry.interpolate(offset, normalized=True)
    elif hasattr(geometry, "geoms"):
        for part in geometry.geoms:
            yield from crossing_points(part)


def power_records(tiles, supports, lines, height, size):
    mapped = {}
    for ident, (x, z, kind, length) in supports.items():
        key = math.floor(x / size), math.floor(z / size)
        y = height(x, z)
        if key in tiles and y is not None and math.isfinite(y):
            pole = [round(x, 2), round(z, 2), round(float(y), 2), length, kind]
            mapped[ident] = pole
            tiles[key].setdefault("poles", []).append(pole)
    span_count = 0
    seen = set()
    for nodes in lines:
        for a, b in zip(nodes, nodes[1:]):
            span = tuple(sorted((a, b)))
            if a not in mapped or b not in mapped or a == b or span in seen:
                continue
            seen.add(span)
            start, end = mapped[a], mapped[b]
            for key in distance_key([start[:2], end[:2]], 1, tiles, size):
                tiles[key].setdefault("wires", []).append([start[:4], end[:4]])
            span_count += 1
    return len(mapped), span_count
