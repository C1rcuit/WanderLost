/* Which of the trip's points are inside the map's current view?
 *
 * Pure functions over the loaded trip, with no DOM or Leaflet: the map's
 * points sidebar (map.js) calls pointsInView() on every move/zoom. Kept
 * small and separate so the rule is easy to review:
 *
 *   - a point is an entry with coordinates that passes the map filters
 *     (the same predicate that decides which pins are drawn);
 *   - it is "in view" when its latitude is within [south, north] and its
 *     longitude within [west, east], allowing for a view that crosses the
 *     antimeridian or spans more than the whole world (Leaflet's
 *     worldCopyJump can report longitudes beyond +-180);
 *   - rows come in travel order: day by day, entries in their order, with
 *     the pin number the map shows (position in the day, from 1); then the
 *     Ideas pins, labelled with a star.
 *
 * Also the sidebar's open/collapsed rule (pointsListOpen), so the
 * per-browser choice is decided in one testable place. */

const hasCoords = (e) => typeof e.lat === 'number' && typeof e.lng === 'number';

/** Is lng within [west, east] on a circle? west/east may lie outside +-180. */
export function lngInside(lng, west, east) {
  if (!(east >= west)) return false;
  if (east - west >= 360) return true;
  const norm = (x) => ((x % 360) + 540) % 360 - 180; // to [-180, 180)
  const w = norm(west);
  const span = east - west;
  const d = ((norm(lng) - w) % 360 + 360) % 360;      // degrees east of west
  return d <= span;
}

/** bounds: { south, west, north, east } (plain numbers). */
export function inBounds(lat, lng, b) {
  return lat >= b.south && lat <= b.north && lngInside(lng, b.west, b.east);
}

/** Every point of the trip in travel order:
 *  [{ id, label, title, lat, lng, di (day index) | idea: true, entry }].
 *  `passes(entry, where)` is the map filter (where = { day } | { idea: true }). */
export function tripPoints(trip, passes) {
  const ok = passes || (() => true);
  const out = [];
  (trip.days || []).forEach((d, di) => (d.entries || []).forEach((e, ei) => {
    if (hasCoords(e) && ok(e, { day: d, di })) {
      out.push({ id: e.id, label: String(ei + 1), title: e.title || '', lat: e.lat, lng: e.lng, di, entry: e });
    }
  }));
  (trip.ideas || []).forEach((e) => {
    if (hasCoords(e) && ok(e, { idea: true })) {
      out.push({ id: e.id, label: '★', title: e.title || '', lat: e.lat, lng: e.lng, idea: true, entry: e });
    }
  });
  return out;
}

/** The points inside `bounds`, in travel order. */
export function pointsInView(trip, bounds, passes) {
  return tripPoints(trip, passes).filter((p) => inBounds(p.lat, p.lng, bounds));
}

/** Is the sidebar open, given the stored choice (localStorage
 *  'wl-points-list')? Only an explicit '0' collapses it: no choice yet,
 *  '1' or anything unexpected leaves it open (the default). The Phase C
 *  "Hide" option stored '0' under the same key, so it carries over as
 *  collapsed. */
export function pointsListOpen(stored) {
  return stored !== '0';
}
