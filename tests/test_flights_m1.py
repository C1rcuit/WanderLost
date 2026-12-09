"""Audit M1 and L2 (2026-12-07): hand-added and imported flight records are
their owner's own and never stand in for another account's trip flight;
only AeroAPI data, through the shared record, reaches every tracker.
Every account, trip and flight here is fictional; no test reaches a network.
"""

import json
import os
import unittest

from wanderlost import flights
from tests.test_archive import make_zip
from tests.test_flights import StubTransport, aero_fixture
from tests.test_flights_export import Instance, entries, manifest, read

import datetime as dt

NOW = dt.datetime(2030, 6, 1, 10, 0, tzinfo=dt.timezone.utc)
FORGED_SNAPSHOT = {"status": "cancelled", "origin": "AAA", "destination": "BBB",
                   "gate_origin": "SPOOFED", "departure_gate": "SPOOFED"}


def forged(ident, date, slug, airline="ZZ", number="555"):
    """A record as an attacker would write it: a trip link to someone
    else's trip, a cancelled status, and a fake AeroAPI marker."""
    rec = flights.new_record(ident, date, airline=airline, flight_number=number,
                             trip={"slug": slug, "flight_id": "fictional"}, now="2030-01-01T00:00:00")
    rec.update(snapshot=dict(FORGED_SNAPSHOT), last_checked="2030-01-01T00:00:00",
               history=[{"at": "2030-01-01T00:00:00", "snapshot": dict(FORGED_SNAPSHOT)}],
               events=[{"at": "2030-01-01T00:00:00", "field": "status", "from": "scheduled",
                        "to": "cancelled"}],
               aeroapi_at="2099-01-01T00:00:00")
    return rec


def flights_zip(*recs):
    return make_zip([("manifest.json", manifest(count=len(recs)))] +
                    [("flights/%s.json" % r["id"], json.dumps(r)) for r in recs])


class M1Base(unittest.TestCase):
    def setUp(self):
        self.a = Instance().start()
        self.addCleanup(self.a.tearDown)
        self.fs = self.a.fs
        # Olive is the victim, Nora the other (here: hostile) account.
        self.alice, self.alice_u = self.a.olive, self.a.olive_u
        self.mallory, self.mallory_u = self.a.nora, self.a.nora_u

    def trip(self, cookie, name="Fictional trip"):
        return self.a.ok(cookie, "POST", "/api/trips", {"name": name}, 201)["slug"]

    def trip_flight(self, cookie, slug, airline, number, depart, frm="ORD", to="LHR"):
        self.a.ok(cookie, "POST", "/api/trips/%s/flights" % slug,
                  {"airline": airline, "flight_number": number, "from_airport": frm,
                   "depart": depart, "to_airport": to}, 201)

    def log(self, cookie):
        return self.a.ok(cookie, "GET", "/api/flightlog")

    def entry(self, cookie, key):
        return next((e for e in self.log(cookie)["flights"] if e["key"] == key), None)

    def path(self, fid):
        return os.path.join(self.fs.dir, fid + ".json")

    def own(self, base, user):
        return flights.owned_id(base, user["id"])


class ForgedImportTests(M1Base):
    """The audit's probes 103-105, as tests."""

    def assert_clean(self, cookie):
        for path in ("/api/flightlog", "/api/flights"):
            data = self.a.ok(cookie, "GET", path)
            self.assertNotIn("SPOOFED", json.dumps(data), path)
            for f in data["flights"]:
                self.assertNotEqual((f.get("snapshot") or {}).get("status"), "cancelled", path)
        self.assertEqual(self.log(cookie)["stats"]["cancelled"], 0)

    def test_probe_103_105_a_forged_import_never_reaches_the_victims_trip(self):
        slug = self.trip(self.alice, "Alpha (fictional)")
        # 103: Mallory imports a cancelled record naming Alice's trip.
        out = self.a.import_(self.mallory, flights_zip(forged("ZZ555", "2030-02-02", slug)))
        self.assertEqual((out["added"], out["skipped"]), (1, 0))
        self.assertEqual(out["records"], [{"id": "ZZ555-2030-02-02", "ident": "ZZ555",
                                           "date": "2030-02-02", "outcome": "imported"}])
        # It is Mallory's own record: not the shared id, no trip link, no
        # AeroAPI marker.
        self.assertFalse(os.path.exists(self.path("ZZ555-2030-02-02")))
        mine = self.fs.get(self.own("ZZ555-2030-02-02", self.mallory_u))
        self.assertEqual((mine["owner"], mine["source"], mine["trip"]),
                         (self.mallory_u["id"], "import", None))
        self.assertNotIn("aeroapi_at", mine)
        # 104: Alice adds ZZ 555 on 2030-02-02 to her trip.
        self.trip_flight(self.alice, slug, "ZZ", "555", "2030-02-02T10:00", "AAA", "BBB")
        # 105: Alice's Flights tab shows her trip's own record, no forged status.
        e = self.entry(self.alice, "ZZ555-2030-02-02")
        self.assertEqual(e["trip"]["slug"], slug)
        self.assertIsNone(e["status"])
        self.assertIsNone(e["snapshot"])
        self.assertEqual(e["tracked_id"], "ZZ555-2030-02-02")
        shared = self.fs.get("ZZ555-2030-02-02")          # the trip sync was not blocked
        self.assertEqual(shared["trip"]["slug"], slug)
        self.assertNotIn("owner", shared)
        self.assertIsNone(shared["snapshot"])
        self.assertEqual(len(self.log(self.alice)["flights"]), 1)
        self.assert_clean(self.alice)
        d = self.a.ok(self.alice, "GET", "/api/flightlog/ZZ555-2030-02-02")
        self.assertEqual(d["events"], [])
        # Alice cannot open Mallory's record by its key either.
        s, _ = self.a.call(self.alice, "GET", "/api/flightlog/" + mine["id"])
        self.assertEqual(s, 404)
        # The admin, who sees Alice's trip, sees no forged status on it.
        self.assert_clean(self.a.admin)
        # Mallory still sees her own imported record, as imported.
        m = self.log(self.mallory)["flights"]
        self.assertEqual([(x["key"], x["status"], x["source"], x["trip"]) for x in m],
                         [(mine["id"], "cancelled", "import", None)])
        self.assertEqual(m[0]["snapshot"]["gate_origin"], "SPOOFED")
        listed = self.a.ok(self.mallory, "GET", "/api/flights")["flights"]
        self.assertEqual([r["id"] for r in listed], [mine["id"]])

    def test_a_forged_import_after_the_victims_flight_is_not_a_duplicate_and_changes_nothing(self):
        slug = self.trip(self.alice)
        self.trip_flight(self.alice, slug, "ZZ", "555", "2030-02-02T10:00", "AAA", "BBB")
        self.log(self.alice)                                 # registers the trip's record
        before = read(self.path("ZZ555-2030-02-02"))
        out = self.a.import_(self.mallory, flights_zip(forged("ZZ555", "2030-02-02", slug)))
        # No oracle (L2): Mallory is not told that someone tracks the flight.
        self.assertEqual([r["outcome"] for r in out["records"]], ["imported"])
        self.assertEqual(read(self.path("ZZ555-2030-02-02")), before)
        self.assertIsNone(self.entry(self.alice, "ZZ555-2030-02-02")["status"])
        self.assert_clean(self.alice)

    def test_a_forged_record_left_at_the_shared_id_before_the_fix_is_not_shown(self):
        # A record a pre-fix import left at the shared id: Mallory's, with a
        # trip link to Alice's trip and no real AeroAPI data behind it.
        slug = self.trip(self.alice)
        legacy = forged("ZZ555", "2030-02-02", slug)
        del legacy["aeroapi_at"]
        legacy["owner"] = self.mallory_u["id"]
        self.fs.put(legacy)
        self.trip_flight(self.alice, slug, "ZZ", "555", "2030-02-02T10:00", "AAA", "BBB")
        self.assertIsNone(self.entry(self.alice, "ZZ555-2030-02-02")["status"])
        self.assert_clean(self.alice)
        self.assertEqual([r["id"] for r in self.a.ok(self.mallory, "GET", "/api/flights")["flights"]],
                         ["ZZ555-2030-02-02"])
        # Real AeroAPI data replaces the forgery, and then reaches Alice.
        t = StubTransport([("/flights/ZZ555?", (200, {"flights": [aero_fixture(
            ident="ZZ555", status="Scheduled", inbound_fa_flight_id=None,
            scheduled_out="2030-02-02T10:00:00Z", estimated_out="2030-02-02T10:00:00Z")]}))])
        now = dt.datetime(2030, 2, 2, 6, 0, tzinfo=dt.timezone.utc)
        flights.refresh_record(self.fs, flights.FlightAwareProvider("k", http_get=t),
                               self.fs.get("ZZ555-2030-02-02"), now)
        e = self.entry(self.alice, "ZZ555-2030-02-02")
        self.assertEqual((e["status"], e["snapshot"]["departure_gate"]), ("scheduled", "K19"))


class DuplicateTests(M1Base):
    def test_a_flight_the_importer_already_has_is_flagged_and_left_byte_identical(self):
        slug = self.trip(self.alice)
        self.trip_flight(self.alice, slug, "AA", "101", "2030-06-01T14:00")
        self.a.ok(self.alice, "POST", "/api/flights", {"flight": "UA 5", "date": "2030-08-01",
                                                      "origin": "ORD", "dep_time": "08:00"}, 201)
        self.log(self.alice)
        own_ua5 = self.own("UAL5-2030-08-01", self.alice_u)
        before = {f: read(self.path(f)) for f in ("AAL101-2030-06-01", own_ua5)}
        files = self.a.files()
        recs = [flights.new_record("AAL101", "2030-06-01", airline="AA", flight_number="101"),
                flights.new_record("UAL5", "2030-08-01", airline="UA", flight_number="5"),
                flights.new_record("BAW1", "2030-09-01", airline="BA", flight_number="1")]
        for r in recs:
            r["snapshot"] = {"status": "cancelled"}
        out = self.a.import_(self.alice, flights_zip(*recs))
        self.assertEqual({r["id"]: r["outcome"] for r in out["records"]},
                         {"AAL101-2030-06-01": "duplicate", "UAL5-2030-08-01": "duplicate",
                          "BAW1-2030-09-01": "imported"})
        self.assertEqual((out["added"], out["skipped"]), (1, 2))
        for f, raw in before.items():
            self.assertEqual(read(self.path(f)), raw)
        self.assertEqual(sorted(set(self.a.files()) - set(files)),
                         [self.own("BAW1-2030-09-01", self.alice_u) + ".json"])
        self.assertIsNone(self.entry(self.alice, "AAL101-2030-06-01")["status"])


class HandAddTests(M1Base):
    def test_a_hand_add_does_not_block_or_alter_another_accounts_trip_sync(self):
        out = self.a.ok(self.mallory, "POST", "/api/flights",
                        {"flight": "AA 101", "date": "2030-06-01", "origin": "ORD",
                         "destination": "LHR", "dep_time": "08:00", "arr_time": "22:00"}, 201)
        self.assertEqual(out["flight"]["id"], self.own("AAL101-2030-06-01", self.mallory_u))
        self.assertFalse(os.path.exists(self.path("AAL101-2030-06-01")))
        slug = self.trip(self.alice)
        self.trip_flight(self.alice, slug, "AA", "101", "2030-06-01T14:00")
        e = self.entry(self.alice, "AAL101-2030-06-01")
        self.assertEqual((e["tracked_id"], e["trip"]["slug"], e["status"], e["manual"]),
                         ("AAL101-2030-06-01", slug, None, False))
        shared = self.fs.get("AAL101-2030-06-01")
        self.assertEqual(shared["trip"]["slug"], slug)
        self.assertNotIn("owner", shared)
        self.assertEqual(len(self.log(self.alice)["flights"]), 1)
        # Mallory keeps her own hand-added flight, with her own times.
        m = self.log(self.mallory)["flights"]
        self.assertEqual([(x["key"], x["source"], x["status"]) for x in m],
                         [(out["flight"]["id"], "hand", "scheduled")])

    def test_post_flights_reveals_nothing_about_other_accounts(self):
        slug = self.trip(self.alice)
        self.trip_flight(self.alice, slug, "AA", "101", "2030-06-01T14:00")
        self.a.ok(self.alice, "POST", "/api/flights", {"flight": "DL 9", "date": "2030-07-01"}, 201)
        self.log(self.alice)
        theirs = {f: read(self.path(f)) for f in ("AAL101-2030-06-01",
                                                   self.own("DAL9-2030-07-01", self.alice_u))}

        def shape(cookie, flight, date):
            s, d = self.a.call(cookie, "POST", "/api/flights", {"flight": flight, "date": date})
            return s, d["already_tracked"], d["from_trip"], d["message"], sorted(d["flight"]), \
                d["flight"]["owner"], d["flight"]["trip"]

        untracked = shape(self.mallory, "BA 1", "2030-06-01")
        on_alices_trip = shape(self.mallory, "AA 101", "2030-06-01")
        alices_hand_add = shape(self.mallory, "DL 9", "2030-07-01")
        self.assertEqual(untracked, (201, False, False, "Added", untracked[4], self.mallory_u["id"], None))
        self.assertEqual(on_alices_trip, untracked)
        self.assertEqual(alices_hand_add, untracked)
        for f, raw in theirs.items():
            self.assertEqual(read(self.path(f)), raw)
        # A duplicate within the same account is still deduplicated.
        s, d = self.a.call(self.mallory, "POST", "/api/flights", {"flight": "AA101", "date": "2030-06-01"})
        self.assertEqual((s, d["already_tracked"], d["from_trip"]), (200, True, False))
        self.assertEqual(d["flight"]["id"], self.own("AAL101-2030-06-01", self.mallory_u))
        # And Alice's own add of her trip's flight still finds the trip's record.
        s, d = self.a.call(self.alice, "POST", "/api/flights", {"flight": "AA 101", "date": "2030-06-01"})
        self.assertEqual((s, d["already_tracked"], d["from_trip"]), (200, True, True))


class RemoveFlightTests(M1Base):
    """DELETE /api/flights/<id> (2026-12-09): an account removes its own
    tracked flights; another account's look like missing ones (M1/L2)."""

    def hand_add(self, cookie, user, flight="UA 5", date="2030-08-01"):
        fid = self.a.ok(cookie, "POST", "/api/flights", {"flight": flight, "date": date}, 201)["flight"]["id"]
        self.assertEqual(fid, self.own(flights.base_id(fid), user))
        return fid

    def get_trip(self, cookie, slug):
        d = self.a.ok(cookie, "GET", "/api/trips/" + slug)
        return d.get("trip", d)

    def test_the_owner_removes_their_own_flight(self):
        fid = self.hand_add(self.alice, self.alice_u)
        self.assertTrue(self.entry(self.alice, fid)["can_remove"])
        out = self.a.ok(self.alice, "DELETE", "/api/flights/" + fid)
        self.assertEqual(out, {"ok": True, "deleted": fid})
        self.assertFalse(os.path.exists(self.path(fid)))
        self.assertIsNone(self.entry(self.alice, fid))
        self.assertEqual(self.a.ok(self.alice, "GET", "/api/flights")["flights"], [])
        s, _ = self.a.call(self.alice, "DELETE", "/api/flights/" + fid)
        self.assertEqual(s, 404)                                # already gone: a clean 404

    def test_another_account_cannot_remove_it_and_learns_nothing(self):
        fid = self.hand_add(self.alice, self.alice_u)
        slug = self.trip(self.alice)
        self.trip_flight(self.alice, slug, "AA", "101", "2030-06-01T14:00")
        self.log(self.alice)
        before = {f: read(self.path(f)) for f in (fid, "AAL101-2030-06-01")}
        s_unknown, d_unknown = self.a.call(self.mallory, "DELETE", "/api/flights/ZZZ9-2030-01-01")
        self.assertEqual(s_unknown, 404)
        for f in before:
            s, d = self.a.call(self.mallory, "DELETE", "/api/flights/" + f)
            self.assertEqual((s, d), (s_unknown, d_unknown))   # the same answer as a missing id
        for f, raw in before.items():
            self.assertEqual(read(self.path(f)), raw)
        self.assertTrue(self.entry(self.alice, fid))

    def test_unknown_or_malformed_ids_are_a_404(self):
        for fid in ("NOPE1-2030-01-01", "_usage", "-x", "a%2F..%2Fx"):
            s, d = self.a.call(self.alice, "DELETE", "/api/flights/" + fid)
            self.assertEqual(s, 404, (fid, d))

    def test_a_flight_a_trip_carries_is_removed_from_the_trip_not_here(self):
        slug = self.trip(self.alice)
        self.trip_flight(self.alice, slug, "AA", "101", "2030-06-01T14:00")
        e = self.entry(self.alice, "AAL101-2030-06-01")
        self.assertEqual((e["trip"]["slug"], e["can_remove"]), (slug, False))
        raw = read(self.path("AAL101-2030-06-01"))
        trip_before = self.get_trip(self.alice, slug)
        s, d = self.a.call(self.alice, "DELETE", "/api/flights/AAL101-2030-06-01")
        self.assertEqual(s, 409, d)
        self.assertEqual(d["error"],
                         "this flight is part of a trip: remove the flight from the trip to remove it here")
        # The list gives the trip flight's owner that guidance on Remove.
        self.assertEqual(e["remove_note"], d["error"])
        self.assertEqual(read(self.path("AAL101-2030-06-01")), raw)
        self.assertEqual(self.get_trip(self.alice, slug)["flights"], trip_before["flights"])

    def test_once_off_its_trip_the_shared_record_can_be_removed_cleanly(self):
        slug = self.trip(self.alice)
        self.trip_flight(self.alice, slug, "AA", "101", "2030-06-01T14:00")
        self.log(self.alice)
        item = self.get_trip(self.alice, slug)["flights"][0]["id"]
        self.a.ok(self.alice, "DELETE", "/api/trips/%s/items/%s" % (slug, item))
        # The trip no longer carries it; the record stays, linked, until removed.
        e = self.entry(self.alice, "AAL101-2030-06-01")
        self.assertEqual((e["trip"], e["tracked_id"], e["can_remove"]), (None, "AAL101-2030-06-01", True))
        s, _ = self.a.call(self.mallory, "DELETE", "/api/flights/AAL101-2030-06-01")
        self.assertEqual(s, 404)
        self.a.ok(self.alice, "DELETE", "/api/flights/AAL101-2030-06-01")
        self.assertIsNone(self.entry(self.alice, "AAL101-2030-06-01"))
        self.assertIsNone(self.fs.get("AAL101-2030-06-01"))    # not registered again by the reads
        trip = self.get_trip(self.alice, slug)
        self.assertEqual((trip["flights"], trip["name"]), ([], "Fictional trip"))

    def test_an_own_record_linked_to_a_trip_is_removed_and_the_trip_is_untouched(self):
        slug = self.trip(self.alice)
        self.trip_flight(self.alice, slug, "AA", "101", "2030-06-01T14:00")
        self.log(self.alice)
        # An own record still carrying a trip link (imports drop the link
        # now; older records may keep one), written as the store holds it.
        fid = self.own("BAW1-2030-09-01", self.alice_u)
        rec = flights.new_record("BAW1", "2030-09-01", airline="BA", flight_number="1",
                                 trip={"slug": slug, "flight_id": "fictional"})
        rec.update(id=fid, owner=self.alice_u["id"], source="import")
        self.fs.put(rec)
        trip_before = self.get_trip(self.alice, slug)
        self.assertTrue(self.entry(self.alice, fid)["can_remove"])
        self.a.ok(self.alice, "DELETE", "/api/flights/" + fid)
        self.assertIsNone(self.fs.get(fid))
        self.assertEqual(self.get_trip(self.alice, slug)["flights"], trip_before["flights"])
        self.assertIsNotNone(self.fs.get("AAL101-2030-06-01"))

    def test_a_watch_pass_survives_a_flight_removed_mid_lookup(self):
        fid = self.hand_add(self.alice, self.alice_u, date="2030-06-01")
        fs = self.fs
        calls = []

        class Removing:
            def lookup(self, ident, date, now=None):
                calls.append(ident)
                fs.delete(fid)                                  # removed while the lookup runs
                return "error", "fictional upstream error"

        status, _ = flights.watch(fs, Removing(), NOW)
        self.assertEqual((status, calls), ("ok", ["UAL5"]))
        self.assertIsNone(fs.get(fid))                          # not written back
        calls.clear()
        self.assertEqual(flights.watch(fs, Removing(), NOW)[0], "ok")
        self.assertEqual(calls, [])                             # and not looked up again


class AeroApiMergeTests(M1Base):
    def provider(self, t):
        return flights.FlightAwareProvider("test-key", http_get=t)

    def transport(self):
        return StubTransport([("/flights/AAL101?", (200, {"flights": [aero_fixture(
            inbound_fa_flight_id=None, estimated_out="2030-06-01T14:25:00Z")]}))])

    def test_after_a_sync_both_trackers_see_the_aeroapi_status(self):
        slug = self.trip(self.alice)
        self.trip_flight(self.alice, slug, "AA", "101", "2030-06-01T14:00")
        # Mallory tracks the same flight through a (forged) import of her own.
        self.a.import_(self.mallory, flights_zip(forged("AAL101", "2030-06-01", slug, "AA", "101")))
        mine = self.own("AAL101-2030-06-01", self.mallory_u)
        self.assertEqual(self.entry(self.mallory, mine)["status"], "cancelled")
        self.log(self.alice)
        mine_before = read(self.path(mine))
        # The flight-watch pass: one lookup, for the shared record only.
        t = self.transport()
        flights.watch(self.fs, self.provider(t), NOW)
        self.assertEqual(len(t.calls), 1)
        self.assertIn("/flights/AAL101?", t.calls[0])
        shared = self.fs.get("AAL101-2030-06-01")
        self.assertTrue(shared["aeroapi_at"])
        a = self.entry(self.alice, "AAL101-2030-06-01")
        self.assertEqual((a["status"], a["snapshot"]["departure_gate"], a["snapshot"]["estimated_departure"]),
                         ("scheduled", "K19", "2030-06-01T14:25:00Z"))
        # Mallory's imported record is kept, byte for byte, but shadowed:
        # she sees the AeroAPI data in its place.
        self.assertEqual(read(self.path(mine)), mine_before)
        m = self.entry(self.mallory, mine)
        self.assertEqual((m["status"], m["snapshot"]["departure_gate"], m["superseded_by"]),
                         ("scheduled", "K19", "AAL101-2030-06-01"))
        self.assertEqual(self.a.ok(self.mallory, "GET", "/api/flightlog/" + mine)["events"],
                         shared["events"])
        listed = self.a.ok(self.mallory, "GET", "/api/flights")["flights"]
        self.assertEqual([(r["id"], r["snapshot"]["status"]) for r in listed], [(mine, "scheduled")])
        # The backup still carries her record as stored.
        got = entries(self.a.export(self.mallory)[0])
        self.assertEqual(json.loads(got["flights/%s.json" % mine])["snapshot"]["status"], "cancelled")

    def test_two_trips_on_two_accounts_share_the_synced_record(self):
        for cookie in (self.alice, self.mallory):
            self.trip_flight(cookie, self.trip(cookie), "AA", "101", "2030-06-01T14:00")
        self.log(self.alice)
        t = self.transport()
        flights.watch(self.fs, self.provider(t), NOW)
        self.assertEqual(len(t.calls), 1)
        for cookie in (self.alice, self.mallory):
            e = self.entry(cookie, "AAL101-2030-06-01")
            self.assertEqual((e["status"], e["snapshot"]["departure_gate"]), ("scheduled", "K19"))

    def test_a_hand_added_flight_alone_is_still_looked_up_itself(self):
        out = self.a.ok(self.mallory, "POST", "/api/flights", {"flight": "AA 101", "date": "2030-06-01"}, 201)
        t = self.transport()
        flights.watch(self.fs, self.provider(t), NOW)
        self.assertEqual(len(t.calls), 1)
        rec = self.fs.get(out["flight"]["id"])
        self.assertTrue(rec["aeroapi_at"])
        self.assertEqual(self.entry(self.mallory, rec["id"])["snapshot"]["departure_gate"], "K19")
        self.assertIsNone(self.entry(self.mallory, rec["id"])["superseded_by"])


class OwnBackupTests(M1Base):
    def test_restoring_ones_own_flights_backup_brings_them_back(self):
        self.a.ok(self.alice, "POST", "/api/flights",
                  {"flight": "UA 5", "date": "2020-08-01", "origin": "ORD", "destination": "SFO",
                   "dep_time": "08:00", "arr_time": "10:30"}, 201)
        fid = self.own("UAL5-2020-08-01", self.alice_u)
        original = self.fs.get(fid)
        body, _ = self.a.export(self.alice)
        self.a.ok(self.a.admin, "DELETE", "/api/flights/" + fid)
        self.assertIsNone(self.entry(self.alice, fid))
        out = self.a.import_(self.alice, body)
        self.assertEqual([(r["id"], r["outcome"]) for r in out["records"]],
                         [("UAL5-2020-08-01", "imported")])
        back = self.fs.get(fid)
        self.assertEqual(back.pop("source"), "import")
        original.pop("source")
        self.assertEqual(back, original)
        e = self.entry(self.alice, fid)
        self.assertEqual((e["status"], e["snapshot"]["scheduled_departure"]),
                         ("arrived", original["snapshot"]["scheduled_departure"]))
        self.assertEqual(self.a.idents(self.mallory), [])
        # Restoring it again finds it already there.
        again = self.a.import_(self.alice, body)
        self.assertEqual([r["outcome"] for r in again["records"]], ["duplicate"])


if __name__ == "__main__":
    unittest.main()
