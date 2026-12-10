/* Pure logic for the phone bottom sheet (sheet.js): where it may rest, which
 * rest a release lands on, and how far it gives past its ends. No DOM —
 * tested under gjs (tests/test_sheet.py).
 *
 * Positions are the sheet's downward offset in pixels from fully open
 * (0 = full; larger = lower, less of the sheet showing). */

/** The smallest step between the collapsed summary and the grip-only rest. */
export const MIN_GAP = 24;

/** The rests for a sheet `sheetH` tall in a page `pageH` tall, whose
 *  collapsed state shows `peekH`: { full, mid, collapsed }, mid null when it
 *  would sit too close to either end to be worth a stop. With `minH` (a
 *  sheet that may go all the way down, showing only its grip, `minH`
 *  tall) there is a fourth rest below collapsed: { ..., min }, null when
 *  the summary is already about that small. */
export function snapPoints(sheetH, peekH, pageH, minH) {
  const collapsed = Math.max(0, Math.round(sheetH - peekH));
  const mid = Math.round(sheetH - pageH * 0.5);
  const gap = 80;
  const out = { full: 0, mid: mid > gap && mid < collapsed - gap ? mid : null, collapsed };
  if (minH != null) {
    const min = Math.max(0, Math.round(sheetH - minH));
    out.min = min > collapsed + MIN_GAP ? min : null;
  }
  return out;
}

/** The ordered offsets of those rests (full first, min last). */
export const restList = (s) => [s.full, s.mid, s.collapsed, s.min].filter((v) => v != null);

/** The name of the rest at this offset. */
export function restName(s, y) {
  if (y === s.full) return 'full';
  if (s.mid != null && y === s.mid) return 'mid';
  if (s.min != null && y === s.min) return 'min';
  return 'collapsed';
}

/** Where a release at offset `y` moving at `v` px/ms (positive = down) comes
 *  to rest: a flick goes on to the next rest in its direction, a slow
 *  release goes to the nearest. */
export function pickSnap(s, y, v) {
  const rests = restList(s);
  const FLICK = 0.45; // px/ms
  if (Math.abs(v || 0) >= FLICK) {
    if (v > 0) return rests.find((r) => r > y + 4) ?? rests[rests.length - 1];
    return [...rests].reverse().find((r) => r < y - 4) ?? rests[0];
  }
  return rests.reduce((best, r) => (Math.abs(r - y) < Math.abs(best - y) ? r : best), rests[0]);
}

/** A drag past either end gives a little (a third of the overshoot). */
export function rubber(y, min, max) {
  if (y < min) return min - (min - y) / 3;
  if (y > max) return max + (y - max) / 3;
  return y;
}

/** Velocity (px/ms) over the recent [y, t] samples (the last 100 ms). */
export function velocity(samples) {
  if (samples.length < 2) return 0;
  const last = samples[samples.length - 1];
  let first = samples[0];
  for (const s of samples) if (last[1] - s[1] <= 100) { first = s; break; }
  const dt = last[1] - first[1];
  return dt > 0 ? (last[0] - first[0]) / dt : 0;
}

/** Who takes a drag, decided on its first move (iOS lets a page stop the
 *  native scroll only from the very first touchmove). dx, dy: that move;
 *  inScroll: it began on the scrolling content; atFull: the sheet is fully
 *  open (the only rest where the content scrolls); scrollTop/scrollMax:
 *  the content's scroll position and limit.
 *  'scroll' — let the content scroll; 'sheet' — move the sheet;
 *  'none' — sideways (a wide table), leave it to the browser. */
export function dragOwner({ dx, dy, inScroll, atFull, scrollTop, scrollMax }) {
  if (Math.abs(dx) > Math.abs(dy)) return 'none';
  if (!inScroll || !atFull || scrollMax <= 0) return 'sheet';
  if (dy > 0 && scrollTop <= 0) return 'sheet';          // pulling down at the top edge
  return 'scroll';
}
