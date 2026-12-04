/* Drag-and-drop reordering for days, entries, cards, checklist and expenses. */

import { state } from './state.js';
import { moveRecord } from './conflict.js';

export function draggable(node, handle, group, id) {
  node.dataset.dragGroup = group;
  node.dataset.dragId = id;
  handle.addEventListener('pointerdown', () => { node.draggable = true; });
  handle.addEventListener('pointerup', () => { if (!state.drag) node.draggable = false; });
  node.addEventListener('dragstart', (e) => {
    if (!node.draggable) return;
    e.stopPropagation();
    state.drag = { group, id };
    e.dataTransfer.effectAllowed = 'move';
    e.dataTransfer.setData('text/plain', id);
    setTimeout(() => node.classList.add('dragging'), 0);
  });
  node.addEventListener('dragend', () => {
    node.draggable = false;
    node.classList.remove('dragging');
    clearDropMarks();
    state.drag = null;
  });
}

function clearDropMarks() {
  document.querySelectorAll('.drop-before, .drop-after, .drop-into').forEach((n) => n.classList.remove('drop-before', 'drop-after', 'drop-into'));
}

function dropIndex(container, group, y) {
  const items = [...container.children].filter((c) => c.dataset.dragGroup === group && c.dataset.dragId !== state.drag.id);
  let idx = items.length;
  for (let i = 0; i < items.length; i++) {
    const r = items[i].getBoundingClientRect();
    if (y < r.top + r.height / 2) { idx = i; break; }
  }
  return { idx, items };
}

/** Make `container` accept drops of `group` items. For entries, `to` is the day. */
export function dropZone(container, group, to, appendOnly) {
  container.addEventListener('dragover', (e) => {
    if (!state.drag || state.drag.group !== group) return;
    e.preventDefault();
    e.stopPropagation();
    e.dataTransfer.dropEffect = 'move';
    clearDropMarks();
    if (appendOnly) { container.classList.add('drop-into'); return; }
    const { idx, items } = dropIndex(container, group, e.clientY);
    if (items[idx]) items[idx].classList.add('drop-before');
    else if (items.length) items[items.length - 1].classList.add('drop-after');
    else container.classList.add('drop-into');
  });
  container.addEventListener('dragleave', (e) => {
    if (!container.contains(e.relatedTarget)) container.classList.remove('drop-into');
  });
  container.addEventListener('drop', async (e) => {
    if (!state.drag || state.drag.group !== group) return;
    e.preventDefault();
    e.stopPropagation();
    const id = state.drag.id;
    const idx = appendOnly ? 100000 : dropIndex(container, group, e.clientY).idx;
    clearDropMarks();
    state.drag = null;
    const body = { id, index: idx };
    if (group === 'entries') body.to = to;
    try { await moveRecord(body); } catch (err) { /* shown */ }
  });
}
