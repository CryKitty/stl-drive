import * as THREE from 'three';
import { Sedan } from './car.js';
import { carRectangle } from './geo.js';
import { DrivingDisplay } from './hud.js';
import { Controls } from './input.js';
import { World } from './world.js';
import { WORLD_BASE_URL } from './world-cache.js';
import { updateTreeDetail } from './structures.js';
import './style.css';

const viewport = document.querySelector('#viewport');
const status = document.querySelector('#status');
const spawns = document.querySelector('#spawns');
const controlsLine = document.querySelector('#controls');
const menu = document.querySelector('#location-menu');
const credits = document.querySelector('#credits');
const display = new DrivingDisplay();
const distances = [10.5, 12.2, 13.9, 15.8];
const tick = 1 / 120;

async function start() {
  const scene = new THREE.Scene();
  const air = new THREE.Color(0xa9b3b2);
  scene.background = air;
  scene.fog = new THREE.FogExp2(air, 0.00175);
  scene.add(new THREE.HemisphereLight(0xe9edf0, 0x827867, 1.64));
  const sun = new THREE.DirectionalLight(0xffebcd, 1.36);
  sun.position.set(-95, 125, -50);
  scene.add(sun);

  const camera = new THREE.PerspectiveCamera(59, 1, 0.16, 1450);
  const renderer = new THREE.WebGLRenderer({ antialias: false, powerPreference: 'high-performance' });
  renderer.setPixelRatio(0.85);
  viewport.append(renderer.domElement);
  const resize = () => {
    const { clientWidth, clientHeight } = viewport;
    camera.aspect = clientWidth / Math.max(1, clientHeight);
    camera.updateProjectionMatrix();
    renderer.setSize(clientWidth, clientHeight, false);
  };
  window.addEventListener('resize', resize);
  resize();
  camera.position.set(0, 4, -10);
  renderer.render(scene, camera);

  const localWorld = new URL('./world/', document.baseURI);
  const configured = import.meta.env.VITE_WORLD_BASE_URL || import.meta.env.VITE_WORLD_URL || WORLD_BASE_URL;
  const base = new URL(configured.endsWith('/') ? configured : `${configured}/`, document.baseURI);
  const world = await World.open(scene, base, localWorld);
  const sedan = new Sedan();
  scene.add(sedan.root);
  const desiredCamera = new THREE.Vector3();
  const target = new THREE.Vector3();
  const local = new THREE.Vector3();
  let mode = 0;
  let cameraCut = true;
  let active = false;
  let requested;
  let accumulator = 0;
  let previousTime = performance.now();
  let gamepad = false;
  let dismissMenu = Infinity;

  function showMenu(show) {
    dismissMenu = Infinity;
    menu.hidden = !show;
    credits.hidden = !show;
    display.street.setAttribute('aria-expanded', String(show));
  }

  display.street.addEventListener('click', () => showMenu(menu.hidden));
  window.addEventListener('keydown', event => {
    if (event.code === 'Escape' && !event.repeat) showMenu(menu.hidden);
  });
  const input = new Controls(() => {
    mode = (mode + 1) % (distances.length + 1);
    cameraCut = true;
  });

  for (const spawn of world.manifest.spawns) {
    const button = document.createElement('button');
    button.textContent = spawn.name;
    button.addEventListener('click', () => {
      button.blur();
      requestSpawn(spawn);
    });
    spawn.button = button;
    spawns.append(button);
  }

  function requestSpawn(spawn) {
    requested = spawn;
    world.support = undefined;
    active = false;
    accumulator = 0;
    display.root.hidden = true;
    display.reset();
    showMenu(true);
    status.hidden = false;
    status.textContent = `Loading ${spawn.name}…`;
    for (const entry of world.manifest.spawns) entry.button.setAttribute('aria-pressed', String(entry === spawn));
    cameraCut = true;
  }

  function placeCar() {
    const { x, z, heading } = requested;
    if (!world.tileAt(x, z)) return;
    const road = world.roadAt(x, z, 0, 45);
    const yaw = heading ?? road?.heading ?? 0;
    const startX = heading === undefined ? road?.x ?? x : x;
    const startZ = heading === undefined ? road?.z ?? z : z;
    if (!world.canFit(carRectangle(startX, startZ, yaw))) {
      status.textContent = `Waiting for a clear spawn at ${requested.name}…`;
      return;
    }
    world.syncSupport(startX, startZ, yaw);
    sedan.reset(startX, startZ, yaw, world.roadAt(startX, startZ, yaw)?.limit ?? 25);
    requested = undefined;
    active = true;
    status.hidden = true;
    display.root.hidden = false;
    dismissMenu = performance.now() + 5400;
  }

  function updateCamera(dt) {
    const { x, z, yaw } = sedan;
    if (mode === distances.length) {
      sedan.root.updateMatrixWorld(true);
      camera.position.copy(sedan.root.localToWorld(local.set(0, 1.02, 1.40)));
      camera.lookAt(sedan.root.localToWorld(local.set(0, 0.6, 37)));
      sedan.root.visible = true;
      return;
    }
    sedan.root.visible = true;
    const distance = distances[mode];
    const altitude = world.height(x, z);
    const backX = x - Math.sin(yaw) * distance;
    const backZ = z - Math.cos(yaw) * distance;
    const ground = world.height(backX, backZ) ?? altitude;
    desiredCamera.set(backX, Math.max(altitude + 2.85, ground + 1.35), backZ);
    if (cameraCut) camera.position.copy(desiredCamera);
    else camera.position.lerp(desiredCamera, 1 - Math.exp(-4.2 * dt));
    target.set(x + Math.sin(yaw) * 3.5, altitude + 1.05, z + Math.cos(yaw) * 3.5);
    camera.lookAt(target);
    cameraCut = false;
  }

  function frame(now) {
    const dt = Math.min(0.07, (now - previousTime) / 1000);
    previousTime = now;
    const focus = requested ?? sedan;
    world.stream(focus.x, focus.z, focus.yaw ?? focus.heading);
    updateTreeDetail(world.tiles, focus.x, focus.z);
    if (requested) placeCar();
    const state = input.read();
    if (state.gamepad !== gamepad) {
      gamepad = state.gamepad;
      controlsLine.textContent = gamepad
        ? 'Left stick · R2 throttle · L2 brake · Circle handbrake · Options / C camera'
        : 'WASD / arrows · Space handbrake · C camera';
    }
    if (active && world.tileAt(sedan.x, sedan.z)) {
      accumulator += dt;
      while (accumulator >= tick) {
        sedan.step(world, state, tick);
        world.syncSupport(sedan.x, sedan.z, sedan.yaw);
        accumulator -= tick;
      }
      sedan.render(world);
      updateCamera(dt);
      if (now >= dismissMenu || (Number.isFinite(dismissMenu) && state.throttle > 0)) showMenu(false);
      display.draw(now, world, sedan, camera, viewport);
    } else {
      sedan.root.visible = false;
      const height = world.height(focus.x, focus.z);
      if (height !== undefined) {
        camera.position.set(focus.x, height + 5, focus.z - 13);
        camera.lookAt(focus.x, height + 1, focus.z);
      }
    }
    renderer.render(scene, camera);
    requestAnimationFrame(frame);
  }

  requestSpawn(world.manifest.spawns[0]);
  requestAnimationFrame(frame);
}

start().catch(error => {
  console.error(error);
  status.textContent = 'Could not load STL Drive. A WebGL browser and a built world snapshot are required.';
});
