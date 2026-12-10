# Collaboration: presence, live updates and concurrent edits

**Who's here and live updates.** While a trip is open, the page tells the server every 15 seconds
what it is looking at (a day or a section), and the trip header shows an initials avatar for each
person viewing it, with a tooltip such as "viewing Day 4 — Kyoto" in the sample trip (the cluster appears once
someone else is there). A lease lasts 45 seconds after its last heartbeat. A save by anyone lands
on everyone's screen within a moment: the changed item is redrawn in place with a short "Grace
changed this · just now" marker, and an item you are editing yourself is never swapped under you
(its form says it changed elsewhere instead). This travels over one Server-Sent Events stream per
open trip (`GET /api/trips/<slug>/events`), which needs no configuration; behind a proxy, make
sure it does not buffer `text/event-stream` responses (Caddy, and nginx with the
`X-Accel-Buffering: no` the server sends, are fine). A subscriber that falls too far behind (64
queued events) is closed; its browser reconnects and refetches. Presence lives only in memory and
is never saved; it follows the same access rules as the trip itself, and anyone who loses access
drops out of the list at once.

**When two people edit at once.** You never lose someone else's work by saving yours, and they
never lose yours. Each item (a day, an entry or idea, a flight, a reservation, a checklist item,
an expense, and the trip's own details) remembers how many times it has been saved. When you open
a form, the app notes that count. When you press Save:

- *Nobody else saved it meanwhile* (almost always): it saves, exactly as before.
- *Someone else saved it, but changed different things* (say Grace fixed the title while you
  added notes): both changes are kept, and a short message tells you whose changes were kept as
  well.
- *You both changed the same thing* to different values: nothing is saved yet. A dialog shows
  that field with **theirs** (who set it, and when) beside **mine**. Pick one per field (theirs
  is picked to start with, since it is already saved), or use *Keep all mine* / *Use all
  theirs*, and press *Save my choices*. *Cancel* takes you back to your form with your typing
  intact.
- *You delete or drag something someone has just changed*: you are asked first ("Grace edited
  this entry since you opened it"), so a delete never throws away a change you have not seen.

If two people change something to the same value, that is not a clash. One-tap controls (ticking
a checklist box, saving a day's map view, a photo caption, the budget's currency) change only
their one value and are not checked. Scripts using the API are unchecked unless they opt in (see
`base_version` under [HTTP API](http-api.md#http-api)). The checks rely on one WanderLost server process
owning the data folder (the normal setup): two server processes on the same `DATA_DIR` are not
supported.
