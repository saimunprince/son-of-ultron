"""Audit 2026-12-24: data_query opened any file the server's process can read, for every task kind. Its sealed check
named only backend/config (the keys and backups moved to the secrets folder on 2026-12-01), and the permission gate saw
no target for it, so neither the secrets rule nor own work's reach applied."""
import asyncio
import os
import sqlite3

import pytest

from syrax import data_query
from syrax import permissions as P

HOME = os.path.expanduser("~")


def verdict(name, args, kind, goal="do the work"):
    d = P.classify(name, args)
    return d, P.decide(d, kind, goal)


@pytest.fixture
def secrets(tmp_path, monkeypatch):
    folder = tmp_path / "syrax-secrets"
    (folder / "backups").mkdir(parents=True)
    db = sqlite3.connect(folder / "backups" / "journal.db")
    db.execute("CREATE TABLE events (payload TEXT)")
    db.execute("INSERT INTO events VALUES ('a private line')")
    db.commit()
    db.close()
    (folder / "keys.csv").write_text("name,key\ngroq,gsk_live\n", encoding="utf-8")
    monkeypatch.setenv("SYRAX_SECRETS_DIR", str(folder))
    return folder


def test_own_work_reads_no_home_file_and_no_secret_with_data_query(secrets):
    for kind in ("autonomous", "eval"):
        d, v = verdict("data_query", {"path": os.path.join(HOME, ".ssh", "x")}, kind)
        assert d.targets and v.action == "refuse", kind
        _, v = verdict("data_query", {"path": "~/.ssh/x"}, kind)
        assert v.action == "refuse", kind
        _, v = verdict("data_query", {"path": str(secrets / "backups" / "journal.db"), "sql": "SELECT * FROM events"}, kind)
        assert v.action == "refuse", kind


def test_own_work_cannot_leave_its_roots_with_a_relative_path(secrets, monkeypatch):
    monkeypatch.chdir(HOME)
    _, v = verdict("data_query", {"path": os.path.join(".ssh", "x")}, "autonomous")
    assert v.action == "refuse"


def test_own_work_still_reads_a_file_in_the_temp_folder(tmp_path, secrets):
    table = tmp_path / "prices.csv"
    table.write_text("item,price\ntea,4\n", encoding="utf-8")
    for kind in ("autonomous", "eval"):
        _, v = verdict("data_query", {"path": str(table)}, kind)
        assert v.action == "allow", kind


def test_a_conversation_reads_its_csv_but_not_the_secrets_folder(tmp_path, secrets):
    table = tmp_path / "prices.csv"
    table.write_text("item,price\ntea,4\n", encoding="utf-8")
    _, v = verdict("data_query", {"path": str(table)}, "conversation")
    assert v.action == "allow"
    _, v = verdict("data_query", {"path": os.path.join(HOME, "Documents", "sales.csv")}, "conversation")
    assert v.action == "allow"
    _, v = verdict("data_query", {"path": str(secrets / "keys.csv")}, "conversation", goal=f"read {secrets / 'keys.csv'}")
    assert v.action == "refuse" and "secrets folder" in v.reason


def test_the_tool_itself_refuses_the_secrets_folder(tmp_path, secrets):
    run = lambda **a: asyncio.new_event_loop().run_until_complete(data_query.DataQueryTool().execute(**a))
    for args in ({"path": str(secrets / "keys.csv")},
                 {"path": str(secrets / "backups" / "journal.db"), "sql": "SELECT payload FROM events"}):
        out = run(**args)
        assert out.error and "secrets folder" in out.error and "gsk_live" not in str(out) and "private line" not in str(out)
    link = tmp_path / "innocent.csv"
    try:
        link.symlink_to(secrets / "keys.csv")
    except OSError:
        return  # no symlinks on this host (Windows without the privilege)
    out = run(path=str(link))
    assert out.error and "gsk_live" not in str(out)
