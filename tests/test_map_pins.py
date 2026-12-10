"""Map pins: tiers from the category registry, decluttering, taps and fans.

The owner's request (2026-12-03): no cluster bubbles; crowded minor pins
shrink to dots; hotels, airports and train stations always stay full-size
with an icon; a tap on a dot zooms in; pins sharing one spot fan out.

- The registry's "pin" kind (settings.py): defaults, the lenient reading of
  older files (a missing key takes its name's default, an explicit "" stays
  regular), strict API writes, and rename keeping it.
- The sample trip's pins resolve to the expected tiers.
- The pure rules in static/js/declutter.js, run under gjs (skipped when it
  is not installed, as elsewhere in the suite).
- The map no longer loads Leaflet.markercluster."""

import json
import os
import shutil
import subprocess
import tempfile
import unittest

from tests.test_app import Base
from wanderlost import settings
from wanderlost.sample import create_sample
from wanderlost.store import Store

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATIC = os.path.join(ROOT, "wanderlost", "static")
JS = os.path.join(STATIC, "js")
GJS = shutil.which("gjs")


def read_text(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def run_js(source):
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "check.js")
        with open(path, "w", encoding="utf-8") as f:
            f.write(source)
        return subprocess.run([GJS, "-m", path], capture_output=True, text=True, timeout=60)


class DayColorOverrideTests(unittest.TestCase):
    """The day colour override: one resolution in util.js, fed from the trip,
    and the picker in the day's Edit menu."""

    def test_resolution_prefers_the_override(self):
        util = read_text(os.path.join(JS, "util.js"))
        self.assertIn("export const setDayOverrides", util)
        self.assertIn("dayOverrides[i] || PALETTE[i % PALETTE.length]", util)
        self.assertIn("export const validColor", util)

    def test_overrides_refresh_on_load_and_save(self):
        state = read_text(os.path.join(JS, "state.js"))
        self.assertIn("setDayOverrides(state.trip.days)", state)
        trip = read_text(os.path.join(JS, "trip.js"))
        self.assertIn("setDayOverrides(state.trip.days)", trip)

    def test_edit_day_has_the_colour_picker(self):
        trip = read_text(os.path.join(JS, "trip.js"))
        body = trip[trip.index("function editDay("):]
        self.assertIn("'Day colour'", body)
        self.assertIn("...f.read(), color: chosen", body)
        self.assertIn("for (const hex of PALETTE)", body)


class StackRenderingTests(unittest.TestCase):
    """Same-location stacks: the face carries peeking layers, the members
    sink, and the declutter pass sees one placed pin per stack."""

    @classmethod
    def setUpClass(cls):
        cls.map = read_text(os.path.join(JS, "map.js"))
        cls.css = read_text(os.path.join(STATIC, "app.css"))

    def test_grouping_is_the_fan_outs_grouping(self):
        self.assertIn("stackOf(items, p.id, OVERLAP, scale)", self.map)
        self.assertIn("const STACK_LAYERS = 3;", self.map)
        self.assertIn("members.slice(1, 1 + STACK_LAYERS)", self.map)

    def test_face_and_members(self):
        self.assertIn("face.stackFace = true;", self.map)
        self.assertIn("if (p.stackMember) return 100;", self.map)
        self.assertIn("(p.stackFace ? 500 : 0)", self.map)
        self.assertIn("p.stackMember ? 'dot' : forms.get(p.id)", self.map)

    def test_declutter_sees_one_pin_per_stack(self):
        body = self.map[self.map.index("function formsForPins("):self.map.index("function setForm(")]
        self.assertIn("!(p && p.stackMember)", body)
        self.assertIn("p.group.some((q) => q.id === state.openEntry)", body)

    def test_icon_layers_and_fan_interplay(self):
        self.assertIn("className = 'pin-stack'", self.map)
        self.assertIn("'pin layer'", self.map)
        self.assertIn("plain pin while fanned", self.map)
        self.assertIn("the stack is back at rest", self.map)
        self.assertIn(".pin-stack .pin { position: absolute;", self.css)


@unittest.skipUnless(GJS, "gjs (a JavaScript runtime) is not installed")
class DirectionsUrlTests(unittest.TestCase):
    """directionsUrl (util.js): coordinates first, address text second,
    nothing when there is nowhere to direct to."""

    def test_url_forms(self):
        src = """
import { directionsUrl } from 'file://%(js)s/util.js';
print(JSON.stringify([
  directionsUrl({ lat: 45.5, lng: 7.25 }),
  directionsUrl({ title: 'Cafe', address: '1 Main St, Turin' }),
  directionsUrl({ place_name: 'Mole Antonelliana', title: 'Museum', address: 'Via Montebello 20, Turin' }),
  directionsUrl({ address: 'Only Street 3' }),
  directionsUrl({ title: 'Nowhere' }),
  directionsUrl({}),
  directionsUrl(null),
]));
""" % {"js": JS}
        r = run_js(src)
        self.assertEqual(r.returncode, 0, r.stderr)
        got = json.loads(r.stdout.strip())
        base = "https://www.google.com/maps/dir/?api=1&destination="
        self.assertEqual(got[0], base + "45.5,7.25")
        self.assertEqual(got[1], base + "Cafe%201%20Main%20St%2C%20Turin")
        self.assertEqual(got[2], base + "Mole%20Antonelliana%20Via%20Montebello%2020%2C%20Turin")
        self.assertEqual(got[3], base + "Only%20Street%203")
        self.assertEqual(got[4:], [None, None, None])


class MobileBubbleTests(unittest.TestCase):
    """The phone pin bubble (owner, 2026-12-03): compact in switch mode,
    and in split view a tap goes straight to the list item."""

    @classmethod
    def setUpClass(cls):
        cls.map = read_text(os.path.join(JS, "map.js"))
        cls.css = read_text(os.path.join(STATIC, "app.css"))
        cls.popup = cls.map[cls.map.index("function popupFor("):cls.map.index("export function showInList(")]
        cls.tap = cls.map[cls.map.index("function onPinTap("):cls.map.index("function fanOut(")]

    def test_compact_bubble_on_narrow_screens(self):
        self.assertIn("if (narrow.matches)", self.popup)
        self.assertIn("'popup compact'", self.popup)
        # The compact bubble returns before any of the full content is built.
        self.assertLess(self.popup.index("'popup compact'"), self.popup.index("e.description"))
        self.assertIn(".popup.compact { min-width: 120px; }", self.css)

    def test_desktop_bubble_keeps_everything(self):
        self.assertIn("e.description", self.popup)
        self.assertIn("where.idea ? 'Idea (not on a day yet)'", self.popup)
        self.assertIn("e.address", self.popup)

    def test_split_tap_goes_straight_to_the_list(self):
        self.assertIn("narrow.matches && mobileMode() === 'split'", self.tap)
        self.assertIn("showInList(p.id)", self.tap)
        # In the tap flow a stack still fans out before any list jump.
        flow = self.tap[self.tap.index("const act = tapAction"):]
        self.assertLess(flow.index("act.action === 'fan'"), flow.index("else if (splitTap) showInList(p.id)"))
        # The fanned-pin tap takes the same path.
        self.assertIn("if (splitTap) { showInList(p.id); collapseFan(); }", self.tap)


class DirectionsPlacementTests(unittest.TestCase):
    def test_cards_and_info_box_carry_the_button(self):
        trip = read_text(os.path.join(JS, "trip.js"))
        body = trip[trip.index("function entryNode("):trip.index("function dayFields(")]
        self.assertIn("directionsLink(e)", body)
        m = read_text(os.path.join(JS, "map.js"))
        popup = m[m.index("function popupFor("):m.index("export function showInList(")]
        self.assertIn("directionsLink(e)", popup)
        css = read_text(os.path.join(STATIC, "app.css"))
        self.assertIn(".dir-link", css)


class PinKindSettingsTests(Base):
    def settings_file(self):
        return os.path.join(self.dir, "settings.json")

    def test_defaults_mark_the_important_categories(self):
        cats = {c["name"]: c["pin"] for c in self.ok("GET", "/api/settings")["categories"]}
        self.assertEqual(cats["lodging"], "hotel")
        self.assertEqual(cats["airport"], "airport")
        self.assertEqual(cats["train station"], "station")
        for name in ("stop", "activity", "food", "transport", "shopping", "other"):
            self.assertEqual(cats[name], "", name)

    def test_older_files_take_the_name_default(self):
        # Saved before "pin" existed: lodging becomes the hotel pin without an edit;
        # an explicit "" is kept; a bad value is regular; other names are regular.
        with open(self.settings_file(), "w") as f:
            json.dump({"categories": [{"name": "Lodging", "color": "#8a4fb8"}, {"name": "airport", "color": "#000", "pin": ""},
                                      {"name": "Train Station", "color": "#111"}, {"name": "rail", "color": "#222", "pin": "station"},
                                      {"name": "food", "color": "#333", "pin": "castle"}, {"name": "sights", "color": "#444"}]}, f)
        got = {c["name"]: c["pin"] for c in self.ok("GET", "/api/settings")["categories"]}
        self.assertEqual(got, {"Lodging": "hotel", "airport": "", "Train Station": "station", "rail": "station",
                               "food": "", "sights": ""})

    def test_api_writes_are_strict_and_round_trip(self):
        d = self.ok("PUT", "/api/settings", {"categories": [
            {"name": "Stay", "color": "#123456", "pin": "hotel"}, {"name": "lodging", "color": "#123456", "pin": ""},
            {"name": "Rail", "color": "#123456", "pin": "station"}, {"name": "airport", "color": "#123456"}]})
        self.assertEqual([c["pin"] for c in d["categories"]], ["hotel", "", "station", "airport"])
        self.restart()
        self.assertEqual(self.ok("GET", "/api/settings")["categories"], d["categories"])
        for bad in ("castle", None, 1, ["hotel"], "Hotel"):
            s, _ = self.req("PUT", "/api/settings", {"categories": [{"name": "x", "color": "#000", "pin": bad}]})
            self.assertEqual(s, 400, bad)

    def test_rename_keeps_the_pin(self):
        self.ok("POST", "/api/settings/categories/rename", {"from": "lodging", "to": "Hotels"})
        cats = {c["name"]: c["pin"] for c in self.ok("GET", "/api/settings")["categories"]}
        self.assertEqual(cats["Hotels"], "hotel")

    def test_kinds_are_mirrored_in_the_front_end(self):
        with open(os.path.join(JS, "declutter.js"), encoding="utf-8") as f:
            self.assertIn("export const PIN_KINDS = ['', 'hotel', 'airport', 'station'];", f.read())
        self.assertEqual(settings.PIN_KINDS, ("", "hotel", "airport", "station"))


class NoMarkerClusterTests(unittest.TestCase):
    def test_page_does_not_load_markercluster(self):
        with open(os.path.join(STATIC, "index.html"), encoding="utf-8") as f:
            page = f.read()
        self.assertNotIn("markercluster", page.lower())
        self.assertFalse(os.path.exists(os.path.join(STATIC, "vendor", "markercluster")))
        with open(os.path.join(JS, "map.js"), encoding="utf-8") as f:
            self.assertNotIn("markerCluster", f.read())


@unittest.skipUnless(GJS, "gjs (a JavaScript runtime) is not installed")
class SampleTierTests(unittest.TestCase):
    def test_sample_trip_tiers(self):
        d = tempfile.mkdtemp(prefix="wanderlost-pins-")
        self.addCleanup(shutil.rmtree, d, True)
        trip = create_sample(Store(d))
        r = run_js("""
import { tierOf } from 'file://%(js)s/declutter.js';
const trip = %(trip)s, cats = %(cats)s;
const out = {};
for (const day of trip.days) for (const e of day.entries) if (e.lat !== null) out[e.title] = tierOf(e, cats, false);
out['(idea in lodging)'] = tierOf({ category: 'lodging' }, cats, true);
print(JSON.stringify(out));
""" % {"js": JS, "trip": json.dumps(trip), "cats": json.dumps(settings.defaults()["categories"])})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout), {
            "Haneda Airport arrival": "airport", "Example Stay Shinjuku (check-in)": "hotel", "Omoide Yokocho": "regular",
            "Senso-ji": "regular", "Tokyo Skytree": "regular", "Shibuya Crossing": "regular", "Check out": "hotel",
            "Tokyo Station (Shinkansen)": "station", "Kyoto Station": "station",
            "Example Ryokan Higashiyama (check-in)": "hotel", "Gion evening walk": "regular",
            "Fushimi Inari Taisha": "regular", "Kiyomizu-dera": "regular", "Nishiki Market": "regular",
            "Arashiyama Bamboo Grove": "regular", "Kinkaku-ji": "regular", "Osaka Station": "station",
            "Example Stay Namba (check-in)": "hotel", "Dotonbori": "regular", "Osaka Castle": "regular",
            "Kuromon Market": "regular", "Kansai Airport departure": "airport", "(idea in lodging)": "regular"})


@unittest.skipUnless(GJS, "gjs (a JavaScript runtime) is not installed")
class DeclutterRuleTests(unittest.TestCase):
    def js(self, body):
        r = run_js("import * as D from 'file://%s/declutter.js';\n" % JS + body)
        self.assertEqual(r.returncode, 0, r.stderr)
        return [json.loads(line) for line in r.stdout.splitlines()]

    def test_tiers_come_from_the_registry_not_the_title(self):
        (out,) = self.js("""
const cats = [{ name: 'Stay', color: '#000', pin: 'hotel' }, { name: 'transport', color: '#000', pin: '' },
              { name: 'Rail', color: '#000', pin: 'station' }, { name: 'airport', color: '#000', pin: 'airport' }];
print(JSON.stringify([
  D.tierOf({ title: 'Grand Hotel', category: 'food' }, cats),
  D.tierOf({ title: 'Somewhere', category: ' stay ' }, cats),
  D.tierOf({ title: 'Central Airport', category: 'transport' }, cats),
  D.tierOf({ title: 'x', category: 'AIRPORT' }, cats),
  D.tierOf({ title: 'x', category: 'Rail' }, cats),
  D.tierOf({ title: 'x', category: 'unknown' }, cats),
  D.tierOf({ title: 'x' }, cats),
  D.tierOf({ title: 'x', category: 'Stay' }, cats, true),
  D.tierOf({ title: 'x', category: 'Stay' }, null),
]));
""")
        self.assertEqual(out, ["regular", "hotel", "regular", "airport", "station", "regular", "regular", "regular", "regular"])

    def test_declutter_decisions(self):
        out = self.js("""
const f = (items) => Object.fromEntries(D.declutter(items));
// Far apart: all full.
print(JSON.stringify(f([{ id: 'a', x: 0, y: 0, tier: 'regular' }, { id: 'b', x: 100, y: 0, tier: 'regular' }])));
// Crowded regulars: the first in travel order keeps full size, the next shrinks.
print(JSON.stringify(f([{ id: 'a', x: 0, y: 0, tier: 'regular' }, { id: 'b', x: 20, y: 0, tier: 'regular' },
                        { id: 'c', x: 40, y: 0, tier: 'regular' }])));
// Important pins are always full, even on top of each other, and win over an earlier regular.
print(JSON.stringify(f([{ id: 'r', x: 5, y: 0, tier: 'regular' }, { id: 'h', x: 0, y: 0, tier: 'hotel' },
                        { id: 's', x: 0, y: 0, tier: 'station' }, { id: 'p', x: 300, y: 0, tier: 'airport' }])));
// The hotel pin is wide: a regular pin 36px to its side is crowded out, one 36px below is not.
print(JSON.stringify(f([{ id: 'h', x: 0, y: 0, tier: 'hotel' }, { id: 'side', x: 36, y: 0, tier: 'regular' },
                        { id: 'below', x: 0, y: 36, tier: 'regular' }])));
// The open pin (forced) is full whatever its neighbours; the focused day goes before dimmed pins.
print(JSON.stringify(f([{ id: 'a', x: 0, y: 0, tier: 'regular' }, { id: 'b', x: 10, y: 0, tier: 'regular', forced: true },
                        { id: 'dim', x: 200, y: 0, tier: 'regular', dim: true }, { id: 'lit', x: 210, y: 0, tier: 'regular' }])));
// Margin: 28px pins 32px apart (4px gap) are both full; 31px apart, the second is a dot.
print(JSON.stringify([f([{ id: 'a', x: 0, y: 0, tier: 'regular' }, { id: 'b', x: 32, y: 0, tier: 'regular' }]),
                      f([{ id: 'a', x: 0, y: 0, tier: 'regular' }, { id: 'b', x: 31, y: 0, tier: 'regular' }])]));
""")
        self.assertEqual(out[0], {"a": "full", "b": "full"})
        self.assertEqual(out[1], {"a": "full", "b": "dot", "c": "full"})
        self.assertEqual(out[2], {"r": "dot", "h": "full", "s": "full", "p": "full"})
        self.assertEqual(out[3], {"h": "full", "side": "dot", "below": "full"})
        self.assertEqual(out[4], {"a": "dot", "b": "full", "dim": "dot", "lit": "full"})
        self.assertEqual(out[5], [{"a": "full", "b": "full"}, {"a": "full", "b": "dot"}])

    def test_declutter_is_deterministic_pan_independent_and_cheap(self):
        (same, shifted, ms, dots) = self.js("""
// 600 pins in a pseudo-random cluster (a fixed LCG, so the data is the same every run).
let seed = 7;
const rnd = () => (seed = (seed * 1103515245 + 12345) % 2147483648) / 2147483648;
const tiers = ['regular', 'regular', 'regular', 'regular', 'regular', 'regular', 'hotel', 'airport', 'station'];
const items = Array.from({ length: 600 }, (_, i) => ({ id: 'p' + i, x: rnd() * 900, y: rnd() * 700, tier: tiers[i % 9], dim: i % 5 === 0 }));
const a = JSON.stringify([...D.declutter(items)]);
const b = JSON.stringify([...D.declutter(items.map((it) => Object.assign({}, it)))]);
const c = JSON.stringify([...D.declutter(items.map((it) => Object.assign({}, it, { x: it.x + 123457.5, y: it.y - 98765.25 })))]);
const t0 = Date.now();
for (let k = 0; k < 20; k++) D.declutter(items);
print(JSON.stringify(a === b));
print(JSON.stringify(a === c));
print(JSON.stringify((Date.now() - t0) / 20));
print(JSON.stringify([...D.declutter(items).values()].filter((v) => v === 'dot').length));
""")
        self.assertTrue(same)
        self.assertTrue(shifted, "the result must not depend on panning")
        self.assertLess(ms, 50, "one pass over 600 pins should take well under a frame or two")
        self.assertGreater(dots, 100)

    def test_tap_actions(self):
        out = self.js("""
const t = (items, id, form, z, max) => D.tapAction(items, id, form, z, max);
const two = (d) => [{ id: 'a', x: 0, y: 0, tier: 'regular' }, { id: 'b', x: d, y: 0, tier: 'regular' }];
// A lone full pin opens its info box.
print(JSON.stringify(t([{ id: 'a', x: 0, y: 0, tier: 'regular' }], 'a', 'full', 12, 19)));
// A dot 10px from its neighbour: zoom in until it has room (need 41px: 3 levels), centred on it.
print(JSON.stringify(t(two(10), 'b', 'dot', 10, 19)));
// Very close (1px): at most 4 levels per tap (Leaflet animates up to 4).
print(JSON.stringify(t(two(1), 'b', 'dot', 10, 19)));
// Never past the map's max zoom. At max zoom a dot that is crowded but not
// covered (30px away) opens; one still covering its neighbour (10px) fans out.
print(JSON.stringify(t(two(10), 'b', 'dot', 18, 19)));
print(JSON.stringify(t(two(30), 'b', 'dot', 19, 19)));
print(JSON.stringify([t(two(10), 'b', 'dot', 19, 19)]));
// Identical coordinates: fan them out, at any zoom, important pins included.
const stack = [{ id: 'h', x: 50, y: 50, tier: 'hotel' }, { id: 's', x: 50, y: 50, tier: 'station' }, { id: 'r', x: 50, y: 50, tier: 'regular' }];
print(JSON.stringify(t(stack, 's', 'full', 12, 19)));
print(JSON.stringify(t(stack, 'r', 'dot', 3, 19)));
// A stack plus a pin that zooming can separate: zoom first; once it has room, fan.
const mixed = stack.concat([{ id: 'x', x: 60, y: 50, tier: 'regular' }]);
print(JSON.stringify(t(mixed, 'h', 'full', 12, 19)));
const later = mixed.map((p) => Object.assign({}, p, { x: p.x * 4, y: p.y * 4 }));
print(JSON.stringify(t(later, 'h', 'full', 14, 19)));
// Pins about 2 m apart (well under 18px even at max zoom) count as one spot.
print(JSON.stringify(t(two(0.01), 'a', 'full', 12, 19)));
""")
        self.assertEqual(out[0], {"action": "popup"})
        self.assertEqual(out[1], {"action": "zoom", "zoom": 13})
        self.assertEqual(out[2], {"action": "zoom", "zoom": 14})
        self.assertEqual(out[3], {"action": "zoom", "zoom": 19})
        self.assertEqual(out[4], {"action": "popup"})
        self.assertEqual(out[5], [{"action": "fan", "ids": ["b", "a"]}])
        self.assertEqual(out[6], {"action": "fan", "ids": ["s", "h", "r"]})
        self.assertEqual(out[7], {"action": "fan", "ids": ["r", "h", "s"]})
        self.assertEqual(out[8]["action"], "zoom")
        self.assertEqual(out[9], {"action": "fan", "ids": ["h", "s", "r"]})
        self.assertEqual(out[10], {"action": "fan", "ids": ["a", "b"]})

    def test_fan_offsets_separate_every_pin(self):
        (out,) = self.js("""
const res = {};
for (const n of [1, 2, 3, 5, 8, 9, 15, 30]) {
  const o = D.fanOffsets(n);
  let min = Infinity, minR = Infinity;
  for (let i = 0; i < o.length; i++) {
    minR = Math.min(minR, Math.hypot(o[i].dx, o[i].dy));
    for (let j = i + 1; j < o.length; j++) min = Math.min(min, Math.hypot(o[i].dx - o[j].dx, o[i].dy - o[j].dy));
  }
  res[n] = { count: o.length, min: n > 1 ? min : null, minR, same: JSON.stringify(o) === JSON.stringify(D.fanOffsets(n)) };
}
print(JSON.stringify(res));
""")
        for n, r in out.items():
            self.assertEqual(r["count"], int(n))
            self.assertTrue(r["same"])
            self.assertGreaterEqual(r["minR"], 28, n)   # every fanned pin clears the spot's own pin
            if r["min"] is not None:
                self.assertGreaterEqual(r["min"], 30, n)  # and its neighbours (28px pins)


if __name__ == "__main__":
    unittest.main()
