"""The admin panel (adminlog.py, GET /api/admin): sign-in, audit, service and
issue records, health and resources, the admin-only gate and the caps.

Every user, password, trip and address here is fictional."""

import json
import os
import shutil
import tempfile
import time
import unittest
import urllib.parse
from unittest import mock

from tests.test_accounts import PW, AccountsBase
from tests.test_app import form_post, sign_in
from tests.test_signin import OIDCBase
from wanderlost import adminlog, flights, fx, photos, scheduler


def admin_file(srv_dir, name):
    path = os.path.join(srv_dir, "admin", name)
    if not os.path.exists(path):
        return []
    with open(path) as f:
        return [json.loads(line) for line in f if line.strip()]


class PanelBase(AccountsBase):
    def setUp(self):
        super().setUp()
        self.admin = self.bootstrap()
        self.olive, self.olive_u = self.add_user(self.admin, "fictional-olive")

    def panel(self, section=""):
        return self.ok(self.admin, "GET", "/api/admin" + ("/" + section if section else ""))


class LoginLogTests(PanelBase):
    def test_local_success_and_failure_are_recorded(self):
        s, _, _ = form_post(self.srv, "/login", {"username": "fictional-olive", "password": "not-the-password"})
        self.assertEqual(s, 200)
        s, cookie, _ = sign_in(self.srv, PW, "fictional-olive")
        self.assertEqual(s, 303)
        self.assertIsNotNone(cookie)
        rows = [r for r in admin_file(self.dir, "logins.jsonl") if r["username"] == "fictional-olive"]
        # The setup code signed olive in (2FA is off on a fresh install).
        self.assertEqual((rows[-3]["result"], rows[-3]["method"]), ("success", "setup code"))
        fail = rows[-2]
        self.assertEqual((fail["result"], fail["method"], fail["ip"]), ("failure", "password", "127.0.0.1"))
        self.assertIn("wrong", fail["reason"])
        ok = rows[-1]
        self.assertEqual((ok["result"], ok["method"], ok["ip"], ok["second_factor"]),
                         ("success", "password", "127.0.0.1", "not required"))
        self.assertNotIn(PW, json.dumps(rows))  # never the password
        # The panel shows them, newest first, with totals.
        view = self.panel("logins")
        self.assertEqual(view["entries"][0]["username"], "fictional-olive")
        self.assertEqual(view["entries"][0]["result"], "success")
        self.assertGreaterEqual(view["totals"]["failure"], 1)
        self.assertGreaterEqual(view["totals"]["success"], 3)  # break-glass, ada, olive

    def test_forwarded_client_address_from_the_local_proxy(self):
        s, _, _ = self._post_with_xff()
        self.assertEqual(s, 200)
        last = admin_file(self.dir, "logins.jsonl")[-1]
        self.assertEqual((last["ip"], last["peer"]), ("203.0.113.9", "127.0.0.1"))

    def _post_with_xff(self):
        import re
        from tests.test_app import cookie_value
        h = {"X-Forwarded-For": "198.51.100.1, 203.0.113.9"}
        _, body, r = self.srv.request("GET", "/login", headers=h, raw=True)
        token = re.search(rb'name="form_token" value="([^"]+)"', body).group(1).decode()
        data = urllib.parse.urlencode({"username": "fictional-olive", "password": "nope", "form_token": token}).encode()
        return self.srv.request("POST", "/login", data, dict(h, **{
            "Content-Type": "application/x-www-form-urlencoded", "Cookie": cookie_value(r, "wl_form")}), raw=True)

    def test_break_glass_sign_in_needs_no_second_factor(self):
        rows = admin_file(self.dir, "logins.jsonl")
        first = rows[0]  # bootstrap() signed in with the shared password
        self.assertEqual((first["method"], first["result"], first["second_factor"]),
                         ("shared password", "success", "not required"))


class OIDCLoginLogTests(OIDCBase):
    def setUp(self):
        super().setUp()
        self.admin = self.bootstrap("fictional-ada")

    def test_oidc_sign_in_is_recorded_as_such(self):
        s, cookie, body = self.oidc_sign_in("sub-cleo-1", preferred_username="fictional-cleo",
                                            email="cleo@example.org", email_verified=True)
        self.assertEqual(s, 303, body)
        last = admin_file(self.dir, "logins.jsonl")[-1]
        self.assertEqual((last["username"], last["method"], last["result"], last["ip"]),
                         ("fictional-cleo", "oidc", "success", "127.0.0.1"))
        self.assertEqual(last["second_factor"], "at the identity provider")
        # The calls to the provider were counted under OIDC.
        svc = self.ok(self.admin, "GET", "/api/admin/services")
        row = next(r for r in svc["services"] if r["name"] == "oidc")
        self.assertGreaterEqual(row["calls"], 3)  # discovery, token, jwks, userinfo
        self.assertEqual(row["failed"], 0)
        # A refused callback is a failure, method oidc.
        url, state_cookie = self.start()
        self.callback({"state": "not-the-state", "code": "x"}, state_cookie)
        last = admin_file(self.dir, "logins.jsonl")[-1]
        self.assertEqual((last["method"], last["result"]), ("oidc", "failure"))


class AccessTests(PanelBase):
    def test_non_admin_and_signed_out_are_refused(self):
        for section in ("", "/logins", "/audit", "/services", "/health", "/resources", "/issues"):
            s, d = self.call(self.olive, "GET", "/api/admin" + section)
            self.assertEqual(s, 403, (section, d))
            s, d = self.srv.request("GET", "/api/admin" + section, headers={"X-Wanderlost": ""})
            self.assertEqual(s, 401, section)
            self.assertEqual(self.call(self.admin, "GET", "/api/admin" + section)[0], 200, section)
        self.assertEqual(self.call(self.admin, "POST", "/api/admin", {})[0], 405)
        self.assertEqual(self.call(self.admin, "GET", "/api/admin/nope")[0], 404)

    def test_reading_the_panel_is_not_audited(self):
        before = len(admin_file(self.dir, "audit.jsonl"))
        self.panel()
        self.panel("audit")
        self.assertEqual(len(admin_file(self.dir, "audit.jsonl")), before)


class AuditTests(PanelBase):
    def test_share_link_create_and_revoke_are_audited(self):
        trip = self.ok(self.olive, "POST", "/api/trips", {"name": "Fictional audit trip"}, 201)
        slug = trip["slug"]
        self.ok(self.olive, "POST", "/api/trips/%s/share-link" % slug, {"expires_days": 7}, 201)
        self.ok(self.olive, "DELETE", "/api/trips/%s/share-link" % slug)
        rows = admin_file(self.dir, "audit.jsonl")
        actions = [(r["action"], r.get("target")) for r in rows]
        self.assertIn(("trip-create", slug), actions)
        self.assertIn(("share-link-create", slug), actions)
        self.assertIn(("share-link-revoke", slug), actions)
        made = next(r for r in rows if r["action"] == "share-link-create")
        self.assertEqual(made["actor"]["name"], "fictional-olive")
        self.assertEqual(made["ip"], "127.0.0.1")
        self.assertNotIn("token", json.dumps(made))  # never the link's token
        self.assertEqual(self.panel("audit")["entries"][0]["action"], "share-link-revoke")

    def test_account_actions_are_audited(self):
        uid = self.olive_u["id"]
        self.ok(self.admin, "PATCH", "/api/users/" + uid, {"disabled": True})
        self.ok(self.admin, "PATCH", "/api/users/" + uid, {"disabled": False})
        self.ok(self.admin, "POST", "/api/users/%s/totp-reset" % uid)
        self.ok(self.admin, "POST", "/api/users/%s/reset" % uid)
        actions = [r["action"] for r in admin_file(self.dir, "audit.jsonl")]
        for a in ("account-create", "account-password-set", "account-disable", "account-enable",
                  "account-2fa-reset", "account-password-reset"):
            self.assertIn(a, actions)

    def test_settings_and_flight_actions_are_audited(self):
        self.ok(self.admin, "PUT", "/api/settings", {"theme": {"mode": "dark"}})
        self.ok(self.olive, "POST", "/api/flights", {"flight": "ZZ 123", "date": "2020-01-05"}, 201)
        s, _, _ = self.call(self.olive, "GET", "/api/flights/export", raw=True)
        self.assertEqual(s, 200)
        rows = admin_file(self.dir, "audit.jsonl")
        by = {r["action"]: r for r in rows}
        self.assertEqual(by["settings-change"]["detail"], {"sections": ["theme"]})
        self.assertEqual(by["flight-add"]["detail"]["date"], "2020-01-05")
        self.assertIn("flights-export", by)


class ServiceLogTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="wanderlost-test-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.log = adminlog.AdminLog(self.dir)  # binds the process-wide service log here

    def counter(self, name):
        return adminlog.services.view()["counters"].get(name)

    def test_mocked_photo_calls_count_under_the_right_service(self):
        ok = lambda url, limit, headers=None, data=None: (b'{"query": {}}', "application/json")  # noqa: E731
        with mock.patch.object(photos, "http_get", ok), adminlog.context("photo sync"):
            photos.get_json("https://commons.wikimedia.org/w/api.php?action=query")
        c = self.counter("wikimedia")
        self.assertEqual((c["calls"], c["ok"], c["failed"], c["last_ok"]), (1, 1, 0, True))
        self.assertEqual(c["last_operation"], "photo sync · search")

        def refuse(url, limit, headers=None, data=None):
            raise photos.FetchError("the photo source answered HTTP 403")
        with mock.patch.object(photos, "http_get", refuse):
            with self.assertRaises(photos.FetchError):
                photos.download_image("https://upload.wikimedia.org/x.jpg", "wikimedia")
        c = self.counter("wikimedia")
        self.assertEqual((c["calls"], c["ok"], c["failed"], c["last_ok"], c["last_status"]), (2, 1, 1, False, 403))
        recent = adminlog.services.view()["recent"][0]
        self.assertEqual((recent["service"], recent["operation"], recent["ok"], recent["status"]),
                         ("wikimedia", "download", False, 403))
        self.assertIn("ms", recent)

    def test_aeroapi_and_ecb_calls_are_counted(self):
        p = flights.FlightAwareProvider("k", http_get=lambda url, headers: (429, None))
        p._get("/flights/X")
        c = self.counter("aeroapi")
        self.assertEqual((c["calls"], c["failed"], c["last_status"]), (1, 1, 429))
        with mock.patch.object(fx, "http_get", side_effect=fx.FxError("could not reach the ECB (fictional)")):
            with self.assertRaises(fx.FxError):
                fx.Rates(self.dir).refresh()
        self.assertEqual(self.counter("ecb")["failed"], 1)

    def test_counters_flush_in_a_batch_and_survive_a_restart(self):
        path = os.path.join(self.dir, "admin", "services.json")
        p = flights.FlightAwareProvider("k", http_get=lambda url, headers: (200, {"flights": []}))
        p._get("/flights/X")
        self.assertFalse(os.path.exists(path))  # nothing written per call
        self.assertTrue(adminlog.services.flush())
        self.assertFalse(adminlog.services.flush())  # nothing new: no write
        self.assertEqual(oct(os.stat(path).st_mode & 0o777), "0o600")
        adminlog.AdminLog(self.dir)  # a restart
        self.assertEqual(self.counter("aeroapi")["ok"], 1)

    def test_scheduler_tick_runs_the_flush_hook(self):
        calls = []
        s = scheduler.Scheduler(None, [], poll=0.01, on_tick=lambda: calls.append(1))
        s.config = lambda: {}
        s.start()
        time.sleep(0.1)
        s.stop()
        self.assertTrue(calls)


class CapTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="wanderlost-test-")
        self.addCleanup(shutil.rmtree, self.dir, True)

    def test_log_trims_at_its_entry_cap(self):
        log = adminlog.BoundedLog(os.path.join(self.dir, "x.jsonl"), max_entries=50, max_bytes=1 << 20)
        for i in range(51):
            log.append({"n": i})
        e = log.entries()
        self.assertEqual(len(e), 40)  # cut to 80% of the cap, oldest first
        self.assertEqual((e[0]["n"], e[-1]["n"]), (11, 50))
        for i in range(51, 60):
            log.append({"n": i})
        self.assertEqual(len(log.entries()), 49)  # no trim until the cap is passed again

    def test_log_trims_at_its_byte_cap(self):
        log = adminlog.BoundedLog(os.path.join(self.dir, "x.jsonl"), max_entries=10000, max_bytes=4000)
        for i in range(100):
            log.append({"n": i, "pad": "x" * 80})
        size = os.path.getsize(log.path)
        self.assertLessEqual(size, 4000)
        self.assertEqual(log.entries()[-1]["n"], 99)

    def test_default_caps_and_recent_calls_are_bounded(self):
        self.assertEqual((adminlog.MAX_ENTRIES, adminlog.MAX_BYTES), (1000, 1 << 20))
        adminlog.AdminLog(self.dir)
        for i in range(adminlog.RECENT_CALLS + 25):
            adminlog.services.record("ecb", "rate refresh", True, 0.01)
        v = adminlog.services.view()
        self.assertEqual(len(v["recent"]), adminlog.RECENT_CALLS)
        self.assertEqual(v["counters"]["ecb"]["calls"], adminlog.RECENT_CALLS + 25)


class HealthAndIssueTests(PanelBase):
    def test_health_reports_uptime_and_memory(self):
        d = self.panel()
        h, r = d["health"], d["resources"]
        self.assertGreaterEqual(h["uptime_s"], 0)
        self.assertTrue(h["started_at"])
        self.assertTrue(h["version"])
        self.assertTrue(h["checks"]["data_dir"]["ok"])
        self.assertIn("flight_store", h["checks"])
        self.assertEqual({j["name"] for j in h["jobs"]}, {"fx-refresh", "photo-sync", "flight-watch", "trash-purge"})
        self.assertEqual((h["aeroapi"]["daily_cap"], h["aeroapi"]["monthly_cap"]),
                         (flights.DAILY_CAP, flights.MONTHLY_CAP))
        self.assertGreater(r["memory"]["rss"], 1 << 20)
        self.assertGreater(r["data_dir"]["bytes"], 0)
        self.assertGreater(r["disk"]["total"], 0)
        # Tiles: said plainly, no invented numbers.
        tiles = d["services"]["tiles"]
        self.assertIn("browser", tiles["note"])
        self.assertIn("streets", [b["name"] for b in tiles["basemaps"]])
        self.assertNotIn("tiles", [s["name"] for s in d["services"]["services"]])

    def test_a_handler_error_lands_in_the_issues_log(self):
        with mock.patch("wanderlost.search.search", side_effect=RuntimeError("fictional failure")):
            s, d = self.call(self.admin, "GET", "/api/search?q=x")
        self.assertEqual(s, 500)
        last = admin_file(self.dir, "issues.jsonl")[-1]
        self.assertEqual((last["source"], last["level"]), ("request", "error"))
        self.assertIn("fictional failure", last["message"])
        self.assertIn("/api/search", last["message"])
        self.assertEqual(self.panel("issues")["entries"][0]["message"], last["message"])

    def test_a_failed_scheduled_job_lands_in_the_issues_log(self):
        app = self.srv.httpd.app
        with mock.patch.object(fx, "http_get", side_effect=fx.FxError("could not reach the ECB (fictional)")):
            result = app.scheduler.run_job("fx-refresh")
        self.assertEqual(result["status"], "failed")
        last = admin_file(self.dir, "issues.jsonl")[-1]
        self.assertEqual((last["source"], last["level"]), ("job fx-refresh", "error"))
        self.assertIn("ECB", last["message"])


if __name__ == "__main__":
    unittest.main()
