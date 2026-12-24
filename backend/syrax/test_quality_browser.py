"""F2: the browser quality case. A local page whose code exists only after its
script runs; the case passes only when the browser tool was used and the code
came back, so reading the HTML with the editor is not enough.

Audit 2026-12-24 (run #70): browser_page, added 2026-12-15, read the page and the case failed on the tool's name. Either
browser tool passes now, and only when the journaled output of that call holds the code (check kind `tool_output`)."""

from syrax.quality import BROWSER_PAGE, _cases, check_case


def case(tmp_path):
    return {c["id"]: c for c in _cases(tmp_path)}["browser_read"]


def started(name):
    return {"type": "tool.started", "payload": {"name": name}}


def done(name, ok=True, output="", **more):
    return {"type": "tool.completed" if ok else "tool.failed", "payload": {"name": name, "ok": ok, "output": output, **more}}


PAGE_TEXT = "Observed output of cmd `browser_page` executed:\nOpened file:///w/browser/page.html.\nPage: SYRAX browser check\n# SYR-4417"
EXEC_TEXT = "Observed output of cmd `browser_exec` executed:\nnew_tab: 33D1 file:///w/browser/page.html\nSYR-4417\n"
SOURCE = "Observed output of cmd `python_execute` executed:\n{'observation': 'SYR-4417\\n', 'success': True}"
ANSWER = {"status": "SUCCESS", "result": "SYR-4417"}


def verdict(c, events, task=ANSWER):
    checks = check_case(c, task, events, {})
    return all(x["ok"] for x in checks), next(x for x in checks if x["check"].startswith("output of browser_exec or browser_page"))


def test_the_page_is_local_and_its_code_needs_the_script(tmp_path):
    c = case(tmp_path)
    page = tmp_path / "browser" / "page.html"
    assert page.as_uri() in c["prompt"] and c["prepare"]["write"] == {str(page): BROWSER_PAGE}
    assert "SYR-4417" not in BROWSER_PAGE and "['SYR', 4417].join('-')" in BROWSER_PAGE  # only a browser renders it


def test_it_passes_on_browser_exec(tmp_path):
    ok, _ = verdict(case(tmp_path), [started("browser_exec"), done("browser_exec", output=EXEC_TEXT)])
    assert ok


def test_it_passes_on_browser_page(tmp_path):
    ok, check = verdict(case(tmp_path), [started("browser_page"), done("browser_page", output=PAGE_TEXT)])
    assert ok and check["detail"].startswith("browser_page:")
    # two calls, the first only opens the tab: the one that returned the code is the proof
    ok, _ = verdict(case(tmp_path), [started("browser_exec"), done("browser_exec", output="new_tab: 33D1"),
                                     started("browser_page"), done("browser_page", output=PAGE_TEXT)])
    assert ok


def test_it_fails_when_the_code_came_from_the_editor_or_python_and_no_browser(tmp_path):
    c = case(tmp_path)
    for name in ("str_replace_editor", "python_execute"):
        ok, check = verdict(c, [started(name), done(name, output=SOURCE)])  # the right code in the answer and in that tool's output
        assert not ok and not check["ok"] and "none returned the pattern" in check["detail"], name
    # live 2026-10-12: the browser call failed, SYRAX read the HTML with python and worked the code out;
    # a failed call is not use, so that run must not pass
    failed = [started("browser_exec"), done("browser_exec", ok=False, output=EXEC_TEXT), started("python_execute"), done("python_execute", output=SOURCE)]
    assert not verdict(c, failed)[0]


def test_it_fails_when_a_browser_tool_ran_and_its_output_did_not_hold_the_code(tmp_path):
    c = case(tmp_path)
    for name in ("browser_exec", "browser_page"):
        ok, check = verdict(c, [started(name), done(name, output="Opened file:///w/browser/page.html.\n# loading")])
        assert not ok and not check["ok"], name
    # the browser opened the page, python read the source: the code is in the answer, not in what the browser returned
    mixed = [started("browser_page"), done("browser_page", output="Opened."), started("python_execute"), done("python_execute", output=SOURCE)]
    assert not verdict(c, mixed)[0]
    # a refused call, the loop's reply to a repeated call, and a look-alike code are not a read
    for bad in (done("browser_page", output=PAGE_TEXT, refused=True), done("browser_page", output="Not run again: the same call.\n" + PAGE_TEXT),
                done("browser_page", output="# SYR-44170")):
        assert not verdict(c, [started("browser_page"), bad])[0]
    # the right read and a wrong answer still fails on the answer
    assert not verdict(c, [started("browser_exec"), done("browser_exec", output=EXEC_TEXT)], {"status": "SUCCESS", "result": "loading"})[0]


def test_tool_output_is_a_general_check_kind():
    c = {"id": "x", "checks": [{"kind": "tool_output", "tools": ["data_query"], "pattern": r"\b{cpu_count} rows\b"}]}
    rows = [started("data_query"), done("data_query", output="PROFILE of a.csv: table data, 8 rows")]
    assert check_case(c, {"status": "SUCCESS"}, rows, {"cpu_count": "8"})[0]["ok"]  # the pattern is filled from the run's facts like final_regex
    assert not check_case(c, {"status": "SUCCESS"}, rows, {"cpu_count": "4"})[0]["ok"]
    assert not check_case(c, {"status": "SUCCESS"}, [], {"cpu_count": "8"})[0]["ok"]
    old = [{"type": "tool.completed", "payload": {"name": "data_query", "output": "8 rows"}}]  # a journal row from before `ok` was written
    assert check_case(c, {"status": "SUCCESS"}, old, {"cpu_count": "8"})[0]["ok"]
