"""Quality run #57 (2026-12-09) findings: envelope paths, the tool's module in repo_map, tested patches in certainty."""
from pathlib import Path

from syrax import certainty, permissions, selfedit

ROOT = Path(__file__).resolve().parents[2]


def test_envelope_paths_are_read():
    d = "*** Begin Patch\n*** Add File: backend/syrax/_x.py\n+X = 1\n*** Update File: docs/a.md\n@@\n-a\n+b\n*** End Patch\n"
    assert selfedit.diff_paths(d) == ["backend/syrax/_x.py", "docs/a.md"]
    assert selfedit.diff_paths("*** Delete File: backend/syrax/guard.py\n") == ["backend/syrax/guard.py"]


def test_plain_diff_paths_unchanged():
    d = "--- a/backend/syrax/x.py\n+++ b/backend/syrax/x.py\n@@ -1 +1 @@\n-a\n+b\n--- /dev/null\n+++ b/docs/n.md\n@@ -0,0 +1 @@\n+n\n"
    assert selfedit.diff_paths(d) == ["backend/syrax/x.py", "docs/n.md"]


def test_envelope_on_a_judge_is_refused_for_own_work():
    d = "*** Begin Patch\n*** Update File: backend/syrax/guard.py\n@@\n-a\n+b\n*** End Patch\n"
    dec = permissions.classify("apply_patch", {"diff": d})
    assert any(str(t).endswith("backend/syrax/guard.py") for t in dec.targets)
    assert permissions.decide(dec, "eval", "add a comment to guard.py").action == "refuse"


def test_repo_map_names_the_tool_module():
    assert selfedit.tool_modules(ROOT).get("release") == "backend/syrax/devloop.py"
    out = selfedit.render_map(ROOT, "release")
    assert "tool `release` is defined in backend/syrax/devloop.py" in out


def _ev(kind, **p):
    return {"type": kind, "payload": p}


def test_patch_with_passing_tests_is_high():
    evs = [_ev("tool.started", id=1, name="apply_patch", args={"diff": "x"}),
           _ev("tool.completed", id=1, name="apply_patch", output="Observed output:\npatched 2 file(s)\nTESTS PASS: 1 passed")]
    c = certainty.assess(evs)
    assert c["level"] == "high" and "tests passed" in c["why"]


def test_patch_without_tests_stays_medium():
    evs = [_ev("tool.started", id=1, name="apply_patch", args={"diff": "x"}),
           _ev("tool.completed", id=1, name="apply_patch", output="patched 1 file(s)\nno covering tests")]
    assert certainty.assess(evs)["level"] == "medium"
