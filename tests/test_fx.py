"""Exchange rates: ECB parsing, conversion, the cache's freshness and
fallback, the /api/fx routes and the trip's display_currency. The ECB is
never contacted: fx.http_get is replaced with stubs. Only fictional data."""

import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from wanderlost import fx

from tests.test_app import Base

# The shape of eurofxref-daily.xml, with made-up round rates.
ECB_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<gesmes:Envelope xmlns:gesmes="http://www.gesmes.org/xml/2002-08-01" xmlns="http://www.ecb.int/vocabulary/2002-08-01/eurofxref">
  <gesmes:subject>Reference rates</gesmes:subject>
  <gesmes:Sender><gesmes:name>European Central Bank</gesmes:name></gesmes:Sender>
  <Cube>
    <Cube time='2026-12-02'>
      <Cube currency='USD' rate='1.25'/>
      <Cube currency='JPY' rate='150.00'/>
      <Cube currency='GBP' rate='0.80'/>
      <Cube currency='CHF' rate='0.95'/>
    </Cube>
  </Cube>
</gesmes:Envelope>"""

OLDER_XML = ECB_XML.replace(b"2026-12-02", b"2026-11-27").replace(b"1.25", b"1.10")


def stub(*answers):
    """An http_get replacement answering in turn: bytes are returned,
    exceptions raised. Records how often it was called."""
    seq = list(answers)

    def get(url=fx.ECB_URL):
        get.calls += 1
        a = seq.pop(0) if len(seq) > 1 else seq[0]
        if isinstance(a, Exception):
            raise a
        return a
    get.calls = 0
    return get


class ParseTests(unittest.TestCase):
    def test_parses_date_and_rates_with_eur_as_one(self):
        date, rates = fx.parse_ecb(ECB_XML)
        self.assertEqual(date, "2026-12-02")
        self.assertEqual(rates, {"EUR": 1.0, "USD": 1.25, "JPY": 150.0, "GBP": 0.8, "CHF": 0.95})

    def test_bad_input_raises_fxerror(self):
        for bad in (b"", b"<html>not xml", b"<Cube><Cube time='2026-12-02'/></Cube>",
                    b"<Cube><Cube currency='USD' rate='1.2'/></Cube>",
                    b"<Cube><Cube time='yesterday'><Cube currency='USD' rate='1.2'/></Cube></Cube>"):
            with self.assertRaises(fx.FxError, msg=bad):
                fx.parse_ecb(bad)

    def test_odd_rows_are_skipped(self):
        xml = (b"<Cube><Cube time='2026-12-02'><Cube currency='USD' rate='1.25'/>"
               b"<Cube currency='BAD1' rate='2'/><Cube currency='NAN' rate='nan'/>"
               b"<Cube currency='NEG' rate='-1'/><Cube currency='ZZZ' rate='x'/></Cube></Cube>")
        self.assertEqual(fx.parse_ecb(xml)[1], {"EUR": 1.0, "USD": 1.25})


class ConvertTests(unittest.TestCase):
    rates = fx.parse_ecb(ECB_XML)[1]

    def test_eur_to_usd_and_back(self):
        self.assertAlmostEqual(fx.convert(100, "EUR", "USD", self.rates), 125.0)
        self.assertAlmostEqual(fx.convert(125, "USD", "EUR", self.rates), 100.0)

    def test_cross_pair_via_eur(self):
        # 15000 JPY = 100 EUR = 125 USD
        self.assertAlmostEqual(fx.convert(15000, "JPY", "USD", self.rates), 125.0)
        self.assertAlmostEqual(fx.convert(80, "GBP", "JPY", self.rates), 15000.0)

    def test_same_currency_is_identity_even_without_a_table(self):
        self.assertEqual(fx.convert(42.17, "USD", "USD", self.rates), 42.17)
        self.assertEqual(fx.convert(9.99, "XYZ", "XYZ", None), 9.99)

    def test_unknown_currency_does_not_convert(self):
        self.assertIsNone(fx.convert(10, "XYZ", "EUR", self.rates))
        self.assertIsNone(fx.convert(10, "EUR", "XYZ", self.rates))
        self.assertIsNone(fx.convert(10, "USD", "EUR", None))
        self.assertIsNone(fx.convert(None, "USD", "EUR", self.rates))


class RatesTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="wanderlost-fx-")
        self.today = "2026-12-02"
        self.now = 1000000.0
        self.rates = fx.Rates(self.dir, today=lambda: self.today, clock=lambda: self.now)
        self.path = os.path.join(self.dir, fx.CACHE_NAME)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def net(self, *answers):
        get = stub(*answers)
        p = mock.patch.object(fx, "http_get", get)
        p.start()
        self.addCleanup(p.stop)
        return get

    def seed(self, xml):
        date, rates = fx.parse_ecb(xml)
        with open(self.path, "w") as f:
            json.dump({"base": "EUR", "date": date, "fetched_at": "2026-11-27T15:00:00+00:00", "rates": rates}, f)

    def test_refresh_writes_the_cache_format(self):
        self.net(ECB_XML)
        t = self.rates.refresh()
        with open(self.path) as f:
            on_disk = json.load(f)
        self.assertEqual(on_disk, t)
        self.assertEqual(sorted(t), ["base", "date", "fetched_at", "rates"])
        self.assertEqual((t["base"], t["date"], t["rates"]["EUR"], t["rates"]["USD"]), ("EUR", "2026-12-02", 1.0, 1.25))
        self.assertRegex(t["fetched_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+00:00$")
        self.assertEqual([n for n in os.listdir(self.dir) if n.startswith(".fx-")], [])

    def test_missing_cache_fetches_once(self):
        get = self.net(ECB_XML)
        self.assertEqual(self.rates.get()["date"], "2026-12-02")
        self.assertEqual(self.rates.get()["date"], "2026-12-02")
        self.assertEqual(get.calls, 1)  # today's table: no second fetch

    def test_todays_cache_is_used_without_fetching(self):
        self.seed(ECB_XML)
        get = self.net(fx.FxError("should not be called"))
        self.assertEqual(self.rates.get()["rates"]["USD"], 1.25)
        self.assertEqual(get.calls, 0)

    def test_stale_cache_is_refreshed(self):
        self.seed(OLDER_XML)
        self.net(ECB_XML)
        t = self.rates.get()
        self.assertEqual((t["date"], t["rates"]["USD"]), ("2026-12-02", 1.25))

    def test_stale_cache_is_the_fallback_when_the_fetch_fails(self):
        self.seed(OLDER_XML)
        self.net(fx.FxError("could not reach the ECB (offline)"))
        t = self.rates.get()
        self.assertEqual((t["date"], t["rates"]["USD"]), ("2026-11-27", 1.10))
        self.assertIn("offline", self.rates.last_error)
        with open(self.path) as f:
            self.assertEqual(json.load(f)["date"], "2026-11-27")  # cache untouched

    def test_garbage_answer_also_falls_back(self):
        self.seed(OLDER_XML)
        self.net(b"<html>maintenance</html>")
        self.assertEqual(self.rates.get()["date"], "2026-11-27")

    def test_unexpected_error_is_contained(self):
        self.seed(OLDER_XML)
        self.net(RuntimeError("boom"))
        with mock.patch("sys.stderr"):
            self.assertEqual(self.rates.get()["date"], "2026-11-27")
            with self.assertRaises(fx.FxError):
                self.rates.refresh()

    def test_failure_with_no_cache_means_unavailable(self):
        self.net(fx.FxError("could not reach the ECB (offline)"))
        self.assertIsNone(self.rates.get())
        self.assertFalse(os.path.exists(self.path))

    def test_corrupt_cache_counts_as_missing(self):
        with open(self.path, "w") as f:
            f.write("{not json")
        self.net(fx.FxError("offline"))
        self.assertIsNone(self.rates.get())
        with open(self.path, "w") as f:
            json.dump({"base": "EUR", "date": "2026-12-02", "rates": {"USD": "lots"}}, f)
        self.assertIsNone(self.rates.cached())

    def test_retries_are_spaced_while_the_table_is_not_todays(self):
        # e.g. a weekend: the ECB keeps answering with Friday's table.
        self.seed(OLDER_XML)
        get = self.net(OLDER_XML)
        self.rates.get()
        self.rates.get()
        self.assertEqual(get.calls, 1)
        self.now += fx.RETRY_INTERVAL + 1
        self.rates.get()
        self.assertEqual(get.calls, 2)

    def test_forced_refresh_ignores_spacing_and_keeps_cache_on_failure(self):
        self.seed(OLDER_XML)
        self.net(fx.FxError("offline"), ECB_XML)
        self.rates.get()  # failed attempt
        self.assertEqual(self.rates.refresh()["date"], "2026-12-02")


class FxApiTests(Base):
    def net(self, *answers):
        get = stub(*answers)
        p = mock.patch.object(fx, "http_get", get)
        p.start()
        self.addCleanup(p.stop)
        return get

    def test_get_fx_fetches_and_serves_the_table(self):
        self.net(ECB_XML)
        self.srv.httpd.app.fx.today = lambda: "2026-12-02"
        d = self.ok("GET", "/api/fx")
        self.assertTrue(d["available"])
        self.assertEqual((d["base"], d["date"], d["rates"]["JPY"]), ("EUR", "2026-12-02", 150.0))
        self.assertIn("fetched_at", d)
        self.assertTrue(os.path.isfile(os.path.join(self.dir, "fx-rates.json")))

    def test_get_fx_unavailable_is_a_clear_answer(self):
        self.net(fx.FxError("could not reach the ECB (offline)"))
        d = self.ok("GET", "/api/fx")
        self.assertFalse(d["available"])
        self.assertIn("offline", d["error"])

    def test_refresh_route(self):
        self.net(fx.FxError("could not reach the ECB (offline)"), ECB_XML)
        s, d = self.req("POST", "/api/fx/refresh")
        self.assertEqual(s, 502, d)
        self.assertIn("offline", d["error"])
        d = self.ok("POST", "/api/fx/refresh")
        self.assertEqual(d["date"], "2026-12-02")
        s, _ = self.req("POST", "/api/fx/refresh", headers={"X-Wanderlost": ""})
        self.assertEqual(s, 403)
        self.assertEqual(self.req("DELETE", "/api/fx")[0], 405)
        self.assertEqual(self.req("GET", "/api/fx/other")[0], 404)

    def test_display_currency_field(self):
        t = self.new_trip()
        self.assertEqual(t["display_currency"], "")  # automatic
        slug = t["slug"]
        self.assertEqual(self.ok("PATCH", "/api/trips/" + slug, {"display_currency": "jpy"})["display_currency"], "JPY")
        for bad in ("EURO", "12", 7):
            s, d = self.req("PATCH", "/api/trips/" + slug, {"display_currency": bad})
            self.assertEqual(s, 400, d)
        self.assertEqual(self.ok("PATCH", "/api/trips/" + slug, {"display_currency": None})["display_currency"], "")
        created = self.ok("POST", "/api/trips", {"name": "Another test trip", "display_currency": "chf"}, 201)
        self.assertEqual(created["display_currency"], "CHF")

    def test_expense_amounts_are_never_rewritten(self):
        self.net(ECB_XML)
        slug = self.new_trip()["slug"]
        self.ok("POST", "/api/trips/%s/expenses" % slug, {"label": "Ferry", "amount": "1,234.5", "currency": "jpy"}, 201)
        self.ok("PATCH", "/api/trips/" + slug, {"display_currency": "USD"})
        self.ok("POST", "/api/fx/refresh")
        x = self.ok("GET", "/api/trips/" + slug)["expenses"][0]
        self.assertEqual((x["amount"], x["currency"]), (1234.5, "JPY"))

    def test_older_trip_file_is_not_rewritten_on_load(self):
        slug = self.new_trip()["slug"]
        path = os.path.join(self.dir, "trips", slug, "trip.json")
        with open(path) as f:
            raw = json.load(f)
        raw.pop("display_currency")
        with open(path, "w") as f:
            json.dump(raw, f)
        before = os.stat(path).st_mtime_ns
        self.assertEqual(self.ok("GET", "/api/trips/" + slug)["display_currency"], "")
        self.assertEqual(os.stat(path).st_mtime_ns, before)


if __name__ == "__main__":
    unittest.main()
