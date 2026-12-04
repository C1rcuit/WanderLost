"""The trip view's phone fixes, round 2.

- A day's "Map" button switches the switch layout to the map pane and only
  then frames the day; the list's reading position survives the redraw that
  framing causes, so the Itinerary toggle still brings the reader back.
- Expanding or collapsing a day (its arrow, or Expand all / Collapse all)
  holds the tapped header still on screen, whatever the redraw does to the
  scroller underneath.
- The day-controls bar holds only the two fold icons; every other trip-level
  action lives in the "Trip Functions" menu beside Edit trip, wired to the
  same handlers as before.

The behaviour checks run the shipped modules under gjs against a small stub
DOM (skipped when gjs is not installed, as elsewhere in the suite); the rest
read the sources, in the style of test_layout_rules.py and test_service.py."""

import os
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATIC = os.path.join(ROOT, "wanderlost", "static")
JS = os.path.join(STATIC, "js")
GJS = shutil.which("gjs")


def read(*parts):
    with open(os.path.join(STATIC, *parts), encoding="utf-8") as f:
        return f.read()


def between(text, start, end):
    i = text.index(start)
    return text[i:text.index(end, i + len(start))]


def run_js(source):
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "check.js")
        with open(path, "w", encoding="utf-8") as f:
            f.write(source)
        return subprocess.run([GJS, "-m", path], capture_output=True, text=True, timeout=60)


# A stub DOM just big enough for layout.js and reveal.js: nodes laid out at
# fixed document positions, a page (or pane) scroll offset, a fixed top bar,
# and a queue standing in for requestAnimationFrame.
STUB_DOM = r"""
let page = 0;                       // window scroll offset
const frames = [];
const flush = () => { while (frames.length) frames.shift()(); };
const byId = new Map();
const classes = (list) => Object.assign([...list], { contains(c) { return this.includes(c); }, toggle() {}, add() {}, remove() {} });
class Box {
  constructor(cls, { id = '', top = 0, h = 40, parent = null, fixed = false } = {}) {
    this.classList = classes(cls.split(' '));
    this.id = id; this.docTop = top; this.h = h; this.fixed = fixed;
    this.children = []; this.parentElement = parent; this.isConnected = true;
    this.scrollTop = 0; this.style = { setProperty() {} };
    if (parent) parent.children.push(this);
    if (id) byId.set(id, this);
  }
  get offsetHeight() { return this.isConnected ? this.h : 0; }
  get offsetWidth() { return 390; }
  getBoundingClientRect() {
    const top = this.fixed ? this.docTop : this.docTop - page - (this.inPane ? this.inPane.scrollTop : 0);
    return { top, bottom: top + this.h, left: 0, right: 390, width: 390, height: this.h };
  }
  scrollBy(o) { this.scrollTop += o.top; }
  all() { return this.children.flatMap((c) => [c, ...c.all()]); }
  querySelectorAll(sel) {
    const want = sel.split(',').map((s) => s.trim().slice(1));
    return this.all().filter((n) => n.isConnected && want.some((w) => n.classList.contains(w)));
  }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  detach() { this.isConnected = false; if (this.id && byId.get(this.id) === this) byId.delete(this.id); this.children.forEach((c) => c.detach()); }
}
const topbar = new Box('topbar', { top: 0, h: 56, fixed: true });
const layout = new Box('trip-layout');
const it = new Box('itinerary', { top: 56, h: 5000 });
let overflowY = 'visible';          // the page scrolls (phones); 'auto': the pane does
const doc = {
  querySelector(sel) {
    if (sel === '.topbar') return topbar;
    if (sel === '.trip-layout') return layout;
    if (sel === '.itinerary') return it;
    return it.querySelector(sel);
  },
  querySelectorAll(sel) { return sel.startsWith('.') && !sel.includes(' ') ? it.querySelectorAll(sel) : []; },
  getElementById(id) { return byId.get(id) || null; },
  documentElement: { clientHeight: 844 },
};
globalThis.document = doc;
window.innerHeight = 844;
window.matchMedia = (q) => ({ matches: q.includes('max-width: 900px'), addEventListener() {} });
window.scrollBy = (a, b) => { page = Math.max(0, page + (typeof a === 'object' ? a.top : b)); };
window.scrollTo = (x, y) => { page = Math.max(0, y); };
window.getComputedStyle = (n) => ({ overflowY: n === it ? overflowY : 'visible', position: 'static', top: 'auto' });
window.requestAnimationFrame = (fn) => { frames.push(fn); return frames.length; };
const store = new Map();
window.localStorage = { getItem: (k) => (store.has(k) ? store.get(k) : null), setItem: (k, v) => store.set(k, String(v)) };
"""


@unittest.skipUnless(GJS, "gjs (a JavaScript runtime) is not installed")
class HoldPositionTests(unittest.TestCase):
    """reveal.js holdPosition(): the day header's viewport position before
    and after a toggle, with the redraw doing the things browsers can do to
    the scroller underneath."""

    def test_header_stays_put(self):
        r = run_js(STUB_DOM + """
const { holdPosition } = await import('file://%s/reveal.js');
const out = [];
// 1. Phone: the page scrolls. The header sits 400px down the screen.
let head = new Box('day-head', { top: 1000, parent: it });
page = 600;
const find = () => head;
let before = head.getBoundingClientRect().top;
// The redraw replaces the header and the scroll position is lost (reset to the top).
holdPosition(find, () => { head.detach(); head = new Box('day-head', { top: 1000, parent: it }); page = 0; });
out.push([before, head.getBoundingClientRect().top, page]);
// 2. The redraw moves the header down 250px (content above it grew), and a
//    late image moves it 30px more before the next frame: both are undone.
before = head.getBoundingClientRect().top;
holdPosition(find, () => { head.detach(); head = new Box('day-head', { top: 1250, parent: it }); });
const mid = head.getBoundingClientRect().top;
head.docTop += 30;
flush();
out.push([before, mid, head.getBoundingClientRect().top]);
// 3. Wide screen: the pane scrolls itself; the page is left alone.
overflowY = 'auto'; page = 0; it.scrollTop = 300;
head.inPane = it;
before = head.getBoundingClientRect().top;
holdPosition(find, () => { head.detach(); head = new Box('day-head', { top: 1400, parent: it }); head.inPane = it; it.scrollTop = 0; });
flush();
out.push([before, head.getBoundingClientRect().top, page, it.scrollTop]);
// 4. Nothing to hold: the change still runs, nothing scrolls.
let ran = false;
const moved = holdPosition(() => null, () => { ran = true; });
out.push([ran, moved, page, it.scrollTop]);
print(JSON.stringify(out));
""" % JS)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "[[400,400,600],[400,400,400],[980,980,0,420],[true,0,0,420]]")


@unittest.skipUnless(GJS, "gjs (a JavaScript runtime) is not installed")
class ReadingAnchorTests(unittest.TestCase):
    """layout.js: the switch layout's Map / Itinerary toggle brings the list
    back to the reader's place even when the list was redrawn while the map
    was up (a day's "Map" button selects the day, which redraws)."""

    def test_anchor_survives_a_redraw(self):
        r = run_js(STUB_DOM + """
const { showPane, currentPane } = await import('file://%s/layout.js');
const build = (shiftB) => {
  it.children.forEach((c) => c.detach()); it.children = [];
  new Box('trip-head', { top: 56, h: 244, parent: it });
  const a = new Box('day', { id: 'day-a', top: 300, h: 500 + shiftB, parent: it });
  new Box('day-head', { top: 300, parent: a });
  const b = new Box('day', { id: 'day-b', top: 820 + shiftB, h: 480, parent: it });
  new Box('day-head', { top: 820 + shiftB, parent: b });
  new Box('entry', { id: 'entry-x', top: 870 + shiftB, h: 80, parent: b });
};
const headB = () => byId.get('day-b').children[0];
const out = [];
// The reader has day B's header 400px down the screen, then taps its Map button.
build(0);
page = 420;
const before = headB().getBoundingClientRect().top;
out.push(showPane('map'), currentPane(), page);
build(100);                      // the redraw: new nodes, day A 100px taller
out.push(showPane('list'), currentPane());
flush();
out.push(before, headB().getBoundingClientRect().top);
// An entry at the top of the reading area is found again by its own id.
page = 870 + 100 - 56 - 10;      // entry-x's top 10px above the top bar's edge
const entryBefore = byId.get('entry-x').getBoundingClientRect().top;
showPane('map'); build(160); showPane('list'); flush();
out.push(entryBefore, byId.get('entry-x').getBoundingClientRect().top);
print(JSON.stringify(out));
""" % JS)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), '[true,"map",0,true,"list",400,400,66,66]')


class DayMapActionTests(unittest.TestCase):
    """A day's "Map" mirrors "Show in list": switch first, then act."""

    def setUp(self):
        self.mapjs = read("js", "map.js")
        self.trip = read("js", "trip.js")

    def test_switch_then_frame(self):
        body = between(self.mapjs, "export function showDayOnMap(", "\n}\n")
        order = [body.index(s) for s in ("showPane('map')", "selectDay(id)", "!mapInView()")]
        self.assertEqual(order, sorted(order))
        # Split: the map is scrolled to only when it is not already on screen.
        self.assertRegex(body, r"if \(narrow\.matches && !switched && !\$\('\.trip-layout\.pane-map\.mode-switch'\) && !mapInView\(\)\)")
        self.assertNotIn("showPane('list'", body)
        # The framing itself is the established one (fit the day, dotted line).
        sel = between(self.mapjs, "export function selectDay(", "\n}\n")
        self.assertIn("frameMap();", sel)
        self.assertIn("dashArray: '2 8'", self.mapjs)

    def test_day_button_uses_it(self):
        node = between(self.trip, "function dayNode(", "\nfunction sunNode(")
        self.assertIn("dayAct('Map', MAP_GLYPH, () => showDayOnMap(d.id), 'Show day on map')", node)
        self.assertNotIn("dayAct('Map', MAP_GLYPH, () => selectDay(", node)
        # Tapping the header itself keeps its old, in-place behaviour.
        self.assertIn("if (!e.target.closest('button')) selectDay(d.id);", node)

    def test_toggle_keeps_its_own_restore(self):
        layout = read("js", "layout.js")
        show = layout[layout.index("export function showPane("):]
        self.assertRegex(show, r"if \(keepPlace\) \{\s*restoreAnchor\(a\);\s*requestAnimationFrame\(\(\) => restoreAnchor\(a\)\);\s*\}")
        self.assertIn("const node = anchorNode(a);", between(layout, "function restoreAnchor(", "\n}\n"))


class HoldPlaceWiringTests(unittest.TestCase):
    def setUp(self):
        self.trip = read("js", "trip.js")

    def test_day_arrow_and_fold_all_hold_their_place(self):
        node = between(self.trip, "function dayNode(", "\nfunction sunNode(")
        self.assertIn("onclick: (ev) => toggleDay(d.id, ev)", node)
        toggle = between(self.trip, "function toggleDay(", "\n}\n")
        self.assertIn("holdPosition(head, () => {", toggle)
        self.assertIn("rerender();", toggle)
        fold = between(self.trip, "function foldAll(", "\n}\n")
        self.assertIn("holdPosition(() => $('#sec-itinerary > .block-head'), () => {", fold)
        # Focus goes back to the new copy of the control without scrolling.
        self.assertIn("n.focus({ preventScroll: true })", between(self.trip, "function keepFocus(", "\n}\n"))

    def test_redraw_keeps_the_page_scroller(self):
        render = between(self.trip, "function renderTrip(", "\n}\n")
        order = [render.index(s) for s in ("const pageY = window.scrollY;", "fill(pane,",
                                           "if (window.scrollY !== pageY) window.scrollTo(0, pageY);")]
        self.assertEqual(order, sorted(order))


class DaySunNoteTests(unittest.TestCase):
    """Sunrise/sunset left the day header (2026-12-03) for a small note at the
    foot of the day's body, after its entries, folding with them."""

    def setUp(self):
        self.trip = read("js", "trip.js")
        self.css = read("app.css")
        self.node = between(self.trip, "function dayNode(", "\nfunction sunNode(")

    def test_header_has_no_sun_times(self):
        head = between(self.node, "const head = el('div', { class: 'day-head'", "head.querySelector('.day-badge')")
        for s in ("sunNode", "sunLabel", "day-sun", "sunrise", "sunset"):
            self.assertNotIn(s, head)

    def test_note_is_the_last_thing_in_the_day_body(self):
        body = between(self.node, "if (!collapsed) {", "node.append(body);")
        order = [body.index(s) for s in ("const body = el('div', { class: 'day-body' });",
                                         "btn('+ Add entry', () => addEntry(d.id), 'small')",
                                         "const sun = sunNode(d);",
                                         "if (sun) body.append(sun);")]
        self.assertEqual(order, sorted(order))
        # Only the body carries it: a collapsed day has no body and so no note.
        self.assertEqual(self.node.count("sunNode(d)"), 1)
        self.assertNotIn("sunNode(d)", self.node[:self.node.index("if (!collapsed) {")])

    def test_note_uses_the_same_values_and_is_absent_without_them(self):
        fn = between(self.trip, "\nfunction sunNode(", "\n}\n")
        self.assertIn("const sun = sunLabel(d.date, d.entries.find(hasCoords));", fn)
        self.assertIn("return sun ? el('p', { class: 'day-sun muted', title: sun.title }, sun.text) : null;", fn)

    @unittest.skipUnless(GJS, "gjs not installed")
    def test_note_present_only_with_a_basis(self):
        """sunLabel (what the note renders) gives text for a dated day with a
        pin, and null without a pin or without a usable date: no note."""
        r = run_js("""
import { sunLabel } from 'file://%s/sun.js';
const pin = { title: 'Harbour', lat: 51.5074, lng: -0.1278, country_code: 'GB' };
const ok = sunLabel('2026-06-21', pin);
if (!ok || !/^\u2600 \\d\\d:\\d\\d \u2013 \\d\\d:\\d\\d$/.test(ok.text)) throw new Error('text ' + JSON.stringify(ok));
if (!/^Sunrise \\d\\d:\\d\\d, sunset \\d\\d:\\d\\d at Harbour/.test(ok.title)) throw new Error('title ' + ok.title);
for (const [d, e, why] of [['2026-06-21', undefined, 'no pin'], ['', pin, 'no date'], [null, pin, 'null date'], ['2026-02-30x', pin, 'bad date']])
  if (sunLabel(d, e) !== null) throw new Error(why);
print('ALL OK');
""" % JS)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("ALL OK", r.stdout)

    def test_note_is_caption_sized(self):
        rule = re.search(r"\n\.day-sun \{([^}]*)\}", self.css).group(1)
        size = float(re.search(r"font-size: ([0-9.]+)rem", rule).group(1))
        self.assertLess(size, 0.86)          # below .small, the app's secondary text
        self.assertNotIn("margin-left", rule)  # no longer an inline header label
        self.assertIn("margin: 6px 0 0", rule)


class TripFunctionsTests(unittest.TestCase):
    def setUp(self):
        self.trip = read("js", "trip.js")
        self.css = read("app.css")

    def test_bar_holds_only_the_two_fold_icons(self):
        sec = between(self.trip, "function itinerarySection(", "\n}\n")
        head = between(sec, "el('div', { class: 'block-head' }", "const daysBox")
        self.assertEqual(re.findall(r"\b(?:btn|foldButton|el)\(", head).count("btn("), 0)
        self.assertEqual(re.findall(r"foldButton\('(\w+)', '([^']+)'\)", head),
                         [("collapse", "Collapse all"), ("expand", "Expand all")])
        for gone in ("Fetch photos", "Shift dates", "syncPhotos", "shiftDatesDialog"):
            self.assertNotIn(gone, sec)
        fb = between(self.trip, "function foldButton(", "\n}\n")
        self.assertIn("'aria-label': label, title: label", fb)
        self.assertIn("svgIcon(FOLD_ICONS[kind]", fb)
        self.assertNotRegex(fb, r"\}, label\)|, label\)\s*;")  # icon only: no visible text
        icons = between(self.trip, "const FOLD_ICONS = {", "};")
        self.assertIn("collapse:", icons)
        self.assertIn("expand:", icons)
        self.assertIn("'aria-hidden': 'true'", read("js", "util.js")[read("js", "util.js").index("export function svgIcon("):])
        self.assertIn("flex-wrap: nowrap", re.search(r"\.fold-bar \{([^}]*)\}", self.css).group(1))

    def test_header_keeps_edit_trip_and_the_menu_button_only(self):
        head = between(self.trip, "function tripHeader(", "\n}\n")
        actions = between(head, "el('div', { class: 'hero-actions' }", "\n")
        self.assertEqual(actions.count("btn("), 1)
        self.assertIn("tripMenuButton(), btn('Edit trip', editTrip, 'small glass')", actions)
        for gone in ("Replace cover", "Remove cover", "exportLink", "calendarLink", "pickFiles"):
            self.assertNotIn(gone, head)
        self.assertIn("flex-wrap: nowrap", re.search(r"\.hero-actions \{([^}]*)\}", self.css).group(1))

    def test_menu_holds_the_moved_actions_with_their_handlers(self):
        menu = between(self.trip, "function tripFunctions(", "\n}\n")
        wired = ["btn('Fetch photos', syncPhotos,", "btn('Shift dates…', shiftDatesDialog,",
                 "btn(t.cover ? 'Replace cover' : 'Add cover', pickCover)", "btn('Remove cover', removeCover)",
                 "exportLink(slug,", "calendarLink(slug,"]
        order = [menu.index(s) for s in wired]
        self.assertEqual(order, sorted(order))
        self.assertNotIn("Edit trip", menu)
        # The handlers are the ones the cover band ran, unchanged.
        self.assertIn("const files = await pickFiles(ACCEPT_IMG);\n  if (files.length) await upload('cover', 'trip', files.slice(0, 1));",
                      between(self.trip, "async function pickCover(", "\n}\n"))
        self.assertIn("if (confirm('Remove the cover image? The file is deleted.')) await write('PATCH', '', { cover: null });",
                      between(self.trip, "async function removeCover(", "\n}\n"))
        # The shared links: same routes as before.
        transfer = read("js", "transfer.js")
        self.assertIn("'/export', download: ''", transfer)
        self.assertIn("'/calendar.ics', download: ''", transfer)

    def test_menu_is_an_accessible_popup(self):
        b = between(self.trip, "function tripMenuButton(", "\n}\n")
        for attr in ("'aria-haspopup': 'menu'", "'aria-expanded': 'false'", "'aria-controls': 'trip-menu'", "'Trip Functions'"):
            self.assertIn(attr, b)
        m = between(self.trip, "function toggleTripMenu(", "\nfunction editTrip(")
        self.assertIn("role: 'menu'", m)
        self.assertIn("item.setAttribute('role', 'menuitem');", m)
        self.assertIn("button.setAttribute('aria-expanded', 'true');", m)
        self.assertIn("button.setAttribute('aria-expanded', 'false');", m)
        self.assertIn("document.addEventListener('pointerdown', onDoc, true);", m)   # outside tap
        self.assertIn("if (e.key === 'Escape') { e.preventDefault(); closeTripMenu(true); }", m)
        for key in ("ArrowDown", "ArrowUp", "Home", "End", "Tab"):
            self.assertIn("'%s'" % key, m)
        # An item closes the menu before its own handler runs.
        self.assertIn("item.addEventListener('click', () => closeTripMenu(true), { capture: true });", m)
        self.assertNotRegex(self.trip, r"\.innerHTML|insertAdjacentHTML")


if __name__ == "__main__":
    unittest.main()
