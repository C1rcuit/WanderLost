/* Map and list filters for the open trip: category, status, day, tags,
 * pins with photos, and the route line. Pure client-side over the loaded
 * trip; one predicate (passes) decides both which pins are drawn and which
 * list entries are dimmed, so the two always agree.
 *
 * Status is derived, not stored (entries have no status field): an entry
 * in the Ideas list is an "idea"; one with a confirmation number is
 * "booked"; any other is "planned". */

import { el, fill, btn, fmtDate, categoryColor, refocus } from './util.js';
import { state, rerender, allEntries } from './state.js';

export const STATUSES = [['planned', 'Planned'], ['booked', 'Booked'], ['idea', 'Idea']];

export function resetFilter() {
  state.filter = { hiddenCats: new Set(), hiddenStatus: new Set(), day: 'all', tags: new Set(),
    photosOnly: false, line: true };
}

function f() {
  if (!state.filter) resetFilter();
  return state.filter;
}

export const catKey = (e) => (e.category || '').trim().toLowerCase();

export function entryStatus(e, idea) {
  if (idea) return 'idea';
  return (e.confirmation || '').trim() ? 'booked' : 'planned';
}

/** Does an entry pass the filters? `where` is { day } or { idea: true }. */
export function passes(e, where) {
  const s = f();
  if (s.hiddenCats.has(catKey(e))) return false;
  if (s.hiddenStatus.has(entryStatus(e, where.idea))) return false;
  if (s.day === 'ideas' && !where.idea) return false;
  if (s.day !== 'all' && s.day !== 'ideas' && (where.idea || where.day.id !== s.day)) return false;
  if (s.photosOnly && !(e.photos && e.photos.length)) return false;
  if (s.tags.size && !(e.tags || []).some((t) => s.tags.has(t.toLowerCase()))) return false;
  return true;
}

/** A day the day selector hides entirely (its list block is dimmed). */
export function dayHidden(d) {
  const s = f();
  return s.day !== 'all' && s.day !== d.id;
}

export function filtersActive() {
  const s = f();
  return s.hiddenCats.size + s.hiddenStatus.size + s.tags.size > 0 || s.day !== 'all' || s.photosOnly;
}

/** Click on a tag chip in the list: add or remove it from the tag filter. */
export function toggleTag(tag) {
  const s = f();
  const k = tag.toLowerCase();
  if (s.tags.has(k)) s.tags.delete(k); else s.tags.add(k);
  rerender();
}

export const tagActive = (tag) => f().tags.has(tag.toLowerCase());
export const lineOn = () => f().line;
export const filterDay = () => f().day;

function change(fn, focusKey) {
  fn(f());
  rerender();
  if (focusKey) refocus('[data-filter="' + focusKey + '"]');
}

function check(key, label, checked, onchange, swatch) {
  const box = el('input', { type: 'checkbox', dataset: { filter: key } });
  box.checked = checked;
  box.addEventListener('change', () => onchange(box.checked));
  const dot = swatch ? el('span', { class: 'swatch-dot', 'aria-hidden': 'true' }) : null;
  if (dot) dot.style.background = swatch;
  return el('label', { class: 'filter-check' }, box, dot, label);
}

/** Fill the filter bar (a <details> in the map pane) for the current trip. */
export function drawFilterBar(box) {
  if (!box) return;
  const t = state.trip;
  const s = f();
  const items = allEntries(t);
  const shown = items.filter((x) => passes(x.e, x)).length;
  const summary = box.querySelector('summary') || el('summary');
  fill(summary, 'Filters', el('span', { class: 'muted small' },
    filtersActive() ? ' · ' + shown + ' of ' + items.length + ' entries shown' : ' · all ' + items.length + ' entries'));
  // Categories present in this trip, in registry order, then any others.
  const present = new Map();
  for (const x of items) {
    const k = catKey(x.e);
    if (!present.has(k)) present.set(k, (x.e.category || '').trim());
  }
  const order = (state.categories || []).map((c) => c.name.toLowerCase());
  const cats = [...present.keys()].sort((a, b) => {
    const ia = order.indexOf(a), ib = order.indexOf(b);
    if (a === '' || b === '') return a === '' ? 1 : -1;
    return (ia < 0 ? 1e3 : ia) - (ib < 0 ? 1e3 : ib) || a.localeCompare(b);
  });

  const daySel = el('select', { dataset: { filter: 'day' }, 'aria-label': 'Days shown' },
    el('option', { value: 'all' }, 'All days'),
    t.days.map((d, i) => el('option', { value: d.id }, 'Day ' + (i + 1) + (d.title ? ': ' + d.title : d.date ? ': ' + fmtDate(d.date) : ''))),
    (t.ideas || []).length ? el('option', { value: 'ideas' }, 'Ideas') : null);
  if (s.day !== 'all' && s.day !== 'ideas' && !t.days.some((d) => d.id === s.day)) s.day = 'all';
  daySel.value = s.day;
  daySel.addEventListener('change', () => change((x) => { x.day = daySel.value; }, 'day'));

  const body = el('div', { class: 'filter-body' },
    el('div', { class: 'filter-row' }, el('span', { class: 'filter-label' }, 'Show'), daySel),
    cats.length ? el('div', { class: 'filter-row' }, el('span', { class: 'filter-label' }, 'Category'),
      cats.map((k) => check('cat:' + k, k ? present.get(k) : '(none)', !s.hiddenCats.has(k),
        (on) => change((x) => { if (on) x.hiddenCats.delete(k); else x.hiddenCats.add(k); }, 'cat:' + k),
        categoryColor(state.categories, k)))) : null,
    el('div', { class: 'filter-row' }, el('span', { class: 'filter-label' }, 'Status'),
      STATUSES.map(([k, label]) => check('status:' + k, label, !s.hiddenStatus.has(k),
        (on) => change((x) => { if (on) x.hiddenStatus.delete(k); else x.hiddenStatus.add(k); }, 'status:' + k)))),
    el('div', { class: 'filter-row' }, el('span', { class: 'filter-label' }, 'Pins'),
      check('photos', 'Only with photos', s.photosOnly, (on) => change((x) => { x.photosOnly = on; }, 'photos')),
      check('line', 'Route line (selected day)', s.line, (on) => change((x) => { x.line = on; }, 'line'))),
    s.tags.size ? el('div', { class: 'filter-row' }, el('span', { class: 'filter-label' }, 'Tags'),
      [...s.tags].map((tag) => el('button', { type: 'button', class: 'tag-chip active', dataset: { filter: 'tag:' + tag },
        title: 'Stop filtering by this tag', onclick: () => toggleTag(tag) }, '#' + tag, ' ×'))) : null,
    filtersActive() ? el('div', { class: 'filter-row' },
      btn('Clear filters', () => change((x) => { const line = x.line; resetFilter(); state.filter.line = line; }), 'small ghost')) : null);
  const old = box.querySelector('.filter-body');
  if (old) old.replaceWith(body); else box.append(summary, body);
  if (!summary.parentNode) box.prepend(summary);
}
