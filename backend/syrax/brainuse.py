"""What each brain was used for today, counted from the journal (2026-12-24).

A free brain's quota runs out several times a day, and nothing said how much of the day's work each brain had done.
The providers do not report what is LEFT, so nothing here pretends to know it. Counted instead: how many requests
each brain answered since local midnight (and with which model), the tokens it reported, how often it turned a
request away and why, when it last did, and whether it rests now (the router's own state).
"""

import re
import time
from typing import Any, Callable, Dict, List, Optional

NOTE = "counted from the journal; what is left of a quota is not reported by the providers"
LIMIT = re.compile(r"rate limit|quota|429|resource[_ ]exhausted|too many requests", re.IGNORECASE)


def day_start(now: float) -> float:
    t = time.localtime(now)
    return time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1))


def reason_class(reason: object) -> str:
    """A failover's reason in one of a few words: the raw text carries a provider's whole error body."""
    r = str(reason or "").strip()
    if LIMIT.search(r):
        return "rate limited"
    if re.search(r"\b5\d\d\b|overloaded|high demand", r, re.IGNORECASE):
        return "provider error"
    if re.search(r"timed? ?out", r, re.IGNORECASE):
        return "timed out"
    if re.search(r"unreachable|connect", r, re.IGNORECASE):
        return "unreachable"
    if re.search(r"\b40[123]\b|key|unauthor", r, re.IGNORECASE):
        return "key refused"
    return "other"


def compute(journal: Any, now: Optional[float] = None, describe: Optional[Callable[[], dict]] = None) -> dict:
    now = time.time() if now is None else now
    since = day_start(now)
    rows: Dict[str, dict] = {}

    def row(pid: str) -> dict:
        return rows.setdefault(pid, {"id": pid, "label": pid, "calls": 0, "models": {}, "prompt_tokens": 0, "completion_tokens": 0,
                                     "turned_away": {}, "last_limit": None, "last_answer": None, "status": None, "rests_s": None})

    for e in journal.events_of_type("brain.answered", since=since, limit=5000):
        p = e.get("payload") or {}
        pid = str(p.get("provider") or "")
        if not pid:
            continue
        r = row(pid)
        r["label"] = str(p.get("label") or r["label"])
        r["calls"] += 1
        model = str(p.get("model") or "?")
        r["models"][model] = r["models"].get(model, 0) + 1
        for k in ("prompt_tokens", "completion_tokens"):
            if isinstance(p.get(k), (int, float)):
                r[k] += int(p[k])
        r["last_answer"] = e.get("ts")
    for e in journal.events_of_type("brain.failover", since=since, limit=5000):
        p = e.get("payload") or {}
        pid = str(p.get("provider") or "")
        if not pid:
            continue
        r = row(pid)
        cls = reason_class(p.get("reason"))
        r["turned_away"][cls] = r["turned_away"].get(cls, 0) + 1
        if cls == "rate limited":
            r["last_limit"] = e.get("ts")
    if describe is not None:
        try:
            for p in (describe() or {}).get("providers", []):
                pid = str(p.get("id") or "")
                if pid in rows or p.get("status") == "cooldown":
                    r = row(pid)
                    r["label"] = str(p.get("label") or r["label"])
                    r["status"] = p.get("status")
                    r["rests_s"] = int(p.get("cooldown_s") or 0) if p.get("status") == "cooldown" else 0
        except Exception:
            pass  # the counts stand without the router's state
    providers = sorted(rows.values(), key=lambda r: (-r["calls"], r["id"]))
    for r in providers:
        r["models"] = dict(sorted(r["models"].items(), key=lambda kv: (-kv[1], kv[0])))
    return {"day": time.strftime("%Y-%m-%d", time.localtime(now)), "since": since, "calls": sum(r["calls"] for r in providers),
            "turned_away": sum(sum(r["turned_away"].values()) for r in providers), "providers": providers, "note": NOTE}


def span(seconds: Optional[int]) -> str:
    s = int(seconds or 0)
    return f"{s // 3600} h {s % 3600 // 60} min" if s >= 3600 else (f"{s // 60} min" if s >= 60 else f"{s} s")


def render(use: dict) -> str:
    """The same counts in words, for the brain and the briefing."""
    if not use.get("providers"):
        return f"No brain has answered yet today ({use.get('day')})."
    lines: List[str] = [f"Brains today ({use['day']}): {use['calls']} requests answered, {use['turned_away']} turned away."]
    for r in use["providers"]:
        models = ", ".join(f"{m} {n}" for m, n in list(r["models"].items())[:3])
        away = ", ".join(f"{k} {v}" for k, v in sorted(r["turned_away"].items()))
        rest = f"; rests {span(r['rests_s'])} more" if r.get("rests_s") else ""
        lines.append(f"- {r['label']}: {r['calls']} answered" + (f" ({models})" if models else "")
                     + (f"; {r['prompt_tokens'] + r['completion_tokens']} tokens" if r["prompt_tokens"] or r["completion_tokens"] else "")
                     + (f"; turned away: {away}" if away else "") + rest)
    lines.append(f"({NOTE}.)")
    return "\n".join(lines)
