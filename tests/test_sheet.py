"""The phone bottom sheet (owner direction, Dec 4, after Flighty): the pure
sheet logic (sheetlogic.js) and the Flights card / in-sheet detail logic
(flightsclaudelogic.js) under gjs, with a fictional snapshot fixture; and
the wiring in sheet.js, home.js and flightsclaude.js — the sheet only at the
phone breakpoint, the gesture rules, the tile bar, the current tile and
flight in the collapsed sheet, and the in-sheet detail drawn from the list
data with nothing fetched. Browser-checked separately (see the brief's
report); the owner's iPhone is the final gate."""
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


def body(src, sig):
    s = src[src.index(sig):]
    return s[:s.index("\n  }\n") if s.startswith("  ") else s.index("\n}\n")]


@unittest.skipUnless(GJS, "gjs (a JavaScript runtime) is not installed")
class SheetLogicTests(unittest.TestCase):
    def run_logic(self, expr):
        r = run_js("import * as S from 'file://%s/sheetlogic.js';\nprint(JSON.stringify(%s));" % (JS, expr))
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout.strip())

    def test_rests(self):
        # A 690px page, a 640px sheet, a 230px summary: three rests.
        self.assertEqual(self.run_logic("S.snapPoints(640, 230, 690)"), {"full": 0, "mid": 295, "collapsed": 410})
        # A tall summary leaves no room for a halfway stop.
        self.assertEqual(self.run_logic("S.snapPoints(640, 330, 690)")["mid"], None)
        self.assertEqual(self.run_logic("S.restList({ full: 0, mid: null, collapsed: 300 })"), [0, 300])
        self.assertEqual(self.run_logic("[S.restName({ full: 0, mid: 150, collapsed: 300 }, 150), S.restName({ full: 0, mid: null, collapsed: 300 }, 300)]"),
                         ["mid", "collapsed"])

    def test_release_lands_on_the_nearest_rest_or_flicks_on(self):
        s = "{ full: 0, mid: 300, collapsed: 500 }"
        self.assertEqual(self.run_logic("S.pickSnap(%s, 120, 0)" % s), 0)
        self.assertEqual(self.run_logic("S.pickSnap(%s, 260, 0.1)" % s), 300)
        self.assertEqual(self.run_logic("S.pickSnap(%s, 460, 0)" % s), 500)
        # A flick goes on to the next rest in its direction, even from close by.
        self.assertEqual(self.run_logic("S.pickSnap(%s, 480, -0.8)" % s), 300)
        self.assertEqual(self.run_logic("S.pickSnap(%s, 290, -0.8)" % s), 0)
        self.assertEqual(self.run_logic("S.pickSnap(%s, 20, 0.9)" % s), 300)
        self.assertEqual(self.run_logic("S.pickSnap(%s, 520, 0.9)" % s), 500)   # past the end: the end

    def test_rubber_band_and_velocity(self):
        self.assertEqual(self.run_logic("[S.rubber(-30, 0, 400), S.rubber(200, 0, 400), S.rubber(460, 0, 400)]"), [-10, 200, 420])
        self.assertEqual(self.run_logic("S.velocity([[500, 0], [480, 50], [400, 100], [300, 150]])"), -1.8)   # the last 100 ms
        self.assertEqual(self.run_logic("S.velocity([[500, 0]])"), 0)

    def test_grip_only_rest_below_collapsed(self):
        # Home's sheet (minimal): a 24px grip gives a fourth rest, 640 - 24 = 616.
        self.assertEqual(self.run_logic("S.snapPoints(640, 230, 690, 24)"),
                         {"full": 0, "mid": 295, "collapsed": 410, "min": 616})
        # A summary already about grip-sized leaves no room for it.
        self.assertIsNone(self.run_logic("S.snapPoints(640, 40, 690, 24)")["min"])
        # Without minH the shape is as before (Flights).
        self.assertNotIn("min", self.run_logic("S.snapPoints(640, 230, 690)"))
        s = "{ full: 0, mid: 295, collapsed: 410, min: 616 }"
        self.assertEqual(self.run_logic("S.restList(%s)" % s), [0, 295, 410, 616])
        self.assertEqual(self.run_logic("S.restName(%s, 616)" % s), "min")
        self.assertEqual(self.run_logic("S.restName(%s, 410)" % s), "collapsed")
        # Swiping down past collapsed lands on min; a slow release near it too; a flick up goes back.
        self.assertEqual(self.run_logic("S.pickSnap(%s, 450, 0.9)" % s), 616)
        self.assertEqual(self.run_logic("S.pickSnap(%s, 560, 0)" % s), 616)
        self.assertEqual(self.run_logic("S.pickSnap(%s, 600, -0.9)" % s), 410)
        self.assertEqual(self.run_logic("S.rubber(700, 0, 616)"), 644)

    def test_who_takes_a_drag(self):
        cases = [
            # (description, args, owner)
            ("collapsed: the sheet", dict(dx=0, dy=-5, inScroll=True, atFull=False, scrollTop=0, scrollMax=400), "sheet"),
            ("on the grip/bar: the sheet", dict(dx=0, dy=5, inScroll=False, atFull=True, scrollTop=50, scrollMax=400), "sheet"),
            ("open, pulling down at the top: the sheet", dict(dx=1, dy=6, inScroll=True, atFull=True, scrollTop=0, scrollMax=400), "sheet"),
            ("open, pulling down mid-content: the content", dict(dx=0, dy=6, inScroll=True, atFull=True, scrollTop=80, scrollMax=400), "scroll"),
            ("open, pushing up: the content", dict(dx=0, dy=-6, inScroll=True, atFull=True, scrollTop=0, scrollMax=400), "scroll"),
            ("open, nothing to scroll: the sheet", dict(dx=0, dy=-6, inScroll=True, atFull=True, scrollTop=0, scrollMax=0), "sheet"),
            ("sideways: the browser", dict(dx=8, dy=2, inScroll=True, atFull=False, scrollTop=0, scrollMax=0), "none"),
        ]
        for what, args, owner in cases:
            with self.subTest(what):
                self.assertEqual(self.run_logic("S.dragOwner(%s)" % json.dumps(args)), owner)


# A fictional flight with a live status (public airports, invented numbers).
AP = {"ORD": {"name": "O'Hare", "city": "Chicago", "tz": "America/Chicago"},
      "FCO": {"name": "Fiumicino", "city": "Rome", "tz": "Europe/Rome"}}
FLIGHT = {
    "key": "XX100-2030-05-01", "airline": "XX", "flight_number": "100", "date": "2030-05-01",
    "origin": "ORD", "destination": "FCO", "depart_local": "2030-05-01T18:10", "arrive_local": "2030-05-02T09:25",
    "minutes": 555, "miles": 4823,
    "snapshot": {
        "status": "arrived",
        "scheduled_departure": "2030-05-01T23:10:00Z", "actual_departure": "2030-05-01T23:22:00Z",
        "scheduled_arrival": "2030-05-02T07:25:00Z", "actual_arrival": "2030-05-02T07:18:00Z",
        "departure_terminal": "5", "departure_gate": "M14", "arrival_terminal": "3", "arrival_gate": "E21",
        "baggage_claim": "7",
    },
}


@unittest.skipUnless(GJS, "gjs (a JavaScript runtime) is not installed")
class FlightSheetLogicTests(unittest.TestCase):
    def run_logic(self, expr):
        src = ("import * as F from 'file://%s/flightsclaudelogic.js';\n"
               "const AP = %s; const FLIGHT = %s; const tzOf = (c) => (AP[c] || {}).tz;\n"
               "const at = (iso) => Date.parse(iso);\n"
               "const withSnap = (over, snap) => Object.assign({}, FLIGHT, over || {}, "
               "{ snapshot: snap === null ? null : Object.assign({}, FLIGHT.snapshot, snap || {}) });\n"
               "print(JSON.stringify(%s));") % (JS, json.dumps(AP), json.dumps(FLIGHT), expr)
        r = run_js(src)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout.strip())

    def test_detail_ends_render_times_gates_and_baggage_from_the_snapshot(self):
        dep = self.run_logic("F.sheetSide(FLIGHT, 'dep', AP)")
        self.assertEqual(dep["code"], "ORD")
        self.assertEqual(dep["airport"], "O'Hare · Chicago")
        self.assertEqual(dep["label"], "Departed")
        self.assertEqual(dep["time"], "6:22 PM")          # actual, on Chicago's clock (CDT)
        self.assertEqual(dep["struck"], "6:10 PM")        # the scheduled time, struck through
        self.assertEqual(dep["date"], "2030-05-01")
        self.assertEqual((dep["note"], dep["tone"]), ("12m late", "ok"))   # under the 15-minute line
        self.assertEqual(dep["chips"], [["Terminal", "5"], ["Gate", "M14"]])
        arr = self.run_logic("F.sheetSide(FLIGHT, 'arr', AP)")
        self.assertEqual((arr["label"], arr["time"], arr["struck"]), ("Arrived", "9:18 AM", "9:25 AM"))   # Rome (CEST)
        self.assertEqual(arr["note"], "7m early")
        self.assertEqual(arr["chips"], [["Terminal", "3"], ["Gate", "E21"], ["Baggage", "7"]])

    def test_detail_ends_without_live_data(self):
        dep = self.run_logic("F.sheetSide(withSnap({}, null), 'dep', AP)")
        self.assertEqual((dep["label"], dep["time"], dep["struck"], dep["note"], dep["chips"]), ("Booked", "6:10 PM", None, None, []))
        # Scheduled only: no strike, no note; estimated and different: "Estimated", struck, late.
        on = self.run_logic("F.sheetSide(withSnap({}, { status: 'scheduled', actual_departure: null }), 'dep', AP)")
        self.assertEqual((on["label"], on["struck"], on["note"]), ("Scheduled", None, None))
        late = self.run_logic("F.sheetSide(withSnap({}, { status: 'scheduled', actual_departure: null, "
                              "estimated_departure: '2030-05-01T23:50:00Z' }), 'dep', AP)")
        self.assertEqual((late["label"], late["time"], late["struck"], late["note"], late["tone"]),
                         ("Estimated", "6:50 PM", "6:10 PM", "40m late", "warn"))

    def test_status_banner(self):
        cases = [
            ("arrived early", "F.flightStatus(FLIGHT, at('2030-05-02T08:00:00Z'), tzOf)", ["LANDED", "Arrived 7m early", "ok"]),
            ("arrived late", "F.flightStatus(withSnap({}, { actual_arrival: '2030-05-02T08:05:00Z' }), 0, tzOf)",
             ["LANDED", "Arrived 40m late", "warn"]),
            ("in the air", "F.flightStatus(withSnap({}, { status: 'enroute', actual_arrival: null, estimated_arrival: '2030-05-02T07:30:00Z' }), "
             "at('2030-05-02T06:10:00Z'), tzOf)", ["IN AIR", "Lands in 1h 20m", "live"]),
            ("in the air, late", "F.flightStatus(withSnap({}, { status: 'enroute', actual_arrival: null, estimated_arrival: '2030-05-02T08:00:00Z' }), "
             "at('2030-05-02T07:00:00Z'), tzOf)", ["IN AIR", "Lands in 1h 00m · 35m late", "warn"]),
            ("before departure", "F.flightStatus(withSnap({}, { status: 'scheduled', actual_departure: null, actual_arrival: null }), "
             "at('2030-05-01T20:00:00Z'), tzOf)", ["ON TIME", "Departs in 3h 10m", "ok"]),
            ("delayed", "F.flightStatus(withSnap({}, { status: 'scheduled', actual_departure: null, actual_arrival: null, "
             "estimated_departure: '2030-05-01T23:50:00Z' }), at('2030-05-01T20:00:00Z'), tzOf)", ["DELAYED", "Delayed 40m · Departs in 3h 50m", "warn"]),
            ("booked only, days out", "F.flightStatus(withSnap({}, null), at('2030-04-28T23:10:00Z'), tzOf, '2030-04-28')",
             ["SCHEDULED", "Departs in 3 days", "plain"]),
            ("booked only, flown", "F.flightStatus(withSnap({}, null), at('2030-06-01T00:00:00Z'), tzOf, '2030-06-01')",
             ["PAST", "Past flight", "plain"]),
            ("cancelled", "F.flightStatus(withSnap({}, { status: 'cancelled' }), 0, tzOf)", ["CANCELLED", "Cancelled", "bad"]),
        ]
        for what, expr, want in cases:
            with self.subTest(what):
                s = self.run_logic(expr)
                self.assertEqual([s["tag"], s["label"], s["tone"]], want)

    def test_total_time_and_zoned_booking(self):
        self.assertEqual(self.run_logic("F.flightMinutes(FLIGHT, tzOf)"), 476)      # actual gate to gate
        self.assertEqual(self.run_logic("F.flightMinutes(withSnap({}, null), tzOf)"), 495)   # booked times, each in its zone
        self.assertEqual(self.run_logic("F.flightMinutes(withSnap({ arrive_local: null }, null), tzOf)"), 555)   # else the stored length
        self.assertEqual(self.run_logic("new Date(F.zonedInstant('2030-05-01T18:10', 'America/Chicago')).toISOString()"),
                         "2030-05-01T23:10:00.000Z")
        self.assertEqual(self.run_logic("new Date(F.zonedInstant('2030-01-15T18:10', 'America/Chicago')).toISOString()"),
                         "2030-01-16T00:10:00.000Z")
        self.assertEqual(self.run_logic("F.zonedInstant('2030-05-01', 'Europe/Rome')"), None)
        self.assertEqual(self.run_logic("[F.fmtCountdown(45), F.fmtCountdown(185), F.fmtCountdown(3 * 1440)]"), ["45m", "3h 05m", "3 days"])

    def test_current_flight_for_the_collapsed_sheet(self):
        f = lambda key, date, status=None: {"key": key, "date": date, "depart_local": date + "T10:00",
                                            "snapshot": {"status": status} if status else None, "status": status}
        flights = json.dumps([f("past", "2030-05-01", "arrived"), f("next", "2030-06-20"), f("later", "2030-07-01")])
        self.assertEqual(self.run_logic("F.currentFlight(%s, '2030-06-15').key" % flights), "next")
        air = json.dumps([f("next", "2030-06-20"), f("up", "2030-06-15", "enroute")])
        self.assertEqual(self.run_logic("F.currentFlight(%s, '2030-06-15').key" % air), "up")
        gone = json.dumps([f("old", "2029-05-01", "arrived"), f("newer", "2030-05-01", "arrived")])
        self.assertEqual(self.run_logic("F.currentFlight(%s, '2030-06-15').key" % gone), "newer")
        self.assertEqual(self.run_logic("F.currentFlight([], '2030-06-15')"), None)


class SheetWiringTests(unittest.TestCase):
    """The sheet module, and Home and Flights drawn into it."""

    @classmethod
    def setUpClass(cls):
        cls.sheet = read("js", "sheet.js")
        cls.home = read("js", "home.js")
        cls.flights = read("js", "flightsclaude.js")
        cls.css = read("app.css")

    def test_only_at_the_phone_breakpoint(self):
        self.assertIn("export const PHONE = '(max-width: 600px)';", self.sheet)
        self.assertIn("@media (max-width: 600px) {", self.css)
        self.assertIn("const active = () => alive && !!(q && q.matches);", self.sheet)
        # Off phones every inline style comes off again.
        clear = body(self.sheet, "  function clearStyles() {")
        for prop in ("transform", "height", "bottom"):
            self.assertIn("node.style.removeProperty('%s')" % prop, clear)
        self.assertIn("page.style.removeProperty('--wl-sheet-visible')", clear)

    def test_gestures_start_on_the_sheet_and_decide_on_the_first_move(self):
        self.assertIn("node.addEventListener('touchstart'", self.sheet)
        self.assertIn("}, { passive: false });", self.sheet)       # touchmove may cancel the browser's scroll
        self.assertIn("if (t && move(t.clientX, t.clientY, ev.timeStamp) && ev.cancelable) ev.preventDefault();", self.sheet)
        mv = body(self.sheet, "  function move(x, yy, t) {")
        self.assertIn("drag.owner = dragOwner({", mv)
        self.assertIn("atFull: rest === 'full'", mv)
        self.assertNotIn("document.addEventListener('touch", self.sheet)   # the map's touches stay the map's
        # The grip is a button for the keyboard (and a mouse drags by it).
        self.assertIn("el('button', { type: 'button', class: 'wl-sheet-grip', 'aria-expanded': 'false'", self.sheet)

    def test_home_bar_switches_the_current_tile(self):
        bar = body(self.home, "function tileBar(tiles, first) {")
        self.assertIn("tiles.querySelectorAll(':scope > .home-tile')", bar)   # one entry per tile
        self.assertIn("b.addEventListener('click', () => selectTile(t.dataset.tile, true));", bar)
        self.assertIn("t.classList.toggle('is-current', t === current)", bar)
        self.assertIn("b.setAttribute('aria-pressed', String(b.dataset.tile === current.dataset.tile))", bar)
        self.assertIn("if (sheet.rest === 'collapsed') sheet.refresh();", bar)   # collapsed: the summary is the new tile
        self.assertIn("const tabs = tileBar(tiles, cur ? 'now' : 'trips');", self.home)
        for tile in ("now", "trips", "flights", "legend"):
            self.assertRegex(self.home, r"\n  %s: \['" % tile)
        # The collapsed sheet's summary is the current tile, and opening keeps it on top.
        self.assertIn("peek: () => { const t = tabs.current(); return t.offsetTop + t.offsetHeight + 6; },", self.home)
        self.assertIn("anchor: () => tabs.current(),", self.home)
        # Tiles themselves are unchanged.
        for fn in ("nowTile(cur, today)", "tripsTile(trips, today)", "flightsTile(flights, today)", "legendTile(trips)"):
            self.assertIn(fn, self.home)

    def test_framing_keeps_clear_of_the_sheet(self):
        self.assertIn("if (sheet && sheet.active()) { pad = { tl: [30, 30], br: [30, half(sheet.visible() + 16, m.height)] }; return; }", self.home)
        self.assertIn("if (sheet && sheet.active()) return { top: 30, left: 30, right: 30, bottom: half(sheet.visible() + 16, m.height) };",
                      self.flights)

    def test_flights_card_and_detail_in_the_sheet(self):
        # The sheet's head row ("Flights" + Add a flight) sits above the card.
        self.assertIn("content: [sheetHead, peek, detail, tiles],", self.flights)
        self.assertIn("currentFlight(data.flights, data.today)", body(self.flights, "  function drawPeek() {"))
        # A row opens its flight in the sheet on phones; wide screens keep picking.
        self.assertIn("(isPhone() ? openFlight(row.dataset.key) : pick(row.dataset.key, true))", self.flights)
        opened = body(self.flights, "  function openFlight(key) {")
        self.assertIn("sheetDetail(e, ap, data.today, closeFlight)", opened)
        self.assertNotIn("api(", opened)              # nothing fetched: the list's snapshot is enough
        self.assertNotIn("api(", body(self.flights, "function sheetDetail("))
        self.assertIn("sheetSide(e, 'dep', ap)", self.flights)
        self.assertIn("sheetSide(e, 'arr', ap)", self.flights)
        self.assertIn("el('s', { class: 'cf-sx-struck', title: 'Scheduled' }, s.struck)", self.flights)
        self.assertIn("'Full details ›'", self.flights)
        # The countdowns tick, and stop with the page.
        self.assertIn("sheetTick = setInterval(", self.flights)
        self.assertIn("clearInterval(sheetTick); sheetTick = 0;", self.flights)
        self.assertIn("if (sheet) { sheet.destroy(); sheet = null; }", self.flights)
        self.assertIn("if (sheet) { sheet.destroy(); sheet = null; }", self.home)

    def test_home_sheet_goes_down_to_its_grip(self):
        lay = body(self.sheet, "  function layout() {")
        self.assertIn("snapPoints(sheetH, peekH, H, opts.minimal ? grip.offsetHeight : null)", lay)
        self.assertIn("(rest === 'min' && rests.min == null)", lay)
        st = body(self.sheet, "  function settle(name, animate) {")
        self.assertIn("const down = name === 'collapsed' || name === 'min';", st)
        self.assertIn("if ((rest === 'collapsed' || rest === 'min') && !drag) { setPeek(true); layout(); }", st)
        self.assertIn("minimal: true,", self.home)
        self.assertNotIn("minimal", self.flights)   # Flights keeps its three rests
        # Picking a tile in the bar raises a grip-only sheet to show it.
        self.assertIn("if (sheet.rest === 'min') sheet.go('collapsed');", body(self.home, "function tileBar(tiles, first) {"))

    def test_home_globe_follows_the_sheet(self):
        inset = body(self.home, "function sheetInset() {")
        self.assertIn("if (!sheet || !sheet.active() || !map) return null;", inset)   # phones only
        self.assertIn("bottom: Math.max(0, Math.min(sheet.visible(), map.clientHeight - 120))", inset)
        self.assertIn("fillDesktop: true, padding: sheetInset,", self.home)
        self.assertIn("onRest: () => { measurePad(); if (homeMap && homeMap.inset) homeMap.inset(); },", self.home)
        face = body(self.home, "function globeFace(G, g, trips) {")
        self.assertIn("map.easeTo({ padding: p, zoom, duration: G.motion(300) });", face)
        self.assertIn("G.logic.fitZoom(box.clientWidth, box.clientHeight - p.bottom, wholeZoom, map.getCenter().lat)", face)
        self.assertIn("} else face.inset();", self.home)

    def test_page_is_the_dynamic_viewport_in_a_browser_tab(self):
        # body's base min-height: 100vh (the toolbar-hidden height in Safari) must not
        # stretch the Home/Flights page past the visible viewport, or the bar sinks under it.
        rule = re.search(r"body:has\(> #app\.home-page\) \{([^}]*)\}", self.css).group(1)
        self.assertIn("min-height: 0;", rule)
        self.assertIn("height: 100vh; height: 100dvh;", rule)   # vh first: the fallback
        bar = re.search(r"\.wl-sheet-bar \{([^}]*)\}", self.css).group(1)
        self.assertIn("bottom: 0;", bar)
        self.assertIn("env(safe-area-inset-bottom, 0px)", bar)

    def test_sheet_text_goes_through_text_nodes(self):
        for src in (self.sheet, body(self.flights, "function flightCard("), body(self.flights, "function sheetDetail(")):
            self.assertNotIn("innerHTML", src)
            self.assertNotIn("insertAdjacentHTML", src)

    def test_detail_and_card_styles_use_the_theme(self):
        block = self.css[self.css.index("/* Flights in the phone sheet:"):]
        block = block[:block.index(".cf-sx-more")]
        self.assertEqual(re.findall(r"#[0-9a-fA-F]{3,8}\b", block), [])
        self.assertIn(".wl-sheet.is-detail .cf-peek, .wl-sheet.is-detail .home-tiles { display: none; }", self.css)
        self.assertIn(".wl-sheet:not(.is-detail) .cf-sx { display: none; }", self.css)


if __name__ == "__main__":
    unittest.main()
