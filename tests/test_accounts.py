"""Accounts, sessions, CSRF, sign-in throttling and per-trip roles (U1).

Every user, password and trip here is fictional. Most tests lower the
scrypt cost (SCRYPT_N) so the suite stays fast; PasswordHashingTests runs
the real parameters."""

import json
import os
import re
import shutil
import stat
import tempfile
import time
import unittest
import urllib.parse
from unittest import mock

from tests.test_app import PNG, Server, complete_2fa, cookie_value, form_post, sign_in, sign_out
from wanderlost import auth
from wanderlost.store import StoreError

BREAK_GLASS = "fictional-break-glass-password"
TOKEN = "fictional-api-token-0123456789abcdef"
PW = "fictional-pass-phrase-1"


def post_through(srv, path, fields, cookie=""):
    """form_post, then the two-step code page if the answer leads there."""
    s, _, r = form_post(srv, path, fields, cookie=cookie)
    return complete_2fa(srv, s, r, cookie)


# -- units -------------------------------------------------------------------------

class PasswordHashingTests(unittest.TestCase):
    def test_round_trip_with_the_real_parameters(self):
        self.assertEqual((auth.SCRYPT_N, auth.SCRYPT_R, auth.SCRYPT_P), (2 ** 17, 8, 1))
        h = auth.hash_password(PW)
        alg, n, r, p, salt, dk = h.split("$")
        self.assertEqual((alg, n, r, p), ("scrypt", "131072", "8", "1"))  # parameters stored with the hash
        self.assertTrue(auth.verify_password(PW, h))
        self.assertFalse(auth.verify_password(PW + "x", h))
        self.assertFalse(auth.verify_password("", h))
        self.assertFalse(auth.needs_rehash(h))
        # 128 MiB per hash is over OpenSSL's default cap: maxmem is raised.
        self.assertGreater(auth.scrypt_maxmem(2 ** 17, 8, 1), 128 * 8 * 2 ** 17)

    def test_salts_differ_and_bad_hashes_fail_closed(self):
        with mock.patch.object(auth, "SCRYPT_N", 2 ** 10):
            a, b = auth.hash_password(PW), auth.hash_password(PW)
            self.assertNotEqual(a, b)
            self.assertTrue(auth.verify_password(PW, a) and auth.verify_password(PW, b))
        for bad in ("", "plain", "scrypt$1024$8$1$!!$!!", "md5$1$1$1$AA==$AA==", None,
                    "scrypt$%d$8$1$AAAAAAAAAAAAAAAAAAAAAA==$%s" % (2 ** 30, "A" * 44)):  # absurd N refused
            self.assertFalse(auth.verify_password(PW, bad), bad)

    def test_old_parameters_are_rehashed_at_sign_in(self):
        with mock.patch.object(auth, "SCRYPT_N", 2 ** 10):
            old = auth.hash_password(PW)
        with mock.patch.object(auth, "SCRYPT_N", 2 ** 11):
            self.assertTrue(auth.needs_rehash(old))
            self.assertTrue(auth.verify_password(PW, old))  # still verifies with its own parameters

    def test_compare_is_constant_time(self):
        with mock.patch.object(auth, "SCRYPT_N", 2 ** 10):
            h = auth.hash_password(PW)
            with mock.patch("hmac.compare_digest", wraps=__import__("hmac").compare_digest) as cmp:
                auth.verify_password("wrong", h)
            self.assertEqual(cmp.call_count, 1)

    def test_password_rules(self):
        for bad in ("short", "", None, 12345678901, "x" * (auth.MAX_PASSWORD + 1)):
            with self.assertRaises(StoreError):
                auth.check_new_password(bad)
        auth.check_new_password("a" * auth.MIN_PASSWORD)


class UserStoreTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="wanderlost-test-")
        self.users = auth.UserStore(self.dir)
        p = mock.patch.object(auth, "SCRYPT_N", 2 ** 10)
        p.start()
        self.addCleanup(p.stop)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_token_is_single_use_and_stored_as_a_digest(self):
        u = self.users.create_first_admin("fictional-ada", "Ada", auth.hash_password(PW))
        token, expires = self.users.issue_token(u["id"], "reset")
        self.assertAlmostEqual(expires, time.time() + auth.SETUP_TOKEN_TTL, delta=5)
        with open(self.users.path) as f:
            text = f.read()
        self.assertNotIn(token, text)
        self.assertIn(auth.token_digest(token), text)
        self.assertEqual(stat.S_IMODE(os.stat(self.users.path).st_mode), 0o600)
        self.assertEqual(self.users.peek_token(token)["id"], u["id"])
        self.users.redeem_token(token, auth.hash_password("a-new-fictional-pw"))
        self.assertTrue(auth.verify_password("a-new-fictional-pw", self.users.get(u["id"])["pw_hash"]))
        self.assertIsNone(self.users.peek_token(token))
        with self.assertRaises(StoreError) as e:
            self.users.redeem_token(token, auth.hash_password("another-fictional-pw"))
        self.assertEqual(e.exception.status, 400)

    def test_token_expires(self):
        u = self.users.create_first_admin("fictional-ada", "Ada", "")
        token, _ = self.users.issue_token(u["id"], "setup")
        with open(self.users.path) as f:
            data = json.load(f)
        data["setup_tokens"][0]["expires_at"] = time.time() - 1
        with open(self.users.path, "w") as f:
            json.dump(data, f)
        self.assertIsNone(self.users.peek_token(token))
        with self.assertRaises(StoreError):
            self.users.redeem_token(token, auth.hash_password(PW))
        self.assertEqual(self.users.get(u["id"])["pw_hash"], "")

    def test_a_new_token_replaces_the_old(self):
        u = self.users.create_first_admin("fictional-ada", "Ada", "")
        first, _ = self.users.issue_token(u["id"], "setup")
        second, _ = self.users.issue_token(u["id"], "reset")
        self.assertIsNone(self.users.peek_token(first))
        self.assertIsNotNone(self.users.peek_token(second))

    def test_first_admin_only_once_and_usernames_unique(self):
        self.users.create_first_admin("fictional-ada", "Ada", "")
        with self.assertRaises(StoreError) as e:
            self.users.create_first_admin("fictional-bert", "Bert", "")
        self.assertEqual(e.exception.status, 409)
        with self.assertRaises(StoreError):
            self.users.create("Fictional-Ada")  # case-insensitive clash
        for bad in ("", "a", "-x", "has space", "x" * 40, None, 5):
            with self.assertRaises(StoreError, msg=bad):
                self.users.create(bad)

    def test_unreadable_file_fails_closed(self):
        with open(self.users.path, "w") as f:
            f.write("{not json")
        with self.assertRaises(StoreError) as e:
            self.users.is_empty()
        self.assertEqual(e.exception.status, 503)


class SessionUnitTests(unittest.TestCase):
    def test_idle_and_absolute_timeouts(self):
        s = auth.Sessions()
        token, _ = s.create("u-1", "user")
        t0 = time.time()
        with mock.patch.object(auth.time, "time", return_value=t0 + auth.SESSION_IDLE - 60):
            self.assertIsNotNone(s.get(token))  # used: the idle clock restarts
        with mock.patch.object(auth.time, "time", return_value=t0 + 2 * auth.SESSION_IDLE - 120):
            self.assertIsNotNone(s.get(token))
        with mock.patch.object(auth.time, "time", return_value=t0 + 3 * auth.SESSION_IDLE):
            self.assertIsNone(s.get(token))  # idle too long
        token, _ = s.create("u-1", "user")
        t0 = time.time()
        for day in range(1, 61):
            with mock.patch.object(auth.time, "time", return_value=t0 + day * 86400):
                alive = s.get(token)
        self.assertIsNone(alive)  # used daily, still ends at 60 days
        self.assertEqual((auth.SESSION_IDLE, auth.SESSION_ABSOLUTE), (14 * 86400, 60 * 86400))

    def test_table_holds_digests_not_cookies(self):
        s = auth.Sessions()
        token, _ = s.create("u-1", "user")
        self.assertNotIn(token, s.table)
        self.assertIn(auth.token_digest(token), s.table)


class ThrottleUnitTests(unittest.TestCase):
    def test_backoff_doubles(self):
        th = auth.Throttle()
        keys = ["user:fictional"]
        for _ in range(auth.THROTTLE_FREE["user"]):
            self.assertEqual(th.wait(keys), 0)
            th.fail(keys)
        waits = []
        for _ in range(4):
            th.fail(keys)
            waits.append(th.table["user:fictional"][2] - th.table["user:fictional"][1])
        self.assertEqual([round(w) for w in waits], [1, 2, 4, 8])
        self.assertGreater(th.wait(keys), 0)
        th.clear(keys)
        self.assertEqual(th.wait(keys), 0)


# -- over HTTP -----------------------------------------------------------------------

class AccountsBase(unittest.TestCase):
    env = {"WANDERLOST_PASSWORD": BREAK_GLASS, "WANDERLOST_API_TOKEN": TOKEN}

    def setUp(self):
        p = mock.patch.object(auth, "SCRYPT_N", 2 ** 10)
        p.start()
        self.addCleanup(p.stop)
        self.dir = tempfile.mkdtemp(prefix="wanderlost-test-")
        self.srv = Server(self.dir, **self.env)
        self.csrfs = {}

    def tearDown(self):
        self.srv.stop()
        shutil.rmtree(self.dir, ignore_errors=True)

    def csrf(self, cookie):
        if cookie not in self.csrfs:
            s, d = self.srv.request("GET", "/api/me", headers={"Cookie": cookie})
            self.assertEqual(s, 200, d)
            self.csrfs[cookie] = d["csrf"]
        return self.csrfs[cookie]

    def call(self, cookie, method, path, body=None, headers=None, raw=False):
        """A request as a signed-in browser makes it (with its CSRF token)."""
        h = {}
        if cookie:
            h["Cookie"] = cookie
            if method != "GET":
                h["X-Wanderlost"] = self.csrf(cookie)
        h.update(headers or {})
        return self.srv.request(method, path, body, h, raw=raw)

    def ok(self, cookie, method, path, body=None, status=200):
        s, d = self.call(cookie, method, path, body)
        self.assertEqual(s, status, d)
        return d

    def bootstrap(self, username="fictional-ada", password=PW):
        s, bg, _ = sign_in(self.srv, BREAK_GLASS)
        self.assertEqual(s, 303)
        s, cookie, r = post_through(self.srv, "/setup", {"username": username, "display_name": "Ada Example",
                                                         "password": password, "confirm": password}, cookie=bg)
        self.assertEqual(s, 303)
        self.assertIsNotNone(cookie)
        return cookie

    def add_user(self, admin, username, password=PW, is_admin=False):
        """Create an account and redeem its setup code; the new session cookie."""
        d = self.ok(admin, "POST", "/api/users", {"username": username, "display_name": username.title(),
                                                  "is_admin": is_admin}, 201)
        self.assertNotIn("pw_hash", d["user"])
        s, cookie, r = post_through(self.srv, "/redeem", {"token": d["token"], "password": password, "confirm": password})
        self.assertEqual(s, 303)
        return cookie, d["user"]

    def users_file(self):
        with open(os.path.join(self.dir, "users.json")) as f:
            return json.load(f)


class BootstrapTests(AccountsBase):
    def test_first_admin_exactly_once(self):
        # Signed out, the setup page sends you to sign in with the shared password first.
        s, _, r = self.srv.request("GET", "/setup", raw=True)
        self.assertEqual((s, r.getheader("Location")), (303, "/login"))
        _, bg, _ = sign_in(self.srv, BREAK_GLASS)
        self.assertTrue(self.ok(bg, "GET", "/api/me")["needs_setup"])
        s, _ = self.call(bg, "POST", "/api/users", {"username": "fictional-early"})
        self.assertEqual(s, 409)  # the first account is made at /setup, as an admin
        admin = self.bootstrap()
        users = self.users_file()["users"]
        self.assertEqual([(u["username"], u["is_admin"]) for u in users], [("fictional-ada", True)])
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.dir, "users.json")).st_mode), 0o600)
        me = self.ok(admin, "GET", "/api/me")
        self.assertEqual((me["user"]["kind"], me["user"]["username"], me["needs_setup"]), ("user", "fictional-ada", False))
        # Never again: the page is gone, for everyone.
        for cookie in (admin, sign_in(self.srv, BREAK_GLASS)[1], ""):
            s, _, _ = self.srv.request("GET", "/setup", headers={"Cookie": cookie} if cookie else None, raw=True)
            self.assertEqual(s, 404)
        self.assertEqual(len(self.users_file()["users"]), 1)

    def test_setup_post_after_bootstrap_is_refused(self):
        _, bg, _ = sign_in(self.srv, BREAK_GLASS)
        _, body, r = self.srv.request("GET", "/setup", headers={"Cookie": bg}, raw=True)
        token = re.search(rb'name="form_token" value="([^"]+)"', body).group(1).decode()
        jar = bg + "; " + cookie_value(r, "wl_form")
        self.bootstrap()
        data = urllib.parse.urlencode({"form_token": token, "username": "fictional-mallory",
                                       "password": PW, "confirm": PW}).encode()
        s, _, _ = self.srv.request("POST", "/setup", data, {"Cookie": jar,
                                   "Content-Type": "application/x-www-form-urlencoded"}, raw=True)
        self.assertEqual(s, 404)
        self.assertEqual([u["username"] for u in self.users_file()["users"]], ["fictional-ada"])


class OpenModeBootstrapTests(AccountsBase):
    env = {}

    def test_open_until_the_first_admin_exists(self):
        self.assertEqual(self.srv.request("GET", "/api/trips")[0], 200)
        me = self.srv.request("GET", "/api/me")[1]
        self.assertEqual((me["user"]["kind"], me["csrf"], me["needs_setup"]), ("open", "1", True))
        slug = self.srv.request("POST", "/api/trips", {"name": "Fictional open trip"})[1]["slug"]
        self.assertFalse(os.path.exists(os.path.join(self.dir, "trips", slug, "meta.json")))  # nobody to record yet
        s, admin, r = post_through(self.srv, "/setup", {"username": "fictional-ada", "password": PW, "confirm": PW})
        self.assertEqual(s, 303)
        # Sign-in is now on.
        self.assertEqual(self.srv.request("GET", "/api/trips")[0], 401)
        trips = self.ok(admin, "GET", "/api/trips")["trips"]
        self.assertEqual([(t["slug"], t["access"]) for t in trips], [(slug, "admin")])
        self.assertEqual(self.srv.request("GET", "/setup", raw=True)[0], 404)

    def test_setup_form_needs_its_token(self):
        data = urllib.parse.urlencode({"username": "fictional-mallory", "password": PW, "confirm": PW}).encode()
        s, _, _ = self.srv.request("POST", "/setup", data, {"Content-Type": "application/x-www-form-urlencoded"}, raw=True)
        self.assertEqual(s, 400)  # a cross-site form has no wl_form cookie to echo
        self.assertFalse(os.path.exists(os.path.join(self.dir, "users.json")))


class SessionTests(AccountsBase):
    def setUp(self):
        super().setUp()
        self.admin = self.bootstrap()

    def test_session_id_changes_at_sign_in(self):
        s, first, r = sign_in(self.srv, PW, "fictional-ada")
        self.assertEqual(s, 303)
        set_cookie = r.getheader("Set-Cookie")
        for attr in ("HttpOnly", "SameSite=Lax", "Path=/", "Max-Age=%d" % auth.SESSION_ABSOLUTE):
            self.assertIn(attr, set_cookie)
        self.assertNotIn("Secure", set_cookie)
        # Signing in while holding a cookie (a planted one, say) issues a new
        # ID and ends the old session.
        s, second, r = post_through(self.srv, "/login", {"username": "fictional-ada", "password": PW}, cookie=first)
        self.assertEqual(s, 303)
        self.assertNotEqual(first, second)
        self.assertEqual(self.call(first, "GET", "/api/trips")[0], 401)
        self.assertEqual(self.call(second, "GET", "/api/trips")[0], 200)
        # The same holds for a cookie value the server never issued.
        s, _, r = post_through(self.srv, "/login", {"username": "fictional-ada", "password": PW},
                               cookie="wl_session=planted-by-someone-else")
        self.assertNotEqual(cookie_value(r, "wl_session"), "wl_session=planted-by-someone-else")

    def test_logout_revokes(self):
        self.assertEqual(self.call(self.admin, "GET", "/api/trips")[0], 200)
        # Without the CSRF token the sign-out is refused and the session lives.
        s, _, _ = self.srv.request("POST", "/logout", b"", {"Cookie": self.admin,
                                   "Content-Type": "application/x-www-form-urlencoded"}, raw=True)
        self.assertEqual(s, 403)
        self.assertEqual(self.call(self.admin, "GET", "/api/trips")[0], 200)
        # A GET never signs out (no state-changing GETs).
        self.srv.request("GET", "/logout", headers={"Cookie": self.admin}, raw=True)
        self.assertEqual(self.call(self.admin, "GET", "/api/trips")[0], 200)
        s, _, r = sign_out(self.srv, self.admin)
        self.assertEqual((s, r.getheader("Location")), (303, "/login"))
        self.assertIn("Max-Age=0", r.getheader("Set-Cookie"))
        self.assertEqual(self.call(self.admin, "GET", "/api/trips")[0], 401)

    def test_password_change_revokes_every_session(self):
        _, other = sign_in(self.srv, PW, "fictional-ada")[:2]
        s, d, r = self.call(self.admin, "POST", "/api/me/password", {"current": "wrong-fictional-pw", "new": "x" * 12}, raw=True)
        self.assertEqual(s, 403)
        s, body, r = self.call(self.admin, "POST", "/api/me/password", {"current": PW, "new": "fresh-fictional-pw"}, raw=True)
        self.assertEqual(s, 200, body)
        fresh = cookie_value(r, "wl_session")
        self.assertEqual(json.loads(body)["csrf"], self.srv.request("GET", "/api/me", headers={"Cookie": fresh})[1]["csrf"])
        for old in (self.admin, other):
            self.assertEqual(self.call(old, "GET", "/api/trips")[0], 401)
        self.assertEqual(self.call(fresh, "GET", "/api/trips")[0], 200)
        self.assertIsNone(sign_in(self.srv, PW, "fictional-ada")[1])
        self.assertIsNotNone(sign_in(self.srv, "fresh-fictional-pw", "fictional-ada")[1])

    def test_secure_cookie_over_https(self):
        s, _, r = post_through(self.srv, "/login", {"username": "fictional-ada", "password": PW})
        self.assertNotIn("Secure", r.getheader("Set-Cookie"))
        _, body, r0 = self.srv.request("GET", "/login", headers={"X-Forwarded-Proto": "https"}, raw=True)
        self.assertIn("Secure", r0.getheader("Set-Cookie"))  # the form cookie too
        token = re.search(rb'name="form_token" value="([^"]+)"', body).group(1).decode()
        data = urllib.parse.urlencode({"username": "fictional-ada", "password": PW, "form_token": token}).encode()
        s, _, r = self.srv.request("POST", "/login", data, {"Content-Type": "application/x-www-form-urlencoded",
                                   "Cookie": cookie_value(r0, "wl_form"), "X-Forwarded-Proto": "https"}, raw=True)
        self.assertEqual((s, r.getheader("Location")), (303, "/"))  # 2FA off: signed in on the password
        self.assertIn("; Secure", r.getheader("Set-Cookie"))  # the session cookie
        # (The pending two-step cookie's Secure flag: test_two_factor.py.)

    def test_secure_cookie_setting(self):
        self.srv.stop()
        self.srv = Server(self.dir, WANDERLOST_SECURE_COOKIES="on", **self.env)
        s, _, r = post_through(self.srv, "/login", {"username": "fictional-ada", "password": PW})
        self.assertEqual(s, 303)
        self.assertIn("; Secure", r.getheader("Set-Cookie"))

    def test_sign_in_form_needs_its_token(self):
        data = b"username=fictional-ada&password=" + PW.encode()
        s, _, r = self.srv.request("POST", "/login", data, {"Content-Type": "application/x-www-form-urlencoded"}, raw=True)
        self.assertEqual(s, 400)
        self.assertIsNone(cookie_value(r, "wl_session"))

    def test_restart_signs_everyone_out(self):
        self.srv.stop()
        self.srv = Server(self.dir, **self.env)
        self.assertEqual(self.call(self.admin, "GET", "/api/trips")[0], 401)


class CsrfTests(AccountsBase):
    def setUp(self):
        super().setUp()
        self.admin = self.bootstrap()

    def test_writes_need_the_session_token(self):
        body = {"name": "Fictional CSRF trip"}
        for header in ("", "1", "not-the-token", self.csrf(self.admin) + "x", self.csrf(self.admin)[:-1]):
            s, d = self.srv.request("POST", "/api/trips", body, {"Cookie": self.admin, "X-Wanderlost": header})
            self.assertEqual((s, d.get("code")), (403, "csrf"), header)
        self.assertEqual(self.ok(self.admin, "GET", "/api/trips")["trips"], [])
        self.ok(self.admin, "POST", "/api/trips", body, 201)
        # Another session's token does not do.
        _, other = sign_in(self.srv, PW, "fictional-ada")[:2]
        s, _ = self.srv.request("POST", "/api/trips", body, {"Cookie": self.admin, "X-Wanderlost": self.csrf(other)})
        self.assertEqual(s, 403)

    def test_token_rotates_at_sign_in(self):
        _, a = sign_in(self.srv, PW, "fictional-ada")[:2]
        _, b = sign_in(self.srv, PW, "fictional-ada")[:2]
        self.assertNotEqual(self.csrf(a), self.csrf(b))
        self.assertNotEqual(self.csrf(a), "1")

    def test_bearer_keeps_the_static_header(self):
        auth_h = {"Authorization": "Bearer " + TOKEN}
        s, _ = self.srv.request("POST", "/api/trips", {"name": "Fictional token trip"}, dict(auth_h, **{"X-Wanderlost": "1"}))
        self.assertEqual(s, 201)
        s, _ = self.srv.request("POST", "/api/trips", {"name": "x"}, dict(auth_h, **{"X-Wanderlost": ""}))
        self.assertEqual(s, 403)
        me = self.srv.request("GET", "/api/me", headers=auth_h)[1]
        self.assertEqual((me["user"]["kind"], me["user"]["is_admin"], me["csrf"]), ("api", True, "1"))


class LoginHardeningTests(AccountsBase):
    def setUp(self):
        super().setUp()
        self.admin = self.bootstrap()
        self.bert, self.bert_user = self.add_user(self.admin, "fictional-bert")

    def error_text(self, body):
        return re.search(rb'<p class="login-error"[^>]*>(.*?)</p>', body).group(1)

    def test_generic_failure_message(self):
        texts = set()
        for username, password in (("fictional-bert", "wrong-fictional-pw"), ("fictional-nobody", PW),
                                   ("fictional-nobody", "wrong-fictional-pw")):
            s, body, r = form_post(self.srv, "/login", {"username": username, "password": password})
            self.assertEqual(s, 200)
            self.assertIsNone(cookie_value(r, "wl_session"))
            texts.add(self.error_text(body))
        self.assertEqual(len(texts), 1)

    def test_unknown_usernames_cost_one_verification(self):
        """Structural: the unknown-user, disabled and no-password paths each
        run one scrypt verification (against the dummy hash), like a real
        account, so timing does not tell whether a username exists."""
        d = self.ok(self.admin, "POST", "/api/users", {"username": "fictional-pending"}, 201)  # no password yet
        self.ok(self.admin, "PATCH", "/api/users/" + self.bert_user["id"], {"disabled": True})
        cases = (("fictional-nobody", True), ("fictional-bert", True), ("fictional-pending", True),
                 ("fictional-ada", False))
        for username, dummy in cases:
            with mock.patch("wanderlost.auth.verify_password", wraps=auth.verify_password) as v:
                form_post(self.srv, "/login", {"username": username, "password": "wrong-fictional-pw"})
            self.assertEqual(v.call_count, 1, username)
            self.assertEqual(v.call_args.args[1] == auth.dummy_hash(), dummy, username)
        self.assertTrue(d["token"])

    def test_rate_limit_with_backoff(self):
        for _ in range(auth.THROTTLE_FREE["user"]):
            s, _, _ = form_post(self.srv, "/login", {"username": "fictional-bert", "password": "wrong-fictional-pw"})
            self.assertEqual(s, 200)
        s, _, _ = form_post(self.srv, "/login", {"username": "fictional-bert", "password": "wrong-fictional-pw"})
        self.assertEqual(s, 200)  # the failure that starts the lockout
        # Now even the right password waits, with Retry-After.
        s, body, r = form_post(self.srv, "/login", {"username": "fictional-bert", "password": PW})
        self.assertEqual(s, 429)
        self.assertIsNone(cookie_value(r, "wl_session"))
        self.assertGreaterEqual(int(r.getheader("Retry-After")), 1)
        # Other accounts from the same address are not locked yet.
        self.assertEqual(sign_in(self.srv, PW, "fictional-ada")[0], 303)
        # Usernames are matched ignoring case, so the lock is too.
        self.assertEqual(form_post(self.srv, "/login", {"username": "Fictional-Bert", "password": PW})[0], 429)

    def test_per_address_limit(self):
        app = self.srv.httpd.app
        for _ in range(auth.THROTTLE_FREE["ip"] + 1):
            app.throttle.fail(["ip:127.0.0.1"])
        self.assertEqual(form_post(self.srv, "/login", {"username": "fictional-ada", "password": PW})[0], 429)

    def test_disabled_account_cannot_sign_in_and_its_sessions_die(self):
        self.assertEqual(self.call(self.bert, "GET", "/api/trips")[0], 200)
        self.ok(self.admin, "PATCH", "/api/users/" + self.bert_user["id"], {"disabled": True})
        self.assertEqual(self.call(self.bert, "GET", "/api/trips")[0], 401)
        self.assertIsNone(sign_in(self.srv, PW, "fictional-bert")[1])
        # Disabled by hand in users.json: the next request notices too.
        self.ok(self.admin, "PATCH", "/api/users/" + self.bert_user["id"], {"disabled": False})
        _, bert = sign_in(self.srv, PW, "fictional-bert")[:2]
        data = self.users_file()
        for u in data["users"]:
            if u["id"] == self.bert_user["id"]:
                u["disabled"] = True
        with open(os.path.join(self.dir, "users.json"), "w") as f:
            json.dump(data, f)
        self.assertEqual(self.call(bert, "GET", "/api/trips")[0], 401)

    def test_last_admin_stays(self):
        me = self.ok(self.admin, "GET", "/api/me")["user"]
        for change in ({"disabled": True}, {"is_admin": False}):
            s, _ = self.call(self.admin, "PATCH", "/api/users/" + me["id"], change)
            self.assertEqual(s, 409)


class SetupTokenTests(AccountsBase):
    def setUp(self):
        super().setUp()
        self.admin = self.bootstrap()

    def test_new_account_redeems_once(self):
        d = self.ok(self.admin, "POST", "/api/users", {"username": "fictional-cleo", "display_name": "Cleo"}, 201)
        self.assertFalse(d["user"]["has_password"])
        self.assertIsNone(sign_in(self.srv, "", "fictional-cleo")[1])
        fields = {"token": d["token"], "password": "cleo-fictional-pw", "confirm": "cleo-fictional-pw"}
        s, cleo, r = post_through(self.srv, "/redeem", fields)
        self.assertEqual(s, 303)
        self.assertEqual(self.call(cleo, "GET", "/api/me")[1]["user"]["display_name"], "Cleo")
        s, body, r = form_post(self.srv, "/redeem", dict(fields, password="other-fictional-pw", confirm="other-fictional-pw"))
        self.assertEqual(s, 400)
        self.assertIsNone(cookie_value(r, "wl_session"))
        self.assertIsNone(sign_in(self.srv, "other-fictional-pw", "fictional-cleo")[1])
        self.assertIsNotNone(sign_in(self.srv, "cleo-fictional-pw", "fictional-cleo")[1])

    def test_reset_revokes_and_expires(self):
        bert, user = self.add_user(self.admin, "fictional-bert")
        d = self.ok(self.admin, "POST", "/api/users/%s/reset" % user["id"])
        s, _, r = post_through(self.srv, "/redeem", {"token": d["token"], "password": "reset-fictional-pw",
                                                     "confirm": "reset-fictional-pw"})
        self.assertEqual(s, 303)
        self.assertEqual(self.call(bert, "GET", "/api/trips")[0], 401)  # old sessions end
        self.assertIsNone(sign_in(self.srv, PW, "fictional-bert")[1])
        # An expired code does nothing.
        d = self.ok(self.admin, "POST", "/api/users/%s/reset" % user["id"])
        data = self.users_file()
        data["setup_tokens"][0]["expires_at"] = time.time() - 1
        with open(os.path.join(self.dir, "users.json"), "w") as f:
            json.dump(data, f)
        s, _, _ = form_post(self.srv, "/redeem", {"token": d["token"], "password": "late-fictional-pw",
                                                  "confirm": "late-fictional-pw"})
        self.assertEqual(s, 400)
        self.assertIsNotNone(sign_in(self.srv, "reset-fictional-pw", "fictional-bert")[1])

    def test_no_hash_or_token_digest_in_answers(self):
        self.add_user(self.admin, "fictional-bert")
        for path in ("/api/users", "/api/users/directory", "/api/me"):
            _, body, _ = self.call(self.admin, "GET", path, raw=True)
            self.assertNotIn(b"scrypt$", body, path)
            self.assertNotIn(b"pw_hash", body, path)

    def test_there_is_no_sign_up(self):
        for path in ("/signup", "/register", "/api/signup", "/api/register", "/api/users"):
            s, _, r = self.srv.request("POST", path, {"username": "fictional-mallory", "password": PW}, raw=True)
            self.assertIn((s, r.getheader("Location")), ((401, None), (404, None), (303, "/login")), path)
        self.assertEqual([u["username"] for u in self.users_file()["users"]], ["fictional-ada"])


class BreakGlassTests(AccountsBase):
    def test_works_until_switched_off(self):
        s, bg, _ = sign_in(self.srv, BREAK_GLASS)
        self.assertEqual(s, 303)
        self.assertEqual(self.ok(bg, "GET", "/api/me")["user"]["kind"], "breakglass")
        # Not before an admin account can sign in: nobody could, after.
        s, d = self.call(bg, "PUT", "/api/settings", {"auth": {"break_glass": False}})
        self.assertEqual(s, 409, d)
        admin = self.bootstrap()
        _, bg = sign_in(self.srv, BREAK_GLASS)[:2]
        self.assertEqual(self.ok(bg, "GET", "/api/trips"), {"trips": []})  # still works with accounts
        self.ok(admin, "PUT", "/api/settings", {"auth": {"break_glass": False}})
        self.assertEqual(self.call(bg, "GET", "/api/trips")[0], 401)  # its sessions end
        self.assertIsNone(sign_in(self.srv, BREAK_GLASS)[1])
        _, body, _ = self.srv.request("GET", "/login", raw=True)
        self.assertNotIn(b"shared password", body)
        # The API token is separate and keeps working.
        self.assertEqual(self.srv.request("GET", "/api/trips", headers={"Authorization": "Bearer " + TOKEN})[0], 200)
        self.ok(admin, "PUT", "/api/settings", {"auth": {"break_glass": True}})
        self.assertIsNotNone(sign_in(self.srv, BREAK_GLASS)[1])

    def test_bad_auth_settings_refused(self):
        admin = self.bootstrap()
        for bad in ({"break_glass": "no"}, {"other": True}, "off"):
            self.assertEqual(self.call(admin, "PUT", "/api/settings", {"auth": bad})[0], 400, bad)


class RoleTests(AccountsBase):
    """ada: admin. olive owns the trip; ed edits; vic views; nora has no access."""

    def setUp(self):
        super().setUp()
        self.admin = self.bootstrap()
        self.olive, self.olive_u = self.add_user(self.admin, "fictional-olive")
        self.ed, self.ed_u = self.add_user(self.admin, "fictional-ed")
        self.vic, self.vic_u = self.add_user(self.admin, "fictional-vic")
        self.nora, self.nora_u = self.add_user(self.admin, "fictional-nora")
        self.trip = self.ok(self.olive, "POST", "/api/trips", {"name": "Fictional shared trip"}, 201)
        self.slug = self.trip["slug"]
        self.ok(self.olive, "PUT", self.t("/access"), {"user_id": self.ed_u["id"], "role": "editor"})
        self.ok(self.olive, "PUT", self.t("/access"), {"user_id": self.vic_u["id"], "role": "viewer"})
        q = urllib.parse.urlencode({"role": "attachment", "target": "trip", "name": "fictional.png"})
        d = self.ok(self.olive, "POST", self.t("/upload?" + q), PNG, 201)
        self.file = "/files/%s/%s" % (self.slug, d["item"]["file"])

    def t(self, rest=""):
        return "/api/trips/" + self.slug + rest

    def status(self, cookie, method, path, body=None):
        return self.call(cookie, method, path, body, raw=True)[0]

    def meta(self):
        with open(os.path.join(self.dir, "trips", self.slug, "meta.json")) as f:
            return json.load(f)

    def test_meta_shape(self):
        self.assertEqual(self.meta(), {"owner_id": self.olive_u["id"], "deleted_at": None, "deleted_by": None,
                                       "acl": {self.ed_u["id"]: "editor", self.vic_u["id"]: "viewer"}})

    def test_viewer_reads_but_cannot_write(self):
        for path in (self.t(), self.t("/export"), self.t("/calendar.ics"), self.t("/access"), self.t("/activity"), self.file):
            self.assertEqual(self.status(self.vic, "GET", path), 200, path)
        q = urllib.parse.urlencode({"role": "attachment", "target": "trip", "name": "x.png"})
        for method, path, body in (("PATCH", self.t(), {"name": "Changed"}), ("POST", self.t("/days"), {}),
                                   ("POST", self.t("/checklist"), {"label": "x"}),
                                   ("POST", self.t("/upload?" + q), PNG), ("POST", self.t("/shift-dates"), {"days": 1}),
                                   ("POST", self.t("/fetch-photos"), None), ("DELETE", self.t(), None),
                                   ("PUT", self.t("/access"), {"user_id": self.nora_u["id"], "role": "viewer"})):
            self.assertEqual(self.status(self.vic, method, path, body), 403, (method, path))
        self.assertEqual(self.ok(self.olive, "GET", self.t())["name"], "Fictional shared trip")
        self.assertEqual(len(os.listdir(os.path.join(self.dir, "trips", self.slug, "attachments"))), 1)

    def test_editor_edits_but_cannot_share_delete_or_transfer(self):
        self.ok(self.ed, "PATCH", self.t(), {"summary": "Edited by the editor"})
        day = self.ok(self.ed, "POST", self.t("/days"), {"title": "Day one"}, 201)["item"]
        self.ok(self.ed, "PATCH", self.t("/items/" + day["id"]), {"title": "Day 1"})
        for method, path, body in (("PUT", self.t("/access"), {"user_id": self.nora_u["id"], "role": "viewer"}),
                                   ("PUT", self.t("/access"), {"user_id": self.vic_u["id"], "role": "editor"}),
                                   ("PUT", self.t("/access"), {"user_id": self.vic_u["id"], "role": None}),
                                   ("DELETE", self.t(), None),
                                   ("POST", self.t("/transfer"), {"user_id": self.ed_u["id"]})):
            self.assertEqual(self.status(self.ed, method, path, body), 403, (method, path, body))
        self.assertEqual(self.meta()["owner_id"], self.olive_u["id"])
        self.assertEqual(self.meta()["acl"][self.vic_u["id"]], "viewer")
        self.assertTrue(os.path.isdir(os.path.join(self.dir, "trips", self.slug)))

    def test_no_access_means_not_found(self):
        missing = "/api/trips/fictional-no-such-trip"
        for path in (self.t(), self.t("/export"), self.t("/calendar.ics"), self.t("/access"), self.t("/activity")):
            s, d = self.call(self.nora, "GET", path)
            self.assertEqual(s, 404, path)
            self.assertEqual(d, self.call(self.nora, "GET", missing + path[len(self.t()):])[1])  # indistinguishable
        s, body, _ = self.call(self.nora, "GET", self.file, raw=True)
        self.assertEqual(s, 404)
        self.assertNotIn(PNG, body)
        for method, path, body in (("PATCH", self.t(), {"name": "x"}), ("DELETE", self.t(), None),
                                   ("POST", self.t("/leave"), None),
                                   ("PUT", self.t("/access"), {"user_id": self.nora_u["id"], "role": "editor"})):
            self.assertEqual(self.status(self.nora, method, path, body), 404, (method, path))
        self.assertEqual(self.ok(self.nora, "GET", "/api/trips"), {"trips": []})
        self.assertEqual(self.ok(self.nora, "GET", "/api/search?q=Fictional")["trips"], [])
        self.assertEqual(len(self.ok(self.ed, "GET", "/api/search?q=Fictional")["trips"]), 1)

    def test_trips_list_filtering(self):
        mine = self.ok(self.nora, "POST", "/api/trips", {"name": "Fictional private trip"}, 201)["slug"]
        seen = lambda c: [(t["slug"], t["access"]) for t in self.ok(c, "GET", "/api/trips")["trips"]]  # noqa: E731
        self.assertEqual(seen(self.olive), [(self.slug, "owner")])
        self.assertEqual(seen(self.ed), [(self.slug, "editor")])
        self.assertEqual(seen(self.vic), [(self.slug, "viewer")])
        self.assertEqual(seen(self.nora), [(mine, "owner")])
        self.assertEqual(sorted(seen(self.admin)), sorted([(self.slug, "admin"), (mine, "admin")]))

    def test_admin_access_is_recorded_as_admin(self):
        self.assertEqual(self.ok(self.admin, "GET", self.t("/access"))["role"], "admin")
        self.ok(self.admin, "PATCH", self.t(), {"summary": "Admin edit"})
        me = self.ok(self.admin, "GET", "/api/me")["user"]["id"]
        last = self.ok(self.admin, "GET", self.t("/activity"))["activity"][-1]
        self.assertEqual((last["user_id"], last["action"], last["field"]), (me, "update", "summary"))
        self.assertEqual(self.meta()["owner_id"], self.olive_u["id"])  # an admin's edit does not take ownership
        self.assertEqual(self.status(self.admin, "GET", self.file), 200)
        self.assertEqual(self.srv.request("GET", self.file, headers={"Authorization": "Bearer " + TOKEN}, raw=True)[0], 200)

    def test_admin_only_routes(self):
        for method, path, body in (("GET", "/api/users", None), ("POST", "/api/users", {"username": "fictional-x"}),
                                   ("PATCH", "/api/users/" + self.ed_u["id"], {"is_admin": True}),
                                   ("POST", "/api/users/%s/reset" % self.ed_u["id"], None),
                                   ("PUT", "/api/settings", {"theme": {"mode": "dark"}}),
                                   ("POST", "/api/settings/categories/rename", {"from": "food", "to": "meals"}),
                                   ("GET", "/api/backup", None), ("GET", "/api/jobs", None),
                                   ("POST", "/api/jobs/fx-refresh/run", None), ("POST", "/api/fx/refresh", None),
                                   ("GET", "/api/immich/albums", None)):
            self.assertEqual(self.status(self.olive, method, path, body), 403, (method, path))
        self.assertFalse(self.ok(self.admin, "GET", "/api/users/" + "directory")["users"] == [])
        names = [u["username"] for u in self.ok(self.vic, "GET", "/api/users/directory")["users"]]
        self.assertIn("fictional-nora", names)
        self.assertEqual(self.status(self.olive, "GET", "/api/settings"), 200)

    def test_share_changes_apply_on_the_next_request(self):
        self.ok(self.olive, "PUT", self.t("/access"), {"user_id": self.nora_u["id"], "role": "viewer"})
        self.assertEqual(self.status(self.nora, "GET", self.t()), 200)
        self.ok(self.olive, "PUT", self.t("/access"), {"user_id": self.vic_u["id"], "role": "editor"})
        self.ok(self.vic, "PATCH", self.t(), {"summary": "Now an editor"})
        self.ok(self.olive, "PUT", self.t("/access"), {"user_id": self.vic_u["id"], "role": None})
        self.assertEqual(self.status(self.vic, "GET", self.t()), 404)
        for bad in ({"user_id": "u-nobody", "role": "viewer"}, {"user_id": self.nora_u["id"], "role": "owner"},
                    {"user_id": self.olive_u["id"], "role": "viewer"}, {"role": "viewer"}):
            self.assertEqual(self.status(self.olive, "PUT", self.t("/access"), bad), 400, bad)
        acts = [a["action"] for a in self.ok(self.olive, "GET", self.t("/activity"))["activity"]]
        self.assertIn("share", acts)

    def test_transfer_ownership(self):
        self.ok(self.olive, "POST", self.t("/transfer"), {"user_id": self.ed_u["id"]})
        meta = self.meta()
        self.assertEqual(meta["owner_id"], self.ed_u["id"])
        self.assertEqual(meta["acl"][self.olive_u["id"]], "editor")  # the old owner keeps editing
        self.assertNotIn(self.ed_u["id"], meta["acl"])
        self.assertEqual(self.status(self.olive, "PUT", self.t("/access"), {"user_id": self.nora_u["id"], "role": "viewer"}), 403)
        self.assertEqual(self.status(self.olive, "DELETE", self.t()), 403)
        self.ok(self.ed, "PUT", self.t("/access"), {"user_id": self.nora_u["id"], "role": "viewer"})

    def test_leaving_removes_only_your_own_entry(self):
        self.ok(self.vic, "POST", self.t("/leave"))
        self.assertEqual(self.status(self.vic, "GET", self.t()), 404)
        self.assertNotIn(self.vic_u["id"], self.meta()["acl"])
        self.assertEqual(self.status(self.ed, "GET", self.t()), 200)
        self.assertEqual(self.status(self.olive, "POST", self.t("/leave")), 400)  # an owner transfers or deletes
        self.assertTrue(os.path.isfile(os.path.join(self.dir, "trips", self.slug, "trip.json")))
        # A GET on the route changes nothing.
        self.assertIn(self.status(self.ed, "GET", self.t("/leave")), (404, 405))
        self.assertIn(self.ed_u["id"], self.meta()["acl"])

    def test_soft_delete_by_the_owner(self):
        self.ok(self.olive, "DELETE", self.t())
        self.assertFalse(os.path.exists(os.path.join(self.dir, "trips", self.slug)))
        trash = os.path.join(self.dir, ".trash")
        (folder,) = os.listdir(trash)
        with open(os.path.join(trash, folder, "meta.json")) as f:
            meta = json.load(f)
        self.assertEqual(meta["deleted_by"], self.olive_u["id"])
        self.assertTrue(meta["deleted_at"])
        self.assertEqual(self.status(self.ed, "GET", self.t()), 404)

    def test_activity_log(self):
        day = self.ok(self.ed, "POST", self.t("/days"), {"title": "Arrival"}, 201)["item"]
        entry = self.ok(self.ed, "POST", self.t("/days/%s/entries" % day["id"]), {"title": "Old name"}, 201)["item"]
        self.ok(self.ed, "PATCH", self.t("/items/" + entry["id"]), {"title": "New name"})
        self.ok(self.ed, "PATCH", self.t("/items/" + entry["id"]), {"title": "New name"})  # no change: no line
        self.ok(self.ed, "PATCH", self.t("/items/" + entry["id"]), {"title": "Newer", "notes": "Fictional note"})
        self.ok(self.ed, "DELETE", self.t("/items/" + entry["id"]))
        with open(os.path.join(self.dir, "trips", self.slug, "activity.jsonl")) as f:
            lines = [json.loads(x) for x in f]
        for rec in lines:
            # U3: a field save's line also carries the record's new version.
            keys = ["ts", "user_id", "action", "record_id", "field", "old", "new"]
            self.assertEqual(list(rec), keys + ["version"] if rec["action"] == "update" else keys)
        mine = [r for r in lines if r["user_id"] == self.ed_u["id"]]
        self.assertEqual([(r["action"], r["record_id"], r["field"]) for r in mine],
                         [("create", day["id"], "day"), ("create", entry["id"], "entry"),
                          ("update", entry["id"], "title"), ("update", entry["id"], None),
                          ("delete", entry["id"], "entry")])
        self.assertEqual((mine[2]["old"], mine[2]["new"]), ("Old name", "New name"))
        self.assertEqual(mine[3]["old"], {"title": "New name", "notes": ""})
        self.assertEqual(mine[3]["new"], {"title": "Newer", "notes": "Fictional note"})

    def test_import_and_sample_belong_to_the_importer(self):
        s, body, _ = self.call(self.olive, "GET", self.t("/export"), raw=True)
        self.assertEqual(s, 200)
        d = self.ok(self.nora, "POST", "/api/import", body, 201)
        with open(os.path.join(self.dir, "trips", d["trip"]["slug"], "meta.json")) as f:
            self.assertEqual(json.load(f)["owner_id"], self.nora_u["id"])
        self.assertEqual(self.status(self.olive, "GET", "/api/trips/" + d["trip"]["slug"]), 404)
        sample = self.ok(self.vic, "POST", "/api/sample", None, 201)["slug"]
        self.assertEqual([t["access"] for t in self.ok(self.vic, "GET", "/api/trips")["trips"] if t["slug"] == sample], ["owner"])


class UpgradeTests(AccountsBase):
    """Trips made before accounts have no meta.json: the first admin owns
    them, and the file is written on the trip's next save, not in bulk."""

    def test_lazy_meta(self):
        auth_h = {"Authorization": "Bearer " + TOKEN}
        slugs = [self.srv.request("POST", "/api/trips", {"name": "Fictional old trip %d" % i}, auth_h)[1]["slug"]
                 for i in (1, 2)]
        for slug in slugs:
            self.assertFalse(os.path.exists(os.path.join(self.dir, "trips", slug, "meta.json")))
        admin = self.bootstrap()
        bert, _ = self.add_user(admin, "fictional-bert")
        self.assertEqual(self.ok(bert, "GET", "/api/trips")["trips"], [])
        self.assertEqual([t["access"] for t in self.ok(admin, "GET", "/api/trips")["trips"]], ["admin", "admin"])
        for slug in slugs:
            self.assertFalse(os.path.exists(os.path.join(self.dir, "trips", slug, "meta.json")))  # reading writes nothing
        self.ok(admin, "PATCH", "/api/trips/" + slugs[0], {"summary": "First save after the upgrade"})
        with open(os.path.join(self.dir, "trips", slugs[0], "meta.json")) as f:
            self.assertEqual(json.load(f)["owner_id"], self.users_file()["users"][0]["id"])
        self.assertFalse(os.path.exists(os.path.join(self.dir, "trips", slugs[1], "meta.json")))

    def test_hand_edited_meta_is_lenient_but_broken_meta_is_closed(self):
        admin = self.bootstrap()
        bert, bert_u = self.add_user(admin, "fictional-bert")
        slug = self.ok(admin, "POST", "/api/trips", {"name": "Fictional hand-edited"}, 201)["slug"]
        path = os.path.join(self.dir, "trips", slug, "meta.json")
        with open(path, "w") as f:
            json.dump({"owner_id": None, "acl": {bert_u["id"]: "superuser", "": "viewer"}, "note": "kept"}, f)
        self.assertEqual(self.status(bert, "GET", "/api/trips/" + slug), 404)  # unknown role: no access
        with open(path, "w") as f:
            f.write("{broken")
        self.assertEqual(self.status(bert, "GET", "/api/trips/" + slug), 404)  # unreadable: closed, and not revealed
        self.assertEqual(self.ok(bert, "GET", "/api/trips")["trips"], [])
        self.assertEqual(self.status(admin, "GET", "/api/trips/" + slug), 200)

    def status(self, cookie, method, path, body=None):
        return self.call(cookie, method, path, body, raw=True)[0]


if __name__ == "__main__":
    unittest.main()
