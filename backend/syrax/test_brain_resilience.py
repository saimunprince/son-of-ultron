"""Audit 2026-12-24: what the router does when brains fail, across calls and across a restart. The retry after a 5xx
went to the stored model while it cooled down; cooldowns were lost at a restart; nothing counted failures over time
(the circuit breaker); and nothing bounded the rounds of one step but the clock."""

import asyncio
import json
import time

import httpx
import pytest
from openai import APIStatusError, AuthenticationError, InternalServerError, RateLimitError
from openai.types.chat import ChatCompletionMessage

from syrax import brains
from syrax.brains import BrainError, BrainRouter, BrainStore, Health, Provider


def _error(cls, status, text="x", headers=None):
    resp = httpx.Response(status, request=httpx.Request("POST", "https://x/v1/chat/completions"), json={"error": {"message": text}},
                          headers=headers or {})
    return cls(text, response=resp, body={"error": {"message": text}})


@pytest.fixture
def router(monkeypatch, tmp_path):
    providers = {
        "pooled": Provider(id="pooled", label="Pooled", base_url="https://x/v1", tier="free", default_model="m-lite", pool=True),
        "plain": Provider(id="plain", label="Plain", base_url="https://y/v1", tier="free", default_model="p1"),
    }
    monkeypatch.setattr(brains, "BRAINS_FILE", tmp_path / "brains.json")
    monkeypatch.setattr(brains, "PROVIDERS", providers)
    monkeypatch.setattr(brains, "DEFAULT_ORDER", ["pooled", "plain"])
    r = BrainRouter(BrainStore(order=["pooled", "plain"], settings={"pooled": {"api_key": "k"}, "plain": {"api_key": "k"}}))
    r.calls = []
    r.script = {}  # provider -> list of outcomes, one per call: an exception to raise, or None to answer

    async def fake_call(pid, messages, tools, tool_choice, images, model=None, extra=None):
        chosen = model or r.store.model(pid)
        r.last_model[pid] = chosen
        r.calls.append((pid, chosen))
        queue = r.script.get(pid) or []
        outcome = queue.pop(0) if queue else None
        if callable(outcome):
            outcome = outcome()
        if isinstance(outcome, Exception):
            raise outcome
        return ChatCompletionMessage(role="assistant", content=f"{pid}/{chosen}")

    async def fake_list(pid, key=None):
        return ["m-lite", "m-other", "m-pro"]

    monkeypatch.setattr(r, "_call", fake_call)
    monkeypatch.setattr(r, "list_models", fake_list)
    r.seen = []

    async def listener(event):
        r.seen.append(event)

    r.listeners.add(listener)
    return r


def ask(r):
    return asyncio.run(r.ask_tool(messages=[{"role": "user", "content": "hi"}]))


def test_the_retry_after_a_5xx_keeps_the_pool_model_while_the_stored_one_cools(router, monkeypatch):
    """The reported bug: the retry omitted model=_model_for(pid), so it went to the stored model, the one out of quota."""
    async def no_sleep(_):
        return None

    monkeypatch.setattr(brains.asyncio, "sleep", no_sleep)
    router.model_cooldown[("pooled", "m-lite")] = time.time() + 600  # the chosen model is out of quota
    router.pool_used["pooled"] = "m-pro"  # and this one answered last
    router.script["pooled"] = [_error(InternalServerError, 502, "bad gateway")]
    assert ask(router).content == "pooled/m-pro"
    assert router.calls == [("pooled", "m-pro"), ("pooled", "m-pro")]
