/* The globe behind Home and Flights: one MapLibre GL map, projected as a
 * globe, over the same keyless raster basemaps as every other map
 * (basemaps.js). Home and Flights import this module on demand (dynamic
 * import), and it fetches MapLibre itself (static/vendor/maplibre/, about
 * 1.7 MB, never precached by the service worker) only when a globe is about
 * to be drawn, so the other pages carry none of it.
 *
 * MapLibre needs WebGL 2. Without it, openGlobe() rejects and the caller
 * draws its flat Leaflet fallback instead.
 *
 * Tiles load as plain images (refreshExpiredTiles: false), so the CSP's
 * img-src, which already lists every basemap host, covers them; MapLibre's
 * default fetch() path would need those hosts in connect-src as well. Its
 * worker is a same-origin module, covered by script-src 'self'. */

import { el, svgIcon, assetUrl } from './util.js';
import { basemapList } from './basemaps.js';
import * as logic from './globelogic.js';
import { fitZoom, openZoom, rasterSource, rasterStyle, shouldSpin, SPIN_DEG_PER_FRAME } from './globelogic.js';

/** The pure helpers, for the pages that load this module on demand. */
export { logic };

let lib = null;   // the MapLibre module, once loaded

/** Can this browser draw the globe? MapLibre needs a WebGL 2 context. */
export function webglAvailable() {
  try {
    return !!(window.WebGL2RenderingContext && document.createElement('canvas').getContext('webgl2'));
  } catch (e) { return false; }
}

const motionReduced = () => !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
const desktopPointer = () => !!(window.matchMedia && window.matchMedia('(hover: hover) and (pointer: fine)').matches);
/** Animation length: none at all under prefers-reduced-motion. */
export const motion = (ms) => (motionReduced() ? 0 : ms);

/** A colour from the theme (a CSS custom property on <html>), or `dflt`. */
export function themeColor(name, dflt) {
  const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  return v || dflt;
}

function loadCss() {
  if (document.querySelector('link[data-maplibre]')) return Promise.resolve();
  return new Promise((resolve) => {
    const link = el('link', { rel: 'stylesheet', href: assetUrl('vendor/maplibre/maplibre-gl.css'), 'data-maplibre': '' });
    // A stylesheet that fails to load costs only the controls' looks.
    link.addEventListener('load', resolve);
    link.addEventListener('error', resolve);
    document.head.append(link);
  });
}

async function loadLib() {
  if (!lib) {
    const [mod] = await Promise.all([import(assetUrl('vendor/maplibre/maplibre-gl.mjs')), loadCss()]);
    lib = mod;
  }
  return lib;
}

/* -- controls ----------------------------------------------------------- */

/** A MapLibre control: one group box holding `node`. */
function control(node, cls) {
  const box = el('div', { class: 'maplibregl-ctrl maplibregl-ctrl-group globe-ctrl' + (cls ? ' ' + cls : '') }, node);
  return { onAdd: () => box, onRemove: () => box.remove() };
}

const GLOBE_GLYPH = [['circle', { cx: 12, cy: 12, r: 9 }], ['path', { d: 'M3 12h18M12 3a14 14 0 0 1 0 18M12 3a14 14 0 0 0 0 18' }]];

/* -- the globe ---------------------------------------------------------- */

/** Draw a globe in `node`. opts:
 *    config     state.config (the basemap registry's sources)
 *    basemap    the basemap name to start on
 *    onBasemap  called with a name when the user picks another basemap
 *    mode       'home' (spins while idle) or 'flights' (never spins)
 *    spin       false keeps even Home still (Home on a trip faces the trip)
 *    view       { center: [lng, lat], zoom } to open on
 *    padding    optional: () => {left, right, top, bottom}, the part of the
 *               map the camera keeps clear (a panel over it); the opening
 *               centre sits in the middle of the rest
 *    locate     optional: a click handler for a locate button
 *    fillDesktop  true: on a desktop open with the globe filling the visible
 *               area (Home); otherwise view.zoom, as on a phone
 *  The opening zoom is lowered where the whole globe would not fit (phones).
 *  Resolves to a handle: { map, lib, ready (a promise: style loaded),
 *  setBasemap(name), stopSpin(), remove() }. Rejects when the globe cannot
 *  be drawn (no WebGL 2, MapLibre not loaded, the map would not start). */
export async function openGlobe(node, opts) {
  if (!webglAvailable()) throw new Error('WebGL 2 is not available');
  const maplibregl = await loadLib();
  const sources = Object.fromEntries(basemapList(opts.config).map((b) => [b.name, b]));
  let current = sources[opts.basemap] ? opts.basemap : Object.keys(sources)[0];
  let projection = 'globe';
  const pad = opts.padding ? opts.padding() : null;
  const map = new maplibregl.Map({
    container: node,
    style: rasterStyle(sources[current], projection),
    center: opts.view.center,
    zoom: opts.fillDesktop
      ? openZoom(node.clientWidth, node.clientHeight, opts.view.zoom, opts.view.center[1], pad)
      : fitZoom(node.clientWidth, node.clientHeight, opts.view.zoom, opts.view.center[1]),
    attributionControl: { compact: true },
    refreshExpiredTiles: false,   // tiles as <img>: see the header
    dragRotate: false,
    pitchWithRotate: false,
    touchPitch: false,
  });
  map.touchZoomRotate.disableRotation();
  // The opening centre in the middle of the visible part (padding is the
  // camera's own: later easeTo calls pass theirs).
  if (pad) map.jumpTo({ center: opts.view.center, padding: pad });
  const ready = new Promise((resolve) => { if (map.isStyleLoaded()) resolve(); else map.once('load', resolve); });

  // -- spin: Home only, while idle; the first touch, drag or wheel stops it for good.
  let stopped = opts.spin === false, frame = 0;
  const stopSpin = () => { stopped = true; if (frame) cancelAnimationFrame(frame); frame = 0; };
  const spinning = () => shouldSpin({ mode: opts.mode, projection, desktop: desktopPointer(), reducedMotion: motionReduced(), stopped });
  const step = () => {
    frame = 0;
    if (!spinning()) return;
    if (!map.isMoving()) {
      const c = map.getCenter();
      map.setCenter([c.lng + SPIN_DEG_PER_FRAME, c.lat]);
    }
    frame = requestAnimationFrame(step);
  };
  const startSpin = () => { if (!frame && spinning()) frame = requestAnimationFrame(step); };
  for (const ev of ['mousedown', 'touchstart', 'wheel', 'dragstart']) map.on(ev, stopSpin);

  // -- controls, bottom right (clear of the tiles' column): basemap, zoom, locate, globe.
  const names = Object.keys(sources);
  let select = null;
  if (names.length > 1) {
    select = el('select', { 'aria-label': 'Basemap', title: 'Basemap', class: 'globe-basemap' },
      names.map((n) => el('option', { value: n }, sources[n].label)));
    select.value = current;
    select.addEventListener('change', () => { setBasemap(select.value); if (opts.onBasemap) opts.onBasemap(select.value); });
    map.addControl(control(select, 'globe-basemap-box'), 'bottom-right');
  }
  map.addControl(new maplibregl.NavigationControl({ showCompass: false }), 'bottom-right');
  if (opts.locate) {
    const glyph = [['circle', { cx: 12, cy: 12, r: 7 }], ['circle', { cx: 12, cy: 12, r: 2.5, fill: 'currentColor' }],
      ['path', { d: 'M12 2v3M12 19v3M2 12h3M19 12h3' }]];
    const b = el('button', { type: 'button', class: 'globe-btn', title: 'Show my location', 'aria-label': 'Show my location' },
      svgIcon(glyph, 'home-locate-icon', 18));
    b.addEventListener('click', (ev) => { ev.preventDefault(); stopSpin(); opts.locate(); });
    map.addControl(control(b, 'home-locate'), 'bottom-right');
  }
  const globeBtn = el('button', { type: 'button', class: 'globe-btn globe-toggle', 'aria-pressed': 'true',
    title: 'Globe on: show the flat map instead' }, svgIcon(GLOBE_GLYPH, 'globe-icon', 18), el('span', {}, 'Globe on'));
  globeBtn.addEventListener('click', () => {
    projection = projection === 'globe' ? 'mercator' : 'globe';
    map.setProjection({ type: projection });
    const on = projection === 'globe';
    globeBtn.setAttribute('aria-pressed', String(on));
    globeBtn.title = on ? 'Globe on: show the flat map instead' : 'Globe off: show the globe';
    globeBtn.lastChild.textContent = on ? 'Globe on' : 'Globe off';
    if (on) startSpin();
  });
  map.addControl(control(globeBtn, 'globe-toggle-box'), 'bottom-right');

  /** Swap the basemap under the overlays (their layers stay as they are). */
  function setBasemap(name) {
    if (!sources[name] || name === current) return;
    current = name;
    if (select) select.value = name;
    const swap = () => {
      const above = map.getStyle().layers.map((l) => l.id).find((id) => id !== 'base');
      if (map.getLayer('base')) map.removeLayer('base');
      if (map.getSource('base')) map.removeSource('base');
      map.addSource('base', rasterSource(sources[name]));
      map.addLayer({ id: 'base', type: 'raster', source: 'base' }, above);
    };
    if (map.isStyleLoaded()) swap(); else ready.then(swap);
  }

  ready.then(startSpin);
  return {
    map, lib: maplibregl, ready, setBasemap, stopSpin,
    remove() { stopSpin(); map.remove(); },
  };
}

/** A pointer cursor over these layers' features. */
export function pointerOver(map, layers) {
  for (const id of layers) {
    map.on('mouseenter', id, () => { map.getCanvas().style.cursor = 'pointer'; });
    map.on('mouseleave', id, () => { map.getCanvas().style.cursor = ''; });
  }
}
