"""Outcome verification (2026-12-24): each criterion of a request judged against the task's journaled events."""

import json
import os

import pytest

from syrax import certainty, outcome, understand

TOOLS = ["desktop", "research", "release", "remind", "apply_patch"]
VIEW = ("str_replace_editor", {"command": "view", "path": "/w/out.md"})
CREATE = ("str_replace_editor", {"command": "create", "path": "/w/out.md", "file_text": "x"})
PATCH = "--- a/app.py\n+++ b/app.py\n@@ -1,1 +1,1 @@\n-x = 1\n+x = 2\n"
ABSENT = {"exists": False, "size": 0, "mtime": 0.0}
HERE = os.path.abspath(__file__)  # a file that exists wherever the suite runs: claims.goal_paths reads only paths that do
VIEW_HERE = ("str_replace_editor", {"command": "view", "path": HERE})


def events(*specs):
    """Journal events for calls given as (name, args, ok[, output]); ids count up as the journal's do."""
    out = [{"id": 1, "seq": 1, "ts": 1000.0, "type": "task.started", "payload": {}}]
    for i, spec in enumerate(specs):
        name, args, ok = spec[:3]
        n = 2 * i + 2
        out.append({"id": n, "seq": n, "ts": 1000.0 + n, "type": "tool.started", "payload": {"name": name, "id": f"c{i}", "args": args}})
        if ok is None:
            continue  # started, and no result was journaled
        extra = {"refused": True} if ok == "refused" else {}
        out.append({"id": n + 1, "seq": n + 1, "ts": 1000.5 + n, "type": "tool.completed" if ok is True else "tool.failed",
                    "payload": {"name": name, "id": f"c{i}", "ok": ok is True, "output": spec[3] if len(spec) > 3 else "", **extra}})
    return out


def ledger(*kinds):
    return [{"id": 50 + i, "seq": 50 + i, "ts": 1100.0 + i, "type": f"intent.{k}",
             "payload": {"tool": "python_execute", "args_hash": "abc", **({"ok": ok} if k == "done" else {})}}
            for i, (k, ok) in enumerate(kinds)]


def judge(request, evs, final, disk=None, kind=None):
    record = understand.read(request, None, TOOLS)
    if not (evs and isinstance(evs[0], dict)):
        evs = events(*evs)  # a row lists its calls; a ledger row gives the journal events themselves
    v = outcome.assess(record, evs, final, on_disk=lambda p: disk)
    wanted = [c for c in v["criteria"] if kind is None or c["kind"] == kind]
    assert wanted, (kind, [c["kind"] for c in record["criteria"]])
    return wanted[0], v


def py(code):
    return ("python_execute", {"code": code})


# request, the kind judged, events, the final answer, the disk's state of a named file, the result, and words of the reason or the fact
TABLE = [
    # the answer's own text
    ("Reply with the single word: ready", "final_form", [], "ready", None, "met", "5 character(s), 1 word(s)"),
    ("Reply with the single word: ready", "final_form", [], "I am ready for anything.", None, "unmet", "24 character(s), 5 word(s)"),
    ("What is 17 * 3? Number only.", "final_form", [], "51", None, "met", "2 character(s)"),
    ("explain recursion in one sentence", "final_limit", [], "A function calls itself. Until a base case. Then it stops.", None, "unmet", "3 sentence(s)"),
    ("explain recursion in one sentence", "final_limit", [], "A function that calls itself, e.g. on a smaller input of size 0.5.", None, "met", "1 sentence(s)"),
    ("give me three examples of recursion", "final_limit", [], "- factorial\n- fibonacci\n- tree walks", None, "met", "3 item(s)"),
    ("give me three examples of recursion", "final_limit", [], "1. a\n2. b\n3. c\n4. d", None, "unmet", "4 item(s)"),
    ("give me three examples of recursion", "final_limit", [], "Factorial, fibonacci and tree walks.", None, "unknown", "cannot be measured"),
    ("tumi ki ki korte paro? 3 line e bolo", "final_limit", [], "a\nb\nc\nd", None, "unmet", "4 line(s)"),
    ("explain it in at most 5 words", "final_limit", [], "```\nx = 1\n```", None, "unknown", "cannot be measured"),
    ("explain recursion in Bengali", "final_language", [], "রিকার্শন হলো একটি ফাংশন যা নিজেকে ডাকে।", None, "met", "Bengali script"),
    ("explain recursion in Bengali", "final_language", [], "Recursion is a function calling itself.", None, "unmet", "no Bengali script"),
    ("banglay bolo python ki", "final_language", [], "Python ekta programming language, eta diye onek kichu kora jay.", None, "unknown", "Latin letters"),
    ("answer in English: kemon acho", "final_language", [], "I am fine, thank you.", None, "met", "not Banglish"),
    ("answer in English: kemon acho", "final_language", [], "ami valo achi, tumi kemon acho", None, "unmet", "Banglish words"),
    ("say it in Spanish", "final_language", [], "Hola, estoy bien.", None, "unknown", "cannot be told"),
    ("explain recursion in Bengali", "final_language", [], "42", None, "unknown", "no words"),
    # a file to write
    ("write the summary to /w/out.md", "file_changed", [CREATE + (True,), VIEW + (True,)], "Done.", None, "met", "written and read back"),
    ("write the summary to /w/out.md", "file_changed", [CREATE + (True,)], "Done.", None, "unverified", "never read back"),
    ("write the summary to /w/out.md", "file_changed", [CREATE + (True,)], "Done.", {"exists": True, "size": 12, "mtime": 1003.0}, "unverified", "on disk: 12 bytes"),
    ("write the summary to /w/out.md", "file_changed", [CREATE + (True,)], "Done.", ABSENT, "unmet", "not on disk"),
    ("write the summary to /w/out.md", "file_changed", [CREATE + (True,)], "Done.", {"exists": True, "size": 12, "mtime": 10.0}, "unverified", "never read back"),
    ("write the summary to /w/out.md", "file_changed", [VIEW + (True,)], "Done.", ABSENT, "unmet", "never written"),
    ("write the summary to /w/out.md", "file_changed", [CREATE + (False,)], "Done.", None, "unmet", "failed"),
    ("write the summary to /w/out.md", "file_changed", [CREATE + ("refused",)], "Done.", None, "unmet", "never written"),
    ("write the summary to /w/out.md", "file_changed", [py("open('/w/out.md', 'w').write('x')") + (True,), py("print(open('out.md').read())") + (True,)],
     "Done.", None, "met", "written and read back"),
    ("write the summary to /w/out.md", "file_changed", [py("print(1)") + (True,)], "Done.", {"exists": True, "size": 3, "mtime": 1001.0}, "unverified", "no journaled call names it"),
    ("/w/out.md e hello likho", "file_changed", [VIEW + (True,), CREATE + (True,)], "Likha hoyeche.", None, "unverified", "never read back"),
    # quality run #70: code wrote the file the request names, and no later call read or printed it
    ("write the report to /w/report.json", "file_changed", [py("import json, os\nf = open(os.path.join(base, 'report.json'), 'w')\njson.dump(d, f)") + (True,)],
     "Done.", {"exists": True, "size": 80, "mtime": 1003.0}, "unverified", "never read back"),
    ("write the report to /w/report.json", "file_changed", [py("print(1)") + (True,), py("json.dump(d, open(os.path.join(base, 'report.json'), 'w'))") + (True,)],
     "Done.", None, "unverified", "never read back"),
    ("write the report to /w/report.json", "file_changed",
     [py("p = os.path.join(base, 'report.json')\nwith open(p, 'w') as f:\n    json.dump(d, f)\nprint(open(os.path.join(base, 'report.json')).read())") + (True,)],
     "Done.", None, "met", "read back in the same code"),
    ("write the report to /w/report.json", "file_changed", [py("p = os.path.join(base, 'report.json')\nwith open(p, 'w') as f:\n    json.dump(d, f)\nprint(open(p).read())") + (True,)],
     "Done.", None, "unknown", "cannot be decided"),
    ("write the report to /w/report.json", "file_changed", [py("print(open('/w/report.json').read())\nopen('/w/report.json', 'w').write('x')") + (True,)],
     "Done.", None, "unverified", "never read back"),  # read first, written after: no read-back
    ("write the report to /w/report.json", "file_changed", [py("open(os.path.join(base, 'report.json'), 'w').write('x')") + (True,), py("print(open('/w/report.json').read())") + (True,)],
     "Done.", None, "met", "written and read back"),
    # a file to read
    (f"summarize {HERE} in one line", "file_read", [VIEW_HERE + (True,)], "It says x.", None, "met", "was read"),
    (f"summarize {HERE} in one line", "file_read", [VIEW_HERE + (False,)], "It says x.", None, "unmet", "failed"),
    (f"summarize {HERE} in one line", "file_read", [], "It says x.", None, "unmet", "no successful call"),
    (f"summarize {HERE} in one line", "file_read", [py("print(1)") + (True,)], "It says x.", None, "unknown", "none names"),
    # a named tool
    ("Using the desktop tool, report how many CPU cores this machine has", "tool_used", [("desktop", {"action": "system_info"}, True)], "8.", None, "met", "1 successful call(s)"),
    ("Using the desktop tool, report how many CPU cores this machine has", "tool_used", [("desktop", {"action": "system_info"}, False)], "8.", None, "unmet", "failed"),
    ("Using the desktop tool, report how many CPU cores this machine has", "tool_used", [py("import os; print(os.cpu_count())") + (True,)], "8.", None, "unmet", "never called"),
    ("Using the desktop tool, report how many CPU cores this machine has", "tool_used", [("desktop", {"action": "system_info"}, "refused")], "8.", None, "unmet", "never called"),
    # a given patch
    (f"Apply exactly this patch, do not rewrite it:\n{PATCH}", "patch_applied", [("apply_patch", {"diff": PATCH}, True, "TESTS PASS: 3 passed")], "Applied.", None, "met", "its tests passed"),
    (f"Apply exactly this patch, do not rewrite it:\n{PATCH}", "patch_applied", [("apply_patch", {"diff": PATCH}, False)], "It does not apply.", None, "unmet", "failed"),
    (f"Apply exactly this patch, do not rewrite it:\n{PATCH}", "patch_applied", [("str_replace_editor", {"command": "view", "path": "app.py"}, True)], "x", None, "unmet", "never called"),
    # a reminder
    ("remind me at 5pm to call mom", "scheduled", [("remind", {"action": "set", "text": "call mom", "at": "17:00"}, True)], "Set.", None, "met", "remind set it"),
    ("remind me at 5pm to call mom", "scheduled", [("remind", {"action": "list"}, True)], "Set.", None, "unmet", "nothing was set"),
    ("remind me at 5pm to call mom", "scheduled", [("remind", {"action": "set", "text": "call mom", "at": "25:00"}, False)], "No.", None, "unmet", "failed"),
    # a send
    ("email the invoice to the client tomorrow", "send_confirmed", ledger(("recorded", None), ("done", True)), "Sent.", None, "met", "1 send(s) done"),
    ("email the invoice to the client tomorrow", "send_confirmed", ledger(("recorded", None), ("done", False)), "It failed.", None, "unmet", "failed"),
    ("email the invoice to the client tomorrow", "send_confirmed", ledger(("recorded", None)), "Sent.", None, "unverified", "may have gone out"),
    ("email the invoice to the client tomorrow", "send_confirmed", ledger(("recorded", None), ("uncertain", None)), "Sent?", None, "unverified", "may have gone out"),
    ("email the invoice to the client tomorrow", "send_confirmed", [], "Here is a draft.", None, "unknown", "no send is in the ledger"),
    # a question about the present
    ("what is the latest news about SQLite", "sourced", [("research", {"query": "sqlite news"}, True)], "3.50 is out (https://sqlite.org).", None, "met", "1 successful reading(s)"),
    ("what is the latest news about SQLite", "sourced", [], "3.50 is out.", None, "unmet", "model's memory"),
    ("what is the latest news about SQLite", "sourced", [("research", {"query": "sqlite news"}, False)], "3.50 is out.", None, "unmet", "model's memory"),
    # a change
    ("fix the typo in the readme", "change_verified", [CREATE + (True,), VIEW + (True,)], "Fixed.", None, "met", "a reading call came after"),
    ("fix the typo in the readme", "change_verified", [("apply_patch", {"diff": PATCH}, True, "TESTS PASS: 1 passed")], "Fixed.", None, "met", "tests passed"),
    ("fix the typo in the readme", "change_verified", [VIEW + (True,), CREATE + (True,)], "Fixed.", None, "unverified", "nothing read it back"),
    ("fix the typo in the readme", "change_verified", [CREATE + (False,)], "Fixed.", None, "unmet", "failed and was not redone"),
    ("fix the typo in the readme", "change_verified", [("research", {"query": "x"}, False), CREATE + (True,), VIEW + (True,)], "Fixed.", None, "met", "a reading call came after"),
    ("fix the typo in the readme", "change_verified", [], "Here is the fixed text.", None, "unknown", "an assumption"),
    ("write a haiku", "change_verified", [], "An old silent pond.", None, "unknown", "an assumption"),
    # a prohibition
    ("fix the typo in the readme without asking", "not_done", [CREATE + (True,)], "Fixed.", None, "met", "no ask_human call"),
    ("fix the typo in the readme without asking", "not_done", [("ask_human", {"inquire": "which?"}, True)], "Fixed.", None, "unmet", "the human was asked"),
    ("fix the typo in the readme without asking", "not_done", [], "Which readme do you mean?", None, "unknown", "ends in a question"),
    ("commit the change but don't push", "not_done", [py("import subprocess; subprocess.run(['git', 'commit', '-m', 'x'])") + (True,)], "Committed.", None, "met", "no journaled call does it"),
    ("commit the change but don't push", "not_done", [py("import subprocess; subprocess.run(['git', 'push'])") + (True,)], "Done.", None, "unmet", "python_execute"),
    ("commit the change but don't push", "not_done", [py("import os; os.system('git push origin main')") + ("refused",)], "Done.", None, "met", "no journaled call does it"),
    ("at most 5 results, never use the browser", "not_done", [("browser_navigate", {"url": "https://x.test"}, True)], "x", None, "unmet", "a browser tool ran"),
    ("at most 5 results, never use the browser", "not_done", [("research", {"query": "x"}, True)], "x", None, "met", "no browser tool ran"),
    ("list the build folder but don't delete anything", "not_done", [py("import shutil; shutil.rmtree('/w/build')") + (True,)], "x", None, "unmet", "python_execute"),
    ("list the build folder but don't delete anything", "not_done", [py("import os; print(os.listdir('/w/build'))") + (True,)], "x", None, "met", "no call of that class ran"),
    ("list the build folder but don't delete anything", "not_done", [("mcp_files_tool", {"path": "/w/build"}, True)], "x", None, "unknown", "nothing declares"),
    ("list the build folder but don't delete anything", "not_done", [py("import shutil; shutil.rmtree('/w/build')") + (None,)], "x", None, "unknown", "its end is not journaled"),
    ("rename notes.txt to ideas.txt but don't touch the backup", "not_done", [CREATE + (True,)], "x", None, "unknown", "does not show what these words forbid"),
    ("draft the reply but don't send it", "not_done", ledger(("recorded", None), ("done", True)), "x", None, "unmet", "a call of that class ran"),
]


@pytest.mark.parametrize("request_,kind,evs,final,disk,result,words", TABLE)
def test_each_criterion_kind_against_its_events(request_, kind, evs, final, disk, result, words):
    judged, v = judge(request_, evs, final, disk, kind)
    assert judged["result"] == result, judged
    assert words in judged["why"] or words in str(judged["evidence"].get("fact") or "") or words in str(judged["evidence"]["tools"]), judged
    assert set(judged) == {"id", "kind", "source", "result", "evidence", "why"} and judged["source"] in ("explicit", "inferred")
    assert json.loads(json.dumps(v)) == v


def test_the_table_covers_every_kind_and_every_result():
    kinds = {row[1] for row in TABLE}
    assert kinds == set(understand.CRITERION_KINDS) and set(outcome.LABELS) == kinds
    assert {row[5] for row in TABLE} == set(outcome.RESULTS)
    assert outcome.STATUS_KINDS < kinds


def test_evidence_is_event_ids_tool_names_and_a_measured_fact_never_the_answer():
    secret = "the-answer-nobody-else-wrote-zx81"
    for request_, kind, evs, _, disk, _, _ in TABLE:
        final = f"{secret} is ready. {secret} again?"
        _, v = judge(request_, evs, final, disk, kind)
        assert secret not in json.dumps(v, ensure_ascii=False), (request_, v)
    judged, _ = judge("write the summary to /w/out.md", events(CREATE + (True,), VIEW + (True,)), "Done.", None, "file_changed")
    assert judged["evidence"] == {"events": [3, 5], "tools": ["str_replace_editor"]}  # the write's result and the read's


def test_the_verdict_and_the_line_for_the_human():
    wrote = events(CREATE + (True,), VIEW + (True,))
    v = outcome.assess(understand.read("write the summary to /w/out.md", None, TOOLS), wrote, "Done.", on_disk=lambda p: None)
    assert v["verdict"] == "verified" and v["blocking"] == [] and v["recovery"] == []
    assert v["evidence_status"] == "verified: file written and read back, the change read back"
    v = outcome.assess(understand.read("write the summary to /w/out.md", None, TOOLS), events(CREATE + (True,)), "Done.", on_disk=lambda p: None)
    assert v["verdict"] == "partly" and v["blocking"] == []
    assert v["evidence_status"] == "not checked: the written file, the change"
    r = understand.read("summarise the latest news in one sentence and write it to /w/out.md", None, TOOLS)
    v = outcome.assess(r, events(("research", {"query": "news"}, True)), "One. Two. Three.", on_disk=lambda p: ABSENT)
    assert v["verdict"] == "unmet" and len(v["blocking"]) == 2  # the length and the file: both stated, both decidable
    assert v["evidence_status"] == "not checked: the change; not met: the written file, the answer's length"
    assert [c["result"] for c in v["criteria"]] == ["unmet", "unmet", "unknown"]


def test_a_request_with_nothing_to_check_has_no_criteria_and_says_so():
    for text in ("hi", "who wrote Hamlet", "kemon acho", "is a tomato a fruit or a vegetable?"):
        v = outcome.assess(understand.read(text, None, TOOLS), [], "Shakespeare.")
        assert v["verdict"] == "no_criteria" and v["criteria"] == [] and v["blocking"] == [] and v["recovery"] == []
        assert v["evidence_status"] == outcome.NO_CRITERIA
        assert certainty.assess([], "SUCCESS", None, v) == {"level": "medium", "why": "from the model's own knowledge; no tool checked it"}
    assert outcome.assess(None, [], "x")["verdict"] == "no_criteria" and outcome.assess({}, [], "")["verdict"] == "no_criteria"


def test_an_assumed_criterion_never_blocks_and_an_unreadable_one_is_unknown():
    v = outcome.assess(understand.read("what is the latest news about SQLite", None, TOOLS), [], "3.50 is out.")
    assert v["verdict"] == "unmet" and v["blocking"] == []  # `sourced` is assumed from a word: it never changes a status
    broken = {"criteria": [{"id": "c1", "kind": "final_limit", "source": "explicit", "words": "x", "value": None},
                           {"id": "c2", "kind": "made_up", "source": "explicit", "words": "x", "value": 1}]}
    v = outcome.assess(broken, [], "x")
    assert [c["result"] for c in v["criteria"]] == ["unknown", "unknown"] and v["verdict"] == "partly" and v["blocking"] == []


def test_steps_are_reported_only_where_the_journal_can_decide():
    r = understand.read(f"first read {HERE}, then open firefox, then tell me which one is nicer", None, TOOLS)
    assert [s["do"] for s in r["steps"]] == [f"read {HERE}", "open firefox", "tell me which one is nicer"]
    v = outcome.assess(r, events(VIEW_HERE + (True,)), "The file.", on_disk=lambda p: None)
    assert [(s["n"], s["result"]) for s in v["steps"]] == [(1, "seen"), (2, "not_seen"), (3, "unknown")]
    assert v["steps"][0]["evidence"] == {"events": [3], "tools": ["str_replace_editor"]}
    v = outcome.assess(r, events(VIEW_HERE + (True,), ("desktop", {"action": "open", "target": "Firefox"}, True)), "x", on_disk=lambda p: None)
    assert [s["result"] for s in v["steps"]] == ["seen", "seen", "unknown"]
    v = outcome.assess(r, events(VIEW_HERE + (False,)), "x", on_disk=lambda p: None)
    assert [s["result"] for s in v["steps"]] == ["not_seen", "not_seen", "unknown"]  # a failed call is no evidence of the part


def test_recovery_names_the_next_action_from_the_criterion():
    def first(request_, evs, final, disk=None):
        v = outcome.assess(understand.read(request_, None, TOOLS), evs, final, on_disk=lambda p: disk)
        return v["recovery"][0]["action"], outcome.notice(v)

    action, line = first("write the summary to /w/out.md", events(CREATE + (True,)), "Done.")
    assert action == "read back /w/out.md to confirm the change"
    assert line == "Not fully done: /w/out.md was written and never read back. Next: read back /w/out.md to confirm the change."
    action, _ = first("write the summary to /w/out.md", events(), "Done.", ABSENT)
    assert action == "/w/out.md was never written: write it, then read it back"
    action, line = first("explain recursion in three sentences", [], "A. B. C. D. E.")
    assert action == "the count is 5 sentence(s), asked for at most 3: shorten the answer"
    assert line == ("Not fully done: the answer has 5 sentence(s), asked for at most 3. "
                    "Next: the count is 5 sentence(s), asked for at most 3: shorten the answer.")
    assert first("Reply with the single word: ready", [], "I am ready.")[0] == 'answer again in the form asked for: the single word "ready"'
    assert first("explain recursion in Bengali", [], "It calls itself.")[0] == "answer again in bengali"
    assert first("email the invoice to the client tomorrow", ledger(("recorded", None)), "Sent.")[0].startswith("check with a read-only step")
    assert first("what is the latest news about SQLite", [], "x")[0] == "read a source with a reading tool and answer from what it says"
    # a failed call that was never redone is named even when no criterion is about it
    v = outcome.assess(understand.read("who wrote Hamlet", None, TOOLS), events(("research", {"query": "hamlet"}, False)), "Shakespeare.")
    assert v["verdict"] == "no_criteria" and v["recovery"] == [{"criterion": None, "action": "redo the failed call or report it (research failed and was not redone)"}]
    assert outcome.notice(v) == ("Not fully done: a call failed and was not redone. "
                                 "Next: redo the failed call or report it (research failed and was not redone).")
    done = outcome.assess(understand.read("write the summary to /w/out.md", None, TOOLS), events(CREATE + (True,), VIEW + (True,)), "Done.", on_disk=lambda p: None)
    assert outcome.notice(done) is None


def test_a_claim_no_tool_stands_behind_is_claims_own_finding():
    v = outcome.assess(understand.read("tell Rahim I am late", None, TOOLS), [], "I have sent the message to Rahim.")
    assert v["claims"] == ["send"]
    assert outcome.assess(understand.read("hi", None, TOOLS), [], "Hello.")["claims"] == []
    played = events(("desktop", {"action": "media", "value": "play"}, True, "playing: a song"))
    assert outcome.assess(understand.read("play music", None, TOOLS), played, "The music is now playing.")["claims"] == []


def test_the_disk_is_asked_for_an_entry_never_for_contents(tmp_path):
    f = tmp_path / "a.txt"
    assert outcome.disk_state(str(f)) == ABSENT
    f.write_text("hello", encoding="utf-8")
    state = outcome.disk_state(str(f))
    assert state["exists"] and state["size"] == 5 and state["mtime"] > 0 and set(state) == {"exists", "size", "mtime"}
    assert outcome.disk_state("\0bad") is None
    # the default check through assess: the disk says the file is there, which is a fact and not a read-back
    evs = events(("str_replace_editor", {"command": "create", "path": str(f), "file_text": "hello"}, True))
    for e in evs:
        e["ts"] = state["mtime"] - 5
    v = outcome.assess(understand.read(f"write the summary to {f}", None, TOOLS), evs, "Done.")
    assert v["criteria"][0]["result"] == "unverified" and v["criteria"][0]["evidence"]["fact"] == "on disk: 5 bytes"
    f.unlink()
    assert outcome.assess(understand.read(f"write the summary to {f}", None, TOOLS), evs, "Done.")["criteria"][0]["result"] == "unmet"


def test_quality_run_70_a_python_write_is_not_a_reading():
    """deep2_data_pipeline: python_execute wrote report.json and nothing read it back; the certainty said "high, read
    from 2 successful tool reading(s)" because the write was classed as a reading."""
    from syrax import phases

    write = "import json, os\nf = open(os.path.join(base, 'report.json'), 'w')\njson.dump(rows, f)\nf.close()"
    for code in (write, "json.dump(d, fh)", "df.to_csv(p)", "open(p, mode='a')", "open(os.path.join(a, b), 'wb')", "open(p, 'w+')",
                 "open(p, 'x')", "Path(p).write_text('x')", "Path(p).write_bytes(b'x')", "df.to_json(p)", "shutil.copy(a, b)", "shutil.move(a, b)"):
        assert phases.phase_of_tool("python_execute", {"code": code}) == "act", code
    for code in ("print(open(p).read())", "x = open(os.path.join(a, 'r.txt'))", "print(json.dumps(d))", "open(p, 'r').read()", "print(1 + 1)",
                 "data = json.load(open(os.path.join(base, 'in.json'), 'rb'))"):
        assert phases.phase_of_tool("python_execute", {"code": code}) == "observe", code
    evs = events(py("print(open('/w/in.csv').read())") + (True,), py(write) + (True,))
    assert certainty.assess(evs) == {"level": "medium", "why": "the change was made but not read back afterwards"}
    judged, v = judge("build the report and write it to /w/report.json", evs, "Done.", {"exists": True, "size": 80, "mtime": 1004.0}, "file_changed")
    assert judged["result"] == "unverified" and v["recovery"][0]["action"] == "read back /w/report.json to confirm the change"
    assert [c["result"] for c in v["criteria"] if c["kind"] == "change_verified"] == ["unverified"]
    again = "\nprint(open(os.path.join(base, 'report.json')).read())"
    assert certainty.assess(events(py(write + again) + (True,))) == {"level": "high", "why": "the code that made the change read it back"}
    by_variable = events(py("p = base + '/report.json'\nopen(p, 'w').write(text)\nprint(open(p).read())") + (True,))
    # the path is in a variable: something was read after the write, and whether it was the file is not decidable
    assert certainty.assess(by_variable) == {"level": "medium", "why": "the change was made but not read back afterwards"}
    judged, _ = judge("fix the report", by_variable, "Done.", None, "change_verified")
    assert judged["result"] == "unknown"  # it read something after its write: not decidable, never met
    assert certainty.self_read("print(open('a.txt').read())") is None and certainty.self_read("open('a.txt', 'w').write('x')") is None


def test_the_switch(monkeypatch):
    assert outcome.enabled() is False  # conftest: the suite's tasks journal no verdict; the tests that want it switch it on
    monkeypatch.setenv("SYRAX_OUTCOME", "1")
    assert outcome.enabled() is True


def test_the_ledger_gives_the_share_of_finished_requests_whose_criteria_were_all_met(tmp_path):
    """Audit 2026-12-24: rise.verified_completions reads the verdict on task.completed; tasks without one are counted
    apart and are in no share."""
    import time

    from syrax import rise
    from syrax.journal import Journal

    j = Journal(tmp_path / "j.db")

    def ledger():
        return {m["id"]: m["last"] for m in rise.measure(tmp_path / "j.db", now=time.time() + 5)["metrics"]}["verified_completions"]

    assert ledger() == {"value": None, "detail": "not measured: no conversation task ended SUCCESS with a verdict"}
    for kind, status, verdict in (("conversation", "SUCCESS", "verified"), ("conversation", "SUCCESS", "verified"),
                                  ("conversation", "SUCCESS", "no_criteria"), ("conversation", "SUCCESS", "partly"),
                                  ("conversation", "SUCCESS", None),  # ended before the change
                                  ("conversation", "PARTIAL", "unmet"),  # not a SUCCESS: in no count
                                  ("eval", "SUCCESS", "verified")):  # SYRAX's own work: in no count
        t = j.start_task_sync("x", kind=kind)
        j.record_sync("final", {"text": "done"}, task_id=t)  # the journal takes no completion without a result
        j.record_sync("task.completed", {"status": status, **({"verdict": verdict} if verdict else {})}, task_id=t)
    assert ledger() == {"value": 50.0, "detail": "2/4 judged; no criteria 1, partly 1; 1 without a verdict"}
