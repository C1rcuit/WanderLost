/* The phone bottom sheet behind Home and Flights (owner direction, Dec 4,
 * after Flighty): on phones (max-width 600px, the app's phone breakpoint)
 * the map fills the screen and the page's information sits in a sheet at
 * the bottom with rounded top corners and a grip. It rests collapsed
 * (showing a summary the page chooses), halfway when the page is tall
 * enough, or fully open; a drag or flick that starts on the sheet moves it
 * between those rests, and the map above it stays the map's.
 *
 * Fully open, the content scrolls; a drag that starts there moves the
 * sheet only from the content's top edge pulling down (the usual bottom-
 * sheet rule). The choice is made on a drag's first move, because iOS lets
 * a page stop native scrolling only from the first touchmove; within one
 * drag that has started scrolling the content, the sheet cannot take over.
 *
 * On wider screens the sheet's own boxes are display: contents (app.css),
 * so the page's tiles lay out exactly as they did before the sheet, and
 * this module leaves every inline style off.
 *
 * Optional: a bar fixed under the sheet (Home's tile selector), and a
 * fourth rest below collapsed (opts.minimal, Home) where only the grip
 * shows above the bar and the map has the whole screen.
 * The grip is a button: a tap opens a collapsed sheet fully, raises a
 * grip-only one to its summary and collapses any other, so the keyboard
 * reaches every rest but the grip-only one, which only a drag reaches. */

import { el } from './util.js';
import { snapPoints, restList, restName, pickSnap, rubber, velocity, dragOwner } from './sheetlogic.js';

export const PHONE = '(max-width: 600px)';
const phoneQuery = () => (window.matchMedia ? window.matchMedia(PHONE) : null);
export const isPhone = () => { const q = phoneQuery(); return !!(q && q.matches); };

/** Make a sheet in `page` (the .home box, which must be its offset parent).
 *  opts:
 *    content   nodes for the sheet's scrolling body
 *    bar       a node fixed under the sheet, or null
 *    peek()    height in px of what the collapsed sheet shows, measured
 *              from the top of the content as it is laid out collapsed
 *    onPeek(on) the sheet is about to show (on) or leave (off) its
 *              collapsed summary — the page swaps what it lays out there
 *    anchor()  the content node to keep at the top when the sheet leaves
 *              its collapsed state (null: the top of the content)
 *    minimal   true: the sheet also rests all the way down ('min'),
 *              showing only its grip; a drag past collapsed reaches it
 *    onRest(name) after the sheet settles: 'min' | 'collapsed' | 'mid' | 'full'
 *  Returns { node, scroll, rest, go(name), refresh(), visible(), active(), destroy() }. */
export function bottomSheet(page, opts) {
  const grip = el('button', { type: 'button', class: 'wl-sheet-grip', 'aria-expanded': 'false', 'aria-label': 'Show more' },
    el('span', { class: 'wl-sheet-grip-bar', 'aria-hidden': 'true' }));
  const scroll = el('div', { class: 'wl-sheet-scroll' }, ...opts.content);
  const node = el('div', { class: 'wl-sheet is-peek', 'data-rest': 'collapsed' }, grip, scroll);
  const bar = opts.bar || null;
  const q = phoneQuery();
  let rests = { full: 0, mid: null, collapsed: 0 };
  let y = 0, sheetH = 0, barH = 0, peekH = 0;
  let rest = 'collapsed';
  let drag = null;
  let alive = true;
  let frame = 0;

  const active = () => alive && !!(q && q.matches);

  function place(to) {
    y = to;
    node.style.transform = 'translate3d(0,' + Math.round(to) + 'px,0)';
    page.style.setProperty('--wl-sheet-visible', Math.max(0, Math.round(barH + sheetH - to)) + 'px');
  }

  function setPeek(on) {
    if (node.classList.contains('is-peek') === on) return;
    if (opts.onPeek) opts.onPeek(on);
    node.classList.toggle('is-peek', on);
    if (on) scroll.scrollTop = 0;
    else {
      const a = opts.anchor && opts.anchor();
      scroll.scrollTop = a ? Math.max(0, a.offsetTop - 8) : 0;
    }
  }

  function clearStyles() {
    node.style.removeProperty('transform');
    node.style.removeProperty('height');
    node.style.removeProperty('bottom');
    page.style.removeProperty('--wl-sheet-visible');
  }

  /** Measure the page (and the summary, while it is what shows) and rest
   *  again where it was. Open, the summary's last height stands: measuring
   *  it would mean laying it out, which loses the reader's scroll place. */
  function layout() {
    if (!active()) { clearStyles(); return; }
    const H = page.clientHeight;
    barH = bar ? bar.offsetHeight : 0;
    const top = Math.max(12, Math.round(H * 0.06));
    sheetH = Math.max(120, H - barH - top);
    node.style.height = sheetH + 'px';
    node.style.bottom = barH + 'px';
    if (node.classList.contains('is-peek') || !peekH) {
      peekH = Math.min(Math.round(H * 0.5), Math.max(72, grip.offsetHeight + (opts.peek ? opts.peek() : 0)));
    }
    rests = snapPoints(sheetH, peekH, H, opts.minimal ? grip.offsetHeight : null);
    if ((rest === 'mid' && rests.mid == null) || (rest === 'min' && rests.min == null)) rest = 'collapsed';
    if (!drag) place(rests[rest]);
  }

  function settle(name, animate) {
    if (!active()) return;
    const was = rest;
    rest = name;
    node.classList.toggle('is-animating', animate !== false);
    node.classList.remove('is-dragging');
    const down = name === 'collapsed' || name === 'min';  // both show the summary (min: under the bar)
    if (!down) setPeek(false);
    else if ((was !== 'collapsed' && was !== 'min') || !node.classList.contains('is-peek')) {
      // Going down: keep the summary's first node on top while it slides,
      // and swap to the summary itself once it is down.
      const a = opts.anchor && opts.anchor();
      scroll.scrollTop = a ? Math.max(0, a.offsetTop - 8) : 0;
    }
    place(rests[name]);
    node.dataset.rest = name;
    grip.setAttribute('aria-expanded', String(name === 'full'));
    grip.setAttribute('aria-label', name === 'full' ? 'Show less' : 'Show more');
    clearTimeout(frame);
    frame = setTimeout(() => {
      node.classList.remove('is-animating');
      if (!alive) return;
      if ((rest === 'collapsed' || rest === 'min') && !drag) { setPeek(true); layout(); }
      if (opts.onRest) opts.onRest(rest);
    }, animate === false ? 0 : 320);
  }

  /* -- touch: the gesture, decided on its first move ----------------------- */

  function start(x, yy, t, target) {
    if (!active()) return;
    drag = { x0: x, y0: yy, from: y, owner: null, inScroll: scroll.contains(target), samples: [[yy, t]] };
  }

  /** Returns true when the sheet took this move (the caller then stops the
   *  browser's own handling). */
  function move(x, yy, t) {
    if (!drag) return false;
    const dx = x - drag.x0, dy = yy - drag.y0;
    if (!drag.owner) {
      if (!dx && !dy) return false;
      drag.owner = dragOwner({ dx, dy, inScroll: drag.inScroll, atFull: rest === 'full',
        scrollTop: scroll.scrollTop, scrollMax: scroll.scrollHeight - scroll.clientHeight });
      if (drag.owner !== 'sheet') return false;
      node.classList.remove('is-animating');
      node.classList.add('is-dragging');
      if ((rest === 'collapsed' || rest === 'min') && dy < 0) setPeek(false);  // opening: the whole content, the summary still on top
    }
    if (drag.owner !== 'sheet') return false;
    const r = restList(rests);
    place(rubber(drag.from + dy, r[0], r[r.length - 1]));
    drag.samples.push([yy, t]);
    if (drag.samples.length > 8) drag.samples.shift();
    return true;
  }

  function end() {
    if (!drag) return;
    const d = drag;
    drag = null;
    if (d.owner !== 'sheet') return;
    settle(restName(rests, pickSnap(rests, y, velocity(d.samples))));
  }

  const touchOf = (ev, id) => [...ev.changedTouches].find((t) => t.identifier === id);
  let touchId = null;
  node.addEventListener('touchstart', (ev) => {
    if (ev.touches.length !== 1) { drag = null; touchId = null; return; }
    const t = ev.touches[0];
    touchId = t.identifier;
    start(t.clientX, t.clientY, ev.timeStamp, ev.target);
  }, { passive: true });
  // Not passive: preventDefault() is how the sheet keeps a drag from
  // scrolling the content (or bouncing the page, on iOS).
  node.addEventListener('touchmove', (ev) => {
    const t = touchOf(ev, touchId);
    if (t && move(t.clientX, t.clientY, ev.timeStamp) && ev.cancelable) ev.preventDefault();
  }, { passive: false });
  node.addEventListener('touchend', end);
  node.addEventListener('touchcancel', end);

  // A mouse (a narrow desktop window) drags by the grip only; touch has the above.
  grip.addEventListener('pointerdown', (ev) => {
    if (ev.pointerType !== 'mouse' || ev.button !== 0) return;
    start(ev.clientX, ev.clientY, ev.timeStamp, grip);
    const mv = (e) => { if (move(e.clientX, e.clientY, e.timeStamp)) { e.preventDefault(); grip.dataset.dragged = '1'; } };
    const up = () => { window.removeEventListener('pointermove', mv); window.removeEventListener('pointerup', up); end(); };
    window.addEventListener('pointermove', mv);
    window.addEventListener('pointerup', up);
  });
  grip.addEventListener('click', () => {
    if (grip.dataset.dragged) { delete grip.dataset.dragged; return; }
    if (active()) settle(rest === 'collapsed' ? 'full' : 'collapsed');  // from min: up to the summary
  });

  /* -- keeping it measured -------------------------------------------------- */

  const ro = window.ResizeObserver ? new ResizeObserver(() => { if (!drag) layout(); }) : null;
  // The page (rotation, the iOS toolbar), the bar, and the content (a tile
  // folding, a card redrawn) all change what the sheet must measure.
  if (ro) { ro.observe(page); if (bar) ro.observe(bar); for (const c of opts.content) ro.observe(c); }
  const onMedia = () => {
    if (active()) { layout(); settle(rest, false); } else { clearStyles(); node.classList.add('is-peek'); }
  };
  if (q) { if (q.addEventListener) q.addEventListener('change', onMedia); else if (q.addListener) q.addListener(onMedia); }
  const onResize = () => { if (!drag) layout(); };
  window.addEventListener('resize', onResize);

  return {
    node,
    scroll,
    get rest() { return rest; },
    /** Rest at 'min' | 'collapsed' | 'mid' | 'full' (mid falls back to
     *  full, min to collapsed). */
    go(name, animate) {
      if (!active()) return;
      layout();
      settle(name === 'mid' && rests.mid == null ? 'full' : name === 'min' && rests.min == null ? 'collapsed' : name, animate);
    },
    /** Re-measure after the page changed what the summary holds. */
    refresh() {
      if (!active() || drag) return;
      node.classList.add('is-animating');
      layout();
      clearTimeout(frame);
      frame = setTimeout(() => node.classList.remove('is-animating'), 320);
    },
    /** Pixels of the page the sheet (and its bar) cover; 0 off phones. */
    visible() { return active() ? Math.max(0, barH + sheetH - y) : 0; },
    active,
    /** Call once the sheet is in the page. */
    start() { if (active()) { layout(); settle('collapsed', false); } },
    destroy() {
      alive = false;
      clearTimeout(frame);
      if (ro) ro.disconnect();
      if (q) { if (q.removeEventListener) q.removeEventListener('change', onMedia); else if (q.removeListener) q.removeListener(onMedia); }
      window.removeEventListener('resize', onResize);
      clearStyles();
    },
  };
}
