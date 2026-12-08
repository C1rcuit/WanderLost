/* Shared app state, the API client, and the trip write path. */

import { toast, setDayOverrides } from './util.js';

export const state = {
  config: null, trip: null, slug: null,
  map: null, pins: null, line: null, markerById: {},
  selectedDay: null, collapsed: new Set(), drag: null, framed: false,
  fx: null, // GET /api/fx: { available, base, date, rates } once loaded
  categories: null, // the category registry from GET /api/settings
  filter: null,     // map + list filters for the open trip (see filters.js)
  reveal: null,     // { slug, id }: a search hit to bring into view once that trip is drawn
  me: null,         // GET /api/me: { user, csrf, accounts, break_glass, needs_setup }
  csrf: '1',        // the session's CSRF token, sent as X-Wanderlost on writes ("1" without a session)
  access: null,     // GET /api/trips/<slug>/access for the open trip: { role, owner, acl, can_share }
};

// The trip view registers its renderer here, so lower modules (media, map,
// lists) can redraw without importing the view and creating a cycle.
let renderer = () => {};
export function onRender(fn) { renderer = fn; }
export const rerender = () => renderer();

/** Who is signed in, and the CSRF token for writes. */
export async function loadMe() {
  state.me = await api('GET', '/me');
  state.csrf = state.me.csrf;
  return state.me;
}

/* Intent prefetch (prefetch.js): a read the user is about to need, fetched
 * on hover/touch and handed to the first matching api('GET') within
 * PREFETCH_TTL ms, once. Only reads, never kept past that: an older copy is
 * dropped and the view fetches afresh. Any write empties the store. */
const PREFETCH_TTL = 10000;
const prefetched = new Map(); // path -> { at, res: Promise<Response> }

export function prefetchApi(path) {
  const hit = prefetched.get(path);
  if (hit && Date.now() - hit.at < PREFETCH_TTL) return;
  const res = fetch('/api' + path, { headers: { 'X-Wanderlost': state.csrf || '1', 'X-Purpose': 'prefetch' }, credentials: 'same-origin' });
  res.catch(() => {});
  prefetched.set(path, { at: Date.now(), res });
}

function takePrefetched(path) {
  const hit = prefetched.get(path);
  prefetched.delete(path);
  return hit && Date.now() - hit.at < PREFETCH_TTL ? hit.res.catch(() => null) : null;
}

export async function api(method, path, body, retried) {
  const headers = { 'X-Wanderlost': state.csrf || '1' };
  let payload;
  if (body instanceof Blob) {
    payload = body;
    headers['Content-Type'] = 'application/octet-stream';
  } else if (body !== undefined) {
    payload = JSON.stringify(body);
    headers['Content-Type'] = 'application/json';
  }
  if (method !== 'GET') prefetched.clear();
  let r = method === 'GET' && !retried ? await takePrefetched(path) : null;
  if (!r || !r.ok) r = await fetch('/api' + path, { method, headers, body: payload, credentials: 'same-origin' });
  if (r.status === 401) { location.href = '/login'; throw new Error('Sign in required'); }
  const data = await r.json().catch(() => ({}));
  // A stale CSRF token (a new sign-in in another tab, a server restart that
  // kept the cookie out): fetch the current one and try once more.
  if (r.status === 403 && data.code === 'csrf' && !retried && method !== 'GET') {
    await loadMe();
    return api(method, path, body, true);
  }
  if (!r.ok) {
    const err = new Error(data.error || r.statusText || 'Request failed');
    err.status = r.status; // a 409 conflict reply is read by conflict.js
    err.data = data;
    throw err;
  }
  return data;
}

export const tpath = (rest) => '/trips/' + encodeURIComponent(state.slug) + (rest || '');
export const fileUrl = (rel) => '/files/' + encodeURIComponent(state.slug) + '/' + rel.split('/').map(encodeURIComponent).join('/');
/** A photo's grid thumbnail (O2): a small derivative made by the server, or the photo itself when it has none. */
export const thumbUrl = (rel) => '/files/' + encodeURIComponent(state.slug) + '/thumb/' + rel.split('/').map(encodeURIComponent).join('/');

/** Take the trip from a write's reply (the reply itself for a trip PATCH,
 *  else its .trip) and redraw. */
export function adopt(res) {
  const trip = res.trip || res;
  if (trip && trip.merge !== undefined && !res.trip) delete trip.merge; // a trip PATCH's merge report
  state.trip = trip;
  if (state.trip) setDayOverrides(state.trip.days);
  rerender();
}

/** Run a write; on success adopt the returned trip and redraw. */
export async function write(method, path, body) {
  try {
    const res = await api(method, tpath(path), body);
    adopt(res);
    return res;
  } catch (e) {
    toast(e.message, true);
    throw e;
  }
}

export function findItem(id) {
  const t = state.trip;
  const out = [];
  const visit = (kind, o, parent) => {
    if (!o) return;
    if (o.id === id) out.push({ kind, obj: o, parent });
    if (kind === 'trip') {
      visit('photo', o.cover, o);
      (o.days || []).forEach((d) => visit('day', d, o));
      (o.ideas || []).forEach((e) => visit('entry', e, o));
      (o.flights || []).forEach((f) => visit('flight', f, o));
      (o.reservations || []).forEach((r) => visit('reservation', r, o));
      (o.documents || []).forEach((a) => visit('attachment', a, o));
      (o.checklist || []).forEach((c) => visit('todo', c, o));
      (o.expenses || []).forEach((x) => visit('expense', x, o));
    } else if (kind === 'day') {
      (o.entries || []).forEach((e) => visit('entry', e, o));
    }
    (o.photos || []).forEach((p) => visit('photo', p, o));
    if (kind !== 'trip') (o.attachments || []).forEach((a) => visit('attachment', a, o));
  };
  visit('trip', t, null);
  return out[0] || null;
}

/** Where an entry lives: { day, di } for a day, or { idea: true }. */
export function entryHome(found) {
  if (found && found.parent && Array.isArray(found.parent.entries)) {
    return { day: found.parent, di: state.trip.days.indexOf(found.parent), list: found.parent.entries };
  }
  return { idea: true, list: state.trip.ideas || [] };
}

/** Every entry of the trip with where it lives, in display order. */
export function allEntries(t) {
  const out = [];
  t.days.forEach((d, di) => d.entries.forEach((e, ei) => out.push({ e, ei, day: d, di })));
  (t.ideas || []).forEach((e, ei) => out.push({ e, ei, idea: true }));
  return out;
}

export function saveCollapsed() {
  localStorage.setItem('wl-collapsed-' + state.slug, JSON.stringify([...state.collapsed]));
}
