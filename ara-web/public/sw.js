/* Ara PWA Service Worker — SSE-safe network-first shell with runtime precaching and pruning. */
const SHELL_CACHE = 'ara-shell-v3';

const SHELL_PATH_PREFIXES = ['/assets/', '/icons/'];
const STATIC_SHELL_PATHS = [
  '/',
  '/manifest.webmanifest',
  '/icons/favicon.svg',
  '/icons/apple-touch-icon.png',
  '/icons/icon-192.png',
  '/icons/icon-512.png',
];
const SHELL_EXACT_PATHS = new Set([
  ...STATIC_SHELL_PATHS,
  '/index.html',
  '/favicon.svg',
  '/apple-touch-icon.png',
]);

// Discover hashed Vite JS/CSS and icon URLs from fetched index.html at runtime.
function extractHtmlShellPaths(html) {
  const paths = new Set();
  const attrRe = /(?:src|href)=["'](\/(?:assets|icons)\/[^"'#?\s<>]+)["']/gi;
  let match;
  while ((match = attrRe.exec(html)) !== null) {
    paths.add(match[1]);
  }
  return [...paths];
}

// Vite emits relative dynamic imports and static links between hashed chunks.
function extractRelativeChunks(jsText, includeDynamic = false) {
  const paths = new Set();
  const staticImport = /(?:^|[;\n])\s*(?:import|export)\s*(?:[^;"'`]*?\bfrom\s*)?["'`]\.\/([\w.-]+\.js)["'`]/g;
  for (const [, name] of jsText.matchAll(staticImport)) paths.add(`/assets/${name}`);
  if (includeDynamic) {
    const dynamicImport = /\bimport\(\s*["'`]\.\/([\w.-]+\.js)["'`]\s*\)/g;
    for (const [, name] of jsText.matchAll(dynamicImport)) paths.add(`/assets/${name}`);
    const preloadedCss = /["'`]\/?assets\/([\w.-]+\.css)["'`]/g;
    for (const [, name] of jsText.matchAll(preloadedCss)) paths.add(`/assets/${name}`);
  }
  return paths;
}

function canonicalCacheKey(pathname) {
  return pathname === '/index.html' ? '/' : pathname;
}

function isShellRequest(request, url) {
  if (request.method !== 'GET') return false;
  if (url.origin !== self.location.origin) return false;
  // Never intercept SSE streams, AG-UI, threads, project proxies, or API routes.
  if (request.mode === 'navigate') {
    return url.pathname === '/' || url.pathname === '/index.html';
  }
  if (SHELL_EXACT_PATHS.has(url.pathname)) return true;
  return SHELL_PATH_PREFIXES.some((prefix) => url.pathname.startsWith(prefix));
}

async function cacheAssetPath(cache, path, { immutable = false } = {}) {
  if (immutable) {
    const existing = await cache.match(path);
    if (existing) return existing;
  }
  const resp = await fetch(new Request(path, { cache: immutable ? 'default' : 'no-cache' }));
  if (resp.ok && resp.type === 'basic') {
    await cache.put(path, resp.clone());
    return resp;
  }
  return null;
}

async function pruneStaleAssets(cache, keepPaths) {
  const requests = await cache.keys();
  await Promise.all(
    requests.map((req) => {
      const url = new URL(req.url);
      if (url.origin !== self.location.origin) return null;
      // Delete query-string duplicates or assets not referenced by the active shell.
      if (url.search || !keepPaths.has(url.pathname)) {
        return cache.delete(req);
      }
      return null;
    }),
  );
}

async function notifyClientsOfUpdate(assetPaths) {
  const clients = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
  for (const client of clients) {
    client.postMessage({ type: 'ARA_SHELL_UPDATED', assets: assetPaths });
  }
}

async function syncShellFromHtml(cache, html, { includeStatic = false, notify = false } = {}) {
  const discovered = extractHtmlShellPaths(html);
  const discoveredAssets = discovered.filter((p) => p.startsWith('/assets/'));
  const cachedKeys = await cache.keys();
  const cachedPaths = new Set(
    cachedKeys
      .map((req) => new URL(req.url))
      .filter((u) => u.origin === self.location.origin && !u.search)
      .map((u) => u.pathname),
  );

  // Skip work on repeat loads when every entry asset for this build is already cached and clean.
  const hasNewAssets = discoveredAssets.some((p) => !cachedPaths.has(p));
  const hasStaleQueryKeys = cachedKeys.some((req) => Boolean(new URL(req.url).search));
  const cachedEntryCount = [...cachedPaths].filter((p) => /^\/assets\/index-.*\.(?:js|css)$/.test(p)).length;
  if (!includeStatic && !hasNewAssets && !hasStaleQueryKeys && cachedEntryCount <= discoveredAssets.length) {
    return;
  }

  const keepPaths = new Set([...STATIC_SHELL_PATHS, ...discovered]);
  const visited = new Set();
  async function precacheAsset(path, isEntry = false) {
    if (visited.has(path)) return;
    visited.add(path);
    keepPaths.add(path);
    const response = await cacheAssetPath(cache, path, { immutable: true });
    if (!response || !path.endsWith('.js')) return;
    const js = await response.text();
    await Promise.allSettled(
      [...extractRelativeChunks(js, isEntry)].map((dependency) => precacheAsset(dependency)),
    );
  }

  await Promise.allSettled(discoveredAssets.map((path) => precacheAsset(path, true)));

  if (includeStatic) {
    const staticToFetch = [...new Set([...STATIC_SHELL_PATHS, ...discovered])].filter(
      (p) => p !== '/' && !p.startsWith('/assets/'),
    );
    await Promise.allSettled(
      staticToFetch.map((path) => cacheAssetPath(cache, path, { immutable: false })),
    );
  }

  await pruneStaleAssets(cache, keepPaths);

  if (notify && hasNewAssets && discoveredAssets.length > 0) {
    await notifyClientsOfUpdate(discoveredAssets);
  }
}

async function precacheShell() {
  const cache = await caches.open(SHELL_CACHE);
  const indexResp = await fetch(new Request('/', { cache: 'no-cache' }));
  if (!indexResp.ok || indexResp.type !== 'basic') return;
  const html = await indexResp.clone().text();
  await cache.put('/', indexResp);
  await syncShellFromHtml(cache, html, { includeStatic: true, notify: false });
}

self.addEventListener('install', (event) => {
  event.waitUntil(
    precacheShell()
      .catch(() => {
        // Best-effort precache; network-first fetch handler still populates cache online.
      })
      .then(() => self.skipWaiting()),
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    (async () => {
      const keys = await caches.keys();
      await Promise.all(
        keys
          .filter((key) => key.startsWith('ara-shell-') && key !== SHELL_CACHE)
          .map((key) => caches.delete(key)),
      );
      await self.clients.claim();
    })(),
  );
});

self.addEventListener('fetch', (event) => {
  const { request } = event;
  const url = new URL(request.url);
  if (!isShellRequest(request, url)) return;

  const isHtmlNav =
    request.mode === 'navigate' || url.pathname === '/' || url.pathname === '/index.html';
  const cacheKey = canonicalCacheKey(url.pathname);

  event.respondWith(
    (async () => {
      try {
        // Bypass HTTP heuristic caching for HTML/manifest/icons so new builds arrive immediately.
        // Use request.url rather than `new Request(request, ...)` because mode==='navigate' cannot be cloned.
        const response =
          isHtmlNav || !url.pathname.startsWith('/assets/')
            ? await fetch(request.url, { cache: 'no-cache', credentials: 'same-origin' })
            : await fetch(request);
        if (response && response.ok && response.type === 'basic') {
          const cache = await caches.open(SHELL_CACHE);
          const cloneForCache = response.clone();
          if (isHtmlNav) {
            const htmlClone = response.clone();
            event.waitUntil(
              (async () => {
                await cache.put('/', cloneForCache);
                const html = await htmlClone.text();
                await syncShellFromHtml(cache, html, { notify: true });
              })().catch(() => {}),
            );
          } else {
            event.waitUntil(cache.put(cacheKey, cloneForCache).catch(() => {}));
          }
        }
        return response;
      } catch (err) {
        const cache = await caches.open(SHELL_CACHE);
        const cached = await cache.match(cacheKey);
        if (cached) return cached;
        if (isHtmlNav) {
          const indexCached = await cache.match('/');
          if (indexCached) return indexCached;
        }
        throw err;
      }
    })(),
  );
});
