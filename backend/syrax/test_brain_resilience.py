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


def only_plain(router):
    router.store.settings["pooled"]["enabled"] = False


def expire(router, pid="plain"):
    """Let the cooldown (and the circuit's open time) end without waiting for it."""
    router.health[pid].until = 0.0
    router.circuits[pid].until = 0.0


def fails(router):
    with pytest.raises(BrainError):
        ask(router)


def circuit_events(router):
    return [(e["from"], e["to"]) for e in router.seen if e.get("event") == "circuit"]


def unreachable():
    from openai import APIConnectionError

    return APIConnectionError(request=httpx.Request("POST", "https://y/v1/chat/completions"))


def test_the_circuit_opens_after_failures_in_a_row_and_a_trial_call_closes_it(router):
    only_plain(router)
    router.script["plain"] = [unreachable() for _ in range(3)]
    for i in range(3):
        assert router.circuit_state("plain") == "closed"
        fails(router)
        if i < 2:
            expire(router)
    assert router.circuit_state("plain") == "open" and circuit_events(router) == [("closed", "open")]
    opened = [e for e in router.seen if e.get("event") == "circuit"][0]
    assert opened["provider"] == "plain" and opened["why"] == "3 failures in a row (the last: unreachable)"
    assert 55 <= opened["open_s"] <= 60  # the cooldown an unreachable brain earns anyway: the open time is not a new number
    assert not router.usable("plain")[0] and router.describe()["providers"][1]["circuit"] == "open"
    before = len(router.calls)
    fails(router)  # open: the brain is skipped, as any brain in cooldown is
    assert len(router.calls) == before
    expire(router)
    assert router.circuit_state("plain") == "half_open"
    assert ask(router).content == "plain/p1"  # the one trial call
    assert router.circuit_state("plain") == "closed"
    assert circuit_events(router) == [("closed", "open"), ("open", "half_open"), ("half_open", "closed")]


def test_a_failed_trial_call_opens_the_circuit_for_longer_each_time_up_to_the_cap(router):
    only_plain(router)
    router.script["plain"] = [unreachable() for _ in range(12)]
    rests = []
    for _ in range(11):
        fails(router)
        rests.append(round(router.health["plain"].until - time.time()))
        expire(router)
    # 60 s three times (closed), then doubled per failed trial, capped at an hour
    assert rests[:3] == [60, 60, 60] and rests[3:9] == [120, 240, 480, 960, 1920, 3600] and rests[9:] == [3600, 3600]
    assert "it failed again when tried: resting 60 min" in router.health["plain"].reason
    assert circuit_events(router)[:5] == [("closed", "open"), ("open", "half_open"), ("half_open", "open"), ("open", "half_open"), ("half_open", "open")]
    assert router.circuits["plain"].reopens == 8


def test_the_hour_for_a_bad_key_is_never_shortened_or_lengthened(router):
    only_plain(router)
    router.script["plain"] = [_error(AuthenticationError, 401, "bad key") for _ in range(5)]
    for _ in range(5):
        fails(router)
        assert 3590 <= router.health["plain"].until - time.time() <= 3600
        expire(router)
    assert router.health["plain"].failure == "auth_payment"


def test_the_circuit_opens_on_a_failure_share_of_the_last_calls(router):
    only_plain(router)
    for i in range(7):  # fail, answer, fail, answer, ...: never three in a row
        router.script["plain"] = [unreachable()] if i % 2 == 0 else []
        if i % 2 == 0:
            fails(router)
        else:
            ask(router)
        if i < 6:
            assert router.circuit_state("plain") == "closed"
            expire(router)
    opened = [e for e in router.seen if e.get("event") == "circuit"]
    assert [e["why"] for e in opened] == ["4 of its last 7 calls failed (the last: unreachable)"]


def test_a_failure_that_is_the_requests_own_fault_is_not_counted(router):
    from openai import BadRequestError

    only_plain(router)
    router.script["plain"] = [_error(BadRequestError, 400, "unsupported value") for _ in range(4)]
    for _ in range(4):
        fails(router)
        expire(router)
    assert router.circuit_state("plain") == "closed" and circuit_events(router) == []
    assert [e["class"] for e in router.seen if e.get("event") == "failover"] == ["bad_request"] * 4


def test_only_one_trial_call_is_let_through_at_a_time(router):
    only_plain(router)
    router.circuits["plain"].state = "half_open"
    router.circuits["plain"].trial = time.time()  # another task's trial call is under way
    with pytest.raises(BrainError) as e:
        ask(router)
    assert "trial call" in str(e.value) and router.calls == []
    router.circuits["plain"].trial = 0.0
    assert ask(router).content == "plain/p1" and router.circuit_state("plain") == "closed"


def test_the_switch_leaves_only_the_cooldowns(router, monkeypatch):
    monkeypatch.setenv("SYRAX_CIRCUIT", "0")
    only_plain(router)
    router.script["plain"] = [unreachable() for _ in range(5)]
    for _ in range(5):
        fails(router)
        assert round(router.health["plain"].until - time.time()) == 60
        expire(router)
    assert circuit_events(router) == []


def test_one_step_makes_a_bounded_number_of_rounds_whatever_the_cooldowns(router, monkeypatch):
    """A brain that is back after a twentieth of a second and fails again was waited for until the pause budget
    (180 s) ran out: hundreds of rounds. The rounds have a bound of their own now."""
    only_plain(router)

    def rounds(pause_rounds):
        monkeypatch.setattr(brains, "PAUSE_ROUNDS_MAX", pause_rounds)
        router.calls.clear()
        router.health["plain"], router.circuits["plain"] = Health(), brains.Circuit()
        router.script["plain"] = [_error(RateLimitError, 429, "slow down", {"retry-after": "0.05"}) for _ in range(50)]
        fails(router)
        return len(router.calls)

    monkeypatch.setenv("SYRAX_CIRCUIT", "0")  # the cooldown stays a twentieth of a second: the worst case for the loop
    none = rounds(0)
    assert none <= brains.ATTEMPTS_MAX
    assert rounds(2) == none + 2 and rounds(2) <= brains.ATTEMPTS_MAX + 2


def test_a_failover_carries_its_class_and_old_reasons_are_classed_from_their_words(router, monkeypatch):
    only_plain(router)
    monkeypatch.setattr(brains, "BRAIN_PAUSE_S", 0.0)  # no wait for it to come back: the failure is what is looked at
    router.script["plain"] = [_error(RateLimitError, 429, "slow down", {"retry-after": "600"})]
    fails(router)
    assert [e["class"] for e in router.seen if e.get("event") == "failover"] == ["rate_limit"]
    for reason, cls in [("rate limited", "rate_limit"), ("invalid API key", "auth_payment"), ("key not allowed (403)", "auth_payment"),
                        ("HTTP 402: Payment Required (payment required: resting an hour; the key's account needs attention)", "auth_payment"),
                        ("HTTP 503: overloaded", "server"), ("timed out", "timeout"), ("unreachable", "unreachable"),
                        ("model not found", "not_found"), ("empty response (token budget spent on reasoning)", "bad_output"),
                        ("the reply repeats itself in a loop", "bad_output"), ("HTTP 400: bad tool schema", "bad_request"),
                        ("request too large for this brain even after trimming: system prompt + tools + latest turn ≈ 9000 tokens, limit 8000", "too_large"),
                        ("something else", "other")]:
        assert brains.failure_class(None, reason) == cls, reason
        assert cls in brains.FAILURE_CLASSES


# ——— health that survives a restart ———

def restarted(router):
    return BrainRouter(router.store, persist=True)


def test_a_cooldown_and_its_circuit_survive_a_restart(router, tmp_path):
    only_plain(router)
    router.persist = True
    router.script["plain"] = [_error(APIStatusError, 402, "payment required") for _ in range(3)]
    for i in range(3):
        fails(router)
        if i < 2:
            expire(router)
    path = brains.health_file()
    assert path == tmp_path / "brain_health.json" and oct(path.stat().st_mode & 0o777) == "0o600"
    saved = json.loads(path.read_text())
    assert saved["providers"]["plain"]["class"] == "auth_payment" and saved["providers"]["plain"]["model"] == "p1"
    assert saved["circuits"] == {"plain": {"state": "open", "until": saved["providers"]["plain"]["until"], "reopens": 0}}
    again = restarted(router)
    ok, why = again.usable("plain")
    assert not ok and "payment required" in why and again.circuit_state("plain") == "open"
    assert 3590 <= again.health["plain"].until - time.time() <= 3600.1 and again.health["plain"].failure == "auth_payment"
    assert again.usable("pooled") == (False, "disabled") and again.health["pooled"].until == 0.0


def test_what_has_passed_or_changed_is_not_restored(router):
    router.persist = True
    now = time.time()
    brains.health_file().write_text(json.dumps({
        "providers": {"plain": {"until": now - 5, "reason": "rate limited", "class": "rate_limit", "transient": True, "model": "p1"},
                      "pooled": {"until": now + 600, "reason": "invalid API key", "class": "auth_payment", "transient": False, "model": "an-older-model"},
                      "gone": {"until": now + 600, "reason": "x", "model": "m"}},
        "models": [["pooled", "m-lite", now + 300], ["pooled", "m-pro", now - 1]],
        "circuits": {"plain": {"state": "open", "until": now - 5, "reopens": 2}},
    }))
    again = restarted(router)
    assert again.usable("plain") == (True, "ready") and again.circuit_state("plain") == "closed"  # its time has passed
    assert again.usable("pooled") == (True, "ready")  # the owner chose another model since: a new chance
    assert again.model_cooldown == {("pooled", "m-lite"): pytest.approx(now + 300, abs=1)}
    brains.health_file().write_text("{not json")
    assert restarted(router).usable("plain") == (True, "ready")  # an unreadable file starts clean, it never stops the start


def test_an_answer_and_a_new_key_clear_what_was_kept(router):
    only_plain(router)
    router.persist = True
    router.script["plain"] = [unreachable()]
    fails(router)
    assert "plain" in json.loads(brains.health_file().read_text())["providers"]
    expire(router)
    ask(router)
    assert json.loads(brains.health_file().read_text())["providers"] == {}
    router.script["plain"] = [_error(AuthenticationError, 401, "bad key")]
    fails(router)
    router.update({"plain": {"api_key": "a-new-key"}}, None)
    assert json.loads(brains.health_file().read_text())["providers"] == {} and restarted(router).usable("plain")[0]


def test_a_router_built_by_hand_keeps_nothing_on_disk_and_the_switch_does_the_same(router, monkeypatch):
    only_plain(router)
    router.script["plain"] = [unreachable()]
    fails(router)
    assert not brains.health_file().exists()
    monkeypatch.setenv("SYRAX_BRAIN_HEALTH", "0")
    assert BrainRouter(router.store, persist=True).persist is False


# ——— one call, bounded as a whole (review.review and the BRAIN panel's test call _call outside any step) ———

def test_a_call_made_outside_a_step_is_given_up_after_its_own_deadline(monkeypatch, tmp_path):
    providers = {"slow": Provider(id="slow", label="Slow", base_url="https://z/v1", tier="free", default_model="s", timeout=0.05)}
    monkeypatch.setattr(brains, "BRAINS_FILE", tmp_path / "brains.json")
    monkeypatch.setattr(brains, "PROVIDERS", providers)
    monkeypatch.setattr(brains, "CALL_MARGIN_S", 0.05)
    r = BrainRouter(BrainStore(order=["slow"], settings={"slow": {"api_key": "k"}}))

    async def trickle(*args, **kwargs):  # a server that keeps the connection busy: the client's per-phase time-out never fires
        await asyncio.sleep(30)

    monkeypatch.setattr(r, "_request", trickle)
    started = time.monotonic()
    with pytest.raises(BrainError) as e:
        asyncio.run(r._call("slow", [{"role": "user", "content": "review this"}], None, "none", images=False))
    assert "timed out" in str(e.value) and time.monotonic() - started < 5
    assert brains.failure_class(e.value) == "timeout"


def test_a_price_is_only_what_the_owner_wrote_down(router):
    assert router.store.price("plain") is None
    router.update({"plain": {"price": {"input_per_mtok": 0.5, "output_per_mtok": "1.5"}}}, None)
    assert router.store.price("plain") == {"input_per_mtok": 0.5, "output_per_mtok": 1.5, "currency": "USD"}
    assert BrainStore.load().price("plain") == router.store.price("plain")
    router.update({"plain": {"price": {"input_per_mtok": -1, "output_per_mtok": 1}}}, None)
    assert router.store.price("plain") is None
    assert router.tool_capable("plain") and not router.plain_chat_only("plain")


def test_a_change_of_circuit_state_is_journaled_as_a_brain_event():
    from syrax.core import _journal_type

    assert _journal_type({"type": "brain", "event": "circuit", "provider": "plain", "from": "closed", "to": "open"}) == "brain.circuit"
    assert _journal_type({"type": "brain", "event": "failover"}) == "brain.failover"
