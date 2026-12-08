# Wanderlost — technical reference

This is the detailed companion to the [README](README.md). The README covers what Wanderlost
is, its main features and how to deploy it. This document covers everything else: how each
feature behaves in detail, the security model, the data formats, the HTTP API, the internals
and the tests. It describes the app as it is now; where something changed over time, only the
current behaviour is documented.

## Contents

- [Design principles](#design-principles)
- [Feature reference](#feature-reference)
  - [Home, Trips and Flights](#home-trips-and-flights)
  - [Trip view](#trip-view)
  - [Days, entries and ideas](#days-entries-and-ideas)
  - [Map](#map)
  - [Reservations, documents and photos](#reservations-documents-and-photos)
  - [Automatic cover](#automatic-cover)
  - [Checklist and budget](#checklist-and-budget)
  - [Search](#search)
  - [Calendar file](#calendar-file)
  - [Stats, sunrise and sunset](#stats-sunrise-and-sunset)
  - [Settings, categories and appearance](#settings-categories-and-appearance)
  - [Install as an app (PWA) and offline use](#install-as-an-app-pwa-and-offline-use)
- [Flight tracking](#flight-tracking)
- [Accounts, sign-in and security](#accounts-sign-in-and-security)
  - [First run and the fail-closed gate](#first-run-and-the-fail-closed-gate)
  - [Accounts](#accounts)
  - [Passwords, throttling and sessions](#passwords-throttling-and-sessions)
  - [Two-step codes (TOTP)](#two-step-codes-totp)
  - [Authentication settings](#authentication-settings)
  - [Sign in with OpenID Connect](#sign-in-with-openid-connect)
  - [Password sign-in only on the local network](#password-sign-in-only-on-the-local-network)
  - [Roles and trip sharing](#roles-and-trip-sharing)
  - [Break-glass shared password](#break-glass-shared-password)
  - [API token](#api-token)
  - [Connection limits](#connection-limits)
- [Collaboration: presence, live updates and concurrent edits](#collaboration-presence-live-updates-and-concurrent-edits)
- [Share links](#share-links)
- [Online services](#online-services)
  - [Fetching place photos](#fetching-place-photos)
  - [Photos from Immich](#photos-from-immich)
  - [Place search and descriptions](#place-search-and-descriptions)
  - [Exchange rates](#exchange-rates)
- [Background jobs](#background-jobs)
- [Trash](#trash)
- [Admin panel](#admin-panel)
- [Configuration reference](#configuration-reference)
- [Deployment details](#deployment-details)
- [Data directory format](#data-directory-format)
  - [Layout](#layout)
  - [settings.json](#settingsjson)
  - [Accounts, access and activity files](#accounts-access-and-activity-files)
  - [trip.json](#tripjson)
  - [Exchange-rate cache](#exchange-rate-cache)
  - [Tracked-flight store](#tracked-flight-store)
  - [Rules for hand edits and import scripts](#rules-for-hand-edits-and-import-scripts)
- [Export, import and backup](#export-import-and-backup)
- [HTTP API](#http-api)
- [Architecture](#architecture)
- [Development and tests](#development-and-tests)

---

## Design principles

1. **No personal information in the source.** The repository holds only code and obviously
   fictional sample content. The sample's "Isle of Quillan" is invented, and its coordinates
   are in open ocean. All user data lives in `DATA_DIR`, outside the code tree, and
   `.gitignore` excludes the default data folders.
2. **Everything is editable.** Anything the app displays can be changed in the UI: trip name,
   dates, summary, notes, cover and caption; day titles, dates and notes; every entry field,
   including travel time; every flight and reservation field; every checklist item and expense
   field; and photo captions and document names. Any picture or document can be replaced or
   removed.
3. **Self-contained and portable.** One Python process using only the standard library, no
   external accounts and no build step. A Dockerfile and compose file are included. The only
   network resource the browser itself fetches is map tiles (OpenStreetMap for streets,
   OpenTopoMap for topographic, Esri for satellite, dark and light), none of which needs a key;
   the tile variables in the [configuration reference](#configuration-reference) can point them
   elsewhere or turn the extra layers off.
4. **Files on disk are the source of truth.** The data is human-readable JSON that you can edit
   by hand, with a lenient loader, atomic writes and a one-step backup.
5. **Only your own data.** No recommendations, ads or "explore" features. Place search finds
   what you ask for, and nothing is added to a trip unless you pick it.
6. **Outbound traffic is limited and accountable.** The app works offline. The server (never the
   browser) contacts outside services only for: buttons you press (*Fetch photos*, *Fetch
   description*, place *Search* / *Look up*, *Update rates*), the background jobs (exchange
   rates, photos for located entries without any, live flight status when a FlightAware key is
   set), the automatic cover for a new trip (unless turned off), OpenID Connect sign-in (when
   configured) and your own Immich server (when configured). Each is listed in
   [Online services](#online-services), [Background jobs](#background-jobs) and
   [Flight tracking](#flight-tracking), each can be turned off, and every call is counted in the
   [admin panel](#admin-panel). What is fetched is stored in the trip folder and is ordinary
   local data from then on.

---

## Feature reference

The README's [Features](README.md#features) section is the overview; this is the detail.

### Home, Trips and Flights

The top bar has three modes:

- **Home** puts every trip on one map (a 3D globe drawn with MapLibre GL, or Leaflet's flat map
  where the globe cannot be drawn or is switched off), with overlay tiles listing upcoming trips
  and flights and the trips on the map. While a trip is under way it tracks today: with the
  browser's permission, it shows your own position on the map and gives directions to the next
  stop. Browsers give no position to a plain-HTTP page that is not `localhost`. On phones the
  tiles become one scrolling column in a bottom sheet.
- **Trips** lists the trips in two collapsible sections, *Upcoming / Active* and *Archived*,
  each trip with a large cover, its dates and a short summary, under a
  [stats strip](#stats-sunrise-and-sunset). *Import trip…* and *+ New trip* sit at the top, and
  *Add sample trip* adds a fresh copy of the fictional sample.
- **Flights** is the [flight tracker](#flight-tracking).

### Trip view

The trip's cover runs across the top as a wide hero band, with the name, dates and summary over
it (a gradient in the accent colour when there is no cover). The itinerary is on the left and a
large map on the right. Drag the divider to resize the map; double-click it, or use *Minimise
map*, to fold the map away. Section tabs under the cover switch between the itinerary, Ideas,
flights, reservations, the checklist and the budget.

- **Trip Functions.** Two buttons sit on the cover band: *Edit trip*, and *Trip Functions*, a
  menu with the trip's other actions: *Fetch photos*, *Shift dates…*, *Replace cover* (or *Add
  cover*) and *Remove cover*, *Share…*, *Export ZIP* and *Add to calendar (.ics)*. It closes on
  Escape or a tap outside, and works from the keyboard (arrow keys, Home, End).
- **Expand all / Collapse all.** The two small arrow icons beside the *Itinerary* heading open
  or fold every day. Folding or opening a day, alone or all at once, keeps your place: the
  header you tapped stays where it was on the screen.
- **Day selector.** Above the days, a row of *Day 1, Day 2…* chips stays pinned under the section
  tabs while you scroll, highlights the day you are reading, and scrolls to a day when clicked.
- **Pins in view.** A narrow list on the left of the map shows the pins currently inside the map,
  numbered as on the map and in travel order, and follows every pan and zoom. Pins hidden by the
  filters are left out. Clicking a row zooms to that pin and opens it, as *View on map* does. The
  arrow (‹) on the list's header collapses it, leaving a small arrow (›) on the map's edge to
  bring it back; the choice is saved in the browser, at every screen width.
- **Phones.** On narrow screens the trip view has two layouts. *Switch* (the default) gives the
  map or the itinerary the whole screen, with an *Itinerary / Map* button at the bottom to swap
  them. *Split* shows the map above the scrolling itinerary. The choice is made in *Settings* (under
  *Appearance* for admins, *Layout* for other accounts) and is saved in the browser only. Changing layout keeps the
  map's position, an open pin and your place in the itinerary. A day's *Map* button frames that
  day on the map; in *Switch* it also brings up the map, and *Itinerary* returns you to the same
  place in the list.
- **Directions.** Every entry, idea and pin info box has a directions icon that opens the place
  in Google Maps directions.

### Days, entries and ideas

- **Days** collapse and can be renamed. Each has its own colour, its own entries in order, and
  travel times between the entries. Entries can be added, edited and deleted, and dragged to
  reorder them within a day or move them to another day. The entry editor also has *Day* and
  *Position* fields for keyboard and touch use. Days, flights and reservations can be reordered
  by dragging too. *Duplicate* in the day editor copies a day (entries, travel, photos and
  documents, all with new ids and their own file copies) right after it. *Shift dates…* under
  *Trip Functions* moves the trip's dates, every day, flight and reservation by a number of
  days, earlier or later.
- **Ideas.** Under the days, an Ideas list holds places with no day yet. Ideas are entries like
  any other (with a ★ pin when located). Drag an idea onto a day, or an entry into Ideas, or use
  the editor's *Day* field.
- **Ratings and tags.** An entry can carry a 0–5 star rating and tags. Tags show as chips in the
  list; clicking one filters the map and list to entries with that tag.
- **Locations** are found with [place search](#place-search-and-descriptions) in the entry
  editor, picked by clicking the small map, or typed as coordinates. Before a pinned entry is
  saved, the editor warns about a likely duplicate in the trip.
- **Descriptions.** *Fetch description from Wikipedia* fills the entry's description with the
  lead of the place's Wikipedia article, linked to its source and shown under the entry's title.
  Your own notes are never touched.

### Map

- Each entry with a location is a pin, filled with its day's colour (the same colour as the
  day's header) and numbered to match the list. Ideas have no day, so their pins are a muted grey
  (dashed, marked ★). Categories filter pins but never colour them.
- Clicking a pin opens its details, with a *Show in list* link. *View on map* on an entry zooms
  to its pin.
- Selecting a day (its header or its *Map* button) frames that day's pins and draws a dotted line
  through them in travel order. *Save view* keeps the current map position for that day.
- **Decluttering.** Pins are never merged into count bubbles. Where they crowd each other, minor
  pins shrink to small dots in their day's colour (white ring); at the whole-trip zoom most are
  dots. Tapping a dot zooms in, centred on it, until the pins there have room; a pin shown
  full-size opens its details as usual. Hotel, airport and train-station pins always stay
  full-size: a hotel is a rounded rectangle with a home icon and its number, an airport a plane,
  a station a train (still in the day's colour). Which entries get them is set by their category
  ([*map pin*](#settings-categories-and-appearance)).
- **Stacks.** Pins at the same spot (or too close to separate even fully zoomed in) show as a
  stack, earliest on top, with the layers beneath peeking out in their day colours. Tapping a
  stack fans it out: each pin moves a little around the spot on a short leg, full-size and
  tappable. Tapping the map, zooming or dragging folds them back.
- **Filters** above the map show or hide pins by category, status (*Planned*, *Booked*: has a
  confirmation number, *Idea*), day, tag, and "only with photos", and turn the route line on or
  off. List entries that are filtered out are dimmed in step. Filters are not saved.
- **Basemaps.** The layers button switches between *Streets*, *Topographic*, *Satellite*,
  *Light* and *Dark* (any of the extra four can be turned off by configuration). Without a choice
  the map follows the theme: dark palettes use the dark layer, light palettes the streets layer.
  A choice made with the button lasts until the browser tab is closed. The Home and Flights
  globes use the same basemaps.

### Reservations, documents and photos

- **Reservations & documents.** Each booking has a type, confirmation number, dates, address,
  cost and notes, and the trip has its own documents. Trips, entries, flights and reservations
  all take uploads (JPG, PNG, PDF, TXT), which preview in the app.
- **Photos.** Each trip has a cover image, and each entry can have photos, shown as small
  thumbnails in the day list (up to six; past that the sixth is a "+N" that opens the rest) with
  a gallery view. The grids use small thumbnails made from each photo's own EXIF preview (about
  160 px, cached under `cache/thumbs/`, originals never changed); full pictures are used for the
  trips-list covers, the trip header and the gallery. Any photo or document can be replaced,
  renamed, captioned or removed.
- **Photo fetch** pulls up to 9 photos of an entry's place: *Fetch photos* in the entry editor
  for one entry, *Fetch photos* under *Trip Functions* for every located entry that has none yet.
  See [Fetching place photos](#fetching-place-photos). With Immich configured, *Add from Immich*
  copies photos from your own library ([Photos from Immich](#photos-from-immich)).

### Automatic cover

When a trip is created, the app looks up one landscape photo of the place its name describes
("Trip to Japan 2027" searches for *Japan*; "Italy & Greece" for *Italy Greece*, then *Italy*)
on Wikimedia Commons (no key; openly licensed), downloads it into the trip's own images folder
1920 px wide (a standard Wikimedia size), and makes it the cover. It is only a starting default:
it is set only while the trip has no cover, never over one you chose, and *Replace cover* /
*Remove cover* work on it as on any other. The photo's creator, licence and Commons page are kept
with it (`cover.auto: true`, `source`, `source_url`, `title`, `creator`, `license`,
`license_url`) and shown under it when the cover is opened. Creating the trip never waits for
the search: nothing found, a network error or an unsuitable picture just leaves the trip without
a cover. Portrait, small and panorama-strip pictures are skipped. The trip's name is sent to
Wikimedia; `WANDERLOST_AUTO_COVER=off` turns this off. The lookup is logged as `auto-cover`.

### Checklist and budget

- **Checklist.** A to-do list per trip. Tick an item to save it at once. Each item has a label
  and notes, and the section header shows progress ("2 of 4 done"). Type into the box under the
  list and press Enter to add an item quickly.
- **Budget.** Expenses per trip, each with a label, category, amount, currency, status (`paid`,
  `planned`, `estimated`, or your own word) and detail. Amounts show with thousands separators
  and two decimals. The section shows a total per currency, plus how much of each is paid so far
  (expenses whose status is `paid`) and how much is still to pay.
- **Currency conversion.** Each trip has a display currency (chosen in the Budget section; by
  default the first expense's currency, else USD). Under the per-currency totals the Budget shows
  an approximate combined total, paid so far and still to pay in that currency, converted at the
  European Central Bank's daily reference rates and labelled with the rate date. No API key is
  needed. Expenses in a currency the ECB does not publish are left out of the combined total, and
  the page says so. Stored amounts are never changed. Offline, the last saved rates are used;
  with none saved, only the per-currency totals show. See [Exchange rates](#exchange-rates).
- Checklist items and expenses can be added, edited, deleted, and reordered by dragging or with
  their ↑ / ↓ buttons, which work with the keyboard and on touch screens.

### Search

The box in the top bar (or press `/`) searches every trip you may open: entry titles, place
names, towns, addresses, notes, descriptions, tags, categories and confirmation numbers, plus day
titles and notes, flights, reservations and the trips' own name, summary and notes. Matching
ignores case and accents (`zurich` finds *Zürich*). Results are grouped by trip, each with the
matched field and a short excerpt; choosing one opens the trip and brings that entry, day,
flight or reservation into view, pulsing, as *Show in list* does. The server keeps a
pre-folded search text per trip alongside its parse cache, so a search does not re-read every
file.

### Calendar file

*Add to calendar (.ics)* under *Trip Functions* downloads the trip as an iCalendar file (RFC
5545) for any calendar app. Entries with a time are timed events (to their end time, if set);
entries without one are all-day events on their day; flights run from departure to arrival;
reservations with dates are all-day events from their first to their last day. Times are written
as the place's wall-clock time with no time zone ("floating"), exactly as typed, so 09:00 shows
as 09:00 in any calendar. Ideas and entries on undated days are left out. Re-importing the file
updates the same events rather than adding copies. Lines are folded at 75 octets without
splitting a character.

### Stats, sunrise and sunset

- **Stats.** A strip atop the trips list counts the trips, the countries in their itineraries
  (from entries' country codes, which place search fills in), the days on the road (every trip
  from first to last day, past and planned), the countdown to the next departure (or the day of
  a trip under way), and what has been spent: expenses marked paid, per currency, not converted.
- **Sunrise and sunset.** A small note at the foot of each day shows sunrise and sunset at its
  first pinned entry on that date, worked out in the browser with NOAA's solar formulas (no
  network, no key), in the place's local time from the entry's country code (and longitude, in
  countries with several zones). Without a country code the time zone is estimated from the
  longitude and marked `~UTC±n`. Near the poles the note says when the sun stays up or down all
  day. Days with no pinned entry or no date show no note.

### Settings, categories and appearance

*Settings* in the top bar opens a dialog with a category list on the left (a scrolling strip on
phones). Admins see **Appearance**, **Categories**, **Account**, **Data** (full backup and the
[Trash](#trash)), **Jobs** ([background jobs](#background-jobs)) and **Admin** (accounts, the
[admin panel](#admin-panel) and the shared-password switch). Other accounts see **Account** and
**Layout** (the per-browser phone layout, which admins find at the foot of Appearance) only. Each pane is built the first time it is opened.

- **Categories** lists the categories with their label colours (used for category labels and
  filter chips; pins always take their day's colour): add, rename, recolour or delete them, and
  choose each one's *map pin*: regular, hotel, airport or train station (defaults: *lodging* →
  hotel, *airport* → airport, *train station* → station; a category list saved before this choice
  existed gets the same defaults by name). Entries store the category's *name*. Renaming a
  category also renames it in every entry of every trip. Deleting a category leaves the entries'
  names as they are; their labels turn neutral grey until a category of that name exists again.
  A category typed in an entry that is not in the list is grey too.
- **Appearance** sets the mode (*System*, *Light* or *Dark*), the palette used for each
  (*Daylight* or *Paper* for light, *Night* or *Slate* for dark) and the accent colour: one of
  eight swatches, any colour from the picker, or the palette's own. Text on the accent is
  switched between white and black to keep a contrast of at least 4.5:1. *System* follows the
  device's setting and changes with it. The choice is app-wide, saved on the server in
  `settings.json`, and the page is sent already in the saved theme, so it never flashes the
  wrong one.
- **Account** changes your display name and password.

### Install as an app (PWA) and offline use

Wanderlost is a Progressive Web App: browsers that support it offer *Install* / *Add to Home
Screen*, which opens it in its own window with the compass-pin icon. A service worker keeps the
app shell (the page, its start scripts, styles and icons; under 200 KB) so the app opens quickly
and still opens offline; other scripts are kept once used. The page itself always comes from the
server when it answers (network first), so an update reaches an installed app on its next
launch. For offline reading it also keeps the last copy of the trips list, the trips you opened,
settings and flights (never a search, a live update or your sign-in details), and up to 150
photos you viewed (never documents). Signing out empties those two caches, as does a session
that has ended. When Wanderlost is updated, the worker replaces its cache with the new files and
the page asks for a reload. The worker never answers `/api/` or `/files/` requests from its
shell cache. Browsers only allow service workers over HTTPS or on `localhost`, so on a
plain-HTTP LAN address the app works without install or offline start.

---

## Flight tracking

Overview: README [Flight tracking](README.md#flight-tracking). The Flights tab tracks the flights on your trips, and any flight you add by hand (*Add a
flight*: airline, flight number and date; it belongs to the account that added it), with live
status: delays, gates, terminals, baggage claim, the aircraft working the flight, and where that
aircraft is coming from. Flights on trips register themselves automatically whenever the flight
list is read.

It needs a FlightAware AeroAPI key in `WANDERLOST_FLIGHTAWARE_KEY`. Without a key the tab is
dormant: it lists what would be tracked with the booked times, explains itself, and nothing is
ever looked up. AeroAPI's personal tier is pay-as-you-go with a small free monthly allowance, so
polling is deliberately frugal: a lookup only writes a new snapshot when something material
changed, and the cadence adapts to the flight. The `flight-watch` [job](#background-jobs) ticks
every 5 minutes and looks up only the flights that are due:

| Time to departure | Checked at most every |
| --- | --- |
| More than 48 hours | 6 hours |
| 48–12 hours | 30 minutes |
| Under 12 hours | 5 minutes |
| While en route, until the final hour | 30 minutes |
| The final hour, and until 2 hours after the expected arrival | 5 minutes |
| Not arrived 2 hours after its expected arrival | 1 hour |
| Arrived or cancelled, or 36 hours after departure | Never again |

A lookup that failed (an unknown flight number, a refused key, a rate limit) is not retried more
often than every 30 minutes.

**Caps.** A per-day counter (300 lookups) and a per-month counter (900, inside the free
allowance), both shown on the flight-watch job in *Settings → Jobs* and in the admin panel's
health view, cap spending. Each lookup is counted before it is sent, so concurrent refreshes
cannot overshoot either cap. FlightAware's live window reaches about two days ahead and ten days
back, so a flight outside it is never queried: its page shows the booked (or recorded) times and
says why.

**The tracker** (`#/flights`) lists upcoming flights, or previous ones, and opens a detail page
per flight (`#/flights/flight/<key>`): gates, terminals, baggage, delays, the aircraft and its
inbound flight, a flat route map, and on-time figures computed only from the times this app has
tracked for that flight (it never estimates). The list's map is a MapLibre globe; a browser
without WebGL 2 gets the list alone, and each flight's detail page keeps its own flat route map.
Its stats (great-circle miles, flights per year, top aircraft, favourite destinations) come from
the trips and the tracked store through the read-only `GET /api/flightlog` (and
`/api/flightlog/<key>` for one flight), which makes no lookups of its own. The admin's *Refresh*
uses the same `POST /api/flights/<id>/refresh` path as the flight-watch job: one lookup path, one
set of caps. Airport coordinates come from a built-in public reference table
(`wanderlost/airports.py`); a flight touching an airport outside it is counted as unmeasured
rather than as zero miles, and left off the globe.

**Who sees what.** A tracked flight that came from a trip is visible to whoever may open that
trip; a hand-added or imported record is visible to the account that owns it (and admins).
Imported and hand-added records are kept per owner and are merged with a trip's flight only
through an AeroAPI sync, so one account cannot overwrite or spoof another's record. Deleting a
record and forcing a refresh are admin actions (a refresh spends real quota).

**Export and import** of the whole visible flight history are described under
[Export, import and backup](#export-import-and-backup). Tracked flights are stored as
human-readable JSON in `flights/` in the data directory ([format](#tracked-flight-store)).

---

## Accounts, sign-in and security

Overview: README [User management and sharing](README.md#user-management-and-sharing).

Once an account exists, every page, API call and file needs a sign-in (the static assets, the
service worker and [share links](#share-links) excepted). The connection is plain HTTP, so put a
TLS reverse proxy (Caddy, nginx) in front before exposing it beyond your LAN, and set
`WANDERLOST_SECURE_COOKIES=on` if the proxy does not send `X-Forwarded-Proto`. All access checks
go through `Handler.require_auth()` in `server.py`.

### First run and the fail-closed gate

The step-by-step version is in the README's [First-run setup](README.md#first-run-setup).

**First run (bootstrap).** Start a new install with `WANDERLOST_INITIAL_SETUP=on` and an empty
data folder. The app is then in *setup mode*: only requests from `WANDERLOST_LOCAL_NETWORKS`
(loopback by default; add your LAN, or the Docker bridge, to set up from another machine) are
served, as the admin-equivalent "open" user, and others get a 403 page. A notice links to
`/setup`, a one-time form that creates the first **admin** account and signs it in on its
password alone: there is no authenticator step in setup (two-step sign-in is off on a fresh
install and is turned on later, if wanted, under [Authentication settings](#authentication-settings)).
With `WANDERLOST_PASSWORD` set, sign in
with that password first (leave the username empty). Creating that admin writes
`DATA_DIR/setup-complete.json` (a timestamp and format version, mode 600, no secrets) and ends
setup mode for good: `/setup` is gone, and `WANDERLOST_INITIAL_SETUP` no longer has any effect,
even after a restart. An existing install gains the marker on its first start.

**Fail closed.** With no accounts and setup not armed, every request gets a 503 and no sign-in of
any kind works (OpenID Connect, passwords and the shared password included). That covers a
`users.json` deleted, emptied or skipped by a restore once setup was done (the marker is there),
a data folder that holds trips or settings but no accounts (never a genuine first run), and an
unmounted or empty `DATA_DIR` without the first-run switch. A public request sees only
"temporarily unavailable"; a local one also sees the reason and the recovery steps. A
`users.json` that cannot be parsed also answers 503. Production should set
`WANDERLOST_REQUIRE_SIGNIN=on`, which keeps the app closed with no accounts even if the
first-run switch is set by mistake.

**Recovery is done on the host, never through the web.** No page or API call can re-arm setup.
Either:

1. restore `users.json` from a backup into the data folder (the app notices on the next request;
   restarting also works); or
2. re-arm setup deliberately: `touch "$DATA_DIR/initial-setup.arm"` (a regular file, newer than
   `setup-complete.json`; a stale copy from a restore does not count), optionally restart, then
   open `/setup` from the local network and create an admin. This overrides the marker, existing
   data and `WANDERLOST_REQUIRE_SIGNIN`; setup mode is still local-only, and the file is deleted
   when the admin is created (or whenever the app finds accounts).

### Accounts

There is no sign-up page. An admin creates each account under *Settings → Admin → Accounts*
(username, display name, e-mail, admin or not). The app answers with a **one-time setup code**
and a link, `https://<host>/redeem#<code>`: give it to the person by any channel you trust (the
app sends no email). They open it, choose their own password (at least 10 characters), and are signed in (with a
two-step code only if their account already has one set up and switched on). A code works once, for 48 hours, and only its SHA-256 digest is
stored. *Reset code* issues a new one for a forgotten password; redeeming it ends that account's
other sign-ins. Admins can also rename, disable (signed out at once) and re-enable accounts, set
e-mails (used for OpenID Connect linking), and make or remove admins; at least one admin always
stays enabled. Everyone can change their own display name and password under *Settings →
Account* (a password change signs out their other devices). No account is created before the
first admin exists.

### Passwords, throttling and sessions

Passwords are hashed with scrypt (N=2^17, r=8, p=1, a random salt each; the parameters are stored
with the hash and weaker hashes are upgraded at the next sign-in). Sign-in failures all show the
same message, an unknown username costs the same work as a real one, and repeated failures are
slowed down: after 5 for one username (20 for one address) each further failure doubles a
lockout, up to 15 minutes. For an account that must give a code, a right password does not
clear the counters; only a right code does, so a password holder cannot get unlimited code
guesses. Sessions live in memory:
they end after 14 days unused, 60 days after sign-in, at sign-out, at a password change, or when
the server restarts.

The sign-in, setup and redeem forms carry a `form_token` that must match a `SameSite=Strict`
cookie (double submit), so a cross-site post fails. API writes need the `X-Wanderlost` header
(see [HTTP API](#http-api)).

### Two-step codes (TOTP)

Two-step sign-in is **optional**, set by an admin (see [Authentication
settings](#authentication-settings)), and applies to password sign-ins to an account only. The
code is a 6-digit one from an authenticator app (RFC 6238: SHA-1, 30 seconds; Aegis, Google
Authenticator, 1Password and the like).

**When is a code asked for?** Only when all three hold: the master *Two-step sign-in* switch is
on, it is switched on for that account, and the account has a **confirmed** authenticator. Then
a right password answers 303 to `/login/2fa` with a short-lived `wl_2fa` cookie, not a session,
and the session starts when the code is right. In every other case the password alone signs in:

- master switch off: nobody is asked (enrolments are kept, and apply again when it is turned on);
- switched on for the account but no authenticator yet: the password signs in, and the browser
  is sent to `/two-step`, which offers the set-up with a **Skip for now** link. The account is
  never held at a code it cannot produce.

**Setting one up.** Enrolment happens only once signed in: on the `/two-step` offer after a
password sign-in, or under *Settings → Account* (*Set up authenticator*; `POST
/api/me/two-factor/start`, then `POST /api/me/two-factor/confirm` with a code). The new key is
held in server memory for that session (10 minutes, 5 wrong codes) and is written to
`users.json` only when a right code confirms it, so walking away at any point (Skip, Back,
closing the tab) leaves the account exactly as it was: no half-enrolled record. *Replace
authenticator* works the same way and needs the current password first; the old authenticator
keeps working until the new one is confirmed.

A code is accepted for its own 30 seconds and one step either side, and only once: each account
remembers the last step it used, so a code cannot be replayed, and five wrong codes mean entering
the password again. The shared password and OpenID Connect sign-ins have no second step here (the
provider does its own). The key is a shared secret, stored in `users.json` (mode 600) as
`totp_secret` with `totp_last_step`; the per-account switch is `"totp_enabled": true`.

*Lost the authenticator?* An admin presses *Reset 2FA* on the account (`POST
/api/users/<id>/totp-reset`): the key is removed and the account is signed out everywhere; it
signs in with its password and is offered the set-up again. Switching two-step sign-in **off**
for the account (`PATCH /api/users/<id>` `{"two_factor": false}`) removes the key and the switch
together. Without a working admin sign-in, delete the account's `"totp_secret"` and
`"totp_last_step"` lines from `DATA_DIR/users.json` (keep the file valid JSON and mode 600; no
restart is needed, the server rereads the file).

### Authentication settings

*Settings → Admin → Authentication* (admins only: `GET` / `PUT /api/admin/auth`; anyone else gets
403, a signed-out request 401). Changes apply at once, with no restart. Stored in
`DATA_DIR/auth-settings.json` (mode 600, written atomically; see `authsettings.py`):

| Setting | Default | Meaning |
|---|---|---|
| `two_factor` (*Two-step sign-in*) | **off** | Off: no account is asked for a code, anywhere (setup included). On: per account, below. |
| per account (`PATCH /api/users/<id>` `{"two_factor"}`) | off | Shown while the master switch is on. On + authenticator set up: a code at password sign-in. On + not set up: password alone, set-up offered. Off: the key is removed too. |
| `require_sso_remote` (*Require SSO outside local networks*) | **on** | On: while OIDC is configured, password sign-in works only from local networks ([below](#password-sign-in-only-on-the-local-network)). Off: password sign-in works from any network, still subject to the account's two-step state. |

`require_sso_remote` governs the sign-in routes (`/login`, `/login/2fa`, `/redeem`) only. It never
opens first-admin setup to the internet: `/setup` stays local-only whatever it says (and setup
mode serves only local requests in any case). Without OIDC configured there is no SSO to require,
and password sign-in works from any network, as before. No environment variable sets these;
the defaults above are the starting point of a fresh install.

**Migration of an existing install.** The first time the new code finds accounts but no
`auth-settings.json`, it derives the settings from what is there, once, so the posture is
unchanged: every account with a confirmed `totp_secret` gets `"totp_enabled": true`; the master
switch starts **on** if there is at least one such account (else off); *Require SSO outside
local networks* starts **on**. (`users.json` is written first, then the settings file; if the
process stops in between, the next start reaches the same answer; if neither can be written,
the old rule holds, every enrolled account still gives its code, and it is retried.) A fresh install (no accounts)
writes nothing until the first admin exists and then stores the defaults. From then on the file
is authoritative and is never derived again over an admin's changes. A settings file that
cannot be read is never overwritten: the app logs it and runs strict (both switches on, which
asks a code only of accounts that are switched on and already enrolled), and refuses changes
until the file is fixed or removed on the host.

### Sign in with OpenID Connect

With `WANDERLOST_OIDC_SECRET` set (and `WANDERLOST_OIDC_ISSUER` and
`WANDERLOST_OIDC_REDIRECT_URI`), the sign-in page leads with a **Sign in with Authelia** button
(the provider it was built and tested against; any standard provider works). Wanderlost is a
confidential client using the authorization code flow with PKCE (S256) and
`client_secret_basic` at the token endpoint, asking for the scopes `openid profile email`.
Register the client at the provider with those settings, each callback URL you serve
(`https://<host>/oidc/callback`), and plain JSON userinfo. For Authelia, roughly (with
`WANDERLOST_OIDC_ISSUER=https://auth.example.com` and
`WANDERLOST_OIDC_REDIRECT_URI=https://wanderlost.example.com/oidc/callback`):

```yaml
identity_providers:
  oidc:
    clients:
      - client_id: wanderlost
        client_name: Wanderlost
        client_secret: '<the hashed secret>'
        authorization_policy: two_factor
        redirect_uris: ['https://wanderlost.example.com/oidc/callback']
        scopes: [openid, profile, email]
        grant_types: [authorization_code]
        response_types: [code]
        require_pkce: true
        pkce_challenge_method: S256
        token_endpoint_auth_method: client_secret_basic
        id_token_signed_response_alg: RS256
        userinfo_signed_response_alg: none
```

**What is checked:** the `state` must come back to the same browser (a cookie) and match a
pending sign-in, once, within 10 minutes; the ID token's RS256/RS384/RS512 signature must verify
against the provider's published keys (anything else, `none` included, is refused); its issuer,
audience (and `azp`), expiry, issue time and `nonce` must be right; and the `sub` that the
userinfo endpoint returns for the access token must be the ID token's. Any failure shows one
generic message; the reason goes to the server log (the callback's `code` and `state` are
redacted from the request log).

**Who you become.** The provider's `sub` is stored on the account it signs in as (`oidc_issuer`,
`oidc_sub` in `users.json`), and later sign-ins find the account by it. At the first sign-in,
Wanderlost links to an existing account whose **username** equals the `preferred_username`
claim, or whose **e-mail** equals the `email` claim (unless the provider says
`email_verified: false`). If the two point at different accounts, or the account is already
linked to another identity, nothing is linked and an admin sorts it out (*Unlink Authelia* on the account
clears a link). Only when nothing matches is a new account created: non-admin, without a password, named
after `preferred_username`. No account is created before the first admin exists.

### Password sign-in only on the local network

While OIDC is on and *Require SSO outside local networks* is on (the default; see
[Authentication settings](#authentication-settings)), the password form (with the shared
password, `/redeem` and `/setup`) is shown and accepted only for requests whose TCP peer is
local. Switching it off lets the password form work from any network; `/setup` stays local-only
regardless. By default that is loopback only; list
your own networks in `WANDERLOST_LOCAL_NETWORKS`, and any addresses inside them that relay
outside traffic (a tunnel endpoint, say) in `WANDERLOST_NONLOCAL_NETWORKS`, which always wins.
Other requests get the OIDC button alone, and a password post from them is refused with 403. The
peer address decides, not a header: a header from a remote client changes nothing.

One exception narrows the rule: when the peer is a trusted proxy (loopback, i.e. a reverse proxy
on the same machine, or an address in `WANDERLOST_TRUSTED_PROXIES`) and sends `X-Forwarded-For`,
the client it names (the right-most entry that is not itself a trusted proxy) must be local too.
So a proxy that serves the public internet must set `X-Forwarded-For`, as Caddy, nginx and Nginx
Proxy Manager do by default. Where every local request arrives through a proxy,
`WANDERLOST_LOOPBACK_XFF_REQUIRED=on` makes a loopback peer that sends no `X-Forwarded-For`
non-local. The peer must still be local in its own right: trusting a proxy on another host only
tells its clients apart in the records and the throttle, unless that host is also in
`WANDERLOST_LOCAL_NETWORKS`. Put it in `WANDERLOST_NONLOCAL_NETWORKS` as well to keep everything
it forwards off the password sign-in. If a CDN sits in front of that proxy, list the CDN's
published ranges in `WANDERLOST_TRUSTED_PROXIES` too (or have the proxy restore the real client
address), or the CDN's edge is what the records show. A session, once made, works from anywhere.

The client address used in the sign-in log, the audit log, the per-address throttle and this
locality rule is the peer, or for a trusted proxy the right-most `X-Forwarded-For` entry that is
not itself a trusted proxy; any other peer's header is ignored.

### Roles and trip sharing

Each trip has an **owner**, the account that created or imported it. On the trip, *Trip
Functions → Share…* (owner only) gives other accounts **editor** (changes the content) or
**viewer** (reads only; the server refuses their writes) access, and hands the trip to another
account (*Transfer ownership*; the old owner stays on as an editor). Only the owner deletes a
trip or changes who has access. Someone a trip is shared with can *Leave trip*, which removes
only their own access. Everyone sees just their own trips and those shared with them, also in
search and on the Flights tab. **Admins** see and can do everything (their access shows as
*admin*, not as owner), and only admins change app-wide things: Settings (theme, categories,
jobs, the shared-password switch, the authentication settings), accounts, the full backup, the trash, the admin panel and the
Immich library. Trips from before accounts belong to the first admin.

### Break-glass shared password

`WANDERLOST_PASSWORD` keeps working as an admin sign-in (leave the username empty) so you cannot
lock yourself out while setting up. Once an admin account works, switch it off under *Settings →
Admin → Shared password* (`{"auth": {"break_glass": false}}` in `settings.json`): its sessions
end and it can no longer sign in. Switching it off is refused while no admin account has a
password. Unsetting the variable and restarting does the same.

### API token

With sign-in on, set `WANDERLOST_API_TOKEN` too, and API calls (`/api/...`) and file reads (`GET
/files/...`) may send `Authorization: Bearer <token>` instead of signing in. It acts as an admin.
Pages still need the sign-in. Write requests with the token send the header `X-Wanderlost: 1`.
The token is compared in constant time, is never returned by any route, and opens everything, so
treat it like a password: a long random value (`python3 -c "import secrets;
print(secrets.token_urlsafe(32))"`), kept out of scripts you share.

```sh
curl -H "Authorization: Bearer $WANDERLOST_API_TOKEN" http://<host>:8420/api/trips
curl -H "Authorization: Bearer $WANDERLOST_API_TOKEN" -O http://<host>:8420/files/<slug>/<file>
```

### Connection limits

Each connection is handled on its own thread. `WANDERLOST_SOCKET_TIMEOUT` (default 60 s) closes a
connection whose read or write waits longer, so a client that stops part-way through a request
no longer holds a thread for ever; live-update streams write a keepalive every 20 seconds and are
unaffected. `WANDERLOST_MAX_CONNECTIONS` (default 128) caps connections handled at once, streams
included; one over the cap is answered `503` with `Retry-After: 5` straight away. The listen
backlog is 64. Live-update streams are further capped at 64 in the process and 8 per account.
Request bodies with JSON nested too deeply are refused with 400.

---

## Collaboration: presence, live updates and concurrent edits

**Who's here and live updates.** While a trip is open, the page tells the server every 15 seconds
what it is looking at (a day or a section), and the trip header shows an initials avatar for each
person viewing it, with a tooltip such as "viewing Day 3 — Rome" (the cluster appears once
someone else is there). A lease lasts 45 seconds after its last heartbeat. A save by anyone lands
on everyone's screen within a moment: the changed item is redrawn in place with a short "Grace
changed this · just now" marker, and an item you are editing yourself is never swapped under you
(its form says it changed elsewhere instead). This travels over one Server-Sent Events stream per
open trip (`GET /api/trips/<slug>/events`), which needs no configuration; behind a proxy, make
sure it does not buffer `text/event-stream` responses (Caddy, and nginx with the
`X-Accel-Buffering: no` the server sends, are fine). A subscriber that falls too far behind (64
queued events) is closed; its browser reconnects and refetches. Presence lives only in memory and
is never saved; it follows the same access rules as the trip itself, and anyone who loses access
drops out of the list at once.

**When two people edit at once.** You never lose someone else's work by saving yours, and they
never lose yours. Each item (a day, an entry or idea, a flight, a reservation, a checklist item,
an expense, and the trip's own details) remembers how many times it has been saved. When you open
a form, the app notes that count. When you press Save:

- *Nobody else saved it meanwhile* (almost always): it saves, exactly as before.
- *Someone else saved it, but changed different things* (say Grace fixed the title while you
  added notes): both changes are kept, and a short message tells you whose changes were kept as
  well.
- *You both changed the same thing* to different values: nothing is saved yet. A dialog shows
  that field with **theirs** (who set it, and when) beside **mine**. Pick one per field (theirs
  is picked to start with, since it is already saved), or use *Keep all mine* / *Use all
  theirs*, and press *Save my choices*. *Cancel* takes you back to your form with your typing
  intact.
- *You delete or drag something someone has just changed*: you are asked first ("Grace edited
  this entry since you opened it"), so a delete never throws away a change you have not seen.

If two people change something to the same value, that is not a clash. One-tap controls (ticking
a checklist box, saving a day's map view, a photo caption, the budget's currency) change only
their one value and are not checked. Scripts using the API are unchecked unless they opt in (see
`base_version` under [HTTP API](#http-api)). The checks rely on one Wanderlost server process
owning the data folder (the normal setup): two server processes on the same `DATA_DIR` are not
supported.

---

## Share links

A trip's owner (or an admin) can make a link that lets **anyone who has it** read that one trip,
with no account: open the trip's *Share* dialog and use *View-only link*. Pick how long it lasts
(7 days, 30 days, or no expiry; 30 is the default), press *Create link*, then *Copy link*. Treat
the link like a key: whoever holds it can look, and it can be forwarded.

- **What it shows.** A separate, read-only page rendered on the server from a whitelist of
  fields: the cover, the days with their times, places, addresses, notes, descriptions, travel
  and photos, a map with the pins (pan and zoom only), flights (airline, number, route, times)
  and reservations (kind, name, provider, dates, address).
- **What it never shows.** Documents and attachments of any kind (they can hold booking
  references and personal details), confirmation codes, seats, costs, expenses and budget
  totals, the checklist, flight and reservation notes, the trip's own notes, the Ideas list, the
  activity log, who the trip is shared with, and any other trip. The page has no buttons, forms
  or editing code; its one script only draws the map from data already in the page, and its own
  security policy (`connect-src 'none'`, `form-action 'none'`) forbids it from calling the app's
  API. The link opens nothing else: `/api/...` and `/files/...` refuse it.
- **The token.** 256 random bits (`secrets.token_urlsafe(32)`), shown to the owner once, in the
  reply that makes it. Wanderlost keeps only its SHA-256 fingerprint in the trip's `meta.json`,
  so it cannot show the link again: if you lose it, make a new one. A presented token is hashed
  and compared with every live trip's digest in constant time. Unknown, expired, revoked and
  malformed tokens all get one identical not-found page.
- **Expiry and revoking.** The Share dialog shows *active until …*, *expired* or *revoked*.
  *Revoke* ends the link at once. Making a new link also ends the old one at once: there is only
  ever one link per trip. Deleting the trip ends it too.
- **Privacy.** The page tells browsers and search engines not to keep or index it
  (`Cache-Control: private, no-store`, `X-Robots-Tag: noindex, nofollow`) and to send no
  `Referer`, so the map's tile server never sees the link. Wanderlost's own request log writes
  `/s/…` instead of the link. A reverse proxy in front of Wanderlost keeps its own access log: if
  it logs full URLs, the links end up there, so turn that off or redact `/s/` paths there.
  Photos are sent without their EXIF/XMP/IPTC metadata or PNG text chunks (location included);
  the stored files keep it. Photos, unlike the page, may be kept by the browser privately for 5
  minutes; after that it asks again, and a revoked link gets the not-found page. The itinerary's
  small photo tiles use the [thumbnails](#reservations-documents-and-photos)
  (`/s/<token>/thumb/<name>`) where a photo has one.
- **Backups and restores.** A full backup holds each trip's `meta.json`, so it carries the link's
  fingerprint and state (never the link). Restoring a backup brings links back as they were then:
  a link you revoked after that backup works again. After a restore, check the Share dialog of
  shared trips and revoke or remake links as needed. A single-trip export or import never carries
  a link.

---

## Online services

Every outbound call the server makes is HTTPS to a fixed set of public hosts (the one exception
is your own Immich URL), carries a descriptive User-Agent
(`Wanderlost/<version> (self-hosted trip planner; <WANDERLOST_CONTACT>) …`, the contact left out
when unset), and is counted in the [admin panel](#admin-panel). Requests answered HTTP 429 or 503
are retried up to 3 times: after the `Retry-After` the source asks for (capped at 60 s),
otherwise after about 2, 4 and 8 s. The browser never talks to these services and never sees a
key. Fetched results are stored in the trip folder, so afterwards they work offline and travel
with the data.

### Fetching place photos

- **What is looked up.** The entry's `place_name` if it has one, otherwise its title, together
  with its `lat`/`lng`. Entries without coordinates are never fetched.
- **Sources.** By default **Wikimedia**, which needs no key: a Wikipedia geosearch around the
  coordinates picks the place's article (a title matching the name wins, nearest first; failing
  that, the nearest article within 1 km). Photos are taken in this order: the article's lead
  image, the article's other photos (maps, flags, logos and icons are skipped), then geotagged
  Wikimedia Commons photos within 1 km. Only JPG and PNG files hosted on Commons are used, as
  roughly 1024 px thumbnails rather than the originals. If `WANDERLOST_GOOGLE_MAPS_KEY` is set
  when the server starts, **Google Places** (Places API "New": a text search for the name biased
  to the coordinates, then that place's photos) is used instead, and Wikimedia is not contacted.
  Without the key, Google is never contacted.
- **Order.** Fetched photos are added in fetch order, so on an entry with no other photos the
  first one becomes its thumbnail.
- **Per-entry fetch** replaces that entry's previously *fetched* photos with a fresh set, in the
  position the first of them held (or at the end). Photos you uploaded are never removed or
  reordered. Replacing a fetched photo with your own file makes it an upload, so a later fetch
  keeps it.
- **Trip-wide sync** visits every entry that has coordinates and no photos at all, one at a time
  with a 2 second pause between entries, and reports how many entries got photos, were skipped
  (already had photos, or no location), found nothing, or failed. It is one request and can take
  several minutes on a long trip. The nightly `photo-sync` job runs it for every trip.
- **Rate limiting.** An entry that succeeds on a retry counts as fetched. One still refused after
  the retries fails that entry (with no partial set stored); a sync reports it and moves on, and
  a later sync picks it up again.
- **Failures are harmless.** A lookup that finds nothing, or a network or source error, leaves
  the entry exactly as it was.
- **Download discipline.** HTTPS only, a 10 s timeout per request, a 5 MB cap per image, image
  URLs only from the source's own image hosts (`upload.wikimedia.org` and `thumb.wikimedia.org`,
  or `places.googleapis.com`), and the same JPG/PNG signature check as uploads. Anything else is
  discarded. One fetch or sync runs at a time; a second gets HTTP 409.
- **Credit.** Each fetched photo keeps a link to its page on the source (`source_url`), shown
  beside it in the editor and under it in the gallery. Wikimedia photos are under their authors'
  free licences, listed on that page; Google photos are subject to Google's terms.

### Photos from Immich

If you run [Immich](https://immich.app/), an entry's photo panel gains **Add from Immich** once
both `WANDERLOST_IMMICH_URL` and `WANDERLOST_IMMICH_API_KEY` are set (it is invisible otherwise).
Only admins use the Immich library.

- **The picker** opens on the entry's day date, showing the photos taken that day (by the clock
  where they were taken). *Albums* and *Search* (Immich's smart search) are the other modes.
  Thumbnails come from Immich's thumbnail endpoint through the Wanderlost server, so browsing is
  quick and the browser never talks to Immich or sees the key.
- **Chosen photos are copied** into the trip's `images/` folder, like uploads: the trip never
  links to Immich and keeps working if Immich is gone. Each is recorded with
  `"source": "immich"`, `"source_id": "<asset id>"`, the photo's Immich description as its
  caption, and `lat`/`lng` when the photo carries GPS. JPG and PNG originals are copied as they
  are; other formats (HEIC, RAW) and originals over `MAX_UPLOAD_MB` are copied as Immich's JPEG
  preview. Videos are skipped.
- **Limits.** An entry holds at most 9 photos through fetches and Immich (the same cap as a
  fetch); extra picks are reported, not added. A photo already copied to the entry is not copied
  twice. Your uploads are never replaced or reordered, Immich photos are never removed by a photo
  refetch, and new files never overwrite existing ones.
- **The API key.** In Immich: *Account Settings → API Keys → New API Key*, with exactly these
  permissions: `asset.read`, `asset.view`, `album.read`, `library.read`, `user.read`. Put it in
  `WANDERLOST_IMMICH_API_KEY` (in the service's environment file or `.env`, not in a script). The
  key is sent only to the configured URL, in the `x-api-key` header, and no route ever returns
  it; `GET /api/immich/status` answers only `configured`, `reachable` and `authorized`.
- **The one LAN exception.** The Immich URL is usually a LAN address on plain HTTP, so it is
  allowed for that configured address only: requests outside it are refused, redirects are not
  followed, and proxy settings are bypassed. From inside Docker, use the Immich host's LAN
  address, not `localhost`.

### Place search and descriptions

Searches go from the browser to the Wanderlost server, which asks the provider.

- **OpenStreetMap Nominatim (default, no key).** Search, reverse lookup (point → address) and
  place details. Wanderlost follows the
  [Nominatim usage policy](https://operations.osmfoundation.org/policies/nominatim/): searches run
  only when you press Enter or *Search* (never as you type), at most one request per second leaves
  the server, and answers are reused for 10 minutes. Results are © OpenStreetMap contributors
  (ODbL), credited under the results.
- **Google (optional).** When `WANDERLOST_GOOGLE_MAPS_KEY` is set at start, search uses the
  Places API (New) Text Search, the result you pick is completed with Place Details, and reverse
  lookups use the Geocoding API. Nominatim is then not used for search. Google answers are never
  cached: only the fields you save on the entry are kept. To use it, create a key in **your own**
  Google Cloud project, enable **Places API (New)** and **Geocoding API** (photo fetch uses
  Places API (New) too), restrict the key to those APIs, and **set daily quota caps** for each
  API so a mistake cannot run up a bill. The key is read once at start, sent to Google only in a
  request header (Places) or query (Geocoding), never returned by any route, and scrubbed from
  error messages.
- **What a search fills in.** `address`, `lat`, `lng`, `place_name`, `locality` and
  `country_code` (and the title, if it is still empty). With a map centre known, results show
  their distance from it, and *Only near this day's pins* restricts the search to about 15 km
  around the day's pins.
- **Duplicate warning.** On *Save*, a pinned entry is compared with every other pinned entry in
  the trip (days and Ideas). It is flagged when the two are under 100 m apart, or when their
  names (title or place name) match after removing case, accents, punctuation and a leading
  "the", or, for names of 8 or more characters, differ by at most 2 typing edits. The editor
  lists the matches inline; pressing *Save* again keeps both. Nothing is changed automatically.
  The rule exists in Python (`places.py`) and in the browser (`static/js/places.js`), and the
  tests compare the two.
- **Descriptions** use the Wikipedia article the search result links (OpenStreetMap's
  `wikipedia` tag) when there is one; otherwise the article is picked by coordinates the same way
  photo fetch picks it. The article's lead, as plain text and cut at a sentence near 1,500
  characters, goes into `description` and the article's address into `description_source`.
  Disambiguation pages are skipped. A fetch that finds nothing or fails changes nothing.

### Exchange rates

The budget's combined totals use the ECB daily reference rates (`eurofxref-daily.xml`, about 30
currencies, in units per euro), cached in [`fx-rates.json`](#exchange-rate-cache).

- **Freshness.** When the budget asks for rates and the cached `date` is not today (UTC), the
  server tries one refresh. While the table stays out of date (before the ECB publishes at about
  16:00 CET, at weekends and on holidays, or while offline), it retries at most once an hour.
  **Update rates** in the Budget section, or `POST /api/fx/refresh`, fetches at once, and the
  `fx-refresh` job refreshes daily.
- **Fallback.** A failed fetch, or an answer that cannot be read, leaves the cache as it was and
  the last saved table is used, however old. It shows its own rate date. With no table at all,
  the budget shows per-currency totals and a short "exchange rates unavailable" note.
- **Conversion** goes through the euro: `amount / rate[source] * rate[target]`. Same-currency
  amounts are unchanged. Converted totals are rounded to cents for display and never written to
  the trip.

---

## Background jobs

A scheduler thread inside the server starts its jobs on its own. There is no cron, inside or
outside a container, so the plain `python3 -m wanderlost`, the systemd unit and Docker all behave
the same.

| Job | Default | Does |
|---|---|---|
| `fx-refresh` | daily at 06:00, on | Refreshes the ECB exchange rates (as *Update rates* does). |
| `photo-sync` | daily at 03:00, on | Runs the trip-wide photo sync for every trip: entries with a location and no photos get some. Entries that have any photo, and entries without a location, are left alone. |
| `flight-watch` | every 5 minutes, on | Looks up the tracked flights that are due under the [polling cadence](#flight-tracking). Inert without a FlightAware key. |
| `trash-purge` | daily at 04:30, on | Permanently erases everything that has been in the trash for more than 30 days (see [Trash](#trash)). |

- **Control.** *Settings → Jobs* (admins) shows each job's schedule, its last run and result, an
  on/off switch and *Run now*. The same is in the API (`GET /api/jobs`, `PATCH /api/jobs/<name>`,
  `POST /api/jobs/<name>/run`), and the settings and results are kept in `settings.json` under
  `scheduler` (see [settings.json](#settingsjson)).
- **Times** are the server's local time (in Docker, the container's: UTC unless `TZ` is set). A
  job runs at its time of day, or every `interval_minutes` if that is set instead. A fresh
  install starts counting at start-up, so nothing runs the moment the server starts; a run missed
  while the server was off (say at 03:00) is made up once at the next start.
- **Safety.** A job never runs twice at once (a second *Run now* gets HTTP 409). A failure is
  recorded in the job's `last_result` (`ok`, `partial` or `failed`, with a message) and never
  stops the server or the scheduler. If `settings.json` cannot be read, the jobs use their
  defaults, the file is left untouched and results are kept in memory until it is fixed. The
  nightly photo sync takes the photo-fetch lock one trip at a time, so a fetch you start by hand
  waits for at most one trip.
- **Off switch.** `WANDERLOST_SCHEDULER=off` stops jobs from starting on their own (the API and
  *Run now* still work). To stop one job, switch it off in Settings. The jobs themselves are
  defined in `make_jobs()` in `server.py`; the scheduler is `scheduler.py`.

---

## Trash

Deleting a trip moves its folder into `DATA_DIR/.trash`, where it stays for **30 days** and is
then erased for good by the daily `trash-purge` job. Each entry carries a record,
`.trashinfo.json`, inside its folder: type, name, `deleted_at`, `deleted_by` and its origin
(`trips/<slug>`). Entries from before the record existed are still understood: their time is
`meta.json`'s `deleted_at`, else the folder's modification time, and a trip folder named
`<slug>-<YYYYmmdd-HHMMSS>-<4 hex>` came from `trips/<slug>`.

- **Settings → Data → Trash** (admins) lists every entry with its type, name, deletion time, who
  deleted it, where it came from, its size and when it will be erased. *Restore* moves a trip
  back to its old slug (or `<slug>-2`… if that is taken); *Delete permanently* and *Empty trash*
  erase from disk, each behind a confirm. An entry whose origin is unknown can be erased but not
  restored.
- **Safety.** Erasing touches only direct children of `.trash`, found in its listing, and never
  follows a symbolic link; a `.trash` that is itself a link is refused. Hidden names (a leading
  dot) are never acted on. Each clean-up that erases something adds a line to the admin panel's
  *Issues* record (level `info`); manual restores and erases go to the audit log.

---

## Admin panel

*Settings → Admin → Open admin panel* (admin accounts only; `GET /api/admin`, or
`/api/admin/<logins|audit|services|health|resources|issues>`, answers 403 to anyone else). It
shows:

- **Sign-ins:** every attempt, with time, username, client address (behind a trusted reverse
  proxy, the address it forwarded), method (password, shared password, OIDC, setup code), result
  and the second-factor outcome.
- **Audit log:** account, sharing, share-link, trip, settings, job, backup and flight actions
  (not reads of the panel itself).
- **Services:** calls the server makes to AeroAPI, Wikimedia, Wikipedia, Google, Nominatim, the
  ECB, the OIDC provider and Immich: totals, failures, the last outcome and the 200 most recent
  calls. Map tiles are not counted: visitors' browsers fetch them from the tile providers
  directly.
- **Health & resources:** uptime, version and commit, data-folder and flight-store checks, jobs,
  AeroAPI usage against its caps, memory, data-folder size and free disk, sampled when the panel
  opens.
- **Issues:** errors from request handlers, jobs, photo and description fetches and OIDC.

It is built to stay light: no threads, no polling, no database. The records are files in
`DATA_DIR/admin/` (mode 600), each capped at 1,000 entries or 1 MB and trimmed oldest-first.
Outbound calls are counted in memory and written in batches on the scheduler's tick.

---

## Configuration reference

Everything is set through environment variables, read once at start. The README's
[Essential configuration](README.md#essential-configuration) lists the common ones.

| Variable | Default | Meaning |
|---|---|---|
| `DATA_DIR` | `./data` (relative to the working directory) | Where all data lives. Created if missing. |
| `PORT` | `8420` | Listen port. |
| `HOST` | `0.0.0.0` | Listen address. Use `127.0.0.1` for this machine only. Behind a reverse proxy on another host, bind the one address the proxy reaches, or firewall the port to the proxy (and any LAN range that needs direct access): every other path skips the proxy's request buffering. |
| `WANDERLOST_SOCKET_TIMEOUT` | `60` | Seconds one read or write on a connection may wait before it is closed. See [Connection limits](#connection-limits). |
| `WANDERLOST_MAX_CONNECTIONS` | `128` | Connections handled at once; one over the cap gets `503` with `Retry-After: 5`. |
| `WANDERLOST_INITIAL_SETUP` | *(empty: off)* | `on` arms [first-run setup](#first-run-and-the-fail-closed-gate) for a brand-new install: only while no setup-complete marker exists, the data folder held no data when the server started, and `WANDERLOST_REQUIRE_SIGNIN` is off. It has no effect once the first admin exists, so it may stay set. |
| `WANDERLOST_REQUIRE_SIGNIN` | *(empty: off)* | `on` makes an empty account list always a hard 503, whatever else is set, unless setup is re-armed on the host with `initial-setup.arm`. **Set it in production.** |
| `WANDERLOST_SECURE_COOKIES` | *(empty: off)* | `on` marks the sign-in cookies `Secure` on every response. Without it they are `Secure` when the request says it came over HTTPS (`X-Forwarded-Proto: https` from your reverse proxy). |
| `WANDERLOST_PASSWORD` | *(empty: off)* | Optional [break-glass shared password](#break-glass-shared-password). |
| `WANDERLOST_API_TOKEN` | *(empty: off)* | Optional [bearer token](#api-token) for scripts (admin-equivalent). |
| `WANDERLOST_OIDC_SECRET` | *(empty: off)* | The OpenID Connect client secret. Set, it turns on [OIDC sign-in](#sign-in-with-openid-connect) and limits password sign-in to the local network; unset, the app behaves as without OIDC. |
| `WANDERLOST_OIDC_ISSUER` | *(required with the secret)* | The provider, e.g. `https://auth.example.com`; its discovery document is `<issuer>/.well-known/openid-configuration`. With the secret set and no issuer, OIDC stays off and the server logs a warning at start. |
| `WANDERLOST_OIDC_CLIENT_ID` | `wanderlost` | This app's client id at the provider. |
| `WANDERLOST_OIDC_REDIRECT_URI` | *(required with the secret)* | The callback URL registered at the provider, `<origin>/oidc/callback`. Several may be given, comma-separated: the one on the browser's host is used, else the first. |
| `WANDERLOST_LOCAL_NETWORKS` | `127.0.0.0/8,::1/128` (loopback only) | Peer addresses that may use first-admin setup mode (always) and, while OIDC is on, the password sign-in, as comma-separated CIDRs. The value replaces the default, so keep loopback in it (e.g. `127.0.0.0/8,::1/128,192.0.2.0/24`). |
| `WANDERLOST_NONLOCAL_NETWORKS` | *(empty)* | Peer addresses that never count as local, whatever the list above says: for example a VPN tunnel or relay host inside a local range that carries public traffic. |
| `WANDERLOST_TRUSTED_PROXIES` | *(empty: loopback only)* | Reverse proxies on other hosts, as comma-separated IPs or CIDRs, whose `X-Forwarded-For` names the client. Loopback is always trusted. Trust does not make a proxy local: see [Password sign-in only on the local network](#password-sign-in-only-on-the-local-network). |
| `WANDERLOST_LOOPBACK_XFF_REQUIRED` | *(empty: off)* | `on`: a loopback peer that sends no `X-Forwarded-For` is not local (for deployments where every local request arrives through a proxy). |
| `MAX_UPLOAD_MB` | `25` | Largest accepted upload. |
| `MAX_IMPORT_MB` | `512` (the compose file sets `2048`) | Largest trip or flights ZIP accepted by import, both as uploaded and as unpacked. |
| `TILE_URL`, `TILE_ATTRIBUTION` | OpenStreetMap | The *Streets* layer's tile URL template (for example a self-hosted tile server) and its attribution. |
| `DARK_TILE_URL`, `DARK_TILE_ATTRIBUTION` | Esri World Dark Gray Canvas | The *Dark* layer. `off` removes it (dark themes then use the streets layer). |
| `SATELLITE_TILE_URL`, `SATELLITE_TILE_ATTRIBUTION` | Esri World Imagery | The *Satellite* layer. `off` removes it. |
| `TOPO_TILE_URL`, `TOPO_TILE_ATTRIBUTION` | OpenTopoMap | The *Topographic* layer. `off` removes it. |
| `LIGHT_TILE_URL`, `LIGHT_TILE_ATTRIBUTION` | Esri World Light Gray Canvas | The *Light* layer. `off` removes it. |
| `WANDERLOST_FLIGHTAWARE_KEY` | *(empty: off)* | FlightAware AeroAPI key for live [flight tracking](#flight-tracking). Without it the Flights tab shows booked times only. |
| `WANDERLOST_GOOGLE_MAPS_KEY` | *(empty: off)* | Optional Google Maps Platform key (Places API (New) and Geocoding API, your own Cloud project, daily quota caps set). When set at start, place search uses Google instead of Nominatim, and photo fetch uses Google Places instead of Wikimedia (descriptions still come from Wikipedia). |
| `WANDERLOST_IMMICH_URL` | *(empty: off)* | Your Immich API base, e.g. `http://immich.example.local:2283/api` (a bare `http://host:port` gets `/api` added). See [Photos from Immich](#photos-from-immich). |
| `WANDERLOST_IMMICH_API_KEY` | *(empty: off)* | The Immich API key. Both Immich variables must be set for the feature to appear. |
| `WANDERLOST_AUTO_COVER` | `on` | `off` stops new trips from looking up an [automatic cover](#automatic-cover) (which sends the trip's name to Wikimedia). |
| `WANDERLOST_SCHEDULER` | `on` | `off` keeps the [background jobs](#background-jobs) from starting on their own. |
| `WANDERLOST_CONTACT` | *(empty)* | Optional URL or email that reaches whoever runs this instance, e.g. `https://example.com/wanderlost`. It is added to the User-Agent sent to Wikimedia, Nominatim and the ECB, whose usage policies ask for a contact; a value with parentheses, `;`, `\` or non-ASCII characters is ignored. |
| `WANDERLOST_QUIET` | *(empty)* | Any value silences the request log and the scheduler's and admin records' notes on stderr (the tests use it). |

**Docker-only variables** (read by `docker-compose.yml`, not by the app): `WANDERLOST_PORT` (the
host port, default 8420), `WANDERLOST_UID` / `WANDERLOST_GID` (the container's user, default
`1000:1000`) and `TZ` (the zone the background jobs use, default UTC).

**Command line.** `python3 -m wanderlost` serves. `--sample` adds the fictional sample trip to a
data directory with no trips yet and exits; with `--serve` it then serves. `--sample` leaves a
data directory that already holds a trip as it is, so it is safe to leave on.

---

## Deployment details

The README's [deployment guide](README.md#deployment) covers the steps. The details:

- **systemd unit hardening.** `wanderlost.service` is a *user* unit with `UMask=0077` (new files
  are yours alone), `NoNewPrivileges`, `RestrictAddressFamilies` (IPv4, IPv6 and Unix sockets
  only), `LockPersonality` and `MemoryDenyWriteExecute`. Data written before this umask may still
  be group-readable: run `chmod -R go-rwx` on the data folder once. Filesystem sandboxing
  (`PrivateTmp`, `ProtectSystem`, `ReadWritePaths`) is in the unit but commented out: a user unit
  gets it only where unprivileged user namespaces are allowed, and systemd silently ignores it
  elsewhere (Ubuntu 24.04 and later restrict them by default). Check with `unshare -U -r true`
  before enabling it, keeping `ReadWritePaths` equal to `DATA_DIR`. The unit restarts the server
  if it fails (`Restart=on-failure`), and reads secrets from `~/.config/wanderlost/env`
  (`chmod 600`) if it exists.
- **Docker image.** `python:3.12-slim`, the `wanderlost/` package only, running as a system user
  (UID 10001) unless compose overrides it (`user:` in `docker-compose.yml`, default `1000:1000`
  so files in `./data` stay editable on the host). A health check fetches `/healthz` from
  inside the container every 30 s: it answers `ok` to a loopback peer in every state, including
  first-run setup mode (where the gate refuses everything else that is not local, and a
  compose `WANDERLOST_LOCAL_NETWORKS` list replaces loopback); any other peer gets the gate's
  usual answer. The compose file restarts the container (`restart: unless-stopped`), so it needs no
  systemd unit. If job times still look like UTC after setting `TZ`, the image has no zone data:
  mount the host's instead (`/etc/localtime:/etc/localtime:ro` under `volumes`).
- **Reverse proxy.** Terminate TLS in front of Wanderlost. Send `X-Forwarded-Proto` (or set
  `WANDERLOST_SECURE_COOKIES=on`) and `X-Forwarded-For`; list a proxy on another host in
  `WANDERLOST_TRUSTED_PROXIES`; do not buffer `text/event-stream`; and do not log full `/s/…`
  URLs. Bind or firewall the port so the proxy is the only remote path in.
- **One process per data directory.** The parse cache, presence, sessions and edit checks all
  assume one server process owns `DATA_DIR`.

---

## Data directory format

The data directory is the whole state of the app. Back it up by copying it, or with *Download
full backup* (see [Export, import and backup](#export-import-and-backup)). JSON on disk is the
source of truth: the server checks `trip.json` on every request and reuses its last parse only
while the file is unchanged (same inode, size and modification and change times), so hand edits
show up on the next page load and survive restarts.

### Layout

```
DATA_DIR/
  trips/
    <trip-slug>/
      trip.json          the trip: fields, days, entries, flights, reservations, documents, checklist, expenses
      trip.json.bak      the previous version, written before every save
      images/            cover and entry photos
      attachments/       uploaded documents
      meta.json          owner, sharing, share link and deletion record (written on the first save once accounts exist)
      activity.jsonl     one line per content edit: who, what, old and new value
  flights/               tracked flights, one <id>.json each, plus _usage.json (the lookup counters)
  .trash/                deleted trips, erased after 30 days (see Trash); each holds .trashinfo.json
  users.json             accounts: usernames, scrypt password hashes, TOTP keys, setup-code digests (mode 600)
  auth-settings.json     Settings -> Admin -> Authentication: the 2FA and SSO switches (mode 600)
  setup-complete.json    first-admin setup was done: {"format", "version", "completed_at"} (mode 600, no secrets)
  initial-setup.arm      only while setup is deliberately re-armed on the host; deleted by the app
  fx-rates.json          the last exchange-rate table fetched from the ECB (safe to delete)
  settings.json          app settings, e.g. the theme (safe to delete: defaults return)
  settings.json.bak      the previous version, written before every save
  admin/                 the admin panel's records: logins/audit/issues .jsonl, services.json
                         (capped, mode 600, not in the full backup; safe to delete)
  cache/thumbs/<slug>/   photo thumbnails for the grids, made on first view from each photo's
                         own EXIF preview; originals are never changed (safe to delete)
```

- **Slug.** The folder name is the trip's id and appears in its URL (`#/trip/<slug>`). Use
  lowercase letters, digits and `-`, starting with a letter or digit, up to 80 characters. A slug
  is made from the trip's name when the trip is created, and renaming the trip does not change
  it. Folders with other names, or without a `trip.json`, are ignored.
- **Files.** Stored files are named `<8 hex>-<cleaned original name>.<ext>`. In `trip.json` they
  are referenced relative to the trip folder, for example `"images/1a2b3c4d-harbour.jpg"`. Only
  paths matching `images/<name>` or `attachments/<name>` are honoured.
- **Writes are atomic.** The server writes a temporary file, fsyncs it, copies the old file to
  `trip.json.bak`, then renames the temporary file into place.

### settings.json

One JSON object with a section per feature: `theme`, `categories`, `auth` (`{"break_glass":
false}` once the shared password is switched off) and, once a background job has run or been
changed, `scheduler`.

```json
{ "theme": { "mode": "system", "light": "light", "dark": "slate", "accent": "#0f8a7e" },
  "categories": [ { "name": "food", "color": "#d0662b", "pin": "" }, { "name": "lodging", "color": "#8a4fb8", "pin": "hotel" } ] }
```

`mode` is `system`, `light` or `dark`. `light` is `light` (Daylight) or `paper`, `dark` is `dark`
(Night) or `slate`, and `accent` is a `#rrggbb` colour or `null` for the palette's own.
`categories` is the category registry, in display order (names unique ignoring case, up to 40
characters, at most 100). Each category has a `pin`: `""` (a regular pin), `"hotel"`,
`"airport"` or `"station"`; the last three always stay full-size on the map and carry an icon. A
category without the key takes its name's default (`lodging`/`hotel` → hotel, `airport` →
airport, `train station`/`station` → station, anything else regular); an explicit `""` stays
regular. Without the `categories` key the defaults apply (stop, activity, food, lodging,
transport, airport, train station, shopping, other); an empty list is kept empty. Entries are
matched to it by name, ignoring case; an unknown name is drawn in neutral grey (`#8a929b`). The
default list is not written to the file until you change it. Hand edits are read leniently (a
bad value falls back to its default), and sections the app does not know are kept as they are.

The `scheduler` section holds one object per [background job](#background-jobs):

```jsonc
"scheduler": {
  "fx-refresh": { "enabled": true, "time_of_day": "06:00",           // HH:MM, server local time
                  "last_run_at": "2030-05-09T06:00:02+01:00",
                  "last_result": { "status": "ok", "message": "ECB rates for 2030-05-08 (31 currencies)",
                                   "trigger": "schedule", "started_at": "…", "finished_at": "…", "duration_s": 0.4 } },
  "photo-sync": { "enabled": false, "interval_minutes": 720 }      // instead of time_of_day
}
```

`enabled` and the schedule (`time_of_day`, or `interval_minutes` from 5 to 10080, which wins if
both are present) may be edited by hand or through `PATCH /api/jobs/<name>`. `last_run_at` and
`last_result` are written by the scheduler. A missing or bad value means the job's default.

### Accounts, access and activity files

`users.json` holds `{"users": [{"id", "username", "display_name", "email", "pw_hash", "is_admin",
"disabled", "created_at", "totp_enabled", "totp_secret", "totp_last_step", "oidc_issuer", "oidc_sub"}],
"setup_tokens": [{"hash", "user_id", "purpose", "created_at", "expires_at"}]}` (optional keys
appear once used). `pw_hash` is `scrypt$N$r$p$<salt>$<hash>` (empty until the person sets a
password) and a token's `hash` is the SHA-256 of the code. The server rereads the file when it
changes on disk.

A trip's `meta.json` is `{"owner_id", "acl": {"<user id>": "editor" | "viewer"}, "deleted_at",
"deleted_by"}` (`owner_id` null means the first admin), plus `"share_link": {"token_hash",
"created_by", "created_at", "expires_at", "revoked"}` once a [share link](#share-links) has been
made (`token_hash` is the SHA-256 of the link's token, never the token; `expires_at` null means no
expiry; a revoked link also gets `"revoked_at"`).

`activity.jsonl` lines are `{"ts", "user_id", "action", "record_id", "field", "old", "new"}`;
`user_id` is an account id, or `_breakglass`, `_api`, `_open` or `_job`. When one save changes
several fields, `field` is null and `old`/`new` are objects keyed by field; strings over 2000
characters are cut. A field save's line (`"update"`) also ends with `"version"`, the record's
version after it. `GET /api/trips/<slug>/activity` returns the newest 200.

### trip.json

UTF-8 JSON with two-space indentation. Every field is optional when you write the file by hand.
Missing fields take the defaults below, and keys the app does not know about are kept.

```jsonc
{
  "format": "wanderlost-trip",       // written by the app
  "version": 1,                      // format version
  "name": "Trip name",
  "summary": "One line shown on the trips list",
  "start_date": "2030-05-10",        // dates are "YYYY-MM-DD" strings ("" if unknown)
  "end_date": "2030-05-12",
  "notes": "Free text",
  "display_currency": "",            // budget total currency; "" = the first expense's, else USD
  "cover": null,                     // or a photo object (below)
  "days": [ /* day objects, in display order */ ],
  "flights": [ /* flight objects, in display order */ ],
  "reservations": [ /* reservation objects, in display order */ ],
  "documents": [ /* attachment objects: trip-level documents */ ],
  "checklist": [ /* checklist items, in display order */ ],
  "expenses": [ /* expense objects, in display order */ ],
  "ideas": [ /* entry objects with no day yet, in display order */ ]
}
```

`checklist`, `expenses` and `ideas` were added after the first release. A file without them
loads with them empty and is not rewritten until the next save.

**Record versions.** Days, entries (and ideas), flights, reservations, checklist items and
expenses carry `"version"` (1, 2, …), `"updated_by"` (a user id) and `"updated_at"` (ISO time).
The trip's own fields count as one record, stamped as `"record_version"`, `"updated_by"` and
`"updated_at"` at the top level, because the top-level `"version"` is the file format's. The app
writes these whenever a record's own fields change (not when it only moves or gains photos or
documents). A record without them, from an older file or a hand edit, counts as version 0 and is
stamped 1 on its next save; nothing is rewritten in bulk. Leave them alone when editing by hand,
or remove them: a missing version only makes the next stale save compare more carefully.

**Day**

```jsonc
{
  "id": "d-1a2b3c4d",
  "date": "2030-05-10",
  "title": "Arrival",
  "notes": "",
  "map_view": null,                  // or {"lat": 1.23, "lng": 4.56, "zoom": 13}: a saved map framing
  "entries": [ /* entry objects, in travel order */ ]
}
```

**Entry** (one stop or event in a day)

```jsonc
{
  "id": "e-1a2b3c4d",
  "title": "Old Signal Tower",
  "category": "activity",            // a name, coloured from the category registry (settings.json); any text is kept
  "time": "11:00",                   // "HH:MM" or ""
  "end_time": "",
  "address": "",
  "lat": 14.06, "lng": -37.95,       // numbers, or null for no map pin
  "notes": "",
  "cost": "18",                      // free text, so currencies and "per night" can be included
  "confirmation": "",
  "link": "",                        // shown as a link if it starts with http(s)://
  "travel": {                        // travel from the PREVIOUS entry to this one, or null
    "mode": "walk", "duration": "15 min", "note": ""
  },
  "photos": [ /* photo objects */ ],
  "attachments": [ /* attachment objects */ ],
  // Optional, added in later versions; older files without them load and save unchanged.
  "place_name": "Old Signal Tower",  // the name the map provider knows it by (photo fetch looks this up first)
  "locality": "Port Quillan",        // town or city
  "country_code": "",                // ISO 3166-1 alpha-2, upper case ("PT"), or ""
  "description": "",                 // fetched from Wikipedia (or typed); separate from notes
  "description_source": "",          // the article's URL
  "rating": 4,                       // 0–5 (decimals allowed), or null for not rated
  "tags": ["views", "free"]          // distinct strings (up to 30, 40 characters each)
}
```

The loader also accepts `tags` as one comma-separated string and drops a `rating` outside 0–5.

**Flight**

```jsonc
{
  "id": "f-1a2b3c4d",
  "airline": "", "flight_number": "",
  "from_airport": "", "depart": "2030-05-10T07:15",   // local "YYYY-MM-DDTHH:MM"
  "to_airport": "",   "arrive": "2030-05-10T10:20",
  "confirmation": "", "seat": "", "notes": "",
  "attachments": []
}
```

Each leg of a trip with connections is its own flight object.

**Reservation**

```jsonc
{
  "id": "r-1a2b3c4d",
  "kind": "lodging",                 // free text: lodging, car, train, ferry, tour, restaurant, ticket, other…
  "title": "", "provider": "", "confirmation": "",
  "start": "2030-05-10", "end": "2030-05-12",
  "address": "", "cost": "", "notes": "",
  "attachments": []
}
```

**Checklist item**

```jsonc
{
  "id": "c-1a2b3c4d",
  "label": "Book the ferry",
  "notes": "",
  "done": false                      // true or false
}
```

**Expense**

```jsonc
{
  "id": "x-1a2b3c4d",
  "label": "Ferry tickets",
  "category": "Transport",           // free text; the UI suggests Flights, Lodging, Food, Transport, Activities, Other
  "amount": 84.50,                   // a number in major units (dollars, not cents), or null if unknown
  "currency": "USD",                 // 3-letter code; defaults to "USD"
  "status": "paid",                  // free text; the UI suggests paid, planned, estimated
  "detail": ""
}
```

Totals are per currency. "Paid so far" sums the expenses whose status is `paid` (any
capitalisation). Expenses with a null amount are counted but not summed. The UI also shows a
combined total converted into the trip's `display_currency` (see
[Exchange rates](#exchange-rates)); that total is worked out for display only and is never
written to the file.

**Photo** and **attachment**

```jsonc
{ "id": "p-1a2b3c4d", "file": "images/1a2b3c4d-view.jpg", "caption": "" }

// a fetched photo also records where it came from
{ "id": "p-5e6f7a8b", "file": "images/5e6f7a8b-Old-Signal-Tower.jpg", "caption": "Old Signal Tower",
  "source": "wikimedia",             // "wikimedia" or "google"; absent on uploaded photos
  "source_url": "https://commons.wikimedia.org/wiki/File:Old_Signal_Tower.jpg" }  // the photo's page on the source

// a photo copied from Immich
{ "id": "p-9c0d1e2f", "file": "images/9c0d1e2f-immich-1a2b3c4d.jpg", "caption": "",
  "source": "immich", "source_id": "1a2b3c4d-0000-4000-8000-000000000000",   // the Immich asset id
  "lat": 14.01, "lng": -38.02 }      // present when the photo carried GPS

{ "id": "a-1a2b3c4d", "file": "attachments/1a2b3c4d-ticket.pdf", "name": "ticket.pdf",
  "type": "application/pdf", "size": 48213, "uploaded": "2030-01-01T12:00:00+00:00" }
```

A photo is *fetched* when its `source` is `"wikimedia"` or `"google"`, and only those are
replaced by a refetch. Immich copies (`"immich"`) are kept like uploads. Replacing any photo
with your own file removes its `source`, `source_url`, `source_id`, `lat` and `lng`. Uploaded
photos have no `source` key (so older files need no change). `source` and `source_url` are kept
as written but cannot be changed through `PATCH`; the caption can, like any other. An automatic
cover also carries the `auto`, `title`, `creator`, `license` and `license_url` keys described
under [Automatic cover](#automatic-cover).

### Exchange-rate cache

`DATA_DIR/fx-rates.json` caches the last ECB table ([behaviour](#exchange-rates)):

```jsonc
{ "base": "EUR", "date": "2030-05-09",             // the ECB's rate date
  "fetched_at": "2030-05-09T15:10:04+00:00",       // when Wanderlost fetched it (UTC)
  "rates": { "EUR": 1.0, "USD": 1.08, "JPY": 162.5 /* … */ } }
```

### Tracked-flight store

`DATA_DIR/flights/<id>.json` holds one tracked flight, `<id>` being the ident and date (for
example `EX101-2030-05-10`): `ident`, `airline`, `flight_number`, `date`, `origin`,
`destination`, the trip link (`trip: {"slug", "flight_id"}`) or `manual: true` with its `owner`,
`created_at`, `last_checked`, `lookup_error` / `lookup_note`, the latest `snapshot`, its snapshot
`history` and an `events` log of what changed. `_usage.json` holds the day and month lookup
counters. Records are written atomically and are safe to read by hand.

### Rules for hand edits and import scripts

- **Ids** are any string up to 64 characters that is unique within the trip. Prefixes such as
  `d-` and `e-` are a convention only. If an id is missing or duplicated, the app assigns a new
  one when it loads the file and saves that at once, so ids stay stable after that.
- **Types are coerced.** Numbers in text fields become strings. Numeric strings in `lat` and
  `lng` become numbers. A plain string in `travel` becomes its `duration`. Wrong types fall back
  to the default, for example a non-list `days` becomes `[]`.
- **Budget and checklist values.** An expense `amount` may be a number or a numeric string, with
  or without thousands separators (`"1,234.50"`). Anything else, such as `"about 40"`, becomes
  `null`. A `currency` is upper-cased, and a blank one becomes `"USD"`. `done` accepts
  `true`/`false`, and also `"yes"`, `"true"`, `"x"`, `"done"`, `1` or `0`. The API is stricter
  than the loader: it rejects a non-numeric amount, a currency that is not three letters, and a
  `done` that is not a JSON boolean.
- **Unreadable files are left alone.** A `trip.json` that is not valid JSON is never overwritten.
  The trips list marks it as broken until you fix it. `trip.json.bak` holds the last good save.
- **Writing an importer.** Create `trips/<slug>/`, copy files into `images/` and `attachments/`,
  and write `trip.json` with the structure above. The app fills in anything you leave out.
- **Supported uploads.** JPG and PNG are accepted as photos and documents. PDF and TXT (UTF-8)
  are accepted as documents. Uploads are checked by extension and file signature.

---

## Export, import and backup

- **Trip export** (`GET /api/trips/<slug>/export`, *Export ZIP*) is named
  `wanderlost-trip-<slug>-<YYYY-MM-DD>.zip` and holds one folder, `<slug>/`, with `trip.json`
  (read from disk at that moment and normalised), `images/` and `attachments/`. Only regular
  files whose names the app honours are included; symlinks are never followed. It carries no
  owner, sharing or share link.
- **Trip import** (`POST /api/import`, *Import trip…* on the trips list) takes such a ZIP, or one
  with `trip.json` at its top. `trip.json` must parse, hold an object with
  `"format": "wanderlost-trip"` and a `version` this app reads, and then goes through the same
  normalisation as any load. Every entry is checked before anything is written: an absolute
  path, a drive letter, a backslash, a `.` or `..` component, a symlink or other special file,
  an encrypted entry, a duplicate name, more than 20,000 entries or a compression ratio over
  100:1 refuses the whole archive. Only `trip.json`, `images/<name>` and `attachments/<name>` are
  unpacked; other entries (`__MACOSX/`, `trip.json.bak`) are skipped and counted. The trip is
  unpacked into a hidden `trips/.import-…` folder and renamed into place only when everything has
  passed, so a refused or damaged archive leaves nothing behind. The slug is the archive's folder
  name (or one made from the trip's name); if that trip exists, the import gets `-2`, `-3`…
  exactly as a new trip would. Nothing is ever overwritten. The importing account owns the trip.
- **Full backup** (`GET /api/backup`, *Settings → Data → Download full backup*, admins) is named
  `wanderlost-backup-<YYYY-MM-DD-HHMMSS>.zip` and holds one folder of that name laid out like the
  data directory: `settings.json`, `fx-rates.json`, `users.json` and `trips/<slug>/`
  (`trip.json`, `meta.json`, `activity.jsonl`, `images/`, `attachments/`), copied as they are on
  disk (a `trip.json` that does not parse is kept too). `.trash/`, `admin/`, `cache/`,
  `flights/`, `.bak` files and temporary files are left out. Because it holds `users.json`
  (password hashes and TOTP keys), keep backups as private as the data folder. To restore, unzip
  it and point `DATA_DIR` at the folder (or copy its contents into an empty data directory). A
  full backup cannot be imported as a trip.
- **Flights export** (`GET /api/flights/export`, *Export flights* on the Flights screen) is named
  `wanderlost-flights-<YYYY-MM-DD>.zip` and holds `manifest.json` (`app`, `format`
  `"wanderlost-flights"`, `version`, `exported_at`, `count`) and `flights/<id>.json`, one per
  tracked-flight record the account can see, in the store's own format less its `owner`. No
  trips, users or `_usage.json`.
- **Flights import** (`POST /api/flights/import`, *Import flights…*) takes such a ZIP. The archive
  gets the trip import's entry checks, the 100:1 compression cap, a per-record size cap and the
  `MAX_IMPORT_MB` total, and every record is read and validated (it parses; `id`, `ident`,
  `date` present; `id` matches its file name) before anything is written. A record whose id is
  already in the store is skipped, never replaced; the rest are written owned by the importing
  account. A trip flight keeps its trip link; while that trip is not on this instance the record
  shows to its owner. The answer is `{"added", "skipped", "rejected", "ignored"}`.
- Downloads are streamed (chunked transfer encoding) and uploads are spooled to a temporary file
  in the data directory, so neither is held in memory. They pass the same sign-in, token and
  `X-Wanderlost` checks as the rest of the API.

---

## HTTP API

The UI uses a small JSON API, which also works for scripts. Write requests must carry the header
`X-Wanderlost`: the signed-in session's CSRF token (from `GET /api/me`) for a browser session, or
`1` with the bearer token. It blocks cross-site form posts. JSON bodies need
`Content-Type: application/json`. Every route under `/api/trips/<slug>` and `/files/<slug>/`
checks the trip role first: reads need viewer, writes editor, and `DELETE`, `PUT .../access`,
`POST .../transfer` and every `.../share-link` call the owner (admins pass every check); a trip
you have no access to answers 404, like one that does not exist, and a viewer's write 403. Each
item write returns `{"trip": …, "item": …}` with the whole updated trip. JSON answers are gzipped
when the client accepts it, except `/api/me`, which carries the CSRF token.

**Version-checked saves (optional).** A `PATCH` of an item or of the trip may add
`"base_version"` (the record's `version`, or the trip's `record_version`, when you read it) and
`"base"` (your copy of the fields you send, as you read them). If the record has not changed
since, the save applies as usual. If it has, the server merges field by field: a field only the
other saver changed keeps their value, a field only you changed takes yours, and both changing it
to the same value is fine. The reply then carries `"merge": {"merged": true, "from_theirs":
[fields], "base_version", "by", "by_name", "at"}`. If both changed a field to different values,
nothing is written and the answer is **409**:

```jsonc
{"code": "conflict", "error": "Grace edited this entry since you opened it",
 "action": "update",              // or "delete", "move"
 "kind": "entry", "record_id": "e-…",   // null for the trip
 "version": 5,                    // resubmit with this as base_version
 "base_version": 3, "updated_by": "u-…", "updated_by_name": "Grace", "updated_at": "…",
 "clashes": [{"field": "title", "theirs": "…", "mine": "…", "base": "…",
              "by": "u-…", "by_name": "Grace", "at": "…"}],
 "resolved": {"notes": "…"},      // update only: the merged value of every other field sent
 "current": {"id": "e-…", "title": "…", "version": 5, …}}   // the record now, without children
```

To settle it, send the `resolved` fields plus your choice for each clash, with `base_version` set
to `version` and `base` taken from `current`. `DELETE .../items/<id>?base_version=N` and a `move`
body with `"base_version"` answer the same 409 (with no `clashes`) when the record changed since
you read it. Without `base_version`, writes are unchecked. The server checks the `base` you send
against `activity.jsonl` when the log holds every field save since your version (log lines of
field saves carry the record's new `"version"`), and trusts the log over the copy you send.

**Accounts and session**

| Method & path | Body | Does |
|---|---|---|
| `GET /api/me` | | Who is signed in: `{"user": {"kind": "user" \| "breakglass" \| "api" \| "open", "id", "username", "display_name", "is_admin"}, "csrf", "accounts", "break_glass": {"configured", "enabled"}, "needs_setup"}` |
| `PATCH /api/me` · `POST /api/me/password` | `{"display_name"}` · `{"current", "new"}` | Change your display name, or your password (every session of the account ends; the answer sets a new cookie and `csrf`) |
| `GET /api/users/directory` | | Enabled accounts `{"users": [{"id", "username", "display_name"}]}`, to share with |
| `GET / POST /api/users` | `{"username", "display_name"?, "email"?, "is_admin"?}` | Admins: list accounts (never the hashes); create one. 201 with `{"user", "token", "expires_at"}`: the one-time setup code, shown only here. 409 before the first admin exists |
| `PATCH /api/users/<id>` · `POST /api/users/<id>/reset` | `{"display_name"?, "email"?, "is_admin"?, "disabled"?, "two_factor"?}` · none | Admins: change an account (disabling ends its sessions; 409 for the last enabled admin; an e-mail must be unique, `""` clears it; `two_factor: false` also removes its key); issue a new one-time code |
| `POST /api/users/<id>/totp-reset` · `POST /api/users/<id>/oidc-unlink` | none | Admins: remove the account's two-step key (it is signed out, signs in with its password and may set up a new one); remove its OIDC link |
| `GET, PUT /api/admin/auth` | `{"two_factor"?, "require_sso_remote"?}` | Admins: the [Authentication settings](#authentication-settings), with each account's switch and enrolment (never a key); a change applies at once (409 before the first admin exists) |
| `POST /api/me/two-factor/start` · `POST /api/me/two-factor/confirm` | `{"current"?}` · `{"code"}` | Your own authenticator, while two-step sign-in is on for you (else 409): a new key held for this session only (replacing a working one needs `current`, your password), then stored when a code confirms it |
| `GET /api/config` | | Client configuration: version, upload limits and types, photo and place sources, basemaps, whether Immich is configured |

**Trips, sharing and collaboration**

| Method & path | Body | Does |
|---|---|---|
| `GET /api/trips` | | List the trips you may open (summaries, each with `access`: `admin`, `owner`, `editor` or `viewer`) |
| `POST /api/trips` | trip fields | Create a trip. Unless `WANDERLOST_AUTO_COVER=off`, a cover search for the trip's name then runs in the background; a cover it finds arrives later ([Automatic cover](#automatic-cover)) |
| `GET / PATCH / DELETE /api/trips/<slug>` | trip fields | Read, edit (`{"cover": null}` removes the cover) or delete (move to `.trash`) |
| `GET /api/trips/<slug>/access` | | `{"role", "me", "owner", "acl": [{"id", "username", "display_name", "role", "disabled"}], "can_share"}` |
| `PUT /api/trips/<slug>/access` · `POST .../transfer` | `{"user_id", "role": "editor" \| "viewer" \| null}` · `{"user_id"}` | Owner or admin: share, change or remove access; hand the trip to another account |
| `GET` · `POST` · `DELETE /api/trips/<slug>/share-link` | none · `{"expires_days": 7 \| 30 \| null}` · none | Owner or admin: the view-only link's state `{"state": "none" \| "active" \| "expired" \| "revoked", "created_at", "created_by", "created_by_name", "expires_at", "revoked_at"}` · a new link, replacing the old (201, adds `"token"` and `"path": "/s/<token>"`, the only time the token is sent) · revoke |
| `POST /api/trips/<slug>/leave` · `GET .../activity` | none | Drop your own access (editors and viewers) · the newest 200 `activity.jsonl` records |
| `POST /api/trips/<slug>/presence` · `GET` | `{"focus": "day:<id>" \| "section:<key>"}` · none | Viewers too: renew your 45 s presence lease and get `{"viewers": [{"user_id", "display_name", "focus", "idle_s"}]}` · the same list |
| `GET /api/trips/<slug>/events` | | Viewers too: a `text/event-stream` of `presence` (`{"viewers"}`) and `changed` (`{"record_id", "kind", "field", "user_id", "display_name", "ts"}`) events, with a `: keepalive` comment every 20 s |

**Trip content**

| Method & path | Body | Does |
|---|---|---|
| `POST /api/trips/<slug>/days` | day fields, optional `index` | Add a day |
| `POST /api/trips/<slug>/days/<day-id>/entries` | entry fields, optional `index` | Add an entry |
| `POST /api/trips/<slug>/ideas` | entry fields, optional `index` | Add an idea (an entry with no day). Ideas are edited, deleted and moved with the item routes below |
| `POST /api/trips/<slug>/days/<day-id>/duplicate` | none | Deep-copy the day, with new ids and copies of its photo and document files, right after the original. 201 with `{"trip", "item"}` |
| `POST /api/trips/<slug>/shift-dates` | `{"days": n}` | Move the trip's start/end dates, every day's date, flight times and reservation dates by `n` days (whole number, may be negative, within a fixed maximum). Returns `{"trip", "shifted"}` (how many values moved). Ideas have no date |
| `POST /api/trips/<slug>/flights` · `/reservations` | fields | Add a flight or reservation |
| `POST /api/trips/<slug>/checklist` | `label`, `notes`, `done`, optional `index` | Add a checklist item |
| `POST /api/trips/<slug>/expenses` | `label`, `category`, `amount`, `currency`, `status`, `detail`, optional `index` | Add an expense |
| `PATCH / DELETE /api/trips/<slug>/items/<id>` | fields, optional `base_version` and `base` (see above); `DELETE` takes `?base_version=N` | Edit or delete any day, entry, flight, reservation, checklist item, expense, photo or attachment (deleting removes its files) |
| `POST /api/trips/<slug>/move` | `{"id", "index", "to"?, "base_version"?}` | Reorder within its list (days, entries, flights, reservations, checklist, expenses); for an entry, `to` is the day to move it into, or `"ideas"` |
| `POST /api/trips/<slug>/upload?role=…&target=…&name=…` | raw file bytes | `role=cover` (target `trip`), `photo` (target entry id), `attachment` (target `trip` or an entry, flight or reservation id), `replace` (target a photo or attachment id) |
| `POST /api/trips/<slug>/entries/<entry-id>/fetch-photos` | none | Fetch (or refetch) photos for one entry. Returns `{"trip", "result"}`, where `result` is `{"entry", "title", "status", "fetched", "source", "message"?}` and `status` is `fetched`, `none` (nothing found) or `error` (with `message`). Only `fetched` changes the trip. 400 if the entry has no coordinates, 409 if a fetch is already running |
| `POST /api/trips/<slug>/fetch-photos` | none | Trip-wide sync. Returns `{"trip", "summary", "results"}`: `summary` is `{"entries", "fetched", "skipped", "none", "failed", "source"}` and `results` holds one `result` per entry in itinerary order (`skipped` with a `message` for entries without coordinates or with photos) |
| `POST /api/trips/<slug>/entries/<entry-id>/fetch-description` | optional `{"wikipedia": "lang:Title", "lat", "lng", "name"}` (to use instead of the saved location) | Fill `description` and `description_source` from Wikipedia. Returns `{"trip", "result"}` with `status` `fetched`, `none` or `error`; only `fetched` changes the trip, and `notes` is never touched |
| `POST /api/trips/<slug>/entries/<entry-id>/immich-photos` | `{"asset_ids": [...]}` (1 to 9) | Copy those photos into the trip and append them to the entry. Returns `{"trip", "result"}`, `result` being `{"entry", "added", "skipped": [{"id", "reason"}], "failed": [{"id", "message"}]}`. 409 if the entry already has 9 photos |
| `GET /api/trips/<slug>/export` | | The trip as a ZIP download (streamed). See [Export, import and backup](#export-import-and-backup) |
| `GET /api/trips/<slug>/calendar.ics` | | The trip as an iCalendar download (`text/calendar`), see [Calendar file](#calendar-file) |
| `POST /api/import` | raw ZIP bytes | Add a trip from a trip ZIP. 201 with `{"trip", "result"}`, `result` being `{"slug", "name", "requested_slug", "renamed", "files", "skipped", "missing"}` (`missing`: files `trip.json` names that the archive lacked). 400 with `error` for a refused archive, 413 over `MAX_IMPORT_MB`; nothing is written either way |
| `POST /api/sample` | | Add the fictional sample trip |

**Files and share pages**

| Method & path | Body | Does |
|---|---|---|
| `GET /files/<slug>/<images\|attachments>/<file>` | | Serve a stored file (ETag, 304 when unchanged) |
| `GET /files/<slug>/thumb/images/<file>` | | A photo's grid thumbnail: its EXIF preview (JPEG, about 160 px), cleaned of metadata, or the photo itself when it has none |
| `GET /s/<token>` · `GET /s/<token>/img/<name>` · `GET /s/<token>/thumb/<name>` | | No sign-in: the shared trip's read-only page · its cover and itinerary photos (metadata stripped) · their thumbnails. Unknown, expired and revoked links get one identical 404. The page's own script and style are served under `/s/` too |

**Search, places, rates and settings**

| Method & path | Body | Does |
|---|---|---|
| `GET /api/search?q=…` | | Search every trip you may open (2 to 200 characters; case and accents ignored). Returns `{"query", "total", "truncated", "skipped", "trips": [{"slug", "name", "start_date", "end_date", "count", "hits": [hit…]}]}`, trips in the trips list's order and hits in page order, at most 200 hits in all (`truncated` when there were more; `count` is the trip's full number). A hit is `{"kind"` (`trip`, `day`, `entry`, `flight` or `reservation`), `"id", "title", "day_id", "day_index", "date", "entry_id", "field", "fields", "snippet", "match": [start, end]}`: `day_id` is null for ideas and for flights and reservations, `entry_id` is set for entries only, `field` is the matched field the `snippet` comes from (`match` marks the match in it) and `fields` lists every field that matched. `skipped` lists trips whose `trip.json` could not be read. 400 for a query that is too short or too long |
| `GET /api/places/search?q=…&lat=…&lng=…` | | Search for places (`lat`/`lng` optional: bias and distance; `nearby=1` restricts to about 15 km; `lang` optional). Returns `{"provider": "osm" \| "google", "results": [place…]}`, where a place is `{"id", "name", "address", "locality", "country_code", "lat", "lng", "wikipedia", "complete", "provider", "distance_m"?}` |
| `GET /api/places/details?id=…` | | The full place for a result `id` (used for Google results, which arrive with `complete: false`). `{"provider", "result"}` |
| `GET /api/places/reverse?lat=…&lng=…` | | The address at a point: `{"provider", "result"}` (`result` is `null` when none is known). Place routes answer 400 for bad input and 502 when the provider fails |
| `GET /api/settings` | | The app settings, with defaults filled in (`{"theme": {...}, "categories": [...]}`). 422 if `settings.json` is not valid JSON (the file is left alone) |
| `PUT /api/settings` | `{"theme": {"mode"?, "light"?, "dark"?, "accent"?}}` and/or `{"categories": [{"name", "color", "pin"?}, …]}` and/or `{"auth": {"break_glass"}}` | Admins. Change any of the theme's keys (the others are kept), replace the category list, or switch the shared password off. Unknown sections or keys and invalid values are refused with 400, and nothing is saved. Returns the new settings |
| `POST /api/settings/categories/rename` | `{"from", "to"}` | Admins. Rename a category in the registry and in every entry of every trip (matched ignoring case). Returns `{"settings", "entries", "trips", "skipped"}`; `skipped` lists trips whose `trip.json` could not be read. 404 for an unknown name, 409 if `to` exists |
| `GET /api/fx` | | The exchange-rate table `{"available": true, "base", "date", "fetched_at", "rates"}`, refreshed first when not today's; `{"available": false, "base", "error"}` when no table exists |
| `POST /api/fx/refresh` | none | Fetch the ECB rates now. Returns the new table (with its `date`), or 502 with `error` (the cached table is kept) |

**Flights**

| Method & path | Body | Does |
|---|---|---|
| `GET /api/flights` | | Registers trip flights, then lists the tracked flights you may see: `{"configured", "flights": [record…]}` |
| `POST /api/flights` | `{"airline"?, "flight_number", "date"}` | Add a flight by hand; it belongs to you. Idempotent for the same flight and date |
| `DELETE /api/flights/<id>` · `POST /api/flights/<id>/refresh` | none | Admins: remove a tracked record · look it up now (counts against the caps): `{"flight", "message", "lookups"}`. 400 without a FlightAware key |
| `GET /api/flightlog` · `GET /api/flightlog/<key>` | | Read-only: `{"configured", "today", "flights", "stats", "airports"}` for the Flights tab · one flight's detail. Makes no lookups |
| `GET /api/flights/export` | | The flight history the account can see as a dated ZIP download (streamed) |
| `POST /api/flights/import` | raw ZIP bytes | Add flights from a flights export. 200 with `{"added", "skipped", "rejected", "ignored"}`; 400 / 413 with `error` for a refused archive, nothing written |

**Admin, jobs, trash, backup and Immich** (admins only, except the Immich routes' trip writes)

| Method & path | Body | Does |
|---|---|---|
| `GET /api/admin` · `GET /api/admin/<logins\|audit\|services\|health\|resources\|issues>` | | The [admin panel](#admin-panel)'s data, all or one part |
| `GET /api/jobs` | | The background jobs: `{"scheduler": {"active", "now", "timezone", "poll_seconds", "settings_error"?}, "jobs": [{"name", "title", "description", "enabled", "time_of_day", "interval_minutes", "last_run_at", "last_result", "running", "next_run_at"}]}`. `active` is false when `WANDERLOST_SCHEDULER=off` (then `next_run_at` is `null`) |
| `GET / PATCH /api/jobs/<name>` | `{"enabled"?, "time_of_day"? \| "interval_minutes"?}` | One job's state; change its switch or schedule (`interval_minutes: null` goes back to daily). Run state cannot be set. 404 for an unknown job, 422 if `settings.json` is unreadable |
| `POST /api/jobs/<name>/run` | none | Start the job now, in the background: 202 with its state (`running: true`), 409 if it is already running. Poll `GET /api/jobs/<name>` for `last_result` |
| `GET /api/trash` | | The trash: `{"retention_days", "total_size", "entries": [{"id", "type", "name", "deleted_at", "time_source" (recorded \| meta \| mtime), "deleted_by", "deleted_by_name", "origin" ({"kind", "slug", "path"} or null), "origin_source", "restorable", "size", "age_days", "purge_at", "expired"}]}`, newest first |
| `POST /api/trash/<id>/restore` | none | Move a trashed trip back to `trips/` (its slug, or the first free `<slug>-N`): `{"restored", "slug"}`. 409 when its origin is unknown |
| `DELETE /api/trash/<id>` · `POST /api/trash/empty` | none | Erase one entry from disk · erase every entry: `{"removed", "bytes"}` |
| `GET /api/backup` | | The whole data directory as a dated ZIP download (streamed) |
| `GET /api/immich/status` | | `{"configured", "reachable", "authorized"}`, booleans only |
| `GET /api/immich/photos?date=YYYY-MM-DD` · `?album=<id>` · `?q=<text>` | | Photos in your Immich library taken on that date (local clock), in an album, or matching a smart search (exactly one parameter): `{"mode", "photos": [{"id", "taken", "name", "lat"?, "lng"?}]}`, at most 250 (100 for search). 404 when Immich is not configured, 400 for bad input, 502 when Immich fails |
| `GET /api/immich/albums` | | `{"albums": [{"id", "name", "count", "start", "end"}]}` |
| `GET /api/immich/assets/<id>/thumbnail` | | The asset's small thumbnail, through the server (for the picker) |

**Pages**

| Method & path | Body | Does |
|---|---|---|
| `GET, POST /login` · `POST /logout` · `GET, POST /setup` · `GET, POST /redeem` | form fields | The sign-in, sign-out (form field `csrf`), first-admin and setup-code pages. Their forms echo a `form_token` from a `SameSite=Strict` cookie. A right password answers 303 to `/` with a session; for an account that must give a code, to `/login/2fa` with a short-lived `wl_2fa` cookie instead; for one switched on but not set up, to `/two-step` with a session |
| `GET, POST /login/2fa` | `code` | The two-step code for an enrolled account; the session starts here |
| `GET, POST /two-step` | `code` | Signed in: the offer to set up an authenticator, with *Skip for now*; nothing is stored until the code confirms the key |
| `GET /healthz` | | `ok`, for the container health check: loopback peers only, in every gate state |
| `GET /oidc/start` · `GET /oidc/callback` | | Sign in with OpenID Connect (only while it is configured; else 404) |
| `GET /` | | The app page, sent in the saved theme (`private, no-cache`) |
| `GET /static/…` · `GET /static/v/<digest>/…` | | Static files, open without sign-in (they hold no data). See [Loading and caching](#loading-and-caching) |
| `GET /sw.js` | | The service worker (open without sign-in, like `/static/`). Its cache name is a digest of the static files, filled in when served |

---

## Architecture

One Python process, standard library only, serving a threaded HTTP server, the JSON API, stored
files and a no-build ES-module front end. There is no database: the data directory is the state.

### Python modules (`wanderlost/`)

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
| `sample.py` | The fictional sample trip. |

### Front end (`wanderlost/static/`)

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

### Loading and caching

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

### Styles

`app.css` is built on design tokens (CSS custom properties on `<html>`). A palette sets the base
tokens (`--bg`, `--surface`, `--surface-2`, `--text`, `--muted`, `--accent`, `--accent-ink`,
`--border`, status colours, two gradient tints and three shadows); radii, gradients and hover
states are derived from them. A new palette is one more `[data-theme="..."]` block, plus its name
in `settings.py` and `static/js/theme.js`.

---

## Development and tests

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
