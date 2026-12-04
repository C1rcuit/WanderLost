"""Place search for the entry editor: find a place by name, look up an
address for a map point, and flag likely duplicate pins.

Like photo fetching, this runs only when the user asks (the editor's Search
and Look-up buttons), always on the server, and goes through the same network
boundary: photos.request() -> photos.http_get(), the one function tests
replace with fixtures. That gives place search the photo fetcher's
discipline for free: HTTPS only, a descriptive User-Agent, a timeout, a size
cap, and retries with backoff on HTTP 429 / 503.

Providers, behind one interface (search_places, place_details,
reverse_geocode):

    osm     (default, no key)  OpenStreetMap Nominatim. Its usage policy is
            followed: at most one request per second from this server
            (NOMINATIM_INTERVAL, enforced across threads), interactive use
            only (the UI searches on Enter or a button, never per keystroke),
            the app's User-Agent, and answers cached for a few minutes so a
            repeated query is not sent again.
    google  (when WANDERLOST_GOOGLE_MAPS_KEY is set)  Places API (New) Text
            Search to search, Place Details for the result the user picks,
            Geocoding API for reverse lookups. The key is sent to Google only
            and never leaves the server otherwise. Google answers are never
            cached: only what the user saves on an entry is kept.

Every function returns plain dicts ("places") with these keys:

    id            "osm:N123" / "google:<place id>": pass to place_details()
    name, address, locality, country_code ("PT"), lat, lng
    wikipedia     "en:Article title" when the source links one, else ""
    complete      False when place_details() should be called for locality
                  and country_code (Google search results)
    distance_m    metres from `near`, when a near point was given
"""

import json
import math
import re
import threading
import time
import unicodedata
import urllib.parse

from . import photos

NOMINATIM = "https://nominatim.openstreetmap.org"
GOOGLE_TEXT_SEARCH = "https://places.googleapis.com/v1/places:searchText"
GOOGLE_DETAILS = "https://places.googleapis.com/v1/places/%s"
GOOGLE_GEOCODE = "https://maps.googleapis.com/maps/api/geocode/json"

MAX_RESULTS = 8
MAX_QUERY = 200
NEAR_BIAS_M = 50000.0     # Google locationBias radius (its maximum)
NEARBY_KM = 15.0          # "nearby" mode: results restricted to a box this far around the point
NOMINATIM_INTERVAL = 1.0  # seconds between Nominatim requests (its policy: at most 1 per second)
CACHE_TTL = 600.0         # seconds a Nominatim answer is reused
CACHE_MAX = 256

# Duplicate check (mirrored in static/js/places.js; keep the two in step).
DUPLICATE_RADIUS_M = 100.0
NAME_EDIT_SLACK = 2       # edits allowed between two names of 8+ characters

_sleep = time.sleep       # seams: tests replace these so nothing really waits
_clock = time.monotonic
_pace_lock = threading.Lock()
_last_request = [float("-inf")]
_cache = {}
_cache_lock = threading.Lock()

OSM_ID_RE = re.compile(r"^osm:([NWR])(\d{1,15})$")
GOOGLE_ID_RE = re.compile(r"^google:([A-Za-z0-9_-]{1,300})$")
LANG_RE = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8}){0,2}$")


class PlaceError(Exception):
    """A provider or network failure, or a request the provider cannot serve.
    The message is safe to show the user. status is the HTTP status the API
    route answers with."""

    def __init__(self, message, status=502):
        super().__init__(message)
        self.status = status


def provider_name(google_key):
    return "google" if google_key else "osm"


# ---------------------------------------------------------------------------
# Network helpers
# ---------------------------------------------------------------------------

def _get_json(url, headers=None, data=None, secret=""):
    try:
        return photos.get_json(url, headers, data)
    except photos.FetchError as e:
        msg = str(e).replace("the photo source", "the place search service")
        if secret:
            msg = msg.replace(secret, "***")
        raise PlaceError(msg)


def _nominatim(path, params):
    """GET a Nominatim endpoint, paced to NOMINATIM_INTERVAL and cached."""
    p = {"format": "jsonv2"}
    p.update(params)
    url = "%s/%s?%s" % (NOMINATIM, path, urllib.parse.urlencode(sorted(p.items())))
    now = _clock()
    with _cache_lock:
        hit = _cache.get(url)
        if hit and now - hit[0] < CACHE_TTL:
            return hit[1]
    with _pace_lock:
        wait = _last_request[0] + NOMINATIM_INTERVAL - _clock()
        if wait > 0:
            _sleep(wait)
        try:
            data = _get_json(url)
        finally:
            _last_request[0] = _clock()
    with _cache_lock:
        if len(_cache) >= CACHE_MAX:
            for k in sorted(_cache, key=lambda k: _cache[k][0])[:CACHE_MAX // 4]:
                del _cache[k]
        _cache[url] = (_clock(), data)
    return data


def clear_cache():
    with _cache_lock:
        _cache.clear()


def _num(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f and abs(f) != float("inf") else None


def _valid_point(lat, lng):
    return lat is not None and lng is not None and -90 <= lat <= 90 and -180 <= lng <= 180


def _with_distance(places, near):
    if near:
        for p in places:
            p["distance_m"] = round(photos._distance_m(near[0], near[1], p["lat"], p["lng"]))
    return places


def _bbox(lat, lng, km):
    """(south, west, north, east) around a point, clamped to the globe."""
    dlat = km / 111.0
    dlng = km / max(1.0, 111.0 * abs(math.cos(math.radians(lat))))
    return (max(-90.0, lat - dlat), max(-180.0, lng - dlng), min(90.0, lat + dlat), min(180.0, lng + dlng))


def _wiki_tag(v):
    """OSM `wikipedia` tag -> "lang:Title" ("Title" alone means English)."""
    if not isinstance(v, str) or not v.strip():
        return ""
    lang, sep, title = v.strip().partition(":")
    if sep and re.match(r"^[a-z]{2,3}(?:-[a-z]{2,8})*$|^simple$", lang) and title.strip():
        return "%s:%s" % (lang, title.strip())
    return "en:" + v.strip()


# ---------------------------------------------------------------------------
# OpenStreetMap Nominatim
# ---------------------------------------------------------------------------

LOCALITY_KEYS = ("city", "town", "village", "hamlet", "municipality", "suburb", "city_district", "county", "state")


def _osm_place(r):
    lat, lng = _num(r.get("lat")), _num(r.get("lon"))
    if not _valid_point(lat, lng):
        return None
    addr = r.get("address") if isinstance(r.get("address"), dict) else {}
    osm_type = str(r.get("osm_type") or "")[:1].upper()
    osm_id = str(r.get("osm_id") or "")
    display = str(r.get("display_name") or "")
    name = str(r.get("name") or "").strip() or display.split(",")[0].strip()
    locality = next((str(addr[k]) for k in LOCALITY_KEYS if addr.get(k)), "")
    extra = r.get("extratags") if isinstance(r.get("extratags"), dict) else {}
    return {
        "id": "osm:%s%s" % (osm_type, osm_id) if osm_type in ("N", "W", "R") and osm_id.isdigit() else "",
        "name": name, "address": display, "locality": locality,
        "country_code": str(addr.get("country_code") or "").upper()[:2],
        "lat": lat, "lng": lng, "wikipedia": _wiki_tag(extra.get("wikipedia")),
        "complete": True, "provider": "osm",
    }


def _osm_list(data):
    if not isinstance(data, list):
        if isinstance(data, dict) and data.get("error"):
            return []
        raise PlaceError("the place search service sent an unexpected answer")
    return [p for p in (_osm_place(r) for r in data if isinstance(r, dict)) if p]


def osm_search(query, near=None, nearby=False, lang=""):
    params = {"q": query, "addressdetails": "1", "extratags": "1", "limit": str(MAX_RESULTS)}
    if lang:
        params["accept-language"] = lang
    if near:
        s, w, n, e = _bbox(near[0], near[1], NEARBY_KM if nearby else 100.0)
        params["viewbox"] = "%.5f,%.5f,%.5f,%.5f" % (w, n, e, s)
        params["bounded"] = "1" if nearby else "0"
    return _osm_list(_nominatim("search", params))


def osm_details(osm_id, lang=""):
    params = {"osm_ids": osm_id, "addressdetails": "1", "extratags": "1"}
    if lang:
        params["accept-language"] = lang
    found = _osm_list(_nominatim("lookup", params))
    return found[0] if found else None


def osm_reverse(lat, lng, lang=""):
    params = {"lat": "%.6f" % lat, "lon": "%.6f" % lng, "addressdetails": "1", "extratags": "1", "zoom": "18"}
    if lang:
        params["accept-language"] = lang
    data = _nominatim("reverse", params)
    if not isinstance(data, dict):
        raise PlaceError("the place search service sent an unexpected answer")
    return None if data.get("error") else _osm_place(data)


# ---------------------------------------------------------------------------
# Google (Places API (New) + Geocoding API), only when a key is configured
# ---------------------------------------------------------------------------

def _google_components(components, long_key, short_key):
    locality, country = "", ""
    by_type = {}
    for c in components or []:
        if isinstance(c, dict):
            for t in c.get("types") or []:
                by_type.setdefault(t, c)
    for t in ("locality", "postal_town", "sublocality", "administrative_area_level_2", "administrative_area_level_1"):
        if t in by_type:
            locality = str(by_type[t].get(long_key) or "")
            break
    if "country" in by_type:
        country = str(by_type["country"].get(short_key) or "").upper()[:2]
    return locality, country


def _google_place(p, complete):
    loc = p.get("location") if isinstance(p.get("location"), dict) else {}
    lat, lng = _num(loc.get("latitude")), _num(loc.get("longitude"))
    pid = str(p.get("id") or "")
    if not _valid_point(lat, lng) or not re.match(r"^[A-Za-z0-9_-]{1,300}$", pid):
        return None
    locality, country = _google_components(p.get("addressComponents"), "longText", "shortText")
    return {
        "id": "google:" + pid, "name": str((p.get("displayName") or {}).get("text") or ""),
        "address": str(p.get("formattedAddress") or ""), "locality": locality, "country_code": country,
        "lat": lat, "lng": lng, "wikipedia": "", "complete": complete, "provider": "google",
    }


def google_search(query, key, near=None, nearby=False, lang=""):
    body = {"textQuery": query, "maxResultCount": MAX_RESULTS}
    if lang:
        body["languageCode"] = lang
    if near and nearby:
        s, w, n, e = _bbox(near[0], near[1], NEARBY_KM)
        body["locationRestriction"] = {"rectangle": {"low": {"latitude": s, "longitude": w},
                                                     "high": {"latitude": n, "longitude": e}}}
    elif near:
        body["locationBias"] = {"circle": {"center": {"latitude": near[0], "longitude": near[1]},
                                           "radius": NEAR_BIAS_M}}
    data = _get_json(GOOGLE_TEXT_SEARCH, {
        "X-Goog-Api-Key": key, "Content-Type": "application/json",
        # Only what the results list shows; the rest comes from Place Details
        # for the one result the user picks.
        "X-Goog-FieldMask": "places.id,places.displayName,places.formattedAddress,places.location",
    }, json.dumps(body).encode("utf-8"), secret=key)
    if not isinstance(data, dict):
        raise PlaceError("the place search service sent an unexpected answer")
    return [p for p in (_google_place(r, False) for r in data.get("places") or [] if isinstance(r, dict)) if p]


def google_details(place_id, key, lang=""):
    url = GOOGLE_DETAILS % urllib.parse.quote(place_id, safe="")
    if lang:
        url += "?" + urllib.parse.urlencode({"languageCode": lang})
    # Place Details "Essentials" fields only: the name came with the search result.
    data = _get_json(url, {"X-Goog-Api-Key": key,
                           "X-Goog-FieldMask": "id,formattedAddress,location,addressComponents"}, secret=key)
    if not isinstance(data, dict):
        raise PlaceError("the place search service sent an unexpected answer")
    return _google_place(data, True)


def google_reverse(lat, lng, key, lang=""):
    params = {"latlng": "%.6f,%.6f" % (lat, lng), "key": key}
    if lang:
        params["language"] = lang
    data = _get_json(GOOGLE_GEOCODE + "?" + urllib.parse.urlencode(params), secret=key)
    if not isinstance(data, dict):
        raise PlaceError("the place search service sent an unexpected answer")
    status = data.get("status")
    if status == "ZERO_RESULTS":
        return None
    if status != "OK":
        raise PlaceError("Google Geocoding answered %s" % re.sub(r"[^A-Z_]", "", str(status))[:40])
    for r in data.get("results") or []:
        loc = ((r.get("geometry") or {}).get("location") or {}) if isinstance(r, dict) else {}
        rlat, rlng = _num(loc.get("lat")), _num(loc.get("lng"))
        if not _valid_point(rlat, rlng):
            continue
        locality, country = _google_components(r.get("address_components"), "long_name", "short_name")
        address = str(r.get("formatted_address") or "")
        pid = str(r.get("place_id") or "")
        return {"id": "google:" + pid if re.match(r"^[A-Za-z0-9_-]{1,300}$", pid) else "",
                "name": "", "address": address, "locality": locality, "country_code": country,
                "lat": rlat, "lng": rlng, "wikipedia": "", "complete": True, "provider": "google"}
    return None


# ---------------------------------------------------------------------------
# The interface the server uses
# ---------------------------------------------------------------------------

def _clean_lang(lang):
    lang = (lang or "").strip()
    return lang if LANG_RE.match(lang) else ""


def search_places(query, near=None, google_key="", nearby=False, lang=""):
    """Places matching `query`, best first. `near` is (lat, lng) to bias
    towards (and to measure distance_m from); with nearby=True results are
    restricted to about NEARBY_KM around it."""
    query = re.sub(r"\s+", " ", query or "").strip()
    if not query:
        raise PlaceError("type something to search for", 400)
    if len(query) > MAX_QUERY:
        raise PlaceError("the search is too long", 400)
    if near is not None and not _valid_point(*near):
        raise PlaceError("lat and lng must be a valid point", 400)
    if nearby and not near:
        raise PlaceError("nearby search needs lat and lng", 400)
    lang = _clean_lang(lang)
    if google_key:
        found = google_search(query, google_key, near, nearby, lang)
    else:
        found = osm_search(query, near, nearby, lang)
    return _with_distance(found, near)


def place_details(place_id, google_key="", lang=""):
    """The full record for an id from search_places(), or None if gone."""
    lang = _clean_lang(lang)
    m = OSM_ID_RE.match(place_id or "")
    if m:
        return osm_details(m.group(1) + m.group(2), lang)
    m = GOOGLE_ID_RE.match(place_id or "")
    if m:
        if not google_key:
            raise PlaceError("Google place ids need WANDERLOST_GOOGLE_MAPS_KEY on the server", 400)
        return google_details(m.group(1), google_key, lang)
    raise PlaceError("not a place id from this server's search", 400)


def reverse_geocode(lat, lng, google_key="", lang=""):
    """The address at a point, or None when the provider knows none."""
    if not _valid_point(lat, lng):
        raise PlaceError("lat and lng must be a valid point", 400)
    lang = _clean_lang(lang)
    if google_key:
        return google_reverse(lat, lng, google_key, lang)
    return osm_reverse(lat, lng, lang)


# ---------------------------------------------------------------------------
# Duplicate pins (the UI runs the same rules in static/js/places.js before
# saving; this copy is the tested reference and serves scripts)
# ---------------------------------------------------------------------------

def norm_name(s):
    """Lower case, accents and punctuation removed, a leading "the" dropped."""
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    s = re.sub(r"[^a-z0-9]+", " ", s).strip()
    return re.sub(r"^the ", "", s)


def _edits(a, b, cap):
    """Levenshtein distance, giving up (cap + 1) once it exceeds cap."""
    if abs(len(a) - len(b)) > cap:
        return cap + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        if min(cur) > cap:
            return cap + 1
        prev = cur
    return prev[-1]


def similar_names(a, b):
    """Same or near-identical: equal once normalised, or (both 8+ characters)
    at most NAME_EDIT_SLACK typing differences apart."""
    a, b = norm_name(a), norm_name(b)
    if not a or not b:
        return False
    if a == b:
        return True
    return min(len(a), len(b)) >= 8 and _edits(a, b, NAME_EDIT_SLACK) <= NAME_EDIT_SLACK


def _names(e):
    return [n for n in {(e.get("title") or "").strip(), (e.get("place_name") or "").strip()} if n]


def find_duplicates(entry, others):
    """Pinned entries in `others` that look like the same place as `entry`:
    under DUPLICATE_RADIUS_M apart, or a same/near-identical name. Returns
    [{"id", "title", "reason": "name" | "distance" | "both", "distance_m"}]."""
    lat, lng = _num(entry.get("lat")), _num(entry.get("lng"))
    if not _valid_point(lat, lng):
        return []
    mine = _names(entry)
    out = []
    for o in others:
        if o.get("id") and o.get("id") == entry.get("id"):
            continue
        olat, olng = _num(o.get("lat")), _num(o.get("lng"))
        if not _valid_point(olat, olng):
            continue
        dist = photos._distance_m(lat, lng, olat, olng)
        near = dist < DUPLICATE_RADIUS_M
        named = any(similar_names(a, b) for a in mine for b in _names(o))
        if near or named:
            out.append({"id": o.get("id"), "title": o.get("title") or "",
                        "reason": "both" if near and named else ("distance" if near else "name"),
                        "distance_m": round(dist)})
    return out
