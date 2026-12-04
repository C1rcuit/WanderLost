#!/usr/bin/env python3
"""Build the favicon set from wanderlost/static/logo.svg.

logo.svg is the hand-drawn source of truth (transparent background). This
script writes, next to it in wanderlost/static/:

  favicon.svg           the mark on a cream rounded square, enlarged slightly
                        so the layered rose reads at 16 px
  favicon-32.png        rendered from favicon.svg
  icon-192.png          cream rounded square, the mark as drawn
  apple-touch-icon.png  180 px, full-bleed cream (iOS rounds the corners)
  icon-512.png          full-bleed cream, the mark inside the maskable safe
                        zone (doubles as the PWA icon)

The PNGs are rendered by headless Chromium, which is a developer tool only:
the app itself has no build step and serves the committed files. Set CHROME
to the browser binary if it is not found on PATH or in the Playwright cache.

    python3 tools/render_icons.py
"""

import base64
import glob
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATIC = os.path.join(ROOT, "wanderlost", "static")
CREAM = "#f5eeda"

# The layers of logo.svg, back to front: slate pin, cream interior, slate
# eight-point rose, cream four-point outline, amber four-point star. Every
# variant copies all five unchanged, so the layered design is never simplified.
LAYERS = ("ring", "disc", "rose", "halo", "star")


def element(svg, ident):
    m = re.search(r'<(path|circle)\b[^>]*\bid="%s"[^>]*/>' % ident, svg)
    if not m:
        sys.exit("logo.svg has no element with id=%r" % ident)
    return re.sub(r'\s*\bid="[^"]*"', "", m.group(0))


def variant(svg, *, ground, rx=0, scale=1.0):
    """The mark on a cream square (`rx` rounds it), scaled about the centre."""
    parts = [element(svg, ident) for ident in LAYERS]
    off = round(32 * (1 - scale), 3)
    out = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" width="64" height="64">']
    if ground:
        out.append('  <rect width="64" height="64" rx="%g" fill="%s"/>' % (rx, CREAM))
    out.append('  <g transform="translate(%g %g) scale(%g)">' % (off, off, scale))
    out += ["    " + p for p in parts]
    out += ["  </g>", "</svg>", ""]
    return "\n".join(out)


def find_chrome():
    if os.environ.get("CHROME"):
        return os.environ["CHROME"]
    for name in ("chrome-headless-shell", "chromium", "chromium-browser", "google-chrome"):
        if shutil.which(name):
            return shutil.which(name)
    cache = os.path.expanduser("~/.cache/ms-playwright")
    hits = sorted(glob.glob(cache + "/chromium_headless_shell-*/*/chrome-headless-shell"))
    hits = hits or sorted(glob.glob(cache + "/chromium-*/*/chrome"))
    if hits:
        return hits[-1]
    sys.exit("no Chromium found; set CHROME=/path/to/chrome")


def render(chrome, svg, size, out, work):
    uri = "data:image/svg+xml;base64," + base64.b64encode(svg.encode()).decode()
    page = os.path.join(work, "page.html")
    with open(page, "w") as f:
        f.write('<!doctype html><html><body style="margin:0;background:transparent">'
                '<img src="%s" width="%d" height="%d" style="display:block"></body></html>' % (uri, size, size))
    cmd = [chrome, "--headless", "--no-sandbox", "--disable-gpu", "--hide-scrollbars",
           "--user-data-dir=" + os.path.join(work, "profile"),
           "--default-background-color=00000000", "--force-device-scale-factor=1",
           "--virtual-time-budget=2000", "--window-size=%d,%d" % (size, size),
           "--screenshot=" + out, "file://" + page]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
    with open(out, "rb") as f:
        head = f.read(24)
    w, h = struct.unpack(">II", head[16:24])
    if head[:8] != b"\x89PNG\r\n\x1a\n" or (w, h) != (size, size):
        sys.exit("%s: expected a %dx%d PNG, got %dx%d" % (out, size, size, w, h))


def main():
    with open(os.path.join(STATIC, "logo.svg"), encoding="utf-8") as f:
        logo = f.read()
    favicon = variant(logo, ground=True, rx=14, scale=1.06)
    tile = variant(logo, ground=True, rx=14, scale=1.0)
    apple = variant(logo, ground=True, scale=0.86)
    maskable = variant(logo, ground=True, scale=0.74)  # tip and crown within the 40% safe radius
    with open(os.path.join(STATIC, "favicon.svg"), "w", encoding="utf-8") as f:
        f.write(favicon)
    chrome = find_chrome()
    with tempfile.TemporaryDirectory() as work:
        for svg, size, name in ((favicon, 32, "favicon-32.png"), (tile, 192, "icon-192.png"),
                                (apple, 180, "apple-touch-icon.png"), (maskable, 512, "icon-512.png")):
            out = os.path.join(STATIC, name)
            render(chrome, svg, size, out, work)
            print("wrote", os.path.relpath(out, ROOT))
    print("wrote", os.path.relpath(os.path.join(STATIC, "favicon.svg"), ROOT))


if __name__ == "__main__":
    main()
