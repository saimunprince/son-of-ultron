"""Audit 2026-12-24: a step's tool calls run one after another and the checkpoint is taken after the whole step, while
tool.completed clears the in-flight operation. A call that finished (an editor insert, a desktop click, code) while the
process died during a later call of the step, or before the checkpoint, left the task RESUMABLE from a context that
does not hold it, so the model ran it again. Recovery now lists such calls, the task waits for the human's word like
any UNCERTAIN one, and the resumed model is told not to repeat them. A call that only reads changes nothing."""

import asyncio
import time

from syrax.journal import Journal
from syrax.test_bridge import (  # noqa: F401
    ORIGIN, TestClient, boot, core_mod, drain_until_idle, get_journal, recv_until, reply, script, server,
)

INSERT = {"command": "insert", "path": "/tmp/syrax-notes.md", "insert_line": 3, "new_str": "one more line"}
WROTE = [
    ("tool.started", {"id": "c1", "name": "str_replace_editor", "args": INSERT, "step": 2}),
    ("tool.completed", {"id": "c1", "name": "str_replace_editor", "ok": True, "output": "inserted", "step": 2}),
]
READING = ("tool.started", {"id": "c2", "name": "self_inspect", "args": {}, "step": 2})
READ = [
    ("tool.started", {"id": "c1", "name": "self_inspect", "args": {}, "step": 2}),
    ("tool.completed", {"id": "c1", "name": "self_inspect", "ok": True, "output": "fine", "step": 2}),
]


def crashed_after(tmp_path, events, kind="conversation", checkpoint=True):
    j = Journal(tmp_path / "journal.db", boot_id="dead-boot", recover=False)
    t = j.start_task_sync("add a line to the notes", kind=kind)
    if checkpoint:
        j.checkpoint_sync(t, "observed:self_inspect", context=[{"role": "user", "content": "add a line to the notes"}], evidence_state="SUCCESS")
        time.sleep(0.01)
    for type_, payload in events:
        j.record_sync(type_, payload, task_id=t)
    j.close()
    return t


def recovered(tmp_path, t):
    j = Journal(tmp_path / "journal.db")  # a new boot: recovery runs
    rec = next(r for r in j.recovered if r["task_id"] == t)["recovery"]
    j.close()
    return rec


def test_a_write_completed_after_the_checkpoint_is_listed_and_needs_the_human(tmp_path):
    for events in (WROTE, WROTE + [READING]):  # died before the checkpoint; died during the step's next, harmless call
        t = crashed_after(tmp_path, events)
        rec = recovered(tmp_path, t)
        assert rec["state"] == "UNCERTAIN", rec
        (call,) = rec["completed_since_checkpoint"]
        assert call["tool"] == "str_replace_editor" and call["step"] == 2 and call["level"] == "WRITE"
        assert "one more line" in call["args"]
        assert "already ran after the last checkpoint" in rec["checks"]["operation"]["reason"]


def test_a_write_before_the_checkpoint_and_a_read_after_it_stay_resumable(tmp_path):
    j = Journal(tmp_path / "journal.db", boot_id="dead-boot", recover=False)
    t = j.start_task_sync("add a line to the notes")
    for type_, payload in WROTE:
        j.record_sync(type_, payload, task_id=t)
    j.checkpoint_sync(t, "observed:str_replace_editor", context=[{"role": "user", "content": "x"}], evidence_state="SUCCESS")
    for type_, payload in READ + [READING]:
        j.record_sync(type_, payload, task_id=t)
    j.close()
    rec = recovered(tmp_path, t)
    assert rec["state"] == "RESUMABLE" and rec["completed_since_checkpoint"] == [], rec


def test_without_a_checkpoint_every_completed_write_counts_and_a_refused_one_does_not(tmp_path):
    t = crashed_after(tmp_path, WROTE, checkpoint=False)
    rec = recovered(tmp_path, t)
    assert rec["state"] == "UNCERTAIN" and rec["resume_from"] == "goal" and len(rec["completed_since_checkpoint"]) == 1
    refused = [WROTE[0], ("tool.failed", {"id": "c1", "name": "str_replace_editor", "ok": False, "refused": True, "output": "Error: refused", "step": 2})]
    rec = recovered(tmp_path, crashed_after(tmp_path, refused))
    assert rec["state"] == "RESUMABLE" and rec["completed_since_checkpoint"] == []


def test_code_counts_whatever_its_level_reads_as(tmp_path):
    t = crashed_after(tmp_path, [
        ("tool.started", {"id": "c1", "name": "python_execute", "args": {"code": "print(1)"}, "step": 2}),
        ("tool.completed", {"id": "c1", "name": "python_execute", "ok": True, "output": "1", "step": 2}),
    ])
    rec = recovered(tmp_path, t)
    assert rec["state"] == "UNCERTAIN" and [c["tool"] for c in rec["completed_since_checkpoint"]] == ["python_execute"]


def test_own_work_is_never_resumed_so_it_asks_nobody(tmp_path):
    t = crashed_after(tmp_path, WROTE, kind="autonomous")
    rec = recovered(tmp_path, t)
    assert rec["state"] == "RESUMABLE" and len(rec["completed_since_checkpoint"]) == 1  # listed, the boot policy dismisses it


def test_auto_resume_leaves_it_alone_and_a_forced_resume_tells_the_model(script, tmp_path, monkeypatch):
    monkeypatch.setenv("SYRAX_AUTO_RESUME", "1")
    wrote = crashed_after(tmp_path, WROTE + [READING])
    with TestClient(server.app).websocket_connect("/ws", headers=ORIGIN) as ws:
        hello = boot(ws)
        assert [(i["task_id"], i["recovery_state"]) for i in hello["interrupted"]] == [(wrote, "UNCERTAIN")]
        core = core_mod.get_core()
        j = get_journal()
        assert j.task(wrote)["status"] == "INTERRUPTED"  # the boot's auto-resume did not start it
        assert "recovery.resumed" not in [e["type"] for e in j.events(wrote)] and script.seen == []
        ws.send_json({"type": "resume", "task_id": wrote})
        ws.send_json({"type": "ping"})
        _, seen = recv_until(ws, "pong")
        (notice,) = [e for e in seen if e["type"] == "notice"]
        assert "UNCERTAIN" in notice["text"] and "str_replace_editor" in notice["text"] and "force" in notice["text"]
        assert j.task(wrote)["status"] == "INTERRUPTED" and script.seen == []
        script.queue = [reply("The line is already in the notes; nothing to repeat.")]
        ws.send_json({"type": "resume", "task_id": wrote, "force": True, "note": "I looked at the file"})
        recv_until(ws, "recovery")
        drain_until_idle(ws)
    assert j.task(wrote)["status"] == "SUCCESS"
    told = [m.content for m in script.seen[-1] if "RESUMED AFTER INTERRUPTION" in (getattr(m, "content", "") or "")]
    assert told and "already ran after the last saved point" in told[0] and "str_replace_editor" in told[0]
    assert "one more line" in told[0] and "Do not repeat them" in told[0]
    assert asyncio.run(core.auto_resume()) == []
