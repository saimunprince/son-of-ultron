"""SYRAX's file editor: the engine's str_replace_editor with the mistakes models
actually make turned into either a safe fix or a precise error.

Measured on 2026-09-30 (22 ok / 11 failed): a missing `path` crashed with a
Python TypeError, relative paths were refused, `create` on an existing file was
refused, a `view_range` past the end was refused, and an `old_str` with the
wrong indentation found nothing. The tool keeps its name and parameters, so
journal evidence, devloop ownership and prompts are unchanged.
"""

from __future__ import annotations

import os
import difflib
from pathlib import Path
from typing import Any, List, Optional, Tuple

from app.exceptions import ToolError
from app.tool.file_operators import LocalFileOperator
from app.tool.base import CLIResult
from app.tool.str_replace_editor import SNIPPET_LINES, StrReplaceEditor

from syrax import guard
from syrax.journal import BACKEND_ROOT

REPO_ROOT = BACKEND_ROOT.parent
WORKSPACE = BACKEND_ROOT / "workspace"


# M1, isolated evolution: while an autonomous task works in its own worktree,
# (running tree, worktree); set and cleared by the core around that task.
ROOT_MAP: Optional[Tuple[Path, Path]] = None
NOT_REDIRECTED = (".syrax", ".git", "backend/workspace", "backend/config")


def redirect(p: Path) -> Path:
    """A path in the running tree, mapped into the isolated task's worktree.
    The workspace, the runtime config and the worktrees themselves stay where
    they are."""
    if ROOT_MAP is None:
        return p
    live, wt = ROOT_MAP
    try:
        rel = Path(os.path.realpath(p)).relative_to(Path(os.path.realpath(live)))
    except ValueError:
        return p
    posix = rel.as_posix().lower()
    if any(posix == n or posix.startswith(n + "/") for n in NOT_REDIRECTED):
        return p
    return Path(wt) / rel


def resolve_path(raw: str, command: str) -> Tuple[Path, Optional[str]]:
    """An absolute path for ``raw`` and a note when it had to be resolved.
    Relative paths are tried against the repository, the backend and the
    workspace; an existing file wins, a `create` goes where its folder exists
    (the workspace when none does)."""
    # \\?\C:\..., \\localhost\C$\...: the plain drive path, so isolation (redirect) and ownership see the same file
    p = Path(guard.canonical_path(str(raw).strip().strip('"').strip("'")))
    if p.is_absolute():
        return p, None
    if os.sep == "/" and "\\" in str(p):  # a Windows-style relative path (syrax\prompt.py) on Linux/macOS (2026-10-28)
        p = Path(str(p).replace("\\", "/"))
    bases = [REPO_ROOT, BACKEND_ROOT, WORKSPACE]
    for base in bases:
        cand = base / p
        if cand.exists():
            return cand, f"(relative path {raw} resolved to {cand})"
    if command == "create":
        for base in bases:
            cand = base / p
            if (cand.parent.is_dir() and cand.parent != base) or base is WORKSPACE:
                return cand, f"(relative path {raw} resolved to {cand})"
    raise ToolError(
        f"The path {raw} is not absolute and was not found under {REPO_ROOT}, {BACKEND_ROOT} or {WORKSPACE}. "
        "Use an absolute path."
    )


def _indent(line: str) -> str:
    return line[: len(line) - len(line.lstrip())]


def find_loose(content: str, old: str) -> List[int]:
    """Start line indexes where ``old`` matches ``content`` line by line when
    leading/trailing whitespace is ignored."""
    want = [ln.strip() for ln in old.strip("\n").split("\n")]
    if not any(want):
        return []
    lines = content.split("\n")
    hits = []
    for i in range(len(lines) - len(want) + 1):
        if all(lines[i + k].strip() == want[k] for k in range(len(want))):
            hits.append(i)
    return hits


def reindent(new: str, old: str, actual_first: str) -> str:
    """Shift ``new`` by the indentation difference between what the model wrote
    (``old``) and what the file has (``actual_first``)."""
    old_first = old.strip("\n").split("\n")[0]
    have, said = _indent(actual_first), _indent(old_first)
    out = []
    for ln in new.split("\n"):
        if ln.strip() and ln.startswith(said):
            ln = have + ln[len(said):]
        elif ln.strip() and not said:
            ln = have + ln
        out.append(ln)
    return "\n".join(out)


# Tabs stay tabs (2026-10-27 review): upstream str_replace/insert ran `read_file().expandtabs()` and wrote the whole
# file back, so one edit turned every tab in it into spaces (Makefile recipes broke: "missing separator"; Go, TSV
# and C files churned whole) and undo_edit restored the expanded text. Matching may still use the expanded text (view
# shows tabs as spaces, so a model copies spaces), but the change is spliced into the file's own text.
def _expanded_offsets(raw: str) -> dict:
    """{offset in raw.expandtabs(): index in raw} for every character start (and the end), str.expandtabs' rules."""
    out, x, col = {}, 0, 0
    for i, ch in enumerate(raw):
        out[x] = i
        if ch == "\t":
            w = 8 - col % 8
            col += w
        elif ch in "\r\n":
            w, col = 1, 0
        else:
            w = 1
            col += 1
        x += w
    out[x] = len(raw)
    return out


def splice_expanded(raw: str, start: int, end: int, new: str) -> str:
    """`raw` with raw.expandtabs()[start:end] replaced by `new`; every other character, tabs included, kept as is.
    A match that begins or ends inside a tab's spaces expands only the lines it touches."""
    at = _expanded_offsets(raw)
    if start in at and end in at:
        return raw[:at[start]] + new + raw[at[end]:]
    expanded = raw.expandtabs()
    first, last = expanded.count("\n", 0, start), expanded.count("\n", 0, end)
    lines = raw.split("\n")
    seg_x = "\n".join(ln.expandtabs() for ln in lines[first:last + 1])
    base = expanded.rfind("\n", 0, start) + 1
    seg = seg_x[:start - base] + new + seg_x[end - base:]
    return "\n".join(lines[:first] + [seg] + lines[last + 1:])


SKIP_DIRS ={".git", "node_modules", ".venv", "venv", "__pycache__", ".next", ".cache"}


def list_directory(path: Path, depth: int = 2, limit: int = 400) -> str:
    """What `view` shows for a directory, in Python: The engine shells out to
    Unix `find`, which on Windows is a different program ("FIND: Parameter
    format not correct", seen live)."""
    rows: List[str] = []
    base_depth = len(path.parts)
    for root, dirs, files in __import__("os").walk(path):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in SKIP_DIRS)
        here = Path(root)
        level = len(here.parts) - base_depth
        if level >= depth:
            dirs[:] = []
        for name in dirs + sorted(f for f in files if not f.startswith(".")):
            rows.append(str(here / name) + ("/" if name in dirs else ""))
            if len(rows) >= limit:
                return "\n".join(rows) + f"\n… (stopped at {limit} entries)"
    return "\n".join(rows)


def same_name(path: Path, root: Optional[Path] = None, limit: int = 5) -> List[str]:
    """Files elsewhere in the repository with the name that was asked for. Live
    2026-10-12: all 13 of the editor's latest failures were paths that do not
    exist, most of them guesses such as backend/syrax/app/tool/str_replace_editor.py
    for backend/app/tool/str_replace_editor.py; the error now names the real one."""
    out: List[str] = []
    for here, dirs, files in os.walk(root or REPO_ROOT):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in SKIP_DIRS)
        if path.name in files:
            out.append(str(Path(here) / path.name))
            if len(out) >= limit:
                break
    return out


def close_names(path: Path, root: Optional[Path] = None, limit: int = 3) -> List[str]:
    """Files whose name is close to the one asked for (same suffix, similarity at least 0.8), closest first.
    Quality run #48 (fix_import): the folder held helperz.py and the brain, told only that helpers.py does not
    exist, wrote a new helpers.py instead of fixing the import."""
    want = path.name.lower()
    scored: List[Tuple[float, str]] = []
    for here, dirs, files in os.walk(root or REPO_ROOT):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in SKIP_DIRS)
        for f in files:
            if f.lower() != want and Path(f).suffix.lower() == path.suffix.lower():
                ratio = difflib.SequenceMatcher(None, want, f.lower()).ratio()
                if ratio >= 0.8:
                    scored.append((-ratio, str(Path(here) / f)))
    return [p for _, p in sorted(scored)[:limit]]


class KeepEolOperator(LocalFileOperator):
    """Writes text with the file's own line endings: LF unless the file already
    uses CRLF; new files get LF. Upstream writes with Path.write_text, which on
    Windows turns every newline into CRLF: live 2026-10-10 an edit undone with
    undo_edit left sysinfo.py byte-different but content-identical, git showed
    it modified with an empty diff, and the dev loop would have counted it as a
    human's uncommitted work in the next task's baseline."""

    async def write_file(self, path: Any, content: str) -> None:
        target = Path(path)
        try:
            crlf = target.is_file() and b"\r\n" in target.read_bytes()[:65536]
        except OSError:
            crlf = False
        try:
            with open(target, "w", encoding=self.encoding, newline="\r\n" if crlf else "\n") as f:
                f.write(content.replace("\r\n", "\n"))
        except Exception as e:
            raise ToolError(f"Failed to write to {path}: {e}") from None


_KEEP_EOL = KeepEolOperator()


class SyraxEditor(StrReplaceEditor):
    # the engine's description and schema cost 632 tokens on every model call;
    # this says the same in about a third (measured with brains.count_tokens).
    description: str = (
        "View, create and edit files. view: a file (cat -n) or a directory (2 levels). create: write file_text "
        "(overwrites; undo_edit restores). str_replace: replace old_str, which must match once (indentation-tolerant), "
        "with new_str. insert: new_str after line insert_line. undo_edit: revert the last edit. Use absolute paths. "
        "It cannot delete files: use python_execute (os.remove)."
    )
    parameters: dict = {
        "type": "object",
        "properties": {
            "command": {"type": "string", "enum": ["view", "create", "str_replace", "insert", "undo_edit"]},
            "path": {"type": "string", "description": "absolute path"},
            "file_text": {"type": "string", "description": "create: full content"},
            "old_str": {"type": "string", "description": "str_replace: text to replace"},
            "new_str": {"type": "string", "description": "str_replace/insert: new text"},
            "insert_line": {"type": "integer", "description": "insert: after this line"},
            "view_range": {"type": "array", "items": {"type": "integer"}, "description": "view: [start, end], end -1 = to the end"},
        },
        "required": ["command", "path"],
    }

    def _get_operator(self) -> Any:
        op = super()._get_operator()
        return _KEEP_EOL if isinstance(op, LocalFileOperator) else op  # the sandbox operator writes inside its container

    async def execute(self, *, command: Any = None, path: Any = None, **kwargs: Any) -> str:  # type: ignore[override]
        if not command:
            raise ToolError("Parameter `command` is required: view, create, str_replace, insert or undo_edit.")
        if str(command) in ("rename", "move", "delete", "remove", "copy"):
            # live 2026-10-14 (run #39): brains asked the editor to rename a file; it only edits text
            raise ToolError(f"The editor cannot `{command}` files: it views and edits text only. To {command} a file use "
                            "python_execute (os.replace, shutil.copy2, os.remove); a delete the human did not name is asked first.")
        if not path:
            raise ToolError(f"Parameter `path` is required for `{command}`: give the absolute path of the file.")
        original, note = resolve_path(str(path), str(command))
        resolved = redirect(original)  # M1: an isolated task writes into its own worktree
        if command != "create" and not resolved.exists():
            resolved, note = self._missing(command, original, resolved, note)
        operator = self._get_operator()
        if command == "create" and await operator.exists(resolved) and not await operator.is_directory(resolved):
            if kwargs.get("file_text") is None:
                raise ToolError("Parameter `file_text` is required for command: create")
            old = await operator.read_file(resolved)
            await operator.write_file(resolved, kwargs["file_text"])
            self._file_history[str(resolved)].append(old)  # undo_edit restores what was there
            return self._noted(f"File overwritten at: {resolved} (the previous content can be restored with undo_edit)", note)
        if command == "create" and not resolved.parent.exists():
            resolved.parent.mkdir(parents=True, exist_ok=True)
        if command == "view" and resolved.is_dir():
            listing = list_directory(resolved)
            return self._noted(f"Here's the files and directories up to 2 levels deep in {resolved}, excluding hidden items:\n{listing}\n", note)
        if command == "view" and kwargs.get("view_range"):
            kwargs["view_range"] = await self._clamp_range(resolved, kwargs["view_range"], operator)
        if command == "str_replace" and kwargs.get("new_str") is None:
            # Quality run #50 (self_patch_docs): old_str was the whole file, upstream reads a missing new_str as ""
            # An explicit new_str "" still deletes.
            raise ToolError("Parameter `new_str` is required for command: str_replace (new_str \"\" deletes old_str; file_text is read only by create). Nothing was changed.")
        if command == "str_replace" and kwargs.get("old_str") == "":
            # Eval task a6b54589a40d: on an empty file upstream wrote new_str, then raised "empty separator", so the
            # change was applied but reported failed and the retry duplicated it; on any other file "" matched every line.
            raise ToolError("Parameter `old_str` is empty: str_replace needs the exact text to replace. To fill a new or "
                            "empty file use `create` (file_text); to add lines use `insert` (insert_line, new_str). Nothing was changed.")
        if command == "str_replace" and kwargs.get("old_str") is not None:
            loose = await self._loose_replace(resolved, kwargs["old_str"], kwargs.get("new_str"), operator)
            if loose is not None:
                return self._noted(loose, note)
        result = await super().execute(command=command, path=str(resolved), **kwargs)
        return self._noted(result, note)

    def _make_output(self, file_content: str, file_descriptor: str, init_line: int = 1, expand_tabs: bool = True) -> str:
        # A file's final newline ends its last line; it does not start another.
        # Live 2026-10-03: 37 lines were shown as 38 (the last one empty), and
        # SYRAX reported 38 and fought a phantom blank line while deleting.
        if file_content.endswith("\n"):
            file_content = file_content[:-1]
        return super()._make_output(file_content, file_descriptor, init_line, expand_tabs)

    @staticmethod
    def _missing(command: Any, original: Path, resolved: Path, note: Optional[str]) -> Tuple[Path, Optional[str]]:
        """A path that is not there: read an untracked file from the running tree, or say where the file really is."""
        if resolved == original and ROOT_MAP is not None:
            live, wt = ROOT_MAP
            try:
                rel = Path(os.path.realpath(original)).relative_to(Path(os.path.realpath(wt)))
            except ValueError:
                rel = None
            if rel is not None:
                cand = Path(live) / rel
                if cand.exists():
                    if command == "view":
                        why = "(read from the running tree: git does not track it, so it is not in this task's worktree)"
                        return cand, f"{note}\n{why}" if note else why
            raise ToolError(f"{original} is not in this task's worktree because git does not track it, so it cannot be "
                            "changed here. A skill changes through skill_create.")

        if resolved != original and original.exists():
            # an isolated task's worktree holds only what git tracks: skills and other untracked files stay in the
            # running tree (live: .syrax/worktrees/<task>/backend/skills/screen_brightness/skill.py did not exist)
            if command == "view":
                why = "(read from the running tree: git does not track it, so it is not in this task's worktree)"
                return original, f"{note}\n{why}" if note else why
            raise ToolError(f"{original} is not in this task's worktree because git does not track it, so it cannot be "
                            "changed here. A skill changes through skill_create.")
        others = same_name(original)
        if others:
            hint = " Files with that name: " + "; ".join(others) + "."
        else:
            close = close_names(original)
            hint = f" No file named {original.name} exists in the repository." + (" Close names: " + "; ".join(close) + "." if close else "")
        raise ToolError(f"The path {original} does not exist.{hint}")

    @staticmethod
    def _noted(text: str, note: Optional[str]) -> str:
        return f"{note}\n{text}" if note else str(text)

    async def _clamp_range(self, path: Path, view_range: Any, operator: Any) -> Any:
        if not isinstance(view_range, list) or len(view_range) != 2 or await operator.is_directory(path):
            return view_range
        try:
            start, end = int(view_range[0]), int(view_range[1])
        except (TypeError, ValueError):
            return view_range
        n = len((await operator.read_file(path)).split("\n"))
        start = min(max(1, start), n)
        if end != -1 and (end > n or end < start):
            end = -1 if end > n else start
        return [start, end]

    async def str_replace(self, path: Any, old_str: str, new_str: Optional[str] = None, operator: Any = None) -> CLIResult:
        """Upstream's str_replace without its expandtabs: the exact text first, then the tab-expanded text (what view
        shows); either way only the match changes, and history keeps the raw file so undo_edit restores its bytes."""
        raw = await operator.read_file(path)
        new_str = "" if new_str is None else new_str
        exact = raw.count(old_str)
        if exact == 1:
            start = raw.index(old_str)
            new_raw = raw[:start] + new_str + raw[start + len(old_str):]
            at_line = raw[:start].count("\n")
        else:
            content, old_x = raw.expandtabs(), old_str.expandtabs()
            hits = exact or content.count(old_x)
            if hits == 0:
                raise ToolError(f"No replacement was performed, old_str `{old_str}` did not appear verbatim in {path}.")
            if hits > 1:
                text, needle = (raw, old_str) if exact else (content, old_x)
                lines = [k + 1 for k, ln in enumerate(text.split("\n")) if needle in ln]
                raise ToolError(f"No replacement was performed. Multiple occurrences of old_str `{old_str}` "
                                f"in lines {lines}. Please ensure it is unique")
            start = content.index(old_x)
            new_raw = splice_expanded(raw, start, start + len(old_x), new_str)
            at_line = content[:start].count("\n")
        await operator.write_file(path, new_raw)
        self._file_history[path].append(raw)
        first = max(0, at_line - SNIPPET_LINES)
        last = at_line + SNIPPET_LINES + new_str.count("\n")
        snippet = "\n".join(new_raw.split("\n")[first:last + 1])
        return CLIResult(output=f"The file {path} has been edited. " + self._make_output(snippet, f"a snippet of {path}", first + 1)
                         + "Review the changes and make sure they are as expected. Edit the file again if necessary.")

    async def insert(self, path: Any, insert_line: int, new_str: str, operator: Any = None) -> CLIResult:
        """Upstream's insert without its expandtabs (see str_replace); history keeps the raw file."""
        raw = await operator.read_file(path)
        lines = raw.split("\n")
        if insert_line < 0 or insert_line > len(lines):
            raise ToolError(f"Invalid `insert_line` parameter: {insert_line}. It should be within "
                            f"the range of lines of the file: {[0, len(lines)]}")
        new_lines = new_str.split("\n")
        await operator.write_file(path, "\n".join(lines[:insert_line] + new_lines + lines[insert_line:]))
        self._file_history[path].append(raw)
        snippet = "\n".join(lines[max(0, insert_line - SNIPPET_LINES):insert_line] + new_lines
                            + lines[insert_line:insert_line + SNIPPET_LINES])
        return CLIResult(output=f"The file {path} has been edited. "
                         + self._make_output(snippet, "a snippet of the edited file", max(1, insert_line - SNIPPET_LINES + 1))
                         + "Review the changes and make sure they are as expected (correct indentation, no duplicate "
                         "lines, etc). Edit the file again if necessary.")

    async def _loose_replace(self, path: Path, old: str, new: Optional[str], operator: Any) -> Optional[str]:
        """None when the exact text is there (the normal path handles it).
        Otherwise replace a single whitespace-tolerant match, or raise an error
        that shows the nearest lines."""
        if await operator.is_directory(path):
            return None
        raw = await operator.read_file(path)
        content = raw.expandtabs()
        old_x = old.expandtabs()
        if old_x in content:
            return None
        hits = find_loose(content, old_x)
        lines = content.split("\n")
        if len(hits) == 1:
            i = hits[0]
            n_old = len(old_x.strip("\n").split("\n"))
            raw_lines = raw.split("\n")  # expandtabs keeps the line count: the match is spliced into the raw lines
            replacement = reindent((new or "").expandtabs(), old_x, raw_lines[i])
            new_lines = raw_lines[:i] + replacement.split("\n") + raw_lines[i + n_old:]
            await operator.write_file(path, "\n".join(new_lines))
            self._file_history[str(path)].append(raw)
            snippet = "\n".join(f"{k + 1:6}\t{lines_k}" for k, lines_k in enumerate(new_lines) if i - 3 <= k <= i + n_old + 3)
            return (f"The file {path} has been edited (old_str matched at line {i + 1} once whitespace was ignored; "
                    f"new_str was re-indented to match).\n{snippet}\nReview the changes and make sure they are as expected.")
        first = old_x.strip("\n").split("\n")[0].strip()
        near = [f"{k + 1}: {ln}" for k, ln in enumerate(lines) if first and first in ln][:5]
        where = (" Lines that contain its first line: " + " | ".join(near)) if near else ""
        many = f" It matches {len(hits)} places when whitespace is ignored; include more surrounding lines." if len(hits) > 1 else ""
        raise ToolError(f"No replacement was performed: old_str did not appear verbatim in {path}.{many}{where} "
                        "View the file and copy the exact text, including indentation.")
