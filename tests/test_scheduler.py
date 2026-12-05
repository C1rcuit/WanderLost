"""The built-in scheduler: due-time rules, no self-overlap, failures recorded
(never raised), malformed settings falling back to defaults, and the
/api/jobs routes. Nothing reaches the network: fx.http_get and
photos.http_get are stubbed, and the scheduler thread is driven by hand with
fixed clocks. Only fictional data is used."""

import datetime as dt
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from unittest import mock

from wanderlost import fx, photos, scheduler, server
from wanderlost.store import Store
from tests.test_app import Base, Server
from tests.test_fx import ECB_XML, stub
from tests.test_photos import FakeNet, jpg

TZ = dt.timezone(dt.timedelta(hours=1))


def at(day, hhmm):
    h, m = map(int, hhmm.split(":"))
    return dt.datetime(2030, 5, day, h, m, tzinfo=TZ)


def cfg(**kw):
    c = {"enabled": True, "time_of_day": "06:00", "interval_minutes": None, "last_run_at": None, "last_result": None}
    c.update(kw)
    return c


class DueTests(unittest.TestCase):
    """Pure due-time arithmetic. The local zone is pinned by using aware
    datetimes whose offset matches the machine's local conversion."""

    def setUp(self):
        p = mock.patch.object(scheduler, "last_slot", self.slot)
        p.start()
        self.addCleanup(p.stop)

    @staticmethod
    def slot(now, hhmm):  # last_slot in the fixed test zone (the real one uses the server's zone)
        h, m = map(int, hhmm.split(":"))
        s = now.replace(hour=h, minute=m, second=0, microsecond=0)
        return s if s <= now else s - dt.timedelta(days=1)

    def test_daily_never_run_counts_from_scheduler_start(self):
        started = at(10, "05:00")
        self.assertFalse(scheduler.is_due(cfg(), at(10, "05:59"), started))
        self.assertTrue(scheduler.is_due(cfg(), at(10, "06:00"), started))
        late_start = at(10, "07:00")  # a fresh install after 06:00 waits for tomorrow
        self.assertFalse(scheduler.is_due(cfg(), at(10, "23:59"), late_start))
        self.assertTrue(scheduler.is_due(cfg(), at(11, "06:01"), late_start))

    def test_daily_with_a_last_run(self):
        started = at(10, "12:00")
        ran_today = cfg(last_run_at=at(10, "06:00").isoformat())
        self.assertFalse(scheduler.is_due(ran_today, at(10, "20:00"), started))
        self.assertTrue(scheduler.is_due(ran_today, at(11, "06:00"), started))
        missed = cfg(last_run_at=at(8, "06:00").isoformat())  # the server was off: caught up once
        self.assertTrue(scheduler.is_due(missed, at(10, "12:00"), started))

    def test_interval(self):
        c = cfg(time_of_day=None, interval_minutes=60, last_run_at=at(10, "08:00").isoformat())
        self.assertFalse(scheduler.is_due(c, at(10, "08:59"), at(10, "07:00")))
        self.assertTrue(scheduler.is_due(c, at(10, "09:00"), at(10, "07:00")))
        never = cfg(time_of_day=None, interval_minutes=30)
        self.assertFalse(scheduler.is_due(never, at(10, "07:29"), at(10, "07:00")))
        self.assertTrue(scheduler.is_due(never, at(10, "07:30"), at(10, "07:00")))

    def test_disabled_is_never_due(self):
        self.assertFalse(scheduler.is_due(cfg(enabled=False, last_run_at=at(1, "06:00").isoformat()), at(10, "12:00"), at(1, "00:00")))
        self.assertIsNone(scheduler.next_run(cfg(enabled=False), at(10, "12:00"), at(10, "00:00")))

    def test_next_run(self):
        started = at(10, "07:00")
        self.assertEqual(scheduler.next_run(cfg(), at(10, "08:00"), started), at(11, "06:00"))
        c = cfg(time_of_day=None, interval_minutes=90, last_run_at=at(10, "08:00").isoformat())
        self.assertEqual(scheduler.next_run(c, at(10, "08:30"), started), at(10, "09:30"))


class FakeStore:
    """Settings I/O only, in memory, so scheduler logic is tested on its own."""

    def __init__(self, raw=None, broken=False):
        self.raw = raw
        self.broken = broken
        self.writes = 0

    def _settings_raw(self):
        if self.broken:
            from wanderlost.store import StoreError
            raise StoreError(422, "settings.json could not be read: Expecting value")
        return self.raw

    def update_settings_section(self, name, fn):
        raw = self._settings_raw()
        raw = dict(raw) if isinstance(raw, dict) else {}
        raw[name] = fn(raw.get(name))
        self.raw = raw
        self.writes += 1
        return raw[name]


class SchedulerTests(unittest.TestCase):
    def make(self, store=None, **runs):
        self.clock = [at(10, "05:00")]
        jobs = [scheduler.Job(name, name.title(), "", fn, time_of_day="06:00") for name, fn in runs.items()]
        s = scheduler.Scheduler(store or FakeStore(), jobs, clock=lambda: self.clock[0], poll=0.01)
        p = mock.patch.object(scheduler, "last_slot", DueTests.slot)
        p.start()
        self.addCleanup(p.stop)
        return s

    def wait_idle(self, s):
        for _ in range(500):
            if not any(s.running(j.name) for j in s.jobs):
                return
            time.sleep(0.01)
        self.fail("job still running")

    def test_due_job_selection_and_defaults_on(self):
        ran = []
        s = self.make(a=lambda: ran.append("a") or "done", b=lambda: ran.append("b") or "done")
        self.assertEqual(s.due(), [])
        self.clock[0] = at(10, "06:00")
        self.assertEqual(s.due(), ["a", "b"])
        self.assertEqual(sorted(s.tick()), ["a", "b"])
        self.wait_idle(s)
        self.assertEqual(sorted(ran), ["a", "b"])
        self.assertEqual(s.due(), [])          # ran: not due again today
        self.clock[0] = at(11, "06:00")
        self.assertEqual(s.due(), ["a", "b"])

    def test_disabled_job_is_not_selected(self):
        store = FakeStore({"scheduler": {"a": {"enabled": False}}})
        s = self.make(store, a=lambda: "x", b=lambda: "y")
        self.clock[0] = at(10, "07:00")
        self.assertEqual(s.due(), ["b"])

    def test_no_self_overlap(self):
        gate, entered, calls = threading.Event(), threading.Event(), []

        def slow():
            calls.append(1)
            entered.set()
            gate.wait(5)
            return "done"
        s = self.make(a=slow)
        self.assertTrue(s.start_job("a"))
        entered.wait(5)
        self.assertTrue(s.running("a"))
        self.assertFalse(s.start_job("a"))       # "Run now" while running
        self.assertIsNone(s.run_job("a"))        # nor synchronously
        self.clock[0] = at(10, "06:30")
        self.assertEqual(s.due(), [])            # the schedule does not stack it
        self.assertEqual(s.tick(), [])
        gate.set()
        self.wait_idle(s)
        self.assertEqual(calls, [1])

    def test_failure_is_recorded_not_raised(self):
        def boom():
            raise RuntimeError("the fictional source is down")
        store = FakeStore()
        s = self.make(store, a=boom)
        result = s.run_job("a")
        self.assertEqual(result["status"], "failed")
        self.assertIn("fictional source is down", result["message"])
        state = s.job_state("a")
        self.assertEqual(state["last_result"]["status"], "failed")
        self.assertEqual(store.raw["scheduler"]["a"]["last_result"]["status"], "failed")
        self.assertEqual(store.raw["scheduler"]["a"]["time_of_day"], "06:00")  # the file explains itself

    def test_partial_result(self):
        s = self.make(a=lambda: ("partial", "2 of 3"))
        self.assertEqual(s.run_job("a")["status"], "partial")

    def test_loop_survives_a_failing_tick(self):
        s = self.make(a=lambda: "x")
        n = [0]

        def bad_tick(now=None):
            n[0] += 1
            raise ValueError("surprise")
        with mock.patch.object(s, "tick", bad_tick):
            s.start()
            for _ in range(200):
                if n[0] >= 3:
                    break
                time.sleep(0.01)
            self.assertTrue(s.thread.is_alive())
            s.stop()
        self.assertGreaterEqual(n[0], 3)
        self.assertFalse(s.thread.is_alive())

    def test_unreadable_settings_fall_back_and_are_not_overwritten(self):
        store = FakeStore(broken=True)
        s = self.make(store, a=lambda: "ok then")
        c = s.config()["a"]
        self.assertEqual((c["enabled"], c["time_of_day"]), (True, "06:00"))
        self.clock[0] = at(10, "06:00")
        self.assertEqual(s.due(), ["a"])
        self.assertEqual(s.run_job("a")["status"], "ok")
        self.assertEqual(store.writes, 0)                         # never written
        st = s.states()
        self.assertIn("settings.json could not be read", st["scheduler"]["settings_error"])
        self.assertEqual(st["jobs"][0]["last_result"]["message"], "ok then")  # kept in memory
        self.assertEqual(s.due(), [])

    def test_malformed_values_fall_back_to_defaults(self):
        for ns in ("nonsense", [1, 2], {"a": "on"}, {"a": {"enabled": "yes", "time_of_day": "25:99", "interval_minutes": 2,
                                                         "last_run_at": "yesterday", "last_result": {"status": "great"}}}):
            s = self.make(FakeStore({"scheduler": ns}), a=lambda: "x")
            c = s.config()["a"]
            self.assertEqual(c, {"enabled": True, "time_of_day": "06:00", "interval_minutes": None,
                                 "last_run_at": None, "last_result": None}, ns)

    def test_interval_setting_takes_precedence(self):
        s = self.make(FakeStore({"scheduler": {"a": {"time_of_day": "04:00", "interval_minutes": 120}}}), a=lambda: "x")
        c = s.config()["a"]
        self.assertEqual((c["interval_minutes"], c["time_of_day"]), (120, None))

    def test_patch_validation(self):
        jobs = [scheduler.Job("a", "A", "", lambda: "x", time_of_day="06:00")]
        ok = scheduler.apply_patch({}, "a", {"enabled": False}, jobs)
        self.assertEqual(ok["a"]["enabled"], False)
        self.assertEqual(scheduler.apply_patch(ok, "a", {"interval_minutes": 90}, jobs)["a"]["interval_minutes"], 90)
        back = scheduler.apply_patch({"a": {"interval_minutes": 90}}, "a", {"interval_minutes": None}, jobs)
        self.assertEqual(back["a"]["time_of_day"], "06:00")
        for bad in ({}, {"enabled": "no"}, {"time_of_day": "6am"}, {"interval_minutes": 1}, {"interval_minutes": True},
                    {"last_run_at": "2030-01-01T00:00:00+00:00"}, {"last_result": None}, {"colour": "red"},
                    {"time_of_day": "06:00", "interval_minutes": 60}):
            with self.assertRaises(Exception) as cm:
                scheduler.apply_patch({}, "a", bad, jobs)
            self.assertEqual(cm.exception.status, 400, bad)
        with self.assertRaises(Exception) as cm:
            scheduler.apply_patch({}, "zz", {"enabled": True}, jobs)
        self.assertEqual(cm.exception.status, 404)


class JobsApiTests(Base):
    def setUp(self):
        super().setUp()
        for name, value in (("_sleep", lambda s: None), ("_jitter", lambda: 0.5)):
            p = mock.patch.object(photos, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(server, "SYNC_PAUSE", 0)
        p.start()
        self.addCleanup(p.stop)

    def settings_file(self):
        with open(os.path.join(self.dir, "settings.json")) as f:
            return json.load(f)

    def wait(self, name):
        for _ in range(500):
            st = self.ok("GET", "/api/jobs/" + name)
            if not st["running"]:
                return st
            time.sleep(0.01)
        self.fail("job did not finish")

    def test_jobs_state_route_and_defaults(self):
        d = self.ok("GET", "/api/jobs")
        jobs = {j["name"]: j for j in d["jobs"]}
        self.assertEqual(list(jobs), ["fx-refresh", "photo-sync", "flight-watch", "trash-purge"])
        self.assertEqual((jobs["fx-refresh"]["enabled"], jobs["fx-refresh"]["time_of_day"]), (True, "06:00"))
        self.assertEqual((jobs["photo-sync"]["enabled"], jobs["photo-sync"]["time_of_day"]), (True, "03:00"))
        for j in jobs.values():
            self.assertEqual((j["last_run_at"], j["last_result"], j["running"]), (None, None, False))
        self.assertIs(d["scheduler"]["active"], False)  # tests run with WANDERLOST_SCHEDULER=off
        self.assertIsNone(jobs["fx-refresh"]["next_run_at"])  # honest: nothing will start it on its own
        self.assertFalse(os.path.exists(os.path.join(self.dir, "settings.json")), "reading must not write")
        # Existing settings API unchanged by the new namespace's absence.
        self.assertEqual(set(self.ok("GET", "/api/settings")), {"theme", "categories"})
        self.assertEqual(self.req("GET", "/api/jobs/nope")[0], 404)

    def test_run_now_route(self):
        with mock.patch.object(fx, "http_get", stub(ECB_XML)):
            st = self.ok("POST", "/api/jobs/fx-refresh/run", None, 202)
            self.assertEqual(st["name"], "fx-refresh")
            st = self.wait("fx-refresh")
        self.assertEqual(st["last_result"]["status"], "ok")
        self.assertEqual(st["last_result"]["trigger"], "manual")
        self.assertIn("2026-12-02", st["last_result"]["message"])
        self.assertTrue(st["last_run_at"])
        saved = self.settings_file()["scheduler"]["fx-refresh"]
        self.assertEqual(saved["last_result"]["status"], "ok")
        self.assertEqual(self.ok("GET", "/api/fx")["date"], "2026-12-02")
        # Settings written by the scheduler do not disturb the rest.
        self.ok("PUT", "/api/settings", {"theme": {"mode": "dark"}})
        self.assertIn("scheduler", self.settings_file())
        self.assertEqual(self.settings_file()["theme"]["mode"], "dark")

    def test_run_now_failure_is_recorded(self):
        with mock.patch.object(fx, "http_get", stub(fx.FxError("could not reach the ECB (fictional outage)"))):
            self.ok("POST", "/api/jobs/fx-refresh/run", None, 202)
            st = self.wait("fx-refresh")
        self.assertEqual(st["last_result"]["status"], "failed")
        self.assertIn("fictional outage", st["last_result"]["message"])
        self.assertEqual(self.ok("GET", "/api/trips"), {"trips": []})  # the server carries on

    def test_run_now_conflict_and_write_rules(self):
        gate = threading.Event()
        sched = self.srv.httpd.app.scheduler
        with mock.patch.object(sched.by_name["fx-refresh"], "run", lambda: gate.wait(5) and "done"):
            self.ok("POST", "/api/jobs/fx-refresh/run", None, 202)
            s, d = self.req("POST", "/api/jobs/fx-refresh/run")
            self.assertEqual(s, 409)
            self.assertIn("already running", d["error"])
            self.assertTrue(self.ok("GET", "/api/jobs/fx-refresh")["running"])
            gate.set()
            self.wait("fx-refresh")
        self.assertEqual(self.req("POST", "/api/jobs/fx-refresh/run", None, {"X-Wanderlost": ""})[0], 403)
        self.assertEqual(self.req("GET", "/api/jobs/fx-refresh/run")[0], 405)
        self.assertEqual(self.req("POST", "/api/jobs/nope/run")[0], 404)

    def test_enable_disable_and_schedule(self):
        st = self.ok("PATCH", "/api/jobs/photo-sync", {"enabled": False})
        self.assertIs(st["enabled"], False)
        self.assertIs(self.settings_file()["scheduler"]["photo-sync"]["enabled"], False)
        st = self.ok("PATCH", "/api/jobs/photo-sync", {"interval_minutes": 720})
        self.assertEqual((st["interval_minutes"], st["time_of_day"], st["enabled"]), (720, None, False))
        st = self.ok("PATCH", "/api/jobs/photo-sync", {"time_of_day": "02:30", "enabled": True})
        self.assertEqual((st["interval_minutes"], st["time_of_day"], st["enabled"]), (None, "02:30", True))
        for bad in ({"last_run_at": "2030-01-01T00:00:00+00:00"}, {"time_of_day": "2:30pm"}, {}):
            self.assertEqual(self.req("PATCH", "/api/jobs/photo-sync", bad)[0], 400, bad)
        self.assertEqual(self.req("PATCH", "/api/jobs/photo-sync", {"enabled": True}, {"X-Wanderlost": ""})[0], 403)

    def test_photo_sync_job_runs_every_trip(self):
        fake = FakeNet(article="Harbour (fictional)", lead="Harbour.jpg", files={"File:Harbour.jpg": (jpg("h"), "image/jpeg")})
        slugs = []
        for name in ("First fictional trip", "Second fictional trip"):
            slug = self.new_trip(name)["slug"]
            day = self.ok("POST", "/api/trips/%s/days" % slug, {}, 201)["item"]
            self.ok("POST", "/api/trips/%s/days/%s/entries" % (slug, day["id"]), {"title": "Harbour", "lat": 14.0, "lng": -38.0}, 201)
            self.ok("POST", "/api/trips/%s/days/%s/entries" % (slug, day["id"]), {"title": "No pin"}, 201)
            slugs.append(slug)
        with mock.patch.object(photos, "http_get", fake):
            self.ok("POST", "/api/jobs/photo-sync/run", None, 202)
            st = self.wait("photo-sync")
        self.assertEqual(st["last_result"]["status"], "ok", st["last_result"])
        self.assertIn("2 trips checked: photos added to 2 entries", st["last_result"]["message"])
        for slug in slugs:
            e = self.ok("GET", "/api/trips/" + slug)["days"][0]["entries"][0]
            self.assertEqual(e["photos"][0]["source"], "wikimedia")
        # Entries that have photos are left alone on the next run.
        with mock.patch.object(photos, "http_get", fake):
            n = len(fake.urls)
            self.ok("POST", "/api/jobs/photo-sync/run", None, 202)
            self.wait("photo-sync")
            self.assertEqual(len(fake.urls), n)

    def test_photo_sync_failures_make_a_partial_result(self):
        slug = self.new_trip("Fictional")["slug"]
        day = self.ok("POST", "/api/trips/%s/days" % slug, {}, 201)["item"]
        self.ok("POST", "/api/trips/%s/days/%s/entries" % (slug, day["id"]), {"title": "Harbour", "lat": 14.0, "lng": -38.0}, 201)
        with mock.patch.object(photos, "http_get", FakeNet(fail="could not reach the photo source (fictional)")):
            self.ok("POST", "/api/jobs/photo-sync/run", None, 202)
            st = self.wait("photo-sync")
        self.assertEqual(st["last_result"]["status"], "partial")
        self.assertIn("1 failed", st["last_result"]["message"])

    def test_malformed_settings_file(self):
        path = os.path.join(self.dir, "settings.json")
        with open(path, "w") as f:
            f.write("{ not json")
        d = self.ok("GET", "/api/jobs")
        self.assertIn("settings_error", d["scheduler"])
        self.assertTrue(all(j["enabled"] for j in d["jobs"]))
        with mock.patch.object(fx, "http_get", stub(ECB_XML)):
            self.ok("POST", "/api/jobs/fx-refresh/run", None, 202)
            st = self.wait("fx-refresh")
        self.assertEqual(st["last_result"]["status"], "ok")
        with open(path) as f:
            self.assertEqual(f.read(), "{ not json")  # never overwritten
        self.assertEqual(self.req("PATCH", "/api/jobs/fx-refresh", {"enabled": False})[0], 422)


class ServerLifecycleTests(unittest.TestCase):
    def test_scheduler_starts_with_the_server_and_stops_with_it(self):
        d = tempfile.mkdtemp(prefix="wanderlost-test-")
        try:
            srv = Server(d, WANDERLOST_SCHEDULER="on")
            sched = srv.httpd.app.scheduler
            self.assertTrue(sched.thread.is_alive())
            self.assertTrue(srv.request("GET", "/api/jobs")[1]["scheduler"]["active"])
            srv.stop()
            self.assertFalse(sched.thread.is_alive())
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_a_fresh_install_runs_nothing_at_start(self):
        d = tempfile.mkdtemp(prefix="wanderlost-test-")
        try:
            s = scheduler.Scheduler(Store(d), [scheduler.Job("a", "A", "", lambda: "x", time_of_day="06:00"),
                                               scheduler.Job("b", "B", "", lambda: "x", interval_minutes=60)])
            self.assertEqual(s.due(), [])
        finally:
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
