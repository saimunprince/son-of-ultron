"""quietmode.py (2026-12-24): SYRAX does not speak up unasked in a meeting, while recording, or when told not to."""

import asyncio
import time

import pytest

from syrax import permissions as P
from syrax import proactive, quietmode
from syrax.journal import Journal


@pytest.fixture
def j(tmp_path):
    journal = Journal(tmp_path / "j.db")
    yield journal
    journal.close()


def tool(j, now):
    return quietmode.QuietModeTool(journal_provider=lambda: j, clock=lambda: now)


def run(coro):
    return asyncio.run(coro)


def test_nothing_set_nothing_seen_is_not_quiet(j):
    assert quietmode.said(j) is None and quietmode.active(j) is None
    assert run(tool(j, time.time()).execute("status")).output.startswith("Not quiet")


def test_the_human_turns_a_mode_on_and_it_ends_by_itself(j):
    now = 1_800_000_000.0
    out = run(tool(j, now).execute("on", mode="meeting")).output
    assert out.startswith("Meeting mode is on until ") and "(60 min)" in out
    assert quietmode.said(j, now + 59 * 60) == {"mode": "meeting", "until": now + 3600}
    assert "meeting mode until" in quietmode.active(j, now + 60) and "the human set it" in quietmode.active(j, now + 60)
    assert quietmode.said(j, now + 61 * 60) is None and quietmode.active(j, now + 61 * 60) is None


def test_minutes_defaults_and_the_ceiling(j):
    now = 1_800_000_000.0
    assert "(120 min)" in run(tool(j, now).execute("on", mode="recording")).output
    assert "(25 min)" in run(tool(j, now).execute("on", mode="gaming", minutes=25)).output
    run(tool(j, now).execute("on", minutes=100000))  # no mode: do not disturb; never longer than twelve hours
    assert quietmode.said(j, now) == {"mode": "do_not_disturb", "until": now + quietmode.MAX_MIN * 60}
    assert run(tool(j, now).execute("on", mode="nap")).error
    assert run(tool(j, now).execute("on", minutes="soon")).error


def test_off_ends_it_and_says_when_nothing_was_set(j):
    now = 1_800_000_000.0
    run(tool(j, now).execute("on", mode="recording"))
    assert run(tool(j, now + 5).execute("off")).output == "Recording mode is off."
    assert quietmode.active(j, now + 6) is None
    assert run(tool(j, now + 7).execute("off")).output == "No quiet mode was set."


def test_a_recorder_or_a_call_program_at_the_microphone_is_seen():
    assert quietmode.seen(lambda: ["bash", "obs"], lambda: []) == "recording (OBS is running)"
    assert quietmode.seen(lambda: ["bash"], lambda: ["zoom"]) == "a call (Zoom uses the microphone)"
    assert quietmode.seen(lambda: [], lambda: ["/usr/bin/telegram-desktop"]) == "a call (Telegram uses the microphone)"
    assert quietmode.seen(lambda: [], lambda: ["ms-teams.exe"]) == "a call (Microsoft Teams uses the microphone)"


def test_a_browser_or_a_remote_desktop_at_the_microphone_is_not_a_call():
    # the browser's stream may be SYRAX's own wake-word listener; a remote desktop holds the microphone all day
    assert quietmode.seen(lambda: ["chrome", "rustdesk", "zoom"], lambda: ["chrome", "firefox", "rustdesk"]) is None


def test_what_is_seen_holds_only_with_the_switch(j, monkeypatch):
    monkeypatch.setattr(quietmode, "seen", lambda: "recording (OBS is running)")
    monkeypatch.setattr(quietmode, "_cache", (0.0, None))
    assert quietmode.active(j) is None  # conftest: SYRAX_QUIET_DETECT=0
    monkeypatch.setenv("SYRAX_QUIET_DETECT", "1")
    assert quietmode.active(j) == "recording (OBS is running)"
    out = run(tool(j, time.time()).execute("off")).output
    assert out == "No quiet mode was set. SYRAX still keeps quiet by itself: recording (OBS is running)."


def test_what_the_human_said_comes_before_what_is_seen(j, monkeypatch):
    monkeypatch.setenv("SYRAX_QUIET_DETECT", "1")
    monkeypatch.setattr(quietmode, "seen", lambda: "recording (OBS is running)")
    monkeypatch.setattr(quietmode, "_cache", (0.0, None))
    now = time.time()
    run(tool(j, now).execute("on", mode="gaming"))
    assert quietmode.active(j, now).startswith("gaming mode until ")


def test_only_the_human_turns_it_on_or_off():
    on = P.classify("quiet_mode", {"action": "on", "mode": "meeting"})
    off = P.classify("quiet_mode", {"action": "off"})
    status = P.classify("quiet_mode", {"action": "status"})
    assert (on.level, off.level, status.level) == (P.WRITE, P.WRITE, P.READ_ONLY)
    for kind in ("autonomous", "eval"):
        assert P.decide(on, kind, "be quiet").action == "refuse" and P.decide(off, kind, "speak again").action == "refuse"
        assert P.decide(status, kind, "x").action == "allow"
    assert P.decide(on, "conversation", "meeting mode on").action == "allow"


def test_a_check_in_waits_while_quiet_mode_holds(j, monkeypatch):
    seen = []
    real = quietmode.active

    def spy(journal=None, now=None):
        seen.append(real(journal, now))
        return seen[-1]

    monkeypatch.setattr(quietmode, "active", spy)
    monkeypatch.setattr(proactive, "daytime", lambda now: True)
    monkeypatch.setattr(proactive, "QUIET_FOR_S", 0)
    now = time.time()
    quietmode.turn_on(j, "meeting", 30, now)
    assert run(proactive.tick(j, now)) is None
    assert seen and seen[-1] and seen[-1].startswith("meeting mode until ")
