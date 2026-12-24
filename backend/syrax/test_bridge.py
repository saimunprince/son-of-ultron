"""End-to-end test of the SYRAX WebSocket bridge with a scripted fake LLM.

Run: SYRAX_DISABLE_BROWSER_USE=1 .venv/bin/python -m pytest syrax/test_bridge.py -q
"""

import asyncio
import json
import os

import tempfile  # noqa: E402

os.environ.setdefault("SYRAX_DISABLE_BROWSER_USE", "1")
_tmp_mem = __import__("tempfile").mkdtemp()
os.environ.setdefault("SYRAX_MEMORY_FILE", os.path.join(_tmp_mem, "memory.json"))
os.environ.setdefault("SYRAX_HISTORY_FILE", os.path.join(_tmp_mem, "history.jsonl"))
os.environ.setdefault("SYRAX_BROWSER", "0")
os.environ.setdefault("SYRAX_BRIEFING", "0")  # the daily briefing card would shift presentation counts
os.environ.setdefault("SYRAX_BRAINS_FILE", os.path.join(tempfile.mkdtemp(), "brains.json"))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from openai.types.chat import ChatCompletionMessage  # noqa: E402
from openai.types.chat.chat_completion_message_tool_call import (  # noqa: E402
    ChatCompletionMessageToolCall,
    Function,
)

from syrax.brains import BrainRouter  # noqa: E402
from app.tool.base import BaseTool  # noqa: E402
from syrax import server  # noqa: E402
from syrax.agent import SyraxAgent  # noqa: E402

from syrax import auth  # noqa: E402

# Audit 2026-12-24: the UI's Origin alone admits nobody now (auth.py); the UI sends the token with it, and so does
# every test that connects as the UI. The token is the test run's own (conftest points the secrets folder at a
# temporary one).
ORIGIN = {"origin": "http://localhost:3000", auth.HEADER: auth.token()}


def reply(text):
    return ChatCompletionMessage(role="assistant", content=text)


def call(name, args, text="", cid=None):
    cid = cid or f"call_{name}_{abs(hash(json.dumps(args))) % 10000}"
    return ChatCompletionMessage(
        role="assistant",
        content=text,
        tool_calls=[
            ChatCompletionMessageToolCall(
                id=cid, type="function", function=Function(name=name, arguments=json.dumps(args))
            )
        ],
    )


class Script:
    def __init__(self):
        self.queue = []
        self.seen = []

    async def __call__(self, llm, messages, **kwargs):
        self.seen.append(messages)
        item = self.queue.pop(0)
        if callable(item):
            return await item()
        return item


class SlowTool(BaseTool):
    name: str = "slow"
    description: str = "sleeps"
    parameters: dict = {"type": "object", "properties": {}}

    async def execute(self):
        await asyncio.sleep(30)
        return "never"


@pytest.fixture
def script(monkeypatch):
    s = Script()

    async def fake(self, messages, **kwargs):
        return await s(self, messages, **kwargs)

    monkeypatch.setattr(BrainRouter, "ask_tool", fake)

    orig_create = SyraxAgent.create.__func__

    async def create(cls, **kw):
        agent = await orig_create(cls, **kw)
        agent.available_tools.add_tool(SlowTool())
        return agent

    monkeypatch.setattr(SyraxAgent, "create", classmethod(create))
    return s


def recv_until(ws, kind, limit=50):
    seen = []
    for _ in range(limit):
        e = ws.receive_json()
        seen.append(e)
        if e["type"] == kind:
            return e, seen
    raise AssertionError(f"no {kind} in {seen}")


def boot(ws):
    hello, _ = recv_until(ws, "hello")
    recv_until(ws, "state")
    return hello


def test_rejects_foreign_origin(script):
    client = TestClient(server.app)
    with pytest.raises(Exception):
        with client.websocket_connect("/ws", headers={"origin": "https://evil.example"}) as ws:
            ws.receive_json()


def boot_all(ws):
    hello, _ = recv_until(ws, "hello")
    brains, _ = recv_until(ws, "brains")
    recv_until(ws, "state")
    return hello, brains


def test_hello_and_brain_panel(script):
    with TestClient(server.app).websocket_connect("/ws", headers=ORIGIN) as ws:
        hello, brains = boot_all(ws)
        ids = [p["id"] for p in brains["providers"]]
        assert "pollinations" in ids and "ollama" in ids and "gemini" in ids
        poll = next(p for p in brains["providers"] if p["id"] == "pollinations")
        assert poll["enabled"] and not poll["key_required"]
        ws.send_json({"type": "brains_save", "providers": {"gemini": {"api_key": "AIzaTESTKEY12345"}}})
        saved, _ = recv_until(ws, "brains")
        gem = next(p for p in saved["providers"] if p["id"] == "gemini")
        assert gem["has_key"] and gem["enabled"] and gem["key_hint"] == "••••2345"
        assert "AIzaTESTKEY12345" not in json.dumps(saved)  # key never echoed
        ws.send_json({"type": "brains_save", "providers": {"gemini": {"api_key": ""}}})
        cleared, _ = recv_until(ws, "brains")
        assert not next(p for p in cleared["providers"] if p["id"] == "gemini")["has_key"]


def test_chat_reply_ends_turn(script):
    script.queue = [reply("Ami SYRAX. Bol.")]
    with TestClient(server.app).websocket_connect("/ws", headers=ORIGIN) as ws:
        hello = boot(ws)
        assert {"python_execute", "ask_human", "terminate"} <= set(hello["tools"])
        ws.send_json({"type": "task", "text": "ke tui?"})
        final, _ = recv_until(ws, "final")
        assert final["text"] == "Ami SYRAX. Bol."
        assert script.queue == []  # exactly one LLM call, no runaway loop


def test_tool_flow_streams_and_terminates(script):
    script.queue = [
        call("python_execute", {"code": "print(6*7)"}, "Hisab kortesi."),
        call("terminate", {"status": "success"}, "Uttor 42. Done."),
    ]
    with TestClient(server.app).websocket_connect("/ws", headers=ORIGIN) as ws:
        boot(ws)
        ws.send_json({"type": "task", "text": "6*7 koto?"})
        res, seen = recv_until(ws, "tool_result")
        assert res["name"] == "python_execute" and res["ok"] and "42" in res["output"]
        assert any(e["type"] == "state" and e.get("state") == "acting" for e in seen)
        final, _ = recv_until(ws, "final")
        assert final["text"] == "Uttor 42. Done."


def test_ask_human_roundtrip(script):
    script.queue = [
        call("ask_human", {"inquire": "Kon folder?"}),
        call("terminate", {"status": "success"}, "Thik ache."),
    ]
    with TestClient(server.app).websocket_connect("/ws", headers=ORIGIN) as ws:
        boot(ws)
        ws.send_json({"type": "task", "text": "file banao"})
        ask, _ = recv_until(ws, "ask")
        assert ask["question"] == "Kon folder?"
        ws.send_json({"type": "answer", "text": "workspace"})
        res, _ = recv_until(ws, "tool_result")
        assert "workspace" in res["output"]
        recv_until(ws, "final")


def test_abort_repairs_memory_and_next_task_works(script):
    script.queue = [call("slow", {}, cid="call_slow"), reply("Abar ready.")]
    with TestClient(server.app).websocket_connect("/ws", headers=ORIGIN) as ws:
        boot(ws)
        ws.send_json({"type": "task", "text": "wait"})
        recv_until(ws, "tool_start")
        ws.send_json({"type": "stop"})
        notice, _ = recv_until(ws, "notice")
        assert "aborted" in notice["text"].lower()
        recv_until(ws, "state")
        ws.send_json({"type": "task", "text": "abar?"})
        final, _ = recv_until(ws, "final")
        assert final["text"] == "Abar ready."
    # the dangling tool call must not be sent to the LLM again
    last = script.seen[-1]
    assert not any(getattr(m, "tool_calls", None) and m.tool_calls[0].id == "call_slow" for m in last)
    # and the model is told the old task was cancelled
    assert any("aborted the previous task" in (getattr(m, "content", "") or "") for m in last)


def test_python_execute_does_not_block_loop(script):
    script.queue = [
        call("python_execute", {"code": "import time; time.sleep(3); print('x')"}, cid="call_py"),
        reply("never reached"),
    ]
    with TestClient(server.app).websocket_connect("/ws", headers=ORIGIN) as ws:
        boot(ws)
        ws.send_json({"type": "task", "text": "sleep"})
        recv_until(ws, "tool_start")
        ws.send_json({"type": "ping"})
        pong, seen = recv_until(ws, "pong", limit=5)  # must arrive while code runs
        assert not any(e["type"] == "tool_result" for e in seen)
        ws.send_json({"type": "stop"})
        recv_until(ws, "notice")


def test_malformed_message_does_not_kill_session(script):
    with TestClient(server.app).websocket_connect("/ws", headers=ORIGIN) as ws:
        boot(ws)
        ws.send_text("not json")
        err, _ = recv_until(ws, "error")
        assert "Malformed" in err["message"]
        ws.send_json({"type": "ping"})
        recv_until(ws, "pong")


# ——— durable journal + core (task runs independently of the session) ———

from syrax.journal import Journal, get_journal  # noqa: E402
import syrax.journal as journal_mod  # noqa: E402
import syrax.core as core_mod  # noqa: E402


def drain_until_idle(ws, limit=80):
    seen = []
    for _ in range(limit):
        e = ws.receive_json()
        seen.append(e)
        if e["type"] == "state" and e.get("state") == "idle":
            return seen
    raise AssertionError(f"never idle: {seen}")


def test_chat_task_is_journaled_as_success_with_final_evidence(script):
    script.queue = [reply("Ami SYRAX. Bol.")]
    with TestClient(server.app).websocket_connect("/ws", headers=ORIGIN) as ws:
        hello = boot(ws)
        assert hello["interrupted"] == [] and hello["running"] is None and hello["recent"] == []
        ws.send_json({"type": "task", "text": "ke tui?"})
        seen = drain_until_idle(ws)
    j = get_journal()
    task = j.tasks()[0]
    assert task["status"] == "SUCCESS" and task["result"] == "Ami SYRAX. Bol." and task["stage"] == "done"
    assert [e["type"] for e in j.events(task["task_id"])] == [
        "task.started", "think", "final", "checkpoint.created", "task.completed",
    ]
    started = [e for e in seen if e["type"] == "task" and e["event"] == "started"][0]
    assert started["task_id"] == task["task_id"]
    final = [e for e in seen if e["type"] == "final"][0]
    assert final["task_id"] == task["task_id"] and "event_id" in final
    assert any(e["type"] == "task" and e["event"] == "completed" and e["status"] == "SUCCESS" for e in seen)
    # the "user" echo stays direct and unchanged
    assert {"type": "user", "text": "ke tui?", "voice": False} in seen


def test_tool_task_records_steps_operation_and_checkpoints(script):
    script.queue = [
        call("python_execute", {"code": "print(6*7)"}, "Hisab kortesi."),
        call("terminate", {"status": "success"}, "Uttor 42. Done."),
    ]
    with TestClient(server.app).websocket_connect("/ws", headers=ORIGIN) as ws:
        boot(ws)
        ws.send_json({"type": "task", "text": "6*7 koto?"})
        seen = drain_until_idle(ws)
    j = get_journal()
    task = j.tasks()[0]
    kinds = [e["type"] for e in j.events(task["task_id"])]
    assert kinds[:4] == ["task.started", "think", "tool.started", "tool.completed"]
    assert kinds.count("checkpoint.created") == 3  # after python_execute, after terminate, at final
    assert task["status"] == "SUCCESS" and task["current_step"] == 2 and task["operation"] is None
    cps = j.checkpoints(task["task_id"])
    assert cps[0]["stage"] == "observed:python_execute"
    assert cps[0]["completed_steps"] == [{"step": 1, "tool": "python_execute", "id": cps[0]["completed_steps"][0]["id"], "ok": True}]
    # 2026-11-01 (LIFE-5): only the latest checkpoint keeps the conversation; it holds the tool result, the first none
    assert any(m.get("role") == "tool" for m in cps[-1]["context"]) and cps[0]["context"] == []
    ts = [e for e in seen if e["type"] == "tool_start"][0]
    assert ts["step"] == 1 and ts["task_id"] == task["task_id"]
    assert any(e["type"] == "checkpoint" for e in seen)


def test_stop_journals_cancelled(script):
    script.queue = [call("slow", {}, cid="call_slow")]
    with TestClient(server.app).websocket_connect("/ws", headers=ORIGIN) as ws:
        boot(ws)
        ws.send_json({"type": "task", "text": "wait"})
        recv_until(ws, "tool_start")
        ws.send_json({"type": "stop"})
        seen = drain_until_idle(ws)
    task = get_journal().tasks()[0]
    assert task["status"] == "CANCELLED" and task["error"] == "aborted by human"
    assert any(e["type"] == "task" and e["event"] == "cancelled" for e in seen)


def test_llm_error_journals_failed(script):
    async def boom():
        raise RuntimeError("brain melted")

    script.queue = [boom]
    with TestClient(server.app).websocket_connect("/ws", headers=ORIGIN) as ws:
        boot(ws)
        ws.send_json({"type": "task", "text": "x"})
        seen = drain_until_idle(ws)
    assert any(e["type"] == "error" and "brain melted" in e["message"] for e in seen)
    task = get_journal().tasks()[0]
    assert task["status"] == "FAILED" and "brain melted" in task["error"]


def test_tool_error_is_journaled_as_tool_failed_and_task_continues(script):
    script.queue = [
        call("python_execute", {"code": "raise ValueError('nope')"}),
        reply("It failed, as expected."),
    ]
    with TestClient(server.app).websocket_connect("/ws", headers=ORIGIN) as ws:
        boot(ws)
        ws.send_json({"type": "task", "text": "break"})
        drain_until_idle(ws)
    j = get_journal()
    task = j.tasks()[0]
    kinds = [e["type"] for e in j.events(task["task_id"])]
    assert "tool.failed" in kinds and task["status"] == "SUCCESS"
    assert j.checkpoints(task["task_id"])[0]["evidence_state"] == "PARTIAL"


def test_ask_blocks_then_answer_is_recorded(script):
    script.queue = [
        call("ask_human", {"inquire": "Kon folder?"}),
        call("terminate", {"status": "success"}, "Thik ache."),
    ]
    with TestClient(server.app).websocket_connect("/ws", headers=ORIGIN) as ws:
        boot(ws)
        ws.send_json({"type": "task", "text": "file banao"})
        recv_until(ws, "ask")
        j = get_journal()
        assert j.tasks()[0]["status"] == "BLOCKED" and j.tasks()[0]["operation"]["name"] == "ask_human"
        ws.send_json({"type": "answer", "text": "workspace"})
        user, _ = recv_until(ws, "user")
        assert user["text"] == "workspace" and "task_id" in user
        drain_until_idle(ws)
    task = get_journal().tasks()[0]
    kinds = [e["type"] for e in get_journal().events(task["task_id"])]
    assert "ask" in kinds and "answer" in kinds and task["status"] == "SUCCESS"


def test_task_survives_disconnect_and_reconnect_replays_it(script):
    script.queue = [
        call("python_execute", {"code": "import time; time.sleep(1.5); print('slow ok')"}, cid="call_py"),
        reply("Finished while you were away."),
    ]
    with TestClient(server.app) as client:  # one event loop for both connections
        with client.websocket_connect("/ws", headers=ORIGIN) as ws:
            boot(ws)
            ws.send_json({"type": "task", "text": "long job"})
            recv_until(ws, "tool_start")
        # browser gone; SYRAX keeps working
        core = core_mod.get_core()
        assert core.busy
        with client.websocket_connect("/ws", headers=ORIGIN) as ws2:
            hello, seen = recv_until(ws2, "hello")
            assert hello["running"]["goal"] == "long job" and hello["running"]["task_id"] == core.current.task_id
            replay, _ = recv_until(ws2, "task_events")
            assert [e["type"] for e in replay["events"]][:3] == ["task.started", "think", "tool.started"]
            state, _ = recv_until(ws2, "state")
            assert state["state"] in ("acting", "thinking")
            final, _ = recv_until(ws2, "final")
            assert final["text"] == "Finished while you were away."
            drain_until_idle(ws2)
        task = get_journal().tasks()[0]
        assert task["status"] == "SUCCESS" and task["current_step"] == 2
    # lifespan shutdown closed the journal; reopening sees the same durable truth
    assert get_journal().tasks()[0]["status"] == "SUCCESS"


def test_two_sessions_observe_the_same_task_and_only_one_may_run(script):
    script.queue = [
        call("python_execute", {"code": "import time; time.sleep(1); print('shared')"}),
        reply("Shared done."),
    ]
    with TestClient(server.app) as client:
        with client.websocket_connect("/ws", headers=ORIGIN) as a, client.websocket_connect("/ws", headers=ORIGIN) as b:
            boot(a)
            boot(b)
            a.send_json({"type": "task", "text": "shared job"})
            recv_until(b, "tool_start")
            b.send_json({"type": "task", "text": "me too"})
            notice, _ = recv_until(b, "notice")
            assert "Already executing" in notice["text"]
            fa, _ = recv_until(a, "final")
            fb, _ = recv_until(b, "final")
            assert fa["text"] == fb["text"] == "Shared done." and fa["event_id"] == fb["event_id"]
            drain_until_idle(a)
            drain_until_idle(b)
    assert len(get_journal().tasks()) == 1


def test_history_task_events_and_verifications_over_ws(script):
    script.queue = [reply("one"), reply("two")]
    with TestClient(server.app).websocket_connect("/ws", headers=ORIGIN) as ws:
        boot(ws)
        for text in ("first", "second"):
            ws.send_json({"type": "task", "text": text})
            drain_until_idle(ws)
        ws.send_json({"type": "history", "limit": 1})
        hist, _ = recv_until(ws, "history")
        assert [t["goal"] for t in hist["tasks"]] == ["second"] and hist["tasks"][0]["status"] == "SUCCESS"
        ws.send_json({"type": "task_events", "task_id": hist["tasks"][0]["task_id"]})
        ev, _ = recv_until(ws, "task_events")
        assert [e["type"] for e in ev["events"]][0] == "task.started"
        get_journal().record_verification_sync({"status": "GREEN", "gates": [{"name": "pytest", "status": "PASS", "required": True}]})
        ws.send_json({"type": "verifications"})
        v, _ = recv_until(ws, "verifications")
        assert v["verifications"][0]["status"] == "GREEN"
        ws.send_json({"type": "history", "limit": "garbage"})
        hist2, _ = recv_until(ws, "history")
        assert len(hist2["tasks"]) == 2


def seed_interrupted(tmp_path, target=None):
    """A previous process died mid str_replace_editor create. Returns task_id."""
    old = Journal(tmp_path / "journal.db", boot_id="dead-boot", recover=False)
    t = old.start_task_sync("write greeting file")
    old.record_sync("think", {"step": 1, "content": "writing"}, task_id=t)
    old.record_sync("tool.started", {
        "id": "e1", "name": "str_replace_editor",
        "args": {"command": "create", "path": str(target or tmp_path / "greeting.txt"), "file_text": "hello"},
        "step": 1,
    }, task_id=t)
    old.close()
    return t


def test_hello_lists_interrupted_task_with_verified_recovery_state(script, tmp_path):
    target = tmp_path / "greeting.txt"
    t = seed_interrupted(tmp_path, target)
    target.write_text("hello")  # the write actually landed before the crash
    with TestClient(server.app).websocket_connect("/ws", headers=ORIGIN) as ws:
        hello = boot(ws)
    assert len(hello["interrupted"]) == 1
    it = hello["interrupted"][0]
    assert it["task_id"] == t and it["step"] == 1 and it["tool"] == "str_replace_editor"
    assert it["recovery_state"] == "RESUMABLE" and it["operation_state"] == "COMPLETED"
    row = get_journal().task(t)
    assert row["status"] == "INTERRUPTED" and row["recovery"]["checks"]["operation"]["content_matches"] is True


def test_resume_continues_interrupted_task_with_restored_context(script, tmp_path):
    t = seed_interrupted(tmp_path)
    script.queue = [reply("Greeting file is there. Done.")]
    with TestClient(server.app).websocket_connect("/ws", headers=ORIGIN) as ws:
        hello = boot(ws)
        assert hello["interrupted"][0]["recovery_state"] == "RESUMABLE"  # file missing → NOT_STARTED, safe to redo
        ws.send_json({"type": "resume", "task_id": t})
        resumed, _ = recv_until(ws, "recovery")
        assert resumed["event"] == "resumed" and resumed["task_id"] == t
        final, _ = recv_until(ws, "final")
        assert final["task_id"] == t
        drain_until_idle(ws)
        ws.send_json({"type": "resume", "task_id": t})
        notice, _ = recv_until(ws, "notice")
        assert "not INTERRUPTED" in notice["text"]
    row = get_journal().task(t)
    assert row["status"] == "SUCCESS" and row["result"] == "Greeting file is there. Done."
    kinds = [e["type"] for e in get_journal().events(t)]
    assert kinds[-7:] == ["recovery.verified", "task.interrupted", "recovery.resumed", "think", "final", "checkpoint.created", "task.completed"]
    # the model was told about the interruption and the operation state
    last_msgs = script.seen[-1]
    assert any("RESUMED AFTER INTERRUPTION" in (getattr(m, "content", "") or "") and "NOT_STARTED" in m.content for m in last_msgs)
    assert any("Continue the interrupted task: write greeting file" in (getattr(m, "content", "") or "") for m in last_msgs)


def test_resume_refuses_while_busy_and_unknown_task(script):
    script.queue = [call("slow", {}, cid="call_slow")]
    with TestClient(server.app).websocket_connect("/ws", headers=ORIGIN) as ws:
        boot(ws)
        ws.send_json({"type": "resume", "task_id": "nope"})
        n, _ = recv_until(ws, "notice")
        assert "unknown task" in n["text"]
        ws.send_json({"type": "task", "text": "wait"})
        recv_until(ws, "tool_start")
        ws.send_json({"type": "resume", "task_id": "nope"})
        n, _ = recv_until(ws, "notice")
        assert "Already executing" in n["text"]
        ws.send_json({"type": "stop"})
        drain_until_idle(ws)


def test_journal_write_failure_never_fakes_success(script, monkeypatch):
    script.queue = [reply("I did answer.")]
    calls = {"n": 0}
    orig = Journal.record_sync

    def flaky(self, type_, payload=None, task_id=None, volatile=None, dedupe_key=None):
        calls["n"] += 1
        if calls["n"] >= 1:  # task.started goes through start_task_sync; every event write fails
            raise __import__("sqlite3").OperationalError("disk I/O error")
        return orig(self, type_, payload, task_id, volatile, dedupe_key)

    monkeypatch.setattr(Journal, "record_sync", flaky)
    with TestClient(server.app).websocket_connect("/ws", headers=ORIGIN) as ws:
        boot(ws)
        ws.send_json({"type": "task", "text": "hi"})
        seen = drain_until_idle(ws)
        ws.send_json({"type": "ping"})
        recv_until(ws, "pong")  # session survives
    think = [e for e in seen if e["type"] == "think"][0]
    assert think.get("unjournaled") is True
    assert any(e["type"] == "error" and "Journal unavailable" in e["message"] for e in seen)
    assert not any(e["type"] == "final" for e in seen)  # reply was never certified
    monkeypatch.setattr(Journal, "record_sync", orig)
    task = get_journal().tasks()[0]
    assert task["status"] == "IN_PROGRESS"  # truthfully unresolved; next boot marks it INTERRUPTED


# ——— self-model ———


def test_self_model_over_ws_and_http_reflects_real_state(script):
    script.queue = [reply("I am SYRAX.")]
    client = TestClient(server.app)
    with client.websocket_connect("/ws", headers=ORIGIN) as ws:
        hello = boot(ws)
        assert "self_inspect" in hello["tools"]
        ws.send_json({"type": "task", "text": "who are you"})
        drain_until_idle(ws)
        ws.send_json({"type": "self_model"})
        sm, _ = recv_until(ws, "self_model")
        assert sm["section"] == "summary" and sm["identity"]["name"] == "SYRAX"
        assert sm["tasks_by_status"] == {"SUCCESS": 1} and sm["running_task"] is None
        caps = {c["capability"] for c in sm["capabilities"]}
        assert caps == set(hello["tools"])  # registry = the tools actually registered
        ws.send_json({"type": "self_model", "section": "soul"})
        err, _ = recv_until(ws, "error")
        assert "unknown section" in err["message"]
    # audit 2026-12-24: `behavior` answered anyone on the machine; every section of /self needs the token now
    assert client.get("/self?section=behavior").status_code == 401
    r = client.get("/self?section=behavior", headers=ORIGIN)
    assert r.status_code == 200 and r.json()["behavior"]["tasks_total"] == 1
    assert client.get("/self?section=nope", headers=ORIGIN).status_code == 400


def test_agent_can_inspect_itself_through_the_tool(script):
    script.queue = [
        call("self_inspect", {"section": "capabilities"}),
        reply("I have tools. Evidence attached."),
    ]
    with TestClient(server.app).websocket_connect("/ws", headers=ORIGIN) as ws:
        boot(ws)
        ws.send_json({"type": "task", "text": "what can you do?"})
        res, _ = recv_until(ws, "tool_result")
        assert res["name"] == "self_inspect" and res["ok"]
        body = res["output"].split("executed:\n", 1)[1]  # upstream prefixes tool output
        # the wire event carries a 4000-char preview (RESULT_PREVIEW_CHARS); the model gets the full text. The list is
        # alphabetical: with every tool added since, python_execute fell outside the preview (2026-12-16), the first never does
        assert body.startswith('{"capabilities":[{"capability":"apply_patch"')
        assert res["truncated"] is (len(body) >= 3900)
        drain_until_idle(ws)
    caps = {c["capability"]: c for c in core_mod.get_core().selfmodel.capabilities()}
    assert caps["self_inspect"]["status"] == "VERIFIED" and caps["self_inspect"]["uses"] == 1


# ——— autonomy over the bridge (scripted brain, real tools) ———


def test_objective_cycle_over_ws_marks_done_only_with_tool_evidence(script, monkeypatch):
    from syrax import autonomy as auto_mod

    monkeypatch.setattr(auto_mod, "resource_pressure", lambda: None)
    script.queue = [
        call("desktop", {"action": "system_info"}, "Checking the machine."),
        reply("desktop works: system info returned."),
    ]
    with TestClient(server.app).websocket_connect("/ws", headers=ORIGIN) as ws:
        hello = boot(ws)
        assert hello["autonomy"]["enabled"] is False and hello["autonomy"]["objectives"]["OPEN"] == 0
        ws.send_json({"type": "objective_add", "goal": "Verify the desktop tool", "priority": 1, "check": {"kind": "tool_verified", "tool": "desktop"}})
        created, _ = recv_until(ws, "objective")
        assert created["event"] == "created" and created["source"] == "human"
        ws.send_json({"type": "objective_update", "id": created["objective_id"], "status": "DROPPED"})
        assert "needs id, status" in recv_until(ws, "notice")[0]["text"]  # a note is required
        ws.send_json({"type": "objective_update", "id": created["objective_id"], "status": "DROPPED", "note": "changed my mind"})
        upd, _ = recv_until(ws, "objective")
        assert upd["status"] == "DROPPED"
        ws.send_json({"type": "objective_update", "id": created["objective_id"], "status": "OPEN", "note": "reopen: evidence was fabricated"})
        upd, _ = recv_until(ws, "objective")
        assert upd["status"] == "OPEN"
        ws.send_json({"type": "cycle_now"})
        started, _ = recv_until(ws, "cycle")
        assert started["event"] == "started" and started["forced"] is True
        res, seen = recv_until(ws, "tool_result")
        assert res["name"] == "desktop" and res["ok"] and "CPU" in res["output"]
        done, seen = recv_until(ws, "objective")
        while done["event"] == "updated":
            done, seen = recv_until(ws, "objective")
        st, _ = recv_until(ws, "autonomy_status")
        assert st["last_cycle"]["outcome"] == "RAN" and st["last_cycle"]["verdict"] == "DONE"
        ws.send_json({"type": "objectives"})
        objs, _ = recv_until(ws, "objectives")
        j = get_journal()
        human = [o for o in objs["objectives"] if o["source"] == "human"][0]
        assert human["status"] == "DONE" and human["evidence"]["judged"]["used_after_objective"] is True
        assert human["evidence"]["contract"]["attribution"] == "own"  # changed 2026-10-10: closed on its own task's tool call
        task = j.task(human["last_task_id"])
        assert task["kind"] == "autonomous" and task["status"] == "SUCCESS"
        # the cycle derived verify-capability objectives for every untested tool before running
        derived = {o["key"]: o for o in objs["objectives"] if o["source"] == "selfmodel"}
        assert "verify-capability:python_execute" in derived
        assert "verify-capability:desktop" not in derived  # changed 2026-10-10: the human's tool_verified objective is the one live objective for desktop
        caps = {c["capability"]: c for c in core_mod.get_core().selfmodel.capabilities()}
        assert caps["desktop"]["status"] == "VERIFIED"
    # autonomous work never lands in the conversation history
    from syrax.memory import get_memory
    assert all("AUTONOMOUS" not in r["user"] for r in get_memory().recent(50))


def test_autonomy_toggle_persists_and_cycle_refuses_while_busy(script):
    script.queue = [call("slow", {}, cid="call_slow")]
    with TestClient(server.app).websocket_connect("/ws", headers=ORIGIN) as ws:
        boot(ws)
        ws.send_json({"type": "autonomy", "enabled": True})
        st, _ = recv_until(ws, "autonomy_status")
        assert st["enabled"] is True
        ws.send_json({"type": "task", "text": "wait"})
        recv_until(ws, "tool_start")
        ws.send_json({"type": "cycle_now"})
        n, _ = recv_until(ws, "notice")
        assert "Already executing" in n["text"]
        ws.send_json({"type": "autonomy", "enabled": False})
        st, _ = recv_until(ws, "autonomy_status")
        assert st["enabled"] is False and st["running_loop"] is False
        ws.send_json({"type": "stop"})
        drain_until_idle(ws)
    assert get_journal().get_meta("autonomy_enabled") == "0"
    kinds = [e["type"] for e in get_journal().recent_events()]
    assert kinds.count("autonomy.toggled") == 2


# ——— observer: task_detail (WHY) and replay (TODAY) ———


def test_task_detail_and_replay_over_ws(script):
    script.queue = [
        call("python_execute", {"code": "print(1)"}, "one"),
        call("terminate", {"status": "success"}, "Done."),
    ]
    with TestClient(server.app).websocket_connect("/ws", headers=ORIGIN) as ws:
        boot(ws)
        ws.send_json({"type": "task", "text": "why test"})
        drain_until_idle(ws)
        tid = get_journal().tasks()[0]["task_id"]
        ws.send_json({"type": "task_detail", "task_id": tid})
        d, _ = recv_until(ws, "task_detail")
        assert d["task"]["goal"] == "why test" and d["task"]["status"] == "SUCCESS"
        assert [e["type"] for e in d["events"]][:3] == ["task.started", "think", "tool.started"]
        assert d["checkpoints"] and d["objective"] is None
        ws.send_json({"type": "task_detail", "task_id": "nope"})
        n, _ = recv_until(ws, "notice")
        assert "Unknown task" in n["text"]
        ws.send_json({"type": "replay"})
        r, _ = recv_until(ws, "replay")
        kinds = [e["type"] for e in r["events"]]
        assert "task.started" in kinds and "task.completed" in kinds and r["since"] < r["events"][0]["ts"]
        ws.send_json({"type": "replay", "since": "garbage"})
        r2, _ = recv_until(ws, "replay")
        assert len(r2["events"]) == len(r["events"])


# ——— research over the bridge (engines faked, journal real) ———


def test_agent_researches_and_knowledge_is_queryable(script, monkeypatch):
    from syrax import research as research_mod
    from syrax.research import Source

    page = "SQLite with synchronous=FULL in WAL mode syncs the WAL after each commit so transactions survive power loss. " * 4
    monkeypatch.setattr(research_mod, "ENGINES", [lambda q, n: [Source(url="http://a.test/wal", title="WAL", snippet="sqlite wal")]])

    async def fetch(url):
        return page

    script.queue = [
        call("research", {"question": "does sqlite synchronous FULL make WAL commits durable", "max_sources": 1}, "Checking sources."),
        call("learn", {"claim": "synchronous=FULL syncs the WAL on each commit", "sources": [1]}, "Storing the conclusion."),
        reply("Yes. FULL syncs the WAL on every commit. [1]"),
    ]
    with TestClient(server.app).websocket_connect("/ws", headers=ORIGIN) as ws:
        hello = boot(ws)
        assert {"research", "know", "learn"} <= set(hello["tools"])
        core_mod.get_core().researcher.fetch = fetch
        ws.send_json({"type": "task", "text": "is FULL durable?"})
        r1, seen = recv_until(ws, "tool_result")
        assert r1["name"] == "research" and r1["ok"] and "knowledge_id=1" in r1["output"]
        assert any(e["type"] == "research" and e["event"] == "completed" and e["stored"] == 1 for e in seen)
        r2, _ = recv_until(ws, "tool_result")
        assert r2["name"] == "learn" and r2["ok"] and "confidence 0.40" in r2["output"]
        drain_until_idle(ws)
        ws.send_json({"type": "knowledge", "query": "sqlite wal commit"})
        kl, _ = recv_until(ws, "knowledge_list")
        kinds = sorted(k["kind"] for k in kl["knowledge"])
        assert kinds == ["conclusion", "web"]
        tid = get_journal().tasks()[0]["task_id"]
        assert all(k["task_id"] == tid for k in kl["knowledge"])
        ws.send_json({"type": "knowledge"})
        recent, _ = recv_until(ws, "knowledge_list")
        assert len(recent["knowledge"]) == 2
        ws.send_json({"type": "self_model"})
        sm, _ = recv_until(ws, "self_model")
        assert sm["knowledge_count"] == 2


# ——— skill factory over the bridge: build a tool, use it in the same task ———


SKILL_CODE = '''
from app.tool.base import BaseTool, ToolResult


class Skill(BaseTool):
    name: str = "shout"
    description: str = "Upper-case a text."
    parameters: dict = {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}

    async def execute(self, text: str) -> ToolResult:
        return ToolResult(output=text.upper())
'''
SKILL_TEST = '''
import asyncio
from skills.shout.skill import Skill


def test_shout():
    assert asyncio.run(Skill().execute(text="hi")).output == "HI"
'''


def test_agent_builds_a_skill_and_uses_it_in_the_same_task(script, monkeypatch):
    script.queue = [
        call("skill_create", {"name": "shout", "purpose": "upper-case text", "code": SKILL_CODE, "test_code": SKILL_TEST}, "Building a tool."),
        call("shout", {"text": "syrax"}, "Using it."),
        reply("SYRAX. The tool works."),
    ]
    with TestClient(server.app).websocket_connect("/ws", headers=ORIGIN) as ws:
        hello = boot(ws)
        assert {"skill_create", "skill_list", "skill_test"} <= set(hello["tools"]) and "shout" not in hello["tools"]
        ws.send_json({"type": "task", "text": "make a shouting tool and shout my name"})
        r1, seen = recv_until(ws, "tool_result")
        assert r1["name"] == "skill_create" and r1["ok"] and "VERIFIED" in r1["output"]
        assert any(e["type"] == "skill" and e["event"] == "verified" and e["skill"] == "shout" for e in seen)
        r2, _ = recv_until(ws, "tool_result")
        assert r2["name"] == "shout" and r2["ok"] and "SYRAX" in r2["output"]
        drain_until_idle(ws)
        ws.send_json({"type": "skills"})
        sk, _ = recv_until(ws, "skills")
        assert sk["skills"][0]["name"] == "shout" and sk["skills"][0]["registered"] is True
        ws.send_json({"type": "self_model", "section": "structure"})
        sm, _ = recv_until(ws, "self_model")
        assert sm["structure"]["skills"][0]["status"] == "VERIFIED"
    # a new core (restart) re-registers the verified skill from the registry
    monkeypatch.setattr(core_mod, "_core", None)
    with TestClient(server.app).websocket_connect("/ws", headers=ORIGIN) as ws:
        hello = boot(ws)
        assert "shout" in hello["tools"]


# ——— autonomous development over the bridge: edit → release → gate → commit / rollback ———


def _tmp_repo(tmp_path):
    import subprocess

    root = tmp_path / "repo"
    (root / "backend" / "syrax").mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    (root / "backend" / "syrax" / "mod.py").write_text("VALUE = 1\n")
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "add", "-A"], cwd=root, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "init"], cwd=root, check=True)
    return root


def test_agent_edits_its_code_and_release_commits_only_on_green(script, tmp_path, monkeypatch):
    import subprocess
    import sys
    from syrax.verify import Gate

    root = _tmp_repo(tmp_path)
    target = root / "backend" / "syrax" / "mod.py"
    gates = {"list": [Gate("tests", [sys.executable, "-c", "import sys; print('boom'); sys.exit(1)"])]}
    script.queue = [
        call("str_replace_editor", {"command": "str_replace", "path": str(target), "old_str": "VALUE = 1", "new_str": "VALUE = 2"}, "Editing."),
        call("release", {"summary": "set VALUE to 2", "why": "the objective asks for it", "risk": "mod users", "tests": "existing suite"}, "Releasing."),
        call("str_replace_editor", {"command": "str_replace", "path": str(target), "old_str": "VALUE = 1", "new_str": "VALUE = 3"}, "Trying differently."),
        call("release", {"summary": "set VALUE to 3", "why": "the objective asks for it", "risk": "mod users", "tests": "existing suite"}, "Releasing again."),
        reply("Second attempt committed."),
    ]
    with TestClient(server.app).websocket_connect("/ws", headers=ORIGIN) as ws:
        hello = boot(ws)
        assert "release" in hello["tools"]
        core = core_mod.get_core()
        core.devloop.root = root
        core.devloop.snapshot_dir = tmp_path / "rb"
        core.devloop.gates = lambda: gates["list"]
        monkeypatch.setattr(core_mod, "REPO_ROOT", root)  # code.changed detection uses the repo root
        ws.send_json({"type": "task", "text": "bump VALUE and release"})
        r1, seen = recv_until(ws, "tool_result")
        assert r1["name"] == "str_replace_editor" and r1["ok"]
        r2, seen = recv_until(ws, "tool_result")
        assert r2["name"] == "release" and r2["ok"] and "ROLLED_BACK" in r2["output"] and "boom" in r2["output"]
        assert any(e["type"] == "rollback" and e["event"] == "created" for e in seen)
        assert target.read_text() == "VALUE = 1\n"  # rolled back for real
        gates["list"] = [Gate("tests", [sys.executable, "-c", "pass"])]  # the "different approach" passes
        r3, _ = recv_until(ws, "tool_result")
        r4, seen = recv_until(ws, "tool_result")
        assert r4["name"] == "release" and "COMMITTED" in r4["output"]
        assert any(e["type"] == "commit" and e["event"] == "created" for e in seen)
        drain_until_idle(ws)
    head_msg = subprocess.run(["git", "log", "-1", "--format=%s"], cwd=root, capture_output=True, text=True).stdout.strip()
    assert head_msg == "syrax: set VALUE to 3" and target.read_text() == "VALUE = 3\n"
    tid = get_journal().tasks()[0]["task_id"]
    kinds = [e["type"] for e in get_journal().events(tid)]
    assert kinds.count("code.changed") >= 3  # two editor edits + release inspections
    assert kinds.count("rollback.created") == 1 and kinds.count("commit.created") == 1
    assert [v["status"] for v in get_journal().verifications(limit=5)] == ["GREEN", "BLOCKED"]


# ——— presentation over the bridge: the stage follows real events, reconnect gets the plan ———


def test_presentation_events_follow_the_task_and_reconnect_gets_the_plan(script):
    script.queue = [
        call("python_execute", {"code": "print(6*7)"}, "Computing."),
        call("present", {"kind": "table", "title": "Result", "rows": [["expr", "value"], ["6*7", 42]], "ttl_s": 600}, "Showing a table."),
        reply("Forty-two."),
    ]
    with TestClient(server.app) as client:
        with client.websocket_connect("/ws", headers=ORIGIN) as ws:
            hello = boot(ws)
            assert hello["presentation"] == {"elements": [], "minimal": True}
            ws.send_json({"type": "task", "text": "6*7 and show me"})
            seen = drain_until_idle(ws)
        created = [e for e in seen if e["type"] == "presentation" and e["event"] == "created"]
        kinds = [e["kind"] for e in created]
        assert kinds[:3] == ["status", "code", "terminal"] and "table" in kinds and "card" in kinds
        table = [e for e in created if e["kind"] == "table"][0]
        assert table["source"] == "model" and table["data"]["rows"][1] == ["6*7", "42"]
        dismissed = [e for e in seen if e["type"] == "presentation" and e["event"] == "dismissed"]
        assert any(d["reason"] == "dismissed by task.completed" for d in dismissed)  # status gone at task end
        with client.websocket_connect("/ws", headers=ORIGIN) as ws2:
            hello2 = boot(ws2)
            live = {e["kind"] for e in hello2["presentation"]["elements"]}
            assert "table" in live and "card" in live and "status" not in live and "terminal" not in live
            ws2.send_json({"type": "presentation"})
            plan, _ = recv_until(ws2, "presentation_plan")
            assert plan["minimal"] is False and {e["kind"] for e in plan["elements"]} == live
        tid = get_journal().tasks()[0]["task_id"]
        assert "presentation.created" not in [e["type"] for e in get_journal().events(tid)]
        shown = [e for e in get_journal().recent_events(500) if e["type"] == "presentation.created"]
        assert len(shown) == len(created) and all(e["payload"]["task_id"] == tid for e in shown)


# ——— experiments and benchmarks over the bridge ———


def test_agent_runs_an_experiment_and_benchmarks_are_queryable(script):
    script.queue = [
        call("experiment", {"hypothesis": "a short loop is faster than a long one", "metric": "ms", "repeats": 2,
                            # a sleep, not a CPU loop: under load (a live quality run beside the gate, 2026-10-14) the
                            # 20M-sum baseline measured faster than the trivial candidate and the test failed
                            "baseline": {"tool": "python_execute", "args": {"code": "import time; time.sleep(1.5)"}},
                            "candidate": {"tool": "python_execute", "args": {"code": "sum(range(10))"}}}, "Measuring."),
        reply("Measured. The short loop wins."),
    ]
    with TestClient(server.app).websocket_connect("/ws", headers=ORIGIN) as ws:
        hello = boot(ws)
        assert "experiment" in hello["tools"]
        ws.send_json({"type": "task", "text": "which is faster?"})
        res, seen = recv_until(ws, "tool_result")
        assert res["name"] == "experiment" and res["ok"] and "EXPERIMENT #1" in res["output"]
        assert any(e["type"] == "experiment" and e["event"] == "completed" for e in seen)
        drain_until_idle(ws)
        ws.send_json({"type": "experiments"})
        ex, _ = recv_until(ws, "experiments")
        row = ex["experiments"][0]
        assert row["verdict"] in ("CANDIDATE_BETTER", "NO_DIFFERENCE") and row["baseline"]["successes"] == 2
        get_journal().add_benchmark_sync({"recovery_ms": 5.0}, "BASELINE", {})
        ws.send_json({"type": "benchmarks"})
        b, _ = recv_until(ws, "benchmarks")
        assert b["benchmarks"][0]["status"] == "BASELINE"
        ws.send_json({"type": "self_model", "section": "performance"})
        sm, _ = recv_until(ws, "self_model")
        assert sm["performance"]["experiments"]["count"] == 1 and sm["performance"]["last_benchmark"]["status"] == "BASELINE"


# ——— task-quality benchmark through the real core with a scripted brain ———


def test_quality_suite_judges_outcomes_and_detects_regression(script, tmp_path):
    import asyncio as _a
    from syrax.quality import _cases

    with TestClient(server.app).websocket_connect("/ws", headers=ORIGIN) as ws:
        boot(ws)  # creates the core and its agent
    core = core_mod.get_core()
    core.quality.ws = tmp_path / "ws"
    subset = [c for c in _cases(tmp_path / "ws") if c["id"] in ("arith", "python", "restraint")]  # runs in this order
    # run 1: arith right, python computed without the tool, restraint right → 2/3
    script.queue = [reply("391"), reply("6765"), reply("ready")]
    row = _a.run(core.quality.run(cases=subset))
    assert row["status"] == "BASELINE" and row["pass_rate"] == 66.7
    by = {r["id"]: r for r in row["results"]}
    assert by["arith"]["ok"] and by["restraint"]["ok"] and not by["python"]["ok"]
    assert by["python"]["checks"][0]["check"] == "tool python_execute used" and not by["python"]["checks"][0]["ok"]
    assert all(get_journal().task(r["task_id"])["kind"] == "eval" for r in row["results"])
    # run 2: everything wrong → REGRESSION, an objective is derived, and it closes on a good run 3
    script.queue = [reply("390"), reply("wrong"), call("python_execute", {"code": "print('ready')"}, "hmm"), reply("ready")]
    row2 = _a.run(core.quality.run(cases=subset))
    assert row2["status"] == "REGRESSION" and row2["pass_rate"] == 0.0 and row2["compared_to"] == row["id"] and row2["delta"] == -66.7
    from syrax.autonomy import derive_objectives, judge

    derive_objectives(get_journal(), core.selfmodel)
    o = [x for x in get_journal().objectives() if x["key"] == f"quality-regression:{row2['id']}"][0]
    assert o["check_spec"] == {"kind": "quality_recovered"} and "python" in o["goal"]
    assert judge(get_journal(), o, None)[0] == "RETRY"
    assert any(w["kind"] == "quality" for w in core.selfmodel.weaknesses())
    script.queue = [reply("391"), call("python_execute", {"code": "print(6765)"}, "computing"), reply("6765"), reply("ready")]
    row3 = _a.run(core.quality.run(cases=subset))
    assert row3["status"] == "PASS" and row3["pass_rate"] == 100.0
    assert judge(get_journal(), o, None)[0] == "DONE"
    assert get_journal().recent_events()[-1]["type"] == "quality.completed"
    assert core.selfmodel.performance()["last_quality"]["pass_rate"] == 100.0


def test_core_jobs_outlive_the_session_that_started_them():
    """A quality run started from a tab that then closes must finish (it was
    silently cancelled before: session close cancelled every spawned job)."""
    import asyncio as _a
    import types

    async def scenario():
        s = server.Session.__new__(server.Session)
        s.aux, s.closed = set(), False
        s.authenticated = "token"  # audit 2026-12-24: a session acts only when authenticated (server.Session.handle)
        s.core = types.SimpleNamespace(unsubscribe=lambda fn: None)
        gate, done = _a.Event(), []

        async def job(tag):
            await gate.wait()
            done.append(tag)

        s.spawn(job("core"), detached=True)
        s.spawn(job("session"))
        await s.close()
        gate.set()
        for _ in range(5):
            await _a.sleep(0)
        return done

    assert _a.run(scenario()) == ["core"]


def test_repeated_identical_calls_are_not_rerun_and_promises_get_the_answer(script, tmp_path):
    """Live (quality run 15): self_inspect(summary) six times in a row, then a
    final that only promised the answer."""
    import asyncio as _a
    from syrax.quality import _cases

    with TestClient(server.app).websocket_connect("/ws", headers=ORIGIN) as ws:
        boot(ws)
    core = core_mod.get_core()
    core.quality.ws = tmp_path / "ws"
    subset = [c for c in _cases(tmp_path / "ws") if c["id"] == "python"]
    same = {"code": "print(6765)"}
    script.queue = [call("python_execute", same, cid="a"), call("python_execute", same, cid="b"),
                    reply("SYRAX: The request is fully satisfied. I will now present the answer."), reply("6765")]
    row = _a.run(core.quality.run(cases=subset))
    assert row["results"][0]["final"] == "6765" and row["pass_rate"] == 100.0
    tool_msgs = [m for m in script.seen[-1] if getattr(m, "role", None) == "tool"]
    assert any("Not run again" in (m.content or "") for m in tool_msgs)


def test_silent_terminate_gets_a_real_final_answer(script, tmp_path):
    """Live: gemini-3.5-flash-lite ran python, then terminated with no text, and
    five quality cases ended in "Done." SYRAX now asks once, without tools."""
    import asyncio as _a
    from syrax.quality import _cases

    with TestClient(server.app).websocket_connect("/ws", headers=ORIGIN) as ws:
        boot(ws)
    core = core_mod.get_core()
    core.quality.ws = tmp_path / "ws"
    subset = [c for c in _cases(tmp_path / "ws") if c["id"] == "python"]
    script.queue = [call("python_execute", {"code": "print(6765)"}), call("terminate", {"status": "success"}), reply("6765")]
    row = _a.run(core.quality.run(cases=subset))
    assert row["pass_rate"] == 100.0 and row["results"][0]["final"] == "6765"
    assert "no answer" in script.seen[-1][-1].content  # the wrap-up asked for the answer


def test_dismiss_cancels_an_interrupted_task_and_its_uncertain_objective(script):
    j = get_journal()
    t = j.start_task_sync("killed mid-operation", kind="autonomous")
    j.record_sync("task.interrupted", {"error": "restart", "recovery": {"state": "UNCERTAIN"}}, task_id=t)
    o = j.add_objective_sync("decide about it", source="selfmodel", check={"kind": "human"}, key=f"uncertain-task:{t}", status="BLOCKED")
    with TestClient(server.app).websocket_connect("/ws", headers=ORIGIN) as ws:
        boot(ws)
        ws.send_json({"type": "dismiss", "task_id": t})
        assert "needs the task_id" in recv_until(ws, "notice")[0]["text"]
        ws.send_json({"type": "dismiss", "task_id": t, "note": "it was a restart, nothing to resume"})
        upd, _ = recv_until(ws, "objective")
        assert upd["status"] == "DROPPED"
    assert j.task(t)["status"] == "CANCELLED" and "dismissed by human" in j.task(t)["error"]
    assert [x for x in j.objectives(limit=200) if x["id"] == o["id"]][0]["status"] == "DROPPED"


# ——— brain-preferred quality runs and journal-backed history ———


def test_quality_run_with_brain_and_history_from_journal(script, tmp_path):
    import asyncio as _a
    import pytest as _pt
    from syrax.journal import JournalError
    from syrax.memory import get_memory
    from syrax.quality import _cases

    with TestClient(server.app).websocket_connect("/ws", headers=ORIGIN) as ws:
        boot(ws)
    core = core_mod.get_core()
    core.quality.ws = tmp_path / "ws"
    subset = [c for c in _cases(tmp_path / "ws") if c["id"] in ("arith", "restraint")]
    router = core.agent.llm
    with _pt.raises(JournalError, match="not an enabled"):
        _a.run(core.quality.run(cases=subset, brain="gemini"))  # no key → not enabled
    script.queue = [reply("391"), reply("ready"), reply("wrong"), reply("ready")]
    ra = _a.run(core.quality.run(cases=subset, brain="pollinations"))
    rb = _a.run(core.quality.run(cases=subset, brain="ollama"))
    # the scripted brain never emits brain.answered, so no provider "answered": the run says so instead of claiming the requested brain
    assert ra["brain"].startswith("none (requested pollinations") and rb["brain"].startswith("none (requested ollama") and router.preferred is None
    assert ra["pass_rate"] == 100.0 and rb["pass_rate"] == 50.0
    # eval tasks never reach the conversation history; a real conversation does, from the journal
    assert all("17*23" not in r["user"] for r in get_memory().recent(50))
    script.queue = [reply("Teal.")]
    with TestClient(server.app).websocket_connect("/ws", headers=ORIGIN) as ws:
        boot(ws)
        ws.send_json({"type": "task", "text": "my colour?"})
        drain_until_idle(ws)
    last = get_memory().recent(1)[0]
    assert last["user"] == "my colour?" and last["reply"] == "Teal."



# ——— an autonomous task that edits the repo but never releases is rolled back; human work is not ———


def test_autonomous_task_without_release_leaves_no_edits_behind(script, tmp_path, monkeypatch):
    import asyncio as _a

    root = _tmp_repo(tmp_path)
    target = root / "backend" / "syrax" / "mod.py"
    human = root / "backend" / "syrax" / "human.py"
    with TestClient(server.app).websocket_connect("/ws", headers=ORIGIN) as ws:
        boot(ws)
    core = core_mod.get_core()
    core.devloop.root = root
    core.devloop.snapshot_dir = tmp_path / "rb"
    monkeypatch.setattr(core_mod, "REPO_ROOT", root)
    human.write_text("work = 'in progress'\n")  # a human's uncommitted file, present before the task
    script.queue = [call("str_replace_editor", {"command": "str_replace", "path": str(target), "old_str": "VALUE = 1", "new_str": "VALUE = ("}, "Editing."), reply("I give up.")]

    async def run_task(goal, kind):  # submit and wait in ONE loop: the task lives in it
        tid = await core.submit(goal, said=goal, session_id=None, kind=kind)
        await core.wait()
        return tid

    tid = _a.run(run_task("improve mod", "autonomous"))
    assert target.read_text() == "VALUE = 1\n" and human.exists()
    events = [e for e in get_journal().events(tid) if e["type"] == "rollback.created"]
    assert len(events) == 1 and "without a committed release" in events[0]["payload"]["reason"]
    assert events[0]["payload"]["restored"] == ["backend/syrax/mod.py"] and events[0]["payload"]["removed"] == []
    assert list((tmp_path / "rb").glob("*.patch"))
    script.queue = [call("str_replace_editor", {"command": "str_replace", "path": str(target), "old_str": "VALUE = 1", "new_str": "VALUE = 5"}, "Editing."), reply("Changed.")]
    tid2 = _a.run(run_task("set VALUE to 5", "conversation"))
    assert target.read_text() == "VALUE = 5\n"  # a human conversation's edits stay
    assert not [e for e in get_journal().events(tid2) if e["type"] == "rollback.created"]
