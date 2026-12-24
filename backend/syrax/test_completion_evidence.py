"""Completion on evidence (audit 2026-12-24, item 6): an objective cannot close on SUCCESS alone, a plan step's
`tool_ok` is not met by a failed or a refused call, and a repeat that the loop guard answered without running the
tool is no call at all: for a plan step, for the contract, and for the certainty of an answer."""

import asyncio

from syrax import agent as agent_mod, certainty, claims, contracts, core as core_mod, plan
from syrax.autonomy import judge
from syrax.journal import Journal, get_journal
from syrax.test_bridge import call, reply, script  # noqa: F401
from syrax.test_contracts import finish, own_task

REPEAT = agent_mod.REPEATED_CALL.format(name="research", step=1)


def result(j, t, name, kind, cid, **payload):
    j.record_sync("tool.started", {"id": cid, "name": name, "args": {}}, task_id=t)
    j.record_sync(kind, {"id": cid, "name": name, **payload}, task_id=t)


def test_the_consoles_own_answers_are_told_from_a_tools_result():
    for text in (REPEAT, agent_mod.LOOPING_CALL.format(name="x", n=3), agent_mod.LOOP_STOPPED.format(name="x", n=4),
                 agent_mod.BUDGET_STOPPED.format(n=120)):
        assert claims.not_run(text) and claims.not_run({"output": text}) and agent_mod._succeeded(text), text
    assert claims.not_run({"not_run": True, "output": ""})
    for text in ("3 results", "Error: refused: no", "", None, "Stopped by the human"):
        assert not claims.not_run(text) and not claims.not_run({"output": text})


def test_an_objective_never_closes_on_success_alone(tmp_path):
    j = Journal(tmp_path / "j.db")
    o = j.add_objective_sync("report the machine")  # no check: task_success
    t = own_task(j, o)
    finish(j, t, "All done.")
    verdict, c = contracts.assess(j, o, j.task(t), "DONE", {"task_status": "SUCCESS"})
    assert verdict == "RETRY" and c["verdict"] == "RETRY" and not c["machine_verifiable"]


def test_a_tool_ok_step_is_not_met_by_a_failed_a_refused_or_a_never_run_call(tmp_path):
    j = Journal(tmp_path / "j.db")
    o = {"id": 1, "evidence": {"plan": ["look it up twice"], "plan_checks": [{"kind": "tool_ok", "tools": ["research"], "min": 2}]}}
    t = j.start_task_sync("work", kind="autonomous")
    result(j, t, "research", "tool.failed", "c1", ok=False, output="Error: HTTP 500")
    result(j, t, "research", "tool.failed", "c2", ok=False, refused=True, output="Error: refused: not allowed")
    assert plan.status(j, o, [t])[0]["evidence"] == {"ok_calls": 0, "min": 2}
    result(j, t, "research", "tool.completed", "c3", ok=True, output="3 results")
    result(j, t, "research", "tool.completed", "c4", ok=True, not_run=True, output=REPEAT)  # as the agent journals it now
    result(j, t, "research", "tool.completed", "c5", ok=True, output=REPEAT)  # as an older journal holds it: read by its words
    step = plan.status(j, o, [t])[0]
    assert step["done"] is False and step["evidence"] == {"ok_calls": 1, "min": 2}  # one real call, whatever was repeated
    result(j, t, "research", "tool.completed", "c6", ok=True, output="5 results")
    assert plan.status(j, o, [t])[0]["done"] is True


def test_a_tool_verified_objective_does_not_close_on_a_repeat_of_a_failed_call(tmp_path):
    j = Journal(tmp_path / "j.db")
    o = j.add_objective_sync("verify research", check={"kind": "tool_verified", "tool": "research"})
    t = own_task(j, o)
    result(j, t, "research", "tool.failed", "c1", ok=False, output="Error: HTTP 500")
    result(j, t, "research", "tool.completed", "c2", ok=True, not_run=True, output=REPEAT)
    finish(j, t, "research works")
    verdict, ev = judge(j, o, j.task(t))  # the judge reads journal.tool_stats, which still counts the repeat as a use
    verdict, c = contracts.assess(j, o, j.task(t), verdict, ev)
    assert verdict == "RETRY" and c["evidence"] == []  # the contract finds no call of the tool that ran and succeeded
    t2 = own_task(j, o)  # the next attempt really calls it
    result(j, t2, "research", "tool.completed", "c3", ok=True, output="3 results")
    finish(j, t2, "research works")
    verdict, ev = judge(j, o, j.task(t2))
    verdict, c = contracts.assess(j, o, j.task(t2), verdict, ev)
    assert verdict == "DONE" and [e["task_id"] for e in c["evidence"]] == [t2]


def test_a_failed_call_repeated_without_running_is_not_redone_successfully(script):
    args = {"action": "no_such_action"}
    script.queue = [call("desktop", args, cid="a"), call("desktop", args, cid="b"), reply("It did not work.")]
    core = core_mod.get_core()

    async def go():
        tid = await core.submit("try the desktop", said="try the desktop", session_id=None, kind="conversation")
        await asyncio.wait_for(core.wait(), 60)
        return tid

    evs = get_journal().events(asyncio.run(go()), 200)
    results = [(e["type"], bool(e["payload"].get("not_run"))) for e in evs if e["type"] in ("tool.completed", "tool.failed")]
    assert results == [("tool.failed", False), ("tool.completed", True)]  # the repeat keeps its type and carries the mark
    assert [c["ok"] for c in certainty.calls(evs)] == [False]
    done = [e["payload"] for e in evs if e["type"] == "task.completed"][0]
    assert done["certainty"] == {"level": "low", "why": "1 failed call(s) were never redone successfully (desktop)"}
