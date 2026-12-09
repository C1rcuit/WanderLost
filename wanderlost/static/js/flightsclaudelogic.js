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

/* -- boarding-pass cards, phase timeline, and detail stats ------------------ */

export const TRAVELER_CAPS = { name: 80, seat: 8, group: 16 };
/** The server's cap on a confirmation code (flights.CONFIRMATION_CAP). */
export const CONFIRMATION_CAP = 10;

/** May `userId` edit `traveler` on `entry`? */
export function canEditTraveler(entry, traveler, userId) {
  if (!entry || !entry.tracked_id || !userId) return false;
  if (entry.is_owner) return true;
  return !!(traveler && traveler.user && traveler.user === userId);
}

/* -- the ticket rail: one boarding-pass ticket per traveler ---------------- */

/** FNV-1a over a string: a small, stable hash (decoration only). */
function hash32(str) {
  let h = 0x811c9dc5;
  for (const ch of String(str || '')) {
    h ^= ch.codePointAt(0);
    h = Math.imul(h, 0x01000193) >>> 0;
  }
  return h >>> 0;
}

/** How many avatar colours site CSS defines (.cf-av-0 … .cf-av-7). */
export const AVATAR_COLOURS = 8;

/** A traveler's stable avatar colour index: by account, else by name. */
export function avatarColour(t) {
  const key = (t && (t.user || t.name)) || '';
  return hash32(key) % AVATAR_COLOURS;
}

/** Up to two initials from a name ("Ada King" -> "AK"); "?" when none. */
export function initials(name) {
  const words = String(name || '').trim().split(/\s+/).filter(Boolean);
  if (!words.length) return '?';
  const first = Array.from(words[0])[0] || '';
  const last = words.length > 1 ? Array.from(words[words.length - 1])[0] || '' : '';
  return (first + last).toUpperCase() || '?';
}

/** Decorative barcode bars for a confirmation code: [{ w, g }] with bar
 *  width w in 1..4 and the gap after it g in 1..3 (CSS units). Derived
 *  deterministically from the code; it encodes nothing and is not scannable.
 *  An empty code has no bars. */
export function barcodeBars(code) {
  const c = String(code || '').trim();
  if (!c) return [];
  const bars = [];
  let h = hash32(c);
  const n = 34;
  for (let i = 0; i < n; i++) {
    h = Math.imul(h ^ (h >>> 15), 0x2c1b3c6d) >>> 0;
    h = (h ^ hash32(c[i % c.length] + i)) >>> 0;
    bars.push({ w: 1 + (h % 4), g: 1 + ((h >>> 8) % 3) });
  }
  // Guard bars at both ends, as printed passes have.
  bars[0] = { w: 2, g: 1 }; bars[n - 1] = { w: 2, g: 1 };
  return bars;
}

/** Gate, terminal and aircraft facts for the stub a flight with no
 *  travelers shows: [[label, value], …]. */
export function stubFacts(e) {
  const s = (e && e.snapshot) || {};
  const out = [];
  if (s.departure_terminal) out.push(['Terminal', s.departure_terminal]);
  if (s.departure_gate) out.push(['Gate', s.departure_gate]);
  if (s.arrival_terminal) out.push(['Arr terminal', s.arrival_terminal]);
  if (s.arrival_gate) out.push(['Arr gate', s.arrival_gate]);
  if (s.baggage_claim) out.push(['Baggage', s.baggage_claim]);
  if (s.aircraft_type || s.tail) out.push(['Aircraft', [s.aircraft_type, s.tail].filter(Boolean).join(' · ')]);
  if (e && e.seat) out.push(['Seat', e.seat]);
  return out;
}

/** The shared-trip line under the tickets. */
export function sharedNote(count) {
  if (count === 2) return 'Both travelers’ seats — visible to everyone on the shared trip.';
  if (count === 1) return 'This traveler’s seat — visible to everyone on the shared trip.';
  return 'Every traveler’s seat — visible to everyone on the shared trip.';
}

/** May `userId` change the flight's confirmation code? (The server's rule:
 *  the flight's owner, on a tracked record.) */
export function canEditConfirmation(entry) {
  return !!(entry && entry.tracked_id && entry.is_owner);
}

/** Everything the right-hand rail draws, as plain data: the header, one
 *  ticket per traveler (or one stub when there are none), the flight-level
 *  confirmation code and its bars (repeated on every ticket; absent when
 *  there is no code), and the shared-trip note. */
export function ticketRail(e, userId) {
  const travelers = (e && e.travelers) || [];
  const code = typeof (e && e.confirmation) === 'string' ? e.confirmation.trim() : '';
  const flight = flightLabel(e || {});
  return {
    shared: !!(e && e.shared_trip),
    flight,
    confirmation: code || null,
    bars: barcodeBars(code),
    canEditCode: canEditConfirmation(e),
    note: e && e.shared_trip && travelers.length ? sharedNote(travelers.length) : null,
    tickets: travelers.map((t, idx) => ({
      idx,
      name: (t && t.name) || 'Traveler',
      initials: initials(t && t.name),
      colour: avatarColour(t),
      seat: (t && t.seat) || '',
      group: (t && t.group) || '',
      editable: canEditTraveler(e, t, userId),
    })),
    stub: travelers.length ? null : stubFacts(e),
  };
}

/** Flight progress 0..1 from snapshot/times at `now` (ms). */
export function flightProgress(e, now, tzOf) {
  const s = (e && e.snapshot) || {};
  if (s.status === 'cancelled' || s.status === 'diverted') return 0;
  if (s.status === 'arrived' || s.actual_arrival) return 1;
  if (s.status === 'enroute' || (s.actual_departure && !s.actual_arrival)) {
    if (typeof s.progress_percent === 'number' && !isNaN(s.progress_percent)) {
      return Math.max(0.04, Math.min(0.96, s.progress_percent / 100));
    }
    const { dep, arr } = bestTimes(e, tzOf || (() => null));
    if (dep != null && arr != null && arr > dep) {
      return Math.max(0.04, Math.min(0.96, (now - dep) / (arr - dep)));
    }
    return 0.5;
  }
  return 0;
}

/** Card status pill: Scheduled | Boarding | En route | Landed | Delayed | Cancelled | Diverted. */
export function cardStatusInfo(e, now, tzOf, today) {
  const s = (e && e.snapshot) || {};
  const tz = tzOf || (() => null);
  const { dep } = bestTimes(e, tz);
  const arrDelay = minutesBetween(s.scheduled_arrival, s.actual_arrival || s.estimated_arrival);
  const depDelay = minutesBetween(s.scheduled_departure, s.actual_departure || s.estimated_departure);
  if (s.status === 'cancelled') return { label: 'Cancelled', tone: 'bad' };
  if (s.status === 'diverted') return { label: 'Diverted', tone: 'bad' };
  if (s.status === 'arrived' || s.actual_arrival) {
    if (arrDelay != null && arrDelay >= LATE) return { label: 'Landed · ' + fmtMinutes(arrDelay) + ' late', tone: 'warn' };
    return { label: 'Landed', tone: 'ok' };
  }
  if (s.status === 'enroute' || (s.actual_departure && !s.actual_arrival)) {
    if (arrDelay != null && arrDelay >= LATE) return { label: 'En route · ' + fmtMinutes(arrDelay) + ' late', tone: 'warn' };
    return { label: 'En route', tone: 'live' };
  }
  if (depDelay != null && depDelay >= LATE) return { label: 'Delayed ' + fmtMinutes(depDelay), tone: 'warn' };
  if (!e.snapshot && today && isPast(e, today)) return { label: 'Past', tone: 'plain' };
  const until = dep != null ? (dep - now) / 60000 : null;
  if (until != null && until <= 45 && until >= -15 && e.snapshot) return { label: 'Boarding', tone: 'live' };
  return { label: 'Scheduled', tone: e.snapshot ? 'ok' : 'plain' };
}

/** Six-phase timeline: Scheduled -> Boarding -> Departed -> En route -> Landing -> Arrived. */
export function flightPhaseStates(e, now, tzOf) {
  const s = (e && e.snapshot) || {};
  const tz = tzOf || (() => null);
  const { dep, arr } = bestTimes(e, tz);
  const fmt = (iso, code) => { const p = zonedParts(iso, tz(code)); return p ? p.time : ''; };
  const schedDep = fmt(s.scheduled_departure, e.origin) || (bookedParts(e.depart_local) || {}).time || '';
  const actDep = fmt(s.actual_departure, e.origin);
  const estArr = fmt(s.actual_arrival || s.estimated_arrival || s.scheduled_arrival, e.destination)
    || (bookedParts(e.arrive_local) || {}).time || '';
  const gate = s.departure_gate ? 'Gate ' + s.departure_gate : '';
  const arrGate = s.arrival_gate ? 'Gate ' + s.arrival_gate : '';
  const names = ['Scheduled', 'Boarding', 'Departed', 'En route', 'Landing', 'Arrived'];
  let states, details;
  if (s.status === 'cancelled') {
    states = ['done', 'cancelled', 'cancelled', 'cancelled', 'cancelled', 'cancelled'];
    details = [schedDep, 'Cancelled', '', '', '', ''];
  } else if (s.status === 'arrived' || s.actual_arrival) {
    states = ['done', 'done', 'done', 'done', 'done', 'done'];
    details = [schedDep, gate, actDep, e.miles != null ? fmtMiles(e.miles) : '', arrGate, estArr];
  } else if (s.status === 'enroute' || (s.actual_departure && !s.actual_arrival)) {
    const left = arr != null ? (arr - now) / 60000 : null;
    const landing = left != null && left <= 30;
    states = ['done', 'done', 'done', landing ? 'done' : 'active', landing ? 'active' : 'pending', 'pending'];
    details = [schedDep, gate, actDep, left != null && left > 0 ? fmtCountdown(left) + ' left' : '', estArr, estArr];
  } else {
    const until = dep != null ? (dep - now) / 60000 : null;
    const boarding = until != null && until <= 45 && until >= -15 && !!e.snapshot;
    states = [boarding ? 'done' : 'active', boarding ? 'active' : 'pending', 'pending', 'pending', 'pending', 'pending'];
    details = [schedDep, gate, '', '', '', estArr];
  }
  return names.map((label, i) => ({ key: label.toLowerCase().replace(/\s+/g, '-'), label, state: states[i], detail: details[i] }));
}

/** Live-style stat tiles for the detail hero. */
export function flightStatTiles(e, now, tzOf, today) {
  const s = (e && e.snapshot) || {};
  const tz = tzOf || (() => null);
  const { dep, arr } = bestTimes(e, tz);
  const card = cardStatusInfo(e, now, tz, today);
  const st = flightStatus(e, now, tz, today);
  const mins = flightMinutes(e, tz);
  const out = [{
    key: 'status', label: 'Status', value: card.label,
    sub: st.label !== card.label ? st.label : '', tone: card.tone,
  }];
  if ((s.status === 'enroute' || (s.actual_departure && !s.actual_arrival)) && dep != null && arr != null) {
    const elapsed = Math.max(0, Math.round((now - dep) / 60000));
    const rem = Math.max(0, Math.round((arr - now) / 60000));
    const pct = Math.round(flightProgress(e, now, tz) * 100);
    out.push({
      key: 'elapsed', label: 'Elapsed / Remaining',
      value: fmtMinutes(elapsed) + ' / ' + (rem > 0 ? fmtMinutes(rem) : '0m'),
      sub: pct + '% complete', tone: card.tone,
    });
  } else if (dep != null && now < dep && s.status !== 'cancelled' && s.status !== 'arrived') {
    out.push({
      key: 'countdown', label: 'Departs in',
      value: fmtCountdown((dep - now) / 60000),
      sub: mins != null ? fmtMinutes(mins) + ' flight' : '', tone: null,
    });
  } else {
    out.push({
      key: 'duration', label: 'Flight time',
      value: mins != null ? fmtMinutes(mins) : '—',
      sub: e.miles != null ? fmtMiles(e.miles) : '', tone: null,
    });
  }
  out.push({
    key: 'distance', label: 'Distance',
    value: e.miles != null ? fmtMiles(e.miles) : '—',
    sub: [e.origin, e.destination].filter(Boolean).join(' → '), tone: null,
  });
  const pos = s.last_position || {};
  const alt = s.altitude ?? pos.altitude;
  const spd = s.groundspeed ?? s.speed ?? pos.groundspeed;
  if (alt != null || spd != null) {
    const parts = [];
    if (alt != null && !isNaN(Number(alt))) parts.push(Math.round(Number(alt)).toLocaleString('en-US') + ' ft');
    if (spd != null && !isNaN(Number(spd))) parts.push(Math.round(Number(spd)) + ' kt');
    if (parts.length) {
      out.push({ key: 'telemetry', label: 'Altitude / Speed', value: parts.join(' · '), sub: s.tail || '', tone: 'live' });
    }
  }
  return out;
}
