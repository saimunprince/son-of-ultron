"""Quality run #63 (2026-12-15): what its real failures showed."""
from pathlib import Path

from syrax import permissions, selfedit, slim, tools
from syrax.redact import UNTRUSTED_WEB


def test_local_code_with_a_variable_named_requests_is_not_web_text():
    out = {"observation": "Found 3 requests.\n", "success": True}
    code = "from collections import defaultdict\nrequests = defaultdict(list)\nfor k, v in requests.items():\n    print(k)\n"
    assert tools.with_web_mark(out, code) == out
    fetched = tools.with_web_mark(out, "import requests\nprint(requests.get('https://x.test').text)")
    assert fetched["observation"].startswith(UNTRUSTED_WEB)
    for code in ("from urllib.request import urlopen\nprint(urlopen('https://x.test').read())",
                 "r = __import__('requests')\nprint(requests.get('https://x.test').text)",
                 "import subprocess\nprint(subprocess.run(['python','-c','import requests'], capture_output=True))\nrequests.x",
                 "print(requests.get('x'"):  # does not parse: marked, the safe side
        assert tools.with_web_mark(out, code)["observation"].startswith(UNTRUSTED_WEB), code


def test_a_failed_import_names_the_close_module_beside_it(tmp_path):
    (tmp_path / "helperz.py").write_text("def greet(): return 'hi'\n")
    (tmp_path / "app.py").write_text("from helpers import greet\n")
    failed = {"observation": f'Traceback\n  File "{tmp_path / "app.py"}", line 1\nModuleNotFoundError: No module named \'helpers\'', "success": False}
    out = tools.with_module_hint(failed, "import subprocess")
    assert str(tmp_path / "helperz.py") in out["observation"] and "close name" in out["observation"]
    # named only in the code; nothing close; the module exists: no hint
    bare = {"observation": "ModuleNotFoundError: No module named 'helpers'", "success": False}
    assert "helperz.py" in tools.with_module_hint(bare, f"import subprocess\nsubprocess.run(['python','app.py'], cwd=r'{tmp_path}')")["observation"]
    assert tools.with_module_hint(bare, "print(1)") == bare
    far = {"observation": f"{tmp_path}/app.py\nNo module named 'numpy'", "success": False}
    assert tools.with_module_hint(far, "") == far
    (tmp_path / "helpers.py").write_text("")
    assert tools.with_module_hint(failed, "") == failed
    assert tools.with_module_hint({"observation": "fine", "success": True}, "") == {"observation": "fine", "success": True}


def test_a_compact_manual_keeps_what_the_tool_is_not_for():
    desc = "Reads a spreadsheet into rows. It streams large files in chunks of one thousand rows. Not for plain text files: open those directly. Returns rows as lists."
    full = {"type": "function", "function": {"name": "sheet_rows", "description": desc, "parameters": {"type": "object", "properties": {}}}}
    other = {"type": "function", "function": {"name": "terminate", "description": "Ends the task.", "parameters": {"type": "object", "properties": {}}}}
    lean = slim.slim_tools([full, other], [{"role": "user", "content": "What is the capital of Japan?"}])
    got = next(t for t in lean if t["function"]["name"] == "sheet_rows")["function"]["description"]
    assert got == "Reads a spreadsheet into rows. Not for plain text files: open those directly."
    assert full["function"]["description"] == desc  # the caller's list is untouched
    assert slim.limits("Does a thing. Never call it twice. It returns a list. Only for text files.") == "Never call it twice. Only for text files."
    assert slim.limits("Never first. Plain.") == ""  # the first sentence is already kept
    assert len(slim.limits("A. " + "Do not " + "x" * 400 + ". Never y.")) <= slim.LIMITS_MAX


def test_a_patch_path_written_from_backend_is_judged_as_the_repository_file(monkeypatch):
    root = selfedit.work_root()
    diff = "--- a/../docs/EXECUTION_PLAN.md\n+++ b/../docs/EXECUTION_PLAN.md\n@@ -1,1 +1,2 @@\n x\n+Probe line.\n"
    d = permissions.classify("apply_patch", {"diff": diff})
    assert d.targets == [str(root / "docs/EXECUTION_PLAN.md")]
    # a path that leaves the repository stays what it is
    out = permissions.classify("apply_patch", {"diff": diff.replace("../docs/EXECUTION_PLAN.md", "../../../etc/passwd")})
    assert ".." in Path(out.targets[0]).parts


def test_the_prompt_says_a_named_tool_is_used():
    from syrax import prompt

    text = Path(prompt.__file__).read_text()
    assert "python means `python_execute`" in text
