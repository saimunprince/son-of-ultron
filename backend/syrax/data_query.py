"""data_query: ask questions of a CSV/TSV or SQLite file with read-only SQL, or profile its data quality.

EVOLUTION_PLAN directions 225 (database reasoning) and 246 (data-quality assessment): SYRAX could read only its own
journal with SQL; a human's spreadsheet export or database meant guessing through python_execute. A CSV/TSV is loaded
into an in-memory SQLite table named `data`; a SQLite file opens read-only (mode=ro). One SELECT/WITH runs, at most
MAX_ROWS rows come back. Without sql the file is profiled: rows, per column the guessed type, empty cells, distinct
values, min and max, and duplicate rows. SYRAX's own config folder (journal) and its
secrets folder (keys, tokens, backups) are never read here.

Audit 2026-12-24: a query had no time limit (journal_query has had one since 2026-12-15: a model-written correlated
subquery ran 72 s there), so a cross join over a large export ran until the task's deadline. A query is stopped
after MAX_QUERY_S and a profile after MAX_PROFILE_S, by SQLite's progress handler, and the error says how to narrow
it. Loading and querying run in a worker thread (`asyncio.to_thread` in `execute`), so the event loop is never
held; a load is bounded by MAX_BYTES and MAX_LOAD_ROWS."""

from __future__ import annotations

import csv
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, List, Optional

from app.tool.base import BaseTool, ToolResult

MAX_ROWS = 50
MAX_CELL = 200
MAX_LOAD_ROWS = 200_000
MAX_BYTES = 100 * 2**20
MAX_QUERY_S = 5.0  # as journal_query.MAX_QUERY_S
MAX_PROFILE_S = 20.0  # a profile is a handful of full scans per column
_READ_ONLY = re.compile(r"^\s*(select|with)\b", re.I)
_FORBIDDEN = re.compile(r"\b(insert|update|delete|replace|drop|alter|create|attach|detach|pragma|vacuum|reindex)\b", re.I)


def _sealed(path: Path) -> bool:
    """The config folder, and the secrets folder (audit 2026-12-24: the keys, tokens and backups moved to
    paths.secrets_dir() on 2026-12-01 and this check still named only the config folder, so brains.json or a backup
    of the journal could be read here). Symlinks are resolved on both sides; a path that cannot be resolved is sealed."""
    from syrax import paths
    from syrax.journal import BACKEND_ROOT

    try:
        real = path.resolve()
        return any(real.is_relative_to(Path(d).resolve()) for d in (BACKEND_ROOT / "config", paths.secrets_dir()))
    except (OSError, ValueError, RuntimeError):
        return True


def _column(name: str, seen: set) -> str:
    base = re.sub(r"\W+", "_", name.strip()).strip("_") or "col"
    if base[0].isdigit():
        base = "c_" + base
    out, n = base, 2
    while out.lower() in seen:
        out, n = f"{base}_{n}", n + 1
    seen.add(out.lower())
    return out


def open_data(path: str) -> sqlite3.Connection:
    """A read-only connection: the SQLite file itself, or a CSV/TSV loaded into table `data`."""
    p = Path(path).expanduser()
    if not p.is_file():
        raise ValueError(f"no file at {p}")
    if _sealed(p):
        raise ValueError("SYRAX's own config folder and its secrets folder (keys, tokens, backups, journal) are never read with data_query")
    if p.stat().st_size > MAX_BYTES:
        raise ValueError(f"{p.name} is larger than {MAX_BYTES // 2**20} MB")
    with open(p, "rb") as f:
        head = f.read(16)
    if head.startswith(b"SQLite format 3"):
        return sqlite3.connect(f"file:{p.resolve().as_posix()}?mode=ro", uri=True)
    with open(p, newline="", encoding="utf-8-sig", errors="replace") as f:
        sample = f.read(65536)
        f.seek(0)
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        except csv.Error:
            dialect = csv.excel_tab if p.suffix.lower() == ".tsv" else csv.excel
        rows = csv.reader(f, dialect)
        header = next(rows, None)
        if not header:
            raise ValueError(f"{p.name} is empty or not a CSV/TSV")
        seen: set = set()
        cols = [_column(h, seen) for h in header]
        batch = []
        for i, r in enumerate(rows):
            if i >= MAX_LOAD_ROWS:
                break
            r = (r + [""] * len(cols))[: len(cols)]
            batch.append([v if v != "" else None for v in r])
        # Live 2026-11-06: every column was untyped text, so ORDER BY temp put 18 before 31 before 4 and "the coldest
        # city" came out wrong. A column whose every value is a number is stored as one.
        kinds = [_sql_type([row[k] for row in batch if row[k] is not None]) for k in range(len(cols))]
        db = sqlite3.connect(":memory:")
        db.execute(f"CREATE TABLE data ({', '.join(f'[{c}] {t}' for c, t in zip(cols, kinds))})")
        db.executemany(f"INSERT INTO data VALUES ({', '.join('?' * len(cols))})", batch)
        db.commit()
        return db


def _bound(db: sqlite3.Connection, limit_s: float) -> None:
    """Stop whatever runs on this connection once `limit_s` has passed (SQLite asks the handler every 20000 steps;
    a non-zero answer interrupts the statement, which raises OperationalError "interrupted")."""
    deadline = time.monotonic() + limit_s
    db.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 20000)


def _stopped(e: sqlite3.OperationalError, limit_s: float, what: str) -> ValueError:
    if "interrupt" not in str(e).lower():
        raise e
    return ValueError(f"the {what} ran longer than {limit_s:g} s and was stopped: add a WHERE or a LIMIT, select fewer columns, "
                      "and avoid a join with no condition or a subquery that runs once per row")


def query(path: str, sql: str, limit_s: Optional[float] = None) -> str:
    sql = (sql or "").strip().rstrip(";")
    if not _READ_ONLY.match(sql) or _FORBIDDEN.search(sql) or ";" in sql:
        raise ValueError("only one read-only SELECT/WITH statement")
    db = open_data(path)
    limit_s = MAX_QUERY_S if limit_s is None else limit_s
    try:
        _bound(db, limit_s)
        cur = db.execute(sql)
        names = [d[0] for d in cur.description or []]
        rows = cur.fetchmany(MAX_ROWS + 1)
    except sqlite3.OperationalError as e:
        raise _stopped(e, limit_s, "query") from None
    finally:
        db.close()
    more = len(rows) > MAX_ROWS
    lines = [" | ".join(names)] + [" | ".join(str(v)[:MAX_CELL] for v in r) for r in rows[:MAX_ROWS]]
    return "\n".join(lines) + (f"\n(first {MAX_ROWS} rows shown)" if more else f"\n({len(rows)} row(s))")


def _sql_type(values: List[str]) -> str:
    """INTEGER or REAL for a column of numbers, else TEXT. A number with a leading zero (a postcode, a phone number,
    an id like 007) keeps the column text, so the zero is not lost."""
    vals = [v.strip() for v in values]
    if not vals or any(len(v) > 1 and v.lstrip("+-").startswith("0") and not v.lstrip("+-").startswith("0.") for v in vals):
        return "TEXT"
    kind = _type_of(vals)
    return {"integer": "INTEGER", "number": "REAL"}.get(kind, "TEXT")


def _type_of(values: List[str]) -> str:
    def all_match(fn) -> bool:
        try:
            for v in values:
                fn(v)
            return True
        except ValueError:
            return False

    if not values:
        return "empty"
    if all_match(int):
        return "integer"
    if all_match(float):
        return "number"
    if all(re.match(r"^\d{4}-\d\d-\d\d", v) for v in values):
        return "date"
    return "text"


def profile(path: str, limit_s: Optional[float] = None) -> str:
    """The data-quality report of the file's first table (`data` for a CSV)."""
    db = open_data(path)
    limit_s = MAX_PROFILE_S if limit_s is None else limit_s
    try:
        _bound(db, limit_s)
        table = db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchone()
        if not table:
            raise ValueError("no table in this file")
        t = table[0]
        cols = [r[1] for r in db.execute(f"PRAGMA table_info([{t}])")]
        n = db.execute(f"SELECT COUNT(*) FROM [{t}]").fetchone()[0]
        dup = db.execute(f"SELECT COALESCE(SUM(c - 1), 0) FROM (SELECT COUNT(*) c FROM [{t}] GROUP BY {', '.join(f'[{c}]' for c in cols)})").fetchone()[0]
        lines = [f"PROFILE of {Path(path).name}: table {t}, {n} rows, {len(cols)} columns, {dup} duplicate row(s)"]
        for c in cols:
            empty = db.execute(f"SELECT COUNT(*) FROM [{t}] WHERE [{c}] IS NULL OR TRIM(CAST([{c}] AS TEXT)) = ''").fetchone()[0]
            distinct = db.execute(f"SELECT COUNT(DISTINCT [{c}]) FROM [{t}]").fetchone()[0]
            values = [str(r[0]) for r in db.execute(f"SELECT [{c}] FROM [{t}] WHERE [{c}] IS NOT NULL LIMIT 1000")]
            kind = _type_of([v for v in values if v.strip()])
            span = ""
            if kind in ("integer", "number"):
                lo, hi = db.execute(f"SELECT MIN(CAST([{c}] AS REAL)), MAX(CAST([{c}] AS REAL)) FROM [{t}] WHERE TRIM(CAST([{c}] AS TEXT)) != ''").fetchone()
                span = f", min {lo:g}, max {hi:g}"
            lines.append(f"- {c}: {kind}, {empty} empty ({(100 * empty / n if n else 0):.0f}%), {distinct} distinct{span}")
    except sqlite3.OperationalError as e:
        raise _stopped(e, limit_s, "profile") from None
    finally:
        db.close()
    return "\n".join(lines)


class DataQueryTool(BaseTool):
    name: str = "data_query"
    description: str = (
        "Read a CSV/TSV or SQLite file: without sql, a data-quality profile (rows, column types, empty cells, distinct "
        "values, min/max, duplicate rows); with sql, one read-only SELECT (at most 50 rows). A CSV is the table `data`; "
        "column names are its header with spaces turned into _. "
        # Audit 2026-12-24 (manual text only): the profile types a column after trimming each cell (" 2" is an
        # integer) and shows no cell, so stray spaces and symbols stay hidden. Quality runs #23, #37, #57 and #63 read
        # three profiles, wrote the join from them and lost every row keyed "p3 " without a word. The sentence starts
        # with "Never" so that a compact manual keeps it (slim.limits).
        "Never write a join or a sum in code from the profile alone: it shows no cell and hides stray spaces and "
        "symbols inside cells, so print real rows with repr() first."
    )
    parameters: dict = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Absolute path of the .csv, .tsv, .sqlite or .db file."},
            "sql": {"type": "string", "description": "One SELECT/WITH statement; leave out for the profile."},
        },
        "required": ["path"],
    }

    async def execute(self, path: str = "", sql: str = "", **_: Any) -> ToolResult:
        import asyncio

        try:
            out = await asyncio.to_thread(query if (sql or "").strip() else profile, path, *([sql] if (sql or "").strip() else []))
            return ToolResult(output=out)
        except (ValueError, sqlite3.Error, OSError) as e:
            return ToolResult(error=f"data_query: {e}")
