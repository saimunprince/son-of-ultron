"""brainuse.py (2026-12-24): what each brain did today is counted from the journal; what is left is never guessed."""

import time

import pytest

from syrax import brainuse
from syrax import journal as jmod
from syrax.journal import Journal
from syrax.selfmodel import SelfModel


@pytest.fixture
def j(tmp_path):
    journal = Journal(tmp_path / "j.db")
    yield journal
    journal.close()


def answered(j, provider, model, p=100, c=10, label=None):
    j.record_sync("brain.answered", {"event": "answered", "provider": provider, "label": label or provider.title(), "model": model,
                                     "prompt_tokens": p, "completion_tokens": c})


def away(j, provider, reason):
    j.record_sync("brain.failover", {"event": "failover", "provider": provider, "reason": reason})


def test_nothing_today_says_so(j):
    use = brainuse.compute(j)
    assert use["calls"] == 0 and use["providers"] == [] and "not reported by the providers" in use["note"]
    assert brainuse.render(use).startswith("No brain has answered yet today")


def test_answers_tokens_and_refusals_are_counted_per_brain(j):
    for _ in range(3):
        answered(j, "gemini", "flash-lite", label="Google Gemini")
    answered(j, "gemini", "flash", label="Google Gemini")
    answered(j, "groq", "llama", p=50, c=5)
    away(j, "groq", "rate limited")
    away(j, "groq", "HTTP 429: quota exceeded for today")
    away(j, "gemini", "HTTP 503: Error code: 503 - the model is currently experiencing high demand")
    away(j, "cerebras", "unreachable")
    use = brainuse.compute(j)
    assert (use["calls"], use["turned_away"]) == (5, 4)
    by = {r["id"]: r for r in use["providers"]}
    assert [r["id"] for r in use["providers"]][:2] == ["gemini", "groq"]  # most used first
    g = by["gemini"]
    assert g["calls"] == 4 and g["models"] == {"flash-lite": 3, "flash": 1} and list(g["models"])[0] == "flash-lite"
    assert (g["prompt_tokens"], g["completion_tokens"]) == (400, 40) and g["turned_away"] == {"provider error": 1}
    assert g["last_limit"] is None
    assert by["groq"]["turned_away"] == {"rate limited": 2} and by["groq"]["last_limit"] is not None
    assert by["cerebras"]["calls"] == 0 and by["cerebras"]["turned_away"] == {"unreachable": 1}
    text = brainuse.render(use)
    assert "5 requests answered, 4 turned away" in text and "- Google Gemini: 4 answered (flash-lite 3, flash 1); 440 tokens" in text
    assert "turned away: rate limited 2" in text


def test_only_today_counts(j, monkeypatch):
    now = time.time()
    monkeypatch.setattr(jmod, "_now", lambda: brainuse.day_start(now) - 60)  # a minute before local midnight
    answered(j, "gemini", "flash")
    away(j, "gemini", "rate limited")
    monkeypatch.setattr(jmod, "_now", lambda: now)
    answered(j, "gemini", "flash")
    use = brainuse.compute(j, now=now)
    assert use["calls"] == 1 and use["turned_away"] == 0 and use["day"] == time.strftime("%Y-%m-%d", time.localtime(now))


def test_a_resting_brain_is_named_with_the_routers_own_time(j):
    answered(j, "gemini", "flash")
    state = {"providers": [{"id": "gemini", "label": "Google Gemini", "status": "ready", "cooldown_s": 0},
                           {"id": "groq", "label": "Groq", "status": "cooldown", "cooldown_s": 1500},
                           {"id": "mistral", "label": "Mistral", "status": "no-key", "cooldown_s": 0}]}
    use = brainuse.compute(j, describe=lambda: state)
    by = {r["id"]: r for r in use["providers"]}
    assert by["gemini"]["status"] == "ready" and by["gemini"]["rests_s"] == 0
    assert by["groq"]["calls"] == 0 and by["groq"]["rests_s"] == 1500  # listed although it answered nothing today
    assert "mistral" not in by  # a brain that did nothing and rests from nothing is not a row
    assert "- Groq: 0 answered; rests 25 min more" in brainuse.render(use)


def test_a_broken_router_state_leaves_the_counts(j):
    answered(j, "gemini", "flash")

    def broken():
        raise RuntimeError("no router")

    use = brainuse.compute(j, describe=broken)
    assert use["calls"] == 1 and use["providers"][0]["status"] is None


@pytest.mark.parametrize("reason, cls", [
    ("rate limited", "rate limited"), ("HTTP 429", "rate limited"), ("RESOURCE_EXHAUSTED: quota", "rate limited"),
    ("HTTP 503: overloaded", "provider error"), ("timed out", "timed out"), ("unreachable", "unreachable"),
    ("HTTP 401: invalid api key", "key refused"), ("something new", "other"), (None, "other"),
])
def test_reasons_are_put_in_a_few_words(reason, cls):
    assert brainuse.reason_class(reason) == cls


def test_the_self_model_carries_it(j):
    answered(j, "gemini", "flash")
    away(j, "gemini", "rate limited")
    m = SelfModel(j)
    assert m.brain_use()["calls"] == 1
    assert m.snapshot("summary")["brain_use"]["providers"][0]["turned_away"] == {"rate limited": 1}
    out = m.snapshot("brains")["brains"]
    assert out["today"]["calls"] == 1 and "1 requests answered, 1 turned away" in out["today_summary"]
