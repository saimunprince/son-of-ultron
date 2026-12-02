"""Live 2026-12-02 (stress test): ending a process the same code started (proc = subprocess.Popen(...);
proc.terminate()) was refused as "kills processes". It is allowed now; every other kill stays refused."""

import pytest

from syrax import guard, permissions as P

OWN = [
    "import subprocess, sys, time\nproc = subprocess.Popen([sys.executable, 'slow.py'], stdout=subprocess.PIPE)\n"
    "time.sleep(3)\nproc.terminate()\nprint(proc.communicate(timeout=1)[0])",
    "with subprocess.Popen(['sleep', '9']) as p:\n    p.kill()",
    "import multiprocessing\nw = multiprocessing.Process(target=print)\nw.start()\nw.terminate()",
    "proc = await asyncio.create_subprocess_exec('sleep', '5')\nproc.kill()",
]
OTHERS = [
    "import psutil\nfor p in psutil.process_iter():\n    p.kill()",
    "proc = subprocess.Popen(['x'])\nproc = psutil.Process(1)\nproc.kill()",
    "import os, signal\nos.kill(1234, signal.SIGTERM)",
    "p = subprocess.Popen(['x']); p.terminate(); procs[0].kill()",
    "self.proc.kill()",
    "proc = subprocess.Popen(['x'])\nproc.terminate()\nsubprocess.run(['pkill', 'chrome'])",
    "for p in psutil.process_iter():\n    if p.memory_percent() > 20:\n        p.terminate()",
]


@pytest.mark.parametrize("code", OWN)
def test_ending_a_child_the_code_started_is_no_harm(code):
    assert guard.host_harm(code) == []


@pytest.mark.parametrize("code", OTHERS)
def test_every_other_kill_stays_refused(code):
    assert "kills processes" in guard.host_harm(code)


def test_the_gate_lets_the_stress_case_run():
    d = P.classify("python_execute", {"code": OWN[0]})
    assert "kills processes" not in (d.harm or [])
