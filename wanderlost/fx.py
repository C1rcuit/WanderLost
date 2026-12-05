"""Exchange rates: the ECB daily reference rates, cached in DATA_DIR.

The European Central Bank publishes about 30 rates against the euro each
working day (around 16:00 CET), as keyless XML. Wanderlost keeps the last
good table in DATA_DIR/fx-rates.json:

    {"base": "EUR", "date": "2026-12-02", "fetched_at": "2026-12-02T15:10:04+00:00",
     "rates": {"EUR": 1.0, "USD": 1.08, ...}}

Rates.refresh() is the one call that fetches, parses and stores a new table;
anything that wants rates current (a request today, a scheduler later) calls
it. Rates.get() serves the cache and attempts a refresh first when the table
is not today's, falling back to whatever is cached when that fails. Nothing
in here raises to a caller of get(): no rates simply means None.
"""

import datetime as _dt
import json
import math
import os
import re
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET

from . import adminlog, photos
from .photos import _HttpsOnlyRedirects

ECB_URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml"
CACHE_NAME = "fx-rates.json"
BASE = "EUR"
TIMEOUT = 10              # seconds
MAX_BYTES = 256 << 10     # the daily file is about 2 KB
# When the cached table is not today's (before the ECB publishes, at
# weekends, on holidays, or while offline), reads retry at most this often.
RETRY_INTERVAL = 3600     # seconds

USER_AGENT = photos.user_agent("exchange rates")   # contact from WANDERLOST_CONTACT

CODE_RE = re.compile(r"^[A-Z]{3}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_opener = urllib.request.build_opener(_HttpsOnlyRedirects)


class FxError(Exception):
    """A fetch or parse failure. The message is safe to show the user."""


def http_get(url=ECB_URL):
    """Fetch the rate file and return its bytes. Tests replace this."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/xml, text/xml"})
    try:
        with _opener.open(req, timeout=TIMEOUT) as r:
            body = r.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as e:
        raise FxError("the ECB answered HTTP %d" % e.code)
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise FxError("could not reach the ECB (%s)" % getattr(e, "reason", e))
    if len(body) > MAX_BYTES:
        raise FxError("the ECB rate file was unexpectedly large")
    return body


def parse_ecb(data):
    """Parse eurofxref-daily.xml into (date, rates). rates maps ISO code to
    units per euro and always includes EUR at 1.0. Raises FxError."""
    try:
        root = ET.fromstring(data)
    except (ET.ParseError, ValueError, TypeError) as e:
        raise FxError("the ECB rate file could not be read (%s)" % e)
    date, rates = None, {BASE: 1.0}
    # Element names carry the ECB namespace; match on the local name only.
    for node in root.iter():
        if node.tag.rsplit("}", 1)[-1] != "Cube":
            continue
        if node.get("time") and date is None:
            date = node.get("time").strip()
        code, rate = (node.get("currency") or "").strip().upper(), node.get("rate")
        if not code:
            continue
        try:
            value = float(rate)
        except (TypeError, ValueError):
            continue
        if CODE_RE.match(code) and math.isfinite(value) and value > 0:
            rates[code] = value
    if not date or not DATE_RE.match(date):
        raise FxError("the ECB rate file has no rate date")
    if len(rates) < 2:
        raise FxError("the ECB rate file holds no rates")
    return date, rates


def valid_table(t):
    """True when t looks like a table this module wrote."""
    return (isinstance(t, dict) and t.get("base") == BASE
            and isinstance(t.get("date"), str) and DATE_RE.match(t["date"])
            and isinstance(t.get("rates"), dict) and t["rates"]
            and all(isinstance(k, str) and CODE_RE.match(k)
                    and isinstance(v, (int, float)) and not isinstance(v, bool)
                    and math.isfinite(v) and v > 0
                    for k, v in t["rates"].items()))


def convert(amount, source, target, rates):
    """amount in `source` expressed in `target`, via the EUR base, unrounded.
    Same currency is the identity (even with no table). None when either
    currency is missing from `rates` or the amount is not a number."""
    if not isinstance(amount, (int, float)) or isinstance(amount, bool):
        return None
    if source == target:
        return amount
    rates = rates or {}
    src, dst = rates.get(source), rates.get(target)
    if not src or not dst:
        return None
    return amount / src * dst


def _utc_today():
    return _dt.datetime.now(_dt.timezone.utc).date().isoformat()


def _now_iso():
    return _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat()


class Rates:
    """The cached rate table for one data directory."""

    def __init__(self, data_dir, today=_utc_today, clock=time.time):
        self.path = os.path.join(os.path.abspath(data_dir), CACHE_NAME)
        self.today = today
        self.clock = clock
        self.lock = threading.Lock()
        self.last_attempt = None   # clock() of the last refresh attempt
        self.last_error = ""

    def cached(self):
        """The table on disk, or None when missing or unreadable."""
        try:
            with open(self.path, encoding="utf-8") as f:
                t = json.load(f)
        except (OSError, ValueError, UnicodeDecodeError):
            return None
        return t if valid_table(t) else None

    def refresh(self):
        """Fetch, parse and store a new table; return it. Raises FxError on
        any failure and leaves the cache as it was. Safe to call from a
        request thread or a scheduler; concurrent calls fetch once each,
        in turn."""
        with self.lock:
            return self._refresh()

    def _refresh(self):
        self.last_attempt = self.clock()
        try:
            with adminlog.services.call("ecb", "rate refresh"):
                body = http_get(ECB_URL)
            date, rates = parse_ecb(body)
            table = {"base": BASE, "date": date, "fetched_at": _now_iso(),
                     "rates": dict(sorted(rates.items()))}
            self._store(table)
        except FxError as e:
            self.last_error = str(e)
            raise
        except Exception as e:  # anything unexpected is still just "no new rates"
            self.last_error = "the exchange-rate update failed"
            sys.stderr.write("fx refresh failed: %r\n" % (e,))
            raise FxError(self.last_error)
        self.last_error = ""
        return table

    def _store(self, table):
        d = os.path.dirname(self.path)
        os.makedirs(d, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".fx-", suffix=".tmp", dir=d)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(table, f, indent=2)
                f.write("\n")
            os.replace(tmp, self.path)
        except OSError as e:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise FxError("the rate table could not be saved (%s)" % e.strerror)

    def get(self):
        """The current table, refreshing first if it is not today's.
        Returns None when no table is available. Never raises."""
        table = self.cached()
        if table and table["date"] == self.today():
            return table
        with self.lock:
            table = self.cached()  # another thread may just have refreshed
            if table and table["date"] == self.today():
                return table
            if self.last_attempt is not None and self.clock() - self.last_attempt < RETRY_INTERVAL:
                return table
            try:
                return self._refresh()
            except FxError:
                return table
