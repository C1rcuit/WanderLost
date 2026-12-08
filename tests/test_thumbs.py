"""Optimisation pass (Dec 7): O1 trip parse cache, O2 grid thumbnails, O3
share-image path. Only synthetic data: the JPEGs here are hand-built byte
structures (frame header, EXIF block, embedded preview), not photographs."""
import hashlib
import json
import os
import re
import struct
import threading
import time
import unittest
from unittest import mock

from wanderlost import thumbs
from wanderlost.store import Store, json_copy

from tests.test_app import Base, PNG
from tests.test_pwa_stats_sun import STATIC


# ---------------------------------------------------------------------------
# Synthetic JPEG builders (also used by the optimisation benchmark)
# ---------------------------------------------------------------------------

MARK_MAIN = b"FICTIONAL-GPS-48.1N-11.5E"    # stands in for location metadata
MARK_THUMB = b"FICTIONAL-PREVIEW-XMP"       # metadata inside the preview itself


def seg(marker, payload):
    return b"\xff" + bytes([marker]) + struct.pack(">H", len(payload) + 2) + payload


def tiny_jpeg(w, h, extra=b""):
    """A structurally valid JPEG header with a frame size, and fake scan data."""
    sof = seg(0xC0, struct.pack(">BHHB", 8, h, w, 3) + b"\x01\x22\x00\x02\x11\x01\x03\x11\x01")
    return b"\xff\xd8" + extra + seg(0xDB, b"\x00" + b"\x01" * 64) + sof + seg(0xDA, b"\x03\x01\x00\x02\x11\x03\x11\x00\x3f\x00") \
        + b"\x12\x34" * 40 + b"\xff\xd9"


def exif_app1(preview, orientation=6, big_endian=False):
    """APP1 'Exif' with IFD0 (Orientation, ImageDescription = MARK_MAIN) and
    IFD1 (Compression 6, JPEGInterchangeFormat/Length -> preview)."""
    e = ">" if big_endian else "<"
    head = (b"MM\x00*" if big_endian else b"II*\x00") + struct.pack(e + "I", 8)
    # IFD0 at 8: 2 entries
    ifd0_size = 2 + 2 * 12 + 4
    desc_off = 8 + ifd0_size
    ifd1_off = desc_off + len(MARK_MAIN)
    ifd1_size = 2 + 3 * 12 + 4
    prev_off = ifd1_off + ifd1_size
    short = (lambda v: struct.pack(e + "HH", v, 0))
    ifd0 = struct.pack(e + "H", 2) \
        + struct.pack(e + "HHI", 0x010E, 2, len(MARK_MAIN)) + struct.pack(e + "I", desc_off) \
        + struct.pack(e + "HHI", 0x0112, 3, 1) + short(orientation) \
        + struct.pack(e + "I", ifd1_off)
    ifd1 = struct.pack(e + "H", 3) \
        + struct.pack(e + "HHI", 0x0103, 3, 1) + short(6) \
        + struct.pack(e + "HHI", 0x0201, 4, 1) + struct.pack(e + "I", prev_off) \
        + struct.pack(e + "HHI", 0x0202, 4, 1) + struct.pack(e + "I", len(preview)) \
        + struct.pack(e + "I", 0)
    return seg(0xE1, b"Exif\x00\x00" + head + ifd0 + MARK_MAIN + ifd1 + preview)


def exif_jpeg(main, preview, orientation=6, big_endian=False):
    """`main` (a JPEG) with an EXIF block carrying `preview` put after SOI."""
    return main[:2] + exif_app1(preview, orientation, big_endian) + main[2:]


def preview_jpeg(w=160, h=120):
    return tiny_jpeg(w, h, extra=seg(0xE1, b"http://ns.adobe.com/xap/1.0/\x00" + MARK_THUMB))


def photo(w=4000, h=3000, pw=160, ph=120, orientation=6, big_endian=False):
    return exif_jpeg(tiny_jpeg(w, h, extra=seg(0xE0, b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00")),
                     preview_jpeg(pw, ph), orientation, big_endian)


# ---------------------------------------------------------------------------
# O2: making a thumbnail
# ---------------------------------------------------------------------------

class MakeThumbnailTests(unittest.TestCase):
    def test_preview_cut_out_cleaned_and_oriented(self):
        for be in (False, True):
            data = photo(big_endian=be)
            t = thumbs.make_thumbnail(data)
            self.assertIsNotNone(t)
            self.assertEqual(thumbs.jpeg_size(t), (160, 120))
            self.assertNotIn(MARK_MAIN, t)       # nothing of the photo's own EXIF but...
            self.assertNotIn(MARK_THUMB, t)      # ...and the preview's metadata is stripped
            self.assertEqual(thumbs.exif_preview(t), None)
            self.assertIn(thumbs.orientation_app1(6), t)  # ...the Orientation tag
            self.assertTrue(t.startswith(b"\xff\xd8") and t.endswith(b"\xff\xd9"))

    def test_upright_photo_gets_no_exif_at_all(self):
        t = thumbs.make_thumbnail(photo(orientation=1))
        self.assertNotIn(b"Exif", t)

    def test_refusals_fall_back(self):
        self.assertIsNone(thumbs.make_thumbnail(PNG))
        self.assertIsNone(thumbs.make_thumbnail(tiny_jpeg(4000, 3000)))           # no preview
        self.assertIsNone(thumbs.make_thumbnail(photo(4000, 2250, 160, 120)))      # letterboxed / stale shape
        self.assertIsNone(thumbs.make_thumbnail(photo(4000, 3000, 80, 60)))        # too small to look sharp
        self.assertIsNone(thumbs.make_thumbnail(photo(160, 120, 160, 120)))        # no smaller than the photo
        good = photo()
        for cut in (10, 40, 120, 200, len(good) // 2):
            thumbs.make_thumbnail(good[:cut])  # truncated: never raises
        self.assertIsNone(thumbs.make_thumbnail(b"\xff\xd8\xff\xe1\x00\x01"))


# ---------------------------------------------------------------------------
# O1: the parse cache, at the store level
# ---------------------------------------------------------------------------

class ParseCacheTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        import shutil
        self.dir = tempfile.mkdtemp(prefix="wanderlost-test-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.store = Store(self.dir)
        self.slug = self.store.create_trip({"name": "Cache Bay (fictional)"})["slug"]
        self.path = os.path.join(self.dir, "trips", self.slug, "trip.json")

    def parses(self):
        """Count json.load calls made by the store while the block runs."""
        import wanderlost.store as st
        return mock.patch.object(st.json, "load", side_effect=json.load)

    def test_second_read_is_not_reparsed_and_load_is_a_copy(self):
        self.store.load(self.slug)
        with self.parses() as m:
            a = self.store.load(self.slug)
            b = self.store.peek(self.slug)
            self.store.list_trips()
        self.assertEqual(m.call_count, 0)
        a["name"] = "Changed in a copy"
        a["days"].append({"x": 1})
        self.assertEqual(self.store.load(self.slug)["name"], "Cache Bay (fictional)")
        self.assertEqual(self.store.peek(self.slug)["days"], [])
        self.assertIs(self.store.peek(self.slug), b)  # the shared parse

    def test_store_writes_are_never_stale(self):
        self.store.peek(self.slug)
        for i in range(30):  # many writes inside one timestamp tick, same size
            self.store.mutate(self.slug, lambda t, i=i: t.update(name="Name %02d" % i))
            self.assertEqual(self.store.peek(self.slug)["name"], "Name %02d" % i)
            self.assertEqual(self.store.list_trips()[0]["name"], "Name %02d" % i)

    def test_external_edit_with_a_new_stamp_is_picked_up(self):
        self.store.peek(self.slug)
        raw = read_json(self.path)
        # 1) In place, same size, new mtime.
        raw["name"] = "Cache Bax (fictional)"
        with open(self.path, "w") as f:
            json.dump(raw, f)
        st = os.stat(self.path)
        os.utime(self.path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000))
        self.assertEqual(self.store.peek(self.slug)["name"], "Cache Bax (fictional)")
        # 2) An editor's atomic replace: a new inode, even with the old mtime.
        old = os.stat(self.path)
        raw["name"] = "Cache Bay (edited)"
        tmp = self.path + ".edit"
        with open(tmp, "w") as f:
            json.dump(raw, f)
        os.utime(tmp, ns=(old.st_atime_ns, old.st_mtime_ns))
        os.replace(tmp, self.path)
        self.assertEqual(self.store.load(self.slug)["name"], "Cache Bay (edited)")
        # 3) Broken by hand: an error now, never the old parse; fixed: read again.
        with open(self.path, "w") as f:
            f.write("{not json")
        with self.assertRaises(Exception) as cm:
            self.store.peek(self.slug)
        self.assertEqual(getattr(cm.exception, "status", None), 422)
        with open(self.path, "w") as f:
            json.dump(raw, f)
        self.assertEqual(self.store.peek(self.slug)["name"], "Cache Bay (edited)")
        # 4) Deleted: a 404, not the cached trip.
        self.store.delete_trip(self.slug)
        with self.assertRaises(Exception) as cm:
            self.store.peek(self.slug)
        self.assertEqual(getattr(cm.exception, "status", None), 404)

    def test_concurrent_reads_and_writes_stay_consistent(self):
        errors, stop = [], threading.Event()

        def writer():
            try:
                for i in range(60):
                    self.store.mutate(self.slug, lambda t, i=i: t.update(summary="w%03d" % i, notes="w%03d" % i))
            except Exception as e:  # pragma: no cover - reported below
                errors.append(e)
            finally:
                stop.set()

        def reader():
            try:
                while not stop.is_set():
                    for t in (self.store.peek(self.slug), self.store.load(self.slug)):
                        # Both fields are written together: a torn or mixed
                        # cache entry would show them apart.
                        self.assertEqual(t["summary"], t["notes"])
                    self.store.list_trips()
            except Exception as e:
                errors.append(e)

        self.store.mutate(self.slug, lambda t: t.update(summary="w", notes="w"))
        threads = [threading.Thread(target=writer)] + [threading.Thread(target=reader) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)
        self.assertEqual(errors, [])
        self.assertEqual(self.store.peek(self.slug)["summary"], "w059")
        self.assertEqual(read_json(self.path)["summary"], "w059")

    def test_cache_is_bounded(self):
        with mock.patch.object(Store, "PARSE_CACHE_MAX", 3):
            slugs = [self.store.create_trip({"name": "Bound %d" % i})["slug"] for i in range(6)]
            for s in slugs:
                self.store.peek(s)
            self.assertLessEqual(len(self.store._parsed), 3)
            self.assertEqual([self.store.peek(s)["name"] for s in slugs], ["Bound %d" % i for i in range(6)])

    def test_json_copy_is_deep(self):
        src = {"a": [{"b": [1, 2]}], "c": None}
        cp = json_copy(src)
        self.assertEqual(cp, src)
        cp["a"][0]["b"].append(3)
        self.assertEqual(src["a"][0]["b"], [1, 2])


# ---------------------------------------------------------------------------
# Over HTTP: O1 freshness, O2 thumbnails, O3 share images
# ---------------------------------------------------------------------------

def read_json(path):
    with open(path) as f:
        return json.load(f)


def sha(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


class HttpTests(Base):
    def setUp(self):
        super().setUp()
        self.slug = self.new_trip("Thumbnail Point (fictional)")["slug"]
        self.base = "/api/trips/" + self.slug
        day = self.ok("POST", self.base + "/days", {"title": "D"}, 201)["item"]
        self.entry = self.ok("POST", "%s/days/%s/entries" % (self.base, day["id"]), {"title": "E"}, 201)["item"]
        self.jpg = photo()
        self.rel = self.upload(self.slug, "photo", self.entry["id"], "harbour.jpg", self.jpg)["item"]["file"]
        self.png_rel = self.upload(self.slug, "photo", self.entry["id"], "map.png", PNG)["item"]["file"]
        self.orig = os.path.join(self.dir, "trips", self.slug, self.rel)
        self.cache = os.path.join(self.dir, "cache", "thumbs", self.slug)

    def get(self, path, **headers):
        return self.req("GET", path, headers=headers, raw=True)

    def first_trip_name(self):
        d = self.ok("GET", "/api/trips")
        return (d["trips"] if isinstance(d, dict) else d)[0]["name"]

    def thumb_url(self, rel):
        return "/files/%s/thumb/%s" % (self.slug, rel)

    def test_trip_list_and_search_see_writes_and_hand_edits(self):
        self.assertEqual(self.first_trip_name(), "Thumbnail Point (fictional)")
        self.ok("PATCH", self.base, {"name": "Renamed Point (fictional)"})
        self.assertEqual(self.first_trip_name(), "Renamed Point (fictional)")
        self.assertEqual(self.ok("GET", "/api/search?q=renamed")["total"], 1)
        p = os.path.join(self.dir, "trips", self.slug, "trip.json")
        raw = read_json(p)
        raw["name"] = "Handmade Point (fictional)"
        with open(p + ".new", "w") as f:
            json.dump(raw, f)
        os.replace(p + ".new", p)
        self.assertEqual(self.first_trip_name(), "Handmade Point (fictional)")
        self.assertEqual(self.ok("GET", self.base)["name"], "Handmade Point (fictional)")
        self.assertEqual(self.ok("GET", "/api/search?q=handmade")["total"], 1)

    def test_thumbnail_made_once_reused_and_remade_when_the_original_changes(self):
        before = sha(self.orig)
        with mock.patch.object(thumbs, "make_thumbnail", wraps=thumbs.make_thumbnail) as made:
            s, body, r = self.get(self.thumb_url(self.rel))
            self.assertEqual((s, r.getheader("Content-Type")), (200, "image/jpeg"))
            self.assertEqual(thumbs.jpeg_size(body), (160, 120))
            self.assertLess(len(body), len(self.jpg))
            self.assertNotIn(MARK_MAIN, body)
            etag = r.getheader("ETag")
            self.assertEqual(r.getheader("Cache-Control"), "private, max-age=300")
            for _ in range(3):
                self.assertEqual(self.get(self.thumb_url(self.rel))[1], body)
            self.assertEqual(made.call_count, 1)
            self.assertEqual(self.get(self.thumb_url(self.rel), **{"If-None-Match": etag})[0], 304)
            self.assertEqual(len(os.listdir(self.cache)), 1)
            # A hand edit of the original (new stamp): a new thumbnail, a new
            # etag, and the old cached file gone.
            with open(self.orig, "wb") as f:
                f.write(photo(3000, 4000, 120, 160, orientation=1))
            s, body2, r2 = self.get(self.thumb_url(self.rel))
            self.assertEqual(thumbs.jpeg_size(body2), (120, 160))
            self.assertNotEqual(r2.getheader("ETag"), etag)
            self.assertEqual(made.call_count, 2)
            self.assertEqual(len(os.listdir(self.cache)), 1)
        # The original as written, untouched by any of this; full view = original.
        with open(self.orig, "wb") as f:
            f.write(self.jpg)
        before = sha(self.orig)
        self.get(self.thumb_url(self.rel))
        self.assertEqual(self.get("/files/%s/%s" % (self.slug, self.rel))[1], self.jpg)
        self.assertEqual(sha(self.orig), before)
        self.assertFalse(any(n.startswith(".") or "thumb" in n
                             for n in os.listdir(os.path.dirname(self.orig))))  # nothing beside originals

    def test_fallbacks_and_refusals(self):
        s, body, r = self.get(self.thumb_url(self.png_rel))
        self.assertEqual((s, body, r.getheader("Content-Type")), (200, PNG, "image/png"))
        self.assertTrue(any(n.endswith(".none") for n in os.listdir(self.cache)))
        for bad in ("thumb/attachments/x.pdf", "thumb/images/nope.jpg", "thumb/../trip.json", "thumb/thumb/" + self.rel):
            self.assertEqual(self.get("/files/%s/%s" % (self.slug, bad))[0], 404, bad)

    def test_removing_the_photo_or_the_trip_removes_its_thumbnails(self):
        self.get(self.thumb_url(self.rel))
        self.get(self.thumb_url(self.png_rel))
        self.assertEqual(len(os.listdir(self.cache)), 2)
        t = self.ok("GET", self.base)
        pid = next(p["id"] for p in t["days"][0]["entries"][0]["photos"] if p["file"] == self.rel)
        self.ok("DELETE", self.base + "/items/" + pid)
        self.assertEqual(len(os.listdir(self.cache)), 1)
        self.ok("DELETE", self.base)
        self.assertFalse(os.path.exists(self.cache))

    def test_grids_use_thumbnails_full_views_the_original(self):
        with open(os.path.join(STATIC, "js", "media.js")) as f:
            media = f.read()
        thumbs_imgs = re.findall(r"el\('img', \{ class: 'thumb', src: (\w+)\(", media)
        self.assertEqual(thumbs_imgs, ["thumbUrl", "thumbUrl"])        # both 72x54 grids
        self.assertIn("img.src = fileUrl(p.file)", media)               # the gallery: the photo
        with open(os.path.join(STATIC, "js", "trip.js")) as f:
            self.assertIn("src: fileUrl(t.cover.file)", f.read())       # the hero: the photo

    def test_share_images_direct_lookup_cache_headers_and_revocation(self):
        self.ok("PATCH", self.base, {})  # meta written
        tok = self.ok("POST", self.base + "/share-link", {"expires_days": None}, 201)["token"]
        name = self.rel.split("/", 1)[1]
        page = self.get("/s/" + tok)[1].decode()
        self.assertIn("/s/%s/thumb/%s" % (tok, name), page)
        s, body, r = self.get("/s/%s/thumb/%s" % (tok, name))
        self.assertEqual((s, r.getheader("Content-Type")), (200, "image/jpeg"))
        self.assertEqual(thumbs.jpeg_size(body), (160, 120))
        self.assertNotIn(MARK_MAIN, body)
        self.assertNotIn(MARK_THUMB, body)
        s, full, r = self.get("/s/%s/img/%s" % (tok, name))
        self.assertEqual(s, 200)
        self.assertNotIn(MARK_MAIN, full)  # L3 still holds for the full photo
        self.assertEqual(r.getheader("Cache-Control"), "private, max-age=300")
        etag = r.getheader("ETag")
        s, b304, r304 = self.get("/s/%s/img/%s" % (tok, name), **{"If-None-Match": etag})
        self.assertEqual((s, b304), (304, b""))
        self.assertEqual(r304.getheader("Referrer-Policy"), "no-referrer")
        # The second request was a direct lookup: no meta.json scan.
        from wanderlost import store as st_mod
        with mock.patch.object(st_mod.Store, "load_meta", autospec=True,
                               side_effect=st_mod.Store.load_meta) as lm:
            self.get("/s/%s/img/%s" % (tok, name))
            self.assertEqual(lm.call_count, 1)
        # Revoked: refused at once, a revalidation included.
        self.ok("DELETE", self.base + "/share-link")
        self.assertEqual(self.get("/s/%s/img/%s" % (tok, name), **{"If-None-Match": etag})[0], 404)
        self.assertEqual(self.get("/s/%s/thumb/%s" % (tok, name))[0], 404)
        # A new link works; the old token stays dead.
        tok2 = self.ok("POST", self.base + "/share-link", {"expires_days": None}, 201)["token"]
        self.assertEqual(self.get("/s/%s/img/%s" % (tok2, name))[0], 200)
        self.assertEqual(self.get("/s/%s/img/%s" % (tok, name))[0], 404)
        self.assertEqual(sha(self.orig), hashlib.sha256(self.jpg).hexdigest())


if __name__ == "__main__":
    unittest.main()
