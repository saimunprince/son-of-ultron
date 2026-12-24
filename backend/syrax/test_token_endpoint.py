"""Audit 2026-10-25 ("/token trusts the Referer"): GET /token handed the token to any request whose Origin OR
Referer began with an allowed origin; the Referer was dropped then, and on 2026-12-02 the core's own origin with the
desktop HUD.

Audit 2026-12-24: the Origin header went the same way. Any local process can write it, so a route that hands the
token to "the UI's Origin" hands it to every program on the machine. GET /token gives the token to nobody now (410
for every caller); the launcher reads the token's file and gives it to the owner's browser. The first test below
asserted that an allowed Origin read the token; it asserts the opposite now, and the refusals that were 403 are 410.
auth.page_may_read_token, the old rule, is gone with the route's purpose."""

from syrax import auth, server
from syrax.test_bridge import TestClient

CORE = f"http://127.0.0.1:{server.PORT}"
UI_ORIGIN = {"origin": "http://localhost:3000"}


def client(monkeypatch) -> TestClient:
    monkeypatch.setattr(auth, "token", lambda path=None: "SECRET")
    return TestClient(server.app)


def gone(r) -> bool:
    return r.status_code == 410 and "SECRET" not in r.text and "token" not in r.json() and "syrax.py --open" in r.json()["detail"]


def test_an_allowed_origin_no_longer_reads_the_token(monkeypatch):
    c = client(monkeypatch)
    assert gone(c.get("/token", headers=UI_ORIGIN))  # the UI's Origin, which any local process can write
    assert gone(c.get("/token", headers={"origin": "http://127.0.0.1:3000"}))
    assert gone(c.get("/token", headers={**UI_ORIGIN, "x-syrax-token": "SECRET"}))  # even one who has it already


def test_a_referer_from_an_allowed_origin_that_is_not_the_core_is_not_an_origin(monkeypatch):
    c = client(monkeypatch)
    for ref in ("http://localhost:3000/", "http://localhost:3000", "http://127.0.0.1:3000/replay?task=1"):
        assert gone(c.get("/token", headers={"referer": ref})), ref


def test_the_core_s_own_origin_is_no_page_of_ours_any_more(monkeypatch):
    # 2026-12-02: the core served the desktop HUD page; it serves none now, so neither its Origin nor its Referer reads
    c = client(monkeypatch)
    for h in ({"origin": CORE}, {"origin": f"http://localhost:{server.PORT}"}, {"referer": f"{CORE}/"}, {"referer": CORE}):
        assert gone(c.get("/token", headers=h)), h
    assert CORE not in server.ALLOWED_ORIGINS


def test_no_headers_and_lookalikes_are_refused(monkeypatch):
    c = client(monkeypatch)
    assert gone(c.get("/token"))
    for h in ({"origin": "http://evil.example"}, {"origin": "http://localhost:30000"}, {"origin": "null"},
              {"origin": "http://evil.example", "referer": f"{CORE}/page/"}, {"referer": f"{CORE}.evil.example/page/"},
              {"referer": f"http://evil.example/?next={CORE}/page/"}, {"referer": f"https://127.0.0.1:{server.PORT}/page/"},
              {"referer": "not a url"}, {"referer": ""}):
        assert gone(c.get("/token", headers=h)), h


def test_the_rule_itself():
    assert not hasattr(auth, "page_may_read_token")  # no rule says who may read the token over HTTP: nobody may
    allowed = {"http://localhost:3000", "http://127.0.0.1:3000"}
    assert auth.decide("http://localhost:3000", allowed, None, "SECRET") == auth.TOKEN_REFUSED
    assert auth.decide(CORE, allowed, "SECRET", "SECRET") == auth.ORIGIN_REFUSED
    assert auth.decide(None, allowed, "SECRET", "SECRET") == auth.OK
