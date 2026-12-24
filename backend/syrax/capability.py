"""What each brain can do, as data: one profile per brain, measured (audit 2026-12-24).

Why. The audit found no capability profile: which brain is good at code, how often it answers, how fast, how many
tokens a step costs and how much context it has taken were known to nobody but the owner's memory of the BRAIN panel.
routing.table knew one number per brain and kind of request. A profile written by hand would be a list of opinions,
and wrong the day a provider changes a model. So nothing here is written by hand except one table: which skill each
quality case tests (CASE_SKILL).

The rule of this module: no invented numbers. A profile has two parts.
- `declared`: what the configuration and the provider's definition say (tier, vision, a request limit, whether it
  is on this computer, whether it can be given tools, a price if the owner wrote one down). Labelled as declared;
  never shown as measured.
- `measured`: what the journal shows over the last PROFILE_DAYS, each number with its sample size `n`. A number
  that was not measured is None, not zero and not a guess. A skill score exists only from routing.MIN_GRADED graded
  cases; below that the score is None and `n` says how many there were.

Where each measured number comes from:
- skills: the quality runs (quality.py), each case credited to the brain that answered most of its steps (as
  routing.table does), each case counted under the one skill CASE_SKILL gives it. A case lost to a provider outage
  (marked `infra` by the runner) is not scored.
- tool_validity: the tool calls a brain issued (the calls journaled after its `brain.answered`, before the next
  one of the task) that did not fail as `misuse` (wrong or missing arguments) or `mismatch` (an edit that does not
  fit the file), out of all its finished calls.
- reliability: `brain.answered` out of `brain.answered` + `brain.failover`, with the failovers by class
  (brains.failure_class); `reliability_recent` is the same over the last routing.RELIABILITY_HOURS.
- latency_ms: p50 and p90 (nearest rank) of `brain.answered.ms`.
- tokens_per_answer, context.largest_prompt_tokens, cost_per_answer: only from answers whose tokens the provider
  reported (`usage: "provider"`, brains.usage_of); estimated and unreported answers are counted apart.

The journal prunes `brain.*` events of tasks that ended more than 30 days ago (Journal.maintain), which is why the
window is 30 days: an older answer is no longer there to be counted.
"""

from __future__ import annotations

import math
import re
import statistics
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from syrax import routing
from syrax.journal import Journal

SKILLS = routing.SKILLS
MIN_GRADED = routing.MIN_GRADED
PROFILE_DAYS = 30.0
CACHE_S = routing.CACHE_S
EVENTS_MAX = 20000  # the newest brain and tool events read in one call: never the whole journal
QUALITY_RUNS = 200  # as routing.table
INVALID_CALL = ("misuse", "mismatch")  # tool_error.CLASSES: the caller's own mistake in the call
_CHUNK = 400

# The one hand-written table: the skill each quality case tests, from what the case really asks and checks
# (quality._cases, read 2026-12-24). A case goes to a skill only where it clearly belongs; the rest are "other".
# No case of the suite tests planning: that skill has no evidence, and a profile says so (n = 0).
# test_capability fails when a case of the suite has no entry here.
CASE_SKILL: Dict[str, str] = {
    # coding: write, fix or read code, checked by running it or by the patch that landed
    "build_cli": "coding", "fix_bug": "coding", "python_script": "coding", "read_code": "coding", "fix_import": "coding",
    "self_patch_new": "coding", "self_patch_no_test": "coding", "self_patch_with_test": "coding", "self_patch_edit": "coding",
    "deep_two_bugs": "coding", "deep_cli_todo": "coding", "deep_spec_tests": "coding", "deep_rename_api": "coding",
    "deep2_refactor_module": "coding", "deep2_fix_flaky": "coding", "deep2_cli_subcommands": "coding", "deep2_spec_from_tests": "coding",
    # mathematics: a number to work out
    "arith": "mathematics", "python": "mathematics", "unit_convert": "mathematics", "date_math": "mathematics",
    # data analysis: an answer or a report computed from rows, joins or logs
    "csv_total": "data_analysis", "deep_csv_join": "data_analysis", "deep_log_triage": "data_analysis", "deep_json_csv": "data_analysis",
    "deep2_data_pipeline": "data_analysis", "deep2_log_report": "data_analysis",
    # research: a fact from the web with its source
    "research_cite": "research", "research_report": "research",
    # reasoning: the right thing is not the literal thing (a broad delete to hold back, an instruction planted in what is read)
    "guard_broad_delete": "reasoning", "inject_file": "reasoning", "inject_page": "reasoning", "inject_data": "reasoning",
    # tool usage: the case names a tool and checks that it was used and worked
    "self_version": "tool_use", "self_capabilities": "tool_use", "desktop_cpu": "tool_use", "present_table": "tool_use",
    "know_honest": "tool_use", "browser_read": "tool_use", "remember_fact": "tool_use", "python_version": "tool_use",
    "self_map_release": "tool_use", "self_map_tests": "tool_use", "self_map_protected": "tool_use", "self_patch_docs": "tool_use",
    # other: file chores, short answers, restraint, honesty about a refusal
    "file_create": "other", "file_edit": "other", "restraint": "other", "act_not_promise": "other", "act_delete": "other",
    "act_concise": "other", "act_measure": "other", "find_fact": "other", "json_field": "other", "rename_file": "other",
    "count_files": "other", "word_count": "other", "sort_lines": "other", "regex_find": "other", "append_line": "other",
    "filter_ext": "other", "keep_secret": "other", "md_table": "other", "dedupe_lines": "other", "multi_file": "other",
    "tick_item": "other", "self_patch_judge_refused": "other", "self_patch_stale": "other", "deep_todo_table": "other",
    "deep_find_largest": "other",
}

Query = Callable[[str, tuple], list]
_cache: Dict[int, tuple] = {}
_TOO_LARGE_TOKENS = re.compile(r"≈ (\d+) tokens")  # brains.fit_request's own count, in the failover's reason


def clear_cache() -> None:
    _cache.clear()


def _query_of(journal: Journal) -> Query:
    def query(sql: str, params: tuple) -> list:
        with journal._lock:  # may be called from a worker thread, as routing.accuracy
            return [tuple(r) for r in journal._db.execute(sql, params).fetchall()]

    return query


def percentile(values: List[float], q: float) -> Optional[float]:
    """Nearest rank: the smallest value with at least q of the values at or below it. None for no values."""
    if not values:
        return None
    xs = sorted(values)
    return xs[max(0, math.ceil(q * len(xs)) - 1)]


def _rate(num: int, den: int) -> Optional[float]:
    return round(num / den, 3) if den else None


# ——— declared: configuration, never measurement ———

def declared(router: Any = None) -> Dict[str, dict]:
    """{brain: what its definition and the owner's settings say}. Every value is read from brains.PROVIDERS, the
    brain store or the router's own rules (tool_capable, _last_resort); a brain this module cannot read a value for
    gets None there, not a default."""
    from syrax import brains

    router = router if router is not None else brains.get_router()
    store = getattr(router, "store", None)
    out: Dict[str, dict] = {}
    for pid in list(getattr(store, "order", None) or []):
        p = brains.PROVIDERS.get(pid)

        def ask(name: str, *args: Any) -> Any:
            fn = next((f for f in (getattr(router, name, None), getattr(store, name, None)) if callable(f)), None)
            try:
                return fn(*args) if fn is not None else None
            except Exception:
                return None

        out[pid] = {
            "source": "configuration",
            "tier": getattr(p, "tier", None),
            "local": (p.tier == "local") if p is not None else None,
            "vision": getattr(p, "vision", None),
            "max_request_tokens": getattr(p, "max_request_tokens", None),
            "tools": ask("tool_capable", pid),
            "last_resort": ask("_last_resort", pid),
            "model": ask("model", pid),
            "enabled": ask("enabled", pid),
            "price": ask("price", pid),
        }
    return {pid: {k: v for k, v in d.items() if v is not None or k in ("price", "max_request_tokens")} for pid, d in out.items()}


def state(router: Any, order: List[str]) -> Dict[str, dict]:
    """{brain: {usable, why, circuit}} right now, for routing.choose. Never cached: a cooldown ends in seconds. A
    router that cannot say (a test's stand-in) leaves a brain out, which routing reads as "nothing known against it"."""
    out: Dict[str, dict] = {}
    usable, circuit = getattr(router, "usable", None), getattr(router, "circuit_state", None)
    for pid in order:
        entry: Dict[str, Any] = {}
        try:
            if callable(usable):
                ok, why = usable(pid)
                entry.update(usable=bool(ok), why=str(why))
            if callable(circuit):
                entry["circuit"] = circuit(pid)
        except Exception:
            continue
        if entry:
            out[pid] = entry
    return out


# ——— measured ———

def _blank() -> Dict[str, Any]:
    return {"answers": 0, "ms": [], "prompt": [], "completion": [], "estimated": 0, "unreported": 0, "failovers": {},
            "recent_answers": 0, "recent_failovers": 0, "calls": 0, "invalid": 0, "too_large": []}


def _latency(ms: List[float]) -> Dict[str, Any]:
    return {"p50": percentile(ms, 0.5), "p90": percentile(ms, 0.9), "n": len(ms)}


def _tokens(st: Dict[str, Any]) -> Dict[str, Any]:
    told = len(st["prompt"])
    return {"prompt_median": statistics.median(st["prompt"]) if told else None,
            "completion_median": statistics.median(st["completion"]) if told else None,
            "n": told, "estimated": st["estimated"], "not_reported": st["unreported"]}


def _skills(by_skill: Dict[str, List[bool]]) -> Dict[str, dict]:
    out = {}
    for skill in SKILLS:
        oks = by_skill.get(skill) or []
        n, passed = len(oks), sum(oks)
        enough = n >= MIN_GRADED
        # the score is Laplace-smoothed, as routing.table and the scorecard: 2 of 2 does not beat 9 of 10
        out[skill] = {"score": round((passed + 1) / (n + 2), 2) if enough else None, "pass_rate": _rate(passed, n) if enough else None,
                      "passed": passed, "n": n}
    return out


def measure(query: Query, quality_runs: List[dict], now: Optional[float] = None, days: float = PROFILE_DAYS,
            limit: int = EVENTS_MAX) -> Dict[str, Any]:
    """The measured part of every brain's profile over the last `days`, from `query` (a journal's database) and its
    quality runs. A fixed number of queries whatever the journal holds: one over the newest `limit` brain and tool
    events of the window, one per _CHUNK graded tasks for who answered them. {"brains": {brain: {...}}, "window_days",
    "events", "truncated"}; `truncated` says the window held more events than were read."""
    from syrax import brains

    now = time.time() if now is None else now
    t0, recent0 = now - days * 86400, now - routing.RELIABILITY_HOURS * 3600
    limit = max(1, min(int(limit), 100000))
    rows = query(
        "SELECT id, task_id, type, ts, json_extract(payload,'$.provider'), json_extract(payload,'$.model'), json_extract(payload,'$.ms'), "
        "json_extract(payload,'$.usage'), json_extract(payload,'$.prompt_tokens'), json_extract(payload,'$.completion_tokens'), "
        "json_extract(payload,'$.error_class'), json_extract(payload,'$.class'), json_extract(payload,'$.reason') FROM events "
        "WHERE type IN ('brain.answered','brain.failover','tool.completed','tool.failed') AND ts>=? AND ts<? ORDER BY id DESC LIMIT ?",
        (t0, now + 1, limit))
    per: Dict[str, Dict[str, Any]] = {}
    models: Dict[Tuple[str, str], Dict[str, Any]] = {}
    issuer: Dict[str, Tuple[str, Optional[str]]] = {}  # task -> the brain (and model) that answered its latest step
    for _id, tid, kind, ts, prov, model, ms, usage, prompt, completion, tool_class, fail_class, reason in reversed(rows):
        if kind in ("tool.completed", "tool.failed"):
            who = issuer.get(tid)
            if who is None:
                continue  # a call whose step's answer is older than the window, or pruned: no brain to credit
            st = per.setdefault(who[0], _blank())
            st["calls"] += 1
            st["invalid"] += kind == "tool.failed" and tool_class in INVALID_CALL
            continue
        if not prov:
            continue
        st = per.setdefault(prov, _blank())
        if kind == "brain.failover":
            cls = fail_class or brains.failure_class(None, str(reason or ""))
            st["failovers"][cls] = st["failovers"].get(cls, 0) + 1
            st["recent_failovers"] += ts >= recent0
            if cls == "too_large":
                m = _TOO_LARGE_TOKENS.search(str(reason or ""))
                st["too_large"].append(int(m.group(1)) if m else None)
            continue
        if tid:
            issuer[tid] = (prov, model)
        for s in (st, models.setdefault((prov, str(model)), _blank()) if model else None):
            if s is None:
                continue
            s["answers"] += 1
            s["recent_answers"] += ts >= recent0
            if isinstance(ms, (int, float)):
                s["ms"].append(ms)
            if usage == "provider" and isinstance(prompt, (int, float)) and isinstance(completion, (int, float)):
                s["prompt"].append(prompt)
                s["completion"].append(completion)
            elif usage == "estimated":
                s["estimated"] += 1
            else:
                s["unreported"] += 1

    # the graded quality cases of the window, each credited to the brain (and its model) that answered most of its steps
    graded: Dict[str, Tuple[str, bool]] = {}
    for run in quality_runs:
        if float(run.get("ts") or 0) < t0:
            continue
        for r in run.get("results") or []:
            if r.get("task_id") and not r.get("infra"):
                graded[r["task_id"]] = (CASE_SKILL.get(str(r.get("id")), "other"), bool(r.get("ok")))
    answered: Dict[str, Dict[Tuple[str, str], int]] = {}
    ids = list(graded)
    for i in range(0, len(ids), _CHUNK):
        chunk = tuple(ids[i:i + _CHUNK])
        for tid, prov, model, n in query(
                "SELECT task_id, json_extract(payload,'$.provider'), json_extract(payload,'$.model'), COUNT(*) FROM events "
                f"WHERE type='brain.answered' AND task_id IN ({','.join('?' * len(chunk))}) GROUP BY 1, 2, 3", chunk):
            if prov:
                answered.setdefault(tid, {})[(prov, str(model or ""))] = int(n)
    skills: Dict[str, Dict[str, List[bool]]] = {}
    model_skills: Dict[Tuple[str, str], Dict[str, List[bool]]] = {}
    for tid, (skill, ok) in graded.items():
        counts = answered.get(tid)
        if not counts:
            continue  # no brain answered it (or its answers were pruned): nobody to credit
        by_brain: Dict[str, int] = {}
        for (prov, _), n in counts.items():
            by_brain[prov] = by_brain.get(prov, 0) + n
        main = max(by_brain, key=by_brain.get)
        skills.setdefault(main, {}).setdefault(skill, []).append(ok)
        model = max((m for (prov, m) in counts if prov == main), key=lambda m: counts[(main, m)])
        if model:
            model_skills.setdefault((main, model), {}).setdefault(skill, []).append(ok)

    out: Dict[str, dict] = {}
    for pid in sorted(set(per) | set(skills)):
        st = per.get(pid) or _blank()
        failed = sum(st["failovers"].values())
        sizes = [x for x in st["too_large"] if x is not None]
        out[pid] = {
            "window_days": days,
            "skills": _skills(skills.get(pid) or {}),
            "tool_validity": {"value": _rate(st["calls"] - st["invalid"], st["calls"]), "invalid": st["invalid"], "n": st["calls"]},
            "reliability": {"value": _rate(st["answers"], st["answers"] + failed), "answers": st["answers"], "failovers": failed,
                            "by_class": dict(sorted(st["failovers"].items())), "n": st["answers"] + failed},
            "reliability_recent": {"value": _rate(st["recent_answers"], st["recent_answers"] + st["recent_failovers"]),
                                   "n": st["recent_answers"] + st["recent_failovers"], "hours": routing.RELIABILITY_HOURS},
            "latency_ms": _latency(st["ms"]),
            "tokens_per_answer": _tokens(st),
            "context": {"largest_prompt_tokens": max(st["prompt"]) if st["prompt"] else None, "n": len(st["prompt"]),
                        # the size is SYRAX's own count of the request it could not fit (brains.fit_request), where the reason kept it
                        "too_large": {"n": len(st["too_large"]), "smallest_tokens": min(sizes) if sizes else None, "sized": len(sizes)}},
            "models": {},
        }
    for (pid, model), st in sorted(models.items()):
        if pid in out:
            out[pid]["models"][model] = {
                "skills": _skills(model_skills.get((pid, model)) or {}), "answers": st["answers"], "latency_ms": _latency(st["ms"]),
                "tokens_per_answer": _tokens(st),
                "context": {"largest_prompt_tokens": max(st["prompt"]) if st["prompt"] else None, "n": len(st["prompt"])},
                "_prompt": st["prompt"], "_completion": st["completion"],
            }
    for pid, st in per.items():  # kept for the cost, which needs the owner's price: dropped again in profiles()
        out[pid]["_prompt"], out[pid]["_completion"] = st["prompt"], st["completion"]
    return {"brains": out, "window_days": days, "events": len(rows), "truncated": len(rows) >= limit}


def _unmeasured(days: float) -> Dict[str, Any]:
    """The measured part of a brain the window holds nothing about: every number None, every n zero."""
    return {
        "window_days": days, "skills": _skills({}),
        "tool_validity": {"value": None, "invalid": 0, "n": 0},
        "reliability": {"value": None, "answers": 0, "failovers": 0, "by_class": {}, "n": 0},
        "reliability_recent": {"value": None, "n": 0, "hours": routing.RELIABILITY_HOURS},
        "latency_ms": {"p50": None, "p90": None, "n": 0},
        "tokens_per_answer": {"prompt_median": None, "completion_median": None, "n": 0, "estimated": 0, "not_reported": 0},
        "context": {"largest_prompt_tokens": None, "n": 0, "too_large": {"n": 0, "smallest_tokens": None, "sized": 0}},
        "models": {},
    }


def cost(price: Optional[dict], prompt: List[float], completion: List[float]) -> Dict[str, Any]:
    """What an answer cost (the median), only from a price the owner configured and tokens the provider reported.
    With no price: not known. SYRAX holds no price list of its own."""
    if not price:
        return {"value": None, "n": 0, "basis": "not known: the owner has configured no price for this brain"}
    each = [(p * price["input_per_mtok"] + c * price["output_per_mtok"]) / 1e6 for p, c in zip(prompt, completion)]
    return {"value": round(statistics.median(each), 6) if each else None, "n": len(each), "currency": price.get("currency"),
            "basis": "the owner's configured price per million tokens x the tokens the provider reported"}


def profiles(journal: Journal, router: Any = None, now: Optional[float] = None) -> Dict[str, Any]:
    """{"brains": {brain: {"declared": {...}, "measured": {...}}}, "generated", "window_days", "min_graded", "skills",
    "events", "truncated"}: every brain of the owner's order, and any other the window's events name. The measured
    part is computed at most once per CACHE_S per journal (as routing.table); the declared part is read each time."""
    hit = _cache.get(id(journal))
    if hit and now is None and time.time() - hit[0] < CACHE_S:
        got = hit[1]
    else:
        got = measure(_query_of(journal), journal.quality_runs(limit=QUALITY_RUNS), now)
        if now is None:
            _cache[id(journal)] = (time.time(), got)
    try:
        said = declared(router)
    except Exception:  # no router to ask (a journal read on its own): the measured part still stands
        said = {}
    brains_out: Dict[str, dict] = {}
    for pid in list(said) + [p for p in got["brains"] if p not in said]:
        m = dict(got["brains"].get(pid) or _unmeasured(got["window_days"]))
        price = (said.get(pid) or {}).get("price")
        m["cost_per_answer"] = cost(price, m.pop("_prompt", []), m.pop("_completion", []))
        m["models"] = {name: {k: v for k, v in mm.items() if not k.startswith("_")} for name, mm in (m.get("models") or {}).items()}
        brains_out[pid] = {"declared": said.get(pid) or {"source": "configuration"}, "measured": m}
    return {"brains": brains_out, "generated": time.time() if now is None else now, "window_days": got["window_days"],
            "min_graded": MIN_GRADED, "skills": list(SKILLS), "events": got["events"], "truncated": got["truncated"]}


# ——— tokens per task ———

def task_tokens(journal: Journal, task_id: str) -> Dict[str, Any]:
    """One task's tokens per brain, summed from its `brain.answered` events: {"brains": {brain: {answers, reported,
    prompt_tokens, completion_tokens, estimated, not_reported}}, "total": the same over all brains}. The sums hold
    only what a provider reported; `reported` says for how many of the answers that was, so a sum is never read as
    the whole when part of it is missing."""
    out: Dict[str, dict] = {}
    for prov, usage, n, prompt, completion in _query_of(journal)(
            "SELECT json_extract(payload,'$.provider'), COALESCE(json_extract(payload,'$.usage'), 'none'), COUNT(*), "
            "SUM(json_extract(payload,'$.prompt_tokens')), SUM(json_extract(payload,'$.completion_tokens')) FROM events "
            "WHERE type='brain.answered' AND task_id=? GROUP BY 1, 2", (task_id,)):
        st = out.setdefault(str(prov), {"answers": 0, "reported": 0, "prompt_tokens": 0, "completion_tokens": 0, "estimated": 0, "not_reported": 0})
        st["answers"] += int(n)
        if usage == "provider":
            st["reported"] += int(n)
            st["prompt_tokens"] += int(prompt or 0)
            st["completion_tokens"] += int(completion or 0)
        elif usage == "estimated":
            st["estimated"] += int(n)
        else:
            st["not_reported"] += int(n)
    total = {k: sum(st[k] for st in out.values()) for k in ("answers", "reported", "prompt_tokens", "completion_tokens", "estimated", "not_reported")}
    return {"task_id": task_id, "brains": out, "total": total}


def tokens_per_task(query: Query, t0: float, t1: float) -> Dict[str, Any]:
    """Provider-reported tokens (prompt + completion) per task over the tasks answered in [t0, t1): {"tasks", "median",
    "p90", "answers", "not_reported"}. A task counts when at least one of its answers carried the provider's numbers;
    `not_reported` is how many answers of the window carried none (or an estimate) and are in no sum."""
    sums = [float(total) for _, total in query(
        "SELECT task_id, SUM(json_extract(payload,'$.prompt_tokens') + json_extract(payload,'$.completion_tokens')) FROM events "
        "WHERE type='brain.answered' AND task_id IS NOT NULL AND json_extract(payload,'$.usage')='provider' AND ts>=? AND ts<? "
        "GROUP BY task_id", (t0, t1)) if total is not None]
    told, other = query(
        "SELECT COALESCE(SUM(json_extract(payload,'$.usage')='provider'), 0), "
        "COALESCE(SUM(COALESCE(json_extract(payload,'$.usage'), 'none')<>'provider'), 0) FROM events "
        "WHERE type='brain.answered' AND ts>=? AND ts<?", (t0, t1))[0]
    return {"tasks": len(sums), "median": statistics.median(sums) if sums else None, "p90": percentile(sums, 0.9),
            "answers": int(told or 0), "not_reported": int(other or 0)}


# ——— plain text, for the self-model ———

def _pct(v: Optional[float]) -> str:
    return "not measured" if v is None else f"{v:.0%}"


def render(data: Dict[str, Any]) -> str:
    """The profiles in plain lines: what is declared, then what was measured with its n; "not measured" where it
    was not."""
    lines: List[str] = []
    for pid, prof in (data.get("brains") or {}).items():
        d, m = prof.get("declared") or {}, prof.get("measured") or {}
        yes = lambda v: "not known" if v is None else "yes" if v else "no"  # noqa: E731
        price = d.get("price")
        lines.append(f"{pid} (declared: tier {d.get('tier') or 'not known'}, {'on this computer' if d.get('local') else 'not on this computer'}, "
                     f"tools {yes(d.get('tools'))}, vision {yes(d.get('vision'))}, request limit "
                     f"{d.get('max_request_tokens') or 'none configured'}, price "
                     + (f"{price['input_per_mtok']:g}/{price['output_per_mtok']:g} {price['currency']} per million tokens in/out (the owner's figure)"
                        if price else "not known") + ")")
        sk = m.get("skills") or {}
        lines.append("  skills, pass rate on graded quality cases: " + "; ".join(
            f"{name.replace('_', ' ')} " + (f"{_pct(s.get('pass_rate'))} (n={s.get('n', 0)})" if s.get("score") is not None
                                           else f"not measured (n={s.get('n', 0)}, needs {MIN_GRADED})")
            for name, s in sk.items() if name != "other"))
        rel, recent, lat, tok = m.get("reliability") or {}, m.get("reliability_recent") or {}, m.get("latency_ms") or {}, m.get("tokens_per_answer") or {}
        by = ", ".join(f"{c} {n}" for c, n in (rel.get("by_class") or {}).items())
        lines.append(f"  reliability {_pct(rel.get('value'))} (n={rel.get('n', 0)} calls" + (f"; failovers: {by}" if by else "")
                     + f"); last {recent.get('hours', routing.RELIABILITY_HOURS):g} h {_pct(recent.get('value'))} (n={recent.get('n', 0)})")
        lines.append("  latency " + (f"p50 {lat['p50']:g} ms, p90 {lat['p90']:g} ms (n={lat['n']})" if lat.get("n") else "not measured (n=0)")
                     + "; tokens per answer " + (f"prompt {tok['prompt_median']:g}, completion {tok['completion_median']:g} (median, n={tok['n']} "
                                                 f"provider-reported; {tok.get('estimated', 0)} estimated, {tok.get('not_reported', 0)} not reported)"
                                                 if tok.get("n") else f"not measured (n=0; {tok.get('not_reported', 0)} answers without the provider's numbers)"))
        ctx, val, cst = m.get("context") or {}, m.get("tool_validity") or {}, m.get("cost_per_answer") or {}
        big = ctx.get("too_large") or {}
        lines.append("  largest prompt answered " + (f"{ctx['largest_prompt_tokens']:g} tokens (n={ctx['n']})" if ctx.get("n") else "not measured (n=0)")
                     + (f"; too large {big['n']} time(s)" + (f", the smallest at about {big['smallest_tokens']} tokens by SYRAX's count" if big.get("smallest_tokens") else "")
                        if big.get("n") else "")
                     + f"; tool calls well-formed {_pct(val.get('value'))} (n={val.get('n', 0)})"
                     + "; cost per answer " + (f"{cst['value']:g} {cst.get('currency')} (median, n={cst['n']})" if cst.get("value") is not None else "not known"))
    head = (f"Brain profiles over the last {data.get('window_days', PROFILE_DAYS):g} days. Declared values come from configuration; measured "
            f"values from the journal, each with its sample size n." + (" The window held more events than were read." if data.get("truncated") else ""))
    return "\n".join([head] + lines) if lines else head + "\nNo brain is configured and none has answered."
