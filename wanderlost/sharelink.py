"""Public view-only share links (collaboration U4).

A share link is a capability: whoever holds the URL /s/<token> can read
one trip, with no account. It is handled like a credential:

- The token is secrets.token_urlsafe(32) (256 random bits). It is shown to
  the owner once, in the reply that mints it, and never stored: meta.json
  keeps only its SHA-256 digest.

      meta["share_link"] = {"token_hash": "<sha256 hex>", "created_by": "u-...",
                            "created_at": ISO, "expires_at": ISO | null,
                            "revoked": false}

- One link per trip. Minting again replaces the record, so the old token
  stops matching at once. Revoking sets "revoked": true (kept, so the Share
  panel can say "revoked").
- resolve() hashes the presented token and compares it with every live
  trip's stored digest (hmac.compare_digest, no early exit). Unknown,
  expired, revoked and malformed tokens all come back as None; the server
  answers each with the same generic not-found page.
- The shared page is rendered here, on the server, from a whitelist of
  fields (view()): no forms, no buttons, no attachments, no booking codes,
  no activity, no sharing information. Its one script (static/share/share.js)
  only draws the map from data already in the page; the page's CSP has
  connect-src 'none' and form-action 'none', so it cannot call the API.
- Paths under /s/ are redacted in the server log (redact()).

Standard library only.
"""

import datetime as _dt
import hashlib
import hmac
import html
import json
import os
import re
import secrets

from .store import SLUG_RE, StoreError

TOKEN_BYTES = 32
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")  # token_urlsafe(32), unpadded
EXPIRY_CHOICES = (7, 30, None)  # days; None = no expiry
DEFAULT_EXPIRY_DAYS = 30

# Everything under /s/ is sent with these, the page, its assets, its images
# and the not-found answer alike.
SHARE_HEADERS = {
    "Referrer-Policy": "no-referrer",
    "X-Robots-Tag": "noindex, nofollow",
    "Cache-Control": "private, no-store",
}

# The shared page's assets, served at /s/_/<name> (static/ paths). "_" can
# never be a token (tokens are 43 characters).
ASSET_PREFIX = "_"
ASSETS = {
    "share.js": "share/share.js",
    "share.css": "share/share.css",
    "leaflet.js": "vendor/leaflet/leaflet.js",
    "leaflet.css": "vendor/leaflet/leaflet.css",
    "favicon.svg": "favicon.svg",
}

IMAGE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,150}$")

PALETTE = ("#2f6fb0", "#d0662b", "#2e9a5e", "#8a4fb8", "#c23b5a",
           "#1f8f99", "#a8800f", "#5a6b7d", "#c74c9b", "#4a8f2a")  # util.js PALETTE
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


# ---------------------------------------------------------------------------
# Tokens and the meta record
# ---------------------------------------------------------------------------

def _now():
    return _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0)


def _iso(t):
    return t.isoformat()


def _parse(value):
    """An ISO time as an aware datetime, or None when it does not parse."""
    if not isinstance(value, str) or not value:
        return None
    try:
        t = _dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=_dt.timezone.utc)


def new_token():
    return secrets.token_urlsafe(TOKEN_BYTES)


def token_hash(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def expiry_days(value):
    """The minting request's expires_days: 7, 30 or null (no expiry).
    Absent means the default (30)."""
    if value == "default":
        return DEFAULT_EXPIRY_DAYS
    if value is None or (isinstance(value, int) and not isinstance(value, bool) and value in EXPIRY_CHOICES):
        return value
    raise StoreError(400, "expires_days must be 7, 30 or null (no expiry)")


def mint(meta, by, days, now=None):
    """Put a fresh link on meta (replacing any old one); return the token.
    The caller saves meta; the token is never written anywhere."""
    now = now or _now()
    token = new_token()
    meta["share_link"] = {
        "token_hash": token_hash(token),
        "created_by": by,
        "created_at": _iso(now),
        "expires_at": _iso(now + _dt.timedelta(days=days)) if days else None,
        "revoked": False,
    }
    return token


def revoke(meta):
    """Mark the trip's link revoked. True when there was a link to revoke."""
    link = meta.get("share_link")
    if not isinstance(link, dict) or link.get("revoked") is not False:
        return False
    link["revoked"] = True
    link["revoked_at"] = _iso(_now())
    return True


def is_active(link, now=None):
    """Fail closed: anything malformed is not an active link."""
    if not isinstance(link, dict) or link.get("revoked") is not False:
        return False
    if not isinstance(link.get("token_hash"), str) or len(link["token_hash"]) != 64:
        return False
    exp = link.get("expires_at")
    if exp is None:
        return True
    t = _parse(exp)
    return t is not None and (now or _now()) < t


def state(meta, now=None):
    """What the owner's Share panel shows (never the hash)."""
    link = meta.get("share_link")
    if not isinstance(link, dict) or not link.get("token_hash"):
        return {"state": "none"}
    if link.get("revoked") is not False:
        st = "revoked"
    elif is_active(link, now):
        st = "active"
    else:
        st = "expired"
    return {"state": st, "created_at": link.get("created_at"), "created_by": link.get("created_by"),
            "expires_at": link.get("expires_at"), "revoked_at": link.get("revoked_at")}


def resolve(store, token, now=None):
    """The slug of the live trip whose active link this token is, or None.

    Every trip's digest is compared (constant-time, no early exit), so the
    time taken does not depend on which trip matched, or on why a token
    failed. Deleted trips sit in .trash, outside the scan."""
    if not isinstance(token, str) or not TOKEN_RE.match(token):
        return None
    given = token_hash(token).encode()
    now = now or _now()
    found = None
    try:
        names = sorted(os.listdir(store.trips_dir))
    except OSError:
        return None
    for slug in names:
        if not SLUG_RE.match(slug) or not os.path.isfile(os.path.join(store.trips_dir, slug, "trip.json")):
            continue
        try:
            meta, _ = store.load_meta(slug)
        except StoreError:
            continue
        link = meta.get("share_link")
        stored = link.get("token_hash") if isinstance(link, dict) else None
        if not isinstance(stored, str):
            continue
        if hmac.compare_digest(given, stored.encode("utf-8", "replace")) and is_active(link, now):
            found = slug
    return found


# ---------------------------------------------------------------------------
# Log redaction
# ---------------------------------------------------------------------------

# "/s/<anything up to the next / ? # quote or space>", with the slashes and
# the "s" also matched percent-encoded, so no spelling of a token URL lands
# in a log. The asset folder "_" is left readable.
_REDACT_RE = re.compile(r"(?i)((?:/|%2f)(?:s|%73)(?:/|%2f))(?!_(?:[/?#\s\"']|%2f|$))[^/?#\s\"']+")


def redact(text):
    return _REDACT_RE.sub(lambda m: m.group(1) + "…", text)


# ---------------------------------------------------------------------------
# The read-only view
# ---------------------------------------------------------------------------

def _s(v):
    return v.strip() if isinstance(v, str) else ""


def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _image_rel(photo):
    """The images/<name> a photo record points at, or None. Only images/
    is ever served: attachments/ never is, whatever a record says."""
    f = _s(photo.get("file")) if isinstance(photo, dict) else ""
    folder, _, name = f.partition("/")
    return f if folder == "images" and IMAGE_NAME_RE.match(name) and ".." not in name else None


def allowed_images(trip):
    """The images the shared view may serve: the cover and the itinerary
    entries' photos, nothing else."""
    out = set()
    rel = _image_rel(trip.get("cover"))
    if rel:
        out.add(rel)
    for day in trip.get("days") or []:
        for e in day.get("entries") or []:
            for p in e.get("photos") or []:
                rel = _image_rel(p)
                if rel:
                    out.add(rel)
    return out


def view(trip):
    """The whitelist: exactly the fields the shared page shows. Anything
    not copied here (attachments, documents, confirmation codes, seats,
    costs per item, booking notes, ideas, trip notes, activity, meta) never
    reaches the page."""
    photo = lambda p: {"file": _image_rel(p), "caption": _s(p.get("caption"))}  # noqa: E731
    days = []
    for i, d in enumerate(trip.get("days") or []):
        color = _s(d.get("color"))
        entries = []
        for e in d.get("entries") or []:
            travel = e.get("travel") if isinstance(e.get("travel"), dict) else {}
            entries.append({
                "title": _s(e.get("title")), "category": _s(e.get("category")),
                "time": _s(e.get("time")), "end_time": _s(e.get("end_time")),
                "place": _s(e.get("place_name")), "address": _s(e.get("address")),
                "lat": _num(e.get("lat")), "lng": _num(e.get("lng")),
                "notes": _s(e.get("notes")), "description": _s(e.get("description")),
                "travel": {k: _s(travel.get(k)) for k in ("mode", "duration", "note")},
                "photos": [ph for ph in (photo(p) for p in e.get("photos") or [] if isinstance(p, dict)) if ph["file"]],
            })
        days.append({"n": i + 1, "date": _s(d.get("date")), "title": _s(d.get("title")),
                     "notes": _s(d.get("notes")), "entries": entries,
                     "color": color.lower() if COLOR_RE.match(color) else PALETTE[i % len(PALETTE)]})
    cover = photo(trip["cover"]) if isinstance(trip.get("cover"), dict) else None
    return {
        "name": _s(trip.get("name")) or "Untitled trip",
        "summary": _s(trip.get("summary")),
        "start_date": _s(trip.get("start_date")), "end_date": _s(trip.get("end_date")),
        "cover": cover if cover and cover["file"] else None,
        "days": days,
        "flights": [{k: _s(f.get(k)) for k in ("airline", "flight_number", "from_airport", "depart",
                                                "to_airport", "arrive")}
                    for f in trip.get("flights") or [] if isinstance(f, dict)],
        "reservations": [{k: _s(r.get(k)) for k in ("kind", "title", "provider", "start", "end", "address")}
                         for r in trip.get("reservations") or [] if isinstance(r, dict)],
        "checklist": [{"label": _s(c.get("label")), "done": c.get("done") is True}
                      for c in trip.get("checklist") or [] if isinstance(c, dict)],
        "budget": budget(trip.get("expenses") or []),
    }


def budget(expenses):
    """Totals per currency (as util.js budgetTotals), with a per-category
    breakdown. No conversion, and no line items."""
    by = {}
    for x in expenses:
        if not isinstance(x, dict):
            continue
        cur = _s(x.get("currency")) or "USD"
        b = by.setdefault(cur, {"currency": cur, "total": 0, "paid": 0, "count": 0, "unpriced": 0, "categories": {}})
        b["count"] += 1
        amount = _num(x.get("amount"))
        if amount is None:
            b["unpriced"] += 1
            continue
        cents = round(amount * 100)
        b["total"] += cents
        if _s(x.get("status")).lower() == "paid":
            b["paid"] += cents
        cat = _s(x.get("category")) or "Other"
        b["categories"][cat] = b["categories"].get(cat, 0) + cents
    out = []
    for b in by.values():
        out.append(dict(b, total=b["total"] / 100, paid=b["paid"] / 100,
                        categories=[{"category": k, "total": v / 100}
                                    for k, v in sorted(b["categories"].items(), key=lambda kv: -kv[1])]))
    out.sort(key=lambda b: -b["count"])
    return out


# -- HTML ---------------------------------------------------------------------

def esc(v):
    return html.escape(str(v), quote=True)


_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def fmt_date(s, weekday=False):
    """"2026-05-04" -> "4 May 2026" (or "Mon 4 May 2026"); anything else as given."""
    try:
        d = _dt.date.fromisoformat(s[:10])
    except (TypeError, ValueError):
        return s or ""
    out = "%d %s %d" % (d.day, _MONTHS[d.month - 1], d.year)
    return (_WEEKDAYS[d.weekday()] + " " + out) if weekday else out


def fmt_when(s):
    """A date or date-time field: "2026-05-04T10:20" -> "4 May 2026, 10:20"."""
    if not s:
        return ""
    date, sep, time = s.partition("T") if "T" in s else s.partition(" ")
    out = fmt_date(date)
    return out + (", " + time[:5] if sep and time else "")


def fmt_money(amount, cur):
    return "%s %s" % (cur, "{:,.2f}".format(amount))


def _p(cls, text):
    return '<p class="%s">%s</p>' % (cls, esc(text)) if text else ""


def _img(token, photo, cls=""):
    name = photo["file"].split("/", 1)[1]
    return '<img%s src="/s/%s/img/%s" alt="%s"%s decoding="async">' % (
        ' class="%s"' % cls if cls else "", esc(token), esc(name), esc(photo["caption"]),
        "" if cls == "sv-cover" else ' loading="lazy"')


def _entry_html(token, e, num):
    when = e["time"] + ("–" + e["end_time"] if e["time"] and e["end_time"] else "")
    head = ['<div class="sv-entry-head">']
    if num:
        head.append('<span class="sv-num" aria-label="Map pin %d">%d</span>' % (num, num))
    if when:
        head.append('<span class="sv-time">%s</span>' % esc(when))
    head.append('<h4>%s</h4>' % esc(e["title"] or "Untitled"))
    if e["category"]:
        head.append('<span class="sv-cat">%s</span>' % esc(e["category"]))
    head.append("</div>")
    where = ", ".join(x for x in (e["place"], e["address"]) if x and x != e["title"])
    t = e["travel"]
    travel = " · ".join(x for x in (t["mode"], t["duration"], t["note"]) if x)
    photos = "".join(_img(token, p) for p in e["photos"])
    return "<li class=\"sv-entry\">%s%s%s%s%s%s</li>" % (
        "".join(head), _p("sv-where", where), _p("sv-travel", ("Getting there: " + travel) if travel else ""),
        _p("sv-notes", e["notes"]), _p("sv-desc", e["description"]),
        ('<div class="sv-photos">%s</div>' % photos) if photos else "")


def render(trip, token, basemap):
    """The shared page, complete. `basemap` is {"url", "attribution",
    "max_native_zoom"} (the streets layer). Every value from the trip goes
    through esc(); the map's pins travel as JSON in a data attribute."""
    v = view(trip)
    pins, parts = [], []
    for d in v["days"]:
        items = []
        for e in d["entries"]:
            num = 0
            if e["lat"] is not None and e["lng"] is not None:
                pins.append({"lat": e["lat"], "lng": e["lng"], "title": e["title"], "day": d["n"],
                             "color": d["color"], "n": len(pins) + 1})
                num = len(pins)
            items.append(_entry_html(token, e, num))
        title = " · ".join(x for x in ("Day %d" % d["n"], fmt_date(d["date"], True), d["title"]) if x)
        parts.append('<section class="sv-day"><h3><span class="sv-swatch" data-color="%s"></span>%s</h3>%s%s</section>' % (
            esc(d["color"]), esc(title), _p("sv-notes", d["notes"]),
            ('<ol class="sv-entries">%s</ol>' % "".join(items)) if items else '<p class="sv-muted">Nothing planned yet.</p>'))
    itinerary = "".join(parts) or '<p class="sv-muted">No days yet.</p>'

    sections = []
    if pins:
        sections.append('<section class="sv-block" aria-labelledby="sv-h-map"><h2 id="sv-h-map">Map</h2>'
                        '<div id="sv-map" class="sv-map" data-tiles="%s" data-attribution="%s" data-max-native="%d" '
                        'data-pins="%s"></div></section>' % (
                            esc(basemap.get("url", "")), esc(basemap.get("attribution", "")),
                            int(basemap.get("max_native_zoom") or 19), esc(json.dumps(pins, ensure_ascii=False))))
    sections.append('<section class="sv-block" aria-labelledby="sv-h-days"><h2 id="sv-h-days">Itinerary</h2>%s</section>'
                    % itinerary)
    if v["flights"]:
        rows = []
        for f in v["flights"]:
            route = " → ".join(x for x in (f["from_airport"], f["to_airport"]) if x)
            times = " – ".join(x for x in (fmt_when(f["depart"]), fmt_when(f["arrive"])) if x)
            rows.append('<li><strong>%s</strong>%s%s</li>' % (
                esc(" ".join(x for x in (f["airline"], f["flight_number"]) if x) or "Flight"),
                (" " + esc(route)) if route else "",
                ('<br><span class="sv-muted">%s</span>' % esc(times)) if times else ""))
        rows = "".join(rows)
        sections.append('<section class="sv-block" aria-labelledby="sv-h-fl"><h2 id="sv-h-fl">Flights</h2>'
                        '<ul class="sv-list">%s</ul></section>' % rows)
    if v["reservations"]:
        rows = "".join(
            '<li><strong>%s</strong>%s%s%s</li>' % (
                esc(r["title"] or r["provider"] or r["kind"] or "Reservation"),
                (' <span class="sv-cat">%s</span>' % esc(r["kind"])) if r["kind"] else "",
                ('<br><span class="sv-muted">%s</span>' % esc(" – ".join(
                    x for x in (fmt_when(r["start"]), fmt_when(r["end"])) if x))) if r["start"] or r["end"] else "",
                ('<br><span class="sv-muted">%s</span>' % esc(", ".join(
                    x for x in (r["provider"] if r["title"] else "", r["address"]) if x))) if r["address"] or (
                    r["title"] and r["provider"]) else "")
            for r in v["reservations"])
        sections.append('<section class="sv-block" aria-labelledby="sv-h-res"><h2 id="sv-h-res">Reservations</h2>'
                        '<ul class="sv-list">%s</ul></section>' % rows)
    if v["checklist"]:
        done = sum(1 for c in v["checklist"] if c["done"])
        rows = "".join('<li class="%s"><span aria-hidden="true">%s</span> %s<span class="sv-sr">%s</span></li>' % (
            "sv-done" if c["done"] else "", "✓" if c["done"] else "○", esc(c["label"]),
            " (done)" if c["done"] else " (to do)") for c in v["checklist"])
        sections.append('<section class="sv-block" aria-labelledby="sv-h-cl"><h2 id="sv-h-cl">Checklist</h2>'
                        '<p class="sv-muted">%d of %d done</p><ul class="sv-check">%s</ul></section>' % (
                            done, len(v["checklist"]), rows))
    if v["budget"]:
        blocks = []
        for b in v["budget"]:
            cats = "".join("<li>%s <span>%s</span></li>" % (esc(c["category"]), esc(fmt_money(c["total"], b["currency"])))
                           for c in b["categories"])
            note = (" · %d without an amount" % b["unpriced"]) if b["unpriced"] else ""
            blocks.append('<div class="sv-budget"><p><strong>%s</strong> in total, %s paid%s</p><ul class="sv-cats">%s</ul></div>' % (
                esc(fmt_money(b["total"], b["currency"])), esc(fmt_money(b["paid"], b["currency"])), esc(note), cats))
        sections.append('<section class="sv-block" aria-labelledby="sv-h-bu"><h2 id="sv-h-bu">Budget</h2>%s</section>'
                        % "".join(blocks))

    dates = " – ".join(x for x in (fmt_date(v["start_date"]), fmt_date(v["end_date"])) if x)
    cover = _img(token, v["cover"], "sv-cover") if v["cover"] else ""
    return PAGE % {
        "title": esc(v["name"]), "cover": cover, "hero_class": "sv-hero has-cover" if cover else "sv-hero",
        "dates": _p("sv-dates", dates), "summary": _p("sv-summary", v["summary"]),
        "sections": "".join(sections),
        "leaflet_css": '<link rel="stylesheet" href="/s/_/leaflet.css">' if pins else "",
        "leaflet_js": '<script src="/s/_/leaflet.js"></script>' if pins else "",
    }


PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<meta name="robots" content="noindex, nofollow">
<title>%(title)s</title>
<link rel="icon" href="/s/_/favicon.svg" type="image/svg+xml">
%(leaflet_css)s
<link rel="stylesheet" href="/s/_/share.css">
</head>
<body class="sv">
<header class="%(hero_class)s">%(cover)s<div class="sv-hero-text"><h1>%(title)s</h1>%(dates)s%(summary)s</div></header>
<main class="sv-main">
<p class="sv-banner">A read-only copy of this trip, shared with you by its owner. It may change or stop working at any time.</p>
%(sections)s
</main>
<footer class="sv-foot">Shared from Wanderlost</footer>
%(leaflet_js)s
<script src="/s/_/share.js"></script>
</body>
</html>
"""

NOT_FOUND_PAGE = b"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer"><meta name="robots" content="noindex, nofollow">
<title>Link not available</title><link rel="stylesheet" href="/s/_/share.css"></head>
<body class="sv"><main class="sv-main sv-gone"><h1>This link is not available</h1>
<p>The link may be mistyped, or it is no longer shared. Ask the person who sent it for a new one.</p></main></body></html>
"""


def csp(basemap_origin):
    """The shared page's policy: same-origin scripts and styles only, map
    tiles from the one tile origin, and no fetch, form, frame or plugin."""
    img = "'self' data:" + (" " + basemap_origin if basemap_origin else "")
    return ("default-src 'none'; script-src 'self'; style-src 'self'; img-src %s; connect-src 'none'; "
            "font-src 'none'; media-src 'none'; object-src 'none'; frame-src 'none'; worker-src 'none'; "
            "manifest-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'" % img)
