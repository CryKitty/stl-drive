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
    const [, mass] = group.children;
    const position = mass.geometry.getAttribute('position');
    const elevations = Array.from({ length: position.count }, (_, index) => position.getY(index));
    assert.ok(Math.abs(Math.max(...elevations) - 104.8) < 0.001);
    assert.ok(Math.min(...elevations) < 104);
    assert.equal(group.children.length, 2);
    assert.equal(mass.material.map, null);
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
    const geometry = group.children[1].geometry;
    const position = geometry.getAttribute('position');
    const normals = geometry.getAttribute('normal');
    let roofVertices = 0;
    for (let i = 0; i < position.count; i++) {
      if (normals.getY(i) < 0.9) continue;
      roofVertices++;
      assert.equal(position.getY(i), 107.5);
    }
    assert.ok(roofVertices > 0);
  } finally {
    disposeTile(group);
  }
});
