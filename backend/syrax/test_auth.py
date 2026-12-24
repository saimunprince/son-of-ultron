"""Phase 7 of the self-improvement plan: who may talk to the core. A foreign Origin is refused whatever it
presents; every connection needs the token on /ws, /live and the HTTP endpoints. The token is a local file,
never committed; the launcher prints it.

Audit 2026-12-24: until then a page with an allowed Origin was trusted with no token and could read the token from
GET /token. Any local process can write an Origin header, so the tests that pinned that were rewritten to the
stricter rule (auth.py; the full set of cases is in test_audit_1224_auth.py)."""

import os
import stat
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from syrax import auth, server
from syrax.devloop import JUDGES
from syrax.test_bridge import boot, script  # noqa: F401

UI_ORIGIN = {"origin": "http://localhost:3000"}  # the header alone, as a forger would send it

ROOT = Path(__file__).resolve().parents[2]


def test_the_token_is_created_once_owner_only_and_never_committed(tmp_path):
    f = tmp_path / "ws.token"
    t = auth.token(f)
    assert len(t) >= 40 and auth.token(f) == t and not (tmp_path / "ws.tmp").exists()
    if os.name != "nt":
        assert stat.S_IMODE(f.stat().st_mode) == 0o600
    assert "backend/config/ws.token" in (ROOT / ".gitignore").read_text(encoding="utf-8")
    assert "backend/syrax/auth.py" in JUDGES


def test_the_verdict_wants_the_token_whatever_the_origin_and_refuses_a_foreign_one():
    allowed = {"http://localhost:3000"}
    assert auth.verdict("http://localhost:3000", allowed, None, "T") == (False, auth.DETAIL[auth.TOKEN_REFUSED])
    assert auth.verdict("http://localhost:3000", allowed, "T", "T") == (True, "token")
    assert auth.verdict("http://evil.example", allowed, "T", "T") == (False, auth.DETAIL[auth.ORIGIN_REFUSED])
    assert auth.verdict(None, allowed, "T", "T") == (True, "token")
    assert auth.verdict(None, allowed, "wrong", "T")[0] is False
    assert auth.verdict(None, allowed, None, "T") == (False, auth.DETAIL[auth.TOKEN_REFUSED])
    assert auth.presented([(b"x-syrax-token", b"abc")], None) == "abc" and auth.presented([], "q") == "q" and auth.presented([], None) is None


def test_ws_and_live_need_the_token(script, tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "TOKEN_FILE", tmp_path / "ws.token")
    monkeypatch.setattr(auth, "token", lambda path=None: "SECRET")
    c = TestClient(server.app)
    with pytest.raises(WebSocketDisconnect) as e:
        with c.websocket_connect("/ws") as ws:
            ws.receive_json()
    assert e.value.code == auth.CLOSE_UNAUTHORIZED == 4401  # accepted and closed at once: a browser can read this code
    with c.websocket_connect("/ws?token=SECRET") as ws:
        boot(ws)  # the token in the query: a full boot, like the UI's
    with c.websocket_connect("/ws", headers={"x-syrax-token": "SECRET"}) as ws:
        boot(ws)
    with pytest.raises(WebSocketDisconnect):
        with c.websocket_connect("/ws?token=SECRET", headers={"origin": "http://evil.example"}) as ws:
            ws.receive_json()  # a foreign page never gets in, token or not
    with pytest.raises(WebSocketDisconnect) as e3:
        with c.websocket_connect("/ws", headers=UI_ORIGIN) as ws:
            ws.receive_json()  # the UI's origin alone: any local process can write that header
    assert e3.value.code == 4401
    with c.websocket_connect("/ws?token=SECRET", headers=UI_ORIGIN) as ws:
        boot(ws)  # the UI: its origin and the token
    with pytest.raises(WebSocketDisconnect) as e2:
        with c.websocket_connect("/live") as ws:
            ws.receive_json()
    assert e2.value.code == 4401


def test_writing_http_endpoints_need_the_token_and_no_page_may_read_it(monkeypatch, tmp_path):
    monkeypatch.setattr(auth, "token", lambda path=None: "SECRET")
    monkeypatch.setattr(server, "upload_dir", lambda: tmp_path / "uploads")
    c = TestClient(server.app)
    assert c.post("/upload?name=a.txt", content=b"12").status_code == 401
    assert c.post("/upload?name=a.txt", content=b"12", headers=UI_ORIGIN).status_code == 401
    assert not (tmp_path / "uploads").exists()
    assert c.post("/upload?name=a.txt", content=b"12", headers={"x-syrax-token": "SECRET"}).status_code == 200
    assert c.post("/upload?name=a.txt", content=b"12", headers={**UI_ORIGIN, "x-syrax-token": "SECRET"}).status_code == 200
    assert c.get("/health").status_code == 200  # liveness stays open to the local machine
    for headers in ({}, UI_ORIGIN, {"origin": "http://evil.example"}, {"x-syrax-token": "SECRET"}):
        r = c.get("/token", headers=headers)
        assert r.status_code == 410 and "SECRET" not in r.text, headers


def test_the_launcher_prints_the_token(tmp_path, monkeypatch):
    import importlib.util

    spec = importlib.util.spec_from_file_location("syrax_launcher_token", ROOT / "syrax.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(auth, "TOKEN_FILE", tmp_path / "ws.token")
    monkeypatch.setattr(auth, "token", lambda path=None: "PRINTED")
    out = []
    monkeypatch.setattr("builtins.print", lambda *a, **k: out.append(" ".join(str(x) for x in a)))
    assert mod.main(["--token"]) == 0 and out == ["PRINTED"]
