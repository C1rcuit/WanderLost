/* Presence ("who's here") and live updates for the open trip (U2).
 *
 * While a trip is open: a heartbeat POST every 15 s reports what this tab
 * is looking at (the scroll-spy's section and day, see focusFrom), and its
 * answer, the current viewers, fills the cluster in the trip header. An
 * EventSource on /api/trips/<slug>/events brings `presence` (the viewer
 * list) and `changed` (a save landed: record_id, kind, who, when).
 *
 * On `changed` the trip is refetched (changes arriving together share one
 * fetch) and redrawn, and each record that really differs gets a short
 * "Grace changed this · just now" marker with the list's flash. A record
 * open in an editor here is left alone: its form gets a notice instead,
 * and the trip is refetched once that form closes. Markers are kept by
 * record id and re-applied after every redraw, so a repeated event or a
 * reconnect never doubles one. After a reconnect (the browser's own) the
 * trip is refetched once, for anything missed while the stream was down.
 *
 * All names and text reach the page through textContent. */

import { el, fill, $, PALETTE, inkOn, setDayOverrides } from './util.js';
import { state, api, loadMe, tpath, findItem, rerender } from './state.js';
import { flash } from './reveal.js';
import { HEARTBEAT_MS, MARK_MS, TRIP_KEY, focusFrom, initials, avatarColor, markerText, editorNotice,
  viewerTitle, sameViewers } from './livelogic.js';

const MAX_AVATARS = 5;
const COALESCE_MS = 250;   // changes arriving together share one refetch

let live = null; // { slug, source, timer, viewers, focus, sent, pending, stale, catchUp, fetchTimer, focusTimer, opened }
const markers = new Map(); // record key -> { text, until, fresh }

const meId = () => (state.me && state.me.user && state.me.user.id) || null;

/** Start presence and the event stream for a trip (a no-op when it is
 *  already running for that trip). */
export function startLive(slug) {
  if (live && live.slug === slug) return;
  stopLive();
  live = { slug, source: null, timer: null, viewers: [], focus: '', sent: null, pending: new Map(), stale: new Set(),
    catchUp: false, fetchTimer: null, focusTimer: null, opened: false };
  if (typeof EventSource === 'function') {
    const source = new EventSource('/api/trips/' + encodeURIComponent(slug) + '/events');
    source.addEventListener('presence', (e) => onPresence(e));
    source.addEventListener('changed', (e) => onChanged(e));
    source.addEventListener('open', () => {
      if (!live || live.source !== source) return;
      // Not the first open: the browser reconnected, and events may have
      // been missed meanwhile. One quiet refetch catches up.
      if (live.opened) { live.catchUp = true; scheduleRefetch(); }
      live.opened = true;
    });
    live.source = source;
  }
  heartbeat();
  live.timer = setInterval(heartbeat, HEARTBEAT_MS);
}

/** Leave the trip: close the stream, stop the heartbeat, forget the state.
 *  (The server lets this tab's lease expire on its own.) */
export function stopLive() {
  if (!live) return;
  if (live.source) live.source.close();
  clearInterval(live.timer);
  clearTimeout(live.fetchTimer);
  clearTimeout(live.focusTimer);
  live = null;
  markers.clear();
}

document.addEventListener('visibilitychange', () => {
  if (live && document.visibilityState === 'visible') heartbeat();
});

// -- presence -------------------------------------------------------------------

/** What this tab is looking at, from the marks the scroll-spy keeps (the
 *  section link with aria-current, the active day chip). */
function currentFocus() {
  const sec = document.querySelector('.section-nav .sec-link[aria-current]');
  const chip = document.querySelector('.day-strip .day-chip.active');
  return focusFrom(sec ? sec.dataset.sec : null, chip ? chip.dataset.day : null, state.trip ? state.trip.days : []);
}

/** Called after each scroll-spy pass: a new focus is sent a moment later
 *  (debounced), not only at the next heartbeat. */
export function noteFocus() {
  if (!live) return;
  const f = currentFocus();
  if (f === live.focus) return;
  live.focus = f;
  clearTimeout(live.focusTimer);
  live.focusTimer = setTimeout(heartbeat, 1200);
}

async function heartbeat() {
  if (!live) return;
  const mine = live;
  mine.focus = currentFocus();
  try {
    // fetch, not api(): a background beat must never send the page to the
    // sign-in screen (an open form would be lost); the next action will.
    const r = await fetch('/api' + tpath('/presence'), { method: 'POST', credentials: 'same-origin',
      headers: { 'X-Wanderlost': state.csrf || '1', 'Content-Type': 'application/json' },
      body: JSON.stringify({ focus: mine.focus }) });
    if (r.status === 403 && live === mine) {
      // A stale CSRF token (a sign-in in another tab): pick up the current
      // one for the next beat. Any other refusal just waits for the next.
      const err = await r.json().catch(() => ({}));
      if (err.code === 'csrf') loadMe().catch(() => {});
      return;
    }
    if (!r.ok || live !== mine) return;
    const data = await r.json();
    setViewers(data.viewers);
  } catch (e) { /* offline: the next beat tries again */ }
}

function onPresence(e) {
  let data;
  try { data = JSON.parse(e.data); } catch (err) { return; }
  setViewers(data.viewers);
}

function setViewers(viewers) {
  if (!live || !Array.isArray(viewers)) return;
  if (sameViewers(viewers, live.viewers)) { live.viewers = viewers; return; }
  live.viewers = viewers;
  const node = $('.presence');
  if (node) fillCluster(node);
}

/** The header's cluster of avatars (empty until the first answer). The
 *  trip view puts it in the hero; it is refilled in place as viewers change. */
export function presenceCluster() {
  const node = el('div', { class: 'presence', role: 'group', 'aria-label': 'Viewing this trip now' });
  fillCluster(node);
  return node;
}

function fillCluster(node) {
  const viewers = (live && live.viewers) || [];
  const me = meId();
  // Someone alone on the trip sees no cluster: it only matters with company.
  const shown = viewers.length > 1 ? viewers : [];
  node.hidden = !shown.length;
  const extra = shown.slice(MAX_AVATARS);
  fill(node,
    shown.slice(0, MAX_AVATARS).map((v) => {
      const title = viewerTitle(v, me, state.trip);
      const a = el('span', { class: 'avatar' + (v.user_id === me ? ' me' : ''), role: 'img', 'aria-label': title, title },
        initials(v.display_name));
      const colour = avatarColor(v.user_id, PALETTE);
      a.style.setProperty('--avatar', colour);
      a.style.color = inkOn(colour);
      return a;
    }),
    extra.length ? el('span', { class: 'avatar more', role: 'img', title: extra.map((v) => viewerTitle(v, me, state.trip)).join('\n'),
      'aria-label': extra.length + ' more: ' + extra.map((v) => v.display_name).join(', ') }, '+' + extra.length) : null);
}

// -- changes --------------------------------------------------------------------

const keyOf = (change) => change.record_id || TRIP_KEY;

function editorFor(key) {
  return [...document.querySelectorAll('.modal[data-editing]')].find((m) => m.dataset.editing === key) || null;
}

function onChanged(e) {
  if (!live) return;
  let change;
  try { change = JSON.parse(e.data); } catch (err) { return; }
  const key = keyOf(change);
  const editor = editorFor(key);
  if (editor) {
    // Never yank an open form: say so in it, refetch when it closes.
    const text = editorNotice(change, meId(), Date.now());
    let notice = editor.querySelector('.live-notice');
    if (!notice) {
      notice = el('p', { class: 'live-notice', role: 'status' });
      editor.querySelector('.modal-body').prepend(notice);
    }
    notice.textContent = text;
    live.stale.add(key);
    return;
  }
  live.pending.set(key, change);
  scheduleRefetch();
}

document.addEventListener('wl-editor-closed', (e) => {
  if (live && live.stale.delete(e.detail)) { live.catchUp = true; scheduleRefetch(); }
});

function scheduleRefetch() {
  if (!live) return;
  clearTimeout(live.fetchTimer);
  live.fetchTimer = setTimeout(refetch, COALESCE_MS);
}

/** A record's current content, to tell a real change from an echo of this
 *  tab's own save (already applied) or a repeated event. */
function snapshot(key) {
  const t = state.trip;
  if (!t) return null;
  if (key === TRIP_KEY) {
    return JSON.stringify([t.name, t.start_date, t.end_date, t.summary, t.notes, t.cover, t.home_currency]);
  }
  const found = findItem(key);
  return found ? JSON.stringify(found.obj) : null;
}

async function refetch() {
  if (!live) return;
  if (state.drag) { scheduleRefetch(); return; } // never redraw under a drag
  const mine = live;
  const batch = mine.pending;
  mine.pending = new Map();
  mine.catchUp = false;
  const before = new Map([...batch.keys()].map((k) => [k, snapshot(k)]));
  const whole = JSON.stringify(state.trip);
  let trip;
  try { trip = await api('GET', tpath('')); } catch (err) { return; }
  if (live !== mine || state.slug !== mine.slug) return;
  if (JSON.stringify(trip) === whole) return; // nothing new (our own save, or a repeat)
  state.trip = trip;
  setDayOverrides(trip.days);
  const now = Date.now();
  for (const [key, change] of batch) {
    if (change.kind === 'delete' || snapshot(key) === before.get(key)) continue;
    markers.set(key, { text: markerText(change, meId(), now), until: now + MARK_MS, fresh: true });
  }
  rerender(); // the trip view calls applyMarkers() at the end of its render
}

/** The node that shows a record in the list, if it is on screen. */
function nodeFor(key) {
  if (key === TRIP_KEY) return $('.trip-head .hero');
  for (const prefix of ['entry-', 'item-', 'todo-', 'day-']) {
    const n = document.getElementById(prefix + key);
    if (n) return n;
  }
  return null;
}

/** Put the live markers back on the freshly drawn list (and drop old ones).
 *  A marker flashes only the first time it is shown. */
export function applyMarkers() {
  const now = Date.now();
  for (const [key, m] of markers) {
    if (m.until <= now) { markers.delete(key); continue; }
    const node = nodeFor(key);
    if (!node) continue;
    const host = node.classList.contains('day') ? node.querySelector(':scope > .day-head') || node : node;
    host.classList.add('live-host');
    let mark = host.querySelector(':scope > .live-mark');
    if (!mark) {
      mark = el('span', { class: 'live-mark', role: 'status' });
      host.append(mark);
    }
    mark.textContent = m.text;
    const left = m.until - now;
    clearTimeout(m.timer);
    m.timer = setTimeout(() => { mark.remove(); host.classList.remove('live-host'); }, left);
    if (m.fresh) { m.fresh = false; flash(node); }
  }
}
