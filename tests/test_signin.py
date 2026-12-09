"""Sign-in: OpenID Connect against a stub provider, LAN-only password
sign-in, and the TOTP second step. Every identity here is fictional; the
provider is a small HTTP server run by the test on 127.0.0.1."""

import base64
import hashlib
import json
import os
import random
import re
import secrets
import threading
import time
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from tests.test_accounts import BREAK_GLASS, PW, AccountsBase
from tests.test_app import cookie_value, form_post, require_two_factor, sign_in, two_factor_code
from wanderlost import auth, oidc, totp

CLIENT_ID = "wanderlost-test"
CLIENT_SECRET = "fictional-client-secret-0123456789"
REDIRECT = "https://wanderlost.example.test/oidc/callback"
PUBLIC = {"X-Forwarded-For": "203.0.113.7"}  # through a local proxy, from a public address


# -- a test RSA key (pure Python; made once) -------------------------------------------

def _probable_prime(bits, rng):
    small = [p for p in range(3, 2000, 2) if all(p % q for q in range(3, int(p ** .5) + 1, 2))]
    while True:
        n = rng.getrandbits(bits) | (1 << (bits - 1)) | (1 << (bits - 2)) | 1
        if any(n % p == 0 for p in small):
            continue
        d, r = n - 1, 0
        while d % 2 == 0:
            d, r = d // 2, r + 1
        for _ in range(24):
            x = pow(rng.randrange(2, n - 2), d, n)
            if x in (1, n - 1):
                continue
            for _ in range(r - 1):
                x = pow(x, 2, n)
                if x == n - 1:
                    break
            else:
                break
        else:
            return n


_KEYS = {}


def rsa_key(name="main", bits=2048):
    """(n, e, d) for a test key; deterministic per name, cached."""
    if name not in _KEYS:
        rng = random.Random("wanderlost-test-key-" + name)
        e = 65537
        while True:
            p, q = _probable_prime(bits // 2, rng), _probable_prime(bits // 2, rng)
            phi = (p - 1) * (q - 1)
            if p != q and phi % e and (p * q).bit_length() == bits:
                break
        _KEYS[name] = (p * q, e, pow(e, -1, phi))
    return _KEYS[name]


def b64u(data):
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def jwk(name, kid):
    n, e, _ = rsa_key(name)
    return {"kty": "RSA", "use": "sig", "alg": "RS256", "kid": kid,
            "n": b64u(n.to_bytes((n.bit_length() + 7) // 8, "big")), "e": b64u(e.to_bytes(3, "big"))}


def sign_jwt(claims, key="main", kid="k1", alg="RS256"):
    header = {"alg": alg, "typ": "JWT"}
    if kid is not None:
        header["kid"] = kid
    signing_input = (b64u(json.dumps(header).encode()) + "." + b64u(json.dumps(claims).encode())).encode()
    if alg == "none":
        return signing_input.decode() + "."
    n, _, d = rsa_key(key)
    k = (n.bit_length() + 7) // 8
    hname, prefix = oidc.DIGEST_INFO[alg]
    t = prefix + hashlib.new(hname, signing_input).digest()
    em = b"\x00\x01" + b"\xff" * (k - len(t) - 3) + b"\x00" + t
    sig = pow(int.from_bytes(em, "big"), d, n).to_bytes(k, "big")
    return signing_input.decode() + "." + b64u(sig)


# -- the stub provider -------------------------------------------------------------------

class Provider:
    """Discovery, JWKS, token and userinfo endpoints. The test plays the
    browser at the authorization endpoint: issue() stands in for the person
    signing in there and returns the code the provider would send back."""

    def __init__(self):
        self.codes, self.tokens = {}, {}
        self.calls = []
        self.id_overrides, self.userinfo_overrides = {}, {}
        self.sign_with, self.kid, self.alg = "main", "k1", "RS256"
        provider = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def reply(self, status, obj):
                body = json.dumps(obj).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                provider.calls.append(("GET", self.path))
                if self.path == "/.well-known/openid-configuration":
                    return self.reply(200, provider.discovery())
                if self.path == "/jwks":
                    return self.reply(200, {"keys": [jwk("main", "k1"), jwk("other", "k2")]})
                if self.path == "/userinfo":
                    tok = (self.headers.get("Authorization") or "").partition(" ")[2]
                    if tok not in provider.tokens:
                        return self.reply(401, {"error": "invalid_token"})
                    return self.reply(200, dict(provider.tokens[tok], **provider.userinfo_overrides))
                self.reply(404, {})

            def do_POST(self):
                provider.calls.append(("POST", self.path))
                form = dict(urllib.parse.parse_qsl(self.rfile.read(int(self.headers["Content-Length"])).decode()))
                if self.path != "/token":
                    return self.reply(404, {})
                want = "Basic " + base64.b64encode(("%s:%s" % (CLIENT_ID, CLIENT_SECRET)).encode()).decode()
                if self.headers.get("Authorization") != want:
                    return self.reply(401, {"error": "invalid_client"})
                rec = provider.codes.pop(form.get("code"), None)
                if not rec or form.get("grant_type") != "authorization_code" \
                        or form.get("redirect_uri") != rec["redirect_uri"] \
                        or b64u(hashlib.sha256(form.get("code_verifier", "").encode()).digest()) != rec["challenge"]:
                    return self.reply(400, {"error": "invalid_grant"})
                now = int(time.time())
                claims = {"iss": provider.issuer, "aud": [CLIENT_ID], "sub": rec["sub"], "iat": now,
                          "exp": now + 300, "nonce": rec["nonce"], "auth_time": now}
                claims.update(provider.id_overrides)
                access = secrets.token_urlsafe(16)
                provider.tokens[access] = dict(rec["profile"], sub=rec["sub"])
                self.reply(200, {"access_token": access, "token_type": "Bearer", "expires_in": 300,
                                 "id_token": sign_jwt(claims, provider.sign_with, provider.kid, provider.alg)})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.issuer = "http://127.0.0.1:%d" % self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    def discovery(self):
        i = self.issuer
        return {"issuer": i, "authorization_endpoint": i + "/authorize", "token_endpoint": i + "/token",
                "userinfo_endpoint": i + "/userinfo", "jwks_uri": i + "/jwks",
                "id_token_signing_alg_values_supported": ["RS256"]}

    def issue(self, auth_url, sub, **profile):
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(auth_url).query))
        assert q["client_id"] == CLIENT_ID and q["response_type"] == "code" and "openid" in q["scope"].split()
        assert q["code_challenge_method"] == "S256"
        code = secrets.token_urlsafe(16)
        self.codes[code] = {"sub": sub, "nonce": q["nonce"], "redirect_uri": q["redirect_uri"],
                            "challenge": q["code_challenge"], "profile": profile}
        return code, q

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class OIDCBase(AccountsBase):
    """A server with OIDC on (against the stub) and the shared password."""

    @classmethod
    def setUpClass(cls):
        rsa_key("main")
        rsa_key("other")

    def setUp(self):
        self.provider = Provider()
        self.addCleanup(self.provider.stop)
        self.env = dict(AccountsBase.env, WANDERLOST_OIDC_ISSUER=self.provider.issuer,
                        WANDERLOST_OIDC_CLIENT_ID=CLIENT_ID, WANDERLOST_OIDC_SECRET=CLIENT_SECRET,
                        WANDERLOST_OIDC_REDIRECT_URI=REDIRECT + ",http://127.0.0.1:1/oidc/callback")
        super().setUp()

    def start(self, headers=None):
        s, _, r = self.srv.request("GET", "/oidc/start", headers=headers, raw=True)
        self.assertEqual(s, 303)
        return r.getheader("Location"), cookie_value(r, "wl_oidc")

    def callback(self, query, cookie, headers=None):
        h = {"Cookie": cookie} if cookie else {}
        h.update(headers or {})
        return self.srv.request("GET", "/oidc/callback?" + urllib.parse.urlencode(query), headers=h, raw=True)

    def oidc_sign_in(self, sub, headers=None, **profile):
        """The whole round trip; (status, session cookie or None, body)."""
        url, state_cookie = self.start(headers)
        code, q = self.provider.issue(url, sub, **profile)
        s, body, r = self.callback({"state": q["state"], "code": code}, state_cookie, headers)
        return s, cookie_value(r, "wl_session"), body

    def user(self, username):
        return next((u for u in self.users_file()["users"] if u["username"] == username), None)


# -- OIDC ------------------------------------------------------------------------------------

class OIDCFlowTests(OIDCBase):
    def setUp(self):
        super().setUp()
        self.admin = self.bootstrap("fictional-ada")

    def test_login_page_offers_authelia(self):
        _, body, _ = self.srv.request("GET", "/login", raw=True)
        self.assertIn(b'href="/oidc/start"', body)
        self.assertIn(b"Sign in with Authelia", body)
        self.assertIn(b'name="password"', body)  # this request is local

    def test_auto_create_then_resolve_by_sub(self):
        s, cookie, body = self.oidc_sign_in("sub-cleo-1", preferred_username="fictional-cleo",
                                            email="Cleo@Example.org", email_verified=True, name="Cleo Example")
        self.assertEqual(s, 303, body)
        me = self.ok(cookie, "GET", "/api/me")
        self.assertEqual((me["user"]["username"], me["user"]["is_admin"], me["sign_in_method"]),
                         ("fictional-cleo", False, "oidc"))
        u = self.user("fictional-cleo")
        self.assertEqual((u["pw_hash"], u["email"], u["display_name"], u["oidc_sub"], u["oidc_issuer"]),
                         ("", "cleo@example.org", "Cleo Example", "sub-cleo-1", self.provider.issuer))
        self.assertNotIn("totp_secret", u)  # OIDC sign-ins never meet the local 2FA
        # Later sign-ins resolve by sub, even if the profile changed upstream.
        s, again, _ = self.oidc_sign_in("sub-cleo-1", preferred_username="cleo-renamed", email="new@example.org")
        self.assertEqual(s, 303)
        self.assertEqual(self.ok(again, "GET", "/api/me")["user"]["username"], "fictional-cleo")
        self.assertEqual(len(self.users_file()["users"]), 2)

    def test_link_by_username_keeps_admin(self):
        s, cookie, _ = self.oidc_sign_in("sub-ada", preferred_username="fictional-ada", email="ada@example.org")
        self.assertEqual(s, 303)
        users = self.users_file()["users"]
        self.assertEqual(len(users), 1)  # linked, not duplicated
        self.assertEqual((users[0]["oidc_sub"], users[0]["is_admin"], users[0]["email"]),
                         ("sub-ada", True, "ada@example.org"))
        self.assertTrue(self.ok(cookie, "GET", "/api/me")["user"]["is_admin"])

    def test_link_by_email(self):
        _, bea = self.add_user(self.admin, "fictional-bea")
        self.ok(self.admin, "PATCH", "/api/users/" + bea["id"], {"email": "Bea@Example.org"})
        s, cookie, _ = self.oidc_sign_in("sub-bea", preferred_username="beatrice-upstream",
                                         email="bea@example.org", email_verified=True)
        self.assertEqual(s, 303)
        self.assertEqual(self.ok(cookie, "GET", "/api/me")["user"]["id"], bea["id"])
        self.assertEqual(self.user("fictional-bea")["oidc_sub"], "sub-bea")
        self.assertIsNone(self.user("beatrice-upstream"))

    def test_unverified_email_does_not_link(self):
        _, bea = self.add_user(self.admin, "fictional-bea")
        self.ok(self.admin, "PATCH", "/api/users/" + bea["id"], {"email": "bea@example.org"})
        s, cookie, _ = self.oidc_sign_in("sub-mallory", preferred_username="fictional-mallory",
                                         email="bea@example.org", email_verified=False)
        self.assertEqual(s, 303)
        self.assertNotIn("oidc_sub", self.user("fictional-bea"))
        self.assertEqual(self.ok(cookie, "GET", "/api/me")["user"]["username"], "fictional-mallory")

    def test_ambiguous_match_links_nothing(self):
        _, bea = self.add_user(self.admin, "fictional-bea")
        self.ok(self.admin, "PATCH", "/api/users/" + bea["id"], {"email": "bea@example.org"})
        s, cookie, body = self.oidc_sign_in("sub-x", preferred_username="fictional-ada", email="bea@example.org")
        self.assertEqual(s, 409)
        self.assertIsNone(cookie)
        self.assertFalse(any(u.get("oidc_sub") for u in self.users_file()["users"]))

    def test_already_linked_account_is_not_relinked(self):
        self.assertEqual(self.oidc_sign_in("sub-ada", preferred_username="fictional-ada")[0], 303)
        s, cookie, _ = self.oidc_sign_in("sub-impostor", preferred_username="fictional-ada")
        self.assertEqual((s, cookie), (409, None))
        self.assertEqual(self.user("fictional-ada")["oidc_sub"], "sub-ada")

    def test_disabled_account_refused(self):
        _, bea = self.add_user(self.admin, "fictional-bea")
        self.ok(self.admin, "PATCH", "/api/users/" + bea["id"], {"disabled": True})
        s, cookie, _ = self.oidc_sign_in("sub-bea", preferred_username="fictional-bea")
        self.assertEqual((s, cookie), (403, None))

    def test_works_from_a_public_address(self):
        s, cookie, _ = self.oidc_sign_in("sub-ada", headers=PUBLIC, preferred_username="fictional-ada")
        self.assertEqual(s, 303)
        self.assertEqual(self.call(cookie, "GET", "/api/trips", headers=PUBLIC)[0], 200)

    def test_client_secret_basic_and_pkce_used(self):
        self.assertEqual(self.oidc_sign_in("sub-ada", preferred_username="fictional-ada")[0], 303)
        self.assertIn(("POST", "/token"), self.provider.calls)  # the stub checks Basic auth and the verifier
        self.assertIn(("GET", "/userinfo"), self.provider.calls)

    def test_redirect_uri_follows_the_host_among_configured_ones(self):
        url, _ = self.start({"Host": "wanderlost.example.test"})
        self.assertEqual(dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))["redirect_uri"], REDIRECT)
        url, _ = self.start({"Host": "evil.example.test"})
        self.assertEqual(dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))["redirect_uri"], REDIRECT)

    def test_code_and_state_kept_out_of_the_log(self):
        import io
        import sys
        url, state_cookie = self.start()
        code, q = self.provider.issue(url, "sub-ada", preferred_username="fictional-ada")
        buf = io.StringIO()
        env = {k: v for k, v in os.environ.items() if k != "WANDERLOST_QUIET"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(sys, "stderr", buf):
            self.assertEqual(self.callback({"state": q["state"], "code": code}, state_cookie)[0], 303)
        log = buf.getvalue()
        self.assertIn("/oidc/callback?state=…&code=…", log)
        self.assertNotIn(code, log)
        self.assertNotIn(q["state"], log)

    def test_state_cookie_attributes(self):
        _, _, r = self.srv.request("GET", "/oidc/start", raw=True)
        c = r.getheader("Set-Cookie")
        for attr in ("HttpOnly", "SameSite=Lax", "Max-Age=%d" % oidc.PENDING_TTL):
            self.assertIn(attr, c)


class OIDCRejectionTests(OIDCBase):
    """Every check that must fail closed."""

    def setUp(self):
        super().setUp()
        self.admin = self.bootstrap("fictional-ada")

    def assert_refused(self, s, cookie, status=None):
        self.assertIsNone(cookie)
        if status:
            self.assertEqual(s, status)
        self.assertFalse(any(u.get("oidc_sub") for u in self.users_file()["users"]))

    def test_state_must_match_this_browser(self):
        url, state_cookie = self.start()
        code, q = self.provider.issue(url, "sub-ada", preferred_username="fictional-ada")
        # No cookie (a link planted in someone else's browser).
        s, _, r = self.callback({"state": q["state"], "code": code}, "")
        self.assert_refused(s, cookie_value(r, "wl_session"), 400)
        # And the state is burned by that attempt.
        s, _, r = self.callback({"state": q["state"], "code": code}, state_cookie)
        self.assert_refused(s, cookie_value(r, "wl_session"), 400)

    def test_wrong_or_missing_state(self):
        url, state_cookie = self.start()
        code, q = self.provider.issue(url, "sub-ada", preferred_username="fictional-ada")
        for query in ({"state": "x" + q["state"], "code": code}, {"code": code}):
            s, _, r = self.callback(query, state_cookie)
            self.assert_refused(s, cookie_value(r, "wl_session"), 400)

    def test_state_is_single_use(self):
        url, state_cookie = self.start()
        code, q = self.provider.issue(url, "sub-ada", preferred_username="fictional-ada")
        s, _, r = self.callback({"state": q["state"], "code": code}, state_cookie)
        self.assertEqual(s, 303)
        code2, _ = self.provider.issue(url, "sub-ada", preferred_username="fictional-ada")
        s, _, r = self.callback({"state": q["state"], "code": code2}, state_cookie)
        self.assertEqual(s, 400)
        self.assertIsNone(cookie_value(r, "wl_session"))

    def test_expired_state(self):
        url, state_cookie = self.start()
        code, q = self.provider.issue(url, "sub-ada", preferred_username="fictional-ada")
        later = time.time() + oidc.PENDING_TTL + 5
        with mock.patch("wanderlost.oidc.time.time", lambda: later):
            s, _, r = self.callback({"state": q["state"], "code": code}, state_cookie)
        self.assert_refused(s, cookie_value(r, "wl_session"), 400)

    def check_override(self, **claims):
        self.provider.id_overrides = claims
        s, cookie, _ = self.oidc_sign_in("sub-ada", preferred_username="fictional-ada")
        self.assert_refused(s, cookie, 502)

    def test_nonce_mismatch(self):
        self.check_override(nonce="not-the-nonce")

    def test_wrong_issuer(self):
        self.check_override(iss="https://evil.example.test")

    def test_wrong_audience(self):
        self.check_override(aud=["someone-else"])

    def test_extra_audience_needs_azp(self):
        self.check_override(aud=[CLIENT_ID, "someone-else"])

    def test_expired_token(self):
        self.check_override(exp=int(time.time()) - 3600, iat=int(time.time()) - 7200)

    def test_issued_in_the_future(self):
        self.check_override(iat=int(time.time()) + 3600)

    def test_signed_by_another_key(self):
        self.provider.sign_with = "other"  # signed by k2's private key but labelled k1
        s, cookie, _ = self.oidc_sign_in("sub-ada", preferred_username="fictional-ada")
        self.assert_refused(s, cookie, 502)

    def test_alg_none_refused(self):
        self.provider.alg = "none"
        s, cookie, _ = self.oidc_sign_in("sub-ada", preferred_username="fictional-ada")
        self.assert_refused(s, cookie, 502)

    def test_userinfo_sub_must_match(self):
        self.provider.userinfo_overrides = {"sub": "someone-else"}
        s, cookie, _ = self.oidc_sign_in("sub-ada", preferred_username="fictional-ada")
        self.assert_refused(s, cookie, 502)

    def test_provider_error_answer(self):
        url, state_cookie = self.start()
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        s, _, r = self.callback({"state": q["state"], "error": "access_denied"}, state_cookie)
        self.assert_refused(s, cookie_value(r, "wl_session"), 400)

    def test_forged_code(self):
        url, state_cookie = self.start()
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        s, _, r = self.callback({"state": q["state"], "code": "made-up"}, state_cookie)
        self.assert_refused(s, cookie_value(r, "wl_session"), 502)

    def test_no_accounts_yet_creates_nothing(self):
        from tests.test_app import Server
        from wanderlost import setupgate
        self.srv.stop()
        os.remove(os.path.join(self.dir, "users.json"))
        # Audit M2: users.json lost after setup (the marker is there): every
        # request is refused, OIDC included, before any sign-in can start.
        self.srv = Server(self.dir, rearm=False, **self.env)
        s, _, r = self.srv.request("GET", "/oidc/start", raw=True)
        self.assertEqual((s, cookie_value(r, "wl_oidc")), (503, None))
        # Setup re-armed on the host: still, OIDC never creates the first account.
        arm = os.path.join(self.dir, setupgate.ARM_NAME)
        open(arm, "w").close()
        t = os.stat(os.path.join(self.dir, setupgate.MARKER_NAME)).st_mtime + 2
        os.utime(arm, (t, t))
        s, cookie, _ = self.oidc_sign_in("sub-zed", preferred_username="fictional-zed")
        self.assertEqual((s, cookie), (403, None))
        self.assertFalse(os.path.exists(os.path.join(self.dir, "users.json")))


class OIDCUnitTests(unittest.TestCase):
    def test_rsa_verify(self):
        n, e, _ = rsa_key("main")
        tok = sign_jwt({"a": 1})
        h, c, s = tok.split(".")
        sig = base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))
        self.assertTrue(oidc.rsa_verify(n, e, (h + "." + c).encode(), sig, "RS256"))
        self.assertFalse(oidc.rsa_verify(n, e, (h + "." + c + "x").encode(), sig, "RS256"))
        self.assertFalse(oidc.rsa_verify(n, e, (h + "." + c).encode(), sig, "RS512"))
        self.assertFalse(oidc.rsa_verify(n, e, (h + "." + c).encode(), sig[:-1], "RS256"))
        self.assertFalse(oidc.rsa_verify(n, e, (h + "." + c).encode(), sig, "HS256"))
        small_n, small_e, _ = rsa_key("small", 1024)
        self.assertFalse(oidc.rsa_verify(small_n, small_e, b"x", b"\x00" * 128, "RS256"))  # keys under 2048 bits

    def test_settings(self):
        self.assertFalse(oidc.Settings({}).enabled)  # no secret: off
        base = {"WANDERLOST_OIDC_SECRET": "s", "WANDERLOST_OIDC_REDIRECT_URI": REDIRECT,
                "WANDERLOST_OIDC_ISSUER": "https://auth.example.com/"}
        s = oidc.Settings(base)
        self.assertTrue(s.enabled)
        self.assertEqual((s.issuer, s.client_id), ("https://auth.example.com", oidc.DEFAULT_CLIENT_ID))
        # No issuer: there is no default, so OIDC stays off with a reason for the start-up warning.
        no_issuer = dict(base)
        del no_issuer["WANDERLOST_OIDC_ISSUER"]
        s = oidc.Settings(no_issuer)
        self.assertFalse(s.enabled)
        self.assertEqual(s.problem, "WANDERLOST_OIDC_ISSUER is not set")
        for bad in ({"WANDERLOST_OIDC_REDIRECT_URI": ""},
                    {"WANDERLOST_OIDC_ISSUER": ""},
                    {"WANDERLOST_OIDC_REDIRECT_URI": "https://x.example.test/elsewhere"},
                    {"WANDERLOST_OIDC_ISSUER": "http://auth.example.test"}):
            s = oidc.Settings(dict(base, **bad))
            self.assertFalse(s.enabled, bad)
            self.assertTrue(s.problem)


class OIDCOffTests(AccountsBase):
    """No secret: exactly as before (no button, no routes, passwords anywhere)."""

    def test_off(self):
        self.bootstrap()
        _, body, _ = self.srv.request("GET", "/login", headers=PUBLIC, raw=True)
        self.assertNotIn(b"/oidc/start", body)
        self.assertIn(b'name="password"', body)
        self.assertEqual(self.srv.request("GET", "/oidc/start", raw=True)[0], 404)
        self.assertEqual(self.srv.request("GET", "/oidc/callback?state=x&code=y", raw=True)[0], 404)
        s, _, r = form_post(self.srv, "/login", {"username": "fictional-ada", "password": PW})
        self.assertEqual((s, r.getheader("Location")), (303, "/"))  # 2FA is off by default
        self.assertEqual(self.srv.httpd.app.config.oidc.enabled, False)


# -- LAN-only password sign-in -------------------------------------------------------------------

class LocalOnlyTests(OIDCBase):
    def setUp(self):
        super().setUp()
        self.admin = self.bootstrap("fictional-ada")

    def test_public_login_page_has_no_password_form(self):
        s, body, r = self.srv.request("GET", "/login", headers=PUBLIC, raw=True)
        self.assertEqual(s, 200)
        self.assertIn(b'href="/oidc/start"', body)
        self.assertNotIn(b'name="password"', body)
        self.assertNotIn(b"<form", body)

    def test_public_password_post_refused_even_when_right(self):
        # Get a valid form token locally, then post from "outside".
        _, body, r = self.srv.request("GET", "/login", raw=True)
        token = re.search(rb'name="form_token" value="([^"]+)"', body).group(1).decode()
        for fields in ({"username": "fictional-ada", "password": PW}, {"username": "", "password": BREAK_GLASS}):
            data = urllib.parse.urlencode(dict(fields, form_token=token)).encode()
            s, _, r2 = self.srv.request("POST", "/login", data, dict(PUBLIC, **{
                "Content-Type": "application/x-www-form-urlencoded", "Cookie": cookie_value(r, "wl_form")}), raw=True)
            self.assertEqual(s, 403)
            self.assertIsNone(cookie_value(r2, "wl_session"))
            self.assertIsNone(cookie_value(r2, "wl_2fa"))

    def test_other_password_pages_refused_from_outside(self):
        for path in ("/redeem", "/login/2fa"):
            for method in ("GET", "POST"):
                s, _, _ = self.srv.request(method, path, b"" if method == "POST" else None, PUBLIC, raw=True)
                self.assertEqual(s, 403, (method, path))

    def test_pending_code_step_cannot_be_finished_from_outside(self):
        require_two_factor(self.srv, "fictional-ada")
        s, _, r = form_post(self.srv, "/login", {"username": "fictional-ada", "password": PW})
        pending = cookie_value(r, "wl_2fa")
        self.assertIsNotNone(pending)
        s, _, _ = self.srv.request("GET", "/login/2fa", headers=dict(PUBLIC, Cookie=pending), raw=True)
        self.assertEqual(s, 403)

    def test_local_still_works(self):
        s, cookie, _ = sign_in(self.srv, PW, "fictional-ada")
        self.assertEqual(s, 303)
        self.assertEqual(self.ok(cookie, "GET", "/api/me")["sign_in_method"], "password")
        self.assertEqual(sign_in(self.srv, BREAK_GLASS)[0], 303)

    def test_a_session_works_from_anywhere(self):
        """Locality gates signing in with a password, not using the session."""
        _, cookie, _ = sign_in(self.srv, PW, "fictional-ada")
        self.assertEqual(self.call(cookie, "GET", "/api/trips", headers=PUBLIC)[0], 200)


# -- TOTP -------------------------------------------------------------------------------------------------

class TwoFactorTests(AccountsBase):
    """The code step for an account with 2FA on and enrolled, and enrolment
    itself, which happens after a password sign-in (/two-step), never
    instead of one. Defaults, switches and migration: test_two_factor.py."""

    def setUp(self):
        super().setUp()
        self.admin = self.bootstrap("fictional-ada")
        d = self.ok(self.admin, "POST", "/api/users", {"username": "fictional-grace"}, 201)
        self.grace_id = d["user"]["id"]
        s, _, self.redeemed = form_post(self.srv, "/redeem", {"token": d["token"], "password": PW, "confirm": PW})
        self.assertEqual((s, self.redeemed.getheader("Location")), (303, "/"))  # 2FA off: straight in
        # The admin turns 2FA on, for everyone and then for Grace.
        self.assertTrue(self.ok(self.admin, "PUT", "/api/admin/auth", {"two_factor": True})["two_factor"])
        self.assertTrue(self.ok(self.admin, "PATCH", "/api/users/" + self.grace_id, {"two_factor": True})["user"]
                        ["two_factor"])

    def page(self, pending):
        _, body, r = self.srv.request("GET", "/login/2fa", headers={"Cookie": pending}, raw=True)
        token = re.search(rb'name="form_token" value="([^"]+)"', body).group(1).decode()
        return body, token, "; ".join([pending, cookie_value(r, "wl_form")])

    def post_code(self, jar, token, code, t=None, path="/login/2fa"):
        data = urllib.parse.urlencode({"code": code, "form_token": token}).encode()
        with mock.patch.object(totp, "clock", (lambda: t) if t else totp.clock):
            return self.srv.request("POST", path, data, {"Content-Type": "application/x-www-form-urlencoded",
                                                         "Cookie": jar}, raw=True)

    def password_step(self, username="fictional-grace"):
        s, _, r = form_post(self.srv, "/login", {"username": username, "password": PW})
        self.assertEqual((s, r.getheader("Location")), (303, "/login/2fa"))
        self.assertIsNone(cookie_value(r, "wl_session"))
        c = r.getheader("Set-Cookie")
        self.assertIn("SameSite=Strict", c)
        self.assertIn("HttpOnly", c)
        return cookie_value(r, "wl_2fa")

    def offered(self):
        """Grace signs in on her password alone and is sent to the offer."""
        s, _, r = form_post(self.srv, "/login", {"username": "fictional-grace", "password": PW})
        self.assertEqual((s, r.getheader("Location")), (303, "/two-step"))
        self.assertIsNone(cookie_value(r, "wl_2fa"))
        return cookie_value(r, "wl_session")

    def offer_page(self, session):
        s, body, r = self.srv.request("GET", "/two-step", headers={"Cookie": session}, raw=True)
        self.assertEqual(s, 200)
        token = re.search(rb'name="form_token" value="([^"]+)"', body).group(1).decode()
        secret = re.search(rb'data-secret="([A-Z2-7]+)"', body).group(1).decode()
        return body, secret, token, "; ".join([session, cookie_value(r, "wl_form")])

    def enroll(self):
        session = self.offered()
        body, secret, token, jar = self.offer_page(session)
        self.assertIn(b"otpauth://totp/WanderLost:fictional-grace?", body)
        code, t = two_factor_code(self.srv, self.grace_id, secret)
        s, _, r = self.post_code(jar, token, code, t, "/two-step")
        self.assertEqual((s, r.getheader("Location")), (303, "/"))
        return secret, session

    def test_enrolment_is_offered_after_sign_in_and_stored_only_when_confirmed(self):
        session = self.offered()
        self.assertEqual(self.call(session, "GET", "/api/trips")[0], 200)  # already signed in
        body, secret, token, jar = self.offer_page(session)
        self.assertIn(b'href="/"', body)
        self.assertIn(b"Skip for now", body)
        # A wrong code stores nothing.
        s, body, r = self.post_code(jar, token, "000000", path="/two-step")
        self.assertEqual(s, 200)
        self.assertIn(b"not right", body)
        self.assertNotIn("totp_secret", self.user_record())
        # The same key is shown again until it is confirmed.
        self.assertEqual(self.offer_page(session)[1], secret)
        code, t = two_factor_code(self.srv, self.grace_id, secret)
        s, _, r = self.post_code(jar, token, code, t, "/two-step")
        self.assertEqual((s, r.getheader("Location")), (303, "/"))
        self.assertEqual(self.user_record()["totp_secret"], secret)
        # The secret never leaves through the API.
        for path in ("/api/users", "/api/me", "/api/users/directory", "/api/admin/auth"):
            self.assertNotIn(secret.encode(), self.call(self.admin, "GET", path, raw=True)[1], path)
        self.assertTrue(next(u for u in self.ok(self.admin, "GET", "/api/users")["users"]
                             if u["id"] == self.grace_id)["has_totp"])
        # Enrolled: the offer is over.
        s, _, r = self.srv.request("GET", "/two-step", headers={"Cookie": session}, raw=True)
        self.assertEqual((s, r.getheader("Location")), (303, "/"))

    def test_next_sign_in_asks_for_the_code_only(self):
        secret, _ = self.enroll()
        body, token, jar = self.page(self.password_step())
        self.assertNotIn(b"data-secret", body)
        self.assertNotIn(secret.encode(), body)
        # A wrong code is refused; the right one signs in.
        s, body, r = self.post_code(jar, token, "000000")
        self.assertEqual(s, 200)
        self.assertIsNone(cookie_value(r, "wl_session"))
        code, t = two_factor_code(self.srv, self.grace_id, secret)
        s, _, r = self.post_code(jar, token, code, t)
        self.assertEqual((s, r.getheader("Location")), (303, "/"))
        self.assertIsNotNone(cookie_value(r, "wl_session"))

    def test_code_window_and_replay(self):
        secret, _ = self.enroll()
        last = self.user_record()["totp_last_step"]
        t = (last + 5) * totp.STEP + 10
        # The code from two steps ago is outside the window.
        body, token, jar = self.page(self.password_step())
        self.assertEqual(self.post_code(jar, token, totp.code_at(secret, t - 2 * totp.STEP), t)[0], 200)
        # One step behind (clock drift) is fine.
        s, _, r = self.post_code(jar, token, totp.code_at(secret, t - totp.STEP), t)
        self.assertEqual(s, 303)
        # The same code again, even within its window: refused (replay)...
        body, token, jar = self.page(self.password_step())
        s, _, r = self.post_code(jar, token, totp.code_at(secret, t - totp.STEP), t)
        self.assertEqual(s, 200)
        self.assertIsNone(cookie_value(r, "wl_session"))
        # ...but the current one works.
        s, _, r = self.post_code(jar, token, totp.code_at(secret, t), t)
        self.assertEqual(s, 303)
        # And now the earlier step is behind the high-water mark.
        body, token, jar = self.page(self.password_step())
        self.assertEqual(self.post_code(jar, token, totp.code_at(secret, t - totp.STEP), t)[0], 200)

    def test_too_many_wrong_codes_needs_the_password_again(self):
        self.enroll()
        pending = self.password_step()
        _, token, jar = self.page(pending)
        for i in range(auth.PENDING_2FA_TRIES):
            s, body, r = self.post_code(jar, token, "000000")
            self.assertEqual(s, 200)
        self.assertIn(b"sign in again", body)
        s, _, r = self.srv.request("GET", "/login/2fa", headers={"Cookie": pending}, raw=True)
        self.assertEqual((s, r.getheader("Location")), (303, "/login"))

    def test_expired_pending_sign_in(self):
        self.enroll()
        pending = self.password_step()
        later = time.time() + auth.PENDING_2FA_TTL + 5
        with mock.patch("wanderlost.auth.time.time", lambda: later):
            s, _, r = self.srv.request("GET", "/login/2fa", headers={"Cookie": pending}, raw=True)
        self.assertEqual((s, r.getheader("Location")), (303, "/login"))

    def test_no_pending_sign_in(self):
        for cookie in (None, {"Cookie": "wl_2fa=made-up"}):
            s, _, r = self.srv.request("GET", "/login/2fa", headers=cookie, raw=True)
            self.assertEqual((s, r.getheader("Location")), (303, "/login"))

    def test_admin_reset(self):
        _, grace = self.enroll()
        self.assertEqual(self.call(grace, "POST", "/api/users/%s/totp-reset" % self.grace_id)[0], 403)  # admins only
        d = self.ok(self.admin, "POST", "/api/users/%s/totp-reset" % self.grace_id)
        self.assertFalse(d["user"]["has_totp"])
        self.assertTrue(d["user"]["two_factor"])  # still on for her: she may enrol again
        self.assertNotIn("totp_secret", self.user_record())
        self.assertEqual(self.call(grace, "GET", "/api/trips")[0], 401)  # signed out
        session = self.offered()  # the password alone, then the offer again
        self.assertIn(b"data-secret=", self.offer_page(session)[0])

    def test_reset_by_hand_in_users_json(self):
        self.enroll()
        data = self.users_file()
        for u in data["users"]:
            if u["id"] == self.grace_id:
                del u["totp_secret"], u["totp_last_step"]
        with open(os.path.join(self.dir, "users.json"), "w") as f:
            json.dump(data, f)
        self.assertIn(b"data-secret=", self.offer_page(self.offered())[0])

    def test_switched_off_while_the_code_page_is_open(self):
        """An admin turns 2FA off between the password and the code: the
        pending sign-in finishes on the password it already proved."""
        self.enroll()
        pending = self.password_step()
        self.ok(self.admin, "PUT", "/api/admin/auth", {"two_factor": False})
        s, _, r = self.srv.request("GET", "/login/2fa", headers={"Cookie": pending}, raw=True)
        self.assertEqual((s, r.getheader("Location")), (303, "/"))
        self.assertIsNotNone(cookie_value(r, "wl_session"))
        self.assertIn("wl_2fa=;", " ".join(r.msg.get_all("Set-Cookie")))

    def test_break_glass_has_no_second_step(self):
        s, cookie, r = sign_in(self.srv, BREAK_GLASS)
        self.assertEqual(s, 303)
        self.assertEqual(self.ok(cookie, "GET", "/api/me")["user"]["kind"], "breakglass")

    def test_wrong_password_never_reaches_the_code(self):
        self.enroll()
        s, _, r = form_post(self.srv, "/login", {"username": "fictional-grace", "password": "wrong-fictional-pw"})
        self.assertEqual(s, 200)
        self.assertIsNone(cookie_value(r, "wl_2fa"))
        self.assertIsNone(cookie_value(r, "wl_session"))

    def user_record(self):
        return next(u for u in self.users_file()["users"] if u["id"] == self.grace_id)


class EmailFieldTests(AccountsBase):
    def test_email_create_patch_unique(self):
        admin = self.bootstrap()
        d = self.ok(admin, "POST", "/api/users", {"username": "fictional-bea", "email": "Bea@Example.org"}, 201)
        self.assertEqual(d["user"]["email"], "bea@example.org")
        s, _ = self.call(admin, "POST", "/api/users", {"username": "fictional-bee", "email": "bea@example.org"})
        self.assertEqual(s, 409)
        uid = d["user"]["id"]
        self.assertEqual(self.call(admin, "PATCH", "/api/users/" + uid, {"email": "not-an-address"})[0], 400)
        self.assertEqual(self.ok(admin, "PATCH", "/api/users/" + uid, {"email": ""})["user"]["email"], "")
        self.assertNotIn("email", self.users_file()["users"][1])


if __name__ == "__main__":
    unittest.main()
