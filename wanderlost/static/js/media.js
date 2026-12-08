/* Photos and documents: entry photo thumbnails, the gallery lightbox, previews,
 * the per-item files panel, and photo fetch / trip-wide sync. */

import { el, fill, btn, toast, fmtSize, hasCoords, setDayOverrides } from './util.js';
import { state, api, write, fileUrl, thumbUrl, findItem, rerender } from './state.js';
import { modal, pickFiles, upload } from './ui.js';
import { immichOn, immichPicker } from './immich.js';

export const ACCEPT_ALL = '.jpg,.jpeg,.png,.pdf,.txt';
export const ACCEPT_IMG = '.jpg,.jpeg,.png';
// Photos fetched from a source carry `source`; uploads carry none. Immich
// copies carry "immich" but are the owner's own: a refetch never replaces them.
const SOURCE_NAMES = { wikimedia: 'Wikimedia Commons', google: 'Google Maps', immich: 'Immich' };
const FETCHED = ['wikimedia', 'google'];
// Thumbnails shown per entry in the day list. Past this, the last slot
// becomes a "+N" thumb that opens the gallery at the first hidden photo.
const THUMBS_SHOWN = 6;

export function previewAttachment(att) {
  const url = fileUrl(att.file);
  let body;
  if (/^image\//.test(att.type) || /\.(jpe?g|png)$/i.test(att.file)) {
    body = el('img', { class: 'preview-img', src: url, alt: att.name, decoding: 'async' });
  } else if (att.type === 'application/pdf' || /\.pdf$/i.test(att.file)) {
    body = el('iframe', { class: 'preview-frame', src: url, title: att.name });
  } else {
    body = el('pre', { class: 'preview-text' }, 'Loading…');
    fetch(url, { credentials: 'same-origin' }).then((r) => r.text()).then((t) => { body.textContent = t; })
      .catch(() => { body.textContent = 'Could not load this file.'; });
  }
  modal(att.name || 'Document', el('div', {}, body,
    el('p', { class: 'muted small' }, el('a', { href: url, target: '_blank', rel: 'noopener' }, 'Open in new tab'), ' · ',
      el('a', { href: url, download: att.name || '' }, 'Download'), ' · ', fmtSize(att.size))), [], { wide: true, noFocus: true });
}

export function gallery(photos, start) {
  let i = start || 0;
  const img = el('img', { class: 'gallery-img', alt: '' });
  const cap = el('p', { class: 'gallery-cap' });
  const credit = el('p', { class: 'gallery-credit muted small' });
  const count = el('span', { class: 'muted small' });
  const show = () => {
    const p = photos[i];
    img.src = fileUrl(p.file);
    img.alt = p.caption || 'Photo';
    cap.textContent = p.caption || '';
    const src = sourceLink(p);
    fill(credit, src ? [p.creator || p.license ? creditParts(p) : 'From ', src] : null);
    count.textContent = photos.length > 1 ? (i + 1) + ' / ' + photos.length : '';
  };
  const step = (d) => { i = (i + d + photos.length) % photos.length; show(); };
  const nav = photos.length > 1 ? el('div', { class: 'gallery-nav' },
    btn('‹ Previous', () => step(-1), 'small'), count, btn('Next ›', () => step(1), 'small')) : null;
  const onKey = (e) => { if (e.key === 'ArrowLeft') step(-1); if (e.key === 'ArrowRight') step(1); };
  document.addEventListener('keydown', onKey);
  show();
  modal('Photos', el('div', { class: 'gallery' }, img, cap, credit, nav), [], {
    wide: true, noFocus: true, onclose: () => document.removeEventListener('keydown', onKey) });
}

/** An entry's photos as small thumbnails; each opens the gallery at that photo. */
export function photoThumbs(photos) {
  if (!photos || !photos.length) return null;
  const n = photos.length > THUMBS_SHOWN ? THUMBS_SHOWN - 1 : photos.length;
  const open = (i) => (e) => { e.stopPropagation(); gallery(photos, i); };
  const more = photos.length - n;
  return el('div', { class: 'thumbs' }, photos.slice(0, n).map((p, i) =>
    el('button', { type: 'button', class: 'thumb-btn', title: p.caption || 'Open photo', onclick: open(i) },
      el('img', { class: 'thumb', src: thumbUrl(p.file), alt: p.caption || 'Photo', loading: 'lazy', decoding: 'async', width: 72, height: 54 }))),
  more ? el('button', { type: 'button', class: 'thumb-btn', title: 'Show all ' + photos.length + ' photos',
    'aria-label': more + ' more photos', onclick: open(n) }, el('span', { class: 'thumb more' }, '+' + more)) : null);
}

/** Manage the photos or documents of one item, live (each change saves). */
export function filesPanel(ownerId, kind) {
  const node = el('div', { class: 'files-panel' });
  const isPhotos = kind === 'photos';
  const list = () => {
    if (ownerId === 'trip') return state.trip.documents;
    const f = findItem(ownerId);
    return f ? (f.obj[kind] || []) : [];
  };
  const draw = () => {
    const items = list();
    fill(node,
      items.length ? null : el('p', { class: 'muted small' }, isPhotos ? 'No photos.' : 'No documents.'),
      isPhotos && ownerId !== 'trip' ? fetchRow(ownerId, items, draw) : null,
      items.map((it, idx) => {
        const label = isPhotos ? it.caption : it.name;
        const nameInput = el('input', { type: 'text', value: label || '', placeholder: isPhotos ? 'Caption' : 'Name',
          'aria-label': isPhotos ? 'Caption' : 'Name' });
        nameInput.addEventListener('change', async () => {
          await write('PATCH', '/items/' + encodeURIComponent(it.id), isPhotos ? { caption: nameInput.value } : { name: nameInput.value });
          toast('Saved');
        });
        const thumb = isPhotos
          ? el('img', { class: 'thumb', src: thumbUrl(it.file), alt: it.caption || 'Photo', loading: 'lazy', decoding: 'async', width: 72, height: 54, onclick: () => gallery(list(), idx) })
          : el('button', { type: 'button', class: 'doc-icon', onclick: () => previewAttachment(it), title: 'Preview' }, docLabel(it));
        return el('div', { class: 'file-row' }, thumb, nameInput,
          isPhotos ? sourceLink(it) : el('span', { class: 'muted small' }, fmtSize(it.size)),
          btn('Replace', async () => {
            const files = await pickFiles(isPhotos ? ACCEPT_IMG : ACCEPT_ALL);
            if (files.length) { await upload('replace', it.id, files.slice(0, 1)); draw(); }
          }, 'small'),
          btn('Remove', async () => {
            if (!confirm('Remove "' + (label || 'this file') + '"? The file is deleted.')) return;
            await write('DELETE', '/items/' + encodeURIComponent(it.id)); draw();
          }, 'small danger'));
      }),
      btn(isPhotos ? '+ Add photos' : '+ Upload documents', async () => {
        const files = await pickFiles(isPhotos ? ACCEPT_IMG : ACCEPT_ALL, true);
        if (files.length) { await upload(isPhotos ? 'photo' : 'attachment', ownerId, files); draw(); }
      }, 'small'),
      isPhotos && ownerId !== 'trip' && immichOn() ? btn('Add from Immich', () => immichPicker(ownerId, draw), 'small',
        'Pick photos from your Immich library (opens on this entry\'s day)') : null,
      isPhotos ? null : el('span', { class: 'muted small' }, ' JPG, PNG, PDF or TXT'));
  };
  draw();
  return node;
}

/** "Wikimedia Commons" linking to the photo's page there, for fetched photos. */
function sourceLink(p) {
  const name = SOURCE_NAMES[p.source];
  if (!name) return null;
  if (!/^https:\/\//i.test(p.source_url || '')) return el('span', { class: 'muted small' }, name);
  return el('a', { class: 'small source-link', href: p.source_url, target: '_blank', rel: 'noopener noreferrer',
    title: 'This photo\'s page on ' + name }, name);
}

/** "Photo: <creator> · <licence> · " before the source link, for photos that
 *  carry their attribution (a trip's automatic cover). Text only. */
function creditParts(p) {
  const licence = !p.license ? null : /^https:\/\//i.test(p.license_url || '')
    ? el('a', { href: p.license_url, target: '_blank', rel: 'noopener noreferrer' }, p.license) : p.license;
  return [p.creator ? ['Photo: ', p.creator, ' · '] : null, licence ? [licence, ' · '] : null];
}

const sourceName = () => SOURCE_NAMES[(state.config && state.config.photo_source) || 'wikimedia'];

/** The entry editor's fetch control: replaces fetched photos, keeps uploads. */
function fetchRow(entryId, items, redraw) {
  const found = findItem(entryId);
  const located = found && hasCoords(found.obj);
  const fetched = items.filter((p) => FETCHED.includes(p.source)).length;
  const b = btn(fetched ? 'Refetch photos' : 'Fetch photos', async () => {
    if (fetched && !confirm('Replace the ' + fetched + ' fetched photo' + (fetched === 1 ? '' : 's') +
      ' with a fresh set? Photos you uploaded are kept.')) return;
    b.disabled = true;
    b.textContent = 'Fetching from ' + sourceName() + '…';
    try {
      const r = (await write('POST', '/entries/' + encodeURIComponent(entryId) + '/fetch-photos')).result;
      if (r.status === 'fetched') toast('Added ' + r.fetched + ' photo' + (r.fetched === 1 ? '' : 's') + ' from ' + SOURCE_NAMES[r.source]);
      else toast((r.status === 'none' ? 'No photos found' : 'Could not fetch photos') + (r.message ? ': ' + r.message : '') + '. Nothing was changed.', true);
    } catch (e) { /* toast already shown */ }
    redraw();
  }, 'small', 'Find photos of this place on ' + sourceName() + ' and store them with the trip');
  if (!located) b.disabled = true;
  return el('div', { class: 'fetch-row' }, b, el('span', { class: 'muted small' }, located
    ? ' Up to 9 photos of ' + (found.obj.place_name || found.obj.title || 'this place') + ' from ' + sourceName() + '.'
    : ' Save a map location for this entry to fetch photos.'));
}

/** Trip-wide sync: entries with a location and no photos. One long request. */
export async function syncPhotos() {
  const slug = state.slug;
  const todo = state.trip.days.flatMap((d) => d.entries).filter((e) => hasCoords(e) && !e.photos.length);
  if (!todo.length) { toast('Every entry with a location already has photos'); return; }
  if (!confirm('Fetch photos from ' + sourceName() + ' for ' + todo.length + ' entr' + (todo.length === 1 ? 'y' : 'ies') +
    ' with a location and no photos? Entries that already have photos are left alone.')) return;
  const status = el('p', {}, 'Fetching photos for ' + todo.length + ' entr' + (todo.length === 1 ? 'y' : 'ies') + ' from ' +
    sourceName() + ', one at a time. This can take a minute or more; keep this page open.');
  const box = el('div', { class: 'sync-report' }, status);
  modal('Fetching photos', box, [], { noFocus: true });
  let res;
  try {
    res = await api('POST', '/trips/' + encodeURIComponent(slug) + '/fetch-photos');
  } catch (e) {
    status.textContent = 'The photo sync failed: ' + e.message;
    return;
  }
  if (state.slug === slug) { state.trip = res.trip; setDayOverrides(state.trip.days); rerender(); }
  const s = res.summary;
  const plural = (n, one, many) => n + ' ' + (n === 1 ? one : many);
  status.textContent = 'Photos added to ' + plural(s.fetched, 'entry', 'entries') + '. ' +
    plural(s.skipped, 'entry was', 'entries were') + ' skipped (already had photos, or no location). ' +
    plural(s.none, 'entry', 'entries') + ' found nothing, and ' + plural(s.failed, 'failed', 'failed') + '.';
  const lines = res.results.filter((r) => r.status !== 'skipped');
  if (lines.length) {
    box.append(el('ul', { class: 'sync-list small' }, lines.map((r) => el('li', {},
      el('strong', {}, r.title || 'Untitled entry'), ': ',
      r.status === 'fetched' ? plural(r.fetched, 'photo', 'photos') : (r.status === 'none' ? 'nothing found' : 'failed'),
      r.message && r.status !== 'fetched' ? ' (' + r.message + ')' : ''))));
  }
}

function docLabel(att) {
  const ext = ((att.file || '').split('.').pop() || '').toUpperCase();
  return ext || 'FILE';
}

export function attachmentChips(list) {
  if (!list || !list.length) return null;
  return el('div', { class: 'chips' }, list.map((a) =>
    el('button', { type: 'button', class: 'chip', onclick: (e) => { e.stopPropagation(); previewAttachment(a); }, title: 'Preview ' + (a.name || '') },
      el('span', { class: 'chip-ext' }, docLabel(a)), a.name || 'document')));
}
