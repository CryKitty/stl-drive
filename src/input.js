import { clamp } from './geo.js';

export class Controls {
  keys = new Set();

  constructor(cycleCamera) {
    window.addEventListener('keydown', event => {
      if (['ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight', 'Space'].includes(event.code)
          && !event.target.closest?.('button')) event.preventDefault();
      if (event.code === 'Space' && event.target.closest?.('button')) return;
      if (event.code === 'KeyC' && !event.repeat) cycleCamera();
      this.keys.add(event.code);
    });
    window.addEventListener('keyup', event => this.keys.delete(event.code));
    window.addEventListener('blur', () => this.keys.clear());
  }

  read() {
    const gamepad = Array.from(navigator.getGamepads?.() ?? []).find(pad => pad?.connected && pad.mapping === 'standard');
    if (gamepad) {
      const axis = gamepad.axes[0] ?? 0;
      return {
        gamepad: true,
        steer: Math.sign(axis) * clamp((Math.abs(axis) - 0.10) / 0.90, 0, 1),
        throttle: gamepad.buttons[7]?.value ?? 0,
        brake: gamepad.buttons[6]?.value ?? 0,
        handbrake: gamepad.buttons[1]?.pressed ? 1 : 0,
      };
    }
    const held = (...codes) => Number(codes.some(code => this.keys.has(code)));
    return {
      gamepad: false,
      steer: held('KeyD', 'ArrowRight') - held('KeyA', 'ArrowLeft'),
      throttle: held('KeyW', 'ArrowUp'),
      brake: held('KeyS', 'ArrowDown'),
      handbrake: held('Space'),
    };
  }
}
