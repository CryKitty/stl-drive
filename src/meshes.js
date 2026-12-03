import * as THREE from 'three';
import { mergeGeometries } from 'three/addons/utils/BufferGeometryUtils.js';
import { bounds, buildingHeight, inPolygon, overlaps, sampleHeight } from './geo.js';
import { deckSegments } from './decks.js';
import { addUtilities } from './utilities.js';
import { addTrees, buildingStyle, noise } from './structures.js';

const material = new THREE.MeshLambertMaterial({ vertexColors: true, side: THREE.DoubleSide });
const palettes = [0x746e58, 0x71765b, 0x535c45, 0x555f5e].map(hex => new THREE.Color(hex));


function mesh(positions, colors) {
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute('position', new THREE.Float32BufferAttribute(positions, 3));
  geometry.setAttribute('color', new THREE.Float32BufferAttribute(colors, 3));
  geometry.computeVertexNormals();
  return new THREE.Mesh(geometry, material);
}

function batch() {
  const positions = [];
  const colors = [];
  const coordinates = [];
  return {
    triangle(a, b, c, color, uv) {
      positions.push(...a, ...b, ...c);
      for (let i = 0; i < 3; i++) colors.push(color.r, color.g, color.b);
      if (uv) coordinates.push(...uv);
    },
    mesh() {
      if (!positions.length) return undefined;
      const object = mesh(positions, colors);
      if (coordinates.length) object.geometry.setAttribute('uv', new THREE.Float32BufferAttribute(coordinates, 2));
      return object;
    },
  };
}

function ground(tile) {
  const { size, step, heights } = tile;
  const cells = size / step;
  const zones = tile.land.map(([type, rings]) => ({ type, rings, bounds: bounds(rings[0]) }))
    .sort((a, b) => b.type - a.type);
  const positions = [];
  const colors = [];
  const indices = [];
  const uv = [];
  const tint = new THREE.Color();
  for (let j = 0; j <= cells; j++) {
    for (let i = 0; i <= cells; i++) {
      const x = tile.x + i * step;
      const z = tile.z + j * step;
      const index = j * (cells + 1) + i;
      positions.push(x, heights[index] / 100, z);
      uv.push(i / cells, j / cells);
      const probeX = Math.min(tile.x + size - 0.01, Math.max(tile.x + 0.01, x));
      const probeZ = Math.min(tile.z + size - 0.01, Math.max(tile.z + 0.01, z));
      const zone = zones.find(zone => overlaps(zone.bounds, [probeX, probeZ, probeX, probeZ])
        && inPolygon(probeX, probeZ, zone.rings));
      tint.copy(palettes[zone?.type ?? 0]).multiplyScalar(0.87 + noise(x, z) * 0.24);
      colors.push(tint.r, tint.g, tint.b);
      if (i < cells && j < cells) {
        const next = index + cells + 1;
        indices.push(index, next, index + 1, index + 1, next, next + 1);
      }
    }
  }
  const terrain = mesh(positions, colors);
  terrain.geometry.setIndex(indices);
  terrain.geometry.setAttribute("uv", new THREE.Float32BufferAttribute(uv, 2));
  terrain.geometry.computeVertexNormals();
  return terrain;
}

function clip(vertices, distance) {
  const result = [];
  for (let i = 0; i < vertices.length; i++) {
    const a = vertices[i];
    const b = vertices[(i + 1) % vertices.length];
    const da = distance(a);
    const db = distance(b);
    const aInside = da >= 0;
    const bInside = db >= 0;
    if (aInside) result.push(a);
    if (aInside !== bInside) {
      const t = da / (da - db);
      result.push(a.map((value, index) => value + (b[index] - value) * t));
    }
  }
  return result;
}

function deckMesh(tile) {
  const batchDeck = batch();
  const deckColor = new THREE.Color(0x848178);
  const barrierColor = new THREE.Color(0x9d998b);
  const sideColor = new THREE.Color(0x77736c);
  const texture = point => [(point[0] - tile.x) / tile.size, (point[1] - tile.z) / tile.size];
  function face(points, tint) {
    const minX = Math.min(...points.map(point => point[0]));
    const maxX = Math.max(...points.map(point => point[0]));
    const minZ = Math.min(...points.map(point => point[1]));
    const maxZ = Math.max(...points.map(point => point[1]));
    if (minX > tile.x + tile.size || maxX < tile.x || minZ > tile.z + tile.size || maxZ < tile.z) return;
    let polygon = clip(points, p => p[0] - tile.x);
    polygon = clip(polygon, p => tile.x + tile.size - p[0]);
    polygon = clip(polygon, p => p[1] - tile.z);
    polygon = clip(polygon, p => tile.z + tile.size - p[1]);
    const vertex = ([x, z, y]) => [x, y, z];
    for (let i = 1; i < polygon.length - 1; i++) {
      const corners = [polygon[0], polygon[i], polygon[i + 1]];
      batchDeck.triangle(...corners.map(vertex), tint, corners.flatMap(texture));
    }
  }
  const segments = deckSegments(tile);
  for (let i = 0; i < segments.length; i++) {
    const { id, ax, az, ay, bx, bz, by, dx, dz, squared, halfWidth } = segments[i];
    const neighbor = (other, x, z, incoming) => other?.id === id
      && (incoming ? other.bx === x && other.bz === z : other.ax === x && other.az === z);
    const length = Math.sqrt(squared);
    const normal = [dz / length, -dx / length];
    const join = other => {
      if (!other) return normal;
      const len = Math.sqrt(other.squared);
      const n = [other.dz / len, -other.dx / len];
      const divisor = Math.max(0.60, 1 + normal[0] * n[0] + normal[1] * n[1]);
      return [(normal[0] + n[0]) / divisor, (normal[1] + n[1]) / divisor];
    };
    const start = join(neighbor(segments[i - 1], ax, az, true) ? segments[i - 1] : undefined);
    const end = join(neighbor(segments[i + 1], bx, bz, false) ? segments[i + 1] : undefined);
    const edge = (x, z, y, n, w) => [x + n[0] * w, z + n[1] * w, y];
    const a = w => edge(ax, az, ay + 0.035, start, w);
    const b = w => edge(bx, bz, by + 0.035, end, w);
    face([a(-halfWidth), b(-halfWidth), b(halfWidth), a(halfWidth)], deckColor);
    for (const side of [-1, 1]) {
      const w = halfWidth * side;
      const inside = w - 0.23 * side;
      const height = (p, y) => [p[0], p[1], p[2] + y];
      const aGround = sampleHeight(tile, ax, az);
      const bGround = sampleHeight(tile, bx, bz);
      if (Math.max(ay - aGround, by - bGround) < 0.75) continue;
      const ah = Math.min(0.81, Math.max(0, ay - aGround - 0.55));
      const bh = Math.min(0.81, Math.max(0, by - bGround - 0.55));
      face([height(a(w), ah), height(b(w), bh), height(b(inside), bh), height(a(inside), ah)], barrierColor);
      face([height(a(w), -0.40), height(b(w), -0.40), height(b(w), bh), height(a(w), ah)], sideColor);
      face([a(inside), b(inside), height(b(inside), bh), height(a(inside), ah)], barrierColor);
    }
  }
  return batchDeck.mesh();
}

function buildings(tile, target) {
  const tint = new THREE.Color();
  for (const [, , tags, polygon, foundation, detail] of tile.buildings) {
    const [outer, ...holes] = polygon;
    const height = detail?.[0] ?? buildingHeight(tags);
    const { wall, roof, ridge, halfWidth, rise } = buildingStyle(outer, tags, height, detail?.[1], detail?.[2]);
    const eaves = foundation + height - rise;
    const vector = ring => ring.map(([x, z]) => new THREE.Vector2(x, z));
    const faces = THREE.ShapeUtils.triangulateShape(vector(outer), holes.map(vector));
    const vertices = polygon.flat();
    const top = point => {
      const [x, z] = point;
      const pitch = rise ? rise * Math.max(0, 1 - Math.abs(ridge(point)) / halfWidth) : 0;
      return [x, eaves + pitch, z];
    };
    for (const [a, b, c] of faces) {
      const triangle = [vertices[c], vertices[b], vertices[a]];
      const split = rise && triangle.some(point => ridge(point) > 0) && triangle.some(point => ridge(point) < 0);
      const slopes = split ? [clip(triangle, ridge), clip(triangle, point => -ridge(point))] : [triangle];
      for (const face of slopes) {
        for (let i = 1; i < face.length - 1; i++) target.triangle(top(face[0]), top(face[i]), top(face[i + 1]), roof);
      }
    }
    const base = ([x, z]) => [x, foundation - 0.65, z];
    for (const ring of polygon) {
      for (let i = 0; i < ring.length; i++) {
        const a = ring[i];
        const b = ring[(i + 1) % ring.length];
        tint.copy(wall);
        const draw = (p, q) => {
          target.triangle(base(p), top(p), top(q), tint);
          target.triangle(base(p), top(q), base(q), tint);
        };
        const p = ridge(a);
        const q = ridge(b);
        if (rise && p * q < 0) {
          const t = p / (p - q);
          const middle = a.map((value, index) => THREE.MathUtils.lerp(value, b[index], t));
          draw(a, middle);
          draw(middle, b);
        } else draw(a, b);
      }
    }
  }
}

export function buildTile(tile) {
  const group = new THREE.Group();
  tile.ground = ground(tile);
  const bridge = deckMesh(tile);
  if (bridge) {
    const indexed = tile.ground.geometry;
    const groundGeometry = indexed.toNonIndexed();
    const groundVertices = groundGeometry.getAttribute('position').count;
    tile.ground.geometry = mergeGeometries([groundGeometry, bridge.geometry]);
    tile.ground.userData.groundVertices = groundVertices;
    groundGeometry.dispose();
    indexed.dispose();
    bridge.geometry.dispose();
  }
  group.add(tile.ground);
  const structures = batch();
  buildings(tile, structures);
  const blocks = structures.mesh();
  if (blocks) group.add(blocks);
  addTrees(tile, group);
  addUtilities(tile, group);
  for (const child of group.children) {
    child.geometry.computeBoundingSphere();
  }
  return group;
}

export function disposeTile(group) {
  for (const child of group.children) {
    if (child.isInstancedMesh) child.dispose();
    else child.geometry.dispose();
  }
  group.removeFromParent();
}

function newPhoto(image) {
  const texture = new THREE.Texture(image);
  texture.flipY = false;
  texture.colorSpace = THREE.SRGBColorSpace;
  texture.anisotropy = 8;
  texture.needsUpdate = true;
  return texture;
}

export function applyImagery(tile, image) {
  const texture = newPhoto(image);
  const color = tile.ground.geometry.getAttribute('color');
  const groundVertices = tile.ground.userData.groundVertices ?? color.count;
  for (let i = 0; i < groundVertices; i++) color.setXYZ(i, 1, 1, 1);
  for (let i = groundVertices; i < color.count; i++) {
    const shade = 0.72 + color.getX(i) * 0.56;
    color.setXYZ(i, shade, shade, shade);
  }
  color.needsUpdate = true;
  tile.ground.material = new THREE.MeshBasicMaterial({ map: texture, color: 0xf7f4eb, vertexColors: true, side: THREE.DoubleSide });
  tile.baseTexture = texture;
  tile.image = image;
}

export function applyDetail(tile, image) {
  tile.detailImage = image;
  tile.detailTexture = newPhoto(image);
  tile.ground.material.map = tile.detailTexture;
}

export function disposeDetail(tile) {
  if (!tile.detailImage) return;
  tile.ground.material.map = tile.baseTexture;
  tile.detailTexture.dispose();
  tile.detailImage.close();
  delete tile.detailImage;
  delete tile.detailTexture;
}

export function disposeImagery(tile) {
  if (!tile.image) return;
  disposeDetail(tile);
  tile.baseTexture.dispose();
  tile.ground.material.dispose();
  tile.image.close();
}
