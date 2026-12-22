"""Hostname resolution for targets ("sticky pin").

A hostname target is traced by IP, not by name. The name is resolved when the target is
added, and that IP ("the pin") is kept as long as DNS still returns it. Re-checked every
DNS_RECHECK_SEC; only when the pinned IP drops out of the answer is a new one picked.

Why: mtr resolves the name itself on every run, so names with several A records (CDNs,
load balancers) made the destination rotate between hosts from sweep to sweep, mixing
their stats into one row, and every sweep was a DNS lookup (~170k a day per target at 1s).

IPv4 is preferred; IPv6 is only pinned for names with no IPv4 address.

Known gap: some services return a random subset of a large pool on each lookup, so a
perfectly good pinned IP can be missing from one answer and get re-pinned anyway. Not
handled yet (see docs/Initial Design and Issues.md).
"""

import asyncio
import ipaddress
import socket

DNS_TIMEOUT_SEC = 10.0
DNS_RECHECK_SEC = 300.0  # how often a pinned hostname is looked up again


class ResolveError(Exception):
    """kind: "nxdomain" (name doesn't exist), "failed" (DNS error), or "timeout"."""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


def is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


async def lookup(host: str, timeout: float = DNS_TIMEOUT_SEC) -> list[str]:
    """All addresses for `host`, IPv4 first, in the order DNS returned them.

    IPv4 and IPv6 are looked up separately: with some resolvers (e.g. Docker forwarding to
    Tailscale's MagicDNS) the AAAA query for a missing name fails as "temporary failure"
    while the A query gets a proper "not found", and a combined lookup reports the former.
    """
    loop = asyncio.get_running_loop()
    families = (socket.AF_INET, socket.AF_INET6)
    lookups = [loop.getaddrinfo(host, None, family=f, type=socket.SOCK_STREAM) for f in families]
    try:
        results = await asyncio.wait_for(asyncio.gather(*lookups, return_exceptions=True), timeout)
    except asyncio.TimeoutError:
        raise ResolveError("timeout", f"DNS lookup timed out for {host}")

    addrs: list[str] = []
    for r in results:
        if isinstance(r, BaseException):
            continue
        for *_, sockaddr in r:
            if sockaddr[0] not in addrs:
                addrs.append(sockaddr[0])
    if addrs:
        return addrs

    errors = [r for r in results if isinstance(r, BaseException)]
    not_found = {socket.EAI_NONAME, getattr(socket, "EAI_NODATA", socket.EAI_NONAME)}
    if any(isinstance(e, socket.gaierror) and e.errno in not_found for e in errors):
        raise ResolveError("nxdomain", f"NXDOMAIN: {host} does not resolve")
    reason = next((e.strerror for e in errors if isinstance(e, socket.gaierror)), None)
    if reason is None:
        reason = str(errors[0]) if errors else "no addresses returned"
    raise ResolveError("failed", f"DNS lookup failed for {host}: {reason}")


def choose_pin(addrs: list[str], current: str | None) -> str:
    """Keep `current` while DNS still returns it (and it's IPv4, or there's no IPv4 to
    switch to); otherwise the first IPv4 address, else the first address."""
    v4 = [a for a in addrs if ipaddress.ip_address(a).version == 4]
    if current in addrs and (v4 == [] or current in v4):
        return current
    return v4[0] if v4 else addrs[0]
