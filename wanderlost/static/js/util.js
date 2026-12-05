/* DOM and formatting helpers shared by every module.
 * All user text reaches the page through textContent, never as HTML. */

export const PALETTE = ['#2f6fb0', '#d0662b', '#2e9a5e', '#8a4fb8', '#c23b5a',
                        '#1f8f99', '#a8800f', '#5a6b7d', '#c74c9b', '#4a8f2a'];

export function el(tag, attrs, ...kids) {
  const n = document.createElement(tag);
  // src and srcset go last: an image starts loading the moment it has a src,
  // so loading="lazy" (and decoding, fetchpriority) set after it came too
  // late and every "lazy" photo downloaded at once (perf pass, Dec 4).
  const entries = Object.entries(attrs || {});
  entries.sort((a, b) => LATE_ATTRS.has(a[0]) - LATE_ATTRS.has(b[0]));
  for (const [k, v] of entries) {
    if (v == null || v === false) continue;
    if (k === 'class') n.className = v;
    else if (k.startsWith('on')) n.addEventListener(k.slice(2), v);
    else if (k === 'dataset') Object.assign(n.dataset, v);
    else if (k === 'value') n.value = v;
    else n.setAttribute(k, v === true ? '' : v);
  }
  for (const c of kids.flat(Infinity)) {
    if (c == null || c === false || c === '') continue;
    n.append(c instanceof Node ? c : String(c));
  }
  return n;
}

const LATE_ATTRS = new Set(['srcset', 'src']);

/* Static files the page loads by URL. index.html carries their fingerprinted
 * URLs (<meta name="wl-assets">, made by the server), which the browser may
 * keep for a year; the plain /static/ URL is the fallback (always works,
 * revalidated each time). */
let assetMap = null;
export function pageAssets() {
  if (!assetMap) {
    try { assetMap = JSON.parse(document.querySelector('meta[name="wl-assets"]').content); } catch (e) { assetMap = {}; }
    assetMap.files = assetMap.files || {};
    assetMap.routes = assetMap.routes || {};
  }
  return assetMap;
}
export const assetUrl = (rel) => pageAssets().files[rel] || '/static/' + rel;

/** Leaflet (window.L), loaded on first use: only the map views need it, so
 *  the Trips list and the Home and Flights globes no longer download it.
 *  Resolves once L is ready; a failure rejects and the next call retries. */
let leafletLoading = null;
export function loadLeaflet() {
  if (window.L) return Promise.resolve(window.L);
  if (!leafletLoading) {
    leafletLoading = new Promise((resolve, reject) => {
      if (!document.querySelector('link[data-leaflet]')) {
        // before app.css, as it was in index.html: the app's rules override Leaflet's
        const css = el('link', { rel: 'stylesheet', href: assetUrl('vendor/leaflet/leaflet.css'), 'data-leaflet': '' });
        const first = document.head.querySelector('link[rel="stylesheet"]');
        if (first) first.before(css); else document.head.append(css);
      }
      const s = el('script', { src: assetUrl('vendor/leaflet/leaflet.js') });
      s.onload = () => (window.L ? resolve(window.L) : reject(new Error('Leaflet did not load')));
      s.onerror = () => reject(new Error('Leaflet did not load'));
      document.head.append(s);
    }).catch((e) => { leafletLoading = null; throw e; });
  }
  return leafletLoading;
}

const SVG = 'http://www.w3.org/2000/svg';

/** A decorative 24px line glyph in the app's icon style (no fill, a 1.8
 *  stroke in currentColor, round caps and joins). `shapes` is a list of
 *  [tag, attributes]; the control carrying it supplies the accessible name. */
export function svgIcon(shapes, cls, size) {
  const svg = document.createElementNS(SVG, 'svg');
  for (const [k, v] of Object.entries({ class: cls || 'icon', viewBox: '0 0 24 24', width: size || 22, height: size || 22, fill: 'none',
    stroke: 'currentColor', 'stroke-width': 1.8, 'stroke-linecap': 'round', 'stroke-linejoin': 'round',
    'aria-hidden': 'true', focusable: 'false' })) svg.setAttribute(k, v);
  for (const [tag, attrs] of shapes) {
    const n = document.createElementNS(SVG, tag);
    for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
    svg.append(n);
  }
  return svg;
}

/** Replace a node's children; arrays are flattened, null/false skipped. */
export function fill(node, ...kids) {
  node.replaceChildren();
  for (const c of kids.flat(Infinity)) {
    if (c == null || c === false || c === '') continue;
    node.append(c instanceof Node ? c : String(c));
  }
  return node;
}

export const $ = (sel, root) => (root || document).querySelector(sel);
export const btn = (label, onclick, cls, title) =>
  el('button', { type: 'button', class: 'btn ' + (cls || ''), onclick, title }, label);

export function toast(msg, bad) {
  const t = $('#toast');
  t.textContent = msg;
  t.className = 'show' + (bad ? ' bad' : '');
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { t.className = ''; }, bad ? 6000 : 2500);
}

export function fmtDate(s) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(s || '');
  if (!m) return s || '';
  const d = new Date(Date.UTC(+m[1], +m[2] - 1, +m[3]));
  return d.toLocaleDateString(undefined, { weekday: 'short', day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' });
}
export function fmtDateTime(s) {
  const m = /^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})/.exec(s || '');
  return m ? fmtDate(m[1]) + ' ' + m[2] : (s || '');
}
export function fmtRange(a, b) {
  if (a && b) return fmtDate(a) + ' – ' + fmtDate(b);
  return fmtDate(a || b);
}
export function fmtSize(n) {
  if (n == null) return '';
  if (n < 1024) return n + ' B';
  if (n < 1048576) return (n / 1024).toFixed(0) + ' KB';
  return (n / 1048576).toFixed(1) + ' MB';
}
export function addDays(s, n) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(s || '');
  if (!m) return '';
  const d = new Date(Date.UTC(+m[1], +m[2] - 1, +m[3] + n));
  return d.toISOString().slice(0, 10);
}
const MONEY = new Intl.NumberFormat(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2, useGrouping: true });
/** 1234.5 -> "1,234.50" (separators follow the browser's locale). */
export const fmtMoney = (n) => MONEY.format(n);
/** An amount as typed in the editor: plain decimals, no separators. */
export function amountInput(n) {
  if (typeof n !== 'number') return '';
  return Math.round(n * 100) / 100 === n ? n.toFixed(2) : String(n);
}
/** Sum expenses per currency in whole cents (no float drift). Status "paid" counts towards paid. */
export function budgetTotals(expenses) {
  const by = new Map();
  for (const x of expenses) {
    const cur = x.currency || 'USD';
    if (!by.has(cur)) by.set(cur, { total: 0, paid: 0, count: 0, unpriced: 0 });
    const b = by.get(cur);
    b.count++;
    if (typeof x.amount !== 'number') { b.unpriced++; continue; }
    const cents = Math.round(x.amount * 100);
    b.total += cents;
    if ((x.status || '').trim().toLowerCase() === 'paid') b.paid += cents;
  }
  return [...by.entries()].map(([cur, b]) => ({ cur, total: b.total / 100, paid: b.paid / 100, count: b.count, unpriced: b.unpriced }));
}
/** After a redraw, put keyboard focus back on the matching control. */
export function refocus(selector, fallback) {
  let n = document.querySelector(selector);
  if (!n || n.disabled) n = fallback ? document.querySelector(fallback) : null;
  if (n) n.focus();
}
export const hasCoords = (e) => typeof e.lat === 'number' && typeof e.lng === 'number';
/** A day's colour override (set in the day's Edit menu) is a #rrggbb string
 *  on the day record; anything else means the automatic palette colour. */
export const validColor = (v) => (typeof v === 'string' && /^#[0-9a-fA-F]{6}$/.test(v) ? v.toLowerCase() : null);
let dayOverrides = [];
/** Refresh the overrides from a trip's days. Called whenever a trip loads
 *  or is saved, so everything coloured by day — pins, chips, headers, the
 *  travel-order lines — resolves through dayColor: one source of truth. */
export const setDayOverrides = (days) => {
  dayOverrides = (days || []).map((d) => validColor(d && d.color));
};
export const dayColor = (i) => dayOverrides[i] || PALETTE[i % PALETTE.length];

/** Category labels whose name is not in the registry. Mirrors settings.NEUTRAL_COLOR. */
export const NEUTRAL_COLOR = '#8a929b';
/** Ideas have no day: their pins are this muted grey, unlike any day colour. */
export const IDEA_COLOR = NEUTRAL_COLOR;
/** The one rule for a pin's colour (map pins, the pins-in-view list, popups
 *  and the list's numbers): the colour of the entry's DAY, or IDEA_COLOR
 *  for an idea. where = { di } (day index) | { idea: true }. The category
 *  never colours a pin. */
export const pinColor = (where) => (where && where.idea ? IDEA_COLOR : dayColor(where.di));

/** The Google Maps directions link for an entry (a universal Maps URL —
 *  no API key): the entry's coordinates when it has them, else its address
 *  (with the name the map knows, or the title) as a text destination, else
 *  null — nothing to direct to. Google Maps starts the route from the
 *  user's own location, which is what you want on the road. */
export function directionsUrl(e) {
  if (!e) return null;
  if (hasCoords(e)) return 'https://www.google.com/maps/dir/?api=1&destination=' + e.lat + ',' + e.lng;
  const addr = (e.address || '').trim();
  if (!addr) return null;
  const name = (e.place_name || e.title || '').trim();
  return 'https://www.google.com/maps/dir/?api=1&destination=' + encodeURIComponent(name ? name + ' ' + addr : addr);
}

/* A right-turn arrow, in the app's line style. */
const DIRECTIONS_GLYPH = [['path', { d: 'M5 20v-8a4 4 0 0 1 4-4h9' }], ['path', { d: 'm14 4 4 4-4 4' }]];

/** The small directions button for an entry card or a pin info box: an
 *  external link opening in a new tab, or null when the entry has neither
 *  coordinates nor an address. */
export function directionsLink(e) {
  const url = directionsUrl(e);
  if (!url) return null;
  return el('a', { class: 'dir-link', href: url, target: '_blank', rel: 'noopener',
    title: 'Directions in Google Maps', 'aria-label': 'Directions in Google Maps' },
    svgIcon(DIRECTIONS_GLYPH, 'dir-icon', 17));
}
/** The registry colour for a category name (case-insensitive), else neutral:
 *  used for category labels and filter chips, never for pins.
 *  Mirrors category_color() in wanderlost/settings.py. */
export function categoryColor(categories, name) {
  const key = (name || '').trim().toLowerCase();
  const hit = (categories || []).find((c) => c.name.toLowerCase() === key);
  return hit ? hit.color : NEUTRAL_COLOR;
}
/** Text colour on a coloured background: white at 4.5:1 contrast or
 *  better, else black. (theme.js re-exports this as accentInk.) */
export function inkOn(hex) {
  const chan = (i) => {
    const c = parseInt(hex.slice(i, i + 2), 16) / 255;
    return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  };
  const lum = 0.2126 * chan(1) + 0.7152 * chan(3) + 0.0722 * chan(5);
  return 1.05 / (lum + 0.05) >= 4.5 ? '#ffffff' : '#000000';
}
/** "1.2 km" / "350 m". */
export function fmtDistance(m) {
  if (typeof m !== 'number') return '';
  return m >= 1000 ? (m / 1000).toFixed(m >= 10000 ? 0 : 1) + ' km' : Math.round(m) + ' m';
}

export function safeLink(url) {
  if (!url) return null;
  if (!/^https?:\/\//i.test(url)) return el('span', {}, url);
  return el('a', { href: url, target: '_blank', rel: 'noopener noreferrer' }, 'Link');
}
