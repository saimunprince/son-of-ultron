"""Audit 2026-12-24: when git could not be read at a task's start (a lock, a timeout), the baseline silently became
empty, which says "nothing was dirty before the task". The cleanup after the task then took the human's uncommitted
edits for the task's own and rolled them back. A baseline that could not be taken is unknown: the task owns nothing."""
import asyncio

import pytest

from syrax import devloop as devloop_mod
from syrax.devloop import DevLoop, changed_files, owned_files
from syrax.journal import Journal
from syrax.test_isolated_evolution import PASS, repo

HUMAN = "VALUE = 99  # a human's uncommitted work\n"


def failing_once(monkeypatch):
    real, calls = devloop_mod.changed_files, []

    def flaky(root):
        calls.append(root)
        if len(calls) == 1:
            raise RuntimeError("git status failed: fatal: Unable to create '.git/index.lock': File exists.")
        return real(root)

    monkeypatch.setattr(devloop_mod, "changed_files", flaky)
    return calls


def test_a_failed_baseline_owns_nothing_and_is_journaled_once(tmp_path, monkeypatch):
    root = repo(tmp_path)
    (root / "backend" / "syrax" / "mod.py").write_text(HUMAN)
    j = Journal(tmp_path / "j.db")
    dl = DevLoop(j, root=root, gates=lambda: PASS, task_id_provider=lambda: None, snapshot_dir=tmp_path / "rb")
    failing_once(monkeypatch)
    assert dl.begin_task() == {} and dl.baseline_known is False
    dirty = changed_files(root)
    assert "backend/syrax/mod.py" in dirty
    assert owned_files(dl.task_files(dirty), ["python_execute"], []) == {}  # the core's computation (_dirty_repo_info)
    warned = j.events_of_type("devloop.baseline_unknown")
    assert len(warned) == 1 and "index.lock" in warned[0]["payload"]["error"]
    with pytest.raises(ValueError, match="could not be read when this task started"):
        dl.inspect()
    # the next task reads git again: an empty baseline it could take is known, and owns what the task writes
    git_clean = dl.begin_task()
    assert "backend/syrax/mod.py" in git_clean and dl.baseline_known is True
    (root / "backend" / "syrax" / "new.py").write_text("X = 1\n")
    assert list(owned_files(dl.task_files(changed_files(root)), ["python_execute"], [])) == ["backend/syrax/new.py"]
    assert len(j.events_of_type("devloop.baseline_unknown")) == 1


def test_the_cleanup_after_the_task_leaves_the_humans_edit(tmp_path, monkeypatch):
    from syrax.core import Core, Running

    root = repo(tmp_path)
    (root / "backend" / "syrax" / "mod.py").write_text(HUMAN)
    j = Journal(tmp_path / "j.db")
    c = Core(j)
    c.devloop = DevLoop(j, root=root, gates=lambda: PASS, task_id_provider=lambda: None, snapshot_dir=tmp_path / "rb")
    failing_once(monkeypatch)
    c.devloop.begin_task()
    t = j.start_task_sync("[AUTONOMOUS OBJECTIVE] x", kind="autonomous")
    c.current = Running(task_id=t, goal="x", session_id=None, kind="autonomous")
    c.current.steps.append({"step": 1, "tool": "python_execute", "id": "a", "ok": True})
    asyncio.run(c._clean_repo_after_task())
    assert (root / "backend" / "syrax" / "mod.py").read_text() == HUMAN
    assert not [e for e in j.events(t) if e["type"] == "rollback.created"]


def test_an_unknown_baseline_survives_the_tasks_own_worktree(tmp_path, monkeypatch):
    root = repo(tmp_path)
    (root / "backend" / "syrax" / "mod.py").write_text(HUMAN)
    j = Journal(tmp_path / "j.db")
    t = j.start_task_sync("x", kind="autonomous")
    dl = DevLoop(j, root=root, gates=lambda: PASS, task_id_provider=lambda: t, snapshot_dir=tmp_path / "rb")
    failing_once(monkeypatch)
    dl.begin_task()
    wt = dl.isolate(t)
    (wt / "backend" / "syrax" / "mod.py").write_text("VALUE = 5\n")
    assert dl.baseline_known and list(dl.task_files(changed_files(wt))) == ["backend/syrax/mod.py"]  # the worktree is the task's
    dl.discard()
    assert dl.baseline_known is False and dl.task_files(changed_files(root)) == {}
    assert (root / "backend" / "syrax" / "mod.py").read_text() == HUMAN
