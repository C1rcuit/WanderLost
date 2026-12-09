/* WanderLost service worker, served at /sw.js (scope: the whole app).
 *
 * The server fills in CACHE (a digest of every static file) and PRECACHE
 * (the app SHELL only: "/", app.css, boot.js, the icons and the start
 * modules, under 200 KB; never MapLibre, Leaflet, photos or tiles). Any
 * change to the app's files changes this script, so the browser installs
 * the new worker, which precaches afresh and deletes older shell caches.
 *
 * The worker is an enhancement, never the only copy of anything: every
 * answer it keeps also lives on the server, and a browser that evicts its
 * caches (Safari does, after weeks without a visit) loses nothing.
 *
 *   /, /index.html     NETWORK FIRST: the server's page whenever it
 *                      answers, the cached copy only offline. The page names
 *                      the current fingerprinted files, so a deploy reaches
 *                      a phone on its next launch whatever worker is in
 *                      control (the Dec 4 lesson: a cache-first shell kept
 *                      an installed iPhone app on an old app.css).
 *   /static/v/<d>/*    CACHE FIRST, but only for answers the server marked
 *                      immutable (a fingerprinted URL with the current
 *                      digest): new contents always come under a new URL.
 *                      An old digest is answered no-cache and never kept.
 *   /static/*          network first, revalidated past the HTTP cache
 *   /api/<read>        network first; the last answer kept for offline use
 *                      (API_READS only: trips, a trip, settings, flights; never
 *                      /api/me, which carries the CSRF token, never a live
 *                      event stream, never a query string). Capped.
 *   /files/*.jpg etc.  stale-while-revalidate photos (images only, never
 *                      documents), capped at PHOTO_LIMIT, oldest out first
 *   everything else    not handled: sign-in pages, writes, map tiles
 *                      (another origin: the HTTP cache keeps them)
 *
 * Signing out (POST /logout) or a 401 from the API empties the trip-data
 * caches (API answers and photos), so a shared device keeps nothing of the
 * account after it signs out.
 */
'use strict';

const CACHE = '__CACHE_VERSION__';
const PRECACHE = ["__PRECACHE__"];
const PREFIX = 'wl-';
// Runtime caches outlive deploys (their names change only when their format
// does). The shell cache is CACHE above.
const ASSETS = 'wl-rt-assets-1';
const API = 'wl-rt-api-1';
const PHOTOS = 'wl-rt-photos-1';
const ASSET_LIMIT = 80;   // fingerprinted files (a deploy adds new names)
const API_LIMIT = 40;     // API answers
const PHOTO_LIMIT = 150;  // photos (a few hundred KB each)
const API_READS = /^\/api\/(config|settings|trips|flightlog|trips\/[^/]+|trips\/[^/]+\/access|flightlog\/[^/]+)$/;
const PHOTO = /^\/files\/.+\.(jpe?g|png|webp|gif|avif)$/i;

/** How a GET for `path` (same origin, no query unless noted) is answered:
 *  'shell', 'immutable', 'static', 'api', 'photo' or null (not handled: the
 *  browser goes to the network as if there were no worker). */
function strategy(path, search) {
  if (path === '/' || path === '/index.html') return 'shell';
  if (path.startsWith('/static/v/')) return 'immutable';
  if (path.startsWith('/static/')) return 'static';
  if (search) return null;
  if (API_READS.test(path)) return 'api';
  if (PHOTO.test(path)) return 'photo';
  return null;
}

/** Only a plain, complete, same-origin 200 is worth keeping (never a
 *  redirect to the sign-in page). */
const storable = (res) => res && res.ok && res.status === 200 && res.type === 'basic' && !res.redirected;
const immutable = (res) => storable(res) && /\bimmutable\b/.test((res.headers && res.headers.get && res.headers.get('Cache-Control')) || '');

async function put(cache, req, res) {
  if (storable(res)) await cache.put(req, res);
}

/** Drop the oldest entries beyond `limit` (keys() lists in insertion order). */
async function trim(cache, limit) {
  const keys = await cache.keys();
  for (let i = 0; i < keys.length - limit; i++) await cache.delete(keys[i]);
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
  const keep = new Set([CACHE, ASSETS, API, PHOTOS]);
  for (const key of await caches.keys()) {
    if (key.startsWith(PREFIX) && !keep.has(key)) await caches.delete(key);
  }
}

/** Forget the account's trip data (sign-out, or the session ended). */
async function forgetData() {
  await Promise.all([caches.delete(API), caches.delete(PHOTOS)]);
}

/** The server's answer, kept as the offline copy under `key`; the cached
 *  copy only when the server cannot be reached. Any answer from the server
 *  wins, even a redirect to the sign-in page. */
async function networkFirst(req, key, event, name, limit) {
  const cache = await caches.open(name || CACHE);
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
  if (name === API && res.status === 401) event.waitUntil(forgetData().catch(() => {}));
  event.waitUntil(put(cache, key, res.clone()).then(() => limit && trim(cache, limit)).catch(() => {}));
  return res;
}

/** A fingerprinted file: the kept copy if there is one, else the network
 *  (kept only when the server says it is immutable). */
async function immutableFirst(req, event) {
  const cache = await caches.open(ASSETS);
  // Any of our caches: the precached shell files are in the shell cache.
  const hit = await caches.match(req);
  if (hit) return hit;
  const res = await fetch(req);
  if (immutable(res)) event.waitUntil(cache.put(req, res.clone()).then(() => trim(cache, ASSET_LIMIT)).catch(() => {}));
  return res;
}

/** A photo: the kept copy at once (refreshed in the background), else the
 *  network. */
async function staleWhileRevalidate(req, event) {
  const cache = await caches.open(PHOTOS);
  const hit = await cache.match(req);
  const fresh = fetch(req).then((res) => {
    if (storable(res)) event.waitUntil(cache.put(req, res.clone()).then(() => trim(cache, PHOTO_LIMIT)).catch(() => {}));
    return res;
  });
  if (hit) {
    event.waitUntil(fresh.catch(() => {}));
    return hit;
  }
  return fresh;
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
    const url = new URL(req.url);
    if (url.origin !== self.location.origin) return;
    if (req.method === 'POST' && url.pathname === '/logout') {
      event.waitUntil(forgetData().catch(() => {}));
      return;
    }
    if (req.method !== 'GET') return;
    const how = strategy(url.pathname, url.search);
    if (how === 'shell') event.respondWith(networkFirst(req, '/', event));
    else if (how === 'immutable') event.respondWith(immutableFirst(req, event));
    else if (how === 'static') event.respondWith(networkFirst(req, url.pathname, event));
    else if (how === 'api') event.respondWith(networkFirst(req, url.pathname, event, API, API_LIMIT));
    else if (how === 'photo') event.respondWith(staleWhileRevalidate(req, event));
  });
  self.wlStrategy = strategy; // for the tests
  self.wlNetworkFirst = networkFirst;
  self.wlImmutableFirst = immutableFirst;
  self.wlForgetData = forgetData;
}
