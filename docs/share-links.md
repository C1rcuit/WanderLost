# Share links

A trip's owner (or an admin) can make a link that lets **anyone who has it** read that one trip,
with no account: open the trip's *Share* dialog and use *View-only link*. Pick how long it lasts
(7 days, 30 days, or no expiry; 30 is the default), press *Create link*, then *Copy link*. Treat
the link like a key: whoever holds it can look, and it can be forwarded.

- **What it shows.** A separate, read-only page rendered on the server from a whitelist of
  fields: the cover, the days with their times, places, addresses, notes, descriptions, travel
  and photos, a map with the pins (pan and zoom only), flights (airline, number, route, times)
  and reservations (kind, name, provider, dates, address).
- **What it never shows.** Documents and attachments of any kind (they can hold booking
  references and personal details), confirmation codes, seats, costs, expenses and budget
  totals, the checklist, flight and reservation notes, the trip's own notes, the Ideas list, the
  activity log, who the trip is shared with, and any other trip. The page has no buttons, forms
  or editing code; its one script only draws the map from data already in the page, and its own
  security policy (`connect-src 'none'`, `form-action 'none'`) forbids it from calling the app's
  API. The link opens nothing else: `/api/...` and `/files/...` refuse it.
- **The token.** 256 random bits (`secrets.token_urlsafe(32)`), shown to the owner once, in the
  reply that makes it. WanderLost keeps only its SHA-256 fingerprint in the trip's `meta.json`,
  so it cannot show the link again: if you lose it, make a new one. A presented token is hashed
  and compared with every live trip's digest in constant time. Unknown, expired, revoked and
  malformed tokens all get one identical not-found page.
- **Expiry and revoking.** The Share dialog shows *active until …*, *expired* or *revoked*.
  *Revoke* ends the link at once. Making a new link also ends the old one at once: there is only
  ever one link per trip. Deleting the trip ends it too.
- **Privacy.** The page tells browsers and search engines not to keep or index it
  (`Cache-Control: private, no-store`, `X-Robots-Tag: noindex, nofollow`) and to send no
  `Referer`, so the map's tile server never sees the link. WanderLost's own request log writes
  `/s/…` instead of the link. A reverse proxy in front of WanderLost keeps its own access log: if
  it logs full URLs, the links end up there, so turn that off or redact `/s/` paths there.
  Photos are sent without their EXIF/XMP/IPTC metadata or PNG text chunks (location included);
  the stored files keep it. Photos, unlike the page, may be kept by the browser privately for 5
  minutes; after that it asks again, and a revoked link gets the not-found page. The itinerary's
  small photo tiles use the [thumbnails](features.md#reservations-documents-and-photos)
  (`/s/<token>/thumb/<name>`) where a photo has one.
- **Backups and restores.** A full backup holds each trip's `meta.json`, so it carries the link's
  fingerprint and state (never the link). Restoring a backup brings links back as they were then:
  a link you revoked after that backup works again. After a restore, check the Share dialog of
  shared trips and revoke or remake links as needed. A single-trip export or import never carries
  a link.
