import assert from 'node:assert/strict';
import test from 'node:test';
import { buildTile, disposeTile } from '../src/meshes.js';

const footprint = [[[-7, 1], [7, 1], [7, 9], [-7, 9]]];

test('measured roof height sets the peak and a ranch has lower eaves', () => {
  const group = buildTile({
    x: -500, z: 0, size: 500, step: 25, land: [], roads: [], heights: Array(441).fill(10000),
    buildings: [['fixture', 'osm', { height: '15', building: 'house' }, footprint, 100, [4.8, [80, 91, 98]]]],
  });
  try {
    const [, roof, wall] = group.children;
    const position = roof.geometry.getAttribute('position');
    const elevations = Array.from({ length: position.count }, (_, index) => position.getY(index));
    assert.ok(Math.abs(Math.max(...elevations) - 104.8) < 0.001);
    assert.ok(Math.min(...elevations) < 104);
    assert.ok(wall.material.map);
    assert.ok(wall.geometry.getAttribute('uv').count > 0);
  } finally {
    disposeTile(group);
  }
});

test('commercial roofs remain flat at their measured height', () => {
  const group = buildTile({
    x: -500, z: 0, size: 500, step: 25, land: [], roads: [], heights: Array(441).fill(10000),
    buildings: [['fixture', 'osm', { building: 'retail' }, footprint, 100, [7.5, null]]],
  });
  try {
    const roof = group.children[1].geometry.getAttribute('position');
    assert.ok(roof.count > 0);
    for (let i = 0; i < roof.count; i++) assert.equal(roof.getY(i), 107.5);
  } finally {
    disposeTile(group);
  }
});
