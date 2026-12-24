"""Phase 7: a brain per kind of work, chosen from measured quality.

The human sets the brain order. Graded quality runs say how each brain does
on each kind of task (a case's prompt has a kind just like a human request),
so when one brain is clearly better at a kind - both brains have at least
MIN_GRADED graded tasks of that kind and the gap is at least MIN_GAP - it is
tried first for tasks of that kind. With less evidence the human's order
stands. Live 2026-10-03: Upstage, first after a Gemini failover, called
self_inspect twice to answer "Reply with the single word: ready".

Audit 2026-12-24: every choice made here is journaled (`brain.routed`) and nothing
read it back, so whether routing helps was never measured. `accuracy` joins each
routed task to how it ended and to the brain that really answered it, per rule.
"""

from __future__ import annotations

import re
import time
from typing import Any, Callable, Dict, List, Optional

from syrax.journal import Journal

KINDS = ("desktop", "research", "code", "chat", "other")
MIN_GRADED = 5
MIN_GAP = 0.15
CACHE_S = 600.0

_RULES = (
    ("desktop", re.compile(r"\b(open|launch|play|pause|volume|mute|screenshot|clipboard|battery|cpu|cores|notification|window|desktop|app)\b", re.I)),
    ("research", re.compile(r"\b(research|source|sources|cite|look up|search|find out|latest|news|who (is|was)|when (is|was)|what year|released)\b", re.I)),
    ("code", re.compile(r"\b(code|python|script|function|bug|compile|test|file|files|folder|edit|line|lines|delete|create|csv|json|\.py|\.ts|\.md|\.txt)\b", re.I)),
)


def kind_of(goal: str) -> str:
    text = goal or ""
    for kind, rx in _RULES:
        if rx.search(text):
            return kind
    return "chat" if len(text.split()) <= 12 else "other"


_cache: Dict[int, tuple] = {}


def table(journal: Journal) -> Dict[str, Dict[str, dict]]:
    """{kind: {provider: {graded, ok, quality}}} from graded quality runs.
    A task is credited to the brain that answered most of its steps."""
    hit = _cache.get(id(journal))
    if hit and time.time() - hit[0] < CACHE_S:
        return hit[1]
    graded: Dict[str, bool] = {}
    for run in journal.quality_runs(limit=200):
        for r in run["results"]:
            if r.get("task_id"):
                graded[r["task_id"]] = bool(r.get("ok"))
    per_task = journal.answered_by()
    out: Dict[str, Dict[str, dict]] = {}
    for tid, ok in graded.items():
        provs = per_task.get(tid)
        task = journal.task(tid)
        if not provs or not task:
            continue
        main = max(provs, key=provs.get)
        st = out.setdefault(kind_of(task.get("goal") or ""), {}).setdefault(main, {"graded": 0, "ok": 0})
        st["graded"] += 1
        st["ok"] += ok
    for kinds in out.values():
        for st in kinds.values():
            st["quality"] = round((st["ok"] + 1) / (st["graded"] + 2), 2)  # Laplace, as the scorecard
    _cache[id(journal)] = (time.time(), out)
    return out


def preferred(journal: Journal, kind: str, order: List[str]) -> Optional[str]:
    """The brain to try first for this kind, or None to keep the human's order."""
    if not order:
        return None
    stats = table(journal).get(kind) or {}
    first = order[0]
    measured = [p for p in order if (stats.get(p) or {}).get("graded", 0) >= MIN_GRADED]
    if first not in measured or not measured:
        return None
    best = max(measured, key=lambda p: stats[p]["quality"])
    if best != first and stats[best]["quality"] - stats[first]["quality"] >= MIN_GAP:
        return best
    return None


def preferred_for_code(journal: Journal, order: List[str]) -> Optional[str]:
    """M2: the brain to try first for a release objective (a code change that must
    land), from the code benchmark (syrax.codebench), or None to keep the human's
    order. Only cases a brain answered itself count; the human's first brain must
    itself be measured, and the other must lead by codebench.MIN_GAP."""
    from syrax import codebench

    if not order:
        return None
    stats = codebench.table(journal)
    measured = [p for p in order if (stats.get(p) or {}).get("graded", 0) >= codebench.MIN_GRADED]
    first = order[0]
    if first not in measured:
        return None
    best = max(measured, key=lambda p: (stats[p]["pass_rate"], -order.index(p)))
    if best != first and stats[best]["pass_rate"] - stats[first]["pass_rate"] >= codebench.MIN_GAP:
        return best
    return None


def clear_cache() -> None:
    _cache.clear()


# Quota saver (2026-11-04, quality run #22: Gemini's free quota ran out mid-suite and the human's tasks fell to slower
# brains). The human's first brain is the best one and the scarcest: SYRAX's own background work and small talk try
# a lighter brain first, so the quota is there for the work the human waits on. Code changes, evals and real requests
# keep the human's order.
SAVER_BRAINS = ("groq", "cerebras", "mistral", "github")


def quota_saver(task_kind: str, kind: str, order: List[str], usable=None, simple: bool = False, work: bool = False) -> Optional[str]:
    """The lighter brain to try first for this task, or None to keep the human's order. `usable(pid)` returns
    (ok, why); a saver that cannot take a call now is skipped. `simple` (complexity.assess, 2026-12-15): a human's
    request that is one short question with nothing to do on the machine goes the same way as small talk.
    `work` (audit 2026-12-24): the human's request leans on what came before or asks for an action
    (complexity.continues, complexity.acts). kind_of calls anything of 12 words or fewer chat, so "yes, go ahead",
    "fix it" and "deploy it now" went to the lighter brain, though each continues an earlier, possibly large,
    request: such a request keeps the human's order. The caller says so, since this module knows only the kind."""
    if not order:
        return None
    if task_kind == "conversation" and work:
        return None
    if not (task_kind == "autonomous" or (task_kind == "conversation" and (kind == "chat" or simple))):
        return None
    for pid in SAVER_BRAINS:
        if pid in order and pid != order[0] and (usable is None or usable(pid)[0]):
            return pid
    return None



# Routing accuracy (audit 2026-12-24). Three rules write brain.routed: the measured-quality choice above ("routed",
# the code benchmark's choice for a release included), the quota saver, and the owner's brain for SYRAX's own code
# ("self_change": the owner's choice, kept apart from what was measured). A task with no brain.routed ran in the
# human's order: "default", the tasks routing is compared with.
ACCURACY_DAYS = 30.0
ACCURACY_EVENTS = 500  # the newest routings (and as many unrouted tasks) read in one call: never the whole journal
RULES = ("routed", "quota_saver", "self_change", "default")
_ENDED = ("SUCCESS", "PARTIAL", "FAILED")  # a task that ran to an end of its own; a cancelled one says nothing about its brain
_CHUNK = 400  # ids per IN (...) list, under SQLite's limit of bound values


def rule_of(payload: dict) -> str:
    """Which rule wrote a brain.routed event, from its `reason`."""
    reason = str((payload or {}).get("reason") or "")
    if reason.startswith("quota saver"):
        return "quota_saver"
    if reason.startswith("self_change_brain"):
        return "self_change"
    return "routed"


def _rate(num: int, den: int) -> Optional[float]:
    return round(num / den, 3) if den else None


def accuracy_between(query: Callable[[str, tuple], list], t0: float, t1: float, limit: int = ACCURACY_EVENTS) -> Dict[str, Any]:
    """Routing against outcomes for the tasks routed in [t0, t1). `query(sql, params)` returns rows from a journal
    database (the journal's own connection, or the rise ledger's read-only one). {"rules": {rule: {tasks, ended,
    success, success_rate, answered, held, held_rate, judged, proven, proven_rate}}, "with_routing": the same over
    every rule but default, "without_routing": default's, "events": routings read}. `held` counts the tasks whose
    routed brain gave most of the answers (not failed over; "default" has no routed brain, so None); `success_rate`
    is SUCCESS out of the tasks that ended SUCCESS, PARTIAL or FAILED; `proven` is task.judged's verdict, where the
    task was judged. A fixed number of queries whatever the journal holds: no query per task."""
    limit = max(1, min(int(limit), 5000))
    routed: Dict[str, tuple] = {}
    events = 0
    for tid, brain, reason in query(
            "SELECT task_id, json_extract(payload,'$.brain'), json_extract(payload,'$.reason') FROM events "
            "WHERE type='brain.routed' AND task_id IS NOT NULL AND ts>=? AND ts<? ORDER BY id DESC LIMIT ?", (t0, t1, limit)):
        events += 1
        routed.setdefault(tid, (rule_of({"reason": reason}), brain))  # newest first: the routing in force when it ended
    plain = [r[0] for r in query("SELECT task_id FROM tasks WHERE created>=? AND created<? ORDER BY created DESC LIMIT ?", (t0, t1, limit))]
    ids = list(routed) + [t for t in plain if t not in routed]
    status: Dict[str, str] = {}
    answers: Dict[str, Dict[str, int]] = {}
    routed_before: set = set()
    for i in range(0, len(ids), _CHUNK):
        chunk = tuple(ids[i:i + _CHUNK])
        marks = ",".join("?" * len(chunk))
        for tid, st in query(f"SELECT task_id, status FROM tasks WHERE task_id IN ({marks})", chunk):
            status[tid] = st
        for tid, prov, n in query("SELECT task_id, json_extract(payload,'$.provider'), COUNT(*) FROM events WHERE type='brain.answered' "
                                  f"AND task_id IN ({marks}) GROUP BY 1, 2", chunk):
            if prov:
                answers.setdefault(tid, {})[prov] = int(n)
        # a task created in the window whose routing is older than the `limit` newest ones was still routed: not "default"
        routed_before |= {r[0] for r in query(f"SELECT DISTINCT task_id FROM events WHERE type='brain.routed' AND task_id IN ({marks})", chunk)}
    judged: Dict[str, bool] = {}
    for tid, proven in query("SELECT json_extract(payload,'$.task_id'), json_extract(payload,'$.proven') FROM events "
                             "WHERE type='task.judged' AND ts>=? ORDER BY id DESC LIMIT ?", (t0, 5000)):
        if tid:
            judged.setdefault(tid, bool(proven))

    def blank(holds: bool) -> Dict[str, Any]:
        return {"tasks": 0, "ended": 0, "success": 0, "answered": 0, "held": 0 if holds else None, "judged": 0, "proven": 0}

    rules = {r: blank(r != "default") for r in RULES}
    both = blank(True)
    for tid in ids:
        rule, brain = routed.get(tid, ("default", None))
        if rule == "default" and tid in routed_before:
            continue
        for st in ((rules[rule], both) if rule != "default" else (rules[rule],)):
            st["tasks"] += 1
            ended = status.get(tid) in _ENDED
            st["ended"] += ended
            st["success"] += status.get(tid) == "SUCCESS"
            provs = answers.get(tid)
            if provs:
                st["answered"] += 1
                if st["held"] is not None:
                    st["held"] += max(provs, key=provs.get) == brain
            if tid in judged:
                st["judged"] += 1
                st["proven"] += judged[tid]
    for st in list(rules.values()) + [both]:
        st["success_rate"] = _rate(st["success"], st["ended"])
        st["held_rate"] = _rate(st["held"], st["answered"]) if st["held"] is not None else None
        st["proven_rate"] = _rate(st["proven"], st["judged"])
    return {"rules": rules, "with_routing": both, "without_routing": rules["default"], "events": events, "limit": limit}


def accuracy(journal: Journal, days: float = ACCURACY_DAYS, limit: int = ACCURACY_EVENTS, now: Optional[float] = None) -> Dict[str, Any]:
    """accuracy_between over the last `days` of this journal (at most `limit` routings and `limit` unrouted tasks)."""
    now = time.time() if now is None else now

    def query(sql: str, params: tuple) -> list:
        with journal._lock:  # may be called from a worker thread, as plan.milestones_of
            return [tuple(r) for r in journal._db.execute(sql, params).fetchall()]

    return {**accuracy_between(query, now - days * 86400, now + 1, limit), "days": days}
