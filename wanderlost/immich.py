"""Immich integration: browse the owner's own photo library and copy photos into a trip.

Optional and off unless both environment variables are set:

    WANDERLOST_IMMICH_URL      the Immich API base, e.g. http://immich.example.local:2283/api
                               (a bare origin gets "/api" appended)
    WANDERLOST_IMMICH_API_KEY  an Immich API key (Account Settings -> API Keys) with
                               asset.read, asset.view, album.read, library.read, user.read

The key is sent only to that URL, as the "x-api-key" header, and never
appears in an answer, a log line or an error message.

Network discipline. Every other outgoing fetch in WanderLost is HTTPS to a
fixed list of public hosts (photos.py, places.py, fx.py). This module is the
one exception, and only for the admin-configured URL: it may be plain HTTP
and a private (LAN) address, because a self-hosted Immich usually is. The
exception is narrow: request() refuses any URL outside the configured base
(same scheme, host and port, under its path), redirects are never followed
(so a reply cannot bounce the server somewhere else), and proxies from the
environment are bypassed (a LAN address is reached directly). Asset and album
ids must be UUIDs before they are put in a path.

Pacing and backoff follow photos.py: HTTP 429 / 503 are retried up to
photos.RETRIES times after Retry-After or an exponential wait, and copies of
several assets are spaced by PAUSE seconds. _sleep is the test seam, and
http_get() is the one network boundary tests replace.

Immich endpoints used (all under the base URL):
    GET  /users/me                   reachability + key check (user.read)
    POST /search/metadata            by date (takenAfter/takenBefore), by album (albumIds)
    POST /search/smart               text ("smart") search
    GET  /albums, GET /albums/{id}   album list; album assets on older servers
    GET  /assets/{id}                one asset's metadata (EXIF GPS)
    GET  /assets/{id}/original       the original file
    GET  /assets/{id}/thumbnail      ?size=thumbnail for the picker, ?size=preview as a JPEG fallback
"""

import datetime as _dt
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from . import adminlog, photos

TIMEOUT = 15                # seconds per request
MAX_JSON = 8 << 20          # per JSON answer (album listings can be large)
MAX_THUMB = 2 << 20         # per picker thumbnail
MAX_RESULTS = 250           # assets returned per picker query
PAGE_SIZE = 250
PAUSE = 0.2                 # seconds between asset copies
_sleep = time.sleep         # seam: tests replace it so nothing really waits

UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
THUMB_TYPES = ("image/jpeg", "image/webp", "image/png")


class ImmichError(Exception):
    """A failure talking to Immich. The message is safe to show the user
    (it never holds the key). status is the HTTP status to answer with."""

    def __init__(self, message, status=502):
        super().__init__(message)
        self.status = status


class RateLimited(ImmichError):
    def __init__(self, code, retry_after=None):
        super().__init__("Immich answered HTTP %d (busy; tried %d times)" % (code, photos.RETRIES + 1))
        self.code = code
        self.http_status = code
        self.retry_after = retry_after


def normalise_base(url):
    """'http://h:2283/api/' -> 'http://h:2283/api'; a bare origin gets /api.
    '' when the value is not a usable http(s) URL."""
    url = (url or "").strip()
    try:
        p = urllib.parse.urlsplit(url)
    except ValueError:
        return ""
    if p.scheme not in ("http", "https") or not p.hostname or p.query or p.fragment or p.username or p.password:
        return ""
    path = p.path.rstrip("/") or "/api"
    return urllib.parse.urlunsplit((p.scheme, p.netloc, path, "", ""))


class Client:
    """Immich access for one configured base URL and key."""

    def __init__(self, url, key):
        self.base = normalise_base(url)
        self.key = (key or "").strip()

    @property
    def configured(self):
        return bool(self.base and self.key)

    # -- transport ----------------------------------------------------------

    def url(self, path, query=None):
        u = self.base + path
        if query:
            u += "?" + urllib.parse.urlencode(query)
        return u

    def inside(self, url):
        """Is url under the configured base (scheme, host, port and path)?"""
        a, b = urllib.parse.urlsplit(self.base), urllib.parse.urlsplit(url)
        return (a.scheme, a.hostname, a.port) == (b.scheme, b.hostname, b.port) and \
            (b.path == a.path or b.path.startswith(a.path + "/"))

    def request(self, path, limit, query=None, body=None, accept="application/json"):
        """(bytes, content type) from Immich, retrying 429/503 with backoff."""
        if not self.configured:
            raise ImmichError("Immich is not configured", 404)
        url = self.url(path, query)
        if not self.inside(url):  # defence in depth: ids are validated before they get here
            raise ImmichError("refused a URL outside the configured Immich address")
        headers = {"x-api-key": self.key, "Accept": accept, "User-Agent": photos.USER_AGENT}
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        # The operation names the endpoint, not the ids in it.
        operation = " ".join(p for p in path.strip("/").split("/") if not re.search(r"\d", p))[:40] or "request"
        for attempt in range(photos.RETRIES + 1):
            try:
                with adminlog.services.call("immich", operation):
                    return http_get(url, limit, headers, data)
            except RateLimited as e:
                if attempt >= photos.RETRIES:
                    raise
                _sleep(photos.retry_delay(attempt, e.retry_after))

    def get_json(self, path, query=None, body=None):
        raw, _ = self.request(path, MAX_JSON, query, body)
        try:
            return json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise ImmichError("Immich sent an unreadable answer")

    # -- the functions the server uses --------------------------------------

    def status(self):
        """{"configured", "reachable", "authorized"}: booleans only."""
        out = {"configured": self.configured, "reachable": False, "authorized": False}
        if not self.configured:
            return out
        try:
            me = self.get_json("/users/me")
            out["reachable"] = True
            out["authorized"] = isinstance(me, dict) and bool(me.get("id"))
        except ImmichError as e:
            # An HTTP answer (401/403) means the server is there and the key is not accepted.
            out["reachable"] = getattr(e, "http_status", None) is not None
        return out

    def _search(self, path, body, limit=MAX_RESULTS):
        items, page = [], 1
        while len(items) < limit:
            res = self.get_json(path, body=dict(body, page=page, size=min(PAGE_SIZE, limit)))
            block = (res.get("assets") or {}) if isinstance(res, dict) else {}
            got = block.get("items") or []
            items.extend(a for a in got if isinstance(a, dict))
            nxt = block.get("nextPage")
            if not got or not nxt:
                break
            try:
                page = int(nxt)
            except (TypeError, ValueError):
                break
        return items

    def search_by_date(self, date, limit=MAX_RESULTS):
        """Photos taken on a calendar date, by the clock where they were
        taken: Immich filters on UTC, so the query spans the day +-14 h and
        the answer keeps assets whose local date (localDateTime) matches."""
        if not isinstance(date, str) or not DATE_RE.match(date):
            raise ImmichError("date must be YYYY-MM-DD", 400)
        try:
            day = _dt.date.fromisoformat(date)
        except ValueError:
            raise ImmichError("date must be a real date (YYYY-MM-DD)", 400)
        start = _dt.datetime.combine(day, _dt.time(0, 0)) - _dt.timedelta(hours=14)
        end = _dt.datetime.combine(day, _dt.time(0, 0)) + _dt.timedelta(hours=38)
        fmt = "%Y-%m-%dT%H:%M:%S.000Z"
        found = self._search("/search/metadata", {
            "takenAfter": start.strftime(fmt), "takenBefore": end.strftime(fmt),
            "type": "IMAGE", "order": "asc", "withExif": True}, limit=limit * 2)
        same_day = [a for a in found if local_date(a) == date]
        return [summarise(a) for a in same_day if is_image(a)][:limit]

    def list_albums(self):
        res = self.get_json("/albums")
        out = []
        for a in res if isinstance(res, list) else []:
            if isinstance(a, dict) and isinstance(a.get("id"), str) and UUID_RE.match(a["id"]):
                out.append({"id": a["id"], "name": str(a.get("albumName") or "Untitled album")[:200],
                            "count": a.get("assetCount") if isinstance(a.get("assetCount"), int) else None,
                            "start": a.get("startDate") if isinstance(a.get("startDate"), str) else None,
                            "end": a.get("endDate") if isinstance(a.get("endDate"), str) else None})
        out.sort(key=lambda a: (a["start"] or "", a["name"].lower()), reverse=True)
        return out

    def album_assets(self, album_id, limit=MAX_RESULTS):
        need_uuid(album_id, "album")
        try:
            found = self._search("/search/metadata", {"albumIds": [album_id], "type": "IMAGE",
                                                      "order": "asc", "withExif": True}, limit=limit)
        except ImmichError as e:
            if getattr(e, "http_status", None) != 400:
                raise
            found = None  # an older server without albumIds: read the album itself
        if found is None:
            res = self.get_json("/albums/" + album_id)
            found = (res.get("assets") if isinstance(res, dict) else None) or []
        return [summarise(a) for a in found if isinstance(a, dict) and is_image(a)][:limit]

    def smart_search(self, query, limit=100):
        q = (query or "").strip() if isinstance(query, str) else ""
        if not q or len(q) > 300:
            raise ImmichError("give a search text of 1 to 300 characters", 400)
        found = self._search("/search/smart", {"query": q, "type": "IMAGE", "withExif": True}, limit=limit)
        return [summarise(a) for a in found if is_image(a)][:limit]

    def asset_info(self, asset_id):
        need_uuid(asset_id, "asset")
        res = self.get_json("/assets/" + asset_id)
        if not isinstance(res, dict) or res.get("id") != asset_id:
            raise ImmichError("Immich sent an unexpected answer for an asset")
        return res

    def fetch_thumbnail(self, asset_id):
        """(bytes, content type) of the small thumbnail, for the picker."""
        need_uuid(asset_id, "asset")
        data, ctype = self.request("/assets/%s/thumbnail" % asset_id, MAX_THUMB, {"size": "thumbnail"}, accept="image/*")
        if ctype not in THUMB_TYPES:
            raise ImmichError("Immich sent a thumbnail that is not an image")
        return data, ctype

    def fetch_asset_bytes(self, asset_id, limit, mime=None):
        """(bytes, ext, variant) of a photo WanderLost can store: the
        original when it is a JPG or PNG within `limit` bytes, else Immich's
        JPEG preview (HEIC, RAW and oversized originals). `mime` is the
        asset's originalMimeType when known: another type skips the original
        download. Raises ImmichError when neither is a JPG/PNG."""
        need_uuid(asset_id, "asset")
        try:
            if mime and mime not in ("image/jpeg", "image/png"):
                raise _Skip()
            data, _ = self.request("/assets/%s/original" % asset_id, limit, accept="*/*")
            ext = photos.image_ext(data)
            if ext:
                return data, ext, "original"
        except _Skip:
            pass
        except RateLimited:
            raise
        except ImmichError as e:
            if not getattr(e, "too_large", False):
                raise
        data, _ = self.request("/assets/%s/thumbnail" % asset_id, photos.MAX_IMAGE_BYTES * 2,
                               {"size": "preview"}, accept="image/jpeg")
        ext = photos.image_ext(data)
        if not ext:
            raise ImmichError("this photo is not a JPG or PNG, and Immich's preview is not either")
        return data, ext, "preview"


# ---------------------------------------------------------------------------
# Asset helpers
# ---------------------------------------------------------------------------

class _Skip(Exception):
    pass


def need_uuid(value, what):
    if not isinstance(value, str) or not UUID_RE.match(value):
        raise ImmichError("%s id must be an Immich id (a UUID)" % what, 400)


def is_image(a):
    return a.get("type", "IMAGE") == "IMAGE" and isinstance(a.get("id"), str) and bool(UUID_RE.match(a["id"]))


def local_date(a):
    s = a.get("localDateTime") or a.get("fileCreatedAt") or ""
    return s[:10] if isinstance(s, str) else ""


def gps(a):
    """(lat, lng) from an asset's EXIF, or None."""
    ex = a.get("exifInfo") if isinstance(a.get("exifInfo"), dict) else {}
    lat, lng = ex.get("latitude"), ex.get("longitude")
    ok = all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (lat, lng))
    if not ok or not (-90 <= lat <= 90 and -180 <= lng <= 180) or (lat == 0 and lng == 0):
        return None
    return float(lat), float(lng)


def summarise(a):
    """What the picker needs about one asset (never a URL with the key)."""
    out = {"id": a["id"], "taken": a.get("localDateTime") if isinstance(a.get("localDateTime"), str) else None,
           "name": str(a.get("originalFileName") or "")[:200]}
    point = gps(a)
    if point:
        out["lat"], out["lng"] = point
    return out


def caption(a):
    ex = a.get("exifInfo") if isinstance(a.get("exifInfo"), dict) else {}
    d = ex.get("description")
    return d.strip()[:300] if isinstance(d, str) else ""


# ---------------------------------------------------------------------------
# The network boundary
# ---------------------------------------------------------------------------

class _NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "redirects are not followed", headers, fp)


_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirects)


def _http_error(code):
    e = ImmichError({401: "Immich refused the API key (HTTP 401): check WANDERLOST_IMMICH_API_KEY",
                     403: "the Immich API key lacks a permission (HTTP 403): see the README for the list",
                     404: "Immich has no such item (HTTP 404)"}.get(code, "Immich answered HTTP %d" % code),
                    404 if code == 404 else 502)
    e.http_status = code
    return e


def http_get(url, limit, headers=None, data=None):
    """Fetch url from Immich (POST when data is given) and return (body,
    content type). Raises ImmichError (RateLimited for 429/503). Tests
    replace this function."""
    req = urllib.request.Request(url, data=data, headers=dict(headers or {}),
                                 method="POST" if data is not None else "GET")
    try:
        with _opener.open(req, timeout=TIMEOUT) as r:
            length = r.headers.get("Content-Length")
            too_big = ImmichError("the file from Immich is larger than allowed")
            too_big.too_large = True
            if length and length.isdigit() and int(length) > limit:
                raise too_big
            body = r.read(limit + 1)
            if len(body) > limit:
                raise too_big
            return body, (r.headers.get("Content-Type") or "").split(";")[0].strip().lower()
    except ImmichError:
        raise
    except urllib.error.HTTPError as e:
        if e.code in photos.RETRY_STATUSES:
            raise RateLimited(e.code, photos.parse_retry_after(e.headers.get("Retry-After") if e.headers else None))
        raise _http_error(e.code)
    except (urllib.error.URLError, OSError, ValueError) as e:
        reason = getattr(e, "reason", e)
        raise ImmichError("could not reach Immich (%s)" % (reason,))
