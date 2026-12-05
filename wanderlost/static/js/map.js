/* The trip map: basemaps and switcher, pins (decluttered: crowded minor
 * pins shrink to dots), the day line, the map bar and filter bar, the
 * resizable divider, and the entry editor's location picker.
 *
 * A pin is filled with its DAY's colour (pinColor() in util.js, the same
 * colour as the day's header) and numbered by its place in the day. Ideas
 * have no day: their pins are muted grey, dashed and marked ★. Categories
 * filter pins but never colour them. A category's "pin" kind (hotel,
 * airport, station) gives its pins an icon and keeps them full-size at every
 * zoom; see declutter.js for which pins shrink and what a tap does. There is
 * no aggregation: every pin stays on the map as itself. */

import { el, fill, btn, toast, fmtDate, hasCoords, dayColor, pinColor, inkOn, svgIcon, $, directionsLink } from './util.js';
import { tierOf, declutter, tapAction, fanOffsets, stackOf, IMPORTANT, FULL, HOTEL_W, OVERLAP } from './declutter.js';
import { state, write, findItem, rerender, saveCollapsed } from './state.js';
import { isDark } from './theme.js';
import { passes, drawFilterBar, lineOn, filterDay } from './filters.js';
import { pointsInView } from './viewport.js';
import { showPane, onReframe, narrow, setPointsList, pointsListOn, mapInView, mobileMode } from './layout.js';
import { afterLayout, revealInList } from './reveal.js';
import { basemapSources, basemapList, pickBasemap, readChoice, tileLayer as sharedTileLayer } from './basemaps.js';

// "View on map" zooms in at least this far, so the pin has room to show.
const FOCUS_ZOOM = 16;
// A dot's tap area (the visible dot is smaller, see .pin.dot in app.css).
const DOT_HIT = 24;

// Leaflet is the global L, loaded on demand (loadLeaflet() in util.js): read it
// when used, never captured at import, when it may not be there yet.
// A switcher choice lasts for this browser tab's session; without one the
// basemap follows the theme (dark palettes use "dark", light ones "streets").
// The sources, their names and order are the shared registry (basemaps.js).
const CHOICE_KEY = 'wl-basemap';

const basemaps = () => basemapSources(state.config);
const themeBasemap = () => pickBasemap(state.config, null, isDark());
const currentBasemap = () => pickBasemap(state.config, readChoice(sessionStorage, CHOICE_KEY), isDark());
const tileLayer = (name) => sharedTileLayer(Object.assign({ name }, basemaps()[name]));

let layers = {};      // name -> L.TileLayer for the main map
let switching = false; // true while the code (not the user) changes the basemap

function showBasemap(name) {
  const map = state.map;
  if (!map || !layers[name] || map.hasLayer(layers[name])) return;
  switching = true;
  for (const l of Object.values(layers)) if (map.hasLayer(l)) map.removeLayer(l);
  layers[name].addTo(map);
  switching = false;
}

document.addEventListener('wl-theme', () => {
  if (!sessionStorage.getItem(CHOICE_KEY)) showBasemap(themeBasemap());
});

/* Pin glyphs in the app's inline-SVG line style (see svgIcon in util.js),
   drawn in the pin's ink colour. */
const PIN_GLYPHS = {
  // a house: roof, walls, door
  hotel: [['path', { d: 'M3.5 11.5 12 4l8.5 7.5' }], ['path', { d: 'M6 9.8V20h12V9.8' }], ['path', { d: 'M10 20v-5h4v5' }]],
  // an aeroplane seen from above, nose up (the Flights section's glyph, filled)
  airport: [['path', { d: 'M21 15.5v-1.8l-7.5-4.7V4a1.5 1.5 0 0 0-3 0v5L3 13.7v1.8l7.5-2.3v4.6l-2 1.5V21l3.5-1 3.5 1v-1.7l-2-1.5v-4.6z', fill: 'currentColor' }]],
  // a train seen from the front: body, windscreen, lamps, rails
  station: [['rect', { x: 5.5, y: 3, width: 13, height: 13.5, rx: 3 }], ['path', { d: 'M5.5 10h13' }],
    ['path', { d: 'M9 13.4h.01M15 13.4h.01' }], ['path', { d: 'm8.5 21 2-4.5M15.5 21l-2-4.5' }]],
};

/** A map pin. tier: 'regular' (numbered) | 'hotel' (home icon + number, a
 *  rounded rectangle) | 'airport' (plane) | 'station' (train); form: 'full'
 *  or 'dot' (a small day-coloured dot with a white ring). */
export function pinIcon(color, label, dim, idea, tier, form, stack) {
  const kind = tier || 'regular';
  const span = document.createElement('span');
  span.className = 'pin' + (dim ? ' dim' : '') + (idea ? ' idea' : '') + (form === 'dot' ? ' dot' : '') +
    (kind !== 'regular' ? ' pin-' + kind : '');
  span.style.background = color;
  span.style.color = inkOn(color);
  let size, faceW, faceH;
  if (form === 'dot') {
    size = [DOT_HIT, DOT_HIT]; faceW = 14; faceH = 14;
  } else if (kind === 'hotel') {
    span.append(svgIcon(PIN_GLYPHS.hotel, 'pin-glyph', 14), el('span', { class: 'pin-num' }, String(label)));
    size = [HOTEL_W, FULL]; faceW = HOTEL_W; faceH = FULL;
  } else {
    if (PIN_GLYPHS[kind]) span.append(svgIcon(PIN_GLYPHS[kind], 'pin-glyph', 16));
    else span.textContent = String(label);
    size = [FULL, FULL]; faceW = FULL; faceH = FULL;
  }
  const layers = (stack || []).slice(0, STACK_LAYERS);
  if (!layers.length) {
    return L.divIcon({ className: 'pin-wrap', html: span, iconSize: size, iconAnchor: [size[0] / 2, size[1] / 2], popupAnchor: [0, -14] });
  }
  // A stack: the face pin sits at the spot; the pins underneath peek out
  // up and to the right, a few pixels each, in their own colours — deepest
  // layer appended first so the face stays on top. The anchor stays on the
  // face's centre, so the stack points at the same spot a single pin does.
  const step = form === 'dot' ? STACK_STEP_DOT : STACK_STEP;
  const n = layers.length;
  const wrap = document.createElement('span');
  wrap.className = 'pin-stack';
  wrap.style.width = (size[0] + step * n) + 'px';
  wrap.style.height = (size[1] + step * n) + 'px';
  for (let i = n - 1; i >= 0; i--) {
    const l = layers[i];
    const s = document.createElement('span');
    s.className = 'pin layer' + (l.dim ? ' dim' : '') + (l.idea ? ' idea' : '') + (form === 'dot' ? ' dot' : '') +
      (l.tier && l.tier !== 'regular' ? ' pin-' + l.tier : '');
    s.style.background = l.color;
    s.style.color = inkOn(l.color);
    s.style.transform = 'translate(' + ((i + 1) * step) + 'px, ' + (-(i + 1) * step) + 'px)';
    wrap.append(s);
  }
  span.classList.add('face');
  wrap.append(span);
  return L.divIcon({ className: 'pin-wrap', html: wrap,
    iconSize: [size[0] + step * n, size[1] + step * n],
    iconAnchor: [faceW / 2, step * n + (size[1] - faceH / 2)], popupAnchor: [0, -14] });
}

/** Stack rendering: how far each layer peeks out, and how many show. */
const STACK_LAYERS = 3;
const STACK_STEP = 4;
const STACK_STEP_DOT = 3;

export function setupMap() {
  if (!window.L) {
    $('#map').append(el('p', { class: 'pad muted' }, 'The map library did not load.'));
    return;
  }
  state.map = L.map('map', { zoomControl: true, worldCopyJump: true, preferCanvas: true /* vector layers on one canvas (perf pass, Dec 4); the pins are HTML icons either way */ }).setView([20, 0], 2);
  layers = {};
  const named = {};
  for (const b of basemapList(state.config)) {
    layers[b.name] = sharedTileLayer(b);
    named[b.label] = layers[b.name];
  }
  layers[currentBasemap()].addTo(state.map);
  if (Object.keys(layers).length > 1) {
    L.control.layers(named, null, { position: 'topright' }).addTo(state.map);
    state.map.on('baselayerchange', (e) => {
      if (switching) return;
      const name = Object.keys(layers).find((k) => layers[k] === e.layer);
      if (name) sessionStorage.setItem(CHOICE_KEY, name);
    });
  }
  state.pins = L.layerGroup().addTo(state.map);
  state.map.on('moveend zoomend', drawPointsList);
  // Pin forms depend on the zoom only (world pixels), so the pass re-runs
  // once a zoom has ended, never during its animation, and not on a pan.
  state.map.on('zoomend viewreset', scheduleDeclutter);
  // A fan closes on any zoom, a drag, or a tap on the map itself.
  state.map.on('zoomstart dragstart click', collapseFan);
  state.map.on('popupopen', (e) => {
    const id = Object.keys(state.markerById).find((k) => state.markerById[k] === e.popup._source);
    state.openEntry = id || null;
    markPointRow();
    scheduleDeclutter(); // the open pin is always drawn full-size
  });
  state.map.on('popupclose', () => { state.openEntry = null; markPointRow(); scheduleDeclutter(); });
}

export function teardownMap() {
  clearTimeout(declutterTimer);
  fan = null;
  if (state.map) { state.map.remove(); state.map = null; }
  state.pins = null; state.line = null; state.markerById = {}; state.openEntry = null;
  pins = [];
  layers = {};
}

// -- decluttering, taps and fans (the rules are in declutter.js)

// The drawn pins, in travel order: { id, latlng, marker, tier, dim, idea, color, label, form }.
let pins = [];
// The open fan: { ids, legs (L.LayerGroup) }, or null.
let fan = null;
let declutterTimer = 0;

function zIndexFor(p) {
  if (fan && fan.ids.includes(p.id)) return 20000;
  if (p.stackMember) return 100; // hidden beneath the stack's face
  return (p.dim ? 0 : 4000) + (p.form === 'dot' ? 0 : IMPORTANT.has(p.tier) ? 2000 : 1000) + (p.stackFace ? 500 : 0);
}

/** The icon for a pin right now: the stack layers ride on the face only
 *  while the stack is at rest — a fanned-out stack shows plain pins. */
function iconFor(p) {
  const stacked = p.stackFace && !(fan && fan.ids.includes(p.id));
  return pinIcon(p.color, p.label, p.dim, p.idea, p.tier, p.form, stacked ? p.stack : null);
}

/** Group the pins that share a spot — the same deep-stack grouping the
 *  tap-to-fan uses (centres still overlapping at the map's highest zoom).
 *  The earliest pin in travel order is the stack's face; the rest become
 *  its layers (capped) and sink beneath it. Groups are zoom-independent:
 *  stackOf scales today's distances to max zoom, exactly as tapAction. */
function computeStacks() {
  for (const p of pins) { p.stack = null; p.stackFace = false; p.stackMember = false; p.group = null; }
  if (!pins.length || !state.map) return;
  const items = screenItems();
  const scale = Math.pow(2, Math.max(0, state.map.getMaxZoom() - state.map.getZoom()));
  const grouped = new Set();
  for (const p of pins) {
    if (grouped.has(p.id)) continue;
    const ids = stackOf(items, p.id, OVERLAP, scale);
    if (ids.length < 2) continue;
    const members = ids.map((id) => pins.find((q) => q.id === id)).filter(Boolean);
    members.forEach((q) => { grouped.add(q.id); q.group = members; });
    const face = members[0];
    face.stackFace = true;
    face.stack = members.slice(1, 1 + STACK_LAYERS).map((q) => ({ color: q.color, tier: q.tier, idea: q.idea, dim: q.dim }));
    members.slice(1).forEach((q) => { q.stackMember = true; });
  }
}

/** Declutter forms for all pins, with a stack counting as ONE placed pin:
 *  only the face goes into the declutter pass, the stack takes the face's
 *  form, and the members underneath are dots (they sit under the face). */
function formsForPins() {
  const items = screenItems((p) => ({ dim: p.dim,
    forced: p.group ? p.group.some((q) => q.id === state.openEntry) : p.id === state.openEntry }))
    .filter((it) => { const p = pins.find((q) => q.id === it.id); return !(p && p.stackMember); });
  const forms = declutter(items);
  const out = new Map();
  for (const p of pins) out.set(p.id, p.stackMember ? 'dot' : forms.get(p.id));
  return out;
}

function setForm(p, form) {
  if (p.form === form) return;
  p.form = form;
  p.marker.setIcon(iconFor(p));
  p.marker.setZIndexOffset(zIndexFor(p));
}

/** Pin positions in world pixels at the current zoom (pan-independent). */
function screenItems(extra) {
  const z = state.map.getZoom();
  return pins.map((p) => {
    const pt = state.map.project(p.latlng, z);
    return Object.assign({ id: p.id, x: pt.x, y: pt.y, tier: p.tier }, extra ? extra(p) : null);
  });
}

function runDeclutter() {
  if (!state.map || !pins.length) return;
  const forms = formsForPins();
  for (const p of pins) {
    if (fan && fan.ids.includes(p.id)) continue; // fanned pins stay full until the fan closes
    setForm(p, forms.get(p.id));
  }
}

function scheduleDeclutter() {
  clearTimeout(declutterTimer);
  declutterTimer = setTimeout(runDeclutter, 40);
}

function onPinTap(p) {
  const map = state.map;
  // On a phone in split view a pin tap goes straight to the entry in the
  // list beside the map — no bubble. A stack still fans out first; its
  // pins are then tapped one by one.
  const splitTap = narrow.matches && mobileMode() === 'split';
  if (fan && fan.ids.includes(p.id)) {
    if (splitTap) { showInList(p.id); collapseFan(); }
    else p.marker.openPopup();
    return;
  }
  collapseFan();
  const act = tapAction(screenItems(), p.id, p.form, map.getZoom(), map.getMaxZoom());
  if (act.action === 'fan') fanOut(act.ids);
  else if (splitTap) showInList(p.id);
  else if (act.action === 'zoom') map.setView(p.latlng, act.zoom, { animate: true });
  else p.marker.openPopup();
}

/** Spread pins that share a spot around it, each full-size and tappable,
 *  with a thin leg back to the spot. */
function fanOut(ids) {
  const map = state.map;
  const members = ids.map((id) => pins.find((p) => p.id === id)).filter(Boolean);
  if (members.length < 2) return;
  map.closePopup();
  const centre = members[0].latlng;
  const c = map.latLngToLayerPoint(centre);
  const legs = L.layerGroup().addTo(map);
  fan = { ids: members.map((p) => p.id), legs };
  fanOffsets(members.length).forEach((o, i) => {
    const p = members[i];
    const at = map.layerPointToLatLng(c.add([o.dx, o.dy]));
    L.polyline([centre, at], { color: p.color, weight: 2, opacity: 0.9, interactive: false, className: 'fan-leg' }).addTo(legs);
    setForm(p, 'full');
    if (p.stackFace) p.marker.setIcon(iconFor(p)); // plain pin while fanned
    p.marker.setLatLng(at);
    p.marker.setZIndexOffset(zIndexFor(p));
  });
  L.circleMarker(centre, { radius: 3, weight: 1, color: '#fff', fillColor: '#333', fillOpacity: 1, interactive: false }).addTo(legs);
}

function collapseFan() {
  if (!fan) return;
  const was = fan;
  fan = null;
  was.legs.remove();
  for (const p of pins) {
    if (!was.ids.includes(p.id)) continue;
    p.marker.setLatLng(p.latlng);
    p.marker.setZIndexOffset(zIndexFor(p));
    if (p.stackFace) p.marker.setIcon(iconFor(p)); // the stack is back at rest
  }
  runDeclutter();
}

/** The entry editor's small map: click to set the coordinates. Returns
 *  { set(lat, lng), near() }: set() moves the marker (a search result was
 *  picked); near() is a [lat, lng] worth biasing a search to, or null. */
export function setupPickMap(node, latIn, lngIn, onPick) {
  if (!window.L) return { set() {}, near: () => null };
  const lat = parseFloat(latIn.value), lng = parseFloat(lngIn.value);
  const has = isFinite(lat) && isFinite(lng);
  const center = has ? [lat, lng] : (state.map ? state.map.getCenter() : [20, 0]);
  const zoom = has ? 15 : (state.map ? state.map.getZoom() : 2);
  const m = L.map(node, { scrollWheelZoom: false }).setView(center, zoom);
  tileLayer(currentBasemap()).addTo(m);
  let marker = has ? L.marker([lat, lng], { icon: pinIcon('#444', '•') }).addTo(m) : null;
  const place = (ll) => {
    if (marker) marker.setLatLng(ll); else marker = L.marker(ll, { icon: pinIcon('#444', '•') }).addTo(m);
  };
  m.on('click', (ev) => {
    const ll = ev.latlng.wrap();
    latIn.value = ll.lat.toFixed(6);
    lngIn.value = ll.lng.toFixed(6);
    place(ll);
    if (onPick) onPick();
  });
  setTimeout(() => m.invalidateSize(), 60);
  return {
    set(la, ln) { place([la, ln]); m.setView([la, ln], Math.max(m.getZoom(), 15)); },
    // A centre means something only once the map is zoomed in past the world view.
    near() { const c = m.getCenter(); return m.getZoom() >= 5 ? [c.lat, c.lng] : null; },
  };
}

export function setMapMin(min) {
  const layout = $('.trip-layout');
  if (!layout) return;
  layout.classList.toggle('map-min', min);
  localStorage.setItem('wl-map-min', min ? '1' : '0');
  setTimeout(() => state.map && state.map.invalidateSize(), 50);
}

export function setupDivider(layout, divider) {
  const setW = (pct) => {
    pct = Math.max(20, Math.min(75, pct));
    layout.style.setProperty('--map-w', pct + '%');
    localStorage.setItem('wl-map-width', String(pct));
    if (state.map) state.map.invalidateSize();
  };
  divider.addEventListener('pointerdown', (e) => {
    if (layout.classList.contains('map-min')) return;
    divider.setPointerCapture(e.pointerId);
    layout.classList.add('resizing');
    const rect = layout.getBoundingClientRect();
    const move = (ev) => setW(((rect.right - ev.clientX) / rect.width) * 100);
    const up = () => {
      layout.classList.remove('resizing');
      divider.removeEventListener('pointermove', move);
      divider.removeEventListener('pointerup', up);
    };
    divider.addEventListener('pointermove', move);
    divider.addEventListener('pointerup', up);
  });
  divider.addEventListener('dblclick', () => setMapMin(!layout.classList.contains('map-min')));
  divider.addEventListener('keydown', (e) => {
    const cur = parseFloat(layout.style.getPropertyValue('--map-w')) || 45;
    if (e.key === 'ArrowLeft') { setW(cur + 5); e.preventDefault(); }
    if (e.key === 'ArrowRight') { setW(cur - 5); e.preventDefault(); }
    if (e.key === 'Enter') setMapMin(!layout.classList.contains('map-min'));
  });
}

export function drawMap() {
  const map = state.map;
  if (!map) return;
  const t = state.trip;
  if (fan) { fan.legs.remove(); fan = null; }
  state.pins.clearLayers();
  if (state.line) { state.line.remove(); state.line = null; }
  state.markerById = {};
  pins = [];
  if (state.selectedDay && !t.days.some((d) => d.id === state.selectedDay)) state.selectedDay = null;
  // The route line follows the focused day: the one selected, else the one
  // the filter's day selector shows.
  const fd = filterDay();
  const focus = state.selectedDay || (fd !== 'all' && fd !== 'ideas' ? fd : null);
  const add = (e, where, label) => {
    const dim = !!(state.selectedDay && (where.idea || state.selectedDay !== where.day.id));
    pins.push({ id: e.id, e, where, latlng: L.latLng(e.lat, e.lng), tier: tierOf(e, state.categories, where.idea),
      dim, idea: !!where.idea, color: pinColor(where), label, form: 'full', marker: null });
  };
  t.days.forEach((d, di) => {
    const path = [];
    d.entries.forEach((e, ei) => {
      if (!hasCoords(e) || !passes(e, { day: d })) return;
      path.push([e.lat, e.lng]);
      add(e, { day: d, di }, ei + 1);
    });
    if (d.id === focus && lineOn() && path.length > 1) {
      state.line = L.polyline(path, { color: dayColor(di), weight: 3, opacity: 0.85, dashArray: '2 8', lineCap: 'round' }).addTo(map);
    }
  });
  (t.ideas || []).forEach((e) => {
    if (hasCoords(e) && passes(e, { idea: true })) add(e, { idea: true }, '★');
  });
  // Stacks first (they decide who is a face), then forms, so each marker
  // is created in its final form (no flash).
  computeStacks();
  const forms = formsForPins();
  for (const p of pins) {
    const { e, where, label } = p;
    p.form = forms.get(p.id);
    const m = L.marker(p.latlng, { icon: iconFor(p),
      title: e.title || '', zIndexOffset: zIndexFor(p), keyboard: true });
    m.bindPopup(() => popupFor(where, e, label), { maxWidth: 280 });
    // A tap decides between the info box, zooming in and fanning out
    // (onPinTap); Enter on a focused pin still opens the info box directly.
    m.off('click', m._openPopup, m);
    m.on('click', () => onPinTap(p));
    p.marker = m;
    state.markerById[e.id] = m;
    state.pins.addLayer(m);
  }
  drawMapBar();
  drawFilterBar($('.map-filters'));
  if (!state.framed) frameMap();
  drawPointsList();
}

// -- the points sidebar: the pins inside the current view, in travel order

function drawPointsList() {
  const box = $('.map-points');
  const map = state.map;
  if (!box || !map || !state.trip) return;
  const b = map.getBounds();
  const pts = map.getSize().x > 0 ? pointsInView(state.trip,
    { south: b.getSouth(), west: b.getWest(), north: b.getNorth(), east: b.getEast() }, passes) : [];
  const rows = pts.map((p) => {
    const n = el('span', { class: 'num' + (p.idea ? ' idea' : '') }, p.label);
    const color = pinColor(p);
    n.style.background = color;
    n.style.color = inkOn(color);
    return el('li', {}, el('button', { type: 'button', class: 'point-row', dataset: { id: p.id },
      title: (p.idea ? 'Idea' : 'Day ' + (p.di + 1) + ', pin ' + p.label) + ': ' + (p.title || 'Untitled entry'),
      onclick: () => viewOnMap(p.id) }, n, el('span', { class: 'point-name' }, p.title || 'Untitled entry')));
  });
  const close = el('button', { type: 'button', class: 'points-close', 'aria-controls': 'map-points', 'aria-expanded': String(pointsListOn()),
    'aria-label': 'Hide pins in view', title: 'Hide this list', onclick: () => setPointsList(false) }, '‹');
  const kept = document.activeElement && document.activeElement.classList.contains('points-close');
  fill(box, el('div', { class: 'map-points-head' }, el('span', { class: 'grow' }, 'In view', el('span', { class: 'muted' }, ' ' + pts.length)), close),
    rows.length ? el('ol', { class: 'point-list' }, rows) : el('p', { class: 'map-points-empty muted' }, 'No pins in this part of the map.'));
  if (kept) close.focus({ preventScroll: true });
  markPointRow();
}

function markPointRow() {
  document.querySelectorAll('.point-row').forEach((r) => {
    const on = r.dataset.id === state.openEntry;
    r.classList.toggle('active', on);
    if (on) r.setAttribute('aria-current', 'true'); else r.removeAttribute('aria-current');
  });
}

function drawMapBar() {
  const bar = $('.map-bar');
  if (!bar) return;
  const t = state.trip;
  const di = t.days.findIndex((d) => d.id === state.selectedDay);
  const d = t.days[di];
  const minBtn = btn('Minimise map', () => setMapMin(true), 'small ghost min-map');
  if (!d) {
    fill(bar, el('span', { class: 'small grow' }, 'All days'), minBtn);
    return;
  }
  const badge = el('span', { class: 'day-badge' }, 'Day ' + (di + 1));
  badge.style.background = dayColor(di);
  fill(bar, badge, el('span', { class: 'small grow ellipsis' }, d.title || fmtDate(d.date)),
    btn(d.map_view ? 'Update saved view' : 'Save view', async () => {
      const c = state.map.getCenter();
      await write('PATCH', '/items/' + encodeURIComponent(d.id), { map_view: { lat: +c.lat.toFixed(6), lng: +c.lng.toFixed(6), zoom: state.map.getZoom() } });
      toast('Map view saved for this day');
    }, 'small ghost', 'Use the current map position whenever this day is selected'),
    d.map_view ? btn('Clear view', async () => {
      await write('PATCH', '/items/' + encodeURIComponent(d.id), { map_view: null });
      frameMap();
    }, 'small ghost', 'Go back to framing the day\'s pins automatically') : null,
    btn('All days', () => selectDay(null), 'small ghost'), minBtn);
}

/** Fit the map to the selected day (or the trip). A hidden map (switch
 *  mode on the itinerary) has no size to fit to: framing waits until it is
 *  shown (layout.js calls back through onReframe). */
function frameMap() {
  const map = state.map;
  if (!map) return;
  if (!map.getContainer().offsetWidth) { state.framed = false; return; }
  state.framed = true;
  map.invalidateSize({ pan: false });
  const t = state.trip;
  const d = t.days.find((x) => x.id === state.selectedDay);
  if (d && d.map_view) { map.setView([d.map_view.lat, d.map_view.lng], d.map_view.zoom); return; }
  let pts = (d ? d.entries : t.days.flatMap((x) => x.entries)).filter(hasCoords).map((e) => [e.lat, e.lng]);
  if (!pts.length && d) pts = t.days.flatMap((x) => x.entries).filter(hasCoords).map((e) => [e.lat, e.lng]);
  if (!pts.length) pts = (t.ideas || []).filter(hasCoords).map((e) => [e.lat, e.lng]);
  if (!pts.length) { map.setView([20, 0], 2); return; }
  if (pts.length === 1) map.setView(pts[0], 14);
  else map.fitBounds(pts, { padding: [40, 40], maxZoom: 16 });
}

export function selectDay(id) {
  state.selectedDay = id;
  if (id && state.collapsed.has(id)) { state.collapsed.delete(id); saveCollapsed(); }
  if ($('.trip-layout.map-min') && id) setMapMin(false);
  rerender();
  frameMap();
}

/** A day's "Map" button: the map-ward sibling of "Show in list". In the
 *  switch layout it first brings up the map pane (keeping the list's place
 *  for the way back), then frames the day: its pins fitted, with the dotted
 *  travel-order line (selectDay; a day with no pins falls back as there).
 *  Framing comes after the switch, so it is the last word over the view the
 *  pane switch puts back. In the split layout the map is already on screen;
 *  it is scrolled into view only if it is not. Wide screens: just the framing. */
export function showDayOnMap(id) {
  const switched = showPane('map');
  selectDay(id);
  if (narrow.matches && !switched && !$('.trip-layout.pane-map.mode-switch') && !mapInView()) {
    $('.map-pane').scrollIntoView({ behavior: reducedMotion() ? 'auto' : 'smooth', block: 'start' });
  }
}

const reducedMotion = () => window.matchMedia('(prefers-reduced-motion: reduce)').matches;

function popupFor(where, e, label) {
  const n = el('span', { class: 'num' }, String(label));
  n.style.background = pinColor(where);
  n.style.color = inkOn(pinColor(where));
  // On a phone the bubble stays small: the number, the title and the
  // list link — the day line, address, description and notes stay in
  // the list where there is room for them.
  if (narrow.matches) {
    return el('div', { class: 'popup compact' },
      el('div', { class: 'popup-head' }, n, el('strong', {}, e.title || 'Untitled entry'), directionsLink(e)),
      el('button', { type: 'button', class: 'linkish', onclick: () => showInList(e.id) }, 'Show in list ↓'));
  }
  const d = where.day;
  return el('div', { class: 'popup' },
    el('div', { class: 'popup-head' }, n, el('strong', {}, e.title || 'Untitled entry'), directionsLink(e)),
    el('div', { class: 'muted small' }, where.idea ? 'Idea (not on a day yet)'
      : 'Day ' + (where.di + 1) + (d.title ? ' · ' + d.title : '') + (e.time ? ' · ' + e.time : ''),
      e.category ? ' · ' + e.category : ''),
    e.address ? el('div', { class: 'small' }, e.address) : null,
    e.description ? el('div', { class: 'small clamp' }, e.description) : null,
    e.notes ? el('div', { class: 'small notes clamp' }, e.notes) : null,
    e.confirmation ? el('div', { class: 'small' }, 'Conf: ', el('code', {}, e.confirmation)) : null,
    el('button', { type: 'button', class: 'linkish', onclick: () => showInList(e.id) }, 'Show in list ↓'));
}

/** "Show in list": switch to the itinerary (switch layout), open the
 *  entry's day, and only once that has been laid out scroll the entry into
 *  the list's visible region (below the sticky bars and, in the split
 *  layout, the map) and pulse it. See reveal.js. Global search uses it too,
 *  for entries and also for days, flights and reservations (itemNode). */
export function showInList(id) {
  showPane('list', { keepPlace: false });
  const found = findItem(id);
  if (found && found.parent && state.collapsed.has(found.parent.id)) {
    state.collapsed.delete(found.parent.id); saveCollapsed(); rerender();
  }
  afterLayout(() => revealInList(itemNode(id)));
}

/** The itinerary node of an entry, a day, or a flight / reservation card. */
const itemNode = (id) => document.getElementById('entry-' + id) || document.getElementById('day-' + id)
  || document.getElementById('item-' + id);

onReframe(frameMap);

export function viewOnMap(id) {
  if ($('.trip-layout.map-min')) setMapMin(false);
  const switched = showPane('map');
  const m = state.markerById[id];
  if (!state.map) return;
  if (!m) { toast('This pin is hidden by the map filters.'); return; }
  collapseFan();
  // Every pin is always on the map (a dot at worst), so frame it and open it:
  // the open pin is drawn full-size whatever its neighbours.
  state.map.setView(m.getLatLng(), Math.max(state.map.getZoom(), FOCUS_ZOOM));
  m.openPopup();
  if (narrow.matches && !switched && !$('.trip-layout.pane-map.mode-switch')) $('.map-pane').scrollIntoView({ behavior: 'smooth' });
}
