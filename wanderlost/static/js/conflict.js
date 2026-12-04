/* Version-checked saves, deletes and moves (phase U3), and the dialog shown
 * when one clashes with someone else's change. The server merges what it
 * can; a 409 reaches the user only when both people changed the same field
 * (or a record changed under a delete or a drag). Wording and the request
 * built from the user's choices live in conflictlogic.js. All record text
 * reaches the page through textContent. */

import { el, btn, toast } from './util.js';
import { api, adopt, tpath, rerender, findItem } from './state.js';
import { modal } from './ui.js';
import { fieldLabel, showValue, setBy, defaultChoices, allChoices, assembleResolution, saveBody,
  versionOf, conflictIntro, savedNotice, isConflict } from './conflictlogic.js';

let dialogs = 0; // unique radio-group names across stacked dialogs

/** Ask how to settle a conflict. Resolves to the per-field choices for a
 *  save ({field: 'mine'|'theirs'}), true to go ahead with a delete or move,
 *  or null when the user cancels (nothing is sent; the form stays open). */
export function conflictDialog(conflict) {
  return new Promise((resolve) => {
    let answer = null;
    const n = ++dialogs;
    const body = el('div', { class: 'conflict' }, el('p', { class: 'conflict-intro' }, conflictIntro(conflict)));
    const isSave = conflict.action === 'update';
    let choices = defaultChoices(conflict);
    const radios = [];
    if (isSave) {
      const mark = () => radios.forEach((r) => { r.checked = choices[r.dataset.field] === r.value; });
      body.append(el('div', { class: 'conflict-all' },
        btn('Keep all mine', () => { choices = allChoices(conflict, 'mine'); mark(); }, 'small ghost'),
        btn('Use all theirs', () => { choices = allChoices(conflict, 'theirs'); mark(); }, 'small ghost')));
      const now = Date.now();
      for (const c of conflict.clashes || []) {
        const name = 'wl-conflict-' + n + '-' + c.field;
        const option = (which, heading, value) => {
          const r = el('input', { type: 'radio', name, value: which, dataset: { field: c.field } });
          r.addEventListener('change', () => { if (r.checked) choices[c.field] = which; });
          radios.push(r);
          return el('label', { class: 'conflict-option' }, r,
            el('span', { class: 'conflict-choice' },
              el('span', { class: 'conflict-who small' }, heading),
              el('span', { class: 'conflict-value' }, showValue(c.field, value))));
        };
        body.append(el('fieldset', { class: 'conflict-field' },
          el('legend', {}, fieldLabel(c.field)),
          el('div', { class: 'conflict-pair' },
            option('theirs', 'Theirs — ' + setBy(c, now), c.theirs),
            option('mine', 'Mine — not saved yet', c.mine))));
      }
      mark();
    }
    const go = isSave ? 'Save my choices' : conflict.action === 'delete' ? 'Delete anyway' : 'Move anyway';
    modal(isSave ? 'Someone else changed this too' : 'This changed since you opened it', body, [
      { label: 'Cancel', class: 'ghost', onclick: () => true },
      { label: go, class: conflict.action === 'delete' ? 'danger' : 'primary',
        onclick: () => { answer = isSave ? Object.assign({}, choices) : true; } },
    ], { noFocus: true, onclose: () => resolve(answer) });
  });
}

/** Save a record's fields, checked against the version the form was opened
 *  at. `id` null saves the trip's own fields; `record` is the form's copy
 *  of the record as loaded. Resolves to { trip, item, merge } (merge null
 *  unless the server merged), or null when the user cancelled the conflict
 *  dialog (callers keep their form open). Callers toast savedToast(result). */
export async function saveRecord(id, fields, record) {
  const path = tpath(id ? '/items/' + encodeURIComponent(id) : '');
  let body = saveBody(fields, record, id ? 'version' : 'record_version');
  for (;;) {
    try {
      const res = await api('PATCH', path, body);
      const merge = res.merge || null; // read first: adopt() drops it from a trip reply
      adopt(res);
      return { trip: res.trip || res, item: res.item || null, merge };
    } catch (e) {
      if (!isConflict(e)) { toast(e.message, true); throw e; }
      const choices = await conflictDialog(e.data);
      if (!choices) return null;
      const r = assembleResolution(e.data, choices);
      body = Object.assign({}, r.fields, { base_version: r.base_version, base: r.base });
    }
  }
}

/** "Saved", or which of someone else's newer values were kept. */
export const savedToast = (result) => toast(savedNotice(result && result.merge));

/** The form's own copy of a record as it was when the form opened: the
 *  base of a later save, untouched by redraws in the meantime. */
export const snapshotOf = (record) => JSON.parse(JSON.stringify(record || {}));

/** Delete a record unless it changed since `record` was loaded (then ask).
 *  Resolves true when deleted, false when the user kept it. */
export async function deleteRecord(id, record) {
  let version = versionOf(record);
  for (;;) {
    try {
      adopt(await api('DELETE', tpath('/items/' + encodeURIComponent(id) + '?base_version=' + version)));
      return true;
    } catch (e) {
      if (!isConflict(e)) { toast(e.message, true); throw e; }
      if (!(await conflictDialog(e.data))) { await reload(); return false; }
      version = e.data.version;
    }
  }
}

/** Move a record (drag-and-drop, ↑/↓, the entry form's day and position),
 *  checked against the version the page showed. On a clash the user is
 *  asked; declining redraws the trip as it now is. */
export async function moveRecord(body) {
  const found = findItem(body.id);
  let payload = Object.assign({}, body, { base_version: versionOf(found && found.obj) });
  for (;;) {
    try {
      const res = await api('POST', tpath('/move'), payload);
      adopt(res);
      return res;
    } catch (e) {
      if (!isConflict(e)) { toast(e.message, true); throw e; }
      if (!(await conflictDialog(e.data))) { await reload(); return null; }
      payload = Object.assign({}, payload, { base_version: e.data.version });
    }
  }
}

/** Show the trip as it is now (after a declined delete or move). */
async function reload() {
  try { adopt(await api('GET', tpath(''))); } catch (e) { rerender(); }
}
