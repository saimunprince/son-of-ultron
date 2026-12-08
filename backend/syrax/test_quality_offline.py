"""Live 2026-12-06: no internet and Ollama down; the daily quality case reached no brain, waited out its 240 s and was
scored a failure. A case that reached no brain stops the run and nothing is scored."""

import asyncio
from types import SimpleNamespace

import pytest

from syrax import quality
from syrax.journal import Journal


def ev(type_, reason=None):
    return {"type": type_, "payload": {"reason": reason} if reason else {}}


def test_offline_is_every_brain_unreachable_and_none_answered():
    down = [ev("brain.failover", "unreachable") for _ in range(5)]
    assert quality.offline(down)
    assert not quality.offline(down + [ev("brain.answered")])
    assert not quality.offline([ev("brain.failover", "unreachable"), ev("brain.failover", "rate limited")])
    assert not quality.offline([ev("brain.failover", "unreachable")])


def test_an_offline_case_stops_the_run_and_scores_nothing(tmp_path, monkeypatch):
    j = Journal(tmp_path / "j.db")
    tid = j.start_task_sync("case")
    for _ in range(5):
        j.record_sync("brain.failover", {"event": "failover", "provider": "x", "reason": "unreachable"}, task_id=tid)
    core = SimpleNamespace(journal=j, busy=False, agent=None)
    runner = quality.QualityRunner(core, journal=j, workspace=tmp_path / "ws")
    ran = []

    async def fake_case(case, env):
        ran.append(case["id"])
        return {"id": case["id"], "ok": False, "task_id": tid, "ms": 240000, "brains": [], "checks": []}

    monkeypatch.setattr(runner, "run_case", fake_case)
    monkeypatch.setattr(runner, "env", lambda: {})
    cases = [{"id": "a", "checks": []}, {"id": "b", "checks": []}]
    with pytest.raises(quality.QualityOffline):
        asyncio.run(runner.run(cases=cases))
    assert ran == ["a"] and j.quality_runs(limit=5) == []
    assert j.events_of_type("quality.cancelled", limit=5)[0]["payload"]["pending"] == ["a", "b"]
