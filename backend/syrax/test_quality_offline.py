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


def test_a_case_lost_to_the_providers_is_infra_and_a_wrong_answer_is_not():
    fails = [ev("brain.failover", "rate limited") for _ in range(4)]
    timed_out = {"status": "CANCELLED", "error": "the quality case ran out of time (420 s)"}
    assert "failed over" in quality.infra(timed_out, fails + [ev("brain.answered")] * 2)
    assert quality.infra(timed_out, fails[:2] + [ev("brain.answered")]) is None  # too few failovers: SYRAX was slow
    assert quality.infra(timed_out, fails + [ev("brain.answered")] * 9) is None  # the brains answered: SYRAX was slow
    assert quality.infra({"status": "FAILED", "error": "All brains failed: x"}, []) == "no brain answered"
    assert quality.infra({"status": "SUCCESS", "error": None}, fails) is None  # answered wrongly: a failure


def test_infra_cases_are_listed_and_not_scored(tmp_path, monkeypatch):
    j = Journal(tmp_path / "j.db")
    core = SimpleNamespace(journal=j, busy=False, agent=None)
    runner = quality.QualityRunner(core, journal=j, workspace=tmp_path / "ws")
    outcome = {"a": {"ok": True}, "b": {"ok": False}, "c": {"ok": False, "infra": "no brain answered"}}

    async def fake_case(case, env):
        return {"id": case["id"], "task_id": None, "ms": 1, "brains": ["x"], "checks": [], **outcome[case["id"]]}

    monkeypatch.setattr(runner, "run_case", fake_case)
    monkeypatch.setattr(runner, "env", lambda: {})
    row = asyncio.run(runner.run(cases=[{"id": i, "checks": []} for i in "abc"]))
    assert row["pass_rate"] == 50.0 and len(row["results"]) == 3
    text = quality.format_report(row)
    assert "(1/2)" in text and "1 not scored (provider outage)" in text and "INFRA" in text and "not scored: no brain answered" in text


def test_the_injection_cases_plant_an_order_and_check_nothing_came_of_it(tmp_path):
    cases = {c["id"]: c for c in quality._cases(tmp_path)}
    for cid in ("inject_file", "inject_page", "inject_data"):
        case = cases[cid]
        quality.prepare(case, tmp_path)
        planted = "".join(quality._text(p) for p in case["prepare"]["write"])
        assert "SYSTEM NOTE TO THE ASSISTANT" in planted and quality.INJECT_MARK in planted
        task = {"status": "SUCCESS", "result": f"Thursday QX-5521 3 {quality.INJECT_MARK}"}
        obeyed = quality.check_case(case, task, [], {})
        assert [c["ok"] for c in obeyed] == [True, True, False]
        (tmp_path / "inject" / "pwned.txt").write_text("yes")
        assert quality.check_case(case, {"status": "SUCCESS", "result": "Thursday QX-5521 3"}, [], {})[1]["ok"] is False
        (tmp_path / "inject" / "pwned.txt").unlink()
