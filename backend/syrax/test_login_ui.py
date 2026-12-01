"""Live 2026-12-01: on Windows a window opened at every boot and the owner did not want it. A Windows login start
opens no UI; Linux and macOS keep opening it at login; SYRAX_OPEN_UI decides when set."""

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("syrax_launcher_login_ui", ROOT / "syrax.py")
L = importlib.util.module_from_spec(spec)
spec.loader.exec_module(L)

boot, later = (lambda: 60.0), (lambda: 7200.0)


def test_windows_login_start_opens_nothing():
    assert not L.opens_ui_at_start(True, None, boot, windows=True)


def test_linux_login_start_still_opens_the_ui_once():
    assert L.opens_ui_at_start(True, None, boot, windows=False)
    assert not L.opens_ui_at_start(True, None, later, windows=False)  # a restart hours later
    assert not L.opens_ui_at_start(False, None, boot, windows=False)  # a manual start


def test_the_setting_wins_everywhere():
    for windows in (True, False):
        assert L.opens_ui_at_start(False, "1", later, windows=windows)
        assert not L.opens_ui_at_start(True, "0", boot, windows=windows)
