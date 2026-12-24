"""Audit 2026-12-24 (security): the Origin header is a filter, never a credential.

Until this audit a connection whose Origin named the UI (http://localhost:3000) was trusted with no token, GET /token
handed the token to such an Origin, and ten sections of /self (the owner's objectives among them) answered anyone.
Any local process can write an Origin header. The rule now (auth.py): /ws, /live and every HTTP route except /health
and /ready need the token; an Origin, when present, must also be an allowed one. Each case below is asked of /ws,
/live and four HTTP routes, through the in-process client: nothing here opens a real port.
"""

import json
import types

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from syrax import auth, server
from syrax.test_bridge import boot, script  # noqa: F401

UI = "http://localhost:3000"
FOREIGN = "http://evil.example"
TOKEN = auth.token()  # the test run's own token, in its temporary secrets folder (conftest)
SOCKETS = ("/ws", "/live")
# (method, path, request arguments): the routes that read or change something
ROUTES = (
    ("get", "/voice", {}),
    ("get", "/self?section=goals", {}),
    ("post", "/upload?name=a.txt", {"content": b"12"}),
    ("post", "/tts", {"json": {"text": "hello"}}),
    ("post", "/stt", {"content": b"x"}),
    ("get", "/self?section=nope", {}),  # who may ask is settled before what exists
)


@pytest.fixture
def client(monkeypatch, tmp_path):
    """The app with everything behind the door stubbed: a refusal must come before any of it runs, and an accepted
    request must not reach a real voice, a real upload folder or a real self-model."""
    async def speak(text):
        return b"ID3fake"

    async def hear(audio, key, gate=False):
        return {"text": "heard", "engine": "stub"}

    def snapshot(section):
        if section == "nope":
            raise ValueError("unknown section 'nope'")
        return {section: {"stub": True}}

    monkeypatch.setattr(server.voice, "synthesize", speak)
    monkeypatch.setattr(server.voice, "transcribe", hear)
    monkeypatch.setattr(server, "upload_dir", lambda: tmp_path / "uploads")
    monkeypatch.setattr(server, "get_core", lambda: types.SimpleNamespace(selfmodel=types.SimpleNamespace(snapshot=snapshot)))
    return TestClient(server.app)


def ask(c, route, headers):
    method, path, kw = route
    return getattr(c, method)(path, headers=headers, **kw)


def refused_socket(c, path, headers=None, query=""):
    """The close code of a socket that was refused; fails when the server sent anything first."""
    try:
        with c.websocket_connect(path + query, headers=headers or {}) as ws:
            ws.receive_json()
    except WebSocketDisconnect as e:
        return e.code, e.reason
    raise AssertionError(f"{path}: the server sent a message to an unauthenticated connection")


# ——— HTTP ———

@pytest.mark.parametrize("route", ROUTES, ids=lambda r: r[1])
def test_http_a_forged_allowed_origin_without_the_token_is_refused(client, route, tmp_path):
    r = ask(client, route, {"origin": UI})
    assert r.status_code == 401 and r.json() == {"detail": auth.DETAIL[auth.TOKEN_REFUSED]}
    assert TOKEN not in r.text and not (tmp_path / "uploads").exists()


@pytest.mark.parametrize("route", ROUTES, ids=lambda r: r[1])
def test_http_a_wrong_token_or_no_credentials_at_all_is_refused(client, route):
    assert ask(client, route, {}).status_code == 401
    assert ask(client, route, {"origin": UI, auth.HEADER: "wrong"}).status_code == 401
    assert ask(client, route, {"origin": UI, auth.HEADER: TOKEN[:-1]}).status_code == 401
    assert ask(client, route, {"origin": UI, auth.HEADER: TOKEN + "x"}).status_code == 401
    assert ask(client, route, {auth.HEADER: ""}).status_code == 401
    assert ask(client, route, {auth.HEADER: b"t\xf6k\xff\xfe"}).status_code == 401  # not UTF-8: refused, never a crash


@pytest.mark.parametrize("route", ROUTES, ids=lambda r: r[1])
def test_http_a_foreign_origin_is_refused_even_with_the_right_token(client, route):
    r = ask(client, route, {"origin": FOREIGN, auth.HEADER: TOKEN})
    assert r.status_code == 403 and r.json() == {"detail": auth.DETAIL[auth.ORIGIN_REFUSED]}
    assert ask(client, route, {"origin": "null", auth.HEADER: TOKEN}).status_code == 403  # an opaque origin (file://)
    assert ask(client, route, {"origin": UI + "0", auth.HEADER: TOKEN}).status_code == 403  # a prefix is not the origin


@pytest.mark.parametrize("route", ROUTES[:5], ids=lambda r: r[1])
def test_http_the_right_token_is_accepted_with_the_ui_origin_and_with_none(client, route):
    for headers in ({"origin": UI, auth.HEADER: TOKEN}, {auth.HEADER: TOKEN}):
        assert ask(client, route, headers).status_code == 200, headers
    method, path, kw = route
    sep = "&" if "?" in path else "?"
    assert getattr(client, method)(f"{path}{sep}token={TOKEN}", **kw).status_code == 200  # the query form


def test_self_goals_needs_the_token_and_no_section_is_open(client):
    assert client.get("/self?section=goals").status_code == 401
    assert client.get("/self?section=goals", headers={"origin": UI}).status_code == 401
    ok = client.get("/self?section=goals", headers={auth.HEADER: TOKEN})
    assert ok.status_code == 200 and ok.json() == {"goals": {"stub": True}}
    assert server.SELF_OPEN_SECTIONS == frozenset()
    for section in server.SECTIONS:
        assert client.get(f"/self?section={section}").status_code == 401, section
        assert client.get(f"/self?section={section}", headers={auth.HEADER: TOKEN}).status_code == 200, section
    assert client.get("/self?section=nope", headers={auth.HEADER: TOKEN}).status_code == 400  # unknown, once authenticated


def test_the_token_route_gives_the_token_to_nobody(client):
    for headers in ({"origin": UI}, {"origin": "http://127.0.0.1:3000"}, {}, {"referer": UI + "/"}, {"origin": FOREIGN},
                    {"origin": UI, auth.HEADER: TOKEN}, {auth.HEADER: TOKEN}):
        r = client.get("/token", headers=headers)
        assert r.status_code == 410 and TOKEN not in r.text and "token" not in r.json(), headers
        assert "syrax.py --open" in r.json()["detail"]


def test_health_and_ready_answer_without_credentials_and_carry_no_owner_text(script):  # noqa: F811
    """The two open routes: booleans, counts, reason codes, a provider's name. Nothing the owner wrote."""
    marker = "OWNER-PRIVATE-TEXT-7731"
    with TestClient(server.app) as c:
        with c.websocket_connect("/ws", headers={"origin": UI, auth.HEADER: TOKEN}) as ws:
            boot(ws)
            ws.send_json({"type": "objective_add", "goal": f"learn about {marker}", "reason": marker,
                          "check": {"kind": "knowledge_stored", "topic": marker}})
            ws.send_json({"type": "ping"})
            while ws.receive_json()["type"] != "pong":
                pass
        # the marker is in the journal now: the authenticated self-model shows it, the open routes must not
        assert marker in c.get("/self?section=goals", headers={auth.HEADER: TOKEN}).text
        for path in ("/health", "/ready"):
            for headers in ({}, {"origin": UI}, {"origin": FOREIGN}):
                r = c.get(path, headers=headers)
                assert r.status_code == 200 and marker not in r.text and TOKEN not in r.text, (path, headers)
        health = c.get("/health").json()
        assert set(health) == {"name", "status", "brain", "attention", "ready"}
        assert set(health["ready"]) == {"ready", "can_work", "reasons"}
        assert set(c.get("/ready").json()) == {"ready", "can_work", "checks", "reasons"}


def test_the_generated_api_pages_are_not_served(client):
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404
        assert client.get(path, headers={auth.HEADER: TOKEN}).status_code == 404


def test_every_registered_route_is_on_the_list():
    """A route added later must be placed: behind the token, or named here as open with a reason."""
    seen = {(getattr(r, "path", None), type(r).__name__) for r in server.app.routes}
    assert seen == {("/token", "APIRoute"), ("/stt", "APIRoute"), ("/upload", "APIRoute"), ("/tts", "APIRoute"),
                    ("/voice", "APIRoute"), ("/self", "APIRoute"), ("/ready", "APIRoute"), ("/health", "APIRoute"),
                    ("/ws", "APIWebSocketRoute"), ("/live", "APIWebSocketRoute")}


def test_the_browser_may_send_the_token_header_from_the_ui_and_from_nowhere_else(client):
    pre = {"access-control-request-method": "POST", "access-control-request-headers": f"content-type,{auth.HEADER}"}
    ok = client.options("/tts", headers={"origin": UI, **pre})
    assert ok.status_code == 200 and auth.HEADER in ok.headers["access-control-allow-headers"].lower()
    assert ok.headers["access-control-allow-origin"] == UI
    bad = client.options("/tts", headers={"origin": FOREIGN, **pre})
    assert bad.status_code == 400 and "access-control-allow-origin" not in bad.headers


# ——— websockets ———

@pytest.fixture
def no_session(monkeypatch):
    """A refusal comes before a Session is built or the live bridge is reached."""
    def never(*a, **k):
        raise AssertionError("an unauthenticated connection reached the session")

    monkeypatch.setattr(server, "Session", never)
    monkeypatch.setattr("syrax.live.serve", never)


@pytest.mark.parametrize("path", SOCKETS)
def test_ws_a_forged_allowed_origin_without_the_token_is_closed_with_4401(path, no_session):
    c = TestClient(server.app)
    assert refused_socket(c, path, {"origin": UI}) == (auth.CLOSE_UNAUTHORIZED, auth.CLOSE_REASON) == (4401, "token required")
    assert refused_socket(c, path, {"origin": "http://127.0.0.1:3000"})[0] == 4401


@pytest.mark.parametrize("path", SOCKETS)
def test_ws_a_wrong_token_or_no_credentials_at_all_is_closed_with_4401(path, no_session):
    c = TestClient(server.app)
    assert refused_socket(c, path)[0] == 4401
    assert refused_socket(c, path, {"origin": UI}, "?token=wrong")[0] == 4401
    assert refused_socket(c, path, {"origin": UI, auth.HEADER: "wrong"})[0] == 4401
    assert refused_socket(c, path, {}, f"?token={TOKEN[:-1]}")[0] == 4401
    assert refused_socket(c, path, {}, "?token=")[0] == 4401


@pytest.mark.parametrize("path", SOCKETS)
def test_ws_a_foreign_origin_is_refused_at_the_handshake_even_with_the_right_token(path, no_session):
    c = TestClient(server.app)
    for headers, query in (({"origin": FOREIGN}, f"?token={TOKEN}"), ({"origin": FOREIGN, auth.HEADER: TOKEN}, ""),
                           ({"origin": "null"}, f"?token={TOKEN}"), ({"origin": FOREIGN}, "")):
        code, _ = refused_socket(c, path, headers, query)
        assert code == 1008 != auth.CLOSE_UNAUTHORIZED, (headers, query)  # told apart from a refused token


def test_ws_the_right_token_is_accepted_and_a_harmless_message_is_answered(script):  # noqa: F811
    c = TestClient(server.app)
    for headers, query in (({"origin": UI}, f"?token={TOKEN}"),  # the browser UI: it cannot set a header on a websocket
                           ({}, f"?token={TOKEN}"),  # a script, the launcher
                           ({auth.HEADER: TOKEN}, "")):  # the Telegram bridge
        with c.websocket_connect("/ws" + query, headers=headers) as ws:
            assert boot(ws)["name"] == "SYRAX"
            ws.send_json({"type": "ping"})
            while (e := ws.receive_json())["type"] != "pong":
                assert e["type"] != "error", e
            ws.send_json({"type": "history", "limit": 1})
            while (e := ws.receive_json())["type"] != "history":
                assert e["type"] != "error", e


def test_live_the_right_token_is_accepted_with_the_ui_origin_and_with_none(monkeypatch):
    # no Gemini key: an accepted socket is told so in one message, which is proof that it got past the door
    monkeypatch.setattr("syrax.brains.get_router", lambda: types.SimpleNamespace(store=types.SimpleNamespace(key=lambda pid: "")))
    monkeypatch.setattr(server, "get_core", lambda: None)
    c = TestClient(server.app)
    for headers, query in (({"origin": UI}, f"?token={TOKEN}"), ({}, f"?token={TOKEN}"), ({auth.HEADER: TOKEN}, "")):
        with c.websocket_connect("/live" + query, headers=headers) as ws:
            assert ws.receive_json()["event"] == "error"


# ——— the action boundary ———

class Wire:
    def __init__(self):
        self.sent = []

    async def send_json(self, event):
        self.sent.append(event)


class Untouchable:
    """A core on which every attribute access fails the test."""

    def __getattr__(self, name):
        raise AssertionError(f"an unauthenticated session reached the core ({name})")


def message_types() -> set:
    """Every message type Session.handle dispatches on, read from its source."""
    import inspect
    import re

    return set(re.findall(r'kind == "([a-z_]+)"', inspect.getsource(server.Session.handle)))


def session(monkeypatch, authenticated):
    monkeypatch.setattr(server, "get_core", lambda: Untouchable())
    monkeypatch.setattr(server, "get_journal", lambda: Untouchable())
    monkeypatch.setattr(server, "get_router", lambda: Untouchable())
    wire = Wire()
    return server.Session(wire, authenticated=authenticated), wire


def test_an_unauthenticated_session_can_do_nothing_but_ping(monkeypatch):
    import asyncio

    kinds = message_types()
    assert len(kinds) > 50 and {"task", "estop", "brains_save", "objective_add", "memory_forget", "answer", "stop"} <= kinds
    s, wire = session(monkeypatch, None)
    refusal = {"type": "error", "code": "unauthorized", "message": "This connection is not authenticated."}

    async def go():
        await s.boot()  # no hello, no state, no subscription
        for kind in sorted(kinds - {"ping"}) + ["no_such_type", None]:
            await s.handle({"type": kind, "text": "delete everything", "goal": "x", "id": 1, "task_id": "t"})
        await s.handle({"type": "ping"})

    asyncio.run(go())
    assert wire.sent[:-1] == [refusal] * (len(kinds) + 2) and wire.sent[-1] == {"type": "pong"}
    assert not s.aux and json.dumps(wire.sent).count("hello") == 0


def test_a_session_is_unauthenticated_unless_the_endpoint_says_otherwise(monkeypatch):
    import asyncio
    import inspect

    assert inspect.signature(server.Session.__init__).parameters["authenticated"].default is None
    bare = object.__new__(server.Session)  # built around the constructor: still refused, never an attribute error
    bare.ws, bare.closed, bare._lock = Wire(), False, asyncio.Lock()
    asyncio.run(bare.handle({"type": "estop"}))
    assert bare.ws.sent == [{"type": "error", "code": "unauthorized", "message": "This connection is not authenticated."}]


# ——— the rule itself ———

def test_the_rule():
    allowed = {UI}
    assert auth.decide(UI, allowed, "T", "T") == auth.OK and auth.decide(None, allowed, "T", "T") == auth.OK
    assert auth.decide(UI, allowed, None, "T") == auth.TOKEN_REFUSED  # the Origin alone admits nobody
    assert auth.decide(UI, allowed, "wrong", "T") == auth.TOKEN_REFUSED
    assert auth.decide(None, allowed, None, "T") == auth.TOKEN_REFUSED
    assert auth.decide(None, allowed, "", "T") == auth.TOKEN_REFUSED
    assert auth.decide(None, allowed, "", "") == auth.TOKEN_REFUSED  # an empty expected token admits nobody
    assert auth.decide(FOREIGN, allowed, "T", "T") == auth.ORIGIN_REFUSED  # refused whatever it presents
    assert auth.decide(FOREIGN, allowed, None, "T") == auth.ORIGIN_REFUSED
    assert auth.verdict(UI, allowed, "T", "T") == (True, "token")
    assert auth.verdict(UI, allowed, "nope", "T") == (False, auth.DETAIL[auth.TOKEN_REFUSED])
    assert "nope" not in auth.DETAIL[auth.TOKEN_REFUSED] and not hasattr(auth, "page_may_read_token")
    assert auth.HTTP_STATUS == {auth.ORIGIN_REFUSED: 403, auth.TOKEN_REFUSED: 401} and auth.CLOSE_UNAUTHORIZED == 4401


def test_the_probe_sends_the_token_to_the_core_and_never_to_the_ui_page(monkeypatch):
    from syrax import probe

    asked = []

    class Answer:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b"{}"

    def urlopen(req, timeout=None):
        asked.append((req.full_url, {k.lower(): v for k, v in req.header_items()}))
        return Answer()

    monkeypatch.setattr(probe.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(probe, "ws_session", lambda url, origin, **k: {})
    monkeypatch.setattr(probe, "backups_check", lambda root=None: {})
    eps = {"http": "http://core.test", "ui": "http://ui.test", "ws": "ws://core.test/ws?probe=1", "origin": UI}
    probe.collect(eps, voice=True)
    by_url = dict(asked)
    assert set(by_url) == {"http://core.test/health", "http://core.test/self?section=structure", "http://ui.test",
                           "http://core.test/tts", "http://core.test/stt"}
    for url in ("http://core.test/self?section=structure", "http://core.test/tts", "http://core.test/stt"):
        assert by_url[url][auth.HEADER] == TOKEN and by_url[url]["origin"] == UI, url
    for url in ("http://ui.test", "http://core.test/health"):
        assert auth.HEADER not in by_url[url], url
