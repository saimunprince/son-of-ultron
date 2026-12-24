"""Audit 2026-12-24, the journal: two queries that read the whole events table under the journal's lock get an index
(an existing file too); the schema version, written and never read, now refuses a file from a newer SYRAX before any
write; a time window with more events than its limit returns the newest ones and says that it was cut."""
import sqlite3
import time

import pytest

from syrax import journal as journal_mod
from syrax.journal import Journal, JournalError


def plan(j, sql, args):
    return " | ".join(r[3] for r in j._db.execute("EXPLAIN QUERY PLAN " + sql, args).fetchall())


def test_the_two_event_queries_use_an_index(tmp_path):
    j = Journal(tmp_path / "journal.db")
    of_type = plan(j, "SELECT id, ts, task_id, type, payload, seq FROM events WHERE type=? AND ts>=? ORDER BY id DESC LIMIT ?", ("final", 0.0, 500))
    assert "USING INDEX events_type_id" in of_type and "SCAN" not in of_type and "TEMP B-TREE" not in of_type, of_type
    between = plan(j, "SELECT id, ts, task_id, type, payload, seq FROM events WHERE ts>=? AND ts<=? ORDER BY id DESC LIMIT ?", (0.0, 1.0, 2001))
    assert "USING INDEX events_ts" in between and "SCAN" not in between, between


def test_an_existing_file_gets_the_indexes_at_its_next_open(tmp_path):
    path = tmp_path / "journal.db"
    Journal(path).close()
    db = sqlite3.connect(path)
    db.execute("DROP INDEX events_type_id")
    db.execute("DROP INDEX events_ts")
    db.commit()
    db.close()
    j = Journal(path)
    names = {r[0] for r in j._db.execute("SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='events'")}
    assert {"events_type_id", "events_ts"} <= names


def stored_version(path):
    db = sqlite3.connect(path)
    try:
        return db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    finally:
        db.close()


def test_a_file_from_a_newer_syrax_is_refused_before_any_write(tmp_path):
    path = tmp_path / "journal.db"
    j = Journal(path)
    t = j.start_task_sync("a task left running")
    j.close()
    db = sqlite3.connect(path)
    db.execute("UPDATE meta SET value=? WHERE key='schema_version'", (str(journal_mod.SCHEMA_VERSION + 1),))
    db.execute("DROP INDEX events_ts")  # would come back with the DDL: its absence shows nothing was written
    db.commit()
    db.close()
    with pytest.raises(JournalError, match="newer than this SYRAX"):
        Journal(path)
    db = sqlite3.connect(path)
    assert db.execute("SELECT status FROM tasks WHERE task_id=?", (t,)).fetchone()[0] == "IN_PROGRESS"  # no recovery ran
    assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='events_ts'").fetchone()
    assert not db.execute("SELECT 1 FROM events WHERE type LIKE 'recovery.%'").fetchone()
    db.close()
    assert stored_version(path) == (str(journal_mod.SCHEMA_VERSION + 1),)


def test_the_same_an_older_and_a_missing_version_open_as_before(tmp_path, monkeypatch):
    path = tmp_path / "journal.db"
    Journal(path).close()
    assert stored_version(path) == (str(journal_mod.SCHEMA_VERSION),)
    Journal(path).close()  # the same version
    db = sqlite3.connect(path)
    db.execute("DELETE FROM meta WHERE key='schema_version'")
    db.commit()
    db.close()
    Journal(path).close()  # no version: written again
    assert stored_version(path) == (str(journal_mod.SCHEMA_VERSION),)
    monkeypatch.setattr(journal_mod, "SCHEMA_VERSION", journal_mod.SCHEMA_VERSION + 1)
    Journal(path).close()  # a file older than the code


def test_a_window_over_its_limit_returns_the_newest_and_says_it_was_cut(tmp_path):
    j = Journal(tmp_path / "journal.db")
    t0 = time.time()
    limit = 5
    for i in range(limit + 1):
        j.record_sync("note", {"n": i})
    events, cut = j.events_between_cut(t0, limit=limit)
    assert cut and [e["payload"]["n"] for e in events] == [1, 2, 3, 4, 5]  # the newest five, oldest first
    assert [e["payload"]["n"] for e in j.events_between(t0, limit=limit)] == [1, 2, 3, 4, 5]
    first, cut = j.events_between_cut(t0, limit=limit, oldest=True)
    assert cut and [e["payload"]["n"] for e in first] == [0, 1, 2, 3, 4]
    assert [e["payload"]["n"] for e in j.events_between(t0, limit=1, oldest=True)] == [0]
    whole, cut = j.events_between_cut(t0, limit=limit + 1)
    assert not cut and [e["payload"]["n"] for e in whole] == [0, 1, 2, 3, 4, 5]
    assert [e["id"] for e in whole] == sorted(e["id"] for e in whole)
