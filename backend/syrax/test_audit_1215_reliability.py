"""Audit 2026-12-15, reliability: a journal query cannot hold the server, the documents publish weekly, and two failed
pushes in a row tell the human."""
import asyncio
import importlib
import threading
import time

import pytest

from syrax import journal_query, ledger
from syrax.devloop import DevLoop
from syrax.journal import Journal


def test_a_long_query_is_stopped_and_says_how_to_narrow_it(tmp_path):
    j = Journal(tmp_path / "j.db")
    endless = "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c) SELECT count(*) FROM c"
    started = time.monotonic()
    with pytest.raises(ValueError, match="was stopped"):
        journal_query.run_query(endless, path=j.path, limit_s=0.3)
    assert time.monotonic() - started < 5
    assert journal_query.run_query("SELECT 1 AS one", path=j.path) == '1 row(s)\n{"one": 1}'


def test_the_tool_runs_its_query_off_the_event_loop(tmp_path, monkeypatch):
    seen = {}

    def fake(sql, path=None, limit_s=None):
        seen["thread"] = threading.current_thread()
        return "0 rows"

    monkeypatch.setattr(journal_query, "run_query", fake)
    out = asyncio.run(journal_query.JournalQueryTool().execute(sql="SELECT 1"))
    assert out.output == "0 rows" and seen["thread"] is not threading.main_thread()


def test_documents_publish_weekly_unless_set(monkeypatch):
    monkeypatch.delenv("SYRAX_PUBLISH_EVERY_H", raising=False)
    assert ledger._every_s() == 7 * 86400
    monkeypatch.setenv("SYRAX_PUBLISH_EVERY_H", "24")
    assert ledger._every_s() == 86400
    monkeypatch.setenv("SYRAX_PUBLISH_EVERY_H", "soon")
    assert ledger._every_s() == 7 * 86400


def test_two_failed_pushes_in_a_row_raise_an_alert(tmp_path):
    j = Journal(tmp_path / "j.db")
    dl = DevLoop(j, root=tmp_path)
    rejected = {"ok": False, "output": "! [rejected] main -> main (fetch first)"}

    async def go():
        await j.record("push.failed", rejected)
        await dl._alert_unpushed(rejected)
        assert not [e for e in j.recent_events(50) if e["type"] == "alert.raised"]
        await j.record("push.failed", rejected)
        await dl._alert_unpushed(rejected)

    asyncio.run(go())
    alerts = [e for e in j.recent_events(50) if e["type"] == "alert.raised"]
    assert len(alerts) == 1 and "git pull --rebase" in alerts[0]["payload"]["detail"]


def test_a_failed_skill_is_a_failed_call():
    from syrax.skills import _result

    ok = {"name": "x", "version": 1, "status": "VERIFIED", "tests_passed": 2, "tests_failed": 0}
    bad = {**ok, "status": "FAILED", "tests_passed": 1, "tests_failed": 1, "evidence": {"stage": "test", "evidence": "boom"}}
    kept = {**ok, "status": "FAILED", "revision_failed": True, "tests_failed": 1, "live": {"version": 1}, "evidence": {"stage": "test", "evidence": "boom"}}
    assert _result(ok).output and not _result(ok).error
    assert "FAILED" in _result(bad).error and not _result(bad).output
    assert "revision FAILED" in _result(kept).error


def test_fitting_a_huge_history_is_fast_and_counts_once():
    from syrax import brains

    tool_text = " ".join(f"w{i % 700}" for i in range(1500))
    msgs = [{"role": "system", "content": "persona " * 300}, {"role": "user", "content": "improve the math skill"}]
    for i in range(60):
        msgs.append({"role": "assistant", "content": "", "tool_calls": [{"id": str(i), "function": {"name": "skill_create", "arguments": str(i)}}]})
        msgs.append({"role": "tool", "content": f"{i} {tool_text}", "tool_call_id": str(i)})
    tools = [{"type": "function", "function": {"name": f"tool_{i}", "description": "does math skill things " * 20}} for i in range(40)]
    brains.count_tokens(msgs)  # the first count tokenizes; the fit below must not tokenize it all again and again
    calls = []
    real = brains._count_text
    brains._count_text = lambda text: calls.append(len(text)) or real(text)
    try:
        started = time.monotonic()
        chosen = brains.select_tools(tools, msgs, 16000, 4096)
        fitted, completion = brains.fit_request(msgs, chosen, 16000, 4096)
        took = time.monotonic() - started
    finally:
        brains._count_text = real
    # before: the whole history was tokenized again after every dropped turn and clipped message, per candidate tool
    assert took < 5 and len(calls) < 400, (took, len(calls))
    assert brains.count_tokens(fitted) + brains.count_tokens(chosen) + completion <= 16000


def test_payment_required_rests_an_hour_for_a_keyed_brain(monkeypatch):
    import httpx
    from openai import APIStatusError

    from syrax import brains

    router = brains.BrainRouter.__new__(brains.BrainRouter)
    router.health = {}

    class Store:
        def key(self, pid):
            return "k" * 20 if pid == "cerebras" else ""

    router.store = Store()
    resp = httpx.Response(402, request=httpx.Request("POST", "https://x.test/v1/chat/completions"))
    err = APIStatusError("Payment required", response=resp, body=None)
    router._penalize("cerebras", err, "HTTP 402")
    assert router.health["cerebras"].until - time.time() > 3000 and "payment required" in router.health["cerebras"].reason
    router._penalize("pollinations", err, "HTTP 402")
    assert router.health["pollinations"].until - time.time() < 120
