"""Fetching an address the human or a file named, from public hosts only (2026-12-15).

A feed or calendar address is given once and then fetched unattended, so it must not be a way to read this machine
or the home network: `http://127.0.0.1:8765/...`, a router page, a cloud metadata address. Before each request, and
before each redirect, the host is resolved and every address it resolves to must be public (ipaddress.is_global).
Redirects are followed by hand, at most MAX_REDIRECTS, each one checked the same way. The body is read up to a byte
limit. Known limit: the host is resolved again by the HTTP client, so a DNS answer that changes between the check
and the request is not caught.

The idea of a public-address check for feeds comes from OpenUltron (Apache-2.0); this code is SYRAX's own."""

from __future__ import annotations

import ipaddress
import socket
from typing import Callable, List, Optional
from urllib.parse import urljoin, urlsplit

MAX_REDIRECTS = 3
TIMEOUT_S = 15.0
Resolver = Callable[[str, int], List[str]]


class Refused(ValueError):
    """The address is not one SYRAX fetches (not http/https, or not a public host)."""


def resolve(host: str, port: int) -> List[str]:
    return sorted({info[4][0] for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)})


def check_public(url: str, resolver: Optional[Resolver] = None) -> str:
    """`url` when it is http(s) and its host resolves to public addresses only; Refused otherwise."""
    parts = urlsplit((url or "").strip())
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise Refused("only http and https addresses are fetched")
    if parts.username or parts.password:
        raise Refused("an address with a user name or password in it is not fetched")
    port = parts.port or (443 if parts.scheme == "https" else 80)
    try:
        addresses = (resolver or resolve)(parts.hostname, port)
    except OSError:
        raise Refused(f"the host {parts.hostname} could not be resolved")
    if not addresses:
        raise Refused(f"the host {parts.hostname} could not be resolved")
    for a in addresses:
        try:
            ip = ipaddress.ip_address(a.split("%", 1)[0])
        except ValueError:
            raise Refused(f"the host {parts.hostname} resolved to something that is not an address")
        if getattr(ip, "ipv4_mapped", None):
            ip = ip.ipv4_mapped
        if not ip.is_global:
            raise Refused(f"the host {parts.hostname} is on this machine or a private network; only public hosts are fetched")
    return parts.geturl()


def fetch_text(url: str, max_bytes: int = 2_000_000, resolver: Optional[Resolver] = None, client=None) -> str:
    """The body at `url` as text (public hosts only, redirects checked, at most `max_bytes`)."""
    import httpx

    own = client is None
    client = client or httpx.Client(timeout=TIMEOUT_S, follow_redirects=False, headers={"User-Agent": "feed-reader/1.0"})
    try:
        for _ in range(MAX_REDIRECTS + 1):
            url = check_public(url, resolver)
            with client.stream("GET", url) as r:
                if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("location"):
                    url = urljoin(url, r.headers["location"])
                    continue
                if r.status_code != 200:
                    raise OSError(f"HTTP {r.status_code}")
                data = b""
                for chunk in r.iter_bytes():
                    data += chunk
                    if len(data) > max_bytes:
                        raise OSError(f"the answer is larger than {max_bytes} bytes")
                return data.decode(r.encoding or "utf-8", errors="replace")
        raise OSError("too many redirects")
    finally:
        if own:
            client.close()
