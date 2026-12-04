/* The trip page's section navigation: icon and word together on one row
 * whenever the nav's own box is wide enough for all six, icons alone (with
 * count badges) when it is not — measured live against a hidden probe of
 * the word-mode links, so dragging the split divider switches it too.
 * Phones (the 900px breakpoint in app.css) always get the icons. Every
 * link carries the full name as aria-label and title in both forms, and
 * the section under the bar is marked with aria-current by the scroll-spy. */

import { el, svgIcon, $ } from './util.js';

/* 24px line glyphs in the style of the map's basemap icon: no fill, a 1.8
   stroke in currentColor, round joins and caps. */
const ICONS = {
  // a route: two stops joined by a winding path
  itinerary: [['circle', { cx: 6, cy: 19, r: 2.5 }], ['circle', { cx: 18, cy: 5, r: 2.5 }],
    ['path', { d: 'M8.5 19H16a3.5 3.5 0 0 0 0-7H8a3.5 3.5 0 0 1 0-7h7.5' }]],
  // a lightbulb
  ideas: [['path', { d: 'M12 3a6 6 0 0 0-3.6 10.8c.7.6 1.1 1.3 1.1 2.2h5c0-.9.4-1.6 1.1-2.2A6 6 0 0 0 12 3z' }],
    ['path', { d: 'M9.5 18.5h5' }], ['path', { d: 'M10.5 21h3' }]],
  // an aeroplane seen from above, nose up
  flights: [['path', { d: 'M21 15.5v-1.8l-7.5-4.7V4a1.5 1.5 0 0 0-3 0v5L3 13.7v1.8l7.5-2.3v4.6l-2 1.5V21l3.5-1 3.5 1v-1.7l-2-1.5v-4.6z' }]],
  // a ticket with notched sides and a tear line
  reservations: [['path', { d: 'M3 7h18v3.5a1.5 1.5 0 0 0 0 3V17H3v-3.5a1.5 1.5 0 0 0 0-3z' }],
    ['path', { d: 'M15 7.5v1.5M15 11.25v1.5M15 15v1.5' }]],
  // a list with ticks
  checklist: [['path', { d: 'm3.5 7 1.8 1.8L8.5 5.5' }], ['path', { d: 'M11.5 7.2H20.5' }],
    ['path', { d: 'm3.5 15.5 1.8 1.8 3.2-3.3' }], ['path', { d: 'M11.5 15.7H20.5' }]],
  // a wallet with its clasp
  budget: [['path', { d: 'M4 8V7.5A2.5 2.5 0 0 1 6.5 5H17v3' }], ['rect', { x: 4, y: 8, width: 16, height: 11, rx: 2.5 }],
    ['path', { d: 'M20 11.5h-3.5a2 2 0 0 0 0 4H20' }]],
};

// Drawn by svgIcon (util.js) as decorative, 'aria-hidden': 'true': the link carries the name.
function icon(name) {
  return svgIcon(ICONS[name], 'sec-icon');
}

/** The sections in page order: [key, name, count or null]. The key names the
 *  icon and the target (#sec-<key>); the count is shown in brackets after
 *  the name, and as the badge on the icon. */
export function sections(t) {
  const done = t.checklist.filter((c) => c.done).length;
  return [
    ['itinerary', 'Itinerary', null],
    ['ideas', 'Ideas', String(t.ideas.length)],
    ['flights', 'Flights', String(t.flights.length)],
    ['reservations', 'Reservations & documents', null],
    ['checklist', 'Checklist', done + '/' + t.checklist.length],
    ['budget', 'Budget', null],
  ];
}

export function sectionNav(t) {
  const links = sections(t).map(([key, name, count]) => {
    const full = count == null ? name : name + ' (' + count + ')';
    return el('a', { href: '#sec-' + key, class: 'sec-link', dataset: { sec: key }, 'aria-label': full, title: full, onclick: jump },
      icon(key),
      el('span', { class: 'sec-word' }, full),
      count == null ? null : el('span', { class: 'sec-badge', 'aria-hidden': 'true' }, count));
  });
  const nav = el('nav', { class: 'section-nav', 'aria-label': 'Sections' }, links);
  // The words drop when the nav's own box is narrower than the word-mode
  // content: a hidden probe carries clones of the links at their natural
  // width, and a ResizeObserver on the nav compares the two — live while
  // the split divider drags, not just when the window resizes.
  const probe = el('div', { class: 'sec-probe', 'aria-hidden': 'true' }, links.map((a) => a.cloneNode(true)));
  nav.append(probe);
  const ro = new ResizeObserver(() => {
    if (!nav.isConnected) { ro.disconnect(); return; }
    const cs = getComputedStyle(nav);
    const room = nav.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight);
    nav.classList.toggle('icons-only', room < probe.offsetWidth);
  });
  ro.observe(nav);
  return nav;
}

// The section last jumped to: at the scroller's end it keeps the mark while it
// is in view (two short final sections cannot both reach the bar). The user's
// own scrolling lets it go.
let jumped = null;
for (const type of ['wheel', 'touchstart', 'keydown']) {
  window.addEventListener(type, () => { jumped = null; }, { passive: true, capture: true });
}

function jump(e) {
  e.preventDefault();
  const target = document.getElementById(e.currentTarget.getAttribute('href').slice(1));
  if (!target) return;
  jumped = e.currentTarget.dataset.sec;
  target.scrollIntoView({ behavior: 'smooth', block: 'start' });
  markSection($('.itinerary')); // already at the end: no scroll event follows
}

/** Mark the section under the bar: the last whose top has reached the bar's
 *  bottom edge, or, once the scroller is at its end (a short final section
 *  never reaches the bar), the section just jumped to if it is in view, else
 *  the last. Reads only: it never scrolls. */
export function markSection(pane) {
  const nav = $('.section-nav');
  if (!nav) return;
  const links = [...nav.querySelectorAll('.sec-link')];
  const secs = links.map((a) => document.getElementById('sec-' + a.dataset.sec));
  const line = nav.getBoundingClientRect().bottom + 4;
  let current = 0;
  secs.forEach((s, i) => { if (s && s.getBoundingClientRect().top <= line) current = i; });
  const paneScrolls = pane && getComputedStyle(pane).overflowY !== 'visible';
  const atEnd = paneScrolls
    ? pane.scrollTop > 0 && pane.scrollTop + pane.clientHeight >= pane.scrollHeight - 2
    : window.scrollY > 0 && window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 2;
  if (atEnd) {
    const j = links.findIndex((a) => a.dataset.sec === jumped);
    const seen = j >= 0 && secs[j] && secs[j].getBoundingClientRect().top < window.innerHeight;
    current = seen ? j : secs.length - 1;
  }
  links.forEach((a, i) => {
    if (i === current) a.setAttribute('aria-current', 'location'); else a.removeAttribute('aria-current');
  });
}
