/* Map pin decluttering: which pins are full-size, which shrink to dots, and
 * what a tap on a pin does. Pure functions, no DOM or Leaflet, so the rules
 * can be reviewed and tested on their own (map.js feeds them screen pixels).
 *
 * Tiers. A pin's tier comes from its entry's category in the registry
 * (settings.json "categories", each with a "pin" kind): "hotel", "airport"
 * or "station" are IMPORTANT and always drawn full-size with an icon; ""
 * (or a category not in the registry) is a regular numbered pin. Ideas are
 * always regular. Titles are never looked at.
 *
 * Declutter. Pins are placed greedily in a fixed order: a forced pin (the
 * one whose info box is open) first, then important pins, then the focused
 * day's pins before dimmed ones, then travel order. Important and forced
 * pins are always full. A regular pin is full only if its box, grown by
 * MARGIN on every side, overlaps no box already placed full; otherwise it is
 * a dot. Dots take no space. The input is in world pixels at the current
 * zoom (map.project), so the answer depends on the zoom only, not on panning.
 *
 * Taps. A pin tap (tapAction) opens the info box when the pin has room;
 * zooms in, centred on it, when zooming would give it room; and fans the
 * bunch out when the pins at that spot sit too close to separate even at
 * the map's highest zoom (identical coordinates), so no stack is ever a dead
 * end. */

export const PIN_KINDS = ['', 'hotel', 'airport', 'station']; // mirrors settings.PIN_KINDS
export const IMPORTANT = new Set(['hotel', 'airport', 'station']);

export const FULL = 28;        // a full round pin, px
export const HOTEL_W = 46;     // the hotel pin's rounded rectangle (home icon + number)
export const DOT = 14;         // a shrunken pin's dot
export const MARGIN = 4;       // clearance a regular pin needs around it to be drawn full
export const OVERLAP = 18;     // centres closer than this cover each other: a stack
export const MAX_ZOOM_STEP = 4; // Leaflet animates zooms of up to 4 levels
export const FAN_SPACING = 34;  // centre-to-centre spacing of fanned-out pins

/** The tier of an entry's pin: 'hotel' | 'airport' | 'station' | 'regular'.
 *  categories: the registry [{name, color, pin}]; idea: an Ideas entry. */
export function tierOf(entry, categories, idea) {
  if (idea) return 'regular';
  const key = ((entry && entry.category) || '').trim().toLowerCase();
  if (!key) return 'regular';
  const cat = (categories || []).find((c) => (c.name || '').toLowerCase() === key);
  return cat && IMPORTANT.has(cat.pin) ? cat.pin : 'regular';
}

/** A pin's full-size box [width, height] for its tier. */
export function fullSize(tier) {
  return tier === 'hotel' ? [HOTEL_W, FULL] : [FULL, FULL];
}

/** items: [{ id, x, y, tier, dim?, forced? }] in input (travel) order.
 *  Returns a Map id -> 'full' | 'dot'. Deterministic: the same items give
 *  the same answer whatever the order of equal-priority ties beyond travel
 *  order (which is the input order). */
export function declutter(items) {
  const order = items.map((it, i) => ({ it, i, w: fullSize(it.tier) }));
  const rank = (o) => (o.it.forced ? 0 : IMPORTANT.has(o.it.tier) ? 1 : o.it.dim ? 3 : 2);
  order.sort((a, b) => rank(a) - rank(b) || a.i - b.i);
  // Placed full boxes, bucketed in a coarse grid so each check is local.
  const CELL = 64;
  const grid = new Map();
  const cellsOf = (x0, y0, x1, y1, fn) => {
    for (let cx = Math.floor(x0 / CELL); cx <= Math.floor(x1 / CELL); cx++) {
      for (let cy = Math.floor(y0 / CELL); cy <= Math.floor(y1 / CELL); cy++) fn(cx + ',' + cy);
    }
  };
  const place = (b) => cellsOf(b[0], b[1], b[2], b[3], (k) => { if (!grid.has(k)) grid.set(k, []); grid.get(k).push(b); });
  const clear = (b) => {
    let ok = true;
    cellsOf(b[0], b[1], b[2], b[3], (k) => {
      if (!ok || !grid.has(k)) return;
      for (const p of grid.get(k)) if (b[0] < p[2] && p[0] < b[2] && b[1] < p[3] && p[1] < b[3]) { ok = false; return; }
    });
    return ok;
  };
  const out = new Map();
  for (const o of order) {
    const { x, y } = o.it;
    const [w, h] = o.w;
    const box = [x - w / 2, y - h / 2, x + w / 2, y + h / 2];
    const always = o.it.forced || IMPORTANT.has(o.it.tier);
    if (always || clear([box[0] - MARGIN, box[1] - MARGIN, box[2] + MARGIN, box[3] + MARGIN])) {
      out.set(o.it.id, 'full');
      place(box);
    } else {
      out.set(o.it.id, 'dot');
    }
  }
  return out;
}

const dist = (a, b) => Math.hypot(a.x - b.x, a.y - b.y);

/** The pins chained to `id` by centres closer than `within` px, with all
 *  positions scaled by `scale` (2^levels: the same pins `levels` zooms in).
 *  Returns the ids, `id` first, the rest in input order. */
export function stackOf(items, id, within, scale) {
  const s = scale || 1;
  const start = items.find((it) => it.id === id);
  if (!start) return [];
  const seen = new Set([id]);
  const queue = [start];
  while (queue.length) {
    const a = queue.shift();
    for (const b of items) {
      if (!seen.has(b.id) && dist(a, b) * s < within) { seen.add(b.id); queue.push(b); }
    }
  }
  return [id].concat(items.filter((it) => it.id !== id && seen.has(it.id)).map((it) => it.id));
}

/** What a tap on pin `id` does.
 *  items: [{ id, x, y, tier }] world px at `zoom`; form: the pin's current
 *  form ('full' | 'dot'); maxZoom: the map's highest zoom.
 *  Returns { action: 'popup' } | { action: 'zoom', zoom } | { action: 'fan', ids }.
 *
 *  - The "deep stack" is the pins still overlapping the tapped one at
 *    maxZoom: no zoom can separate them.
 *  - The nearest other pin outside the deep stack is at distance d now.
 *    A full pin with no other pin's centre under it or a dot's width from
 *    it, or a dot with room for itself full-size beside the widest pin plus
 *    MARGIN, already has room: open it (or fan, if it has a deep stack).
 *  - Otherwise zoom in by the levels that give it room (2^k * d >= need),
 *    at least 1 and at most MAX_ZOOM_STEP, up to maxZoom. At maxZoom: open
 *    it, or fan its deep stack. */
export function tapAction(items, id, form, zoom, maxZoom) {
  const me = items.find((it) => it.id === id);
  if (!me) return { action: 'popup' };
  const headroom = Math.max(0, maxZoom - zoom);
  const deep = stackOf(items, id, OVERLAP, Math.pow(2, headroom));
  const inDeep = new Set(deep);
  let d = Infinity;
  for (const it of items) if (!inDeep.has(it.id)) d = Math.min(d, dist(me, it));
  const settle = () => (deep.length > 1 ? { action: 'fan', ids: deep } : { action: 'popup' });
  // A dot needs room for itself full-size beside the widest pin, plus the
  // margin; a full pin needs no dot or pin hidden under it (its half width
  // plus a dot's radius).
  const need = form === 'dot' ? (fullSize(me.tier)[0] + HOTEL_W) / 2 + MARGIN : (fullSize(me.tier)[0] + DOT) / 2;
  if (d >= need || headroom === 0) return settle();
  const levels = d > 0 ? Math.ceil(Math.log2(need / d)) : MAX_ZOOM_STEP;
  const step = Math.max(1, Math.min(MAX_ZOOM_STEP, levels, headroom));
  return { action: 'zoom', zoom: zoom + step };
}

/** Screen offsets [{dx, dy}] for n fanned-out pins around their spot: a
 *  circle for up to 8 (the first at the top, going clockwise), else an
 *  outward spiral, with neighbours about FAN_SPACING px apart. */
export function fanOffsets(n) {
  const out = [];
  if (n <= 0) return out;
  if (n <= 8) {
    const r = Math.max(FAN_SPACING * 0.85, FAN_SPACING / (2 * Math.sin(Math.PI / Math.max(n, 2))));
    for (let i = 0; i < n; i++) {
      const a = -Math.PI / 2 + (2 * Math.PI * i) / n;
      out.push({ dx: Math.round(r * Math.cos(a)), dy: Math.round(r * Math.sin(a)) });
    }
    return out;
  }
  // Archimedean spiral r = r0 + b*theta, b chosen so turns are FAN_SPACING apart.
  const b = FAN_SPACING / (2 * Math.PI);
  let theta = 0;
  let r = FAN_SPACING;
  for (let i = 0; i < n; i++) {
    out.push({ dx: Math.round(r * Math.cos(theta - Math.PI / 2)), dy: Math.round(r * Math.sin(theta - Math.PI / 2)) });
    theta += FAN_SPACING / r;
    r = FAN_SPACING + b * theta;
  }
  return out;
}
