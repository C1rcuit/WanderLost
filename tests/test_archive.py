"""ZIP export / import of trips and the full backup (wanderlost/archive.py).

Only fictional data is used. The hostile-archive tests craft ZIPs by hand
and check that the data directory (and the folder around it) is exactly as
it was afterwards: nothing written, no partial trip, no leftover temp files."""

import hashlib
import http.client
import io
import json
import os
import re
import shutil
import tempfile
import unittest
import urllib.parse
import warnings
import zipfile

from tests.test_app import JPG, PDF, PNG, Server
from wanderlost import archive
from wanderlost.store import StoreError


def tree(root):
    """Every path under root (files, dirs, links) with file contents hashed."""
    out = {}
    for d, dirs, files in os.walk(root):
        for n in dirs + files:
            p = os.path.join(d, n)
            rel = os.path.relpath(p, root)
            if os.path.islink(p):
                out[rel] = "link:" + os.readlink(p)
            elif os.path.isfile(p):
                with open(p, "rb") as f:
                    out[rel] = hashlib.sha256(f.read()).hexdigest()
            else:
                out[rel] = "dir"
    return out


def trip_json(name="Fictional import trip", **extra):
    t = {"format": "wanderlost-trip", "version": 1, "name": name, "days": []}
    t.update(extra)
    return json.dumps(t).encode()


def make_zip(entries):
    """entries: (name, data) or (ZipInfo, data). Names are kept exactly as
    given (zipfile.ZipInfo does not clean them), so hostile names survive."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in entries:
            info = name if isinstance(name, zipfile.ZipInfo) else zipfile.ZipInfo(name, (2030, 1, 1, 0, 0, 0))
            if not isinstance(name, zipfile.ZipInfo):
                info.external_attr = 0o644 << 16
                info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, data)
    return buf.getvalue()


def symlink_info(name):
    info = zipfile.ZipInfo(name, (2030, 1, 1, 0, 0, 0))
    info.create_system = 3
    info.external_attr = (0o120777 << 16)
    return info


def counts(trip):
    entries = [e for d in trip["days"] for e in d["entries"]] + trip["ideas"]
    photos = sum(len(e["photos"]) for e in entries) + (1 if trip["cover"] else 0)
    attachments = (len(trip["documents"]) + sum(len(e["attachments"]) for e in entries)
                   + sum(len(f["attachments"]) for f in trip["flights"])
                   + sum(len(r["attachments"]) for r in trip["reservations"]))
    return {"days": len(trip["days"]), "entries": len(entries), "photos": photos, "attachments": attachments,
            "flights": len(trip["flights"]), "reservations": len(trip["reservations"]),
            "checklist": len(trip["checklist"]), "expenses": len(trip["expenses"])}


class ArchiveBase(unittest.TestCase):
    env = {}

    def setUp(self):
        self.outer = tempfile.mkdtemp(prefix="wanderlost-archive-")
        self.dir = os.path.join(self.outer, "data")
        os.mkdir(self.dir)
        self.srv = Server(self.dir, **self.env)

    def tearDown(self):
        self.srv.stop()
        shutil.rmtree(self.outer, ignore_errors=True)

    def req(self, *a, **k):
        return self.srv.request(*a, **k)

    def ok(self, method, path, body=None, status=200):
        s, d = self.req(method, path, body)
        self.assertEqual(s, status, d)
        return d

    def upload(self, slug, role, target, name, data):
        q = urllib.parse.urlencode({"role": role, "target": target, "name": name})
        return self.ok("POST", "/api/trips/%s/upload?%s" % (slug, q), data, 201)

    def export(self, slug, headers=None):
        s, body, r = self.req("GET", "/api/trips/%s/export" % slug, headers=headers, raw=True)
        self.assertEqual(s, 200, body[:200])
        return body, r

    def import_zip(self, data, status=201, headers=None):
        h = {"Content-Type": "application/zip"}
        h.update(headers or {})
        s, d = self.req("POST", "/api/import", data, headers=h)
        self.assertEqual(s, status, d)
        return d


class ExportImportTests(ArchiveBase):
    def italy_shaped(self):
        """A fictional trip shaped like a large real one: 12 days of 5
        entries, ideas, flights, reservations, a cover, 160 photos and
        documents on the trip, entries, flights and reservations."""
        t = self.ok("POST", "/api/trips", {"name": "Fictional grand tour of Nowhereland",
                                           "start_date": "2030-05-01", "end_date": "2030-05-12"}, 201)
        slug = t["slug"]
        entries = []
        for d in range(12):
            day = self.ok("POST", "/api/trips/%s/days" % slug, {"title": "Day %d" % (d + 1),
                                                                 "date": "2030-05-%02d" % (d + 1)}, 201)["item"]
            for e in range(5):
                entries.append(self.ok("POST", "/api/trips/%s/days/%s/entries" % (slug, day["id"]),
                                       {"title": "Stop %d.%d" % (d, e), "lat": 10 + d, "lng": 20 + e}, 201)["item"]["id"])
        for i in range(3):
            entries.append(self.ok("POST", "/api/trips/%s/ideas" % slug, {"title": "Idea %d" % i}, 201)["item"]["id"])
        for i in range(160):
            img = (PNG if i % 2 else JPG) + i.to_bytes(4, "big") * 50
            self.upload(slug, "photo", entries[i % len(entries)], "photo-%d.%s" % (i, "png" if i % 2 else "jpg"), img)
        self.upload(slug, "cover", "trip", "cover.jpg", JPG + b"cover")
        for i in range(3):
            self.upload(slug, "attachment", "trip", "doc-%d.pdf" % i, PDF + bytes([i]))
        for i in range(4):
            self.upload(slug, "attachment", entries[i], "ticket-%d.txt" % i, ("ticket %d\n" % i).encode())
        for i in range(2):
            fl = self.ok("POST", "/api/trips/%s/flights" % slug, {"airline": "Fictional Air %d" % i}, 201)["item"]
            self.upload(slug, "attachment", fl["id"], "boarding-%d.pdf" % i, PDF + b"bp")
        res = self.ok("POST", "/api/trips/%s/reservations" % slug, {"title": "Invented inn"}, 201)["item"]
        self.upload(slug, "attachment", res["id"], "booking.pdf", PDF + b"inn")
        self.ok("POST", "/api/trips/%s/checklist" % slug, {"label": "Pack"}, 201)
        self.ok("POST", "/api/trips/%s/expenses" % slug, {"label": "Inn", "amount": 120, "currency": "EUR"}, 201)
        return slug

    def file_hashes(self, slug):
        d = os.path.join(self.dir, "trips", slug)
        return sorted(v for k, v in tree(d).items() if k.startswith(("images" + os.sep, "attachments" + os.sep)))

    def test_round_trip_italy_shaped(self):
        slug = self.italy_shaped()
        original = self.ok("GET", "/api/trips/" + slug)
        body, r = self.export(slug)
        self.assertEqual(r.getheader("Content-Type"), "application/zip")
        self.assertEqual(r.getheader("Transfer-Encoding"), "chunked")  # streamed, not built in memory
        self.assertRegex(r.getheader("Content-Disposition"),
                         r'^attachment; filename="wanderlost-trip-%s-\d{4}-\d{2}-\d{2}\.zip"$' % slug)
        with zipfile.ZipFile(io.BytesIO(body)) as zf:
            self.assertIsNone(zf.testzip())
            names = zf.namelist()
        self.assertIn(slug + "/trip.json", names)
        self.assertTrue(all(n.startswith(slug + "/") for n in names))
        self.assertEqual(sum(1 for n in names if n.startswith(slug + "/images/")), 161)  # 160 photos + cover

        d = self.import_zip(body)
        new = d["trip"]["slug"]
        self.assertEqual(new, slug + "-2")  # the original is still there: never overwritten
        self.assertTrue(d["result"]["renamed"])
        self.assertEqual(d["result"]["missing"], [])
        self.assertEqual(d["result"]["files"], 161 + 10)
        imported = self.ok("GET", "/api/trips/" + new)
        self.assertEqual(counts(imported), counts(original))
        self.assertEqual(counts(imported)["photos"], 161)
        self.assertEqual(counts(imported)["attachments"], 10)
        self.assertEqual(counts(imported)["entries"], 63)
        strip = lambda t: {k: v for k, v in t.items() if k != "slug"}  # noqa: E731
        self.assertEqual(strip(imported), strip(original))
        self.assertEqual(self.file_hashes(new), self.file_hashes(slug))
        # Every photo of the imported trip is served.
        p = imported["days"][0]["entries"][0]["photos"][0]["file"]
        s, _, _ = self.req("GET", "/files/%s/%s" % (new, p), raw=True)
        self.assertEqual(s, 200)
        listed = [t["slug"] for t in self.ok("GET", "/api/trips")["trips"]]
        self.assertEqual(sorted(listed), sorted([slug, new]))

    def test_day_color_round_trip(self):
        trip = self.ok("POST", "/api/trips", {"name": "Colour trip"}, 201)
        slug = trip["slug"]
        day = self.ok("POST", "/api/trips/" + slug + "/days",
                      {"date": "2030-05-01", "title": "Coloured"}, 201)["item"]
        self.ok("PATCH", "/api/trips/" + slug + "/items/" + day["id"], {"color": "#2e9a5e"})
        body, _ = self.export(slug)
        new = self.import_zip(body)["trip"]["slug"]
        got = self.ok("GET", "/api/trips/" + new)
        self.assertEqual(got["days"][0]["color"], "#2e9a5e")

    def test_import_on_free_slug_keeps_the_folder_name(self):
        slug = self.ok("POST", "/api/sample", status=201)["slug"]
        body, _ = self.export(slug)
        self.ok("DELETE", "/api/trips/" + slug)
        d = self.import_zip(body)
        self.assertEqual(d["trip"]["slug"], slug)
        self.assertFalse(d["result"]["renamed"])

    def test_clash_never_overwrites(self):
        slug = self.ok("POST", "/api/sample", status=201)["slug"]
        self.ok("GET", "/api/trips/" + slug)  # the first load settles ids (the store's normal behaviour)
        before = tree(os.path.join(self.dir, "trips", slug))
        body, _ = self.export(slug)
        slugs = [self.import_zip(body)["trip"]["slug"] for _ in range(2)]
        self.assertEqual(slugs, [slug + "-2", slug + "-3"])
        self.assertEqual(tree(os.path.join(self.dir, "trips", slug)), before)

    def test_export_reads_disk_now(self):
        t = self.ok("POST", "/api/trips", {"name": "Fictional hand edit"}, 201)
        path = os.path.join(self.dir, "trips", t["slug"], "trip.json")
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
        raw["summary"] = "edited by hand after the server started"
        with open(path, "w", encoding="utf-8") as f:
            json.dump(raw, f)
        body, _ = self.export(t["slug"])
        with zipfile.ZipFile(io.BytesIO(body)) as zf:
            got = json.loads(zf.read(t["slug"] + "/trip.json"))
        self.assertEqual(got["summary"], "edited by hand after the server started")
        self.assertNotIn("slug", got)
        self.assertEqual(got["format"], "wanderlost-trip")

    def test_export_skips_symlinks_and_stray_files(self):
        t = self.ok("POST", "/api/trips", {"name": "Fictional links"}, 201)
        d = os.path.join(self.dir, "trips", t["slug"])
        secret = os.path.join(self.outer, "outside.txt")
        with open(secret, "w") as f:
            f.write("not part of any trip")
        os.symlink(secret, os.path.join(d, "images", "link.png"))
        os.symlink(self.outer, os.path.join(d, "attachments", "dirlink"))
        with open(os.path.join(d, "images", ".up-tmp"), "wb") as f:
            f.write(b"temp")
        with open(os.path.join(d, "notes.md"), "w") as f:
            f.write("stray")
        body, _ = self.export(t["slug"])
        with zipfile.ZipFile(io.BytesIO(body)) as zf:
            self.assertEqual(zf.namelist(), [t["slug"] + "/trip.json"])

    def test_export_unknown_and_head(self):
        s, d = self.req("GET", "/api/trips/no-such-trip/export")
        self.assertEqual(s, 404)
        slug = self.ok("POST", "/api/sample", status=201)["slug"]
        s, body, r = self.req("HEAD", "/api/trips/%s/export" % slug, raw=True)
        self.assertEqual((s, body), (200, b""))
        self.assertEqual(r.getheader("Content-Type"), "application/zip")

    def test_flat_archive_and_stray_entries(self):
        """trip.json at the top works too; __MACOSX/ and unknown names are skipped."""
        data = make_zip([("trip.json", trip_json(cover={"file": "images/ab12cd34-c.png", "caption": ""})),
                         ("images/ab12cd34-c.png", PNG), ("notes.md", b"x"), ("__MACOSX/._trip.json", b"x"),
                         ("images/", b"")])
        d = self.import_zip(data)
        self.assertEqual(d["trip"]["slug"], "fictional-import-trip")
        self.assertEqual(d["trip"]["cover"]["file"], "images/ab12cd34-c.png")
        self.assertEqual(d["result"]["skipped"], 2)
        self.assertEqual(d["result"]["files"], 1)

    def test_missing_files_are_reported(self):
        data = make_zip([("x/trip.json", trip_json(documents=[{"file": "attachments/gone.pdf", "name": "gone.pdf"}]))])
        d = self.import_zip(data)
        self.assertEqual(d["result"]["missing"], ["attachments/gone.pdf"])
        self.assertEqual(d["trip"]["slug"], "x")


class BadArchiveTests(ArchiveBase):
    """Every rejection leaves the data directory and its surroundings untouched."""

    def setUp(self):
        super().setUp()
        self.ok("POST", "/api/sample", status=201)  # something to stay untouched
        self.before = tree(self.outer)

    def rejected(self, data, pattern, status=400):
        s, d = self.req("POST", "/api/import", data, headers={"Content-Type": "application/zip"})
        self.assertEqual(s, status, d)
        self.assertRegex(d["error"], pattern)
        self.assertEqual(tree(self.outer), self.before)  # no partial trip, temp file or escaped write
        return d

    good = ("t/images/ab12cd34-ok.png", PNG)

    def test_path_traversal(self):
        self.rejected(make_zip([("t/trip.json", trip_json()), self.good, ("../evil.txt", b"x")]), r"'\.\.'")

    def test_traversal_from_the_trip_folder(self):
        self.rejected(make_zip([("t/trip.json", trip_json()), ("t/../../evil.txt", b"x")]), r"'\.\.'")

    def test_nested_traversal_after_a_subfolder(self):
        self.rejected(make_zip([("t/trip.json", trip_json()), self.good,
                                ("t/images/../../../../evil.txt", b"x")]), r"'\.\.'")

    def test_absolute_path(self):
        target = os.path.join(self.outer, "evil.txt")
        self.rejected(make_zip([("t/trip.json", trip_json()), (target, b"x")]), "absolute")
        self.assertFalse(os.path.exists(target))

    def test_drive_letter_and_backslash(self):
        self.rejected(make_zip([("t/trip.json", trip_json()), ("C:/evil.txt", b"x")]), "absolute")
        self.rejected(make_zip([("t/trip.json", trip_json()), ("t\\..\\..\\evil.txt", b"x")]), "backslash")

    def test_symlink_entry(self):
        self.rejected(make_zip([("t/trip.json", trip_json()),
                                (symlink_info("t/images/ab12cd34-link.png"), self.outer.encode())]), "symbolic link")

    def test_symlink_then_write_through_it(self):
        """The classic two-step: a link to a folder outside, then a file 'inside' it."""
        self.rejected(make_zip([("t/trip.json", trip_json()), (symlink_info("t/images"), b"/tmp"),
                                ("t/images/ab12cd34-x.png", PNG)]), "symbolic link")

    def test_special_file(self):
        info = zipfile.ZipInfo("t/images/ab12cd34-fifo.png", (2030, 1, 1, 0, 0, 0))
        info.create_system = 3
        info.external_attr = 0o010644 << 16  # a FIFO
        self.rejected(make_zip([("t/trip.json", trip_json()), (info, b"")]), "special file")

    def test_dot_and_empty_components(self):
        self.rejected(make_zip([("t/trip.json", trip_json()), ("t/./images/ab12cd34-a.png", PNG)]), r"'\.'")
        self.rejected(make_zip([("t/trip.json", trip_json()), ("t//images/ab12cd34-a.png", PNG)]), "//")

    def test_duplicate_entry(self):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # zipfile warns while writing the crafted duplicate
            data = make_zip([("t/trip.json", trip_json()), self.good, self.good])
        self.rejected(data, "twice")

    def test_encrypted_entry(self):
        data = bytearray(make_zip([("t/trip.json", trip_json()), self.good]))
        # Set the "encrypted" flag on every local and central header.
        for sig, off in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
            for m in re.finditer(re.escape(sig), bytes(data)):
                data[m.start() + off] |= 1
        self.rejected(bytes(data), "encrypted")

    def test_not_a_zip(self):
        self.rejected(b"this is not a zip file", "not a ZIP")
        self.rejected(PNG, "not a ZIP")

    def test_damaged_zip(self):
        stored = zipfile.ZipInfo("t/images/ab12cd34-a.png", (2030, 1, 1, 0, 0, 0))  # ZIP_STORED: raw bytes
        data = bytearray(make_zip([("t/trip.json", trip_json()), (stored, PNG * 50)]))
        i = data.index(PNG * 2) + 20
        data[i:i + 4] = b"XXXX"  # corrupt a member's bytes: CRC fails mid-unpack
        self.rejected(bytes(data), "damaged")

    def test_empty_body(self):
        self.rejected(b"", "empty")

    def test_no_trip_json(self):
        self.rejected(make_zip([self.good]), "no trip.json")

    def test_two_trips(self):
        self.rejected(make_zip([("a/trip.json", trip_json()), ("b/trip.json", trip_json())]), "more than one")

    def test_full_backup_is_not_a_trip(self):
        self.rejected(make_zip([("wanderlost-backup-x/settings.json", b"{}"),
                                ("wanderlost-backup-x/trips/a/trip.json", trip_json())]), "full backup")

    def test_bad_trip_json(self):
        self.rejected(make_zip([("t/trip.json", b"{not json")]), "not valid JSON")
        self.rejected(make_zip([("t/trip.json", b"[1, 2]")]), "JSON object")
        self.rejected(make_zip([("t/trip.json", b'{"name": "no format"}')]), "not a WanderLost trip")
        self.rejected(make_zip([("t/trip.json", trip_json(version=99))]), "version 99")

    def test_a_valid_trip_with_one_hostile_entry_is_refused_whole(self):
        self.rejected(make_zip([("t/trip.json", trip_json()), self.good, ("t/attachments/ab12cd34-a.txt", b"ok"),
                                ("t/attachments/../../../evil", b"x")]), r"'\.\.'")

    def test_needs_header(self):
        s, d = self.req("POST", "/api/import", make_zip([("t/trip.json", trip_json())]),
                        headers={"X-Wanderlost": "", "Content-Type": "application/zip"})
        self.assertEqual(s, 403)
        self.assertEqual(tree(self.outer), self.before)


class LimitTests(ArchiveBase):
    env = {"MAX_IMPORT_MB": "1"}

    def setUp(self):
        super().setUp()
        self.before = tree(self.outer)

    def test_unpacked_size_over_limit(self):
        """A small upload that would unpack past the limit (a zip bomb) is refused before unpacking."""
        data = make_zip([("t/trip.json", trip_json()), ("t/attachments/ab12cd34-big.txt", b"\0" * (3 << 20))])
        self.assertLess(len(data), 1 << 20)
        s, d = self.req("POST", "/api/import", data)
        self.assertEqual(s, 413, d)
        self.assertEqual(tree(self.outer), self.before)

    def test_upload_over_limit(self):
        """Refused on Content-Length alone, before a byte of the body is read."""
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.port, timeout=10)
        conn.putrequest("POST", "/api/import")
        conn.putheader("X-Wanderlost", "1")
        conn.putheader("Content-Length", str(2 << 20))
        conn.endheaders()
        r = conn.getresponse()
        self.assertEqual(r.status, 413)
        self.assertIn("too large", json.loads(r.read())["error"])
        conn.close()
        self.assertEqual(tree(self.outer), self.before)

    def test_size_lie_in_the_header_is_caught_while_copying(self):
        """A member whose declared size is smaller than its real data never
        writes past what was declared: the copy is cut off, the CRC fails,
        and the archive is refused with nothing left behind."""
        payload = b"A" * 5000
        data = bytearray(make_zip([("t/trip.json", trip_json()), ("t/attachments/ab12cd34-a.txt", payload)]))
        # Rewrite the member's uncompressed size (local and central headers) to 10.
        for sig, off in ((b"PK\x03\x04", 22), (b"PK\x01\x02", 24)):
            for m in re.finditer(re.escape(sig), bytes(data)):
                if int.from_bytes(data[m.start() + off:m.start() + off + 4], "little") == len(payload):
                    data[m.start() + off:m.start() + off + 4] = (10).to_bytes(4, "little")
        s, d = self.req("POST", "/api/import", bytes(data))
        self.assertEqual(s, 400, d)
        self.assertEqual(tree(self.outer), self.before)


class AccessTests(ArchiveBase):
    env = {"WANDERLOST_PASSWORD": "fictional-pass", "WANDERLOST_API_TOKEN": "fictional-token"}

    def test_gated(self):
        auth = {"Authorization": "Bearer fictional-token"}
        t = self.srv.request("POST", "/api/trips", {"name": "Fictional gated"}, headers=auth)[1]
        for method, path in (("GET", "/api/trips/%s/export" % t["slug"]), ("GET", "/api/backup"),
                             ("POST", "/api/import")):
            s, _ = self.req(method, path, make_zip([("trip.json", trip_json())]) if method == "POST" else None)
            self.assertEqual(s, 401, path)
        before = tree(self.outer)
        self.assertEqual(before, tree(self.outer))
        body, _ = self.export(t["slug"], headers=auth)
        d = self.import_zip(body, headers=auth)
        self.assertEqual(d["trip"]["slug"], t["slug"] + "-2")
        s, _, r = self.req("GET", "/api/backup", headers=auth, raw=True)
        self.assertEqual(s, 200)


class BackupTests(ArchiveBase):
    def test_backup_holds_the_data_dir(self):
        slug = self.ok("POST", "/api/sample", status=201)["slug"]
        other = self.ok("POST", "/api/trips", {"name": "Fictional second trip"}, 201)["slug"]
        gone = self.ok("POST", "/api/trips", {"name": "Fictional deleted trip"}, 201)["slug"]
        self.ok("DELETE", "/api/trips/" + gone)
        self.ok("PUT", "/api/settings", {"theme": {"mode": "dark"}})
        self.ok("PUT", "/api/settings", {"theme": {"mode": "light"}})  # leaves a settings.json.bak
        with open(os.path.join(self.dir, "fx-rates.json"), "w") as f:
            f.write('{"base": "EUR", "rates": {}}\n')
        broken = os.path.join(self.dir, "trips", "broken-trip")
        os.makedirs(broken)
        with open(os.path.join(broken, "trip.json"), "w") as f:
            f.write("{oops")
        s, body, r = self.req("GET", "/api/backup", raw=True)
        self.assertEqual(s, 200)
        self.assertEqual(r.getheader("Transfer-Encoding"), "chunked")
        m = re.match(r'^attachment; filename="(wanderlost-backup-\d{4}-\d{2}-\d{2}-\d{6})\.zip"$',
                     r.getheader("Content-Disposition"))
        self.assertTrue(m, r.getheader("Content-Disposition"))
        top = m.group(1)
        with zipfile.ZipFile(io.BytesIO(body)) as zf:
            self.assertIsNone(zf.testzip())
            names = set(zf.namelist())
            unpack = os.path.join(self.outer, "restore")
            zf.extractall(unpack)
        self.assertTrue(all(n.startswith(top + "/") for n in names))
        for want in ("settings.json", "fx-rates.json", "trips/%s/trip.json" % slug, "trips/%s/trip.json" % other,
                     "trips/broken-trip/trip.json"):
            self.assertIn(top + "/" + want, names)
        self.assertTrue(any(n.startswith("%s/trips/%s/images/" % (top, slug)) for n in names))
        self.assertFalse(any(".trash" in n or n.endswith(".bak") or gone in n for n in names), names)
        # The unpacked backup is a working data directory with the same trips.
        restored = Server(os.path.join(unpack, top))
        try:
            got = restored.request("GET", "/api/trips")[1]["trips"]
            self.assertEqual([t["slug"] for t in got], [t["slug"] for t in self.ok("GET", "/api/trips")["trips"]])
            self.assertEqual(restored.request("GET", "/api/settings")[1]["theme"]["mode"], "light")
            self.assertEqual(restored.request("GET", "/api/trips/" + slug)[1], self.ok("GET", "/api/trips/" + slug))
        finally:
            restored.stop()

    def test_empty_data_dir_backup(self):
        s, body, _ = self.req("GET", "/api/backup", raw=True)
        self.assertEqual(s, 200)
        with zipfile.ZipFile(io.BytesIO(body)) as zf:
            self.assertEqual(zf.namelist(), [])


class NameCheckTests(unittest.TestCase):
    def test_check_name(self):
        for bad in ("../x", "a/../x", "a/b/../../../x", "/etc/passwd", "C:/x", "c:x", "a\\b", "..\\x",
                    "./a", "a//b", "a/./b", "", "a\x00b", "a\nb", ".."):
            with self.assertRaises(StoreError, msg=bad):
                archive.check_name(bad)
        for good in ("trip.json", "slug/trip.json", "slug/images/ab12cd34-x.png", "slug/images/"):
            archive.check_name(good)


if __name__ == "__main__":
    unittest.main()
