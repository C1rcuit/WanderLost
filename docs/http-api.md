# HTTP API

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
| `GET, PUT /api/admin/auth` | `{"two_factor"?, "require_sso_remote"?}` | Admins: the [Authentication settings](auth.md#authentication-settings), with each account's switch and enrolment (never a key); a change applies at once (409 before the first admin exists) |
| `POST /api/me/two-factor/start` · `POST /api/me/two-factor/confirm` | `{"current"?}` · `{"code"}` | Your own authenticator, while two-step sign-in is on for you (else 409): a new key held for this session only (replacing a working one needs `current`, your password), then stored when a code confirms it |
| `GET /api/config` | | Client configuration: version, upload limits and types, photo and place sources, basemaps, whether Immich is configured |

**Trips, sharing and collaboration**

| Method & path | Body | Does |
|---|---|---|
| `GET /api/trips` | | List the trips you may open (summaries, each with `access`: `admin`, `owner`, `editor` or `viewer`) |
| `POST /api/trips` | trip fields | Create a trip. Unless `WANDERLOST_AUTO_COVER=off`, a cover search for the trip's name then runs in the background; a cover it finds arrives later ([Automatic cover](features.md#automatic-cover)) |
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
| `GET /api/trips/<slug>/export` | | The trip as a ZIP download (streamed). See [Export, import and backup](export-import.md#export-import-and-backup) |
| `GET /api/trips/<slug>/calendar.ics` | | The trip as an iCalendar download (`text/calendar`), see [Calendar file](features.md#calendar-file) |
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
| `DELETE /api/flights/<id>` | none | Remove a tracked record: its owner (admins: any). 404 for a flight you cannot see (as for an unknown id), 403 when you see it but do not own it, 409 `"this flight is part of a trip: remove the flight from the trip to remove it here"` for the shared record of a flight a trip still carries |
| `POST /api/flights/<id>/refresh` | none | Admins: look it up now (counts against the caps): `{"flight", "message", "lookups"}`. 400 without a FlightAware key |
| `POST /api/flights/<id>/travelers` | `[{"user", "name", "seat", "group"}…]` | Replace the flight's travelers (owner), or change only your own entry (anyone else who sees it). 404 when you cannot see it, 403 beyond your rights, 400 for a bad entry |
| `POST /api/flights/<id>/confirmation` | `{"confirmation": str}` | Set the flight's booking code (owner only): trimmed, upper-cased, at most 10 of A–Z, 0–9 and `-`; `""` clears it. `{"flight", "confirmation"}`. 404 when you cannot see it, 403 when not the owner, 400 when invalid. Audit-logged (whether a code is set, never the code) |
| `GET /api/flightlog` · `GET /api/flightlog/<key>` | | Read-only: `{"configured", "today", "flights", "stats", "airports"}` for the Flights tab · one flight's detail. Makes no lookups. Each flight carries `travelers`, `confirmation` (the record's code, else its trip flight's), `shared_trip`, `is_owner`, `can_remove`, and `remove_note` (the 409 guidance) on a trip flight you own |
| `GET /api/flights/export` | | The flight history the account can see as a dated ZIP download (streamed) |
| `POST /api/flights/import` | raw ZIP bytes | Add flights from a flights export. 200 with `{"added", "skipped", "rejected", "ignored"}`; 400 / 413 with `error` for a refused archive, nothing written |

**Admin, jobs, trash, backup and Immich** (admins only, except the Immich routes' trip writes)

| Method & path | Body | Does |
|---|---|---|
| `GET /api/admin` · `GET /api/admin/<logins\|audit\|services\|health\|resources\|issues>` | | The [admin panel](admin-panel.md#admin-panel)'s data, all or one part |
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
| `GET /static/…` · `GET /static/v/<digest>/…` | | Static files, open without sign-in (they hold no data). See [Loading and caching](architecture.md#loading-and-caching) |
| `GET /sw.js` | | The service worker (open without sign-in, like `/static/`). Its cache name is a digest of the static files, filled in when served |
