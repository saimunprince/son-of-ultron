"""Capability matrix 2026-12-08: "Recovery / resume after a crash" was YELLOW (PARTIAL). An apply_patch a crash cut was
always UNCERTAIN for a human. The repository now decides: the whole patch in the files is COMPLETED, none of it is
NOT_STARTED (both resume); a half-applied patch, or a task in its own worktree, stays UNCERTAIN."""

from syrax import selfedit
from syrax.journal import Journal
from syrax.test_devloop import repo

DIFF = """--- a/backend/syrax/mod.py
+++ b/backend/syrax/mod.py
@@ -1 +1 @@
-VALUE = 1
+VALUE = 2
"""


def op(diff=DIFF):
    return {"id": "o1", "name": "apply_patch", "args": {"diff": diff}, "step": 3}


def setup(tmp_path, monkeypatch):
    root = repo(tmp_path / "r")
    monkeypatch.setattr(selfedit, "REPO_ROOT", root)
    j = Journal(tmp_path / "j.db")
    return root, j, j.start_task_sync("change the value", kind="conversation")


def test_a_patch_not_yet_in_the_files_did_not_start(tmp_path, monkeypatch):
    root, j, t = setup(tmp_path, monkeypatch)
    v = j.verify_operation(op(), task_id=t)
    assert v["state"] == "NOT_STARTED" and "none of the patch" in v["checks"]["reason"]


def test_a_patch_in_the_files_completed(tmp_path, monkeypatch):
    root, j, t = setup(tmp_path, monkeypatch)
    (root / "backend/syrax/mod.py").write_text("VALUE = 2\n")
    assert j.verify_operation(op(), task_id=t)["state"] == "COMPLETED"


def test_a_file_changed_otherwise_stays_uncertain(tmp_path, monkeypatch):
    root, j, t = setup(tmp_path, monkeypatch)
    (root / "backend/syrax/mod.py").write_text("VALUE = 7\n")
    assert j.verify_operation(op(), task_id=t)["state"] == "UNCERTAIN"
    assert j.verify_operation(op("not a diff"), task_id=t)["state"] == "UNCERTAIN"


def test_a_task_in_its_own_worktree_stays_uncertain(tmp_path, monkeypatch):
    root, j, t = setup(tmp_path, monkeypatch)
    j.record_sync("isolation.started", {"worktree": str(tmp_path / "wt")}, task_id=t)
    assert j.verify_operation(op(), task_id=t)["state"] == "UNCERTAIN"


def test_a_resume_follows_from_the_verdict(tmp_path, monkeypatch):
    root, j, t = setup(tmp_path, monkeypatch)
    assert selfedit.patch_state(DIFF, root) == "not_applied"
    (root / "backend/syrax/mod.py").write_text("VALUE = 2\n")
    assert selfedit.patch_state(DIFF, root) == "applied"
    assert selfedit.patch_state("", root) is None
