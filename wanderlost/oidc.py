"""OpenID Connect sign-in (authorization code flow) against one provider.

Standard library only. Configuration comes from the environment, never from
DATA_DIR or the repository:

    WANDERLOST_OIDC_ISSUER        the provider, e.g. https://auth.example.com (no
                                  default: required when the secret is set);
                                  discovery is <issuer>/.well-known/openid-configuration
    WANDERLOST_OIDC_CLIENT_ID     this app's client id (default "wanderlost")
    WANDERLOST_OIDC_SECRET        the client secret; unset = OIDC off (the app
                                  behaves exactly as without this module)
    WANDERLOST_OIDC_REDIRECT_URI  the callback URL(s) registered with the provider,
                                  each <origin>/oidc/callback; several may be given,
                                  comma-separated (the one whose host matches the
                                  request is used, else the first)

The flow, and what is checked:

1. /oidc/start makes a random `state`, `nonce` and PKCE verifier, keeps them
   in memory (single use, PENDING_TTL), puts `state` in a cookie for this
   browser and redirects to the provider's authorization endpoint.
2. /oidc/callback needs the same `state` in the query and the cookie, and the
   pending record for it (removed on first use). The code is exchanged at the
   token endpoint over TLS with client_secret_basic and the PKCE verifier.
3. The ID token's signature is verified against the provider's JWKS (RS256,
   RS384 or RS512; RSA keys of 2048 bits or more; any other algorithm,
   including "none", is refused). Its claims must hold: iss is the issuer,
   aud contains the client id (and azp names it when aud lists others), exp
   is in the future, iat is not in the future, nonce is the one we sent, sub
   is present.
4. The userinfo endpoint is called with the access token and its `sub` must
   equal the ID token's (OIDC Core 5.3.2). Userinfo supplies the profile
   claims (preferred_username, email, email_verified, name); newer Authelia
   versions leave them out of the ID token.

Only https:// provider URLs are used, except on a loopback host.
"""

import base64
import hashlib
import hmac
import ipaddress
import json
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from . import adminlog

DEFAULT_CLIENT_ID = "wanderlost"
CALLBACK_PATH = "/oidc/callback"
SCOPES = "openid profile email"

PENDING_TTL = 600         # seconds a sign-in may take at the provider
PENDING_MAX = 2000        # pending sign-ins held at once (oldest dropped)
DISCOVERY_TTL = 3600      # provider metadata is refetched after this
JWKS_REFETCH_MIN = 60     # an unknown key id refetches the JWKS at most this often
LEEWAY = 60               # clock skew allowed on exp / iat
HTTP_TIMEOUT = 10
MAX_RESPONSE = 1 << 20
MIN_RSA_BITS = 2048

# DER DigestInfo prefixes for EMSA-PKCS1-v1_5 (RFC 8017, section 9.2 note 1).
DIGEST_INFO = {
    "RS256": ("sha256", bytes.fromhex("3031300d060960864801650304020105000420")),
    "RS384": ("sha384", bytes.fromhex("3041300d060960864801650304020205000430")),
    "RS512": ("sha512", bytes.fromhex("3051300d060960864801650304020305000440")),
}


class OIDCError(Exception):
    """A failed sign-in. The message is for the log; people see a generic one."""


# -- helpers --------------------------------------------------------------------

def b64url_decode(s):
    if not isinstance(s, str):
        raise OIDCError("expected a base64url string")
    try:
        return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))
    except (ValueError, TypeError):
        raise OIDCError("bad base64url")


def b64url(data):
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _loopback(host):
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def check_url(url, what):
    p = urllib.parse.urlsplit(url or "")
    if p.scheme == "https" and p.hostname:
        return url
    if p.scheme == "http" and p.hostname and _loopback(p.hostname):
        return url
    raise OIDCError("%s must be an https URL: %r" % (what, url))


def rsa_verify(n, e, message, signature, alg):
    """RSASSA-PKCS1-v1_5 verification (RFC 8017 8.2.2) with stdlib integers.
    Rebuilds the expected encoded message and compares it whole, so there is
    no parsing of attacker-shaped padding."""
    if alg not in DIGEST_INFO:
        return False
    hname, prefix = DIGEST_INFO[alg]
    k = (n.bit_length() + 7) // 8
    if n.bit_length() < MIN_RSA_BITS or len(signature) != k:
        return False
    s = int.from_bytes(signature, "big")
    if s >= n:
        return False
    em = pow(s, e, n).to_bytes(k, "big")
    t = prefix + hashlib.new(hname, message).digest()
    if k < len(t) + 11:
        return False
    expected = b"\x00\x01" + b"\xff" * (k - len(t) - 3) + b"\x00" + t
    return hmac.compare_digest(em, expected)


def jwk_rsa(key):
    """(n, e) of an RSA JWK, or None."""
    if not isinstance(key, dict) or key.get("kty") != "RSA":
        return None
    try:
        n = int.from_bytes(b64url_decode(key["n"]), "big")
        e = int.from_bytes(b64url_decode(key["e"]), "big")
    except (KeyError, OIDCError):
        return None
    return (n, e) if n and e > 1 else None


def split_jwt(token):
    """(header, claims, signing input bytes, signature bytes) of a compact JWS."""
    if not isinstance(token, str) or token.count(".") != 2:
        raise OIDCError("the ID token is not a compact JWS")
    h, c, s = token.split(".")
    try:
        header = json.loads(b64url_decode(h))
        claims = json.loads(b64url_decode(c))
    except ValueError:
        raise OIDCError("the ID token is not JSON")
    if not isinstance(header, dict) or not isinstance(claims, dict):
        raise OIDCError("the ID token is not a JSON object")
    return header, claims, (h + "." + c).encode("ascii"), b64url_decode(s)


# -- configuration -----------------------------------------------------------------

class Settings:
    def __init__(self, env):
        self.issuer = (env.get("WANDERLOST_OIDC_ISSUER") or "").strip().rstrip("/")
        self.client_id = (env.get("WANDERLOST_OIDC_CLIENT_ID") or DEFAULT_CLIENT_ID).strip()
        self.secret = env.get("WANDERLOST_OIDC_SECRET") or ""
        raw = env.get("WANDERLOST_OIDC_REDIRECT_URI") or ""
        self.redirect_uris = [u.strip() for u in raw.replace(" ", ",").split(",") if u.strip()]
        self.problem = ""
        if self.secret:
            if not self.redirect_uris:
                self.problem = "WANDERLOST_OIDC_REDIRECT_URI is not set"
            for u in self.redirect_uris:
                p = urllib.parse.urlsplit(u)
                if p.scheme not in ("https", "http") or not p.netloc or p.path != CALLBACK_PATH or p.query:
                    self.problem = "WANDERLOST_OIDC_REDIRECT_URI must be <origin>%s: %r" % (CALLBACK_PATH, u)
            if not self.issuer:
                self.problem = "WANDERLOST_OIDC_ISSUER is not set"
            else:
                try:
                    check_url(self.issuer, "WANDERLOST_OIDC_ISSUER")
                except OIDCError as e:
                    self.problem = str(e)

    @property
    def enabled(self):
        return bool(self.secret) and not self.problem


# -- the client ----------------------------------------------------------------------

class Client:
    def __init__(self, settings, opener=None):
        self.s = settings
        self.lock = threading.Lock()
        self.pending = {}  # sha256(state) -> record
        self._meta = None
        self._meta_at = 0
        self._jwks = None
        self._jwks_at = 0
        self.opener = opener or urllib.request.build_opener()

    @property
    def enabled(self):
        return self.s.enabled

    # -- HTTP --------------------------------------------------------------

    def _fetch(self, req, what):
        with adminlog.services.call("oidc", what):
            return self._fetch_once(req, what)

    def _fetch_once(self, req, what):
        try:
            with self.opener.open(req, timeout=HTTP_TIMEOUT) as r:
                body = r.read(MAX_RESPONSE + 1)
                ctype = (r.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = e.read(2000).decode("utf-8", "replace")
            except Exception:
                pass
            raise OIDCError("%s answered HTTP %d %s" % (what, e.code, detail[:300]))
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise OIDCError("%s could not be reached: %s" % (what, e))
        if len(body) > MAX_RESPONSE:
            raise OIDCError("%s answer is too large" % what)
        return body, ctype

    def _json(self, req, what):
        body, _ = self._fetch(req, what)
        try:
            out = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise OIDCError("%s did not answer JSON" % what)
        if not isinstance(out, dict):
            raise OIDCError("%s did not answer a JSON object" % what)
        return out

    def metadata(self):
        now = time.time()
        if self._meta and now - self._meta_at < DISCOVERY_TTL:
            return self._meta
        url = self.s.issuer + "/.well-known/openid-configuration"
        meta = self._json(urllib.request.Request(url, headers={"Accept": "application/json"}), "discovery")
        if (meta.get("issuer") or "").rstrip("/") != self.s.issuer:
            raise OIDCError("discovery names issuer %r, not %r" % (meta.get("issuer"), self.s.issuer))
        for k in ("authorization_endpoint", "token_endpoint", "jwks_uri", "userinfo_endpoint"):
            check_url(meta.get(k), k)
        self._meta, self._meta_at = meta, now
        return meta

    def jwks(self, force=False):
        now = time.time()
        if self._jwks is not None and not (force and now - self._jwks_at >= JWKS_REFETCH_MIN):
            return self._jwks
        doc = self._json(urllib.request.Request(self.metadata()["jwks_uri"], headers={"Accept": "application/json"}),
                         "jwks")
        keys = doc.get("keys") if isinstance(doc.get("keys"), list) else []
        self._jwks, self._jwks_at = keys, now
        return keys

    # -- the flow --------------------------------------------------------------

    def redirect_for(self, host):
        """The registered callback on the origin the browser is using (so the
        state cookie comes back), else the first one. Only configured URIs
        are ever used: the Host header just picks among them."""
        host = (host or "").strip().lower()
        for u in self.s.redirect_uris:
            if urllib.parse.urlsplit(u).netloc.lower() == host:
                return u
        return self.s.redirect_uris[0]

    def start(self, host):
        """(authorization URL, state) for a new sign-in."""
        meta = self.metadata()
        state = secrets.token_urlsafe(32)
        nonce = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(48)
        redirect_uri = self.redirect_for(host)
        now = time.time()
        with self.lock:
            for k in [k for k, r in self.pending.items() if now - r["created"] > PENDING_TTL]:
                del self.pending[k]
            while len(self.pending) >= PENDING_MAX:
                del self.pending[min(self.pending, key=lambda k: self.pending[k]["created"])]
            self.pending[hashlib.sha256(state.encode()).hexdigest()] = {
                "nonce": nonce, "verifier": verifier, "redirect_uri": redirect_uri, "created": now}
        q = urllib.parse.urlencode({
            "response_type": "code", "client_id": self.s.client_id, "redirect_uri": redirect_uri,
            "scope": SCOPES, "state": state, "nonce": nonce,
            "code_challenge": b64url(hashlib.sha256(verifier.encode()).digest()),
            "code_challenge_method": "S256"})
        ep = meta["authorization_endpoint"]
        return ep + ("&" if "?" in ep else "?") + q, state

    def take_pending(self, state):
        """The pending record for `state`, removed (single use), or None."""
        if not isinstance(state, str) or not state or len(state) > 200:
            return None
        key = hashlib.sha256(state.encode()).hexdigest()
        with self.lock:
            rec = self.pending.pop(key, None)
        if rec and time.time() - rec["created"] > PENDING_TTL:
            return None
        return rec

    def finish(self, rec, code):
        """Exchange `code` and verify everything; the identity claims."""
        if not isinstance(code, str) or not code or len(code) > 2000:
            raise OIDCError("no authorization code")
        meta = self.metadata()
        basic = base64.b64encode(("%s:%s" % (urllib.parse.quote(self.s.client_id, safe=""),
                                             urllib.parse.quote(self.s.secret, safe=""))).encode()).decode()
        form = urllib.parse.urlencode({"grant_type": "authorization_code", "code": code,
                                       "redirect_uri": rec["redirect_uri"],
                                       "code_verifier": rec["verifier"]}).encode()
        tok = self._json(urllib.request.Request(meta["token_endpoint"], data=form, method="POST", headers={
            "Authorization": "Basic " + basic, "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json"}), "token endpoint")
        if str(tok.get("token_type", "")).lower() != "bearer" or not isinstance(tok.get("access_token"), str):
            raise OIDCError("the token answer has no bearer access token")
        claims = self.verify_id_token(tok.get("id_token"), rec["nonce"])
        info = self.userinfo(tok["access_token"])
        if info.get("sub") != claims["sub"]:
            raise OIDCError("userinfo sub does not match the ID token")
        out = {"sub": claims["sub"], "iss": claims["iss"]}
        for k in ("preferred_username", "email", "email_verified", "name"):
            v = info.get(k, claims.get(k))
            if v is not None:
                out[k] = v
        return out

    def verify_id_token(self, token, nonce, now=None):
        header, claims, signing_input, sig = split_jwt(token)
        alg = header.get("alg")
        if alg not in DIGEST_INFO:
            raise OIDCError("ID token algorithm %r is not accepted" % alg)
        if not self._signature_ok(header, signing_input, sig, alg):
            raise OIDCError("ID token signature does not verify")
        now = time.time() if now is None else now
        if claims.get("iss") != self.s.issuer:
            raise OIDCError("ID token issuer %r is wrong" % claims.get("iss"))
        aud = claims.get("aud")
        auds = aud if isinstance(aud, list) else [aud]
        if self.s.client_id not in auds:
            raise OIDCError("ID token audience does not include this client")
        if len(auds) > 1 and claims.get("azp") != self.s.client_id:
            raise OIDCError("ID token azp is not this client")
        exp, iat = claims.get("exp"), claims.get("iat")
        if not isinstance(exp, (int, float)) or exp + LEEWAY < now:
            raise OIDCError("ID token has expired")
        if not isinstance(iat, (int, float)) or iat - LEEWAY > now:
            raise OIDCError("ID token iat is missing or in the future")
        if not isinstance(claims.get("nonce"), str) or not hmac.compare_digest(claims["nonce"].encode(), nonce.encode()):
            raise OIDCError("ID token nonce does not match")
        if not isinstance(claims.get("sub"), str) or not claims["sub"] or len(claims["sub"]) > 255:
            raise OIDCError("ID token has no sub")
        return claims

    def _signature_ok(self, header, signing_input, sig, alg):
        kid = header.get("kid")
        for force in (False, True):
            keys = [k for k in self.jwks(force=force)
                    if isinstance(k, dict) and k.get("kty") == "RSA" and k.get("use", "sig") == "sig"
                    and k.get("alg", alg) == alg]
            if kid is not None:
                keys = [k for k in keys if k.get("kid") == kid]
            elif len(keys) != 1:
                keys = []  # no kid: only an unambiguous single key will do
            for k in keys:
                ne = jwk_rsa(k)
                if ne and rsa_verify(ne[0], ne[1], signing_input, sig, alg):
                    return True
            if keys:
                return False  # the key was there and the signature is wrong: no refetch
        return False

    def userinfo(self, access_token):
        body, ctype = self._fetch(urllib.request.Request(self.metadata()["userinfo_endpoint"], headers={
            "Authorization": "Bearer " + access_token, "Accept": "application/json"}), "userinfo")
        if ctype and ctype != "application/json":
            raise OIDCError("userinfo answered %s; configure the client for plain JSON userinfo" % ctype)
        try:
            out = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise OIDCError("userinfo did not answer JSON")
        if not isinstance(out, dict):
            raise OIDCError("userinfo did not answer a JSON object")
        return out
