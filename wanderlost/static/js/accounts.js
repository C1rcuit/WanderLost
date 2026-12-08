/* Accounts (collaboration U1): who is signed in, the account dialog
 * (display name, password), the admin's account list, the break-glass
 * switch, and a trip's Share dialog. Every name reaches the page through
 * textContent (el()), never as HTML. The server enforces all of it; these
 * panels only show what the signed-in person may do. */

import { el, fill, btn, toast, svgIcon, $ } from './util.js';
import { state, api, loadMe, tpath } from './state.js';
import { modal } from './ui.js';
// theme.js imports accountPanel from here; the cycle is safe because
// openAppearance is only called from a click, long after both have loaded.
import { openAppearance } from './theme.js';

const ROLE_LABEL = { owner: 'Owner', editor: 'Can edit', viewer: 'Can view', admin: 'Admin' };
export const roleLabel = (r) => ROLE_LABEL[r] || r;

/** The top bar: the signed-in name (opens the account dialog), the
 *  sign-out form's CSRF field, and the first-admin notice. At phone widths
 *  (app.css, max-width 600px) the name, Settings and Sign out give way to one
 *  account button whose menu holds them; wider, that button is hidden. */
export function showIdentity() {
  const me = state.me;
  const out = $('#logout');
  const old = $('.whoami');
  if (old) old.remove();
  closeAccountMenu(false);
  const oldAcct = $('.account-btn');
  if (oldAcct) oldAcct.remove();
  if (!me || me.user.kind === 'open') {
    out.hidden = true;
  } else {
    out.hidden = false;
    $('#logout-csrf').value = state.csrf;
    out.before(btn(me.user.display_name, openAccount, 'small topbar-btn whoami',
      me.user.kind === 'user' ? 'Your account' : 'Signed in without an account'));
  }
  out.after(accountButton(me));
  const notice = $('.notice-bar');
  if (notice) notice.remove();
  if (me && me.needs_setup) {
    $('#app').before(el('div', { class: 'notice-bar', role: 'note' },
      'No accounts yet. ', el('a', { href: '/setup' }, 'Create the first admin account'),
      me.user.kind === 'open' ? ' to turn on sign-in.' : '.'));
  }
}

// -- the phone top bar's account button and menu -------------------------------

const PERSON = [['circle', { cx: 12, cy: 8, r: 4 }], ['path', { d: 'M4.5 20.5c1.2-3.8 4.1-5.8 7.5-5.8s6.3 2 7.5 5.8' }]];

/** First letter of the display name, for the avatar ('' when there is none). */
export function initialOf(name) {
  const ch = [...String(name || '').trim()][0] || '';
  return ch.toLocaleUpperCase();
}

/** The compact account control: an account's initial, or a person glyph for
 *  the shared password, the API token and open mode (no one is signed in). */
function accountButton(me) {
  const user = me ? me.user : { kind: 'open', display_name: '' };
  const letter = user.kind === 'user' ? initialOf(user.display_name) : '';
  const label = user.kind === 'open' ? 'Account menu: sign-in is off'
    : 'Account menu: signed in as ' + user.display_name + (user.username ? ' (' + user.username + ')' : '');
  return el('button', { type: 'button', class: 'account-btn', 'aria-haspopup': 'menu', 'aria-expanded': 'false',
    'aria-controls': 'account-menu', 'aria-label': label, title: label, onclick: toggleAccountMenu },
  el('span', { class: 'avatar' + (letter ? '' : ' avatar-glyph'), 'aria-hidden': 'true' },
    letter || svgIcon(PERSON, 'avatar-icon', 18)));
}

/** What the menu lists: who this is, then Account, Settings and Sign out
 *  (open mode: a "sign-in is off" line, the first-admin link, Settings). */
function accountMenuItems(me) {
  const user = me ? me.user : { kind: 'open' };
  const item = (label, onclick) => el('button', { type: 'button', onclick }, label);
  const head = user.kind === 'open'
    ? el('div', { class: 'account-id', role: 'none' }, el('span', { class: 'account-name' }, 'Not signed in'),
      el('span', { class: 'account-user' }, 'Sign-in is off'))
    : el('div', { class: 'account-id', role: 'none' }, el('span', { class: 'account-name' }, user.display_name),
      user.username ? el('span', { class: 'account-user' }, '@' + user.username)
        : el('span', { class: 'account-user' }, user.kind === 'breakglass' ? 'Admin, without an account' : 'No account'));
  const groups = [];
  if (user.kind === 'open') {
    groups.push(me && me.needs_setup ? [el('a', { href: '/setup' }, 'Create the first admin account')] : []);
  } else {
    groups.push([item('Your account', openAccount)]);
  }
  groups[0].push(item('Settings', openAppearance));
  if (user.kind !== 'open') groups.push([item('Sign out', () => { const f = $('#logout'); if (f) f.requestSubmit(); })]);
  return { head, groups };
}

let accountMenu = null; // the open menu, if any

function closeAccountMenu(refocus) {
  if (accountMenu) accountMenu.close(refocus);
}

/** The Trip Functions menu pattern (trip.js): a box on the page body under
 *  its button, closed by an outside tap, Escape, Tab, a scroll or a resize;
 *  arrows, Home and End move between items. Choosing one closes the menu,
 *  then runs it. */
function toggleAccountMenu(ev) {
  if (accountMenu) { closeAccountMenu(false); return; }
  const button = ev.currentTarget;
  const { head, groups } = accountMenuItems(state.me);
  const menu = el('div', { class: 'pop-menu account-menu', id: 'account-menu', role: 'menu', 'aria-label': 'Account' }, head);
  groups.filter((g) => g.length).forEach((group) => {
    menu.append(el('div', { class: 'menu-sep', role: 'separator' }));
    for (const item of group) {
      item.className = 'menu-item';
      item.setAttribute('role', 'menuitem');
      item.tabIndex = -1;
      if (item.tagName !== 'A') item.addEventListener('click', () => closeAccountMenu(true), { capture: true });
      menu.append(item);
    }
  });
  const items = () => [...menu.querySelectorAll('.menu-item')];
  const move = (i) => { const list = items(); if (list.length) list[(i + list.length) % list.length].focus({ preventScroll: true }); };
  const onDoc = (e) => { if (!menu.contains(e.target) && !button.contains(e.target)) closeAccountMenu(false); };
  const onScroll = (e) => { if (!(e.target instanceof Node && menu.contains(e.target))) closeAccountMenu(false); };
  const onKey = (e) => {
    const i = items().indexOf(document.activeElement);
    if (e.key === 'Escape') { e.preventDefault(); closeAccountMenu(true); }
    else if (e.key === 'Tab') closeAccountMenu(false);
    else if (e.key === 'ArrowDown') { e.preventDefault(); move(i + 1); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); move(i < 0 ? -1 : i - 1); }
    else if (e.key === 'Home') { e.preventDefault(); move(0); }
    else if (e.key === 'End') { e.preventDefault(); move(-1); }
  };
  menu.close = (refocus) => {
    menu.remove();
    accountMenu = null;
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
  accountMenu = menu;
  button.setAttribute('aria-expanded', 'true');
  document.addEventListener('pointerdown', onDoc, true);
  document.addEventListener('keydown', onKey);
  window.addEventListener('scroll', onScroll, true);
  window.addEventListener('resize', onScroll);
  move(0);
}

// -- your account -------------------------------------------------------------

export function accountPanel() {
  const me = state.me;
  if (!me || me.user.kind !== 'user') {
    const what = { open: 'Sign-in is off: there are no accounts and no shared password.',
      breakglass: 'You are signed in with the shared password, as an admin without an account.',
      api: 'This is the API token.' };
    return el('div', {}, el('p', { class: 'small muted' }, what[me && me.user.kind] || ''));
  }
  const name = el('input', { type: 'text', maxlength: 80, value: me.user.display_name, 'aria-label': 'Display name' });
  const cur = el('input', { type: 'password', autocomplete: 'current-password', maxlength: 1024 });
  const pw1 = el('input', { type: 'password', autocomplete: 'new-password', maxlength: 1024 });
  const pw2 = el('input', { type: 'password', autocomplete: 'new-password', maxlength: 1024 });
  const saveName = async () => {
    try {
      state.me = await api('PATCH', '/me', { display_name: name.value });
      showIdentity();
      toast('Name saved');
    } catch (e) { toast(e.message, true); }
  };
  const changePw = async () => {
    if (pw1.value !== pw2.value) { toast('The two new passwords differ', true); return; }
    try {
      state.me = await api('POST', '/me/password', { current: cur.value, new: pw1.value });
      state.csrf = state.me.csrf;
      cur.value = pw1.value = pw2.value = '';
      showIdentity();
      toast('Password changed; your other sign-ins have ended');
    } catch (e) { toast(e.message, true); }
  };
  const how = { oidc: ' with Authelia', password: ' with a password' }[me.sign_in_method] || '';
  return el('div', { class: 'account-panel' },
    el('p', { class: 'small muted' }, 'Signed in as ', el('strong', {}, me.user.username),
      me.user.is_admin ? ' (admin)' : '', how, me.user.oidc_linked ? '. Linked to Authelia.' : ''),
    twoFactorSection(me),
    el('div', { class: 'cat-row' }, el('label', { class: 'field' }, el('span', {}, 'Display name'), name),
      btn('Save name', saveName, 'small')),
    el('div', { class: 'form' },
      el('label', { class: 'field' }, el('span', {}, 'Current password'), cur),
      el('label', { class: 'field' }, el('span', {}, 'New password'), pw1),
      el('label', { class: 'field' }, el('span', {}, 'New password again'), pw2)),
    btn('Change password', changePw, 'small'));
}

/** Your own authenticator (two-step sign-in), shown only while an admin has
 *  it switched on for you. Start makes a key that lives only in the server's
 *  memory for this session; nothing is saved until a code confirms it, so
 *  "Not now" (or closing the dialog) leaves the account as it was. Replacing
 *  a working authenticator asks for the current password first. */
function twoFactorSection(me) {
  const tf = me.user.two_factor || {};
  const box = el('div', { class: 'two-factor' });
  if (!tf.enabled) {
    return el('p', { class: 'small muted' }, 'Two-step sign-in is not turned on for your account.');
  }
  const idle = () => fill(box,
    el('p', { class: 'small muted' }, tf.enrolled
      ? 'Two-step sign-in is on: password sign-ins ask for a code from your authenticator app.'
      : 'An admin has turned on two-step sign-in for you. Until you set up an authenticator app, your password alone signs you in.'),
    tf.enrolled
      ? el('div', { class: 'form' }, el('label', { class: 'field' }, el('span', {}, 'Current password'), current),
        btn('Replace authenticator', start, 'small'))
      : btn('Set up authenticator', start, 'small primary'));
  const current = el('input', { type: 'password', autocomplete: 'current-password', maxlength: 1024 });
  const start = async () => {
    let d;
    try {
      d = await api('POST', '/me/two-factor/start', tf.enrolled ? { current: current.value } : {});
    } catch (e) { toast(e.message, true); return; }
    current.value = '';
    const code = el('input', { type: 'text', inputmode: 'numeric', autocomplete: 'one-time-code', maxlength: 7,
      pattern: '[0-9 ]{6,7}', 'aria-label': 'Code from the authenticator app' });
    const confirmIt = async () => {
      try {
        state.me = await api('POST', '/me/two-factor/confirm', { code: code.value });
        toast(tf.enrolled ? 'Authenticator replaced' : 'Two-step sign-in is set up');
        fill(box, twoFactorSection(state.me));
      } catch (e) { toast(e.message, true); code.value = ''; code.focus(); }
    };
    fill(box,
      el('p', { class: 'small' }, 'Add this account to an authenticator app (Aegis, Google Authenticator, 1Password, ...), then enter the code it shows. ',
        el('a', { href: d.uri }, 'Open in an authenticator app'), ' (on this device), or enter the key by hand:'),
      el('code', { class: 'code-box totp-secret' }, d.grouped),
      el('div', { class: 'cat-row' }, code, btn('Confirm', confirmIt, 'small primary'),
        btn('Not now', () => { toast('Nothing was changed'); idle(); }, 'small ghost')),
      el('p', { class: 'small muted' }, 'Nothing is saved until the code is confirmed. The key expires in ',
        Math.round((d.expires_in || 600) / 60), ' minutes.'));
    code.focus();
  };
  idle();
  return box;
}

/** Settings -> Admin -> Authentication (admins only; the server refuses
 *  anyone else): the master two-step switch, the per-account switches, and
 *  "Require SSO outside local networks". Each change applies at once. */
export function authSettingsPanel() {
  const box = el('div', { class: 'auth-settings' }, el('p', { class: 'small muted' }, 'Loading…'));
  const refresh = async () => {
    let s;
    try { s = await api('GET', '/admin/auth'); } catch (e) { fill(box, el('p', { class: 'error small' }, e.message)); return; }
    const put = async (body, undo) => {
      try { await api('PUT', '/admin/auth', body); await loadMe(); refresh(); } catch (e) { undo(); toast(e.message, true); }
    };
    const master = el('input', { type: 'checkbox', checked: s.two_factor || null });
    master.addEventListener('change', () => put({ two_factor: master.checked }, () => { master.checked = !master.checked; }));
    const sso = el('input', { type: 'checkbox', checked: s.require_sso_remote || null });
    sso.addEventListener('change', () => {
      if (!sso.checked && !confirm('Allow password sign-in from any network? Accounts with two-step sign-in on and set up still need their code.')) {
        sso.checked = true; return;
      }
      put({ require_sso_remote: sso.checked }, () => { sso.checked = !sso.checked; });
    });
    const row = (a) => {
      const cb = el('input', { type: 'checkbox', checked: a.two_factor || null, 'aria-label': 'Two-step sign-in for ' + a.display_name });
      cb.addEventListener('change', async () => {
        if (!cb.checked && a.enrolled && !confirm('Turn two-step sign-in off for ' + a.display_name + '? Their authenticator is removed; '
          + 'if it is turned on again they set up a new one.')) { cb.checked = true; return; }
        try { await api('PATCH', '/users/' + encodeURIComponent(a.id), { two_factor: cb.checked }); await loadMe(); refresh(); } catch (e) { cb.checked = !cb.checked; toast(e.message, true); }
      });
      const status = !a.two_factor ? 'off' : a.enrolled ? 'on, code required' : 'on, not set up yet (password alone until they do)';
      return el('li', { class: 'user-row' + (a.disabled ? ' disabled' : '') },
        el('label', { class: 'user-name' }, cb, ' ', a.display_name, el('span', { class: 'muted small' }, ' @' + a.username)),
        el('span', { class: 'small muted' }, status));
    };
    fill(box,
      s.unreadable ? el('p', { class: 'error small' }, 'The authentication settings file could not be read, so the strict settings apply. Fix or remove it on the server.') : null,
      el('label', { class: 'setting' }, master, ' Two-step sign-in (authenticator codes)'),
      el('p', { class: 'small muted' }, 'Off: nobody is asked for a code. On: choose the accounts below. An account that is switched on ',
        'but has not set up an authenticator signs in with its password and is offered the set-up; it is never locked out.'),
      s.two_factor ? el('ul', { class: 'user-list' }, s.accounts.map(row)) : null,
      el('label', { class: 'setting' }, sso, ' Require SSO outside local networks'),
      el('p', { class: 'small muted' }, s.oidc
        ? 'On: password sign-in works only from local networks, and everyone else signs in with Authelia. Off: password sign-in works from any network.'
        : 'Single sign-on is not configured, so password sign-in works from any network whatever this says.',
      ' First-admin setup is always local-only.'));
  };
  refresh();
  return box;
}

function openAccount() {
  modal('Your account', accountPanel(), [{ label: 'Done', class: 'primary', onclick: () => true }], { noFocus: true });
}

// -- admin: accounts and the shared password ----------------------------------

/** A one-time setup code, shown once: the server keeps only its digest. */
function showCode(res, what) {
  const link = location.origin + '/redeem#' + res.token;
  const expires = new Date(res.expires_at * 1000).toLocaleString();
  const copy = (text) => navigator.clipboard.writeText(text).then(() => toast('Copied'), () => toast('Copy it by hand', true));
  modal(what, el('div', { class: 'setup-code' },
    el('p', {}, 'Give ', el('strong', {}, res.user.display_name), ' this link (or the code, to enter at /redeem). ',
      'It works once, until ', expires, '. It is shown only now.'),
    el('code', { class: 'code-box' }, link),
    el('div', { class: 'row' }, btn('Copy link', () => copy(link), 'small'), btn('Copy code', () => copy(res.token), 'small')),
    el('p', { class: 'small muted' }, 'Send it by a channel you trust; this app sends no email.')),
  [{ label: 'Done', class: 'primary', onclick: () => true }]);
}

export function adminPanel() {
  const box = el('div', { class: 'users-panel' }, el('p', { class: 'small muted' }, 'Loading…'));
  const refresh = async () => {
    let users;
    try { users = (await api('GET', '/users')).users; } catch (e) { fill(box, el('p', { class: 'error small' }, e.message)); return; }
    const patch = async (u, body) => {
      try { await api('PATCH', '/users/' + encodeURIComponent(u.id), body); refresh(); } catch (e) { toast(e.message, true); }
    };
    const reset = async (u) => {
      if (!confirm('Issue a one-time code for ' + u.display_name + ' to set a new password? Their current password keeps working until they use it.')) return;
      try { showCode(await api('POST', '/users/' + encodeURIComponent(u.id) + '/reset'), 'Password reset code'); } catch (e) { toast(e.message, true); }
    };
    const post = async (u, what, question) => {
      if (!confirm(question)) return;
      try { await api('POST', '/users/' + encodeURIComponent(u.id) + '/' + what); refresh(); } catch (e) { toast(e.message, true); }
    };
    const rows = users.map((u) => el('li', { class: 'user-row' + (u.disabled ? ' disabled' : '') },
      el('span', { class: 'user-name' }, u.display_name, el('span', { class: 'muted small' }, ' @' + u.username)),
      el('span', { class: 'small muted' }, [u.is_admin ? 'admin' : '', u.disabled ? 'disabled' : '', u.has_password ? '' : 'no password yet',
        u.email || 'no e-mail', u.has_totp ? '2FA on' : '', u.oidc_linked ? 'Authelia' : '']
        .filter(Boolean).join(' · ')),
      el('span', { class: 'user-actions' },
        btn('Rename', () => { const n = prompt('Display name', u.display_name); if (n) patch(u, { display_name: n }); }, 'small ghost'),
        btn('E-mail', () => {
          const m = prompt('E-mail (an Authelia sign-in with this address links to this account; empty clears it)', u.email || '');
          if (m !== null) patch(u, { email: m.trim() });
        }, 'small ghost'),
        u.has_totp ? btn('Reset 2FA', () => post(u, 'totp-reset', 'Remove ' + u.display_name + '’s authenticator? '
          + 'They are signed out, and sign in with their password alone until they set up a new one.'), 'small ghost') : null,
        u.oidc_linked ? btn('Unlink Authelia', () => post(u, 'oidc-unlink', 'Unlink ' + u.display_name + ' from their Authelia '
          + 'identity? Their next Authelia sign-in links again by username or e-mail.'), 'small ghost') : null,
        btn(u.is_admin ? 'Remove admin' : 'Make admin', () => patch(u, { is_admin: !u.is_admin }), 'small ghost'),
        btn(u.disabled ? 'Enable' : 'Disable', () => {
          if (u.disabled || confirm('Disable ' + u.display_name + '? They are signed out at once and cannot sign in.')) patch(u, { disabled: !u.disabled });
        }, 'small ghost'),
        u.disabled ? null : btn('Reset code', () => reset(u), 'small ghost'))));
    const uname = el('input', { type: 'text', placeholder: 'username', maxlength: 32, autocapitalize: 'none', spellcheck: 'false', 'aria-label': 'New username' });
    const dname = el('input', { type: 'text', placeholder: 'Display name', maxlength: 80, 'aria-label': 'Display name' });
    const email = el('input', { type: 'email', placeholder: 'e-mail (optional)', maxlength: 254, 'aria-label': 'E-mail' });
    const admin = el('input', { type: 'checkbox' });
    const create = async () => {
      try {
        const res = await api('POST', '/users', { username: uname.value, display_name: dname.value, email: email.value.trim(), is_admin: admin.checked });
        uname.value = dname.value = email.value = ''; admin.checked = false;
        showCode(res, 'New account');
        refresh();
      } catch (e) { toast(e.message, true); }
    };
    fill(box, el('ul', { class: 'user-list' }, rows),
      el('div', { class: 'cat-row' }, uname, dname, email, el('label', { class: 'small' }, admin, ' admin'), btn('Add account', create, 'small')),
      el('p', { class: 'small muted' }, 'There is no sign-up: you create each account here and hand its owner a one-time code ',
        '(valid 48 hours) to set their own password.'),
      state.me && state.me.oidc ? el('p', { class: 'small muted' }, 'Sign in with Authelia creates an account on first use, ',
        'or links to an existing one with the same username or e-mail. Where passwords work, and who needs a code, is set under Authentication.') : null);
  };
  refresh();
  return box;
}

export function breakGlassPanel() {
  const bg = state.me && state.me.break_glass;
  if (!bg || !bg.configured) return null;
  const toggle = el('input', { type: 'checkbox', checked: bg.enabled || null });
  toggle.addEventListener('change', async () => {
    const want = toggle.checked;
    if (!want && !confirm('Switch the shared password off? Its sign-ins end now, and only accounts can sign in.')) { toggle.checked = true; return; }
    try {
      await api('PUT', '/settings', { auth: { break_glass: want } });
      await loadMe();
      if (state.me) showIdentity();
      toast(want ? 'Shared password on' : 'Shared password off');
    } catch (e) {
      toggle.checked = !want;
      if (!/sign in required/i.test(e.message)) toast(e.message, true);
    }
  });
  return el('div', {},
    el('label', { class: 'setting' }, toggle, ' Allow the shared password (WANDERLOST_PASSWORD) to sign in as an admin'),
    el('p', { class: 'small muted' }, 'Break-glass access: keep it on until an admin account works, then switch it off. ',
      'Unsetting the variable and restarting does the same.'));
}

// -- a trip's sharing ------------------------------------------------------------

export async function loadAccess() {
  try { state.access = await api('GET', tpath('/access')); } catch (e) { state.access = null; }
  return state.access;
}

export async function shareDialog() {
  const access = await loadAccess();
  if (!access) return;
  let people = [];
  try { people = (await api('GET', '/users/directory')).users; } catch (e) { toast(e.message, true); }
  const body = el('div', { class: 'share-panel' });
  const aclBox = el('div');
  body.append(aclBox);
  const set = async (uid, role) => {
    try { state.access = await api('PUT', tpath('/access'), { user_id: uid, role }); draw(); } catch (e) { toast(e.message, true); }
  };
  const draw = () => {
    const a = state.access;
    const taken = new Set([a.owner && a.owner.id, ...a.acl.map((x) => x.id)]);
    const free = people.filter((u) => !taken.has(u.id));
    const roleSelect = (cur, onchange) => {
      const s = el('select', { 'aria-label': 'Access' }, el('option', { value: 'editor' }, 'Can edit'), el('option', { value: 'viewer' }, 'Can view'));
      s.value = cur;
      s.addEventListener('change', () => onchange(s.value));
      return s;
    };
    const pick = el('select', { 'aria-label': 'Account' }, free.map((u) => el('option', { value: u.id }, u.display_name + ' (@' + u.username + ')')));
    const pickRole = roleSelect('viewer', () => {});
    const xfer = el('select', { 'aria-label': 'New owner' }, people.filter((u) => !a.owner || u.id !== a.owner.id)
      .map((u) => el('option', { value: u.id }, u.display_name + ' (@' + u.username + ')')));
    fill(aclBox,
      el('p', {}, 'Owner: ', el('strong', {}, a.owner ? a.owner.display_name : 'the first admin')),
      el('ul', { class: 'user-list' }, a.acl.length ? a.acl.map((x) => el('li', { class: 'user-row' },
        el('span', { class: 'user-name' }, x.display_name, x.disabled ? el('span', { class: 'muted small' }, ' (disabled)') : null),
        roleSelect(x.role, (r) => set(x.id, r)),
        btn('Remove', () => set(x.id, null), 'small ghost'))) : el('li', { class: 'muted small' }, 'Not shared with anyone yet.')),
      free.length ? el('div', { class: 'cat-row' }, pick, pickRole, btn('Share', () => set(pick.value, pickRole.value), 'small')) :
        el('p', { class: 'small muted' }, 'Everyone with an account already has access.'),
      el('p', { class: 'small muted' }, 'Editors change the trip\'s content. Viewers only read it. ',
        'Only the owner (or an admin) shares, deletes or hands the trip over. Changes apply at once.'),
      xfer.options.length ? el('details', { class: 'transfer' }, el('summary', {}, 'Transfer ownership'),
        el('div', { class: 'cat-row' }, xfer, btn('Transfer…', async () => {
          const who = xfer.options[xfer.selectedIndex].textContent;
          if (!confirm('Make ' + who + ' the owner of this trip? You stay on it as an editor, and only the new owner can undo this.')) return;
          try {
            state.access = await api('POST', tpath('/transfer'), { user_id: xfer.value });
            toast('Ownership transferred');
            draw();
          } catch (e) { toast(e.message, true); }
        }, 'small danger'))) : null);
  };
  draw();
  if (access.can_share) {
    const link = await shareLinkSection();
    if (link) body.append(link);
  }
  modal('Share trip', body, [{ label: 'Done', class: 'primary', onclick: () => true }], { noFocus: true });
}

// -- public view-only link (U4) ---------------------------------------------------

const EXPIRY_LABEL = { 7: '7 days', 30: '30 days', null: 'No expiry' };

const whenText = (iso) => {
  const d = new Date(iso);
  return isNaN(d) ? String(iso) : d.toLocaleString(undefined, { day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit' });
};

/** One sentence for the link's state, as the server reports it. */
export function linkStateText(link) {
  if (!link || link.state === 'none') return 'No link yet.';
  if (link.state === 'active') return link.expires_at ? 'Active until ' + whenText(link.expires_at) + '.' : 'Active, with no expiry.';
  if (link.state === 'expired') return 'Expired' + (link.expires_at ? ' on ' + whenText(link.expires_at) : '') + '.';
  if (link.state === 'revoked') return 'Revoked' + (link.revoked_at ? ' on ' + whenText(link.revoked_at) : '') + '.';
  return '';
}

/** The owner's link controls: create (with an expiry), copy, revoke. The
 *  server sends the token once, in the reply to "Create"; it lives only in
 *  this dialog and is gone when it closes (only its hash is stored). */
async function shareLinkSection() {
  let link;
  try { link = await api('GET', tpath('/share-link')); } catch (e) { return null; }
  let fresh = '';
  const box = el('div', { class: 'share-link' });
  const expiry = el('select', { 'aria-label': 'Link expires after' },
    (link.expiry_choices || [7, 30, null]).map((d) => el('option', { value: d === null ? 'none' : String(d) }, EXPIRY_LABEL[d])));
  expiry.value = String(link.default_expiry || 30);
  const copy = (input) => {
    const done = () => toast('Link copied');
    const byHand = () => { input.focus(); input.select(); toast('Copy the selected link by hand', true); };
    if (navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(input.value).then(done, byHand);
    else byHand();
  };
  const create = async () => {
    if (link.state === 'active' && !confirm('Create a new link? The current link stops working at once.')) return;
    const days = expiry.value === 'none' ? null : Number(expiry.value);
    try {
      const r = await api('POST', tpath('/share-link'), { expires_days: days });
      fresh = location.origin + r.path;
      delete r.token;
      delete r.path;
      link = r;
      draw();
    } catch (e) { toast(e.message, true); }
  };
  const revoke = async () => {
    if (!confirm('Revoke this link? Anyone who has it loses access at once.')) return;
    try { link = await api('DELETE', tpath('/share-link')); fresh = ''; draw(); toast('Link revoked'); } catch (e) { toast(e.message, true); }
  };
  const draw = () => {
    const urlBox = fresh ? el('input', { type: 'text', readonly: true, value: fresh, 'aria-label': 'Share link', class: 'share-link-url' }) : null;
    if (urlBox) urlBox.addEventListener('focus', () => urlBox.select());
    fill(box,
      el('h3', { class: 'share-sub' }, 'View-only link'),
      el('p', { class: 'small' }, linkStateText(link)),
      urlBox ? el('div', { class: 'cat-row' }, urlBox, btn('Copy link', () => copy(urlBox), 'small')) : null,
      urlBox ? el('p', { class: 'small muted' }, 'This link is shown only now. If you lose it, create a new one (the old one then stops working).') : null,
      el('div', { class: 'cat-row' },
        el('label', { class: 'small' }, 'Expires after ', expiry),
        btn(link.state === 'active' ? 'Create new link' : 'Create link', create, 'small'),
        link.state === 'active' ? btn('Revoke', revoke, 'small danger') : null),
      el('p', { class: 'small muted' }, 'Anyone with this link can view this trip until it expires or you revoke it.'));
  };
  draw();
  return box;
}

export async function leaveTrip() {
  if (!confirm('Leave this trip? It stays as it is for everyone else; you lose access until the owner shares it again.')) return;
  try {
    await api('POST', tpath('/leave'));
    location.hash = '#/';
    toast('You left the trip');
  } catch (e) { toast(e.message, true); }
}
