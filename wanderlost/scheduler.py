"""The built-in scheduler: background jobs that keep WanderLost current on its own.

One daemon thread in the server process wakes every POLL seconds and starts
each enabled job that is due, in a thread of its own. No cron, inside or
outside a container. Jobs are plain callables supplied by the server
(see server.JOBS); each returns a short result or raises.

Configuration and state live in DATA_DIR/settings.json under "scheduler",
one object per job:

    "scheduler": {
      "fx-refresh": {"enabled": true, "time_of_day": "06:00",
                     "last_run_at": "2026-12-03T06:00:04+01:00",
                     "last_result": {"status": "ok", "message": "...", ...}},
      "photo-sync": {"enabled": true, "interval_minutes": 720, ...}
    }

A job runs daily at "time_of_day" (HH:MM, the server's local time), or every
"interval_minutes" when that is set (it takes precedence). With no
settings at all, every job uses its default schedule and is enabled.

When is a job due? Daily: its most recent HH:MM is later than its last run.
Interval: its last run is at least the interval ago. A job that has never
run counts from the moment the scheduler started, so a fresh install does
not fire everything at start-up; a missed run (the server was off at 03:00)
is caught up once, at the next start.

Safety:
  - a job never overlaps itself (scheduled or "Run now");
  - a failure is recorded in the job's last_result, never raised into the
    scheduler loop or a request, and the loop itself survives anything;
  - malformed settings (bad JSON, bad values) fall back to the defaults;
    a settings.json that is not JSON is never overwritten (results are then
    kept in memory and reported by GET /api/jobs).
"""

import datetime as _dt
import os
import re
import sys
import threading
import time

from .store import StoreError

POLL = 30.0                 # seconds between checks
MIN_INTERVAL = 5            # minutes
MAX_INTERVAL = 7 * 24 * 60  # minutes
MAX_MESSAGE = 500
TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
STATUSES = ("ok", "partial", "failed")


def log(msg):
    if not os.environ.get("WANDERLOST_QUIET"):
        sys.stderr.write("scheduler: %s\n" % msg)


class Job:
    """A schedulable job: a name, its default schedule and the callable.

    run() returns a message string, or (status, message) where status is
    "ok" or "partial"; raising marks the run "failed"."""

    def __init__(self, name, title, description, run, time_of_day=None, interval_minutes=None):
        self.name, self.title, self.description, self.run = name, title, description, run
        self.default = {"enabled": True, "time_of_day": time_of_day, "interval_minutes": interval_minutes}


def now_local():
    """An aware datetime in the server's local zone."""
    return _dt.datetime.now().astimezone()


def iso(t):
    return t.replace(microsecond=0).isoformat() if t else None


def parse_iso(s):
    """An aware datetime from an ISO string, or None."""
    if not isinstance(s, str) or not s:
        return None
    try:
        t = _dt.datetime.fromisoformat(s)
    except ValueError:
        return None
    return t if t.tzinfo else t.astimezone()


# ---------------------------------------------------------------------------
# The "scheduler" settings namespace
# ---------------------------------------------------------------------------

def _valid_interval(v):
    return isinstance(v, int) and not isinstance(v, bool) and MIN_INTERVAL <= v <= MAX_INTERVAL


def _result_from_disk(v):
    if not isinstance(v, dict) or v.get("status") not in STATUSES:
        return None
    out = {"status": v["status"], "message": v.get("message") if isinstance(v.get("message"), str) else ""}
    for k in ("started_at", "finished_at", "trigger"):
        if isinstance(v.get(k), str):
            out[k] = v[k]
    if isinstance(v.get("duration_s"), (int, float)) and not isinstance(v.get("duration_s"), bool):
        out["duration_s"] = v["duration_s"]
    return out


def normalise_job(raw, job):
    """Lenient: one job's settings from whatever is on disk."""
    out = dict(job.default, last_run_at=None, last_result=None)
    if not isinstance(raw, dict):
        return out
    if isinstance(raw.get("enabled"), bool):
        out["enabled"] = raw["enabled"]
    if _valid_interval(raw.get("interval_minutes")):
        out["interval_minutes"], out["time_of_day"] = raw["interval_minutes"], None
    elif isinstance(raw.get("time_of_day"), str) and TIME_RE.match(raw["time_of_day"].strip()):
        out["time_of_day"], out["interval_minutes"] = raw["time_of_day"].strip(), None
    if parse_iso(raw.get("last_run_at")):
        out["last_run_at"] = raw["last_run_at"]
    out["last_result"] = _result_from_disk(raw.get("last_result"))
    return out


def normalise(raw, jobs):
    """The whole namespace: every known job, defaults filled in. Keys for
    jobs this version does not know are dropped from the answer only."""
    raw = raw if isinstance(raw, dict) else {}
    return {j.name: normalise_job(raw.get(j.name), j) for j in jobs}


def validate_patch(name, patch, jobs):
    """Strict: a client's change to one job. Only the schedule and the
    on/off switch are writable; run state belongs to the scheduler."""
    known = {j.name for j in jobs}
    if name not in known:
        raise StoreError(404, "no job named %r (known: %s)" % (name, ", ".join(sorted(known))))
    if not isinstance(patch, dict) or not patch:
        raise StoreError(400, "send an object with enabled, time_of_day or interval_minutes")
    out = {}
    for key, value in patch.items():
        if key == "enabled":
            if not isinstance(value, bool):
                raise StoreError(400, "enabled must be true or false")
        elif key == "time_of_day":
            if not isinstance(value, str) or not TIME_RE.match(value.strip()):
                raise StoreError(400, "time_of_day must be HH:MM (24-hour, server local time)")
            value = value.strip()
        elif key == "interval_minutes":
            if value is not None and not _valid_interval(value):
                raise StoreError(400, "interval_minutes must be a whole number from %d to %d, or null"
                                 % (MIN_INTERVAL, MAX_INTERVAL))
        elif key in ("last_run_at", "last_result"):
            raise StoreError(400, "%s is recorded by the scheduler and cannot be set" % key)
        else:
            raise StoreError(400, "unknown job setting %r" % key)
        out[key] = value
    if out.get("time_of_day") and out.get("interval_minutes"):
        raise StoreError(400, "give time_of_day or interval_minutes, not both")
    return out


def apply_patch(current_raw, name, patch, jobs):
    """Merge a validated patch into the namespace as stored (raw), so the
    file keeps a readable shape. Returns the new raw namespace."""
    patch = validate_patch(name, patch, jobs)
    ns = dict(current_raw) if isinstance(current_raw, dict) else {}
    job = next(j for j in jobs if j.name == name)
    cur = normalise_job(ns.get(name), job)
    entry = {"enabled": cur["enabled"]}
    if "time_of_day" in patch:
        entry["time_of_day"] = patch["time_of_day"]
    elif "interval_minutes" in patch and patch["interval_minutes"] is not None:
        entry["interval_minutes"] = patch["interval_minutes"]
    elif "interval_minutes" in patch:  # null: back to the daily default
        entry["time_of_day"] = job.default["time_of_day"] or "03:00"
    elif cur["interval_minutes"]:
        entry["interval_minutes"] = cur["interval_minutes"]
    else:
        entry["time_of_day"] = cur["time_of_day"]
    if "enabled" in patch:
        entry["enabled"] = patch["enabled"]
    entry["last_run_at"] = cur["last_run_at"]
    entry["last_result"] = cur["last_result"]
    ns[name] = entry
    return ns


# ---------------------------------------------------------------------------
# Due-time arithmetic (pure: tests drive it with fixed clocks)
# ---------------------------------------------------------------------------

def last_slot(now, hhmm):
    """The most recent local HH:MM at or before `now` (an aware datetime)."""
    h, m = (int(x) for x in hhmm.split(":"))
    naive = now.astimezone().replace(tzinfo=None)
    slot = naive.replace(hour=h, minute=m, second=0, microsecond=0)
    if slot > naive:
        slot -= _dt.timedelta(days=1)
    return slot.astimezone()  # interpreted as local time (DST-correct)


def next_run(cfg, now, started):
    """When the job will next start (aware datetime), or None when disabled."""
    if not cfg["enabled"]:
        return None
    last = parse_iso(cfg["last_run_at"]) or started
    if cfg["interval_minutes"]:
        return max(now, last + _dt.timedelta(minutes=cfg["interval_minutes"]))
    if is_due(cfg, now, started):
        return now
    return last_slot(now, cfg["time_of_day"]) + _dt.timedelta(days=1)


def is_due(cfg, now, started):
    """Should an enabled job start now? `started` is when the scheduler
    started: the baseline for a job that has never run."""
    if not cfg["enabled"]:
        return False
    last = parse_iso(cfg["last_run_at"]) or started
    if cfg["interval_minutes"]:
        return now - last >= _dt.timedelta(minutes=cfg["interval_minutes"])
    return last_slot(now, cfg["time_of_day"]) > last


# ---------------------------------------------------------------------------
# The scheduler
# ---------------------------------------------------------------------------

class Scheduler:
    def __init__(self, store, jobs, clock=now_local, poll=POLL, on_tick=None, on_issue=None):
        self.store = store
        # Hooks for the admin panel (adminlog.py): on_tick() runs once per
        # loop pass (the service log's batched flush rides this thread
        # rather than a thread of its own); on_issue(source, message, level)
        # hears about failed and partial runs and the loop's own troubles.
        self.on_tick = on_tick
        self.on_issue = on_issue
        self.jobs = list(jobs)
        self.by_name = {j.name: j for j in self.jobs}
        self.clock = clock
        self.poll = poll
        self.started = clock()
        self.locks = {j.name: threading.Lock() for j in self.jobs}
        self.memory = {}        # name -> {"last_run_at", "last_result"} from this process
        self.mem_lock = threading.Lock()
        self.thread = None
        self.stop_event = threading.Event()
        self.settings_error = ""

    # -- configuration + state --------------------------------------------

    def config(self):
        """Every job's settings, falling back to defaults for anything
        malformed (including a settings.json that is not JSON)."""
        try:
            raw = self.store._settings_raw()
            self.settings_error = ""
        except StoreError as e:
            raw = None
            self.settings_error = e.message
        except OSError as e:
            raw = None
            self.settings_error = "settings.json could not be read (%s)" % e.strerror
        ns = raw.get("scheduler") if isinstance(raw, dict) else None
        cfg = normalise(ns, self.jobs)
        with self.mem_lock:
            for name, state in self.memory.items():
                if name in cfg:
                    cfg[name].update(state)
        return cfg

    def running(self, name):
        return self.locks[name].locked()

    def states(self):
        """The answer for GET /api/jobs."""
        now = self.clock()
        cfg = self.config()
        active = bool(self.thread and self.thread.is_alive())
        out = []
        for j in self.jobs:
            c = cfg[j.name]
            nxt = next_run(c, now, self.started) if active else None
            out.append({
                "name": j.name, "title": j.title, "description": j.description,
                "enabled": c["enabled"], "time_of_day": c["time_of_day"], "interval_minutes": c["interval_minutes"],
                "last_run_at": c["last_run_at"], "last_result": c["last_result"],
                "running": self.running(j.name), "next_run_at": iso(nxt),
            })
        info = {"active": active, "now": iso(now), "timezone": now.tzname() or "", "poll_seconds": self.poll}
        if self.settings_error:
            info["settings_error"] = self.settings_error
        return {"scheduler": info, "jobs": out}

    def job_state(self, name):
        return next(j for j in self.states()["jobs"] if j["name"] == name)

    def _record(self, name, started_at, result):
        state = {"last_run_at": iso(started_at), "last_result": result}
        with self.mem_lock:
            self.memory[name] = state

        def put(ns):
            ns = dict(ns) if isinstance(ns, dict) else {}
            entry = dict(ns.get(name)) if isinstance(ns.get(name), dict) else {}
            if not entry:  # first record: write the job's effective schedule too, so the file is self-explanatory
                cur = normalise_job(None, self.by_name[name])
                entry = {k: v for k, v in cur.items() if k in ("enabled", "time_of_day", "interval_minutes") and v is not None}
            entry.update(state)
            ns[name] = entry
            return ns
        try:
            self.store.update_settings_section("scheduler", put)
        except Exception as e:  # unreadable settings.json, full disk...: memory keeps the result
            log("could not save the %s result: %s" % (name, getattr(e, "message", e)))
            self._issue("scheduler", "could not save the %s result: %s" % (name, getattr(e, "message", e)))

    # -- running ----------------------------------------------------------

    def run_job(self, name, trigger="manual"):
        """Run one job now in this thread. Returns its result, or None when
        it is already running (no overlap). Never raises for a job failure."""
        lock = self.locks[name]
        if not lock.acquire(blocking=False):
            return None
        try:
            return self._run_locked(name, trigger)
        finally:
            lock.release()

    def _run_locked(self, name, trigger):
        job = self.by_name[name]
        started_at = self.clock()
        t0 = time.monotonic()
        try:
            out = job.run()
            status, message = out if isinstance(out, tuple) else ("ok", out)
            if status not in STATUSES:
                status = "ok"
        except Exception as e:
            status = "failed"
            message = getattr(e, "message", None) or str(e) or type(e).__name__
            log("job %s failed: %r" % (name, e))
        result = {"status": status, "message": str(message or "")[:MAX_MESSAGE], "trigger": trigger,
                  "started_at": iso(started_at), "finished_at": iso(self.clock()),
                  "duration_s": round(time.monotonic() - t0, 1)}
        self._record(name, started_at, result)
        if status != "ok":
            self._issue("job " + name, result["message"] or status, "error" if status == "failed" else "warning")
        return result

    def start_job(self, name, trigger="manual"):
        """Start a job in a background thread. False when it is already
        running. The lock is taken here, so two quick triggers cannot both
        start it."""
        lock = self.locks[name]
        if not lock.acquire(blocking=False):
            return False

        def work():
            try:
                self._run_locked(name, trigger)
            except BaseException as e:  # pragma: no cover - _run_locked does not raise
                log("%s crashed: %r" % (name, e))
            finally:
                lock.release()
        threading.Thread(target=work, name="wanderlost-job-" + name, daemon=True).start()
        return True

    def due(self, now=None):
        """Names of the jobs that should start now (enabled, due, not running)."""
        now = now or self.clock()
        cfg = self.config()
        return [j.name for j in self.jobs if not self.running(j.name) and is_due(cfg[j.name], now, self.started)]

    def _issue(self, source, message, level="error"):
        if self.on_issue:
            try:
                self.on_issue(source, message, level)
            except Exception as e:  # the record must never break a job
                log("could not record an issue: %r" % (e,))

    def tick(self, now=None):
        """One scheduler pass: start every due job. Returns the names started."""
        started = []
        for name in self.due(now):
            if self.start_job(name, trigger="schedule"):
                started.append(name)
        return started

    def loop(self):
        while not self.stop_event.wait(self.poll):
            try:
                self.tick()
            except Exception as e:  # the loop must outlive any surprise
                log("tick failed: %r" % (e,))
                self._issue("scheduler", "tick failed: %r" % (e,))
            if self.on_tick:
                try:
                    self.on_tick()
                except Exception as e:
                    log("tick hook failed: %r" % (e,))

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.stop_event.clear()
        self.thread = threading.Thread(target=self.loop, name="wanderlost-scheduler", daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=5)
