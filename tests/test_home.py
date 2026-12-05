"""The app tabs and the Home screen: the tab bar in the shell, the routes
in main.js, and the pure Home logic (homelogic.js) under gjs — ranges,
the current trip, the next stop, and the you-are-here geometry."""
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATIC = os.path.join(ROOT, "wanderlost", "static")
JS = os.path.join(STATIC, "js")
GJS = shutil.which("gjs")


def read(*parts):
    with open(os.path.join(STATIC, *parts), encoding="utf-8") as f:
        return f.read()


def run_js(source):
    fd, path = tempfile.mkstemp(suffix=".js")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(source)
        return subprocess.run([GJS, "-m", path], capture_output=True, text=True, timeout=30)
    finally:
        os.unlink(path)


class TabShellTests(unittest.TestCase):
    def test_tab_bar_in_the_shell(self):
        html = read("index.html")
        self.assertIn('<nav class="app-tabs"', html)
        for mode, href in (("home", "#/"), ("trips", "#/trips"), ("flights", "#/flights")):
            self.assertIn('href="%s" data-mode="%s"' % (href, mode), html)

    def test_routes(self):
        main = read("js", "main.js")
        self.assertIn("showHome", main)
        self.assertIn("showFlights", main)
        self.assertIn("location.hash.startsWith('#/trips')", main)
        self.assertIn("location.hash.startsWith('#/flights')", main)
        self.assertIn("teardownHome()", main)          # leaving Home stops its map + geo watch
        self.assertIn("localStorage.setItem('wl-mode', mode)", main)

    def test_home_view_uses_the_logic_and_teardown(self):
        home = read("js", "home.js")
        self.assertIn("from './homelogic.js'", home)
        self.assertIn("watchPosition", home)
        self.assertIn("clearWatch", home)
        self.assertIn("export function teardownHome()", home)
        self.assertIn("export async function showHome()", home)


@unittest.skipUnless(GJS, "gjs (a JavaScript runtime) is not installed")
class HomeLogicTests(unittest.TestCase):
    def run_logic(self, body):
        src = ("import { tripRange, currentTrip, upcomingTrips, nextStop, distanceKm, bearingDeg, compass } "
               "from 'file://%s/homelogic.js';\n" % JS) + body
        r = run_js(src)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout.strip())

    def test_ranges_and_current_and_upcoming(self):
        out = self.run_logic("""
const a = { name: 'A', days: [ { date: '2030-06-03' }, { date: '2030-06-01' } ] };
const b = { name: 'B', start_date: '2030-07-10', end_date: '2030-07-12', days: [] };
const c = { name: 'C', days: [] };
print(JSON.stringify({
  ra: tripRange(a), rb: tripRange(b), rc: tripRange(c),
  cur: (currentTrip([a, b], '2030-06-02') || {}).name || null,
  curNone: currentTrip([a, b], '2030-06-20'),
  up: upcomingTrips([b, a, c], '2030-06-02').map((x) => x.trip.name),
}));""")
        self.assertEqual(out["ra"], {"start": "2030-06-01", "end": "2030-06-03"})
        self.assertEqual(out["rb"], {"start": "2030-07-10", "end": "2030-07-12"})
        self.assertIsNone(out["rc"])
        self.assertEqual(out["cur"], "A")
        self.assertIsNone(out["curNone"])
        self.assertEqual(out["up"], ["A", "B"])

    def test_next_stop_rules(self):
        out = self.run_logic("""
const trip = { days: [
  { date: '2030-06-01', entries: [ { title: 'Early', time: '09:00' }, { title: 'Late', time: '18:00' } ] },
  { date: '2030-06-02', entries: [ { title: 'Next day first', time: '08:00' } ] },
] };
const untimed = { days: [ { date: '2030-06-01', entries: [ { title: 'Timed', time: '09:00' }, { title: 'Whenever' } ] } ] };
const pick = (s) => s ? { title: s.entry.title, later: s.laterDay } : null;
print(JSON.stringify({
  morning: pick(nextStop(trip, '2030-06-01', '08:00')),
  midday: pick(nextStop(trip, '2030-06-01', '12:00')),
  evening: pick(nextStop(trip, '2030-06-01', '19:00')),
  lastDay: pick(nextStop(trip, '2030-06-02', '23:00')),
  notADay: nextStop(trip, '2030-06-05', '10:00'),
  untimed: pick(nextStop(untimed, '2030-06-01', '12:00')),
}));""")
        self.assertEqual(out["morning"], {"title": "Early", "later": False})
        self.assertEqual(out["midday"], {"title": "Late", "later": False})
        self.assertEqual(out["evening"], {"title": "Next day first", "later": True})
        self.assertIsNone(out["lastDay"])
        self.assertIsNone(out["notADay"])
        self.assertEqual(out["untimed"], {"title": "Whenever", "later": False})

    def test_geometry(self):
        out = self.run_logic("""
const rome = { lat: 41.9028, lng: 12.4964 }, florence = { lat: 43.7696, lng: 11.2558 };
print(JSON.stringify({
  km: Math.round(distanceKm(rome, florence)),
  brg: Math.round(bearingDeg(rome, florence)),
  dir: compass(bearingDeg(rome, florence)),
  same: distanceKm(rome, rome),
}));""")
        self.assertTrue(225 <= out["km"] <= 240, out)      # Rome–Florence ≈ 231 km straight-line
        self.assertTrue(325 <= out["brg"] <= 345, out)     # north-west
        self.assertEqual(out["dir"], "NW")
        self.assertEqual(out["same"], 0)


    def test_next_stop_passes_over_an_empty_day(self):
        out = self.run_logic("""
const trip = { days: [
  { date: '2030-06-01', entries: [ { title: 'Dinner', time: '19:00' } ] },
  { date: '2030-06-02', entries: [] },
  { date: '2030-06-03', entries: [ { title: 'Museum', time: '10:00' } ] },
] };
const s = nextStop(trip, '2030-06-01', '22:00');
print(JSON.stringify({ title: s && s.entry.title, later: s && s.laterDay, date: s && s.day.date }));""")
        self.assertEqual(out, {"title": "Museum", "later": True, "date": "2030-06-03"})

    def test_later_day_wording(self):
        r = run_js(("import { laterDayWhen } from 'file://%s/homelogic.js';\n" % JS) + """
print(JSON.stringify({
  tomorrow: laterDayWhen({ date: '2030-07-01' }, '2030-06-30'),
  later: laterDayWhen({ date: '2030-07-03' }, '2030-06-30', (d) => 'D:' + d),
  undated: laterDayWhen({ date: '' }, '2030-06-30', null, 4),
}));""")
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout.strip())
        self.assertEqual(out, {"tomorrow": "tomorrow", "later": "on D:2030-07-03", "undated": "on day 4"})


class HomeRobustnessTests(unittest.TestCase):
    """home.js: one unreadable trip does not blank Home, and a load still in
    flight when the user leaves draws nothing (no map, no geolocation)."""

    def test_unreadable_trips_are_skipped_not_fatal(self):
        home = read("js", "home.js")
        self.assertIn(".filter((t) => !t.error)", home)
        self.assertIn("Promise.allSettled(", home)
        self.assertNotIn("Promise.all(", home)

    def test_stale_load_draws_nothing(self):
        home = read("js", "home.js")
        teardown = home[home.index("export function teardownHome()"):]
        self.assertIn("homeSeq++", teardown[:teardown.index("\n}\n")])
        show = home[home.index("export async function showHome()"):]
        self.assertIn("const seq = homeSeq;", show)
        # The guard sits after the last await and before anything is drawn.
        guard = show.index("if (seq !== homeSeq) return;")
        self.assertLess(show.rindex("await Promise.allSettled", 0, guard), guard)
        self.assertNotIn("await ", show[guard:])
        self.assertLess(guard, show.index("drawHomeMap(trips)"))
        self.assertLess(guard, show.index("nowTile("))
        # A position or permission answer arriving after the user left is dropped too.
        start = home[home.index("function startGeo("):]
        self.assertIn("const seq = homeSeq;", start[:start.index("\n}\n")])
        self.assertEqual(start[:start.index("\n}\n")].count("if (seq !== homeSeq) return;"), 2)

    def test_later_day_label_comes_from_the_logic(self):
        self.assertIn("laterDayWhen(", read("js", "home.js"))
        self.assertNotIn("' — tomorrow'", read("js", "home.js"))

    def test_flights_feed_is_optional(self):
        home = read("js", "home.js")
        self.assertIn("api('GET', '/flightlog')", home)
        self.assertIn("if (list.status === 'rejected') throw list.reason;", home)   # trips are required
        self.assertIn("Flights could not be loaded.", home)                      # flights are not


class HomeLayoutTests(unittest.TestCase):
    """The map is the screen; the information is tiles over it."""

    @classmethod
    def setUpClass(cls):
        cls.home = read("js", "home.js")
        cls.css = read("app.css")

    def test_map_fills_the_view_with_tiles_over_it(self):
        self.assertIn("app.className = 'home-page';", self.home)
        # The map, then the tiles in the phone sheet (sheet.js) and its tile bar.
        self.assertIn("const page = el('div', { class: 'home' }, el('div', { id: 'home-map', class: 'home-map' }));", self.home)
        self.assertIn("content: [tiles], bar: tabs.bar,", self.home)
        self.assertIn("page.append(sheet.node, tabs.bar);", self.home)
        self.assertIn("body:has(> #app.home-page) { display: flex; flex-direction: column;", self.css)
        self.assertIn("#app.home-page { flex: 1 1 auto; min-height: 0; }", self.css)
        self.assertIn(".home-map { position: absolute; inset: 0; z-index: 0; }", self.css)
        # The tile box lets the map take every touch it does not cover itself.
        tiles = self.css[self.css.index(".home-tiles {"):]
        self.assertIn("pointer-events: none", tiles[:tiles.index("}")])
        tile = self.css[self.css.index(".home-tile {"):]
        self.assertIn("pointer-events: auto", tile[:tile.index("}")])

    def test_every_tile_present(self):
        for fn in ("nowTile(cur, today)", "tripsTile(trips, today)", "flightsTile(flights, today)", "legendTile(trips)"):
            self.assertIn(fn, self.home)
        self.assertIn("cur ? nowTile(cur, today) : null", self.home)   # no trip today: no on-trip tile
        self.assertIn("'#/flights/flight/' + encodeURIComponent(r.key)", self.home)
        self.assertIn("'#/trip/' + encodeURIComponent(r.slug)", self.home)

    def test_tiles_use_the_theme_variables(self):
        block = self.css[self.css.index("/* Home (home.js)"):self.css.index(".home-you-dot {")]
        self.assertEqual(re.findall(r"#[0-9a-fA-F]{3,8}\b(?![\w-])", block.replace("#app", "")), [])
        for var in ("var(--surface)", "var(--border)", "var(--radius-l)", "var(--shadow-2)", "var(--text)", "var(--accent)"):
            self.assertIn(var, block)

    def test_phones_get_a_bottom_sheet(self):
        """Phones: the tiles live in a bottom sheet over the map (owner
        direction, Dec 4, after Flighty; supersedes the scrolling column)."""
        block = self.css[self.css.rindex("@media (max-width: 600px) {"):]
        block = block[:block.index("\n}\n")]
        sheet = block[block.index(".wl-sheet {"):]
        sheet = sheet[:sheet.index("}")]
        for rule in ("position: absolute", "left: 0; right: 0; bottom: 0", "border-radius: 18px 18px 0 0",
                     "touch-action: none", "background: var(--surface)"):
            self.assertIn(rule, sheet)
        # A translucent backdrop-filter on the moving sheet left a strip of the
        # globe above it unpainted (Chromium, Dec 4 check); the sheet is solid.
        self.assertNotIn("backdrop-filter", sheet)
        self.assertNotIn("will-change", sheet)
        # Collapsed, only the current tile shows; the content scrolls only fully open.
        self.assertIn(".wl-sheet.is-peek .home-tile:not(.is-current) { display: none; }", block)
        self.assertIn('.wl-sheet[data-rest="full"]:not(.is-dragging) .wl-sheet-scroll { overflow-y: auto;', block)
        self.assertIn(".wl-sheet-scroll { display: block; position: relative;", block)   # offsetTop is measured in it
        self.assertIn("overflow: hidden;", block[block.index(".wl-sheet-scroll {"):])
        # The tiles inside are a plain column; the selection bar sits under the sheet.
        self.assertIn(".wl-sheet .home-tiles { position: static;", block)
        self.assertIn(".wl-sheet-bar { display: flex; position: absolute;", block)
        self.assertIn('.wl-sheet-tab[aria-pressed="true"]', block)
        # The map's bottom controls ride above the sheet.
        self.assertIn("bottom: min(var(--wl-sheet-visible, 0px), 50%);", block)
        # Not the first 600px block: tests elsewhere read that one.
        self.assertLess(self.css.index("@media (max-width: 600px) {"), self.css.rindex("@media (max-width: 600px) {"))

    def test_wide_screens_keep_the_column(self):
        """Off phones the sheet's boxes vanish (display: contents), so the
        tiles stand in the left column exactly as before."""
        first_media = self.css.index("@media")
        rule = ".wl-sheet, .wl-sheet-scroll { display: contents; }"
        self.assertIn(rule, self.css)
        self.assertIn(".wl-sheet-grip, .wl-sheet-bar, .wl-sheet-only { display: none; }", self.css)
        at = self.css.index(rule)
        # Top level (not inside any @media block).
        self.assertEqual(self.css[:at].count("{") - self.css[:at].count("}"), 0)
        self.assertIn(".home-tiles { position: absolute; z-index: 500; top: 14px; left: 14px; bottom: 14px; width: min(340px, calc(100% - 110px));",
                      self.css)
        self.assertGreater(first_media, 0)

    def test_no_other_phone_width_block_restyles_the_tiles(self):
        """A large phone (about 440px wide) also matches the 900px blocks:
        only the last 600px block may touch the Home tiles."""
        last = self.css.rindex("@media (max-width: 600px) {")
        for m in re.finditer(r"@media \(max-width: (\d+)px\) \{", self.css):
            if m.start() == last:
                continue
            block = self.css[m.start():]
            block = block[:block.index("\n}\n")]
            self.assertNotIn(".home", block, m.group(0))

    def test_controls_sit_clear_of_the_tiles(self):
        self.assertIn("zoomControl: false", self.home)
        self.assertIn("L.control.zoom({ position: 'bottomright' })", self.home)
        self.assertIn("L.control.layers(named, null, { position: 'bottomright' })", self.home)
        self.assertIn("options: { position: 'bottomright' }", self.home)   # the locate button

    def test_tiles_fold(self):
        self.assertIn("'aria-expanded'", self.home)
        self.assertIn(".home-tile.folded .home-tile-body { display: none; }", self.css)


class HomeLocationTests(unittest.TestCase):
    """Location is asked for only on a tap, shared by the tile and the map's
    button, said once when refused or missing, and stopped on leaving."""

    @classmethod
    def setUpClass(cls):
        cls.home = read("js", "home.js")

    def body(self, sig):
        s = self.home[self.home.index(sig):]
        return s[:s.index("\n}\n")]

    def test_one_watch_started_only_by_startgeo(self):
        self.assertEqual(self.home.count("watchPosition("), 1)
        self.assertIn("watchPosition(", self.body("function startGeo("))
        self.assertNotIn("getCurrentPosition", self.home)
        # A second request reuses the watch rather than asking again.
        self.assertIn("if (geo.watch != null) { if (geo.here) focusHere(); return; }", self.body("function startGeo("))

    def test_asked_only_on_a_tap(self):
        self.assertEqual(self.home.count("startGeo('fit')"), 1)       # the tile's button
        self.assertIn("now.locBtn.addEventListener('click', () => startGeo('fit'));", self.home)
        # The map's locate button: one per renderer (the flat fallback's
        # Leaflet control, the globe's control), and offered only with the API.
        self.assertEqual(self.home.count("startGeo('center')"), 2)
        self.assertIn("L.DomEvent.on(a, 'click', (ev) => { L.DomEvent.preventDefault(ev); startGeo('center'); });", self.home)
        self.assertIn("locate: geoApi() ? () => startGeo('center') : null,", self.home)
        # The only start on load is where the browser already says "granted" (no prompt can show).
        show = self.body("export async function showHome()")
        self.assertEqual(show.count("startGeo("), 1)
        self.assertIn("if (p.state === 'granted') startGeo(null);", show)

    def test_refused_and_missing_are_said_once(self):
        start = self.body("function startGeo(")
        self.assertIn("if (err && err.code === 1) { stopWatch(); setGeo('denied'); }", start)
        self.assertIn("if (!geoApi()) { setGeo('unavailable'); return; }", start)
        self.assertIn("window.isSecureContext !== false", self.home)
        update = self.body("function updateNow()")
        self.assertIn("now.line.textContent = locationLine(geo.status, geo.here, target);", update)
        # After a refusal there is no button to tap (no repeated prompts).
        self.assertIn("now.locBtn.hidden = !(geo.status === 'idle' || geo.status === 'unavailable') || !geoApi();", update)

    def test_leaving_home_stops_the_watch(self):
        teardown = self.body("export function teardownHome()")
        self.assertIn("stopWatch();", teardown)
        self.assertIn("clearInterval(tick)", teardown)
        self.assertIn("homeMap.remove()", teardown)
        self.assertIn("navigator.geolocation.clearWatch(geo.watch)", self.body("function stopWatch()"))

    def test_directions_follow_the_stop_and_the_position(self):
        update = self.body("function updateNow()")
        self.assertIn("directionsFrom(now.stop.entry, geo.status === 'on' ? geo.here : null)", update)
        self.assertIn("now.dirLink.hidden = true", update)   # neither coordinates nor an address
        self.assertIn("rel: 'noopener noreferrer'", self.home)


class BasemapRegistryStaticTests(unittest.TestCase):
    """One registry: the trip map and Home both build their switchers from
    basemaps.js; no map module keeps its own list of sources or labels."""

    def test_both_maps_use_the_registry(self):
        for name in ("map.js", "home.js"):
            src = read("js", name)
            self.assertIn("from './basemaps.js'", src, name)
            self.assertIn("basemapList(state.config)", src, name)
            self.assertNotIn("BASEMAP_LABELS = ", src, name)
            self.assertNotIn("tile.openstreetmap.org", src, name)

    def test_home_choice_persists_in_this_browser(self):
        home = read("js", "home.js")
        self.assertIn("const CHOICE_KEY = 'wl-home-basemap';", home)
        self.assertIn("saveChoice(localStorage, CHOICE_KEY, name)", home)
        self.assertIn("pickBasemap(state.config, readChoice(localStorage, CHOICE_KEY), isDark())", home)


@unittest.skipUnless(GJS, "gjs (a JavaScript runtime) is not installed")
class BasemapRegistryTests(unittest.TestCase):
    def run_reg(self, body):
        r = run_js(("import { BASEMAP_ORDER, BASEMAP_LABELS, basemapSources, basemapList, pickBasemap, readChoice, saveChoice } "
                    "from 'file://%s/basemaps.js';\n" % JS) + body)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout.strip())

    def test_order_labels_and_unknown_sources(self):
        out = self.run_reg("""
const src = (n) => ({ url: 'https://' + n + '.example.test/{z}/{x}/{y}.png', attribution: n, max_native_zoom: 18 });
const config = { basemaps: { dark: src('d'), extra: src('x'), streets: src('s'), light: src('l'), satellite: src('a'), topo: src('t') } };
print(JSON.stringify({
  order: BASEMAP_ORDER,
  list: basemapList(config).map((b) => [b.name, b.label, b.attribution]),
}));""")
        self.assertEqual(out["order"], ["streets", "satellite", "dark", "topo", "light"])
        self.assertEqual(out["list"], [["streets", "Streets", "s"], ["satellite", "Satellite", "a"], ["dark", "Dark", "d"],
                                       ["topo", "Topographic", "t"], ["light", "Light", "l"], ["extra", "extra", "x"]])

    def test_fallback_without_config(self):
        out = self.run_reg("""
print(JSON.stringify({
  none: basemapList(null).map((b) => [b.name, b.url, b.attribution]),
  legacy: basemapList({ tile_url: 'https://tiles.example.test/{z}/{x}/{y}.png', tile_attribution: 'Example' }).map((b) => [b.name, b.url, b.attribution]),
}));""")
        self.assertEqual(out["none"], [["streets", "https://tile.openstreetmap.org/{z}/{x}/{y}.png", "&copy; OpenStreetMap contributors"]])
        self.assertEqual(out["legacy"], [["streets", "https://tiles.example.test/{z}/{x}/{y}.png", "Example"]])

    def test_pick_rules(self):
        out = self.run_reg("""
const full = { basemaps: { streets: {}, dark: {}, satellite: {}, topo: {} } };
const plain = { basemaps: { streets: {} } };
print(JSON.stringify([
  pickBasemap(full, 'topo', false), pickBasemap(full, 'topo', true),
  pickBasemap(full, null, false), pickBasemap(full, null, true),
  pickBasemap(full, 'light', true),          // chosen but no longer offered
  pickBasemap(plain, null, true),            // dark theme, no dark layer
]));""")
        self.assertEqual(out, ["topo", "topo", "streets", "dark", "dark", "streets"])

    def test_choice_storage_survives_a_throwing_store(self):
        out = self.run_reg("""
const mem = {}; const ok = { getItem: (k) => mem[k] || null, setItem: (k, v) => { mem[k] = v; } };
const bad = { getItem() { throw new Error('private'); }, setItem() { throw new Error('private'); } };
saveChoice(ok, 'k', 'satellite'); saveChoice(bad, 'k', 'dark');
print(JSON.stringify([readChoice(ok, 'k'), readChoice(bad, 'k'), readChoice(null, 'k'), readChoice(ok, 'other')]));""")
        self.assertEqual(out, ["satellite", None, None, None])


@unittest.skipUnless(GJS, "gjs (a JavaScript runtime) is not installed")
class HomeTileLogicTests(unittest.TestCase):
    """Fictional trips and flights only."""

    def run_logic(self, body):
        r = run_js(("import * as H from 'file://%s/homelogic.js';\n" % JS) + body)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout.strip())

    def test_trip_tiles(self):
        out = self.run_logic("""
const t = (slug, s, e) => ({ slug, name: 'Trip ' + slug, days: [ { date: s }, { date: e } ] });
const trips = [ t('c', '2030-09-01', '2030-09-05'), t('past', '2030-01-01', '2030-01-03'), t('a', '2030-06-01', '2030-06-10'),
  t('b', '2030-06-21', '2030-06-25'), t('d', '2030-06-22', '2030-06-23'), { slug: 'undated', days: [] },
  { slug: 'noname', days: [ { date: '2030-12-01' } ] } ];
print(JSON.stringify({ two: H.tripTiles(trips, '2030-06-20', 2), all: H.tripTiles(trips, '2030-06-20').rows.map((r) => [r.slug, r.when, r.name]) }));""")
        self.assertEqual(out["two"]["more"], 2)
        self.assertEqual(out["two"]["rows"][0], {"slug": "b", "name": "Trip b", "start": "2030-06-21", "end": "2030-06-25",
                                                "when": "Starts tomorrow"})
        self.assertEqual(out["all"], [["b", "Starts tomorrow", "Trip b"], ["d", "Starts in 2 days", "Trip d"],
                                      ["c", "Starts in 73 days", "Trip c"], ["noname", "Starts in 164 days", "Untitled trip"]])

    def test_starts_when(self):
        out = self.run_logic("""
print(JSON.stringify([
  H.startsWhen({ start: '2030-06-01', end: '2030-06-09' }, '2030-06-03'),
  H.startsWhen({ start: '2030-06-03', end: '2030-06-09' }, '2030-06-03'),
  H.startsWhen({ start: '2030-03-31', end: '2030-04-02' }, '2030-03-30'),
  H.daysBetween('2030-03-30', '2030-04-02'),
]));""")
        self.assertEqual(out, ["Underway now", "Underway now", "Starts tomorrow", 3])

    def test_flight_tiles(self):
        out = self.run_logic("""
const f = (key, date, extra) => Object.assign({ key, date, airline: 'ZZ', flight_number: '1' + key.length, origin: 'AAA',
  destination: 'BBB', depart_local: date ? date + 'T14:05' : null, status: null }, extra || {});
const flights = [ f('past', '2030-06-01'), f('later', '2030-07-01'), f('landed-today', '2030-06-20', { status: 'arrived' }),
  f('today', '2030-06-20'), f('undated', null), f('soon', '2030-06-22', { depart_local: '2030-06-22T08:30' }) ];
const tiles = H.flightTiles(flights, '2030-06-20', 3);
print(JSON.stringify({ tiles, none: H.flightTiles(null, '2030-06-20') }));""")
        rows = out["tiles"]["rows"]
        self.assertEqual([r["key"] for r in rows], ["today", "soon", "later"])
        self.assertEqual(out["tiles"]["more"], 1)                      # the undated one, last
        self.assertEqual(rows[1], {"key": "soon", "label": "ZZ 14", "origin": "AAA", "destination": "BBB",
                                   "date": "2030-06-22", "time": "8:30 AM"})
        self.assertEqual(rows[0]["time"], "2:05 PM")
        self.assertEqual(out["none"], {"rows": [], "more": 0})

    def test_trip_day_and_stop_lead(self):
        out = self.run_logic("""
const trip = { days: [
  { date: '2030-06-01', entries: [ { title: 'Breakfast', time: '08:00' } ] },
  { date: '2030-06-02', entries: [] },
  { date: '2030-06-04', entries: [ { title: 'Harbour walk', time: '10:00' } ] },
] };
const lead = (today, hhmm) => { const s = H.nextStop(trip, today, hhmm); return [s && s.entry.title, s && s.laterDay, H.stopLead(trip, today, s)]; };
print(JSON.stringify({
  day: H.tripDay(trip, '2030-06-02') && [H.tripDay(trip, '2030-06-02').number, H.tripDay(trip, '2030-06-02').count],
  gapDay: H.tripDay(trip, '2030-06-03'),
  morning: lead('2030-06-01', '07:00'), evening: lead('2030-06-01', '20:00'),
  rest: lead('2030-06-02', '09:00'), gap: lead('2030-06-03', '09:00'),
  over: lead('2030-06-04', '23:00'),
}));""")
        self.assertEqual(out["day"], [2, 3])
        self.assertIsNone(out["gapDay"])
        self.assertEqual(out["morning"], ["Breakfast", False, "Next stop"])
        self.assertEqual(out["evening"], ["Harbour walk", True, "Nothing more today. Next stop"])
        self.assertEqual(out["rest"], ["Harbour walk", True, "Rest day, nothing planned today. Next stop"])
        # Today inside the trip's dates but with no day of its own: the next dated day's first stop.
        self.assertEqual(out["gap"], ["Harbour walk", True, "Nothing planned for today. Next stop"])
        self.assertEqual(out["over"], [None, None, None])

    def test_directions_from_here(self):
        out = self.run_logic("""
const here = { lat: 10.123456789, lng: -20.5 };
print(JSON.stringify([
  H.directionsFrom({ lat: 1.5, lng: 2.5 }, here),
  H.directionsFrom({ lat: 1.5, lng: 2.5 }, null),
  H.directionsFrom({ title: 'Museum', address: '1 Example Way' }, here),
  H.directionsFrom({ title: 'Nowhere' }, here),
]));""")
        self.assertEqual(out[0], "https://www.google.com/maps/dir/?api=1&destination=1.5,2.5&origin=10.123457,-20.500000")
        self.assertEqual(out[1], "https://www.google.com/maps/dir/?api=1&destination=1.5,2.5")
        self.assertEqual(out[2], "https://www.google.com/maps/dir/?api=1&destination=Museum%201%20Example%20Way&origin=10.123457,-20.500000")
        self.assertIsNone(out[3])

    def test_location_line(self):
        out = self.run_logic("""
const a = { lat: 41.9028, lng: 12.4964 }, b = { lat: 43.7696, lng: 11.2558 };
print(JSON.stringify({
  idle: H.locationLine('idle'), asking: H.locationLine('asking'),
  denied: H.locationLine('denied'), unavailable: H.locationLine('unavailable'),
  noTarget: H.locationLine('on', a, null), far: H.locationLine('on', a, b),
  near: H.locationLine('on', a, { lat: 41.9038, lng: 12.4964 }), onNoFix: H.locationLine('on', null, b),
}));""")
        self.assertEqual(out["idle"], "")
        self.assertEqual(out["onNoFix"], "")
        self.assertEqual(out["asking"], "Finding your location…")
        self.assertIn("blocked", out["denied"])
        self.assertIn("Everything else works", out["denied"])
        self.assertIn("not available", out["unavailable"])
        self.assertEqual(out["noTarget"], "You are on the map.")
        self.assertRegex(out["far"], r"^You are 2\d\d\.\d km · 14\d\.\d mi NW of the next stop\.$")
        self.assertEqual(out["near"], "You are 111 m N of the next stop.")


if __name__ == "__main__":
    unittest.main()
