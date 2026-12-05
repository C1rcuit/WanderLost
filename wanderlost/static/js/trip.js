/* The trip view: shell and layout, the hero band, the itinerary (days,
 * entries, travel legs), flights, reservations and their editors. */

import { el, fill, btn, toast, fmtDate, fmtDateTime, fmtRange, fmtDistance, addDays, hasCoords, dayColor, pinColor, categoryColor, inkOn, safeLink, svgIcon, $, PALETTE, validColor, setDayOverrides, directionsLink } from './util.js';
import { state, api, write, tpath, fileUrl, findItem, entryHome, allEntries, onRender, rerender, saveCollapsed } from './state.js';
import { modal, form, pickFiles, upload } from './ui.js';
import { draggable, dropZone } from './dnd.js';
import { ACCEPT_IMG, gallery, filesPanel, photoThumbs, attachmentChips, syncPhotos } from './media.js';
import { setupMap, teardownMap, drawMap, setupDivider, setupPickMap, setMapMin, selectDay, viewOnMap, showInList, showDayOnMap } from './map.js';
import { holdPosition } from './reveal.js';
import { passes, dayHidden, toggleTag, tagActive, resetFilter } from './filters.js';
import { placeSearch, reverseLookup, findDuplicates } from './places.js';
import { checklistSection, budgetSection, loadFx } from './lists.js';
import { tripFields } from './trips.js';
import { applyLayout, showPane, mobileMode, setMobileMode, setPointsList } from './layout.js';
import { sectionNav, markSection } from './sections.js';
import { exportLink, calendarLink } from './transfer.js';
import { sunLabel } from './sun.js';
import { loadAccess, shareDialog, leaveTrip } from './accounts.js';
import { startLive, noteFocus, presenceCluster, applyMarkers } from './live.js';
import { saveRecord, deleteRecord, moveRecord, snapshotOf, savedToast } from './conflict.js';

// Suggestions when the category registry has not loaded.
const CATEGORIES = ['stop', 'activity', 'food', 'lodging', 'transport', 'shopping', 'other'];

onRender(renderTrip);

export async function showTrip(slug) {
  const app = $('#app');
  if (state.slug !== slug) {
    teardownMap();
    state.slug = slug;
    state.selectedDay = null;
    state.framed = false;
    state.collapsed = new Set(JSON.parse(localStorage.getItem('wl-collapsed-' + slug) || '[]'));
    resetFilter();
  }
  try {
    [state.trip] = await Promise.all([api('GET', tpath('')), loadAccess()]);
    setDayOverrides(state.trip.days);
  } catch (e) {
    app.className = 'page';
    fill(app, el('div', { class: 'pad' },
      el('p', { class: 'error' }, e.message),
      el('p', { class: 'muted' }, 'If trip.json was edited by hand, fix the file (the previous saved version is beside it as trip.json.bak) and reload.'),
      el('a', { href: '#/' }, '← All trips')));
    return;
  }
  if (!$('.trip-layout')) buildTripShell();
  renderTrip();
  startLive(slug); // presence + live updates (live.js); a no-op if already running for this trip
  loadFx();
  // A global search result asked for this trip: bring its hit into view.
  const want = state.reveal;
  state.reveal = null;
  if (want && want.slug === slug && want.id && findItem(want.id)) showInList(want.id);
}

function buildTripShell() {
  const app = $('#app');
  app.className = 'trip-page';
  const width = parseFloat(localStorage.getItem('wl-map-width')) || 45;
  const layout = el('div', { class: 'trip-layout' + (localStorage.getItem('wl-map-min') === '1' ? ' map-min' : '') });
  layout.style.setProperty('--map-w', width + '%');
  const divider = el('div', { class: 'divider', role: 'separator', tabindex: '0', 'aria-orientation': 'vertical',
    'aria-label': 'Resize map (arrow keys), double-click to minimise', title: 'Drag to resize the map · double-click to minimise' });
  const mapBar = el('div', { class: 'map-bar' });
  const mapPane = el('section', { class: 'map-pane', 'aria-label': 'Map' },
    mapBar, el('details', { class: 'map-filters' }),
    el('div', { class: 'map-stage' },
      el('aside', { class: 'map-points', id: 'map-points', 'aria-label': 'Pins in view' }), el('div', { id: 'map' }),
      // Collapsed sidebar: only this small arrow on the map's left edge (CSS shows it under .no-points).
      el('button', { type: 'button', class: 'points-open', 'aria-controls': 'map-points', 'aria-label': 'Show pins in view',
        title: 'Show the pins-in-view list', onclick: () => setPointsList(true) }, '›')),
    btn('Show map', () => setMapMin(false), 'small restore-map'));
  const itinerary = el('section', { class: 'itinerary', 'aria-label': 'Itinerary' });
  layout.append(itinerary, divider, mapPane);
  // Switch mode (narrow screens): the Map / Itinerary toggle, reachable from both.
  const toggle = el('div', { class: 'pane-toggle segmented', role: 'group', 'aria-label': 'Show' },
    [['list', 'Itinerary'], ['map', 'Map']].map(([value, label]) =>
      el('button', { type: 'button', class: 'seg', dataset: { value }, onclick: () => showPane(value) }, label)));
  fill(app, layout, toggle);
  applyLayout();
  setupDivider(layout, divider);
  setupMap();
  itinerary.addEventListener('scroll', spySoon, { passive: true });
  new ResizeObserver(spySoon).observe(itinerary);
}

// -- the sticky day selector and its scroll-spy (which also marks the section tab)

let spyQueued = false;
function spySoon() {
  if (spyQueued) return;
  spyQueued = true;
  requestAnimationFrame(() => { spyQueued = false; spy(); noteFocus(); });
}
window.addEventListener('scroll', spySoon, { passive: true });
window.addEventListener('resize', spySoon, { passive: true });

/** Mark the day whose section is under the selector (the last one whose
 *  top has scrolled up to the selector's bottom edge). Reads only: it never
 *  scrolls the page. */
function spy() {
  const nav = $('.section-nav');
  const layout = $('.trip-layout');
  if (nav && layout) layout.style.setProperty('--tabs-h', nav.offsetHeight + 'px');
  markSection($('.itinerary'));
  const strip = $('.day-strip');
  if (!strip || !strip.offsetHeight) return;
  const line = strip.getBoundingClientRect().bottom + 4;
  const days = [...document.querySelectorAll('.days > .day')];
  let current = days[0];
  for (const d of days) {
    if (d.getBoundingClientRect().top <= line) current = d; else break;
  }
  if (current) markDay(current.id.slice(4));
}

function markDay(id) {
  const strip = $('.day-strip');
  if (!strip) return;
  for (const c of strip.querySelectorAll('.day-chip')) {
    const on = c.dataset.day === id;
    if (on === c.classList.contains('active')) continue;
    c.classList.toggle('active', on);
    if (on) {
      c.setAttribute('aria-current', 'true');
      // Keep the active chip within the strip's own horizontal scroll, clear
      // of its side padding (the strip is full-bleed; the padding lines the
      // chips up with the page), so Day 1 scrolls back to the very start.
      const cs = getComputedStyle(strip);
      const padL = parseFloat(cs.paddingLeft) || 0, padR = parseFloat(cs.paddingRight) || 0;
      if (c.offsetLeft - padL < strip.scrollLeft) strip.scrollLeft = c.offsetLeft - padL;
      else if (c.offsetLeft + c.offsetWidth + padR > strip.scrollLeft + strip.clientWidth) {
        strip.scrollLeft = c.offsetLeft + c.offsetWidth + padR - strip.clientWidth;
      }
    } else c.removeAttribute('aria-current');
  }
}

function goToDay(id) {
  const node = document.getElementById('day-' + id);
  if (!node) return;
  markDay(id);
  const reduce = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  node.scrollIntoView({ behavior: reduce ? 'auto' : 'smooth', block: 'start' });
}

function shortDate(s) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(s || '');
  if (!m) return '';
  return new Date(Date.UTC(+m[1], +m[2] - 1, +m[3])).toLocaleDateString(undefined, { day: 'numeric', month: 'short', timeZone: 'UTC' });
}

/** The day selector: one chip per day. It sticks under the tabs while the
 *  itinerary scrolls (CSS position: sticky), shows the day in view, and a
 *  click scrolls that day into view. */
function dayStrip(t) {
  if (t.days.length < 2) return null;
  return el('nav', { class: 'day-strip', 'aria-label': 'Days' }, t.days.map((d, i) => {
    const chip = el('button', { type: 'button', class: 'day-chip', dataset: { day: d.id },
      title: 'Day ' + (i + 1) + (d.title ? ': ' + d.title : '') + (d.date ? ' · ' + fmtDate(d.date) : ''),
      onclick: () => goToDay(d.id) },
    el('span', { class: 'day-chip-n' }, 'Day ' + (i + 1)), d.date ? el('span', { class: 'day-chip-d' }, shortDate(d.date)) : null);
    chip.style.setProperty('--day-color', dayColor(i));
    return chip;
  }));
}

function renderTrip() {
  const t = state.trip;
  if (!t) return;
  // A server older than this page (not yet restarted) sends neither list.
  if (!Array.isArray(t.checklist)) t.checklist = [];
  if (!Array.isArray(t.expenses)) t.expenses = [];
  if (!Array.isArray(t.ideas)) t.ideas = [];
  document.title = (t.name || 'Trip') + ' · Wanderlost';
  $('#crumb').textContent = t.name || '';
  const pane = $('.itinerary');
  if (!pane) return;
  closeTripMenu(false); // its button is about to be replaced
  // Keep the scroll position across the redraw on whichever scroller moves
  // the list: the pane itself on wide screens, the page on phones (where
  // the pane's own scrollTop is always 0).
  const scroll = pane.scrollTop;
  const pageY = window.scrollY;
  fill(pane,
    tripHeader(t),
    sectionNav(t),
    itinerarySection(t), ideasSection(t), flightsSection(t), reservationsSection(t), checklistSection(t), budgetSection(t));
  pane.scrollTop = scroll;
  if (window.scrollY !== pageY) window.scrollTo(0, pageY);
  applyLayout();
  drawMap();
  spy();
  applyMarkers(); // live "changed elsewhere" markers survive the redraw
  noteFocus();
}

/** The hero band: the cover full width (or a theme gradient without one),
 *  with the trip's name, dates and summary laid over it. */
function tripHeader(t) {
  const hero = el('div', { class: 'hero' + (t.cover ? ' has-cover' : '') },
    // the hero is the trip page's largest paint: fetched first (perf pass, Dec 4)
    t.cover ? el('img', { class: 'hero-img', fetchpriority: 'high', src: fileUrl(t.cover.file), alt: t.cover.caption || 'Trip cover',
      onclick: () => gallery([t.cover], 0) }) : null,
    el('div', { class: 'hero-shade', 'aria-hidden': 'true' }),
    // One row across the top: the cover's caption (cut short with an
    // ellipsis when it meets the buttons), then Trip Functions and Edit trip.
    el('div', { class: 'hero-top' },
      t.cover && t.cover.caption ? el('span', { class: 'hero-cap', title: t.cover.caption }, t.cover.caption) : null,
      el('div', { class: 'hero-actions' }, presenceCluster(), tripMenuButton(), btn('Edit trip', editTrip, 'small glass'))),
    el('div', { class: 'hero-text' },
      canEdit() ? null : el('span', { class: 'role-chip', title: 'You can read this trip; changes are refused' }, 'View only'),
      el('h1', {}, t.name || 'Untitled trip'),
      el('p', { class: 'hero-dates' }, fmtRange(t.start_date, t.end_date)),
      t.summary ? el('p', { class: 'hero-summary' }, t.summary) : null));
  return el('header', { class: 'trip-head' }, hero,
    t.notes ? el('p', { class: 'notes trip-notes' }, t.notes) : null);
}

// -- "Trip Functions": the trip's other actions, in one menu beside Edit trip

// The open trip's role (see accounts.js). Without an answer the page acts
// as before; the server is what refuses.
const role = () => (state.access && state.access.role) || 'admin';
const canEdit = () => role() !== 'viewer';
const canShare = () => !state.access || state.access.can_share;

const hasDates = (t) => t.start_date || t.end_date || t.days.some((d) => d.date) || t.flights.length || t.reservations.length;

async function pickCover() {
  const files = await pickFiles(ACCEPT_IMG);
  if (files.length) await upload('cover', 'trip', files.slice(0, 1));
}

async function removeCover() {
  if (confirm('Remove the cover image? The file is deleted.')) await write('PATCH', '', { cover: null });
}

/** The menu's contents, in groups (a separator between groups). Buttons run
 *  the same handlers they ran from the itinerary bar and the cover band;
 *  the two downloads are the same links. */
function tripFunctions(t) {
  const slug = t.slug || state.slug;
  const access = [canShare() && state.me && state.me.accounts ? btn('Share…', shareDialog, '', 'Who can see and edit this trip') : null,
    role() === 'editor' || role() === 'viewer' ? btn('Leave trip', leaveTrip, '', 'Remove your own access (the trip stays)') : null];
  const edit = canEdit(); // a viewer's menu: sharing and the downloads only
  return [
    access,
    [edit && (t.days.length || t.ideas.length) ? btn('Fetch photos', syncPhotos, '', 'Fetch photos for every entry that has a location and no photos yet') : null,
      edit && hasDates(t) ? btn('Shift dates…', shiftDatesDialog, '', 'Move the whole trip earlier or later') : null],
    edit ? [btn(t.cover ? 'Replace cover' : 'Add cover', pickCover), t.cover ? btn('Remove cover', removeCover) : null] : [],
    [exportLink(slug, ''), calendarLink(slug, '')],
  ].map((g) => g.filter(Boolean)).filter((g) => g.length);
}

function tripMenuButton() {
  return el('button', { type: 'button', class: 'btn small glass trip-functions', 'aria-haspopup': 'menu', 'aria-expanded': 'false',
    'aria-controls': 'trip-menu', title: 'Photos, dates, cover, export and calendar', onclick: toggleTripMenu },
  'Trip Functions', svgIcon([['path', { d: 'm6 9 6 6 6-6' }]], 'menu-caret', 16));
}

let tripMenu = null; // the open menu, if any

function closeTripMenu(refocus) {
  if (tripMenu) tripMenu.close(refocus);
}

/** The menu pattern of the view options (gear): a box on the page body,
 *  closed by an outside tap, Escape or Tab, plus menu keyboard use (arrows,
 *  Home, End). Choosing an item closes the menu, then runs it. */
function toggleTripMenu(ev) {
  if (tripMenu) { closeTripMenu(false); return; }
  const button = ev.currentTarget;
  const menu = el('div', { class: 'pop-menu trip-menu', id: 'trip-menu', role: 'menu', 'aria-label': 'Trip functions' });
  tripFunctions(state.trip).forEach((group, i) => {
    if (i) menu.append(el('div', { class: 'menu-sep', role: 'separator' }));
    for (const item of group) {
      item.className = 'menu-item';
      item.setAttribute('role', 'menuitem');
      item.tabIndex = -1;
      if (item.tagName === 'A') {
        // A download link: let the browser follow it, then close.
        item.addEventListener('click', () => setTimeout(() => closeTripMenu(false), 0));
      } else {
        // The item's own handler runs after the menu is gone (capture
        // phase first), so a dialog it opens takes the focus.
        item.addEventListener('click', () => closeTripMenu(true), { capture: true });
      }
      menu.append(item);
    }
  });
  const items = () => [...menu.querySelectorAll('.menu-item')];
  const move = (i) => { const list = items(); if (list.length) list[(i + list.length) % list.length].focus({ preventScroll: true }); };
  const onDoc = (e) => { if (!menu.contains(e.target) && !button.contains(e.target)) closeTripMenu(false); };
  // A fixed box would drift from its button: a page or list scroll closes it.
  const onScroll = (e) => { if (!(e.target instanceof Node && menu.contains(e.target))) closeTripMenu(false); };
  const onKey = (e) => {
    const i = items().indexOf(document.activeElement);
    if (e.key === 'Escape') { e.preventDefault(); closeTripMenu(true); }
    else if (e.key === 'Tab') closeTripMenu(false);
    else if (e.key === 'ArrowDown') { e.preventDefault(); move(i + 1); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); move(i < 0 ? -1 : i - 1); }
    else if (e.key === 'Home') { e.preventDefault(); move(0); }
    else if (e.key === 'End') { e.preventDefault(); move(-1); }
  };
  menu.close = (refocus) => {
    menu.remove();
    tripMenu = null;
    button.setAttribute('aria-expanded', 'false');
    document.removeEventListener('pointerdown', onDoc, true);
    document.removeEventListener('keydown', onKey);
    window.removeEventListener('scroll', onScroll, true);
    window.removeEventListener('resize', onScroll);
    if (refocus && button.isConnected) button.focus({ preventScroll: true });
  };
  document.body.append(menu);
  // Under the button, right edges aligned, kept on screen.
  const r = button.getBoundingClientRect();
  const w = menu.offsetWidth;
  menu.style.top = Math.round(r.bottom + 6) + 'px';
  menu.style.left = Math.round(Math.max(8, Math.min(r.right - w, document.documentElement.clientWidth - w - 8))) + 'px';
  tripMenu = menu;
  button.setAttribute('aria-expanded', 'true');
  document.addEventListener('pointerdown', onDoc, true);
  document.addEventListener('keydown', onKey);
  window.addEventListener('scroll', onScroll, true);
  window.addEventListener('resize', onScroll);
  move(0);
}

function editTrip() {
  if (!canEdit()) { toast('You can view this trip but not change it', true); return; }
  const t = state.trip;
  const fields = tripFields();
  if (t.cover) fields.push({ key: 'cover_caption', label: 'Cover caption', wide: true, get: () => t.cover.caption });
  const f = form(fields, t);
  const base = snapshotOf(t);
  modal('Edit trip', f.node, [
    canShare() && { label: 'Delete trip…', class: 'danger left', onclick: async () => {
      if (!confirm('Delete "' + (t.name || 'this trip') + '"? It is moved to the trash (Settings → Trash, for admins) and permanently erased after 30 days.')) return false;
      try { await api('DELETE', tpath('')); location.hash = '#/'; } catch (e) { toast(e.message, true); return false; }
    } },
    { label: 'Cancel', class: 'ghost', onclick: () => true },
    { label: 'Save', class: 'primary', onclick: async () => {
      const v = f.read();
      const caption = v.cover_caption;
      delete v.cover_caption;
      const saved = await saveRecord(null, v, base);
      if (!saved) return false;
      if (t.cover && caption !== undefined && caption !== t.cover.caption) {
        await write('PATCH', '/items/' + encodeURIComponent(t.cover.id), { caption });
      }
      savedToast(saved);
    } },
  ], { editing: '_trip' });
}

// -- itinerary

// Fold / unfold chevrons in the section-nav glyph style: collapse points
// both chevrons in towards the middle, expand points them out.
const FOLD_ICONS = {
  collapse: [['path', { d: 'm7 4 5 5 5-5' }], ['path', { d: 'm7 20 5-5 5 5' }]],
  expand: [['path', { d: 'm7 9 5-5 5 5' }], ['path', { d: 'm7 15 5 5 5-5' }]],
};

/** After a redraw, give the focus back to the new copy of a control that
 *  had it (keyboard use), without letting the focus scroll anything. */
function keepFocus(had, find) {
  if (!had) return;
  const n = find();
  if (n) n.focus({ preventScroll: true });
}

/** Collapse or expand every day, keeping the bar (just tapped) where it is
 *  on screen. */
function foldAll(collapse, ev) {
  const t = state.trip;
  const had = ev && document.activeElement === ev.currentTarget;
  holdPosition(() => $('#sec-itinerary > .block-head'), () => {
    if (collapse) t.days.forEach((d) => state.collapsed.add(d.id)); else state.collapsed.clear();
    saveCollapsed();
    rerender();
  });
  keepFocus(had, () => $('#sec-itinerary .fold-' + (collapse ? 'collapse' : 'expand')));
}

function foldButton(kind, label) {
  return el('button', { type: 'button', class: 'btn small ghost icon-btn fold-' + kind, 'aria-label': label, title: label,
    onclick: (ev) => foldAll(kind === 'collapse', ev) }, svgIcon(FOLD_ICONS[kind], 'fold-icon', 20));
}

/** A day's expand/collapse arrow: the day's header stays where it is on
 *  screen; only what is below it moves. */
function toggleDay(id, ev) {
  const had = ev && document.activeElement === ev.currentTarget;
  const head = () => { const day = document.getElementById('day-' + id); return day && $(':scope > .day-head', day); };
  holdPosition(head, () => {
    if (state.collapsed.has(id)) state.collapsed.delete(id); else state.collapsed.add(id);
    saveCollapsed();
    rerender();
  });
  keepFocus(had, () => { const h = head(); return h && $('.chev', h); });
}

function itinerarySection(t) {
  const sec = el('section', { class: 'block', id: 'sec-itinerary' },
    el('div', { class: 'block-head' }, el('h2', {}, 'Itinerary'), el('span', { class: 'spacer' }),
      t.days.length > 1 ? el('div', { class: 'fold-bar', role: 'group', 'aria-label': 'All days' },
        foldButton('collapse', 'Collapse all'), foldButton('expand', 'Expand all')) : null));
  const daysBox = el('div', { class: 'days' });
  dropZone(daysBox, 'days', null);
  t.days.forEach((d, i) => daysBox.append(dayNode(d, i)));
  sec.append(...[dayStrip(t), daysBox].filter(Boolean));
  if (!t.days.length) sec.append(el('p', { class: 'muted' }, 'No days yet.'));
  sec.append(btn('+ Add day', addDay, 'add-day'));
  return sec;
}

function ideasSection(t) {
  const ideas = t.ideas || [];
  const list = el('ol', { class: 'entries ideas-list' });
  dropZone(list, 'entries', 'ideas');
  ideas.forEach((e, j) => list.append(entryNode(e, j, { idea: true })));
  if (!ideas.length) {
    list.append(el('li', { class: 'drop-hint muted small' },
      'Places you might fit in. Drag an entry here to take it off its day, or drag an idea onto a day.'));
  }
  return el('section', { class: 'block', id: 'sec-ideas' },
    el('div', { class: 'block-head' }, el('h2', {}, 'Ideas'), el('span', { class: 'spacer' }),
      btn('+ Add idea', addIdea, 'small')),
    list);
}

async function addIdea() {
  const res = await write('POST', '/ideas', { title: '' });
  editEntry(res.item.id, null, true);
}

function shiftDatesDialog() {
  const t = state.trip;
  const input = el('input', { type: 'number', step: '1', value: '1', inputmode: 'numeric' });
  const preview = el('p', { class: 'muted small' });
  const first = t.start_date || (t.days.find((d) => d.date) || {}).date || '';
  const update = () => {
    const n = parseInt(input.value, 10) || 0;
    preview.textContent = first && /^\d{4}-\d{2}-\d{2}$/.test(first)
      ? 'The trip would start on ' + fmtDate(addDays(first, n)) + ' instead of ' + fmtDate(first) + '.' : '';
  };
  input.addEventListener('input', update);
  update();
  modal('Shift dates', el('div', {},
    el('p', {}, 'Moves the trip\'s start and end dates, every day, and every flight and reservation by the same number of days. ',
      'A negative number moves them earlier. Times of day stay as they are; ideas have no date and are not affected.'),
    el('label', { class: 'field' }, el('span', {}, 'Days to move'), input), preview), [
    { label: 'Cancel', class: 'ghost', onclick: () => true },
    { label: 'Shift dates', class: 'primary', onclick: async () => {
      const n = Number(input.value);
      if (!Number.isInteger(n) || n === 0) { toast('Enter a whole number of days other than 0', true); return false; }
      const r = await write('POST', '/shift-dates', { days: n });
      toast('Moved ' + r.shifted + ' date' + (r.shifted === 1 ? '' : 's') + ' by ' + n + ' day' + (Math.abs(n) === 1 ? '' : 's'));
    } },
  ]);
}

async function addDay() {
  const days = state.trip.days;
  const last = days[days.length - 1];
  const date = last ? addDays(last.date, 1) : (state.trip.start_date || '');
  const res = await write('POST', '/days', { date, title: '' });
  editDay(res.item.id);
}

/* The day header's Map and Edit buttons: labelled while the day is open;
 * collapsed, the label hides and the glyph shows (app.css), so the title
 * gets the width. */
const MAP_GLYPH = [['path', { d: 'M9 4 3 6v14l6-2 6 2 6-2V4l-6 2-6-2z' }], ['path', { d: 'M9 4v14' }], ['path', { d: 'M15 6v14' }]];
const EDIT_GLYPH = [['path', { d: 'M17 3a2.83 2.83 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5Z' }], ['path', { d: 'm15 5 4 4' }]];
const dayAct = (label, glyph, fn, title) => el('button', { type: 'button', class: 'btn small ghost day-act',
  title, 'aria-label': title, onclick: fn },
  svgIcon(glyph, 'day-act-icon', 16), el('span', { class: 'btn-label' }, label));

function dayNode(d, i) {
  const color = dayColor(i);
  const collapsed = state.collapsed.has(d.id);
  const selected = state.selectedDay === d.id;
  const handle = el('span', { class: 'handle', title: 'Drag to reorder days', 'aria-hidden': 'true' }, '⋮⋮');
  const head = el('div', { class: 'day-head', onclick: (e) => { if (!e.target.closest('button')) selectDay(d.id); } },
    handle,
    el('button', { type: 'button', class: 'chev', 'aria-expanded': String(!collapsed), title: collapsed ? 'Expand' : 'Collapse',
      onclick: (ev) => toggleDay(d.id, ev) }, collapsed ? '▸' : '▾'),
    el('span', { class: 'day-badge' }, 'Day ' + (i + 1)),
    el('div', { class: 'day-title grow' },
      el('strong', {}, d.title || 'Untitled day'),
      el('span', { class: 'muted small' }, ' ', fmtDate(d.date), collapsed ? ' · ' + d.entries.length + ' entries' : '')),
    dayAct('Map', MAP_GLYPH, () => showDayOnMap(d.id), 'Show day on map'),
    dayAct('Edit', EDIT_GLYPH, () => editDay(d.id), 'Edit day'));
  head.querySelector('.day-badge').style.background = color;
  const node = el('section', { class: 'day' + (selected ? ' selected' : '') + (collapsed ? ' collapsed' : '') + (dayHidden(d) ? ' filtered' : ''), id: 'day-' + d.id }, head);
  node.style.setProperty('--day-color', color);
  draggable(node, handle, 'days', d.id);
  dropZone(head, 'entries', d.id, true);
  if (!collapsed) {
    const body = el('div', { class: 'day-body' });
    if (d.notes) body.append(el('p', { class: 'notes small' }, d.notes));
    const list = el('ol', { class: 'entries' });
    dropZone(list, 'entries', d.id);
    d.entries.forEach((e, j) => {
      if (j > 0 || e.travel) list.append(travelNode(e, j));
      list.append(entryNode(e, j, { day: d, di: i }));
    });
    if (!d.entries.length) list.append(el('li', { class: 'drop-hint muted small' }, 'No entries. Add one, or drag entries here.'));
    body.append(list, btn('+ Add entry', () => addEntry(d.id), 'small'));
    const sun = sunNode(d);
    if (sun) body.append(sun);
    node.append(body);
  }
  return node;
}

/** Sunrise and sunset at the day's first pin, on the day's date (sun.js): a
 *  quiet footer line, the last thing in the day's body, so it folds with the
 *  entries. No line at all when there is nothing to compute it from. */
function sunNode(d) {
  const sun = sunLabel(d.date, d.entries.find(hasCoords));
  return sun ? el('p', { class: 'day-sun muted', title: sun.title }, sun.text) : null;
}

function travelNode(e, j) {
  const tr = e.travel;
  const text = tr ? [tr.mode, tr.duration, tr.note].filter(Boolean).join(' · ') : '';
  return el('li', { class: 'travel' + (tr ? '' : ' none'), 'data-travel-for': e.id },
    el('button', { type: 'button', class: 'travel-btn', onclick: () => editEntry(e.id, 'travel'),
      title: j === 0 ? 'Travel to the first stop' : 'Travel from the previous entry' },
      tr ? '↓ ' + text : '+ travel time'));
}

const fmtRating = (n) => (Number.isInteger(n) ? String(n) : n.toFixed(1));

function tagChips(tags) {
  if (!tags || !tags.length) return null;
  return el('div', { class: 'chips tag-chips' }, tags.map((t) => el('button', {
    type: 'button', class: 'tag-chip' + (tagActive(t) ? ' active' : ''), 'aria-pressed': String(tagActive(t)),
    title: tagActive(t) ? 'Stop filtering by this tag' : 'Show only entries tagged ' + t, onclick: () => toggleTag(t) }, '#' + t)));
}

/** One entry in a day (where = { day, di }) or in Ideas (where = { idea: true }). */
function entryNode(e, j, where) {
  const handle = el('span', { class: 'handle', title: 'Drag to reorder, or move to a day or to Ideas', 'aria-hidden': 'true' }, '⋮⋮');
  const color = pinColor(where); // the pin's colour: its day's, or grey for an idea
  const num = el('span', { class: 'num' + (hasCoords(e) ? '' : ' unmapped') + (where.idea ? ' idea' : ''),
    title: hasCoords(e) ? (where.idea ? 'Idea pin' : 'Pin ' + (j + 1)) + (e.category ? ' · ' + e.category : '') : 'No map location' },
    where.idea ? '★' : String(j + 1));
  if (hasCoords(e)) { num.style.background = color; num.style.color = inkOn(color); }
  const cat = e.category ? el('span', { class: 'cat' }, el('span', { class: 'swatch-dot', 'aria-hidden': 'true' }), e.category) : null;
  if (cat) cat.firstChild.style.background = categoryColor(state.categories, e.category); // a label, not the pin
  const time = !where.idea && e.time ? (e.end_time ? e.time + '–' + e.end_time : e.time) : '';
  const node = el('li', { class: 'entry' + (passes(e, where) ? '' : ' filtered'), id: 'entry-' + e.id },
    handle, num,
    el('div', { class: 'entry-main grow' },
      el('div', { class: 'entry-top' },
        el('strong', { class: 'entry-title' }, e.title || 'Untitled entry'),
        time ? el('span', { class: 'muted small' }, time) : null,
        cat ? el('span', { class: 'muted small' }, cat) : null,
        typeof e.rating === 'number' ? el('span', { class: 'rating small', title: 'Rated ' + fmtRating(e.rating) + ' of 5' }, '★ ' + fmtRating(e.rating)) : null),
      e.description ? el('div', { class: 'description small' },
        el('span', { class: 'clamp' }, e.description),
        /^https?:\/\//i.test(e.description_source || '') ? el('a', { class: 'source', href: e.description_source, target: '_blank', rel: 'noopener noreferrer' },
          /wikipedia\.org/i.test(e.description_source) ? 'Wikipedia' : 'Source') : null) : null,
      e.address ? el('div', { class: 'small' }, e.address) : null,
      e.notes ? el('div', { class: 'notes small' }, e.notes) : null,
      (e.cost || e.confirmation || e.link) ? el('div', { class: 'facts small' },
        e.cost ? el('span', {}, 'Cost: ', e.cost) : null,
        e.confirmation ? el('span', {}, 'Conf: ', el('code', {}, e.confirmation)) : null,
        safeLink(e.link)) : null,
      tagChips(e.tags), photoThumbs(e.photos), attachmentChips(e.attachments)),
    el('div', { class: 'entry-actions' },
      directionsLink(e),
      hasCoords(e) ? btn('View on map', () => viewOnMap(e.id), 'small ghost') : null,
      btn('Edit', () => editEntry(e.id), 'small ghost')));
  draggable(node, handle, 'entries', e.id);
  return node;
}

function dayFields() {
  return [
    { key: 'title', label: 'Day title', wide: true, placeholder: 'e.g. Arrival' },
    { key: 'date', label: 'Date', type: 'date' },
    { key: 'notes', label: 'Notes', type: 'textarea', wide: true },
  ];
}

function editDay(id) {
  const found = findItem(id);
  if (!found) return;
  const d = found.obj;
  const f = form(dayFields(), d);
  const mapInfo = el('p', { class: 'muted small wide' },
    d.map_view ? 'This day has a saved map view. ' : 'The map frames this day\'s pins automatically. ',
    'Use the map bar to save or clear a view for the day.');
  const di = state.trip.days.indexOf(d);
  const base = snapshotOf(d);
  let chosen = validColor(d.color);
  const swatchRow = el('div', { class: 'swatches', role: 'group', 'aria-label': 'Day colour' });
  const custom = el('input', { type: 'color', class: 'accent-input', 'aria-label': 'Custom day colour',
    value: chosen || dayColor(di) });
  const markSwatches = () => swatchRow.querySelectorAll('.swatch').forEach((s) =>
    s.setAttribute('aria-pressed', String((s.dataset.value || null) === chosen)));
  swatchRow.append(el('button', { type: 'button', class: 'swatch palette-default', dataset: { value: '' },
    title: 'Automatic — the palette colour for this day', 'aria-label': 'Automatic colour',
    onclick: () => { chosen = null; markSwatches(); } }));
  for (const hex of PALETTE) {
    const s = el('button', { type: 'button', class: 'swatch', dataset: { value: hex }, title: hex,
      'aria-label': 'Day colour ' + hex,
      onclick: () => { chosen = hex; custom.value = hex; markSwatches(); } });
    s.style.background = hex;
    swatchRow.append(s);
  }
  custom.addEventListener('change', () => { chosen = custom.value; markSwatches(); });
  markSwatches();
  const colourRow = el('div', { class: 'setting' }, el('span', { class: 'setting-label' }, 'Colour'),
    el('div', { class: 'accent-row' }, swatchRow, el('label', { class: 'small muted accent-custom' }, 'Custom ', custom)));
  const colourHint = el('p', { class: 'small muted' },
    'Colours this day’s map pins, selector chip and header. Automatic follows the palette and the day’s place in the trip.');
  modal('Edit day', el('div', {}, f.node, colourRow, colourHint, mapInfo), [
    { label: 'Delete day…', class: 'danger left', onclick: async () => {
      if (!confirm('Delete this day and its ' + d.entries.length + ' entries (with their photos and documents)?')) return false;
      if (!(await deleteRecord(id, base))) return false;
    } },
    { label: 'Duplicate', class: 'ghost', onclick: async () => {
      await write('POST', '/days/' + encodeURIComponent(id) + '/duplicate');
      toast('Day duplicated. The copy, with its own copies of the photos and documents, follows this day.');
    } },
    { label: 'Cancel', class: 'ghost', onclick: () => true },
    { label: 'Save', class: 'primary', onclick: async () => {
      const saved = await saveRecord(id, { ...f.read(), color: chosen }, base);
      if (!saved) return false;
      savedToast(saved);
    } },
  ], { editing: id });
}

function entryFields() {
  return {
    main: [
      { key: 'title', label: 'Title', wide: true },
      { key: 'category', label: 'Category', list: 'wl-categories' },
      { key: 'time', label: 'Time', type: 'time' },
      { key: 'end_time', label: 'Until', type: 'time' },
    ],
    location: [
      { key: 'address', label: 'Address', wide: true },
      { key: 'place_name', label: 'Place name', placeholder: 'The name the map knows it by' },
      { key: 'locality', label: 'Town or city' },
      { key: 'lat', label: 'Latitude', type: 'number', step: 'any', num: true },
      { key: 'lng', label: 'Longitude', type: 'number', step: 'any', num: true },
      { key: 'country_code', label: 'Country code', placeholder: 'e.g. PT', maxlength: '2', autocapitalize: 'characters' },
    ],
    description: [
      { key: 'description', label: 'Description (from Wikipedia, or your own)', type: 'textarea', rows: 4, wide: true },
      { key: 'description_source', label: 'Description source (link)', type: 'url', wide: true },
    ],
    details: [
      { key: 'cost', label: 'Cost' },
      { key: 'confirmation', label: 'Confirmation number' },
      { key: 'link', label: 'Link', type: 'url', wide: true },
      { key: 'notes', label: 'Notes (your own words)', type: 'textarea', wide: true },
    ],
    travel: [
      { type: 'heading', label: 'Travel to this entry (from the previous one)' },
      { key: 'travel_mode', label: 'Mode', placeholder: 'walk, taxi, train…', get: (v) => v.travel && v.travel.mode },
      { key: 'travel_duration', label: 'Time', placeholder: 'e.g. 15 min', get: (v) => v.travel && v.travel.duration },
      { key: 'travel_note', label: 'Note', wide: true, get: (v) => v.travel && v.travel.note },
    ],
  };
}

function readEntry(forms, rating, tags) {
  const v = Object.assign({}, ...forms.map((f) => f.read()));
  if ('travel_mode' in v) {
    const travel = { mode: v.travel_mode, duration: v.travel_duration, note: v.travel_note };
    delete v.travel_mode; delete v.travel_duration; delete v.travel_note;
    v.travel = (travel.mode || travel.duration || travel.note) ? travel : null;
  }
  if ((v.lat == null) !== (v.lng == null)) throw new Error('Give both latitude and longitude, or neither');
  if ((v.lat != null && !isFinite(v.lat)) || (v.lng != null && !isFinite(v.lng))) throw new Error('Latitude and longitude must be numbers');
  v.country_code = (v.country_code || '').trim().toUpperCase();
  if (v.country_code && !/^[A-Z]{2}$/.test(v.country_code)) throw new Error('The country code is two letters, such as PT');
  v.rating = rating.get();
  v.tags = tags.get();
  return v;
}

function datalist(id, values) {
  const old = document.getElementById(id);
  if (old) old.remove();
  document.body.append(el('datalist', { id }, values.map((c) => el('option', { value: c }))));
}

function categoryList() {
  datalist('wl-categories', state.categories ? state.categories.map((c) => c.name) : CATEGORIES);
}

function tagList() {
  const seen = new Map();
  for (const x of allEntries(state.trip)) for (const t of x.e.tags || []) if (!seen.has(t.toLowerCase())) seen.set(t.toLowerCase(), t);
  datalist('wl-tags', [...seen.values()]);
}

function ratingControl(initial) {
  let value = typeof initial === 'number' ? initial : null;
  const stars = el('div', { class: 'stars', role: 'group', 'aria-label': 'Rating' });
  const label = el('span', { class: 'muted small' });
  const draw = () => {
    stars.querySelectorAll('.star').forEach((b, i) => {
      b.classList.toggle('on', value != null && i < Math.round(value));
      b.setAttribute('aria-pressed', String(value != null && Math.round(value) === i + 1));
    });
    label.textContent = value == null ? 'Not rated' : fmtRating(value) + ' of 5';
  };
  for (let i = 1; i <= 5; i++) {
    stars.append(el('button', { type: 'button', class: 'star', 'aria-label': i + ' star' + (i > 1 ? 's' : ''),
      title: i + ' of 5 (click again to clear)', onclick: () => { value = value === i ? null : i; draw(); } }, '★'));
  }
  draw();
  return { node: el('div', { class: 'rating-row' }, stars, label, btn('Clear', () => { value = null; draw(); }, 'small ghost')),
    get: () => value };
}

function tagEditor(initial) {
  const tags = [...(initial || [])];
  const chips = el('span', { class: 'chips tag-chips' });
  const input = el('input', { type: 'text', class: 'tag-input', placeholder: 'Add a tag, then Enter', maxlength: '40',
    'aria-label': 'Add a tag', list: 'wl-tags' });
  const draw = () => fill(chips, tags.map((t, i) => el('span', { class: 'tag-chip' }, '#' + t,
    el('button', { type: 'button', class: 'tag-x', 'aria-label': 'Remove tag ' + t, onclick: () => { tags.splice(i, 1); draw(); } }, '×'))));
  const add = () => {
    for (const raw of input.value.split(',')) {
      const t = raw.trim().slice(0, 40);
      if (t && !tags.some((x) => x.toLowerCase() === t.toLowerCase())) tags.push(t);
    }
    input.value = '';
    draw();
  };
  input.addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter' || ev.key === ',') { ev.preventDefault(); add(); }
    else if (ev.key === 'Backspace' && !input.value && tags.length) { tags.pop(); draw(); }
  });
  draw();
  return { node: el('div', { class: 'tag-editor' }, chips, input), get: () => { add(); return tags.slice(); } };
}

/** "Day 2" / "Ideas" for an entry id, for the duplicate warning. */
function whereLabel(id) {
  const home = entryHome(findItem(id));
  return home.idea ? 'Ideas' : 'Day ' + (home.di + 1);
}

function dayPins(home) {
  const list = home.idea ? (state.trip.ideas || []) : home.day.entries;
  const pts = list.filter(hasCoords);
  if (!pts.length) return null;
  return [pts.reduce((s, e) => s + e.lat, 0) / pts.length, pts.reduce((s, e) => s + e.lng, 0) / pts.length];
}

async function addEntry(dayId) {
  const res = await write('POST', '/days/' + encodeURIComponent(dayId) + '/entries', { title: '' });
  editEntry(res.item.id, null, true);
}

function editEntry(id, focus, isNew) {
  categoryList();
  tagList();
  const found = findItem(id);
  if (!found) return;
  const e = found.obj;
  const base = snapshotOf(e); // as loaded: the base of a version-checked save
  const home = entryHome(found);
  const spec = entryFields();
  const fMain = form(spec.main, e);
  const fLoc = form(spec.location, e);
  const fDesc = form(spec.description, e);
  const fDetails = form(home.idea ? spec.details : spec.details.concat(spec.travel), e);
  const forms = [fMain, fLoc, fDesc, fDetails];
  const rating = ratingControl(e.rating);
  const tags = tagEditor(e.tags);
  let wiki = '';      // "lang:Title" from a picked search result, for the description fetch
  let warned = '';    // the duplicate set already shown once; a second Save goes ahead

  // Day + position (a keyboard and touch alternative to drag-and-drop).
  const days = state.trip.days;
  const daySel = el('select', {}, days.map((d, i) => el('option', { value: d.id }, 'Day ' + (i + 1) + (d.title ? ': ' + d.title : ''))),
    el('option', { value: 'ideas' }, 'Ideas (no day yet)'));
  daySel.value = home.idea ? 'ideas' : home.day.id;
  const posIn = el('input', { type: 'number', min: '1', value: String(home.list.indexOf(e) + 1) });
  const place = el('div', { class: 'form' },
    el('label', { class: 'field' }, el('span', {}, 'Day'), daySel),
    el('label', { class: 'field' }, el('span', {}, 'Position'), posIn));

  // Location: search, or click the small map, or type coordinates.
  const pick = el('div', { class: 'pick-map' });
  let picker = { set() {}, near: () => null };
  const search = placeSearch({
    near: () => picker.near() || (state.map && state.map.getZoom() >= 5 ? [state.map.getCenter().lat, state.map.getCenter().lng] : null),
    nearby: () => dayPins(home),
    onPick: (p) => {
      fLoc.inputs.address.value = p.address || '';
      fLoc.inputs.place_name.value = p.name || '';
      fLoc.inputs.locality.value = p.locality || '';
      fLoc.inputs.country_code.value = p.country_code || '';
      fLoc.inputs.lat.value = String(p.lat);
      fLoc.inputs.lng.value = String(p.lng);
      if (!fMain.inputs.title.value.trim() && p.name) fMain.inputs.title.value = p.name;
      wiki = p.wikipedia || '';
      picker.set(p.lat, p.lng);
    },
  });
  const lookup = btn('Look up the address of this point', async () => {
    const lat = parseFloat(fLoc.inputs.lat.value), lng = parseFloat(fLoc.inputs.lng.value);
    if (!isFinite(lat) || !isFinite(lng)) { toast('Set a point first: click the map or type coordinates.', true); return; }
    if (fLoc.inputs.address.value.trim() && !confirm('Replace the address with the one found for this point?')) return;
    try {
      const r = await reverseLookup(lat, lng);
      if (!r) { toast('No address is known for this point.', true); return; }
      fLoc.inputs.address.value = r.address || '';
      fLoc.inputs.locality.value = r.locality || '';
      fLoc.inputs.country_code.value = r.country_code || '';
      if (!fLoc.inputs.place_name.value.trim() && r.name) fLoc.inputs.place_name.value = r.name;
      wiki = r.wikipedia || '';
    } catch (err) { toast('Address lookup failed: ' + err.message, true); }
  }, 'small ghost');

  // Description: fetched from Wikipedia into its own field; notes stay the owner's.
  const fetchBtn = btn('Fetch description from Wikipedia', async () => {
    const body = {};
    if (wiki) body.wikipedia = wiki;
    const lat = parseFloat(fLoc.inputs.lat.value), lng = parseFloat(fLoc.inputs.lng.value);
    if (isFinite(lat) && isFinite(lng)) { body.lat = lat; body.lng = lng; }
    const name = (fLoc.inputs.place_name.value || fMain.inputs.title.value).trim();
    if (name) body.name = name;
    if (!body.wikipedia && body.lat === undefined) { toast('Set the location first: search for the place, or click the map.', true); return; }
    if (fDesc.inputs.description.value.trim() && !confirm('Replace the current description?')) return;
    fetchBtn.disabled = true;
    try {
      const res = await write('POST', '/entries/' + encodeURIComponent(id) + '/fetch-description', body);
      const r = res.result;
      const cur = findItem(id);
      if (r.status === 'fetched' && cur) {
        fDesc.inputs.description.value = cur.obj.description;
        fDesc.inputs.description_source.value = cur.obj.description_source;
        // This form wrote these two itself: they are not someone else's change.
        base.description = cur.obj.description;
        base.description_source = cur.obj.description_source;
        toast('Description added from Wikipedia (“' + r.title + '”)');
      } else {
        toast((r.status === 'none' ? 'No description found' : 'Could not fetch a description') + (r.message ? ': ' + r.message : '') + '. Nothing was changed.', true);
      }
    } catch (err) { /* toast shown by write() */ } finally { fetchBtn.disabled = false; }
  }, 'small');

  const dupBox = el('div', { class: 'dup-warning', role: 'alert', hidden: true });
  const body = el('div', {}, fMain.node,
    el('h4', { class: 'form-heading' }, 'Location'), search, fLoc.node,
    el('div', { class: 'pick-row' }, el('span', { class: 'muted small' }, 'Or click the map to set the point.'), lookup), pick,
    el('h4', { class: 'form-heading' }, 'Rating and tags'), rating.node, tags.node,
    el('h4', { class: 'form-heading' }, 'Description'), fDesc.node,
    el('div', { class: 'fetch-row' }, fetchBtn, el('span', { class: 'muted small' }, 'Saved to the entry at once. Your notes are never changed.')),
    el('h4', { class: 'form-heading' }, 'Details'), fDetails.node,
    el('h4', { class: 'form-heading' }, 'Place in itinerary'), place,
    el('h4', { class: 'form-heading' }, 'Photos'), filesPanel(id, 'photos'),
    el('h4', { class: 'form-heading' }, 'Documents'), filesPanel(id, 'attachments'),
    dupBox);
  const m = modal(isNew ? (home.idea ? 'New idea' : 'New entry') : (home.idea ? 'Edit idea' : 'Edit entry'), body, [
    { label: 'Delete…', class: 'danger left', onclick: async () => {
      if (!confirm('Delete "' + (e.title || 'this entry') + '" with its photos and documents?')) return false;
      if (!(await deleteRecord(id, base))) return false;
    } },
    { label: 'Cancel', class: 'ghost', onclick: () => true },
    { label: 'Save', class: 'primary', onclick: async () => {
      let v;
      try { v = readEntry(forms, rating, tags); } catch (err) { toast(err.message, true); return false; }
      // Duplicate check: warn once, inline, before saving a pin that looks
      // like one the trip already has (same/near-identical name, or < 100 m).
      const dups = typeof v.lat === 'number' ? findDuplicates(Object.assign({ id }, v), allEntries(state.trip).map((x) => x.e)) : [];
      const sig = dups.map((d) => d.id + d.reason).join(',') + '@' + v.lat + ',' + v.lng;
      if (dups.length && warned !== sig) {
        warned = sig;
        fill(dupBox, el('strong', {}, 'This may already be on the trip:'),
          el('ul', {}, dups.map((d) => el('li', {}, '“' + (d.title || 'Untitled entry') + '” (' + whereLabel(d.id) + '): ',
            (d.reason === 'distance' ? '' : 'same name, ') + fmtDistance(d.distance_m) + ' away'))),
          el('p', { class: 'small' }, 'Press Save again to keep both, or Cancel.'));
        dupBox.hidden = false;
        dupBox.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
        return false;
      }
      const saved = await saveRecord(id, v, base);
      if (!saved) return false;
      const cur = findItem(id);
      const now = entryHome(cur);
      const want = daySel.value;
      const wantPos = Math.max(0, (parseInt(posIn.value, 10) || 1) - 1);
      if (cur && ((now.idea ? 'ideas' : now.day.id) !== want || now.list.indexOf(cur.obj) !== wantPos)) {
        if (!(await moveRecord({ id, to: want, index: wantPos }))) return false;
      }
      savedToast(saved);
    } },
  ], { wide: true, editing: id });
  picker = setupPickMap(pick, fLoc.inputs.lat, fLoc.inputs.lng, () => { wiki = ''; });
  if (focus === 'travel' && fDetails.inputs.travel_mode) fDetails.inputs.travel_mode.focus();
  return m;
}

// -- flights

function flightFields() {
  return [
    { key: 'airline', label: 'Airline' },
    { key: 'flight_number', label: 'Flight number' },
    { key: 'from_airport', label: 'From (airport)' },
    { key: 'depart', label: 'Departs', type: 'datetime-local' },
    { key: 'to_airport', label: 'To (airport)' },
    { key: 'arrive', label: 'Arrives', type: 'datetime-local' },
    { key: 'confirmation', label: 'Confirmation number' },
    { key: 'seat', label: 'Seat' },
    { key: 'notes', label: 'Notes', type: 'textarea', wide: true },
  ];
}

function flightsSection(t) {
  const list = el('div', { class: 'cards' });
  dropZone(list, 'flights', null);
  t.flights.forEach((fl) => {
    const handle = el('span', { class: 'handle', 'aria-hidden': 'true', title: 'Drag to reorder' }, '⋮⋮');
    const card = el('article', { class: 'card flight', id: 'item-' + fl.id }, handle,
      el('div', { class: 'grow' },
        el('div', { class: 'entry-top' },
          el('strong', {}, [fl.airline, fl.flight_number].filter(Boolean).join(' ') || 'Flight'),
          fl.confirmation ? el('span', { class: 'small' }, 'Conf: ', el('code', {}, fl.confirmation)) : null),
        el('div', { class: 'route' },
          el('div', {}, el('div', { class: 'airport' }, fl.from_airport || '—'), el('div', { class: 'muted small' }, fmtDateTime(fl.depart))),
          el('div', { class: 'arrow', 'aria-hidden': 'true' }, '→'),
          el('div', {}, el('div', { class: 'airport' }, fl.to_airport || '—'), el('div', { class: 'muted small' }, fmtDateTime(fl.arrive)))),
        fl.seat ? el('div', { class: 'small' }, 'Seat ', fl.seat) : null,
        fl.notes ? el('div', { class: 'notes small' }, fl.notes) : null,
        attachmentChips(fl.attachments)),
      btn('Edit', () => editRecord(fl.id, 'Flight', flightFields()), 'small ghost'));
    draggable(card, handle, 'flights', fl.id);
    list.append(card);
  });
  return el('section', { class: 'block', id: 'sec-flights' },
    el('div', { class: 'block-head' }, el('h2', {}, 'Flights'), el('span', { class: 'spacer' }),
      btn('+ Add flight', async () => { const r = await write('POST', '/flights', {}); editRecord(r.item.id, 'Flight', flightFields(), true); }, 'small')),
    t.flights.length ? list : el('p', { class: 'muted' }, 'No flights.'));
}

// -- reservations & documents

function reservationFields() {
  return [
    { key: 'title', label: 'Title', wide: true },
    { key: 'kind', label: 'Type', list: 'wl-res-kinds' },
    { key: 'provider', label: 'Booked with' },
    { key: 'confirmation', label: 'Confirmation number' },
    { key: 'cost', label: 'Cost' },
    { key: 'start', label: 'From', type: 'date' },
    { key: 'end', label: 'To', type: 'date' },
    { key: 'address', label: 'Address', wide: true },
    { key: 'notes', label: 'Notes', type: 'textarea', wide: true },
  ];
}

function reservationsSection(t) {
  if (!$('#wl-res-kinds')) {
    document.body.append(el('datalist', { id: 'wl-res-kinds' },
      ['lodging', 'car', 'train', 'ferry', 'tour', 'restaurant', 'ticket', 'other'].map((c) => el('option', { value: c }))));
  }
  const list = el('div', { class: 'cards' });
  dropZone(list, 'reservations', null);
  t.reservations.forEach((r) => {
    const handle = el('span', { class: 'handle', 'aria-hidden': 'true', title: 'Drag to reorder' }, '⋮⋮');
    const card = el('article', { class: 'card', id: 'item-' + r.id }, handle,
      el('div', { class: 'grow' },
        el('div', { class: 'entry-top' }, el('strong', {}, r.title || 'Reservation'),
          r.kind ? el('span', { class: 'tag' }, r.kind) : null),
        el('div', { class: 'facts small' },
          r.confirmation ? el('span', {}, 'Conf: ', el('code', {}, r.confirmation)) : null,
          r.provider ? el('span', {}, r.provider) : null,
          (r.start || r.end) ? el('span', {}, fmtRange(r.start, r.end)) : null,
          r.cost ? el('span', {}, 'Cost: ', r.cost) : null),
        r.address ? el('div', { class: 'small' }, r.address) : null,
        r.notes ? el('div', { class: 'notes small' }, r.notes) : null,
        attachmentChips(r.attachments)),
      btn('Edit', () => editRecord(r.id, 'Reservation', reservationFields()), 'small ghost'));
    draggable(card, handle, 'reservations', r.id);
    list.append(card);
  });
  return el('section', { class: 'block', id: 'sec-reservations' },
    el('div', { class: 'block-head' }, el('h2', {}, 'Reservations'), el('span', { class: 'spacer' }),
      btn('+ Add reservation', async () => { const r = await write('POST', '/reservations', {}); editRecord(r.item.id, 'Reservation', reservationFields(), true); }, 'small')),
    t.reservations.length ? list : el('p', { class: 'muted' }, 'No reservations.'),
    el('div', { class: 'block-head' }, el('h3', {}, 'Trip documents')),
    filesPanel('trip', 'attachments'));
}

function editRecord(id, label, fields, isNew) {
  const found = findItem(id);
  if (!found) return;
  const f = form(fields, found.obj);
  const base = snapshotOf(found.obj);
  modal((isNew ? 'New ' : 'Edit ') + label.toLowerCase(), el('div', {}, f.node,
    el('h4', { class: 'form-heading' }, 'Documents'), filesPanel(id, 'attachments')), [
    { label: 'Delete…', class: 'danger left', onclick: async () => {
      if (!confirm('Delete this ' + label.toLowerCase() + ' and its documents?')) return false;
      if (!(await deleteRecord(id, base))) return false;
    } },
    { label: 'Cancel', class: 'ghost', onclick: () => true },
    { label: 'Save', class: 'primary', onclick: async () => {
      const saved = await saveRecord(id, f.read(), base);
      if (!saved) return false;
      savedToast(saved);
    } },
  ], { wide: true, editing: id });
}
