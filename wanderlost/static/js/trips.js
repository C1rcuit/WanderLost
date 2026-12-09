/* The trips list and the new-trip dialog. */

import { el, fill, btn, toast, fmtRange, $, svgIcon } from './util.js';
import { state, api } from './state.js';
import { modal, form } from './ui.js';
import { teardownMap } from './map.js';
import { importButton } from './transfer.js';
import { tripStats, statsStrip, localToday } from './stats.js';
import { roleLabel } from './accounts.js';
import { tripSections, readFolded, setFolded } from './tripslogic.js';

const CHEVRON = [['path', { d: 'm6 9 6 6 6-6' }]];
const EMPTY = { upcoming: 'Nothing upcoming or under way.', archived: 'No past trips yet.' };

export function tripFields() {
  return [
    { key: 'name', label: 'Trip name', wide: true },
    { key: 'start_date', label: 'Start date', type: 'date' },
    { key: 'end_date', label: 'End date', type: 'date' },
    { key: 'summary', label: 'Summary', wide: true },
    { key: 'notes', label: 'Notes', type: 'textarea', wide: true, rows: 4 },
  ];
}

function newTrip() {
  const f = form(tripFields(), {});
  modal('New trip', f.node, [
    { label: 'Cancel', class: 'ghost', onclick: () => true },
    { label: 'Create trip', class: 'primary', onclick: async () => {
      try {
        const t = await api('POST', '/trips', f.read());
        location.hash = '#/trip/' + t.slug;
      } catch (e) { toast(e.message, true); return false; }
    } },
  ]);
}

export async function showTrips() {
  teardownMap();
  state.trip = null; state.slug = null;
  $('#crumb').textContent = '';
  document.title = 'WanderLost';
  const app = $('#app');
  app.className = 'page';
  let trips;
  try { trips = (await api('GET', '/trips')).trips; } catch (e) {
    fill(app, el('p', { class: 'pad error' }, e.message)); return;
  }
  const head = el('div', { class: 'page-head' }, el('h1', {}, 'Trips'),
    el('span', { class: 'spacer' }), importButton(), btn('+ New trip', newTrip, 'primary'));
  if (!trips.length) {
    fill(app, head, el('div', { class: 'empty' },
      el('p', {}, 'No trips yet. Create one, or add the fictional sample trip to look around.'),
      el('div', { class: 'row' }, btn('+ New trip', newTrip, 'primary'), importButton(),
        btn('Add sample trip', async () => {
          try { const t = await api('POST', '/sample'); location.hash = '#/trip/' + t.slug; } catch (e) { toast(e.message, true); }
        }))));
    return;
  }
  const strip = el('div', { class: 'stats-slot', 'aria-live': 'polite' });
  const folded = readFolded(localStorage);
  fill(app, head, strip, ...tripSections(trips, localToday()).map((sec) => tripSection(sec, folded.includes(sec.id))));
  loadStats(strip, trips);
}

/** One collapsible section: a header (name + count) that folds it, and the
 *  trip cards in the section's order. The choice is remembered per browser. */
function tripSection(sec, isFolded) {
  const bodyId = 'trip-section-' + sec.id;
  const toggle = el('button', { type: 'button', class: 'trip-section-toggle', 'aria-expanded': String(!isFolded),
    'aria-controls': bodyId },
    el('span', { class: 'trip-section-title' }, sec.title),
    el('span', { class: 'chip trip-section-count' }, String(sec.count)),
    el('span', { class: 'grow' }), svgIcon(CHEVRON, 'trip-section-chev', 20));
  const bodyNode = el('div', { class: 'trip-section-body', id: bodyId },
    sec.trips.length ? el('div', { class: 'trip-grid' }, sec.trips.map(tripCard))
      : el('p', { class: 'muted small trip-section-empty' }, EMPTY[sec.id]));
  const node = el('section', { class: 'trip-section' + (isFolded ? ' folded' : ''), 'data-section': sec.id },
    el('h2', { class: 'trip-section-head' }, toggle), bodyNode);
  toggle.addEventListener('click', () => {
    const fold = !node.classList.contains('folded');
    node.classList.toggle('folded', fold);
    toggle.setAttribute('aria-expanded', String(!fold));
    setFolded(localStorage, sec.id, fold);
  });
  return node;
}

function tripCard(t) {
  const cover = t.cover
    ? el('img', { class: 'card-cover', alt: '', loading: 'lazy', decoding: 'async',
        src: '/files/' + encodeURIComponent(t.slug) + '/' + t.cover.split('/').map(encodeURIComponent).join('/') })
    : el('div', { class: 'card-cover placeholder' });
  return el('a', { class: 'trip-card' + (t.error ? ' broken' : ''), href: '#/trip/' + encodeURIComponent(t.slug) },
    el('div', { class: 'card-media' }, cover),
    el('div', { class: 'card-body' },
      el('h2', {}, t.name || 'Untitled trip'),
      t.access === 'editor' || t.access === 'viewer' ? el('p', { class: 'small role-note' }, 'Shared with you · ' + roleLabel(t.access)) : null,
      t.error ? el('p', { class: 'error small' }, 'Cannot read trip.json: ' + t.error)
        : el('p', { class: 'muted small' }, fmtRange(t.start_date, t.end_date)),
      t.summary ? el('p', { class: 'small' }, t.summary) : null,
      t.error ? null : el('p', { class: 'muted small' },
        [t.days + ' days', t.flights ? t.flights + ' flights' : '', t.reservations ? t.reservations + ' reservations' : '']
          .filter(Boolean).join(' · '))));
}

/** Fill the stats strip from each trip's JSON (fetched in parallel). The
 *  strip simply stays empty if the page has moved on or a fetch fails. */
async function loadStats(slot, trips) {
  const ok = trips.filter((t) => !t.error);
  let full;
  try {
    full = await Promise.all(ok.map((t) => api('GET', '/trips/' + encodeURIComponent(t.slug))));
  } catch (e) { return; }
  if (!slot.isConnected) return;
  fill(slot, statsStrip(tripStats(full, localToday())));
}

