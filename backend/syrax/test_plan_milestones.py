"""EVOLUTION_PLAN 13 (long-horizon planning): when each plan step was first proven, and a plan that stopped moving."""

from syrax import plan
from syrax.journal import Journal

DAY = 86400.0


def prog(ts, done, total=3):
    return {"ts": ts, "payload": {"total": total, "proven": len(done),
                                  "steps": [{"step": i, "done": i in done} for i in range(1, total + 1)]}}


def test_each_step_dates_from_the_attempt_that_first_proved_it():
    m = plan.milestones([prog(10 * DAY, {1}), prog(11 * DAY, {1}), prog(12 * DAY, {1, 2})], since=9 * DAY, now=12.5 * DAY)
    assert m["reached"] == [{"step": 1, "at": 10 * DAY}, {"step": 2, "at": 12 * DAY}]
    assert m["proven"] == 2 and m["total"] == 3 and m["last_at"] == 12 * DAY and m["stalled_days"] is None


def test_a_plan_that_stopped_moving_is_stalled():
    m = plan.milestones([prog(10 * DAY, {1}), prog(13 * DAY, {1}), prog(14 * DAY, {1})], since=9 * DAY, now=14 * DAY)
    assert m["stalled_days"] == 4.0
    fresh = plan.milestones([], since=13 * DAY, now=14 * DAY)
    assert fresh["stalled_days"] is None and fresh["last_at"] == 13 * DAY
    done = plan.milestones([prog(1 * DAY, {1, 2, 3})], now=30 * DAY)
    assert done["stalled_days"] is None  # a finished plan never stalls


def test_from_the_journal(tmp_path):
    j = Journal(tmp_path / "j.db")
    o = j.add_objective_sync("learn x", evidence={"plan": ["read", "write"], "plan_checks": [None, None]})
    oid = o["id"]
    j.record_sync("plan.progressed", {"objective_id": oid, "task_id": "t", "proven": 1, "total": 2,
                                      "steps": [{"step": 1, "done": True}, {"step": 2, "done": False}]})
    m = plan.milestones_of(j, o)
    assert m["proven"] == 1 and m["reached"][0]["step"] == 1
    assert plan.milestones_of(j, {"id": 999, "evidence": {}}) is None
