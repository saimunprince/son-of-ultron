"""SYRAX self-model: what SYRAX is, what it has, how it has behaved, what it
can do, and where it is weak — generated from evidence, never hand-written.

Sources (conceptual model: Structure + Behavior + Capability + Performance + Failure):
- structure:    docs/system_map.json (audited component map) + live repo
                introspection (git HEAD/branch/dirty/recent commits, file and
                line counts, test files)
- behavior:     the durable journal (tasks by status, recent tasks, failures,
                interrupted tasks, verifications)
- capability:   the agent's registered tools crossed with journal evidence
                (uses, failures, last use, confidence) — status is derived
- runtime:      CPU/RAM/disk/process, brains, running task
- weaknesses:   derived from the above plus the map's own stated limitations

Every field that cannot be measured is None or an explicit "unknown" note.
Nothing here invents a metric.
"""

from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
import functools
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.tool.base import BaseTool, ToolResult

from syrax import sysinfo
from syrax import permissions
from syrax.journal import BACKEND_ROOT, Journal

REPO_ROOT = BACKEND_ROOT.parent
SYSTEM_MAP = REPO_ROOT / "docs" / "system_map.json"
NAME = "SYRAX"
STAGE = "foundation: durable journal, core, verification gate, self-model"
PRINCIPLES = [
    "Never claim success without journaled evidence.",
    "Verify reality before resuming interrupted work.",
    "Every change passes the verification gate before it is pushed.",
    "Unknown is a valid state; say it.",
    "The UI observes; the core is the brain.",
    "Don't announce your evolution. Demonstrate it. Don't claim power. Prove capability. Let the evidence speak.",
]
SECTIONS = ("summary", "identity", "structure", "runtime", "behavior", "capabilities", "performance", "weaknesses", "proposals", "brains", "changes",
            "memory", "goals", "all")
MEMORY_UNUSED_DAYS = 30.0
GOALS_LISTED = 8
CHANGES_DAYS = 7
CHANGES_MAX = 80
_PROCESS_STARTED = time.time()
# The commit this process loaded, per repository root, captured the first time
# it is asked (at boot for the real repo). After a `release` HEAD moves on but
# the running code does not until a restart.
_LOADED_HEAD: Dict[str, Optional[str]] = {}


def _git(args: List[str], cwd: Path = REPO_ROOT) -> Optional[str]:
    try:
        out = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=3)
    except Exception:
        return None
    if out.returncode != 0:
        return None
    return out.stdout.strip()


def _count_lines(path: Path) -> int:
    try:
        with path.open("rb") as f:
            return sum(1 for _ in f)
    except OSError:
        return 0


def _meminfo() -> Dict[str, Optional[int]]:
    return sysinfo.meminfo()


@functools.lru_cache(maxsize=1)
def _gpu() -> Optional[Dict[str, Any]]:
    return sysinfo.gpu()


class SelfModel:
    def __init__(self, journal: Journal, repo_root: Path = REPO_ROOT, system_map: Path = SYSTEM_MAP):
        self.journal = journal
        self.repo_root = repo_root
        self.system_map_path = system_map
        self.tools_provider = None  # callable -> list[str], set by the core once the agent exists
        self.brains_provider = None  # callable -> dict (BrainRouter.describe)
        self.running_provider = None  # callable -> dict|None (Core.snapshot()["running"])

    # ——— identity ———

    def identity(self) -> dict:
        head = _git(["rev-parse", "--short", "HEAD"], self.repo_root)
        loaded = _LOADED_HEAD.setdefault(str(self.repo_root), head)
        pending = bool(loaded and head and loaded != head)
        out = {
            "name": NAME,
            "version": loaded,  # the code this process is running; None if git is unavailable
            "restart_pending": pending,
            "repo_root": str(self.repo_root),  # absolute: your own code lives here
            "journal_path": str(self.journal.path),
            "stage": STAGE,
            "principles": PRINCIPLES,
            "boot_id": self.journal.boot_id,
            "process_uptime_s": int(time.time() - _PROCESS_STARTED),
        }
        if pending:
            out["newer_on_disk_not_running"] = head
        return out

    # ——— structure ———

    def system_map(self) -> Optional[dict]:
        try:
            return json.loads(self.system_map_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def structure(self) -> dict:
        smap = self.system_map()
        head = _git(["rev-parse", "HEAD"], self.repo_root)
        branch = _git(["rev-parse", "--abbrev-ref", "HEAD"], self.repo_root)
        status = _git(["status", "--porcelain"], self.repo_root)
        log = _git(["log", "-10", "--format=%h|%ct|%s"], self.repo_root)
        commits = []
        for ln in (log or "").splitlines():
            h, ts, msg = ln.split("|", 2)
            commits.append({"hash": h, "ts": int(ts), "subject": msg})
        areas = {
            "backend/syrax": self.repo_root / "backend" / "syrax",
            "backend/app": self.repo_root / "backend" / "app",
            "frontend/components": self.repo_root / "frontend" / "components",
            "frontend/lib": self.repo_root / "frontend" / "lib",
            "docs": self.repo_root / "docs",
        }
        files: Dict[str, dict] = {}
        for label, path in areas.items():
            if not path.is_dir():
                files[label] = {"files": 0, "lines": 0, "tests": 0}
                continue
            src = [p for p in path.rglob("*") if p.is_file() and p.suffix in (".py", ".ts", ".tsx", ".md", ".json") and "__pycache__" not in p.parts]
            tests = [p for p in src if p.name.startswith("test_") or p.name.endswith(".test.ts")]
            files[label] = {"files": len(src), "lines": sum(_count_lines(p) for p in src), "tests": len(tests)}
        return {
            "repo_root": str(self.repo_root),
            "git": {
                "head": head,
                "branch": branch,
                "dirty_files": None if status is None else len(status.splitlines()),
                "recent_commits": commits,
            },
            "files": files,
            "components": [
                {"component": c.get("component"), "purpose": c.get("purpose"), "code": c.get("code"), "tests": c.get("tests")}
                for c in (smap or {}).get("components", [])
            ],
            "system_map": {"path": str(self.system_map_path), "generated": (smap or {}).get("generated"), "present": smap is not None},
            "skills": [
                {k: r.get(k) for k in ("name", "version", "status", "purpose", "tests_passed", "tests_failed", "last_verified")}
                for r in self.journal.skills()
            ],
        }

    # ——— runtime ———

    def runtime(self) -> dict:
        load_out: Optional[List[float]] = sysinfo.loadavg()
        du = shutil.disk_usage(str(self.repo_root))
        journal_size = None
        try:
            journal_size = self.journal.path.stat().st_size
        except OSError:
            pass
        brains = None
        if self.brains_provider is not None:
            try:
                d = self.brains_provider()
                brains = {
                    "active": d.get("active"),
                    "ready": [p["id"] for p in d.get("providers", []) if p.get("status") == "ready"],
                    "cooldown": [p["id"] for p in d.get("providers", []) if p.get("status") == "cooldown"],
                    "needs_key": [p["id"] for p in d.get("providers", []) if p.get("status") == "no-key"],
                }
            except Exception:
                brains = None
        running = None
        if self.running_provider is not None:
            try:
                running = self.running_provider()
            except Exception:
                running = None
        from syrax import resources

        res = resources.snapshot(self.repo_root)
        return {
            "host": platform.node(),
            "os": platform.platform(),
            "system": _host_profile(),
            "python": sys.version.split()[0],
            "pid": os.getpid(),
            "cpu": {"cores": os.cpu_count(), "load_1_5_15": load_out},
            "memory_mb": _meminfo(),
            "disk_gb": {"total": du.total // 2**30, "free": du.free // 2**30},
            "battery": res["battery"],
            "quiet_hours": res["quiet_hours"],
            "pressure": resources.pressure(res),
            "gpu": _gpu(),
            "journal": {"path": str(self.journal.path), "bytes": journal_size},
            "network": network(),
            "brains": brains,
            "running_task": running,
        }

    # ——— memory and goals (journal; 2026-12-20) ———

    def brain_use(self) -> Optional[dict]:
        """What each brain answered and turned away today (brainuse.py); None when it cannot be counted."""
        try:
            from syrax import brainuse

            return brainuse.compute(self.journal, describe=self.brains_provider)
        except Exception:
            return None

    def memory(self, unused_days: float = MEMORY_UNUSED_DAYS) -> dict:
        """What SYRAX remembers, counted from the knowledge rows: how many by memory type and kind, how many ACTIVE,
        DISPUTED and SUPERSEDED, how many never read back and how many unused for `unused_days`. No fact's text."""
        return self.journal.knowledge_stats(unused_days)

    def goals(self) -> dict:
        """The objectives by status, the open and blocked ones with what holds each, and the running task. What blocks
        one is what the journal says: an unmet dependency for an open objective; for a blocked one the lesson of its
        last attempt, else its next action. None when the journal gives no reason."""
        counts = self.journal.objective_counts()
        by_id = {o["id"]: o for o in self.journal.objectives(limit=500, status=["OPEN", "ACTIVE", "BLOCKED"])}

        def waits_on(o: dict) -> List[int]:
            out = []
            for d in o.get("dependencies") or []:
                dep = by_id.get(d) or self.journal.objective(d)
                if dep is not None and dep["status"] != "DONE":
                    out.append(d)
            return out

        def row(o: dict) -> dict:
            deps = waits_on(o)
            lesson = str((o.get("progress") or {}).get("lesson") or "").strip()
            if deps:
                why: Optional[str] = "waits for objective " + ", ".join(f"#{d}" for d in deps)
            elif o["status"] == "BLOCKED":
                why = (lesson or str(o.get("next_action") or "").strip() or None)
            else:
                why = None
            return {"id": o["id"], "goal": str(o["goal"])[:160], "status": o["status"], "priority": o["priority"], "attempts": o["attempts"],
                    "check": (o.get("check_spec") or {}).get("kind"), "blocked_by": why[:240] if why else None, "updated": o["updated"]}

        live = sorted(by_id.values(), key=lambda o: (o["priority"], -o["updated"]))
        running = None
        if self.running_provider is not None:
            try:
                running = self.running_provider()
            except Exception:
                running = None
        return {
            "counts": counts,
            "open": [row(o) for o in live if o["status"] in ("OPEN", "ACTIVE")][:GOALS_LISTED],
            "blocked": [row(o) for o in sorted((o for o in live if o["status"] == "BLOCKED"), key=lambda o: -o["updated"])][:GOALS_LISTED],
            "running_task": running,
        }

    # ——— behavior (journal) ———

    def behavior(self) -> dict:
        counts = self.journal.status_counts()
        recent = self.journal.tasks(limit=10)
        failed = self.journal.tasks(limit=10, status=["FAILED", "UNKNOWN"])
        interrupted = self.journal.tasks(limit=10, status="INTERRUPTED")
        verifications = self.journal.verifications(limit=10)
        knowledge = self.journal.knowledge_recent(limit=5)
        total = sum(counts.values())
        done = counts.get("SUCCESS", 0) + counts.get("PARTIAL", 0)
        finished = done + counts.get("FAILED", 0) + counts.get("CANCELLED", 0) + counts.get("UNKNOWN", 0)
        return {
            "tasks_by_status": counts,
            "tasks_total": total,
            "success_rate": (round(done / finished, 3) if finished else None),
            "recent_tasks": [
                {k: t.get(k) for k in ("task_id", "goal", "status", "stage", "current_step", "updated", "error")}
                for t in recent
            ],
            "recent_failures": [
                {"task_id": t["task_id"], "goal": t["goal"], "status": t["status"], "error": t.get("error"), "when": t.get("updated")}
                for t in failed
            ],
            "interrupted": [
                {
                    "task_id": t["task_id"],
                    "goal": t["goal"],
                    "step": t.get("current_step"),
                    "recovery_state": (t.get("recovery") or {}).get("state"),
                    "operation_state": (t.get("recovery") or {}).get("operation_state"),
                }
                for t in interrupted
            ],
            "knowledge": {
                "count": self.journal.count("knowledge"),
                "recent": [{"id": k["id"], "kind": k["kind"], "confidence": k["confidence"], "claim": k["claim"][:120]} for k in knowledge],
            },
            "verifications": {
                "last": (
                    {"status": verifications[0]["status"], "git_head": verifications[0]["git_head"], "ts": verifications[0]["ts"],
                     "gates": [{"name": g.get("name"), "status": g.get("status")} for g in verifications[0]["gates"]]}
                    if verifications else None
                ),
                "green": sum(1 for v in verifications if v["status"] == "GREEN"),
                "blocked": sum(1 for v in verifications if v["status"] == "BLOCKED"),
            },
        }

    # ——— performance (benchmarks + experiments) ———

    def performance(self) -> dict:
        b = self.journal.benchmarks(limit=1)
        last = b[0] if b else None
        
        import math
        cutoff = time.time() - 7 * 86400
        tasks = self.journal.tasks(limit=500, status=["SUCCESS", "PARTIAL", "FAILED"])
        by_kind: Dict[str, List[float]] = {}
        for t in tasks:
            created = t.get("created")
            updated = t.get("updated")
            kind = t.get("kind")
            if created is not None and updated is not None and kind is not None:
                if created >= cutoff:
                    seconds = updated - created
                    by_kind.setdefault(kind, []).append(seconds)
        
        task_seconds = {}
        for kind, secs in by_kind.items():
            if not secs:
                continue
            secs_sorted = sorted(secs)
            n = len(secs_sorted)
            p50_idx = math.ceil(0.5 * n) - 1
            p90_idx = math.ceil(0.9 * n) - 1
            task_seconds[kind] = {
                "count": n,
                "p50": round(float(secs_sorted[max(0, min(p50_idx, n - 1))]), 1),
                "p90": round(float(secs_sorted[max(0, min(p90_idx, n - 1))]), 1),
            }

        events = self.journal.recent_events(500)
        tool_starts: Dict[str, Dict[str, tuple]] = {}  # task_id -> {tool_id: (start_ts, tool_name)}
        tool_durations: Dict[str, List[float]] = {}  # tool_name -> list of milliseconds
        brain_durations: Dict[str, List[int]] = {}

        for ev in events:
            ev_type = ev.get("type")
            payload = ev.get("payload", {})
            task_id = ev.get("task_id")
            if not task_id:
                continue

            # Process tool events
            tool_id = payload.get("id")
            tool_name = payload.get("name")
            ts = ev.get("ts")
            if tool_id:  # Only process if tool_id exists
                if ev_type == "tool.started":
                    tool_starts.setdefault(task_id, {})[tool_id] = (ts, tool_name)
                elif ev_type in ("tool.completed", "tool.failed"):
                    if payload.get("refused") is True:
                        if task_id in tool_starts and tool_id in tool_starts[task_id]:
                            del tool_starts[task_id][tool_id]
                        continue
                    if task_id in tool_starts and tool_id in tool_starts[task_id]:
                        start_ts, registered_name = tool_starts[task_id].pop(tool_id)
                        name = tool_name or registered_name
                        if name and ts is not None and start_ts is not None:
                            ms = (ts - start_ts) * 1000.0
                            tool_durations.setdefault(name, []).append(ms)

            # Process brain events
            if ev_type == "brain.answered":
                provider = payload.get("provider")
                ms = payload.get("ms")
                if provider and isinstance(ms, (int, float)):
                    brain_durations.setdefault(str(provider), []).append(int(ms))

        tool_ms = {}
        for name, msecs in tool_durations.items():
            if not msecs:
                continue
            msecs_sorted = sorted(msecs)
            n = len(msecs_sorted)
            p50_idx = math.ceil(0.5 * n) - 1
            p90_idx = math.ceil(0.9 * n) - 1
            tool_ms[name] = {
                "count": n,
                "p50": int(round(msecs_sorted[max(0, min(p50_idx, n - 1))])),
                "p90": int(round(msecs_sorted[max(0, min(p90_idx, n - 1))])),
            }

        brain_ms = {}
        for provider, msecs in brain_durations.items():
            if not msecs:
                continue
            msecs_sorted = sorted(msecs)
            n = len(msecs_sorted)
            p50_idx = math.ceil(0.5 * n) - 1
            p90_idx = math.ceil(0.9 * n) - 1
            brain_ms[provider] = {
                "count": n,
                "p50": int(round(msecs_sorted[max(0, min(p50_idx, n - 1))])),
                "p90": int(round(msecs_sorted[max(0, min(p90_idx, n - 1))])),
            }

        return {
            "task_seconds": task_seconds,
            "tool_ms": tool_ms,
            "brain_ms": brain_ms,
            "last_benchmark": (
                {"id": last["id"], "ts": last["ts"], "status": last["status"], "git_head": last["git_head"], "metrics": last["metrics"],
                 "regressions": [k for k, d in last["deltas"].items() if d.get("regression")]}
                if last else None
            ),
            "benchmarks": self.journal.count("benchmarks"),
            "calibration": _calibration(self.journal),
            "presentation": self.journal.presentation_stats(),
            "last_quality": (
                {"id": q[0]["id"], "ts": q[0]["ts"], "status": q[0]["status"], "pass_rate": q[0]["pass_rate"], "delta": q[0]["delta"],
                 "brain": q[0]["brain"], "failed": [r["id"] for r in q[0]["results"] if not r.get("ok")]}
                if (q := self.journal.quality_runs(limit=1)) else None
            ),
            "experiments": {
                "count": self.journal.count("experiments"),
                "recent": [{"id": e["id"], "verdict": e["verdict"], "metric": e["metric"], "hypothesis": e["hypothesis"][:100]} for e in self.journal.experiments(limit=5)],
            },
        }

    # ——— capability registry (tools × evidence) ———

    def capabilities(self) -> List[dict]:
        tools = []
        if self.tools_provider is not None:
            try:
                tools = list(self.tools_provider())
            except Exception:
                tools = []
        stats = self.journal.tool_stats()
        names = sorted(set(tools) | set(stats))
        out = []
        for name in names:
            st = stats.get(name)
            registered = name in tools or not tools  # if no agent yet, we cannot say
            if st is None:
                status, confidence = "NOT_TESTED", None
            elif st["last_outcome"] == "misuse" and not st["successes"]:
                status, confidence = "NOT_TESTED", None  # it answered bad input, never a real call (journal.misuse)
            elif st["last_outcome"] == "fail":
                status = "FAILING"
                confidence = round(st["successes"] / st["uses"], 3) if st["uses"] else None
            else:
                status = "VERIFIED"
                confidence = round(st["successes"] / st["uses"], 3) if st["uses"] else None
            if not registered:
                status = "MISSING"  # evidence exists but the tool is not registered now
            out.append(
                {
                    "capability": name,
                    "status": status,
                    "registered": registered,
                    "uses": st["uses"] if st else 0,
                    "successes": st["successes"] if st else 0,
                    "failures": st["failures"] if st else 0,
                    "confidence": confidence,
                    "last_used": st["last_used"] if st else None,
                    "last_failed": st["last_failed"] if st else None,
                    "implementation": _implementation_of(name),
                    "level": permissions.level_of_tool(name),  # what the call may do (permissions.py)
                }
            )
        return out

    # ——— weaknesses (derived) ———

    def weaknesses(self, behavior: Optional[dict] = None, capabilities: Optional[List[dict]] = None) -> List[dict]:
        b = behavior or self.behavior()
        caps = capabilities or self.capabilities()
        out: List[dict] = []
        for c in caps:
            if c["status"] == "FAILING":
                out.append({"kind": "capability", "detail": f"{c['capability']} failed on its last use ({c['failures']}/{c['uses']} failures)", "evidence": "journal.tool_stats"})
            elif c["status"] == "NOT_TESTED" and c["registered"]:
                out.append({"kind": "capability", "detail": f"{c['capability']} has never been used; no evidence it works here", "evidence": "journal.tool_stats"})
        for t in b["interrupted"]:
            if t["recovery_state"] == "UNCERTAIN":
                out.append({"kind": "recovery", "detail": f"task {t['task_id']} ({t['goal'][:60]!r}) is interrupted with an UNCERTAIN operation; needs a human", "evidence": "journal.tasks.recovery"})
        if b["verifications"]["last"] and b["verifications"]["last"]["status"] == "BLOCKED":
            out.append({"kind": "verification", "detail": "the last verification run was BLOCKED", "evidence": "journal.verifications"})
        perf = self.performance()
        if perf["last_benchmark"] and perf["last_benchmark"]["status"] == "REGRESSION":
            out.append({"kind": "performance", "detail": f"benchmark regression in {', '.join(perf['last_benchmark']['regressions'])}", "evidence": "journal.benchmarks"})
        lq = perf.get("last_quality")
        if lq and (lq["status"] == "REGRESSION" or lq["failed"]):
            out.append({"kind": "quality", "detail": f"task-quality {lq['pass_rate']}% ({lq['status']}); failing cases: {', '.join(lq['failed']) or 'none'}", "evidence": "journal.quality_runs"})
        if b["success_rate"] is not None and b["success_rate"] < 0.7 and b["tasks_total"] >= 5:
            out.append({"kind": "behavior", "detail": f"success rate {b['success_rate']} over {b['tasks_total']} tasks", "evidence": "journal.tasks"})
        smap = self.system_map() or {}
        for c in smap.get("components", []):
            for lim in c.get("limitations", []) or []:
                out.append({"kind": "known_limitation", "detail": f"{c.get('component')}: {lim}", "evidence": "docs/system_map.json"})
        return out

    def proposals(self, limit: int = 10) -> List[dict]:
        """What SYRAX's research suggests changing, newest first (for the human)."""
        rows = [e for e in reversed(self.journal.recent_events(3000)) if e["type"] == "proposal.created"]
        return [{**e["payload"], "ts": e["ts"]} for e in rows[:limit]]

    # ——— assembly ———

    def changes(self, days: int = CHANGES_DAYS) -> dict:
        """The commits to SYRAX in the last `days` days, newest first: what it gained, fixed or changed, with dates.
        docs/DEVLOG.md has the same by day with the journal's numbers."""
        out = _git(["log", f"--since={days} days ago", "--no-merges", "--date=short", "--format=%h %ad %s",
                    f"-{CHANGES_MAX + 1}"], self.repo_root) or ""
        lines = [ln for ln in out.splitlines() if ln.strip()]
        kinds: Dict[str, int] = {}
        for ln in lines:
            kind = ln.split(" ", 2)[-1].split(":", 1)[0].split("(", 1)[0].strip() if ":" in ln else "other"
            kinds[kind] = kinds.get(kind, 0) + 1
        return {"days": days, "commits": len(lines[:CHANGES_MAX]), "more": len(lines) > CHANGES_MAX,
                "by_kind": kinds, "log": lines[:CHANGES_MAX],
                "note": "feat = a new ability, fix = something that was wrong; docs/DEVLOG.md has each day in detail"}

    def snapshot(self, section: str = "all") -> dict:
        if section not in SECTIONS:
            raise ValueError(f"unknown section {section!r}; one of {', '.join(SECTIONS)}")
        if section == "identity":
            return {"identity": self.identity()}
        if section == "structure":
            return {"structure": self.structure()}
        if section == "runtime":
            return {"runtime": self.runtime()}
        if section == "behavior":
            return {"behavior": self.behavior()}
        if section == "capabilities":
            return {"capabilities": self.capabilities()}
        if section == "memory":
            return {"memory": self.memory()}
        if section == "goals":
            return {"goals": self.goals()}
        if section == "weaknesses":
            return {"weaknesses": self.weaknesses()}
        if section == "performance":
            return {"performance": self.performance()}
        if section == "proposals":
            return {"proposals": self.proposals()}
        if section == "changes":
            # Live 2026-11-06: "What can you do that you could not do a week ago?" got "I cannot answer"; git has
            # every change SYRAX received, by day
            return {"changes": self.changes()}
        if section == "brains":
            from syrax import scorecard

            from syrax import routing

            card = scorecard.compute(self.journal)
            out = {"scorecard": card, "summary": scorecard.render(card), "by_kind": routing.table(self.journal)}
            use = self.brain_use()  # 2026-12-24: what each brain did today, counted
            if use is not None:
                from syrax import brainuse

                out["today"], out["today_summary"] = use, brainuse.render(use)
            try:  # audit 2026-12-24: the measured profile of each brain (capability.py), declared and measured kept apart
                from syrax import capability

                profiles = capability.profiles(self.journal)
                out["profiles"], out["profiles_summary"] = profiles, capability.render(profiles)
            except Exception as e:  # the scorecard above stands on its own
                out["profiles_error"] = str(e)[:200]
            return {"brains": out}
        identity = self.identity()
        behavior = self.behavior()
        caps = self.capabilities()
        weak = self.weaknesses(behavior, caps)
        runtime = self.runtime()
        if section == "summary":
            return {
                "generated": time.time(),
                "identity": identity,
                "tasks_by_status": behavior["tasks_by_status"],
                "success_rate": behavior["success_rate"],
                "running_task": runtime["running_task"],
                "interrupted": behavior["interrupted"],
                "last_verification": behavior["verifications"]["last"],
                "knowledge_count": behavior["knowledge"]["count"],
                "performance": self.performance(),
                "capabilities": [
                    {"capability": c["capability"], "status": c["status"], "uses": c["uses"], "confidence": c["confidence"]} for c in caps
                ],
                "weaknesses": [w for w in weak if w["kind"] != "known_limitation"],
                "known_limitations": len([w for w in weak if w["kind"] == "known_limitation"]),
                "runtime": {"cpu": runtime["cpu"], "memory_mb": runtime["memory_mb"], "brains": runtime["brains"],
                            "disk_gb": runtime["disk_gb"], "battery": runtime["battery"], "quiet_hours": runtime["quiet_hours"],
                            "pressure": runtime["pressure"], "network": runtime["network"]},
                "memory": self.memory(),
                "goals": {k: v for k, v in self.goals().items() if k != "running_task"},
                "brain_use": self.brain_use(),
            }
        return {
            "generated": time.time(),
            "identity": identity,
            "structure": self.structure(),
            "runtime": runtime,
            "behavior": behavior,
            "capabilities": caps,
            "performance": self.performance(),
            "weaknesses": weak,
        }


# ——— network (measured; 2026-12-20) ———
# Whether this computer reaches the internet, measured: the name of a public host is resolved and checked by the same
# rule every fetch of SYRAX's obeys (netsafe.check_public: public addresses only), then one TCP connection to it is
# opened and closed. Nothing is sent. `online` is True, False (the name does not resolve, or no connection in time) or
# None when it could not be measured (switched off with SYRAX_NET_CHECK=0, or the connection was not permitted, as in a
# confined test run). The reading is kept NETWORK_TTL_S so a panel refresh does not open a connection each time.
NETWORK_HOSTS = ("https://example.com/", "https://www.wikipedia.org/")
NETWORK_TTL_S = 120.0
NETWORK_TIMEOUT_S = 2.0
_network: Dict[str, Any] = {}


def _reach(url: str) -> Optional[bool]:
    import socket
    from urllib.parse import urlsplit

    from syrax import netsafe

    try:
        netsafe.check_public(url)
    except netsafe.Refused as e:
        return False if "could not be resolved" in str(e) else None  # a private answer is no measurement of the internet
    try:
        with socket.create_connection((urlsplit(url).hostname, 443), timeout=NETWORK_TIMEOUT_S):
            return True
    except PermissionError:
        return None
    except OSError:
        return False


def network(now: Optional[float] = None, reach: Optional[Any] = None) -> dict:
    """{"online": True | False | None, "checked": when, "how": what was tried}; `reach` (tests) answers for a URL."""
    now = time.time() if now is None else now
    if reach is None and os.getenv("SYRAX_NET_CHECK", "1") == "0":
        return {"online": None, "checked": None, "how": "not measured (SYRAX_NET_CHECK=0)"}
    if reach is None and _network and now - _network["checked"] < NETWORK_TTL_S:
        return dict(_network)
    seen = []
    for url in NETWORK_HOSTS:
        try:
            seen.append((reach or _reach)(url))
        except Exception:
            seen.append(None)
        if seen[-1]:
            break
    online = True if any(s is True for s in seen) else False if all(s is False for s in seen) else None
    out = {"online": online, "checked": now,
           "how": f"a connection to {len(seen)} public host(s): " + ("reached" if online else "none reached" if online is False else "could not be measured")}
    if reach is None:
        _network.clear()
        _network.update(out)
    return out


def _implementation_of(tool: str) -> str:
    if tool.startswith("browser_"):
        return "browser-use MCP (backend/syrax/browser.py launches Chrome)"
    if tool.startswith("skill_"):
        return "backend/syrax/skills.py"
    return {
        "python_execute": "backend/syrax/tools.py AsyncPythonExecute",
        "str_replace_editor": "backend/syrax/editor.py",
        "desktop": "backend/syrax/desktop.py",
        "remember": "backend/syrax/memory.py",
        "recall": "backend/syrax/memory.py",
        "forget": "backend/syrax/memory.py",
        "ask_human": "backend/syrax/tools.py WebAskHuman",
        "terminate": "backend/app/tool/terminate.py",
        "self_inspect": "backend/syrax/selfmodel.py",
        "research": "backend/syrax/research.py",
        "know": "backend/syrax/research.py",
        "learn": "backend/syrax/research.py",
        "github_search": "backend/syrax/github_research.py",
        "paper_search": "backend/syrax/paper_research.py",
        "release": "backend/syrax/devloop.py",
        "repo_map": "backend/syrax/selfedit.py",
        "apply_patch": "backend/syrax/selfedit.py",
        "present": "backend/syrax/presentation.py",
        "experiment": "backend/syrax/experiments.py",
        "compare_versions": "backend/syrax/versions.py",
        "journal_query": "backend/syrax/journal_query.py",
        "data_query": "backend/syrax/data_query.py",
        "logic_check": "backend/syrax/logic_check.py",
        "remind": "backend/syrax/reminders.py",
        "undo": "backend/syrax/undo.py",
        "watch_topic": "backend/syrax/topics.py",
        "skill_create": "backend/syrax/skills.py",
    }.get(tool, "unknown")


def render(snapshot: dict, limit: int = 12000) -> str:
    text = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":"), default=str)
    if len(text) > limit:
        text = text[:limit] + "\n…[truncated; ask for a single section]"
    if isinstance(snapshot, dict) and isinstance(snapshot.get("identity"), dict) and "version" in snapshot["identity"]:
        ident = snapshot["identity"]
        v = ident.get("version")
        if v:
            headline = f"Running build: {v}"
            if ident.get("restart_pending"):
                headline += " (a newer commit is on disk, not running yet)"
            text = headline + "\n" + text
    return text


class SelfInspectTool(BaseTool):
    """Lets SYRAX read its own self-model (evidence-based)."""

    name: str = "self_inspect"
    description: str = (
        "Inspect yourself: identity and version, architecture and code layout, runtime "
        "resources, task history and failures from the journal, the capability registry with "
        "evidence, and derived weaknesses. Use it to answer questions about what you are, what "
        "you can do, what failed, or what to improve. Never guess these; call this. "
        "section=changes lists what changed in you over the last 7 days (new abilities and fixes, by date): use it "
        "for 'what is new', 'what did you learn', 'what can you do now that you could not before'. "
        "section=memory counts what you remember (by type, disputed, superseded, unused); section=goals lists your "
        "objectives by status and what blocks each. "
        "Pass task_id to read one journaled task (goal, status, events, checkpoints, objective); "
        "never query the journal database directly."
    )
    parameters: dict = {
        "type": "object",
        "properties": {
            "section": {
                "type": "string",
                "enum": list(SECTIONS),
                "description": "Which part to read. 'summary' is compact; 'all' is everything.",
            },
            "task_id": {"type": "string", "description": "Read this one journaled task instead of a section: an id the human, "
                                                         "the evidence or journal_query gave you, never one you made up."},
        },
    }
    model: Optional[Any] = None  # SelfModel, set by the core

    async def execute(self, section: str = "summary", task_id: str = "") -> ToolResult:
        if self.model is None:
            return ToolResult(error="self-model unavailable (core not started)")
        if task_id:
            return ToolResult(output=render_task(self.model.journal, task_id.strip()))
        try:
            snap = self.model.snapshot(section)
        except ValueError as e:
            return ToolResult(error=str(e))
        return ToolResult(output=render(snap))


def render_task(journal: Journal, task_id: str, max_events: int = 60) -> str:
    """One journaled task, compact enough for a model: the last events with
    their payloads clipped, checkpoints without their context."""
    d = journal.task_detail(task_id)
    if d is None:
        return f"No task {task_id!r} in the journal."
    events = [e for e in d["events"] if not e["type"].startswith("presentation.")]
    shown = events[-max_events:]
    lines = [json.dumps({k: d["task"].get(k) for k in ("task_id", "kind", "goal", "status", "stage", "result", "error")}, default=str)[:1500]]
    if len(events) > len(shown):
        lines.append(f"({len(events) - len(shown)} earlier events omitted)")
    for e in shown:
        lines.append(f"{e['type']}: {json.dumps(e['payload'], default=str)[:400]}")
    for cp in d["checkpoints"][-3:]:
        lines.append(f"checkpoint: {json.dumps(cp, default=str)[:300]}")
    if d.get("objective"):
        o = d["objective"]
        lines.append(f"objective #{o.get('id')}: {o.get('status')} {str(o.get('goal'))[:300]}")
    return "\n".join(lines)


# capture the loaded commit at import (process start) for the real repository
_LOADED_HEAD.setdefault(str(REPO_ROOT), _git(["rev-parse", "--short", "HEAD"], REPO_ROOT))


def _calibration(journal) -> dict:
    """How well SYRAX's stated expectations matched its outcomes (calibrate.summary); never fails the self-model."""
    try:
        from syrax import calibrate

        return calibrate.summary(journal)
    except Exception as e:
        return {"error": str(e)[:120]}


def _host_profile() -> dict:
    """The computer SYRAX runs on and what its desktop actions can do there (hostprofile.py)."""
    try:
        from syrax import hostprofile

        p = hostprofile.profile()
        return {k: v for k, v in p.items() if k != "tools"} | {"tools_found": sorted(t for t, ok in p["tools"].items() if ok)}
    except Exception as e:
        return {"error": str(e)[:200]}
