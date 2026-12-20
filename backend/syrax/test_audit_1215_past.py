"""Audit 2026-12-15: `recall` with past=true searches earlier conversations (pastsearch, FTS5 over the journal)."""

import asyncio

from syrax import pastsearch
from syrax.journal import Journal
from syrax.memory import MemoryStore, RecallTool


def _journal(tmp_path):
    j = Journal(tmp_path / "j.db")
    for goal, result, kind in [
        ("which database should the shop use", "PostgreSQL, because of the reporting queries.", "conversation"),
        ("plan the trip to Sylhet in March", "Three days: tea gardens, Ratargul, Jaflong.", "conversation"),
        ("what is 2 + 2", "4", "conversation"),
        ("own work about the database gate", "done", "autonomous"),
    ]:
        t = j.start_task_sync(goal, kind=kind)
        j._db.execute("UPDATE tasks SET status = 'SUCCESS', result = ? WHERE task_id = ?", (result, t))
    j._db.commit()
    return j


def test_past_conversations_are_found_by_what_was_asked_or_answered(tmp_path):
    j = _journal(tmp_path)
    hits = pastsearch.search("database for the shop", path=j.path)
    assert hits and hits[0]["asked"].startswith("which database") and "PostgreSQL" in hits[0]["answered"]
    assert all("own work" not in h["asked"] for h in hits)  # SYRAX's own work is not a conversation
    assert pastsearch.search("Ratargul", path=j.path)[0]["asked"].startswith("plan the trip")
    assert pastsearch.search("zeppelin", path=j.path) == [] and pastsearch.search("", path=j.path) == []


def test_operators_in_the_query_are_only_words(tmp_path):
    j = _journal(tmp_path)
    assert pastsearch._match('database" OR x NEAR(') == '"database" OR "OR" OR "NEAR"'
    assert pastsearch.search('trip" AND NOT (', path=j.path)[0]["asked"].startswith("plan the trip")


def test_recall_adds_past_conversations_only_when_asked_and_never_for_a_quality_case(tmp_path, monkeypatch):
    j = _journal(tmp_path)
    monkeypatch.setattr(pastsearch, "_journal_path", lambda: j.path)
    m = MemoryStore(tmp_path / "memory.json")
    plain = asyncio.run(RecallTool(store=m).execute("database"))
    assert "Past conversations" not in plain
    asked = asyncio.run(RecallTool(store=m).execute("database", past=True))
    assert pastsearch.NOTE in asked and "PostgreSQL" in asked
    case = RecallTool(store=m, origin_provider=lambda: ("eval", "t1"))
    assert "PostgreSQL" not in asyncio.run(case.execute("database", past=True))


def test_a_bengali_word_stays_whole(tmp_path):
    # 2026-12-20: \w and FTS5's default cut a Bengali word at every vowel sign; "পেঁয়াজ" became three one-letter
    # pieces, all dropped, and the search found nothing
    assert pastsearch.words("পেঁয়াজ আর চাল কিনতে হবে, ok? a_b x") == ["পেঁয়াজ", "আর", "চাল", "কিনতে", "হবে", "ok", "a_b"]
    assert pastsearch.words("…  ্্ !!") == [] and len(pastsearch.words("word " * 40)) == 12
    j = Journal(tmp_path / "bn.db")
    for goal, result in (("বাজার থেকে কী কিনতে হবে", "চাল, ডাল আর পেঁয়াজ।"), ("পেয়ারা গাছের যত্ন", "সপ্তাহে দুবার পানি।")):
        t = j.start_task_sync(goal, kind="conversation")
        j._db.execute("UPDATE tasks SET status = 'SUCCESS', result = ? WHERE task_id = ?", (result, t))
    j._db.commit()
    hits = pastsearch.search("পেঁয়াজ", path=j.path)
    assert len(hits) == 1 and hits[0]["asked"].startswith("বাজার")
    assert pastsearch.search("পেয়ারা", path=j.path)[0]["asked"].startswith("পেয়ারা")
    assert pastsearch.search("প", path=j.path) == []
