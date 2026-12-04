"""App-wide settings, kept in DATA_DIR/settings.json.

The file is one JSON object whose top-level keys are namespaces: "theme"
and "categories" today. Other namespaces (a future scheduler, for example)
sit beside them, and keys this version does not know are kept untouched.

    {
      "theme": {
        "mode":   "system" | "light" | "dark",
        "light":  palette used in light mode  ("light" | "paper"),
        "dark":   palette used in dark mode   ("dark" | "slate"),
        "accent": "#rrggbb", or null for the palette's own accent
      },
      "categories": [{"name": "food", "color": "#d0662b", "pin": ""}, ...]
    }

Categories are a registry of names and label colours (filter chips and
category labels; map pins take their day's colour, never a category's).
Each category also says which kind of map pin its entries get ("pin"):
"" for a regular pin, or one of the important kinds in PIN_KINDS ("hotel",
"airport", "station"), which always stay full-size and carry an icon. A
category saved before "pin" existed (the key is missing) takes the kind
DEFAULT_PINS gives its name, so an existing "lodging" becomes the hotel pin
without any edit; an explicit "pin": "" is kept as regular.
Entries store the category *name*; a name that is not in the registry is
shown in NEUTRAL_COLOR. Without a "categories" key the defaults below apply; an empty
list is kept as empty (the owner deleted them all).

Like trip.json, the file may be edited by hand: loading is lenient (bad or
missing values fall back to the defaults), while API writes are strict.
"""

import copy
import html
import re

from .store import StoreError

THEME_MODES = ("system", "light", "dark")
LIGHT_PALETTES = ("light", "paper")
DARK_PALETTES = ("dark", "slate")

NEUTRAL_COLOR = "#8a929b"  # labels of categories not in the registry, and Ideas pins (mirrored in static/js/util.js)
MAX_CATEGORIES = 100
MAX_CATEGORY_LEN = 40
# Map pin kinds a category may give its entries ("" = a regular pin).
# Mirrored in static/js/declutter.js (PIN_KINDS).
PIN_KINDS = ("", "hotel", "airport", "station")
# The kind for a category saved without a "pin" key, by its name (any case).
DEFAULT_PINS = {"lodging": "hotel", "hotel": "hotel", "airport": "airport",
                "train station": "station", "station": "station"}
DEFAULT_CATEGORIES = [
    {"name": "stop", "color": "#2f6fb0", "pin": ""}, {"name": "activity", "color": "#2e9a5e", "pin": ""},
    {"name": "food", "color": "#d0662b", "pin": ""}, {"name": "lodging", "color": "#8a4fb8", "pin": "hotel"},
    {"name": "transport", "color": "#5a6b7d", "pin": ""}, {"name": "airport", "color": "#3b7ea1", "pin": "airport"},
    {"name": "train station", "color": "#9a5b3c", "pin": "station"},
    {"name": "shopping", "color": "#c74c9b", "pin": ""}, {"name": "other", "color": "#a8800f", "pin": ""},
]

DEFAULTS = {"theme": {"mode": "system", "light": "light", "dark": "dark", "accent": None},
            "categories": DEFAULT_CATEGORIES}

_HEX_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")


def defaults():
    return copy.deepcopy(DEFAULTS)


def normalise_accent(value):
    """'#abc' / '#AABBCC' -> '#aabbcc'; None or '' -> None. ValueError otherwise."""
    if value is None or value == "":
        return None
    if not isinstance(value, str) or not _HEX_RE.match(value.strip()):
        raise ValueError("accent must be a colour like #2d6cdf, or null for the palette's own")
    v = value.strip().lower()
    if len(v) == 4:
        v = "#" + "".join(c * 2 for c in v[1:])
    return v


def _luminance(hex6):
    def chan(i):
        c = int(hex6[i:i + 2], 16) / 255.0
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    return 0.2126 * chan(1) + 0.7152 * chan(3) + 0.0722 * chan(5)


def accent_ink(accent):
    """Text colour on an accent background: white when it reaches 4.5:1
    contrast, else black (which then always exceeds 4.5:1).
    Mirrors accentInk() in static/js/theme.js."""
    white_ratio = 1.05 / (_luminance(accent) + 0.05)
    return "#ffffff" if white_ratio >= 4.5 else "#000000"


def _theme_from_disk(raw):
    """Lenient: keep each valid value, default the rest."""
    out = dict(DEFAULTS["theme"])
    if not isinstance(raw, dict):
        return out
    if raw.get("mode") in THEME_MODES:
        out["mode"] = raw["mode"]
    if raw.get("light") in LIGHT_PALETTES:
        out["light"] = raw["light"]
    if raw.get("dark") in DARK_PALETTES:
        out["dark"] = raw["dark"]
    try:
        out["accent"] = normalise_accent(raw.get("accent"))
    except ValueError:
        pass
    return out


def default_pin(name):
    """The pin kind for a category that has no "pin" key yet."""
    return DEFAULT_PINS.get((name or "").strip().lower(), "")


def _categories_from_disk(raw):
    """Lenient: keep each usable entry; a bad colour becomes the neutral one,
    a bare string becomes a name with the neutral colour, and repeated names
    (ignoring case) keep the first."""
    if not isinstance(raw, list):
        return copy.deepcopy(DEFAULT_CATEGORIES)
    out, seen = [], set()
    for item in raw[:MAX_CATEGORIES]:
        if isinstance(item, str):
            item = {"name": item}
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            continue
        name = item["name"].strip()[:MAX_CATEGORY_LEN]
        if not name or name.lower() in seen:
            continue
        try:
            color = normalise_accent(item.get("color")) or NEUTRAL_COLOR
        except ValueError:
            color = NEUTRAL_COLOR
        pin = item["pin"] if "pin" in item else default_pin(name)
        if pin not in PIN_KINDS:
            pin = ""
        seen.add(name.lower())
        out.append({"name": name, "color": color, "pin": pin})
    return out


def normalise(raw):
    """A settings object from whatever was on disk. Unknown namespaces are kept."""
    out = dict(raw) if isinstance(raw, dict) else {}
    out["theme"] = _theme_from_disk(out.get("theme"))
    out["categories"] = _categories_from_disk(out["categories"]) if "categories" in out else copy.deepcopy(DEFAULT_CATEGORIES)
    return out


def category_color(categories, name):
    """The registry colour for a category name (case-insensitive), else
    NEUTRAL_COLOR. Mirrors categoryColor() in static/js/util.js."""
    key = (name or "").strip().lower()
    for c in categories or []:
        if c["name"].lower() == key:
            return c["color"]
    return NEUTRAL_COLOR


def _theme_update(current, patch):
    if not isinstance(patch, dict):
        raise StoreError(400, "theme must be an object")
    out = dict(current)
    for key, value in patch.items():
        if key == "mode":
            if value not in THEME_MODES:
                raise StoreError(400, "theme.mode must be one of: " + ", ".join(THEME_MODES))
        elif key == "light":
            if value not in LIGHT_PALETTES:
                raise StoreError(400, "theme.light must be one of: " + ", ".join(LIGHT_PALETTES))
        elif key == "dark":
            if value not in DARK_PALETTES:
                raise StoreError(400, "theme.dark must be one of: " + ", ".join(DARK_PALETTES))
        elif key == "accent":
            try:
                value = normalise_accent(value)
            except ValueError as e:
                raise StoreError(400, "theme." + str(e))
        else:
            raise StoreError(400, "unknown theme setting %r" % key)
        out[key] = value
    return out


def _categories_update(current, value):
    """Strict: the whole list is replaced. Renaming a category is a separate
    operation (Store.rename_category), because it also rewrites entries."""
    if not isinstance(value, list):
        raise StoreError(400, "categories must be a list of {name, color, pin}")
    if len(value) > MAX_CATEGORIES:
        raise StoreError(400, "at most %d categories" % MAX_CATEGORIES)
    out, seen = [], set()
    for item in value:
        if not isinstance(item, dict) or set(item) - {"name", "color", "pin"}:
            raise StoreError(400, "each category is an object with name, color and (optionally) pin")
        name = item.get("name")
        if not isinstance(name, str) or not name.strip():
            raise StoreError(400, "each category needs a name")
        name = name.strip()
        if len(name) > MAX_CATEGORY_LEN:
            raise StoreError(400, "a category name is at most %d characters" % MAX_CATEGORY_LEN)
        if name.lower() in seen:
            raise StoreError(400, "category %r is listed twice" % name)
        try:
            color = normalise_accent(item.get("color"))
        except ValueError:
            color = None
        if not color:
            raise StoreError(400, "category %r needs a colour like #2d6cdf" % name)
        pin = item["pin"] if "pin" in item else default_pin(name)
        if pin not in PIN_KINDS:
            raise StoreError(400, "category %r: pin must be one of: %s" % (name, ", ".join(repr(k) for k in PIN_KINDS)))
        seen.add(name.lower())
        out.append({"name": name, "color": color, "pin": pin})
    return out


def _auth_update(current, patch):
    """The "auth" section: {"break_glass": true | false}. Off stops the
    shared WANDERLOST_PASSWORD from signing in (see README "Accounts").
    Admins only; the server checks that, and that an admin account can
    still sign in before break-glass is switched off."""
    if not isinstance(patch, dict):
        raise StoreError(400, "auth must be an object")
    out = dict(current) if isinstance(current, dict) else {}
    for key, value in patch.items():
        if key != "break_glass":
            raise StoreError(400, "unknown auth setting %r" % key)
        if not isinstance(value, bool):
            raise StoreError(400, "auth.break_glass must be true or false")
        out[key] = value
    return out


def break_glass_on(saved):
    """Is the shared password allowed to sign in? On unless switched off."""
    a = saved.get("auth") if isinstance(saved, dict) else None
    return not (isinstance(a, dict) and a.get("break_glass") is False)


# Namespaces a client may write, each with its strict validator. A future
# namespace (the scheduler's, say) adds its validator here.
WRITABLE = {"theme": _theme_update, "categories": _categories_update, "auth": _auth_update}


def apply_update(current, update):
    """Strict: merge a client's update into the current settings.

    Each namespace given is merged key by key (a partial theme is fine);
    namespaces not given are left alone. Unknown namespaces are refused."""
    if not isinstance(update, dict):
        raise StoreError(400, "expected a JSON object")
    out = copy.deepcopy(current)
    for ns, patch in update.items():
        if ns not in WRITABLE:
            raise StoreError(400, "unknown settings section %r (known: %s)" % (ns, ", ".join(sorted(WRITABLE))))
        cur = out.get(ns)
        out[ns] = WRITABLE[ns](cur if cur is not None else defaults().get(ns), patch)
    return out


def html_attributes(theme):
    """Attributes for <html>, so the page paints in the saved theme at once.

    data-theme is the resolved palette for an explicit mode; for "system"
    it starts on the light palette and static/js/boot.js (a blocking script
    in <head>) switches it before first paint when the OS prefers dark."""
    mode = theme["mode"]
    resolved = theme["dark"] if mode == "dark" else theme["light"]
    attrs = [("data-mode", mode), ("data-light", theme["light"]),
             ("data-dark", theme["dark"]), ("data-theme", resolved)]
    if theme.get("accent"):
        attrs.append(("style", "--accent:%s;--accent-ink:%s" % (theme["accent"], accent_ink(theme["accent"]))))
    return " ".join('%s="%s"' % (k, html.escape(v, quote=True)) for k, v in attrs)
