"""Fetching an address the human or a file named, from public hosts only (2026-12-15).

A feed or calendar address is given once and then fetched unattended, so it must not be a way to read this machine
or the home network: `http://127.0.0.1:8765/...`, a router page, a cloud metadata address. Before each request, and
before each redirect, the host is resolved and every address it resolves to must be public (ipaddress.is_global).
Redirects are followed by hand, at most MAX_REDIRECTS, each one checked the same way. The body is read up to a byte
limit. Known limit: the host is resolved again by the HTTP client, so a DNS answer that changes between the check
and the request is not caught.

2026-12-16, the same guard for research and the browser. A search result or a page SYRAX read can name an address
on this machine or the home network (`http://192.168.1.1/`, `http://localhost:5432/`, a cloud metadata address), and
what comes back would be read to the brain and could leave with the next request. So: research fetches its pages
through fetch_text; `browser_page` refuses a name that resolves to a private address and leaves a page that sends
the browser to one; and the permission gate (permissions.inside) lets a browser or desktop call open a private
address only when the human named that host in their own words, never in SYRAX's own work. local_host() judges a
host by its spelling alone (no DNS), private_urls() finds such addresses in a tool call's strings.

The idea of a public-address check comes from OpenUltron (Apache-2.0); this code is SYRAX's own."""

from __future__ import annotations

import ipaddress
import socket
import re
from typing import Callable, Dict, List, Optional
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


LOCAL_SUFFIXES = (".localhost", ".local", ".internal", ".intranet", ".lan", ".home", ".corp", ".home.arpa", ".test", ".example", ".invalid")
_URL = re.compile(r"\b(?:https?|wss?|ftp)://[^\s'\"<>)\]}`\\]+", re.I)
_NUMBER = re.compile(r"^(?:0x[0-9a-f]+|\d+)$", re.I)


def _literal_ip(host: str):
    """The address a host spells when it is an IP literal in any form a browser accepts (dotted, IPv6, one number,
    hex or octal parts); None for a name."""
    h = host.strip("[]").split("%", 1)[0]
    try:
        return ipaddress.ip_address(h)
    except ValueError:
        pass
    parts = h.split(".")
    if not (1 <= len(parts) <= 4) or not all(_NUMBER.match(p) for p in parts):
        return None
    try:
        nums = [int(p, 16) if p.lower().startswith("0x") else int(p, 8) if len(p) > 1 and p.startswith("0") else int(p) for p in parts]
    except ValueError:
        return None
    if any(n > 255 for n in nums[:-1]) or nums[-1] >= 256 ** (5 - len(nums)):
        return None
    value = nums[-1]
    for i, n in enumerate(nums[:-1]):
        value += n << (8 * (3 - i))
    return ipaddress.ip_address(value)


def local_host(host: str) -> bool:
    """Whether a host, by its spelling alone (no DNS), is this machine or a private network: an IP literal that is not
    public, localhost, a one-word name, or a name under a suffix that never resolves on the public internet."""
    h = (host or "").strip().lower().rstrip(".")
    if not h:
        return False
    ip = _literal_ip(h)
    if ip is not None:
        ip = getattr(ip, "ipv4_mapped", None) or ip
        return not ip.is_global
    return h == "localhost" or "." not in h or h.endswith(LOCAL_SUFFIXES)


def host_of(url: str) -> str:
    try:
        return (urlsplit(url.strip()).hostname or "").lower()
    except ValueError:
        return ""


def private_urls(text: str) -> List[str]:
    """The network addresses in a text whose host is local by its spelling (local_host), in the order found."""
    out: List[str] = []
    for m in _URL.finditer(text or ""):
        url = m.group(0).rstrip(".,;:")
        if local_host(host_of(url)) and url not in out:
            out.append(url)
    return out


def fetch_text(url: str, max_bytes: int = 2_000_000, resolver: Optional[Resolver] = None, client=None,
               headers: Optional[Dict[str, str]] = None) -> str:
    """The body at `url` as text (public hosts only, redirects checked, at most `max_bytes`)."""
    import httpx

    own = client is None
    client = client or httpx.Client(timeout=TIMEOUT_S, follow_redirects=False, headers=headers or {"User-Agent": "feed-reader/1.0"})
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
