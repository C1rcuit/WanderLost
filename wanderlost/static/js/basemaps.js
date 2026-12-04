/* The basemap registry, one for every map in the app (the trip map, Home,
 * a flight's detail map). The sources themselves — URL, attribution,
 * native zoom — are server config (GET /api/config "basemaps", defaults in
 * server.py, where the CSP is built from them); this module gives them
 * their names, their order and the rule for which one shows. Every source
 * is keyless. Pure except tileLayer(), which needs Leaflet (window.L). */

/** Switcher order and labels. A source the server offers that is not
 *  listed here still shows, after these, under its own key. */
export const BASEMAP_ORDER = ['streets', 'satellite', 'dark', 'topo', 'light'];
export const BASEMAP_LABELS = {
  streets: 'Streets', satellite: 'Satellite', dark: 'Dark', topo: 'Topographic', light: 'Light',
};

/** The streets layer when the config could not be read. */
export const FALLBACK_STREETS = {
  url: 'https://tile.openstreetmap.org/{z}/{x}/{y}.png',
  attribution: '&copy; OpenStreetMap contributors', max_native_zoom: 19,
};

/** The sources offered by a config, as { name: source }; always has streets. */
export function basemapSources(config) {
  const c = config || {};
  if (c.basemaps && c.basemaps.streets) return c.basemaps;
  return { streets: { url: c.tile_url || FALLBACK_STREETS.url,
    attribution: c.tile_attribution || FALLBACK_STREETS.attribution, max_native_zoom: 19 } };
}

/** The sources as an ordered list: [{ name, label, url, attribution, max_native_zoom }]. */
export function basemapList(config) {
  const src = basemapSources(config);
  const names = BASEMAP_ORDER.filter((n) => src[n]).concat(Object.keys(src).filter((n) => !BASEMAP_ORDER.includes(n)));
  return names.map((name) => Object.assign({ name, label: BASEMAP_LABELS[name] || name }, src[name]));
}

/** Which basemap shows: the chosen one if it is still offered, else the
 *  theme's (dark palettes "dark" when offered, light ones "streets"). */
export function pickBasemap(config, chosen, dark) {
  const src = basemapSources(config);
  if (chosen && src[chosen]) return chosen;
  return dark && src.dark ? 'dark' : 'streets';
}

/** A stored choice, or null; storage that throws (private mode) is no choice. */
export function readChoice(storage, key) {
  try { return (storage && storage.getItem(key)) || null; } catch (e) { return null; }
}

export function saveChoice(storage, key, name) {
  try { storage.setItem(key, name); } catch (e) { /* no memory: the choice lasts this view */ }
}

/** A Leaflet tile layer for one source (an entry of basemapList, or a
 *  source plus its name); `extra` adds Leaflet options (Home's flat
 *  fallback passes noWrap). The Home and Flights globes build MapLibre
 *  sources from the same entries (globelogic.js rasterSource). */
export function tileLayer(b, extra) {
  return window.L.tileLayer(b.url, Object.assign({ maxZoom: 19, maxNativeZoom: b.max_native_zoom || 19,
    attribution: b.attribution, className: 'tiles-' + b.name }, extra || {}));
}
