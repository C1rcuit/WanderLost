"""Flight tracking: the one shared lookup layer under the Flights tab
(built as phase E1; the tab itself is flightlog.py + flightsclaude.js).
Nothing else in the app may call FlightAware.

A provider abstraction with one adapter (FlightAware AeroAPI), a
per-flight snapshot store under DATA_DIR/flights, snapshot diffing with
an event log, an adaptive polling cadence, and auto-registration from
trips' flight records.

Dormancy is a hard rule: without a key (WANDERLOST_FLIGHTAWARE_KEY) no
network call is ever attempted — the tab explains itself, the scheduler
job reports "not configured", and the rest of the app is untouched.

Polling is deliberately frugal because AeroAPI's personal tier is
pay-as-you-go with a small free monthly allowance: a lookup writes a
new snapshot only when something material changed, far-out flights are
checked rarely, polling stops a day and a half after departure, and
per-day and per-month counters with hard caps keep the allowance safe. All network access goes through one injectable function
so tests run entirely on recorded fixtures.
"""

import datetime as _dt
import json
import os
import re
import threading
import urllib.error
import urllib.parse
import urllib.request

from . import adminlog

AEROAPI_BASE = "https://aeroapi.flightaware.com/aeroapi"

# Cost rails. At roughly $0.005 a lookup the free monthly allowance
# (~$5) buys about a thousand lookups; the monthly cap (900, ~$4.50)
# keeps the tracker permanently inside that allowance, the daily cap
# keeps a single heavy travel day from eating the month, and the
# per-run cap keeps one scheduler pass polite. FlightAware itself
# offers no spending cap on the personal tier, so these are the cap.
DAILY_CAP = 300
MONTHLY_CAP = 900
PER_RUN_CAP = 8

TERMINAL_STATES = ("arrived", "cancelled")

# One lock for every write under DATA_DIR/flights and for the cap check
# that comes before a lookup. Request threads (refresh, the sync on read)
# and the scheduler's flight-watch thread share these files; without it
# two writers can collide on the temp file, and two lookups can each see
# the last unit of quota as free.
_LOCK = threading.RLock()

# Snapshot fields whose change is worth a history entry and an event.
MATERIAL_FIELDS = (
    "status", "origin", "destination",
    "scheduled_departure", "estimated_departure", "actual_departure",
    "scheduled_arrival", "estimated_arrival", "actual_arrival",
    "departure_terminal", "departure_gate", "arrival_terminal", "arrival_gate",
    "baggage_claim", "tail", "aircraft_type", "codeshare_of",
    "inbound_ident", "inbound_origin", "inbound_status",
)

# Best-effort carrier resolution for building AeroAPI idents from what
# trips carry: a name or an IATA code in `airline`, digits in
# `flight_number`. Unknown carriers fall back to the raw value, and the
# lookup simply reports "not found" — it never guesses a flight.
NAME_TO_IATA = {
    "american airlines": "AA", "american": "AA",
    "delta": "DL", "delta air lines": "DL",
    "united": "UA", "united airlines": "UA",
    "southwest": "WN", "southwest airlines": "WN",
    "jetblue": "B6", "alaska": "AS", "alaska airlines": "AS",
    "frontier": "F9", "spirit": "NK", "hawaiian": "HA",
    "british airways": "BA", "lufthansa": "LH", "air france": "AF",
    "klm": "KL", "virgin atlantic": "VS", "aer lingus": "EI",
    "ryanair": "FR", "easyjet": "U2", "volotea": "V7",
    "ita airways": "AZ", "ita": "AZ", "alitalia": "AZ",
    "aegean": "A3", "aegean airlines": "A3", "olympic air": "OA",
    "sky express": "GQ", "vueling": "VY", "iberia": "IB",
    "tap": "TP", "tap air portugal": "TP", "sas": "SK",
    "finnair": "AY", "norwegian": "DY", "wizz air": "W6",
    "turkish airlines": "TK", "emirates": "EK", "qatar airways": "QR",
    "air canada": "AC", "aeromexico": "AM", "copa": "CM",
    "latam": "LA", "avianca": "AV", "qantas": "QF",
    "air new zealand": "NZ", "singapore airlines": "SQ",
    "cathay pacific": "CX", "ana": "NH", "jal": "JL",
    "japan airlines": "JL", "korean air": "KE",
}
IATA_TO_ICAO = {
    "AA": "AAL", "DL": "DAL", "UA": "UAL", "WN": "SWA", "B6": "JBU",
    "AS": "ASA", "F9": "FFT", "NK": "NKS", "HA": "HAL", "BA": "BAW",
    "LH": "DLH", "AF": "AFR", "KL": "KLM", "VS": "VIR", "EI": "EIN",
    "FR": "RYR", "U2": "EZY", "V7": "VOE", "AZ": "ITY", "A3": "AEE",
    "GQ": "SEH", "VY": "VLG", "IB": "IBE", "TP": "TAP", "SK": "SAS",
    "AY": "FIN", "DY": "NAX", "W6": "WZZ", "TK": "THY", "EK": "UAE",
    "QR": "QTR", "AC": "ACA", "AM": "AMX", "CM": "CMP", "LA": "LAN",
    "AV": "AVA", "QF": "QFA", "NZ": "ANZ", "SQ": "SIA", "CX": "CPA",
    "NH": "ANA", "JL": "JAL", "KE": "KAL", "OA": "OAL",
}


def build_ident(airline, flight_number):
    """The AeroAPI ident for a trip/manual flight record, or None when
    there is no flight number to look up. 'AA' + '110' -> 'AAL110';
    'Volotea' + '7142' -> 'VOE7142'."""
    num = re.sub(r"\D", "", str(flight_number or ""))
    if not num:
        return None
    a = str(airline or "").strip()
    if re.fullmatch(r"[A-Za-z0-9]{2,3}", a):
        code = a.upper()
    else:
        code = NAME_TO_IATA.get(a.lower(), "")
        if not code:
            # A flight_number like "EX 101" carries its own code.
            m = re.match(r"\s*([A-Za-z]{2})\s*\d", str(flight_number or ""))
            code = m.group(1).upper() if m else ""
    if not code:
        return None
    return IATA_TO_ICAO.get(code, code) + num


def flight_id(ident, date):
    return "%s-%s" % (ident, date)


# ---------------------------------------------------------------------------
# Shared and per-owner records (audit M1, 2026-12-07)
#
# The shared record of a flight is DATA_DIR/flights/<IDENT>-<DATE>.json. Only
# sync_from_trips creates it (no owner, with a trip link), and only an
# AeroAPI lookup writes its snapshot. Hand-added and imported flights are
# the account's own: <IDENT>-<DATE>.o-<12 hex>.json, carrying `owner` and
# `source` ("hand" | "import"). They never take the shared id, so they can
# neither block a trip's sync nor stand in for a trip flight's status, and
# they show only to their owner (and admins, who see every trip).
#
# `aeroapi_at` is set by refresh_record on a successful lookup and nowhere
# else (the import strips it). A shared record carrying it supersedes every
# per-owner record of the same flight: they are kept on disk, untouched,
# but their owners see the shared record's live data in their place.
# ---------------------------------------------------------------------------

OWNED_RE = re.compile(r"^(.+)\.o-[0-9a-f]{12}$")


def owned_id(base, owner):
    """The per-owner record id for flight `base` (IDENT-DATE) and `owner`."""
    import hashlib
    return "%s.o-%s" % (base, hashlib.sha256(str(owner).encode("utf-8")).hexdigest()[:12])


def base_id(fid):
    """IDENT-DATE for a shared or a per-owner record id."""
    m = OWNED_RE.match(fid or "")
    return m.group(1) if m else fid


def is_owned(rec):
    """A per-owner (hand-added or imported) record, not the shared one."""
    return bool(OWNED_RE.match(rec.get("id") or ""))


def trusted_for(rec, viewer):
    """May this shared-id record's snapshot stand as a trip flight's status
    for `viewer`? Yes when AeroAPI wrote it, when it is a trip sync record
    (no owner: only lookups ever fill those), or when it is the viewer's own
    (an owned record at the shared id, from before per-owner ids)."""
    return bool(rec.get("aeroapi_at")) or not rec.get("owner") or rec.get("owner") == viewer


SUPERSEDED_FIELDS = ("snapshot", "history", "events", "last_checked",
                     "lookup_error", "lookup_note", "aeroapi_at")


def superseding(own, shared):
    """A per-owner record as its owner sees it: its own data, or, once the
    shared record of the same flight holds newer AeroAPI data, a copy with
    that live data in place (marked superseded). Nothing is written."""
    if not shared or not shared.get("aeroapi_at"):
        return own
    if own.get("aeroapi_at") and own["aeroapi_at"] > shared["aeroapi_at"]:
        return own
    view = dict(own)
    for k in SUPERSEDED_FIELDS:
        view[k] = shared.get(k)
    view["superseded_by"] = shared["id"]
    return view


# ---------------------------------------------------------------------------
# The store: one human-readable JSON file per tracked flight.
# ---------------------------------------------------------------------------

class FlightStore:
    def __init__(self, data_dir):
        self.dir = os.path.join(data_dir, "flights")
        os.makedirs(self.dir, exist_ok=True)

    def _path(self, fid):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", fid or ""):
            return None
        return os.path.join(self.dir, fid + ".json")

    def list(self):
        out = []
        for name in sorted(os.listdir(self.dir)):
            if name.endswith(".json") and not name.startswith("_"):
                rec = self.get(name[:-5])
                if rec:
                    out.append(rec)
        return out

    def get(self, fid):
        path = self._path(fid)
        if not path or not os.path.isfile(path):
            return None
        try:
            with open(path, encoding="utf-8") as f:
                rec = json.load(f)
        except (OSError, ValueError):
            return None
        return rec if isinstance(rec, dict) and rec.get("id") == fid else None

    def put(self, rec):
        path = self._path(rec["id"])
        tmp = path + ".tmp"
        with _LOCK:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(rec, f, indent=2, ensure_ascii=False)
                f.write("\n")
            os.replace(tmp, path)

    def add(self, rec):
        """Store a new record unless one with its id exists: the check and
        the write happen under one lock, so two concurrent adds of the same
        flight make one record. Returns the existing record, or None when
        `rec` was written."""
        with _LOCK:
            existing = self.get(rec["id"])
            if existing is not None:
                return existing
            self.put(rec)
            return None

    def create(self, rec):
        """Write `rec` only when no file of its id exists at all (not even
        one that does not parse): the flights import never replaces
        anything. True when written."""
        path = self._path(rec.get("id"))
        if not path:
            return False
        with _LOCK:
            if os.path.lexists(path):
                return False
            self.put(rec)
            return True

    def update(self, rec):
        """Write `rec` back only while its file still exists: a lookup that
        finishes after the flight was removed must not bring it back.
        True when written."""
        path = self._path(rec.get("id"))
        with _LOCK:
            if not path or not os.path.isfile(path):
                return False
            self.put(rec)
            return True

    def delete(self, fid):
        path = self._path(fid)
        with _LOCK:
            if path and os.path.isfile(path):
                os.unlink(path)
                return True
        return False

    # -- the per-day lookup counter (the cost rail) -------------------------
    def _usage_path(self):
        return os.path.join(self.dir, "_usage.json")

    def usage(self, today):
        month = today[:7]
        try:
            with open(self._usage_path(), encoding="utf-8") as f:
                u = json.load(f)
        except (OSError, ValueError):
            u = {}
        if not isinstance(u, dict):
            u = {}
        return {
            "date": today,
            "count": int(u.get("count") or 0) if u.get("date") == today else 0,
            "month": month,
            "month_count": int(u.get("month_count") or 0) if u.get("month") == month else 0,
        }

    def bump_usage(self, today, n=1):
        with _LOCK:
            u = self.usage(today)
            u["count"] += n
            u["month_count"] += n
            tmp = self._usage_path() + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(u, f, indent=2)
                f.write("\n")
            os.replace(tmp, self._usage_path())
            return u["count"]

    def reserve(self, today):
        """Claim one lookup against the caps before it is made: the check
        and the count happen under one lock, so concurrent callers can
        never overshoot a cap. Returns None when claimed, else the reason
        it was refused."""
        with _LOCK:
            u = self.usage(today)
            if u["month_count"] >= MONTHLY_CAP:
                return "monthly lookup cap reached (%d) — polling resumes next month" % MONTHLY_CAP
            if u["count"] >= DAILY_CAP:
                return "daily lookup cap reached (%d) — polling resumes tomorrow" % DAILY_CAP
            self.bump_usage(today, 1)
            return None


TRAVELER_CAPS = (("name", 80), ("seat", 8), ("group", 16))


def clean_traveler_fields(entry):
    """Validate and trim one traveler entry -> {user, name, seat, group}.
    Raises ValueError on any invalid field or type."""
    if not isinstance(entry, dict):
        raise ValueError("each traveler must be an object")
    uid = entry.get("user")
    if uid is not None and (not isinstance(uid, str) or not uid.strip()):
        raise ValueError("traveler user must be null or an account id")
    uid = uid.strip() if uid is not None else None
    out = {"user": uid}
    for field, cap in TRAVELER_CAPS:
        val = entry.get(field)
        if not isinstance(val, str):
            raise ValueError("traveler %s must be a string" % field)
        val = val.strip()
        if len(val) > cap:
            raise ValueError("traveler %s must be at most %d characters" % (field, cap))
        out[field] = val
    return out


def clean_stored_traveler(entry):
    """Normalise a stored traveler entry for read/compare without rewriting."""
    if not isinstance(entry, dict):
        return {"user": None, "name": "", "seat": "", "group": ""}
    uid = entry.get("user")
    return {
        "user": uid if isinstance(uid, str) and uid else None,
        "name": str(entry.get("name") or "").strip(),
        "seat": str(entry.get("seat") or "").strip(),
        "group": str(entry.get("group") or "").strip(),
    }


CONFIRMATION_CAP = 10
CONFIRMATION_RE = re.compile(r"[A-Z0-9-]*\Z")


def clean_confirmation(value):
    """Validate a booking confirmation code -> trimmed, upper-cased string
    ("" clears it). Raises ValueError when it is not a string, longer than
    CONFIRMATION_CAP, or holds anything but A-Z, 0-9 and '-'."""
    if not isinstance(value, str):
        raise ValueError("confirmation must be a string")
    code = value.strip().upper()
    if len(code) > CONFIRMATION_CAP:
        raise ValueError("confirmation must be at most %d characters" % CONFIRMATION_CAP)
    if not CONFIRMATION_RE.match(code):
        raise ValueError("confirmation may hold only letters, digits and '-'")
    return code


def new_record(ident, date, airline="", flight_number="", origin="", destination="",
               trip=None, manual=False, now=None):
    return {
        "id": flight_id(ident, date),
        "ident": ident, "airline": airline, "flight_number": flight_number,
        "date": date, "origin": origin or "", "destination": destination or "",
        "trip": trip, "manual": bool(manual),
        "created_at": now, "last_checked": None, "lookup_error": None,
        "lookup_note": None,
        "snapshot": None, "history": [], "events": [],
        "travelers": [], "confirmation": "",
    }


# ---------------------------------------------------------------------------
# Flights added by hand (the Flights page's "Add a flight")
# ---------------------------------------------------------------------------

HAND_NOTE = "Times entered by hand — this flight is outside the live tracking window"
HAND_NOTE_UNTRACKED = "Times entered by hand — no live data for this flight"


def parse_flight(text):
    """'AA 123', 'AA123', 'B6 45' (IATA) or 'AAL123' (ICAO) -> (code, digits),
    or None when it is neither."""
    m = re.fullmatch(r"\s*([A-Za-z]{3}|[A-Za-z0-9]{2})\s*-?\s*(\d{1,5})\s*", str(text or ""))
    if not m or m.group(1).isdigit():
        return None
    return m.group(1).upper(), m.group(2)


def hand_times(date, origin, destination, dep, arr):
    """Hand-entered local clock times ('HH:MM', at the origin and the
    destination) on the departure date -> (dep_utc, arr_utc) as the ISO 'Z'
    strings snapshots carry; None for a time not given. An arrival that would
    fall before the departure is moved on a day at a time (overnight and
    date-line flights). Raises ValueError with a readable reason."""
    from zoneinfo import ZoneInfo
    from . import airports
    d = _parse_date(date)
    if d is None:
        raise ValueError("a date (YYYY-MM-DD) is required")

    def at(hhmm, code, which):
        if not hhmm:
            return None
        m = re.fullmatch(r"([01]\d|2[0-3]):([0-5]\d)", hhmm)
        if not m:
            raise ValueError("the %s time must be HH:MM (24-hour)" % which)
        a = airports.info(code) if code else None
        if not a:
            raise ValueError("a %s time needs a known %s airport, to place it in that airport's time zone"
                             % (which, "origin" if which == "departure" else "destination"))
        try:
            zone = ZoneInfo(a["tz"])
        except Exception:
            raise ValueError("this server has no time-zone data for %s" % code)
        local = _dt.datetime(d.year, d.month, d.day, int(m.group(1)), int(m.group(2)), tzinfo=zone)
        return local.astimezone(_dt.timezone.utc)

    t_dep = at(dep, origin, "departure")
    t_arr = at(arr, destination, "arrival")
    if t_dep is not None and t_arr is not None:
        for _ in range(3):
            if t_arr > t_dep:
                break
            t_arr += _dt.timedelta(days=1)
    z = lambda t: t.strftime("%Y-%m-%dT%H:%M:%SZ") if t is not None else None  # noqa: E731
    return z(t_dep), z(t_arr)


def hand_snapshot(record, dep_utc, arr_utc, now):
    """A snapshot from hand-entered times, in the shape lookups write:
    'arrived' when the flight's date has passed, else 'scheduled'. Nothing
    was observed, so no history entry, event or last_checked is written."""
    snap = map_flight({})
    today = _as_utc(now).date()
    d = _parse_date(record.get("date"))
    snap.update({
        "status": "arrived" if d is not None and d < today else "scheduled",
        "origin": record.get("origin") or None,
        "destination": record.get("destination") or None,
        "scheduled_departure": dep_utc,
        "scheduled_arrival": arr_utc,
    })
    return snap


def _trip_flights(store):
    """(slug, trip flight, shared id) for every trip flight with a flight
    number and a departure date."""
    for summary in store.list_trips():
        slug = summary.get("slug")
        if not slug:
            continue
        try:
            trip = store.peek(slug)  # read only (O1)
        except Exception:
            continue
        for f in trip.get("flights") or []:
            ident = build_ident(f.get("airline"), f.get("flight_number"))
            date = (f.get("depart") or "")[:10]
            if ident and re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
                yield slug, f, flight_id(ident, date)


def on_a_trip(store, fid):
    """Does some trip still carry flight `fid` (IDENT-DATE)? Then
    sync_from_trips would register its shared record again."""
    return any(sid == fid for _slug, _f, sid in _trip_flights(store))


def sync_from_trips(store, fstore, now=None):
    """Auto-register a tracked flight for every trip flight record that
    carries a flight number. Idempotent: existing records (and their
    snapshots) are left exactly as they are. Returns how many were added."""
    added = 0
    for slug, f, fid in _trip_flights(store):
        if fstore.get(fid):
            continue
        fstore.put(new_record(
            build_ident(f.get("airline"), f.get("flight_number")), f["depart"][:10],
            airline=f.get("airline") or "",
            flight_number=f.get("flight_number") or "",
            origin=f.get("from_airport") or "", destination=f.get("to_airport") or "",
            trip={"slug": slug, "flight_id": f.get("id")}, now=now))
        added += 1
    return added


# ---------------------------------------------------------------------------
# Snapshot diffing
# ---------------------------------------------------------------------------

def _flat(snapshot):
    if not snapshot:
        return {}
    return {k: snapshot.get(k) for k in MATERIAL_FIELDS}


def apply_snapshot(rec, snapshot, at):
    """Fold a fresh snapshot into a record. A material change appends a
    history entry and one event per changed field; otherwise only
    last_checked moves. Returns the list of events added."""
    rec["last_checked"] = at
    rec["lookup_error"] = None
    rec["lookup_note"] = None
    old, new = _flat(rec.get("snapshot")), _flat(snapshot)
    if old == new:
        return []
    events = []
    for k in MATERIAL_FIELDS:
        if old.get(k) != new.get(k):
            events.append({"at": at, "field": k, "from": old.get(k), "to": new.get(k)})
    rec["snapshot"] = snapshot
    rec["history"] = (rec.get("history") or []) + [{"at": at, "snapshot": snapshot}]
    rec["events"] = (rec.get("events") or []) + events
    return events


# ---------------------------------------------------------------------------
# The adaptive cadence (pure — the frugality is tested, not claimed)
# ---------------------------------------------------------------------------

# After departure: every 30 minutes in the air (the owner's call,
# 2026-12-04 — a 5-minute rate on a long-haul would spend about half
# the monthly cap on one flight), every 5 minutes for the final hour
# and until the expected arrival (plus ARRIVAL_GRACE), then hourly,
# and not at all once STOP_AFTER has passed since departure. Without
# the bound, a flight that never reports "arrived" (a diversion, or a
# provider that drops it) would be polled for as long as AeroAPI
# answers (ten days) — enough to spend the daily cap on one flight,
# and the monthly cap in three days.
ARRIVAL_GRACE = 2 * 3600
ASSUMED_BLOCK = 12 * 3600     # when no arrival time is known yet
STOP_AFTER = 36 * 3600
# A lookup that failed (unknown ident, refused, rate-limited) is not
# retried more often than this: a typo'd flight number must not cost a
# lookup every five minutes.
ERROR_BACKOFF = 30 * 60


def poll_interval(record, now):
    """Seconds between checks for this record at `now`, or None when the
    flight is finished and polling stops. Based on the scheduled
    departure when known, else the flight's date."""
    snap = record.get("snapshot") or {}
    if snap.get("status") in TERMINAL_STATES:
        return None
    dep = _parse_time(snap.get("scheduled_departure") or snap.get("estimated_departure"))
    if dep is None:
        d = _parse_date(record.get("date"))
        if d is None:
            return None
        dep = _dt.datetime(d.year, d.month, d.day, 12, 0, tzinfo=_dt.timezone.utc)
    now = _as_utc(now)
    secs = (dep - now).total_seconds()
    if secs > 48 * 3600:
        interval = 6 * 3600
    elif secs > 12 * 3600:
        interval = 30 * 60
    elif secs >= 0:
        interval = 5 * 60
    else:
        since = -secs
        if since > STOP_AFTER:
            return None
        arr = _parse_time(snap.get("estimated_arrival") or snap.get("scheduled_arrival"))
        expected = arr if arr is not None else dep + _dt.timedelta(seconds=ASSUMED_BLOCK)
        if expected - _dt.timedelta(hours=1) <= now <= expected + _dt.timedelta(seconds=ARRIVAL_GRACE):
            interval = 5 * 60     # the final hour, and just after landing
        elif now < expected:
            interval = 30 * 60    # in the air (owner's call, 2026-12-04)
        else:
            interval = 60 * 60
    if record.get("lookup_error"):
        interval = max(interval, ERROR_BACKOFF)
    return interval


def is_due(record, now):
    interval = poll_interval(record, now)
    if interval is None:
        return False
    last = _parse_time(record.get("last_checked"))
    if last is None:
        return True
    return (now - last).total_seconds() >= interval


def _parse_date(s):
    try:
        return _dt.date.fromisoformat(s or "")
    except ValueError:
        return None


def _parse_time(s):
    if not isinstance(s, str) or not s:
        return None
    try:
        t = _dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=_dt.timezone.utc)


# ---------------------------------------------------------------------------
# The provider layer
# ---------------------------------------------------------------------------

def http_get_json(url, headers, timeout=20):
    """The one network seam. Returns (status, parsed-or-None); transport
    failures raise OSError. Tests inject a stub in its place."""
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read()
            try:
                return r.status, json.loads(body) if body else None
            except ValueError:
                # A 200 that is not JSON (a captive portal, a proxy page)
                # is an answer we cannot use, not a crash.
                return r.status, None
    except urllib.error.HTTPError as e:
        body = e.read()
        try:
            return e.code, json.loads(body) if body else None
        except ValueError:
            return e.code, None


def map_status(f):
    """The app's status enum from an AeroAPI flight object."""
    s = (f.get("status") or "").lower()
    if "cancel" in s:
        return "cancelled"
    if "divert" in s:
        return "diverted"
    if f.get("actual_in") or "arrived" in s or "landed" in s:
        return "arrived"
    if f.get("actual_out") or f.get("actual_off") or "en route" in s or "airborne" in s:
        return "enroute"
    return "scheduled"


def map_flight(f, queried_ident=None):
    """One AeroAPI flight object -> the app's snapshot shape."""
    origin = f.get("origin") or {}
    dest = f.get("destination") or {}
    ident = f.get("ident") or queried_ident
    codeshares = f.get("codeshares") or []
    return {
        "status": map_status(f),
        "origin": origin.get("code_iata") or origin.get("code") or None,
        "destination": dest.get("code_iata") or dest.get("code") or None,
        "scheduled_departure": f.get("scheduled_out"),
        "estimated_departure": f.get("estimated_out"),
        "actual_departure": f.get("actual_out"),
        "scheduled_arrival": f.get("scheduled_in"),
        "estimated_arrival": f.get("estimated_in"),
        "actual_arrival": f.get("actual_in"),
        "departure_terminal": f.get("terminal_origin"),
        "departure_gate": f.get("gate_origin"),
        "arrival_terminal": f.get("terminal_destination"),
        "arrival_gate": f.get("gate_destination"),
        "baggage_claim": f.get("baggage_claim"),
        "tail": f.get("tail_number") or f.get("registration"),
        "aircraft_type": f.get("aircraft_type"),
        "fa_flight_id": f.get("fa_flight_id"),
        "codeshare_of": ident if (queried_ident and ident and ident != queried_ident
                                  and queried_ident in codeshares) else None,
        "inbound_fa_flight_id": f.get("inbound_fa_flight_id"),
        "inbound_ident": None, "inbound_origin": None, "inbound_status": None,
    }


# ---------------------------------------------------------------------------
# The live window: how far AeroAPI will answer at all
# ---------------------------------------------------------------------------

# Measured against the real API on 2026-12-04: the query bounds of
# /flights/{ident} may reach at most 2 days into the future and 10 days
# into the past; a wider bound is a 400 ("time is too far in the
# future/past"). A flight outside the window has no live answer, so it
# is never queried — its page shows the booked (or recorded) times.
FUTURE_LIMIT_DAYS = 2
PAST_LIMIT_DAYS = 10

FUTURE_NOTE = ("Live tracking opens about two days before departure — "
               "showing the booked times until then")
PAST_NOTE = ("FlightAware keeps live data for about ten days after a "
             "flight — showing the recorded times")


def _as_utc(now):
    if now.tzinfo is None:
        return now.replace(tzinfo=_dt.timezone.utc)
    return now.astimezone(_dt.timezone.utc)


def window_state(date, now):
    """'future' | 'past' | None: where a flight date sits against the
    live window, judging by the query bracket lookup() sends (the date
    with a day either side). None means the flight can be queried."""
    d = _parse_date(date)
    if d is None:
        return None
    day = _dt.datetime(d.year, d.month, d.day, tzinfo=_dt.timezone.utc)
    now_utc = _as_utc(now)
    if day - _dt.timedelta(days=1) > now_utc + _dt.timedelta(days=FUTURE_LIMIT_DAYS):
        return "future"
    if day + _dt.timedelta(days=2) < now_utc - _dt.timedelta(days=PAST_LIMIT_DAYS):
        return "past"
    return None


def window_note(state):
    return FUTURE_NOTE if state == "future" else PAST_NOTE


class FlightAwareProvider:
    """AeroAPI: lookup by ident + date. Results are typed tuples —
    ("ok", snapshot) | ("not_found", message) | ("error", message) |
    ("out_of_window", "future" | "past") — never exceptions."""

    name = "flightaware"

    def __init__(self, key, http_get=None, base=AEROAPI_BASE):
        self.key = key
        self.http_get = http_get or http_get_json
        self.base = base

    def _get(self, path):
        with adminlog.services.call("aeroapi", "flight lookup") as out:
            try:
                status, payload = self.http_get(self.base + path, {"x-apikey": self.key, "Accept": "application/json"})
            except OSError as e:
                out.update(ok=False, error=str(e))
                return None, str(e)
            out.update(status=status, ok=isinstance(status, int) and 200 <= status < 300)
            if not out["ok"]:
                out["error"] = "HTTP %s" % status
            return status, payload

    def lookup(self, ident, date, now=None):
        d = _parse_date(date)
        if d is None:
            return ("error", "bad flight date %r" % (date,))
        if now is None:
            now = _dt.datetime.now(_dt.timezone.utc)
        state = window_state(date, now)
        if state is not None:
            return ("out_of_window", state)
        day = _dt.datetime(d.year, d.month, d.day, tzinfo=_dt.timezone.utc)
        now_utc = _as_utc(now)
        # Clamp the bracket into the bounds AeroAPI accepts; the bracket
        # may narrow at the window's edge, never widen past it.
        start = max(day - _dt.timedelta(days=1),
                    now_utc - _dt.timedelta(days=PAST_LIMIT_DAYS))
        end = min(day + _dt.timedelta(days=2),
                  now_utc + _dt.timedelta(days=FUTURE_LIMIT_DAYS))
        q = urllib.parse.urlencode({
            "start": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "end": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
        })
        status, payload = self._get("/flights/%s?%s" % (urllib.parse.quote(ident, safe=""), q))
        if status is None:
            return ("error", "flight data unreachable: %s" % (payload,))
        if status in (401, 403):
            return ("error", "the FlightAware key was refused (check WANDERLOST_FLIGHTAWARE_KEY)")
        if status == 400 and isinstance(payload, dict):
            detail = str(payload.get("detail") or "")
            if "too far in the future" in detail:
                return ("out_of_window", "future")
            if "too far in the past" in detail:
                return ("out_of_window", "past")
        if status == 404:
            return ("not_found", "no such flight: %s on %s" % (ident, date))
        if status == 429:
            return ("error", "FlightAware rate limit reached — try again later")
        if status != 200 or not isinstance(payload, dict):
            return ("error", "FlightAware answered %s" % (status,))
        flights = payload.get("flights") or []
        if not flights:
            return ("not_found", "no such flight: %s on %s" % (ident, date))
        picked = _pick_instance(flights, date)
        # At the future edge the clamped window may not reach the flight's
        # own day yet; the nearest instance is then yesterday's flight,
        # and folding it in would record the wrong day. Wait instead.
        t = _parse_time(picked.get("scheduled_out") or picked.get("estimated_out"))
        if t is not None and t.date() < d and end < day + _dt.timedelta(hours=12):
            return ("not_found", "no live data for %s on %s yet" % (ident, date))
        return ("ok", map_flight(picked, ident))

    def lookup_by_id(self, fa_flight_id):
        """The inbound aircraft's own record, for the 'where's my plane'
        chain (one level). Same typed results."""
        status, payload = self._get("/flights/%s" % urllib.parse.quote(fa_flight_id, safe=""))
        if status is None:
            return ("error", "flight data unreachable: %s" % (payload,))
        if status != 200 or not isinstance(payload, dict):
            return ("error", "FlightAware answered %s" % (status,))
        flights = payload.get("flights") or []
        if not flights:
            return ("not_found", "inbound flight not found")
        f = flights[0]
        origin = f.get("origin") or {}
        return ("ok", {"ident": f.get("ident"),
                       "origin": origin.get("code_iata") or origin.get("code"),
                       "status": map_status(f)})


def _pick_instance(flights, date):
    """The instance that belongs to `date`: the one whose scheduled
    departure (UTC) falls closest to that date's midday. AeroAPI returns
    several days of instances for a daily flight; the date the user
    means is the departure date in the origin's local terms, which sits
    within a day of UTC midday either way."""
    d = _parse_date(date)
    midday = _dt.datetime(d.year, d.month, d.day, 12, 0, tzinfo=_dt.timezone.utc)

    def key(f):
        t = _parse_time(f.get("scheduled_out") or f.get("estimated_out"))
        return abs((t - midday).total_seconds()) if t else float("inf")

    return min(flights, key=key)


# ---------------------------------------------------------------------------
# Refreshing: one flight, with the inbound chain and the cost rails
# ---------------------------------------------------------------------------

def refresh_record(fstore, provider, record, now):
    """Look a flight up once and fold the result in. Returns
    (lookups_used, message). The record is saved either way (a failed
    lookup still records when it was tried and what came back), unless it
    was removed meanwhile: FlightStore.update never brings it back."""
    state = window_state(record["date"], now)
    if state is not None:
        note = window_note(state)
        if record.get("lookup_error") is not None or record.get("lookup_note") != note:
            record["lookup_error"] = None
            record["lookup_note"] = note
            fstore.update(record)
        return 0, note
    today = now.date().isoformat()
    # Every lookup is claimed against the caps before it is sent (see
    # FlightStore.reserve), so the count can never trail the spend.
    refused = fstore.reserve(today)
    if refused:
        return 0, refused
    at = now.replace(microsecond=0).isoformat()
    kind, payload = provider.lookup(record["ident"], record["date"], now=now)
    used = 1
    if kind == "out_of_window":
        # Only a 400 from AeroAPI lands here (the window was checked
        # above); the request was made, so it stays counted.
        note = window_note(payload)
        if record.get("lookup_error") is not None or record.get("lookup_note") != note:
            record["lookup_error"] = None
            record["lookup_note"] = note
            fstore.update(record)
        return used, note
    if kind != "ok":
        record["last_checked"] = at
        record["lookup_error"] = payload
        record["lookup_note"] = None
        fstore.update(record)
        return used, payload
    snap = payload
    # The inbound chain, one level, only when it can still change plans:
    # inside the last 12 hours before departure, or already en route.
    interval = poll_interval(record, now)
    consulted = False
    if snap.get("inbound_fa_flight_id") and (interval is not None and interval <= 5 * 60
                                             or snap.get("status") == "enroute"):
        if fstore.reserve(today) is None:
            k2, inbound = provider.lookup_by_id(snap["inbound_fa_flight_id"])
            used += 1
            if k2 == "ok":
                consulted = True
                snap["inbound_ident"] = inbound.get("ident")
                snap["inbound_origin"] = inbound.get("origin")
                snap["inbound_status"] = inbound.get("status")
    prev = record.get("snapshot") or {}
    if not consulted and prev.get("inbound_fa_flight_id") == snap.get("inbound_fa_flight_id"):
        # Not asked this time (or the ask failed): the last answer about
        # the same inbound aircraft still stands — blanking it would log
        # a change that did not happen.
        for k in ("inbound_ident", "inbound_origin", "inbound_status"):
            snap[k] = prev.get(k)
    events = apply_snapshot(record, snap, at)
    record["aeroapi_at"] = at   # authoritative data: see superseding()
    fstore.update(record)
    if events:
        return used, "updated: " + ", ".join(sorted({e["field"] for e in events}))
    return used, "no change"


def watch(fstore, provider, now, sync=None):
    """One flight-watch pass: optionally sync from trips first, then
    refresh every due flight up to the per-run and per-day caps.
    Returns (status, message) for the Jobs panel."""
    if sync is not None:
        sync()
    today = now.date().isoformat()
    used_total = 0
    checked = 0
    notes = []
    records = fstore.list()
    shared_ids = {r["id"] for r in records if not is_owned(r)}
    for rec in records:
        # A per-owner record is not looked up while the shared record of
        # the same flight exists: that one is refreshed, and supersedes it.
        if is_owned(rec) and base_id(rec["id"]) in shared_ids:
            continue
        if used_total >= PER_RUN_CAP:
            notes.append("per-run cap reached")
            break
        if fstore.usage(today)["month_count"] >= MONTHLY_CAP:
            notes.append("monthly cap reached")
            break
        if fstore.usage(today)["count"] >= DAILY_CAP:
            notes.append("daily cap reached")
            break
        if not is_due(rec, now):
            continue
        if fstore.get(rec["id"]) is None:
            continue   # removed since this pass listed it: spend no lookup on it
        used, msg = refresh_record(fstore, provider, rec, now)
        used_total += used
        checked += 1
        if rec.get("lookup_error"):
            notes.append("%s: %s" % (rec["ident"], rec["lookup_error"]))
    u = fstore.usage(today)
    msg = "checked %d flight%s, %d lookup%s (%d today of %d; %d this month of %d)" % (
        checked, "" if checked == 1 else "s", used_total, "" if used_total == 1 else "s",
        u["count"], DAILY_CAP, u["month_count"], MONTHLY_CAP)
    if notes:
        msg += "; " + "; ".join(notes[:3])
    return ("ok", msg)
