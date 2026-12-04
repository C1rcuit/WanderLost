/* Settings → Background jobs: the built-in scheduler's jobs, each with its
 * schedule, an on/off switch, its last result and a "Run now" button.
 * Everything here goes through the same API an agent would use:
 *   GET /api/jobs, PATCH /api/jobs/<name>, POST /api/jobs/<name>/run.
 * Also shows whether the optional Immich connection works (booleans only). */

import { el, fill, btn, toast } from './util.js';
import { api, state } from './state.js';

const STATUS_LABEL = { ok: 'OK', partial: 'Partly done', failed: 'Failed' };

function when(iso) {
  if (!iso) return 'never';
  const d = new Date(iso);
  return isNaN(d) ? iso : d.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' });
}

function schedule(j) {
  if (j.interval_minutes) {
    const m = j.interval_minutes;
    return 'Every ' + (m % 60 ? m + ' minutes' : (m / 60 === 1 ? 'hour' : m / 60 + ' hours'));
  }
  return 'Daily at ' + j.time_of_day;
}

export function jobsPanel() {
  const box = el('div', { class: 'jobs' }, el('p', { class: 'muted small' }, 'Loading…'));
  let timer = null;

  const load = async () => {
    let data;
    try { data = await api('GET', '/jobs'); } catch (e) {
      fill(box, el('p', { class: 'error small' }, 'Could not load the jobs: ' + e.message));
      return;
    }
    draw(data);
    clearTimeout(timer);
    // While anything runs, refresh every few seconds (until the dialog closes).
    if (data.jobs.some((j) => j.running)) timer = setTimeout(() => { if (box.isConnected) load(); }, 3000);
  };

  const draw = (data) => {
    const s = data.scheduler;
    fill(box,
      s.active ? null : el('p', { class: 'small warn-note' },
        'The scheduler is off on this server (WANDERLOST_SCHEDULER=off): jobs run only with "Run now".'),
      s.settings_error ? el('p', { class: 'small warn-note' }, 'Using default job settings: ' + s.settings_error) : null,
      data.jobs.map((j) => {
        const toggle = el('input', { type: 'checkbox', 'aria-label': 'Run ' + j.title + ' automatically' });
        toggle.checked = j.enabled;
        toggle.addEventListener('change', async () => {
          toggle.disabled = true;
          try {
            await api('PATCH', '/jobs/' + encodeURIComponent(j.name), { enabled: toggle.checked });
            toast(j.title + (toggle.checked ? ' will run on its schedule' : ' is paused'));
          } catch (e) { toast('Could not change the job: ' + e.message, true); }
          load();
        });
        const r = j.last_result;
        const run = btn(j.running ? 'Running…' : 'Run now', async () => {
          run.disabled = true;
          try { await api('POST', '/jobs/' + encodeURIComponent(j.name) + '/run'); toast(j.title + ' started'); } catch (e) { toast(e.message, true); }
          load();
        }, 'small');
        run.disabled = j.running;
        return el('div', { class: 'job' + (j.enabled ? '' : ' off') },
          el('div', { class: 'job-head' },
            el('label', { class: 'job-switch' }, toggle, el('strong', {}, j.title)),
            el('span', { class: 'muted small' }, schedule(j)), el('span', { class: 'spacer' }), run),
          el('p', { class: 'small muted job-desc' }, j.description),
          el('p', { class: 'small job-last' },
            'Last run: ', when(j.last_run_at),
            r ? el('span', { class: 'job-status status-' + r.status }, STATUS_LABEL[r.status] || r.status) : null,
            r && r.message ? el('span', { class: 'muted' }, ' ' + r.message) : null),
          j.enabled && j.next_run_at && !j.running ? el('p', { class: 'small muted job-next' }, 'Next: ', when(j.next_run_at)) : null);
      }),
      el('p', { class: 'small muted' }, 'Times are the server\'s local time (' + (s.timezone || 'unknown zone') + '). ',
        'Job settings and results are kept in the data folder\'s settings.json.'));
  };

  load();
  return el('div', { class: 'setting' }, el('span', { class: 'setting-label' }, 'Background jobs'), box, immichStatus());
}

/** One line on the optional Immich connection; nothing when it is not configured. */
function immichStatus() {
  const line = el('p', { class: 'small muted' });
  if (!(state.config && state.config.immich)) return null;
  line.textContent = 'Immich: checking…';
  api('GET', '/immich/status').then((s) => {
    line.textContent = 'Immich: ' + (s.authorized ? 'connected' : s.reachable ? 'reachable, but the API key was refused' : 'not reachable');
  }).catch(() => { line.textContent = 'Immich: status unavailable'; });
  return line;
}
