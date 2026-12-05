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
address the proxy appended (the right-most one) must be local too. A client
cannot widen access with it, because a non-loopback peer ignores the header
and a loopback peer is already local without it.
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


def client_address(peer, forwarded_for=None):
    """The address a request comes from, by the rule request_is_local()
    uses: the TCP peer, or, when the peer is loopback (the reverse proxy on
    this machine) and passes on X-Forwarded-For, the address the proxy
    appended (the right-most one). For records (the admin panel's sign-in
    log), not for decisions."""
    addr = _address(peer)
    if addr is not None and addr.is_loopback and forwarded_for:
        last = forwarded_for.split(",")[-1].strip()
        if last:
            return last[:64]
    return peer


class Policy:
    def __init__(self, local=None, nonlocal_=None, loopback_xff_required=False):
        self.local = parse_networks(local, DEFAULT_LOCAL)
        self.nonlocal_ = parse_networks(nonlocal_, DEFAULT_NONLOCAL)
        self.loopback_xff_required = bool(loopback_xff_required)

    @classmethod
    def from_env(cls, env):
        return cls(env.get("WANDERLOST_LOCAL_NETWORKS"), env.get("WANDERLOST_NONLOCAL_NETWORKS"),
                   (env.get("WANDERLOST_LOOPBACK_XFF_REQUIRED") or "").strip().lower()
                   in ("on", "1", "true", "yes"))

    def address_is_local(self, text):
        addr = _address(text)
        if addr is None or _in(addr, self.nonlocal_):
            return False
        return _in(addr, self.local)

    def request_is_local(self, peer, forwarded_for=None):
        """The rule: the TCP peer must be local; a loopback peer that passes
        on an X-Forwarded-For must also have appended a local address."""
        if not self.address_is_local(peer):
            return False
        addr = _address(peer)
        if addr.is_loopback and forwarded_for:
            last = forwarded_for.split(",")[-1].strip()
            return self.address_is_local(last)
        if addr.is_loopback and self.loopback_xff_required:
            # Security sweep F4 (Dec 4): with a proxy expected in front,
            # a bare loopback connection (a tunnel, a local forwarder)
            # must not count as local on its own.
            return False
        return True
