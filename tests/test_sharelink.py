"""Public view-only share links (collaboration U4).

Every trip, person, place and code here is fictional. No test reaches the
network: the map's tile URL only appears in the page, it is never fetched."""

import datetime as _dt
import hashlib
import io
import json
import os
import re
import socket
import sys
import unittest
import urllib.parse
from unittest import mock

from tests.test_accounts import AccountsBase
from tests.test_app import PNG
from wanderlost import server, sharelink
from wanderlost.store import StoreError, default_meta

STATIC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "wanderlost", "static")


# -- units -------------------------------------------------------------------------

class TokenUnitTests(unittest.TestCase):
    def test_mint_stores_only_the_hash(self):
        meta = default_meta()
        token = sharelink.mint(meta, "u-fictional", 30)
        self.assertRegex(token, sharelink.TOKEN_RE)
        link = meta["share_link"]
        self.assertEqual(set(link), {"token_hash", "created_by", "created_at", "expires_at", "revoked"})
        self.assertEqual(link["token_hash"], hashlib.sha256(token.encode()).hexdigest())
        self.assertNotIn(token, json.dumps(meta))
        self.assertIs(link["revoked"], False)
        self.assertTrue(sharelink.is_active(link))

    def test_expiry_choices(self):
        now = _dt.datetime(2030, 1, 1, tzinfo=_dt.timezone.utc)
        for days in (7, 30):
            meta = default_meta()
            sharelink.mint(meta, "u-x", days, now=now)
            exp = _dt.datetime.fromisoformat(meta["share_link"]["expires_at"])
            self.assertEqual(exp - now, _dt.timedelta(days=days))
            self.assertTrue(sharelink.is_active(meta["share_link"], now + _dt.timedelta(days=days, seconds=-1)))
            self.assertFalse(sharelink.is_active(meta["share_link"], now + _dt.timedelta(days=days)))
        meta = default_meta()
        sharelink.mint(meta, "u-x", None, now=now)
        self.assertIsNone(meta["share_link"]["expires_at"])
        self.assertTrue(sharelink.is_active(meta["share_link"], now + _dt.timedelta(days=3650)))
        self.assertEqual(sharelink.expiry_days("default"), 30)
        for bad in (1, 0, -7, "7", True, 365, 7.0):
            with self.assertRaises(StoreError):
                sharelink.expiry_days(bad)

    def test_malformed_links_fail_closed(self):
        good = {"token_hash": "a" * 64, "revoked": False, "expires_at": None}
        self.assertTrue(sharelink.is_active(good))
        for bad in (None, "x", {}, dict(good, revoked=None), dict(good, revoked="no"), dict(good, revoked=0),
                    dict(good, token_hash="short"), dict(good, token_hash=None),
                    dict(good, expires_at="not a date"), dict(good, expires_at=12345)):
            self.assertFalse(sharelink.is_active(bad), bad)

    def test_state_and_revoke(self):
        meta = default_meta()
        self.assertEqual(sharelink.state(meta), {"state": "none"})
        self.assertFalse(sharelink.revoke(meta))
        sharelink.mint(meta, "u-x", 7)
        self.assertEqual(sharelink.state(meta)["state"], "active")
        self.assertNotIn("token_hash", sharelink.state(meta))
        self.assertTrue(sharelink.revoke(meta))
        self.assertEqual(sharelink.state(meta)["state"], "revoked")
        self.assertFalse(sharelink.revoke(meta))  # already revoked
        sharelink.mint(meta, "u-x", 7)
        meta["share_link"]["expires_at"] = "2001-01-01T00:00:00+00:00"
        self.assertEqual(sharelink.state(meta)["state"], "expired")

    def test_redact(self):
        token = sharelink.new_token()
        lines = [
            '127.0.0.1 "GET /s/%s HTTP/1.1" 200 -' % token,
            '"GET /s/%s/img/abc-cover.png HTTP/1.1" 200' % token,
            '"GET /s/%s?x=1 HTTP/1.1"' % token,
            '"GET /%%73/%s HTTP/1.1"' % token,
            '"GET /s%%2F%s HTTP/1.1"' % token,
            '"GET %%2Fs%%2f%s HTTP/1.1"' % token,
            '"GET http://example.invalid/s/%s HTTP/1.1"' % token,
            "code 400, message Bad request syntax ('GET /s/%s junk junk')" % token,
            '"GET /S/%s HTTP/1.1"' % token,
        ]
        for line in lines:
            out = sharelink.redact(line)
            self.assertNotIn(token, out, line)
            self.assertIn("…", out)
        # The asset folder and other paths stay readable.
        self.assertEqual(sharelink.redact('"GET /s/_/share.js HTTP/1.1"'), '"GET /s/_/share.js HTTP/1.1"')
        self.assertEqual(sharelink.redact('"GET /static/js/main.js HTTP/1.1"'), '"GET /static/js/main.js HTTP/1.1"')
        self.assertIn("/s/…/img/abc-cover.png", sharelink.redact(lines[1]))


class ViewUnitTests(unittest.TestCase):
    TRIP = {
        "name": "Fictional Fjord Week", "summary": "A made-up trip", "notes": "TRIP-NOTE-PRIVATE",
        "start_date": "2030-06-01", "end_date": "2030-06-03",
        "cover": {"id": "p-1", "file": "images/aa-cover.png", "caption": "Cover"},
        "days": [{"id": "d-1", "date": "2030-06-01", "title": "Arrive", "notes": "Day note", "color": None,
                  "entries": [{"id": "e-1", "title": "Harbour <b>walk</b>", "time": "10:00", "end_time": "11:00",
                               "lat": 60.1, "lng": 5.2, "notes": "Bring a coat", "confirmation": "ENTRY-CONF-123",
                               "cost": "ENTRY-COST-77", "link": "https://example.invalid/private",
                               "photos": [{"id": "p-2", "file": "images/bb-pier.png", "caption": "Pier"},
                                          {"id": "p-3", "file": "attachments/cc-scan.png", "caption": "Sneaky"}],
                               "attachments": [{"id": "a-1", "file": "attachments/dd-ticket.pdf", "name": "ticket.pdf"}]}]}],
        "flights": [{"airline": "Example Air", "flight_number": "EX 9", "from_airport": "AAA", "to_airport": "BBB",
                     "depart": "2030-06-01T08:00", "arrive": "2030-06-01T09:30", "confirmation": "FLIGHT-PNR-XYZ",
                     "seat": "SEAT-14C", "notes": "FLIGHT-NOTE-PRIVATE", "attachments": []}],
        "reservations": [{"kind": "lodging", "title": "Fictional Inn", "provider": "Example Stays",
                          "confirmation": "RES-CONF-555", "cost": "RES-COST-1", "notes": "RES-NOTE-PRIVATE",
                          "start": "2030-06-01", "end": "2030-06-03", "address": "1 Nowhere Quay"}],
        "documents": [{"id": "a-2", "file": "attachments/ee-passport.pdf", "name": "passport.pdf"}],
        "checklist": [{"label": "Pack boots", "done": True}, {"label": "Charge camera", "done": False}],
        "expenses": [{"label": "EXPENSE-LINE-LABEL", "category": "Lodging", "amount": 300, "currency": "EUR", "status": "paid"},
                     {"label": "Ferry", "category": "Transport", "amount": 45.5, "currency": "EUR", "status": "planned"},
                     {"label": "Snacks", "category": "Food", "amount": None, "currency": "EUR"}],
        "ideas": [{"title": "IDEA-NOT-SHOWN"}],
    }

    def test_allowed_images_are_cover_and_entry_photos_only(self):
        self.assertEqual(sharelink.allowed_images(self.TRIP), {"images/aa-cover.png", "images/bb-pier.png"})

    def test_render_escapes_and_excludes(self):
        page = sharelink.render(self.TRIP, "T" * 43, {"url": "https://tiles.example.invalid/{z}/{x}/{y}.png",
                                                     "attribution": "Example", "max_native_zoom": 19})
        self.assertIn("Harbour &lt;b&gt;walk&lt;/b&gt;", page)
        self.assertNotIn("<b>walk", page)
        for shown in ("Fictional Fjord Week", "Bring a coat", "Day note", "Example Air", "EX 9", "Fictional Inn"):
            self.assertIn(shown, page)
        for hidden in ("TRIP-NOTE-PRIVATE", "ENTRY-CONF-123", "ENTRY-COST-77", "example.invalid/private",
                       "FLIGHT-PNR-XYZ", "SEAT-14C", "FLIGHT-NOTE-PRIVATE", "RES-CONF-555", "RES-COST-1",
                       "RES-NOTE-PRIVATE", "EXPENSE-LINE-LABEL", "IDEA-NOT-SHOWN", "attachments", "ticket.pdf",
                       "passport", "cc-scan", "Sneaky"):
            self.assertNotIn(hidden, page)

    def test_no_budget_or_checklist(self):
        """The shared page carries no expense, budget or checklist data at
        all: not hidden, absent from the bytes sent and from the view."""
        v = sharelink.view(self.TRIP)
        self.assertNotIn("checklist", v)
        self.assertNotIn("budget", v)
        self.assertNotIn("expenses", v)
        self.assertFalse(hasattr(sharelink, "budget"))
        page = sharelink.render(self.TRIP, "T" * 43, {"url": "https://tiles.example.invalid/{z}/{x}/{y}.png",
                                                     "attribution": "Example", "max_native_zoom": 19})
        for gone in (
                # checklist labels and its section
                "Pack boots", "Charge camera", "Checklist", "of 2 done", "sv-check", "sv-h-cl", "(to do)",
                # expense lines, categories, amounts, totals and the budget section
                "EXPENSE-LINE-LABEL", "Ferry", "Snacks", "Lodging", "Transport", "Food", "Budget", "budget",
                "sv-cats", "sv-h-bu", "300.00", "45.50", "345.50", "300", "45.5", "345.5",
                "EUR", "in total", "paid", "without an amount"):
            self.assertNotIn(gone, page)
        # A trip with only a checklist and expenses still renders, with neither.
        bare = {"name": "Fictional Bare", "checklist": self.TRIP["checklist"], "expenses": self.TRIP["expenses"]}
        page = sharelink.render(bare, "T" * 43, {"url": "", "attribution": ""})
        self.assertIn("Fictional Bare", page)
        for gone in ("Pack boots", "Charge camera", "Checklist", "Budget", "EUR", "300", "Lodging"):
            self.assertNotIn(gone, page)


# -- over HTTP -----------------------------------------------------------------------

class ShareBase(AccountsBase):
    """An admin, a non-admin owner (Olive), an editor and a viewer, Olive's
    trip with photos, attachments and every section, and a sibling trip."""

    def setUp(self):
        super().setUp()
        self.admin = self.bootstrap()
        self.olive, self.olive_user = self.add_user(self.admin, "fictional-olive")
        self.ed, self.ed_user = self.add_user(self.admin, "fictional-ed")
        self.vi, self.vi_user = self.add_user(self.admin, "fictional-vi")
        trip = self.ok(self.olive, "POST", "/api/trips", {"name": "Fictional Shared Coast"}, 201)
        self.slug = slug = trip["slug"]
        base = "/api/trips/" + slug
        for uid, role in ((self.ed_user["id"], "editor"), (self.vi_user["id"], "viewer")):
            self.ok(self.olive, "PUT", base + "/access", {"user_id": uid, "role": role})
        day = self.ok(self.olive, "POST", base + "/days", {"date": "2030-07-01", "title": "Arrival"}, 201)["item"]
        self.entry = self.ok(self.olive, "POST", base + "/days/%s/entries" % day["id"], {
            "title": "Lighthouse visit", "time": "14:00", "lat": 10.5, "lng": -30.25,
            "notes": "Meet at the gate", "confirmation": "ENTRYCODE77"}, 201)["item"]
        self.ok(self.olive, "POST", base + "/flights", {"airline": "Example Air", "flight_number": "EX 42",
                                                        "confirmation": "PNRSECRET1", "seat": "12A"}, 201)
        self.ok(self.olive, "POST", base + "/reservations", {"title": "Fictional Guesthouse", "kind": "lodging",
                                                             "confirmation": "RESCODE88"}, 201)
        self.ok(self.olive, "POST", base + "/checklist", {"label": "Pack the fictional map"}, 201)
        self.ok(self.olive, "POST", base + "/expenses", {"label": "Rooms", "amount": 120, "currency": "EUR",
                                                         "category": "Lodging", "status": "paid"}, 201)
        self.cover = self.upload("cover", "trip", "cover.png")["item"]["file"]
        self.photo = self.upload("photo", self.entry["id"], "pier.png")["item"]["file"]
        self.attach_img = self.upload("attachment", self.entry["id"], "boarding-pass.png")["item"]["file"]
        self.doc = self.upload("attachment", "trip", "fictional-itinerary.txt", b"booking ref FAKE123")["item"]["file"]
        sib = self.ok(self.admin, "POST", "/api/trips", {"name": "Fictional Sibling Secret"}, 201)
        self.sibling = sib["slug"]

    def upload(self, role, target, name, data=PNG):
        q = urllib.parse.urlencode({"role": role, "target": target, "name": name})
        s, body = self.call(self.olive, "POST", "/api/trips/%s/upload?%s" % (self.slug, q), data,
                            {"Content-Type": "application/octet-stream"})
        self.assertEqual(s, 201, body)
        return body

    def link_path(self, slug=None):
        return "/api/trips/%s/share-link" % (slug or self.slug)

    def mint(self, days="default", cookie=None):
        body = {} if days == "default" else {"expires_days": days}
        return self.ok(cookie or self.olive, "POST", self.link_path(), body, 201)

    def get(self, path, headers=None):
        """A request with no session at all, as a stranger's browser."""
        return self.srv.request("GET", path, headers=dict({"X-Wanderlost": ""}, **(headers or {})), raw=True)

    def meta(self, slug=None):
        with open(os.path.join(self.dir, "trips", slug or self.slug, "meta.json")) as f:
            return json.load(f)

    def write_meta(self, meta):
        with open(os.path.join(self.dir, "trips", self.slug, "meta.json"), "w") as f:
            json.dump(meta, f)

    def gone(self, path):
        s, body, r = self.get(path)
        self.assertEqual(s, 404, path)
        self.assertEqual(body, sharelink.NOT_FOUND_PAGE, path)
        return r


class ShareLinkTests(ShareBase):
    def test_mint_then_view(self):
        d = self.mint()
        self.assertEqual(d["state"], "active")
        self.assertEqual(d["path"], "/s/" + d["token"])
        self.assertEqual(d["created_by"], self.olive_user["id"])
        exp = _dt.datetime.fromisoformat(d["expires_at"])
        self.assertAlmostEqual((exp - _dt.datetime.now(_dt.timezone.utc)).total_seconds(), 30 * 86400, delta=60)
        s, body, r = self.get(d["path"])
        self.assertEqual(s, 200)
        self.assertTrue(r.getheader("Content-Type").startswith("text/html"))
        page = body.decode()
        for shown in ("Fictional Shared Coast", "Lighthouse visit", "Meet at the gate", "14:00", "Example Air",
                      "EX 42", "Fictional Guesthouse", 'id="sv-map"'):
            self.assertIn(shown, page)
        # The trip has a checklist item and a paid expense: neither is sent.
        # (Needles chosen so a random token or image name cannot contain them.)
        for gone in ("Pack the fictional map", "Checklist", "Budget", "Rooms", "Lodging", "EUR 120", "120.00",
                     " paid", "in total"):
            self.assertNotIn(gone, page)
        self.assertNotIn("Fictional Sibling Secret", page)
        self.assertNotIn(self.slug, page)
        self.assertIsNone(r.getheader("Set-Cookie"))
        # The photos the page shows are served through the link.
        # The cover is the photo; itinerary tiles use the thumbnail route
        # (O2), which for a PNG (no thumbnail) sends the photo itself.
        for rel, route in ((self.cover, "img"), (self.photo, "thumb")):
            img = "/s/%s/%s/%s" % (d["token"], route, rel.split("/", 1)[1])
            self.assertIn(img, page)
            for r2 in ("img", "thumb"):
                s, data, r = self.get("/s/%s/%s/%s" % (d["token"], r2, rel.split("/", 1)[1]))
                self.assertEqual((s, data, r.getheader("Content-Type")), (200, PNG, "image/png"))
        # No expiry, and 7 days, are the other choices.
        d = self.mint(None)
        self.assertIsNone(d["expires_at"])
        self.assertEqual(self.get(d["path"])[0], 200)
        d = self.mint(7)
        exp = _dt.datetime.fromisoformat(d["expires_at"])
        self.assertAlmostEqual((exp - _dt.datetime.now(_dt.timezone.utc)).total_seconds(), 7 * 86400, delta=60)
        s, e = self.call(self.olive, "POST", self.link_path(), {"expires_days": 90})
        self.assertEqual(s, 400, e)

    def test_stored_value_is_a_hash_not_the_token(self):
        d = self.mint()
        meta = self.meta()
        link = meta["share_link"]
        self.assertEqual(link["token_hash"], hashlib.sha256(d["token"].encode()).hexdigest())
        self.assertEqual(sorted(link), ["created_at", "created_by", "expires_at", "revoked", "token_hash"])
        self.assertIs(link["revoked"], False)
        # The token is nowhere on disk (meta, trip, activity, users...).
        for root, _, names in os.walk(self.dir):
            for n in names:
                with open(os.path.join(root, n), "rb") as f:
                    self.assertNotIn(d["token"].encode(), f.read(), n)
        # The owner's GET shows the state, never the token or its hash.
        st = self.ok(self.olive, "GET", self.link_path())
        self.assertEqual(st["state"], "active")
        self.assertNotIn(d["token"], json.dumps(st))
        self.assertNotIn(link["token_hash"], json.dumps(st))
        # Nor does the activity log or the access view.
        for path in ("/activity", "/access"):
            text = json.dumps(self.ok(self.olive, "GET", "/api/trips/%s%s" % (self.slug, path)))
            self.assertNotIn(link["token_hash"], text)
            self.assertNotIn(d["token"], text)

    def test_expired_link_refused(self):
        d = self.mint(7)
        meta = self.meta()
        meta["share_link"]["expires_at"] = "2001-01-01T00:00:00+00:00"
        self.write_meta(meta)
        self.gone(d["path"])
        self.gone(d["path"] + "/img/" + self.cover.split("/", 1)[1])
        self.assertEqual(self.ok(self.olive, "GET", self.link_path())["state"], "expired")

    def test_revoked_link_refused(self):
        d = self.mint()
        self.assertEqual(self.get(d["path"])[0], 200)
        st = self.ok(self.olive, "DELETE", self.link_path())
        self.assertEqual(st["state"], "revoked")
        self.gone(d["path"])
        self.gone(d["path"] + "/img/" + self.cover.split("/", 1)[1])
        self.assertIs(self.meta()["share_link"]["revoked"], True)
        # Revoking again changes nothing and still answers.
        self.assertEqual(self.ok(self.olive, "DELETE", self.link_path())["state"], "revoked")

    def test_remint_kills_the_old_token(self):
        first = self.mint()
        second = self.mint()
        self.assertNotEqual(first["token"], second["token"])
        self.gone(first["path"])
        self.assertEqual(self.get(second["path"])[0], 200)
        # A revoked trip can be shared again with a fresh link.
        self.ok(self.olive, "DELETE", self.link_path())
        third = self.mint()
        self.gone(second["path"])
        self.assertEqual(self.get(third["path"])[0], 200)

    def test_unknown_token_gets_the_generic_answer(self):
        d = self.mint()
        expired = self.mint()
        meta = self.meta()
        meta["share_link"]["expires_at"] = "2001-01-01T00:00:00+00:00"
        self.write_meta(meta)
        revoked_trip = self.ok(self.olive, "POST", "/api/trips", {"name": "Fictional Revoked Trip"}, 201)["slug"]
        rv = self.ok(self.olive, "POST", self.link_path(revoked_trip), {}, 201)
        self.ok(self.olive, "DELETE", self.link_path(revoked_trip))
        answers = []
        for path in ("/s/" + sharelink.new_token(), expired["path"], d["path"], rv["path"], "/s/short", "/s/",
                     "/s", "/s/" + "A" * 43 + "/img/" + self.cover.split("/", 1)[1], "/s/" + "x" * 5000):
            r = self.gone(path)
            answers.append(sorted((k, v) for k, v in r.getheaders() if k not in ("Date", "Connection")))
        self.assertTrue(all(a == answers[0] for a in answers), "every failure answers alike")

    def test_deleted_trip_link_is_dead(self):
        d = self.mint()
        self.ok(self.olive, "DELETE", "/api/trips/" + self.slug)
        self.gone(d["path"])


class SharedPageContentTests(ShareBase):
    def setUp(self):
        super().setUp()
        self.d = self.mint()
        s, body, self.r = self.get(self.d["path"])
        self.assertEqual(s, 200)
        self.page = body.decode()
        # The page without the token itself (random characters could match
        # any short string below by chance).
        self.text = self.page.replace(self.d["token"], "TOKEN")

    def test_no_editing_affordances(self):
        low = self.text.lower()
        for tag in ("<form", "<input", "<button", "<textarea", "<select", "contenteditable", "draggable",
                    "<iframe", "<object", "<embed", "onclick", "onload", "javascript:", "<style", 'style="'):
            self.assertNotIn(tag, low, tag)
        for path in ("/api/", "/files/", "/login", "/logout", "#/trip", "x-wanderlost", "csrf"):
            self.assertNotIn(path, low, path)
        # Inline scripts: none. Every script is one of the page's own files.
        scripts = re.findall(r"<script\b([^>]*)>(.*?)</script>", self.page, re.S)
        self.assertTrue(scripts)
        for attrs, inline in scripts:
            self.assertEqual(inline.strip(), "")
            self.assertRegex(attrs, r'^ src="/s/_/(leaflet|share)\.js"$')

    def test_no_attachments_or_booking_codes(self):
        for hidden in ("attachments", "boarding-pass", self.attach_img.split("/", 1)[1], self.doc.split("/", 1)[1],
                       "fictional-itinerary", "FAKE123", "ENTRYCODE77", "PNRSECRET1", "RESCODE88", "12A",
                       "Fictional Sibling Secret", "fictional-ed", "fictional-vi", "Fictional-Ed", "Fictional-Vi",
                       "Fictional-Olive", "Can view", "Can edit", "Owner"):
            self.assertNotIn(hidden, self.text, hidden)
        # Attachment files cannot be fetched through the link, even if they are images.
        tok = self.d["token"]
        for rel in (self.attach_img, self.doc):
            name = rel.split("/", 1)[1]
            for p in ("/s/%s/img/%s" % (tok, name), "/s/%s/img/../%s" % (tok, rel), "/s/%s/attachments/%s" % (tok, name),
                      "/s/%s/%s" % (tok, rel), "/s/%s/img/%s" % (tok, urllib.parse.quote(rel, safe=""))):
                s = self.get(p)[0]
                self.assertIn(s, (404,), p)

    def test_all_assets_are_same_origin(self):
        refs = re.findall(r'\b(?:src|href)="([^"]*)"', self.page)
        self.assertTrue(refs)
        for ref in refs:
            self.assertTrue(ref.startswith("/s/"), ref)
        # The tile URL is data for the map script, not a resource the page loads.
        self.assertNotRegex(self.page, r'(src|href)="https?:')
        self.assertNotIn("@import", self.page)
        for name in ("share.css",):
            with open(os.path.join(STATIC, "share", name)) as f:
                css = f.read()
            self.assertNotIn("@import", css)
            self.assertNotRegex(css, r"url\(\s*['\"]?(https?:)?//")
        for a in sharelink.ASSETS:
            self.assertEqual(self.get("/s/_/" + a)[0], 200, a)

    def test_share_js_has_no_write_path(self):
        with open(os.path.join(STATIC, "share", "share.js")) as f:
            js = f.read()
        for bad in ("fetch(", "XMLHttpRequest", "sendBeacon", "WebSocket", "EventSource", "import ", "/api",
                    "innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "draggable: true",
                    "'POST'", "'PATCH'", "'PUT'", "'DELETE'", "localStorage", "serviceWorker", "eval("):
            self.assertNotIn(bad, js, bad)
        self.assertIn("textContent", js)
        self.assertIn("draggable: false", js)

    def test_headers_on_page_assets_images_and_failures(self):
        tok = self.d["token"]
        image = "/s/%s/img/%s" % (tok, self.cover.split("/", 1)[1])
        thumb = "/s/%s/thumb/%s" % (tok, self.cover.split("/", 1)[1])
        paths = [self.d["path"], "/s/_/share.js", "/s/_/share.css", "/s/_/leaflet.js", "/s/_/leaflet.css",
                 image, thumb, "/s/" + sharelink.new_token(), "/s/_/nope.js"]
        for p in paths:
            s, _, r = self.get(p)
            self.assertIn(s, (200, 404), p)
            self.assertEqual(r.getheader("Referrer-Policy"), "no-referrer", p)
            self.assertEqual(r.getheader("X-Robots-Tag"), "noindex, nofollow", p)
            # Photos (O3): 5 minutes, then revalidate (which re-checks the
            # token); everything else, the page included, is never stored.
            self.assertEqual(r.getheader("Cache-Control"),
                             "private, max-age=300" if p in (image, thumb) else "private, no-store", p)
            self.assertEqual(len(r.msg.get_all("Referrer-Policy")), 1, p)
            csp = r.getheader("Content-Security-Policy")
            for d in ("connect-src 'none'", "form-action 'none'", "script-src 'self'", "frame-ancestors 'none'",
                      "default-src 'none'"):
                self.assertIn(d, csp, p)
            self.assertEqual(r.getheader("X-Content-Type-Options"), "nosniff")
        csp = self.r.getheader("Content-Security-Policy")
        self.assertIn("img-src 'self' data: https://tile.openstreetmap.org", csp)
        self.assertNotIn("unsafe", csp)
        self.assertIn('<meta name="referrer" content="no-referrer">', self.page)
        # HEAD carries the same headers and no body.
        s, body, r = self.srv.request("HEAD", self.d["path"], raw=True)
        self.assertEqual((s, body, r.getheader("Referrer-Policy")), (200, b"", "no-referrer"))
        # The app's own pages keep their usual policy.
        _, _, r = self.srv.request("GET", "/login", raw=True)
        self.assertEqual(r.getheader("Referrer-Policy"), "strict-origin-when-cross-origin")

    def test_view_writes_nothing(self):
        trip_dir = os.path.join(self.dir, "trips", self.slug)
        path = os.path.join(trip_dir, "trip.json")
        with open(path) as f:
            raw = json.load(f)
        del raw["days"][0]["entries"][0]["id"]  # normalisation would add one (and save)
        with open(path, "w") as f:
            json.dump(raw, f)
        before = {n: os.stat(os.path.join(trip_dir, n)).st_mtime_ns for n in os.listdir(trip_dir)}
        self.assertEqual(self.get(self.d["path"])[0], 200)
        self.assertEqual(self.get("/s/%s/img/%s" % (self.d["token"], self.cover.split("/", 1)[1]))[0], 200)
        after = {n: os.stat(os.path.join(trip_dir, n)).st_mtime_ns for n in os.listdir(trip_dir)}
        self.assertEqual(before, after)
        # Only GET and HEAD: anything else is refused before the token is looked at.
        for m in ("POST", "PUT", "PATCH", "DELETE"):
            s, _, r = self.srv.request(m, self.d["path"], {"name": "x"}, raw=True)
            self.assertEqual(s, 405, m)
            self.assertEqual(r.getheader("Referrer-Policy"), "no-referrer")
        self.assertEqual(after, {n: os.stat(os.path.join(trip_dir, n)).st_mtime_ns for n in os.listdir(trip_dir)})


class TokenGrantsNothingElseTests(ShareBase):
    def test_api_and_files_refuse_the_token(self):
        d = self.mint()
        tok = d["token"]
        carriers = [{"Authorization": "Bearer " + tok}, {"Cookie": "wl_session=" + tok},
                    {"Cookie": "wl_share=" + tok}, {"X-Wanderlost": tok}]
        routes = ["/api/trips", "/api/trips/" + self.slug, "/api/trips/%s/access" % self.slug,
                  "/api/trips/%s/activity" % self.slug, "/api/trips/" + self.sibling, "/api/me",
                  "/files/%s/%s" % (self.slug, self.cover), "/files/%s/%s" % (self.slug, self.doc),
                  "/files/%s/%s" % (self.slug, self.attach_img), "/api/trips/%s/share-link" % self.slug,
                  "/api/trips/%s/export" % self.slug]
        for route in routes:
            for h in carriers:
                s, _, _ = self.srv.request("GET", route, headers=h, raw=True)
                self.assertEqual(s, 401, (route, h))
            sep = "&" if "?" in route else "?"
            s, _, _ = self.srv.request("GET", route + sep + "token=" + tok, raw=True)
            self.assertEqual(s, 401, route)
        # Writes with the token are refused too, and the trip is unchanged.
        s, _, _ = self.srv.request("PATCH", "/api/trips/" + self.slug, {"name": "Hijacked"},
                                   {"Authorization": "Bearer " + tok}, raw=True)
        self.assertEqual(s, 401)
        self.assertEqual(self.ok(self.olive, "GET", "/api/trips/" + self.slug)["name"], "Fictional Shared Coast")
        # Paths that try to climb out of /s/<token> land nowhere.
        for p in ("/s/%s/../../api/trips/%s" % (tok, self.slug), "/s/%s/api/trips/%s" % (tok, self.slug),
                  "/s/%s/files/%s/%s" % (tok, self.slug, self.cover), "/s/%s/%s" % (tok, self.sibling),
                  "/s/%s/img/%s" % (tok, "nothing.png"), "/s/%s/" % tok, "/s/_/../server.py", "/s/_/sw.js",
                  "/s/_/app.css"):
            s, _, _ = self.get(p)
            self.assertIn(s, (401, 404), p)
            self.assertNotEqual(s, 200, p)

    def test_only_the_owner_manages_the_link(self):
        for cookie in (self.ed, self.vi):
            for m, body in (("GET", None), ("POST", {}), ("DELETE", None)):
                s, _ = self.call(cookie, m, self.link_path(), body)
                self.assertEqual(s, 403, (m, cookie))
        s, _ = self.srv.request("POST", self.link_path(), {}, {"X-Wanderlost": "1"})
        self.assertEqual(s, 401)
        # Someone with no access at all gets the usual 404.
        stranger, _ = self.add_user(self.admin, "fictional-stranger")
        self.assertEqual(self.call(stranger, "GET", self.link_path())[0], 404)
        # An admin may (like every owner route).
        d = self.mint(cookie=self.admin)
        self.assertEqual(self.get(d["path"])[0], 200)
        # The activity log records the event, by whom, never the token.
        acts = self.ok(self.olive, "GET", "/api/trips/%s/activity" % self.slug)["activity"]
        self.assertIn("share-link", [a["action"] for a in acts])

    def test_one_link_shows_one_trip(self):
        d = self.mint()
        sib = self.ok(self.admin, "POST", self.link_path(self.sibling), {}, 201)
        mine = self.get(d["path"])[1].decode()
        theirs = self.get(sib["path"])[1].decode()
        self.assertIn("Fictional Shared Coast", mine)
        self.assertNotIn("Fictional Sibling Secret", mine)
        self.assertIn("Fictional Sibling Secret", theirs)
        self.assertNotIn("Fictional Shared Coast", theirs)
        # The sibling's link cannot reach this trip's photos.
        self.gone("/s/%s/img/%s" % (sib["token"], self.cover.split("/", 1)[1]))


class LogRedactionTests(ShareBase):
    def capture(self, fn):
        buf = io.StringIO()
        env = {k: v for k, v in os.environ.items() if k != "WANDERLOST_QUIET"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(sys, "stderr", buf):
            fn()
        return buf.getvalue()

    def raw(self, line):
        """Send a raw request line (a malformed one makes the server log an error)."""
        s = socket.create_connection(("127.0.0.1", self.srv.port), timeout=5)
        try:
            s.sendall(line.encode() + b"\r\n\r\n")
            s.recv(65536)
        finally:
            s.close()

    def test_tokens_never_reach_the_log(self):
        d = self.mint()
        tok = d["token"]
        img = self.cover.split("/", 1)[1]

        def hits():
            self.get(d["path"])
            self.get("/s/%s/img/%s" % (tok, img))
            self.get("/%%73/%s" % tok)
            self.get("/s%%2F%s" % tok)
            self.get(d["path"] + "?utm=1")
            self.srv.request("POST", d["path"], {"x": 1}, raw=True)
            self.raw("GET /s/%s junk junk" % tok)      # 400 Bad request syntax
            self.raw("BREW /s/%s HTTP/1.1" % tok)      # 501 Unsupported method
            self.raw("GET /s/%s%s HTTP/1.1" % (tok, "x" * 70000))  # 414 too long
        out = self.capture(hits)
        self.assertNotIn(tok, out)
        self.assertNotIn(tok[:20], out)
        self.assertIn("/s/…", out)
        self.assertIn('"GET /s/… HTTP/1.1" 200', out)
        self.assertIn("/s/…/img/" + img, out)

    def test_handler_log_message_redacts(self):
        tok = sharelink.new_token()
        h = server.Handler.__new__(server.Handler)
        out = self.capture(lambda: server.Handler.log_message(h, "error: %r", "/s/" + tok))
        self.assertNotIn(tok, out)
        self.assertIn("/s/…", out)


class ServiceWorkerTests(unittest.TestCase):
    def test_share_files_are_not_precached(self):
        _, files = server.static_manifest()
        self.assertFalse([f for f in files if f.startswith("share/")])
        self.assertIn("js/accounts.js", files)


class ShareDialogSourceTests(unittest.TestCase):
    def test_owner_controls_and_framing(self):
        with open(os.path.join(STATIC, "js", "accounts.js")) as f:
            js = f.read()
        sec = js[js.index("async function shareLinkSection"):js.index("export async function leaveTrip")]
        for s in ("'Anyone with this link can view this trip until it expires or you revoke it.'",
                  "'Create link'", "'Copy link'", "'Revoke'", "tpath('/share-link')", "EXPIRY_LABEL[d]",
                  "String(link.default_expiry || 30)"):
            self.assertIn(s, sec)
        self.assertNotIn("checked", sec)  # nothing pre-ticked
        self.assertIn("access.can_share", js)


if __name__ == "__main__":
    unittest.main()
