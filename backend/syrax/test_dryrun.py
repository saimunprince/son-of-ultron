"""dryrun.py and handsyield.py (2026-12-24): a dry run does nothing and says what it would have done; SYRAX lets go
of the keyboard and mouse while the human uses them."""

import asyncio

import pytest

from syrax import desktop, dryrun, handsyield
from syrax import permissions as P


@pytest.mark.parametrize("text", [
    "dry run: open Notepad and type hello",
    "Do a dry-run of cleaning my Downloads folder",
    "show me how you would rename these files without actually doing it",
    "don't actually delete anything, tell me which files you would remove",
    "Just show me what you would do to close every window",
    "DRYRUN please: empty the trash",
])
def test_the_humans_words_ask_for_a_dry_run(text):
    assert dryrun.asked(text)


@pytest.mark.parametrize("text", [
    "open Notepad and type hello",
    "tell me a dry joke",
    "dry the list and run it",
    "no dry run this time, really open Notepad",
    "that was the dry run; now without a dry run: delete them",
    "",
])
def test_other_words_do_not(text):
    assert not dryrun.asked(text)


ACTS = [
    ("desktop", {"action": "click", "target": "10,10"}),
    ("desktop", {"action": "type_text", "value": "hello"}),
    ("desktop", {"action": "launch_app", "target": "Notepad"}),
    ("desktop", {"action": "trash", "target": "/tmp/x.txt"}),
    ("python_execute", {"code": "open('a.txt', 'w').write('x')"}),
    ("python_execute", {"code": "import os\nos.remove('a.txt')"}),
    ("str_replace_editor", {"command": "create", "path": "a.txt", "file_text": "x"}),
]


@pytest.mark.parametrize("tool,args", ACTS)
def test_in_a_dry_run_nothing_that_acts_passes_the_gate(tool, args):
    d = P.classify(tool, args)
    v = P.decide(d, "conversation", "dry run: tidy my desktop and delete /tmp/x.txt")
    assert v.action == "refuse"
    assert v.reason.startswith("DRY RUN, nothing was done. This step would have been: ")
    assert (d.reason or d.tool)[:40] in v.reason


@pytest.mark.parametrize("tool,args", [
    ("desktop", {"action": "screenshot"}),
    ("desktop", {"action": "find_text", "target": "Save"}),
    ("desktop", {"action": "window", "value": "list"}),
    ("python_execute", {"code": "print(1)"}),
])
def test_reading_stays_open_in_a_dry_run(tool, args):
    assert P.decide(P.classify(tool, args), "conversation", "dry run: press Save").action == "allow"


def test_without_the_words_the_gate_decides_as_before():
    d = P.classify("desktop", {"action": "launch_app", "target": "Notepad"})
    assert "DRY RUN" not in P.decide(d, "conversation", "open Notepad").reason


def test_a_dry_run_is_the_humans_only():
    # SYRAX's own work has none: words it wrote itself or read somewhere do not change how the gate decides
    d = P.classify("python_execute", {"code": "print(1)\nopen('a.txt', 'w').write('x')"})
    for kind in ("autonomous", "eval"):
        assert "DRY RUN" not in P.decide(d, kind, "dry run: write a.txt").reason
    assert not dryrun.active("autonomous", "dry run: x")


def test_the_standing_switch(monkeypatch):
    d = P.classify("desktop", {"action": "launch_app", "target": "Notepad"})
    monkeypatch.setenv("SYRAX_DRY_RUN", "1")
    assert P.decide(d, "conversation", "open Notepad").reason.startswith("DRY RUN")
    assert "DRY RUN" not in P.decide(d, "autonomous", "open Notepad").reason
    monkeypatch.setenv("SYRAX_DRY_RUN", "0")
    assert "DRY RUN" not in P.decide(d, "conversation", "open Notepad").reason


def test_host_harm_is_named_as_harm_even_in_a_dry_run():
    d = P.classify("python_execute", {"code": "import shutil\nshutil.rmtree('C:/Windows')"})
    if d.harm:
        assert "DRY RUN" not in P.decide(d, "conversation", "dry run: clean the disk").reason


# ——— letting go of the keyboard and mouse ———

class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


@pytest.fixture
def yielding(monkeypatch):
    monkeypatch.setenv("SYRAX_HANDS_YIELD", "1")
    handsyield.reset()
    yield
    handsyield.reset()


def test_the_first_step_is_never_held(yielding):
    c = Clock()
    assert handsyield.before(reader=lambda: 0.1, clock=c, sleep=c.sleep) == ""  # the human has just typed the request


def test_no_input_since_syraxs_own_step_goes_on(yielding):
    c = Clock()
    handsyield.done(now=c.t)
    c.t += 3.0
    assert handsyield.before(reader=lambda: 3.0, clock=c, sleep=c.sleep) == ""  # the last input was SYRAX's own
    assert handsyield.before(reader=lambda: 2.7, clock=c, sleep=c.sleep) == ""  # inside the margin: still its own


def test_the_human_took_the_mouse_and_let_go_syrax_waits_then_goes_on(yielding):
    c = Clock()
    handsyield.done(now=c.t)
    c.t += 3.0
    touched = c.t - 0.2  # the human moved the mouse 0.2 s ago, then stopped
    note = handsyield.before(reader=lambda: c.t - touched, clock=c, sleep=c.sleep)
    assert note.startswith(" (Waited ") and "the human was using the keyboard or mouse" in note
    assert handsyield.QUIET_S - 0.5 <= c.t - 1003.0 <= handsyield.QUIET_S + 0.5


def test_the_human_keeps_working_the_step_is_not_done(yielding):
    c = Clock()
    handsyield.done(now=c.t)
    c.t += 3.0
    with pytest.raises(handsyield.Yielded) as e:
        handsyield.before(reader=lambda: 0.1, clock=c, sleep=c.sleep)  # still typing, every time it is read
    assert "this step was NOT done" in str(e.value)
    assert c.t - 1003.0 >= handsyield.WAIT_S


def test_an_old_run_and_an_unreadable_idle_time_hold_nothing(yielding):
    c = Clock()
    handsyield.done(now=c.t)
    c.t += handsyield.RECENT_S + 5
    assert handsyield.before(reader=lambda: 0.1, clock=c, sleep=c.sleep) == ""  # not one run any more
    handsyield.done(now=c.t)
    c.t += 3.0
    assert handsyield.before(reader=lambda: None, clock=c, sleep=c.sleep) == ""  # cannot be read here

    def broken():
        raise OSError("no session bus")

    assert handsyield.before(reader=broken, clock=c, sleep=c.sleep) == ""


def test_the_switch_turns_it_off(yielding, monkeypatch):
    c = Clock()
    handsyield.done(now=c.t)
    c.t += 3.0
    monkeypatch.setenv("SYRAX_HANDS_YIELD", "0")
    assert handsyield.before(reader=lambda: 0.1, clock=c, sleep=c.sleep) == ""


def test_the_desktop_tool_does_not_press_while_the_human_works(yielding, monkeypatch):
    pressed = []
    monkeypatch.setattr(handsyield, "WAIT_S", 0.3)
    monkeypatch.setattr("syrax.attention.read_idle_s", lambda: 0.05)  # the human is at the keyboard throughout
    tool = desktop.DesktopControl()

    def press(spec):
        pressed.append(spec)
        return f"Pressed {spec}."

    first = asyncio.run(tool._hands(press, "ctrl+s"))
    assert first.output == "Pressed ctrl+s." and pressed == ["ctrl+s"]  # the first step of the run goes
    handsyield.done(now=__import__("time").time() - 2.0)  # ...it ended two seconds ago, and the human typed since
    second = asyncio.run(tool._hands(press, "enter"))
    assert second.error and "the human is using the keyboard or mouse" in second.error
    assert pressed == ["ctrl+s"]  # enter never went out


def test_the_desktop_tool_says_when_it_waited(yielding, monkeypatch):
    import time

    start = time.time()
    monkeypatch.setattr(handsyield, "QUIET_S", 0.4)
    monkeypatch.setattr("syrax.attention.read_idle_s", lambda: time.time() - start)  # the human stopped just now
    handsyield.done(now=start - 2.0)
    done = asyncio.run(desktop.DesktopControl()._hands(lambda: "Clicked."))
    assert done.output.startswith("Clicked. (Waited ") and not done.error


# ——— a whole task through the real agent and gate (the brain, the window reader and the keyboard are faked) ———

from syrax.journal import get_journal  # noqa: E402
from syrax.test_bridge import call, reply, script  # noqa: E402,F401
from syrax.test_desktop_sends import front, hands, run  # noqa: E402,F401


def test_live_a_dry_run_types_and_presses_nothing_and_the_brain_reads_what_it_would_have_been(script, hands, front):
    front["w"] = {"title": "Untitled - Notepad", "process": "notepad.exe", "pid": 9}
    script.queue = [call("desktop", {"action": "type_text", "value": "hello"}, cid="t"),
                    call("desktop", {"action": "hotkey", "value": "ctrl+s"}, cid="k"),
                    reply("Dry run, nothing was changed. 1. type hello into Notepad. 2. press ctrl+s."),
                    reply("(spare)")]
    task, seen = run("dry run: type hello into Notepad and save it")
    assert hands["done"] == []  # nothing was typed, nothing was pressed
    assert not any(e["type"] == "ask" for e in seen)  # a dry run asks nobody for permission: there is nothing to permit
    events = get_journal().events(task["task_id"])
    told = [str(e["payload"].get("output") or "") for e in events if e["type"] in ("tool.failed", "tool.completed")]
    assert len(told) >= 2 and all("DRY RUN, nothing was done. This step would have been: desktop" in t for t in told[:2])
    assert "nothing was changed" in (task["result"] or "")


def test_live_the_same_request_without_the_words_types(script, hands, front):
    front["w"] = {"title": "Untitled - Notepad", "process": "notepad.exe", "pid": 9}
    script.queue = [call("desktop", {"action": "type_text", "value": "hello"}, cid="t"), reply("Typed hello into Notepad."), reply("(spare)")]
    run("type hello into Notepad")
    assert hands["done"] == [("type", "hello")]
