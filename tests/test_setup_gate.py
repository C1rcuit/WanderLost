"""Audit M2 (2026-12-07): the first-admin setup state machine.

With no accounts the app used to run "open" (admin-equivalent for every
request, from anywhere). Now it fails closed unless setup is armed on the
host, and setup mode serves local requests only (wanderlost/setupgate.py).
Every test runs on a synthetic temporary DATA_DIR with fictional accounts;
nothing here touches a real data folder."""

import json
import os
import shutil
import stat
import tempfile
import time
import unittest
from unittest import mock

from tests.test_accounts import BREAK_GLASS, PW, post_through
from tests.test_app import Server, sign_in
from tests.test_signin import PUBLIC, OIDCBase
from wanderlost import auth, setupgate
from wanderlost.store import Store

LOCAL = {}
ADMIN = {"username": "fictional-ada", "display_name": "Ada Example", "password": PW, "confirm": PW}
# What a public request must never see on a refusal.
LEAKS = (b"users.json", setupgate.ARM_NAME.encode(), b"DATA_DIR", b"<form", b'name="password"', b"Authelia")
# One of each kind of route, all behind the gate when it is shut.
PROBES = (("GET", "/"), ("GET", "/api/me"), ("GET", "/api/trips"), ("POST", "/api/trips"), ("GET", "/login"),
          ("POST", "/login"), ("GET", "/setup"), ("POST", "/setup"), ("GET", "/redeem"), ("GET", "/login/2fa"),
          ("GET", "/oidc/start"), ("GET", "/oidc/callback?state=x&code=y"), ("GET", "/s/fictional-token"),
          ("GET", "/files/some-trip/attachments/x.pdf"), ("GET", "/static/app.css"))


class GateBase(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(auth, "SCRYPT_N", 2 ** 10)
        p.start()
        self.addCleanup(p.stop)
        self.dir = tempfile.mkdtemp(prefix="wanderlost-gate-test-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.srv = None

    def tearDown(self):
        if self.srv:
            self.srv.stop()

    def start(self, **env):
        """A (re)start on self.dir with exactly this env: the test helper's
        default switch and its automatic re-arm are both turned off."""
        if self.srv:
            self.srv.stop()
        e = {"WANDERLOST_INITIAL_SETUP": ""}
        e.update(env)
        self.srv = Server(self.dir, rearm=False, **e)
        return self.srv

    def req(self, method, path, headers=None):
        body = b"{}" if method == "POST" else None
        h = dict(headers or {})
        if method == "POST":
            h.setdefault("Content-Type", "application/json")
        return self.srv.request(method, path, body, h, raw=True)

    def path(self, name):
        return os.path.join(self.dir, name)

    def state(self):
        return self.srv.httpd.app.gate_state()

    def assert_locked(self, reason=None):
        """Every probe answers 503, local or public, with no session cookie;
        the public body says nothing more than "unavailable"."""
        for who, h in (("local", LOCAL), ("public", PUBLIC)):
            for method, path in PROBES:
                s, body, r = self.req(method, path, h)
                self.assertEqual(s, 503, (who, method, path, body[:200]))
                self.assertFalse([c for c in (r.msg.get_all("Set-Cookie") or []) if c.startswith("wl_session=")])
                if who == "public":
                    for leak in LEAKS:
                        self.assertNotIn(leak, body, (method, path))
        s, body, _ = self.req("GET", "/", LOCAL)
        self.assertIn(b"Recovery is done on the server itself", body)  # local requests get the steps
        self.assertIn(setupgate.ARM_NAME.encode(), body)
        s, d = self.srv.request("GET", "/api/me")
        self.assertEqual(s, 503)
        self.assertNotIn("user", d)  # no principal of any kind
        if reason:
            self.assertEqual(d["reason"], reason)
            self.assertEqual(self.state(), (setupgate.LOCKED, reason))

    def assert_public_refused(self):
        for method, path in PROBES:
            s, body, r = self.req(method, path, PUBLIC)
            self.assertEqual(s, 403, (method, path))
            self.assertFalse(r.msg.get_all("Set-Cookie"), (method, path))
            for leak in LEAKS:
                self.assertNotIn(leak, body, (method, path))

    def create_first_admin(self):
        s, cookie, _ = post_through(self.srv, "/setup", ADMIN)
        self.assertEqual(s, 303)
        self.assertIsNotNone(cookie)
        return cookie

    def marker(self):
        with open(self.path(setupgate.MARKER_NAME), encoding="utf-8") as f:
            return json.load(f)

    def arm(self, after_marker=True):
        """The operator's deliberate re-arm on the host."""
        open(self.path(setupgate.ARM_NAME), "w").close()
        mk = self.path(setupgate.MARKER_NAME)
        if after_marker and os.path.exists(mk):
            t = os.stat(mk).st_mtime + 2
            os.utime(self.path(setupgate.ARM_NAME), (t, t))

    def seed_account(self):
        """users.json as an older install left it: an admin, no marker."""
        users = auth.UserStore(self.dir)
        return users.create_first_admin("fictional-ada", "Ada Example", auth.hash_password(PW))


# -- the matrix --------------------------------------------------------------------------------

class FreshInstallTests(GateBase):
    def test_armed_fresh_dir_local_setup_public_refused(self):
        self.start(WANDERLOST_INITIAL_SETUP="on")
        self.assertEqual(self.state(), (setupgate.SETUP, "initial"))
        s, body, _ = self.req("GET", "/setup", LOCAL)
        self.assertEqual(s, 200)
        self.assertIn(b"Create the first admin account", body)
        s, d = self.srv.request("GET", "/api/me")
        self.assertEqual((s, d["user"]["kind"], d["needs_setup"]), (200, "open", True))
        self.assert_public_refused()
        self.assertEqual(os.listdir(self.path("trips")), [])  # the public POST made nothing

    def test_not_armed_fresh_dir_is_locked(self):
        self.start()
        self.assert_locked("not-armed")
        self.assertFalse(os.path.exists(self.path("users.json")))

    def test_require_signin_beats_the_first_run_switch(self):
        self.start(WANDERLOST_INITIAL_SETUP="on", WANDERLOST_REQUIRE_SIGNIN="on")
        self.assert_locked("require-signin")

    def test_setup_is_local_only_without_oidc_too(self):
        # Before M2, with OIDC off, /setup was open to whoever reached it.
        self.start(WANDERLOST_INITIAL_SETUP="on")
        s, _, _ = self.req("POST", "/setup", PUBLIC)
        self.assertEqual(s, 403)
        self.assertFalse(os.path.exists(self.path("users.json")))

    def test_shared_password_still_needed_for_setup_when_set(self):
        self.start(WANDERLOST_INITIAL_SETUP="on", WANDERLOST_PASSWORD=BREAK_GLASS)
        s, _, r = self.req("GET", "/setup", LOCAL)
        self.assertEqual((s, r.getheader("Location")), (303, "/login"))  # break-glass first, as before
        s, bg, _ = sign_in(self.srv, BREAK_GLASS)
        self.assertEqual(s, 303)
        s, cookie, _ = post_through(self.srv, "/setup", ADMIN, cookie=bg)
        self.assertEqual(s, 303)
        self.assertTrue(os.path.exists(self.path(setupgate.MARKER_NAME)))
        # ...and a public request could not even reach the break-glass form.
        self.start(WANDERLOST_PASSWORD=BREAK_GLASS)
        os.remove(self.path("users.json"))
        s, _, _ = self.req("POST", "/login", PUBLIC)
        self.assertEqual(s, 503)


class FirstAdminTests(GateBase):
    def test_first_admin_writes_marker_and_setup_never_rearms(self):
        self.start(WANDERLOST_INITIAL_SETUP="on")
        self.create_first_admin()
        m = self.marker()
        self.assertEqual(set(m), {"format", "version", "completed_at"})  # no credentials
        self.assertEqual((m["format"], m["version"]), (setupgate.MARKER_FORMAT, setupgate.MARKER_VERSION))
        self.assertEqual(stat.S_IMODE(os.stat(self.path(setupgate.MARKER_NAME)).st_mode), 0o600)
        self.assertEqual(self.state(), (setupgate.NORMAL, ""))
        # A restart with the switch still set: the normal gate, /setup gone.
        self.start(WANDERLOST_INITIAL_SETUP="on")
        self.assertEqual(self.state(), (setupgate.NORMAL, ""))
        self.assertEqual(self.req("GET", "/setup", LOCAL)[0], 404)
        self.assertEqual(self.srv.request("GET", "/api/me")[0], 401)
        s, _, r = self.req("GET", "/", LOCAL)
        self.assertEqual((s, r.getheader("Location")), (303, "/login"))
        s, cookie, _ = sign_in(self.srv, PW, "fictional-ada")  # password + TOTP, as before
        self.assertEqual(s, 303)
        self.assertIsNotNone(cookie)
        self.assertEqual(self.srv.request("GET", "/api/me", headers={"Cookie": cookie})[1]["user"]["username"],
                         "fictional-ada")

    def test_rearm_file_is_cleared_by_the_first_admin(self):
        self.arm()
        self.start()
        self.assertEqual(self.state(), (setupgate.SETUP, "rearmed"))
        self.create_first_admin()
        self.assertFalse(os.path.exists(self.path(setupgate.ARM_NAME)))
        self.assertTrue(os.path.exists(self.path(setupgate.MARKER_NAME)))


class ExistingInstallTests(GateBase):
    def test_accounts_without_marker_gain_it_and_sign_in_is_unchanged(self):
        self.seed_account()
        os.makedirs(self.path("trips/fictional-trip"))
        open(self.path(setupgate.ARM_NAME), "w").close()  # a leftover arm file
        self.assertFalse(os.path.exists(self.path(setupgate.MARKER_NAME)))
        self.start(WANDERLOST_REQUIRE_SIGNIN="on")  # production's setting
        self.assertTrue(os.path.exists(self.path(setupgate.MARKER_NAME)))  # gained at start
        self.assertFalse(os.path.exists(self.path(setupgate.ARM_NAME)))  # never needed with accounts
        self.assertEqual(self.state(), (setupgate.NORMAL, ""))
        s, cookie, _ = sign_in(self.srv, PW, "fictional-ada")  # local password + TOTP enrolment
        self.assertEqual(s, 303)
        self.assertEqual(self.srv.request("GET", "/api/me", headers={"Cookie": cookie})[0], 200)
        self.assertEqual(self.req("GET", "/setup", LOCAL)[0], 404)
        self.assertEqual(self.srv.request("GET", "/api/me", headers=PUBLIC)[0], 401)

    def test_marker_deleted_while_running_is_rewritten(self):
        self.seed_account()
        self.start()
        os.remove(self.path(setupgate.MARKER_NAME))
        self.assertEqual(self.srv.request("GET", "/api/me")[0], 401)
        self.assertTrue(os.path.exists(self.path(setupgate.MARKER_NAME)))


class LostAccountsTests(GateBase):
    """The M2 case: setup was done, then users.json went missing."""

    def setUp(self):
        super().setUp()
        self.start(WANDERLOST_INITIAL_SETUP="on")
        self.create_first_admin()
        self.ok_cookie = sign_in(self.srv, PW, "fictional-ada")[1]

    def test_deleted_users_json_fails_closed_without_restart(self):
        os.remove(self.path("users.json"))
        self.assert_locked("marker")
        s, _ = self.srv.request("GET", "/api/me", headers={"Cookie": self.ok_cookie})
        self.assertEqual(s, 503)  # an old session is no way in either

    def test_deleted_users_json_fails_closed_after_restart_with_switch_still_set(self):
        os.remove(self.path("users.json"))
        if os.path.exists(self.path("users.json.bak")):  # written only by a second save
            os.remove(self.path("users.json.bak"))
        self.start(WANDERLOST_INITIAL_SETUP="on")
        self.assert_locked("marker")

    def test_emptied_users_json_fails_closed(self):
        with open(self.path("users.json"), "w") as f:
            json.dump({"users": [], "setup_tokens": []}, f)
        self.start(WANDERLOST_INITIAL_SETUP="on")
        self.assert_locked("marker")

    def test_stale_or_symlinked_arm_file_does_not_count(self):
        os.remove(self.path("users.json"))
        self.arm(after_marker=False)
        t = os.stat(self.path(setupgate.MARKER_NAME)).st_mtime - 60
        os.utime(self.path(setupgate.ARM_NAME), (t, t))  # e.g. brought back by a restore
        self.assert_locked("marker")
        os.remove(self.path(setupgate.ARM_NAME))
        target = os.path.join(tempfile.mkdtemp(prefix="wanderlost-gate-elsewhere-"), "x")
        self.addCleanup(shutil.rmtree, os.path.dirname(target), True)
        open(target, "w").close()
        os.symlink(target, self.path(setupgate.ARM_NAME))
        self.assert_locked("marker")

    def test_recovery_by_restoring_users_json(self):
        shutil.move(self.path("users.json"), self.path("users.json.saved"))
        self.assert_locked("marker")
        shutil.move(self.path("users.json.saved"), self.path("users.json"))
        self.assertEqual(self.state(), (setupgate.NORMAL, ""))
        self.assertEqual(sign_in(self.srv, PW, "fictional-ada")[0], 303)

    def test_recovery_by_rearming_on_the_host(self):
        os.remove(self.path("users.json"))
        if os.path.exists(self.path("users.json.bak")):  # written only by a second save
            os.remove(self.path("users.json.bak"))
        self.arm()
        self.start(WANDERLOST_REQUIRE_SIGNIN="on")  # the re-arm beats it
        self.assertEqual(self.state(), (setupgate.SETUP, "rearmed"))
        self.assert_public_refused()  # still local-only during the re-arm
        self.assertEqual(self.req("GET", "/setup", LOCAL)[0], 200)
        self.create_first_admin()
        self.assertFalse(os.path.exists(self.path(setupgate.ARM_NAME)))
        self.start(WANDERLOST_REQUIRE_SIGNIN="on")
        self.assertEqual(self.state(), (setupgate.NORMAL, ""))
        self.assertEqual(self.req("GET", "/setup", LOCAL)[0], 404)


class DataWithoutAccountsTests(GateBase):
    def test_trips_without_marker_or_accounts_fail_closed(self):
        Store(self.dir).create_trip({"name": "Fictional Trip"})
        self.start(WANDERLOST_INITIAL_SETUP="on")
        self.assert_locked("data")

    def test_settings_alone_count_as_data(self):
        with open(self.path("settings.json"), "w") as f:
            f.write("{}")
        self.start(WANDERLOST_INITIAL_SETUP="on")
        self.assert_locked("data")

    def test_a_trip_made_during_first_run_setup_does_not_lock_it(self):
        self.start(WANDERLOST_INITIAL_SETUP="on")
        s, _ = self.srv.request("POST", "/api/trips", {"name": "Fictional Trip"})
        self.assertEqual(s, 201)
        self.assertEqual(self.state(), (setupgate.SETUP, "initial"))
        self.start(WANDERLOST_INITIAL_SETUP="on")  # ...but after a restart it is data
        self.assert_locked("data")


class CorruptUsersTests(GateBase):
    def test_corrupt_users_json_is_still_503(self):
        with open(self.path("users.json"), "w") as f:
            f.write("{not json")
        for env in ({}, {"WANDERLOST_INITIAL_SETUP": "on"}):
            self.start(**env)
            self.arm()
            for h in (LOCAL, PUBLIC):
                for path in ("/", "/api/me", "/login", "/setup"):
                    self.assertEqual(self.req("GET", path, h)[0], 503, (env, path))


class OIDCGateTests(OIDCBase):
    """With OIDC on (and the shared password set): unchanged with accounts;
    no sign-in of any kind once users.json is lost."""

    def setUp(self):
        super().setUp()
        self.env["WANDERLOST_REQUIRE_SIGNIN"] = "on"  # for the restarts below
        self.admin = self.bootstrap("fictional-ada")

    def test_oidc_and_local_password_unchanged_with_accounts(self):
        self.assertTrue(os.path.exists(os.path.join(self.dir, setupgate.MARKER_NAME)))
        s, cookie, _ = self.oidc_sign_in("sub-ada", preferred_username="fictional-ada")
        self.assertEqual(s, 303)
        self.assertIsNotNone(cookie)
        s, cookie, _ = self.oidc_sign_in("sub-bo", preferred_username="fictional-bo")  # auto-provisioned
        self.assertEqual(s, 303)
        self.assertEqual(sign_in(self.srv, PW, "fictional-ada")[0], 303)  # Authelia offline: LAN password + TOTP

    def test_lost_users_json_refuses_oidc_callback_and_break_glass(self):
        self.srv.stop()
        os.remove(os.path.join(self.dir, "users.json"))
        if os.path.exists(os.path.join(self.dir, "users.json.bak")):  # only after a second save
            os.remove(os.path.join(self.dir, "users.json.bak"))
        self.srv = Server(self.dir, rearm=False, **self.env)
        for h in (LOCAL, PUBLIC):
            s, _, r = self.srv.request("GET", "/oidc/start", headers=h, raw=True)
            self.assertEqual(s, 503)
            s, _, r = self.callback({"state": "x", "code": "y"}, "wl_oidc=x", h)
            self.assertEqual(s, 503)
            self.assertIsNone(r.getheader("Set-Cookie"))
        s, _, r = form_post_or_503(self.srv)
        self.assertEqual(s, 503)  # the shared password opens nothing either
        self.assertEqual(self.srv.httpd.app.gate_state(), (setupgate.LOCKED, "marker"))


def form_post_or_503(srv):
    """A break-glass sign-in POST (the form cannot even be fetched)."""
    return srv.request("POST", "/login", b"username=&password=" + BREAK_GLASS.encode(),
                       {"Content-Type": "application/x-www-form-urlencoded"}, raw=True)


# -- units -----------------------------------------------------------------------------------

class HoldsAppDataTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="wanderlost-gate-unit-")
        self.addCleanup(shutil.rmtree, self.dir, True)

    def p(self, *parts):
        return os.path.join(self.dir, *parts)

    def test_fresh_and_byproducts_are_not_data(self):
        self.assertFalse(setupgate.holds_app_data(self.p("missing")))
        self.assertFalse(setupgate.holds_app_data(self.dir))
        for d in ("trips", "flights", ".trash", "admin"):
            os.makedirs(self.p(d))
        for f in (("admin", "logins.jsonl"), ("fx-rates.json",), (setupgate.ARM_NAME,), (".users-x.tmp",),
                  ("trips", ".tmp-1")):
            open(self.p(*f), "w").close()
        self.assertFalse(setupgate.holds_app_data(self.dir))

    def test_data(self):
        for parts in (("trips", "fictional-trip"), ("settings.json",), ("users.json",), ("users.json.bak",),
                      (".trash", "fictional-trip"), ("flights", "ZZ1-2030-01-01.json"),
                      (setupgate.MARKER_NAME,), ("something-else",)):
            d = tempfile.mkdtemp(dir=self.dir)
            path = os.path.join(d, *parts)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            open(path, "w").close()
            self.assertTrue(setupgate.holds_app_data(d), parts)

    def test_state_order(self):
        g = setupgate.SetupGate(self.dir, initial_setup=True)
        self.assertEqual(g.state(False), (setupgate.SETUP, "initial"))
        g.require_signin = True
        self.assertEqual(g.state(False), (setupgate.LOCKED, "require-signin"))
        g.fresh_at_start = False
        self.assertEqual(g.state(False), (setupgate.LOCKED, "data"))
        g.completed()
        self.assertEqual(g.state(False), (setupgate.LOCKED, "marker"))
        time.sleep(0.01)
        open(os.path.join(self.dir, setupgate.ARM_NAME), "w").close()
        self.assertEqual(g.state(False), (setupgate.SETUP, "rearmed"))
        self.assertEqual(g.state(True), (setupgate.NORMAL, ""))
        self.assertFalse(os.path.exists(os.path.join(self.dir, setupgate.ARM_NAME)))


if __name__ == "__main__":
    unittest.main()
