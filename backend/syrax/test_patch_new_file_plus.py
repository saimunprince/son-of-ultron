"""Quality run #43 (2026-12-01, self_patch_new): a new file's hunk held `PROBE = 1` without its "+" and git refused
the patch as corrupt. A line with no diff mark in a new file's hunk is an added line."""

import subprocess

from syrax.selfedit import apply_patch, plus_new_files

LIVE = "--- /dev/null\n+++ b/backend/syrax/_probe_case.py\n@@ -0,0 +1 @@\nPROBE = 1\n"


def test_the_live_diff_gets_its_plus():
    assert plus_new_files(LIVE) == "--- /dev/null\n+++ b/backend/syrax/_probe_case.py\n@@ -0,0 +1 @@\n+PROBE = 1\n"


def test_blank_and_unmarked_lines_of_a_new_file_are_added_and_marked_ones_kept():
    diff = "--- /dev/null\n+++ b/x.py\n@@ -0,0 +1,4 @@\n+a = 1\n\nindex = 0\n+b = 2\n"
    assert plus_new_files(diff) == "--- /dev/null\n+++ b/x.py\n@@ -0,0 +1,4 @@\n+a = 1\n+\n+index = 0\n+b = 2\n"


def test_an_edit_of_an_existing_file_is_left_as_written():
    diff = "--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-a = 1\nb = 2\n"
    assert plus_new_files(diff) == diff


def test_only_the_new_file_section_of_a_two_file_diff_changes():
    edit = "diff --git a/y.py b/y.py\n--- a/y.py\n+++ b/y.py\n@@ -1 +1 @@\n-a\nb\n"
    new = "diff --git a/z.py b/z.py\nnew file mode 100644\n--- /dev/null\n+++ b/z.py\n@@ -0,0 +1 @@\nZ = 1\n"
    assert plus_new_files(new + edit) == new.replace("\nZ = 1", "\n+Z = 1") + edit


def test_the_live_diff_now_applies(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    out = apply_patch("--- /dev/null\n+++ b/pkg/_probe_case.py\n@@ -0,0 +1 @@\nPROBE = 1\n", root=tmp_path, run=False)
    assert (tmp_path / "pkg" / "_probe_case.py").read_text() == "PROBE = 1\n", out
