/* "Add from Immich": pick photos from the owner's Immich library for one
 * entry. Shown only when the server has Immich configured (config.immich).
 *
 * The picker opens on the entry's day date; Albums and Search are the other
 * two modes. Thumbnails come through this server (GET /api/immich/assets/
 * <id>/thumbnail), which holds the API key; the browser never talks to
 * Immich. Chosen photos are copied into the trip by
 * POST /api/trips/<slug>/entries/<id>/immich-photos. */

import { el, fill, btn, toast } from './util.js';
import { api, state, write, findItem, entryHome } from './state.js';
import { modal } from './ui.js';

const MAX_PHOTOS = 9; // per entry, as on the server (photos.MAX_PHOTOS)

const thumbUrl = (id) => '/api/immich/assets/' + encodeURIComponent(id) + '/thumbnail';

function entryDate(entryId) {
  const found = findItem(entryId);
  const home = found ? entryHome(found) : null;
  return home && home.day && /^\d{4}-\d{2}-\d{2}$/.test(home.day.date || '') ? home.day.date : '';
}

export const immichOn = () => !!(state.config && state.config.immich);

/** Open the picker for an entry; resolves after photos were added (or not). */
export function immichPicker(entryId, onAdded) {
  const found = findItem(entryId);
  if (!found) return;
  const room = Math.max(0, MAX_PHOTOS - (found.obj.photos || []).length);
  if (!room) { toast('This entry already has ' + MAX_PHOTOS + ' photos. Remove some to add others.', true); return; }
  const chosen = new Set();
  let mode = 'date';
  let seq = 0;

  const count = el('span', { class: 'muted small' });
  const grid = el('div', { class: 'immich-grid', role: 'group', 'aria-label': 'Photos' });
  const status = el('p', { class: 'muted small immich-status' });
  const controls = el('div', { class: 'immich-controls' });

  const dateIn = el('input', { type: 'date', value: entryDate(entryId), 'aria-label': 'Date taken' });
  const albumSel = el('select', { 'aria-label': 'Album' }, el('option', { value: '' }, 'Loading albums…'));
  const queryIn = el('input', { type: 'search', placeholder: 'e.g. harbour at sunset', 'aria-label': 'Search text' });
  dateIn.addEventListener('change', () => load());
  albumSel.addEventListener('change', () => load());
  queryIn.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); load(); } });
  let albumsLoaded = false;

  const updateCount = () => {
    count.textContent = chosen.size + ' selected · room for ' + room + ' on this entry';
    addBtn.disabled = !chosen.size;
    addBtn.textContent = chosen.size ? 'Add ' + chosen.size + ' photo' + (chosen.size === 1 ? '' : 's') : 'Add photos';
    grid.querySelectorAll('.immich-item').forEach((b) => {
      const on = chosen.has(b.dataset.id);
      b.setAttribute('aria-pressed', String(on));
      b.disabled = !on && chosen.size >= room;
    });
  };

  const show = (photos, empty) => {
    fill(grid, photos.map((p) => el('button', { type: 'button', class: 'immich-item', dataset: { id: p.id },
      title: [p.name, p.taken ? p.taken.slice(0, 16).replace('T', ' ') : '', p.lat != null ? 'has GPS' : ''].filter(Boolean).join(' · '),
      onclick: () => { if (chosen.has(p.id)) chosen.delete(p.id); else if (chosen.size < room) chosen.add(p.id); updateCount(); } },
    el('img', { src: thumbUrl(p.id), alt: p.name || 'Photo', loading: 'lazy' }),
    p.lat != null ? el('span', { class: 'immich-gps', 'aria-hidden': 'true', title: 'Has a location' }, '⌖') : null)));
    status.textContent = photos.length ? photos.length + ' photo' + (photos.length === 1 ? '' : 's') : empty;
    updateCount();
  };

  async function load() {
    const n = ++seq;
    let q;
    if (mode === 'date') {
      if (!dateIn.value) { show([], 'Pick a date: this entry\'s day has none.'); return; }
      q = 'date=' + encodeURIComponent(dateIn.value);
    } else if (mode === 'album') {
      if (!albumSel.value) { show([], albumsLoaded ? 'Pick an album.' : 'Loading albums…'); return; }
      q = 'album=' + encodeURIComponent(albumSel.value);
    } else {
      if (!queryIn.value.trim()) { show([], 'Type what you are looking for, then Enter.'); return; }
      q = 'q=' + encodeURIComponent(queryIn.value.trim());
    }
    status.textContent = 'Loading…';
    try {
      const res = await api('GET', '/immich/photos?' + q);
      if (n === seq) show(res.photos, mode === 'date' ? 'No photos taken on this day.' : 'No photos found.');
    } catch (e) {
      if (n === seq) show([], 'Immich: ' + e.message);
    }
  }

  async function loadAlbums() {
    if (albumsLoaded) return;
    try {
      const res = await api('GET', '/immich/albums');
      fill(albumSel, el('option', { value: '' }, res.albums.length ? 'Choose an album…' : 'No albums'),
        res.albums.map((a) => el('option', { value: a.id }, a.name + (a.count != null ? ' (' + a.count + ')' : ''))));
      albumsLoaded = true;
    } catch (e) {
      fill(albumSel, el('option', { value: '' }, 'Albums unavailable'));
      toast('Immich: ' + e.message, true);
    }
  }

  const tabs = el('div', { class: 'segmented', role: 'group', 'aria-label': 'Find photos by' });
  const drawControls = () => {
    tabs.querySelectorAll('.seg').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.value === mode)));
    fill(controls, mode === 'date' ? el('label', { class: 'small' }, 'Taken on ', dateIn)
      : mode === 'album' ? albumSel
        : el('div', { class: 'place-row' }, queryIn, btn('Search', () => load(), 'small')));
  };
  for (const [value, label] of [['date', 'Day'], ['album', 'Albums'], ['search', 'Search']]) {
    tabs.append(el('button', { type: 'button', class: 'seg', dataset: { value }, onclick: async () => {
      mode = value;
      drawControls();
      if (mode === 'album') await loadAlbums();
      if (mode === 'search') queryIn.focus();
      load();
    } }, label));
  }

  const addBtn = btn('Add photos', null, 'primary');
  const m = modal('Add from Immich', el('div', { class: 'immich-picker' },
    el('div', { class: 'immich-bar' }, tabs, controls), status, grid,
    el('p', { class: 'muted small' }, 'The photos are copied into this trip\'s folder; Immich keeps its own copies.')), [], { wide: true, noFocus: true });
  m.box.querySelector('.modal-foot').append(count, btn('Cancel', () => m.close(), 'ghost'), addBtn);
  addBtn.addEventListener('click', async () => {
    addBtn.disabled = true;
    addBtn.textContent = 'Copying…';
    try {
      const res = await write('POST', '/entries/' + encodeURIComponent(entryId) + '/immich-photos', { asset_ids: [...chosen] });
      const r = res.result;
      const problems = r.failed.length + r.skipped.length;
      toast('Added ' + r.added + ' photo' + (r.added === 1 ? '' : 's') + ' from Immich' +
        (problems ? '; ' + problems + ' not added' + (r.failed[0] ? ' (' + r.failed[0].message + ')' : r.skipped[0] ? ' (' + r.skipped[0].reason + ')' : '') : ''),
      problems > 0);
      m.close();
      if (onAdded) onAdded();
    } catch (e) {
      updateCount();
    }
  });
  drawControls();
  load();
}
