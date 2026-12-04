"""Place search, reverse lookup, duplicate detection and the Wikipedia
description fetch. The network is never touched: wanderlost.photos.http_get,
the single network call that places.py also goes through, is replaced by
PlacesNet, which answers from fixtures and records every request. Only
fictional places are used (the sample's invented Isle of Quillan)."""

import json
import os
import re
import tempfile
import urllib.parse
import unittest
from unittest import mock

from wanderlost import photos, places
from tests.test_app import Base, Server

KEY = "test-google-key-not-real-0123"
STATIC_JS = os.path.join(os.path.dirname(places.__file__), "static", "js")

OSM_LIGHT = {
    "place_id": 101, "osm_type": "node", "osm_id": 424242, "lat": "14.06", "lon": "-37.95",
    "category": "man_made", "type": "lighthouse", "name": "Quillan Light",
    "display_name": "Quillan Light, Lantern Point, Harbourtown, Isle of Quillan",
    "address": {"man_made": "Quillan Light", "town": "Harbourtown", "country": "Isle of Quillan",
                "country_code": "xq"},
    "extratags": {"wikipedia": "en:Quillan Light"},
}
OSM_INN = {
    "place_id": 102, "osm_type": "way", "osm_id": 77, "lat": "14.0001", "lon": "-38.0001",
    "name": "", "display_name": "Gullwing Inn, 1 Quay Lane, Harbourtown, Isle of Quillan",
    "address": {"village": "Harbourtown", "country_code": "XQ"}, "extratags": {},
}
GOOGLE_LIGHT = {"id": "ChIJfictional-Light_01", "displayName": {"text": "Quillan Light"},
                "formattedAddress": "Lantern Point, Harbourtown, Isle of Quillan",
                "location": {"latitude": 14.06, "longitude": -37.95}}
GOOGLE_DETAILS = {"id": "ChIJfictional-Light_01", "formattedAddress": "Lantern Point, Harbourtown, Isle of Quillan",
                  "location": {"latitude": 14.06, "longitude": -37.95},
                  "addressComponents": [
                      {"longText": "Harbourtown", "shortText": "Harbourtown", "types": ["locality", "political"]},
                      {"longText": "Isle of Quillan", "shortText": "XQ", "types": ["country", "political"]}]}
GEOCODE = {"status": "OK", "results": [{
    "place_id": "ChIJfictional-Quay_02", "formatted_address": "1 Quay Lane, Harbourtown, Isle of Quillan",
    "geometry": {"location": {"lat": 14.0, "lng": -38.0}},
    "address_components": [{"long_name": "Harbourtown", "short_name": "Harbourtown", "types": ["locality"]},
                           {"long_name": "Isle of Quillan", "short_name": "XQ", "types": ["country"]}]}]}
EXTRACT = ("Quillan Light is a fictional lighthouse on Lantern Point. It was invented for tests.\n\n"
           "It has never existed.")


class PlacesNet:
    """Fixture answers for Nominatim, Google Places / Geocoding and Wikipedia."""

    def __init__(self, osm=None, google=None, fail=None, status=None):
        self.osm = osm if osm is not None else [OSM_LIGHT, OSM_INN]
        self.google = google if google is not None else [GOOGLE_LIGHT]
        self.geocode = GEOCODE
        self.reverse = dict(OSM_INN)
        self.fail = fail            # an exception to raise on every request
        self.status = list(status or [])  # statuses to answer before succeeding (429 -> RateLimited)
        self.wiki_pages = None      # override the extract answer
        self.calls = []             # (url, headers, data)

    def __call__(self, url, limit, headers=None, data=None):
        self.calls.append((url, dict(headers or {}), data))
        if self.fail:
            raise self.fail
        if self.status:
            code = self.status.pop(0)
            raise photos.RateLimited(code)
        p = urllib.parse.urlsplit(url)
        q = dict(urllib.parse.parse_qsl(p.query))
        if p.hostname == "nominatim.openstreetmap.org":
            if p.path == "/search":
                return self.json(self.osm)
            if p.path == "/lookup":
                return self.json([r for r in self.osm if "%s%s" % (r["osm_type"][0].upper(), r["osm_id"]) == q["osm_ids"]])
            if p.path == "/reverse":
                return self.json(self.reverse)
        if p.hostname == "places.googleapis.com":
            assert headers.get("X-Goog-Api-Key") == KEY
            if p.path.endswith(":searchText"):
                return self.json({"places": self.google})
            return self.json(GOOGLE_DETAILS)
        if p.hostname == "maps.googleapis.com":
            assert q.get("key") == KEY
            return self.json(self.geocode)
        if p.hostname and p.hostname.endswith(".wikipedia.org"):
            if q.get("generator") == "geosearch":
                return self.json({"query": {"pages": [
                    {"pageid": 7, "index": 1, "title": "Quillan Light", "coordinates": [{"lat": 14.06, "lon": -37.95}]},
                    {"pageid": 8, "index": 2, "title": "Somewhere Far (fictional)", "coordinates": [{"lat": 14.3, "lon": -38.3}]}]}})
            if "extracts" in q.get("prop", ""):
                if self.wiki_pages is not None:
                    return self.json({"query": {"pages": self.wiki_pages}})
                title = q.get("titles") or "Quillan Light"
                return self.json({"query": {"pages": [{
                    "pageid": 7, "title": title, "extract": EXTRACT,
                    "fullurl": "https://%s/wiki/%s" % (p.hostname, urllib.parse.quote(title.replace(" ", "_")))}]}})
        raise AssertionError("unexpected URL in test: " + url)

    @staticmethod
    def json(obj):
        return json.dumps(obj).encode(), "application/json"

    def hosts(self):
        return {urllib.parse.urlsplit(u).hostname for u, _, _ in self.calls}

    def urls(self, host):
        return [u for u, _, _ in self.calls if urllib.parse.urlsplit(u).hostname == host]


class PlacesBase(Base):
    env = {}

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="wanderlost-test-")
        self.srv = Server(self.dir, **self.env)
        places.clear_cache()
        self.waits, self.backoffs = [], []
        self.now = [1000.0]
        patches = [mock.patch.object(places, "_sleep", self.waits.append),
                   mock.patch.object(places, "_clock", lambda: self.now[0]),
                   mock.patch.object(places, "_last_request", [float("-inf")]),
                   mock.patch.object(photos, "_sleep", self.backoffs.append)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.net(PlacesNet())

    def net(self, fake):
        self.fake = fake
        p = mock.patch.object(photos, "http_get", fake)
        p.start()
        self.addCleanup(p.stop)
        return fake

    def search(self, status=200, **q):
        return self.ok("GET", "/api/places/search?" + urllib.parse.urlencode(q), status=status)


class OsmProviderTests(PlacesBase):
    def test_osm_is_the_default_and_google_is_never_contacted(self):
        self.assertEqual(self.ok("GET", "/api/config")["place_source"], "osm")
        d = self.search(q="Quillan Light")
        self.assertEqual(d["provider"], "osm")
        self.assertEqual(self.fake.hosts(), {"nominatim.openstreetmap.org"})
        url, headers, _ = self.fake.calls[0]
        self.assertNotIn("key", urllib.parse.parse_qs(urllib.parse.urlsplit(url).query))

    def test_search_results_are_parsed(self):
        d = self.search(q="Quillan Light", lat="14.0", lng="-38.0")
        light, inn = d["results"]
        self.assertEqual(light["id"], "osm:N424242")
        self.assertEqual(light["name"], "Quillan Light")
        self.assertEqual(light["address"], OSM_LIGHT["display_name"])
        self.assertEqual(light["locality"], "Harbourtown")
        self.assertEqual(light["country_code"], "XQ")
        self.assertEqual((light["lat"], light["lng"]), (14.06, -37.95))
        self.assertEqual(light["wikipedia"], "en:Quillan Light")
        self.assertTrue(light["complete"])
        self.assertTrue(8400 < light["distance_m"] < 8800, light["distance_m"])  # 6.7 km N, 5.4 km E
        # No name: the first part of the display name; a village counts as the locality.
        self.assertEqual(inn["id"], "osm:W77")
        self.assertEqual(inn["name"], "Gullwing Inn")
        self.assertEqual(inn["locality"], "Harbourtown")
        self.assertEqual(inn["wikipedia"], "")
        self.assertLess(inn["distance_m"], 20)

    def test_search_parameters_bias_and_nearby(self):
        self.search(q="lighthouse", lat="14.0", lng="-38.0", lang="pt-PT")
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(self.fake.calls[-1][0]).query))
        self.assertEqual((q["q"], q["format"], q["bounded"], q["accept-language"]), ("lighthouse", "jsonv2", "0", "pt-PT"))
        self.assertIn("viewbox", q)
        self.search(q="lighthouse", lat="14.0", lng="-38.0", nearby="1")
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(self.fake.calls[-1][0]).query))
        self.assertEqual(q["bounded"], "1")
        w, n, e, s = map(float, q["viewbox"].split(","))
        self.assertTrue(s < 14.0 < n and w < -38.0 < e and n - s < 0.4)
        self.search(q="lighthouse")                       # no point: no viewbox, no distance
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(self.fake.calls[-1][0]).query))
        self.assertNotIn("viewbox", q)
        self.search(q="x", lang="bad lang!")              # an unusable language is dropped
        self.assertNotIn("accept-language", self.fake.calls[-1][0])

    def test_reverse_and_details(self):
        d = self.ok("GET", "/api/places/reverse?lat=14.0001&lng=-38.0001")
        self.assertEqual(d["result"]["name"], "Gullwing Inn")
        self.assertEqual(d["result"]["address"], OSM_INN["display_name"])
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(self.fake.calls[-1][0]).query))
        self.assertEqual((q["lat"], q["lon"]), ("14.000100", "-38.000100"))
        self.fake.reverse = {"error": "Unable to geocode"}
        self.assertIsNone(self.ok("GET", "/api/places/reverse?lat=14.5&lng=-38.5")["result"])
        d = self.ok("GET", "/api/places/details?id=osm:N424242")
        self.assertEqual(d["result"]["name"], "Quillan Light")
        self.assertIn("osm_ids=N424242", self.fake.calls[-1][0])

    def test_validation(self):
        self.assertEqual(self.req("GET", "/api/places/search?q=")[0], 400)
        self.assertEqual(self.req("GET", "/api/places/search?q=%20%20")[0], 400)
        self.assertEqual(self.req("GET", "/api/places/search?q=" + "x" * 201)[0], 400)
        self.assertEqual(self.req("GET", "/api/places/search?q=a&lat=14")[0], 400)
        self.assertEqual(self.req("GET", "/api/places/search?q=a&lat=91&lng=0")[0], 400)
        self.assertEqual(self.req("GET", "/api/places/search?q=a&lat=x&lng=0")[0], 400)
        self.assertEqual(self.req("GET", "/api/places/search?q=a&nearby=1")[0], 400)
        self.assertEqual(self.req("GET", "/api/places/reverse")[0], 400)
        self.assertEqual(self.req("GET", "/api/places/reverse?lat=0&lng=200")[0], 400)
        self.assertEqual(self.req("GET", "/api/places/details?id=../../etc")[0], 400)
        self.assertEqual(self.req("GET", "/api/places/details?id=google:ChIJabc")[0], 400)  # no key here
        self.assertEqual(self.req("POST", "/api/places/search?q=a", {})[0], 405)
        self.assertEqual(self.req("GET", "/api/places/nope")[0], 404)
        self.assertEqual(self.fake.calls, [])

    def test_nominatim_is_paced_to_one_request_per_second_and_cached(self):
        self.search(q="first")
        self.assertEqual(self.waits, [])
        self.now[0] += 0.25
        self.search(q="second")
        self.assertEqual(len(self.waits), 1)
        self.assertAlmostEqual(self.waits[0], 0.75)
        self.now[0] += 5
        self.search(q="third")
        self.assertEqual(len(self.waits), 1)     # a second has passed: no wait
        n = len(self.fake.calls)
        self.search(q="first")                    # repeated within CACHE_TTL: not sent again
        self.assertEqual(len(self.fake.calls), n)
        self.now[0] += places.CACHE_TTL + 1
        self.search(q="first")
        self.assertEqual(len(self.fake.calls), n + 1)

    def test_rate_limits_back_off_then_fail_cleanly(self):
        self.net(PlacesNet(status=[429]))
        self.assertEqual(len(self.search(q="harbour")["results"]), 2)
        self.assertEqual(len(self.backoffs), 1)
        self.net(PlacesNet(status=[503] * 4))
        s, d = self.req("GET", "/api/places/search?q=other")
        self.assertEqual(s, 502)
        self.assertIn("place search service", d["error"])
        self.assertNotIn("photo", d["error"])
        self.net(PlacesNet(fail=photos.FetchError("could not reach the photo source (timed out)")))
        s, d = self.req("GET", "/api/places/search?q=third")
        self.assertEqual((s, d["error"]), (502, "could not reach the place search service (timed out)"))

    def test_unexpected_answers_are_502_not_crashes(self):
        self.net(PlacesNet(osm={"not": "a list"}))
        self.assertEqual(self.req("GET", "/api/places/search?q=a")[0], 502)
        self.net(PlacesNet(osm=[{"lat": "nope"}, "junk", OSM_LIGHT]))
        self.assertEqual([r["name"] for r in self.search(q="b")["results"]], ["Quillan Light"])


class GoogleProviderTests(PlacesBase):
    env = {"WANDERLOST_GOOGLE_MAPS_KEY": KEY}

    def assertNoKey(self, obj):
        self.assertNotIn(KEY, json.dumps(obj))

    def test_google_only_when_key_set_and_key_never_returned(self):
        cfg = self.ok("GET", "/api/config")
        self.assertEqual(cfg["place_source"], "google")
        self.assertNoKey(cfg)
        d = self.search(q="Quillan Light", lat="14.0", lng="-38.0")
        self.assertEqual(d["provider"], "google")
        self.assertNoKey(d)
        self.assertNoKey(self.ok("GET", "/api/places/details?id=google:ChIJfictional-Light_01"))
        self.assertNoKey(self.ok("GET", "/api/places/reverse?lat=14&lng=-38"))
        self.assertNoKey(self.ok("GET", "/api/settings"))
        self.assertEqual(self.fake.hosts(), {"places.googleapis.com", "maps.googleapis.com"})

    def test_text_search_then_details(self):
        d = self.search(q="Quillan Light", lat="14.0", lng="-38.0")
        (r,) = d["results"]
        self.assertEqual((r["id"], r["name"], r["complete"]), ("google:ChIJfictional-Light_01", "Quillan Light", False))
        self.assertEqual((r["lat"], r["lng"]), (14.06, -37.95))
        self.assertIn("distance_m", r)
        url, headers, body = self.fake.calls[-1]
        self.assertEqual(url, places.GOOGLE_TEXT_SEARCH)
        self.assertEqual(headers["X-Goog-FieldMask"], "places.id,places.displayName,places.formattedAddress,places.location")
        sent = json.loads(body)
        self.assertEqual(sent["textQuery"], "Quillan Light")
        self.assertEqual(sent["locationBias"]["circle"]["center"], {"latitude": 14.0, "longitude": -38.0})
        self.search(q="Quillan Light", lat="14.0", lng="-38.0", nearby="1")
        self.assertIn("locationRestriction", json.loads(self.fake.calls[-1][2]))
        d = self.ok("GET", "/api/places/details?id=" + r["id"])["result"]
        self.assertEqual((d["locality"], d["country_code"], d["complete"]), ("Harbourtown", "XQ", True))
        url, headers, _ = self.fake.calls[-1]
        self.assertEqual(url, "https://places.googleapis.com/v1/places/ChIJfictional-Light_01")
        self.assertEqual(headers["X-Goog-FieldMask"], "id,formattedAddress,location,addressComponents")

    def test_google_answers_are_not_cached(self):
        self.search(q="Quillan Light")
        self.search(q="Quillan Light")
        self.assertEqual(len(self.fake.calls), 2)

    def test_reverse_geocoding(self):
        r = self.ok("GET", "/api/places/reverse?lat=14&lng=-38")["result"]
        self.assertEqual((r["address"], r["locality"], r["country_code"]),
                         ("1 Quay Lane, Harbourtown, Isle of Quillan", "Harbourtown", "XQ"))
        url = self.fake.calls[-1][0]
        self.assertTrue(url.startswith(places.GOOGLE_GEOCODE + "?"))
        self.fake.geocode = {"status": "ZERO_RESULTS", "results": []}
        self.assertIsNone(self.ok("GET", "/api/places/reverse?lat=14&lng=-38")["result"])
        self.fake.geocode = {"status": "REQUEST_DENIED", "error_message": "The provided API key is invalid."}
        s, d = self.req("GET", "/api/places/reverse?lat=14&lng=-38")
        self.assertEqual((s, d["error"]), (502, "Google Geocoding answered REQUEST_DENIED"))

    def test_key_is_scrubbed_from_error_messages(self):
        self.net(PlacesNet(fail=photos.FetchError("could not reach the photo source (bad url ...key=%s)" % KEY)))
        s, d = self.req("GET", "/api/places/reverse?lat=14&lng=-38")
        self.assertEqual(s, 502)
        self.assertNoKey(d)

    def test_osm_ids_still_resolve_with_a_key(self):
        self.ok("GET", "/api/places/details?id=osm:N424242")
        self.assertEqual(self.fake.hosts(), {"nominatim.openstreetmap.org"})


class PasswordGateTests(PlacesBase):
    env = {"WANDERLOST_PASSWORD": "example-password-not-real"}

    def test_place_routes_need_sign_in(self):
        for path in ("/api/places/search?q=a", "/api/places/reverse?lat=1&lng=1", "/api/places/details?id=osm:N1"):
            self.assertEqual(self.req("GET", path)[0], 401, path)
        self.assertEqual(self.fake.calls, [])


class DuplicateTests(unittest.TestCase):
    def e(self, eid, title, lat=14.0, lng=-38.0, **kw):
        return dict(id=eid, title=title, lat=lat, lng=lng, **kw)

    def test_same_or_near_identical_name(self):
        new = self.e("n", "The Old Signal Tower", 14.2, -38.2)
        others = [self.e("a", "Old Signal Tower", 14.0, -38.0),      # far, same name once normalised
                  self.e("b", "Old Signal Towr", 14.1, -38.1),       # far, one typo (8+ chars)
                  self.e("c", "Brindle Cove picnic", 14.3, -38.3)]   # far, unrelated
        found = places.find_duplicates(new, others)
        self.assertEqual([(f["id"], f["reason"]) for f in found], [("a", "name"), ("b", "name")])

    def test_names_compare_title_and_place_name_without_accents(self):
        new = self.e("n", "Lunch", 14.2, -38.2, place_name="Café Mossgate")
        other = self.e("a", "Cafe Mossgate", 14.0, -38.0)
        self.assertEqual(places.find_duplicates(new, [other])[0]["reason"], "name")

    def test_short_names_need_an_exact_match(self):
        self.assertTrue(places.similar_names("Pier", "pier!"))
        self.assertFalse(places.similar_names("Pier", "Pies"))
        self.assertFalse(places.similar_names("Harbour walk", "Harbour wall stroll"))

    def test_distance_under_100_m(self):
        new = self.e("n", "Lunch spot", 14.0, -38.0)
        near = self.e("a", "Mossgate Market", 14.0006, -38.0)   # about 67 m north
        far = self.e("b", "Harbour wall", 14.0012, -38.0)       # about 133 m north
        found = places.find_duplicates(new, [near, far])
        self.assertEqual([(f["id"], f["reason"]) for f in found], [("a", "distance")])
        self.assertTrue(60 < found[0]["distance_m"] < 75)
        both = places.find_duplicates(self.e("n", "Mossgate Market", 14.0, -38.0), [near])
        self.assertEqual(both[0]["reason"], "both")

    def test_unpinned_and_self_are_ignored(self):
        new = self.e("n", "Mossgate Market")
        self.assertEqual(places.find_duplicates(new, [self.e("n", "Mossgate Market"),
                                                      self.e("a", "Mossgate Market", None, None)]), [])
        self.assertEqual(places.find_duplicates(self.e("n", "X", None, None), [self.e("a", "X")]), [])

    CASES = [
        ({"id": "n", "title": "The Old Signal Tower", "lat": 14.2, "lng": -38.2},
         [{"id": "a", "title": "Old Signal Tower", "lat": 14.0, "lng": -38.0},
          {"id": "b", "title": "Old Signal Towr", "lat": 14.1, "lng": -38.1},
          {"id": "c", "title": "Brindle Cove picnic", "lat": 14.3, "lng": -38.3}]),
        ({"id": "n", "title": "Lunch", "place_name": "Café Mossgate", "lat": 14.2, "lng": -38.2},
         [{"id": "a", "title": "Cafe Mossgate", "lat": 14.0, "lng": -38.0}]),
        ({"id": "n", "title": "Lunch spot", "lat": 14.0, "lng": -38.0},
         [{"id": "a", "title": "Mossgate Market", "lat": 14.0006, "lng": -38.0},
          {"id": "b", "title": "Harbour wall", "lat": 14.0012, "lng": -38.0},
          {"id": "n", "title": "Lunch spot", "lat": 14.0, "lng": -38.0},
          {"id": "d", "title": "Lunch spot", "lat": None, "lng": None}]),
        ({"id": "n", "title": "Pier", "lat": 14.0, "lng": -38.0}, [{"id": "a", "title": "Pies", "lat": 14.5, "lng": -38.5}]),
    ]

    def test_js_mirror_gives_the_same_answers(self):
        """Run static/js/places.js's findDuplicates() in gjs (SpiderMonkey),
        when it is installed, and compare with the Python reference."""
        import shutil
        import subprocess
        gjs = shutil.which("gjs")
        if not gjs:
            self.skipTest("gjs is not installed; the JS mirror is checked by its constants only")
        tmp = tempfile.mkdtemp(prefix="wanderlost-js-")
        self.addCleanup(shutil.rmtree, tmp, True)
        script = os.path.join(tmp, "check.js")
        with open(script, "w", encoding="utf-8") as f:
            f.write("import { findDuplicates } from %s;\nconst cases = %s;\n"
                    "print(JSON.stringify(cases.map(([e, others]) => findDuplicates(e, others))));\n"
                    % (json.dumps("file://" + os.path.join(STATIC_JS, "places.js")), json.dumps(self.CASES)))
        out = subprocess.run([gjs, "-m", script], capture_output=True, text=True, timeout=60, cwd=tmp)
        self.assertEqual(out.returncode, 0, out.stderr)
        got = json.loads(out.stdout.strip().splitlines()[-1])
        want = [places.find_duplicates(e, others) for e, others in self.CASES]
        self.assertEqual(got, want)
        self.assertTrue(all(want[:3]) and not want[3])

    def test_js_mirror_uses_the_same_thresholds(self):
        with open(os.path.join(STATIC_JS, "places.js"), encoding="utf-8") as f:
            js = f.read()
        self.assertRegex(js, r"DUPLICATE_RADIUS_M = %d;" % places.DUPLICATE_RADIUS_M)
        self.assertRegex(js, r"NAME_EDIT_SLACK = %d;" % places.NAME_EDIT_SLACK)
        self.assertRegex(js, r"FUZZY_MIN_LEN = 8;")
        with open(places.__file__, encoding="utf-8") as f:
            self.assertIn("min(len(a), len(b)) >= 8", f.read())


class DescriptionTests(PlacesBase):
    def entry(self, **fields):
        trip = self.new_trip()
        slug = trip["slug"]
        day = self.ok("POST", "/api/trips/%s/days" % slug, {"date": "2027-05-10"}, 201)["item"]
        e = self.ok("POST", "/api/trips/%s/days/%s/entries" % (slug, day["id"]), fields, 201)["item"]
        return slug, e

    def fetch(self, slug, eid, body=None, status=200):
        return self.ok("POST", "/api/trips/%s/entries/%s/fetch-description" % (slug, eid), body or {}, status)

    def stored(self, slug, eid):
        return [e for d in self.disk(slug)["days"] for e in d["entries"] if e["id"] == eid][0]

    def test_fetch_by_coordinates_fills_description_not_notes(self):
        slug, e = self.entry(title="Quillan Light", lat=14.06, lng=-37.95, notes="My own words.")
        d = self.fetch(slug, e["id"])
        self.assertEqual(d["result"]["status"], "fetched")
        self.assertEqual(d["result"]["title"], "Quillan Light")
        s = self.stored(slug, e["id"])
        self.assertEqual(s["description"], EXTRACT)
        self.assertEqual(s["description_source"], "https://en.wikipedia.org/wiki/Quillan_Light")
        self.assertEqual(s["notes"], "My own words.")
        self.assertEqual(self.fake.hosts(), {"en.wikipedia.org"})
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(self.fake.calls[-1][0]).query))
        self.assertEqual((q["pageids"], q["exintro"], q["explaintext"]), ("7", "1", "1"))

    def test_fetch_by_title_uses_that_wiki(self):
        slug, e = self.entry(title="Lighthouse", notes="Keep me")
        d = self.fetch(slug, e["id"], {"wikipedia": "pt:Farol de Quillan"})
        self.assertEqual(d["result"]["status"], "fetched")
        self.assertEqual(self.fake.hosts(), {"pt.wikipedia.org"})
        s = self.stored(slug, e["id"])
        self.assertEqual(s["description_source"], "https://pt.wikipedia.org/wiki/Farol_de_Quillan")
        self.assertEqual(s["notes"], "Keep me")

    def test_unsaved_location_can_be_sent_in_the_body(self):
        slug, e = self.entry(title="Lighthouse")
        self.assertEqual(self.req("POST", "/api/trips/%s/entries/%s/fetch-description" % (slug, e["id"]), {})[0], 400)
        d = self.fetch(slug, e["id"], {"lat": 14.06, "lng": -37.95, "name": "Quillan Light"})
        self.assertEqual(d["result"]["status"], "fetched")
        self.assertIsNone(self.stored(slug, e["id"])["lat"])   # only the description is written
        self.assertEqual(self.req("POST", "/api/trips/%s/entries/%s/fetch-description" % (slug, e["id"]),
                                  {"lat": 99, "lng": 0})[0], 400)

    def test_nothing_found_or_failure_leaves_the_entry_alone(self):
        slug, e = self.entry(title="Quillan Light", lat=14.06, lng=-37.95, description="Old text")
        before = self.stored(slug, e["id"])
        self.fake.wiki_pages = [{"pageid": 7, "title": "Quillan (disambiguation)", "extract": "May refer to:",
                                 "pageprops": {"disambiguation": ""}}]
        self.assertEqual(self.fetch(slug, e["id"])["result"]["status"], "none")
        self.net(PlacesNet(fail=photos.FetchError("could not reach the photo source (timed out)")))
        r = self.fetch(slug, e["id"])["result"]
        self.assertEqual((r["status"], r["message"]), ("error", "could not reach Wikipedia (timed out)"))
        self.assertEqual(self.stored(slug, e["id"]), before)

    def test_long_extracts_are_cut_at_a_sentence(self):
        text = ("This fictional sentence is about the lighthouse. " * 60).strip()
        cut = photos._trim_extract(text)
        self.assertLessEqual(len(cut), photos.DESCRIPTION_MAX)
        self.assertTrue(cut.endswith("lighthouse."))

    def test_only_entries(self):
        slug, e = self.entry(title="x", lat=14.0, lng=-38.0)
        day_id = self.disk(slug)["days"][0]["id"]
        self.assertEqual(self.req("POST", "/api/trips/%s/entries/%s/fetch-description" % (slug, day_id), {})[0], 400)
        self.assertEqual(self.req("POST", "/api/trips/%s/entries/e-nope/fetch-description" % slug, {})[0], 404)


if __name__ == "__main__":
    unittest.main()
