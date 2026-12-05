"""Settings (DATA_DIR/settings.json), theme pre-paint, basemaps, the access
helper and the optional API token. Only fictional values are used."""

import hashlib
import re
import hmac
import json
import os
import shutil
import tempfile
import unittest
import urllib.parse
from unittest import mock

from tests.test_app import Base, Server, sign_in
from wanderlost import settings
from wanderlost.server import Handler
from wanderlost.store import Store

DEFAULT_THEME = {"mode": "system", "light": "light", "dark": "dark", "accent": None}
DEFAULT_CATEGORIES = settings.DEFAULT_CATEGORIES
TOKEN = "example-token-not-a-secret-0123456789"


class SettingsApiTests(Base):
    def settings_file(self):
        return os.path.join(self.dir, "settings.json")

    def test_defaults_without_a_file(self):
        self.assertEqual(self.ok("GET", "/api/settings"), {"theme": DEFAULT_THEME, "categories": DEFAULT_CATEGORIES})
        self.assertFalse(os.path.exists(self.settings_file()), "GET must not create settings.json")

    def test_put_get_round_trip(self):
        d = self.ok("PUT", "/api/settings", {"theme": {"mode": "dark", "dark": "slate", "accent": "#0F8A7E"}})
        want = {"mode": "dark", "light": "light", "dark": "slate", "accent": "#0f8a7e"}
        self.assertEqual(d, {"theme": want, "categories": DEFAULT_CATEGORIES})
        self.assertEqual(self.ok("GET", "/api/settings"), {"theme": want, "categories": DEFAULT_CATEGORIES})
        with open(self.settings_file()) as f:
            self.assertEqual(json.load(f), {"theme": want})  # untouched defaults are not written

    def test_partial_updates_merge(self):
        self.ok("PUT", "/api/settings", {"theme": {"light": "paper"}})
        self.ok("PUT", "/api/settings", {"theme": {"accent": "#abc"}})
        d = self.ok("PUT", "/api/settings", {"theme": {"mode": "light"}})
        self.assertEqual(d["theme"], {"mode": "light", "light": "paper", "dark": "dark", "accent": "#aabbcc"})
        d = self.ok("PUT", "/api/settings", {"theme": {"accent": None}})
        self.assertIsNone(d["theme"]["accent"])
        self.assertEqual(d["theme"]["light"], "paper")

    def test_validation(self):
        self.ok("PUT", "/api/settings", {"theme": {"mode": "dark"}})
        with open(self.settings_file()) as f:
            before = f.read()
        bad = [
            {"theme": {"mode": "sepia"}},
            {"theme": {"light": "slate"}},          # a dark palette in the light slot
            {"theme": {"dark": "paper"}},
            {"theme": {"accent": "red"}},
            {"theme": {"accent": "#12345"}},
            {"theme": {"accent": 255}},
            {"theme": {"font": "serif"}},           # unknown theme key
            {"theme": "dark"},
            {"scheduler": {"enabled": True}},       # namespace not writable yet
            ["theme"],
        ]
        for body in bad:
            s, d = self.req("PUT", "/api/settings", body)
            self.assertEqual(s, 400, (body, d))
            self.assertIn("error", d)
        # Nothing was half-applied: the whole update is refused.
        s, d = self.req("PUT", "/api/settings", {"theme": {"mode": "light", "accent": "nope"}})
        self.assertEqual(s, 400)
        with open(self.settings_file()) as f:
            self.assertEqual(f.read(), before)

    def test_write_rules(self):
        s, _ = self.req("PUT", "/api/settings", {"theme": {"mode": "dark"}}, {"X-Wanderlost": ""})
        self.assertEqual(s, 403)
        s, _ = self.req("PUT", "/api/settings", b'{"theme": {"mode": "dark"}}', {"Content-Type": "text/plain"})
        self.assertEqual(s, 415)
        self.assertEqual(self.req("POST", "/api/settings", {})[0], 405)
        self.assertFalse(os.path.exists(self.settings_file()))

    def test_persists_across_restart(self):
        self.ok("PUT", "/api/settings", {"theme": {"mode": "light", "light": "paper", "accent": "#c4562a"}})
        self.restart()
        self.assertEqual(self.ok("GET", "/api/settings")["theme"],
                         {"mode": "light", "light": "paper", "dark": "dark", "accent": "#c4562a"})

    def test_backup_written(self):
        self.ok("PUT", "/api/settings", {"theme": {"mode": "dark"}})
        self.ok("PUT", "/api/settings", {"theme": {"mode": "light"}})
        with open(self.settings_file() + ".bak") as f:
            self.assertEqual(json.load(f)["theme"]["mode"], "dark")

    def test_other_namespaces_on_disk_are_kept(self):
        with open(self.settings_file(), "w") as f:
            json.dump({"scheduler": {"jobs": [{"name": "example"}]}, "theme": {"mode": "bogus", "dark": "slate"}}, f)
        d = self.ok("GET", "/api/settings")
        self.assertEqual(d["scheduler"], {"jobs": [{"name": "example"}]})
        self.assertEqual(d["theme"]["mode"], "system")   # bad hand-edited value falls back
        self.assertEqual(d["theme"]["dark"], "slate")    # good one is kept
        self.ok("PUT", "/api/settings", {"theme": {"mode": "dark"}})
        with open(self.settings_file()) as f:
            disk = json.load(f)
        self.assertEqual(disk["scheduler"], {"jobs": [{"name": "example"}]})
        self.assertEqual(disk["theme"]["mode"], "dark")

    def test_broken_file_reported_not_overwritten(self):
        with open(self.settings_file(), "w") as f:
            f.write("{not json")
        self.assertEqual(self.req("GET", "/api/settings")[0], 422)
        self.assertEqual(self.req("PUT", "/api/settings", {"theme": {"mode": "dark"}})[0], 422)
        with open(self.settings_file()) as f:
            self.assertEqual(f.read(), "{not json")
        # The page still loads, in the default theme.
        s, body, _ = self.req("GET", "/", raw=True)
        self.assertEqual(s, 200)
        self.assertIn(b'data-mode="system"', body)


class SettingsStoreTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="wanderlost-test-")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_survives_store_reload(self):
        Store(self.dir).update_settings({"theme": {"mode": "dark", "dark": "slate", "accent": "#7a4fc4"}})
        again = Store(self.dir).load_settings()
        self.assertEqual(again["theme"], {"mode": "dark", "light": "light", "dark": "slate", "accent": "#7a4fc4"})

    def test_accent_ink_contrast(self):
        self.assertEqual(settings.accent_ink("#ffffff"), "#000000")
        self.assertEqual(settings.accent_ink("#000000"), "#ffffff")
        self.assertEqual(settings.accent_ink("#2563b8"), "#ffffff")
        self.assertEqual(settings.accent_ink("#46b5a6"), "#000000")
        self.assertEqual(settings.accent_ink("#b8860b"), "#000000")


class PrePaintTests(Base):
    def test_default_page_is_system_mode(self):
        s, body, r = self.req("GET", "/", raw=True)
        self.assertEqual(s, 200)
        self.assertIn(b'<html lang="en" data-mode="system" data-light="light" data-dark="dark" data-theme="light">', body)
        self.assertNotIn(b"--accent", body)
        # The page is revalidated on every load (no-cache + ETag, perf pass
        # Dec 4): a changed theme changes the body, so its ETag, so the page.
        self.assertEqual(r.getheader("Cache-Control"), "private, no-cache")
        self.assertTrue(r.getheader("ETag"))
        body = re.sub(rb"/static/v/[0-9a-f]{12}/", b"/static/", body)
        # boot.js (blocking, in <head>) runs before the body is parsed.
        self.assertLess(body.index(b"/static/js/boot.js"), body.index(b"<body>"))

    def test_saved_theme_is_on_html(self):
        self.ok("PUT", "/api/settings", {"theme": {"mode": "dark", "dark": "slate", "accent": "#b8860b"}})
        _, body, _ = self.req("GET", "/", raw=True)
        self.assertIn(b'data-mode="dark"', body)
        self.assertIn(b'data-theme="slate"', body)
        self.assertIn(b'style="--accent:#b8860b;--accent-ink:#000000"', body)
        _, head, _ = self.req("HEAD", "/", raw=True)
        self.assertEqual(head, b"")


class BasemapTests(Base):
    def test_config_lists_keyless_basemaps(self):
        maps = self.ok("GET", "/api/config")["basemaps"]
        self.assertEqual(sorted(maps), ["dark", "light", "satellite", "streets", "topo"])
        for layer in maps.values():
            self.assertIn("{z}", layer["url"])
            self.assertTrue(layer["attribution"])
            self.assertNotIn("key", layer["url"].lower())
            # No key-gated providers (CARTO's rasters now answer "API key required").
            for gated in ("cartocdn", "mapbox", "google", "thunderforest", "stadiamaps"):
                self.assertNotIn(gated, layer["url"].lower())
        _, _, r = self.req("GET", "/", raw=True)
        csp = r.getheader("Content-Security-Policy")
        for origin in ("https://tile.openstreetmap.org", "https://server.arcgisonline.com", "https://tile.opentopomap.org"):
            self.assertIn(origin, csp)
        self.assertEqual(maps["dark"]["max_native_zoom"], 16)
        self.assertEqual(maps["topo"]["max_native_zoom"], 17)
        self.assertIn("OpenTopoMap", maps["topo"]["attribution"])
        self.assertIn("Esri", maps["light"]["attribution"])
        self.assertIn("Esri", maps["satellite"]["attribution"])

    def test_layers_can_be_turned_off(self):
        self.srv.stop()
        self.srv = Server(self.dir, DARK_TILE_URL="off", SATELLITE_TILE_URL="off", TOPO_TILE_URL="off", LIGHT_TILE_URL="off")
        self.assertEqual(list(self.ok("GET", "/api/config")["basemaps"]), ["streets"])
        csp = self.req("GET", "/", raw=True)[2].getheader("Content-Security-Policy")
        self.assertNotIn("arcgisonline", csp)
        self.assertNotIn("opentopomap", csp)

    def test_one_layer_off_leaves_the_rest(self):
        self.srv.stop()
        self.srv = Server(self.dir, TOPO_TILE_URL="off")
        self.assertEqual(sorted(self.ok("GET", "/api/config")["basemaps"]), ["dark", "light", "satellite", "streets"])
        csp = self.req("GET", "/", raw=True)[2].getheader("Content-Security-Policy")
        self.assertNotIn("opentopomap", csp)
        self.assertIn("arcgisonline", csp)

    def test_custom_dark_source(self):
        self.srv.stop()
        self.srv = Server(self.dir, DARK_TILE_URL="https://{s}.tiles.example.test/dark/{z}/{x}/{y}.png",
                          DARK_TILE_ATTRIBUTION="Example tiles")
        dark = self.ok("GET", "/api/config")["basemaps"]["dark"]
        self.assertEqual((dark["attribution"], dark["max_native_zoom"]), ("Example tiles", 19))
        csp = self.req("GET", "/", raw=True)[2].getheader("Content-Security-Policy")
        self.assertIn("https://*.tiles.example.test", csp)


class ModuleTests(Base):
    def test_modules_served_as_javascript(self):
        for name in ("main", "boot", "util", "state", "ui", "dnd", "media", "map", "lists", "trips", "trip", "theme", "sections",
                     "home", "homelogic", "basemaps", "tripslogic"):
            s, body, r = self.req("GET", "/static/js/%s.js" % name, raw=True)
            self.assertEqual(s, 200, name)
            self.assertTrue(r.getheader("Content-Type").startswith("text/javascript"), name)


class AccessHelperTests(Base):
    def test_every_gated_route_goes_through_require_user(self):
        # No password here, so the gate is open; forcing the one helper shut
        # must close the pages, the API and the files alike. (U1 renamed the
        # seam from require_auth, which returned a bool, to require_user,
        # which returns the Principal or None.)
        with mock.patch.object(Handler, "require_user", lambda self, path: None):
            self.assertEqual(self.req("GET", "/api/trips")[0], 401)
            self.assertEqual(self.req("GET", "/api/settings")[0], 401)
            self.assertEqual(self.req("GET", "/files/x/images/a.png", raw=True)[0], 401)
            s, _, r = self.req("GET", "/", raw=True)
            self.assertEqual((s, r.getheader("Location")), (303, "/login"))
            # Static assets and the sign-in page stay reachable.
            self.assertEqual(self.req("GET", "/static/app.css", raw=True)[0], 200)
        self.assertEqual(self.req("GET", "/api/trips")[0], 200)


class TokenTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="wanderlost-test-")
        self.srv = Server(self.dir, WANDERLOST_PASSWORD="example-password", WANDERLOST_API_TOKEN=TOKEN)

    def tearDown(self):
        self.srv.stop()
        shutil.rmtree(self.dir, ignore_errors=True)

    def req(self, method, path, body=None, auth=None, **kw):
        headers = kw.pop("headers", {})
        if auth is not None:
            headers["Authorization"] = auth
        return self.srv.request(method, path, body, headers, **kw)

    def test_bearer_token_opens_the_api(self):
        self.assertEqual(self.req("GET", "/api/trips")[0], 401)
        self.assertEqual(self.req("GET", "/api/trips", auth="Bearer " + TOKEN), (200, {"trips": []}))
        self.assertEqual(self.req("GET", "/api/trips", auth="bearer  " + TOKEN + " ")[0], 200)
        s, d = self.req("POST", "/api/trips", {"name": "Token trip to Nowhere Bay"}, auth="Bearer " + TOKEN)
        self.assertEqual(s, 201, d)
        s, _ = self.req("PUT", "/api/settings", {"theme": {"mode": "dark"}}, auth="Bearer " + TOKEN)
        self.assertEqual(s, 200)
        # The token replaces the sign-in, not the cross-site header rule.
        s, _ = self.req("POST", "/api/trips", {"name": "x"}, auth="Bearer " + TOKEN, headers={"X-Wanderlost": ""})
        self.assertEqual(s, 403)

    def test_wrong_tokens_rejected(self):
        for auth in ("Bearer wrong", "Bearer " + TOKEN + "x", "Bearer " + TOKEN[:-1], "Bearer ", "Bearer",
                     TOKEN, "Basic " + TOKEN, "Token " + TOKEN, ""):
            self.assertEqual(self.req("GET", "/api/trips", auth=auth)[0], 401, auth)

    def test_token_does_not_open_pages(self):
        s, _, r = self.req("GET", "/", auth="Bearer " + TOKEN, raw=True)
        self.assertEqual((s, r.getheader("Location")), (303, "/login"))

    def test_token_reads_files(self):
        auth = "Bearer " + TOKEN
        slug = self.req("POST", "/api/trips", {"name": "Token trip to Nowhere Bay"}, auth=auth)[1]["slug"]
        q = urllib.parse.urlencode({"role": "attachment", "target": "trip", "name": "notes.txt"})
        s, d = self.req("POST", "/api/trips/%s/upload?%s" % (slug, q), b"fictional notes\n", auth=auth,
                        headers={"Content-Type": "application/octet-stream"})
        self.assertEqual(s, 201, d)
        path = "/files/%s/%s" % (slug, d["item"]["file"])
        s, body, _ = self.req("GET", path, auth=auth, raw=True)
        self.assertEqual((s, body), (200, b"fictional notes\n"))
        for bad in (None, "Bearer wrong", "Bearer " + TOKEN[:-1], "Basic " + TOKEN, TOKEN):
            s, body, _ = self.req("GET", path, auth=bad, raw=True)
            self.assertEqual(s, 401, bad)
            self.assertNotIn(b"fictional", body)
            self.assertNotIn(TOKEN.encode(), body)
        # Reads only: other methods on /files/ stay closed to the token.
        self.assertEqual(self.req("DELETE", path, auth=auth, raw=True)[0], 401)

    def test_comparison_is_constant_time(self):
        real = hmac.compare_digest
        with mock.patch("hmac.compare_digest", side_effect=real) as cmp:
            self.assertEqual(self.req("GET", "/api/trips", auth="Bearer short")[0], 401)
            self.assertEqual(self.req("GET", "/api/trips", auth="Bearer " + TOKEN)[0], 200)
        self.assertEqual(cmp.call_count, 2)
        for call in cmp.call_args_list:
            given, expected = call.args
            # Fixed-length digests: neither the content nor the length of
            # the token can be learned from timing.
            self.assertEqual((len(given), len(expected)), (32, 32))
            self.assertEqual(expected, hashlib.sha256(TOKEN.encode()).digest())

    def test_token_never_returned(self):
        auth = "Bearer " + TOKEN
        self.req("POST", "/api/trips", {"name": "Token trip"}, auth=auth)
        for path in ("/api/config", "/api/settings", "/api/trips", "/api/nope"):
            _, body, _ = self.req("GET", path, auth=auth, raw=True)
            self.assertNotIn(TOKEN.encode(), body, path)
            self.assertNotIn(hashlib.sha256(TOKEN.encode()).hexdigest().encode(), body, path)
        s, body, _ = self.req("GET", "/login", raw=True)
        self.assertNotIn(TOKEN.encode(), body)

    def test_session_still_works_alongside(self):
        s, cookie, _ = sign_in(self.srv, "example-password")
        self.assertEqual(s, 303)
        self.assertEqual(self.srv.request("GET", "/api/trips", headers={"Cookie": cookie})[0], 200)
        self.assertEqual(self.srv.request("GET", "/", headers={"Cookie": cookie}, raw=True)[0], 200)


class TokenWithoutPasswordTests(Base):
    def test_open_gate_ignores_token(self):
        self.srv.stop()
        self.srv = Server(self.dir, WANDERLOST_API_TOKEN=TOKEN)
        self.assertEqual(self.req("GET", "/api/trips")[0], 200)
        self.assertEqual(self.req("GET", "/api/trips", headers={"Authorization": "Bearer wrong"})[0], 200)
        self.assertFalse(self.ok("GET", "/api/config")["password"])


if __name__ == "__main__":
    unittest.main()
