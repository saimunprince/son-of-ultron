"""Audit 2026-12-15: the logs have a limit (the launcher's syrax.log, the core's logs/ folder)."""

import importlib.util
import os
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _launcher():
    spec = importlib.util.spec_from_file_location("syrax_launcher_for_log_test", ROOT / "syrax.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_launcher_log_is_set_aside_over_the_limit(tmp_path):
    launcher = _launcher()
    log = tmp_path / "syrax.log"
    log.write_bytes(b"x" * 100)
    assert launcher.trim_log(log, limit=1000) is False and log.exists()
    assert launcher.trim_log(log, limit=50) is True
    assert not log.exists() and (tmp_path / "syrax.log.1").stat().st_size == 100
    assert launcher.trim_log(tmp_path / "absent.log", limit=1) is False


def test_old_core_logs_are_removed_and_the_newest_kept(tmp_path):
    from app.logger import prune_logs

    now = time.time()
    for i in range(6):
        f = tmp_path / f"{i}.log"
        f.write_text("line")
        os.utime(f, (now - i * 60, now - i * 60))
    (tmp_path / "keep.txt").write_text("not a log")
    assert prune_logs(tmp_path, keep=2) == 4
    assert sorted(p.name for p in tmp_path.iterdir()) == ["0.log", "1.log", "keep.txt"]
    assert prune_logs(tmp_path / "absent", keep=2) == 0
