import { clamp } from './geo.js';

export function elevated(tags) {
  const tunnel = tags.tunnel && !['no', 'false', '0'].includes(tags.tunnel);
  const bridge = tags.bridge && !['no', 'false', '0'].includes(tags.bridge);
  return !tunnel && (bridge || Number(tags.layer) > 0);
}

export function deckSegments(tile) {
  const result = [];
  for (const [id, layer, kind, tags, width, points] of tile.decks ?? []) {
    for (let i = 1; i < points.length; i++) {
      const [ax, az, ay] = points[i - 1];
      const [bx, bz, by] = points[i];
      const dx = bx - ax;
      const dz = bz - az;
      const squared = dx * dx + dz * dz;
      if (!squared) continue;
      result.push({ id, layer, kind, tags, halfWidth: width / 2, ax, az, ay, bx, bz, by, dx, dz, squared });
    }
  }
  return result;
}

export function pickDeck(segments, x, z, yaw, terrain, previous) {
  let best;
  for (const segment of segments ?? []) {
    const { id, ax, az, ay, by, dx, dz, squared, halfWidth } = segment;
    const fraction = ((x - ax) * dx + (z - az) * dz) / squared;
    const length = Math.sqrt(squared);
    if (fraction < -0.65 / length || fraction > 1 + 0.65 / length) continue;
    const t = clamp(fraction, 0, 1);
    const px = ax + dx * t;
    const pz = az + dz * t;
    const lateral = Math.hypot(x - px, z - pz);
    if (lateral > halfWidth + 0.18) continue;
    const y = ay + (by - ay) * t;
    const heading = Math.atan2(dx, dz);
    const alignment = Math.abs(Math.cos(yaw - heading));
    const same = previous?.id === id;
    // A new surface must meet the current one at the same elevation and
    // approach direction. A crossing alone cannot put a car on a bridge.
    const difference = Math.abs(y - (previous?.y ?? terrain));
    if (!same && (difference > 0.60 || alignment < 0.72)) continue;
    if (same && difference > 1.25) continue;
    const score = (same ? 0 : 10) + difference * 2 + (1 - alignment) + lateral * 0.04;
    if (!best || score < best.score) best = { id, y, heading, px, pz, lateral, segment, score };
  }
  return best;
}
