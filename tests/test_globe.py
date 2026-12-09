"""The Home and Flights globes (MapLibre): the vendored bundle, the service
worker's carve-out (never precached), MapLibre loaded on demand only by the
two globe pages, the CSP they run under, the flight-log payload the Flights
globe draws from, the flat fallback, and the pure globe logic
(globelogic.js) under gjs. Fixtures use generic public airports and
fictional coordinates only."""

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest

from wanderlost import server

from tests.test_app import Base

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATIC = os.path.join(ROOT, "wanderlost", "static")
JS = os.path.join(STATIC, "js")
VENDOR = os.path.join(STATIC, "vendor", "maplibre")
GJS = shutil.which("gjs")
BUNDLE = ("maplibre-gl.mjs", "maplibre-gl-worker.mjs", "maplibre-gl.css", "maplibre-gl-shared.mjs", "LICENSE.txt")


def read(*parts):
    with open(os.path.join(STATIC, *parts), encoding="utf-8") as f:
        return f.read()


class VendoredMapLibreTests(unittest.TestCase):
    def test_bundle_present(self):
        for name in BUNDLE:
            self.assertTrue(os.path.isfile(os.path.join(VENDOR, name)), name)
        with open(os.path.join(VENDOR, "maplibre-gl.mjs"), encoding="utf-8") as f:
            head = f.read(400)
        self.assertIn("v6.21.0", head)                         # the version the prototype was approved on
        with open(os.path.join(VENDOR, "LICENSE.txt"), encoding="utf-8") as f:
            self.assertIn("BSD", f.read())
        # The worker is found next to the module (no blob: worker, no CDN).
        with open(os.path.join(VENDOR, "maplibre-gl.mjs"), encoding="utf-8") as f:
            self.assertIn("maplibre-gl-worker.mjs", f.read())

    def test_carve_out_rule(self):
        # The worker precaches the shell only (perf pass, Dec 4): never MapLibre.
        _, files = server.static_manifest()
        self.assertEqual([r for r in files if "maplibre" in r], [])
        self.assertIn("app.css", files)


class ServedTests(Base):
    def get(self, path):
        return self.req("GET", path, raw=True)

    def test_modules_served_as_javascript(self):
        for name in ("maplibre-gl.mjs", "maplibre-gl-worker.mjs"):
            s, body, r = self.get("/static/vendor/maplibre/" + name)
            self.assertEqual(s, 200, name)
            self.assertEqual(r.getheader("Content-Type"), "text/javascript; charset=utf-8", name)
        s, _, r = self.get("/static/vendor/maplibre/maplibre-gl.css")
        self.assertEqual((s, r.getheader("Content-Type")), (200, "text/css; charset=utf-8"))

    def test_worker_never_precaches_maplibre(self):
        s, body, _ = self.get("/sw.js")
        self.assertEqual(s, 200)
        pre = json.loads(re.search(r"const PRECACHE = (\[.*?\]);", body.decode()).group(1))
        self.assertEqual([p for p in pre if "maplibre" in p], [])
        # The globe modules load with their page, not with the shell (perf
        # pass, Dec 4): the worker keeps them on first use.
        self.assertEqual([p for p in pre if "globe" in p], [])

    def test_csp_unchanged_for_the_globe(self):
        """MapLibre runs under the existing policy: same-origin module and
        worker (script-src 'self'), tiles as images from the basemap hosts
        (img-src), no fetch() to them (connect-src stays 'self')."""
        s, _, r = self.get("/")
        csp = r.getheader("Content-Security-Policy")
        self.assertIn("script-src 'self';", csp)
        self.assertIn("connect-src 'self';", csp)
        self.assertNotIn("unsafe-eval", csp)
        self.assertNotIn("worker-src", csp)
        self.assertIn("https://server.arcgisonline.com", csp.split("img-src", 1)[1].split(";", 1)[0])
        self.assertIn("refreshExpiredTiles: false", read("js", "globe.js"))  # tiles load as <img>, under img-src

    def test_flightlog_airports_carry_coordinates(self):
        """The Flights globe draws from GET /api/flightlog alone: every coded
        airport of a visible flight comes with lat/lng; an unknown code is
        simply absent (the flight is listed but not drawn)."""
        slug = self.new_trip()["slug"]
        for f in ({"from_airport": "ORD", "depart": "2030-06-01T14:00", "to_airport": "LHR"},
                  {"from_airport": "LHR", "depart": "2020-06-09T10:00", "to_airport": "ZZZ"}):
            self.ok("POST", "/api/trips/%s/flights" % slug, f, 201)
        d = self.ok("GET", "/api/flightlog")
        self.assertEqual(sorted(d["airports"]), ["LHR", "ORD"])
        for code, row in d["airports"].items():
            self.assertIsInstance(row["lat"], float, code)
            self.assertIsInstance(row["lng"], float, code)
        for e in d["flights"]:
            for k in ("key", "date", "origin", "destination"):
                self.assertIn(k, e)
        self.assertRegex(d["today"], r"^\d{4}-\d{2}-\d{2}$")


class LazyLoadTests(unittest.TestCase):
    """MapLibre (~1.7 MB) loads only when a globe is drawn: the shell and
    every statically imported module carry none of it."""

    def test_shell_does_not_load_maplibre(self):
        html = read("index.html")
        self.assertNotIn("maplibre", html)
        self.assertNotIn("globe", html)

    def test_only_dynamic_imports(self):
        static_import = re.compile(r"^\s*import\b[^;(]*?from\s+['\"]([^'\"]+)['\"]", re.M)
        for name in sorted(os.listdir(JS)):
            src = read("js", name)
            for target in static_import.findall(src):
                if name != "globe.js":
                    self.assertNotIn("globe", target, name)
                self.assertNotIn("maplibre", target, name)
        globe = read("js", "globe.js")
        self.assertIn("import(assetUrl('vendor/maplibre/maplibre-gl.mjs'))", globe)  # its fingerprinted URL
        for name in ("home.js", "flightsclaude.js"):
            self.assertIn("import('./globe.js')", read("js", name), name)
        # Nothing else asks for the bundle.
        for name in sorted(os.listdir(JS)):
            if name != "globe.js":
                self.assertNotIn("maplibre-gl.mjs", read("js", name), name)

    def test_css_loaded_with_the_library(self):
        globe = read("js", "globe.js")
        self.assertIn("assetUrl('vendor/maplibre/maplibre-gl.css')", globe)
        self.assertNotIn("maplibre", read("app.css").split("/* The globes (globe.js")[0])


class GlobePageTests(unittest.TestCase):
    """The wiring of both pages around the globe."""

    @classmethod
    def setUpClass(cls):
        cls.home = read("js", "home.js")
        cls.flights = read("js", "flightsclaude.js")
        cls.globe = read("js", "globe.js")
        cls.css = read("app.css")

    def test_webgl_check_and_fallback(self):
        self.assertIn("getContext('webgl2')", self.globe)
        self.assertIn("if (!webglAvailable()) throw", self.globe)
        # Home falls back to the flat Leaflet map, one world wide.
        flat = self.home[self.home.index("function flatFace("):]
        flat = flat[:flat.index("\n}\n")]
        self.assertIn("worldCopyJump: false", flat)
        self.assertIn("maxBounds: [[-90, -180], [90, 180]]", flat)
        self.assertIn("noWrap: true", flat)
        self.assertNotIn("worldCopyJump: true", self.home)
        self.assertIn("done(flatFace(node, trips))", self.home)

    def test_home_globe(self):
        face = self.home[self.home.index("function globeFace("):]
        face = face[:face.index("\n}\n")]
        self.assertIn("G.logic.pinFeatures(trips, tripColor)", face)      # coloured by trip
        self.assertIn("'circle-color': ['get', 'color']", face)
        self.assertIn("id: 'home-pins-halo'", face)
        self.assertIn("setDOMContent(pinPopup(", face)                    # the same popup, built with el()
        self.assertIn("G.logic.HOME_VIEW", self.home)                     # Atlantic unless on a trip
        self.assertIn("spin: !focus", self.home)                          # on a trip: still, facing it
        self.assertIn("mode: 'home'", self.home)

    def test_opening_frame_wiring(self):
        # Home: the desktop fill rule; Flights: zoom as before, centre beside the list panel.
        self.assertIn("mode: 'home', spin: !focus, fillDesktop: true,", self.home)
        self.assertIn("padding: () => (isPhone() ? null : tilePadding(node)),", self.flights)
        self.assertNotIn("fillDesktop", self.flights)
        self.assertIn("? openZoom(node.clientWidth, node.clientHeight, opts.view.zoom, opts.view.center[1], pad)", self.globe)
        self.assertIn(": fitZoom(node.clientWidth, node.clientHeight, opts.view.zoom, opts.view.center[1]),", self.globe)
        self.assertIn("if (pad) map.jumpTo({ center: opts.view.center, padding: pad });", self.globe)

    def test_spin_rules(self):
        self.assertIn("for (const ev of ['mousedown', 'touchstart', 'wheel', 'dragstart']) map.on(ev, stopSpin);", self.globe)
        self.assertIn("prefers-reduced-motion: reduce", self.globe)
        self.assertIn("mode: 'flights'", self.flights)

    def test_projection_toggle(self):
        self.assertIn("map.setProjection({ type: projection })", self.globe)
        self.assertIn("'aria-pressed': 'true'", self.globe)

    def test_flights_globe(self):
        self.assertIn("G.logic.routeFeatures(sets[st.which], ap, st.which, st.key)", self.flights)
        self.assertIn("G.logic.airportFeatures(sets[st.which], ap)", self.flights)
        self.assertIn("map.on('click', 'flight-routes-hit'", self.flights)
        self.assertIn("map.on('click', 'flight-airports'", self.flights)
        self.assertIn("BASE + '/flight/' + encodeURIComponent(e.key)", self.flights)   # Details still opens the page
        self.assertIn("history.replaceState(null, '', w === 'past' ? BASE + '/past' : BASE)", self.flights)
        # A load or globe still in flight when the user leaves draws nothing.
        teardown = self.flights[self.flights.index("export function teardownFlightsClaude()"):]
        teardown = teardown[:teardown.index("\n}\n")]
        self.assertIn("listSeq++", teardown)
        self.assertIn("globe.remove()", teardown)
        self.assertIn("if (seq !== listSeq) return; // the user has moved on", self.flights)
        self.assertIn("if (seq !== listSeq) { g.remove(); return; }", self.flights)

    def test_flights_tiles_use_the_home_column(self):
        self.assertIn("import { tile } from './home.js';", self.flights)
        self.assertIn("el('div', { class: 'home-tiles' },", self.flights)
        for t in ("'cf-flights'", "'cf-totals'", "'cf-years'", "'cf-planes'", "'cf-dests'"):
            self.assertIn("tile(" + t, self.flights)
        self.assertIn("app.className = 'home-page';", self.flights)

    def test_text_only_through_the_dom(self):
        for name, src in (("globe.js", self.globe), ("home.js", self.home), ("flightsclaude.js", self.flights)):
            self.assertNotIn("setHTML(", src, name)
            self.assertNotIn("innerHTML", src, name)

    def test_maplibre_box_fills_the_page(self):
        # maplibre-gl.css (loaded later) sets .maplibregl-map { position: relative }.
        self.assertIn(".home-map.maplibregl-map { position: absolute; inset: 0;", self.css)
        last = self.css[self.css.rindex("@media (max-width: 600px) {"):]
        self.assertIn(".home .maplibregl-ctrl-group:has(> .maplibregl-ctrl-zoom-in) { display: none; }", last)


@unittest.skipUnless(GJS, "gjs (a JavaScript runtime) is not installed")
class GlobeLogicTests(unittest.TestCase):
    def run_logic(self, body):
        src = "import * as G from 'file://%s/globelogic.js';\n%s" % (JS, body)
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "check.js")
            with open(path, "w", encoding="utf-8") as f:
                f.write(src)
            r = subprocess.run([GJS, "-m", path], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout.strip())

    def test_style_from_the_registry(self):
        out = self.run_logic("""
const esri = { name: 'satellite', url: 'https://tiles.example/rest/{z}/{y}/{x}', attribution: 'A', max_native_zoom: 18 };
const sub = { name: 'x', url: 'https://{s}.tiles.example/{z}/{x}/{y}.png', attribution: 'B' };
const st = G.rasterStyle(esri, 'globe');
print(JSON.stringify({ esri: G.rasterSource(esri), sub: G.rasterSource(sub).tiles, proj: st.projection,
  flat: G.rasterStyle(esri, 'mercator').projection, layers: st.layers, sky: !!st.sky['atmosphere-blend'] }));
""")
        self.assertEqual(out["esri"], {"type": "raster", "tiles": ["https://tiles.example/rest/{z}/{y}/{x}"], "tileSize": 256,
                                       "maxzoom": 18, "attribution": "A"})
        self.assertEqual(out["sub"], ["https://a.tiles.example/{z}/{x}/{y}.png", "https://b.tiles.example/{z}/{x}/{y}.png",
                                      "https://c.tiles.example/{z}/{x}/{y}.png"])
        self.assertEqual(out["proj"], {"type": "globe"})
        self.assertEqual(out["flat"], {"type": "mercator"})
        self.assertEqual(out["layers"], [{"id": "base", "type": "raster", "source": "base"}])
        self.assertTrue(out["sky"])

    def test_great_circle(self):
        out = self.run_logic("""
const a = [-87.9, 41.97], b = [-0.45, 51.47];
const line = G.greatCircle(a, b);
// Across the antimeridian: one unbroken line (no 360-degree jump).
const pac = G.greatCircle([-150, 20], [150, 25]);
let jump = 0;
for (let i = 1; i < pac.length; i++) jump = Math.max(jump, Math.abs(pac[i][0] - pac[i - 1][0]));
print(JSON.stringify({ n: line.length, first: line[0], last: line[line.length - 1], jump,
  mid: G.midpoint([170, 0], [-170, 0]), same: G.greatCircle(a, a).length, angle: G.angleDeg([0, 0], [90, 0]) }));
""")
        self.assertEqual(out["n"], 91)                                 # 90 steps, as the prototype
        self.assertAlmostEqual(out["first"][0], -87.9, places=6)
        self.assertAlmostEqual(out["last"][1], 51.47, places=6)
        self.assertLess(out["jump"], 5)
        self.assertAlmostEqual(abs(out["mid"][0]), 180, places=6)
        self.assertAlmostEqual(out["mid"][1], 0, places=6)
        self.assertEqual(out["same"], 2)
        self.assertAlmostEqual(out["angle"], 90, places=6)

    def test_views(self):
        out = self.run_logic("""
const near = [[10, 40], [12, 42], [11, 45]];
const wide = [[-100, 40], [120, 35]];
const dateline = [[179, -17], [-179, -16]];
print(JSON.stringify({ home: G.HOME_VIEW, near: G.tripFocus(near), wide: G.tripFocus(wide), none: G.tripFocus([]),
  dl: G.tripFocus(dateline), c: G.centroid([[0, 10], [0, -10]]),
  fit: [G.fitZoom(1146, 816, 1.7, 32), G.fitZoom(390, 690, 1.7, 32), G.fitZoom(390, 690, 1.9, 60), G.fitZoom(0, 0, 1.7)] }));
""")
        self.assertEqual(out["home"], {"center": [-28, 32], "zoom": 1.7})
        self.assertIsNotNone(out["near"]["bounds"])
        self.assertAlmostEqual(out["near"]["bounds"][0][0], 10, places=6)   # [[w, s], [e, n]]
        self.assertAlmostEqual(out["near"]["bounds"][0][1], 40, places=6)
        self.assertAlmostEqual(out["near"]["bounds"][1][0], 12, places=6)
        self.assertAlmostEqual(out["near"]["bounds"][1][1], 45, places=6)
        self.assertIsNone(out["wide"]["bounds"])                      # spread over a hemisphere: no framing
        self.assertIsNone(out["none"])
        w, e = out["dl"]["bounds"][0][0], out["dl"]["bounds"][1][0]
        self.assertLess(e - w, 5)                                      # framed tightly across the antimeridian
        self.assertAlmostEqual(out["c"][1], 0, places=6)
        desk, phone, north, blank = out["fit"]
        self.assertEqual(desk, 1.7)                                    # the brief's zoom on a desktop
        self.assertLess(phone, 1.7)                                    # a phone sees the whole globe
        self.assertLess(north, phone)                                  # the globe grows away from the equator
        self.assertEqual(blank, 1.7)

    def test_desktop_opening_zoom(self):
        """Home on a desktop opens tighter (owner, Dec 9); phones are unchanged."""
        out = self.run_logic("""
const sizes = [[390, 690], [430, 900], [844, 390], [900, 700], [1920, 1000], [2560, 1360], [3840, 2100], [1280, 720]];
print(JSON.stringify({
  narrow: sizes.slice(0, 4).map(([w, h]) => [G.openZoom(w, h, 1.7, 32), G.fitZoom(w, h, 1.7, 32)]),
  desk: sizes.slice(4).map(([w, h]) => G.openZoom(w, h, 1.7, 32)),
  padded: G.openZoom(1920, 1000, 1.7, 32, { left: 750, right: 60, top: 30, bottom: 30 }),
  tiny: G.openZoom(1920, 300, 1.7, 32, { left: 1800 }),
  min: G.DESKTOP_MIN_WIDTH,
}));
""")
        for opened, phone in out["narrow"]:
            self.assertEqual(opened, phone)                            # 900px and under: exactly as before
        self.assertEqual(out["min"], 901)
        hd, qhd, uhd, small = out["desk"]
        self.assertGreater(hd, 2.2)                                    # noticeably tighter than 1.7
        self.assertGreater(qhd, hd)                                    # and grows with the screen
        self.assertGreater(uhd, qhd)
        self.assertGreater(small, 1.7)
        self.assertLess(out["padded"], hd)                             # a panel leaves less to fill
        self.assertGreaterEqual(out["tiny"], 0)                        # never further out than fitZoom

    def test_pins(self):
        out = self.run_logic("""
const trips = [
  { days: [ { entries: [ { lat: 14.1, lng: -38.2 }, { title: 'no coords' } ] } ] },
  { days: [ { entries: [] }, { entries: [ { lat: 14.3, lng: -37.9 } ] } ] },
];
const { data, refs } = G.pinFeatures(trips, (i) => ['#111111', '#222222'][i]);
print(JSON.stringify({ n: data.features.length, props: data.features.map((f) => f.properties),
  coords: data.features.map((f) => f.geometry.coordinates), refs }));
""")
        self.assertEqual(out["n"], 2)
        self.assertEqual(out["props"], [{"id": 0, "color": "#111111"}, {"id": 1, "color": "#222222"}])
        self.assertEqual(out["coords"], [[-38.2, 14.1], [-37.9, 14.3]])       # GeoJSON order
        self.assertEqual(out["refs"], [{"ti": 0, "di": 0, "ei": 0}, {"ti": 1, "di": 1, "ei": 0}])

    def test_routes_and_airports(self):
        out = self.run_logic("""
const ap = { ORD: { lat: 41.97, lng: -87.9 }, LHR: { lat: 51.47, lng: -0.45 }, CDG: { lat: 49.0, lng: 2.55 } };
const set = [ { key: 'a', origin: 'ORD', destination: 'LHR' }, { key: 'b', origin: 'LHR', destination: 'CDG' },
              { key: 'c', origin: 'LHR', destination: 'ZZZ' } ];
const up = G.routeFeatures(set, ap, 'upcoming', 'b');
const past = G.routeFeatures(set, ap, 'past', null);
print(JSON.stringify({
  up: up.features.map((f) => f.properties), past: past.features.map((f) => f.properties.color),
  n: up.features[0].geometry.coordinates.length,
  airports: G.airportFeatures(set, ap).features.map((f) => f.properties.code),
  view: G.routeView(set[0], ap), noView: G.routeView(set[2], ap),
  setView: G.setView(set, ap), empty: G.setView([], ap), mappable: set.map((f) => G.mappable(f, ap)),
  colors: G.ROUTE_COLORS }));
""")
        c = out["colors"]
        self.assertEqual(out["up"], [{"key": "a", "color": c["upcoming"], "selected": False},
                                     {"key": "b", "color": c["upcoming"], "selected": True}])
        self.assertEqual(out["past"], [c["past"], c["past"]])         # previous flights: their own colour
        self.assertNotEqual(c["upcoming"], c["past"])
        self.assertEqual(out["n"], 91)
        self.assertEqual(out["airports"], ["ORD", "LHR", "CDG"])       # each once; unknown codes left out
        self.assertEqual(out["view"]["zoom"], 2.6)
        self.assertIsNone(out["noView"])
        self.assertEqual(out["setView"]["zoom"], 1.9)
        self.assertEqual(out["empty"]["center"], [-28, 32])
        self.assertEqual(out["mappable"], [True, True, False])
        # The palette the rest of the app uses (util.js PALETTE).
        util = read("js", "util.js")
        for v in c.values():
            self.assertIn("'%s'" % v, util)

    def test_spin_rules(self):
        out = self.run_logic("""
const base = { mode: 'home', projection: 'globe', desktop: true, reducedMotion: false, stopped: false };
const v = (o) => G.shouldSpin(Object.assign({}, base, o));
print(JSON.stringify([v({}), v({ mode: 'flights' }), v({ projection: 'mercator' }), v({ desktop: false }),
  v({ reducedMotion: true }), v({ stopped: true }), G.SPIN_DEG_PER_FRAME]));
""")
        self.assertEqual(out, [True, False, False, False, False, False, 0.025])

    def test_accuracy_ring(self):
        out = self.run_logic("""
const r = G.circleRing({ lat: 14, lng: -38 }, 1000, 16);
print(JSON.stringify({ n: r.length, closed: r[0][0] === r[16][0] && r[0][1] === r[16][1],
  north: r[0][1] - 14, zero: G.circleRing({ lat: 14, lng: -38 }, 0, 4)[2] }));
""")
        self.assertEqual(out["n"], 17)
        self.assertTrue(out["closed"])
        self.assertAlmostEqual(out["north"], 1000 / 111195, places=4)  # 1 km north is about 0.009 degrees
        self.assertAlmostEqual(out["zero"][0], -38, places=9)


if __name__ == "__main__":
    unittest.main()
