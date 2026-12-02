import { Vector3 } from 'three';
import { clamp, MPH } from './geo.js';

const CANVAS = 320;
const CENTER = CANVAS / 2;
const MAP_RADIUS = 136;
const MAP_SCALE = 0.87;
const RANGE = Math.ceil(MAP_RADIUS / MAP_SCALE);
const CENTER_COLOR = '#efe7cc';
const ROAD_TYPES = new Set(['motorway', 'trunk', 'primary', 'secondary', 'tertiary']);
const FEATURE_COLORS = {
  water: '#a5d6ed', park: '#d0e5a9', quarry: '#e4c4a3',
  school: '#e0d4a8', church: '#e7cdaa', store: '#ecd3b0', poi: '#e2d9bf',
};

export function relativePoint(x, z, yaw) {
  const cos = Math.cos(yaw);
  const sin = Math.sin(yaw);
  return [-cos * x + sin * z, -sin * x - cos * z];
}

function mapPoint(x, z, sedan) {
  return relativePoint(x - sedan.x, z - sedan.z, sedan.yaw)
    .map(offset => CENTER + offset * MAP_SCALE);
}

function drawArc(ctx, from, to, radius, width, color) {
  ctx.beginPath();
  ctx.arc(CENTER, CENTER, radius, from, to);
  ctx.strokeStyle = color;
  ctx.lineWidth = width;
  ctx.lineCap = 'round';
  ctx.stroke();
}

function nearestOnRoad(points, x, z) {
  let nearest;
  let best = Infinity;
  for (let i = 1; i < points.length; i++) {
    const [ax, az] = points[i - 1];
    const [bx, bz] = points[i];
    const dx = bx - ax;
    const dz = bz - az;
    const length = Math.hypot(dx, dz);
    if (!length) continue;
    const t = clamp(((x - ax) * dx + (z - az) * dz) / (length * length), 0, 1);
    const distance = Math.hypot(ax + t * dx - x, az + t * dz - z);
    if (distance >= best) continue;
    best = distance;
    nearest = { x: ax + dx * t, z: az + dz * t, dx, dz, distance };
  }
  return nearest;
}

export class DrivingDisplay {
  constructor() {
    this.root = document.querySelector('#hud');
    this.speed = document.querySelector('#speed');
    this.limit = document.querySelector('#limit');
    this.street = document.querySelector('#street');
    this.ctx = document.querySelector('#minimap').getContext('2d');
    const worldLabels = document.querySelector('#world-labels');
    this.labels = Array.from({ length: 5 }, () => {
      const element = document.createElement('span');
      element.hidden = true;
      worldLabels.append(element);
      return element;
    });
    this.lastDraw = -Infinity;
    this.labelPosition = new Vector3();
  }

  draw(now, world, sedan, camera, viewport) {
    if (now - this.lastDraw < 33) return;
    this.lastDraw = now;
    const mph = Math.hypot(sedan.vx, sedan.vz) / MPH;
    this.speed.value = Math.floor(mph + 0.001);
    this.limit.value = Math.round(sedan.limit);
    const name = world.roadAt(sedan.x, sedan.z, sedan.yaw)?.name ?? 'Off named roads';
    this.street.textContent = name;
    this.street.title = name;
    const tiles = [...world.tilesNear(sedan.x, sedan.z, RANGE + 30)];
    this.drawMap(tiles, sedan, mph);
    this.drawWorldLabels(world, sedan, camera, viewport);
  }

  drawMap(tiles, sedan, mph) {
    const { ctx } = this;
    ctx.clearRect(0, 0, CANVAS, CANVAS);
    ctx.save();
    ctx.beginPath();
    ctx.arc(CENTER, CENTER, MAP_RADIUS, 0, 2 * Math.PI);
    ctx.clip();
    ctx.fillStyle = '#35392e';
    ctx.fillRect(0, 0, CANVAS, CANVAS);
    ctx.save();
    const cos = Math.cos(sedan.yaw) * MAP_SCALE;
    const sin = Math.sin(sedan.yaw) * MAP_SCALE;
    ctx.transform(-cos, -sin, sin, -cos, CENTER, CENTER);
    for (const { image, x, z, size } of tiles) {
      if (image) ctx.drawImage(image, x - sedan.x, z - sedan.z, size, size);
    }
    ctx.restore();
    ctx.fillStyle = '#141b1659';
    ctx.fillRect(0, 0, CANVAS, CANVAS);

    const roads = new Map();
    const places = [];
    for (const tile of tiles) {
      for (const [id, kind, tags, points] of tile.roads) {
        if (tags.name && ROAD_TYPES.has(kind)) roads.set(id, [tags.name, points]);
      }
      places.push(...(tile.places ?? []));
    }
    const candidates = [];
    const names = new Map();
    for (const [name, points] of roads.values()) {
      const p = nearestOnRoad(points, sedan.x, sedan.z);
      if (!p || p.distance > RANGE || (names.get(name)?.distance ?? Infinity) <= p.distance) continue;
      names.set(name, p);
    }
    for (const [name, p] of names) {
      const [dx, dz] = relativePoint(p.dx, p.dz, sedan.yaw);
      let angle = Math.atan2(dz, dx);
      if (angle > Math.PI / 2) angle -= Math.PI;
      if (angle < -Math.PI / 2) angle += Math.PI;
      const anchors = [0, 32, -32, 64, -64].map(offset => {
        const length = Math.hypot(p.dx, p.dz);
        return mapPoint(p.x + p.dx / length * offset, p.z + p.dz / length * offset, sedan);
      });
      candidates.push({ name, anchors, angle, color: '#f9e8be', road: true, priority: 1 });
    }
    for (const [, name, kind, large, x, z] of places) {
      candidates.push({ name, anchors: [mapPoint(x, z, sedan)], angle: 0,
        color: FEATURE_COLORS[kind], priority: large ? 0 : 2 });
    }
    this.drawNames(candidates);

    ctx.beginPath();
    ctx.moveTo(CENTER, CENTER - 10);
    ctx.lineTo(CENTER + 7, CENTER + 7);
    ctx.lineTo(CENTER, CENTER + 4);
    ctx.lineTo(CENTER - 7, CENTER + 7);
    ctx.closePath();
    ctx.fillStyle = CENTER_COLOR;
    ctx.strokeStyle = '#1a1c14';
    ctx.lineWidth = 3;
    ctx.stroke();
    ctx.fill();
    ctx.restore();

    const from = Math.PI * 0.78;
    const sweep = Math.PI * 1.44;
    const ratio = clamp(mph / Math.max(1, sedan.limit), 0, 1);
    drawArc(ctx, from, from + sweep, 147, 12, '#1e231b');
    if (ratio > 0.002) {
      const hue = 47 * (1 - clamp((ratio - 0.58) / 0.42, 0, 1));
      drawArc(ctx, from, from + sweep * ratio, 147, 7, `hsl(${hue} 86% 62%)`);
    }
  }

  drawNames(candidates) {
    const { ctx } = this;
    const used = [
      [CENTER - 15, CENTER - 15, CENTER + 15, CENTER + 15],
      [CENTER - 41, 219, CENTER + 41, 294],
      [249, 48, 304, 103],
    ];
    const names = new Set();
    candidates.sort((a, b) => a.priority - b.priority);
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.lineJoin = 'round';
    for (const label of candidates) {
      if (names.has(label.name)) continue;
      ctx.font = label.road ? '600 12px system-ui' : '700 13px system-ui';
      const width = Math.min(120, ctx.measureText(label.name).width) + 6;
      const cos = Math.abs(Math.cos(label.angle));
      const sin = Math.abs(Math.sin(label.angle));
      const halfX = (width * cos + 15 * sin) / 2;
      const halfY = (width * sin + 15 * cos) / 2;
      for (const [x, y] of label.anchors) {
        if (Math.hypot(Math.abs(x - CENTER) + halfX, Math.abs(y - CENTER) + halfY) > MAP_RADIUS - 3) continue;
        const box = [x - halfX, y - halfY, x + halfX, y + halfY];
        if (used.some(other => box[0] < other[2] && box[2] > other[0] && box[1] < other[3] && box[3] > other[1])) continue;
        used.push(box);
        names.add(label.name);
        ctx.save();
        ctx.translate(x, y);
        ctx.rotate(label.angle);
        ctx.strokeStyle = '#171a15';
        ctx.fillStyle = label.color;
        ctx.lineWidth = 3;
        ctx.strokeText(label.name, 0, 0, 120);
        ctx.fillText(label.name, 0, 0, 120);
        ctx.restore();
        break;
      }
    }
  }

  drawWorldLabels(world, sedan, camera, viewport) {
    const visible = [];
    camera.updateMatrixWorld(true);
    const width = viewport.clientWidth;
    const height = viewport.clientHeight;
    for (const tile of world.tilesNear(sedan.x, sedan.z, 340)) {
      for (const [, name, kind, large, x, z] of tile.places ?? []) {
        const distance = Math.hypot(sedan.x - x, sedan.z - z);
        if (!large || distance > 340 || distance < 12) continue;
        const ground = world.height(x, z);
        if (ground === undefined) continue;
        const p = this.labelPosition.set(x, ground + (kind === 'water' || kind === 'park' ? 6 : 12), z).project(camera);
        if (p.z <= 0 || p.z >= 1 || Math.abs(p.x) > 0.88 || p.y < -0.50 || p.y > 0.79) continue;
        visible.push({ name, kind, distance, x: (p.x + 1) * width / 2, y: (1 - p.y) * height / 2 });
      }
    }
    visible.sort((a, b) => a.distance - b.distance);
    const selected = [];
    for (const entry of visible) {
      if (selected.some(other => other.name === entry.name
        || (Math.abs(other.x - entry.x) < 155 && Math.abs(other.y - entry.y) < 32))) continue;
      selected.push(entry);
      if (selected.length === this.labels.length) break;
    }
    for (let index = 0; index < this.labels.length; index++) {
      const element = this.labels[index];
      const entry = selected[index];
      element.hidden = !entry;
      if (!entry) continue;
      element.textContent = entry.name;
      element.style.color = FEATURE_COLORS[entry.kind];
      element.style.left = `${entry.x}px`;
      element.style.top = `${entry.y}px`;
      element.style.opacity = String(clamp((345 - entry.distance) / 115, 0.18, 1));
    }
  }

  reset() {
    for (const label of this.labels) label.hidden = true;
    this.lastDraw = -Infinity;
  }
}
