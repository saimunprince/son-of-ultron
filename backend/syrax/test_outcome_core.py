"""Outcome verification at the end of a task (2026-12-24): the core journals `task.verified`, names the verdict on
`task.completed`, and ends a task PARTIAL when a criterion the request's own words state is not met."""

import asyncio

import pytest

from syrax import certainty, outcome, understand
from syrax import core as core_mod
from syrax.journal import get_journal
from syrax.test_bridge import call, reply, script  # noqa: F401
from syrax.test_queue_stall import make


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("SYRAX_UNDERSTAND", "1")  # both are off for the rest of the suite (conftest)
    monkeypatch.setenv("SYRAX_OUTCOME", "1")


def run(text, hook=None):
    """One conversation task through the real core and agent, the brain scripted; its events and the notices."""
    core = core_mod.get_core()
    seen = []

    async def watch(e):
        seen.append(e)

    core.observers.append(watch)
    if hook is not None:
        core.after_verdict = hook

    async def go():
        tid = await core.submit(text, said=text, session_id=None, kind="conversation")
        await core.wait()
        return tid

    try:
        tid = asyncio.run(go())
    finally:
        core.observers.remove(watch)
    evs = get_journal().events(tid, 500)
    return evs, [str(e.get("text") or "") for e in seen if e.get("type") == "notice"]


def of(evs, kind):
    return [e["payload"] for e in evs if e["type"] == kind]


def test_a_named_tool_that_ran_is_verified_and_the_line_says_so(script, on):
    script.queue = [call("desktop", {"action": "system_info"}), reply("8 cores.")]
    text = "Using the desktop tool, report how many CPU cores this machine has"
    evs, notices = run(text)
    types = [e["type"] for e in evs]
    assert types.index("task.intent") < types.index("final") < types.index("task.verified") < types.index("task.completed")
    verified, done = of(evs, "task.verified")[0], of(evs, "task.completed")[0]
    assert set(verified) == {"verdict", "criteria", "steps", "claims", "recovery", "evidence_status"}
    assert verified["verdict"] == "verified" and done["verdict"] == "verified" and done["status"] == "SUCCESS" and "unmet" not in done
    (c,) = verified["criteria"]
    assert (c["id"], c["kind"], c["source"], c["result"]) == ("c1", "tool_used", "explicit", "met")
    started = next(e for e in evs if e["type"] == "tool.completed")
    assert c["evidence"] == {"events": [started["id"]], "tools": ["desktop"], "fact": "1 successful call(s)"}
    assert verified["steps"] == [{"n": 1, "result": "seen", "evidence": {"events": [started["id"]], "tools": ["desktop"]}}]
    assert done["certainty"] == {"level": "high", "why": "read from 1 successful tool reading(s)", "checks": "verified: the named tool ran"}
    assert "Certainty: high, read from 1 successful tool reading(s); verified: the named tool ran." in notices
    assert not any(n.startswith("Not fully done") for n in notices)
    assert "8 cores" not in str(verified)  # the answer is measured, never copied


def test_an_unmet_criterion_the_words_state_ends_the_task_partial_with_the_next_action(script, on):
    script.queue = [reply("It is a function. It calls itself. It stops at a base case.")]
    evs, notices = run("explain recursion in one sentence")
    verified, done = of(evs, "task.verified")[0], of(evs, "task.completed")[0]
    assert verified["verdict"] == "unmet" and verified["criteria"][0]["result"] == "unmet"
    assert verified["recovery"] == [{"criterion": "c1", "action": "the count is 3 sentence(s), asked for at most 1: shorten the answer"}]
    assert (done["status"], done["reason"], done["unmet"], done["verdict"]) == ("PARTIAL", "criterion_unmet", ["c1"], "unmet")
    assert done["certainty"]["level"] == "low" and done["certainty"]["checks"] == "not met: the answer's length"
    assert get_journal().task(evs[0]["task_id"])["status"] == "PARTIAL"
    assert ("Not fully done: the answer has 3 sentence(s), asked for at most 1. "
            "Next: the count is 3 sentence(s), asked for at most 1: shorten the answer.") in notices
    assert len([n for n in notices if n.startswith("Not fully done")]) == 1  # said once


def test_an_assumed_criterion_that_is_unmet_lowers_the_certainty_and_never_the_status(script, on):
    script.queue = [reply("SQLite 3.50 is the newest one I know of.")]
    evs, notices = run("what is the latest news about SQLite")
    verified, done = of(evs, "task.verified")[0], of(evs, "task.completed")[0]
    assert verified["verdict"] == "unmet" and verified["criteria"][0]["source"] == "inferred"
    assert done["status"] == "SUCCESS" and "reason" not in done and "unmet" not in done and done["verdict"] == "unmet"
    assert done["certainty"] == {"level": "low", "why": "part of what the request asked is not met", "checks": "not met: the answer's sources"}
    assert not any(n.startswith("Not fully done") for n in notices)  # the task is not PARTIAL: nothing is announced as left


def test_small_talk_has_no_criteria_and_the_status_rests_on_the_certainty(script, on):
    script.queue = [reply("Shakespeare.")]
    evs, notices = run("who wrote Hamlet")
    verified, done = of(evs, "task.verified")[0], of(evs, "task.completed")[0]
    assert verified == {"verdict": "no_criteria", "criteria": [], "steps": [{"n": 1, "result": "unknown", "evidence": {"events": [], "tools": []}}],
                        "claims": [], "recovery": [], "evidence_status": outcome.NO_CRITERIA}
    assert done["status"] == "SUCCESS" and done["verdict"] == "no_criteria"
    assert done["certainty"] == {"level": "medium", "why": "from the model's own knowledge; no tool checked it"}


def test_the_switch_off_journals_nothing_and_changes_nothing(script, monkeypatch):
    monkeypatch.setenv("SYRAX_UNDERSTAND", "1")
    script.queue = [reply("It is a function. It calls itself. It stops at a base case.")]
    evs, notices = run("explain recursion in one sentence")
    done = of(evs, "task.completed")[0]
    assert of(evs, "task.verified") == [] and "verdict" not in done and done["status"] == "SUCCESS"
    assert set(done["certainty"]) == {"level", "why"}


def test_the_hook_gets_the_verdict_the_certainty_the_brains_and_the_tools_and_is_off_by_default(script, on):
    assert getattr(core_mod.get_core(), "after_verdict", None) is None  # nothing is called unless someone sets it
    got = []

    async def hook(closing):
        got.append({k: v for k, v in closing.items()})
        closing["payload"]["escalated"] = True  # what it changes on the payload is what the journal records

    script.queue = [call("desktop", {"action": "system_info"}), reply("8 cores.")]
    evs, _ = run("Using the desktop tool, report how many CPU cores this machine has", hook)
    (closing,) = got
    assert set(closing) == {"task_id", "kind", "payload", "verdict", "certainty", "brains", "tools"}
    assert closing["verdict"]["verdict"] == "verified" and closing["certainty"]["level"] == "high" and closing["kind"] == "conversation"
    assert closing["tools"] == [{"tool": "desktop", "ok": True}] and isinstance(closing["brains"], list)
    assert of(evs, "task.completed")[0]["escalated"] is True

    async def broken(closing):
        raise RuntimeError("no")

    script.queue = [reply("Shakespeare.")]
    evs, _ = run("who wrote Hamlet", broken)
    assert of(evs, "task.completed")[0]["status"] == "SUCCESS"  # a hook that fails never loses the result


def test_a_resumed_task_reads_the_journals_record_and_a_partial_task_keeps_its_first_reason(tmp_path, on):
    c, _ = make(tmp_path)
    record = understand.read("explain recursion in one sentence")

    async def go(payload, kind="conversation", keep=False):
        tid = await c.journal.start_task("explain recursion in one sentence", kind=kind)
        await c.journal.record("task.intent", record, task_id=tid)
        c.current = core_mod.Running(task_id=tid, goal="x", session_id=None, kind=kind)
        if keep:
            c.current.intent = record
        evs = c.journal.events(tid, 100)
        return await c._verify(evs, "One. Two. Three.", payload), [e["type"] for e in c.journal.events(tid, 100)]

    payload = {"status": "SUCCESS", "result": "x"}
    verdict, types = asyncio.run(go(payload))  # no record on Running, as after a resume: the journal's copy is read
    assert verdict["blocking"] == ["c1"] and types[-1] == "task.verified"
    assert payload == {"status": "PARTIAL", "result": "x", "verdict": "unmet", "reason": "criterion_unmet", "unmet": ["c1"]}
    already = {"status": "PARTIAL", "result": "x", "reason": "claim_unproven", "check": "send"}
    asyncio.run(go(already, keep=True))
    assert already == {"status": "PARTIAL", "result": "x", "reason": "claim_unproven", "check": "send", "verdict": "unmet"}  # one cause, said once
    own = {"status": "SUCCESS", "result": "x"}
    verdict, types = asyncio.run(go(own, kind="autonomous"))  # SYRAX's own work closes on its objective's evidence, not here
    assert verdict is None and own == {"status": "SUCCESS", "result": "x"} and "task.verified" not in types


def test_a_verdict_supports_high_only_on_a_tools_evidence_and_the_line_stays_short():
    def v(verdict, *criteria):
        return {"verdict": verdict, "criteria": [{"kind": k, "result": r} for k, r in criteria], "evidence_status": "verified: x"}

    assert certainty.assess([], "SUCCESS", None, v("verified", ("final_form", "met")))["level"] == "medium"  # the form says nothing about the truth
    high = certainty.assess([], "SUCCESS", None, v("verified", ("send_confirmed", "met")))
    assert high == {"level": "high", "why": "every criterion of the request is met by the task's own evidence", "checks": "verified: x"}
    assert certainty.assess([], "SUCCESS", None, v("partly", ("change_verified", "unknown")))["level"] == "medium"
    assert certainty.assess([], "SUCCESS", None, v("unmet", ("sourced", "unmet")))["level"] == "low"
    assert certainty.assess([], "PARTIAL", None, v("verified", ("tool_used", "met"))) == {"level": "low", "why": "the task ended partial", "checks": "verified: x"}
    assert certainty.assess([], "SUCCESS", "send", v("verified", ("tool_used", "met")))["why"] == "a check still doubts part of the answer"
    assert certainty.line({"level": "high", "why": "the change was read back after it was made",
                           "checks": "verified: file written and read back; not checked: the answer's sources"}) == (
        "Certainty: high, the change was read back after it was made; verified: file written and read back; not checked: the answer's sources.")
    long = certainty.line({"level": "low", "why": "part of what the request asked is not met",
                           "checks": "verified: file written and read back, the named tool ran, the patch applied; not checked: the change, "
                                     "the answer's sources, the send; not met: the answer's length, the answer's language"})
    assert len(long) <= certainty.LINE_MAX and "\n" not in long and long.endswith("….") and long.startswith("Certainty: low, part of what")
    assert certainty.line({"level": "medium", "why": "x"}) == "Certainty: medium, x."
