# Development and tests

```sh
python3 -m unittest discover tests
```

There is nothing to install. The tests start real servers against temporary data directories,
with `WANDERLOST_SCHEDULER=off` (no job starts on its own) and `WANDERLOST_AUTO_COVER=off`
(creating a trip reaches no network). No test goes online: every outbound call goes through one
module-level `http_get` hook (`photos.py`, which place search, descriptions and the automatic
cover also use; `immich.py`; `fx.py`; `flights.py`), which the tests replace with fixtures, and
OpenID Connect is tested against a stub provider. Backoff waits go through `_sleep` hooks that the tests record instead of
sleeping. Where `gjs` is installed, the tests also run the browser's pure-function modules (the
`…logic.js` files, `declutter.js`, `viewport.js`, `sun.js`, the duplicate check and others) and
check that every JavaScript module links; without it those cases are skipped.

| Test file | Covers |
|---|---|
| `test_app.py` | Startup on an empty directory; create, edit, delete and reorder for every item type; uploads; the restart round trip; hand-edited and older-format files. |
| `test_settings.py` | `/api/settings` (round trip, validation, persistence), the theme written into the page, the basemap configuration, the single access check and the API token. |
| `test_signin.py`, `test_accounts.py`, `test_totp_locality.py`, `test_setup_gate.py`, `test_two_factor.py` | Sign-in, sessions, the throttle, accounts and roles, TOTP, OIDC, locality and trusted proxies, first-run setup and the fail-closed gate, the Authentication settings (defaults, switches, migration, the lockout regression) and the health check. |
| `test_hardening.py` | Deployment hardening: trusted-proxy client address, socket timeout, connection cap, listen backlog. |
| `test_sharelink.py`, `test_imgmeta.py` | Share links (what is shown and never shown, expiry, revoke, redaction, headers) and metadata stripping. |
| `test_live.py`, `test_conflicts.py` | Presence and live updates; record versions, merges and 409 clashes. |
| `test_photos.py`, `test_auto_cover.py`, `test_thumbs.py` | Photo fetch against fixtures (sources, order, retries, download rules), the automatic cover against a fake Commons, grid thumbnails. |
| `test_places.py` | Place search (provider selection, Nominatim and Google parsing, pacing, caching, key handling), duplicate detection (Python and, under `gjs`, the browser's copy) and the Wikipedia description. |
| `test_immich.py` | The Immich integration against a fake Immich: status, by-date, album and smart search, copying with GPS, the photo cap, uploads never overwritten, the network rules for the configured URL. |
| `test_planner.py`, `test_map_pins.py` | Ratings and tags, ideas, day duplicate, shift-dates and the category registry; the map pins' kinds, the sample trip's tiers, and under `gjs` the declutter rule, taps and fan-out spacing. |
| `test_archive.py` | Trip export, import and the full backup: a large round trip with identical counts and contents, the slug-clash rule, and hostile archives (path traversal, absolute paths, drive letters, backslashes, symlinks, special files, encryption, duplicates, size lies and zip bombs), each checked to leave the data directory exactly as it was. |
| `test_flights.py`, `test_flights_m1.py`, `test_flights_claude.py`, `test_flights_export.py` | The flight store, cadence, caps and live window; per-owner records and visibility; the Flights tab's log and stats; flights export and import. |
| `test_scheduler.py`, `test_trash.py`, `test_admin_panel.py` | Due-time rules on fixed clocks, no self-overlap, failures recorded, malformed settings and the `/api/jobs` routes; the trash and its purge; the admin panel and its records. |
| `test_search_calendar.py` | Global search (fields, accents, anchors, snippets, grouping, ordering, the hit limit, unreadable trips) and the calendar file (folding, escaping, timed, all-day and past-midnight entries, flights in local time). |
| `test_pwa_stats_sun.py` | The manifest and service worker as served, and under `gjs` the worker's routing, the stats strip, and sunrise and sunset against published times. |
| `test_home.py`, `test_globe.py`, `test_sheet.py`, `test_trips_list.py`, `test_trip_view.py`, `test_layout_rules.py` | Home, the globe, the phone sheet, the trips list's sections, the trip view's phone behaviour and *Trip Functions* menu, and CSS layout rules. |
| `test_service.py`, `test_seed.py`, `test_perf.py` | `wanderlost.service` parses and every JS module links (under `gjs`); the sample seed (`--sample`); static files from memory, fingerprinted URLs, gzip and caching headers. |

`tools/render_icons.py` regenerates the PNG app icons from `static/logo.svg`.
