"""Audit 2026-12-24, the launcher's part.

1. Pairing. The token is the only credential now (auth.py), so the owner's browser must get it from someone who may
   read its file: the launcher. It opens the UI with the token in the URL fragment (never sent to a server) and
   never writes that link to the service log. `--open` does the same on request and prints the link only when no
   browser could be opened; `--token` still prints the token alone.
2. Reproducible installs. backend/requirements.lock was installed by nothing. setup() installs from it when its
   marker names this platform, processor and Python and it pins every declared package; anywhere else it says why
   and installs from requirements-syrax.txt as before. `npm ci` when there is a package-lock.json and no node_modules.

Nothing here installs, opens a browser or touches a port: the decision functions are asked what they would run.
"""

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
LINUX = {"platform": "linux", "machine": "x86_64", "python": "3.12"}
MARKER = "# syrax-lock: platform=linux machine=x86_64 python=3.12\n"


@pytest.fixture
def launcher(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("syrax_launcher_1224", ROOT / "syrax.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "LOG", tmp_path / "syrax.log")
    monkeypatch.setattr(mod, "_OUTPUT_IS_LOG", False)
    monkeypatch.setattr(mod, "migrate_secrets", lambda: None)
    monkeypatch.setattr(mod, "_ws_token", lambda: "tok/en+1=")
    monkeypatch.setattr(mod, "port_in_use", lambda port: True)
    monkeypatch.setattr(mod.webbrowser, "open", lambda *a, **k: pytest.fail("a test opened a real browser"))
    return mod


def printed(monkeypatch):
    out = []
    monkeypatch.setattr("builtins.print", lambda *a, **k: out.append(" ".join(str(x) for x in a)))
    return out


# ——— pairing ———

def test_the_link_carries_the_token_in_the_fragment_only(launcher):
    from urllib.parse import unquote, urlsplit

    link = launcher.pairing_link("tok/en+1=", 3000)
    parts = urlsplit(link)
    assert (parts.scheme, parts.netloc, parts.path, parts.query) == ("http", "localhost:3000", "/", "")
    assert parts.fragment.startswith("token=") and unquote(parts.fragment[len("token="):]) == "tok/en+1="
    assert "tok/en" not in link.split("#")[0]  # what a server and its log would see
    assert launcher.pairing_link("T") == f"http://localhost:{launcher.UI_PORT}/#token=T"


def test_open_gives_the_link_to_the_browser_and_prints_nothing_secret(launcher, monkeypatch):
    opened, out = [], printed(monkeypatch)
    monkeypatch.setattr(launcher.webbrowser, "open", lambda url: opened.append(url) or True)
    assert launcher.main(["--open"]) == 0
    assert opened == [launcher.pairing_link("tok/en+1=")]
    assert len(out) == 1 and "paired" in out[0] and "tok" not in out[0] and "start SYRAX" not in out[0]
    assert not launcher.LOG.exists()
    monkeypatch.setattr(launcher, "port_in_use", lambda port: False)
    assert launcher.main(["--open"]) == 0 and "start SYRAX" in out[-1] and "tok" not in out[-1]


def test_open_prints_the_link_when_no_browser_can_be_opened(launcher, monkeypatch):
    import webbrowser

    def none(url):
        raise webbrowser.Error("could not locate runnable browser")

    for opener in (lambda url: False, none):
        out = printed(monkeypatch)
        monkeypatch.setattr(launcher.webbrowser, "open", opener)
        assert launcher.main(["--open"]) == 0
        assert len(out) == 1 and out[0].endswith(launcher.pairing_link("tok/en+1=")) and "keep it private" in out[0]


def test_a_service_start_opens_the_paired_link_and_never_logs_it(launcher, monkeypatch):
    opened, said = [], []
    monkeypatch.setattr(sys, "argv", ["syrax.py", "--service"])  # say() writes to syrax.log on a service start
    monkeypatch.setattr(launcher, "say", lambda msg: said.append(msg))
    assert launcher.open_ui(opener=lambda url: opened.append(url) or True) is True
    assert opened == [launcher.pairing_link("tok/en+1=")]
    assert launcher.open_ui(opener=lambda url: False) is False  # no browser: nothing is announced without an `announce`
    assert said == [] and not launcher.LOG.exists()
    source = (ROOT / "syrax.py").read_text(encoding="utf-8")
    assert 'webbrowser.open(f"http://localhost:{UI_PORT}")' not in source  # the unpaired open is gone
    start = source.index("def launch(")
    assert "open_ui()" in source[start:source.index("# ——— login services ———")]


def test_no_token_file_yet_makes_one_and_a_launcher_that_cannot_opens_the_plain_page(launcher, monkeypatch, tmp_path):
    from syrax import auth

    monkeypatch.setattr(launcher, "_ws_token", lambda: "")
    monkeypatch.setattr(auth, "token", lambda path=None: "FRESH")
    assert launcher._pairing_token() == "FRESH"
    monkeypatch.setattr(launcher, "_pairing_token", lambda: "")
    opened = []
    launcher.open_ui(opener=lambda url: opened.append(url) or True)
    assert opened == [f"http://localhost:{launcher.UI_PORT}"]  # the page then shows how to pair


def test_token_still_prints_the_token_alone(launcher, monkeypatch):
    from syrax import auth

    monkeypatch.setattr(auth, "token", lambda path=None: "PRINTED")
    out = printed(monkeypatch)
    assert launcher.main(["--token"]) == 0 and out == ["PRINTED"]


# ——— reproducible installs ———

def backend(tmp_path, lock="", syrax="-r requirements.txt\nwebsockets>=13,<16\nSend2Trash==2.1.0\n", engine="pydantic>=2.11,<3  # mcp\nnumpy\n"):
    b = tmp_path / "backend"
    b.mkdir(exist_ok=True)
    (b / "requirements-syrax.txt").write_text(syrax, encoding="utf-8")
    (b / "requirements.txt").write_text(engine, encoding="utf-8")
    if lock is not None:
        (b / "requirements.lock").write_text(lock, encoding="utf-8")
    return b


FULL = "# written from the working environment\n" + MARKER + "numpy==2.4.1\npydantic==2.14.0\nsend2trash==2.1.0\nwebsockets==15.0.1\n"


def test_the_lock_is_installed_when_it_is_for_this_computer(launcher, tmp_path):
    b = backend(tmp_path, FULL)
    assert launcher.lock_target(FULL) == LINUX
    assert launcher.requirements_choice(b, LINUX) == (b / "requirements.lock", None)
    py = tmp_path / "py"
    assert launcher.requirements_cmd("/bin/uv", py, b / "requirements.lock") == ["/bin/uv", "pip", "install", "--python", str(py), "-r", str(b / "requirements.lock")]
    assert launcher.requirements_cmd(None, py, b / "requirements.lock") == [str(py), "-m", "pip", "install", "-q", "-r", str(b / "requirements.lock")]


@pytest.mark.parametrize("machine, word", [
    ({"platform": "windows", "machine": "x86_64", "python": "3.12"}, "platform linux, this is windows"),
    ({"platform": "macos", "machine": "arm64", "python": "3.12"}, "platform linux, this is macos"),
    ({"platform": "linux", "machine": "aarch64", "python": "3.12"}, "machine x86_64, this is aarch64"),
    ({"platform": "linux", "machine": "x86_64", "python": "3.13"}, "python 3.12, this is 3.13"),
    ({"platform": "linux", "machine": "x86_64", "python": ""}, "python 3.12, this is unknown"),  # the venv did not answer: in doubt, fall back
])
def test_another_platform_processor_or_python_falls_back_and_says_why(launcher, tmp_path, machine, word):
    b = backend(tmp_path, FULL)
    source, why = launcher.requirements_choice(b, machine)
    assert source == b / "requirements-syrax.txt" and word in why


def test_no_lock_no_marker_or_an_unpinned_package_falls_back(launcher, tmp_path):
    fallback = lambda b: launcher.requirements_choice(b, LINUX)  # noqa: E731
    b = backend(tmp_path, None)
    assert fallback(b) == (b / "requirements-syrax.txt", "there is no requirements.lock")
    b = backend(tmp_path, FULL.replace(MARKER, ""))
    assert fallback(b) == (b / "requirements-syrax.txt", "requirements.lock does not say which platform it is for")
    b = backend(tmp_path, FULL.replace(MARKER, "# syrax-lock: platform=linux\n"))
    assert "does not say which platform" in fallback(b)[1]
    b = backend(tmp_path, FULL.replace("websockets==15.0.1\n", ""))
    assert fallback(b) == (b / "requirements-syrax.txt", "requirements.lock does not pin websockets")
    b = backend(tmp_path, FULL, syrax="-r requirements.txt\nwebsockets>=13\npython_docx>=1.1\n")
    assert "does not pin python-docx" in fallback(b)[1]


def test_the_repository_s_lock_is_used_on_the_platform_it_names_and_only_there(launcher):
    real = ROOT / "backend"
    target = launcher.lock_target((real / "requirements.lock").read_text(encoding="utf-8"))
    assert target == LINUX
    assert launcher.requirements_choice(real, target) == (real / "requirements.lock", None)
    for other in ("windows", "macos"):
        assert launcher.requirements_choice(real, {**target, "platform": other})[0] == real / "requirements-syrax.txt"
    assert launcher.this_machine("3.12")["python"] == "3.12" and launcher.this_machine("3.12")["platform"] in ("linux", "windows", "macos")


def test_a_changed_lock_reinstalls_and_an_upgrade_alone_does_not(launcher, tmp_path):
    import os

    b = backend(tmp_path, FULL)
    stamp = launcher.requirements_stamp(b)
    assert stamp.count(":") == 2 and launcher.requirements_current(stamp, b)
    old = stamp.rsplit(":", 1)[0]  # the stamp a version before 2026-12-24 wrote: the two requirements files
    assert launcher.requirements_current(old, b)  # the working environment is not reinstalled by the upgrade
    lock = b / "requirements.lock"
    os.utime(lock, ns=(lock.stat().st_atime_ns, lock.stat().st_mtime_ns + 1_000_000_000))
    assert not launcher.requirements_current(stamp, b)  # the lock changed: reinstall
    req = b / "requirements-syrax.txt"
    os.utime(req, ns=(req.stat().st_atime_ns, req.stat().st_mtime_ns + 1_000_000_000))
    assert not launcher.requirements_current(old, b) and not launcher.requirements_current("", b)
    lock.unlink()
    assert launcher.requirements_stamp(b).endswith(":-")  # a removed lock is a change too


def test_setup_installs_from_the_lock_falls_back_when_that_fails_and_stamps_it(launcher, tmp_path, monkeypatch):
    import subprocess

    b = backend(tmp_path, FULL)
    venv = b / ".venv"
    (venv / "bin").mkdir(parents=True)
    py = venv / "bin" / "python"
    py.write_text("")
    front = tmp_path / "frontend"
    (front / "node_modules").mkdir(parents=True)
    config = b / "config.toml"
    config.write_text("")
    for name, value in (("BACKEND", b), ("VENV", venv), ("FRONTEND", front), ("CONFIG", config), ("ROOT", tmp_path)):
        monkeypatch.setattr(launcher, name, value)
    monkeypatch.setattr(launcher, "venv_python", lambda: py)
    monkeypatch.setattr(launcher, "venv_python_version", lambda p: "3.12")
    monkeypatch.setattr(launcher, "this_machine", lambda python: {**LINUX, "python": python})
    monkeypatch.setattr(launcher, "which", lambda name: None)
    ran, said, fail = [], [], []
    monkeypatch.setattr(launcher, "say", said.append)

    def run(cmd, cwd=None, check=True, **kw):
        ran.append(cmd[-1])
        if fail and cmd[-1].endswith(fail[0]):
            raise subprocess.CalledProcessError(1, cmd)

    monkeypatch.setattr(launcher, "run", run)
    launcher.setup(verbose=False)
    assert ran == [str(b / "requirements.lock")] and "requirements.lock" in said[0]
    assert (venv / ".syrax-requirements").read_text() == launcher.requirements_stamp(b)
    ran.clear()
    launcher.setup(verbose=False)
    assert ran == []  # stamped: nothing to install
    (venv / ".syrax-requirements").unlink()
    fail.append("requirements.lock")
    said.clear()
    launcher.setup(verbose=False)
    assert ran == [str(b / "requirements.lock"), str(b / "requirements-syrax.txt")]
    assert "could not be installed" in said[1] and "versions may differ" in said[1]
    # another platform: straight to the requirements file, and the reason is said
    (venv / ".syrax-requirements").unlink()
    ran.clear(), said.clear(), fail.clear()
    monkeypatch.setattr(launcher, "this_machine", lambda python: {"platform": "windows", "machine": "x86_64", "python": python})
    launcher.setup(verbose=False)
    assert ran == [str(b / "requirements-syrax.txt")] and "this is windows" in said[0]


def test_the_frontend_is_installed_with_npm_ci_only_when_that_is_safe(launcher, tmp_path):
    f = tmp_path / "frontend"
    f.mkdir()
    assert launcher.frontend_install_cmd("npm", f) == ["npm", "install", "--no-audit", "--no-fund"]  # no package-lock.json
    (f / "package-lock.json").write_text("{}")
    assert launcher.frontend_install_cmd("npm", f) == ["npm", "ci", "--no-audit", "--no-fund"]
    (f / "node_modules").mkdir()
    assert launcher.frontend_install_cmd("npm", f)[1] == "install"  # npm ci would delete what is there
    assert (ROOT / "frontend" / "package-lock.json").is_file()


def test_the_lock_is_written_only_from_exact_index_versions(launcher):
    text = launcher.lock_text(["websockets==15.0.1", "", "numpy==2.4.1", "Send2Trash==2.1.0"], LINUX, "2026-12-24")
    assert launcher.lock_target(text) == LINUX
    assert [line for line in text.splitlines() if not line.startswith("#")] == ["numpy==2.4.1", "Send2Trash==2.1.0", "websockets==15.0.1"]
    for bad in ("-e git+https://example.org/x.git#egg=x", "mypkg @ file:///home/me/mypkg", "numpy>=2"):
        with pytest.raises(ValueError) as e:
            launcher.lock_text(["numpy==2.4.1", bad], LINUX, "2026-12-24")
        assert bad in str(e.value)
    with pytest.raises(ValueError):
        launcher.lock_text([], LINUX, "2026-12-24")
