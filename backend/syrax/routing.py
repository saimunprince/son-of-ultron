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

Audit 2026-12-24, second part (docs/ADAPTIVE_ROUTING.md). The measured choice above
knew one thing about a request, its kind, and one thing about a brain, its pass rate
on quality cases of that kind. `requirements` says what a request needs before any
brain is asked (the skill, tools, vision, how much context, the risk, whether it must
stay on this computer), and `choose` picks the first brain from those needs and from
the measured profiles of capability.py: hard constraints first, then the owner's
order, which stands unless measured numbers with enough samples say otherwise.
`SYRAX_ADAPTIVE_ROUTING=0` restores the single rule `preferred`.
"""

from __future__ import annotations

import os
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


# ——— what a request needs (audit 2026-12-24) ———

# The kinds of work a brain is measured at (capability.CASE_SKILL maps every quality case to one) and a request is
# read as needing. "other" is not a skill: a request that matches nothing asks for no skill in particular, and a case
# that tests none (a file renamed, a word counted) says nothing about one.
SKILLS = ("coding", "reasoning", "research", "planning", "mathematics", "data_analysis", "tool_use", "other")

_CODE = re.compile(r"\b(code|coding|program|programs|python|javascript|typescript|script|scripts|function|functions|bug|bugs|debug|"
                   r"compile|refactor|implement|unit tests?|pytest|tests? fail\w*|failing tests?|traceback|stack ?trace|exception|regex|"
                   r"algorithm|repo|repository|commit|pull request|code likh\w*|bug fix\w*)\b|[\w-]+\.(?:py|js|ts|tsx|go|rs|cpp|sh)\b", re.I)
_RESEARCH = re.compile(r"\b(research|investigate|sources?|cite|citation|look up|find out|latest|news|web search|search (?:the web|online)|"
                       r"gobeshona|khobor|khoj\w*|khuj\w*)\b", re.I)
_DATA = re.compile(r"\b(csv|tsv|xlsx|excel|spreadsheet|dataset|data ?set|table|tables|rows?|columns?|chart|plot|graph|statistics|"
                   r"pivot|group by|talika)\b|(?<![.\w])logs?\b(?!\.\w)", re.I)  # "the log", "the logs"; not the file name old.log
_AGGREGATE = re.compile(r"\b(sum|total|totals|average|mean|median|count of|how many|percentage of|gor|mot)\b", re.I)
_MATH = re.compile(r"\b(calculate|calculation|compute|solve|equation|integral|derivative|factorial|prime|primes|square root|percent|"
                   r"percentage|multiply|multiplied by|divide|divided by|math|maths|arithmetic|algebra|gun kor\w*|jog kor\w*|"
                   r"biyog kor\w*|bhag kor\w*|koto hoy|hisab kor\w*)\b|\d\s*[-+*/x^%]\s*\d", re.I)
_NUMBERS = re.compile(r"(?<![\w.])\d+(?:[.,]\d+)?(?![\w])")
_PLAN = re.compile(r"\b(plan|plans|planning|steps|step by step|schedule|strategy|roadmap|itinerary|timeline|milestones?|agenda|"
                   r"porikolpona|rutin|routine|dhap)\b", re.I)
_REASON = re.compile(r"\b(prove|derive|compare|trade-?offs?|pros and cons|which is better|logic|logical|deduce|tulona)\b", re.I)
# an image the brain must look at: only a request that says so in words; an attached image is told by the caller
_LOOK = re.compile(r"\b(screenshot|what(?:'s| is) on (?:my|the) screen|look at (?:my|the|this) (?:screen|image|picture|photo)|"
                   r"this (?:image|picture|photo)|in the (?:image|picture|photo)|chobi\w*)\b", re.I)
LARGE_TOKENS = 4000  # a request of this size carries pasted text: a brain with a small request limit loses part of it
MEDIUM_TOKENS = 600


def _data_words(text: str, numbers: int) -> Optional[str]:
    m = _DATA.search(text)
    if m:
        return m.group(0)
    m = _AGGREGATE.search(text)  # "the average of the column" is data; "the average of 4, 8 and 12" is arithmetic
    return m.group(0) if m and numbers < 2 else None


def _math_words(text: str, numbers: int) -> Optional[str]:
    m = _MATH.search(text)
    if m:
        return m.group(0)
    m = _AGGREGATE.search(text)
    return m.group(0) if m and numbers >= 2 else None


# The one table from a request's words to the skill it needs: the first row that matches wins, in this order. Each
# row: the skill, what it looks at, and the test (text, kind, level, steps, numbers) -> the words that matched or None.
SKILL_TABLE = (
    ("coding", "a word for code, a program or its tests, or a source file's name",
     lambda text, kind, level, steps, numbers: (_CODE.search(text) or [None])[0]),
    ("research", "a word for looking something up, or the kind `research` (kind_of)",
     lambda text, kind, level, steps, numbers: (_RESEARCH.search(text) or [None])[0] or ("kind research" if kind == "research" else None)),
    ("data_analysis", "a word for data (csv, table, rows, logs, chart), or an aggregate (sum, average) with no numbers given",
     lambda text, kind, level, steps, numbers: _data_words(text, numbers)),
    ("mathematics", "a word for calculating, an arithmetic expression, or an aggregate of numbers given in the request",
     lambda text, kind, level, steps, numbers: _math_words(text, numbers)),
    ("planning", "a word for a plan, steps, a schedule or a strategy",
     lambda text, kind, level, steps, numbers: (_PLAN.search(text) or [None])[0]),
    ("reasoning", "the level `hard`, several steps, or a word for proving or comparing",
     lambda text, kind, level, steps, numbers: ("level hard" if level == "hard" else f"{steps} steps" if steps >= 2
                                                else (_REASON.search(text) or [None])[0])),
)


def skill_of(text: str, kind: Optional[str] = None, level: str = "normal", steps: int = 0) -> tuple:
    """(skill, the words or the fact that decided it) for one request, by SKILL_TABLE; ("other", None) when no row
    matches (whether it then needs tools is `requirements`' business)."""
    text = str(text or "")
    kind = kind or kind_of(text)
    numbers = len(_NUMBERS.findall(text))
    for skill, _, test in SKILL_TABLE:
        hit = test(text, kind, level, steps, numbers)
        if hit:
            return skill, str(hit).lower()
    return "other", None


def _steps_of(why: Any) -> int:
    """How many steps complexity.assess counted, from its reasons ("3 steps", "several steps")."""
    for w in why or []:
        m = re.match(r"(\d+) steps$", str(w))
        if m:
            return int(m.group(1))
    return 0


def requirements(intent_record: Optional[dict], budget: Optional[dict], kind: Optional[str], task_kind: str = "conversation",
                 text: str = "", local_only: bool = False, has_image: bool = False) -> Dict[str, Any]:
    """What the brain must be able to do for one task, from what is known before it starts: the intent record
    (understand.read, or None: conftest switches it off, and own work has none), the budget (complexity.budget, or
    None), the kind of work (kind_of) and the task's kind. `text` is the request (the record's `goal` is cut short);
    `local_only` is the privacy reading of another module, handed in by the caller; `has_image` says an image is
    attached. Returns {skill, skill_why, kind, level, needs_tools, needs_vision, context: {tokens, size}, risk,
    local_only, clarify}. Pure: no journal, no brain."""
    record = intent_record or {}
    text = str(text or record.get("goal") or "")
    kind = kind or record.get("kind") or kind_of(text)
    level = str((budget or {}).get("level") or record.get("level") or "normal")
    steps = _steps_of((budget or {}).get("why"))
    effect = next((i.get("value") for i in record.get("inferred") or [] if i.get("what") == "effect"), None)
    if record.get("ambiguities") and steps >= 2 and level != "hard":
        steps = 0  # steps that can be read two ways are a question to ask, not a chain to reason through
    skill, why = skill_of(text, kind, level, steps)
    acts = False
    try:
        from syrax import complexity  # complexity imports this module at its top, so not the other way round

        acts = bool(complexity.acts(text) or complexity.continues(text))
    except Exception:
        pass
    # anything but pure chat: own work always acts; a human's request when its kind, its words or its effect say so
    needs_tools = task_kind != "conversation" or kind != "chat" or acts or bool(effect) or skill not in ("other", "reasoning")
    if skill == "other" and needs_tools:
        skill, why = "tool_use", "it acts on the machine and names no other skill"
    tokens = 0
    if text:
        from syrax.brains import count_tokens  # SYRAX's own counter (o200k): a count of the request, not of the reply

        tokens = count_tokens(text)
    risk = "destructive" if effect == "destroys something" else "changes" if effect else "none"
    return {
        "skill": skill, "skill_why": why, "kind": kind, "level": level,
        "needs_tools": needs_tools,
        "needs_vision": bool(has_image or _LOOK.search(text)),
        "context": {"tokens": tokens, "size": "large" if tokens >= LARGE_TOKENS else "medium" if tokens >= MEDIUM_TOKENS else "small"},
        "risk": risk, "local_only": bool(local_only), "clarify": bool(record.get("clarify")),
    }


# ——— the adaptive choice (audit 2026-12-24) ———

RELIABILITY_FLOOR = 0.5      # answers out of answers + failovers
RELIABILITY_MIN_CALLS = 10   # calls in the last RELIABILITY_HOURS a brain needs before its reliability is judged
RELIABILITY_HOURS = 24.0
LATENCY_MIN_ANSWERS = MIN_GRADED  # answers a brain needs before its p50 may break a tie
FREE_TIERS = ("local", "no-key", "free")


def adaptive() -> bool:
    return os.getenv("SYRAX_ADAPTIVE_ROUTING", "1") != "0"


def choose(order: List[str], needs: Dict[str, Any], profiles: Optional[Dict[str, dict]] = None,
           state: Optional[Dict[str, dict]] = None) -> Dict[str, Any]:
    """The brain to try first for a task with these `needs` (requirements), or None to keep the owner's order.

    `order` is the owner's order of enabled brains; `profiles` is capability.profiles(...)["brains"] ({brain:
    {declared, measured}}); `state` is capability.state(...) ({brain: {usable, circuit}}), what each brain can take
    right now. A brain missing from either is unknown: nothing excludes it and nothing prefers it.

    1. Hard constraints, in this order; each removes brains from the candidates, and one that would remove them all
       is listed in `unmet` and dropped (the owner's order then stands for it):
       privacy (`local_only`: only a brain on this computer that can take the call; when there is none the result
       says `privacy_unmet` and no brain is removed), tools (`needs_tools`: not a plain-chat brain), vision
       (`needs_vision`), context (the request's tokens over a brain's configured request limit), circuit (open).
    2. The candidates keep the owner's order, last resorts after the others, as the router asks them. The first of
       them stays first unless
       a. measured skill: another candidate that can take the call now has a score for the needed skill at least
          MIN_GAP above the first's, both over at least MIN_GRADED graded cases (never for "other", which is no
          skill). Among several such, those within MIN_GAP of the best are a tie: the faster p50 first (when each
          has LATENCY_MIN_ANSWERS answers), then a free or local brain before a paid one, then the higher score,
          then the owner's order. Latency and cost only break ties; they never override a measured gap;
       b. reliability: the first answered under RELIABILITY_FLOOR of at least RELIABILITY_MIN_CALLS calls in the last
          RELIABILITY_HOURS, and another candidate that can take the call answered at or above the floor of as
          many: the first such in the owner's order.
       A brain under the floor is never the target of (a).
    3. When a constraint removed the first brain and neither (a) nor (b) applies, the first candidate left goes
       first (rule constraint), unless it is a last resort: last resorts are fallbacks, asked in the owner's order as
       the router asks them (with no key at all, anonymous chat still answers before the local brain is waited
       for). Privacy is the exception: a request that must stay here goes to the local brain, last resort or not.
    Returns {brain, rule (default | routed | reliability | constraint), why, skill, first, allowed (the candidates
    in the owner's order), candidates (each with the numbers used and their n), excluded {brain: why}, met (the
    constraints that removed a brain), unmet, privacy_unmet}. `brain` is None for rule default."""
    profiles, state = profiles or {}, state or {}
    skill = str(needs.get("skill") or "other")

    def declared(p: str) -> dict:
        return (profiles.get(p) or {}).get("declared") or {}

    def measured(p: str) -> dict:
        return (profiles.get(p) or {}).get("measured") or {}

    def ready(p: str) -> bool:
        return bool((state.get(p) or {}).get("usable", True))

    def score(p: str) -> tuple:
        s = (measured(p).get("skills") or {}).get(skill) or {}
        n = int(s.get("n") or 0)
        return (s.get("score") if n >= MIN_GRADED else None), n

    def reliability(p: str) -> tuple:
        r = measured(p).get("reliability_recent") or {}
        n = int(r.get("n") or 0)
        return (r.get("value") if n >= RELIABILITY_MIN_CALLS else None), n

    def p50(p: str) -> tuple:
        lat = measured(p).get("latency_ms") or {}
        n = int(lat.get("n") or 0)
        return (lat.get("p50") if n >= LATENCY_MIN_ANSWERS else None), n

    strong = [p for p in order if not declared(p).get("last_resort")]
    asked = strong + [p for p in order if p not in strong]  # the order the router asks them in
    out: Dict[str, Any] = {"brain": None, "rule": "default", "why": "the owner's order", "skill": skill, "first": asked[0] if asked else None,
                           "allowed": list(order), "candidates": [], "excluded": {}, "unmet": [], "met": [], "privacy_unmet": False}
    if not asked:
        return out
    left = list(asked)

    def keep(name: str, ok: Callable[[str], bool], why: Callable[[str], str]) -> None:
        nonlocal left
        passed = [p for p in left if ok(p)]
        if not passed:
            out["unmet"].append(name)
            return
        for p in left:
            if p not in passed:
                out["excluded"][p] = why(p)
        if len(passed) < len(left):
            out["met"].append(name)
        left = passed

    if needs.get("local_only"):
        here = [p for p in left if declared(p).get("local") and ready(p)]
        if here:
            keep("privacy", lambda p: p in here, lambda p: "not on this computer, and the request must stay here")
        else:
            out["privacy_unmet"] = True
            out["unmet"].append("privacy")
    if needs.get("needs_tools"):
        keep("tools", lambda p: declared(p).get("tools", True), lambda p: "plain chat only: it cannot be given tools")
    if needs.get("needs_vision"):
        keep("vision", lambda p: declared(p).get("vision", True), lambda p: "it cannot read an image")
    tokens = int((needs.get("context") or {}).get("tokens") or 0)
    if tokens:
        keep("context", lambda p: not declared(p).get("max_request_tokens") or tokens <= declared(p)["max_request_tokens"],
             lambda p: f"the request ({tokens} tokens) is over its request limit ({declared(p)['max_request_tokens']})")
    keep("circuit", lambda p: (state.get(p) or {}).get("circuit") != "open", lambda p: "its circuit is open after repeated failures")

    first = left[0]
    out["first"] = first
    out["allowed"] = [p for p in order if p in left]
    for p in left:
        (s, sn), (r, rn), (ms, mn) = score(p), reliability(p), p50(p)
        out["candidates"].append({"id": p, "skill_score": s, "skill_n": sn, "reliability": r, "reliability_n": rn, "p50_ms": ms,
                                  "latency_n": mn, "tier": declared(p).get("tier"), "usable": ready(p)})

    def under_floor(p: str) -> bool:
        r, _ = reliability(p)
        return r is not None and r < RELIABILITY_FLOOR

    s_first, n_first = score(first)
    if skill != "other" and s_first is not None:
        better = [p for p in left[1:] if score(p)[0] is not None and ready(p) and not under_floor(p) and score(p)[0] - s_first >= MIN_GAP]
        if better:
            top = max(score(p)[0] for p in better)
            tie = [p for p in better if top - score(p)[0] < MIN_GAP]
            timed = all(p50(p)[0] is not None for p in tie)
            pick = sorted(tie, key=lambda p: (p50(p)[0] if timed else 0, declared(p).get("tier") not in FREE_TIERS,
                                              -score(p)[0], left.index(p)))[0]
            out.update(brain=pick, rule="routed",
                       why=f"measured {skill}: {pick} {score(pick)[0]:.2f} over {score(pick)[1]} graded cases, {first} "
                           f"{s_first:.2f} over {n_first}")
            return out
    if under_floor(first):
        steady = [p for p in left[1:] if ready(p) and reliability(p)[0] is not None and reliability(p)[0] >= RELIABILITY_FLOOR]
        if steady:
            r, n = reliability(first)
            out.update(brain=steady[0], rule="reliability",
                       why=f"{first} answered {r:.0%} of its {n} calls in the last {RELIABILITY_HOURS:g} h; {steady[0]} "
                           f"{reliability(steady[0])[0]:.0%} of {reliability(steady[0])[1]}")
            return out
    if first != asked[0] and (not declared(first).get("last_resort") or "privacy" in out["met"]):
        out.update(brain=first, rule="constraint", why=f"{asked[0]} cannot take this request: {out['excluded'].get(asked[0])}")
    return out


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


def rule_of(payload: dict) -> Optional[str]:
    """Which rule wrote a brain.routed event, from its `reason` and, since the adaptive choice, its `rule`. The
    adaptive rules that put another brain first (a measured skill, reliability, a constraint) are all "routed", as
    the measured choice before them. An event of rule "default" journals a decision to keep the human's order (it
    carries what the request needed): its task counts as "default". None for a second attempt's event (rule
    "escalation"): that brain was chosen by escalation.py and is measured there, not as routing."""
    payload = payload or {}
    reason = str(payload.get("reason") or "")
    if reason.startswith("quota saver"):
        return "quota_saver"
    if reason.startswith("self_change_brain"):
        return "self_change"
    if payload.get("rule") == "default":
        return "default"
    if payload.get("rule") == "escalation":
        return None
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
    for tid, brain, reason, rule in query(
            "SELECT task_id, json_extract(payload,'$.brain'), json_extract(payload,'$.reason'), json_extract(payload,'$.rule') FROM events "
            "WHERE type='brain.routed' AND task_id IS NOT NULL AND ts>=? AND ts<? ORDER BY id DESC LIMIT ?", (t0, t1, limit)):
        events += 1
        routed.setdefault(tid, (rule_of({"reason": reason, "rule": rule}), brain))  # newest first: the routing in force when it ended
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
        if rule is None or (tid not in routed and tid in routed_before):
            continue  # a second attempt (escalation.py measures those), or routed before the newest `limit` events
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
