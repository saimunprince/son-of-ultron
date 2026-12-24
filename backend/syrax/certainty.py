"""How sure an answer is, from what the task did (EVOLUTION_PLAN directions 23 uncertainty estimation and 67 uncertainty
annotations): answers carried no uncertainty, and a reply from the model's own knowledge read exactly like one a tool
had just measured. Each finished task gets a level and the reason, read only from its journaled events, never from a
brain:

  high    every change was read back after it (or its tests passed in the same call), or the answer rests on successful readings (a file, the web, a sensor)
  medium  something was changed and not read back afterwards; or the answer is the model's own, with no tool at all
  low     the task did not end SUCCESS, a check of the agent's still rejected a claim, or a failed call was never
          followed by a successful one of the same tool

Journaled on task.completed as `certainty` and shown to the human as one line after a conversation's answer. Pure code.

Audit 2026-12-24 (outcome verification). Why: the level was one word for the whole task, and nothing in it said which
part of what the request asked had been checked. What: `assess` takes the verdict of outcome.assess (the request's
criteria judged against the same events) when there is one. A criterion that is not met forces `low`; a verdict
`verified` that rests on a tool's evidence (not only on the shape of the answer) supports `high`; and the reason
carries the per-criterion view, `checks`: "verified: ...; not checked: ...; not met: ...". `line` keeps the whole
notice to one line of at most LINE_MAX characters. `calls` and `readback` are the reading of the events that `assess`
always did, now named so outcome.py asks them instead of repeating them."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

QUIET = frozenset({"terminate", "ask_human"})
# apply_patch runs the covering tests itself and says "TESTS PASS: ..." (quality run #57, 2026-12-09: a patch whose
# test passed in the same call was labelled "not read back")
TESTED = re.compile(r"^TESTS PASS\b", re.M)
LEVELS = ("high", "medium", "low")
LINE_MAX = 160  # the notice under an answer is one line a human reads at a glance
# a verdict that only measured the answer's own text says nothing about whether the answer is true
FORM_ONLY = frozenset({"final_form", "final_limit", "final_language"})


# Quality run #70 (audit 2026-12-24): code that writes a file and then reads the same file back in the same call
# has checked its own change, and code that only writes has not. What is read after the last write: a read call
# (`.read(`, `json.load(`, `read_csv(`) that names the file written is a read-back ("yes"); a read call that names
# no file (the path is in a variable) cannot be decided ("maybe"); no read call is none (None).
_CODE_READS = re.compile(r"\.read(?:_text|_bytes|line|lines)?\(|\b(?:json|pickle|yaml|toml)\.(?:load|safe_load)\(|\bread_(?:csv|json|excel|parquet)\(|\bcsv\.(?:reader|DictReader)\(")
_CODE_WRITE_CALL = re.compile(r"\.write\(|\.save\(")
_FILE_NAME = re.compile(r"['\"]([^'\"\n]*?[\w-]+\.[A-Za-z]\w{0,5})['\"]")


def self_read(code: str, name: Optional[str] = None) -> Optional[str]:
    """Whether python code reads back the file it wrote, after writing it: "yes", "maybe" or None (see above).
    `name` is the file to look for; without it, any file name the code spells out before its last write."""
    from syrax.phases import CODE_WRITES

    text = str(code or "")
    # not guard.FILE_WRITE: its `open(` takes the "a" of open('a.txt') for a mode, which would make a plain read a write
    ends = [m.end() for rx in (CODE_WRITES, _CODE_WRITE_CALL) for m in rx.finditer(text)]
    if not ends:
        return None
    tail = text[max(ends):]
    if not _CODE_READS.search(tail):
        return None
    names = [name] if name else [n.replace("\\", "/").rsplit("/", 1)[-1] for n in _FILE_NAME.findall(text[:max(ends)])]
    return "yes" if any(n and n in tail for n in names) else "maybe"


def _phase(name: str, args: Dict[str, Any]) -> str:
    try:
        from syrax.phases import phase_of_tool

        return phase_of_tool(name, args)
    except Exception:
        return "act"  # unknown: assume it changed something (the cautious reading)


def _not_run(payload: dict) -> bool:
    try:
        from syrax.claims import not_run

        return not_run(payload)
    except Exception:
        return False


def calls(events: List[dict]) -> List[dict]:
    """One task's tool calls in order, from its events (oldest first: tool.started, tool.completed, tool.failed):
    each {"name", "args", "phase" (act, observe or verify), "ok" (None while no result is journaled), "tested" (its
    own tests passed in the same call), "event" and "seq" (the journal's id and order of its result, of its start
    until then), "out" (the result's text, for a check to read; never copied anywhere)}. `terminate` and `ask_human`
    are no work, and a call a guard or the human refused is no attempt: neither is listed."""
    out: List[dict] = []
    by_id: Dict[Any, dict] = {}
    for e in events:
        kind, p = e.get("type"), e.get("payload") or {}
        name = str(p.get("name") or "")
        if not name or name in QUIET:
            continue
        if kind == "tool.started":
            args = p.get("args") if isinstance(p.get("args"), dict) else {}
            c = {"name": name, "args": args, "phase": _phase(name, args), "ok": None, "event": e.get("id"), "seq": e.get("seq"), "out": ""}
            out.append(c)
            by_id[p.get("id")] = c
        elif kind in ("tool.completed", "tool.failed") and p.get("id") in by_id:
            if p.get("refused") or _not_run(p):
                # a guard or the human refused it, or the loop guard answered instead of the tool (audit 2026-12-24:
                # a failed call followed by the same call again read as "redone successfully"): no attempt, no failure
                out.remove(by_id.pop(p.get("id")))
                continue
            c = by_id[p.get("id")]
            c["ok"] = kind == "tool.completed"
            c["out"] = str(p.get("output") or "")
            c["tested"] = c["ok"] and bool(TESTED.search(c["out"]))
            if c["ok"] and name == "python_execute" and c["phase"] == "act":
                c["self_read"] = self_read(str(c["args"].get("code") or ""))
            c["event"], c["seq"] = e.get("id", c["event"]), e.get("seq", c["seq"])
    return out


def readback(done: List[dict]) -> Dict[str, Any]:
    """Whether what the calls changed was checked afterwards: {"state", "failed", "last_act", "by"}. `state` is
    "failed" (a failed call was never redone successfully; `failed` lists their indexes), "none" (no call succeeded),
    "read_only" (nothing was changed), "read_back" (a successful reading or checking call came after the last change;
    `by` is its index), "tested" (the last change's own tests passed in the same call), "self_read" (the code that
    wrote a file read the same file back afterwards), "maybe_read" (it read something afterwards, and whether that was
    the file cannot be decided) or "not_read_back"."""
    failed = [i for i, c in enumerate(done) if c["ok"] is False
              and not any(d["name"] == c["name"] and d["ok"] for d in done[i + 1:])]
    if failed:
        return {"state": "failed", "failed": failed, "last_act": None, "by": None}
    if not any(c["ok"] for c in done):
        return {"state": "none", "failed": [], "last_act": None, "by": None}
    acts = [i for i, c in enumerate(done) if c["ok"] and c["phase"] == "act"]
    if not acts:
        return {"state": "read_only", "failed": [], "last_act": None, "by": None}
    last = acts[-1]
    by = next((i for i in range(last + 1, len(done)) if done[i]["ok"] and done[i]["phase"] in ("observe", "verify")), None)
    if by is not None:
        return {"state": "read_back", "failed": [], "last_act": last, "by": by}
    if done[last].get("tested"):
        return {"state": "tested", "failed": [], "last_act": last, "by": None}
    if done[last].get("self_read"):  # the same code read after it wrote: "self_read" when it names the file, else undecided
        return {"state": "self_read" if done[last]["self_read"] == "yes" else "maybe_read", "failed": [], "last_act": last, "by": None}
    return {"state": "not_read_back", "failed": [], "last_act": last, "by": None}


def _base(done: List[dict]) -> Dict[str, str]:
    state = readback(done)
    if state["state"] == "failed":
        names = sorted({done[i]["name"] for i in state["failed"]})
        return {"level": "low", "why": f"{len(state['failed'])} failed call(s) were never redone successfully ({', '.join(names)})"}
    if state["state"] == "none":
        return {"level": "medium", "why": "from the model's own knowledge; no tool checked it"}
    if state["state"] == "read_only":
        return {"level": "high", "why": f"read from {sum(1 for c in done if c['ok'])} successful tool reading(s)"}
    if state["state"] == "read_back":
        return {"level": "high", "why": "the change was read back after it was made"}
    if state["state"] == "tested":
        return {"level": "high", "why": "the change's own tests passed right after it"}
    if state["state"] == "self_read":
        return {"level": "high", "why": "the code that made the change read it back"}
    return {"level": "medium", "why": "the change was made but not read back afterwards"}


def assess(events: List[dict], status: str = "SUCCESS", unproven: Optional[str] = None,
           outcome: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
    """{"level", "why"} for one task's events; with `outcome` (outcome.assess of the same task) that has criteria,
    also "checks", the per-criterion view, and the level follows the verdict as the module docstring says."""
    done = calls(events)
    judged = outcome if outcome and outcome.get("criteria") else None
    checks = {"checks": judged["evidence_status"]} if judged and judged.get("evidence_status") else {}
    if status != "SUCCESS":
        return {"level": "low", "why": f"the task ended {status.lower()}", **checks}
    if unproven:
        return {"level": "low", "why": "a check still doubts part of the answer", **checks}
    sure = _base(done)
    if not judged:
        return sure
    met = [c for c in judged["criteria"] if c.get("result") == "met"]
    if judged.get("verdict") == "unmet":
        return {"level": "low", "why": "part of what the request asked is not met", **checks}
    if judged.get("verdict") == "verified" and sure["level"] == "medium" and any(c.get("kind") not in FORM_ONLY for c in met):
        return {"level": "high", "why": "every criterion of the request is met by the task's own evidence", **checks}
    return {**sure, **checks}


def line(c: Dict[str, str]) -> str:
    """The one line for the human, at most LINE_MAX characters: the level, the reason, and the per-criterion view when
    there is one. What does not fit is cut at a word and ends in "…": the journal's `task.verified` holds all of it."""
    text = f"Certainty: {c['level']}, {c['why']}"
    if c.get("checks"):
        text += f"; {c['checks']}"
    if len(text) + 1 > LINE_MAX:
        text = text[:LINE_MAX - 2].rsplit(" ", 1)[0].rstrip(",;: ") + "…"
    return text + "."
