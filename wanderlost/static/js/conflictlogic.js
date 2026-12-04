/* Conflict handling (phase U3), the parts free of DOM and network so they
 * can be tested on their own (see conflict.js for the dialog and the save
 * calls). The server decides what merges; this module only turns its 409
 * reply into words and the user's choices back into a request. */

import { ago } from './livelogic.js';

// Words for the fields a form can save. Unknown fields fall back to the key.
const LABELS = {
  name: 'Trip name', summary: 'Summary', start_date: 'Start date', end_date: 'End date',
  display_currency: 'Display currency', title: 'Title', date: 'Date', notes: 'Notes', color: 'Colour',
  map_view: 'Saved map view', category: 'Category', time: 'Time', end_time: 'End time',
  address: 'Address', lat: 'Latitude', lng: 'Longitude', cost: 'Cost', confirmation: 'Confirmation',
  link: 'Link', travel: 'Travel to the next stop', place_name: 'Place name', locality: 'Town or city',
  country_code: 'Country', description: 'Description', description_source: 'Description source',
  rating: 'Rating', tags: 'Tags', airline: 'Airline', flight_number: 'Flight number',
  from_airport: 'From (airport)', depart: 'Departs', to_airport: 'To (airport)', arrive: 'Arrives',
  seat: 'Seat', kind: 'Type', provider: 'Booked with', start: 'From', end: 'To',
  label: 'Item', done: 'Status', amount: 'Amount', currency: 'Currency', status: 'Status', detail: 'Detail',
};

export const fieldLabel = (field) => LABELS[field] || String(field || '').replace(/_/g, ' ');

/** A saved value in words, for the side-by-side columns. */
export function showValue(field, v) {
  if (v == null || v === '' || (Array.isArray(v) && !v.length)) return '(empty)';
  if (field === 'done') return v ? 'Done' : 'To do';
  if (typeof v === 'boolean') return v ? 'Yes' : 'No';
  if (Array.isArray(v)) return v.join(', ');
  if (field === 'map_view' && typeof v === 'object') return 'A saved view (zoom ' + v.zoom + ')';
  if (field === 'travel' && typeof v === 'object') return [v.mode, v.duration, v.note].filter(Boolean).join(' · ') || '(empty)';
  if (typeof v === 'object') return JSON.stringify(v);
  return String(v);
}

/** "Emily · 5 min ago" for one clash ("You" for this account elsewhere). */
export function setBy(clash, now) {
  return (clash.by_name || 'Someone') + (clash.at ? ' · ' + ago(clash.at, now) : '');
}

/** Every clashed field starts on "theirs": the value already saved. */
export function defaultChoices(conflict) {
  const out = {};
  for (const c of conflict.clashes || []) out[c.field] = 'theirs';
  return out;
}

/** "Keep all mine" / "Use all theirs". */
export function allChoices(conflict, which) {
  const out = {};
  for (const c of conflict.clashes || []) out[c.field] = which;
  return out;
}

/** The request that settles a 409 on a save: the server's merged value for
 *  every field that did not clash (`resolved`), the chosen value for each
 *  that did, and the record's CURRENT version and values as the new base,
 *  so the resubmission applies as it stands (or meets a newer change). */
export function assembleResolution(conflict, choices) {
  const fields = Object.assign({}, conflict.resolved || {});
  for (const c of conflict.clashes || []) {
    fields[c.field] = (choices && choices[c.field]) === 'mine' ? c.mine : c.theirs;
  }
  const current = conflict.current || {};
  const base = {};
  for (const k of Object.keys(fields)) base[k] = current[k] === undefined ? null : current[k];
  return { fields, base_version: conflict.version, base };
}

/** The body of a versioned save: the fields, the version the form was
 *  opened at (0 for a record saved before versions existed), and the
 *  form's copy of those fields as loaded. `record` is that copy; `key` is
 *  'record_version' for the trip itself ('version' everywhere else). */
export function saveBody(fields, record, key) {
  const base = {};
  for (const k of Object.keys(fields)) base[k] = record && record[k] !== undefined ? record[k] : null;
  return Object.assign({}, fields, { base_version: versionOf(record, key), base });
}

export function versionOf(record, key) {
  const v = record && record[key || 'version'];
  return Number.isInteger(v) && v >= 0 ? v : 0;
}

/** The dialog's opening line. */
export function conflictIntro(conflict) {
  const first = (conflict.clashes || [])[0];
  const name = (first && first.by_name) || conflict.updated_by_name;
  const who = name === 'You' ? 'You (in another tab or device)' : (name || 'Someone');
  if (conflict.action === 'delete') return conflict.error + '. Delete it anyway, with their changes?';
  if (conflict.action === 'move') return conflict.error + '. Move it anyway? Their changes stay as they are.';
  const n = (conflict.clashes || []).length;
  return who + ' changed ' + (n === 1 ? 'a field' : n + ' fields') + ' you also changed. ' +
    'Choose which value to keep for ' + (n === 1 ? 'it' : 'each') + '; your other changes are combined with theirs.';
}

/** The toast after a save: plain "Saved", unless someone else's newer
 *  value was kept for a field the form showed (then the user is told which).
 *  A merge that kept nothing of theirs saved exactly what the user sent, so
 *  it reads as a plain save: one person editing never sees anything new. */
export function savedNotice(merge) {
  const kept = ((merge && merge.from_theirs) || []).map(fieldLabel);
  if (!kept.length) return 'Saved';
  if (merge.by_name === 'You') return 'Saved. Your newer changes from another tab or device were kept for: ' + kept.join(', ') + '.';
  return 'Saved. Newer changes from ' + (merge.by_name || 'someone else') + ' were kept for: ' + kept.join(', ') + '.';
}

export const isConflict = (err) => !!(err && err.status === 409 && err.data && err.data.code === 'conflict');
