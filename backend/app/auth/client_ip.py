"""Where the client IP comes from (plan section 12, D48).

``X-Forwarded-For`` is written by every proxy on the way, and the client can write it too, so
only the entry added by a proxy we trust counts. With ``trusted_hops`` = N the client is the
Nth entry from the right: the address the nearest trusted proxy saw. Anything to the left was
supplied by the client and is ignored. With 0 trusted hops the header is never read.

A request can carry the header on several lines. They are read as one list, in order, because a
proxy may append its entry as a new line; looking at only one line would let a client choose
the address that counts.
"""

from ipaddress import ip_address

from fastapi import Request

UNKNOWN = "unknown"


def _valid(value: str) -> str | None:
    try:
        return str(ip_address(value.strip()))
    except ValueError:
        return None


def client_ip(request: Request, trusted_hops: int) -> str:
    peer = request.client.host if request.client else None
    fallback = (_valid(peer) or peer) if peer else UNKNOWN
    if trusted_hops <= 0:
        return fallback
    header = ",".join(request.headers.getlist("x-forwarded-for"))
    if not header:
        return fallback  # the request did not come through the proxy
    entries = header.split(",")
    if len(entries) < trusted_hops:
        return fallback
    return _valid(entries[-trusted_hops]) or fallback
