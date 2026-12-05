"""Photo fetching for entries: find pictures of a place online and download them.

This is the app's only outgoing network use, and it runs only when the user
asks for it (a per-entry fetch or a trip-wide sync) or creates a trip (one
cover search, see find_cover(); off with WANDERLOST_AUTO_COVER=off). Everything that touches
the network goes through http_get(), the one boundary tests replace with
fixture responses. Every request is made through request(), which retries
HTTP 429 / 503 answers with backoff (see RETRIES); the sleep and jitter it
uses are module-level seams (_sleep, _jitter) so tests never actually wait.

Sources:

    wikimedia  (default, no key)  Wikipedia geosearch for the place's article,
               then that article's lead image and other images, then
               geotagged Wikimedia Commons photos near the point.
    google     (when WANDERLOST_GOOGLE_MAPS_KEY is set)  Google Places text
               search biased to the coordinates, then that place's photos.

find_photos() returns downloaded, validated images; the caller stores them.
fetch_description() returns the lead of the place's Wikipedia article.
places.py (place search) sends its requests through request() here too, so
the boundary, the User-Agent and the backoff are shared.
"""

import email.utils
import html
import json
import math
import os
import random
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from . import __version__, adminlog

MAX_PHOTOS = 9
TIMEOUT = 10                 # seconds, per request
MAX_IMAGE_BYTES = 5 << 20    # per downloaded image
MAX_API_BYTES = 2 << 20      # per JSON API response
LONG_EDGE = 1024             # requested thumbnail size, px on the long edge

# Wikimedia's User-Agent policy: name/version, a way to identify the software, library.
# The contact (a URL or email that reaches whoever runs this instance) comes from
# WANDERLOST_CONTACT; unset, or holding anything unsafe in a header comment, it is left out.
_CONTACT_RE = re.compile(r"^[\x21-\x7e](?:[\x20-\x7e]{0,198}[\x21-\x7e])?$")


def contact(env=None):
    value = ((os.environ if env is None else env).get("WANDERLOST_CONTACT") or "").strip()
    if not _CONTACT_RE.match(value) or any(c in value for c in "()\\;"):
        return ""
    return value


def user_agent(detail="", env=None):
    """Wanderlost/<version> (self-hosted trip planner[; detail][; contact]) Python-urllib/<version>"""
    parts = ["self-hosted trip planner"] + ([detail] if detail else []) + [c for c in (contact(env),) if c]
    return "Wanderlost/%s (%s) Python-urllib/%s" % (__version__, "; ".join(parts), urllib.request.__version__)


USER_AGENT = user_agent()

# Backoff for rate limiting. A request answered HTTP 429 or 503 is retried up
# to RETRIES times: after Retry-After seconds when the source sends it (capped
# at MAX_RETRY_AFTER), else after BACKOFF_BASE * 2**n seconds (2, 4, 8) plus up
# to BACKOFF_JITTER seconds of jitter.
RETRY_STATUSES = (429, 503)
RETRIES = 3
BACKOFF_BASE = 2.0
BACKOFF_JITTER = 0.5
MAX_RETRY_AFTER = 60.0
_sleep = time.sleep          # seams: tests replace these so nothing really waits
_jitter = random.random

# Signatures, as checked for uploads.
IMAGE_SIGNATURES = ((b"\xff\xd8\xff", ".jpg"), (b"\x89PNG\r\n\x1a\n", ".png"))

WIKI_API = "https://en.wikipedia.org/w/api.php"
COMMONS_API = "https://commons.wikimedia.org/w/api.php"
GOOGLE_SEARCH = "https://places.googleapis.com/v1/places:searchText"
GOOGLE_MEDIA = "https://places.googleapis.com/v1/%s/media?maxWidthPx=%d&maxHeightPx=%d"

# Image hosts each source may hand us. A download URL from an API response
# must be HTTPS and on one of these, so a bad response cannot point the
# server at the LAN.
ALLOWED_HOSTS = {
    "wikimedia": ("upload.wikimedia.org", "thumb.wikimedia.org"),
    # Trip covers: Commons now answers thumbnail requests with
    # thumb.wikimedia.org URLs, in standard widths (see COVER_WIDTH).
    "wikimedia-cover": ("upload.wikimedia.org", "thumb.wikimedia.org"),
    "google": ("places.googleapis.com",),
}

# Article images that are decoration rather than pictures of the place.
NOT_A_PHOTO = re.compile(r"(?i)((?<![a-z])(icon|map|seal|symbol|emblem|blank)(?![a-z])|logo|flag[ _]of|"
                         r"coat[ _]of[ _]arms|locator|signature|commons-|wiki(pedia|media|data)|"
                         r"red[ _]pog|diagram|question[ _]book|edit-clear|ambox)")


class FetchError(Exception):
    """A network or source failure. The message is safe to show the user."""


class RateLimited(FetchError):
    """The source answered HTTP 429 or 503: worth retrying after a wait.
    retry_after is the Retry-After header in seconds, or None."""

    def __init__(self, status, retry_after=None):
        super().__init__("the photo source answered HTTP %d (rate limited; tried %d times)"
                         % (status, RETRIES + 1) if status == 429 else
                         "the photo source answered HTTP %d (unavailable; tried %d times)"
                         % (status, RETRIES + 1))
        self.status = status
        self.retry_after = retry_after


def parse_retry_after(value, now=None):
    """Seconds to wait from a Retry-After header (delta-seconds or an
    HTTP-date), or None when absent or unreadable."""
    value = (value or "").strip()
    if not value:
        return None
    if value.isdigit():
        return float(value)
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        return None
    if when is None or when.tzinfo is None:
        return None
    return max(0.0, when.timestamp() - (time.time() if now is None else now))


def retry_delay(attempt, retry_after=None):
    """Wait before retry number `attempt` (0-based)."""
    if retry_after is not None:
        return min(max(0.0, retry_after), MAX_RETRY_AFTER)
    return BACKOFF_BASE * (2 ** attempt) + BACKOFF_JITTER * _jitter()


# ---------------------------------------------------------------------------
# The network boundary
# ---------------------------------------------------------------------------

class _HttpsOnlyRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.lower().startswith("https://"):
            raise urllib.error.HTTPError(newurl, code, "refused a non-HTTPS redirect", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_opener = urllib.request.build_opener(_HttpsOnlyRedirects)


def http_get(url, limit, headers=None, data=None):
    """Fetch url (POST when data is given) and return (body, content_type).

    Raises FetchError on any failure, on a non-2xx status, or when the body
    exceeds `limit` bytes. Tests replace this function with a stub."""
    if not url.startswith("https://"):
        raise FetchError("refused a non-HTTPS URL")
    h = dict(headers or {})
    h["User-Agent"] = USER_AGENT
    req = urllib.request.Request(url, data=data, headers=h, method="POST" if data is not None else "GET")
    try:
        with _opener.open(req, timeout=TIMEOUT) as r:
            length = r.headers.get("Content-Length")
            if length and length.isdigit() and int(length) > limit:
                raise FetchError("response too large")
            body = r.read(limit + 1)
            if len(body) > limit:
                raise FetchError("response too large")
            return body, (r.headers.get("Content-Type") or "").split(";")[0].strip().lower()
    except FetchError:
        raise
    except urllib.error.HTTPError as e:
        if e.code in RETRY_STATUSES:
            raise RateLimited(e.code, parse_retry_after(e.headers.get("Retry-After") if e.headers else None))
        raise FetchError("the photo source answered HTTP %d" % e.code)
    except (urllib.error.URLError, OSError, ValueError) as e:
        reason = getattr(e, "reason", e)
        raise FetchError("could not reach the photo source (%s)" % reason)


def request(url, limit, headers=None, data=None):
    """http_get() with patience: on RateLimited, wait and retry, up to RETRIES
    times. Still rate limited after that, the RateLimited is raised."""
    service, operation = adminlog.classify_url(url)
    for attempt in range(RETRIES + 1):
        try:
            with adminlog.services.call(service, operation):
                return http_get(url, limit, headers, data)
        except RateLimited as e:
            if attempt >= RETRIES:
                raise
            _sleep(retry_delay(attempt, e.retry_after))


def get_json(url, headers=None, data=None):
    body, _ = request(url, MAX_API_BYTES, headers, data)
    try:
        return json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise FetchError("the photo source sent an unreadable answer")


def image_ext(data):
    """'.jpg' or '.png' from the file signature, else None."""
    for magic, ext in IMAGE_SIGNATURES:
        if data.startswith(magic):
            return ext
    return None


def download_image(url, source, headers=None):
    """Download one image. Returns (bytes, ext). Raises FetchError for a
    disallowed URL, a failure, an oversized file, or anything not JPG/PNG."""
    host = urllib.parse.urlsplit(url).hostname or ""
    if not url.startswith("https://") or host not in ALLOWED_HOSTS[source]:
        raise FetchError("refused an image URL outside %s" % source)
    data, ctype = request(url, MAX_IMAGE_BYTES, headers)
    if ctype and not ctype.startswith("image/"):
        raise FetchError("not an image (%s)" % ctype)
    ext = image_ext(data)
    if not ext:
        raise FetchError("not a JPG or PNG image")
    return data, ext


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _plain(s):
    """Wikimedia metadata is HTML; keep the text."""
    s = re.sub(r"<[^>]+>", " ", s or "")
    return re.sub(r"\s+", " ", html.unescape(s)).strip()


def _norm_name(s):
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def _file_label(title):
    """'File:Old harbour, 2019.jpg' -> 'Old harbour, 2019'."""
    t = re.sub(r"^(File|Image):", "", title or "")
    return re.sub(r"\.[A-Za-z0-9]{2,5}$", "", t).replace("_", " ").strip()


def _distance_m(lat1, lng1, lat2, lng2):
    p = math.pi / 180
    a = (math.sin((lat2 - lat1) * p / 2) ** 2
         + math.cos(lat1 * p) * math.cos(lat2 * p) * math.sin((lng2 - lng1) * p / 2) ** 2)
    return 12742000 * math.asin(math.sqrt(min(1.0, a)))


# ---------------------------------------------------------------------------
# Wikimedia
# ---------------------------------------------------------------------------

def _api_url(base, params):
    p = {"format": "json", "formatversion": "2"}
    p.update(params)
    return base + "?" + urllib.parse.urlencode(p)


def _pick_article(pages, name, lat, lng):
    """The article that is this place: an exact or contained title match
    wins, nearest first; otherwise the nearest article within 1 km."""
    want = _norm_name(name)
    scored = []
    for p in pages:
        coords = (p.get("coordinates") or [{}])[0]
        if "lat" in coords and "lon" in coords:
            dist = _distance_m(lat, lng, coords["lat"], coords["lon"])
        else:
            dist = float("inf")
        title = _norm_name(p.get("title"))
        if want and title == want:
            rank = 0
        elif want and title and (want in title or title in want):
            rank = 1
        elif dist <= 1000:
            rank = 2
        else:
            continue
        scored.append((rank, dist, p.get("index", 0), p))
    scored.sort(key=lambda s: s[:3])
    return scored[0][3] if scored else None


def wikimedia_candidates(name, lat, lng):
    """Ordered Commons file titles for the place: the article's lead image,
    then the article's other images, then geotagged Commons photos nearby."""
    files = []

    def add(title):
        if not title or not title.startswith("File:"):
            return
        title = re.sub(r"[_ ]+", " ", title).strip()  # MediaWiki treats _ and space alike
        if not re.search(r"(?i)\.(jpe?g|png)$", title) or NOT_A_PHOTO.search(title[5:]):
            return
        if title.lower() not in {f.lower() for f in files}:
            files.append(title)

    geo = get_json(_api_url(WIKI_API, {
        "action": "query", "generator": "geosearch", "ggscoord": "%f|%f" % (lat, lng),
        "ggsradius": "10000", "ggslimit": "20", "prop": "pageimages|coordinates",
        "piprop": "name", "colimit": "max"}))
    pages = (geo.get("query") or {}).get("pages") or []
    article = _pick_article(pages, name, lat, lng)
    if article:
        add(article.get("pageimage") and "File:" + article["pageimage"])
        imgs = get_json(_api_url(WIKI_API, {
            "action": "query", "pageids": str(article.get("pageid", "")),
            "prop": "images", "imlimit": "50"}))
        for p in (imgs.get("query") or {}).get("pages") or []:
            for im in p.get("images") or []:
                add(im.get("title"))
    near = get_json(_api_url(COMMONS_API, {
        "action": "query", "list": "geosearch", "gscoord": "%f|%f" % (lat, lng),
        "gsradius": "1000", "gslimit": "30", "gsnamespace": "6"}))
    for g in (near.get("query") or {}).get("geosearch") or []:
        add(g.get("title"))
    return files


def wikimedia_info(titles):
    """imageinfo for Commons files, in the order given. Files that are not on
    Commons (for example a Wikipedia-only non-free image) are dropped."""
    out = {}
    for i in range(0, len(titles), 50):
        chunk = titles[i:i + 50]
        data = get_json(_api_url(COMMONS_API, {
            "action": "query", "titles": "|".join(chunk), "prop": "imageinfo",
            "iiprop": "url|mime|extmetadata", "iiurlwidth": str(LONG_EDGE),
            "iiurlheight": str(LONG_EDGE), "iiextmetadatafilter": "ObjectName|Artist"}))
        q = data.get("query") or {}
        alias = {n.get("to"): n.get("from") for n in (q.get("normalized") or [])}
        for p in q.get("pages") or []:
            info = (p.get("imageinfo") or [None])[0]
            if p.get("missing") or not info:
                continue
            title = p.get("title", "")
            out[alias.get(title, title)] = out[title] = info
    ordered = []
    for t in titles:
        info = out.get(t) or out.get(t.replace("_", " "))
        if info and info.get("mime") in ("image/jpeg", "image/png"):
            ordered.append((t, info))
    return ordered


def fetch_wikimedia(name, lat, lng, limit=MAX_PHOTOS):
    found = []
    for title, info in wikimedia_info(wikimedia_candidates(name, lat, lng)):
        if len(found) >= limit:
            break
        url = info.get("thumburl") or info.get("url")
        if not url:
            continue
        try:
            data, ext = download_image(url, "wikimedia")
        except RateLimited:
            raise     # still throttled after retries: stop, this entry fails
        except FetchError:
            continue  # one bad file does not spoil the set
        meta = info.get("extmetadata") or {}
        caption = (_plain((meta.get("ObjectName") or {}).get("value")) or _file_label(title)
                   or _plain((meta.get("Artist") or {}).get("value")))
        found.append({"data": data, "ext": ext, "name": _file_label(title) or "wikimedia",
                      "caption": caption[:300], "source": "wikimedia",
                      "source_url": info.get("descriptionurl") or ""})
    return found


# ---------------------------------------------------------------------------
# Wikipedia description (the lead of the place's article, as plain text)
# ---------------------------------------------------------------------------

DESCRIPTION_MAX = 1500       # characters kept from the article's lead
WIKI_LANG_RE = re.compile(r"^(?:[a-z]{2,3}(?:-[a-z]{2,8})*|simple)$")


def _wiki_api(lang):
    return "https://%s.wikipedia.org/w/api.php" % lang


def _trim_extract(text, limit=DESCRIPTION_MAX):
    """Whole sentences up to `limit` characters (an ellipsis if none fits)."""
    text = re.sub(r"\n{3,}", "\n\n", (text or "").strip())
    if len(text) <= limit:
        return text
    cut = text[:limit]
    end = max(cut.rfind(". "), cut.rfind(".\n"))
    return cut[:end + 1] if end > limit // 2 else cut.rstrip() + "…"


def split_wiki_ref(ref):
    """'de:Kölner Dom' -> ('de', 'Kölner Dom'); a bare title is English;
    anything unusable -> ('en', '')."""
    lang, sep, title = (ref or "").strip().partition(":")
    if sep and WIKI_LANG_RE.match(lang) and title.strip():
        return lang, title.strip()
    if not sep and lang:
        return "en", lang
    return "en", ""


def fetch_description(name, lat=None, lng=None, wikipedia=""):
    """The lead of the place's Wikipedia article as {"text", "url", "title"},
    or None when no suitable article is found.

    With `wikipedia` ("lang:Title", as place search returns it) that article
    is used. Otherwise the article is picked by coordinates exactly as photo
    fetch picks it (English Wikipedia geosearch, a matching title first, else
    the nearest article within 1 km). Disambiguation pages are never used."""
    lang, title = split_wiki_ref(wikipedia)
    params = {"action": "query", "prop": "extracts|info|pageprops", "exintro": "1", "explaintext": "1",
              "redirects": "1", "inprop": "url", "ppprop": "disambiguation"}
    if title:
        params["titles"] = title
    elif lat is not None and lng is not None:
        geo = get_json(_api_url(WIKI_API, {
            "action": "query", "generator": "geosearch", "ggscoord": "%f|%f" % (lat, lng),
            "ggsradius": "10000", "ggslimit": "20", "prop": "coordinates", "colimit": "max"}))
        article = _pick_article((geo.get("query") or {}).get("pages") or [], name, lat, lng)
        if not article or not article.get("pageid"):
            return None
        lang = "en"
        params["pageids"] = str(article["pageid"])
    else:
        return None
    data = get_json(_api_url(_wiki_api(lang), params))
    for p in (data.get("query") or {}).get("pages") or []:
        if p.get("missing") or p.get("invalid") or "disambiguation" in (p.get("pageprops") or {}):
            continue
        text = _trim_extract(p.get("extract"))
        if not text:
            continue
        base = "https://%s.wikipedia.org/" % lang
        url = p.get("fullurl") or ""
        if not url.startswith(base):
            url = base + "wiki/" + urllib.parse.quote((p.get("title") or title).replace(" ", "_"))
        return {"text": text, "url": url, "title": p.get("title") or title}
    return None


# ---------------------------------------------------------------------------
# Trip cover (a landscape picture of the trip's region, at creation)
# ---------------------------------------------------------------------------

COVER_WIDTH = 1920           # requested thumbnail width, px: a standard Wikimedia size (the hero band is a background)
COVER_MIN_WIDTH = 1200       # originals narrower than this are passed over
COVER_MIN_RATIO = 1.25       # landscape: at least 5:4 ...
COVER_MAX_RATIO = 2.4        # ... and not a thin panorama strip
COVER_TRIES = 3              # downloads attempted per search
COVER_QUERY_MAX = 80

# Words in a trip name that say nothing about where it goes. Connector words
# ("of", "the") are only dropped at the ends, so "Isle of Skye" and "New
# York" survive while "Trip to Japan" becomes "Japan".
_COVER_NOISE = re.compile(
    r"(?i)\bnew\s+year'?s?(\s+eve)?\b|\b(trip|trips|travel|travels|vacation|vacay|holiday|holidays|"
    r"honeymoon|getaway|adventure|adventures|tour|journey|visit|weekend|week|weeks|break|road|roadtrip|"
    r"cruise|summer|winter|spring|fall|autumn|christmas|xmas|easter|family|untitled|plan|plans|"
    r"planning|again|first|second|last|anniversary|birthday)\b")
_CONNECTORS = r"(?:our|my|the|a|an|to|in|of|and|with|for|around|through|across|at|on)"
_COVER_EDGE = re.compile(r"(?i)^(?:%s(?:\s+|$))+|(?:\s+%s)+$" % (_CONNECTORS, _CONNECTORS))


def cover_places(name):
    """The place text to search for, from a trip name, most specific first:
    the whole cleaned name, then its first part when it lists several
    ("Italy & Greece 2027" -> ["Italy Greece", "Italy"]). [] when nothing
    place-like is left ("Untitled trip", "Summer 2027")."""
    name = (name or "").replace("’", "'")
    parts = re.split(r"\s*(?:[&+,/|;:–—]|\s-\s|\band\b|\bthen\b|\bvia\b)\s*", name, flags=re.I)
    cleaned = []
    for part in parts:
        words = _COVER_NOISE.sub(" ", re.sub(r"[^\w\s'-]|_|\d", " ", part))
        words = " ".join(re.sub(r"(?<!\w)['-]|['-](?!\w)", " ", words).split())
        words = _COVER_EDGE.sub("", words)[:COVER_QUERY_MAX].strip()
        if words:
            cleaned.append(words)
    whole = " ".join(" ".join(cleaned).split()[:8])
    out = []
    for q in [whole] + cleaned[:1]:
        if q and q.lower() not in {o.lower() for o in out}:
            out.append(q)
    return out


def _cover_search(text):
    """(title, imageinfo) for Commons files matching a search, in rank
    order, with sizes, a COVER_WIDTH thumbnail and licence metadata."""
    data = get_json(_api_url(COMMONS_API, {
        "action": "query", "generator": "search", "gsrnamespace": "6", "gsrlimit": "20",
        "gsrsearch": text, "prop": "imageinfo", "iiprop": "url|size|mime|extmetadata",
        "iiurlwidth": str(COVER_WIDTH),
        "iiextmetadatafilter": "ObjectName|Artist|LicenseShortName|LicenseUrl"}))
    pages = (data.get("query") or {}).get("pages") or []
    pages = sorted((p for p in pages if isinstance(p, dict)), key=lambda p: p.get("index", 0))
    return [(p.get("title") or "", (p.get("imageinfo") or [None])[0]) for p in pages]


def cover_usable(title, info):
    """A landscape JPG/PNG photo, wide enough, with a licence to credit."""
    if not isinstance(info, dict) or info.get("mime") not in ("image/jpeg", "image/png"):
        return False
    if NOT_A_PHOTO.search(title[5:] if title.startswith("File:") else title):
        return False
    w, h = info.get("width"), info.get("height")
    if not isinstance(w, (int, float)) or not isinstance(h, (int, float)) or h <= 0:
        return False
    meta = info.get("extmetadata") or {}
    return (w >= COVER_MIN_WIDTH and COVER_MIN_RATIO <= w / h <= COVER_MAX_RATIO
            and bool(_plain((meta.get("LicenseShortName") or {}).get("value"))))


COVER_SEARCHES = ("%s landscape filetype:bitmap incategory:Quality_images",
                  "%s landscape filetype:bitmap", "%s filetype:bitmap")


def find_cover(name):
    """One landscape photo of the region a trip name describes, or None.

    Wikimedia Commons only (no key, openly licensed), whatever source the
    entries use. Searches run from most to least curated (Commons "Quality
    images" landscapes, any landscapes, any picture of the place); the first
    usable file that downloads wins. Portrait, small, panorama-strip and
    unlicensed files are skipped. Raises FetchError when the source fails."""
    for place in cover_places(name):
        for search in COVER_SEARCHES:
            tries = 0
            for title, info in _cover_search(search % place):
                if tries >= COVER_TRIES:
                    break
                if not cover_usable(title, info):
                    continue
                tries += 1
                try:
                    data, ext = download_image(info.get("thumburl") or info.get("url") or "", "wikimedia-cover")
                except RateLimited:
                    raise
                except FetchError:
                    continue
                meta = info.get("extmetadata") or {}
                license_url = _plain((meta.get("LicenseUrl") or {}).get("value"))
                if license_url.startswith("//"):
                    license_url = "https:" + license_url
                return {"data": data, "ext": ext, "name": _file_label(title) or "cover",
                        "title": (_plain((meta.get("ObjectName") or {}).get("value")) or _file_label(title))[:300],
                        "creator": _plain((meta.get("Artist") or {}).get("value"))[:200],
                        "license": _plain((meta.get("LicenseShortName") or {}).get("value"))[:100],
                        "license_url": license_url if license_url.startswith("https://") else "",
                        "source": "wikimedia", "source_url": info.get("descriptionurl") or "",
                        "query": place}
    return None


# ---------------------------------------------------------------------------
# Google Places (only when a key is configured)
# ---------------------------------------------------------------------------

def fetch_google(name, lat, lng, key, limit=MAX_PHOTOS):
    if not name:
        raise FetchError("Google Places needs the entry's title or place name")
    body = json.dumps({
        "textQuery": name, "maxResultCount": 1,
        "locationBias": {"circle": {"center": {"latitude": lat, "longitude": lng}, "radius": 2000.0}},
    }).encode("utf-8")
    hdr = {"X-Goog-Api-Key": key}
    res = get_json(GOOGLE_SEARCH, dict(hdr, **{
        "Content-Type": "application/json",
        "X-Goog-FieldMask": "places.id,places.displayName,places.googleMapsUri,places.photos"}), body)
    places = res.get("places") or []
    if not places:
        return []
    place = places[0]
    pname = (place.get("displayName") or {}).get("text") or name
    found = []
    for ph in place.get("photos") or []:
        if len(found) >= limit:
            break
        ref = ph.get("name") or ""
        if not re.match(r"^places/[^/?#]+/photos/[^/?#]+$", ref):
            continue
        try:
            data, ext = download_image(GOOGLE_MEDIA % (ref, LONG_EDGE, LONG_EDGE), "google", hdr)
        except RateLimited:
            raise
        except FetchError:
            continue
        credit = ", ".join(a.get("displayName", "") for a in ph.get("authorAttributions") or [] if a.get("displayName"))
        found.append({"data": data, "ext": ext, "name": pname,
                      "caption": (pname + (" (photo: %s)" % credit if credit else ""))[:300],
                      "source": "google",
                      "source_url": ph.get("googleMapsUri") or place.get("googleMapsUri") or ""})
    return found


# ---------------------------------------------------------------------------

def source_name(google_key):
    return "google" if google_key else "wikimedia"


def find_photos(name, lat, lng, google_key=""):
    """Up to MAX_PHOTOS downloaded images for a place, best first. Returns []
    when nothing is found; raises FetchError when the source fails."""
    if google_key:
        return fetch_google(name, lat, lng, google_key)
    return fetch_wikimedia(name, lat, lng)
