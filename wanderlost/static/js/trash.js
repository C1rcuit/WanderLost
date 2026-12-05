/* Settings → Trash (admins; the server refuses everyone else): everything
 * in the data folder's .trash, with what is known about it, and the way out
 * of it — Restore, Delete permanently, Empty trash. Items older than the
 * retention period are erased by the daily "Trash clean-up" job.
 * The same API an agent would use:
 *   GET /api/trash, POST /api/trash/<id>/restore, DELETE /api/trash/<id>,
 *   POST /api/trash/empty. */

import { el, fill, btn, toast, fmtSize } from './util.js';
import { api } from './state.js';

const TYPE_LABEL = { trip: 'Trip', file: 'File', folder: 'Folder', other: 'Other' };
const TIME_NOTE = { recorded: '', meta: ' (from the trip\'s meta.json)', mtime: ' (estimated from the file date)' };

function when(iso) {
  const d = new Date(iso);
  return isNaN(d) ? (iso || '') : d.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' });
}

const ago = (days) => (days === 0 ? 'today' : days === 1 ? '1 day ago' : days + ' days ago');

export function trashPanel() {
  const box = el('div', { class: 'trash' }, el('p', { class: 'muted small' }, 'Loading…'));

  const act = async (button, work, done) => {
    button.disabled = true;
    try { await work(); if (done) toast(done); } catch (e) { toast(e.message, true); }
    load();
  };

  const load = async () => {
    let data;
    try { data = await api('GET', '/trash'); } catch (e) {
      fill(box, el('p', { class: 'error small' }, 'Could not load the trash: ' + e.message));
      return;
    }
    draw(data);
  };

  const draw = (data) => {
    const list = data.entries;
    const empty = btn('Empty trash', () => {
      if (!confirm('Permanently delete all ' + list.length + ' item' + (list.length === 1 ? '' : 's') +
        ' in the trash (' + fmtSize(data.total_size) + ')?\n\nThis cannot be undone.')) return;
      act(empty, async () => {
        const r = await api('POST', '/trash/empty');
        toast('Erased ' + r.removed + ' item' + (r.removed === 1 ? '' : 's'));
      });
    }, 'small danger');
    empty.disabled = !list.length;
    fill(box,
      el('div', { class: 'trash-head' },
        el('span', { class: 'small' }, list.length ? list.length + ' item' + (list.length === 1 ? '' : 's') + ', ' +
          fmtSize(data.total_size) : 'The trash is empty.'),
        el('span', { class: 'spacer' }), empty),
      list.map((e) => {
        const restore = btn('Restore', () => act(restore,
          () => api('POST', '/trash/' + encodeURIComponent(e.id) + '/restore').then((r) =>
            toast('Restored "' + e.name + '" to trips/' + r.slug))), 'small',
          e.restorable ? 'Move it back to ' + e.origin.path : '');
        restore.disabled = !e.restorable;
        if (!e.restorable) restore.title = 'Where this came from is not recorded, so it cannot be restored';
        const del = btn('Delete permanently', () => {
          if (!confirm('Permanently delete "' + e.name + '" (' + fmtSize(e.size) + ')?\n\nThe files are erased from disk. This cannot be undone.')) return;
          act(del, () => api('DELETE', '/trash/' + encodeURIComponent(e.id)), 'Erased "' + e.name + '"');
        }, 'small danger');
        return el('div', { class: 'trash-item' + (e.expired ? ' expired' : '') },
          el('div', { class: 'trash-row' },
            el('span', { class: 'trash-type' }, TYPE_LABEL[e.type] || e.type),
            el('strong', { class: 'trash-name' }, e.name),
            el('span', { class: 'muted small' }, fmtSize(e.size)),
            el('span', { class: 'spacer' }), restore, del),
          el('p', { class: 'small muted' },
            'Deleted ' + when(e.deleted_at) + TIME_NOTE[e.time_source || 'recorded'] + ', ' + ago(e.age_days),
            e.deleted_by_name ? ' by ' + e.deleted_by_name : '',
            '. From ', e.origin ? e.origin.path : 'an unknown place',
            e.origin_source === 'folder name' ? ' (read from the folder name)' : '', '.'),
          el('p', { class: 'small muted' }, e.expired
            ? 'Past ' + data.retention_days + ' days: erased at the next clean-up.'
            : 'Erased automatically after ' + when(e.purge_at) + '.'));
      }),
      el('p', { class: 'small muted' }, 'Deleted items stay in the data folder\'s .trash for ' + data.retention_days +
        ' days, then the daily "Trash clean-up" job (under Jobs) erases them.'));
  };

  load();
  return box;
}
