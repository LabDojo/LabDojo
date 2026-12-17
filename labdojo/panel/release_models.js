// Built releases resolve models via the manifest. Development uses the original
// GLB URLs. Do not rely on import.meta in the panel's Node VM tests.

const RELEASE_PANEL_MARKER = "assets/workcell-3d/panel/";
const manifestCaches = new WeakMap();
const glbBufferCaches = new WeakMap();

function releaseBaseUrl() {
  if (typeof document === "undefined") return null;
  const mapEl = document.querySelector?.('script[type="importmap"]');
  if (!mapEl?.textContent) return null;
  try {
    const imports = JSON.parse(mapEl.textContent)?.imports;
    const threeSpec = typeof imports?.three === "string" ? imports.three : "";
    const idx = threeSpec.indexOf(RELEASE_PANEL_MARKER);
    if (idx < 0) return null;
    const prefix = threeSpec.slice(0, idx);
    return new URL(prefix || "./", globalThis.location?.href ?? "http://localhost/").href;
  } catch {
    return null;
  }
}

export function isReleaseBundle() {
  return releaseBaseUrl() !== null;
}

export function extractModelRelativeKey(url) {
  const pathname = new URL(url, globalThis.location?.href ?? "http://localhost/").pathname;
  const idx = pathname.indexOf("/models/");
  if (idx < 0) return null;
  return "models/" + pathname.slice(idx + "/models/".length);
}

export function loadReleaseModelManifest() {
  const base = releaseBaseUrl();
  if (!base) return Promise.resolve(null);
  if (typeof fetch !== "function") return Promise.reject(new Error("Model manifest fetch unavailable"));
  const fetchFn = fetch;
  let pending = manifestCaches.get(fetchFn);
  if (!pending) {
    const manifestHref = new URL("assets/workcell-3d/model-manifest.json", base).href;
    pending = fetchFn(manifestHref, { cache: "no-cache" })
      .then(response => {
        if (!response.ok) throw new Error(`HTTP ${response.status} loading model manifest`);
        return response.json();
      })
      .then(manifest => {
        if (!manifest?.models || typeof manifest.models !== "object" || Array.isArray(manifest.models)) {
          throw new Error("Invalid release model manifest");
        }
        return manifest;
      })
      .catch(error => {
        if (manifestCaches.get(fetchFn) === pending) manifestCaches.delete(fetchFn);
        throw error;
      });
    manifestCaches.set(fetchFn, pending);
  }
  return pending;
}

export async function resolvePanelModelUrl(url) {
  const relKey = extractModelRelativeKey(url);
  if (!relKey) return url;
  const base = releaseBaseUrl();
  if (!base) return url;
  const request = loadReleaseModelManifest();
  const manifest = await request;
  const fileName = relKey.slice(relKey.lastIndexOf("/") + 1);
  // Legacy workcell manifests store the shared SBS plate under labware/.
  // Prefer an explicit mapping, even if it is malformed, so validation fails closed.
  const key = relKey === "models/sbs96-standard.glb" && !Object.hasOwn(manifest.models, relKey)
    ? `models/labware/${fileName}` : relKey;
  const entry = manifest.models[key];
  const expected = `models-meshopt/${fileName}`;
  if (!fileName || (entry?.compressed !== expected && entry?.compressed !== expected + ".gz")) {
    if (manifestCaches.get(fetch) === request) manifestCaches.delete(fetch);
    throw new Error(`Missing release model mapping for ${relKey}`);
  }
  return new URL(entry.compressed, base).href;
}

// A static server may return the gzip file or apply Content-Encoding and
// return a decoded GLB. Inspect actual bytes to avoid double decompression.
export async function decodeGlbBuffer(buffer) {
  const header = new Uint8Array(buffer, 0, Math.min(buffer.byteLength, 2));
  if (header[0] === 0x1f && header[1] === 0x8b) {
    const stream = new Response(buffer).body.pipeThrough(new DecompressionStream("gzip"));
    buffer = await new Response(stream).arrayBuffer();
  }
  // A static host may return a routing fallback (HTML) with HTTP 200.
  const view = new DataView(buffer);
  if (view.byteLength < 12 || view.getUint32(0, true) !== 0x46546c67 ||
      view.getUint32(4, true) !== 2 || view.getUint32(8, true) !== view.byteLength) {
    throw new Error("Invalid GLB v2 header or byte length");
  }
  return buffer;
}

function resolveGlbUrl(url) {
  return new URL(url, globalThis.location?.href ?? "http://localhost/").href;
}

function glbBufferCacheFor(fetchFn) {
  let cache = glbBufferCaches.get(fetchFn);
  if (!cache) {
    cache = new Map();
    glbBufferCaches.set(fetchFn, cache);
  }
  return cache;
}

export function fetchDecodedGlbBuffer(url) {
  const resolved = resolveGlbUrl(url);
  const fetchFn = fetch;
  const cache = glbBufferCacheFor(fetchFn);
  let pending = cache.get(resolved);
  if (!pending) {
    pending = fetchFn(resolved, { cache: "no-cache" })
      .then((response) => {
        if (!response.ok) {
          const error = new Error(`HTTP ${response.status} loading ${url}`);
          error.response = response.url ? response : { status: response.status, url: resolved };
          throw error;
        }
        return response.arrayBuffer();
      })
      .then((buffer) => decodeGlbBuffer(buffer))
      .catch((error) => {
        if (cache.get(resolved) === pending) cache.delete(resolved);
        throw error;
      });
    cache.set(resolved, pending);
  }
  return pending;
}

export function loadDecodedGlb(loader, effectiveUrl) {
  if (typeof fetch !== "function" || typeof loader?.parseAsync !== "function") {
    return loader.loadAsync(effectiveUrl);
  }
  const resolved = resolveGlbUrl(effectiveUrl);
  const basePath = resolved.slice(0, resolved.lastIndexOf("/") + 1);
  // Reuse bytes, never a previously parsed scene. A late parser rejection
  // must not evict bytes already re-fetched by another instance.
  const cache = glbBufferCacheFor(fetch);
  const pending = fetchDecodedGlbBuffer(resolved);
  return pending.then(buffer => loader.parseAsync(buffer, basePath)).catch(error => {
    if (cache.get(resolved) === pending) cache.delete(resolved);
    throw error;
  });
}
