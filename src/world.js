import { bounds, clamp, overlaps, roadWidth, sampleHeight, speedLimit, touchesBuilding } from './geo.js';
import { openTileCache, tileResponse, WORLD_BASE_URL } from './world-cache.js';
import { deckSegments, elevated, pickDeck } from './decks.js';
import { applyDetail, applyImagery, buildTile, disposeDetail, disposeImagery, disposeTile } from './meshes.js';

const LOAD_RADIUS = 1250;
const DROP_RADIUS = 1550;
const SAFETY_RADIUS = 625;
const REAR_DROP_RADIUS = 980;
const MAX_DOWNLOADS = 5;
const MAX_IMAGE_DOWNLOADS = 5;
const MAX_IMAGE_FAILURES = 3;
const DETAIL_LOAD_RADIUS = 285;
const DETAIL_DROP_RADIUS = 425;
const MAX_DETAIL_TILES = 5;
const BUCKET = 25;
const RETRY_MS = 3000;
const MAX_BUILD_FAILURES = 3;
const key = (x, z) => `${x}_${z}`;

async function json(url, signal, cache) {
  const response = cache ? await tileResponse(url, signal, cache) : await fetch(url, { signal, cache: "no-cache" });
  if (!response.ok) throw new Error(`HTTP ${response.status} for ${url.pathname}`);
  return response.json();
}

function distanceToTile(x, z, i, j, size) {
  return Math.hypot(x - clamp(x, i * size, (i + 1) * size), z - clamp(z, j * size, (j + 1) * size));
}

function buckets(rectangle, visit) {
  for (let z = Math.floor(rectangle[1] / BUCKET); z <= Math.floor(rectangle[3] / BUCKET); z++) {
    for (let x = Math.floor(rectangle[0] / BUCKET); x <= Math.floor(rectangle[2] / BUCKET); x++) {
      visit(key(x, z));
    }
  }
}

function insert(tile, index, rectangle, record) {
  const local = [
    Math.max(rectangle[0], tile.x), Math.max(rectangle[1], tile.z),
    Math.min(rectangle[2], tile.x + tile.size), Math.min(rectangle[3], tile.z + tile.size),
  ];
  buckets(local, id => {
    if (!index.has(id)) index.set(id, []);
    index.get(id).push(record);
  });
}

function indexTile(tile) {
  tile.segments = new Map();
  tile.footprints = new Map();
  tile.supports = new Map();
  for (const segment of deckSegments(tile)) {
    const reach = segment.halfWidth + 1;
    const { ax, az, bx, bz } = segment;
    insert(tile, tile.supports, [Math.min(ax, bx) - reach, Math.min(az, bz) - reach,
      Math.max(ax, bx) + reach, Math.max(az, bz) + reach], segment);
  }
  for (const [id, , , rings] of tile.buildings) {
    const rectangle = bounds(rings[0]);
    insert(tile, tile.footprints, rectangle, { id, rings, rectangle });
  }
  for (const [, kind, tags, points] of tile.roads) {
    const halfWidth = roadWidth(kind, tags) / 2;
    for (let i = 1; i < points.length; i++) {
      const [ax, az] = points[i - 1];
      const [bx, bz] = points[i];
      const dx = bx - ax;
      const dz = bz - az;
      const squared = dx * dx + dz * dz;
      if (!squared) continue;
      const reach = halfWidth + 2;
      const rectangle = [
        Math.min(ax, bx) - reach, Math.min(az, bz) - reach,
        Math.max(ax, bx) + reach, Math.max(az, bz) + reach,
      ];
      insert(tile, tile.segments, rectangle, { ax, az, dx, dz, squared, halfWidth, kind, tags });
    }
  }
}

export class World {
  static async open(scene, base, local = base) {
    async function load(url) {
      const manifest = await json(new URL('index.json', url), AbortSignal.timeout(5000));
      if (manifest.version !== 1 || manifest.tileSize !== 500 || manifest.step !== 25) {
        throw new Error('Unsupported world snapshot');
      }
      const world = new World(scene, url, manifest);
      world.cache = await openTileCache(manifest, world.base);
      return world;
    }
    if (base.href !== local.href && base.href !== WORLD_BASE_URL) {
      try {
        return await load(base);
      } catch (error) {
        console.warn('Hosted world unavailable; trying the local snapshot.', error);
      }
    }
    return load(local);
  }

  constructor(scene, base, manifest) {
    this.scene = scene;
    this.base = new URL(`${manifest.snapshot}/`, base);
    this.manifest = manifest;
    this.size = manifest.tileSize;
    this.available = new Set(manifest.tiles.map(([x, z]) => key(x, z)));
    this.tiles = new Map();
    this.pending = new Map();
    this.imagesPending = new Map();
    this.details = new Set((manifest.detailImagery ?? []).map(([i, j]) => key(i, j)));
    this.detailFailures = new Map();
    this.detailPending = undefined;
    this.imageFailures = new Map();
    this.missingImagery = new Set((manifest.missingImagery ?? []).map(([i, j]) => key(i, j)));
    this.decoded = new Map();
    this.failed = new Map();
    this.buildFailures = new Map();
    this.skipped = new Map();
  }

  stream(x, z, yaw) {
    const anticipation = (i, j) => {
      if (yaw === undefined) return 1;
      const dx = (i + 0.5) * this.size - x;
      const dz = (j + 0.5) * this.size - z;
      return (dx * Math.sin(yaw) + dz * Math.cos(yaw)) / (Math.hypot(dx, dz) || 1);
    };
    const wantedHere = (distance, forward) => distance <= LOAD_RADIUS
      && (distance <= SAFETY_RADIUS || forward >= -0.34);
    const keepHere = (distance, forward) => distance <= DROP_RADIUS
      && (distance <= REAR_DROP_RADIUS || forward >= -0.54);
    const now = performance.now();
    const { size } = this;
    for (const [id, tile] of this.tiles) {
      const distance = distanceToTile(x, z, tile.i, tile.j, size);
      const forward = anticipation(tile.i, tile.j);
      if (distance > DETAIL_DROP_RADIUS || (distance > 80 && forward < -0.65)) {
        disposeDetail(tile);
        if (this.detailPending?.tile === tile) this.detailPending.abort.abort();
      }
      if (!keepHere(distanceToTile(x, z, tile.i, tile.j, size), anticipation(tile.i, tile.j))) {
        this.imagesPending.get(id)?.abort();
        disposeImagery(tile);
        disposeTile(tile.mesh);
        this.tiles.delete(id);
      }
    }
    for (const [id, item] of this.pending) {
      if (!wantedHere(distanceToTile(x, z, item.i, item.j, size), anticipation(item.i, item.j))) {
        item.abort.abort();
        this.pending.delete(id);
      }
    }
    for (const [id, item] of this.decoded) {
      if (!wantedHere(distanceToTile(x, z, item.i, item.j, size), anticipation(item.i, item.j))) this.decoded.delete(id);
    }

    const wanted = [];
    for (let j = Math.floor((z - LOAD_RADIUS) / size); j <= Math.floor((z + LOAD_RADIUS) / size); j++) {
      for (let i = Math.floor((x - LOAD_RADIUS) / size); i <= Math.floor((x + LOAD_RADIUS) / size); i++) {
        const id = key(i, j);
        const distance = distanceToTile(x, z, i, j, size);
        const forward = anticipation(i, j);
        if (wantedHere(distance, forward) && this.available.has(id) && !this.tiles.has(id) && !this.skipped.has(id)) {
          const priority = distance * (1 - 0.36 * Math.max(0, forward));
          wanted.push({ id, i, j, priority });
        }
      }
    }
    wanted.sort((a, b) => a.priority - b.priority);

    const next = wanted.find(item => this.decoded.has(item.id));
    if (next) {
      const tile = this.decoded.get(next.id);
      this.decoded.delete(next.id);
      try {
        indexTile(tile);
        tile.mesh = buildTile(tile);
        this.scene.add(tile.mesh);
        this.tiles.set(next.id, tile);
        this.failed.delete(next.id);
        this.buildFailures.delete(next.id);
      } catch (error) {
        const attempts = (this.buildFailures.get(next.id) ?? 0) + 1;
        if (attempts < MAX_BUILD_FAILURES) {
          this.buildFailures.set(next.id, attempts);
          this.failed.set(next.id, now + RETRY_MS);
          console.warn(`Tile ${next.id} failed to build (attempt ${attempts}/${MAX_BUILD_FAILURES})`, error);
        } else {
          this.buildFailures.delete(next.id);
          this.failed.delete(next.id);
          const { x, z, size, step, heights } = tile;
          const valid = Array.isArray(heights) && heights.length === (size / step + 1) ** 2
            && heights.every(Number.isFinite);
          // Keep safe elevation data so the sedan and its camera can still cross the tile.
          this.skipped.set(next.id, { x, z, size, step, heights: valid ? heights : null });
          console.warn(`Tile ${next.id} failed to build ${attempts} times. Skipping it for this session and allowing passage without its building collisions.`, error);
        }
      }
    }
    // Bound network work and the number of parsed tiles waiting for a render frame.
    for (const item of wanted) {
      if (this.pending.size + this.decoded.size >= MAX_DOWNLOADS) break;
      if (this.tiles.has(item.id) || this.pending.has(item.id) || this.decoded.has(item.id)
        || (this.failed.get(item.id) ?? 0) > now) continue;
      this.download(item);
    }
    if (this.manifest.imagery === 'webp' && this.imagesPending.size < MAX_IMAGE_DOWNLOADS) {
      const nearby = Array.from(this.tiles.entries())
        .filter(([id, tile]) => !tile.image && !this.imagesPending.has(id) && !this.missingImagery.has(id)
          && (this.imageFailures.get(id) ?? 0) < MAX_IMAGE_FAILURES && (tile.imageRetry ?? 0) <= now)
        .map(([id, tile]) => {
          const distance = distanceToTile(x, z, tile.i, tile.j, size);
          const forward = anticipation(tile.i, tile.j);
          return [distance * (1 - 0.36 * Math.max(0, forward)), id, tile, distance, forward];
        })
        .filter(([, , , distance, forward]) => wantedHere(distance, forward))
        .sort(([a], [b]) => a - b);
      for (const [, id, tile] of nearby.slice(0, MAX_IMAGE_DOWNLOADS - this.imagesPending.size)) {
        this.downloadImage(id, tile);
      }
    }
    if (!this.detailPending) {
      const candidates = [...this.tiles].filter(([id, tile]) =>
        this.details.has(id) && tile.image && !tile.detailImage
        && (tile.detailRetry ?? 0) <= now && (this.detailFailures.get(id) ?? 0) < MAX_IMAGE_FAILURES);
      const byDistance = tile => distanceToTile(x, z, tile.i, tile.j, size);
      candidates.sort(([, a], [, b]) => byDistance(a) - byDistance(b));
      const nextDetail = candidates.find(([, tile]) => byDistance(tile) <= DETAIL_LOAD_RADIUS
        && (byDistance(tile) < 80 || anticipation(tile.i, tile.j) >= -0.20));
      if (nextDetail) {
        const detailed = [...this.tiles.values()].filter(tile => tile.detailImage);
        detailed.sort((a, b) => byDistance(b) - byDistance(a));
        if (detailed.length < MAX_DETAIL_TILES || byDistance(detailed[0]) > byDistance(nextDetail[1]) + 65) {
          if (detailed.length >= MAX_DETAIL_TILES) disposeDetail(detailed[0]);
          this.downloadDetail(...nextDetail);
        }
      }
    }
  }

  async download({ id, i, j }) {
    const abort = new AbortController();
    const request = { i, j, abort };
    this.pending.set(id, request);
    try {
      const data = await json(new URL(`${id}.json`, this.base), abort.signal, this.cache);
      if (this.pending.get(id) === request) {
        this.decoded.set(id, {
          ...data, i, j, size: this.size, step: this.manifest.step,
          x: i * this.size, z: j * this.size,
        });
      }
    } catch (error) {
      if (!abort.signal.aborted) {
        this.failed.set(id, performance.now() + RETRY_MS);
        console.warn('Tile download failed', id, error);
      }
    } finally {
      if (this.pending.get(id) === request) this.pending.delete(id);
    }
  }

  async downloadImage(id, tile) {
    const abort = new AbortController();
    this.imagesPending.set(id, abort);
    try {
      const response = await tileResponse(new URL(`${id}.webp`, this.base), abort.signal, this.cache);
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const image = await createImageBitmap(await response.blob());
      if (this.tiles.get(id) !== tile) {
        image.close();
        return;
      }
      applyImagery(tile, image);
      this.imageFailures.delete(id);
    } catch (error) {
      if (!abort.signal.aborted) {
        const attempts = (this.imageFailures.get(id) ?? 0) + 1;
        this.imageFailures.set(id, attempts);
        tile.imageRetry = performance.now() + RETRY_MS;
        console.warn(attempts === MAX_IMAGE_FAILURES
          ? `Aerial tile ${id} failed ${attempts} times. Using vertex-colored ground for this session.`
          : `Aerial tile ${id} unavailable (attempt ${attempts}/${MAX_IMAGE_FAILURES}).`, error);
      }
    } finally {
      this.imagesPending.delete(id);
    }
  }

  async downloadDetail(id, tile) {
    const abort = new AbortController();
    this.detailPending = { abort, tile };
    try {
      const response = await tileResponse(new URL(`${id}-detail.webp`, this.base), abort.signal, this.cache);
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const image = await createImageBitmap(await response.blob());
      if (abort.signal.aborted || this.tiles.get(id) !== tile) {
        image.close();
        return;
      }
      applyDetail(tile, image);
      this.detailFailures.delete(id);
    } catch (error) {
      if (!abort.signal.aborted) {
        this.detailFailures.set(id, (this.detailFailures.get(id) ?? 0) + 1);
        tile.detailRetry = performance.now() + RETRY_MS;
        console.warn('Optional aerial detail unavailable', id, error);
      }
    } finally {
      this.detailPending = undefined;
    }
  }

  *tilesNear(x, z, radius) {
    for (let j = Math.floor((z - radius) / this.size); j <= Math.floor((z + radius) / this.size); j++) {
      for (let i = Math.floor((x - radius) / this.size); i <= Math.floor((x + radius) / this.size); i++) {
        const tile = this.tiles.get(key(i, j));
        if (tile) yield tile;
      }
    }
  }

  tileAt(x, z) {
    const id = key(Math.floor(x / this.size), Math.floor(z / this.size));
    return this.tiles.get(id) ?? this.skipped.get(id);
  }

  deckAt(x, z, yaw, ground) {
    const tile = this.tileAt(x, z);
    const segments = tile?.supports?.get(key(Math.floor(x / BUCKET), Math.floor(z / BUCKET)));
    if (!segments?.length) return undefined;
    const terrain = ground ?? this.terrainHeight(x, z);
    return terrain === undefined ? undefined : pickDeck(segments, x, z, yaw, terrain, this.support);
  }

  syncSupport(x, z, yaw) {
    this.support = this.deckAt(x, z, yaw);
    this.supportYaw = yaw;
  }

  height(x, z) {
    const ground = this.terrainHeight(x, z);
    if (!this.support) return ground;
    return this.deckAt(x, z, this.supportYaw, ground)?.y ?? ground;
  }

  terrainHeight(x, z) {
    const tile = this.tileAt(x, z);
    if (!tile) return undefined;
    if (tile.heights) return sampleHeight(tile, x, z);

    // If elevation itself was malformed, extend the closest loaded edge into the skipped tile.
    let nearest;
    let distance = Infinity;
    for (const loaded of this.tiles.values()) {
      const next = distanceToTile(x, z, loaded.i, loaded.j, loaded.size);
      if (next < distance) {
        nearest = loaded;
        distance = next;
      }
    }
    return nearest ? sampleHeight(nearest, x, z) : 0;
  }

  roadAt(x, z, yaw = 0, search = 0) {
    const deck = search ? undefined : this.deckAt(x, z, yaw);
    if (deck) {
      const { kind, tags } = deck.segment;
      // Ramps retain the source way's OSM direction for directional limits.
      const heading = tags.deckReverse ? deck.heading + Math.PI : deck.heading;
      const alignment = Math.cos(yaw - heading);
      return {
        x: deck.px, z: deck.pz, heading, distance: deck.lateral, alignment: Math.abs(alignment),
        limit: speedLimit(kind, tags, alignment >= 0), name: tags.name,
      };
    }
    let best;
    const consider = segment => {
      const { ax, az, dx, dz, squared, halfWidth, kind, tags } = segment;
      if (this.manifest.surfaces && elevated(tags)) return;
      const t = clamp(((x - ax) * dx + (z - az) * dz) / squared, 0, 1);
      const px = ax + dx * t;
      const pz = az + dz * t;
      const distance = Math.hypot(x - px, z - pz);
      if (distance > (search || halfWidth + 1.25)) return;
      const heading = Math.atan2(dx, dz);
      const alignment = Math.cos(yaw - heading);
      if (best && (distance > best.distance
        || (distance === best.distance && Math.abs(alignment) <= best.alignment))) return;
      best = {
        x: px, z: pz, heading, distance, alignment: Math.abs(alignment),
        limit: speedLimit(kind, tags, alignment >= 0), name: tags.name,
      };
    };

    if (!search) {
      const tile = this.tileAt(x, z);
      const segments = tile?.segments?.get(key(Math.floor(x / BUCKET), Math.floor(z / BUCKET)));
      for (const segment of segments ?? []) consider(segment);
      return best;
    }

    for (let j = Math.floor((z - search) / this.size); j <= Math.floor((z + search) / this.size); j++) {
      for (let i = Math.floor((x - search) / this.size); i <= Math.floor((x + search) / this.size); i++) {
        const tile = this.tiles.get(key(i, j));
        if (!tile) continue;
        const unique = new Set();
        buckets([x - search, z - search, x + search, z + search], id => {
          for (const segment of tile.segments.get(id) ?? []) unique.add(segment);
        });
        for (const segment of unique) consider(segment);
      }
    }
    return best;
  }

  canFit(rectangle) {
    const car = bounds(rectangle);
    if (this.support) {
      const x = (car[0] + car[2]) / 2;
      const z = (car[1] + car[3]) / 2;
      const yaw = Math.atan2(rectangle[2][0] - rectangle[1][0], rectangle[2][1] - rectangle[1][1]);
      const ground = this.terrainHeight(x, z);
      if (this.support.y > (ground ?? -Infinity) + 0.72) {
        if (!this.deckAt(x, z, yaw, ground)) return false;
        for (const [a, b] of [[rectangle[0], rectangle[3]], [rectangle[1], rectangle[2]]]) {
          if (!this.deckAt((a[0] + b[0]) / 2, (a[1] + b[1]) / 2, yaw)) return false;
        }
      }
    }
    const tested = new Set();
    for (let j = Math.floor(car[1] / this.size); j <= Math.floor(car[3] / this.size); j++) {
      for (let i = Math.floor(car[0] / this.size); i <= Math.floor(car[2] / this.size); i++) {
        const id = key(i, j);
        if (this.skipped.has(id)) continue;
        const tile = this.tiles.get(id);
        if (!tile) return false;
        let collision = false;
        buckets(car, id => {
          for (const building of tile.footprints.get(id) ?? []) {
            if (tested.has(building.id)) continue;
            tested.add(building.id);
            if (overlaps(car, building.rectangle) && touchesBuilding(rectangle, building.rings)) collision = true;
          }
        });
        if (collision) return false;
      }
    }
    return true;
  }
}
