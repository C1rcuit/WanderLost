/* Wanderlost web UI entry point. Native ES modules, no build step:
 *   util.js   DOM + formatting helpers       state.js  state, API client, writes
 *   ui.js     dialogs, forms, uploads        dnd.js    drag-and-drop reordering
 *   media.js  photos, gallery, documents     map.js    map, basemaps, pins, divider
 *   lists.js  checklist + budget             trips.js  trips list
 *   trip.js   trip view, ideas, editors      theme.js  settings: appearance + categories
 *   filters.js  map/list filters             places.js place search, duplicate check
 *   transfer.js trip ZIP export/import, full backup, calendar link
 *   search.js global search (top bar)      stats.js  trips-page stats strip
 *   sun.js    sunrise/sunset (NOAA)        pwa.js    service worker registration
 *   accounts.js  signed-in user, account + admin panels, trip sharing
 *   live.js   presence + live updates      livelogic.js its pure logic (tested)
 *   flightsclaude.js  the Flights tab (+ flightsclaudelogic.js)
 *   home.js   the Home tab: map + overlay tiles (+ homelogic.js, tested)
 *   basemaps.js  the basemap registry every map's switcher uses
 * boot.js is separate: a classic script in <head> that settles the theme
 * before first paint. */

import { $ } from './util.js';
import { state, api, loadMe } from './state.js';
import { showIdentity } from './accounts.js';
import { loadTheme, appearanceButton } from './theme.js';
import { stopLive } from './live.js';
import { setupSearch } from './search.js';
import { el, fill, loadLeaflet } from './util.js';
import { setupPrefetch } from './prefetch.js';

/* Each mode's module is imported when it is first opened (perf pass, Dec 4):
 * the start loads only the shell, and prefetch.js preloads a mode's modules
 * when a link to it is about to be followed. The trip view also needs
 * Leaflet, fetched alongside it. */
const ROUTES = {
  home: () => import('./home.js'),
  trips: () => import('./trips.js'),
  trip: () => Promise.all([import('./trip.js'), loadLeaflet()]).then(([m]) => m),
  flights: () => import('./flightsclaude.js'),
};
const loading = {};
const mods = {};
function load(name) {
  if (!loading[name]) {
    loading[name] = ROUTES[name]().then((m) => (mods[name] = m))
      .catch((e) => { delete loading[name]; throw e; });
  }
  return loading[name];
}
let routeSeq = 0;

/* The three modes of the app tabs. The last mode is remembered per
 * browser and restored when the app is opened without a hash. */
function setTab(mode) {
  document.querySelectorAll('.app-tabs a').forEach((a) => {
    const on = a.dataset.mode === mode;
    a.classList.toggle('active', on);
    if (on) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
  });
  try { localStorage.setItem('wl-mode', mode); } catch (e) { /* private mode: no memory */ }
}

async function route() {
  const seq = ++routeSeq;
  if (mods.home) mods.home.teardownHome();
  if (mods.flights) mods.flights.teardownFlightsClaude();
  const m = /^#\/trip\/([^/]+)/.exec(location.hash);
  if (!m) stopLive(); // leaving the trip: close its event stream and heartbeat
  let name, show;
  if (m) { name = 'trip'; setTab('trips'); show = (mod) => mod.showTrip(decodeURIComponent(m[1])); }
  else if (location.hash.startsWith('#/trips')) { name = 'trips'; setTab('trips'); show = (mod) => mod.showTrips(); }
  else if (location.hash.startsWith('#/flights')) {
    name = 'flights'; setTab('flights');
    const sub = location.hash.slice('#/flights'.length).replace(/^\/claude(?=\/|$)/, '').replace(/^\//, '');
    show = (mod) => mod.showFlightsClaude(sub);
  } else { name = 'home'; setTab('home'); show = (mod) => mod.showHome(); }
  let mod;
  try {
    mod = await load(name);
  } catch (e) {
    if (seq === routeSeq) {
      fill(document.getElementById('app'), el('p', { class: 'pad' }, 'This page could not be loaded. Check the connection, then ',
        el('a', { href: location.hash || '#/', onclick: (ev) => { ev.preventDefault(); route(); } }, 'try again'), '.'));
    }
    return;
  }
  if (seq !== routeSeq) return; // a later navigation won the race
  show(mod);
}

async function start() {
  $('#logout').before(appearanceButton());
  try {
    state.config = await api('GET', '/config');
  } catch (e) { state.config = {}; }
  try { await loadMe(); } catch (e) { state.me = null; }
  showIdentity();
  loadTheme();
  setupSearch();
  setupPrefetch();
  if (!location.hash) {
    let mode = null;
    try { mode = localStorage.getItem('wl-mode'); } catch (e) { /* no memory */ }
    if (mode === 'trips' || mode === 'flights') history.replaceState(null, '', '#/' + mode);
  }
  window.addEventListener('hashchange', route);
  route();
}

start();
