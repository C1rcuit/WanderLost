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
import { showTrips } from './trips.js';
import { showTrip } from './trip.js';
import { showHome, teardownHome } from './home.js';
import { showFlightsClaude, teardownFlightsClaude } from './flightsclaude.js';
import { stopLive } from './live.js';
import { setupSearch } from './search.js';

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

function route() {
  teardownHome();
  teardownFlightsClaude();
  const m = /^#\/trip\/([^/]+)/.exec(location.hash);
  if (!m) stopLive(); // leaving the trip: close its event stream and heartbeat
  if (m) { setTab('trips'); showTrip(decodeURIComponent(m[1])); }
  else if (location.hash.startsWith('#/trips')) { setTab('trips'); showTrips(); }
  else if (location.hash.startsWith('#/flights')) { setTab('flights'); showFlightsClaude(location.hash.slice('#/flights'.length).replace(/^\/claude(?=\/|$)/, '').replace(/^\//, '')); }
  else { setTab('home'); showHome(); }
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
  if (!location.hash) {
    let mode = null;
    try { mode = localStorage.getItem('wl-mode'); } catch (e) { /* no memory */ }
    if (mode === 'trips' || mode === 'flights') history.replaceState(null, '', '#/' + mode);
  }
  window.addEventListener('hashchange', route);
  route();
}

start();
