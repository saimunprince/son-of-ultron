"""Audit 2026-12-24, the wiring in the core: a planned escalation (escalation.py) starts ONE second attempt after
the task ended, journaled on the second task; the privacy reading (privacy.needs_local) reaches the routing."""

import asyncio

from syrax import core as core_mod
from syrax import escalation, privacy
from syrax.journal import get_journal
from syrax.test_bridge import call, reply, script  # noqa: F401
from syrax.test_queue_stall import make  # noqa: F401


def run(text):
    core = core_mod.get_core()
    seen = []

    async def watch(e):
        seen.append(e)

    core.observers.append(watch)

    async def go():
        tid = await core.submit(text, said=text, session_id=None, kind="conversation")
        for _ in range(4):  # the first task, then whatever it started
            await core.wait()
            await asyncio.sleep(0)
        return tid

    try:
        tid = asyncio.run(go())
    finally:
        core.observers.remove(watch)
    return tid, [str(e.get("text") or "") for e in seen if e.get("type") == "notice"]


def conversations():
    return [t for t in get_journal().tasks(50) if t.get("kind") == "conversation"]


def test_a_planned_escalation_starts_one_second_attempt_and_names_the_first(script, monkeypatch):
    monkeypatch.setenv("SYRAX_ESCALATION", "1")
    asked = []

    def plan(journal, task_id, router=None, request=None):
        asked.append(task_id)
        if len(asked) > 1:
            return None  # the second attempt is never escalated again
        return {"to": "gemini", "from": "pollinations", "why": "the answer was rated low", "trigger": "low",
                "first_task_id": task_id, "note": "Answer again and verify: what is 2+2?",
                "event": {"from": "pollinations", "to": "gemini", "why": "the answer was rated low", "first_task_id": task_id}}

    monkeypatch.setattr(escalation, "plan", plan)
    before = len(conversations())
    script.queue = [reply("maybe 5"), reply("4")]
    first, notices = run("what is 2+2?")
    assert len(conversations()) == before + 2 and len(asked) == 2
    second = next(t["task_id"] for t in conversations() if t["task_id"] != first)
    events = get_journal().events(second, 200)
    (escalated,) = [e["payload"] for e in events if e["type"] == "task.escalated"]
    assert escalated["first_task_id"] == first and escalated["to"] == "gemini"
    assert [e["payload"]["text"] for e in events if e["type"] == "final"] == ["4"]
    assert any(n.startswith("Not sure of that answer") for n in notices)
    assert not [e for e in get_journal().events(first, 200) if e["type"] == "task.escalated"]
    assert core_mod.get_core()._escalation is None


def test_with_the_switch_off_nothing_is_planned(script, monkeypatch):
    monkeypatch.setenv("SYRAX_ESCALATION", "0")
    monkeypatch.setattr(escalation, "plan", lambda *a, **k: (_ for _ in ()).throw(AssertionError("planned")))
    before = len(conversations())
    script.queue = [reply("4")]
    run("what is 2+2?")
    assert len(conversations()) == before + 1


def test_a_waiting_human_request_outranks_the_second_attempt(script, monkeypatch):
    monkeypatch.setenv("SYRAX_ESCALATION", "1")
    core = core_mod.get_core()
    monkeypatch.setattr(escalation, "plan", lambda journal, task_id, router=None, request=None: {
        "to": "gemini", "from": "x", "why": "low", "trigger": "low", "first_task_id": task_id, "note": "again",
        "event": {"from": "x", "to": "gemini", "why": "low", "first_task_id": task_id}})
    monkeypatch.setattr(core, "_pending", lambda: [{"task_id": "someone-waits"}])
    started = []

    async def go():
        core._escalation = {"note": "again", "said": "q", "to": "gemini", "event": {}, "session_id": None}
        orig = core.submit

        async def submit(*a, **k):
            started.append(a)
            return await orig(*a, **k)

        monkeypatch.setattr(core, "submit", submit)
        await core._start_escalation()

    asyncio.run(go())
    assert started == [] and core._escalation is None


def test_the_privacy_reading_reaches_the_routing(script, monkeypatch):
    core = core_mod.get_core()
    seen = []
    orig = core._route

    async def route(*a, **k):
        seen.append(k.get("local_only"))
        return await orig(*a, **k)

    monkeypatch.setattr(core, "_route", route)
    monkeypatch.setattr(privacy, "needs_local", lambda text, store=None: "live" in text)
    script.queue = [reply("a"), reply("b")]
    run("where do I live?")
    run("what is 2+2?")
    assert seen == [True, False]
