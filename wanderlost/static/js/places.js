/* Place search in the entry editor, and the duplicate-pin check run before
 * saving a pinned entry.
 *
 * Searches go to this server (GET /api/places/search), which asks
 * OpenStreetMap Nominatim, or Google when the server has a key. They run
 * only on Enter or the Search button, never per keystroke: Nominatim's usage
 * policy forbids search-as-you-type, and it keeps Google quotas small. */

import { el, fill, btn, toast, fmtDistance } from './util.js';
import { api, state } from './state.js';

// -- duplicate check (mirrors find_duplicates() in wanderlost/places.py;
//    tests/test_places.py checks these numbers match)

export const DUPLICATE_RADIUS_M = 100;
export const NAME_EDIT_SLACK = 2;
export const FUZZY_MIN_LEN = 8;

export function normName(s) {
  s = (s || '').normalize('NFKD').replace(/\p{M}/gu, '').toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim();
  return s.replace(/^the /, '');
}

function edits(a, b, cap) {
  if (Math.abs(a.length - b.length) > cap) return cap + 1;
  let prev = Array.from({ length: b.length + 1 }, (_, j) => j);
  for (let i = 1; i <= a.length; i++) {
    const cur = [i];
    for (let j = 1; j <= b.length; j++) {
      cur.push(Math.min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a[i - 1] !== b[j - 1] ? 1 : 0)));
    }
    if (Math.min(...cur) > cap) return cap + 1;
    prev = cur;
  }
  return prev[b.length];
}

export function similarNames(a, b) {
  a = normName(a); b = normName(b);
  if (!a || !b) return false;
  if (a === b) return true;
  return Math.min(a.length, b.length) >= FUZZY_MIN_LEN && edits(a, b, NAME_EDIT_SLACK) <= NAME_EDIT_SLACK;
}

export function distanceM(lat1, lng1, lat2, lng2) {
  const p = Math.PI / 180;
  const a = Math.sin((lat2 - lat1) * p / 2) ** 2
    + Math.cos(lat1 * p) * Math.cos(lat2 * p) * Math.sin((lng2 - lng1) * p / 2) ** 2;
  return 12742000 * Math.asin(Math.sqrt(Math.min(1, a)));
}

const names = (e) => [...new Set([(e.title || '').trim(), (e.place_name || '').trim()])].filter(Boolean);
const isPoint = (e) => typeof e.lat === 'number' && typeof e.lng === 'number';

/** Pinned entries among `others` that look like the same place as `entry`. */
export function findDuplicates(entry, others) {
  if (!isPoint(entry)) return [];
  const mine = names(entry);
  const out = [];
  for (const o of others) {
    if (o.id && o.id === entry.id) continue;
    if (!isPoint(o)) continue;
    const dist = distanceM(entry.lat, entry.lng, o.lat, o.lng);
    const near = dist < DUPLICATE_RADIUS_M;
    const named = mine.some((a) => names(o).some((b) => similarNames(a, b)));
    if (near || named) out.push({ id: o.id, title: o.title || '', reason: near && named ? 'both' : (near ? 'distance' : 'name'), distance_m: Math.round(dist) });
  }
  return out;
}

// -- the search box

const ATTRIBUTION = {
  osm: 'Search by OpenStreetMap Nominatim · data © OpenStreetMap contributors (ODbL)',
  google: 'Results from Google Maps',
};

const lang = () => (navigator.language || '').replace(/[^A-Za-z0-9-]/g, '');

/** The search box for the entry editor.
 *  opts.near(): a [lat, lng] to bias towards (and measure distance from), or null.
 *  opts.nearby(): a [lat, lng] for "near this day's pins" mode, or null (hides the option).
 *  opts.onPick(place): called with the full place after the user picks a result. */
export function placeSearch(opts) {
  const input = el('input', { type: 'search', placeholder: 'Search for a place or address…', 'aria-label': 'Search for a place',
    autocomplete: 'off', enterkeyhint: 'search' });
  const near = opts.nearby ? opts.nearby() : null;
  const nearbyBox = near ? el('input', { type: 'checkbox' }) : null;
  const list = el('ul', { class: 'place-results', role: 'listbox', 'aria-label': 'Search results', hidden: true });
  const note = el('p', { class: 'muted small place-note' });
  let busy = false;

  async function run() {
    const q = input.value.trim();
    if (!q || busy) return;
    busy = true;
    go.disabled = true;
    fill(note, 'Searching…');
    const params = new URLSearchParams({ q });
    const nb = nearbyBox && nearbyBox.checked ? near : null;
    const point = nb || opts.near();
    if (point) { params.set('lat', point[0].toFixed(6)); params.set('lng', point[1].toFixed(6)); }
    if (nb) params.set('nearby', '1');
    if (lang()) params.set('lang', lang());
    try {
      const res = await api('GET', '/places/search?' + params);
      show(res);
    } catch (e) {
      list.hidden = true;
      fill(note, 'Search failed: ' + e.message);
    } finally {
      busy = false;
      go.disabled = false;
    }
  }

  function show(res) {
    fill(list);
    list.hidden = !res.results.length;
    fill(note, res.results.length ? ATTRIBUTION[res.provider] || '' : 'No places found. Try other words, or click the map below.');
    res.results.forEach((r, i) => {
      const b = el('button', { type: 'button', class: 'place-result', role: 'option', onclick: () => pick(r),
        onkeydown: (ev) => {
          const items = list.querySelectorAll('.place-result');
          if (ev.key === 'ArrowDown' && items[i + 1]) { items[i + 1].focus(); ev.preventDefault(); }
          if (ev.key === 'ArrowUp') { (items[i - 1] || input).focus(); ev.preventDefault(); }
        } },
        el('span', { class: 'place-name' }, r.name || r.address.split(',')[0] || 'Unnamed place'),
        typeof r.distance_m === 'number' ? el('span', { class: 'place-dist muted small' }, fmtDistance(r.distance_m)) : null,
        el('span', { class: 'place-addr muted small' }, r.address));
      list.append(el('li', {}, b));
    });
  }

  async function pick(r) {
    let place = r;
    if (!r.complete && r.id) {
      try {
        const d = await api('GET', '/places/details?' + new URLSearchParams({ id: r.id, lang: lang() }));
        if (d.result) place = Object.assign({}, r, d.result, { name: r.name || d.result.name });
      } catch (e) { toast('Could not load the place details: ' + e.message + '. Using the search result.', true); }
    }
    list.hidden = true;
    fill(note, 'Filled in from “' + (place.name || place.address) + '”. ' + (ATTRIBUTION[place.provider] || ''));
    opts.onPick(place);
  }

  input.addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter') { ev.preventDefault(); run(); }
    if (ev.key === 'ArrowDown') { const first = list.querySelector('.place-result'); if (first) { first.focus(); ev.preventDefault(); } }
    if (ev.key === 'Escape' && !list.hidden) { list.hidden = true; ev.stopPropagation(); }
  });
  const go = btn('Search', run, 'small');
  return el('div', { class: 'place-search' },
    el('div', { class: 'place-row' }, input, go),
    nearbyBox ? el('label', { class: 'small muted filter-check' }, nearbyBox, 'Only near this day\'s pins') : null,
    list, note);
}

/** Look up the address of a point (the reverse of search). */
export async function reverseLookup(lat, lng) {
  const res = await api('GET', '/places/reverse?' + new URLSearchParams({ lat: String(lat), lng: String(lng), lang: lang() }));
  return res.result;
}

export const placeSource = () => (state.config && state.config.place_source) || 'osm';
