"""Audit 2026-12-15: lean requests (slim.py), one step's deadline, and a pooled provider that keeps running out."""
import asyncio
import time

import httpx
import pytest
from openai import RateLimitError

from syrax import brains, slim
from syrax.agent import SyraxAgent


def tools():
    return SyraxAgent.model_fields["available_tools"].default_factory().to_params()


def names(ts):
    return [t["function"]["name"] for t in ts]


def ask(text):
    return [{"role": "system", "content": "persona"}, {"role": "user", "content": text}]


def test_no_tool_is_taken_away_and_the_manual_shrinks():
    full = tools()
    lean = slim.slim_tools(full, ask("What is 17 times 23?"))
    assert names(lean) == names(full)
    assert brains.count_tokens(lean) < 0.75 * brains.count_tokens(full)
    by = {t["function"]["name"]: t for t in lean}
    whole = {t["function"]["name"]: t for t in full}
    assert by["python_execute"] == whole["python_execute"] and by["str_replace_editor"] == whole["str_replace_editor"]
    assert by["release"] != whole["release"]
    # a compact manual keeps every parameter name and the required list: the call made from it is the same call
    assert set(by["release"]["function"]["parameters"]["properties"]) == set(whole["release"]["function"]["parameters"]["properties"])


def test_a_tool_the_request_names_or_the_task_used_keeps_its_manual():
    full = tools()
    whole = {t["function"]["name"]: t for t in full}
    by = {t["function"]["name"]: t for t in slim.slim_tools(full, ask("Use repo_map to find the module of the release tool"))}
    assert by["repo_map"] == whole["repo_map"] and by["release"] == whole["release"]
    msgs = ask("carry on") + [{"role": "assistant", "content": "", "tool_calls": [{"id": "1", "function": {"name": "skill_create", "arguments": "{}"}}]},
                              {"role": "tool", "content": "x", "tool_call_id": "1"}]
    by = {t["function"]["name"]: t for t in slim.slim_tools(full, msgs)}
    assert by["skill_create"] == whole["skill_create"]


def test_old_tool_results_are_shortened_only_in_a_long_conversation():
    long = "line of output " * 700
    msgs = ask("do the work")
    for i in range(14):
        msgs += [{"role": "assistant", "content": "", "tool_calls": [{"id": str(i), "function": {"name": "python_execute", "arguments": "{}"}}]},
                 {"role": "tool", "content": f"{i} {long}", "tool_call_id": str(i)}]
    assert slim.clear_old_results(msgs[:6]) == msgs[:6]  # short: untouched
    out = slim.clear_old_results(msgs)
    results = [m for m in out if m["role"] == "tool"]
    assert all(len(m["content"]) < 1500 and slim.CLEARED_NOTE in m["content"] for m in results[:-slim.KEEP_RESULTS])
    assert all(m["content"].endswith(long) for m in results[-slim.KEEP_RESULTS:])  # the newest stay whole
    assert msgs[3]["content"].endswith(long)  # the agent's own copy is not changed
    assert brains.count_tokens(out) < 0.8 * brains.count_tokens(msgs)


def test_one_step_has_a_deadline(monkeypatch):
    router = brains.BrainRouter.__new__(brains.BrainRouter)

    async def forever(*a, **k):
        await asyncio.sleep(60)

    monkeypatch.setattr(router, "_ask_tool", forever, raising=False)
    monkeypatch.setattr(brains, "STEP_DEADLINE_S", 0.2)
    started = time.monotonic()
    with pytest.raises(brains.BrainError, match="within"):
        asyncio.run(router.ask_tool([{"role": "user", "content": "hi"}]))
    assert time.monotonic() - started < 5


def test_a_pooled_provider_that_keeps_running_out_rests_longer():
    router = brains.BrainRouter.__new__(brains.BrainRouter)
    router.health, router.rate_streak = {}, {}

    class Store:
        def key(self, pid):
            return "k" * 20

    router.store = Store()
    pooled = next(pid for pid, p in brains.PROVIDERS.items() if p.pool)
    err = RateLimitError("rate limited", response=httpx.Response(429, request=httpx.Request("POST", "https://x.test")), body=None)
    rests = []
    for _ in range(4):
        router._penalize(pooled, err, "rate limited")
        rests.append(round(router.health[pooled].until - time.time()))
    assert rests == [15, 60, 300, 900]
    assert router.health[pooled].transient is False and "resting 15 min" in router.health[pooled].reason
