# Trash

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
