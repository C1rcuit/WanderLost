"""Deployment files and the front end's pure viewport rule.

- wanderlost.service exists, parses as INI, and runs the server as a user
  service that restarts on failure.
- The JavaScript modules link (every import names a real export) and the
  map sidebar's viewport filter behaves, checked with gjs when it is
  installed (skipped otherwise: the app itself needs no JS runtime).
- Pin colours follow the owner's rule: a pin is its DAY's colour, an idea
  is neutral grey, and the category never colours a pin."""

import configparser
import json
import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JS = os.path.join(ROOT, "wanderlost", "static", "js")


class ServiceUnitTests(unittest.TestCase):
    def unit(self):
        # systemd allows repeated keys (Environment=) and uses % specifiers.
        cp = configparser.ConfigParser(strict=False, interpolation=None)
        cp.optionxform = str
        with open(os.path.join(ROOT, "wanderlost.service"), encoding="utf-8") as f:
            cp.read_file(f)
        return cp

    def test_unit_parses_and_has_the_essentials(self):
        cp = self.unit()
        self.assertEqual(set(cp.sections()), {"Unit", "Service", "Install"})
        svc = cp["Service"]
        self.assertIn("-m wanderlost", svc["ExecStart"])
        self.assertTrue(svc["ExecStart"].startswith("/"), "ExecStart needs an absolute path")
        self.assertEqual(svc["Restart"], "on-failure")
        self.assertTrue(svc["WorkingDirectory"])
        self.assertEqual(cp["Install"]["WantedBy"], "default.target")  # a user service

    def test_data_dir_is_set(self):
        with open(os.path.join(ROOT, "wanderlost.service"), encoding="utf-8") as f:
            text = f.read()
        self.assertRegex(text, r"(?m)^Environment=DATA_DIR=\S+")
        self.assertNotRegex(text, r"(?m)^Environment=WANDERLOST_(PASSWORD|IMMICH_API_KEY|API_TOKEN)=",
                            "secrets belong in the EnvironmentFile")


GJS = shutil.which("gjs")


@unittest.skipUnless(GJS, "gjs (a JavaScript runtime) is not installed")
class FrontEndTests(unittest.TestCase):
    def run_js(self, source):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "check.js")
            with open(path, "w", encoding="utf-8") as f:
                f.write(source)
            r = subprocess.run([GJS, "-m", path], capture_output=True, text=True, timeout=60)
        return r

    def test_modules_link(self):
        """Parsing and linking every module catches syntax errors and
        imports of names that are not exported. (Running them needs a
        browser: a ReferenceError for `document` is expected and fine.)"""
        for name in sorted(os.listdir(JS)):
            if not name.endswith(".js") or name == "boot.js":
                continue
            r = self.run_js("import 'file://%s';\n" % os.path.join(JS, name))
            for bad in ("SyntaxError", "ImportError", "ambiguous indirect export", "not provide"):
                self.assertNotIn(bad, r.stderr, name + ":\n" + r.stderr)

    def test_points_in_view(self):
        r = self.run_js("""
import { pointsInView, lngInside } from 'file://%s/viewport.js';
const trip = { days: [
  { id: 'd1', entries: [ { id: 'a', title: 'A', lat: 10, lng: 10 }, { id: 'b', title: 'B', lat: null, lng: null },
                         { id: 'c', title: 'C', lat: 11, lng: 11, category: 'food' } ] },
  { id: 'd2', entries: [ { id: 'd', title: 'D', lat: 50, lng: 50 }, { id: 'e', title: 'E', lat: 10.5, lng: 10.5 } ] } ],
  ideas: [ { id: 'i', title: 'I', lat: 10.2, lng: 10.2 }, { id: 'j', title: 'J', lat: 80, lng: 0 } ] };
const b = { south: 9, west: 9, north: 12, east: 12 };
print(JSON.stringify(pointsInView(trip, b).map((p) => [p.id, p.label, p.idea ? 'idea' : p.di])));
print(JSON.stringify(pointsInView(trip, b, (e) => e.category !== 'food').map((p) => p.id)));
print(JSON.stringify(pointsInView(trip, { south: 80, west: 0, north: 81, east: 1 }).map((p) => p.id)));
print(JSON.stringify(pointsInView({ days: [], ideas: [] }, b)));
print([lngInside(-175, 170, 190), lngInside(0, 170, 190), lngInside(5, -10, 10), lngInside(-11, -10, 10),
       lngInside(123, -400, 400), lngInside(10, 350, 370)].join(','));
""" % JS)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.splitlines(), [
            # travel order; pin numbers are the position in the day (B, unmapped, still counts)
            '[["a","1",0],["c","3",0],["e","2",1],["i","★","idea"]]',
            '["a","e","i"]',                  # filtered-out points are not "in view"
            '["j"]',                          # an Ideas pin alone in view
            '[]',                             # nothing in view: an empty list (the sidebar shows its empty state)
            'true,false,true,false,true,true',  # antimeridian, world-wide and wrapped views
        ])

    def test_reveal_delta(self):
        """"Show in list" scroll maths: centre the entry in the itinerary's
        visible region (below the sticky bars and map), or, when it is too
        tall for the region, put its top a margin below the region's top."""
        r = self.run_js("""
import { revealDelta, insideRegion, REVEAL_MARGIN } from 'file://%s/reveal.js';
const region = { top: 503, bottom: 844 };              // split layout, 390x844 phone
const apply = (rect, d) => ({ top: rect.top - d, bottom: rect.bottom - d });
const out = [];
for (const rect of [{ top: 339, bottom: 506 },          // centred on the screen = behind the map (the bug)
                    { top: 6007, bottom: 6173 },        // far below
                    { top: -2000, bottom: -1850 },      // far above
                    { top: 600, bottom: 1100 }]) {      // taller than the region
  const d = revealDelta(rect, region);
  const after = apply(rect, d);
  out.push([d, after.top, after.bottom, insideRegion(after, region)]);
}
print(JSON.stringify(out));
print(REVEAL_MARGIN, revealDelta({ top: 100, bottom: 200 }, { top: 0, bottom: 20 }),
      revealDelta({ top: 500, bottom: 520 }, { top: 0, bottom: 1000 }, 0));
print(insideRegion({ top: 502, bottom: 600 }, region), insideRegion({ top: 600, bottom: 845 }, region));
""" % JS)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.splitlines(), [
            # centred: the region's middle is 673.5; the tall one sits 12px below its top
            '[[-251,590,757,true],[5416.5,590.5,756.5,true],[-2598.5,598.5,748.5,true],[85,515,1015,false]]',
            '12 88 10',     # a region with no room: the top goes a margin below its top
            'false false',
        ])

    def test_show_in_list_scrolls_after_the_switch(self):
        """The switch layout used to restore the list's old reading position
        a frame after "Show in list" scrolled, undoing it. Now the pane is
        switched without that restore, the day opened, and only then (after
        layout) is the entry revealed; reduced motion means no smooth scroll
        and no pulse."""
        with open(os.path.join(JS, "map.js"), encoding="utf-8") as f:
            mapjs = f.read()
        with open(os.path.join(JS, "layout.js"), encoding="utf-8") as f:
            layout = f.read()
        with open(os.path.join(JS, "reveal.js"), encoding="utf-8") as f:
            reveal = f.read()
        body = mapjs[mapjs.index("function showInList("):mapjs.index("onReframe(frameMap)")]
        order = [body.index(s) for s in ("showPane('list', { keepPlace: false })", "rerender()",
                                         "afterLayout(() => revealInList(")]
        self.assertEqual(order, sorted(order))
        self.assertNotIn("scrollIntoView", body)
        show = layout[layout.index("export function showPane("):]
        self.assertRegex(show, r"if \(keepPlace\) \{\s*restoreAnchor\(a\);\s*requestAnimationFrame\(\(\) => restoreAnchor\(a\)\);\s*\}")
        flash = reveal[reveal.index("function flash("):]
        self.assertIn("if (reducedMotion()) return;", flash[:flash.index("}")])
        self.assertIn("reducedMotion() ? 'auto' : 'smooth'", reveal)
        bars = reveal[reveal.index("STICKY_BARS ="):reveal.index("];", reveal.index("STICKY_BARS ="))]
        for bar in (".topbar", ".map-pane", ".section-nav", ".day-strip"):
            self.assertIn("'%s'" % bar, bars)

    def test_points_list_open_rule(self):
        """The pins-in-view sidebar's collapse arrow: open by default, and
        only an explicit collapsed choice ('0', also what the old Phase C
        "Hide" option stored) hides it."""
        r = self.run_js("""
import { pointsListOpen } from 'file://%s/viewport.js';
print(JSON.stringify([null, undefined, '1', '0', '', 'false', 0].map((v) => pointsListOpen(v))));
""" % JS)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), '[true,true,true,false,true,true,true]')

    def test_points_list_has_one_hide_control(self):
        """One way to hide the list: the arrows. The gear menu no longer
        offers its own Show/Hide for it, and both arrows exist."""
        with open(os.path.join(JS, "trip.js")) as f:
            trip = f.read()
        with open(os.path.join(JS, "map.js")) as f:
            mapjs = f.read()
        self.assertNotIn("Pins-in-view list on the map", trip)
        self.assertIn("points-open", trip)
        self.assertIn("points-close", mapjs)

    def test_pin_colour_is_the_day_colour(self):
        """The owner's rule: a pin's colour is its DAY's colour (the day
        header's), never its category's; Ideas pins are one neutral grey."""
        r = self.run_js("""
import { pinColor, dayColor, PALETTE, IDEA_COLOR, categoryColor } from 'file://%(js)s/util.js';
import { tripPoints } from 'file://%(js)s/viewport.js';
const cats = [ { name: 'food', color: '#ff0000' }, { name: 'stop', color: '#00ff00' } ];
const trip = { days: [
  { id: 'd1', entries: [ { id: 'a', lat: 1, lng: 1, category: 'food' }, { id: 'b', lat: 2, lng: 2, category: 'stop' } ] },
  { id: 'd2', entries: [ { id: 'c', lat: 3, lng: 3, category: 'food' } ] } ],
  ideas: [ { id: 'i', lat: 4, lng: 4, category: 'food' }, { id: 'j', lat: 5, lng: 5 } ] };
const col = Object.fromEntries(tripPoints(trip).map((p) => [p.id, pinColor(p)]));
print(JSON.stringify(col));
print(JSON.stringify([dayColor(0), dayColor(1), IDEA_COLOR, categoryColor(cats, 'food')]));
print(JSON.stringify(PALETTE));
print(pinColor({ day: {}, di: PALETTE.length + 2 }) === dayColor(2));
""" % {"js": JS})
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = r.stdout.splitlines()
        col = json.loads(lines[0])
        day1, day2, idea, food = json.loads(lines[1])
        palette = json.loads(lines[2])
        # Different categories on the same day share that day's colour.
        self.assertEqual(col["a"], day1)
        self.assertEqual(col["b"], day1)
        # The same category on different days differs.
        self.assertEqual(col["c"], day2)
        self.assertNotEqual(col["a"], col["c"])
        # No pin takes its category's colour.
        self.assertNotIn(food, col.values())
        # Ideas: one neutral grey, whatever their category, unlike every day colour.
        self.assertEqual(col["i"], idea)
        self.assertEqual(col["j"], idea)
        self.assertNotIn(idea, palette)
        rgb = lambda h: [int(h[k:k + 2], 16) for k in (1, 3, 5)]
        self.assertLess(max(rgb(idea)) - min(rgb(idea)), 0x20, "the idea colour should be a muted grey")
        for c in palette:
            dist = sum((x - y) ** 2 for x, y in zip(rgb(c), rgb(idea))) ** 0.5
            self.assertGreater(dist, 60, "idea grey too close to day colour " + c)
        self.assertEqual(lines[3], "true")  # day colours wrap past the palette as the headers do


class PinColourSourceTests(unittest.TestCase):
    """Without a JS runtime: the pin-drawing code takes its colour from
    pinColor() (day or idea) and never from the category registry."""

    def read(self, name):
        with open(os.path.join(JS, name), encoding="utf-8") as f:
            return f.read()

    def test_pins_use_the_day_rule(self):
        util = self.read("util.js")
        self.assertIn("export const pinColor = (where) => (where && where.idea ? IDEA_COLOR : dayColor(where.di));", util)
        m = self.read("map.js")
        self.assertNotIn("categoryColor", m, "map pins must not be coloured by category")
        self.assertNotIn("entryColor", m)
        self.assertIn("color: pinColor(where)", m)                    # pins take their colour at build
        self.assertIn("icon: iconFor(p)", m)                          # map markers draw it (stacks included)
        self.assertIn("const color = pinColor(p);", m)                # pins-in-view numbers
        self.assertIn("n.style.background = pinColor(where);", m)     # popup number
        self.assertNotIn("borderColor", m)                            # no category-fill / day-ring split
        t = self.read("trip.js")
        self.assertIn("const color = pinColor(where);", t)            # the list's pin numbers
        self.assertNotIn("entryColor", t)

    def test_no_cluster_bubbles(self):
        """Pins are never aggregated into count bubbles (owner, 2026-12-03):
        crowded pins shrink to dots instead (declutter.js)."""
        m = self.read("map.js")
        self.assertNotIn("markerClusterGroup", m)
        self.assertNotIn("clusterIcon", m)
        self.assertNotIn("getChildCount", m)


if __name__ == "__main__":
    unittest.main()
