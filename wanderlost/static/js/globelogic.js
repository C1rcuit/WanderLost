/* Pure logic for the Home and Flights globes (globe.js): the MapLibre style
 * built from the shared basemap registry, great-circle routes, the GeoJSON
 * the globes draw, and the views they open on. No DOM, no network, no
 * MapLibre — tested under gjs (tests/test_globe.py). Coordinates here are
 * GeoJSON order, [lng, lat], unless a name says otherwise. */

/** Home opens facing the Atlantic (the prototype's view): no "fit all pins"
 *  on a globe, where the far side is hidden anyway. */
export const HOME_VIEW = { center: [-28, 32], zoom: 1.7 };
/** Flights opens a little closer, facing the selected set's airports. */
export const FLIGHTS_ZOOM = 1.9;
/** A tapped flight is framed at this zoom, centred on its route. */
export const ROUTE_ZOOM = 2.6;
/** The idle spin, in degrees of longitude per animation frame. */
export const SPIN_DEG_PER_FRAME = 0.025;

/** The zoom to open at, centred on latitude `lat`, in a map box of width x
 *  height CSS pixels: `zoom`, or less when the whole globe would not fit
 *  (about 90% of the shorter side), so a phone sees one whole globe too.
 *  MapLibre's globe is at most 512 * 2^zoom / (pi * cos(lat)) pixels across:
 *  it grows away from the equator, keeping the scale at the centre. */
export function fitZoom(width, height, zoom, lat = 0) {
  const side = Math.min(width || 0, height || 0);
  if (!(side > 0)) return zoom;
  const c = Math.max(0.2, Math.cos(rad(Math.min(85, Math.abs(lat)))));
  return Math.min(zoom, Math.log2((side * 0.9 * Math.PI * c) / 512));
}

/** Above this map width (CSS px; the layout's own 900px narrow breakpoint)
 *  the globe opens on the desktop rule below; at or under it, fitZoom as
 *  always (phones, portrait or landscape, keep their opening frame). */
export const DESKTOP_MIN_WIDTH = 901;
/** On a desktop the globe opens filling the shorter side of the map's
 *  visible area (owner, Dec 9: 1.7 left it small in empty space at 1080p,
 *  1440p and 4K). */
export const DESKTOP_FILL = 1.0;

/** The zoom to open at in a map box of width x height: fitZoom's on a
 *  narrow box; on a desktop the zoom at which the globe spans DESKTOP_FILL
 *  of the shorter side of the visible part (the box less `pad`, the
 *  {left, right, top, bottom} the camera keeps clear), never further out
 *  than fitZoom would open. */
export function openZoom(width, height, zoom, lat = 0, pad = null) {
  const narrow = fitZoom(width, height, zoom, lat);
  if (!(width >= DESKTOP_MIN_WIDTH)) return narrow;
  const p = pad || {};
  const w = width - (p.left || 0) - (p.right || 0);
  const h = height - (p.top || 0) - (p.bottom || 0);
  const side = Math.min(w, h);
  if (!(side > 0)) return narrow;
  const c = Math.max(0.2, Math.cos(rad(Math.min(85, Math.abs(lat)))));
  return Math.max(narrow, Math.log2((side * DESKTOP_FILL * Math.PI * c) / 512));
}

/** The prototype's space and atmosphere around the globe. */
export const SKY = {
  'sky-color': '#0b1026',
  'horizon-color': '#3d5a80',
  'fog-color': '#0b1026',
  'atmosphere-blend': ['interpolate', ['linear'], ['zoom'], 0, 1, 5, 1, 7, 0],
};

/** Route colours, from the app palette (util.js PALETTE 0, 3 and 1): the
 *  same in every theme, as the trip colours are. */
export const ROUTE_COLORS = { upcoming: '#2f6fb0', past: '#8a4fb8', selected: '#d0662b' };

/** A raster source for one basemap (an entry of basemaps.js basemapList).
 *  MapLibre has no {s} subdomain placeholder, so a URL with one is spread
 *  over a, b and c. Esri's {z}/{y}/{x} order needs nothing: the URL says it. */
export function rasterSource(b) {
  const url = String(b.url || '');
  const tiles = url.includes('{s}') ? ['a', 'b', 'c'].map((s) => url.replace('{s}', s)) : [url];
  return { type: 'raster', tiles, tileSize: 256, maxzoom: b.max_native_zoom || 19, attribution: b.attribution || '' };
}

/** The whole MapLibre style: one raster basemap under the sky. */
export function rasterStyle(b, projection) {
  return {
    version: 8,
    projection: { type: projection === 'mercator' ? 'mercator' : 'globe' },
    sources: { base: rasterSource(b) },
    layers: [{ id: 'base', type: 'raster', source: 'base' }],
    sky: SKY,
  };
}

/* -- great circles ------------------------------------------------------ */

const rad = (d) => (d * Math.PI) / 180;
const deg = (r) => (r * 180) / Math.PI;

function toVec([lng, lat]) {
  const la = rad(lat), lo = rad(lng);
  return [Math.cos(la) * Math.cos(lo), Math.cos(la) * Math.sin(lo), Math.sin(la)];
}

function toLngLat([x, y, z]) {
  return [deg(Math.atan2(y, x)), deg(Math.atan2(z, Math.hypot(x, y)))];
}

/** Points along the great circle from a to b ([lng, lat] each), by slerp,
 *  `steps` segments. Longitudes are unwrapped (they may pass ±180) so a
 *  route over the Pacific is one unbroken line, not a jump round the world. */
export function greatCircle(a, b, steps = 90) {
  const va = toVec(a), vb = toVec(b);
  const dot = Math.min(1, Math.max(-1, va[0] * vb[0] + va[1] * vb[1] + va[2] * vb[2]));
  const omega = Math.acos(dot);
  if (omega < 1e-6) return [a.slice(), b.slice()];
  const out = [];
  for (let i = 0; i <= steps; i++) {
    const t = i / steps;
    const s1 = Math.sin((1 - t) * omega) / Math.sin(omega);
    const s2 = Math.sin(t * omega) / Math.sin(omega);
    const p = toLngLat([va[0] * s1 + vb[0] * s2, va[1] * s1 + vb[1] * s2, va[2] * s1 + vb[2] * s2]);
    if (out.length) {
      const prev = out[out.length - 1][0];
      while (p[0] - prev > 180) p[0] -= 360;
      while (p[0] - prev < -180) p[0] += 360;
    }
    out.push(p);
  }
  return out;
}

/** The point halfway along the great circle from a to b, as [lng, lat]
 *  with lng in [-180, 180]. */
export function midpoint(a, b) {
  const p = greatCircle(a, b, 2)[1];
  return [((p[0] + 540) % 360) - 180, p[1]];
}

/** The centre of some [lng, lat] points on the sphere (their mean vector),
 *  or null when there are none (or they cancel out). */
export function centroid(points) {
  let x = 0, y = 0, z = 0;
  for (const p of points) { const v = toVec(p); x += v[0]; y += v[1]; z += v[2]; }
  if (!points.length || Math.hypot(x, y, z) < 1e-9) return null;
  return toLngLat([x, y, z]);
}

/** Angle in degrees between two [lng, lat] points. */
export function angleDeg(a, b) {
  const va = toVec(a), vb = toVec(b);
  return deg(Math.acos(Math.min(1, Math.max(-1, va[0] * vb[0] + va[1] * vb[1] + va[2] * vb[2]))));
}

/** How Home faces a trip ("on a trip"): its pins' centre, and the bounds to
 *  fit when they are close enough together to frame ([[w, s], [e, n]]);
 *  bounds is null for a trip spread over a hemisphere, which is shown from
 *  above its centre instead. Null without pins. */
export function tripFocus(points, spreadDeg = 30) {
  const c = centroid(points);
  if (!c) return null;
  if (points.some((p) => angleDeg(c, p) > spreadDeg)) return { center: c, bounds: null };
  // Longitudes relative to the centre, so a trip across ±180 frames tightly.
  const lngs = points.map((p) => c[0] + ((((p[0] - c[0]) % 360) + 540) % 360) - 180);
  const lats = points.map((p) => p[1]);
  return { center: c, bounds: [[Math.min(...lngs), Math.min(...lats)], [Math.max(...lngs), Math.max(...lats)]] };
}

/** A circle of `metres` around { lat, lng }, as a GeoJSON polygon ring
 *  (the accuracy of your position). */
export function circleRing(at, metres, steps = 48) {
  const d = Math.max(0, metres || 0) / 6371008.8; // angular radius
  const lat = rad(at.lat), lng = rad(at.lng);
  const ring = [];
  for (let i = 0; i <= steps; i++) {
    const brg = (2 * Math.PI * i) / steps;
    const la = Math.asin(Math.sin(lat) * Math.cos(d) + Math.cos(lat) * Math.sin(d) * Math.cos(brg));
    const lo = lng + Math.atan2(Math.sin(brg) * Math.sin(d) * Math.cos(lat), Math.cos(d) - Math.sin(lat) * Math.sin(la));
    ring.push([deg(lo), deg(la)]);
  }
  return ring;
}

/* -- the features the globes draw --------------------------------------- */

const collection = (features) => ({ type: 'FeatureCollection', features });

/** Home's pins: every trip's entries with coordinates, coloured per trip.
 *  colorOf(tripIndex) gives the colour. Returns { data, refs }: each
 *  feature's numeric `id` property indexes refs, which holds { ti, di, ei }
 *  (trip, day and entry index) so a tap finds its entry without putting
 *  any trip text into the map's style. */
export function pinFeatures(trips, colorOf) {
  const features = [], refs = [];
  (trips || []).forEach((t, ti) => (t.days || []).forEach((d, di) => (d.entries || []).forEach((e, ei) => {
    if (typeof e.lat !== 'number' || typeof e.lng !== 'number') return;
    features.push({ type: 'Feature', geometry: { type: 'Point', coordinates: [e.lng, e.lat] },
      properties: { id: refs.length, color: colorOf(ti) } });
    refs.push({ ti, di, ei });
  })));
  return { data: collection(features), refs };
}

/** [lng, lat] of an airport row (GET /api/flightlog "airports"), or null. */
export function airportAt(airports, code) {
  const a = (airports || {})[code];
  return a && typeof a.lat === 'number' && typeof a.lng === 'number' ? [a.lng, a.lat] : null;
}

/** Can this flight be drawn (both airports have coordinates)? */
export const mappable = (f, airports) => !!(airportAt(airports, f.origin) && airportAt(airports, f.destination));

/** One great-circle line per drawable flight in `flights` (one set:
 *  upcoming or previous), with { key, color, selected } properties. */
export function routeFeatures(flights, airports, which, selectedKey, steps = 90) {
  const color = which === 'past' ? ROUTE_COLORS.past : ROUTE_COLORS.upcoming;
  return collection((flights || []).filter((f) => mappable(f, airports)).map((f) => ({
    type: 'Feature',
    geometry: { type: 'LineString', coordinates: greatCircle(airportAt(airports, f.origin), airportAt(airports, f.destination), steps) },
    properties: { key: f.key, color, selected: f.key === selectedKey },
  })));
}

/** The endpoint airports of the drawable flights in a set, each once. */
export function airportFeatures(flights, airports) {
  const codes = [];
  for (const f of flights || []) {
    if (!mappable(f, airports)) continue;
    for (const c of [f.origin, f.destination]) if (!codes.includes(c)) codes.push(c);
  }
  return collection(codes.map((code) => ({ type: 'Feature', geometry: { type: 'Point', coordinates: airportAt(airports, code) },
    properties: { code } })));
}

/** Where a flight's route is framed: its great-circle midpoint. Null when
 *  either airport has no coordinates. */
export function routeView(f, airports) {
  const a = airportAt(airports, f.origin), b = airportAt(airports, f.destination);
  return a && b ? { center: midpoint(a, b), zoom: ROUTE_ZOOM } : null;
}

/** Where Flights faces for a set: its airports' centre, else the Atlantic. */
export function setView(flights, airports) {
  const pts = airportFeatures(flights, airports).features.map((f) => f.geometry.coordinates);
  return { center: centroid(pts) || HOME_VIEW.center.slice(), zoom: FLIGHTS_ZOOM };
}

/** Does the globe spin? Only Home, only as a globe, only on a desktop
 *  pointer, never under prefers-reduced-motion, and never once stopped. */
export function shouldSpin({ mode, projection, desktop, reducedMotion, stopped }) {
  return mode === 'home' && projection === 'globe' && !!desktop && !reducedMotion && !stopped;
}
