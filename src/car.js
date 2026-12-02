import * as THREE from 'three';
import { carRectangle, clamp, MPH } from './geo.js';

const material = color => new THREE.MeshLambertMaterial({ color });

function model() {
  const root = new THREE.Group();
  const shell = new THREE.Group();
  root.add(shell);
  const body = material(0x51594d);
  const trim = material(0x282b28);
  const glass = material(0x384443);
  const tire = material(0x252521);
  const hub = material(0x88857a);
  const headlights = material(0xcfc4a3);
  const rearLights = material(0x913b2e);
  const bumper = material(0x42463d);

  function box(parent, color, dimensions, position) {
    const object = new THREE.Mesh(new THREE.BoxGeometry(...dimensions), color);
    object.position.set(...position);
    parent.add(object);
    return object;
  }

  function loft(parent, color, bottom, top) {
    const vertices = [...bottom, ...top].flat();
    const faces = [0, 1, 2, 0, 2, 3, 4, 7, 6, 4, 6, 5];
    for (let i = 0; i < 4; i++) {
      const next = (i + 1) % 4;
      faces.push(i, i + 4, next + 4, i, next + 4, next);
    }
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute('position', new THREE.Float32BufferAttribute(vertices, 3));
    geometry.setIndex(faces);
    const flat = geometry.toNonIndexed();
    geometry.dispose();
    flat.computeVertexNormals();
    parent.add(new THREE.Mesh(flat, color));
  }

  const ring = (width, height, back, front) =>
    [[-width, height, back], [width, height, back], [width, height, front], [-width, height, front]];

  loft(shell, body, ring(0.88, 0.34, -2.18, 2.18), ring(0.91, 0.96, -2.04, 2.05));
  loft(shell, glass, ring(0.83, 0.96, -1.36, 1.12), ring(0.67, 1.43, -0.9, 0.52));
  box(shell, body, [1.36, 0.07, 1.48], [0, 1.45, -0.19]);
  box(shell, trim, [1.71, 0.035, 2.42], [0, 0.98, -0.12]);
  for (const side of [-1, 1]) {
    const x = side * 0.63;
    box(shell, headlights, [0.42, 0.15, 0.08], [x, 0.78, 2.10]);
    box(shell, rearLights, [0.45, 0.15, 0.08], [x, 0.78, -2.11]);
    box(shell, trim, [0.06, 0.43, 0.10], [side * 0.76, 1.17, -0.17]);
    box(shell, body, [0.25, 0.12, 0.20], [side * 0.97, 1.06, 0.75]);
  }
  box(shell, bumper, [1.81, 0.22, 0.15], [0, 0.46, 2.16]);
  box(shell, bumper, [1.81, 0.23, 0.15], [0, 0.47, -2.17]);
  box(shell, trim, [0.80, 0.16, 0.06], [0, 0.78, 2.10]);
  box(shell, headlights, [0.36, 0.13, 0.03], [0, 0.62, -2.26]);

  const wheels = [];
  for (const x of [-0.84, 0.84]) {
    for (const z of [-1.35, 1.35]) {
      const steering = new THREE.Group();
      const spin = new THREE.Group();
      steering.position.set(x, 0.34, z);
      steering.add(spin);
      root.add(steering);
      const rubber = new THREE.Mesh(new THREE.CylinderGeometry(0.34, 0.34, 0.23, 12), tire);
      const cap = new THREE.Mesh(new THREE.CylinderGeometry(0.22, 0.22, 0.24, 8), hub);
      rubber.rotation.z = Math.PI / 2;
      cap.rotation.z = Math.PI / 2;
      spin.add(rubber, cap);
      wheels.push({ steering, spin, front: z > 0 });
    }
  }
  const shadow = new THREE.Mesh(new THREE.PlaneGeometry(2.2, 4.75),
    new THREE.MeshBasicMaterial({ color: 0x24231d, transparent: true, opacity: 0.38, depthWrite: false }));
  shadow.rotation.x = -Math.PI / 2;
  shadow.position.y = 0.045;
  root.add(shadow);
  return { root, shell, wheels, shadow };
}

export class Sedan {
  constructor() {
    Object.assign(this, model());
    this.root.rotation.order = 'YXZ';
    this.root.visible = false;
    this.reset(0, 0, 0, 25);
  }

  reset(x, z, yaw, limit) {
    Object.assign(this, { x, z, yaw, limit, vx: 0, vz: 0, steer: 0, roll: 0, pitch: 0, spin: 0, acceleration: 0 });
  }

  step(world, input, dt) {
    this.steer += (input.steer - this.steer) * (1 - Math.exp(-5 * dt));
    const forwardX = Math.sin(this.yaw);
    const forwardZ = Math.cos(this.yaw);
    const long = this.vx * forwardX + this.vz * forwardZ;
    const lateral = this.vx * forwardZ - this.vz * forwardX;
    const onRoad = world.roadAt(this.x, this.z, this.yaw);
    const engine = 4.1 * input.throttle * (1 - 0.54 * clamp(long / 34, 0, 1));
    const braking = (7.0 * input.brake + 3.0 * input.handbrake) * dt;
    let drive = long + (engine - long * (onRoad ? 0.069 : 0.31)) * dt;
    if (input.brake && long < 0.25 && !input.throttle && !input.handbrake) {
      drive = Math.max(-4.5, long - 2.1 * input.brake * dt);
    } else {
      drive = Math.sign(drive) * Math.max(0, Math.abs(drive) - braking);
    }

    const grip = input.handbrake ? 1.05 : onRoad ? 4.8 : 3.5;
    const side = lateral * Math.exp(-grip * dt);
    const turn = -this.steer * (input.handbrake ? 1.6 : 1) * clamp(drive / 7, -0.7, 1.15)
      / (1 + Math.abs(drive) * 0.034);
    const yaw = this.yaw + turn * dt;
    this.vx = drive * forwardX + side * forwardZ;
    this.vz = drive * forwardZ - side * forwardX;
    this.cap(onRoad?.limit ?? 25);
    const x = this.x + this.vx * dt;
    const z = this.z + this.vz * dt;

    if (world.canFit(carRectangle(x, z, yaw))) {
      this.x = x;
      this.z = z;
      this.yaw = yaw;
      this.limit = world.roadAt(x, z, drive >= 0 ? yaw : yaw + Math.PI)?.limit ?? 25;
      this.cap(this.limit);
    } else {
      this.vx = 0;
      this.vz = 0;
    }

    const speed = this.vx * forwardX + this.vz * forwardZ;
    this.spin += speed * dt / 0.34;
    this.acceleration += ((speed - long) / dt - this.acceleration) * (1 - Math.exp(-7 * dt));
    this.roll += (clamp(turn * speed * 0.035, -0.17, 0.17) - this.roll) * (1 - Math.exp(-4.5 * dt));
    this.pitch += (clamp(-this.acceleration * 0.01, -0.09, 0.09) - this.pitch) * (1 - Math.exp(-5 * dt));
  }

  cap(limit) {
    const ratio = Math.min(1, (limit * MPH) / (Math.hypot(this.vx, this.vz) || 1));
    this.vx *= ratio;
    this.vz *= ratio;
  }

  render(world) {
    const { x, z, yaw } = this;
    const sin = Math.sin(yaw);
    const cos = Math.cos(yaw);
    const y = world.height(x, z);
    const ground = (u, v) => world.height(x + cos * u + sin * v, z - sin * u + cos * v) ?? y;
    this.root.position.set(x, y + 0.10, z);
    this.root.rotation.set(
      -Math.atan2(ground(0, 1.35) - ground(0, -1.35), 2.7),
      yaw,
      Math.atan2(ground(0.84, 0) - ground(-0.84, 0), 1.68),
    );
    this.shell.rotation.set(this.pitch, 0, this.roll);
    for (const wheel of this.wheels) {
      wheel.steering.rotation.y = wheel.front ? -this.steer * 0.42 : 0;
      wheel.spin.rotation.x = this.spin;
    }
  }
}
