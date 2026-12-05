/* Global search: the box in the top bar (index.html, #search) and its
 * results panel. GET /api/search?q= answers hits grouped by trip; choosing
 * one opens that trip and brings the hit into view with the same reveal as
 * a map pin's "Show in list" (the entry, day or card lands visibly and
 * pulses). All result text reaches the page through textContent. */

import { el, fill, fmtDate, fmtRange, $ } from './util.js';
import { state, api } from './state.js';

const MIN = 2;
const DELAY = 250; // ms after the last keystroke
const FIELD_WORDS = {
  name: 'name', summary: 'summary', notes: 'notes', title: 'title', place_name: 'place', locality: 'town',
  address: 'address', description: 'description', tags: 'tags', category: 'category', confirmation: 'confirmation',
  airline: 'airline', flight_number: 'flight number', from_airport: 'from', to_airport: 'to', seat: 'seat',
  kind: 'type', provider: 'booked with',
};

let panel = null;
let timer = 0;
let seq = 0;

/** Where a hit sits in its trip, in words. */
export function hitContext(h) {
  if (h.kind === 'trip') return 'Trip';
  if (h.kind === 'flight') return 'Flight';
  if (h.kind === 'reservation') return 'Reservation';
  if (h.kind === 'entry' && !h.day_id) return 'Idea';
  const day = 'Day ' + (h.day_index + 1) + (h.date ? ' · ' + fmtDate(h.date) : '');
  return h.kind === 'day' ? day : day + ' · entry';
}

/** Open the trip and reveal the hit there. trip.js consumes state.reveal
 *  once the trip has been drawn. */
export function openHit(slug, h) {
  close();
  state.reveal = { slug, id: h.kind === 'trip' ? null : h.id };
  const target = '#/trip/' + encodeURIComponent(slug);
  if (state.slug === slug && location.hash === target) import('./trip.js').then((m) => m.showTrip(slug)); // loaded: the trip is open
  else location.hash = target;
}

function snippetNode(h) {
  const [a, b] = h.match || [0, 0];
  const s = h.snippet || '';
  return el('span', { class: 'hit-snippet' },
    el('span', { class: 'hit-field' }, (FIELD_WORDS[h.field] || h.field) + ': '),
    s.slice(0, a), el('mark', {}, s.slice(a, b)), s.slice(b));
}

function results(data) {
  if (!data.trips.length) return el('p', { class: 'muted small pad-s' }, 'Nothing matches “' + data.query + '”.');
  const groups = data.trips.map((g) => el('section', { class: 'hit-group' },
    el('h3', {}, el('span', {}, g.name), el('span', { class: 'muted small' }, ' ', fmtRange(g.start_date, g.end_date),
      ' · ', g.count + (g.count === 1 ? ' match' : ' matches'))),
    el('ul', {}, g.hits.map((h) => el('li', {},
      el('button', { type: 'button', class: 'hit', onclick: () => openHit(g.slug, h) },
        el('span', { class: 'hit-title' }, h.title, el('span', { class: 'muted small' }, ' · ', hitContext(h))),
        snippetNode(h)))))));
  return [groups, data.truncated ? el('p', { class: 'muted small pad-s' },
    'Showing the first ' + data.trips.reduce((n, g) => n + g.hits.length, 0) + ' of ' + data.total + ' matches; type more to narrow it.') : null];
}

function open(...kids) {
  if (!panel) {
    panel = el('div', { class: 'search-panel', id: 'search-results', role: 'region', 'aria-label': 'Search results' });
    panel.addEventListener('keydown', onPanelKey);
    document.body.append(panel);
    document.addEventListener('pointerdown', onOutside, true);
  }
  fill(panel, kids);
  $('#search-q').setAttribute('aria-expanded', 'true');
}

export function close() {
  clearTimeout(timer);
  seq++;
  if (!panel) return;
  panel.remove();
  panel = null;
  document.removeEventListener('pointerdown', onOutside, true);
  const q = $('#search-q');
  if (q) q.setAttribute('aria-expanded', 'false');
}

function onOutside(e) {
  if (panel && !panel.contains(e.target) && !$('#search').contains(e.target)) close();
}

const hits = () => (panel ? [...panel.querySelectorAll('.hit')] : []);

function onPanelKey(e) {
  const list = hits();
  const i = list.indexOf(document.activeElement);
  if (e.key === 'ArrowDown' && i >= 0) { e.preventDefault(); (list[i + 1] || list[i]).focus(); }
  else if (e.key === 'ArrowUp') { e.preventDefault(); if (i > 0) list[i - 1].focus(); else $('#search-q').focus(); }
  else if (e.key === 'Escape') { close(); $('#search-q').focus(); }
}

async function run(q) {
  const mine = ++seq;
  try {
    const data = await api('GET', '/search?q=' + encodeURIComponent(q));
    if (mine === seq) open(results(data));
  } catch (e) {
    if (mine === seq) open(el('p', { class: 'error small pad-s' }, e.message));
  }
}

/** Wire up the box in the top bar. */
export function setupSearch() {
  const form = $('#search');
  const input = $('#search-q');
  if (!form || !input) return;
  form.hidden = false;
  input.addEventListener('input', () => {
    clearTimeout(timer);
    const q = input.value.trim();
    if (q.length < MIN) { close(); return; }
    timer = setTimeout(() => run(q), DELAY);
  });
  form.addEventListener('submit', (e) => {
    e.preventDefault();
    clearTimeout(timer);
    const q = input.value.trim();
    if (q.length >= MIN) run(q);
  });
  input.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') { if (panel) close(); else input.value = ''; }
    else if (e.key === 'ArrowDown' && hits().length) { e.preventDefault(); hits()[0].focus(); }
  });
  // "/" focuses the box from anywhere outside a text field.
  document.addEventListener('keydown', (e) => {
    if (e.key !== '/' || e.ctrlKey || e.metaKey || e.altKey) return;
    const t = e.target;
    if (t.closest && t.closest('input, textarea, select, [contenteditable="true"]')) return;
    if (document.querySelector('.modal-back')) return; // a dialog is open
    e.preventDefault();
    input.focus();
    input.select();
  });
}
