"""2026-12-16: a worker whose start was abandoned (the task was stopped while the interpreter was still starting) is
killed by the thread that starts it. Before, the kill hung on a done-callback of the asyncio task around that thread;
when that task was cancelled too, the callback ran before the process existed and the worker ran on with nobody
waiting (the soak test caught a 30 s sleeper alive after its task was stopped)."""

import multiprocessing
import threading
import time

from syrax import tools


def _sleep():
    time.sleep(30)


def test_an_abandoned_start_kills_the_worker_it_brings_up():
    tools.ensure_spawn()
    proc = multiprocessing.Process(target=_sleep, daemon=True)
    abandoned = threading.Event()
    abandoned.set()  # nobody waits any more, and the start has not happened yet
    tools.start_without_main(proc, abandoned)
    assert proc.pid is not None
    proc.join(5)
    assert not proc.is_alive()


def test_a_start_somebody_waits_for_is_left_running():
    tools.ensure_spawn()
    proc = multiprocessing.Process(target=_sleep, daemon=True)
    tools.start_without_main(proc, threading.Event())
    try:
        assert proc.is_alive()
    finally:
        tools._kill_quietly(proc)
    plain = multiprocessing.Process(target=_sleep, daemon=True)
    tools.start_without_main(plain)  # the old call shape still works
    try:
        assert plain.is_alive()
    finally:
        tools._kill_quietly(plain)
