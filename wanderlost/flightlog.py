"""The flight log behind Claude's Flights subtab (phase E2): every flight
the app knows, the stats derived from them, and a Flighty-style detail
view per flight.

A PRESENTATION LAYER ONLY. Under the shared-lookup rule there is one
FlightAware path in the app — flights.py (provider, refresh_record, the
cadence and the caps in DATA_DIR/flights/_usage.json). This module never
looks anything up: it has no HTTP client, no cadence, no job and no
counter. It reads two stores that already exist —

  * the trips (each trip's flight records, read only), and
  * the tracked-flight store, DATA_DIR/flights/<IDENT-DATE>.json, through
    flights.FlightStore (latest snapshot, history, event log) —

and derives everything else: the upcoming / previous lists, mileage,
per-year figures, planes, destinations, and on-time performance computed
solely from the snapshots we have accumulated ourselves. Nothing here is
invented: a figure without data behind it is absent, and every figure
carries the count it rests on.
"""

import datetime as _dt
import math
import re
import statistics

from . import airports, flights

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# A flight counts as on time when it arrives less than 15 minutes after
# its schedule (the US DOT convention, also what Flighty shows).
LATE_MINUTES = 15

# ICAO aircraft type designators -> a readable name (public reference data).
AIRCRAFT = {
    "A19N": "Airbus A319neo", "A20N": "Airbus A320neo", "A21N": "Airbus A321neo",
    "A318": "Airbus A318", "A319": "Airbus A319", "A320": "Airbus A320", "A321": "Airbus A321",
    "A332": "Airbus A330-200", "A333": "Airbus A330-300", "A338": "Airbus A330-800",
    "A339": "Airbus A330-900", "A343": "Airbus A340-300", "A346": "Airbus A340-600",
    "A359": "Airbus A350-900", "A35K": "Airbus A350-1000", "A388": "Airbus A380",
    "BCS1": "Airbus A220-100", "BCS3": "Airbus A220-300",
    "B712": "Boeing 717", "B733": "Boeing 737-300", "B737": "Boeing 737-700",
    "B738": "Boeing 737-800", "B739": "Boeing 737-900", "B37M": "Boeing 737 MAX 7",
    "B38M": "Boeing 737 MAX 8", "B39M": "Boeing 737 MAX 9", "B3XM": "Boeing 737 MAX 10",
    "B744": "Boeing 747-400", "B748": "Boeing 747-8", "B752": "Boeing 757-200",
    "B753": "Boeing 757-300", "B762": "Boeing 767-200", "B763": "Boeing 767-300",
    "B764": "Boeing 767-400", "B772": "Boeing 777-200", "B77L": "Boeing 777-200LR",
    "B77W": "Boeing 777-300ER", "B778": "Boeing 777-8", "B779": "Boeing 777-9",
    "B788": "Boeing 787-8", "B789": "Boeing 787-9", "B78X": "Boeing 787-10",
    "E170": "Embraer 170", "E175": "Embraer 175", "E75L": "Embraer 175", "E75S": "Embraer 175",
    "E190": "Embraer 190", "E195": "Embraer 195", "E290": "Embraer E190-E2",
    "E295": "Embraer E195-E2", "CRJ2": "Bombardier CRJ200", "CRJ7": "Bombardier CRJ700",
    "CRJ9": "Bombardier CRJ900", "CRJX": "Bombardier CRJ1000", "DH8D": "De Havilland Dash 8-400",
    "AT72": "ATR 72", "AT75": "ATR 72-500", "AT76": "ATR 72-600", "AT45": "ATR 42-500",
}


def aircraft_name(code):
    return AIRCRAFT.get(str(code or "").upper())


# ---------------------------------------------------------------------------
# Small time helpers (own copies: this module depends only on flights.py's
# public surface — FlightStore, build_ident, flight_id).
# ---------------------------------------------------------------------------

def _parse_utc(s):
    """An ISO time from a snapshot (UTC, 'Z' or offset) -> aware datetime."""
    if not isinstance(s, str) or not s:
        return None
    try:
        t = _dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=_dt.timezone.utc)


def _local_to_utc(local, code):
    """A trip's booked time ('2030-06-01T14:00', the airport's local clock)
    -> aware datetime, using the airport's zone. None when the time or the
    zone is unknown (or this system has no tz database)."""
    if not isinstance(local, str) or len(local) < 16:
        return None
    a = airports.info(code)
    if not a:
        return None
    try:
        from zoneinfo import ZoneInfo
        naive = _dt.datetime.fromisoformat(local[:16])
        return naive.replace(tzinfo=ZoneInfo(a["tz"]))
    except Exception:  # bad text, or no tz database (slim images)
        return None


def _minutes_between(a, b):
    if a is None or b is None:
        return None
    return round((b - a).total_seconds() / 60)


def delay_minutes(scheduled, actual):
    """Minutes `actual` fell after `scheduled` (negative when early)."""
    return _minutes_between(_parse_utc(scheduled), _parse_utc(actual))


# ---------------------------------------------------------------------------
# Gathering: one entry per flight, from trips and the tracked store
# ---------------------------------------------------------------------------

def _blank(key):
    return {
        "key": key, "ident": None, "airline": "", "flight_number": "", "date": None,
        "origin": "", "destination": "", "depart_local": None, "arrive_local": None,
        "trip": None, "also_on": [], "tracked_id": None, "manual": False,
        "snapshot": None, "status": None, "last_checked": None, "lookup_error": None,
        "checks": 0, "miles": None, "minutes": None,
        "source": None, "superseded_by": None,
    }


def _from_trip(summary, f):
    ident = flights.build_ident(f.get("airline"), f.get("flight_number"))
    depart = f.get("depart") or ""
    date = depart[:10] if DATE_RE.match(depart[:10]) else None
    if ident and date:
        key = flights.flight_id(ident, date)
    else:
        key = "trip.%s.%s" % (summary["slug"], f.get("id") or "")
    e = _blank(key)
    e.update({
        "ident": ident, "airline": f.get("airline") or "", "flight_number": f.get("flight_number") or "",
        "date": date, "origin": airports.normalise(f.get("from_airport")),
        "destination": airports.normalise(f.get("to_airport")),
        "depart_local": depart or None, "arrive_local": f.get("arrive") or None,
        "trip": {"slug": summary["slug"], "name": summary.get("name") or summary["slug"],
                 "flight_id": f.get("id")},
        "seat": f.get("seat") or "",
    })
    return e


def _attach(e, rec):
    """Fold a tracked record (the flight store) into an entry."""
    snap = rec.get("snapshot") or None
    e["tracked_id"] = rec["id"]
    e["manual"] = bool(rec.get("manual"))
    e["ident"] = e["ident"] or rec.get("ident")
    e["airline"] = e["airline"] or rec.get("airline") or ""
    e["flight_number"] = e["flight_number"] or rec.get("flight_number") or ""
    e["date"] = e["date"] or rec.get("date")
    e["origin"] = e["origin"] or airports.normalise(rec.get("origin"))
    e["destination"] = e["destination"] or airports.normalise(rec.get("destination"))
    e["snapshot"] = snap
    e["status"] = (snap or {}).get("status")
    e["last_checked"] = rec.get("last_checked")
    e["lookup_error"] = rec.get("lookup_error")
    e["checks"] = len(rec.get("history") or [])
    e["source"] = rec.get("source")
    e["superseded_by"] = rec.get("superseded_by")
    if snap:
        # The live record is the truth about where the flight goes.
        e["origin"] = snap.get("origin") or e["origin"]
        e["destination"] = snap.get("destination") or e["destination"]


def _measure(e):
    e["miles"] = airports.distance_miles(e["origin"], e["destination"])
    s = e["snapshot"] or {}
    minutes = None
    for a, b in (("actual_departure", "actual_arrival"), ("scheduled_departure", "scheduled_arrival")):
        minutes = _minutes_between(_parse_utc(s.get(a)), _parse_utc(s.get(b)))
        if minutes is not None:
            break
    if minutes is None:
        minutes = _minutes_between(_local_to_utc(e["depart_local"], e["origin"]),
                                   _local_to_utc(e["arrive_local"], e["destination"]))
    # A block time outside (0, 24 h) is a data slip, not a flight.
    e["minutes"] = minutes if minutes is not None and 0 < minutes < 24 * 60 else None


def gather(store, fstore, can_see=None, can_see_record=None, viewer=None):
    """Every flight visible to the caller: trip flight records (all trips
    the caller may open) merged with tracked records by identity
    (IDENT-DATE, as in E1), plus tracked flights not on a trip that
    can_see_record(rec) allows (the caller's own hand-added and imported
    flights). A flight booked on two trips appears once, with the second
    trip in also_on.

    Audit M1: a shared record is folded into a trip flight only when it is
    trusted for the viewer (flights.trusted_for: AeroAPI wrote it, it is a
    trip sync record, or it is the viewer's own). Per-owner records
    (flights.is_owned) are never folded into a trip flight: each is its own
    entry for the accounts can_see_record allows, hidden when the viewer
    already sees that flight (on a trip, or as a shared record), and shown
    with the shared record's live data once AeroAPI has filled that one
    (flights.superseding)."""
    seen = can_see or (lambda slug: True)
    entries = {}
    for summary in store.list_trips():
        slug = summary.get("slug")
        if not slug or summary.get("error") or not seen(slug):
            continue
        try:
            trip = store.peek(slug)  # read only (O1)
        except Exception:
            continue
        summary = {"slug": slug, "name": trip.get("name") or summary.get("name")}
        for f in trip.get("flights") or []:
            e = _from_trip(summary, f)
            if e["key"] in entries:
                entries[e["key"]]["also_on"].append(e["trip"])
            else:
                entries[e["key"]] = e
    records = fstore.list()
    by_id = {r["id"]: r for r in records}
    owned = []
    for rec in records:
        if flights.is_owned(rec):
            owned.append(rec)
            continue
        if rec["id"] in entries:
            if flights.trusted_for(rec, viewer):
                _attach(entries[rec["id"]], rec)
            continue
        # can_see_record (the server's flight_visible) carries the trip rule
        # itself, and also covers an imported record whose trip is not here.
        if can_see_record is not None:
            if not can_see_record(rec):
                continue
        elif (rec.get("trip") or {}).get("slug") and not seen(rec["trip"]["slug"]):
            continue
        e = _blank(rec["id"])
        _attach(e, rec)
        entries[rec["id"]] = e
    for rec in owned:
        if can_see_record is not None:
            if not can_see_record(rec):
                continue
        elif viewer is not None and rec.get("owner") != viewer:
            continue
        base = flights.base_id(rec["id"])
        if base in entries:
            continue   # the trip's flight (or the shared record) stays the source
        e = _blank(rec["id"])
        _attach(e, flights.superseding(rec, by_id.get(base)))
        entries[rec["id"]] = e
    out = list(entries.values())
    for e in out:
        _measure(e)
    out.sort(key=lambda e: (e["date"] or "9999-99-99", e["depart_local"] or "", e["key"]))
    return out


def is_past(e, today):
    if not e["date"]:
        return False
    return e["date"] < today or (e["date"] == today and e["status"] == "arrived")


# ---------------------------------------------------------------------------
# Stats (pure functions of the gathered entries)
# ---------------------------------------------------------------------------

def compute_stats(entries, today):
    """Totals, per-year figures, planes and destinations. Cancelled flights
    and undated flights are left out of every figure and counted openly;
    a leg without coordinates is left out of the miles and counted as
    unmeasured, never added as zero."""
    counted = [e for e in entries if e["date"] and e["status"] != "cancelled"]
    stats = {
        "flights": len(counted),
        "flown": sum(1 for e in counted if is_past(e, today)),
        "upcoming": sum(1 for e in counted if not is_past(e, today)),
        "cancelled": sum(1 for e in entries if e["status"] == "cancelled"),
        "undated": sum(1 for e in entries if not e["date"]),
        "miles": 0, "miles_flown": 0, "unmeasured": 0, "unmeasured_airports": [],
        "minutes": 0, "timed": 0,
        "airports": 0, "years": [], "planes": None, "destinations": [], "longest": None,
    }
    unknown = set()
    years = {}
    codes = set()
    longest = None
    for e in counted:
        y = years.setdefault(e["date"][:4], {"year": int(e["date"][:4]), "flights": 0, "miles": 0,
                                              "unmeasured": 0, "minutes": 0, "dests": set()})
        y["flights"] += 1
        if e["destination"]:
            y["dests"].add(e["destination"])
        codes.update(c for c in (e["origin"], e["destination"]) if c)
        if e["miles"] is None:
            stats["unmeasured"] += 1
            y["unmeasured"] += 1
            unknown.update(c for c in (e["origin"], e["destination"]) if not airports.info(c))
        else:
            stats["miles"] += e["miles"]
            y["miles"] += e["miles"]
            if is_past(e, today):
                stats["miles_flown"] += e["miles"]
            if longest is None or e["miles"] > longest["miles"]:
                longest = e
        if e["minutes"] is not None:
            stats["minutes"] += e["minutes"]
            stats["timed"] += 1
            y["minutes"] += e["minutes"]
    stats["miles"] = round(stats["miles"])
    stats["miles_flown"] = round(stats["miles_flown"])
    stats["unmeasured_airports"] = sorted(c or "(blank)" for c in unknown)
    stats["airports"] = len(codes)
    stats["years"] = [
        {"year": y["year"], "flights": y["flights"], "miles": round(y["miles"]),
         "unmeasured": y["unmeasured"], "minutes": y["minutes"], "destinations": len(y["dests"])}
        for y in sorted(years.values(), key=lambda y: -y["year"])]
    stats["planes"] = top_planes(counted)
    stats["destinations"] = favorite_destinations(counted)
    if longest is not None:
        stats["longest"] = {"key": longest["key"], "origin": longest["origin"],
                            "destination": longest["destination"], "miles": round(longest["miles"]),
                            "date": longest["date"]}
    return stats


def top_planes(entries, limit=10):
    """Aircraft types ranked by flights, with the tail numbers seen on
    each. Only snapshots carry aircraft data, so the basis is stated:
    `basis` flights with a type, out of `of`."""
    types = {}
    basis = 0
    for e in entries:
        s = e["snapshot"] or {}
        t = str(s.get("aircraft_type") or "").strip().upper()
        if not t:
            continue
        basis += 1
        row = types.setdefault(t, {"type": t, "name": aircraft_name(t), "count": 0, "tails": {}})
        row["count"] += 1
        tail = str(s.get("tail") or "").strip().upper()
        if tail:
            row["tails"][tail] = row["tails"].get(tail, 0) + 1
    ranked = sorted(types.values(), key=lambda r: (-r["count"], r["type"]))[:limit]
    for r in ranked:
        r["tails"] = [{"tail": k, "count": v}
                      for k, v in sorted(r["tails"].items(), key=lambda kv: (-kv[1], kv[0]))]
    return {"basis": basis, "of": len(entries), "types": ranked}


def favorite_destinations(entries, limit=5):
    counts = {}
    for e in entries:
        d = e["destination"]
        if d:
            counts[d] = counts.get(d, 0) + 1
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]
    return [{"code": c, "city": (airports.info(c) or {}).get("city"), "count": n} for c, n in ranked]


# ---------------------------------------------------------------------------
# On-time performance — only from our own tracking history
# ---------------------------------------------------------------------------

def _instance(e):
    s = e["snapshot"] or {}
    return {
        "key": e["key"], "date": e["date"], "ident": e["ident"], "status": s.get("status"),
        "departure_delay": delay_minutes(s.get("scheduled_departure"), s.get("actual_departure")),
        "arrival_delay": delay_minutes(s.get("scheduled_arrival"), s.get("actual_arrival")),
    }


def performance(entries):
    """On-time figures over tracked instances (entries with a snapshot).
    No percentage without at least one completed (arrived, with times)
    instance behind it."""
    rows = [_instance(e) for e in entries if e["snapshot"]]
    rows.sort(key=lambda r: r["date"] or "", reverse=True)
    done = [r for r in rows if r["status"] == "arrived" and r["arrival_delay"] is not None]
    deps = [r["departure_delay"] for r in rows if r["departure_delay"] is not None]
    out = {"tracked": len(rows), "completed": len(done),
           "cancelled": sum(1 for r in rows if r["status"] == "cancelled"),
           "diverted": sum(1 for r in rows if r["status"] == "diverted"),
           "late_threshold": LATE_MINUTES, "instances": rows[:20]}
    if done:
        arr = [r["arrival_delay"] for r in done]
        on_time = sum(1 for d in arr if d < LATE_MINUTES)
        out.update(on_time=on_time, on_time_pct=round(100 * on_time / len(done)),
                   avg_arrival_delay=round(statistics.mean(arr)),
                   median_arrival_delay=round(statistics.median(arr)),
                   worst_arrival_delay=max(arr))
    if deps:
        out["median_departure_delay"] = round(statistics.median(deps))
    return out


# ---------------------------------------------------------------------------
# The detail view
# ---------------------------------------------------------------------------

def great_circle(a, b, steps=64):
    """Points along the great circle between two airports, as [lat, lng],
    longitudes unwrapped so the line never jumps across the map at the
    antimeridian. None without both coordinates."""
    pa, pb = airports.info(a), airports.info(b)
    if not pa or not pb:
        return None
    lat1, lng1, lat2, lng2 = map(math.radians, (pa["lat"], pa["lng"], pb["lat"], pb["lng"]))
    d = 2 * math.asin(min(1.0, math.sqrt(
        math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lng2 - lng1) / 2) ** 2)))
    if d == 0:
        return [[pa["lat"], pa["lng"]], [pb["lat"], pb["lng"]]]
    pts = []
    prev = None
    for i in range(steps + 1):
        f = i / steps
        A = math.sin((1 - f) * d) / math.sin(d)
        B = math.sin(f * d) / math.sin(d)
        x = A * math.cos(lat1) * math.cos(lng1) + B * math.cos(lat2) * math.cos(lng2)
        y = A * math.cos(lat1) * math.sin(lng1) + B * math.cos(lat2) * math.sin(lng2)
        z = A * math.sin(lat1) + B * math.sin(lat2)
        lat = math.degrees(math.atan2(z, math.sqrt(x * x + y * y)))
        lng = math.degrees(math.atan2(y, x))
        if prev is not None:
            while lng - prev > 180:
                lng -= 360
            while lng - prev < -180:
                lng += 360
        prev = lng
        pts.append([round(lat, 4), round(lng, 4)])
    return pts


def airport_rows(entries):
    codes = set()
    for e in entries:
        codes.update(c for c in (e["origin"], e["destination"]) if c)
        s = e["snapshot"] or {}
        if s.get("inbound_origin"):
            codes.add(s["inbound_origin"])
    return {c: airports.info(c) for c in sorted(codes) if airports.info(c)}


def detail(entries, fstore, key):
    """The detail payload for one flight, or None for an unknown key."""
    e = next((x for x in entries if x["key"] == key), None)
    if e is None:
        return None
    # A superseded per-owner flight shows the shared record's event log,
    # as it shows that record's snapshot.
    rec = fstore.get(e["superseded_by"] or e["tracked_id"]) if e["tracked_id"] else None
    same_flight = [x for x in entries if e["ident"] and x["ident"] == e["ident"]]
    same_route = [x for x in entries if e["origin"] and x["origin"] == e["origin"]
                  and x["destination"] == e["destination"]]
    return {
        "flight": e,
        "events": (rec or {}).get("events") or [],
        "performance": {"flight": performance(same_flight), "route": performance(same_route)},
        "path": great_circle(e["origin"], e["destination"]),
        "aircraft_name": aircraft_name((e["snapshot"] or {}).get("aircraft_type")),
        "airports": airport_rows([e]),
    }
