# WanderLost — technical reference

This is the detailed companion to the [README](../README.md). The README covers what WanderLost
is, its main features and how to deploy it. This document covers everything else: how each
feature behaves in detail, the security model, the data formats, the HTTP API, the internals
and the tests. It describes the app as it is now; where something changed over time, only the
current behaviour is documented.

Read this index first, then only the section a task names.

## Contents

- [Design principles](design-principles.md) — the rules the design follows. Read when weighing a new approach or dependency.
- [Feature reference](features.md) — Home, trip view, days, map, reservations, cover, checklist, budget, search, calendar, stats, settings, PWA. Read when changing a user-facing feature.
- [Flight tracking](flights.md) — tracked flights, cadence, caps, visibility. Read when changing `flights.py`, `flightlog.py`, `airports.py`.
- [Accounts, sign-in and security](auth.md) — setup gate, accounts, sessions, TOTP, OIDC, locality, roles, API token, connection limits. Read when changing auth or access checks.
- [Collaboration](collaboration.md) — presence, live updates, record versions and conflicts. Read when changing `live.py` or write merging.
- [Share links](share-links.md) — public view-only links and redaction. Read when changing `sharelink.py`.
- [Online services](online-services.md) — place photos, Immich, place search, exchange rates. Read when changing `photos.py`, `immich.py`, `places.py`, `fx.py`.
- [Background jobs](background-jobs.md) — the scheduler and its jobs. Read when changing `scheduler.py`.
- [Trash](trash.md) — deletion, restore and purge. Read when changing `trash.py`.
- [Admin panel](admin-panel.md) — the admin view and its records. Read when changing `adminlog.py` or admin routes.
- [Configuration reference](configuration.md) — every environment variable. Read when adding or changing a setting.
- [Deployment details](deployment.md) — the systemd unit and hardening. Read when changing `wanderlost.service` or Docker files.
- [Data directory format](data-format.md) — layout, settings.json, account files, trip.json, caches, hand-edit rules. Read when changing `store.py` or any stored shape.
- [Export, import and backup](export-import.md) — ZIP export/import and full backup. Read when changing `archive.py`.
- [HTTP API](http-api.md) — every route. Read when adding or changing an endpoint in `server.py`.
- [Architecture](architecture.md) — Python modules, front end, loading and caching, styles. Read when adding a module or static asset.
- [Development and tests](development.md) — the test approach and per-file coverage. Read when adding tests.

## TESTMAP

Source module → test files (`tests/test_<name>.py`).

| Module | Tests |
|---|---|
| `server.py` | app, settings, sharelink, live, trash, photos, flights, scheduler, hardening, perf, globe, seed, pwa_stats_sun, auto_cover, two_factor |
| `store.py` | app, accounts, archive, conflicts, planner, map_pins, settings, setup_gate, sharelink, search_calendar, trash, thumbs, flights, immich, seed |
| `auth.py`, `authsettings.py`, `totp.py`, `oidc.py`, `setupgate.py` | signin, accounts, two_factor, setup_gate, totp_locality, hardening |
| `locality.py` | totp_locality, hardening |
| `live.py` | live, conflicts, hardening |
| `sharelink.py`, `imgmeta.py` | sharelink, imgmeta |
| `flights.py`, `flightlog.py`, `airports.py` | flights, flights_m1, flights_claude, flights_export |
| `photos.py`, `thumbs.py` | photos, auto_cover, thumbs, places |
| `places.py` | places |
| `immich.py` | immich |
| `fx.py` | fx, scheduler |
| `scheduler.py` | scheduler, admin_panel |
| `trash.py` | trash |
| `adminlog.py` | admin_panel |
| `archive.py` | archive, flights_export |
| `search.py`, `ics.py` | search_calendar |
| `settings.py` | settings, planner, map_pins |
| `sample.py` | seed, map_pins, app |
| `assets.py` | perf, pwa_stats_sun |
| `static/` (JS, CSS, worker) | home, globe, sheet, trips_list, trip_view, layout_rules, pwa_stats_sun, map_pins, places |
| `wanderlost.service` | service |
