"""New-trip auto cover: a landscape photo of the trip's region from Wikimedia
Commons, set once at creation and only while the trip has no cover. The
network is never touched: photos.http_get is replaced by CoverNet, which
answers Commons searches from fixtures. Only fictional places are used."""

import json
import os
import threading
import time
import unittest
import urllib.parse
from unittest import mock

from wanderlost import photos, server
from tests.test_app import Base, JPG, PNG, Server


def jpg(tag):
    return JPG + tag.encode()


def info(title, w, h, license="CC BY-SA 4.0", creator='<a href="//commons.wikimedia.org/wiki/User:Fictional">Fictional Photographer</a>',
         mime="image/jpeg", host="thumb.wikimedia.org"):
    return {"title": title, "width": w, "height": h, "mime": mime,
            "thumburl": "https://%s/thumb/%s" % (host, urllib.parse.quote(title[5:])),
            "url": "https://%s/orig/%s" % (host, urllib.parse.quote(title[5:])),
            "descriptionurl": "https://commons.wikimedia.org/wiki/" + urllib.parse.quote(title, safe=":"),
            "license": license, "creator": creator}


class CoverNet:
    """Commons search fixtures. results: search text -> [info(...)], in rank
    order; a search not listed finds nothing. `gate` (an Event) holds every
    request until set; `fail` raises FetchError for every request."""

    def __init__(self, results=None, fail=None, gate=None):
        self.results = results or {}
        self.fail = fail
        self.gate = gate
        self.urls = []
        self.searches = []
        self.downloads = []

    def __call__(self, url, limit, headers=None, data=None):
        self.urls.append(url)
        if self.gate is not None:
            assert self.gate.wait(10), "test gate never opened"
        if self.fail:
            raise photos.FetchError(self.fail)
        p = urllib.parse.urlsplit(url)
        q = dict(urllib.parse.parse_qsl(p.query))
        if p.hostname == "commons.wikimedia.org" and q.get("generator") == "search":
            self.searches.append(q["gsrsearch"])
            assert q["gsrnamespace"] == "6" and q["iiurlwidth"] == str(photos.COVER_WIDTH)
            pages = []
            for i, f in enumerate(self.results.get(q["gsrsearch"], []), 1):
                pages.append({"pageid": 100 + i, "index": i, "title": f["title"], "imageinfo": [{
                    "url": f["url"], "thumburl": f["thumburl"], "descriptionurl": f["descriptionurl"],
                    "width": f["width"], "height": f["height"], "mime": f["mime"],
                    "extmetadata": {"ObjectName": {"value": f["title"][5:-4]},
                                    "Artist": {"value": f["creator"]},
                                    "LicenseShortName": {"value": f["license"]},
                                    "LicenseUrl": {"value": "https://creativecommons.org/licenses/by-sa/4.0"}}}]})
            return json.dumps({"query": {"pages": pages}} if pages else {"batchcomplete": True}).encode(), "application/json"
        if p.hostname in ("thumb.wikimedia.org", "upload.wikimedia.org"):  # Commons serves thumbs from thumb.
            self.downloads.append(urllib.parse.unquote(p.path.split("/thumb/", 1)[1]))
            return jpg(self.downloads[-1]), "image/jpeg"
        raise AssertionError("unexpected URL in test: " + url)


Q1, Q2, Q3 = photos.COVER_SEARCHES
LANDSCAPE = info("File:Verrow Lake at dawn.jpg", 4000, 2667)
PORTRAIT = info("File:Verrow Lake tower.jpg", 3000, 4500)


class AutoCoverBase(Base):
    def setUp(self):
        super().setUp()
        self.srv.stop()
        self.srv = Server(self.dir, WANDERLOST_AUTO_COVER="on")
        p = mock.patch.object(photos, "_sleep", lambda s: None)
        p.start()
        self.addCleanup(p.stop)

    def net(self, fake):
        p = mock.patch.object(photos, "http_get", fake)
        p.start()
        self.addCleanup(p.stop)
        return fake

    def wait_covers(self):
        """Join every auto-cover thread still running."""
        for t in threading.enumerate():
            if t.name.startswith("auto-cover-"):
                t.join(10)
                self.assertFalse(t.is_alive(), "auto cover thread did not finish")

    def create(self, name):
        trip = self.new_trip(name)
        self.wait_covers()
        return trip

    def images(self, slug):
        return sorted(os.listdir(os.path.join(self.dir, "trips", slug, "images")))

    def read(self, slug, rel):
        with open(os.path.join(self.dir, "trips", slug, rel), "rb") as f:
            return f.read()


class AutoCoverTests(AutoCoverBase):
    def test_landscape_photo_becomes_the_cover_with_its_attribution(self):
        net = self.net(CoverNet({Q1 % "Lake Verrow": [LANDSCAPE]}))
        trip = self.create("Trip to Lake Verrow 2027")
        self.assertIsNone(trip["cover"])  # the 201 does not wait for the search
        cover = self.ok("GET", "/api/trips/" + trip["slug"])["cover"]
        self.assertTrue(cover["file"].startswith("images/"))
        self.assertEqual(self.images(trip["slug"]), [cover["file"][7:]])
        self.assertEqual(self.read(trip["slug"], cover["file"]), jpg("Verrow Lake at dawn.jpg"))
        self.assertEqual(cover["caption"], "")
        self.assertTrue(cover["auto"])
        self.assertEqual(cover["source"], "wikimedia")
        self.assertEqual(cover["source_url"], "https://commons.wikimedia.org/wiki/File:Verrow%20Lake%20at%20dawn.jpg")
        self.assertEqual(cover["creator"], "Fictional Photographer")
        self.assertEqual(cover["license"], "CC BY-SA 4.0")
        self.assertEqual(cover["license_url"], "https://creativecommons.org/licenses/by-sa/4.0")
        self.assertEqual(cover["title"], "Verrow Lake at dawn")
        self.assertEqual(net.searches, [Q1 % "Lake Verrow"])
        self.assertEqual(net.downloads, ["Verrow Lake at dawn.jpg"])
        # On disk, and on the trips list.
        self.assertEqual(self.disk(trip["slug"])["cover"]["license"], "CC BY-SA 4.0")
        listed = [t for t in self.ok("GET", "/api/trips")["trips"] if t["slug"] == trip["slug"]][0]
        self.assertEqual(listed["cover"], cover["file"])
        # Logged, so open trip pages hear about it.
        with open(os.path.join(self.dir, "trips", trip["slug"], "activity.jsonl")) as f:
            actions = [json.loads(line)["action"] for line in f]
        self.assertEqual(actions, ["create-trip", "auto-cover"])

    def test_upload_host_thumbnails_also_download(self):
        old_host = info("File:Verrow Lake at dawn.jpg", 4000, 2667, host="upload.wikimedia.org")
        self.net(CoverNet({Q1 % "Lake Verrow": [old_host]}))
        trip = self.create("Lake Verrow")
        self.assertIsNotNone(self.ok("GET", "/api/trips/" + trip["slug"])["cover"])

    def test_portrait_results_are_skipped_for_a_landscape_one(self):
        net = self.net(CoverNet({Q1 % "Lake Verrow": [
            PORTRAIT, info("File:Verrow square.jpg", 3000, 3000),
            info("File:Verrow strip panorama.jpg", 9000, 1200),     # thinner than COVER_MAX_RATIO
            info("File:Verrow tiny.jpg", 800, 500),                 # too small
            info("File:Verrow unlicensed.jpg", 4000, 2600, license=""),
            info("File:Map of Lake Verrow.png", 4000, 2600, mime="image/png"),
            LANDSCAPE]}))
        trip = self.create("Lake Verrow")
        cover = self.ok("GET", "/api/trips/" + trip["slug"])["cover"]
        self.assertEqual(self.read(trip["slug"], cover["file"]), jpg("Verrow Lake at dawn.jpg"))
        self.assertEqual(net.downloads, ["Verrow Lake at dawn.jpg"])  # nothing else was even fetched

    def test_only_portraits_leaves_the_trip_without_a_cover(self):
        net = self.net(CoverNet({q % "Lake Verrow": [PORTRAIT] for q in (Q1, Q2, Q3)}))
        trip = self.create("Lake Verrow")
        self.assertIsNone(self.ok("GET", "/api/trips/" + trip["slug"])["cover"])
        self.assertEqual(net.downloads, [])
        self.assertEqual(self.images(trip["slug"]), [])

    def test_falls_back_to_less_curated_searches(self):
        net = self.net(CoverNet({Q3 % "Lake Verrow": [LANDSCAPE]}))
        trip = self.create("Lake Verrow")
        self.assertIsNotNone(self.ok("GET", "/api/trips/" + trip["slug"])["cover"])
        self.assertEqual(net.searches, [Q1 % "Lake Verrow", Q2 % "Lake Verrow", Q3 % "Lake Verrow"])

    def test_several_places_fall_back_to_the_first(self):
        net = self.net(CoverNet({Q1 % "Quillan": [LANDSCAPE]}))
        trip = self.create("Quillan & Port Ember")
        self.assertIsNotNone(self.ok("GET", "/api/trips/" + trip["slug"])["cover"])
        self.assertEqual(net.searches, [q % "Quillan Port Ember" for q in (Q1, Q2, Q3)] + [Q1 % "Quillan"])

    def test_nothing_found_creates_the_trip_without_a_cover(self):
        net = self.net(CoverNet())
        trip = self.create("Lake Verrow")
        self.assertEqual(len(net.searches), 3)
        got = self.ok("GET", "/api/trips/" + trip["slug"])
        self.assertIsNone(got["cover"])
        self.assertEqual(self.images(trip["slug"]), [])

    def test_source_failure_creates_the_trip_without_a_cover(self):
        net = self.net(CoverNet(fail="could not reach the photo source (fictional outage)"))
        trip = self.create("Lake Verrow")
        self.assertEqual(len(net.urls), 1)
        self.assertIsNone(self.ok("GET", "/api/trips/" + trip["slug"])["cover"])
        self.assertEqual(self.images(trip["slug"]), [])

    def test_a_broken_answer_creates_the_trip_without_a_cover(self):
        self.net(lambda *a, **k: (b'{"query": {"pages": "not a list of pages"}}', "application/json"))
        trip = self.create("Lake Verrow")
        self.assertIsNone(self.ok("GET", "/api/trips/" + trip["slug"])["cover"])

    def test_a_failed_download_tries_the_next_landscape(self):
        bad = info("File:Verrow elsewhere.jpg", 4000, 2600, host="example.invalid")  # outside the allowed host
        net = self.net(CoverNet({Q1 % "Lake Verrow": [bad, LANDSCAPE]}))
        trip = self.create("Lake Verrow")
        cover = self.ok("GET", "/api/trips/" + trip["slug"])["cover"]
        self.assertEqual(self.read(trip["slug"], cover["file"]), jpg("Verrow Lake at dawn.jpg"))
        self.assertNotIn("example.invalid", " ".join(net.urls))

    def test_creation_does_not_wait_for_the_search(self):
        gate = threading.Event()
        self.net(CoverNet({Q1 % "Lake Verrow": [LANDSCAPE]}, gate=gate))
        start = time.monotonic()
        trip = self.new_trip("Lake Verrow")
        self.assertLess(time.monotonic() - start, 5)
        self.assertIsNone(self.ok("GET", "/api/trips/" + trip["slug"])["cover"])
        gate.set()
        self.wait_covers()
        self.assertIsNotNone(self.ok("GET", "/api/trips/" + trip["slug"])["cover"])

    def test_a_cover_the_user_chose_is_kept(self):
        # The user adds a cover while the search is still running.
        gate = threading.Event()
        self.net(CoverNet({Q1 % "Lake Verrow": [LANDSCAPE]}, gate=gate))
        trip = self.new_trip("Lake Verrow")
        mine = self.upload(trip["slug"], "cover", "trip", "my-own.png", PNG + b"mine")["item"]
        gate.set()
        self.wait_covers()
        cover = self.ok("GET", "/api/trips/" + trip["slug"])["cover"]
        self.assertEqual(cover["file"], mine["file"])
        self.assertNotIn("auto", cover)
        self.assertEqual(self.images(trip["slug"]), [mine["file"][7:]])  # the downloaded file is gone

    def test_never_replaces_an_existing_cover(self):
        net = self.net(CoverNet({Q1 % "Lake Verrow": [LANDSCAPE]}))
        app = self.srv.httpd.app
        slug = self.ok("POST", "/api/trips", {"name": "Untitled trip"}, 201)["slug"]
        mine = self.upload(slug, "cover", "trip", "my-own.jpg", jpg("mine"))["item"]
        self.assertEqual(server.auto_cover(app, slug, "Lake Verrow"), "kept")
        self.assertEqual(len(net.downloads), 1)
        self.assertEqual(self.ok("GET", "/api/trips/" + slug)["cover"]["file"], mine["file"])
        self.assertEqual(self.images(slug), [mine["file"][7:]])

    def test_creation_cannot_carry_a_cover(self):
        # A user-supplied cover comes by upload; the create body may not hold one.
        self.net(CoverNet())
        s, d = self.req("POST", "/api/trips", {"name": "Lake Verrow", "cover": {"file": "images/x.jpg"}})
        self.assertEqual(s, 400, d)

    def test_replace_and_remove_work_on_the_auto_cover(self):
        self.net(CoverNet({Q1 % "Lake Verrow": [LANDSCAPE]}))
        slug = self.create("Lake Verrow")["slug"]
        auto = self.ok("GET", "/api/trips/" + slug)["cover"]
        # Caption edits work as on any cover.
        self.ok("PATCH", "/api/trips/%s/items/%s" % (slug, auto["id"]), {"caption": "Morning at the lake"})
        # Replace: the new cover is plainly the user's, the old file is deleted.
        mine = self.upload(slug, "cover", "trip", "my-own.jpg", jpg("mine"))["item"]
        cover = self.ok("GET", "/api/trips/" + slug)["cover"]
        self.assertEqual(cover["file"], mine["file"])
        for key in ("auto", "source", "creator", "license"):
            self.assertNotIn(key, cover)
        self.assertEqual(self.images(slug), [mine["file"][7:]])
        # Remove, on a fresh auto cover.
        slug2 = self.create("Lake Verrow")["slug"]
        self.assertIsNotNone(self.ok("GET", "/api/trips/" + slug2)["cover"])
        self.ok("PATCH", "/api/trips/" + slug2, {"cover": None})
        self.assertIsNone(self.ok("GET", "/api/trips/" + slug2)["cover"])
        self.assertEqual(self.images(slug2), [])

    def test_a_name_with_no_place_makes_no_request(self):
        net = self.net(CoverNet())
        for name in ("Untitled trip", "Summer 2027", ""):
            self.ok("POST", "/api/trips", {"name": name}, 201)
        self.wait_covers()
        self.assertEqual(net.urls, [])

    def test_the_trip_deleted_meanwhile(self):
        gate = threading.Event()
        self.net(CoverNet({Q1 % "Lake Verrow": [LANDSCAPE]}, gate=gate))
        slug = self.new_trip("Lake Verrow")["slug"]
        self.ok("DELETE", "/api/trips/" + slug)
        gate.set()
        self.wait_covers()
        self.assertEqual(self.req("GET", "/api/trips/" + slug)[0], 404)
        self.assertFalse(os.path.exists(os.path.join(self.dir, "trips", slug)))


class OffSwitchTests(Base):
    def test_off_makes_no_request(self):
        # The shared test server runs with WANDERLOST_AUTO_COVER=off.
        net = CoverNet({Q1 % "Lake Verrow": [LANDSCAPE]})
        with mock.patch.object(photos, "http_get", net):
            trip = self.new_trip("Lake Verrow")
        self.assertEqual(net.urls, [])
        self.assertIsNone(self.ok("GET", "/api/trips/" + trip["slug"])["cover"])

    def test_default_is_on(self):
        self.assertTrue(server.Config({"DATA_DIR": self.dir}).auto_cover)
        for off in ("off", "0", "false", "no", "OFF"):
            self.assertFalse(server.Config({"DATA_DIR": self.dir, "WANDERLOST_AUTO_COVER": off}).auto_cover)


class CoverPlacesTests(unittest.TestCase):
    def test_names(self):
        cases = {
            "Lake Verrow & Port Ember 2027": ["Lake Verrow Port Ember", "Lake Verrow"],
            "Trip to Quillan": ["Quillan"],
            "Isle of Quillan road trip": ["Isle of Quillan"],
            "New Port Ember weekend": ["New Port Ember"],
            "Our honeymoon: Quillan": ["Quillan"],
            "New Year's Eve in Port Ember": ["Port Ember"],
            "Quillan, Verrow and Ember": ["Quillan Verrow Ember", "Quillan"],
            "Untitled trip": [], "Summer 2027": [], "": [], None: [],
            'Quillan "incategory:X" -Verrow': ["Quillan incategory X Verrow", "Quillan incategory"],
        }
        for name, want in cases.items():
            self.assertEqual(photos.cover_places(name), want, name)


if __name__ == "__main__":
    unittest.main()
