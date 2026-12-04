"""A trip as an iCalendar file (GET /api/trips/<slug>/calendar.ics), RFC 5545.

Built by hand with string operations. What becomes an event:

- an itinerary entry on a dated day with a time ("HH:MM") is a timed event,
  ending at its end_time (the next day when end_time is earlier than time);
  without an end_time it has no DTEND, which RFC 5545 reads as ending
  when it starts;
- an entry on a dated day without a time is an all-day event on that date;
- a flight is a timed event from `depart` to `arrive` (an all-day event when
  only a date is known);
- a reservation with dates is an all-day event spanning start..end, both
  days included.

Ideas (no day) and anything on a day without a date are left out.

Times are written as *floating* local times (no TZID, no "Z"): the data
model stores wall-clock times at the place without a time zone, so a
calendar shows 09:00 as 09:00 wherever it is opened. A flight that lands
across time zones may have an arrival that reads earlier than its
departure; then DTEND is left out (it would be invalid) and the arrival is
given in the description.

UIDs are "<item id>@<slug>.wanderlost", so importing the file again
updates the same events instead of duplicating them.
"""

import datetime as _dt
import re

PRODID = "-//Wanderlost//Trip calendar//EN"
DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
DATETIME_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:[T ](\d{1,2}:\d{2}))?")


def escape_text(value):
    """TEXT value escaping (RFC 5545 3.3.11): backslash, semicolon, comma,
    and newlines (any of CRLF, CR, LF) as \\n."""
    s = str(value).replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
    return s.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\\n")


def fold_line(line, limit=75):
    """Fold a content line to at most `limit` octets per physical line
    (RFC 5545 3.1): continuation lines start with one space. Never splits a
    UTF-8 multi-byte character."""
    out, cur, size = [], [], 0
    for ch in line:
        n = len(ch.encode("utf-8"))
        cap = limit if not out else limit - 1  # the leading space counts
        if size + n > cap:
            out.append("".join(cur))
            cur, size = [], 0
        cur.append(ch)
        size += n
    out.append("".join(cur))
    return "\r\n ".join(out)


def parse_date(s):
    m = DATE_RE.match(s or "")
    if not m:
        return None
    try:
        return _dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def parse_time(s):
    m = TIME_RE.match((s or "").strip())
    return _dt.time(int(m.group(1)), int(m.group(2))) if m else None


def parse_local(s):
    """(date, time or None) from "YYYY-MM-DD[THH:MM]", or None."""
    m = DATETIME_RE.match((s or "").strip())
    if not m:
        return None
    d = parse_date(m.group(1))
    if d is None:
        return None
    t = parse_time(m.group(2)) if m.group(2) else None
    return d, t


def fmt_date(d):
    return d.strftime("%Y%m%d")


def fmt_local(d, t):
    return "%sT%02d%02d00" % (fmt_date(d), t.hour, t.minute)


class Event:
    def __init__(self, uid, summary):
        self.lines = [("UID", uid), ("SUMMARY", escape_text(summary or "Untitled"))]
        self.notes = []

    def add(self, name, value):
        self.lines.append((name, value))

    def text(self, name, value):
        if value:
            self.lines.append((name, escape_text(value)))

    def note(self, label, value):
        if value:
            self.notes.append(("%s: %s" % (label, value)) if label else value)

    def timed(self, d, t, end=None):
        self.add("DTSTART", fmt_local(d, t))
        if end is not None:
            self.add("DTEND", fmt_local(*end))

    def all_day(self, first, last=None):
        last = last or first
        self.add("DTSTART;VALUE=DATE", fmt_date(first))
        self.add("DTEND;VALUE=DATE", fmt_date(last + _dt.timedelta(days=1)))

    def render(self, stamp):
        out = ["BEGIN:VEVENT", "DTSTAMP:" + stamp]
        out += ["%s:%s" % kv for kv in self.lines]
        if self.notes:
            out.append("DESCRIPTION:" + escape_text("\n".join(self.notes)))
        out.append("END:VEVENT")
        return out


def entry_event(slug, e, day_date):
    ev = Event("%s@%s.wanderlost" % (e["id"], slug), e.get("title") or e.get("place_name") or "Untitled entry")
    start = parse_time(e.get("time"))
    if start is None:
        ev.all_day(day_date)
        ev.note("Time", (e.get("time") or "").strip())  # free text such as "morning" is kept
    else:
        end_t = parse_time(e.get("end_time"))
        end = None
        if end_t is not None:
            end_d = day_date + _dt.timedelta(days=1) if end_t <= start else day_date
            end = (end_d, end_t)
        ev.timed(day_date, start, end)
    place = e.get("address") or e.get("place_name") or ""
    ev.text("LOCATION", place)
    if isinstance(e.get("lat"), (int, float)) and isinstance(e.get("lng"), (int, float)):
        ev.add("GEO", "%.6f;%.6f" % (e["lat"], e["lng"]))
    if e.get("category"):
        ev.text("CATEGORIES", e["category"])
    link = (e.get("link") or "").strip()
    if re.match(r"^https?://\S+$", link, re.I):
        ev.add("URL", link)
    ev.note("", e.get("notes"))
    ev.note("Confirmation", e.get("confirmation"))
    ev.note("Cost", e.get("cost"))
    if link and not re.match(r"^https?://", link, re.I):
        ev.note("Link", link)
    return ev


def flight_event(slug, f):
    dep = parse_local(f.get("depart"))
    if dep is None:
        return None
    arr = parse_local(f.get("arrive"))
    name = " ".join(p for p in (f.get("airline"), f.get("flight_number")) if p) or "Flight"
    route = " → ".join(p or "?" for p in (f.get("from_airport"), f.get("to_airport"))) \
        if f.get("from_airport") or f.get("to_airport") else ""
    ev = Event("%s@%s.wanderlost" % (f["id"], slug), "Flight " + name + (": " + route if route else ""))
    d, t = dep
    if t is None:
        ev.all_day(d, arr[0] if arr and arr[0] >= d else d)
    else:
        end = None
        if arr and arr[1] is not None and (arr[0], arr[1]) > (d, t):
            end = arr
        ev.timed(d, t, end)
        if arr and end is None:
            ev.note("Arrives (local time)", (f.get("arrive") or "").replace("T", " "))
    ev.text("LOCATION", f.get("from_airport"))
    ev.note("From", f.get("from_airport"))
    ev.note("To", f.get("to_airport"))
    ev.note("Confirmation", f.get("confirmation"))
    ev.note("Seat", f.get("seat"))
    ev.note("", f.get("notes"))
    return ev


def reservation_event(slug, r):
    first = parse_date((r.get("start") or "")[:10])
    last = parse_date((r.get("end") or "")[:10])
    if first is None and last is None:
        return None
    first = first or last
    if last is None or last < first:
        last = first
    title = r.get("title") or r.get("kind") or "Reservation"
    ev = Event("%s@%s.wanderlost" % (r["id"], slug), title)
    ev.all_day(first, last)
    ev.text("LOCATION", r.get("address"))
    if r.get("kind"):
        ev.text("CATEGORIES", r["kind"])
    ev.note("Booked with", r.get("provider"))
    ev.note("Confirmation", r.get("confirmation"))
    ev.note("Cost", r.get("cost"))
    ev.note("", r.get("notes"))
    return ev


def trip_events(trip):
    slug = trip.get("slug") or "trip"
    events = []
    for day in trip.get("days") or []:
        d = parse_date(day.get("date"))
        if d is None:
            continue
        events += [entry_event(slug, e, d) for e in day.get("entries") or []]
    events += [ev for ev in (flight_event(slug, f) for f in trip.get("flights") or []) if ev]
    events += [ev for ev in (reservation_event(slug, r) for r in trip.get("reservations") or []) if ev]
    return events


def trip_calendar(trip, now=None):
    """The whole VCALENDAR as a str with CRLF line endings, folded."""
    now = now or _dt.datetime.now(_dt.timezone.utc)
    stamp = now.astimezone(_dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:" + PRODID, "CALSCALE:GREGORIAN", "METHOD:PUBLISH",
             "X-WR-CALNAME:" + escape_text(trip.get("name") or "Trip")]
    for ev in trip_events(trip):
        lines += ev.render(stamp)
    lines.append("END:VCALENDAR")
    return "".join(fold_line(line) + "\r\n" for line in lines)


def filename(slug):
    return "wanderlost-%s.ics" % slug
