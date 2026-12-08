"""Quality run #50 (browser_read): a page's source printed by python_execute says the browser reads what it shows."""

import asyncio

from syrax.tools import SCRIPTED_PAGE_NOTE, AsyncPythonExecute, with_page_note

PAGE = "<!doctype html><html><body><h1 id='code'>loading</h1><script>document.title='x'</script></body></html>"


def test_a_scripted_page_source_gets_the_note():
    out = with_page_note({"observation": PAGE, "success": True})
    assert out["observation"].endswith(SCRIPTED_PAGE_NOTE) and out["success"] is True


def test_other_output_is_left_alone():
    for obs in ("42\n", "<html><body>no script</body></html>", "<script>alone</script>"):
        assert with_page_note({"observation": obs, "success": True})["observation"] == obs
    assert with_page_note("plain") == "plain"


def test_python_execute_adds_it(tmp_path):
    page = tmp_path / "page.html"
    page.write_text(PAGE, encoding="utf-8")
    out = asyncio.run(AsyncPythonExecute().execute(code=f"print(open({str(page)!r}).read())"))
    assert "browser_exec" in out["observation"] and "loading" in out["observation"]
