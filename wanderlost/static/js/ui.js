/* Dialogs, generated forms, and the file picker + upload loop. */

import { el, btn, toast } from './util.js';
import { state, write } from './state.js';

export function modal(title, body, actions, opts) {
  opts = opts || {};
  const back = el('div', { class: 'modal-back' });
  const foot = el('div', { class: 'modal-foot' });
  // opts.editing: the id of the record this dialog edits ('_trip' for the
  // trip itself). live.js reads it to leave an open form alone when that
  // record changes elsewhere, and hears 'wl-editor-closed' when it closes.
  const box = el('div', { class: 'modal' + (opts.wide ? ' wide' : ''), role: 'dialog', 'aria-modal': 'true', 'aria-label': title,
    'data-editing': opts.editing || null },
    el('div', { class: 'modal-head' }, el('h3', {}, title), btn('×', () => close(), 'icon ghost', 'Close')),
    el('div', { class: 'modal-body' }, body), foot);
  function close() {
    back.remove();
    document.removeEventListener('keydown', onKey);
    if (opts.onclose) opts.onclose();
    if (opts.editing) document.dispatchEvent(new CustomEvent('wl-editor-closed', { detail: opts.editing }));
  }
  function onKey(e) {
    if (e.key === 'Escape' && back === [...document.querySelectorAll('.modal-back')].pop()) close();
  }
  for (const a of (actions || []).filter(Boolean)) {
    foot.append(btn(a.label, async () => {
      try {
        if ((await a.onclick()) !== false) close();
      } catch (e) { /* keep the dialog open; the error was shown */ }
    }, a.class));
  }
  back.append(box);
  back.addEventListener('mousedown', (e) => { if (e.target === back) close(); });
  document.addEventListener('keydown', onKey);
  document.body.append(back);
  const first = box.querySelector('input, textarea, select');
  if (first && !opts.noFocus) first.focus();
  return { close, box };
}

/** Build a form from a field list. Returns { node, inputs, read() }. */
export function form(fields, values) {
  const node = el('div', { class: 'form' });
  const inputs = {};
  for (const f of fields) {
    if (f.type === 'heading') { node.append(el('h4', { class: 'form-heading' }, f.label)); continue; }
    let input;
    if (f.type === 'textarea') input = el('textarea', { rows: f.rows || 3 });
    else if (f.type === 'select') {
      input = el('select', {}, f.options.map(([v, l]) => el('option', { value: v }, l)));
    } else input = el('input', { type: f.type || 'text', step: f.step, list: f.list, placeholder: f.placeholder,
      inputmode: f.inputmode, maxlength: f.maxlength, autocapitalize: f.autocapitalize });
    const v = f.get ? f.get(values) : values[f.key];
    input.value = v == null ? '' : String(v);
    inputs[f.key] = input;
    node.append(el('label', { class: 'field' + (f.wide ? ' wide' : '') }, el('span', {}, f.label), input));
  }
  return {
    node, inputs,
    read() {
      const o = {};
      for (const f of fields) {
        if (!inputs[f.key] || f.readonly) continue;
        let v = inputs[f.key].value;
        if (f.num) v = v.trim() === '' ? null : Number(v);
        o[f.key] = v;
      }
      return o;
    },
  };
}

export function pickFiles(accept, multiple) {
  return new Promise((resolve) => {
    const input = el('input', { type: 'file', accept, multiple: multiple || null, class: 'hidden-input' });
    input.addEventListener('change', () => { resolve([...input.files]); input.remove(); });
    document.body.append(input);
    input.click();
  });
}

export async function upload(role, target, files) {
  let res;
  for (const f of files) {
    if (state.config && f.size > state.config.max_upload) {
      toast(f.name + ' is larger than the upload limit', true);
      continue;
    }
    const q = new URLSearchParams({ role, target, name: f.name });
    try {
      res = await write('POST', '/upload?' + q, f);
    } catch (e) { /* toast already shown */ }
  }
  return res;
}
