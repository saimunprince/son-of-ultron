"""Audit 2026-10-25: /self and /voice answered anyone on the machine while /stt wanted an allowed Origin or the token.
Audit 2026-12-24: an allowed Origin is no longer enough anywhere (any local process can write the header), and the
"story" sections of /self, which answered with no credentials at all, need the token like the rest: `goals` is the
owner's objectives and `memory` what is remembered about them. Only /health and /ready stay open. The two tests that
pinned the old rule were rewritten to the new one; probe.py sends the token now."""

from types import SimpleNamespace

from syrax import auth, probe, server
from syrax.selfmodel import SECTIONS
from syrax.test_bridge import TestClient, script  # noqa: F401

MACHINE = {"summary", "structure", "runtime", "all"}
UI_ORIGIN = {"origin": "http://localhost:3000"}  # the header alone, as a forger would send it


def snapshot(section):
    if section not in SECTIONS:
        raise ValueError(f"unknown section {section!r}")
    return {section: {"stub": True}}


def client_with_stub_core(monkeypatch):
    monkeypatch.setattr(server, "get_core", lambda: SimpleNamespace(selfmodel=SimpleNamespace(snapshot=snapshot)))
    monkeypatch.setattr(auth, "token", lambda path=None: "SECRET")
    return TestClient(server.app)


def test_self_machine_sections_need_the_token_whatever_the_origin(monkeypatch):
    c = client_with_stub_core(monkeypatch)
    for q in ("", "?section=summary", "?section=structure", "?section=runtime", "?section=all"):
        r = c.get(f"/self{q}")
        assert r.status_code == 401 and "token" in r.json()["detail"], q
    assert c.get("/self", headers=UI_ORIGIN).status_code == 401
    assert c.get("/self", headers={**UI_ORIGIN, "x-syrax-token": "SECRET"}).status_code == 200
    assert c.get("/self?section=runtime&token=SECRET").status_code == 200
    assert c.get("/self?section=runtime", headers={"x-syrax-token": "SECRET"}).status_code == 200
    assert c.get("/self?section=runtime&token=wrong").status_code == 401
    assert c.get("/self?section=runtime&token=SECRET", headers={"origin": "http://evil.example"}).status_code == 403


def test_story_sections_need_the_token_and_health_stays_readable(monkeypatch):
    c = client_with_stub_core(monkeypatch)
    for s in sorted(set(SECTIONS) - MACHINE):
        assert c.get(f"/self?section={s}").status_code == 401, s
        assert c.get(f"/self?section={s}", headers=UI_ORIGIN).status_code == 401, s
        assert c.get(f"/self?section={s}", headers={"x-syrax-token": "SECRET"}).status_code == 200, s
    assert c.get("/self?section=nope").status_code == 401  # who may ask comes first
    assert c.get("/self?section=nope&token=SECRET").status_code == 400  # an unknown section is 400 as before
    assert c.get("/health").status_code == 200
    assert server.SELF_OPEN_SECTIONS == frozenset()  # every section is on the token's side


def test_voice_needs_the_token_whatever_the_origin(monkeypatch):
    c = client_with_stub_core(monkeypatch)
    assert c.get("/voice").status_code == 401
    assert c.get("/voice", headers={"origin": "http://evil.example"}).status_code == 403
    assert c.get("/voice", headers=UI_ORIGIN).status_code == 401
    ok = c.get("/voice", headers={**UI_ORIGIN, "x-syrax-token": "SECRET"})
    assert ok.status_code == 200 and {"tts_voice", "stt", "whisper"} <= set(ok.json())
    assert c.get("/voice?token=SECRET").status_code == 200
    assert c.get("/voice", headers={"x-syrax-token": "SECRET"}).status_code == 200


def test_the_probe_presents_the_ui_origin_and_the_token_so_it_still_reads_the_structure(monkeypatch):
    c = client_with_stub_core(monkeypatch)
    origin = probe.endpoints()["origin"]
    assert origin in server.ALLOWED_ORIGINS and probe.credentials() == {auth.HEADER: "SECRET"}
    assert c.get("/self?section=structure", headers={"origin": origin}).status_code == 401
    assert c.get("/self?section=structure", headers={"origin": origin, **probe.credentials()}).status_code == 200
