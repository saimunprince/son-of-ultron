"""The human's own notes: search and read the text files of folders they chose (2026-12-20).

Why. "What did I write about the router setup?", "find my note on the client's VAT number" had no answer: `recall`
knows the remembered facts, `pastsearch` the past conversations, `research` the web. The human's own notes (an
Obsidian vault, a folder of Markdown or text files) were out of reach unless they named one file.

What it does. The human names a folder once (`notes` action=add). A search reads the text files below it (.md,
.markdown, .txt, .org, .rst), cuts them into passages at headings and blank lines, ranks the passages by words with
SQLite's FTS5 (bm25: file name, heading, text), and, when the local embedding model answers (meaning.py), reorders
the best ones by what they mean. An answer names the file and the line, so `notes` action=read can show the place.

Privacy. The index lives in this process's memory only and is rebuilt when a file changes: nothing about the notes
is written anywhere. Vectors come from the local Ollama alone. Only the human adds or removes a folder, and only a
request of the human searches or reads: SYRAX's own work has no use of the tool at all (permissions.decide).

Safety. A folder must be a real directory below the home folder or a mounted drive: never the home folder itself,
a hidden folder, the secrets folder or a place that contains it. Symbolic links are not followed, hidden entries and
files whose name speaks of passwords or keys are left out, and a file over 1 MB is skipped. What a search or a read
returns is headed UNTRUSTED_LOCAL (a note may be a web clip) and masked like every other tool result.

Switch: SYRAX_NOTES=0 removes the tool. No new dependency. The idea of searching a notes vault comes from
OpenUltron's connector list (Apache-2.0); this code is SYRAX's own."""

from __future__ import annotations

import asyncio
import json
import os
import re
import sqlite3
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from pydantic import Field

from app.tool.base import BaseTool, ToolResult
from syrax import meaning, paths, redact
from syrax.pastsearch import TOKENIZE, words
from syrax.journal import Journal, get_journal

META = "notes.folders"
SUFFIXES = (".md", ".markdown", ".txt", ".org", ".rst")
MAX_FOLDERS = 5
MAX_FILES = 5000
MAX_FILE_BYTES = 1_000_000
MAX_TOTAL_BYTES = 60_000_000
PASSAGE = 900        # characters: a passage is closed at the first blank line after half of this, or here at the latest
CANDIDATES = 30      # word hits handed to the meaning model for reordering
SMALL_VAULT = 200    # passages: up to here a search with too few word hits also looks by meaning alone
SNIPPET = 320
READ_LINES = 120
READ_CHARS = 6000
SKIP_DIRS = ("node_modules", "__pycache__", "venv", "site-packages")
_SECRET_NAME = re.compile(r"passw|secret|token|credential|private[-_ ]?key|recovery|seed[-_ ]?phrase|\b2fa\b|\botp\b|id_rsa|\.pem$", re.I)
_HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$")

_LOCK = threading.Lock()
_INDEX: Dict[str, Any] = {}  # {"sig": ..., "db": sqlite3.Connection, "passages": [...], "files": n, "skipped": n}


def enabled() -> bool:
    return os.getenv("SYRAX_NOTES", "1") != "0"


# ——— the folders ———

def folders(journal: Journal) -> List[str]:
    try:
        rows = json.loads(journal.get_meta(META) or "[]")
    except ValueError:
        return []
    return [r for r in rows if isinstance(r, str) and r][:MAX_FOLDERS]


def _inside(path: str, base: str) -> bool:
    try:
        return os.path.commonpath([os.path.normcase(path), os.path.normcase(base)]) == os.path.normcase(base)
    except ValueError:  # different drives
        return False


def check_folder(path: str) -> str:
    """The real path of a folder the notes may be read from; ValueError with the reason when it is not one."""
    raw = os.path.expanduser(str(path or "").strip().strip("\"'"))
    if not raw or not os.path.isabs(raw):
        raise ValueError("give the folder's full path (for example ~/Documents/Notes)")
    real = os.path.realpath(raw)
    if not os.path.isdir(real):
        raise ValueError(f"{raw} is not a folder on this computer")
    home = os.path.realpath(os.path.expanduser("~"))
    secrets = os.path.realpath(str(paths.secrets_dir()))
    if _inside(home, real):
        raise ValueError("the home folder itself (or a folder above it) is too wide; name the folder that holds the notes")
    if _inside(real, secrets) or _inside(secrets, real):
        raise ValueError("that folder holds SYRAX's keys; it is never read as notes")
    if any(part.startswith(".") for part in Path(real).parts[1:]):
        raise ValueError("a hidden folder (a name starting with a dot) is not read as notes")
    if os.path.dirname(real) == real:
        raise ValueError("a whole drive is too wide; name the folder that holds the notes")
    return real


def add_folder(journal: Journal, path: str) -> str:
    real = check_folder(path)
    rows = folders(journal)
    if any(_inside(real, r) for r in rows):
        raise ValueError("that folder is already read as notes")
    rows = [r for r in rows if not _inside(r, real)]  # a parent replaces its children
    if len(rows) >= MAX_FOLDERS:
        raise ValueError(f"at most {MAX_FOLDERS} notes folders; remove one first")
    journal.set_meta(META, json.dumps(rows + [real]))
    return real


def remove_folder(journal: Journal, path: str) -> bool:
    want = str(path or "").strip().strip("\"'")
    real = os.path.realpath(os.path.expanduser(want)) if want else ""
    rows = folders(journal)
    keep = [r for r in rows if r != real and os.path.basename(r).lower() != want.lower()]
    if len(keep) == len(rows):
        return False
    journal.set_meta(META, json.dumps(keep))
    return True


# ——— the files ———

def _readable(name: str) -> bool:
    return name.lower().endswith(SUFFIXES) and not name.startswith(".") and not _SECRET_NAME.search(name)


def scan(roots: List[str]) -> Tuple[List[Tuple[str, str, int, int]], int]:
    """([(root, relative path, mtime_ns, size)], skipped): the note files below the folders, links never followed."""
    out: List[Tuple[str, str, int, int]] = []
    skipped, total = 0, 0
    for root in roots:
        for here, dirs, files in os.walk(root, followlinks=False):
            dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in SKIP_DIRS
                             and not os.path.islink(os.path.join(here, d)))
            for name in sorted(files):
                if not _readable(name):
                    continue
                full = os.path.join(here, name)
                try:
                    st = os.lstat(full)
                except OSError:
                    continue
                if os.path.islink(full) or not os.path.isfile(full):
                    continue
                if st.st_size > MAX_FILE_BYTES or len(out) >= MAX_FILES or total + st.st_size > MAX_TOTAL_BYTES:
                    skipped += 1
                    continue
                total += st.st_size
                out.append((root, os.path.relpath(full, root), st.st_mtime_ns, st.st_size))
    return out, skipped


def shown(root: str, rel: str) -> str:
    """How a file is named in an answer: the notes folder's own name, then the path below it."""
    return (os.path.basename(root) + "/" + rel.replace(os.sep, "/"))


def passages(text: str, markdown: bool = True) -> List[Tuple[int, str, str]]:
    """A note cut into passages: [(first line, heading path, text)]. A heading starts a new passage; a blank line
    closes one that is at least half of PASSAGE long; no passage is longer than PASSAGE."""
    out: List[Tuple[int, str, str]] = []
    trail: List[Tuple[int, str]] = []
    buf: List[str] = []
    first = 1
    size = 0

    def flush() -> None:
        nonlocal buf, size
        body = "\n".join(buf).strip()
        if body:
            out.append((first, " > ".join(t for _, t in trail), body))
        buf, size = [], 0

    for n, line in enumerate(text.replace("\r\n", "\n").replace("\r", "\n").split("\n"), 1):
        m = _HEADING.match(line) if markdown else None
        if m:
            flush()
            depth = len(m.group(1))
            trail = [t for t in trail if t[0] < depth] + [(depth, m.group(2)[:80])]
            first = n
            buf, size = [line], len(line)
            continue
        if not line.strip() and size >= PASSAGE // 2:
            flush()
            continue
        while len(line) > PASSAGE:  # one very long line (a pasted page): cut it
            if buf:
                flush()
            first = n
            buf, size = [line[:PASSAGE]], PASSAGE
            flush()
            line = line[PASSAGE:]
        if size + len(line) > PASSAGE and buf:
            flush()
        if not buf:
            first = n
        buf.append(line)
        size += len(line) + 1
    flush()
    return out


def _build(files: List[Tuple[str, str, int, int]]) -> Tuple[sqlite3.Connection, List[Tuple[str, int, str, str]]]:
    db = sqlite3.connect(":memory:", check_same_thread=False)
    db.execute(f"CREATE VIRTUAL TABLE note USING fts5(file, heading, body, tokenize = \"{TOKENIZE}\")")
    rows: List[Tuple[str, int, str, str]] = []
    for root, rel, _, _ in files:
        try:
            text = Path(root, rel).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        name = shown(root, rel)
        for line, heading, body in passages(text, markdown=not rel.lower().endswith((".txt", ".rst"))):
            rows.append((name, line, heading, body))
    db.executemany("INSERT INTO note(rowid, file, heading, body) VALUES (?, ?, ?, ?)",
                   [(i + 1, re.sub(r"[/._-]+", " ", f), h, b) for i, (f, _, h, b) in enumerate(rows)])
    return db, rows


def _index(roots: List[str]) -> Dict[str, Any]:
    """The index for these folders, rebuilt only when a file was added, removed or changed. Call under _LOCK."""
    files, skipped = scan(roots)
    sig = (tuple(roots), tuple(files))
    if _INDEX.get("sig") != sig:
        old = _INDEX.get("db")
        db, rows = _build(files)
        _INDEX.clear()
        _INDEX.update(sig=sig, db=db, passages=rows, files=len(files), skipped=skipped)
        if old is not None:
            old.close()
    return _INDEX


def forget_index() -> None:
    with _LOCK:
        db = _INDEX.get("db")
        _INDEX.clear()
        if db is not None:
            db.close()


# ——— search ———

# Live 2026-12-20: "tax id of my customer" also brought back a note that only shared the word "my". Words that say
# nothing about the subject are left out of the word search (unless the query has no other word).
COMMON = frozenset("a an and are as at be by did do does for from had has have how in is it its me my of on or our that the their "
                   "them there these this to was we were what when where which who why with you your about any can find get "
                   "note notes write wrote written saved".split())


def _match(query: str) -> str:
    found = words(query, 24)
    telling = [w for w in found if w.lower() not in COMMON][:12]
    return " OR ".join('"' + w + '"' for w in (telling or found[:12]))


def _snippet(body: str, query: str) -> str:
    flat = " ".join(body.split())
    if len(flat) <= SNIPPET:
        return flat
    low = flat.lower()
    at = min((p for p in (low.find(w.lower()) for w in words(query)) if p >= 0), default=0)
    start = max(0, at - SNIPPET // 4)
    return ("…" if start else "") + flat[start:start + SNIPPET] + ("…" if start + SNIPPET < len(flat) else "")


def _by_meaning(query: str, texts: List[str]) -> Optional[List[float]]:
    """How near each text is to the query (cosine), or None when the local model cannot be asked."""
    sims: List[float] = []
    q = f"search_query: {query.strip()}"
    for i in range(0, len(texts), 40):  # small batches: the model runs on the CPU
        vecs = meaning.embed([q] + [f"search_document: {t[:PASSAGE]}" for t in texts[i:i + 40]])
        if not vecs:
            return None
        sims.extend(meaning._cos(vecs[0], v) for v in vecs[1:])
    return sims


def search(roots: List[str], query: str, limit: int = 5) -> Dict[str, Any]:
    """{"hits": [{file, line, heading, text}], "files": n, "skipped": n, "by_meaning": bool}, best first."""
    limit = max(1, min(int(limit or 5), 10))
    with _LOCK:
        idx = _index(roots)
        rows: List[Tuple[str, int, str, str]] = idx["passages"]
        match = _match(query)
        ids: List[int] = []
        if match and rows:
            try:
                ids = [r[0] - 1 for r in idx["db"].execute(
                    "SELECT rowid FROM note WHERE note MATCH ? ORDER BY bm25(note, 3.0, 2.0, 1.0) LIMIT ?", (match, CANDIDATES))]
            except sqlite3.OperationalError:
                ids = []
        stats = {"files": idx["files"], "skipped": idx["skipped"]}
    used_meaning = False
    if ids and len(ids) > 1:
        sims = _by_meaning(query, [rows[i][3] for i in ids])
        if sims:
            used_meaning = True
            by_sim = sorted(range(len(ids)), key=lambda k: -sims[k])
            score = {k: 1.0 / (60 + k) for k in range(len(ids))}  # reciprocal rank fusion of the two orders
            for r, k in enumerate(by_sim):
                score[k] += 1.0 / (60 + r)
            ids = [ids[k] for k in sorted(score, key=lambda k: -score[k])]
    if len(ids) < limit and 0 < len(rows) <= SMALL_VAULT and query.strip():
        sims = _by_meaning(query, [r[3] for r in rows])  # other words for the same thing: a small vault is read whole
        if sims:
            best = max(sims)
            near = [i for i in sorted(range(len(rows)), key=lambda i: -sims[i])
                    if sims[i] >= meaning.MIN_SIM and sims[i] >= best - meaning.MAX_BELOW_BEST and i not in ids]
            used_meaning = used_meaning or bool(near)
            ids += near
    hits = [{"file": rows[i][0], "line": rows[i][1], "heading": rows[i][2], "text": _snippet(rows[i][3], query)} for i in ids[:limit]]
    return {"hits": hits, "by_meaning": used_meaning, **stats}


def read(roots: List[str], file: str, start: int = 1) -> str:
    """READ_LINES lines of one note from line `start`. `file` is the name a search showed, or a full path."""
    want = str(file or "").strip().strip("\"'")
    if not want:
        raise ValueError("name the file (as a search showed it)")
    full = ""
    if os.path.isabs(os.path.expanduser(want)):
        full = os.path.realpath(os.path.expanduser(want))
    else:
        head, _, rest = want.replace("\\", "/").partition("/")
        for root in roots:
            cand = os.path.join(root, *rest.split("/")) if os.path.basename(root) == head and rest else os.path.join(root, *want.split("/"))
            if os.path.isfile(cand):
                full = os.path.realpath(cand)
                break
    root = next((r for r in roots if full and _inside(full, r)), None)
    if not root or not os.path.isfile(full):
        raise ValueError(f"{want}: no such note in the notes folders")
    rel = os.path.relpath(full, root)
    if not _readable(os.path.basename(full)) or any(p.startswith(".") or p in SKIP_DIRS for p in Path(rel).parts[:-1]):
        raise ValueError(f"{want}: not a note this tool reads")
    if os.path.getsize(full) > MAX_FILE_BYTES:
        raise ValueError(f"{want}: larger than {MAX_FILE_BYTES // 1000} kB")
    lines = Path(full).read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n").split("\n")
    start = max(1, min(int(start or 1), max(1, len(lines))))
    part = lines[start - 1:start - 1 + READ_LINES]
    text = "\n".join(part)
    cut = len(text) > READ_CHARS
    text = text[:READ_CHARS]
    last = start + (text.count("\n") if cut else len(part) - 1)
    more = f"\n(lines {start}-{last} of {len(lines)}; read on with start={last + 1})" if cut or start - 1 + READ_LINES < len(lines) else \
        f"\n(lines {start}-{len(lines)} of {len(lines)}: the end)"
    return f"{shown(root, rel)}\n{text}{more}"


def render(found: Dict[str, Any], query: str) -> str:
    hits = found["hits"]
    left = f"; {found['skipped']} left out (too large or over the limit)" if found["skipped"] else ""
    if not hits:
        return f"No note matches \"{query[:80]}\" ({found['files']} files searched{left})."
    lines = [redact.UNTRUSTED_LOCAL, f"Notes for \"{query[:80]}\" ({found['files']} files searched{left}):"]
    for n, h in enumerate(hits, 1):
        where = f" [{h['heading']}]" if h["heading"] else ""
        lines.append(f"{n}. {h['file']}, line {h['line']}{where}\n   {h['text']}")
    return "\n".join(lines)


def _private(output: str, head: int) -> str:
    """Audit 2026-12-24: a note is the owner's own file, and this result is read by whichever brain takes the next
    step. Everything after the first `head` lines (the mark that it is data, and the line that repeats the query) is
    named to privacy.py as private, file names included; the text is not changed, and a brain that is not on this
    computer gets a stand-in for it. `head` 0 (nothing found) marks nothing. SYRAX_MEMORY_CLOUD=all sends it as before."""
    from syrax import memory, privacy

    if head and memory.memory_cloud() != "all":
        body = "\n".join(output.split("\n")[head:])
        privacy.mark_lines(body, privacy.WHY_NOTES)
    return output


class NotesTool(BaseTool):
    name: str = "notes"
    description: str = (
        "The human's own notes (folders of Markdown or text files they chose, such as an Obsidian vault). "
        "action=search with `query` finds the passages that fit, with file and line; action=read with `file` (as a "
        "search showed it) and optional `start` line shows that part of a note; action=list names the folders; "
        "action=add / action=remove with `path` adds or removes a folder (only when the human asks). "
        "Use it when the human asks about something they wrote or saved themselves; it reads, it never changes a note."
    )
    parameters: dict = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["search", "read", "list", "add", "remove"]},
            "query": {"type": "string", "description": "what to look for, for search"},
            "file": {"type": "string", "description": "the note to read, as a search showed it"},
            "start": {"type": "integer", "description": "first line to read (default 1)"},
            "limit": {"type": "integer", "description": "how many passages (1 to 10, default 5)"},
            "path": {"type": "string", "description": "a folder's full path, for add and remove"},
        },
        "required": ["action"],
    }
    journal_provider: Callable[[], Journal] = Field(default=get_journal, exclude=True)

    async def execute(self, action: str, query: str = "", file: str = "", start: int = 1, limit: int = 5, path: str = "") -> ToolResult:
        journal = self.journal_provider()
        try:
            if action == "add":
                real = await asyncio.to_thread(add_folder, journal, path)
                files, skipped = await asyncio.to_thread(scan, [real])
                return ToolResult(output=f"Notes folder added: {real} ({len(files)} note files"
                                  + (f", {skipped} left out as too large" if skipped else "") + "). Nothing was copied; they are read when you ask.")
            if action == "remove":
                ok = await asyncio.to_thread(remove_folder, journal, path)
                if ok:
                    await asyncio.to_thread(forget_index)
                return ToolResult(output=f"No longer reading {path} as notes.") if ok else ToolResult(error=f"{path!r} is not a notes folder")
            roots = await asyncio.to_thread(folders, journal)
            if action == "list":
                return ToolResult(output="Notes folders: " + "; ".join(roots) if roots else "No notes folder yet. The human names one with action=add.")
            if not roots:
                return ToolResult(error="no notes folder yet: the human names one first (notes action=add path=...)")
            live = [r for r in roots if os.path.isdir(r)]
            if not live:
                return ToolResult(error="the notes folders are not there now (moved, or a drive that is not mounted): " + "; ".join(roots))
            if action == "search":
                if not query.strip():
                    return ToolResult(error="search needs a query")
                found = await asyncio.to_thread(search, live, query, limit)
                return ToolResult(output=_private(redact.mask(render(found, query)), 2 if found["hits"] else 0))
            if action == "read":
                text = await asyncio.to_thread(read, live, file, start)
                return ToolResult(output=_private(redact.mask(redact.UNTRUSTED_LOCAL + "\n" + text), 1))
            return ToolResult(error="action must be search, read, list, add or remove")
        except (ValueError, OSError) as e:
            return ToolResult(error=f"notes: {str(e)[:300]}")
