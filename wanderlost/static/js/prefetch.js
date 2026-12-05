/* Intent prefetch (perf pass, Dec 4; the owner's idea, in its safe form).
 *
 * When a pointer rests on a link for HOVER_MS (desktop) or a finger lands
 * on one (touchstart: phones), fetch what that view will need before the
 * click: its ES modules (<link rel="modulepreload">: fetched and parsed, not
 * run), Leaflet for the trip view, and the trip's own JSON (state.js hands
 * it to the view if it is used within 10 s, else drops it). This is the
 * instant.page technique, written for this app.
 *
 * Why not Speculation Rules: they prefetch other DOCUMENTS. Every view of
 * this app is a hash route of one page (#/trips, #/trip/<slug>), which a
 * browser treats as the same document and never speculates on; and the
 * owner's Firefox and Safari do not implement them. This module is the
 * whole mechanism in every browser.
 *
 * Safe form:
 *  - an ALLOWLIST of read-only views (ALLOW); anything else is never fetched
 *  - never a link whose URL holds a query string, or names an action (DENY:
 *    sign-out, delete, edit, admin, settings, ...), or sits inside an element
 *    with class "no-prefetch" (or is one), or opens elsewhere (target,
 *    download), or points off this page
 *  - only GETs, and the server's GET routes change nothing (sign-out is a
 *    POST form; the test suite checks the route table)
 *  - off when the browser asks to save data (Save-Data) or the connection is
 *    2G or slower
 *  - every request says X-Purpose: prefetch, and the server logs it, so the
 *    share of prefetches never followed by a visit can be measured
 */

import { pageAssets, assetUrl } from './util.js';
import { prefetchApi } from './state.js';

export const HOVER_MS = 65;

// The read-only views worth fetching ahead (hash routes of "/").
const ALLOW = [
  { re: /^#?\/?$/, route: 'home' },
  { re: /^#\/trips\/?$/, route: 'trips' },
  { re: /^#\/trip\/([^/?#]+)\/?$/, route: 'trip', api: (m) => '/trips/' + encodeURIComponent(safeDecode(m[1])) },
  { re: /^#\/flights\/?$/, route: 'flights' },
];
// Words that mark an action rather than a view, anywhere in the link.
export const DENY = /log-?out|sign-?out|log-?in|sign-?in|delete|remove|trash|purge|edit|admin|settings|account|share|export|import|upload|oidc|reset/i;

function safeDecode(s) {
  try { return decodeURIComponent(s); } catch (e) { return s; }
}

/** What to fetch ahead for a link URL ({origin, pathname, search, hash}),
 *  seen from `here` ({origin}): { route, api, key } or null (never). Pure. */
export function prefetchTarget(u, here) {
  if (!u || !here || u.origin !== here.origin) return null;
  if (u.pathname !== '/' && u.pathname !== '/index.html') return null; // the views live on "/"
  if (u.search) return null;                                            // a query string: never
  const hash = u.hash || '';
  if (hash.includes('?') || DENY.test(hash)) return null;
  for (const r of ALLOW) {
    const m = r.re.exec(hash);
    if (m) return { route: r.route, api: r.api ? r.api(m) : null, key: hash || '#/' };
  }
  return null;
}

/** Is prefetching off for this connection? (Save-Data, or 2G or slower.) Pure. */
export function saveData(conn) {
  return !!(conn && (conn.saveData || /(^|-)2g$/.test(conn.effectiveType || '')));
}

/** The link an event concerns, if it may be prefetched at all (DOM rules:
 *  class no-prefetch on it or an ancestor, target, download). */
function linkOf(ev) {
  const a = ev.target && ev.target.closest ? ev.target.closest('a[href]') : null;
  if (!a || a.closest('.no-prefetch') || a.hasAttribute('download')) return null;
  if (a.target && a.target !== '_self') return null;
  return a;
}

const done = new Map(); // key -> time of the last prefetch
const REPEAT_MS = 30000;

function addLink(attrs) {
  if (document.head.querySelector('link[href="' + CSS.escape(attrs.href) + '"]')) return;
  const l = document.createElement('link');
  for (const [k, v] of Object.entries(attrs)) l.setAttribute(k, v);
  document.head.append(l);
}

function prefetch(a) {
  if (saveData(navigator.connection)) return;
  let u;
  try { u = new URL(a.href, location.href); } catch (e) { return; }
  const t = prefetchTarget(u, location);
  if (!t || t.key === (location.hash || '#/')) return; // already here
  const last = done.get(t.key);
  if (last && Date.now() - last < REPEAT_MS) return;
  done.set(t.key, Date.now());
  for (const href of pageAssets().routes[t.route] || []) addLink({ rel: 'modulepreload', href });
  if (t.route === 'trip' && !window.L) {
    addLink({ rel: 'preload', as: 'script', href: assetUrl('vendor/leaflet/leaflet.js') });
    addLink({ rel: 'preload', as: 'style', href: assetUrl('vendor/leaflet/leaflet.css') });
  }
  if (t.api) prefetchApi(t.api);
}

export function setupPrefetch() {
  let timer = null, over = null;
  document.addEventListener('mouseover', (ev) => {
    const a = linkOf(ev);
    if (!a || a === over) return;
    over = a;
    clearTimeout(timer);
    timer = setTimeout(() => prefetch(a), HOVER_MS);
  }, { passive: true });
  document.addEventListener('mouseout', (ev) => {
    if (over && (!ev.relatedTarget || !over.contains(ev.relatedTarget))) { clearTimeout(timer); over = null; }
  }, { passive: true });
  document.addEventListener('touchstart', (ev) => {
    const a = linkOf(ev);
    if (a) prefetch(a);
  }, { passive: true, capture: true });
}
