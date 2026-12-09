"""The flight history's own ZIP export and import (owner direction,
2026-12-04): GET /api/flights/export and POST /api/flights/import.
All names and flights here are fictional."""

import io
import json
import os
import re
import unittest
import zipfile
from unittest import mock

from wanderlost import archive, flights
from wanderlost.store import StoreError
from tests.test_accounts import AccountsBase
from tests.test_archive import make_zip, symlink_info

JS = os.path.join(os.path.dirname(__file__), "..", "wanderlost", "static", "js", "flightsclaude.js")
ZIP = {"Content-Type": "application/zip"}


def manifest(**over):
    m = {"app": "Wanderlost", "format": archive.FLIGHTS_FORMAT, "version": 1,
         "exported_at": "2030-01-01T00:00:00+00:00", "count": 1}
    m.update(over)
    return json.dumps(m)


def record(ident="UAL5", date="2030-08-01", **over):
    rec = flights.new_record(ident, date, airline=ident[:2], flight_number=ident[3:], manual=True,
                             now="2030-01-01T00:00:00")
    rec.update(over)
    return rec


def rec_bytes(rec):
    return json.dumps(rec, indent=2)


class Instance(AccountsBase):
    """One running WanderLost with an admin and two accounts."""

    def runTest(self):  # pragma: no cover - a fixture, not a test case
        pass

    def start(self, with_users=True):
        self.setUp()
        self.admin = self.bootstrap()
        if with_users:
            self.olive, self.olive_u = self.add_user(self.admin, "fictional-olive")
            self.nora, self.nora_u = self.add_user(self.admin, "fictional-nora")
        self.fs = flights.FlightStore(self.dir)
        return self

    def export(self, cookie):
        s, body, r = self.call(cookie, "GET", "/api/flights/export", raw=True)
        self.assertEqual(s, 200, body[:200])
        return body, r

    def import_(self, cookie, body, status=200):
        s, d = self.call(cookie, "POST", "/api/flights/import", body, headers=ZIP)
        self.assertEqual(s, status, d)
        return d

    def files(self):
        return sorted(n for n in os.listdir(self.fs.dir) if not n.startswith("_"))

    def idents(self, cookie):
        return sorted(f["ident"] for f in self.ok(cookie, "GET", "/api/flights")["flights"])


def read(path, mode="rb"):
    with open(path, mode) as f:
        return f.read()


def entries(body):
    with zipfile.ZipFile(io.BytesIO(body)) as zf:
        return {n: zf.read(n) for n in zf.namelist()}


class FlightsExportImportTests(unittest.TestCase):
    def setUp(self):
        self.a = Instance().start()
        self.addCleanup(self.a.tearDown)
        a = self.a
        trip = a.ok(a.olive, "POST", "/api/trips", {"name": "Fictional trip"}, 201)
        self.slug = trip["slug"]
        a.ok(a.olive, "POST", "/api/trips/%s/flights" % self.slug,
             {"airline": "AA", "flight_number": "101", "from_airport": "ORD",
              "depart": "2030-06-01T14:00", "to_airport": "LHR", "arrive": "2030-06-02T05:30"}, 201)
        a.ok(a.olive, "POST", "/api/flights", {"flight": "UA 5", "date": "2020-08-01", "origin": "ORD",
                                               "destination": "SFO", "dep_time": "08:00", "arr_time": "10:30"}, 201)
        a.ok(a.nora, "POST", "/api/flights", {"flight": "DL 9", "date": "2030-07-01"}, 201)
        a.fs.bump_usage("2030-01-01", 3)   # a _usage.json that must never ride along

    def oid(self, base, user):
        """A per-owner record id (audit M1: hand-added and imported flights)."""
        return flights.owned_id(base, user["id"])

    def summary(self, out):
        return {k: v for k, v in out.items() if k != "records"}

    def stored(self, inst, fid):
        with open(os.path.join(inst.fs.dir, fid + ".json"), encoding="utf-8") as f:
            return json.load(f)

    # -- export ---------------------------------------------------------------

    def test_export_holds_exactly_the_visible_records_and_the_manifest(self):
        a = self.a
        body, r = a.export(a.olive)
        self.assertEqual(r.getheader("Content-Type"), "application/zip")
        self.assertRegex(r.getheader("Content-Disposition"),
                         r'^attachment; filename="wanderlost-flights-\d{4}-\d{2}-\d{2}\.zip"$')
        got = entries(body)
        ua5 = self.oid("UAL5-2020-08-01", a.olive_u)
        self.assertEqual(sorted(got), ["flights/AAL101-2030-06-01.json", "flights/%s.json" % ua5,
                                       "manifest.json"])
        self.assertFalse(any("_usage" in n for n in got))
        m = json.loads(got["manifest.json"])
        self.assertEqual((m["app"], m["format"], m["version"], m["count"]),
                         ("Wanderlost", archive.FLIGHTS_FORMAT, 1, 2))
        self.assertRegex(m["exported_at"], r"^\d{4}-\d{2}-\d{2}T")
        for name in ("AAL101-2030-06-01", ua5):
            rec = json.loads(got["flights/%s.json" % name])
            on_disk = self.stored(a, name)
            on_disk.pop("owner", None)
            self.assertEqual(rec, on_disk)      # the store's own record, less the owner
            self.assertNotIn("owner", rec)
        self.assertEqual(json.loads(got["flights/%s.json" % ua5])["snapshot"]["status"], "arrived")
        # Nothing was written into the data directory by the export.
        self.assertFalse([n for n in os.listdir(a.dir) if n.endswith(".zip") or n.startswith(".import")])

    def test_account_b_export_does_not_carry_account_a_private_flights(self):
        a = self.a
        got = entries(a.export(a.nora)[0])
        self.assertEqual(sorted(got), ["flights/%s.json" % self.oid("DAL9-2030-07-01", a.nora_u),
                                       "manifest.json"])
        self.assertEqual(json.loads(got["manifest.json"])["count"], 1)
        # The admin, who sees every flight, exports all three.
        self.assertEqual(len(entries(a.export(a.admin)[0])), 4)

    def test_export_is_get_only_and_needs_a_sign_in(self):
        a = self.a
        s, _ = a.call(a.olive, "POST", "/api/flights/export")
        self.assertEqual(s, 405)
        s, _ = a.call(None, "GET", "/api/flights/export")
        self.assertEqual(s, 401)
        s, _ = a.call(None, "POST", "/api/flights/import", make_zip([("manifest.json", manifest())]), headers=ZIP)
        self.assertIn(s, (401, 403))
        self.assertEqual(a.files(), sorted(["AAL101-2030-06-01.json",
                                            self.oid("DAL9-2030-07-01", a.nora_u) + ".json",
                                            self.oid("UAL5-2020-08-01", a.olive_u) + ".json"]))

    # -- round trip -----------------------------------------------------------

    def test_round_trip_into_a_fresh_instance_reproduces_the_history(self):
        a = self.a
        body, _ = a.export(a.admin)
        b = Instance().start(with_users=False)
        self.addCleanup(b.tearDown)
        self.assertEqual(b.files(), [])
        out = b.import_(b.admin, body)
        self.assertEqual(self.summary(out), {"added": 3, "skipped": 0, "rejected": 0, "ignored": 0})
        self.assertEqual(sorted((r["id"], r["outcome"]) for r in out["records"]),
                         [("AAL101-2030-06-01", "imported"), ("DAL9-2030-07-01", "imported"),
                          ("UAL5-2020-08-01", "imported")])
        me = b.ok(b.admin, "GET", "/api/me")
        me_id = (me.get("user") or me).get("id")
        src_ids = [n[:-5] for n in a.files()]
        self.assertEqual(b.files(), sorted(flights.owned_id(flights.base_id(f), me_id) + ".json"
                                           for f in src_ids))
        for fid in src_ids:
            base = flights.base_id(fid)
            src = self.stored(a, fid)
            dst = self.stored(b, flights.owned_id(base, me_id))
            src.pop("owner", None)
            self.assertEqual(dst.pop("owner"), me_id)
            self.assertEqual(dst.pop("id"), flights.owned_id(base, me_id))
            self.assertEqual(src.pop("id"), fid)
            self.assertEqual(dst.pop("source"), "import")
            src.pop("source", None)
            self.assertIsNone(dst.pop("trip"))      # only a trip sync links a record to a trip
            src.pop("trip")
            self.assertEqual(dst, src)          # record for record, apart from ownership
        # The trip flight's trip is not on B: it still shows, as the importer's.
        self.assertEqual(b.idents(b.admin), ["AAL101", "DAL9", "UAL5"])
        log = sorted(e["ident"] for e in b.ok(b.admin, "GET", "/api/flightlog")["flights"])
        self.assertEqual(log, ["AAL101", "DAL9", "UAL5"])
        # And B's own export carries the same records, now the importer's.
        again = entries(b.export(b.admin)[0])
        self.assertEqual(sorted(again), ["flights/%s.json" % n[:-5] for n in b.files()] + ["manifest.json"])
        for n in b.files():
            self.assertEqual(json.loads(again["flights/" + n]), {k: v for k, v in self.stored(b, n[:-5]).items()
                                                                 if k != "owner"})

    def test_imported_flights_belong_to_the_importer_only(self):
        a = self.a
        body, _ = a.export(a.olive)
        b = Instance().start()
        self.addCleanup(b.tearDown)
        b.import_(b.olive, body)
        self.assertEqual(b.idents(b.olive), ["AAL101", "UAL5"])
        self.assertEqual(b.idents(b.nora), [])

    def test_importing_the_same_zip_twice_adds_nothing_the_second_time(self):
        a = self.a
        body, _ = a.export(a.admin)
        b = Instance().start(with_users=False)
        self.addCleanup(b.tearDown)
        self.assertEqual(b.import_(b.admin, body)["added"], 3)
        before = {n: read(os.path.join(b.fs.dir, n)) for n in b.files()}
        out = b.import_(b.admin, body)
        self.assertEqual(self.summary(out), {"added": 0, "skipped": 3, "rejected": 0, "ignored": 0})
        self.assertEqual([r["outcome"] for r in out["records"]], ["duplicate"] * 3)
        after = {n: read(os.path.join(b.fs.dir, n)) for n in b.files()}
        self.assertEqual(before, after)

    def test_an_existing_record_is_never_overwritten(self):
        a = self.a
        # Olive's own trip flight (its sync record) and Nora's hand-added DL9.
        trip_path = os.path.join(a.fs.dir, "AAL101-2030-06-01.json")
        nora_path = os.path.join(a.fs.dir, self.oid("DAL9-2030-07-01", a.nora_u) + ".json")
        before = {p: read(p) for p in (trip_path, nora_path)}
        body = make_zip([("manifest.json", manifest()),
                         ("flights/AAL101-2030-06-01.json",
                          rec_bytes(record("AAL101", "2030-06-01", lookup_note="fictional imported note"))),
                         ("flights/DAL9-2030-07-01.json",
                          rec_bytes(record("DAL9", "2030-07-01", lookup_note="fictional imported note")))])
        out = a.import_(a.olive, body)
        self.assertEqual((out["added"], out["skipped"]), (1, 1))
        outcomes = {r["id"]: r["outcome"] for r in out["records"]}
        # Olive already sees AAL101 (her trip): a duplicate. DL9 is only
        # Nora's, so Olive is told nothing about it (audit L2): hers now too.
        self.assertEqual(outcomes, {"AAL101-2030-06-01": "duplicate", "DAL9-2030-07-01": "imported"})
        for p, raw in before.items():
            self.assertEqual(read(p), raw)
        self.assertTrue(os.path.isfile(os.path.join(a.fs.dir, self.oid("DAL9-2030-07-01", a.olive_u) + ".json")))
        # Even a damaged file at the importer's own id stays as it is.
        bad = os.path.join(a.fs.dir, self.oid("QQ1-2030-01-01", a.olive_u) + ".json")
        with open(bad, "w") as f:
            f.write("{not json")
        out = a.import_(a.olive, make_zip([("manifest.json", manifest()),
                                           ("flights/QQ1-2030-01-01.json", rec_bytes(record("QQ1", "2030-01-01")))]))
        self.assertEqual((out["added"], out["skipped"]), (0, 1))
        self.assertEqual(read(bad, "r"), "{not json")

    # -- validation -------------------------------------------------------------

    def test_invalid_records_are_rejected_and_other_entries_ignored(self):
        a = self.a
        no_date = record("BA1", "2030-02-02")
        del no_date["date"]
        body = make_zip([
            ("manifest.json", manifest()),
            ("flights/BA2-2030-02-02.json", rec_bytes(record("BA2", "2030-02-02"))),   # good
            ("flights/BA1-2030-02-02.json", rec_bytes(no_date)),                         # no date
            ("flights/BA3-2030-02-02.json", rec_bytes(record("BA4", "2030-02-02"))),   # id is not its name
            ("flights/BA5-2030-02-02.json", "{not json"),                                # does not parse
            ("flights/BA6-2030-02-02.json", "[1, 2]"),                                   # not an object
            ("flights/_usage.json", json.dumps({"count": 9})),                           # never a record
            ("README.txt", "fictional notes"),
            ("__MACOSX/flights/._BA2-2030-02-02.json", "junk"),
        ])
        out = a.import_(a.olive, body)
        self.assertEqual(self.summary(out), {"added": 1, "skipped": 0, "rejected": 4, "ignored": 3})
        ba2 = self.oid("BA2-2030-02-02", a.olive_u)
        self.assertIn(ba2 + ".json", a.files())
        self.assertEqual(a.fs.usage("2030-01-01")["count"], 3)   # the counter is untouched
        self.assertEqual(self.stored(a, ba2)["owner"], a.olive_u["id"])

    def test_trip_exports_and_non_zips_are_refused(self):
        a = self.a
        s, trip_zip, _ = a.call(a.olive, "GET", "/api/trips/%s/export" % self.slug, raw=True)
        self.assertEqual(s, 200)
        d = a.import_(a.olive, trip_zip, 400)
        self.assertIn("not a flights export", d["error"])
        d = a.import_(a.olive, b"this is not a zip", 400)
        self.assertIn("not a ZIP", d["error"])
        d = a.import_(a.olive, make_zip([("manifest.json", manifest(format="wanderlost-trip"))]), 400)
        self.assertIn("manifest", d["error"])
        d = a.import_(a.olive, make_zip([("manifest.json", manifest(version=99))]), 400)
        self.assertIn("version", d["error"])

    # -- safety: refused without writing anything ------------------------------

    def assert_refused(self, body, status):
        a = self.a
        before = a.files()
        d = a.import_(a.olive, body, status)
        self.assertTrue(d.get("error"))
        self.assertEqual(a.files(), before)
        self.assertNotIn("evil.json", os.listdir(a.dir))
        self.assertFalse(os.path.exists(os.path.join(os.path.dirname(a.dir), "evil.json")))
        self.assertFalse([n for n in os.listdir(a.dir) if n.startswith(".import")])
        return d

    def good(self):
        return ("flights/BA2-2030-02-02.json", rec_bytes(record("BA2", "2030-02-02")))

    def test_a_traversal_path_is_refused_without_partial_writes(self):
        for name in ("../evil.json", "flights/../../evil.json", "/evil.json", "flights\\..\\evil.json"):
            d = self.assert_refused(make_zip([("manifest.json", manifest()), self.good(),
                                              (name, rec_bytes(record()))]), 400)
            self.assertIn("refused", d["error"])
        self.assert_refused(make_zip([("manifest.json", manifest()), self.good(),
                                      (symlink_info("flights/UAL7-2030-01-01.json"), "/etc/passwd")]), 400)

    def test_a_ratio_bomb_is_refused_without_partial_writes(self):
        bomb = json.dumps(dict(record("UAL7", "2030-01-01"), pad=" " * (8 << 20)))
        d = self.assert_refused(make_zip([("manifest.json", manifest()), self.good(),
                                          ("flights/UAL7-2030-01-01.json", bomb)]), 413)
        self.assertIn("compressed", d["error"])

    def test_an_oversized_entry_is_refused_without_partial_writes(self):
        big = json.dumps(dict(record("UAL7", "2030-01-01"), pad=os.urandom(3000).hex()))
        with mock.patch.object(archive, "MAX_FLIGHT_JSON", 4000):
            d = self.assert_refused(make_zip([("manifest.json", manifest()), self.good(),
                                              ("flights/UAL7-2030-01-01.json", big)]), 413)
        self.assertIn("too large", d["error"])

    def test_the_total_limit_counts_real_bytes(self):
        # A lying header (declared sizes small) is still stopped while reading.
        path = os.path.join(self.a.dir, "probe.zip")
        with open(path, "wb") as f:
            f.write(make_zip([("manifest.json", manifest()), self.good(),
                              ("flights/UAL7-2030-01-01.json", rec_bytes(record("UAL7", "2030-01-01")))]))
        self.addCleanup(os.unlink, path)
        before = self.a.files()
        with self.assertRaises(StoreError) as cm:
            archive.import_flights(self.a.fs, path, "fictional-id", 700)
        self.assertEqual(cm.exception.status, 413)
        self.assertEqual(self.a.files(), before)

    def test_a_write_failure_part_way_takes_back_what_was_written(self):
        a = self.a
        body = make_zip([("manifest.json", manifest()), self.good(),
                         ("flights/BA3-2030-02-02.json", rec_bytes(record("BA3", "2030-02-02")))])
        real = flights.FlightStore.put
        calls = []

        def flaky(store, rec):
            calls.append(rec["id"])
            if len(calls) == 2:
                raise OSError("fictional disk error")
            return real(store, rec)
        before = a.files()
        with mock.patch.object(flights.FlightStore, "put", flaky):
            s, _ = a.call(a.olive, "POST", "/api/flights/import", body, headers=ZIP)
        self.assertEqual(s, 500)
        self.assertEqual(a.files(), before)


class FlightsPortabilityUiTests(unittest.TestCase):
    def test_the_flights_screen_has_both_buttons(self):
        with open(JS, encoding="utf-8") as f:
            js = f.read()
        self.assertIn("href: '/api/flights/export'", js)
        self.assertIn("api('POST', '/flights/import', file)", js)
        self.assertIn("'Export flights'", js)
        self.assertIn("'Import flights…'", js)
        self.assertRegex(js, re.compile(r"list, note, portabilityRow\("))


if __name__ == "__main__":
    unittest.main()
