"""Photo fetching tests. The network is never touched: wanderlost.photos.http_get,
the module's only network call, is replaced by FakeNet, which answers from
fixtures and records every URL asked for. Place names are real; every response is an invented fixture."""

import email.message
import email.utils
import io
import json
import os
import urllib.error
import urllib.parse
import unittest
from unittest import mock

from wanderlost import photos, server
from tests.test_app import Base, JPG, PNG, Server

HTML = b"<!doctype html><title>Not an image</title>"
SYNC_PAUSE = server.SYNC_PAUSE  # the shipped value, before PhotoBase zeroes it


def jpg(tag):
    return JPG + tag.encode()


class FakeNet:
    """Fixture answers for the Wikimedia and Google APIs."""

    def __init__(self, article=None, lead=None, article_images=(), nearby=(), files=None,
                 google_places=None, fail=None):
        self.article = article            # Wikipedia article title near the point, or None
        self.lead = lead                  # its lead image (file name without "File:")
        self.article_images = list(article_images)
        self.nearby = list(nearby)        # Commons geotagged file titles
        self.files = files or {}          # "File:X.jpg" -> (bytes, content type)
        self.google_places = google_places
        self.fail = fail                  # raise FetchError for every request
        self.urls = []

    def thumb(self, title):
        return "https://upload.wikimedia.org/thumb/" + urllib.parse.quote(title[5:])

    def __call__(self, url, limit, headers=None, data=None):
        self.urls.append(url)
        if self.fail:
            raise photos.FetchError(self.fail)
        p = urllib.parse.urlsplit(url)
        q = dict(urllib.parse.parse_qsl(p.query))
        if p.hostname == "en.wikipedia.org":
            if q.get("generator") == "geosearch":
                pages = []
                if self.article:
                    pages.append({"pageid": 7, "index": 1, "title": self.article,
                                  "coordinates": [{"lat": 14.0, "lon": -38.0}],
                                  **({"pageimage": self.lead} if self.lead else {})})
                pages.append({"pageid": 8, "index": 2, "title": "Somewhere Far (fictional)",
                              "coordinates": [{"lat": 14.2, "lon": -38.2}], "pageimage": "Far.jpg"})
                return self.json({"query": {"pages": pages}})
            if q.get("prop") == "images":
                return self.json({"query": {"pages": [{"pageid": 7, "images": [
                    {"title": t} for t in self.article_images]}]}})
        if p.hostname == "commons.wikimedia.org":
            if q.get("list") == "geosearch":
                return self.json({"query": {"geosearch": [{"title": t} for t in self.nearby]}})
            if q.get("prop") == "imageinfo":
                pages, normalized = [], []
                for t in q["titles"].split("|"):
                    if "_" in t:  # as MediaWiki does
                        normalized.append({"from": t, "to": t.replace("_", " ")})
                        t = t.replace("_", " ")
                    if t not in self.files:
                        pages.append({"title": t, "missing": True})
                        continue
                    mime = "image/png" if t.lower().endswith(".png") else "image/jpeg"
                    pages.append({"title": t, "imageinfo": [{
                        "url": "https://upload.wikimedia.org/orig/x", "thumburl": self.thumb(t),
                        "descriptionurl": "https://commons.wikimedia.org/wiki/" + urllib.parse.quote(t, safe=":"),
                        "mime": mime, "extmetadata": {"ObjectName": {"value": "<b>%s</b>" % t[5:-4]}}}]})
                return self.json({"query": {"normalized": normalized, "pages": pages}})
        if p.hostname == "upload.wikimedia.org":
            title = "File:" + urllib.parse.unquote(p.path.split("/thumb/", 1)[1])
            body, ctype = self.files[title]
            if len(body) > limit:
                raise photos.FetchError("response too large")
            return body, ctype
        if p.hostname == "places.googleapis.com":
            if p.path.endswith(":searchText"):
                assert headers.get("X-Goog-Api-Key") == "test-key-not-real"
                return self.json({"places": self.google_places or []})
            return jpg(p.path), "image/jpeg"
        raise AssertionError("unexpected URL in test: " + url)

    @staticmethod
    def json(obj):
        return json.dumps(obj).encode(), "application/json"

    def hosts(self):
        return {urllib.parse.urlsplit(u).hostname for u in self.urls}


def quillan_net(**kw):
    """A fictional lighthouse with a lead image, two more article images
    (and a flag that must be skipped), plus two nearby Commons photos."""
    files = {
        "File:Inubosaki Lighthouse.jpg": (jpg("lead"), "image/jpeg"),
        "File:Inubosaki Lighthouse lamp room.png": (PNG + b"lamp", "image/png"),
        "File:Inubosaki Lighthouse from the sea.jpg": (jpg("sea"), "image/jpeg"),
        "File:Flag of Japan.png": (PNG + b"flag", "image/png"),
        "File:Choshi harbour.jpg": (jpg("harbour"), "image/jpeg"),
        "File:Byobugaura cliffs.jpg": (jpg("cliffs"), "image/jpeg"),
    }
    files.update(kw.pop("files", {}))
    args = dict(article="Inubosaki Lighthouse", lead="Inubosaki_Lighthouse.jpg",
                article_images=["File:Inubosaki Lighthouse lamp room.png", "File:Flag of Japan.png",
                                "File:Inubosaki Lighthouse.jpg", "File:Inubosaki Lighthouse from the sea.jpg",
                                "File:Inubosaki diagram.svg"],
                nearby=["File:Choshi harbour.jpg", "File:Byobugaura cliffs.jpg"], files=files)
    args.update(kw)
    return FakeNet(**args)


class PhotoBase(Base):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(server, "SYNC_PAUSE", 0)
        p.start()
        self.addCleanup(p.stop)
        self.waits = []  # backoff waits asked for; nothing in the tests really sleeps
        for name, value in (("_sleep", self.waits.append), ("_jitter", lambda: 0.5)):
            p = mock.patch.object(photos, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.slug = self.new_trip("Japan sample trip")["slug"]
        self.base = "/api/trips/" + self.slug
        self.day = self.ok("POST", self.base + "/days", {"title": "Day"}, 201)["item"]

    def net(self, fake):
        p = mock.patch.object(photos, "http_get", fake)
        p.start()
        self.addCleanup(p.stop)
        return fake

    def entry(self, title, lat=14.0, lng=-38.0, **kw):
        kw.update(title=title, lat=lat, lng=lng)
        return self.ok("POST", "%s/days/%s/entries" % (self.base, self.day["id"]), kw, 201)["item"]

    def fetch(self, eid, status=200):
        return self.ok("POST", "%s/entries/%s/fetch-photos" % (self.base, eid), None, status)

    def photos_of(self, eid, trip=None):
        trip = trip or self.ok("GET", self.base)
        for d in trip["days"]:
            for e in d["entries"]:
                if e["id"] == eid:
                    return e["photos"]

    def stored(self, rel):
        with open(os.path.join(self.dir, "trips", self.slug, rel), "rb") as f:
            return f.read()

    def images(self):
        return sorted(os.listdir(os.path.join(self.dir, "trips", self.slug, "images")))


class EntryFetchTests(PhotoBase):
    def test_fetch_stores_files_with_provenance_in_order(self):
        fake = self.net(quillan_net())
        e = self.entry("Inubosaki Lighthouse")
        r = self.fetch(e["id"])
        self.assertEqual(r["result"]["status"], "fetched")
        self.assertEqual((r["result"]["fetched"], r["result"]["source"]), (5, "wikimedia"))
        ph = self.photos_of(e["id"], r["trip"])
        # Lead image first, then the article's other images, then nearby Commons photos.
        self.assertEqual([self.stored(p["file"]) for p in ph],
                         [jpg("lead"), PNG + b"lamp", jpg("sea"), jpg("harbour"), jpg("cliffs")])
        self.assertEqual([p["caption"] for p in ph],
                         ["Inubosaki Lighthouse", "Inubosaki Lighthouse lamp room", "Inubosaki Lighthouse from the sea",
                          "Choshi harbour", "Byobugaura cliffs"])
        for p in ph:
            self.assertEqual(p["source"], "wikimedia")
            self.assertTrue(p["source_url"].startswith("https://commons.wikimedia.org/wiki/File:"))
            self.assertRegex(p["file"], r"^images/[0-9a-f]{8}-[A-Za-z0-9_-]+\.(jpg|png)$")
            self.assertTrue(p["id"].startswith("p-"))
        self.assertTrue(ph[1]["file"].endswith(".png"))
        # Saved in trip.json like uploads, and served like uploads.
        self.assertEqual(self.disk(self.slug)["days"][0]["entries"][0]["photos"], ph)
        self.assertEqual(self.req("GET", "/files/%s/%s" % (self.slug, ph[0]["file"]), raw=True)[0], 200)
        self.assertEqual(fake.hosts(), {"en.wikipedia.org", "commons.wikimedia.org", "upload.wikimedia.org"})
        # Captions stay editable; provenance is not.
        self.ok("PATCH", self.base + "/items/" + ph[0]["id"], {"caption": "The light at dusk"})
        self.assertEqual(self.req("PATCH", self.base + "/items/" + ph[0]["id"], {"source": "upload"})[0], 400)

    def test_place_name_preferred_over_title_and_cap_of_nine(self):
        many = {"File:Choshi view %d.jpg" % i: (jpg("v%d" % i), "image/jpeg") for i in range(12)}
        self.net(quillan_net(files=many, nearby=sorted(many)))
        e = self.entry("Lunch stop")
        # place_name is not an API field; an importer or hand edit may add it.
        path = os.path.join(self.dir, "trips", self.slug, "trip.json")
        data = self.disk(self.slug)
        data["days"][0]["entries"][0]["place_name"] = "Inubosaki Lighthouse"
        with open(path, "w") as f:
            json.dump(data, f)
        r = self.fetch(e["id"])
        ph = self.photos_of(e["id"], r["trip"])
        self.assertEqual(len(ph), 9)
        self.assertEqual(self.stored(ph[0]["file"]), jpg("lead"))  # matched the article by place_name

    def test_refetch_replaces_fetched_and_keeps_uploads(self):
        e = self.entry("Inubosaki Lighthouse")
        up = self.upload(self.slug, "photo", e["id"], "mine.jpg", jpg("mine"))["item"]
        self.net(quillan_net())
        ph = self.photos_of(e["id"], self.fetch(e["id"])["trip"])
        self.assertEqual(ph[0]["id"], up["id"])  # the upload stays first
        self.assertNotIn("source", ph[0])
        old_files = [p["file"] for p in ph[1:]]
        up2 = self.upload(self.slug, "photo", e["id"], "mine2.png", PNG)["item"]
        self.net(FakeNet(nearby=["File:Choshi new.jpg"], files={"File:Choshi new.jpg": (jpg("new"), "image/jpeg")}))
        r = self.fetch(e["id"])
        self.assertEqual(r["result"]["fetched"], 1)
        ph = self.photos_of(e["id"], r["trip"])
        self.assertEqual([p["id"] for p in ph][0], up["id"])
        self.assertEqual([p["id"] for p in ph][2], up2["id"])
        self.assertEqual(self.stored(ph[1]["file"]), jpg("new"))  # in place of the old fetched set
        self.assertEqual(self.stored(ph[0]["file"]), jpg("mine"))
        for rel in old_files:  # old fetched files are deleted
            self.assertFalse(os.path.exists(os.path.join(self.dir, "trips", self.slug, rel)))
        self.assertEqual(len(self.images()), 3)

    def test_replacing_a_fetched_photo_makes_it_the_users(self):
        self.net(quillan_net())
        e = self.entry("Inubosaki Lighthouse")
        first = self.photos_of(e["id"], self.fetch(e["id"])["trip"])[0]
        item = self.upload(self.slug, "replace", first["id"], "mine.jpg", jpg("mine"))["item"]
        self.assertNotIn("source", item)
        self.assertNotIn("source_url", item)
        ph = self.photos_of(e["id"], self.fetch(e["id"])["trip"])
        self.assertIn(first["id"], [p["id"] for p in ph])  # the refetch kept it

    def test_nothing_found_leaves_entry_unchanged(self):
        self.net(quillan_net())
        e = self.entry("Inubosaki Lighthouse")
        before = self.photos_of(e["id"], self.fetch(e["id"])["trip"])
        files = self.images()
        self.net(FakeNet())
        r = self.fetch(e["id"])
        self.assertEqual(r["result"]["status"], "none")
        self.assertEqual(r["result"]["fetched"], 0)
        self.assertEqual(self.photos_of(e["id"], r["trip"]), before)
        self.assertEqual(self.images(), files)

    def test_source_error_leaves_entry_unchanged(self):
        e = self.entry("Inubosaki Lighthouse")
        self.upload(self.slug, "photo", e["id"], "mine.jpg", JPG)
        before = self.ok("GET", self.base)
        self.net(FakeNet(fail="could not reach the photo source (timed out)"))
        r = self.fetch(e["id"])
        self.assertEqual(r["result"]["status"], "error")
        self.assertIn("timed out", r["result"]["message"])
        self.assertEqual(r["trip"], before)
        self.assertEqual(len(self.images()), 1)

    def test_malformed_answer_is_an_error_not_a_crash(self):
        fake = quillan_net()
        fake.json = staticmethod(lambda obj: (b'{"query": {"pages": "nonsense"}}', "application/json"))
        self.net(fake)
        e = self.entry("Inubosaki Lighthouse")
        with mock.patch("sys.stderr"):
            r = self.fetch(e["id"])
        self.assertIn(r["result"]["status"], ("error", "none"))
        self.assertEqual(self.photos_of(e["id"], r["trip"]), [])

    def test_non_image_download_is_rejected(self):
        self.net(quillan_net(files={
            "File:Inubosaki Lighthouse.jpg": (HTML, "text/html"),                 # wrong type
            "File:Inubosaki Lighthouse lamp room.png": (HTML, "image/png"),       # lies about its type
            "File:Inubosaki Lighthouse from the sea.jpg": (b"GIF89a....", "image/jpeg"),
        }))
        e = self.entry("Inubosaki Lighthouse")
        r = self.fetch(e["id"])
        ph = self.photos_of(e["id"], r["trip"])
        self.assertEqual([self.stored(p["file"]) for p in ph], [jpg("harbour"), jpg("cliffs")])
        for name in self.images():
            data = self.stored("images/" + name)
            self.assertTrue(data.startswith(JPG[:3]) or data.startswith(PNG[:8]), name)

    def test_all_downloads_rejected_means_none_found(self):
        bad = {t: (HTML, "text/html") for t in quillan_net().files}
        self.net(quillan_net(files=bad))
        e = self.entry("Inubosaki Lighthouse")
        r = self.fetch(e["id"])
        self.assertEqual(r["result"]["status"], "none")
        self.assertEqual(self.images(), [])

    def test_download_guards(self):
        with mock.patch.object(photos, "http_get", lambda *a, **k: (HTML, "text/html")):
            self.assertRaises(photos.FetchError, photos.download_image, "https://upload.wikimedia.org/a.jpg", "wikimedia")
        with mock.patch.object(photos, "http_get", lambda *a, **k: (JPG, "image/jpeg")):
            self.assertEqual(photos.download_image("https://upload.wikimedia.org/a.jpg", "wikimedia")[1], ".jpg")
            for url in ("http://upload.wikimedia.org/a.jpg", "https://192.168.1.1/a.jpg",
                        "https://upload.wikimedia.org.evil.example/a.jpg"):
                self.assertRaises(photos.FetchError, photos.download_image, url, "wikimedia")
        # The real http_get refuses plain HTTP before any connection is made.
        self.assertRaises(photos.FetchError, photos.http_get, "http://example.invalid/", 10)

    def test_size_cap(self):
        big = {"File:Inubosaki Lighthouse.jpg": (JPG + b"\x00" * photos.MAX_IMAGE_BYTES, "image/jpeg")}
        self.net(quillan_net(files=big))
        e = self.entry("Inubosaki Lighthouse")
        ph = self.photos_of(e["id"], self.fetch(e["id"])["trip"])
        self.assertEqual(len(ph), 4)  # the oversized lead image was skipped
        self.assertTrue(all(len(self.stored(p["file"])) < 1000 for p in ph))

    def test_entry_without_coordinates_or_not_an_entry(self):
        fake = self.net(quillan_net())
        e = self.entry("Nowhere", lat=None, lng=None)
        self.fetch(e["id"], status=400)
        self.fetch(self.day["id"], status=400)
        self.fetch("e-missing", status=404)
        s, _ = self.req("POST", "%s/entries/%s/fetch-photos" % (self.base, e["id"]), None, {"X-Wanderlost": "0"})
        self.assertEqual(s, 403)
        self.assertEqual(fake.urls, [])


class TripSyncTests(PhotoBase):
    def test_sync_skips_and_reports(self):
        fake = self.net(quillan_net())
        a = self.entry("Inubosaki Lighthouse")
        b = self.entry("Has upload")
        self.upload(self.slug, "photo", b["id"], "mine.jpg", jpg("mine"))
        c = self.entry("No location", lat=None, lng=None)
        day2 = self.ok("POST", self.base + "/days", {"title": "Day 2"}, 201)["item"]
        d = self.ok("POST", "%s/days/%s/entries" % (self.base, day2["id"]),
                    {"title": "Open water", "lat": 15.0, "lng": -39.0}, 201)["item"]
        nothing = FakeNet()

        def route(url, *rest, **kw):  # "Open water" finds nothing
            target = nothing if "15.000000" in url else fake
            return target(url, *rest, **kw)
        self.net(route)
        r = self.ok("POST", self.base + "/fetch-photos")
        self.assertEqual(r["summary"], {"entries": 4, "fetched": 1, "skipped": 2, "none": 1, "failed": 0,
                                        "source": "wikimedia"})
        by = {x["entry"]: x for x in r["results"]}
        self.assertEqual(by[a["id"]]["status"], "fetched")
        self.assertEqual(by[b["id"]], {"entry": b["id"], "title": "Has upload", "status": "skipped",
                                       "fetched": 0, "message": "already has photos"})
        self.assertEqual(by[c["id"]]["status"], "skipped")
        self.assertEqual(by[d["id"]]["status"], "none")
        self.assertEqual(len(self.photos_of(a["id"], r["trip"])), 5)
        self.assertEqual([self.stored(p["file"]) for p in self.photos_of(b["id"], r["trip"])], [jpg("mine")])
        self.assertEqual(self.photos_of(c["id"], r["trip"]), [])
        self.assertEqual(self.photos_of(d["id"], r["trip"]), [])
        # A second sync skips the entry that now has photos.
        r = self.ok("POST", self.base + "/fetch-photos")
        self.assertEqual((r["summary"]["fetched"], r["summary"]["skipped"], r["summary"]["none"]), (0, 3, 1))

    def test_sync_includes_ideas(self):
        self.net(quillan_net())
        idea = self.ok("POST", self.base + "/ideas", {"title": "Inubosaki Lighthouse", "lat": 14.0, "lng": -38.0}, 201)["item"]
        r = self.ok("POST", self.base + "/fetch-photos")
        self.assertEqual((r["summary"]["entries"], r["summary"]["fetched"]), (1, 1))
        self.assertEqual(len(r["trip"]["ideas"][0]["photos"]), 5)
        self.assertEqual(r["results"][0]["entry"], idea["id"])

    def test_sync_survives_a_failing_entry(self):
        good = self.net(quillan_net())
        a = self.entry("Broken lookup", lat=15.0, lng=-39.0)
        b = self.entry("Inubosaki Lighthouse")

        def route(url, *rest, **kw):
            if "15.000000" in url:
                raise photos.FetchError("could not reach the photo source (timed out)")
            return good(url, *rest, **kw)
        self.net(route)
        r = self.ok("POST", self.base + "/fetch-photos")
        self.assertEqual((r["summary"]["failed"], r["summary"]["fetched"]), (1, 1))
        self.assertEqual(self.photos_of(a["id"], r["trip"]), [])
        self.assertEqual(len(self.photos_of(b["id"], r["trip"])), 5)

    def test_sync_on_empty_trip_and_busy_lock(self):
        self.net(FakeNet())
        r = self.ok("POST", self.base + "/fetch-photos")
        self.assertEqual(r["summary"]["entries"], 0)
        self.assertEqual(self.req("POST", "/api/trips/no-such-trip/fetch-photos")[0], 404)
        e = self.entry("Inubosaki Lighthouse")
        self.srv.httpd.app.fetch_lock.acquire()
        try:
            self.assertEqual(self.req("POST", self.base + "/fetch-photos")[0], 409)
            self.fetch(e["id"], status=409)
        finally:
            self.srv.httpd.app.fetch_lock.release()


class Throttle:
    """Wraps a fake: requests whose URL contains `match` get RateLimited
    (HTTP `status`, with `retry_after`) the first `times` times each URL is
    asked for, then are passed through."""

    def __init__(self, inner, match, times, status=429, retry_after=None):
        self.inner, self.match, self.times = inner, match, times
        self.status, self.retry_after = status, retry_after
        self.seen = {}
        self.refused = 0

    def __call__(self, url, *rest, **kw):
        if self.match in url:
            n = self.seen[url] = self.seen.get(url, 0) + 1
            if n <= self.times:
                self.refused += 1
                raise photos.RateLimited(self.status, self.retry_after)
        return self.inner(url, *rest, **kw)


class RateLimitTests(PhotoBase):
    def test_429_then_200_is_retried_and_fetched(self):
        t = self.net(Throttle(quillan_net(), "generator=geosearch", 1))
        e = self.entry("Inubosaki Lighthouse")
        r = self.fetch(e["id"])
        self.assertEqual((r["result"]["status"], r["result"]["fetched"]), ("fetched", 5))
        self.assertEqual(t.refused, 1)
        self.assertEqual(self.waits, [2.0 + 0.5 * 0.5])  # first backoff step plus jitter

    def test_backoff_steps_and_503(self):
        t = self.net(Throttle(quillan_net(), "list=geosearch", 3, status=503))
        e = self.entry("Inubosaki Lighthouse")
        self.assertEqual(self.fetch(e["id"])["result"]["status"], "fetched")
        self.assertEqual(t.refused, 3)
        self.assertEqual(self.waits, [2.25, 4.25, 8.25])

    def test_retry_after_is_honoured_and_capped(self):
        self.net(Throttle(quillan_net(), "upload.wikimedia.org", 1, retry_after=7.0))
        e = self.entry("Inubosaki Lighthouse")
        self.assertEqual(self.fetch(e["id"])["result"]["fetched"], 5)
        self.assertEqual(self.waits, [7.0] * 5)  # one 429 per image, each waits what the header said
        del self.waits[:]
        with mock.patch.object(photos, "http_get", Throttle(lambda *a, **k: (b"{}", "application/json"),
                                                             "", 2, retry_after=600.0)):
            self.assertEqual(photos.get_json("https://commons.wikimedia.org/w/api.php"), {})
        self.assertEqual(self.waits, [photos.MAX_RETRY_AFTER] * 2)

    def test_four_429s_fail_the_entry_and_sync_moves_on(self):
        good = quillan_net()
        a = self.entry("Throttled place", lat=15.0, lng=-39.0)
        b = self.entry("Inubosaki Lighthouse")
        t = self.net(Throttle(good, "15.000000", 99))
        r = self.ok("POST", self.base + "/fetch-photos")
        self.assertEqual((r["summary"]["failed"], r["summary"]["fetched"]), (1, 1))
        by = {x["entry"]: x for x in r["results"]}
        self.assertEqual(by[a["id"]]["status"], "error")
        self.assertIn("HTTP 429", by[a["id"]]["message"])
        self.assertEqual(t.refused, 4)  # the first request and 3 retries, then the entry gave up
        self.assertEqual(len(self.waits), 3)
        self.assertEqual(self.photos_of(a["id"], r["trip"]), [])
        self.assertEqual(len(self.photos_of(b["id"], r["trip"])), 5)

    def test_throttled_image_downloads_fail_the_entry_cleanly(self):
        # Images are normally skipped one by one on error, but a rate limit
        # that outlasts the retries stops the entry: no partial set is stored.
        self.net(Throttle(quillan_net(), "upload.wikimedia.org", 99))
        e = self.entry("Inubosaki Lighthouse")
        r = self.fetch(e["id"])
        self.assertEqual(r["result"]["status"], "error")
        self.assertEqual(len(self.waits), 3)
        self.assertEqual(self.photos_of(e["id"], r["trip"]), [])
        self.assertEqual(self.images(), [])

    def test_sync_counts_entries_that_succeed_after_a_retry_as_fetched(self):
        a = self.entry("Inubosaki Lighthouse")
        b = self.entry("Inubosaki Lighthouse again", lat=14.0, lng=-38.0)
        self.net(Throttle(quillan_net(), "upload.wikimedia.org", 2))
        r = self.ok("POST", self.base + "/fetch-photos")
        self.assertEqual(r["summary"], {"entries": 2, "fetched": 2, "skipped": 0, "none": 0, "failed": 0,
                                        "source": "wikimedia"})
        self.assertEqual(len(self.photos_of(a["id"], r["trip"])), 5)
        self.assertEqual(len(self.photos_of(b["id"], r["trip"])), 5)

    def test_sync_pauses_between_entries(self):
        self.entry("Inubosaki Lighthouse")
        self.entry("Inubosaki Lighthouse again")
        self.entry("No location", lat=None, lng=None)
        self.net(quillan_net())
        self.assertEqual(SYNC_PAUSE, 2.0)
        with mock.patch.object(server, "SYNC_PAUSE", SYNC_PAUSE), mock.patch.object(server.time, "sleep") as sl:
            self.ok("POST", self.base + "/fetch-photos")
        self.assertEqual([c.args for c in sl.call_args_list], [(2.0,)])  # between the two fetched entries only


class HttpBoundaryTests(unittest.TestCase):
    """The real http_get, with the opener replaced: no connection is made."""

    def opener(self, exc=None):
        seen = []

        class FakeResponse(io.BytesIO):
            headers = {"Content-Type": "application/json"}

        def open_(req, timeout=None):
            seen.append(req)
            if exc:
                raise exc
            return FakeResponse(b"{}")
        p = mock.patch.object(photos._opener, "open", open_)
        p.start()
        self.addCleanup(p.stop)
        return seen

    def http_error(self, code, retry_after=None):
        hdrs = email.message.Message()
        if retry_after is not None:
            hdrs["Retry-After"] = retry_after
        return urllib.error.HTTPError("https://commons.wikimedia.org/", code, "x", hdrs, io.BytesIO(b""))

    def test_user_agent_identifies_the_project_on_every_request(self):
        seen = self.opener()
        photos.http_get("https://commons.wikimedia.org/w/api.php", 100)
        photos.http_get("https://places.googleapis.com/v1/places:searchText", 100,
                        {"X-Goog-Api-Key": "test-key-not-real", "User-Agent": "something-else"}, b"{}")
        for req in seen:
            ua = req.get_header("User-agent")
            self.assertEqual(ua, photos.USER_AGENT)
            self.assertRegex(ua, r"^Wanderlost/\S+ \(self-hosted trip planner(; [^()]+)?\) Python-urllib/")

    def test_user_agent_contact_comes_from_the_environment(self):
        # No contact configured: the comment names the software only.
        self.assertRegex(photos.user_agent(env={}), r"^Wanderlost/\S+ \(self-hosted trip planner\) Python-urllib/\S+$")
        env = {"WANDERLOST_CONTACT": " https://example.com/wanderlost "}
        self.assertRegex(photos.user_agent(env=env),
                         r"^Wanderlost/\S+ \(self-hosted trip planner; https://example\.com/wanderlost\) Python-urllib/")
        self.assertIn("(self-hosted trip planner; exchange rates; ops@example.com)",
                      photos.user_agent("exchange rates", {"WANDERLOST_CONTACT": "ops@example.com"}))
        # Anything that could break out of the header comment or the header is dropped.
        for bad in ("a\r\nX-Evil: 1", "x) evil (", "a;b", "back\\slash", "caf\u00e9", "x" * 201):
            self.assertEqual(photos.contact({"WANDERLOST_CONTACT": bad}), "", bad)
            self.assertRegex(photos.user_agent(env={"WANDERLOST_CONTACT": bad}), r"\(self-hosted trip planner\)")

    def test_429_and_503_become_rate_limited_with_retry_after(self):
        self.opener(self.http_error(429, "12"))
        with self.assertRaises(photos.RateLimited) as cm:
            photos.http_get("https://commons.wikimedia.org/w/api.php", 100)
        self.assertEqual((cm.exception.status, cm.exception.retry_after), (429, 12.0))
        self.opener(self.http_error(503))
        with self.assertRaises(photos.RateLimited) as cm:
            photos.http_get("https://commons.wikimedia.org/w/api.php", 100)
        self.assertEqual((cm.exception.status, cm.exception.retry_after), (503, None))
        self.opener(self.http_error(404, "12"))
        with self.assertRaises(photos.FetchError) as cm:
            photos.http_get("https://commons.wikimedia.org/w/api.php", 100)
        self.assertNotIsInstance(cm.exception, photos.RateLimited)

    def test_parse_retry_after(self):
        self.assertEqual(photos.parse_retry_after("30"), 30.0)
        self.assertIsNone(photos.parse_retry_after(None))
        self.assertIsNone(photos.parse_retry_after("soon"))
        self.assertIsNone(photos.parse_retry_after("-5"))
        when = email.utils.formatdate(1_000_045, usegmt=True)
        self.assertEqual(photos.parse_retry_after(when, now=1_000_000), 45.0)
        self.assertEqual(photos.parse_retry_after(when, now=2_000_000), 0.0)  # already past
        self.assertEqual(photos.retry_delay(0, 900.0), photos.MAX_RETRY_AFTER)


class GoogleSourceTests(PhotoBase):
    def setUp(self):
        super().setUp()
        self.srv.stop()
        self.srv = Server(self.dir, WANDERLOST_GOOGLE_MAPS_KEY="test-key-not-real")

    def test_google_used_when_key_set(self):
        self.assertEqual(self.ok("GET", "/api/config")["photo_source"], "google")
        fake = self.net(FakeNet(google_places=[{
            "id": "abc", "displayName": {"text": "Inubosaki Lighthouse"},
            "googleMapsUri": "https://maps.google.com/?cid=1",
            "photos": [{"name": "places/abc/photos/p%d" % i,
                        "authorAttributions": [{"displayName": "A. Walker"}]} for i in range(12)]
            + [{"name": "../../evil"}]}]))
        e = self.entry("Inubosaki Lighthouse")
        r = self.fetch(e["id"])
        self.assertEqual((r["result"]["fetched"], r["result"]["source"]), (9, "google"))
        ph = self.photos_of(e["id"], r["trip"])
        self.assertEqual(ph[0]["source"], "google")
        self.assertEqual(ph[0]["source_url"], "https://maps.google.com/?cid=1")
        self.assertEqual(ph[0]["caption"], "Inubosaki Lighthouse (photo: A. Walker)")
        self.assertEqual(fake.hosts(), {"places.googleapis.com"})  # Wikimedia not contacted
        self.assertTrue(all("key=" not in u for u in fake.urls))  # the key travels in a header only
        self.assertTrue(all("test-key" not in json.dumps(p) for p in ph))

    def test_google_requests_are_retried_too(self):
        fake = FakeNet(google_places=[{"id": "abc", "displayName": {"text": "Inubosaki Lighthouse"},
                                       "photos": [{"name": "places/abc/photos/p1"}]}])
        t = self.net(Throttle(fake, "places.googleapis.com", 1, retry_after=3.0))
        r = self.fetch(self.entry("Inubosaki Lighthouse")["id"])
        self.assertEqual((r["result"]["status"], r["result"]["fetched"]), ("fetched", 1))
        self.assertEqual((t.refused, self.waits), (2, [3.0, 3.0]))  # the search and the photo

    def test_google_without_results(self):
        self.net(FakeNet(google_places=[]))
        e = self.entry("Inubosaki Lighthouse")
        self.assertEqual(self.fetch(e["id"])["result"]["status"], "none")


class NoKeyTests(PhotoBase):
    def test_google_never_contacted_without_key(self):
        self.assertEqual(self.ok("GET", "/api/config")["photo_source"], "wikimedia")
        fake = self.net(quillan_net())
        self.fetch(self.entry("Inubosaki Lighthouse")["id"])
        self.ok("POST", self.base + "/fetch-photos")
        self.assertNotIn("places.googleapis.com", fake.hosts())


if __name__ == "__main__":
    unittest.main()
