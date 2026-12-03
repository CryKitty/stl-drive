import * as THREE from 'three';

const beam = new THREE.BoxGeometry(1, 1, 1);
const metal = new THREE.MeshLambertMaterial({ color: 0x77766f });
const cable = new THREE.LineBasicMaterial({ color: 0x4c4a43 });

export function addUtilities(tile, group) {
  const poles = tile.poles ?? [];
  if (poles.length) {
    const count = poles.reduce((sum, record) => sum + (record[4] === 'tower' ? 6 : 2), 0);
    const supports = new THREE.InstancedMesh(beam, metal, count);
    const shape = new THREE.Object3D();
    const up = new THREE.Vector3(0, 1, 0);
    const p = new THREE.Vector3();
    const q = new THREE.Vector3();
    let index = 0;
    function member(a, b, width) {
      p.set(...a);
      q.set(...b);
      shape.position.copy(p).lerp(q, 0.5);
      const length = p.distanceTo(q);
      shape.quaternion.setFromUnitVectors(up, q.sub(p).normalize());
      shape.scale.set(width, length, width);
      shape.updateMatrix();
      supports.setMatrixAt(index++, shape.matrix);
    }
    for (const [x, z, y, height, type] of poles) {
      const tower = type === 'tower';
      const arm = tower ? 3.3 : 1.15;
      if (tower) {
        for (const side of [-1, 1]) {
          for (const depth of [-1, 1]) {
            member([x + side * 1.5, y, z + depth * 1.5], [x + side * 0.26, y + height, z + depth * 0.26], 0.19);
          }
        }
        member([x - arm, y + height - 2, z], [x + arm, y + height - 2, z], 0.17);
      } else {
        member([x, y, z], [x, y + height, z], 0.29);
      }
      member([x - arm, y + height, z], [x + arm, y + height, z], 0.18);
    }
    supports.computeBoundingSphere();
    group.add(supports);
    tile.powerSupports = supports;
  }

  const positions = [];
  for (const [[ax, az, ay, ah], [bx, bz, by, bh]] of tile.wires ?? []) {
    const length = Math.hypot(bx - ax, bz - az);
    const sag = Math.min(13, length * 0.038, Math.min(ah, bh) * 0.63);
    const count = Math.max(3, Math.ceil(length / 12));
    const vertex = (t, shift) => [
      THREE.MathUtils.lerp(ax, bx, t) + shift,
      THREE.MathUtils.lerp(ay + ah, by + bh, t) - sag * (Math.cosh(1) - Math.cosh(2 * t - 1)) / (Math.cosh(1) - 1),
      THREE.MathUtils.lerp(az, bz, t),
    ];
    for (const shift of [-1, 0, 1]) {
      for (let i = 0; i < count; i++) {
        const a = vertex(i / count, shift);
        const b = vertex((i + 1) / count, shift);
        // Assign each piece to one cell so shared spans never double draw.
        const x = (a[0] + b[0]) / 2;
        const z = (a[2] + b[2]) / 2;
        if (x >= tile.x && x < tile.x + tile.size && z >= tile.z && z < tile.z + tile.size) positions.push(...a, ...b);
      }
    }
  }
  if (positions.length) {
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute('position', new THREE.Float32BufferAttribute(positions, 3));
    geometry.computeBoundingSphere();
    tile.powerWires = new THREE.LineSegments(geometry, cable);
    group.add(tile.powerWires);
  }
}
