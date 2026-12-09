"""TOTP (RFC 6238 / RFC 4226 test vectors, window, replay) and the
locality rule for password sign-in. No network, no data."""

import hashlib
import unittest

from wanderlost import locality, totp


class HotpVectorTests(unittest.TestCase):
    """RFC 4226 appendix D: secret "12345678901234567890", counters 0..9."""

    def test_rfc4226(self):
        key = b"12345678901234567890"
        want = ["755224", "287082", "359152", "969429", "338314",
                "254676", "287922", "162583", "399871", "520489"]
        self.assertEqual([totp.hotp(key, c) for c in range(10)], want)


class TotpVectorTests(unittest.TestCase):
    """RFC 6238 appendix B (8 digits; the seeds are the ASCII strings)."""

    SEEDS = {hashlib.sha1: b"12345678901234567890",
             hashlib.sha256: b"12345678901234567890123456789012",
             hashlib.sha512: b"1234567890123456789012345678901234567890123456789012345678901234"}
    VECTORS = [  # time, SHA1, SHA256, SHA512
        (59, "94287082", "46119246", "90693936"),
        (1111111109, "07081804", "68084774", "25091201"),
        (1111111111, "14050471", "67062674", "99943326"),
        (1234567890, "89005924", "91819424", "93441116"),
        (2000000000, "69279037", "90698825", "38618901"),
        (20000000000, "65353130", "77737706", "47863826"),
    ]

    def test_rfc6238(self):
        for t, *codes in self.VECTORS:
            for digest, want in zip((hashlib.sha1, hashlib.sha256, hashlib.sha512), codes):
                self.assertEqual(totp.hotp(self.SEEDS[digest], totp.step_at(t), 8, digest), want, (t, digest))

    def test_base32_secret_round_trip(self):
        import base64
        secret = base64.b32encode(self.SEEDS[hashlib.sha1]).decode()
        self.assertEqual(totp.code_at(secret, 59, digits=8), "94287082")
        # Spaces, lower case and missing padding are tolerated.
        self.assertEqual(totp.code_at(totp.group(secret.lower().rstrip("=")), 59, digits=8), "94287082")


class TotpVerifyTests(unittest.TestCase):
    def setUp(self):
        self.secret = totp.new_secret()
        self.t = 1_800_000_015  # mid-step

    def code(self, offset_steps=0):
        return totp.code_at(self.secret, self.t + offset_steps * totp.STEP)

    def test_secret_shape(self):
        self.assertRegex(self.secret, r"^[A-Z2-7]{32}$")  # 160 bits, no padding
        self.assertNotEqual(self.secret, totp.new_secret())

    def test_window_is_one_step_each_side(self):
        now = totp.step_at(self.t)
        self.assertEqual(totp.verify(self.secret, self.code(0), now=self.t), now)
        self.assertEqual(totp.verify(self.secret, self.code(-1), now=self.t), now - 1)
        self.assertEqual(totp.verify(self.secret, self.code(1), now=self.t), now + 1)
        self.assertIsNone(totp.verify(self.secret, self.code(-2), now=self.t))
        self.assertIsNone(totp.verify(self.secret, self.code(2), now=self.t))

    def test_replay_and_older_codes_refused(self):
        step = totp.verify(self.secret, self.code(0), now=self.t)
        self.assertIsNone(totp.verify(self.secret, self.code(0), last_step=step, now=self.t))   # the same code again
        self.assertIsNone(totp.verify(self.secret, self.code(-1), last_step=step, now=self.t))  # an older one
        self.assertEqual(totp.verify(self.secret, self.code(1), last_step=step, now=self.t), step + 1)

    def test_bad_input(self):
        for bad in ("", "12345", "1234567", "abcdef", None, 123456):
            self.assertIsNone(totp.verify(self.secret, bad, now=self.t), bad)
        self.assertIsNone(totp.verify("not base32!", "123456", now=self.t))
        c = self.code(0)
        self.assertIsNotNone(totp.verify(self.secret, c[:3] + " " + c[3:], now=self.t))

    def test_otpauth_uri(self):
        uri = totp.otpauth_uri("JBSWY3DPEHPK3PXP", "fictional-ada")
        self.assertTrue(uri.startswith("otpauth://totp/WanderLost:fictional-ada?"), uri)
        for part in ("secret=JBSWY3DPEHPK3PXP", "issuer=WanderLost", "digits=6", "period=30", "algorithm=SHA1"):
            self.assertIn(part, uri)


# A fictional deployment, configured the way a real one is: through the
# environment. LAN 10.20.0.0/24, a VPN range 198.18.0.0/15 (RFC 2544
# benchmarking space, standing in for any overlay network), and a tunnel subnet 172.16.30.0/24 that relays public traffic and so must
# never count as local.
DEPLOYMENT_ENV = {
    "WANDERLOST_LOCAL_NETWORKS": "127.0.0.0/8, ::1/128, 10.20.0.0/24, 198.18.0.0/15",
    "WANDERLOST_NONLOCAL_NETWORKS": "172.16.30.0/24",
}


class LocalityTests(unittest.TestCase):
    def setUp(self):
        self.p = locality.Policy.from_env(DEPLOYMENT_ENV)

    def test_local_sources(self):
        for addr in ("127.0.0.1", "127.5.5.5", "::1", "::ffff:127.0.0.1", "10.20.0.1", "10.20.0.77",
                     "10.20.0.254", "::ffff:10.20.0.40", "198.18.0.1", "198.18.40.20", "198.19.255.254"):
            self.assertTrue(self.p.request_is_local(addr), addr)

    def test_tunnel_and_public_sources_refused(self):
        for addr in ("172.16.30.1", "172.16.30.2", "172.16.30.254", "::ffff:172.16.30.1",
                     "10.20.1.5", "10.19.255.255", "10.0.0.1", "172.17.0.1", "198.20.0.1", "198.17.255.255",
                     "8.8.8.8", "203.0.113.7", "2001:db8::1", "fe80::1", "", "?", "garbage", None):
            self.assertFalse(self.p.request_is_local(addr), addr)

    def test_forwarded_header_can_only_narrow(self):
        # A loopback peer is a proxy on this machine: what it says about the
        # client must be local too.
        self.assertFalse(self.p.request_is_local("127.0.0.1", "203.0.113.7"))
        self.assertFalse(self.p.request_is_local("127.0.0.1", "10.20.0.5, 172.16.30.1"))  # the proxy's own entry is last
        self.assertTrue(self.p.request_is_local("127.0.0.1", "203.0.113.7, 10.20.0.5"))
        self.assertTrue(self.p.request_is_local("127.0.0.1", "198.18.1.2"))
        # Anyone else's header is ignored: it neither admits the tunnel...
        self.assertFalse(self.p.request_is_local("172.16.30.1", "10.20.0.5"))
        self.assertFalse(self.p.request_is_local("172.16.30.1", "127.0.0.1"))
        self.assertFalse(self.p.request_is_local("203.0.113.7", "127.0.0.1"))
        # ...nor shuts out a LAN client.
        self.assertTrue(self.p.request_is_local("10.20.0.5", "203.0.113.7"))

    def test_defaults_are_loopback_only(self):
        # With nothing configured, only loopback is local and nothing is denied.
        p = locality.Policy.from_env({})
        self.assertEqual([str(n) for n in p.local], ["127.0.0.0/8", "::1/128"])
        self.assertEqual(p.nonlocal_, ())
        for addr in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
            self.assertTrue(p.request_is_local(addr), addr)
        for addr in ("10.20.0.5", "198.18.0.1", "172.16.30.1", "192.168.0.10", "203.0.113.7"):
            self.assertFalse(p.request_is_local(addr), addr)
        self.assertFalse(p.request_is_local("127.0.0.1", "10.20.0.5"))

    def test_overrides_and_nonlocal_wins(self):
        # The deny list wins over a local range that contains it.
        p = locality.Policy.from_env({"WANDERLOST_LOCAL_NETWORKS": "172.16.0.0/12, 127.0.0.0/8",
                                      "WANDERLOST_NONLOCAL_NETWORKS": "172.16.30.0/24"})
        self.assertTrue(p.request_is_local("172.16.7.7"))
        self.assertFalse(p.request_is_local("172.16.30.1"))  # the tunnel stays out
        self.assertFalse(p.request_is_local("198.18.0.1"))
        p = locality.Policy.from_env({"WANDERLOST_LOCAL_NETWORKS": "172.16.0.0/12",
                                      "WANDERLOST_NONLOCAL_NETWORKS": "172.16.0.200/32"})
        self.assertFalse(p.request_is_local("172.16.0.200"))
        self.assertTrue(p.request_is_local("172.16.30.1"))  # the deny list was replaced, not added to
        with self.assertRaises(ValueError):
            locality.Policy.from_env({"WANDERLOST_LOCAL_NETWORKS": "10.20.0.0/24, not-a-network"})


if __name__ == "__main__":
    unittest.main()
