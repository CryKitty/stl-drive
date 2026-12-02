import assert from 'node:assert/strict';
import test from 'node:test';
import { relativePoint } from '../src/hud.js';

test('the heading-up map puts forward at the top and driver right on screen right', () => {
  for (const yaw of [0, Math.PI / 2, Math.PI, 1.07]) {
    const sin = Math.sin(yaw);
    const cos = Math.cos(yaw);
    const [aheadX, aheadY] = relativePoint(30 * sin, 30 * cos, yaw);
    const [rightX, rightY] = relativePoint(-20 * cos, 20 * sin, yaw);
    assert.ok(Math.abs(aheadX) < 1e-8);
    assert.ok(Math.abs(aheadY + 30) < 1e-8);
    assert.ok(Math.abs(rightX - 20) < 1e-8);
    assert.ok(Math.abs(rightY) < 1e-8);
  }
});
