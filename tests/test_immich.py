"""Immich integration tests. No Immich server is ever contacted:
wanderlost.immich.http_get, the module's only network call, is replaced by
FakeImmich, which answers like the documented Immich API from fixtures and
records every request. The URL and key are placeholders, not real values."""

import io
import json
import os
import urllib.error
import urllib.parse
import urllib.request
import unittest
from unittest import mock

from wanderlost import immich, photos, store
from tests.test_app import Base, JPG, PNG, Server

URL = "http://immich.example.local:2283/api"
KEY = "example-immich-key-not-a-secret"
ENV = {"WANDERLOST_IMMICH_URL": URL, "WANDERLOST_IMMICH_API_KEY": KEY}

A1 = "11111111-1111-4111-8111-111111111111"
A2 = "22222222-2222-4222-8222-222222222222"
A3 = "33333333-3333-4333-8333-333333333333"
HEIC = "44444444-4444-4444-8444-444444444444"
VIDEO = "55555555-5555-4555-8555-555555555555"
ALBUM = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"


def asset(aid, local, lat=None, lng=None, kind="IMAGE", mime="image/jpeg", desc=""):
    ex = {"description": desc}
    if lat is not None:
        ex.update(latitude=lat, longitude=lng)
    return {"id": aid, "type": kind, "localDateTime": local, "fileCreatedAt": local,
            "originalFileName": "IMG_%s.jpg" % aid[:4], "originalMimeType": mime, "exifInfo": ex}


ASSETS = {
    A1: asset(A1, "2030-05-10T09:15:00.000Z", 14.01, -38.02, desc="Harbour wall at dawn"),
    A2: asset(A2, "2030-05-10T23:40:00.000Z"),                       # late evening, local clock
    A3: asset(A3, "2030-05-11T00:10:00.000Z", 14.2, -38.1),          # just past midnight: the next day
    HEIC: asset(HEIC, "2030-05-10T12:00:00.000Z", mime="image/heic"),
    VIDEO: asset(VIDEO, "2030-05-10T13:00:00.000Z", kind="VIDEO", mime="video/mp4"),
}
ORIGINALS = {A1: JPG + b"a1", A2: PNG + b"a2", A3: JPG + b"a3", HEIC: b"\x00\x00\x00\x18ftypheic"}
PREVIEWS = {HEIC: JPG + b"heic-preview"}


class FakeImmich:
    def __init__(self, fail=None, key=KEY, rate_limit=0, no_album_search=False):
        self.calls = []          # (method, path, query, body, headers)
        self.fail = fail
        self.key = key
        self.rate_limit = rate_limit
        self.no_album_search = no_album_search

    def json(self, obj):
        return json.dumps(obj).encode(), "application/json"

    def __call__(self, url, limit, headers=None, data=None):
        p = urllib.parse.urlsplit(url)
        assert url.startswith(URL + "/"), url
        path = p.path[len("/api"):]
        query = dict(urllib.parse.parse_qsl(p.query))
        body = json.loads(data) if data else None
        self.calls.append(("POST" if data else "GET", path, query, body, dict(headers or {})))
        if self.fail:
            raise immich.ImmichError(self.fail)
        if self.rate_limit:
            self.rate_limit -= 1
            raise immich.RateLimited(429, 3)
        if (headers or {}).get("x-api-key") != self.key:
            raise immich._http_error(401)
        if path == "/users/me":
            return self.json({"id": "u-1", "name": "Fictional Owner"})
        if path == "/search/metadata":
            if body.get("albumIds"):
                if self.no_album_search:
                    raise immich._http_error(400)
                items = [ASSETS[A1], ASSETS[A3], ASSETS[VIDEO]]
            else:
                items = [a for a in ASSETS.values() if body["takenAfter"] <= a["fileCreatedAt"] <= body["takenBefore"]]
            return self.json({"assets": {"total": len(items), "count": len(items), "items": items, "nextPage": None}})
        if path == "/search/smart":
            items = [ASSETS[A1]] if "harbour" in body["query"].lower() else []
            return self.json({"assets": {"items": items, "nextPage": None}})
        if path == "/albums":
            return self.json([{"id": ALBUM, "albumName": "Quillan 2030", "assetCount": 3, "startDate": "2030-05-10T00:00:00.000Z"},
                              {"id": "not-a-uuid", "albumName": "Broken"}])
        if path == "/albums/" + ALBUM:
            return self.json({"id": ALBUM, "assets": [ASSETS[A1], ASSETS[A3]]})
        parts = path.strip("/").split("/")
        if parts[0] == "assets" and parts[1] in ASSETS:
            aid = parts[1]
            if len(parts) == 2:
                return self.json(ASSETS[aid])
            if parts[2] == "original":
                data = ORIGINALS[aid]
                if len(data) > limit:
                    e = immich.ImmichError("too large")
                    e.too_large = True
                    raise e
                return data, "application/octet-stream"
            if parts[2] == "thumbnail":
                if query.get("size") == "preview":
                    return PREVIEWS.get(aid, JPG), "image/jpeg"
                return b"RIFF....WEBPVP8 thumb", "image/webp"
        raise immich._http_error(404)


class ImmichBase(Base):
    env = ENV

    def setUp(self):
        super().setUp()
        self.srv.stop()
        self.srv = Server(self.dir, **self.env)
        self.waits = []
        for target, name, value in ((immich, "_sleep", self.waits.append), (photos, "_jitter", lambda: 0.5)):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.fake = self.net(FakeImmich())
        self.slug = self.new_trip("Isle of Quillan (fictional)")["slug"]
        self.base = "/api/trips/" + self.slug
        self.day = self.ok("POST", self.base + "/days", {"title": "Day", "date": "2030-05-10"}, 201)["item"]
        self.entry = self.ok("POST", "%s/days/%s/entries" % (self.base, self.day["id"]), {"title": "Harbour"}, 201)["item"]

    def net(self, fake):
        p = mock.patch.object(immich, "http_get", fake)
        p.start()
        self.addCleanup(p.stop)
        return fake

    def add(self, ids, status=200, eid=None):
        return self.ok("POST", "%s/entries/%s/immich-photos" % (self.base, eid or self.entry["id"]), {"asset_ids": ids}, status)

    def photos_now(self):
        for d in self.ok("GET", self.base)["days"]:
            for e in d["entries"]:
                if e["id"] == self.entry["id"]:
                    return e["photos"]

    def stored(self, rel):
        with open(os.path.join(self.dir, "trips", self.slug, rel), "rb") as f:
            return f.read()


class NotConfiguredTests(Base):
    def test_invisible_and_inert_when_unset(self):
        calls = []
        with mock.patch.object(immich, "http_get", lambda *a, **k: calls.append(a)):
            self.assertIs(self.ok("GET", "/api/config")["immich"], False)
            self.assertEqual(self.ok("GET", "/api/immich/status"),
                             {"configured": False, "reachable": False, "authorized": False})
            for path in ("/api/immich/albums", "/api/immich/photos?date=2030-05-10",
                         "/api/immich/assets/%s/thumbnail" % A1):
                self.assertEqual(self.req("GET", path)[0], 404, path)
            slug = self.new_trip()["slug"]
            day = self.ok("POST", "/api/trips/%s/days" % slug, {}, 201)["item"]
            e = self.ok("POST", "/api/trips/%s/days/%s/entries" % (slug, day["id"]), {"title": "x"}, 201)["item"]
            s, d = self.req("POST", "/api/trips/%s/entries/%s/immich-photos" % (slug, e["id"]), {"asset_ids": [A1]})
            self.assertEqual(s, 404)
            self.assertIn("not configured", d["error"])
        self.assertEqual(calls, [])

    def test_only_one_of_the_two_variables_is_not_enough(self):
        self.srv.stop()
        self.srv = Server(self.dir, WANDERLOST_IMMICH_URL=URL)
        self.assertIs(self.ok("GET", "/api/config")["immich"], False)


class StatusTests(ImmichBase):
    def test_status_is_booleans_only_and_never_the_key(self):
        s, body, _ = self.req("GET", "/api/immich/status", raw=True)
        self.assertEqual(s, 200)
        self.assertEqual(json.loads(body), {"configured": True, "reachable": True, "authorized": True})
        self.assertNotIn(KEY.encode(), body)
        self.assertNotIn(b"immich.example.local", body)
        method, path, _, _, headers = self.fake.calls[-1]
        self.assertEqual((method, path), ("GET", "/users/me"))
        self.assertEqual(headers["x-api-key"], KEY)
        cfg = self.req("GET", "/api/config", raw=True)[1]
        self.assertNotIn(KEY.encode(), cfg)
        self.assertIn(b'"immich": true', cfg)

    def test_wrong_key_is_reachable_but_not_authorized(self):
        self.net(FakeImmich(key="some-other-key"))
        self.assertEqual(self.ok("GET", "/api/immich/status"), {"configured": True, "reachable": True, "authorized": False})

    def test_unreachable(self):
        self.net(FakeImmich(fail="could not reach Immich (connection refused)"))
        self.assertEqual(self.ok("GET", "/api/immich/status"), {"configured": True, "reachable": False, "authorized": False})

    def test_errors_never_carry_the_key(self):
        self.net(FakeImmich(key="some-other-key"))
        s, body, _ = self.req("GET", "/api/immich/photos?date=2030-05-10", raw=True)
        self.assertEqual(s, 502)
        self.assertNotIn(KEY.encode(), body)
        self.assertIn(b"API key", body)


class BrowseTests(ImmichBase):
    def test_by_date_uses_the_local_clock_date(self):
        d = self.ok("GET", "/api/immich/photos?date=2030-05-10")
        self.assertEqual(d["mode"], "date")
        # A2 (23:40) is that day; A3 (00:10 next day) is not; the video is left out;
        # the HEIC is listed (it is copied as Immich's JPEG preview).
        self.assertEqual([p["id"] for p in d["photos"]], [A1, A2, HEIC])
        self.assertEqual(d["photos"][0]["lat"], 14.01)
        self.assertNotIn("lat", d["photos"][1])
        _, path, _, body, _ = self.fake.calls[-1]
        self.assertEqual(path, "/search/metadata")
        self.assertEqual(body["type"], "IMAGE")
        self.assertLess(body["takenAfter"], "2030-05-10T00:00")   # widened by the zone span
        self.assertGreater(body["takenBefore"], "2030-05-11T00:00")

    def test_album_and_album_list(self):
        albums = self.ok("GET", "/api/immich/albums")["albums"]
        self.assertEqual(albums, [{"id": ALBUM, "name": "Quillan 2030", "count": 3, "start": "2030-05-10T00:00:00.000Z", "end": None}])
        d = self.ok("GET", "/api/immich/photos?album=" + ALBUM)
        self.assertEqual([p["id"] for p in d["photos"]], [A1, A3])
        self.assertEqual(self.fake.calls[-1][3]["albumIds"], [ALBUM])

    def test_album_on_an_older_server_reads_the_album(self):
        fake = self.net(FakeImmich(no_album_search=True))
        d = self.ok("GET", "/api/immich/photos?album=" + ALBUM)
        self.assertEqual([p["id"] for p in d["photos"]], [A1, A3])
        self.assertEqual([c[1] for c in fake.calls], ["/search/metadata", "/albums/" + ALBUM])

    def test_smart_search(self):
        d = self.ok("GET", "/api/immich/photos?q=" + urllib.parse.quote("harbour at dawn"))
        self.assertEqual([p["id"] for p in d["photos"]], [A1])
        self.assertEqual(self.fake.calls[-1][1], "/search/smart")
        self.assertEqual(self.fake.calls[-1][3]["query"], "harbour at dawn")

    def test_query_validation(self):
        for q in ("", "?date=2030-05-10&q=x", "?date=10/05/2030", "?date=2030-02-30", "?album=../../users", "?q=" + "x" * 301):
            self.assertEqual(self.req("GET", "/api/immich/photos" + q)[0], 400, q)
        n = len(self.fake.calls)
        self.assertEqual(self.req("GET", "/api/immich/assets/not-a-uuid/thumbnail")[0], 400)
        self.assertEqual(self.req("GET", "/api/immich/assets/..%2Fusers/thumbnail")[0], 404)
        self.assertEqual(len(self.fake.calls), n)  # neither reached Immich
        self.assertEqual(self.req("POST", "/api/immich/albums", {})[0], 405)

    def test_thumbnail_is_proxied(self):
        s, body, r = self.req("GET", "/api/immich/assets/%s/thumbnail" % A1, raw=True)
        self.assertEqual(s, 200)
        self.assertEqual(r.getheader("Content-Type"), "image/webp")
        self.assertTrue(body.startswith(b"RIFF"))
        self.assertEqual(self.fake.calls[-1][2], {"size": "thumbnail"})

    def test_rate_limits_are_retried_with_backoff(self):
        self.net(FakeImmich(rate_limit=2))
        self.assertEqual(len(self.ok("GET", "/api/immich/photos?date=2030-05-10")["photos"]), 3)
        self.assertEqual(self.waits, [3.0, 3.0])  # Retry-After honoured

    def test_rate_limited_too_long_is_an_error(self):
        self.net(FakeImmich(rate_limit=10))
        self.assertEqual(self.req("GET", "/api/immich/photos?date=2030-05-10")[0], 502)
        self.assertEqual(len(self.waits), photos.RETRIES)


class CopyTests(ImmichBase):
    def test_copies_files_with_provenance_and_gps(self):
        d = self.add([A1, A2])
        self.assertEqual(d["result"], {"entry": self.entry["id"], "added": 2, "skipped": [], "failed": []})
        p1, p2 = self.photos_now()
        self.assertEqual((p1["source"], p1["source_id"], p1["lat"], p1["lng"]), ("immich", A1, 14.01, -38.02))
        self.assertEqual(p1["caption"], "Harbour wall at dawn")
        self.assertEqual((p2["source"], p2["source_id"]), ("immich", A2))
        self.assertNotIn("lat", p2)
        self.assertTrue(p1["file"].startswith("images/") and p1["file"].endswith(".jpg"))
        self.assertTrue(p2["file"].endswith(".png"))
        self.assertEqual(self.stored(p1["file"]), ORIGINALS[A1])   # a real copy, not a link
        self.assertNotIn("http", json.dumps(self.photos_now()))
        # The files survive a restart and are served like uploads.
        self.restart()
        self.assertEqual(self.req("GET", "/files/%s/%s" % (self.slug, p1["file"]), raw=True)[0], 200)

    def test_heic_original_falls_back_to_the_jpeg_preview(self):
        d = self.add([HEIC])
        self.assertEqual(d["result"]["added"], 1)
        self.assertEqual(self.stored(self.photos_now()[0]["file"]), PREVIEWS[HEIC])
        paths = [c[1] for c in self.fake.calls]
        self.assertNotIn("/assets/%s/original" % HEIC, paths)  # its type was known: not downloaded for nothing

    def test_video_is_refused_and_entry_unchanged(self):
        d = self.add([VIDEO])
        self.assertEqual(d["result"]["added"], 0)
        self.assertIn("not a photo", d["result"]["failed"][0]["message"])
        self.assertEqual(self.photos_now(), [])

    def test_failure_leaves_no_files(self):
        self.net(FakeImmich(fail="could not reach Immich (connection refused)"))
        d = self.add([A1, A2])
        self.assertEqual(d["result"]["added"], 0)
        self.assertEqual(len(d["result"]["failed"]), 2)
        self.assertEqual(os.listdir(os.path.join(self.dir, "trips", self.slug, "images")), [])

    def test_cap_respected(self):
        for i in range(photos.MAX_PHOTOS - 1):
            self.upload_photo("own-%d.jpg" % i)
        d = self.add([A1, A2])
        self.assertEqual(d["result"]["added"], 1)
        self.assertEqual(d["result"]["skipped"], [{"id": A2, "reason": "the entry has its %d photos" % photos.MAX_PHOTOS}])
        self.assertEqual(len(self.photos_now()), photos.MAX_PHOTOS)
        s, e = self.req("POST", "%s/entries/%s/immich-photos" % (self.base, self.entry["id"]), {"asset_ids": [A3]})
        self.assertEqual(s, 409)
        self.assertEqual(len(self.photos_now()), photos.MAX_PHOTOS)
        self.assertEqual(len(os.listdir(os.path.join(self.dir, "trips", self.slug, "images"))), photos.MAX_PHOTOS)

    def upload_photo(self, name, data=JPG):
        return self.upload(self.slug, "photo", self.entry["id"], name, data)["item"]

    def test_uploads_are_kept_and_never_overwritten(self):
        own = self.upload_photo("own.jpg", JPG + b"mine")
        self.add([A1])
        ph = self.photos_now()
        self.assertEqual([p["id"] for p in ph][0], own["id"])
        self.assertEqual(self.stored(own["file"]), JPG + b"mine")
        # Force a file-name clash: the copy must pick another name, not replace the upload.
        prefix = own["file"].split("/")[1].split("-")[0]
        names = iter([prefix, "deadbeef"])
        with mock.patch.object(store.secrets, "token_hex", lambda n=4: next(names, "cafef00d")):
            orig_save = store.Store.save_file

            def save(self_, slug, folder, name, data):
                return orig_save(self_, slug, folder, "own.jpg", data)  # same stem as the upload
            with mock.patch.object(store.Store, "save_file", save):
                self.add([A2])
        self.assertEqual(self.stored(own["file"]), JPG + b"mine")
        files = [p["file"] for p in self.photos_now()]
        self.assertEqual(len(set(files)), 3)

    def test_refetch_keeps_immich_photos(self):
        from tests.test_photos import FakeNet, jpg
        self.ok("PATCH", "%s/items/%s" % (self.base, self.entry["id"]), {"lat": 14.0, "lng": -38.0})
        self.add([A1])
        fake = FakeNet(article="Harbour", lead="Harbour.jpg", files={"File:Harbour.jpg": (jpg("w"), "image/jpeg")})
        with mock.patch.object(photos, "http_get", fake):
            self.ok("POST", "%s/entries/%s/fetch-photos" % (self.base, self.entry["id"]))
            self.ok("POST", "%s/entries/%s/fetch-photos" % (self.base, self.entry["id"]))
        srcs = [p.get("source") for p in self.photos_now()]
        self.assertEqual(srcs.count("immich"), 1)
        self.assertEqual(srcs.count("wikimedia"), 1)

    def test_duplicates_and_validation(self):
        self.add([A1])
        d = self.add([A1])
        self.assertEqual(d["result"]["skipped"], [{"id": A1, "reason": "already on this entry"}])
        self.assertEqual(len(self.photos_now()), 1)
        for body in ({}, {"asset_ids": []}, {"asset_ids": "x"}, {"asset_ids": ["../../x"]},
                     {"asset_ids": [A1] * (photos.MAX_PHOTOS + 1)}):
            s, _ = self.req("POST", "%s/entries/%s/immich-photos" % (self.base, self.entry["id"]), body)
            self.assertEqual(s, 400, body)
        s, _ = self.req("POST", "%s/entries/%s/immich-photos" % (self.base, self.day["id"]), {"asset_ids": [A2]})
        self.assertEqual(s, 400)
        # Write rules as usual: no X-Wanderlost header, no write.
        s, _ = self.req("POST", "%s/entries/%s/immich-photos" % (self.base, self.entry["id"]),
                        {"asset_ids": [A2]}, {"X-Wanderlost": ""})
        self.assertEqual(s, 403)

    def test_replacing_an_immich_photo_makes_it_the_users(self):
        self.add([A1])
        p = self.photos_now()[0]
        self.upload(self.slug, "replace", p["id"], "mine.jpg", JPG + b"mine")
        q = self.photos_now()[0]
        for k in ("source", "source_id", "lat", "lng"):
            self.assertNotIn(k, q)


class ClientTests(unittest.TestCase):
    """The network discipline of the one URL allowed to be private."""

    def test_base_normalisation(self):
        self.assertEqual(immich.normalise_base("http://immich.example.local:2283"), "http://immich.example.local:2283/api")
        self.assertEqual(immich.normalise_base("http://immich.example.local:2283/api/"), "http://immich.example.local:2283/api")
        for bad in ("", "ftp://immich.example.local/api", "immich.example.local:2283", "http://u:p@immich.example.local/api",
                    "http://immich.example.local/api?x=1"):
            self.assertEqual(immich.normalise_base(bad), "", bad)
        self.assertFalse(immich.Client("ftp://x/api", KEY).configured)

    def test_requests_stay_inside_the_configured_base(self):
        c = immich.Client(URL, KEY)
        self.assertTrue(c.inside(URL + "/assets/x"))
        for out in ("http://immich.example.local:2284/api/x", "https://immich.example.local:2283/api/x",
                    "http://other.example.local:2283/api/x", "http://immich.example.local:2283/apix",
                    "http://immich.example.local:2283/other"):
            self.assertFalse(c.inside(out), out)
        with self.assertRaises(immich.ImmichError):
            c.request("/../other", 10)  # never reaches http_get either way

    def test_ids_are_validated_before_use(self):
        c = immich.Client(URL, KEY)
        with mock.patch.object(immich, "http_get", lambda *a, **k: self.fail("network used")):
            for bad in ("../users/me", A1 + "/../x", "", None):
                with self.assertRaises(immich.ImmichError):
                    c.fetch_thumbnail(bad)
                with self.assertRaises(immich.ImmichError):
                    c.album_assets(bad)

    def test_redirects_and_proxies_are_not_used(self):
        handlers = [type(h) for h in immich._opener.handlers]
        self.assertIn(immich._NoRedirects, handlers)
        # An empty ProxyHandler replaces the default one that reads *_proxy from the environment.
        self.assertFalse([h for h in immich._opener.handlers if isinstance(h, urllib.request.ProxyHandler) and h.proxies])
        with mock.patch.dict(os.environ, {"http_proxy": "http://proxy.example:3128"}):
            self.assertFalse(any(isinstance(h, urllib.request.ProxyHandler) and h.proxies
                                 for h in urllib.request.build_opener(urllib.request.ProxyHandler({})).handlers))
        with self.assertRaises(urllib.error.HTTPError):
            immich._NoRedirects().redirect_request(urllib.request.Request(URL + "/x"), io.BytesIO(), 302, "Found", {},
                                                   "http://elsewhere.example/")

    def test_other_fetches_keep_public_https_only(self):
        with self.assertRaises(photos.FetchError):
            photos.http_get("http://immich.example.local:2283/api/users/me", 10)
        with self.assertRaises(photos.FetchError):
            photos.download_image("https://immich.example.local/x.jpg", "wikimedia")

    def test_http_errors_map_without_the_key(self):
        class Resp(io.BytesIO):
            headers = {"Content-Type": "application/json", "Content-Length": "2"}

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        seen = {}

        def opener(req, timeout):
            seen["headers"] = dict(req.header_items())
            seen["url"] = req.full_url
            return Resp(b"{}")
        with mock.patch.object(immich._opener, "open", opener):
            body, ctype = immich.http_get(URL + "/users/me", 100, {"x-api-key": KEY})
        self.assertEqual((body, ctype), (b"{}", "application/json"))
        self.assertEqual(seen["headers"].get("X-api-key"), KEY)

        def refuse(req, timeout):
            raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, None)
        with mock.patch.object(immich._opener, "open", refuse):
            with self.assertRaises(immich.ImmichError) as cm:
                immich.http_get(URL + "/users/me", 100, {"x-api-key": KEY})
        self.assertNotIn(KEY, str(cm.exception))
        self.assertEqual(cm.exception.http_status, 401)


if __name__ == "__main__":
    unittest.main()
