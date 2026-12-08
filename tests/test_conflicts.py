"""Record versions and conflict handling (U3).

Two fictional people, Ada (admin, owns the trip) and Grace (editor), save
the same records one after the other, each from a copy loaded earlier: the
interleavings a real race produces, driven through the server and the store
directly (no threads racing). Nothing here touches the network."""

import json
import os
import shutil
import tempfile
import threading
import unittest

from tests.test_accounts import AccountsBase
from tests.test_live import GJS, JS, read_js, run_js
from wanderlost import store as S


class MergeUnitTests(unittest.TestCase):
    """merge_save on its own: theirs = the stored record, mine = the save."""

    def stored(self, **kw):
        e = S.blank("entry")
        e.update(kw)
        return e

    def test_disjoint_fields_merge(self):
        stored = self.stored(title="Grace's title", notes="")
        apply, from_theirs, clashes = S.merge_save(
            "entry", stored, {"title": "Old", "notes": "Ada's note"}, {"title": "Old", "notes": ""})
        self.assertEqual(apply, {"notes": "Ada's note"})
        self.assertEqual(from_theirs, ["title"])
        self.assertEqual(clashes, [])

    def test_same_field_different_values_clash(self):
        stored = self.stored(title="Grace's title")
        _, _, clashes = S.merge_save("entry", stored, {"title": "Ada's title"}, {"title": "Old"})
        self.assertEqual(clashes, ["title"])

    def test_both_to_the_same_value_merges(self):
        stored = self.stored(title="Same")
        apply, from_theirs, clashes = S.merge_save("entry", stored, {"title": "Same"}, {"title": "Old"})
        self.assertEqual((apply, from_theirs, clashes), ({"title": "Same"}, [], []))

    def test_no_base_means_a_difference_clashes(self):
        stored = self.stored(title="Grace's title", notes="n")
        apply, _, clashes = S.merge_save("entry", stored, {"title": "Ada's", "notes": "n"}, None)
        self.assertEqual(clashes, ["title"])
        self.assertEqual(apply, {"notes": "n"})  # unchanged fields are never a clash

    def test_values_compare_as_stored(self):
        x = S.blank("expense")
        x.update(amount=84.5, label="Ferry (changed)")
        apply, from_theirs, clashes = S.merge_save(
            "expense", x, {"amount": "84.50", "label": "Ferry"}, {"amount": 84.5, "label": "Ferry"})
        self.assertEqual((clashes, from_theirs), ([], ["label"]))
        self.assertEqual(apply, {"amount": "84.50"})

    def test_log_base_wins_over_the_claimed_base(self):
        stored = self.stored(title="B")
        # The client claims it loaded "B" (wrong); the log says "A".
        apply, from_theirs, _ = S.merge_save("entry", stored, {"title": "A"}, {"title": "B"}, log_base={"title": "A"})
        self.assertEqual((apply, from_theirs), ({}, ["title"]))


class LogBaseTests(unittest.TestCase):
    def line(self, v, field, old, new, rid="e-1"):
        return {"action": "update", "record_id": rid, "version": v, "field": field, "old": old, "new": new}

    def test_complete_chain(self):
        stored = {"version": 3, "title": "C", "notes": "x"}
        lines = [self.line(2, "title", "A", "B"),
                 {"action": "update", "record_id": "e-1", "version": 3, "field": None,
                  "old": {"title": "B", "notes": ""}, "new": {"title": "C", "notes": "x"}}]
        self.assertEqual(S.log_base_values(lines, "e-1", 1, stored, "entry"), {"title": "A", "notes": ""})
        self.assertEqual(S.log_base_values(lines, "e-1", 2, stored, "entry"), {"title": "B", "notes": ""})
        self.assertEqual(S.log_base_values(lines, "e-1", 3, stored, "entry"), {})

    def test_a_gap_or_a_different_history_says_nothing(self):
        stored = {"version": 3, "title": "C"}
        self.assertEqual(S.log_base_values([self.line(3, "title", "B", "C")], "e-1", 1, stored, "entry"), {})
        lines = [self.line(2, "title", "A", "B"), self.line(3, "title", "B", "Z")]  # file says C
        self.assertEqual(S.log_base_values(lines, "e-1", 1, stored, "entry"), {})
        other = [self.line(2, "title", "A", "B", rid="e-2"), self.line(3, "title", "B", "C", rid="e-2")]
        self.assertEqual(S.log_base_values(other, "e-1", 1, stored, "entry"), {})

    def test_clipped_values_are_not_used(self):
        long = "x" * S.ACTIVITY_MAX_VALUE + "…"
        stored = {"version": 2, "notes": "short"}
        self.assertEqual(S.log_base_values([self.line(2, "notes", long, "short")], "e-1", 1, stored, "entry"), {})


class StoreVersionTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="wanderlost-test-")
        self.store = S.Store(self.dir)
        self.slug = self.store.create_trip({"name": "Fictional versions"}, owner_id="u-ada")["slug"]

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def path(self):
        return os.path.join(self.dir, "trips", self.slug, "trip.json")

    def disk(self):
        with open(self.path()) as f:
            return json.load(f)

    def add_day(self, by="u-ada"):
        def add(t):
            d = S.blank("day")
            t["days"].append(d)
            return d
        return self.store.mutate(self.slug, add, by=by)[1]

    def test_create_edit_and_noop_stamps(self):
        trip = self.store.load(self.slug)
        self.assertEqual((trip["record_version"], trip["updated_by"], trip["version"]), (1, "u-ada", 1))
        day = self.add_day()
        self.assertEqual((day["version"], day["updated_by"]), (1, "u-ada"))
        self.assertEqual(self.disk()["record_version"], 1)  # adding a day is not a trip-field change

        def edit(t):
            t["days"][0]["title"] = "Arrival"
        t, _ = self.store.mutate(self.slug, edit, by="u-grace")
        self.assertEqual((t["days"][0]["version"], t["days"][0]["updated_by"]), (2, "u-grace"))
        t, _ = self.store.mutate(self.slug, lambda t: None, by="u-ada")
        self.assertEqual(t["days"][0]["version"], 2)  # nothing changed, nothing stamped
        self.assertEqual(self.disk()["version"], S.FORMAT_VERSION)  # the file format version is untouched

    def test_lazy_migration_of_an_unversioned_record(self):
        raw = self.disk()
        for k in ("record_version", "updated_by", "updated_at"):
            raw.pop(k)
        # Complete records, as the app wrote them before U3, minus the stamps.
        day, entry = S.blank("day"), S.blank("entry")
        day.update(id="d-old", date="2030-05-01", title="Before U3", entries=[entry])
        entry.update(id="e-old", title="Fictional museum")
        raw["days"] = [day]
        with open(self.path(), "w") as f:
            json.dump(raw, f)
        before = os.path.getmtime(self.path())
        trip = self.store.load(self.slug)
        self.assertNotIn("version", trip["days"][0])     # loading stamps nothing
        self.assertEqual(S.rec_version("day", trip["days"][0]), 0)
        self.assertEqual(os.path.getmtime(self.path()), before)

        def edit(t):
            t["days"][0]["entries"][0]["title"] = "Fictional gallery"
        t, _ = self.store.mutate(self.slug, edit, by="u-ada")
        e = t["days"][0]["entries"][0]
        self.assertEqual((e["version"], e["updated_by"]), (1, "u-ada"))
        self.assertNotIn("version", t["days"][0])        # only the saved record migrates
        self.assertNotIn("record_version", t)

    def test_duplicated_day_starts_at_version_one(self):
        day = self.add_day()
        self.store.mutate(self.slug, lambda t: t["days"][0].update(title="x"), by="u-ada")
        trip, copy = self.store.duplicate_day(self.slug, day["id"], by="u-grace")
        self.assertEqual(trip["days"][0]["version"], 2)
        self.assertEqual((copy["version"], copy["updated_by"]), (1, "u-grace"))

    def test_two_users_interleaved_through_the_store(self):
        day = self.add_day()
        ada_copy = self.store.load(self.slug)["days"][0]
        grace_copy = self.store.load(self.slug)["days"][0]

        def save(copy, fields, by):
            def fn(t):
                _, obj, _, _ = S.find(t, day["id"])
                apply, report = self.store.check_save(self.slug, "day", obj, fields, S.rec_version("day", copy),
                                                      {k: copy[k] for k in fields})
                S.apply_fields("day", obj, apply)
                return report
            return self.store.mutate(self.slug, fn, by=by)

        _, report = save(grace_copy, {"title": "Grace's arrival", "notes": ""}, "u-grace")
        self.assertIsNone(report)
        trip, report = save(ada_copy, {"title": "", "notes": "Ada's note"}, "u-ada")
        self.assertEqual(report["from_theirs"], ["title"])
        self.assertEqual((trip["days"][0]["title"], trip["days"][0]["notes"]), ("Grace's arrival", "Ada's note"))
        with self.assertRaises(S.ConflictError) as cm:
            save(grace_copy, {"title": "", "notes": "Grace's note"}, "u-grace")   # still at version 1
        info = cm.exception.info
        self.assertEqual([c["field"] for c in info["clashes"]], ["notes"])
        self.assertEqual(self.disk()["days"][0]["notes"], "Ada's note")

    def test_trip_locks_are_per_trip(self):
        other = self.store.create_trip({"name": "Fictional other"}, owner_id="u-ada")["slug"]
        self.assertIs(self.store.trip_lock(self.slug), self.store.trip_lock(self.slug))
        self.assertIsNot(self.store.trip_lock(self.slug), self.store.trip_lock(other))
        done = threading.Event()
        with self.store.trip_lock(self.slug):  # one trip mid-save...
            t = threading.Thread(target=lambda: (self.store.mutate(other, lambda t: t.update(notes="n")), done.set()))
            t.start()
            t.join(5)
            self.assertTrue(done.is_set())     # ...does not hold up a save to another


class ConflictApiTests(AccountsBase):
    """Ada owns the trip; Grace edits it. Both use the real HTTP API."""

    def setUp(self):
        super().setUp()
        self.ada = self.bootstrap()
        self.ada_id = self.ok(self.ada, "GET", "/api/me")["user"]["id"]
        self.grace, self.grace_u = self.add_user(self.ada, "fictional-grace")
        self.slug = self.ok(self.ada, "POST", "/api/trips", {"name": "Fictional shared trip"}, 201)["slug"]
        self.ok(self.ada, "PUT", self.t("/access"), {"user_id": self.grace_u["id"], "role": "editor"})
        self.day = self.ok(self.ada, "POST", self.t("/days"), {"title": "Arrival"}, 201)["item"]
        self.entry = self.ok(self.ada, "POST", self.t("/days/%s/entries" % self.day["id"]),
                             {"title": "Old title", "notes": ""}, 201)["item"]

    def t(self, rest=""):
        return "/api/trips/" + self.slug + rest

    def item(self, oid):
        return "/api/trips/%s/items/%s" % (self.slug, oid)

    def disk(self):
        with open(os.path.join(self.dir, "trips", self.slug, "trip.json")) as f:
            return json.load(f)

    def disk_entry(self):
        return self.disk()["days"][0]["entries"][0]

    def activity(self):
        with open(os.path.join(self.dir, "trips", self.slug, "activity.jsonl")) as f:
            return [json.loads(x) for x in f]

    def save(self, cookie, fields, loaded, status=200, oid=None):
        """A form save: the fields, the version and values as `loaded`."""
        body = dict(fields, base_version=loaded.get("version", 0), base={k: loaded.get(k) for k in fields})
        return self.ok(cookie, "PATCH", self.item(oid or loaded["id"]), body, status)

    def grace_retitles(self):
        loaded = dict(self.entry)
        return self.save(self.grace, {"title": "Grace's title", "notes": ""}, loaded)["item"]

    # -- stamping ---------------------------------------------------------------

    def test_version_stamps_on_create_and_edit(self):
        self.assertEqual((self.entry["version"], self.entry["updated_by"]), (1, self.ada_id))
        self.assertTrue(self.entry["updated_at"])
        item = self.grace_retitles()
        self.assertEqual((item["version"], item["updated_by"]), (2, self.grace_u["id"]))
        self.assertEqual(self.disk_entry()["version"], 2)
        last = self.activity()[-1]
        self.assertEqual((last["action"], last["record_id"], last["version"]), ("update", self.entry["id"], 2))

    def test_unchecked_saves_work_as_before(self):
        self.grace_retitles()
        # No base_version: an API script or a one-tap control, last write wins.
        d = self.ok(self.ada, "PATCH", self.item(self.entry["id"]), {"title": "Script title"})
        self.assertEqual((d["item"]["title"], d["item"]["version"]), ("Script title", 3))
        self.assertNotIn("merge", d)

    def test_one_person_never_sees_a_conflict(self):
        """Single-user editing: a write from inside the open form (a map view,
        a fetched description) moves the version; Save from the form, based on
        the older version, still just saves, and keeps nothing of "theirs"
        (so the page says a plain "Saved")."""
        day = self.ok(self.ada, "GET", self.t())["days"][0]
        self.ok(self.ada, "PATCH", self.item(day["id"]), {"map_view": {"lat": 1, "lng": 2, "zoom": 9}})
        d = self.save(self.ada, {"title": "Arrival day", "date": "", "notes": "Ada's notes", "color": None}, day)
        self.assertEqual(d["merge"]["from_theirs"], [])
        self.assertEqual((d["item"]["title"], d["item"]["map_view"]["zoom"], d["item"]["version"]), ("Arrival day", 9, 3))

    def test_current_version_saves_without_a_merge(self):
        d = self.save(self.ada, {"title": "New", "notes": ""}, self.entry)
        self.assertNotIn("merge", d)
        self.assertEqual(d["item"]["version"], 2)

    # -- stale saves ------------------------------------------------------------

    def test_stale_save_with_disjoint_fields_merges(self):
        self.grace_retitles()
        d = self.save(self.ada, {"title": "Old title", "notes": "Ada's note"}, self.entry)
        self.assertEqual((d["item"]["title"], d["item"]["notes"], d["item"]["version"]),
                         ("Grace's title", "Ada's note", 3))
        self.assertEqual(d["merge"]["from_theirs"], ["title"])
        self.assertTrue(d["merge"]["merged"])
        self.assertEqual((d["merge"]["by"], d["merge"]["by_name"]), (self.grace_u["id"], "Fictional-Grace"))
        self.assertEqual((self.disk_entry()["title"], self.disk_entry()["notes"]), ("Grace's title", "Ada's note"))

    def test_same_field_clash_409s_and_writes_nothing(self):
        self.grace_retitles()
        before, lines = self.disk(), len(self.activity())
        s, body = self.call(self.ada, "PATCH", self.item(self.entry["id"]),
                            {"title": "Ada's title", "notes": "Ada's note", "base_version": 1,
                             "base": {"title": "Old title", "notes": ""}})
        self.assertEqual(s, 409)
        self.assertEqual(body["code"], "conflict")
        self.assertEqual(body["error"], "Fictional-Grace edited this entry since you opened it")
        self.assertEqual((body["action"], body["kind"], body["record_id"]), ("update", "entry", self.entry["id"]))
        self.assertEqual((body["version"], body["base_version"]), (2, 1))
        self.assertEqual((body["updated_by"], body["updated_by_name"]), (self.grace_u["id"], "Fictional-Grace"))
        clash, = body["clashes"]
        self.assertEqual({k: clash[k] for k in ("field", "theirs", "mine", "base", "by", "by_name")},
                         {"field": "title", "theirs": "Grace's title", "mine": "Ada's title", "base": "Old title",
                          "by": self.grace_u["id"], "by_name": "Fictional-Grace"})
        self.assertTrue(clash["at"])
        self.assertEqual(body["resolved"], {"notes": "Ada's note"})
        self.assertEqual(body["current"]["title"], "Grace's title")
        self.assertNotIn("photos", body["current"])
        self.assertEqual(self.disk(), before)
        self.assertEqual(len(self.activity()), lines)

        # The dialog's answer: resubmit with the current version as the base.
        fields = dict(body["resolved"], title=clash["mine"])
        d = self.ok(self.ada, "PATCH", self.item(self.entry["id"]),
                    dict(fields, base_version=body["version"], base={k: body["current"][k] for k in fields}))
        self.assertEqual((d["item"]["title"], d["item"]["notes"], d["item"]["version"]), ("Ada's title", "Ada's note", 3))

    def test_both_changed_to_the_same_value_merges(self):
        self.grace_retitles()
        d = self.save(self.ada, {"title": "Grace's title", "notes": ""}, self.entry)
        self.assertEqual(d["item"]["title"], "Grace's title")
        self.assertEqual(d["merge"]["from_theirs"], [])

    def test_the_log_corrects_a_wrong_base(self):
        """A client whose snapshot picked up the other's value (a bug) must
        not turn an untouched field into a silent overwrite."""
        self.grace_retitles()
        body = {"title": "Old title", "notes": "Ada's note", "base_version": 1,
                "base": {"title": "Grace's title", "notes": ""}}
        d = self.ok(self.ada, "PATCH", self.item(self.entry["id"]), body)
        self.assertEqual(d["item"]["title"], "Grace's title")

    def test_you_in_another_tab(self):
        self.save(self.ada, {"title": "Tab one"}, self.entry)
        s, body = self.call(self.ada, "PATCH", self.item(self.entry["id"]),
                            {"title": "Tab two", "base_version": 1, "base": {"title": "Old title"}})
        self.assertEqual(s, 409)
        self.assertEqual(body["error"], "You (in another tab or device) edited this entry since you opened it")
        self.assertEqual(body["clashes"][0]["by_name"], "You")

    def test_trip_fields_are_one_record(self):
        trip = self.ok(self.ada, "GET", self.t())
        self.assertEqual((trip["record_version"], trip["version"]), (1, 1))
        d = self.ok(self.grace, "PATCH", self.t(), {"name": "Grace's name", "notes": "", "base_version": 1,
                                                     "base": {"name": trip["name"], "notes": ""}})
        self.assertEqual((d["record_version"], d["updated_by"]), (2, self.grace_u["id"]))
        d = self.ok(self.ada, "PATCH", self.t(), {"name": trip["name"], "notes": "Ada's notes", "base_version": 1,
                                                   "base": {"name": trip["name"], "notes": ""}})
        self.assertEqual((d["name"], d["notes"], d["merge"]["from_theirs"]), ("Grace's name", "Ada's notes", ["name"]))
        s, body = self.call(self.ada, "PATCH", self.t(), {"name": "Ada's name", "base_version": 1,
                                                          "base": {"name": trip["name"]}})
        self.assertEqual((s, body["kind"], body["record_id"]), (409, "trip", None))
        self.assertEqual(body["error"], "Fictional-Grace edited this trip's details since you opened it")
        self.assertNotIn("days", body["current"])
        self.assertEqual(self.disk()["name"], "Grace's name")

    def test_bad_base_fields_are_400(self):
        for bad in ({"title": "x", "base_version": "1"}, {"title": "x", "base_version": -1},
                    {"title": "x", "base_version": True}, {"title": "x", "base_version": 1, "base": ["title"]}):
            self.assertEqual(self.call(self.ada, "PATCH", self.item(self.entry["id"]), bad)[0], 400, bad)
        self.assertEqual(self.call(self.ada, "DELETE", self.item(self.entry["id"]) + "?base_version=x")[0], 400)

    # -- deletes and moves --------------------------------------------------------

    def test_delete_after_edit_409s(self):
        self.grace_retitles()
        s, body = self.call(self.ada, "DELETE", self.item(self.entry["id"]) + "?base_version=1")
        self.assertEqual(s, 409)
        self.assertEqual((body["action"], body["version"], body["clashes"]), ("delete", 2, []))
        self.assertEqual(body["error"], "Fictional-Grace edited this entry since you opened it")
        self.assertEqual(len(self.disk()["days"][0]["entries"]), 1)
        d = self.ok(self.ada, "DELETE", self.item(self.entry["id"]) + "?base_version=2")  # "Delete anyway"
        self.assertEqual(d["deleted"], self.entry["id"])

    def test_unchecked_delete_still_works(self):
        self.grace_retitles()
        self.ok(self.ada, "DELETE", self.item(self.entry["id"]))

    def test_reorder_after_edit_409s(self):
        second = self.ok(self.ada, "POST", self.t("/days/%s/entries" % self.day["id"]), {"title": "Second"}, 201)["item"]
        self.grace_retitles()
        s, body = self.call(self.ada, "POST", self.t("/move"), {"id": self.entry["id"], "index": 1, "base_version": 1})
        self.assertEqual((s, body["action"]), (409, "move"))
        self.assertEqual([e["id"] for e in self.disk()["days"][0]["entries"]], [self.entry["id"], second["id"]])
        d = self.ok(self.ada, "POST", self.t("/move"), {"id": self.entry["id"], "index": 1, "base_version": 2})
        moved = d["trip"]["days"][0]["entries"][1]
        self.assertEqual((moved["id"], moved["version"], moved["title"]), (self.entry["id"], 2, "Grace's title"))
        # A day moving between days, and ideas: the same check.
        day2 = self.ok(self.ada, "POST", self.t("/days"), {"title": "Second day"}, 201)["item"]
        s, _ = self.call(self.ada, "POST", self.t("/move"), {"id": self.day["id"], "index": 1, "base_version": 0})
        self.assertEqual(s, 409)
        s, _ = self.call(self.ada, "POST", self.t("/move"), {"id": second["id"], "to": day2["id"], "index": 0,
                                                             "base_version": 1})
        self.assertEqual(s, 200)

    def test_reorder_without_versions_works_as_before(self):
        self.grace_retitles()
        self.ok(self.ada, "POST", self.t("/move"), {"id": self.entry["id"], "index": 0})


# -- the client --------------------------------------------------------------------

@unittest.skipUnless(GJS, "gjs (a JavaScript runtime) is not installed")
class ConflictLogicTests(unittest.TestCase):
    def run_logic(self, body):
        r = run_js(("import * as C from 'file://%s/conflictlogic.js';\n" % JS) + body)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout.strip())

    CONFLICT = """
const conflict = { code: 'conflict', action: 'update', version: 5, updated_by_name: 'Grace',
  error: 'Grace edited this entry since you opened it',
  clashes: [{ field: 'title', theirs: 'Theirs T', mine: 'Mine T', by_name: 'Grace', at: '2030-05-02T11:55:00Z' },
            { field: 'notes', theirs: 'Theirs N', mine: 'Mine N', by_name: 'Grace', at: '2030-05-02T11:59:50Z' }],
  resolved: { time: '09:00', cost: '' },
  current: { id: 'e-1', title: 'Theirs T', notes: 'Theirs N', time: '10:00', cost: '', version: 5 } };
"""

    def test_choice_assembly(self):
        out = self.run_logic(self.CONFLICT + """
const d = C.defaultChoices(conflict);
print(JSON.stringify([d, C.assembleResolution(conflict, d),
  C.assembleResolution(conflict, { title: 'mine', notes: 'theirs' }),
  C.assembleResolution(conflict, C.allChoices(conflict, 'mine')),
  C.assembleResolution(conflict, null).fields]));""")
        self.assertEqual(out[0], {"title": "theirs", "notes": "theirs"})
        self.assertEqual(out[1], {"fields": {"time": "09:00", "cost": "", "title": "Theirs T", "notes": "Theirs N"},
                                  "base_version": 5,
                                  "base": {"time": "10:00", "cost": "", "title": "Theirs T", "notes": "Theirs N"}})
        self.assertEqual(out[2]["fields"], {"time": "09:00", "cost": "", "title": "Mine T", "notes": "Theirs N"})
        self.assertEqual(out[3]["fields"]["title"], "Mine T")
        self.assertEqual(out[3]["fields"]["notes"], "Mine N")
        self.assertEqual(out[4]["title"], "Theirs T")  # no answer at all: theirs

    def test_save_body_and_versions(self):
        out = self.run_logic("""
const rec = { id: 'e-1', title: 'T', notes: 'N', version: 3 };
print(JSON.stringify([C.saveBody({ title: 'T2' }, rec), C.saveBody({ name: 'X' }, { name: 'Y', record_version: 2, version: 1 }, 'record_version'),
  C.versionOf({}), C.versionOf({ version: 'x' }), C.versionOf(null), C.saveBody({ tags: ['a'] }, { version: 1 }).base]));""")
        self.assertEqual(out[0], {"title": "T2", "base_version": 3, "base": {"title": "T"}})
        self.assertEqual(out[1]["base_version"], 2)  # the trip: record_version, never the file format's version
        self.assertEqual(out[2:5], [0, 0, 0])
        self.assertEqual(out[5], {"tags": None})

    def test_words(self):
        out = self.run_logic(self.CONFLICT + """
const now = Date.parse('2030-05-02T12:00:00Z');
print(JSON.stringify([C.fieldLabel('start_date'), C.fieldLabel('mystery_field'),
  C.showValue('notes', ''), C.showValue('done', true), C.showValue('tags', ['a', 'b']),
  C.showValue('travel', { mode: 'train', duration: '2 h', note: '' }), C.showValue('map_view', { lat: 1, lng: 2, zoom: 9 }),
  C.showValue('amount', 84.5), C.setBy(conflict.clashes[0], now), C.conflictIntro(conflict),
  C.conflictIntro(Object.assign({}, conflict, { action: 'delete', clashes: [] })),
  C.savedNotice({ by_name: 'Grace', from_theirs: ['title', 'start_date'] }), C.savedNotice({ by_name: 'Grace', from_theirs: [] }),
  C.savedNotice(null), C.isConflict({ status: 409, data: { code: 'conflict' } }), C.isConflict({ status: 409, data: {} })]));""")
        self.assertEqual(out[:9], ["Start date", "mystery field", "(empty)", "Done", "a, b", "train · 2 h",
                                   "A saved view (zoom 9)", "84.5", "Grace · 5 min ago"])
        self.assertTrue(out[9].startswith("Grace changed 2 fields you also changed."))
        self.assertEqual(out[10], "Grace edited this entry since you opened it. Delete it anyway, with their changes?")
        self.assertEqual(out[11], "Saved. Newer changes from Grace were kept for: Title, Start date.")
        self.assertEqual(out[12:14], ["Saved", "Saved"])  # nothing of theirs kept: a plain save
        self.assertEqual(out[14:], [True, False])

    def test_editor_notice_promises_only_what_the_server_does(self):
        r = run_js("""import * as L from 'file://%s/livelogic.js';
print(L.editorNotice({ user_id: 'u-2', display_name: 'Grace', kind: 'update', ts: '2030-05-02T11:59:50Z' }, 'u-1',
  Date.parse('2030-05-02T12:00:00Z')));""" % JS)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("over theirs", r.stdout)
        self.assertIn("you choose which to keep", r.stdout)


class ConflictClientStructureTests(unittest.TestCase):
    def test_editors_use_versioned_saves(self):
        trip, lists, dnd, conflict = read_js("trip.js"), read_js("lists.js"), read_js("dnd.js"), read_js("conflict.js")
        # Every record editor saves, deletes and moves through conflict.js.
        self.assertEqual(trip.count("saveRecord("), 4)        # trip, day, entry, flight/reservation
        self.assertEqual(trip.count("deleteRecord("), 3)      # day, entry, flight/reservation
        self.assertIn("moveRecord({ id, to: want, index: wantPos })", trip)
        self.assertNotIn("write('PATCH', '/items/' + encodeURIComponent(id)", trip)
        self.assertNotIn("write('DELETE', '/items/' + encodeURIComponent(id))", trip)
        self.assertIn("saveRecord(id, v, base)", lists)
        self.assertIn("deleteRecord(id, base)", lists)
        self.assertIn("moveRecord(body)", dnd)
        self.assertNotIn("write('POST', '/move'", trip + lists + dnd)
        # Record text only through textContent; the fetch keeps the base honest.
        self.assertNotIn("innerHTML", conflict)
        self.assertIn("base.description = cur.obj.description;", trip)
        self.assertIn("onclose: () => resolve(answer)", conflict)

    def test_phone_layout_rules(self):
        with open(os.path.join(os.path.dirname(JS), "app.css"), encoding="utf-8") as f:
            css = f.read()
        block = css[css.index(".conflict-intro"):css.index("/* -- motion preferences")]
        self.assertIn(".conflict-pair { grid-template-columns: minmax(0, 1fr); }", block)
        self.assertIn("@media (max-width: 600px)", block)
        self.assertNotIn("animation", block)  # a standard modal: its motion obeys reduced-motion


if __name__ == "__main__":
    unittest.main()
