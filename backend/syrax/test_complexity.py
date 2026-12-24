"""The complexity budget (2026-12-15): a simple request gets fewer steps, a shorter answer and a lighter brain first."""

import asyncio
import os

import pytest

os.environ.setdefault("SYRAX_DISABLE_BROWSER_USE", "1")

from syrax import complexity, routing  # noqa: E402
from syrax import core as core_mod  # noqa: E402
from syrax.test_queue_stall import make  # noqa: E402


@pytest.fixture(autouse=True)
def budget_on(monkeypatch):
    monkeypatch.setenv("SYRAX_COMPLEXITY", "1")  # off for the rest of the suite (conftest)


@pytest.mark.parametrize("text", ["hi", "what is the capital of Japan?", "who wrote Hamlet", "explain what a monad is", "kemon acho",
                                  "is a tomato a fruit or a vegetable?", "tell me a joke"])
def test_one_short_question_is_simple(text):
    assert complexity.assess(text)["level"] == "simple"


@pytest.mark.parametrize("text,why", [
    ("open firefox", "asks for an action"), ("fix the bug in app.py", "asks for an action"), ("what is 2345 * 12", "holds a number to work with"),
    ("what's the weather today", "names something on the machine or the web"), ("remember that I like tea", "is about memory"),
    ("why is the sky blue? and why is the sea salty?", "more than one sentence"), ("yes, do it", "leans on what came before"),
    ("go ahead", "leans on what came before"), ("again", "leans on what came before"), ("and the second one?", "leans on what came before"),
    ("amar jonno ekta email likho", "asks for an action"),
    ("tell me about the history of the roman empire from its founding to its fall in the west", "over 16 words"),
])
def test_anything_doubtful_is_normal(text, why):
    a = complexity.assess(text)
    assert a["level"] == "normal" and why in a["why"]


@pytest.mark.parametrize("text", [
    "research the boiling point of water at altitude and write a detailed report with sources",
    "first open the downloads folder, then rename the pdfs and finally zip them", "refactor the routing module",
    "word " * 70,
])
def test_several_steps_deep_work_and_long_briefs_are_hard(text):
    assert complexity.assess(text)["level"] == "hard"


def test_only_a_humans_request_is_budgeted_and_a_callers_own_limit_stands(monkeypatch):
    b = complexity.budget("who wrote Hamlet")
    assert (b["level"], b["max_steps"], b["max_tokens"]) == ("simple", complexity.SIMPLE_STEPS, complexity.SIMPLE_TOKENS)
    assert complexity.budget("who wrote Hamlet", own_steps=30)["max_steps"] == 30
    for kind in ("eval", "autonomous"):
        b = complexity.budget("who wrote Hamlet", kind)
        assert (b["level"], b["max_steps"], b["max_tokens"]) == ("normal", None, None)
    assert complexity.budget("fix the bug in app.py")["max_steps"] is None
    monkeypatch.setenv("SYRAX_COMPLEXITY", "0")
    assert complexity.budget("who wrote Hamlet")["level"] == "normal"


def test_a_simple_request_tries_a_lighter_brain_first():
    order, ok = ["gemini", "groq", "ollama"], (lambda p: (True, ""))
    assert routing.quota_saver("conversation", "other", order, ok, simple=True) == "groq"
    assert routing.quota_saver("conversation", "other", order, ok) is None
    assert routing.quota_saver("eval", "chat", order, ok, simple=True) is None
    assert routing.quota_saver("conversation", "code", order, lambda p: (False, "cooling"), simple=True) is None


class Router:
    max_tokens = 8192
    routed = None

    class store:
        order = ["gemini", "groq"]
        enabled = staticmethod(lambda p: True)

    usable = staticmethod(lambda p: (True, ""))


class Agent:
    max_steps = 20
    model_fields = {"max_steps": type("F", (), {"default": 20})()}
    task_kind = task_goal = tool_priors = None


def prepared(tmp_path, monkeypatch, text, kind="conversation", max_steps=None):
    c, _ = make(tmp_path)
    router = Router()
    monkeypatch.setattr(core_mod, "get_router", lambda: router)
    c.agent = Agent()

    async def go():
        tid = await c.journal.start_task(text, kind=kind)
        await c._prepare(core_mod.Running(task_id=tid, goal=text, session_id=None, kind=kind), text, max_steps)
        return tid

    tid = asyncio.run(go())
    return c, router, [e for e in c.journal.events(tid, 50)]


def test_a_simple_request_runs_under_the_small_budget_and_the_next_task_gets_the_full_one(tmp_path, monkeypatch):
    c, router, events = prepared(tmp_path, monkeypatch, "who wrote Hamlet")
    assert c.agent.max_steps == complexity.SIMPLE_STEPS and router.max_tokens == complexity.SIMPLE_TOKENS and router.routed == "groq"
    budget = [e["payload"] for e in events if e["type"] == "task.budget"]
    assert budget == [{"level": "simple", "why": ["one short question or remark, nothing to do on the machine"],
                       "max_steps": complexity.SIMPLE_STEPS, "max_tokens": complexity.SIMPLE_TOKENS}]

    async def again():
        tid = await c.journal.start_task("fix the bug in app.py", kind="conversation")
        await c._prepare(core_mod.Running(task_id=tid, goal="fix the bug in app.py", session_id=None, kind="conversation"), "fix the bug in app.py")
        return tid

    tid = asyncio.run(again())
    assert c.agent.max_steps == 20 and router.max_tokens == 8192  # nothing leaks into the next task
    assert not [e for e in c.journal.events(tid, 50) if e["type"] == "task.budget"]


def test_own_work_and_a_set_step_limit_keep_their_limits(tmp_path, monkeypatch):
    c, router, events = prepared(tmp_path, monkeypatch, "who wrote Hamlet", kind="eval")
    assert c.agent.max_steps == 20 and router.max_tokens == 8192
    c, router, events = prepared(tmp_path, monkeypatch, "who wrote Hamlet", max_steps=30)
    assert c.agent.max_steps == 30 and router.max_tokens == complexity.SIMPLE_TOKENS


def test_a_journal_that_refuses_the_budget_note_does_not_stop_the_task(tmp_path, monkeypatch):
    from syrax.journal import JournalError

    c, _ = make(tmp_path)
    router = Router()
    monkeypatch.setattr(core_mod, "get_router", lambda: router)
    c.agent = Agent()
    real = c.journal.record

    async def record(type_, *a, **k):
        if type_ == "task.budget":
            raise JournalError("disk full")
        return await real(type_, *a, **k)

    async def go():
        tid = await c.journal.start_task("who wrote Hamlet", kind="conversation")
        monkeypatch.setattr(c.journal, "record", record)
        await c._prepare(core_mod.Running(task_id=tid, goal="who wrote Hamlet", session_id=None, kind="conversation"), "who wrote Hamlet")

    asyncio.run(go())
    assert c.current is not None and c.agent.max_steps == complexity.SIMPLE_STEPS


# Audit 2026-12-24: four requests were budgeted simple that are not, and short follow-ups went to the lighter brain.
LEVELS = [
    # true small talk and timeless one-line questions stay simple, in English and in Banglish
    ("hi", "simple"), ("thanks", "simple"), ("how are you", "simple"), ("who wrote Hamlet", "simple"),
    ("what is the capital of France", "simple"), ("kemon acho", "simple"), ("dhonnobad", "simple"), ("tumi ke", "simple"),
    ("good morning", "simple"), ("what does serendipity mean", "simple"),
    # the four the audit found, and their neighbours: the present or a fact that changes
    ("Who is the prime minister of Bangladesh now?", "normal"), ("Kal Dhaka te brishti hobe?", "normal"),
    ("aaj bitcoin er dam koto", "normal"), ("how much is a tesla", "normal"), ("ekhon koyta baje", "normal"),
    ("who is the president of France", "normal"), ("what happened yesterday", "normal"), ("what is the latest iphone", "normal"),
    # a long answer
    ("Give me a full history of the Roman empire", "normal"), ("tell me everything about black holes", "normal"),
    ("list all the planets and their moons", "normal"),
    # the owner's own machine or things
    ("amar laptop ta slow keno", "normal"), ("why is my computer slow", "normal"), ("my internet is not working", "normal"),
    ("amar phone charge hocche na keno", "normal"), ("amar net kaj korche na", "normal"),
    # follow-ups and work
    ("yes, go ahead", "normal"), ("fix it", "normal"), ("deploy it now", "normal"),
    ("explain in detail how tcp works", "hard"),
]


@pytest.mark.parametrize("text,level", LEVELS)
def test_the_level_of_each_request(text, level):
    assert complexity.assess(text)["level"] == level, complexity.assess(text)


@pytest.mark.parametrize("text,why", [
    ("Who is the prime minister of Bangladesh now?", "asks about the present or a fact that changes"),
    ("Who is the prime minister of Bangladesh now?", "is not small talk by its kind"),  # routing.kind_of: research
    ("Kal Dhaka te brishti hobe?", "asks about the present or a fact that changes"),
    ("Give me a full history of the Roman empire", "asks for a long answer"),
    ("amar laptop ta slow keno", "asks about the owner's own machine or things"),
])
def test_the_audits_four_requests_say_why_they_are_not_simple(text, why):
    assert why in complexity.assess(text)["why"]


def test_a_simple_request_is_small_talk_by_its_kind_too():
    for text, level in LEVELS:
        if level == "simple":
            assert routing.kind_of(text) == "chat"
    thirteen = "tell me in a few friendly warm words how your long day has been"  # no blocker word, but too long for chat
    assert routing.kind_of(thirteen) == "other" and complexity.assess(thirteen) == {"level": "normal", "why": ["is not small talk by its kind"]}


def test_what_a_request_leans_on_and_what_it_asks_to_do():
    assert complexity.continues("yes, go ahead") == "yes" and complexity.continues("fix it") == "it" and complexity.continues("abar koro") == "abar"
    assert complexity.acts("deploy it now") == "deploy" and complexity.acts("eta pathao") == "pathao"
    for text in ("hi", "thanks", "how are you", "who wrote Hamlet", "kemon acho"):
        assert complexity.continues(text) is None and complexity.acts(text) is None


def test_a_follow_up_or_an_action_keeps_the_humans_best_brain():
    order, ok = ["gemini", "groq", "ollama"], (lambda p: (True, ""))
    for text in ("yes, go ahead", "fix it", "deploy it now", "yes do it", "abar koro"):
        assert routing.kind_of(text) == "chat"  # by its kind alone it would go to the saver, as before the audit
        work = bool(complexity.continues(text) or complexity.acts(text))
        assert work and routing.quota_saver("conversation", "chat", order, ok, work=work) is None
    for text in ("hi", "thanks", "how are you", "kemon acho"):
        work = bool(complexity.continues(text) or complexity.acts(text))
        assert not work and routing.quota_saver("conversation", "chat", order, ok, simple=True, work=work) == "groq"
    assert routing.quota_saver("autonomous", "other", order, ok, work=True) == "groq"  # own work is not a human's follow-up


@pytest.mark.parametrize("text,brain", [("yes do it", None), ("fix it", None), ("deploy it now", None), ("hi", "groq"), ("kemon acho", "groq")])
def test_the_core_routes_a_follow_up_to_the_best_brain_and_small_talk_to_the_saver(tmp_path, monkeypatch, text, brain):
    c, router, events = prepared(tmp_path, monkeypatch, text)
    assert router.routed == brain
    assert [e["payload"]["brain"] for e in events if e["type"] == "brain.routed"] == ([brain] if brain else [])
    budget = [e["payload"]["level"] for e in events if e["type"] == "task.budget"]
    assert budget == (["simple"] if brain else [])  # the budget is journaled as before


def test_a_short_instruction_that_changes_something_is_not_simple():
    # live probe 2026-12-24: these got six steps, a 1,500-token answer and the lighter brain
    for text in ("update the readme", "close all windows", "restart the server", "turn on dark mode"):
        assert complexity.assess(text)["level"] != "simple", text
    for text in ("who wrote Hamlet", "thanks", "kemon acho"):
        assert complexity.assess(text)["level"] == "simple", text
