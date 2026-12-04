/* Pure logic for Claude's Flights subtab (flightsclaude.js): status chips,
 * delays, list splitting and time formatting. No DOM, no network — tested
 * under gjs (tests/test_flights_claude.py). */

export const LATE = 15; // minutes; arrivals under this count as on time

/** Minutes from `a` to `b` (ISO strings), or null when either is missing. */
export function minutesBetween(a, b) {
  if (!a || !b) return null;
  const x = Date.parse(a), y = Date.parse(b);
  if (isNaN(x) || isNaN(y)) return null;
  return Math.round((y - x) / 60000);
}

/** A delay in words: '+25 min', '8 min early', 'on time'. */
export function delayText(m) {
  if (m == null) return '';
  if (m >= 1) return '+' + fmtMinutes(m);
  if (m <= -1) return fmtMinutes(-m) + ' early';
  return 'on time';
}

/** The chip for a flight's latest snapshot, or null without one.
 *  tone: ok | live | warn | bad. */
export function statusChip(e) {
  const s = e && e.snapshot;
  if (!s) return null;
  const dep = minutesBetween(s.scheduled_departure, s.actual_departure || s.estimated_departure);
  const arr = minutesBetween(s.scheduled_arrival, s.actual_arrival || s.estimated_arrival);
  switch (s.status) {
    case 'cancelled': return { label: 'Cancelled', tone: 'bad' };
    case 'diverted': return { label: 'Diverted', tone: 'bad' };
    case 'arrived':
      if (arr != null && arr >= LATE) return { label: 'Landed ' + fmtMinutes(arr) + ' late', tone: 'warn' };
      return { label: arr != null && arr <= -5 ? 'Landed early' : 'Landed on time', tone: 'ok' };
    case 'enroute':
      if (arr != null && arr >= LATE) return { label: 'En route · ' + fmtMinutes(arr) + ' late', tone: 'warn' };
      return { label: 'En route', tone: 'live' };
    default:
      if (dep != null && dep >= LATE) return { label: 'Delayed ' + fmtMinutes(dep), tone: 'warn' };
      return { label: 'On time', tone: 'ok' };
  }
}

/** '7h 05m', '45m'. */
export function fmtMinutes(m) {
  if (m == null) return '';
  m = Math.abs(Math.round(m));
  const h = Math.floor(m / 60), r = m % 60;
  return h ? h + 'h ' + String(r).padStart(2, '0') + 'm' : r + 'm';
}

export const fmtMiles = (n) => (n == null ? '' : Math.round(n).toLocaleString('en-US') + ' mi');

/** Same rule as the server (flightlog.is_past): before today, or today and landed. */
export function isPast(e, today) {
  if (!e.date) return false;
  return e.date < today || (e.date === today && e.status === 'arrived');
}

/** { upcoming: ascending (undated last), past: descending } */
export function splitFlights(list, today) {
  const upcoming = [], past = [];
  for (const e of list) (isPast(e, today) ? past : upcoming).push(e);
  const key = (e) => (e.date || '9999-99-99') + ' ' + (e.depart_local || '') + ' ' + e.key;
  upcoming.sort((a, b) => key(a).localeCompare(key(b)));
  past.sort((a, b) => key(b).localeCompare(key(a)));
  return { upcoming, past };
}

/** Past flights grouped by year, newest first: [{ year, flights }]. */
export function byYear(list) {
  const out = [];
  for (const e of list) {
    const y = e.date ? e.date.slice(0, 4) : 'Undated';
    if (!out.length || out[out.length - 1].year !== y) out.push({ year: y, flights: [] });
    out[out.length - 1].flights.push(e);
  }
  return out;
}

/** A booked local time ('2030-06-01T14:00', already the airport's clock)
 *  -> { date: '2030-06-01', time: '2:00 PM' }; time null without a clock part. */
export function bookedParts(local) {
  if (!local || !/^\d{4}-\d{2}-\d{2}/.test(local)) return null;
  const date = local.slice(0, 10);
  const m = /T(\d{2}):(\d{2})/.exec(local);
  if (!m) return { date, time: null };
  const h = +m[1], mi = m[2];
  return { date, time: ((h + 11) % 12 + 1) + ':' + mi + ' ' + (h < 12 ? 'AM' : 'PM') };
}

/** An instant shown on an airport's clock: { date: 'YYYY-MM-DD', time: '2:00 PM' }.
 *  Without a zone it falls back to the viewer's own. */
export function zonedParts(iso, tz) {
  if (!iso) return null;
  const d = new Date(iso);
  if (isNaN(d)) return null;
  const opt = (o) => (tz ? Object.assign({ timeZone: tz }, o) : o);
  try {
    return {
      date: new Intl.DateTimeFormat('en-CA', opt({ year: 'numeric', month: '2-digit', day: '2-digit' })).format(d),
      time: new Intl.DateTimeFormat('en-US', opt({ hour: 'numeric', minute: '2-digit' })).format(d),
    };
  } catch (e) {
    return zonedParts(iso, null);
  }
}

/** Days between two YYYY-MM-DD dates (for the '+1' beside an arrival). */
export function dayShift(a, b) {
  if (!a || !b) return 0;
  return Math.round((Date.parse(b + 'T00:00:00Z') - Date.parse(a + 'T00:00:00Z')) / 86400000);
}

/** The departure and arrival times a row shows: live (estimated/actual, else
 *  scheduled) in each airport's zone when there is a snapshot, else the
 *  times as booked. */
export function rowTimes(e, tzOf) {
  const s = e.snapshot;
  let dep = null, arr = null, live = false;
  if (s && (s.scheduled_departure || s.estimated_departure)) {
    live = true;
    dep = zonedParts(s.actual_departure || s.estimated_departure || s.scheduled_departure, tzOf(e.origin));
    arr = zonedParts(s.actual_arrival || s.estimated_arrival || s.scheduled_arrival, tzOf(e.destination));
  } else {
    dep = bookedParts(e.depart_local);
    arr = bookedParts(e.arrive_local);
  }
  return { dep, arr, live, shift: dep && arr ? dayShift(dep.date, arr.date) : 0 };
}

/** 'AA 101' from the stored airline + number (the number may carry the code). */
export function flightLabel(e) {
  const num = String(e.flight_number || '').trim();
  const air = String(e.airline || '').trim();
  const coded = /^([A-Za-z]{2}|[A-Za-z]\d|\d[A-Za-z])\s*(\d+)$/.exec(num);
  if (coded) return (coded[1] + ' ' + coded[2]).toUpperCase();
  if (/^[A-Za-z0-9]{2,3}$/.test(air) && num) return air.toUpperCase() + ' ' + num;
  return [air, num].filter(Boolean).join(' ') || e.ident || 'Flight';
}

export const EVENT_LABELS = {
  status: 'Status', origin: 'Origin', destination: 'Destination',
  scheduled_departure: 'Scheduled departure', estimated_departure: 'Estimated departure', actual_departure: 'Departed',
  scheduled_arrival: 'Scheduled arrival', estimated_arrival: 'Estimated arrival', actual_arrival: 'Arrived',
  departure_terminal: 'Departure terminal', departure_gate: 'Departure gate',
  arrival_terminal: 'Arrival terminal', arrival_gate: 'Arrival gate', baggage_claim: 'Baggage claim',
  tail: 'Aircraft tail', aircraft_type: 'Aircraft type', codeshare_of: 'Operated as',
  inbound_ident: 'Inbound flight', inbound_origin: 'Inbound from', inbound_status: 'Inbound status',
};

/** Which airport's clock an event's times belong to. */
export const eventSide = (field) => (/departure/.test(field) ? 'origin' : /arrival/.test(field) ? 'destination' : null);
