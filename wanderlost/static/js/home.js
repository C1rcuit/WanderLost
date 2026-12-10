/* The Home tab: one large map, and the information as tiles drawn over it.
 *
 * The map is a globe (globe.js, MapLibre, loaded only here and on Flights)
 * gathering every trip's pinned stops (coloured per trip), under a basemap
 * switcher listing the shared registry (basemaps.js). A choice made here is
 * remembered in this browser (localStorage); without one the basemap
 * follows the theme, as the trip map does. The globe opens facing the
 * Atlantic and turns slowly while idle on a desktop (never under reduced
 * motion; the first touch stops it); on a trip it faces that trip instead,
 * and keeps still. Pins on the far side are hidden by the globe itself.
 * Without WebGL 2 the flat Leaflet map stands in, one world wide (no
 * wrapping). Both renderers sit behind one face (homeMap, below).
 *
 * The tiles: "On a trip" while today falls inside a trip (which day, the
 * next stop, directions, your location), the upcoming trips, the upcoming
 * flights, and the map's legend. On wide screens they stand in a column
 * along the left edge. On phones they sit in a bottom sheet over the map
 * (sheet.js, the Flighty pattern): a bar under it holds one entry per tile
 * and picks the current tile, which is what the collapsed sheet shows;
 * dragging the sheet up shows every tile in full, opened at the current
 * one. Each tile folds to its title; the fold is remembered.
 *
 * Location: asked for only when the user taps "Show my location" (the
 * on-trip tile) or the map's locate button — both share one watch. Where
 * the browser says permission was already granted, the watch starts with
 * Home (no prompt can appear). A refusal or a missing API is said once, in
 * one line, and nothing else changes. Leaving Home stops the watch. */

import { el, fill, fmtDate, fmtRange, hasCoords, $, PALETTE, svgIcon, toast, loadLeaflet } from './util.js';
import { state, api } from './state.js';
import { localToday } from './stats.js';
import { isDark } from './theme.js';
import { basemapList, pickBasemap, readChoice, saveChoice, tileLayer } from './basemaps.js';
import { bottomSheet } from './sheet.js';
import {
  currentTrip, nextStop, laterDayWhen, tripTiles, flightTiles, tripDay, stopLead, directionsFrom, locationLine,
} from './homelogic.js';

// Leaflet is the global L, loaded on demand (loadLeaflet() in util.js): read it
// when used, never captured at import, when it may not be there yet.
const CHOICE_KEY = 'wl-home-basemap';
const FOLD_KEY = 'wl-home-folded';

// The map, whichever renderer drew it (globeFace or flatFace): { setBasemap(name),
// ring(entry | null), you(here, accuracy), frame(here, entry), centre(here), inset() (globe only), remove() }.
let homeMap = null;
let pad = { tl: [30, 30], br: [30, 30] }; // map padding that keeps clear of the tiles
let now = null;         // the on-trip tile: { trip, today, stop, body, line, locBtn, dirLink }
let tick = 0;
let sheet = null;       // the phone sheet (sheet.js) holding the tiles
// The one geolocation watch. status: see locationLine() in homelogic.js.
const NO_GEO = () => ({ watch: null, status: 'idle', here: null, accuracy: 0, focus: null });
let geo = NO_GEO();
// Bumped by every teardown (the router tears Home down before any view):
// a Home load or position still in flight when the user moves on sees it
// change and draws nothing — no map, no geolocation watch over another view.
let homeSeq = 0;

function stopWatch() {
  if (geo.watch != null && navigator.geolocation) navigator.geolocation.clearWatch(geo.watch);
  geo.watch = null;
}

export function teardownHome() {
  homeSeq++;
  stopWatch();
  geo = NO_GEO();
  clearInterval(tick); tick = 0;
  now = null;
  if (sheet) { sheet.destroy(); sheet = null; }
  if (homeMap) { homeMap.remove(); homeMap = null; }
}

const tripColor = (i) => PALETTE[i % PALETTE.length];
// Browsers give no position to an insecure (plain http, not localhost) page.
const geoApi = () => !!(navigator.geolocation && window.isSecureContext !== false);

/* -- the tiles ------------------------------------------------------------ */

function folded() {
  try { return JSON.parse(localStorage.getItem(FOLD_KEY) || '[]'); } catch (e) { return []; }
}

function setFolded(id, on) {
  const set = new Set(folded());
  if (on) set.add(id); else set.delete(id);
  try { localStorage.setItem(FOLD_KEY, JSON.stringify([...set])); } catch (e) { /* no memory */ }
}

const CHEVRON = [['path', { d: 'm6 9 6 6 6-6' }]];

/** A tile: a titled card whose title folds it (the Flights globe's tiles
 *  use it too, so both pages fold alike). */
export function tile(id, title, cls, ...body) {
  const isFolded = folded().includes(id);
  const bodyNode = el('div', { class: 'home-tile-body', id: 'home-tile-' + id }, ...body);
  const toggle = el('button', { type: 'button', class: 'home-tile-toggle', 'aria-expanded': String(!isFolded),
    'aria-controls': 'home-tile-' + id }, el('span', { class: 'grow' }, title), svgIcon(CHEVRON, 'home-chev', 18));
  const node = el('section', { class: 'home-tile' + (cls ? ' ' + cls : '') + (isFolded ? ' folded' : ''), 'data-tile': id },
    el('h2', { class: 'home-tile-head' }, toggle), bodyNode);
  toggle.addEventListener('click', () => {
    const fold = !node.classList.contains('folded');
    node.classList.toggle('folded', fold);
    toggle.setAttribute('aria-expanded', String(!fold));
    setFolded(id, fold);
  });
  return node;
}

function tripsTile(trips, today) {
  const { rows, more } = tripTiles(trips, today);
  const list = rows.length
    ? el('div', { class: 'home-rows' }, rows.map((r) => el('a', { class: 'home-row', href: '#/trip/' + encodeURIComponent(r.slug) },
      el('span', { class: 'grow' }, el('strong', { class: 'home-row-title' }, r.name),
        el('span', { class: 'home-row-sub' }, el('span', { class: 'muted small' }, fmtRange(r.start, r.end)),
          el('span', { class: 'chip' }, r.when))))))
    : el('p', { class: 'muted small' }, 'Nothing on the calendar yet.');
  return tile('trips', 'Upcoming trips', '', list,
    el('a', { class: 'home-more small', href: '#/trips' }, more ? 'All trips (' + more + ' more) →' : 'All trips →'));
}

function flightsTile(data, today) {
  if (!data) {
    return tile('flights', 'Upcoming flights', '', el('p', { class: 'muted small' }, 'Flights could not be loaded.'),
      el('a', { class: 'home-more small', href: '#/flights' }, 'Flights →'));
  }
  const tz = (c) => ((data.airports || {})[c] || {}).tz;
  const { rows, more } = flightTiles(data.flights, data.today || today, 4, tz);
  const list = rows.length
    ? el('div', { class: 'home-rows' }, rows.map((r) => el('a', { class: 'home-row', href: '#/flights/flight/' + encodeURIComponent(r.key) },
      el('span', { class: 'grow' },
        el('strong', { class: 'home-row-title' }, (r.origin || '—') + ' → ' + (r.destination || '—')),
        el('span', { class: 'muted small' }, [r.label, r.date ? fmtDate(r.date) : 'Date not set', r.time].filter(Boolean).join(' · '))))))
    : el('p', { class: 'muted small' }, 'No upcoming flights.');
  return tile('flights', 'Upcoming flights', '', list,
    el('a', { class: 'home-more small', href: '#/flights' }, more ? 'All flights (' + more + ' more) →' : 'All flights →'));
}

function legendTile(trips) {
  const withPins = trips.map((t, i) => ({ t, i })).filter(({ t }) =>
    (t.days || []).some((d) => (d.entries || []).some(hasCoords)));
  const body = withPins.length
    ? el('div', { class: 'home-legend small' }, withPins.map(({ t, i }) => el('a', { class: 'home-legend-item', href: '#/trip/' + encodeURIComponent(t.slug) },
      el('span', { class: 'legend-dot', style: 'background:' + tripColor(i) }), t.name || 'Trip')))
    : el('p', { class: 'muted small' }, 'No pinned stops yet — add locations to a trip and they will gather here.');
  return tile('legend', 'On the map', '', body);
}

/* -- the on-trip tile ------------------------------------------------------ */

const hhmmNow = () => {
  const d = new Date();
  return String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0');
};

function nowTile(trip, today) {
  const body = el('div', { class: 'home-now' });
  now = { trip, today, stop: null, body, line: null, locBtn: null, dirLink: null };
  drawNow(nextStop(trip, today, hhmmNow()));
  return tile('now', 'On a trip', 'home-tile-now', body);
}

/** (Re)draw the on-trip tile's body around this stop (from nextStop). */
function drawNow(stop) {
  const { trip, today, body } = now;
  now.stop = stop;
  const d = tripDay(trip, today);
  now.line = el('p', { class: 'muted small home-loc', 'aria-live': 'polite' });
  now.locBtn = el('button', { type: 'button', class: 'btn small' }, 'Show my location');
  now.locBtn.addEventListener('click', () => startGeo('fit'));
  now.dirLink = stop ? el('a', { class: 'btn small primary', target: '_blank', rel: 'noopener noreferrer' }, 'Directions') : null;
  fill(body,
    el('p', { class: 'home-now-trip' }, el('strong', {}, trip.name || 'Trip')),
    el('p', { class: 'small' }, d
      ? 'Day ' + d.number + ' of ' + d.count + (d.day.title ? ' · ' + d.day.title : '') + ' · ' + fmtDate(today)
      : fmtDate(today)),
    stop
      ? el('p', { class: 'small' }, stopLead(trip, today, stop) + ': ', el('strong', {}, stop.entry.title || 'Untitled entry'),
          stop.laterDay ? ' — ' + laterDayWhen(stop.day, today, fmtDate, trip.days.indexOf(stop.day) + 1) : '',
          stop.entry.time ? ' at ' + stop.entry.time : '',
          stop.entry.address ? el('span', { class: 'muted' }, ' · ' + stop.entry.address) : null)
      : el('p', { class: 'muted small' }, 'Nothing left on the plan for this trip — the rest is yours.'),
    now.line,
    el('div', { class: 'home-actions' }, now.locBtn, now.dirLink,
      el('a', { class: 'btn small ghost', href: '#/trip/' + encodeURIComponent(trip.slug) }, 'Open the trip')));
  updateNow();
  drawNextRing();
}

/** Once a minute: redraw only when the next stop has moved on (a redraw
 *  would take the keyboard focus off the tile's buttons). */
function tickNow() {
  if (!now) return;
  const s = nextStop(now.trip, now.today, hhmmNow()), was = now.stop;
  if (!s !== !was || (s && (s.entry !== was.entry || s.laterDay !== was.laterDay))) drawNow(s);
}

/** The parts of the on-trip tile that follow the location. */
function updateNow() {
  if (!now) return;
  const target = now.stop && hasCoords(now.stop.entry) ? { lat: now.stop.entry.lat, lng: now.stop.entry.lng } : null;
  now.line.textContent = locationLine(geo.status, geo.here, target);
  now.line.hidden = !now.line.textContent;
  // Offered until it has worked or cannot: after a refusal the browser
  // would not ask again anyway, so there is nothing to tap.
  now.locBtn.hidden = !(geo.status === 'idle' || geo.status === 'unavailable') || !geoApi();
  now.locBtn.textContent = geo.status === 'unavailable' ? 'Try again' : 'Show my location';
  if (now.dirLink) {
    const url = directionsFrom(now.stop.entry, geo.status === 'on' ? geo.here : null);
    if (url) {
      now.dirLink.href = url;
      now.dirLink.title = 'Directions to ' + (now.stop.entry.title || 'the next stop') + ' in Google Maps'
        + (geo.status === 'on' ? ', from where you are' : '');
      now.dirLink.hidden = false;
    } else now.dirLink.hidden = true; // neither coordinates nor an address
  }
}

function drawNextRing() {
  if (!homeMap) return;
  const e = now && now.stop && now.stop.entry;
  homeMap.ring(e && hasCoords(e) ? e : null);
}

/* -- location -------------------------------------------------------------- */

function setGeo(status) {
  geo.status = status;
  updateNow();
  // Without the on-trip tile (the map's locate button), the one line is a toast.
  if (!now && (status === 'denied' || status === 'unavailable')) toast(locationLine(status), true);
}

/** Start (or reuse) the watch. focus: 'fit' frames you and the next stop,
 *  'center' centres on you, null leaves the map where it is. */
function startGeo(focus) {
  if (!geoApi()) { setGeo('unavailable'); return; }
  geo.focus = focus;
  if (geo.watch != null) { if (geo.here) focusHere(); return; }
  const seq = homeSeq;
  setGeo('asking');
  try {
    geo.watch = navigator.geolocation.watchPosition((pos) => {
      if (seq !== homeSeq) return;
      geo.here = { lat: pos.coords.latitude, lng: pos.coords.longitude };
      geo.accuracy = pos.coords.accuracy || 0;
      drawYou();
      if (geo.status !== 'on') setGeo('on'); else updateNow();
      if (geo.focus) focusHere();
    }, (err) => {
      if (seq !== homeSeq) return;
      if (err && err.code === 1) { stopWatch(); setGeo('denied'); }   // refused
      else if (!geo.here) { stopWatch(); setGeo('unavailable'); }     // no fix at all
      // after a fix, a passing error keeps the last known position
    }, { enableHighAccuracy: true, maximumAge: 30000, timeout: 30000 });
  } catch (e) { geo.watch = null; setGeo('unavailable'); }
}

function drawYou() {
  if (!homeMap || !geo.here) return;
  homeMap.you(geo.here, geo.accuracy);
}

function focusHere() {
  const focus = geo.focus;
  geo.focus = null;
  if (!homeMap || !geo.here || !focus) return;
  const e = now && now.stop && now.stop.entry;
  if (focus === 'fit' && e && hasCoords(e)) homeMap.frame(geo.here, e);
  else homeMap.centre(geo.here);
}

/* -- the map ---------------------------------------------------------------- */

/** The basemap Home shows: the one chosen here, else the theme's. */
const homeBasemap = () => pickBasemap(state.config, readChoice(localStorage, CHOICE_KEY), isDark());

document.addEventListener('wl-theme', () => {
  if (homeMap && !readChoice(localStorage, CHOICE_KEY)) homeMap.setBasemap(homeBasemap());
});

const LOCATE_GLYPH = [['circle', { cx: 12, cy: 12, r: 7 }], ['circle', { cx: 12, cy: 12, r: 2.5, fill: 'currentColor' }],
  ['path', { d: 'M12 2v3M12 19v3M2 12h3M19 12h3' }]];

/** The flat map's locate button (the globe has its own, in globe.js). */
function locateControl() {
  const Ctl = L.Control.extend({
    options: { position: 'bottomright' },
    onAdd() {
      const box = L.DomUtil.create('div', 'leaflet-bar home-locate');
      const a = L.DomUtil.create('a', '', box);
      a.href = '#';
      a.setAttribute('role', 'button');
      a.title = 'Show my location';
      a.setAttribute('aria-label', 'Show my location');
      a.append(svgIcon(LOCATE_GLYPH, 'home-locate-icon', 18));
      L.DomEvent.disableClickPropagation(box);
      L.DomEvent.on(a, 'click', (ev) => { L.DomEvent.preventDefault(ev); startGeo('center'); });
      return box;
    },
  });
  return new Ctl();
}

/** Padding that keeps a framed view clear of the tiles: beside the column
 *  on wide screens, above the sheet on phones; never over half the map. */
function measurePad() {
  const box = $('.home-tiles'), map = $('#home-map');
  if (!box || !map) return;
  const b = box.getBoundingClientRect(), m = map.getBoundingClientRect();
  const half = (n, of) => Math.max(30, Math.min(n, of / 2));
  if (sheet && sheet.active()) { pad = { tl: [30, 30], br: [30, half(sheet.visible() + 16, m.height)] }; return; }
  pad = b.width < m.width * 0.6
    ? { tl: [half(b.right - m.left + 16, m.width), 30], br: [60, 30] }
    : { tl: [30, half(b.bottom - m.top + 16, m.height)], br: [60, 40] };
}

function pinPopup(trip, day, dayIndex, e) {
  return el('div', { class: 'popup' },
    el('div', { class: 'popup-head' }, el('strong', {}, e.title || 'Untitled entry')),
    el('div', { class: 'muted small' }, trip.name + ' · Day ' + (dayIndex + 1) + (day && day.title ? ' · ' + day.title : '')),
    el('a', { href: '#/trip/' + encodeURIComponent(trip.slug) }, 'Open trip →'));
}

/** Draw Home's map: the globe, else (no WebGL 2, or MapLibre would not
 *  load or start) the flat map. Either way it becomes homeMap, and the
 *  ring and your position, which may have come first, are drawn on it. */
function drawHomeMap(trips) {
  const node = $('#home-map');
  if (!node) return;
  measurePad();
  const seq = homeSeq;
  const done = (face) => {
    if (seq !== homeSeq) { face.remove(); return; } // Home was left while the globe loaded
    homeMap = face;
    drawNextRing();
    drawYou();
    if (geo.focus) focusHere();
  };
  import('./globe.js')
    .then((G) => {
      const cur = now && now.trip;
      const focus = cur ? G.logic.tripFocus(pinPoints([cur])) : null;
      return G.openGlobe(node, {
        config: state.config, basemap: homeBasemap(), mode: 'home', spin: !focus, fillDesktop: true, padding: sheetInset,
        view: focus ? { center: focus.center, zoom: G.logic.HOME_VIEW.zoom } : G.logic.HOME_VIEW,
        onBasemap: (name) => saveChoice(localStorage, CHOICE_KEY, name),
        locate: geoApi() ? () => startGeo('center') : null,
      }).then((g) => {
        let face;
        try { face = globeFace(G, g, trips); } catch (e) { g.remove(); throw e; }
        if (focus && focus.bounds) {
          g.ready.then(() => g.map.fitBounds(focus.bounds, { padding: padding(), maxZoom: 10, duration: G.motion(1200) }));
        } else face.inset();  // phones: the whole globe in the part above the sheet
        done(face);
      });
    })
    .catch(() => {
      if (seq !== homeSeq || homeMap) return;
      node.replaceChildren(); // whatever a failed globe left behind
      node.className = 'home-map';
      // Leaflet is loaded only for this fallback (perf pass, Dec 4)
      loadLeaflet().catch(() => null).then(() => {
        if (seq !== homeSeq || homeMap || !node.isConnected) return;
        done(flatFace(node, trips));
      });
    });
}

/** [lng, lat] of every pinned entry in these trips. */
const pinPoints = (trips) => trips.flatMap((t) => (t.days || []).flatMap((d) => (d.entries || []).filter(hasCoords)))
  .map((e) => [e.lng, e.lat]);

/** The tiles' padding (measurePad) in MapLibre's shape. */
const padding = () => ({ left: pad.tl[0], top: pad.tl[1], right: pad.br[0], bottom: pad.br[1] });

/** On phones, the camera padding that centres the globe in the part of the
 *  map above the sheet (and its bar) at whatever rest it is: raised at
 *  half, nearly centred with only the grip showing. Exact, unlike the
 *  framing padding, but never so large that no map is left. Null off
 *  phones (the desktop globe keeps its own centring). */
function sheetInset() {
  const map = $('#home-map');
  if (!sheet || !sheet.active() || !map) return null;
  return { top: 0, left: 0, right: 0, bottom: Math.max(0, Math.min(sheet.visible(), map.clientHeight - 120)) };
}

const EMPTY = { type: 'FeatureCollection', features: [] };

/** Home on the globe: the pins as one GeoJSON source (a halo and a dot,
 *  coloured by trip), the next stop's ring, and you. */
function globeFace(G, g, trips) {
  const { map, lib } = g;
  const accent = G.themeColor('--accent', '#2563b8');
  const { data, refs } = G.logic.pinFeatures(trips, tripColor);
  let ring = EMPTY, accuracy = EMPTY, you = null;
  const put = (id, d) => { const s = map.getSource(id); if (s) s.setData(d); };
  g.ready.then(() => {
    map.addSource('home-accuracy', { type: 'geojson', data: accuracy });
    map.addLayer({ id: 'home-accuracy-fill', type: 'fill', source: 'home-accuracy',
      paint: { 'fill-color': accent, 'fill-opacity': 0.12 } });
    map.addLayer({ id: 'home-accuracy-line', type: 'line', source: 'home-accuracy',
      paint: { 'line-color': accent, 'line-opacity': 0.5, 'line-width': 1 } });
    map.addSource('home-pins', { type: 'geojson', data });
    map.addLayer({ id: 'home-pins-halo', type: 'circle', source: 'home-pins',
      paint: { 'circle-radius': 11, 'circle-color': ['get', 'color'], 'circle-opacity': 0.35, 'circle-blur': 0.4 } });
    map.addLayer({ id: 'home-pins', type: 'circle', source: 'home-pins',
      paint: { 'circle-radius': 6, 'circle-color': ['get', 'color'], 'circle-stroke-width': 2, 'circle-stroke-color': '#ffffff' } });
    map.addSource('home-next', { type: 'geojson', data: ring });
    map.addLayer({ id: 'home-next', type: 'circle', source: 'home-next',
      paint: { 'circle-radius': 11, 'circle-opacity': 0, 'circle-stroke-width': 3, 'circle-stroke-color': accent, 'circle-stroke-opacity': 0.9 } });
  });
  map.on('click', 'home-pins', (ev) => {
    const f = ev.features && ev.features[0];
    const r = f && refs[f.properties.id];
    if (!r) return;
    const t = trips[r.ti], d = t.days[r.di];
    new lib.Popup({ offset: 10, maxWidth: '260px', className: 'globe-popup' })
      .setLngLat(f.geometry.coordinates.slice()).setDOMContent(pinPopup(t, d, r.di, d.entries[r.ei])).addTo(map);
  });
  G.pointerOver(map, ['home-pins']);
  const wholeZoom = map.getZoom();  // the opening zoom: the whole globe in view
  return {
    setBasemap: g.setBasemap,
    ring(e) {
      ring = e ? { type: 'FeatureCollection', features: [{ type: 'Feature', geometry: { type: 'Point', coordinates: [e.lng, e.lat] }, properties: {} }] } : EMPTY;
      put('home-next', ring);
    },
    you(here, metres) {
      const at = [here.lng, here.lat];
      if (!you) {
        you = new lib.Marker({ element: el('div', { class: 'home-you', title: 'You are here' }, el('span', { class: 'home-you-dot' })) })
          .setLngLat(at).addTo(map);
      } else you.setLngLat(at);
      accuracy = { type: 'FeatureCollection', features: [{ type: 'Feature', properties: {},
        geometry: { type: 'Polygon', coordinates: [G.logic.circleRing(here, metres)] } }] };
      put('home-accuracy', accuracy);
    },
    frame(here, e) {
      g.stopSpin();
      map.fitBounds([[Math.min(here.lng, e.lng), Math.min(here.lat, e.lat)], [Math.max(here.lng, e.lng), Math.max(here.lat, e.lat)]],
        { padding: padding(), maxZoom: 16, duration: G.motion(1000) });
    },
    centre(here) {
      g.stopSpin();
      map.easeTo({ center: [here.lng, here.lat], zoom: Math.max(map.getZoom(), 15), duration: G.motion(1000) });
    },
    /** The sheet moved: keep the centre in the middle of the map above it.
     *  While the globe is shown whole (not zoomed in past its opening
     *  zoom), it also shrinks to fit that part (fitZoom) and grows back as
     *  the sheet goes down: MapLibre will not lift a globe taller than the
     *  space above the sheet off its centre far enough to clear it. */
    inset() {
      const p = sheetInset();
      if (!p) return;
      const box = map.getContainer();
      const whole = map.getZoom() <= wholeZoom + 0.01;
      const zoom = whole ? G.logic.fitZoom(box.clientWidth, box.clientHeight - p.bottom, wholeZoom, map.getCenter().lat) : map.getZoom();
      map.easeTo({ padding: p, zoom, duration: G.motion(300) });
    },
    remove: g.remove,
  };
}

/** The fallback without WebGL 2: the flat Leaflet map, one world wide —
 *  tiles do not wrap and the view cannot pan off the edge, so the world is
 *  never repeated. It still frames every pin, as Home did before the globe. */
function flatFace(node, trips) {
  const L = window.L;
  if (!L) {
    fill(node, el('p', { class: 'muted pad home-map-note' }, 'The map library did not load.'));
    return { setBasemap() {}, ring() {}, you() {}, frame() {}, centre() {}, inset() {}, remove() {} };
  }
  // preferCanvas: the trip pins (circle markers) share one canvas instead of
  // one SVG node each (perf pass, Dec 4). The ring and the accuracy circle
  // keep SVG: app.css styles them by class, which a canvas cannot carry.
  const map = L.map(node, { zoomControl: false, worldCopyJump: false, minZoom: 1, preferCanvas: true,
    maxBounds: [[-90, -180], [90, 180]], maxBoundsViscosity: 1 }).setView([20, 0], 2);
  const svg = L.svg();
  const layers = {}, named = {};
  let switching = false;  // true while the code (not the user) changes the basemap
  for (const b of basemapList(state.config)) {
    layers[b.name] = tileLayer(b, { noWrap: true, bounds: [[-90, -180], [90, 180]] });
    named[b.label] = layers[b.name];
  }
  layers[homeBasemap()].addTo(map);
  // Bottom right, clear of the tiles (left column / top row); the newest
  // control sits highest: switcher, then zoom, then locate.
  if (geoApi()) locateControl().addTo(map);
  L.control.zoom({ position: 'bottomright' }).addTo(map);
  if (Object.keys(layers).length > 1) {
    L.control.layers(named, null, { position: 'bottomright' }).addTo(map);
    map.on('baselayerchange', (e) => {
      if (switching) return;
      const name = Object.keys(layers).find((k) => layers[k] === e.layer);
      if (name) saveChoice(localStorage, CHOICE_KEY, name);
    });
  }
  const bounds = [];
  trips.forEach((t, i) => (t.days || []).forEach((d, di) => (d.entries || []).forEach((e) => {
    if (!hasCoords(e)) return;
    const m = L.circleMarker([e.lat, e.lng], { radius: 5, weight: 1.5, color: '#fff', fillColor: tripColor(i), fillOpacity: 0.95 });
    m.bindPopup(() => pinPopup(t, d, di, e), { maxWidth: 260,
      autoPanPaddingTopLeft: L.point(pad.tl), autoPanPaddingBottomRight: L.point(pad.br) });
    m.addTo(map);
    bounds.push([e.lat, e.lng]);
  })));
  if (bounds.length === 1) map.setView(bounds[0], 10);
  else if (bounds.length) map.fitBounds(bounds, { paddingTopLeft: pad.tl, paddingBottomRight: pad.br });
  let ring = null, you = null, accuracy = null;
  return {
    setBasemap(name) {
      if (!layers[name] || map.hasLayer(layers[name])) return;
      switching = true;
      for (const l of Object.values(layers)) if (map.hasLayer(l)) map.removeLayer(l);
      layers[name].addTo(map);
      switching = false;
    },
    ring(e) {
      if (ring) { ring.remove(); ring = null; }
      if (e) ring = L.circleMarker([e.lat, e.lng], { radius: 11, weight: 3, fill: false, interactive: false, className: 'home-next-ring', renderer: svg }).addTo(map);
    },
    you(here, metres) {
      const at = [here.lat, here.lng];
      if (!you) {
        accuracy = L.circle(at, { radius: metres, weight: 1, interactive: false, className: 'home-you-accuracy', renderer: svg }).addTo(map);
        you = L.marker(at, { keyboard: false, zIndexOffset: 10000, title: 'You are here',
          icon: L.divIcon({ className: 'home-you', html: '<span class="home-you-dot"></span>', iconSize: [18, 18], iconAnchor: [9, 9] }) })
          .addTo(map);
      } else {
        you.setLatLng(at);
        accuracy.setLatLng(at).setRadius(metres);
      }
    },
    frame(here, e) {
      map.fitBounds([[here.lat, here.lng], [e.lat, e.lng]], { paddingTopLeft: pad.tl, paddingBottomRight: pad.br, maxZoom: 16 });
    },
    centre(here) { map.setView([here.lat, here.lng], Math.max(map.getZoom(), 15)); },
    remove() { map.remove(); },
  };
}

/* -- the phone sheet's tile bar ---------------------------------------------- */

const BAR = {
  now: ['Now', [['path', { d: 'M3 11 21 3l-8 18-2-8z' }]]],
  trips: ['Trips', [['rect', { x: 3, y: 7, width: 18, height: 13, rx: 2 }], ['path', { d: 'M8 7V5a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2M3 13h18' }]]],
  flights: ['Flights', [['path', { d: 'M10.5 21 13 13.5l5.5 5.5 1.5-1.5-3-7.5 3.5-3.5a1.8 1.8 0 0 0-2.5-2.5L14.5 7.5 7 4.5 5.5 6l5.5 5.5L3.5 14 4 15.5l4.5-.5 1 1-.5 4.5z' }]]],
  legend: ['Map', [['path', { d: 'M9 4 3 6v14l6-2 6 2 6-2V4l-6 2-6-2zM9 4v14M15 6v14' }]]],
};

/** The sheet's bar: one entry per tile; the entry pressed is the current
 *  tile. Picking one shows it in the collapsed sheet, or (open) scrolls to it. */
function tileBar(tiles, first) {
  const nodes = [...tiles.querySelectorAll(':scope > .home-tile')];
  const buttons = nodes.map((t) => {
    const [label, glyph] = BAR[t.dataset.tile] || [t.dataset.tile, BAR.legend[1]];
    const b = el('button', { type: 'button', class: 'wl-sheet-tab', 'data-tile': t.dataset.tile, 'aria-pressed': 'false' },
      svgIcon(glyph, 'wl-sheet-tab-icon', 22), el('span', {}, label));
    b.addEventListener('click', () => selectTile(t.dataset.tile, true));
    return b;
  });
  const bar = el('nav', { class: 'wl-sheet-bar', 'aria-label': 'Home tiles' }, buttons);
  let current = null;
  function selectTile(id, scroll) {
    current = nodes.find((t) => t.dataset.tile === id) || nodes[0];
    for (const t of nodes) t.classList.toggle('is-current', t === current);
    for (const b of buttons) b.setAttribute('aria-pressed', String(b.dataset.tile === current.dataset.tile));
    if (!scroll || !sheet) return;
    if (sheet.rest === 'min') sheet.go('collapsed');   // grip only: raise it to show the picked tile
    else if (sheet.rest === 'collapsed') sheet.refresh();
    else sheet.scroll.scrollTo({ top: Math.max(0, current.offsetTop - 8), behavior: 'smooth' });
  }
  selectTile(first, false);
  return { bar, current: () => current };
}

/* -- the view --------------------------------------------------------------- */

export async function showHome() {
  // a trip map left behind: map.js is loaded if one exists (it is not part of this view)
  if (state.map) import('./map.js').then((m) => m.teardownMap());
  teardownHome();
  state.trip = null; state.slug = null;
  $('#crumb').textContent = '';
  document.title = 'WanderLost — Home';
  const app = $('#app');
  app.className = 'page';
  fill(app, el('p', { class: 'muted pad' }, 'Loading…'));
  const seq = homeSeq;
  let trips, flights = null;
  try {
    // A trip whose file cannot be read is listed with an error (the Trips
    // tab shows it as broken); Home leaves it out rather than failing whole.
    // The flights feed is optional: without it, its tile says so.
    const [list, fl] = await Promise.allSettled([api('GET', '/trips'), api('GET', '/flightlog')]);
    if (list.status === 'rejected') throw list.reason;
    if (fl.status === 'fulfilled') flights = fl.value;
    const got = await Promise.allSettled(list.value.trips.filter((t) => !t.error)
      .map((t) => api('GET', '/trips/' + encodeURIComponent(t.slug))));
    trips = got.filter((r) => r.status === 'fulfilled').map((r) => r.value);
  } catch (e) {
    if (seq === homeSeq) fill(app, el('p', { class: 'pad error' }, e.message));
    return;
  }
  if (seq !== homeSeq) return; // the user has moved on
  const today = localToday();
  const cur = currentTrip(trips, today);
  const tiles = el('div', { class: 'home-tiles' },
    cur ? nowTile(cur, today) : null,
    tripsTile(trips, today), flightsTile(flights, today), legendTile(trips));
  app.className = 'home-page';
  const page = el('div', { class: 'home' }, el('div', { id: 'home-map', class: 'home-map' }));
  const tabs = tileBar(tiles, cur ? 'now' : 'trips');
  sheet = bottomSheet(page, {
    content: [tiles], bar: tabs.bar,
    peek: () => { const t = tabs.current(); return t.offsetTop + t.offsetHeight + 6; },
    anchor: () => tabs.current(),
    minimal: true,
    onRest: () => { measurePad(); if (homeMap && homeMap.inset) homeMap.inset(); },
  });
  page.append(sheet.node, tabs.bar);
  fill(app, page);
  sheet.start();
  drawHomeMap(trips);
  if (!cur) return;
  tick = setInterval(tickNow, 60000); // the next stop moves on with the clock
  if (!geoApi()) { setGeo('unavailable'); return; }
  // Already allowed: show you at once (no prompt can appear). Already
  // refused: say so now rather than offer a button that cannot work.
  if (navigator.permissions && navigator.permissions.query) {
    navigator.permissions.query({ name: 'geolocation' }).then((p) => {
      if (seq !== homeSeq) return;
      if (p.state === 'granted') startGeo(null);
      else if (p.state === 'denied') setGeo('denied');
    }, () => { /* no answer: wait for the tap */ });
  }
}
