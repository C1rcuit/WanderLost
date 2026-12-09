"""Flights E2, Claude's subtab: the airport reference table, the flight
log (gathering trips + the shared tracked store), the stats maths
(mileage, per-year, top planes, favourite destinations), the detail view's missing-data behaviour, the
read-only /api/flightlog surface, and the shared-lookup rule (this
presentation layer never reaches a flight provider). Fictional flights
only; no live network."""
import datetime as dt
import http.client
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import unittest
from unittest import mock

os.environ.setdefault("WANDERLOST_QUIET", "1")

from wanderlost import airports, flightlog, flights  # noqa: E402
from wanderlost.store import Store  # noqa: E402
from wanderlost.server import Config, make_server  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG = os.path.join(ROOT, "wanderlost")
JS = os.path.join(PKG, "static", "js")
GJS = shutil.which("gjs")
TODAY = "2030-06-15"


def read(*parts):
    with open(os.path.join(*parts), encoding="utf-8") as f:
        return f.read()


def entry(key, date, origin, dest, status=None, snapshot=None, ident=None, **over):
    """A gathered-entry fixture (the shape flightlog.gather returns)."""
    e = flightlog._blank(key)
    snap = dict(snapshot or {})
    if status:
        snap["status"] = status
    e.update({"ident": ident or key.split("-")[0], "date": date, "origin": origin,
              "destination": dest, "snapshot": snap or None, "status": snap.get("status")})
    e.update(over)
    flightlog._measure(e)
    return e


def snap(status="arrived", sd="2030-01-10T14:00:00Z", ad=None, sa="2030-01-10T16:00:00Z", aa=None, **over):
    s = {"status": status, "scheduled_departure": sd, "actual_departure": ad,
         "scheduled_arrival": sa, "actual_arrival": aa}
    s.update(over)
    return s


class AirportTableTests(unittest.TestCase):
    def test_rows_are_well_formed(self):
        for code, row in airports.AIRPORTS.items():
            self.assertRegex(code, r"^[A-Z]{3}$")
            city, name, tz, lat, lng = row
            self.assertTrue(city and name and "/" in tz, code)
            self.assertTrue(-90 <= lat <= 90 and -180 <= lng <= 180, code)

    def test_zones_exist(self):
        try:
            from zoneinfo import ZoneInfo
            ZoneInfo("Europe/Rome")
        except Exception:
            self.skipTest("no tz database on this system")
        for code, row in airports.AIRPORTS.items():
            ZoneInfo(row[2])  # raises on a bad zone name

    def test_great_circle_distances(self):
        # Published great-circle distances, to within 1%.
        for a, b, miles in (("ORD", "LHR", 3941), ("JFK", "LAX", 2475), ("SYD", "LAX", 7488),
                            ("HND", "SEA", 4782)):
            d = airports.distance_miles(a, b)
            self.assertAlmostEqual(d, miles, delta=miles * 0.01, msg=a + b)
        self.assertEqual(airports.distance_miles("ORD", "ORD"), 0)
        self.assertIsNone(airports.distance_miles("ORD", "ZZZ"))
        self.assertIsNone(airports.distance_miles("", "LHR"))
        self.assertAlmostEqual(airports.distance_miles(" ord", "lhr"), 3941, delta=40)

    def test_great_circle_path_unwraps_the_antimeridian(self):
        pts = flightlog.great_circle("SYD", "LAX")
        self.assertEqual(len(pts), 65)
        self.assertEqual(pts[0], [-33.9399, 151.1753])
        for (_, a), (_, b) in zip(pts, pts[1:]):
            self.assertLess(abs(b - a), 20)        # no jump across the map
        self.assertIsNone(flightlog.great_circle("SYD", "ZZZ"))


class StatsTests(unittest.TestCase):
    def setUp(self):
        self.entries = [
            entry("EXA1-2029-03-01", "2029-03-01", "ORD", "LHR"),
            entry("EXA2-2029-03-09", "2029-03-09", "LHR", "ORD"),
            entry("EXA3-2030-02-01", "2030-02-01", "ORD", "FCO",
                  snapshot=snap(aircraft_type="B789", tail="N100EX")),
            entry("EXA4-2030-02-08", "2030-02-08", "FCO", "ZZZ",          # no coordinates
                  snapshot=snap(aircraft_type="B789", tail="N101EX")),
            entry("EXA5-2030-07-01", "2030-07-01", "ORD", "FCO",
                  snapshot=snap(status="scheduled", aircraft_type="A321", tail="N100EX")),
            entry("EXA6-2030-07-09", "2030-07-09", "FCO", "ORD", status="cancelled"),
            entry("trip.x.f-1", None, "ORD", "LHR"),                     # undated
        ]
        self.stats = flightlog.compute_stats(self.entries, TODAY)

    def test_mileage_sums_measured_legs_and_counts_the_rest(self):
        s = self.stats
        ord_lhr = airports.distance_miles("ORD", "LHR")
        ord_fco = airports.distance_miles("ORD", "FCO")
        self.assertEqual(s["miles"], round(2 * ord_lhr + 2 * ord_fco))   # cancelled + unmeasured out
        self.assertEqual(s["miles_flown"], round(2 * ord_lhr + ord_fco))
        self.assertEqual(s["unmeasured"], 1)
        self.assertEqual(s["unmeasured_airports"], ["ZZZ"])
        self.assertEqual((s["flights"], s["flown"], s["upcoming"]), (5, 4, 1))
        self.assertEqual((s["cancelled"], s["undated"]), (1, 1))
        self.assertEqual(s["longest"]["miles"], round(ord_fco))

    def test_per_year(self):
        years = {y["year"]: y for y in self.stats["years"]}
        self.assertEqual([y["year"] for y in self.stats["years"]], [2030, 2029])
        self.assertEqual(years[2029]["flights"], 2)
        self.assertEqual(years[2029]["destinations"], 2)                # LHR, ORD
        self.assertEqual(years[2029]["miles"], round(2 * airports.distance_miles("ORD", "LHR")))
        self.assertEqual(years[2030]["flights"], 3)
        self.assertEqual(years[2030]["destinations"], 2)                # FCO, ZZZ
        self.assertEqual(years[2030]["unmeasured"], 1)

    def test_top_planes_state_their_basis(self):
        p = self.stats["planes"]
        self.assertEqual((p["basis"], p["of"]), (3, 5))
        self.assertEqual([t["type"] for t in p["types"]], ["B789", "A321"])
        self.assertEqual(p["types"][0]["name"], "Boeing 787-9")
        self.assertEqual(p["types"][0]["count"], 2)
        self.assertEqual([t["tail"] for t in p["types"][0]["tails"]], ["N100EX", "N101EX"])

    def test_favorite_destinations(self):
        d = self.stats["destinations"]
        self.assertEqual([(x["code"], x["count"]) for x in d], [("FCO", 2), ("LHR", 1), ("ORD", 1), ("ZZZ", 1)])
        self.assertEqual(d[0]["city"], "Rome")
        self.assertIsNone(d[3]["city"])
        many = [entry("E%d-2030-01-01" % i, "2030-01-01", "ORD", c)
                for i, c in enumerate(["LHR", "LHR", "LHR", "FCO", "FCO", "ATH", "AMS", "DUB", "SEA"])]
        top = flightlog.favorite_destinations(many)
        self.assertEqual(len(top), 5)
        self.assertEqual([x["code"] for x in top], ["LHR", "FCO", "AMS", "ATH", "DUB"])

    def test_empty(self):
        s = flightlog.compute_stats([], TODAY)
        self.assertEqual((s["flights"], s["miles"], s["years"], s["destinations"]), (0, 0, [], []))
        self.assertEqual(s["planes"], {"basis": 0, "of": 0, "types": []})
        self.assertIsNone(s["longest"])

    def test_past_and_today(self):
        self.assertTrue(flightlog.is_past({"date": "2030-06-14", "status": None}, TODAY))
        self.assertFalse(flightlog.is_past({"date": TODAY, "status": "enroute"}, TODAY))
        self.assertTrue(flightlog.is_past({"date": TODAY, "status": "arrived"}, TODAY))
        self.assertFalse(flightlog.is_past({"date": None, "status": None}, TODAY))

    def test_block_time(self):
        e = entry("EXA9-2030-01-10", "2030-01-10", "ORD", "LHR",
                  snapshot=snap(ad="2030-01-10T14:10:00Z", aa="2030-01-10T16:40:00Z"))
        self.assertEqual(e["minutes"], 150)                          # actuals win
        e = entry("EXA9-2030-01-11", "2030-01-11", "ORD", "LHR", snapshot=snap())
        self.assertEqual(e["minutes"], 120)                          # then the schedule
        e = entry("trip.x.f-2", "2030-01-12", "ZZZ", "LHR", depart_local="2030-01-12T10:00",
                  arrive_local="2030-01-12T12:00")
        self.assertIsNone(e["minutes"])                              # unknown zone: unmeasured


class FixtureStores(unittest.TestCase):
    """A real Store and FlightStore in a temp dir, with fictional trips."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.store = Store(self.dir)
        self.fs = flights.FlightStore(self.dir)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def trip(self, name, flight_list):
        t = self.store.create_trip({"name": name})

        def add(trip):
            for f in flight_list:
                trip["flights"].append(dict({"id": "f-%08x" % len(trip["flights"])}, **f))
        self.store.mutate(t["slug"], add)
        return t["slug"]


class GatherTests(FixtureStores):
    def setUp(self):
        super().setUp()
        self.a = self.trip("Fixture A", [
            {"airline": "AA", "flight_number": "101", "from_airport": "ord", "depart": "2030-06-01T14:00",
             "to_airport": "LHR", "arrive": "2030-06-02T05:30", "seat": "12A"},
            {"airline": "Mystery Air", "flight_number": "", "from_airport": "LHR", "depart": "2030-06-10T09:00",
             "to_airport": "ORD", "arrive": "2030-06-10T12:00"},
        ])
        self.b = self.trip("Fixture B", [
            {"airline": "AA", "flight_number": "101", "from_airport": "ORD", "depart": "2030-06-01T14:00",
             "to_airport": "LHR", "arrive": "2030-06-02T05:30"},
        ])
        flights.sync_from_trips(self.store, self.fs, now="2030-05-01T00:00:00")
        manual = flights.new_record("UAL9", "2030-08-01", airline="UA", flight_number="9",
                                    origin="SFO", destination="HND", manual=True)
        self.fs.put(manual)

    def test_merges_trips_and_store(self):
        es = flightlog.gather(self.store, self.fs)
        keys = [e["key"] for e in es]
        self.assertEqual(len(es), 3)
        self.assertEqual(keys[0], "AAL101-2030-06-01")
        aa = es[0]
        self.assertEqual(aa["tracked_id"], "AAL101-2030-06-01")         # linked to the shared store
        self.assertEqual(aa["origin"], "ORD")                            # normalised from 'ord'
        self.assertEqual(len(aa["also_on"]), 1)                          # booked on both trips, listed once
        self.assertEqual(aa["seat"], "12A")
        untracked = es[1]
        self.assertTrue(untracked["key"].startswith("trip.%s." % self.a))
        self.assertIsNone(untracked["tracked_id"])                       # no flight number
        self.assertTrue(es[2]["manual"])
        self.assertEqual(es[2]["destination"], "HND")

    def test_permissions_hide_other_trips(self):
        es = flightlog.gather(self.store, self.fs, can_see=lambda slug: slug == self.b)
        self.assertEqual(len(es), 2)                                     # B's flight + the manual one
        self.assertEqual(es[0]["trip"]["slug"], self.b)
        es = flightlog.gather(self.store, self.fs, can_see=lambda slug: False)
        self.assertEqual([e["key"] for e in es], ["UAL9-2030-08-01"])   # tracked-from-trip hidden too

    def test_snapshot_route_wins(self):
        rec = self.fs.get("AAL101-2030-06-01")
        flights.apply_snapshot(rec, {"status": "diverted", "origin": "ORD", "destination": "MAN",
                                     "aircraft_type": "B772"}, "2030-06-01T20:00:00+00:00")
        self.fs.put(rec)
        e = flightlog.gather(self.store, self.fs)[0]
        self.assertEqual((e["destination"], e["status"], e["checks"]), ("MAN", "diverted", 1))

    def test_detail_of_an_untracked_flight_has_no_snapshot_sections(self):
        es = flightlog.gather(self.store, self.fs)
        d = flightlog.detail(es, self.fs, es[1]["key"])
        self.assertIsNone(d["flight"]["snapshot"])
        self.assertEqual(d["events"], [])
        self.assertNotIn("performance", d)                               # the on-time panel is gone
        self.assertIsNone(d["aircraft_name"])
        self.assertTrue(d["path"])                                       # both ends known: a route line
        self.assertEqual(sorted(d["airports"]), ["LHR", "ORD"])
        self.assertIsNone(flightlog.detail(es, self.fs, "nope"))

    def test_detail_of_a_tracked_flight(self):
        rec = self.fs.get("AAL101-2030-06-01")
        flights.apply_snapshot(rec, {"status": "scheduled", "departure_gate": "K1",
                                     "aircraft_type": "B789", "inbound_origin": "DFW"}, "2030-05-31T10:00:00+00:00")
        flights.apply_snapshot(rec, {"status": "scheduled", "departure_gate": "K9",
                                     "aircraft_type": "B789", "inbound_origin": "DFW"}, "2030-05-31T11:00:00+00:00")
        self.fs.put(rec)
        es = flightlog.gather(self.store, self.fs)
        d = flightlog.detail(es, self.fs, "AAL101-2030-06-01")
        self.assertEqual(d["flight"]["snapshot"]["departure_gate"], "K9")
        self.assertIn({"at": "2030-05-31T11:00:00+00:00", "field": "departure_gate", "from": "K1", "to": "K9"}, d["events"])
        self.assertEqual(d["aircraft_name"], "Boeing 787-9")
        self.assertIn("DFW", d["airports"])                              # the inbound's city resolves
        self.assertNotIn("performance", d)
        self.assertFalse(hasattr(flightlog, "performance"))


class SharedLookupRuleTests(unittest.TestCase):
    """This subtab is a presentation layer: no provider, no network, no
    polling, no counter, and its one refresh goes through the shared path."""

    def test_no_network_code_in_the_log(self):
        src = read(PKG, "flightlog.py")
        for banned in ("import urllib", "http.client", "import socket", "aeroapi.flightaware",
                       "FlightAwareProvider(", "refresh_record(", "watch(", "bump_usage(", "http_get"):
            self.assertNotIn(banned, src, banned)
        self.assertEqual(re.findall(r"^(?:from|import) .*$", src, re.M),
                         ["import datetime as _dt", "import math", "import re",
                          "from . import airports, flights"])

    def test_view_uses_the_shared_refresh_and_no_provider(self):
        js = read(JS, "flightsclaude.js") + read(JS, "flightsclaudelogic.js")
        self.assertNotIn("aeroapi", js.lower())
        self.assertNotIn("flightaware.com", js.lower())
        self.assertIn("api('POST', '/flights/' + encodeURIComponent(e.tracked_id) + '/refresh')", js)
        # The five writes: refresh, adding a flight by hand, flights ZIP
        # import, updating per-traveler seats/groups, and the flight's
        # confirmation code.
        self.assertIn("api('POST', '/flights', payload)", js)
        self.assertIn("api('POST', '/flights/import', file)", js)
        self.assertIn("api('POST', '/flights/' + encodeURIComponent(e.tracked_id) + '/travelers', nextList)", js)
        self.assertIn("api('POST', '/flights/' + encodeURIComponent(e.tracked_id) + '/confirmation', { confirmation: code })", js)
        self.assertEqual(js.count("api('POST'"), 5)
        self.assertIn("api('GET', '/flightlog')", js)
        # Upcoming / Previous: a two-button switch over the globe (owner, Dec 4;
        # it replaced the earlier dropdown), its state in aria-pressed.
        self.assertIn("'aria-label': 'Which flights'", js)
        self.assertIn("'aria-pressed': String(w === which)", js)
        self.assertNotIn("innerHTML", js)
        self.assertNotIn("setHTML(", js)                                 # popups are built with el()

    def test_route_and_scheduler_untouched(self):
        main = read(JS, "main.js")
        # loaded on demand (perf pass, Dec 4)
        self.assertIn("flights: () => import('./flightsclaude.js')", main)
        self.assertIn("mod.showFlightsClaude(sub)", main)
        self.assertIn("mods.flights.teardownFlightsClaude()", main)
        self.assertNotIn("from './flights.js'", main)
        server = read(PKG, "server.py")
        self.assertEqual(server.count("scheduler.Job(\"flight"), 1)      # still exactly one flight job


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.data_dir = tempfile.mkdtemp()
        env = {"DATA_DIR": self.data_dir, "PORT": "0", "HOST": "127.0.0.1", "WANDERLOST_SCHEDULER": "off", "WANDERLOST_AUTO_COVER": "off",
               "WANDERLOST_FLIGHTAWARE_KEY": "test-key-never-used",
               "WANDERLOST_INITIAL_SETUP": "on"}  # fresh dir, local setup (open) mode: audit M2
        self.httpd = make_server(Config(env))
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()
        # Any attempt to reach a flight provider fails the test.
        self.net = mock.patch.object(flights, "http_get_json",
                                     side_effect=AssertionError("flightlog must not look anything up"))
        self.net.start()

    def tearDown(self):
        self.net.stop()
        self.httpd.shutdown()
        self.httpd.server_close()
        shutil.rmtree(self.data_dir, ignore_errors=True)

    def req(self, method, path, body=None):
        h = {"X-Wanderlost": "1"}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request(method, path, body=data, headers=h)
        r = conn.getresponse()
        payload = r.read()
        conn.close()
        return r.status, json.loads(payload or b"null")

    def test_empty(self):
        status, data = self.req("GET", "/api/flightlog")
        self.assertEqual(status, 200)
        self.assertTrue(data["configured"])
        self.assertEqual(data["flights"], [])
        self.assertEqual(data["stats"]["flights"], 0)
        self.assertRegex(data["today"], r"^\d{4}-\d{2}-\d{2}$")

    def test_list_detail_and_read_only(self):
        status, trip = self.req("POST", "/api/trips", {"name": "Fixture trip"})
        slug = trip["slug"]
        for f in ({"airline": "AA", "flight_number": "101", "from_airport": "ORD", "depart": "2030-06-01T14:00",
                   "to_airport": "LHR", "arrive": "2030-06-02T05:30"},
                  {"airline": "", "flight_number": "", "from_airport": "LHR", "depart": "2030-06-09T10:00",
                   "to_airport": "ORD", "arrive": "2030-06-09T13:00"}):
            status, _ = self.req("POST", "/api/trips/%s/flights" % slug, f)
            self.assertEqual(status, 201)
        status, data = self.req("GET", "/api/flightlog")
        self.assertEqual(status, 200)
        self.assertEqual(len(data["flights"]), 2)
        self.assertEqual(data["stats"]["flights"], 2)
        self.assertEqual(data["stats"]["miles"], round(2 * airports.distance_miles("ORD", "LHR")))
        self.assertEqual(sorted(data["airports"]), ["LHR", "ORD"])
        self.assertEqual(data["airports"]["ORD"]["tz"], "America/Chicago")
        # The tracked one shares the other subtab's record.
        status, other = self.req("GET", "/api/flights")
        self.assertEqual([f["id"] for f in other["flights"]], [data["flights"][0]["tracked_id"]])
        for e in data["flights"]:
            status, d = self.req("GET", "/api/flightlog/" + e["key"])
            self.assertEqual(status, 200)
            self.assertIsNone(d["flight"]["snapshot"])
            self.assertNotIn("performance", d)
            self.assertEqual(len(d["path"]), 65)
        status, _ = self.req("GET", "/api/flightlog/AAL999-2030-01-01")
        self.assertEqual(status, 404)
        status, _ = self.req("POST", "/api/flightlog", {})
        self.assertEqual(status, 405)
        status, _ = self.req("DELETE", "/api/flightlog/" + data["flights"][0]["key"])
        self.assertEqual(status, 405)


@unittest.skipUnless(GJS, "gjs (a JavaScript runtime) is not installed")
class LogicTests(unittest.TestCase):
    def run_logic(self, body):
        src = "import * as F from 'file://%s/flightsclaudelogic.js';\n%s" % (JS, body)
        fd, path = tempfile.mkstemp(suffix=".js")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(src)
            r = subprocess.run([GJS, "-m", path], capture_output=True, text=True, timeout=30)
        finally:
            os.unlink(path)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout.strip())

    def test_chips_delays_and_labels(self):
        out = self.run_logic("""
const s = (o) => ({ snapshot: Object.assign({ scheduled_departure: '2030-01-01T10:00:00Z', scheduled_arrival: '2030-01-01T12:00:00Z' }, o) });
print(JSON.stringify({
  none: F.statusChip({ snapshot: null }),
  ontime: F.statusChip(s({ status: 'scheduled', estimated_departure: '2030-01-01T10:10:00Z' })),
  delayed: F.statusChip(s({ status: 'scheduled', estimated_departure: '2030-01-01T11:05:00Z' })),
  late: F.statusChip(s({ status: 'arrived', actual_arrival: '2030-01-01T12:30:00Z' })),
  early: F.statusChip(s({ status: 'arrived', actual_arrival: '2030-01-01T11:40:00Z' })),
  air: F.statusChip(s({ status: 'enroute' })),
  cx: F.statusChip(s({ status: 'cancelled' })),
  d: [F.delayText(25), F.delayText(-8), F.delayText(0), F.delayText(null), F.fmtMinutes(425)],
  labels: [F.flightLabel({ airline: 'AA', flight_number: '101' }),
           F.flightLabel({ airline: 'Example Air', flight_number: 'EX 101' }),
           F.flightLabel({ airline: 'Example Air', flight_number: '101' }),
           F.flightLabel({ airline: '', flight_number: '', ident: 'AAL1' })],
}));""")
        self.assertIsNone(out["none"])
        self.assertEqual(out["ontime"], {"label": "On time", "tone": "ok"})
        self.assertEqual(out["delayed"], {"label": "Delayed 1h 05m", "tone": "warn"})
        self.assertEqual(out["late"]["tone"], "warn")
        self.assertEqual(out["early"]["label"], "Landed early")
        self.assertEqual(out["air"]["tone"], "live")
        self.assertEqual(out["cx"]["tone"], "bad")
        self.assertEqual(out["d"], ["+25m", "8m early", "on time", "", "7h 05m"])
        self.assertEqual(out["labels"], ["AA 101", "EX 101", "Example Air 101", "AAL1"])

    def test_split_times_and_years(self):
        out = self.run_logic("""
const L = [
  { key: 'a', date: '2030-06-20', status: null }, { key: 'b', date: '2030-06-15', status: 'arrived' },
  { key: 'c', date: '2029-01-02', status: null }, { key: 'd', date: null, status: null },
  { key: 'e', date: '2030-06-15', status: 'enroute' }, { key: 'f', date: '2030-03-01', status: null }];
const sp = F.splitFlights(L, '2030-06-15');
const tz = (c) => ({ ORD: 'America/Chicago', LHR: 'Europe/London' })[c];
print(JSON.stringify({
  up: sp.upcoming.map((e) => e.key), past: sp.past.map((e) => e.key),
  years: F.byYear(sp.past).map((g) => g.year + ':' + g.flights.length),
  booked: F.bookedParts('2030-06-01T14:05'), dateOnly: F.bookedParts('2030-06-01'),
  live: F.rowTimes({ origin: 'ORD', destination: 'LHR', snapshot: {
    scheduled_departure: '2030-06-01T19:00:00Z', scheduled_arrival: '2030-06-02T07:30:00Z' } }, tz),
  asBooked: F.rowTimes({ depart_local: '2030-06-01T14:00', arrive_local: '2030-06-02T05:30', snapshot: null }, tz),
}));""")
        self.assertEqual(out["up"], ["e", "a", "d"])
        self.assertEqual(out["past"], ["b", "f", "c"])
        self.assertEqual(out["years"], ["2030:2", "2029:1"])
        self.assertEqual(out["booked"], {"date": "2030-06-01", "time": "2:05 PM"})
        self.assertEqual(out["dateOnly"], {"date": "2030-06-01", "time": None})
        self.assertEqual(out["live"]["dep"], {"date": "2030-06-01", "time": "2:00 PM"})   # Chicago clock
        self.assertEqual(out["live"]["arr"], {"date": "2030-06-02", "time": "8:30 AM"})   # London clock
        self.assertTrue(out["live"]["live"])
        self.assertEqual(out["live"]["shift"], 1)
        self.assertFalse(out["asBooked"]["live"])
        self.assertEqual(out["asBooked"]["arr"]["time"], "5:30 AM")

    def test_cards_progress_timeline_stats_and_traveler_permissions(self):
        out = self.run_logic("""
const tz = (c) => ({ ORD: 'America/Chicago', LHR: 'Europe/London' })[c];
const base = {
  key: 'AAL101-2030-06-01', tracked_id: 'AAL101-2030-06-01', origin: 'ORD', destination: 'LHR',
  miles: 3941, minutes: 480, is_owner: false,
  snapshot: {
    status: 'enroute',
    scheduled_departure: '2030-06-01T14:00:00Z',
    actual_departure: '2030-06-01T14:00:00Z',
    scheduled_arrival: '2030-06-01T22:00:00Z',
    estimated_arrival: '2030-06-01T22:00:00Z',
    altitude: 36000, groundspeed: 485, tail: 'N100EX',
  },
};
const nowMid = Date.parse('2030-06-01T18:00:00Z');
const delayed = Object.assign({}, base, {
  snapshot: {
    status: 'scheduled',
    scheduled_departure: '2030-06-01T14:00:00Z',
    estimated_departure: '2030-06-01T14:45:00Z',
    scheduled_arrival: '2030-06-01T22:00:00Z',
  },
});
const noTele = Object.assign({}, base, { snapshot: { status: 'scheduled', scheduled_departure: '2030-06-01T14:00:00Z' } });
print(JSON.stringify({
  progMid: F.flightProgress(base, nowMid, tz),
  progDone: F.flightProgress(Object.assign({}, base, { snapshot: { status: 'arrived', actual_arrival: '2030-06-01T22:00:00Z' } }), nowMid, tz),
  progSched: F.flightProgress(delayed, Date.parse('2030-06-01T10:00:00Z'), tz),
  stLive: F.cardStatusInfo(base, nowMid, tz, '2030-06-01'),
  stDelay: F.cardStatusInfo(delayed, Date.parse('2030-06-01T10:00:00Z'), tz, '2030-06-01'),
  stBoard: F.cardStatusInfo(noTele, Date.parse('2030-06-01T13:30:00Z'), tz, '2030-06-01'),
  phases: F.flightPhaseStates(base, nowMid, tz).map((p) => [p.label, p.state]),
  statsTele: F.flightStatTiles(base, nowMid, tz, '2030-06-01').map((t) => [t.key, t.value]),
  statsNoTele: F.flightStatTiles(noTele, Date.parse('2030-06-01T10:00:00Z'), tz, '2030-06-01').map((t) => t.key),
  editViewerOwn: F.canEditTraveler(base, { user: 'u-grace' }, 'u-grace'),
  editViewerOther: F.canEditTraveler(base, { user: 'u-ada' }, 'u-grace'),
  editOwnerOther: F.canEditTraveler(Object.assign({}, base, { is_owner: true }), { user: 'u-grace' }, 'u-ada'),
  editUntracked: F.canEditTraveler({ tracked_id: null, is_owner: true }, { user: 'u-ada' }, 'u-ada'),
}));""")
        self.assertAlmostEqual(out["progMid"], 0.5, places=3)
        self.assertEqual(out["progDone"], 1)
        self.assertEqual(out["progSched"], 0)
        self.assertEqual(out["stLive"], {"label": "En route", "tone": "live"})
        self.assertEqual(out["stDelay"], {"label": "Delayed 45m", "tone": "warn"})
        self.assertEqual(out["stBoard"], {"label": "Boarding", "tone": "live"})
        self.assertEqual(out["phases"], [
            ["Scheduled", "done"], ["Boarding", "done"], ["Departed", "done"],
            ["En route", "active"], ["Landing", "pending"], ["Arrived", "pending"],
        ])
        self.assertEqual(dict(out["statsTele"])["elapsed"], "4h 00m / 4h 00m")
        self.assertEqual(dict(out["statsTele"])["telemetry"], "36,000 ft · 485 kt")
        self.assertNotIn("telemetry", out["statsNoTele"])
        self.assertTrue(out["editViewerOwn"])
        self.assertFalse(out["editViewerOther"])
        self.assertTrue(out["editOwnerOther"])
        self.assertFalse(out["editUntracked"])


class TravelerApiTests(unittest.TestCase):
    """Per-traveler seats/groups, shared-trip permissions, validation, legacy
    records without `travelers`, and HTML escaping (Ada = admin, Grace = second user)."""

    def setUp(self):
        from tests.test_accounts import AccountsBase
        self.base = AccountsBase("setUp")
        self.base.setUp()
        self.addCleanup(self.base.tearDown)
        b = self.base
        self.ada = b.bootstrap()
        self.ada_u = b.ok(self.ada, "GET", "/api/me")["user"]
        self.grace, self.grace_u = b.add_user(self.ada, "grace")
        self.nora, self.nora_u = b.add_user(self.ada, "fictional-nora")
        self.fs = flights.FlightStore(b.dir)
        trip = b.ok(self.ada, "POST", "/api/trips", {"name": "Ada & Grace Trip"}, 201)
        self.slug = trip["slug"]
        b.ok(self.ada, "POST", "/api/trips/%s/flights" % self.slug,
             {"airline": "AA", "flight_number": "101", "from_airport": "ORD",
              "depart": "2030-06-01T14:00", "to_airport": "LHR", "arrive": "2030-06-02T05:30"}, 201)
        b.ok(self.ada, "PUT", "/api/trips/%s/access" % self.slug,
             {"user_id": self.grace_u["id"], "role": "viewer"}, 200)
        # Register the trip flight via /api/flightlog
        b.ok(self.ada, "GET", "/api/flightlog")
        self.fid = "AAL101-2030-06-01"

    def _raw_record(self):
        with open(os.path.join(self.fs.dir, self.fid + ".json"), "rb") as f:
            return f.read()

    def test_owner_replaces_and_shared_viewer_sees_and_edits_only_own(self):
        b = self.base
        initial = [
            {"user": self.ada_u["id"], "name": "Ada", "seat": "4A", "group": "1"},
            {"user": self.grace_u["id"], "name": "Grace", "seat": "4B", "group": "1"},
        ]
        res = b.ok(self.ada, "POST", "/api/flights/%s/travelers" % self.fid, initial, 200)
        self.assertEqual(res["travelers"], initial)

        # Shared-trip viewer sees both travelers in /api/flights and /api/flightlog
        fl = b.ok(self.grace, "GET", "/api/flights")["flights"]
        self.assertEqual(fl[0]["travelers"], initial)
        log = b.ok(self.grace, "GET", "/api/flightlog")["flights"]
        self.assertEqual(log[0]["travelers"], initial)
        self.assertTrue(log[0]["shared_trip"])
        self.assertFalse(log[0]["is_owner"])
        det = b.ok(self.grace, "GET", "/api/flightlog/" + self.fid)
        self.assertEqual(det["flight"]["travelers"], initial)

        # Viewer edits ONLY her own entry -> 200
        grace_edit = [
            {"user": self.ada_u["id"], "name": "Ada", "seat": "4A", "group": "1"},
            {"user": self.grace_u["id"], "name": "Grace Two", "seat": "2C", "group": "2"},
        ]
        res2 = b.ok(self.grace, "POST", "/api/flights/%s/travelers" % self.fid, grace_edit, 200)
        self.assertEqual(res2["travelers"], grace_edit)

        # Viewer is refused editing the other traveler's entry -> 403, record unchanged
        before = self._raw_record()
        for bad in (
            [
                {"user": self.ada_u["id"], "name": "Ada", "seat": "99Z", "group": "1"},
                {"user": self.grace_u["id"], "name": "Grace Two", "seat": "2C", "group": "2"},
            ],
            [
                {"user": self.ada_u["id"], "name": "Ada", "seat": "4A", "group": "1"},
                {"user": self.grace_u["id"], "name": "Grace Two", "seat": "2C", "group": "2"},
                {"user": None, "name": "Extra", "seat": "3A", "group": ""},
            ],
            [
                {"user": self.grace_u["id"], "name": "Grace Two", "seat": "2C", "group": "2"},
            ],
            [
                {"user": self.ada_u["id"], "name": "Ada", "seat": "4A", "group": "1"},
                {"user": None, "name": "Grace Two", "seat": "2C", "group": "2"},
            ],
        ):
            s, _ = b.call(self.grace, "POST", "/api/flights/%s/travelers" % self.fid, bad)
            self.assertEqual(s, 403, bad)
            self.assertEqual(self._raw_record(), before)

    def test_non_viewer_gets_unknown_flight_response(self):
        b = self.base
        payload = [{"user": None, "name": "Nora", "seat": "1A", "group": "1"}]
        s_unknown, d_unknown = b.call(self.nora, "POST", "/api/flights/NOPE999-2030-01-01/travelers", payload)
        s_hidden, d_hidden = b.call(self.nora, "POST", "/api/flights/%s/travelers" % self.fid, payload)
        self.assertEqual((s_unknown, d_unknown), (404, {"error": "no such tracked flight"}))
        self.assertEqual((s_hidden, d_hidden), (s_unknown, d_unknown))

    def test_validation_caps_and_user_enforced(self):
        b = self.base
        before = self._raw_record()
        for bad in (
            {"not": "a list"},
            [{"user": None, "name": "A" * 81, "seat": "1A", "group": "1"}],
            [{"user": None, "name": "Ada", "seat": "123456789", "group": "1"}],
            [{"user": None, "name": "Ada", "seat": "1A", "group": "G" * 17}],
            [{"user": None, "name": 42, "seat": "1A", "group": "1"}],
            [{"user": None, "name": "Ada", "seat": None, "group": "1"}],
            [{"user": self.nora_u["id"], "name": "Nora", "seat": "1A", "group": "1"}],
            [{"user": "u-does-not-exist", "name": "Ghost", "seat": "1A", "group": "1"}],
        ):
            s, _ = b.call(self.ada, "POST", "/api/flights/%s/travelers" % self.fid, bad)
            self.assertEqual(s, 400, bad)
            self.assertEqual(self._raw_record(), before)

        # Trimming and null user succeed
        ok = [{"user": None, "name": "  Ada  ", "seat": " 12A ", "group": " Priority "}]
        res = b.ok(self.ada, "POST", "/api/flights/%s/travelers" % self.fid, ok, 200)
        self.assertEqual(res["travelers"], [{"user": None, "name": "Ada", "seat": "12A", "group": "Priority"}])

    def test_legacy_record_without_travelers_loads_without_rewrite(self):
        b = self.base
        legacy = {
            "id": "UAL5-2030-08-01", "ident": "UAL5", "airline": "UA", "flight_number": "5",
            "date": "2030-08-01", "origin": "ORD", "destination": "SFO",
            "trip": None, "manual": True, "created_at": "2030-01-01T00:00:00",
            "last_checked": None, "lookup_error": None, "lookup_note": None,
            "snapshot": {"status": "scheduled", "departure_gate": "B12", "aircraft_type": "B738"},
            "history": [], "events": [],
        }
        path = os.path.join(self.fs.dir, "UAL5-2030-08-01.json")
        raw = (json.dumps(legacy, indent=2) + "\n").encode("utf-8")
        with open(path, "wb") as f:
            f.write(raw)
        fl = b.ok(self.ada, "GET", "/api/flights")["flights"]
        row = next(r for r in fl if r["id"] == "UAL5-2030-08-01")
        self.assertEqual(row["travelers"], [])
        log = b.ok(self.ada, "GET", "/api/flightlog")["flights"]
        log_row = next(r for r in log if r["key"] == "UAL5-2030-08-01")
        self.assertEqual(log_row["travelers"], [])
        self.assertEqual(log_row["snapshot"]["departure_gate"], "B12")
        with open(path, "rb") as f:
            self.assertEqual(f.read(), raw)  # no migration / rewriting on read

    def test_traveler_html_payload_is_served_and_rendered_escaped(self):
        b = self.base
        xss_name = "<img src=x onerror=alert(1)>"
        xss_seat = "<b>1</b>"
        xss_group = "<b>grp</b>"
        payload = [{"user": self.grace_u["id"], "name": xss_name, "seat": xss_seat, "group": xss_group}]
        b.ok(self.ada, "POST", "/api/flights/%s/travelers" % self.fid, payload, 200)
        det = b.ok(self.grace, "GET", "/api/flightlog/" + self.fid)
        self.assertEqual(det["flight"]["travelers"][0]["name"], xss_name)
        js = read(JS, "flightsclaude.js")
        for unsafe in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "setHTML("):
            self.assertNotIn(unsafe, js)
        # Verify the UI renders traveler fields strictly via text nodes (el()), never as HTML.
        if GJS:
            src = """
const elems = [];
class FakeNode {}
globalThis.Node = FakeNode;
function mkNode(tag) {
  const n = new FakeNode();
  Object.assign(n, {
    tag, attrs: {}, children: [], style: {}, dataset: {}, classList: { toggle() {}, add() {}, remove() {} },
    setAttribute(k, v) { this.attrs[k] = v; },
    addEventListener() {},
    append(...xs) {
      for (const x of xs) {
        this.children.push(typeof x === 'string' ? { nodeType: 3, textContent: x } : x);
      }
    },
    replaceChildren(...xs) { this.children = []; this.append(...xs); },
    querySelectorAll() { return []; }, querySelector() { return null; },
  });
  return n;
}
globalThis.document = {
  createElement: mkNode, createElementNS: (_, t) => mkNode(t),
  addEventListener() {}, querySelector() { return null; },
};
import * as U from 'file://%s/util.js';
const node = U.el('span', { class: 'cf-bp-pax-name' }, %s);
print(JSON.stringify({ children: node.children }));
""" % (JS, json.dumps(xss_name))
            fd, path = tempfile.mkstemp(suffix=".js")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(src)
                r = subprocess.run([GJS, "-m", path], capture_output=True, text=True, timeout=30)
            finally:
                os.unlink(path)
            self.assertEqual(r.returncode, 0, r.stderr)
            parsed = json.loads(r.stdout.strip())
            self.assertEqual(parsed["children"], [{"nodeType": 3, "textContent": xss_name}])


class ConfirmationApiTests(unittest.TestCase):
    """The flight's booking confirmation code: POST /api/flights/<id>/confirmation
    (owner only), its place in the flight log payload, the trip entry's code as
    the fallback, and legacy records without the field (Ada = admin and trip
    owner, Grace = shared-trip viewer, Nora = no access)."""

    setUp = TravelerApiTests.setUp
    _raw_record = TravelerApiTests._raw_record

    def url(self, fid=None):
        return "/api/flights/%s/confirmation" % (fid or self.fid)

    def log_entry(self, cookie, key=None):
        return next((e for e in self.base.ok(cookie, "GET", "/api/flightlog")["flights"]
                     if e["key"] == (key or self.fid)), None)

    def test_new_records_start_without_a_code(self):
        self.assertEqual(flights.new_record("AAL1", "2030-01-01")["confirmation"], "")
        self.assertEqual(self.log_entry(self.ada)["confirmation"], "")

    def test_owner_sets_and_clears_the_code(self):
        b = self.base
        res = b.ok(self.ada, "POST", self.url(), {"confirmation": "  abc-123 "}, 200)
        self.assertEqual(res["confirmation"], "ABC-123")
        self.assertEqual(json.loads(self._raw_record())["confirmation"], "ABC-123")
        self.assertEqual(self.log_entry(self.ada)["confirmation"], "ABC-123")
        self.assertEqual(b.ok(self.ada, "GET", "/api/flightlog/" + self.fid)["flight"]["confirmation"], "ABC-123")
        res = b.ok(self.ada, "POST", self.url(), {"confirmation": ""}, 200)
        self.assertEqual(res["confirmation"], "")
        self.assertEqual(json.loads(self._raw_record())["confirmation"], "")
        self.assertEqual(self.log_entry(self.ada)["confirmation"], "")

    def test_shared_viewer_sees_the_code_but_may_not_change_it(self):
        b = self.base
        b.ok(self.ada, "POST", self.url(), {"confirmation": "QX7K2P"}, 200)
        before = self._raw_record()
        s, d = b.call(self.grace, "POST", self.url(), {"confirmation": "HIJACK"})
        self.assertEqual(s, 403, d)
        self.assertEqual(self._raw_record(), before)
        e = self.log_entry(self.grace)
        self.assertEqual(e["confirmation"], "QX7K2P")
        self.assertTrue(e["shared_trip"])
        self.assertFalse(e["is_owner"])

    def test_non_viewer_gets_unknown_flight_response(self):
        b = self.base
        s_unknown, d_unknown = b.call(self.nora, "POST", self.url("NOPE999-2030-01-01"), {"confirmation": "AB1"})
        s_hidden, d_hidden = b.call(self.nora, "POST", self.url(), {"confirmation": "AB1"})
        self.assertEqual((s_unknown, d_unknown), (404, {"error": "no such tracked flight"}))
        self.assertEqual((s_hidden, d_hidden), (s_unknown, d_unknown))

    def test_validation(self):
        b = self.base
        before = self._raw_record()
        for bad in ({"confirmation": "ABCDEFGHIJK"}, {"confirmation": "AB C1"}, {"confirmation": "AB_12"},
                    {"confirmation": "AB<1>"}, {"confirmation": "ÄB12"}, {"confirmation": 42},
                    {"confirmation": None}, {}, ["AB12"], "AB12"):
            s, _ = b.call(self.ada, "POST", self.url(), bad)
            self.assertEqual(s, 400, bad)
            self.assertEqual(self._raw_record(), before)
        res = b.ok(self.ada, "POST", self.url(), {"confirmation": "abcdefghij"}, 200)   # exactly 10
        self.assertEqual(res["confirmation"], "ABCDEFGHIJ")

    def test_trip_entry_code_is_the_fallback_and_the_record_code_wins(self):
        b = self.base
        b.ok(self.ada, "POST", "/api/trips/%s/flights" % self.slug,
             {"airline": "UA", "flight_number": "9", "from_airport": "LHR", "depart": "2030-06-10T09:00",
              "to_airport": "ORD", "arrive": "2030-06-10T12:00", "confirmation": "TRIP9Z"}, 201)
        fid = "UAL9-2030-06-10"
        self.assertEqual(self.log_entry(self.ada, fid)["confirmation"], "TRIP9Z")
        self.assertEqual(self.log_entry(self.grace, fid)["confirmation"], "TRIP9Z")
        self.assertEqual(json.loads(read(self.fs.dir, fid + ".json")).get("confirmation"), "")
        b.ok(self.ada, "POST", self.url(fid), {"confirmation": "OWN1"}, 200)
        self.assertEqual(self.log_entry(self.ada, fid)["confirmation"], "OWN1")

    def test_code_stays_with_the_trip_that_registered_the_record(self):
        b = self.base
        b.ok(self.ada, "POST", self.url(), {"confirmation": "QX7K2P"}, 200)
        # Nora books the same flight on her own trip: she sees the flight,
        # not Ada's booking code.
        trip = b.ok(self.nora, "POST", "/api/trips", {"name": "Nora Trip"}, 201)
        b.ok(self.nora, "POST", "/api/trips/%s/flights" % trip["slug"],
             {"airline": "AA", "flight_number": "101", "from_airport": "ORD",
              "depart": "2030-06-01T14:00", "to_airport": "LHR", "arrive": "2030-06-02T05:30"}, 201)
        e = self.log_entry(self.nora)
        self.assertIsNotNone(e)
        self.assertEqual(e["confirmation"], "")

    def test_legacy_record_without_confirmation_loads_and_renders(self):
        b = self.base
        legacy = {
            "id": "UAL5-2030-08-01", "ident": "UAL5", "airline": "UA", "flight_number": "5",
            "date": "2030-08-01", "origin": "ORD", "destination": "SFO",
            "trip": None, "manual": True, "created_at": "2030-01-01T00:00:00",
            "last_checked": None, "lookup_error": None, "lookup_note": None,
            "snapshot": None, "history": [], "events": [], "travelers": [],
        }
        path = os.path.join(self.fs.dir, "UAL5-2030-08-01.json")
        raw = (json.dumps(legacy, indent=2) + "\n").encode("utf-8")
        with open(path, "wb") as f:
            f.write(raw)
        row = next(r for r in b.ok(self.ada, "GET", "/api/flights")["flights"] if r["id"] == "UAL5-2030-08-01")
        self.assertEqual(row["confirmation"], "")
        self.assertEqual(self.log_entry(self.ada, "UAL5-2030-08-01")["confirmation"], "")
        self.assertEqual(b.ok(self.ada, "GET", "/api/flightlog/UAL5-2030-08-01")["flight"]["confirmation"], "")
        with open(path, "rb") as f:
            self.assertEqual(f.read(), raw)  # no migration / rewriting on read

    def test_archive_check_rejects_a_non_string_code(self):
        from wanderlost import archive
        rec = {"id": "UAL5-2030-08-01", "ident": "UAL5", "date": "2030-08-01"}
        enc = lambda r: json.dumps(r).encode("utf-8")
        self.assertIsNotNone(archive.check_flight_record(enc(rec), rec["id"]))
        self.assertIsNotNone(archive.check_flight_record(enc(dict(rec, confirmation="AB1")), rec["id"]))
        for bad in (42, ["AB1"], {"c": "AB1"}):
            self.assertIsNone(archive.check_flight_record(enc(dict(rec, confirmation=bad)), rec["id"]))


@unittest.skipUnless(GJS, "gjs (a JavaScript runtime) is not installed")
class TicketRailTests(unittest.TestCase):
    """The card's right-hand rail (flight cards pass 2): one ticket per
    traveler, the flight's confirmation row on each, a stub when there are
    no travelers. ticketRail() is the data the renderer draws."""

    run_logic = LogicTests.run_logic

    def test_shared_card_has_one_ticket_per_traveler_with_code_rows(self):
        out = self.run_logic("""
const e = { key: 'AAL101-2030-06-01', tracked_id: 'AAL101-2030-06-01', airline: 'AA', flight_number: '101',
  shared_trip: true, is_owner: false, confirmation: 'QX7K2P',
  travelers: [{ user: 'u-ada', name: 'Ada Lovelace', seat: '14A', group: '2' },
              { user: 'u-grace', name: 'Grace Hopper', seat: '14B', group: '2' }] };
const noCode = Object.assign({}, e, { confirmation: '' });
const r = F.ticketRail(e, 'u-grace');
const n = F.ticketRail(noCode, 'u-grace');
print(JSON.stringify({
  r, n,
  again: F.barcodeBars('QX7K2P'), other: F.barcodeBars('QX7K2Q'),
  stub: F.ticketRail({ tracked_id: 'x', airline: 'AA', flight_number: '1', confirmation: 'AB1', travelers: [],
    snapshot: { departure_gate: 'B12', departure_terminal: '3', aircraft_type: 'B738' } }, 'u-ada'),
  stubNoCode: F.ticketRail({ tracked_id: 'x', travelers: [], snapshot: null }, 'u-ada'),
  ownerCode: F.ticketRail(Object.assign({}, e, { is_owner: true }), 'u-ada').canEditCode,
  ini: [F.initials('Ada Lovelace'), F.initials('grace'), F.initials(''), F.initials('  Ada  B  King ')],
}));""")
        r, n = out["r"], out["n"]
        self.assertEqual(len(r["tickets"]), 2)
        self.assertEqual([(t["name"], t["seat"], t["group"]) for t in r["tickets"]],
                         [("Ada Lovelace", "14A", "2"), ("Grace Hopper", "14B", "2")])
        self.assertEqual([t["initials"] for t in r["tickets"]], ["AL", "GH"])
        self.assertEqual([t["editable"] for t in r["tickets"]], [False, True])   # Grace edits only her own
        self.assertTrue(all(0 <= t["colour"] < 8 for t in r["tickets"]))
        self.assertTrue(r["shared"])
        self.assertEqual(r["flight"], "AA 101")
        self.assertEqual(r["note"], "Both travelers’ seats — visible to everyone on the shared trip.")
        self.assertIsNone(r["stub"])
        self.assertFalse(r["canEditCode"])
        self.assertTrue(out["ownerCode"])
        # The code row: present (code and bars) with a code, absent without.
        self.assertEqual(r["confirmation"], "QX7K2P")
        self.assertGreater(len(r["bars"]), 10)
        for bar in r["bars"]:
            self.assertIn(bar["w"], (1, 2, 3, 4))
            self.assertIn(bar["g"], (1, 2, 3))
        self.assertEqual(out["again"], r["bars"])          # deterministic
        self.assertNotEqual(out["other"], r["bars"])       # derived from the code
        self.assertIsNone(n["confirmation"])
        self.assertEqual(n["bars"], [])
        self.assertEqual(len(n["tickets"]), 2)
        # No travelers: one stub with the gate/terminal/aircraft facts.
        self.assertEqual(out["stub"]["tickets"], [])
        self.assertEqual(out["stub"]["stub"], [["Terminal", "3"], ["Gate", "B12"], ["Aircraft", "B738"]])
        self.assertEqual(out["stub"]["confirmation"], "AB1")
        self.assertIsNone(out["stub"]["note"])
        self.assertEqual(out["stubNoCode"]["stub"], [])
        self.assertEqual(out["stubNoCode"]["bars"], [])
        self.assertEqual(out["ini"], ["AL", "G", "?", "AK"])

    def test_renderer_draws_the_rail_and_no_below_card_panel(self):
        js = read(JS, "flightsclaude.js")
        css = read(PKG, "static", "app.css")
        self.assertNotIn("passengerPanel", js)
        self.assertNotIn("cf-bp-pax", js)
        self.assertNotIn("cf-bp-pax", css)
        # The list card, the phone sheet and the detail view all use the rail.
        self.assertIn("passRail(e, { onChange }))", js)
        self.assertIn("passRail(e, { onChange: o.onTravelersChange, large: true })", js)
        self.assertEqual(js.count("passRail(e, {"), 3)
        # One ticket per traveler from ticketRail(); the stub only without any.
        self.assertIn("model.tickets.map((t) => ticket(model, t, travelers))", js)
        self.assertIn("[stubTicket(model)]", js)
        # The barcode is decorative: hidden from assistive tech, CSS bars only.
        self.assertIn("el('span', { class: 'cf-bc', 'aria-hidden': 'true' }", js)
        for rule in (".cf-bp-split { grid-template-columns: minmax(0, 1fr) 330px; }",
                     "border-left: 2px dashed var(--bp-line)", ".cf-rail-large .cf-bc { height: 52px;",
                     ".cf-bc { display: flex; align-items: stretch; height: 30px;", ".cf-tk-seat-val {",
                     "@container (max-width: 640px) {\n  .cf-bc { height: 26px; }"):
            self.assertIn(rule, css)
        self.assertIn("font-size: 26px", css[css.index(".cf-tk-seat-val {"):][:200])



class DetailPass3Tests(unittest.TestCase):
    """The detail view, Dec 9: panels that keep their text inside, no
    on-time panel, and removal only at the bottom of the detail page."""

    @classmethod
    def setUpClass(cls):
        cls.js = read(JS, "flightsclaude.js")
        cls.css = read(PKG, "static", "app.css")

    def fn(self, name):
        body = self.js[self.js.index("function " + name + "("):]
        return body[:body.index("\n}\n")]

    def test_list_card_has_no_removal_affordance(self):
        row = self.fn("flightRow")
        for gone in ("remove", "Remove", "DELETE", "confirm("):
            self.assertNotIn(gone, row)
        self.assertIn("el('div', { class: 'cf-bp-main' }, pick, open),", row)
        self.assertNotRegex(self.js, r"onRemove\b")
        self.assertNotIn("cf-bp-remove", self.js + self.css)

    def test_removal_sits_once_at_the_bottom_of_the_detail(self):
        rb = self.fn("removeBlock")
        self.assertIn("if (e.can_remove && e.tracked_id)", rb)
        self.assertIn("api('DELETE', '/flights/' + encodeURIComponent(e.tracked_id))", rb)
        self.assertIn("if (!confirm('Remove", rb)                       # the existing confirmation
        self.assertIn("if (e.remove_note) return", rb)                  # a trip flight: the guidance instead
        self.assertIn("el('p', { class: 'muted small cf-detail-remove-note' }, e.remove_note)", rb)
        self.assertEqual(self.js.count(", removeBlock(e, o)"), 1)              # one call site
        # The last child of the page wrapper, after the grid of panels.
        self.assertIn("el('div', { class: 'cf-detail-wrap' }, topbar, grid, removeBlock(e, o));", self.js)
        self.assertIn("onRemoved: (k) => { closeDetailInPlace(); removeFlight(k); },", self.js)

    def test_on_time_panel_is_gone(self):
        for gone in ("performanceBlock", "perfLines", "On-time", "on_time", "d.performance", "cf-perf", "cf-big"):
            self.assertNotIn(gone, self.js + self.css)
        self.assertFalse(hasattr(flightlog, "performance"))
        self.assertFalse(hasattr(flightlog, "LATE_MINUTES"))
        self.assertIn("el('div', { class: 'cf-panels' }, aircraftBlock(d, ap), eventsBlock(d, ap)));", self.js)

    def test_detail_panels_beat_the_generic_card_rule(self):
        # .card (display: flex, a row) is later in the file at equal
        # specificity: the panels must be selected with two classes.
        card = self.css.index(".card { display: flex;")
        self.assertIn(".card.cf-panel { display: block; min-width: 0; overflow-wrap: anywhere; }", self.css)
        self.assertIn(".card.cf-side { display: grid; grid-template-columns: minmax(0, 1fr);", self.css)
        self.assertNotRegex(self.css, r"(?m)^\.cf-(panel|side) \{")    # no single-class rule left to lose
        self.assertGreater(card, 0)
        for rule in (".cf-sides { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(260px, 100%), 1fr));",
                     ".cf-panels { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(260px, 100%), 1fr));",
                     ".cf-stat-tiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(150px, 100%), 1fr));",
                     ".cf-stat-tile { display: grid; gap: 2px; min-width: 0; overflow-wrap: anywhere;",
                     ".cf-fact { display: grid; gap: 0; margin-bottom: 6px; min-width: 0; max-width: 100%; }",
                     "@media (max-width: 900px) {\n  .cf-detail-grid { grid-template-columns: minmax(0, 1fr); }\n}"):
            self.assertIn(rule, self.css)
        # Every panel the detail builds from .card carries cf-panel or cf-side.
        for cls in re.findall(r"class: '(card[^']*)'", self.js):
            self.assertTrue("cf-panel" in cls or "cf-side" in cls, cls)


if __name__ == "__main__":
    unittest.main()
