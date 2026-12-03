// Set this at deployment, or use VITE_WORLD_BASE_URL at build time.
export const WORLD_BASE_URL = 'https://gateway-world.example.invalid/world/';

export async function openTileCache(manifest, base) {
  try {
    return await globalThis.caches?.open(`gateway-world:${manifest.version}:${manifest.snapshot}:${base.origin}${base.pathname}`);
  } catch {
    return undefined;
  }
}

export async function tileResponse(url, signal, cache) {
  if (cache) {
    try {
      const hit = await cache.match(url.href);
      if (hit) return hit;
    } catch {
      // Storage can be disabled, denied, or full. The HTTP path still works.
    }
  }
  const response = await fetch(url, { signal });
  if (cache && response.ok && !signal?.aborted) {
    cache.put(url.href, response.clone()).catch(() => {});
  }
  return response;
}
