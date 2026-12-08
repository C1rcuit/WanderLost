/* The Flights tab, Claude's subtab (phase E2): every flight the app knows —
 * upcoming, or previous through a switch — with mileage, per-year
 * figures, planes and favourite destinations, and a Flighty-style detail
 * page per flight.
 *
 * A presentation layer only. Data comes from GET /api/flightlog (read
 * only, derived from the trips and the shared tracked-flight store). The
 * one refresh affordance calls the SAME endpoint the other subtab uses,
 * POST /api/flights/<id>/refresh, so a lookup is spent once and both
 * subtabs show its result. This file never talks to a flight provider.
 *
 * The main page is a globe (globe.js, as on Home) with the page drawn as
 * tiles over it: the flight list with an Upcoming / Previous switch, and
 * the figures. The globe draws every flight of the chosen set as a
 * great-circle line between its airports (coordinates from the server's
 * airport reference rows); the switch redraws it with that set only.
 * Tapping a row frames its route and highlights it; tapping a route picks
 * its row; tapping an airport names it. Each row's "Details" opens the
 * detail page, which keeps its own flat route map.
 *
 * On phones (sheet.js) the tiles sit in a bottom sheet over the globe, in
 * the Flighty pattern: collapsed, it shows the current flight as a card
 * (the picked one, else one in the air, else the next, else the latest);
 * open, the list and figures. Tapping a row there opens the flight inside
 * the sheet — status banner, departure and arrival with their times, gates
 * and baggage claim — drawn from the snapshot the list already carries,
 * so nothing more is fetched; its "Full details" link opens the page.
 *
 * "Add a flight" (in the Flights tile, and atop the phone sheet) tracks a
 * flight that is on no trip: POST /api/flights, which runs the shared
 * lookup when the date is inside the live window and otherwise keeps the
 * times typed here. Trip flights still arrive by themselves.
 *
 * "Export flights" downloads the flight history this account can see as a
 * ZIP (GET /api/flights/export); "Import flights" reads one back (POST
 * /api/flights/import): each record becomes the importer's own; one for a
 * flight they already have is reported as a duplicate, never replaced.
 *
 * Routes: #/flights (upcoming), #/flights/past (previous),
 *         #/flights/flight/<key> (detail); #/flights/claude/... also routes here. */

import { el, fill, $, toast, loadLeaflet } from './util.js';
import { state, api } from './state.js';
import { tile } from './home.js';
import { isDark } from './theme.js';
import { pickBasemap, readChoice, saveChoice } from './basemaps.js';
import {
  statusChip, fmtMinutes, fmtMiles, splitFlights, byYear, rowTimes, zonedParts, bookedParts,
  minutesBetween, delayText, flightLabel, isPast, EVENT_LABELS, eventSide, LATE,
  flightStatus, currentFlight, flightMinutes, sheetSide,
} from './flightsclaudelogic.js';
import { bottomSheet, isPhone } from './sheet.js';
import { modal, form, pickFiles } from './ui.js';

// Leaflet is the global L, loaded on demand (loadLeaflet() in util.js): read it
// when used, never captured at import, when it may not be there yet.
const CHOICE_KEY = 'wl-flights-basemap';
let detailMap = null;
let globe = null;   // the list page's globe (a globe.js handle) while it is shown
let sheet = null;   // the list page's phone sheet (a sheet.js handle)
let sheetTick = 0;  // the card's and banner's countdowns
// Bumped by every teardown (the router tears Flights down before any view):
// a list load or globe still in flight when the user moves on draws nothing.
let listSeq = 0;

export function teardownFlightsClaude() {
  listSeq++;
  if (detailMap) { detailMap.remove(); detailMap = null; }
  if (globe) { globe.remove(); globe = null; }
  if (sheet) { sheet.destroy(); sheet = null; }
  clearInterval(sheetTick); sheetTick = 0;
}

document.addEventListener('wl-theme', () => {
  if (globe && !readChoice(localStorage, CHOICE_KEY)) globe.setBasemap(pickBasemap(state.config, null, isDark()));
});

const isAdmin = () => !!(state.me && state.me.user && state.me.user.is_admin);
const BASE = '#/flights';

function tileUrl() {
  const c = state.config || {};
  if (c.basemaps && c.basemaps.streets) return c.basemaps.streets.url;
  return c.tile_url || 'https://tile.openstreetmap.org/{z}/{x}/{y}.png';
}

/* -- small pieces ------------------------------------------------------- */

function chip(e) {
  const c = statusChip(e);
  return c ? el('span', { class: 'cf-chip cf-' + c.tone }, c.label) : null;
}

const longDate = (d) => {
  if (!d) return 'Date not set';
  const t = new Date(d + 'T12:00:00Z');
  return isNaN(t) ? d : new Intl.DateTimeFormat('en-US', { weekday: 'short', month: 'short', day: 'numeric', year: 'numeric', timeZone: 'UTC' }).format(t);
};

function stat(label, value, sub, title) {
  return el('div', { class: 'stat', title: title || null },
    el('span', { class: 'stat-label' }, label),
    el('strong', { class: 'stat-value' }, value),
    sub ? el('span', { class: 'stat-sub' }, sub) : null);
}

const hours = (m) => (m >= 600 ? Math.round(m / 60).toLocaleString('en-US') + ' h' : fmtMinutes(m));

/* -- the main page: a globe with the list and the figures as tiles ------- */

/** Has this airport coordinates in the reference rows? */
const located = (ap, c) => !!(ap[c] && typeof ap[c].lat === 'number' && typeof ap[c].lng === 'number');
const onGlobe = (e, ap) => located(ap, e.origin) && located(ap, e.destination);

/** One row of the list: the row itself picks the flight (frames its route
 *  on the globe); "Details" opens its page. */
function flightRow(e, ap, picked) {
  const t = rowTimes(e, (c) => (ap[c] || {}).tz);
  const city = (c) => (ap[c] || {}).city || '';
  const times = t.dep && t.dep.time
    ? t.dep.time + ' → ' + ((t.arr && t.arr.time) || '—') + (t.shift ? (t.shift > 0 ? ' +' : ' ') + t.shift : '')
    : null;
  const mapped = onGlobe(e, ap);
  const pick = el('button', { type: 'button', class: 'cf-pick', 'aria-pressed': String(picked),
    title: mapped ? 'Show this route on the globe' : 'Not on the globe: an airport is not in the reference table' },
    el('span', { class: 'cf-row-date' },
      el('strong', {}, e.date ? e.date.slice(8, 10) : '—'),
      el('span', {}, e.date ? new Intl.DateTimeFormat('en-US', { month: 'short', timeZone: 'UTC' }).format(new Date(e.date + 'T12:00:00Z')) : '')),
    el('span', { class: 'cf-row-main' },
      el('span', { class: 'cf-row-route' },
        el('strong', {}, e.origin || '—'), el('span', { class: 'cf-plane', 'aria-hidden': 'true' }, '✈'),
        el('strong', {}, e.destination || '—'), chip(e)),
      el('span', { class: 'muted small' }, [city(e.origin), city(e.destination)].filter(Boolean).join(' to ')),
      el('span', { class: 'small' }, [flightLabel(e), longDate(e.date)].join(' · ')),
      el('span', { class: 'small muted' }, [times, e.minutes != null ? fmtMinutes(e.minutes) : null,
        e.miles != null ? fmtMiles(e.miles) : null, mapped ? null : 'not on the globe'].filter(Boolean).join(' · '))));
  const open = el('a', { class: 'cf-open small', href: BASE + '/flight/' + encodeURIComponent(e.key),
    'aria-label': 'Details: ' + flightLabel(e) + ', ' + (e.origin || '—') + ' to ' + (e.destination || '—') }, 'Details ›');
  return el('div', { class: 'cf-pick-row' + (picked ? ' selected' : ''), 'data-key': e.key }, pick, open);
}

function statsStrip(data) {
  const s = data.stats;
  const year = data.today.slice(0, 4);
  const y = s.years.find((r) => String(r.year) === year) || { flights: 0, miles: 0 };
  const unmeasured = s.unmeasured ? s.unmeasured + ' flight' + (s.unmeasured === 1 ? '' : 's') + ' unmeasured' : null;
  return el('section', { class: 'stats-strip', 'aria-label': 'Flight stats' },
    stat('Total distance', fmtMiles(s.miles) || '0 mi',
      [fmtMiles(s.miles_flown) + ' flown', unmeasured].filter(Boolean).join(' · '),
      'Great-circle miles over flown and upcoming flights (cancelled flights excluded).'
        + (s.unmeasured ? '\nUnmeasured (no coordinates for ' + s.unmeasured_airports.join(', ') + '): ' + s.unmeasured : '')),
    stat('Flights', String(s.flights), s.flown + ' flown · ' + s.upcoming + ' upcoming',
      s.cancelled ? s.cancelled + ' cancelled flight(s) not counted' : null),
    stat('This year', y.flights + ' flight' + (y.flights === 1 ? '' : 's'), fmtMiles(y.miles)),
    stat('Time in the air', s.timed ? hours(s.minutes) : '—', s.timed ? 'across ' + s.timed + ' flights with times' : 'no flight times yet'),
    stat('Airports', String(s.airports), s.longest ? 'Longest: ' + s.longest.origin + '–' + s.longest.destination + ' · ' + fmtMiles(s.longest.miles) : null));
}

/** The figures as tiles: totals, per year, top planes, favourite destinations. */
function figureTiles(data) {
  const s = data.stats;
  const years = s.years.length ? [el('table', { class: 'cf-table' },
    el('thead', {}, el('tr', {}, el('th', {}, 'Year'), el('th', {}, 'Flights'), el('th', {}, 'Miles'), el('th', {}, 'Destinations'))),
    el('tbody', {}, s.years.map((r) => el('tr', {},
      el('td', {}, String(r.year)), el('td', {}, String(r.flights)),
      el('td', { title: r.unmeasured ? r.unmeasured + ' unmeasured' : null }, Math.round(r.miles).toLocaleString('en-US') + (r.unmeasured ? '*' : '')),
      el('td', {}, String(r.destinations)))))),
  s.unmeasured ? el('p', { class: 'muted small' }, '* includes flights without airport coordinates ('
    + s.unmeasured_airports.join(', ') + '), left out of the miles.') : null]
    : el('p', { class: 'muted small' }, 'No dated flights yet.');
  const p = s.planes;
  const planes = p.types.length ? [
    el('ol', { class: 'cf-rank' }, p.types.map((t) => el('li', {},
      el('span', {}, t.name ? t.name + ' (' + t.type + ')' : t.type),
      el('span', { class: 'muted' }, ' × ' + t.count),
      t.tails.length ? el('div', { class: 'muted small' }, t.tails.slice(0, 4).map((x) => x.tail + (x.count > 1 ? ' ×' + x.count : '')).join(', ')) : null))),
    el('p', { class: 'muted small' }, 'Across ' + p.basis + ' of ' + p.of + ' flights with aircraft data (only live-tracked flights carry it).')]
    : el('p', { class: 'muted small' }, 'No aircraft data yet — it comes from live tracking, so older trip flights have none.');
  const dests = s.destinations.length ? el('ol', { class: 'cf-rank' }, s.destinations.map((d) => el('li', {},
    el('span', {}, (d.city ? d.city + ' · ' : '') + d.code), el('span', { class: 'muted' }, ' × ' + d.count))))
    : el('p', { class: 'muted small' }, 'No destinations yet.');
  return [
    tile('cf-totals', 'Your flying', '', statsStrip(data)),
    tile('cf-years', 'By year', '', years),
    tile('cf-planes', 'Top planes', '', planes),
    tile('cf-dests', 'Favorite destinations', '', dests),
  ];
}

/** Padding that keeps a framed route clear of the tiles: beside the column
 *  on wide screens, above the sheet on phones; never over half the map. */
function tilePadding(node) {
  const box = $('.home-tiles'), m = node.getBoundingClientRect();
  const half = (n, of) => Math.max(30, Math.min(n, of / 2));
  if (sheet && sheet.active()) return { top: 30, left: 30, right: 30, bottom: half(sheet.visible() + 16, m.height) };
  if (!box) return { top: 30, left: 30, right: 30, bottom: 30 };
  const b = box.getBoundingClientRect();
  return b.width < m.width * 0.6
    ? { left: half(b.right - m.left + 16, m.width), top: 30, right: 60, bottom: 30 }
    : { left: 30, top: half(b.bottom - m.top + 16, m.height), right: 60, bottom: 40 };
}

/* -- the phone sheet: the current flight's card and the in-sheet detail ---- */

const cityWords = (e, ap) => {
  const c = (code) => (ap[code] || {}).city || code || '—';
  return c(e.origin) + ' to ' + c(e.destination);
};
/** The airline's name when it is stored as one (not as a 2–3 letter code). */
const airlineName = (e) => (e.airline && !/^[A-Za-z0-9]{2,3}$/.test(e.airline) ? e.airline : '');

/** The collapsed sheet's summary: the flight, its route in words, both ends
 *  with their times, and where it stands. A tap opens it in the sheet. */
function flightCard(e, ap, today, onOpen) {
  const tzOf = (c) => (ap[c] || {}).tz;
  const t = rowTimes(e, tzOf);
  const st = flightStatus(e, Date.now(), tzOf, today);
  const end = (code, p, right) => el('span', { class: 'cf-card-end' + (right ? ' cf-right' : '') },
    el('strong', { class: 'cf-card-code' }, code || '—'),
    el('span', { class: 'cf-card-time' }, (p && p.time) || '—'));
  const card = el('button', { type: 'button', class: 'cf-card', 'data-key': e.key,
    'aria-label': flightLabel(e) + ', ' + cityWords(e, ap) + ', ' + st.label + '. Open in the sheet.' },
    el('span', { class: 'cf-card-top' },
      el('strong', { class: 'cf-card-ident' }, flightLabel(e)),
      el('span', { class: 'muted small cf-card-when' }, [airlineName(e), longDate(e.date)].filter(Boolean).join(' · ')),
      el('span', { class: 'cf-card-tag cf-' + st.tone }, st.tag)),
    el('span', { class: 'cf-card-words' }, cityWords(e, ap)),
    el('span', { class: 'cf-card-ends' }, end(e.origin, t.dep),
      el('span', { class: 'cf-card-mid', 'aria-hidden': 'true' }, el('span', { class: 'cf-card-line' }), '✈', el('span', { class: 'cf-card-line' })),
      end(e.destination, t.arr ? Object.assign({}, t.arr, { time: t.arr.time && t.shift ? t.arr.time + (t.shift > 0 ? ' +' : ' ') + t.shift : t.arr.time }) : null, true)),
    el('span', { class: 'cf-card-status cf-' + st.tone }, st.label));
  card.addEventListener('click', () => onOpen(e.key));
  return card;
}

/** The banner atop the in-sheet detail: where the flight stands, its total
 *  time and distance. */
function sheetBanner(node, e, ap, today) {
  const tzOf = (c) => (ap[c] || {}).tz;
  const st = flightStatus(e, Date.now(), tzOf, today);
  const mins = flightMinutes(e, tzOf);
  node.className = 'cf-sx-banner cf-' + st.tone;
  return fill(node, el('strong', {}, st.label),
    el('span', { class: 'small' }, [mins != null ? fmtMinutes(mins) + ' total' : null, e.miles != null ? fmtMiles(e.miles) : null]
      .filter(Boolean).join(' · ')));
}

/** One end in the detail: airport, the big local time (the scheduled one
 *  struck through beside it when they differ), early/late, and chips for
 *  terminal, gate and (arriving) baggage claim. */
function sheetEnd(title, s) {
  return el('section', { class: 'cf-sx-side' },
    el('div', { class: 'cf-sx-side-head' }, el('span', { class: 'stat-label' }, title), el('strong', { class: 'cf-sx-code' }, s.code)),
    s.airport ? el('div', { class: 'muted small' }, s.airport) : null,
    s.time
      ? el('div', { class: 'cf-sx-time' }, el('strong', { class: 'cf-sx-big' }, s.time),
        s.struck ? el('s', { class: 'cf-sx-struck', title: 'Scheduled' }, s.struck) : null,
        s.note ? el('span', { class: 'cf-sx-note cf-' + s.tone }, s.note) : null)
      : el('div', { class: 'muted' }, 'Time not known yet'),
    el('div', { class: 'muted small' }, [s.label, s.date ? longDate(s.date) : null].filter(Boolean).join(' · ')),
    s.chips.length ? el('div', { class: 'cf-sx-chips' }, s.chips.map(([k, v]) =>
      el('span', { class: 'cf-sx-chip' }, el('span', { class: 'muted' }, k + ' '), el('strong', {}, v)))) : null);
}

/** The Flighty-style detail, inside the sheet. Returns its nodes and the
 *  banner (the countdown redraws it in place). */
function sheetDetail(e, ap, today, onBack) {
  const tzOf = (c) => (ap[c] || {}).tz;
  const mins = flightMinutes(e, tzOf);
  const banner = sheetBanner(el('div', {}), e, ap, today);
  const back = el('button', { type: 'button', class: 'cf-sx-back' }, '‹ Flights');
  back.addEventListener('click', onBack);
  return { banner, nodes: [
    back,
    el('div', { class: 'cf-sx-title' }, el('strong', { class: 'cf-sx-ident' }, flightLabel(e)),
      el('span', { class: 'muted small' }, [airlineName(e), longDate(e.date)].filter(Boolean).join(' · '))),
    el('div', { class: 'cf-sx-words' }, cityWords(e, ap)),
    banner,
    sheetEnd('Departure', sheetSide(e, 'dep', ap)),
    el('div', { class: 'cf-sx-divider', 'aria-hidden': 'true' },
      el('span', {}, [mins != null ? fmtMinutes(mins) : null, e.miles != null ? fmtMiles(e.miles) : null].filter(Boolean).join(' · ') || '✈')),
    sheetEnd('Arrival', sheetSide(e, 'arr', ap)),
    el('a', { class: 'cf-sx-more', href: BASE + '/flight/' + encodeURIComponent(e.key) }, 'Full details ›'),
  ] };
}

/* -- adding a flight by hand -------------------------------------------- */

/** The "Add a flight" dialog. `today` is the server's date; `done(which)`
 *  redraws the list on the set the new flight belongs to. */
function addFlightDialog(today, done) {
  const f = form([
    { key: 'flight', label: 'Flight (airline code and number)', placeholder: 'AA 123', autocapitalize: 'characters', maxlength: 12 },
    { key: 'date', label: 'Date (local departure)', type: 'date' },
    { key: 'origin', label: 'From (airport code, optional)', placeholder: 'ORD', autocapitalize: 'characters', maxlength: 3 },
    { key: 'destination', label: 'To (airport code, optional)', placeholder: 'LHR', autocapitalize: 'characters', maxlength: 3 },
    { key: 'dep_time', label: 'Departs (local time, optional)', type: 'time' },
    { key: 'arr_time', label: 'Arrives (local time, optional)', type: 'time' },
  ], { date: today });
  const body = el('div', {}, f.node,
    el('p', { class: 'muted small' }, 'Flights on a trip are added for you. Within about two days of departure, or ten days after, ',
      'live data fills in the route and times; otherwise the times you enter here are shown.'));
  modal('Add a flight', body, [
    { label: 'Cancel', onclick: () => true },
    { label: 'Add flight', class: 'primary', onclick: async () => {
      const v = (k) => f.inputs[k].value.trim();
      const payload = { flight: v('flight'), date: v('date'), origin: v('origin').toUpperCase(),
        destination: v('destination').toUpperCase(), dep_time: v('dep_time'), arr_time: v('arr_time') };
      if (!payload.flight || !payload.date) { toast('Enter the flight and its date.', true); return false; }
      let r;
      try { r = await api('POST', '/flights', payload); } catch (e) { toast(e.message, true); return false; }
      toast(r.already_tracked ? r.message : 'Flight added');
      done(r.flight.date < today ? 'past' : 'upcoming');
      return true;
    } },
  ]);
}

/* -- the flight history as a ZIP ------------------------------------------ */

let importingFlights = false;

/** Pick a flights export, upload it, report what it added; `done(which)` redraws. */
async function importFlights(button, done) {
  if (importingFlights) return;
  const [file] = await pickFiles('.zip,application/zip');
  if (!file) return;
  const limit = state.config && state.config.max_import;
  if (limit && file.size > limit) { toast(file.name + ' is larger than the import limit', true); return; }
  importingFlights = true;
  button.disabled = true;
  button.textContent = 'Importing…';
  try {
    const r = await api('POST', '/flights/import', file);
    const parts = [r.added + ' added', r.skipped + ' already here (duplicates, not imported)'];
    if (r.rejected) parts.push(r.rejected + ' rejected as invalid');
    const dups = (r.records || []).filter((x) => x.outcome === 'duplicate');
    if (dups.length) {
      parts.push('duplicates: ' + dups.slice(0, 5).map((x) => x.ident + ' ' + x.date).join(', ') +
        (dups.length > 5 ? ' and ' + (dups.length - 5) + ' more' : ''));
    }
    toast('Flights import: ' + parts.join(', '), r.rejected > 0);
    if (r.added) done();
  } catch (e) {
    toast('Import failed: ' + e.message, true);
  } finally {
    importingFlights = false;
    if (button.isConnected) { button.disabled = false; button.textContent = 'Import flights…'; }
  }
}

function portabilityRow(done) {
  const imp = el('button', { type: 'button', class: 'btn small',
    title: 'Add flights from a ZIP made by Export flights. A flight already here is never replaced.' }, 'Import flights…');
  imp.addEventListener('click', () => importFlights(imp, done));
  return el('div', { class: 'cf-port' },
    el('a', { class: 'btn small', href: '/api/flights/export', download: '',
      title: 'Download every flight you can see, with its tracked history, as one ZIP' }, 'Export flights'),
    imp);
}

function addFlightButton(today, done, cls) {
  return el('button', { type: 'button', class: 'btn small ' + cls, onclick: () => addFlightDialog(today, done) }, 'Add a flight');
}

async function showList(which) {
  const app = $('#app');
  const seq = listSeq;
  let data;
  try { data = await api('GET', '/flightlog'); } catch (e) {
    if (seq === listSeq) fill(app, el('div', { class: 'page-head' }, el('h1', {}, 'Flights')), el('p', { class: 'pad error' }, e.message));
    return;
  }
  if (seq !== listSeq) return; // the user has moved on
  const ap = data.airports || {};
  const sets = splitFlights(data.flights, data.today);   // { upcoming, past }
  const st = { which, key: null, open: null };   // open: the flight shown inside the phone sheet
  const label = (w) => (w === 'past' ? 'Previous' : 'Upcoming') + ' (' + sets[w].length + ')';
  const btns = {};
  for (const w of ['upcoming', 'past']) {
    btns[w] = el('button', { type: 'button', class: 'cf-seg-btn', 'aria-pressed': String(w === which) }, label(w));
    btns[w].addEventListener('click', () => setWhich(w));
  }
  const list = el('div', { class: 'cf-globe-list' });
  const note = el('p', { class: 'muted small cf-globe-note' });
  const mapNode = el('div', { id: 'cf-globe', class: 'home-map' });
  const peek = el('div', { class: 'wl-sheet-only cf-peek' });
  const detail = el('div', { class: 'wl-sheet-only cf-sx' });
  let banner = null;
  // After an add, draw the list again on the set the flight landed in.
  const reload = (w) => {
    if (seq !== listSeq) return;
    history.replaceState(null, '', w === 'past' ? BASE + '/past' : BASE);
    teardownFlightsClaude();
    showList(w);
  };
  const sheetHead = el('div', { class: 'wl-sheet-only cf-sheet-head' },
    el('strong', {}, 'Flights'), addFlightButton(data.today, reload, 'cf-add'));
  const tiles = el('div', { class: 'home-tiles' },
    tile('cf-flights', 'Flights', '',
      el('div', { class: 'cf-head-row' },
        el('div', { class: 'cf-seg', role: 'group', 'aria-label': 'Which flights' }, btns.upcoming, btns.past),
        addFlightButton(data.today, reload, 'cf-add cf-add-wide')),
      data.configured ? null : el('p', { class: 'muted small' },
        'Live status is off on this server, so gates, delays and aircraft are not shown. Booked times, miles and stats work without it.'),
      list, note, portabilityRow(() => reload(st.which))),
    figureTiles(data));

  function drawList() {
    const rows = sets[st.which];
    if (!rows.length) {
      const other = sets.past.length && st.which === 'upcoming';
      fill(list, st.which === 'past'
        ? el('p', { class: 'muted small' }, 'No previous flights yet.')
        : el('p', { class: 'muted small' }, other ? 'No upcoming flights.' : 'No upcoming flights. Flights on your trips appear here, or use Add a flight.'),
      other ? el('button', { type: 'button', class: 'btn small', onclick: () => setWhich('past') }, 'Show previous flights (' + sets.past.length + ')') : null);
    } else if (st.which === 'past') {
      fill(list, byYear(rows).map((g) => el('div', { class: 'cf-year-group' },
        el('h3', { class: 'cf-year' }, g.year), g.flights.map((e) => flightRow(e, ap, e.key === st.key)))));
    } else {
      fill(list, rows.map((e) => flightRow(e, ap, e.key === st.key)));
    }
    list.querySelectorAll('.cf-pick-row').forEach((row) => {
      // On a phone a row opens its flight in the sheet (and frames it).
      row.querySelector('.cf-pick').addEventListener('click', () => (isPhone() ? openFlight(row.dataset.key) : pick(row.dataset.key, true)));
    });
    const off = rows.filter((e) => !onGlobe(e, ap)).length;
    note.textContent = off ? off + ' flight' + (off === 1 ? ' is' : 's are') + ' not on the globe: an airport is not in the reference table.' : '';
    note.hidden = !off;
  }

  /** Pick a flight: highlight its row and its route; frame it when asked. */
  function pick(key, frame) {
    st.key = key;
    list.querySelectorAll('.cf-pick-row').forEach((row) => {
      const on = row.dataset.key === key;
      row.classList.toggle('selected', on);
      row.querySelector('.cf-pick').setAttribute('aria-pressed', String(on));
      if (on && !frame) row.scrollIntoView({ block: 'nearest' });
    });
    if (globe) globe.draw(frame ? key : null);
    if (st.open && st.open !== key && isPhone()) openFlight(key);
    else drawPeek();
  }

  const byKey = (key) => data.flights.find((x) => x.key === key) || null;

  /** The collapsed sheet's card: the picked flight, else the current one. */
  function drawPeek() {
    const e = (st.key && byKey(st.key)) || currentFlight(data.flights, data.today);
    fill(peek, e ? flightCard(e, ap, data.today, openFlight)
      : el('p', { class: 'muted small cf-peek-empty' }, 'No flights yet. Flights on your trips appear here, or use Add a flight.'));
    if (sheet) sheet.refresh();
  }

  /** Show one flight inside the sheet, framed on the globe. */
  function openFlight(key) {
    const e = byKey(key);
    if (!e || !sheet) return;
    st.open = key;
    const d = sheetDetail(e, ap, data.today, closeFlight);
    banner = d.banner;
    fill(detail, d.nodes);
    sheet.node.classList.add('is-detail');
    sheet.scroll.scrollTop = 0;
    if (sheet.rest === 'collapsed') sheet.go('mid'); else sheet.refresh();
    pick(key, true);
  }

  function closeFlight() {
    st.open = null; banner = null;
    sheet.node.classList.remove('is-detail');
    fill(detail);
    drawPeek();
    const row = st.key && list.querySelector('.cf-pick-row.selected');
    if (row) row.scrollIntoView({ block: 'nearest' });
  }

  function setWhich(w) {
    if (w === st.which) return;
    st.which = w; st.key = null;
    // Remember the choice in the address, so Back from a flight returns here.
    history.replaceState(null, '', w === 'past' ? BASE + '/past' : BASE);
    for (const k of ['upcoming', 'past']) btns[k].setAttribute('aria-pressed', String(k === w));
    drawList();
    drawPeek();
    if (globe) globe.draw(null, true);
  }

  $('#crumb').textContent = 'Flights';
  app.className = 'home-page';
  const page = el('div', { class: 'home cf-globe-page' }, mapNode);
  sheet = bottomSheet(page, {
    content: [sheetHead, peek, detail, tiles],
    // Collapsed, the sheet shows the card, or with a flight open its head
    // down to the status banner.
    peek: () => (st.open && banner ? banner.offsetTop + banner.offsetHeight : peek.offsetTop + peek.offsetHeight) + 6,
  });
  page.append(sheet.node);
  fill(app, page);
  drawList();
  drawPeek();
  sheet.start();
  // The countdowns ("Lands in 1h 20m") move on with the clock.
  sheetTick = setInterval(() => {
    if (seq !== listSeq) return;
    if (st.open && banner) { const e = byKey(st.open); if (e) sheetBanner(banner, e, ap, data.today); }
    else drawPeek();
  }, 30000);
  drawFlightGlobe(mapNode, data, sets, st, seq, (key) => pick(key, false));
}

/** The globe under the list: every flight of the chosen set as a great-circle
 *  line, its airports as dots. Leaves `globe` set with a draw(frameKey,
 *  reframe) that redraws for the current set and selection. */
function drawFlightGlobe(node, data, sets, st, seq, onPick) {
  const ap = data.airports || {};
  import('./globe.js').then((G) => {
    const view = G.logic.setView(sets[st.which], ap);
    return G.openGlobe(node, {
      config: state.config, mode: 'flights', view,
      basemap: pickBasemap(state.config, readChoice(localStorage, CHOICE_KEY), isDark()),
      onBasemap: (name) => saveChoice(localStorage, CHOICE_KEY, name),
    }).then((g) => {
      if (seq !== listSeq) { g.remove(); return; }
      const { map, lib } = g;
      const routes = () => G.logic.routeFeatures(sets[st.which], ap, st.which, st.key);
      const airports = () => G.logic.airportFeatures(sets[st.which], ap);
      const C = G.logic.ROUTE_COLORS;
      g.ready.then(() => {
        map.addSource('flight-routes', { type: 'geojson', data: routes() });
        map.addLayer({ id: 'flight-route-casing', type: 'line', source: 'flight-routes',
          layout: { 'line-cap': 'round', 'line-join': 'round' },
          paint: { 'line-color': '#ffffff', 'line-width': 5, 'line-opacity': 0.45 } });
        map.addLayer({ id: 'flight-routes', type: 'line', source: 'flight-routes',
          layout: { 'line-cap': 'round', 'line-join': 'round', 'line-sort-key': ['case', ['get', 'selected'], 1, 0] },
          paint: {
            'line-color': ['case', ['get', 'selected'], C.selected, ['get', 'color']],
            'line-width': ['case', ['get', 'selected'], 4, 2.5],
            'line-opacity': ['case', ['get', 'selected'], 1, 0.8],
          } });
        // A wide, invisible line over each route, so a finger can hit it.
        map.addLayer({ id: 'flight-routes-hit', type: 'line', source: 'flight-routes',
          paint: { 'line-color': '#000000', 'line-width': 16, 'line-opacity': 0 } });
        map.addSource('flight-airports', { type: 'geojson', data: airports() });
        map.addLayer({ id: 'flight-airports', type: 'circle', source: 'flight-airports',
          paint: { 'circle-radius': 4.5, 'circle-color': '#12233d', 'circle-stroke-width': 2, 'circle-stroke-color': '#ffffff' } });
      });
      const popup = (node2, at) => new lib.Popup({ offset: 10, maxWidth: '260px', className: 'globe-popup' })
        .setLngLat(at).setDOMContent(node2).addTo(map);
      map.on('click', 'flight-airports', (ev) => {
        const f = ev.features && ev.features[0];
        if (!f) return;
        const a = ap[f.properties.code] || {};
        popup(el('div', { class: 'popup' }, el('strong', {}, f.properties.code),
          a.city || a.name ? el('div', { class: 'muted small' }, [a.city, a.name].filter(Boolean).join(' · ')) : null),
        f.geometry.coordinates.slice());
      });
      map.on('click', 'flight-routes-hit', (ev) => {
        if (map.queryRenderedFeatures(ev.point, { layers: ['flight-airports'] }).length) return; // the airport answers
        const f = ev.features && ev.features[0];
        const e = f && sets[st.which].find((x) => x.key === f.properties.key);
        if (!e) return;
        onPick(e.key);
        popup(el('div', { class: 'popup' },
          el('strong', {}, (e.origin || '—') + ' → ' + (e.destination || '—')),
          el('div', { class: 'muted small' }, flightLabel(e) + ' · ' + longDate(e.date)),
          el('a', { href: BASE + '/flight/' + encodeURIComponent(e.key) }, 'Details →')),
        [ev.lngLat.lng, ev.lngLat.lat]);
      });
      G.pointerOver(map, ['flight-airports', 'flight-routes-hit']);
      globe = {
        setBasemap: g.setBasemap,
        remove: g.remove,
        /** Redraw the current set; frame one flight's route, or (reframe)
         *  turn to face the set. */
        draw(frameKey, reframe) {
          const r = map.getSource('flight-routes'), a = map.getSource('flight-airports');
          if (r) r.setData(routes());
          if (a) a.setData(airports());
          const e = frameKey && sets[st.which].find((x) => x.key === frameKey);
          let v = e ? G.logic.routeView(e, ap) : null;
          if (!e && reframe) {
            v = G.logic.setView(sets[st.which], ap);
            v.zoom = G.logic.fitZoom(node.clientWidth, node.clientHeight, v.zoom, v.center[1]);
          }
          if (v) map.easeTo({ center: v.center, zoom: v.zoom, padding: tilePadding(node), duration: G.motion(1500) });
        },
      };
    });
  }).catch(() => {
    if (seq !== listSeq) return;
    node.replaceChildren(el('p', { class: 'muted pad home-map-note' },
      'This browser cannot draw the globe (it needs WebGL 2). Every flight is in the list; its details page has a route map.'));
    node.className = 'home-map';
  });
}

/* -- the detail page ----------------------------------------------------- */

function timeLine(label, iso, tz, extra) {
  const p = zonedParts(iso, tz);
  if (!p) return null;
  return el('div', { class: 'cf-tl' }, el('span', { class: 'muted' }, label),
    el('strong', {}, p.time), el('span', { class: 'muted small' }, ' ' + longDate(p.date)), extra || null);
}

function sideBlock(title, e, side, ap) {
  const s = e.snapshot || {};
  const dep = side === 'dep';
  const code = dep ? e.origin : e.destination;
  const a = ap[code] || {};
  const k = dep ? 'departure' : 'arrival';
  const sched = s['scheduled_' + k], est = s['estimated_' + k], act = s['actual_' + k];
  const delay = minutesBetween(sched, act || est);
  const booked = bookedParts(dep ? e.depart_local : e.arrive_local);
  const facts = [];
  const add = (label, v) => { if (v) facts.push(el('div', { class: 'cf-fact' }, el('span', { class: 'muted small' }, label), el('strong', {}, String(v)))); };
  add('Terminal', s[k + '_terminal']);
  add('Gate', s[k + '_gate']);
  if (!dep) add('Baggage claim', s.baggage_claim);
  return el('div', { class: 'card cf-side' },
    el('div', { class: 'cf-side-head' }, el('span', { class: 'stat-label' }, title),
      delay != null && (act || est) ? el('span', { class: 'cf-delay ' + (delay >= LATE ? 'cf-warn' : 'cf-ok') }, delayText(delay)) : null),
    el('div', { class: 'cf-side-code' }, code || '—'),
    el('div', { class: 'muted small' }, [a.name, a.city].filter(Boolean).join(' · ') || (code ? 'Airport not in the reference table' : '')),
    timeLine('Scheduled', sched, a.tz),
    est && est !== sched && !act ? timeLine('Estimated', est, a.tz) : null,
    timeLine(dep ? 'Departed' : 'Arrived', act, a.tz),
    !sched && booked ? el('div', { class: 'cf-tl' }, el('span', { class: 'muted' }, 'Booked'),
      el('strong', {}, booked.time || '—'), el('span', { class: 'muted small' }, ' ' + longDate(booked.date))) : null,
    facts.length ? el('div', { class: 'cf-facts' }, facts)
      : el('p', { class: 'muted small' }, e.snapshot ? 'No gate information yet.' : 'Gate and terminal appear once the flight is tracked.'));
}

function liveNote(d) {
  const e = d.flight;
  if (e.snapshot) return null;
  let why;
  if (!e.ident) why = 'There is no flight number on the booking, so live status cannot be looked up.';
  else if (!d.configured) why = 'Live status is off on this server (no FlightAware key), so only the booking is shown.';
  else if (e.lookup_error) why = 'The last lookup said: ' + e.lookup_error;
  else if (e.date && e.date < d.today) why = 'This flight was never live-tracked; the details below are from the booking.';
  else why = 'Not checked yet. The flight-watch job checks flights more than two days out every six hours, and more often as departure nears.';
  return el('p', { class: 'cf-note' }, why);
}

function aircraftBlock(d, ap) {
  const s = d.flight.snapshot;
  if (!s) return null;
  const rows = [];
  if (s.aircraft_type || s.tail) {
    rows.push(el('div', { class: 'cf-fact' }, el('span', { class: 'muted small' }, 'Aircraft'),
      el('strong', {}, d.aircraft_name ? d.aircraft_name + ' (' + s.aircraft_type + ')' : (s.aircraft_type || 'Type unknown')),
      s.tail ? el('span', { class: 'muted small' }, ' · tail ' + s.tail) : null));
  }
  if (s.inbound_origin || s.inbound_ident) {
    const city = (ap[s.inbound_origin] || {}).city;
    rows.push(el('div', { class: 'cf-fact' }, el('span', { class: 'muted small' }, 'Where your plane is coming from'),
      el('strong', {}, (s.inbound_origin || '—') + (city ? ' · ' + city : '')),
      el('span', { class: 'muted small' }, (s.inbound_ident ? ' as ' + s.inbound_ident : '') + (s.inbound_status ? ' · ' + s.inbound_status : ''))));
  }
  if (s.codeshare_of) rows.push(el('div', { class: 'cf-fact' }, el('span', { class: 'muted small' }, 'Operated as'), el('strong', {}, s.codeshare_of)));
  if (!rows.length) rows.push(el('p', { class: 'muted small' }, 'No aircraft data in the latest status.'));
  return el('div', { class: 'card cf-panel' }, el('h3', {}, 'Aircraft'), rows);
}

function perfLines(p, noun) {
  if (!p.tracked) return [el('p', { class: 'muted' }, 'No tracking history yet.')];
  const basis = 'Based on the ' + p.tracked + ' time' + (p.tracked === 1 ? '' : 's') + ' we’ve tracked ' + noun
    + (p.completed !== p.tracked ? ' (' + p.completed + ' completed)' : '') + '.';
  const out = [];
  if (p.completed) {
    out.push(el('div', { class: 'cf-perf' },
      el('div', {}, el('strong', { class: 'cf-big' }, p.on_time_pct + '%'), el('span', { class: 'muted small' }, ' on time (' + p.on_time + ' of ' + p.completed + ' arrived under ' + p.late_threshold + ' min late)')),
      el('div', { class: 'small' }, 'Average arrival delay ' + delayText(p.avg_arrival_delay) + ' · worst ' + delayText(p.worst_arrival_delay))));
  } else {
    out.push(el('p', { class: 'muted' }, 'None completed yet, so there are no on-time figures.'));
  }
  if (p.median_departure_delay != null) out.push(el('div', { class: 'small' }, 'Typical departure: ' + delayText(p.median_departure_delay) + ' (median)'));
  if (p.cancelled || p.diverted) out.push(el('div', { class: 'small' }, [p.cancelled ? p.cancelled + ' cancelled' : '', p.diverted ? p.diverted + ' diverted' : ''].filter(Boolean).join(' · ')));
  out.push(el('p', { class: 'muted small' }, basis));
  return out;
}

function performanceBlock(d) {
  const { flight, route } = d.performance;
  const e = d.flight;
  return el('div', { class: 'card cf-panel' }, el('h3', {}, 'On-time performance'),
    perfLines(flight, 'this flight'),
    route.tracked > flight.tracked
      ? [el('h4', {}, e.origin + ' → ' + e.destination + ', any flight'), perfLines(route, 'this route')] : null,
    el('p', { class: 'muted small' }, 'From our own tracking only — the flight-data plan offers no historical performance, so nothing here is estimated.'));
}

function eventsBlock(d, ap) {
  if (!d.events.length) return null;
  const e = d.flight;
  const fmt = (field, v) => {
    if (v == null || v === '') return '—';
    const side = eventSide(field);
    if (side && /^\d{4}-\d{2}-\d{2}T/.test(v)) {
      const p = zonedParts(v, (ap[e[side]] || {}).tz);
      return p ? p.time + ' ' + p.date.slice(5) : v;
    }
    return String(v);
  };
  const rows = d.events.slice().reverse().slice(0, 40);
  return el('div', { class: 'card cf-panel' }, el('h3', {}, 'What changed'),
    el('ul', { class: 'cf-events' }, rows.map((ev) => el('li', {},
      el('span', { class: 'muted small' }, new Date(ev.at).toLocaleString() + ' '),
      el('strong', {}, (EVENT_LABELS[ev.field] || ev.field) + ': '),
      el('span', {}, fmt(ev.field, ev.from) + ' → ' + fmt(ev.field, ev.to))))));
}

function drawRouteMap(node, d) {
  teardownFlightsClaude();
  const L = window.L;
  if (!L || !d.path) return;
  detailMap = L.map(node, { worldCopyJump: true, zoomControl: false, attributionControl: true, scrollWheelZoom: false, preferCanvas: true });
  L.tileLayer(tileUrl(), { maxZoom: 19, attribution: '&copy; OpenStreetMap contributors' }).addTo(detailMap);
  L.polyline(d.path, { color: '#2f6fb0', weight: 3 }).addTo(detailMap);
  const ends = [d.path[0], d.path[d.path.length - 1]];
  [[ends[0], d.flight.origin], [ends[1], d.flight.destination]].forEach(([p, code]) => {
    L.circleMarker(p, { radius: 6, weight: 2, color: '#fff', fillColor: '#2f6fb0', fillOpacity: 1 })
      .bindTooltip(el('span', {}, String(code || '')), { permanent: true, direction: 'top', offset: [0, -6] }).addTo(detailMap);
  });
  detailMap.fitBounds(d.path, { padding: [28, 28] });
}

async function showDetail(body, key) {
  fill(body, el('p', { class: 'muted pad' }, 'Loading…'));
  let d;
  try { d = await api('GET', '/flightlog/' + encodeURIComponent(key)); } catch (e) {
    fill(body, el('p', {}, el('a', { href: BASE }, '← All flights')), el('p', { class: 'pad error' }, e.message));
    return;
  }
  const e = d.flight;
  const ap = d.airports;
  const back = el('a', { class: 'cf-back', href: isPast(e, d.today) ? BASE + '/past' : BASE },
    isPast(e, d.today) ? '← Previous flights' : '← Upcoming flights');
  const canRefresh = d.configured && e.tracked_id && isAdmin();
  const refresh = canRefresh ? el('button', { class: 'btn small', type: 'button', onclick: async (ev) => {
    ev.target.disabled = true;
    try {
      // The shared refresh path: one lookup, counted once, seen by both subtabs.
      const r = await api('POST', '/flights/' + encodeURIComponent(e.tracked_id) + '/refresh');
      toast(r.message || 'Refreshed');
    } catch (err) { toast(err.message, true); }
    showDetail(body, key);
  } }, 'Refresh') : null;
  const city = (c) => (ap[c] || {}).city || '';
  const mapNode = d.path ? el('div', { class: 'cf-map', id: 'cf-map' }) : null;
  fill(body,
    back,
    el('section', { class: 'cf-hero' },
      el('div', { class: 'cf-hero-top' },
        el('span', { class: 'cf-ident' }, flightLabel(e)),
        el('span', { class: 'muted' }, (e.airline && !/^[A-Za-z0-9]{2,3}$/.test(e.airline) ? e.airline + ' · ' : '') + longDate(e.date)),
        el('span', { class: 'spacer' }), chip(e), refresh),
      el('div', { class: 'cf-hero-route' },
        el('div', {}, el('div', { class: 'cf-code' }, e.origin || '—'), el('div', { class: 'muted small' }, city(e.origin))),
        el('div', { class: 'cf-hero-mid muted small' },
          el('div', {}, e.minutes != null ? fmtMinutes(e.minutes) : ''),
          el('div', { class: 'cf-line', 'aria-hidden': 'true' }, '✈'),
          el('div', {}, e.miles != null ? fmtMiles(e.miles) : 'distance unknown')),
        el('div', { class: 'cf-right' }, el('div', { class: 'cf-code' }, e.destination || '—'), el('div', { class: 'muted small' }, city(e.destination)))),
      e.last_checked ? el('div', { class: 'muted small' }, 'Last checked ' + new Date(e.last_checked).toLocaleString()
        + (e.checks ? ' · ' + e.checks + ' snapshot' + (e.checks === 1 ? '' : 's') + ' recorded' : '')) : null),
    liveNote(d),
    el('div', { class: 'cf-sides' }, sideBlock('Departure', e, 'dep', ap), sideBlock('Arrival', e, 'arr', ap)),
    mapNode,
    el('div', { class: 'cf-panels' }, aircraftBlock(d, ap), performanceBlock(d), eventsBlock(d, ap),
      e.trip ? el('div', { class: 'card cf-panel' }, el('h3', {}, 'Booking'),
        el('div', {}, el('a', { href: '#/trip/' + encodeURIComponent(e.trip.slug) }, e.trip.name + ' →')),
        e.also_on.map((t) => el('div', {}, el('a', { href: '#/trip/' + encodeURIComponent(t.slug) }, t.name + ' →'))),
        e.seat ? el('div', { class: 'small' }, 'Seat ' + e.seat) : null,
        bookedParts(e.depart_local) ? el('div', { class: 'small muted' }, 'Booked: departs ' + (bookedParts(e.depart_local).time || '—')
          + (bookedParts(e.arrive_local) ? ', arrives ' + (bookedParts(e.arrive_local).time || '—') : '') + ' (local times)') : null)
        : (e.manual ? el('div', { class: 'card cf-panel' }, el('h3', {}, 'Booking'), el('p', { class: 'muted' }, 'Added by hand — not on a trip.')) : null)));
  // Leaflet is fetched for this map only (perf pass, Dec 4)
  if (mapNode) loadLeaflet().then(() => { if (mapNode.isConnected) drawRouteMap(mapNode, d); }, () => {});
}

/* -- entry point --------------------------------------------------------- */

/** rest: '' | 'past' | 'flight/<encoded key>' */
export function showFlightsClaude(rest) {
  // a trip map left behind: map.js is loaded if one exists (it is not part of this view)
  if (state.map) import('./map.js').then((m) => m.teardownMap());
  teardownFlightsClaude();
  state.trip = null; state.slug = null;
  $('#crumb').textContent = 'Flights';
  document.title = 'Wanderlost — Flights';
  const app = $('#app');
  app.className = 'page';
  const m = /^flight\/(.+)$/.exec(rest || '');
  if (!m) {
    fill(app, el('p', { class: 'muted pad' }, 'Loading…'));
    showList(rest === 'past' ? 'past' : 'upcoming');
    return;
  }
  const body = el('div', { class: 'cf' });
  fill(app, el('div', { class: 'page-head' }, el('h1', {}, 'Flights')), body);
  showDetail(body, decodeURIComponent(m[1]));
}
