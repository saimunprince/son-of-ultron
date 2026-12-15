"""SYRAX skill factory: SYRAX writes a tool, its tests decide whether it exists.

    skill_create {name, purpose, code, test_code}
      → files written atomically under backend/skills/<name>/
      → py_compile both files
      → pytest test_skill.py in a subprocess (timeout)
      → registry row in the journal: VERIFIED (registered as a live tool)
        or FAILED (kept on disk with the pytest evidence, never registered)
      → skill.json metadata beside the code
    A revision of a VERIFIED skill is written and checked under .candidates/ first and replaces the live
    folder only when it passes; a failed revision leaves the old version live (skill.revision_failed).
    Imports of packages that are not installed refuse a skill; installing one is the owner's decision.

A skill is a normal engine tool: ``class Skill(BaseTool)`` with name,
description, parameters and ``async def execute(...)``. Once registered it
appears in the model's tool list on the next think step (ToolCallAgent calls
``available_tools.to_params()`` every step), so SYRAX can build a tool and use
it in the same task. VERIFIED skills are re-registered at boot from the
registry. Nothing here marks a skill VERIFIED without a passing test run.

A registered skill's calls run in a process of their own under the same guard
as python_execute's workers (IsolatedSkill, syrax._skill_child): the journal,
the keys and the backups stay read-only to it, and a call past its timeout is
killed with everything it started. Its tests run under that guard too.
"""

from __future__ import annotations

import ast
import asyncio
import hashlib
import importlib.util
import inspect
import json
import os
import py_compile
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from pydantic import Field

from app.tool.base import BaseTool, ToolResult
from app.tool.tool_collection import ToolCollection

from syrax.journal import BACKEND_ROOT, Journal, JournalError

SKILLS_ROOT = Path(os.getenv("SYRAX_SKILLS_DIR", str(BACKEND_ROOT / "skills")))
NAME_RE = re.compile(r"^[a-z][a-z0-9_]{2,30}$")
TEST_TIMEOUT_S = 120.0
MAX_CODE_CHARS = 60_000

# Live 2026-10-01: asked to "make yourself better", SYRAX wrote a skill that
# terminated every process above 20 % memory, and its test ran it for real on
# the owner's machine. A skill's tests execute its code on the host, so code
# that can hurt the machine is refused before anything runs. A human who wants
# such a capability writes it by hand.
from syrax import guard, permissions  # noqa: E402
from syrax.guard import HOST_HARM, TREE_DELETE, WEAKENS_GUARD  # noqa: E402  (one list for skills, python_execute and permissions)

# Live 2026-10-25 (audit): a skill runs in the server process, so code that assigns to, patches or reloads the
# gate's own modules (guard.WEAKENS_GUARD) never runs here, not even its tests.
UNSAFE = HOST_HARM + (TREE_DELETE,) + WEAKENS_GUARD

# Skill lifecycle (audit 2026-10-25): `version` in the registry counts verifications; `code_version` follows the
# content hash and moves only when the code does. Before new files go over a VERIFIED skill its files are kept under
# .versions/<code_version>/ (the last KEPT_VERSIONS), so the human can roll back; DISABLED sticks until the human
# enables; a new name that duplicates a VERIFIED skill's purpose (or its arguments and much of its purpose) is refused.
VERSIONS_DIR = ".versions"
VERIFIED_COPY = ".verified"  # the sources as last verified (S9)
KEPT_VERSIONS = 5
# A revision of a VERIFIED skill (audit 2026-10-27: pdf_text went VERIFIED -> FAILED live on 10-15 when a rewrite's
# tests failed over its own folder) is written to <root>/.candidates/<root name>/<name>/ and goes through the same
# gate there; only a candidate that passes is copied over the live folder (the replaced code kept first), so a failed
# revision leaves the live skill registered and VERIFIED. The extra <root name> level lets the candidate's tests import
# `skills.<name>.skill` from the candidate, not from the live folder.
CANDIDATES_DIR = ".candidates"
_CANDIDATE_PKG_INIT = "from pkgutil import extend_path\n\n__path__ = extend_path(__path__, __name__)  # other skills stay importable\n"
DUPLICATE_OVERLAP = 0.7  # purposes this alike are the same skill, whatever the arguments
SAME_ARGS_MIN = 2  # identical argument names count only from this many (translate {text} may live beside word_count {text})
SAME_ARGS_OVERLAP = 0.4  # ... and only with this much of the purpose in common


def hash_sources(sources: Dict[str, str]) -> str:
    """sha256 over {file name: text}, sorted by name, newlines normalized (CRLF on disk never changes the hash)."""
    h = hashlib.sha256()
    for fname in sorted(sources):
        text = (sources[fname] or "").replace("\r\n", "\n").replace("\r", "\n")
        h.update(fname.encode("utf-8") + b"\0" + text.encode("utf-8") + b"\0")
    return h.hexdigest()


def content_hash(skill_dir: Path) -> Optional[str]:
    """The hash of a skill folder's own .py files; None when there are none. Kept versions (.versions/) are not part of it."""
    files = sorted(p for p in Path(skill_dir).glob("*.py") if p.is_file())
    if not files:
        return None
    return hash_sources({p.name: p.read_text(encoding="utf-8", errors="replace") for p in files})


def schema_properties(code: str) -> Optional[set]:
    """The property names of `parameters` in `class Skill`, read from the source without running it (the code is not
    trusted before its safety check). None when the class, the dict or its literal keys cannot be found."""
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError):
        return None
    for node in ast.walk(tree):
        if not (isinstance(node, ast.ClassDef) and node.name == "Skill"):
            continue
        for stmt in node.body:
            target = stmt.target if isinstance(stmt, ast.AnnAssign) else (stmt.targets[0] if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 else None)
            if not (isinstance(target, ast.Name) and target.id == "parameters" and isinstance(getattr(stmt, "value", None), ast.Dict)):
                continue
            for k, v in zip(stmt.value.keys, stmt.value.values):
                if isinstance(k, ast.Constant) and k.value == "properties" and isinstance(v, ast.Dict):
                    return {pk.value for pk in v.keys if isinstance(pk, ast.Constant) and isinstance(pk.value, str)}
            return set()
    return None


def purpose_overlap(a: str, b: str) -> float:
    """Jaccard overlap of two purposes' content words (memory.content_words: words of 3+ letters minus stop words)."""
    from syrax.memory import content_words

    wa, wb = content_words(a or ""), content_words(b or "")
    return len(wa & wb) / max(1, len(wa | wb))


def unsafe_reasons(*sources: str) -> List[str]:
    text = "\n".join(sources)
    out: List[str] = []
    for rx, why in UNSAFE:
        if why not in out and rx.search(text):
            out.append(why)
    return out


# Dependencies (audit 2026-10-27): `dependencies` was free text nobody checked ("urllib" and "pytest" were recorded as
# dependencies) and an import of a package that is not installed was found only when the tests crashed. A skill's
# imports are read from its source now (never run): a top-level module that is not the standard library, not SYRAX's
# own packages and not installed refuses the skill before its tests run. Installing a package is the owner's call:
# nothing here ever pip-installs.
OWN_PACKAGES = frozenset({"app", "syrax", "skills"})
_IMPORT_GUARDS = frozenset({"ImportError", "ModuleNotFoundError", "Exception", "BaseException"})


def _guards_imports(handler: ast.ExceptHandler) -> bool:
    """True when an except clause catches a failed import (bare, ImportError, ModuleNotFoundError, Exception)."""
    t = handler.type
    if t is None:
        return True
    names = t.elts if isinstance(t, ast.Tuple) else [t]
    return any((isinstance(n, ast.Name) and n.id in _IMPORT_GUARDS) or (isinstance(n, ast.Attribute) and n.attr in _IMPORT_GUARDS) for n in names)


def imported_modules(code: str) -> set:
    """The top-level modules a source imports unconditionally (absolute imports only). An import inside a `try` whose
    handler catches ImportError is optional by design and not counted. Empty when the code does not parse (the compile
    stage reports that)."""
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError):
        return set()
    optional: set = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Try) and any(_guards_imports(h) for h in node.handlers):
            for stmt in node.body:
                optional.update(id(n) for n in ast.walk(stmt))
    out: set = set()
    for node in ast.walk(tree):
        if id(node) in optional:
            continue
        if isinstance(node, ast.Import):
            out.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
            out.add(node.module.split(".")[0])
    return out


def missing_dependencies(skill_dir: Path, own: Optional[set] = None) -> List[str]:
    """Modules the skill's .py files import that are not the standard library, not SYRAX's own packages (`own` adds
    names, e.g. the skill root's folder name) and not installed (importlib.util.find_spec; nothing is imported)."""
    allowed = set(OWN_PACKAGES) | set(own or ())
    stdlib = set(getattr(sys, "stdlib_module_names", ())) | set(sys.builtin_module_names) | {"__future__"}
    names: set = set()
    for p in sorted(Path(skill_dir).glob("*.py")):
        if p.is_file():
            names |= imported_modules(p.read_text(encoding="utf-8", errors="replace"))
    out = []
    for mod in sorted(names - stdlib - allowed):
        try:
            found = importlib.util.find_spec(mod) is not None
        except (ImportError, ValueError):
            found = False
        if not found:
            out.append(mod)
    return out


def dependency_refusal(missing: List[str]) -> str:
    return "; ".join(f"{m} is not installed" for m in missing) + (
        "; installing a package is the owner's decision. SYRAX never installs one: use the standard library or what is "
        "already installed, or ask the owner to install it.")


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text)
    os.replace(tmp, path)


def _clean_bytecode(skill_dir: Path) -> None:
    """Drop cached bytecode. A rewrite of the same size within the same second
    would otherwise be served from the stale .pyc (pyc validation is mtime+size)."""
    import shutil

    shutil.rmtree(skill_dir / "__pycache__", ignore_errors=True)
    for pyc in skill_dir.glob("*.pyc"):
        try:
            pyc.unlink()
        except OSError:
            pass


def _summary(out: str) -> Tuple[int, int]:
    """(passed, failed) from a pytest summary line; (0, 0) when absent."""
    passed = failed = 0
    m = re.search(r"(\d+) passed", out)
    if m:
        passed = int(m.group(1))
    m = re.search(r"(\d+) failed", out)
    if m:
        failed = int(m.group(1))
    m = re.search(r"(\d+) error", out)
    if m:
        failed += int(m.group(1))
    return passed, failed


def skill_test_names(path: Path) -> set:
    """The test function names in a test file (top level and in Test* classes); empty when it is missing or broken."""
    import ast

    try:
        tree = ast.parse(Path(path).read_text(encoding="utf-8", errors="replace"))
    except (OSError, SyntaxError, ValueError):
        return set()
    nodes = list(tree.body) + [n for c in tree.body if isinstance(c, ast.ClassDef) and c.name.startswith("Test") for n in c.body]
    return {n.name for n in nodes if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith("test")}


def _source_hash(skill_dir: Path) -> str:
    """The skill's own sources as one hash: skill.py, test_skill.py and __init__.py (a missing file counts too)."""
    h = hashlib.sha256()
    for name in ("skill.py", "test_skill.py", "__init__.py"):
        f = Path(skill_dir) / name
        h.update(name.encode() + b"\0" + (f.read_bytes() if f.is_file() else b"<missing>") + b"\0")
    return h.hexdigest()


def vendored_files(skill_dir: Path) -> List[str]:
    """What in a skill's folder marks a vendored package (verify.vendored_reason), as "path: why"."""
    from syrax.verify import vendored_reason

    out = []
    for p in sorted(Path(skill_dir).rglob("*")):
        rel = p.relative_to(skill_dir).as_posix()
        why = vendored_reason(rel + "/x" if p.is_dir() and not p.is_symlink() else rel)  # an empty six.dist-info/ counts too
        if why:
            out.append(f"{rel}: {why}")
    return out


def run_skill_tests(skill_dir: Path, timeout: float = TEST_TIMEOUT_S) -> dict:
    """Compile and test a skill in a subprocess. Returns evidence, never raises.

    The tests import the skill as ``<root dir name>.<name>.skill`` (``skills.<name>.skill``
    for the default root), so the root's parent goes first on PYTHONPATH."""
    started = time.monotonic()
    skill_dir = Path(skill_dir)
    _clean_bytecode(skill_dir)
    for f in ("skill.py", "test_skill.py"):
        try:
            py_compile.compile(str(skill_dir / f), doraise=True)
        except py_compile.PyCompileError as e:
            return {"status": "FAILED", "stage": "compile", "file": f, "evidence": str(e)[-1500:], "passed": 0, "failed": 0, "ms": 0}
        except FileNotFoundError:
            return {"status": "FAILED", "stage": "compile", "file": f, "evidence": f"{f} missing", "passed": 0, "failed": 0, "ms": 0}
    # Live 2026-10-25 (audit): this child inherited a plain os.environ, so a skill's test could write brains.json
    # or the journal that python_execute's children are kept away from. It gets the same guard now, as an env of
    # its own (guard.child_env would set it on the server's os.environ): SYRAX_GUARD_PATHS, and the sitecustomize
    # that installs the guard first on PYTHONPATH.
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join([guard.SITE_DIR, str(skill_dir.parent.parent), str(BACKEND_ROOT)]),
        guard.ENV: os.pathsep.join(guard.protected_paths()),
        "SYRAX_JOURNAL_FILE": str(skill_dir / ".test-journal.db"),
        "SYRAX_DISABLE_BROWSER_USE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    _clean_bytecode(skill_dir)  # py_compile above wrote a .pyc
    from syrax import _confine

    # 2026-10-29: a skill's tests are code SYRAX may have written; they change files only in the skill's folder and a
    # private TMPDIR (Linux Landlock via the running server's _confine.py, like the release gate)
    tmp = tempfile.mkdtemp(prefix="syrax_skilltest_tmp_")
    env["TMPDIR"] = tmp
    # Audit 2026-11-01 (S3): the run had only a write boundary, so a test read a protected keys file and reached the
    # local model (11434), the UI and pypi. It now gets what own code's python_execute gets: reading limited to the
    # system, the interpreter and the repository without backend/config, and TCP only to the web and DNS.
    from syrax import tools as _tools

    readable = [*_tools.read_roots(), str(skill_dir), str(skill_dir.parent), str(skill_dir.parent.parent), tmp, guard.SITE_DIR]
    before = _source_hash(skill_dir)
    # Audit 2026-11-01 (S11): Windows has no Landlock, so _confine.wrap left the run unconfined there. It now runs at
    # Low integrity in a kill-on-close job (syrax._winconfine): it may write only the skill's folder and its TMP, and
    # may not read the secrets folder. A no-op off Windows.
    from syrax import _winconfine

    if _winconfine.available():
        env["TEMP"] = env["TMP"] = tmp
    cmd = _confine.wrap([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--rootdir", str(skill_dir),
                         str(skill_dir / "test_skill.py")], [skill_dir, tmp], readable=readable,
                        listable=_tools.list_roots(), tcp_connect=_tools.OWN_TCP_PORTS)
    try:
        with _winconfine.boundary([skill_dir, tmp]):
            proc = subprocess.run(
                # --rootdir: pytest lists every folder between its rootdir and the test; under %TEMP% that
                # once tripped over a Chrome temp folder vanishing mid-listing (2026-10-12) and failed good skills
                _winconfine.wrap(cmd), cwd=str(BACKEND_ROOT), capture_output=True, text=True, timeout=timeout, env=env,
            )
    except subprocess.TimeoutExpired:
        shutil.rmtree(tmp, ignore_errors=True)
        return {"status": "FAILED", "stage": "test", "evidence": f"tests timed out after {timeout}s", "passed": 0, "failed": 0, "ms": int((time.monotonic() - started) * 1000)}
    shutil.rmtree(tmp, ignore_errors=True)
    # Audit 2026-11-01 (S1): the tests may write the skill's folder, and one rewrote skill.py after the safety scan;
    # the rewritten code was registered as VERIFIED. What ran its tests must be what gets registered.
    if _source_hash(skill_dir) != before:
        return {"status": "FAILED", "stage": "tampered", "evidence": "the tests changed the skill's own source files "
                "(skill.py, test_skill.py or __init__.py) while they ran; what was scanned is not what would be registered",
                "passed": 0, "failed": 0, "ms": int((time.monotonic() - started) * 1000)}
    # Audit 2026-11-01 (S10): the tests may write the skill's folder and reach the web, so they could install a
    # package into it (pip/uv --target); the copy would ride along with the skill. Installing is the owner's decision.
    vendored = vendored_files(skill_dir)
    if vendored:
        return {"status": "FAILED", "stage": "vendored", "evidence": "the skill's folder holds a vendored package after its "
                "tests ran: " + "; ".join(vendored[:6]) + ". Installing a package is the owner's decision; SYRAX never "
                "installs one, not in a test either.", "passed": 0, "failed": 0, "ms": int((time.monotonic() - started) * 1000)}
    out = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
    passed, failed = _summary(out)
    ok = proc.returncode == 0 and passed > 0 and failed == 0
    tail = "\n".join(out.strip().splitlines()[-40:])
    return {
        "status": "VERIFIED" if ok else "FAILED",
        "stage": "test",
        "exit_code": proc.returncode,
        "evidence": tail if not ok else f"{passed} passed",
        "passed": passed,
        "failed": failed,
        "ms": int((time.monotonic() - started) * 1000),
    }


def load_skill(skill_dir: Path) -> BaseTool:
    """Import skills/<name>/skill.py and instantiate its Skill class."""
    path = skill_dir / "skill.py"
    _clean_bytecode(skill_dir)
    modname = f"syrax_skill_{skill_dir.name}_{int(path.stat().st_mtime_ns)}"
    spec = importlib.util.spec_from_file_location(modname, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[modname] = module
    spec.loader.exec_module(module)
    cls = getattr(module, "Skill", None)
    if cls is None or not (isinstance(cls, type) and issubclass(cls, BaseTool)):
        raise ImportError("skill.py must define class Skill(BaseTool)")
    tool = cls()
    if tool.name != skill_dir.name:
        raise ImportError(f"Skill.name must be {skill_dir.name!r}, got {tool.name!r}")
    return tool


# A registered skill runs in a process of its own. Live 2026-10-12, a skill's blocking call froze the whole server
# (disk_usage ran os.walk("C:\\") inside its async execute(); WebSocket, voice and /health stopped,
# stall-20261012-163219.txt), so skills moved to a worker thread. Audit 2026-10-25/27 (open item 8): that thread was
# still the server process, outside the guard python_execute's workers get, so a skill handed the journal's path, the
# keys (brains.json) or a backup as its argument could write it, and a call past SKILL_CALL_TIMEOUT_S ran on forever
# in the background. Each call now starts a child (syrax._skill_child) that installs the same guard as a python_execute
# worker (guard.child_env + guard.install with guard.protected_paths(), so every Python it starts is guarded too),
# imports the skill there and runs execute(**kwargs); its result or its exception comes back over a pipe. A call past
# the timeout kills the child and everything it started (tools._kill_quietly, the whole tree), and a task abort does the
# same. Prebuilt skills (backend/prebuilt/, human-written) run the same way: none of them needs an object of the server
# process (they import the standard library, installed packages and syrax.browser.find_chrome), and they are
# installed into the same folder as SYRAX's own skills, where SYRAX can revise them. The cost is a process start and
# the import of app.tool.base per call (about half a second).
SKILL_CALL_TIMEOUT_S = 180.0
SKILL_START_TIMEOUT_S = 30.0  # starting the child normally takes well under a second


def _tool_result_class(name: str) -> type:
    """ToolResult or its subclass of that name in app.tool.base (CLIResult, ToolFailure); ToolResult otherwise."""
    import app.tool.base as base

    cls = getattr(base, name, None)
    return cls if isinstance(cls, type) and issubclass(cls, ToolResult) else ToolResult


def _unpack_result(msg: dict) -> Any:
    """The child's answer as the call's return value, or the skill's exception raised here."""
    import pickle

    kind = msg.get("kind")
    if kind == "tool_result":
        return _tool_result_class(str(msg.get("cls") or ""))(**(msg.get("fields") or {}))
    if kind == "value":
        if msg.get("pickled") is not None:
            try:
                return pickle.loads(msg["pickled"])
            except Exception:
                pass  # a value of the skill's own class: its text stands for it
        return msg.get("text")
    if msg.get("pickled") is not None:
        try:
            err = pickle.loads(msg["pickled"])
        except Exception:
            err = None
        if isinstance(err, Exception):
            raise err
    if msg.get("stage") == "guard":
        return ToolResult(error=f"the skill did not run: its guard could not be installed ({msg.get('type')}: {msg.get('message')})")
    raise RuntimeError(f"{msg.get('type')}: {msg.get('message')}")


def _skill_source(tool: BaseTool) -> Tuple[str, Optional[str], str]:
    """(module name, module file, class qualname): what the child needs to build the same tool."""
    cls = type(tool)
    mod = sys.modules.get(cls.__module__)
    return cls.__module__, getattr(mod, "__file__", None), cls.__qualname__


def _timed_out(name: str, timeout: float) -> ToolResult:
    return ToolResult(error=f"`{name}` did not finish within {int(timeout)} s, so SYRAX stopped it (its process and everything it "
                            "started were ended; its result is lost). Try a smaller input.")


async def run_skill_call(tool: BaseTool, kwargs: dict, name: Optional[str] = None) -> Any:
    """One call of `tool` in a guarded, OS-confined child process (tools.confinement: rlimits for every call, the
    Landlock boundary for SYRAX's own work); a call past SKILL_CALL_TIMEOUT_S kills the child's tree."""
    import shutil
    import tempfile

    from syrax import tools as _tools

    tmp = tempfile.mkdtemp(prefix="syrax_skill_tmp_")
    try:
        spec = _tools.confinement(_tools.TASK_KIND, os.devnull, tmp, int(SKILL_CALL_TIMEOUT_S))
        return await _run_skill_call(tool, kwargs, name, spec)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


async def _run_skill_call(tool: BaseTool, kwargs: dict, name: Optional[str], confine: dict) -> Any:
    import multiprocessing

    from syrax import _skill_child
    from syrax.tools import _kill_quietly, _poll, ensure_spawn, start_without_main

    name = name or getattr(tool, "name", "skill")
    timeout = float(SKILL_CALL_TIMEOUT_S)
    module, file, qualname = _skill_source(tool)
    extra = [str(Path(file).resolve().parent.parent.parent), str(BACKEND_ROOT)] if file else []  # `from skills.<other>.skill import`
    if file and confine.get("readable") is not None:  # under the read boundary: its own skills folder is readable
        skills_dir = Path(file).resolve().parent.parent
        confine = {**confine, "readable": [*confine["readable"], str(skills_dir)],
                   "listable": [*(confine.get("listable") or []), str(skills_dir.parent)]}
    deadline = time.monotonic() + timeout
    ensure_spawn()  # spawned, never forked: a fork carries the server's open journal and keys (2026-10-28)
    recv, send = multiprocessing.Pipe(duplex=False)
    proc = multiprocessing.Process(target=_skill_child.run, args=(module, file, qualname, dict(kwargs), send, guard.protected_paths(), extra, confine),
                                   daemon=True, name=f"syrax-skill-{name}")
    abandoned = threading.Event()  # set when nobody waits for the start any more (tools.start_without_main)
    starter = asyncio.ensure_future(asyncio.to_thread(start_without_main, proc, abandoned))
    try:
        done, _ = await asyncio.wait({starter}, timeout=max(0.05, min(SKILL_START_TIMEOUT_S, timeout)))
    except asyncio.CancelledError:
        abandoned.set()
        starter.add_done_callback(lambda _f: _kill_quietly(proc))
        raise
    if not done:  # whatever the stuck start brings up later is killed
        abandoned.set()
        starter.add_done_callback(lambda _f: _kill_quietly(proc))
        recv.close()
        if time.monotonic() >= deadline:
            return _timed_out(name, timeout)
        return ToolResult(error=f"`{name}` could not start its process within {SKILL_START_TIMEOUT_S:g} s (the machine may be short of memory); nothing ran")
    if starter.exception() is not None:
        recv.close()
        return ToolResult(error=f"`{name}` could not start its process: {starter.exception()}; nothing ran")
    send.close()  # the child holds its own end; EOF once it is gone
    msg = None
    try:
        while time.monotonic() < deadline:
            if _poll(recv):
                try:
                    msg = recv.recv()
                except (EOFError, OSError):
                    pass
                break
            if not proc.is_alive():
                if _poll(recv, 0.2):  # sent just before it exited
                    try:
                        msg = recv.recv()
                    except (EOFError, OSError):
                        pass
                break
            await asyncio.sleep(0.05)
    except asyncio.CancelledError:  # the task was aborted: the call ends with it
        _kill_quietly(proc)
        recv.close()
        raise
    recv.close()
    if msg is None and proc.is_alive() and time.monotonic() >= deadline:
        await asyncio.to_thread(_kill_quietly, proc)  # the tree's wait stays off the event loop
        return _timed_out(name, timeout)
    if proc.is_alive():  # it answered (or closed its end): what it started on purpose outlives it, as after a normal exit
        await asyncio.to_thread(proc.join, 2)
        _kill_quietly(proc, tree=False)
    if msg is None:
        return ToolResult(error=f"`{name}` stopped (exit code {proc.exitcode}) before returning a result")
    return _unpack_result(msg)


class IsolatedSkill(BaseTool):
    """The live tool for a skill: same name, description and schema; each call runs in a guarded process of its own."""

    inner: Any = Field(default=None, exclude=True)

    @classmethod
    def wrap(cls, tool: BaseTool) -> "IsolatedSkill":
        return cls(name=tool.name, description=tool.description, parameters=tool.parameters, inner=tool)

    @property
    def risk(self) -> str:
        return str(getattr(self.inner, "risk", "") or "")

    async def execute(self, **kwargs) -> Any:
        return await run_skill_call(self.inner, kwargs, self.name)


def schema_problems(tool: BaseTool) -> List[str]:
    """Arguments of execute() that its JSON schema does not declare. A model only
    knows the arguments the schema shows (live 2026-10-12: SYRAX built disk_usage
    with execute(path, top_n) and no `parameters`; its own tests passed, and no
    model could have called it)."""
    params = getattr(tool, "parameters", None)
    params = params if isinstance(params, dict) else {}
    props = set((params.get("properties") or {}).keys()) if isinstance(params.get("properties"), dict) else set()
    required = set(params.get("required") or [])
    out = []
    for name, p in inspect.signature(tool.execute).parameters.items():
        if p.kind in (p.VAR_POSITIONAL, p.VAR_KEYWORD):
            continue
        if name not in props:
            out.append(f"execute() takes `{name}` but `parameters.properties` does not declare it")
        elif p.default is p.empty and name not in required:
            out.append(f"`{name}` has no default but is not in `parameters.required`")
    return out


class NotOnThisPlatform(ValueError):
    """A verified skill that declares the operating systems it runs on, and this is not one of them."""


# Audit 2026-11-01 (skills S12): only a declared `platforms` hid a skill; Windows-only code that declared none was a
# VERIFIED tool on Linux. Such code is recognised by the APIs it uses, unless it checks the platform itself.
_WIN_ONLY = re.compile(r"\bwindll\b|\bwinreg\b|\bpowershell(?:\.exe)?\b|SystemParametersInfo|\bwin32api\b|\bwin32con\b|\bpywinauto\b", re.I)
_MAC_ONLY = re.compile(r"\bosascript\b|\bAppKit\b|\bNSWorkspace\b")
_CHECKS_PLATFORM = re.compile(r"\bsys\.platform\b|\bplatform\.system\(|\bos\.name\b")


def inferred_platforms(source: str) -> tuple:
    """The platforms a skill's source can only run on, from the APIs it uses; () when it checks the platform itself or
    uses none of them."""
    if not source or _CHECKS_PLATFORM.search(source):
        return ()
    if _WIN_ONLY.search(source):
        return ("win32",)
    if _MAC_ONLY.search(source):
        return ("darwin",)
    return ()


def unannotated_fields(code: str) -> List[str]:
    """BaseTool fields that `class Skill` assigns without an annotation (`name = "x"`), in order. pydantic refuses
    them at import ("Field 'name' defined on a base class was overridden by a non-annotated attribute"); live
    2026-11-01 three new skills failed their first gate run on it. A syntax error is left to the gate."""
    try:
        tree = ast.parse(code or "")
    except SyntaxError:
        return []
    fields = set(BaseTool.model_fields)
    out: List[str] = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == "Skill":
            for stmt in node.body:
                if isinstance(stmt, ast.Assign):
                    out += [t.id for t in stmt.targets if isinstance(t, ast.Name) and t.id in fields and t.id not in out]
    return out


def platform_problem(tool: Any, source: Optional[str] = None) -> Optional[str]:
    """Why `tool` cannot run here, or None. A skill may declare `platforms` (sys.platform values: "win32", "linux",
    "darwin"); none declared means every system. Audit 2026-10-29: wallpaper and screen_brightness are Windows code
    (ctypes.windll, powershell) yet were VERIFIED tools on Linux, offered to the brain and failing at every call."""
    plats = getattr(tool, "platforms", None)
    if plats and sys.platform not in tuple(plats):
        return f"runs on {', '.join(plats)}, not on {sys.platform}"
    guessed = () if plats else inferred_platforms(source or "")
    if guessed and sys.platform not in guessed:
        return f"its code uses {', '.join(guessed)}-only APIs and declares no platforms; not on {sys.platform}"
    return None


class SkillFactory:
    def __init__(self, journal: Journal, root: Optional[Path] = None, task_id_provider: Optional[Callable[[], Optional[str]]] = None):
        self.journal = journal
        self.root = Path(root or SKILLS_ROOT)  # resolved at call time so tests can point it elsewhere
        self.task_id_provider = task_id_provider or (lambda: None)
        # Audit 2026-11-01 (F14): skill code went live with no second brain (core wires its cross-brain review here)
        self.reviewer: Optional[Callable[..., Any]] = None
        self.collection: Optional[ToolCollection] = None  # the live agent's tools
        self.loaded: Dict[str, BaseTool] = {}
        # verified skills this system cannot run (platform_problem): never registered here, their status untouched,
        # since the journal may be shared with a PC where they do run (the Windows journal, merged 2026-10-29)
        self.unavailable: Dict[str, str] = {}

    def attach(self, collection: ToolCollection) -> int:
        """Bind to the agent's tool collection and register VERIFIED skills."""
        self.collection = collection
        n = 0
        for row in self.journal.skills(status="VERIFIED"):
            if not row.get("content_hash"):
                # Verified before skills carried a hash (the lifecycle, 2026-10-25) and never re-verified since (a
                # prebuilt skill stays CURRENT): live 2026-10-26, 17 of 17 rows had none. Without one, the first code
                # change kept code_version 1 and a second one overwrote .versions/1, the original code. The files on
                # disk are the verified ones: their hash is stored, no version moves.
                try:
                    self.journal.backfill_skill_hash_sync(row["name"], content_hash(self.root / row["name"]))
                except Exception:
                    pass  # the next verification stores it; a missing hash never stops a skill from loading
            now = content_hash(self.root / row["name"]) if row.get("content_hash") else None
            try:
                src = self.root / row["name"] / "skill.py"
                unsafe = unsafe_reasons(src.read_text(encoding="utf-8", errors="replace")) if src.is_file() else []
                if unsafe:
                    raise ValueError("unsafe code: " + "; ".join(unsafe))
                if now is not None and now != row["content_hash"]:
                    # Audit 2026-11-01 (skills S4, confirmed): code edited on disk after its verification was
                    # registered as VERIFIED at the next boot, untested. It waits for a test (skill_test, or the
                    # prebuilt installer, which re-verifies a changed shipped skill right after this).
                    # Audit 2026-12-15: it was imported here first, to check its schema, so changed code ran in
                    # the server at every start before anything had tested or reviewed it. It is not loaded now.
                    # Code that is no longer Python is FAILED as before: compiled, never run.
                    compile(src.read_text(encoding="utf-8", errors="replace"), str(src), "exec")
                    self.journal.set_skill_status_sync(row["name"], "NOT_TESTED", note=(
                        f"its code changed on disk since it was verified ({str(row['content_hash'])[:12]} -> {now[:12]}); "
                        "not loaded until skill_test verifies it again"))
                    continue
                self._register(row["name"])
                n += 1
            except NotOnThisPlatform as e:
                self.unavailable[row["name"]] = str(e)
            except Exception as e:  # a skill that no longer loads is not VERIFIED
                self.journal.set_skill_status_sync(row["name"], "FAILED", note=f"failed to load at boot: {e}")
        return n

    def _register(self, name: str) -> BaseTool:
        assert self.collection is not None
        tool = load_skill(self.root / name)
        src = self.root / name / "skill.py"
        why = platform_problem(tool, src.read_text(encoding="utf-8", errors="replace") if src.is_file() else None)
        if why:
            self._unregister(name)
            raise NotOnThisPlatform(why)
        self.unavailable.pop(name, None)
        problems = schema_problems(tool)
        if problems:
            raise ValueError("a model could not call it: " + "; ".join(problems))
        self._unregister(name)
        live = IsolatedSkill.wrap(tool)
        self.collection.add_tool(live)
        self.loaded[name] = live
        permissions.declare(name, self.risk_of(name, tool))
        return live

    def risk_of(self, name: str, tool: Optional[BaseTool] = None) -> str:
        """A skill's permission level: what its source shows, raised (never
        lowered) by a `risk` it declares on its Skill class; floor WRITE."""
        src = self.root / name / "skill.py"
        shown = permissions.level_of_source(src.read_text(encoding="utf-8", errors="replace"))[0] if src.is_file() else permissions.WRITE
        declared = str(getattr(tool, "risk", "") or "").upper()
        return permissions.highest(permissions.WRITE, shown, declared if declared in permissions.ORDER else permissions.WRITE)

    def _unregister(self, name: str) -> bool:
        permissions.undeclare(name)
        if self.collection is None or name not in self.collection.tool_map:
            return False
        self.collection.tools = tuple(t for t in self.collection.tools if t.name != name)
        self.collection.tool_map.pop(name, None)
        self.loaded.pop(name, None)
        return True

    def reserved(self, name: str) -> bool:
        if self.collection is None:
            return False
        return name in self.collection.tool_map and name not in self.loaded

    # ——— lifecycle: kept versions, disable, duplicates ———

    def versions_dir(self, name: str) -> Path:
        return self.root / name / VERSIONS_DIR

    def kept_versions(self, name: str) -> List[int]:
        """The code versions kept on disk for `name`, oldest first."""
        d = self.versions_dir(name)
        if not d.is_dir():
            return []
        return sorted(int(p.name) for p in d.iterdir() if p.is_dir() and p.name.isdigit())

    def keep_version(self, name: str, new_hash: Optional[str] = None) -> Optional[int]:
        """Copy a VERIFIED skill's current files to .versions/<code_version>/ before new ones go over them, and
        prune to the last KEPT_VERSIONS. Nothing is kept when the skill is not VERIFIED, when there are no files,
        or when `new_hash` says the incoming code is the same. Returns the kept code version."""
        row = self.journal.skill(name)
        skill_dir = self.root / name
        if row is None or row.get("status") != "VERIFIED":
            return None
        current = content_hash(skill_dir)
        if current is None or (new_hash is not None and new_hash == current):
            return None
        code_version = int(row.get("code_version") or 1)
        dst = self.versions_dir(name) / str(code_version)
        shutil.rmtree(dst, ignore_errors=True)
        dst.mkdir(parents=True, exist_ok=True)
        for p in sorted(skill_dir.glob("*.py")) + [skill_dir / "skill.json"]:
            if p.is_file():
                shutil.copyfile(p, dst / p.name)
        for old in self.kept_versions(name)[:-KEPT_VERSIONS]:
            shutil.rmtree(self.versions_dir(name) / str(old), ignore_errors=True)
        return code_version

    async def rollback(self, name: str) -> dict:
        """The human's undo (WS `skill_rollback`; there is no agent tool for it): the newest kept version goes back
        into place and through the normal verify path, so it is registered only when its tests pass and ends FAILED
        with the evidence otherwise. The code it replaces is kept too (when VERIFIED), so a rollback can be undone
        by another. Refuses when nothing is kept. Journals skill.rolled_back {skill, from_hash, to_hash, status}."""
        row = self.journal.skill(name)
        if row is None:
            raise ValueError(f"no skill named {name!r}")
        kept = self.kept_versions(name)
        if not kept:
            raise ValueError(f"nothing kept for {name!r}: no earlier version to roll back to")
        src = self.versions_dir(name) / str(kept[-1])
        skill_dir = self.root / name
        from_hash = content_hash(skill_dir) or row.get("content_hash")
        to_hash = content_hash(src)
        self.keep_version(name, new_hash=to_hash)
        self._unregister(name)
        for p in sorted(src.glob("*.py")):
            shutil.copyfile(p, skill_dir / p.name)
        shutil.rmtree(src, ignore_errors=True)  # it is the live code now; keep_version stores it again when it is replaced
        _clean_bytecode(skill_dir)
        result = await self.verify(name)
        await self.journal.record("skill.rolled_back", {
            "skill": name, "from_hash": from_hash, "to_hash": to_hash, "status": result["status"],
            "from_code_version": row.get("code_version"), "code_version": result.get("code_version"), "kept_version": kept[-1],
        }, task_id=self.task_id_provider())
        return result

    def disabled_reason(self, name: str) -> Optional[str]:
        """Why skill_create/skill_test refuse `name`: the human disabled it (skill_test remove → DISABLED sticks in the
        registry) and only the human's `skill_enable` turns it back on. None when the name is free to use."""
        row = self.journal.skill(name)
        if row is not None and row.get("status") == "DISABLED":
            return f"{name} was disabled by the human; `skill_enable` turns it back on"
        return None

    async def enable(self, name: str) -> dict:
        """The human turns a DISABLED skill back on (WS `skill_enable`; no agent tool): it goes through the normal
        verify path and is registered again only when its tests pass. Journals skill.enabled {skill, status}."""
        row = self.journal.skill(name)
        if row is None:
            raise ValueError(f"no skill named {name!r}")
        if row.get("status") != "DISABLED":
            raise ValueError(f"{name!r} is not disabled (it is {row.get('status')})")
        result = await self.verify(name)
        await self.journal.record("skill.enabled", {"skill": name, "status": result["status"], "code_version": result.get("code_version"),
                                                    "content_hash": result.get("content_hash")}, task_id=self.task_id_provider())
        return result

    def duplicate_of(self, name: str, purpose: str, code: str, statuses: tuple = ("VERIFIED",)) -> Optional[dict]:
        """The VERIFIED skill (another name) that `code`/`purpose` would duplicate: purposes whose content words
        overlap by DUPLICATE_OVERLAP or more, or the same set of SAME_ARGS_MIN+ `parameters` property names with
        SAME_ARGS_OVERLAP of the purpose in common. Identical argument names alone never refuse: `text` is what
        most text tools take."""
        props = schema_properties(code) or set()
        for row in (r for st in statuses for r in self.journal.skills(status=st)):
            if row["name"] == name:
                continue
            overlap = purpose_overlap(purpose, row.get("purpose") or "")
            if overlap >= DUPLICATE_OVERLAP:
                return row
            if len(props) >= SAME_ARGS_MIN and overlap >= SAME_ARGS_OVERLAP:
                src = self.root / row["name"] / "skill.py"
                theirs = schema_properties(src.read_text(encoding="utf-8", errors="replace")) if src.is_file() else None
                if theirs == props:
                    return row
        return None

    async def create(self, name: str, purpose: str, code: str, test_code: str,
                     dependencies: Optional[List[str]] = None, known_limitations: Optional[List[str]] = None) -> dict:
        if not NAME_RE.match(name or ""):
            raise ValueError("name must match ^[a-z][a-z0-9_]{2,30}$")
        if self.reserved(name):
            raise ValueError(f"{name!r} is a built-in tool; pick another name")
        if not (purpose or "").strip():
            raise ValueError("purpose required")
        if not code or not test_code:
            raise ValueError("code and test_code are both required: a skill without tests cannot be verified")
        if len(code) > MAX_CODE_CHARS or len(test_code) > MAX_CODE_CHARS:
            raise ValueError("code too large")
        if "class Skill" not in code:
            raise ValueError("code must define class Skill(BaseTool)")
        if "def test_" not in test_code:
            raise ValueError("test_code must define at least one test_ function")
        bare = unannotated_fields(code)
        if bare:
            raise ValueError("class Skill must annotate the fields it sets, or pydantic refuses it: write "
                             + ", ".join(f"`{n}: {'dict' if n == 'parameters' else 'str'} = ...`" for n in bare)
                             + f" instead of `{bare[0]} = ...`")
        if self.journal.skill(name) is None:  # a new name; the same name is how a skill is improved
            twin = self.duplicate_of(name, purpose, code)
            if twin is not None:
                raise ValueError(f"a skill for this exists: {twin['name']} — {twin.get('purpose') or ''}; "
                                 f"extend it (skill_create with that name) instead of a duplicate")
            # Audit 2026-11-01 (S13): a twin of a skill that failed its tests is refused; fix that one. A twin of a
            # DISABLED skill stays allowed: only VERIFIED skills claim a purpose (test_skill_lifecycle, a contract)
            broken = self.duplicate_of(name, purpose, code, statuses=("FAILED",))
            if broken is not None:
                raise ValueError(f"a skill for this exists and failed its tests: {broken['name']} — {broken.get('purpose') or ''}; "
                                 f"fix it under its own name (skill_create {broken['name']}) instead of starting a twin")
        skill_dir = self.root / name
        task_id = self.task_id_provider()
        files = {"skill.py": code, "test_skill.py": test_code, "__init__.py": ""}
        existing = self.journal.skill(name)
        if existing is not None and existing.get("status") == "VERIFIED" and (skill_dir / "skill.py").is_file():
            return await self._revise(name, purpose, files, existing, dependencies, known_limitations, task_id)
        self.keep_version(name, new_hash=hash_sources(files))
        for fname, text in files.items():
            _atomic_write(skill_dir / fname, text)
        await self.journal.record("skill.created", {"skill": name, "purpose": purpose[:160], "path": str(skill_dir)}, task_id=task_id)
        if self.reviewer is None:
            return await self.verify(name, purpose=purpose, dependencies=dependencies, known_limitations=known_limitations, created_task_id=task_id)
        result = await self._gate(skill_dir)
        if result["status"] == "VERIFIED":
            result = await self._reviewed(name, purpose, result, files, None)
        return await self._commit(name, result, purpose=purpose, dependencies=dependencies,
                                  known_limitations=known_limitations, created_task_id=task_id)

    async def _reviewed(self, name: str, purpose: str, result: dict, files: Dict[str, str],
                        live: Optional[Dict[str, str]]) -> dict:
        """A second brain reads a skill's code before it goes live (audit 2026-11-01, F14: a skill is SYRAX changing
        what it can do, and nothing but its own author's tests judged it). The brains that answered in this task are
        the authors and never review. No review, or a rejection, fails the gate at stage "review"; the human's
        opt-out at start (SYRAX_REVIEW=0) skips it, as for releases."""
        if self.reviewer is None:
            return result
        import difflib

        task_id = self.task_id_provider()
        authors = sorted({e["payload"].get("provider") for e in (self.journal.events(task_id) if task_id else [])
                          if e["type"] == "brain.answered"} - {None})
        if live is None:
            new_files = {f"backend/skills/{name}/{k}": v for k, v in files.items() if v}
            # live 2026-11-01: without "untracked", review.diff_for_review sent the reviewer an empty diff, and every new
            # skill was rejected as "the diff does not contain the skill" (string_reverse, compute_factorial)
            info = {"diff": "", "new_files": new_files, "untracked": sorted(new_files), "stat": f"new skill {name}"}
        else:
            diff = "".join(
                "".join(difflib.unified_diff((live.get(k) or "").splitlines(True), (files.get(k) or "").splitlines(True),
                                             f"a/backend/skills/{name}/{k}", f"b/backend/skills/{name}/{k}"))
                for k in sorted(set(files) | set(live)))
            info = {"diff": diff, "new_files": {}, "stat": f"revision of skill {name}"}
        verdict = await self.reviewer(info, f"skill {name}: {purpose}", authors)
        if verdict.get("skipped"):
            return result
        await self.journal.record("skill.review", {"skill": name, "authors": authors, **{k: verdict.get(k) for k in
                                  ("available", "approve", "problems", "reasons", "reviewer")}}, task_id=task_id)
        if verdict.get("available") is False or not verdict.get("approve"):
            why = "; ".join(verdict.get("reasons") or []) or ("no second brain could review it" if verdict.get("available") is False else "rejected")
            return {**result, "status": "FAILED", "stage": "review",
                    "evidence": f"its tests passed, but a second brain did not approve the code: {why}"}
        return result

    def candidate_dir(self, name: str) -> Path:
        return self.root / CANDIDATES_DIR / self.root.name / name

    async def _revise(self, name: str, purpose: str, files: Dict[str, str], live: dict, dependencies: Optional[List[str]],
                      known_limitations: Optional[List[str]], task_id: Optional[str]) -> dict:
        """A new revision of a VERIFIED skill: written and checked in candidate_dir, swapped in only when it passes the
        whole gate (safety, dependencies, tests, load and schema). A failed candidate stays in candidate_dir for
        inspection; the live skill stays registered and VERIFIED and the journal records skill.revision_failed."""
        skill_dir, cand = self.root / name, self.candidate_dir(name)
        new_hash = hash_sources(files)
        shutil.rmtree(cand, ignore_errors=True)
        cand.mkdir(parents=True, exist_ok=True)
        pkg_init = cand.parent / "__init__.py"
        if not pkg_init.is_file():
            _atomic_write(pkg_init, _CANDIDATE_PKG_INIT)
        for fname, text in files.items():
            _atomic_write(cand / fname, text)
        await self.journal.record("skill.created", {"skill": name, "purpose": purpose[:160], "path": str(skill_dir), "candidate": str(cand)},
                                  task_id=task_id)
        result = await self._gate(cand)
        dropped = sorted(skill_test_names((skill_dir / "test_skill.py")) - skill_test_names(cand / "test_skill.py"))
        if result["status"] == "VERIFIED" and dropped:
            # Audit 2026-11-01 (skills S2, live 10-30): a revision of organize_folder went from 5 tests to 3; the two
            # dropped were its file-safety tests. The live version's tests are the revision's contract.
            result = {**result, "status": "FAILED", "stage": "tests_dropped",
                      "evidence": "the revision drops tests the live version passes: " + ", ".join(dropped)
                                  + ". Keep every existing test (fix the code, or add tests); a revision may only add."}
        if result["status"] == "VERIFIED":
            try:
                problems = schema_problems(await asyncio.to_thread(load_skill, cand))
                if problems:
                    raise ValueError("a model could not call it: " + "; ".join(problems))
            except Exception as e:
                result = {**result, "status": "FAILED", "stage": "load", "evidence": f"tests passed but the skill failed to load: {e}"}
        if result["status"] == "VERIFIED":
            live_files = {k: (skill_dir / k).read_text(encoding="utf-8", errors="replace") for k in files if (skill_dir / k).is_file()}
            result = await self._reviewed(name, purpose, result, files, live_files)
        if result["status"] == "VERIFIED":
            self.keep_version(name, new_hash=new_hash)
            for fname, text in files.items():
                _atomic_write(skill_dir / fname, text)
            shutil.rmtree(cand, ignore_errors=True)
            return await self._commit(name, result, purpose=purpose, dependencies=dependencies,
                                      known_limitations=known_limitations, created_task_id=task_id)
        src = (cand / "skill.py").read_text(encoding="utf-8", errors="replace")
        result = {**result, "risk": permissions.highest(permissions.WRITE, permissions.level_of_source(src)[0])}
        moved = bool(live.get("content_hash")) and live.get("content_hash") != new_hash
        row = {
            **live, "status": "FAILED", "evidence": result, "tests_passed": result.get("passed", 0), "tests_failed": result.get("failed", 0),
            "version": int(live.get("version") or 0) + 1, "code_version": int(live.get("code_version") or 1) + (1 if moved else 0),
            "content_hash": new_hash, "revision_failed": True, "candidate": str(cand),
            "live": {k: live.get(k) for k in ("status", "version", "code_version", "content_hash")},
        }
        _atomic_write(cand / "skill.json", json.dumps(row, indent=2, default=str))
        await self.journal.record("skill.revision_failed", {
            "skill": name, "stage": result.get("stage"), "evidence": str(result.get("evidence") or "")[-1500:],
            "tests_passed": row["tests_passed"], "tests_failed": row["tests_failed"], "content_hash": new_hash, "candidate": str(cand),
            "live_version": live.get("version"), "live_code_version": live.get("code_version"), "live_content_hash": live.get("content_hash"),
        }, task_id=task_id)
        return row

    async def _gate(self, skill_dir: Path) -> dict:
        """Safety, then dependencies, then the tests: the evidence for one folder, never raises."""
        sources = [(skill_dir / f).read_text(encoding="utf-8", errors="replace") for f in ("skill.py", "test_skill.py") if (skill_dir / f).is_file()]
        unsafe = unsafe_reasons(*sources)
        if unsafe:  # never run it, not even its tests
            return {"status": "FAILED", "passed": 0, "failed": 0, "stage": "safety",
                    "evidence": "refused before running: the code " + "; ".join(unsafe)
                                + ". Skills must not harm the host; a human adds such capabilities by hand."}
        from syrax.verify import VENDORED_WHY, install_reasons

        installs = install_reasons(*sources) + [f"brings {v}" for v in vendored_files(skill_dir)]
        if installs:  # S10: its tests would install a package (or one rides along in its folder); never run them
            return {"status": "FAILED", "passed": 0, "failed": 0, "stage": "dependencies",
                    "evidence": "refused before running: the code " + "; ".join(installs) + f". {VENDORED_WHY}: SYRAX never "
                                "installs a package, not in a test either; use the standard library or what is installed, "
                                "or ask the owner to install it."}
        missing = missing_dependencies(skill_dir, own={self.root.name})
        if missing:  # its tests would only crash on the import; nothing is installed here
            return {"status": "FAILED", "passed": 0, "failed": 0, "stage": "dependencies", "missing": missing,
                    "evidence": dependency_refusal(missing)}
        return await asyncio.to_thread(run_skill_tests, skill_dir)

    async def verify(self, name: str, purpose: Optional[str] = None, dependencies: Optional[List[str]] = None,
                     known_limitations: Optional[List[str]] = None, created_task_id: Optional[str] = None,
                     review_changed: bool = False) -> dict:
        skill_dir = self.root / name
        if not (skill_dir / "skill.py").is_file():
            raise ValueError(f"no skill named {name!r}")
        self._keep_verified_before_retest(name)
        result = await self._gate(skill_dir)
        if review_changed and result["status"] == "VERIFIED":
            result = await self._review_disk_change(name, purpose, result)
        return await self._commit(name, result, purpose=purpose, dependencies=dependencies,
                                  known_limitations=known_limitations, created_task_id=created_task_id)

    async def _review_disk_change(self, name: str, purpose: Optional[str], result: dict) -> dict:
        """Audit 2026-12-15: skill_test verified whatever was on disk with the gate alone. A task that edited a
        verified skill's skill.py and test_skill.py with the editor and then called skill_test got its code imported
        into the server with no second brain having read it (the review of F14 ran only in skill_create). Code whose
        hash differs from the last verified one is reviewed here as a revision (against the verified copy when it
        is intact, else as new code)."""
        row = self.journal.skill(name) or {}
        skill_dir = self.root / name
        if self.reviewer is None or (row.get("content_hash") and content_hash(skill_dir) == row.get("content_hash")):
            return result

        def read(folder: Path) -> Dict[str, str]:
            return {f.name: f.read_text(encoding="utf-8", errors="replace") for f in sorted(folder.glob("*.py"))}

        saved = skill_dir / VERIFIED_COPY
        live = read(saved) if saved.is_dir() and row.get("content_hash") and content_hash(saved) == row.get("content_hash") else None
        return await self._reviewed(name, purpose or row.get("purpose") or name, result, read(skill_dir), live)

    def _keep_verified_before_retest(self, name: str) -> Optional[int]:
        """Audit 2026-11-01 (skills S9): skill_test on code edited on disk (by a human-mode python_execute or the
        editor) kept no version, so the verified code was lost and a failing test left nothing to roll back to. The
        copy saved at the last verification (VERIFIED_COPY) goes to .versions/<code_version> first, when the disk
        no longer matches the verified hash."""
        row = self.journal.skill(name) or {}
        skill_dir = self.root / name
        saved = skill_dir / VERIFIED_COPY
        want = row.get("content_hash")
        if row.get("status") not in ("VERIFIED", "NOT_TESTED") or not want or content_hash(skill_dir) == want:
            return None
        if not saved.is_dir() or content_hash(saved) != want:
            return None
        code_version = int(row.get("code_version") or 1)
        dst = self.versions_dir(name) / str(code_version)
        if dst.is_dir() and content_hash(dst) == want:
            return code_version  # already kept
        shutil.rmtree(dst, ignore_errors=True)
        shutil.copytree(saved, dst)
        for old in self.kept_versions(name)[:-KEPT_VERSIONS]:
            shutil.rmtree(self.versions_dir(name) / str(old), ignore_errors=True)
        try:
            self.journal.record_sync("skill.version_kept", {"skill": name, "code_version": code_version, "content_hash": want,
                                                             "reason": "its code changed on disk since it was verified"},
                                     task_id=self.task_id_provider() if callable(getattr(self, "task_id_provider", None)) else None)
        except Exception:
            pass
        return code_version

    def _save_verified_copy(self, name: str) -> None:
        """The verified sources, kept beside the skill so a later edit on disk can still be rolled back (S9)."""
        skill_dir = self.root / name
        saved = skill_dir / VERIFIED_COPY
        shutil.rmtree(saved, ignore_errors=True)
        saved.mkdir(parents=True, exist_ok=True)
        for f in sorted(skill_dir.glob("*.py")) + [skill_dir / "skill.json"]:
            if f.is_file():
                shutil.copyfile(f, saved / f.name)

    async def _commit(self, name: str, result: dict, purpose: Optional[str] = None, dependencies: Optional[List[str]] = None,
                      known_limitations: Optional[List[str]] = None, created_task_id: Optional[str] = None) -> dict:
        """Register (VERIFIED) or unregister the live skill folder and write its registry row and skill.json."""
        skill_dir = self.root / name
        existing = self.journal.skill(name)
        purpose = purpose or (existing or {}).get("purpose") or name
        status = result["status"]
        result = {**result, "risk": self.risk_of(name, None)}  # what the skill's source may do (permissions.py)
        if status == "VERIFIED":
            try:
                await asyncio.to_thread(self._register, name)
                result["risk"] = permissions.level_of_tool(name)  # with the class's own declaration, if any
            except NotOnThisPlatform as e:
                self.unavailable[name] = str(e)  # verified, and kept so; just not a tool on this system
                result = {**result, "available_here": False, "platform": str(e)}
            except Exception as e:
                status = "FAILED"
                result = {**result, "stage": "load", "evidence": f"tests passed but the skill failed to load: {e}"}
                self._unregister(name)
        else:
            self._unregister(name)
        row = await self.journal.run(
            self.journal.upsert_skill_sync, name, purpose, str(skill_dir), status,
            evidence=result, tests_passed=result.get("passed", 0), tests_failed=result.get("failed", 0),
            dependencies=dependencies or (existing or {}).get("dependencies") or [],
            known_limitations=known_limitations or (existing or {}).get("known_limitations") or [],
            created_task_id=created_task_id or (existing or {}).get("created_task_id"),
            content_hash=content_hash(skill_dir),  # code_version moves only when this does (journal.upsert_skill_sync)
            task_id=self.task_id_provider() if callable(getattr(self, "task_id_provider", None)) else None,
        )
        _atomic_write(skill_dir / "skill.json", json.dumps(row, indent=2, default=str))
        if row.get("status") == "VERIFIED":
            self._save_verified_copy(name)
        return row

    async def remove(self, name: str) -> dict:
        if self.journal.skill(name) is None:
            raise ValueError(f"no skill named {name!r}")
        self._unregister(name)
        return await self.journal.run(self.journal.set_skill_status_sync, name, "DISABLED", "removed by request", self.task_id_provider())

    def list(self) -> List[dict]:
        from syrax import skillevo

        return skillevo.annotate([{**r, "registered": r["name"] in self.loaded, "kept_versions": self.kept_versions(r["name"]),
                                   **({"not_here": self.unavailable[r["name"]]} if r["name"] in self.unavailable else {})}
                                  for r in self.journal.skills()], self.journal)


# ——— tools ———


def _code_tag(row: dict) -> str:
    """`code v2 3fa9c0d1`: the code version and the short content hash (empty for a row that has neither)."""
    cv, h = row.get("code_version"), row.get("content_hash")
    return f"code v{cv} {str(h)[:8]}" if cv and h else (f"code v{cv}" if cv else "")


def _report(row: dict) -> str:
    ev = row.get("evidence") or {}
    head = (f"skill `{row['name']}` v{row['version']}: {row['status']} ({row['tests_passed']} passed, {row['tests_failed']} failed"
            + (f"; {_code_tag(row)}" if _code_tag(row) else "") + ")")
    if row["status"] == "VERIFIED":
        return head + ". It is registered now; call it by name like any other tool."
    if row.get("revision_failed"):
        live = row.get("live") or {}
        was = f"v{live.get('version')}" + (f", {_code_tag(live)}" if _code_tag(live) else "")
        return (f"skill `{row['name']}` revision FAILED ({row['tests_passed']} passed, {row['tests_failed']} failed)"
                f"\nstage: {ev.get('stage')}\n{ev.get('evidence', '')}\n"
                f"The revision was not installed: the previous version ({was}) is still live, registered and VERIFIED. "
                "Fix the code or the tests and create it again with the same name.")
    return head + f"\nstage: {ev.get('stage')}\n{ev.get('evidence', '')}\nNot registered. Fix the code or the tests and create it again with the same name."


def _result(row: dict) -> ToolResult:
    """Audit 2026-12-15: a failed creation or revision came back as an ordinary output, so the journal recorded
    `tool.completed ok=true` for 26 of 28 skill_create calls that said "revision FAILED"; the fail streak, the replan
    and the tool's reliability never saw them, and a task repeated a failing revision six or seven times. A skill
    that is not VERIFIED is a failed call."""
    text = _report(row)
    return ToolResult(output=text) if row.get("status") == "VERIFIED" and not row.get("revision_failed") else ToolResult(error=text)


class SkillCreateTool(BaseTool):
    name: str = "skill_create"
    description: str = (
        "Build a new reusable tool for yourself. Provide Python code defining `class Skill(BaseTool)` "
        "(from app.tool.base import BaseTool, ToolResult) with `name` equal to the skill name, a "
        "`description`, JSON-schema `parameters`, and `async def execute(self, **kwargs) -> ToolResult`; "
        "every argument of execute() must be declared in `parameters` (properties, and `required` when it has no default) "
        "or the skill is not registered; "
        "optionally `risk: str` (READ_ONLY, WRITE, EXTERNAL_READ, SYSTEM, EXTERNAL_WRITE, DESTRUCTIVE) stating honestly what it may do, "
        "which can only raise the level its source already shows; "
        "plus pytest tests (test_code) that import it via "
        "`from skills.<name>.skill import Skill`. The skill is registered ONLY if the tests pass; "
        "otherwise you get the failure output. Import only the standard library or packages already installed: a skill "
        "that imports a package that is not installed is refused, and installing one is the owner's decision. "
        "Re-running with the same name replaces the skill only when the new version passes (the verified version "
        "it replaces is kept for the human's rollback); a revision that fails leaves the old version live.A new name whose purpose matches an existing skill (or shares its "
        "arguments and much of its purpose) is refused: extend that skill under its own name. A name the human disabled "
        "stays refused until they enable it."
    )
    parameters: dict = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "snake_case, 3-31 chars, e.g. csv_summarize"},
            "purpose": {"type": "string", "description": "One sentence: what it does and when to use it."},
            "code": {"type": "string", "description": "Contents of skill.py"},
            "test_code": {"type": "string", "description": "Contents of test_skill.py (pytest)"},
            "dependencies": {"type": "array", "items": {"type": "string"}, "description": "Python packages or binaries it needs"},
            "known_limitations": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["name", "purpose", "code", "test_code"],
    }
    factory: Optional[Any] = Field(default=None, exclude=True)

    async def execute(self, name: str, purpose: str, code: str, test_code: str,
                      dependencies: Optional[list] = None, known_limitations: Optional[list] = None) -> ToolResult:
        if self.factory is None:
            return ToolResult(error="skill factory unavailable")
        disabled = self.factory.disabled_reason(name)
        if disabled:
            return ToolResult(error=f"skill_create refused: {disabled}")
        try:
            row = await self.factory.create(name, purpose, code, test_code, dependencies, known_limitations)
        except (ValueError, JournalError) as e:
            return ToolResult(error=f"skill_create refused: {e}")
        return _result(row)


class SkillListTool(BaseTool):
    name: str = "skill_list"
    description: str = "List the skills you have built: status, tests, version, purpose, whether registered."
    parameters: dict = {"type": "object", "properties": {}}
    factory: Optional[Any] = Field(default=None, exclude=True)

    async def execute(self) -> ToolResult:
        if self.factory is None:
            return ToolResult(error="skill factory unavailable")
        rows = self.factory.list()
        if not rows:
            return ToolResult(output="No skills built yet.")
        return ToolResult(output="\n".join(
            f"- {r['name']} v{r['version']} {r['status']}{' (registered)' if r['registered'] else ''}{(' (not available here: ' + r['not_here'] + ')') if r.get('not_here') else ''}: {r['purpose']} "
            f"[{r['tests_passed']} passed/{r['tests_failed']} failed]" + (f" {_code_tag(r)}" if _code_tag(r) else "")
            + (f" ({len(r['kept_versions'])} kept)" if r.get("kept_versions") else "") for r in rows
        ))


class SkillTestTool(BaseTool):
    name: str = "skill_test"
    description: str = "Re-run a skill's tests and update its status; or remove a skill with action=remove."
    parameters: dict = {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "action": {"type": "string", "enum": ["test", "remove"], "description": "default test"},
        },
        "required": ["name"],
    }
    factory: Optional[Any] = Field(default=None, exclude=True)

    async def execute(self, name: str, action: str = "test") -> ToolResult:
        if self.factory is None:
            return ToolResult(error="skill factory unavailable")
        try:
            if action == "remove":
                row = await self.factory.remove(name)
                return ToolResult(output=f"skill `{name}` disabled and unregistered.")
            disabled = self.factory.disabled_reason(name)
            if disabled:
                return ToolResult(error=disabled)
            row = await self.factory.verify(name, review_changed=True)
        except (ValueError, JournalError) as e:
            return ToolResult(error=str(e))
        return _result(row)
