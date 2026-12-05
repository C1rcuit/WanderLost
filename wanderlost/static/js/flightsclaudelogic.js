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

/* -- the phone sheet's flight card and detail (flightsclaude.js) ------------
 * Everything here reads the flight entry as /api/flightlog lists it (with
 * its latest snapshot) and the airport rows; nothing is fetched. */

/** The UTC instant (ms) of a wall-clock time `local` ('YYYY-MM-DDTHH:MM')
 *  at an airport in zone `tz`; null when it cannot be read. Without a zone
 *  the viewer's own is used. */
export function zonedInstant(local, tz) {
  const m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(local || '');
  if (!m) return null;
  const wall = Date.UTC(+m[1], +m[2] - 1, +m[3], +m[4], +m[5]);
  if (!tz) return new Date(+m[1], +m[2] - 1, +m[3], +m[4], +m[5]).getTime();
  let fmt;
  try {
    fmt = new Intl.DateTimeFormat('en-US', { timeZone: tz, hourCycle: 'h23', year: 'numeric', month: '2-digit',
      day: '2-digit', hour: '2-digit', minute: '2-digit' });
  } catch (e) { return zonedInstant(local, null); }
  const offset = (ms) => {
    const p = {};
    for (const x of fmt.formatToParts(new Date(ms))) p[x.type] = x.value;
    return Date.UTC(+p.year, +p.month - 1, +p.day, +p.hour % 24, +p.minute) - ms;
  };
  // Twice: the first guess may sit across a clock change from the answer.
  let t = wall - offset(wall);
  t = wall - offset(t);
  return t;
}

/** A countdown in words: '45m', '3h 05m', '2 days'. */
export function fmtCountdown(m) {
  m = Math.max(0, Math.round(m));
  if (m >= 48 * 60) return Math.round(m / 1440) + ' days';
  return fmtMinutes(m);
}

/** The best known departure and arrival instants (ms): actual, else
 *  estimated, else scheduled from the snapshot, else as booked. */
export function bestTimes(e, tzOf) {
  const s = e.snapshot || {};
  const at = (iso) => { const t = iso ? Date.parse(iso) : NaN; return isNaN(t) ? null : t; };
  const dep = at(s.actual_departure) ?? at(s.estimated_departure) ?? at(s.scheduled_departure)
    ?? zonedInstant(e.depart_local, tzOf(e.origin));
  const arr = at(s.actual_arrival) ?? at(s.estimated_arrival) ?? at(s.scheduled_arrival)
    ?? zonedInstant(e.arrive_local, tzOf(e.destination));
  return { dep, arr };
}

/** Where a flight stands at `now` (ms), as the sheet's card and banner say it:
 *  { tag: short capitals for the card, label: the banner's words, tone:
 *  ok | live | warn | bad | plain }. */
export function flightStatus(e, now, tzOf, today) {
  const s = e.snapshot || {};
  const { dep, arr } = bestTimes(e, tzOf);
  const arrDelay = minutesBetween(s.scheduled_arrival, s.actual_arrival || s.estimated_arrival);
  const depDelay = minutesBetween(s.scheduled_departure, s.actual_departure || s.estimated_departure);
  const lateness = (m) => (m == null || Math.abs(m) < 1 ? 'on time' : m < 0 ? fmtMinutes(-m) + ' early' : fmtMinutes(m) + ' late');
  if (s.status === 'cancelled') return { tag: 'CANCELLED', label: 'Cancelled', tone: 'bad' };
  if (s.status === 'diverted') return { tag: 'DIVERTED', label: 'Diverted', tone: 'bad' };
  if (s.status === 'arrived') {
    return { tag: 'LANDED', label: 'Arrived ' + lateness(arrDelay), tone: arrDelay != null && arrDelay >= LATE ? 'warn' : 'ok' };
  }
  if (s.status === 'enroute' || (s.actual_departure && !s.actual_arrival)) {
    const left = arr != null ? (arr - now) / 60000 : null;
    const late = arrDelay != null && arrDelay >= LATE ? ' · ' + fmtMinutes(arrDelay) + ' late' : '';
    return { tag: 'IN AIR', label: (left == null ? 'In the air' : left > 0 ? 'Lands in ' + fmtCountdown(left) : 'Landing') + late,
      tone: late ? 'warn' : 'live' };
  }
  if (!e.snapshot && today && isPast(e, today)) return { tag: 'PAST', label: 'Past flight', tone: 'plain' };
  const until = dep != null ? (dep - now) / 60000 : null;
  const when = until == null ? (e.date ? 'Scheduled' : 'Date not set') : until > 0 ? 'Departs in ' + fmtCountdown(until) : 'Departing';
  if (depDelay != null && depDelay >= LATE) return { tag: 'DELAYED', label: 'Delayed ' + fmtMinutes(depDelay) + ' · ' + when, tone: 'warn' };
  return { tag: e.snapshot ? 'ON TIME' : 'SCHEDULED', label: when, tone: e.snapshot ? 'ok' : 'plain' };
}

/** The flight the collapsed sheet shows: one in the air, else the next
 *  upcoming, else the latest previous; null when there are none. */
export function currentFlight(list, today) {
  const up = list.find((e) => e.snapshot && e.snapshot.status === 'enroute');
  if (up) return up;
  const { upcoming, past } = splitFlights(list, today);
  return upcoming[0] || past[0] || null;
}

/** Total time (minutes) gate to gate by the best known times, else the
 *  booked length; null when neither is known. */
export function flightMinutes(e, tzOf) {
  const { dep, arr } = bestTimes(e, tzOf);
  if (dep != null && arr != null && arr > dep) return Math.round((arr - dep) / 60000);
  return e.minutes ?? null;
}

/** One end of the Flighty-style detail: side 'dep' | 'arr'.
 *  { code, airport, label, time, date, struck, note, tone, chips: [[name, value]] }
 *  time: the best known local time; struck: the scheduled time when the
 *  best differs from it; note: early/late in words. */
export function sheetSide(e, side, ap) {
  const dep = side === 'dep';
  const code = dep ? e.origin : e.destination;
  const a = (ap || {})[code] || {};
  const s = e.snapshot || {};
  const k = dep ? 'departure' : 'arrival';
  const sched = s['scheduled_' + k], est = s['estimated_' + k], act = s['actual_' + k];
  const best = act || est || sched;
  const out = { code: code || '—', airport: [a.name, a.city].filter(Boolean).join(' · '),
    label: '', time: null, date: null, struck: null, note: null, tone: null, chips: [] };
  if (best) {
    const p = zonedParts(best, a.tz), ps = zonedParts(sched, a.tz);
    out.time = p && p.time; out.date = p && p.date;
    out.label = act ? (dep ? 'Departed' : 'Arrived') : est && est !== sched ? 'Estimated' : 'Scheduled';
    if (ps && p && sched && best !== sched && ps.time !== p.time) out.struck = ps.time;
    const d = minutesBetween(sched, best);
    if (d != null && sched && best !== sched) {
      out.note = Math.abs(d) < 1 ? 'On time' : d < 0 ? fmtMinutes(-d) + ' early' : fmtMinutes(d) + ' late';
      out.tone = d >= LATE ? 'warn' : 'ok';
    }
  } else {
    const b = bookedParts(dep ? e.depart_local : e.arrive_local);
    if (b) { out.time = b.time; out.date = b.date; out.label = 'Booked'; }
  }
  const t = s[k + '_terminal'], g = s[k + '_gate'];
  if (t) out.chips.push(['Terminal', String(t)]);
  if (g) out.chips.push(['Gate', String(g)]);
  if (!dep && s.baggage_claim) out.chips.push(['Baggage', String(s.baggage_claim)]);
  return out;
}
