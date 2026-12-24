"""The runtime check of a landed own release (audit 2026-11-01, self-improvement F12, second half).

revert.py reverts an own release that made the full quality suite fall, but the next full quality run can be hours
away, and it needs brains. The launcher's known-good fallback (syrax.py, knowngood.py) catches a core that never
answers /health. Between the two, a release could come up and still be broken where nothing looked: a module it
changed that the core imports only later (a tool, a skill path, the autonomy loop's helpers) fails to import, or the
server stops answering after boot. Nothing measured that before the next quality run.

Now, when SYRAX boots on the commit its own last release created, a quick check runs in the background, once per
commit, with no brain call, bounded by CHECK_BUDGET_S:
  1. imports: a fresh interpreter imports every syrax module the release changed (tests excepted), plus syrax.server,
     and compiles every other Python file it changed, from the live tree (IMPORT_TIMEOUT_S);
  2. health: this server's own /health answers as SYRAX and its /ready says ready (polled up to HEALTH_WAIT_S;
     audit 2026-12-24: /health says "online" whatever the state, /ready checks the journal, the core and the loop).
It journals release.checked {commit, ok, checks, seconds, attempt, action}. A failed check reverts the commit through
revert.revert_commit, the same release path (the full gate and a second brain's review decide), when all hold:
  - the emergency stop is off and the autonomy level is 3 or more (the level the quality revert needs);
  - the running tree is still at that commit (a newer commit is not reverted from under);
  - the commit is not itself a revert (a revert that fails its check is the human's, never reverted again);
  - no runtime-check revert happened within REVERT_COOLDOWN_S (a check that fails on every release is the machine,
    not the code: one revert, then the human hears of it).
Otherwise it raises alert.raised {kind: "release_check"} so the human hears of it.

Restart-safe: the per-commit state lives in the journal's meta before the check starts (release_check:<sha12>, with
the attempt count). A restart in the middle runs the check again on the next boot, up to MAX_ATTEMPTS starts; past
that it is journaled ABANDONED and nothing is reverted (the launcher's known-good fallback owns a core that keeps
dying). The state is marked done before a revert starts, and revert_commit marks its commit once, so no boot ever
starts a second revert of the same commit.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from syrax.journal import BACKEND_ROOT, Journal

logger = logging.getLogger("syrax.releasecheck")

CHECK_BUDGET_S = 150.0  # the whole check, imports and health together
IMPORT_TIMEOUT_S = 90.0  # the fresh interpreter that imports the changed modules
HEALTH_WAIT_S = 60.0  # this server's /health, polled until it answers
HEALTH_EVERY_S = 2.0
MAX_ATTEMPTS = 2  # boots that started the check for one commit; past that it is abandoned, never reverted
REVERT_COOLDOWN_S = 6 * 3600.0  # at most one runtime-check revert in this window
ALWAYS_IMPORT = ("syrax.server",)  # what the core runs on, whatever the release changed
PLAN = {"why": "the runtime check after this release landed failed: the running SYRAX does not work on it",
        "risk": "the reverted change's own fix is undone; its objective may open again",
        "tests": "the full gate; the runtime check runs again on the revert"}


def _meta_key(commit: str) -> str:
    return f"release_check:{commit[:12]}"


def landed_release(journal: Journal, head: Optional[str]) -> Optional[Dict[str, Any]]:
    """The own release the running process is on: the newest commit.created when it is `head`, and not docs only."""
    if not head:
        return None
    last = journal.events_of_type("commit.created", limit=1)
    if not last or str(last[-1]["payload"].get("commit") or "") != head:
        return None
    e = last[-1]
    files = [str(f) for f in (e["payload"].get("files") or [])]
    if files and all(f.startswith("docs/") for f in files):
        return None  # nothing that runs changed
    return {"commit": head, "files": files, "summary": str(e["payload"].get("summary") or ""), "task_id": e.get("task_id")}


def modules_of(files: List[str]) -> Dict[str, List[str]]:
    """{"modules": syrax modules to import, "compile": other Python files to compile} from repository paths."""
    modules, compiled = list(ALWAYS_IMPORT), []
    for f in files:
        if not f.endswith(".py"):
            continue
        name = f.rsplit("/", 1)[-1]
        if f.startswith("backend/syrax/") and not name.startswith("test_") and name != "conftest.py" and "/_guard_site/" not in f:
            mod = f[len("backend/"):-3].replace("/", ".")
            if mod.endswith(".__init__"):
                mod = mod[: -len(".__init__")]
            if mod not in modules:
                modules.append(mod)
        else:
            compiled.append(f)
    return {"modules": modules, "compile": compiled}


_PROBE = """
import importlib, json, sys, traceback
mods, files = json.loads(sys.argv[1]), json.loads(sys.argv[2])
bad = []
for m in mods:
    try:
        importlib.import_module(m)
    except BaseException as e:
        bad.append({"what": m, "error": (type(e).__name__ + ": " + str(e))[:300]})
for f in files:
    try:
        compile(open(f, encoding="utf-8").read(), f, "exec")
    except FileNotFoundError:
        pass
    except BaseException as e:
        bad.append({"what": f, "error": (type(e).__name__ + ": " + str(e))[:300]})
sys.stdout.write(json.dumps(bad) + "\\n")
"""


def check_imports(files: List[str], root: Path = BACKEND_ROOT.parent, timeout: float = IMPORT_TIMEOUT_S) -> Dict[str, Any]:
    """A fresh interpreter, on the live tree, imports the changed modules and compiles the other changed Python."""
    plan = modules_of(files)
    compiled = [str(Path(root) / f) for f in plan["compile"]]
    try:
        r = subprocess.run([sys.executable, "-c", _PROBE, json.dumps(plan["modules"]), json.dumps(compiled)],
                           cwd=str(Path(root) / "backend"), capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout, env={**os.environ, "PYTHONPATH": str(Path(root) / "backend")})
    except subprocess.TimeoutExpired:
        return {"name": "imports", "ok": False, "detail": f"importing {', '.join(plan['modules'])} took over {timeout:.0f} s"}
    lines = (r.stdout or "").strip().splitlines()
    try:
        bad = json.loads(lines[-1]) if lines else None
    except ValueError:
        bad = None
    if r.returncode != 0 or not isinstance(bad, list):
        return {"name": "imports", "ok": False, "detail": f"the import probe exited {r.returncode}: {(r.stderr or r.stdout).strip()[-300:]}"}
    if bad:
        return {"name": "imports", "ok": False, "detail": "; ".join(f"{b['what']}: {b['error']}" for b in bad)[:600]}
    return {"name": "imports", "ok": True, "detail": f"{len(plan['modules'])} module(s) imported, {len(plan['compile'])} file(s) compiled"}


def health_url() -> str:
    host = os.getenv("SYRAX_HOST", "127.0.0.1")
    if host in ("", "0.0.0.0", "::"):
        host = "127.0.0.1"
    return f"http://{host}:{int(os.getenv('SYRAX_PORT', '8765'))}/health"


def _get_health(url: str) -> Optional[dict]:
    try:
        with urllib.request.urlopen(url, timeout=3) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except Exception:
        return None


def ready_url(health: str) -> str:
    return health[: -len("/health")] + "/ready" if health.endswith("/health") else health.rstrip("/") + "/ready"


def _get_ready(url: str) -> Optional[tuple]:
    """(status, body) from /ready: 200 or 503 with its JSON, 404 from a server that has no /ready; None when it
    could not be asked at all."""
    try:
        with urllib.request.urlopen(url, timeout=5) as r:
            return r.status, json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode("utf-8", "replace"))
        except Exception:
            return e.code, None
    except Exception:
        return None


async def check_health(url: Optional[str] = None, wait: float = HEALTH_WAIT_S, every: float = HEALTH_EVERY_S,
                       get: Callable[[str], Optional[dict]] = _get_health,
                       ready: Optional[Callable[[str], Optional[tuple]]] = None) -> Dict[str, Any]:
    """This server's /health answers as SYRAX within `wait` seconds, and its /ready says it is ready.

    Audit 2026-12-24: /health alone said "online" whatever the state. `ready` (to serve: journal, core, event loop),
    not `can_work`: a release is not reverted because the brains are out of quota. A server with no /ready (404) is
    judged by /health as before. A caller that passes its own `get` and no `ready` asks /health only."""
    url = url or health_url()
    if ready is None and get is _get_health:
        ready = _get_ready
    deadline = time.monotonic() + wait
    why = f"{url} did not answer as SYRAX within {wait:.0f} s"
    while True:
        body = await asyncio.to_thread(get, url)
        if isinstance(body, dict) and body.get("name") == "SYRAX":
            if ready is None:
                return {"name": "health", "ok": True, "detail": f"{url} answered ({body.get('status')})"}
            got = await asyncio.to_thread(ready, ready_url(url))
            status, said = got if got else (None, None)
            if status == 404:
                return {"name": "health", "ok": True, "detail": f"{url} answered ({body.get('status')}); it has no /ready"}
            if status == 200 and isinstance(said, dict) and said.get("ready") is True:
                return {"name": "health", "ok": True, "detail": f"{url} answered ({body.get('status')}) and /ready says ready"}
            reasons = ", ".join(str(r) for r in (said or {}).get("reasons") or []) if isinstance(said, dict) else ""
            why = f"{ready_url(url)} did not say ready within {wait:.0f} s ({reasons or f'status {status}'})"[:300]
        if time.monotonic() >= deadline:
            return {"name": "health", "ok": False, "detail": why}
        await asyncio.sleep(every)


async def run_checks(files: List[str], root: Path = BACKEND_ROOT.parent, health: Optional[Callable] = None,
                     imports: Optional[Callable] = None, budget: float = CHECK_BUDGET_S) -> List[Dict[str, Any]]:
    """The checks, bounded by `budget` as a whole: one that does not finish in it fails."""
    imports = imports or (lambda fs: asyncio.to_thread(check_imports, fs, root))
    health = health or check_health
    out: List[Dict[str, Any]] = []
    start = time.monotonic()
    for name, make in (("imports", lambda: imports(files)), ("health", lambda: health())):
        left = budget - (time.monotonic() - start)
        try:
            out.append(await asyncio.wait_for(make(), timeout=max(1.0, left)))
        except asyncio.TimeoutError:
            out.append({"name": name, "ok": False, "detail": f"did not finish within the check's {budget:.0f} s budget"})
        except Exception as e:  # a check that cannot run is not a verdict on the release
            out.append({"name": name, "ok": None, "detail": f"could not run: {type(e).__name__}: {e}"[:300]})
    return out


def _state(journal: Journal, commit: str) -> Dict[str, Any]:
    try:
        data = json.loads(journal.get_meta(_meta_key(commit)) or "{}")
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {"state": "done", "note": "unreadable state: never checked again"}


def _set_state(journal: Journal, commit: str, **data: Any) -> None:
    journal.set_meta(_meta_key(commit), json.dumps(data))


def is_revert(journal: Journal, commit: str) -> bool:
    """`commit` was made by a revert (revert.revert_commit journals it as revert_commit)."""
    return any(str(e["payload"].get("revert_commit") or "") == commit
               for e in journal.events_of_type("release.reverted", limit=200))


def revert_blocker(journal: Journal, commit: str, head: Optional[str], level: int) -> Optional[str]:
    """Why a failed check does not revert `commit`, or None when it may."""
    from syrax import estop

    if estop.active(journal):
        return "the emergency stop is on"
    if level < 3:
        return f"autonomy level {level} (a revert of its own release needs level 3 or more)"
    if head != commit:
        return f"the running tree moved on to {str(head or '?')[:12]}"
    if is_revert(journal, commit):
        return "it is itself a revert: a human decides"
    last = journal.get_meta("release_check_reverted_at")
    try:
        if last and time.time() - float(last) < REVERT_COOLDOWN_S:
            return f"a runtime check reverted a release {int((time.time() - float(last)) / 60)} min ago: a human looks first"
    except ValueError:
        pass
    return None


async def after_boot(journal: Journal, head: Optional[str], level: Callable[[], int], reviewer: Optional[Callable] = None,
                     root: Path = BACKEND_ROOT.parent, current_head: Optional[Callable[[], Optional[str]]] = None,
                     health: Optional[Callable] = None, imports: Optional[Callable] = None,
                     reverter: Optional[Callable] = None) -> Optional[Dict[str, Any]]:
    """Check the landed own release `head` once, and revert it through the release path when it fails. Returns the
    release.checked record, or None when there is nothing to check. Never raises."""
    try:
        return await _after_boot(journal, head, level, reviewer, Path(root), current_head, health, imports, reverter)
    except Exception as e:  # the check must never take the core down
        logger.warning(f"the runtime check of the landed release failed to run: {e}")
        return None


async def _after_boot(journal, head, level, reviewer, root, current_head, health, imports, reverter):
    if os.getenv("SYRAX_RELEASE_CHECK", "1") == "0":
        return None
    rel = await journal.run(landed_release, journal, head)
    if rel is None:
        return None
    commit = rel["commit"]
    st = await journal.run(_state, journal, commit)
    if st.get("state") == "done":
        return None
    attempt = int(st.get("attempts") or 0) + 1
    if attempt > MAX_ATTEMPTS:  # restarts cut it every time: say so, revert nothing
        rec = {"commit": commit, "ok": None, "outcome": "ABANDONED", "attempt": attempt - 1, "action": "none",
               "why": f"SYRAX restarted during the check {attempt - 1} times"}
        await journal.run(_set_state, journal, commit, state="done", attempts=attempt - 1, at=time.time())
        await journal.record("release.checked", rec)
        return rec
    await journal.run(_set_state, journal, commit, state="running", attempts=attempt, at=time.time())
    started = time.monotonic()
    checks = await run_checks(rel["files"], root=root, health=health, imports=imports)
    failed = [c for c in checks if c.get("ok") is False]
    rec: Dict[str, Any] = {"commit": commit, "ok": not failed, "outcome": "FAILED" if failed else "PASSED",
                           "checks": checks, "seconds": round(time.monotonic() - started, 1), "attempt": attempt,
                           "action": "none"}
    await journal.run(_set_state, journal, commit, state="done", attempts=attempt, at=time.time(), ok=not failed)
    if not failed:
        await journal.record("release.checked", rec)
        return rec
    from syrax.journal import _git_head

    now_head = await asyncio.to_thread(current_head or (lambda: _git_head(root)))
    blocker = await journal.run(revert_blocker, journal, commit, now_head, level())
    why = "; ".join(f"{c['name']}: {c['detail']}" for c in failed)[:500]
    if blocker:
        rec["action"] = f"not reverted: {blocker}"
        await journal.record("release.checked", rec)
        await journal.record("alert.raised", {"kind": "release_check",
                                              "detail": f"own release {commit[:12]} failed its runtime check ({why}); {rec['action']}"[:400]})
        return rec
    rec["action"] = "revert"
    await journal.record("release.checked", rec)
    await journal.run(journal.set_meta, "release_check_reverted_at", str(time.time()))
    summary = f"revert {commit[:12]} ({rel['summary'][:80]}): its runtime check failed after it landed: {why}"[:400]
    from syrax import revert

    do = reverter or revert.revert_commit
    report = await do(journal, commit, "runtime check failed", summary, dict(PLAN), {"cause": "runtime check", "failed": failed},
                      root=root, reviewer=reviewer)
    rec["revert"] = {"outcome": report.get("outcome"), "commit": report.get("commit"), "error": report.get("error")}
    if report.get("outcome") != "COMMITTED":
        await journal.record("alert.raised", {"kind": "release_check",
                                              "detail": f"own release {commit[:12]} failed its runtime check ({why}); the revert did not land: "
                                                        f"{report.get('outcome')} {report.get('error') or ''}"[:400]})
    return rec
