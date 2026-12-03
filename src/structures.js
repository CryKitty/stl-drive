import * as THREE from 'three';
import { mergeGeometries } from 'three/addons/utils/BufferGeometryUtils.js';
import { sampleHeight } from './geo.js';

const RESIDENTIAL = [0xb37056, 0x90574a, 0xb28970, 0x9e6553, 0xb18871, 0xaaa292, 0xab8a72];
const COMMERCIAL = [0xa59e8b, 0xa1a9a5, 0x9d9689, 0x979a94, 0xb3a28a];
const ROOFS = [0x59554f, 0x514849, 0x675d53, 0x676860, 0x484a45];
const FLAT_TYPES = new Set(['retail', 'commercial', 'industrial', 'warehouse', 'office', 'school',
  'hospital', 'supermarket', 'apartments', 'hangar', 'public', 'parking']);

export function noise(x, z) {
  const n = Math.sin(x * 127.1 + z * 311.7) * 43758.5453;
  return n - Math.floor(n);
}

function facadeTexture(brick) {
  const width = 96;
  const height = 48;
  const pixels = new Uint8Array(width * height * 4);
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      const offset = (y * width + x) * 4;
      const fleck = noise(x + (brick ? 37 : 0), y) * 15;
      const row = Math.floor(y / 4);
      const mortar = brick && (y % 4 === 0 || (x + (row % 2) * 6) % 12 === 0);
      const joint = !brick && (x % 24 < 2 || y === 1 || y === 47);
      let base = mortar ? 181 : joint ? 156 : 221;
      const unit = x % (brick ? 48 : 24);
      const window = brick ? unit >= 12 && unit <= 36 && y >= 16 && y <= 35
        : unit >= 3 && unit <= 20 && y >= 10 && y <= 40;
      const door = brick && x >= 81 && x <= 92 && y < 26;
      let light = base + fleck;
      let blue = light;
      if (window || door) {
        const frame = brick ? (unit === 12 || unit === 36 || y === 16 || y === 35 || y === 25 || unit === 24)
          : unit === 3 || unit === 20 || y === 10 || y === 40 || unit === 12;
        light = frame && !door ? 196 : 54 + y * 1.04 + fleck;
        blue = light + (frame ? 0 : 22);
      }
      pixels[offset] = light;
      pixels[offset + 1] = light;
      pixels[offset + 2] = blue;
      pixels[offset + 3] = 255;
    }
  }
  const texture = new THREE.DataTexture(pixels, width, height);
  texture.colorSpace = THREE.SRGBColorSpace;
  texture.wrapS = THREE.RepeatWrapping;
  texture.wrapT = THREE.RepeatWrapping;
  texture.magFilter = THREE.LinearFilter;
  texture.minFilter = THREE.LinearMipmapLinearFilter;
  texture.generateMipmaps = true;
  texture.anisotropy = 4;
  texture.needsUpdate = true;
  return texture;
}

export const brickFacade = new THREE.MeshLambertMaterial({
  map: facadeTexture(true), vertexColors: true, side: THREE.DoubleSide,
});
export const concreteFacade = new THREE.MeshLambertMaterial({
  map: facadeTexture(false), vertexColors: true, side: THREE.DoubleSide,
});

export function buildingStyle(outer, tags, height, rgb) {
  let twiceArea = 0;
  let longest = 0;
  let dx = 1;
  let dz = 0;
  for (let i = 0; i < outer.length; i++) {
    const [x, z] = outer[i];
    const [nextX, nextZ] = outer[(i + 1) % outer.length];
    twiceArea += x * nextZ - nextX * z;
    const length = Math.hypot(nextX - x, nextZ - z);
    if (length > longest) {
      longest = length;
      dx = (nextX - x) / length;
      dz = (nextZ - z) / length;
    }
  }
  const residential = Math.abs(twiceArea) <= 930 && height <= 13 && !FLAT_TYPES.has(tags.building)
    && !tags.shop && !['school', 'hospital', 'university'].includes(tags.amenity);
  const tone = noise(...outer[0]);
  const palette = residential ? RESIDENTIAL : COMMERCIAL;
  const wall = new THREE.Color(palette[Math.floor(tone * palette.length)]);
  if (tags['building:material'] === 'brick') wall.setHex(0xa46550);
  const roof = rgb ? new THREE.Color().setRGB(...rgb.map(v => v / 255), THREE.SRGBColorSpace)
    : new THREE.Color(ROOFS[Math.floor(tone * ROOFS.length)]);
  const across = ([x, z]) => -dz * x + dx * z;
  const profile = outer.map(across);
  const left = Math.min(...profile);
  const right = Math.max(...profile);
  const halfWidth = (right - left) / 2;
  const center = (left + right) / 2;
  const rise = residential && halfWidth >= 1.1
    ? Math.min(halfWidth * 0.40, height * 0.38, 3.5) : 0;
  return { residential, wall, roof, ridge: point => across(point) - center, halfWidth, rise };
}

function shadeTree(geometry, color) {
  const normal = geometry.getAttribute('normal');
  const colors = new Float32Array(normal.count * 3);
  const tint = new THREE.Color();
  for (let i = 0; i < normal.count; i++) {
    const light = normal.getX(i) * -0.35 + normal.getY(i) * 0.79 + normal.getZ(i) * -0.32;
    tint.copy(color).multiplyScalar(0.65 + Math.max(0, light) * 0.52);
    colors.set([tint.r, tint.g, tint.b], i * 3);
  }
  geometry.setAttribute('color', new THREE.BufferAttribute(colors, 3));
  return geometry;
}

const trunk = new THREE.CylinderGeometry(0.048, 0.095, 0.55, 5);
const bark = shadeTree(trunk.toNonIndexed().translate(0, 0.275, 0), new THREE.Color(0x766452));
const canopy = shadeTree(new THREE.IcosahedronGeometry(1, 0).scale(1, 0.35, 0.95)
  .translate(0, 0.72, 0), new THREE.Color(0x63784a));
const branch = shadeTree(new THREE.IcosahedronGeometry(1, 0).scale(0.62, 0.27, 0.68)
  .translate(-0.52, 0.68, 0.20), new THREE.Color(0x586e40));
const nearTreeGeometry = mergeGeometries([bark, canopy, branch]);
trunk.dispose();
bark.dispose();
branch.dispose();
const treeMaterial = new THREE.MeshBasicMaterial({ vertexColors: true });

export function addTrees(tile, group) {
  if (!tile.trees?.length) return;
  const near = new THREE.InstancedMesh(nearTreeGeometry, treeMaterial, tile.trees.length);
  const far = new THREE.InstancedMesh(canopy, treeMaterial, tile.trees.length);
  const transform = new THREE.Object3D();
  const tint = new THREE.Color();
  for (let i = 0; i < tile.trees.length; i++) {
    const [x, z, height, radius] = tile.trees[i];
    const variant = noise(x, z);
    transform.position.set(x, sampleHeight(tile, x, z), z);
    transform.scale.set(radius, height, radius * (0.86 + 0.24 * variant));
    transform.rotation.set(0, variant * 6.28, 0);
    transform.updateMatrix();
    near.setMatrixAt(i, transform.matrix);
    far.setMatrixAt(i, transform.matrix);
    tint.setRGB(0.82 + 0.21 * variant, 0.84 + 0.16 * variant, 0.80 + 0.16 * (1 - variant));
    near.setColorAt(i, tint);
    far.setColorAt(i, tint);
  }
  near.computeBoundingSphere();
  far.computeBoundingSphere();
  tile.treeMeshes = { near, far };
  group.add(near, far);
}


export function updateTreeDetail(tiles, x, z) {
  for (const tile of tiles.values()) {
    if (!tile.treeMeshes) continue;
    const dx = Math.max(tile.x - x, x - tile.x - tile.size, 0);
    const dz = Math.max(tile.z - z, z - tile.z - tile.size, 0);
    const squared = dx * dx + dz * dz;
    // Distant tiles draw one crown-only instance per tree. Near tiles
    // draw the combined trunk and foliage in the same instanced draw.
    tile.treeMeshes.near.visible = squared < 525 ** 2;
    tile.treeMeshes.far.visible = squared >= 525 ** 2 && squared < 850 ** 2;
  }
}
