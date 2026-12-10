"""The sample trip for first runs, demos and tests: a week in Japan.

The places are real (Tokyo, Kyoto, Osaka and their sights, at their real
coordinates); the itinerary, dates, bookings and costs are invented. Hotels
and the airline are placeholders ("Example ..."), and confirmation codes
start with SAMPLE, so nothing here is anyone's real booking.
"""

import struct
import zlib

from .store import new_id, now_iso

SAMPLE_NAME = "Sample trip: Japan"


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


def _entry(title, category, time, lat=None, lng=None, **kw):
    e = {"id": new_id("entry"), "title": title, "category": category, "time": time,
         "end_time": "", "address": "", "lat": None, "lng": None, "notes": "", "cost": "",
         "confirmation": "", "link": "", "travel": None, "photos": [], "attachments": []}
    if lat is not None:
        e["lat"], e["lng"] = lat, lng
        e["country_code"] = "JP"
        # The city is the last part of the address ("..., Kyoto").
        e["locality"] = kw.get("address", "").rsplit(", ", 1)[-1] if kw.get("address") else ""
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
        "summary": "Sample data: a week in Tokyo, Kyoto and Osaka. Edit or delete anything.",
        "start_date": "2027-04-05", "end_date": "2027-04-11",
        "notes": "This trip is sample content shipped with WanderLost: real places, invented plans.",
    })
    slug = trip["slug"]
    cover_rel = store.save_file(slug, "images", "sample-cover.png", _png(960, 320, (196, 64, 72), (246, 214, 222)))
    photo_rel = store.save_file(slug, "images", "sample-photo.png", _png(480, 320, (200, 120, 60), (245, 225, 190)))
    note = ("Sample packing list\n\n- Walking shoes\n- IC transit card\n- Rail pass vouchers\n- Small towel\n").encode()
    note_rel = store.save_file(slug, "attachments", "sample-packing-list.txt", note)

    tokyo_hotel = (35.6905, 139.6950)
    kyoto_inn = (34.9990, 135.7780)
    osaka_hotel = (34.6660, 135.5010)

    def fill(t):
        t["cover"] = {"id": new_id("photo"), "file": cover_rel, "caption": "Sample cover (generated gradient)"}
        t["days"] = [
            _day("2027-04-05", "Arrival in Tokyo", [
                _entry("Haneda Airport arrival", "airport", "14:30", 35.5494, 139.7798,
                       address="Haneda Airport, Ota City, Tokyo", notes="Sample entry."),
                _entry("Example Stay Shinjuku (check-in)", "lodging", "16:30", *tokyo_hotel,
                       address="Nishi-Shinjuku, Shinjuku City, Tokyo", confirmation="SAMPLE-TYO-01",
                       cost="18,000 per night", travel={"mode": "train", "duration": "45 min", "note": ""}),
                _entry("Omoide Yokocho", "food", "19:00", 35.6932, 139.6995, address="Nishi-Shinjuku, Tokyo",
                       notes="Yakitori alley for a first dinner.",
                       travel={"mode": "walk", "duration": "8 min", "note": ""}),
            ]),
            _day("2027-04-06", "Tokyo: Asakusa to Shibuya", [
                _entry("Senso-ji", "activity", "09:00", 35.7148, 139.7967, address="Asakusa, Taito City, Tokyo",
                       travel={"mode": "train", "duration": "35 min", "note": ""}),
                _entry("Tokyo Skytree", "activity", "11:30", 35.7101, 139.8107, address="Oshiage, Sumida City, Tokyo",
                       travel={"mode": "walk", "duration": "20 min", "note": "Across the Sumida River"}),
                _entry("Shibuya Crossing", "activity", "17:30", 35.6595, 139.7005, address="Shibuya, Tokyo",
                       travel={"mode": "train", "duration": "40 min", "note": ""}),
            ]),
            _day("2027-04-07", "Tokyo to Kyoto", [
                _entry("Check out", "lodging", "08:30", *tokyo_hotel, address="Nishi-Shinjuku, Shinjuku City, Tokyo"),
                _entry("Tokyo Station (Shinkansen)", "train station", "09:30", 35.6812, 139.7671,
                       address="Marunouchi, Chiyoda City, Tokyo", confirmation="SAMPLE-RAIL-07",
                       notes="Nozomi to Kyoto, about 2 h 15 min (sample entry).",
                       travel={"mode": "train", "duration": "15 min", "note": ""}),
                _entry("Kyoto Station", "train station", "11:45", 34.9858, 135.7588, address="Shimogyo Ward, Kyoto",
                       travel={"mode": "train", "duration": "2 h 15 min", "note": "Shinkansen"}),
                _entry("Example Ryokan Higashiyama (check-in)", "lodging", "15:00", *kyoto_inn,
                       address="Higashiyama Ward, Kyoto", confirmation="SAMPLE-KYO-01", cost="32,000 per night",
                       travel={"mode": "taxi", "duration": "15 min", "note": ""}),
                _entry("Gion evening walk", "activity", "18:00", 35.0037, 135.7750, address="Gion, Kyoto",
                       travel={"mode": "walk", "duration": "10 min", "note": "Along Hanamikoji"}),
            ]),
            _day("2027-04-08", "Kyoto", [
                _entry("Fushimi Inari Taisha", "activity", "07:30", 34.9671, 135.7727, address="Fushimi Ward, Kyoto",
                       notes="Go early, before the crowds.", travel={"mode": "train", "duration": "20 min", "note": ""}),
                _entry("Kiyomizu-dera", "activity", "11:00", 34.9949, 135.7850, address="Higashiyama Ward, Kyoto",
                       travel={"mode": "taxi", "duration": "15 min", "note": ""}),
                _entry("Nishiki Market", "food", "13:30", 35.0050, 135.7649, address="Nakagyo Ward, Kyoto",
                       notes="Lunch stop.", travel={"mode": "bus", "duration": "20 min", "note": ""},
                       photos=[{"id": new_id("photo"), "file": photo_rel, "caption": "Sample photo"}]),
                _entry("Arashiyama Bamboo Grove", "activity", "16:00", 35.0170, 135.6713, address="Ukyo Ward, Kyoto",
                       travel={"mode": "train", "duration": "30 min", "note": ""}),
            ]),
            _day("2027-04-09", "Kyoto to Osaka", [
                _entry("Check out", "lodging", "09:00", *kyoto_inn, address="Higashiyama Ward, Kyoto"),
                _entry("Kinkaku-ji", "activity", "10:00", 35.0394, 135.7292, address="Kita Ward, Kyoto",
                       travel={"mode": "taxi", "duration": "25 min", "note": ""}),
                _entry("Osaka Station", "train station", "13:30", 34.7025, 135.4959, address="Kita Ward, Osaka",
                       notes="Special Rapid from Kyoto (sample entry).",
                       travel={"mode": "train", "duration": "30 min", "note": ""}),
                _entry("Example Stay Namba (check-in)", "lodging", "15:00", *osaka_hotel,
                       address="Namba, Chuo Ward, Osaka", confirmation="SAMPLE-OSA-01", cost="16,000 per night",
                       travel={"mode": "train", "duration": "15 min", "note": ""}),
                _entry("Dotonbori", "food", "18:30", 34.6687, 135.5013, address="Dotonbori, Chuo Ward, Osaka",
                       notes="Takoyaki and okonomiyaki.", travel={"mode": "walk", "duration": "5 min", "note": ""}),
            ]),
            _day("2027-04-10", "Osaka", [
                _entry("Osaka Castle", "activity", "10:00", 34.6873, 135.5262, address="Chuo Ward, Osaka",
                       travel={"mode": "train", "duration": "20 min", "note": ""}),
                _entry("Kuromon Market", "food", "13:00", 34.6655, 135.5066, address="Nipponbashi, Chuo Ward, Osaka",
                       travel={"mode": "train", "duration": "20 min", "note": ""}),
            ]),
            _day("2027-04-11", "Departure", [
                _entry("Check out", "lodging", "08:30", *osaka_hotel, address="Namba, Chuo Ward, Osaka"),
                _entry("Kansai Airport departure", "airport", "11:00", 34.4320, 135.2304,
                       address="Kansai International Airport, Izumisano, Osaka",
                       travel={"mode": "train", "duration": "50 min", "note": "Nankai rapi:t"}),
            ]),
        ]
        t["flights"] = [
            {"id": new_id("flight"), "airline": "Example Air (fictional)", "flight_number": "EX 101",
             "from_airport": "SFO", "depart": "2027-04-04T11:00", "to_airport": "HND",
             "arrive": "2027-04-05T14:30", "confirmation": "SAMPLE1", "seat": "32A", "notes": "", "attachments": []},
            {"id": new_id("flight"), "airline": "Example Air (fictional)", "flight_number": "EX 102",
             "from_airport": "KIX", "depart": "2027-04-11T13:30", "to_airport": "SFO",
             "arrive": "2027-04-11T07:15", "confirmation": "SAMPLE1", "seat": "32A",
             "notes": "Crosses the date line: lands the same morning.", "attachments": []},
        ]
        t["reservations"] = [
            {"id": new_id("reservation"), "kind": "lodging", "title": "Example Stay Shinjuku", "provider": "",
             "confirmation": "SAMPLE-TYO-01", "start": "2027-04-05", "end": "2027-04-07",
             "address": "Nishi-Shinjuku, Shinjuku City, Tokyo", "cost": "36,000 total",
             "notes": "Sample reservation.", "attachments": []},
            {"id": new_id("reservation"), "kind": "lodging", "title": "Example Ryokan Higashiyama", "provider": "",
             "confirmation": "SAMPLE-KYO-01", "start": "2027-04-07", "end": "2027-04-09",
             "address": "Higashiyama Ward, Kyoto", "cost": "64,000 total", "notes": "Dinner and breakfast included.",
             "attachments": []},
            {"id": new_id("reservation"), "kind": "lodging", "title": "Example Stay Namba", "provider": "",
             "confirmation": "SAMPLE-OSA-01", "start": "2027-04-09", "end": "2027-04-11",
             "address": "Namba, Chuo Ward, Osaka", "cost": "32,000 total", "notes": "", "attachments": []},
        ]
        t["checklist"] = [
            {"id": new_id("todo"), "label": "Book the Shinkansen to Kyoto", "notes": "", "done": True},
            {"id": new_id("todo"), "label": "Reserve the ryokan in Higashiyama", "notes": "", "done": True},
            {"id": new_id("todo"), "label": "Load an IC card for trains and buses",
             "notes": "Works on city transit in Tokyo, Kyoto and Osaka (sample note).", "done": False},
            {"id": new_id("todo"), "label": "Print the sample boarding passes", "notes": "", "done": False},
        ]
        t["expenses"] = [
            {"id": new_id("expense"), "label": "Example Air return flights", "category": "Flights",
             "amount": 1180.00, "currency": "USD", "status": "paid", "detail": "EX 101 and EX 102 (fictional fare)"},
            {"id": new_id("expense"), "label": "Hotels and ryokan, 6 nights", "category": "Lodging",
             "amount": 132000, "currency": "JPY", "status": "planned", "detail": "Three stays, pay at check-in"},
            {"id": new_id("expense"), "label": "Shinkansen Tokyo to Kyoto", "category": "Transport",
             "amount": 14170, "currency": "JPY", "status": "paid", "detail": "Reserved seat"},
        ]
        t["documents"] = [
            {"id": new_id("attachment"), "file": note_rel, "name": "sample-packing-list.txt",
             "type": "text/plain", "size": len(note), "uploaded": now_iso()},
        ]
    trip, _ = store.mutate(slug, fill)
    return trip
