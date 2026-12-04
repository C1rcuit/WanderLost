/* The checklist and budget sections, their row controls and the dialogs
 * shared by both, plus the exchange-rate table for the budget. */

import { el, btn, toast, refocus, budgetTotals, fmtMoney, amountInput, $ } from './util.js';
import { state, api, write, findItem } from './state.js';
import { modal, form } from './ui.js';
import { draggable, dropZone } from './dnd.js';
import { saveRecord, deleteRecord, moveRecord, snapshotOf, savedToast } from './conflict.js';

/** Fetch the exchange-rate table (the server caches and refreshes it),
 *  then redraw the budget. Failure just means "rates unavailable". */
export async function loadFx(force) {
  try {
    state.fx = await api(force ? 'POST' : 'GET', '/fx' + (force ? '/refresh' : ''));
  } catch (e) {
    if (force) toast(e.message, true);
    else state.fx = { available: false, error: e.message };
  }
  const old = $('#sec-budget');
  if (old && state.trip) old.replaceWith(budgetSection(state.trip));
}

/** ↑ / ↓ buttons: the keyboard and touch alternative to dragging. */
function moveButtons(list, i) {
  const id = list[i].id;
  const go = async (to, dir) => {
    try { if (!(await moveRecord({ id, index: to }))) return; } catch (e) { return; }
    refocus('[data-drag-id="' + id + '"] .mv-' + dir, '[data-drag-id="' + id + '"] .mv-' + (dir === 'up' ? 'down' : 'up'));
  };
  return el('span', { class: 'move-btns' },
    el('button', { type: 'button', class: 'btn small ghost mv-up', title: 'Move up', 'aria-label': 'Move up',
      disabled: i === 0, onclick: () => go(i - 1, 'up') }, '↑'),
    el('button', { type: 'button', class: 'btn small ghost mv-down', title: 'Move down', 'aria-label': 'Move down',
      disabled: i === list.length - 1, onclick: () => go(i + 1, 'down') }, '↓'));
}

/** Edit (or, with no id, create) a checklist item or expense in a dialog. */
function editListItem(kind, id) {
  const spec = kind === 'todo'
    ? { label: 'checklist item', path: '/checklist', fields: todoFields(), read: (f) => { const v = f.read(); v.done = v.done === 'true'; return v; } }
    : { label: 'expense', path: '/expenses', fields: expenseFields(), read: readExpense };
  const found = id ? findItem(id) : null;
  if (id && !found) return;
  let values = found ? found.obj : {};
  if (!found && kind === 'expense') {
    const last = state.trip.expenses[state.trip.expenses.length - 1];
    values = { currency: last ? last.currency : displayCurrency(state.trip) };
  }
  const f = form(spec.fields, values);
  const base = found ? snapshotOf(found.obj) : null; // as loaded: the base of a version-checked save
  const actions = [
    { label: 'Cancel', class: 'ghost', onclick: () => true },
    { label: found ? 'Save' : 'Add', class: 'primary', onclick: async () => {
      let v;
      try { v = spec.read(f); } catch (err) { toast(err.message, true); return false; }
      if (found) {
        const saved = await saveRecord(id, v, base);
        if (!saved) return false;
        savedToast(saved);
      } else {
        await write('POST', spec.path, v);
        toast('Added');
      }
    } },
  ];
  if (found) {
    actions.unshift({ label: 'Delete…', class: 'danger left', onclick: async () => {
      const name = found.obj.label || 'this ' + spec.label;
      if (!confirm('Delete "' + name + '"?')) return false;
      if (!(await deleteRecord(id, base))) return false;
    } });
  }
  modal((found ? 'Edit ' : 'New ') + spec.label, f.node, actions, { editing: found ? id : null });
}

// -- checklist

function todoFields() {
  return [
    { key: 'label', label: 'Item', wide: true, placeholder: 'e.g. Book the ferry' },
    { key: 'notes', label: 'Notes', type: 'textarea', wide: true },
    { key: 'done', label: 'Status', type: 'select', options: [['false', 'To do'], ['true', 'Done']], wide: true },
  ];
}

export function checklistSection(t) {
  const items = t.checklist;
  const done = items.filter((c) => c.done).length;
  const list = el('ul', { class: 'checklist' });
  dropZone(list, 'checklist', null);
  items.forEach((c, i) => {
    const handle = el('span', { class: 'handle', 'aria-hidden': 'true', title: 'Drag to reorder' }, '⋮⋮');
    const box = el('input', { type: 'checkbox', class: 'todo-box', 'aria-label': c.label || 'Untitled item' });
    box.checked = !!c.done;
    box.addEventListener('change', async () => {
      try { await write('PATCH', '/items/' + encodeURIComponent(c.id), { done: box.checked }); } catch (e) { box.checked = !box.checked; return; }
      refocus('#todo-' + c.id + ' .todo-box');
    });
    const row = el('li', { class: 'todo' + (c.done ? ' done' : ''), id: 'todo-' + c.id }, handle, box,
      el('div', { class: 'grow todo-main' },
        el('span', { class: 'todo-label' }, c.label || 'Untitled item'),
        c.notes ? el('div', { class: 'notes small' }, c.notes) : null),
      moveButtons(items, i),
      btn('Edit', () => editListItem('todo', c.id), 'small ghost'));
    draggable(row, handle, 'checklist', c.id);
    list.append(row);
  });
  // Quick add: type a label and press Enter.
  const quick = el('input', { type: 'text', class: 'quick-add', placeholder: 'Add an item and press Enter', 'aria-label': 'New checklist item' });
  const add = async () => {
    const label = quick.value.trim();
    if (!label) { editListItem('todo'); return; }
    try { await write('POST', '/checklist', { label }); } catch (e) { return; }
    refocus('#sec-checklist .quick-add');
  };
  quick.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); add(); } });
  return el('section', { class: 'block', id: 'sec-checklist' },
    el('div', { class: 'block-head' }, el('h2', {}, 'Checklist'),
      items.length ? el('span', { class: 'progress small muted', title: done + ' of ' + items.length + ' done' },
        el('span', { class: 'progress-bar', 'aria-hidden': 'true' }, progressFill(done, items.length)),
        done + ' of ' + items.length + ' done') : null,
      el('span', { class: 'spacer' })),
    items.length ? list : el('p', { class: 'muted' }, 'No checklist items.'),
    el('div', { class: 'quick-row' }, quick, btn('+ Add', add, 'small')));
}

function progressFill(done, total) {
  const n = el('span', { class: 'progress-fill' });
  n.style.width = (total ? Math.round((done / total) * 100) : 0) + '%';
  return n;
}

// -- budget

const EXPENSE_CATEGORIES = ['Flights', 'Lodging', 'Food', 'Transport', 'Activities', 'Other'];
const EXPENSE_STATUSES = ['paid', 'planned', 'estimated'];
const CURRENCIES = ['USD', 'EUR', 'GBP', 'CAD', 'AUD', 'JPY', 'CHF', 'MXN', 'NZD', 'SEK', 'NOK', 'DKK'];

function expenseFields() {
  return [
    { key: 'label', label: 'Expense', wide: true, placeholder: 'e.g. Ferry tickets' },
    { key: 'category', label: 'Category', list: 'wl-exp-categories' },
    { key: 'status', label: 'Status', list: 'wl-exp-statuses', placeholder: 'paid, planned, estimated' },
    { key: 'amount', label: 'Amount', inputmode: 'decimal', placeholder: 'e.g. 84.50', get: (v) => amountInput(v.amount) },
    { key: 'currency', label: 'Currency', list: 'wl-currencies', maxlength: '3', autocapitalize: 'characters', placeholder: 'USD' },
    { key: 'detail', label: 'Detail', type: 'textarea', wide: true },
  ];
}

function readExpense(f) {
  const v = f.read();
  const amt = v.amount.trim().replace(/,/g, '');
  if (amt !== '' && !/^-?(\d+\.?\d*|\.\d+)$/.test(amt)) throw new Error('Amount must be a plain number, e.g. 84.50');
  v.amount = amt === '' ? null : Number(amt);
  v.currency = v.currency.trim().toUpperCase();
  if (v.currency && !/^[A-Z]{3}$/.test(v.currency)) throw new Error('Currency must be a 3-letter code, e.g. USD');
  return v;
}

function budgetLists(t) {
  if (!$('#wl-exp-categories')) {
    document.body.append(
      el('datalist', { id: 'wl-exp-categories' }, EXPENSE_CATEGORIES.map((c) => el('option', { value: c }))),
      el('datalist', { id: 'wl-exp-statuses' }, EXPENSE_STATUSES.map((c) => el('option', { value: c }))));
  }
  // The expense form's currency suggestions; any other code can be typed.
  const cur = el('datalist', { id: 'wl-currencies' }, currencyChoices(t).map((c) => el('option', { value: c })));
  const old = $('#wl-currencies');
  if (old) old.replaceWith(cur); else document.body.append(cur);
}

/** The trip's budget currency: its own setting, else its first expense's, else USD
 *  (an empty display_currency means automatic). */
function displayCurrency(t) {
  if (t.display_currency) return t.display_currency;
  const first = t.expenses.find((x) => x.currency);
  return first ? first.currency : 'USD';
}

const fxRates = () => (state.fx && state.fx.available && state.fx.rates) || null;

/** Rate-table currencies (or a short default list without one), plus every
 *  currency the trip already uses. */
function currencyChoices(t) {
  const rates = fxRates();
  const set = new Set(rates ? Object.keys(rates) : CURRENCIES);
  t.expenses.forEach((x) => { if (x.currency) set.add(x.currency); });
  set.add(displayCurrency(t));
  return [...set].sort();
}

/** amount in `from` expressed in `to`, via the EUR base; null without a rate.
 *  Mirrors wanderlost/fx.py convert(). */
function convert(amount, from, to, rates) {
  if (from === to) return amount;
  const a = rates && rates[from], b = rates && rates[to];
  return a && b ? amount / a * b : null;
}

/** Per-currency totals folded into one currency. Currencies without a rate
 *  are left out and listed in `excluded` ({ cur, count }). */
function convertedTotals(totals, target, rates) {
  const out = { total: 0, paid: 0, excluded: [] };
  for (const b of totals) {
    const priced = b.count - b.unpriced;
    const total = convert(b.total, b.cur, target, rates);
    if (total == null) { if (priced) out.excluded.push({ cur: b.cur, count: priced }); continue; }
    out.total += total;
    out.paid += convert(b.paid, b.cur, target, rates);
  }
  const r2 = (n) => Math.round(n * 100) / 100;
  out.total = r2(out.total); out.paid = r2(out.paid); out.due = r2(out.total - out.paid);
  return out;
}

function fmtCurrency(n, cur) {
  try { return new Intl.NumberFormat(undefined, { style: 'currency', currency: cur }).format(n); } catch (e) { return fmtMoney(n) + ' ' + cur; }
}
function fmtRateDate(s) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(s || '');
  if (!m) return s || '';
  return new Date(Date.UTC(+m[1], +m[2] - 1, +m[3])).toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric', timeZone: 'UTC' });
}

/** The combined total in the display currency, under the per-currency table. */
function convertedBlock(t, totals) {
  const target = displayCurrency(t);
  const pick = el('select', { class: 'display-cur', 'aria-label': 'Show totals in' },
    currencyChoices(t).map((c) => el('option', { value: c }, c)));
  pick.value = target;
  pick.addEventListener('change', async () => {
    try { await write('PATCH', '', { display_currency: pick.value }); } catch (e) { return; }
    refocus('#sec-budget .display-cur');
  });
  const update = btn('Update rates', () => loadFx(true), 'small ghost', 'Fetch the latest ECB reference rates');
  const rates = fxRates();
  const head = el('label', { class: 'small muted' }, 'Show totals in ', pick);
  if (!state.fx) return el('div', { class: 'budget-converted' }, head, el('p', { class: 'small muted' }, 'Loading exchange rates…'));
  if (!rates) {
    return el('div', { class: 'budget-converted' }, head,
      el('p', { class: 'small muted' }, 'Exchange rates unavailable — totals are shown per currency only. ', update));
  }
  if (!rates[target] && !totals.every((b) => b.cur === target)) {
    return el('div', { class: 'budget-converted' }, head,
      el('p', { class: 'small muted' }, 'No exchange rate for ' + target + '; choose another currency to see a combined total.'));
  }
  const c = convertedTotals(totals, target, rates);
  const ex = c.excluded.map((e) => e.count + (e.count === 1 ? ' expense' : ' expenses') + ' in ' + e.cur);
  return el('div', { class: 'budget-converted' }, head,
    el('p', { class: 'converted-line' },
      el('strong', {}, '≈ ' + fmtCurrency(c.total, target) + ' total'),
      ' · ≈ ' + fmtCurrency(c.paid, target) + ' paid so far · ≈ ' + fmtCurrency(c.due, target) + ' still to pay'),
    el('p', { class: 'small muted' }, 'Approximate · ECB reference rates, ' + fmtRateDate(state.fx.date) + ' ', update),
    ex.length ? el('p', { class: 'small muted' }, 'Excludes ' + ex.join(', ') + ' — no rate available.') : null);
}

export function budgetSection(t) {
  budgetLists(t);
  const items = t.expenses;
  const totals = budgetTotals(items);
  const list = el('div', { class: 'expenses' });
  dropZone(list, 'expenses', null);
  items.forEach((x, i) => {
    const handle = el('span', { class: 'handle', 'aria-hidden': 'true', title: 'Drag to reorder' }, '⋮⋮');
    const status = (x.status || '').trim();
    const row = el('div', { class: 'expense', id: 'expense-' + x.id }, handle,
      el('div', { class: 'grow expense-main' },
        el('div', { class: 'entry-top' }, el('strong', {}, x.label || 'Untitled expense'),
          x.category ? el('span', { class: 'tag' }, x.category) : null,
          status ? el('span', { class: 'tag status-' + (EXPENSE_STATUSES.includes(status.toLowerCase()) ? status.toLowerCase() : 'other') }, status) : null),
        x.detail ? el('div', { class: 'notes small' }, x.detail) : null),
      el('div', { class: 'amount' + (typeof x.amount === 'number' ? '' : ' muted') },
        typeof x.amount === 'number' ? fmtMoney(x.amount) : '—', ' ', el('span', { class: 'cur' }, x.currency || 'USD')),
      moveButtons(items, i),
      btn('Edit', () => editListItem('expense', x.id), 'small ghost'));
    draggable(row, handle, 'expenses', x.id);
    list.append(row);
  });
  const headTotals = totals.length
    ? el('span', { class: 'small muted' }, 'Total ' + totals.map((b) => fmtMoney(b.total) + ' ' + b.cur).join(' · '))
    : null;
  const foot = totals.length ? el('table', { class: 'budget-totals small' },
    el('thead', {}, el('tr', {}, el('th', {}, 'Currency'), el('th', {}, 'Total'), el('th', {}, 'Paid so far'), el('th', {}, 'Still to pay'))),
    el('tbody', {}, totals.map((b) => el('tr', {},
      el('th', { scope: 'row' }, b.cur),
      el('td', {}, fmtMoney(b.total)),
      el('td', {}, fmtMoney(b.paid)),
      el('td', {}, fmtMoney(Math.round((b.total - b.paid) * 100) / 100),
        b.unpriced ? el('div', { class: 'muted' }, b.unpriced + (b.unpriced === 1 ? ' item' : ' items') + ' without an amount') : null))))) : null;
  return el('section', { class: 'block', id: 'sec-budget' },
    el('div', { class: 'block-head' }, el('h2', {}, 'Budget'), headTotals, el('span', { class: 'spacer' }),
      btn('+ Add expense', () => editListItem('expense'), 'small')),
    items.length ? list : el('p', { class: 'muted' }, 'No expenses.'),
    foot, totals.length ? convertedBlock(t, totals) : null);
}
