"""Presence ("who's here") and live updates for open trips (U2).

Everything here is in memory and per process: nothing about presence is
written to disk, and a restart simply empties the tables (clients
re-announce themselves on their next heartbeat, and their event streams
reconnect on their own).

Presence is a lease table per trip, {user_id: {display_name, focus,
last_seen}}. A heartbeat renews the caller's lease; a lease older than
`ttl` (3 x the client's 15 s heartbeat) is dropped lazily whenever the
table is read. Reads also drop anyone who has lost access to the trip,
using the `allowed(user_id)` check the caller supplies (the server's own
role check), so the list never shows a name across an ACL boundary.

Live updates are Server-Sent Events. Each open stream is a Subscription
with its own bounded queue; publish() hands an event to every subscription
of that trip without blocking (a subscriber that falls too far behind is
closed, and its browser reconnects and refetches). The HTTP side of a
stream, its keepalives and its clean-up, is in server.py (Handler.events).
"""

import json
import queue
import threading
import time

HEARTBEAT = 15.0       # the client's heartbeat interval (seconds); for reference
PRESENCE_TTL = 45.0    # a lease lives this long after its last heartbeat (3 x HEARTBEAT)
KEEPALIVE = 20.0       # an SSE comment this often on an idle stream, so proxies keep it open
FOCUS_MAX = 80         # characters of a focus string kept
NAME_MAX = 80          # characters of a display name kept
QUEUE_MAX = 64         # events waiting for one slow stream before it is dropped
MAX_STREAMS = 64       # open streams in the whole process (one thread each)
MAX_STREAMS_PER_USER = 8


def clean_focus(value):
    """A focus is a short, printable string ("day:d-...", "section:budget");
    anything else becomes ""."""
    if not isinstance(value, str):
        return ""
    value = "".join(ch for ch in value if ch.isprintable())
    return value.strip()[:FOCUS_MAX]


def sse(event, data):
    """One SSE frame: `event: <name>` and a single `data:` line of JSON
    (json.dumps never emits a raw newline, so one line always suffices)."""
    return ("event: %s\ndata: %s\n\n" % (event, json.dumps(data, ensure_ascii=False))).encode("utf-8")


KEEPALIVE_FRAME = b": keepalive\n\n"


class Subscription:
    """One open event stream: which trip, whose, and its queue."""

    def __init__(self, slug, user_id):
        self.slug, self.user_id = slug, user_id
        self.queue = queue.Queue(QUEUE_MAX)
        self.closed = False

    def offer(self, frame):
        """Queue a frame without blocking; False when the stream is too far
        behind (the caller closes it)."""
        try:
            self.queue.put_nowait(frame)
            return True
        except queue.Full:
            return False

    def close(self):
        """Wake the stream's thread so it ends. Idempotent."""
        self.closed = True
        try:
            self.queue.put_nowait(None)
        except queue.Full:
            pass  # the thread sees .closed on its next wake

    def next(self, timeout):
        """The next frame, None when the stream should end, or b"" when
        `timeout` passed with nothing to send (time for a keepalive)."""
        if self.closed:
            return None
        try:
            return self.queue.get(timeout=timeout)
        except queue.Empty:
            return None if self.closed else b""


class Hub:
    """Presence leases and stream subscriptions for every trip.

    `ttl` and `keepalive` are attributes so tests (and a future setting) can
    shorten them; `clock` is a monotonic clock, injectable for tests."""

    def __init__(self, ttl=PRESENCE_TTL, keepalive=KEEPALIVE, clock=time.monotonic):
        self.ttl, self.keepalive, self.clock = ttl, keepalive, clock
        self.lock = threading.Lock()
        self.leases = {}  # slug -> {user_id: {"display_name", "focus", "last_seen"}}
        self.subs = {}    # slug -> set of Subscription
        self.shut = False

    # -- presence --------------------------------------------------------------

    def _prune(self, slug, allowed):
        """Drop expired leases, and those of users `allowed` refuses. Returns
        True when anything was dropped. Called with the lock held."""
        table = self.leases.get(slug)
        if not table:
            return False
        now = self.clock()
        gone = [uid for uid, lease in table.items()
                if now - lease["last_seen"] > self.ttl or (allowed and not allowed(uid))]
        for uid in gone:
            del table[uid]
        if not table:
            del self.leases[slug]
        return bool(gone)

    def _list(self, slug):
        now = self.clock()
        out = [{"user_id": uid, "display_name": lease["display_name"], "focus": lease["focus"],
                "idle_s": max(0, int(now - lease["last_seen"]))}
               for uid, lease in (self.leases.get(slug) or {}).items()]
        out.sort(key=lambda v: (v["display_name"].lower(), v["user_id"]))
        return out

    @staticmethod
    def _shape(viewers):
        """What a presence change is judged on: who, and their focus (not
        how long ago they last beat)."""
        return [(v["user_id"], v["display_name"], v["focus"]) for v in viewers]

    def heartbeat(self, slug, user_id, display_name, focus, allowed=None):
        """Renew user_id's lease on the trip; return the current viewers.
        Publishes a `presence` event when the list (or a focus) changed,
        including leases that expired since the last heartbeat."""
        with self.lock:
            before = self._shape(self._list(slug))
            self._prune(slug, allowed)
            self.leases.setdefault(slug, {})[user_id] = {
                "display_name": str(display_name or "")[:NAME_MAX] or "Someone",
                "focus": clean_focus(focus), "last_seen": self.clock()}
            viewers = self._list(slug)
        if self._shape(viewers) != before:
            self.publish(slug, "presence", {"viewers": viewers})
        return viewers

    def viewers(self, slug, allowed=None):
        """The trip's current viewers (expired leases and users without
        access dropped first)."""
        with self.lock:
            self._prune(slug, allowed)
            return self._list(slug)

    # -- event streams ---------------------------------------------------------

    def subscribe(self, slug, user_id):
        """A new Subscription, or None when the stream limits are reached."""
        with self.lock:
            if self.shut:
                return None
            every = [s for subs in self.subs.values() for s in subs]
            if len(every) >= MAX_STREAMS or sum(s.user_id == user_id for s in every) >= MAX_STREAMS_PER_USER:
                return None
            sub = Subscription(slug, user_id)
            self.subs.setdefault(slug, set()).add(sub)
            return sub

    def unsubscribe(self, sub):
        with self.lock:
            subs = self.subs.get(sub.slug)
            if subs is not None:
                subs.discard(sub)
                if not subs:
                    del self.subs[sub.slug]
        sub.closed = True

    def stream_count(self, slug=None):
        with self.lock:
            if slug is not None:
                return len(self.subs.get(slug) or ())
            return sum(len(s) for s in self.subs.values())

    def publish(self, slug, event, data):
        """Hand one event to every stream open on the trip. Never blocks: a
        stream whose queue is full is closed (its browser reconnects)."""
        frame = sse(event, data)
        with self.lock:
            subs = list(self.subs.get(slug) or ())
        for sub in subs:
            if not sub.offer(frame):
                sub.close()

    def close(self):
        """Server shutdown: end every stream."""
        with self.lock:
            self.shut = True
            subs = [s for subs in self.subs.values() for s in subs]
        for sub in subs:
            sub.close()
