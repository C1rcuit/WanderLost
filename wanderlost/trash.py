"""The trash: DATA_DIR/.trash, where deleted things wait before they are erased.

Every entry is one direct child of .trash. Today that is a deleted trip's
folder, named <slug>-<YYYYmmdd-HHMMSS>-<4 hex>. From this version on each
entry carries a record, ENTRY/.trashinfo.json:

    {"format": "wanderlost-trash", "version": 1,
     "type": "trip", "name": "Oregon & WI",
     "deleted_at": "2026-12-04T21:22:07+00:00", "deleted_by": "<user id>",
     "origin": {"kind": "trip", "slug": "oregon-wi", "path": "trips/oregon-wi"}}

Entries from before the record existed are still understood: a folder with a
trip.json whose name has the shape above is a trip whose origin is that slug
(the only place delete_trip ever moved trips from); its deletion time is
meta.json's deleted_at, else the folder's modification time. Anything else
(a stray file, a folder of unknown shape) is listed and can be erased, but
not restored, since where it came from is not known.

Lifecycle: entries older than RETENTION_DAYS are erased by the daily
"trash-purge" job (server.make_jobs); admins can restore, erase one, or empty
the trash from Settings -> Trash (GET/POST/DELETE /api/trash...).

Safety: erasing only ever touches a direct child of .trash, found by name
in a directory listing of .trash itself (never a path from a request), and
never follows a symbolic link. A .trash that is itself a link is refused.
"""

import datetime as _dt
import json
import os
import re
import secrets
import shutil
import tempfile

from .store import SLUG_RE, StoreError, now_iso

TRASH_DIR = ".trash"
RECORD = ".trashinfo.json"
FORMAT = "wanderlost-trash"
RETENTION_DAYS = 30

# Names the app gives entries (and the only ones it will act on): no
# leading dot, so temp files and the like are never touched.
ENTRY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,200}$")
LEGACY_TRIP_RE = re.compile(r"^([a-z0-9][a-z0-9-]{0,79})-\d{8}-\d{6}-[0-9a-f]{4}$")
TYPES = ("trip", "file", "folder", "other")


def trash_dir(store):
    return os.path.join(store.root, TRASH_DIR)


def _trash_checked(store, create=False):
    """The trash folder's path, or None when there is none. Refuses a
    .trash that is a symbolic link: erasing must stay inside DATA_DIR."""
    path = trash_dir(store)
    if create:
        os.makedirs(path, exist_ok=True)
    if not os.path.lexists(path):
        return None
    if os.path.islink(path) or not os.path.isdir(path):
        raise StoreError(500, "%s is not a plain folder; the trash is left alone" % TRASH_DIR)
    return path


def entry_name(slug, now=None):
    """A fresh entry name for a deleted trip (the shape delete_trip always used)."""
    stamp = (now or _dt.datetime.now()).strftime("%Y%m%d-%H%M%S")
    return "%s-%s-%s" % (slug, stamp, secrets.token_hex(2))


def make_record(type_, name, origin, deleted_by=None, deleted_at=None):
    return {"format": FORMAT, "version": 1, "type": type_, "name": name or "",
            "deleted_at": deleted_at or now_iso(), "deleted_by": deleted_by, "origin": origin}


def write_record(folder, record):
    """Write folder/.trashinfo.json atomically."""
    fd, tmp = tempfile.mkstemp(prefix=".trashinfo-", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(record, f, indent=2, ensure_ascii=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, os.path.join(folder, RECORD))
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            v = json.load(f)
        return v if isinstance(v, dict) else None
    except (OSError, ValueError, UnicodeDecodeError):
        return None


def parse_time(s):
    """An aware datetime from an ISO string, or None."""
    if not isinstance(s, str) or not s:
        return None
    try:
        t = _dt.datetime.fromisoformat(s)
    except ValueError:
        return None
    return t if t.tzinfo else t.astimezone()


def _size(path):
    """Bytes on disk under path (links counted as themselves, never followed)."""
    try:
        st = os.lstat(path)
    except OSError:
        return 0
    if not os.path.isdir(path) or os.path.islink(path):
        return st.st_size
    total = 0
    for dirpath, dirnames, filenames in os.walk(path, followlinks=False):
        for n in filenames + [d for d in dirnames if os.path.islink(os.path.join(dirpath, d))]:
            try:
                total += os.lstat(os.path.join(dirpath, n)).st_size
            except OSError:
                pass
    return total


def _origin_ok(origin):
    return (isinstance(origin, dict) and origin.get("kind") == "trip"
            and isinstance(origin.get("slug"), str) and SLUG_RE.match(origin["slug"]))


def describe(trash, name, now=None):
    """What is known about one entry, or None when it is not an entry the
    app acts on (hidden names, vanished files)."""
    if not ENTRY_RE.match(name):
        return None
    path = os.path.join(trash, name)
    try:
        st = os.lstat(path)
    except OSError:
        return None
    now = now or _dt.datetime.now(_dt.timezone.utc)
    mtime = _dt.datetime.fromtimestamp(st.st_mtime, _dt.timezone.utc)
    is_link = os.path.islink(path)
    is_dir = not is_link and os.path.isdir(path)
    out = {"id": name, "type": "other" if is_link else ("folder" if is_dir else "file"), "name": name,
           "deleted_at": None, "time_source": "mtime", "deleted_by": None,
           "origin": None, "origin_source": None, "restorable": False}
    deleted = None
    rec = _read_json(os.path.join(path, RECORD)) if is_dir else None
    if rec and rec.get("format") == FORMAT and parse_time(rec.get("deleted_at")):
        deleted = parse_time(rec["deleted_at"])
        out["time_source"] = "recorded"
        out["type"] = rec.get("type") if rec.get("type") in TYPES else out["type"]
        out["name"] = rec["name"] if isinstance(rec.get("name"), str) and rec["name"] else name
        out["deleted_by"] = rec.get("deleted_by") if isinstance(rec.get("deleted_by"), str) else None
        if _origin_ok(rec.get("origin")):
            out["origin"] = {"kind": "trip", "slug": rec["origin"]["slug"],
                             "path": "trips/" + rec["origin"]["slug"]}
            out["origin_source"] = "recorded"
    elif is_dir and os.path.isfile(os.path.join(path, "trip.json")):
        # An entry from before records: a trip folder delete_trip moved here.
        out["type"] = "trip"
        trip = _read_json(os.path.join(path, "trip.json")) or {}
        if isinstance(trip.get("name"), str) and trip["name"].strip():
            out["name"] = trip["name"]
        meta = _read_json(os.path.join(path, "meta.json")) or {}
        if parse_time(meta.get("deleted_at")):
            deleted = parse_time(meta["deleted_at"])
            out["time_source"] = "meta"
        if isinstance(meta.get("deleted_by"), str) and meta["deleted_by"]:
            out["deleted_by"] = meta["deleted_by"]
        m = LEGACY_TRIP_RE.match(name)
        if m:
            out["origin"] = {"kind": "trip", "slug": m.group(1), "path": "trips/" + m.group(1)}
            out["origin_source"] = "folder name"
    deleted = deleted or mtime
    out["deleted_at"] = deleted.astimezone(_dt.timezone.utc).replace(microsecond=0).isoformat()
    age = now - deleted
    out["age_days"] = max(0, int(age.total_seconds() // 86400))
    out["purge_at"] = (deleted + _dt.timedelta(days=RETENTION_DAYS)).astimezone(
        _dt.timezone.utc).replace(microsecond=0).isoformat()
    out["expired"] = age > _dt.timedelta(days=RETENTION_DAYS)
    out["restorable"] = out["type"] == "trip" and out["origin"] is not None and is_dir \
        and os.path.isfile(os.path.join(path, "trip.json"))
    out["size"] = _size(path)
    return out


def entries(store, now=None):
    """Every entry, newest deletion first."""
    with store.lock:
        trash = _trash_checked(store)
        if trash is None:
            return []
        out = [d for d in (describe(trash, n, now) for n in os.listdir(trash)) if d]
    out.sort(key=lambda d: d["deleted_at"], reverse=True)
    return out


def _find(trash, entry_id):
    """The entry's path, only if entry_id is the name of a direct child of
    trash as listed on disk. Request input never becomes a path otherwise."""
    if not isinstance(entry_id, str) or not ENTRY_RE.match(entry_id) or entry_id not in os.listdir(trash):
        raise StoreError(404, "no such item in the trash")
    return os.path.join(trash, entry_id)


def _erase(trash, path):
    """Remove one entry from disk. path must be a direct child of trash."""
    if os.path.dirname(path) != trash or os.path.basename(path) in ("", ".", ".."):
        raise StoreError(500, "refusing to erase outside the trash")  # pragma: no cover - guarded by _find
    if os.path.islink(path) or not os.path.isdir(path):
        os.unlink(path)  # a file, or a link (never its target)
    else:
        shutil.rmtree(path)  # symlink-attack safe on Linux: links inside are removed, not followed


def purge(store, entry_id):
    """Erase one entry for good. Returns its description (as it was)."""
    with store.lock:
        trash = _trash_checked(store)
        if trash is None:
            raise StoreError(404, "no such item in the trash")
        path = _find(trash, entry_id)
        info = describe(trash, entry_id)
        _erase(trash, path)
        return info


def empty(store):
    """Erase every entry. Returns (count, bytes)."""
    count = size = 0
    for e in entries(store):
        try:
            info = purge(store, e["id"])
        except StoreError:
            continue  # vanished meanwhile
        count, size = count + 1, size + (info["size"] if info else 0)
    return count, size


def sweep(store, now=None, days=RETENTION_DAYS):
    """Erase entries deleted more than `days` ago. Returns the erased
    entries' descriptions. Only children of .trash are ever touched."""
    now = now or _dt.datetime.now(_dt.timezone.utc)
    limit = _dt.timedelta(days=days)
    removed = []
    for e in entries(store, now):
        deleted = parse_time(e["deleted_at"])
        if deleted is None or now - deleted <= limit:
            continue
        with store.lock:
            trash = _trash_checked(store)
            try:
                path = _find(trash, e["id"])
            except StoreError:
                continue
            _erase(trash, path)
        removed.append(e)
    return removed


def restore(store, entry_id):
    """Move a trashed trip back into trips/. Its old slug when free, else
    the first free <slug>-N. Returns the slug it now lives at."""
    with store.lock:
        trash = _trash_checked(store)
        if trash is None:
            raise StoreError(404, "no such item in the trash")
        path = _find(trash, entry_id)
        info = describe(trash, entry_id)
        if not info or not info["restorable"]:
            raise StoreError(409, "where this item came from is not known, so it cannot be restored")
        base = info["origin"]["slug"]
        slug, n = base, 2
        while os.path.exists(os.path.join(store.trips_dir, slug)):
            suffix = "-%d" % n
            slug, n = base[:80 - len(suffix)].rstrip("-") + suffix, n + 1
        target = os.path.join(store.trips_dir, slug)
        with store.trip_lock(slug):
            os.replace(path, target)
            try:
                os.unlink(os.path.join(target, RECORD))
            except FileNotFoundError:
                pass
            try:
                store.update_meta(slug, lambda meta: None)  # clears deleted_at / deleted_by
            except StoreError:
                pass  # an unreadable meta.json: the trip is live by where it is
        return slug
