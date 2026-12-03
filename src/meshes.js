import * as THREE from 'three';
import { bounds, buildingHeight, inPolygon, overlaps, roadWidth, sampleHeight } from './geo.js';
import { addTrees, brickFacade, buildingStyle, concreteFacade, noise } from './structures.js';

const material = new THREE.MeshLambertMaterial({ vertexColors: true, side: THREE.DoubleSide });
const palettes = [0x746e58, 0x71765b, 0x535c45, 0x555f5e].map(hex => new THREE.Color(hex));
const asphalt = new THREE.Color(0x4f4d49);
const paint = new THREE.Color(0xa79971);

function mesh(positions, colors) {
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute('position', new THREE.Float32BufferAttribute(positions, 3));
  geometry.setAttribute('color', new THREE.Float32BufferAttribute(colors, 3));
  geometry.computeVertexNormals();
  return new THREE.Mesh(geometry, material);
}

function batch(surface) {
  const positions = [];
  const colors = [];
  const coordinates = [];
  return {
    triangle(a, b, c, color, uv) {
      positions.push(...a, ...b, ...c);
      for (let i = 0; i < 3; i++) colors.push(color.r, color.g, color.b);
      if (uv) coordinates.push(...uv);
    },
    addTo(group) {
      if (!positions.length) return;
      const object = mesh(positions, colors);
      if (surface) {
        object.material = surface;
        object.geometry.setAttribute('uv', new THREE.Float32BufferAttribute(coordinates, 2));
      }
      group.add(object);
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
      result.push([a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t]);
    }
  }
  return result;
}

function roadSurface(target, tile, vertices, color, lift) {
  const rectangle = bounds(vertices);
  const { x, z, size, step } = tile;
  const cells = size / step;
  const firstCol = Math.max(0, Math.floor((rectangle[0] - x) / step));
  const firstRow = Math.max(0, Math.floor((rectangle[1] - z) / step));
  const lastCol = Math.min(cells - 1, Math.floor((rectangle[2] - x) / step));
  const lastRow = Math.min(cells - 1, Math.floor((rectangle[3] - z) / step));

  function drape(polygon) {
    const points = polygon.map(([px, pz]) => [px, sampleHeight(tile, px, pz) + lift, pz]);
    for (let i = 1; i + 1 < points.length; i++) {
      target.triangle(points[0], points[i], points[i + 1], color);
    }
  }

  for (let row = firstRow; row <= lastRow; row++) {
    for (let col = firstCol; col <= lastCol; col++) {
      const left = x + col * step;
      const top = z + row * step;
      let polygon = clip(vertices, p => p[0] - left);
      polygon = clip(polygon, p => left + step - p[0]);
      polygon = clip(polygon, p => p[1] - top);
      polygon = clip(polygon, p => top + step - p[1]);
      const diagonal = left + top + step;
      drape(clip(polygon, p => diagonal - p[0] - p[1]));
      drape(clip(polygon, p => p[0] + p[1] - diagonal));
    }
  }
}

function normal(a, b) {
  const dx = b[0] - a[0];
  const dz = b[1] - a[1];
  const length = Math.hypot(dx, dz);
  return [dz / length, -dx / length];
}

function roads(tile, target) {
  const tint = new THREE.Color();
  const tileBounds = [tile.x, tile.z, tile.x + tile.size, tile.z + tile.size];
  for (const [, kind, tags, coordinates] of tile.roads) {
    const width = roadWidth(kind, tags);
    const points = coordinates.filter(([x, z], i) => !i || x !== coordinates[i - 1][0] || z !== coordinates[i - 1][1]);
    if (points.length < 2) continue;
    const normals = points.slice(1).map((b, i) => normal(points[i], b));
    const joins = points.map((_, i) => {
      const a = normals[Math.max(0, i - 1)];
      const b = normals[Math.min(normals.length - 1, i)];
      const scale = Math.max(0.65, 1 + a[0] * b[0] + a[1] * b[1]);
      return [(a[0] + b[0]) / scale, (a[1] + b[1]) / scale];
    });
    let distance = 0;
    for (let i = 0; i < points.length - 1; i++) {
      const a = points[i];
      const b = points[i + 1];
      const dx = b[0] - a[0];
      const dz = b[1] - a[1];
      const len = Math.hypot(dx, dz);
      const startDistance = distance;
      distance += len;
      const margin = width * 1.2;
      if (!overlaps(tileBounds, [
        Math.min(a[0], b[0]) - margin, Math.min(a[1], b[1]) - margin,
        Math.max(a[0], b[0]) + margin, Math.max(a[1], b[1]) + margin,
      ])) continue;
      const count = Math.ceil(len / 2.5);
      const edge = (t, w) => [
        a[0] + dx * t + w * THREE.MathUtils.lerp(joins[i][0], joins[i + 1][0], t),
        a[1] + dz * t + w * THREE.MathUtils.lerp(joins[i][1], joins[i + 1][1], t),
      ];
      for (let j = 0; j < count; j++) {
        const u = j / count;
        const v = (j + 1) / count;
        const half = width / 2;
        tint.copy(asphalt).multiplyScalar(0.94 + noise(a[0] + dx * u, a[1] + dz * u) * 0.12);
        roadSurface(target, tile, [edge(u, -half), edge(v, -half), edge(v, half), edge(u, half)], tint, 0.10);
        const marked = ['motorway', 'trunk', 'primary', 'secondary', 'tertiary'].includes(kind);
        if (marked && Math.floor((startDistance + len * u) / 4) % 2 === 0) {
          roadSurface(target, tile, [edge(u, -0.07), edge(v, -0.07), edge(v, 0.07), edge(u, 0.07)], paint, 0.12);
        }
      }
    }
  }
}

function buildings(tile, roofs, brick, concrete) {
  const tint = new THREE.Color();
  for (const [, , tags, polygon, foundation, detail] of tile.buildings) {
    const [outer, ...holes] = polygon;
    const height = detail?.[0] ?? buildingHeight(tags);
    const { residential, wall, roof, ridge, halfWidth, rise } = buildingStyle(outer, tags, height, detail?.[1]);
    const facade = residential ? brick : concrete;
    const eaves = foundation + height - rise;
    const wallBase = foundation - 0.65;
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
      const positive = triangle.some(point => ridge(point) > 0);
      const negative = triangle.some(point => ridge(point) < 0);
      const slopes = rise && positive && negative
        ? [clip(triangle, ridge), clip(triangle, point => -ridge(point))] : [triangle];
      for (const face of slopes) {
        for (let i = 1; i < face.length - 1; i++) {
          roofs.triangle(top(face[0]), top(face[i]), top(face[i + 1]), roof);
        }
      }
    }
    for (const ring of polygon) {
      for (let i = 0; i < ring.length; i++) {
        const a = ring[i];
        const b = ring[(i + 1) % ring.length];
        const length = Math.hypot(b[0] - a[0], b[1] - a[1]);
        if (length < 0.01) continue;
        const offset = (noise(...a) - 0.5) * 0.45;
        const scale = residential ? 7.9 : 10.5;
        const floor = residential ? 3.05 : 3.6;
        tint.copy(wall).multiplyScalar(0.86 + 0.23 * noise(...a));
        const drawWall = (p, q, start, end) => {
          const pTop = top(p);
          const qTop = top(q);
          const pBase = [p[0], wallBase, p[1]];
          const qBase = [q[0], wallBase, q[1]];
          const u = offset + start / scale;
          const v = offset + end / scale;
          const pEave = [p[0], eaves, p[1]];
          const qEave = [q[0], eaves, q[1]];
          const vEave = (eaves - foundation) / floor;
          facade.triangle(pBase, pEave, qEave, tint, [u, 0, u, vEave, v, vEave]);
          facade.triangle(pBase, qEave, qBase, tint, [u, 0, v, vEave, v, 0]);
          // Use the brick-only part of the facade atlas for the gable ends.
          if (pTop[1] > eaves + 0.01) {
            facade.triangle(pEave, pTop, qTop, tint, [0.012, 0.031, 0.012, 0.15, 0.40, 0.15]);
          }
          if (qTop[1] > eaves + 0.01) {
            facade.triangle(pEave, qTop, qEave, tint, [0.012, 0.031, 0.40, 0.15, 0.40, 0.031]);
          }
        };
        const p = ridge(a);
        const q = ridge(b);
        if (rise && p * q < 0) {
          const t = p / (p - q);
          const mid = [THREE.MathUtils.lerp(a[0], b[0], t), THREE.MathUtils.lerp(a[1], b[1], t)];
          drawWall(a, mid, 0, length * t);
          drawWall(mid, b, length * t, length);
        } else {
          drawWall(a, b, 0, length);
        }
      }
    }
  }
}

export function buildTile(tile) {
  const group = new THREE.Group();
  tile.ground = ground(tile);
  group.add(tile.ground);
  const roadBatch = batch();
  roads(tile, roadBatch);
  roadBatch.addTo(group);
  tile.roadMesh = group.children[1];
  const roofs = batch();
  const brick = batch(brickFacade);
  const concrete = batch(concreteFacade);
  buildings(tile, roofs, brick, concrete);
  roofs.addTo(group);
  brick.addTo(group);
  concrete.addTo(group);
  addTrees(tile, group);
  return group;
}

export function disposeTile(group) {
  for (const child of group.children) {
    if (child.isInstancedMesh) child.dispose();
    else child.geometry.dispose();
  }
  group.removeFromParent();
}

const translucentRoad = new THREE.MeshLambertMaterial({
  vertexColors: true, side: THREE.DoubleSide, transparent: true, opacity: 0.29, depthWrite: false,
});

export function applyImagery(tile, image) {
  const texture = new THREE.Texture(image);
  texture.flipY = false;
  texture.colorSpace = THREE.SRGBColorSpace;
  texture.anisotropy = 8;
  texture.needsUpdate = true;
  tile.ground.material = new THREE.MeshBasicMaterial({ map: texture, color: 0xf7f4eb });
  if (tile.roadMesh) tile.roadMesh.material = translucentRoad;
  tile.image = image;
}

export function disposeImagery(tile) {
  if (!tile.image) return;
  tile.ground.material.map.dispose();
  tile.ground.material.dispose();
  tile.image.close();
}
