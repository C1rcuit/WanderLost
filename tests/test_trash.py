"""The trash lifecycle (trash.py, /api/trash, the trash-purge job)."""

import datetime as _dt
import json
import os
import shutil
import tempfile
import unittest

from tests.test_accounts import AccountsBase
from tests.test_app import Base
from wanderlost import server, trash
from wanderlost.store import Store

UTC = _dt.timezone.utc


def backdate(entry_path, days):
    """Set an entry's recorded deletion time `days` ago."""
    rec_path = os.path.join(entry_path, trash.RECORD)
    with open(rec_path) as f:
        rec = json.load(f)
    rec["deleted_at"] = (_dt.datetime.now(UTC) - _dt.timedelta(days=days)).replace(microsecond=0).isoformat()
    with open(rec_path, "w") as f:
        json.dump(rec, f)


class TrashApiTests(Base):
    def trash_dir(self):
        return os.path.join(self.dir, ".trash")

    def entry_path(self, entry_id):
        return os.path.join(self.trash_dir(), entry_id)

    def trashed_trip(self, name="Trash trip to Nowhere Bay", photo=b"\x89PNG\r\n\x1a\n" + b"\x00" * 2000):
        t = self.new_trip(name)
        if photo:
            self.upload(t["slug"], "cover", "trip", "cover.png", photo)
        self.ok("DELETE", "/api/trips/" + t["slug"])
        (entry,) = [e for e in self.ok("GET", "/api/trash")["entries"] if e["origin"]["slug"] == t["slug"]]
        return t["slug"], entry

    def test_trashing_records_time_and_origin(self):
        before = _dt.datetime.now(UTC).replace(microsecond=0)
        slug, e = self.trashed_trip()
        with open(os.path.join(self.entry_path(e["id"]), trash.RECORD)) as f:
            rec = json.load(f)
        self.assertEqual((rec["format"], rec["type"], rec["name"]), ("wanderlost-trash", "trip", "Trash trip to Nowhere Bay"))
        self.assertEqual(rec["origin"], {"kind": "trip", "slug": slug, "path": "trips/" + slug})
        self.assertGreaterEqual(trash.parse_time(rec["deleted_at"]), before)
        # ...and the listing shows it with size and age.
        self.assertEqual((e["type"], e["name"], e["time_source"], e["origin_source"]),
                         ("trip", "Trash trip to Nowhere Bay", "recorded", "recorded"))
        self.assertTrue(e["restorable"])
        self.assertEqual(e["age_days"], 0)
        self.assertGreater(e["size"], 1000)  # trip.json + the photo
        self.assertFalse(e["expired"])
        listing = self.ok("GET", "/api/trash")
        self.assertEqual(listing["retention_days"], 30)
        self.assertEqual(listing["total_size"], e["size"])

    def test_age_is_reported(self):
        _, e = self.trashed_trip(photo=None)
        backdate(self.entry_path(e["id"]), 12)
        (e,) = self.ok("GET", "/api/trash")["entries"]
        self.assertEqual(e["age_days"], 12)

    def test_restore_returns_the_trip_and_clears_the_entry(self):
        slug, e = self.trashed_trip()
        d = self.ok("POST", "/api/trash/%s/restore" % e["id"])
        self.assertEqual(d["slug"], slug)
        self.assertEqual(self.ok("GET", "/api/trips/" + slug)["name"], "Trash trip to Nowhere Bay")
        self.assertEqual(os.listdir(self.trash_dir()), [])
        self.assertEqual(self.ok("GET", "/api/trash")["entries"], [])
        live = os.path.join(self.dir, "trips", slug)
        self.assertFalse(os.path.exists(os.path.join(live, trash.RECORD)))
        with open(os.path.join(live, "meta.json")) as f:
            meta = json.load(f)
        self.assertIsNone(meta["deleted_at"])
        self.assertTrue(os.listdir(os.path.join(live, "images")))  # the photo came back too

    def test_restore_steps_around_a_taken_slug(self):
        slug, e = self.trashed_trip()
        self.new_trip("Trash trip to Nowhere Bay")  # takes the old slug
        self.assertEqual(self.ok("POST", "/api/trash/%s/restore" % e["id"])["slug"], slug + "-2")

    def test_permanent_delete_removes_the_files(self):
        _, e = self.trashed_trip()
        path = self.entry_path(e["id"])
        self.assertTrue(os.path.isdir(path))
        self.ok("DELETE", "/api/trash/" + e["id"])
        self.assertFalse(os.path.lexists(path))
        self.assertEqual(self.ok("GET", "/api/trash")["entries"], [])
        self.assertEqual(self.req("DELETE", "/api/trash/" + e["id"])[0], 404)

    def test_empty_trash_clears_everything(self):
        for n in ("One", "Two", "Three"):
            self.trashed_trip("Trash trip " + n)
        with open(os.path.join(self.trash_dir(), "stray-file.txt"), "w") as f:
            f.write("x")
        keep = self.new_trip("A live trip")
        d = self.ok("POST", "/api/trash/empty")
        self.assertEqual(d["removed"], 4)
        self.assertEqual(os.listdir(self.trash_dir()), [])
        self.assertEqual(self.ok("GET", "/api/trips/" + keep["slug"])["name"], "A live trip")

    def test_bad_ids_and_methods(self):
        self.trashed_trip(photo=None)
        for bad in ("..", ".hidden", "no-such-entry", "%2e%2e%2ftrips"):
            self.assertEqual(self.req("DELETE", "/api/trash/" + bad)[0], 404, bad)
            self.assertEqual(self.req("POST", "/api/trash/%s/restore" % bad)[0], 404, bad)
        self.assertEqual(self.req("POST", "/api/trash")[0], 405)
        self.assertEqual(self.req("GET", "/api/trash/empty")[0], 405)

    def test_legacy_entry_uses_meta_time_or_mtime_and_folder_origin(self):
        # A trip folder as delete_trip moved it before records existed.
        t = self.new_trip("Old style")
        os.makedirs(self.trash_dir(), exist_ok=True)
        legacy = self.entry_path("old-style-20261103-152816-c5ca")
        os.replace(os.path.join(self.dir, "trips", t["slug"]), legacy)
        old = (_dt.datetime.now() - _dt.timedelta(days=5)).timestamp()
        os.utime(legacy, (old, old))
        (e,) = self.ok("GET", "/api/trash")["entries"]
        self.assertEqual((e["type"], e["name"], e["time_source"], e["origin_source"], e["age_days"]),
                         ("trip", "Old style", "mtime", "folder name", 5))
        self.assertTrue(e["restorable"])
        # meta.json's deleted_at, when there is one, wins over the mtime.
        meta = {"owner_id": None, "acl": {}, "deleted_by": None}
        meta["deleted_at"] = (_dt.datetime.now(UTC) - _dt.timedelta(days=9)).isoformat()
        with open(os.path.join(legacy, "meta.json"), "w") as f:
            json.dump(meta, f)
        (e,) = self.ok("GET", "/api/trash")["entries"]
        self.assertEqual((e["time_source"], e["age_days"]), ("meta", 9))
        self.assertEqual(self.ok("POST", "/api/trash/%s/restore" % e["id"])["slug"], "old-style")
        self.assertEqual(self.ok("GET", "/api/trips/old-style")["name"], "Old style")

    def test_unknown_origin_is_listed_and_deletable_but_not_restorable(self):
        os.makedirs(self.trash_dir(), exist_ok=True)
        with open(self.entry_path("mystery.bin"), "wb") as f:
            f.write(b"12345")
        (e,) = self.ok("GET", "/api/trash")["entries"]
        self.assertEqual((e["type"], e["size"], e["restorable"], e["origin"]), ("file", 5, False, None))
        self.assertEqual(self.req("POST", "/api/trash/mystery.bin/restore")[0], 409)
        self.ok("DELETE", "/api/trash/mystery.bin")
        self.assertFalse(os.path.exists(self.entry_path("mystery.bin")))

    def test_purge_job_erases_old_entries_only_and_records_it(self):
        _, old = self.trashed_trip("Old trash", photo=None)
        _, young = self.trashed_trip("Young trash", photo=None)
        backdate(self.entry_path(old["id"]), 31)
        backdate(self.entry_path(young["id"]), 29)
        st = self.srv.httpd.app.scheduler.run_job("trash-purge")
        self.assertEqual(st["status"], "ok")
        self.assertIn("Erased 1 item", st["message"])
        self.assertFalse(os.path.exists(self.entry_path(old["id"])))
        self.assertTrue(os.path.isdir(self.entry_path(young["id"])))
        issues = self.srv.httpd.app.admin.issues.entries()
        self.assertTrue(any(i["source"] == "trash-purge" and old["id"] in i["message"] for i in issues), issues)
        # A run with nothing to do records nothing.
        n = len(self.srv.httpd.app.admin.issues.entries())
        st = self.srv.httpd.app.scheduler.run_job("trash-purge")
        self.assertIn("Nothing older", st["message"])
        self.assertEqual(len(self.srv.httpd.app.admin.issues.entries()), n)

    def test_purge_job_is_scheduled_daily(self):
        jobs = {j["name"]: j for j in self.ok("GET", "/api/jobs")["jobs"]}
        self.assertEqual((jobs["trash-purge"]["enabled"], jobs["trash-purge"]["time_of_day"]), (True, "04:30"))


class TrashSafetyTests(unittest.TestCase):
    """The sweep and the erase only ever touch children of .trash."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="wanderlost-test-")
        self.outside = tempfile.mkdtemp(prefix="wanderlost-outside-")
        self.store = Store(self.dir)
        self.trash = os.path.join(self.dir, ".trash")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)
        shutil.rmtree(self.outside, ignore_errors=True)

    def old(self, path, days=400):
        t = (_dt.datetime.now() - _dt.timedelta(days=days)).timestamp()
        os.utime(path, (t, t), follow_symlinks=False)

    def test_sweep_never_touches_live_or_outside_files(self):
        live = self.store.create_trip({"name": "Live trip"})["slug"]
        live_dir = os.path.join(self.dir, "trips", live)
        self.old(live_dir)
        self.old(os.path.join(live_dir, "trip.json"))
        victim = os.path.join(self.outside, "precious.txt")
        with open(victim, "w") as f:
            f.write("keep me")
        os.makedirs(os.path.join(self.outside, "dir"))
        with open(os.path.join(self.outside, "dir", "inner.txt"), "w") as f:
            f.write("keep me too")
        os.makedirs(self.trash)
        # Links in the trash, at the top and inside an entry, to things outside it.
        os.symlink(victim, os.path.join(self.trash, "link-to-file"))
        os.symlink(os.path.join(self.outside, "dir"), os.path.join(self.trash, "link-to-dir"))
        os.symlink(live_dir, os.path.join(self.trash, "link-to-live-trip"))
        entry = os.path.join(self.trash, "folder-entry")
        os.makedirs(entry)
        os.symlink(os.path.join(self.outside, "dir"), os.path.join(entry, "inner-link"))
        hidden = os.path.join(self.trash, ".hidden-temp")
        with open(hidden, "w") as f:
            f.write("x")
        for p in os.listdir(self.trash):
            self.old(os.path.join(self.trash, p))
        self.old(os.path.join(entry, "inner-link"))
        removed = trash.sweep(self.store)
        self.assertEqual(sorted(e["id"] for e in removed),
                         ["folder-entry", "link-to-dir", "link-to-file", "link-to-live-trip"])
        self.assertEqual(os.listdir(self.trash), [".hidden-temp"])  # hidden names are never acted on
        with open(victim) as f:
            self.assertEqual(f.read(), "keep me")
        self.assertTrue(os.path.isfile(os.path.join(self.outside, "dir", "inner.txt")))
        self.assertEqual(self.store.load(live)["name"], "Live trip")

    def test_a_linked_trash_folder_is_refused(self):
        with open(os.path.join(self.outside, "precious.txt"), "w") as f:
            f.write("keep me")
        self.old(os.path.join(self.outside, "precious.txt"))
        os.symlink(self.outside, self.trash)
        with self.assertRaises(Exception):
            trash.sweep(self.store)
        self.assertTrue(os.path.isfile(os.path.join(self.outside, "precious.txt")))

    def test_sweep_boundary_31_vs_29_days(self):
        now = _dt.datetime.now(UTC)
        for slug, days in (("thirty-one", 31), ("twenty-nine", 29)):
            self.store.create_trip({"name": slug})
            self.store.delete_trip(slug, by="u1")
        for name in os.listdir(self.trash):
            backdate(os.path.join(self.trash, name), 31 if name.startswith("thirty-one") else 29)
        removed = trash.sweep(self.store, now=now)
        self.assertEqual([e["origin"]["slug"] for e in removed], ["thirty-one"])
        (left,) = os.listdir(self.trash)
        self.assertTrue(left.startswith("twenty-nine-"))

    def test_trashed_entry_is_the_only_thing_in_trash(self):
        # The record lives inside the entry: .trash holds one item per deletion.
        self.store.create_trip({"name": "Solo"})
        self.store.delete_trip("solo", by="u1")
        (name,) = os.listdir(self.trash)
        self.assertTrue(os.path.isfile(os.path.join(self.trash, name, trash.RECORD)))


class TrashAccessTests(AccountsBase):
    def test_trash_is_for_admins_only(self):
        admin = self.bootstrap()
        member, _ = self.add_user(admin, "fictional-bert")
        t = self.ok(member, "POST", "/api/trips", {"name": "Bert's trip"}, 201)
        self.ok(member, "DELETE", "/api/trips/" + t["slug"])
        for method, path in (("GET", "/api/trash"), ("POST", "/api/trash/empty"),
                             ("DELETE", "/api/trash/x"), ("POST", "/api/trash/x/restore")):
            self.assertEqual(self.call(member, method, path)[0], 403, (method, path))
        (e,) = self.ok(admin, "GET", "/api/trash")["entries"]
        self.assertEqual(e["deleted_by_name"], "Fictional-Bert")
        self.assertEqual(self.call(None, "GET", "/api/trash")[0], 401)


if __name__ == "__main__":
    unittest.main()
