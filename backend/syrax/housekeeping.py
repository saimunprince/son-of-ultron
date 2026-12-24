"""Housekeeping: the daily backup and the journal's pruning, whatever autonomy does.

Audit 2026-12-24: both ran only inside an autonomy cycle that found no open objective (autonomy.py). With autonomy
off, with the emergency stop on, or while an objective was always open, no cycle ever reached that branch: there was
never a backup and the journal was never pruned. Neither is SYRAX's own work on anything; they keep the owner's
record safe and bounded, so they run from a loop of their own that the server starts beside the reminders loop.

One implementation, two callers: `run_due` does what is due (the backup first, before maintenance prunes anything)
and the autonomy cycle's idle branch calls it too. The due checks are the journal's own meta keys (`last_backup`,
`last_maintenance`), so whoever comes second finds nothing to do, and two calls never overlap in one process.

The loop's `tick` runs it only while SYRAX is idle, by the test the autonomy cycle uses: no task running or starting
(a human's least of all), no quality run measuring, no human request waiting, no cycle in hand. The events are the
ones the autonomy path wrote (backup.completed / backup.failed / backup.rehearsed / maintenance.completed), so the
ledger reads them as before. Nothing is raised out of the loop: an error is logged with its traceback, and a failed
run is tried again after RETRY_AFTER_S, not at every tick. SYRAX_HOUSEKEEPING=0 keeps the loop off.
"""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path
from typing import Any, Dict, Optional

from app.logger import logger

from syrax import backup

FIRST_AFTER_S = 120.0  # after boot: the core settles first (recovery, the integrity check, a first request)
CHECK_EVERY_S = 600.0  # how often the loop asks whether something is due (the work itself is daily)
RETRY_AFTER_S = 3600.0  # after a failed run: backup.failed is journaled once an hour, not every ten minutes
MAINTENANCE_EVERY_S = 86400.0

_running = False  # one run at a time in this process (the loop and an autonomy cycle share the event loop)
_failed_at: Optional[float] = None  # the loop's last failed run (time.monotonic)


def enabled() -> bool:
    return os.getenv("SYRAX_HOUSEKEEPING", "1") != "0"


def idle(core: Any) -> Optional[str]:
    """None when SYRAX is idle, else what it is busy with (the autonomy cycle's own test, run_once)."""
    if getattr(core, "busy", False):
        return "a task is running"
    if getattr(getattr(core, "quality", None), "running", False):
        return "a quality run is measuring"
    queued = getattr(core, "queued", None)
    if callable(queued) and queued():
        return "a human request is waiting in the queue"
    if getattr(getattr(core, "autonomy", None), "_cycle_running", False):
        return "an autonomy cycle is running"
    return None


async def run_due(journal: Any, maintenance_every_s: float = MAINTENANCE_EVERY_S) -> Dict[str, Any]:
    """Take the daily snapshot and prune the journal, each only when due. Returns {"backup", "maintenance", "errors"}:
    what was done (None when not due or failed) and the errors, already logged. Never raises for a failed step."""
    global _running
    out: Dict[str, Any] = {"backup": None, "maintenance": None, "errors": []}
    if _running:
        return out
    _running = True
    try:
        try:
            # the evidence copies itself once a day (verified; backup.KEEP kept), before maintenance prunes anything
            if await asyncio.to_thread(backup.due, journal):
                m = await journal.run(backup.snapshot, journal)
                # and is restored once, aside, to prove it would come back whole (backup.rehearse)
                await asyncio.to_thread(backup.rehearse, m["dir"], journal)
                gone = await asyncio.to_thread(backup.prune, Path(m["dir"]).parent)
                out["backup"] = {"dir": m["dir"], "name": Path(m["dir"]).name, "bytes": m["bytes"], "pruned": len(gone)}
        except Exception as e:  # snapshot journaled backup.failed; maintenance still runs
            logger.opt(exception=True).warning(f"backup failed: {e}")
            out["errors"].append(f"backup: {type(e).__name__}: {e}")
        try:
            if await asyncio.to_thread(journal.maintenance_due, maintenance_every_s):
                # keep the journal bounded (measured, journaled as maintenance.completed)
                out["maintenance"] = await journal.run(journal.maintain)
        except Exception as e:
            logger.opt(exception=True).warning(f"maintenance failed: {e}")
            out["errors"].append(f"maintenance: {type(e).__name__}: {e}")
    finally:
        _running = False
    return out


async def tick(core: Any) -> Dict[str, Any]:
    """One look by the loop: {"skipped": why} while SYRAX is busy or a failure is still fresh, else run_due's result."""
    global _failed_at
    why = idle(core)
    if why is None and _failed_at is not None and time.monotonic() - _failed_at < RETRY_AFTER_S:
        why = "the last run failed; trying again later"
    if why is not None:
        return {"skipped": why}
    out = await run_due(core.journal)
    _failed_at = time.monotonic() if out["errors"] else None
    if out["backup"] or out["maintenance"]:
        b, m = out["backup"], out["maintenance"]
        logger.info("housekeeping: " + "; ".join(filter(None, [
            f"backup {b['name']}, {b['bytes']} bytes, {b['pruned']} old pruned" if b else "",
            f"maintenance pruned {m['events_pruned']} events" if m else ""])))
    return out


async def loop(core: Any, every: float = CHECK_EVERY_S, first: float = FIRST_AFTER_S) -> None:
    await asyncio.sleep(first)
    while True:
        try:
            await tick(core)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("housekeeping failed")  # with its traceback; the loop goes on
        await asyncio.sleep(every)
