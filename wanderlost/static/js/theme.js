/* Settings: appearance (palette, light/dark/system mode, accent colour)
 * and the category registry (names and label colours; pins take their
 * day's colour, never a category's).
 *
 * The server writes the saved theme onto <html> (data-mode, data-light,
 * data-dark, data-theme and, for a custom accent, --accent/--accent-ink),
 * and boot.js resolves "system" mode before first paint. This module keeps
 * it in sync afterwards, follows OS changes in system mode, and saves
 * changes through PUT /api/settings. Every change dispatches "wl-theme" on
 * document (the map listens to switch its default basemap). */

import { el, fill, btn, toast, inkOn } from './util.js';
import { api, state, rerender } from './state.js';
import { modal } from './ui.js';
import { jobsPanel } from './jobs.js';
import { adminPanelButton } from './admin.js';
import { trashPanel } from './trash.js';
import { backupPanel } from './transfer.js';
import { accountPanel, adminPanel, authSettingsPanel, breakGlassPanel } from './accounts.js';
import { mobileMode, setMobileMode } from './layout.js';

export const LIGHT_PALETTES = { light: 'Daylight', paper: 'Paper' };
export const DARK_PALETTES = { dark: 'Night', slate: 'Slate' };
const MODES = [['system', 'System'], ['light', 'Light'], ['dark', 'Dark']];
// Curated accents; any colour can be picked with the colour input.
const SWATCHES = [
  ['#2563b8', 'Harbour blue'], ['#0f8a7e', 'Lagoon'], ['#3f8f3a', 'Fern'], ['#b8860b', 'Ochre'],
  ['#c4562a', 'Terracotta'], ['#c03a5b', 'Rosehip'], ['#7a4fc4', 'Dusk violet'], ['#4d5b6b', 'Slate grey'],
];

const root = document.documentElement;
const darkQuery = window.matchMedia('(prefers-color-scheme: dark)');

let theme = {
  mode: root.dataset.mode || 'system',
  light: root.dataset.light || 'light',
  dark: root.dataset.dark || 'dark',
  accent: root.style.getPropertyValue('--accent').trim() || null,
};

export const isDark = () => root.dataset.theme in DARK_PALETTES;

/** Text colour on an accent background: white at 4.5:1 contrast or better,
 *  else black. Mirrors accent_ink() in wanderlost/settings.py. */
export const accentInk = inkOn;

function resolved(t) {
  const dark = t.mode === 'dark' || (t.mode === 'system' && darkQuery.matches);
  return dark ? t.dark : t.light;
}

function apply(t) {
  Object.assign(root.dataset, { mode: t.mode, light: t.light, dark: t.dark, theme: resolved(t) });
  if (t.accent) {
    root.style.setProperty('--accent', t.accent);
    root.style.setProperty('--accent-ink', accentInk(t.accent));
  } else {
    root.style.removeProperty('--accent');
    root.style.removeProperty('--accent-ink');
  }
  document.dispatchEvent(new CustomEvent('wl-theme', { detail: { dark: isDark() } }));
}

darkQuery.addEventListener('change', () => { if (theme.mode === 'system') apply(theme); });

/** Adopt the server's saved settings (the page was rendered with them, so
 *  this only matters if they changed in another tab since). */
export async function loadTheme() {
  try {
    const s = await api('GET', '/settings');
    if (s && s.theme) { theme = s.theme; apply(theme); }
    if (s && Array.isArray(s.categories)) { state.categories = s.categories; if (state.trip) rerender(); }
  } catch (e) { /* keep what the page was rendered with */ }
}

async function save(patch) {
  theme = Object.assign({}, theme, patch);
  apply(theme);
  try {
    theme = (await api('PUT', '/settings', { theme: patch })).theme;
    apply(theme);
  } catch (e) { toast('Could not save appearance: ' + e.message, true); }
}

/** A row of mutually exclusive buttons, aria-pressed on the current one. */
function segmented(label, options, current, onpick) {
  const row = el('div', { class: 'segmented', role: 'group', 'aria-label': label });
  const draw = (value) => row.querySelectorAll('button').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.value === value)));
  for (const [value, text] of options) {
    row.append(el('button', { type: 'button', class: 'seg', dataset: { value }, onclick: () => { draw(value); onpick(value); } }, text));
  }
  draw(current);
  return el('div', { class: 'setting' }, el('span', { class: 'setting-label' }, label), row);
}

// -- categories

// A category's map pin kind (settings.PIN_KINDS / declutter.js PIN_KINDS).
const PIN_CHOICES = [['', 'Regular pin'], ['hotel', 'Hotel pin'], ['airport', 'Airport pin'], ['station', 'Train-station pin']];

function adoptCategories(list) {
  state.categories = list;
  if (state.trip) rerender();
}

async function saveCategories(list) {
  try {
    adoptCategories((await api('PUT', '/settings', { categories: list })).categories);
    return true;
  } catch (e) { toast('Could not save categories: ' + e.message, true); return false; }
}

/** Add, rename, recolour and delete categories. Renaming also renames the
 *  category in every entry of every trip (server side), so no entry is left
 *  on a name the registry no longer has; deleting keeps the entries' names,
 *  and their pins turn neutral grey. */
function categoriesPanel() {
  const box = el('div', { class: 'cat-list' });
  const draw = () => {
    const cats = state.categories || [];
    fill(box, cats.length ? null : el('p', { class: 'muted small' }, 'No categories. Every pin is grey.'),
      cats.map((c, i) => {
        const color = el('input', { type: 'color', class: 'cat-color', value: c.color, 'aria-label': 'Colour for ' + c.name });
        color.addEventListener('change', async () => {
          const next = cats.map((x, j) => (j === i ? Object.assign({}, x, { color: color.value }) : x));
          if (await saveCategories(next)) draw();
        });
        const pin = el('select', { class: 'cat-pin', 'aria-label': 'Map pin for ' + c.name,
          title: 'Hotel, airport and train-station pins carry an icon and stay full-size at every zoom' },
          PIN_CHOICES.map(([v, label]) => el('option', { value: v }, label)));
        pin.value = c.pin || '';
        pin.addEventListener('change', async () => {
          const next = cats.map((x, j) => (j === i ? Object.assign({}, x, { pin: pin.value }) : x));
          if (!(await saveCategories(next))) pin.value = c.pin || '';
          draw();
        });
        const name = el('input', { type: 'text', class: 'cat-name', value: c.name, maxlength: '40', 'aria-label': 'Name of ' + c.name });
        const rename = async () => {
          const to = name.value.trim();
          if (!to || to === c.name) { name.value = c.name; return; }
          if (!confirm('Rename "' + c.name + '" to "' + to + '"?\n\nEvery entry in every trip filed under "' + c.name +
            '" is renamed too, so none loses its colour.')) { name.value = c.name; return; }
          try {
            const r = await api('POST', '/settings/categories/rename', { from: c.name, to });
            adoptCategories(r.settings.categories);
            toast('Renamed. ' + r.entries + ' entr' + (r.entries === 1 ? 'y' : 'ies') + ' in ' + r.trips.length + ' trip' +
              (r.trips.length === 1 ? '' : 's') + ' updated' + (r.skipped.length ? '; skipped unreadable: ' + r.skipped.join(', ') : '') + '.',
              r.skipped.length > 0);
          } catch (e) { toast('Could not rename: ' + e.message, true); name.value = c.name; }
          draw();
        };
        name.addEventListener('keydown', (ev) => { if (ev.key === 'Enter') { ev.preventDefault(); name.blur(); } });
        name.addEventListener('change', rename);
        const del = el('button', { type: 'button', class: 'btn small ghost', 'aria-label': 'Delete ' + c.name, title: 'Delete', onclick: async () => {
          if (!confirm('Delete the category "' + c.name + '"?\n\nEntries keep the name "' + c.name +
            '" (nothing is lost) and their category label turns grey. Adding it back restores the colour.')) return;
          if (await saveCategories(cats.filter((_, j) => j !== i))) draw();
        } }, '×');
        return el('div', { class: 'cat-row' }, color, name, pin, del);
      }));
  };
  const newName = el('input', { type: 'text', class: 'cat-name', placeholder: 'New category', maxlength: '40', 'aria-label': 'New category name' });
  const newColor = el('input', { type: 'color', class: 'cat-color', value: '#3f8f3a', 'aria-label': 'New category colour' });
  const add = async () => {
    const n = newName.value.trim();
    if (!n) return;
    const cats = state.categories || [];
    if (cats.some((c) => c.name.toLowerCase() === n.toLowerCase())) { toast('That category exists already', true); return; }
    if (await saveCategories(cats.concat([{ name: n, color: newColor.value, pin: '' }]))) { newName.value = ''; draw(); }
  };
  newName.addEventListener('keydown', (ev) => { if (ev.key === 'Enter') { ev.preventDefault(); add(); } });
  draw();
  return el('div', { class: 'setting' }, el('span', { class: 'setting-label' }, 'Categories'),
    el('p', { class: 'small muted' }, 'Category colours mark category labels and filters; map pins always take their day\'s colour. ' +
      'Entries store the category name: renaming a category ',
      'here renames it in every entry; deleting it leaves entries\' names as they are, shown in grey. ',
      'The pin choice gives a category\'s entries a hotel, airport or train-station pin: an icon, always full-size on the map.'),
    box, el('div', { class: 'cat-row' }, newColor, newName, btn('Add', add, 'small')));
}

// The narrow-screen trip layout (Split / Switch) is a per-browser choice;
// it used to sit behind a gear in the top bar and lives in Settings now.
const phoneLayout = () => [
  segmented('Phone layout', [['split', 'Split'], ['switch', 'Switch']], mobileMode(), (v) => setMobileMode(v)),
  el('p', { class: 'small muted' }, 'For trip pages on narrow screens. Split: the map above the itinerary. ',
    'Switch: the map or the itinerary fills the screen; the button at the bottom swaps them. ',
    'Saved in this browser only.'),
];

let settingsSeq = 0;

/** The Settings dialog: a category nav (a vertical tab list; a scrolling
 *  strip above the pane on narrow screens) and one pane showing the chosen
 *  category. `cats` is [key, label, build, ownHeading] rows in nav order; each pane is
 *  built on its first selection and then kept, hidden while another is shown,
 *  so a panel's state, its save-on-change handlers and the jobs refresh (which
 *  stops once its node leaves the page) live as long as the dialog. */
function settingsDialog(cats, first) {
  const id = 'wl-set-' + (++settingsSeq);
  const tabs = el('div', { class: 'settings-nav', role: 'tablist', 'aria-label': 'Settings categories' });
  const panes = el('div', { class: 'settings-panes' });
  const built = {};
  const select = (key, focus) => {
    if (!built[key]) {
      const [, label, build, ownHeading] = cats.find((c) => c[0] === key);
      built[key] = el('div', { class: 'appearance settings-pane', role: 'tabpanel', id: id + '-' + key + '-pane',
        'aria-labelledby': id + '-' + key }, ownHeading ? null : el('h4', { class: 'form-heading' }, label), build());
      panes.append(built[key]);
    }
    for (const k in built) built[k].hidden = k !== key;
    tabs.querySelectorAll('[role="tab"]').forEach((t) => {
      const on = t.dataset.key === key;
      t.setAttribute('aria-selected', String(on));
      t.tabIndex = on ? 0 : -1;
      if (on) { if (focus) t.focus(); t.scrollIntoView({ block: 'nearest', inline: 'nearest' }); }
    });
  };
  for (const [key, label] of cats) {
    tabs.append(el('button', { type: 'button', class: 'settings-tab', role: 'tab', id: id + '-' + key,
      'aria-controls': id + '-' + key + '-pane', dataset: { key }, onclick: () => select(key) }, label));
  }
  // Arrow keys (either axis, as the strip turns horizontal on phones), Home
  // and End move between categories, as in any tab list.
  tabs.addEventListener('keydown', (e) => {
    const all = [...tabs.querySelectorAll('[role="tab"]')];
    const i = all.indexOf(document.activeElement);
    if (i < 0) return;
    const to = { ArrowDown: i + 1, ArrowRight: i + 1, ArrowUp: i - 1, ArrowLeft: i - 1, Home: 0, End: all.length - 1 }[e.key];
    if (to == null) return;
    e.preventDefault();
    select(all[(to + all.length) % all.length].dataset.key, true);
  });
  modal('Settings', el('div', { class: 'settings-shell' }, tabs, panes),
    [{ label: 'Done', class: 'primary', onclick: () => true }], { noFocus: true, wide: true });
  select(first);
}

export function openAppearance() {
  // App settings are everyone's, so only admins change them (the server
  // refuses anyone else); other accounts see their own account and the
  // per-browser layout only: no appearance, categories, data, jobs or admin.
  if (state.me && !state.me.user.is_admin) {
    settingsDialog([
      ['account', 'Account', () => [accountPanel(),
        el('p', { class: 'small muted' }, 'Appearance, categories, jobs and the trash are managed by an admin for everyone.')]],
      ['layout', 'Layout', () => phoneLayout()],
    ], 'account');
    return;
  }
  settingsDialog([
    ['appearance', 'Appearance', appearancePane],
    ['categories', 'Categories', () => categoriesPanel(), true],  // the panel carries its own label
    ['account', 'Account', () => accountPanel()],
    ['data', 'Data', () => [backupPanel(), el('h4', { class: 'form-heading' }, 'Trash'), trashPanel()]],
    ['jobs', 'Jobs', () => jobsPanel()],
    ['admin', 'Admin', adminPane],
  ], 'appearance');
}

/** Admin: the accounts list and the Authentication settings (when this
 *  sign-in mode has accounts), the admin panel button, and the shared
 *  password (when one is configured). */
function adminPane() {
  const bg = breakGlassPanel();
  return [
    state.me && state.me.accounts ? [el('h4', { class: 'form-heading' }, 'Accounts'), adminPanel()] : null,
    state.me && state.me.accounts ? [el('h4', { class: 'form-heading' }, 'Authentication'), authSettingsPanel()] : null,
    el('h4', { class: 'form-heading' }, 'Admin panel'),
    adminPanelButton(),
    bg ? [el('h4', { class: 'form-heading' }, 'Shared password'), bg] : null,
  ];
}

/** Appearance: mode, palettes and accent (saved for everyone), then the
 *  per-browser phone layout. */
function appearancePane() {
  const swatchRow = el('div', { class: 'swatches', role: 'group', 'aria-label': 'Accent colour' });
  const picker = el('input', { type: 'color', class: 'accent-input', 'aria-label': 'Custom accent colour',
    value: theme.accent || getComputedStyle(root).getPropertyValue('--accent').trim() || '#2563b8' });
  const markSwatches = () => swatchRow.querySelectorAll('.swatch').forEach((s) =>
    s.setAttribute('aria-pressed', String((s.dataset.value || null) === (theme.accent || null))));
  const pickAccent = (value) => { save({ accent: value }).then(markSwatches); markSwatches(); };
  swatchRow.append(el('button', { type: 'button', class: 'swatch palette-default', dataset: { value: '' },
    title: 'The palette\'s own accent', 'aria-label': 'Palette default', onclick: () => pickAccent(null) }));
  for (const [hex, name] of SWATCHES) {
    const s = el('button', { type: 'button', class: 'swatch', dataset: { value: hex }, title: name, 'aria-label': name,
      onclick: () => { picker.value = hex; pickAccent(hex); } });
    s.style.background = hex;
    swatchRow.append(s);
  }
  // Live preview while dragging; saved once when the picker closes.
  picker.addEventListener('input', () => {
    root.style.setProperty('--accent', picker.value);
    root.style.setProperty('--accent-ink', accentInk(picker.value));
  });
  picker.addEventListener('change', () => pickAccent(picker.value));
  markSwatches();

  return [
    segmented('Mode', MODES, theme.mode, (v) => save({ mode: v })),
    segmented('Light palette', Object.entries(LIGHT_PALETTES), theme.light, (v) => save({ light: v })),
    segmented('Dark palette', Object.entries(DARK_PALETTES), theme.dark, (v) => save({ dark: v })),
    el('div', { class: 'setting' }, el('span', { class: 'setting-label' }, 'Accent'),
      el('div', { class: 'accent-row' }, swatchRow, el('label', { class: 'small muted accent-custom' }, 'Custom ', picker))),
    el('p', { class: 'small muted' }, 'Saved for everyone who uses this Wanderlost (in the data folder\'s settings.json). ',
      'System mode follows this device\'s light or dark setting.'),
    el('h4', { class: 'form-heading' }, 'Layout'),
    phoneLayout(),
  ];
}

export const appearanceButton = () => btn('Settings', openAppearance, 'small topbar-btn settings-btn','Appearance (theme, mode, accent), map categories, background jobs, the full backup and the trash');
