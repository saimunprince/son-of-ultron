"""Audit 2026-12-24: two rules of guidance that came out of reading the failed quality tasks in the journal.

1. The prompt's "Work from a file's real content" rule. Ten of the 21 failed deep2_log_report runs ended SUCCESS with
   an empty or missing report.md nobody read, nine of them after parsing a log format nobody had printed; run #70's
   deep2_data_pipeline guessed a column name and multiplied text. Nothing asked the brain to look first or to read the
   file it wrote.
2. data_query's manual said "data-quality profile" and nothing about what the profile leaves out: it types a column
   after trimming each cell and shows no cell, so "p3 " and " 2" look clean.

Both are general rules. These tests pin that they stay general (no word of a benchmark case in them), that they stay
short, and that the facts they state about the tool are true."""

from syrax import brains, quality, slim
from syrax.data_query import DataQueryTool, profile
from syrax.prompt import SYRAX_PERSONA, SYRAX_PERSONA_SHORT

RULE = next(line for line in SYRAX_PERSONA.splitlines() if line.startswith("- Work from a file's real content"))


def test_the_rule_asks_to_look_first_and_to_read_back_what_was_written():
    for must in ("before you write code that parses or computes from a file, print some of it", "never guess its format or its column names",
                 "it is text", "print that file back and check it against the request before you answer", "is a failure, not a result"):
        assert must in RULE, must
    assert brains.count_tokens(RULE) < 110  # one rule, not a manual
    assert "Work from a file" not in SYRAX_PERSONA_SHORT  # the short persona's budget (test_short_persona) is not spent on it


def test_the_rule_names_no_benchmark_case(tmp_path):
    """A line that only helps one case is cheating. No file name, column, value or format of the two cases the rule came
    from is in it, and neither is any path a quality case prepares."""
    low = RULE.lower()
    for word in ("csv", "json", "log", "report", "revenue", "customer", "order", "price", "qty", "request id", "req-", "error", "slowest", "took",
                 "markdown", "table", "strip", "trim", "$", "currency", "duplicate", "pandas", "timestamp", "heading", "export", "summar"):
        assert word not in low, word
    for case in quality._cases(tmp_path):
        for path in (case.get("prepare", {}).get("write") or {}):
            assert path.rsplit("/", 1)[-1].lower() not in low, path


def test_the_data_query_manual_says_what_the_profile_hides_and_a_compact_manual_keeps_it(tmp_path):
    tool = DataQueryTool()
    line = "Never write a join or a sum in code from the profile alone"
    assert line in tool.description and "repr()" in tool.description
    assert slim.limits(tool.description).startswith(line)  # a brain that gets the compact manual still reads it
    assert brains.count_tokens(tool.description) < 130
    # the fact the sentence states, on a file that is no quality fixture: cells with a stray space or a unit read as
    # clean in the profile (an integer column, a plain text column), and no cell is shown
    f = tmp_path / "stations.csv"
    f.write_text("station,sensor,reading\n 7,t1,21.5\n8,t1 ,19.0C\n9,t2,20.0\n")
    out = profile(str(f))
    assert "- station: integer" in out and "- sensor: text" in out and "t1" not in out and "19.0C" not in out
