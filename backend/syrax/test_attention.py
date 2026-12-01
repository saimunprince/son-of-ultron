"""Attention (plan item 206, sensor fusion): the fusion table, every signal missing in turn, the D-Bus and ctypes idle
readers with fakes, the camera through a fake syrax.watch, and the proactive check-in that waits while the human is
away and speaks when they return. Never the real idle reader or camera; fixed clocks; no model."""

import asyncio
import ctypes
import datetime as dt
import sys
import types

import pytest

import syrax
from syrax import attention, proactive, reminders
from syrax import journal as jmod
from syrax.journal import Journal

NOON = dt.datetime(2026, 10, 12, 12, 0).timestamp()


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    attention.reset()
    proactive._held.clear()
    monkeypatch.delitem(sys.modules, "syrax.watch", raising=False)
    monkeypatch.delattr(syrax, "watch", raising=False)
    yield
    attention.reset()
    proactive._held.clear()


def idle(monkeypatch, value):
    """The OS input idle time the fused state sees (None: no reader on this machine)."""
    monkeypatch.setattr(attention, "idle_s", lambda now=None, reader=None: value)


def cam(monkeypatch, latest):
    """A fake watch.py: `latest` is the reading (or a callable giving it)."""
    mod = types.ModuleType("syrax.watch")
    mod.latest = latest if callable(latest) else (lambda: latest)
    monkeypatch.setitem(sys.modules, "syrax.watch", mod)
    monkeypatch.setattr(syrax, "watch", mod, raising=False)


# ---- the fusion table -----------------------------------------------------------------------------------------------

FACE = {"face": True, "motion": 0.2, "at": 0}
NOFACE = {"face": False, "motion": 0.0, "at": 0}
MOTION = {"face": False, "motion": 0.3, "at": 0}


@pytest.mark.parametrize("input_idle, human_age, camera, face_age, expected", [
    (None, None, None, None, "unknown"),
    (5, None, None, None, "active"),
    (None, 30, None, None, "active"),            # spoke to SYRAX half a minute ago
    (3000, None, FACE, 0, "active"),             # a face now beats a long input idle (reading, watching)
    (3000, None, NOFACE, 90, "active"),          # a face seen recently still counts
    (120, None, None, None, "idle"),
    (599, None, NOFACE, None, "idle"),
    (601, None, None, None, "away"),             # camera off
    (601, None, NOFACE, None, "away"),
    (601, None, MOTION, None, "idle"),           # no face but someone moves in the room
    (3000, 300, None, None, "idle"),             # voice user away from the keyboard, talked five minutes ago
    (None, 3000, None, None, "unknown"),         # silence to SYRAX alone is not absence
    (None, None, NOFACE, None, "idle"),          # camera only, never saw a face
    (None, None, NOFACE, 900, "away"),           # camera only, no face for fifteen minutes
])
def test_fusion_table(input_idle, human_age, camera, face_age, expected):
    st, conf, rule = attention.fuse(input_idle, human_age, camera, face_age)
    assert st == expected and 0.0 <= conf <= 1.0 and rule
    assert (conf == 0.0) == (st == "unknown" and rule == "no signal")


def test_a_camera_with_no_face_makes_away_surer():
    assert attention.fuse(900, None, NOFACE, None)[1] > attention.fuse(900, None, None, None)[1]


# ---- each signal missing --------------------------------------------------------------------------------------------

def test_no_signal_at_all_is_unknown(monkeypatch):
    idle(monkeypatch, None)
    out = attention.state(NOON)
    assert out["state"] == "unknown" and out["confidence"] == 0.0 and out["at"] == NOON
    assert out["signals"] == {"input_idle_s": None, "human_age_s": None, "camera": None, "face_age_s": None, "rule": "no signal"}


def test_input_only(monkeypatch):
    idle(monkeypatch, 12.0)
    assert attention.state(NOON)["state"] == "active"
    idle(monkeypatch, 1200.0)
    out = attention.state(NOON)
    assert out["state"] == "away" and out["signals"]["input_idle_s"] == 1200.0


def test_journal_only(tmp_path, monkeypatch):
    idle(monkeypatch, None)
    j = Journal(tmp_path / "j.db")
    monkeypatch.setattr(jmod, "_now", lambda: NOON - 20)
    j.start_task_sync("hi")
    assert attention.state(NOON, j)["state"] == "active"
    assert attention.state(NOON + 3600, j)["state"] == "unknown"


def test_camera_only_and_the_face_is_remembered(monkeypatch):
    idle(monkeypatch, None)
    reading = {"face": True, "motion": 0.1, "at": NOON}
    cam(monkeypatch, lambda: dict(reading))
    assert attention.state(NOON)["state"] == "active"
    reading.update(face=False, at=NOON + 60)
    out = attention.state(NOON + 60)
    assert out["state"] == "active" and out["signals"]["rule"] == "face seen recently" and out["signals"]["face_age_s"] == 60
    reading.update(at=NOON + 1000)
    assert attention.state(NOON + 1000)["state"] == "away"


def test_a_face_overrides_a_long_input_idle(monkeypatch):
    idle(monkeypatch, 3600.0)
    cam(monkeypatch, {"face": True, "motion": 0.0, "at": NOON - 2})
    out = attention.state(NOON)
    assert out["state"] == "active" and out["signals"]["camera"] == {"face": True, "motion": 0.0}


@pytest.mark.parametrize("make", [
    lambda m: None,                                                  # watch.py not built
    lambda m: cam(m, None),                                          # watch mode off
    lambda m: cam(m, {"face": True, "motion": 0.0, "at": NOON - 600}),  # a stale reading
    lambda m: cam(m, {"face": True, "at": "soon"}),                  # a malformed one
    lambda m: cam(m, lambda: 1 / 0),                                 # a broken one
])
def test_camera_missing_in_every_way(monkeypatch, make):
    make(monkeypatch)
    assert attention.camera(NOON) is None


def test_a_watch_module_without_latest_is_missing(monkeypatch):
    mod = types.ModuleType("syrax.watch")
    monkeypatch.setitem(sys.modules, "syrax.watch", mod)
    monkeypatch.setattr(syrax, "watch", mod, raising=False)
    assert attention.camera(NOON) is None


# ---- the idle readers, mocked ---------------------------------------------------------------------------------------

def test_gnome_idle_over_dbus():
    calls = []

    def run(cmd):
        calls.append(cmd)
        return "(uint64 37406,)\n"
    assert attention.linux_idle_s(run, which=lambda name: "/usr/bin/" + name) == 37.406
    assert calls == [attention.GNOME_IDLE]


def test_x11_fallback_and_nothing():
    def run(cmd):
        return None if cmd[0] == "gdbus" else "4200\n"
    assert attention.linux_idle_s(run, which=lambda name: "/usr/bin/" + name) == 4.2
    assert attention.linux_idle_s(run, which=lambda name: "/usr/bin/gdbus" if name == "gdbus" else None) is None
    assert attention.linux_idle_s(lambda cmd: "(uint64 5,)", which=lambda name: None) is None


@pytest.mark.parametrize("out", [None, "", "Error: no such interface", "(uint64 -1,)", "(string 'x',)"])
def test_gdbus_garbage_is_missing(out):
    assert attention.parse_gdbus_idle(out) is None


class FakeWindll:
    def __init__(self, last_input, tick, ok=True):
        self.user32 = types.SimpleNamespace(GetLastInputInfo=self._get)
        self.kernel32 = types.SimpleNamespace(GetTickCount=lambda: tick)
        self.last_input, self.ok = last_input, ok

    def _get(self, ref):
        info = ref._obj
        assert info.cbSize == ctypes.sizeof(attention._LASTINPUTINFO)
        info.dwTime = self.last_input
        return 1 if self.ok else 0


def test_windows_idle_through_get_last_input_info():
    assert attention.windows_idle_s(FakeWindll(10_000, 70_000)) == 60.0
    assert attention.windows_idle_s(FakeWindll(0xFFFFFF00, 0x100)) == 0.512  # the tick counter wrapped
    assert attention.windows_idle_s(FakeWindll(0, 1, ok=False)) is None


def test_idle_is_cached_and_only_describes_the_present(monkeypatch):
    n = []

    def reader():
        n.append(1)
        return 10.0
    monkeypatch.setattr(attention, "read_idle_s", reader)
    first = attention.idle_s()
    second = attention.idle_s()
    assert len(n) == 1 and first == 10.0 and 10.0 <= second < 11.0
    assert attention.idle_s(NOON) is None  # a clock from another day cannot use the OS idle time
    assert len(n) == 1


def test_a_failed_reader_is_not_retried_every_call(monkeypatch):
    n = []
    monkeypatch.setattr(attention, "read_idle_s", lambda: n.append(1))
    assert attention.idle_s() is None and attention.idle_s() is None and len(n) == 1


# ---- observe: attention.changed only on change, no content ----------------------------------------------------------

def test_changes_are_journaled_once_and_survive_a_restart(tmp_path, monkeypatch):
    j = Journal(tmp_path / "j.db")

    def look(value, ts):
        idle(monkeypatch, value)
        monkeypatch.setattr(jmod, "_now", lambda: ts)
        return asyncio.run(proactive.observe(j, ts))
    look(None, NOON)
    assert j.events_of_type("attention.changed") == []  # unknown -> unknown is no change
    look(5.0, NOON + 30)
    look(8.0, NOON + 60)
    look(1200.0, NOON + 90)
    rows = j.events_of_type("attention.changed")
    assert [(r["payload"]["from"], r["payload"]["to"]) for r in rows] == [("unknown", "active"), ("active", "away")]
    assert set(rows[-1]["payload"]["signals"]) == {"input_idle_s", "human_age_s", "camera", "face_age_s", "rule"}
    attention.reset()  # a restart: the last state comes back from the journal
    look(1300.0, NOON + 120)
    assert len(j.events_of_type("attention.changed")) == 2
    assert attention.last()["state"] == "away"


# ---- the proactive check-in -----------------------------------------------------------------------------------------

def at(monkeypatch, ts):
    monkeypatch.setattr(jmod, "_now", lambda: ts)


def news_while_away(tmp_path, monkeypatch):
    j = Journal(tmp_path / "j.db")
    at(monkeypatch, NOON - 3 * 3600)
    t = j.start_task_sync("hi")
    j.record_sync("final", {"text": "hello"}, task_id=t)
    j.record_sync("task.completed", {"status": "SUCCESS"}, task_id=t)
    at(monkeypatch, NOON - 3600)
    j.record_sync("skill.verified", {"skill": "json_tools", "status": "VERIFIED"})
    reminders.create(j, "call Rahim", NOON + 3000, now=NOON - 3600)
    return j


def tick(j, monkeypatch, ts):
    at(monkeypatch, ts)
    return asyncio.run(proactive.tick(j, ts))


def test_a_check_in_waits_while_the_human_is_away_and_speaks_when_they_return(tmp_path, monkeypatch):
    j = news_while_away(tmp_path, monkeypatch)
    idle(monkeypatch, 1800.0)
    assert tick(j, monkeypatch, NOON) is None and proactive.holding(j)
    assert tick(j, monkeypatch, NOON + 300) is None and j.events_of_type("checkin.made") == []
    idle(monkeypatch, 240.0)  # brushed the mouse four minutes ago: still not back
    assert tick(j, monkeypatch, NOON + 330) is None and proactive.holding(j)
    idle(monkeypatch, 3.0)  # back at the keyboard
    out = tick(j, monkeypatch, NOON + 360)
    assert out["text"] == "While you were away: I built and verified json_tools; reminder at 12:50: call Rahim."
    assert not proactive.holding(j) and len(j.events_of_type("checkin.made")) == 1
    assert tick(j, monkeypatch, NOON + 400) is None  # cooldown, as before
    moves = [(r["payload"]["from"], r["payload"]["to"]) for r in j.events_of_type("attention.changed")]
    assert moves == [("unknown", "away"), ("away", "idle"), ("idle", "active")]


def test_a_hello_on_return_does_not_erase_the_waiting_check_in(tmp_path, monkeypatch):
    j = news_while_away(tmp_path, monkeypatch)
    idle(monkeypatch, 1800.0)
    assert tick(j, monkeypatch, NOON) is None and proactive.holding(j)
    at(monkeypatch, NOON + 600)
    j.start_task_sync("I'm back")  # talking to SYRAX: the old two-hour quiet rule would now block it all day
    idle(monkeypatch, 2.0)
    assert tick(j, monkeypatch, NOON + 630) is None  # the conversation is fresh: let it finish
    out = tick(j, monkeypatch, NOON + 600 + proactive.TALK_GRACE_S + 10)
    assert out and "json_tools" in out["text"]


def test_a_waiting_check_in_still_keeps_the_daytime_rule(tmp_path, monkeypatch):
    j = news_while_away(tmp_path, monkeypatch)
    idle(monkeypatch, 1800.0)
    assert tick(j, monkeypatch, NOON) is None and proactive.holding(j)
    idle(monkeypatch, 1.0)
    night = dt.datetime(2026, 10, 12, 23, 0).timestamp()
    assert tick(j, monkeypatch, night) is None and j.events_of_type("checkin.made") == []


def test_unknown_attention_is_todays_behaviour(tmp_path, monkeypatch):
    idle(monkeypatch, None)  # no reader, no camera, the journal says nothing about now
    j = news_while_away(tmp_path, monkeypatch)
    out = tick(j, monkeypatch, NOON)
    assert out["text"] == "While you were away: I built and verified json_tools; reminder at 12:50: call Rahim."
    assert not proactive.holding(j) and j.events_of_type("attention.changed") == []


def test_active_or_idle_human_gets_the_check_in_as_before(tmp_path, monkeypatch):
    for value in (2.0, 300.0):
        attention.reset()
        idle(monkeypatch, value)
        j = news_while_away(tmp_path / str(value), monkeypatch)
        assert tick(j, monkeypatch, NOON)["items"]


def test_away_with_nothing_to_say_holds_nothing(tmp_path, monkeypatch):
    j = Journal(tmp_path / "j.db")
    idle(monkeypatch, 1800.0)
    assert tick(j, monkeypatch, NOON) is None and not proactive.holding(j)
