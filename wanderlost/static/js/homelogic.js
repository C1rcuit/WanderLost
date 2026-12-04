/* Home-screen logic, free of DOM and network so it can be tested on its
 * own: trip date ranges, which trip is happening today, the next stop,
 * the geometry behind the "you are here" line, the rows of the overlay
 * tiles (upcoming trips, upcoming flights) and the on-trip tile's words
 * and directions. Dates are ISO strings (YYYY-MM-DD) and times "HH:MM";
 * both sort correctly as plain text. */

import { directionsUrl } from './util.js';
import { splitFlights, rowTimes, flightLabel } from './flightsclaudelogic.js';

/** A trip's date range: its days' dates when it has dated days, else the
 *  trip's own start/end fields. Null when neither gives both ends. */
export function tripRange(trip) {
  const dates = (trip.days || []).map((d) => d.date).filter(Boolean).sort();
  const start = dates.length ? dates[0] : (trip.start_date || '');
  const end = dates.length ? dates[dates.length - 1] : (trip.end_date || '');
  return start && end ? { start, end } : null;
}

/** The trip whose range contains today, or null. */
export function currentTrip(trips, today) {
  for (const t of trips) {
    const r = tripRange(t);
    if (r && r.start <= today && today <= r.end) return t;
  }
  return null;
}

/** Trips not yet over (today's trip included), soonest first, each as
 *  { trip, range }. Trips with no dates do not appear. */
export function upcomingTrips(trips, today) {
  return trips
    .map((trip) => ({ trip, range: tripRange(trip) }))
    .filter((x) => x.range && x.range.end >= today)
    .sort((a, b) => (a.range.start < b.range.start ? -1 : a.range.start > b.range.start ? 1 : 0));
}

/** The next stop at a moment given as (today, "HH:MM"): the first entry
 *  of today's day whose time has not passed — an untimed entry counts as
 *  still to come, in plan order. When today's timed entries are all past,
 *  the first entry of the next day that has any (laterDay: true) — an
 *  empty rest day in between is passed over, not taken as the end. Null
 *  when nothing remains. When today has no day of its own (a gap in a
 *  running trip's dates), the first entry of the earliest later dated day
 *  that has any (laterDay: true); null when there is none. */
export function nextStop(trip, today, hhmm) {
  const days = trip.days || [];
  const di = days.findIndex((d) => d.date === today);
  if (di < 0) {
    let best = null;
    for (const d of days) {
      if (d.date && d.date > today && (d.entries || []).length && (!best || d.date < best.date)) best = d;
    }
    return best ? { entry: best.entries[0], day: best, laterDay: true } : null;
  }
  const day = days[di];
  for (const e of day.entries || []) {
    if (!e.time || e.time >= hhmm) return { entry: e, day, laterDay: false };
  }
  for (const next of days.slice(di + 1)) {
    if ((next.entries || []).length) return { entry: next.entries[0], day: next, laterDay: true };
  }
  return null;
}

/** The words for when a later-day stop happens: "tomorrow" only when its
 *  day really is the next calendar day, else that day's date (or its
 *  place in the trip when the day is undated). */
export function laterDayWhen(stopDay, today, fmt, dayNumber) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(today || '');
  if (m && stopDay && stopDay.date) {
    const tomorrow = new Date(Date.UTC(+m[1], +m[2] - 1, +m[3] + 1)).toISOString().slice(0, 10);
    if (stopDay.date === tomorrow) return 'tomorrow';
    return 'on ' + (fmt ? fmt(stopDay.date) : stopDay.date);
  }
  return 'on day ' + dayNumber;
}

const R_KM = 6371;
const rad = (d) => (d * Math.PI) / 180;

/** Straight-line distance between two {lat, lng} points, in kilometres. */
export function distanceKm(a, b) {
  const dLat = rad(b.lat - a.lat), dLng = rad(b.lng - a.lng);
  const h = Math.sin(dLat / 2) ** 2 + Math.cos(rad(a.lat)) * Math.cos(rad(b.lat)) * Math.sin(dLng / 2) ** 2;
  return 2 * R_KM * Math.asin(Math.sqrt(h));
}

/** Initial bearing from a to b, in degrees clockwise from north. */
export function bearingDeg(a, b) {
  const y = Math.sin(rad(b.lng - a.lng)) * Math.cos(rad(b.lat));
  const x = Math.cos(rad(a.lat)) * Math.sin(rad(b.lat)) - Math.sin(rad(a.lat)) * Math.cos(rad(b.lat)) * Math.cos(rad(b.lng - a.lng));
  return ((Math.atan2(y, x) * 180) / Math.PI + 360) % 360;
}

export const COMPASS = ['N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW'];
export const compass = (deg) => COMPASS[Math.round(deg / 45) % 8];

/* -- the overlay tiles --------------------------------------------------- */

/** Whole days from date a to date b (both YYYY-MM-DD). */
export const daysBetween = (a, b) => Math.round((Date.parse(b + 'T00:00:00Z') - Date.parse(a + 'T00:00:00Z')) / 86400000);

/** The countdown words for an upcoming trip. */
export function startsWhen(range, today) {
  if (range.start <= today) return 'Underway now';
  const n = daysBetween(today, range.start);
  return n === 1 ? 'Starts tomorrow' : 'Starts in ' + n + ' days';
}

/** The upcoming-trips tile: the first `limit` trips not yet over, soonest
 *  first, as { rows: [{ slug, name, start, end, when }], more } (more: how
 *  many are left out). */
export function tripTiles(trips, today, limit = 5) {
  const up = upcomingTrips(trips, today);
  return {
    rows: up.slice(0, limit).map(({ trip, range }) => ({
      slug: trip.slug, name: trip.name || 'Untitled trip', start: range.start, end: range.end,
      when: startsWhen(range, today),
    })),
    more: Math.max(0, up.length - limit),
  };
}

/** The upcoming-flights tile, from GET /api/flightlog's flights: the next
 *  `limit` (the Flights tab's own rule for upcoming, in its order), as
 *  { rows: [{ key, label, origin, destination, date, time }], more }. The
 *  time is the departure on the origin's clock (live when tracked, else as
 *  booked); tzOf(code) gives an airport's zone. */
export function flightTiles(flights, today, limit = 4, tzOf = () => null) {
  const { upcoming } = splitFlights(flights || [], today);
  return {
    rows: upcoming.slice(0, limit).map((e) => {
      const t = rowTimes(e, tzOf);
      return { key: e.key, label: flightLabel(e), origin: e.origin || '', destination: e.destination || '',
        date: e.date || null, time: (t.dep && t.dep.time) || null };
    }),
    more: Math.max(0, upcoming.length - limit),
  };
}

/** Where today sits in a trip: { number, count, day } ("Day 3 of 14"), or
 *  null when today has no day of its own. */
export function tripDay(trip, today) {
  const days = trip.days || [];
  const i = days.findIndex((d) => d.date === today);
  return i < 0 ? null : { number: i + 1, count: days.length, day: days[i] };
}

/** The on-trip tile's lead-in for its stop (from nextStop), saying plainly
 *  when the stop is not today's. */
export function stopLead(trip, today, stop) {
  if (!stop) return null;
  if (!stop.laterDay) return 'Next stop';
  const d = tripDay(trip, today);
  if (!d) return 'Nothing planned for today. Next stop';
  if (!(d.day.entries || []).length) return 'Rest day, nothing planned today. Next stop';
  return 'Nothing more today. Next stop';
}

/** Google Maps directions to an entry (util.js directionsUrl: its
 *  coordinates, else its address; null with neither), starting from
 *  `here` ({ lat, lng }) when the position is known. */
export function directionsFrom(entry, here) {
  const url = directionsUrl(entry);
  if (!url) return null;
  return here ? url + '&origin=' + here.lat.toFixed(6) + ',' + here.lng.toFixed(6) : url;
}

export const fmtDist = (km) => (km < 1 ? Math.round(km * 1000) + ' m' : km.toFixed(1) + ' km · ' + (km * 0.621371).toFixed(1) + ' mi');

/** The on-trip tile's one location line. status: 'idle' (not asked),
 *  'asking', 'on', 'denied', 'unavailable' (no API, no fix, or an error);
 *  here: { lat, lng } when on; target: the stop's { lat, lng } or null. */
export function locationLine(status, here, target) {
  if (status === 'asking') return 'Finding your location…';
  if (status === 'denied') return 'Location is blocked for this site, so the map cannot show you. Everything else works without it.';
  if (status === 'unavailable') return 'Your location is not available on this device right now.';
  if (status !== 'on' || !here) return '';
  if (!target) return 'You are on the map.';
  return 'You are ' + fmtDist(distanceKm(here, target)) + ' ' + compass(bearingDeg(here, target)) + ' of the next stop.';
}
