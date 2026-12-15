"""Audit 2026-12-15: from inside the Landlock boundary own code could connect to the session bus by its socket path
(/run/user/<uid>/bus): systemd's user manager there starts a process outside every boundary, and the keyring answers
there. Own work now runs with that folder hidden (a private namespace), or with unix sockets refused where the
kernel allows no namespace."""

import asyncio
import os
import socket
import sys

import pytest

from syrax import _confine, tools

linux = pytest.mark.skipif(not sys.platform.startswith("linux") or _confine.abi() < 1, reason="Linux with Landlock")


def run(code: str) -> dict:
    return asyncio.new_event_loop().run_until_complete(tools.AsyncPythonExecute().execute(code=code, timeout=60))


PROBE = """
import os, socket
run = f"/run/user/{os.getuid()}"
try:
    print("entries", len(os.listdir(run)))
except OSError as e:
    print("entries", "unreadable")
try:
    s = socket.socket(socket.AF_UNIX); s.settimeout(3); s.connect(run + "/bus"); print("bus OPEN")
except OSError as e:
    print("bus refused")
r = subprocess.run(["python3", "-c", "import socket,os; s=socket.socket(socket.AF_UNIX); s.connect(f'/run/user/{os.getuid()}/bus')"],
                   env={}, capture_output=True)
print("subprocess", "OPEN" if r.returncode == 0 else "refused")
a, b = socket.socketpair(); a.send(b"x"); print("pair", b.recv(1).decode())
"""


def bus_is_there() -> bool:
    try:
        s = socket.socket(socket.AF_UNIX)
        s.settimeout(3)
        s.connect(f"/run/user/{os.getuid()}/bus")
        s.close()
        return True
    except OSError:
        return False


@linux
def test_own_code_does_not_reach_the_session_bus(monkeypatch):
    if not bus_is_there():
        pytest.skip("no session bus on this machine")
    monkeypatch.setattr(tools, "TASK_KIND", "autonomous")
    out = str(run(PROBE))
    assert "bus refused" in out and "subprocess refused" in out and "bus OPEN" not in out, out
    assert "pair x" in out  # its own children still talk to it


@linux
def test_the_spec_asks_for_it_only_for_own_work(tmp_path):
    assert tools.confinement("autonomous", str(tmp_path / "out"), str(tmp_path), 60).get("hide_session_sockets") is True
    assert tools.confinement("eval", str(tmp_path / "out"), str(tmp_path), 60).get("hide_session_sockets") is True
    # a human's request keeps the session bus: it opens apps and shows notifications
    assert not tools.confinement("conversation", str(tmp_path / "out"), str(tmp_path), 60).get("hide_session_sockets")


@linux
def test_the_filter_refuses_unix_sockets_and_keeps_socketpair():
    code = ("import socket, sys\nfrom syrax import _confine\nassert _confine.no_unix_sockets()\n"
            "try:\n    socket.socket(socket.AF_UNIX)\n    print('OPEN')\nexcept PermissionError:\n    print('refused')\n"
            "a, b = socket.socketpair(); a.send(b'x'); print('pair', b.recv(1).decode())\n"
            "print('tcp', socket.socket().fileno() > 0)\n")
    import subprocess

    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60,
                       cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    assert "refused" in r.stdout and "pair x" in r.stdout and "tcp True" in r.stdout and "OPEN" not in r.stdout, r.stdout + r.stderr


@linux
def test_a_humans_code_does_not_read_histories_or_other_logins(tmp_path):
    home = tmp_path / "home"
    (home / "snap" / "firefox" / "common" / ".mozilla").mkdir(parents=True)
    (home / "snap" / "firefox" / "common" / ".mozilla" / "logins.json").write_text("secret")
    (home / "snap" / "notes").mkdir()
    (home / "snap" / "notes" / "a.txt").write_text("fine")
    for name in (".zsh_history", ".claude.json", ".npmrc"):
        (home / name).write_text("secret")
    (home / "Documents").mkdir()
    (home / "Documents" / "a.txt").write_text("fine")
    # the home's share of the boundary (tools.human_boundary grants _grant(home, secrets); the test's home lies in
    # /tmp, which a human's code reads whole, so the grant itself is judged)
    readable = [os.path.realpath(p) for p in tools._grant(home, {(home / x).resolve() for x in tools.HUMAN_SECRETS})]

    def reads(p) -> bool:
        p = os.path.realpath(str(p))
        return any(p == r or p.startswith(r.rstrip("/") + "/") for r in readable)

    assert reads(home / "Documents" / "a.txt") and reads(home / "snap" / "notes" / "a.txt")
    for sealed in (".zsh_history", ".claude.json", ".npmrc", "snap/firefox/common/.mozilla/logins.json"):
        assert not reads(home / sealed), sealed
