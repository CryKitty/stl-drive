import assert from 'node:assert/strict';
import test from 'node:test';
import { Sedan } from '../src/car.js';
import { buildingHeight, carRectangle, MPH, sampleHeight, speedLimit, touchesBuilding } from '../src/geo.js';

test('height interpolation follows the mesh diagonal and joins adjacent tiles', () => {
  const tile = { x: 0, z: 0, size: 25, step: 25, heights: [500, 2500, 3000, 7000] };
  const neighbor = { ...tile, x: 25, heights: [2500, 0, 7000, 0] };
  assert.equal(sampleHeight(tile, 5, 5), 14);
  assert.equal(sampleHeight(tile, 20, 20), 53);
  assert.equal(sampleHeight(tile, 25, 10), sampleHeight(neighbor, 25, 10));
});

test('limits apply direction, OSM units, and road-class defaults', () => {
  const tags = { maxspeed: '40 mph', 'maxspeed:forward': '48.28032' };
  assert.equal(speedLimit('primary', tags, true), 30);
  assert.equal(speedLimit('primary', tags, false), 40);
  assert.equal(speedLimit('motorway', { maxspeed: 'signals' }, true), 65);
  assert.equal(speedLimit('residential', {}, true), 25);
  assert.equal(buildingHeight({ height: "20' 0\"" }), 6.096);
  assert.equal(buildingHeight({ 'building:levels': '4' }), 12.4);
});

test('the sedan fits within a courtyard and hits its walls', () => {
  const footprint = [
    [[-12, -12], [12, -12], [12, 12], [-12, 12]],
    [[-4, -4], [-4, 4], [4, 4], [4, -4]],
  ];
  assert.equal(touchesBuilding(carRectangle(0, 0, 0), footprint), false);
  assert.equal(touchesBuilding(carRectangle(0, 3, 0), footprint), true);
  assert.equal(touchesBuilding(carRectangle(9, 0, 0), footprint), true);
});

test('the speed cap applies on the simulation step entering a lower limit', () => {
  const world = {
    roadAt: (_, z) => ({ limit: z < 2 ? 65 : 25 }),
    canFit: () => true,
  };
  const sedan = new Sedan();
  sedan.reset(0, 0, 0, 65);
  sedan.vz = 65 * MPH;
  const input = { steer: 0, brake: 0, throttle: 1, handbrake: 0 };
  for (let i = 0; i < 12; i++) sedan.step(world, input, 1 / 120);
  assert.ok(sedan.z > 2);
  assert.equal(sedan.limit, 25);
  assert.ok(Math.hypot(sedan.vx, sedan.vz) <= 25 * MPH);
});
