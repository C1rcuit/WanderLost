"""Deployment hardening (audit 2026-12-07 L4, L5, L7).

- L4: the client address behind a trusted proxy (locality.py rule): the
  right-most X-Forwarded-For hop that is not itself a trusted proxy, used
  for the sign-in log, the audit log, the per-IP throttle and locality.
  A non-loopback peer is simulated by overriding Handler.client_ip on the
  test server's own handler class (the server itself stays on loopback).
- L7: socket timeout (slowloris), the connection cap (503 over it), the
  listen backlog, and live-update streams outliving the timeout thanks to
  their keepalive. Timeouts are shortened through the environment, so no
  test waits more than a few seconds.
- L5: the repository unit carries the verified hardening options.

All addresses are documentation ranges (RFC 5737); all users fictional."""

import configparser
import http.client
import os
import re
import socket
import time
import unittest
import urllib.parse

from wanderlost import auth, locality, server
from wanderlost.server import Config

from tests.test_accounts import AccountsBase
from tests.test_admin_panel import admin_file
from tests.test_app import cookie_value
from tests.test_live import LiveHttpBase

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

PROXY = "198.51.100.10"      # a trusted reverse proxy on another host
STRANGER = "198.51.100.20"   # any other non-loopback peer
CLIENT = "203.0.113.50"      # a public client
OTHER = "203.0.113.77"       # another public client


# -- L4: the rule, as a unit ----------------------------------------------------------

class ClientAddressRuleTests(unittest.TestCase):
    def setUp(self):
        self.p = locality.Policy.from_env({"WANDERLOST_TRUSTED_PROXIES": PROXY + ", 192.0.2.0/28"})
        self.default = locality.Policy.from_env({})

    def test_untrusted_peer_ignores_the_header(self):
        for pol in (self.p, self.default):
            self.assertEqual(pol.client_address(STRANGER, "127.0.0.1"), STRANGER)
            self.assertEqual(pol.client_address(STRANGER, CLIENT), STRANGER)
        self.assertEqual(self.default.client_address(PROXY, CLIENT), PROXY)  # not trusted by default

    def test_loopback_and_listed_proxies_are_trusted(self):
        for pol in (self.p, self.default):
            self.assertEqual(pol.client_address("127.0.0.1", CLIENT), CLIENT)
            self.assertEqual(pol.client_address("::1", CLIENT), CLIENT)
            self.assertEqual(pol.client_address("127.0.0.1", None), "127.0.0.1")  # no header: the peer
        self.assertEqual(self.p.client_address(PROXY, CLIENT), CLIENT)
        self.assertEqual(self.p.client_address("192.0.2.7", CLIENT), CLIENT)  # a listed range
        self.assertEqual(self.p.client_address("::ffff:" + PROXY, CLIENT), CLIENT)  # IPv4-mapped peer

    def test_right_most_untrusted_hop(self):
        # Spoofed entries on the left are never read.
        self.assertEqual(self.p.client_address(PROXY, "10.0.0.1, 127.0.0.1, " + CLIENT), CLIENT)
        # Trusted hops on the right are skipped (a chain of proxies).
        self.assertEqual(self.p.client_address(PROXY, OTHER + ", " + CLIENT + ", 192.0.2.3"), CLIENT)
        self.assertEqual(self.p.client_address("127.0.0.1", CLIENT + ", " + PROXY + ", 127.0.0.1"), CLIENT)
        # Every hop trusted: the left-most.
        self.assertEqual(self.p.client_address(PROXY, "192.0.2.3, 127.0.0.1"), "192.0.2.3")
        # A non-address stops the walk and is the client as written.
        self.assertEqual(self.p.client_address(PROXY, CLIENT + ", unknown"), "unknown")
        self.assertEqual(self.p.client_address(PROXY, "x" * 200), "x" * 64)
        # Blank entries are ignored; a blank header names nobody.
        self.assertEqual(self.p.client_address(PROXY, " , " + CLIENT + " ,"), CLIENT)
        self.assertEqual(self.p.client_address(PROXY, " , "), PROXY)

    def test_default_loopback_unchanged(self):
        """Without the variable, a loopback proxy is read exactly as before:
        the appended (right-most) entry, the peer without a header."""
        self.assertEqual(self.default.client_address("127.0.0.1", "198.51.100.1, 203.0.113.9"), "203.0.113.9")
        self.assertEqual(locality.client_address("127.0.0.1", "198.51.100.1, 203.0.113.9"), "203.0.113.9")
        self.assertEqual(self.default.trusted, ())

    def test_trust_never_widens_locality(self):
        env = {"WANDERLOST_LOCAL_NETWORKS": "127.0.0.0/8, 192.0.2.0/24",
               "WANDERLOST_TRUSTED_PROXIES": "192.0.2.10"}
        p = locality.Policy.from_env(env)
        self.assertFalse(p.request_is_local("192.0.2.10", CLIENT))       # a public client via the proxy
        self.assertTrue(p.request_is_local("192.0.2.10", "192.0.2.44"))   # a LAN client via the proxy
        self.assertFalse(p.request_is_local("192.0.2.10", "192.0.2.44, " + CLIENT))  # spoof on the left
        self.assertFalse(p.request_is_local("192.0.2.10", " , "))        # blank header: not local (as before)
        # The proxy also non-local: nothing it forwards is local.
        p = locality.Policy.from_env(dict(env, WANDERLOST_NONLOCAL_NETWORKS="192.0.2.10/32"))
        self.assertFalse(p.request_is_local("192.0.2.10", "192.0.2.44"))
        self.assertFalse(p.request_is_local("192.0.2.10"))
        # A trusted proxy outside the local networks is not local for being trusted.
        p = locality.Policy.from_env({"WANDERLOST_TRUSTED_PROXIES": PROXY})
        self.assertFalse(p.request_is_local(PROXY, "127.0.0.1"))
        self.assertFalse(p.request_is_local(PROXY))

    def test_default_locality_never_wider_than_before(self):
        """Old rule: loopback peer + header -> the right-most entry decides.
        New rule may only say "not local" where the old one said "local"."""
        old = lambda peer, xff: (self.default.address_is_local(peer) and  # noqa: E731
                                 self.default.address_is_local(xff.split(",")[-1].strip()))
        for xff in (CLIENT, "127.0.0.1", CLIENT + ", 127.0.0.1", "127.0.0.1, " + CLIENT, "garbage",
                    "::1, 127.0.0.2", "10.0.0.1, ::1"):
            if self.default.request_is_local("127.0.0.1", xff):
                self.assertTrue(old("127.0.0.1", xff), xff)

    def test_bad_list_fails_at_start(self):
        with self.assertRaises(ValueError):
            locality.Policy.from_env({"WANDERLOST_TRUSTED_PROXIES": "198.51.100.10, not-an-address"})


# -- L4: through the server -----------------------------------------------------------

class TrustedProxyServerTests(AccountsBase):
    env = dict(AccountsBase.env, WANDERLOST_TRUSTED_PROXIES=PROXY)

    def setUp(self):
        super().setUp()
        self.bootstrap()
        self.handler = self.srv.httpd.RequestHandlerClass

    def peer(self, address):
        """Make every request reach this server from `address`."""
        self.handler.client_ip = lambda h: address

    def failed_login(self, username, xff=None):
        h = {"X-Forwarded-For": xff} if xff else {}
        _, body, r = self.srv.request("GET", "/login", headers=h, raw=True)
        token = re.search(rb'name="form_token" value="([^"]+)"', body).group(1).decode()
        data = urllib.parse.urlencode({"username": username, "password": "wrong", "form_token": token}).encode()
        s, _, _ = self.srv.request("POST", "/login", data, dict(h, **{
            "Content-Type": "application/x-www-form-urlencoded", "Cookie": cookie_value(r, "wl_form")}), raw=True)
        return s

    def keys(self):
        return set(self.srv.httpd.app.throttle.table)

    def test_trusted_peer_header_honoured_in_record_and_throttle(self):
        self.peer(PROXY)
        self.assertEqual(self.failed_login("fictional-ghost", "10.9.9.9, " + CLIENT), 200)
        last = admin_file(self.dir, "logins.jsonl")[-1]
        self.assertEqual((last["ip"], last["peer"], last["result"]), (CLIENT, PROXY, "failure"))
        self.assertIn("ip:" + CLIENT, self.keys())
        self.assertNotIn("ip:" + PROXY, self.keys())
        self.assertNotIn("ip:10.9.9.9", self.keys())

    def test_untrusted_peer_header_ignored(self):
        self.peer(STRANGER)
        self.failed_login("fictional-ghost", CLIENT)
        last = admin_file(self.dir, "logins.jsonl")[-1]
        self.assertEqual((last["ip"], last.get("peer")), (STRANGER, None))  # peer is kept only when it differs
        self.assertIn("ip:" + STRANGER, self.keys())
        self.assertNotIn("ip:" + CLIENT, self.keys())

    def test_loopback_header_honoured_in_the_throttle(self):
        self.failed_login("fictional-ghost", CLIENT)  # the real loopback peer
        last = admin_file(self.dir, "logins.jsonl")[-1]
        self.assertEqual((last["ip"], last["peer"]), (CLIENT, "127.0.0.1"))
        self.assertIn("ip:" + CLIENT, self.keys())

    def bare_handler(self, *forwarded):
        """A handler object (no connection) holding these X-Forwarded-For lines."""
        h = self.handler.__new__(self.handler)
        h.headers = http.client.HTTPMessage()
        for line in forwarded:
            h.headers["X-Forwarded-For"] = line
        h.principal = None
        return h

    def test_a_proxy_line_appended_separately_is_read(self):
        """Two X-Forwarded-For lines (the client's, then the proxy's own):
        the right-most entry of all of them is used, not the first line."""
        self.peer(PROXY)
        self.assertEqual(self.bare_handler("10.9.9.9", CLIENT).source_ip(), CLIENT)
        self.assertEqual(self.bare_handler().source_ip(), PROXY)
        self.peer(STRANGER)
        self.assertEqual(self.bare_handler("10.9.9.9", CLIENT).source_ip(), STRANGER)

    def test_one_public_client_cannot_lock_out_another(self):
        """Behind the proxy, the per-IP throttle is per client again (L4):
        before, every public client shared the proxy's key."""
        self.peer(PROXY)
        free = auth.THROTTLE_FREE["ip"]
        statuses = [self.failed_login("fictional-ghost-%d" % i, CLIENT) for i in range(free + 3)]
        self.assertEqual(statuses[:free], [200] * free)
        self.assertIn(429, statuses[free:])  # the guesser's own address is throttled
        self.assertEqual(self.failed_login("fictional-other", OTHER), 200)  # a different client is not

    def test_audit_record_uses_the_derived_address(self):
        self.peer(PROXY)
        self.bare_handler(CLIENT).audit("test.action", "fictional-target")
        last = admin_file(self.dir, "audit.jsonl")[-1]
        self.assertEqual((last["action"], last["ip"]), ("test.action", CLIENT))


# -- L7: timeouts and the cap ---------------------------------------------------------

class ConnectionLimitTests(AccountsBase):
    env = dict(AccountsBase.env, WANDERLOST_SOCKET_TIMEOUT="1", WANDERLOST_MAX_CONNECTIONS="3")

    def slow_socket(self, data=b"GET /login HTTP/1.1\r\nHost: x\r\n"):
        s = socket.create_connection(("127.0.0.1", self.srv.port), timeout=5)
        s.sendall(data)
        self.addCleanup(s.close)
        return s

    def closed_within(self, s, limit):
        """Seconds until the server closes s (reads past any response)."""
        start = time.monotonic()
        s.settimeout(limit)
        try:
            while s.recv(4096):
                pass
        except socket.timeout:
            self.fail("connection still open after %.1f s" % limit)
        except ConnectionResetError:
            pass
        return time.monotonic() - start

    def test_defaults(self):
        c = Config({})
        self.assertEqual((c.socket_timeout, c.max_connections), (60.0, 128))
        self.assertEqual(server.WanderlostServer.request_queue_size, 64)
        self.assertEqual(self.srv.httpd.RequestHandlerClass.timeout, 1.0)
        for bad in ({"WANDERLOST_SOCKET_TIMEOUT": "0"}, {"WANDERLOST_MAX_CONNECTIONS": "0"},
                    {"WANDERLOST_MAX_CONNECTIONS": "many"}):
            with self.assertRaises(ValueError):
                Config(bad)

    def test_listen_backlog_is_64(self):
        # ss shows a listener's backlog in its Send-Q column.
        import shutil
        import subprocess
        if not shutil.which("ss"):
            self.skipTest("ss not installed")
        out = subprocess.run(["ss", "-ltnH", "sport = :%d" % self.srv.port], capture_output=True, text=True).stdout
        self.assertEqual(out.split()[2], "64", out)

    def test_slowloris_is_dropped_at_the_timeout(self):
        s = self.slow_socket()  # stops mid-headers
        took = self.closed_within(s, 5)
        self.assertGreater(took, 0.7)
        self.assertLess(took, 3.0)

    def test_stalled_body_is_dropped_without_an_issue(self):
        s = self.slow_socket(b"POST /api/trips HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
                             b"Content-Length: 100\r\nX-Wanderlost: 1\r\nAuthorization: Bearer "
                             + self.env["WANDERLOST_API_TOKEN"].encode() + b"\r\n\r\n{\"na")
        self.assertLess(self.closed_within(s, 5), 3.0)
        self.assertEqual(admin_file(self.dir, "issues.jsonl"), [])


class DeepJsonTests(AccountsBase):
    """L1 (audit probe 94): a body nested past the parser's recursion limit is
    malformed input — 400 like any other bad JSON, not a 500 with an issue."""

    def test_deeply_nested_body_is_400_without_an_issue(self):
        body = b"[" * 200000  # about 200 KB, under the 1 MB JSON cap
        auth_h = {"Authorization": "Bearer " + self.env["WANDERLOST_API_TOKEN"],
                  "Content-Type": "application/json"}
        status, payload = self.srv.request("POST", "/api/trips", body, auth_h)
        self.assertEqual(status, 400, payload)
        self.assertEqual(admin_file(self.dir, "issues.jsonl"), [])
        # A server still answering normally afterwards.
        self.assertEqual(self.srv.request("POST", "/api/trips", b"{", auth_h)[0], 400)


class ConnectionCapTests(ConnectionLimitTests):
    """The cap, with a 5 s timeout so the held sockets outlast the test."""
    env = dict(AccountsBase.env, WANDERLOST_SOCKET_TIMEOUT="5", WANDERLOST_MAX_CONNECTIONS="3")

    test_defaults = test_listen_backlog_is_64 = None
    test_slowloris_is_dropped_at_the_timeout = test_stalled_body_is_dropped_without_an_issue = None

    def test_over_the_cap_gets_503_and_normal_requests_pass_again(self):
        held = [self.slow_socket() for _ in range(3)]
        deadline = time.monotonic() + 2  # wait until all three hold a slot
        while self.srv.httpd.slots._value and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(self.srv.httpd.slots._value, 0)
        s, body, r = self.srv.request("GET", "/login", raw=True)
        self.assertEqual(s, 503)
        self.assertEqual(r.getheader("Retry-After"), "5")
        self.assertEqual(body, b"server busy, retry soon.\n")
        for h in held:
            h.close()
        deadline = time.monotonic() + 3
        while self.srv.httpd.slots._value < 3 and time.monotonic() < deadline:
            time.sleep(0.01)
        s, _, _ = self.srv.request("GET", "/login", raw=True)
        self.assertIn(s, (200, 303))

    def test_slots_come_back_after_normal_requests(self):
        for _ in range(10):  # more requests than slots, one after another
            s, _, _ = self.srv.request("GET", "/login", raw=True)
            self.assertIn(s, (200, 303))
        deadline = time.monotonic() + 2
        while self.srv.httpd.slots._value < 3 and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(self.srv.httpd.slots._value, 3)


class StreamOutlivesTimeoutTests(LiveHttpBase):
    """A live-update stream with the socket timeout at 1 s and the keepalive
    at 0.25 s (the same 1 : 4 ratio as production's 20 s : 60 s, more than
    halved) stays open for 3.5 timeouts. The stream thread never reads
    from the socket and writes at least once per keepalive, so the timeout
    (per read or write) never fires on it."""
    env = dict(AccountsBase.env, WANDERLOST_SOCKET_TIMEOUT="1")

    def test_stream_survives_past_the_timeout(self):
        self.hub.keepalive = 0.25
        conn, r = self.open_stream(self.olive)
        self.assertEqual(r.status, 200)
        start, frames = time.monotonic(), 0
        while time.monotonic() - start < 3.5:
            frame = self.read_frame(r, keepalives=True)
            self.assertIsNotNone(frame, "stream ended after %.1f s" % (time.monotonic() - start))
            frames += 1
        self.assertGreaterEqual(frames, 8)

    def test_production_keepalive_is_well_inside_the_timeout(self):
        from wanderlost import live
        self.assertLess(live.KEEPALIVE * 2, server.DEFAULT_SOCKET_TIMEOUT)


# -- L5: the repository unit ----------------------------------------------------------

class UnitHardeningTests(unittest.TestCase):
    def test_verified_options_present(self):
        cp = configparser.ConfigParser(strict=False, interpolation=None)
        cp.optionxform = str
        with open(os.path.join(ROOT, "wanderlost.service"), encoding="utf-8") as f:
            cp.read_file(f)
        svc = cp["Service"]
        self.assertEqual(svc["UMask"], "0077")
        self.assertEqual(svc["NoNewPrivileges"], "yes")
        self.assertEqual(svc["RestrictAddressFamilies"], "AF_INET AF_INET6 AF_UNIX")
        self.assertEqual(svc["LockPersonality"], "yes")
        self.assertEqual(svc["MemoryDenyWriteExecute"], "yes")
        # Namespace options are documented but off (ignored in a user unit
        # where unprivileged user namespaces are restricted).
        for off in ("PrivateTmp", "ProtectSystem", "ReadWritePaths"):
            self.assertNotIn(off, svc)


if __name__ == "__main__":
    unittest.main()
