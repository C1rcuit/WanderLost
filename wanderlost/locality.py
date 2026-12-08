"""Is a request local? The rule for the password sign-in (the backdoor).

Standard library only. Password sign-in (and the pages that set a password:
/redeem, /setup) is offered and accepted only to requests that reach the app
directly from a local source. Locality is decided from the TCP peer address
(the socket's client_address), never from a header a remote client sends.

Two lists decide it. A peer address is local when it falls inside one of the
LOCAL networks and inside none of the NON-LOCAL ones; the non-local list is
checked first and always wins. The defaults are deliberately narrow: local is
loopback only, and the non-local list is empty. A deployment widens or adjusts
them from the environment (each value replaces its default outright):

    WANDERLOST_LOCAL_NETWORKS     comma-separated CIDRs
    WANDERLOST_NONLOCAL_NETWORKS  comma-separated CIDRs (checked first)
    WANDERLOST_LOOPBACK_XFF_REQUIRED  "on": a loopback peer that sends no
                           X-Forwarded-For is not local (for deployments
                           where every local request arrives via a proxy)

Why a deny list: a local network can contain addresses that carry traffic
from outside, such as the far end of a VPN tunnel or a port-forwarding host
that relays public requests. Listing those as non-local keeps them out without
having to carve them out of the surrounding local range.

A loopback peer is usually a reverse proxy on this machine (Caddy, nginx). Such a proxy names the real client in X-Forwarded-For, so
for a loopback peer that header may only NARROW the answer: when present, the
client address derived from it (below) must be local too. A client cannot
widen access with it, because the peer must be local in its own right first,
and an untrusted peer's header is ignored entirely.

Trusted proxies (audit L4, and the machinery for M3). A reverse proxy on
another host reaches the app from its own address, so without help every
client it forwards looks like the proxy. List such proxies in

    WANDERLOST_TRUSTED_PROXIES    comma-separated IPs or CIDRs (default: none)

Loopback is always trusted. The client address of a request (client_address)
is derived by one rule, used for the sign-in log, the audit log, the per-IP
sign-in throttle and the locality decision alike:

  1. If the TCP peer is not a trusted proxy (loopback or listed), the client
     is the peer, and X-Forwarded-For is ignored entirely.
  2. Otherwise take every X-Forwarded-For header (in order, joined by commas)
     and walk the entries from the RIGHT. Skip each entry that is itself a
     trusted proxy; the first entry that is not is the client (the
     right-most untrusted hop). Entries to its left were written by the
     client or by hosts nobody vouches for, so they are never read.
  3. An entry that is not an IP address stops the walk and is the client
     as written (cut to 64 characters): it is never local.
  4. If every entry is trusted, the left-most is the client. With no
     X-Forwarded-For at all, the client is the peer.

Trust only changes WHO the client is said to be. Locality still requires the
peer itself to be local; a trusted proxy's header can then only narrow it.
So a proxy may be both trusted (its clients are told apart in the records
and the throttle) and NON-LOCAL (nothing it forwards uses the password).
"""

import ipaddress

DEFAULT_LOCAL = ("127.0.0.0/8", "::1/128")
DEFAULT_NONLOCAL = ()


def parse_networks(value, default):
    """A tuple of ip_network from a comma-separated string (or the default
    when the value is empty). A bad entry raises ValueError at start-up,
    rather than silently widening or narrowing the rule."""
    items = [v.strip() for v in (value or "").split(",") if v.strip()] or list(default)
    return tuple(ipaddress.ip_network(v, strict=False) for v in items)


def _address(text):
    """An ip_address for a peer string, unwrapping IPv4-mapped IPv6
    (::ffff:10.0.0.5) and dropping an IPv6 zone; None if not an address."""
    if not isinstance(text, str):
        return None
    text = text.strip().strip("[]").split("%", 1)[0]
    try:
        addr = ipaddress.ip_address(text)
    except ValueError:
        return None
    if addr.version == 6 and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return addr


def _in(addr, nets):
    return any(addr.version == n.version and addr in n for n in nets)


MAX_HOPS = 32  # X-Forwarded-For entries read from the right; more is not a real chain


def _is_trusted(addr, trusted):
    return addr is not None and (addr.is_loopback or _in(addr, trusted))


def _derive(peer, forwarded_for, trusted):
    """The client address (text) by the rule in the module doc."""
    if not _is_trusted(_address(peer), trusted):
        return peer
    hops = [h.strip() for h in (forwarded_for or "").split(",")]
    hops = [h for h in hops if h][-MAX_HOPS:]
    if not hops:
        return peer
    for hop in reversed(hops):
        a = _address(hop)
        if a is None or not _is_trusted(a, trusted):
            return hop[:64]
    return hops[0][:64]


def client_address(peer, forwarded_for=None, trusted=()):
    """The address a request comes from, by the rule in the module doc (no
    extra trusted proxies by default: loopback only). For records and the
    per-IP throttle; request_is_local() decides locality from the same."""
    return _derive(peer, forwarded_for, trusted)


class Policy:
    def __init__(self, local=None, nonlocal_=None, loopback_xff_required=False, trusted=None):
        self.local = parse_networks(local, DEFAULT_LOCAL)
        self.nonlocal_ = parse_networks(nonlocal_, DEFAULT_NONLOCAL)
        self.trusted = parse_networks(trusted, ())
        self.loopback_xff_required = bool(loopback_xff_required)

    @classmethod
    def from_env(cls, env):
        return cls(env.get("WANDERLOST_LOCAL_NETWORKS"), env.get("WANDERLOST_NONLOCAL_NETWORKS"),
                   (env.get("WANDERLOST_LOOPBACK_XFF_REQUIRED") or "").strip().lower()
                   in ("on", "1", "true", "yes"),
                   env.get("WANDERLOST_TRUSTED_PROXIES"))

    def client_address(self, peer, forwarded_for=None):
        return _derive(peer, forwarded_for, self.trusted)

    def address_is_local(self, text):
        addr = _address(text)
        if addr is None or _in(addr, self.nonlocal_):
            return False
        return _in(addr, self.local)

    def request_is_local(self, peer, forwarded_for=None):
        """The rule: the TCP peer must be local; a trusted-proxy peer (loopback
        or listed) that passes on an X-Forwarded-For must also be forwarding
        for a local client (the derived address)."""
        if not self.address_is_local(peer):
            return False
        addr = _address(peer)
        if forwarded_for and _is_trusted(addr, self.trusted):
            if not forwarded_for.replace(",", "").strip():
                return False  # a blank header names no client: not local (as before)
            return self.address_is_local(_derive(peer, forwarded_for, self.trusted))
        if addr.is_loopback and self.loopback_xff_required:
            # Security sweep F4 (Dec 4): with a proxy expected in front,
            # a bare loopback connection (a tunnel, a local forwarder)
            # must not count as local on its own.
            return False
        return True
