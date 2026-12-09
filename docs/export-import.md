# Export, import and backup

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
