# Online services

Every outbound call the server makes is HTTPS to a fixed set of public hosts (the one exception
is your own Immich URL), carries a descriptive User-Agent
(`Wanderlost/<version> (self-hosted trip planner; <WANDERLOST_CONTACT>) …`, the contact left out
when unset), and is counted in the [admin panel](admin-panel.md#admin-panel). Requests answered HTTP 429 or 503
are retried up to 3 times: after the `Retry-After` the source asks for (capped at 60 s),
otherwise after about 2, 4 and 8 s. The browser never talks to these services and never sees a
key. Fetched results are stored in the trip folder, so afterwards they work offline and travel
with the data.

## Fetching place photos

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

## Photos from Immich

If you run [Immich](https://immich.app/), an entry's photo panel gains **Add from Immich** once
both `WANDERLOST_IMMICH_URL` and `WANDERLOST_IMMICH_API_KEY` are set (it is invisible otherwise).
Only admins use the Immich library.

- **The picker** opens on the entry's day date, showing the photos taken that day (by the clock
  where they were taken). *Albums* and *Search* (Immich's smart search) are the other modes.
  Thumbnails come from Immich's thumbnail endpoint through the WanderLost server, so browsing is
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

## Place search and descriptions

Searches go from the browser to the WanderLost server, which asks the provider.

- **OpenStreetMap Nominatim (default, no key).** Search, reverse lookup (point → address) and
  place details. WanderLost follows the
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

## Exchange rates

The budget's combined totals use the ECB daily reference rates (`eurofxref-daily.xml`, about 30
currencies, in units per euro), cached in [`fx-rates.json`](data-format.md#exchange-rate-cache).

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
