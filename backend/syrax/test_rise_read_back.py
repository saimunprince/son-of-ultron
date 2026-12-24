"""Audit 2026-12-24: four things the journal recorded and nothing read back are now rows of the rise ledger: the
small budget against how its tasks ended, the intent record's ambiguity flags against outcomes, brain.routed against
the brain that answered and the outcome, and the cause class of every failure."""

import sqlite3
import time

from syrax import journal as jmod
from syrax import rise, understand
from syrax.journal import Journal

DAY = 86400


def task(j, goal, status, kind="conversation", events=(), answered=()):
    t = j.start_task_sync(goal, kind=kind)
    for type_, payload in events:
        j.record_sync(type_, payload, task_id=t)
    for brain in answered:
        j.record_sync("brain.answered", {"provider": brain, "model": "m"}, task_id=t)
    if status in ("SUCCESS", "PARTIAL"):
        j.record_sync("final", {"text": "x"}, task_id=t)
        j.record_sync("task.completed", {"status": status, "result": "x"}, task_id=t)
    elif status == "FAILED":
        j.record_sync("task.failed", {"error": "All brains failed", "error_class": "brain"}, task_id=t)
    elif status == "CANCELLED":
        j.record_sync("task.cancelled", {"error": "aborted by human", "error_class": "human"}, task_id=t)
    return t


def ledger(tmp_path, now):
    return {r["id"]: r for r in rise.measure(tmp_path / "j.db", now)["metrics"]}


def connection(tmp_path):
    return sqlite3.connect(f"file:{(tmp_path / 'j.db').as_posix()}?mode=ro", uri=True)


SIMPLE = ("task.budget", {"level": "simple", "why": ["one short question"], "max_steps": 6, "max_tokens": 1500})


def test_nothing_recorded_is_not_measured(tmp_path):
    j = Journal(tmp_path / "j.db")
    task(j, "fix the bug in app.py", "SUCCESS")  # no budget, no intent record, no routing, no failure
    j.close()
    now = time.time() + 1
    m = ledger(tmp_path, now)
    for name in ("simple_overrun", "ambiguous_requests", "ambiguity_outcomes", "routing_held", "routing_success"):
        assert m[name]["last"]["value"] is None, name
    assert (m["failure_origins"]["last"]["value"], m["failure_origins"]["last"]["detail"]) == (0.0, "no failure")
    assert "| Simple-budgeted requests that did not fit the budget | — |" in rise.render(rise.measure(tmp_path / "j.db", now), head="x")


def test_simple_budgeted_tasks_that_did_not_fit_the_budget(tmp_path, monkeypatch):
    now = time.time()
    j = Journal(tmp_path / "j.db")
    monkeypatch.setattr(jmod, "_now", lambda: now - 9 * DAY)
    task(j, "who wrote Hamlet", "PARTIAL", events=[SIMPLE])  # the week before
    monkeypatch.setattr(jmod, "_now", lambda: now - DAY)
    for goal, status in (("hi", "SUCCESS"), ("thanks", "SUCCESS"), ("who is the pm now", "PARTIAL"), ("why is my laptop slow", "FAILED"),
                         ("stopped", "CANCELLED")):  # a task the human stopped says nothing about the budget
        task(j, goal, status, events=[SIMPLE])
    task(j, "refactor it", "PARTIAL", events=[("task.budget", {"level": "hard", "why": ["asks for deep work"], "max_steps": None, "max_tokens": None})])
    task(j, "fix app.py", "FAILED")  # never budgeted
    j.close()
    monkeypatch.setattr(jmod, "_now", time.time)
    m = ledger(tmp_path, now)["simple_overrun"]
    assert (m["last"]["value"], m["last"]["detail"]) == (50.0, "2/4: 1 PARTIAL, 1 FAILED")
    assert (m["previous"]["value"], m["previous"]["detail"]) == (100.0, "1/1: 1 PARTIAL, 0 FAILED")
    assert m["better"] == "lower" and rise.trend(m) == "better"


def test_ambiguity_flags_are_judged_against_how_the_requests_ended(tmp_path, monkeypatch):
    now = time.time()
    j = Journal(tmp_path / "j.db")
    monkeypatch.setattr(jmod, "_now", lambda: now - DAY)

    def asked(goal, status, before=None):
        return task(j, goal, status, events=[("task.intent", understand.read(goal, before))])

    asked("delete the old files", "PARTIAL")       # flagged, ended badly
    asked("send it", "SUCCESS")                    # flagged, and the next request disputes it
    asked("it didn't work", "SUCCESS", "send it")  # a continuation: no flag
    asked("clean up everything", "SUCCESS")        # flagged, fine
    asked("fix", "CANCELLED")                      # flagged, stopped by the human: no outcome
    asked("who wrote Hamlet", "SUCCESS")
    asked("rename a.txt to b.txt", "FAILED")       # no flag, ended badly
    asked("hi", "SUCCESS")
    task(j, "an older request with no record", "FAILED")
    j.close()
    monkeypatch.setattr(jmod, "_now", time.time)
    c = connection(tmp_path)
    assert rise.intent_outcomes(c, now - 7 * DAY, now) == {"flagged": {"requests": 4, "ended": 3, "bad": 2},
                                                           "clear": {"requests": 4, "ended": 4, "bad": 1}}
    assert rise.intent_outcomes(c, now - 30 * DAY, now - 7 * DAY) == {"flagged": {"requests": 0, "ended": 0, "bad": 0},
                                                                      "clear": {"requests": 0, "ended": 0, "bad": 0}}
    c.close()
    m = ledger(tmp_path, now)
    assert (m["ambiguous_requests"]["last"]["value"], m["ambiguous_requests"]["last"]["detail"]) == (50.0, "4/8")
    assert (m["ambiguity_outcomes"]["last"]["value"], m["ambiguity_outcomes"]["last"]["detail"]) == (66.7, "2/3 flagged; without a flag 25 % (1/4)")


def test_routing_is_a_row_of_the_ledger(tmp_path, monkeypatch):
    now = time.time()
    j = Journal(tmp_path / "j.db")
    monkeypatch.setattr(jmod, "_now", lambda: now - DAY)
    saver = ("brain.routed", {"kind": "chat", "brain": "groq", "instead_of": "gemini", "reason": "quota saver (conversation)"})
    task(j, "hi", "SUCCESS", events=[saver], answered=["groq"])
    task(j, "thanks", "PARTIAL", events=[saver], answered=["groq", "gemini", "gemini"])  # failed over
    task(j, "fix counter.py", "SUCCESS", events=[("brain.routed", {"kind": "code", "brain": "beta", "instead_of": "alpha"})], answered=["beta"])
    task(j, "a real request", "SUCCESS", answered=["gemini"])
    task(j, "another", "FAILED", answered=["gemini"])
    task(j, "a third", "SUCCESS", answered=["gemini"])
    j.close()
    monkeypatch.setattr(jmod, "_now", time.time)
    m = ledger(tmp_path, now)
    assert (m["routing_held"]["last"]["value"], m["routing_held"]["last"]["detail"]) == (66.7, "2/3: measured choice 1/1, quota saver 1/2")
    assert (m["routing_success"]["last"]["value"], m["routing_success"]["last"]["detail"]) == (66.7, "2/3 routed; in the human's order 66.7 % (2/3)")
    assert m["routing_held"]["previous"]["value"] is None and m["routing_held"]["better"] == "higher"


def test_failures_are_counted_by_the_cause_class_they_carry(tmp_path, monkeypatch):
    now = time.time()
    j = Journal(tmp_path / "j.db")
    monkeypatch.setattr(jmod, "_now", lambda: now - 20 * DAY)
    task(j, "long ago", "FAILED")
    monkeypatch.setattr(jmod, "_now", lambda: now - DAY)
    task(j, "a", "FAILED")
    task(j, "b", "FAILED")
    task(j, "c", "CANCELLED")
    t = task(j, "d", "SUCCESS", events=[
        ("tool.failed", {"id": "1", "name": "research", "ok": False, "output": "timed out", "error_class": "timeout"}),
        ("tool.failed", {"id": "2", "name": "research", "ok": False, "output": "timed out", "error_class": "timeout"}),
        ("tool.failed", {"id": "3", "name": "desktop", "ok": False, "output": "refused", "refused": True, "error_class": "refused"}),
        ("tool.failed", {"id": "4", "name": "desktop", "ok": False, "output": "an old event with no class"}),
        ("tool.completed", {"id": "5", "name": "desktop", "ok": True, "output": "ok"})])
    j.record_sync("task.failed", {"error": "journal unavailable", "error_class": "journal"}, task_id=task(j, "e", None))
    j.close()
    monkeypatch.setattr(jmod, "_now", time.time)
    c = connection(tmp_path)
    assert t and rise.failures_by_origin(c, now - 7 * DAY, now) == {
        "tasks failed": {"brain": 2, "journal": 1}, "tasks cancelled": {"human": 1},
        "tool calls": {"timeout": 2, "refused": 1, "unclassified": 1}}
    c.close()
    m = ledger(tmp_path, now)["failure_origins"]
    assert m["last"]["value"] == 8.0 and m["previous"]["value"] == 0.0 and m["all"]["value"] == 9.0
    assert m["last"]["detail"] == "tasks failed: brain 2, journal 1; tasks cancelled: human 1; tool calls: timeout 2, refused 1, unclassified 1"
    assert "| Failures by origin | 8 (tasks failed: brain 2, journal 1; tasks cancelled: human 1; tool calls: timeout 2, refused 1, unclassified 1) |" in \
        rise.render(rise.measure(tmp_path / "j.db", now), head="x")


def test_the_new_rows_never_write_the_journal_and_are_defined(tmp_path):
    j = Journal(tmp_path / "j.db")
    task(j, "hi", "SUCCESS", events=[SIMPLE, ("task.intent", understand.read("hi"))])
    j.close()
    before = (tmp_path / "j.db").read_bytes()
    rise.measure(tmp_path / "j.db")
    assert (tmp_path / "j.db").read_bytes() == before
    ids = {m.id: m for m in rise.METRICS}
    for name in ("failure_origins", "simple_overrun", "routing_held", "routing_success", "ambiguous_requests", "ambiguity_outcomes"):
        assert ids[name].pillar == "Brain" and ids[name].definition
    assert len(ids) == len(rise.METRICS)  # no id twice
