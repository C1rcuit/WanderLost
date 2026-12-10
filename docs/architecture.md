# Architecture

One Python process, standard library only, serving a threaded HTTP server, the JSON API, stored
files and a no-build ES-module front end. There is no database: the data directory is the state.

## Python modules (`wanderlost/`)

| Module | Holds |
|---|---|
| `__main__.py` | Command line: serve, `--sample`, `--serve`. |
| `server.py` | HTTP, routing, the API, the sign-in pages, uploads and stored files, the job definitions (`make_jobs`). All access checks go through `Handler.require_auth()`, so a different sign-in scheme replaces one function. |
| `store.py` | The data format: loading, normalisation, the parse cache, atomic writes, record versions and merges, the category rename. |
| `auth.py` | Accounts (`users.json`), password hashing, sessions, the sign-in throttle and trip roles. |
| `totp.py` | Time-based one-time passwords (RFC 6238 over RFC 4226). |
| `oidc.py` | OpenID Connect sign-in (authorization code flow with PKCE) against one provider, with its own RS256/384/512 verification. |
| `setupgate.py` | The first-admin setup state and the fail-closed rule. |
| `authsettings.py` | Settings → Admin → Authentication: the 2FA and SSO switches, and their one-time migration. |
| `locality.py` | Is a request local? Local and non-local networks, trusted proxies and the client address. |
| `sharelink.py` | View-only share links: tokens, resolution, the whitelisted view and the share page. |
| `imgmeta.py` | Metadata stripping for photos served through a share link. |
| `thumbs.py` | Grid thumbnails from each photo's EXIF preview, cached under `cache/thumbs/`. |
| `live.py` | Presence leases and the Server-Sent Events fan-out (in memory). |
| `photos.py` | Photo sources (Wikimedia, Google Places), downloads, the Wikipedia description fetch and the automatic cover search (`find_cover`). `photos.http_get` is the network boundary it shares with `places.py`. |
| `places.py` | Place search (Nominatim and Google) and the duplicate rules. |
| `immich.py` | The optional Immich client; `immich.http_get` is its one network call. |
| `fx.py` | ECB exchange rates and their cache. |
| `flights.py` | The tracked-flight store, the AeroAPI provider, the polling cadence and the lookup caps: the one shared lookup layer. |
| `flightlog.py` | The Flights tab's read-only log: gathering, stats and per-flight detail. |
| `airports.py` | The airport reference table (IATA code → city, name, coordinates). |
| `search.py` | Global search. |
| `ics.py` | The iCalendar file. |
| `archive.py` | Trip export and import, the full backup, flights export and import, and the archive entry checks. |
| `trash.py` | The trash: records, listing, restore, erase and purge. |
| `scheduler.py` | The background-job scheduler. |
| `settings.py` | The app settings format (`settings.json`). |
| `adminlog.py` | The admin panel's records: sign-ins, audit, issues, outbound calls, health. |
| `assets.py` | The static tree in memory: fingerprinted URLs, ETags and gzip. |
| `sample.py` | The sample trip: real places in Japan, invented plans. |

## Front end (`wanderlost/static/`)

`index.html`, `app.css`, the icons and `manifest.json`; `sw.js` (the service worker, served at
`/sw.js`); `share/` (the share page's own script and style); and `vendor/` with Leaflet 1.9.4
(BSD-2-Clause) and MapLibre GL JS (BSD-3-Clause), both under their licences. The JavaScript is
native ES modules in `static/js/`, served as they are with no bundler. Modules named `…logic.js`
are pure functions kept apart so the tests can run them.

- **Shell and routing:** `main.js` (entry and routing), `boot.js` (a small classic script in
  `<head>` that settles the theme before the first paint), `state.js` (state, API client),
  `util.js` (helpers, `loadLeaflet()`), `ui.js` (dialogs, forms, uploads), `prefetch.js` (hover
  and touch prefetch), `pwa.js` (registers the service worker), `reveal.js`, `sections.js`.
- **Home, Trips and Flights:** `home.js` / `homelogic.js` (Home: map, tiles, location),
  `trips.js` / `tripslogic.js` (trips list and its sections), `stats.js` (the stats strip),
  `flightsclaude.js` / `flightsclaudelogic.js` (the Flights tab), `globe.js` / `globelogic.js`
  (the MapLibre globe), `sheet.js` / `sheetlogic.js` (the phone bottom sheet).
- **Trip view:** `trip.js` (trip view, ideas, editors), `lists.js` (checklist and budget),
  `map.js` (map, pins, divider), `basemaps.js` (the five basemaps), `declutter.js` (pin tiers,
  which pins shrink to dots, what a pin tap does, stacks and fan-out positions), `viewport.js`
  (which pins are in the map's view), `filters.js`, `places.js` (place search, duplicate check),
  `media.js` (photos, gallery, documents), `dnd.js` (drag and drop), `layout.js` (phone layouts
  and the view options), `sun.js` (sunrise and sunset, and the place's time zone), `search.js`
  (the top-bar search), `immich.js` (the Immich picker).
- **Collaboration:** `live.js` / `livelogic.js` (presence and live updates), `conflict.js` /
  `conflictlogic.js` (the clash dialog), `transfer.js` (sharing and ownership).
- **Settings and admin:** `theme.js` (the Settings dialog, appearance and categories),
  `accounts.js`, `jobs.js`, `trash.js`, `admin.js` (the admin panel), `redeem.js` (the
  setup-code page).

## Loading and caching

`main.js` imports each mode's module (Home, Trips, a trip, Flights) when it is first opened, and
Leaflet is fetched only by the map views (`loadLeaflet()` in `util.js`). `assets.py` keeps
`static/` in memory (re-read within a second of a change), with a strong ETag and a gzip copy
(level 6) of every text file. Each file also has a fingerprinted URL,
`/static/v/<digest of its directory>/<path>`, served `Cache-Control: public, max-age=31536000,
immutable`; the page's links and its `<meta name="wl-assets">` map use them, and relative imports
keep working because a whole directory shares one digest. An old digest gets the current file
with `no-cache`, never a 404. Plain `/static/` URLs, `/` (`private, no-cache`) and photos are
revalidated with their ETag, a 304 when unchanged.

`prefetch.js` fetches a view's modules (and a trip's JSON) when a pointer rests on a link for 65
ms or a finger touches it: only the read-only views on its allowlist, never a link with a query
string, an action word (sign-out, delete, edit, admin, settings, …) or inside an element with
class `no-prefetch`, and never with Save-Data on or on 2G. Its requests carry
`X-Purpose: prefetch` (the browser's own carry `Sec-Purpose`) and the server logs them.

**Server-side caches.** The trip parse cache (keyed on inode, size, mtime and ctime) also holds
each trip's summary and folded search text, so the trips list, the flight log and search do not
re-parse unchanged files. Share-link photos are found directly from the token's trip.

## Styles

`app.css` is built on design tokens (CSS custom properties on `<html>`). A palette sets the base
tokens (`--bg`, `--surface`, `--surface-2`, `--text`, `--muted`, `--accent`, `--accent-ink`,
`--border`, status colours, two gradient tints and three shadows); radii, gradients and hover
states are derived from them. A new palette is one more `[data-theme="..."]` block, plus its name
in `settings.py` and `static/js/theme.js`.
