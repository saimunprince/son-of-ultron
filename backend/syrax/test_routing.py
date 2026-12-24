"""Phase 7: a brain per kind of work, only when measured quality says so."""

from syrax import routing
from syrax.journal import Journal
from syrax.test_brains import BEHAVIOR, SEEN, ask, base, router  # noqa: F401  (fixtures)


def test_kinds_of_work():
    assert routing.kind_of("Reply with the single word: ready") == "chat"
    assert routing.kind_of("What is the capital of Japan?") == "chat"
    assert routing.kind_of("In the file counter.py change count = 1 to count = 2") == "code"
    assert routing.kind_of("Research in what year SQLite was first released and cite a source") == "research"
    assert routing.kind_of("Using the desktop tool, report how many CPU cores this machine has") == "desktop"


def graded(j, goal, brain, ok):
    t = j.start_task_sync(goal, kind="eval")
    j.record_sync("brain.answered", {"provider": brain, "model": "m"}, task_id=t)
    return {"id": goal[:10], "ok": ok, "task_id": t}


def journal_with(tmp_path, alpha_ok, beta_ok, n=6, goal="Reply with the single word: ready"):
    routing.clear_cache()
    j = Journal(tmp_path / "j.db")
    results = [graded(j, goal, "alpha", i < alpha_ok) for i in range(n)] + [graded(j, goal, "beta", i < beta_ok) for i in range(n)]
    j.add_quality_run_sync(results, 50.0, "PASS", brain="alpha,beta")
    return j


def test_a_clearly_better_brain_goes_first_for_its_kind_only(tmp_path):
    j = journal_with(tmp_path, alpha_ok=2, beta_ok=6)
    assert routing.preferred(j, "chat", ["alpha", "beta"]) == "beta"
    assert routing.preferred(j, "code", ["alpha", "beta"]) is None  # nothing measured for code
    assert routing.preferred(j, "chat", ["beta", "alpha"]) is None  # already first
    assert routing.table(j)["chat"]["beta"] == {"graded": 6, "ok": 6, "quality": 0.88}


def test_thin_or_close_evidence_keeps_the_humans_order(tmp_path):
    assert routing.preferred(journal_with(tmp_path / "a", alpha_ok=1, beta_ok=4, n=4), "chat", ["alpha", "beta"]) is None  # < MIN_GRADED
    assert routing.preferred(journal_with(tmp_path / "b", alpha_ok=5, beta_ok=6), "chat", ["alpha", "beta"]) is None  # gap too small


def test_the_router_tries_the_routed_brain_first_and_an_explicit_choice_wins(router):
    router.routed = "beta"
    ask(router)
    assert SEEN[0][0] == "beta"
    SEEN.clear()
    router.preferred = "alpha"  # a brain comparison names its brain explicitly
    ask(router)
    assert SEEN[0][0] == "alpha"


def routed_task(j, goal, kind, status, routed=None, answered=(), judged=None):
    t = j.start_task_sync(goal, kind=kind)
    if routed:
        j.record_sync("brain.routed", routed, task_id=t)
    for brain in answered:
        j.record_sync("brain.answered", {"provider": brain, "model": "m"}, task_id=t)
    if status == "SUCCESS" or status == "PARTIAL":
        j.record_sync("final", {"text": "x"}, task_id=t)
        j.record_sync("task.completed", {"status": status, "result": "x"}, task_id=t)
    elif status == "FAILED":
        j.record_sync("task.failed", {"error": "x", "error_class": "brain"}, task_id=t)
    elif status == "CANCELLED":
        j.record_sync("task.cancelled", {"error": "aborted by human", "error_class": "human"}, task_id=t)
    if judged is not None:
        j.record_sync("task.judged", {"task_id": t, "objective_id": 1, "verdict": "DONE" if judged else "RETRY", "proven": judged})
    return t


def test_routing_is_measured_against_outcomes_per_rule(tmp_path):
    """Audit 2026-12-24: brain.routed was journaled and nothing read it."""
    j = Journal(tmp_path / "j.db")
    saver = {"kind": "chat", "brain": "groq", "instead_of": "gemini", "reason": "quota saver (conversation)"}
    routed_task(j, "hi", "conversation", "SUCCESS", saver, ["groq", "groq"])
    routed_task(j, "thanks", "conversation", "SUCCESS", saver, ["groq", "gemini", "gemini"])  # failed over: gemini answered most
    routed_task(j, "own work", "autonomous", "PARTIAL", {**saver, "reason": "quota saver (autonomous)"}, ["groq"], judged=False)
    routed_task(j, "stopped", "conversation", "CANCELLED", saver, [])  # never answered, never ended on its own
    routed_task(j, "fix counter.py", "conversation", "SUCCESS", {"kind": "code", "brain": "beta", "instead_of": "alpha"}, ["beta"])
    routed_task(j, "release", "autonomous", "FAILED", {"kind": "code_change", "brain": "alpha", "instead_of": "beta", "reason": "self_change_brain"}, ["alpha"], judged=False)
    routed_task(j, "a real request", "conversation", "SUCCESS", None, ["gemini"])
    routed_task(j, "another", "conversation", "FAILED", None, ["gemini"])
    a = routing.accuracy(j)
    r = a["rules"]
    assert {k: r["quota_saver"][k] for k in ("tasks", "ended", "success", "answered", "held", "judged", "proven")} == \
        {"tasks": 4, "ended": 3, "success": 2, "answered": 3, "held": 2, "judged": 1, "proven": 0}
    assert (r["quota_saver"]["success_rate"], r["quota_saver"]["held_rate"], r["quota_saver"]["proven_rate"]) == (0.667, 0.667, 0.0)
    assert (r["routed"]["tasks"], r["routed"]["held"], r["routed"]["success_rate"]) == (1, 1, 1.0)
    assert (r["self_change"]["tasks"], r["self_change"]["held_rate"], r["self_change"]["success_rate"]) == (1, 1.0, 0.0)
    assert (r["default"]["tasks"], r["default"]["success_rate"], r["default"]["held"], r["default"]["held_rate"]) == (2, 0.5, None, None)
    assert (a["with_routing"]["tasks"], a["with_routing"]["success_rate"], a["with_routing"]["held_rate"]) == (6, 0.6, 0.8)
    assert a["without_routing"] == r["default"] and a["events"] == 6 and a["days"] == routing.ACCURACY_DAYS


def test_routing_accuracy_is_bounded_and_empty_without_data(tmp_path, monkeypatch):
    j = Journal(tmp_path / "j.db")
    a = routing.accuracy(j)
    assert a["events"] == 0 and all(st["tasks"] == 0 and st["success_rate"] is None for st in a["rules"].values())
    saver = {"kind": "chat", "brain": "groq", "instead_of": "gemini", "reason": "quota saver (conversation)"}
    for i in range(5):
        routed_task(j, f"hi {i}", "conversation", "SUCCESS", saver, ["groq"])
    a = routing.accuracy(j, limit=2)
    # the two newest routings are read; the three older tasks were routed too, so they are not counted as "default"
    assert a["events"] == 2 and a["rules"]["quota_saver"]["tasks"] == 2 and a["rules"]["default"]["tasks"] == 0
    asked = []
    real = routing.accuracy_between
    monkeypatch.setattr(routing, "accuracy_between", lambda q, *a, **k: real(lambda sql, p: (asked.append(sql), q(sql, p))[1], *a, **k))
    routing.accuracy(j)
    assert len(asked) == 6  # two reads, three per chunk of ids, one for the judgments: no query per task
    import time
    assert routing.accuracy(j, days=1, now=time.time() + 3 * 86400)["events"] == 0  # outside the window
