"""Wanderlost data store.

All user data lives under DATA_DIR (see README "Data directory format"):

    DATA_DIR/trips/<trip-slug>/trip.json      structured trip content
    DATA_DIR/trips/<trip-slug>/images/        cover and entry photos
    DATA_DIR/trips/<trip-slug>/attachments/   uploaded documents
    DATA_DIR/trips/<trip-slug>/meta.json      owner, sharing (ACL) and deletion record
    DATA_DIR/trips/<trip-slug>/activity.jsonl append-only log of content edits
    DATA_DIR/.trash/                          deleted trips (see trash.py; erased after 30 days)
    DATA_DIR/settings.json                    app settings (see settings.py)
    DATA_DIR/users.json                       accounts (see auth.py)

trip.json is the source of truth and may be edited by hand. Every load runs
it through normalise(), which fills in missing fields, coerces obvious type
slips, assigns ids where they are missing or duplicated, and keeps any keys
it does not know about, so a hand-edited file never stops the app.
"""

import collections
import copy
import datetime as _dt
import json
import os
import re
import secrets
import shutil
import tempfile
import threading
import unicodedata

FORMAT_NAME = "wanderlost-trip"
FORMAT_VERSION = 1

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,79}$")
STORED_FILE_RE = re.compile(r"^(images|attachments)/[A-Za-z0-9][A-Za-z0-9._-]{0,150}$")

# ---------------------------------------------------------------------------
# Schema. Each object type lists its fields and their defaults. "str" fields
# are always strings, "num" fields are a number or null, and list fields hold
# child objects of the named type.
# ---------------------------------------------------------------------------

STR, NUM, OBJ, BOOL, TAGS = "str", "num", "obj", "bool", "tags"

COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


def _as_color(v):
    """A day colour override: a #rrggbb string (kept lower-case), else None
    (absent, blank or invalid all mean the automatic palette colour)."""
    if isinstance(v, str) and COLOR_RE.match(v.strip()):
        return v.strip().lower()
    return None

SCHEMA = {
    "trip": {
        "name": STR, "summary": STR, "start_date": STR, "end_date": STR,
        "notes": STR, "display_currency": STR, "cover": ("one", "photo"),
        "days": ("list", "day"), "flights": ("list", "flight"),
        "reservations": ("list", "reservation"),
        "documents": ("list", "attachment"),
        "checklist": ("list", "todo"), "expenses": ("list", "expense"),
        "ideas": ("list", "entry"),  # undated entries, shown under the days
    },
    "todo": {"label": STR, "notes": STR, "done": BOOL},
    "expense": {
        "label": STR, "category": STR, "amount": NUM, "currency": STR,
        "status": STR, "detail": STR,
    },
    "day": {
        "date": STR, "title": STR, "notes": STR, "map_view": OBJ,
        "color": STR,
        "entries": ("list", "entry"),
    },
    "entry": {
        "title": STR, "category": STR, "time": STR, "end_time": STR,
        "address": STR, "lat": NUM, "lng": NUM, "notes": STR, "cost": STR,
        "confirmation": STR, "link": STR, "travel": OBJ,
        "photos": ("list", "photo"), "attachments": ("list", "attachment"),
        # Filled by place search (all optional; absent in older files).
        "place_name": STR, "locality": STR, "country_code": STR,
        # Fetched from Wikipedia; `notes` stays the owner's own words.
        "description": STR, "description_source": STR,
        "rating": NUM, "tags": TAGS,
    },
    "flight": {
        "airline": STR, "flight_number": STR,
        "from_airport": STR, "depart": STR, "to_airport": STR, "arrive": STR,
        "confirmation": STR, "seat": STR, "notes": STR,
        "attachments": ("list", "attachment"),
    },
    "reservation": {
        "kind": STR, "title": STR, "provider": STR, "confirmation": STR,
        "start": STR, "end": STR, "address": STR, "cost": STR, "notes": STR,
        "attachments": ("list", "attachment"),
    },
    "photo": {"file": STR, "caption": STR},
    "attachment": {"file": STR, "name": STR, "type": STR, "size": NUM, "uploaded": STR},
}

ID_PREFIX = {"day": "d", "entry": "e", "flight": "f", "reservation": "r",
             "photo": "p", "attachment": "a", "todo": "c", "expense": "x"}

# Where each list kind lives on the trip (for items created at trip level).
TRIP_LISTS = {"day": "days", "flight": "flights", "reservation": "reservations",
              "todo": "checklist", "expense": "expenses"}

IDEAS = "ideas"  # the move target ("to") for a trip's Ideas list

# meta.json beside trip.json: who owns the trip and who it is shared with.
#
#   {"owner_id": "u-..." | null,          null: the first admin (see auth.py)
#    "acl": {"u-...": "editor" | "viewer"},
#    "deleted_at": null | ISO time, "deleted_by": null | user id}
#
# A trip without meta.json (every trip made before accounts) belongs to the
# first admin; the file is written on the trip's next save, never in bulk.
# Unknown keys are kept. U4 (share links) adds "share_link": {token_hash,
# created_by, created_at, expires_at, revoked} (see sharelink.py; only the
# token's SHA-256 is ever stored).
META_FILE = "meta.json"
ACTIVITY_FILE = "activity.jsonl"
META_ROLES = ("editor", "viewer")
ACTIVITY_MAX_VALUE = 2000  # characters of an old/new string kept in activity.jsonl

DEFAULT_CURRENCY = "USD"
CURRENCY_RE = re.compile(r"^[A-Z]{3}$")

# Fields a client may change with PATCH, per type. Children, ids and file
# paths change only through their own operations.
EDITABLE = {
    kind: [k for k, v in fields.items() if not isinstance(v, tuple) and k not in ("file", "size", "type", "uploaded")]
    for kind, fields in SCHEMA.items()
}
EDITABLE["attachment"] = ["name"]

TRAVEL_KEYS = ("mode", "duration", "note")
MAX_STR = 20000
MAX_TAGS, MAX_TAG_LEN = 30, 40
RATING_MAX = 5
COUNTRY_RE = re.compile(r"^[A-Z]{2}$")
MAX_SHIFT_DAYS = 3660
DATE_PREFIX_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})(.*)$", re.S)
# Dated fields that shift-dates moves, per object type.
DATED_FIELDS = {"trip": ("start_date", "end_date"), "day": ("date",),
                "flight": ("depart", "arrive"), "reservation": ("start", "end")}


class StoreError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


class ConflictError(StoreError):
    """A save, delete or move refused because the record changed since the
    caller loaded it (phase U3). `info` is the 409 body without the names
    (the server adds those): see Store.conflict_info."""

    def __init__(self, info):
        super().__init__(409, "this record changed since you opened it")
        self.info = info


def json_copy(v):
    """A deep copy of parsed JSON (dicts, lists, scalars): several times
    faster than copy.deepcopy, which the trip cache pays on every load()."""
    t = type(v)
    if t is dict:
        return {k: json_copy(x) for k, x in v.items()}
    if t is list:
        return [json_copy(x) for x in v]
    return v


def new_id(kind):
    return "%s-%s" % (ID_PREFIX[kind], secrets.token_hex(4))


def now_iso():
    return _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat()


# ---------------------------------------------------------------------------
# Normalisation (tolerates hand-edited files)
# ---------------------------------------------------------------------------

def _as_str(v):
    if v is None:
        return ""
    if isinstance(v, bool):
        return "yes" if v else ""
    if isinstance(v, (int, float)):
        return ("%g" % v) if isinstance(v, float) else str(v)
    if isinstance(v, str):
        return v
    return ""


def _as_num(v):
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return v if v == v and abs(v) != float("inf") else None
    if isinstance(v, str) and v.strip():
        try:
            f = float(v.strip())
            return f if f == f and abs(f) != float("inf") else None
        except ValueError:
            return None
    return None


def _as_amount(v):
    """Money in major units. Like _as_num, but a string may carry thousands
    separators ("1,234.50"), as the UI displays them."""
    if isinstance(v, str):
        v = v.strip().replace(",", "").replace(" ", "")
    return _as_num(v)


TRUE_WORDS = ("true", "yes", "y", "1", "x", "done")


def _as_bool(v):
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0 and v == v
    if isinstance(v, str):
        return v.strip().lower() in TRUE_WORDS
    return False


def _as_currency(v):
    """Upper-cased code; blank means the default. Odd values from a hand
    edit are kept (the API is stricter), so nothing typed is lost."""
    s = _as_str(v).strip().upper()
    return s or DEFAULT_CURRENCY


def _norm_travel(v):
    if not isinstance(v, dict):
        if isinstance(v, str) and v.strip():
            return {"mode": "", "duration": v.strip(), "note": ""}
        return None
    out = {k: _as_str(v.get(k)) for k in TRAVEL_KEYS}
    return out if any(out.values()) else None


def _norm_tags(v, limit=MAX_TAGS):
    """A list of distinct non-empty strings. A comma-separated string (a hand
    edit) is split; other types become []. Duplicates differing only in case
    keep the first spelling."""
    if isinstance(v, str):
        v = v.split(",")
    if not isinstance(v, list):
        return []
    out, seen = [], set()
    for t in v:
        t = _as_str(t).strip()[:MAX_TAG_LEN] if not isinstance(t, (list, dict)) else ""
        if t and t.lower() not in seen:
            seen.add(t.lower())
            out.append(t)
    return out[:limit]


def _norm_rating(v):
    n = _as_num(v)
    return n if n is not None and 0 <= n <= RATING_MAX else None


def _norm_map_view(v):
    if not isinstance(v, dict):
        return None
    lat, lng, zoom = _as_num(v.get("lat")), _as_num(v.get("lng")), _as_num(v.get("zoom"))
    if lat is None or lng is None or zoom is None:
        return None
    return {"lat": lat, "lng": lng, "zoom": zoom}


def _norm_obj(kind, raw, seen_ids, changed):
    """Return a normalised copy of raw as `kind`. Unknown keys are kept."""
    if not isinstance(raw, dict):
        changed[0] = True
        raw = {}
    out = dict(raw)
    if kind != "trip":
        oid = raw.get("id")
        if not isinstance(oid, str) or not oid or oid in seen_ids or len(oid) > 64:
            oid = new_id(kind)
            changed[0] = True
        seen_ids.add(oid)
        out = {"id": oid}
        out.update((k, v) for k, v in raw.items() if k != "id")
    for field, spec in SCHEMA[kind].items():
        v = raw.get(field)
        if kind == "expense" and field == "currency":
            nv = _as_currency(v)
        elif kind == "trip" and field == "display_currency":
            nv = _as_str(v).strip().upper()  # blank = automatic: the first expense's currency, else USD
        elif kind == "expense" and field == "amount":
            nv = _as_amount(v)
        elif kind == "entry" and field == "rating":
            nv = _norm_rating(v)
        elif kind == "entry" and field == "country_code":
            nv = _as_str(v).strip().upper()
        elif kind == "day" and field == "color":
            nv = _as_color(v)
        elif spec == TAGS:
            nv = _norm_tags(v)
        elif spec == STR:
            nv = _as_str(v)
        elif spec == NUM:
            nv = _as_num(v)
        elif spec == BOOL:
            nv = _as_bool(v)
        elif spec == OBJ:
            nv = _norm_travel(v) if field == "travel" else _norm_map_view(v)
        elif spec[0] == "list":
            items = v if isinstance(v, list) else []
            nv = [_norm_obj(spec[1], item, seen_ids, changed) for item in items]
        else:  # ("one", kind)
            nv = _norm_obj(spec[1], v, seen_ids, changed) if isinstance(v, dict) and v.get("file") else None
            if nv is not None and not nv["file"]:
                nv = None  # a cover whose path was rejected
        # A field that is simply absent takes its default without counting as
        # a change, so a file from an older version is not rewritten on load.
        if nv != v and not (v is None and _is_default(nv)):
            changed[0] = True
        out[field] = nv
    if kind in ("photo", "attachment") and not STORED_FILE_RE.match(out.get("file", "")):
        out["file"] = ""  # never trust a path that could leave the trip folder
    return out


def _is_default(nv):
    return nv is None or nv is False or nv == "" or nv == []


def blank(kind):
    """A new object of `kind` with a fresh id and every field at its default."""
    return _norm_obj(kind, {}, set(), [False])


def normalise(raw):
    """Normalise a parsed trip.json. Returns (trip, ids_were_added)."""
    changed = [False]
    if not isinstance(raw, dict):
        raise StoreError(422, "trip.json must hold a JSON object")
    trip = _norm_obj("trip", raw, set(), changed)
    ids_changed = changed[0]
    trip["format"] = FORMAT_NAME
    trip["version"] = raw.get("version", FORMAT_VERSION) if isinstance(raw.get("version"), int) else FORMAT_VERSION
    ordered = {"format": trip.pop("format"), "version": trip.pop("version")}
    ordered.update(trip)
    return ordered, ids_changed


def empty_trip(name):
    trip, _ = normalise({"name": name})
    return trip


# ---------------------------------------------------------------------------
# Walking a trip
# ---------------------------------------------------------------------------

def iter_objects(trip):
    """Yield (kind, obj, container_list, parent) for every object with an id."""
    def walk(kind, obj):
        for field, spec in SCHEMA[kind].items():
            if isinstance(spec, tuple) and spec[0] == "list":
                lst = obj.get(field) or []
                for child in lst:
                    yield spec[1], child, lst, obj
                    yield from walk(spec[1], child)
            elif isinstance(spec, tuple) and spec[0] == "one" and obj.get(field):
                yield spec[1], obj[field], None, obj
    yield from walk("trip", trip)


def find(trip, oid):
    for kind, obj, container, parent in iter_objects(trip):
        if obj.get("id") == oid:
            return kind, obj, container, parent
    raise StoreError(404, "no item with id %r in this trip" % oid)


def files_in(kind, obj):
    """Every stored file path referenced by obj and its descendants."""
    out = []
    if kind in ("photo", "attachment") and obj.get("file"):
        out.append(obj["file"])
    for field, spec in SCHEMA[kind].items():
        if isinstance(spec, tuple):
            children = obj.get(field) or []
            if spec[0] == "one":
                children = [children] if children else []
            for c in children:
                out.extend(files_in(spec[1], c))
    return out


# ---------------------------------------------------------------------------
# Field validation for writes coming from the API
# ---------------------------------------------------------------------------

def apply_fields(kind, obj, data, strict=True):
    if not isinstance(data, dict):
        raise StoreError(400, "expected a JSON object")
    allowed = EDITABLE[kind] + (["cover"] if kind == "trip" else [])
    for key, value in data.items():
        if key not in allowed:
            if strict:
                raise StoreError(400, "field %r cannot be set on a %s" % (key, kind))
            continue
        spec = SCHEMA[kind][key]
        if key == "cover":
            if value is not None:
                raise StoreError(400, "cover can only be removed here (null); upload to replace it")
            obj["cover"] = None
        elif kind == "trip" and key == "display_currency":
            if value is not None and not isinstance(value, str):
                raise StoreError(400, "display_currency must be a string")
            code = (value or "").strip().upper()
            if code and not CURRENCY_RE.match(code):
                raise StoreError(400, "display_currency must be a 3-letter code such as EUR, or empty")
            obj[key] = code
        elif kind == "expense" and key == "currency":
            if value is not None and not isinstance(value, str):
                raise StoreError(400, "currency must be a string")
            code = _as_currency(value)
            if not CURRENCY_RE.match(code):
                raise StoreError(400, "currency must be a 3-letter code such as USD")
            obj[key] = code
        elif kind == "expense" and key == "amount":
            if value is None or isinstance(value, str) and not value.strip():
                obj[key] = None
            else:
                num = _as_amount(value) if isinstance(value, (str, int, float)) else None
                if num is None:
                    raise StoreError(400, "amount must be a number (e.g. 84.50) or empty")
                obj[key] = num
        elif kind == "entry" and key == "rating":
            if value is None or value == "":
                obj[key] = None
            else:
                if isinstance(value, bool) or not isinstance(value, (int, float)) or _norm_rating(value) is None:
                    raise StoreError(400, "rating must be a number from 0 to %d, or null" % RATING_MAX)
                obj[key] = value
        elif kind == "entry" and key == "country_code":
            if value is not None and not isinstance(value, str):
                raise StoreError(400, "country_code must be a string")
            code = (value or "").strip().upper()
            if code and not COUNTRY_RE.match(code):
                raise StoreError(400, "country_code must be a two-letter code such as PT, or empty")
            obj[key] = code
        elif kind == "day" and key == "color":
            if value is None or value == "":
                obj[key] = None
            elif isinstance(value, str) and COLOR_RE.match(value.strip()):
                obj[key] = value.strip().lower()
            else:
                raise StoreError(400, "color must be a hex colour like #2d6cdf, or null")
        elif spec == TAGS:
            if value is None:
                value = []
            if not isinstance(value, list) or not all(isinstance(t, str) for t in value):
                raise StoreError(400, "tags must be a list of strings")
            if any(len(t.strip()) > MAX_TAG_LEN for t in value):
                raise StoreError(400, "a tag is at most %d characters" % MAX_TAG_LEN)
            tags = _norm_tags(value, limit=None)
            if len(tags) > MAX_TAGS:
                raise StoreError(400, "at most %d tags" % MAX_TAGS)
            obj[key] = tags
        elif spec == BOOL:
            if not isinstance(value, bool):
                raise StoreError(400, "%s must be true or false" % key)
            obj[key] = value
        elif spec == STR:
            if value is None:
                value = ""
            if not isinstance(value, str):
                raise StoreError(400, "%s must be a string" % key)
            if len(value) > MAX_STR:
                raise StoreError(400, "%s is too long" % key)
            obj[key] = value
        elif spec == NUM:
            if value in (None, ""):
                obj[key] = None
            else:
                num = _as_num(value)
                if num is None:
                    raise StoreError(400, "%s must be a number or null" % key)
                if key == "lat" and not -90 <= num <= 90 or key == "lng" and not -180 <= num <= 180:
                    raise StoreError(400, "%s is out of range" % key)
                obj[key] = num
        elif key == "travel":
            if value is not None and not isinstance(value, dict):
                raise StoreError(400, "travel must be an object or null")
            if value is not None:
                for k, v in value.items():
                    if k not in TRAVEL_KEYS or not isinstance(v, (str, type(None))) or len(v or "") > 500:
                        raise StoreError(400, "travel holds mode, duration and note as strings")
            obj[key] = _norm_travel(value)
        elif key == "map_view":
            if value is not None and _norm_map_view(value) is None:
                raise StoreError(400, "map_view needs numeric lat, lng and zoom, or null")
            obj[key] = _norm_map_view(value)


# ---------------------------------------------------------------------------
# Whole-trip operations: day duplicate, date shift
# ---------------------------------------------------------------------------

def renew_ids(kind, obj):
    """Give obj and every object inside it a fresh id (for a deep copy)."""
    if kind != "trip":
        obj["id"] = new_id(kind)
    for field, spec in SCHEMA[kind].items():
        if not isinstance(spec, tuple):
            continue
        children = obj.get(field) or []
        if spec[0] == "one":
            children = [children] if children else []
        for c in children:
            renew_ids(spec[1], c)


def shift_date(value, days):
    """'2030-05-10' or '2030-05-10T09:00' moved by `days`; anything that does
    not start with a real date comes back unchanged (with False)."""
    m = DATE_PREFIX_RE.match(value or "")
    if not m:
        return value, False
    try:
        d = _dt.date.fromisoformat(m.group(1))
        return (d + _dt.timedelta(days=days)).isoformat() + m.group(2), True
    except (ValueError, OverflowError):
        return value, False


def shift_trip_dates(trip, days):
    """Move the trip's dates and every dated item by `days`. Returns how many
    values changed. Entries carry times only, so they move with their day."""
    count = 0
    targets = [("trip", trip)] + [(k, o) for k, o, _, _ in iter_objects(trip) if k in DATED_FIELDS]
    for kind, obj in targets:
        for field in DATED_FIELDS[kind]:
            new, ok = shift_date(obj.get(field), days)
            if ok:
                obj[field] = new
                count += 1
    return count


# ---------------------------------------------------------------------------
# Record versions and conflict handling (phase U3; README "When two people
# edit at once")
#
# Every editable record carries `version` (an integer from 1), `updated_by`
# (a user id) and `updated_at` (ISO time). The trip's own fields count as one
# record, but its top-level "version" key is the FILE FORMAT version, so the
# trip's record version is `record_version`. A record from before U3 has no
# version: it counts as 0 and gets 1 on its first save (nothing is rewritten
# in bulk). Store.mutate stamps every record whose own fields changed, so all
# write paths (saves, fetches, date shifts, category renames) move versions.
# Moving a record (its place in a list) does not change its version.
# ---------------------------------------------------------------------------

VERSIONED = ("trip", "day", "entry", "flight", "reservation", "todo", "expense")
STAMP_KEYS = ("version", "updated_by", "updated_at")
TRIP_STAMP_KEYS = ("record_version", "updated_by", "updated_at")
CHILD_KEYS = {kind: {k for k, v in fields.items() if isinstance(v, tuple)} for kind, fields in SCHEMA.items()}
KIND_WORDS = {"trip": "trip's details", "day": "day", "entry": "entry", "flight": "flight",
              "reservation": "reservation", "todo": "checklist item", "expense": "expense"}
_MISSING = object()


def version_key(kind):
    return "record_version" if kind == "trip" else "version"


def rec_version(kind, obj):
    """A record's version; 0 for one saved before versions existed (or a
    hand edit that left something odd there)."""
    v = obj.get(version_key(kind))
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else 0


def own_fields(kind, obj):
    """The record's own content: everything but its id, its stamps and its
    child lists (an entry's photos are not the entry's fields)."""
    skip = CHILD_KEYS[kind] | set(TRIP_STAMP_KEYS if kind == "trip" else STAMP_KEYS) | {"id"}
    if kind == "trip":
        skip |= {"format", "version", "slug"}
    return {k: v for k, v in obj.items() if k not in skip}


def record_view(kind, obj):
    """The record as a conflict reply shows it: id, own fields, stamps."""
    out = {"id": obj.get("id")} if kind != "trip" else {}
    out.update(own_fields(kind, obj))
    for k in (TRIP_STAMP_KEYS if kind == "trip" else STAMP_KEYS):
        out[k] = obj.get(k)
    return out


def versioned_records(trip):
    """(key, kind, obj) for the trip and every versioned record in it."""
    yield "_trip", "trip", trip
    for kind, obj, _, _ in iter_objects(trip):
        if kind in VERSIONED:
            yield obj.get("id"), kind, obj


def _fingerprint(kind, obj):
    return json.dumps(own_fields(kind, obj), sort_keys=True, ensure_ascii=False, default=str)


def fingerprints(trip):
    return {key: _fingerprint(kind, obj) for key, kind, obj in versioned_records(trip)}


def stamp(kind, obj, by, ts, new=False):
    obj[version_key(kind)] = 1 if new else rec_version(kind, obj) + 1
    obj["updated_by"] = by
    obj["updated_at"] = ts


def stamp_changes(trip, before, by, ts=None):
    """Stamp each record whose own fields differ from `before` (from
    fingerprints()); a record that was not there before gets version 1
    (a copy made by duplicate-day included, whatever it copied)."""
    ts = ts or now_iso()
    for key, kind, obj in versioned_records(trip):
        old = before.get(key)
        if old is None:
            stamp(kind, obj, by, ts, new=True)
        elif old != _fingerprint(kind, obj):
            stamp(kind, obj, by, ts)


def _normalised(kind, stored, values, strict=True):
    """`values` as apply_fields would store them on this record (so "84.50"
    and 84.5 compare equal), without touching the record."""
    scratch = {k: copy.deepcopy(stored.get(k)) for k in values}
    apply_fields(kind, scratch, values, strict=strict)
    return scratch


def merge_save(kind, stored, data, base, log_base=None):
    """Three-way merge of a save against a record that moved on since the
    saver loaded it. stored: the record now ("theirs"); data: the fields
    being saved ("mine"); base: the saver's copy of those fields as loaded;
    log_base: base values the activity log vouches for (they win).

    Per field: mine equal to theirs (unchanged, or both made the same
    change) is fine; mine equal to base means only they changed it, so
    theirs stays; theirs equal to base means only I changed it, so mine is
    applied; otherwise both changed it differently, a clash. A field with
    no base value cannot be told apart, so a difference there is a clash.

    Returns (apply, from_theirs, clashes): the fields to write, the fields
    where their newer value was kept, and the clashing field names."""
    mine = _normalised(kind, stored, data)
    claimed = {}
    if isinstance(base, dict):
        for k in data:
            if k in base:
                try:
                    claimed[k] = _normalised(kind, stored, {k: base[k]})[k]
                except StoreError:
                    pass  # an unusable base value counts as no base
    claimed.update({k: v for k, v in (log_base or {}).items() if k in data})
    apply, from_theirs, clashes = {}, [], []
    for k in data:
        theirs = stored.get(k)
        if mine[k] == theirs:
            apply[k] = data[k]
            continue
        b = claimed.get(k, _MISSING)
        if b is _MISSING:
            clashes.append(k)
        elif mine[k] == b:
            from_theirs.append(k)
        elif theirs == b:
            apply[k] = data[k]
        else:
            clashes.append(k)
    return apply, from_theirs, clashes


def _line_fields(rec):
    """{field: (old, new)} from an activity "update" line."""
    if rec.get("field"):
        return {rec["field"]: (rec.get("old"), rec.get("new"))}
    old, new = rec.get("old"), rec.get("new")
    if isinstance(old, dict) and isinstance(new, dict):
        return {k: (old.get(k), new.get(k)) for k in new}
    return {}


def _clipped(v):
    """Was this value cut short by _clip (so it is not the real value)?"""
    if isinstance(v, str):
        return len(v) == ACTIVITY_MAX_VALUE + 1 and v.endswith("…")
    if isinstance(v, dict):
        return any(_clipped(x) for x in v.values() if isinstance(x, str))
    return False


def log_base_values(lines, record_id, base_version, stored, kind):
    """What the activity log says the record's fields were at base_version.

    Only field saves write versioned lines ("update" with "version"), and
    each lists every field it changed. The log is used only when it holds
    one such line for EVERY version from base_version + 1 up to the stored
    version, and its newest values match the stored record: anything else
    (a date shift or a fetch in between, a failed append, a hand-restored
    trip.json) and it says nothing, and the saver's own snapshot is used.
    Returns {field: value at base_version} (clipped values left out)."""
    current = rec_version(kind, stored)
    if base_version >= current:
        return {}
    by_version = {}
    for rec in lines:
        v = rec.get("version")
        if rec.get("action") == "update" and rec.get("record_id") == record_id and isinstance(v, int):
            by_version[v] = rec
    out, seen, latest = {}, set(), {}
    for v in range(base_version + 1, current + 1):
        rec = by_version.get(v)
        if rec is None:
            return {}
        for k, (old, new) in _line_fields(rec).items():
            if k not in seen:
                seen.add(k)
                if not _clipped(old):
                    out[k] = old
            latest[k] = new
    for k, new in latest.items():
        if not _clipped(new) and stored.get(k) != new:
            return {}  # the log describes a different history than the file
    return out


def field_setters(lines, record_id, base_version):
    """{field: (user_id, ts)}: who last changed each field after base_version,
    from versioned activity lines."""
    out = {}
    for rec in lines:
        v = rec.get("version")
        if rec.get("action") == "update" and rec.get("record_id") == record_id and isinstance(v, int) and v > base_version:
            for k in _line_fields(rec):
                out[k] = (rec.get("user_id"), rec.get("ts"))
    return out


# ---------------------------------------------------------------------------
# The store
# ---------------------------------------------------------------------------

def default_meta():
    return {"owner_id": None, "acl": {}, "deleted_at": None, "deleted_by": None}


def normalise_meta(raw):
    """Lenient, like trip.json: bad values fall back, unknown keys stay."""
    out = dict(raw) if isinstance(raw, dict) else {}
    owner = out.get("owner_id")
    out["owner_id"] = owner if isinstance(owner, str) and owner else None
    acl = out.get("acl") if isinstance(out.get("acl"), dict) else {}
    out["acl"] = {k: v for k, v in acl.items() if isinstance(k, str) and k and v in META_ROLES and k != out["owner_id"]}
    for k in ("deleted_at", "deleted_by"):
        out[k] = out.get(k) if isinstance(out.get(k), str) and out.get(k) else None
    return out


def _clip(v):
    """Long strings (notes, descriptions) are cut to ACTIVITY_MAX_VALUE
    characters plus an ellipsis, at the top level and one object deep."""
    if isinstance(v, str) and len(v) > ACTIVITY_MAX_VALUE:
        return v[:ACTIVITY_MAX_VALUE] + "\u2026"
    if isinstance(v, dict):
        return {k: _clip(x) if isinstance(x, str) else x for k, x in v.items()}
    return v


def slugify(name):
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    s = re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:60].strip("-")
    return s or "trip"


class Store:
    def __init__(self, data_dir):
        self.root = os.path.abspath(data_dir)
        self.trips_dir = os.path.join(self.root, "trips")
        # Two kinds of lock. `lock` guards app-wide files (settings.json,
        # meta.json, the trips folder itself when a slug is chosen). Each
        # trip has its own `trip_lock(slug)`, held across load -> version
        # check -> apply -> stamp -> write, so two saves to one trip run one
        # after the other and saves to different trips never wait for each
        # other. Order: `lock` may be held while taking a trip lock, never
        # the reverse.
        #
        # ASSUMPTION: one server process owns DATA_DIR. These are in-process
        # locks; two processes writing the same trips would need file locks
        # (README "When two people edit at once").
        self.lock = threading.RLock()
        self._trip_locks = {}
        self._trip_locks_guard = threading.Lock()
        # Who owns a trip that has no meta.json: set by the server to the
        # first admin's id (None while there are no accounts).
        self.default_owner = lambda: None
        # Called as fn(slug, record) after each activity line is written
        # (the server's live-update hook); a failing listener is ignored.
        self.activity_listeners = []
        # Parse cache (optimisation O1): slug -> (stamp, normalised trip).
        # See _cached_parse for the rule.
        self._parsed = collections.OrderedDict()
        self._parsed_guard = threading.Lock()
        # Photo thumbnails (O2), derivatives under DATA_DIR/cache/thumbs.
        from .thumbs import Thumbs  # (a leaf module; imported here to keep store.py's imports flat)
        self.thumbs = Thumbs(self.root)
        os.makedirs(self.trips_dir, exist_ok=True)

    def trip_lock(self, slug):
        """The trip's write lock (an RLock, so load() inside mutate() is fine)."""
        with self._trip_locks_guard:
            lk = self._trip_locks.get(slug)
            if lk is None:
                lk = self._trip_locks[slug] = threading.RLock()
            return lk

    # -- paths --------------------------------------------------------------

    def trip_dir(self, slug):
        if not isinstance(slug, str) or not SLUG_RE.match(slug):
            raise StoreError(404, "no such trip")
        return os.path.join(self.trips_dir, slug)

    def file_path(self, slug, rel):
        if not STORED_FILE_RE.match(rel or "") or ".." in rel:
            raise StoreError(404, "no such file")
        base = os.path.realpath(self.trip_dir(slug))
        path = os.path.realpath(os.path.join(base, rel))
        if not path.startswith(base + os.sep):
            raise StoreError(404, "no such file")
        return path

    # -- read ---------------------------------------------------------------

    def has_trips(self):
        """Does the trips folder hold anything a trip could be? Any folder
        with a trip-like name counts, even one whose trip.json is missing or
        broken, because create_trip's slug de-collision would step around it
        too. Hidden entries (temp files) do not count."""
        with os.scandir(self.trips_dir) as it:
            return any(e.is_dir() and SLUG_RE.match(e.name) for e in it)

    def list_trips(self):
        out = []
        for slug in sorted(os.listdir(self.trips_dir)):
            d = os.path.join(self.trips_dir, slug)
            if not SLUG_RE.match(slug) or not os.path.isfile(os.path.join(d, "trip.json")):
                continue
            try:
                trip = self.peek(slug)
            except StoreError as e:
                out.append({"slug": slug, "name": slug, "error": e.message})
                continue
            out.append({
                "slug": slug, "name": trip["name"], "summary": trip["summary"],
                "start_date": trip["start_date"], "end_date": trip["end_date"],
                "cover": trip["cover"]["file"] if trip["cover"] else None,
                "days": len(trip["days"]), "flights": len(trip["flights"]),
                "reservations": len(trip["reservations"]),
            })
        out.sort(key=lambda t: (t.get("start_date") or "9999", t["name"].lower()))
        return out

    def load(self, slug, persist=True):
        """The trip, normalised: a private copy the caller may change.
        persist=False never writes (the share-link view reads only, even
        when normalisation would fill in ids)."""
        return json_copy(self.peek(slug, persist))

    def peek(self, slug, persist=True):
        """The trip, normalised, as held in the parse cache: SHARED with
        every other caller and thread, so READ IT ONLY. For scans over many
        trips (the trips list, flight sync and log, search, share links)
        where a copy per trip would cost more than the parse saved. Anything
        that changes the trip uses load() or mutate()."""
        path = os.path.join(self.trip_dir(slug), "trip.json")
        hit = self._cache_hit(slug, path)
        if hit is not None:
            return hit
        with self.trip_lock(slug):
            return self._cached_parse(slug, path, persist)

    # Parse cache (O1). Rule: an entry is used only while trip.json has the
    # very stamp it was parsed from: (inode, size, mtime_ns, ctime_ns), the
    # UserStore pattern plus inode and ctime, so an atomic replace (a new
    # inode: _write, editors, archive import, trash restore) always misses.
    # Every write through the store also drops the entry (_write, under the
    # trip lock), so a store write is never followed by a stale read even
    # within one mtime tick. The residual case, a hand edit in place that
    # keeps the size within the same timestamp tick, is the one UserStore
    # accepts too. Errors are never cached. Bounded LRU: PARSE_CACHE_MAX.
    PARSE_CACHE_MAX = 512

    @staticmethod
    def _stamp(st):
        return (st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)

    def _cache_hit(self, slug, path):
        with self._parsed_guard:
            got = self._parsed.get(slug)
        if got is None:
            return None
        try:
            st = os.stat(path)
        except OSError:
            return None  # the miss path gives the proper 404
        if self._stamp(st) != got[0]:
            return None
        with self._parsed_guard:
            if slug in self._parsed:
                self._parsed.move_to_end(slug)
        return got[1]

    def _cached_parse(self, slug, path, persist):
        """Parse under the trip lock. The stamp is taken from the open file
        itself (fstat), so the content cached is the content that stamp
        describes, whatever renames happen around it."""
        try:
            with open(path, encoding="utf-8") as f:
                stamp = self._stamp(os.fstat(f.fileno()))
                with self._parsed_guard:
                    got = self._parsed.get(slug)
                if got is not None and got[0] == stamp:
                    return got[1]  # another thread parsed it while we waited
                raw = json.load(f)
        except FileNotFoundError:
            self._forget(slug)
            raise StoreError(404, "no such trip")
        except (ValueError, UnicodeDecodeError) as e:
            self._forget(slug)
            raise StoreError(422, "trip.json could not be read: %s" % e)
        trip, ids_added = normalise(raw)
        trip["slug"] = slug
        if ids_added:
            if not persist:
                return trip  # not cached: the next persisting load writes the ids
            # Persist new ids and filled-in fields at once, so ids handed
            # to clients stay valid. A read-only data dir still loads.
            try:
                self._write(slug, trip)
            except OSError:
                return trip
            try:
                stamp = self._stamp(os.stat(path))
            except OSError:
                return trip
        with self._parsed_guard:
            self._parsed[slug] = (stamp, trip)
            self._parsed.move_to_end(slug)
            while len(self._parsed) > self.PARSE_CACHE_MAX:
                self._parsed.popitem(last=False)
        return trip

    def _forget(self, slug):
        with self._parsed_guard:
            self._parsed.pop(slug, None)

    # -- write --------------------------------------------------------------

    def _write(self, slug, trip):
        # Callers hold the trip lock, so no parse of the old file can be
        # cached between this and the replace below (see the cache rule).
        self._forget(slug)
        d = self.trip_dir(slug)
        os.makedirs(d, exist_ok=True)
        data = {k: v for k, v in trip.items() if k != "slug"}
        path = os.path.join(d, "trip.json")
        fd, tmp = tempfile.mkstemp(prefix=".trip-", suffix=".tmp", dir=d)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
                f.write("\n")
                f.flush()
                os.fsync(f.fileno())
            if os.path.exists(path):
                shutil.copy2(path, path + ".bak")
            os.replace(tmp, path)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise

    def mutate(self, slug, fn, by=None):
        """Load, apply fn(trip) -> result, stamp what changed, save; return
        (trip, result). Runs under the trip's write lock, so a version check
        made inside fn still holds when the file is written. fn may raise
        (a ConflictError, a 404) and nothing is written. `by`: the user id
        recorded in the stamps ("_system" when not given)."""
        with self.trip_lock(slug):
            trip = self.load(slug)
            before = fingerprints(trip)
            result = fn(trip)
            stamp_changes(trip, before, by or "_system")
            self._write(slug, trip)
        with self.lock:  # meta.json is an app-wide file (see __init__)
            self._ensure_meta(slug)
        return trip, result

    # -- versions and conflicts (U3) -----------------------------------------

    def read_activity_tail(self, slug, max_bytes=512 * 1024):
        """The activity records in the last `max_bytes` of the log (whole
        lines only), oldest first: cheap enough to read under the lock."""
        out = []
        try:
            with open(os.path.join(self.trip_dir(slug), ACTIVITY_FILE), "rb") as f:
                f.seek(0, os.SEEK_END)
                size = f.tell()
                f.seek(max(0, size - max_bytes))
                data = f.read()
        except (FileNotFoundError, StoreError):
            return out
        if size > max_bytes:
            data = data.split(b"\n", 1)[1] if b"\n" in data else b""
        for line in data.splitlines():
            try:
                rec = json.loads(line.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                continue
            if isinstance(rec, dict):
                out.append(rec)
        return out

    def check_save(self, slug, kind, obj, data, base_version, base):
        """Call inside mutate, before applying a save of `data` to `obj`.

        base_version None: an unchecked save (API scripts, one-tap controls):
        `data` as given. Equal to the stored version: `data` as given. Older:
        merge field by field (merge_save) with the saver's `base` snapshot,
        checked against the activity log; a clash raises ConflictError and
        nothing is written. Returns (fields to apply, merge report or None)."""
        current = rec_version(kind, obj)
        if base_version is None or base_version == current:
            return data, None
        rid = obj.get("id") if kind != "trip" else None
        lines = self.read_activity_tail(slug)
        log_base = log_base_values(lines, rid, base_version, obj, kind)
        apply, from_theirs, clashes = merge_save(kind, obj, data, base, log_base)
        if clashes:
            mine = _normalised(kind, obj, {k: data[k] for k in clashes})
            setters = field_setters(lines, rid, base_version)
            resolved = {k: (obj.get(k) if k in from_theirs else _normalised(kind, obj, {k: data[k]})[k])
                        for k in data if k not in clashes}
            info = self.conflict_info("update", kind, obj, base_version)
            info["resolved"] = resolved
            for k in clashes:
                by, at = setters.get(k, (obj.get("updated_by"), obj.get("updated_at")))
                c = {"field": k, "theirs": obj.get(k), "mine": mine[k], "by": by, "at": at}
                b = log_base.get(k, (base or {}).get(k, _MISSING) if isinstance(base, dict) else _MISSING)
                if b is not _MISSING:
                    c["base"] = b
                info["clashes"].append(c)
            raise ConflictError(info)
        return apply, {"merged": True, "from_theirs": from_theirs, "base_version": base_version,
                       "by": obj.get("updated_by"), "at": obj.get("updated_at")}

    def check_version(self, kind, obj, base_version, action):
        """Deletes and moves: refuse (ConflictError) when the record changed
        since the caller loaded it. None skips the check (as before U3)."""
        if base_version is not None and base_version != rec_version(kind, obj):
            raise ConflictError(self.conflict_info(action, kind, obj, base_version))

    @staticmethod
    def conflict_info(action, kind, obj, base_version):
        """The 409 body (names are added by the server):
        {"code": "conflict", "action": "update"|"delete"|"move", "kind",
         "record_id", "version" (resubmit with this as base_version),
         "base_version", "updated_by", "updated_at", "current" (the record
         now: id, own fields, stamps), "clashes": [{"field", "theirs",
         "mine", "base"?, "by", "at"}], and for an update "resolved": the
         merged value of every other field that was sent}."""
        return {"code": "conflict", "action": action, "kind": kind,
                "record_id": obj.get("id") if kind != "trip" else None,
                "version": rec_version(kind, obj), "base_version": base_version,
                "updated_by": obj.get("updated_by"), "updated_at": obj.get("updated_at"),
                "current": record_view(kind, obj), "clashes": []}

    # -- meta.json and activity.jsonl ----------------------------------------

    def meta_path(self, slug):
        return os.path.join(self.trip_dir(slug), META_FILE)

    def load_meta(self, slug):
        """(meta, on_disk). A missing file gives the default meta (owner
        None: the first admin); an unreadable one is a 422, never guessed
        at, since it decides who may see the trip."""
        try:
            with open(self.meta_path(slug), encoding="utf-8") as f:
                raw = json.load(f)
        except FileNotFoundError:
            return default_meta(), False
        except (ValueError, UnicodeDecodeError) as e:
            raise StoreError(422, "meta.json could not be read: %s" % e)
        return normalise_meta(raw), True

    def save_meta(self, slug, meta):
        d = self.trip_dir(slug)
        fd, tmp = tempfile.mkstemp(prefix=".meta-", suffix=".tmp", dir=d)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(normalise_meta(meta), f, indent=2, ensure_ascii=False)
                f.write("\n")
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, os.path.join(d, META_FILE))
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise

    def update_meta(self, slug, fn):
        """Read-modify-write meta.json: fn(meta) -> result. A missing file
        starts from the default with the default owner filled in."""
        with self.lock:
            if not os.path.isfile(os.path.join(self.trip_dir(slug), "trip.json")):
                raise StoreError(404, "no such trip")
            meta, _ = self.load_meta(slug)
            if meta["owner_id"] is None:
                meta["owner_id"] = self.default_owner()
            meta["deleted_at"] = meta["deleted_by"] = None  # a live trip (restored by hand)
            result = fn(meta)
            self.save_meta(slug, meta)
            return meta, result

    def _ensure_meta(self, slug):
        """Write meta.json lazily on a trip's first save after the upgrade,
        once there is an owner to record."""
        if os.path.exists(self.meta_path(slug)):
            return
        owner = self.default_owner()
        if owner:
            meta = default_meta()
            meta["owner_id"] = owner
            try:
                self.save_meta(slug, meta)
            except OSError:
                pass

    def append_activity(self, slug, user_id, action, record_id=None, field=None, old=None, new=None, version=None):
        """One line in activity.jsonl per save operation. A failed append
        never fails the save that was already made. `version` (U3): the
        record's version after a field save, given only when the line lists
        every field that save changed (see log_base_values)."""
        record = {"ts": now_iso(), "user_id": user_id, "action": action, "record_id": record_id,
                  "field": field, "old": _clip(old), "new": _clip(new)}
        if version is not None:
            record["version"] = version
        line = json.dumps(record, ensure_ascii=False)
        try:
            with self.trip_lock(slug), open(os.path.join(self.trip_dir(slug), ACTIVITY_FILE), "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except (OSError, StoreError):
            pass
        # The save has landed whether or not the line was written: tell the
        # listeners either way (outside the lock).
        for fn in list(self.activity_listeners):
            try:
                fn(slug, record)
            except Exception:
                pass

    def read_activity(self, slug, limit=200):
        """The newest `limit` activity records, oldest first."""
        out = []
        try:
            with open(os.path.join(self.trip_dir(slug), ACTIVITY_FILE), encoding="utf-8") as f:
                for line in f:
                    try:
                        rec = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(rec, dict):
                        out.append(rec)
        except FileNotFoundError:
            pass
        return out[-limit:]

    def create_trip(self, data, owner_id=None):
        """A new trip; meta.json records owner_id (or the default owner)."""
        data = dict(data or {})
        name = data.get("name")
        if not isinstance(name, str) or not name.strip():
            name = "Untitled trip"
            data["name"] = name
        with self.lock:
            base = slugify(name)
            slug, n = base, 2
            while os.path.exists(os.path.join(self.trips_dir, slug)):
                slug, n = "%s-%d" % (base, n), n + 1
            trip = empty_trip(name)
            apply_fields("trip", trip, data)
            stamp("trip", trip, owner_id or "_system", now_iso(), new=True)
            os.makedirs(os.path.join(self.trips_dir, slug))
            for sub in ("images", "attachments"):
                os.makedirs(os.path.join(self.trips_dir, slug, sub), exist_ok=True)
            self._write(slug, trip)
            owner = owner_id or self.default_owner()
            if owner:
                meta = default_meta()
                meta["owner_id"] = owner
                self.save_meta(slug, meta)
        trip["slug"] = slug
        return trip

    def delete_trip(self, slug, by=None):
        """Soft delete: record deleted_at / deleted_by in meta.json, then
        move the folder to .trash with a trash record (.trashinfo.json:
        deletion time, who, and the origin trips/<slug>). The trash keeps it
        for trash.RETENTION_DAYS, then the daily trash-purge job erases it;
        Settings -> Trash restores it. A trip found in trips/ is live,
        whatever its meta says (deleted_at is cleared on its next meta write)."""
        from . import trash as _trash  # (trash.py imports this module)
        with self.lock, self.trip_lock(slug):
            d = self.trip_dir(slug)
            if not os.path.isdir(d):
                raise StoreError(404, "no such trip")
            try:
                meta, _ = self.load_meta(slug)
            except StoreError:
                meta = default_meta()
            if meta["owner_id"] is None:
                meta["owner_id"] = self.default_owner()
            trash = _trash._trash_checked(self, create=True)  # refuses a linked .trash
            when = now_iso()
            meta["deleted_at"], meta["deleted_by"] = when, by
            self.save_meta(slug, meta)
            try:
                with open(os.path.join(d, "trip.json"), encoding="utf-8") as f:
                    name = json.load(f).get("name")
            except (OSError, ValueError, UnicodeDecodeError, AttributeError):
                name = None
            # The record is written before the move, so an entry never sits
            # in the trash without its deletion time and origin.
            _trash.write_record(d, _trash.make_record(
                "trip", name if isinstance(name, str) and name.strip() else slug,
                {"kind": "trip", "slug": slug, "path": "trips/" + slug}, by, when))
            try:
                os.replace(d, os.path.join(trash, _trash.entry_name(slug)))
                self._forget(slug)  # frees the memory; a later load is a 404 anyway
                self.thumbs.forget_trip(slug)  # derivatives go with the trip (restore remakes them)
            except BaseException:
                try:
                    os.unlink(os.path.join(d, _trash.RECORD))
                except OSError:
                    pass
                raise

    def remove_files(self, slug, rels):
        for rel in rels:
            try:
                os.unlink(self.file_path(slug, rel))
            except (StoreError, FileNotFoundError):
                pass
            if isinstance(rel, str):
                self.thumbs.forget(slug, rel)

    # -- app settings (DATA_DIR/settings.json, see settings.py) -------------

    @property
    def settings_path(self):
        return os.path.join(self.root, "settings.json")

    def _settings_raw(self):
        """settings.json as parsed, or None when there is none."""
        with self.lock:
            try:
                with open(self.settings_path, encoding="utf-8") as f:
                    return json.load(f)
            except FileNotFoundError:
                return None
            except (ValueError, UnicodeDecodeError) as e:
                raise StoreError(422, "settings.json could not be read: %s" % e)

    def load_settings(self):
        """The saved settings, normalised; defaults when there is no file.
        A file that is not valid JSON is a 422 and is never overwritten."""
        from . import settings
        raw = self._settings_raw()
        return settings.defaults() if raw is None else settings.normalise(raw)

    def settings_or_defaults(self):
        """For rendering: a broken settings file must not stop the page."""
        from . import settings
        try:
            return self.load_settings()
        except StoreError:
            return settings.defaults()

    def update_settings(self, update):
        """Validate and merge `update`, save atomically, return the result."""
        from . import settings
        with self.lock:
            raw = self._settings_raw()
            new = settings.apply_update(self.load_settings(), update)
            # Defaults stay defaults: a section the file never held and this
            # update does not touch is not written (so a theme change does
            # not freeze the default category list into the file).
            saved = {k: v for k, v in new.items()
                     if k in (update or {}) or (isinstance(raw, dict) and k in raw) or k not in settings.DEFAULTS}
            self._save_settings(saved)
            return new

    def update_settings_section(self, name, fn):
        """Read-modify-write one namespace of settings.json for the app's own
        bookkeeping (the scheduler's job state): fn(current raw value or None)
        returns the new value. Every other namespace is written back exactly
        as it was on disk. A settings.json that is not valid JSON raises a
        422 StoreError and is never overwritten."""
        with self.lock:
            raw = self._settings_raw()
            raw = dict(raw) if isinstance(raw, dict) else {}
            raw[name] = fn(raw.get(name))
            self._save_settings(raw)
            return raw[name]

    def _save_settings(self, saved):
        path = self.settings_path
        fd, tmp = tempfile.mkstemp(prefix=".settings-", suffix=".tmp", dir=self.root)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(saved, f, indent=2, ensure_ascii=False)
                f.write("\n")
                f.flush()
                os.fsync(f.fileno())
            if os.path.exists(path):
                shutil.copy2(path, path + ".bak")
            os.replace(tmp, path)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise

    def duplicate_day(self, slug, day_id, by=None):
        """Deep-copy a day (entries, travel, photos, documents) and insert it
        right after the original. Everything gets new ids, and photo and
        document files are copied too, so deleting either day never removes
        the other's files. A file missing on disk is left out of the copy."""
        copied = []

        def dup(trip):
            kind, day, container, _ = find(trip, day_id)
            if kind != "day":
                raise StoreError(404, "no day with id %r" % day_id)
            new = copy.deepcopy(day)
            renew_ids("day", new)
            for entry in new["entries"]:
                for key in ("photos", "attachments"):
                    kept = []
                    for item in entry[key]:
                        rel = self.copy_file(slug, item["file"]) if item.get("file") else None
                        if rel:
                            copied.append(rel)
                            item["file"] = rel
                            kept.append(item)
                    entry[key] = kept
            container.insert(container.index(day) + 1, new)
            return new
        try:
            return self.mutate(slug, dup, by=by)
        except BaseException:
            self.remove_files(slug, copied)
            raise

    def rename_category(self, old, new, by=None):
        """Rename a category in the registry AND in every entry that uses it
        (days and ideas, in every trip; matched case-insensitively), so no
        entry is silently left on a name the registry no longer has.

        A trip whose trip.json cannot be read is skipped and reported. Each
        trip is written atomically with its .bak, as for any other save."""
        from . import settings
        for label, v in (("from", old), ("to", new)):
            if not isinstance(v, str) or not v.strip():
                raise StoreError(400, "%r must be a non-empty category name" % label)
        old, new = old.strip(), new.strip()
        if len(new) > settings.MAX_CATEGORY_LEN:
            raise StoreError(400, "a category name is at most %d characters" % settings.MAX_CATEGORY_LEN)
        with self.lock:
            current = self.load_settings()
            cats = current["categories"]
            match = [c for c in cats if c["name"].lower() == old.lower()]
            if not match:
                raise StoreError(404, "no category named %r" % old)
            if new.lower() != old.lower() and any(c["name"].lower() == new.lower() for c in cats):
                raise StoreError(409, "a category named %r already exists" % new)
            entries, trips, skipped = 0, [], []
            for slug in sorted(os.listdir(self.trips_dir)):
                if not SLUG_RE.match(slug) or not os.path.isfile(os.path.join(self.trips_dir, slug, "trip.json")):
                    continue
                with self.trip_lock(slug):
                    try:
                        trip = self.load(slug)
                    except StoreError:
                        skipped.append(slug)
                        continue
                    n, ts = 0, now_iso()
                    for kind, obj, _, _ in iter_objects(trip):
                        if kind == "entry" and obj["category"].strip().lower() == old.lower():
                            if obj["category"] != new:
                                stamp("entry", obj, by or "_system", ts)
                            obj["category"] = new
                            n += 1
                    if n:
                        self._write(slug, trip)
                        entries += n
                        trips.append(slug)
            renamed = [dict(c, name=new) if c is match[0] else c for c in cats]
            saved = self.update_settings({"categories": renamed})
        return {"settings": saved, "entries": entries, "trips": trips, "skipped": skipped}

    def copy_file(self, slug, rel):
        """A copy of a stored file under a new name; returns its path, or
        None when the original is missing."""
        try:
            with open(self.file_path(slug, rel), "rb") as f:
                data = f.read()
        except (StoreError, OSError):
            return None
        folder, name = rel.split("/", 1)
        return self.save_file(slug, folder, re.sub(r"^[0-9a-f]{8}-", "", name), data)

    def save_file(self, slug, folder, original_name, data):
        """Store `data` under a new unique name in the trip's folder and
        return its path. Never replaces an existing file: the name gets a
        random prefix, and a (vanishingly unlikely) clash picks another."""
        stem, ext = os.path.splitext(original_name or "file")
        stem = re.sub(r"[^A-Za-z0-9_-]+", "-", unicodedata.normalize("NFKD", stem)
                      .encode("ascii", "ignore").decode()).strip("-")[:60] or "file"
        d = os.path.join(self.trip_dir(slug), folder)
        os.makedirs(d, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".up-", dir=d)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            for _ in range(20):
                rel = "%s/%s-%s%s" % (folder, secrets.token_hex(4), stem, ext.lower())
                target = os.path.join(self.trip_dir(slug), rel)
                try:
                    os.link(tmp, target)  # fails if the name is taken: no overwrite
                except FileExistsError:
                    continue
                except OSError:  # a filesystem without hard links
                    if os.path.lexists(target):
                        continue
                    os.replace(tmp, target)
                    return rel
                os.unlink(tmp)
                return rel
            raise StoreError(500, "could not find a free file name")
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise
