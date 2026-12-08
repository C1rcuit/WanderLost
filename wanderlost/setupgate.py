"""The first-admin setup state: when may an app with no accounts be used?

Standard library only. Audit finding M2 (2026-12-07): the app used to run
"open" (every request admin-equivalent) whenever users.json had no accounts,
so a lost or never-mounted users.json opened it to the internet. Now an empty
account list fails CLOSED unless first-run setup is deliberately armed, and
setup mode is reachable only from local peers (locality.py).

Three states, decided per request from what is on disk:

    NORMAL   at least one account exists: the usual sign-in gate.
    SETUP    no accounts, and setup is armed: local requests only; the
             first-admin page (/setup) works, and without a shared password
             local requests act as the admin-equivalent "open" principal.
    LOCKED   no accounts and setup not armed: every request is refused
             with 503 (no sign-in of any kind, OIDC included).

Two things arm setup:

    WANDERLOST_INITIAL_SETUP=on   (environment) the first-run switch. It counts
        only for a genuinely new install: no setup-complete marker, a data
        folder that held no app data when the server started, and
        WANDERLOST_REQUIRE_SIGNIN not on. Once the first admin exists the
        marker is written and the variable has no effect again, so a restart
        never re-arms setup.

    DATA_DIR/initial-setup.arm    (a file the operator creates on the host)
        the deliberate re-arm, for recovery. It overrides the marker, existing
        data and WANDERLOST_REQUIRE_SIGNIN. It must be a regular file (not a
        symlink) and, when a marker exists, newer than the marker, so a stale
        copy brought back by a restore does not count. The app deletes it when
        the first admin is created, and whenever it finds accounts.

No HTTP route can arm setup: both switches live on the host.

The marker, DATA_DIR/setup-complete.json (mode 600), records that setup was
done: {"format": "wanderlost-setup-complete", "version": 1, "completed_at"}.
It holds no credentials. It is written when the first admin is created and
re-created whenever the app finds accounts without it (existing installs gain
it on their first start), so losing users.json later is recognised as a loss,
not a first run.

A users.json that cannot be read is not handled here: UserStore raises its
503 as before (corrupt files fail closed).
"""

import datetime as _dt
import json
import os
import stat
import sys
import tempfile
import threading

MARKER_NAME = "setup-complete.json"
ARM_NAME = "initial-setup.arm"
MARKER_FORMAT = "wanderlost-setup-complete"
MARKER_VERSION = 1

NORMAL, SETUP, LOCKED = "normal", "setup", "locked"

# Why the app is LOCKED (for the log and for local requests only).
REASONS = {
    "marker": "Setup was completed on this data folder, but no accounts were found: "
              "users.json is missing or holds no accounts.",
    "data": "The data folder holds trips or other data but no accounts, so this is not a first run.",
    "require-signin": "WANDERLOST_REQUIRE_SIGNIN is on and no accounts exist.",
    "not-armed": "No accounts exist and first-run setup is not armed.",
}

RECOVERY = (
    "Recovery is done on the server itself, never through the web:\n"
    "  (a) Restore users.json from a backup into the data folder (DATA_DIR). The app\n"
    "      picks it up on the next request; restarting the service also works.\n"
    "  (b) Or re-arm first-admin setup: create the file " + ARM_NAME + " in the data\n"
    "      folder (for example: touch \"$DATA_DIR/" + ARM_NAME + "\"), optionally restart,\n"
    "      then open /setup from the home network and create an admin account.\n"
    "      The file is removed automatically when that account is created.")

# Top-level entries a never-set-up server may create on its own; anything
# else in DATA_DIR counts as app data. The directories count when they hold
# anything that is not a dotfile (temp files).
_BYPRODUCT_DIRS = ("trips", "flights", ".trash", "admin")
_BYPRODUCT_FILES = ("fx-rates.json", ARM_NAME)
_EMPTY_ENOUGH = ("admin",)  # logs only: never "data", whatever they hold


def holds_app_data(root):
    """Does DATA_DIR hold trips or other app data (anything a fresh install
    would not)? A missing folder holds none. Errors count as data (closed)."""
    try:
        names = os.listdir(root)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    for name in names:
        path = os.path.join(root, name)
        if name in _BYPRODUCT_FILES:
            continue
        if name in _BYPRODUCT_DIRS:
            if name in _EMPTY_ENOUGH:
                continue
            try:
                if os.path.islink(path) or not os.path.isdir(path):
                    return True
                if any(not n.startswith(".") or name == ".trash" for n in os.listdir(path)):
                    return True
            except OSError:
                return True
            continue
        if name.startswith(".") and name not in (".trash",):
            continue  # an interrupted atomic write's temp file
        return True
    return False


def _log(msg):
    if not os.environ.get("WANDERLOST_QUIET"):
        sys.stderr.write("wanderlost: %s\n" % msg)


def _now_iso():
    return _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class SetupGate:
    def __init__(self, root, initial_setup=False, require_signin=False, log=None):
        self.root = root
        self.marker_path = os.path.join(root, MARKER_NAME)
        self.arm_path = os.path.join(root, ARM_NAME)
        self.initial_setup = bool(initial_setup)
        self.require_signin = bool(require_signin)
        self.log = log or _log
        self.lock = threading.Lock()
        # Read BEFORE the store creates its folders: did the data folder
        # hold app data when this server started? Latched, so a trip made
        # during first-run setup does not lock the app mid-setup.
        self.fresh_at_start = not holds_app_data(root)

    # -- on-disk switches ---------------------------------------------------------

    def _lstat(self, path):
        try:
            return os.lstat(path)
        except OSError:
            return None

    def marker_present(self):
        return self._lstat(self.marker_path) is not None

    def marker(self):
        """The marker's contents, or None (absent or unreadable)."""
        try:
            with open(self.marker_path, encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else None
        except (OSError, ValueError, UnicodeDecodeError):
            return None

    def rearmed(self):
        """Is DATA_DIR/initial-setup.arm a regular file, newer than any marker?"""
        st = self._lstat(self.arm_path)
        if st is None or not stat.S_ISREG(st.st_mode):
            return False
        mk = self._lstat(self.marker_path)
        return mk is None or st.st_mtime_ns > mk.st_mtime_ns

    # -- the state ------------------------------------------------------------

    def state(self, accounts_exist):
        """(NORMAL | SETUP | LOCKED, reason). `accounts_exist` comes from
        UserStore (which raises its own 503 for an unreadable file)."""
        if accounts_exist:
            self.ensure_complete()
            return NORMAL, ""
        if self.rearmed():
            return SETUP, "rearmed"
        if self.marker_present():
            return LOCKED, "marker"
        if not self.fresh_at_start:
            return LOCKED, "data"
        if self.require_signin:
            return LOCKED, "require-signin"
        if self.initial_setup:
            return SETUP, "initial"
        return LOCKED, "not-armed"

    # -- writes -----------------------------------------------------------------

    def _write_marker(self):
        fd, tmp = tempfile.mkstemp(prefix=".setup-", suffix=".tmp", dir=self.root)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"format": MARKER_FORMAT, "version": MARKER_VERSION, "completed_at": _now_iso()}, f)
                f.write("\n")
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.marker_path)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise

    def _disarm(self):
        if self._lstat(self.arm_path) is None:
            return
        try:
            os.unlink(self.arm_path)
            self.log("first-admin setup disarmed: removed %s" % ARM_NAME)
        except OSError as e:
            self.log("could not remove %s: %s (it no longer counts: the marker is newer)" % (ARM_NAME, e))

    def ensure_complete(self):
        """Accounts exist: the marker must exist and no arm file may linger.
        Cheap (two lstat calls) once both hold; failures are logged, never
        raised (a populated account store always works as before)."""
        if self._lstat(self.marker_path) is not None and self._lstat(self.arm_path) is None:
            return
        with self.lock:
            if self._lstat(self.marker_path) is None:
                try:
                    self._write_marker()
                    self.log("setup-complete marker written (%s)" % MARKER_NAME)
                except OSError as e:
                    self.log("could not write %s: %s" % (MARKER_NAME, e))
            self._disarm()

    def completed(self):
        """The first admin was just created: a fresh marker (newer than any
        arm file) and the arm file removed."""
        with self.lock:
            try:
                self._write_marker()
            except OSError as e:
                self.log("could not write %s: %s" % (MARKER_NAME, e))
            self._disarm()
