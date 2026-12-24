"""Audit 2026-12-24: a profile per brain, measured. Every number here is computed by hand from the synthetic journal
the test writes; nothing in a profile may exist without its sample size, and nothing may be a guess."""

import time

import pytest

from syrax import brains, capability, routing
from syrax.brains import BrainRouter, BrainStore, Provider
from syrax.journal import Journal

DAY = 86400.0


@pytest.fixture
def router(monkeypatch, tmp_path):
    providers = {
        "alpha": Provider(id="alpha", label="Alpha", base_url="https://a/v1", tier="free", default_model="a1", vision=True),
        "beta": Provider(id="beta", label="Beta", base_url="https://b/v1", tier="paid", default_model="b1", max_request_tokens=8000),
        "anon": Provider(id="anon", label="Anon", base_url="https://c/v1", tier="no-key", default_model="c1", key_required=False),
        "here": Provider(id="here", label="Here", base_url="http://127.0.0.1:1/v1", tier="local", default_model="h1", key_required=False,
                         max_request_tokens=4096),
    }
    monkeypatch.setattr(brains, "BRAINS_FILE", tmp_path / "brains.json")
    monkeypatch.setattr(brains, "PROVIDERS", providers)
    monkeypatch.setattr(brains, "DEFAULT_ORDER", list(providers))
    capability.clear_cache()
    return BrainRouter(BrainStore(order=list(providers), settings={
        "alpha": {"api_key": "k"}, "beta": {"api_key": "k", "price": {"input_per_mtok": 2.0, "output_per_mtok": 10.0}}}))


def answered(j, t, brain, model="m", ms=100, usage="provider", prompt=1000, completion=100):
    payload = {"provider": brain, "model": model, "ms": ms, "usage": usage,
               "prompt_tokens": prompt if usage != "none" else None, "completion_tokens": completion if usage == "provider" else None}
    j.record_sync("brain.answered", payload, task_id=t)


def case(j, case_id, brain, ok, model="m", infra=False):
    t = j.start_task_sync(f"case {case_id}", kind="eval")
    answered(j, t, brain, model)
    return {"id": case_id, "ok": ok, "task_id": t, **({"infra": "outage"} if infra else {})}


def test_every_quality_case_has_a_skill_and_only_known_skills(tmp_path):
    from syrax import quality

    ids = [c["id"] for c in quality._cases(tmp_path)]
    assert len(ids) == len(set(ids))
    assert sorted(set(ids) - set(capability.CASE_SKILL)) == [], "a quality case has no entry in capability.CASE_SKILL"
    assert sorted(set(capability.CASE_SKILL) - set(ids)) == [], "CASE_SKILL names a case the suite no longer has"
    assert set(capability.CASE_SKILL.values()) <= set(routing.SKILLS)
    counts = {s: list(capability.CASE_SKILL.values()).count(s) for s in routing.SKILLS}
    assert counts == {"coding": 17, "reasoning": 4, "research": 2, "planning": 0, "mathematics": 4, "data_analysis": 6, "tool_use": 12, "other": 25}
    assert sum(counts.values()) == 70


def test_declared_comes_from_configuration_and_is_labelled(router, tmp_path):
    d = capability.declared(router)
    assert d["alpha"] == {"source": "configuration", "tier": "free", "local": False, "vision": True, "max_request_tokens": None, "tools": True,
                          "last_resort": False, "model": "a1", "enabled": True, "price": None}
    assert d["beta"]["price"] == {"input_per_mtok": 2.0, "output_per_mtok": 10.0, "currency": "USD"} and d["beta"]["max_request_tokens"] == 8000
    assert (d["anon"]["tools"], d["anon"]["last_resort"]) == (False, True)  # a key-less tier without a key: plain chat only
    assert (d["here"]["local"], d["here"]["last_resort"], d["here"]["tools"]) == (True, True, True)
    router.store.get("anon")["api_key"] = "a-token"  # with a key it is a full brain: derived, not listed
    assert capability.declared(router)["anon"]["tools"] is True


def test_skill_scores_equal_hand_computed_values_and_are_null_below_the_minimum(router, tmp_path):
    j = Journal(tmp_path / "j.db")
    results = [case(j, "fix_bug", "alpha", i < 4) for i in range(6)]            # coding: 4 of 6
    results += [case(j, "arith", "alpha", True) for _ in range(4)]              # mathematics: 4 of 4, under the minimum
    results += [case(j, "csv_total", "beta", i < 5, model="b-big") for i in range(5)]  # data analysis: 5 of 5
    results += [case(j, "fix_bug", "beta", True, infra=True)]                   # an outage: not scored
    results += [case(j, "a_case_that_was_removed", "beta", False)]              # unknown id: other
    two = j.start_task_sync("case research_cite", kind="eval")                  # alpha answered two steps, beta one: alpha's case
    answered(j, two, "alpha"), answered(j, two, "alpha"), answered(j, two, "beta")
    results += [{"id": "research_cite", "ok": True, "task_id": two}]
    j.add_quality_run_sync(results, 80.0, "PASS", brain="alpha,beta")
    m = capability.profiles(j, router)["brains"]
    a, b = m["alpha"]["measured"]["skills"], m["beta"]["measured"]["skills"]
    assert a["coding"] == {"score": round(5 / 8, 2), "pass_rate": round(4 / 6, 3), "passed": 4, "n": 6}
    assert a["mathematics"] == {"score": None, "pass_rate": None, "passed": 4, "n": 4}
    assert a["research"] == {"score": None, "pass_rate": None, "passed": 1, "n": 1}
    assert a["planning"] == {"score": None, "pass_rate": None, "passed": 0, "n": 0}  # no case tests planning
    assert b["data_analysis"] == {"score": round(6 / 7, 2), "pass_rate": 1.0, "passed": 5, "n": 5}
    assert b["coding"]["n"] == 0 and b["other"] == {"score": None, "pass_rate": None, "passed": 0, "n": 1}
    assert m["beta"]["measured"]["models"]["b-big"]["skills"]["data_analysis"]["n"] == 5
    assert m["here"]["measured"]["skills"]["coding"] == {"score": None, "pass_rate": None, "passed": 0, "n": 0}


def test_reliability_latency_tokens_context_and_tool_validity(router, tmp_path):
    j = Journal(tmp_path / "j.db")
    t = j.start_task_sync("work", kind="conversation")
    for ms, prompt in [(100, 1000), (200, 3000), (300, 2000), (400, 9000)]:
        answered(j, t, "alpha", ms=ms, prompt=prompt, completion=prompt // 10)
        j.record_sync("tool.completed", {"name": "python_execute", "id": f"c{ms}", "ok": True, "step": 1}, task_id=t)
    j.record_sync("tool.failed", {"name": "str_replace_editor", "id": "x1", "ok": False, "error_class": "mismatch"}, task_id=t)
    j.record_sync("tool.failed", {"name": "python_execute", "id": "x2", "ok": False, "error_class": "crash"}, task_id=t)
    answered(j, t, "alpha", ms=500, usage="none")
    j.record_sync("brain.failover", {"provider": "alpha", "reason": "rate limited", "class": "rate_limit"}, task_id=t)
    j.record_sync("brain.failover", {"provider": "alpha", "reason": "HTTP 503: overloaded"}, task_id=t)  # journaled before the class was
    j.record_sync("brain.failover", {"provider": "here", "class": "too_large", "reason": "request too large for this brain even after "
                  "trimming: system prompt + tools + latest turn ≈ 5200 tokens, limit 4096"}, task_id=t)
    answered(j, t, "here", ms=9000, usage="estimated", prompt=3000)
    j.record_sync("tool.failed", {"name": "remember", "id": "x3", "ok": False, "error_class": "misuse"}, task_id=t)
    answered(j, t, "beta", ms=50, prompt=4000, completion=500)
    a = capability.profiles(j, router)["brains"]["alpha"]["measured"]
    assert a["reliability"] == {"value": round(5 / 7, 3), "answers": 5, "failovers": 2, "by_class": {"rate_limit": 1, "server": 1}, "n": 7}
    assert a["reliability_recent"] == {"value": round(5 / 7, 3), "n": 7, "hours": 24.0}
    assert a["latency_ms"] == {"p50": 300, "p90": 500, "n": 5}  # nearest rank of 100, 200, 300, 400, 500
    assert a["tokens_per_answer"] == {"prompt_median": 2500.0, "completion_median": 250.0, "n": 4, "estimated": 0, "not_reported": 1}
    assert a["context"] == {"largest_prompt_tokens": 9000, "n": 4, "too_large": {"n": 0, "smallest_tokens": None, "sized": 0}}
    # six calls after alpha's answers (four fine, a mismatch, a crash): the mismatch is the brain's own mistake, the crash is not
    assert a["tool_validity"] == {"value": round(5 / 6, 3), "invalid": 1, "n": 6}
    assert a["cost_per_answer"] == {"value": None, "n": 0, "basis": "not known: the owner has configured no price for this brain"}
    h = capability.profiles(j, router)["brains"]["here"]["measured"]
    assert h["tokens_per_answer"] == {"prompt_median": None, "completion_median": None, "n": 0, "estimated": 1, "not_reported": 0}
    assert h["context"]["too_large"] == {"n": 1, "smallest_tokens": 5200, "sized": 1} and h["tool_validity"] == {"value": 0.0, "invalid": 1, "n": 1}
    assert h["reliability"]["by_class"] == {"too_large": 1}
    b = capability.profiles(j, router)["brains"]["beta"]["measured"]
    assert b["cost_per_answer"]["value"] == round((4000 * 2.0 + 500 * 10.0) / 1e6, 6) and b["cost_per_answer"]["n"] == 1
    assert b["tool_validity"] == {"value": None, "invalid": 0, "n": 0}


def test_no_measured_number_stands_without_its_n(router, tmp_path):
    j = Journal(tmp_path / "j.db")
    t = j.start_task_sync("work", kind="conversation")
    answered(j, t, "alpha")
    data = capability.profiles(j, router)

    def check(node, path):
        if isinstance(node, dict):
            numbers = [k for k, v in node.items() if isinstance(v, (int, float)) and not isinstance(v, bool)
                       and k not in ("n", "window_days", "hours", "answers", "failovers", "invalid", "passed", "estimated", "not_reported", "sized")]
            assert not numbers or "n" in node, f"{path}: {numbers} without n"
            for k, v in node.items():
                if k != "by_class":
                    check(v, f"{path}.{k}")

    for pid, prof in data["brains"].items():
        check(prof["measured"], pid)
        assert prof["declared"]["source"] == "configuration"
    empty = data["brains"]["beta"]["measured"]  # nothing measured: every value None, every n zero
    assert empty["reliability"]["value"] is None and empty["latency_ms"] == {"p50": None, "p90": None, "n": 0}
    assert all(s["score"] is None and s["n"] == 0 for s in empty["skills"].values())


def test_the_window_the_cache_and_the_number_of_queries(router, tmp_path, monkeypatch):
    j = Journal(tmp_path / "j.db")
    results = [case(j, "fix_bug", "alpha", True) for _ in range(7)]
    j.add_quality_run_sync(results, 100.0, "PASS", brain="alpha")
    asked = []
    real = capability._query_of
    monkeypatch.setattr(capability, "_query_of", lambda journal: (lambda sql, params: (asked.append(sql), real(journal)(sql, params))[1]))
    first = capability.profiles(j, router)
    assert len(asked) == 2  # the events of the window, and who answered the graded tasks (one chunk): no query per task
    assert first["brains"]["alpha"]["measured"]["skills"]["coding"]["n"] == 7 and first["truncated"] is False
    t = j.start_task_sync("later", kind="conversation")
    answered(j, t, "alpha")
    assert capability.profiles(j, router)["brains"]["alpha"]["measured"]["reliability"]["n"] == 7 and len(asked) == 2  # cached
    capability.clear_cache()
    assert capability.profiles(j, router)["brains"]["alpha"]["measured"]["reliability"]["n"] == 8
    later = capability.profiles(j, router, now=time.time() + 40 * DAY)  # 40 days on: outside the window, nothing measured
    assert later["brains"]["alpha"]["measured"]["reliability"]["n"] == 0 and later["brains"]["alpha"]["measured"]["skills"]["coding"]["n"] == 0


def test_a_tasks_tokens_per_brain_and_the_window_figure(router, tmp_path):
    j = Journal(tmp_path / "j.db")
    t = j.start_task_sync("one", kind="conversation")
    answered(j, t, "alpha", prompt=1000, completion=100)
    answered(j, t, "alpha", prompt=2000, completion=300)
    answered(j, t, "beta", prompt=500, completion=50)
    answered(j, t, "here", usage="estimated", prompt=900)
    answered(j, t, "anon", usage="none")
    got = capability.task_tokens(j, t)
    assert got["brains"]["alpha"] == {"answers": 2, "reported": 2, "prompt_tokens": 3000, "completion_tokens": 400, "estimated": 0, "not_reported": 0}
    assert got["brains"]["here"] == {"answers": 1, "reported": 0, "prompt_tokens": 0, "completion_tokens": 0, "estimated": 1, "not_reported": 0}
    assert got["total"] == {"answers": 5, "reported": 3, "prompt_tokens": 3500, "completion_tokens": 450, "estimated": 1, "not_reported": 1}
    for total in (100, 200, 300, 400):
        other = j.start_task_sync("more", kind="conversation")
        answered(j, other, "alpha", prompt=total - 10, completion=10)
    now = time.time()
    w = capability.tokens_per_task(capability._query_of(j), now - DAY, now + 1)
    assert w == {"tasks": 5, "median": 300.0, "p90": 3950.0, "answers": 7, "not_reported": 2}  # sums 100, 200, 300, 400, 3950
    assert capability.tokens_per_task(capability._query_of(j), now - 3 * DAY, now - 2 * DAY) == {"tasks": 0, "median": None, "p90": None, "answers": 0, "not_reported": 0}


def test_the_plain_text_says_declared_measured_and_not_measured(router, tmp_path):
    j = Journal(tmp_path / "j.db")
    j.add_quality_run_sync([case(j, "fix_bug", "alpha", i < 4) for i in range(6)], 66.7, "PASS", brain="alpha")
    text = capability.render(capability.profiles(j, router))
    assert "alpha (declared: tier free, not on this computer, tools yes, vision yes, request limit none configured, price not known)" in text
    assert "coding 67% (n=6)" in text and "mathematics not measured (n=0, needs 5)" in text
    assert "2/10 USD per million tokens in/out (the owner's figure)" in text
    assert "here (declared: tier local, on this computer" in text and "latency not measured (n=0)" in text
    assert "cost per answer not known" in text


def test_the_self_model_shows_the_profiles_beside_the_scorecard(router, tmp_path, monkeypatch):
    from syrax.selfmodel import SelfModel

    monkeypatch.setattr(brains, "_router", router)  # the self-model asks the process's router, as self_inspect does
    j = Journal(tmp_path / "j.db")
    j.add_quality_run_sync([case(j, "fix_bug", "alpha", i < 4) for i in range(6)], 66.7, "PASS", brain="alpha")
    section = SelfModel(j).snapshot("brains")["brains"]
    assert {"scorecard", "summary", "by_kind", "profiles", "profiles_summary"} <= set(section)
    assert section["profiles"]["brains"]["alpha"]["measured"]["skills"]["coding"]["n"] == 6
    assert section["profiles"]["brains"]["alpha"]["declared"]["source"] == "configuration"
    assert "coding 67% (n=6)" in section["profiles_summary"]
