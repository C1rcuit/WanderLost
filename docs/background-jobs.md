# Background jobs

A scheduler thread inside the server starts its jobs on its own. There is no cron, inside or
outside a container, so the plain `python3 -m wanderlost`, the systemd unit and Docker all behave
the same.

| Job | Default | Does |
|---|---|---|
| `fx-refresh` | daily at 06:00, on | Refreshes the ECB exchange rates (as *Update rates* does). |
| `photo-sync` | daily at 03:00, on | Runs the trip-wide photo sync for every trip: entries with a location and no photos get some. Entries that have any photo, and entries without a location, are left alone. |
| `flight-watch` | every 5 minutes, on | Looks up the tracked flights that are due under the [polling cadence](flights.md#flight-tracking). Inert without a FlightAware key. |
| `trash-purge` | daily at 04:30, on | Permanently erases everything that has been in the trash for more than 30 days (see [Trash](trash.md#trash)). |

- **Control.** *Settings → Jobs* (admins) shows each job's schedule, its last run and result, an
  on/off switch and *Run now*. The same is in the API (`GET /api/jobs`, `PATCH /api/jobs/<name>`,
  `POST /api/jobs/<name>/run`), and the settings and results are kept in `settings.json` under
  `scheduler` (see [settings.json](data-format.md#settingsjson)).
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
