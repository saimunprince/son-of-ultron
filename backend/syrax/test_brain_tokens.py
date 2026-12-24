"""Audit 2026-12-24: the provider's usage numbers were kept as two in-memory totals and never journaled. Every brain
is reached through the same OpenAI-compatible call, so there is one place where usage is read; these tests feed it
the shapes the providers answer with (no network: the client is a stand-in)."""

import asyncio

import pytest
from openai.types.chat import ChatCompletion

from syrax import brains
from syrax.brains import BrainRouter, BrainStore, Provider


def completion(usage=None, content="ok", finish="stop"):
    body = {"id": "x", "object": "chat.completion", "created": 1, "model": "m",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": finish}]}
    if usage is not None:
        body["usage"] = usage
    return ChatCompletion.model_validate(body)


class FakeClient:
    def __init__(self, replies):
        self.replies = replies
        self.chat = self
        self.completions = self

    async def create(self, **params):
        return self.replies.pop(0)

    async def close(self):
        return None


@pytest.fixture
def router(monkeypatch, tmp_path):
    providers = {
        "cloud": Provider(id="cloud", label="Cloud", base_url="https://x/v1", tier="free", default_model="c1"),
        "small": Provider(id="small", label="Small", base_url="https://y/v1", tier="local", default_model="s1", key_required=False,
                          max_request_tokens=4096),
    }
    monkeypatch.setattr(brains, "BRAINS_FILE", tmp_path / "brains.json")
    monkeypatch.setattr(brains, "PROVIDERS", providers)
    monkeypatch.setattr(brains, "DEFAULT_ORDER", ["cloud", "small"])
    r = BrainRouter(BrainStore(order=["cloud", "small"], settings={"cloud": {"api_key": "k"}}))
    r.replies = {"cloud": [], "small": []}
    monkeypatch.setattr(r, "_client", lambda pid, key=None: FakeClient(r.replies[pid]))
    r.seen = []

    async def listener(event):
        r.seen.append(event)

    r.listeners.add(listener)
    return r


def ask(r):
    return asyncio.run(r.ask_tool(messages=[{"role": "user", "content": "hi"}]))


def answered(r):
    return [e for e in r.seen if e.get("event") == "answered"][-1]


# what each provider's OpenAI-compatible endpoint puts in `usage`
OPENAI = {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150,
          "prompt_tokens_details": {"cached_tokens": 64, "audio_tokens": 0},
          "completion_tokens_details": {"reasoning_tokens": 12, "audio_tokens": 0}}
GEMINI = {"prompt_tokens": 9, "completion_tokens": 4, "total_tokens": 13}
ANTHROPIC = {"prompt_tokens": 25, "completion_tokens": 11, "total_tokens": 36}
GROQ = {"prompt_tokens": 50, "completion_tokens": 7, "total_tokens": 57, "queue_time": 0.01, "prompt_time": 0.002, "total_time": 0.05}
OLLAMA = {"prompt_tokens": 31, "completion_tokens": 5, "total_tokens": 36}


@pytest.mark.parametrize("usage,expected", [
    (OPENAI, {"usage": "provider", "prompt_tokens": 120, "completion_tokens": 30, "cached_tokens": 64, "reasoning_tokens": 12}),
    (GEMINI, {"usage": "provider", "prompt_tokens": 9, "completion_tokens": 4}),
    (ANTHROPIC, {"usage": "provider", "prompt_tokens": 25, "completion_tokens": 11}),
    (GROQ, {"usage": "provider", "prompt_tokens": 50, "completion_tokens": 7}),
    (OLLAMA, {"usage": "provider", "prompt_tokens": 31, "completion_tokens": 5}),
])
def test_the_answer_carries_the_tokens_exactly_as_the_provider_reported_them(router, usage, expected):
    router.replies["cloud"] = [completion(usage)]
    ask(router)
    e = answered(router)
    assert {k: e[k] for k in e if k.endswith("_tokens") or k == "usage"} == expected
    assert e["provider"] == "cloud" and e["model"] == "c1" and isinstance(e["ms"], int)
    assert (router.total_input_tokens, router.total_completion_tokens) == (usage["prompt_tokens"], usage["completion_tokens"])


@pytest.mark.parametrize("usage", [None, {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}])
def test_a_provider_that_reports_no_usage_gets_no_silent_estimate(router, usage):
    """Pollinations' anonymous tier: no usage block, or one of zeros. The request was never counted, so nothing is."""
    router.replies["cloud"] = [completion(usage)]
    ask(router)
    e = answered(router)
    assert (e["usage"], e["prompt_tokens"], e["completion_tokens"]) == ("none", None, None)


def test_an_estimate_is_recorded_only_where_the_counter_already_ran_and_says_so(router):
    router.store.get("cloud")["enabled"] = False  # the brain with a request limit: fit_request counted the request
    router.replies["small"] = [completion(None)]
    ask(router)
    e = answered(router)
    assert e["usage"] == "estimated" and e["completion_tokens"] is None
    assert e["prompt_tokens"] == brains.count_tokens([{"role": "user", "content": "hi"}]) + brains.count_tokens([])
    router.replies["small"] = [completion(OLLAMA)]  # when the provider does report, its numbers win
    ask(router)
    assert (answered(router)["usage"], answered(router)["prompt_tokens"]) == ("provider", 31)


def test_a_reply_thrown_away_is_counted_apart_from_the_answer(router):
    """An empty reply is retried once on the same brain: its tokens were spent, and are not the answer's."""
    router.replies["cloud"] = [completion({"prompt_tokens": 40, "completion_tokens": 8, "total_tokens": 48}, content=None), completion(GEMINI)]
    ask(router)
    e = answered(router)
    assert (e["prompt_tokens"], e["completion_tokens"]) == (9, 4)
    assert (e["discarded_responses"], e["discarded_prompt_tokens"], e["discarded_completion_tokens"]) == (1, 40, 8)


def test_a_call_outside_a_step_collects_nothing(router):
    router.replies["cloud"] = [completion(GEMINI)]
    msg = asyncio.run(router._call("cloud", [{"role": "user", "content": "hi"}], None, "none", images=False))
    assert msg.content == "ok" and brains._SPENT.get() is None


def test_usage_of_reads_only_what_is_there():
    assert brains.usage_of(completion(None)) is None
    assert brains.usage_of(completion({"prompt_tokens": 5, "completion_tokens": 0, "total_tokens": 5})) == {"prompt_tokens": 5, "completion_tokens": 0}
    assert brains.accounting([]) == {"usage": "none", "prompt_tokens": None, "completion_tokens": None}
