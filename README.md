# <img src="wanderlost/static/logo.svg" width="32" height="32" alt="" align="top"> WanderLost

> "Not all those who wander are lost"

WanderLost is a self-hosted trip planner for your own trips and bookings. It
gives you an itinerary by day, a map of every stop, flights with live status, reservations,
documents, a checklist, a budget and photos. Every field can be edited in the browser, and
several people can plan the same trip together. It is one small Python server using only the
standard library, with no build step, no database and no hosted services. All data is plain
JSON files in one directory you choose, so it is easy to back up, read and edit by hand. It has
no ads, no recommendations and no "explore" feed.

> **📘 Looking for the details?** This README covers what WanderLost does and how to run it.
> Everything else lives in **[the technical reference](docs/INDEX.md)**: the security model, every
> configuration variable, the data formats, the full HTTP API, the background jobs, the
> internals and the tests.

## Contents

- [Features](#features)
- [Screenshots](#screenshots)
- [Deployment](#deployment)
- [AI disclosure & disclaimer](#ai-disclosure--disclaimer)

## Features

### Trip tracking

- **Itinerary and map side by side.** Each trip opens on a cover band with the itinerary on the
  left and a large map on the right. Days are colour-coded, collapsible and reorderable, with
  travel times between stops. Entries can be dragged within a day or to another day. Days can be
  duplicated, and a whole trip's dates can be shifted at once.
- **A map that stays readable.** Pins are numbered in travel order and coloured by day. Hotels,
  airports and stations get their own icons. Crowded pins shrink to dots rather than merging
  into bubbles, and you can filter by category, status, day or tag. There are five basemaps
  (streets, topographic, satellite, light, dark) and none needs a key. On phones the map and the
  list can swap places or split the screen.
  [Map details →](docs/features.md#map)
- **Places, found when you ask.** Search for a place by name or address (OpenStreetMap by
  default, Google if you add a key) and the editor fills in the address and coordinates. It can
  also pull a description from Wikipedia and warn you about a likely duplicate.
  [Place search →](docs/online-services.md#place-search-and-descriptions)
- **Ideas, ratings and tags.** Keep undecided places in an Ideas list and drag them onto a day
  later. Rate and tag entries, and search across every trip from the top bar.
- **Reservations and documents.** Each trip holds its bookings with confirmation numbers, dates
  and costs, plus uploaded tickets and documents (JPG, PNG, PDF, TXT) that preview in the app.
- **Home and Trips.** *Home* puts every trip on a 3D globe with what's coming up. *Trips* lists
  them as cover cards under a stats strip (countries, days on the road, next departure, money
  spent). [Home, Trips and Flights →](docs/features.md#home-trips-and-flights)

### Flight tracking

- **Flights on every trip, plus a Flights tab across all of them.** Flights added to a trip
  register themselves automatically, and you can add any other flight by hand.
- **Live status.** With a FlightAware AeroAPI key, the app keeps upcoming flights current on its
  own: delays, gates, terminals, baggage claim, the aircraft and its inbound flight. It checks
  more often as departure approaches and stops once the flight lands.
- **Frugal by design.** Daily and monthly lookup caps keep it inside AeroAPI's free allowance,
  and it never asks about flights outside FlightAware's live window. Without a key, the tab
  still shows booked times, miles and stats, and nothing is looked up.
- **Your flying history.** Stats are worked out from your own flights (great-circle miles,
  flights per year, top aircraft, favourite destinations), with on-time figures taken only from
  what the app itself tracked. You can export and import the history as a ZIP.

[Flight tracking details →](docs/flights.md#flight-tracking)

### User management and sharing

- **Accounts.** Sign-in turns on with the first admin account. An admin creates each account and
  hands over a one-time setup link (there is no public sign-up). Admins can turn on a second
  step with an authenticator app (TOTP) for chosen accounts; it is off by default.
  [Details →](docs/auth.md#authentication-settings)
- **Single sign-on.** Optionally, sign in through your own OpenID Connect provider (tested with
  Authelia). Password sign-in is then limited to your local network (an admin setting, on by
  default).
- **Share trips with people.** The owner gives other accounts *editor* or *viewer* access, or
  hands the trip over. Everyone sees only their own trips and the ones shared with them.
- **Plan together, live.** Avatars show who else has the trip open and what they're looking at.
  Changes appear on everyone's screen within a moment, and when two people edit the same thing,
  you choose field by field instead of silently overwriting each other.
- **View-only links.** Share one trip with anyone through an expiring, revocable link that needs
  no account. The link never shows documents, booking codes, costs or notes, and photos are sent
  without their location metadata.
- **Admin tools.** An admin panel shows sign-ins, an audit log, outbound service calls, health
  and errors. Deleted trips wait 30 days in a trash before they are erased.

[Accounts, sign-in and security →](docs/auth.md#accounts-sign-in-and-security) ·
[Collaboration →](docs/collaboration.md#collaboration-presence-live-updates-and-concurrent-edits) ·
[Share links →](docs/share-links.md#share-links)

### And more

- **Checklist and budget:** a to-do list per trip, and expenses with per-currency totals plus a combined total at ECB rates ([details](docs/features.md#checklist-and-budget)).
- **Photos:** uploads, an automatic cover, place photos from Wikimedia and an optional Immich picker ([details](docs/online-services.md#online-services)).
- **Live location:** while a trip is under way, Home shows where you are and gives directions to the next stop ([details](docs/features.md#home-trips-and-flights)).
- **Backup and export:** per-trip ZIP export and import, a calendar file (.ics) and a one-click full backup ([details](docs/export-import.md#export-import-and-backup)).

It also installs as an app (PWA) and opens offline, offers light and dark themes, and has a
built-in scheduler that keeps exchange rates, photos and flights current without cron.

## Screenshots

All screenshots show the app's own sample trip (a week in Tokyo, Kyoto and Osaka: real places,
invented plans and bookings) in the light theme, signed in as a demo account.

![The Home screen: the globe turned to Japan with the sample trip's pins, and upcoming trips and flights in tiles on the left](docs/screenshots/home.png)
*Home: every trip on one map, with what's coming up.*

![The Trips list: a stats strip above the sample trip's cover card, under Upcoming / Active](docs/screenshots/trips.png)
*Trips: cover cards in Upcoming / Active and Archived sections, under the stats strip.*

![The sample trip's view: cover band, section tabs and the Day 1 itinerary on the left; the map with numbered day-coloured pins and the pins-in-view list on the right](docs/screenshots/trip-view.png)
*Trip view: itinerary and map side by side, pins numbered in travel order and coloured by day.*

![The Flights tab on a phone: the sheet pulled up over the globe, with the next flight's card (EX 101, San Francisco to Tokyo), Add a flight, and the Upcoming / Previous list of boarding-pass cards](docs/screenshots/flights-list.png)
*Flights: every flight across your trips. Without a FlightAware key, booked times only.*

![A flight's details page: EX 101 from San Francisco to Tokyo Haneda, with the boarding pass, the booking, status, the flight timeline and departure and arrival cards](docs/screenshots/flights.png)
*Flight details: boarding pass, status and timeline, departure and arrival, and the booking it belongs to.*

## Deployment

### Requirements

- **Python 3.9 or newer**, with nothing else to install, or **Docker** with Compose.
- A directory for the data. Plan to back it up.
- For anything beyond your own LAN, a **TLS reverse proxy** (Caddy, nginx) in front. WanderLost
  itself speaks plain HTTP.
- Optional keys: FlightAware AeroAPI (live flight status), Google Maps Platform (Google place
  search and photos instead of OpenStreetMap and Wikimedia), and an Immich server and API key.

### Try it in a minute

To see it with the sample trip (a week in Japan), in a throwaway directory, on this machine only:

```sh
git clone <this repository> wanderlost && cd wanderlost
WANDERLOST_INITIAL_SETUP=on HOST=127.0.0.1 DATA_DIR=/tmp/wanderlost-demo python3 -m wanderlost --sample --serve
```

Open `http://127.0.0.1:8420/setup` and create the admin account (see
[First-run setup](#first-run-setup)). `--sample` only seeds a data directory that has no trips
yet, so it is safe to leave on. The trips list also has an *Add sample trip* button.

### Run from source

```sh
git clone <this repository> wanderlost && cd wanderlost
WANDERLOST_INITIAL_SETUP=on python3 -m wanderlost      # http://0.0.0.0:8420/, data in ./data
```

### Run as a systemd service

`wanderlost.service` is a systemd *user* unit, so it runs as you and the data stays yours. It is
hardened (private umask, no new privileges, restricted address families). Check
`WorkingDirectory` (this repository) and `DATA_DIR` in it, then:

```sh
mkdir -p ~/.config/systemd/user
cp wanderlost.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now wanderlost
loginctl enable-linger "$USER"        # keep it running when you are logged out, and start at boot
journalctl --user -u wanderlost -f    # the log
```

Settings go in `~/.config/wanderlost/env`, one `NAME=value` per line, with `chmod 600`. The unit
reads that file if it exists, and secrets belong there, not in the unit. The unit restarts the
server if it fails, and the background jobs run inside it, so nothing else needs scheduling. If
your data folder predates the unit's private umask, run `chmod -R go-rwx` on it once.
[Unit hardening details →](docs/deployment.md#deployment-details)

### Run with Docker

```sh
mkdir -p data                      # create it yourself so it is owned by you, not root
docker compose up -d --build       # http://<host>:8420/
docker compose logs -f             # the log
docker compose down                # stop
```

`docker-compose.yml` mounts `./data` at `/data` and runs the container as your user (UID:GID
`1000:1000` by default; change it with `WANDERLOST_UID` / `WANDERLOST_GID`) so the files stay
editable on the host. Settings go in a `.env` file next to the compose file. The container
restarts itself, and the background jobs run inside it with no cron. Their times are the
container's local time, so set `TZ` in `.env`. To seed an empty data directory with the sample
trip:

```sh
docker compose run --rm wanderlost python -m wanderlost --sample
```

### Essential configuration

All settings are environment variables. The full table, with defaults and every edge case, is in
[Technical reference → Configuration reference](docs/configuration.md#configuration-reference).

| Variable | Purpose |
|---|---|
| `DATA_DIR` | Where all data lives (created if missing). |
| `HOST`, `PORT` | Listen address and port. Bind to loopback or the proxy's address when behind a reverse proxy. |
| `WANDERLOST_INITIAL_SETUP` | Arms one-time, local-only creation of the first admin on a brand-new install. |
| `WANDERLOST_REQUIRE_SIGNIN` | Keeps the app closed if the account list is ever empty. Set it in production. |
| `WANDERLOST_LOCAL_NETWORKS` | Networks counted as local: allowed to run setup and, with OIDC on, to use password sign-in. |
| `WANDERLOST_NONLOCAL_NETWORKS` | Addresses never counted as local (tunnel or relay hosts inside a local range). |
| `WANDERLOST_TRUSTED_PROXIES` | Reverse proxies on other hosts whose `X-Forwarded-For` names the client. |
| `WANDERLOST_SECURE_COOKIES` | Always mark sign-in cookies `Secure` (if your proxy does not send `X-Forwarded-Proto`). |
| `WANDERLOST_OIDC_SECRET`, `WANDERLOST_OIDC_ISSUER`, `WANDERLOST_OIDC_REDIRECT_URI`, `WANDERLOST_OIDC_CLIENT_ID` | OpenID Connect sign-in through your own provider. |
| `WANDERLOST_PASSWORD` | Optional break-glass shared admin password for setting up; switch it off once an admin works. |
| `WANDERLOST_API_TOKEN` | Optional admin-equivalent bearer token for scripts. |
| `WANDERLOST_FLIGHTAWARE_KEY` | FlightAware AeroAPI key for live flight status. |
| `WANDERLOST_GOOGLE_MAPS_KEY` | Use Google for place search and photos instead of OpenStreetMap and Wikimedia. |
| `WANDERLOST_IMMICH_URL`, `WANDERLOST_IMMICH_API_KEY` | Add photos from your own Immich server. |
| `WANDERLOST_CONTACT` | A URL or email for your instance, sent to public services that ask for one. |
| `WANDERLOST_AUTO_COVER` | Turn off the automatic cover photo for new trips. |
| `WANDERLOST_SCHEDULER` | Turn off the built-in background jobs. |
| `MAX_UPLOAD_MB`, `MAX_IMPORT_MB` | Size limits for uploads and imported ZIPs. |
| `TILE_URL` and the other `*_TILE_URL` / `*_TILE_ATTRIBUTION` variables | Point the basemaps elsewhere, or turn the extra layers off. |

More variables cover connection limits, proxy handling and quiet logging, and Docker adds
`WANDERLOST_PORT`, `WANDERLOST_UID`, `WANDERLOST_GID` and `TZ`. All of them are in the
[configuration reference](docs/configuration.md#configuration-reference).

### First-run setup

WanderLost **fails closed**: with no accounts it answers every request with 503, unless
first-run setup is armed.

1. Start a new install with an **empty** data folder and `WANDERLOST_INITIAL_SETUP=on`.
2. From a local address (loopback by default; add your LAN to `WANDERLOST_LOCAL_NETWORKS`, or
   with Docker, the bridge network the requests arrive from), open `http://<host>:8420/setup`.
3. Create the admin account. You are signed in. Setup is now closed for good, even if the switch
   stays set. (Two-step codes are optional: turn them on later under *Settings → Admin →
   Authentication*.)
4. Set `WANDERLOST_REQUIRE_SIGNIN=on` and restart.
5. Create the other accounts under *Settings → Admin*. Each gets a one-time setup link to pass
   on.

Lost every admin? Recovery is done on the host, never through the web: restore `users.json` from
a backup, or re-arm setup with `touch "$DATA_DIR/initial-setup.arm"`.
[Details →](docs/auth.md#first-run-and-the-fail-closed-gate)

### Before exposing it

- Put a TLS reverse proxy in front, and bind or firewall WanderLost's port so the proxy is the
  only way in from outside.
- Make the proxy send `X-Forwarded-For` and `X-Forwarded-Proto`, not buffer
  `text/event-stream` (the live updates), and not log full `/s/…` share-link URLs.
- Set `WANDERLOST_REQUIRE_SIGNIN=on`, and switch off the break-glass password once an admin
  works.
- Back up `DATA_DIR`, by copying it or with *Settings → Data → Download full backup*. A full
  backup contains password hashes, so keep it private.

See [Deployment details](docs/deployment.md#deployment-details) and
[Password sign-in only on the local network](docs/auth.md#password-sign-in-only-on-the-local-network).

### Tests

```sh
python3 -m unittest discover tests
```

See [Development and tests](docs/development.md#development-and-tests).

## AI disclosure & disclaimer

WanderLost is a personal project, and it is built entirely by AI. Every line of code, tests,
and documentation in this repository was generated by AI; no human has written code for this
product. A human (the owner) directs the work, specifies the features, and uses the result,
but has not authored the code or reviewed it line by line.

It is shared in the open in case it is useful to someone else, and it comes with no warranty
of any kind (see the MIT licence). Install and use it entirely at your own risk: there is no
support, and no guarantee that it is secure, correct, or suitable for your network or your
data. Review it yourself first, and keep backups of anything it holds.
