"""ZIP export and import of trips, and the full data-directory backup.

Standard library only (zipfile). Archives are written to any object with a
write() method, so the server can stream them to the client as they are
made: nothing holds the whole archive in memory.

A trip export holds one folder, named after the trip's slug:

    <slug>/trip.json
    <slug>/images/<file>...
    <slug>/attachments/<file>...

A full backup holds one folder, wanderlost-backup-<stamp>/, mirroring
DATA_DIR: settings.json, fx-rates.json, users.json and trips/<slug>/...
(trip.json, meta.json, activity.jsonl, images/, attachments/). Deleted trips (.trash), .bak files and temporary
files are left out.

Importing is the security-sensitive half. import_trip() checks every entry
of the archive BEFORE anything is written (check_entries): absolute paths,
drive letters, backslashes, "." and ".." components, symlinks and other
special files, encrypted entries and duplicate names reject the whole
archive. Only `trip.json` and names matching the store's STORED_FILE_RE
(`images/<name>`, `attachments/<name>`, one level, safe characters) are
extracted; anything else is skipped and counted. Files are unpacked into a
hidden staging folder inside trips/ with O_EXCL | O_NOFOLLOW, each target is
re-checked to lie inside it, sizes are capped while copying, and the folder
is renamed into place only when everything has passed. Any failure removes
the staging folder, so a bad archive leaves no partial trip behind.
"""

import datetime as _dt
import json
import os
import re
import secrets
import shutil
import stat
import zipfile

from . import flights as _flights
from .store import FORMAT_NAME, FORMAT_VERSION, SLUG_RE, STORED_FILE_RE, StoreError, iter_objects, normalise, slugify

TRIP_FOLDERS = ("images", "attachments")
# users.json holds password hashes (scrypt) and setup-token digests, never
# a password; it is in the backup so a restore keeps the accounts. The backup
# route is for admins only.
ROOT_FILES = ("settings.json", "fx-rates.json", "users.json")
# Per-trip files a full backup keeps beside trip.json (a trip export and an
# import never carry them: an imported trip belongs to whoever imports it).
TRIP_META_FILES = ("meta.json", "activity.jsonl")
MAX_ENTRIES = 20000           # entries in one archive
MAX_TRIP_JSON = 32 << 20      # bytes of trip.json
COPY_CHUNK = 1 << 20
# Already-compressed files are stored as they are; deflating them costs CPU for nothing.
STORED_EXTS = (".jpg", ".jpeg", ".png", ".pdf", ".zip", ".gif", ".webp", ".heic")


class ArchiveError(StoreError):
    """A rejected archive (always a 4xx with a message for the user)."""


def _fail(message, status=400):
    raise ArchiveError(status, message)


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------

def _compression(name):
    return zipfile.ZIP_STORED if name.lower().endswith(STORED_EXTS) else zipfile.ZIP_DEFLATED


def trip_files(trip_dir):
    """Stored files of a trip folder as (rel, abs path), sorted: the regular
    files in images/ and attachments/ whose names the app would honour.
    Symlinks and anything else are never followed or included."""
    out = []
    for folder in TRIP_FOLDERS:
        d = os.path.join(trip_dir, folder)
        try:
            items = sorted(os.scandir(d), key=lambda e: e.name)
        except (FileNotFoundError, NotADirectoryError):
            continue
        for item in items:
            rel = folder + "/" + item.name
            if STORED_FILE_RE.match(rel) and item.is_file(follow_symlinks=False):
                out.append((rel, item.path))
    return out


def _add_file(zf, path, arcname):
    """Add one file from disk, streamed. False if it vanished meanwhile
    (deleted by a concurrent edit), so the export carries on without it."""
    try:
        zf.write(path, arcname, compress_type=_compression(arcname))
        return True
    except FileNotFoundError:
        return False


def _add_bytes(zf, arcname, data):
    info = zipfile.ZipInfo(arcname, date_time=_dt.datetime.now().timetuple()[:6])
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o644 << 16
    zf.writestr(info, data)


def trip_json_bytes(trip):
    data = {k: v for k, v in trip.items() if k != "slug"}
    return (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def write_trip_zip(store, slug, out):
    """Write the trip's ZIP to `out`. trip.json is read from disk now (as for
    every request) and normalised; files are streamed one at a time."""
    trip = store.load(slug)  # 404 / 422 before anything is written
    d = store.trip_dir(slug)
    with zipfile.ZipFile(out, "w", allowZip64=True, strict_timestamps=False) as zf:
        _add_bytes(zf, slug + "/trip.json", trip_json_bytes(trip))
        for rel, path in trip_files(d):
            _add_file(zf, path, slug + "/" + rel)


def backup_name(now=None):
    now = now or _dt.datetime.now()
    return "wanderlost-backup-" + now.strftime("%Y-%m-%d-%H%M%S")


def write_backup_zip(store, out, folder):
    """Write a ZIP of the whole data directory to `out`, under `folder`/.
    Files are copied as they are on disk (a trip.json that does not parse
    is kept too: a backup must not drop anything it can still read)."""
    with zipfile.ZipFile(out, "w", allowZip64=True, strict_timestamps=False) as zf:
        for name in ROOT_FILES:
            p = os.path.join(store.root, name)
            if os.path.isfile(p) and not os.path.islink(p):
                _add_file(zf, p, folder + "/" + name)
        for slug in sorted(os.listdir(store.trips_dir)):
            d = os.path.join(store.trips_dir, slug)
            tj = os.path.join(d, "trip.json")
            if not SLUG_RE.match(slug) or os.path.islink(d) or not os.path.isfile(tj) or os.path.islink(tj):
                continue
            base = "%s/trips/%s/" % (folder, slug)
            if not _add_file(zf, tj, base + "trip.json"):
                continue  # the trip was deleted while the backup ran
            for name in TRIP_META_FILES:
                p = os.path.join(d, name)
                if os.path.isfile(p) and not os.path.islink(p):
                    _add_file(zf, p, base + name)
            for rel, path in trip_files(d):
                _add_file(zf, path, base + rel)


# ---------------------------------------------------------------------------
# Import: entry checks
# ---------------------------------------------------------------------------

def _entry_type(info):
    """'dir', 'file', or the reason a ZIP entry is refused (special files)."""
    mode = info.external_attr >> 16
    kind = stat.S_IFMT(mode)
    if kind == stat.S_IFLNK:
        return "a symbolic link"
    if kind and kind not in (stat.S_IFREG, stat.S_IFDIR):
        return "a special file"
    if info.is_dir() or kind == stat.S_IFDIR:
        return "dir"
    return "file"


def check_name(name):
    """The path components of a ZIP entry name, or raise for any name that
    could point outside the folder it is unpacked into."""
    shown = name[:120]
    if not name or "\x00" in name or any(ord(c) < 32 for c in name):
        _fail("the archive holds an entry with an invalid name")
    if "\\" in name:
        _fail("the archive entry %r uses a backslash in its path; refused" % shown)
    if name.startswith("/") or (len(name) > 1 and name[1] == ":"):
        _fail("the archive entry %r has an absolute path; refused" % shown)
    parts = name.rstrip("/").split("/")
    for p in parts:
        if p in ("", ".", ".."):
            _fail("the archive entry %r has a '%s' path component; refused" % (shown, p or "//"))
    return parts


def check_entries(infos):
    """Vet every entry of an archive before anything is unpacked.
    Returns [(info, parts)] for the regular files. Raises on anything hostile."""
    if len(infos) > MAX_ENTRIES:
        _fail("the archive holds more than %d entries" % MAX_ENTRIES)
    files, seen = [], set()
    for info in infos:
        parts = check_name(info.filename)
        kind = _entry_type(info)
        if kind not in ("dir", "file"):
            _fail("the archive entry %r is %s; refused" % (info.filename[:120], kind))
        if info.flag_bits & 0x1:
            _fail("the archive is encrypted; export it again without a password")
        key = "/".join(parts)
        if key in seen:
            _fail("the archive holds %r twice; refused" % key[:120])
        seen.add(key)
        if kind == "file":
            files.append((info, parts))
    return files


def find_root(files):
    """The folder prefix holding trip.json: () for an archive with trip.json
    at the top, (name,) for one top-level folder (as exports are made)."""
    roots = [tuple(parts[:-1]) for _, parts in files if parts[-1] == "trip.json" and len(parts) <= 2]
    if len(roots) == 1:
        return roots[0]
    if not roots:
        if any(parts[-1] == "trip.json" and len(parts) >= 3 and parts[-3] == "trips" for _, parts in files):
            _fail("this looks like a full backup, not a trip export: restore it by unpacking it as the "
                  "data directory (see README), or export single trips to import them")
        _fail("no trip.json at the top of the archive (or in its single top folder): "
              "this is not a WanderLost trip export")
    _fail("the archive holds more than one trip.json; import one trip at a time")


# ---------------------------------------------------------------------------
# Import: unpack
# ---------------------------------------------------------------------------

def _inside(base, rel):
    """Absolute target for rel, proven to stay inside base."""
    target = os.path.realpath(os.path.join(base, *rel.split("/")))
    if os.path.commonpath([base, target]) != base or target == base:
        _fail("the archive entry %r would leave the trip folder; refused" % rel[:120])
    return target


def _extract(zf, info, target, limit, budget):
    """Copy one entry to a new file (never an existing one, never through a
    symlink), counting real bytes against the per-file and total limits."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(target, flags, 0o600)  # as the store's own saves
    written = 0
    with os.fdopen(fd, "wb") as dst, zf.open(info) as src:
        while True:
            chunk = src.read(COPY_CHUNK)
            if not chunk:
                break
            written += len(chunk)
            if written > limit:
                _fail("%r is larger than the import limit" % info.filename[:120], 413)
            budget[0] -= len(chunk)
            if budget[0] < 0:
                _fail("the archive unpacks to more than the import limit", 413)
            dst.write(chunk)
    return written


def check_trip_json(raw):
    """Parse and check an imported trip.json; returns the normalised trip."""
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (ValueError, UnicodeDecodeError) as e:
        _fail("trip.json in the archive is not valid JSON: %s" % e)
    if not isinstance(data, dict):
        _fail("trip.json in the archive must hold a JSON object")
    if data.get("format") != FORMAT_NAME:
        _fail("trip.json in the archive is not a WanderLost trip (format %r, expected %r)"
              % (str(data.get("format"))[:40], FORMAT_NAME))
    version = data.get("version", FORMAT_VERSION)
    if not isinstance(version, int) or isinstance(version, bool) or version > FORMAT_VERSION:
        _fail("trip.json in the archive is format version %r; this WanderLost reads version %d or older"
              % (version, FORMAT_VERSION))
    try:
        trip, _ = normalise(data)  # the store's own checks and coercions
    except StoreError as e:
        _fail("trip.json in the archive: %s" % e.message)
    return trip


def _free_slug(trips_dir, base):
    slug, n = base, 2
    while os.path.lexists(os.path.join(trips_dir, slug)):
        suffix = "-%d" % n
        slug, n = base[:80 - len(suffix)].rstrip("-") + suffix, n + 1
    return slug


def import_trip(store, zip_path, max_file, max_total):
    """Unpack the trip export at zip_path into a new trip folder. Never
    overwrites: a slug in use gets -2, -3, ... (as for a new trip).
    Returns {"slug", "name", "requested_slug", "renamed", "files",
    "skipped", "missing"}. Raises StoreError (4xx) for a bad archive and
    leaves nothing behind."""
    try:
        zf = zipfile.ZipFile(zip_path)
    except (zipfile.BadZipFile, OSError):
        _fail("the upload is not a ZIP archive")
    staging = None
    try:
        with zf:
            files = check_entries(zf.infolist())
            root = find_root(files)
            n = len(root)
            wanted, skipped = [], 0
            for info, parts in files:
                if tuple(parts[:n]) != root:
                    skipped += 1  # e.g. __MACOSX/ beside the trip folder
                    continue
                rel = "/".join(parts[n:])
                if rel == "trip.json" or STORED_FILE_RE.match(rel):
                    wanted.append((info, rel))
                else:
                    skipped += 1  # trip.json.bak, stray notes: harmless, not part of a trip
            declared = sum(i.file_size for i, _ in wanted)
            for info, _rel in wanted:
                # Security sweep F3 (Dec 4): refuse absurd compression;
                # a small archive must not unpack to a disk-filling tree.
                if info.compress_size and info.file_size > 100 * info.compress_size:
                    _fail("a file in the archive is compressed more than 100 to 1, "
                          "which no real trip export does", 413)
            if declared > max_total:
                _fail("the archive unpacks to %.0f MB, more than the import limit of %.0f MB"
                      % (declared / 1048576, max_total / 1048576), 413)
            if shutil.disk_usage(store.trips_dir).free - declared < 512 * 1048576:
                _fail("not enough free disk space to import this archive safely", 507)
            tj = next(i for i, rel in wanted if rel == "trip.json")
            if tj.file_size > MAX_TRIP_JSON:
                _fail("trip.json in the archive is too large", 413)
            with zf.open(tj) as f:
                trip = check_trip_json(f.read(MAX_TRIP_JSON + 1))

            # Hidden (not a slug), so the trips list never shows it half-made.
            staging = os.path.join(store.trips_dir, ".import-" + secrets.token_hex(8))
            os.mkdir(staging)
            base = os.path.realpath(staging)
            for folder in TRIP_FOLDERS:
                os.mkdir(os.path.join(base, folder))
            budget = [max_total]
            names = set()
            for info, rel in wanted:
                if rel == "trip.json":
                    continue
                _extract(zf, info, _inside(base, rel), max_file, budget)
                names.add(rel)
            fd = os.open(_inside(base, "trip.json"), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(trip_json_bytes(trip))
            # Security sweep F3 (Dec 4): a file the trip never references
            # is not part of the trip; do not keep it.
            for rel in sorted(names - set(_referenced(trip))):
                os.remove(_inside(base, rel))
                names.discard(rel)
                skipped += 1

        missing = sorted(set(_referenced(trip)) - names)
        requested = root[0] if root and SLUG_RE.match(root[0]) else slugify(trip.get("name") or "")
        with store.lock:
            slug = _free_slug(store.trips_dir, requested)
            os.rename(staging, os.path.join(store.trips_dir, slug))
            staging = None
        return {"slug": slug, "name": trip.get("name", ""), "requested_slug": requested,
                "renamed": slug != requested, "files": len(names), "skipped": skipped, "missing": missing}
    except (zipfile.BadZipFile, zipfile.LargeZipFile, EOFError, NotImplementedError) as e:
        _fail("the archive is damaged or uses an unsupported feature: %s" % e)
    except RuntimeError as e:  # zipfile: encrypted member, etc.
        _fail("the archive could not be read: %s" % e)
    finally:
        if staging:
            shutil.rmtree(staging, ignore_errors=True)


def _referenced(trip):
    for kind, obj, _, _ in iter_objects(trip):
        if kind in ("photo", "attachment") and obj.get("file"):
            yield obj["file"]


# ---------------------------------------------------------------------------
# Flights: the flight history's own export and import (owner, 2026-12-04)
# ---------------------------------------------------------------------------
#
# A flights export holds, at the top of the archive:
#
#     manifest.json            {"app", "format", "version", "exported_at", "count"}
#     flights/<id>.json        one tracked-flight record, in the store's format
#
# Only records ride along: no trips, no users, no flights/_usage.json. The
# record's "owner" is left out (an account id of the exporting instance);
# the import makes the importing account the owner of every record it adds.
# Import vets the whole archive (check_entries, the same as trip import),
# then reads and validates every record into memory under per-record and
# total caps, and only then writes. A record whose id is already in the
# store is skipped, never overwritten.

FLIGHTS_FORMAT = "wanderlost-flights"
FLIGHTS_VERSION = 1
MAX_FLIGHT_JSON = 16 << 20    # bytes of one record file
MAX_RATIO = 100               # the trip import's compression cap (security sweep F3)
FLIGHT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")   # FlightStore._path's rule
FLIGHT_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def flights_name(now=None):
    return "wanderlost-flights-" + (now or _dt.datetime.now()).strftime("%Y-%m-%d") + ".zip"


def flight_json_bytes(rec):
    """A record as the store writes it (FlightStore.put), less its owner."""
    data = {k: v for k, v in rec.items() if k != "owner"}
    return (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def write_flights_zip(records, out, now=None):
    """Write the flights export of `records` (already filtered to what the
    caller may see) to `out`."""
    now = now or _dt.datetime.now().astimezone()
    manifest = {"app": "Wanderlost", "format": FLIGHTS_FORMAT, "version": FLIGHTS_VERSION,
                "exported_at": now.replace(microsecond=0).isoformat(), "count": len(records)}
    with zipfile.ZipFile(out, "w", allowZip64=True, strict_timestamps=False) as zf:
        _add_bytes(zf, "manifest.json", (json.dumps(manifest, indent=2) + "\n").encode("utf-8"))
        for rec in sorted(records, key=lambda r: r["id"]):
            _add_bytes(zf, "flights/%s.json" % rec["id"], flight_json_bytes(rec))


def _flights_root(files):
    """The folder prefix holding manifest.json: () as exports are made, or
    one top folder (an export unzipped and zipped again)."""
    roots = [tuple(parts[:-1]) for _, parts in files if parts[-1] == "manifest.json" and len(parts) <= 2]
    if len(roots) == 1:
        return roots[0]
    if roots:
        _fail("the archive holds more than one manifest.json; import one flights export at a time")
    if any(parts[-1] == "trip.json" for _, parts in files):
        _fail("this is a trip export or a full backup, not a flights export: "
              "import trips from the trips list")
    _fail("no manifest.json in the archive: this is not a WanderLost flights export")


def _read_capped(zf, info, cap, budget):
    """An entry's bytes, counting real bytes (not the declared size)."""
    with zf.open(info) as f:
        raw = f.read(cap + 1)
    if len(raw) > cap:
        _fail("%r in the archive is too large" % info.filename[:120], 413)
    budget[0] -= len(raw)
    if budget[0] < 0:
        _fail("the archive unpacks to more than the import limit", 413)
    return raw


def check_flight_record(raw, stem):
    """A parsed record, or None when it is not one the store could hold."""
    try:
        rec = json.loads(raw.decode("utf-8-sig"))
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(rec, dict):
        return None
    fid, ident, date = rec.get("id"), rec.get("ident"), rec.get("date")
    if not all(isinstance(v, str) and v for v in (fid, ident, date)):
        return None
    # The store finds a record by its file name and reads it back only when
    # the id inside matches (FlightStore.get).
    if fid != stem or not FLIGHT_ID_RE.match(fid) or not FLIGHT_DATE_RE.match(date):
        return None
    for k in ("history", "events", "travelers"):
        if rec.get(k) is not None and not isinstance(rec[k], list):
            return None
    for k in ("snapshot", "trip"):
        if rec.get(k) is not None and not isinstance(rec[k], dict):
            return None
    if rec.get("confirmation") is not None and not isinstance(rec["confirmation"], str):
        return None
    return rec


def import_flights(fstore, zip_path, owner, max_total, is_known=None):
    """Add the records of the flights export at zip_path to fstore as
    `owner`'s own records (audit M1, 2026-12-07). Each lands at its
    per-owner id (flights.owned_id), never at a flight's shared id, with
    its trip link and any AeroAPI marker dropped, `owner` set and
    `source: "import"`: its snapshot shows only to the importer and can
    never stand in for anyone's trip flight.

    A record is a duplicate, and is not written, when the importer already
    has that flight: a per-owner record of theirs, or a flight
    is_known(IDENT-DATE) reports (one they can already see). A flight that
    only another account tracks is NOT reported as a duplicate (that would
    tell one account about another's travel, audit L2): it is imported.

    Returns {"added", "skipped", "rejected", "ignored", "records",
    "added_ids"}: skipped counts the duplicates (never replaced; the
    existing record is left byte for byte), records lists
    {"id", "ident", "date", "outcome": "imported" | "duplicate"} per valid
    record, rejected are record files that are not valid records, ignored
    are entries that are not record files at all. Raises StoreError (4xx)
    for a bad archive, before anything is written."""
    try:
        zf = zipfile.ZipFile(zip_path)
    except (zipfile.BadZipFile, OSError):
        _fail("the upload is not a ZIP archive")
    try:
        with zf:
            files = check_entries(zf.infolist())
            root = _flights_root(files)
            n = len(root)
            records, ignored, manifest_info = [], 0, None
            for info, parts in files:
                rel = parts[n:] if tuple(parts[:n]) == root else None
                if rel == ["manifest.json"]:
                    manifest_info = info
                elif rel and len(rel) == 2 and rel[0] == "flights" and rel[1].endswith(".json") \
                        and not rel[1].startswith("_"):
                    records.append((info, rel[1][:-5]))
                else:
                    ignored += 1   # __MACOSX/, _usage.json, stray notes: not records
            declared = sum(i.file_size for i, _ in records) + manifest_info.file_size
            for info in [manifest_info] + [i for i, _ in records]:
                if info.compress_size and info.file_size > MAX_RATIO * info.compress_size:
                    _fail("a file in the archive is compressed more than %d to 1, "
                          "which no real flights export does" % MAX_RATIO, 413)
                if info.file_size > MAX_FLIGHT_JSON:
                    _fail("%r in the archive is too large" % info.filename[:120], 413)
            if declared > max_total:
                _fail("the archive unpacks to %.0f MB, more than the import limit of %.0f MB"
                      % (declared / 1048576, max_total / 1048576), 413)
            budget = [max_total]
            try:
                manifest = json.loads(_read_capped(zf, manifest_info, 1 << 20, budget).decode("utf-8-sig"))
            except (ValueError, UnicodeDecodeError):
                manifest = None
            if not isinstance(manifest, dict) or manifest.get("format") != FLIGHTS_FORMAT:
                _fail("manifest.json does not describe a WanderLost flights export")
            version = manifest.get("version")
            if not isinstance(version, int) or isinstance(version, bool) or version > FLIGHTS_VERSION:
                _fail("this flights export is format version %r; this WanderLost reads version %d or older"
                      % (version, FLIGHTS_VERSION))
            valid, rejected = [], 0
            for info, stem in records:
                rec = check_flight_record(_read_capped(zf, info, MAX_FLIGHT_JSON, budget), stem)
                if rec is None:
                    rejected += 1
                else:
                    valid.append(rec)
    except (zipfile.BadZipFile, zipfile.LargeZipFile, EOFError, NotImplementedError) as e:
        _fail("the archive is damaged or uses an unsupported feature: %s" % e)
    except RuntimeError as e:  # zipfile: encrypted member, etc.
        _fail("the archive could not be read: %s" % e)

    if valid and shutil.disk_usage(fstore.dir).free - declared < 512 * 1048576:
        _fail("not enough free disk space to import this archive safely", 507)
    added_ids, skipped, outcomes = [], 0, []
    try:
        for rec in valid:
            base = _flights.base_id(rec["id"])
            rec["id"] = _flights.owned_id(base, owner)
            rec["owner"] = owner
            rec["source"] = "import"
            rec["trip"] = None            # only a trip sync links a record to a trip
            rec.pop("aeroapi_at", None)   # only a real lookup marks AeroAPI data
            rec.pop("superseded_by", None)
            known = is_known is not None and is_known(base)
            # create(): under the store's lock, never replaces any file.
            if not known and fstore.create(rec):
                added_ids.append(rec["id"])
                outcome = "imported"
            else:
                skipped += 1
                outcome = "duplicate"
            outcomes.append({"id": base, "ident": rec.get("ident"), "date": rec.get("date"),
                             "outcome": outcome})
    except BaseException:
        for fid in added_ids:   # a disk error part way: take back what this import wrote
            fstore.delete(fid)
        raise
    return {"added": len(added_ids), "skipped": skipped, "rejected": rejected,
            "ignored": ignored, "records": outcomes, "added_ids": added_ids}
