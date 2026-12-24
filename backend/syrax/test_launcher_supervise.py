"""The UI observes; the core is the brain. A dead UI is restarted (a bounded
number of times) while the core keeps running; a dead core stops SYRAX so the
service starts it again (live 2026-10-10: the UI ended and took the core down)."""

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def launcher(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("syrax_launcher_sup", ROOT / "syrax.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "LOG", tmp_path / "syrax.log")
    monkeypatch.setattr(mod, "PID_FILE", tmp_path / "syrax.pid")
    monkeypatch.setattr(mod, "_OUTPUT_IS_LOG", False)
    monkeypatch.setattr(mod, "setup", lambda verbose=False: None)
    monkeypatch.setattr(mod, "check_config", lambda: None)
    monkeypatch.setattr(mod, "port_in_use", lambda port: False)
    monkeypatch.setattr(mod, "ui_is_stale", lambda: False)
    monkeypatch.setattr(sys, "argv", ["syrax.py", "--service"])
    monkeypatch.setenv("SYRAX_OPEN_UI", "0")
    return mod


def test_the_decision(launcher):
    sup = launcher.supervise
    assert sup(False, True, [], 1000.0) == "shutdown"
    assert sup(True, True, [], 1000.0) == "ok"
    assert sup(True, False, [], 1000.0) == "restart_ui"
    five = [990.0] * launcher.UI_MAX_RESTARTS
    assert sup(True, False, five, 1000.0) == "give_up_ui"
    assert sup(True, False, [1000.0 - launcher.UI_RESTART_WINDOW_S - 1] * 5, 1000.0) == "restart_ui"  # old restarts expire
    assert sup(True, False, five, 1000.0, ui_given_up=True) == "ok"


def test_a_dying_ui_is_restarted_and_the_core_keeps_running(launcher, monkeypatch):
    ticks = {"n": 0}
    started = []

    class Proc:
        returncode = 1

    class Fake:
        def __init__(self, name, cmd, cwd, log):
            self.name, self.proc, self.born = name, Proc(), ticks["n"]
            started.append(name)

        def alive(self):
            if self.name == "core":
                return ticks["n"] < 12  # the core ends the run after 12 ticks
            return started.count("ui") >= 3 or ticks["n"] - self.born < 2  # the first two UIs die quickly

        def stop(self):
            pass

    def sleep(_):
        ticks["n"] += 1

    monkeypatch.setattr(launcher, "Component", Fake)
    monkeypatch.setattr(launcher.time, "sleep", sleep)
    assert launcher.launch(dev=False, service=True) == 0
    assert started.count("core") == 1 and started.count("ui") == 3
    log = launcher.LOG.read_text(encoding="utf-8")
    assert log.count("restarting it, the core keeps running") == 2 and "core exited (code 1), shutting down" in log


# Audit 2026-12-24: a core whose event loop is stuck stays alive and answers nothing; the launcher acted only on an
# exit. The opt-in watchdog (SYRAX_HANG_RESTART=1) is judged here by its decision, with probes that are scripted.

def watch(launcher, ready, health="silent"):
    answers = iter(ready)
    asked = {"ready": 0, "health": 0}

    def ask_ready():
        asked["ready"] += 1
        return next(answers)

    def ask_health():
        asked["health"] += 1
        return health

    return launcher.HangWatch(ready=ask_ready, health=ask_health), asked


def test_the_watchdog_is_off_unless_asked_for(launcher):
    assert launcher.hang_restart_enabled({}) is False and launcher.hang_restart_enabled({"SYRAX_HANG_RESTART": "0"}) is False
    assert launcher.hang_restart_enabled({"SYRAX_HANG_RESTART": "1"}) is True
    assert (launcher.HANG_POLL_S, launcher.HANG_MIN_S) == (30.0, 180.0) and launcher.HANG_MIN_POLLS * launcher.HANG_POLL_S >= launcher.HANG_MIN_S


def test_a_core_that_is_alive_and_silent_for_three_minutes_counts_as_hung(launcher):
    w, asked = watch(launcher, ["silent"] * 20)
    seen = [w.poll(1000.0 + t, True, True) for t in range(0, 181)]  # one call a second, as the supervise loop makes
    assert asked["ready"] == 7 and seen[:180] == [None] * 180  # asked every 30 s; nothing before three minutes have passed
    assert seen[180] == ("the core's process is alive and /ready has not answered for 180 s (7 polls in a row), "
                         "and /health does not answer either")
    assert asked["health"] == 1  # /health is asked only once /ready has been silent long enough


def test_any_answer_a_closed_port_or_a_503_starts_the_count_again(launcher):
    for other in ("answered", "closed"):  # "answered" is any HTTP answer: a 503 from /ready is one
        w, asked = watch(launcher, ["silent"] * 5 + [other] + ["silent"] * 5)
        seen = [w.poll(1000.0 + t, True, True) for t in range(0, 330, 30)]
        assert seen == [None] * 11 and asked["health"] == 0 and w.silent_polls == 5, other
    w, asked = watch(launcher, ["silent"] * 20, health="answered")  # /ready is silent and /health still answers: not hung
    assert [w.poll(1000.0 + t, True, True) for t in range(0, 211, 30)] == [None] * 8 and asked["health"] == 1 and w.silent_polls == 1


def test_it_never_counts_while_the_start_is_still_being_judged_or_the_core_is_down(launcher):
    w, asked = watch(launcher, ["silent"] * 40)
    assert [w.poll(1000.0 + t, True, False) for t in range(0, 600, 30)] == [None] * 20 and asked["ready"] == 0  # not settled: the known-good watch decides
    assert [w.poll(2000.0 + t, False, True) for t in range(0, 600, 30)] == [None] * 20 and asked["ready"] == 0  # an exit is the old path's
    assert [w.poll(3000.0 + t, True, True) for t in range(0, 150, 30)] == [None] * 5 and w.silent_polls == 5
    assert w.poll(3150.0, True, False) is None and w.silent_polls == 0  # a fallback decision began: the count is dropped


def test_what_is_done_about_a_hung_core(launcher):
    act = launcher.hang_action
    assert act(None, True, True, False) == "none"
    assert act("hung", True, True, False) == "terminate"
    assert act("hung", True, False, False) == "log"  # no service would start SYRAX again
    assert act("hung", True, True, True) == "log"  # the known-good fallback is the last thing there is
    assert act("hung", False, True, False) == "log"


def test_the_probe_tells_silence_from_an_answer_and_from_a_closed_port(launcher, monkeypatch):
    import socket
    import urllib.error

    def raising(exc):
        def urlopen(url, timeout=None):
            raise exc
        return urlopen

    for exc, expected in ((socket.timeout("timed out"), "silent"), (TimeoutError("timed out"), "silent"),
                          (urllib.error.URLError(socket.timeout("timed out")), "silent"),
                          (urllib.error.URLError(ConnectionRefusedError(111, "refused")), "closed"),
                          (urllib.error.HTTPError("u", 503, "not ready", {}, None), "answered"),
                          (urllib.error.HTTPError("u", 404, "nope", {}, None), "answered"), (OSError("x"), "closed")):
        monkeypatch.setattr(launcher.urllib.request, "urlopen", raising(exc))
        assert launcher.probe("/ready") == expected, exc


def hung_run(launcher, monkeypatch, service, on=True):
    clock = {"t": 1000.0}
    stopped = []

    class Proc:
        returncode = -15

    class Fake:
        def __init__(self, name, cmd, cwd, log, env=None):
            self.name, self.proc = name, Proc()

        def alive(self):
            return self.name not in stopped and clock["t"] < 2000.0  # the run ends by itself, should nothing stop the core

        def stop(self):
            stopped.append(self.name)

    def sleep(s):
        clock["t"] += s

    if on:
        monkeypatch.setenv("SYRAX_HANG_RESTART", "1")
    else:
        monkeypatch.delenv("SYRAX_HANG_RESTART", raising=False)
    monkeypatch.setattr(launcher, "Component", Fake)
    monkeypatch.setattr(launcher, "time", __import__("types").SimpleNamespace(sleep=sleep, time=lambda: clock["t"], strftime=__import__("time").strftime))
    monkeypatch.setattr(launcher, "head_commit", lambda root=None: None)  # nothing for the known-good watch to judge
    monkeypatch.setattr(launcher, "syrax_answers", lambda: False)
    monkeypatch.setattr(launcher, "probe", lambda path, timeout=5.0: "silent")  # never a real request
    assert launcher.launch(dev=False, service=service) == 0
    return stopped, clock["t"], launcher.LOG.read_text(encoding="utf-8") if launcher.LOG.exists() else ""


def test_a_hung_core_under_the_service_is_terminated_and_the_exit_path_takes_over(launcher, monkeypatch):
    stopped, at, log = hung_run(launcher, monkeypatch, service=True)
    assert stopped[0] == "core" and 1180.0 <= at < 1200.0  # after three minutes of silence, not before
    assert "hung core: the core's process is alive and /ready has not answered for 180 s" in log
    assert "terminating it so that it is started again" in log and "core exited (code -15), shutting down" in log


def test_without_the_switch_a_silent_core_is_left_alone(launcher, monkeypatch):
    stopped, at, log = hung_run(launcher, monkeypatch, service=True, on=False)
    assert at >= 2000.0 and "hung core" not in log  # nothing was asked, nothing was stopped before the core ended by itself
