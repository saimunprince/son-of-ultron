"""Phase 7 of the self-improvement plan: who may talk to the core.

A browser page sends an Origin header, and the allowed origins (the UI) are
trusted as they were. A connection with no
Origin, or from anywhere else, is not a page SYRAX serves: it needs the
token. The token lives in ws.token in the secrets folder (syrax.paths; created on first use,
owner-readable only, never committed); `python syrax.py --token` prints it,
and an allowed page can read it from GET /token to send it as well. It travels as `?token=` on a websocket URL or `X-SYRAX-Token` on an
HTTP request.

GET /token hands the token only to a page, and only the Origin header names
one: an allowed Origin (the UI) reads it, a foreign Origin is refused. A
Referer is not an Origin: any local process can write one, so it never stands
in for an allowed origin (audit 2026-10-25: /token trusted it). Until
2026-12-02 a request with no Origin whose Referer was the core's own origin
read it too, for the desktop HUD page the core served; that HUD is gone
(owner's call), the core serves no page, and the exception went with it.
"""

from __future__ import annotations

import hmac
import os
import secrets
from pathlib import Path
from typing import Iterable, Optional

from syrax import paths, redact

TOKEN_FILE = paths.token_file()  # the secrets folder (syrax.paths, 2026-12-01), outside the repository
HEADER = "x-syrax-token"
QUERY = "token"


def token(path: Path = TOKEN_FILE) -> str:
    """The token, created on first use (32 random bytes, url-safe)."""
    try:
        t = path.read_text(encoding="utf-8").strip()
        if t:
            redact.register(t)  # audit 2026-12-15: masked by value wherever it would be journaled or logged
            return t
    except OSError:
        pass
    t = secrets.token_urlsafe(32)
    paths.ensure_parent(path)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(t + "\n", encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    tmp.replace(path)
    return t


def presented(headers: Iterable[tuple], query: Optional[str]) -> Optional[str]:
    """The token a request presents: the query parameter, else the header."""
    if query:
        return query.strip()
    for k, v in headers:
        name = k.decode() if isinstance(k, bytes) else str(k)
        if name.lower() == HEADER:
            return (v.decode() if isinstance(v, bytes) else str(v)).strip()
    return None


def verdict(origin: Optional[str], allowed: Iterable[str], given: Optional[str], expected: Optional[str] = None) -> tuple:
    """(ok, reason). An allowed Origin is a page SYRAX serves or expects: trusted. A foreign Origin is
    refused whatever it presents. No Origin needs the token."""
    if origin:
        return (True, "origin") if origin in set(allowed) else (False, f"origin {origin} not allowed")
    expected = expected if expected is not None else token()
    if given and hmac.compare_digest(given, expected):
        return True, "token"
    return False, "no origin and no valid token"


def page_may_read_token(origin: Optional[str], allowed: Iterable[str]) -> tuple:
    """(ok, reason) for GET /token. Only the Origin header names a page: an allowed Origin reads the token, a
    foreign one is refused, and no Origin is refused whatever a Referer says (it is forgeable by any local process)."""
    if origin:
        return (True, "origin") if origin in set(allowed) else (False, f"origin {origin} not allowed")
    return False, "only a page SYRAX serves may read the token"
