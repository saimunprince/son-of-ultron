"""Audit 2026-12-15: recall finds a fact by meaning (meaning.py, a local embedding model); the weekly publish waits
for a quiet moment (ledger.human_quiet)."""

import asyncio
import time

from syrax import ledger, meaning
from syrax.journal import Journal
from syrax.memory import MemoryStore, RecallTool

VEC = {"editor": [1.0, 0.0, 0.0], "code": [0.9, 0.2, 0.0], "dhaka": [0.0, 1.0, 0.0], "tea": [0.0, 0.0, 1.0]}


def fake_post(texts):
    out = []
    for t in texts:
        low = t.lower()
        out.append(next((v for k, v in VEC.items() if k in low), [0.3, 0.3, 0.3]))
    return out


def test_a_fact_that_shares_no_word_is_found_by_meaning(tmp_path, monkeypatch):
    monkeypatch.setattr(meaning, "_post", fake_post)
    meaning._CACHE.clear()
    m = MemoryStore(tmp_path / "memory.json")
    m.remember("The human writes code in VS Code")
    m.remember("The human lives in Dhaka")
    assert m.recall("favourite editor") == []  # by words: nothing
    out = asyncio.run(RecallTool(store=m).execute("favourite editor"))
    assert "VS Code" in out and "Dhaka" not in out


def test_without_the_model_recall_works_by_words(tmp_path, monkeypatch):
    def down(texts):
        raise OSError("connection refused")

    monkeypatch.setattr(meaning, "_post", down)
    meaning._CACHE.clear()
    m = MemoryStore(tmp_path / "memory.json")
    m.remember("The human lives in Dhaka")
    assert "Dhaka" in asyncio.run(RecallTool(store=m).execute("Dhaka"))
    assert asyncio.run(RecallTool(store=m).execute("favourite editor")) == "No matching memories."
    monkeypatch.setattr(meaning, "_post", meaning._real_post)
    assert meaning.embed(["x"]) is None  # the suite never calls a model


def test_vectors_are_cached_and_the_switch_turns_it_off(monkeypatch):
    calls = []
    monkeypatch.setattr(meaning, "_post", lambda texts: calls.append(len(texts)) or fake_post(texts))
    meaning._CACHE.clear()
    facts = [{"id": "1", "text": "likes tea"}, {"id": "2", "text": "editor is vim"}]
    assert [f["id"] for f in meaning.rank("which editor", facts)] == ["2"]
    assert meaning.rank("which editor", facts) and calls == [3]
    monkeypatch.setenv("SYRAX_MEANING", "0")
    assert meaning.rank("which editor", facts) == []


def test_the_publish_waits_for_a_quiet_moment(tmp_path):
    j = Journal(tmp_path / "j.db")
    assert ledger.human_quiet(j) is True  # nobody ever asked
    j.start_task_sync("a question", kind="conversation")
    assert ledger.human_quiet(j) is False
    assert ledger.human_quiet(j, now=time.time() + 1000) is True
    j2 = Journal(tmp_path / "k.db")
    j2.start_task_sync("own work", kind="autonomous")
    assert ledger.human_quiet(j2) is True
