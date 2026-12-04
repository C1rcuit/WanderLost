/* Moving data in and out: a trip as a ZIP (export from the trip view,
 * import from the trips list) and the full backup (Settings → Data).
 * Downloads are plain links to the streaming routes, so the browser saves
 * them straight to disk; nothing is assembled in page memory.
 *   GET /api/trips/<slug>/export, POST /api/import, GET /api/backup
 * The trip's calendar file (calendarLink) is a download link of the same kind. */

import { el, btn, toast, fmtSize } from './util.js';
import { state, api } from './state.js';
import { pickFiles } from './ui.js';

/** "Export ZIP" for the open trip: a download link styled as a button. */
export const exportLink = (slug, cls) => el('a', {
  class: 'btn ' + (cls || ''), href: '/api/trips/' + encodeURIComponent(slug) + '/export', download: '',
  title: 'Download this trip (trip.json, photos and documents) as one ZIP that Import trip can read back',
}, 'Export ZIP');

/** "Add to calendar (.ics)": the trip's dated entries, flights and
 *  reservations as an iCalendar file (GET /api/trips/<slug>/calendar.ics). */
export const calendarLink = (slug, cls) => el('a', {
  class: 'btn ' + (cls || ''), href: '/api/trips/' + encodeURIComponent(slug) + '/calendar.ics', download: '',
  title: 'Download the dated entries, flights and reservations as a calendar file (times are the places\' local times)',
}, 'Add to calendar (.ics)');

let importing = false;

/** Pick a trip ZIP, upload it, and open the new trip. */
export async function importTrip(ev) {
  if (importing) return;
  const [file] = await pickFiles('.zip,application/zip');
  if (!file) return;
  const limit = state.config && state.config.max_import;
  if (limit && file.size > limit) { toast(file.name + ' is larger than the import limit (' + fmtSize(limit) + ')', true); return; }
  const button = ev && ev.currentTarget;
  importing = true;
  if (button) { button.disabled = true; button.textContent = 'Importing…'; }
  toast('Importing ' + file.name + '…');
  try {
    const { trip, result } = await api('POST', '/import', file);
    const notes = [];
    if (result.renamed) notes.push('a trip named "' + result.requested_slug + '" exists, so this one is "' + result.slug + '"');
    if (result.missing.length) notes.push(result.missing.length + ' referenced file(s) were not in the archive');
    if (result.skipped) notes.push(result.skipped + ' unrelated file(s) skipped');
    toast('Imported "' + (trip.name || trip.slug) + '"' + (notes.length ? ': ' + notes.join('; ') : ''), result.missing.length > 0);
    location.hash = '#/trip/' + encodeURIComponent(trip.slug);
  } catch (e) {
    toast('Import failed: ' + e.message, true);
  } finally {
    importing = false;
    if (button && button.isConnected) { button.disabled = false; button.textContent = 'Import trip…'; }
  }
}

export const importButton = (cls) => btn('Import trip…', importTrip, cls || '',
  'Add a trip from a ZIP made by Export ZIP. An existing trip is never replaced.');

/** Settings → Data: the full backup download. */
export function backupPanel() {
  return el('div', { class: 'setting' }, el('span', { class: 'setting-label' }, 'Backup'),
    el('div', { class: 'row' }, el('a', { class: 'btn small', href: '/api/backup', download: '',
      title: 'Every trip with its photos and documents, plus settings.json and fx-rates.json' }, 'Download full backup')),
    el('p', { class: 'small muted' }, 'One ZIP of the whole data folder: every trip with its photos and documents, ',
      'the settings and the exchange rates (deleted trips in .trash are left out). Unzipped, its folder is a ',
      'working data folder. To move a single trip, use Export ZIP on the trip and Import trip on the trips list.'));
}
