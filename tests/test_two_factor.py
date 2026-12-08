"""Optional two-step sign-in and the admin Authentication settings
(authsettings.py): the first-admin lockout fix, the master and per-account
2FA switches, "Require SSO outside local networks", the one-time migration
of existing installs, and the container healthcheck in setup mode.

Every account, password and address here is fictional (Ada and Grace); each
test runs on its own temporary DATA_DIR."""

import json
import os
import re
import shutil
import stat
import tempfile
import unittest
import urllib.parse
from unittest import mock

from tests.test_accounts import PW, AccountsBase
from tests.test_app import Server, cookie_value, form_post, two_factor_code
from tests.test_signin import PUBLIC, OIDCBase
from wanderlost import auth, authsettings, server, setupgate, totp

ADA = {"username": "fictional-ada", "display_name": "Ada Example", "password": PW, "confirm": PW}


def password_post(srv, username, headers=None):
    """POST /login with a valid form token; headers (e.g. PUBLIC) apply to the POST."""
    _, body, r = srv.request("GET", "/login", raw=True)
    token = re.search(rb'name="form_token" value="([^"]+)"', body).group(1).decode()
    data = urllib.parse.urlencode({"username": username, "password": PW, "form_token": token}).encode()
    h = {"Content-Type": "application/x-www-form-urlencoded", "Cookie": cookie_value(r, "wl_form")}
    h.update(headers or {})
    return srv.request("POST", "/login", data, h, raw=True)


class TwoFactorBase(AccountsBase):
    def setUp(self):
        super().setUp()
        self.app = self.srv.httpd.app

    def record(self, username):
        return next((u for u in self.users_file()["users"] if u["username"] == username), None)

    def settings_file(self):
        with open(os.path.join(self.dir, authsettings.FILE_NAME)) as f:
            return json.load(f)

    def grace(self):
        """Grace: a non-admin account with a password (2FA off by default)."""
        cookie, user = self.add_user(self.admin, "fictional-grace")
        return cookie, user["id"]

    def api_enrol(self, cookie, uid, current=None):
        """Enrol through the account's own Settings (start, then confirm)."""
        d = self.ok(cookie, "POST", "/api/me/two-factor/start", {"current": current} if current else {})
        code, t = two_factor_code(self.srv, uid, d["secret"])
        with mock.patch.object(totp, "clock", lambda: t):
            me = self.ok(cookie, "POST", "/api/me/two-factor/confirm", {"code": code})
        self.assertTrue(me["user"]["two_factor"]["enrolled"])
        return d["secret"]

    def code_step(self, r, uid, secret, code=None):
        """Finish a pending sign-in (303 -> /login/2fa) with a code."""
        pending = cookie_value(r, "wl_2fa")
        _, body, r2 = self.srv.request("GET", "/login/2fa", headers={"Cookie": pending}, raw=True)
        token = re.search(rb'name="form_token" value="([^"]+)"', body).group(1).decode()
        jar = "; ".join([pending, cookie_value(r2, "wl_form")])
        good, t = two_factor_code(self.srv, uid, secret)
        data = urllib.parse.urlencode({"code": code or good, "form_token": token}).encode()
        with mock.patch.object(totp, "clock", lambda: t):
            return self.srv.request("POST", "/login/2fa", data, {"Content-Type": "application/x-www-form-urlencoded",
                                                                "Cookie": jar}, raw=True)


# -- Task A: abandoning enrolment never locks anyone out ---------------------------------------------

class FirstAdminLockoutRegressionTests(unittest.TestCase):
    """The reported flow, on a fresh install in first-run setup mode with no
    shared password: create the first admin, walk away from the
    authenticator screen, come back and sign in with the password."""

    def setUp(self):
        p = mock.patch.object(auth, "SCRYPT_N", 2 ** 10)
        p.start()
        self.addCleanup(p.stop)
        self.dir = tempfile.mkdtemp(prefix="wanderlost-2fa-test-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.srv = Server(self.dir)
        self.addCleanup(self.srv.stop)

    def users(self):
        with open(os.path.join(self.dir, "users.json")) as f:
            return json.load(f)["users"]

    def test_create_first_admin_abandon_then_password_sign_in(self):
        s, _, r = form_post(self.srv, "/setup", ADA)
        # Account creation completes on the password: a session, no code step.
        self.assertEqual((s, r.getheader("Location")), (303, "/"))
        self.assertIsNotNone(cookie_value(r, "wl_session"))
        self.assertIsNone(cookie_value(r, "wl_2fa"))
        self.assertTrue(os.path.exists(os.path.join(self.dir, setupgate.MARKER_NAME)))  # M2 marker kept
        # "Quit": the browser goes away. The old authenticator screen has
        # nothing pending for anyone.
        s, _, r = self.srv.request("GET", "/login/2fa", raw=True)
        self.assertEqual((s, r.getheader("Location")), (303, "/login"))
        self.assertEqual(self.srv.request("GET", "/setup", raw=True)[0], 404)  # setup is closed for good
        (ada,) = self.users()
        self.assertNotIn("totp_secret", ada)
        self.assertNotIn("totp_enabled", ada)
        # Coming back: the password alone signs in.
        s, _, r = password_post(self.srv, "fictional-ada")
        self.assertEqual((s, r.getheader("Location")), (303, "/"))
        cookie = cookie_value(r, "wl_session")
        self.assertIsNotNone(cookie)
        me = self.srv.request("GET", "/api/me", headers={"Cookie": cookie})[1]
        self.assertEqual(me["user"]["username"], "fictional-ada")
        self.assertTrue(me["user"]["is_admin"])
        self.assertEqual(me["user"]["two_factor"], {"enabled": False, "enrolled": False, "required": False})

    def test_fresh_install_defaults(self):
        auth_view = self.srv.request("GET", "/api/admin/auth")[1]  # local setup mode: admin-equivalent
        self.assertEqual((auth_view["two_factor"], auth_view["require_sso_remote"]), (False, True))
        # Nothing is written into a never-set-up data folder...
        self.assertFalse(os.path.exists(os.path.join(self.dir, authsettings.FILE_NAME)))
        self.assertEqual(self.srv.request("PUT", "/api/admin/auth", {"two_factor": True})[0], 409)
        self.assertFalse(os.path.exists(os.path.join(self.dir, authsettings.FILE_NAME)))
        # ...and the setup page has no authenticator step at all.
        _, body, _ = self.srv.request("GET", "/setup", raw=True)
        self.assertNotIn(b"data-secret", body)
        self.assertNotIn(b"authenticator", body)
        s, _, r = form_post(self.srv, "/setup", ADA)
        self.assertEqual((s, r.getheader("Location")), (303, "/"))
        # Once an account exists the defaults are stored (mode 600).
        cookie = cookie_value(r, "wl_session")
        s, d = self.srv.request("GET", "/api/admin/auth", headers={"Cookie": cookie})
        self.assertEqual((s, d["two_factor"], d["require_sso_remote"], d["stored"]), (200, False, True, True))
        path = os.path.join(self.dir, authsettings.FILE_NAME)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)


class AbandonedEnrolmentTests(TwoFactorBase):
    def setUp(self):
        super().setUp()
        self.admin = self.bootstrap("fictional-ada")
        self.grace_cookie, self.grace_id = self.grace()
        self.ok(self.admin, "PUT", "/api/admin/auth", {"two_factor": True})
        self.ok(self.admin, "PATCH", "/api/users/" + self.grace_id, {"two_factor": True})

    def test_existing_account_abandons_the_offer_and_still_signs_in(self):
        s, _, r = password_post(self.srv, "fictional-grace")
        self.assertEqual((s, r.getheader("Location")), (303, "/two-step"))
        session = cookie_value(r, "wl_session")
        _, body, _ = self.srv.request("GET", "/two-step", headers={"Cookie": session}, raw=True)
        self.assertIn(b"data-secret", body)  # a key was made for her...
        self.assertIn(b'<a class="btn skip-2fa" href="/">Skip for now</a>', body)  # ...with a real way out
        self.assertEqual(self.srv.request("GET", "/", headers={"Cookie": session}, raw=True)[0], 200)  # "Skip"
        rec = self.record("fictional-grace")
        self.assertNotIn("totp_secret", rec)  # nothing half-enrolled on disk
        self.assertNotIn("totp_last_step", rec)
        self.assertTrue(rec["totp_enabled"])
        # Signed out (a new browser): the password alone, every time.
        for _ in range(2):
            s, _, r = password_post(self.srv, "fictional-grace")
            self.assertEqual((s, r.getheader("Location")), (303, "/two-step"))
            self.assertIsNotNone(cookie_value(r, "wl_session"))
            self.assertIsNone(cookie_value(r, "wl_2fa"))
        self.assertNotIn("totp_secret", self.record("fictional-grace"))

    def test_abandoned_api_enrolment_stores_nothing(self):
        d = self.ok(self.grace_cookie, "POST", "/api/me/two-factor/start", {})
        self.assertRegex(d["secret"], r"^[A-Z2-7]{32}$")
        self.assertNotIn(d["secret"], json.dumps(self.users_file()))
        self.assertNotIn("totp_secret", self.record("fictional-grace"))
        s, _, r = password_post(self.srv, "fictional-grace")
        self.assertEqual((s, r.getheader("Location")), (303, "/two-step"))
        # A wrong confirmation stores nothing either.
        s, _ = self.call(self.grace_cookie, "POST", "/api/me/two-factor/confirm", {"code": "000000"})
        self.assertEqual(s, 400)
        self.assertNotIn("totp_secret", self.record("fictional-grace"))

    def test_abandoned_re_enrolment_keeps_the_working_authenticator(self):
        old = self.api_enrol(self.grace_cookie, self.grace_id)
        self.assertEqual(self.call(self.grace_cookie, "POST", "/api/me/two-factor/start", {})[0], 403)  # password first
        self.assertEqual(self.call(self.grace_cookie, "POST", "/api/me/two-factor/start",
                                   {"current": "wrong-fictional-pw"})[0], 403)
        d = self.ok(self.grace_cookie, "POST", "/api/me/two-factor/start", {"current": PW})
        self.assertNotEqual(d["secret"], old)
        # Walked away: the old authenticator still signs her in.
        self.assertEqual(self.record("fictional-grace")["totp_secret"], old)
        s, _, r = password_post(self.srv, "fictional-grace")
        self.assertEqual((s, r.getheader("Location")), (303, "/login/2fa"))
        self.assertEqual(self.code_step(r, self.grace_id, old)[0], 303)

    def test_re_enrolment_replaces_the_authenticator_when_confirmed(self):
        old = self.api_enrol(self.grace_cookie, self.grace_id)
        new = self.api_enrol(self.grace_cookie, self.grace_id, current=PW)
        self.assertNotEqual(old, new)
        self.assertEqual(self.record("fictional-grace")["totp_secret"], new)


# -- Task B: the switches ----------------------------------------------------------------------------

class SwitchTests(TwoFactorBase):
    def setUp(self):
        super().setUp()
        self.admin = self.bootstrap("fictional-ada")
        self.grace_cookie, self.grace_id = self.grace()

    def test_master_off_by_default_and_per_account_flag_alone_does_nothing(self):
        self.assertFalse(self.ok(self.admin, "GET", "/api/admin/auth")["two_factor"])
        self.ok(self.admin, "PATCH", "/api/users/" + self.grace_id, {"two_factor": True})
        s, _, r = password_post(self.srv, "fictional-grace")
        self.assertEqual((s, r.getheader("Location")), (303, "/"))  # not even offered: master is off
        me = self.ok(cookie_value(r, "wl_session"), "GET", "/api/me")
        self.assertEqual(me["user"]["two_factor"], {"enabled": False, "enrolled": False, "required": False})
        self.assertEqual(self.call(self.grace_cookie, "POST", "/api/me/two-factor/start", {})[0], 409)

    def test_enable_enrol_confirm_then_code_required(self):
        self.ok(self.admin, "PUT", "/api/admin/auth", {"two_factor": True})
        self.ok(self.admin, "PATCH", "/api/users/" + self.grace_id, {"two_factor": True})
        me = self.ok(self.grace_cookie, "GET", "/api/me")
        self.assertEqual(me["user"]["two_factor"], {"enabled": True, "enrolled": False, "required": False})
        secret = self.api_enrol(self.grace_cookie, self.grace_id)
        rec = self.record("fictional-grace")
        self.assertEqual((rec["totp_secret"], rec["totp_enabled"]), (secret, True))
        # Ada (not switched on) still signs in on her password.
        s, _, r = password_post(self.srv, "fictional-ada")
        self.assertEqual((s, r.getheader("Location")), (303, "/"))
        # Grace: the code step; a wrong code is refused, the right one accepted.
        s, _, r = password_post(self.srv, "fictional-grace", {"X-Forwarded-Proto": "https"})
        self.assertEqual((s, r.getheader("Location")), (303, "/login/2fa"))
        self.assertIsNone(cookie_value(r, "wl_session"))
        self.assertIn("; Secure", r.getheader("Set-Cookie"))  # the pending cookie over HTTPS
        s, body, r2 = self.code_step(r, self.grace_id, secret, code="000000")
        self.assertEqual(s, 200)
        self.assertIn(b"not right", body)
        self.assertIsNone(cookie_value(r2, "wl_session"))
        s, _, r2 = self.code_step(r, self.grace_id, secret)
        self.assertEqual((s, r2.getheader("Location")), (303, "/"))
        self.assertIsNotNone(cookie_value(r2, "wl_session"))
        # The sign-in record shows the code step.
        with open(os.path.join(self.dir, "admin", "logins.jsonl")) as f:
            rows = [json.loads(x) for x in f if x.strip()]
        rows = [x for x in rows if x["username"] == "fictional-grace"]
        self.assertEqual([(x["result"], x.get("second_factor")) for x in rows[-3:]],
                         [("pending", "required"), ("failure", "failed"), ("success", "passed")])

    def test_enabled_but_not_enrolled_signs_in_with_the_password(self):
        self.ok(self.admin, "PUT", "/api/admin/auth", {"two_factor": True})
        self.ok(self.admin, "PATCH", "/api/users/" + self.grace_id, {"two_factor": True})
        s, _, r = password_post(self.srv, "fictional-grace")
        self.assertEqual((s, r.getheader("Location")), (303, "/two-step"))
        cookie = cookie_value(r, "wl_session")
        self.assertEqual(self.call(cookie, "GET", "/api/trips")[0], 200)
        self.assertEqual(self.ok(cookie, "GET", "/api/me")["user"]["two_factor"]["enrolled"], False)

    def test_disabling_for_an_enrolled_account_clears_it(self):
        self.ok(self.admin, "PUT", "/api/admin/auth", {"two_factor": True})
        self.ok(self.admin, "PATCH", "/api/users/" + self.grace_id, {"two_factor": True})
        self.api_enrol(self.grace_cookie, self.grace_id)
        self.assertEqual(password_post(self.srv, "fictional-grace")[2].getheader("Location"), "/login/2fa")
        d = self.ok(self.admin, "PATCH", "/api/users/" + self.grace_id, {"two_factor": False})
        self.assertEqual((d["user"]["two_factor"], d["user"]["has_totp"]), (False, False))
        rec = self.record("fictional-grace")
        for k in ("totp_enabled", "totp_secret", "totp_last_step"):
            self.assertNotIn(k, rec)
        s, _, r = password_post(self.srv, "fictional-grace")
        self.assertEqual((s, r.getheader("Location")), (303, "/"))
        self.assertIsNotNone(cookie_value(r, "wl_session"))
        # Switched on again: she enrols afresh (offered, not blocked).
        self.ok(self.admin, "PATCH", "/api/users/" + self.grace_id, {"two_factor": True})
        self.assertEqual(password_post(self.srv, "fictional-grace")[2].getheader("Location"), "/two-step")

    def test_master_off_suspends_without_forgetting(self):
        self.ok(self.admin, "PUT", "/api/admin/auth", {"two_factor": True})
        self.ok(self.admin, "PATCH", "/api/users/" + self.grace_id, {"two_factor": True})
        secret = self.api_enrol(self.grace_cookie, self.grace_id)
        self.ok(self.admin, "PUT", "/api/admin/auth", {"two_factor": False})
        self.assertEqual(password_post(self.srv, "fictional-grace")[2].getheader("Location"), "/")  # at once
        self.assertEqual(self.record("fictional-grace")["totp_secret"], secret)
        self.ok(self.admin, "PUT", "/api/admin/auth", {"two_factor": True})
        self.assertEqual(password_post(self.srv, "fictional-grace")[2].getheader("Location"), "/login/2fa")

    def test_validation(self):
        for bad in ({}, {"two_factor": "yes"}, {"nope": True}, [], {"require_sso_remote": 1}):
            self.assertEqual(self.call(self.admin, "PUT", "/api/admin/auth", bad)[0], 400, bad)
        self.assertEqual(self.call(self.admin, "PATCH", "/api/users/" + self.grace_id, {"two_factor": 1})[0], 400)
        self.assertEqual(self.call(self.admin, "POST", "/api/admin/auth", {})[0], 405)


class AdminOnlyTests(TwoFactorBase):
    def test_non_admin_and_anonymous_are_refused(self):
        self.admin = self.bootstrap("fictional-ada")
        grace, gid = self.grace()
        ada_id = self.record("fictional-ada")["id"]
        self.assertEqual(self.call(grace, "GET", "/api/admin/auth")[0], 403)
        self.assertEqual(self.call(grace, "PUT", "/api/admin/auth", {"two_factor": True})[0], 403)
        self.assertEqual(self.call(grace, "PATCH", "/api/users/" + gid, {"two_factor": True})[0], 403)
        self.assertEqual(self.call(grace, "PATCH", "/api/users/" + ada_id, {"two_factor": False})[0], 403)
        # Signed out: refused before any route runs (401, "sign in required").
        for method, body in (("GET", None), ("PUT", {"two_factor": True})):
            s, d = self.srv.request(method, "/api/admin/auth", body)
            self.assertIn(s, (401, 403))
            self.assertNotIn("two_factor", json.dumps(d))
        # Nothing changed, and the per-account list is not in the everyone-readable settings.
        self.assertFalse(self.ok(self.admin, "GET", "/api/admin/auth")["two_factor"])
        self.assertNotIn("totp_enabled", json.dumps(self.users_file()))
        self.assertNotIn("require_sso_remote", json.dumps(self.ok(grace, "GET", "/api/settings")))


class PersistenceTests(TwoFactorBase):
    def test_settings_survive_a_restart_and_are_not_re_derived(self):
        self.admin = self.bootstrap("fictional-ada")
        grace, gid = self.grace()
        self.ok(self.admin, "PUT", "/api/admin/auth", {"two_factor": True, "require_sso_remote": False})
        self.ok(self.admin, "PATCH", "/api/users/" + gid, {"two_factor": True})
        self.api_enrol(grace, gid)
        # An enrolled account exists, but the admin turns the master switch off.
        self.ok(self.admin, "PUT", "/api/admin/auth", {"two_factor": False})
        before = self.settings_file()
        self.srv.stop()
        self.srv = Server(self.dir, **self.env)
        app = self.srv.httpd.app
        self.assertEqual(app.auth_settings.get(), {"two_factor": False, "require_sso_remote": False})
        self.assertEqual(self.settings_file(), before)  # read back, not derived again
        self.assertEqual(password_post(self.srv, "fictional-grace")[2].getheader("Location"), "/")
        self.assertTrue(self.record("fictional-grace")["totp_enabled"])

    def test_unreadable_file_fails_strict_and_is_not_overwritten(self):
        self.admin = self.bootstrap("fictional-ada")
        self.ok(self.admin, "GET", "/api/admin/auth")
        path = os.path.join(self.dir, authsettings.FILE_NAME)
        with open(path, "w") as f:
            f.write("{not json")
        d = self.ok(self.admin, "GET", "/api/admin/auth")
        self.assertEqual((d["two_factor"], d["require_sso_remote"], d["unreadable"]), (True, True, True))
        self.assertEqual(self.call(self.admin, "PUT", "/api/admin/auth", {"two_factor": False})[0], 409)
        with open(path) as f:
            self.assertEqual(f.read(), "{not json")
        # Strict asks no code of an account that has no authenticator: no lockout.
        self.assertEqual(password_post(self.srv, "fictional-ada")[2].getheader("Location"), "/")


class MigrationTests(unittest.TestCase):
    """A users.json written before these settings existed (codes were then
    mandatory for every password sign-in): one enrolled account, one not."""

    def setUp(self):
        p = mock.patch.object(auth, "SCRYPT_N", 2 ** 10)
        p.start()
        self.addCleanup(p.stop)
        self.dir = tempfile.mkdtemp(prefix="wanderlost-2fa-test-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.secret = totp.new_secret()
        h = auth.hash_password(PW)
        users = {"users": [
            {"id": "u-ada000000001", "username": "fictional-ada", "display_name": "Ada", "pw_hash": h,
             "is_admin": True, "disabled": False, "created_at": "2026-12-01T10:00:00+00:00",
             "totp_secret": self.secret, "totp_last_step": 1},
            {"id": "u-grace0000001", "username": "fictional-grace", "display_name": "Grace", "pw_hash": h,
             "is_admin": False, "disabled": False, "created_at": "2026-12-01T10:05:00+00:00"}],
            "setup_tokens": []}
        with open(os.path.join(self.dir, "users.json"), "w") as f:
            json.dump(users, f)
        os.chmod(os.path.join(self.dir, "users.json"), 0o600)
        self.srv = Server(self.dir, WANDERLOST_INITIAL_SETUP="")
        self.addCleanup(lambda: self.srv.stop())

    def users(self):
        with open(os.path.join(self.dir, "users.json")) as f:
            return {u["username"]: u for u in json.load(f)["users"]}

    def stored(self):
        with open(os.path.join(self.dir, authsettings.FILE_NAME)) as f:
            return json.load(f)

    def test_first_start_derives_the_existing_posture(self):
        d = self.stored()  # written at start, before any request
        self.assertEqual((d["two_factor"], d["require_sso_remote"], d["origin"]), (True, True, "derived"))
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.dir, authsettings.FILE_NAME)).st_mode), 0o600)
        u = self.users()
        self.assertTrue(u["fictional-ada"]["totp_enabled"])
        self.assertEqual(u["fictional-ada"]["totp_secret"], self.secret)
        self.assertNotIn("totp_enabled", u["fictional-grace"])
        # Ada keeps her code step; Grace signs in on her password (not offered).
        s, _, r = password_post(self.srv, "fictional-ada")
        self.assertEqual((s, r.getheader("Location")), (303, "/login/2fa"))
        s, _, r = password_post(self.srv, "fictional-grace")
        self.assertEqual((s, r.getheader("Location")), (303, "/"))

    def test_derived_once_only(self):
        app = self.srv.httpd.app
        app.auth_settings.update({"two_factor": False})
        self.srv.stop()
        self.srv = Server(self.dir, WANDERLOST_INITIAL_SETUP="")
        self.assertFalse(self.srv.httpd.app.auth_settings.get()["two_factor"])
        self.assertEqual(self.stored()["origin"], "derived")

    def test_unsaved_migration_keeps_the_old_rule(self):
        """The derivation cannot write (disk full, say): enrolled accounts
        keep their code step, nobody else gains one, and it is retried."""
        self.srv.stop()
        os.remove(os.path.join(self.dir, authsettings.FILE_NAME))
        with mock.patch.object(auth.UserStore, "enable_two_factor_where_enrolled",
                               side_effect=OSError(28, "No space left on device")):
            self.srv = Server(self.dir, WANDERLOST_INITIAL_SETUP="")
            self.assertFalse(os.path.exists(os.path.join(self.dir, authsettings.FILE_NAME)))
            self.assertEqual(password_post(self.srv, "fictional-ada")[2].getheader("Location"), "/login/2fa")
            self.assertEqual(password_post(self.srv, "fictional-grace")[2].getheader("Location"), "/")
        # Writable again: the next look derives and saves, and the normal rule takes over.
        self.assertEqual(password_post(self.srv, "fictional-ada")[2].getheader("Location"), "/login/2fa")
        self.assertEqual(self.stored()["origin"], "derived")
        self.assertFalse(self.srv.httpd.app.auth_settings.legacy_codes)

    def test_no_enrolled_accounts_derives_master_off(self):
        self.srv.stop()
        os.remove(os.path.join(self.dir, authsettings.FILE_NAME))
        with open(os.path.join(self.dir, "users.json")) as f:
            data = json.load(f)
        for u in data["users"]:
            for k in ("totp_secret", "totp_last_step", "totp_enabled"):
                u.pop(k, None)
        with open(os.path.join(self.dir, "users.json"), "w") as f:
            json.dump(data, f)
        self.srv = Server(self.dir, WANDERLOST_INITIAL_SETUP="")
        d = self.stored()
        self.assertEqual((d["two_factor"], d["require_sso_remote"]), (False, True))
        self.assertEqual(password_post(self.srv, "fictional-ada")[2].getheader("Location"), "/")


class NormaliseTests(unittest.TestCase):
    def test_only_a_true_flag_is_kept(self):
        for value, kept in ((True, True), ("true", False), (1, False), (False, False), (None, False)):
            out = auth.UserStore._normalise({"users": [{"id": "u-1", "username": "fictional-ada",
                                                        "totp_enabled": value}]})
            self.assertEqual("totp_enabled" in out["users"][0], kept, value)


# -- "Require SSO outside local networks" --------------------------------------------------------------

class SsoToggleTests(OIDCBase):
    def setUp(self):
        super().setUp()
        self.admin = self.bootstrap("fictional-ada")

    def test_on_by_default_refuses_public_password_sign_in(self):
        self.assertTrue(self.ok(self.admin, "GET", "/api/admin/auth")["require_sso_remote"])
        s, body, r = password_post(self.srv, "fictional-ada", PUBLIC)
        self.assertEqual(s, 403)
        self.assertIn(server.LOCAL_ONLY_ERROR.encode(), body)
        self.assertIsNone(cookie_value(r, "wl_session"))

    def test_off_allows_public_password_sign_in_at_once(self):
        self.ok(self.admin, "PUT", "/api/admin/auth", {"require_sso_remote": False})
        _, body, _ = self.srv.request("GET", "/login", headers=PUBLIC, raw=True)
        self.assertIn(b'name="password"', body)
        self.assertIn(b"/oidc/start", body)  # SSO is still offered
        s, _, r = password_post(self.srv, "fictional-ada", PUBLIC)
        self.assertEqual((s, r.getheader("Location")), (303, "/"))
        self.assertIsNotNone(cookie_value(r, "wl_session"))
        # Back on: refused again, with no restart.
        self.ok(self.admin, "PUT", "/api/admin/auth", {"require_sso_remote": True})
        self.assertEqual(password_post(self.srv, "fictional-ada", PUBLIC)[0], 403)

    def test_off_still_asks_an_enrolled_account_for_its_code(self):
        self.ok(self.admin, "PUT", "/api/admin/auth", {"require_sso_remote": False, "two_factor": True})
        uid = self.user("fictional-ada")["id"]
        self.ok(self.admin, "PATCH", "/api/users/" + uid, {"two_factor": True})
        d = self.ok(self.admin, "POST", "/api/me/two-factor/start", {})
        code, t = two_factor_code(self.srv, uid, d["secret"])
        with mock.patch.object(totp, "clock", lambda: t):
            self.ok(self.admin, "POST", "/api/me/two-factor/confirm", {"code": code})
        s, _, r = password_post(self.srv, "fictional-ada", PUBLIC)
        self.assertEqual((s, r.getheader("Location")), (303, "/login/2fa"))
        pending = cookie_value(r, "wl_2fa")
        self.assertEqual(self.srv.request("GET", "/login/2fa", headers=dict(PUBLIC, Cookie=pending), raw=True)[0], 200)


class SetupStaysLocalTests(unittest.TestCase):
    """The SSO switch never opens first-admin setup to the internet: here
    the switch is stored OFF in a data folder re-armed for setup."""

    def test_setup_refused_from_outside_whatever_the_switch(self):
        d = tempfile.mkdtemp(prefix="wanderlost-2fa-test-")
        self.addCleanup(shutil.rmtree, d, True)
        with open(os.path.join(d, authsettings.FILE_NAME), "w") as f:
            json.dump({"format": authsettings.FORMAT, "version": 1, "two_factor": False,
                       "require_sso_remote": False}, f)
        srv = Server(d)  # re-armed on the "host" (the helper touches initial-setup.arm)
        self.addCleanup(srv.stop)
        self.assertEqual(srv.request("GET", "/setup", headers=PUBLIC, raw=True)[0], 403)
        self.assertEqual(srv.request("GET", "/setup", raw=True)[0], 200)
        # And with OIDC on, the setup page's own rule ignores the switch.
        handler = server.Handler.__new__(server.Handler)
        handler.app = mock.Mock(oidc=mock.Mock(enabled=True),
                                auth_settings=mock.Mock(get=lambda: {"require_sso_remote": False}))
        handler.is_local = lambda: False
        self.assertTrue(handler.password_allowed())
        self.assertFalse(handler.password_allowed(for_setup=True))


# -- the Docker healthcheck in setup mode --------------------------------------------------------------

class HealthcheckTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="wanderlost-2fa-test-")
        self.addCleanup(shutil.rmtree, self.dir, True)

    def start(self, **env):
        srv = Server(self.dir, rearm=False, **env)
        self.addCleanup(srv.stop)
        return srv

    def test_setup_mode_with_docker_style_local_networks(self):
        # Compose lists the bridge and the LAN, which replaces the loopback
        # default: the healthcheck's 127.0.0.1 is then not "local".
        srv = self.start(WANDERLOST_LOCAL_NETWORKS="172.16.0.0/12,192.168.1.0/24")
        self.assertEqual(srv.httpd.app.gate_state()[0], setupgate.SETUP)
        self.assertEqual(srv.request("GET", "/static/app.css", raw=True)[0], 403)  # the gate is unchanged
        s, body, r = srv.request("GET", server.HEALTH_PATH, raw=True)
        self.assertEqual((s, body), (200, b"ok\n"))
        self.assertEqual(srv.request("HEAD", server.HEALTH_PATH, raw=True)[0], 200)
        # A non-loopback peer gets the gate's answer, never "ok".
        with mock.patch.object(server.Handler, "client_ip", lambda self: "203.0.113.7"):
            s, body, _ = srv.request("GET", server.HEALTH_PATH, raw=True)
        self.assertEqual(s, 403)
        self.assertNotIn(b"ok\n", body)
        # Nothing else is opened: the setup page is still refused.
        self.assertEqual(srv.request("GET", "/setup", raw=True)[0], 403)

    def test_locked_and_normal_states(self):
        srv = self.start(WANDERLOST_INITIAL_SETUP="")
        self.assertEqual(srv.httpd.app.gate_state()[0], setupgate.LOCKED)
        self.assertEqual(srv.request("GET", server.HEALTH_PATH, raw=True)[:2], (200, b"ok\n"))
        self.assertEqual(srv.request("GET", "/static/app.css", raw=True)[0], 503)

    def test_dockerfile_uses_it(self):
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "Dockerfile")) as f:
            text = f.read()
        self.assertIn("127.0.0.1:%s" + server.HEALTH_PATH, text)


if __name__ == "__main__":
    unittest.main()
