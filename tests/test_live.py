"""Presence ("who's here") and live updates over Server-Sent Events (U2).

The lease table and the hub are tested with an injected clock, and the
streams with a shortened keepalive: nothing here sleeps for a TTL or a
real keepalive interval. Every user and trip is fictional."""

import http.client
import io
import json
import os
import re
import socket
import subprocess
import tempfile
import time
import unittest
from unittest import mock

from tests.test_accounts import AccountsBase
from wanderlost import live
from wanderlost.server import trip_route_minimum

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JS = os.path.join(ROOT, "wanderlost", "static", "js")
GJS = __import__("shutil").which("gjs")


def read_js(name):
    with open(os.path.join(JS, name), encoding="utf-8") as f:
        return f.read()


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def frames(sub):
    """Every frame queued for a subscription, decoded (event, data)."""
    out = []
    while not sub.queue.empty():
        raw = sub.queue.get_nowait()
        if raw:
            m = re.match(r"event: (\w+)\ndata: (.*)\n\n$", raw.decode())
            out.append((m.group(1), json.loads(m.group(2))))
    return out


# -- the hub, on its own -----------------------------------------------------------

class LeaseTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.hub = live.Hub(ttl=45, clock=self.clock)

    def test_heartbeat_then_silence_past_the_ttl(self):
        self.hub.heartbeat("trip", "u-1", "Ada", "section:budget")
        self.assertEqual([v["user_id"] for v in self.hub.viewers("trip")], ["u-1"])
        self.clock.t += 44
        self.assertEqual(len(self.hub.viewers("trip")), 1)    # still inside the lease
        self.hub.heartbeat("trip", "u-1", "Ada", "section:budget")
        self.clock.t += 44
        self.assertEqual(len(self.hub.viewers("trip")), 1)    # the heartbeat renewed it
        self.clock.t += 2
        self.assertEqual(self.hub.viewers("trip"), [])        # silence past the TTL: gone
        self.assertEqual(self.hub.leases, {})                 # and dropped, not just hidden

    def test_focus_and_name_carried_and_cleaned(self):
        viewers = self.hub.heartbeat("trip", "u-1", "Ada", "day:d-2030-05-02")
        self.assertEqual(viewers, [{"user_id": "u-1", "display_name": "Ada", "focus": "day:d-2030-05-02", "idle_s": 0}])
        self.clock.t += 7
        self.assertEqual(self.hub.viewers("trip")[0]["idle_s"], 7)
        self.assertEqual(self.hub.heartbeat("trip", "u-1", "Ada", "x" * 500)[0]["focus"], "x" * live.FOCUS_MAX)
        for bad in (None, 42, ["day"], {"a": 1}):
            self.assertEqual(self.hub.heartbeat("trip", "u-1", "Ada", bad)[0]["focus"], "")
        self.assertEqual(self.hub.heartbeat("trip", "u-1", "Ada", "section:\nbudget\x00")[0]["focus"], "section:budget")
        self.assertEqual(self.hub.heartbeat("trip", "u-2", "", "")[1]["display_name"], "Someone")

    def test_trips_are_separate_and_the_list_is_sorted(self):
        self.hub.heartbeat("a", "u-2", "zoe", "")
        self.hub.heartbeat("a", "u-1", "Ada", "")
        self.hub.heartbeat("b", "u-3", "Cy", "")
        self.assertEqual([v["display_name"] for v in self.hub.viewers("a")], ["Ada", "zoe"])
        self.assertEqual([v["display_name"] for v in self.hub.viewers("b")], ["Cy"])

    def test_users_without_access_are_dropped(self):
        self.hub.heartbeat("trip", "u-1", "Ada", "")
        self.hub.heartbeat("trip", "u-2", "Bo", "")
        allowed = lambda uid: uid == "u-1"  # noqa: E731
        self.assertEqual([v["user_id"] for v in self.hub.viewers("trip", allowed)], ["u-1"])
        self.assertNotIn("u-2", self.hub.leases["trip"])

    def test_presence_events_on_change_only(self):
        sub = self.hub.subscribe("trip", "u-9")
        self.hub.heartbeat("trip", "u-1", "Ada", "section:budget")           # join
        self.hub.heartbeat("trip", "u-1", "Ada", "section:budget")           # nothing new
        self.hub.heartbeat("trip", "u-1", "Ada", "section:ideas")            # focus moved
        self.hub.heartbeat("trip", "u-2", "Bo", "")                          # join
        got = frames(sub)
        self.assertEqual([e for e, _ in got], ["presence"] * 3)
        self.assertEqual(got[1][1]["viewers"][0]["focus"], "section:ideas")
        # A lease that expires is announced on the next heartbeat's sweep.
        self.clock.t += 30
        self.hub.heartbeat("trip", "u-2", "Bo", "")
        self.assertEqual(frames(sub), [])                                    # Ada is not expired yet
        self.clock.t += 20
        self.hub.heartbeat("trip", "u-2", "Bo", "")
        (event, data), = frames(sub)
        self.assertEqual([v["user_id"] for v in data["viewers"]], ["u-2"])

    def test_sse_frames_are_one_line_of_json(self):
        frame = live.sse("changed", {"text": "two\nlines", "name": "Zoë"})
        self.assertEqual(frame.count(b"\n"), 3)
        self.assertTrue(frame.startswith(b"event: changed\ndata: {"))
        self.assertTrue(frame.endswith(b"\n\n"))
        self.assertEqual(live.KEEPALIVE_FRAME, b": keepalive\n\n")  # an SSE comment: ignored by EventSource


class SubscriptionTests(unittest.TestCase):
    def test_publish_reaches_only_that_trip(self):
        hub = live.Hub()
        a, b = hub.subscribe("a", "u-1"), hub.subscribe("b", "u-1")
        hub.publish("a", "changed", {"record_id": "e-1"})
        self.assertEqual(frames(a), [("changed", {"record_id": "e-1"})])
        self.assertEqual(frames(b), [])

    def test_a_slow_stream_is_closed_not_waited_for(self):
        hub = live.Hub()
        sub = hub.subscribe("a", "u-1")
        for i in range(live.QUEUE_MAX + 5):
            hub.publish("a", "changed", {"n": i})  # never blocks
        self.assertTrue(sub.closed)
        while sub.next(0) is not None:   # drains what was queued, then ends
            pass
        self.assertIsNone(sub.next(0))

    def test_next_gives_keepalive_slots_and_close_ends(self):
        hub = live.Hub()
        sub = hub.subscribe("a", "u-1")
        self.assertEqual(sub.next(0.01), b"")
        hub.unsubscribe(sub)
        self.assertEqual(hub.stream_count(), 0)
        self.assertIsNone(sub.next(0.01))
        sub2 = hub.subscribe("a", "u-1")
        hub.close()
        self.assertIsNone(sub2.next(1))
        self.assertIsNone(hub.subscribe("a", "u-1"))  # nothing new after shutdown

    def test_stream_limits(self):
        hub = live.Hub()
        subs = [hub.subscribe("a", "u-1") for _ in range(live.MAX_STREAMS_PER_USER)]
        self.assertTrue(all(subs))
        self.assertIsNone(hub.subscribe("b", "u-1"))
        self.assertIsNotNone(hub.subscribe("a", "u-2"))
        hub.unsubscribe(subs[0])
        self.assertIsNotNone(hub.subscribe("a", "u-1"))

    def test_cadence_is_structural(self):
        # The keepalive and TTL are constants (3 x the client's heartbeat),
        # and the client's heartbeat matches the server's.
        self.assertEqual(live.KEEPALIVE, 20.0)
        self.assertEqual(live.HEARTBEAT, 15.0)
        self.assertEqual(live.PRESENCE_TTL, 3 * live.HEARTBEAT)
        hub = live.Hub()
        self.assertEqual((hub.keepalive, hub.ttl), (live.KEEPALIVE, live.PRESENCE_TTL))
        self.assertIn("export const HEARTBEAT_MS = %d;" % (live.HEARTBEAT * 1000), read_js("livelogic.js"))

    def test_presence_heartbeat_needs_only_viewer(self):
        self.assertEqual(trip_route_minimum("POST", ["presence"]), "viewer")
        self.assertEqual(trip_route_minimum("GET", ["presence"]), "viewer")
        self.assertEqual(trip_route_minimum("GET", ["events"]), "viewer")
        self.assertEqual(trip_route_minimum("POST", ["days"]), "editor")  # unchanged


# -- over HTTP ---------------------------------------------------------------------------

class LiveHttpBase(AccountsBase):
    """ada: admin. olive owns the trip; vic views; nora has no access."""

    def setUp(self):
        super().setUp()
        self.admin = self.bootstrap()
        self.olive, self.olive_u = self.add_user(self.admin, "fictional-olive")
        self.vic, self.vic_u = self.add_user(self.admin, "fictional-vic")
        self.nora, self.nora_u = self.add_user(self.admin, "fictional-nora")
        self.slug = self.ok(self.olive, "POST", "/api/trips", {"name": "Fictional live trip"}, 201)["slug"]
        self.ok(self.olive, "PUT", self.t("/access"), {"user_id": self.vic_u["id"], "role": "viewer"})
        self.hub = self.srv.httpd.app.live
        self.streams = []

    def tearDown(self):
        for conn in self.streams:
            conn.close()
        super().tearDown()

    def t(self, rest=""):
        return "/api/trips/" + self.slug + rest

    def beat(self, cookie, focus="", status=200):
        return self.ok(cookie, "POST", self.t("/presence"), {"focus": focus}, status)

    def open_stream(self, cookie, path=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.port, timeout=5)
        conn.request("GET", path or self.t("/events"), headers={"Cookie": cookie})
        r = conn.getresponse()
        self.streams.append(conn)
        return conn, r

    def read_frame(self, r, keepalives=False):
        """The next SSE frame as (event, data); ("keepalive", None) for a
        comment when keepalives is set (else comments are skipped)."""
        event, data = None, None
        while True:
            line = r.fp.readline()
            if not line:
                return None  # the server ended the stream
            line = line.decode().rstrip("\n")
            if line.startswith(":"):
                if keepalives:
                    r.fp.readline()
                    return ("keepalive", None)
                continue
            if line.startswith("event: "):
                event = line[7:]
            elif line.startswith("data: "):
                data = json.loads(line[6:])
            elif line == "" and event:
                return event, data

    def wait_for(self, cond, what):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            if cond():
                return
            time.sleep(0.01)
        self.fail("timed out waiting for " + what)


class PresenceHttpTests(LiveHttpBase):
    def test_heartbeat_lists_everyone_with_their_focus(self):
        d = self.beat(self.vic, "section:budget")
        self.assertEqual([(v["user_id"], v["focus"]) for v in d["viewers"]], [(self.vic_u["id"], "section:budget")])
        self.assertEqual((d["ttl"], d["heartbeat"]), (live.PRESENCE_TTL, live.HEARTBEAT))
        d = self.beat(self.olive, "day:d-2030-05-02")
        self.assertEqual({v["display_name"]: v["focus"] for v in d["viewers"]},
                         {"Fictional-Olive": "day:d-2030-05-02", "Fictional-Vic": "section:budget"})
        self.assertEqual(self.ok(self.vic, "GET", self.t("/presence"))["viewers"], d["viewers"])  # the requester too

    def test_lease_expiry_over_http(self):
        clock = Clock()
        self.hub.clock = clock
        self.beat(self.vic)
        self.beat(self.olive)
        clock.t += live.PRESENCE_TTL - 1
        self.beat(self.olive)
        clock.t += 2
        viewers = self.ok(self.olive, "GET", self.t("/presence"))["viewers"]
        self.assertEqual([v["user_id"] for v in viewers], [self.olive_u["id"]])

    def test_no_access_is_refused_like_any_trip_route(self):
        missing = "/api/trips/fictional-no-such-trip"
        for method, rest, body in (("POST", "/presence", {"focus": "x"}), ("GET", "/presence", None),
                                   ("GET", "/events", None)):
            s, d = self.call(self.nora, method, self.t(rest), body)
            self.assertEqual(s, 404, rest)
            self.assertEqual((s, d), self.call(self.nora, method, missing + rest, body))  # indistinguishable
        self.assertNotIn("fictional-live-trip", self.hub.leases)
        self.assertEqual(self.hub.stream_count(), 0)
        s, _ = self.srv.request("POST", self.t("/presence"), {"focus": "x"}, {"X-Wanderlost": "1"})
        self.assertEqual(s, 401)  # signed out
        s, d = self.srv.request("POST", self.t("/presence"), {"focus": "x"}, {"Cookie": self.vic})
        self.assertEqual((s, d.get("code")), (403, "csrf"))  # a heartbeat is a write: it needs the token

    def test_a_removed_share_drops_out_of_the_list(self):
        self.beat(self.vic)
        self.beat(self.olive)
        self.ok(self.olive, "PUT", self.t("/access"), {"user_id": self.vic_u["id"], "role": None})
        viewers = self.ok(self.olive, "GET", self.t("/presence"))["viewers"]
        self.assertEqual([v["user_id"] for v in viewers], [self.olive_u["id"]])
        self.assertEqual(self.call(self.vic, "POST", self.t("/presence"), {"focus": ""})[0], 404)

    def test_a_disabled_account_drops_out_of_the_list(self):
        self.beat(self.vic)
        self.ok(self.admin, "PATCH", "/api/users/" + self.vic_u["id"], {"disabled": True})
        self.assertEqual(self.ok(self.olive, "GET", self.t("/presence"))["viewers"], [])

    def test_nothing_is_persisted(self):
        self.beat(self.vic, "section:budget")
        found = []
        for root, _, names in os.walk(self.dir):
            for n in names:
                with open(os.path.join(root, n), "rb") as f:
                    if b"section:budget" in f.read():
                        found.append(n)
        self.assertEqual(found, [])


class EventStreamTests(LiveHttpBase):
    def test_headers_and_first_frame(self):
        self.beat(self.olive, "section:ideas")
        _, r = self.open_stream(self.vic)
        self.assertEqual(r.status, 200)
        self.assertTrue(r.getheader("Content-Type").startswith("text/event-stream"))
        self.assertEqual(r.getheader("Cache-Control"), "no-store")
        self.assertEqual(r.getheader("X-Accel-Buffering"), "no")
        self.assertIsNone(r.getheader("Content-Length"))
        self.assertEqual(r.fp.readline(), b"retry: 5000\n")
        event, data = self.read_frame(r)
        self.assertEqual(event, "presence")  # the current list, at once
        self.assertEqual([v["focus"] for v in data["viewers"]], ["section:ideas"])

    def test_a_save_emits_changed_with_the_activity_facts(self):
        day = self.ok(self.olive, "POST", self.t("/days"), {"title": "Day one"}, 201)["item"]
        _, r = self.open_stream(self.vic)
        self.read_frame(r)  # presence
        self.wait_for(lambda: self.hub.stream_count(self.slug) == 1, "the subscription")
        self.ok(self.olive, "PATCH", self.t("/items/" + day["id"]), {"title": "Day 1"})
        event, data = self.read_frame(r)
        self.assertEqual(event, "changed")
        line = self.ok(self.olive, "GET", self.t("/activity"))["activity"][-1]
        self.assertEqual(data, {"record_id": day["id"], "kind": "update", "field": "title",
                                "user_id": self.olive_u["id"], "display_name": "Fictional-Olive", "ts": line["ts"]})
        self.assertEqual((line["record_id"], line["action"], line["user_id"]), (day["id"], "update", self.olive_u["id"]))
        # Creates and deletes too; a heartbeat brings a presence change.
        entry = self.ok(self.olive, "POST", self.t("/days/%s/entries" % day["id"]), {"title": "Fictional cafe"}, 201)["item"]
        self.assertEqual(self.read_frame(r)[1]["kind"], "create")
        self.ok(self.olive, "DELETE", self.t("/items/" + entry["id"]))
        self.assertEqual(self.read_frame(r)[1], dict(data, record_id=entry["id"], kind="delete", field="entry",
                                                     ts=self.read_activity_ts()))
        self.beat(self.olive, "section:budget")
        event, data = self.read_frame(r)
        self.assertEqual((event, data["viewers"][0]["focus"]), ("presence", "section:budget"))

    def read_activity_ts(self):
        return self.ok(self.olive, "GET", self.t("/activity"))["activity"][-1]["ts"]

    def test_events_stay_within_their_trip(self):
        other = self.ok(self.olive, "POST", "/api/trips", {"name": "Fictional other trip"}, 201)["slug"]
        _, r = self.open_stream(self.olive)
        self.read_frame(r)
        self.wait_for(lambda: self.hub.stream_count(self.slug) == 1, "the subscription")
        self.ok(self.olive, "PATCH", "/api/trips/" + other, {"summary": "elsewhere"})
        self.ok(self.olive, "PATCH", self.t(), {"summary": "here"})
        event, data = self.read_frame(r)
        self.assertEqual((event, data["record_id"], data["field"]), ("changed", None, "summary"))

    def test_keepalive_uses_the_hubs_interval(self):
        self.hub.keepalive = 0.05  # shortened: the cadence itself is the constant tested above
        _, r = self.open_stream(self.vic)
        self.read_frame(r)
        self.assertEqual(self.read_frame(r, keepalives=True), ("keepalive", None))
        self.assertEqual(self.read_frame(r, keepalives=True), ("keepalive", None))

    def test_a_disconnected_client_is_removed_quietly(self):
        self.hub.keepalive = 0.05
        err = io.StringIO()
        with mock.patch("sys.stderr", err):
            sock = socket.create_connection(("127.0.0.1", self.srv.port), timeout=5)
            sock.sendall(("GET %s HTTP/1.1\r\nHost: x\r\nCookie: %s\r\n\r\n" % (self.t("/events"), self.vic)).encode())
            got = b""
            while b"event: presence" not in got:
                got += sock.recv(4096)
            self.assertTrue(got.startswith(b"HTTP/1.1 200"))
            self.wait_for(lambda: self.hub.stream_count(self.slug) == 1, "the subscription")
            sock.shutdown(socket.SHUT_RDWR)
            sock.close()
            self.wait_for(lambda: self.hub.stream_count() == 0, "the stream to be cleaned up")
            # A save after the client left publishes to nobody, without error.
            self.ok(self.olive, "PATCH", self.t(), {"summary": "after"})
        self.assertNotIn("Traceback", err.getvalue())
        self.assertNotIn("Error", err.getvalue())

    def test_a_removed_share_ends_the_stream_before_the_next_event(self):
        _, r = self.open_stream(self.vic)
        self.read_frame(r)
        self.wait_for(lambda: self.hub.stream_count(self.slug) == 1, "the subscription")
        self.ok(self.olive, "PUT", self.t("/access"), {"user_id": self.vic_u["id"], "role": None})
        self.ok(self.olive, "PATCH", self.t(), {"summary": "private now"})
        self.assertIsNone(self.read_frame(r))  # the stream ended; no event leaked
        self.wait_for(lambda: self.hub.stream_count() == 0, "the stream to be cleaned up")

    def test_sign_out_ends_the_stream(self):
        from tests.test_app import sign_out
        _, r = self.open_stream(self.vic)
        self.read_frame(r)
        self.wait_for(lambda: self.hub.stream_count(self.slug) == 1, "the subscription")
        sign_out(self.srv, self.vic)
        self.ok(self.olive, "PATCH", self.t(), {"summary": "after sign-out"})
        self.assertIsNone(self.read_frame(r))

    def test_the_stream_does_not_keep_the_session_alive(self):
        self.hub.keepalive = 0.02
        sessions = self.srv.httpd.app.sessions
        _, r = self.open_stream(self.vic)
        self.read_frame(r)
        seen = {k: s["seen"] for k, s in sessions.table.items()}
        for _ in range(3):
            self.read_frame(r, keepalives=True)
        self.assertEqual({k: s["seen"] for k, s in sessions.table.items()}, seen)

    def test_server_shutdown_ends_streams(self):
        _, r = self.open_stream(self.vic)
        self.read_frame(r)
        self.wait_for(lambda: self.hub.stream_count(self.slug) == 1, "the subscription")
        self.hub.close()
        self.assertIsNone(self.read_frame(r))


# -- the client ---------------------------------------------------------------------

def run_js(source):
    fd, path = tempfile.mkstemp(suffix=".js")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(source)
        return subprocess.run([GJS, "-m", path], capture_output=True, text=True, timeout=30)
    finally:
        os.unlink(path)


@unittest.skipUnless(GJS, "gjs (a JavaScript runtime) is not installed")
class LiveLogicTests(unittest.TestCase):
    def run_logic(self, body):
        src = ("import * as L from 'file://%s/livelogic.js';\n" % JS) + body
        r = run_js(src)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout.strip())

    def test_focus_from_the_scroll_spy(self):
        out = self.run_logic("""
const days = [{ id: 'd-1' }, { id: 'd-2' }];
print(JSON.stringify([
  L.focusFrom('itinerary', 'd-2', days), L.focusFrom('itinerary', null, [{ id: 'd-9' }]),
  L.focusFrom('itinerary', null, days), L.focusFrom('itinerary', 'd-gone', days),
  L.focusFrom('budget', 'd-2', days), L.focusFrom(null, null, days), L.focusFrom('nonsense', null, days)]));""")
        self.assertEqual(out, ["day:d-2", "day:d-9", "section:itinerary", "section:itinerary",
                               "section:budget", "", ""])

    def test_focus_in_words(self):
        out = self.run_logic("""
const trip = { days: [{ id: 'd-1', title: '' }, { id: 'd-2', title: 'Fictional Town' }] };
print(JSON.stringify([L.focusWords('day:d-2', trip), L.focusWords('day:d-1', trip), L.focusWords('day:d-x', trip),
  L.focusWords('section:budget', trip), L.focusWords('section:reservations', trip), L.focusWords('', trip),
  L.focusWords('section:<b>', trip), L.focusWords(null, null)]));""")
        self.assertEqual(out, ["viewing Day 2 — Fictional Town", "viewing Day 1", "viewing the itinerary",
                               "in Budget", "in Reservations & documents", "viewing this trip",
                               "viewing this trip", "viewing this trip"])

    def test_initials_and_colours(self):
        out = self.run_logic("""
const P = ['#111111', '#222222', '#333333'];
print(JSON.stringify([L.initials('Emily Example'), L.initials('fictional-olive'), L.initials('ada'),
  L.initials(''), L.initials('  Zoë  van   Dam '), L.avatarColor('u-1', P) === L.avatarColor('u-1', P),
  P.includes(L.avatarColor('u-2', P)), L.avatarColor('', P)]));""")
        self.assertEqual(out, ["EE", "FO", "AD", "?", "ZD", True, True, "#111111"])

    def test_marker_and_notice_text(self):
        out = self.run_logic("""
const now = Date.parse('2030-05-02T12:00:00Z');
const c = (o) => Object.assign({ user_id: 'u-2', display_name: 'Emily', kind: 'update', ts: '2030-05-02T11:59:50Z' }, o);
print(JSON.stringify([
  L.markerText(c({}), 'u-1', now), L.markerText(c({ kind: 'create' }), 'u-1', now),
  L.markerText(c({}), 'u-2', now), L.markerText(c({ ts: '2030-05-02T11:55:00Z' }), 'u-1', now),
  L.markerText(c({ ts: '2030-05-02T09:00:00Z', display_name: '' }), 'u-1', now),
  L.editorNotice(c({}), 'u-1', now), L.editorNotice(c({ kind: 'delete' }), 'u-2', now),
  L.viewerTitle({ user_id: 'u-1', display_name: 'Ada', focus: 'section:ideas' }, 'u-1', { days: [] }),
  L.sameViewers([{ user_id: 'a', display_name: 'A', focus: 'x', idle_s: 1 }], [{ user_id: 'a', display_name: 'A', focus: 'x', idle_s: 9 }]),
  L.sameViewers([{ user_id: 'a', display_name: 'A', focus: 'x' }], [{ user_id: 'a', display_name: 'A', focus: 'y' }])]));""")
        self.assertEqual(out[:5], ["Emily changed this · just now", "Emily added this · just now",
                                   "You changed this · just now", "Emily changed this · 5 min ago",
                                   "Someone changed this · 3 h ago"])
        self.assertTrue(out[5].startswith("Emily changed this elsewhere just now."))
        self.assertTrue(out[6].startswith("You (in another tab) deleted this just now."))
        self.assertEqual(out[7], "Ada (you) — in Ideas")
        self.assertEqual(out[8:], [True, False])


class LiveClientStructureTests(unittest.TestCase):
    def test_section_names_match_the_section_nav(self):
        src = read_js("sections.js")
        block = src[src.index("export function sections"):src.index("export function sectionNav")]
        keys = re.findall(r"\['(\w+)', '[^']+', ", block)
        logic = read_js("livelogic.js")
        self.assertEqual(len(keys), 6)
        for k in keys:
            self.assertRegex(logic, r"\b%s: '" % k)

    def test_wiring(self):
        lv, trip, main, ui = read_js("live.js"), read_js("trip.js"), read_js("main.js"), read_js("ui.js")
        self.assertIn("new EventSource('/api/trips/' + encodeURIComponent(slug) + '/events')", lv)
        self.assertIn("source.close()", lv)
        self.assertIn("setInterval(heartbeat, HEARTBEAT_MS)", lv)
        self.assertNotIn("innerHTML", lv)          # names and text via textContent only
        self.assertNotIn("insertAdjacentHTML", lv)
        self.assertIn("startLive(slug)", trip)
        self.assertIn("applyMarkers();", trip)
        self.assertIn("presenceCluster()", trip)
        self.assertIn("spy(); noteFocus();", trip)  # the focus comes from the scroll-spy
        self.assertIn("if (!m) stopLive();", main)
        self.assertIn("'data-editing': opts.editing || null", ui)
        self.assertEqual(trip.count("editing: "), 4)  # trip, day, entry, flight/reservation editors
        self.assertIn("editing: found ? id : null", read_js("lists.js"))
        self.assertIn("export function flash(node)", read_js("reveal.js"))
