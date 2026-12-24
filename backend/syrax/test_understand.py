"""The intent record (2026-12-24): what a request's words state, what SYRAX assumes, and what can be read two ways."""

import asyncio
import json
import os
import time

import pytest

os.environ.setdefault("SYRAX_DISABLE_BROWSER_USE", "1")

from syrax import core as core_mod  # noqa: E402
from syrax import understand  # noqa: E402
from syrax.test_complexity import Agent, Router  # noqa: E402
from syrax.test_queue_stall import make  # noqa: E402

TOOLS = ["desktop", "research", "release"]


def read(text, previous=None):
    return understand.read(text, previous, TOOLS)


def stated(record):
    return {(i["what"], i["words"]) for i in record["explicit"]}


def assumed(record):
    return {i["what"]: i["value"] for i in record["inferred"]}


def flags(record):
    return [a["flag"] for a in record["ambiguities"]]


# request, the request before it, then what the record must hold: kind, level, explicit (what, words) pairs, inferred
# {what: value} pairs, ambiguity flags, confidence, and whether it asks to clarify first
TABLE = [
    ("hi", None, "chat", "simple", set(), {}, [], "medium", False),
    ("who wrote Hamlet", None, "chat", "simple", set(), {}, [], "medium", False),
    ("kemon acho", None, "chat", "simple", set(), {}, [], "medium", False),
    ("what time is it", None, "chat", "normal", set(), {"instant": "time"}, [], "medium", False),
    ("is it raining", None, "chat", "normal", set(), {}, [], "medium", False),
    ("Reply with the single word: ready", None, "chat", "simple", {("answer_form", "Reply with the single word: ready")}, {}, [], "high", False),
    ("summarise the news in three sentences by 5pm", None, "research", "normal", {("time", "by 5pm"), ("count", "in three sentences")},
     {"kind": "research"}, [], "high", False),
    ("explain recursion in Bengali, in one sentence", None, "chat", "normal", {("language", "in Bengali"), ("count", "in one sentence")}, {}, [], "high", False),
    ("banglay bolo python ki", None, "code", "normal", {("language", "banglay")}, {}, [], "high", False),
    ("tumi ki ki korte paro? 3 line e bolo", None, "code", "normal", {("count", "3 line")}, {"reply_language": "banglish"}, [], "high", False),
    ("at most 5 results, never use the browser", None, "chat", "simple", {("count", "at most 5 results"), ("prohibition", "never use the browser")}, {}, [], "high", False),
    ("rename notes.txt to ideas.txt but don't touch the backup", None, "code", "normal", {("prohibition", "don't touch the backup")},
     {"effect": "changes something"}, [], "high", False),
    ("kal sokal 9 tar moddhe report ta pathao, kintu attachment chara", None, "chat", "hard",
     {("time", "kal"), ("time", "9 tar moddhe"), ("prohibition", "kintu attachment chara")}, {"effect": "sends something out"}, [], "high", False),
    ("email the invoice to the client tomorrow", None, "chat", "normal", {("time", "tomorrow")}, {"effect": "sends something out"}, [], "high", False),
    ("Using the desktop tool, report how many CPU cores this machine has", None, "desktop", "hard",
     {("tool", "Using the desktop tool, report how many CPU cores this machine has")}, {"kind": "desktop"}, [], "high", False),
    ("research the latest news about SQLite and cite sources", None, "research", "hard", {("tool", "research the latest news about SQLite and cite sources")}, {}, [], "high", False),
    ("open firefox", None, "desktop", "normal", set(), {"kind": "desktop"}, [], "medium", False),
    ("amar laptop ta slow keno", None, "chat", "normal", set(), {"reply_language": "banglish"}, [], "medium", False),
    # a destructive verb with a vague target
    ("delete the old files", None, "code", "normal", set(), {"effect": "destroys something"}, ["vague_destructive_target"], "low", True),
    ("clean up everything", None, "chat", "normal", set(), {"effect": "destroys something"}, ["vague_destructive_target"], "low", True),
    ("purono file gulo muche dao", None, "code", "normal", set(), {"effect": "destroys something", "reply_language": "banglish"},
     ["vague_destructive_target"], "low", True),
    ("can you delete everything please", None, "code", "normal", set(), {"effect": "destroys something"}, ["vague_destructive_target"], "low", True),
    ("delete those old files", "list the files in downloads older than a year", "code", "normal", set(),
     {"continues": "the previous request"}, ["vague_destructive_target"], "low", False),  # a continuation is never held up
    ("sob kichu kore felo", None, "chat", "normal", set(), {"reply_language": "banglish"}, [], "medium", False),  # "get it all done": no deletion
    # an action with no object, a word that points at nothing
    ("delete", None, "code", "normal", set(), {"effect": "destroys something"}, ["no_object"], "low", True),
    ("send it", None, "chat", "normal", set(), {"effect": "sends something out"}, ["no_object"], "low", True),
    ("fix", None, "chat", "normal", set(), {"effect": "changes something"}, ["no_object"], "low", True),
    ("eta muche dao", None, "chat", "normal", set(), {"effect": "destroys something"}, ["no_object"], "low", True),
    ("fix it", "there is a bug in app.py line 3", "chat", "normal", set(), {"continues": "the previous request"}, [], "medium", False),
    ("yes do it", None, "chat", "normal", set(), {}, ["dangling_reference"], "low", True),
    ("yes do it", "delete the build folder", "chat", "normal", set(), {"continues": "the previous request"}, [], "medium", False),
    ("what is this", None, "chat", "normal", set(), {}, ["dangling_reference"], "medium", False),  # a question: nothing to hold up
    ("ok", None, "chat", "normal", set(), {}, [], "medium", False),  # an acknowledgement, not an instruction
    ("remember that I like tea", None, "chat", "normal", set(), {}, [], "medium", False),
    ("it didn't work", "play some music", "chat", "normal", set(), {"dispute": "the last answer or action is denied", "continues": "the previous request"}, [], "medium", False),
    # two alternatives with no choice
    ("save the report as pdf or docx", None, "chat", "hard", set(), {"effect": "changes something"}, ["unchosen_alternatives"], "low", True),
    ("save the notes as pdf or docx, whichever is smaller", None, "chat", "normal", set(), {}, [], "medium", False),
    ("is a tomato a fruit or a vegetable?", None, "chat", "simple", set(), {}, [], "medium", False),
    ("should I use pdf or docx", None, "chat", "normal", set(), {}, [], "medium", False),
    ("how do I delete a file", None, "code", "normal", set(), {}, [], "medium", False),
]


@pytest.mark.parametrize("text,previous,kind,level,explicit,inferred,ambiguous,confidence,clarify", TABLE)
def test_the_record_of_each_request(text, previous, kind, level, explicit, inferred, ambiguous, confidence, clarify):
    r = read(text, previous)
    assert (r["kind"], r["level"]) == (kind, level), r
    assert explicit <= stated(r), r["explicit"]
    assert inferred.items() <= assumed(r).items(), r["inferred"]
    assert flags(r) == ambiguous, r["ambiguities"]
    assert r["confidence"] == confidence and r["why"], r
    assert bool(r["clarify"]) == clarify and bool(understand.note(r)) == clarify, r
    if not explicit:
        assert not {w for w, _ in stated(r)} - {"count", "time"}, r["explicit"]  # nothing is stated that the row does not list


def test_the_record_is_json_with_every_field_and_its_goal_is_the_requests_own_words():
    assert len(TABLE) >= 25
    for text, previous, *_ in TABLE:
        r = read(text, previous)
        assert json.loads(json.dumps(r)) == r
        assert set(r) == {"goal", "kind", "level", "explicit", "inferred", "ambiguities", "confidence", "why", "clarify"}
        assert r["goal"] == text and r["confidence"] in ("high", "medium", "low")
        assert all(set(i) == {"what", "value", "words"} and i["words"] for i in r["explicit"])
        assert all(set(i) == {"what", "value", "basis"} and i["basis"] for i in r["inferred"])
        assert all(set(a) == {"flag", "words"} and a["flag"] in understand.FLAGS and a["words"] for a in r["ambiguities"])
    long = read("word " * 500 + "\nsecond line")
    assert len(long["goal"]) == understand.GOAL_MAX and "\n" not in long["goal"]
    assert read("") ["goal"] == "" and read(None)["confidence"] == "medium"


def test_what_is_stated_and_what_is_assumed_never_mix():
    for text, previous, *_ in TABLE:
        r = read(text, previous)
        assert not {i["what"] for i in r["explicit"]} & {i["what"] for i in r["inferred"]}, r
        for i in r["explicit"]:  # every explicit item quotes words that are in the request
            assert i["words"].lower() in " ".join(text.split()).lower(), (text, i)
    # the same thing, once said and once assumed: the language of the reply
    said, guessed = read("banglay bolo python ki"), read("tumi ki ki korte paro")
    assert ("language", "banglay") in stated(said) and "reply_language" not in assumed(said)
    assert "language" not in {w for w, _ in stated(guessed)} and assumed(guessed)["reply_language"] == "banglish"
    # the kind of work is always an assumption, with the word it rests on; a named tool is a statement
    named, unnamed = read("Using the desktop tool, how many CPU cores are there"), read("how many CPU cores are there")
    assert "tool" in {w for w, _ in stated(named)} and "tool" not in {w for w, _ in stated(unnamed)}
    assert assumed(unnamed)["kind"] == "desktop" and '"cpu" is a word for desktop work' in [i["basis"] for i in unnamed["inferred"]]
    # a deadline in words is stated; that a request continues the one before is assumed, and only when there is one
    assert ("time", "by 5pm") in stated(read("send the report by 5pm")) and "time" not in assumed(read("send the report by 5pm"))
    alone, after = read("do that again"), read("do that again", "resize the photos in ~/pics")
    assert "continues" not in assumed(alone) and assumed(after)["continues"] == "the previous request"
    assert 'resize the photos in ~/pics' in next(i["basis"] for i in after["inferred"] if i["what"] == "continues")
    assert "continues" not in {w for w, _ in stated(after)}
    assert flags(alone) == ["dangling_reference"] and flags(after) == []


def test_files_a_patch_and_an_exact_form_are_read_by_the_existing_helpers(tmp_path):
    f = tmp_path / "notes.txt"
    f.write_text("x", encoding="utf-8")
    r = read(f"delete {f} and everything in it")
    assert ("path", str(f)) in stated(r) and flags(r) == [] and r["confidence"] == "high"  # the target is named: not vague
    new = read(f"write the summary to {tmp_path}/out.md")  # a file still to be created: the words name the file
    assert [(i["value"], i["words"]) for i in new["explicit"] if i["what"] == "path"] == [(str(tmp_path), f"{tmp_path}/out.md")]
    patch = "Apply exactly this patch, do not rewrite it:\n--- a/app.py\n+++ b/app.py\n@@ -1,1 +1,1 @@\n-x = 1\n+x = 2\n"
    p = read(patch)
    assert [i["value"] for i in p["explicit"] if i["what"] == "patch"] == [["app.py"]] and p["confidence"] == "high"
    form = read("What is 17 * 3? Number only.")
    assert [(i["value"], i["words"]) for i in form["explicit"] if i["what"] == "answer_form"] == [("a number only", "Number only.")]


def test_the_note_is_one_line_only_when_the_record_asks_to_clarify():
    r = read("delete the old files")
    assert r["clarify"] == '"delete the old": which ones exactly? Name the files or the folder.'
    assert understand.note(r) == ('The request is ambiguous: it destroys something and does not say exactly what ("delete the old"). '
                                  "Ask the human one short question before changing anything.")
    assert understand.note(read("what is this")) is None and understand.note(read("hi")) is None and understand.note(None) is None
    assert understand.note(read("delete those old files", "list the old files")) is None


def test_the_request_before_is_the_last_one_when_it_is_recent():
    now = time.time()
    assert understand.previous_of([{"ts": now - 5000, "user": "a"}, {"ts": now - 60, "user": " fix app.py "}], now) == "fix app.py"
    assert understand.previous_of([{"ts": now - understand.PREVIOUS_WITHIN_S - 1, "user": "old"}], now) is None
    assert understand.previous_of([], now) is None


def prepared(tmp_path, monkeypatch, text, before=None, kind="conversation", on=True):
    monkeypatch.setenv("SYRAX_UNDERSTAND", "1" if on else "0")  # off for the rest of the suite (conftest)
    c, _ = make(tmp_path)
    router = Router()
    monkeypatch.setattr(core_mod, "get_router", lambda: router)
    c.agent = Agent()
    seen = []

    async def run(request, said):
        seen.append(request)

    monkeypatch.setattr(c, "_run", run)

    async def go():
        if before:
            old = await c.journal.start_task(before, kind="conversation")
            await c.journal.record("final", {"text": "done"}, task_id=old)
            await c.journal.record("task.completed", {"status": "SUCCESS", "result": "done"}, task_id=old)
        tid = await c.journal.start_task(text, kind=kind)
        running = core_mod.Running(task_id=tid, goal=text, session_id=None, kind=kind)
        await c._prepare(running, text)
        c._launch(text, text)
        await c.current.task
        c._disarm_deadline()
        await c._prepare(core_mod.Running(task_id=tid, goal=text, session_id=None, kind=kind), None)  # a resume: no second record
        return tid

    tid = asyncio.run(go())
    return c, seen, [e["payload"] for e in c.journal.events(tid, 50) if e["type"] == "task.intent"]


def test_the_core_journals_the_record_once_and_an_ambiguous_change_carries_the_note(tmp_path, monkeypatch):
    c, seen, intents = prepared(tmp_path, monkeypatch, "delete the old files")
    assert intents == [understand.read("delete the old files", None)]
    assert intents[0]["confidence"] == "low" and intents[0]["clarify"]
    assert seen == ["delete the old files\n\n[SYRAX note, not the human's words] " + understand.note(intents[0])]


def test_a_continuation_and_a_clear_request_carry_no_note(tmp_path, monkeypatch):
    c, seen, intents = prepared(tmp_path / "a", monkeypatch, "fix it", before="there is a bug in app.py")
    assert seen == ["fix it"] and len(intents) == 1 and intents[0]["ambiguities"] == [] and intents[0]["clarify"] is None
    assert {"what": "continues", "value": "the previous request",
            "basis": '"it" leans on what came before, and the request before it was "there is a bug in app.py"'} in intents[0]["inferred"]
    c, seen, intents = prepared(tmp_path / "b", monkeypatch, "fix it")  # the same words with nothing before them
    assert intents[0]["ambiguities"] == [{"flag": "no_object", "words": "fix it"}] and "[SYRAX note" in seen[0]
    c, seen, intents = prepared(tmp_path / "c", monkeypatch, "who wrote Hamlet")
    assert seen == ["who wrote Hamlet"] and intents[0]["confidence"] == "medium"


def test_own_work_and_the_switch_journal_nothing(tmp_path, monkeypatch):
    c, seen, intents = prepared(tmp_path / "a", monkeypatch, "delete the old files", kind="autonomous")
    assert intents == [] and seen == ["delete the old files"]
    c, seen, intents = prepared(tmp_path / "b", monkeypatch, "delete the old files", on=False)
    assert intents == [] and seen == ["delete the old files"]


def test_the_journals_copy_of_the_record_is_masked_and_a_refusing_journal_stops_nothing(tmp_path, monkeypatch):
    from syrax.journal import JournalError

    secret = "sk-" + "a1B2c3D4e5F6g7H8i9J0" * 2
    c, seen, intents = prepared(tmp_path / "a", monkeypatch, f"delete the old files, the key is {secret}")
    assert secret not in json.dumps(intents) and intents[0]["ambiguities"]
    assert secret in seen[0]  # the agent gets the human's words as they are, as before

    monkeypatch.setenv("SYRAX_UNDERSTAND", "1")
    c, _ = make(tmp_path / "b")
    router = Router()
    monkeypatch.setattr(core_mod, "get_router", lambda: router)
    c.agent = Agent()
    real = c.journal.record

    async def record(type_, *a, **k):
        if type_ == "task.intent":
            raise JournalError("disk full")
        return await real(type_, *a, **k)

    async def go():
        tid = await c.journal.start_task("delete the old files", kind="conversation")
        monkeypatch.setattr(c.journal, "record", record)
        running = core_mod.Running(task_id=tid, goal="delete the old files", session_id=None, kind="conversation")
        await c._prepare(running, "delete the old files")
        return running

    running = asyncio.run(go())
    assert c.current is running and running.intent_note is None  # the task starts; a record that was not kept asks nothing


def test_a_relative_that_and_a_text_format_are_not_ambiguous():
    # live probe 2026-12-24: these everyday requests were told to ask a question back
    for text in ("write a python script that prints primes", "format all the dates nicely", "email Rahim that I'll be late"):
        r = understand.read(text)
        assert not r["ambiguities"] and r["clarify"] is None, (text, r["ambiguities"])
    assert [a["flag"] for a in understand.read("do that")["ambiguities"]] == ["dangling_reference"]
    assert [a["flag"] for a in understand.read("format the old usb drive")["ambiguities"]] == ["vague_destructive_target"]
