"""Execution safety (audit 2026-12-24): the idempotency key of a send in its normal form, and one bound on every
tool call."""

import asyncio

import pytest
from app.tool.base import BaseTool, ToolResult

from syrax import agent as agent_mod, core as core_mod, intent, permissions as P
from syrax.agent import SyraxAgent, bounded_text, tool_limit
from syrax.journal import get_journal
from syrax.test_bridge import call, reply, script  # noqa: F401
from syrax.tool_error import tool_error_class

HELLO = {"to": "rahim@example.com", "text": "the build is green"}


def test_the_reported_hole_the_exact_key_took_the_same_send_for_another():
    spaced = {"text": "the build  is green ", "to": " Rahim@Example.com"}
    assert intent.exact_hash(HELLO) != intent.exact_hash(spaced)  # the key as it was: whitespace made a new send of it
    assert intent.exact_hash(HELLO) == intent.exact_hash({"text": HELLO["text"], "to": HELLO["to"]})  # key order never did
    assert intent.args_hash(HELLO) == intent.args_hash(spaced)  # the key now


def test_the_normal_form_strips_collapses_and_lowers_only_an_address():
    assert intent.normal({"To": " A@B.com ", "text": " Hello\n\n World ", "n": 5, "cc": ["X@y.z", " q@R.s "], "deep": {"email": "E@F.g", "body": "Keep  Case"}}) == {
        "To": "a@b.com", "text": "Hello World", "n": 5, "cc": ["x@y.z", "q@r.s"], "deep": {"email": "e@f.g", "body": "Keep Case"}}
    assert intent.args_hash({"text": "Yes"}) != intent.args_hash({"text": "YES"})  # the case of a message is part of it
    assert intent.args_hash({"amount": 5}) != intent.args_hash({"amount": 50})
    assert intent.args_hash(None) == intent.args_hash({}) and len(intent.args_hash(HELLO)) == intent.HASH_HEX
    # arguments already in the normal form hash as they did before the change: the journal's older rows still match
    assert intent.args_hash(HELLO) == intent.exact_hash(HELLO)
    assert intent.entry("notify", {"text": " hi "}, 3) == {"tool": "notify", "args_hash": intent.args_hash({"text": "hi"}), "summary": "notify: hi", "step": 3}


def test_a_row_recorded_under_the_old_key_still_holds_its_own_retry():
    odd = {"to": "Rahim@Example.com", "text": "ship  it"}  # an older row: its key was taken from the arguments as written
    old = {"tool": "notify", "args_hash": intent.exact_hash(odd), "summary": "notify: ship  it", "step": 2, "done": False}
    ledger = {intent.key("notify", old["args_hash"]): old}
    assert intent.args_hash(odd) != old["args_hash"]
    assert intent.held(ledger, "notify", odd) is old  # the same arguments again: found under the old key
    assert intent.held(ledger, "notify", {"to": "rahim@example.com", "text": "ship it"}) is None  # the old key never matched this one
    assert intent.held(ledger, "mail", odd) is None and intent.held({}, "notify", odd) is None
    new = {"tool": "notify", "args_hash": intent.args_hash(odd), "step": 5, "done": True}
    both = {**ledger, intent.key("notify", new["args_hash"]): new}
    assert intent.held(both, "notify", odd) is old  # one still not done comes first
    old["done"] = True
    assert intent.held(both, "notify", odd) is new


SENT: list = []


class Notify(BaseTool):
    """A send that reaches the other side and then never answers."""

    name: str = "notify"
    description: str = "sends a message"
    parameters: dict = {"type": "object", "properties": {"to": {"type": "string"}, "text": {"type": "string"}}}

    async def execute(self, to: str = "", text: str = "") -> ToolResult:
        SENT.append((to, text))
        await asyncio.sleep(5)
        return ToolResult(output="sent")


class Lookup(BaseTool):
    name: str = "lookup"
    description: str = "reads something slowly"
    parameters: dict = {"type": "object", "properties": {"q": {"type": "string"}}}

    async def execute(self, q: str = "") -> ToolResult:
        await asyncio.sleep(5)
        return ToolResult(output="found")


@pytest.fixture
def slow(script, monkeypatch):
    orig_create = SyraxAgent.create.__func__

    async def create(cls, **kw):
        agent = await orig_create(cls, **kw)
        agent.available_tools.add_tools(Notify(), Lookup())
        return agent

    monkeypatch.setattr(SyraxAgent, "create", classmethod(create))
    monkeypatch.setitem(agent_mod.TOOL_TIMEOUTS, "notify", 0.2)
    monkeypatch.setitem(agent_mod.TOOL_TIMEOUTS, "lookup", 0.2)
    P.declare("notify", P.EXTERNAL_WRITE)
    P.declare("lookup", P.READ_ONLY)
    SENT.clear()
    yield script
    P.undeclare("notify")
    P.undeclare("lookup")


def run(text):
    core = core_mod.get_core()
    side = []

    async def yes(e):  # the human at the console: a send is asked for once, and allowed
        if e.get("type") == "ask":
            side.append(asyncio.create_task(core.answer("yes")))

    core.observers.append(yes)

    async def go():
        tid = await core.submit(text, said=text, session_id=None, kind="conversation")
        await asyncio.wait_for(core.wait(), 60)
        return tid

    try:
        tid = asyncio.run(go())
    finally:
        core.observers.remove(yes)
    return get_journal().events(tid, 500)


def of(evs, kind):
    return [e["payload"] for e in evs if e["type"] == kind]


def test_a_slow_tool_is_abandoned_at_its_bound_and_a_send_stays_uncertain_under_other_whitespace(slow):
    again = {"to": " Rahim@example.com", "text": "the build is  green "}  # the same send, written another way
    slow.queue = [call("notify", HELLO, cid="first"), call("python_execute", {"code": "print('checking')"}, cid="mid"),
                  call("notify", again, cid="again"), reply("It may already have gone out; I did not send it again.")]
    evs = run("send rahim@example.com the build is green with notify")
    assert SENT == [(HELLO["to"], HELLO["text"])]  # once: the second was held, though its arguments differ in whitespace and case
    first, second = [p for p in of(evs, "tool.failed") if p["name"] == "notify"]
    assert first["error_class"] == "timeout" and first["output"].startswith("Error: notify did not answer within 0.2 s")
    assert "MAY have taken effect" in first["output"] and "do not repeat it blindly" in first["output"]
    assert second["refused"] is True and "may already have gone out" in second["output"]
    (unsure,) = of(evs, "intent.uncertain")
    assert unsure["why"] == "timed out" and unsure["args_hash"] == intent.args_hash(HELLO) == intent.args_hash(again)
    assert of(evs, "intent.done") == [] and len(of(evs, "intent.recorded")) == 1 and len(of(evs, "intent.refused")) == 1
    assert of(evs, "task.completed")  # the bound freed the agent: the task went on and ended


def test_a_slow_reading_tool_says_nothing_was_changed(slow):
    slow.queue = [call("lookup", {"q": "x"}), reply("The lookup did not answer.")]
    evs = run("look x up")
    (failed,) = of(evs, "tool.failed")
    assert failed["error_class"] == "timeout" and "It only reads, so nothing was changed" in failed["output"] and "MAY" not in failed["output"]
    assert of(evs, "task.completed")[0]["certainty"]["level"] == "low"


def test_the_table_never_bounds_a_tool_below_its_own_limit():
    from syrax import selfedit, skills, versions

    assert tool_limit("notes") == tool_limit("mail") == tool_limit("str_replace_editor") == agent_mod.TOOL_TIMEOUT_S == 120
    assert tool_limit("python_execute") >= 600 + 30  # tools.PythonExecute: at most 600 s of code, 30 s to start its worker
    assert tool_limit("apply_patch") > selfedit.TEST_TIMEOUT_S and tool_limit("skill_test") > skills.TEST_TIMEOUT_S
    assert tool_limit("experiment") >= versions.TEST_TIMEOUT_S + 600 and tool_limit("compare_versions") >= versions.TEST_TIMEOUT_S + 600
    assert tool_limit("release") is None and tool_limit("ask_human") is None and tool_limit("quality") is None
    P.declare("my_skill", P.READ_ONLY)
    try:
        assert tool_limit("my_skill") == agent_mod.SKILL_TIMEOUT_S >= skills.SKILL_CALL_TIMEOUT_S + skills.SKILL_START_TIMEOUT_S
    finally:
        P.undeclare("my_skill")
    assert all(v is None or v >= agent_mod.TOOL_TIMEOUT_S for v in agent_mod.TOOL_TIMEOUTS.values())
    assert agent_mod.OWN_TIMEOUT_TOOLS - {"str_replace_editor"} <= set(agent_mod.TOOL_TIMEOUTS)  # each tool with a limit of its own is in the table


def test_the_bounds_text_is_a_timeout_and_keeps_a_send_uncertain():
    act = bounded_text("mail", {"action": "send", "to": "a@b.c"}, 120)
    read = bounded_text("recall", {"query": "x"}, 120)
    write = bounded_text("str_replace_editor", {"command": "create", "path": "/tmp/x", "file_text": "x"}, 120)
    view = bounded_text("str_replace_editor", {"command": "view", "path": "/tmp/x"}, 120)
    for text in (act, read, write, view):
        assert tool_error_class("x", text) == "timeout" and intent.uncertain(text) == "timed out" and text.startswith("Error: ")
    assert "MAY have taken effect" in act and "MAY have taken effect" in write
    assert "nothing was changed" in read and "nothing was changed" in view
    assert not intent.NEVER_LEFT.search(act)  # nothing in it says the send did not leave
