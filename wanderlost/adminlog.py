"""The admin panel's records: sign-ins, audit, issues, outbound calls, health.

Standard library only, and deliberately light: no threads of its own, no
database, nothing read on a hot path.

Files, in DATA_DIR/admin/ (folder 700, files 600; not in the full backup):

    logins.jsonl   every sign-in attempt          one JSON object per line
    audit.jsonl    significant actions             "
    issues.jsonl   errors from handlers and jobs   "
    services.json  outbound-call counters and the recent calls (a snapshot)

Every log is bounded. A line is appended with one write() and no fsync
(these events are rare). When a log passes MAX_ENTRIES lines or MAX_BYTES,
it is cut to TRIM_TO of both caps, oldest lines first (so trimming happens
once per few hundred appends, not on every one).

Outbound calls are counted in memory (ServiceLog: a few integers per
service and a deque of RECENT_CALLS) and written to services.json in a
batch: by the scheduler's existing loop (Scheduler.on_tick, every POLL
seconds, and only when something changed), when the panel is read, and at
shutdown. The counting happens at each module's network seam, around the
function tests replace, so a stubbed call is counted like a real one.

Map tiles are NOT counted: the visitor's browser fetches them straight from
the tile providers; the server never sees those requests.
"""

import collections
import contextlib
import json
import os
import re
import resource
import shutil
import sys
import tempfile
import threading
import time

DIR = "admin"
MAX_ENTRIES = 1000
MAX_BYTES = 1 << 20
TRIM_TO = 0.8
SHOW = 200            # entries per log the panel returns
RECENT_CALLS = 200    # outbound calls kept in the recent list
MAX_TEXT = 300        # characters kept of a message or an error
SIZE_WALK_LIMIT = 200000  # files counted for the data-dir size before giving up

IMPORT_TIME = time.time()

# Outbound services, in the order the panel lists them.
SERVICES = {
    "aeroapi": "FlightAware AeroAPI (flight lookups)",
    "wikimedia": "Wikimedia Commons (photo search and download)",
    "wikipedia": "Wikipedia (photo candidates, descriptions)",
    "google": "Google Places (photos, place search)",
    "nominatim": "OpenStreetMap Nominatim (place search)",
    "ecb": "European Central Bank (exchange rates)",
    "oidc": "Identity provider (OIDC)",
    "immich": "Immich (photo library)",
    "other": "Other",
}


def now_iso(t=None):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() if t is None else t))


def short(text, limit=MAX_TEXT):
    text = text if isinstance(text, str) else repr(text)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _note(msg):
    if not os.environ.get("WANDERLOST_QUIET"):
        sys.stderr.write("adminlog: %s\n" % msg)


def _write_private(path, data):
    """Write bytes to path through a temp file in the same folder (mode
    600) and an atomic rename. No fsync: these are records, not trips."""
    d = os.path.dirname(path)
    fd, tmp = tempfile.mkstemp(prefix=".admin-", suffix=".tmp", dir=d)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ---------------------------------------------------------------------------
# Bounded JSONL logs
# ---------------------------------------------------------------------------

class BoundedLog:
    def __init__(self, path, max_entries=MAX_ENTRIES, max_bytes=MAX_BYTES):
        self.path = path
        self.max_entries, self.max_bytes = max_entries, max_bytes
        self.lock = threading.Lock()
        self.lines = None  # counted on the first append, then tracked

    def append(self, rec):
        """Add one record. Never raises: a record that cannot be written
        is noted on stderr and dropped (it must not break a sign-in)."""
        data = (json.dumps(rec, ensure_ascii=False, separators=(",", ":"), default=str) + "\n").encode("utf-8")
        with self.lock:
            try:
                os.makedirs(os.path.dirname(self.path), mode=0o700, exist_ok=True)
                fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
                try:
                    os.write(fd, data)
                    size = os.fstat(fd).st_size
                finally:
                    os.close(fd)
                self.lines = self._count() if self.lines is None else self.lines + 1
                if self.lines > self.max_entries or size > self.max_bytes:
                    self._trim()
            except OSError as e:
                _note("could not write %s: %s" % (os.path.basename(self.path), e))

    def _read_lines(self):
        try:
            with open(self.path, "rb") as f:
                return f.read().splitlines()
        except FileNotFoundError:
            return []

    def _count(self):
        return len(self._read_lines())

    def _trim(self):
        lines = self._read_lines()
        keep = lines[-int(self.max_entries * TRIM_TO):]
        budget = int(self.max_bytes * TRIM_TO)
        total = sum(len(x) + 1 for x in keep)
        start = 0
        while start < len(keep) and total > budget:
            total -= len(keep[start]) + 1
            start += 1
        keep = keep[start:]
        _write_private(self.path, b"".join(x + b"\n" for x in keep))
        self.lines = len(keep)

    def entries(self):
        """Every retained record, oldest first (the file is bounded)."""
        with self.lock:
            lines = self._read_lines()
        out = []
        for line in lines:
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if isinstance(rec, dict):
                out.append(rec)
        return out


# ---------------------------------------------------------------------------
# Outbound calls
# ---------------------------------------------------------------------------

_ctx = threading.local()


@contextlib.contextmanager
def context(label):
    """Name what the calls made inside are for ("photo sync", "title
    photo"...): the operation in the service log."""
    prev = getattr(_ctx, "label", None)
    _ctx.label = label
    try:
        yield
    finally:
        _ctx.label = prev


def current_context():
    return getattr(_ctx, "label", None)


_HTTP_RE = re.compile(r"HTTP (\d{3})")


def status_of(exc):
    """The HTTP status an exception stands for, when it says."""
    for attr in ("status", "http_status", "code"):
        v = getattr(exc, attr, None)
        if isinstance(v, int) and not isinstance(v, bool) and 100 <= v <= 599:
            return v
    m = _HTTP_RE.search(str(exc))
    return int(m.group(1)) if m else None


class ServiceLog:
    """Per-service counters and the recent calls, in memory; flush() writes
    them to services.json when anything changed."""

    def __init__(self):
        self.lock = threading.Lock()
        self.path = None
        self._reset()

    def _reset(self):
        self.counters = {}
        self.recent = collections.deque(maxlen=RECENT_CALLS)
        self.since = now_iso()
        self.dirty = False

    def bind(self, data_dir):
        """Persist to (and start from) DATA_DIR/admin/services.json."""
        path = os.path.join(data_dir, DIR, "services.json")
        with self.lock:
            self._reset()
            self.path = path
            try:
                with open(path, encoding="utf-8") as f:
                    saved = json.load(f)
            except (OSError, ValueError):
                saved = None
            if isinstance(saved, dict):
                if isinstance(saved.get("since"), str):
                    self.since = saved["since"]
                for name, c in (saved.get("counters") or {}).items():
                    if name in SERVICES and isinstance(c, dict):
                        self.counters[name] = self._blank()
                        self.counters[name].update({k: c.get(k) for k in self.counters[name] if k in c})
                for r in (saved.get("recent") or [])[-RECENT_CALLS:]:
                    if isinstance(r, dict):
                        self.recent.append(r)

    @staticmethod
    def _blank():
        return {"calls": 0, "ok": 0, "failed": 0, "last_at": None, "last_ok": None,
                "last_status": None, "last_error": None, "last_operation": None}

    def record(self, service, operation, ok, duration_s, status=None, error=None):
        service = service if service in SERVICES else "other"
        stamp = now_iso()
        rec = {"t": stamp, "service": service, "operation": short(operation or "", 80),
               "ms": int(round(duration_s * 1000)), "ok": bool(ok), "status": status}
        if error:
            rec["error"] = short(error, 200)
        with self.lock:
            c = self.counters.get(service)
            if c is None:
                c = self.counters[service] = self._blank()
            c["calls"] += 1
            c["ok" if ok else "failed"] += 1
            c.update(last_at=stamp, last_ok=bool(ok), last_status=status, last_error=rec.get("error"),
                     last_operation=rec["operation"])
            self.recent.append(rec)
            self.dirty = True

    @contextlib.contextmanager
    def call(self, service, operation=None):
        """Time and count one outbound call. The body may set out["status"],
        out["ok"] (default: no exception) and out["error"]. An exception is a
        failed call (its HTTP status taken from it when it carries one)."""
        op = operation or "request"
        ctx = current_context()
        if ctx:
            op = "%s · %s" % (ctx, op)
        out = {}
        t0 = time.monotonic()
        try:
            yield out
        except BaseException as e:
            self.record(service, op, False, time.monotonic() - t0, out.get("status") or status_of(e),
                        out.get("error") or str(e) or type(e).__name__)
            raise
        self.record(service, op, out.get("ok", True), time.monotonic() - t0, out.get("status"), out.get("error"))

    def flush(self):
        with self.lock:
            if not self.dirty or not self.path:
                return False
            snap = {"since": self.since, "counters": self.counters, "recent": list(self.recent)}
            data = json.dumps(snap, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            path = self.path
            self.dirty = False
        try:
            os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
            _write_private(path, data)
            return True
        except OSError as e:
            with self.lock:
                self.dirty = True
            _note("could not write services.json: %s" % e)
            return False

    def view(self):
        with self.lock:
            return {"since": self.since,
                    "counters": {k: dict(v) for k, v in self.counters.items()},
                    "recent": list(reversed(self.recent))}


# The one process-wide service log: the network seams are module functions
# (photos.http_get, fx.http_get...), so the counter is too. App binds it to
# its data directory.
services = ServiceLog()


def classify_url(url):
    """(service, operation) for a URL sent through photos.request()."""
    m = re.match(r"^[a-z]+://([^/:?#]+)", url or "", re.I)
    host = (m.group(1) if m else "").lower()
    if host == "upload.wikimedia.org":
        return "wikimedia", "download"
    if host.endswith("wikimedia.org"):
        return "wikimedia", "search"
    if host.endswith("wikipedia.org"):
        return "wikipedia", "search"
    if host.endswith("googleapis.com"):
        return "google", "download" if "/media" in url else "search"
    if "nominatim" in host:
        return "nominatim", "search"
    return "other", "request"


# ---------------------------------------------------------------------------
# The panel's records, for one App
# ---------------------------------------------------------------------------

class AdminLog:
    def __init__(self, data_dir):
        self.dir = os.path.join(data_dir, DIR)
        self.logins = BoundedLog(os.path.join(self.dir, "logins.jsonl"))
        self.audit_log = BoundedLog(os.path.join(self.dir, "audit.jsonl"))
        self.issues = BoundedLog(os.path.join(self.dir, "issues.jsonl"))
        services.bind(data_dir)

    def login(self, username, ip, method, result, second_factor=None, reason=None, peer=None):
        rec = {"t": now_iso(), "username": short(username or "", 80), "ip": ip, "method": method,
               "result": result}
        if peer and peer != ip:
            rec["peer"] = peer
        if second_factor:
            rec["second_factor"] = second_factor
        if reason:
            rec["reason"] = short(reason, 160)
        self.logins.append(rec)

    def audit(self, actor, action, target=None, detail=None, ip=None):
        """actor: {"id", "name"}. detail: a small dict of non-secret facts."""
        rec = {"t": now_iso(), "actor": actor, "action": action}
        if target is not None:
            rec["target"] = short(str(target), 120)
        if detail:
            rec["detail"] = detail
        if ip:
            rec["ip"] = ip
        self.audit_log.append(rec)

    def issue(self, source, message, level="error"):
        self.issues.append({"t": now_iso(), "level": level, "source": short(source, 60), "message": short(message)})

    # -- the panel's reads ----------------------------------------------------

    @staticmethod
    def _recent(entries):
        return list(reversed(entries[-SHOW:]))

    def logins_view(self):
        e = self.logins.entries()
        return {"retained": len(e), "cap": MAX_ENTRIES,
                "totals": {"success": sum(1 for r in e if r.get("result") == "success"),
                           "failure": sum(1 for r in e if r.get("result") == "failure"),
                           "pending": sum(1 for r in e if r.get("result") == "pending")},
                "entries": self._recent(e)}

    def audit_view(self):
        e = self.audit_log.entries()
        by = collections.Counter(r.get("action") for r in e)
        return {"retained": len(e), "cap": MAX_ENTRIES, "totals": dict(by.most_common()), "entries": self._recent(e)}

    def issues_view(self):
        e = self.issues.entries()
        by = collections.Counter(r.get("level") for r in e)
        return {"retained": len(e), "cap": MAX_ENTRIES, "totals": dict(by), "entries": self._recent(e)}

    def services_view(self, expected, basemaps):
        services.flush()
        v = services.view()
        rows = []
        for name, label in SERVICES.items():
            c = v["counters"].get(name)
            if c is None and name not in expected:
                continue
            rows.append(dict(c or ServiceLog._blank(), name=name, label=label, configured=name in expected))
        return {"since": v["since"], "services": rows, "recent": v["recent"][:SHOW],
                "tiles": {"note": "Map tiles are fetched by each visitor's browser directly from the tile "
                                  "providers, not by this server, so the server has no tile statistics.",
                          "basemaps": [{"name": k, "url": b.get("url")} for k, b in basemaps.items()]}}


# ---------------------------------------------------------------------------
# Health and resources (sampled when asked)
# ---------------------------------------------------------------------------

def process_start_time():
    """When this process started (epoch seconds): from /proc on Linux,
    else when this module was imported."""
    try:
        with open("/proc/self/stat") as f:
            fields = f.read().rsplit(")", 1)[1].split()
        ticks = int(fields[19])  # field 22, starttime (fields here start at field 3)
        with open("/proc/stat") as f:
            btime = int(next(line for line in f if line.startswith("btime")).split()[1])
        return btime + ticks / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, IndexError, StopIteration):
        return IMPORT_TIME


PROCESS_START = process_start_time()


def _git_commit():
    """The commit checked out when this process started (None outside a git
    tree, e.g. in the container image)."""
    git = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".git")
    try:
        with open(os.path.join(git, "HEAD")) as f:
            head = f.read().strip()
        if not head.startswith("ref: "):
            return head[:40] or None
        ref = head[5:]
        try:
            with open(os.path.join(git, ref)) as f:
                return f.read().strip()[:40] or None
        except OSError:
            with open(os.path.join(git, "packed-refs")) as f:
                for line in f:
                    parts = line.split()
                    if len(parts) == 2 and parts[1] == ref:
                        return parts[0][:40]
    except OSError:
        pass
    return None


COMMIT = _git_commit()


def memory():
    """Resident memory of this process, in bytes: now and peak."""
    out = {"rss": None, "peak": None}
    try:
        with open("/proc/self/status") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    out["rss"] = int(line.split()[1]) * 1024
                elif line.startswith("VmHWM:"):
                    out["peak"] = int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    if out["peak"] is None:
        out["peak"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024  # Linux: kB
    return out


def dir_size(path, limit=SIZE_WALK_LIMIT):
    """(bytes, files, complete): the data directory's size, giving up after
    `limit` files so a huge folder cannot make the panel slow."""
    total = files = 0
    for root, dirs, names in os.walk(path):
        for n in names:
            try:
                total += os.lstat(os.path.join(root, n)).st_size
            except OSError:
                continue
            files += 1
            if files >= limit:
                return total, files, False
    return total, files, True


def resources(data_dir):
    size, files, complete = dir_size(data_dir)
    try:
        du = shutil.disk_usage(data_dir)
        disk = {"total": du.total, "used": du.used, "free": du.free}
    except OSError as e:
        disk = {"error": str(e)}
    return {"sampled_at": now_iso(), "memory": memory(),
            "data_dir": {"bytes": size, "files": files, "complete": complete}, "disk": disk}
