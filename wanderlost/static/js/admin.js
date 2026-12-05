/* Settings → Admin panel (admins only; the server refuses everyone else):
 * health and resources, sign-ins, the audit log, outbound services and
 * issues. One read of GET /api/admin when opened or refreshed — nothing
 * polls. Every value reaches the page as text (el() appends text nodes). */

import { el, fill, btn, fmtSize } from './util.js';
import { api } from './state.js';
import { modal } from './ui.js';

const when = (iso) => {
  if (!iso) return '—';
  const d = new Date(iso);
  return isNaN(d) ? iso : d.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'medium' });
};

function duration(s) {
  const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60);
  return (d ? d + 'd ' : '') + (d || h ? h + 'h ' : '') + m + 'm';
}

const size = (n) => (typeof n !== 'number' ? '—' : n >= 1 << 30 ? (n / (1 << 30)).toFixed(1) + ' GB' : fmtSize(n));

function table(head, rows, empty) {
  if (!rows.length) return el('p', { class: 'small muted' }, empty || 'Nothing recorded yet.');
  return el('div', { class: 'admin-table-wrap' }, el('table', { class: 'admin-table' },
    el('thead', {}, el('tr', {}, head.map((h) => el('th', {}, h)))),
    el('tbody', {}, rows.map((r) => el('tr', { class: r.cls || null }, r.cells.map((c) => el('td', {}, c ?? '—')))))));
}

function section(title, summary, body, open) {
  return el('details', { class: 'admin-section', open: !!open },
    el('summary', {}, el('strong', {}, title), summary ? el('span', { class: 'small muted' }, ' — ', summary) : null), body);
}

const retained = (log) => log.retained + ' kept (newest ' + Math.min(log.retained, log.entries.length) +
  ' shown; the oldest are dropped past ' + log.cap + ')';

function health(h, r) {
  const ok = (c) => (c ? (c.ok ? 'OK' : 'Problem') + ' — ' + c.message : '—');
  const a = h.aeroapi;
  const mem = r.memory || {};
  const disk = r.disk || {};
  return [
    table(['', ''], [
      { cells: ['Up since', when(h.started_at) + ' (' + duration(h.uptime_s) + ')'] },
      { cells: ['Version', h.version + (h.commit ? ' · commit ' + h.commit.slice(0, 12) : '')] },
      { cells: ['Data folder', ok(h.checks.data_dir)], cls: h.checks.data_dir.ok ? null : 'admin-bad' },
      { cells: ['Flight store', ok(h.checks.flight_store)], cls: h.checks.flight_store.ok ? null : 'admin-bad' },
      { cells: ['Scheduler', h.scheduler.active ? 'running (checks every ' + h.scheduler.poll_seconds + ' s)' : 'off: jobs run only by hand'] },
      { cells: ['AeroAPI lookups', !a.configured ? 'not configured' : a.usage
        ? 'today ' + a.usage.count + ' / ' + a.daily_cap + ' · this month ' + a.usage.month_count + ' / ' + a.monthly_cap
        : 'no usage recorded'] },
      { cells: ['Memory (RSS)', size(mem.rss) + (mem.peak ? ' (peak ' + size(mem.peak) + ')' : '')] },
      { cells: ['Data folder size', size(r.data_dir.bytes) + ' in ' + r.data_dir.files + ' files' + (r.data_dir.complete ? '' : ' (stopped counting)')] },
      { cells: ['Data volume', disk.error ? disk.error : size(disk.free) + ' free of ' + size(disk.total)] },
    ]),
    el('p', { class: 'small muted' }, 'Sampled ', when(r.sampled_at), ' when this panel was opened; nothing is monitored in the background.'),
    el('h5', {}, 'Scheduled jobs'),
    table(['Job', 'Last run', 'Result', 'Next run'], h.jobs.map((j) => ({
      cls: j.last_status === 'failed' ? 'admin-bad' : null,
      cells: [j.title + (j.enabled ? '' : ' (paused)') + (j.running ? ' — running' : ''), when(j.last_run_at),
        j.last_status ? j.last_status + (j.last_message ? ': ' + j.last_message : '') : '—', when(j.next_run_at)] }))),
  ];
}

function logins(l) {
  return [
    el('p', { class: 'small muted' }, retained(l)),
    table(['When', 'User', 'IP', 'Method', 'Result', 'Second factor', 'Note'], l.entries.map((e) => ({
      cls: e.result === 'failure' ? 'admin-bad' : null,
      cells: [when(e.t), e.username || '—', e.ip + (e.peer ? ' (via ' + e.peer + ')' : ''), e.method, e.result,
        e.second_factor || '—', e.reason || ''] }))),
  ];
}

function audit(a) {
  const detail = (d) => (d ? Object.entries(d).map(([k, v]) => k + ': ' + (typeof v === 'object' ? JSON.stringify(v) : v)).join(', ') : '');
  return [
    el('p', { class: 'small muted' }, retained(a)),
    table(['When', 'Who', 'Action', 'Target', 'Details', 'IP'], a.entries.map((e) => ({
      cells: [when(e.t), (e.actor && e.actor.name) || '—', e.action, e.target || '', detail(e.detail), e.ip || ''] }))),
  ];
}

function services(s) {
  return [
    table(['Service', 'Calls', 'OK', 'Failed', 'Last call'], s.services.map((x) => ({
      cls: x.last_ok === false ? 'admin-bad' : null,
      cells: [x.label + (x.configured ? '' : ' (not configured)'), x.calls, x.ok, x.failed,
        x.last_at ? when(x.last_at) + ' — ' + (x.last_ok ? 'OK' : 'failed') + (x.last_status ? ' (HTTP ' + x.last_status + ')' : '') +
          (x.last_error ? ': ' + x.last_error : '') : 'never'] }))),
    el('p', { class: 'small muted' }, 'Counted since ', when(s.since), '.'),
    el('h5', {}, 'Recent calls'),
    table(['When', 'Service', 'Operation', 'Time', 'Outcome'], s.recent.map((c) => ({
      cls: c.ok ? null : 'admin-bad',
      cells: [when(c.t), c.service, c.operation, c.ms + ' ms',
        (c.ok ? 'OK' : 'failed') + (c.status ? ' (HTTP ' + c.status + ')' : '') + (c.error ? ': ' + c.error : '')] }))),
    el('h5', {}, 'Map tiles'),
    el('p', { class: 'small' }, s.tiles.note),
    table(['Basemap', 'Provider URL'], s.tiles.basemaps.map((b) => ({ cells: [b.name, b.url] }))),
  ];
}

function issues(i) {
  return [
    el('p', { class: 'small muted' }, retained(i)),
    table(['When', 'Level', 'Source', 'Message'], i.entries.map((e) => ({
      cls: e.level === 'error' ? 'admin-bad' : null, cells: [when(e.t), e.level, e.source, e.message] })), 'No issues recorded.'),
  ];
}

export function openAdminPanel() {
  const box = el('div', { class: 'admin-panel' }, el('p', { class: 'muted small' }, 'Loading…'));
  const load = async () => {
    let d;
    try { d = await api('GET', '/admin'); } catch (e) {
      fill(box, el('p', { class: 'error small' }, 'Could not load the admin panel: ' + e.message));
      return;
    }
    const failedSvc = d.services.services.reduce((n, x) => n + x.failed, 0);
    fill(box,
      section('Health & resources', duration(d.health.uptime_s) + ' up · ' + size(d.resources.memory.rss) + ' memory',
        health(d.health, d.resources), true),
      section('Sign-ins', d.logins.totals.success + ' succeeded, ' + d.logins.totals.failure + ' failed', logins(d.logins)),
      section('Audit log', d.audit.retained + ' actions', audit(d.audit)),
      section('Services', d.services.services.reduce((n, x) => n + x.calls, 0) + ' outbound calls, ' + failedSvc + ' failed',
        services(d.services)),
      section('Issues', (d.issues.totals.error || 0) + ' errors, ' + (d.issues.totals.warning || 0) + ' warnings', issues(d.issues)));
  };
  load();
  modal('Admin panel', box, [{ label: 'Refresh', onclick: () => { load(); return false; } },
    { label: 'Done', class: 'primary', onclick: () => true }], { wide: true, noFocus: true });
}

export const adminPanelButton = () => el('div', { class: 'setting' },
  btn('Open admin panel', openAdminPanel, 'small'),
  el('p', { class: 'small muted' }, 'Sign-ins, audit log, outbound services, health, resources and issues.'));
