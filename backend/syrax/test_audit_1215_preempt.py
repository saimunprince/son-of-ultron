"""Audit 2026-12-15 (R11): a human request does not wait behind SYRAX's own work. An autonomous attempt is set aside
(cancelled with core.PREEMPT_REASON) when a human request queues behind it; a human's own task and a quality case are
never set aside; the cycle does not count the attempt."""

import asyncio

from syrax import autonomy
from syrax.test_bridge import (  # noqa: F401
    ORIGIN, TestClient, boot, call, core_mod, reply, script, server,
)


def _run(script, first_kind, expect_set_aside=False):
    # a tool own work may use (the bridge's `slow` tool is refused in autonomous work) that runs long enough
    busy = call("python_execute", {"code": "import time; time.sleep(20); print('slept')"}, cid="call_busy")
    script.queue = [busy, reply("The human's answer.")]
    with TestClient(server.app).websocket_connect("/ws", headers=ORIGIN) as ws:
        boot(ws)
    core = core_mod.get_core()

    async def go():
        first = await core.submit("work", said="work" if first_kind == "conversation" else None, session_id=None, kind=first_kind)
        assert first
        for _ in range(200):  # the slow tool is running
            if len(script.queue) < 2:
                break
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.3)  # the tool call has started
        human = await core.submit("my question", said="my question", session_id=None, kind="conversation", queue=True)
        assert human
        status = None
        for _ in range(100 if expect_set_aside else 15):  # a loaded machine (the gate) needs more than a moment
            await asyncio.sleep(0.05)
            status = (core.journal.task(first) or {}).get("status")
            if status == "CANCELLED":
                break
        if status not in ("CANCELLED",):
            await core.cancel("test over")
        for _ in range(300):
            await asyncio.sleep(0.02)
            if not core.busy and (core.journal.task(human) or {}).get("status") not in ("PENDING", "IN_PROGRESS"):
                break
        return first, human, status

    first, human, status = asyncio.run(go())
    return core, first, human, status


def test_own_work_is_set_aside_for_a_human_request(script):
    core, first, human, status = _run(script, "autonomous", expect_set_aside=True)
    assert status == "CANCELLED"
    row = core.journal.task(first)
    assert row["error"] == core_mod.PREEMPT_REASON
    assert autonomy.preempted(core.journal, first) is True
    assert core_mod.cancel_class(row["error"]) == "preempted"
    assert core.journal.task(human)["status"] == "SUCCESS"


def test_a_humans_own_task_is_not_set_aside(script):
    core, first, human, status = _run(script, "conversation")
    assert status == "IN_PROGRESS"
    assert autonomy.preempted(core.journal, first) is False


def test_the_switch_keeps_the_old_waiting(script, monkeypatch):
    monkeypatch.setenv("SYRAX_PREEMPT", "0")
    core, first, human, status = _run(script, "autonomous")
    assert autonomy.preempted(core.journal, first) is False
