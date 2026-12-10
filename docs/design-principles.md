# Design principles

1. **No personal information in the source.** The repository holds only code and obviously
   sample content. The sample trip visits real places in Japan (Tokyo, Kyoto, Osaka) on an
   invented itinerary, with placeholder hotels, an invented airline and SAMPLE confirmation codes. All user data lives in `DATA_DIR`, outside the code tree, and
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
   the tile variables in the [configuration reference](configuration.md#configuration-reference) can point them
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
   [Online services](online-services.md#online-services), [Background jobs](background-jobs.md#background-jobs) and
   [Flight tracking](flights.md#flight-tracking), each can be turned off, and every call is counted in the
   [admin panel](admin-panel.md#admin-panel). What is fetched is stored in the trip folder and is ordinary
   local data from then on.
