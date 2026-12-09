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
  TRAVELER_CAPS, CONFIRMATION_CAP, ticketRail, flightProgress, cardStatusInfo, flightPhaseStates, flightStatTiles,
} from './flightsclaudelogic.js';
import { bottomSheet, isPhone } from './sheet.js';
import { modal, form, pickFiles } from './ui.js';

// Leaflet is the global L, loaded on demand (loadLeaflet() in util.js): read it
// when used, never captured at import, when it may not be there yet.
const CHOICE_KEY = 'wl-flights-basemap';
let detailMap = null;
let globe = null;   // the list page's globe (a globe.js handle) while it is shown
let sheet = null;   // the list page's phone sheet (a sheet.js handle)
let detailSheet = null; // the detail view's mobile passenger sheet
let sheetTick = 0;  // the card's and banner's countdowns
let sheetCallbacks = {};
// Bumped by every teardown (the router tears Flights down before any view):
// a list load or globe still in flight when the user moves on draws nothing.
let listSeq = 0;

export function teardownFlightsClaude() {
  listSeq++;
  sheetCallbacks = {};
  if (detailMap) { detailMap.remove(); detailMap = null; }
  if (globe) { globe.remove(); globe = null; }
  if (sheet) { sheet.destroy(); sheet = null; }
  if (detailSheet) { detailSheet.destroy(); detailSheet = null; }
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

/* -- boarding-pass SVG route arc & passenger panel ------------------------ */

const SVG_NS = 'http://www.w3.org/2000/svg';

function svgEl(tag, attrs) {
  const n = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v != null && v !== false) n.setAttribute(k, String(v));
  }
  return n;
}

/** Slim SVG route arc, filled to `progress` (0..1), with a plane marker when
 *  en route or animated in the detail hero (`opts.large`). */
function routeArcSvg(progress, opts) {
  const large = !!(opts && opts.large);
  const w = large ? 320 : 180;
  const h = large ? 66 : 32;
  const x0 = 10, y0 = h - 8;
  const cx = w / 2, cy = large ? 6 : 3;
  const x1 = w - 10, y1 = h - 8;
  const p = Math.max(0, Math.min(1, progress || 0));
  const lerp = (a, b, t) => a + (b - a) * t;
  const svg = svgEl('svg', {
    class: 'cf-bp-arc-svg' + (large ? ' cf-bp-arc-large' : ''),
    viewBox: '0 0 ' + w + ' ' + h,
    'aria-hidden': 'true', focusable: 'false',
  });
  // Base dashed track
  svg.append(svgEl('path', {
    class: 'cf-arc-track',
    d: 'M ' + x0 + ' ' + y0 + ' Q ' + cx + ' ' + cy + ' ' + x1 + ' ' + y1,
  }));
  // Endpoint dots
  svg.append(svgEl('circle', { class: 'cf-arc-dot', cx: x0, cy: y0, r: large ? 3.5 : 2.5 }));
  svg.append(svgEl('circle', { class: 'cf-arc-dot' + (p >= 1 ? ' is-done' : ''), cx: x1, cy: y1, r: large ? 3.5 : 2.5 }));
  if (p > 0) {
    const q0x = lerp(x0, cx, p), q0y = lerp(y0, cy, p);
    const q1x = lerp(cx, x1, p), q1y = lerp(cy, y1, p);
    const bx = lerp(q0x, q1x, p), by = lerp(q0y, q1y, p);
    svg.append(svgEl('path', {
      class: 'cf-arc-fill' + (p < 1 ? ' is-live' : ' is-done'),
      d: 'M ' + x0 + ' ' + y0 + ' Q ' + q0x.toFixed(1) + ' ' + q0y.toFixed(1) + ' ' + bx.toFixed(1) + ' ' + by.toFixed(1),
    }));
    if (p < 1) {
      const ang = Math.atan2(q1y - q0y, q1x - q0x) * 180 / Math.PI;
      if (large) {
        svg.append(svgEl('circle', { class: 'cf-arc-pulse', cx: bx.toFixed(1), cy: by.toFixed(1), r: 8 }));
      }
      const g = svgEl('g', { transform: 'translate(' + bx.toFixed(1) + ',' + by.toFixed(1) + ') rotate(' + ang.toFixed(1) + ')' });
      g.append(svgEl('path', {
        class: 'cf-arc-plane',
        d: large ? 'M 7 0 L -4 -5 L -2 0 L -4 5 Z' : 'M 5 0 L -3 -3.5 L -1.5 0 L -3 3.5 Z',
      }));
      svg.append(g);
    }
  }
  return svg;
}

/** Save the full replacement travelers list (POST /api/flights/<id>/travelers). */
async function saveTravelers(e, nextList) {
  return api('POST', '/flights/' + encodeURIComponent(e.tracked_id) + '/travelers', nextList);
}

/** Save the flight's confirmation code (owner only; "" clears it). */
async function saveConfirmation(e, code) {
  return api('POST', '/flights/' + encodeURIComponent(e.tracked_id) + '/confirmation', { confirmation: code });
}

/** The decorative barcode: plain bars from barcodeBars(). Hidden from
 *  assistive tech; it encodes nothing and is not presented as scannable. */
function barcodeNode(bars) {
  return el('span', { class: 'cf-bc', 'aria-hidden': 'true' },
    bars.map((b) => el('span', { class: 'cf-bc-bar cf-bc-w' + b.w + ' cf-bc-g' + b.g })));
}

/** The confirmation row at a ticket's foot (only when the flight has a code). */
function codeRow(model) {
  if (!model.confirmation) return null;
  return el('div', { class: 'cf-tk-code' },
    barcodeNode(model.bars),
    el('span', { class: 'cf-tk-code-txt' },
      el('span', { class: 'cf-tk-lbl' }, 'Conf'),
      el('span', { class: 'cf-tk-code-val' }, model.confirmation)));
}

/** One labelled field of a ticket. */
const tkField = (label, value, cls) => el('div', { class: 'cf-tk-field' + (cls ? ' ' + cls : '') },
  el('span', { class: 'cf-tk-lbl' }, label), el('strong', { class: 'cf-tk-val' }, value));

/** The right-hand rail of a boarding-pass card: a strip of tear-off tickets,
 *  one per traveler (their seat, group and the flight's confirmation code),
 *  or one stub with the gate/terminal/aircraft facts when there are none.
 *  Inline editing of a traveler happens on their ticket; the owner adds
 *  travelers and edits the confirmation code from the rail header. All
 *  text goes through el() (text nodes). opts: { onChange, large }. */
function passRail(e, opts) {
  const onChange = opts && opts.onChange;
  const large = !!(opts && opts.large);
  const host = el('div', { class: 'cf-rail' + (large ? ' cf-rail-large' : '') });
  const meId = state.me && state.me.user ? state.me.user.id : null;
  let editIdx = null;
  let adding = false;
  let editingCode = false;

  const stop = (ev) => ev.stopPropagation();
  const changed = () => { render(); if (onChange) onChange(e); };

  function travelerForm(t, idx, travelers) {
    const nameIn = el('input', { type: 'text', class: 'cf-bp-in cf-bp-in-name', value: t.name || '',
      maxlength: TRAVELER_CAPS.name, placeholder: 'Name', 'aria-label': 'Traveler name', onclick: stop });
    const seatIn = el('input', { type: 'text', class: 'cf-bp-in cf-bp-in-seat', value: t.seat || '',
      maxlength: TRAVELER_CAPS.seat, placeholder: 'Seat', 'aria-label': 'Seat', onclick: stop });
    const grpIn = el('input', { type: 'text', class: 'cf-bp-in cf-bp-in-group', value: t.group || '',
      maxlength: TRAVELER_CAPS.group, placeholder: 'Group', 'aria-label': 'Boarding group', onclick: stop });
    const errNode = el('div', { class: 'cf-bp-err', hidden: true });
    const saveBtn = el('button', { type: 'button', class: 'cf-bp-btn cf-bp-save' }, 'Save');
    const cancelBtn = el('button', { type: 'button', class: 'cf-bp-btn', onclick: (ev) => {
      stop(ev); editIdx = null; render();
    } }, 'Cancel');
    const removeBtn = e.is_owner ? el('button', { type: 'button', class: 'cf-bp-btn cf-bp-del', onclick: async (ev) => {
      stop(ev);
      saveBtn.disabled = true; cancelBtn.disabled = true; removeBtn.disabled = true;
      const next = travelers.filter((_, j) => j !== idx);
      try {
        const r = await saveTravelers(e, next);
        e.travelers = r.travelers || next;
        editIdx = null;
        toast('Traveler removed');
        changed();
      } catch (err) {
        errNode.textContent = err.message || 'Could not remove traveler';
        errNode.hidden = false;
        toast(err.message || 'Could not remove traveler', true);
        saveBtn.disabled = false; cancelBtn.disabled = false; removeBtn.disabled = false;
      }
    } }, 'Remove') : null;
    saveBtn.addEventListener('click', async (ev) => {
      stop(ev);
      saveBtn.disabled = true; cancelBtn.disabled = true;
      if (removeBtn) removeBtn.disabled = true;
      errNode.hidden = true;
      const next = travelers.map((x, j) => (j === idx
        ? { user: x.user ?? null, name: nameIn.value.trim(), seat: seatIn.value.trim(), group: grpIn.value.trim() }
        : x));
      try {
        const r = await saveTravelers(e, next);
        e.travelers = r.travelers || next;
        editIdx = null;
        toast('Traveler saved');
        changed();
      } catch (err) {
        // Keep the old e.travelers values untouched and display the error.
        errNode.textContent = err.message || 'Could not save traveler';
        errNode.hidden = false;
        toast(err.message || 'Could not save traveler', true);
        saveBtn.disabled = false; cancelBtn.disabled = false;
        if (removeBtn) removeBtn.disabled = false;
      }
    });
    return el('div', { class: 'cf-bp-edit', onclick: stop },
      el('div', { class: 'cf-bp-edit-fields' }, nameIn, seatIn, grpIn),
      el('div', { class: 'cf-bp-edit-actions' }, saveBtn, cancelBtn, removeBtn),
      errNode);
  }

  function addForm(travelers) {
    const users = e.traveler_users || [];
    const userSel = users.length ? el('select', { class: 'cf-bp-in cf-bp-in-user', 'aria-label': 'Account', onclick: stop },
      el('option', { value: '' }, 'Unlinked traveler'),
      users.map((u) => el('option', { value: u.id }, u.name))) : null;
    const nameIn = el('input', { type: 'text', class: 'cf-bp-in cf-bp-in-name', value: '',
      maxlength: TRAVELER_CAPS.name, placeholder: 'Traveler name', 'aria-label': 'Traveler name', onclick: stop });
    if (userSel) {
      userSel.addEventListener('change', () => {
        const hit = users.find((u) => u.id === userSel.value);
        if (hit && !nameIn.value.trim()) nameIn.value = hit.name;
      });
    }
    const seatIn = el('input', { type: 'text', class: 'cf-bp-in cf-bp-in-seat', value: '',
      maxlength: TRAVELER_CAPS.seat, placeholder: 'Seat', 'aria-label': 'Seat', onclick: stop });
    const grpIn = el('input', { type: 'text', class: 'cf-bp-in cf-bp-in-group', value: '',
      maxlength: TRAVELER_CAPS.group, placeholder: 'Group', 'aria-label': 'Boarding group', onclick: stop });
    const errNode = el('div', { class: 'cf-bp-err', hidden: true });
    const addSave = el('button', { type: 'button', class: 'cf-bp-btn cf-bp-save' }, 'Add');
    const addCancel = el('button', { type: 'button', class: 'cf-bp-btn', onclick: (ev) => {
      stop(ev); adding = false; render();
    } }, 'Cancel');
    addSave.addEventListener('click', async (ev) => {
      stop(ev);
      addSave.disabled = true; addCancel.disabled = true;
      errNode.hidden = true;
      const entry = {
        user: userSel && userSel.value ? userSel.value : null,
        name: nameIn.value.trim(),
        seat: seatIn.value.trim(),
        group: grpIn.value.trim(),
      };
      const next = travelers.concat([entry]);
      try {
        const r = await saveTravelers(e, next);
        e.travelers = r.travelers || next;
        adding = false;
        toast('Traveler added');
        changed();
      } catch (err) {
        errNode.textContent = err.message || 'Could not add traveler';
        errNode.hidden = false;
        toast(err.message || 'Could not add traveler', true);
        addSave.disabled = false; addCancel.disabled = false;
      }
    });
    return el('div', { class: 'cf-bp-edit cf-bp-add-form', onclick: stop },
      userSel ? el('div', { class: 'cf-bp-edit-fields' }, userSel) : null,
      el('div', { class: 'cf-bp-edit-fields' }, nameIn, seatIn, grpIn),
      el('div', { class: 'cf-bp-edit-actions' }, addSave, addCancel),
      errNode);
  }

  function codeForm() {
    const codeIn = el('input', { type: 'text', class: 'cf-bp-in cf-bp-in-code', value: e.confirmation || '',
      maxlength: CONFIRMATION_CAP, placeholder: 'Confirmation', 'aria-label': 'Confirmation code',
      autocapitalize: 'characters', spellcheck: 'false', onclick: stop });
    const errNode = el('div', { class: 'cf-bp-err', hidden: true });
    const saveBtn = el('button', { type: 'button', class: 'cf-bp-btn cf-bp-save' }, 'Save');
    const cancelBtn = el('button', { type: 'button', class: 'cf-bp-btn', onclick: (ev) => {
      stop(ev); editingCode = false; render();
    } }, 'Cancel');
    saveBtn.addEventListener('click', async (ev) => {
      stop(ev);
      saveBtn.disabled = true; cancelBtn.disabled = true;
      errNode.hidden = true;
      try {
        const r = await saveConfirmation(e, codeIn.value.trim().toUpperCase());
        e.confirmation = r.confirmation || '';
        editingCode = false;
        toast(e.confirmation ? 'Confirmation code saved' : 'Confirmation code cleared');
        changed();
      } catch (err) {
        errNode.textContent = err.message || 'Could not save the confirmation code';
        errNode.hidden = false;
        toast(err.message || 'Could not save the confirmation code', true);
        saveBtn.disabled = false; cancelBtn.disabled = false;
      }
    });
    return el('div', { class: 'cf-bp-edit cf-rail-code-form', onclick: stop },
      el('div', { class: 'cf-bp-edit-fields' }, codeIn),
      el('div', { class: 'cf-bp-edit-actions' }, saveBtn, cancelBtn),
      errNode);
  }

  function ticket(model, t, travelers) {
    const code = codeRow(model);
    if (editIdx === t.idx) {
      return el('div', { class: 'cf-ticket is-editing' }, travelerForm(travelers[t.idx], t.idx, travelers));
    }
    return el('div', { class: 'cf-ticket' },
      el('div', { class: 'cf-tk-top' },
        el('span', { class: 'cf-tk-lbl' }, 'Passenger'),
        el('span', { class: 'cf-tk-flight' }, model.flight),
        t.editable ? el('button', {
          type: 'button', class: 'cf-bp-edit-btn',
          'aria-label': 'Edit ' + t.name,
          onclick: (ev) => { stop(ev); editIdx = t.idx; adding = false; editingCode = false; render(); },
        }, 'Edit') : null),
      el('div', { class: 'cf-tk-body' },
        el('div', { class: 'cf-tk-pax' },
          el('span', { class: 'cf-tk-av cf-av-' + t.colour, 'aria-hidden': 'true' }, t.initials),
          el('div', { class: 'cf-tk-who' },
            el('strong', { class: 'cf-tk-name' }, t.name),
            el('span', { class: 'cf-tk-group' },
              el('span', { class: 'cf-tk-lbl' }, 'Group'), ' ', t.group || '—'))),
        el('div', { class: 'cf-tk-seat' },
          el('span', { class: 'cf-tk-lbl' }, 'Seat'),
          el('strong', { class: 'cf-tk-seat-val' }, t.seat || '—'))),
      code);
  }

  function stubTicket(model) {
    const facts = model.stub || [];
    return el('div', { class: 'cf-ticket cf-ticket-stub' },
      el('div', { class: 'cf-tk-top' },
        el('span', { class: 'cf-tk-lbl' }, 'Flight'),
        el('span', { class: 'cf-tk-flight' }, model.flight)),
      facts.length
        ? el('div', { class: 'cf-tk-facts' }, facts.map(([k, v]) => tkField(k, String(v))))
        : el('div', { class: 'cf-bp-empty' },
            e.snapshot ? 'No gate or seat data yet.' : 'Gate, terminal and aircraft appear once live-tracked.'),
      codeRow(model));
  }

  function render() {
    const travelers = e.travelers || [];
    const model = ticketRail(e, meId);
    const canAdd = !!(e.is_owner && e.tracked_id);
    const head = el('div', { class: 'cf-rail-head' },
      el('span', { class: 'cf-rail-label' }, 'Boarding pass'),
      model.shared ? el('span', { class: 'cf-bp-shared' }, 'Shared trip') : null,
      el('span', { class: 'cf-rail-spacer' }),
      model.canEditCode && !editingCode ? el('button', {
        type: 'button', class: 'cf-bp-action cf-rail-code-btn',
        'aria-label': model.confirmation ? 'Edit confirmation code' : 'Add confirmation code',
        onclick: (ev) => { stop(ev); editingCode = true; adding = false; editIdx = null; render(); },
      }, model.confirmation ? 'Code' : '+ Code') : null,
      canAdd && !adding ? el('button', {
        type: 'button', class: 'cf-bp-action',
        onclick: (ev) => { stop(ev); adding = true; editIdx = null; editingCode = false; render(); },
      }, '+ Add traveler') : null);
    const tickets = model.tickets.length
      ? model.tickets.map((t) => ticket(model, t, travelers))
      : [stubTicket(model)];
    fill(host,
      head,
      editingCode && model.canEditCode ? codeForm() : null,
      adding && canAdd ? addForm(travelers) : null,
      el('div', { class: 'cf-rail-tickets' }, tickets),
      model.note ? el('p', { class: 'cf-rail-note' }, model.note) : null);
  }

  render();
  return host;
}

/** One dark-navy boarding-pass card in the single-column list: the pick
 *  button frames its route on the globe (or opens the sheet on phones);
 *  "Details ›" opens the in-place detail view; past the perforation sits
 *  the ticket rail (one ticket per traveler, inline editing when allowed). */
function flightRow(e, ap, picked, opts) {
  const tzOf = (c) => (ap[c] || {}).tz;
  const city = (c) => (ap[c] || {}).city || '';
  const t = rowTimes(e, tzOf);
  const dep = sheetSide(e, 'dep', ap);
  const arr = sheetSide(e, 'arr', ap);
  const st = cardStatusInfo(e, Date.now(), tzOf, opts && opts.today);
  const mins = flightMinutes(e, tzOf);
  const prog = flightProgress(e, Date.now(), tzOf);
  const mapped = onGlobe(e, ap);
  const openDetail = opts && opts.onOpenDetail;
  const onChange = opts && opts.onTravelersChange;

  const endBlock = (code, side, right, shift) => el('div', { class: 'cf-bp-end' + (right ? ' cf-right' : '') },
    el('div', { class: 'cf-bp-code' }, code || '—'),
    el('div', { class: 'cf-bp-city' }, city(code) || '—'),
    el('div', { class: 'cf-bp-time' },
      el('span', {}, (side.time || '—') + (right && shift ? (shift > 0 ? ' +' : ' ') + shift : '')),
      side.struck ? el('s', { class: 'cf-bp-struck', title: 'Scheduled' }, side.struck) : null));

  const pick = el('button', { type: 'button', class: 'cf-pick cf-bp-pick', 'aria-pressed': String(picked),
    title: mapped ? 'Show this route on the globe' : 'Not on the globe: an airport is not in the reference table' },
    el('div', { class: 'cf-bp-head' },
      el('div', { class: 'cf-bp-head-left' },
        el('strong', { class: 'cf-bp-ident' }, flightLabel(e)),
        el('span', { class: 'cf-bp-when' }, [airlineName(e), longDate(e.date)].filter(Boolean).join(' · '))),
      el('div', { class: 'cf-bp-head-right' },
        el('span', { class: 'cf-bp-pill cf-' + st.tone }, st.label))),
    el('div', { class: 'cf-bp-mid' },
      endBlock(e.origin, dep, false, 0),
      el('div', { class: 'cf-bp-arc-wrap' },
        routeArcSvg(prog, { large: false }),
        el('div', { class: 'cf-bp-arc-meta' },
          [mins != null ? fmtMinutes(mins) : null, e.miles != null ? fmtMiles(e.miles) : null, mapped ? null : 'unmapped']
            .filter(Boolean).join(' · '))),
      endBlock(e.destination, arr, true, t.shift)));

  const open = el('a', { class: 'cf-open cf-bp-open small', href: BASE + '/flight/' + encodeURIComponent(e.key),
    'aria-label': 'Details: ' + flightLabel(e) + ', ' + (e.origin || '—') + ' to ' + (e.destination || '—'),
    onclick: (ev) => { if (openDetail) { ev.preventDefault(); openDetail(e.key); } } }, 'Details ›');

  return el('article', { class: 'cf-pick-row cf-bp cf-bp-split' + (picked ? ' selected' : ''), 'data-key': e.key },
    el('div', { class: 'cf-bp-main' }, pick, open),
    passRail(e, { onChange }));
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

/** The collapsed sheet's summary: dark-navy boarding-pass card. A tap opens it in the sheet. */
function flightCard(e, ap, today, onOpen) {
  const tzOf = (c) => (ap[c] || {}).tz;
  const t = rowTimes(e, tzOf);
  const dep = sheetSide(e, 'dep', ap);
  const arr = sheetSide(e, 'arr', ap);
  const st = cardStatusInfo(e, Date.now(), tzOf, today);
  const prog = flightProgress(e, Date.now(), tzOf);
  const end = (code, side, right) => el('span', { class: 'cf-card-end' + (right ? ' cf-right' : '') },
    el('strong', { class: 'cf-card-code' }, code || '—'),
    el('span', { class: 'cf-card-time' },
      (side.time || '—') + (right && t.shift ? (t.shift > 0 ? ' +' : ' ') + t.shift : ''),
      side.struck ? el('s', { class: 'cf-bp-struck', title: 'Scheduled' }, side.struck) : null));
  const card = el('button', { type: 'button', class: 'cf-card cf-bp-card', 'data-key': e.key,
    'aria-label': flightLabel(e) + ', ' + cityWords(e, ap) + ', ' + st.label + '. Open in the sheet.' },
    el('span', { class: 'cf-card-top' },
      el('strong', { class: 'cf-card-ident' }, flightLabel(e)),
      el('span', { class: 'cf-card-when' }, [airlineName(e), longDate(e.date)].filter(Boolean).join(' · ')),
      e.shared_trip ? el('span', { class: 'cf-bp-shared' }, 'Shared trip') : null,
      el('span', { class: 'cf-card-tag cf-' + st.tone }, st.tag || st.label)),
    el('span', { class: 'cf-card-words' }, cityWords(e, ap)),
    el('span', { class: 'cf-card-ends' }, end(e.origin, dep),
      el('span', { class: 'cf-card-mid', 'aria-hidden': 'true' }, routeArcSvg(prog, { large: false })),
      end(e.destination, arr, true)));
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
  const paxCard = el('div', { class: 'cf-bp cf-sx-pax' },
    passRail(e, { onChange: (u) => { if (sheetCallbacks.onTravelersChange) sheetCallbacks.onTravelersChange(u); } }));
  const more = el('a', { class: 'cf-sx-more', href: BASE + '/flight/' + encodeURIComponent(e.key),
    onclick: (ev) => {
      if (sheetCallbacks.onOpenFull) { ev.preventDefault(); sheetCallbacks.onOpenFull(e.key); }
    } }, 'Full details ›');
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
    paxCard,
    more,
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

async function showList(which, initialKey) {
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
  if (initialKey) {
    const hit = data.flights.find((x) => x.key === initialKey);
    if (hit && isPast(hit, data.today)) which = 'past';
  }
  const st = { which, key: null, open: null, detail: null };   // open: sheet flight; detail: in-place detail flight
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
  const detailShell = el('div', { class: 'cf cf-detail-shell', hidden: true });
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

  function syncTravelers(updated) {
    const item = byKey(updated.key);
    if (item && item !== updated) {
      item.travelers = updated.travelers;
      item.confirmation = updated.confirmation;
    }
    drawList();
    drawPeek();
  }

  /** After a removal: drop the flight from the loaded data (in place, so the
   *  globe sees it), take its row out of the page and redraw what counts it.
   *  No reload. Stats tiles catch up on the next visit. */
  function removeFlight(key) {
    if (seq !== listSeq) return;
    for (const arr of [data.flights, sets.upcoming, sets.past]) {
      const i = arr.findIndex((x) => x.key === key);
      if (i >= 0) arr.splice(i, 1);
    }
    for (const k of ['upcoming', 'past']) btns[k].textContent = label(k);
    if (st.key === key) st.key = null;
    if (st.open === key && sheet) closeFlight();
    const row = list.querySelector('.cf-pick-row[data-key="' + CSS.escape(key) + '"]');
    if (row) {
      const group = row.closest('.cf-year-group');
      row.remove();
      if (group && !group.querySelector('.cf-pick-row')) group.remove();
    }
    if (!sets[st.which].length) drawList();   // the empty-set message
    drawPeek();
    if (globe) globe.draw(null);
  }

  function drawList() {
    const rows = sets[st.which];
    const rowOpts = {
      today: data.today,
      onOpenDetail: openDetailInPlace,
      onTravelersChange: syncTravelers,
    };
    if (!rows.length) {
      const other = sets.past.length && st.which === 'upcoming';
      fill(list, st.which === 'past'
        ? el('p', { class: 'muted small' }, 'No previous flights yet.')
        : el('p', { class: 'muted small' }, other ? 'No upcoming flights.' : 'No upcoming flights. Flights on your trips appear here, or use Add a flight.'),
      other ? el('button', { type: 'button', class: 'btn small', onclick: () => setWhich('past') }, 'Show previous flights (' + sets.past.length + ')') : null);
    } else if (st.which === 'past') {
      fill(list, byYear(rows).map((g) => el('div', { class: 'cf-year-group' },
        el('h3', { class: 'cf-year' }, g.year), g.flights.map((e) => flightRow(e, ap, e.key === st.key, rowOpts)))));
    } else {
      fill(list, rows.map((e) => flightRow(e, ap, e.key === st.key, rowOpts)));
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

  function closeDetailInPlace() {
    st.detail = null;
    if (detailMap) { detailMap.remove(); detailMap = null; }
    if (detailSheet) { detailSheet.destroy(); detailSheet = null; }
    detailShell.hidden = true;
    fill(detailShell);
    page.classList.remove('is-detail-open');
    history.replaceState(null, '', st.which === 'past' ? BASE + '/past' : BASE);
    drawList();
    drawPeek();
  }

  function openDetailInPlace(key) {
    st.detail = key;
    page.classList.add('is-detail-open');
    detailShell.hidden = false;
    history.replaceState(null, '', BASE + '/flight/' + encodeURIComponent(key));
    showDetail(detailShell, key, {
      seq,
      isStillOpen: () => seq === listSeq && st.detail === key,
      backLabel: st.which === 'past' ? '← Previous flights' : '← Upcoming flights',
      onBack: closeDetailInPlace,
      onTravelersChange: syncTravelers,
      onReload: () => openDetailInPlace(key),
      onRemoved: (k) => { closeDetailInPlace(); removeFlight(k); },
    });
  }

  sheetCallbacks = { onOpenFull: openDetailInPlace, onTravelersChange: syncTravelers };

  sheet = bottomSheet(page, {
    content: [sheetHead, peek, detail, tiles],
    // Collapsed, the sheet shows the card, or with a flight open its head
    // down to the status banner.
    peek: () => (st.open && banner ? banner.offsetTop + banner.offsetHeight : peek.offsetTop + peek.offsetHeight) + 6,
  });
  page.append(sheet.node, detailShell);
  fill(app, page);
  drawList();
  drawPeek();
  sheet.start();
  if (initialKey) openDetailInPlace(initialKey);
  // The countdowns ("Lands in 1h 20m") move on with the clock.
  sheetTick = setInterval(() => {
    if (seq !== listSeq) return;
    if (st.open && banner) { const e = byKey(st.open); if (e) sheetBanner(banner, e, ap, data.today); }
    else drawPeek();
  }, 30000);
  drawFlightGlobe(mapNode, data, sets, st, seq, (key) => pick(key, false), openDetailInPlace);
}

/** The globe under the list: every flight of the chosen set as a great-circle
 *  line, its airports as dots. Leaves `globe` set with a draw(frameKey,
 *  reframe) that redraws for the current set and selection. */
function drawFlightGlobe(node, data, sets, st, seq, onPick, onOpenDetail) {
  const ap = data.airports || {};
  import('./globe.js').then((G) => {
    const view = G.logic.setView(sets[st.which], ap);
    return G.openGlobe(node, {
      config: state.config, mode: 'flights', view,
      // Desktop: open centred in the map beside the list panel, not behind it
      // (tilePadding measures the panel, so it follows its breakpoints).
      // Phones keep today's frame: no opening padding.
      padding: () => (isPhone() ? null : tilePadding(node)),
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
          el('a', { href: BASE + '/flight/' + encodeURIComponent(e.key),
            onclick: (ev2) => { if (onOpenDetail) { ev2.preventDefault(); onOpenDetail(e.key); } } }, 'Details →')),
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
  if (detailMap) { detailMap.remove(); detailMap = null; }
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

function phaseTimelineBlock(e, ap) {
  const tzOf = (c) => (ap[c] || {}).tz;
  const phases = flightPhaseStates(e, Date.now(), tzOf);
  return el('section', { class: 'card cf-panel cf-timeline-card', 'aria-label': 'Flight phases' },
    el('h3', {}, 'Flight timeline'),
    el('ol', { class: 'cf-timeline' }, phases.map((ph) =>
      el('li', { class: 'cf-phase is-' + ph.state },
        el('span', { class: 'cf-phase-dot', 'aria-hidden': 'true' }),
        el('span', { class: 'cf-phase-label' }, ph.label),
        ph.detail ? el('span', { class: 'cf-phase-detail' }, ph.detail) : null))));
}

function statTilesBlock(e, ap, today) {
  const tzOf = (c) => (ap[c] || {}).tz;
  const tiles = flightStatTiles(e, Date.now(), tzOf, today);
  return el('section', { class: 'cf-stat-tiles', 'aria-label': 'Live flight stats' },
    tiles.map((t) => el('div', { class: 'cf-stat-tile' + (t.tone ? ' cf-tone-' + t.tone : '') },
      el('span', { class: 'cf-stat-lbl' }, t.label),
      el('strong', { class: 'cf-stat-val' }, t.value),
      t.sub ? el('span', { class: 'cf-stat-sub' }, t.sub) : null)));
}

function bookingCard(e) {
  if (e.trip) {
    return el('div', { class: 'card cf-panel' }, el('h3', {}, 'Booking'),
      el('div', {}, el('a', { href: '#/trip/' + encodeURIComponent(e.trip.slug) }, e.trip.name + ' →')),
      e.also_on.map((t) => el('div', {}, el('a', { href: '#/trip/' + encodeURIComponent(t.slug) }, t.name + ' →'))),
      e.seat ? el('div', { class: 'small' }, 'Seat ' + e.seat) : null,
      bookedParts(e.depart_local) ? el('div', { class: 'small muted' }, 'Booked: departs ' + (bookedParts(e.depart_local).time || '—')
        + (bookedParts(e.arrive_local) ? ', arrives ' + (bookedParts(e.arrive_local).time || '—') : '') + ' (local times)') : null);
  }
  if (e.manual) {
    return el('div', { class: 'card cf-panel' }, el('h3', {}, 'Booking'),
      el('p', { class: 'muted' }, 'Added by hand — not on a trip.'));
  }
  return null;
}

/** The one removal control, at the very bottom of the detail view (owner
 *  ruling, Dec 9: never on a list card). A flight the viewer may remove
 *  (server flag can_remove) gets the app's delete pattern: a danger button
 *  and confirm() first. A trip's flight the viewer owns carries remove_note
 *  (the text DELETE answers 409 with), shown in its place. Otherwise nothing. */
function removeBlock(e, o) {
  if (e.can_remove && e.tracked_id) {
    const btn = el('button', { type: 'button', class: 'btn small danger cf-detail-remove-btn',
      'aria-label': 'Remove ' + flightLabel(e), onclick: async () => {
        if (!confirm('Remove "' + flightLabel(e) + (e.date ? ', ' + longDate(e.date) : '') + '" from your flights?')) return;
        btn.disabled = true;
        try {
          await api('DELETE', '/flights/' + encodeURIComponent(e.tracked_id));
          toast('Flight removed');
          if (o.onRemoved) o.onRemoved(e.key); else location.hash = BASE;
        } catch (err) {
          toast(err.message || 'Could not remove the flight', true);
          btn.disabled = false;
        }
      } }, 'Remove flight…');
    return el('div', { class: 'cf-detail-remove' }, btn);
  }
  if (e.remove_note) return el('div', { class: 'cf-detail-remove' }, el('p', { class: 'muted small cf-detail-remove-note' }, e.remove_note));
  return null;
}

async function showDetail(body, key, opts) {
  const o = opts || {};
  if (detailMap) { detailMap.remove(); detailMap = null; }
  if (detailSheet) { detailSheet.destroy(); detailSheet = null; }
  fill(body, el('p', { class: 'muted pad' }, 'Loading…'));
  let d;
  try { d = await api('GET', '/flightlog/' + encodeURIComponent(key)); } catch (e) {
    if (o.isStillOpen && !o.isStillOpen()) return;
    const back = o.onBack
      ? el('button', { type: 'button', class: 'btn small cf-back', onclick: o.onBack }, '← All flights')
      : el('a', { class: 'cf-back', href: BASE }, '← All flights');
    fill(body, el('div', { class: 'cf-detail-wrap' }, back, el('p', { class: 'pad error' }, e.message)));
    return;
  }
  if (o.isStillOpen && !o.isStillOpen()) return;
  const e = d.flight;
  const ap = d.airports || {};
  const tzOf = (c) => (ap[c] || {}).tz;
  const city = (c) => (ap[c] || {}).city || '';
  const dep = sheetSide(e, 'dep', ap);
  const arr = sheetSide(e, 'arr', ap);
  const t = rowTimes(e, tzOf);
  const st = cardStatusInfo(e, Date.now(), tzOf, d.today);
  const prog = flightProgress(e, Date.now(), tzOf);
  const mins = flightMinutes(e, tzOf);

  const backLabel = o.backLabel || (isPast(e, d.today) ? '← Previous flights' : '← Upcoming flights');
  const back = o.onBack
    ? el('button', { type: 'button', class: 'btn small cf-back', onclick: o.onBack }, backLabel)
    : el('a', { class: 'cf-back', href: isPast(e, d.today) ? BASE + '/past' : BASE }, backLabel);

  const canRefresh = d.configured && e.tracked_id && isAdmin();
  const refresh = canRefresh ? el('button', { class: 'btn small', type: 'button', onclick: async (ev) => {
    ev.target.disabled = true;
    try {
      // The shared refresh path: one lookup, counted once, seen by both subtabs.
      const r = await api('POST', '/flights/' + encodeURIComponent(e.tracked_id) + '/refresh');
      toast(r.message || 'Refreshed');
    } catch (err) { toast(err.message, true); }
    if (o.onReload) o.onReload(); else showDetail(body, key, o);
  } }, 'Refresh') : null;

  const endHero = (code, side, right, shift) => el('div', { class: 'cf-bp-end' + (right ? ' cf-right' : '') },
    el('div', { class: 'cf-code cf-bp-hero-code' }, code || '—'),
    el('div', { class: 'cf-bp-city' }, city(code) || '—'),
    el('div', { class: 'cf-bp-time' },
      el('span', {}, (side.time || '—') + (right && shift ? (shift > 0 ? ' +' : ' ') + shift : '')),
      side.struck ? el('s', { class: 'cf-bp-struck', title: 'Scheduled' }, side.struck) : null));

  const hero = el('section', { class: 'cf-bp cf-bp-hero' },
    el('div', { class: 'cf-bp-head' },
      el('div', { class: 'cf-bp-head-left' },
        el('span', { class: 'cf-bp-ident' }, flightLabel(e)),
        el('span', { class: 'cf-bp-when' }, [airlineName(e), longDate(e.date)].filter(Boolean).join(' · '))),
      el('div', { class: 'cf-bp-head-right' },
        e.shared_trip ? el('span', { class: 'cf-bp-shared' }, 'Shared trip') : null,
        el('span', { class: 'cf-bp-pill cf-' + st.tone }, st.label))),
    el('div', { class: 'cf-bp-mid cf-bp-hero-mid' },
      endHero(e.origin, dep, false, 0),
      el('div', { class: 'cf-bp-arc-wrap' },
        routeArcSvg(prog, { large: true }),
        el('div', { class: 'cf-bp-arc-meta' },
          [mins != null ? fmtMinutes(mins) : null, e.miles != null ? fmtMiles(e.miles) : 'distance unknown']
            .filter(Boolean).join(' · '))),
      endHero(e.destination, arr, true, t.shift)),
    e.last_checked ? el('div', { class: 'cf-bp-checked' }, 'Last checked ' + new Date(e.last_checked).toLocaleString()
      + (e.checks ? ' · ' + e.checks + ' snapshot' + (e.checks === 1 ? '' : 's') + ' recorded' : '')) : null);

  const mapNode = d.path ? el('div', { class: 'cf-map', id: 'cf-map' }) : null;

  const paxPass = el('section', { class: 'cf-bp cf-detail-pax-card', 'aria-label': 'Boarding pass passengers' },
    el('div', { class: 'cf-bp-head cf-detail-pax-head' },
      el('div', { class: 'cf-bp-head-left' },
        el('strong', { class: 'cf-bp-ident' }, flightLabel(e)),
        el('span', { class: 'cf-bp-when' }, (e.origin || '—') + ' → ' + (e.destination || '—'))),
      el('span', { class: 'cf-bp-pill cf-' + st.tone }, st.label)),
    passRail(e, { onChange: o.onTravelersChange, large: true }));

  const leftCol = el('aside', { class: 'cf-detail-left' }, paxPass, bookingCard(e));
  const mainCol = el('div', { class: 'cf-detail-main' },
    hero,
    statTilesBlock(e, ap, d.today),
    phaseTimelineBlock(e, ap),
    liveNote(d),
    el('div', { class: 'cf-sides' }, sideBlock('Departure', e, 'dep', ap), sideBlock('Arrival', e, 'arr', ap)),
    mapNode,
    el('div', { class: 'cf-panels' }, aircraftBlock(d, ap), eventsBlock(d, ap)));

  const topbar = el('div', { class: 'cf-detail-bar' }, back, el('span', { class: 'spacer' }), refresh);
  const grid = el('div', { class: 'cf-detail-grid' }, mainCol);
  // Removal comes last, under both columns: the very bottom of the page.
  const wrap = el('div', { class: 'cf-detail-wrap' }, topbar, grid, removeBlock(e, o));

  detailSheet = bottomSheet(body, {
    content: [leftCol],
    peek: () => Math.min(200, (paxPass.offsetHeight || 120) + 12),
  });
  grid.prepend(detailSheet.node);
  fill(body, wrap);
  detailSheet.start();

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
  document.title = 'WanderLost — Flights';
  const app = $('#app');
  app.className = 'home-page';
  const m = /^flight\/(.+)$/.exec(rest || '');
  const which = rest === 'past' ? 'past' : 'upcoming';
  const initialKey = m ? decodeURIComponent(m[1]) : null;
  fill(app, el('p', { class: 'muted pad' }, 'Loading…'));
  showList(which, initialKey);
}
