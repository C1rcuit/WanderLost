"""Admin Authentication settings: DATA_DIR/auth-settings.json (mode 600).

Standard library only. Two app-wide switches, changed by an admin in
Settings -> Admin -> Authentication (GET/PUT /api/admin/auth) and read on
every sign-in, so a change applies at once, with no restart:

    {
      "format": "wanderlost-auth-settings", "version": 1,
      "two_factor": false,          # the master 2FA switch (default OFF)
      "require_sso_remote": true,   # password sign-in only from local networks
                                    # while OIDC is on (default ON)
      "origin": "defaults" | "derived",   # how the file was first written
      "created_at": "...Z"
    }

The per-account part of 2FA lives with each account in users.json
("totp_enabled", see auth.py), so removing an account removes it too and an
admin's per-account "off" clears the flag and the secret in one write.

When is a code asked for? Only when all three hold: two_factor is on, the
account's totp_enabled is set, and the account has a CONFIRMED totp_secret.
Enabled but not yet enrolled: the password alone signs in and the account is
offered enrolment (never blocked). The master switch off suspends 2FA for
everyone without discarding anybody's enrolment.

require_sso_remote governs the sign-in routes only (/login, /login/2fa,
/redeem). It never opens first-admin setup to the internet: /setup stays
local-only (setupgate.py), whatever this says. While OIDC is not configured
there is no SSO to require, and password sign-in works from anywhere, as
before.

Migration (posture preservation). The file is written once, the first time
the settings are needed while accounts exist and the file is missing:

  * every account with a confirmed totp_secret gets totp_enabled;
  * two_factor is ON if there is at least one such account, else OFF;
  * require_sso_remote is ON.

So an install that had codes keeps them for exactly the accounts that had
them, and a fresh install (no accounts) uses the defaults: two_factor OFF,
require_sso_remote ON. With no accounts nothing is written (the setup gate
counts files in DATA_DIR as data; setupgate.py). After the file exists it is
authoritative and is never re-derived. users.json is written first, then
this file: if the process stops in between, the next start derives again
from the same accounts and arrives at the same answer. If the derivation
cannot be written at all (disk full, permissions), nothing is guessed: the
old rule holds (every account with a confirmed key gives its code;
legacy_codes) and the derivation is retried on the next sign-in.

A file that cannot be read (bad JSON, wrong types) is never overwritten and
fails STRICT: two_factor on and require_sso_remote on. Strict is safe here:
codes are then asked only of accounts that were enabled AND enrolled, so it
cannot lock out anyone who has not already set up an authenticator.
"""

import datetime as _dt
import json
import os
import tempfile
import threading

from .store import StoreError

FILE_NAME = "auth-settings.json"
FORMAT = "wanderlost-auth-settings"
VERSION = 1

DEFAULTS = {"two_factor": False, "require_sso_remote": True}
STRICT = {"two_factor": True, "require_sso_remote": True}
KEYS = tuple(DEFAULTS)


def _now_iso():
    return _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class AuthSettings:
    def __init__(self, root, users, log=None):
        self.path = os.path.join(root, FILE_NAME)
        self.users = users
        self.log = log or (lambda msg: None)
        self.lock = threading.RLock()
        self._cache = None
        self._stamp = None
        self._warned = None
        self.unreadable = False  # the file exists but cannot be used (STRICT applies)
        self.legacy_codes = False  # the migration could not be saved: enrolled accounts need codes

    # -- reading ------------------------------------------------------------------

    def _load(self):
        """The stored values, None when there is no file, or STRICT (logged
        once per change of the file) when it cannot be used."""
        try:
            st = os.stat(self.path)
        except FileNotFoundError:
            self._cache, self._stamp, self.unreadable = None, None, False
            return None
        stamp = (st.st_mtime_ns, st.st_size)
        if stamp == self._stamp and self._cache is not None:
            return self._cache
        try:
            with open(self.path, encoding="utf-8") as f:
                raw = json.load(f)
            if not isinstance(raw, dict) or any(not isinstance(raw.get(k), bool) for k in KEYS):
                raise ValueError("expected an object with true/false values for %s" % ", ".join(KEYS))
            out = {k: raw[k] for k in KEYS}
        except (OSError, ValueError, UnicodeDecodeError) as e:
            if self._warned != stamp:
                self._warned = stamp
                self.log("%s could not be used (%s): 2FA and the SSO rule run in their strict setting "
                         "until it is fixed" % (FILE_NAME, e))
            self._cache, self._stamp, self.unreadable = None, None, True
            return dict(STRICT)
        self._cache, self._stamp, self.unreadable = out, stamp, False
        return out

    def get(self):
        """{"two_factor": bool, "require_sso_remote": bool}. Derives and
        saves them first if this install has accounts but no file yet."""
        with self.lock:
            cur = self._load()
            if cur is not None:
                return dict(cur)
            try:
                if self.users.is_empty():
                    return dict(DEFAULTS)
            except StoreError:
                return dict(STRICT)  # users.json unreadable: its own 503 follows
            try:
                values = self._derive()
            except (OSError, StoreError) as e:
                # Could not write (disk full, permissions). Keep the old
                # posture rather than guess: STRICT, and legacy_codes tells the
                # server that every account with a confirmed key still needs
                # its code (as before these settings). Retried next time.
                self.legacy_codes = True
                self.log("%s could not be written (%s): two-step codes stay required for every enrolled "
                         "account until it can be" % (FILE_NAME, e))
                return dict(STRICT)
            self.legacy_codes = False
            return dict(values)

    def stored(self):
        """Is there a settings file (the derivation has run)?"""
        return os.path.lexists(self.path)

    # -- writing ------------------------------------------------------------------

    def _derive(self):
        """The one-time migration (see the module doc). Caller holds the lock."""
        enrolled = self.users.enable_two_factor_where_enrolled()
        values = {"two_factor": bool(enrolled), "require_sso_remote": True}
        self._save(values, "derived")
        self.log("%s created from the existing accounts: two-factor %s%s, password sign-in from outside "
                 "local networks refused while SSO is on" % (
                     FILE_NAME, "on" if enrolled else "off",
                     " (kept for %d enrolled account%s)" % (len(enrolled), "" if len(enrolled) == 1 else "s")
                     if enrolled else ""))
        return values

    def ensure(self):
        """At start: run the migration now if it is due (accounts, no file)."""
        self.get()

    def update(self, patch):
        """Strict: a partial {"two_factor"?, "require_sso_remote"?} of
        booleans. Refused (409) while there are no accounts, so nothing is
        written into a never-set-up data folder."""
        if not isinstance(patch, dict) or not patch:
            raise StoreError(400, "send two_factor and/or require_sso_remote")
        unknown = set(patch) - set(KEYS)
        if unknown:
            raise StoreError(400, "unknown authentication setting %r" % sorted(unknown)[0])
        for k, v in patch.items():
            if not isinstance(v, bool):
                raise StoreError(400, "%s must be true or false" % k)
        with self.lock:
            if self.users.is_empty():
                raise StoreError(409, "create the first admin account first")
            cur = self.get()
            if self.unreadable:
                # The file is there but unusable: do not paper over it.
                raise StoreError(409, "%s could not be read; fix or remove it on the server first" % FILE_NAME)
            cur.update(patch)
            self._save(cur, None)
            return dict(cur)

    def _save(self, values, origin):
        prev = {}
        try:
            with open(self.path, encoding="utf-8") as f:
                prev = json.load(f)
        except (OSError, ValueError, UnicodeDecodeError):
            prev = {}
        prev = prev if isinstance(prev, dict) else {}
        out = {"format": FORMAT, "version": VERSION}
        out.update({k: values[k] for k in KEYS})
        out["origin"] = origin or prev.get("origin") or "defaults"
        out["created_at"] = prev.get("created_at") or _now_iso()
        out["updated_at"] = _now_iso()
        d = os.path.dirname(self.path)
        fd, tmp = tempfile.mkstemp(prefix=".auth-settings-", suffix=".tmp", dir=d)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(out, f, indent=2)
                f.write("\n")
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise
        st = os.stat(self.path)
        self._cache, self._stamp = {k: values[k] for k in KEYS}, (st.st_mtime_ns, st.st_size)
