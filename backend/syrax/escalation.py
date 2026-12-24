"""A second attempt by a stronger brain, when the first answer is unsure and trying again is safe (audit 2026-12-24).

Why. The audit found no escalation: an answer the journal itself rated `low` (certainty.py), an answer with a claim
no check could prove, and a line that only talks about the task ("No result to provide.") all went to the human as
they were, also when they came from a lighter brain the quota saver or a failover had put in front of the owner's
best one. The stronger brain was there and was never asked.

What it does. `decide(summary)` reads what one finished task did and returns `{to, why, trigger, from}`, the brain
to ask again and the reason, or None. It is pure: everything it knows is in `summary`, which `summarize` builds
from the journal. The rules, each of them tested:

1. At most once per human request: a task that is itself a second attempt, or that already has one, is never
   escalated.
2. Only a conversation task (a human waits on it). Own work has its own retries (autonomy.py).
3. Only a task that ended by itself, SUCCESS or PARTIAL. Never one ended by the human's stop, a deadline or a
   shutdown, and never one in which a permission was refused: the human said no, a second brain does not ask again.
4. Never when the task called a tool that is not read-only: a second run would repeat the side effect (a file
   written twice, a message sent twice). Tools that only read, and the quiet ones (terminate, ask_human), are fine.
5. A trigger must hold: the answer is a non-answer (claims.NON_ANSWER, the agent's own test); or the task ended
   PARTIAL because a claim was not proven (evidence); or its certainty is `low`.
6. A request budgeted `simple` (small talk) escalates only for a non-answer: a short reply of medium or low
   certainty to "thanks" is not worth the owner's best brain.
7. There must be a better brain to ask, and it must be able to take the call now (usable, its circuit not open),
   and not be the brain that answered:
   a. the first such brain that stands before the answering brain in the owner's order (the answer came from the
      quota saver, a failover or a measured choice, not from the owner's best available brain); else
   b. the brain with the best measured score for the request's skill, when that score is at least routing.MIN_GAP
      above the answering brain's and both have routing.MIN_GRADED graded cases (capability.profiles).
   Never a brain that stands after the answering one in the owner's order without such a measured lead.

`note(first_attempt)` is the request the second attempt receives: what was asked, that a first answer was judged
unsure and why, and to do the work again and verify it. The first transcript is not replayed, so the second brain
is not led by the first one's mistake.

`plan(journal, task_id, router)` is the one call for the end of a task: summarize, decide, note. It changes
nothing. The caller starts the second attempt with the note as the request (the human's own words stay `said`),
routes it with `Core._route(..., escalate_to=plan["to"])`, and journals `task.escalated {from, to, why,
first_task_id}` on the second task (`plan["event"]`). `outcomes` reads those events back for the rise ledger: how
often the second attempt ended with a higher certainty than the first. `SYRAX_ESCALATION=0` switches it off.
"""

from __future__ import annotations

import os
from typing import Any, Callable, Dict, List, Optional

from syrax import routing

LEVELS = {"low": 0, "medium": 1, "high": 2}
ENDED_ITSELF = ("SUCCESS", "PARTIAL")
QUIET_TOOLS = frozenset({"terminate", "ask_human"})  # certainty.QUIET: they neither read nor change anything
READ_ONLY_PHASES = ("observe", "verify")
NON_ANSWER_SHORT = 240  # agent.py's own bound: a longer text is a non-answer only when it opens as one
EVENTS_MAX = 2000
_CHUNK = 400


def enabled() -> bool:
    return os.getenv("SYRAX_ESCALATION", "1") != "0"


def non_answer(text: Optional[str]) -> bool:
    """Whether a final answer only talks about the task, by the agent's own test (claims.NON_ANSWER, agent.py's
    wrap-up check)."""
    from syrax.claims import NON_ANSWER

    text = str(text or "")
    return bool(text and NON_ANSWER.search(text) and (len(text) < NON_ANSWER_SHORT or NON_ANSWER.match(text)))


def trigger(summary: Dict[str, Any]) -> Optional[Dict[str, str]]:
    """{name, why} of what makes the first answer unsure (rule 5), or None."""
    if non_answer(summary.get("answer")):
        return {"name": "non_answer", "why": "the answer talks about the task instead of answering it"}
    if summary.get("status") == "PARTIAL" and summary.get("unproven"):
        return {"name": "unproven", "why": "a claim in the answer could not be proven from what the task did"}
    sure = summary.get("certainty") or {}
    if sure.get("level") == "low":
        return {"name": "low_certainty", "why": str(sure.get("why") or "the task's own evidence rates the answer low")}
    return None


def decide(summary: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The brain to ask again and why, `{to, why, trigger, from}`, or None (the rules are in the module docstring).

    `summary`: kind, status, certainty {level, why}, unproven (bool), answer (the final text), answered_by {brain:
    answers}, rule (the routing rule the task ran under), budget (simple | normal | hard), tools [{name, read_only}],
    order [{id, usable, circuit}] (the owner's enabled order as the router asks it), escalated (bool), ended_by
    (None, or what ended it from outside: human, deadline, shutdown, permission), skill and scores {brain: {score,
    n}} for that skill. A missing key reads as "not known", which never argues for an escalation."""
    if summary.get("escalated"):
        return None
    if summary.get("kind") != "conversation":
        return None
    if summary.get("status") not in ENDED_ITSELF or summary.get("ended_by"):
        return None
    if any(not t.get("read_only") for t in summary.get("tools") or [] if t.get("name") not in QUIET_TOOLS):
        return None
    hit = trigger(summary)
    if hit is None:
        return None
    if summary.get("budget") == "simple" and hit["name"] != "non_answer":
        return None
    answers = {p: n for p, n in (summary.get("answered_by") or {}).items() if p and n}
    if not answers:
        return None  # no brain answered (the instant path): nothing to do better
    main = max(answers, key=answers.get)
    order: List[dict] = [o for o in summary.get("order") or [] if o.get("id")]
    ids = [o["id"] for o in order]
    able = [o["id"] for o in order if o.get("usable") and o.get("circuit") != "open" and o["id"] != main]
    ahead = [p for p in able if main not in ids or ids.index(p) < ids.index(main)]
    if ahead:
        how = {"quota_saver": "the quota saver's lighter brain", "routed": "a measured choice"}.get(str(summary.get("rule")), "a failover")
        return {"to": ahead[0], "from": main, "trigger": hit["name"],
                "why": f"{hit['why']}; the answer came from {main} ({how}), and {ahead[0]} stands before it in the owner's order"}
    scores = summary.get("scores") or {}

    def score(p: str) -> Optional[float]:
        s = scores.get(p) or {}
        return s.get("score") if int(s.get("n") or 0) >= routing.MIN_GRADED else None

    mine = score(main)
    if mine is not None:
        better = [p for p in able if score(p) is not None and score(p) - mine >= routing.MIN_GAP]
        if better:
            to = max(better, key=lambda p: (score(p), -ids.index(p)))
            return {"to": to, "from": main, "trigger": hit["name"],
                    "why": f"{hit['why']}; {to} is measured better at {summary.get('skill')}: {score(to):.2f} over "
                           f"{scores[to]['n']} graded cases, {main} {mine:.2f} over {scores[main]['n']}"}
    return None


def note(first_attempt: Dict[str, Any]) -> str:
    """The request of the second attempt: what the human asked, that a first answer was judged unsure and why, and
    to do the work again and verify it. `first_attempt` is the summary (its `request`, and `trigger` or `certainty`
    for the reason); the first answer itself is left out on purpose."""
    asked = str(first_attempt.get("request") or "").strip()
    hit = first_attempt.get("trigger") if isinstance(first_attempt.get("trigger"), dict) else trigger(first_attempt)
    why = (hit or {}).get("why") or "it could not be confirmed"
    return (f"{asked}\n\n[SYRAX note, not the human's words] This is a second attempt at the request above. A first answer "
            f"was judged unsure: {why}. Do the work again from the start, check the result with a tool wherever a tool can "
            f"check it, and answer the request itself. Do not mention the first attempt.")


def summarize(journal: Any, task_id: str, router: Any = None, request: Optional[str] = None,
              profiles: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """The summary `decide` reads, built from the journal's record of one task (at most EVENTS_MAX of its events, one
    lookup for an escalation that names it, and the cached profiles). `request` is the human's own words when the
    caller has them; otherwise the task's (masked) goal."""
    from syrax import capability, phases

    task = journal.task(task_id) or {}
    events = journal.events(task_id, EVENTS_MAX)
    done: Dict[str, Any] = {}
    answered: Dict[str, int] = {}
    routed: Dict[str, Any] = {}
    budget, ended_by, final = "normal", None, None
    calls: Dict[Any, dict] = {}
    escalated = False
    for e in events:
        kind, p = e.get("type"), e.get("payload") or {}
        if kind == "task.completed":
            done = p
        elif kind == "final":
            final = p.get("text")
        elif kind == "brain.answered" and p.get("provider"):
            answered[p["provider"]] = answered.get(p["provider"], 0) + 1
        elif kind == "brain.routed":
            routed = p
        elif kind == "task.budget":
            budget = str(p.get("level") or budget)
        elif kind == "task.escalated":
            escalated = True
        elif kind == "permission.refused":
            ended_by = "permission"
        elif kind in ("task.cancelled", "task.failed", "task.interrupted"):
            ended_by = ended_by or str(p.get("error_class") or kind.split(".")[1])
        elif kind == "tool.started" and p.get("name"):
            args = p.get("args") if isinstance(p.get("args"), dict) else {}
            try:
                phase = phases.phase_of_tool(str(p["name"]), args)
            except Exception:
                phase = "act"  # unknown: assume it changed something, as certainty.py does
            calls[p.get("id")] = {"name": str(p["name"]), "read_only": phase in READ_ONLY_PHASES}
        elif kind in ("tool.completed", "tool.failed") and p.get("refused"):
            calls.pop(p.get("id"), None)  # a guard or the human refused it: it never ran
    if not escalated:
        with journal._lock:  # one bounded lookup, as routing.accuracy reads the journal
            escalated = journal._db.execute("SELECT 1 FROM events WHERE type='task.escalated' AND json_extract(payload,'$.first_task_id')=? "
                                            "LIMIT 1", (task_id,)).fetchone() is not None
    escalated = escalated or routed.get("rule") == "escalation"
    text = str(request or task.get("goal") or "")
    order: List[dict] = []
    if router is not None:
        store = getattr(router, "store", None)
        enabled_order = [p for p in getattr(store, "order", []) or [] if store.enabled(p)]
        last = getattr(router, "_last_resort", None)
        strong = [p for p in enabled_order if not (callable(last) and last(p))]
        now = capability.state(router, enabled_order)
        order = [{"id": p, "usable": bool((now.get(p) or {}).get("usable")), "circuit": (now.get(p) or {}).get("circuit", "closed")}
                 for p in strong + [p for p in enabled_order if p not in strong]]
    skill = str((routed.get("needs") or {}).get("skill") or routed.get("skill") or routing.skill_of(text)[0])
    if profiles is None:
        try:
            profiles = capability.profiles(journal, router)
        except Exception:
            profiles = {}
    scores = {}
    for pid, prof in ((profiles or {}).get("brains") or {}).items():
        s = ((prof.get("measured") or {}).get("skills") or {}).get(skill) or {}
        scores[pid] = {"score": s.get("score"), "n": int(s.get("n") or 0)}
    status = str(task.get("status") or done.get("status") or "")
    return {
        "task_id": task_id, "kind": task.get("kind"), "status": status, "request": text,
        "certainty": done.get("certainty"), "unproven": bool(done.get("check") or done.get("reason") == "claim_unproven"),
        "answer": done.get("result") if done.get("result") is not None else final,
        "answered_by": answered, "rule": routing.rule_of(routed) if routed else "default", "budget": budget,
        "tools": list(calls.values()), "order": order, "escalated": bool(escalated),
        "ended_by": ended_by if (ended_by == "permission" or status not in ENDED_ITSELF) else None,
        "skill": skill, "scores": scores,
    }


def plan(journal: Any, task_id: str, router: Any = None, request: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """The one call for the end of a task: None, or {to, from, why, trigger, first_task_id, note, event}. `note` is
    the second attempt's request; `event` is the payload to journal as `task.escalated` on the second task. Reads
    only; never raises (an escalation is an extra, never the reason a finished task goes wrong)."""
    if not enabled():
        return None
    try:
        summary = summarize(journal, task_id, router, request)
        choice = decide(summary)
        if choice is None:
            return None
        text = note({**summary, "trigger": trigger(summary)})
        return {**choice, "first_task_id": task_id, "note": text,
                "event": {"from": choice["from"], "to": choice["to"], "why": choice["why"], "first_task_id": task_id}}
    except Exception as e:
        from app.logger import logger

        logger.warning(f"escalation not planned: {e}")
        return None


def outcomes(query: Callable[[str, tuple], list], t0: float, t1: float) -> Dict[str, int]:
    """The escalations journaled in [t0, t1) against how both attempts ended: {"escalations", "compared", "higher",
    "same", "lower"}. Each `task.escalated` event sits on the second task and names the first (`first_task_id`);
    `compared` are those where both tasks completed with a certainty, `higher` those whose second attempt was rated
    above the first. A fixed number of queries: no query per escalation."""
    pairs = [(second, first) for second, first in query(
        "SELECT task_id, json_extract(payload,'$.first_task_id') FROM events WHERE type='task.escalated' AND ts>=? AND ts<? "
        "ORDER BY id DESC LIMIT 2000", (t0, t1)) if second and first]
    out = {"escalations": len(pairs), "compared": 0, "higher": 0, "same": 0, "lower": 0}
    ids = sorted({t for pair in pairs for t in pair})
    level: Dict[str, str] = {}
    for i in range(0, len(ids), _CHUNK):
        chunk = tuple(ids[i:i + _CHUNK])
        for tid, lv in query("SELECT task_id, json_extract(payload,'$.certainty.level') FROM events WHERE type='task.completed' "
                             f"AND task_id IN ({','.join('?' * len(chunk))}) ORDER BY id", chunk):
            if lv in LEVELS:
                level[tid] = lv
    for second, first in pairs:
        if second in level and first in level:
            out["compared"] += 1
            a, b = LEVELS[level[first]], LEVELS[level[second]]
            out["higher" if b > a else "same" if b == a else "lower"] += 1
    return out
