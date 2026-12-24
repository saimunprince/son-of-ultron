"""Audit 2026-12-24: a second attempt by a stronger brain, only when the first answer is unsure and a second run is
safe. Each rule of escalation.decide has its test; the summary is built from a real journal."""

import time

import pytest

from syrax import brains, capability, escalation, rise
from syrax.brains import BrainRouter, BrainStore, Provider
from syrax.journal import Journal


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.setenv("SYRAX_ESCALATION", "1")  # off for the rest of the suite (conftest)

ORDER = [{"id": "gemini", "usable": True, "circuit": "closed"}, {"id": "groq", "usable": True, "circuit": "closed"},
         {"id": "ollama", "usable": True, "circuit": "closed"}]


def summary(**over):
    base = {"kind": "conversation", "status": "SUCCESS", "certainty": {"level": "low", "why": "1 failed call(s) were never redone successfully (research)"},
            "unproven": False, "answer": "Dhaka has about 23 million people.", "answered_by": {"groq": 3}, "rule": "quota_saver",
            "budget": "normal", "tools": [{"name": "research", "read_only": True}, {"name": "terminate", "read_only": False}],
            "order": ORDER, "escalated": False, "ended_by": None, "skill": "research", "scores": {}, "request": "How many people live in Dhaka?"}
    return {**base, **over}


def test_a_low_certainty_answer_from_a_lighter_brain_goes_to_the_owners_first():
    got = escalation.decide(summary())
    assert (got["to"], got["from"], got["trigger"]) == ("gemini", "groq", "low_certainty")
    assert got["why"] == ("1 failed call(s) were never redone successfully (research); the answer came from groq (the quota saver's "
                          "lighter brain), and gemini stands before it in the owner's order")
    assert "a failover" in escalation.decide(summary(rule="default"))["why"]
    assert "a measured choice" in escalation.decide(summary(rule="routed"))["why"]


def test_the_three_triggers_and_nothing_else():
    assert escalation.decide(summary(certainty={"level": "medium", "why": "from the model's own knowledge; no tool checked it"})) is None
    assert escalation.decide(summary(certainty={"level": "high", "why": "read from 2 successful tool reading(s)"})) is None
    unproven = escalation.decide(summary(status="PARTIAL", unproven=True, certainty={"level": "medium", "why": "x"}))
    assert unproven["trigger"] == "unproven" and unproven["to"] == "gemini"
    assert escalation.decide(summary(status="SUCCESS", unproven=True, certainty={"level": "medium", "why": "x"})) is None  # a soft doubt, not a PARTIAL
    empty = escalation.decide(summary(answer="No researched fact was performed, so there is no result to provide.", certainty={"level": "high", "why": "x"}))
    assert empty["trigger"] == "non_answer"
    assert escalation.non_answer("The request is complete and no further action is required.") and not escalation.non_answer("Hello. What do you need?")
    assert not escalation.non_answer(None)


def test_at_most_once_per_request_and_only_a_conversation_that_ended_by_itself():
    assert escalation.decide(summary(escalated=True)) is None
    for kind in ("autonomous", "eval", "maintenance"):
        assert escalation.decide(summary(kind=kind)) is None
    for status, ended_by in (("CANCELLED", "human"), ("CANCELLED", "deadline"), ("FAILED", "brain"), ("UNKNOWN", "shutdown"), ("SUCCESS", "permission")):
        assert escalation.decide(summary(status=status, ended_by=ended_by)) is None, (status, ended_by)


def test_never_when_a_tool_that_changes_something_ran():
    assert escalation.decide(summary(tools=[{"name": "research", "read_only": True}, {"name": "str_replace_editor", "read_only": False}])) is None
    assert escalation.decide(summary(tools=[{"name": "ask_human", "read_only": False}])) is not None  # the quiet tools change nothing
    assert escalation.decide(summary(tools=[])) is not None


def test_small_talk_escalates_only_for_a_non_answer():
    assert escalation.decide(summary(budget="simple")) is None
    assert escalation.decide(summary(budget="simple", answer="There is no result to report.")) is not None
    assert escalation.decide(summary(budget="hard")) is not None


def test_never_to_the_same_brain_an_open_circuit_or_a_brain_behind_the_answering_one():
    assert escalation.decide(summary(answered_by={"gemini": 2})) is None  # the owner's first brain answered: nobody stands before it
    assert escalation.decide(summary(answered_by={})) is None  # no brain answered (the instant path)
    broken = [{**ORDER[0], "circuit": "open"}, *ORDER[1:]]
    assert escalation.decide(summary(order=broken)) is None
    cooling = [{**ORDER[0], "usable": False}, *ORDER[1:]]
    assert escalation.decide(summary(order=cooling)) is None
    assert escalation.decide(summary(answered_by={"ollama": 2}, order=cooling))["to"] == "groq"  # the first that can take the call and stands before it
    assert escalation.decide(summary(answered_by={"groq": 1, "gemini": 2})) is None  # most of the answers were the first brain's


def test_a_measured_lead_for_the_skill_can_name_a_brain_further_down():
    scores = {"gemini": {"score": 0.50, "n": 8}, "groq": {"score": 0.80, "n": 6}, "ollama": {"score": 0.95, "n": 3}}
    got = escalation.decide(summary(answered_by={"gemini": 2}, rule="default", scores=scores))
    assert (got["to"], got["from"]) == ("groq", "gemini")  # ollama's three cases measure nothing
    assert got["why"].endswith("groq is measured better at research: 0.80 over 6 graded cases, gemini 0.50 over 8")
    close = {"gemini": {"score": 0.50, "n": 8}, "groq": {"score": 0.60, "n": 6}}
    assert escalation.decide(summary(answered_by={"gemini": 2}, scores=close)) is None
    thin = {"gemini": {"score": 0.50, "n": 4}, "groq": {"score": 0.90, "n": 9}}
    assert escalation.decide(summary(answered_by={"gemini": 2}, scores=thin)) is None


def test_the_note_keeps_the_request_and_the_reason_and_not_the_first_answer():
    text = escalation.note(summary())
    assert text.startswith("How many people live in Dhaka?\n\n[SYRAX note, not the human's words] This is a second attempt")
    assert "judged unsure: 1 failed call(s) were never redone successfully (research)" in text and "check the result with a tool" in text
    assert "23 million" not in text


# ——— from a real journal ———

@pytest.fixture
def router(monkeypatch, tmp_path):
    providers = {
        "gemini": Provider(id="gemini", label="G", base_url="https://g/v1", tier="free", default_model="g1"),
        "groq": Provider(id="groq", label="Q", base_url="https://q/v1", tier="free", default_model="q1"),
        "ollama": Provider(id="ollama", label="O", base_url="http://127.0.0.1:1/v1", tier="local", default_model="o1", key_required=False),
    }
    monkeypatch.setattr(brains, "BRAINS_FILE", tmp_path / "brains.json")
    monkeypatch.setattr(brains, "PROVIDERS", providers)
    monkeypatch.setattr(brains, "DEFAULT_ORDER", ["ollama", "gemini", "groq"])
    capability.clear_cache()
    # the owner put the local brain first: the router still asks it last, and so does the summary's order
    return BrainRouter(BrainStore(order=["ollama", "gemini", "groq"], settings={"gemini": {"api_key": "k"}, "groq": {"api_key": "k"}}))


def finished(j, goal="How many people live in Dhaka?", brain="groq", level="low", status="SUCCESS", tools=(("research", {"query": "x"}, True),),
             routed=True, extra=None, result="About 23 million."):
    t = j.start_task_sync(goal, kind="conversation")
    if routed:
        j.record_sync("brain.routed", {"kind": "research", "brain": brain, "instead_of": "gemini", "reason": "quota saver (conversation)",
                                       "rule": "quota_saver", "skill": "research", "needs": {"skill": "research"}}, task_id=t)
    for i, (name, args, ok) in enumerate(tools):
        j.record_sync("brain.answered", {"provider": brain, "model": "m", "ms": 5}, task_id=t)
        j.record_sync("tool.started", {"name": name, "args": args, "id": f"c{i}", "step": i + 1}, task_id=t)
        j.record_sync("tool.completed" if ok else "tool.failed", {"name": name, "id": f"c{i}", "ok": ok, "output": "x"}, task_id=t)
    j.record_sync("brain.answered", {"provider": brain, "model": "m", "ms": 5}, task_id=t)
    for kind, payload in extra or []:
        j.record_sync(kind, payload, task_id=t)
    j.record_sync("final", {"text": result}, task_id=t)
    payload = {"status": status, "result": result, "certainty": {"level": level, "why": f"rated {level}"}}
    if status == "PARTIAL":
        payload.update(reason="claim_unproven", check="a claim")
    j.record_sync("task.completed", payload, task_id=t)
    return t


def test_the_summary_is_read_from_the_journal_and_the_plan_is_ready_to_run(router, tmp_path):
    j = Journal(tmp_path / "j.db")
    t = finished(j)
    s = escalation.summarize(j, t, router)
    assert (s["kind"], s["status"], s["certainty"], s["unproven"], s["answer"]) == ("conversation", "SUCCESS", {"level": "low", "why": "rated low"}, False, "About 23 million.")
    assert s["answered_by"] == {"groq": 2} and s["rule"] == "quota_saver" and s["budget"] == "normal" and s["skill"] == "research"
    assert s["tools"] == [{"name": "research", "read_only": True}] and s["escalated"] is False and s["ended_by"] is None
    assert [o["id"] for o in s["order"]] == ["gemini", "groq", "ollama"] and all(o["usable"] and o["circuit"] == "closed" for o in s["order"])
    plan = escalation.plan(j, t, router, request="How many people live in Dhaka?")
    assert (plan["to"], plan["from"], plan["first_task_id"]) == ("gemini", "groq", t)
    assert plan["event"] == {"from": "groq", "to": "gemini", "why": plan["why"], "first_task_id": t}
    assert plan["note"].startswith("How many people live in Dhaka?") and "rated low" in plan["note"]


def test_the_plan_respects_what_the_task_did_and_the_switch(router, tmp_path, monkeypatch):
    j = Journal(tmp_path / "j.db")
    wrote = finished(j, tools=(("str_replace_editor", {"command": "create", "path": "/tmp/x.txt", "file_text": "x"}, True),))
    assert escalation.summarize(j, wrote, router)["tools"] == [{"name": "str_replace_editor", "read_only": False}]
    assert escalation.plan(j, wrote, router) is None  # a second run would write the file again
    refused = finished(j, extra=[("permission.refused", {"tool": "desktop", "reason": "the human said no"})])
    assert escalation.summarize(j, refused, router)["ended_by"] == "permission" and escalation.plan(j, refused, router) is None
    simple = finished(j, goal="thanks", extra=[("task.budget", {"level": "simple", "why": ["x"], "max_steps": 6, "max_tokens": 1500})])
    assert escalation.summarize(j, simple, router)["budget"] == "simple" and escalation.plan(j, simple, router) is None
    partial = finished(j, level="medium", status="PARTIAL")
    assert escalation.plan(j, partial, router)["trigger"] == "unproven"
    sure = finished(j, level="high")
    assert escalation.plan(j, sure, router) is None
    router.circuits["gemini"].state, router.circuits["gemini"].until = "open", time.time() + 600
    router.health["gemini"].until = time.time() + 600
    assert escalation.plan(j, finished(j), router) is None  # the stronger brain's circuit is open
    router.circuits["gemini"], router.health["gemini"] = brains.Circuit(), brains.Health()
    ok = finished(j)
    assert escalation.plan(j, ok, router) is not None
    monkeypatch.setenv("SYRAX_ESCALATION", "0")
    assert escalation.plan(j, ok, router) is None


def test_a_request_is_escalated_at_most_once(router, tmp_path):
    j = Journal(tmp_path / "j.db")
    first = finished(j)
    plan = escalation.plan(j, first, router)
    # what the caller journals when it starts the second attempt (a finished task takes no more events)
    second = finished(j, brain="gemini", level="low", routed=False, extra=[("task.escalated", plan["event"])])
    assert escalation.summarize(j, first, router)["escalated"] is True and escalation.plan(j, first, router) is None
    assert escalation.summarize(j, second, router)["escalated"] is True and escalation.plan(j, second, router) is None


def test_the_ledger_counts_escalations_and_whether_the_second_attempt_was_surer(router, tmp_path):
    j = Journal(tmp_path / "j.db")
    now = time.time()

    def ledger():
        return {m["id"]: m["last"] for m in rise.measure(tmp_path / "j.db", now=time.time() + 5)["metrics"]}

    assert ledger()["escalation_gain"] == {"value": None, "detail": "not measured: no escalation"}
    for second_level in ("high", "medium", "low"):
        first = finished(j)
        finished(j, brain="gemini", level=second_level, routed=False,
                 extra=[("task.escalated", {"from": "groq", "to": "gemini", "why": "x", "first_task_id": first})])
    first = finished(j)
    unfinished = j.start_task_sync("How many people live in Dhaka?", kind="conversation")  # the second attempt never completed
    j.record_sync("task.escalated", {"from": "groq", "to": "gemini", "why": "x", "first_task_id": first}, task_id=unfinished)
    got = escalation.outcomes(capability._query_of(j), now - 60, time.time() + 5)
    assert got == {"escalations": 4, "compared": 3, "higher": 2, "same": 1, "lower": 0}
    assert ledger()["escalation_gain"] == {"value": 66.7, "detail": "2/3 higher, 1 the same, 0 lower; 4 escalation(s) in all"}


def test_the_ledger_gives_tokens_per_task_only_from_provider_numbers(tmp_path):
    j = Journal(tmp_path / "j.db")

    def ledger():
        return {m["id"]: m["last"] for m in rise.measure(tmp_path / "j.db", now=time.time() + 5)["metrics"]}

    t = j.start_task_sync("x", kind="conversation")
    j.record_sync("brain.answered", {"provider": "anon", "model": "m", "ms": 5, "usage": "none", "prompt_tokens": None, "completion_tokens": None}, task_id=t)
    j.record_sync("brain.answered", {"provider": "old", "model": "m", "ms": 5}, task_id=t)  # journaled before the audit: no usage at all
    assert ledger()["tokens_per_task"] == {"value": None, "detail": "not measured: no answer carried its provider's token numbers (2 answers without them)"}
    for total in (1000, 3000, 2000):
        t = j.start_task_sync("x", kind="conversation")
        j.record_sync("brain.answered", {"provider": "g", "model": "m", "ms": 5, "usage": "provider", "prompt_tokens": total - 100, "completion_tokens": 100}, task_id=t)
    assert ledger()["tokens_per_task"] == {"value": 2000.0, "detail": "median of 3 tasks, p90 3000; 3 answers with the provider's numbers, 2 without (in no sum)"}
    text = rise.render(rise.measure(tmp_path / "j.db", now=time.time() + 5))
    assert "2000 (median of 3 tasks, p90 3000;" in text
