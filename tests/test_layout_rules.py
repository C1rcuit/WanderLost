"""Static checks on the trip page's section navigation and entry layout.

The suite has no JavaScript runtime, so these read the shipped sources and
hold the contracts a browser check confirmed: one nav link per section, each
with an icon, a target that exists, an accessible name and a title, counts as
badges; icons only at phone widths; entry text not squeezed by a column."""

import os
import re
import unittest

STATIC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "wanderlost", "static")


def read(*parts):
    with open(os.path.join(STATIC, *parts), encoding="utf-8") as f:
        return f.read()


def media_block(css, query):
    """The body of the first @media block with this query (brace-matched)."""
    start = css.index("@media (%s) {" % query) + len("@media (%s) {" % query)
    depth, i = 1, start
    while depth:
        depth += {"{": 1, "}": -1}.get(css[i], 0)
        i += 1
    return css[start:i - 1]


def rule(css, selector):
    """The declarations of the rule whose selector list is exactly `selector`."""
    m = re.search(r"(?:^|[}\s])" + re.escape(selector) + r"\s*\{([^}]*)\}", css)
    return m.group(1) if m else None


class DayCardCompactTests(unittest.TestCase):
    """Collapsed day cards: icon-only Map/Edit at the right edge, the title
    across the width, and air above + Add day."""

    @classmethod
    def setUpClass(cls):
        cls.css = read("app.css")
        trip = read("js/trip.js")
        cls.daynode = trip[trip.index("const MAP_GLYPH"):]  # the glyphs, dayAct and dayNode onward

    def test_collapsed_header_shrinks_the_actions_to_icons(self):
        self.assertIn(".day.collapsed .day-head .day-act .btn-label { display: none; }", self.css)
        self.assertIn(".day.collapsed .day-head .day-act-icon { display: block; }", self.css)
        self.assertIn(".day-act-icon { display: none; }", self.css)  # open form unchanged: labels only

    def test_header_buttons_carry_glyph_label_and_names(self):
        self.assertIn("class: 'btn small ghost day-act'", self.daynode)
        self.assertIn("'Show day on map'", self.daynode)
        self.assertIn("'Edit day'", self.daynode)
        self.assertIn("svgIcon(glyph, 'day-act-icon', 16)", self.daynode)

    def test_add_day_spacing(self):
        self.assertIn(".add-day { margin-top: 16px; }", self.css)
        trip = read("js/trip.js")
        self.assertIn("btn('+ Add day', addDay, 'add-day')", trip)


class SectionNavTests(unittest.TestCase):
    def setUp(self):
        self.js = read("js", "sections.js")
        body = self.js[self.js.index("export function sections("):]
        self.rows = re.findall(r"\['(\w+)', '([^']+)', ([^\]]+)\]", body[:body.index("];")])

    def test_one_link_per_section_in_page_order(self):
        self.assertEqual([k for k, _, _ in self.rows],
                         ["itinerary", "ideas", "flights", "reservations", "checklist", "budget"])
        self.assertEqual([n for _, n, _ in self.rows],
                         ["Itinerary", "Ideas", "Flights", "Reservations & documents", "Checklist", "Budget"])

    def test_every_section_has_an_icon_and_a_target(self):
        icons = self.js[self.js.index("const ICONS = {"):self.js.index("};", self.js.index("const ICONS = {"))]
        sources = read("js", "trip.js") + read("js", "lists.js")
        for key, _, _ in self.rows:
            self.assertRegex(icons, r"\n  %s: \[" % key, key)
            self.assertIn("id: 'sec-%s'" % key, sources, key)

    def test_counts_stay_on_the_counted_sections(self):
        counts = {k: c.strip() for k, _, c in self.rows}
        self.assertEqual(counts["ideas"], "String(t.ideas.length)")
        self.assertEqual(counts["flights"], "String(t.flights.length)")
        self.assertEqual(counts["checklist"], "done + '/' + t.checklist.length")
        self.assertIn("t.checklist.filter((c) => c.done).length", self.js)
        for k in ("itinerary", "reservations", "budget"):
            self.assertEqual(counts[k], "null", k)

    def test_links_carry_name_title_icon_and_badge(self):
        link = self.js[self.js.index("export function sectionNav("):self.js.index("function jump(")]
        self.assertIn("const full = count == null ? name : name + ' (' + count + ')'", link)
        self.assertIn("'aria-label': full, title: full", link)
        self.assertIn("el('span', { class: 'sec-word' }, full)", link)
        self.assertIn("el('span', { class: 'sec-badge', 'aria-hidden': 'true' }, count)", link)
        self.assertIn("icon(key)", link)
        self.assertIn("'aria-hidden': 'true'", self.js[self.js.index("function icon("):])
        self.assertNotRegex(self.js, r"\.innerHTML|insertAdjacentHTML")

    def test_trip_page_uses_the_shared_nav(self):
        trip = read("js", "trip.js")
        self.assertIn("import { sectionNav, markSection } from './sections.js';", trip)
        self.assertIn("sectionNav(t),", trip)
        self.assertNotIn("'Reservations & documents'", trip)  # no second copy of the tabs

    def test_words_wide_icons_narrow(self):
        css = read("app.css")
        phone = media_block(css, "max-width: 900px")
        self.assertIn(".sec-word { display: none; }", phone)
        self.assertIn(".sec-icon { display: block;", phone)
        self.assertIn(".sec-badge { display: block;", phone)
        self.assertIn("flex-wrap: nowrap", rule(phone, ".section-nav"))
        self.assertIn("aria-current", phone)  # the section in view is highlighted
        wide = css.replace(phone, "")
        # Wide screens: icon and word together, on a bar that never wraps.
        self.assertIn("flex-wrap: nowrap", rule(wide, ".section-nav"))
        self.assertIn(".sec-icon { display: block;", wide)
        # The words drop only under the measured .icons-only switch: every
        # word-hiding rule outside the phone block is scoped to it.
        self.assertEqual(wide.count(".sec-word { display: none; }"),
                         wide.count(".icons-only > a.sec-link .sec-word { display: none; }"))
        self.assertIn(".sec-probe", wide)

    def test_nav_switch_is_measured_not_guessed(self):
        self.assertIn("ResizeObserver", self.js)
        self.assertIn("sec-probe", self.js)
        self.assertIn("cloneNode(true)", self.js)
        self.assertIn("'icons-only'", self.js)

    def test_sections_land_below_the_sticky_tabs(self):
        self.assertIn("scroll-margin-top: calc(var(--snap-base, 0px) + var(--tabs-h, 46px))", read("app.css"))


def own_rule(css, selector):
    """Like rule(), but only a rule that starts its line: never a selector list's tail."""
    m = re.search(r"(?m)^[ \t]*" + re.escape(selector) + r"\s*\{([^}]*)\}", css)
    return m.group(1) if m else None


class FullBleedBarTests(unittest.TestCase):
    """The top bar, the section tabs and the day selector run edge to edge
    (browser-checked: 0 to the viewport width on phones and tablets, the whole
    itinerary pane beside the map on desktop); their contents keep the pane's
    padding and a notched phone's safe area."""

    def setUp(self):
        self.css = read("app.css")
        self.phone = media_block(self.css, "max-width: 900px")

    def test_top_bar_is_a_direct_child_of_the_page(self):
        html = read("index.html")
        self.assertRegex(html, r"<body>\s*<header class=\"topbar\">")
        top = own_rule(self.css, ".topbar")
        self.assertIn("position: sticky; top: 0", top)
        self.assertNotRegex(top, r"(?<![-\w])(margin|max-width|width)\s*:")

    def test_tabs_and_day_strip_cancel_the_pane_padding(self):
        shared = own_rule(self.css, ".section-nav, .day-strip")
        self.assertIn("margin-inline: calc(-1 * var(--pad-x, 0px))", shared)
        self.assertIn("max(var(--pad-x, 0px), env(safe-area-inset-left))", shared)
        self.assertIn("max(var(--pad-x, 0px), env(safe-area-inset-right))", shared)
        # The pane pads its sides with --pad-x, at every width.
        self.assertIn("--pad-x: 20px", own_rule(self.css, ".itinerary"))
        self.assertIn("padding: 16px var(--pad-x) 80px", own_rule(self.css, ".itinerary"))
        self.assertIn("--pad-x: 12px", own_rule(self.phone, ".itinerary"))
        self.assertIn("padding: 12px", own_rule(self.phone, ".itinerary"))

    def test_no_later_rule_resets_the_side_padding_or_margin(self):
        # A shorthand `padding:` or `margin:` on the bars would undo the bleed.
        for css in (self.css.replace(self.phone, ""), self.phone):
            for sel in (".section-nav", ".day-strip"):
                decl = own_rule(css, sel) or ""
                self.assertNotRegex(decl, r"(?<![-\w])padding\s*:", sel)
                self.assertNotRegex(decl, r"(?<![-\w])margin\s*:", sel)
        self.assertIn("position: sticky", own_rule(self.css, ".day-strip"))
        self.assertIn("overflow-x: auto", own_rule(self.css, ".day-strip"))
        self.assertIn("position: sticky", self.css[self.css.index(".section-nav { display: flex"):])

    def test_active_chip_scrolls_clear_of_the_strip_padding(self):
        trip = read("js", "trip.js")
        mark = trip[trip.index("function markDay("):trip.index("function goToDay(")]
        self.assertIn("parseFloat(cs.paddingLeft)", mark)
        self.assertIn("strip.scrollLeft = c.offsetLeft - padL", mark)  # Day 1 goes back to 0


class EntryMeasureTests(unittest.TestCase):
    def setUp(self):
        self.css = read("app.css")

    def test_text_under_the_title_spans_to_the_row_edge(self):
        self.assertIn("grid-template-columns: auto auto minmax(0, 1fr) auto", rule(self.css, ".entry"))
        self.assertIn("display: contents", rule(self.css, ".entry-main"))
        self.assertIn("grid-column: 3 / -1", rule(self.css, ".entry-main > *"))
        # Only the title line shares a row with the actions.
        self.assertIn("grid-column: 3; grid-row: 1", rule(self.css, ".entry-main > .entry-top"))
        self.assertIn("grid-column: 4; grid-row: 1", rule(self.css, ".entry-actions"))

    def test_nothing_caps_the_text(self):
        for sel in (".entry-main", ".description", ".entry-top", ".thumbs"):
            self.assertNotIn("max-width", rule(self.css, sel) or "", sel)
        phone = media_block(self.css, "max-width: 900px")
        self.assertNotRegex(phone, r"\.entry(-main|-actions)?\s*\{", "phone rules must not re-split the entry row")

    def test_entry_markup_matches_the_grid(self):
        trip = read("js", "trip.js")
        node = trip[trip.index("function entryNode("):trip.index("function dayFields(")]
        # handle, pin, the text group, then the actions: the four grid items in order.
        order = [node.index(s) for s in ("handle, num,", "class: 'entry-main", "class: 'entry-top'", "class: 'entry-actions'")]
        self.assertEqual(order, sorted(order))


class PhoneTopBarTests(unittest.TestCase):
    """At phone widths (max-width 600px) the top bar holds the logo, Search and
    one account button; the name chip, Settings and Sign out move into that
    button's menu. Wider, the bar is unchanged and the button is hidden
    (browser-checked at 1280, 390, 360 and 320px)."""

    def setUp(self):
        self.css = read("app.css")
        self.phone = media_block(self.css, "max-width: 600px")
        self.js = read("js", "accounts.js")

    def test_account_button_only_on_phones(self):
        base = own_rule(self.css, ".account-btn")
        self.assertIn("display: none", base)
        # A comfortable tap target.
        self.assertIn("width: 40px; height: 40px", base)
        self.assertIn("display: inline-flex", own_rule(self.phone, ".account-btn"))
        self.assertIn("display: none", own_rule(self.phone, ".topbar .whoami, .topbar .settings-btn, .topbar #logout"))
        # Nothing wider than a phone hides the full header.
        rest = self.css.replace(self.phone, "")
        for sel in (".whoami", ".settings-btn", "#logout"):
            self.assertNotRegex(rest, re.escape(sel) + r"[^{]*\{[^}]*display:\s*none", sel)

    def test_settings_button_is_tagged_for_the_swap(self):
        self.assertIn("'small topbar-btn settings-btn'", read("js", "theme.js"))
        self.assertIn("$('#logout').before(appearanceButton())", read("js", "main.js"))

    def test_wordmark_drops_only_where_it_crowds(self):
        self.assertIn("display: none", own_rule(media_block(self.css, "max-width: 359px"), ".topbar .brand-name"))
        self.assertNotIn("brand-name", self.phone)

    def test_no_view_gear_and_layout_choice_in_settings(self):
        self.assertNotIn("view-gear", read("js", "trip.js"))
        self.assertNotIn("view-gear", self.css)
        self.assertNotIn("view-menu", self.css)
        theme = read("js", "theme.js")
        self.assertIn("Phone layout", theme)
        self.assertIn("setMobileMode", theme)

    def test_menu_is_accessible_and_closes(self):
        button = self.js[self.js.index("function accountButton("):self.js.index("function accountMenuItems(")]
        for attr in ("'aria-haspopup': 'menu'", "'aria-expanded': 'false'", "'aria-controls': 'account-menu'", "'aria-label': label"):
            self.assertIn(attr, button)
        toggle = self.js[self.js.index("function toggleAccountMenu("):]
        self.assertIn("role: 'menu'", toggle)
        self.assertIn("setAttribute('role', 'menuitem')", toggle)
        for key in ("'Escape'", "'Tab'", "'ArrowDown'", "'ArrowUp'", "'Home'", "'End'"):
            self.assertIn("e.key === " + key, toggle)
        self.assertIn("document.addEventListener('pointerdown', onDoc, true)", toggle)
        self.assertIn("button.setAttribute('aria-expanded', 'false')", toggle)

    def test_menu_holds_identity_settings_and_sign_out(self):
        items = self.js[self.js.index("function accountMenuItems("):self.js.index("let accountMenu")]
        self.assertIn("user.display_name", items)
        self.assertIn("'@' + user.username", items)
        self.assertIn("item('Settings', openAppearance)", items)
        self.assertIn("item('Your account', openAccount)", items)
        # Sign out submits the same CSRF-carrying form as the desktop button.
        self.assertIn("$('#logout')", items)
        self.assertIn("requestSubmit()", items)
        # Open mode: no Sign out; the first-admin link when setup is due.
        self.assertIn("if (user.kind !== 'open') groups.push([item('Sign out'", items)
        self.assertIn("el('a', { href: '/setup' }", items)
        self.assertNotIn("innerHTML", self.js)

    def test_identity_redraw_replaces_the_button(self):
        show = self.js[self.js.index("export function showIdentity("):self.js.index("// -- the phone top bar")]
        self.assertIn("closeAccountMenu(false)", show)
        self.assertIn("$('.account-btn')", show)
        self.assertIn("out.after(accountButton(me))", show)
        html = read("index.html")
        self.assertIn('<form id="logout" method="post" action="/logout" hidden>', html)
        self.assertIn('id="logout-csrf"', html)


class DialogFitTests(unittest.TestCase):
    """Settings and its sibling dialogs fit a phone: nothing wider than the
    screen, nothing reachable only sideways (browser-checked at 390, 360 and
    320px, and at 1280px for the unchanged desktop rows). The defect was an
    implicit `auto` grid column in .appearance: it took the min-content of its
    widest row (a category row, whose name input is ~20 characters wide even
    with min-width: 0 on the flex item, 465px; the add-account row, 534px), so
    every heading, control and paragraph was laid out wider than the dialog."""

    def setUp(self):
        self.css = read("app.css")
        # Every phone (max-width: 600px) block, not only the first (the top bar's).
        blocks, rest, q = [], self.css, "@media (max-width: 600px) {"
        while q in rest:
            body = media_block(rest, "max-width: 600px")
            blocks.append(body)
            rest = rest[rest.index(q) + len(q) + len(body):]
        self.phone = "\n".join(blocks)
        self.rest = self.css
        for body in blocks:
            self.rest = self.rest.replace(body, "")

    def test_settings_columns_may_shrink(self):
        for sel in (".appearance", ".setting"):
            decl = own_rule(self.rest, sel)
            self.assertIn("display: grid", decl, sel)
            self.assertIn("grid-template-columns: minmax(0, 1fr)", decl, sel)

    def test_the_dialog_box_is_capped_at_the_screen(self):
        modal = own_rule(self.css, ".modal")
        self.assertIn("width: min(540px, 100%)", modal)  # desktop width unchanged
        self.assertIn("min-width: 0", modal)
        self.assertIn("max-width: 100%", modal)
        body = own_rule(self.css, ".modal-body")
        self.assertIn("min-width: 0", body)
        self.assertIn("overflow-wrap: anywhere", body)  # long words break, never widen
        self.assertIn("max-width: 100%", own_rule(self.css, ".modal-body select"))

    def test_segmented_controls_and_swatches_wrap(self):
        seg = own_rule(self.css, ".segmented")
        self.assertIn("flex-wrap: wrap", seg)
        self.assertIn("max-width: 100%", seg)
        self.assertIn("flex-wrap: wrap", own_rule(self.css, ".swatches"))
        self.assertIn("flex-wrap: wrap", own_rule(self.css, ".accent-row"))

    def test_category_rows_take_two_lines_on_phones(self):
        row = own_rule(self.phone, ".cat-list .cat-row")
        self.assertIn("display: grid", row)
        self.assertIn("grid-template-columns: auto minmax(0, 1fr) auto", row)
        pin = own_rule(self.phone, ".cat-list .cat-pin")
        self.assertIn("grid-column: 2 / -1; grid-row: 2", pin)
        self.assertIn("max-width: none", pin)
        self.assertIn("min-width: 40px; min-height: 36px", own_rule(self.phone, ".cat-list .cat-row > .btn"))
        # The markup order the grid relies on: colour, name, pin, delete.
        self.assertIn("el('div', { class: 'cat-row' }, color, name, pin, del)", read("js", "theme.js"))
        # Desktop keeps the one-line flex row.
        self.assertIn("display: flex", own_rule(self.rest, ".cat-row"))
        self.assertNotRegex(self.rest, r"\.cat-list \.cat-row\s*\{")

    def test_account_and_share_rows_wrap_and_shrink(self):
        self.assertIn("flex-wrap: wrap", own_rule(self.css, ".users-panel .cat-row, .share-panel .cat-row"))
        self.assertIn("min-width: 0", own_rule(self.css, '.users-panel .cat-row > input[type="text"]'))
        self.assertIn("min-width: 0", own_rule(self.css, ".share-panel .cat-row > select"))
        acc = read("js", "accounts.js")
        self.assertIn("class: 'users-panel'", acc)
        self.assertIn("class: 'share-panel'", acc)

    def test_menus_and_panels_are_capped_at_the_screen(self):
        self.assertIn("max-width: calc(100vw - 16px)", own_rule(self.css, ".pop-menu"))
        self.assertIn("width: min(560px, calc(100vw - 24px))", own_rule(self.css, ".search-panel"))



class SettingsNavTests(unittest.TestCase):
    """Settings is a category nav and one pane (theme.js settingsDialog):
    admins get Appearance, Categories, Account, Data, Jobs, Admin; any other
    account gets Account and Layout only, and nothing admin-managed is built
    for it. The nav is a tab list of real buttons; at 640px and under it is a
    strip above the pane that scrolls inside itself."""

    def setUp(self):
        self.js = read("js", "theme.js")
        opener = self.js[self.js.index("export function openAppearance("):self.js.index("function adminPane(")]
        self.user = opener[:opener.index("return;")]
        self.admin = opener[opener.index("return;"):]
        self.dialog = self.js[self.js.index("function settingsDialog("):self.js.index("export function openAppearance(")]
        self.css = read("app.css")

    @staticmethod
    def keys(src):
        return re.findall(r"\['(\w+)', '([^']+)', ", src)

    def test_admin_categories_in_order(self):
        self.assertEqual(self.keys(self.admin), [
            ("appearance", "Appearance"), ("categories", "Categories"), ("account", "Account"),
            ("data", "Data"), ("jobs", "Jobs"), ("admin", "Admin")])
        self.assertIn("], 'appearance');", self.admin)  # the default selection

    def test_admin_panes_hold_every_panel(self):
        for call in ("appearancePane", "categoriesPanel()", "accountPanel()", "backupPanel()", "trashPanel()",
                     "jobsPanel()", "adminPane"):
            self.assertIn(call, self.admin, call)
        admin = self.js[self.js.index("function adminPane("):self.js.index("function appearancePane(")]
        self.assertIn("state.me && state.me.accounts ? [", admin)  # still conditional
        self.assertIn("adminPanelButton()", admin)
        self.assertEqual(admin.count("breakGlassPanel()"), 1)
        self.assertIn("bg ? [", admin)  # only when it has content
        pane = self.js[self.js.index("function appearancePane("):]
        for s in ("segmented('Mode'", "'Light palette'", "'Dark palette'", "'Accent'", "picker.addEventListener('input'", "phoneLayout()"):
            self.assertIn(s, pane, s)

    def test_non_admin_sees_account_and_layout_only(self):
        self.assertIn("if (state.me && !state.me.user.is_admin) {", self.user)
        self.assertEqual(self.keys(self.user), [("account", "Account"), ("layout", "Layout")])
        self.assertIn("], 'account');", self.user)
        self.assertIn("managed by an admin for everyone", self.user)
        for leak in ("appearancePane", "categoriesPanel", "jobsPanel", "backupPanel", "trashPanel", "adminPane",
                     "adminPanel", "breakGlassPanel", "segmented(", "'Appearance'", "'Admin'", "'Jobs'", "'Data'"):
            self.assertNotIn(leak, self.user, leak)

    def test_nav_is_an_accessible_tab_list(self):
        d = self.dialog
        self.assertIn("role: 'tablist'", d)
        self.assertIn("el('button', { type: 'button', class: 'settings-tab', role: 'tab'", d)
        self.assertIn("t.setAttribute('aria-selected', String(on))", d)
        self.assertIn("'aria-controls'", d)
        self.assertIn("role: 'tabpanel'", d)
        self.assertIn("'aria-labelledby'", d)
        for key in ("ArrowDown", "ArrowUp", "ArrowLeft", "ArrowRight", "Home", "End"):
            self.assertIn(key + ":", d)
        self.assertIn(".settings-tab:focus-visible { outline: 2px solid var(--accent)", self.css)
        self.assertIn('.settings-tab[aria-selected="true"]', self.css)

    def test_one_pane_shown_built_once_and_the_dialog_is_wide(self):
        d = self.dialog
        self.assertIn("if (!built[key]) {", d)  # lazily, once per open
        self.assertIn("built[k].hidden = k !== key", d)
        self.assertIn(".settings-pane[hidden] { display: none; }", self.css)  # beats .appearance's display: grid
        self.assertIn("{ noFocus: true, wide: true }", d)
        self.assertIn("label: 'Done'", d)

    def test_columns_shrink_and_the_strip_scrolls_inside_itself(self):
        self.assertIn("grid-template-columns: minmax(0, 11rem) minmax(0, 1fr)", own_rule(self.css, ".settings-shell"))
        self.assertIn("min-width: 0", own_rule(self.css, ".settings-panes"))
        narrow = media_block(self.css[self.css.index(".settings-shell {"):], "max-width: 640px")
        self.assertIn("grid-template-columns: minmax(0, 1fr)", own_rule(narrow, ".settings-shell"))
        nav = own_rule(narrow, ".settings-nav")
        self.assertIn("flex-direction: row", nav)
        self.assertIn("flex-wrap: nowrap", nav)
        self.assertIn("overflow-x: auto", nav)
        self.assertIn("min-width: 0", own_rule(self.css, ".settings-nav"))
        self.assertNotRegex(self.dialog, r"\.innerHTML|insertAdjacentHTML")

if __name__ == "__main__":
    unittest.main()
