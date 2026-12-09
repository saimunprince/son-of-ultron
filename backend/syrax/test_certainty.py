"""EVOLUTION_PLAN 23 and 67: each finished task says how sure its answer is, from what the task did."""

import asyncio

from syrax import certainty
from syrax.test_bridge import ORIGIN, TestClient, boot, call, core_mod, get_journal, reply, script, server  # noqa: F401


def ev(kind, name, cid, args=None, **extra):
    p = {"name": name, "id": cid, **extra}
    if args is not None:
        p["args"] = args
    return {"type": kind, "payload": p}


READ = ("str_replace_editor", {"command": "view", "path": "/tmp/a.txt"})
WRITE = ("str_replace_editor", {"command": "create", "path": "/tmp/a.txt", "file_text": "x"})


def calls(*specs):
    out = []
    for i, (name, args, ok) in enumerate(specs):
        out.append(ev("tool.started", name, i, args))
        out.append(ev("tool.completed" if ok else "tool.failed", name, i))
    return out


def test_no_tool_is_the_models_own_knowledge():
    assert certainty.assess([]) == {"level": "medium", "why": "from the model's own knowledge; no tool checked it"}
    assert certainty.assess(calls(("terminate", {}, True)))["level"] == "medium"


def test_readings_are_high_and_a_change_read_back_is_high():
    assert certainty.assess(calls((*READ, True)))["level"] == "high"
    c = certainty.assess(calls((*WRITE, True), (*READ, True)))
    assert c["level"] == "high" and "read back" in c["why"]


def test_a_change_not_read_back_is_medium():
    c = certainty.assess(calls((*READ, True), (*WRITE, True)))
    assert c["level"] == "medium" and "not read back" in c["why"]


def test_failures_partial_and_doubt_are_low():
    assert certainty.assess(calls((*READ, False)))["level"] == "low"
    assert certainty.assess(calls((*READ, False), (*READ, True)))["level"] == "high"  # redone: fine
    assert certainty.assess(calls((*READ, True)), status="PARTIAL")["level"] == "low"
    assert certainty.assess(calls((*READ, True)), unproven="send")["level"] == "low"
    refused = [ev("tool.started", "python_execute", 1, {"code": "x"}), ev("tool.failed", "python_execute", 1, refused=True)]
    assert certainty.assess(refused)["level"] == "medium"  # a refusal is no attempt


def test_the_core_journals_it_and_tells_the_human(script):
    script.queue = [call("desktop", {"action": "system_info"}), reply("Fine.")]
    with TestClient(server.app).websocket_connect("/ws", headers=ORIGIN) as ws:
        boot(ws)
    core = core_mod.get_core()
    seen = []

    async def watch(e):
        seen.append(e)

    core.observers.append(watch)

    async def go():
        tid = await core.submit("How is the machine?", said="How is the machine?", session_id=None, kind="conversation")
        await core.wait()
        return tid

    try:
        tid = asyncio.run(go())
    finally:
        core.observers.remove(watch)
    done = [e for e in get_journal().events(tid) if e["type"] == "task.completed"][-1]["payload"]
    assert done["certainty"]["level"] == "high"
    assert any(e.get("type") == "notice" and str(e.get("text", "")).startswith("Certainty: high") for e in seen)
