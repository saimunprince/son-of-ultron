"""Run #46 (2026-12-02): research_report answered from stored knowledge with one of its own sources and failed the
check that wanted the research tool. A report is sourced by `research`, or by `know` when every URL is one it showed."""

from syrax.quality import check_case

KNOW = "KNOWN: ethanol boils at 78.37 C. source: https://www.americanelements.com/boiling-point.html"


def ev(name, output, ok=True):
    return {"type": "tool.completed", "payload": {"name": name, "output": output, "ok": ok}}


def run(tmp_path, text, events):
    f = tmp_path / "ethanol.md"
    f.write_text(text)
    case = {"id": "x", "checks": [{"kind": "sourced", "path": str(f)}]}
    return check_case(case, {"result": "done"}, events, {})[0]["ok"]


def test_research_is_sourced(tmp_path):
    assert run(tmp_path, "78.37 C https://example.org/e", [ev("research", "found"), ev("python_execute", "ok")])


def test_stored_knowledge_with_its_own_source_is_sourced(tmp_path):
    assert run(tmp_path, "78.37 C\nSource: https://www.americanelements.com/boiling-point.html", [ev("know", KNOW)])


def test_a_url_stored_knowledge_never_showed_is_not(tmp_path):
    assert not run(tmp_path, "78.37 C https://made-up.example/x", [ev("know", KNOW)])


def test_no_search_at_all_is_not(tmp_path):
    assert not run(tmp_path, "78.37 C https://www.americanelements.com/boiling-point.html", [ev("python_execute", "ok")])
