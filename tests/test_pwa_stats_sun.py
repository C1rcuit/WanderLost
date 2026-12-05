"""The PWA shell (manifest, service worker), the trips-page stats and the
sunrise/sunset calculation. The JavaScript checks run under gjs when it is
installed (as in test_service.py). No network."""

import json
import os
import re
import shutil
import struct
import subprocess
import tempfile
import unittest

from wanderlost import assets, server

from tests.test_app import Base, Server

STATIC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "wanderlost", "static")
JS = os.path.join(STATIC, "js")
GJS = shutil.which("gjs")


class ManifestAndWorkerTests(Base):
    def get(self, path, **kw):
        return self.req("GET", path, raw=True, **kw)

    def test_manifest(self):
        s, body, r = self.get("/static/manifest.json")
        self.assertEqual(s, 200)
        self.assertEqual(r.getheader("Content-Type"), "application/manifest+json; charset=utf-8")
        m = json.loads(body)
        self.assertEqual((m["start_url"], m["scope"], m["display"]), ("/", "/", "standalone"))
        self.assertEqual(sorted(i["src"] for i in m["icons"]), ["/static/icon-192.png", "/static/icon-512.png"])
        for icon in m["icons"]:
            s, png, r = self.get(icon["src"])
            self.assertEqual(s, 200)
            self.assertEqual(r.getheader("Content-Type"), "image/png")
            w, h = struct.unpack(">II", png[16:24])
            self.assertEqual("%dx%d" % (w, h), icon["sizes"])

    def test_worker_is_served_from_the_root(self):
        s, body, r = self.get("/sw.js")
        self.assertEqual(s, 200)
        self.assertEqual(r.getheader("Content-Type"), "text/javascript; charset=utf-8")
        self.assertEqual(r.getheader("Cache-Control"), "no-cache")
        text = body.decode()
        self.assertNotIn("__CACHE_VERSION__", text)
        self.assertNotIn("__PRECACHE__", text)
        version = re.search(r"const CACHE = '(wl-[0-9a-f]{16})';", text).group(1)
        pre = json.loads(re.search(r"const PRECACHE = (\[.*?\]);", text).group(1))
        self.assertEqual(pre[0], "/")
        # The shell only, at fingerprinted URLs (perf pass, Dec 4); Leaflet
        # and the route modules are kept by the worker on first use.
        plain = [re.sub(r"^/static/v/[0-9a-f]{12}/", "/static/", p) for p in pre]
        for must in ("/static/app.css", "/static/js/main.js", "/static/js/pwa.js",
                     "/static/manifest.json", "/static/icon-192.png"):
            self.assertIn(must, plain)
        self.assertEqual([p for p in plain if "/vendor/" in p], [])
        for path in pre:
            self.assertFalse(path.startswith(("/api/", "/files/")), path)
            self.assertNotIn("LICENSE", path)
            self.assertNotEqual(path, "/static/sw.js")
            if path != "/":
                s, _, _ = self.get(path)
                self.assertEqual(s, 200, path)
        # the same files give the same version
        self.assertIn(version, self.get("/sw.js")[1].decode())
        s, _ = self.req("POST", "/sw.js", {})
        self.assertEqual(s, 404)

    def test_version_follows_the_static_files(self):
        tmp = tempfile.mkdtemp(prefix="wanderlost-static-")
        old = server.STATIC_DIR
        try:
            copy = os.path.join(tmp, "static")
            shutil.copytree(STATIC, copy)
            server.STATIC_DIR = copy
            self.addCleanup(setattr, assets, "CHECK_EVERY", assets.CHECK_EVERY)
            assets.CHECK_EVERY = 0  # look at the files on every call
            v1, files = server.static_manifest()
            self.assertEqual(server.static_manifest()[0], v1)
            with open(os.path.join(copy, "js", "util.js"), "a") as f:
                f.write("\n// changed\n")
            v2, _ = server.static_manifest()
            self.assertNotEqual(v1, v2)
            self.assertTrue(v2.startswith("wl-"))
        finally:
            server.STATIC_DIR = old
            shutil.rmtree(tmp, ignore_errors=True)

    def test_index_links_the_shell(self):
        s, body, _ = self.get("/")
        page = re.sub(r"/static/v/[0-9a-f]{12}/", "/static/", body.decode())  # fingerprinted URLs
        self.assertIn('<link rel="manifest" href="/static/manifest.json">', page)
        self.assertIn('<script type="module" src="/static/js/pwa.js"></script>', page)
        self.assertIn('id="search-q"', page)
        self.assertNotRegex(page, r"<script>(?!</script>)")  # no inline script (CSP)
        with open(os.path.join(JS, "pwa.js"), encoding="utf-8") as f:
            self.assertIn("register('/sw.js', { scope: '/' })", f.read())

    def test_worker_and_manifest_need_no_sign_in(self):
        """They hold no data, like /static/; everything else stays gated."""
        self.srv.stop()
        self.srv = Server(self.dir, WANDERLOST_PASSWORD="fictional-test-password")
        for path in ("/sw.js", "/static/manifest.json"):
            s, _, _ = self.get(path)
            self.assertEqual(s, 200, path)
        s, _, r = self.get("/")
        self.assertEqual((s, r.getheader("Location")), (303, "/login"))


def run_js(source):
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "check.js")
        with open(path, "w", encoding="utf-8") as f:
            f.write(source)
        return subprocess.run([GJS, "-m", path], capture_output=True, text=True, timeout=60)


@unittest.skipUnless(GJS, "gjs (a JavaScript runtime) is not installed")
class FrontEndTests(unittest.TestCase):
    def check(self, source):
        r = run_js(source)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("ALL OK", r.stdout, r.stdout + r.stderr)
        return r.stdout

    def test_worker_routes(self):
        """The worker answers the shell, static files, the API's plain reads
        and photos (perf pass, Dec 4; see sw.js), and never touches the
        sign-in pages, /api/me, event streams, documents, non-GET requests
        or other origins."""
        self.check("""
const src = imports.gi.GLib.file_get_contents('%s')[1];
const text = new TextDecoder().decode(src);
const listeners = {};
globalThis.self = { location: { origin: 'https://wl.example' }, addEventListener: (t, f) => { listeners[t] = f; } };
(0, eval)(text);
const s = self.wlStrategy;
const want = { '/': 'shell', '/index.html': 'shell', '/static/app.css': 'static', '/static/vendor/leaflet/leaflet.js': 'static',
  '/static/icon-192.png': 'static', '/static/v/0123456789ab/app.css': 'immutable', '/api/trips': 'api',
  '/api/trips/x/calendar.ics': null, '/files/x/images/a.jpg': 'photo', '/files/x/docs/a.pdf': null,
  '/login': null, '/sw.js': null, '/api/search': null, '/api/me': null, '/api/trips/x/events': null };
for (const [p, w] of Object.entries(want)) if (s(p) !== w) throw new Error(p + ': ' + s(p));
for (const t of ['install', 'activate', 'fetch']) if (typeof listeners[t] !== 'function') throw new Error('no ' + t);
let answered = 0;
const ev = (url, method) => ({ request: { url, method: method || 'GET' }, respondWith: () => { answered++; }, waitUntil: () => {} });
globalThis.URL = globalThis.URL || class { constructor(u) { const m = /^(https?:\\/\\/[^/]+)(\\/[^?#]*)/.exec(u); this.origin = m[1]; this.pathname = m[2]; } };
for (const u of ['https://wl.example/api/me', 'https://wl.example/api/trips/a/events', 'https://wl.example/files/a/docs/b.pdf',
                 'https://tiles.example/1/2/3.png', 'https://wl.example/login']) listeners.fetch(ev(u));
listeners.fetch(ev('https://wl.example/static/app.css', 'POST'));
if (answered) throw new Error('answered ' + answered + ' request(s) it must leave alone');
globalThis.caches = { open: async () => ({ match: async () => null, put: async () => {} }) };
globalThis.fetch = async () => ({ ok: true, status: 200, type: 'basic', redirected: false, clone() { return this; } });
listeners.fetch(ev('https://wl.example/static/app.css'));
listeners.fetch(ev('https://wl.example/'));
if (answered !== 2) throw new Error('shell/static not answered: ' + answered);
const cacheName = /const CACHE = '([^']+)'/.exec(text)[1];
if (cacheName !== '__CACHE_VERSION__') throw new Error('template placeholder changed: ' + cacheName);
print('ALL OK');
""" % os.path.join(STATIC, "sw.js"))

    def test_worker_is_network_first(self):
        """An update reaches the phone on the next launch whatever worker is
        in control: the server's copy always wins over the cached one (a
        cache-first worker kept an installed iPhone app on an old app.css,
        owner report Dec 4), static files are revalidated past the HTTP
        cache, and the cached copy is used only when the server cannot be
        reached."""
        self.check("""
const src = imports.gi.GLib.file_get_contents('%s')[1];
const text = new TextDecoder().decode(src);
globalThis.self = { location: { origin: 'https://wl.example' }, addEventListener: () => {} };
(0, eval)(text);
const nf = self.wlNetworkFirst;
const resp = (body) => ({ body, ok: true, status: 200, type: 'basic', redirected: false, clone() { return this; } });
const store = new Map([['/static/app.css', resp('old css')], ['/', resp('old shell')]]);
globalThis.caches = { open: async () => ({ match: async (k) => store.get(k) || null, put: async (k, v) => { store.set(k, v); } }) };
const pending = [];
const ev = { waitUntil: (p) => pending.push(p) };
let calls = [];
let online = true;
globalThis.fetch = async (req, init) => {
  calls.push([req, init]);
  if (!online) throw new TypeError('offline');
  return resp('new ' + (req.url.endsWith('/') ? 'shell' : 'css'));
};
const css = { url: 'https://wl.example/static/app.css', mode: 'cors' };
const nav = { url: 'https://wl.example/', mode: 'navigate' };
(async () => {
  let r = await nf(css, '/static/app.css', ev);
  if (r.body !== 'new css') throw new Error('static from cache while online: ' + r.body);
  if (!calls[0][1] || calls[0][1].cache !== 'no-cache') throw new Error('static not revalidated: ' + JSON.stringify(calls[0][1]));
  r = await nf(nav, '/', ev);
  if (r.body !== 'new shell') throw new Error('shell from cache while online: ' + r.body);
  if (calls[1][1] !== undefined) throw new Error('navigation request was copied with an init');
  await Promise.all(pending);
  if (store.get('/static/app.css').body !== 'new css' || store.get('/').body !== 'new shell') throw new Error('offline copy not refreshed');
  online = false;
  r = await nf(css, '/static/app.css', ev);
  if (r.body !== 'new css') throw new Error('offline: no cached copy: ' + r.body);
  let failed = false;
  try { await nf({ url: 'https://wl.example/static/none.js', mode: 'cors' }, '/static/none.js', ev); } catch (e) { failed = true; }
  if (!failed) throw new Error('offline and uncached must fail');
  print('ALL OK');
})().catch((e) => { print('FAIL ' + e.message); });
""" % os.path.join(STATIC, "sw.js"))

    def test_app_asks_for_updates_when_resumed(self):
        """An installed iPhone app is resumed, not reloaded: the page asks
        for a new worker whenever it becomes visible."""
        with open(os.path.join(JS, "pwa.js"), encoding="utf-8") as f:
            js = f.read()
        self.assertIn("addEventListener('visibilitychange'", js)
        self.assertIn("r.update()", js)
        with open(os.path.join(STATIC, "sw.js"), encoding="utf-8") as f:
            sw = f.read()
        self.assertNotIn("cacheFirst", sw)
        self.assertIn("event.respondWith(networkFirst(req, '/', event))", sw)
        self.assertIn("event.respondWith(networkFirst(req, url.pathname, event))", sw)

    def test_stats(self):
        self.check("""
import { tripStats, tripSpan, flag } from 'file://%s/stats.js';
const eq = (a, b, m) => { if (JSON.stringify(a) !== JSON.stringify(b)) throw new Error(m + ': ' + JSON.stringify(a) + ' != ' + JSON.stringify(b)); };
const entry = (cc) => ({ title: 'x', country_code: cc });
const trips = [
  { slug: 'past', name: 'Past trip', start_date: '2030-01-01', end_date: '2030-01-05',
    days: [{ date: '2030-01-01', entries: [entry('QX'), entry('qy'), entry('')] }],
    ideas: [entry('ZZ')],
    expenses: [{ amount: 100.10, currency: 'EUR', status: 'paid' }, { amount: 50, currency: 'EUR', status: 'planned' },
               { amount: 0.2, currency: 'EUR', status: 'Paid' }, { amount: 1000, currency: 'JPY', status: 'paid' },
               { amount: null, currency: 'GBP', status: 'paid' }] },
  { slug: 'now', name: 'Current trip', start_date: '2030-03-08', end_date: '2030-03-12',
    days: [{ date: '2030-03-08', entries: [entry('QX')] }], expenses: [{ amount: 10, currency: 'USD', status: 'paid' }] },
  { slug: 'soon', name: 'Next trip', start_date: '2030-04-01', end_date: '',
    days: [{ date: '2030-04-01', entries: [] }, { date: '2030-04-03', entries: [entry('QZ')] }], expenses: [] },
  { slug: 'later', name: 'Later trip', start_date: '2030-06-01', end_date: '2030-06-02', days: [], expenses: [] },
  { slug: 'undated', name: 'No dates', start_date: '', end_date: '', days: [{ date: '', entries: [] }, { date: '', entries: [] }], expenses: [] },
];
const s = tripStats(trips, '2030-03-10');
eq(s.trips, 5, 'trips');
eq(s.countries, ['QX', 'QY', 'QZ'], 'countries (ideas are not visits, codes upper-cased, distinct)');
// 5 + 5 + 3 (Apr 1..3 from its days) + 2 + 2 (undated: its day count)
eq(s.days, 17, 'days');
eq(s.daysPast, 5 + 3, 'days so far');
eq(s.next, { slug: 'soon', name: 'Next trip', date: '2030-04-01', inDays: 22 }, 'next');
eq(s.current, { slug: 'now', name: 'Current trip', day: 3, of: 5 }, 'current');
eq(s.spent, [{ cur: 'EUR', paid: 100.3, total: 150.3 }, { cur: 'JPY', paid: 1000, total: 1000 }, { cur: 'USD', paid: 10, total: 10 }], 'spent');
eq(tripSpan({ start_date: '2030-01-05', end_date: '2030-01-01', days: [] }), tripSpan({ start_date: '2030-01-05', end_date: '2030-01-05', days: [] }), 'reversed');
eq(tripStats([], '2030-01-01'), { trips: 0, countries: [], days: 0, daysPast: 0, next: null, current: null, spent: [] }, 'empty');
const t2 = tripStats(trips, '2030-04-01');
eq(t2.next.slug, 'later', 'a trip starting today is under way, not next');
eq(t2.current.slug, 'soon', 'current today');
eq(flag('FR'), '\\u{1F1EB}\\u{1F1F7}', 'flag');
print('ALL OK');
""" % JS)

    def test_sunrise_sunset_reference_values(self):
        """Against published almanac times (within 3 minutes): the June
        solstice in London, Tokyo and Reykjavik, the December solstice in
        Sydney, plus polar day and night at Tromsø. Times are checked in
        UTC and, through zoneFor + Intl, on the local clock."""
        self.check("""
import { sunTimes, zoneFor, clock, sunLabel, nauticalZone } from 'file://%s/sun.js';
const near = (date, hhmm, label) => {
  const [h, m] = hhmm.split(':').map(Number);
  const got = date.getUTCHours() * 60 + date.getUTCMinutes() + date.getUTCSeconds() / 60;
  let diff = Math.abs(got - (h * 60 + m)); diff = Math.min(diff, 1440 - diff);
  if (diff > 3) throw new Error(label + ': ' + date.toISOString() + ' vs ' + hhmm + ' UTC');
};
const cases = [
  // place, date, lat, lng, sunrise UTC, sunset UTC, sunset UTC date
  ['London', '2026-06-21', 51.5074, -0.1278, '03:43', '20:21', '2026-06-21'],
  ['Tokyo', '2026-06-21', 35.6762, 139.6503, '19:25', '10:00', '2026-06-21'],
  ['Reykjavik', '2026-06-21', 64.1466, -21.9426, '02:55', '00:03', '2026-06-22'],
  ['Sydney', '2026-12-21', -33.8688, 151.2093, '18:41', '09:05', '2026-12-21'],
];
for (const [n, d, la, ln, up, down, downDate] of cases) {
  const s = sunTimes(d, la, ln);
  near(s.sunrise, up, n + ' sunrise'); near(s.sunset, down, n + ' sunset');
  if (s.sunset.toISOString().slice(0, 10) !== downDate) throw new Error(n + ' sunset date ' + s.sunset.toISOString());
  if (!(s.sunrise < s.sunset)) throw new Error(n + ': sunrise after sunset');
}
// Tokyo's sunrise is on the previous UTC day but the same local day.
const tokyo = sunTimes('2026-06-21', 35.6762, 139.6503);
const local = clock(tokyo.sunrise, zoneFor('JP', 35.6762, 139.6503));
if (Math.abs((+local.time.slice(0, 2) * 60 + +local.time.slice(3)) - (4 * 60 + 25)) > 3) throw new Error('Tokyo local ' + local.time);
const london = clock(sunTimes('2026-06-21', 51.5074, -0.1278).sunset, zoneFor('GB', 51.5, -0.1));
if (london.time !== '21:21' && london.time !== '21:20' && london.time !== '21:22') throw new Error('London local ' + london.time);
const sydney = clock(sunTimes('2026-12-21', -33.8688, 151.2093).sunrise, zoneFor('AU', -33.8688, 151.2093));
if (!/^05:(3[89]|4[0-3])$/.test(sydney.time)) throw new Error('Sydney local ' + sydney.time);
const tromsoSummer = sunTimes('2026-06-21', 69.6492, 18.9553);
const tromsoWinter = sunTimes('2026-12-21', 69.6492, 18.9553);
if (tromsoSummer.polar !== 'day' || tromsoSummer.sunrise !== null) throw new Error('Tromso summer');
if (tromsoWinter.polar !== 'night' || tromsoWinter.sunset !== null) throw new Error('Tromso winter');
if (sunTimes('2026-02-30x', 0, 0) !== null || sunTimes('2026-06-21', 91, 0) !== null || sunTimes('2026-06-21', NaN, 0) !== null)
  throw new Error('bad input');
// zones: one-clock countries, split countries by longitude, unknown codes
const z = [['GB', 51.5, -0.1, 'Europe/London'], ['US', 40.7, -74, 'America/New_York'], ['US', 34, -118.2, 'America/Los_Angeles'],
  ['US', 21.3, -157.9, 'Pacific/Honolulu'], ['AU', -31.95, 115.86, 'Australia/Perth'], ['AU', -27.47, 153.03, 'Australia/Brisbane'],
  ['ES', 28.1, -15.4, 'Atlantic/Canary'], ['ES', 40.4, -3.7, 'Europe/Madrid'], ['jp', 35, 139, 'Asia/Tokyo'], ['QX', 0, 0, null], ['', 0, 0, null]];
for (const [cc, la, ln, want] of z) if (zoneFor(cc, la, ln) !== want) throw new Error(cc + ' -> ' + zoneFor(cc, la, ln));
const label = sunLabel('2026-06-21', { title: 'Tower', lat: 51.5074, lng: -0.1278, country_code: 'GB' });
if (!/^☀ 04:4[2-4] – 21:2[0-2]$/.test(label.text) || !label.title.includes('BST')) throw new Error(JSON.stringify(label));
if (sunLabel('2026-06-21', null) !== null || sunLabel('', { lat: 1, lng: 1 }) !== null) throw new Error('no label expected');
if (sunLabel('2026-06-21', { lat: 69.65, lng: 18.96, country_code: 'NO' }).text !== '☀ up all day') throw new Error('polar label');
// No country: the longitude's nautical zone, marked as an estimate (Sample-style open-ocean pin, 38° W -> UTC-3).
const sea = sunLabel('2026-06-21', { title: 'Buoy', lat: 14, lng: -38 });
const seaRise = sunTimes('2026-06-21', 14, -38).sunrise;
const want = new Date(seaRise.getTime() - 3 * 3600000).toISOString().slice(11, 16);
if (sea.text !== '☀ ' + want + ' – ' + clock(sunTimes('2026-06-21', 14, -38).sunset, 'Etc/GMT+3').time + ' ~UTC−3') throw new Error(JSON.stringify(sea));
if (!sea.title.includes('estimated from the longitude')) throw new Error(sea.title);
for (const [ln, z, l] of [[0, 'Etc/GMT', 'UTC'], [-38, 'Etc/GMT+3', 'UTC−3'], [139.7, 'Etc/GMT-9', 'UTC+9'], [179.9, 'Etc/GMT-12', 'UTC+12'], [-7, 'Etc/GMT', 'UTC']]) {
  const n = nauticalZone(ln); if (n.zone !== z || n.label !== l) throw new Error(ln + ' ' + JSON.stringify(n));
}
print('ALL OK');
""" % JS)

    def test_every_zone_is_known_to_intl(self):
        """A misspelt IANA name would make Intl throw at display time."""
        self.check("""
const src = new TextDecoder().decode(imports.gi.GLib.file_get_contents('%s/sun.js')[1]);
const names = new Set(src.match(/'[A-Z][A-Za-z_]+\\/[A-Za-z_\\/-]+'/g).map((s) => s.slice(1, -1)));
for (const m of src.matchAll(/[A-Z]{2}:([A-Za-z_-]+\\/[A-Za-z_\\/-]+)/g)) names.add(m[1]);
let bad = [];
for (const n of names) { try { new Intl.DateTimeFormat('en', { timeZone: n }); } catch (e) { bad.push(n); } }
if (names.size < 150) throw new Error('only ' + names.size + ' zones found');
if (bad.length) throw new Error('unknown zones: ' + bad.join(', '));
print('ALL OK');
""" % JS)


if __name__ == "__main__":
    unittest.main()
