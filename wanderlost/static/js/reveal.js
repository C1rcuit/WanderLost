/* Bring an itinerary entry into view ("Show in list" on a map pin).
 *
 * The itinerary's visible region is not the viewport: on phones the page
 * itself scrolls under a sticky top bar, the sticky map (split layout), the
 * sticky section tabs and the sticky day selector, and in the switch layout
 * a floating Map / Itinerary toggle covers the bottom. On wide screens the
 * itinerary scrolls inside its own pane, with the tabs and day selector
 * sticky at its top. So the region is measured from the layout:
 *
 *   - the scroller is .itinerary when it scrolls itself, else the page;
 *   - its top is pushed down by every sticky bar that will be stuck while
 *     the entry is in view: the bar is displayed, belongs to that scroller
 *     (the top bar and map never cover the desktop pane), and its parent
 *     holds the entry (a sticky bar lets go at the end of its parent). The
 *     stuck position comes from its CSS `top`, not from where it is now, so
 *     the measure is right before the scroll, when the bars may not be stuck;
 *   - its bottom is raised to the top of a fixed bottom toggle.
 *
 * revealDelta() is the pure part (tested under gjs): how far to scroll so
 * the entry sits centred in the region, or, if it is taller than the region,
 * with its top a margin below the region's top. */

export const REVEAL_MARGIN = 12;
const STICKY_BARS = ['.topbar', '.map-pane', '.section-nav', '.day-strip'];

/** Pixels to scroll (positive: content moves up) so `rect` ({top, bottom},
 *  viewport px) sits inside `region` ({top, bottom}) with `margin` to spare. */
export function revealDelta(rect, region, margin = REVEAL_MARGIN) {
  const room = region.bottom - region.top - 2 * margin;
  const h = rect.bottom - rect.top;
  if (room <= 0 || h > room) return rect.top - (region.top + margin);
  return (rect.top + rect.bottom) / 2 - (region.top + region.bottom) / 2;
}

/** Hold a node still on screen across a redraw: run `change` (which may
 *  replace the node), then scroll the list's scroller by however far the
 *  node (found again by `find`) has moved, so it is back where it was;
 *  once now and once more a frame later, after images and sticky bars have
 *  settled. The content below it may move; the viewport does not. Used by a
 *  day's expand/collapse arrow and by Expand all / Collapse all. Returns
 *  the movement corrected now (0 when nothing moved or there was nothing
 *  to hold). */
export function holdPosition(find, change) {
  const node = find();
  const was = node && node.isConnected && node.offsetHeight ? node.getBoundingClientRect().top : null;
  change();
  if (was == null) return 0;
  const fix = () => {
    const now = find();
    if (!now || !now.isConnected || !now.offsetHeight) return 0;
    const delta = now.getBoundingClientRect().top - was;
    return scrollByDelta(scroller(document.querySelector('.itinerary')), delta, 'auto') ? delta : 0;
  };
  const moved = fix();
  requestAnimationFrame(fix);
  return moved;
}

/** Is `rect` wholly inside `region` (to the pixel)? */
export function insideRegion(rect, region) {
  return rect.top >= region.top - 0.5 && rect.bottom <= region.bottom + 0.5;
}

/** The scroller that moves the itinerary: the pane itself, or the page. */
function scroller(it) {
  return it && /(auto|scroll)/.test(getComputedStyle(it).overflowY) ? it : null;
}

/** The itinerary's visible region, for an entry `node`, in viewport px. */
export function listRegion(node) {
  const it = document.querySelector('.itinerary');
  const pane = scroller(it);
  let portTop = 0;
  let top = 0;
  let bottom = document.documentElement.clientHeight || window.innerHeight;
  if (pane) {
    const r = pane.getBoundingClientRect();
    portTop = r.top + pane.clientTop;
    top = portTop;
    bottom = portTop + pane.clientHeight;
  }
  for (const sel of STICKY_BARS) {
    for (const bar of document.querySelectorAll(sel)) {
      if (!bar.offsetHeight || (pane && !pane.contains(bar))) continue;
      const cs = getComputedStyle(bar);
      if (cs.position !== 'sticky' || !bar.parentElement || !bar.parentElement.contains(node)) continue;
      const stuckTop = parseFloat(cs.top);
      if (!Number.isFinite(stuckTop)) continue;
      top = Math.max(top, portTop + stuckTop + bar.offsetHeight);
    }
  }
  if (!pane) {
    const toggle = document.querySelector('.pane-toggle');
    if (toggle && toggle.offsetHeight && getComputedStyle(toggle).position === 'fixed') {
      bottom = Math.min(bottom, toggle.getBoundingClientRect().top);
    }
  }
  return { top, bottom, pane };
}

const reducedMotion = () => window.matchMedia('(prefers-reduced-motion: reduce)').matches;

/** Call `fn` once the browser has laid out and painted the current changes
 *  (a pane switch, a re-render): two animation frames. */
export function afterLayout(fn) {
  requestAnimationFrame(() => requestAnimationFrame(fn));
}

function scrollByDelta(pane, delta, behavior) {
  if (Math.abs(delta) < 1) return false;
  (pane || window).scrollBy({ top: delta, behavior });
  return true;
}

/** When a scroll on `target` has finished: 'scrollend' where supported,
 *  else (or if it never fires) a timeout. Calls `fn` once. */
function whenScrolled(target, fn) {
  let done = false;
  const finish = () => { if (done) return; done = true; target.removeEventListener('scrollend', finish); clearTimeout(t); fn(); };
  target.addEventListener('scrollend', finish);
  const t = setTimeout(finish, 900);
}

/** Pulse a list node (the .flash animation); nothing under reduced motion. */
export function flash(node) {
  if (reducedMotion()) return;
  node.classList.remove('flash');
  void node.offsetWidth; // restart the animation
  node.classList.add('flash');
  node.addEventListener('animationend', () => node.classList.remove('flash'), { once: true });
}

/** Scroll the itinerary so `node` sits fully inside its visible region,
 *  then pulse it. A second, instant pass after the scroll settles corrects
 *  for anything that moved meanwhile (images loading, a bar resizing). */
export function revealInList(node) {
  if (!node || !node.isConnected || !node.offsetHeight) return;
  const behavior = reducedMotion() ? 'auto' : 'smooth';
  const first = listRegion(node);
  const moved = scrollByDelta(first.pane, revealDelta(node.getBoundingClientRect(), first), behavior);
  const settle = () => {
    if (!node.isConnected) return;
    const region = listRegion(node);
    const rect = node.getBoundingClientRect();
    if (!insideRegion(rect, region)) scrollByDelta(region.pane, revealDelta(rect, region), 'auto');
    flash(node);
  };
  if (moved && behavior === 'smooth') whenScrolled(first.pane || window, settle);
  else settle();
}
