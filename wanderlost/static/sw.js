/* Wanderlost service worker, served at /sw.js (scope: the whole app).
 *
 * The server fills in CACHE (a digest of every static file) and PRECACHE
 * (the app shell: "/" and the static files, Leaflet included). Any change
 * to the app's files changes this script, so the browser installs the new
 * worker, which precaches afresh and deletes every older wanderlost cache.
 *
 * NETWORK FIRST. The shell and the static files always come from the server
 * when it answers; the cache is only the offline copy. A cache-first worker
 * (the earlier design) served the old CSS on the launch that found the new
 * worker, and an installed iPhone app resumed from the background never
 * launches at all, so a phone could sit on an old build through several
 * deploys (Dec 4: the Home tiles fix never reached the owner's phone).
 * Network first does not depend on which worker version is in control.
 *
 *   /, /index.html      the shell: network, else the cached copy (offline)
 *   /static/*           network (revalidated, never the HTTP cache's copy),
 *                       else the cached copy (offline)
 *   /api/*, /files/*    not handled here: always the network, never stored.
 *                       Trip data, photos and documents are never cached.
 *   everything else     not handled (sign-in page, map tiles, non-GET)
 */
'use strict';

const CACHE = '__CACHE_VERSION__';
const PRECACHE = ["__PRECACHE__"];
const PREFIX = 'wl-';

/** How a GET for `path` (same origin) is answered: 'shell', 'static' or null
 *  (not handled: the browser goes to the network as if there were no worker). */
function strategy(path) {
  if (path === '/' || path === '/index.html') return 'shell';
  if (path.startsWith('/static/')) return 'static';
  return null;
}

/** Only a plain, complete, same-origin 200 is worth keeping (never a
 *  redirect to the sign-in page). */
const storable = (res) => res && res.ok && res.status === 200 && res.type === 'basic' && !res.redirected;

async function put(cache, req, res) {
  if (storable(res)) await cache.put(req, res);
}

async function precache() {
  const cache = await caches.open(CACHE);
  // One by one: a shell that answers with a redirect (signed out) is simply
  // not stored, and does not fail the whole install.
  await Promise.all(PRECACHE.map(async (url) => {
    try { await put(cache, url, await fetch(new Request(url, { cache: 'reload', credentials: 'same-origin' }))); } catch (e) { /* fetched on first use */ }
  }));
}

async function cleanup() {
  for (const key of await caches.keys()) {
    if (key.startsWith(PREFIX) && key !== CACHE) await caches.delete(key);
  }
}

/** The server's answer, kept as the offline copy under `key`; the cached
 *  copy only when the server cannot be reached. Any answer from the server
 *  wins, even a redirect to the sign-in page. */
async function networkFirst(req, key, event) {
  const cache = await caches.open(CACHE);
  let res;
  try {
    // A static file is revalidated with the server (cache: 'no-cache'), so
    // an HTTP-cached copy can never stand in for the current file. A page
    // navigation keeps its own request (its mode cannot be copied).
    res = await (req.mode === 'navigate' ? fetch(req) : fetch(req, { cache: 'no-cache' }));
  } catch (e) {
    const hit = await cache.match(key);
    if (hit) return hit;
    throw e;
  }
  event.waitUntil(put(cache, key, res.clone()).catch(() => {}));
  return res;
}

if (typeof self !== 'undefined' && self.addEventListener) {
  self.addEventListener('install', (event) => {
    event.waitUntil(precache().then(() => self.skipWaiting()));
  });
  self.addEventListener('activate', (event) => {
    event.waitUntil(cleanup().then(() => self.clients.claim()));
  });
  self.addEventListener('fetch', (event) => {
    const req = event.request;
    if (req.method !== 'GET') return;
    const url = new URL(req.url);
    if (url.origin !== self.location.origin) return;
    const how = strategy(url.pathname);
    if (how === 'shell') event.respondWith(networkFirst(req, '/', event));
    else if (how === 'static') event.respondWith(networkFirst(req, url.pathname, event));
  });
  self.wlStrategy = strategy; // for the tests
  self.wlNetworkFirst = networkFirst;
}
