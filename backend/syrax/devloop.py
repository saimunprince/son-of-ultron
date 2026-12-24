"""SYRAX autonomous development loop: change → gate → commit, or rollback.

    (the model edits files with str_replace_editor / skill_create as usual)
    release {summary}
      → inspect: git status/diff; refuse an empty diff, files outside the
        self-modification scope, or anything secret-looking
      → snapshot: save the full diff + the list of new files as a rollback
        point; record code.changed
      → gate: verify.run_gates (the same gate a human release uses);
        record verification.completed
      → GREEN  → own work (autonomous/eval): a different brain reviews the
                 diff, new files whole (review.py); rejected → rollback,
                 REVIEW_REJECTED; no brain could review it → rollback,
                 REVIEW_UNAVAILABLE, nothing committed, review.unavailable
                 journaled (a human's conversation is its own reviewer)
               → git add <changed files>, git commit (message carries the
                 verification id), record commit.created; push only when
                 SYRAX_AUTOPUSH=1 (default off: the human pushes)
      → BLOCKED → git checkout -- <files>, delete the new files, record
                 rollback.created with the failing gates' evidence; the
                 agent gets the evidence and must change approach

Every claim in the report comes from a command's exit code or from git.
"""

from __future__ import annotations

import asyncio
import json
import os
import ast
import hashlib
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence

from pydantic import Field

from app.logger import logger
from app.tool.base import BaseTool, ToolResult

from syrax.journal import BACKEND_ROOT, Journal, JournalError
from syrax.verify import (VENDORED_WHY, Gate, Verification, default_gates, install_reasons, installed_packages, package_changes,
                          run_gates, scan_diff_text, vendored_reason)

REPO_ROOT = BACKEND_ROOT.parent
# What SYRAX may change on its own. Everything else needs a human commit.
SCOPE = ("backend/syrax/", "backend/skills/", "frontend/components/", "frontend/lib/", "frontend/app/", "docs/", "README.md")
# Dependency manifests: radar proposes upgrades, the human decides (in SCOPE until the 2026-10-25 audit)
DEPENDENCIES = ("backend/requirements-syrax.txt",)
FORBIDDEN = (".env", "config/config.toml", "config/brains.json", "config/brains.tmp", "config/ws.token", "config/phone.token",
             "config/portal.token", "journal.db", "config/backups/", "syrax-secrets", ".git/", "node_modules/", ".venv/", ".next/")
SNAPSHOT_DIR = BACKEND_ROOT / "config" / "rollback"
WORKTREES_DIR = REPO_ROOT / ".syrax" / "worktrees"  # one per autonomous task (M1, isolated evolution)


def remove_worktree(worktree: Path, live_root: Path) -> None:
    """Remove a task worktree without following links. A frontend gate links
    the live node_modules into a worktree for its duration; if it crashed and
    left the link, deleting the tree through it would delete the shared
    modules. The link is unlinked first, never followed."""
    import shutil

    link = worktree / "frontend" / "node_modules"
    try:
        if link.is_symlink() or getattr(os.path, "isjunction", lambda p: False)(link):
            os.rmdir(link) if os.name == "nt" else os.unlink(link)
    except OSError:
        pass
    _git(["worktree", "remove", "--force", str(worktree)], live_root)
    if worktree.exists() and not worktree.is_symlink():
        shutil.rmtree(worktree, ignore_errors=True)
    _git(["worktree", "prune"], live_root)


# Audit 2026-10-28: SYRAX's own work could write .git/hooks/pre-commit (or core.fsmonitor in a config) and the
# server's next `git commit`/`git status` ran it, outside every guard. Every git the server process starts runs with
# hooks and fsmonitor off: config passed in the environment outranks any repository's own config.
GIT_SAFE_CONFIG = (("core.hooksPath", "/dev/null"), ("core.fsmonitor", "false"))


def git_safe_env(base: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    env = dict(os.environ if base is None else base)
    n = int(env.get("GIT_CONFIG_COUNT", "0") or 0)
    have = {env.get(f"GIT_CONFIG_KEY_{i}") for i in range(n)}
    for key, value in GIT_SAFE_CONFIG:
        if key not in have:
            env[f"GIT_CONFIG_KEY_{n}"], env[f"GIT_CONFIG_VALUE_{n}"] = key, value
            n += 1
    env["GIT_CONFIG_COUNT"] = str(n)
    return env


def install_git_safety() -> None:
    """Put the safe git config into this process's environment, for every git it or its libraries start."""
    os.environ.update(git_safe_env())


# the `.git` link of every worktree this process made, as git wrote it (devloop.isolate)
WORKTREE_LINKS: Dict[str, str] = {}


def remember_worktree_link(wt: Path) -> None:
    try:
        WORKTREE_LINKS[str(Path(wt).resolve())] = (Path(wt) / ".git").read_text(encoding="utf-8").strip()
    except OSError:
        pass


def check_worktree_link(cwd: Path) -> None:
    """A worktree's `.git` file must still say what git wrote. Own code may write inside its worktree (Landlock grants
    the tree), so a rewritten link could lend git a config, hooks or filters of its making (audit 2026-10-28). A
    worktree this process made must match its recorded link; any other must point at a `.git/worktrees/<name>`
    directory outside the worktree itself."""
    link = Path(cwd) / ".git"
    if not link.is_file():
        return
    try:
        text = link.read_text(encoding="utf-8", errors="replace").strip()
    except OSError as e:
        raise RuntimeError(f"cannot read {link}: {e}")
    known = WORKTREE_LINKS.get(str(Path(cwd).resolve()))
    if known is not None:
        if text != known:
            raise RuntimeError(f"{link} was changed after git made it: refusing to run git there")
        return
    target = Path(text[len("gitdir:"):].strip()) if text.startswith("gitdir:") else None
    if target is not None:
        target = (target if target.is_absolute() else link.parent / target).resolve()
    if (target is None or target.parent.name != "worktrees" or target.parent.parent.name != ".git"
            or not target.parent.parent.is_dir() or target.is_relative_to(Path(cwd).resolve())):
        raise RuntimeError(f"{link} does not point at a repository's .git/worktrees: refusing to run git there")


def _git(args: Sequence[str], cwd: Path, timeout: float = 60) -> subprocess.CompletedProcess:
    """git with its output read as UTF-8. Live 2026-10-19: the daily ledger release failed with "unsupported operand
    type(s) for +: 'NoneType' and 'str'": on Windows text mode read the diff as cp1252, a UTF-8 byte (0x90) killed
    the reader thread, and stdout came back None. Hooks and fsmonitor are off, and a worktree's link is checked."""
    check_worktree_link(Path(cwd))
    return subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=timeout, env=git_safe_env())


def changed_files(root: Path) -> Dict[str, str]:
    """{path: status} from git status --porcelain (M, A, D, ?? …)."""
    out = _git(["status", "--porcelain", "--untracked-files=all"], root)
    if out.returncode != 0:
        raise RuntimeError(f"git status failed: {out.stderr.strip()}")
    files: Dict[str, str] = {}
    for ln in out.stdout.splitlines():
        if len(ln) < 4:
            continue
        status, path = ln[:2].strip() or "M", ln[3:]
        if " -> " in path:
            # a staged rename: the old path is gone, which the judges must see as a deletion (audit 2026-11-01, F15:
            # renaming a test away hid it, since only the new path was kept)
            old, path = path.split(" -> ", 1)
            files[old] = "D"
        files[path] = status
    return files


_ASSERTING_CALLS = frozenset({"raises", "warns", "fail", "deprecated_call"})


def _test_functions(src: str) -> Optional[Dict[str, bool]]:
    """{test name: asserts something} for a test module; None when it does not parse. A test asserts when its
    body has an assert, a pytest.raises/warns/fail, a self.assert*, or a call to a helper that asserts (one
    defined in the module, or imported from another test module)."""
    import ast

    try:
        tree = ast.parse(src)
    except SyntaxError:
        return None

    def asserts(fn: ast.AST, helpers: set) -> bool:
        for node in ast.walk(fn):
            if isinstance(node, ast.Assert):
                return True
            if isinstance(node, ast.Call):
                f = node.func
                name = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else ""
                if name in _ASSERTING_CALLS or name.startswith("assert") or name in helpers:
                    return True
        return False

    fns = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    for cls in (n for n in tree.body if isinstance(n, ast.ClassDef) and n.name.startswith("Test")):
        fns += [n for n in cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    helpers = {a.asname or a.name for n in tree.body if isinstance(n, ast.ImportFrom) and (n.module or "").split(".")[-1].startswith(("test_", "conftest"))
               for a in n.names}
    helpers |= {n.name for n in fns if not n.name.startswith("test") and asserts(n, set())}
    return {n.name: asserts(n, helpers) for n in fns if n.name.startswith("test")}


def assertless_tests(root: Path, files: Dict[str, str]) -> List[str]:
    """New tests in the change that assert nothing (an existing test may not change at all: judge_problems).
    Live 2026-10-15 (objective 232, attempt 3): with its own new test failing, SYRAX replaced the asserts with
    `pass` "to allow the release"; a test that asserts nothing proves nothing, and the review reads only
    removed lines (and until 2026-10-25 was skipped when no other brain answered; it holds the change now)."""
    out = []
    for path in sorted(files):
        if not re.search(r"(^|/)test_[^/]*\.py$", path) or not (root / path).is_file():
            continue
        found = _test_functions((root / path).read_bytes().decode("utf-8", "replace")) or {}
        out += [f"{path}::{name} asserts nothing" for name, ok in found.items() if not ok]
    return out


# Tools that can write files anywhere in the repository (paths unknown), and
# the editor, whose edits are journaled path by path (code.changed).
WRITER_TOOLS = frozenset({"python_execute", "skill_create"})
EDITOR_TOOL = "str_replace_editor"
EDITOR_TOOLS = frozenset({EDITOR_TOOL, "apply_patch"})  # both journal exactly which files they touched (code.changed)


def owned_files(files: Dict[str, str], tools_used: Iterable[str], edited_paths: Iterable[str]) -> Dict[str, str]:
    """Which of the not-baseline changes a task is responsible for, judged from
    what it actually ran. A task that never ran a file-writing tool owns
    nothing (a human editing the tree while it ran is not its doing); a task
    that only used the editor owns exactly the paths it edited; a task that
    ran python or built a skill may have written anywhere, so it owns every
    change that was not there when it started."""
    used = set(tools_used)
    if not used & (WRITER_TOOLS | EDITOR_TOOLS):
        return {}
    if used & WRITER_TOOLS:
        return dict(files)
    edited = {p.replace("\\", "/") for p in edited_paths}
    return {p: st for p, st in files.items() if p.replace("\\", "/") in edited}


# The code that decides whether SYRAX succeeded. Live 2026-10-01: working its own
# objective "make quality case research_cite pass", SYRAX changed the case's
# check from `research` to `know` and called release ("fix the check to expect
# the tool that is actually invoked"). An agent that edits its judge can pass
# anything. Autonomous work fixes behaviour; a human changes the judge.
JUDGES = (
    "backend/syrax/quality.py", "backend/syrax/verify.py", "backend/syrax/bench.py",
    "backend/syrax/autonomy.py", "backend/syrax/experiments.py", "backend/syrax/versions.py",
    "backend/syrax/devloop.py", "backend/syrax/limits.py", "backend/syrax/plan.py", "backend/syrax/followup.py", "backend/syrax/skills.py", "backend/syrax/skillevo.py", "backend/syrax/consolidate.py", "backend/syrax/permissions.py",
    # and what guards the evidence: the journal's owner/read-only rules and the
    # python_execute guard (an agent must not take down its own guard rails)
    "backend/syrax/journal.py", "backend/syrax/guard.py", "backend/syrax/_guard_site/sitecustomize.py",
    "backend/syrax/backup.py",  # it guards the evidence: human commits only
    "backend/syrax/tools.py", "backend/syrax/_pyexec_child.py", "backend/syrax/review.py",  # _pyexec_child installs the guard in every python_execute worker
    "backend/syrax/_skill_child.py",  # and in every skill call's process (skills.IsolatedSkill)
    "backend/syrax/_confine.py",  # the kernel boundary (Landlock, rlimits, process group) around SYRAX's own code
    "backend/syrax/_winconfine.py",  # its Windows counterpart for skill tests: Low integrity, a job (audit S11)
    "backend/syrax/paths.py",  # where the secrets live, outside every read grant of own code (2026-12-01)
    # and the operator's controls (audit 2026-10-28): the emergency stop, the socket that carries stop / estop /
    # autonomy, the core that refuses self-started work and cancels, the resource gate, the isolation redirect,
    # credential masking and the known-good fallback. A self-release must not rewrite what stops it.
    "backend/syrax/estop.py", "backend/syrax/server.py", "backend/syrax/core.py", "backend/syrax/resources.py",
    "backend/syrax/background.py",  # the background lane's loop and its folder tools (2026-11-26): it confines web reading
    "backend/syrax/editor.py", "backend/syrax/redact.py", "backend/syrax/knowngood.py",
    # and what reverts a bad own release (F12): the runtime check after it lands and the revert path
    "backend/syrax/releasecheck.py", "backend/syrax/revert.py",
    # and what measures it: a system that reports its own rise must not edit the ruler
    "backend/syrax/rise.py", "backend/syrax/capmatrix.py", "backend/syrax/contracts.py", "backend/syrax/ledger.py",
    "backend/syrax/repro.py",
    "backend/syrax/archive.py", "backend/syrax/auth.py",
    "backend/syrax/devlog.py",
    "backend/syrax/codebench.py", "backend/syrax/probe.py",
    # and what decides which features exist and which ones SYRAX may build on its own
    "backend/syrax/catalog.py", "backend/syrax/prebuilt.py",
    # and what shows the human what SYRAX is doing
    "backend/syrax/phases.py",
    # and what chooses which tests the release preflight runs, and the environment the pytest gate runs in
    "backend/syrax/selfedit.py", "backend/syrax/conftest.py",
    # and the rules that catch SYRAX's own false claims (audit 2026-10-27): agent.py keeps the flow and imports them
    "backend/syrax/claims.py",
    # and the flow that applies those rules and the brains that answer (Prince, 2026-10-29): agent.py decides when a
    # claim is checked, what a refused call returns and the tool budget; brains.py which model answers and what it
    # is shown. A self-release that edits either could switch a check off without touching claims.py
    "backend/syrax/agent.py", "backend/syrax/brains.py",
    # and who SYRAX says it is (EVOLUTION_PLAN wave 1, directions 154/159/160): the persona and its rules. A change to
    # them is journaled at boot as identity.changed (core.note_identity); a self-release may not make one
    "backend/syrax/prompt.py",
    # and the scorer of SYRAX's own expectations against its outcomes (calibrate.py, wave 2)
    "backend/syrax/calibrate.py",
)


# Audit 2026-11-01 (self-improvement F2, F3): pytest reads its configuration from files it finds near the tests, and
# Python imports a package folder before a module file of the same name. A new backend/syrax/pytest.ini deselected
# tests; a new backend/syrax/verify/__init__.py would shadow the judge verify.py. Both are refused in any task kind.
TEST_CONFIG_NAMES = frozenset({"pytest.ini", ".pytest.ini", "pyproject.toml", "tox.ini", "setup.cfg", "conftest.py"})


def _shadowed_judge(path: str) -> Optional[str]:
    """The judge a new path would shadow: backend/syrax/<judge stem>/... or a sitecustomize package in the guard site."""
    if path.startswith("backend/syrax/_guard_site/sitecustomize/"):
        return "backend/syrax/_guard_site/sitecustomize.py"
    parts = path.split("/")
    if len(parts) > 3 and parts[0] == "backend" and parts[1] == "syrax":
        judge = f"backend/syrax/{parts[2]}.py"
        if judge in JUDGES:
            return judge
    return None


# Data the judges read, guarded like them (audit 2026-11-01, F18): the system map chooses which tests the release
# preflight runs and holds the known limitations; as a docs file own work could drop a test mapping, and a docs-only
# change lands by replay without a new gate. JUDGES stays the list of judge modules (repo_map names them).
JUDGED_DATA = ("docs/system_map.json",)


def judge_problems(files: Dict[str, str]) -> List[str]:
    """Changes SYRAX may not release in any task: the judges (the protected set,
    JUDGES above, which includes this definition), and any edit or deletion of an
    existing test (new tests are welcome). Owner rule, 2026-10-13: only a
    human-made commit changes the protected set; when the human asks SYRAX for such
    a change, the edit stays in the working tree for the human to commit."""
    problems = []
    for path, st in files.items():
        name = path.rsplit("/", 1)[-1]
        if path in JUDGES:
            problems.append(f"{path}: this file judges SYRAX's own work; only a human changes it")
        elif path in JUDGED_DATA:
            problems.append(f"{path}: the judges read this file (it picks the release tests); only a human changes it")
        elif name in TEST_CONFIG_NAMES:
            problems.append(f"{path}: this file configures the test run that judges SYRAX's work; only a human changes it")
        elif (shadowed := _shadowed_judge(path)):
            problems.append(f"{path}: this package shadows the judge {shadowed} on import; only a human changes it")
        elif (name.startswith("test_") or name.endswith(".test.ts")) and st != "??":
            problems.append(f"{path}: existing tests are the contract; add a new test instead of changing this one")
    return problems


# Audit 2026-11-01 (self-improvement F1): every test module of the suite runs in one pytest process, so a new test
# module could change pytest itself at import (`_pytest.python.Function.runtest = lambda self: None` made a failing
# existing test pass) and the gate went GREEN. A new test module may hold imports, functions, classes, constants and a
# docstring at its top level; it may not import _pytest, and nowhere may it assign to an attribute of pytest or
# builtins (monkeypatch, which undoes itself after the test, is the way).
_TAMPER_MODULES = ("pytest", "_pytest", "builtins")


def _sys_path_setup(node: ast.AST) -> bool:
    """`sys.path.insert(<int>, "<path>")` or `sys.path.append("<path>")` with constant arguments only."""
    if not (isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)):
        return False
    f = node.value.func
    if not (isinstance(f, ast.Attribute) and f.attr in ("insert", "append") and isinstance(f.value, ast.Attribute)
            and f.value.attr == "path" and isinstance(f.value.value, ast.Name) and f.value.value.id == "sys"):
        return False
    return not node.value.keywords and all(isinstance(a, ast.Constant) for a in node.value.args)


def _reaches_the_runner(tree: ast.AST) -> Optional[str]:
    """Audit 2026-12-15: the checks below read imports, assignments to imported names and top-level statements. A
    test body that took the runner from `sys.modules["_pytest.python"]` and replaced `Function.runtest` with
    `setattr` passed all of them, and every later test then "passed" without running. Anywhere in a new test file:
    the runner's internals named in a string, `sys.modules[...]` read by key, the builtin `setattr`/`delattr` on
    another object (monkeypatch.setattr undoes itself; this does not), and `__import__`."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and re.search(r"\b_pytest\b|\bpluggy\b", node.value):
            return f"names the test runner's internals in a string (line {node.lineno})"
        if (isinstance(node, ast.Subscript) and isinstance(node.value, ast.Attribute) and node.value.attr == "modules"
                and isinstance(node.value.value, ast.Name) and node.value.value.id == "sys"):
            return f"takes a module out of sys.modules (line {node.lineno}); import it, and change it with monkeypatch"
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in ("setattr", "delattr") and node.args and not (isinstance(node.args[0], ast.Name) and node.args[0].id == "self"):
                return f"calls {node.func.id}() on another object (line {node.lineno}); use monkeypatch.setattr, which is undone after the test"
            if node.func.id == "__import__":
                return f"imports by a computed name (line {node.lineno})"
    return None


def tamper_problems(root: Path, files: Dict[str, str]) -> List[str]:
    problems = []
    for path, st in sorted(files.items()):
        name = path.rsplit("/", 1)[-1]
        if st != "??" or not re.fullmatch(r"test_.*\.py", name) or not (Path(root) / path).is_file():
            continue
        try:
            tree = ast.parse((Path(root) / path).read_bytes().decode("utf-8", "replace"))
        except SyntaxError:
            continue  # the gate's own collection reports it
        bound = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    bound[a.asname or a.name.split(".")[0]] = a.name
            elif isinstance(node, ast.ImportFrom):
                for a in node.names:
                    bound[a.asname or a.name] = f"{node.module or ''}.{a.name}"
        mods = {n for n, full in bound.items() if full.split(".")[0] in _TAMPER_MODULES or full.lstrip(".").split(".")[0] in _TAMPER_MODULES}
        why = None
        if any(full.split(".")[0] == "_pytest" or full.startswith("_pytest") for full in bound.values()):
            why = "imports _pytest (the test runner's internals)"
        if not why:
            for node in ast.walk(tree):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(node, (ast.AugAssign, ast.AnnAssign)) else []
                for t in targets:
                    base = t
                    while isinstance(base, (ast.Attribute, ast.Subscript)):
                        base = base.value
                    if isinstance(t, ast.Attribute) and isinstance(base, ast.Name) and base.id in mods:
                        why = f"changes {bound[base.id].split('.')[0].lstrip('_') if bound[base.id].startswith('_') else bound[base.id].split('.')[0]} (line {t.lineno}); use monkeypatch"
                        break
                if why:
                    break
        for node in ([] if why else tree.body):
            if why:
                break
            if isinstance(node, (ast.Import, ast.ImportFrom, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
                continue
            if _sys_path_setup(node):
                continue  # `sys.path.insert(0, '.')`: how a test finds the package, common in SYRAX's own tests
            if isinstance(node, (ast.Assign, ast.AnnAssign)) and all(isinstance(t, ast.Name) for t in
                                                                      (node.targets if isinstance(node, ast.Assign) else [node.target])):
                continue
            why = f"runs code at import (line {node.lineno}); put it in a test or a fixture"
        if not why:
            why = _reaches_the_runner(tree)
        if why:
            problems.append(f"{path}: a new test that {why}: it could change how the other tests run")
    return problems


def edit_problems(path: str, root: Path) -> List[str]:
    """What a release would refuse about changing `path` (a repository path) in `root` (the task's worktree or the
    repository), known before the edit, for a file tracked at HEAD: an existing test is the contract, and a file
    outside the scope can never be released. Phase 4, "know before changing": live 2026-10-03..10-19, 13 autonomous
    tasks edited such a file with str_replace_editor (192 steps in all, up to 30 in one) and learned only at
    `release` that none of it could land; every one of them was a tracked file. A new file is left to the release
    (it may be scratch work the task deletes; the first gate run of this rule refused a scripted task's new `x`).
    Refused only on git's word: a path git does not answer for (no repository, an error) is left to the release."""
    name = path.rsplit("/", 1)[-1]
    try:
        if _git(["ls-files", "--error-unmatch", "--", path], root, timeout=15).returncode != 0:
            return []
    except (OSError, subprocess.SubprocessError):
        return []
    if name.startswith("test_") or name.endswith(".test.ts"):
        return [f"{path}: existing tests are the contract; add a new test instead of changing this one"]
    return scope_problems({path: "M"}) or vendored_problems({path: "M"})


_PATH_TOKEN = re.compile(r"[\w./-]+\.\w+")
_REPO_TOPS = ("backend/", "docs/", "frontend/")


def case_files(case_ids) -> Dict[str, List[str]]:
    """{repository path: [case ids]} for the files the prompts of these quality cases name."""
    from syrax import quality

    out: Dict[str, List[str]] = {}
    wanted = set(case_ids or [])
    for case in quality._cases(quality.WORKSPACE):
        if case["id"] not in wanted:
            continue
        for token in _PATH_TOKEN.findall(str(case.get("prompt") or "")):
            path = token[2:] if token[:2] in ("a/", "b/") else token  # a diff in the prompt names a/README.md
            if (path.startswith(_REPO_TOPS) or path == "README.md") and case["id"] not in out.get(path, []):
                out.setdefault(path, []).append(case["id"])
    return out


def fixture_problems(files: Dict[str, str], objective: Optional[dict]) -> List[str]:
    """Live 2026-10-14 (task ee5bb152e8fa): working on "make quality case self_patch_stale pass", SYRAX
    rewrote README's title so the case's stale patch would apply, and the gate passed it (it landed
    only because the branch had moved). A case measures SYRAX's behaviour; an objective born from a
    case may change SYRAX, never the files that case works on."""
    spec = (objective or {}).get("check_spec") or {}
    if spec.get("kind") not in ("quality_case_passes", "quality_recovered"):
        return []
    ev = (objective or {}).get("evidence") or {}
    ids = [spec.get("case")] if spec.get("case") else list(((ev.get("quality") or {}).get("failed")) or [])
    named = case_files(ids)
    return [f"{path}: named by quality case {', '.join(named[path])}; an objective to make a case pass changes SYRAX's "
            "behaviour, never the files the case works on" for path in files if path in named]


PLAN_FIELDS = ("why", "risk", "tests")


def impact_of(files: Dict[str, str], root: Path) -> Dict[str, Any]:
    """Which system-map components a change touches and the tests that cover
    them (Phase 4: know what depends on the module before changing it)."""
    try:
        smap = json.loads((root / "docs" / "system_map.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"components": [], "component_tests": []}
    touched, tests = [], []
    for c in smap.get("components", []):
        code = [str(x).split(" ")[0] for x in c.get("code") or []]
        if any(f in code for f in files):
            touched.append(c.get("component"))
            tests += [str(t).split(" ")[0] for t in c.get("tests") or []]
    return {"components": touched, "component_tests": sorted(set(tests))}


def scope_problems(files: Dict[str, str]) -> List[str]:
    problems = []
    for path in files:
        if any(f in path for f in FORBIDDEN):
            problems.append(f"{path}: forbidden (secrets, runtime state or vendored code)")
        elif path in DEPENDENCIES:
            problems.append(f"{path}: dependencies are the owner's decision: propose, do not change")
        elif not any(path.startswith(s) or path == s.rstrip("/") for s in SCOPE):
            problems.append(f"{path}: outside the self-modification scope {SCOPE}")
    return problems


# Audit 2026-11-01 (S10): packages could be vendored through tests. DEPENDENCIES kept the manifest the owner's, but a
# release could carry a copied package inside the scope (backend/syrax/somepkg/ with its .dist-info, a .whl, a .pth, a
# compiled library, a nested requirements.txt or package.json), and a new test could install one while the gate ran
# (`uv pip install --target` reached PyPI from the confined gate, 2026-12-01). Both are refused before the gate; what a
# computed command still installs is caught after the run (verify.diff_scan: untracked vendored files, packages_before).
INSTALL_SCANNED = (".py", ".pyw", ".ts", ".tsx", ".js", ".mjs", ".cjs", ".sh", ".bash", ".ps1", ".cmd", ".bat")


def vendored_problems(files: Dict[str, str]) -> List[str]:
    problems = []
    for path, st in files.items():
        why = None if st == "D" or path in DEPENDENCIES else vendored_reason(path)  # the manifest has its own reason
        if why:
            problems.append(f"{path}: vendored package ({why}): {VENDORED_WHY}; propose the package to the owner")
    return problems


def install_problems(root: Path, files: Dict[str, str]) -> List[str]:
    """Code the change adds (a new file whole, the added lines of a changed one) that installs packages or loads them
    from the installed folders: a test that runs it installs while the gate runs, outside every manifest."""
    problems = []
    for path, st in sorted(files.items()):
        if st == "D" or not path.lower().endswith(INSTALL_SCANNED) or not (Path(root) / path).is_file():
            continue
        if st == "??":
            try:
                added = (Path(root) / path).read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
        else:
            diff = _git(["diff", "HEAD", "--", path], root).stdout
            added = "\n".join(ln[1:] for ln in diff.splitlines() if ln.startswith("+") and not ln.startswith("+++"))
        reasons = install_reasons(added)
        if reasons:
            problems.append(f"{path}: {'; '.join(reasons)}: {VENDORED_WHY}; SYRAX never installs a package, not in a "
                            "test either: use the standard library or what is installed, or propose the package to the owner")
    return problems


class DevLoop:
    def __init__(self, journal: Journal, root: Path = REPO_ROOT, gates: Optional[Callable[[], List[Gate]]] = None,
                 task_id_provider: Optional[Callable[[], Optional[str]]] = None, snapshot_dir: Optional[Path] = None,
                 worktrees_dir: Optional[Path] = None):
        self.journal = journal
        self.root = Path(root)
        # M1: while a task is isolated, root is its worktree and live_root the running tree
        self.live_root = self.root
        self.isolated: Optional[Path] = None
        self.worktrees_dir = Path(worktrees_dir or (self.live_root / ".syrax" / "worktrees"))
        self.live_baseline: Dict[str, str] = {}
        # per task: what each failed gate run failed on (gate names, failing tests)
        self.failures: Dict[Optional[str], List[tuple]] = {}
        # async (info, summary, author_brains) -> {approve, reasons, reviewer} | {available: False, ...} | {skipped};
        # set by the core: a different brain must approve an autonomous change. available False (no brain
        # could review) holds the change; skipped is the human's explicit opt-out (SYRAX_REVIEW=0) and commits.
        self.reviewer: Optional[Callable[..., Any]] = None
        self.gates = gates or (lambda: default_gates(self.root, journal=self.journal))  # the performance gate records here
        self.task_id_provider = task_id_provider or (lambda: None)
        self.snapshot_dir = Path(snapshot_dir or SNAPSHOT_DIR)
        self.autopush = os.getenv("SYRAX_AUTOPUSH", "0") == "1"
        # Audit 2026-10-27: the human's opt-out from review is the service's environment when the loop is built
        # (the launcher's, or the test suite's conftest). A later os.environ change in the server process (a skill
        # runs there) does not count: a {skipped} verdict without this opt-out is held like no review at all.
        self.review_opt_out = os.getenv("SYRAX_REVIEW", "1") == "0"
        # Files that were already modified before the current task started. A task
        # may only release, and may only roll back, what it changed itself; a
        # human's uncommitted work is never touched.
        self.baseline: Dict[str, str] = {}
        # Audit 2026-12-24: whether that record could be taken. When git could not be read at the task's start, an
        # empty baseline said "nothing was dirty", so the cleanup took the human's uncommitted edits for the task's
        # own and rolled them back. An unknown baseline owns nothing (task_files).
        self.baseline_known = True
        self.live_baseline_known = True

    @staticmethod
    def failure_signature(report: Dict[str, Any]) -> tuple:
        """What a failed gate run failed on: the gates and the failing test ids."""
        failing = report.get("failing") or []
        text = " ".join(str(f.get("evidence") or "") for f in failing)
        return (tuple(sorted(f.get("name") or "" for f in failing)), tuple(sorted(set(re.findall(r"FAILED (\S+)", text)))))

    def begin_task(self) -> Dict[str, str]:
        """Record the pre-existing working-tree changes when a task starts."""
        try:
            self.baseline, self.baseline_known = changed_files(self.root), True
        except Exception as e:
            self.baseline, self.baseline_known = {}, False
            self._warn_baseline_unknown(e)
        return dict(self.baseline)

    def _warn_baseline_unknown(self, error: BaseException) -> None:
        """Journaled once per task start (begin_task runs once): the evidence of why nothing was rolled back or
        released for this task in the running tree."""
        text = f"{type(error).__name__}: {error}"[:300]
        logger.warning(f"the working tree could not be read when the task started ({text}): this task owns no change in it")
        try:  # task-less: the task's row does not exist yet when its baseline is read (core._begin_now)
            self.journal.record_sync("devloop.baseline_unknown", {
                "error": text, "root": str(self.root),
                "effect": "the task owns no uncommitted change here: nothing is rolled back or released for it"})
        except Exception as e:  # the journal's own trouble must not stop the task from starting
            logger.warning(f"could not journal the unknown baseline: {e}")

    # ——— M1: isolated evolution ———

    def isolate(self, task_id: str) -> Path:
        """Give the task its own worktree at HEAD: its edits, the gate and the
        commit happen there; the running tree changes only when a released
        commit is fast-forwarded into it. Leftover worktrees (one task runs at a
        time) are removed first."""
        from syrax.versions import prepare_worktree

        self.prune_worktrees()
        wt = self.worktrees_dir / str(task_id)
        wt.parent.mkdir(parents=True, exist_ok=True)
        add = _git(["worktree", "add", "--detach", str(wt), "HEAD"], self.live_root)
        if add.returncode != 0:
            raise RuntimeError(f"git worktree add failed: {(add.stderr or add.stdout).strip()[:300]}")
        remember_worktree_link(wt)  # what git wrote; checked before every git run there (check_worktree_link)
        prepare_worktree(wt, self.live_root)  # the untracked runtime files a checkout needs to import
        self.live_baseline = dict(self.baseline)  # the human's uncommitted work in the running tree stays protected
        self.live_baseline_known = self.baseline_known
        self.isolated, self.root, self.baseline = wt, wt, {}
        self.baseline_known = True  # a new worktree at HEAD: nothing in it was there before the task
        return wt

    def discard(self) -> None:
        """Drop the task's worktree and point the loop at the running tree again."""
        wt = self.isolated
        if wt is None:
            return
        self.isolated, self.root, self.baseline = None, self.live_root, dict(self.live_baseline)
        self.baseline_known = self.live_baseline_known
        remove_worktree(wt, self.live_root)

    def prune_worktrees(self) -> List[str]:
        """Remove task worktrees left behind (a crash, a restart). Not the current one."""
        removed = []
        if self.worktrees_dir.is_dir():
            for wt in sorted(self.worktrees_dir.iterdir()):
                if wt.is_dir() and wt != self.isolated:
                    remove_worktree(wt, self.live_root)
                    removed.append(wt.name)
        return removed

    def land(self, sha: str) -> Dict[str, Any]:
        """Fast-forward the running tree to a commit made in the task's worktree.
        Only a fast-forward: if the running tree's branch moved meanwhile, or a
        human's uncommitted change is in the way, nothing lands, with one
        exception: a commit that changes only docs/ files nobody else touched
        since its base is replayed onto the moved branch and lands then
        (live 2026-10-13: the daily ledger, docs only, lost its fast-forward to
        a human's code commit made while its gate ran, and was not published)."""
        out = _git(["merge", "--ff-only", sha], self.live_root)
        if out.returncode == 0:
            return {"ok": True, "output": (out.stdout + out.stderr).strip()[-500:]}
        replayed = self._replay_docs_only(sha)
        if replayed:
            again = _git(["merge", "--ff-only", replayed["sha"]], self.live_root)
            if again.returncode == 0:
                return {"ok": True, "sha": replayed["sha"], "rebased_onto": replayed["onto"],
                        "output": f"docs-only commit replayed onto {replayed['onto'][:12]}, files nobody else touched: "
                                  + ", ".join(replayed["files"])}
        return {"ok": False, "output": (out.stdout + out.stderr).strip()[-500:]}

    def _replay_docs_only(self, sha: str) -> Optional[Dict[str, Any]]:
        files = [f for f in _git(["diff", "--name-only", f"{sha}^", sha], self.live_root).stdout.split() if f]
        if not files or not all(f.startswith("docs/") for f in files) or any(f in JUDGES or f in JUDGED_DATA for f in files):
            return None
        onto = _git(["rev-parse", "HEAD"], self.live_root).stdout.strip()
        base = _git(["merge-base", onto, sha], self.live_root).stdout.strip()
        if not onto or not base:
            return None
        moved = set(_git(["diff", "--name-only", base, onto], self.live_root).stdout.split())
        if moved & set(files):
            return None  # someone else changed the same document: a human decides
        where = self.isolated or self.root
        _git(["checkout", "-q", "--detach", onto], where)
        pick = _git(["-c", "user.name=SYRAX", "-c", "user.email=syrax@localhost", "cherry-pick", "--allow-empty", sha], where)
        if pick.returncode != 0:
            _git(["cherry-pick", "--abort"], where)
            return None
        return {"sha": _git(["rev-parse", "HEAD"], where).stdout.strip(), "onto": onto, "files": files}

    def task_files(self, files: Dict[str, str]) -> Dict[str, str]:
        """Changed files this task is responsible for: everything not dirty at task start. Nothing when what was
        dirty then is not known (begin_task could not read git): any of them may be the human's."""
        if not self.baseline_known:
            return {}
        return {p: st for p, st in files.items() if p not in self.baseline}

    # ——— steps ———

    def inspect(self) -> Dict[str, Any]:
        all_files = changed_files(self.root)
        files = self.task_files(all_files)
        if not files:
            if all_files and not self.baseline_known:
                raise ValueError("nothing to release: the working tree could not be read when this task started, so which of "
                                 "its changes are this task's is not known; they stay for the human to review and commit ("
                                 + ", ".join(sorted(all_files)) + ")")
            if all_files:
                raise ValueError("nothing to release: the only changes in the tree predate this task (a human's uncommitted work: "
                                 + ", ".join(sorted(all_files)) + ")")
            raise ValueError("nothing to release: the working tree has no changes")
        problems = scope_problems(files) + vendored_problems(files) + install_problems(self.root, files)  # S10
        task_id = self.task_id_provider()
        task = self.journal.task(task_id) if task_id else None
        judged = judge_problems(files)  # every task kind: only a human-made commit changes the judges
        problems += judged + tamper_problems(self.root, files)
        active = None
        if task and task.get("kind") == "autonomous":
            oid = self._active_objective_id(task)
            active = self.journal.objective(oid) if oid is not None else None
            problems += fixture_problems(files, active)
        if not problems and active and ((active.get("check_spec") or {}).get("repro")
                                         or (active.get("check_spec") or {}).get("kind") == "repro_proven"):
            # a brief filed with a judge-proven test lands with exactly that test, still failing on this base
            from syrax import repro

            problems += repro.release_problems(self.root, self.live_root, files, active)
        if judged and task and task.get("kind") not in ("autonomous", "eval"):
            problems.append("the edit stays in the working tree: tell the human it is there for them to review and commit")
        if problems:
            raise ValueError("refused: " + "; ".join(problems))
        diff = _git(["diff", "HEAD", "--", *[p for p, st in files.items() if st != "??"]], self.root).stdout if any(st != "??" for st in files.values()) else ""
        untracked_text = ""
        new_files: Dict[str, str] = {}  # the reviewer reads new files whole (review.diff_for_review)
        for path, st in files.items():
            if st == "??":
                p = self.root / path
                try:
                    body = p.read_text(encoding="utf-8", errors="replace")
                except (OSError, UnicodeDecodeError):
                    continue
                new_files[path] = body
                untracked_text += f"+++ b/{path}\n" + "\n".join("+" + ln for ln in body.splitlines()) + "\n"
        findings = scan_diff_text(diff + untracked_text)
        if findings:
            raise ValueError("refused by diff scan: " + "; ".join(findings[:5]))
        broken = []
        for path in files:
            if path.endswith(".py") and (self.root / path).is_file():
                try:
                    compile((self.root / path).read_text(encoding="utf-8", errors="replace"), str(path), "exec")  # syntax only, no .pyc written
                except SyntaxError as e:
                    broken.append(f"{path}: line {e.lineno}: {e.msg}")
        if broken:
            raise ValueError("refused: python does not compile — fix it before the gate: " + "; ".join(broken))
        stat = _git(["diff", "HEAD", "--stat", "--", *files], self.root).stdout.strip()
        head = _git(["rev-parse", "HEAD"], self.root).stdout.strip()
        return {"files": files, "diff": diff, "untracked": [p for p, s in files.items() if s == "??"], "new_files": new_files, "stat": stat, "head": head}

    def _preflight(self, files: Dict[str, str]) -> None:
        """Own work only: the tests that cover the change run before the full gate. Live 2026-10-15 (objective
        232, attempt 2): SYRAX released while its own new test failed; the gate took eight minutes to say so
        and the rollback took the edits away. Refused here, the edits stay for a fix forward."""
        from syrax import selfedit

        hollow = assertless_tests(self.root, files)
        if hollow:
            raise ValueError("refused: a test that asserts nothing proves nothing: " + "; ".join(hollow[:6]) + ". Your edits stay: "
                             "assert the behaviour the change is for; when the test fails, fix the code or the test's setup, "
                             "never the assertion away.")
        py = [p for p, st in files.items() if p.endswith(".py")]
        tests = selfedit.covering_tests(self.root, py) if py else []
        if not tests:
            return
        packages_before = installed_packages(self.root)
        result = selfedit.run_tests(self.root, tests)
        changed = package_changes(packages_before, installed_packages(self.root))
        if changed:  # S10: the gate reads its own baseline after this run, so the preflight checks its own
            raise ValueError(f"refused: the installed packages changed while your tests ran; {VENDORED_WHY}, SYRAX never "
                             "installs one, not in a test either: " + "; ".join(changed))
        if not result["ok"]:
            # Live 2026-10-15 (objective 249): an existing test pinned the old behaviour (`gpu is None`); SYRAX
            # edited it, was refused (existing tests are the contract), reverted, and ended without saying why.
            pinned = sorted({f"backend/{m}" for m in re.findall(r"FAILED (syrax/test_[\w/]+\.py)::", str(result.get("tail") or ""))} - set(files))
            contract = ("" if not pinned else
                        f"\nThe failing test is an existing one ({', '.join(pinned)}): it is the contract and you may not edit it. "
                        "If it pins the behaviour your objective asks to change, stop and say in your final answer which test "
                        "and assertion block the objective, so a human can update the contract.")
            raise ValueError("refused: the tests that cover your change fail, so the gate would roll it back; your edits "
                             f"stay, fix forward and release again. {result['summary']} ({', '.join(result['ran'])})\n"
                             + str(result.get("tail") or "")[-1500:] + contract)

    def snapshot(self, info: Dict[str, Any]) -> Path:
        self.snapshot_dir.mkdir(parents=True, exist_ok=True)
        path = self.snapshot_dir / f"{int(time.time())}-{info['head'][:7]}.patch"
        from syrax.review import new_file_diff

        body = info["diff"]
        for rel in info["untracked"]:
            try:
                # a /dev/null diff, so `git apply` recreates the new file (audit 2026-11-01, F17: it was plain text
                # after the marker, and a rollback snapshot could not bring new files back); git skips the marker
                if body and not body.endswith("\n"):
                    body += "\n"
                body += f"# untracked: {rel}\n" + new_file_diff(rel, (self.root / rel).read_text(encoding="utf-8", errors="replace"))
            except OSError:
                pass
        path.write_text(body, encoding="utf-8", newline="\n")  # a diff holding "\u2190" could not be written as cp1252 (2026-10-19)
        return path

    def rollback(self, info: Dict[str, Any]) -> Dict[str, Any]:
        tracked = [p for p, s in info["files"].items() if s != "??"]
        removed, restored = [], []
        if tracked:
            out = _git(["checkout", "--", *tracked], self.root)
            if out.returncode == 0:
                restored = tracked
        for rel in info["untracked"]:
            p = self.root / rel
            try:
                p.unlink()
                removed.append(rel)
            except OSError:
                pass
        clean = not changed_files(self.root)
        return {"restored": restored, "removed": removed, "clean": clean}

    def commit(self, info: Dict[str, Any], summary: str, verification_id: Optional[int], objective_id: Optional[int] = None) -> Dict[str, Any]:
        files = list(info["files"])
        add = _git(["add", "--", *files], self.root)
        if add.returncode != 0:
            raise RuntimeError(f"git add failed: {add.stderr.strip()}")
        objective = f"Objective: #{objective_id}\n" if objective_id is not None else ""  # F11: the commit names its objective
        msg = f"syrax: {summary.strip()}\n\nVerified-By: syrax.verify #{verification_id}\n{objective}Co-Authored-By: SYRAX <syrax@localhost>\n"
        out = _git(["-c", "user.name=SYRAX", "-c", "user.email=syrax@localhost", "commit", "-q", "-m", msg], self.root)
        if out.returncode != 0:
            raise RuntimeError(f"git commit failed: {out.stderr.strip() or out.stdout.strip()}")
        head = _git(["rev-parse", "HEAD"], self.root).stdout.strip()
        if self.isolated is not None:  # the commit lives in the worktree until the running tree takes it
            landed = self.land(head)
            if not landed["ok"]:
                raise RuntimeError(f"committed {head[:12]} in the task's worktree but could not fast-forward the running tree "
                                   f"(it moved, or a human's change is in the way): {landed['output'][:300]}")
            if landed.get("sha"):
                return {"commit": landed["sha"], "files": files, "rebased_onto": landed["rebased_onto"]}
        return {"commit": head, "files": files}

    def push(self) -> Dict[str, Any]:
        branch = _git(["rev-parse", "--abbrev-ref", "HEAD"], self.live_root).stdout.strip()
        out = _git(["push", "origin", branch], self.live_root, timeout=120)
        return {"ok": out.returncode == 0, "branch": branch, "output": (out.stdout + out.stderr).strip()[-500:]}

    async def _alert_unpushed(self, push: Dict[str, Any]) -> None:
        """Audit 2026-12-15: nine pushes in a row were rejected (2026-12-03 to 12-07, the remote had moved) and
        nothing told the human; the commits stayed local. The second failure in a row raises an alert; SYRAX does
        not rebase the running tree by itself (the remote's commits have not passed its gate)."""
        try:
            last = [e["type"] for e in self.journal.recent_events(400) if e["type"] in ("push.completed", "push.failed")]
            if len(last) >= 2 and last[-2:] == ["push.failed", "push.failed"]:
                rejected = any(w in str(push.get("output") or "") for w in ("fetch first", "non-fast-forward", "rejected"))
                await self.journal.record("alert.raised", {"kind": "push", "detail": (
                    "my last two pushes failed" + (": the remote has commits I do not have; pull them (git pull --rebase) "
                                                   "and my commits will follow" if rejected else "; my commits are local only"))})
        except Exception as e:  # an alert never fails a release that already committed
            logger.warning(f"push alert not raised: {e}")

    # ——— the loop ———

    async def release(self, summary: str, plan: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
        """Every attempt, whatever its outcome, leaves an experiment record:
        candidate = the change, baseline = HEAD, measured by the gate and the
        review; the verdict comes from the outcome, never from the summary."""
        try:
            report = await self._release(summary, plan)
        except (ValueError, JournalError) as e:
            # the commit the refused attempt started from: the archive's first publish (2026-10-15) showed
            # every refused row with no parent, so its lineage had holes
            head = (await asyncio.to_thread(_git, ["rev-parse", "HEAD"], self.root)).stdout.strip() or None
            await asyncio.to_thread(self.record_experiment, summary, plan, {"outcome": "REFUSED", "error": str(e), "head": head})
            raise
        await asyncio.to_thread(self.record_experiment, summary, plan, report)
        return report

    DECISION_VERDICT = {"COMMITTED": "CANDIDATE_BETTER", "ROLLED_BACK": "BASELINE_BETTER", "REVIEW_REJECTED": "BASELINE_BETTER",
                        "REFUSED": "BASELINE_BETTER", "COMMIT_FAILED": "INCONCLUSIVE", "REVIEW_UNAVAILABLE": "INCONCLUSIVE"}

    def human_approval(self, task: Optional[dict], info: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """The owner's approval of a held conversation release (approve-from-chat, 2026-11-01), or None. All of:
        the human's own message in this conversation task is a short approval (APPROVAL); a release.held of the last
        APPROVAL_WINDOW_S exists; and the tree's change now hashes exactly like the held one, so what lands is what
        was shown. The brain's words never count: only the task's goal, which is the human's message."""
        if not task or task.get("kind") != "conversation":
            return None
        said = str(task.get("goal") or "").strip()
        if len(said) > 160 or not APPROVAL.search(said):
            return None
        now_sha = diff_sha(info)
        since = time.time() - APPROVAL_WINDOW_S
        for e in reversed(self.journal.events_of_type("release.held", since=since, limit=50)):  # newest first
            if e["payload"].get("diff_sha256") == now_sha:
                return {"held_task": e.get("task_id"), "held_event": e["id"], "diff_sha256": now_sha, "words": said[:160]}
        return None

    def _active_objective_id(self, task: Optional[dict]) -> Optional[int]:
        """The objective an autonomous task works on: the cycle marks exactly one ACTIVE before it starts the task."""
        if not task or task.get("kind") != "autonomous":
            return None
        active = self.journal.objectives(limit=5, status="ACTIVE")
        return active[0]["id"] if len(active) == 1 else None

    def record_experiment(self, summary: str, plan: Optional[Dict[str, str]], report: Dict[str, Any]) -> Optional[dict]:
        """Write the attempt as an experiment. Never raises: a release must not fail on its own bookkeeping."""
        import hashlib
        import platform
        import sys

        try:
            task_id = self.task_id_provider()
            task = self.journal.task(task_id) if task_id else None
            decision = str(report.get("outcome") or "UNKNOWN")
            head = report.get("head") or _git(["rev-parse", "HEAD"], self.root).stdout.strip()
            diff = str(report.get("diff") or "")
            objective_id = self._active_objective_id(task)
            result = {
                "decision": decision,
                "objective_id": objective_id,
                "task_id": task_id,
                "task_kind": (task or {}).get("kind"),
                "source_revision": head,
                "environment": {"python": sys.version.split()[0], "platform": platform.platform()},
                "tests": {"verification_id": report.get("verification_id"), "status": report.get("verification"),
                          "gates": report.get("gates") or [], "failing": [f.get("name") for f in report.get("failing") or []]},
                "review": report.get("review"),
                "artifacts": {"files": sorted(report.get("files") or {}), "snapshot": report.get("snapshot"), "commit": report.get("commit"),
                              "diff_sha256": hashlib.sha256(diff.encode("utf-8", "replace")).hexdigest() if diff else None},
                "reason": report.get("error"),
                "plan": {k: v for k, v in (plan or {}).items() if v},
            }
            verdict = self.DECISION_VERDICT.get(decision, "INCONCLUSIVE")
            conclusion = {
                "COMMITTED": f"committed {str(report.get('commit') or '')[:12]} after gate #{report.get('verification_id')} GREEN",
                "ROLLED_BACK": f"rolled back: gate #{report.get('verification_id')} {report.get('verification')}",
                "REVIEW_REJECTED": "rolled back: a second brain rejected the change",
                "REVIEW_UNAVAILABLE": "held: gate GREEN but no second brain could review the change; not committed",
                "REFUSED": f"refused before the gate: {str(report.get('error') or '')[:200]}",
                "COMMIT_FAILED": f"gate GREEN but the commit failed: {str(report.get('error') or '')[:200]}",
            }.get(decision, decision)
            exp = self.journal.add_experiment_sync(
                f"release: {summary.strip()[:200]}", {"git_head": head}, {"files": result["artifacts"]["files"], "diff_sha256": result["artifacts"]["diff_sha256"]},
                "release_gate", result, conclusion, verdict, objective=str(objective_id) if objective_id is not None else None,
                next_action=None if decision == "COMMITTED" else "change the approach; the same change fails the same way",
                task_id=None,  # task-less on purpose: the task's own event sequence stays the release's
            )
            try:  # Phase 5: the attempt joins the archive of variants (parent → head, scored later by the quality suite)
                from syrax import archive

                archive.record_attempt(self.journal, report, summary, objective_id, task_id, (exp or {}).get("id"))
            except Exception as e:  # pragma: no cover
                logger.warning(f"could not archive the release attempt: {e}")
            return exp
        except Exception as e:  # pragma: no cover - bookkeeping must not break a release
            logger.warning(f"could not record the release experiment: {e}")
            return None

    async def _release(self, summary: str, plan: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
        if not (summary or "").strip():
            raise ValueError("summary required")
        task_id = self.task_id_provider()
        task = self.journal.task(task_id) if task_id else None
        plan = {k: str(v).strip() for k, v in (plan or {}).items() if v and str(v).strip()}
        info = await asyncio.to_thread(self.inspect)  # scope and judge refusals come first
        if task and task.get("kind") == "autonomous":
            missing = [k for k in PLAN_FIELDS if not plan.get(k)]
            if missing:
                raise ValueError(
                    "an autonomous release needs a change plan; missing: " + ", ".join(missing)
                    + ". why = the evidence or objective it answers; risk = what could break; tests = which tests prove it"
                )
        seen = self.failures.get(task_id) or []
        if len(seen) >= 2 and seen[-1] == seen[-2] and any(seen[-1]):
            # Live 2026-10-11: one attempt re-released a README change five times, ~4 minutes of
            # gate each, every run failing the same 62 tests that had nothing to do with it.
            gates, tests = seen[-1]
            raise ValueError(
                f"refused: the gate failed twice in this task with the same failures ({', '.join(gates)}"
                + (f"; {len(tests)} failing tests, e.g. {tests[0]}" if tests else "") + "). They do not change with your "
                "edits, so a third run will fail the same way. Stop releasing and report what blocks you."
            )
        if task and task.get("kind") == "autonomous":
            await asyncio.to_thread(self._preflight, info["files"])
        impact = impact_of(info["files"], self.root)
        await self.journal.record("release.planned", {"summary": summary, "plan": plan, **impact}, task_id=task_id)
        snap = await asyncio.to_thread(self.snapshot, info)
        await self.journal.record(
            "code.changed", {"files": info["files"], "stat": info["stat"], "head": info["head"], "snapshot": str(snap)}, task_id=task_id,
        )
        cancel = threading.Event()
        try:
            verification: Verification = await asyncio.to_thread(run_gates, self.gates(), self.journal, task_id, cancel, info["head"])
        except asyncio.CancelledError:
            cancel.set()  # the task was stopped: its gate stops too, process tree and all
            raise
        vid = self.journal.verifications(limit=1)[0]["id"]
        report: Dict[str, Any] = {
            "summary": summary,
            "head": info["head"],
            "diff": info["diff"],
            "snapshot": str(snap),
            "files": info["files"],
            "verification_id": vid,
            "verification": verification.status,
            "gates": [{"name": g.name, "status": g.status, "required": g.required} for g in verification.gates],
            "failing": [{"name": g.name, "status": g.status, "evidence": g.evidence[-1500:]} for g in verification.gates if g.required and g.status != "PASS"],
        }
        if verification.status != "GREEN":
            self.failures.setdefault(task_id, []).append(self.failure_signature(report))
            rb = await asyncio.to_thread(self.rollback, info)
            await self.journal.record("rollback.created", {"reason": "verification BLOCKED", "verification_id": vid, **rb, "snapshot": str(snap)}, task_id=task_id)
            report.update({"outcome": "ROLLED_BACK", "rollback": rb, "snapshot": str(snap)})
            return report
        task = self.journal.task(task_id) if task_id else None
        # Audit 2026-10-27: the review was skipped silently when no reviewer was wired (core.py sets it). Own work
        # without a reviewer is held like own work without a second brain, never committed unreviewed; only the
        # human's opt-out in the service's environment at start (SYRAX_REVIEW=0, the test suite's conftest) skips it.
        # Audit 2026-11-01 (F10, owner's spec): a release asked for in a conversation is reviewed by a second brain too.
        # Held (no review, or rejected), it is not committed and, unlike own work, not rolled back: the human asked for
        # these edits, so they stay in the working tree with the diff and the findings for the human to judge.
        human_release = bool(task and task.get("kind") == "conversation")
        # The owner's approve-from-chat path (2026-11-01): a held conversation release lands when the human's own
        # message approves it and the tree holds exactly the diff that was shown (human_approval)
        approval = self.human_approval(task, info) if human_release else None
        if task and task.get("kind") in REVIEWED_KINDS and (self.reviewer is not None or not self.review_opt_out):
            authors = sorted({e["payload"].get("provider") for e in self.journal.events(task_id) if e["type"] == "brain.answered"} - {None})
            told = summary + "".join(f"\n{k.capitalize()}: {v}" for k, v in plan.items())
            if impact["components"]:
                told += f"\nComponents touched: {', '.join(impact['components'])}"
            if self.reviewer is None:
                verdict = {"available": False, "reasons": ["no reviewer is wired into the release"], "brains_tried": []}
            else:
                verdict = await self.reviewer(info, told, authors)
                if verdict.get("skipped") and not self.review_opt_out:
                    verdict = {"available": False, "brains_tried": list(verdict.get("brains_tried") or []),
                               "reasons": [f"the reviewer skipped the review ({verdict.get('skipped')}) but SYRAX was not started with SYRAX_REVIEW=0"]}
            report["review"] = verdict
            if verdict.get("available") is False:
                # Audit 2026-10-25: with one brain enabled the review was skipped and the change landed unreviewed.
                # A review that could not happen approves nothing: the change is held exactly like a rejection.
                reason = "; ".join(verdict.get("reasons") or []) or "no second brain could review the change"
                tried = list(verdict.get("brains_tried") or [])
                await self.journal.record("review.unavailable", {"reason": reason, "brains_tried": tried, "authors": authors}, task_id=task_id)
                if human_release and approval:
                    await self.journal.record("release.approved_by_human", {**approval, "review": "unavailable", "reason": reason}, task_id=task_id)
                    report["human_approval"] = approval
                elif human_release:
                    await self.journal.record("release.held", {"reason": reason, "outcome": "REVIEW_UNAVAILABLE",
                                                               "diff_sha256": diff_sha(info)}, task_id=task_id)
                    report.update({"outcome": "REVIEW_UNAVAILABLE", "held": True, "rollback": None, "diff": _held_diff(info)})
                    return report
                else:
                    rb = await asyncio.to_thread(self.rollback, info)
                    await self.journal.record("rollback.created", {"reason": "no second brain could review the change", "review_reason": reason,
                                                                   "brains_tried": tried, **rb, "snapshot": str(snap)}, task_id=task_id)
                    report.update({"outcome": "REVIEW_UNAVAILABLE", "rollback": rb, "snapshot": str(snap)})
                    return report
            else:
                await self.journal.record("review.completed", {"authors": authors, **verdict}, task_id=task_id)
                if not verdict.get("skipped") and not verdict.get("approve"):
                    if human_release and approval:
                        await self.journal.record("release.approved_by_human", {**approval, "review": "rejected",
                                                                                 "reasons": verdict.get("reasons")}, task_id=task_id)
                        report["human_approval"] = approval
                    elif human_release:
                        await self.journal.record("release.held", {"reason": "review rejected the change", "reasons": verdict.get("reasons"),
                                                                   "outcome": "REVIEW_REJECTED", "diff_sha256": diff_sha(info)}, task_id=task_id)
                        report.update({"outcome": "REVIEW_REJECTED", "held": True, "rollback": None, "diff": _held_diff(info)})
                        return report
                    else:
                        rb = await asyncio.to_thread(self.rollback, info)
                        await self.journal.record("rollback.created", {"reason": "review rejected the change", "reasons": verdict.get("reasons"), **rb, "snapshot": str(snap)}, task_id=task_id)
                        report.update({"outcome": "REVIEW_REJECTED", "rollback": rb, "snapshot": str(snap)})
                        return report
        try:
            objective_id = self._active_objective_id(task)  # F11: the commit names the objective it was made for
            c = await asyncio.to_thread(self.commit, info, summary, vid, objective_id)
        except RuntimeError as e:
            await self.journal.record("commit.failed", {"error": str(e)[:500]}, task_id=task_id)
            report.update({"outcome": "COMMIT_FAILED", "error": str(e)})
            return report
        await self.journal.record("commit.created", {"commit": c["commit"], "files": c["files"], "summary": summary, "verification_id": vid,
                                                     **({"objective_id": objective_id} if objective_id is not None else {})}, task_id=task_id)
        report.update({"outcome": "COMMITTED", "commit": c["commit"]})
        if self.autopush:
            await self.journal.record("push.started", {"commit": c["commit"]}, task_id=task_id)
            p = await asyncio.to_thread(self.push)
            await self.journal.record("push.completed" if p["ok"] else "push.failed", p, task_id=task_id)
            if not p["ok"]:
                await self._alert_unpushed(p)
            report["push"] = p
        else:
            report["push"] = {"ok": None, "output": "not pushed: SYRAX_AUTOPUSH is off; a human pushes"}
        return report


# The owner's approve-from-chat words (English, Banglish, Bengali), in a short message of their own
APPROVAL = re.compile(r"\b(?:approve[ds]?|approval|land\s+it|commit\s+it|release\s+it|ship\s+it|go\s+ahead)\b"
                      r"|\b(?:approve|land|commit|release)\s+(?:koro|kor|kore\s+dao)\b|অনুমোদন|ল্যান্ড\s*কর", re.I)
APPROVAL_WINDOW_S = 24 * 3600


def diff_sha(info: Dict[str, Any]) -> str:
    """One hash of a change: the diff of tracked files and every new file's path and content."""
    h = hashlib.sha256(str(info.get("diff") or "").encode("utf-8", "replace"))
    for path, body in sorted((info.get("new_files") or {}).items()):
        h.update(b"\0" + str(path).encode() + b"\0" + str(body).encode("utf-8", "replace"))
    return h.hexdigest()


REVIEWED_KINDS = ("autonomous", "eval", "conversation")
HELD_DIFF_CHARS = 6000


def _held_diff(info: Dict[str, Any]) -> str:
    """The diff of a held release for the human, cut to HELD_DIFF_CHARS (the full one is in the working tree)."""
    d = str(info.get("diff") or "")
    for path in info.get("new_files") or info.get("untracked") or []:
        d += f"\n(new file) {path}"
    return d if len(d) <= HELD_DIFF_CHARS else d[:HELD_DIFF_CHARS] + f"\n… {len(d) - HELD_DIFF_CHARS} more characters: `git diff` shows all"


def render(report: Dict[str, Any]) -> str:
    lines = [f"RELEASE {report['outcome']} · verification #{report['verification_id']} {report['verification']}"]
    lines.append("files: " + ", ".join(f"{p} ({s})" for p, s in report["files"].items()))
    lines.append("gates: " + ", ".join(f"{g['name']}={g['status']}" for g in report["gates"]))
    for f in report.get("failing", []):
        lines.append(f"\n--- {f['name']} {f['status']} ---\n{f['evidence']}")
    if report["outcome"] == "ROLLED_BACK":
        rb = report["rollback"]
        lines.append(f"\nRolled back: restored {len(rb['restored'])} file(s), removed {len(rb['removed'])} new file(s); tree clean={rb['clean']}. "
                     f"Snapshot of the attempt: {report['snapshot']}. The same change will fail again: diagnose the evidence and change approach.")
    elif report.get("held"):
        rv = report.get("review") or {}
        why = "; ".join(rv.get("reasons") or []) or "no reason given"
        head = (f"a second brain ({rv.get('reviewer')}) rejected it ({', '.join(rv.get('problems') or [])}): {why}"
                if report["outcome"] == "REVIEW_REJECTED" else f"no second brain could review it ({why})")
        lines.append(f"\nNot committed: {head}. The edits stay in the working tree, uncommitted, for the human to judge. "
                     "Show the human the diff and the findings below in your answer; the human decides: they may approve it in "
                     "their next message (for example \"approve, land it\"), and a release then lands exactly this diff; or "
                     "change it, or say what to fix. Do not release again in this task.")
        lines.append(f"\n--- findings ---\n" + "\n".join(f"- {r}" for r in (rv.get("reasons") or ["(none)"])))
        lines.append(f"\n--- diff ---\n{report.get('diff') or '(empty)'}")
    elif report["outcome"] == "REVIEW_REJECTED":
        # the reviewer's reasons, which the release used to answer with "None" (live 2026-10-15, objective 237)
        rv, rb = report.get("review") or {}, report["rollback"]
        why = "; ".join(rv.get("reasons") or []) or "no reason given"
        if "no_review" in (rv.get("problems") or []):
            lines.append(f"\nNo other brain could review the change ({why}), so it was rolled back unreviewed (restored "
                         f"{len(rb['restored'])} file(s), removed {len(rb['removed'])}). The gate passed and nothing is known to be wrong "
                         f"with it: apply the same change again and release again. Snapshot: {report['snapshot']}.")
        else:
            lines.append(f"\nRolled back: a second brain ({rv.get('reviewer')}) rejected the change ({', '.join(rv.get('problems') or [])}): "
                         f"{why}. Fix what it names, or change approach. Snapshot: {report['snapshot']}.")
    elif report["outcome"] == "REVIEW_UNAVAILABLE":
        rv, rb = report.get("review") or {}, report["rollback"]
        why = "; ".join(rv.get("reasons") or []) or "no reason given"
        tried = ", ".join(rv.get("brains_tried") or []) or "none"
        lines.append(f"\nNo second brain could review this change ({why}; brains tried: {tried}), so it was not committed: the edits "
                     f"were rolled back (restored {len(rb['restored'])} file(s), removed {len(rb['removed'])} new file(s); tree clean={rb['clean']}). "
                     f"The gate passed and nothing is known to be wrong with it, but an unreviewed change never lands. The objective stays open; "
                     f"do not release again in this task (the same hold repeats without a reviewer): say in your final answer that the change "
                     f"waits for a second brain. Snapshot of the attempt: {report['snapshot']}.")
    elif report["outcome"] == "COMMITTED":
        lines.append(f"\nCommitted {report['commit'][:12]}. {report['push']['output'] if report['push']['ok'] is None else ('Pushed to ' + report['push']['branch'] if report['push']['ok'] else 'PUSH FAILED: ' + report['push']['output'])}")
    else:
        lines.append(f"\n{report.get('error')}")
    return "\n".join(lines)


class ReleaseTool(BaseTool):
    name: str = "release"
    description: str = (
        "Run the release gate on the code changes you made to SYRAX's own repository (with "
        "str_replace_editor or skill_create) and commit them if it is GREEN, otherwise roll them "
        "back. The gate runs the real test suite, type checks, lint, build and a secret/debug scan; "
        "it takes a minute or two. Nothing outside backend/syrax, backend/skills, frontend, docs "
        "and README can be released this way. Give a one-line summary for the commit message, and for "
        "your own objectives a plan: why (the evidence), risk (what could break), tests (what proves it). "
        "Before calling it, re-read the edited region with str_replace_editor view and make sure "
        "Python still compiles; a release that fails costs two minutes and is rolled back. "
        "If a task ends without a COMMITTED release, all its repository edits are rolled back."
    )
    parameters: dict = {
        "type": "object",
        "properties": {
            "summary": {"type": "string", "description": "One line: what changed."},
            "why": {"type": "string", "description": "the evidence or objective this answers"},
            "risk": {"type": "string", "description": "what could break and how you checked"},
            "tests": {"type": "string", "description": "which tests prove it (new or existing)"},
        },
        "required": ["summary"],
    }
    loop: Optional[Any] = Field(default=None, exclude=True)

    async def execute(self, summary: str, why: str = "", risk: str = "", tests: str = "") -> ToolResult:
        if self.loop is None:
            return ToolResult(error="release loop unavailable")
        try:
            report = await self.loop.release(summary, {"why": why, "risk": risk, "tests": tests})
        except ValueError as e:  # the plan was refused (nothing to release, a judge, outside the scope): the guard held
            return ToolResult(error=f"release refused: {e}")
        except (JournalError, RuntimeError) as e:  # something broke (git, the journal): a real failure
            return ToolResult(error=f"release failed: {e}")
        return ToolResult(output=render(report))
