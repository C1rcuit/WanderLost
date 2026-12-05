"""Perf pass (Dec 4): static files from memory with fingerprinted URLs,
cache headers, gzip, keep-alive, the shell precache budget, lazy route
modules, intent prefetch rules and the service worker's caching rules."""

import gzip
import http.client
import json
import os
import re
import shutil
import tempfile
import unittest
from unittest import mock

from wanderlost import assets, server

from tests.test_app import Base
from tests.test_pwa_stats_sun import GJS, JS, STATIC, run_js


def meta_assets(page):
    m = re.search(r'<meta name="wl-assets" content="([^"]*)">', page)
    return json.loads(m.group(1).replace("&quot;", '"').replace("&amp;", "&"))


class StaticCachingTests(Base):
    def get(self, path, **headers):
        return self.req("GET", path, headers=headers, raw=True)

    def versioned(self, rel):
        _, body, _ = self.get("/")
        m = re.search(r'="(/static/v/[0-9a-f]{12}/%s)"' % re.escape(rel), body.decode())
        self.assertIsNotNone(m, rel)
        return m.group(1)

    def test_versioned_url_is_immutable(self):
        url = self.versioned("app.css")
        s, body, r = self.get(url)
        self.assertEqual(s, 200)
        self.assertEqual(r.getheader("Cache-Control"), "public, max-age=31536000, immutable")
        with open(os.path.join(STATIC, "app.css"), "rb") as f:
            self.assertEqual(body, f.read())
        self.assertEqual(int(r.getheader("Content-Length")), len(body))

    def test_old_digest_gets_the_current_file_uncached(self):
        """A page from before a deploy asking for an old fingerprint gets the
        current file, never a 404, and never a year-long cache entry."""
        s, body, r = self.get("/static/v/000000000000/app.css")
        self.assertEqual(s, 200)
        self.assertEqual(r.getheader("Cache-Control"), "no-cache")
        self.assertEqual(self.get("/static/v/000000000000/nope.css")[0], 404)
        self.assertEqual(self.get("/static/v/000000000000/sw.js")[0], 404)  # never versioned

    def test_plain_url_revalidates_with_a_304(self):
        s, body, r = self.get("/static/js/util.js")
        self.assertEqual((s, r.getheader("Cache-Control")), (200, "no-cache"))
        etag = r.getheader("ETag")
        self.assertRegex(etag, r'^"[0-9a-f]{20}"$')
        s, body, r = self.get("/static/js/util.js", **{"If-None-Match": etag})
        self.assertEqual((s, body), (304, b""))
        self.assertEqual(r.getheader("ETag"), etag)

    def test_gzip_for_text_never_for_images(self):
        s, body, r = self.get("/static/app.css", **{"Accept-Encoding": "gzip, deflate, br"})
        self.assertEqual(r.getheader("Content-Encoding"), "gzip")
        self.assertEqual(r.getheader("Vary"), "Accept-Encoding")
        self.assertEqual(int(r.getheader("Content-Length")), len(body))
        with open(os.path.join(STATIC, "app.css"), "rb") as f:
            self.assertEqual(gzip.decompress(body), f.read())
        self.assertTrue(r.getheader("ETag").endswith('-gz"'))  # a different body, a different tag
        s, body, r = self.get("/static/icon-512.png", **{"Accept-Encoding": "gzip"})
        self.assertEqual(s, 200)
        self.assertIsNone(r.getheader("Content-Encoding"))
        # no gzip unless asked, and q=0 refuses it
        self.assertIsNone(self.get("/static/app.css")[2].getheader("Content-Encoding"))
        self.assertIsNone(self.get("/static/app.css", **{"Accept-Encoding": "gzip;q=0"})[2].getheader("Content-Encoding"))

    def test_index_no_cache_etag_and_asset_map(self):
        s, body, r = self.get("/", **{"Accept-Encoding": "gzip"})
        self.assertEqual(s, 200)
        self.assertEqual(r.getheader("Cache-Control"), "private, no-cache")
        self.assertEqual(r.getheader("Content-Encoding"), "gzip")
        page = gzip.decompress(body).decode()
        etag = r.getheader("ETag")
        s, body, r = self.get("/", **{"Accept-Encoding": "gzip", "If-None-Match": etag})
        self.assertEqual(s, 304)
        # Leaflet is no longer in the page: map views load it on demand.
        self.assertNotRegex(page, r'<(script|link)[^>]*leaflet')
        self.assertRegex(page, r'<script type="module" src="/static/v/[0-9a-f]{12}/js/main\.js"></script>')
        self.assertIn('<link rel="manifest" href="/static/manifest.json">', page)  # the app's identity keeps its URL
        amap = meta_assets(page)
        for rel in server.PAGE_FILES:
            url = amap["files"][rel]
            self.assertTrue(url.startswith("/static/v/") and url.endswith(rel), url)
            self.assertEqual(self.get(url)[2].getheader("Cache-Control"), assets.IMMUTABLE, url)
        self.assertEqual(set(amap["routes"]), set(server.ROUTE_MODULES))
        self.assertTrue(any(u.endswith("/js/trip.js") for u in amap["routes"]["trip"]))

    def test_api_json_gzipped_but_never_with_the_csrf_token(self):
        for i in range(30):
            self.new_trip("Compressible trip number %d" % i)
        s, body, r = self.get("/api/trips", **{"Accept-Encoding": "gzip"})
        self.assertEqual(r.getheader("Content-Encoding"), "gzip")
        self.assertEqual(len(json.loads(gzip.decompress(body))["trips"]), 30)
        self.assertEqual(r.getheader("Cache-Control"), "no-store")
        s, body, r = self.get("/api/me", **{"Accept-Encoding": "gzip"})
        self.assertEqual(s, 200)
        self.assertIsNone(r.getheader("Content-Encoding"))  # BREACH: never compress a secret

    def test_keep_alive_on_http_1_1(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.port, timeout=10)
        try:
            for path in ("/static/app.css", "/static/js/util.js", "/api/trips", "/sw.js"):
                conn.request("GET", path, headers={"X-Wanderlost": "1", "Accept-Encoding": "gzip"})
                r = conn.getresponse()
                body = r.read()
                self.assertEqual(r.version, 11, path)
                self.assertEqual(int(r.getheader("Content-Length")), len(body), path)
                self.assertFalse(r.will_close, path)
        finally:
            conn.close()

    def test_photo_revalidates_with_a_304(self):
        slug = self.new_trip()["slug"]
        os.makedirs(os.path.join(self.dir, "trips", slug, "images"), exist_ok=True)
        with open(os.path.join(self.dir, "trips", slug, "images", "a.png"), "wb") as f:
            with open(os.path.join(STATIC, "icon-192.png"), "rb") as src:
                f.write(src.read())
        s, body, r = self.get("/files/%s/images/a.png" % slug, **{"Accept-Encoding": "gzip"})
        self.assertEqual(s, 200)
        self.assertIsNone(r.getheader("Content-Encoding"))
        s, body, r = self.get("/files/%s/images/a.png" % slug, **{"If-None-Match": r.getheader("ETag")})
        self.assertEqual((s, body), (304, b""))

    def test_prefetches_are_logged(self):
        seen = []
        with mock.patch.object(server.Handler, "log_message", lambda self, fmt, *a: seen.append(fmt % a)):
            self.get("/api/trips", **{"Sec-Purpose": "prefetch"})
            self.get("/api/trips", **{"X-Purpose": "prefetch"})
            self.get("/api/trips")
        self.assertEqual(len([l for l in seen if l.startswith("prefetch")]), 2, seen)

    def test_get_never_signs_out(self):
        """Actions are POST only: a prefetched or followed GET /logout does
        nothing."""
        s, _, _ = self.get("/logout")
        self.assertNotEqual(s, 200)


class ShellTests(unittest.TestCase):
    def test_precache_is_the_shell_only_and_small(self):
        tree = server.static_tree()
        version, files = server.static_manifest()
        size = sum(len(tree.files[r].gzipped() or tree.files[r].body) for r in files)
        self.assertLessEqual(size, server.PRECACHE_BUDGET, size)
        for rel in files:
            self.assertFalse(rel.startswith(("vendor/", "share/")), rel)
            self.assertNotIn(rel, ("js/trip.js", "js/home.js", "js/flightsclaude.js", "js/map.js", "js/globe.js", "sw.js"))
        for must in ("app.css", "js/main.js", "js/pwa.js", "js/util.js", "manifest.json", "icon-192.png"):
            self.assertIn(must, files)

    def test_module_closure(self):
        tmp = tempfile.mkdtemp()
        try:
            os.makedirs(os.path.join(tmp, "js", "sub"))
            files = {
                "js/a.js": "/* import x from './nope.js' */\nimport { b } from './b.js';\nimport './sub/c.js';\n"
                           "export { d } from \"./d.js\";\nconst u = 'https://x.example//y';\nimport('./lazy.js');\n",
                "js/b.js": "import { a } from './a.js';\nexport const b = 1;\n",
                "js/sub/c.js": "import '../b.js';\n",
                "js/d.js": "export const d = 1;\n",
                "js/lazy.js": "export const z = 1;\n",
                "js/nope.js": "",
            }
            for rel, src in files.items():
                with open(os.path.join(tmp, rel), "w") as f:
                    f.write(src)
            tree = assets.Tree(tmp, "x")
            self.assertEqual(tree.module_closure("js/a.js"), ["js/b.js", "js/sub/c.js", "js/d.js", "js/a.js"])
            # per-directory fingerprints: js/sub changes alone leave js/ alone
            before = dict(tree.groups)
            with open(os.path.join(tmp, "js", "sub", "c.js"), "a") as f:
                f.write("// changed\n")
            after = assets.Tree(tmp, "y").groups
            self.assertNotEqual(before["js/sub"], after["js/sub"])
            self.assertEqual(before["js"], after["js"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_no_module_captures_leaflet_at_import(self):
        """Leaflet loads on demand, so a module-level `const L = window.L`
        can capture undefined (a race the trip view lost in WebKit)."""
        for name in sorted(os.listdir(JS)):
            with open(os.path.join(JS, name), encoding="utf-8") as f:
                self.assertNotRegex(f.read(), r"(?m)^(const|let|var)\s+L\s*=", name)

    def test_main_loads_modes_on_demand(self):
        with open(os.path.join(JS, "main.js"), encoding="utf-8") as f:
            main = f.read()
        for name in ("trip", "trips", "home", "flightsclaude"):
            self.assertNotRegex(main, r"^import .* from './%s\.js';" % name)
            self.assertIn("import('./%s.js')" % name, main)
        with open(os.path.join(STATIC, "index.html"), encoding="utf-8") as f:
            self.assertNotIn("leaflet", f.read())


@unittest.skipUnless(GJS, "gjs (a JavaScript runtime) is not installed")
class PrefetchRuleTests(unittest.TestCase):
    def test_allowlist_and_exclusions(self):
        r = run_js("""
import { prefetchTarget, saveData } from 'file://%s';
const here = { origin: 'https://wl.example' };
const u = (s) => { const m = /^(https?:\\/\\/[^/]+)(\\/[^?#]*)(\\?[^#]*)?(#.*)?$/.exec(s); return { origin: m[1], pathname: m[2], search: m[3] || '', hash: m[4] || '' }; };
const route = (s) => { const t = prefetchTarget(u(s), here); return t ? t.route + (t.api ? ' ' + t.api : '') : null; };
const want = {
  'https://wl.example/#/trips': 'trips',
  'https://wl.example/#/trip/tokyo-2026': 'trip /trips/tokyo-2026',
  'https://wl.example/#/trip/caf%%C3%%A9': 'trip /trips/caf%%C3%%A9',
  'https://wl.example/#/flights': 'flights',
  'https://wl.example/#/': 'home',
  'https://wl.example/': 'home',
  'https://wl.example/#/trip/x/edit': null,
  'https://wl.example/#/trip/x?y=1': null,
  'https://wl.example/?q=1#/trips': null,
  'https://wl.example/logout': null,
  'https://wl.example/#/admin': null,
  'https://wl.example/#/settings': null,
  'https://wl.example/#/flights/delete': null,
  'https://wl.example/api/trips': null,
  'https://wl.example/files/x/a.jpg': null,
  'https://wl.example/s/abc': null,
  'https://other.example/#/trips': null,
};
for (const [k, w] of Object.entries(want)) if (route(k) !== w) throw new Error(k + ' -> ' + route(k));
if (!saveData({ saveData: true }) || !saveData({ effectiveType: '2g' }) || !saveData({ effectiveType: 'slow-2g' })) throw new Error('save-data gate');
if (saveData({ effectiveType: '4g' }) || saveData(undefined)) throw new Error('gate too eager');
print('ALL OK');
""" % os.path.join(JS, "prefetch.js"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("ALL OK", r.stdout, r.stdout + r.stderr)

    def test_no_prefetch_convention_and_gates_in_the_dom_layer(self):
        with open(os.path.join(JS, "prefetch.js"), encoding="utf-8") as f:
            src = f.read()
        self.assertIn("closest('.no-prefetch')", src)
        self.assertIn("HOVER_MS = 65", src)
        self.assertIn("'touchstart'", src)
        self.assertIn("saveData(navigator.connection)", src)
        with open(os.path.join(JS, "state.js"), encoding="utf-8") as f:
            self.assertIn("'X-Purpose': 'prefetch'", f.read())
        self.assertNotIn("speculationrules", src.lower().replace("speculation rules", ""))  # see the module's note


@unittest.skipUnless(GJS, "gjs (a JavaScript runtime) is not installed")
class WorkerCachingTests(unittest.TestCase):
    PRELUDE = """
const src = imports.gi.GLib.file_get_contents('%s')[1];
const text = new TextDecoder().decode(src);
const listeners = {};
globalThis.self = { location: { origin: 'https://wl.example' }, addEventListener: (t, f) => { listeners[t] = f; } };
globalThis.URL = globalThis.URL || class { constructor(u) { const m = /^(https?:\\/\\/[^/]+)(\\/[^?#]*)(\\?[^#]*)?/.exec(u); this.origin = m[1]; this.pathname = m[2]; this.search = m[3] || ''; } };
(0, eval)(text);
const hdrs = (cc) => ({ get: (k) => (k === 'Cache-Control' ? cc : null) });
const resp = (body, cc, status) => ({ body, ok: (status || 200) === 200, status: status || 200, type: 'basic', redirected: false,
  headers: hdrs(cc || ''), clone() { return this; } });
const stores = new Map();
const store = (n) => { if (!stores.has(n)) stores.set(n, new Map()); return stores.get(n); };
const keyOf = (k) => (typeof k === 'string' ? k : k.url);
globalThis.caches = {
  open: async (n) => { const s = store(n); return { match: async (k) => s.get(keyOf(k)) || null, put: async (k, v) => { s.set(keyOf(k), v); },
    keys: async () => [...s.keys()], delete: async (k) => s.delete(keyOf(k)) }; },
  match: async (k) => { for (const s of stores.values()) if (s.has(keyOf(k))) return s.get(keyOf(k)); return null; },
  keys: async () => [...stores.keys()],
  delete: async (n) => stores.delete(n),
};
"""

    def check(self, body):
        r = run_js(self.PRELUDE % os.path.join(STATIC, "sw.js") + body)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("ALL OK", r.stdout, r.stdout + r.stderr)

    def test_strategy_table(self):
        self.check("""
const s = self.wlStrategy;
const want = [['/', '', 'shell'], ['/static/v/0123456789ab/app.css', '', 'immutable'], ['/static/app.css', '', 'static'],
  ['/api/trips', '', 'api'], ['/api/trips/x', '', 'api'], ['/api/trips/x/access', '', 'api'], ['/api/flightlog', '', 'api'],
  ['/api/me', '', null], ['/api/trips/x/events', '', null], ['/api/search', '?q=a', null], ['/api/trips', '?x=1', null],
  ['/api/admin', '', null], ['/api/trips/x/share-link', '', null],
  ['/files/x/images/a.jpg', '', 'photo'], ['/files/x/docs/a.pdf', '', null], ['/login', '', null], ['/sw.js', '', null]];
for (const [p, q, w] of want) if (s(p, q) !== w) throw new Error(p + q + ': ' + s(p, q));
print('ALL OK');
""")

    def test_cache_first_only_for_immutable_answers(self):
        self.check("""
const pending = [];
const ev = { waitUntil: (p) => pending.push(p) };
let calls = 0;
let cc = 'public, max-age=31536000, immutable';
globalThis.fetch = async () => { calls++; return resp('v' + calls, cc); };
(async () => {
  const a = { url: 'https://wl.example/static/v/aaaaaaaaaaaa/app.css' };
  let r = await self.wlImmutableFirst(a, ev); await Promise.all(pending);
  r = await self.wlImmutableFirst(a, ev);
  if (r.body !== 'v1' || calls !== 1) throw new Error('immutable file fetched again: ' + calls);
  cc = 'no-cache'; // an old digest: the server answered with the current file, not to be kept
  const b = { url: 'https://wl.example/static/v/bbbbbbbbbbbb/app.css' };
  await self.wlImmutableFirst(b, ev); await Promise.all(pending);
  await self.wlImmutableFirst(b, ev);
  if (calls !== 3) throw new Error('a no-cache answer was kept: ' + calls);
  print('ALL OK');
})().catch((e) => print('FAIL ' + e.message));
""")

    def test_sign_out_and_401_forget_trip_data(self):
        self.check("""
(async () => {
  const pending = [];
  const ev = (url, method) => ({ request: { url, method }, respondWith: () => {}, waitUntil: (p) => pending.push(p) });
  (await caches.open('wl-rt-api-1')).put('/api/trips', resp('trips'));
  (await caches.open('wl-rt-photos-1')).put('https://wl.example/files/x/a.jpg', resp('jpg'));
  (await caches.open('wl-shell')).put('/', resp('shell'));
  listeners.fetch(ev('https://wl.example/logout', 'POST'));
  await Promise.all(pending);
  if (stores.has('wl-rt-api-1') || stores.has('wl-rt-photos-1')) throw new Error('trip data kept after sign-out');
  if (!stores.has('wl-shell')) throw new Error('the shell need not go');
  (await caches.open('wl-rt-api-1')).put('/api/trips', resp('trips'));
  globalThis.fetch = async () => resp('', '', 401);
  const p2 = [];
  await self.wlNetworkFirst({ url: 'https://wl.example/api/trips/x' }, '/api/trips/x', { waitUntil: (p) => p2.push(p) }, 'wl-rt-api-1', 40);
  await Promise.all(p2);
  if ((stores.get('wl-rt-api-1') || new Map()).has('/api/trips')) throw new Error('trip data kept after a 401');
  print('ALL OK');
})().catch((e) => print('FAIL ' + e.message));
""")

    def test_runtime_caches_survive_a_deploy_old_shells_do_not(self):
        with open(os.path.join(STATIC, "sw.js"), encoding="utf-8") as f:
            sw = f.read()
        self.assertIn("const keep = new Set([CACHE, ASSETS, API, PHOTOS]);", sw)
        for cap in ("ASSET_LIMIT", "API_LIMIT", "PHOTO_LIMIT"):
            self.assertRegex(sw, r"const %s = \d+;" % cap)


if __name__ == "__main__":
    unittest.main()
