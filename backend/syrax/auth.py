"""Who may talk to the core.

Audit 2026-12-24: the token is the only credential. Until then a connection whose Origin header named the UI
(http://localhost:3000) was trusted with no token, and GET /token handed the token to such an Origin. Any local
process can write that header, so any program on this computer that could reach the loopback port (another
user's process, a sandboxed one that cannot read the owner's files) could read the token and drive the core.

The rule now, for /ws, /live and every HTTP route except /health and /ready:

  1. An Origin header, when there is one, must be an allowed one (the UI's). This is a filter, not a credential:
     it is what keeps another website open in the owner's browser out, and such a page is refused even with a
     valid token.
  2. The token must be presented, whatever the Origin: `?token=` on a websocket URL (a browser cannot set a
     header there) or the `X-SYRAX-Token` header on an HTTP request. It is compared in constant time.

A request with no Origin (a script, the launcher, the Telegram bridge) and a valid token is allowed, as before.

The token lives in ws.token in the secrets folder (syrax.paths; created on first use, owner-readable only, never
committed). Nothing serves it over the network: GET /token answers 410 for everyone. The launcher reads the file
and gives it to the owner's browser in a URL fragment (`python syrax.py --open`), which no server receives;
`python syrax.py --token` prints it for a script. What remains by design: a program that can read the owner's
files can read ws.token.

How a refusal looks, so a client can tell the two apart (and both apart from a core that is not running):
  HTTP       401 for a missing or wrong token, 403 for a foreign Origin
  websocket  a foreign Origin is refused at the handshake (HTTP 403; a browser shows close code 1006);
             a missing or wrong token is accepted and closed at once with CLOSE_UNAUTHORIZED (4401), before
             anything is read or sent: a browser cannot see the status of a refused handshake, only a close code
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
    # Audit 2026-12-24: the file was written first and narrowed to its owner afterwards, so for a moment it had the
    # default mode and another user could read the token. It is created owner-only now (Windows ignores the mode:
    # there the secrets folder's own permissions decide).
    tmp.unlink(missing_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(t + "\n")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    tmp.replace(path)
    redact.register(t)
    return t


def presented(headers: Iterable[tuple], query: Optional[str]) -> Optional[str]:
    """The token a request presents: the query parameter, else the header."""
    if query:
        return query.strip()
    for k, v in headers:
        # latin-1, the encoding of a raw header: any byte decodes, so a header that is not a token is refused as a
        # wrong token and never raises (audit 2026-12-24: a non-UTF-8 value was a 500)
        name = k.decode("latin-1") if isinstance(k, bytes) else str(k)
        if name.lower() == HEADER:
            return (v.decode("latin-1") if isinstance(v, bytes) else str(v)).strip()
    return None


OK = "ok"
ORIGIN_REFUSED = "origin"  # a page from somewhere else: HTTP 403, a websocket refused at the handshake
TOKEN_REFUSED = "token"  # no token or a wrong one: HTTP 401, a websocket closed with CLOSE_UNAUTHORIZED
CLOSE_UNAUTHORIZED = 4401  # the websocket close code for TOKEN_REFUSED (4000-4999 is the application's range)
CLOSE_REASON = "token required"
HTTP_STATUS = {ORIGIN_REFUSED: 403, TOKEN_REFUSED: 401}
# what a refused caller is told: never what it presented, never the token's place on disk
DETAIL = {ORIGIN_REFUSED: "origin not allowed", TOKEN_REFUSED: "a valid token is required (python syrax.py --token)"}


def decide(origin: Optional[str], allowed: Iterable[str], given: Optional[str], expected: Optional[str] = None) -> str:
    """OK, ORIGIN_REFUSED or TOKEN_REFUSED. The Origin is checked first and only ever refuses; the token alone
    admits. The wrong token and the missing one get the same answer."""
    if origin and origin not in set(allowed):
        return ORIGIN_REFUSED
    expected = expected if expected is not None else token()
    # bytes on both sides: compare_digest refuses a str that is not ASCII, and a header can carry anything
    if given and expected and hmac.compare_digest(given.encode("utf-8", "replace"), expected.encode("utf-8")):
        return OK
    return TOKEN_REFUSED


def verdict(origin: Optional[str], allowed: Iterable[str], given: Optional[str], expected: Optional[str] = None) -> tuple:
    """(ok, reason) in words: decide() for a caller that wants a sentence."""
    result = decide(origin, allowed, given, expected)
    return (True, "token") if result == OK else (False, DETAIL[result])
