"""Planner bundle: rating and tags, place fields, ideas, day duplicate,
shift-dates, and the category registry (with rename). Only fictional data."""

import json
import os
import unittest

from tests.test_app import Base, JPG, PDF
from wanderlost import settings
from wanderlost.store import Store


class EntryFieldTests(Base):
    def setUp(self):
        super().setUp()
        self.slug = self.new_trip()["slug"]
        self.day = self.ok("POST", self.p("/days"), {"date": "2027-05-10"}, 201)["item"]

    def p(self, rest=""):
        return "/api/trips/%s%s" % (self.slug, rest)

    def add(self, **fields):
        return self.ok("POST", self.p("/days/%s/entries" % self.day["id"]), fields, 201)["item"]

    def test_new_entry_defaults(self):
        e = self.add(title="Mossgate Market")
        for k, v in {"rating": None, "tags": [], "place_name": "", "locality": "", "country_code": "",
                     "description": "", "description_source": ""}.items():
            self.assertEqual(e[k], v, k)

    def test_rating_and_tags_round_trip(self):
        e = self.add(title="Mossgate Market")
        url = self.p("/items/" + e["id"])
        d = self.ok("PATCH", url, {"rating": 4.5, "tags": [" Coffee ", "views", "coffee", ""]})["item"]
        self.assertEqual((d["rating"], d["tags"]), (4.5, ["Coffee", "views"]))
        self.ok("PATCH", url, {"rating": 0})
        self.restart()
        stored = self.ok("GET", self.p())["days"][0]["entries"][0]
        self.assertEqual((stored["rating"], stored["tags"]), (0, ["Coffee", "views"]))
        d = self.ok("PATCH", url, {"rating": None, "tags": []})["item"]
        self.assertEqual((d["rating"], d["tags"]), (None, []))

    def test_rating_tags_and_place_fields_are_validated(self):
        url = self.p("/items/" + self.add(title="x")["id"])
        for bad in ({"rating": 6}, {"rating": -1}, {"rating": "4"}, {"rating": True},
                    {"tags": "a,b"}, {"tags": [1]}, {"tags": ["x" * 41]}, {"tags": ["t%d" % i for i in range(31)]},
                    {"country_code": "PRT"}, {"country_code": 12}):
            self.assertEqual(self.req("PATCH", url, bad)[0], 400, bad)
        d = self.ok("PATCH", url, {"country_code": "pt", "place_name": "Mossgate Market", "locality": "Harbourtown"})["item"]
        self.assertEqual((d["country_code"], d["place_name"], d["locality"]), ("PT", "Mossgate Market", "Harbourtown"))

    def test_older_entries_load_and_save_unchanged(self):
        path = os.path.join(self.dir, "trips", self.slug, "trip.json")
        old = {"format": "wanderlost-trip", "version": 1, "name": "Old file", "days": [
            {"id": "d-1", "date": "2027-05-10", "title": "", "notes": "", "map_view": None, "entries": [
                {"id": "e-1", "title": "Harbour wall walk", "category": "activity", "lat": 14.0, "lng": -38.0,
                 "notes": "Older entry", "photos": [], "attachments": [], "an_unknown_key": {"kept": True}}]}]}
        with open(path, "w") as f:
            json.dump(old, f)
        e = self.ok("GET", self.p())["days"][0]["entries"][0]
        self.assertEqual((e["rating"], e["tags"], e["description"]), (None, [], ""))
        self.assertEqual(self.ok("GET", self.p())["ideas"], [])
        self.ok("PATCH", self.p("/items/e-1"), {"notes": "Edited"})
        e = self.disk(self.slug)["days"][0]["entries"][0]
        self.assertEqual((e["title"], e["category"], e["lat"], e["an_unknown_key"]),
                         ("Harbour wall walk", "activity", 14.0, {"kept": True}))

    def test_hand_edited_values_are_coerced(self):
        path = os.path.join(self.dir, "trips", self.slug, "trip.json")
        with open(path, "w") as f:
            json.dump({"name": "Hand", "days": [{"id": "d-1", "entries": [
                {"id": "e-1", "rating": "4", "tags": "coffee, views , coffee", "country_code": "pt"},
                {"id": "e-2", "rating": 9, "tags": {"no": 1}},
                {"id": "e-3", "rating": True, "tags": ["ok", 7, None, ["x"]]}]}]}, f)
        e1, e2, e3 = self.ok("GET", self.p())["days"][0]["entries"]
        self.assertEqual((e1["rating"], e1["tags"], e1["country_code"]), (4.0, ["coffee", "views"], "PT"))
        self.assertEqual((e2["rating"], e2["tags"]), (None, []))
        self.assertEqual((e3["rating"], e3["tags"]), (None, ["ok", "7"]))


class IdeasTests(Base):
    def setUp(self):
        super().setUp()
        self.slug = self.new_trip()["slug"]
        self.day = self.ok("POST", self.p("/days"), {"date": "2027-05-10"}, 201)["item"]

    def p(self, rest=""):
        return "/api/trips/%s%s" % (self.slug, rest)

    def test_ideas_crud(self):
        a = self.ok("POST", self.p("/ideas"), {"title": "Brindle Cove", "tags": ["beach"]}, 201)
        self.assertEqual([i["title"] for i in a["trip"]["ideas"]], ["Brindle Cove"])
        b = self.ok("POST", self.p("/ideas"), {"title": "Old Signal Tower", "index": 0}, 201)["item"]
        self.assertEqual([i["title"] for i in self.ok("GET", self.p())["ideas"]], ["Old Signal Tower", "Brindle Cove"])
        d = self.ok("PATCH", self.p("/items/" + b["id"]), {"lat": 14.06, "lng": -37.95, "rating": 3})["item"]
        self.assertEqual((d["lat"], d["rating"]), (14.06, 3))
        self.upload(self.slug, "photo", b["id"], "idea.jpg", JPG)
        self.ok("DELETE", self.p("/items/" + b["id"]))
        trip = self.ok("GET", self.p())
        self.assertEqual([i["title"] for i in trip["ideas"]], ["Brindle Cove"])
        self.assertEqual(os.listdir(os.path.join(self.dir, "trips", self.slug, "images")), [])
        self.assertEqual(self.req("POST", self.p("/ideas"), {"bogus": 1})[0], 400)

    def test_ideas_move_to_and_from_days(self):
        idea = self.ok("POST", self.p("/ideas"), {"title": "Brindle Cove"}, 201)["item"]
        kept = self.ok("POST", self.p("/ideas"), {"title": "Later"}, 201)["item"]
        self.ok("POST", self.p("/days/%s/entries" % self.day["id"]), {"title": "Gullwing Inn"}, 201)
        t = self.ok("POST", self.p("/move"), {"id": idea["id"], "to": self.day["id"], "index": 0})["trip"]
        self.assertEqual([e["title"] for e in t["days"][0]["entries"]], ["Brindle Cove", "Gullwing Inn"])
        self.assertEqual([i["title"] for i in t["ideas"]], ["Later"])
        inn = t["days"][0]["entries"][1]
        t = self.ok("POST", self.p("/move"), {"id": inn["id"], "to": "ideas", "index": 0})["trip"]
        self.assertEqual([i["title"] for i in t["ideas"]], ["Gullwing Inn", "Later"])
        t = self.ok("POST", self.p("/move"), {"id": kept["id"], "index": 0})["trip"]    # reorder within ideas
        self.assertEqual([i["title"] for i in t["ideas"]], ["Later", "Gullwing Inn"])
        self.assertEqual(self.req("POST", self.p("/move"), {"id": self.day["id"], "to": "ideas", "index": 0})[0], 400)
        self.restart()
        self.assertEqual([i["title"] for i in self.ok("GET", self.p())["ideas"]], ["Later", "Gullwing Inn"])


class DayActionTests(Base):
    def setUp(self):
        super().setUp()
        self.slug = self.new_trip()["slug"]

    def p(self, rest=""):
        return "/api/trips/%s%s" % (self.slug, rest)

    def test_duplicate_day_deep_copies_with_files(self):
        d1 = self.ok("POST", self.p("/days"), {"date": "2027-05-10", "title": "Harbourtown"}, 201)["item"]
        d2 = self.ok("POST", self.p("/days"), {"date": "2027-05-11", "title": "Lantern Point"}, 201)["item"]
        e = self.ok("POST", self.p("/days/%s/entries" % d1["id"]),
                    {"title": "Mossgate Market", "travel": {"mode": "walk"}, "tags": ["food"], "rating": 4}, 201)["item"]
        self.upload(self.slug, "photo", e["id"], "market.jpg", JPG + b"market")
        self.upload(self.slug, "attachment", e["id"], "menu.pdf", PDF)
        res = self.ok("POST", self.p("/days/%s/duplicate" % d1["id"]), None, 201)
        trip, copy = res["trip"], res["item"]
        self.assertEqual([d["id"] for d in trip["days"]], [d1["id"], copy["id"], d2["id"]])
        self.assertEqual((copy["title"], copy["date"]), ("Harbourtown", "2027-05-10"))
        orig, dup = trip["days"][0]["entries"][0], copy["entries"][0]
        self.assertEqual((dup["title"], dup["travel"]["mode"], dup["tags"], dup["rating"]), ("Mossgate Market", "walk", ["food"], 4))
        ids = [orig["id"], orig["photos"][0]["id"], orig["attachments"][0]["id"],
               dup["id"], dup["photos"][0]["id"], dup["attachments"][0]["id"], d1["id"], copy["id"]]
        self.assertEqual(len(set(ids)), len(ids), "every copied object needs a new id")
        for key in ("photos", "attachments"):
            self.assertNotEqual(orig[key][0]["file"], dup[key][0]["file"])
        self.assertEqual(dup["attachments"][0]["name"], "menu.pdf")
        # Deleting the original leaves the copy's files in place.
        self.ok("DELETE", self.p("/items/" + d1["id"]))
        s, body, _ = self.req("GET", "/files/%s/%s" % (self.slug, dup["photos"][0]["file"]), raw=True)
        self.assertEqual((s, body), (200, JPG + b"market"))
        self.assertEqual(self.req("GET", "/files/%s/%s" % (self.slug, dup["attachments"][0]["file"]), raw=True)[0], 200)

    def test_duplicate_errors(self):
        self.assertEqual(self.req("POST", self.p("/days/d-nope/duplicate"))[0], 404)
        d = self.ok("POST", self.p("/days"), {}, 201)["item"]
        e = self.ok("POST", self.p("/days/%s/entries" % d["id"]), {}, 201)["item"]
        self.assertEqual(self.req("POST", self.p("/days/%s/duplicate" % e["id"]))[0], 404)

    def test_shift_dates(self):
        self.ok("PATCH", self.p(), {"start_date": "2027-12-30", "end_date": "2028-02-28"})
        for date in ("2027-12-30", "2028-02-28", "someday"):
            self.ok("POST", self.p("/days"), {"date": date}, 201)
        self.ok("POST", self.p("/flights"), {"depart": "2027-12-30T07:15", "arrive": "2027-12-31T01:05"}, 201)
        self.ok("POST", self.p("/reservations"), {"start": "2027-12-30", "end": ""}, 201)
        idea = self.ok("POST", self.p("/ideas"), {"title": "Undated", "time": "10:00"}, 201)["item"]
        d = self.ok("POST", self.p("/shift-dates"), {"days": 3})
        t = d["trip"]
        self.assertEqual(d["shifted"], 2 + 2 + 2 + 1)
        self.assertEqual((t["start_date"], t["end_date"]), ("2028-01-02", "2028-03-02"))
        self.assertEqual([x["date"] for x in t["days"]], ["2028-01-02", "2028-03-02", "someday"])
        self.assertEqual((t["flights"][0]["depart"], t["flights"][0]["arrive"]), ("2028-01-02T07:15", "2028-01-03T01:05"))
        self.assertEqual((t["reservations"][0]["start"], t["reservations"][0]["end"]), ("2028-01-02", ""))
        self.assertEqual(t["ideas"][0]["time"], idea["time"])
        t = self.ok("POST", self.p("/shift-dates"), {"days": -4})["trip"]   # back across a leap day
        self.assertEqual(t["days"][1]["date"], "2028-02-27")
        self.assertEqual(self.disk(self.slug)["start_date"], "2027-12-29")

    def test_shift_dates_validation(self):
        for bad in ({}, {"days": "3"}, {"days": 1.5}, {"days": True}, {"days": 99999}, []):
            self.assertEqual(self.req("POST", self.p("/shift-dates"), bad)[0], 400, bad)
        self.assertEqual(self.ok("POST", self.p("/shift-dates"), {"days": 0})["shifted"], 0)


class CategoryTests(Base):
    def settings_file(self):
        return os.path.join(self.dir, "settings.json")

    def test_defaults_and_replace(self):
        cats = self.ok("GET", "/api/settings")["categories"]
        self.assertEqual([c["name"] for c in cats], ["stop", "activity", "food", "lodging", "transport", "airport",
                                                     "train station", "shopping", "other"])
        self.assertEqual({c["name"]: c["pin"] for c in cats if c["pin"]},
                         {"lodging": "hotel", "airport": "airport", "train station": "station"})
        new = [{"name": "Food", "color": "#ABC"}, {"name": "Views", "color": "#123456"}]
        d = self.ok("PUT", "/api/settings", {"categories": new})
        self.assertEqual(d["categories"], [{"name": "Food", "color": "#aabbcc", "pin": ""},
                                           {"name": "Views", "color": "#123456", "pin": ""}])
        self.assertEqual(d["theme"]["mode"], "system")
        with open(self.settings_file()) as f:
            self.assertEqual(json.load(f)["categories"], d["categories"])
        self.ok("PUT", "/api/settings", {"theme": {"mode": "dark"}})       # other sections keep the list
        self.assertEqual(self.ok("GET", "/api/settings")["categories"], d["categories"])
        self.ok("PUT", "/api/settings", {"categories": []})                 # deleting all is kept, not reset
        self.restart()
        self.assertEqual(self.ok("GET", "/api/settings")["categories"], [])

    def test_validation(self):
        for bad in ("food", [{"name": "a"}], [{"name": "a", "color": "red"}], [{"name": "", "color": "#000"}],
                    [{"name": "a", "color": "#000"}, {"name": "A", "color": "#111"}],
                    [{"name": "a", "color": "#000", "extra": 1}], [{"name": "x" * 41, "color": "#000"}], ["food"]):
            self.assertEqual(self.req("PUT", "/api/settings", {"categories": bad})[0], 400, bad)
        self.assertFalse(os.path.exists(self.settings_file()))

    def test_hand_edits_are_lenient(self):
        with open(self.settings_file(), "w") as f:
            json.dump({"categories": [{"name": " food ", "color": "orange"}, "views", {"name": "FOOD", "color": "#000"},
                                      {"color": "#000"}, 7, {"name": "Beach", "color": "#0af"}]}, f)
        self.assertEqual(self.ok("GET", "/api/settings")["categories"], [
            {"name": "food", "color": settings.NEUTRAL_COLOR, "pin": ""}, {"name": "views", "color": settings.NEUTRAL_COLOR, "pin": ""},
            {"name": "Beach", "color": "#00aaff", "pin": ""}])

    def test_unknown_names_fall_back_to_neutral(self):
        cats = settings.defaults()["categories"]
        self.assertEqual(settings.category_color(cats, " FOOD "), "#d0662b")
        self.assertEqual(settings.category_color(cats, "snorkelling"), settings.NEUTRAL_COLOR)
        self.assertEqual(settings.category_color(cats, ""), settings.NEUTRAL_COLOR)
        self.assertEqual(settings.category_color([], "food"), settings.NEUTRAL_COLOR)
        with open(os.path.join(os.path.dirname(settings.__file__), "static", "js", "util.js")) as f:
            self.assertIn("NEUTRAL_COLOR = '%s'" % settings.NEUTRAL_COLOR, f.read())

    def trip_with(self, name, categories, idea_category=None):
        slug = self.new_trip(name)["slug"]
        day = self.ok("POST", "/api/trips/%s/days" % slug, {}, 201)["item"]
        for c in categories:
            self.ok("POST", "/api/trips/%s/days/%s/entries" % (slug, day["id"]), {"title": c, "category": c}, 201)
        if idea_category:
            self.ok("POST", "/api/trips/%s/ideas" % slug, {"category": idea_category}, 201)
        return slug

    def test_rename_rewrites_entries_everywhere(self):
        a = self.trip_with("Trip A", ["food", "Food ", "activity"], idea_category="FOOD")
        b = self.trip_with("Trip B", ["lodging"])
        c = self.trip_with("Trip C", ["food"])
        with open(os.path.join(self.dir, "trips", c, "trip.json"), "w") as f:
            f.write("{broken")
        d = self.ok("POST", "/api/settings/categories/rename", {"from": "Food", "to": "Eating out"})
        self.assertEqual((d["entries"], d["trips"], d["skipped"]), (3, [a], [c]))
        cats = {x["name"]: x["color"] for x in d["settings"]["categories"]}
        self.assertEqual(cats["Eating out"], "#d0662b")      # the colour goes with the name
        self.assertNotIn("food", cats)
        trip = self.disk(a)
        self.assertEqual([e["category"] for e in trip["days"][0]["entries"]], ["Eating out", "Eating out", "activity"])
        self.assertEqual(trip["ideas"][0]["category"], "Eating out")
        self.assertEqual(self.disk(b)["days"][0]["entries"][0]["category"], "lodging")
        with open(os.path.join(self.dir, "trips", c, "trip.json")) as f:
            self.assertEqual(f.read(), "{broken")            # never overwritten

    def test_rename_errors(self):
        self.assertEqual(self.req("POST", "/api/settings/categories/rename", {"from": "nope", "to": "x"})[0], 404)
        self.assertEqual(self.req("POST", "/api/settings/categories/rename", {"from": "food", "to": "Lodging"})[0], 409)
        self.assertEqual(self.req("POST", "/api/settings/categories/rename", {"from": "food", "to": " "})[0], 400)
        self.assertEqual(self.req("POST", "/api/settings/categories/rename", {"from": "food", "to": "x" * 41})[0], 400)
        self.assertEqual(self.req("POST", "/api/settings/categories/rename", ["food"])[0], 400)
        d = self.ok("POST", "/api/settings/categories/rename", {"from": "food", "to": "Food"})   # a case-only rename
        self.assertIn("Food", [x["name"] for x in d["settings"]["categories"]])

    def test_delete_keeps_entry_names(self):
        slug = self.trip_with("Trip A", ["food"])
        self.ok("PUT", "/api/settings", {"categories": [{"name": "stop", "color": "#2f6fb0"}]})
        self.assertEqual(self.disk(slug)["days"][0]["entries"][0]["category"], "food")


class StoreLevelTests(unittest.TestCase):
    def test_rename_on_a_store_without_trips(self):
        import tempfile
        import shutil
        d = tempfile.mkdtemp(prefix="wanderlost-test-")
        try:
            r = Store(d).rename_category("other", "misc")
            self.assertEqual((r["entries"], r["trips"]), (0, []))
            self.assertIn("misc", [c["name"] for c in Store(d).load_settings()["categories"]])
        finally:
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
