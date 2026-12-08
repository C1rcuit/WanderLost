"""Flights E2, Claude's subtab: the airport reference table, the flight
log (gathering trips + the shared tracked store), the stats maths
(mileage, per-year, top planes, favourite destinations), on-time figures
from our own history only, the detail view's missing-data behaviour, the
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


class PerformanceTests(unittest.TestCase):
    def test_no_history(self):
        p = flightlog.performance([entry("EXA1-2030-01-01", "2030-01-01", "ORD", "LHR")])
        self.assertEqual(p["tracked"], 0)
        self.assertNotIn("on_time_pct", p)

    def test_no_percentage_without_a_completed_instance(self):
        p = flightlog.performance([entry("EXA1-2030-07-01", "2030-07-01", "ORD", "LHR",
                                         snapshot=snap(status="scheduled"))])
        self.assertEqual((p["tracked"], p["completed"]), (1, 0))
        self.assertNotIn("on_time_pct", p)

    def test_figures_from_tracked_instances(self):
        es = [
            entry("EXA1-2030-01-01", "2030-01-01", "ORD", "LHR", snapshot=snap(
                ad="2030-01-10T14:05:00Z", aa="2030-01-10T16:10:00Z")),          # +10 arr: on time
            entry("EXA1-2030-01-02", "2030-01-02", "ORD", "LHR", snapshot=snap(
                ad="2030-01-10T14:50:00Z", aa="2030-01-10T16:45:00Z")),          # +45: late
            entry("EXA1-2030-01-03", "2030-01-03", "ORD", "LHR", snapshot=snap(
                ad="2030-01-10T13:58:00Z", aa="2030-01-10T15:50:00Z")),          # -10: on time
            entry("EXA1-2030-01-04", "2030-01-04", "ORD", "LHR", status="cancelled"),
            entry("EXA1-2030-01-05", "2030-01-05", "ORD", "LHR"),                # never tracked
        ]
        p = flightlog.performance(es)
        self.assertEqual((p["tracked"], p["completed"], p["cancelled"]), (4, 3, 1))
        self.assertEqual((p["on_time"], p["on_time_pct"]), (2, 67))
        self.assertEqual(p["avg_arrival_delay"], 15)
        self.assertEqual(p["worst_arrival_delay"], 45)
        self.assertEqual(p["median_departure_delay"], 5)
        self.assertEqual(p["instances"][0]["date"], "2030-01-04")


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
        self.assertEqual(d["performance"]["flight"]["tracked"], 0)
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
        self.assertEqual(d["performance"]["flight"]["tracked"], 1)
        self.assertEqual(d["performance"]["flight"]["completed"], 0)


class SharedLookupRuleTests(unittest.TestCase):
    """This subtab is a presentation layer: no provider, no network, no
    polling, no counter, and its one refresh goes through the shared path."""

    def test_no_network_code_in_the_log(self):
        src = read(PKG, "flightlog.py")
        for banned in ("import urllib", "http.client", "import socket", "aeroapi.flightaware",
                       "FlightAwareProvider(", "refresh_record(", "watch(", "bump_usage(", "http_get"):
            self.assertNotIn(banned, src, banned)
        self.assertEqual(re.findall(r"^(?:from|import) .*$", src, re.M),
                         ["import datetime as _dt", "import math", "import re", "import statistics",
                          "from . import airports, flights"])

    def test_view_uses_the_shared_refresh_and_no_provider(self):
        js = read(JS, "flightsclaude.js") + read(JS, "flightsclaudelogic.js")
        self.assertNotIn("aeroapi", js.lower())
        self.assertNotIn("flightaware.com", js.lower())
        self.assertIn("api('POST', '/flights/' + encodeURIComponent(e.tracked_id) + '/refresh')", js)
        # The three writes: that refresh, adding a flight by hand (which
        # spends lookups only through the server's shared path), and the
        # flights ZIP import (2026-12-04; it makes no lookups at all).
        self.assertIn("api('POST', '/flights', payload)", js)
        self.assertIn("api('POST', '/flights/import', file)", js)
        self.assertEqual(js.count("api('POST'"), 3)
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
            self.assertEqual(d["performance"]["flight"]["tracked"], 0)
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


if __name__ == "__main__":
    unittest.main()
