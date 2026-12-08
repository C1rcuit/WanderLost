"""Global search across every trip (GET /api/search?q=).

Data volumes are small, so there is no index: each search scans every
DATA_DIR/trips/<slug>/trip.json through the store's parse cache (the same
normalised trip as everything else, reparsed only when the file changed). Matching is a case-insensitive substring
test that also ignores accents ("zurich" finds "Zürich"). The query's runs of
whitespace count as one space.

The answer groups hits by trip, in the trips list's order; within a trip,
hits follow the page: the trip itself, then each day and its entries, the
Ideas, flights and reservations. One hit per object: `field` is the first
matching field (in the order of FIELDS), `fields` lists every one that
matched, and the snippet comes from `field`.
"""

import os
import unicodedata

from .store import SLUG_RE, StoreError

MIN_QUERY = 2
MAX_QUERY = 200
MAX_HITS = 200
SNIPPET_CONTEXT = 40  # characters either side of the match

# The searchable fields per object kind, in the order they are preferred
# for the snippet. "tags" is a list; every other field is a string.
FIELDS = {
    "trip": ("name", "summary", "notes"),
    "day": ("title", "notes"),
    "entry": ("title", "place_name", "locality", "address", "notes", "description", "tags",
              "category", "confirmation"),
    "flight": ("airline", "flight_number", "from_airport", "to_airport", "confirmation", "seat", "notes"),
    "reservation": ("title", "kind", "provider", "address", "confirmation", "notes"),
}


def fold(text):
    """(folded, index): `text` case-folded with accents removed, and for each
    character of `folded` the index of the character of `text` it came from,
    so a match in the folded text maps back to the original."""
    out, index = [], []
    for i, ch in enumerate(text):
        for c in unicodedata.normalize("NFKD", ch).casefold():
            if not unicodedata.combining(c):
                out.append(c)
                index.append(i)
    return "".join(out), index


def normalise_query(q):
    return " ".join((q or "").split())


def find_in(text, needle):
    """(start, end) of `needle` (already folded) in `text` (whitespace
    already collapsed, see field_text), in `text`'s own indices, or None."""
    if not text:
        return None
    if text.isascii():
        # Fast path (O5): for ASCII, fold() is exactly lower() and maps each
        # character to itself (NFKD changes nothing, casefold == lower, no
        # combining marks), so indices need no map. A needle that folds to
        # non-ASCII cannot occur in ASCII text, and find() says so.
        pos = text.lower().find(needle)
        return None if pos < 0 else (pos, pos + len(needle))
    folded, index = fold(text)
    pos = folded.find(needle)
    if pos < 0:
        return None
    return index[pos], index[pos + len(needle) - 1] + 1


def snippet(text, start, end, context=SNIPPET_CONTEXT):
    """A short excerpt of `text` around [start, end): whitespace collapsed,
    cut at word boundaries where possible, with "…" where it was cut.
    Returns (snippet, [match_start, match_end]) with offsets into the snippet."""
    a = max(0, start - context)
    b = min(len(text), end + context)
    if a > 0:
        sp = text.find(" ", a, start)
        a = sp + 1 if sp >= 0 else a
    if b < len(text):
        sp = text.rfind(" ", end, b)
        b = sp if sp >= 0 else b
    head, hit, tail = text[a:start], text[start:end], text[end:b]
    head = ("…" if a > 0 else "") + head.lstrip()
    tail = tail.rstrip() + ("…" if b < len(text) else "")
    return head + hit + tail, [len(head), len(head) + len(hit)]


def field_text(obj, field):
    v = obj.get(field)
    if isinstance(v, list):
        return " ".join("#" + t for t in v if isinstance(t, str))
    return " ".join(v.split()) if isinstance(v, str) else ""


def match_object(obj, kind, needle, count_only=False):
    """The hit for one object, or None: {field, fields, snippet, match}.
    count_only: True at the first matching field instead (no snippet)."""
    fields, first = [], None
    words = needle.split(" ")
    for field in FIELDS[kind]:
        v = obj.get(field)
        if isinstance(v, str) and v.isascii():
            # Prefilter (O5): a hit in the whitespace-collapsed text needs
            # every word of the needle in the raw text, so most fields are
            # ruled out without building field_text.
            low = v.lower()
            if not all(w in low for w in words):
                continue
        text = field_text(obj, field)
        span = find_in(text, needle)
        if span is None:
            continue
        if count_only:
            return True
        fields.append(field)
        if first is None:
            first = (field, text, span)
    if first is None:
        return None
    field, text, (start, end) = first
    snip, match = snippet(text, start, end)
    return {"field": field, "fields": fields, "snippet": snip, "match": match}


def object_title(kind, obj):
    if kind == "trip":
        return obj.get("name") or "Untitled trip"
    if kind == "day":
        return obj.get("title") or "Untitled day"
    if kind == "entry":
        return obj.get("title") or obj.get("place_name") or "Untitled entry"
    if kind == "flight":
        name = " ".join(p for p in (obj.get("airline"), obj.get("flight_number")) if p) or "Flight"
        route = " → ".join(p for p in (obj.get("from_airport"), obj.get("to_airport")) if p)
        return name + (": " + route if route else "")
    return obj.get("title") or obj.get("kind") or "Reservation"


def search_trip(trip, needle, full=None):
    """Every hit in one trip, in page order. With `full` given, only the
    first `full` hits are built; each later one is counted as a None
    placeholder (O5: the answer returns at most MAX_HITS hits but counts
    them all, so snippets past the limit were built for nothing)."""
    hits = []

    def add(kind, obj, day=None, day_index=None, entry=False):
        if full is not None and len(hits) >= full:
            if match_object(obj, kind, needle, count_only=True):
                hits.append(None)
            return
        m = match_object(obj, kind, needle)
        if m is None:
            return
        hit = {"kind": kind, "id": obj.get("id"), "title": object_title(kind, obj),
               "day_id": day.get("id") if day else None, "day_index": day_index,
               "date": day.get("date", "") if day else "",
               "entry_id": obj.get("id") if entry else None}
        if kind == "day":
            hit["day_id"], hit["day_index"], hit["date"] = obj.get("id"), day_index, obj.get("date", "")
        hit.update(m)
        hits.append(hit)

    add("trip", trip)
    for di, day in enumerate(trip.get("days") or []):
        add("day", day, day_index=di)
        for e in day.get("entries") or []:
            add("entry", e, day=day, day_index=di, entry=True)
    for e in trip.get("ideas") or []:
        add("entry", e, entry=True)
    for f in trip.get("flights") or []:
        add("flight", f)
    for r in trip.get("reservations") or []:
        add("reservation", r)
    return hits


def search(store, q, limit=MAX_HITS, allowed=None):
    """The answer of GET /api/search. Raises StoreError(400) for a query
    shorter than MIN_QUERY or longer than MAX_QUERY characters. `allowed`,
    when given, is a predicate on the slug: trips it refuses are not read."""
    query = normalise_query(q)
    if len(query) < MIN_QUERY:
        raise StoreError(400, "type at least %d characters to search" % MIN_QUERY)
    if len(query) > MAX_QUERY:
        raise StoreError(400, "the search is longer than %d characters" % MAX_QUERY)
    needle = fold(query)[0]
    groups, total, skipped = [], 0, []
    try:
        names = sorted(os.listdir(store.trips_dir))
    except FileNotFoundError:
        names = []
    trips = []
    for slug in names:
        if not SLUG_RE.match(slug) or not os.path.isfile(os.path.join(store.trips_dir, slug, "trip.json")):
            continue
        if allowed is not None and not allowed(slug):
            continue
        try:
            trips.append(store.peek(slug))  # read only (O1)
        except StoreError:
            skipped.append(slug)  # unreadable trip.json: the trips list already flags it
    trips.sort(key=lambda t: (t.get("start_date") or "9999", (t.get("name") or "").lower()))
    for trip in trips:
        room = limit - sum(len(g["hits"]) for g in groups)
        hits = search_trip(trip, needle, full=max(room, 0))
        if not hits:
            continue
        total += len(hits)
        if room <= 0:
            continue
        groups.append({"slug": trip["slug"], "name": trip.get("name") or trip["slug"],
                       "start_date": trip.get("start_date", ""), "end_date": trip.get("end_date", ""),
                       "count": len(hits), "hits": hits[:room]})
    return {"query": query, "total": total, "truncated": total > limit, "trips": groups, "skipped": skipped}
