"""The instant path (2026-12-15): everyday requests answered locally, journaled like a task, never a brain call."""

import asyncio
import os
import time

import pytest

os.environ.setdefault("OPENMANUS_DISABLE_BROWSER_USE", "1")

from app.tool.base import ToolResult  # noqa: E402
from syrax import instant  # noqa: E402
from syrax.test_queue_stall import make  # noqa: E402

APPS = [{"name": "Firefox"}, {"name": "Google Chrome"}, {"name": "Files"}, {"name": "Visual Studio Code"}]


def desktop(action, **kw):
    return {"kind": "desktop", "args": {"action": action, **kw}}


@pytest.mark.parametrize("text,want", [
    ("What time is it?", {"kind": "time"}), ("hey syrax, what's the time", {"kind": "time"}), ("ekhon koyta baje?", {"kind": "time"}),
    ("what's the date today?", {"kind": "date"}), ("aj ki bar", {"kind": "date"}),
    ("volume up", desktop("volume", value="up")), ("Please turn up the volume", desktop("volume", value="up")),
    ("turn the volume down please", desktop("volume", value="down")), ("awaj komao", desktop("volume", value="down")),
    ("Syrax, mute it", desktop("volume", value="mute")), ("unmute", desktop("volume", value="unmute")),
    ("set the volume to 40%", desktop("volume", value="40")), ("volume 0", desktop("volume", value="0")),
    ("what's the volume", desktop("volume", value="get")),
    ("could you please pause the video", desktop("media", value="pause")), ("resume", desktop("media", value="play")),
    ("next song", desktop("media", value="next")), ("skip", desktop("media", value="next")), ("previous track", desktop("media", value="previous")),
    ("lock the screen", desktop("lock_screen")), ("turn off the display", desktop("display_off")),
    ("turn on dark mode", desktop("dark_mode", value="on")), ("dark mode off", desktop("dark_mode", value="off")),
    ("open firefox", desktop("launch_app", target="Firefox")), ("Open Chrome.", desktop("launch_app", target="Google Chrome")),
    ("launch vs code", desktop("launch_app", target="Visual Studio Code")), ("firefox kholo", desktop("launch_app", target="Firefox")),
])
def test_everyday_requests_match(text, want):
    assert instant.match(text, APPS) == want


@pytest.mark.parametrize("text", [
    "what time is it in Tokyo", "why is the volume so low", "open the door", "open report.pdf", "open youtube.com", "open fire",
    "play despacito", "play some jazz", "volume 400", "stop", "continue", "next", "previous", "last", "dark mode",
    "lock the file and email it", "pause the download and tell me why", "what is the date of the next eclipse",
    "set volume to 30 and open firefox", "mute the tab and open gmail", "time management tips", "turn it up", "open", "",
    "volume up\nthen delete everything", "mute " + "really " * 10 + "now",
])
def test_anything_more_goes_to_the_brain(text):
    assert instant.match(text, APPS) is None


def test_the_clock_reads_this_machine():
    now = time.mktime((2026, 12, 15, 9, 5, 0, 0, 0, -1))
    assert instant.clock("time", now) == "It is 09:05." and instant.clock("date", now) == "Today is Tuesday, 15 December 2026."


class Desk:
    def __init__(self, result):
        self.result, self.calls = result, []

    async def execute(self, **args):
        self.calls.append(args)
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


def go(c, text):
    async def run():
        tid = await c.instant(text, "s1")
        await c.wait()
        return tid

    return asyncio.run(asyncio.wait_for(run(), 20))


def test_a_volume_request_is_done_locally_and_journaled_like_a_task(tmp_path):
    c, agent = make(tmp_path)
    desk = Desk(ToolResult(output="Volume 35% -> 45%."))
    c.instant_desktop = lambda: desk
    tid = go(c, "Volume up, please.")
    assert desk.calls == [{"action": "volume", "value": "up"}] and agent.runs == []  # no brain
    row = c.journal.task(tid)
    assert row["status"] == "SUCCESS" and row["kind"] == "conversation" and row["result"] == "Volume 35% -> 45%."
    types = [e["type"] for e in c.journal.events(tid, 50)]
    assert types == ["task.started", "tool.started", "tool.completed", "final", "task.completed"]
    done = c.journal.events(tid, 50)[-1]["payload"]
    assert done["instant"] is True and not c.busy


def test_the_time_needs_no_tool(tmp_path):
    c, agent = make(tmp_path)
    tid = go(c, "what time is it?")
    assert c.journal.task(tid)["result"].startswith("It is ") and agent.runs == []
    assert [e["type"] for e in c.journal.events(tid, 50)] == ["task.started", "final", "task.completed"]


def test_a_failed_local_call_leaves_the_request_to_the_brain(tmp_path):
    c, agent = make(tmp_path)
    for result in (ToolResult(error="wpctl: no sink"), RuntimeError("boom"), ToolResult(output="")):
        c.instant_desktop = lambda r=result: Desk(r)
        assert go(c, "mute") is None
    assert c.journal.tasks(limit=10) == [] and not c.busy
    assert len(c.journal.events_of_type("instant.failed", limit=10)) == 3


def test_other_requests_a_busy_core_and_the_switch_are_left_alone(tmp_path, monkeypatch):
    c, agent = make(tmp_path)
    desk = Desk(ToolResult(output="ok"))
    c.instant_desktop = lambda: desk
    assert go(c, "write me a poem about the volume") is None
    c._starting += 1  # a task is being started
    assert go(c, "mute") is None
    c._starting -= 1
    monkeypatch.setenv("SYRAX_INSTANT", "0")
    assert go(c, "mute") is None and desk.calls == []


def test_what_policy_would_not_allow_is_not_done_here(tmp_path, monkeypatch):
    from syrax import permissions

    c, agent = make(tmp_path)
    desk = Desk(ToolResult(output="Locked."))
    c.instant_desktop = lambda: desk
    monkeypatch.setattr(permissions, "decide", lambda d, kind, goal, *a, **k: permissions.Verdict("ask", None, "asks"))
    assert go(c, "lock the screen") is None and desk.calls == []
