/* Presence and live-update logic, free of DOM and network so it can be
 * tested on its own (see live.js for the page side): the focus string a
 * heartbeat sends, its wording in a tooltip, initials and colours for the
 * avatars, and the text of the "changed elsewhere" marker. */

export const HEARTBEAT_MS = 15000;   // the server keeps a lease 45 s (3 heartbeats)
export const MARK_MS = 12000;        // how long a "changed" marker stays
export const TRIP_KEY = '_trip';     // the record key of a trip-level change (record_id null)

// The section names of sections.js, for the focus wording.
const SECTION_NAMES = {
  itinerary: 'Itinerary', ideas: 'Ideas', flights: 'Flights',
  reservations: 'Reservations & documents', checklist: 'Checklist', budget: 'Budget',
};

/** The focus a heartbeat reports, from the scroll-spy's marks: the section
 *  under the bar (`sec`) and, in the itinerary, the day under the day
 *  selector (`dayId`; a one-day trip has no selector, so its day counts). */
export function focusFrom(sec, dayId, days) {
  if (sec === 'itinerary' || (!sec && dayId)) {
    const list = days || [];
    const id = dayId && list.some((d) => d.id === dayId) ? dayId : (list.length === 1 ? list[0].id : null);
    if (id) return 'day:' + id;
  }
  return sec && SECTION_NAMES[sec] ? 'section:' + sec : '';
}

/** A focus in words: "viewing Day 3 — Rome", "in Budget", "viewing this trip". */
export function focusWords(focus, trip) {
  const m = /^(day|section):(.+)$/.exec(focus || '');
  if (m && m[1] === 'day') {
    const days = (trip && trip.days) || [];
    const i = days.findIndex((d) => d.id === m[2]);
    if (i < 0) return 'viewing the itinerary';
    const title = (days[i].title || '').trim();
    return 'viewing Day ' + (i + 1) + (title ? ' — ' + title : '');
  }
  if (m && SECTION_NAMES[m[2]]) return 'in ' + SECTION_NAMES[m[2]];
  return 'viewing this trip';
}

/** Up to two initials: "Grace Example" → "GE", "ada" → "AD", "" → "?". */
export function initials(name) {
  const words = String(name || '').trim().split(/[\s._-]+/).filter(Boolean);
  if (!words.length) return '?';
  const chars = (s) => [...s];
  if (words.length === 1) return chars(words[0]).slice(0, 2).join('').toUpperCase();
  return (chars(words[0])[0] + chars(words[words.length - 1])[0]).toUpperCase();
}

/** A stable colour from `palette` for a user id (the same person keeps one
 *  colour on every screen and every visit). */
export function avatarColor(id, palette) {
  let h = 0;
  for (const ch of String(id || '')) h = (h * 31 + ch.codePointAt(0)) >>> 0;
  return palette[h % palette.length];
}

/** How long ago an ISO timestamp was, in a few words. */
export function ago(ts, now) {
  const t = Date.parse(ts || '');
  const s = isNaN(t) ? 0 : Math.max(0, Math.round((now - t) / 1000));
  if (s < 60) return 'just now';
  const min = Math.round(s / 60);
  if (min < 60) return min + ' min ago';
  return Math.round(min / 60) + ' h ago';
}

/** The marker on a record changed elsewhere: "Grace changed this · just now"
 *  ("You …" for the same account in another tab or device). */
export function markerText(change, meId, now) {
  const who = change.user_id && change.user_id === meId ? 'You' : (change.display_name || 'Someone');
  const what = change.kind === 'create' ? 'added this' : 'changed this';
  return who + ' ' + what + ' · ' + ago(change.ts, now);
}

/** The notice in an open editor whose record changed elsewhere. */
export function editorNotice(change, meId, now) {
  const who = change.user_id && change.user_id === meId ? 'You (in another tab)' : (change.display_name || 'Someone');
  if (change.kind === 'delete') return who + ' deleted this ' + ago(change.ts, now) + '. Saving will fail; close the form to see the trip as it is now.';
  // U3: the server merges a stale save field by field, and asks (the
  // conflict dialog) only where both changed the same field.
  return who + ' changed this elsewhere ' + ago(change.ts, now) + '. If you save, changes to different fields are combined; ' +
    'where you both changed the same thing, you choose which to keep.';
}

/** The tooltip for one viewer. */
export function viewerTitle(v, meId, trip) {
  return (v.display_name || 'Someone') + (v.user_id === meId ? ' (you)' : '') + ' — ' + focusWords(v.focus, trip);
}

/** Do two viewer lists show the same thing (who, and where)? */
export function sameViewers(a, b) {
  const key = (l) => JSON.stringify((l || []).map((v) => [v.user_id, v.display_name, v.focus]));
  return key(a) === key(b);
}
