"""Accounts, sessions, sign-in throttling and trip roles (collaboration U1).

Standard library only. Everything here is policy-free storage and checking;
server.py decides who may call what.

Users live in DATA_DIR/users.json (mode 600, written atomically):

    {
      "users": [
        {"id": "u-3f9a1c2b7d4e", "username": "ada", "display_name": "Ada",
         "pw_hash": "scrypt$131072$8$1$<salt b64>$<hash b64>",   # "" until set
         "is_admin": true, "disabled": false, "created_at": "2026-12-03T10:00:00+00:00",
         "email": "ada@example.org",                              # optional; links an OIDC sign-in
         "totp_enabled": true,                                    # an admin switched 2FA on for it
         "totp_secret": "<base32>", "totp_last_step": 59000000,   # once 2FA is enrolled (confirmed)
         "oidc_issuer": "https://auth.example.org", "oidc_sub": "<sub>"}  # once linked
      ],
      "setup_tokens": [
        {"hash": "<sha256 hex of the token>", "user_id": "u-...", "purpose": "setup" | "reset",
         "created_at": "...", "expires_at": <epoch seconds>}
      ]
    }

Passwords are hashed with scrypt (SCRYPT_N/R/P below, a random salt per
user) and the parameters are stored with each hash, so they can be raised
later: a successful sign-in with older parameters re-hashes the password.
Setup tokens (account creation and password resets) are random, single-use,
short-lived (SETUP_TOKEN_TTL) and stored only as their SHA-256 digest.

Sessions are held in memory only (a restart signs everyone out), keyed by
the SHA-256 of the cookie value, with a per-session CSRF token.

Two-factor (password sign-ins only): a TOTP secret per account (totp.py).
It is a shared secret, so users.json holds it as it holds anything else
sensitive: plaintext, protected by the file's mode 600. A secret is written
only once a code from the authenticator app confirms it (enroll_totp), so an
abandoned enrolment leaves no trace on disk. Whether a code is asked for is
decided by the server from three things: the app-wide switch in
authsettings.py, the account's "totp_enabled" flag (set by an admin) and a
confirmed "totp_secret". Only all three together require a code; an account
that is enabled but not yet enrolled signs in with its password and is
offered enrolment, never blocked. An admin removes the secret with POST
/api/users/<id>/totp-reset (the account may enrol again), or switches 2FA
off for the account (flag and secret both go: set_two_factor).

OpenID Connect (oidc.py): an account is linked to a provider identity by
"oidc_issuer" + "oidc_sub". See UserStore.oidc_account() for linking and
auto-creation.
"""

import base64
import datetime as _dt
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import tempfile
import threading
import time

from . import totp
from .store import StoreError

# -- password hashing ---------------------------------------------------------

# scrypt cost: N=2^17, r=8, p=1 needs 128 MiB per hash and about 0.4 s on a
# small server. OpenSSL refuses anything over 32 MiB unless maxmem is raised,
# which scrypt_maxmem() does. Stored hashes carry their own parameters.
SCRYPT_N = 2 ** 17
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32
SALT_BYTES = 16
# Upper bounds accepted from a stored hash (a hand-edited users.json must not
# be able to make one sign-in allocate gigabytes).
SCRYPT_MAX_N, SCRYPT_MAX_R, SCRYPT_MAX_P = 2 ** 20, 32, 16
# At most this many scrypt computations at once (each needs 128 MiB).
SCRYPT_SLOTS = threading.BoundedSemaphore(2)

MIN_PASSWORD = 10
MAX_PASSWORD = 1024

# -- sessions and tokens --------------------------------------------------------

SESSION_IDLE = 14 * 86400       # a session unused this long ends
SESSION_ABSOLUTE = 60 * 86400   # every session ends this long after sign-in
SETUP_TOKEN_TTL = 48 * 3600     # account-setup and reset tokens

# -- sign-in throttling -----------------------------------------------------------

# Failures allowed before a lockout, per key; then the wait doubles with each
# further failure (1 s, 2 s, 4 s ... up to THROTTLE_MAX). A key is forgotten
# THROTTLE_FORGET seconds after its last failure. The per-IP allowance is
# larger because a reverse proxy makes many people share one address.
THROTTLE_FREE = {"user": 5, "ip": 20}
THROTTLE_MAX = 15 * 60
THROTTLE_FORGET = 3600
THROTTLE_KEYS_MAX = 10000

USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,31}$")
MAX_DISPLAY_NAME = 80
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,253}$")
MAX_EMAIL = 254

# -- two-factor sign-in ------------------------------------------------------------

PENDING_2FA_TTL = 300      # seconds between the password and the code
PENDING_2FA_TRIES = 5      # wrong codes before the password must be entered again
PENDING_2FA_MAX = 2000
ENROL_TTL = 600            # seconds to scan a new key and confirm it with a code
ENROL_TRIES = 5            # wrong confirmation codes before a new key must be started

# Trip roles, weakest first. "admin" is not a trip role: admins pass every
# check, and the server reports their access as "admin".
ROLE_RANK = {"viewer": 1, "editor": 2, "owner": 3, "admin": 4}
SHARE_ROLES = ("editor", "viewer")


def _now_iso():
    return _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat()


def scrypt_maxmem(n, r, p):
    """Enough memory for these parameters (OpenSSL needs about 128*r*(n+p+2))."""
    return 128 * r * (n + p + 2) + (1 << 20)


def _scrypt(password, salt, n, r, p, dklen):
    with SCRYPT_SLOTS:
        return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p,
                              maxmem=scrypt_maxmem(n, r, p), dklen=dklen)


def hash_password(password):
    """"scrypt$N$r$p$<salt b64>$<hash b64>" for a new password."""
    salt = secrets.token_bytes(SALT_BYTES)
    dk = _scrypt(password, salt, SCRYPT_N, SCRYPT_R, SCRYPT_P, SCRYPT_DKLEN)
    return "scrypt$%d$%d$%d$%s$%s" % (SCRYPT_N, SCRYPT_R, SCRYPT_P,
                                      base64.b64encode(salt).decode(), base64.b64encode(dk).decode())


def _parse_hash(stored):
    try:
        alg, n, r, p, salt, dk = stored.split("$")
        n, r, p = int(n), int(r), int(p)
        salt, dk = base64.b64decode(salt, validate=True), base64.b64decode(dk, validate=True)
    except (AttributeError, ValueError, TypeError):
        return None
    if alg != "scrypt" or not (2 <= n <= SCRYPT_MAX_N and n & (n - 1) == 0) \
            or not 1 <= r <= SCRYPT_MAX_R or not 1 <= p <= SCRYPT_MAX_P or not salt or not 16 <= len(dk) <= 64:
        return None
    return n, r, p, salt, dk


def verify_password(password, stored):
    """True when password matches the stored hash. Constant-time compare;
    a malformed hash is simply False."""
    parsed = _parse_hash(stored)
    if not parsed or not isinstance(password, str):
        return False
    n, r, p, salt, dk = parsed
    return hmac.compare_digest(_scrypt(password, salt, n, r, p, len(dk)), dk)


def needs_rehash(stored):
    parsed = _parse_hash(stored)
    return not parsed or parsed[:3] != (SCRYPT_N, SCRYPT_R, SCRYPT_P)


_dummy = {}


def dummy_hash():
    """A hash of a random password with the current parameters, made once
    (lazily) per parameter set. Unknown usernames are checked against it, so
    a sign-in takes as long whether or not the account exists."""
    key = (SCRYPT_N, SCRYPT_R, SCRYPT_P)
    if key not in _dummy:
        _dummy[key] = hash_password(secrets.token_urlsafe(16))
    return _dummy[key]


def check_new_password(password):
    if not isinstance(password, str) or len(password) < MIN_PASSWORD:
        raise StoreError(400, "a password needs at least %d characters" % MIN_PASSWORD)
    if len(password) > MAX_PASSWORD:
        raise StoreError(400, "a password is at most %d characters" % MAX_PASSWORD)


def token_digest(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


# -- the user store ---------------------------------------------------------------

def public_user(u):
    """A user as the API shows it: never the hash."""
    return {"id": u["id"], "username": u["username"], "display_name": u["display_name"],
            "is_admin": bool(u.get("is_admin")), "disabled": bool(u.get("disabled")),
            "created_at": u.get("created_at", ""), "has_password": bool(u.get("pw_hash")),
            "email": u.get("email") or "", "has_totp": bool(u.get("totp_secret")),
            "two_factor": bool(u.get("totp_enabled")), "oidc_linked": bool(u.get("oidc_sub"))}


def check_email(value):
    """A normalised e-mail address ("" clears it)."""
    if value is None or value == "":
        return ""
    if not isinstance(value, str) or len(value.strip()) > MAX_EMAIL or not EMAIL_RE.match(value.strip()):
        raise StoreError(400, "that is not an e-mail address")
    return value.strip().lower()


def directory_entry(u):
    return {"id": u["id"], "username": u["username"], "display_name": u["display_name"]}


class UserStore:
    """DATA_DIR/users.json. Reread when the file changes on disk (a hand
    edit), written atomically with mode 600."""

    def __init__(self, root):
        self.path = os.path.join(root, "users.json")
        self.lock = threading.RLock()
        self._data = None
        self._stamp = None

    # -- file ----------------------------------------------------------------

    def _read(self):
        with self.lock:
            try:
                st = os.stat(self.path)
            except FileNotFoundError:
                self._data, self._stamp = {"users": [], "setup_tokens": []}, None
                return self._data
            stamp = (st.st_mtime_ns, st.st_size)
            if self._data is not None and stamp == self._stamp:
                return self._data
            try:
                with open(self.path, encoding="utf-8") as f:
                    raw = json.load(f)
            except (ValueError, UnicodeDecodeError) as e:
                # Fail closed: an unreadable user file must not reopen the app
                # as if no accounts existed.
                raise StoreError(503, "users.json could not be read: %s" % e)
            self._data = self._normalise(raw)
            self._stamp = stamp
            return self._data

    @staticmethod
    def _normalise(raw):
        raw = raw if isinstance(raw, dict) else {}
        users, seen_ids, seen_names = [], set(), set()
        for u in raw.get("users") if isinstance(raw.get("users"), list) else []:
            if not isinstance(u, dict) or not isinstance(u.get("id"), str) or not isinstance(u.get("username"), str):
                continue
            name = u["username"].strip().lower()
            if not u["id"] or u["id"] in seen_ids or not name or name in seen_names:
                continue
            seen_ids.add(u["id"])
            seen_names.add(name)
            out = dict(u)
            out["username"] = name
            out["display_name"] = u.get("display_name") if isinstance(u.get("display_name"), str) and u["display_name"].strip() else name
            out["pw_hash"] = u.get("pw_hash") if isinstance(u.get("pw_hash"), str) else ""
            out["is_admin"] = u.get("is_admin") is True
            out["disabled"] = u.get("disabled") is True
            # Optional fields: dropped when malformed, so a bad hand edit
            # cannot half-enroll 2FA or half-link an identity.
            if not (isinstance(u.get("email"), str) and u["email"].strip()):
                out.pop("email", None)
            else:
                out["email"] = u["email"].strip().lower()
            if totp.decode_secret(u.get("totp_secret")) is None:
                out.pop("totp_secret", None)
                out.pop("totp_last_step", None)
            elif not isinstance(u.get("totp_last_step"), int):
                out["totp_last_step"] = -1
            if u.get("totp_enabled") is not True:
                out.pop("totp_enabled", None)
            if not (isinstance(u.get("oidc_sub"), str) and u["oidc_sub"] and isinstance(u.get("oidc_issuer"), str)):
                out.pop("oidc_sub", None)
                out.pop("oidc_issuer", None)
            users.append(out)
        tokens = [t for t in (raw.get("setup_tokens") if isinstance(raw.get("setup_tokens"), list) else [])
                  if isinstance(t, dict) and isinstance(t.get("hash"), str) and isinstance(t.get("user_id"), str)
                  and isinstance(t.get("expires_at"), (int, float))]
        out = dict(raw)
        out["users"], out["setup_tokens"] = users, tokens
        return out

    def _save(self, data):
        d = os.path.dirname(self.path)
        fd, tmp = tempfile.mkstemp(prefix=".users-", suffix=".tmp", dir=d)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
                f.write("\n")
                f.flush()
                os.fsync(f.fileno())
            if os.path.exists(self.path):
                shutil.copy2(self.path, self.path + ".bak")
                os.chmod(self.path + ".bak", 0o600)
            os.replace(tmp, self.path)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise
        st = os.stat(self.path)
        self._data, self._stamp = data, (st.st_mtime_ns, st.st_size)

    # -- reads -----------------------------------------------------------------

    def all(self):
        return [dict(u) for u in self._read()["users"]]

    def is_empty(self):
        return not self._read()["users"]

    def get(self, uid):
        for u in self._read()["users"]:
            if u["id"] == uid:
                return dict(u)
        return None

    def by_username(self, name):
        name = (name or "").strip().lower()
        for u in self._read()["users"]:
            if u["username"] == name:
                return dict(u)
        return None

    def first_admin_id(self):
        """The first admin in the file (the bootstrap admin): the owner of
        every trip that has no meta.json yet. None before the bootstrap."""
        try:
            users = self._read()["users"]
        except StoreError:
            return None
        return next((u["id"] for u in users if u["is_admin"]), None)

    # -- writes ----------------------------------------------------------------

    def _check_new(self, data, username, display_name):
        username = (username or "").strip().lower() if isinstance(username, str) else ""
        if not USERNAME_RE.match(username):
            raise StoreError(400, "a username is 2 to 32 characters: lower-case letters, digits, '.', '_' or '-', "
                                  "starting with a letter or digit")
        if any(u["username"] == username for u in data["users"]):
            raise StoreError(409, "that username is taken")
        return username, check_display_name(display_name, username)

    def create(self, username, display_name="", is_admin=False, pw_hash="", email="", extra=None):
        with self.lock:
            data = self._read()
            username, display_name = self._check_new(data, username, display_name)
            email = check_email(email)
            self._check_email_free(data["users"], email, None)
            user = {"id": "u-" + secrets.token_hex(6), "username": username, "display_name": display_name,
                    "pw_hash": pw_hash, "is_admin": bool(is_admin), "disabled": False, "created_at": _now_iso()}
            if email:
                user["email"] = email
            user.update(extra or {})
            new = dict(data, users=data["users"] + [user])
            self._save(new)
            return dict(user)

    @staticmethod
    def _check_email_free(users, email, uid):
        if email and any(u.get("email") == email and u["id"] != uid for u in users):
            raise StoreError(409, "another account already has that e-mail address")

    def create_first_admin(self, username, display_name, pw_hash):
        """The bootstrap: only while there are no users at all (409 after)."""
        with self.lock:
            if self._read()["users"]:
                raise StoreError(409, "accounts are already set up")
            return self.create(username, display_name, True, pw_hash)

    def update(self, uid, fn):
        """fn(user copy) -> None, under the lock; the result is saved."""
        with self.lock:
            data = self._read()
            users = [dict(u) for u in data["users"]]
            for u in users:
                if u["id"] == uid:
                    fn(u, users)
                    self._save(dict(data, users=users))
                    return dict(u)
            raise StoreError(404, "no such user")

    def set_password_hash(self, uid, pw_hash):
        def apply(u, _):
            u["pw_hash"] = pw_hash
        return self.update(uid, apply)

    def set_email(self, u, users, email):
        """For use inside update(): set or clear an account's e-mail."""
        email = check_email(email)
        self._check_email_free(users, email, u["id"])
        if email:
            u["email"] = email
        else:
            u.pop("email", None)

    # -- two-factor --------------------------------------------------------------

    def enroll_totp(self, uid, secret, code):
        """Store `secret` as the account's 2FA once `code` proves the app
        has it. True on success; False for a wrong code (nothing stored)."""
        step = totp.verify(secret, code)
        if step is None:
            return False

        def apply(u, _):
            u["totp_secret"], u["totp_last_step"] = secret, step
        self.update(uid, apply)
        return True

    def accept_totp(self, uid, code):
        """Check a code against the enrolled secret and burn its time step
        (under the lock, so two racing requests cannot both use one code).
        True when accepted."""
        with self.lock:
            u = self.get(uid)
            if not u or not u.get("totp_secret"):
                return False
            step = totp.verify(u["totp_secret"], code, u.get("totp_last_step", -1))
            if step is None:
                return False

            def apply(x, _):
                x["totp_last_step"] = step
            self.update(uid, apply)
            return True

    def clear_totp(self, uid):
        """Remove the account's authenticator (its "enabled" flag stays: the
        account may enrol again)."""
        def apply(u, _):
            u.pop("totp_secret", None)
            u.pop("totp_last_step", None)
        return self.update(uid, apply)

    def set_two_factor(self, uid, enabled):
        return self.update(uid, lambda u, _: set_two_factor(u, enabled))

    def enable_two_factor_where_enrolled(self):
        """The one-time migration (authsettings.py): every account with a
        confirmed secret gets the per-account flag, in one write. Returns the
        ids flagged."""
        with self.lock:
            data = self._read()
            users = [dict(u) for u in data["users"]]
            ids = []
            for u in users:
                if u.get("totp_secret"):
                    u["totp_enabled"] = True
                    ids.append(u["id"])
            if ids:
                self._save(dict(data, users=users))
            return ids

    # -- OpenID Connect --------------------------------------------------------------

    def oidc_account(self, claims):
        """The account an OIDC sign-in acts as, linking or creating it.
        Returns (user, how): how is "sub" (already linked), "username" or
        "email" (linked now) or "created".

        1. An account already linked to this issuer + sub.
        2. Otherwise an unlinked account whose username is the
           preferred_username claim, and/or whose e-mail is the email claim
           (an email the provider marks email_verified: false is not used).
           If the two name different accounts, nothing is linked (409): an
           admin sorts it out. An account linked to a different identity is
           never re-linked.
        3. Otherwise a new non-admin account without a password, named from
           preferred_username (409 if that is not a valid, free username).

        No account is created while there are no accounts at all: the first
        admin is made at /setup."""
        iss, sub = claims["iss"], claims["sub"]
        uname = claims.get("preferred_username")
        uname = uname.strip().lower() if isinstance(uname, str) else ""
        email = claims.get("email") if claims.get("email_verified") is not False else None
        try:
            email = check_email(email) if isinstance(email, str) else ""
        except StoreError:
            email = ""
        with self.lock:
            data = self._read()
            users = data["users"]
            for u in users:
                if u.get("oidc_sub") == sub and u.get("oidc_issuer") == iss:
                    return dict(u), "sub"
            by_name = next((u for u in users if uname and u["username"] == uname), None)
            by_mail = next((u for u in users if email and u.get("email") == email), None)
            if by_name and by_mail and by_name["id"] != by_mail["id"]:
                raise StoreError(409, "this sign-in matches two different accounts (one by username, one by "
                                      "e-mail); an admin needs to resolve it")
            match, how = (by_name, "username") if by_name else (by_mail, "email")
            if match:
                if match.get("oidc_sub"):
                    raise StoreError(409, "the matching account is already linked to another identity")

                def link(u, _):
                    u["oidc_issuer"], u["oidc_sub"] = iss, sub
                    if email and not u.get("email"):
                        u["email"] = email
                return self.update(match["id"], link), how
            if not users:
                raise StoreError(403, "no accounts exist yet: create the first admin at /setup")
            if not USERNAME_RE.match(uname):
                raise StoreError(409, "the provider's username is not a valid Wanderlost username; "
                                      "an admin can create the account (with this e-mail) instead")
            if any(u["username"] == uname for u in users):
                raise StoreError(409, "that username is taken")
            name = claims.get("name") if isinstance(claims.get("name"), str) and claims["name"].strip() else uname
            try:
                name = check_display_name(name, uname)
            except StoreError:
                name = uname
            user = self.create(uname, name, False, "", email,
                               extra={"oidc_issuer": iss, "oidc_sub": sub})
            return user, "created"

    # -- setup tokens --------------------------------------------------------

    def issue_token(self, uid, purpose):
        """A new single-use token for uid (replacing any earlier one).
        Returns (token, expires_at). Only its digest is stored."""
        token = secrets.token_urlsafe(32)
        expires = int(time.time()) + SETUP_TOKEN_TTL
        with self.lock:
            data = self._read()
            if not any(u["id"] == uid for u in data["users"]):
                raise StoreError(404, "no such user")
            now = time.time()
            keep = [t for t in data["setup_tokens"] if t["user_id"] != uid and t["expires_at"] > now]
            keep.append({"hash": token_digest(token), "user_id": uid, "purpose": purpose,
                         "created_at": _now_iso(), "expires_at": expires})
            self._save(dict(data, setup_tokens=keep))
        return token, expires

    def _find_token(self, data, token):
        if not isinstance(token, str) or not token or len(token) > 200:
            return None
        digest = token_digest(token.strip())
        now = time.time()
        for t in data["setup_tokens"]:
            if hmac.compare_digest(t["hash"], digest) and t["expires_at"] > now:
                return t
        return None

    def peek_token(self, token):
        """The user a valid, unexpired token is for, or None."""
        t = self._find_token(self._read(), token)
        if not t:
            return None
        u = self.get(t["user_id"])
        return u if u and not u["disabled"] else None

    def redeem_token(self, token, pw_hash):
        """Set the password of the token's user and burn the token. Raises
        a 400 for a token that is unknown, used, expired or for a disabled
        account (one message for all)."""
        with self.lock:
            data = self._read()
            t = self._find_token(data, token)
            users = [dict(u) for u in data["users"]]
            user = next((u for u in users if t and u["id"] == t["user_id"]), None)
            if not t or not user or user["disabled"]:
                raise StoreError(400, "this setup code is not valid: it may have expired or been used already")
            user["pw_hash"] = pw_hash
            tokens = [x for x in data["setup_tokens"] if x is not t and x["expires_at"] > time.time()]
            self._save(dict(data, users=users, setup_tokens=tokens))
            return dict(user)


def set_two_factor(u, enabled):
    """An admin's per-account 2FA switch, applied to a user record (inside
    UserStore.update). On: the flag only (the account then enrols itself).
    Off: the flag AND any authenticator are removed, so 2FA is never left
    half on."""
    if enabled:
        u["totp_enabled"] = True
    else:
        for k in ("totp_enabled", "totp_secret", "totp_last_step"):
            u.pop(k, None)


def check_display_name(value, fallback=""):
    if value is None or value == "":
        value = fallback
    if not isinstance(value, str) or not value.strip():
        raise StoreError(400, "a display name is required")
    value = " ".join(value.split())
    if len(value) > MAX_DISPLAY_NAME:
        raise StoreError(400, "a display name is at most %d characters" % MAX_DISPLAY_NAME)
    return value


# -- sessions --------------------------------------------------------------------

class Sessions:
    """In-memory sessions. The table is keyed by the SHA-256 of the cookie
    value, so even a memory dump does not hold usable cookies. Each session:
    {"user_id": "u-..." or None, "kind": "user" | "breakglass",
     "created": t, "seen": t, "csrf": "<token>"}."""

    def __init__(self):
        self.lock = threading.Lock()
        self.table = {}

    def create(self, user_id, kind, method=None):
        """method: how the person signed in ("password" or "oidc"), or None."""
        token = secrets.token_urlsafe(32)
        now = time.time()
        sess = {"user_id": user_id, "kind": kind, "created": now, "seen": now, "csrf": secrets.token_urlsafe(32),
                "method": method}
        with self.lock:
            self._prune(now)
            self.table[token_digest(token)] = sess
        return token, sess

    def get(self, token, touch=True):
        """The live session for a cookie value (touching its idle clock
        unless touch is False), or None."""
        if not token or len(token) > 200:
            return None
        key = token_digest(token)
        now = time.time()
        with self.lock:
            sess = self.table.get(key)
            if not sess:
                return None
            if now - sess["seen"] > SESSION_IDLE or now - sess["created"] > SESSION_ABSOLUTE:
                del self.table[key]
                return None
            if touch:
                sess["seen"] = now
            return dict(sess, key=key)

    def revoke(self, token=None, key=None):
        key = key or (token_digest(token) if token else None)
        with self.lock:
            self.table.pop(key, None)

    def revoke_where(self, pred):
        with self.lock:
            for k in [k for k, s in self.table.items() if pred(s)]:
                del self.table[k]

    def revoke_user(self, uid):
        self.revoke_where(lambda s: s["user_id"] == uid)

    def _prune(self, now):
        for k in [k for k, s in self.table.items()
                  if now - s["seen"] > SESSION_IDLE or now - s["created"] > SESSION_ABSOLUTE]:
            del self.table[k]


class PendingSignIns:
    """Password accepted, code not yet: in memory, keyed by the SHA-256 of
    the wl_2fa cookie. {"user_id", "created", "tries"}. Only for an account
    that must give a code (2FA on and enrolled): enrolment never happens
    here, it happens after a session exists (PendingEnrolments). Short-lived
    (PENDING_2FA_TTL) and dropped after PENDING_2FA_TRIES wrong codes, so
    the password must be given again."""

    def __init__(self):
        self.lock = threading.Lock()
        self.table = {}

    def create(self, user_id):
        token = secrets.token_urlsafe(32)
        now = time.time()
        with self.lock:
            for k in [k for k, p in self.table.items() if now - p["created"] > PENDING_2FA_TTL]:
                del self.table[k]
            while len(self.table) >= PENDING_2FA_MAX:
                del self.table[min(self.table, key=lambda k: self.table[k]["created"])]
            self.table[token_digest(token)] = {"user_id": user_id, "created": now, "tries": 0}
        return token

    def get(self, token):
        if not token or len(token) > 200:
            return None
        key = token_digest(token)
        with self.lock:
            p = self.table.get(key)
            if p and time.time() - p["created"] > PENDING_2FA_TTL:
                del self.table[key]
                p = None
            return dict(p, key=key) if p else None

    def failed(self, key):
        """Count a wrong code; True when the pending sign-in is now over."""
        with self.lock:
            p = self.table.get(key)
            if not p:
                return True
            p["tries"] += 1
            if p["tries"] >= PENDING_2FA_TRIES:
                del self.table[key]
                return True
            return False

    def drop(self, key):
        with self.lock:
            self.table.pop(key, None)

    def drop_user(self, uid):
        with self.lock:
            for k in [k for k, p in self.table.items() if p["user_id"] == uid]:
                del self.table[k]


class PendingEnrolments:
    """A signed-in account setting up (or replacing) its authenticator: the
    new, not-yet-confirmed secret, in memory only, keyed by the session (the
    SHA-256 key Sessions uses). {"user_id", "secret", "created", "tries"}.
    Nothing reaches users.json until UserStore.enroll_totp() accepts a code,
    so walking away (Skip, Back, closing the tab) leaves the account exactly
    as it was. One per session; starting again replaces it."""

    def __init__(self):
        self.lock = threading.Lock()
        self.table = {}

    def _prune(self, now):
        for k in [k for k, p in self.table.items() if now - p["created"] > ENROL_TTL]:
            del self.table[k]
        while len(self.table) >= PENDING_2FA_MAX:
            del self.table[min(self.table, key=lambda k: self.table[k]["created"])]

    def start(self, session_key, user_id):
        now = time.time()
        rec = {"user_id": user_id, "secret": totp.new_secret(), "created": now, "tries": 0}
        with self.lock:
            self._prune(now)
            self.table[session_key] = rec
        return dict(rec)

    def get(self, session_key, user_id):
        """The live pending enrolment for this session and account, or None."""
        with self.lock:
            p = self.table.get(session_key)
            if p and (time.time() - p["created"] > ENROL_TTL or p["user_id"] != user_id):
                del self.table[session_key]
                p = None
            return dict(p) if p else None

    def failed(self, session_key):
        """Count a wrong code; True when this key is now used up."""
        with self.lock:
            p = self.table.get(session_key)
            if not p:
                return True
            p["tries"] += 1
            if p["tries"] >= ENROL_TRIES:
                del self.table[session_key]
                return True
            return False

    def drop(self, session_key):
        with self.lock:
            self.table.pop(session_key, None)

    def drop_user(self, uid):
        with self.lock:
            for k in [k for k, p in self.table.items() if p["user_id"] == uid]:
                del self.table[k]


# -- throttling ------------------------------------------------------------------

class Throttle:
    """Failure counters per key ("ip:<addr>", "user:<name>") with an
    exponential lockout. In memory; a restart forgets them."""

    def __init__(self):
        self.lock = threading.Lock()
        self.table = {}  # key -> [failures, last_failure, locked_until]

    def wait(self, keys):
        """Seconds until these keys may try again (0 when free)."""
        now = time.time()
        with self.lock:
            out = 0
            for k in keys:
                rec = self.table.get(k)
                if rec and now - rec[1] > THROTTLE_FORGET:
                    del self.table[k]
                    continue
                if rec:
                    out = max(out, rec[2] - now)
            return max(0, int(out + 0.999))

    def fail(self, keys):
        now = time.time()
        with self.lock:
            if len(self.table) > THROTTLE_KEYS_MAX:
                for k in [k for k, r in self.table.items() if now - r[1] > THROTTLE_FORGET]:
                    del self.table[k]
            for k in keys:
                rec = self.table.get(k)
                if not rec or now - rec[1] > THROTTLE_FORGET:
                    rec = [0, now, 0]
                rec[0] += 1
                rec[1] = now
                over = rec[0] - THROTTLE_FREE.get(k.split(":", 1)[0], 5)
                if over > 0:
                    rec[2] = now + min(THROTTLE_MAX, 2 ** (over - 1))
                self.table[k] = rec

    def clear(self, keys):
        with self.lock:
            for k in keys:
                self.table.pop(k, None)
