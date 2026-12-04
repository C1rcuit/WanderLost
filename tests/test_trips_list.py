"""The Trips tab's list: the pure section logic (tripslogic.js) under gjs —
Upcoming / Active vs Archived boundaries, both orders, the counts and the
fold memory — and the wiring in trips.js and app.css. Fictional trips only."""
import json
import os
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


TODAY = "2031-05-15"
TRIPS = [
    {"slug": "ends-today", "name": "Ends Today", "start_date": "2031-05-10", "end_date": "2031-05-15"},
    {"slug": "starts-today", "name": "Starts Today", "start_date": "2031-05-15", "end_date": "2031-05-20"},
    {"slug": "ended-yesterday", "name": "Ended Yesterday", "start_date": "2031-05-01", "end_date": "2031-05-14"},
    {"slug": "far-future", "name": "Far Future", "start_date": "2032-01-01", "end_date": "2032-01-09"},
    {"slug": "no-dates", "name": "No Dates", "start_date": "", "end_date": ""},
    {"slug": "next-month", "name": "Next Month", "start_date": "2031-06-02", "end_date": "2031-06-04"},
    {"slug": "long-ago", "name": "Long Ago", "start_date": "2029-03-01", "end_date": "2029-03-09"},
    {"slug": "last-year", "name": "Last Year", "start_date": "2030-08-01", "end_date": "2030-08-20"},
    {"slug": "bad-date", "name": "Bad Date", "start_date": "2031-02-30", "end_date": "2031-03-02"},
    {"slug": "broken", "name": "broken", "error": "not JSON"},
    {"slug": "half-dated", "name": "Half Dated", "start_date": "2030-01-01", "end_date": ""},
]


@unittest.skipUnless(GJS, "gjs (a JavaScript runtime) is not installed")
class TripsLogicTests(unittest.TestCase):
    def run_logic(self, body):
        r = run_js(("import * as L from 'file://%s/tripslogic.js';\n" % JS) + body)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout.strip())

    def sections(self, trips, today=TODAY):
        return self.run_logic("""
const s = L.tripSections(%s, %s);
print(JSON.stringify(s.map((x) => ({ id: x.id, title: x.title, count: x.count, slugs: x.trips.map((t) => t.slug) }))));
""" % (json.dumps(trips), json.dumps(today)))

    def test_boundaries_orders_and_counts(self):
        up, arch = self.sections(TRIPS)
        self.assertEqual((up["id"], up["title"]), ("upcoming", "Upcoming / Active"))
        self.assertEqual((arch["id"], arch["title"]), ("archived", "Archived"))
        # Active first (by start), then soonest upcoming; undated last, in list order.
        self.assertEqual(up["slugs"], ["ends-today", "starts-today", "next-month", "far-future",
                                       "no-dates", "bad-date", "broken", "half-dated"])
        # Most recently ended first.
        self.assertEqual(arch["slugs"], ["ended-yesterday", "last-year", "long-ago"])
        self.assertEqual((up["count"], arch["count"]), (8, 3))
        # Nothing vanishes, nothing doubles.
        self.assertEqual(sorted(up["slugs"] + arch["slugs"]), sorted(t["slug"] for t in TRIPS))

    def test_end_today_is_not_archived_until_tomorrow(self):
        trip = [{"slug": "x", "name": "X", "start_date": "2031-05-10", "end_date": "2031-05-15"}]
        self.assertEqual([s["count"] for s in self.sections(trip, "2031-05-15")], [1, 0])
        self.assertEqual([s["count"] for s in self.sections(trip, "2031-05-16")], [0, 1])

    def test_ties_and_reversed_ends(self):
        trips = [
            {"slug": "b", "name": "Beta", "start_date": "2031-06-01", "end_date": "2031-06-09"},
            {"slug": "a", "name": "alpha", "start_date": "2031-06-01", "end_date": "2031-06-09"},
            {"slug": "short", "name": "Short", "start_date": "2031-06-01", "end_date": "2031-06-02"},
            {"slug": "rev", "name": "Reversed", "start_date": "2031-04-20", "end_date": "2031-04-10"},
        ]
        up, arch = self.sections(trips)
        self.assertEqual(up["slugs"], ["short", "a", "b"])
        self.assertEqual(arch["slugs"], ["rev"])       # read as 04-10 .. 04-20, before today

    def test_empty_list(self):
        self.assertEqual([s["count"] for s in self.sections([])], [0, 0])

    def test_valid_date(self):
        out = self.run_logic("print(JSON.stringify(['2031-05-15', '2032-02-29', '2031-02-29', '2031-13-01', "
                             "'31-05-15', '', null, 20310515].map(L.validDate)));")
        self.assertEqual(out, [True, True, False, False, False, False, False, False])

    def test_fold_memory(self):
        out = self.run_logic("""
const m = new Map();
const store = { getItem: (k) => (m.has(k) ? m.get(k) : null), setItem: (k, v) => m.set(k, String(v)) };
const first = L.readFolded(store);
L.setFolded(store, 'archived', false);
const opened = L.readFolded(store);
L.setFolded(store, 'upcoming', true);
const both = L.readFolded(store);
m.set(L.FOLD_KEY, 'not json');
const junk = L.readFolded(store);
const broken = { getItem: () => { throw new Error('denied'); }, setItem: () => { throw new Error('denied'); } };
const noStore = L.readFolded(broken);
L.setFolded(broken, 'archived', false);
print(JSON.stringify({ key: L.FOLD_KEY, first, opened, both, junk, noStore }));
""")
        self.assertEqual(out["key"], "wl-trips-folded")
        self.assertEqual(out["first"], ["archived"])          # first ever view: archive folded
        self.assertEqual(out["opened"], [])                   # a saved choice wins over the default
        self.assertEqual(out["both"], ["upcoming"])
        self.assertEqual(out["junk"], ["archived"])
        self.assertEqual(out["noStore"], ["archived"])


class TripsWiringTests(unittest.TestCase):
    def test_trips_view_uses_sections(self):
        js = read("js", "trips.js")
        self.assertIn("from './tripslogic.js'", js)
        self.assertIn("tripSections(trips, localToday())", js)
        self.assertIn("readFolded(localStorage)", js)
        self.assertIn("setFolded(localStorage, sec.id, fold)", js)
        self.assertIn("'aria-expanded'", js)
        self.assertIn("class: 'trip-grid'", js)          # cards keep their grid inside each section
        self.assertIn("'#/trip/' + encodeURIComponent(t.slug)", js)

    def test_logic_is_pure(self):
        logic = read("js", "tripslogic.js")
        for banned in ("document", "window", "fetch(", "localStorage", "import "):
            self.assertNotIn(banned, logic)

    def test_styles(self):
        css = read("app.css")
        self.assertIn(".trip-section.folded .trip-section-body { display: none; }", css)
        self.assertIn(".trip-section.folded .trip-section-chev { transform: rotate(-90deg); }", css)


if __name__ == "__main__":
    unittest.main()
