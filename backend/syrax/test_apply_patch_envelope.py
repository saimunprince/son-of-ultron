"""Self-editing ran 29 % failures in the 7 days to 2026-12-08: "*** Begin/End Patch" envelopes, "*** Update File:"
headers and new files under a bare "@@" were no valid patch to git. They apply now; other diffs are unchanged."""

from syrax import selfedit
from syrax.test_devloop import repo

ENDED = """--- a/backend/syrax/mod.py
+++ b/backend/syrax/mod.py
@@ -1 +1 @@
-VALUE = 1
+VALUE = 2
*** End Patch"""

CODEX = """*** Begin Patch
*** Update File: backend/syrax/mod.py
@@
-VALUE = 1
+VALUE = 3
*** End Patch"""

TWO_NEW = """--- /dev/null
+++ b/pkg/__init__.py
@@
+from . import core  # noqa: F401
--- /dev/null
+++ b/pkg/core.py
@@
+A = 1
+
+B = 2
"""

ADD = """*** Begin Patch
*** Add File: pkg2/x.py
+X = 1
+Y = 2
*** End Patch"""


def test_an_end_patch_line_is_dropped(tmp_path):
    root = repo(tmp_path)
    selfedit.apply_patch(ENDED, root, run=False)
    assert (root / "backend/syrax/mod.py").read_text() == "VALUE = 2\n"


def test_the_update_file_envelope_applies(tmp_path):
    root = repo(tmp_path)
    selfedit.apply_patch(CODEX, root, run=False)
    assert (root / "backend/syrax/mod.py").read_text() == "VALUE = 3\n"


def test_new_files_under_a_bare_hunk_header_are_created(tmp_path):
    root = repo(tmp_path)
    rep = selfedit.apply_patch(TWO_NEW, root, run=False)
    assert (root / "pkg/__init__.py").read_text() == "from . import core  # noqa: F401\n"
    assert (root / "pkg/core.py").read_text() == "A = 1\n\nB = 2\n"
    assert rep["files"] == ["pkg/__init__.py", "pkg/core.py"]


def test_the_add_file_envelope_creates_the_file(tmp_path):
    root = repo(tmp_path)
    selfedit.apply_patch(ADD, root, run=False)
    assert (root / "pkg2/x.py").read_text() == "X = 1\nY = 2\n"


def test_a_counted_header_and_an_ordinary_diff_are_left_as_written():
    d = "--- /dev/null\n+++ b/a.py\n@@ -0,0 +1,2 @@\n+a\n+b\n"
    assert selfedit.count_new_file_hunks(d) == d and selfedit.unwrap_envelope(d) == d
    m = "--- a/a.py\n+++ b/a.py\n@@\n-a\n+b\n"
    assert selfedit.count_new_file_hunks(m) == m
