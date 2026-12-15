"""Audit 2026-12-15, reliability: a journal query cannot hold the server, the documents publish weekly, and two failed
pushes in a row tell the human."""
import asyncio
import importlib
import threading
import time

import pytest

from syrax import journal_query, ledger
from syrax.devloop import DevLoop
from syrax.journal import Journal


def test_a_long_query_is_stopped_and_says_how_to_narrow_it(tmp_path):
    j = Journal(tmp_path / "j.db")
    endless = "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c) SELECT count(*) FROM c"
    started = time.monotonic()
    with pytest.raises(ValueError, match="was stopped"):
        journal_query.run_query(endless, path=j.path, limit_s=0.3)
    assert time.monotonic() - started < 5
    assert journal_query.run_query("SELECT 1 AS one", path=j.path) == '1 row(s)\n{"one": 1}'


def test_the_tool_runs_its_query_off_the_event_loop(tmp_path, monkeypatch):
    seen = {}

    def fake(sql, path=None, limit_s=None):
        seen["thread"] = threading.current_thread()
        return "0 rows"

    monkeypatch.setattr(journal_query, "run_query", fake)
    out = asyncio.run(journal_query.JournalQueryTool().execute(sql="SELECT 1"))
    assert out.output == "0 rows" and seen["thread"] is not threading.main_thread()


def test_documents_publish_weekly_unless_set(monkeypatch):
    monkeypatch.delenv("SYRAX_PUBLISH_EVERY_H", raising=False)
    assert ledger._every_s() == 7 * 86400
    monkeypatch.setenv("SYRAX_PUBLISH_EVERY_H", "24")
    assert ledger._every_s() == 86400
    monkeypatch.setenv("SYRAX_PUBLISH_EVERY_H", "soon")
    assert ledger._every_s() == 7 * 86400


def test_two_failed_pushes_in_a_row_raise_an_alert(tmp_path):
    j = Journal(tmp_path / "j.db")
    dl = DevLoop(j, root=tmp_path)
    rejected = {"ok": False, "output": "! [rejected] main -> main (fetch first)"}

    async def go():
        await j.record("push.failed", rejected)
        await dl._alert_unpushed(rejected)
        assert not [e for e in j.recent_events(50) if e["type"] == "alert.raised"]
        await j.record("push.failed", rejected)
        await dl._alert_unpushed(rejected)

    asyncio.run(go())
    alerts = [e for e in j.recent_events(50) if e["type"] == "alert.raised"]
    assert len(alerts) == 1 and "git pull --rebase" in alerts[0]["payload"]["detail"]
