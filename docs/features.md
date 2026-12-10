# Feature reference

The README's [Features](../README.md#features) section is the overview; this is the detail.

## Home, Trips and Flights

The top bar has three modes:

- **Home** puts every trip on one map (a 3D globe drawn with MapLibre GL, or Leaflet's flat map
  where the globe cannot be drawn or is switched off), with overlay tiles listing upcoming trips
  and flights and the trips on the map. While a trip is under way it tracks today: with the
  browser's permission, it shows your own position on the map and gives directions to the next
  stop. Browsers give no position to a plain-HTTP page that is not `localhost`. On phones the
  tiles become one scrolling column in a bottom sheet that rests at its summary, halfway or
  fully open, and swipes on down to just its grip above the tile bar (map full screen); the
  globe stays centred in the part of the map above the sheet, shrinking to fit there while it
  is shown whole. The page is sized to the dynamic viewport (`100dvh`), so in a mobile browser
  tab the tile bar sits above the browser's own toolbar. Over 900px wide the globe opens filling
  the map's height; at 900px and under it opens whole, as before. The Flights globe opens centred
  in the map beside its flight list rather than behind it (phones unchanged).
- **Trips** lists the trips in two collapsible sections, *Upcoming / Active* and *Archived*,
  each trip with a large cover, its dates and a short summary, under a
  [stats strip](#stats-sunrise-and-sunset). *Import trip…* and *+ New trip* sit at the top, and
  *Add sample trip* adds a fresh copy of the sample trip (a week in Japan).
- **Flights** is the [flight tracker](flights.md#flight-tracking).

## Trip view

The trip's cover runs across the top as a wide hero band, with the name, dates and summary over
it (a gradient in the accent colour when there is no cover). The itinerary is on the left and a
large map on the right. Drag the divider to resize the map; double-click it, or use *Minimise
map*, to fold the map away. Section tabs under the cover switch between the itinerary, Ideas,
flights, reservations, the checklist and the budget.

- **Trip Functions.** Two buttons sit on the cover band: *Edit trip*, and *Trip Functions*, a
  menu with the trip's other actions: *Fetch photos*, *Shift dates…*, *Replace cover* (or *Add
  cover*) and *Remove cover*, *Share…*, *Export ZIP* and *Add to calendar (.ics)*. It closes on
  Escape or a tap outside, and works from the keyboard (arrow keys, Home, End).
- **Expand all / Collapse all.** The two small arrow icons beside the *Itinerary* heading open
  or fold every day. Folding or opening a day, alone or all at once, keeps your place: the
  header you tapped stays where it was on the screen.
- **Day selector.** Above the days, a row of *Day 1, Day 2…* chips stays pinned under the section
  tabs while you scroll, highlights the day you are reading, and scrolls to a day when clicked.
- **Pins in view.** A narrow list on the left of the map shows the pins currently inside the map,
  numbered as on the map and in travel order, and follows every pan and zoom. Pins hidden by the
  filters are left out. Clicking a row zooms to that pin and opens it, as *View on map* does. The
  arrow (‹) on the list's header collapses it, leaving a small arrow (›) on the map's edge to
  bring it back; the choice is saved in the browser, at every screen width.
- **Phones.** On narrow screens the trip view has two layouts. *Switch* (the default) gives the
  map or the itinerary the whole screen, with an *Itinerary / Map* button at the bottom to swap
  them. *Split* shows the map above the scrolling itinerary. The choice is made in *Settings* (under
  *Appearance* for admins, *Layout* for other accounts) and is saved in the browser only. Changing layout keeps the
  map's position, an open pin and your place in the itinerary. A day's *Map* button frames that
  day on the map; in *Switch* it also brings up the map, and *Itinerary* returns you to the same
  place in the list.
- **Directions.** Every entry, idea and pin info box has a directions icon that opens the place
  in Google Maps directions.

## Days, entries and ideas

- **Days** collapse and can be renamed. Each has its own colour, its own entries in order, and
  travel times between the entries. Entries can be added, edited and deleted, and dragged to
  reorder them within a day or move them to another day. The entry editor also has *Day* and
  *Position* fields for keyboard and touch use. Days, flights and reservations can be reordered
  by dragging too. *Duplicate* in the day editor copies a day (entries, travel, photos and
  documents, all with new ids and their own file copies) right after it. *Shift dates…* under
  *Trip Functions* moves the trip's dates, every day, flight and reservation by a number of
  days, earlier or later.
- **Ideas.** Under the days, an Ideas list holds places with no day yet. Ideas are entries like
  any other (with a ★ pin when located). Drag an idea onto a day, or an entry into Ideas, or use
  the editor's *Day* field.
- **Ratings and tags.** An entry can carry a 0–5 star rating and tags. Tags show as chips in the
  list; clicking one filters the map and list to entries with that tag.
- **Locations** are found with [place search](online-services.md#place-search-and-descriptions) in the entry
  editor, picked by clicking the small map, or typed as coordinates. Before a pinned entry is
  saved, the editor warns about a likely duplicate in the trip.
- **Descriptions.** *Fetch description from Wikipedia* fills the entry's description with the
  lead of the place's Wikipedia article, linked to its source and shown under the entry's title.
  Your own notes are never touched.

## Map

- Each entry with a location is a pin, filled with its day's colour (the same colour as the
  day's header) and numbered to match the list. Ideas have no day, so their pins are a muted grey
  (dashed, marked ★). Categories filter pins but never colour them.
- Clicking a pin opens its details, with a *Show in list* link. *View on map* on an entry zooms
  to its pin.
- Selecting a day (its header or its *Map* button) frames that day's pins and draws a dotted line
  through them in travel order. *Save view* keeps the current map position for that day.
- **Decluttering.** Pins are never merged into count bubbles. Where they crowd each other, minor
  pins shrink to small dots in their day's colour (white ring); at the whole-trip zoom most are
  dots. Tapping a dot zooms in, centred on it, until the pins there have room; a pin shown
  full-size opens its details as usual. Hotel, airport and train-station pins always stay
  full-size: a hotel is a rounded rectangle with a home icon and its number, an airport a plane,
  a station a train (still in the day's colour). Which entries get them is set by their category
  ([*map pin*](#settings-categories-and-appearance)).
- **Stacks.** Pins at the same spot (or too close to separate even fully zoomed in) show as a
  stack, earliest on top, with the layers beneath peeking out in their day colours. Tapping a
  stack fans it out: each pin moves a little around the spot on a short leg, full-size and
  tappable. Tapping the map, zooming or dragging folds them back.
- **Filters** above the map show or hide pins by category, status (*Planned*, *Booked*: has a
  confirmation number, *Idea*), day, tag, and "only with photos", and turn the route line on or
  off. List entries that are filtered out are dimmed in step. Filters are not saved.
- **Basemaps.** The layers button switches between *Streets*, *Topographic*, *Satellite*,
  *Light* and *Dark* (any of the extra four can be turned off by configuration). Without a choice
  the map follows the theme: dark palettes use the dark layer, light palettes the streets layer.
  A choice made with the button lasts until the browser tab is closed. The Home and Flights
  globes use the same basemaps.

## Reservations, documents and photos

- **Reservations & documents.** Each booking has a type, confirmation number, dates, address,
  cost and notes, and the trip has its own documents. Trips, entries, flights and reservations
  all take uploads (JPG, PNG, PDF, TXT), which preview in the app.
- **Photos.** Each trip has a cover image, and each entry can have photos, shown as small
  thumbnails in the day list (up to six; past that the sixth is a "+N" that opens the rest) with
  a gallery view. The grids use small thumbnails made from each photo's own EXIF preview (about
  160 px, cached under `cache/thumbs/`, originals never changed); full pictures are used for the
  trips-list covers, the trip header and the gallery. Any photo or document can be replaced,
  renamed, captioned or removed.
- **Photo fetch** pulls up to 9 photos of an entry's place: *Fetch photos* in the entry editor
  for one entry, *Fetch photos* under *Trip Functions* for every located entry that has none yet.
  See [Fetching place photos](online-services.md#fetching-place-photos). With Immich configured, *Add from Immich*
  copies photos from your own library ([Photos from Immich](online-services.md#photos-from-immich)).

## Automatic cover

When a trip is created, the app looks up one landscape photo of the place its name describes
("Trip to Japan 2027" searches for *Japan*; "Tokyo, Kyoto and Osaka", the sample trip's cities, for *Tokyo Kyoto Osaka*, then *Tokyo*)
on Wikimedia Commons (no key; openly licensed), downloads it into the trip's own images folder
1920 px wide (a standard Wikimedia size), and makes it the cover. It is only a starting default:
it is set only while the trip has no cover, never over one you chose, and *Replace cover* /
*Remove cover* work on it as on any other. The photo's creator, licence and Commons page are kept
with it (`cover.auto: true`, `source`, `source_url`, `title`, `creator`, `license`,
`license_url`) and shown under it when the cover is opened. Creating the trip never waits for
the search: nothing found, a network error or an unsuitable picture just leaves the trip without
a cover. Portrait, small and panorama-strip pictures are skipped. The trip's name is sent to
Wikimedia; `WANDERLOST_AUTO_COVER=off` turns this off. The lookup is logged as `auto-cover`.

## Checklist and budget

- **Checklist.** A to-do list per trip. Tick an item to save it at once. Each item has a label
  and notes, and the section header shows progress ("2 of 4 done"). Type into the box under the
  list and press Enter to add an item quickly.
- **Budget.** Expenses per trip, each with a label, category, amount, currency, status (`paid`,
  `planned`, `estimated`, or your own word) and detail. Amounts show with thousands separators
  and two decimals. The section shows a total per currency, plus how much of each is paid so far
  (expenses whose status is `paid`) and how much is still to pay.
- **Currency conversion.** Each trip has a display currency (chosen in the Budget section; by
  default the first expense's currency, else USD). Under the per-currency totals the Budget shows
  an approximate combined total, paid so far and still to pay in that currency, converted at the
  European Central Bank's daily reference rates and labelled with the rate date. No API key is
  needed. Expenses in a currency the ECB does not publish are left out of the combined total, and
  the page says so. Stored amounts are never changed. Offline, the last saved rates are used;
  with none saved, only the per-currency totals show. See [Exchange rates](online-services.md#exchange-rates).
- Checklist items and expenses can be added, edited, deleted, and reordered by dragging or with
  their ↑ / ↓ buttons, which work with the keyboard and on touch screens.

## Search

The box in the top bar (or press `/`) searches every trip you may open: entry titles, place
names, towns, addresses, notes, descriptions, tags, categories and confirmation numbers, plus day
titles and notes, flights, reservations and the trips' own name, summary and notes. Matching
ignores case and accents (`zurich` finds *Zürich*). Results are grouped by trip, each with the
matched field and a short excerpt; choosing one opens the trip and brings that entry, day,
flight or reservation into view, pulsing, as *Show in list* does. The server keeps a
pre-folded search text per trip alongside its parse cache, so a search does not re-read every
file.

## Calendar file

*Add to calendar (.ics)* under *Trip Functions* downloads the trip as an iCalendar file (RFC
5545) for any calendar app. Entries with a time are timed events (to their end time, if set);
entries without one are all-day events on their day; flights run from departure to arrival;
reservations with dates are all-day events from their first to their last day. Times are written
as the place's wall-clock time with no time zone ("floating"), exactly as typed, so 09:00 shows
as 09:00 in any calendar. Ideas and entries on undated days are left out. Re-importing the file
updates the same events rather than adding copies. Lines are folded at 75 octets without
splitting a character.

## Stats, sunrise and sunset

- **Stats.** A strip atop the trips list counts the trips, the countries in their itineraries
  (from entries' country codes, which place search fills in), the days on the road (every trip
  from first to last day, past and planned), the countdown to the next departure (or the day of
  a trip under way), and what has been spent: expenses marked paid, per currency, not converted.
- **Sunrise and sunset.** A small note at the foot of each day shows sunrise and sunset at its
  first pinned entry on that date, worked out in the browser with NOAA's solar formulas (no
  network, no key), in the place's local time from the entry's country code (and longitude, in
  countries with several zones). Without a country code the time zone is estimated from the
  longitude and marked `~UTC±n`. Near the poles the note says when the sun stays up or down all
  day. Days with no pinned entry or no date show no note.

## Settings, categories and appearance

*Settings* in the top bar opens a dialog with a category list on the left (a scrolling strip on
phones). Admins see **Appearance**, **Categories**, **Account**, **Data** (full backup and the
[Trash](trash.md#trash)), **Jobs** ([background jobs](background-jobs.md#background-jobs)) and **Admin** (accounts, the
[admin panel](admin-panel.md#admin-panel) and the shared-password switch). Other accounts see **Account** and
**Layout** (the per-browser phone layout, which admins find at the foot of Appearance) only. Each pane is built the first time it is opened.

- **Categories** lists the categories with their label colours (used for category labels and
  filter chips; pins always take their day's colour): add, rename, recolour or delete them, and
  choose each one's *map pin*: regular, hotel, airport or train station (defaults: *lodging* →
  hotel, *airport* → airport, *train station* → station; a category list saved before this choice
  existed gets the same defaults by name). Entries store the category's *name*. Renaming a
  category also renames it in every entry of every trip. Deleting a category leaves the entries'
  names as they are; their labels turn neutral grey until a category of that name exists again.
  A category typed in an entry that is not in the list is grey too.
- **Appearance** sets the mode (*System*, *Light* or *Dark*), the palette used for each
  (*Daylight* or *Paper* for light, *Night* or *Slate* for dark) and the accent colour: one of
  eight swatches, any colour from the picker, or the palette's own. Text on the accent is
  switched between white and black to keep a contrast of at least 4.5:1. *System* follows the
  device's setting and changes with it. The choice is app-wide, saved on the server in
  `settings.json`, and the page is sent already in the saved theme, so it never flashes the
  wrong one.
- **Account** changes your display name and password.

## Install as an app (PWA) and offline use

WanderLost is a Progressive Web App: browsers that support it offer *Install* / *Add to Home
Screen*, which opens it in its own window with the compass-pin icon. A service worker keeps the
app shell (the page, its start scripts, styles and icons; under 200 KB) so the app opens quickly
and still opens offline; other scripts are kept once used. The page itself always comes from the
server when it answers (network first), so an update reaches an installed app on its next
launch. For offline reading it also keeps the last copy of the trips list, the trips you opened,
settings and flights (never a search, a live update or your sign-in details), and up to 150
photos you viewed (never documents). Signing out empties those two caches, as does a session
that has ended. When WanderLost is updated, the worker replaces its cache with the new files and
the page asks for a reload. The worker never answers `/api/` or `/files/` requests from its
shell cache. Browsers only allow service workers over HTTPS or on `localhost`, so on a
plain-HTTP LAN address the app works without install or offline start.
