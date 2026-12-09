# Admin panel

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
