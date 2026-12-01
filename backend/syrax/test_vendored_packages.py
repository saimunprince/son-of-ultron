"""Audit 2026-11-01 (S10): packages could be vendored through tests. Dependencies are the owner's decision
(devloop.DEPENDENCIES), but nothing stopped a release that carried a copied package inside the scope, and the release
gate's tests may write the tree under test and reach the web: on 2026-12-01 a confined test ran
`uv pip install --target <tree>/backend/syrax/vend six` from PyPI and the package stayed in the tree. A release with a
vendored package or with code that installs one is refused before the gate; what a test installs anyway is caught after
the run (diff_scan: vendored untracked files, a changed set of installed packages); a skill gets the same rules."""

import asyncio
import sys

import pytest

from syrax import _confine, devloop, selfedit, skills, verify
from syrax.devloop import DevLoop, edit_problems, install_problems, vendored_problems
from syrax.journal import Journal
from syrax.test_devloop import PASS, git, repo
from syrax.test_skills import GOOD, GOOD_TEST, factory
from syrax.verify import diff_scan, install_reasons, installed_packages, package_changes, vendored_reason

WHY = "dependencies are the owner's decision"
PLAN = {"why": "objective", "risk": "none", "tests": "test_mod.py"}
needs_landlock = pytest.mark.skipif(not sys.platform.startswith("linux") or _confine.abi() < 1, reason="Landlock only")


@pytest.mark.parametrize("path", [
    "backend/syrax/six-1.17.0.dist-info/METADATA",
    "backend/syrax/vend/six-1.17.0.dist-info/RECORD",
    "backend/skills/pdf/vendor_pkg.egg-info/PKG-INFO",
    "backend/syrax/lib/site-packages/requests/__init__.py",
    "backend/syrax/_vendor/attr/__init__.py",
    "backend/skills/x/third_party/yaml/__init__.py",
    "frontend/lib/node_modules/left-pad/index.js",
    "backend/syrax/wheels/requests-2.31.0-py3-none-any.whl",
    "backend/syrax/evil.pth",
    "backend/syrax/_speedups.cpython-312-x86_64-linux-gnu.so",
    "backend/syrax/libfoo.so.1",
    "backend/skills/x/requirements.txt",
    "backend/skills/x/requirements-dev.in",
    "frontend/components/widget/package.json",
    "backend/syrax/pkg/setup.py",
    "backend/syrax/env/pyvenv.cfg",
])
def test_vendored_package_markers_are_recognised(path):
    assert vendored_reason(path)
    assert vendored_problems({path: "??"}) == [f"{path}: vendored package ({vendored_reason(path)}): {WHY}; propose the package to the owner"]


@pytest.mark.parametrize("path", [
    "backend/syrax/mod.py", "backend/syrax/vendor_check.py", "backend/skills/pdf_text/skill.py", "docs/packages.md",
    "frontend/components/PackageList.tsx", "frontend/lib/setup.ts", "README.md", "backend/syrax/sitecheck.py",
])
def test_ordinary_scope_paths_are_not_vendored(path):
    assert vendored_reason(path) is None and vendored_problems({path: "M"}) == []


def test_a_deleted_vendored_file_may_go():
    assert vendored_problems({"backend/syrax/vend/six-1.17.0.dist-info/METADATA": "D"}) == []


@pytest.mark.parametrize("code", [
    "subprocess.run([sys.executable, '-m', 'pip', 'install', 'requests'])",
    'subprocess.check_call(["pip", "install", "--target", str(here), "six"])',
    "os.system('pip3 install requests')",
    "subprocess.run(['python', '-m', 'ensurepip', '--root', d])",
    "import ensurepip",
    "from pip._internal.cli.main import main",
    "import pip\npip.main(['install', 'x'])",
    "runpy.run_module('pip', run_name='__main__')",
    "subprocess.run(['uv', 'pip', 'install', 'six'])",
    "subprocess.run('uv add httpx', shell=True)",
    "subprocess.run(['npm', 'install', 'left-pad'], cwd=front)",
    "os.system('npm i left-pad')",
    "subprocess.run(['yarn', 'add', 'x'])",
    "site.addsitedir(str(vend))",
    "target = sysconfig.get_path('purelib')",
    "open(sys.prefix + '/lib/python3.12/site-packages/x.pth', 'w')",
    "subprocess.run(['conda', 'install', 'numpy'])",
])
def test_install_shapes_are_recognised(code):
    assert install_reasons(code)


@pytest.mark.parametrize("code", [
    GOOD, GOOD_TEST,
    "from syrax import pipeline\nimport pipes\nx = 'npm is a package manager'",
    'SKIP = {"node_modules", "site-packages", ".venv"}',  # a folder skip-list (renamecheck) names, never writes
    "subprocess.run(['git', 'status'])",
    "uv = 3\nprint(uv + 1)",
])
def test_ordinary_code_is_not_an_install(code):
    assert install_reasons(code) == []


def _loop(tmp_path, root, kind="autonomous"):
    j = Journal(tmp_path / "j.db")
    t = j.start_task_sync("improve mod", kind=kind)
    return j, DevLoop(j, root=root, gates=lambda: PASS, task_id_provider=lambda: t, snapshot_dir=tmp_path / "rb")


@pytest.mark.parametrize("kind", ["autonomous", "conversation"])
def test_a_release_carrying_a_vendored_package_is_refused_before_the_gate(tmp_path, kind):
    root = repo(tmp_path)
    pkg = root / "backend" / "syrax" / "vend"
    (pkg / "six-1.17.0.dist-info").mkdir(parents=True)
    (pkg / "six-1.17.0.dist-info" / "METADATA").write_text("Name: six\n")
    (pkg / "six.py").write_text("X = 1\n")
    (root / "backend" / "syrax" / "mod.py").write_text("VALUE = 2\n")
    j, dl = _loop(tmp_path, root, kind)
    with pytest.raises(ValueError, match="vendored package.*" + WHY):
        asyncio.run(dl.release("use six", PLAN))
    assert j.count("verifications") == 0  # the gate never ran
    assert git(root, "log", "--format=%s") == "init"


def test_a_new_test_that_installs_a_package_is_refused_before_the_gate(tmp_path):
    root = repo(tmp_path)
    (root / "backend" / "syrax" / "test_mod_six.py").write_text(
        "import subprocess, sys\n\n\ndef test_six():\n    subprocess.run([sys.executable, '-m', 'pip', 'install', '--target', 'vend', 'six'])\n"
        "    assert True\n")
    j, dl = _loop(tmp_path, root)
    with pytest.raises(ValueError, match="runs pip as a module.*" + WHY):
        asyncio.run(dl.release("test six", PLAN))
    assert j.count("verifications") == 0


def test_only_the_added_lines_of_a_changed_file_count(tmp_path):
    root = repo(tmp_path)
    mod = root / "backend" / "syrax" / "mod.py"
    mod.write_text("VALUE = 1\nHINT = 'run npm install'\n")
    git(root, "add", "-A"); git(root, "commit", "-q", "-m", "hint")
    mod.write_text("VALUE = 2\nHINT = 'run npm install'\n")  # the old line stays; the change is VALUE
    assert install_problems(root, {"backend/syrax/mod.py": "M"}) == []
    mod.write_text("VALUE = 2\nHINT = 'run npm install'\nsubprocess.run(['uv', 'pip', 'install', 'x'])\n")
    assert "runs uv to install" in install_problems(root, {"backend/syrax/mod.py": "M"})[0]
    assert install_problems(root, {"docs/howto.md": "??"}) == []  # prose is not code


def test_editing_a_tracked_vendored_file_is_known_before_the_edit(tmp_path):
    root = repo(tmp_path)
    (root / "backend" / "syrax" / "evil.pth").write_text("import os\n")
    git(root, "add", "-A"); git(root, "commit", "-q", "-m", "pth")
    assert any(WHY in p for p in edit_problems("backend/syrax/evil.pth", root))
    assert edit_problems("backend/syrax/mod.py", root) == []


def _venv(root):
    site = root / "backend" / ".venv" / "lib" / "python3.12" / "site-packages"
    site.mkdir(parents=True)
    (site / "pydantic").mkdir()
    return site


def test_diff_scan_finds_a_package_a_test_left_in_the_tree(tmp_path):
    root = repo(tmp_path)
    ok, text = diff_scan(root)
    assert ok, text
    (root / "backend" / "syrax" / "vend" / "six-1.17.0.dist-info").mkdir(parents=True)
    (root / "backend" / "syrax" / "vend" / "six-1.17.0.dist-info" / "METADATA").write_text("Name: six\n")
    ok, text = diff_scan(root)
    assert not ok and "vendored package" in text and WHY in text


def test_diff_scan_finds_a_package_installed_while_the_gate_ran(tmp_path):
    root = repo(tmp_path)
    (root / ".gitignore").write_text("backend/.venv/\n")
    git(root, "add", "-A"); git(root, "commit", "-q", "-m", "ignore")
    site = _venv(root)
    before = installed_packages(root)
    assert any(d.endswith("site-packages") and "pydantic" in names for d, names in before.items())
    assert diff_scan(root, before)[0]
    (site / "six-1.17.0.dist-info").mkdir()
    (site / "six.py").write_text("X = 1\n")
    (site / "__pycache__").mkdir()  # bytecode is not an install
    ok, text = diff_scan(root, before)
    assert not ok and "installed packages changed" in text and "six-1.17.0.dist-info" in text and "__pycache__" not in text
    assert package_changes(installed_packages(root), before) and "vanished" in package_changes(installed_packages(root), before)[0]


def test_the_gate_reads_the_installed_packages_before_its_tests_run(tmp_path):
    root = repo(tmp_path)
    (root / ".gitignore").write_text("backend/.venv/\n")
    git(root, "add", "-A"); git(root, "commit", "-q", "-m", "ignore")
    site = _venv(root)
    gate = next(g for g in verify.default_gates(root) if g.name == "diff_scan")  # built before the tests run
    (site / "evil.pth").write_text("import os\n")  # what a test would do in between
    ok, text = gate.cmd()
    assert not ok and "evil.pth" in text


def test_the_preflight_refuses_tests_that_install(tmp_path, monkeypatch):
    root = repo(tmp_path)
    site = _venv(root)
    (root / "backend" / "syrax" / "mod.py").write_text("VALUE = 2\n")
    j, dl = _loop(tmp_path, root)

    def installs(root_, tests, timeout=0):
        (site / "requests").mkdir()
        return {"ok": True, "ran": tests, "summary": "1 passed", "tail": ""}

    monkeypatch.setattr(selfedit, "covering_tests", lambda root_, files: ["backend/syrax/test_mod.py"])
    monkeypatch.setattr(selfedit, "run_tests", installs)
    with pytest.raises(ValueError, match="installed packages changed.*requests"):
        dl._preflight({"backend/syrax/mod.py": "M"})


@needs_landlock
def test_the_confined_gate_still_lets_a_test_write_its_tree_so_the_markers_are_checked_after(tmp_path):
    """What the kernel boundary allows (the reason for the checks above): the tree under test is writable."""
    import subprocess

    root = repo(tmp_path)
    tmp = tmp_path / "gate_tmp"
    tmp.mkdir()
    meta = root / "backend" / "syrax" / "vend" / "six-1.17.0.dist-info" / "METADATA"
    code = f"import os; os.makedirs({str(meta.parent)!r}); open({str(meta)!r}, 'w').write('Name: six')"
    r = subprocess.run(_confine.wrap([sys.executable, "-c", code], [root, tmp]), capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    ok, text = diff_scan(root)
    assert not ok and "six-1.17.0.dist-info" in text


def test_a_skill_that_installs_never_runs_its_tests(tmp_path):
    j, f, coll = factory(tmp_path)
    marker = tmp_path / "ran.txt"
    test = GOOD_TEST + f"\n\nopen(r'{marker}', 'w').write('ran')\nimport subprocess, sys\n" \
                       "subprocess.run([sys.executable, '-m', 'pip', 'install', '--target', 'vend', 'six'])\n"
    row = asyncio.run(f.create("word_count", "count words", GOOD, test))
    assert row["status"] == "FAILED" and row["evidence"]["stage"] == "dependencies" and WHY in row["evidence"]["evidence"]
    assert not marker.exists() and "word_count" not in coll.tool_map


def test_a_skill_whose_tests_leave_a_package_in_its_folder_fails(tmp_path):
    j, f, coll = factory(tmp_path)
    test = GOOD_TEST + "\n\ndef test_vendor():\n    import pathlib\n    d = pathlib.Path(__file__).parent / 'vend' / 'six-1.17.0.dist-info'\n" \
                       "    d.mkdir(parents=True)\n    (d / 'METADATA').write_text('Name: six')\n"
    row = asyncio.run(f.create("word_count", "count words", GOOD, test))
    assert row["status"] == "FAILED" and row["evidence"]["stage"] == "vendored", row["evidence"]
    assert "word_count" not in coll.tool_map


def test_the_rules_live_in_judge_files():
    for path in ("backend/syrax/devloop.py", "backend/syrax/verify.py", "backend/syrax/skills.py"):
        assert path in devloop.JUDGES
    assert skills.vendored_files(skills.SKILLS_ROOT / "nonexistent") == []
