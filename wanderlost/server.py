"""WanderLost HTTP server: JSON API, uploads, stored files and the web UI.

Standard library only. Configuration comes from the environment:

    DATA_DIR              data directory (default: ./data)
    PORT                  listen port (default: 8420)
    HOST                  listen address (default: 0.0.0.0)
    WANDERLOST_PASSWORD   optional shared password: the break-glass admin sign-in
                          (see README "Accounts"; can be switched off in Settings)
    WANDERLOST_API_TOKEN  optional: with sign-in on, API calls and file reads may send
                          "Authorization: Bearer <token>" instead (admin-equivalent)
    WANDERLOST_SECURE_COOKIES  "on" marks cookies Secure even when the request
                          does not say it came over HTTPS (X-Forwarded-Proto)
    MAX_UPLOAD_MB         largest accepted upload (default: 25)
    MAX_IMPORT_MB         largest trip ZIP accepted by import, packed or unpacked (default: 512)
    TILE_URL              Leaflet tile URL template (default: OpenStreetMap)
    TILE_ATTRIBUTION      attribution text shown on the map
    DARK_TILE_URL, DARK_TILE_ATTRIBUTION            the dark basemap ("off" hides it)
    SATELLITE_TILE_URL, SATELLITE_TILE_ATTRIBUTION  the satellite basemap ("off" hides it)
    TOPO_TILE_URL, TOPO_TILE_ATTRIBUTION            the topographic basemap ("off" hides it)
    LIGHT_TILE_URL, LIGHT_TILE_ATTRIBUTION          the light/minimal basemap ("off" hides it)
    WANDERLOST_GOOGLE_MAPS_KEY  optional: place search and photo fetch use Google
                          (Places API (New), Geocoding API) instead of
                          OpenStreetMap Nominatim and Wikimedia (read once at start)
    WANDERLOST_IMMICH_URL, WANDERLOST_IMMICH_API_KEY  optional: add photos from
                          your own Immich server (see immich.py; off unless both are set)
    WANDERLOST_AUTO_COVER  "off" stops a new trip from looking up a cover photo of
                          its region on Wikimedia Commons (default on; see auto_cover)
    WANDERLOST_SCHEDULER  "off" stops the built-in background jobs from starting
                          on their own (GET /api/jobs and "Run now" still work)
    WANDERLOST_OIDC_SECRET, WANDERLOST_OIDC_ISSUER, WANDERLOST_OIDC_CLIENT_ID,
    WANDERLOST_OIDC_REDIRECT_URI  sign-in with OpenID Connect (see oidc.py); off
                          unless the secret is set. While it is on, password
                          sign-in is for local requests only (see locality.py)
    WANDERLOST_LOCAL_NETWORKS, WANDERLOST_NONLOCAL_NETWORKS  override which peer
                          addresses count as local (see locality.py)
    WANDERLOST_TRUSTED_PROXIES  reverse proxies (IPs/CIDRs, besides loopback) whose
                          X-Forwarded-For names the client (see locality.py)
    WANDERLOST_SOCKET_TIMEOUT  seconds a connection may sit idle in one read or
                          write before it is closed (default: 60)
    WANDERLOST_MAX_CONNECTIONS  connections handled at once; more get 503
                          (default: 128)
    WANDERLOST_CONTACT    optional URL or email for whoever runs this instance,
                          added to the User-Agent sent to Wikimedia, Nominatim
                          and the ECB (their usage policies ask for one)
"""

import hashlib
import hmac
import html
import json
import mimetypes
import os
import re
import secrets
import select
import socket
import sys
import tempfile
import threading
import time
import urllib.parse
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import __version__, archive, auth, flightlog, flights, fx, ics, immich, live, photos, places, scheduler, search, settings
from . import adminlog, assets, authsettings, imgmeta, locality, oidc, setupgate, sharelink, totp, trash
from .store import (IDEAS, KIND_WORDS, MAX_SHIFT_DAYS, ConflictError, Store, StoreError, TRIP_LISTS, apply_fields, blank, find, files_in,
                    VERSIONED, new_id, now_iso, shift_trip_dates)

# ES modules are refused unless served with a JavaScript MIME type, so do not
# leave that to the host's mime.types.
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/javascript", ".mjs")  # the vendored MapLibre bundle (ES modules only)

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")

# Static files whose type the extension does not say (the web app manifest
# is a .json file with its own MIME type).
STATIC_TYPES = {"manifest.json": "application/manifest+json"}
# The service worker is served from the site root (/sw.js), so its scope is
# the whole app. MapLibre (static/vendor/maplibre/, about 1.7 MB) is loaded
# on demand by the Home and Flights globes only, so it is never precached.
# The worker precaches the app SHELL only (perf pass, Dec 4): the page's own
# styles and boot script, the icons, and the ES modules main.js and pwa.js
# load at start (their static imports). Route modules (trip, Home, Flights),
# Leaflet and MapLibre are cached by the worker on first use instead. The
# whole precache stays under PRECACHE_BUDGET bytes gzipped (a test checks).
SHELL_FILES = ("app.css", "js/boot.js", "logo.svg", "favicon.svg", "favicon-32.png", "manifest.json",
               "icon-192.png", "apple-touch-icon.png")
SHELL_MODULES = ("js/main.js", "js/pwa.js")
PRECACHE_BUDGET = 200 * 1024
# The app's routes and the module each one loads on demand (main.js imports
# them dynamically; the page gets their static-import closures so a link the
# user is about to follow can preload them).
ROUTE_MODULES = {"home": "js/home.js", "trips": "js/trips.js", "trip": "js/trip.js", "flights": "js/flightsclaude.js"}
# Files the page loads by URL (assetUrl() in util.js) rather than by import.
PAGE_FILES = ("vendor/leaflet/leaflet.js", "vendor/leaflet/leaflet.css",
              "vendor/maplibre/maplibre-gl.mjs", "vendor/maplibre/maplibre-gl.css")

_ASSETS = {}
_ASSETS_LOCK = threading.Lock()


def static_tree():
    """The static files in memory (assets.py), for the current STATIC_DIR."""
    with _ASSETS_LOCK:
        a = _ASSETS.get(STATIC_DIR)
        if a is None:
            a = _ASSETS[STATIC_DIR] = assets.Assets(STATIC_DIR)
    return a.current()

# DELETE /api/flights/<id> on the shared record of a flight a trip carries
# (409), and the Flights list's guidance for such a flight.
TRIP_FLIGHT_REMOVE_MESSAGE = "this flight is part of a trip: remove the flight from the trip to remove it here"

DEFAULT_TILE_URL = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
DEFAULT_TILE_ATTRIBUTION = "&copy; OpenStreetMap contributors"
# Keyless raster basemaps offered by the map's layer switcher. Dark themes
# start on "dark"; light themes on "streets" (TILE_URL). Both defaults are
# Esri services on one host (one CSP origin). CARTO's dark raster is not
# used: as of December 2026 it answers every tile with an "API key required" image.
DEFAULT_DARK_TILE_URL = ("https://server.arcgisonline.com/ArcGIS/rest/services/"
                         "Canvas/World_Dark_Gray_Base/MapServer/tile/{z}/{y}/{x}")
DEFAULT_DARK_TILE_ATTRIBUTION = ("Tiles &copy; Esri &mdash; Esri, HERE, Garmin, &copy; OpenStreetMap contributors, "
                                 "and the GIS User Community")
DEFAULT_SATELLITE_TILE_URL = ("https://server.arcgisonline.com/ArcGIS/rest/services/"
                              "World_Imagery/MapServer/tile/{z}/{y}/{x}")
DEFAULT_SATELLITE_TILE_ATTRIBUTION = ("Tiles &copy; Esri &mdash; Source: Esri, Vantor, Earthstar Geographics, "
                                      "and the GIS User Community")
DEFAULT_TOPO_TILE_URL = "https://tile.opentopomap.org/{z}/{x}/{y}.png"
DEFAULT_TOPO_TILE_ATTRIBUTION = ("Map data: &copy; OpenStreetMap contributors, SRTM &mdash; "
                                 "Map style: &copy; OpenTopoMap (CC-BY-SA)")
# The light/minimal map: Esri's light grey canvas, on the same host as the
# dark one (CARTO's positron has the same API-key wall as its dark raster).
DEFAULT_LIGHT_TILE_URL = ("https://server.arcgisonline.com/ArcGIS/rest/services/"
                          "Canvas/World_Light_Gray_Base/MapServer/tile/{z}/{y}/{x}")
DEFAULT_LIGHT_TILE_ATTRIBUTION = DEFAULT_DARK_TILE_ATTRIBUTION

UPLOAD_TYPES = {
    ".jpg": ("image/jpeg", b"\xff\xd8\xff"),
    ".jpeg": ("image/jpeg", b"\xff\xd8\xff"),
    ".png": ("image/png", b"\x89PNG\r\n\x1a\n"),
    ".pdf": ("application/pdf", b"%PDF-"),
    ".txt": ("text/plain; charset=utf-8", None),
}
IMAGE_EXTS = (".jpg", ".jpeg", ".png")
# /files/<slug>/thumb/images/<name>: a photo's grid thumbnail (O2). Stored
# files live only under images/ and attachments/, so this never names one.
THUMB_PREFIX = "thumb/"
MAX_JSON = 1 << 20

# Where each kind of object may carry attachments / photos.
ATTACH_TARGETS = ("entry", "reservation", "flight")
NEW_ITEM = {"flights": "flight", "reservations": "reservation",
            "checklist": "todo", "expenses": "expense", "ideas": "entry"}

# Photo "source" values that mark a photo as fetched (replaceable by a refetch).
FETCHED_SOURCES = ("wikimedia", "google")
SYNC_PAUSE = 2.0  # seconds between entries in a trip-wide photo sync (Wikimedia throttles bursts)

# Connection limits (audit L7). 128 handler threads covers the 64 live-update
# streams live.py allows plus as many ordinary connections again; each idle
# keep-alive connection is closed after the timeout, so they do not pile up.
DEFAULT_SOCKET_TIMEOUT = 60.0
DEFAULT_MAX_CONNECTIONS = 128
BUSY_RESPONSE = (b"HTTP/1.1 503 Service Unavailable\r\nContent-Type: text/plain; charset=utf-8\r\n"
                 b"Content-Length: 25\r\nRetry-After: 5\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n"
                 b"server busy, retry soon.\n")


class Config:
    def __init__(self, env=None):
        env = os.environ if env is None else env
        self.data_dir = env.get("DATA_DIR") or os.path.join(os.getcwd(), "data")
        self.port = int(env.get("PORT") or 8420)
        self.host = env.get("HOST") or "0.0.0.0"
        self.password = env.get("WANDERLOST_PASSWORD") or ""
        self.max_upload = int(float(env.get("MAX_UPLOAD_MB") or 25) * 1024 * 1024)
        self.max_import = int(float(env.get("MAX_IMPORT_MB") or 512) * 1024 * 1024)
        self.tile_url = env.get("TILE_URL") or DEFAULT_TILE_URL
        self.tile_attribution = env.get("TILE_ATTRIBUTION") or DEFAULT_TILE_ATTRIBUTION
        self.google_key = (env.get("WANDERLOST_GOOGLE_MAPS_KEY") or "").strip()
        self.api_token = (env.get("WANDERLOST_API_TOKEN") or "").strip()
        self.immich_url = (env.get("WANDERLOST_IMMICH_URL") or "").strip()
        self.immich_key = (env.get("WANDERLOST_IMMICH_API_KEY") or "").strip()
        self.flightaware_key = (env.get("WANDERLOST_FLIGHTAWARE_KEY") or "").strip()
        self.scheduler_on = (env.get("WANDERLOST_SCHEDULER") or "on").strip().lower() not in ("off", "0", "false", "no")
        self.auto_cover = (env.get("WANDERLOST_AUTO_COVER") or "on").strip().lower() not in ("off", "0", "false", "no")
        self.secure_cookies = (env.get("WANDERLOST_SECURE_COOKIES") or "").strip().lower() in ("on", "1", "true", "yes")
        # Audit M2: with no accounts the app fails closed unless first-run
        # setup is armed (setupgate.py). REQUIRE_SIGNIN=on (production) makes
        # an empty account list a hard 503 unless setup is re-armed on the host.
        self.initial_setup = (env.get("WANDERLOST_INITIAL_SETUP") or "").strip().lower() in ("on", "1", "true", "yes")
        self.require_signin = (env.get("WANDERLOST_REQUIRE_SIGNIN") or "").strip().lower() in ("on", "1", "true", "yes")
        self.oidc = oidc.Settings(env)
        self.locality = locality.Policy.from_env(env)
        # Audit L7: a per-read/write socket timeout (an SSE stream writes a
        # keepalive every live.KEEPALIVE = 20 s and never reads, so it is
        # unaffected) and a cap on connections handled at once.
        self.socket_timeout = float(env.get("WANDERLOST_SOCKET_TIMEOUT") or DEFAULT_SOCKET_TIMEOUT)
        self.max_connections = int(env.get("WANDERLOST_MAX_CONNECTIONS") or DEFAULT_MAX_CONNECTIONS)
        if not self.socket_timeout > 0 or self.max_connections < 1:
            raise ValueError("WANDERLOST_SOCKET_TIMEOUT must be > 0 and WANDERLOST_MAX_CONNECTIONS >= 1")
        self.basemaps = {"streets": {"url": self.tile_url, "attribution": self.tile_attribution, "max_native_zoom": 19}}
        for name, var, url, attribution, native in (
                ("dark", "DARK_TILE", DEFAULT_DARK_TILE_URL, DEFAULT_DARK_TILE_ATTRIBUTION, 16),
                ("satellite", "SATELLITE_TILE", DEFAULT_SATELLITE_TILE_URL, DEFAULT_SATELLITE_TILE_ATTRIBUTION, 18),
                ("topo", "TOPO_TILE", DEFAULT_TOPO_TILE_URL, DEFAULT_TOPO_TILE_ATTRIBUTION, 17),
                ("light", "LIGHT_TILE", DEFAULT_LIGHT_TILE_URL, DEFAULT_LIGHT_TILE_ATTRIBUTION, 16)):
            u = (env.get(var + "_URL") or url).strip()
            if u.lower() != "off":
                # The native-zoom cap belongs to the default source; a custom
                # URL is assumed to go as deep as the streets layer.
                self.basemaps[name] = {"url": u, "attribution": env.get(var + "_ATTRIBUTION") or attribution,
                                       "max_native_zoom": native if u == url else 19}


def tile_origin(url):
    p = urllib.parse.urlsplit(url.replace("{s}", "a"))
    if not p.scheme or not p.netloc:
        return ""
    host = p.netloc
    if "{s}" in url:
        host = "*." + host.split(".", 1)[1] if "." in host else host
    return "%s://%s" % (p.scheme, host)


# The sign-in, first-admin and setup-link pages share one frame. Values are
# escaped by form_page(); the only script is a static file (CSP).
PAGE_HEAD = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>WanderLost — %(title)s</title>
<link rel="icon" href="/static/favicon.svg" type="image/svg+xml">
<link rel="icon" href="/static/favicon-32.png" type="image/png" sizes="32x32">
<link rel="apple-touch-icon" href="/static/apple-touch-icon.png">
<link rel="stylesheet" href="/static/app.css">
<script src="/static/js/boot.js"></script>%(script)s</head>
"""

FORM_PAGE = PAGE_HEAD + """<body class="login-page"><form class="login-card" method="post" action="%(action)s">
<h1>WanderLost</h1>%(message)s%(top)s
<input type="hidden" name="form_token" value="%(form_token)s">
%(fields)s
<button type="submit" class="btn%(button_class)s">%(button)s</button>%(foot)s</form></body></html>"""

# The sign-in page for a request that may not use a password (OIDC only).
LINK_PAGE = PAGE_HEAD + """<body class="login-page"><div class="login-card">
<h1>WanderLost</h1>%(message)s%(top)s%(foot)s</div></body></html>"""

OIDC_BUTTON = """<a class="btn primary oidc-signin" href="/oidc/start">Sign in with Authelia</a>"""
PASSWORD_DIVIDER = """<p class="small muted login-divider">Or, on the home network, sign in with a password:</p>"""
PASSWORD_DIVIDER_ANYWHERE = """<p class="small muted login-divider">Or sign in with a password:</p>"""
LOCAL_ONLY_NOTE = """<p class="small muted">Password sign-in is available only on the home network.</p>"""

CODE_FIELD = """<label>Code <input type="text" name="code" autofocus required inputmode="numeric" pattern="[0-9 ]{6,7}"
 maxlength="7" autocomplete="one-time-code" autocapitalize="none" spellcheck="false"></label>"""

VERIFY_FIELDS = """<p class="small">Enter the 6-digit code from your authenticator app for <strong>%(username)s</strong>.</p>
""" + CODE_FIELD

# The enrolment offer after a password sign-in (/two-step). The account is
# already signed in: skipping changes nothing, and nothing is stored until a
# code confirms the key.
ENROLL_FIELDS = """<p class="small">An admin has turned on two-step sign-in for <strong>%(username)s</strong>. You are
signed in. To finish setting it up, add this account to an authenticator app (Aegis, Google Authenticator,
1Password, ...), then enter the code it shows. Until you do, your password alone signs you in.</p>
<p class="small"><a href="%(uri)s">Open in an authenticator app</a> (on this device), or enter this key by hand:</p>
<code class="code-box totp-secret" data-secret="%(secret)s">%(grouped)s</code>
<p class="small muted">Time-based, 6 digits, every 30 seconds. Nothing is saved until the code is confirmed.</p>
""" + CODE_FIELD
SKIP_LINK = """<p class="small"><a class="btn skip-2fa" href="/">Skip for now</a></p>
<p class="small muted">You can set it up later under Settings &rarr; Account.</p>"""

LOGIN_FIELDS = """<label>Username <input type="text" name="username" autofocus %(required)s autocomplete="username"
 autocapitalize="none" spellcheck="false" maxlength="64"></label>
<label>Password <input type="password" name="password" required autocomplete="current-password" maxlength="1024"></label>%(hint)s"""

NEW_PASSWORD_FIELDS = """<label>Password <input type="password" name="password" required minlength="%(min)d" maxlength="1024"
 autocomplete="new-password"></label>
<label>Password again <input type="password" name="confirm" required minlength="%(min)d" maxlength="1024"
 autocomplete="new-password"></label>"""

SETUP_FIELDS = """<p class="small">Create the first admin account. This page works once: after it, accounts are
made by an admin in Settings.</p>
<label>Username <input type="text" name="username" autofocus required autocomplete="username" autocapitalize="none"
 spellcheck="false" maxlength="32" value="%(username)s"></label>
<label>Display name <input type="text" name="display_name" maxlength="80" value="%(display_name)s"></label>
""" + NEW_PASSWORD_FIELDS

REDEEM_FIELDS = """<p class="small">Set your password with the setup code an admin gave you.</p>
<label>Setup code <input type="text" name="token" id="setup-token" required autocomplete="off" autocapitalize="none"
 spellcheck="false" maxlength="200"></label>
""" + NEW_PASSWORD_FIELDS

# OIDC callback query values kept out of the log.
OIDC_QUERY_SECRETS = re.compile(r"([?&](?:code|state|session_state)=)[^&\s\"]+")

GENERIC_LOGIN_ERROR = "That username and password do not match an account that can sign in."
GENERIC_OIDC_ERROR = "Sign-in with Authelia did not work. Please try again."
LOCAL_ONLY_ERROR = "Password sign-in is available only on the home network. Use Sign in with Authelia."
LOCAL_ONLY_SETUP_ERROR = "This page is available only on the home network."

# The container healthcheck's URL (Dockerfile HEALTHCHECK): 200 "ok" to a
# loopback TCP peer in every gate state; see Handler._dispatch.
HEALTH_PATH = "/healthz"


class App:
    """Holds the configuration, the store and the session table."""

    def __init__(self, config):
        self.config = config
        # Before Store() creates its folders: the setup gate latches whether
        # the data folder held app data at start (setupgate.py).
        self.setup = setupgate.SetupGate(os.path.abspath(config.data_dir), config.initial_setup,
                                         config.require_signin)
        self.store = Store(config.data_dir)
        self.users = auth.UserStore(self.store.root)
        try:
            if not self.users.is_empty():
                self.setup.ensure_complete()  # existing installs gain the marker at start
        except StoreError:
            pass  # an unreadable users.json fails closed per request, as before
        # Settings -> Admin -> Authentication (authsettings.py). An install
        # that predates them derives them from its accounts here, once.
        self.auth_settings = authsettings.AuthSettings(self.store.root, self.users, log=setupgate._log)
        try:
            self.auth_settings.ensure()
        except (StoreError, OSError) as e:
            setupgate._log("authentication settings not derived yet: %s" % e)
        self.sessions = auth.Sessions()
        self.pending_2fa = auth.PendingSignIns()
        self.pending_enrol = auth.PendingEnrolments()
        self.throttle = auth.Throttle()
        self.oidc = oidc.Client(config.oidc)
        # A trip with no meta.json belongs to the first admin.
        self.store.default_owner = self.users.first_admin_id
        self.fetch_lock = threading.Lock()  # one photo fetch or sync at a time
        self.cover_lock = threading.Lock()  # new-trip cover searches run one at a time
        self.fx = fx.Rates(config.data_dir)  # exchange rates; fx.Rates.refresh() is schedulable
        self.immich = immich.Client(config.immich_url, config.immich_key)
        # The admin panel's records (adminlog.py): bounded files in
        # DATA_DIR/admin; outbound-call counters flush on the scheduler's tick.
        self.admin = adminlog.AdminLog(self.store.root)
        self.scheduler = scheduler.Scheduler(self.store, make_jobs(self), on_tick=adminlog.services.flush,
                                             on_issue=self.admin.issue)
        # Presence leases and SSE subscriptions (in memory, see live.py);
        # every activity line written becomes a `changed` event.
        self.live = live.Hub()
        self.store.activity_listeners.append(self.on_activity)
        # The API token is compared as a SHA-256 digest, so the comparison
        # is constant-time and does not even leak the token's length.
        self.api_token_digest = hashlib.sha256(config.api_token.encode()).digest() if config.api_token else None
        self.password_digest = hashlib.sha256(config.password.encode()).digest() if config.password else None
        img_src = "'self' data: blob:"
        for layer in config.basemaps.values():
            origin = tile_origin(layer["url"])
            if origin and origin not in img_src.split():
                img_src += " " + origin
        self.share_csp = sharelink.csp(tile_origin(config.basemaps["streets"]["url"]))
        self.csp = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                    "img-src %s; connect-src 'self'; frame-src 'self'; object-src 'none'; "
                    "base-uri 'none'; form-action 'self'; frame-ancestors 'self'" % img_src)

    def gate_state(self):
        """(setupgate.NORMAL | SETUP | LOCKED, reason): see setupgate.py.
        An unreadable users.json raises its 503 as before, except that a
        configured shared password keeps the gate on without reading it (the
        break-glass way back in, unchanged)."""
        try:
            empty = self.users.is_empty()
        except StoreError:
            if self.config.password:
                return setupgate.NORMAL, "users-unreadable"
            raise
        return self.setup.state(not empty)

    @property
    def gate_on(self):
        """Is sign-in required? Yes, except in first-admin setup mode with no
        shared password, where LOCAL requests act as the admin-equivalent
        "open" principal (Handler._dispatch refuses every other request)."""
        if self.config.password:
            return True
        return self.gate_state()[0] != setupgate.SETUP

    def break_glass_active(self):
        """Can the shared WANDERLOST_PASSWORD sign in? Only when it is set
        and Settings has not switched it off. A settings.json that cannot be
        read leaves it on: that is the owner's way back in."""
        if not self.config.password:
            return False
        try:
            return settings.break_glass_on(self.store._settings_raw() or {})
        except StoreError:
            return True

    def two_factor_state(self, user):
        """For an account's password sign-in: "required" (a code is asked
        for: the master switch, the account's flag and a confirmed secret),
        "enrol" (switched on for it but not set up yet: the password alone
        signs in and enrolment is offered), or "off"."""
        two_factor_on = self.auth_settings.get()["two_factor"]
        if user and user.get("totp_secret") and self.auth_settings.legacy_codes:
            return "required"  # the one-time migration could not be saved yet: the old rule holds
        if not user or not user.get("totp_enabled") or not two_factor_on:
            return "off"
        return "required" if user.get("totp_secret") else "enrol"

    def password_ok(self, given):
        """The shared password, compared as SHA-256 digests (constant time,
        no length leak)."""
        if not self.password_digest:
            return False
        return hmac.compare_digest(hashlib.sha256(given.encode("utf-8", "replace")).digest(), self.password_digest)

    def principal_for(self, uid):
        """The Principal a recorded id stands for now, or None (an unknown
        or disabled account). "_breakglass", "_api" and "_open" are the
        admin-equivalent principals."""
        if not isinstance(uid, str):
            return None
        if uid.startswith("_"):
            return Principal(uid[1:]) if uid[1:] in Principal.LABELS else None
        user = self.users.get(uid)
        return Principal("user", user) if user and not user["disabled"] else None

    def may_view(self, slug, uid):
        """Does the account `uid` hold at least viewer on the trip right now?
        The same rule as every trip route (trip_role_for)."""
        p = self.principal_for(uid)
        if p is None:
            return False
        try:
            return trip_role_for(self, p, slug) is not None
        except StoreError:
            return False

    def display_name(self, uid):
        """A name for the person (or job) behind an activity line."""
        if uid == "_job":
            return "WanderLost"
        p = self.principal_for(uid)
        if p is None:
            return "Someone"
        return p.describe()["display_name"] or (p.user or {}).get("username") or "Someone"

    def on_activity(self, slug, record):
        """Store hook: a save landed on `slug` and was logged. Streams on
        the trip get a `changed` event with the activity line's facts."""
        if not self.live.stream_count(slug):
            return
        uid = record.get("user_id")
        self.live.publish(slug, "changed", {
            "record_id": record.get("record_id"), "kind": record.get("action"), "field": record.get("field"),
            "user_id": uid, "display_name": self.display_name(uid), "ts": record.get("ts")})

    def bearer_ok(self, header):
        """`Authorization: Bearer <token>` matching WANDERLOST_API_TOKEN."""
        if not self.api_token_digest:
            return False
        scheme, _, given = (header or "").strip().partition(" ")
        given = given.strip()
        if scheme.lower() != "bearer" or not given:
            return False
        return hmac.compare_digest(hashlib.sha256(given.encode()).digest(), self.api_token_digest)



class Principal:
    """Who a request acts for.

    kind: "user" (a signed-in account), "breakglass" (the shared password),
    "api" (the bearer token) or "open" (no sign-in configured at all). Only
    "user" can be a non-admin; the other three are admin-equivalent and are
    recorded under the ids "_breakglass", "_api" and "_open"."""

    LABELS = {"breakglass": "Shared password", "api": "API token", "open": "Open access"}

    def __init__(self, kind, user=None, session=None):
        self.kind, self.user, self.session = kind, user, session

    @property
    def id(self):
        return self.user["id"] if self.user else "_" + self.kind

    @property
    def is_admin(self):
        return self.kind != "user" or bool(self.user.get("is_admin"))

    def describe(self):
        u = self.user or {}
        return {"kind": self.kind, "id": self.id, "username": u.get("username"),
                "display_name": u.get("display_name") or self.LABELS.get(self.kind, ""),
                "is_admin": self.is_admin}


class Handler(BaseHTTPRequestHandler):
    server_version = "Wanderlost/" + __version__
    sys_version = ""  # F7: keep the Python version out of the Server header
    protocol_version = "HTTP/1.1"
    app = None  # set by make_server

    # -- plumbing -----------------------------------------------------------

    def log_message(self, fmt, *args):
        """Every log line the handler writes (requests, errors, our own
        notes) passes here. Share-link tokens are redacted: /s/<token>
        becomes /s/…, however the path was spelled."""
        if os.environ.get("WANDERLOST_QUIET"):
            return
        line = OIDC_QUERY_SECRETS.sub(r"\1…", sharelink.redact(fmt % args))  # the callback's code and state too
        sys.stderr.write("%s %s\n" % (self.log_date_time_string(), line))

    def _headers(self, status, ctype, length, extra=None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(length))
        # Defaults, which `extra` may override (the share-link pages send
        # their own policy and Referrer-Policy: no-referrer); each once.
        h = {"X-Content-Type-Options": "nosniff", "Content-Security-Policy": self.app.csp,
             "X-Frame-Options": "SAMEORIGIN", "Referrer-Policy": "strict-origin-when-cross-origin"}
        h.update(extra or {})
        for k, v in h.items():
            for one in (v if isinstance(v, list) else [v]):  # a list: the header repeated (Set-Cookie)
                self.send_header(k, one)
        self.end_headers()

    def send_bytes(self, status, ctype, body, extra=None, compress=False):
        """compress: gzip the body (level 6) when the client takes gzip and
        it is worth it; never for images or files (callers never ask)."""
        if compress:
            extra = dict(extra or {})
            extra["Vary"] = "Accept-Encoding"
            if len(body) >= assets.GZIP_MIN and assets.accepts_gzip(self.headers.get("Accept-Encoding")):
                gz = assets.gzip_bytes(body)
                if len(gz) < len(body):
                    body = gz
                    extra["Content-Encoding"] = "gzip"
        self._headers(status, ctype, len(body), extra)
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_json(self, status, obj, extra=None):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        h = {"Cache-Control": "no-store"}
        h.update(extra or {})
        # A body holding the session's CSRF token (/api/me) is never
        # compressed: compression plus a secret is the BREACH pattern.
        secret = isinstance(obj, dict) and "csrf" in obj
        self.send_bytes(status, "application/json; charset=utf-8", body, h, compress=not secret)

    def send_cached(self, ctype, body, etag, cache, gz=None, vary=False, extra=None):
        """A body with a strong ETag: 304 Not Modified when If-None-Match
        names it, else the body (the gzip copy, with its own ETag, when one
        is given and the client takes gzip)."""
        h = {"Cache-Control": cache}
        if vary or gz is not None:
            h["Vary"] = "Accept-Encoding"
        if gz is not None and assets.accepts_gzip(self.headers.get("Accept-Encoding")):
            body, etag = gz, etag[:-1] + '-gz"'
            h["Content-Encoding"] = "gzip"
        h["ETag"] = etag
        h.update(extra or {})
        if assets.etag_matches(self.headers.get("If-None-Match"), etag):
            self.send_response(304)
            for k, v in h.items():
                if k != "Content-Encoding":
                    self.send_header(k, v)
            self.end_headers()
            return
        self.send_bytes(200, ctype, body, h)

    def send_error_json(self, status, message):
        self.send_json(status, {"error": message})

    def read_body(self, limit):
        try:
            length = int(self.headers.get("Content-Length") or "x")
        except ValueError:
            raise StoreError(411, "Content-Length required")
        if length < 0 or length > limit:
            # Drain nothing; close the connection instead of reading a huge body.
            self.close_connection = True
            raise StoreError(413, "request body too large (limit %d MB)" % (limit // (1024 * 1024) or 1))
        body = self.rfile.read(length)
        self._body_pending = False
        return body

    def read_body_to(self, f, limit):
        """Copy the request body to the open file f in chunks (never all in
        memory); 413 before reading anything when it is over the limit."""
        try:
            length = int(self.headers.get("Content-Length") or "x")
        except ValueError:
            raise StoreError(411, "Content-Length required")
        if length < 0 or length > limit:
            self.close_connection = True
            raise StoreError(413, "the file is too large (limit %d MB)" % (limit // (1024 * 1024) or 1))
        left = length
        while left:
            chunk = self.rfile.read(min(left, 1 << 20))
            if not chunk:
                self.close_connection = True
                raise StoreError(400, "the upload ended early")
            f.write(chunk)
            left -= len(chunk)
        self._body_pending = False
        return length

    def send_stream(self, ctype, filename, produce):
        """Stream a generated download with chunked transfer encoding:
        produce(out) writes to `out` as it goes, so a large archive never
        sits in memory. Errors before the first byte surface normally; a
        failure mid-stream drops the connection without the final chunk,
        so the client sees a failed download, never a truncated "success"."""
        self.send_response(200)
        for k, v in (("Content-Type", ctype), ("Transfer-Encoding", "chunked"),
                     ("Content-Disposition", 'attachment; filename="%s"' % filename),
                     ("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"),
                     ("Content-Security-Policy", self.app.csp), ("X-Frame-Options", "SAMEORIGIN"),
                     ("Referrer-Policy", "strict-origin-when-cross-origin")):
            self.send_header(k, v)
        self.end_headers()
        if self.command == "HEAD":
            return
        out = ChunkedWriter(self.wfile)
        try:
            produce(out)
            out.finish()
        except (BrokenPipeError, ConnectionResetError, TimeoutError):  # gone, or stalled past the socket timeout
            self.close_connection = True
        except Exception as e:
            self.log_message("download %s failed: %r", filename, e)
            self.app.admin.issue("download", "%s failed: %r" % (filename, e))
            self.close_connection = True

    def read_json(self):
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        raw = self.read_body(MAX_JSON)
        if not raw:
            return {}
        if ctype != "application/json":
            raise StoreError(415, "send JSON with Content-Type: application/json")
        try:
            return json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError, RecursionError):  # RecursionError: nested too deep (L1)
            raise StoreError(400, "invalid JSON")

    def cookie(self, name):
        c = SimpleCookie()
        try:
            c.load(self.headers.get("Cookie") or "")
        except Exception:
            return ""
        return c[name].value if name in c else ""

    def cookie_token(self):
        return self.cookie("wl_session")

    # -- dispatch -----------------------------------------------------------

    def do_GET(self):
        self.handle_any("GET")

    def do_HEAD(self):
        self.handle_any("GET")

    def do_POST(self):
        self.handle_any("POST")

    def do_PATCH(self):
        self.handle_any("PATCH")

    def do_PUT(self):
        self.handle_any("PUT")

    def do_DELETE(self):
        self.handle_any("DELETE")

    def handle_any(self, method):
        # Security sweep F1 (Dec 4): if this request carries a body the
        # route never reads, the leftover bytes would be parsed as the
        # next request on a keep-alive connection (request smuggling).
        # The flag is set here, cleared by read_body / read_body_to when
        # the body is consumed, and a response sent with it still set
        # closes the connection instead (the finally below).
        self._body_pending = self._request_body_pending()
        purpose = self.headers.get("Sec-Purpose") or self.headers.get("X-Purpose") or ""
        if "prefetch" in purpose.lower():
            # Prefetches are logged so wasted ones can be measured (perf pass,
            # Dec 4): the browser's own (Sec-Purpose) and prefetch.js's
            # intent prefetches (X-Purpose; a script may not set Sec-*).
            self.log_message("prefetch (%s) %s", purpose[:40], sharelink.redact(self.path.split("?")[0]))
        try:
            return self._dispatch(method)
        finally:
            if self._body_pending:
                self.close_connection = True

    def _request_body_pending(self):
        te = (self.headers.get("Transfer-Encoding") or "").strip().lower()
        if te and te != "identity":
            return True
        try:
            return int(self.headers.get("Content-Length") or 0) > 0
        except ValueError:
            return True

    def _dispatch(self, method):
        url = urllib.parse.urlsplit(self.path)
        path = urllib.parse.unquote(url.path)
        query = dict(urllib.parse.parse_qsl(url.query))
        self.principal = None
        try:
            if path == HEALTH_PATH and method == "GET" and self.peer_is_loopback():
                # The container healthcheck (Dockerfile). Answered before the
                # setup gate, so a fresh install in setup mode reports healthy,
                # but only to a loopback TCP peer (never decided from a
                # header): everyone else falls through to the gate below.
                return self.send_bytes(200, "text/plain; charset=utf-8", b"ok\n", {"Cache-Control": "no-store"})
            # Audit M2: no accounts means no sign-in at all (LOCKED, 503) or
            # first-admin setup for local requests only (SETUP).
            state, reason = self.app.gate_state()
            if state == setupgate.LOCKED:
                return self.locked_response(path, reason)
            if state == setupgate.SETUP and not self.is_local():
                return self.setup_refusal(path)
            if path == "/login":
                return self.login(method)
            if path == "/login/2fa":
                return self.second_factor(method)
            if path == "/oidc/start" and method == "GET":
                return self.oidc_start()
            if path == oidc.CALLBACK_PATH and method == "GET":
                return self.oidc_callback(query)
            if path == "/logout" and method == "POST":
                return self.logout()
            if path == "/setup":
                return self.bootstrap(method)
            if path == "/redeem":
                return self.redeem(method)
            if path.startswith("/static/"):
                return self.static(path[len("/static/"):])
            if path == "/sw.js" and method == "GET":
                return self.service_worker()
            if path == "/s" or path.startswith("/s/"):
                # Share links (U4): outside the sign-in, read-only, and never
                # with a principal. The token alone is the permission.
                return self.shared(method, path[len("/s/"):])
            self.principal = self.require_user(path)
            if not self.principal:
                if path.startswith("/api/") or path.startswith("/files/"):
                    return self.send_error_json(401, "sign in required")
                return self.send_bytes(303, "text/plain", b"", {"Location": "/login"})
            if path == "/two-step":
                return self.two_step_page(method)
            if path in ("/", "/index.html"):
                return self.index()
            if path.startswith("/files/") and method == "GET":
                return self.serve_file(path[len("/files/"):])
            if path.startswith("/api/"):
                if method != "GET" and not self.csrf_ok(self.headers.get("X-Wanderlost")):
                    # Signed-in browsers send their session's CSRF token in
                    # X-Wanderlost; bearer-token and open-mode calls send "1".
                    # A custom header cannot be sent cross-site without a CORS
                    # preflight, which this server never grants.
                    return self.send_json(403, {"error": "missing or stale X-Wanderlost header (reload the page)",
                                                "code": "csrf"})
                return self.api(method, path[len("/api/"):].strip("/").split("/"), query)
            self.send_error_json(404, "not found")
        except ConflictError as e:
            self.send_json(409, self.conflict_body(e.info))
        except StoreError as e:
            self.send_error_json(e.status, e.message)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except TimeoutError:
            # Audit L7: the client stalled past the socket timeout mid-body or
            # mid-response. Not a fault of ours: no issue record, no 500 onto a
            # half-sent response; the connection is closed.
            self.close_connection = True
            self.log_message("timed out: %s %s", method, sharelink.redact(path))
        except Exception as e:  # pragma: no cover - last-resort guard
            self.log_message("error: %r", e)
            try:
                self.app.admin.issue("request", "%s %s: %r" % (method, sharelink.redact(path), e))
            except Exception:
                pass
            try:
                self.send_error_json(500, "internal error")
            except Exception:
                pass

    # -- auth ---------------------------------------------------------------

    def require_user(self, path, touch=True):
        """The one access check for everything behind the gate (pages, API,
        files): the Principal this request acts for, or None (signed out).

        Open (an admin-equivalent "open" principal) when no account exists and
        no shared password is set. Otherwise a live session cookie for an
        enabled account or for the break-glass password while it is allowed,
        or, for /api/ routes and /files/ reads only, the bearer token.
        What the principal may do with a trip is require_trip_role()'s job."""
        app = self.app
        if not app.gate_on:
            # Setup mode: _dispatch already refused non-local requests; checked
            # again here so this can never hand a remote request the admin.
            return Principal("open") if self.is_local() else None
        sess = app.sessions.get(self.cookie_token(), touch=touch)
        if sess:
            if sess["kind"] == "breakglass" and app.break_glass_active():
                return Principal("breakglass", session=sess)
            if sess["kind"] == "user":
                user = app.users.get(sess["user_id"])
                if user and not user["disabled"]:
                    return Principal("user", user, sess)
            app.sessions.revoke(key=sess["key"])  # disabled account, or break-glass switched off
        token_route = path.startswith("/api/") or (path.startswith("/files/") and self.command in ("GET", "HEAD"))
        if token_route and app.bearer_ok(self.headers.get("Authorization")):
            return Principal("api")
        return None

    def csrf_ok(self, given):
        """A state-changing request's X-Wanderlost header: the session's own
        CSRF token for a cookie session, "1" for bearer-token and open calls."""
        p = self.principal
        given = given or ""
        if p is not None and p.session:
            return bool(given) and hmac.compare_digest(given.encode("utf-8", "replace"), p.session["csrf"].encode())
        return given == "1"

    def require_admin(self):
        if not self.principal.is_admin:
            raise StoreError(403, "only an admin can do that")

    def trip_role(self, slug):
        """The principal's role on a trip: "admin", "owner", "editor",
        "viewer" or None. 404 when there is no such trip (for everyone)."""
        return trip_role_for(self.app, self.principal, slug, self.log_message)

    def can_see(self, slug):
        try:
            return self.trip_role(slug) is not None
        except StoreError:
            return False

    def require_trip_role(self, slug, minimum):
        """Raise unless the principal holds at least `minimum` on the trip.
        Someone with no access gets the same 404 as for a trip that does not
        exist, so trip names cannot be probed."""
        role = self.trip_role(slug)
        if role is None:
            raise StoreError(404, "no such trip")
        if auth.ROLE_RANK[role] < auth.ROLE_RANK[minimum]:
            if role == "viewer":
                raise StoreError(403, "you can view this trip but not change it")
            raise StoreError(403, "only the trip's owner can do that")
        return role

    def log(self, slug, action, record_id=None, field=None, old=None, new=None, version=None):
        self.app.store.append_activity(slug, self.principal.id if self.principal else "_system",
                                       action, record_id, field, old, new, version)

    def mutate(self, slug, fn):
        """store.mutate with this principal recorded in the record stamps."""
        return self.app.store.mutate(slug, fn, by=self.principal.id if self.principal else None)

    # -- versions and conflicts (U3; see store.py) -----------------------------

    def who(self, uid):
        """A name for a conflict message: "You" for this same account."""
        if uid and self.principal and uid == self.principal.id:
            return "You"
        return self.app.display_name(uid) if uid else "Someone"

    def conflict_body(self, info):
        """The 409 reply: the store's conflict info plus names and a sentence,
        e.g. "Grace edited this entry since you opened it"."""
        body = dict(info)
        body["updated_by_name"] = self.who(info.get("updated_by"))
        for c in body.get("clashes", []):
            c["by_name"] = self.who(c.get("by"))
        # Name whoever set the clashing value; for a delete or a move, the
        # record's last editor.
        clashes = body.get("clashes") or []
        who = clashes[0]["by_name"] if clashes else body["updated_by_name"]
        if who == "You":
            who = "You (in another tab or device)"
        what = KIND_WORDS.get(info.get("kind"), "item")
        body["error"] = "%s edited this %s since you opened it" % (who, what)
        return body

    def merge_body(self, report):
        if not report:
            return None
        return dict(report, by_name=self.who(report.get("by")))


    # -- sign-in pages --------------------------------------------------------

    def is_https(self):
        if self.app.config.secure_cookies:
            return True
        proto = (self.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
        fwd = (self.headers.get("Forwarded") or "").lower()
        return proto == "https" or "proto=https" in fwd.replace(" ", "")

    def cookie_attrs(self, same_site="Lax"):
        return "; Path=/; HttpOnly; SameSite=%s%s" % (same_site, "; Secure" if self.is_https() else "")

    def session_cookie(self, token):
        return "wl_session=%s%s; Max-Age=%d" % (token, self.cookie_attrs(), auth.SESSION_ABSOLUTE)

    def clear_session_cookie(self):
        return "wl_session=%s; Max-Age=0" % self.cookie_attrs()

    def client_ip(self):
        return self.client_address[0] if self.client_address else "?"

    # -- admin panel records (adminlog.py) ------------------------------------

    def forwarded_for(self):
        """Every X-Forwarded-For header, in order, as one comma list: a proxy
        that adds its own header line rather than extending the client's
        must not leave the client's line as the only one read."""
        return ", ".join(self.headers.get_all("X-Forwarded-For") or ()) or None

    def source_ip(self):
        """The client's address: the peer, or, from a trusted proxy (loopback
        or WANDERLOST_TRUSTED_PROXIES), the right-most untrusted
        X-Forwarded-For hop (locality.py). Used for the sign-in and audit
        records and the per-IP sign-in throttle (audit L4)."""
        return self.app.config.locality.client_address(self.client_ip(), self.forwarded_for())

    def record_login(self, username, method, result, second_factor=None, reason=None):
        self.app.admin.login(username, self.source_ip(), method, result, second_factor, reason,
                             peer=self.client_ip())

    def audit(self, action, target=None, detail=None, principal=None):
        p = principal or self.principal
        if p is None:
            actor = {"id": "_system", "name": "system"}
        else:
            d = p.describe()
            actor = {"id": p.id, "name": d["username"] or d["display_name"] or p.kind}
        self.app.admin.audit(actor, action, target, detail, self.source_ip())

    def is_local(self):
        """Did this request reach the app directly from a local source? From
        the TCP peer, never a header a remote client controls; a trusted
        proxy's header can only narrow it (locality.py)."""
        return self.app.config.locality.request_is_local(self.client_ip(), self.forwarded_for())

    def peer_is_loopback(self):
        """Is the TCP peer itself a loopback address? (Not the locality
        policy, which a deployment may narrow away from loopback.)"""
        addr = locality._address(self.client_ip())
        return addr is not None and addr.is_loopback

    def password_allowed(self, for_setup=False):
        """May this request use the password sign-in (and the pages that set
        a password)? Always while OIDC is off (the app works as it did).
        With OIDC on, only local requests, unless an admin has switched
        "Require SSO outside local networks" off (authsettings.py). The
        first-admin page (for_setup) ignores that switch: it stays
        local-only whenever OIDC is on (and the setup gate keeps the whole
        of setup mode local in any case)."""
        if not self.app.oidc.enabled or self.is_local():
            return True
        if for_setup:
            return False
        return not self.app.auth_settings.get()["require_sso_remote"]

    def start_session(self, user_id, kind, method=None):
        """A fresh session (a new ID every sign-in: no fixation); any session
        the browser already held is ended. Returns (Set-Cookie value, session)."""
        old = self.cookie_token()
        if old:
            self.app.sessions.revoke(old)
        token, sess = self.app.sessions.create(user_id, kind, method)
        return self.session_cookie(token), sess

    def short_cookie(self, name, value, max_age, same_site="Lax"):
        return "%s=%s%s; Max-Age=%d" % (name, value, self.cookie_attrs(same_site), max_age)

    def form_token(self):
        """The sign-in forms' CSRF defence (double submit): a random value in
        a SameSite=Strict cookie that the form must echo. A cross-site post
        carries no such cookie. Returns (token, Set-Cookie or None)."""
        have = self.cookie("wl_form")
        if have and re.match(r"^[A-Za-z0-9_-]{20,100}$", have):
            return have, None
        token = secrets.token_urlsafe(24)
        return token, "wl_form=%s%s; Max-Age=86400" % (token, self.cookie_attrs("Strict"))

    def read_form(self):
        raw = self.read_body(8192).decode("utf-8", "replace")
        form = {k: v[0] for k, v in urllib.parse.parse_qs(raw, keep_blank_values=True).items()}
        have = self.cookie("wl_form")
        given = form.get("form_token", "")
        form["_form_ok"] = bool(have and given) and hmac.compare_digest(have.encode(), given.encode())
        return form

    def form_page(self, status, title, action, fields, button, message="", foot="", script="", extra=None,
                  top="", button_class=" primary"):
        token, set_cookie = self.form_token()
        msg = ('<p class="login-error" role="alert">%s</p>' % html.escape(message)) if message else ""
        body = FORM_PAGE % {"title": html.escape(title), "action": action, "message": msg,
                            "form_token": token, "fields": fields, "button": html.escape(button),
                            "foot": foot, "script": script, "top": top, "button_class": button_class}
        body = assets.version_html(body, static_tree())
        headers = {"Cache-Control": "no-store"}
        headers.update(extra or {})
        if set_cookie:
            headers["Set-Cookie"] = [set_cookie] + ([headers["Set-Cookie"]] if "Set-Cookie" in headers else [])
        self.send_bytes(status, "text/html; charset=utf-8", body.encode("utf-8"), headers)

    def login_page(self, status=200, message="", extra=None):
        """The sign-in page: "Sign in with Authelia" whenever OIDC is on, and
        the password form only where a password may be used."""
        oidc_on = self.app.oidc.enabled
        top = OIDC_BUTTON if oidc_on else ""
        if not self.password_allowed():
            body = LINK_PAGE % {"title": "sign in", "script": "", "top": top, "foot": LOCAL_ONLY_NOTE,
                                "message": ('<p class="login-error" role="alert">%s</p>' % html.escape(message))
                                if message else ""}
            h = {"Cache-Control": "no-store"}
            h.update(extra or {})
            return self.send_bytes(status, "text/html; charset=utf-8", body.encode("utf-8"), h)
        if oidc_on:
            top += PASSWORD_DIVIDER if self.app.auth_settings.get()["require_sso_remote"] else PASSWORD_DIVIDER_ANYWHERE
        bg = self.app.break_glass_active()
        hint = ('<p class="small muted">Leave the username empty to sign in with the shared password.</p>'
                if bg else "")
        fields = LOGIN_FIELDS % {"required": "" if bg else "required", "hint": hint}
        foot = '<p class="small muted"><a href="/redeem">Have a setup code?</a></p>'
        self.form_page(status, "sign in", "/login", fields, "Sign in", message, foot, extra=extra, top=top,
                       button_class="" if oidc_on else " primary")

    def locked_response(self, path, reason):
        """503 for every request while no accounts exist and setup is not
        armed (setupgate.LOCKED). A public request learns nothing beyond
        "unavailable"; a local one also gets the reason and the on-host
        recovery steps (never a web action)."""
        self.close_connection = True  # the body, if any, is not read
        local = self.is_local()
        generic = "WanderLost is temporarily unavailable."
        detail = (setupgate.REASONS.get(reason, "") + "\n\n" + setupgate.RECOVERY) if local else ""
        h = {"Cache-Control": "no-store"}
        if path.startswith("/api/") or path.startswith("/files/"):
            body = {"error": "service unavailable"}
            if local:
                body.update(detail=detail, reason=reason)
            return self.send_json(503, body, h)
        msg = '<p class="login-error" role="alert">%s</p>' % html.escape(generic)
        if local:
            msg += '<pre class="small">%s</pre>' % html.escape(detail)
        page = LINK_PAGE % {"title": "unavailable", "script": "", "top": "", "foot": "", "message": msg}
        return self.send_bytes(503, "text/html; charset=utf-8", page.encode("utf-8"), h)

    def setup_refusal(self, path):
        """A non-local request while first-admin setup mode is on: refused
        like a public request for /setup (403, no sign-in offered)."""
        self.close_connection = True
        if path.startswith("/api/") or path.startswith("/files/"):
            return self.send_json(403, {"error": "available only on the home network"}, {"Cache-Control": "no-store"})
        msg = '<p class="login-error" role="alert">%s</p>' % html.escape(LOCAL_ONLY_SETUP_ERROR)
        page = LINK_PAGE % {"title": "unavailable", "script": "", "top": "", "foot": "", "message": msg}
        return self.send_bytes(403, "text/html; charset=utf-8", page.encode("utf-8"), {"Cache-Control": "no-store"})

    def local_only_refusal(self):
        """A password route asked for from outside while OIDC is on."""
        self.close_connection = True  # the body, if any, is not read
        return self.login_page(403, LOCAL_ONLY_ERROR)

    def login(self, method):
        app = self.app
        if not app.gate_on:
            return self.send_bytes(303, "text/plain", b"", {"Location": "/"})
        if method != "POST":
            return self.login_page()
        if not self.password_allowed():
            self.record_login("", "password", "failure", reason="password sign-in refused: not a local request")
            return self.local_only_refusal()
        form = self.read_form()
        username = form.get("username", "").strip().lower()[:64]
        how = "password" if username else "shared password"
        if not form["_form_ok"]:
            self.record_login(username, how, "failure", reason="sign-in form expired")
            return self.login_page(400, "The sign-in form had expired. Please try again.")
        password = form.get("password", "")[:auth.MAX_PASSWORD]
        keys = ["ip:" + self.source_ip(), "user:" + (username or "<shared>")]
        wait = app.throttle.wait(keys)
        if wait:
            self.record_login(username, how, "failure", reason="throttled (too many failures)")
            return self.login_page(429, "Too many failed sign-ins. Try again in %d seconds." % wait,
                                   {"Retry-After": str(wait)})
        principal = self.authenticate(username, password)
        if not principal:
            app.throttle.fail(keys)
            self.record_login(username, how, "failure", reason="wrong username or password")
            return self.login_page(200, GENERIC_LOGIN_ERROR)
        if principal.kind == "user":
            return self.after_password(principal.user, keys, how)
        app.throttle.clear(keys)
        self.record_login("", how, "success", "not required")
        cookie, _ = self.start_session(None, principal.kind, "password")
        self.send_bytes(303, "text/plain", b"", {"Location": "/", "Set-Cookie": cookie})

    # -- two-factor step (password sign-ins) -------------------------------------

    def after_password(self, user, keys=None, how="password", extra_cookies=()):
        """An account has just proved its password (sign-in, a redeemed setup
        code, or the first-admin form). A code is asked for only when 2FA is
        on for it AND it has a confirmed authenticator (App.two_factor_state);
        otherwise the session starts now. An account that is switched on but
        not enrolled is sent to the enrolment offer (/two-step), which it can
        skip: it is never held at a code it cannot produce."""
        app = self.app
        state = app.two_factor_state(user)
        if state == "required":
            # The throttle is NOT cleared here (security sweep F2, Dec 4):
            # the code step shares these counters, so clearing on a correct
            # password would hand a password holder unlimited code guesses,
            # one fresh pending sign-in at a time. second_factor clears them
            # when the code succeeds.
            self.record_login(user["username"], how, "pending", "required", "password accepted")
            return self.begin_second_factor(user, extra_cookies)
        if keys:
            app.throttle.clear(keys)
        self.record_login(user["username"], how, "success",
                          "not enrolled (offered)" if state == "enrol" else "not required")
        cookie, _ = self.start_session(user["id"], "user", "password")
        self.send_bytes(303, "text/plain", b"", {"Location": "/two-step" if state == "enrol" else "/",
                                                 "Set-Cookie": [cookie] + list(extra_cookies)})

    def begin_second_factor(self, user, extra_cookies=()):
        """Password accepted for an enrolled account: hand the browser a
        short-lived pending sign-in (wl_2fa) and send it to the code page. No
        session yet."""
        token = self.app.pending_2fa.create(user["id"])
        self.send_bytes(303, "text/plain", b"", {
            "Location": "/login/2fa",
            "Set-Cookie": [self.short_cookie("wl_2fa", token, auth.PENDING_2FA_TTL, "Strict")] + list(extra_cookies)})

    def second_factor_page(self, status, pending, user, message="", extra=None):
        fields = VERIFY_FIELDS % {"username": html.escape(user["username"], quote=True)}
        foot = '<p class="small muted"><a href="/login">Start again</a></p>'
        self.form_page(status, "two-step sign-in", "/login/2fa", fields, "Sign in", message, foot, extra=extra)

    def second_factor(self, method):
        """GET/POST /login/2fa: the code after a password, for an account
        that must give one. Enrolment never happens here (see /two-step)."""
        app = self.app
        if not self.password_allowed():
            return self.local_only_refusal()
        clear = self.short_cookie("wl_2fa", "", 0, "Strict")
        pending = app.pending_2fa.get(self.cookie("wl_2fa"))
        user = app.users.get(pending["user_id"]) if pending else None
        if not pending or not user or user["disabled"]:
            if pending:
                app.pending_2fa.drop(pending["key"])
            if method == "POST":
                self.close_connection = True
            return self.send_bytes(303, "text/plain", b"", {"Location": "/login", "Set-Cookie": clear})
        keys = ["ip:" + self.source_ip(), "user:" + user["username"]]
        if app.two_factor_state(user) != "required":
            # 2FA was switched off for this account (or for everyone, or its
            # authenticator was removed) after the password was accepted: the
            # password is all that is asked of it now.
            app.pending_2fa.drop(pending["key"])
            if method == "POST":
                self.drain_body()
            return self.after_password(user, keys, extra_cookies=[clear])
        if method != "POST":
            return self.second_factor_page(200, pending, user)
        form = self.read_form()
        if not form["_form_ok"]:
            self.record_login(user["username"], "password", "failure", "not checked", "code form expired")
            return self.second_factor_page(400, pending, user, "The form had expired. Please try again.")
        wait = app.throttle.wait(keys)
        if wait:
            self.record_login(user["username"], "password", "failure", "not checked", "throttled (too many failures)")
            return self.second_factor_page(429, pending, user, "Too many failed attempts. Try again in %d seconds."
                                           % wait, {"Retry-After": str(wait)})
        code = form.get("code", "")[:16]
        if not app.users.accept_totp(user["id"], code):
            app.throttle.fail(keys)
            self.record_login(user["username"], "password", "failure", "failed", "wrong or reused code")
            if app.pending_2fa.failed(pending["key"]):
                return self.login_page(200, "Too many wrong codes. Please sign in again.", {"Set-Cookie": clear})
            return self.second_factor_page(200, pending, user, "That code is not right (or was already used). "
                                                               "Wait for the next one and try again.")
        app.pending_2fa.drop(pending["key"])
        app.throttle.clear(keys)
        self.record_login(user["username"], "password", "success", "passed")
        cookie, _ = self.start_session(user["id"], "user", "password")
        self.send_bytes(303, "text/plain", b"", {"Location": "/", "Set-Cookie": [cookie, clear]})

    # -- enrolment, once signed in ---------------------------------------------------

    def two_step_page(self, method):
        """GET/POST /two-step: the enrolment offer after a password sign-in
        for an account that has 2FA switched on but no authenticator yet. A
        new key is held in memory for this session (PendingEnrolments) and is
        stored only when a code confirms it; "Skip for now" just goes to the
        app. Anyone else is sent to the app."""
        app = self.app
        p = self.principal
        if p.kind != "user" or not p.session or app.two_factor_state(p.user) != "enrol":
            if method == "POST":
                self.drain_body()
            return self.send_bytes(303, "text/plain", b"", {"Location": "/"})
        key = p.session["key"]
        pending = app.pending_enrol.get(key, p.id)
        if method != "POST":
            pending = pending or app.pending_enrol.start(key, p.id)
            return self.two_step_form(200, pending, p.user)
        form = self.read_form()
        if not pending:
            return self.two_step_form(200, app.pending_enrol.start(key, p.id), p.user,
                                      "That key had expired. Here is a new one: add it again, then enter its code.")
        if not form["_form_ok"]:
            return self.two_step_form(400, pending, p.user, "The form had expired. Please try again.")
        if not app.users.enroll_totp(p.id, pending["secret"], form.get("code", "")[:16]):
            if app.pending_enrol.failed(key):
                return self.two_step_form(200, app.pending_enrol.start(key, p.id), p.user,
                                          "Too many wrong codes. Here is a new key: add it again, then enter its code.")
            return self.two_step_form(200, pending, p.user, "That code is not right. Check the key, wait for the "
                                                            "next code and try again.")
        app.pending_enrol.drop(key)
        self.log_message("2fa enrolled for account %s", p.id)
        self.audit("account-2fa-enrol", p.user["username"])
        self.send_bytes(303, "text/plain", b"", {"Location": "/"})

    def two_step_form(self, status, pending, user, message=""):
        esc = lambda v: html.escape(v, quote=True)  # noqa: E731
        secret = pending["secret"]
        fields = ENROLL_FIELDS % {"username": esc(user["username"]), "secret": esc(secret),
                                  "grouped": esc(totp.group(secret)),
                                  "uri": esc(totp.otpauth_uri(secret, user["username"]))}
        self.form_page(status, "set up two-step sign-in", "/two-step", fields, "Confirm", message, SKIP_LINK)

    # -- OpenID Connect (oidc.py) ------------------------------------------------------

    def oidc_start(self):
        app = self.app
        if not app.oidc.enabled:
            return self.send_error_json(404, "not found")
        try:
            url, state = app.oidc.start(self.headers.get("Host"))
        except oidc.OIDCError as e:
            self.log_message("oidc start failed: %s", e)
            self.record_login("", "oidc", "failure", reason="identity provider unreachable")
            app.admin.issue("oidc", "sign-in start failed: %s" % e)
            return self.login_page(502, "Authelia could not be reached. Please try again later.")
        self.send_bytes(303, "text/plain", b"", {
            "Location": url, "Set-Cookie": self.short_cookie("wl_oidc", state, oidc.PENDING_TTL)})

    def oidc_callback(self, query):
        """The provider sends the browser back here. The state must match
        this browser's cookie and a pending sign-in (single use); then the
        code is exchanged and the tokens verified (oidc.Client.finish), and
        the identity resolved to an account (UserStore.oidc_account)."""
        app = self.app
        if not app.oidc.enabled:
            return self.send_error_json(404, "not found")
        clear = {"Set-Cookie": self.short_cookie("wl_oidc", "", 0)}
        state = query.get("state", "")
        have = self.cookie("wl_oidc")
        if not state or not have or not hmac.compare_digest(state.encode("utf-8", "replace"), have.encode()):
            self.log_message("oidc callback refused: state missing or not this browser's")
            self.record_login("", "oidc", "failure", reason="state missing or not this browser's")
            app.oidc.take_pending(state)  # a state seen without its cookie is burned
            return self.login_page(400, GENERIC_OIDC_ERROR, clear)
        rec = app.oidc.take_pending(state)
        if rec is None:
            self.log_message("oidc callback refused: unknown, used or expired state")
            self.record_login("", "oidc", "failure", reason="unknown, used or expired state")
            return self.login_page(400, GENERIC_OIDC_ERROR, clear)
        if query.get("error"):
            self.log_message("oidc provider answered error=%s", query.get("error", "")[:100])
            self.record_login("", "oidc", "failure", reason="provider answered error=%s" % query.get("error", "")[:100])
            return self.login_page(400, "Sign-in with Authelia was cancelled or refused.", clear)
        try:
            claims = app.oidc.finish(rec, query.get("code", ""))
        except oidc.OIDCError as e:
            self.log_message("oidc sign-in failed: %s", e)
            self.record_login("", "oidc", "failure", reason="token exchange or verification failed")
            app.admin.issue("oidc", "sign-in failed: %s" % e)
            return self.login_page(502, GENERIC_OIDC_ERROR, clear)
        try:
            user, how = app.users.oidc_account(claims)
        except StoreError as e:
            self.log_message("oidc sign-in not mapped to an account: %s", e.message)
            self.record_login(claims.get("preferred_username") or "", "oidc", "failure",
                              reason="not mapped to an account: %s" % e.message)
            return self.login_page(e.status if e.status in (403, 409) else 400, e.message, clear)
        if user["disabled"]:
            self.record_login(user["username"], "oidc", "failure", reason="account disabled")
            return self.login_page(403, "That account is disabled.", clear)
        if how != "sub":
            self.log_message("oidc identity %s account %s (by %s)", "created as" if how == "created" else "linked to",
                             user["id"], how)
        self.record_login(user["username"], "oidc", "success", "at the identity provider")
        if how == "created":
            self.audit("account-create", user["username"], {"via": "oidc"}, principal=Principal("user", user))
        cookie, _ = self.start_session(user["id"], "user", "oidc")
        self.send_bytes(303, "text/plain", b"", {"Location": "/", "Set-Cookie": [cookie, clear["Set-Cookie"]]})

    def authenticate(self, username, password):
        """A Principal for good credentials, else None. An empty username
        means the shared break-glass password. Every path that looks up an
        account runs one scrypt verification, against a dummy hash when the
        account is unknown, disabled or has no password yet, so the time
        taken does not tell whether a username exists."""
        app = self.app
        if not username:
            if app.break_glass_active() and app.password_ok(password):
                return Principal("breakglass")
            return None
        user = app.users.by_username(username)
        usable = bool(user and user["pw_hash"] and not user["disabled"])
        stored = user["pw_hash"] if usable else auth.dummy_hash()
        ok = auth.verify_password(password, stored)
        if not (ok and usable):
            return None
        if auth.needs_rehash(user["pw_hash"]):
            try:
                app.users.set_password_hash(user["id"], auth.hash_password(password))
            except (StoreError, OSError):
                pass
        return Principal("user", user)

    def logout(self):
        """POST /logout from the page's form: the session's CSRF token rides
        in the form field "csrf" (or the X-Wanderlost header)."""
        sess = self.app.sessions.get(self.cookie_token())
        if sess:
            raw = self.read_body(4096).decode("utf-8", "replace")
            given = urllib.parse.parse_qs(raw).get("csrf", [""])[0] or self.headers.get("X-Wanderlost") or ""
            if not hmac.compare_digest(given.encode("utf-8", "replace"), sess["csrf"].encode()):
                return self.send_error_json(403, "missing or stale sign-out token (reload the page)")
            self.app.sessions.revoke(key=sess["key"])
        self.send_bytes(303, "text/plain", b"", {"Location": "/login", "Set-Cookie": self.clear_session_cookie()})

    def bootstrap(self, method):
        """The one-time first-admin form, only while no account exists. With
        the shared password set it needs a break-glass sign-in first (so an
        exposed server cannot be claimed by whoever arrives first); with no
        password the app is open anyway, and so is this page."""
        app = self.app
        if not app.users.is_empty():
            return self.send_error_json(404, "not found")
        if not self.password_allowed(for_setup=True):
            return self.local_only_refusal()
        p = self.require_user("/setup")
        if not p or not p.is_admin:
            return self.send_bytes(303, "text/plain", b"", {"Location": "/login"})
        values = {"username": "", "display_name": ""}
        if method != "POST":
            return self.form_page(200, "set up", "/setup", SETUP_FIELDS % dict(values, min=auth.MIN_PASSWORD),
                                  "Create admin account")
        form = self.read_form()
        values = {k: html.escape(form.get(k, "")[:80], quote=True) for k in values}
        fields = SETUP_FIELDS % dict(values, min=auth.MIN_PASSWORD)
        if not form["_form_ok"]:
            return self.form_page(400, "set up", "/setup", fields, "Create admin account",
                                  "The form had expired. Please try again.")
        try:
            pw = form.get("password", "")
            if pw != form.get("confirm", ""):
                raise StoreError(400, "the two passwords differ")
            auth.check_new_password(pw)
            user = app.users.create_first_admin(form.get("username", ""), form.get("display_name", ""),
                                                auth.hash_password(pw))
        except StoreError as e:
            return self.form_page(e.status, "set up", "/setup", fields, "Create admin account", e.message)
        app.setup.completed()  # marker written, arm file removed: setup never re-arms on its own
        self.audit("account-create", user["username"], {"is_admin": True, "first_admin": True}, principal=p)
        if p.session:
            app.sessions.revoke(key=p.session["key"])
        # The new admin is signed in on its password alone: 2FA is off on a
        # fresh install, and is never a condition of finishing setup (the
        # setup-complete marker above is already written, so a forced
        # authenticator step here would be a lockout if abandoned).
        return self.after_password(user, how="first-admin setup")

    def redeem(self, method):
        """Redeem a setup code (new account or password reset): set the
        password, burn the code, end the account's other sessions, then sign
        in as after any password (the code only for an enrolled account with
        2FA on; after_password)."""
        app = self.app
        script = '<script src="/static/js/redeem.js" defer></script>'
        fields = REDEEM_FIELDS % {"min": auth.MIN_PASSWORD}
        if not self.password_allowed():
            return self.local_only_refusal()
        if method != "POST":
            return self.form_page(200, "set your password", "/redeem", fields, "Set password", script=script)
        form = self.read_form()
        if not form["_form_ok"]:
            return self.form_page(400, "set your password", "/redeem", fields, "Set password",
                                  "The form had expired. Please try again.", script=script)
        keys = ["ip:" + self.source_ip()]
        wait = app.throttle.wait(keys)
        if wait:
            return self.form_page(429, "set your password", "/redeem", fields, "Set password",
                                  "Too many failed attempts. Try again in %d seconds." % wait, script=script,
                                  extra={"Retry-After": str(wait)})
        try:
            pw = form.get("password", "")
            if pw != form.get("confirm", ""):
                raise StoreError(400, "the two passwords differ")
            auth.check_new_password(pw)
            if not app.users.peek_token(form.get("token", "")):
                app.throttle.fail(keys)
                self.record_login("", "setup code", "failure", reason="setup code not valid")
                raise StoreError(400, "this setup code is not valid: it may have expired or been used already")
            user = app.users.redeem_token(form.get("token", ""), auth.hash_password(pw))
        except StoreError as e:
            return self.form_page(e.status, "set your password", "/redeem", fields, "Set password", e.message,
                                  script=script)
        app.sessions.revoke_user(user["id"])
        app.pending_2fa.drop_user(user["id"])
        self.audit("account-password-set", user["username"], {"via": "setup code"}, principal=Principal("user", user))
        return self.after_password(user, how="setup code")

    # -- static + files -----------------------------------------------------

    def static(self, rel):
        """A static file from memory (assets.py). A versioned URL with the
        current digest is immutable for a year; anything else (a plain
        /static/ URL, or an old digest from a page loaded before a deploy)
        is the current file with no-cache, revalidated by ETag (a 304)."""
        asset, immutable = static_tree().lookup(rel)
        if asset is None:
            return self.send_error_json(404, "not found")
        self.send_cached(asset.ctype, asset.body, asset.etag, assets.IMMUTABLE if immutable else assets.REVALIDATE,
                         gz=asset.gzipped(), vary=asset.compressible)

    def service_worker(self):
        """static/sw.js at /sw.js, with its cache version and precache list
        filled in. The version is a digest of every static file, so any
        change to the app's files changes the worker's bytes: the browser
        installs the new worker, which drops the old cache. It holds no
        user data, so it is served outside the sign-in like /static/."""
        tree = static_tree()
        version, files = static_manifest()
        body = tree.files["sw.js"].body.decode("utf-8")
        body = body.replace("__CACHE_VERSION__", version, 1)
        body = body.replace('["__PRECACHE__"]', json.dumps(["/"] + [tree.url(r) for r in files]), 1)
        self.send_bytes(200, "text/javascript; charset=utf-8", body.encode("utf-8"),
                        {"Cache-Control": "no-cache"}, compress=True)

    def index(self):
        """index.html with the saved theme on <html>, so the first paint
        already uses it (no flash of the default theme)."""
        tree = static_tree()
        page = assets.version_html(tree.files["index.html"].body.decode("utf-8"), tree)
        theme = self.app.store.settings_or_defaults()["theme"]
        page = page.replace('<html lang="en">', '<html lang="en" %s>' % settings.html_attributes(theme), 1)
        meta = '<meta name="wl-assets" content="%s">\n' % html.escape(json.dumps(page_assets(tree), separators=(",", ":")))
        page = page.replace("</head>", meta + "</head>", 1)
        body = page.encode("utf-8")
        # no-cache + a strong ETag: the browser keeps the page but asks each
        # time, and an unchanged page costs a 304 (perf pass, Dec 4). Private:
        # it is only sent signed in.
        etag = '"%s"' % hashlib.sha256(body).hexdigest()[:20]
        gz = assets.gzip_bytes(body) if len(body) >= assets.GZIP_MIN else None
        self.send_cached("text/html; charset=utf-8", body, etag, "private, no-cache", gz=gz, vary=True)

    def serve_file(self, rest):
        """GET /files/<slug>/<images|attachments>/<name>: the stored file.
        GET /files/<slug>/thumb/images/<name>: its grid thumbnail (O2, see
        thumbs.py), or the stored file itself when it has none. Same
        sign-in, role and headers either way; the original is never changed."""
        slug, _, rel = rest.partition("/")
        thumb = rel.startswith(THUMB_PREFIX)
        if thumb:
            rel = rel[len(THUMB_PREFIX):]
        self.require_trip_role(slug, "viewer")
        path = self.app.store.file_path(slug, rel)
        ext = os.path.splitext(path)[1].lower()
        if ext not in UPLOAD_TYPES or not os.path.isfile(path) or (thumb and ext not in IMAGE_EXTS):
            raise StoreError(404, "no such file")
        headers = {"Cache-Control": "private, max-age=300",
                   "Content-Disposition": "inline"}
        if ext == ".pdf":
            # A PDF is a document: served inline from this origin, it
            # must not be able to run script here (security sweep F9).
            headers["Content-Security-Policy"] = "sandbox"
        body = None
        if thumb:
            body, etag = self.app.store.thumbs.get(slug, rel, path)
            ctype = "image/jpeg" if body is not None else UPLOAD_TYPES[ext][0]
        if body is None:
            # A validator, so a revalidation after the 5 minutes is a 304
            # rather than the whole photo again (perf pass, Dec 4).
            st = os.stat(path)
            etag = '"f%x-%x"' % (st.st_size, st.st_mtime_ns)
            ctype = UPLOAD_TYPES[ext][0]
        if assets.etag_matches(self.headers.get("If-None-Match"), etag):
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", headers["Cache-Control"])
            self.end_headers()
            return
        headers["ETag"] = etag
        if body is None:
            with open(path, "rb") as f:
                body = f.read()
        self.send_bytes(200, ctype, body, headers)

    # -- share links (U4; see sharelink.py) ------------------------------------

    def shared(self, method, rest):
        """GET /s/<token>            the trip's read-only page
        GET /s/<token>/img/<name>  a cover or itinerary photo of that trip
        GET /s/_/<asset>           the page's script, styles and Leaflet

        Reads only: no session, no cookies, no principal, nothing written
        (the trip is loaded without persisting normalisation). Anything else
        under /s/ (unknown, expired or revoked token, another file, another
        method) gets the one generic not-found answer."""
        if method != "GET":
            self.close_connection = True  # the body, if any, is not read
            return self.share_send(405, "text/plain; charset=utf-8", b"method not allowed",
                                   {"Allow": "GET, HEAD"})
        parts = rest.split("/")
        if len(parts) == 2 and parts[0] == sharelink.ASSET_PREFIX and parts[1] in sharelink.ASSETS:
            rel = sharelink.ASSETS[parts[1]]
            path = os.path.join(STATIC_DIR, rel)
            ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype == "application/javascript":
                ctype += "; charset=utf-8"
            with open(path, "rb") as f:
                return self.share_send(200, ctype, f.read())
        if len(parts) not in (1, 3) or (len(parts) == 3 and parts[1] not in ("img", "thumb")):
            return self.share_gone()
        slug = sharelink.resolve(self.app.store, parts[0])
        if slug is None:
            return self.share_gone()
        try:
            # Read only (O1): the page and the image checks never change it.
            trip = self.app.store.peek(slug, persist=False)
        except StoreError:
            return self.share_gone()
        if len(parts) == 1:
            page = sharelink.render(trip, parts[0], self.app.config.basemaps["streets"])
            return self.share_send(200, "text/html; charset=utf-8", page.encode("utf-8"))
        rel = "images/" + parts[2]
        if rel not in sharelink.allowed_images(trip):
            return self.share_gone()
        try:
            path = self.app.store.file_path(slug, rel)
        except StoreError:
            return self.share_gone()
        ext = os.path.splitext(path)[1].lower()
        if ext not in IMAGE_EXTS or not os.path.isfile(path):
            return self.share_gone()
        # O3: photo names are unique per upload and never rewritten, but a
        # file can still be edited by hand, and a link can be revoked, so
        # not immutable: 5 minutes, then a revalidation that runs the token
        # check again (a revoked link gets the 404) and costs a 304, not the
        # photo, when nothing changed. The page itself stays no-store.
        body = None
        if parts[1] == "thumb":
            # The grid thumbnail (thumbs.py): its own metadata is already
            # removed and it carries only an Orientation tag.
            body, etag = self.app.store.thumbs.get(slug, rel, path)
            ctype = "image/jpeg"
        if body is None:
            st = os.stat(path)
            etag = '"s%x-%x-%x"' % (st.st_ino, st.st_size, st.st_mtime_ns)
            ctype = UPLOAD_TYPES[ext][0]
        cache = {"Cache-Control": "private, max-age=300", "ETag": etag}
        if assets.etag_matches(self.headers.get("If-None-Match"), etag):
            self.send_response(304)
            for k, v in dict(sharelink.SHARE_HEADERS, **cache).items():
                self.send_header(k, v)
            self.end_headers()
            return
        if body is None:
            with open(path, "rb") as f:
                # Audit L3: a share-link viewer gets the photo without its
                # EXIF/XMP (GPS, capture time, device). The stored file is
                # never changed; signed-in viewers (serve_file) get it as stored.
                body = imgmeta.strip(f.read())
        return self.share_send(200, ctype, body, dict(cache, **{"Content-Disposition": "inline"}))

    def share_send(self, status, ctype, body, extra=None):
        h = dict(sharelink.SHARE_HEADERS)
        h["Content-Security-Policy"] = self.app.share_csp
        h["X-Frame-Options"] = "DENY"
        h.update(extra or {})
        self.send_bytes(status, ctype, body, h)

    def share_gone(self):
        """The one answer for every link that does not work, whatever the
        reason: same status, same bytes, same headers."""
        self.share_send(404, "text/html; charset=utf-8", sharelink.NOT_FOUND_PAGE)

    def share_link_api(self, method, slug):
        """The owner's controls. GET: the link's state (never the hash).
        POST {expires_days: 7 | 30 | null}: a new link, replacing the old;
        the reply carries the token, the only time it is ever sent.
        DELETE: revoke. Owner or admin (trip_route_minimum)."""
        store = self.app.store
        if method == "GET":
            meta, _ = store.load_meta(slug)
            return self.send_json(200, self.share_link_view(meta))
        if method == "POST":
            data = self.read_json()
            if not isinstance(data, dict):
                raise StoreError(400, "expected a JSON object")
            days = sharelink.expiry_days(data.get("expires_days", "default"))
            meta, token = store.update_meta(slug, lambda m: sharelink.mint(m, self.principal.id, days))
            view = self.share_link_view(meta)
            self.log(slug, "share-link", None, "share_link", None, view["expires_at"] or "no expiry")
            self.audit("share-link-create", slug, {"expires_at": view["expires_at"]})
            return self.send_json(201, dict(view, token=token, path="/s/" + token))
        if method == "DELETE":
            meta, revoked = store.update_meta(slug, sharelink.revoke)
            if revoked:
                self.log(slug, "share-link-revoke", None, "share_link", "active", "revoked")
                self.audit("share-link-revoke", slug)
            return self.send_json(200, self.share_link_view(meta))
        raise StoreError(405, "method not allowed")

    def share_link_view(self, meta):
        st = sharelink.state(meta)
        if st.get("created_by"):
            st["created_by_name"] = self.app.display_name(st["created_by"])
        st.setdefault("expires_at", None)
        st["expiry_choices"] = list(sharelink.EXPIRY_CHOICES)
        st["default_expiry"] = sharelink.DEFAULT_EXPIRY_DAYS
        return st

    # -- API ----------------------------------------------------------------

    def api(self, method, parts, query):
        store = self.app.store
        cfg = self.app.config
        p = self.principal
        if parts[0] == "me":
            return self.me_api(method, parts[1:])
        if parts[0] == "users":
            return self.users_api(method, parts[1:])
        if parts == ["config"] and method == "GET":
            return self.send_json(200, {
                "version": __version__, "password": bool(cfg.password),
                "tile_url": cfg.tile_url, "tile_attribution": cfg.tile_attribution,
                "max_upload": cfg.max_upload, "max_import": cfg.max_import,
                "upload_types": sorted(UPLOAD_TYPES), "image_types": list(IMAGE_EXTS),
                "photo_source": photos.source_name(cfg.google_key),
                "place_source": places.provider_name(cfg.google_key),
                "basemaps": cfg.basemaps, "immich": self.app.immich.configured})
        if parts == ["settings"]:
            if method == "GET":
                return self.send_json(200, store.load_settings())
            if method == "PUT":
                # App-wide: theme and categories are everyone's, and "auth"
                # decides who can sign in. Admins only.
                self.require_admin()
                data = self.read_json()
                result = self.update_settings(data)
                self.audit("settings-change", "settings", settings_detail(data))
                return self.send_json(200, result)
            raise StoreError(405, "method not allowed")
        if parts == ["settings", "categories", "rename"] and method == "POST":
            self.require_admin()  # it rewrites entries in every trip
            data = self.read_json()
            if not isinstance(data, dict):
                raise StoreError(400, "expected a JSON object")
            result = store.rename_category(data.get("from"), data.get("to"), by=p.id)
            self.audit("settings-category-rename", "categories",
                       {"from": adminlog.short(str(data.get("from")), 60), "to": adminlog.short(str(data.get("to")), 60)})
            return self.send_json(200, result)
        if parts[0] == "places":
            return self.places_api(method, parts[1:], query)
        if parts == ["search"]:
            if method != "GET":
                raise StoreError(405, "method not allowed")
            return self.send_json(200, search.search(store, query.get("q", ""), allowed=self.can_see))
        if parts == ["import"] and method == "POST":
            return self.import_trip()
        if parts == ["backup"] and method == "GET":
            self.require_admin()  # every trip, and users.json
            name = archive.backup_name()
            self.audit("backup-download", name + ".zip")
            return self.send_stream("application/zip", name + ".zip",
                                    lambda out: archive.write_backup_zip(store, out, name))
        if parts == ["sample"] and method == "POST":
            from .sample import create_sample
            trip = create_sample(store)
            self.claim(trip["slug"], "create-trip")
            return self.send_json(201, trip)
        if parts[0] == "fx":
            return self.fx_api(method, parts[1:])
        if parts[0] == "immich":
            return self.immich_api(method, parts[1:], query)
        if parts[0] == "flights":
            return self.flights_api(method, parts[1:])
        if parts[0] == "flightlog":
            return self.flightlog_api(method, parts[1:])
        if parts[0] == "jobs":
            self.require_admin()  # app-wide schedules; the photo sync touches every trip
            return self.jobs_api(method, parts[1:])
        if parts[0] == "admin":
            self.require_admin()  # sign-ins with IP addresses, the audit trail, server health
            if parts[1:] == ["auth"]:
                return self.auth_settings_api(method)
            return self.admin_api(method, parts[1:])
        if parts[0] == "trash":
            self.require_admin()  # app-wide: every account's deleted trips
            return self.trash_api(method, parts[1:])
        if parts[0] != "trips":
            raise StoreError(404, "not found")
        if len(parts) == 1:
            if method == "GET":
                return self.send_json(200, {"trips": self.visible_trips()})
            if method == "POST":
                trip = store.create_trip(self.read_json(), owner_id=p.id if p.kind == "user" else None)
                self.log(trip["slug"], "create-trip")
                self.audit("trip-create", trip["slug"], {"via": "new"})
                start_auto_cover(self.app, trip["slug"], trip["name"])
                return self.send_json(201, trip)
            raise StoreError(405, "method not allowed")
        slug = parts[1]
        rest = parts[2:]
        # The trip permission check, for every route under /api/trips/<slug>,
        # before anything is read or written: reads need viewer, writes
        # editor, and deleting or sharing the owner (admins pass every check).
        role = self.require_trip_role(slug, trip_route_minimum(method, rest))
        if rest and rest[0] in ("access", "transfer", "leave", "activity"):
            return self.trip_access_api(method, slug, rest, role)
        if rest == ["share-link"]:
            return self.share_link_api(method, slug)
        if rest == ["presence"]:
            return self.presence(method, slug)
        if rest == ["events"] and method == "GET":
            return self.events(slug)
        if not rest:
            if method == "GET":
                return self.send_json(200, store.load(slug))
            if method == "PATCH":
                data = self.read_json()
                base_version, base = save_base(data)
                changes, report = {}, []

                def patch(trip):
                    old = trip["cover"]["file"] if trip.get("cover") else None
                    fields, merge = store.check_save(slug, "trip", trip, data, base_version, base)
                    report.append(merge)
                    before = snapshot(trip, fields)
                    apply_fields("trip", trip, fields)
                    changes.update(changed(before, trip))
                    return old if old and trip["cover"] is None else None
                trip, removed = self.mutate(slug, patch)
                if removed:
                    store.remove_files(slug, [removed])
                self.log_changes(slug, None, changes, trip.get("record_version"))
                merge = self.merge_body(report[0])
                # The reply is the trip, as before; "merge" only after a merge.
                return self.send_json(200, dict(trip, merge=merge) if merge else trip)
            if method == "DELETE":
                store.delete_trip(slug, by=p.id)
                self.audit("trip-delete", slug)
                return self.send_json(200, {"deleted": slug})
            raise StoreError(405, "method not allowed")
        if rest == ["days"] and method == "POST":
            return self.create_item(slug, "day", None, self.read_json())
        if len(rest) == 3 and rest[0] == "days" and rest[2] == "entries" and method == "POST":
            return self.create_item(slug, "entry", rest[1], self.read_json())
        if len(rest) == 1 and rest[0] in NEW_ITEM and method == "POST":
            return self.create_item(slug, NEW_ITEM[rest[0]], None, self.read_json())
        if len(rest) == 2 and rest[0] == "items":
            if method == "PATCH":
                return self.patch_item(slug, rest[1], self.read_json())
            if method == "DELETE":
                return self.delete_item(slug, rest[1], query_version(query))
            raise StoreError(405, "method not allowed")
        if len(rest) == 3 and rest[0] == "days" and rest[2] == "duplicate" and method == "POST":
            self.drain_body()
            trip, item = store.duplicate_day(slug, rest[1], by=p.id)
            self.log(slug, "duplicate", item["id"], "day", rest[1], item["id"])
            return self.send_json(201, {"trip": trip, "item": item})
        if rest == ["export"] and method == "GET":
            store.load(slug)  # a 404 / 422 here, before the download starts
            name = "wanderlost-trip-%s-%s.zip" % (slug, time.strftime("%Y-%m-%d"))
            self.audit("trip-export", slug)
            return self.send_stream("application/zip", name, lambda out: archive.write_trip_zip(store, slug, out))
        if rest == ["calendar.ics"] and method == "GET":
            body = ics.trip_calendar(store.load(slug)).encode("utf-8")
            return self.send_bytes(200, "text/calendar; charset=utf-8", body, {
                "Cache-Control": "no-store",
                "Content-Disposition": 'attachment; filename="%s"' % ics.filename(slug)})
        if rest == ["shift-dates"] and method == "POST":
            return self.shift_dates(slug, self.read_json())
        if rest == ["move"] and method == "POST":
            return self.move_item(slug, self.read_json())
        if rest == ["upload"] and method == "POST":
            return self.upload(slug, query)
        if rest == ["fetch-photos"] and method == "POST":
            self.drain_body()
            return self.sync_photos(slug)
        if len(rest) == 3 and rest[0] == "entries" and rest[2] == "fetch-photos" and method == "POST":
            self.drain_body()
            return self.fetch_entry_photos(slug, rest[1])
        if len(rest) == 3 and rest[0] == "entries" and rest[2] == "fetch-description" and method == "POST":
            return self.fetch_description(slug, rest[1], self.read_json())
        if len(rest) == 3 and rest[0] == "entries" and rest[2] == "immich-photos" and method == "POST":
            return self.add_immich_photos(slug, rest[1], self.read_json())
        raise StoreError(404, "not found")

    # -- presence and live updates (U2; see live.py) ----------------------------

    def presence(self, method, slug):
        """POST {focus}: renew the caller's lease, answer the viewers.
        GET: the viewers. Viewer access is checked by the caller (api())."""
        app = self.app
        p = self.principal
        allowed = lambda uid: app.may_view(slug, uid)  # noqa: E731
        if method == "GET":
            return self.send_json(200, {"viewers": app.live.viewers(slug, allowed)})
        if method != "POST":
            raise StoreError(405, "method not allowed")
        data = self.read_json()
        if not isinstance(data, dict):
            raise StoreError(400, "expected a JSON object")
        viewers = app.live.heartbeat(slug, p.id, p.describe()["display_name"], data.get("focus"), allowed)
        self.send_json(200, {"viewers": viewers, "ttl": app.live.ttl, "heartbeat": live.HEARTBEAT})

    def stream_allowed(self, slug):
        """Is the stream's principal still signed in, still the same, and
        still at least a viewer of the trip? Checked before every frame, so
        sign-out, a disabled account or a removed share ends the stream. It
        does not touch the session's idle clock: an open stream alone does
        not keep a session alive."""
        try:
            p = self.require_user("/api/", touch=False)
            return bool(p) and p.id == self.principal.id and trip_role_for(self.app, p, slug) is not None
        except StoreError:
            return False

    def events(self, slug):
        """GET .../events: a Server-Sent Events stream for the trip.

        The response has no length and Connection: close, so it ends when
        either side closes. The thread waits on its subscription's queue for
        up to the hub's keepalive interval: an event is written as it comes,
        silence becomes a ": keepalive" comment. Before each write the access
        is checked again and the socket is checked for a closed peer; a write
        to a gone client fails with a connection error. Every way out runs
        the same finally: unsubscribe, quietly (no traceback, no 500)."""
        app = self.app
        sub = app.live.subscribe(slug, self.principal.id)
        if sub is None:
            raise StoreError(503, "too many live update streams are open")
        try:
            self.send_response(200)
            for k, v in (("Content-Type", "text/event-stream; charset=utf-8"), ("Cache-Control", "no-store"),
                         ("Connection", "close"), ("X-Accel-Buffering", "no"),  # nginx: do not buffer
                         ("X-Content-Type-Options", "nosniff"), ("Content-Security-Policy", app.csp),
                         ("X-Frame-Options", "SAMEORIGIN"), ("Referrer-Policy", "strict-origin-when-cross-origin")):
                self.send_header(k, v)
            self.end_headers()
            self.close_connection = True
            if self.command == "HEAD":
                return
            viewers = app.live.viewers(slug, lambda uid: app.may_view(slug, uid))
            self.wfile.write(b"retry: 5000\n\n" + live.sse("presence", {"viewers": viewers}))
            self.wfile.flush()
            while True:
                frame = sub.next(app.live.keepalive)
                if frame is None or peer_closed(self.connection) or not self.stream_allowed(slug):
                    break
                self.wfile.write(frame or live.KEEPALIVE_FRAME)
                self.wfile.flush()
        except (OSError, ValueError):
            pass  # the client went away (broken pipe, reset, closed file)
        finally:
            app.live.unsubscribe(sub)

    def places_api(self, method, rest, query):
        """Read-only place search (see places.py). The Google key, when set,
        is used here on the server and never appears in an answer."""
        with adminlog.context("place " + (rest[0] if rest else "search")[:20]):
            return self._places_api(method, rest, query)

    def _places_api(self, method, rest, query):
        if method != "GET":
            raise StoreError(405, "method not allowed")
        key = self.app.config.google_key
        lang = query.get("lang", "")
        try:
            if rest == ["search"]:
                near = query_point(query, required=False)
                found = places.search_places(query.get("q", ""), near, key,
                                             nearby=query.get("nearby") in ("1", "true"), lang=lang)
                return self.send_json(200, {"provider": places.provider_name(key), "results": found})
            if rest == ["reverse"]:
                lat, lng = query_point(query, required=True)
                return self.send_json(200, {"provider": places.provider_name(key),
                                            "result": places.reverse_geocode(lat, lng, key, lang)})
            if rest == ["details"]:
                return self.send_json(200, {"provider": places.provider_name(key),
                                            "result": places.place_details(query.get("id", ""), key, lang)})
        except places.PlaceError as e:
            raise StoreError(e.status, str(e))
        except StoreError:
            raise
        except Exception as e:  # an answer shaped unlike the documented API
            sys.stderr.write("place search failed: %s\n" % type(e).__name__)
            raise StoreError(502, "the place search service sent an unexpected answer")
        raise StoreError(404, "not found")

    def shift_dates(self, slug, data):
        """Move the trip's dates and every dated item by `days` (may be negative)."""
        n = data.get("days") if isinstance(data, dict) else None
        if not isinstance(n, int) or isinstance(n, bool) or abs(n) > MAX_SHIFT_DAYS:
            raise StoreError(400, "days must be a whole number of days between -%d and %d" % (MAX_SHIFT_DAYS, MAX_SHIFT_DAYS))
        trip, count = self.mutate(slug, lambda t: shift_trip_dates(t, n))
        self.log(slug, "shift-dates", None, "days", None, n)
        self.send_json(200, {"trip": trip, "shifted": count})

    def flights_api(self, method, parts):
        """The Flights tab's data (phase E1). Tracked flights live in
        DATA_DIR/flights, auto-registered from trips on read; live status
        only when a FlightAware key is configured. Any account may add a
        flight by hand (add_flight; it is theirs); refresh and delete are the
        admin's: a refresh spends real lookup quota."""
        app = self.app
        fstore = flights.FlightStore(app.store.root)
        now = scheduler.now_local()
        stamp = now.replace(microsecond=0).isoformat()
        if parts == []:
            if method == "GET":
                flights.sync_from_trips(app.store, fstore, now=stamp)
                # The same visibility rule as /api/flightlog (flight_visible).
                return self.send_json(200, {"configured": bool(app.config.flightaware_key),
                                            "flights": self.visible_flights(fstore)})
            if method == "POST":
                return self.add_flight(fstore, now, stamp)
            raise StoreError(405, "method not allowed")
        if parts == ["export"]:
            # The flight records the caller may see, as stored (a backup:
            # per-owner records the list shadows or supersedes ride along),
            # streamed to the client: nothing is written under DATA_DIR.
            if method != "GET":
                raise StoreError(405, "method not allowed")
            flights.sync_from_trips(app.store, fstore, now=stamp)
            visible = [r for r in fstore.list() if self.flight_visible(r)]
            self.audit("flights-export", archive.flights_name(now), {"flights": len(visible)})
            return self.send_stream("application/zip", archive.flights_name(now),
                                    lambda out: archive.write_flights_zip(visible, out, now))
        if parts == ["import"]:
            if method != "POST":
                raise StoreError(405, "method not allowed")
            return self.import_flights(fstore)
        if len(parts) == 1 and method == "DELETE":
            return self.delete_flight(fstore, parts[0])
        if len(parts) == 2 and parts[1] == "refresh" and method == "POST":
            self.require_admin()
            rec = fstore.get(parts[0])
            if rec is None:
                raise StoreError(404, "no such tracked flight")
            if not app.config.flightaware_key:
                raise StoreError(400, "flight tracking is not configured (no FlightAware key)")
            provider = flights.FlightAwareProvider(app.config.flightaware_key)
            used, msg = flights.refresh_record(fstore, provider, rec, now)
            return self.send_json(200, {"flight": fstore.get(parts[0]), "message": msg, "lookups": used})
        if len(parts) == 2 and parts[1] == "travelers":
            if method != "POST":
                raise StoreError(405, "method not allowed")
            return self.update_flight_travelers(fstore, parts[0])
        if len(parts) == 2 and parts[1] == "confirmation":
            if method != "POST":
                raise StoreError(405, "method not allowed")
            return self.update_flight_confirmation(fstore, parts[0])
        raise StoreError(404, "not found")

    def flight_visible(self, rec):
        """Who sees a tracked flight record (audit M1, 2026-12-07). A trip
        sync record (no owner, a trip link): whoever may open that trip; a
        deleted trip's flight stays hidden. A record with an owner (hand-
        added or imported, per-owner or from before per-owner ids): its
        owner, and admins, who see every trip too; a trip link on such a
        record grants nothing. Hand-added records from before accounts
        owned them carry neither and show to everyone, as before."""
        owner = rec.get("owner")
        if owner:
            return owner == self.principal.id or self.principal.is_admin
        link = rec.get("trip") or {}
        if link.get("slug"):
            try:
                return self.trip_role(link["slug"]) is not None
            except StoreError:   # no such trip here
                return False
        return True

    def visible_flights(self, fstore):
        """The Flights list for the caller: the shared records they may see,
        then their per-owner records, less any whose flight is already in
        the list, each shown with the shared record's live data once AeroAPI
        has filled it (flights.superseding: the per-owner file is kept)."""
        records = fstore.list()
        by_id = {r["id"]: r for r in records}
        out = [r for r in records if not flights.is_owned(r) and self.flight_visible(r)]
        listed = {r["id"] for r in out}
        for r in records:
            if flights.is_owned(r) and self.flight_visible(r):
                base = flights.base_id(r["id"])
                if base not in listed:
                    out.append(flights.superseding(r, by_id.get(base)))
        return [dict(r, travelers=list(r.get("travelers") or []),
                     confirmation=r.get("confirmation") if isinstance(r.get("confirmation"), str) else "")
                for r in out]

    def _flight_owner_id(self, rec):
        if rec.get("owner"):
            return rec["owner"]
        slug = (rec.get("trip") or {}).get("slug")
        if slug:
            try:
                meta, _ = self.app.store.load_meta(slug)
            except StoreError:
                return None
            return meta["owner_id"] or self.app.users.first_admin_id()
        return None

    def _is_flight_owner(self, rec):
        if self.principal.is_admin:
            return True
        owner_id = self._flight_owner_id(rec)
        return owner_id is not None and self.principal.id == owner_id

    def _can_user_see_flight(self, rec, uid):
        owner_id = self._flight_owner_id(rec)
        if owner_id is not None and uid == owner_id:
            return True
        if self.principal.is_admin and uid == self.principal.id:
            return True
        u = self.app.users.get(uid)
        if not u or u.get("disabled"):
            return False
        if u.get("is_admin"):
            return True
        if rec.get("owner"):
            return uid == rec["owner"]
        slug = (rec.get("trip") or {}).get("slug")
        if slug:
            try:
                meta, _ = self.app.store.load_meta(slug)
            except StoreError:
                return False
            trip_owner = meta["owner_id"] or self.app.users.first_admin_id()
            return uid == trip_owner or uid in meta["acl"]
        return True

    def _traveler_candidates(self, rec):
        return [
            {"id": u["id"], "name": u.get("display_name") or u.get("username") or u["id"]}
            for u in self.app.users.all()
            if not u.get("disabled") and self._can_user_see_flight(rec, u["id"])
        ]

    def _flight_removal_refused(self, rec):
        """Why the caller may not remove tracked flight `rec`, as a
        StoreError, or None when they may. A record the caller cannot see
        is a 404, exactly as for a missing one (audit M1/L2: another
        account's flight is never confirmed to exist). One they see but do
        not own (a trip collaborator on the trip's flight) is a 403. The
        shared record of a flight that a trip still carries is a 409: the
        trip is its source, the next read would register it again, and the
        trip's own flight is what to remove. Admins may remove any record
        (the earlier admin-only route; a shared one is re-registered)."""
        if self.principal.is_admin:
            return None
        if not self.flight_visible(rec):
            return StoreError(404, "no such tracked flight")
        if not self._is_flight_owner(rec):
            return StoreError(403, "only the flight's owner can remove it")
        if not flights.is_owned(rec) and flights.on_a_trip(self.app.store, rec["id"]):
            return StoreError(409, TRIP_FLIGHT_REMOVE_MESSAGE)
        return None

    def delete_flight(self, fstore, fid):
        """DELETE /api/flights/<id>: remove a tracked flight record (see
        _flight_removal_refused for who may). Nothing points at a record
        (a trip flight names no tracked id; the Flights list and log look
        records up by flight), so removing the file leaves no reference
        behind. A watch pass that listed it skips it, and a lookup already
        in flight does not write it back (FlightStore.update)."""
        rec = fstore.get(fid)
        if rec is None:
            raise StoreError(404, "no such tracked flight")
        refused = self._flight_removal_refused(rec)
        if refused is not None:
            raise refused
        if not fstore.delete(fid):
            raise StoreError(404, "no such tracked flight")
        self.audit("flight-delete", fid)
        return self.send_json(200, {"ok": True, "deleted": fid})

    def update_flight_travelers(self, fstore, fid):
        """POST /api/flights/<id>/travelers: replace the flight's travelers
        list (owner) or update only the caller's own entry (non-owner)."""
        rec = fstore.get(fid)
        if rec is None or not self.flight_visible(rec):
            raise StoreError(404, "no such tracked flight")
        data = self.read_json()
        if not isinstance(data, list):
            raise StoreError(400, "travelers must be a JSON list")
        normalized = []
        for item in data:
            try:
                clean = flights.clean_traveler_fields(item)
            except ValueError as e:
                raise StoreError(400, str(e))
            uid = clean["user"]
            if uid is not None and not self._can_user_see_flight(rec, uid):
                raise StoreError(400, "traveler user cannot see this flight")
            normalized.append(clean)
        with flights._LOCK:
            rec = fstore.get(fid)
            if rec is None or not self.flight_visible(rec):
                raise StoreError(404, "no such tracked flight")
            if not self._is_flight_owner(rec):
                stored = [flights.clean_stored_traveler(x) for x in (rec.get("travelers") or [])]
                if len(normalized) != len(stored):
                    raise StoreError(403, "only the flight's owner can add or remove travelers")
                for cur, new in zip(stored, normalized):
                    if cur["user"] == self.principal.id:
                        if new["user"] != self.principal.id:
                            raise StoreError(403, "you can only change your own traveler details")
                    elif new != cur:
                        raise StoreError(403, "only the flight's owner can change other travelers")
            rec["travelers"] = normalized
            fstore.put(rec)
        self.audit("flight-travelers", fid, {"count": len(normalized)})
        return self.send_json(200, {"flight": rec, "travelers": normalized})

    def update_flight_confirmation(self, fstore, fid):
        """POST /api/flights/<id>/confirmation {"confirmation": str}: set or
        ("" ) clear the flight's booking code. Owner only; a flight the
        caller cannot see answers as an unknown one."""
        rec = fstore.get(fid)
        if rec is None or not self.flight_visible(rec):
            raise StoreError(404, "no such tracked flight")
        data = self.read_json()
        if not isinstance(data, dict) or "confirmation" not in data:
            raise StoreError(400, "confirmation must be a JSON object with a confirmation string")
        try:
            code = flights.clean_confirmation(data["confirmation"])
        except ValueError as e:
            raise StoreError(400, str(e))
        with flights._LOCK:
            rec = fstore.get(fid)
            if rec is None or not self.flight_visible(rec):
                raise StoreError(404, "no such tracked flight")
            if not self._is_flight_owner(rec):
                raise StoreError(403, "only the flight's owner can change its confirmation code")
            rec["confirmation"] = code
            fstore.put(rec)
        self.audit("flight-confirmation", fid, {"set": bool(code)})
        return self.send_json(200, {"flight": rec, "confirmation": code})

    def add_flight(self, fstore, now, stamp):
        """POST /api/flights: track a flight that is not on a trip, owned by
        the caller. Body: {flight: "AA 123" | "AAL123"} (or the older
        {airline, flight_number}), date (local departure, YYYY-MM-DD), and
        optionally origin, destination (IATA) and dep_time, arr_time (HH:MM
        at each airport). The record is the caller's own, at its per-owner
        id (audit M1): it never takes the flight's shared id, so it cannot
        block or stand in for anyone's trip flight. Idempotent on ident +
        date for what the caller can see: their own record, or a flight
        they already see (on a trip), comes back with already_tracked. A
        flight only another account tracks is invisible here: the answer
        is the same as for an untracked one (audit L2). Inside the live
        window the normal lookup runs (same caps and counter as every other
        lookup); outside it, or when no lookup filled it, the hand-entered
        times become the snapshot."""
        app = self.app
        data = self.read_json()
        if not isinstance(data, dict):
            raise StoreError(400, "expected a JSON object")
        text = str(data.get("flight") or "").strip()
        if text:
            parsed = flights.parse_flight(text)
            if not parsed:
                raise StoreError(400, "write the flight as an airline code and number, like AA 123 or AAL123")
            airline, number = parsed
        else:
            airline = str(data.get("airline") or "").strip()
            number = str(data.get("flight_number") or "").strip()
        date = str(data.get("date") or "").strip()
        ident = flights.build_ident(airline, number)
        if not ident:
            raise StoreError(400, "an airline and a flight number are required")
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date) or flights._parse_date(date) is None:
            raise StoreError(400, "a date (YYYY-MM-DD) is required")
        ends = {}
        for k in ("origin", "destination"):
            v = str(data.get(k) or "").strip().upper()
            if v and not re.fullmatch(r"[A-Z]{3}", v):
                raise StoreError(400, "%s must be a three-letter airport code" % k)
            ends[k] = v
        dep = str(data.get("dep_time") or "").strip()
        arr = str(data.get("arr_time") or "").strip()
        try:
            dep_utc, arr_utc = flights.hand_times(date, ends["origin"], ends["destination"], dep, arr)
        except ValueError as e:
            raise StoreError(400, str(e))
        rec = flights.new_record(ident, date, airline=airline, flight_number=number,
                                 origin=ends["origin"], destination=ends["destination"],
                                 manual=True, now=stamp)
        base = rec["id"]
        rec["id"] = flights.owned_id(base, self.principal.id)
        rec["owner"] = self.principal.id
        rec["source"] = "hand"
        # Trips first, so a flight that is on one of the caller's trips but
        # not yet registered is found as the trip's record (the trip link
        # stays the source) rather than added here as a hand-added one.
        flights.sync_from_trips(app.store, fstore, now=stamp)
        shared = fstore.get(base)
        if shared is not None and self.flight_visible(shared):
            from_trip = bool((shared.get("trip") or {}).get("slug"))
            return self.send_json(200, {
                "flight": shared, "already_tracked": True, "from_trip": from_trip,
                "message": ("Already tracked from a trip — the trip's flight stays the source"
                            if from_trip else "Already tracked")})
        existing = fstore.add(rec)
        if existing is not None:
            return self.send_json(200, {
                "flight": flights.superseding(existing, shared), "already_tracked": True,
                "from_trip": False, "message": "Already tracked"})
        message = "Added"
        state = flights.window_state(date, now)
        if state is None and app.config.flightaware_key:
            provider = flights.FlightAwareProvider(app.config.flightaware_key)
            _used, message = flights.refresh_record(fstore, provider, rec, now)
        elif state is not None:
            rec["lookup_note"] = flights.window_note(state)
        if not rec.get("snapshot") and (dep_utc or arr_utc):
            rec["snapshot"] = flights.hand_snapshot(rec, dep_utc, arr_utc, now)
            rec["lookup_note"] = flights.HAND_NOTE if state is not None else flights.HAND_NOTE_UNTRACKED
        fstore.put(rec)
        self.audit("flight-add", base, {"ident": ident, "date": date})
        return self.send_json(201, {"flight": rec, "already_tracked": False, "from_trip": False,
                                    "message": message})

    def flightlog_api(self, method, parts):
        """Claude's Flights subtab (phase E2): read-only. The list with its
        stats, and one flight's detail, derived from the trips the caller
        may open and the tracked-flight store. No lookups happen here —
        live status comes only from the shared flights path (flights.py:
        the flight-watch job and POST /api/flights/<id>/refresh)."""
        if method != "GET":
            raise StoreError(405, "method not allowed")
        app = self.app
        fstore = flights.FlightStore(app.store.root)
        now = scheduler.now_local()
        # The same idempotent registration the other subtab runs on read
        # (it writes no lookups and no snapshots).
        flights.sync_from_trips(app.store, fstore, now=now.replace(microsecond=0).isoformat())
        entries = flightlog.gather(app.store, fstore, can_see=self.can_see,
                                  can_see_record=self.flight_visible, viewer=self.principal.id)
        for e in entries:
            if e["tracked_id"]:
                rec = fstore.get(e["tracked_id"])
                if rec is not None:
                    e["is_owner"] = self._is_flight_owner(rec)
                    # A trip's flight is removed from the trip, not here.
                    e["can_remove"] = (not e["trip"] and e["key"] == rec["id"]
                                       and self._flight_removal_refused(rec) is None)
                    if e["is_owner"]:
                        e["traveler_users"] = self._traveler_candidates(rec)
                        if e["trip"] and not e["can_remove"]:
                            # The detail view shows this guidance where Remove
                            # would be (DELETE's 409).
                            e["remove_note"] = TRIP_FLIGHT_REMOVE_MESSAGE
        configured = bool(app.config.flightaware_key)
        if parts == []:
            today = now.date().isoformat()
            return self.send_json(200, {
                "configured": configured, "today": today, "flights": entries,
                "stats": flightlog.compute_stats(entries, today),
                "airports": flightlog.airport_rows(entries)})
        if len(parts) == 1:
            out = flightlog.detail(entries, fstore, parts[0])
            if out is None:
                raise StoreError(404, "no such flight")
            out["configured"] = configured
            out["today"] = now.date().isoformat()
            return self.send_json(200, out)
        raise StoreError(404, "not found")

    def fx_api(self, method, rest):
        rates = self.app.fx
        if not rest and method == "GET":
            table = rates.get()
            if table is None:
                return self.send_json(200, {"available": False, "base": fx.BASE,
                                            "error": rates.last_error or "exchange rates are not available yet"})
            return self.send_json(200, dict(table, available=True))
        if rest == ["refresh"] and method == "POST":
            self.require_admin()
            self.drain_body()
            try:
                table = rates.refresh()
            except fx.FxError as e:
                self.app.admin.issue("exchange rates", "refresh failed: %s" % e)
                raise StoreError(502, "exchange rates could not be updated: %s" % e)
            return self.send_json(200, dict(table, available=True))
        if rest in ([], ["refresh"]):
            raise StoreError(405, "method not allowed")
        raise StoreError(404, "not found")

    def create_item(self, slug, kind, day_id, data):
        if not isinstance(data, dict):
            raise StoreError(400, "expected a JSON object")
        index = data.pop("index", None)
        obj = blank(kind)
        apply_fields(kind, obj, data)

        def add(trip):
            if kind == "entry" and day_id is None:
                lst = trip[IDEAS]
            elif kind == "entry":
                dk, day, _, _ = find(trip, day_id)
                if dk != "day":
                    raise StoreError(404, "no day with id %r" % day_id)
                lst = day["entries"]
            else:
                lst = trip[TRIP_LISTS[kind]]
            pos = len(lst) if not isinstance(index, int) else max(0, min(index, len(lst)))
            lst.insert(pos, obj)
            return obj
        trip, item = self.mutate(slug, add)
        self.log(slug, "create", item["id"], kind)
        self.send_json(201, {"trip": trip, "item": item})

    def patch_item(self, slug, oid, data):
        """PATCH an item's fields. With base_version (U3) the save is checked
        against the record's version: see Store.check_save."""
        base_version, base = save_base(data)
        changes, report = {}, []
        store = self.app.store

        def patch(trip):
            kind, obj, _, _ = find(trip, oid)
            fields = data
            if kind in VERSIONED:
                fields, merge = store.check_save(slug, kind, obj, data, base_version, base)
                report.append(merge)
            before = snapshot(obj, fields)
            apply_fields(kind, obj, fields)
            changes.update(changed(before, obj))
            return obj
        trip, item = self.mutate(slug, patch)
        self.log_changes(slug, oid, changes, item.get("version"))
        out = {"trip": trip, "item": item}
        merge = self.merge_body(report[0] if report else None)
        if merge:
            out["merge"] = merge
        self.send_json(200, out)

    def log_changes(self, slug, record_id, changes, version=None):
        """One activity line for one save: the field, old and new values
        when one field changed; field null and {field: value} objects when
        several did; nothing when the save changed nothing. `version` is the
        record's new version: the line lists every field the save changed,
        which is what lets Store.check_save trust it."""
        if len(changes) == 1:
            (field, (old, new)), = changes.items()
            self.log(slug, "update", record_id, field, old, new, version)
        elif changes:
            self.log(slug, "update", record_id, None,
                     {k: v[0] for k, v in changes.items()}, {k: v[1] for k, v in changes.items()}, version)

    def delete_item(self, slug, oid, base_version=None):
        """DELETE an item. With ?base_version=N (U3), a record that changed
        since the caller loaded it is not deleted: a 409, as for a save."""
        store = self.app.store

        def delete(trip):
            kind, obj, container, parent = find(trip, oid)
            if kind in VERSIONED:
                store.check_version(kind, obj, base_version, "delete")
            if container is None:  # the trip cover
                parent["cover"] = None
            else:
                container.remove(obj)
            return kind, files_in(kind, obj)
        trip, (kind, removed) = self.mutate(slug, delete)
        self.app.store.remove_files(slug, removed)
        self.log(slug, "delete", oid, kind)
        self.send_json(200, {"trip": trip, "deleted": oid})

    def move_item(self, slug, data):
        """Move an item to `index` within its list, or for an entry, within
        the day given by `to` (another day moves it between days; "ideas"
        moves it into the trip's Ideas list)."""
        if not isinstance(data, dict):
            raise StoreError(400, "expected a JSON object")
        oid, to, index = data.get("id"), data.get("to"), data.get("index")
        if not isinstance(index, int):
            raise StoreError(400, "index must be an integer")
        # U3: the moved record's version as the mover saw it. A record that
        # changed since then is not moved (409), so a drag made on an old
        # picture of the trip is confirmed first. Moving keeps the version.
        base_version, _ = save_base({"base_version": data.get("base_version")})

        def move(trip):
            kind, obj, container, _ = find(trip, oid)
            if kind in VERSIONED:
                self.app.store.check_version(kind, obj, base_version, "move")
            if container is None:
                raise StoreError(400, "this item cannot be moved")
            target = container
            if to is not None:
                if kind != "entry":
                    raise StoreError(400, "only entries can move to another day")
                if to == IDEAS:
                    target = trip[IDEAS]
                else:
                    tk, day, _, _ = find(trip, to)
                    if tk != "day":
                        raise StoreError(404, "no day with id %r" % to)
                    target = day["entries"]
            container.remove(obj)
            target.insert(max(0, min(index, len(target))), obj)
            return obj
        trip, item = self.mutate(slug, move)
        self.log(slug, "move", oid, None, None, {"to": to, "index": index})
        self.send_json(200, {"trip": trip, "item": item})

    def upload(self, slug, query):
        """Raw-body upload. Query: role=cover|photo|attachment|replace,
        target=<item id> (or "trip" for trip documents), name=<file name>."""
        store = self.app.store
        role, target, name = query.get("role"), query.get("target", "trip"), query.get("name", "")
        ext = os.path.splitext(name)[1].lower()
        if ext not in UPLOAD_TYPES:
            raise StoreError(415, "supported files: JPG, PNG, PDF, TXT")
        if role in ("cover", "photo") and ext not in IMAGE_EXTS:
            raise StoreError(415, "photos must be JPG or PNG")
        store.load(slug)  # 404 before reading a large body
        data = self.read_body(self.app.config.max_upload)
        if not data:
            raise StoreError(400, "empty file")
        ctype, magic = UPLOAD_TYPES[ext]
        if magic and not data.startswith(magic):
            raise StoreError(415, "the file content does not match its %s extension" % ext)
        if magic is None:
            try:
                text = data.decode("utf-8-sig")
            except UnicodeDecodeError:
                raise StoreError(415, "text files must be UTF-8")
            if "\x00" in text:
                raise StoreError(415, "this does not look like a text file")
        folder = "images" if role in ("cover", "photo") or (role == "replace" and ext in IMAGE_EXTS) else "attachments"
        display = os.path.basename(name.replace("\\", "/"))[:200]

        rel = store.save_file(slug, folder, display, data)
        meta = {"file": rel, "name": display, "type": ctype.split(";")[0], "size": len(data), "uploaded": now_iso()}

        def attach(trip):
            removed = []
            if role == "cover":
                if trip.get("cover"):
                    removed.append(trip["cover"]["file"])
                caption = trip["cover"]["caption"] if trip.get("cover") else ""
                trip["cover"] = {"id": new_id("photo"), "file": rel, "caption": caption}
                return trip["cover"], removed
            if role == "photo":
                kind, obj, _, _ = find(trip, target)
                if kind != "entry":
                    raise StoreError(400, "photos attach to itinerary entries")
                item = {"id": new_id("photo"), "file": rel, "caption": ""}
                obj["photos"].append(item)
                return item, removed
            if role == "attachment":
                if target == "trip":
                    lst = trip["documents"]
                else:
                    kind, obj, _, _ = find(trip, target)
                    if kind not in ATTACH_TARGETS:
                        raise StoreError(400, "documents attach to the trip, entries, flights or reservations")
                    lst = obj["attachments"]
                item = {"id": new_id("attachment")}
                item.update(meta)
                lst.append(item)
                return item, removed
            if role == "replace":
                kind, obj, _, _ = find(trip, target)
                if kind not in ("photo", "attachment"):
                    raise StoreError(400, "only photos and documents can be replaced")
                if kind == "photo" and ext not in IMAGE_EXTS:
                    raise StoreError(415, "photos must be JPG or PNG")
                removed.append(obj["file"])
                if kind == "photo":
                    obj["file"] = rel
                    # The user's own file now: a refetch must not remove it,
                    # and the old picture's provenance and GPS no longer apply.
                    for k in ("source", "source_url", "source_id", "lat", "lng"):
                        obj.pop(k, None)
                else:
                    obj.update(meta)
                return obj, removed
            raise StoreError(400, "role must be cover, photo, attachment or replace")
        try:
            trip, (item, removed) = self.mutate(slug, attach)
        except BaseException:
            store.remove_files(slug, [rel])
            raise
        store.remove_files(slug, [r for r in removed if r])
        self.log(slug, "upload", item["id"], role, None, rel)
        self.send_json(201, {"trip": trip, "item": item})

    def import_trip(self):
        """POST /api/import: the raw bytes of a trip ZIP (see archive.py).
        The body is spooled to a hidden file in DATA_DIR (same disk as the
        trips, not memory), unpacked into a new trip folder, then removed."""
        store = self.app.store
        limit = self.app.config.max_import
        fd, tmp = tempfile.mkstemp(prefix=".import-upload-", suffix=".zip", dir=store.root)
        try:
            with os.fdopen(fd, "wb") as f:
                if not self.read_body_to(f, limit):
                    raise StoreError(400, "empty file")
            result = archive.import_trip(store, tmp, limit, limit)
        finally:
            try:
                os.unlink(tmp)
            except FileNotFoundError:
                pass
        self.claim(result["slug"], "import")
        trip = store.load(result["slug"])
        self.send_json(201, {"trip": trip, "result": result})

    def import_flights(self, fstore):
        """POST /api/flights/import: the raw bytes of a flights export (see
        archive.import_flights), spooled like a trip import and then
        removed. Every record becomes the caller's own per-owner record;
        one for a flight the caller already has (or already sees) is a
        duplicate, reported and not written. The response lists each
        record's outcome."""
        limit = self.app.config.max_import
        fd, tmp = tempfile.mkstemp(prefix=".import-upload-", suffix=".zip", dir=self.app.store.root)
        try:
            with os.fdopen(fd, "wb") as f:
                if not self.read_body_to(f, limit):
                    raise StoreError(400, "empty file")
            # What the caller can already see, after the same idempotent
            # trip registration the Flights list runs on read.
            flights.sync_from_trips(self.app.store, fstore,
                                    now=scheduler.now_local().replace(microsecond=0).isoformat())
            known = {r["id"] for r in fstore.list()
                     if not flights.is_owned(r) and self.flight_visible(r)}
            result = archive.import_flights(fstore, tmp, self.principal.id, limit,
                                            is_known=known.__contains__)
        finally:
            try:
                os.unlink(tmp)
            except FileNotFoundError:
                pass
        result.pop("added_ids", None)
        self.audit("flights-import", None, {k: v for k, v in result.items() if isinstance(v, (int, float)) and not isinstance(v, bool)})
        self.send_json(200, result)

    # -- photo fetching -----------------------------------------------------

    def drain_body(self):
        """These POSTs take no body; read any that was sent (keep-alive)."""
        if (self.headers.get("Content-Length") or "0").strip() != "0":
            self.read_json()

    def fetch_entry_photos(self, slug, eid):
        trip = self.app.store.load(slug)
        kind, entry, _, _ = find(trip, eid)
        if kind != "entry":
            raise StoreError(400, "photos are fetched for itinerary entries")
        if not has_coords(entry):
            raise StoreError(400, "this entry has no map location; set its coordinates first")
        if not self.app.fetch_lock.acquire(blocking=False):
            raise StoreError(409, "a photo fetch is already running; try again when it finishes")
        try:
            with adminlog.context("entry photos"):
                result = fetch_into_entry(self.app, slug, entry, only_if_empty=False)
        finally:
            self.app.fetch_lock.release()
        if result["status"] == "fetched":
            self.log(slug, "fetch-photos", eid, "photos", None, result["fetched"])
        self.send_json(200, {"trip": self.app.store.load(slug), "result": result})

    def fetch_description(self, slug, eid, data):
        """Fill an entry's `description` (and `description_source`, the
        article URL) from Wikipedia. Body, all optional: `wikipedia`
        ("lang:Title" from place search), and `lat`, `lng`, `name` to use
        instead of the saved ones (the editor may not be saved yet). Only
        those two fields are written; `notes` is never touched."""
        if not isinstance(data, dict):
            raise StoreError(400, "expected a JSON object")
        trip = self.app.store.load(slug)
        kind, entry, _, _ = find(trip, eid)
        if kind != "entry":
            raise StoreError(400, "descriptions are fetched for itinerary entries")
        wiki = data.get("wikipedia") or ""
        name = data.get("name") or place_name(entry)
        if not isinstance(wiki, str) or len(wiki) > 300 or not isinstance(name, str):
            raise StoreError(400, "wikipedia and name must be strings")
        lat, lng = (data.get("lat"), data.get("lng")) if "lat" in data or "lng" in data else (entry["lat"], entry["lng"])
        if lat is not None or lng is not None:
            try:
                lat, lng = query_point({"lat": lat, "lng": lng}, required=True)
            except StoreError:
                raise StoreError(400, "lat and lng must be a valid point")
        if not photos.split_wiki_ref(wiki)[1] and lat is None:
            raise StoreError(400, "this entry has no map location; set it, or pick a search result first")
        result = {"entry": eid, "status": "none"}
        try:
            with adminlog.context("description"):
                found = photos.fetch_description(name.strip(), lat, lng, wiki)
        except photos.FetchError as e:
            found = None
            result.update(status="error", message=str(e).replace("the photo source", "Wikipedia"))
            self.app.admin.issue("description", "%s/%s: %s" % (slug, eid, result["message"]), "warning")
        except Exception as e:  # an answer shaped unlike the documented API
            sys.stderr.write("description fetch for %s failed: %r\n" % (eid, e))
            self.app.admin.issue("description", "%s/%s: unexpected answer: %r" % (slug, eid, e))
            found = None
            result.update(status="error", message="Wikipedia sent an unexpected answer")
        if found:
            def apply(t):
                _, obj, _, _ = find(t, eid)
                obj["description"] = found["text"]
                obj["description_source"] = found["url"]
                return obj
            trip, item = self.mutate(slug, apply)
            self.log(slug, "update", eid, "description", entry.get("description", ""), found["text"])
            result.update(status="fetched", title=found["title"], url=found["url"])
        elif result["status"] == "none":
            result["message"] = "no Wikipedia article found for this place"
        self.send_json(200, {"trip": trip, "result": result})

    def sync_photos(self, slug):
        """Fetch for every entry with coordinates and no photos, one at a time
        (days in order, then the Ideas list)."""
        self.app.store.load(slug)  # 404 first
        if not self.app.fetch_lock.acquire(blocking=False):
            raise StoreError(409, "a photo fetch is already running; try again when it finishes")
        try:
            with adminlog.context("photo sync"):
                summary, results = sync_trip_photos(self.app, slug)
        finally:
            self.app.fetch_lock.release()
        if summary["fetched"]:
            self.log(slug, "fetch-photos", None, "photos", None, summary["fetched"])
        self.send_json(200, {"trip": self.app.store.load(slug), "summary": summary, "results": results})

    # -- Immich ---------------------------------------------------------------

    def immich_api(self, method, rest, query):
        """Browse the configured Immich library. Read-only; the key never
        appears in an answer. Everything but /status is a 404 when Immich
        is not configured."""
        client = self.app.immich
        if method != "GET":
            raise StoreError(405, "method not allowed")
        if rest != ["status"]:
            # The Immich library is the server owner's own photo collection.
            self.require_admin()
        try:
            if rest == ["status"]:
                return self.send_json(200, client.status())
            if not client.configured:
                raise StoreError(404, "Immich is not configured")
            if rest == ["albums"]:
                return self.send_json(200, {"albums": client.list_albums()})
            if rest == ["photos"]:
                given = [k for k in ("date", "album", "q") if query.get(k)]
                if len(given) != 1:
                    raise StoreError(400, "give exactly one of date=YYYY-MM-DD, album=<id> or q=<text>")
                mode = given[0]
                if mode == "date":
                    items = client.search_by_date(query["date"])
                elif mode == "album":
                    items = client.album_assets(query["album"])
                else:
                    items = client.smart_search(query["q"])
                return self.send_json(200, {"mode": mode, "photos": items})
            if len(rest) == 3 and rest[0] == "assets" and rest[2] == "thumbnail":
                data, ctype = client.fetch_thumbnail(rest[1])
                return self.send_bytes(200, ctype, data, {"Cache-Control": "private, max-age=3600"})
        except immich.ImmichError as e:
            raise StoreError(e.status, str(e))
        raise StoreError(404, "not found")

    def add_immich_photos(self, slug, eid, data):
        """Copy chosen Immich photos into the trip's images/ folder and add
        them to the entry, after its current photos. Body: {"asset_ids": [...]}."""
        app = self.app
        client = app.immich
        self.require_admin()  # browsing and copying from the owner's Immich library
        if not client.configured:
            raise StoreError(404, "Immich is not configured")
        ids = data.get("asset_ids") if isinstance(data, dict) else None
        if not isinstance(ids, list) or not ids or not all(isinstance(i, str) for i in ids):
            raise StoreError(400, "asset_ids must be a non-empty list of Immich asset ids")
        if len(ids) > photos.MAX_PHOTOS:
            raise StoreError(400, "at most %d photos at a time" % photos.MAX_PHOTOS)
        for i in ids:
            if not immich.UUID_RE.match(i):
                raise StoreError(400, "%r is not an Immich asset id" % i[:60])
        ids = list(dict.fromkeys(i.lower() for i in ids))
        trip = app.store.load(slug)
        kind, entry, _, _ = find(trip, eid)
        if kind != "entry":
            raise StoreError(400, "photos attach to itinerary entries")
        result = {"entry": eid, "added": 0, "skipped": [], "failed": []}
        have = {p.get("source_id") for p in entry["photos"] if p.get("source") == "immich"}
        room = photo_room(entry)
        todo = []
        for i in ids:
            if i in have:
                result["skipped"].append({"id": i, "reason": "already on this entry"})
            elif len(todo) >= room:
                result["skipped"].append({"id": i, "reason": "the entry has its %d photos" % photos.MAX_PHOTOS})
            else:
                todo.append(i)
        if not todo and not have.intersection(ids):
            raise StoreError(409, "this entry already has %d photos (the most an entry holds); remove some first"
                             % photos.MAX_PHOTOS)
        saved, new = [], []
        try:
            for n, aid in enumerate(todo):
                if n and immich.PAUSE:
                    immich._sleep(immich.PAUSE)
                try:
                    info = client.asset_info(aid)
                    if info.get("type", "IMAGE") != "IMAGE":
                        raise immich.ImmichError("not a photo (videos are not copied)")
                    body, ext, variant = client.fetch_asset_bytes(aid, app.config.max_upload,
                                                                  mime=info.get("originalMimeType"))
                except immich.ImmichError as e:
                    result["failed"].append({"id": aid, "message": str(e)})
                    continue
                rel = app.store.save_file(slug, "images", "immich-" + aid[:8] + ext, body)
                saved.append(rel)
                photo = {"id": new_id("photo"), "file": rel, "caption": immich.caption(info),
                         "source": "immich", "source_id": aid}
                point = immich.gps(info)
                if point:
                    photo["lat"], photo["lng"] = point
                new.append(photo)

            def apply(t):
                _, obj, _, _ = find(t, eid)
                fit = new[:photo_room(obj)]  # the entry may have gained photos meanwhile
                obj["photos"].extend(fit)
                return fit
            if new:
                trip, added = self.mutate(slug, apply)
            else:
                added = []
        except BaseException:
            app.store.remove_files(slug, saved)
            raise
        dropped = [p for p in new if p not in added]
        app.store.remove_files(slug, [p["file"] for p in dropped])
        for p in dropped:
            result["skipped"].append({"id": p["source_id"], "reason": "the entry has its %d photos" % photos.MAX_PHOTOS})
        result["added"] = len(added)
        if added:
            self.log(slug, "immich-photos", eid, "photos", None, len(added))
        self.send_json(200, {"trip": trip if added else app.store.load(slug), "result": result})

    # -- accounts -------------------------------------------------------------

    def claim(self, slug, action):
        """A trip this principal just made (new, sample, import): an account
        owns it; the admin-equivalent principals leave it to the first admin."""
        p = self.principal
        if p.kind == "user":
            def own(meta):
                meta["owner_id"], meta["acl"] = p.id, {}
            self.app.store.update_meta(slug, own)
        self.log(slug, action)
        self.audit("trip-create", slug, {"via": action.replace("create-trip", "sample")})

    def visible_trips(self):
        """The trips list, cut to the trips this principal may open, each
        with its "access" (admin, owner, editor or viewer)."""
        out = []
        for t in self.app.store.list_trips():
            try:
                role = self.trip_role(t["slug"])
            except StoreError:
                role = "admin" if self.principal.is_admin else None
            if role:
                t["access"] = role
                out.append(t)
        return out

    def update_settings(self, update):
        """PUT /api/settings. Switching break-glass off needs an admin
        account that can sign in (else nobody could), and ends every
        break-glass session."""
        app = self.app
        auth_patch = update.get("auth") if isinstance(update, dict) else None
        if isinstance(auth_patch, dict) and auth_patch.get("break_glass") is False:
            if not any(u["is_admin"] and not u["disabled"] and (u["pw_hash"] or u.get("oidc_sub"))
                       for u in app.users.all()):
                raise StoreError(409, "create an admin account with a password before switching the shared password off")
        result = app.store.update_settings(update)
        if not settings.break_glass_on(result):
            app.sessions.revoke_where(lambda sess: sess["kind"] == "breakglass")
        return result

    def auth_settings_view(self):
        app = self.app
        out = app.auth_settings.get()
        out["oidc"] = app.oidc.enabled
        out["stored"] = app.auth_settings.stored()
        out["unreadable"] = app.auth_settings.unreadable
        out["accounts"] = [{"id": u["id"], "username": u["username"], "display_name": u["display_name"],
                            "disabled": u["disabled"], "has_password": bool(u["pw_hash"]),
                            "two_factor": bool(u.get("totp_enabled")), "enrolled": bool(u.get("totp_secret"))}
                           for u in app.users.all()]
        return out

    def auth_settings_api(self, method):
        """Settings -> Admin -> Authentication (authsettings.py). Admins only
        (api() checked). GET: the two switches, whether OIDC is configured,
        and each account's 2FA flag and enrolment. PUT {two_factor?,
        require_sso_remote?}: applies at once. Per-account 2FA is PATCH
        /api/users/<id> {two_factor}."""
        if method == "GET":
            return self.send_json(200, self.auth_settings_view())
        if method != "PUT":
            raise StoreError(405, "method not allowed")
        data = self.read_json()
        before = self.app.auth_settings.get()
        after = self.app.auth_settings.update(data)
        self.audit("settings-auth-change", "authentication",
                   {k: after[k] for k in authsettings.KEYS if after[k] != before[k]} or None)
        return self.send_json(200, self.auth_settings_view())

    def me_view(self):
        p = self.principal
        app = self.app
        out = {"user": p.describe(), "csrf": p.session["csrf"] if p.session else "1",
               "accounts": not app.users.is_empty(),
               "break_glass": {"configured": bool(app.config.password), "enabled": app.break_glass_active()}}
        out["needs_setup"] = not out["accounts"] and p.kind in ("open", "breakglass")
        out["sign_in_method"] = (p.session or {}).get("method")
        if p.kind == "user":
            out["user"]["has_totp"] = bool(p.user.get("totp_secret"))
            # Two-step sign-in as it applies to this account now: "enabled"
            # (the master switch and its own flag), "enrolled" (a confirmed
            # authenticator), "required" (both: a code at password sign-in).
            state = app.two_factor_state(p.user)
            out["user"]["two_factor"] = {"enabled": state != "off", "enrolled": bool(p.user.get("totp_secret")),
                                         "required": state == "required"}
            out["user"]["oidc_linked"] = bool(p.user.get("oidc_sub"))
            out["user"]["email"] = p.user.get("email") or ""
        out["oidc"] = app.oidc.enabled
        return out

    def me_api(self, method, rest):
        """GET /api/me: who this is, and the CSRF token for writes.
        PATCH /api/me {display_name}. POST /api/me/password {current, new}:
        every session of the account ends, and this browser gets a new one."""
        p = self.principal
        app = self.app
        if not rest:
            if method == "GET":
                return self.send_json(200, self.me_view())
            if method == "PATCH":
                if p.kind != "user":
                    raise StoreError(400, "only an account has a display name")
                data = self.read_json()
                if not isinstance(data, dict) or set(data) - {"display_name"}:
                    raise StoreError(400, "only display_name can be changed here")
                name = auth.check_display_name(data.get("display_name"))

                def apply(u, _):
                    u["display_name"] = name
                self.principal = Principal("user", app.users.update(p.id, apply), p.session)
                return self.send_json(200, self.me_view())
            raise StoreError(405, "method not allowed")
        if rest == ["password"] and method == "POST":
            if p.kind != "user":
                raise StoreError(400, "only an account has a password to change")
            data = self.read_json()
            if not isinstance(data, dict):
                raise StoreError(400, "expected a JSON object")
            keys = ["user:" + p.user["username"]]
            wait = app.throttle.wait(keys)
            if wait:
                raise StoreError(429, "too many wrong passwords; try again in %d seconds" % wait)
            current, new = data.get("current"), data.get("new")
            auth.check_new_password(new)
            if not auth.verify_password(current if isinstance(current, str) else "", p.user["pw_hash"] or auth.dummy_hash()) \
                    or not p.user["pw_hash"]:
                app.throttle.fail(keys)
                raise StoreError(403, "the current password is not right")
            app.users.set_password_hash(p.id, auth.hash_password(new))
            self.audit("account-password-change", p.user["username"])
            app.sessions.revoke_user(p.id)
            token, sess = app.sessions.create(p.id, "user", (p.session or {}).get("method"))
            self.principal = Principal("user", app.users.get(p.id), sess)
            return self.send_json(200, self.me_view(), {"Set-Cookie": self.session_cookie(token)})
        if rest[:1] == ["two-factor"]:
            return self.me_two_factor(method, rest[1:])
        raise StoreError(404, "not found")

    def me_two_factor(self, method, rest):
        """The account's own authenticator, while 2FA is on for it.
        POST /api/me/two-factor/start {current?}: a new key, held in memory
        for this session only (replacing an authenticator that is already
        set up needs the current password). POST /api/me/two-factor/confirm
        {code}: the key is stored once a code from the app matches it.
        Abandoning between the two leaves the account as it was."""
        p = self.principal
        app = self.app
        if rest not in (["start"], ["confirm"]):
            raise StoreError(404, "not found")
        if method != "POST":
            raise StoreError(405, "method not allowed")
        if p.kind != "user" or not p.session:
            raise StoreError(400, "only an account signed in with a browser has an authenticator")
        if app.two_factor_state(p.user) == "off":
            raise StoreError(409, "two-step sign-in is not turned on for your account; an admin turns it on")
        data = self.read_json()
        if not isinstance(data, dict):
            raise StoreError(400, "expected a JSON object")
        key = p.session["key"]
        if rest == ["start"]:
            if set(data) - {"current"}:
                raise StoreError(400, "send only current (your password, to replace an authenticator)")
            if p.user.get("totp_secret") and p.user["pw_hash"]:
                keys = ["user:" + p.user["username"]]
                wait = app.throttle.wait(keys)
                if wait:
                    raise StoreError(429, "too many wrong passwords; try again in %d seconds" % wait)
                current = data.get("current")
                if not auth.verify_password(current if isinstance(current, str) else "", p.user["pw_hash"]):
                    app.throttle.fail(keys)
                    raise StoreError(403, "enter your current password to replace your authenticator")
            pending = app.pending_enrol.start(key, p.id)
            secret = pending["secret"]
            return self.send_json(200, {"secret": secret, "grouped": totp.group(secret),
                                        "uri": totp.otpauth_uri(secret, p.user["username"]),
                                        "expires_in": auth.ENROL_TTL})
        if set(data) - {"code"}:
            raise StoreError(400, "send code")
        pending = app.pending_enrol.get(key, p.id)
        if not pending:
            raise StoreError(409, "no authenticator set-up in progress (it may have expired): start again")
        code = data.get("code") if isinstance(data.get("code"), str) else ""
        if not app.users.enroll_totp(p.id, pending["secret"], code[:16]):
            if app.pending_enrol.failed(key):
                raise StoreError(400, "too many wrong codes: start again with a new key")
            raise StoreError(400, "that code is not right; wait for the next one and try again")
        app.pending_enrol.drop(key)
        replaced = bool(p.user.get("totp_secret"))
        self.log_message("2fa %s for account %s", "re-enrolled" if replaced else "enrolled", p.id)
        self.audit("account-2fa-reenrol" if replaced else "account-2fa-enrol", p.user["username"])
        self.principal = Principal("user", app.users.get(p.id), p.session)
        return self.send_json(200, self.me_view())

    def users_api(self, method, rest):
        """Accounts. GET /api/users/directory (anyone signed in: the people a
        trip can be shared with). Everything else is for admins:
        GET /api/users, POST /api/users {username, display_name?, is_admin?}
        (201 with a one-time setup token), PATCH /api/users/<id>
        {display_name?, is_admin?, disabled?}, POST /api/users/<id>/reset
        (a new one-time token). There is no sign-up route."""
        app = self.app
        if rest == ["directory"]:
            if method != "GET":
                raise StoreError(405, "method not allowed")
            return self.send_json(200, {"users": [auth.directory_entry(u) for u in app.users.all()
                                                  if not u["disabled"]]})
        self.require_admin()
        if not rest:
            if method == "GET":
                return self.send_json(200, {"users": [auth.public_user(u) for u in app.users.all()]})
            if method == "POST":
                if app.users.is_empty():
                    # The first account is always an admin, made at /setup.
                    raise StoreError(409, "create the first admin account at /setup first")
                data = self.read_json()
                if not isinstance(data, dict) or set(data) - {"username", "display_name", "is_admin", "email"}:
                    raise StoreError(400, "send username, and optionally display_name, email and is_admin")
                if not isinstance(data.get("is_admin", False), bool):
                    raise StoreError(400, "is_admin must be true or false")
                user = app.users.create(data.get("username"), data.get("display_name"), data.get("is_admin", False),
                                        email=data.get("email") or "")
                token, expires = app.users.issue_token(user["id"], "setup")
                self.audit("account-create", user["username"], {"is_admin": bool(user.get("is_admin"))})
                return self.send_json(201, {"user": auth.public_user(user), "token": token, "expires_at": expires})
            raise StoreError(405, "method not allowed")
        uid = rest[0]
        if len(rest) == 1:
            if method != "PATCH":
                raise StoreError(405, "method not allowed")
            data = self.read_json()
            if not isinstance(data, dict) or not data or \
                    set(data) - {"display_name", "is_admin", "disabled", "email", "two_factor"}:
                raise StoreError(400, "send display_name, email, is_admin, disabled and/or two_factor")
            if "two_factor" in data and not isinstance(data["two_factor"], bool):
                raise StoreError(400, "two_factor must be true or false")
            if "email" in data and data["email"] is not None and not isinstance(data["email"], str):
                raise StoreError(400, "email must be a string (empty to clear)")
            for k in ("is_admin", "disabled"):
                if k in data and not isinstance(data[k], bool):
                    raise StoreError(400, "%s must be true or false" % k)
            name = auth.check_display_name(data["display_name"]) if "display_name" in data else None

            def apply(u, users):
                if name is not None:
                    u["display_name"] = name
                for k in ("is_admin", "disabled"):
                    if k in data:
                        u[k] = data[k]
                if "email" in data:
                    app.users.set_email(u, users, data["email"])
                if "two_factor" in data:
                    auth.set_two_factor(u, data["two_factor"])  # off removes the authenticator too
                if not any(x["is_admin"] and not x["disabled"] for x in users):
                    raise StoreError(409, "at least one admin account must stay enabled")
            user = app.users.update(uid, apply)
            if user["disabled"]:
                app.sessions.revoke_user(uid)
                app.pending_2fa.drop_user(uid)
            if data.get("two_factor") is False:
                app.pending_enrol.drop_user(uid)
            action = {True: "account-disable", False: "account-enable"}.get(data.get("disabled"), "account-update")
            if set(data) == {"two_factor"}:
                action = "account-2fa-on" if data["two_factor"] else "account-2fa-off"
            self.audit(action, user["username"], {k: data[k] for k in ("display_name", "email", "is_admin", "disabled",
                                                                      "two_factor") if k in data})
            return self.send_json(200, {"user": auth.public_user(user)})
        if rest[1:] == ["totp-reset"]:
            # Recovery: the account's authenticator is lost. Its 2FA is removed
            # and its sessions end; its next password sign-in enrolls anew.
            if method != "POST":
                raise StoreError(405, "method not allowed")
            self.drain_body()
            user = app.users.clear_totp(uid)
            app.sessions.revoke_user(uid)
            app.pending_2fa.drop_user(uid)
            app.pending_enrol.drop_user(uid)
            self.log_message("2fa reset for account %s by %s", uid, self.principal.id)
            self.audit("account-2fa-reset", user["username"])
            return self.send_json(200, {"user": auth.public_user(user)})
        if rest[1:] == ["oidc-unlink"]:
            # A wrong link: the next OIDC sign-in matches (or creates) again.
            if method != "POST":
                raise StoreError(405, "method not allowed")
            self.drain_body()

            def unlink(u, _):
                u.pop("oidc_sub", None)
                u.pop("oidc_issuer", None)
            user = app.users.update(uid, unlink)
            app.sessions.revoke_where(lambda sess: sess["user_id"] == uid and sess.get("method") == "oidc")
            self.log_message("oidc link removed from account %s by %s", uid, self.principal.id)
            self.audit("account-oidc-unlink", user["username"])
            return self.send_json(200, {"user": auth.public_user(user)})
        if rest[1:] == ["reset"]:
            if method != "POST":
                raise StoreError(405, "method not allowed")
            self.drain_body()
            user = app.users.get(uid)
            if not user:
                raise StoreError(404, "no such user")
            if user["disabled"]:
                raise StoreError(409, "enable the account before issuing a reset code")
            token, expires = app.users.issue_token(uid, "reset")
            self.audit("account-password-reset", user["username"], {"via": "reset code issued"})
            return self.send_json(200, {"user": auth.public_user(user), "token": token, "expires_at": expires})
        raise StoreError(404, "not found")

    def access_view(self, slug, role):
        users = {u["id"]: u for u in self.app.users.all()}
        meta, _ = self.app.store.load_meta(slug)
        owner_id = meta["owner_id"] or self.app.users.first_admin_id()
        who = lambda uid: auth.directory_entry(users[uid]) if uid in users else {  # noqa: E731
            "id": uid, "username": None, "display_name": "(unknown account)"}
        return {"role": role, "me": self.principal.id,
                "owner": who(owner_id) if owner_id else None,
                "acl": [dict(who(uid), role=r, disabled=bool(users.get(uid, {}).get("disabled")))
                        for uid, r in sorted(meta["acl"].items(),
                                             key=lambda kv: users.get(kv[0], {}).get("display_name", "").lower())],
                "can_share": role in ("owner", "admin")}

    def trip_access_api(self, method, slug, rest, role):
        """Sharing. GET /api/trips/<slug>/access (anyone with access);
        PUT .../access {user_id, role: "editor" | "viewer" | null} and
        POST .../transfer {user_id} (owner or admin); POST .../leave (an
        editor or viewer drops their own access; never the trip);
        GET .../activity (the newest activity.jsonl lines)."""
        app = self.app
        store = app.store
        if rest == ["activity"] and method == "GET":
            return self.send_json(200, {"activity": store.read_activity(slug)})
        if rest == ["access"]:
            if method == "GET":
                return self.send_json(200, self.access_view(slug, role))
            if method != "PUT":
                raise StoreError(405, "method not allowed")
            data = self.read_json()
            uid = data.get("user_id") if isinstance(data, dict) else None
            new = data.get("role") if isinstance(data, dict) else None
            if not isinstance(uid, str) or new not in auth.SHARE_ROLES + (None,):
                raise StoreError(400, "send user_id and role: editor, viewer or null (remove)")
            user = app.users.get(uid)
            if new and (not user or user["disabled"]):
                raise StoreError(400, "no enabled account with that id")

            def share(meta):
                if uid == meta["owner_id"]:
                    raise StoreError(400, "the owner always has full access")
                old = meta["acl"].get(uid)
                if new:
                    meta["acl"][uid] = new
                else:
                    meta["acl"].pop(uid, None)
                return old
            _, old = store.update_meta(slug, share)
            self.log(slug, "share", uid, "role", old, new)
            self.audit("trip-share", slug, {"user": (user or {}).get("username") or uid, "from": old, "to": new})
            return self.send_json(200, self.access_view(slug, role))
        if rest == ["transfer"] and method == "POST":
            data = self.read_json()
            uid = data.get("user_id") if isinstance(data, dict) else None
            user = app.users.get(uid) if isinstance(uid, str) else None
            if not user or user["disabled"]:
                raise StoreError(400, "send the user_id of an enabled account")

            def transfer(meta):
                old = meta["owner_id"]
                if uid == old:
                    raise StoreError(400, "that account already owns this trip")
                meta["acl"].pop(uid, None)
                meta["owner_id"] = uid
                if old:
                    meta["acl"][old] = "editor"  # the previous owner keeps editing
                return old
            _, old = store.update_meta(slug, transfer)
            self.log(slug, "transfer", uid, "owner_id", old, uid)
            self.audit("trip-transfer", slug, {"to": user["username"]})
            new_role = self.trip_role(slug)
            return self.send_json(200, self.access_view(slug, new_role))
        if rest == ["leave"] and method == "POST":
            self.drain_body()
            me = self.principal.id

            def leave(meta):
                if me not in meta["acl"]:
                    raise StoreError(400, "only someone the trip is shared with can leave it "
                                          "(an owner transfers or deletes it instead)")
                meta["acl"].pop(me)
            store.update_meta(slug, leave)
            self.log(slug, "leave", me)
            return self.send_json(200, {"left": slug})
        if rest in (["access"], ["transfer"], ["leave"], ["activity"]):
            raise StoreError(405, "method not allowed")
        raise StoreError(404, "not found")

    # -- background jobs ------------------------------------------------------

    def trash_api(self, method, rest):
        """Settings -> Trash (admins). GET /api/trash: every entry (type,
        name, deleted_at and where that time came from, deleted_by, origin,
        size, age, purge date). POST /api/trash/<id>/restore: back to where
        it came from (409 when that is not known). DELETE /api/trash/<id>:
        erase it from disk. POST /api/trash/empty: erase everything."""
        store = self.app.store
        if not rest:
            if method != "GET":
                raise StoreError(405, "method not allowed")
            items = trash.entries(store)
            names = {}
            for e in items:
                uid = e.get("deleted_by")
                if uid and uid not in names:
                    u = self.app.users.get(uid)
                    names[uid] = (u.get("display_name") or u.get("username")) if u else None
                e["deleted_by_name"] = names.get(uid) if uid else None
            return self.send_json(200, {"retention_days": trash.RETENTION_DAYS, "entries": items,
                                        "total_size": sum(e["size"] for e in items)})
        if rest == ["empty"]:
            if method != "POST":
                raise StoreError(405, "method not allowed")
            self.drain_body()
            count, size = trash.empty(store)
            self.audit("trash-empty", None, {"removed": count, "bytes": size})
            return self.send_json(200, {"removed": count, "bytes": size})
        entry_id = rest[0]
        if len(rest) == 1:
            if method != "DELETE":
                raise StoreError(405, "method not allowed")
            info = trash.purge(store, entry_id)
            self.audit("trash-delete", entry_id, {"name": adminlog.short(info["name"], 80) if info else None,
                                                  "bytes": info["size"] if info else 0})
            return self.send_json(200, {"deleted": entry_id})
        if rest[1:] == ["restore"]:
            if method != "POST":
                raise StoreError(405, "method not allowed")
            self.drain_body()
            slug = trash.restore(store, entry_id)
            self.audit("trash-restore", entry_id, {"slug": slug})
            return self.send_json(200, {"restored": entry_id, "slug": slug})
        raise StoreError(404, "not found")

    def jobs_api(self, method, rest):
        """GET /api/jobs: every job's schedule, switch and last result.
        PATCH /api/jobs/<name>: {enabled, time_of_day | interval_minutes}.
        POST /api/jobs/<name>/run: start it now (202), 409 while running."""
        sched = self.app.scheduler
        if not rest:
            if method != "GET":
                raise StoreError(405, "method not allowed")
            return self.send_json(200, sched.states())
        name = rest[0]
        if name not in sched.by_name:
            raise StoreError(404, "no job named %r" % name)
        if len(rest) == 1:
            if method == "GET":
                return self.send_json(200, sched.job_state(name))
            if method == "PATCH":
                patch = self.read_json()
                self.app.store.update_settings_section(
                    "scheduler", lambda ns: scheduler.apply_patch(ns, name, patch, sched.jobs))
                self.audit("job-settings-change", name, patch if isinstance(patch, dict) else None)
                return self.send_json(200, sched.job_state(name))
            raise StoreError(405, "method not allowed")
        if rest[1:] == ["run"]:
            if method != "POST":
                raise StoreError(405, "method not allowed")
            self.drain_body()
            if not sched.start_job(name, trigger="manual"):
                raise StoreError(409, "%s is already running" % name)
            self.audit("job-run", name)
            return self.send_json(202, sched.job_state(name))
        raise StoreError(404, "not found")

    # -- admin panel (adminlog.py) ----------------------------------------------

    ADMIN_SECTIONS = ("logins", "audit", "services", "health", "resources", "issues")

    def admin_api(self, method, rest):
        """GET /api/admin: every section; GET /api/admin/<section> one of
        logins, audit, services, health, resources, issues. Read-only, and
        reading is not itself recorded. Admins only (checked by api())."""
        if method != "GET":
            raise StoreError(405, "method not allowed")
        if not rest or rest == [""]:
            return self.send_json(200, {s: self.admin_section(s) for s in self.ADMIN_SECTIONS})
        if len(rest) == 1 and rest[0] in self.ADMIN_SECTIONS:
            return self.send_json(200, self.admin_section(rest[0]))
        raise StoreError(404, "not found")

    def admin_section(self, name):
        app = self.app
        if name == "logins":
            return app.admin.logins_view()
        if name == "audit":
            return app.admin.audit_view()
        if name == "issues":
            return app.admin.issues_view()
        if name == "services":
            cfg = app.config
            expected = {"wikipedia", "ecb"}
            expected |= {"google"} if cfg.google_key else {"wikimedia", "nominatim"}
            if cfg.flightaware_key:
                expected.add("aeroapi")
            if app.oidc.enabled:
                expected.add("oidc")
            if app.immich.configured:
                expected.add("immich")
            return app.admin.services_view(expected, cfg.basemaps)
        if name == "resources":
            return adminlog.resources(app.store.root)
        return admin_health(app)


def admin_health(app):
    """The panel's health section, sampled now."""
    now = time.time()
    root = app.store.root
    checks = {}
    try:
        os.listdir(root)
        checks["data_dir"] = {"ok": os.access(root, os.W_OK), "path": root,
                              "message": "readable and writable" if os.access(root, os.W_OK) else "not writable"}
    except OSError as e:
        checks["data_dir"] = {"ok": False, "path": root, "message": e.strerror or str(e)}
    fdir = os.path.join(root, "flights")
    today = scheduler.now_local().date().isoformat()
    usage = None
    if not os.path.isdir(fdir):
        checks["flight_store"] = {"ok": True, "message": "no flights stored yet"}
    else:
        try:
            n = sum(1 for f in os.listdir(fdir) if f.endswith(".json") and not f.startswith("_"))
            checks["flight_store"] = {"ok": os.access(fdir, os.R_OK), "message": "%d tracked flight%s"
                                      % (n, "" if n == 1 else "s")}
            usage = flights.FlightStore(root).usage(today)
        except OSError as e:
            checks["flight_store"] = {"ok": False, "message": e.strerror or str(e)}
    sched = app.scheduler.states()
    return {
        "now": adminlog.now_iso(now), "started_at": adminlog.now_iso(adminlog.PROCESS_START),
        "uptime_s": int(now - adminlog.PROCESS_START),
        "version": __version__, "commit": adminlog.COMMIT, "pid": os.getpid(),
        "checks": checks,
        "scheduler": sched["scheduler"],
        "jobs": [{k: j[k] for k in ("name", "title", "enabled", "running", "last_run_at", "next_run_at")}
                 | {"last_status": (j["last_result"] or {}).get("status"),
                    "last_message": (j["last_result"] or {}).get("message")} for j in sched["jobs"]],
        "aeroapi": {"configured": bool(app.config.flightaware_key), "usage": usage,
                    "daily_cap": flights.DAILY_CAP, "monthly_cap": flights.MONTHLY_CAP,
                    "per_run_cap": flights.PER_RUN_CAP},
    }


def settings_detail(data):
    """What a settings save changed, for the audit log: the sections, and
    the sign-in switch's value (nothing else there is worth a line)."""
    if not isinstance(data, dict):
        return None
    out = {"sections": sorted(str(k) for k in data)[:20]}
    if isinstance(data.get("auth"), dict) and "break_glass" in data["auth"]:
        out["break_glass"] = data["auth"]["break_glass"]
    return out


# Routes under /api/trips/<slug> that need more than "viewer" to read or
# "editor" to write. Anything not listed falls in the safe default.
OWNER_ROUTES = {("DELETE", ""), ("PUT", "access"), ("POST", "transfer"),
                ("GET", "share-link"), ("POST", "share-link"), ("DELETE", "share-link")}


def trip_role_for(app, p, slug, log=None):
    """Principal p's role on a trip: "admin", "owner", "editor", "viewer"
    or None. 404 when there is no such trip (for everyone)."""
    store = app.store
    if not os.path.isfile(os.path.join(store.trip_dir(slug), "trip.json")):
        raise StoreError(404, "no such trip")
    if p.is_admin:
        return "admin"
    try:
        meta, _ = store.load_meta(slug)
    except StoreError as e:
        # Fail closed: an unreadable meta.json gives no one but admins
        # access (and does not reveal the trip to anyone else).
        if log:
            log("trip %s: %s", slug, e.message)
        return None
    owner = meta["owner_id"] or app.users.first_admin_id()
    if owner == p.id:
        return "owner"
    return meta["acl"].get(p.id)


def trip_route_minimum(method, rest):
    """The least role a trip route needs: owner for deleting, sharing and
    transferring; viewer for reads, for leaving (checked inside) and for
    the presence heartbeat; editor for every other write."""
    key = (method, rest[0] if rest else "")
    if key in OWNER_ROUTES:
        return "owner"
    if method == "GET" or key in (("POST", "leave"), ("POST", "presence")):
        return "viewer"
    return "editor"


def save_base(data):
    """Pop the U3 save fields off a PATCH body: base_version (the record's
    version when the form was opened; absent = an unchecked save, as before)
    and base (the saver's copy of the fields as loaded)."""
    if not isinstance(data, dict):
        raise StoreError(400, "expected a JSON object")
    bv = data.pop("base_version", None)
    base = data.pop("base", None)
    if bv is not None and (not isinstance(bv, int) or isinstance(bv, bool) or bv < 0):
        raise StoreError(400, "base_version must be a whole number")
    if base is not None and not isinstance(base, dict):
        raise StoreError(400, "base must be an object of field values")
    return bv, base


def query_version(query):
    """?base_version=N on a DELETE (absent: unchecked)."""
    raw = query.get("base_version")
    if raw is None:
        return None
    if not raw.isdigit():
        raise StoreError(400, "base_version must be a whole number")
    return int(raw)


def snapshot(obj, data):
    """The current values of the fields an update names (for activity.jsonl)."""
    return {k: json.loads(json.dumps(obj.get(k))) for k in (data if isinstance(data, dict) else {}) if k in obj}


def changed(before, obj):
    """{field: (old, new)} for the fields that really changed."""
    out = {}
    for k, old in before.items():
        new = obj.get(k)
        if new != old:
            out[k] = (old, json.loads(json.dumps(new)))
    return out


def static_manifest():
    """(version, files): the worker's cache version, a digest of every
    static file's name and contents, and the shell it precaches (paths
    relative to STATIC_DIR: SHELL_FILES and the start modules' imports)."""
    tree = static_tree()
    h = hashlib.sha256()
    for d, digest in sorted(tree.groups.items()):
        h.update(("%s\0%s\n" % (d, digest)).encode())
    files = [r for r in SHELL_FILES if r in tree.files]
    for entry in SHELL_MODULES:
        files += [r for r in tree.module_closure(entry) if r not in files]
    return "wl-" + h.hexdigest()[:16], files


def page_assets(tree):
    """The asset map index.html carries (meta wl-assets): versioned URLs of
    the files scripts load by URL, and each route's module closure minus
    what the start already loaded (prefetch.js preloads them on intent)."""
    start = set()
    for entry in SHELL_MODULES:
        start.update(tree.module_closure(entry))
    routes = {name: [tree.url(r) for r in tree.module_closure(entry) if r not in start]
              for name, entry in ROUTE_MODULES.items()}
    return {"files": {r: tree.url(r) for r in PAGE_FILES if r in tree.files}, "routes": routes}


def photo_room(entry):
    """How many more photos an entry may take: entries hold at most
    photos.MAX_PHOTOS (the fetch cap) through fetches and Immich copies."""
    return max(0, photos.MAX_PHOTOS - len(entry.get("photos") or []))


def sync_trip_photos(app, slug):
    """The trip-wide photo sync: fetch for every entry with coordinates and
    no photos, one at a time (days in order, then Ideas), pausing between
    entries. The caller holds app.fetch_lock. Returns (summary, results)."""
    trip = app.store.load(slug)
    results, fetched_any = [], False
    for entries in [day["entries"] for day in trip["days"]] + [trip[IDEAS]]:
        for entry in entries:
            if not has_coords(entry):
                results.append(entry_result(entry, "skipped", message="no map location"))
            elif entry["photos"]:
                results.append(entry_result(entry, "skipped", message="already has photos"))
            else:
                if fetched_any and SYNC_PAUSE:
                    time.sleep(SYNC_PAUSE)  # be gentle with the photo source
                fetched_any = True
                results.append(fetch_into_entry(app, slug, entry, only_if_empty=True))
    count = lambda st: sum(1 for r in results if r["status"] == st)  # noqa: E731
    summary = {"entries": len(results), "fetched": count("fetched"), "skipped": count("skipped"),
               "none": count("none"), "failed": count("error"),
               "source": photos.source_name(app.config.google_key)}
    return summary, results


# -- scheduled jobs (see scheduler.py) ------------------------------------------

FETCH_LOCK_WAIT = 600  # seconds the nightly sync waits for a user's fetch to finish


def fx_refresh_job(app):
    try:
        table = app.fx.refresh()
    except fx.FxError as e:
        raise JobFailed("exchange rates could not be updated: %s" % e)
    return "ECB rates for %s (%d currencies)" % (table["date"], len(table["rates"]))


def flight_watch_job(app):
    """Keep tracked flights' status current: sync from trips, then look
    up whatever the adaptive cadence says is due. Inert without a
    FlightAware key — it reports so and touches nothing."""
    fstore = flights.FlightStore(app.store.root)
    if not app.config.flightaware_key:
        return "Not configured: set WANDERLOST_FLIGHTAWARE_KEY to enable live flight status."
    now = scheduler.now_local()
    stamp = now.replace(microsecond=0).isoformat()
    status, msg = flights.watch(
        fstore, flights.FlightAwareProvider(app.config.flightaware_key), now,
        sync=lambda: flights.sync_from_trips(app.store, fstore, now=stamp))
    return msg


def photo_sync_job(app):
    """Every trip's photo sync, trip by trip. The fetch lock is taken per
    trip, so someone fetching by hand waits at most one trip's sync."""
    totals = {"trips": 0, "fetched": 0, "none": 0, "failed": 0}
    problems = []
    for t in app.store.list_trips():
        if t.get("error"):
            problems.append("%s: %s" % (t["slug"], t["error"]))
            continue
        if not app.fetch_lock.acquire(timeout=FETCH_LOCK_WAIT):
            problems.append("%s: skipped, a photo fetch was running" % t["slug"])
            continue
        try:
            with adminlog.context("photo sync (scheduled)"):
                summary, _ = sync_trip_photos(app, t["slug"])
            if summary["fetched"]:
                app.store.append_activity(t["slug"], "_job", "fetch-photos", None, "photos", None, summary["fetched"])
        except StoreError as e:  # the trip vanished or broke mid-run
            problems.append("%s: %s" % (t["slug"], e.message))
            continue
        finally:
            app.fetch_lock.release()
        totals["trips"] += 1
        for k in ("fetched", "none", "failed"):
            totals[k] += summary[k]
    msg = "%d trip%s checked: photos added to %d entr%s, %d found nothing, %d failed" % (
        totals["trips"], "" if totals["trips"] == 1 else "s", totals["fetched"],
        "y" if totals["fetched"] == 1 else "ies", totals["none"], totals["failed"])
    if problems:
        msg += "; " + "; ".join(problems)
    return ("partial" if problems or totals["failed"] else "ok"), msg


def trash_purge_job(app):
    """Erase trash entries deleted more than trash.RETENTION_DAYS ago. Every
    run that erases something leaves a line in the admin issues record."""
    removed = trash.sweep(app.store)
    if not removed:
        return "Nothing older than %d days in the trash" % trash.RETENTION_DAYS
    size = sum(e["size"] for e in removed)
    msg = "Erased %d item%s deleted more than %d days ago (%.1f MB): %s" % (
        len(removed), "" if len(removed) == 1 else "s", trash.RETENTION_DAYS, size / 1e6,
        ", ".join("%s (%s)" % (e["name"], e["id"]) for e in removed))
    scheduler.log("trash-purge: " + msg)
    try:
        app.admin.issue("trash-purge", msg, "info")
    except Exception as e:  # the record must never fail the purge
        scheduler.log("trash-purge: could not record the purge: %r" % (e,))
    return msg


class JobFailed(Exception):
    """A job failure whose message is meant for the Jobs panel."""


def make_jobs(app):
    return [
        scheduler.Job("fx-refresh", "Exchange rates",
                      "Refresh the ECB reference rates used by the budget.",
                      lambda: fx_refresh_job(app), time_of_day="06:00"),
        scheduler.Job("photo-sync", "Photo sync",
                      "Fetch photos for every entry, in every trip, that has a location and no photos yet.",
                      lambda: photo_sync_job(app), time_of_day="03:00"),
        scheduler.Job("flight-watch", "Flight watch",
                      "Keep tracked flights' live status current (FlightAware; inert without a key).",
                      lambda: flight_watch_job(app), interval_minutes=5),
        scheduler.Job("trash-purge", "Trash clean-up",
                      "Permanently erase anything that has been in the trash for more than %d days." % trash.RETENTION_DAYS,
                      lambda: trash_purge_job(app), time_of_day="04:30"),
    ]


def query_point(query, required):
    """(lat, lng) from query values, or None when both are absent and not
    required. Raises a 400 for a half-given or out-of-range point."""
    raw_lat, raw_lng = query.get("lat"), query.get("lng")
    if raw_lat in (None, "") and raw_lng in (None, ""):
        if required:
            raise StoreError(400, "lat and lng are required")
        return None
    try:
        lat, lng = float(raw_lat), float(raw_lng)
    except (TypeError, ValueError):
        raise StoreError(400, "lat and lng must be numbers")
    if not (-90 <= lat <= 90 and -180 <= lng <= 180):
        raise StoreError(400, "lat and lng are out of range")
    return lat, lng


def has_coords(entry):
    return entry.get("lat") is not None and entry.get("lng") is not None


def place_name(entry):
    name = entry.get("place_name")
    if isinstance(name, str) and name.strip():
        return name.strip()
    return (entry.get("title") or "").strip()


def entry_result(entry, status, fetched=0, source="", message=""):
    r = {"entry": entry["id"], "title": entry.get("title", ""), "status": status, "fetched": fetched}
    if source:
        r["source"] = source
    if message:
        r["message"] = message
    return r


def fetch_into_entry(app, slug, entry, only_if_empty):
    """Fetch photos for one entry and store them. Never raises for a source
    problem: the result says fetched / none / error / skipped, and on anything
    but "fetched" the entry is left exactly as it was.

    New photos replace the entry's previously fetched ones, at the place the
    first of those stood (or at the end); uploaded photos keep their order."""
    store = app.store
    source = photos.source_name(app.config.google_key)
    try:
        found = photos.find_photos(place_name(entry), entry["lat"], entry["lng"], app.config.google_key)
    except photos.FetchError as e:
        app.admin.issue("photos", "%s/%s: %s" % (slug, entry["id"], e), "warning")
        return entry_result(entry, "error", source=source, message=str(e))
    except Exception as e:  # an answer shaped unlike the documented API
        sys.stderr.write("photo fetch for %s failed: %r\n" % (entry["id"], e))
        app.admin.issue("photos", "%s/%s: unexpected answer: %r" % (slug, entry["id"], e))
        return entry_result(entry, "error", source=source, message="the photo source sent an unexpected answer")
    if not found:
        return entry_result(entry, "none", source=source, message="no photos found for this place")

    saved = []
    try:
        new = []
        for f in found:
            rel = store.save_file(slug, "images", f["name"] + f["ext"], f["data"])
            saved.append(rel)
            new.append({"id": new_id("photo"), "file": rel, "caption": f["caption"],
                        "source": f["source"], "source_url": f["source_url"]})

        def apply(trip):
            _, obj, _, _ = find(trip, entry["id"])
            current = obj["photos"]
            if only_if_empty and current:
                return None
            old = [p for p in current if p.get("source") in FETCHED_SOURCES]
            keep = [p for p in current if p.get("source") not in FETCHED_SOURCES]
            at = len(keep)
            for i, p in enumerate(current):
                if p.get("source") in FETCHED_SOURCES:
                    at = sum(1 for q in current[:i] if q.get("source") not in FETCHED_SOURCES)
                    break
            obj["photos"] = keep[:at] + new + keep[at:]
            return [p["file"] for p in old if p.get("file")]
        _, removed = store.mutate(slug, apply)
    except BaseException as e:
        store.remove_files(slug, saved)
        if isinstance(e, StoreError):
            return entry_result(entry, "error", source=source, message=e.message)
        raise
    if removed is None:
        store.remove_files(slug, saved)
        return entry_result(entry, "skipped", message="gained photos while fetching")
    store.remove_files(slug, removed)
    return entry_result(entry, "fetched", fetched=len(new), source=source)


# ---------------------------------------------------------------------------
# Auto cover: a landscape photo of the trip's region, looked up once when the
# trip is created. Only a default: it is set only while the trip has no cover,
# and the usual Replace cover / Remove cover work on it as on any other.
# ---------------------------------------------------------------------------

def start_auto_cover(app, slug, name):
    """Look for a cover in a background thread; the trip is already created
    and answered, whatever happens here. Returns the thread (None if off)."""
    if not app.config.auto_cover or not photos.cover_places(name):
        return None
    t = threading.Thread(target=auto_cover, args=(app, slug, name), name="auto-cover-" + slug, daemon=True)
    t.start()
    return t


def auto_cover(app, slug, name):
    """Search, download, store and set the cover. Returns "set", "none",
    "kept" (the trip gained a cover meanwhile), "gone" or "error". Never
    raises: a failure leaves the trip exactly as it was created."""
    store = app.store
    try:
        with app.cover_lock, adminlog.context("title photo"):  # one search at a time, gentle with Commons
            found = photos.find_cover(name)
    except photos.FetchError as e:
        sys.stderr.write("auto cover for %s: %s\n" % (slug, e))
        app.admin.issue("title photo", "%s: %s" % (slug, e), "warning")
        return "error"
    except Exception as e:  # an answer shaped unlike the documented API
        sys.stderr.write("auto cover for %s failed: %r\n" % (slug, e))
        app.admin.issue("title photo", "%s: unexpected answer: %r" % (slug, e))
        return "error"
    if not found:
        return "none"
    saved = []

    def apply(trip):
        # Under the trip's write lock, with the trip loaded: it cannot be
        # deleted while the file is written, and a deleted trip never gets
        # here (load raises 404), so its folder is never recreated.
        if trip.get("cover"):
            return None  # never over a cover the user chose
        saved.append(store.save_file(slug, "images", found["name"] + found["ext"], found["data"]))
        trip["cover"] = {"id": new_id("photo"), "file": saved[0], "caption": "", "auto": True,
                         "source": found["source"], "source_url": found["source_url"],
                         "title": found["title"], "creator": found["creator"],
                         "license": found["license"], "license_url": found["license_url"]}
        return trip["cover"]
    try:
        _, cover = store.mutate(slug, apply)
    except Exception as e:  # the trip was deleted or broke meanwhile
        store.remove_files(slug, saved)
        if not isinstance(e, StoreError):
            sys.stderr.write("auto cover for %s failed: %r\n" % (slug, e))
        return "gone"
    if cover is None:
        return "kept"
    store.append_activity(slug, "_system", "auto-cover", cover["id"], "cover", None, found["source_url"])
    return "set"


def peer_closed(sock):
    """Has the client closed its end? A readable socket with nothing to read
    is end-of-file. (An event-stream client sends nothing after its request,
    so a readable socket with data is left alone.)"""
    try:
        readable, _, _ = select.select([sock], [], [], 0)
        return bool(readable) and sock.recv(1, socket.MSG_PEEK) == b""
    except (OSError, ValueError):
        return True


class ChunkedWriter:
    """A write-only stream that sends what it is given as HTTP/1.1 chunks
    (buffered to CHUNK bytes). Not seekable: zipfile writes data descriptors."""
    CHUNK = 256 * 1024

    def __init__(self, wfile):
        self.wfile = wfile
        self.buf = bytearray()

    def write(self, data):
        self.buf += data
        if len(self.buf) >= self.CHUNK:
            self._send()
        return len(data)

    def flush(self):
        pass  # zipfile flushes after every member; chunks go out at CHUNK size

    def _send(self):
        if self.buf:
            self.wfile.write(b"%x\r\n" % len(self.buf) + bytes(self.buf) + b"\r\n")
            self.buf.clear()

    def finish(self):
        self._send()
        self.wfile.write(b"0\r\n\r\n")
        self.wfile.flush()


class WanderlostServer(ThreadingHTTPServer):
    """One thread per connection, as ThreadingHTTPServer does, but at most
    `max_connections` at once (audit L7): a connection over the cap is
    answered 503 at once from the accept loop, never given a thread. The
    listen backlog is 64 rather than the default 5, for page-load bursts."""
    daemon_threads = True
    request_queue_size = 64
    max_connections = DEFAULT_MAX_CONNECTIONS

    def server_activate(self):
        self.slots = threading.BoundedSemaphore(self.max_connections)
        super().server_activate()

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.refuse_busy(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()  # the thread never started
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def refuse_busy(self, request):
        """The 503 for a connection over the cap. This runs on the accept
        loop, so nothing here may block: the socket is non-blocking, what
        the client already sent is drained (closing with unread data would
        reset the connection and lose the answer) and the reply is one small
        send."""
        try:
            request.setblocking(False)
            for _ in range(16):
                if not request.recv(65536):
                    break
        except OSError:
            pass  # nothing (more) to read yet
        try:
            request.send(BUSY_RESPONSE)
            request.shutdown(socket.SHUT_WR)
        except OSError:
            pass
        self.shutdown_request(request)

    def server_close(self):
        self.app.scheduler.stop()
        adminlog.services.flush()  # the outbound-call counters' last batch
        self.app.live.close()  # ends every open event stream
        super().server_close()


def make_server(config=None):
    """The HTTP server, with its scheduler started (unless
    WANDERLOST_SCHEDULER=off): the app keeps itself current while it runs."""
    config = config or Config()
    app = App(config)
    handler = type("BoundHandler", (Handler,), {"app": app, "timeout": config.socket_timeout})
    httpd = WanderlostServer((config.host, config.port), handler, bind_and_activate=False)
    httpd.app = app
    httpd.max_connections = config.max_connections
    try:
        httpd.server_bind()
        httpd.server_activate()
    except BaseException:
        httpd.socket.close()
        raise
    if config.scheduler_on:
        app.scheduler.start()
    return httpd


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    config = Config()
    if "-h" in argv or "--help" in argv:
        print(__doc__.strip().replace("WanderLost HTTP server", "python3 -m wanderlost [--sample [--serve]]\n\nWanderLost HTTP server", 1))
        return 0
    # The fictional sample trip is the app's own, not the owner's data: a
    # folder that was fresh before seeding still counts as a first run.
    fresh = not setupgate.holds_app_data(os.path.abspath(config.data_dir))
    if "--sample" in argv:
        from .sample import seed_sample
        trip = seed_sample(Store(config.data_dir))
        if trip:
            print("Created sample trip %r in %s" % (trip["slug"], os.path.abspath(config.data_dir)))
        else:
            print("Sample trip not added: %s already has trips" % os.path.abspath(config.data_dir))
        if "--serve" not in argv:
            return 0
    try:
        httpd = make_server(config)
    except OSError as e:
        print("WanderLost could not start: %s\n(data dir: %s, port: %s)" % (
            e, os.path.abspath(config.data_dir), config.port), file=sys.stderr)
        return 1
    if fresh:
        httpd.app.setup.fresh_at_start = True
    host, port = httpd.server_address[:2]
    print("WanderLost %s serving http://%s:%d/  data: %s  password: %s  jobs: %s  immich: %s  oidc: %s" % (
        __version__, host, port, httpd.app.store.root,
        "on" if config.password else "off", "on" if config.scheduler_on else "off",
        "on" if httpd.app.immich.configured else "off",
        "on (password sign-in local only)" if config.oidc.enabled else "off"), flush=True)
    if config.oidc.secret and config.oidc.problem:
        print("WARNING: OIDC sign-in is OFF: %s" % config.oidc.problem, file=sys.stderr, flush=True)
    try:
        state, reason = httpd.app.gate_state()
    except StoreError as e:
        state, reason = "locked", e.message
    print("sign-in gate: %s%s  require_signin: %s" % (
        state, " (%s)" % reason if reason else "", "on" if config.require_signin else "off"), flush=True)
    if state == setupgate.LOCKED:
        print("WARNING: no accounts: every request is refused (503). %s\n%s" % (
            setupgate.REASONS.get(reason, reason), setupgate.RECOVERY), file=sys.stderr, flush=True)
    elif state == setupgate.SETUP:
        print("NOTE: first-admin setup mode: only local requests are served; open /setup to create the admin.",
              file=sys.stderr, flush=True)
    elif config.initial_setup:
        print("NOTE: WANDERLOST_INITIAL_SETUP is set but setup is complete; it has no effect and can be removed.",
              file=sys.stderr, flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0
