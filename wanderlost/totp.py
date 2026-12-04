"""Time-based one-time passwords (RFC 6238, over HOTP, RFC 4226).

Standard library only. The second factor for password sign-ins: authenticator
apps (Aegis, Google Authenticator, 1Password, ...) read the otpauth:// URI or
the base32 secret and show a fresh 6-digit code every 30 seconds.

A code is accepted for the current 30-second step or one step either side
(clock drift), and only for a step later than the last one accepted for that
account, so a code cannot be used twice (replay) and an older code cannot be
used after a newer one.
"""

import base64
import hashlib
import hmac
import secrets
import struct
import time
import urllib.parse

DIGITS = 6
STEP = 30          # seconds per code
WINDOW = 1         # steps accepted either side of now
SECRET_BYTES = 20  # 160 bits, RFC 4226's recommended length
ISSUER = "Wanderlost"


def clock():
    """Seconds since the epoch. Module-level so tests can substitute it."""
    return time.time()


def new_secret():
    """A random secret, base32 without padding (what authenticator apps take)."""
    return base64.b32encode(secrets.token_bytes(SECRET_BYTES)).decode("ascii").rstrip("=")


def decode_secret(secret):
    """The key bytes of a base32 secret (spaces, case and padding tolerated);
    None when it is not valid base32."""
    if not isinstance(secret, str):
        return None
    s = "".join(secret.split()).upper().rstrip("=")
    if not s:
        return None
    try:
        return base64.b32decode(s + "=" * (-len(s) % 8))
    except (ValueError, TypeError):
        return None


def hotp(key, counter, digits=DIGITS, digest=hashlib.sha1):
    """RFC 4226 HOTP value for `counter`, as a zero-padded string."""
    mac = hmac.new(key, struct.pack(">Q", counter), digest).digest()
    offset = mac[-1] & 0x0F
    code = struct.unpack(">I", mac[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(code % (10 ** digits)).zfill(digits)


def step_at(t, step=STEP):
    return int(t // step)


def code_at(secret, t, digits=DIGITS, digest=hashlib.sha1):
    """The TOTP code for base32 `secret` at time t."""
    return hotp(decode_secret(secret), step_at(t), digits, digest)


def normalise_code(code):
    """The digits of what the person typed ("123 456" -> "123456"), or ""."""
    if not isinstance(code, str):
        return ""
    c = "".join(code.split())
    return c if len(c) == DIGITS and c.isdigit() else ""


def verify(secret, code, last_step=None, now=None):
    """The time step a code matches, or None.

    Accepts the current step +/- WINDOW, but only steps later than
    `last_step` (the last one accepted for this account): the caller stores
    the returned step, so each code works once."""
    key = decode_secret(secret)
    code = normalise_code(code)
    if not key or not code:
        return None
    now = clock() if now is None else now
    current = step_at(now)
    floor = last_step if isinstance(last_step, int) else -1
    match = None
    # Check every candidate (no early exit) so timing does not say which one.
    for s in range(current - WINDOW, current + WINDOW + 1):
        if hmac.compare_digest(hotp(key, s), code) and s > floor and match is None:
            match = s
    return match


def otpauth_uri(secret, account, issuer=ISSUER):
    """The otpauth://totp/ URI authenticator apps read (key-uri-format)."""
    label = urllib.parse.quote("%s:%s" % (issuer, account), safe=":@")
    query = urllib.parse.urlencode({"secret": secret, "issuer": issuer, "algorithm": "SHA1",
                                    "digits": DIGITS, "period": STEP})
    return "otpauth://totp/%s?%s" % (label, query)


def group(secret, size=4):
    """The secret in groups of four, easier to type by hand."""
    return " ".join(secret[i:i + size] for i in range(0, len(secret), size))
