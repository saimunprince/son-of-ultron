"""Audit 2026-10-25 ("/token trusts the Referer"): GET /token handed the token to any request whose Origin OR
Referer began with an allowed origin. A Referer is a header any local process can write, and it is not an Origin.
The UI (localhost:3000) sends an Origin on every websocket and cross-origin call and never reads /token itself.
Only the Origin names a page now. Until 2026-12-02 a request with no Origin whose Referer was the core's own origin
read it too, for the desktop HUD page the core served; that HUD was removed (owner's call), the core serves no page,
and its own origin is no longer a trusted page origin (auth.page_may_read_token)."""

from syrax import auth, server
from syrax.test_bridge import ORIGIN, TestClient

CORE = f"http://127.0.0.1:{server.PORT}"
REFUSED = "only a page SYRAX serves may read the token"


def client(monkeypatch) -> TestClient:
    monkeypatch.setattr(auth, "token", lambda path=None: "SECRET")
    return TestClient(server.app)


def test_an_allowed_origin_reads_the_token(monkeypatch):
    c = client(monkeypatch)
    assert c.get("/token", headers=ORIGIN).json() == {"token": "SECRET"}  # the UI


def test_a_referer_from_an_allowed_origin_that_is_not_the_core_is_not_an_origin(monkeypatch):
    c = client(monkeypatch)
    for ref in ("http://localhost:3000/", "http://localhost:3000", "http://127.0.0.1:3000/replay?task=1"):
        r = c.get("/token", headers={"referer": ref})
        assert r.status_code == 403 and r.json()["detail"] == REFUSED, ref


def test_the_core_s_own_origin_is_no_page_of_ours_any_more(monkeypatch):
    # 2026-12-02: the core served the desktop HUD page; it serves none now, so neither its Origin nor its Referer reads
    c = client(monkeypatch)
    for h in ({"origin": CORE}, {"origin": f"http://localhost:{server.PORT}"}, {"referer": f"{CORE}/"}, {"referer": CORE}):
        assert c.get("/token", headers=h).status_code == 403, h
    assert CORE not in server.ALLOWED_ORIGINS


def test_no_headers_and_lookalikes_are_refused(monkeypatch):
    c = client(monkeypatch)
    assert c.get("/token").status_code == 403
    assert c.get("/token", headers={"origin": "http://evil.example"}).status_code == 403
    assert c.get("/token", headers={"origin": "http://localhost:30000"}).status_code == 403  # a prefix is not the origin
    assert c.get("/token", headers={"origin": "null"}).status_code == 403  # an opaque origin (file://) is no page of ours
    assert c.get("/token", headers={"origin": "http://evil.example", "referer": f"{CORE}/page/"}).status_code == 403  # a foreign Origin, whatever the Referer
    assert c.get("/token", headers={"referer": f"{CORE}.evil.example/page/"}).status_code == 403
    assert c.get("/token", headers={"referer": f"http://evil.example/?next={CORE}/page/"}).status_code == 403
    assert c.get("/token", headers={"referer": f"https://127.0.0.1:{server.PORT}/page/"}).status_code == 403  # the scheme is part of the origin
    assert c.get("/token", headers={"referer": "not a url"}).status_code == 403
    assert c.get("/token", headers={"referer": ""}).status_code == 403


def test_the_rule_itself():
    allowed = {"http://localhost:3000", "http://127.0.0.1:3000"}
    assert auth.page_may_read_token("http://localhost:3000", allowed) == (True, "origin")
    assert auth.page_may_read_token(CORE, allowed) == (False, f"origin {CORE} not allowed")
    assert auth.page_may_read_token("http://evil.example", allowed) == (False, "origin http://evil.example not allowed")
    assert auth.page_may_read_token(None, allowed) == (False, REFUSED)
