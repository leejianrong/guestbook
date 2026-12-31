"""Who is asking. Forwarded headers are believed only from a trusted proxy."""

import ipaddress
from collections.abc import Iterable
from contextvars import ContextVar

from .config import Network

# The address behind the current request, for code that has no request object (the UI handlers).
current_client: ContextVar[str] = ContextVar("current_client", default="unknown")


def _ip(text: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        ip = ipaddress.ip_address(text.strip())
    except ValueError:
        return None
    return getattr(ip, "ipv4_mapped", None) or ip


def resolve_client(
    peer: str,
    headers: Iterable[tuple[bytes, bytes]],
    trusted: tuple[Network, ...],
    header: str = "x-forwarded-for",
) -> str:
    """The socket peer, unless it is a trusted proxy that names someone else.

    For ``X-Forwarded-For`` this is the rightmost hop that is not itself trusted, so anything a
    client put at the front is ignored. Any other header (``CF-Connecting-IP``) holds one address.
    """

    def is_trusted(address) -> bool:
        return any(address in network for network in trusted)

    peer_ip = _ip(peer)
    if peer_ip is None or not is_trusted(peer_ip):
        return peer
    wanted = header.encode("latin-1")
    values = [value.decode("latin-1") for name, value in headers if name.lower() == wanted]
    if not values:
        return peer
    if header != "x-forwarded-for":
        named = _ip(values[-1])
        return str(named) if named else peer
    for hop in reversed(",".join(values).split(",")):
        address = _ip(hop)
        if address is None:
            return peer
        if not is_trusted(address):
            return str(address)
    return peer
