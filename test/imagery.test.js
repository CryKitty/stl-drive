import assert from 'node:assert/strict';
import test from 'node:test';
import { Scene, Vector2 } from 'three';
import { applyImagery, buildTile, disposeImagery, disposeTile } from '../src/meshes.js';
import { World } from '../src/world.js';

function groundTile(i = 0) {
  return {
    i, j: 0, x: i * 500, z: 0, size: 500, step: 25,
    heights: Array(441).fill(100), roads: [], buildings: [], land: [],
  };
}

test('aerial imagery maps the top row to the north edge of the actual ground mesh', () => {
  const tile = groundTile();
  const mesh = buildTile(tile);
  // A decoded 1 × 2 image with different RGBA pixels in the north and south rows.
  const north = [240, 31, 12, 255];
  const south = [14, 29, 199, 255];
  const image = { width: 1, height: 2, data: Uint8Array.from([...north, ...south]), close() {} };
  try {
    applyImagery(tile, image);
    const { map } = tile.ground.material;
    const position = tile.ground.geometry.getAttribute('position');
    const uv = tile.ground.geometry.getAttribute('uv');
    assert.equal(map.image, image);
    assert.equal(map.flipY, false);
    for (const [edge, expected] of [[0, north], [500, south]]) {
      let samples = 0;
      for (let i = 0; i < position.count; i++) {
        if (position.getZ(i) !== edge) continue;
        const projected = map.transformUv(new Vector2(uv.getX(i), uv.getY(i)));
        const row = Math.min(image.height - 1, Math.floor(projected.y * image.height));
        assert.deepEqual(Array.from(image.data.slice(row * 4, row * 4 + 4)), expected);
        samples++;
      }
      assert.equal(samples, 21);
    }
  } finally {
    disposeImagery(tile);
    disposeTile(mesh);
  }
});

test('the streamer stops after three image failures and leaves mapped gaps alone', async t => {
  const fetch = t.mock.method(globalThis, 'fetch', async () => ({ ok: false, status: 404 }));
  t.mock.method(console, 'warn', () => {});
  const world = new World(new Scene(), new URL('https://example.test/world/'), {
    snapshot: 'test', tileSize: 500, imagery: 'webp', tiles: [[0, 0], [1, 0]],
    missingImagery: [[1, 0]],
  });
  const tile = groundTile();
  const missing = groundTile(1);
  tile.mesh = buildTile(tile);
  missing.mesh = buildTile(missing);
  world.tiles.set('0_0', tile);
  world.tiles.set('1_0', missing);
  const originalMaterial = tile.ground.material;
  try {
    for (let i = 0; i < 4; i++) {
      tile.imageRetry = 0;
      world.stream(250, 250);
      await new Promise(resolve => setImmediate(resolve));
    }
    assert.equal(fetch.mock.callCount(), 3);
    for (const call of fetch.mock.calls) assert.equal(call.arguments[0].pathname, '/world/test/0_0.webp');
    assert.equal(tile.ground.material, originalMaterial);
    assert.equal(tile.image, undefined);
  } finally {
    disposeTile(tile.mesh);
    disposeTile(missing.mesh);
  }
});
