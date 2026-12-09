# Flight tracking

Overview: README [Flight tracking](../README.md#flight-tracking). The Flights tab tracks the flights on your trips, and any flight you add by hand (*Add a
flight*: airline, flight number and date; it belongs to the account that added it), with live
status: delays, gates, terminals, baggage claim, the aircraft working the flight, and where that
aircraft is coming from. Flights on trips register themselves automatically whenever the flight
list is read.

It needs a FlightAware AeroAPI key in `WANDERLOST_FLIGHTAWARE_KEY`. Without a key the tab is
dormant: it lists what would be tracked with the booked times, explains itself, and nothing is
ever looked up. AeroAPI's personal tier is pay-as-you-go with a small free monthly allowance, so
polling is deliberately frugal: a lookup only writes a new snapshot when something material
changed, and the cadence adapts to the flight. The `flight-watch` [job](background-jobs.md#background-jobs) ticks
every 5 minutes and looks up only the flights that are due:

| Time to departure | Checked at most every |
| --- | --- |
| More than 48 hours | 6 hours |
| 48–12 hours | 30 minutes |
| Under 12 hours | 5 minutes |
| While en route, until the final hour | 30 minutes |
| The final hour, and until 2 hours after the expected arrival | 5 minutes |
| Not arrived 2 hours after its expected arrival | 1 hour |
| Arrived or cancelled, or 36 hours after departure | Never again |

A lookup that failed (an unknown flight number, a refused key, a rate limit) is not retried more
often than every 30 minutes.

**Caps.** A per-day counter (300 lookups) and a per-month counter (900, inside the free
allowance), both shown on the flight-watch job in *Settings → Jobs* and in the admin panel's
health view, cap spending. Each lookup is counted before it is sent, so concurrent refreshes
cannot overshoot either cap. FlightAware's live window reaches about two days ahead and ten days
back, so a flight outside it is never queried: its page shows the booked (or recorded) times and
says why.

**The tracker** (`#/flights`) lists upcoming flights, or previous ones, and opens a detail page
per flight (`#/flights/flight/<key>`): gates, terminals, baggage, delays, the aircraft and its
inbound flight, a flat route map, and what changed between lookups. (There is no aggregate on-time
panel: the app tracks too few flights for one to mean anything.) The list's map is a MapLibre globe; a browser
without WebGL 2 gets the list alone, and each flight's detail page keeps its own flat route map.
Its stats (great-circle miles, flights per year, top aircraft, favourite destinations) come from
the trips and the tracked store through the read-only `GET /api/flightlog` (and
`/api/flightlog/<key>` for one flight), which makes no lookups of its own. The admin's *Refresh*
uses the same `POST /api/flights/<id>/refresh` path as the flight-watch job: one lookup path, one
set of caps. Airport coordinates come from a built-in public reference table
(`wanderlost/airports.py`); a flight touching an airport outside it is counted as unmeasured
rather than as zero miles, and left off the globe.

**Who sees what.** A tracked flight that came from a trip is visible to whoever may open that
trip; a hand-added or imported record is visible to the account that owns it (and admins).
Imported and hand-added records are kept per owner and are merged with a trip's flight only
through an AeroAPI sync, so one account cannot overwrite or spoof another's record. Deleting a
record and forcing a refresh are admin actions (a refresh spends real quota).

**Boarding-pass cards.** Each flight in the list is a boarding-pass card: the route section,
then a rail of tear-off tickets, one per traveler (name with an initials avatar, boarding group,
seat, the flight number), beside the route when the card is wider than 640px and below it
otherwise. When the flight has a booking confirmation code, every ticket ends with it beside a
decorative barcode (bars derived from the code; it encodes nothing). A flight with no travelers
shows one stub with its gate, terminal and aircraft. The detail view shows the same tickets
larger. The owner adds travelers and sets the code from the rail header (`POST
/api/flights/<id>/travelers`, `POST /api/flights/<id>/confirmation`); anyone else on a shared trip
edits only their own ticket. The code shown is the tracked record's own, else the one on the
trip's flight; a record registered by another account's trip never lends its code. Removal lives
only at the bottom of the detail view, never on a list card: a flight you may remove shows its
Remove button there (with the usual confirmation); a trip's flight shows instead the server's note
that it is removed from the trip.

**Export and import** of the whole visible flight history are described under
[Export, import and backup](export-import.md#export-import-and-backup). Tracked flights are stored as
human-readable JSON in `flights/` in the data directory ([format](data-format.md#tracked-flight-store)).
