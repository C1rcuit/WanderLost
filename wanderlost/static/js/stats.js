/* The stats strip atop the trips page, computed in the browser from
 * GET /api/trips and each trip's own JSON (no route of its own).
 * tripStats() is pure (tested under gjs); statsStrip() draws it. */

import { el, budgetTotals, fmtMoney, fmtDate } from './util.js';

const DATE_RE = /^(\d{4})-(\d{2})-(\d{2})$/;
const dayNum = (s) => {
  const m = DATE_RE.exec(s || '');
  return m ? Date.UTC(+m[1], +m[2] - 1, +m[3]) / 86400000 : null;
};

/** The trip's first and last day: its own dates, else its days' dates. */
export function tripSpan(t) {
  const dated = (t.days || []).map((d) => dayNum(d.date)).filter((n) => n !== null);
  let start = dayNum(t.start_date);
  let end = dayNum(t.end_date);
  if (start === null && dated.length) start = Math.min(...dated);
  if (end === null && dated.length) end = Math.max(...dated);
  if (start === null) start = end;
  if (end === null) end = start;
  if (start !== null && end < start) end = start;
  return start === null ? null : { start, end };
}

/** Today's date ("YYYY-MM-DD") in the browser's own zone. */
export function localToday(now = new Date()) {
  const p = (n) => String(n).padStart(2, '0');
  return now.getFullYear() + '-' + p(now.getMonth() + 1) + '-' + p(now.getDate());
}

/** Figures for the strip, from full trips (as GET /api/trips/<slug>) and
 *  today's date ("YYYY-MM-DD"):
 *   trips        how many trips
 *   countries    distinct country codes of the itinerary entries (ideas are
 *                not visits), sorted
 *   days         days on the road: each trip's span, first to last day
 *                inclusive (its dates, else its days' dates; a trip with
 *                neither counts its days), all trips, past and planned
 *   daysPast     the part of `days` up to and including today
 *   next         the next trip to start after today: { slug, name, date,
 *                inDays }, or null
 *   current      a trip under way today: { slug, name, day, of }, or null
 *   spent        per currency, what expenses marked paid add up to,
 *                [{ cur, paid, total }], biggest count first (no conversion)
 */
export function tripStats(trips, today) {
  const now = dayNum(today);
  const countries = new Set();
  let days = 0, daysPast = 0;
  let next = null, current = null;
  const expenses = [];
  for (const t of trips) {
    for (const d of t.days || []) {
      for (const e of d.entries || []) {
        const cc = (e.country_code || '').trim().toUpperCase();
        if (/^[A-Z]{2}$/.test(cc)) countries.add(cc);
      }
    }
    (t.expenses || []).forEach((x) => expenses.push(x));
    const span = tripSpan(t);
    if (!span) { days += (t.days || []).length; continue; }
    const len = span.end - span.start + 1;
    days += len;
    if (now !== null) {
      daysPast += Math.max(0, Math.min(len, now - span.start + 1));
      if (span.start > now && (!next || span.start < next.at)) {
        next = { slug: t.slug, name: t.name || 'Untitled trip', date: t.start_date || isoDay(span.start), inDays: span.start - now, at: span.start };
      }
      if (span.start <= now && now <= span.end && (!current || span.start > current.at)) {
        current = { slug: t.slug, name: t.name || 'Untitled trip', day: now - span.start + 1, of: len, at: span.start };
      }
    }
  }
  if (next) delete next.at;
  if (current) delete current.at;
  const spent = budgetTotals(expenses).filter((b) => b.count - b.unpriced > 0)
    .sort((a, b) => b.count - a.count || a.cur.localeCompare(b.cur))
    .map((b) => ({ cur: b.cur, paid: b.paid, total: b.total }));
  return { trips: trips.length, countries: [...countries].sort(), days, daysPast, next, current, spent };
}

function isoDay(n) {
  return new Date(n * 86400000).toISOString().slice(0, 10);
}

/** 🇫🇷 from "FR" (regional indicator symbols). */
export const flag = (cc) => String.fromCodePoint(...[...cc].map((c) => 0x1f1a5 + c.charCodeAt(0)));

function fmtCur(n, cur) {
  try { return new Intl.NumberFormat(undefined, { style: 'currency', currency: cur }).format(n); } catch (e) { return fmtMoney(n) + ' ' + cur; }
}

const plural = (n, one, many) => n + ' ' + (n === 1 ? one : many);

function tile(label, value, sub, title) {
  return el('div', { class: 'stat', title: title || null },
    el('span', { class: 'stat-label' }, label),
    el('strong', { class: 'stat-value' }, value),
    sub ? el('span', { class: 'stat-sub' }, sub) : null);
}

/** The strip's tiles for tripStats() output. */
export function statsStrip(s) {
  const tiles = [
    tile('Trips', String(s.trips)),
    tile('Countries', String(s.countries.length),
      s.countries.length ? s.countries.slice(0, 8).map(flag).join(' ') + (s.countries.length > 8 ? ' …' : '') : 'none set yet',
      s.countries.length ? s.countries.join(', ') + ' (from the itinerary entries\' country codes)'
        : 'Countries come from entries placed with the place search'),
    tile('Days on the road', String(s.days), s.days ? plural(s.daysPast, 'day', 'days') + ' so far' : null,
      'Every trip from its first to its last day, past and planned'),
  ];
  if (s.current) {
    tiles.push(tile('On the road', 'Day ' + s.current.day + ' of ' + s.current.of, s.current.name));
  }
  if (s.next) {
    tiles.push(tile('Next departure', s.next.inDays === 1 ? 'Tomorrow' : 'In ' + s.next.inDays + ' days',
      s.next.name, s.next.name + ' starts ' + fmtDate(s.next.date)));
  } else if (!s.current) {
    tiles.push(tile('Next departure', '—', 'nothing planned'));
  }
  if (s.spent.length) {
    const lines = s.spent.map((b) => fmtCur(b.paid, b.cur));
    tiles.push(tile('Spent', lines[0], lines.length > 1 ? lines.slice(1, 4).join(' · ') + (lines.length > 4 ? ' …' : '') : null,
      'Expenses marked paid, per currency (not converted):\n'
        + s.spent.map((b) => b.cur + ': ' + fmtCur(b.paid, b.cur) + ' paid of ' + fmtCur(b.total, b.cur) + ' budgeted').join('\n')));
  }
  return el('section', { class: 'stats-strip', 'aria-label': 'Travel stats' }, tiles);
}
