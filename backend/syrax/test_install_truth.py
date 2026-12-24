"""Audit 2026-12-24: backend/setup.py carried a requirements list of its own that contradicted requirements.txt
(pydantic ~=2.10.4 against >=2.11, pillow <11 against >=12.3), and backend/requirements.lock is read by nothing, so
it could fall behind without a word. setup.py now reads the requirements files, and every package they name must
have its exact version in the lock."""

import importlib.util
import re
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
FILES = ("requirements-syrax.txt", "requirements.txt")


def lines(name: str) -> list:
    """The requirement lines of one file: no comments, no blank lines, no -r include."""
    out = []
    for raw in (BACKEND / name).read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if line and not line.startswith("-r"):
            out.append(line)
    return out


def name_of(requirement: str) -> str:
    return re.sub(r"[-_.]+", "-", re.split(r"[<>=!~\[; ]", requirement, maxsplit=1)[0]).lower()


def setup_py():
    spec = importlib.util.spec_from_file_location("syrax_setup_py", BACKEND / "setup.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # importing it installs nothing: setup() runs only as a script
    return mod


def test_setup_py_requires_exactly_what_the_requirements_files_declare():
    got = setup_py().requirements()
    want = lines("requirements-syrax.txt") + lines("requirements.txt")
    assert sorted(got) == sorted(want) and len(got) == len(set(got))
    assert "pydantic>=2.11,<3" in got and "pillow>=12.3,<13" in got and "websockets>=13,<16" in got
    assert not [r for r in got if "#" in r or r.startswith("-r")]
    text = (BACKEND / "setup.py").read_text(encoding="utf-8")
    assert "install_requires=requirements()" in text and '"syrax=main:main"' not in text


def test_the_setup_entry_point_exists():
    from syrax import server

    assert '"syrax=syrax.server:main"' in (BACKEND / "setup.py").read_text(encoding="utf-8") and callable(server.main)


def test_every_declared_package_is_pinned_in_the_lock():
    locked = {}
    for raw in (BACKEND / "requirements.lock").read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if line:
            assert "==" in line, f"the lock pins exact versions: {line}"
            locked[name_of(line)] = line.split("==", 1)[1]
    declared = {name_of(r) for f in FILES for r in lines(f)}
    assert declared and not sorted(declared - set(locked)), sorted(declared - set(locked))
    # an exact pin in the requirements files is the same version in the lock
    for r in (r for f in FILES for r in lines(f) if "==" in r):
        assert locked[name_of(r)] == r.split("==", 1)[1].strip(), r


def test_the_dockerfile_says_it_does_not_start_syrax():
    head = (BACKEND / "Dockerfile").read_text(encoding="utf-8").split("FROM", 1)[0]
    assert "does NOT start SYRAX" in head and "not supported" in head
