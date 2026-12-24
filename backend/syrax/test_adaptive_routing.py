"""Audit 2026-12-24: what a request needs (routing.requirements) and the brain chosen for it from measured profiles
(routing.choose, core._route). The owner's order is the prior; a number moves it only with enough samples behind it."""

import asyncio
import time

import pytest

from syrax import brains, capability, complexity, routing, understand
from syrax import core as core_mod
from syrax.brains import BrainRouter, BrainStore, Provider
from syrax.journal import Journal

# ——— what a request needs ———

REQUESTS = [
    # coding
    ("Fix the bug in stats.py so the tests pass", "coding"),
    ("amar script e ekta bug ache, fix kore dao", "coding"),
    ("Write a python function that reverses a string", "coding"),
    ("Refactor the users module and run pytest", "coding"),
    # research
    ("Research when SQLite was first released and cite a source", "research"),
    ("Bangladesh er latest khobor ki", "research"),
    ("Who is the prime minister of Bangladesh now?", "research"),
    # data analysis
    ("What is the total of the qty column in sales.csv?", "data_analysis"),
    ("ei csv file theke gor ber koro", "data_analysis"),
    ("Summarise the errors in the logs into a report", "data_analysis"),
    ("Give me the average of the last column", "data_analysis"),
    # mathematics
    ("What is 17*23?", "mathematics"),
    ("average of 4, 8 and 12", "mathematics"),
    ("Calculate 15 percent of 2400", "mathematics"),
    ("250 ke 4 diye gun korle koto hoy", "mathematics"),
    # planning
    ("Plan my week: gym three times and two study sessions", "planning"),
    ("amar jonno ekta porikolpona banao next mash er", "planning"),
    ("Give me a strategy to launch the shop in March", "planning"),
    # complex reasoning: the level hard, or several steps
    ("Compare PostgreSQL and SQLite for a small ERP and explain in detail which is better", "reasoning"),
    ("First read the notes, then list the open questions, and finally draft a reply to each", "reasoning"),
    # tool usage: it acts on the machine and names no other skill
    ("Open the calculator", "tool_use"),
    ("Spotify te gaan chalao", "tool_use"),
    ("Delete the file old.log", "tool_use"),
    ("Remember that my favourite editor is Vim", "tool_use"),
    # none in particular
    ("hi", "other"),
    ("kemon acho", "other"),
    ("who wrote Hamlet", "other"),
]


def needs_of(text, **kw):
    return routing.requirements(understand.read(text, None, None), complexity.budget(text), routing.kind_of(text), "conversation", text=text, **kw)


@pytest.mark.parametrize("text,skill", REQUESTS)
def test_the_skill_a_request_needs(text, skill, monkeypatch):
    monkeypatch.setenv("SYRAX_COMPLEXITY", "1")
    got = needs_of(text)
    assert got["skill"] == skill, got
    assert got["skill"] in routing.SKILLS and (got["skill_why"] is None) == (skill == "other")


def test_the_table_is_one_and_covers_the_skills():
    assert [row[0] for row in routing.SKILL_TABLE] == ["coding", "research", "data_analysis", "mathematics", "planning", "reasoning"]
    assert set(routing.SKILLS) == {row[0] for row in routing.SKILL_TABLE} | {"tool_use", "other"}


def test_tools_vision_context_risk_privacy_and_clarify(monkeypatch):
    monkeypatch.setenv("SYRAX_COMPLEXITY", "1")
    assert [needs_of(t)["needs_tools"] for t in ("hi", "who wrote Hamlet", "Open the calculator", "yes, do it", "What is 17*23?")] == [False, False, True, True, True]
    assert needs_of("hi")["needs_vision"] is False and needs_of("hi", has_image=True)["needs_vision"] is True
    assert needs_of("Take a screenshot and tell me what is on my screen")["needs_vision"] is True
    small, pasted = needs_of("hi")["context"], needs_of("Summarise this:\n" + "The quarterly numbers were fine. " * 1200)["context"]
    assert small == {"tokens": brains.count_tokens("hi"), "size": "small"} and pasted["size"] == "large" and pasted["tokens"] >= routing.LARGE_TOKENS
    assert [needs_of(t)["risk"] for t in ("who wrote Hamlet", "rename draft.txt to final.txt", "delete the old files")] == ["none", "changes", "destructive"]
    assert needs_of("hi")["local_only"] is False and needs_of("hi", local_only=True)["local_only"] is True
    assert needs_of("delete the old files")["clarify"] is True and needs_of("who wrote Hamlet")["clarify"] is False


def test_no_intent_record_is_handled(monkeypatch):
    """conftest switches understand.py and complexity.py off: the record is None and the budget says "normal"."""
    got = routing.requirements(None, None, None, "autonomous", text="collect the failing tests and fix the bug")
    assert (got["skill"], got["needs_tools"], got["risk"], got["clarify"], got["level"]) == ("coding", True, "none", False, "normal")
    assert routing.requirements(None, None, None)["context"] == {"tokens": 0, "size": "small"}
    hard = routing.requirements(None, {"level": "hard", "why": ["3 steps"]}, "other", "conversation", text="do this and that and the other")
    assert (hard["skill"], hard["skill_why"]) == ("reasoning", "level hard")


# ——— the choice ———

ORDER = ["gemini", "groq", "paid", "anon", "ollama"]


def declared(**over):
    d = {
        "gemini": {"tier": "free", "local": False, "vision": True, "tools": True, "last_resort": False, "max_request_tokens": None},
        "groq": {"tier": "free", "local": False, "vision": False, "tools": True, "last_resort": False, "max_request_tokens": 8000},
        "paid": {"tier": "paid", "local": False, "vision": True, "tools": True, "last_resort": False, "max_request_tokens": None},
        "anon": {"tier": "no-key", "local": False, "vision": False, "tools": False, "last_resort": True, "max_request_tokens": None},
        "ollama": {"tier": "local", "local": True, "vision": False, "tools": True, "last_resort": True, "max_request_tokens": 4096},
    }
    for pid, changes in over.items():
        d[pid] = {**d[pid], **changes}
    return d


def profiles(skills=None, recent=None, p50=None, **over):
    """{brain: {declared, measured}} with only the measured numbers a test names: {brain: (score, n)} per skill,
    {brain: (reliability, calls)} for the last 24 h, {brain: (p50, answers)}."""
    out = {}
    for pid, d in declared(**over).items():
        m = {"skills": {}, "reliability_recent": {"value": None, "n": 0}, "latency_ms": {"p50": None, "n": 0}}
        for skill, by in (skills or {}).items():
            if pid in by:
                m["skills"][skill] = {"score": by[pid][0], "n": by[pid][1]}
        if pid in (recent or {}):
            m["reliability_recent"] = {"value": recent[pid][0], "n": recent[pid][1]}
        if pid in (p50 or {}):
            m["latency_ms"] = {"p50": p50[pid][0], "n": p50[pid][1]}
        out[pid] = {"declared": d, "measured": m}
    return out


def ready(*down, open_=()):
    return {p: {"usable": p not in down and p not in open_, "circuit": "open" if p in open_ else "closed"} for p in ORDER}


NEEDS = {"skill": "coding", "needs_tools": True, "needs_vision": False, "context": {"tokens": 50}, "local_only": False, "level": "normal"}


def test_with_nothing_measured_the_result_is_exactly_the_owners_order():
    for prof in (None, {}, profiles()):
        got = routing.choose(ORDER, NEEDS, prof, ready() if prof else None)
        assert (got["brain"], got["rule"], got["why"], got["privacy_unmet"]) == (None, "default", "the owner's order", False)
        assert got["first"] == "gemini" and got["allowed"][0] == "gemini"
    assert routing.choose([], NEEDS, profiles(), ready())["brain"] is None


def test_privacy_keeps_only_a_brain_on_this_computer_and_says_so_when_there_is_none():
    got = routing.choose(ORDER, {**NEEDS, "local_only": True}, profiles(), ready())
    assert (got["brain"], got["rule"], got["allowed"]) == ("ollama", "constraint", ["ollama"])
    assert got["excluded"]["gemini"] == "not on this computer, and the request must stay here" and set(got["excluded"]) == {"gemini", "groq", "paid", "anon"}
    none = routing.choose(ORDER, {**NEEDS, "local_only": True}, profiles(), ready("ollama"))  # the local brain cannot take a call
    assert (none["brain"], none["rule"], none["privacy_unmet"], none["unmet"]) == (None, "default", True, ["privacy"])
    assert none["first"] == "gemini" and "gemini" not in none["excluded"]  # the owner's order stands, and the journal is told


def test_tools_vision_context_and_an_open_circuit_remove_a_brain():
    chat = routing.choose(["anon", "gemini"], NEEDS, profiles(anon={"last_resort": False}), ready())
    assert (chat["brain"], chat["rule"]) == ("gemini", "constraint") and chat["excluded"] == {"anon": "plain chat only: it cannot be given tools"}
    assert routing.choose(["anon", "gemini"], {**NEEDS, "needs_tools": False}, profiles(anon={"last_resort": False}), ready())["brain"] is None
    look = routing.choose(["groq", "gemini"], {**NEEDS, "needs_vision": True}, profiles(), ready())
    assert (look["brain"], look["excluded"]) == ("gemini", {"groq": "it cannot read an image"})
    big = routing.choose(["groq", "gemini", "ollama"], {**NEEDS, "context": {"tokens": 9000}}, profiles(), ready())
    assert big["brain"] == "gemini" and big["excluded"] == {"groq": "the request (9000 tokens) is over its request limit (8000)",
                                                            "ollama": "the request (9000 tokens) is over its request limit (4096)"}
    broken = routing.choose(ORDER, NEEDS, profiles(), ready(open_=("gemini",)))
    assert (broken["brain"], broken["rule"]) == ("groq", "constraint") and broken["excluded"]["gemini"] == "its circuit is open after repeated failures"
    assert "its circuit is open" in broken["why"]
    cooling = routing.choose(ORDER, NEEDS, profiles(), ready("gemini"))  # a cooldown is not an open circuit: the router skips it itself
    assert cooling["brain"] is None


def test_a_constraint_never_promotes_one_last_resort_over_another_but_privacy_does():
    """With no key at all the order is two last resorts: anonymous chat, then the local brain. A request that needs
    tools does not turn that order round (the router asks last resorts as fallbacks, in the owner's order)."""
    got = routing.choose(["anon", "ollama"], NEEDS, profiles(), ready())
    assert (got["brain"], got["rule"], got["excluded"]) == (None, "default", {"anon": "plain chat only: it cannot be given tools"})
    private = routing.choose(["anon", "ollama"], {**NEEDS, "local_only": True}, profiles(), ready())
    assert (private["brain"], private["rule"], private["met"]) == ("ollama", "constraint", ["privacy"])


def test_a_constraint_nobody_meets_is_dropped_and_listed():
    got = routing.choose(["groq", "ollama"], {**NEEDS, "needs_vision": True, "context": {"tokens": 9000}}, profiles(), ready())
    assert (got["brain"], got["unmet"], got["excluded"]) == (None, ["vision", "context"], {})


def test_a_measured_skill_gap_with_enough_cases_puts_another_brain_first():
    got = routing.choose(ORDER, NEEDS, profiles({"coding": {"gemini": (0.50, 8), "groq": (0.70, 6)}}), ready())
    assert (got["brain"], got["rule"]) == ("groq", "routed")
    assert got["why"] == "measured coding: groq 0.70 over 6 graded cases, gemini 0.50 over 8"
    assert got["candidates"][0] == {"id": "gemini", "skill_score": 0.5, "skill_n": 8, "reliability": None, "reliability_n": 0, "p50_ms": None,
                                    "latency_n": 0, "tier": "free", "usable": True}
    for skills in ({"coding": {"gemini": (0.50, 8), "groq": (0.64, 6)}},      # the gap is under MIN_GAP
                   {"coding": {"gemini": (0.50, 8), "groq": (0.90, 4)}},      # too few cases behind the other
                   {"coding": {"gemini": (0.50, 4), "groq": (0.90, 9)}},      # too few behind the owner's first
                   {"research": {"gemini": (0.50, 8), "groq": (0.90, 9)}},    # another skill
                   {"coding": {"gemini": (0.90, 8), "groq": (0.50, 9)}}):     # the owner's first is the better one
        assert routing.choose(ORDER, NEEDS, profiles(skills), ready())["brain"] is None, skills
    other = routing.choose(ORDER, {**NEEDS, "skill": "other"}, profiles({"other": {"gemini": (0.2, 20), "groq": (0.9, 20)}}), ready())
    assert other["brain"] is None  # "other" is no skill: nothing overrides the order on it
    assert routing.choose(ORDER, NEEDS, profiles({"coding": {"gemini": (0.50, 8), "groq": (0.70, 6)}}), ready("groq"))["brain"] is None  # it cannot take the call


def test_latency_then_cost_break_a_tie_and_never_override_a_gap():
    skills = {"coding": {"gemini": (0.40, 9), "groq": (0.70, 9), "paid": (0.75, 9)}}
    assert routing.choose(ORDER, NEEDS, profiles(skills), ready())["brain"] == "groq"  # within the gap of each other: free before paid
    fast_paid = routing.choose(ORDER, NEEDS, profiles(skills, p50={"groq": (900, 30), "paid": (300, 30)}), ready())
    assert fast_paid["brain"] == "paid"  # both timed: the faster p50 first, before the tier
    assert routing.choose(ORDER, NEEDS, profiles(skills, p50={"groq": (900, 30), "paid": (300, 2)}), ready())["brain"] == "groq"  # two answers time nothing
    clear = {"coding": {"gemini": (0.40, 9), "groq": (0.55, 9), "paid": (0.90, 9)}}
    assert routing.choose(ORDER, NEEDS, profiles(clear, p50={"groq": (100, 30), "paid": (5000, 30)}), ready())["brain"] == "paid"  # a real gap wins
    slow_first = routing.choose(ORDER, NEEDS, profiles(p50={"gemini": (9000, 50), "groq": (100, 50)}), ready())
    assert slow_first["brain"] is None  # latency alone never moves the owner's first brain


def test_a_first_brain_that_mostly_fails_today_gives_way_to_one_that_answers():
    got = routing.choose(ORDER, NEEDS, profiles(recent={"gemini": (0.3, 20), "groq": (0.4, 30), "paid": (0.95, 12)}), ready())
    assert (got["brain"], got["rule"]) == ("paid", "reliability")  # groq is under the floor too: the next in the owner's order above it
    assert got["why"] == "gemini answered 30% of its 20 calls in the last 24 h; paid 95% of 12"
    for recent in ({"gemini": (0.3, 9), "paid": (0.95, 12)},     # too few calls to judge the first
                   {"gemini": (0.3, 20), "paid": (0.95, 9)},     # too few to trust the other
                   {"gemini": (0.5, 20), "paid": (0.95, 12)},    # at the floor is not under it
                   {"gemini": (0.3, 20)}):                       # nobody known to be better
        assert routing.choose(ORDER, NEEDS, profiles(recent=recent), ready())["brain"] is None, recent
    skilled = profiles({"coding": {"gemini": (0.5, 9), "groq": (0.9, 9), "paid": (0.7, 9)}}, recent={"groq": (0.2, 40)})
    assert routing.choose(ORDER, NEEDS, skilled, ready())["brain"] == "paid"  # a brain under the floor is never the target of a skill choice


# ——— through the core ———

@pytest.fixture
def setup(monkeypatch, tmp_path):
    providers = {
        "gemini": Provider(id="gemini", label="G", base_url="https://g/v1", tier="free", default_model="g1", vision=True),
        "groq": Provider(id="groq", label="Q", base_url="https://q/v1", tier="free", default_model="q1", max_request_tokens=8000),
        "ollama": Provider(id="ollama", label="O", base_url="http://127.0.0.1:1/v1", tier="local", default_model="o1", key_required=False,
                           max_request_tokens=4096),
    }
    monkeypatch.setattr(brains, "BRAINS_FILE", tmp_path / "brains.json")
    monkeypatch.setattr(brains, "PROVIDERS", providers)
    monkeypatch.setattr(brains, "DEFAULT_ORDER", list(providers))
    router = BrainRouter(BrainStore(order=list(providers), settings={"gemini": {"api_key": "k"}, "groq": {"api_key": "k"}}))
    monkeypatch.setattr(core_mod, "get_router", lambda: router)
    capability.clear_cache()
    routing.clear_cache()
    j = Journal(tmp_path / "j.db")
    return j, router, type("C", (), {"journal": j})()


def route(setup, text, kind="conversation", **kw):
    j, router, stub = setup
    stub._route_adaptive = lambda *a, **k: core_mod.Core._route_adaptive(stub, *a, **k)  # the stub is not a Core: bind its method
    t = j.start_task_sync(text, kind=kind)
    asyncio.run(core_mod.Core._route(stub, text, t, **kw))
    return router.routed, [e["payload"] for e in j.events(t) if e["type"] == "brain.routed"]


def graded(j, case_id, brain, passed, n):
    results = []
    for i in range(n):
        t = j.start_task_sync(f"case {case_id}", kind="eval")
        j.record_sync("brain.answered", {"provider": brain, "model": "m", "ms": 10}, task_id=t)
        results.append({"id": case_id, "ok": i < passed, "task_id": t})
    return results


def test_an_empty_journal_routes_exactly_as_before(setup):
    assert route(setup, "fix the bug in app.py") == (None, [])
    assert route(setup, "hi")[0] == "groq"  # small talk still goes to the quota saver
    assert route(setup, "hi")[1][0]["reason"] == "quota saver (conversation)" and route(setup, "hi")[1][0]["rule"] == "quota_saver"
    assert route(setup, "fix it", work=True) == (None, [])
    assert route(setup, "tidy the notes", kind="autonomous")[0] == "groq"


def test_the_core_routes_by_measured_skill_and_journals_the_numbers(setup):
    j, router, _ = setup
    j.add_quality_run_sync(graded(j, "fix_bug", "gemini", 2, 6) + graded(j, "fix_bug", "groq", 6, 6), 66.0, "PASS", brain="gemini,groq")
    routed, events = route(setup, "fix the bug in app.py")
    assert routed == "groq" and len(events) == 1
    e = events[0]
    assert (e["kind"], e["brain"], e["instead_of"], e["rule"], e["skill"]) == ("desktop", "groq", "gemini", "routed", "coding")  # kind_of reads "app"; the skill reads "bug"
    assert e["reason"] == "measured coding: groq 0.88 over 6 graded cases, gemini 0.38 over 6"
    assert e["needs"]["skill"] == "coding" and e["needs"]["needs_tools"] is True and e["needs"]["local_only"] is False
    assert [(c["id"], c["skill_score"], c["skill_n"]) for c in e["candidates"]] == [("gemini", 0.38, 6), ("groq", 0.88, 6), ("ollama", None, 0)]
    assert routing.rule_of(e) == "routed"
    assert route(setup, "who is the president of France")[0] is None  # research: nothing measured for it


def test_the_switch_restores_the_one_rule_before_it(setup, monkeypatch):
    j, router, _ = setup
    j.add_quality_run_sync(graded(j, "fix_bug", "gemini", 2, 6) + graded(j, "fix_bug", "groq", 6, 6), 66.0, "PASS", brain="gemini,groq")
    monkeypatch.setenv("SYRAX_ADAPTIVE_ROUTING", "0")
    assert not routing.adaptive()
    # the old rule reads the task's goal by kind_of: the graded tasks' goal ("case fix_bug") is of kind chat
    assert route(setup, "fix the bug in app.py") == (None, [])
    routed, events = route(setup, "say hello to everyone in the room at once and wish them all a very good day")
    assert routed is None and events == []
    routed, events = route(setup, "hello there")
    assert routed == "groq" and events == [{"kind": "chat", "brain": "groq", "instead_of": "gemini"}]  # the old event, key for key


def test_a_request_that_must_stay_here_goes_to_the_local_brain_or_says_it_could_not(setup):
    j, router, _ = setup
    routed, events = route(setup, "summarise my private notes", local_only=True)
    assert routed == "ollama" and events[0]["rule"] == "constraint" and events[0]["needs"]["local_only"] is True
    assert set(events[0]["excluded"]) == {"gemini", "groq"} and "privacy_unmet" not in events[0]
    router.health["ollama"].until = time.time() + 600
    routed, events = route(setup, "summarise my private notes", local_only=True)
    assert routed is None and events[0]["privacy_unmet"] is True and events[0]["brain"] == "gemini" and events[0]["rule"] == "default"
    assert routing.rule_of(events[0]) == "default"


def test_a_hard_request_never_takes_the_quota_saver(setup, monkeypatch):
    text = "first greet them then thank them and finally wave"
    assert routing.kind_of(text) == "chat"  # by its kind alone the saver would take it
    assert route(setup, text, budget={"level": "normal", "why": []})[0] == "groq"
    assert route(setup, text, budget={"level": "hard", "why": ["3 steps"]}) == (None, [])
    monkeypatch.setenv("SYRAX_ADAPTIVE_ROUTING", "0")
    assert route(setup, text, budget={"level": "hard", "why": ["3 steps"]})[0] == "groq"  # as it was before


def test_a_decision_to_keep_the_order_is_journaled_only_with_an_intent_record(setup, monkeypatch):
    assert route(setup, "fix the bug in app.py") == (None, [])  # the suite: understand.py is off
    monkeypatch.setenv("SYRAX_UNDERSTAND", "1")
    routed, events = route(setup, "fix the bug in app.py")
    assert routed is None and len(events) == 1
    e = events[0]
    assert (e["brain"], e["instead_of"], e["rule"], e["reason"], e["skill"], e["needs"]["risk"]) == ("gemini", "gemini", "default", "the owner's order", "coding", "changes")
    assert route(setup, "tidy the notes", kind="autonomous")[1][0]["rule"] == "quota_saver"  # own work has no record: only its routing is journaled
    j = setup[0]
    assert routing.accuracy(j)["rules"]["default"]["tasks"] >= 1 and routing.accuracy(j)["rules"]["routed"]["tasks"] == 0


def test_a_second_attempt_goes_to_the_brain_escalation_named(setup):
    j, router, _ = setup
    routed, events = route(setup, "hi", escalate_to="gemini")
    assert routed == "gemini" and events == [{"kind": "chat", "brain": "gemini", "instead_of": "gemini", "reason": "escalation: a second attempt", "rule": "escalation"}]
    assert routing.rule_of(events[0]) is None and routing.accuracy(j)["with_routing"]["tasks"] == 0  # measured by escalation.py, not as routing
    router.health["gemini"].until = time.time() + 600
    assert route(setup, "hi", escalate_to="gemini")[0] == "groq"  # it cannot take the call: routed as any task
