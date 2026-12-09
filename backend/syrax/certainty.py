"""How sure an answer is, from what the task did (EVOLUTION_PLAN directions 23 uncertainty estimation and 67 uncertainty
annotations): answers carried no uncertainty, and a reply from the model's own knowledge read exactly like one a tool
had just measured. Each finished task gets a level and the reason, read only from its journaled events, never from a
brain:

  high    every change was read back after it (or its tests passed in the same call), or the answer rests on successful readings (a file, the web, a sensor)
  medium  something was changed and not read back afterwards; or the answer is the model's own, with no tool at all
  low     the task did not end SUCCESS, a check of the agent's still rejected a claim, or a failed call was never
          followed by a successful one of the same tool

Journaled on task.completed as `certainty` and shown to the human as one line after a conversation's answer. Pure code."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

QUIET = frozenset({"terminate", "ask_human"})
# apply_patch runs the covering tests itself and says "TESTS PASS: ..." (quality run #57, 2026-12-09: a patch whose
# test passed in the same call was labelled "not read back")
TESTED = re.compile(r"^TESTS PASS\b", re.M)
LEVELS = ("high", "medium", "low")


def _phase(name: str, args: Dict[str, Any]) -> str:
    try:
        from syrax.phases import phase_of_tool

        return phase_of_tool(name, args)
    except Exception:
        return "act"  # unknown: assume it changed something (the cautious reading)


def assess(events: List[dict], status: str = "SUCCESS", unproven: Optional[str] = None) -> Dict[str, str]:
    """{"level", "why"} for one task's events (oldest first: tool.started, tool.completed, tool.failed)."""
    calls: List[dict] = []
    by_id: Dict[Any, dict] = {}
    for e in events:
        kind, p = e.get("type"), e.get("payload") or {}
        name = str(p.get("name") or "")
        if not name or name in QUIET:
            continue
        if kind == "tool.started":
            c = {"name": name, "phase": _phase(name, p.get("args") if isinstance(p.get("args"), dict) else {}), "ok": None}
            calls.append(c)
            by_id[p.get("id")] = c
        elif kind in ("tool.completed", "tool.failed") and p.get("id") in by_id:
            if p.get("refused"):  # a guard or the human refused it: no attempt, no failure
                calls.remove(by_id.pop(p.get("id")))
                continue
            by_id[p.get("id")]["ok"] = kind == "tool.completed"
            by_id[p.get("id")]["tested"] = kind == "tool.completed" and bool(TESTED.search(str(p.get("output") or "")))
    if status != "SUCCESS":
        return {"level": "low", "why": f"the task ended {status.lower()}"}
    if unproven:
        return {"level": "low", "why": "a check still doubts part of the answer"}
    failed = [i for i, c in enumerate(calls) if c["ok"] is False
              and not any(d["name"] == c["name"] and d["ok"] for d in calls[i + 1:])]
    if failed:
        names = sorted({calls[i]["name"] for i in failed})
        return {"level": "low", "why": f"{len(failed)} failed call(s) were never redone successfully ({', '.join(names)})"}
    done = [c for c in calls if c["ok"]]
    if not done:
        return {"level": "medium", "why": "from the model's own knowledge; no tool checked it"}
    acts = [i for i, c in enumerate(calls) if c["ok"] and c["phase"] == "act"]
    if not acts:
        return {"level": "high", "why": f"read from {len(done)} successful tool reading(s)"}
    last = acts[-1]
    if any(c["ok"] and c["phase"] in ("observe", "verify") for c in calls[last + 1:]):
        return {"level": "high", "why": "the change was read back after it was made"}
    if calls[last].get("tested"):
        return {"level": "high", "why": "the change's own tests passed right after it"}
    return {"level": "medium", "why": "the change was made but not read back afterwards"}


def line(c: Dict[str, str]) -> str:
    return f"Certainty: {c['level']}, {c['why']}."
