"""Global search (GET /api/search) and the trip calendar
(GET /api/trips/<slug>/calendar.ics). Fictional data only, no network."""

import datetime as dt
import json
import os
import unittest

from wanderlost import ics, search
from wanderlost.store import Store

from tests.test_app import Base


def entry(eid, title, time="", **kw):
    e = {"id": eid, "title": title, "time": time, "end_time": "", "address": "", "lat": None, "lng": None,
         "notes": "", "photos": [], "attachments": []}
    e.update(kw)
    return e


def fixture_trip(slug="quillan", name="Isle of Quillan (fictional)"):
    return {
        "slug": slug, "name": name, "summary": "A week on an invented island", "start_date": "2030-05-10",
        "end_date": "2030-05-12", "notes": "",
        "days": [
            {"id": "d-1", "date": "2030-05-10", "title": "Arrival in Harbourtown", "notes": "", "entries": [
                entry("e-1", "Gullwing Inn", "12:00", end_time="13:00", address="1 Quay Lane, Harbourtown",
                      notes="Ask for a room; sea view, if possible.\nSecond line", lat=14.0, lng=-38.0,
                      country_code="QX", tags=["lodging", "sea-view"], confirmation="INN-01", category="lodging"),
                entry("e-2", "Mossgate Market", "", place_name="Mossgate Square",
                      description="A covered market from the (invented) Zürich-era guild."),
                entry("e-3", "Night ferry", "23:30", end_time="01:15"),
            ]},
            {"id": "d-2", "date": "", "title": "Some day", "notes": "", "entries": [
                entry("e-4", "Undated harbour walk", "10:00"),
            ]},
        ],
        "ideas": [entry("e-5", "Lighthouse idea", "", notes="Maybe the harbour light")],
        "flights": [
            {"id": "f-1", "airline": "Example Air", "flight_number": "EX 101", "from_airport": "Sample City",
             "to_airport": "Quillan Field", "depart": "2030-05-10T07:15", "arrive": "2030-05-10T10:20",
             "confirmation": "PNR1", "seat": "12A", "notes": "", "attachments": []},
            {"id": "f-2", "airline": "Example Air", "flight_number": "EX 900", "from_airport": "Far East Field",
             "to_airport": "Quillan Field", "depart": "2030-05-12T23:00", "arrive": "2030-05-12T21:00",
             "confirmation": "", "seat": "", "notes": "Crosses the date line", "attachments": []},
        ],
        "reservations": [
            {"id": "r-1", "kind": "lodging", "title": "Gullwing Inn", "provider": "Example Stays",
             "confirmation": "INN-01", "start": "2030-05-10", "end": "2030-05-12", "address": "1 Quay Lane",
             "cost": "", "notes": "", "attachments": []},
        ],
        "expenses": [], "checklist": [], "documents": [],
    }


# -- search -----------------------------------------------------------------

class SearchUnitTests(unittest.TestCase):
    def needle(self, q):
        return search.fold(q)[0]

    def test_fields_and_anchors(self):
        hits = search.search_trip(fixture_trip(), self.needle("harbour"))
        got = [(h["kind"], h["id"], h["field"]) for h in hits]
        self.assertEqual(got, [
            ("day", "d-1", "title"),
            ("entry", "e-1", "address"),
            ("entry", "e-4", "title"),
            ("entry", "e-5", "notes"),
        ])
        e1 = hits[1]
        self.assertEqual((e1["day_id"], e1["entry_id"], e1["day_index"], e1["date"]), ("d-1", "e-1", 0, "2030-05-10"))
        idea = hits[3]
        self.assertIsNone(idea["day_id"])
        self.assertEqual(idea["entry_id"], "e-5")
        day = hits[0]
        self.assertEqual((day["day_id"], day["entry_id"]), ("d-1", None))

    def test_case_and_accent_insensitive(self):
        for q in ("ZURICH", "zürich", "Zurich-era"):
            hits = search.search_trip(fixture_trip(), self.needle(q))
            self.assertEqual([(h["id"], h["field"]) for h in hits], [("e-2", "description")], q)
        h = search.search_trip(fixture_trip(), self.needle("zurich"))[0]
        a, b = h["match"]
        self.assertEqual(h["snippet"][a:b], "Zürich")

    def test_every_searchable_kind(self):
        t = fixture_trip()
        cases = {
            "sea-view": ("e-1", "tags"), "mossgate square": ("e-2", "place_name"), "INN-01": ("e-1", "confirmation"),
            "EX 101": ("f-1", "flight_number"), "far east": ("f-2", "from_airport"), "date line": ("f-2", "notes"),
            "example stays": ("r-1", "provider"), "invented island": ("quillan", None),
        }
        for q, (oid, field) in cases.items():
            hits = search.search_trip(t, self.needle(q))
            ids = [(h["id"], h["field"]) for h in hits]
            if field is None:
                self.assertEqual(hits[0]["kind"], "trip", q)
                self.assertEqual(hits[0]["field"], "summary", q)
            else:
                self.assertIn((oid, field), ids, q)

    def test_all_matching_fields_listed_once_per_object(self):
        t = fixture_trip()
        hits = [h for h in search.search_trip(t, self.needle("inn")) if h["id"] == "e-1"]
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["field"], "title")
        self.assertEqual(hits[0]["fields"], ["title", "confirmation"])

    def test_snippet_is_short_and_marks_the_match(self):
        long = "word " * 60 + "needle " + "word " * 60
        t = fixture_trip()
        t["days"][0]["entries"][0]["notes"] = long
        h = [h for h in search.search_trip(t, self.needle("needle")) if h["id"] == "e-1"][0]
        self.assertLess(len(h["snippet"]), 2 * search.SNIPPET_CONTEXT + 20)
        self.assertTrue(h["snippet"].startswith("…") and h["snippet"].endswith("…"))
        a, b = h["match"]
        self.assertEqual(h["snippet"][a:b], "needle")

    def test_newlines_collapse(self):
        h = [h for h in search.search_trip(fixture_trip(), self.needle("possible. second")) if h["id"] == "e-1"]
        self.assertEqual(len(h), 1)
        self.assertNotIn("\n", h[0]["snippet"])

    def test_fold_maps_back(self):
        folded, index = search.fold("Straße É")
        self.assertEqual(folded, "strasse e")
        self.assertEqual(len(folded), len(index))
        self.assertEqual(index[4:6], [4, 4])  # "ß" -> "ss", both from index 4


class SearchApiTests(Base):
    def make(self, name, start, **fields):
        trip = self.ok("POST", "/api/trips", {"name": name, "start_date": start}, 201)
        slug = trip["slug"]
        day = self.ok("POST", "/api/trips/%s/days" % slug, {"date": start, "title": "Day one"}, 201)["item"]
        self.ok("POST", "/api/trips/%s/days/%s/entries" % (slug, day["id"]), fields, 201)
        return slug, day["id"]

    def test_grouped_by_trip_in_trip_order(self):
        b, _ = self.make("Second trip (fictional)", "2031-01-01", title="Old Signal Tower")
        a, day = self.make("First trip (fictional)", "2030-01-01", title="Signal hill", notes="towers")
        self.ok("POST", "/api/trips/%s/flights" % a, {"airline": "Signal Air", "flight_number": "SG 1"}, 201)
        self.ok("POST", "/api/trips/%s/reservations" % a, {"title": "Signal lodge", "kind": "lodging"}, 201)
        d = self.ok("GET", "/api/search?q=" + "signal")
        self.assertEqual(d["query"], "signal")
        self.assertEqual([g["slug"] for g in d["trips"]], [a, b])
        first = d["trips"][0]
        self.assertEqual([h["kind"] for h in first["hits"]], ["entry", "flight", "reservation"])
        self.assertEqual(first["hits"][0]["day_id"], day)
        self.assertEqual(first["count"], 3)
        self.assertEqual(d["total"], 4)
        self.assertFalse(d["truncated"])

    def test_query_rules(self):
        self.new_trip()
        s, d = self.req("GET", "/api/search?q=a")
        self.assertEqual(s, 400)
        s, d = self.req("GET", "/api/search?q=" + "x" * 201)
        self.assertEqual(s, 400)
        s, _ = self.req("POST", "/api/search?q=abc", {})
        self.assertEqual(s, 405)
        d = self.ok("GET", "/api/search?q=%20%20nothing%20%20here")
        self.assertEqual((d["query"], d["trips"], d["total"]), ("nothing here", [], 0))

    def test_empty_data_dir_and_broken_trip(self):
        d = self.ok("GET", "/api/search?q=anything")
        self.assertEqual(d["trips"], [])
        slug, _ = self.make("Readable trip (fictional)", "2030-02-02", title="Findable cove")
        broken = os.path.join(self.dir, "trips", "broken-trip")
        os.makedirs(broken)
        with open(os.path.join(broken, "trip.json"), "w") as f:
            f.write("{ not json")
        d = self.ok("GET", "/api/search?q=findable")
        self.assertEqual([g["slug"] for g in d["trips"]], [slug])
        self.assertEqual(d["skipped"], ["broken-trip"])

    def test_limit_truncates(self):
        slug, day = self.make("Many (fictional)", "2030-03-03", title="Stop 0")
        store = Store(self.dir)

        def add(t):
            t["days"][0]["entries"] += [dict(t["days"][0]["entries"][0], id="e-x%03d" % i, title="Stop %d" % i)
                                        for i in range(1, 260)]
        store.mutate(slug, add)
        d = self.ok("GET", "/api/search?q=stop")
        self.assertEqual(d["total"], 260)
        self.assertTrue(d["truncated"])
        self.assertEqual(len(d["trips"][0]["hits"]), search.MAX_HITS)
        self.assertEqual(d["trips"][0]["count"], 260)


# -- calendar ---------------------------------------------------------------

def unfold(text):
    return text.replace("\r\n ", "")


def events(text):
    """[{name: value}] for each VEVENT (params kept in the name)."""
    out, cur = [], None
    for line in unfold(text).split("\r\n"):
        if line == "BEGIN:VEVENT":
            cur = {}
        elif line == "END:VEVENT":
            out.append(cur)
            cur = None
        elif cur is not None:
            name, _, value = line.partition(":")
            cur[name] = value
    return out


NOW = dt.datetime(2030, 1, 2, 3, 4, 5, tzinfo=dt.timezone.utc)


class CalendarUnitTests(unittest.TestCase):
    def cal(self, trip=None):
        return ics.trip_calendar(trip or fixture_trip(), now=NOW)

    def test_structure_and_line_rules(self):
        text = self.cal()
        self.assertTrue(text.startswith("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:"))
        self.assertTrue(text.endswith("END:VCALENDAR\r\n"))
        self.assertNotIn("\n", text.replace("\r\n", ""), "bare LF or CR")
        for line in text.split("\r\n"):
            self.assertLessEqual(len(line.encode("utf-8")), 75, line)
        self.assertEqual(text.count("BEGIN:VEVENT"), text.count("END:VEVENT"))
        for ev in events(text):
            for prop in ("UID", "DTSTAMP"):
                self.assertIn(prop, ev)
            self.assertTrue(any(k.startswith("DTSTART") for k in ev))
            self.assertEqual(ev["DTSTAMP"], "20300102T030405Z")
        uids = [ev["UID"] for ev in events(text)]
        self.assertEqual(len(uids), len(set(uids)))
        self.assertIn("e-1@quillan.wanderlost", uids)

    def test_what_becomes_an_event(self):
        evs = {ev["UID"].split("@")[0]: ev for ev in events(self.cal())}
        # e-4 is on an undated day, e-5 is an idea: left out.
        self.assertEqual(sorted(evs), ["e-1", "e-2", "e-3", "f-1", "f-2", "r-1"])

    def test_timed_and_all_day(self):
        evs = {ev["UID"].split("@")[0]: ev for ev in events(self.cal())}
        self.assertEqual(evs["e-1"]["DTSTART"], "20300510T120000")
        self.assertEqual(evs["e-1"]["DTEND"], "20300510T130000")
        # an untimed stop: all day on its date, DTEND the next day (exclusive)
        self.assertEqual(evs["e-2"]["DTSTART;VALUE=DATE"], "20300510")
        self.assertEqual(evs["e-2"]["DTEND;VALUE=DATE"], "20300511")
        self.assertNotIn("DTSTART", evs["e-2"])
        # ending after midnight ends the next day
        self.assertEqual(evs["e-3"]["DTSTART"], "20300510T233000")
        self.assertEqual(evs["e-3"]["DTEND"], "20300511T011500")
        # a reservation covers its first to last day, inclusive
        self.assertEqual(evs["r-1"]["DTSTART;VALUE=DATE"], "20300510")
        self.assertEqual(evs["r-1"]["DTEND;VALUE=DATE"], "20300513")
        # floating local times: no Z, no TZID anywhere
        for ev in evs.values():
            for k, v in ev.items():
                if k.startswith(("DTSTART", "DTEND")):
                    self.assertNotIn("TZID", k)
                    self.assertFalse(v.endswith("Z"), k)

    def test_flights_use_their_local_times(self):
        evs = {ev["UID"].split("@")[0]: ev for ev in events(self.cal())}
        f1 = evs["f-1"]
        self.assertEqual((f1["DTSTART"], f1["DTEND"]), ("20300510T071500", "20300510T102000"))
        self.assertEqual(f1["SUMMARY"], "Flight Example Air EX 101: Sample City → Quillan Field")
        self.assertIn("Seat: 12A", f1["DESCRIPTION"])
        # Arrives "before" it leaves (local clocks across zones): no invalid DTEND,
        # the arrival is in the description instead.
        f2 = evs["f-2"]
        self.assertEqual(f2["DTSTART"], "20300512T230000")
        self.assertNotIn("DTEND", f2)
        self.assertIn("Arrives (local time): 2030-05-12 21:00", f2["DESCRIPTION"].replace("\\:", ":"))

    def test_escaping(self):
        self.assertEqual(ics.escape_text("a,b;c\\d\ne\r\nf\rg"), "a\\,b\\;c\\\\d\\ne\\nf\\ng")
        evs = {ev["UID"].split("@")[0]: ev for ev in events(self.cal())}
        self.assertEqual(evs["e-1"]["LOCATION"], "1 Quay Lane\\, Harbourtown")
        self.assertEqual(evs["e-1"]["DESCRIPTION"],
                         "Ask for a room\\; sea view\\, if possible.\\nSecond line\\nConfirmation: INN-01")
        self.assertEqual(evs["e-1"]["GEO"], "14.000000;-38.000000")

    def test_folding(self):
        line = "SUMMARY:" + "é" * 100  # two octets each: a split must fall between characters
        folded = ics.fold_line(line)
        parts = folded.split("\r\n")
        self.assertGreater(len(parts), 2)
        for i, p in enumerate(parts):
            b = p.encode("utf-8")
            self.assertLessEqual(len(b), 75)
            b.decode("utf-8")  # each physical line is valid UTF-8 on its own
            if i:
                self.assertTrue(p.startswith(" ") and not p.startswith("  "))
        self.assertEqual(unfold(folded), line)
        self.assertEqual(ics.fold_line("SHORT:x"), "SHORT:x")
        exact = "X:" + "a" * 73
        self.assertEqual(ics.fold_line(exact), exact)
        self.assertEqual(ics.fold_line(exact + "b"), exact + "\r\n b")

    def test_long_names_fold_and_unfold(self):
        t = fixture_trip()
        t["days"][0]["entries"][0]["title"] = "Gullwing Inn — " + "a long, long; title " * 8
        text = self.cal(t)
        for line in text.split("\r\n"):
            self.assertLessEqual(len(line.encode("utf-8")), 75)
        ev = [e for e in events(text) if e["UID"].startswith("e-1@")][0]
        self.assertEqual(ev["SUMMARY"], ics.escape_text(t["days"][0]["entries"][0]["title"]))

    def test_odd_values_do_not_break_it(self):
        t = fixture_trip()
        t["days"][0]["entries"][0]["time"] = "morning"
        t["days"][0]["date"] = "2030-02-30"  # no such date: the day is left out
        t["flights"][0]["depart"] = "soon"
        t["flights"][1]["depart"] = "2030-05-12"
        t["reservations"][0]["start"] = ""
        evs = {ev["UID"].split("@")[0]: ev for ev in events(self.cal(t))}
        self.assertEqual(sorted(evs), ["f-2", "r-1"])
        self.assertEqual(evs["f-2"]["DTSTART;VALUE=DATE"], "20300512")
        self.assertEqual(evs["r-1"]["DTSTART;VALUE=DATE"], "20300512")
        t = fixture_trip()
        t["days"][0]["entries"][0]["time"] = "morning"
        ev = [e for e in events(self.cal(t)) if e["UID"].startswith("e-1@")][0]
        self.assertEqual(ev["DTSTART;VALUE=DATE"], "20300510")
        self.assertIn("Time: morning", ev["DESCRIPTION"])


class CalendarApiTests(Base):
    def test_download(self):
        d = self.ok("POST", "/api/sample", None, 201)
        slug = d["slug"]
        s, body, r = self.req("GET", "/api/trips/%s/calendar.ics" % slug, raw=True)
        self.assertEqual(s, 200)
        self.assertEqual(r.getheader("Content-Type"), "text/calendar; charset=utf-8")
        self.assertIn('attachment; filename="wanderlost-%s.ics"' % slug, r.getheader("Content-Disposition"))
        self.assertEqual(r.getheader("Cache-Control"), "no-store")
        text = body.decode("utf-8")
        evs = events(text)
        # 10 sample entries on dated days, 2 flights, 1 reservation
        self.assertEqual(len(evs), 13)
        self.assertTrue(text.endswith("END:VCALENDAR\r\n"))

    def test_missing_trip_and_methods(self):
        s, _ = self.req("GET", "/api/trips/no-such-trip/calendar.ics")
        self.assertEqual(s, 404)
        slug = self.new_trip()["slug"]
        s, body, _ = self.req("GET", "/api/trips/%s/calendar.ics" % slug, raw=True)
        self.assertEqual(s, 200)
        self.assertEqual(events(body.decode()), [])
        s, _ = self.req("POST", "/api/trips/%s/calendar.ics" % slug, {})
        self.assertEqual(s, 404)

    def test_behind_the_password(self):
        self.srv.stop()
        from tests.test_app import Server
        self.srv = Server(self.dir, WANDERLOST_PASSWORD="fictional-test-password")
        for path in ("/api/search?q=abc", "/api/trips/x/calendar.ics"):
            s, d = self.req("GET", path)
            self.assertEqual(s, 401, path)
        s, d = self.req("GET", "/api/search?q=abc", headers={"Authorization": "Bearer nope"})
        self.assertEqual(s, 401)


if __name__ == "__main__":
    unittest.main()
