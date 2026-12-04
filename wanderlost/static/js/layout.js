/* Trip view layout on narrow screens; the mode is chosen in Settings.
 *
 * Narrow screens (max-width 900px, the same breakpoint as app.css) have two
 * modes, chosen per browser (localStorage, not trip data):
 *   split   the map in the top part, the itinerary scrolling below (as before);
 *   switch  the map OR the itinerary fills the area, with a Map / Itinerary
 *           toggle floating at the bottom (the default).
 * Wide screens keep the side-by-side layout with the divider; the mode does
 * not apply there.
 *
 * Moving between modes or panes keeps the map's centre and zoom, any open
 * popup, and the itinerary's reading position (the day or entry at the top
 * of the list comes back to the top). The layout itself is CSS: this module
 * only sets classes on .trip-layout and puts things back afterwards. */

import { $ } from './util.js';
import { state } from './state.js';
import { pointsListOpen } from './viewport.js';

const MODE_KEY = 'wl-mobile-mode';
const POINTS_KEY = 'wl-points-list';
export const narrow = window.matchMedia('(max-width: 900px)');

let pane = 'list';       // switch mode: which pane is showing ('list' | 'map')
let lastView = null;     // the map's centre/zoom when it was last visible
let listAnchor = null;   // the list's reading position while the map pane is up

export const mobileMode = () => (localStorage.getItem(MODE_KEY) === 'split' ? 'split' : 'switch');
export const pointsListOn = () => pointsListOpen(localStorage.getItem(POINTS_KEY));
export const currentPane = () => pane;
const switching = () => narrow.matches && mobileMode() === 'switch';

/** Set the layout classes on the trip layout (after it is built or redrawn). */
export function applyLayout() {
  const layout = $('.trip-layout');
  if (!layout) return;
  const mode = mobileMode();
  layout.classList.toggle('mode-switch', mode === 'switch');
  layout.classList.toggle('mode-split', mode === 'split');
  layout.classList.toggle('pane-map', pane === 'map');
  layout.classList.toggle('pane-list', pane !== 'map');
  const open = pointsListOn();
  layout.classList.toggle('no-points', !open);
  document.querySelectorAll('.points-close, .points-open').forEach((b) => b.setAttribute('aria-expanded', String(open)));
  document.querySelectorAll('.pane-toggle .seg').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.value === pane)));
}

function mapVisible() {
  const m = $('#map');
  return !!(state.map && m && m.offsetWidth > 0 && m.offsetHeight > 0);
}

/** Is the map laid out and wholly on screen (below the top bar)? */
export function mapInView() {
  if (!mapVisible()) return false;
  const r = $('#map').getBoundingClientRect();
  const tb = $('.topbar');
  const top = tb ? tb.getBoundingClientRect().bottom : 0;
  return r.top >= top - 1 && r.bottom <= window.innerHeight + 1;
}

/** Where the itinerary's visible part starts (px from the viewport top). */
function contentTop() {
  if (narrow.matches) {
    const mp = $('.map-pane');
    if (mobileMode() === 'split' && mp && mp.offsetHeight) return mp.getBoundingClientRect().bottom;
    const tb = $('.topbar');
    return tb ? tb.getBoundingClientRect().bottom : 0;
  }
  const it = $('.itinerary');
  return it ? it.getBoundingClientRect().top : 0;
}

/** The day or entry at the top of the reading area, and where it sits.
 *  `host` and `part` name the node again after a redraw replaces it (a day
 *  framed from its "Map" button redraws the list while the map is up). */
function readingAnchor() {
  const it = $('.itinerary');
  if (!it || !it.offsetHeight) return null;
  const top = contentTop();
  const nodes = it.querySelectorAll('.entry, .day-head, .block-head, .trip-head');
  for (const n of nodes) {
    const r = n.getBoundingClientRect();
    if (r.bottom > top + 1) {
      const host = n.id || (n.parentElement && n.parentElement.id) || '';
      return { node: n, host, part: n.id ? '' : n.classList[0], offset: r.top - top };
    }
  }
  return null;
}

/** The anchor's node now: itself, or its stand-in after a redraw. */
function anchorNode(a) {
  if (a.node.isConnected) return a.node;
  const it = $('.itinerary');
  if (!it) return null;
  const host = a.host ? document.getElementById(a.host) : it;
  if (!host) return null;
  return a.part ? [...host.children].find((c) => c.classList.contains(a.part)) || null : host;
}

function restoreAnchor(a) {
  if (!a) return;
  const node = anchorNode(a);
  if (!node || !node.offsetHeight) return;
  a.node = node;
  const delta = node.getBoundingClientRect().top - contentTop() - a.offset;
  if (narrow.matches) window.scrollBy(0, delta);
  else $('.itinerary').scrollTop += delta;
}

function captureView() {
  if (mapVisible()) {
    const c = state.map.getCenter();
    lastView = { center: [c.lat, c.lng], zoom: state.map.getZoom() };
  }
}

// map.js registers its framing function: a map first shown after being
// hidden (switch mode starts on the itinerary) frames the trip then.
let reframe = () => {};
export function onReframe(fn) { reframe = fn; }

/** Put the map back as it was. With a popup open (the selected entry),
 *  centre on its pin at the same zoom, so a smaller map still shows it
 *  (a pin that ends up outside the view would leave its popup off-screen). */
function restoreView(openId) {
  if (!state.map || !mapVisible()) return;
  state.map.invalidateSize({ pan: false });
  if (!state.framed) { reframe(); return; }
  const marker = openId && state.markerById[openId];
  if (marker && lastView) {
    state.map.setView(marker.getLatLng(), lastView.zoom, { animate: false });
    if (!marker.isPopupOpen()) marker.openPopup();
  } else if (lastView) state.map.setView(lastView.center, lastView.zoom, { animate: false });
}

/** Change the layout with everything put back afterwards. */
function relayout(change) {
  // From the map pane, the list's place is the one kept when it was hidden.
  const anchor = readingAnchor() || listAnchor;
  const openId = state.openEntry;
  captureView();
  change();
  applyLayout();
  restoreView(openId);
  restoreAnchor(anchor);
  // A second pass once the browser has settled sticky offsets and images.
  requestAnimationFrame(() => { restoreView(openId); if (pane !== 'map' || !switching()) restoreAnchor(anchor); });
}

export function setMobileMode(mode) {
  if (mode === mobileMode()) return;
  relayout(() => localStorage.setItem(MODE_KEY, mode === 'split' ? 'split' : 'switch'));
}

/** Open or collapse the pins-in-view sidebar (the arrow on its header, and
 *  the arrow left on the map's edge while it is collapsed). The choice is
 *  kept per browser and applies at every width. Focus moves to the other
 *  arrow, since the one pressed has just disappeared. */
export function setPointsList(on) {
  if (on === pointsListOn()) return;
  relayout(() => localStorage.setItem(POINTS_KEY, on ? '1' : '0'));
  const next = $(on ? '.points-close' : '.points-open');
  if (next) next.focus({ preventScroll: true });
}

/** Switch mode: show the map or the itinerary. A no-op elsewhere (both are
 *  on screen). Returns true when it changed what is showing.
 *  Coming back to the list puts its reading position back, now and again a
 *  frame later; { keepPlace: false } skips that, for a caller that scrolls
 *  the list somewhere itself ("Show in list"), which the delayed restore
 *  would otherwise undo. */
export function showPane(which, { keepPlace = true } = {}) {
  if (!switching() || which === pane) return false;
  if (which === 'map') {
    listAnchor = readingAnchor();
    pane = 'map';
    applyLayout();
    restoreView(state.openEntry);
    window.scrollTo(0, 0);
  } else {
    captureView();
    pane = 'list';
    applyLayout();
    const a = listAnchor;
    listAnchor = null;
    if (keepPlace) {
      restoreAnchor(a);
      requestAnimationFrame(() => restoreAnchor(a));
    }
  }
  return true;
}

// Crossing the breakpoint (a rotated phone, a resized window) re-applies the view.
narrow.addEventListener('change', () => { const id = state.openEntry; applyLayout(); requestAnimationFrame(() => restoreView(id)); });
