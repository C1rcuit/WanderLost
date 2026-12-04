"""A clearly fictional sample trip for first runs, demos and tests.

Every name here is invented. The "Isle of Quillan" does not exist; its
coordinates sit in open ocean so no pin lands on a real place.
"""

import struct
import zlib

from .store import new_id, now_iso

SAMPLE_NAME = "Sample trip: Isle of Quillan (fictional)"

# Open-ocean coordinates, chosen so the invented island touches no real place.
BASE_LAT, BASE_LNG = 14.0, -38.0


def _png(width, height, top, bottom):
    """A small vertical-gradient PNG, generated so the repo ships no photos."""
    rows = []
    for y in range(height):
        t = y / max(1, height - 1)
        px = bytes(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3))
        rows.append(b"\x00" + px * width)
    raw = zlib.compress(b"".join(rows), 9)

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", raw) + chunk(b"IEND", b""))


def _pt(dlat, dlng):
    return round(BASE_LAT + dlat, 5), round(BASE_LNG + dlng, 5)


def _entry(title, category, time, dlat=None, dlng=None, **kw):
    e = {"id": new_id("entry"), "title": title, "category": category, "time": time,
         "end_time": "", "address": "", "lat": None, "lng": None, "notes": "", "cost": "",
         "confirmation": "", "link": "", "travel": None, "photos": [], "attachments": []}
    if dlat is not None:
        e["lat"], e["lng"] = _pt(dlat, dlng)
    e.update(kw)
    return e


def _day(date, title, entries):
    return {"id": new_id("day"), "date": date, "title": title, "notes": "", "map_view": None, "entries": entries}


def seed_sample(store):
    """First-run seeding (`--sample`): create the sample trip only when the
    trips folder holds no trips at all, so it lands under its canonical slug
    exactly once. Returns the new trip, or None when anything is already
    there (sample or real) and nothing was written. Safe to run on every
    start. The explicit "Add sample trip" action uses create_sample."""
    with store.lock:
        if store.has_trips():
            return None
        return create_sample(store)


def create_sample(store):
    trip = store.create_trip({
        "name": SAMPLE_NAME,
        "summary": "Sample data: three days on an invented island. Edit or delete anything.",
        "start_date": "2027-05-10", "end_date": "2027-05-12",
        "notes": "This trip is fictional sample content shipped with Wanderlost.",
    })
    slug = trip["slug"]
    cover_rel = store.save_file(slug, "images", "sample-cover.png", _png(960, 320, (38, 84, 124), (230, 180, 120)))
    photo_rel = store.save_file(slug, "images", "sample-photo.png", _png(480, 320, (90, 140, 110), (210, 225, 200)))
    note = ("Sample packing list (fictional)\n\n- Rain jacket\n- Walking shoes\n- Ferry tickets\n").encode()
    note_rel = store.save_file(slug, "attachments", "sample-packing-list.txt", note)

    def fill(t):
        t["cover"] = {"id": new_id("photo"), "file": cover_rel, "caption": "Sample cover (generated gradient)"}
        t["days"] = [
            _day("2027-05-10", "Arrival in Harbourtown", [
                _entry("Quillan Field arrival", "airport", "10:30", 0.02, -0.06,
                       address="Quillan Field, Isle of Quillan", notes="Sample entry."),
                _entry("Gullwing Inn (check-in)", "lodging", "12:00", 0.0, 0.0,
                       address="1 Quay Lane, Harbourtown", confirmation="SAMPLE-INN-01", cost="120 per night",
                       travel={"mode": "taxi", "duration": "20 min", "note": ""}),
                _entry("Mossgate Market", "food", "13:30", 0.004, 0.006, address="Market Square, Harbourtown",
                       notes="Lunch stop.", travel={"mode": "walk", "duration": "8 min", "note": ""},
                       photos=[{"id": new_id("photo"), "file": photo_rel, "caption": "Sample photo"}]),
                _entry("Harbour wall walk", "activity", "16:00", -0.006, 0.01,
                       travel={"mode": "walk", "duration": "15 min", "note": "Along the quay"}),
            ]),
            _day("2027-05-11", "Lantern Point", [
                _entry("Ferry to Lantern Point", "transport", "09:00", 0.001, 0.004,
                       address="Ferry Pier, Harbourtown", confirmation="SAMPLE-FERRY-22", cost="18"),
                _entry("Old Signal Tower", "activity", "11:00", 0.06, 0.05, address="Lantern Point",
                       travel={"mode": "ferry", "duration": "45 min", "note": ""}),
                _entry("Brindle Cove picnic", "food", "13:00", 0.045, 0.07,
                       travel={"mode": "walk", "duration": "30 min", "note": "Coastal path"}),
                _entry("Lantern Point Halt (coast railway)", "train station", "16:30", 0.05, 0.075,
                       address="Lantern Point", notes="Train back to Harbourtown (sample entry).",
                       travel={"mode": "walk", "duration": "10 min", "note": ""}),
            ]),
            _day("2027-05-12", "Departure", [
                _entry("Check out", "lodging", "09:00", 0.0, 0.0),
                _entry("Quillan Field departure", "airport", "12:15", 0.02, -0.06,
                       travel={"mode": "taxi", "duration": "20 min", "note": ""}),
            ]),
        ]
        t["flights"] = [
            {"id": new_id("flight"), "airline": "Example Air (fictional)", "flight_number": "EX 101",
             "from_airport": "Sample City", "depart": "2027-05-10T07:15", "to_airport": "Quillan Field",
             "arrive": "2027-05-10T10:20", "confirmation": "SAMPLE1", "seat": "12A", "notes": "", "attachments": []},
            {"id": new_id("flight"), "airline": "Example Air (fictional)", "flight_number": "EX 102",
             "from_airport": "Quillan Field", "depart": "2027-05-12T14:00", "to_airport": "Sample City",
             "arrive": "2027-05-12T17:05", "confirmation": "SAMPLE1", "seat": "12A", "notes": "", "attachments": []},
        ]
        t["reservations"] = [
            {"id": new_id("reservation"), "kind": "lodging", "title": "Gullwing Inn", "provider": "",
             "confirmation": "SAMPLE-INN-01", "start": "2027-05-10", "end": "2027-05-12",
             "address": "1 Quay Lane, Harbourtown", "cost": "240 total", "notes": "Sample reservation.",
             "attachments": []},
        ]
        t["checklist"] = [
            {"id": new_id("todo"), "label": "Book the ferry to Lantern Point", "notes": "", "done": True},
            {"id": new_id("todo"), "label": "Reserve a room at the Gullwing Inn", "notes": "", "done": True},
            {"id": new_id("todo"), "label": "Pack the rain jacket",
             "notes": "Harbourtown weather turns quickly (sample note).", "done": False},
            {"id": new_id("todo"), "label": "Print the sample boarding passes", "notes": "", "done": False},
        ]
        t["expenses"] = [
            {"id": new_id("expense"), "label": "Example Air return flights", "category": "Flights",
             "amount": 412.00, "currency": "USD", "status": "paid", "detail": "EX 101 and EX 102 (fictional fare)"},
            {"id": new_id("expense"), "label": "Gullwing Inn, 2 nights", "category": "Lodging",
             "amount": 240.00, "currency": "USD", "status": "planned", "detail": "Pay at check-in"},
            {"id": new_id("expense"), "label": "Ferry to Lantern Point", "category": "Transport",
             "amount": 18.00, "currency": "USD", "status": "paid", "detail": ""},
        ]
        t["documents"] = [
            {"id": new_id("attachment"), "file": note_rel, "name": "sample-packing-list.txt",
             "type": "text/plain", "size": len(note), "uploaded": now_iso()},
        ]
    trip, _ = store.mutate(slug, fill)
    return trip
