"""2026-12-20: the self-model's memory and goals sections, its measured network field, and the ledger's count of human
corrections. Each is read from the journal (or measured); nothing is estimated."""

import json
import time

import pytest

from syrax import journal as jmod
from syrax import rise, selfmodel, server
from syrax.journal import Journal
from syrax.selfmodel import SECTIONS, SelfModel

DAY = 86400


@pytest.fixture
def j(tmp_path):
    journal = Journal(tmp_path / "j.db")
    yield journal
    journal.close()


def know(j, claim, kind="human", tags=(), **kw):
    if kind != "human":
        kw.setdefault("source_url", "https://example.org/a")  # everything but the human's word needs a source
    return j.add_knowledge_sync(claim, kind, confidence=0.9, basis="test", tags=list(tags), **kw)["id"]


def test_memory_is_counted_from_the_knowledge_rows(j, monkeypatch):
    now = time.time()
    monkeypatch.setattr(jmod, "_now", lambda: now - 40 * DAY)
    old = know(j, "The owner drinks tea.", tags=["type:preference"])
    stale = know(j, "The kettle is blue.")
    monkeypatch.setattr(jmod, "_now", lambda: now - 2 * DAY)
    a = know(j, "Water boils at 100 C at sea level.", kind="conclusion")
    b = know(j, "Water boils at 90 C at sea level.", kind="conclusion")
    rule = know(j, "Always answer briefly.", tags=["type:rule"])
    monkeypatch.setattr(jmod, "_now", lambda: now)
    j.knowledge_search("tea")  # reading a row back is a use of it
    j.dispute_knowledge_sync([a, b], "they contradict")
    j.supersede_knowledge_sync([b], a, "measured")
    m = SelfModel(j).memory()
    assert m["total"] == 5
    assert m["by_status"] == {"ACTIVE": 4, "DISPUTED": 0, "SUPERSEDED": 1}
    assert m["by_type"] == {"fact": 2, "preference": 1, "rule": 1} and m["by_kind"] == {"conclusion": 1, "human": 3}
    assert m["unused"] == {"days": 30.0, "count": 1}  # the kettle: 40 days old and never read back; the tea was read today
    assert m["never_used"] == 3
    assert "claim" not in json.dumps(m) and "kettle" not in json.dumps(m)  # counts, no fact's text
    assert SelfModel(j).memory(unused_days=1)["unused"]["count"] == 3
    assert old and stale and rule


def test_a_disputed_row_is_counted_as_disputed(j):
    a, b = know(j, "The cat is black.", kind="conclusion"), know(j, "The cat is white.", kind="conclusion")
    j.dispute_knowledge_sync([a, b], "they contradict")
    assert SelfModel(j).memory()["by_status"] == {"ACTIVE": 0, "DISPUTED": 2, "SUPERSEDED": 0}


def test_an_empty_journal_has_an_empty_memory_and_no_goals(j):
    m = SelfModel(j)
    assert m.memory() == {"total": 0, "by_status": {"ACTIVE": 0, "DISPUTED": 0, "SUPERSEDED": 0}, "by_kind": {}, "by_type": {},
                          "never_used": 0, "unused": {"days": 30.0, "count": 0}}
    g = m.goals()
    assert g == {"counts": {"OPEN": 0, "ACTIVE": 0, "DONE": 0, "BLOCKED": 0, "DROPPED": 0}, "open": [], "blocked": [], "running_task": None}


def test_goals_name_what_holds_each_objective(j):
    first = j.add_objective_sync("fix the parser", None, 2, "human", None)
    waiting = j.add_objective_sync("release the parser fix", None, 3, "human", None, dependencies=[first["id"]])
    stuck = j.add_objective_sync("prove the kettle bug", None, 3, "radar", None)
    j.update_objective_sync(stuck["id"], status="BLOCKED", progress={"lesson": "no proven repro yet: the skill file is protected"},
                            next_action="needs a different strategy or a human")
    bare = j.add_objective_sync("tidy the logs", None, 4, "radar", None)
    j.update_objective_sync(bare["id"], status="BLOCKED")
    done = j.add_objective_sync("say hi", None, 3, "human", None)
    j.update_objective_sync(done["id"], status="DONE")
    m = SelfModel(j)
    m.running_provider = lambda: {"task_id": "t1", "goal": "fix the parser", "step": 3}
    g = m.goals()
    assert g["counts"] == {"OPEN": 2, "ACTIVE": 0, "DONE": 1, "BLOCKED": 2, "DROPPED": 0}
    opened = {o["id"]: o for o in g["open"]}
    assert opened[first["id"]]["blocked_by"] is None
    assert opened[waiting["id"]]["blocked_by"] == f"waits for objective #{first['id']}"
    blocked = {o["id"]: o for o in g["blocked"]}
    assert blocked[stuck["id"]]["blocked_by"] == "no proven repro yet: the skill file is protected"
    assert blocked[bare["id"]]["blocked_by"] is None  # the journal gives no reason: none is made up
    assert g["running_task"]["goal"] == "fix the parser"
    j.update_objective_sync(first["id"], status="DONE")
    assert {o["id"]: o for o in SelfModel(j).goals()["open"]}[waiting["id"]]["blocked_by"] is None


def test_the_sections_are_served_and_the_full_snapshot_keeps_its_shape(j):
    m = SelfModel(j)
    assert {"memory", "goals"} <= set(SECTIONS) <= set(SECTIONS)
    assert set(m.snapshot("memory")) == {"memory"} and set(m.snapshot("goals")) == {"goals"}
    s = m.snapshot("summary")
    assert s["memory"]["total"] == 0 and "running_task" not in s["goals"] and "network" in s["runtime"] and "disk_gb" in s["runtime"]
    # audit 2026-12-24: both were open to anyone on the machine; no section of /self is now (test_audit_1224_auth)
    assert not {"memory", "goals"} & set(server.SELF_OPEN_SECTIONS) and not server.SELF_OPEN_SECTIONS
    json.dumps(s, default=str)


def test_the_network_field_is_measured_or_null(monkeypatch):
    assert selfmodel.network()["online"] is None and "not measured" in selfmodel.network()["how"]  # the suite's switch (conftest)
    assert selfmodel.network(now=100.0, reach=lambda url: True) == {"online": True, "checked": 100.0, "how": "a connection to 1 public host(s): reached"}
    assert selfmodel.network(reach=lambda url: False)["online"] is False
    assert selfmodel.network(reach=lambda url: None)["online"] is None
    seen = iter([False, None])
    assert selfmodel.network(reach=lambda url: next(seen))["online"] is None  # one host could not be measured: not "offline"

    def broken(url):
        raise RuntimeError("boom")

    assert selfmodel.network(reach=broken)["online"] is None


def test_the_network_reading_is_kept_for_a_while_and_obeys_the_public_address_rule(monkeypatch):
    from syrax import netsafe

    monkeypatch.setenv("SYRAX_NET_CHECK", "1")
    monkeypatch.setattr(selfmodel, "_network", {})
    calls = []
    monkeypatch.setattr(selfmodel, "_reach", lambda url: calls.append(url) or True)
    first = selfmodel.network(now=1000.0)
    again = selfmodel.network(now=1000.0 + selfmodel.NETWORK_TTL_S - 1)
    assert first["online"] is True and again == first and len(calls) == 1
    selfmodel.network(now=1000.0 + selfmodel.NETWORK_TTL_S + 1)
    assert len(calls) == 2
    monkeypatch.undo()

    def private(url, resolver=None):
        raise netsafe.Refused("the host example.com is on this machine or a private network; only public hosts are fetched")

    def unresolved(url, resolver=None):
        raise netsafe.Refused("the host example.com could not be resolved")

    monkeypatch.setattr(netsafe, "check_public", private)
    assert selfmodel._reach("https://example.com/") is None  # no connection is opened to a private answer
    monkeypatch.setattr(netsafe, "check_public", unresolved)
    assert selfmodel._reach("https://example.com/") is False


def test_runtime_carries_the_network_field(j):
    assert SelfModel(j).runtime()["network"] == {"online": None, "checked": None, "how": "not measured (SYRAX_NET_CHECK=0)"}


def test_the_ledger_counts_the_times_the_human_put_syrax_right(tmp_path, monkeypatch):
    now = time.time()
    j = Journal(tmp_path / "j.db")

    def at(ts):
        monkeypatch.setattr(jmod, "_now", lambda: ts)

    def request(goal, tool=None):
        t = j.start_task_sync(goal, kind="conversation")
        if tool:
            j.record_sync("tool.started", {"id": "u", "name": tool, "args": {}}, task_id=t)
        j.record_sync("final", {"text": "done"}, task_id=t)
        j.record_sync("task.completed", {"status": "SUCCESS", "result": "done"}, task_id=t)
        return t

    at(now - 2 * DAY)
    k = know(j, "The owner lives in Dhaka.")
    j.update_knowledge_claim_sync(k, "The owner lives in Sylhet.", basis="human corrected (UI)")
    request("rename the report to final.txt")
    at(now - 2 * DAY + 60)
    request("it didn't work")
    at(now - 2 * DAY + 3600)
    request("move the photos to the album folder")
    at(now - 2 * DAY + 3660)
    request("undo that", tool="undo")
    at(now - 2 * DAY + 7200)
    request("what time is it")
    at(now)
    j.close()
    import sqlite3

    c = sqlite3.connect(str(tmp_path / "j.db"))
    value, how = rise.human_corrections(c, now - 7 * DAY, now)
    assert how == "1 memories rewritten, 1 requests disputed, 1 undone" and value == 3.0
    assert rise.human_corrections(c, now - 30 * DAY, now - 7 * DAY)[0] == 0.0
    c.close()
    assert any(m.id == "human_corrections" and m.better == "lower" for m in rise.METRICS)
