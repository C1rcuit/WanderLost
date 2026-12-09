# Data directory format

The data directory is the whole state of the app. Back it up by copying it, or with *Download
full backup* (see [Export, import and backup](export-import.md#export-import-and-backup)). JSON on disk is the
source of truth: the server checks `trip.json` on every request and reuses its last parse only
while the file is unchanged (same inode, size and modification and change times), so hand edits
show up on the next page load and survive restarts.

## Layout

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

## settings.json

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

The `scheduler` section holds one object per [background job](background-jobs.md#background-jobs):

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

## Accounts, access and activity files

`users.json` holds `{"users": [{"id", "username", "display_name", "email", "pw_hash", "is_admin",
"disabled", "created_at", "totp_enabled", "totp_secret", "totp_last_step", "oidc_issuer", "oidc_sub"}],
"setup_tokens": [{"hash", "user_id", "purpose", "created_at", "expires_at"}]}` (optional keys
appear once used). `pw_hash` is `scrypt$N$r$p$<salt>$<hash>` (empty until the person sets a
password) and a token's `hash` is the SHA-256 of the code. The server rereads the file when it
changes on disk.

A trip's `meta.json` is `{"owner_id", "acl": {"<user id>": "editor" | "viewer"}, "deleted_at",
"deleted_by"}` (`owner_id` null means the first admin), plus `"share_link": {"token_hash",
"created_by", "created_at", "expires_at", "revoked"}` once a [share link](share-links.md#share-links) has been
made (`token_hash` is the SHA-256 of the link's token, never the token; `expires_at` null means no
expiry; a revoked link also gets `"revoked_at"`).

`activity.jsonl` lines are `{"ts", "user_id", "action", "record_id", "field", "old", "new"}`;
`user_id` is an account id, or `_breakglass`, `_api`, `_open` or `_job`. When one save changes
several fields, `field` is null and `old`/`new` are objects keyed by field; strings over 2000
characters are cut. A field save's line (`"update"`) also ends with `"version"`, the record's
version after it. `GET /api/trips/<slug>/activity` returns the newest 200.

## trip.json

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
[Exchange rates](online-services.md#exchange-rates)); that total is worked out for display only and is never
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
under [Automatic cover](features.md#automatic-cover).

## Exchange-rate cache

`DATA_DIR/fx-rates.json` caches the last ECB table ([behaviour](online-services.md#exchange-rates)):

```jsonc
{ "base": "EUR", "date": "2030-05-09",             // the ECB's rate date
  "fetched_at": "2030-05-09T15:10:04+00:00",       // when WanderLost fetched it (UTC)
  "rates": { "EUR": 1.0, "USD": 1.08, "JPY": 162.5 /* … */ } }
```

## Tracked-flight store

`DATA_DIR/flights/<id>.json` holds one tracked flight, `<id>` being the ident and date (for
example `EX101-2030-05-10`): `ident`, `airline`, `flight_number`, `date`, `origin`,
`destination`, the trip link (`trip: {"slug", "flight_id"}`) or `manual: true` with its `owner`,
`created_at`, `last_checked`, `lookup_error` / `lookup_note`, the latest `snapshot`, its snapshot
`history` and an `events` log of what changed, its `travelers` (`{"user", "name", "seat",
"group"}` each) and its booking `confirmation` code (`""` when none; a record from before the
field reads as `""` and is not rewritten). `_usage.json` holds the day and month lookup
counters. Records are written atomically and are safe to read by hand.

## Rules for hand edits and import scripts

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
