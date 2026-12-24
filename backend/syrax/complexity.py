"""How much a request needs, read from its words before any brain is asked (2026-12-15).

Why. Every conversation request got the same budget: the agent's full step limit and an 8,192-token answer, on the
owner's best (and scarcest) brain unless it was plain small talk. Live 2026-10-03 a failover brain called
self_inspect twice to answer "Reply with the single word: ready"; nothing bounded that. Idea from OpenUltron's
query-complexity routing (Apache-2.0); this code is SYRAX's own.

What it does. `assess(text)` puts a request in one of three levels from its words alone (no model call):
- simple: one short question or remark with nothing to do on the machine: no file, code, app, search or several
  steps in it. It gets a small budget (`BUDGETS`): SIMPLE_STEPS steps and SIMPLE_TOKENS answer tokens, and a lighter
  brain first when one can take the call (routing.quota_saver), so the best brain's free quota is kept for work.
- hard: several steps, a long brief, or code/research work. Nothing is cut; the level is journaled.
- normal: everything else. Nothing is cut.
A wrong "simple" costs a PARTIAL answer after SIMPLE_STEPS steps, so the test is strict and anything doubtful is
normal. Only a human's request (a conversation) is budgeted; own work and quality cases keep their limits, and a
caller that sets its own step limit keeps it. Each budget is journaled (`task.budget`) with its reasons, so the
journal can say later whether simple requests really ended inside it (rise.simple_budget_overrun reads it).
`SYRAX_COMPLEXITY=0` switches it off.

Audit 2026-12-24. Four requests were budgeted simple that are not: "Who is the prime minister of Bangladesh now?"
(routing.kind_of calls it research), "Kal Dhaka te brishti hobe?" (tomorrow's weather), "amar laptop ta slow keno"
(a diagnosis of the owner's own machine) and "Give me a full history of the Roman empire" (1,500 answer tokens).
A request is now simple only when routing.kind_of calls it chat too, and three more things make it normal: it asks
about the present or a fact that changes, it asks for a long answer, or it asks about the owner's own machine or
things. `continues(text)` and `acts(text)` say what `assess` found, in the request's own words, to the callers that
need one of those reasons alone: the quota saver (a short "yes, do it" or "fix it" keeps the best brain, since it
continues an earlier, possibly large, request) and understand.py."""

from __future__ import annotations

import os
import re
from typing import Any, Dict, List, Optional

from syrax import routing  # routing never imports this module at its top: the quota saver is told what it needs

SIMPLE_STEPS = 6
SIMPLE_TOKENS = 1500
SIMPLE_MAX_WORDS = 16
HARD_WORDS = 60
BUDGETS: Dict[str, Dict[str, Optional[int]]] = {
    "simple": {"max_steps": SIMPLE_STEPS, "max_tokens": SIMPLE_TOKENS},
    "normal": {"max_steps": None, "max_tokens": None},  # None: the agent's and the router's own limits
    "hard": {"max_steps": None, "max_tokens": None},
}

_WORK = re.compile(r"\b(open|launch|play|pause|run|install|download|upload|delete|remove|create|make|build|write|edit|fix|rename|move|copy|"
                   r"save|send|email|mail|message|search|research|look up|find|check|test|deploy|commit|push|schedule|remind|book|order|buy|"
                   r"summari[sz]e|translate|compare|analy[sz]e|calculate|compute|convert|plan|draft|list|show|read|scan|watch|follow|"
                   r"screenshot|click|type|volume|close|update|change|set|add|start|restart|kill|clear|reset|turn|enable|disable|switch|shut|lock|unlock|"
                   r"mute|unmute|take|print|share|merge|revert|restore|clean|tidy|connect|disconnect|increase|decrease|bondho|chalu|kholo|khulo|banao|likho|pathao|khoj\w*|dekhao|muche|chalao|koro|kore dao)\b", re.I)
_THINGS = re.compile(r"\b(file|files|folder|directory|code|script|function|bug|error|repo|branch|test|tests|csv|json|pdf|doc|sheet|table|"
                     r"website|page|url|link|app|window|screen|clipboard|calendar|inbox|feed|news|latest|today's|price|weather|"
                     r"source|sources|report|presentation|database|server|log|logs)\b|[\w-]+\.(?:py|js|ts|md|txt|json|csv|pdf|html|sh)\b|https?://|[~/\\][\w.-]+[/\\]", re.I)
_STEPS = re.compile(r"\b(and then|then|after that|afterwards|first|second|finally|step by step|also|as well as|tarpor|erpor)\b|\n\s*(?:[-*•]|\d+[.)])\s", re.I)
_DEEP = re.compile(r"\b(research|investigate|in depth|in detail|detailed|thorough\w*|comprehensive|step by step|refactor|implement|design|"
                   r"architecture|migrate|debug|benchmark|audit|prove|derive|essay|report|plan for|strategy|compare .+ (?:and|with|vs))\b", re.I)
# a short message that leans on what came before ("yes, do it", "again", "and that one?") continues an earlier request,
# which may be a long one: it is never budgeted as simple
_REFERS = re.compile(r"\b(yes|yeah|yep|ok|okay|sure|do it|go ahead|go on|continue|proceed|again|retry|same|that|this|it|them|those|"
                     r"these|one|hae|ha|hyan|thik ache|koro|kore felo|kore dao|abar)\b", re.I)
_MEMORY = re.compile(r"\b(remember|forget|recall|mone rakh\w*|bhule ja\w*|what do you know about me|my name)\b", re.I)
# the present, or a fact that changes: the answer is on the web or the machine, not in the brain, and reading it
# takes steps ("who wrote Hamlet" has one answer for ever; "who is the prime minister now" does not)
_PRESENT = re.compile(r"\b(now|right now|today|tonight|tomorrow|yesterday|currently|current|latest|recent|recently|this (?:week|month|year|morning|"
                      r"evening)|next (?:week|month|year)|aaj|aj|ajke|ajker|kal|kalke|agamikal|gotokal|ekhon|akhon|price|prices|cost|costs|dam|"
                      r"rate|score|weather|forecast|temperature|rain|raining|brishti|abohawa|gorom|thanda|who is|who are|who's|"
                      r"how much is|how much are|how much does|koto taka|dam koto)\b", re.I)
# a long answer does not fit SIMPLE_TOKENS, however short the request for it is
_LONG = re.compile(r"\b(full (?:history|story|list|guide|explanation|details?)|complete (?:history|story|list|guide)|whole (?:history|story)|"
                   r"everything (?:about|on|you know)|explain in detail|in detail|all the|all about|every \w+ (?:of|in|about)|"
                   r"sob ?kichu|shob ?kichu|puro (?:itihash|golpo|list)|bistarito)\b", re.I)
# the owner's own machine or things, or a question why something is as it is there: a diagnosis reads the machine
_OWN = re.compile(r"\b(?:my|amar|amader|our) (?:\w+ )?(?:laptop|computer|pc|desktop|machine|phone|mobile|tablet|internet|net|wifi|wi-fi|router|"
                  r"network|printer|battery|disk|drive|screen|monitor|keyboard|mouse|mic|microphone|speaker|speakers|camera|account|site|website|"
                  r"server|app)\b|\b(keno|kno|slow|lagging|laggy|hang|hanging|hangs|freez\w*|crash\w*|not working|isn'?t working|doesn'?t work|"
                  r"won'?t (?:start|open|turn on|boot|connect|load)|kaj korche na|kaj kore na|kaj korchhe na|cholche na|chole na|hocche na)\b", re.I)


def enabled() -> bool:
    return os.getenv("SYRAX_COMPLEXITY", "1") != "0"


def _words(m: Optional[re.Match]) -> Optional[str]:
    return m.group(0).strip().lower() if m else None


def continues(text: str) -> Optional[str]:
    """The words by which a request leans on what came before ("yes", "do it", "that", "abar"), or None."""
    return _words(_REFERS.search(str(text or "")))


def acts(text: str) -> Optional[str]:
    """The word by which a request asks for an action ("fix", "deploy", "pathao"), or None."""
    return _words(_WORK.search(str(text or "")))


def assess(text: str) -> Dict[str, Any]:
    """{level, why}: `level` is simple, normal or hard; `why` lists what decided it."""
    raw = str(text or "").strip()
    words = raw.split()
    why: List[str] = []
    steps = len(_STEPS.findall(raw))
    sentences = len([s for s in re.split(r"[.!?\n]+", raw) if len(s.split()) >= 3])
    if len(words) >= HARD_WORDS:
        why.append(f"{len(words)} words")
    if steps >= 2:
        why.append(f"{steps + 1} steps")
    if _DEEP.search(raw):
        why.append("asks for deep work")
    if why:
        return {"level": "hard", "why": why}
    if not words:
        return {"level": "normal", "why": ["empty"]}
    blockers = [name for name, hit in (
        (f"over {SIMPLE_MAX_WORDS} words", len(words) > SIMPLE_MAX_WORDS),
        ("more than one sentence", sentences > 1),
        ("several steps", steps >= 1),
        ("asks for an action", bool(_WORK.search(raw))),
        ("names something on the machine or the web", bool(_THINGS.search(raw))),
        ("is about memory", bool(_MEMORY.search(raw))),
        ("leans on what came before", bool(_REFERS.search(raw))),
        ("holds a number to work with", bool(re.search(r"\d{3,}|\d\s*[-+*/x^%]\s*\d", raw))),
        ("asks about the present or a fact that changes", bool(_PRESENT.search(raw))),
        ("asks for a long answer", bool(_LONG.search(raw))),
        ("asks about the owner's own machine or things", bool(_OWN.search(raw))),
        # last, so the reasons above (the ones a reader acts on) come first in the journal's four
        ("is not small talk by its kind", routing.kind_of(raw) != "chat"),
    ) if hit]
    if blockers:
        return {"level": "normal", "why": blockers}
    return {"level": "simple", "why": ["one short question or remark, nothing to do on the machine"]}


def budget(text: str, kind: str = "conversation", own_steps: Optional[int] = None) -> Dict[str, Any]:
    """The budget of a task: {level, why, max_steps, max_tokens}; None means "the usual limit". Only a human's
    request is budgeted, and never under a step limit its caller chose."""
    if not enabled() or kind != "conversation":
        return {"level": "normal", "why": ["not a human request" if kind != "conversation" else "off"], "max_steps": own_steps, "max_tokens": None}
    a = assess(text)
    b = BUDGETS[a["level"]]
    return {**a, "max_steps": own_steps or b["max_steps"], "max_tokens": b["max_tokens"]}
