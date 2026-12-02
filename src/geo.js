export const MPH = 0.44704;
export const clamp = (value, min, max) => Math.max(min, Math.min(max, value));

export function sampleHeight(tile, x, z) {
  const { size, step, heights } = tile;
  const cells = size / step;
  const col = clamp((x - tile.x) / step, 0, cells);
  const row = clamp((z - tile.z) / step, 0, cells);
  const i = Math.min(cells - 1, Math.floor(col));
  const j = Math.min(cells - 1, Math.floor(row));
  const u = col - i;
  const v = row - j;
  const index = j * (cells + 1) + i;
  const a = heights[index];
  const b = heights[index + 1];
  const c = heights[index + cells + 1];
  const d = heights[index + cells + 2];
  return (u + v <= 1
    ? a + u * (b - a) + v * (c - a)
    : d + (1 - u) * (c - d) + (1 - v) * (b - d)) / 100;
}

export function speedLimit(kind, tags, forward) {
  const directional = tags[forward ? 'maxspeed:forward' : 'maxspeed:backward'];
  for (const value of [directional, tags.maxspeed]) {
    const match = /^\s*(\d+(?:\.\d+)?)\s*(mph|km\/?h|kph)?\s*$/i.exec(value ?? '');
    if (match && Number(match[1]) > 0) {
      return Number(match[1]) * (match[2]?.toLowerCase() === 'mph' ? 1 : 1 / 1.609344);
    }
  }
  if (kind === 'motorway') return 65;
  if (kind === 'trunk') return 60;
  if (kind === 'primary') return 40;
  if (kind === 'secondary' || kind === 'tertiary' || kind.endsWith('_link')) return 35;
  return 25;
}

export function roadWidth(kind, tags) {
  const explicit = /^\s*(\d+(?:\.\d+)?)\s*m?\s*$/.exec(tags.width ?? '');
  if (explicit) return clamp(Number(explicit[1]), 2, 32);
  const lanes = Number(tags.lanes);
  if (Number.isInteger(lanes) && lanes > 0) return clamp(lanes * 3.3 + 0.6, 3, 32);
  if (kind === 'motorway' || kind === 'trunk') return 10;
  if (kind === 'service' || kind.endsWith('_link')) return 4.5;
  return 6.8;
}

export function buildingHeight(tags) {
  const match = /^\s*(\d+(?:\.\d+)?)\s*(m|ft|feet|')?\s*$/i.exec(tags.height ?? '');
  if (match && Number(match[1]) > 0) {
    return Number(match[1]) * (!match[2] || match[2].toLowerCase() === 'm' ? 1 : 0.3048);
  }
  const imperial = /^\s*(\d+)\s*'\s*(\d+(?:\.\d+)?)\s*"\s*$/.exec(tags.height ?? '');
  if (imperial) return Number(imperial[1]) * 0.3048 + Number(imperial[2]) * 0.0254;
  const levels = Number(tags['building:levels']);
  return Number.isFinite(levels) && levels > 0 ? levels * 3.1 : 5.8;
}

export function inRing(x, z, ring) {
  let inside = false;
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
    const [ax, az] = ring[i];
    const [bx, bz] = ring[j];
    if ((az > z) !== (bz > z) && x < (bx - ax) * (z - az) / (bz - az) + ax) inside = !inside;
  }
  return inside;
}

export function inPolygon(x, z, rings) {
  return inRing(x, z, rings[0]) && !rings.slice(1).some(ring => inRing(x, z, ring));
}

export function bounds(points) {
  let left = Infinity;
  let top = Infinity;
  let right = -Infinity;
  let bottom = -Infinity;
  for (const [x, z] of points) {
    left = Math.min(left, x);
    right = Math.max(right, x);
    top = Math.min(top, z);
    bottom = Math.max(bottom, z);
  }
  return [left, top, right, bottom];
}

export function overlaps(a, b) {
  return a[0] <= b[2] && a[2] >= b[0] && a[1] <= b[3] && a[3] >= b[1];
}

function crosses(a, b, c, d) {
  const rx = b[0] - a[0];
  const rz = b[1] - a[1];
  const sx = d[0] - c[0];
  const sz = d[1] - c[1];
  const det = rx * sz - rz * sx;
  if (Math.abs(det) < 1e-9) return false;
  const x = c[0] - a[0];
  const z = c[1] - a[1];
  const t = (x * sz - z * sx) / det;
  const u = (x * rz - z * rx) / det;
  return t >= 0 && t <= 1 && u >= 0 && u <= 1;
}

export function touchesBuilding(rectangle, rings) {
  if (rectangle.some(([x, z]) => inPolygon(x, z, rings))) return true;
  for (const ring of rings) {
    for (let i = 0; i < ring.length; i++) {
      if (inRing(...ring[i], rectangle)) return true;
      for (let j = 0; j < rectangle.length; j++) {
        if (crosses(ring[i], ring[(i + 1) % ring.length], rectangle[j], rectangle[(j + 1) % 4])) return true;
      }
    }
  }
  return false;
}

export function carRectangle(x, z, yaw) {
  const s = Math.sin(yaw);
  const c = Math.cos(yaw);
  return [[-0.94, -2.28], [0.94, -2.28], [0.94, 2.28], [-0.94, 2.28]]
    .map(([u, v]) => [x + u * c + v * s, z - u * s + v * c]);
}
