import assert from 'node:assert/strict';
import test from 'node:test';
import { Scene } from 'three';
import { World } from '../src/world.js';
import { carRectangle } from '../src/geo.js';

function crossing() {
  const tile = {
    heights: Array(441).fill(10000), roads: [
      ['lower', 'primary', { maxspeed: '35 mph' }, [[10, 250], [490, 250]]],
      ['upper', 'motorway', { bridge: 'yes', maxspeed: '65 mph' }, [[250, 10], [250, 490]]],
    ],
    land: [], buildings: [], decks: [
      ['upper', 1, 'motorway', { maxspeed: '65 mph' }, 8,
        [[250, 10, 100], [250, 115, 105.5], [250, 385, 105.5], [250, 490, 100]]],
    ],
  };
  const world = new World(new Scene(), new URL('https://example.test/world/'), {
    version: 1, snapshot: 'fixture', tileSize: 500, surfaces: 1, tiles: [[0, 0]],
  });
  world.decoded.set('0_0', { ...tile, x: 0, z: 0, i: 0, j: 0, size: 500, step: 25 });
  world.stream(250, 250);
  return world;
}

test('aligned ramp stays on its upper deck, while the crossing surface retains its ground height and limit', () => {
  const upper = crossing();
  for (let z = 10; z <= 250; z += 0.5) upper.syncSupport(250, z, 0);
  assert.equal(upper.height(250, 250), 105.5);
  assert.equal(upper.roadAt(250, 250).limit, 65);
  assert.equal(upper.canFit(carRectangle(257, 250, 0)), false);
  for (let z = 250; z < 492; z += 0.5) upper.syncSupport(250, z, 0);
  assert.equal(upper.height(250, 491), 100);

  const lower = crossing();
  for (let x = 170; x <= 250; x += 0.5) lower.syncSupport(x, 250, Math.PI / 2);
  assert.equal(lower.height(250, 250), 100);
  assert.equal(lower.roadAt(250, 250, Math.PI / 2).limit, 35);
});

test('three crossing levels remain distinct and the top deck cannot be entered from below', () => {
  const world = crossing();
  const tile = world.tiles.get('0_0');
  tile.supports.get('10_10').push({
    id:'other', layer:2, ax:10, az:250, ay:111, bx:490, bz:250, by:111, dx:480, dz:0,
    squared:480 ** 2, halfWidth:4, tags:{}, kind:'motorway',
  });
  world.syncSupport(250, 250, Math.PI / 2);
  assert.equal(world.height(250, 250), 100);
  for (let z = 10; z <= 250; z += 0.5) world.syncSupport(250, z, 0);
  assert.equal(world.height(250, 250), 105.5);
  world.support = { id:'other', y:111 };
  world.syncSupport(250, 250, Math.PI / 2);
  assert.equal(world.height(250, 250), 111);
});
