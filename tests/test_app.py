"""End-to-end API tests. Each test runs a real server on a free port against
a fresh temporary data directory. Only fictional data is used."""

import http.client
import json
import os
import re
import shutil
import tempfile
import threading
import unittest
import urllib.parse

os.environ.setdefault("WANDERLOST_QUIET", "1")

from wanderlost.server import Config, make_server  # noqa: E402
from wanderlost.sample import SAMPLE_NAME  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
JPG = b"\xff\xd8\xff\xe0" + b"\x00" * 32
PDF = b"%PDF-1.4\n%fictional test file\n"


class Server:
    def __init__(self, data_dir, rearm=True, **env):
        # The scheduler thread stays off in tests (no job may reach the
        # network on its own); scheduler tests drive it directly. So does the
        # new-trip cover search; test_auto_cover.py turns it on with a fake source.
        # First-run setup is armed (audit M2: with no accounts and nothing
        # armed, the app answers 503): a fresh temp dir then runs in local
        # setup mode, the old "open" mode, for these 127.0.0.1 requests.
        # tests/test_setup_gate.py covers the other states.
        e = {"DATA_DIR": data_dir, "PORT": "0", "HOST": "127.0.0.1", "WANDERLOST_SCHEDULER": "off",
             "WANDERLOST_AUTO_COVER": "off", "WANDERLOST_INITIAL_SETUP": "on"}
        e.update(env)
        if rearm:
            rearm_if_needed(data_dir)
        self.httpd = make_server(Config(e))
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def request(self, method, path, body=None, headers=None, raw=False):
        h = {"X-Wanderlost": "1"}
        h.update(headers or {})
        data = body
        if body is not None and not isinstance(body, bytes):
            data = json.dumps(body).encode()
            h.setdefault("Content-Type", "application/json")
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request(method, path, body=data, headers=h)
        r = conn.getresponse()
        payload = r.read()
        conn.close()
        if raw:
            return r.status, payload, r
        try:
            return r.status, json.loads(payload or b"null")
        except ValueError:
            return r.status, payload


def rearm_if_needed(data_dir):
    """A restart of a no-account test server over data it wrote: the env
    switch counts only for a fresh folder, so re-arm setup on the "host" as
    an operator would (DATA_DIR/initial-setup.arm), and persistence tests keep
    testing persistence. Folders with accounts, or fresh ones, are left alone."""
    from wanderlost import setupgate
    users = os.path.join(data_dir, "users.json")
    try:
        with open(users, encoding="utf-8") as f:
            if json.load(f).get("users"):
                return
    except (OSError, ValueError, AttributeError):
        pass
    if setupgate.holds_app_data(data_dir):
        arm = os.path.join(data_dir, setupgate.ARM_NAME)
        open(arm, "a").close()
        marker = os.path.join(data_dir, setupgate.MARKER_NAME)
        if os.path.exists(marker):  # the re-arm must be newer than the marker
            t = os.stat(marker).st_mtime + 2
            os.utime(arm, (t, t))


def cookie_value(r, name):
    """The `name=value` pair a response sets, or None."""
    for c in r.msg.get_all("Set-Cookie") or []:
        if c.startswith(name + "="):
            return c.split(";")[0]
    return None


def form_post(srv, path, fields, cookie=""):
    """Fill in one of the sign-in forms like a browser: GET it (for the
    wl_form cookie and the token echoing it), then POST the fields."""
    _, body, r = srv.request("GET", path, headers={"Cookie": cookie} if cookie else None, raw=True)
    token = re.search(rb'name="form_token" value="([^"]+)"', body).group(1).decode()
    jar = "; ".join(c for c in (cookie, cookie_value(r, "wl_form")) if c)
    data = urllib.parse.urlencode(dict(fields, form_token=token)).encode()
    return srv.request("POST", path, data, {"Content-Type": "application/x-www-form-urlencoded", "Cookie": jar},
                       raw=True)


def two_factor_code(srv, uid, secret):
    """(code, time) for the next time step this account has not used, so a
    test can sign in many times a second without tripping replay
    protection. The server must be run with totp.clock pinned to `time`."""
    from wanderlost import totp
    user = srv.httpd.app.users.get(uid) or {}
    t = max(totp.clock(), (user.get("totp_last_step", -1) + 1) * totp.STEP) + 1
    return totp.code_at(secret, t), t


def complete_2fa(srv, s, r, cookie=""):
    """After a password step that answered 303 -> /login/2fa: enter the
    code (enrolling first when the page offers a key), as a person with an
    authenticator app would. (status, "wl_session=..." or None, response)."""
    from unittest import mock
    from wanderlost import totp
    if s != 303 or r.getheader("Location") != "/login/2fa":
        return s, cookie_value(r, "wl_session"), r
    pending = cookie_value(r, "wl_2fa")
    jar = "; ".join(c for c in (cookie, pending) if c)
    _, body, r2 = srv.request("GET", "/login/2fa", headers={"Cookie": jar}, raw=True)
    token = re.search(rb'name="form_token" value="([^"]+)"', body).group(1).decode()
    jar = "; ".join(c for c in (jar, cookie_value(r2, "wl_form")) if c)
    uid = srv.httpd.app.pending_2fa.get(pending.split("=", 1)[1])["user_id"]
    m = re.search(rb'data-secret="([A-Z2-7]+)"', body)
    secret = m.group(1).decode() if m else srv.httpd.app.users.get(uid)["totp_secret"]
    code, t = two_factor_code(srv, uid, secret)
    data = urllib.parse.urlencode({"code": code, "form_token": token}).encode()
    with mock.patch.object(totp, "clock", lambda: t):
        s, _, r = srv.request("POST", "/login/2fa", data, {"Content-Type": "application/x-www-form-urlencoded",
                                                          "Cookie": jar}, raw=True)
    return s, cookie_value(r, "wl_session"), r


def require_two_factor(srv, username):
    """Server-side shortcut (no HTTP): the master 2FA switch on, the account
    switched on and enrolled with a fresh secret, as an admin and the account
    holder would do through Settings. Returns (user id, secret)."""
    from unittest import mock
    from wanderlost import totp
    app = srv.httpd.app
    app.auth_settings.update({"two_factor": True})
    uid = app.users.by_username(username)["id"]
    app.users.set_two_factor(uid, True)
    secret = totp.new_secret()
    code, t = two_factor_code(srv, uid, secret)
    with mock.patch.object(totp, "clock", lambda: t):
        assert app.users.enroll_totp(uid, secret, code)
    return uid, secret


def sign_in(srv, password, username=""):
    """(status, "wl_session=..." or None, response) for a sign-in, through
    the two-step code when the account needs one."""
    s, _, r = form_post(srv, "/login", {"username": username, "password": password})
    return complete_2fa(srv, s, r)


def sign_out(srv, cookie):
    """POST /logout as the page does, with the session's CSRF token."""
    csrf = srv.request("GET", "/api/me", headers={"Cookie": cookie})[1]["csrf"]
    return srv.request("POST", "/logout", urllib.parse.urlencode({"csrf": csrf}).encode(),
                       {"Cookie": cookie, "Content-Type": "application/x-www-form-urlencoded"}, raw=True)


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="wanderlost-test-")
        self.srv = Server(self.dir)

    def tearDown(self):
        self.srv.stop()
        shutil.rmtree(self.dir, ignore_errors=True)

    def req(self, *a, **k):
        return self.srv.request(*a, **k)

    def ok(self, method, path, body=None, status=200):
        s, d = self.req(method, path, body)
        self.assertEqual(s, status, d)
        return d

    def new_trip(self, name="Test trip to Nowhere Bay"):
        return self.ok("POST", "/api/trips", {"name": name}, 201)

    def upload(self, slug, role, target, name, data, status=201):
        q = urllib.parse.urlencode({"role": role, "target": target, "name": name})
        s, d = self.req("POST", "/api/trips/%s/upload?%s" % (slug, q), data,
                        {"Content-Type": "application/octet-stream"})
        self.assertEqual(s, status, d)
        return d

    def restart(self):
        self.srv.stop()
        self.srv = Server(self.dir)

    def disk(self, slug):
        with open(os.path.join(self.dir, "trips", slug, "trip.json")) as f:
            return json.load(f)


class StartupTests(Base):
    def test_empty_data_dir(self):
        self.assertEqual(self.ok("GET", "/api/trips"), {"trips": []})
        self.assertTrue(os.path.isdir(os.path.join(self.dir, "trips")))

    def test_missing_data_dir_is_created(self):
        self.srv.stop()
        nested = os.path.join(self.dir, "does", "not", "exist")
        self.srv = Server(nested)
        self.assertEqual(self.ok("GET", "/api/trips"), {"trips": []})

    def test_ui_and_assets_served(self):
        s, body, _ = self.req("GET", "/", raw=True)
        self.assertEqual(s, 200)
        # fingerprinted URLs (perf pass, Dec 4): /static/v/<digest>/<file>
        self.assertIn(b'<script type="module" src="/static/js/main.js">', re.sub(rb"/static/v/[0-9a-f]{12}/", b"/static/", body))
        for path in ("/static/js/main.js", "/static/js/boot.js", "/static/app.css", "/static/vendor/leaflet/leaflet.js"):
            self.assertEqual(self.req("GET", path, raw=True)[0], 200, path)

    def test_security_headers(self):
        _, _, r = self.req("GET", "/", raw=True)
        csp = r.getheader("Content-Security-Policy")
        self.assertIn("script-src 'self'", csp)
        self.assertIn("https://tile.openstreetmap.org", csp)
        self.assertEqual(r.getheader("X-Content-Type-Options"), "nosniff")

    def test_static_traversal_blocked(self):
        for p in ("/static/../server.py", "/static/%2e%2e/server.py", "/static/..%2fstore.py"):
            self.assertEqual(self.req("GET", p, raw=True)[0], 404, p)

    def test_config(self):
        c = self.ok("GET", "/api/config")
        self.assertFalse(c["password"])
        self.assertIn("{z}", c["tile_url"])


class TripTests(Base):
    def test_trip_create_edit_delete(self):
        t = self.new_trip()
        slug = t["slug"]
        self.assertEqual(slug, "test-trip-to-nowhere-bay")
        self.assertEqual(t["days"], [])
        t = self.ok("PATCH", "/api/trips/" + slug, {"name": "Renamed trip", "start_date": "2030-01-02",
                                                    "end_date": "2030-01-05", "summary": "S", "notes": "N"})
        self.assertEqual(t["name"], "Renamed trip")
        self.assertEqual(self.disk(slug)["end_date"], "2030-01-05")
        listing = self.ok("GET", "/api/trips")["trips"]
        self.assertEqual([x["name"] for x in listing], ["Renamed trip"])
        self.ok("DELETE", "/api/trips/" + slug)
        self.assertEqual(self.ok("GET", "/api/trips")["trips"], [])
        self.assertEqual(self.req("GET", "/api/trips/" + slug)[0], 404)
        self.assertEqual(len(os.listdir(os.path.join(self.dir, ".trash"))), 1)  # moved, not erased

    def test_slug_collision(self):
        a, b = self.new_trip("Same"), self.new_trip("Same")
        self.assertEqual((a["slug"], b["slug"]), ("same", "same-2"))

    def test_untitled_and_bad_fields(self):
        self.assertEqual(self.new_trip("")["name"], "Untitled trip")
        slug = self.new_trip()["slug"]
        self.assertEqual(self.req("PATCH", "/api/trips/" + slug, {"name": 5})[0], 400)
        self.assertEqual(self.req("PATCH", "/api/trips/" + slug, {"days": []})[0], 400)
        self.assertEqual(self.req("PATCH", "/api/trips/" + slug, {"format": "x"})[0], 400)

    def test_writes_need_header_and_json(self):
        slug = self.new_trip()["slug"]
        s, _ = self.req("PATCH", "/api/trips/" + slug, {"name": "x"}, {"X-Wanderlost": "0"})
        self.assertEqual(s, 403)
        s, _ = self.req("PATCH", "/api/trips/" + slug, b'{"name":"x"}', {"Content-Type": "text/plain"})
        self.assertEqual(s, 415)

    def test_bad_slug(self):
        for slug in ("..", "UPPER", "a%2f..", "-x"):
            self.assertEqual(self.req("GET", "/api/trips/" + slug)[0], 404, slug)


class DayEntryTests(Base):
    def setUp(self):
        super().setUp()
        self.slug = self.new_trip()["slug"]
        self.base = "/api/trips/" + self.slug

    def add_day(self, title, **kw):
        kw["title"] = title
        return self.ok("POST", self.base + "/days", kw, 201)["item"]

    def add_entry(self, day_id, title, **kw):
        kw["title"] = title
        return self.ok("POST", "%s/days/%s/entries" % (self.base, day_id), kw, 201)["item"]

    def titles(self, trip=None):
        trip = trip or self.ok("GET", self.base)
        return [[e["title"] for e in d["entries"]] for d in trip["days"]]

    def test_day_crud_and_reorder(self):
        d1 = self.add_day("First", date="2030-01-02")
        d2 = self.add_day("Second")
        d3 = self.add_day("Third")
        self.assertTrue(d1["id"].startswith("d-"))
        r = self.ok("PATCH", self.base + "/items/" + d2["id"], {"title": "Renamed day", "notes": "x"})
        self.assertEqual(r["item"]["title"], "Renamed day")
        r = self.ok("POST", self.base + "/move", {"id": d3["id"], "index": 0})
        self.assertEqual([d["title"] for d in r["trip"]["days"]], ["Third", "First", "Renamed day"])
        r = self.ok("DELETE", self.base + "/items/" + d1["id"])
        self.assertEqual([d["title"] for d in r["trip"]["days"]], ["Third", "Renamed day"])
        self.assertEqual([d["title"] for d in self.disk(self.slug)["days"]], ["Third", "Renamed day"])

    def test_day_map_view(self):
        d = self.add_day("D")
        r = self.ok("PATCH", self.base + "/items/" + d["id"], {"map_view": {"lat": 1.5, "lng": 2, "zoom": 12}})
        self.assertEqual(r["item"]["map_view"], {"lat": 1.5, "lng": 2, "zoom": 12})
        self.assertEqual(self.req("PATCH", self.base + "/items/" + d["id"], {"map_view": {"lat": "x"}})[0], 400)
        r = self.ok("PATCH", self.base + "/items/" + d["id"], {"map_view": None})
        self.assertIsNone(r["item"]["map_view"])

    def test_day_color_override(self):
        d = self.add_day("D")
        self.assertIsNone(d["color"])  # no override: the automatic palette colour
        r = self.ok("PATCH", self.base + "/items/" + d["id"], {"color": "#C23B5A"})
        self.assertEqual(r["item"]["color"], "#c23b5a")  # stored lower-case
        self.assertEqual(self.disk(self.slug)["days"][0]["color"], "#c23b5a")
        self.assertEqual(self.req("PATCH", self.base + "/items/" + d["id"], {"color": "red"})[0], 400)
        self.assertEqual(self.req("PATCH", self.base + "/items/" + d["id"], {"color": "#12345"})[0], 400)
        r = self.ok("PATCH", self.base + "/items/" + d["id"], {"color": None})
        self.assertIsNone(r["item"]["color"])  # back to automatic

    def test_entry_crud(self):
        d = self.add_day("D")
        e = self.add_entry(d["id"], "Lighthouse (fictional)", time="09:00", lat=10.5, lng=-20.25)
        self.assertTrue(e["id"].startswith("e-"))
        self.assertEqual((e["lat"], e["lng"], e["photos"], e["attachments"]), (10.5, -20.25, [], []))
        fields = {"title": "Renamed", "category": "activity", "time": "10:00", "end_time": "11:00",
                  "address": "1 Imaginary Road", "notes": "n", "cost": "12.50", "confirmation": "ABC",
                  "link": "https://example.com/", "lat": None, "lng": None,
                  "travel": {"mode": "walk", "duration": "10 min", "note": ""}}
        r = self.ok("PATCH", self.base + "/items/" + e["id"], fields)
        for k, v in fields.items():
            self.assertEqual(r["item"][k], v, k)
        on_disk = self.disk(self.slug)["days"][0]["entries"][0]
        self.assertEqual(on_disk["travel"]["duration"], "10 min")
        self.ok("DELETE", self.base + "/items/" + e["id"])
        self.assertEqual(self.titles(), [[]])

    def test_entry_validation(self):
        d = self.add_day("D")
        e = self.add_entry(d["id"], "E")
        for bad in ({"lat": 200}, {"lng": "east"}, {"travel": "x"}, {"travel": {"speed": "1"}},
                    {"photos": []}, {"id": "e-other"}, {"title": ["x"]}):
            self.assertEqual(self.req("PATCH", self.base + "/items/" + e["id"], bad)[0], 400, bad)
        self.assertEqual(self.req("PATCH", self.base + "/items/e-missing", {"title": "x"})[0], 404)
        self.assertEqual(self.req("POST", self.base + "/days/d-missing/entries", {"title": "x"})[0], 404)

    def test_entry_insert_index_and_reorder_within_day(self):
        d = self.add_day("D")
        a = self.add_entry(d["id"], "A")
        self.add_entry(d["id"], "C")
        self.add_entry(d["id"], "B", index=1)
        self.assertEqual(self.titles(), [["A", "B", "C"]])
        self.ok("POST", self.base + "/move", {"id": a["id"], "to": d["id"], "index": 2})
        self.assertEqual(self.titles(), [["B", "C", "A"]])
        self.ok("POST", self.base + "/move", {"id": a["id"], "index": 0})
        self.assertEqual(self.titles(), [["A", "B", "C"]])

    def test_entry_move_between_days(self):
        d1, d2 = self.add_day("One"), self.add_day("Two")
        a = self.add_entry(d1["id"], "A")
        self.add_entry(d1["id"], "B")
        self.add_entry(d2["id"], "X")
        self.ok("POST", self.base + "/move", {"id": a["id"], "to": d2["id"], "index": 1})
        self.assertEqual(self.titles(), [["B"], ["X", "A"]])
        self.ok("POST", self.base + "/move", {"id": a["id"], "to": d1["id"], "index": 99})
        self.assertEqual(self.titles(), [["B", "A"], ["X"]])
        self.assertEqual(self.titles(self.disk(self.slug)), [["B", "A"], ["X"]])
        self.assertEqual(self.req("POST", self.base + "/move", {"id": d1["id"], "to": d2["id"], "index": 0})[0], 400)
        self.assertEqual(self.req("POST", self.base + "/move", {"id": a["id"], "index": "1"})[0], 400)

    def test_flights_and_reservations(self):
        f = self.ok("POST", self.base + "/flights", {"airline": "Example Air", "flight_number": "EX 1"}, 201)["item"]
        self.ok("POST", self.base + "/flights", {"flight_number": "EX 2"}, 201)
        r = self.ok("PATCH", self.base + "/items/" + f["id"], {
            "from_airport": "Alpha Field", "to_airport": "Beta Field", "depart": "2030-01-02T08:00",
            "arrive": "2030-01-02T10:00", "confirmation": "QWE", "seat": "1A"})
        self.assertEqual(r["item"]["confirmation"], "QWE")
        r = self.ok("POST", self.base + "/move", {"id": f["id"], "index": 1})
        self.assertEqual([x["flight_number"] for x in r["trip"]["flights"]], ["EX 2", "EX 1"])
        res = self.ok("POST", self.base + "/reservations", {"title": "Inn", "kind": "lodging", "confirmation": "Z9"}, 201)["item"]
        self.assertEqual(self.disk(self.slug)["reservations"][0]["confirmation"], "Z9")
        self.ok("DELETE", self.base + "/items/" + res["id"])
        self.ok("DELETE", self.base + "/items/" + f["id"])
        t = self.ok("GET", self.base)
        self.assertEqual((len(t["flights"]), len(t["reservations"])), (1, 0))


class ChecklistExpenseTests(Base):
    def setUp(self):
        super().setUp()
        self.slug = self.new_trip()["slug"]
        self.base = "/api/trips/" + self.slug

    def add_todo(self, label, **kw):
        kw["label"] = label
        return self.ok("POST", self.base + "/checklist", kw, 201)["item"]

    def add_expense(self, label, **kw):
        kw["label"] = label
        return self.ok("POST", self.base + "/expenses", kw, 201)["item"]

    def patch(self, oid, body, status=200):
        s, d = self.req("PATCH", self.base + "/items/" + oid, body)
        self.assertEqual(s, status, d)
        return d

    def test_new_trip_has_empty_sections(self):
        t = self.ok("GET", self.base)
        self.assertEqual((t["checklist"], t["expenses"]), ([], []))

    def test_checklist_crud_and_reorder(self):
        a = self.add_todo("Book the ferry")
        self.assertRegex(a["id"], r"^c-[0-9a-f]{8}$")
        self.assertEqual(a, {"id": a["id"], "label": "Book the ferry", "notes": "", "done": False,
                             "version": 1, "updated_by": "_open", "updated_at": a["updated_at"]})
        b = self.add_todo("Pack", notes="Rain jacket", done=True)
        self.assertTrue(b["done"])
        c = self.add_todo("First", index=0)
        labels = lambda t: [x["label"] for x in t["checklist"]]  # noqa: E731
        self.assertEqual(labels(self.ok("GET", self.base)), ["First", "Book the ferry", "Pack"])
        r = self.patch(a["id"], {"label": "Book the ferry (fictional)", "notes": "Morning sailing"})
        self.assertEqual((r["item"]["label"], r["item"]["notes"]), ("Book the ferry (fictional)", "Morning sailing"))
        r = self.ok("POST", self.base + "/move", {"id": c["id"], "index": 2})
        self.assertEqual(labels(r["trip"]), ["Book the ferry (fictional)", "Pack", "First"])
        self.assertEqual(labels(self.disk(self.slug)), ["Book the ferry (fictional)", "Pack", "First"])
        r = self.ok("DELETE", self.base + "/items/" + b["id"])
        self.assertEqual(labels(r["trip"]), ["Book the ferry (fictional)", "First"])
        self.assertEqual(self.req("POST", self.base + "/move", {"id": a["id"], "to": "d-x", "index": 0})[0], 400)

    def test_toggle_persists(self):
        a = self.add_todo("Toggle me")
        self.assertTrue(self.patch(a["id"], {"done": True})["item"]["done"])
        self.assertIs(self.disk(self.slug)["checklist"][0]["done"], True)
        self.restart()
        self.assertIs(self.ok("GET", self.base)["checklist"][0]["done"], True)
        self.patch(a["id"], {"done": False})
        self.assertIs(self.disk(self.slug)["checklist"][0]["done"], False)

    def test_checklist_validation(self):
        a = self.add_todo("A")
        for bad in ({"done": "yes"}, {"done": 1}, {"label": 5}, {"amount": 3}, {"id": "c-other"}):
            self.patch(a["id"], bad, 400)
        self.assertEqual(self.req("POST", self.base + "/checklist", {"done": "no"})[0], 400)
        self.assertEqual(self.ok("GET", self.base)["checklist"][0]["done"], False)

    def test_expense_crud_and_reorder(self):
        a = self.add_expense("Ferry tickets", category="Transport", amount=84.5, status="paid")
        self.assertRegex(a["id"], r"^x-[0-9a-f]{8}$")
        self.assertEqual(a, {"id": a["id"], "label": "Ferry tickets", "category": "Transport", "amount": 84.5,
                             "currency": "USD", "status": "paid", "detail": "",
                             "version": 1, "updated_by": "_open", "updated_at": a["updated_at"]})
        b = self.add_expense("Inn", amount="1,240.00", currency="eur", status="planned")
        self.assertEqual((b["amount"], b["currency"]), (1240.0, "EUR"))
        fields = {"label": "Inn, 2 nights", "category": "Lodging", "amount": "240", "currency": "GBP",
                  "status": "estimated", "detail": "Pay at check-in"}
        r = self.patch(b["id"], fields)
        expect = dict(fields, amount=240.0)
        for k, v in expect.items():
            self.assertEqual(r["item"][k], v, k)
        self.assertEqual(self.disk(self.slug)["expenses"][1]["amount"], 240.0)
        r = self.ok("POST", self.base + "/move", {"id": b["id"], "index": 0})
        self.assertEqual([x["label"] for x in r["trip"]["expenses"]], ["Inn, 2 nights", "Ferry tickets"])
        self.assertEqual(self.patch(a["id"], {"amount": None})["item"]["amount"], None)
        self.assertEqual(self.patch(a["id"], {"amount": ""})["item"]["amount"], None)
        self.assertEqual(self.patch(a["id"], {"currency": ""})["item"]["currency"], "USD")
        self.ok("DELETE", self.base + "/items/" + a["id"])
        self.assertEqual([x["id"] for x in self.disk(self.slug)["expenses"]], [b["id"]])

    def test_expense_validation(self):
        a = self.add_expense("A", amount=10)
        for bad in ({"amount": "ten"}, {"amount": True}, {"amount": [1]}, {"amount": "NaN"},
                    {"currency": "dollars"}, {"currency": 840}, {"label": None, "extra": 1}):
            self.patch(a["id"], bad, 400)
        self.assertEqual(self.req("POST", self.base + "/expenses", {"amount": "junk"})[0], 400)
        self.assertEqual(self.ok("GET", self.base)["expenses"][0]["amount"], 10)

    def test_restart_round_trip_with_both_sections(self):
        self.add_todo("One", done=True)
        self.add_todo("Two", notes="multi\nline ✓")
        self.add_expense("Flights", amount=412, currency="USD", status="paid")
        self.add_expense("Unknown cost")
        before = self.ok("GET", self.base)
        self.assertEqual((len(before["checklist"]), len(before["expenses"])), (2, 2))
        self.restart()
        self.assertEqual(self.ok("GET", self.base), before)

    def test_old_file_without_new_keys(self):
        slug = "older-format"
        path = os.path.join(self.dir, "trips", slug, "trip.json")
        os.makedirs(os.path.dirname(path))
        old = {"format": "wanderlost-trip", "version": 1, "name": "Older trip to Nowhere Bay",
               "summary": "", "start_date": "", "end_date": "", "notes": "Checklist: pack (fictional)",
               "cover": None, "days": [], "flights": [], "reservations": [], "documents": []}
        with open(path, "w") as f:
            json.dump(old, f, indent=2)
        with open(path, "rb") as f:
            raw = f.read()
        t = self.ok("GET", "/api/trips/" + slug)
        self.assertEqual((t["checklist"], t["expenses"]), ([], []))
        self.assertEqual(t["notes"], old["notes"])
        with open(path, "rb") as f:
            self.assertEqual(f.read(), raw)  # loading did not rewrite the file
        self.assertFalse(os.path.exists(path + ".bak"))
        # The first write adds the new keys.
        self.ok("POST", "/api/trips/%s/checklist" % slug, {"label": "Pack"}, 201)
        self.assertEqual(len(self.disk(slug)["checklist"]), 1)
        self.assertEqual(self.disk(slug)["expenses"], [])

    def test_hand_edited_sections_are_coerced(self):
        slug = "hand-budget"
        os.makedirs(os.path.join(self.dir, "trips", slug))
        hand = {
            "name": "Hand-written budget",
            "checklist": [{"label": "No id", "done": "yes", "extra": 1}, {"label": "Num", "done": 0},
                          {"id": "dup", "label": "A"}, {"id": "dup", "label": "B", "done": True}, "junk"],
            "expenses": [{"label": "String amount", "amount": "84.50", "currency": "eur"},
                         {"label": "Separators", "amount": " 1,234.5 "},
                         {"label": "Junk amount", "amount": "about forty", "currency": None},
                         {"label": "Bool amount", "amount": True, "status": "paid"},
                         {"label": "Number label", "amount": 7, "category": 3}],
        }
        with open(os.path.join(self.dir, "trips", slug, "trip.json"), "w") as f:
            json.dump(hand, f)
        t = self.ok("GET", "/api/trips/" + slug)
        c = t["checklist"]
        self.assertEqual([x["done"] for x in c], [True, False, False, True, False])
        self.assertEqual(c[0]["extra"], 1)
        self.assertEqual(len({x["id"] for x in c}), 5)
        self.assertTrue(all(x["id"].startswith("c-") or x["id"] == "dup" for x in c))
        x = t["expenses"]
        self.assertEqual([e["amount"] for e in x], [84.5, 1234.5, None, None, 7])
        self.assertEqual([e["currency"] for e in x], ["EUR", "USD", "USD", "USD", "USD"])
        self.assertEqual(x[4]["category"], "3")
        self.assertTrue(all(e["id"].startswith("x-") for e in x))
        # Repaired ids were saved, so they stay stable.
        self.restart()
        self.assertEqual(self.ok("GET", "/api/trips/" + slug)["expenses"], x)

    def test_sections_cannot_be_replaced_wholesale(self):
        self.assertEqual(self.req("PATCH", self.base, {"checklist": []})[0], 400)
        self.assertEqual(self.req("PATCH", self.base, {"expenses": []})[0], 400)


class UploadTests(Base):
    def setUp(self):
        super().setUp()
        self.slug = self.new_trip()["slug"]
        self.base = "/api/trips/" + self.slug
        self.day = self.ok("POST", self.base + "/days", {"title": "D"}, 201)["item"]
        self.entry = self.ok("POST", "%s/days/%s/entries" % (self.base, self.day["id"]), {"title": "E"}, 201)["item"]

    def fetch(self, rel):
        return self.req("GET", "/files/%s/%s" % (self.slug, rel), raw=True)

    def test_trip_document_upload_and_download(self):
        r = self.upload(self.slug, "attachment", "trip", "notes.txt", "fictional notes\n".encode())
        item = r["item"]
        self.assertEqual((item["name"], item["type"], item["size"]), ("notes.txt", "text/plain", 16))
        self.assertTrue(item["file"].startswith("attachments/"))
        s, body, resp = self.fetch(item["file"])
        self.assertEqual((s, body), (200, b"fictional notes\n"))
        self.assertTrue(resp.getheader("Content-Type").startswith("text/plain"))
        self.assertEqual(resp.getheader("X-Content-Type-Options"), "nosniff")
        self.assertEqual(self.disk(self.slug)["documents"][0]["file"], item["file"])

    def test_entry_attachment_rename_replace_remove(self):
        item = self.upload(self.slug, "attachment", self.entry["id"], "ticket.pdf", PDF)["item"]
        path = os.path.join(self.dir, "trips", self.slug, item["file"])
        self.assertTrue(os.path.isfile(path))
        r = self.ok("PATCH", self.base + "/items/" + item["id"], {"name": "Ferry ticket"})
        self.assertEqual(r["item"]["name"], "Ferry ticket")
        new = self.upload(self.slug, "replace", item["id"], "ticket2.png", PNG)["item"]
        self.assertEqual(new["id"], item["id"])
        self.assertFalse(os.path.exists(path))
        self.assertEqual(self.fetch(new["file"])[0], 200)
        self.ok("DELETE", self.base + "/items/" + item["id"])
        self.assertFalse(os.path.exists(os.path.join(self.dir, "trips", self.slug, new["file"])))

    def test_reservation_and_flight_attachments(self):
        res = self.ok("POST", self.base + "/reservations", {"title": "R"}, 201)["item"]
        fl = self.ok("POST", self.base + "/flights", {}, 201)["item"]
        self.upload(self.slug, "attachment", res["id"], "a.jpg", JPG)
        self.upload(self.slug, "attachment", fl["id"], "b.pdf", PDF)
        t = self.ok("GET", self.base)
        self.assertEqual(len(t["reservations"][0]["attachments"]), 1)
        self.assertEqual(len(t["flights"][0]["attachments"]), 1)
        self.upload(self.slug, "attachment", self.day["id"], "c.pdf", PDF, status=400)

    def test_cover_replace_and_remove(self):
        c1 = self.upload(self.slug, "cover", "trip", "cover.png", PNG)["item"]
        p1 = os.path.join(self.dir, "trips", self.slug, c1["file"])
        self.assertTrue(c1["file"].startswith("images/") and os.path.isfile(p1))
        c2 = self.upload(self.slug, "cover", "trip", "cover2.jpg", JPG)["item"]
        self.assertFalse(os.path.exists(p1))
        self.ok("PATCH", self.base + "/items/" + c2["id"], {"caption": "A caption"})
        self.assertEqual(self.ok("GET", self.base)["cover"]["caption"], "A caption")
        t = self.ok("PATCH", self.base, {"cover": None})
        self.assertIsNone(t["cover"])
        self.assertFalse(os.path.exists(os.path.join(self.dir, "trips", self.slug, c2["file"])))

    def test_entry_photos(self):
        p = self.upload(self.slug, "photo", self.entry["id"], "view.jpg", JPG)["item"]
        self.upload(self.slug, "photo", self.entry["id"], "view2.png", PNG)
        self.ok("PATCH", self.base + "/items/" + p["id"], {"caption": "Harbour"})
        e = self.ok("GET", self.base)["days"][0]["entries"][0]
        self.assertEqual([x["caption"] for x in e["photos"]], ["Harbour", ""])
        self.upload(self.slug, "replace", p["id"], "doc.pdf", PDF, status=415)
        # Deleting the entry deletes its files.
        self.ok("DELETE", self.base + "/items/" + self.entry["id"])
        self.assertEqual(os.listdir(os.path.join(self.dir, "trips", self.slug, "images")), [])

    def test_rejected_uploads(self):
        self.upload(self.slug, "attachment", "trip", "x.exe", b"MZ", status=415)
        self.upload(self.slug, "attachment", "trip", "x.html", b"<p>", status=415)
        self.upload(self.slug, "attachment", "trip", "fake.pdf", b"<script>", status=415)
        self.upload(self.slug, "attachment", "trip", "fake.png", JPG, status=415)
        self.upload(self.slug, "attachment", "trip", "bin.txt", b"\xff\xfe\x00\x00", status=415)
        self.upload(self.slug, "photo", self.entry["id"], "doc.pdf", PDF, status=415)
        self.upload(self.slug, "attachment", "trip", "empty.txt", b"", status=400)
        self.upload(self.slug, "attachment", "e-missing", "a.txt", b"x", status=404)
        self.assertEqual(os.listdir(os.path.join(self.dir, "trips", self.slug, "attachments")), [])

    def test_upload_size_limit(self):
        self.srv.stop()
        self.srv = Server(self.dir, MAX_UPLOAD_MB="0.001")
        self.upload(self.slug, "attachment", "trip", "big.txt", b"x" * 5000, status=413)

    def test_unsafe_names_and_paths(self):
        item = self.upload(self.slug, "attachment", "trip", "../../evil name!.txt", b"ok")["item"]
        self.assertRegex(item["file"], r"^attachments/[0-9a-f]{8}-evil-name\.txt$")
        self.assertEqual(item["name"], "evil name!.txt")
        for p in ("/files/%s/../trip.json" % self.slug, "/files/%s/trip.json" % self.slug,
                  "/files/%s/attachments/%%2e%%2e%%2ftrip.json" % self.slug, "/files/../etc/passwd"):
            self.assertEqual(self.req("GET", p, raw=True)[0], 404, p)


class PersistenceTests(Base):
    def test_restart_round_trip(self):
        t = self.ok("POST", "/api/sample", None, 201)
        slug = t["slug"]
        before = self.ok("GET", "/api/trips/" + slug)
        self.assertEqual(before["name"], SAMPLE_NAME)
        self.assertEqual(len(before["days"]), 3)
        self.assertEqual([c["done"] for c in before["checklist"]], [True, True, False, False])
        self.assertEqual(len(before["expenses"]), 3)
        self.restart()
        after = self.ok("GET", "/api/trips/" + slug)
        self.assertEqual(before, after)
        self.assertEqual(self.req("GET", "/files/%s/%s" % (slug, after["cover"]["file"]), raw=True)[0], 200)

    def test_edit_then_restart(self):
        slug = self.new_trip()["slug"]
        base = "/api/trips/" + slug
        d = self.ok("POST", base + "/days", {"title": "Ünïcödé day ✈"}, 201)["item"]
        self.ok("POST", "%s/days/%s/entries" % (base, d["id"]), {"title": "E", "lat": 1, "lng": 2, "notes": "line1\nline2"}, 201)
        before = self.ok("GET", base)
        self.restart()
        self.assertEqual(self.ok("GET", base), before)

    def test_hand_edited_file_is_tolerated(self):
        slug = "hand-made"
        os.makedirs(os.path.join(self.dir, "trips", slug))
        hand = {
            "name": "Hand-written trip",
            "custom_key": {"kept": True},
            "days": [
                {"title": "No id here", "entries": [
                    {"title": "String coords", "lat": "12.5", "lng": "-3", "travel": "20 min"},
                    {"title": "Dup id", "id": "same"}, {"title": "Dup id 2", "id": "same"},
                    "not an object"]},
            ],
            "flights": "should be a list",
            "cover": {"file": "../../outside.png"},
            "documents": [{"file": "/etc/passwd", "name": "x"}],
        }
        with open(os.path.join(self.dir, "trips", slug, "trip.json"), "w") as f:
            json.dump(hand, f)
        self.restart()
        t = self.ok("GET", "/api/trips/" + slug)
        e = t["days"][0]["entries"]
        self.assertEqual((e[0]["lat"], e[0]["lng"]), (12.5, -3.0))
        self.assertEqual(e[0]["travel"], {"mode": "", "duration": "20 min", "note": ""})
        ids = [x["id"] for x in e]
        self.assertEqual(len(set(ids)), 4)
        self.assertEqual(t["flights"], [])
        self.assertEqual(t["documents"][0]["file"], "")
        self.assertIsNone(t["cover"])
        self.assertEqual(t["custom_key"], {"kept": True})
        # Ids were persisted, so they stay stable across reads and restarts.
        self.restart()
        self.assertEqual([x["id"] for x in self.ok("GET", "/api/trips/" + slug)["days"][0]["entries"]], ids)
        self.ok("PATCH", "/api/trips/%s/items/%s" % (slug, ids[1]), {"title": "Edited"})

    def test_broken_json_reported_not_overwritten(self):
        slug = "broken"
        os.makedirs(os.path.join(self.dir, "trips", slug))
        path = os.path.join(self.dir, "trips", slug, "trip.json")
        with open(path, "w") as f:
            f.write('{"name": "oops",')
        listing = self.ok("GET", "/api/trips")["trips"]
        self.assertIn("error", listing[0])
        self.assertEqual(self.req("GET", "/api/trips/" + slug)[0], 422)
        self.assertEqual(self.req("PATCH", "/api/trips/" + slug, {"name": "x"})[0], 422)
        with open(path) as f:
            self.assertEqual(f.read(), '{"name": "oops",')

    def test_backup_written(self):
        slug = self.new_trip()["slug"]
        self.ok("PATCH", "/api/trips/" + slug, {"name": "Second name"})
        with open(os.path.join(self.dir, "trips", slug, "trip.json.bak")) as f:
            self.assertEqual(json.load(f)["name"], "Test trip to Nowhere Bay")


STATIC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "wanderlost", "static")
ICON_LINKS = (b'<link rel="icon" href="/static/favicon.svg" type="image/svg+xml">',
              b'<link rel="icon" href="/static/favicon-32.png" type="image/png" sizes="32x32">',
              b'<link rel="apple-touch-icon" href="/static/apple-touch-icon.png">')
PNG_ICONS = {"favicon-32.png": 32, "apple-touch-icon.png": 180, "icon-192.png": 192, "icon-512.png": 512}


class LogoTests(unittest.TestCase):
    """The compass-pin mark: icon files exist, are served, and the pages use them."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="wanderlost-test-")
        self.srv = Server(self.dir)

    def tearDown(self):
        self.srv.stop()
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_png_icons_exist_at_their_sizes(self):
        for name, size in PNG_ICONS.items():
            with open(os.path.join(STATIC, name), "rb") as f:
                head = f.read(24)
            self.assertEqual(head[:8], b"\x89PNG\r\n\x1a\n", name)
            self.assertEqual((int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")), (size, size), name)

    def test_svgs_carry_the_fixed_brand_colours(self):
        for name in ("logo.svg", "favicon.svg"):
            with open(os.path.join(STATIC, name), encoding="utf-8") as f:
                svg = f.read()
            self.assertIn('viewBox="0 0 64 64"', svg, name)
            for colour in ("#4a6b8a", "#e39a2d", "#f5eeda"):
                self.assertIn(colour, svg, name)
        with open(os.path.join(STATIC, "logo.svg"), encoding="utf-8") as f:
            self.assertNotIn("<rect", f.read(), "logo.svg keeps a transparent background")

    def test_icons_served_with_image_types(self):
        for name in ("logo.svg", "favicon.svg", *PNG_ICONS):
            s, body, r = self.srv.request("GET", "/static/" + name, raw=True)
            self.assertEqual(s, 200, name)
            self.assertEqual(r.getheader("Content-Type"), "image/svg+xml" if name.endswith(".svg") else "image/png", name)
            self.assertTrue(body, name)

    def test_app_page_links_the_icons_and_shows_the_mark(self):
        s, body, _ = self.srv.request("GET", "/", raw=True)
        self.assertEqual(s, 200)
        body = re.sub(rb"/static/v/[0-9a-f]{12}/", b"/static/", body)  # fingerprinted URLs
        for link in ICON_LINKS:
            self.assertIn(link, body)
        self.assertNotIn(b'href="data:,"', body)
        self.assertIn(b'<a href="#/" class="brand"><img class="brand-mark" src="/static/logo.svg"', body)

    def test_login_page_links_the_icons(self):
        self.srv.stop()
        self.srv = Server(self.dir, WANDERLOST_PASSWORD="example-password")
        s, body, _ = self.srv.request("GET", "/login", raw=True)
        self.assertEqual(s, 200)
        body = re.sub(rb"/static/v/[0-9a-f]{12}/", b"/static/", body)  # fingerprinted URLs
        for link in ICON_LINKS:
            self.assertIn(link, body)
        # Icons stay reachable signed out, so the sign-in tab shows the mark.
        self.assertEqual(self.srv.request("GET", "/static/favicon.svg", raw=True)[0], 200)


class PasswordTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="wanderlost-test-")
        self.srv = Server(self.dir, WANDERLOST_PASSWORD="example-password")

    def tearDown(self):
        self.srv.stop()
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_gate(self):
        self.assertEqual(self.srv.request("GET", "/api/trips")[0], 401)
        self.assertEqual(self.srv.request("GET", "/files/x/images/a.png", raw=True)[0], 401)
        s, _, r = self.srv.request("GET", "/", raw=True)
        self.assertEqual((s, r.getheader("Location")), (303, "/login"))
        self.assertEqual(self.srv.request("GET", "/login", raw=True)[0], 200)
        # Sign-in posts carry the form token (see form_post); an empty
        # username means the shared (break-glass) password.
        s, cookie, r = sign_in(self.srv, "wrong")
        self.assertEqual(s, 200)
        self.assertIsNone(cookie)
        s, cookie, r = sign_in(self.srv, "example-password")
        self.assertEqual(s, 303)
        self.assertIn("HttpOnly", r.getheader("Set-Cookie"))
        s, d = self.srv.request("GET", "/api/trips", headers={"Cookie": cookie})
        self.assertEqual((s, d), (200, {"trips": []}))
        sign_out(self.srv, cookie)
        self.assertEqual(self.srv.request("GET", "/api/trips", headers={"Cookie": cookie})[0], 401)


if __name__ == "__main__":
    unittest.main()
