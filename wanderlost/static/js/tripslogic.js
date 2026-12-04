/* Trips-tab logic, free of DOM and network so it can be tested on its own:
 * the split of the trips list (GET /api/trips) into Upcoming / Active and
 * Archived, each section's order, and which sections are folded.
 *
 * Dates are ISO strings (YYYY-MM-DD), compared as plain text. A trip is
 * archived when its end date is before today; every other trip (active,
 * upcoming, or ending today) is upcoming/active. A trip without two valid
 * dates cannot be placed in time, so it goes at the end of Upcoming /
 * Active rather than vanishing. */

const ISO = /^(\d{4})-(\d{2})-(\d{2})$/;

/** Is s a real calendar date in YYYY-MM-DD form? */
export function validDate(s) {
  const m = typeof s === 'string' && ISO.exec(s);
  if (!m) return false;
  const d = new Date(Date.UTC(+m[1], +m[2] - 1, +m[3]));
  return d.getUTCFullYear() === +m[1] && d.getUTCMonth() === +m[2] - 1 && d.getUTCDate() === +m[3];
}

/** A list entry's range { start, end }, or null without two valid dates.
 *  Ends given the wrong way round are read as the range they span. */
export function listRange(t) {
  const a = t && t.start_date, b = t && t.end_date;
  if (!validDate(a) || !validDate(b)) return null;
  return a <= b ? { start: a, end: b } : { start: b, end: a };
}

const byText = (x, y) => (x < y ? -1 : x > y ? 1 : 0);
const nameOf = (t) => String((t && t.name) || '').toLowerCase();

/** Split trips into { upcoming, archived }, each ordered:
 *  upcoming — dated trips by start date ascending (then end, then name),
 *  followed by undated trips in the order given; archived — by end date
 *  descending (then start descending, then name). Every trip appears once. */
export function groupTrips(trips, today) {
  const dated = [], undated = [], archived = [];
  for (const trip of trips || []) {
    const r = listRange(trip);
    if (!r) undated.push(trip);
    else if (r.end < today) archived.push({ trip, r });
    else dated.push({ trip, r });
  }
  dated.sort((x, y) => byText(x.r.start, y.r.start) || byText(x.r.end, y.r.end) || byText(nameOf(x.trip), nameOf(y.trip)));
  archived.sort((x, y) => byText(y.r.end, x.r.end) || byText(y.r.start, x.r.start) || byText(nameOf(x.trip), nameOf(y.trip)));
  return { upcoming: dated.map((x) => x.trip).concat(undated), archived: archived.map((x) => x.trip) };
}

/** The two sections in display order, as { id, title, trips, count }. */
export function tripSections(trips, today) {
  const g = groupTrips(trips, today);
  return [
    { id: 'upcoming', title: 'Upcoming / Active', trips: g.upcoming, count: g.upcoming.length },
    { id: 'archived', title: 'Archived', trips: g.archived, count: g.archived.length },
  ];
}

/* -- fold memory (per browser, the Home tiles' pattern) -------------------- */

export const FOLD_KEY = 'wl-trips-folded';
/** Folded on a first ever view: the archive. */
export const DEFAULT_FOLDED = ['archived'];

/** The folded section ids remembered in storage, or the default when none
 *  has been saved (or storage is unreadable). */
export function readFolded(storage) {
  let raw = null;
  try { raw = storage && storage.getItem(FOLD_KEY); } catch (e) { raw = null; }
  if (raw == null) return DEFAULT_FOLDED.slice();
  try {
    const v = JSON.parse(raw);
    return Array.isArray(v) ? v.filter((x) => typeof x === 'string') : DEFAULT_FOLDED.slice();
  } catch (e) { return DEFAULT_FOLDED.slice(); }
}

/** Fold or unfold one section and remember the whole choice. Returns the
 *  new list of folded ids. */
export function setFolded(storage, id, on) {
  const set = new Set(readFolded(storage));
  if (on) set.add(id); else set.delete(id);
  const out = [...set];
  try { storage.setItem(FOLD_KEY, JSON.stringify(out)); } catch (e) { /* no memory: the choice lasts this view */ }
  return out;
}
