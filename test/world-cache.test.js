import assert from 'node:assert/strict';
import test from 'node:test';
import { openTileCache, tileResponse } from '../src/world-cache.js';
import { World } from '../src/world.js';
import { Scene } from 'three';

test('a warmed snapshot survives reopen, and a different snapshot opens a fresh namespace', async t => {
  const storage = new Map();
  const prior = globalThis.caches;
  globalThis.caches = {
    open(name) {
      if (!storage.has(name)) {
        const entries = new Map();
        storage.set(name, {
          match: async key => entries.get(key)?.clone(),
          put: async (key, response) => entries.set(key, response),
        });
      }
      return storage.get(name);
    },
  };
  t.after(() => { if (prior) globalThis.caches = prior; else delete globalThis.caches; });
  const fetch = t.mock.method(globalThis, 'fetch', async () => new Response('tile'));
  const url = new URL('https://world.example/world/a/1_2.json');
  const a = { version: 1, snapshot: 'a' };
  const b = { version: 1, snapshot: 'b' };
  await tileResponse(url, undefined, await openTileCache(a, url));
  assert.equal(await (await tileResponse(url, undefined, await openTileCache(a, url))).text(), 'tile');
  assert.equal(fetch.mock.callCount(), 1);
  await tileResponse(url, undefined, await openTileCache(b, url));
  assert.equal(fetch.mock.callCount(), 2);
});

test('unreachable remote manifest falls back to the packaged snapshot', async t => {
  t.mock.method(console, 'warn', () => {});
  const fetch = t.mock.method(globalThis, 'fetch', async url => url.hostname === 'world.example'
    ? new Response('', { status: 503 })
    : Response.json({ version: 1, snapshot: 'offline', tileSize: 500, step: 25, tiles: [] }));
  const world = await World.open(new Scene(), new URL('https://world.example/world/'), new URL('https://game.example/world/'));
  assert.equal(world.manifest.snapshot, 'offline');
  assert.equal(fetch.mock.callCount(), 2);
});
