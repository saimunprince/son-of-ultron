"""App usage (usage.py): seconds per program per day, counted only while the human is active; no titles."""

import asyncio
import json
import time

import pytest

from syrax import briefing, permissions, usage
from syrax.journal import Journal

NOON = time.mktime((2026, 12, 16, 12, 0, 0, 0, 0, -1))


@pytest.fixture
def j(tmp_path):
    journal = Journal(tmp_path / "j.db")
    yield journal
    journal.close()


class Desk:
    def __init__(self, j):
        self.now, self.app, self.idle = NOON, "com.microsoft.VSCode", 3.0
        self.t = usage.Tracker(j, front=lambda: self.app, idle=lambda: self.idle, clock=lambda: self.now)

    def tick(self, seconds=30, n=1):
        for _ in range(n):
            self.now += seconds
            self.t.sample()


def test_names_are_readable():
    assert usage.app_name("com.microsoft.VSCode") == usage.app_name("Code.exe") == "VS Code"
    assert usage.app_name("org.gnome.Calculator") == "Calculator"
    assert usage.app_name("firefox_firefox") == "Firefox" and usage.app_name("obs-studio") == "Obs Studio"
    assert usage.app_name("") == ""


def test_time_in_front_is_counted_per_program_and_day(j):
    d = Desk(j)
    d.t.sample()  # the first look has nothing before it
    d.tick(n=4)
    d.app = "firefox"
    d.tick(n=2)
    assert usage.read_day(j, "2026-12-16") == {"VS Code": 120.0, "Firefox": 60.0}
    d.now += 86400
    d.t.sample()
    d.tick()
    assert usage.read_day(j, "2026-12-17") == {"Firefox": 90.0}  # the day's gap counted as two samples at most
    assert usage.days(j) == ["2026-12-16", "2026-12-17"]


def test_idle_unread_and_unfocused_time_is_not_counted(j):
    d = Desk(j)
    d.t.sample()
    d.idle = 900.0
    d.tick(n=3)
    d.idle = None  # the idle time cannot be read: not guessed
    d.tick()
    d.idle, d.app = 1.0, None
    d.tick()
    assert usage.read_day(j, "2026-12-16") == {}
    d.app = "code"
    d.tick()
    assert usage.read_day(j, "2026-12-16") == {"VS Code": 30.0}


def test_a_reader_that_raises_loses_the_sample_only(j):
    d = Desk(j)
    d.t.front = lambda: 1 / 0
    d.t.sample()
    d.tick()
    assert usage.read_day(j, "2026-12-16") == {}


def test_only_program_names_are_stored(j):
    d = Desk(j)
    d.t.sample()
    d.tick()
    stored = j.get_meta(usage.DAY + "2026-12-16")
    assert json.loads(stored) == {"VS Code": 30.0}


def test_old_days_are_emptied(j):
    usage.add(j, "Firefox", 600, NOON - 100 * 86400)
    usage.add(j, "Firefox", 600, NOON)
    assert usage.days(j) == ["2026-12-16"]
    assert usage.read_day(j, usage.day_of(NOON - 100 * 86400)) == {}


def test_the_tool_reports_pauses_and_forgets(j):
    tool = usage.AppUsageTool(journal_provider=lambda: j, clock=lambda: NOON)
    run = lambda **a: asyncio.run(tool.execute(**a))  # noqa: E731
    assert "Nothing counted for today" in run(action="today").output
    usage.add(j, "VS Code", 2 * 3600 + 600, NOON)
    usage.add(j, "Firefox", 1500, NOON)
    usage.add(j, "Files", 1800, NOON - 86400)
    out = run(action="today").output
    assert "2 h 35 min at the screen" in out and "VS Code 2 h 10 min, Firefox 25 min" in out
    assert "Files 30 min" in run(action="yesterday").output
    assert "Files 30 min" in run(action="day", date="2026-12-15").output
    assert run(action="day", date="yesterday").error
    wk = run(action="week").output
    assert "3 h 5 min" in wk and "12-15 30 min; 12-16 2 h 35 min" in wk
    assert "paused" in run(action="pause").output
    d = Desk(j)
    d.t.sample()
    d.tick(n=3)
    assert usage.read_day(j, "2026-12-16")["VS Code"] == 2 * 3600 + 600  # nothing added while paused
    run(action="resume")
    d.tick()
    assert usage.read_day(j, "2026-12-16")["VS Code"] == 2 * 3600 + 630
    assert "2 day(s)" in run(action="forget").output
    assert usage.days(j) == [] and "Nothing counted" in run(action="week").output


def test_the_briefing_names_the_screen_time(j):
    usage.add(j, "VS Code", 3 * 3600, NOON - 86400)
    usage.add(j, "Firefox", 1200, NOON)
    assert usage.briefing_lines(j, NOON) == ["- at the screen yesterday: 3 h (VS Code 3 h)", "- at the screen today so far: 20 min (Firefox 20 min)"]
    assert "- at the screen yesterday: 3 h" in briefing.compose(j, since=NOON - 3600, now=NOON)


def test_reading_is_free_and_changing_is_the_humans(j):
    read = permissions.classify("app_usage", {"action": "week"})
    assert read.level == permissions.READ_ONLY
    for action in ("pause", "resume", "forget"):
        d = permissions.classify("app_usage", {"action": action})
        assert d.level == permissions.WRITE
        for kind in ("autonomous", "eval"):
            v = permissions.decide(d, kind, "tidy up")
            assert v.action == "refuse" and "only the human" in v.reason
    assert permissions.decide(read, "autonomous", "look at the week").action == "allow"
    assert permissions.decide(permissions.classify("app_usage", {"action": "pause"}), "conversation", "pause the app tracking").action == "allow"


def test_the_sampler_runs_and_stops(j, monkeypatch):
    monkeypatch.setenv("SYRAX_APP_USAGE", "1")

    async def go():
        d = Desk(j)
        d.t.start()
        await asyncio.sleep(0.05)
        assert d.t.task is not None and not d.t.task.done()
        await d.t.stop()
        assert d.t.task is None

    asyncio.run(go())
