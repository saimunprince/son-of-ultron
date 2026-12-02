"""Audit 2026-11-01 (S11): on Windows a skill's tests ran unconfined (no Landlock). They now run at Low integrity in a
kill-on-close job (syrax._winconfine): they may write only the skill's folder and their TMP, and may not read the
secrets folder. The logic is tested everywhere; the real boundary on Windows only (the TEST_PLAN round)."""

import os
import subprocess
import sys

import pytest

from syrax import _winconfine as W
from syrax import skills

on_windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows integrity levels")


def test_off_windows_nothing_changes(monkeypatch):
    monkeypatch.setattr(W, "available", lambda: False)
    assert W.wrap(["python", "-c", "1"]) == ["python", "-c", "1"]
    with W.boundary(["x"]):
        pass  # no labels, no error


def test_on_windows_the_server_copy_launches(monkeypatch):
    monkeypatch.setattr(W, "available", lambda: True)
    cmd = W.wrap(["py", "-m", "pytest"])
    assert cmd[:3] == [sys.executable, os.path.abspath(W.__file__), "--"] and cmd[3:] == ["py", "-m", "pytest"]


def test_boundary_labels_then_restores(monkeypatch, tmp_path):
    monkeypatch.setattr(W, "available", lambda: True)
    monkeypatch.setenv("SYRAX_SECRETS_DIR", str(tmp_path / "secrets"))
    (tmp_path / "secrets").mkdir()
    calls = []
    monkeypatch.setattr(W, "set_label", lambda p, sddl: calls.append((os.path.basename(p), sddl)))
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(), b.mkdir()
    with W.boundary([a, b]):
        assert calls == [("secrets", W.SECRETS), ("a", W.LOW_WRITABLE), ("b", W.LOW_WRITABLE)]
    assert calls[3:] == [("a", W.MEDIUM), ("b", W.MEDIUM)]


def test_a_label_windows_refuses_stays_closed(monkeypatch, tmp_path):
    monkeypatch.setattr(W, "available", lambda: True)
    monkeypatch.setenv("SYRAX_SECRETS_DIR", str(tmp_path / "none"))
    calls = []

    def refuse(p, sddl):
        calls.append(sddl)
        raise OSError(5, "denied")

    monkeypatch.setattr(W, "set_label", refuse)
    with W.boundary([tmp_path]):
        pass
    assert calls == [W.LOW_WRITABLE]  # never labelled, so nothing to restore; the folder stays Medium


def test_launcher_fails_closed(monkeypatch, capsys):
    ran = []
    monkeypatch.setattr(W, "_kill_on_close_job", lambda: None)
    monkeypatch.setattr(W, "lower_to_low", lambda: (_ for _ in ()).throw(OSError(5, "refused")))
    monkeypatch.setattr(subprocess, "call", lambda *a, **k: ran.append(a) or 0)
    assert W._main(["--", "python", "-c", "1"]) == 126
    assert not ran and "nothing ran" in capsys.readouterr().err
    assert W._main([]) == 2 and W._main(["--"]) == 2


def test_launcher_runs_without_credentials(monkeypatch):
    seen = {}
    monkeypatch.setattr(W, "_kill_on_close_job", lambda: None)
    monkeypatch.setattr(W, "lower_to_low", lambda: None)
    monkeypatch.setenv("SOME_API_KEY", "x")
    monkeypatch.setattr(subprocess, "call", lambda cmd, env: seen.update(cmd=cmd, env=env) or 3)
    assert W._main(["--", "python", "-c", "1"]) == 3
    assert seen["cmd"] == ["python", "-c", "1"] and "SOME_API_KEY" not in seen["env"]


def test_skill_tests_go_through_the_windows_boundary(monkeypatch, tmp_path):
    d = tmp_path / "skills" / "probe"
    d.mkdir(parents=True)
    (d / "__init__.py").write_text("")
    (d / "skill.py").write_text("from typing import ClassVar\nfrom app.tool.base import BaseTool, ToolResult\n\n\n"
                                "class Skill(BaseTool):\n    name: ClassVar[str] = 'probe'\n"
                                "    description: ClassVar[str] = 'probe'\n    parameters: ClassVar[dict] = {}\n")
    (d / "test_skill.py").write_text("def test_ok():\n    assert True\n")
    used = {}
    import contextlib

    @contextlib.contextmanager
    def fake_boundary(folders):
        used["folders"] = [str(f) for f in folders]
        yield

    monkeypatch.setattr(W, "boundary", fake_boundary)
    monkeypatch.setattr(W, "wrap", lambda cmd: used.setdefault("cmd", list(cmd)))
    assert skills.run_skill_tests(d)["status"] == "VERIFIED"
    assert used["folders"][0] == str(d) and "pytest" in used["cmd"]


@on_windows
def test_low_integrity_writes_only_the_labelled_folder(tmp_path, monkeypatch):
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    (secrets / "brains.json").write_text("{}")
    monkeypatch.setenv("SYRAX_SECRETS_DIR", str(secrets))
    inside, outside = tmp_path / "inside", tmp_path / "outside"
    inside.mkdir(), outside.mkdir()
    probe = (
        "import sys\n"
        "def tryit(f):\n"
        "    try:\n        f(); return 'ok'\n"
        "    except OSError:\n        return 'denied'\n"
        f"print(tryit(lambda: open(r'{inside / 'a.txt'}', 'w').write('x')),"
        f" tryit(lambda: open(r'{outside / 'b.txt'}', 'w').write('x')),"
        f" tryit(lambda: open(r'{secrets / 'brains.json'}').read()))\n"
    )
    with W.boundary([inside]):
        out = subprocess.run(W.wrap([sys.executable, "-c", probe]), capture_output=True, text=True, timeout=60)
    assert out.stdout.split() == ["ok", "denied", "denied"], out.stderr
    # the server (Medium) still reads its keys and can clean up after the run
    assert (secrets / "brains.json").read_text() == "{}"
    (inside / "a.txt").unlink()
