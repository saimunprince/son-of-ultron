"""Audit 2026-12-24, operations.

1. /health said "online" whatever the state and everything read it as readiness. /ready checks (journal writable,
   core, event loop, a brain), with two answers: `ready` (serve the UI) and `can_work` (a brain can take a call).
   The launcher and the release check ask it, and a server from before /ready (404) is judged by /health as before.
3. The `reset` notice said "Memory wiped." though only the conversation is cleared.
4. A restart ended the running task as "aborted by human" and the ledger counted a human stop.
5. The backup and the journal's pruning ran only inside an idle autonomy cycle: housekeeping.py runs them from a
   loop of its own, only while nothing runs.

No network: the in-process test client, fake `urlopen`, journals in tmp_path."""

import asyncio
import importlib.util
import io
import json
import sqlite3
import urllib.error
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from syrax import backup, housekeeping, releasecheck, server
from syrax import core as core_mod
from syrax.autonomy import Autonomy
from syrax.journal import Journal, get_journal
from syrax.test_backup import filled
from syrax.test_bridge import ORIGIN, boot, recv_until, script  # noqa: F401
from syrax.test_resources import IdleCore
from syrax.test_shutdown_stop import core_with, session_for

ROOT = Path(__file__).resolve().parents[2]


# ——— 1. /ready ———


def router(*statuses):
    return SimpleNamespace(active=None, describe=lambda: {"providers": [{"status": s} for s in statuses]})


@pytest.fixture
def served(monkeypatch):
    """The app without its lifespan, with a core that exists and has not built its agent yet."""
    monkeypatch.setattr(core_mod, "_core", SimpleNamespace(agent=None, busy=False))
    monkeypatch.setattr(server, "get_router", lambda: router("ready", "no-key"))
    return TestClient(server.app)


def test_ready_checks_and_says_so_without_auth_or_private_data(served):
    r = served.get("/ready")  # no Origin, no token
    body = r.json()
    assert r.status_code == 200 and body["ready"] is True and body["can_work"] is True and body["reasons"] == []
    assert body["checks"] == {
        "journal": {"ok": True, "writable": True}, "core": {"ok": True, "agent": "not built yet", "busy": False},
        "loop": {"ok": True, "watched": False}, "brains": {"ok": True, "ready": 1, "cooldown": 0}, "estop": {"active": False}}
    j = get_journal()
    assert j.get_meta(server.READY_PROBE_KEY) is not None and j.recent_events() == []  # a meta key, never an event row


def test_no_brain_is_ready_to_serve_but_cannot_work(served, monkeypatch):
    """A fresh install: the owner pastes the keys in the UI, so the launcher must still open it."""
    monkeypatch.setattr(server, "get_router", lambda: router("no-key", "off"))
    body = served.get("/ready")
    assert body.status_code == 200 and body.json()["ready"] is True and body.json()["can_work"] is False
    assert body.json()["reasons"] == ["brains:none_configured"]
    monkeypatch.setattr(server, "get_router", lambda: router("cooldown", "cooldown", "no-key"))
    body = served.get("/ready").json()
    assert body["ready"] is True and body["can_work"] is False and body["reasons"] == ["brains:all_cooling"]
    assert body["checks"]["brains"] == {"ok": False, "ready": 0, "cooldown": 2, "reason": "all_cooling"}


def test_a_journal_that_cannot_be_written_is_503(served, monkeypatch):
    def full(self, key, value):
        raise sqlite3.OperationalError("database or disk is full: /home/owner/secret/path")

    monkeypatch.setattr(Journal, "set_meta", full)
    r = served.get("/ready")
    assert r.status_code == 503 and r.json()["ready"] is False and r.json()["can_work"] is False
    assert r.json()["reasons"] == ["journal:not_writable"] and "secret" not in r.text
    monkeypatch.undo()
    monkeypatch.setattr(core_mod, "_core", SimpleNamespace(agent=None, busy=False))
    monkeypatch.setattr(server, "get_router", lambda: router("ready"))
    get_journal().read_only = True
    r = served.get("/ready")
    assert r.status_code == 503 and r.json()["reasons"] == ["journal:read_only"]
    get_journal().read_only = False
    assert served.get("/ready").status_code == 200


def test_a_missing_core_a_stalled_loop_and_the_emergency_stop(served, monkeypatch):
    from syrax import estop

    estop.set_stop(get_journal(), "a private note", "owner")
    r = served.get("/ready")
    assert r.status_code == 200 and r.json()["checks"]["estop"] == {"active": True} and "private" not in r.text  # reported, not a failure
    dog = SimpleNamespace(last_answer=__import__("time").monotonic() - 100.0, stalled_since=None, check_s=5.0)
    monkeypatch.setattr(server.app.state, "watchdog", dog, raising=False)
    r = served.get("/ready")
    assert r.status_code == 503 and r.json()["reasons"] == ["loop:stalled"] and r.json()["checks"]["loop"]["lag_s"] >= 100
    dog.last_answer = __import__("time").monotonic()
    assert served.get("/ready").json()["checks"]["loop"] == {"ok": True, "watched": True, "lag_s": 0.0}
    monkeypatch.setattr(core_mod, "_core", None)
    r = served.get("/ready")
    assert r.status_code == 503 and r.json()["reasons"] == ["core:missing"] and core_mod._core is None  # never built by the probe


def test_health_keeps_its_keys_and_adds_the_summary(served, monkeypatch):
    get_journal()
    body = served.get("/health").json()
    assert body["name"] == "SYRAX" and body["status"] == "online" and {"brain", "attention"} <= set(body)
    assert body["ready"] == {"ready": True, "can_work": True, "reasons": []}
    monkeypatch.setattr(core_mod, "_core", None)
    r = served.get("/health")
    assert r.status_code == 200 and r.json()["status"] == "online"  # liveness: the process answers
    assert r.json()["ready"] == {"ready": False, "can_work": False, "reasons": ["core:missing"]}


def test_the_running_server_is_ready(script):  # noqa: F811
    with TestClient(server.app) as client:
        body = client.get("/ready").json()
        assert body["ready"] is True and body["checks"]["loop"]["watched"] is True and body["checks"]["core"]["ok"] is True


# ——— 1. the launcher and the release check ———


@pytest.fixture
def launcher():
    spec = importlib.util.spec_from_file_location("syrax_launcher_ready", ROOT / "syrax.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Answer:
    def __init__(self, body, status=200):
        self.status, self._body = status, json.dumps(body).encode()

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def web(monkeypatch, launcher, answers):
    """urlopen answering from `answers` {url ending: body | (status, body)}; anything else is refused."""
    asked = []

    def urlopen(url, timeout=None):
        asked.append(url)
        for end, a in answers.items():
            if url.endswith(end):
                status, body = a if isinstance(a, tuple) else (200, a)
                if status >= 400:
                    raise urllib.error.HTTPError(url, status, "no", {}, io.BytesIO(json.dumps(body).encode()))
                return Answer(body, status)
        raise OSError("refused")

    monkeypatch.setattr(launcher.urllib.request, "urlopen", urlopen)
    return asked


def test_the_launcher_waits_for_ready_and_an_older_core_is_judged_by_health(launcher, monkeypatch):
    online = {"name": "SYRAX", "status": "online"}
    ui = f":{launcher.UI_PORT}"
    web(monkeypatch, launcher, {"/ready": {"ready": True, "can_work": False}, "/health": online, ui: {}})
    assert launcher.core_ready() is True and launcher.both_answer() is True  # no brain yet: the UI still opens
    web(monkeypatch, launcher, {"/ready": (503, {"ready": False, "reasons": ["journal:not_writable"]}), "/health": online, ui: {}})
    assert launcher.syrax_answers() is True and launcher.core_ready() is False and launcher.both_answer() is False
    asked = web(monkeypatch, launcher, {"/ready": (404, {"detail": "Not Found"}), "/health": online, ui: {}})
    assert launcher.core_ready() is True and launcher.both_answer() is True  # the known-good commit from before /ready
    assert any(u.endswith("/health") for u in asked)
    web(monkeypatch, launcher, {"/ready": (404, {}), "/health": {"name": "nova"}, ui: {}})
    assert launcher.core_ready() is False  # another program on the port
    web(monkeypatch, launcher, {ui: {}})
    assert launcher.core_ready() is False and launcher.both_answer() is False


def test_the_release_check_asks_ready_and_falls_back_on_404():
    online = lambda url: {"name": "SYRAX", "status": "online"}  # noqa: E731
    asked = []

    def says(*answers):
        left = list(answers)

        def ready(url):
            asked.append(url)
            return left.pop(0) if len(left) > 1 else left[0]
        return ready

    go = lambda ready, wait=5: asyncio.run(releasecheck.check_health("http://x:1/health", wait=wait, every=0.01, get=online, ready=ready))  # noqa: E731
    rec = go(says((503, {"ready": False, "reasons": ["loop:stalled"]}), None, (200, {"ready": True})))
    assert rec["ok"] is True and "/ready says ready" in rec["detail"] and asked[0] == "http://x:1/ready" and len(asked) == 3
    rec = go(says((404, None)))
    assert rec["ok"] is True and "no /ready" in rec["detail"]
    rec = go(says((503, {"ready": False, "reasons": ["journal:not_writable"]})), wait=0.05)
    assert rec["ok"] is False and "journal:not_writable" in rec["detail"]
    rec = go(says((200, {"ready": True, "can_work": False, "reasons": ["brains:all_cooling"]})))
    assert rec["ok"] is True  # brains out of quota never revert a release


# ——— 3. the reset notice ———


def test_the_reset_notice_says_what_a_reset_does(script):  # noqa: F811
    with TestClient(server.app) as client:
        with client.websocket_connect("/ws", headers=ORIGIN) as ws:
            boot(ws)
            ws.send_json({"type": "reset"})
            notice, _ = recv_until(ws, "notice")
    assert "wiped" not in notice["text"].lower()
    assert "Conversation cleared" in notice["text"] and "remember" in notice["text"] and "kept" in notice["text"]


# ——— 4. a restart is not the human's stop ———


def cancelled(journal, task_id):
    return [e["payload"] for e in journal.events(task_id) if e["type"] == "task.cancelled"][-1]


def test_a_shutdown_stop_is_classed_shutdown_and_a_human_stop_stays_human(tmp_path):
    assert core_mod.cancel_class(core_mod.SHUTDOWN_REASON) == "shutdown" and "by human" not in core_mod.SHUTDOWN_REASON
    assert core_mod.cancel_class("aborted by human") == "human"
    c, agent = core_with(tmp_path)
    s = session_for(c)

    async def go():
        out = []
        for msg in ({"type": "stop", "reason": "shutdown"}, {"type": "stop"}):
            agent.running.clear()
            c._queue_hold_until = 0.0
            out.append(await c.submit("first", "first", "s1"))
            await agent.running.wait()
            await s.handle(msg)
            await c.wait()
        return out

    a, b = asyncio.run(go())
    assert c.journal.task(a)["status"] == "CANCELLED" and c.journal.task(a)["error"] == core_mod.SHUTDOWN_REASON
    assert cancelled(c.journal, a) == {"error": core_mod.SHUTDOWN_REASON, "error_class": "shutdown"}
    assert cancelled(c.journal, b) == {"error": "aborted by human", "error_class": "human"}
    # the ledger's count of human stops (rise.py reads task.cancelled whose error is LIKE '%by human%')
    db = sqlite3.connect(c.journal.path)
    n = db.execute("SELECT COUNT(*) FROM events WHERE type='task.cancelled' AND json_extract(payload,'$.error') LIKE '%by human%'").fetchone()[0]
    db.close()
    assert n == 1
    c.journal.close()


def test_core_shutdown_gives_the_same_reason(tmp_path):
    c, agent = core_with(tmp_path)

    async def go():
        t = await c.submit("first", "first", "s1")
        await agent.running.wait()
        await c.shutdown()
        return t

    t = asyncio.run(go())
    assert cancelled(c.journal, t) == {"error": core_mod.SHUTDOWN_REASON, "error_class": "shutdown"}
    c.journal.close()


# ——— 5. housekeeping ———


@pytest.fixture(autouse=True)
def no_housekeeping_state(monkeypatch):
    monkeypatch.setattr(housekeeping, "_failed_at", None)
    monkeypatch.setattr(housekeeping, "_running", False)


def test_one_tick_backs_up_and_prunes_with_autonomy_off_and_the_stop_on(tmp_path):
    from syrax import estop

    j = filled(tmp_path)  # an objective is open: the autonomy cycle's idle branch would never be reached
    root = tmp_path / "config" / "backups"
    core = IdleCore(j)
    core.autonomy = Autonomy(core, j)
    assert core.autonomy.enabled is False
    estop.set_stop(j, "stopped", "owner")
    out = asyncio.run(housekeeping.tick(core))
    snaps = backup.snapshots(root)
    assert len(snaps) == 1 and backup.verify(snaps[0])["ok"] and out["backup"]["name"] == snaps[0].name and out["errors"] == []
    kinds = [e["type"] for e in j.recent_events()]
    assert kinds.index("backup.completed") < kinds.index("backup.rehearsed") < kinds.index("maintenance.completed")
    assert out["maintenance"]["tasks_examined"] == 0 and j.get_meta("last_backup") and j.get_meta("last_maintenance")
    again = asyncio.run(housekeeping.tick(core))  # not due: a second call does nothing
    assert again == {"backup": None, "maintenance": None, "errors": []} and len(backup.snapshots(root)) == 1
    j.close()


def test_a_busy_core_skips(tmp_path):
    j = filled(tmp_path)
    core = IdleCore(j)
    core.busy = True
    assert asyncio.run(housekeeping.tick(core)) == {"skipped": "a task is running"}
    core.busy, core.queued = False, lambda: [{"task_id": "t"}]
    assert "waiting" in asyncio.run(housekeeping.tick(core))["skipped"]
    core.queued, core.quality = lambda: [], SimpleNamespace(running=True)
    assert "quality" in asyncio.run(housekeeping.tick(core))["skipped"]
    core.quality, core.autonomy = None, SimpleNamespace(_cycle_running=True)
    assert "cycle" in asyncio.run(housekeeping.tick(core))["skipped"]
    assert backup.snapshots(tmp_path / "config" / "backups") == [] and j.get_meta("last_backup") is None
    j.close()


def test_a_failure_is_journaled_logged_and_never_raised_and_the_loop_goes_on(tmp_path, monkeypatch):
    j = filled(tmp_path)
    core = IdleCore(j)

    def boom(self, path):
        raise OSError("disk full")

    monkeypatch.setattr(Journal, "backup_to", boom)
    out = asyncio.run(housekeeping.tick(core))
    assert out["backup"] is None and "disk full" in out["errors"][0] and out["maintenance"] is not None  # pruning still ran
    assert [e for e in j.recent_events() if e["type"] == "backup.failed"]
    assert "failed" in asyncio.run(housekeeping.tick(core))["skipped"]  # not again at every tick
    assert len([e for e in j.recent_events() if e["type"] == "backup.failed"]) == 1

    ticks = []

    async def bad_tick(c):
        ticks.append(c)
        raise RuntimeError("anything")

    monkeypatch.setattr(housekeeping, "tick", bad_tick)

    async def run_loop():
        t = asyncio.create_task(housekeeping.loop(core, every=0.01, first=0.0))
        await asyncio.sleep(0.1)
        assert not t.done()  # the error did not end the loop
        t.cancel()
        await asyncio.gather(t, return_exceptions=True)

    asyncio.run(run_loop())
    assert len(ticks) >= 2
    j.close()


def test_the_switch_and_the_test_suite_keep_the_loop_off(monkeypatch):
    assert housekeeping.enabled() is False  # conftest: no test server starts a real backup
    monkeypatch.setenv("SYRAX_HOUSEKEEPING", "1")
    assert housekeeping.enabled() is True
    monkeypatch.setenv("SYRAX_HOUSEKEEPING", "0")
    assert housekeeping.enabled() is False
