"""Flights E1: the AeroAPI adapter against
recorded fixtures, snapshot diffing, the adaptive cadence, the daily
cost rail, auto-registration from trips, dormancy without a key, and
the /api/flights surface. No live network anywhere."""
import datetime as dt
import http.client
import json
import os
import tempfile
import threading
import unittest

os.environ.setdefault("WANDERLOST_QUIET", "1")

from wanderlost import flights  # noqa: E402
from wanderlost.store import Store  # noqa: E402
from wanderlost.server import Config, make_server  # noqa: E402

UTC = dt.timezone.utc
NOW = dt.datetime(2030, 6, 1, 10, 0, tzinfo=UTC)


def aero_fixture(**over):
    f = {
        "ident": "AAL101", "fa_flight_id": "AAL101-1900000000-fa",
        "status": "Scheduled",
        "origin": {"code_iata": "ORD", "code": "KORD"},
        "destination": {"code_iata": "LHR", "code": "EGLL"},
        "scheduled_out": "2030-06-01T14:00:00Z", "estimated_out": "2030-06-01T14:00:00Z",
        "actual_out": None,
        "scheduled_in": "2030-06-02T05:30:00Z", "estimated_in": "2030-06-02T05:30:00Z",
        "actual_in": None,
        "gate_origin": "K19", "terminal_origin": "3",
        "gate_destination": None, "terminal_destination": "3",
        "baggage_claim": None, "aircraft_type": "B789", "registration": "N820AA",
        "inbound_fa_flight_id": "AAL100-1900000000-fa", "codeshares": [],
    }
    f.update(over)
    return f


class StubTransport:
    """http_get stand-in: routes by URL substring, records every call."""

    def __init__(self, routes):
        self.routes = routes  # list of (substring, (status, payload) or Exception)
        self.calls = []

    def __call__(self, url, headers):
        self.calls.append(url)
        for needle, result in self.routes:
            if needle in url:
                if isinstance(result, Exception):
                    raise result
                return result
        return 404, None


class IdentTests(unittest.TestCase):
    def test_build_ident(self):
        self.assertEqual(flights.build_ident("AA", "110"), "AAL110")
        self.assertEqual(flights.build_ident("Volotea", "7142"), "VOE7142")
        self.assertEqual(flights.build_ident("easyJet", " 3701 "), "EZY3701")
        self.assertEqual(flights.build_ident("Example Air (fictional)", "EX 101"), "EX101")
        self.assertIsNone(flights.build_ident("AA", ""))
        self.assertIsNone(flights.build_ident("", ""))
        self.assertIsNone(flights.build_ident("Mystery Air", "12"))


class AdapterTests(unittest.TestCase):
    def provider(self, transport):
        return flights.FlightAwareProvider("test-key", http_get=transport)

    def test_maps_a_scheduled_flight(self):
        t = StubTransport([("/flights/AAL101?", (200, {"flights": [aero_fixture()]}))])
        kind, snap = self.provider(t).lookup("AAL101", "2030-06-01", now=dt.datetime(2030, 6, 1, 12, 0, tzinfo=dt.timezone.utc))
        self.assertEqual(kind, "ok")
        self.assertEqual(snap["status"], "scheduled")
        self.assertEqual(snap["origin"], "ORD")
        self.assertEqual(snap["destination"], "LHR")
        self.assertEqual(snap["departure_gate"], "K19")
        self.assertEqual(snap["tail"], "N820AA")
        self.assertEqual(snap["inbound_fa_flight_id"], "AAL100-1900000000-fa")
        self.assertIsNone(snap["codeshare_of"])

    def test_delayed_enroute_arrived_cancelled_diverted(self):
        cases = [
            ({"status": "En Route / Delayed", "actual_out": "2030-06-01T14:40:00Z",
              "estimated_in": "2030-06-02T06:20:00Z"}, "enroute"),
            ({"status": "Arrived / Gate Arrival", "actual_out": "2030-06-01T14:05:00Z",
              "actual_in": "2030-06-02T05:44:00Z"}, "arrived"),
            ({"status": "Cancelled"}, "cancelled"),
            ({"status": "Diverted"}, "diverted"),
        ]
        for over, want in cases:
            t = StubTransport([("/flights/AAL101?", (200, {"flights": [aero_fixture(**over)]}))])
            kind, snap = self.provider(t).lookup("AAL101", "2030-06-01", now=dt.datetime(2030, 6, 1, 12, 0, tzinfo=dt.timezone.utc))
            self.assertEqual((kind, snap["status"]), ("ok", want), over)

    def test_codeshare_resolves_to_the_operator(self):
        f = aero_fixture(ident="DLH717", codeshares=["UAL8820"])
        t = StubTransport([("/flights/UAL8820?", (200, {"flights": [f]}))])
        kind, snap = self.provider(t).lookup("UAL8820", "2030-06-01", now=dt.datetime(2030, 6, 1, 12, 0, tzinfo=dt.timezone.utc))
        self.assertEqual(kind, "ok")
        self.assertEqual(snap["codeshare_of"], "DLH717")

    def test_picks_the_instance_for_the_date(self):
        other_day = aero_fixture(scheduled_out="2030-06-03T14:00:00Z",
                                  estimated_out="2030-06-03T14:00:00Z", gate_origin="B7")
        t = StubTransport([("/flights/AAL101?", (200, {"flights": [other_day, aero_fixture()]}))])
        kind, snap = self.provider(t).lookup("AAL101", "2030-06-01", now=dt.datetime(2030, 6, 1, 12, 0, tzinfo=dt.timezone.utc))
        self.assertEqual(snap["departure_gate"], "K19")

    def test_typed_errors_never_raise(self):
        for result, want in [((404, None), "not_found"), ((200, {"flights": []}), "not_found"),
                             ((401, None), "error"), ((429, None), "error"),
                             (OSError("boom"), "error")]:
            t = StubTransport([("/flights/AAL101?", result)])
            kind, msg = self.provider(t).lookup("AAL101", "2030-06-01", now=dt.datetime(2030, 6, 1, 12, 0, tzinfo=dt.timezone.utc))
            self.assertEqual(kind, want, result)
            self.assertTrue(msg)


class DiffTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.fs = flights.FlightStore(self.dir)
        self.rec = flights.new_record("AAL101", "2030-06-01", now=NOW.isoformat())
        self.fs.put(self.rec)

    def snap(self, **over):
        s = {k: None for k in flights.MATERIAL_FIELDS}
        s.update({"status": "scheduled", "origin": "ORD", "destination": "LHR",
                  "fa_flight_id": "x", "inbound_fa_flight_id": None})
        s.update(over)
        return s

    def test_first_snapshot_records_history_and_events(self):
        events = flights.apply_snapshot(self.rec, self.snap(), NOW.isoformat())
        self.assertEqual(len(self.rec["history"]), 1)
        self.assertTrue(any(e["field"] == "status" for e in events))

    def test_no_change_no_new_snapshot(self):
        flights.apply_snapshot(self.rec, self.snap(), NOW.isoformat())
        later = (NOW + dt.timedelta(minutes=30)).isoformat()
        events = flights.apply_snapshot(self.rec, self.snap(), later)
        self.assertEqual(events, [])
        self.assertEqual(len(self.rec["history"]), 1)
        self.assertEqual(self.rec["last_checked"], later)

    def test_gate_change_is_an_event(self):
        flights.apply_snapshot(self.rec, self.snap(departure_gate="K19"), NOW.isoformat())
        events = flights.apply_snapshot(self.rec, self.snap(departure_gate="K21"),
                                        (NOW + dt.timedelta(hours=1)).isoformat())
        self.assertEqual([(e["field"], e["from"], e["to"]) for e in events],
                         [("departure_gate", "K19", "K21")])


class CadenceTests(unittest.TestCase):
    def rec(self, **kw):
        r = flights.new_record("AAL101", "2030-06-01")
        r.update(kw)
        return r

    def test_intervals_by_window(self):
        dep = "2030-06-01T14:00:00Z"
        snap = {"status": "scheduled", "scheduled_departure": dep}
        far = dt.datetime(2030, 5, 29, 10, 0, tzinfo=UTC)     # >48h out
        mid = dt.datetime(2030, 5, 31, 20, 0, tzinfo=UTC)      # ~18h out
        near = dt.datetime(2030, 6, 1, 8, 0, tzinfo=UTC)       # 6h out
        r = self.rec(snapshot=snap)
        self.assertEqual(flights.poll_interval(r, far), 6 * 3600)
        self.assertEqual(flights.poll_interval(r, mid), 30 * 60)
        self.assertEqual(flights.poll_interval(r, near), 5 * 60)

    def test_terminal_states_stop_polling(self):
        for st in ("arrived", "cancelled"):
            r = self.rec(snapshot={"status": st, "scheduled_departure": "2030-06-01T14:00:00Z"})
            self.assertIsNone(flights.poll_interval(r, NOW))
            self.assertFalse(flights.is_due(r, NOW))

    def test_due_uses_last_checked(self):
        r = self.rec()
        self.assertTrue(flights.is_due(r, NOW))                # never checked
        r["last_checked"] = NOW.isoformat()
        self.assertFalse(flights.is_due(r, NOW))               # just checked (date-based dep: midday)
        old = (NOW - dt.timedelta(hours=7)).isoformat()
        r["last_checked"] = old
        self.assertTrue(flights.is_due(r, NOW))


class UsageTests(unittest.TestCase):
    def test_counter_rolls_over_and_caps(self):
        fs = flights.FlightStore(tempfile.mkdtemp())
        self.assertEqual(fs.usage("2030-06-01")["count"], 0)
        fs.bump_usage("2030-06-01", 3)
        self.assertEqual(fs.usage("2030-06-01")["count"], 3)
        self.assertEqual(fs.usage("2030-06-02")["count"], 0)   # a new day starts clean

    def test_monthly_counter_spans_days_and_resets_monthly(self):
        fs = flights.FlightStore(tempfile.mkdtemp())
        fs.bump_usage("2030-06-01", 3)
        fs.bump_usage("2030-06-15", 2)
        u = fs.usage("2030-06-20")
        self.assertEqual(u["count"], 0)          # today has none yet
        self.assertEqual(u["month_count"], 5)    # but the month remembers
        u = fs.usage("2030-07-01")
        self.assertEqual(u["month_count"], 0)    # a new month starts clean


class SyncTests(unittest.TestCase):
    def test_auto_registration_and_no_duplicates(self):
        data_dir = tempfile.mkdtemp()
        store = Store(data_dir)
        trip = store.create_trip({"name": "Fixture trip"})
        full = store.load(trip["slug"])
        full["flights"] = [
            {"id": "f1", "airline": "AA", "flight_number": "101",
             "from_airport": "ORD", "depart": "2030-06-01T14:00", "to_airport": "LHR",
             "arrive": "2030-06-02T05:30"},
            {"id": "f2", "airline": "Volotea", "flight_number": "",
             "from_airport": "VCE", "depart": "2030-06-03T10:05", "to_airport": "ATH",
             "arrive": "2030-06-03T13:15"},
        ]
        store._write(trip["slug"], full)
        fs = flights.FlightStore(data_dir)
        added = flights.sync_from_trips(store, fs, now=NOW.isoformat())
        self.assertEqual(added, 1)                              # the numberless record is skipped
        recs = fs.list()
        self.assertEqual([r["ident"] for r in recs], ["AAL101"])
        self.assertEqual(recs[0]["trip"]["slug"], trip["slug"])
        self.assertEqual(flights.sync_from_trips(store, fs, now=NOW.isoformat()), 0)


class RefreshTests(unittest.TestCase):
    def setUp(self):
        self.data_dir = tempfile.mkdtemp()
        self.fs = flights.FlightStore(self.data_dir)
        self.rec = flights.new_record("AAL101", "2030-06-01", now=NOW.isoformat())
        self.fs.put(self.rec)

    def test_refresh_folds_snapshot_and_counts(self):
        t = StubTransport([
            ("/flights/AAL101?", (200, {"flights": [aero_fixture()]})),
            ("/flights/AAL100-1900000000-fa", (200, {"flights": [
                {"ident": "AAL100", "status": "En Route / On Time",
                 "origin": {"code_iata": "DFW"}}]})),
        ])
        p = flights.FlightAwareProvider("k", http_get=t)
        used, msg = flights.refresh_record(self.fs, p, self.rec, NOW)
        # NOW is 4h before the 14:00 departure: inside 12h, so the
        # inbound chain is followed — two lookups, both counted.
        self.assertEqual(used, 2)
        saved = self.fs.get("AAL101-2030-06-01")
        self.assertEqual(saved["snapshot"]["inbound_origin"], "DFW")
        self.assertEqual(saved["snapshot"]["inbound_ident"], "AAL100")
        self.assertEqual(self.fs.usage("2030-06-01")["count"], 2)

    def test_failed_lookup_is_recorded_not_raised(self):
        t = StubTransport([("/flights/AAL101?", (404, None))])
        p = flights.FlightAwareProvider("k", http_get=t)
        used, msg = flights.refresh_record(self.fs, p, self.rec, NOW)
        self.assertEqual(used, 1)
        saved = self.fs.get("AAL101-2030-06-01")
        self.assertIsNone(saved["snapshot"])
        self.assertIn("no such flight", saved["lookup_error"])

    def test_monthly_cap_blocks_further_lookups(self):
        self.fs.bump_usage("2030-06-01", flights.MONTHLY_CAP)
        t = StubTransport([("/flights/AAL101?", (200, {"flights": [aero_fixture()]}))])
        p = flights.FlightAwareProvider("k", http_get=t)
        used, msg = flights.refresh_record(self.fs, p, self.rec, NOW)
        self.assertEqual(used, 0)
        self.assertIn("monthly", msg)
        self.assertEqual(t.calls, [])

    def test_daily_cap_blocks_further_lookups(self):
        self.fs.bump_usage("2030-06-01", flights.DAILY_CAP)
        t = StubTransport([("/flights/AAL101?", (200, {"flights": [aero_fixture()]}))])
        p = flights.FlightAwareProvider("k", http_get=t)
        used, msg = flights.refresh_record(self.fs, p, self.rec, NOW)
        self.assertEqual(used, 0)
        self.assertIn("cap", msg)
        self.assertEqual(t.calls, [])


class ApiTests(unittest.TestCase):
    """The HTTP surface, on a real server against a fresh data dir."""

    def setUp(self):
        self.data_dir = tempfile.mkdtemp()
        env = {"DATA_DIR": self.data_dir, "PORT": "0", "HOST": "127.0.0.1",
               "WANDERLOST_SCHEDULER": "off", "WANDERLOST_AUTO_COVER": "off"}
        self.httpd = make_server(Config(env))
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever,
                                       kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()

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

    def test_dormant_by_default(self):
        status, data = self.req("GET", "/api/flights")
        self.assertEqual(status, 200)
        self.assertFalse(data["configured"])
        self.assertEqual(data["flights"], [])

    def test_manual_add_list_refresh_dormant_delete(self):
        status, rec = self.req("POST", "/api/flights",
                               {"airline": "AA", "flight_number": "101", "date": "2030-06-01",
                                "origin": "ORD", "destination": "LHR"})
        self.assertEqual(status, 201)
        self.assertEqual(rec["ident"], "AAL101")
        self.assertTrue(rec["manual"])
        status, data = self.req("GET", "/api/flights")
        self.assertEqual([f["id"] for f in data["flights"]], ["AAL101-2030-06-01"])
        status, err = self.req("POST", "/api/flights/AAL101-2030-06-01/refresh")
        self.assertEqual(status, 400)                           # no key: a typed refusal
        self.assertIn("not configured", err["error"])
        status, _ = self.req("DELETE", "/api/flights/AAL101-2030-06-01")
        self.assertEqual(status, 200)
        status, data = self.req("GET", "/api/flights")
        self.assertEqual(data["flights"], [])
        status, _ = self.req("DELETE", "/api/flights/AAL101-2030-06-01")
        self.assertEqual(status, 404)

    def test_trip_flights_auto_register_on_read(self):
        status, trip = self.req("POST", "/api/trips", {"name": "Fixture trip"})
        self.assertEqual(status, 201)
        slug = trip["slug"]
        status, _ = self.req("POST", "/api/trips/%s/flights" % slug,
                             {"airline": "AA", "flight_number": "101",
                              "from_airport": "ORD", "depart": "2030-06-01T14:00",
                              "to_airport": "LHR", "arrive": "2030-06-02T05:30"})
        self.assertEqual(status, 201)
        status, data = self.req("GET", "/api/flights")
        self.assertEqual([f["ident"] for f in data["flights"]], ["AAL101"])
        self.assertEqual(data["flights"][0]["trip"]["slug"], slug)


if __name__ == "__main__":
    unittest.main()


FIXED_NOW = dt.datetime(2026, 12, 4, 6, 0, tzinfo=dt.timezone.utc)


class WindowStateTests(unittest.TestCase):
    """AeroAPI answers at most 2 days ahead and 10 days back (measured
    2026-12-04); outside that, a flight is never queried."""

    def test_far_future_is_future(self):
        self.assertEqual(flights.window_state("2027-05-01", FIXED_NOW), "future")

    def test_far_past_is_past(self):
        self.assertEqual(flights.window_state("2022-08-12", FIXED_NOW), "past")

    def test_tomorrow_is_inside(self):
        self.assertIsNone(flights.window_state("2026-12-05", FIXED_NOW))

    def test_last_week_is_inside(self):
        self.assertIsNone(flights.window_state("2026-11-28", FIXED_NOW))

    def test_bad_date_is_inside(self):
        self.assertIsNone(flights.window_state("not-a-date", FIXED_NOW))


class ProviderWindowTests(unittest.TestCase):
    def test_future_flight_is_never_queried(self):
        t = StubTransport([])
        p = flights.FlightAwareProvider("k", http_get=t)
        kind, side = p.lookup("AAL110", "2027-05-01", now=FIXED_NOW)
        self.assertEqual((kind, side), ("out_of_window", "future"))
        self.assertEqual(t.calls, [])

    def test_past_flight_is_never_queried(self):
        t = StubTransport([])
        p = flights.FlightAwareProvider("k", http_get=t)
        kind, side = p.lookup("UAL881", "2023-06-17", now=FIXED_NOW)
        self.assertEqual((kind, side), ("out_of_window", "past"))
        self.assertEqual(t.calls, [])

    def test_query_bounds_are_clamped_to_the_window(self):
        t = StubTransport([("/flights/AAL101?", (200, {"flights": [aero_fixture()]}))])
        p = flights.FlightAwareProvider("k", http_get=t)
        kind, snap = p.lookup("AAL101", "2030-06-01",
                              now=dt.datetime(2030, 5, 31, 12, 0, tzinfo=dt.timezone.utc))
        self.assertEqual(kind, "ok")
        url = t.calls[0]
        self.assertIn("start=2030-05-31T00%3A00%3A00Z", url)
        self.assertIn("end=2030-06-02T12%3A00%3A00Z", url)

    def test_400_too_far_maps_to_out_of_window(self):
        t = StubTransport([("/flights/AAL101?", (400, {
            "title": "Invalid argument", "reason": "INVALID_ARGUMENT",
            "detail": "Invalid start bound: time is too far in the future (limit: 2 days)",
            "status": 400}))])
        p = flights.FlightAwareProvider("k", http_get=t)
        kind, side = p.lookup("AAL101", "2030-06-03",
                              now=dt.datetime(2030, 6, 1, 12, 0, tzinfo=dt.timezone.utc))
        self.assertEqual((kind, side), ("out_of_window", "future"))


class RefreshWindowTests(unittest.TestCase):
    def setUp(self):
        self.data_dir = tempfile.mkdtemp()
        self.fs = flights.FlightStore(self.data_dir)
        self.rec = {"id": "AAL110-2027-05-01", "ident": "AAL110",
                    "date": "2027-05-01", "snapshot": None, "history": [],
                    "events": [], "last_checked": "2026-12-03T22:45:16-06:00",
                    "lookup_error": "FlightAware answered 400",
                    "lookup_note": None}
        self.fs.put(self.rec)

    def test_out_of_window_refresh_clears_the_error_and_costs_nothing(self):
        t = StubTransport([])
        p = flights.FlightAwareProvider("k", http_get=t)
        used, msg = flights.refresh_record(self.fs, p, self.rec, FIXED_NOW)
        self.assertEqual(used, 0)
        self.assertEqual(t.calls, [])
        saved = self.fs.get("AAL110-2027-05-01")
        self.assertIsNone(saved["lookup_error"])
        self.assertIn("two days", saved["lookup_note"])
        self.assertEqual(self.fs.usage("2026-12-04")["count"], 0)


# ---------------------------------------------------------------------------
# Review pass (2026-12-04): cadence after departure, error backoff, atomic
# cap claims, the inbound chain under the caps, carried-forward inbound
# fields, non-JSON answers, and who may list tracked flights.
# ---------------------------------------------------------------------------

DEP = "2030-06-01T14:00:00Z"
ARR = "2030-06-02T05:30:00Z"


def at(s):
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


class CadenceAfterDepartureTests(unittest.TestCase):
    def rec(self, status="enroute", arrival=ARR, **kw):
        r = flights.new_record("AAL101", "2030-06-01")
        r["snapshot"] = {"status": status, "scheduled_departure": DEP, "scheduled_arrival": arrival}
        r.update(kw)
        return r

    def test_in_flight_is_half_hourly_until_the_final_hour(self):
        # The owner's call (2026-12-04): in the air every 30 minutes,
        # every 5 minutes for the final hour and just after landing.
        self.assertEqual(flights.poll_interval(self.rec(), at("2030-06-01T20:00:00Z")), 30 * 60)
        self.assertEqual(flights.poll_interval(self.rec(), at("2030-06-02T04:45:00Z")), 5 * 60)
        self.assertEqual(flights.poll_interval(self.rec(), at("2030-06-02T07:00:00Z")), 5 * 60)

    def test_overdue_arrival_backs_off_to_hourly(self):
        self.assertEqual(flights.poll_interval(self.rec(), at("2030-06-02T08:00:00Z")), 3600)

    def test_polling_stops_a_day_and_a_half_after_departure(self):
        for status in ("enroute", "diverted", "scheduled"):
            r = self.rec(status=status)
            later = at("2030-06-03T03:00:00Z")                   # 37h after departure
            self.assertIsNone(flights.poll_interval(r, later), status)
            self.assertFalse(flights.is_due(r, later), status)

    def test_without_an_arrival_time_a_block_is_assumed(self):
        r = self.rec(arrival=None)
        self.assertEqual(flights.poll_interval(r, at("2030-06-02T03:00:00Z")), 5 * 60)   # 13h after
        self.assertEqual(flights.poll_interval(r, at("2030-06-02T05:00:00Z")), 3600)     # 15h after

    def test_a_stuck_flight_cannot_spend_the_daily_cap(self):
        # Simulate the scheduler every 5 minutes for ten days over a flight
        # that never reports arrival. In the air it is polled every half hour;
        # past its expected arrival it costs at most one lookup an hour, and
        # nothing after a day and a half (it used to be ~288 a day for as
        # long as AeroAPI answered — ten days).
        r = self.rec(status="diverted")
        t = at("2030-06-01T14:00:00Z")
        overdue_from = at(ARR) + dt.timedelta(seconds=flights.ARRIVAL_GRACE)
        due = overdue = 0
        while t < at("2030-06-11T14:00:00Z"):
            if flights.is_due(r, t):
                due += 1
                overdue += t > overdue_from
                r["last_checked"] = t.isoformat()
            t += dt.timedelta(minutes=5)
        self.assertLessEqual(overdue, 20)
        self.assertLess(due, flights.DAILY_CAP)

    def test_a_failed_lookup_backs_off(self):
        near = at("2030-06-01T08:00:00Z")                       # 6h before departure
        r = self.rec(status="scheduled")
        self.assertEqual(flights.poll_interval(r, near), 5 * 60)
        r["lookup_error"] = "no such flight: AAL101 on 2030-06-01"
        self.assertEqual(flights.poll_interval(r, near), flights.ERROR_BACKOFF)

    def test_naive_now_is_read_as_utc(self):
        self.assertEqual(flights.poll_interval(self.rec(), dt.datetime(2030, 6, 1, 20, 0)), 30 * 60)


class AtomicCapTests(unittest.TestCase):
    def test_concurrent_claims_never_pass_the_cap(self):
        fs = flights.FlightStore(tempfile.mkdtemp())
        fs.bump_usage("2030-06-01", flights.DAILY_CAP - 5)
        results = []
        barrier = threading.Barrier(20)

        def claim():
            barrier.wait()
            results.append(fs.reserve("2030-06-01"))

        threads = [threading.Thread(target=claim) for _ in range(20)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        self.assertEqual(results.count(None), 5)
        self.assertEqual(fs.usage("2030-06-01")["count"], flights.DAILY_CAP)

    def test_monthly_cap_refuses_a_claim(self):
        fs = flights.FlightStore(tempfile.mkdtemp())
        fs.bump_usage("2030-06-01", flights.MONTHLY_CAP)
        self.assertIn("monthly", fs.reserve("2030-06-02"))
        self.assertEqual(fs.usage("2030-06-02")["month_count"], flights.MONTHLY_CAP)

    def test_concurrent_writes_do_not_collide(self):
        fs = flights.FlightStore(tempfile.mkdtemp())
        rec = flights.new_record("AAL101", "2030-06-01")
        errors = []

        def write():
            try:
                for _ in range(25):
                    fs.put(dict(rec))
                    fs.bump_usage("2030-06-01")
            except Exception as e:  # noqa: BLE001 — any collision fails the test
                errors.append(e)

        threads = [threading.Thread(target=write) for _ in range(8)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        self.assertEqual(errors, [])
        self.assertEqual(fs.usage("2030-06-01")["count"], 200)
        self.assertEqual(fs.get("AAL101-2030-06-01")["id"], "AAL101-2030-06-01")


class RefreshReviewTests(unittest.TestCase):
    INBOUND_OK = ("/flights/AAL100-1900000000-fa", (200, {"flights": [
        {"ident": "AAL100", "status": "En Route / On Time", "origin": {"code_iata": "DFW"}}]}))

    def setUp(self):
        self.fs = flights.FlightStore(tempfile.mkdtemp())
        self.rec = flights.new_record("AAL101", "2030-06-01", now=NOW.isoformat())
        self.fs.put(self.rec)

    def test_inbound_chain_respects_the_daily_cap(self):
        self.fs.bump_usage("2030-06-01", flights.DAILY_CAP - 1)
        t = StubTransport([("/flights/AAL101?", (200, {"flights": [aero_fixture()]})), self.INBOUND_OK])
        used, _ = flights.refresh_record(self.fs, flights.FlightAwareProvider("k", http_get=t), self.rec, NOW)
        self.assertEqual(used, 1)
        self.assertEqual(len(t.calls), 1)                        # the inbound lookup was not sent
        self.assertEqual(self.fs.usage("2030-06-01")["count"], flights.DAILY_CAP)

    def test_inbound_fields_survive_a_failed_inbound_lookup(self):
        good = StubTransport([("/flights/AAL101?", (200, {"flights": [aero_fixture()]})), self.INBOUND_OK])
        flights.refresh_record(self.fs, flights.FlightAwareProvider("k", http_get=good), self.rec, NOW)
        rec = self.fs.get("AAL101-2030-06-01")
        events_before = len(rec["events"])
        bad = StubTransport([("/flights/AAL101?", (200, {"flights": [aero_fixture()]})),
                             ("/flights/AAL100-1900000000-fa", (500, None))])
        later = NOW + dt.timedelta(minutes=10)
        used, msg = flights.refresh_record(self.fs, flights.FlightAwareProvider("k", http_get=bad), rec, later)
        self.assertEqual(used, 2)
        saved = self.fs.get("AAL101-2030-06-01")
        self.assertEqual(saved["snapshot"]["inbound_origin"], "DFW")
        self.assertEqual(len(saved["events"]), events_before)    # nothing changed, nothing logged
        self.assertEqual(msg, "no change")

    def test_a_400_from_aeroapi_is_counted(self):
        rec = flights.new_record("AAL101", "2030-06-03")
        self.fs.put(rec)
        t = StubTransport([("/flights/AAL101?", (400, {
            "detail": "Invalid start bound: time is too far in the future (limit: 2 days)"}))])
        now = dt.datetime(2030, 6, 1, 12, 0, tzinfo=UTC)
        used, msg = flights.refresh_record(self.fs, flights.FlightAwareProvider("k", http_get=t), rec, now)
        self.assertEqual(len(t.calls), 1)
        self.assertEqual(used, 1)
        self.assertEqual(self.fs.usage("2030-06-01")["count"], 1)
        self.assertIn("two days", self.fs.get("AAL101-2030-06-03")["lookup_note"])


class NonJsonAnswerTests(unittest.TestCase):
    def test_a_200_that_is_not_json_is_a_typed_error(self):
        from unittest import mock

        class Resp:
            status = 200

            def read(self):
                return b"<html>captive portal</html>"

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        with mock.patch("urllib.request.urlopen", return_value=Resp()):
            self.assertEqual(flights.http_get_json("https://example.invalid/x", {}), (200, None))
            p = flights.FlightAwareProvider("k")
            kind, msg = p.lookup("AAL101", "2030-06-01", now=NOW)
        self.assertEqual(kind, "error")
        self.assertNotIn("k", msg.split())                       # the key never appears in a message


class FlightsVisibilityTests(unittest.TestCase):
    """GET /api/flights shows a trip's flights only to people who may open
    the trip — the same rule as /api/flightlog."""

    def setUp(self):
        from tests.test_accounts import AccountsBase
        self.base = AccountsBase("setUp")
        self.base.setUp()
        self.addCleanup(self.base.tearDown)
        b = self.base
        self.admin = b.bootstrap()
        self.olive, _ = b.add_user(self.admin, "fictional-olive")
        self.nora, _ = b.add_user(self.admin, "fictional-nora")
        trip = b.ok(self.olive, "POST", "/api/trips", {"name": "Fictional private trip"}, 201)
        b.ok(self.olive, "POST", "/api/trips/%s/flights" % trip["slug"],
             {"airline": "AA", "flight_number": "101", "from_airport": "ORD",
              "depart": "2030-06-01T14:00", "to_airport": "LHR", "arrive": "2030-06-02T05:30"}, 201)
        b.ok(self.admin, "POST", "/api/flights",
             {"airline": "DL", "flight_number": "9", "date": "2030-07-01"}, 201)

    def idents(self, cookie):
        return sorted(f["ident"] for f in self.base.ok(cookie, "GET", "/api/flights")["flights"])

    def test_only_people_who_can_open_the_trip_see_its_flight(self):
        self.assertEqual(self.idents(self.olive), ["AAL101", "DAL9"])
        self.assertEqual(self.idents(self.admin), ["AAL101", "DAL9"])
        self.assertEqual(self.idents(self.nora), ["DAL9"])      # the hand-added flight only

    def test_writes_stay_admin_only(self):
        s, _ = self.base.call(self.olive, "POST", "/api/flights/AAL101-2030-06-01/refresh")
        self.assertEqual(s, 403)
        s, _ = self.base.call(self.nora, "DELETE", "/api/flights/DAL9-2030-07-01")
        self.assertEqual(s, 403)

    def test_an_impossible_date_is_refused(self):
        s, d = self.base.call(self.admin, "POST", "/api/flights",
                              {"airline": "AA", "flight_number": "101", "date": "2030-02-30"})
        self.assertEqual(s, 400, d)
