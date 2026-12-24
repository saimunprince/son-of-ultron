"""Proactive check-ins: SYRAX speaks up when it has something useful, and
stays quiet otherwise.

Every CHECK_EVERY_S the loop reads the journal. When the human has not talked
for QUIET_FOR_S, it is daytime (DAY hours, local) and outside quiet hours, and
the last check-in was more than COOLDOWN_S ago, it gathers what the human has
not been told since they last talked: skills SYRAX built and objectives it
closed on its own, reminders due within the hour, system alerts. Nothing to
say means nothing is said. Otherwise one short check-in is journaled
(`checkin.made` {text, items}); the UI shows and speaks it.

No model writes it: the sentence is built from the journal.

Attention (attention.py, 2026-12-01): a check-in that is ready while the human is away from the computer waits
instead of being spoken to an empty room, and is delivered when they come back (attention "active"), still inside
the daytime, quiet-hours and cooldown rules. A waiting check-in keeps what it is about (the news since the human
last talked), so a "hello" on return does not erase it; it waits a little longer only while that conversation is
fresh (TALK_GRACE_S). "unknown" attention (no idle reader, no camera) changes nothing: the check-in works as before.
Each state change is journaled once as attention.changed {from, to, signals}.

From the feature catalog (proactive); the idea came from the surveyed JARVIS
assistants, the code is SYRAX's own.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import time
from typing import Any, Dict, List, Optional

from syrax import attention
from syrax.journal import Journal

CHECK_EVERY_S = 300.0
QUIET_FOR_S = 2 * 3600.0
COOLDOWN_S = 4 * 3600.0
DAY = (8, 22)
MAX_ITEMS = 4
TALK_GRACE_S = 120.0  # a waiting check-in does not cut into a conversation the human just started

# journal path -> the `since` of the check-in waiting for the human to come back (in memory: after a restart the
# next tick finds the same news in the journal again, as long as the human has not talked meanwhile)
_held: Dict[str, float] = {}


def last_human(journal: Journal) -> float:
    for t in journal.tasks(limit=100):
        if t.get("kind") == "conversation":
            return float(t.get("updated") or t.get("created") or 0)
    return 0.0


def last_checkin(journal: Journal) -> float:
    rows = journal.events_of_type("checkin.made", limit=1)
    return float(rows[-1]["ts"]) if rows else 0.0


def gather(journal: Journal, since: float, now: float) -> List[str]:
    from syrax import reminders

    items: List[str] = []
    built = sorted({str(e["payload"].get("skill")) for e in journal.events_of_type("skill.verified", since=since, limit=200)
                    if e["payload"].get("skill")})
    if built:
        items.append("I built and verified " + ", ".join(built[:3]) + (" and more" if len(built) > 3 else ""))
    closed = [e for e in journal.events_of_type("objective.completed", since=since, limit=200)]
    if closed:
        items.append(f"I closed {len(closed)} objective{'s' if len(closed) != 1 else ''} on my own")
    for r in reminders.pending(journal):
        if now < float(r["due_ts"]) <= now + 3600:
            items.append(f"reminder at {dt.datetime.fromtimestamp(r['due_ts']).strftime('%H:%M')}: {r['text']}")
    for e in journal.events_of_type("alert.raised", since=since, limit=20):
        items.append(str(e["payload"].get("detail")))
    return items[:MAX_ITEMS]


def compose(items: List[str]) -> str:
    return "While you were away: " + "; ".join(items) + "."


def daytime(now: float) -> bool:
    return DAY[0] <= dt.datetime.fromtimestamp(now).hour < DAY[1]


def holding(journal: Journal) -> bool:
    return attention._key(journal) in _held


async def observe(journal: Journal, now: Optional[float] = None) -> dict:
    """The attention state, journaling attention.changed when it changed. Blocking parts run off the event loop."""
    seen = await asyncio.to_thread(attention.observe, journal, now)
    if seen.get("changed"):
        await journal.record("attention.changed", seen["changed"])
    return seen


async def tick(journal: Journal, now: Optional[float] = None) -> Optional[Dict[str, Any]]:
    from syrax import resources

    now = now if now is not None else time.time()
    key = attention._key(journal)
    seen = await observe(journal, now)
    mind = seen["state"]
    held = _held.get(key)
    # every journal read off the event loop: waiting on the journal lock must not freeze the server
    human = await asyncio.to_thread(last_human, journal)
    if held is not None and human > held:
        # the human talked since the check-in started waiting: they are back; only let a fresh conversation finish
        if now - human < TALK_GRACE_S:
            return None
    elif now - human < QUIET_FOR_S:
        return None
    if not daytime(now) or resources.in_quiet_hours(dt.datetime.fromtimestamp(now).hour):
        return None
    from syrax import quietmode

    if await asyncio.to_thread(quietmode.active, journal, now):  # a meeting, a recording, "do not disturb" (2026-12-24)
        return None
    previous = await asyncio.to_thread(last_checkin, journal)
    if now - previous < COOLDOWN_S:
        return None
    since = held if held is not None else human
    items = await asyncio.to_thread(gather, journal, max(since, previous), now)
    if not items:
        _held.pop(key, None)
        return None  # nothing useful: silence is the answer
    # away: wait for the human (not dropped); a waiting check-in also waits through "idle" and speaks on "active"
    if mind == "away" or (held is not None and mind == "idle"):
        _held.setdefault(key, since)
        return None
    _held.pop(key, None)
    payload = {"text": compose(items), "items": items}
    await journal.record("checkin.made", payload)  # fans out: the UI shows and speaks it
    return payload


async def loop(journal: Journal, every: float = CHECK_EVERY_S) -> None:
    # 2026-12-01: attention is observed every OBSERVE_EVERY_S (state changes journaled, /health current); the
    # check-in itself still runs every `every`, or every attention.OBSERVE_EVERY_S while one waits for the human to come back
    due = 0.0
    while True:
        try:
            now = time.time()
            if now >= due or holding(journal):
                await tick(journal)
                due = now + every
            else:
                await observe(journal)
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
        await asyncio.sleep(min(every, attention.OBSERVE_EVERY_S))
