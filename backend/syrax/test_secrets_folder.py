"""2026-12-01 (AUDIT_2026-11-01 section 7, "Reading in the gate"): the release gate's tests run code SYRAX may have
written, confined by Landlock, and could still READ backend/config with the brain keys in it (Landlock only grants; the
tests need the home folder). The keys, tokens, the journal's chain key and the backups now live in a folder outside
the repository (syrax.paths), moved there once at start, and every confinement leaves that folder out of its read
grants. Fake values only; every secrets folder here is a temporary one."""

import json
import logging
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from syrax import _confine, backup, guard, paths, permissions as P, tools
from syrax.journal import BACKEND_ROOT, Journal

FAKE = "fake-key-not-real-0000"
needs_landlock = pytest.mark.skipif(_confine.abi() < 1, reason="Landlock is not available on this system")
posix = pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")


@pytest.fixture
def secrets(tmp_path, monkeypatch):
    d = tmp_path / "secrets"
    monkeypatch.setenv(paths.ENV, str(d))
    return d


# ——— where the folder is ———

def test_default_folder_per_system_and_the_override(monkeypatch, tmp_path):
    monkeypatch.delenv(paths.ENV, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "h"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "h"))  # Windows: Path.home() and ~ read USERPROFILE (host check 12-09)
    monkeypatch.setattr(sys, "platform", "linux")
    assert paths.secrets_dir() == tmp_path / "h" / ".local" / "share" / "syrax-secrets"
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "AppData" / "Local"))
    assert paths.secrets_dir() == tmp_path / "AppData" / "Local" / "syrax-secrets"
    monkeypatch.setenv(paths.ENV, "~/elsewhere")
    assert paths.secrets_dir() == tmp_path / "h" / "elsewhere"  # ~ expanded, absolute
    assert paths.secret_file("ws.token") == tmp_path / "h" / "elsewhere" / "ws.token"
    assert paths.backups_dir() == tmp_path / "h" / "elsewhere" / "backups"


def test_the_folder_is_outside_the_repository_by_default(monkeypatch):
    monkeypatch.delenv(paths.ENV, raising=False)
    d = paths.secrets_dir().resolve()
    assert not d.is_relative_to(BACKEND_ROOT.parent.resolve())


def test_the_live_journal_keeps_its_key_in_the_folder_any_other_beside_it(secrets, tmp_path):
    live = tmp_path / "tree" / "backend" / "config" / "journal.db"
    assert paths.journal_key_file(live) == secrets / "journal.db.key"
    assert paths.journal_key_file(tmp_path / "j.db") == Path(f"{tmp_path / 'j.db'}.key")
    j = Journal(live)
    try:
        assert j.verify_chain()["ok"]
        j.record_sync("test.event", {"n": 1})
        assert (secrets / "journal.db.key").is_file() and not (live.parent / "journal.db.key").exists()
        assert j.verify_chain()["ok"]
    finally:
        j.close()
    if os.name == "posix":
        assert stat.S_IMODE(os.stat(secrets / "journal.db.key").st_mode) == 0o600
        assert stat.S_IMODE(os.stat(secrets).st_mode) == 0o700


def test_a_live_journal_not_migrated_yet_keeps_using_its_old_key(secrets, tmp_path):
    """New code that opens the live journal before the start-up move (a status tool) must not make a second key:
    every chained event would fail, and the move would then keep the new key over the real one."""
    live = tmp_path / "tree" / "backend" / "config" / "journal.db"
    live.parent.mkdir(parents=True)
    old_key = live.parent / "journal.db.key"
    old_key.write_bytes(b"k" * 32)
    j = Journal(live)
    try:
        j.record_sync("test.event", {"n": 1})
        assert j.verify_chain()["ok"]
    finally:
        j.close()
    assert not (secrets / "journal.db.key").exists() and old_key.read_bytes() == b"k" * 32
    paths.migrate(live.parent, secrets)
    j = Journal(live)
    try:
        assert j.verify_chain()["ok"]  # the moved key proves the same chain
    finally:
        j.close()


# ——— the one-time move ———

def _old(tmp_path) -> Path:
    old = tmp_path / "repo" / "backend" / "config"
    old.mkdir(parents=True)
    for name in ("brains.json", "ws.token", "phone.token", "portal.token", "journal.db.key"):
        (old / name).write_text(FAKE + name, encoding="utf-8")
        if os.name == "posix":
            os.chmod(old / name, 0o600)
    (old / "config.toml").write_text("[llm]\n", encoding="utf-8")
    (old / "journal.db").write_bytes(b"not moved")
    (old / "backups" / "20261130-010101").mkdir(parents=True)
    (old / "backups" / "20261130-010101" / "brains.json").write_text(FAKE, encoding="utf-8")
    return old


def test_migration_moves_each_secret_once_and_leaves_the_rest(tmp_path, caplog):
    old, dest = _old(tmp_path), tmp_path / "secrets"
    with caplog.at_level(logging.WARNING, logger="syrax.paths"):
        r = paths.migrate(old, dest)
    assert sorted(r["moved"]) == sorted(["brains.json", "ws.token", "phone.token", "portal.token", "journal.db.key", "backups"])
    assert r["kept_both"] == [] and r["failed"] == []
    for name in ("brains.json", "ws.token", "phone.token", "portal.token", "journal.db.key"):
        assert not (old / name).exists() and (dest / name).read_text(encoding="utf-8") == FAKE + name
    assert (dest / "backups" / "20261130-010101" / "brains.json").is_file() and not (old / "backups").exists()
    assert (old / "config.toml").is_file() and (old / "journal.db").is_file()  # not secrets: they stay
    assert FAKE not in caplog.text  # names only, never contents
    if os.name == "posix":
        assert stat.S_IMODE(os.stat(dest).st_mode) == 0o700
        assert stat.S_IMODE(os.stat(dest / "brains.json").st_mode) == 0o600
    assert paths.migrate(old, dest) == {"moved": [], "kept_both": [], "failed": []}  # idempotent


def test_migration_never_overwrites_a_destination(tmp_path, caplog):
    old, dest = _old(tmp_path), tmp_path / "secrets"
    dest.mkdir()
    (dest / "brains.json").write_text("the newer one", encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="syrax.paths"):
        r = paths.migrate(old, dest)
    assert r["kept_both"] == ["brains.json"] and "brains.json" not in r["moved"]
    assert (dest / "brains.json").read_text(encoding="utf-8") == "the newer one"
    assert (old / "brains.json").read_text(encoding="utf-8") == FAKE + "brains.json"  # left in place
    assert "brains.json" in caplog.text and FAKE not in caplog.text and "the newer one" not in caplog.text


@posix
def test_migration_across_filesystems_copies_with_mode_and_removes_the_old(tmp_path, monkeypatch):
    old, dest = _old(tmp_path), tmp_path / "secrets"
    os.chmod(old / "ws.token", 0o640)
    real = os.replace

    def cross(src, dst):
        if Path(src).parent == old:
            raise OSError(18, "Invalid cross-device link")
        return real(src, dst)

    monkeypatch.setattr(paths.os, "replace", cross)
    r = paths.migrate(old, dest)
    assert "ws.token" in r["moved"] and "backups" in r["moved"]
    assert not (old / "ws.token").exists() and (dest / "ws.token").read_text(encoding="utf-8") == FAKE + "ws.token"
    assert stat.S_IMODE(os.stat(dest / "ws.token").st_mode) == 0o600  # owner-only, never wider than before
    assert not list(dest.glob("*.migrating"))


def test_a_symlinked_secret_is_left_alone(tmp_path):
    old, dest = tmp_path / "backend" / "config", tmp_path / "secrets"
    old.mkdir(parents=True)
    (tmp_path / "elsewhere.json").write_text(FAKE, encoding="utf-8")
    try:
        (old / "brains.json").symlink_to(tmp_path / "elsewhere.json")
    except OSError as e:
        pytest.skip(f"no symlinks here: {e}")
    assert paths.migrate(old, dest)["failed"] == ["brains.json"]
    assert (old / "brains.json").is_symlink() and not (dest / "brains.json").exists()


def test_the_suite_never_migrates_the_real_config(monkeypatch, tmp_path):
    # conftest sets SYRAX_NO_SECRETS_MIGRATION: migrate() with no arguments (what launch() and the server call) is a no-op
    assert os.environ.get(paths.NO_MIGRATE) == "1"
    monkeypatch.setattr(paths, "OLD_CONFIG", _old(tmp_path))
    assert paths.migrate() == {"moved": [], "kept_both": [], "failed": []}
    assert (paths.OLD_CONFIG / "brains.json").exists()


# ——— every reader uses the folder ———

def test_every_reader_names_the_secrets_folder(tmp_path):
    secrets = tmp_path / "s"
    env = {k: v for k, v in os.environ.items() if not k.startswith("SYRAX_")}
    env.update({paths.ENV: str(secrets), "OPENMANUS_DISABLE_BROWSER_USE": "1", "SYRAX_BROWSER": "0"})
    code = ("from syrax import auth, phone, linuxinput, brains, backup, paths\n"
            "print(auth.TOKEN_FILE); print(phone.TOKEN_FILE); print(linuxinput.TOKEN_FILE); print(brains.BRAINS_FILE)\n"
            "print(backup.BACKUP_ROOT); print(paths.journal_key_file(backup.DEFAULT_FILE))\n")
    out = subprocess.run([sys.executable, "-c", code], cwd=str(BACKEND_ROOT), env=env, capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-2000:]
    got = out.stdout.split()[-6:]
    assert got == [str(secrets / n) for n in ("ws.token", "phone.token", "portal.token", "brains.json", "backups", "journal.db.key")]


@posix
def test_a_new_token_lands_owner_only_in_the_folder(secrets):
    from syrax import auth

    tok = auth.token(paths.token_file())
    assert (secrets / "ws.token").read_text(encoding="utf-8").strip() == tok
    assert stat.S_IMODE(os.stat(secrets).st_mode) == 0o700 and stat.S_IMODE(os.stat(secrets / "ws.token").st_mode) == 0o600


def test_snapshot_and_restore_of_the_live_layout_use_the_folder(secrets, tmp_path, monkeypatch):
    cfg = tmp_path / "tree" / "backend" / "config"
    cfg.mkdir(parents=True)
    (cfg / "memory.json").write_text("{}", encoding="utf-8")
    secrets.mkdir()
    (secrets / "brains.json").write_text(json.dumps({"keys": {"groq": FAKE}}), encoding="utf-8")
    j = Journal(cfg / "journal.db")
    try:
        j.record_sync("test.event", {"n": 1})
        m = backup.snapshot(j, now=1_800_000_000.0)
    finally:
        j.close()
    d = Path(m["dir"])
    assert d.parent == secrets / "backups" and not (cfg / "backups").exists()
    assert {"brains.json", "journal.db.key", "memory.json", "journal.db"} <= set(m["files"]) and m["secrets"]
    (secrets / "brains.json").write_text("changed", encoding="utf-8")
    monkeypatch.setattr(backup, "running", lambda config_dir=None: None)
    r = backup.restore(d, config_dir=cfg, now=1_800_000_100.0)
    assert r["ok"], r
    assert json.loads((secrets / "brains.json").read_text(encoding="utf-8")) == {"keys": {"groq": FAKE}}
    assert not (cfg / "brains.json").exists() and not (cfg / "journal.db.key").exists()
    assert Path(r["replaced_to"]).parent == secrets / "backups"


def test_the_guard_seals_the_folder(secrets):
    sealed = guard.protected_paths()
    assert f"{secrets.resolve()}{os.sep}" in sealed
    assert str((secrets / "brains.json").resolve()) in sealed or os.getenv("SYRAX_BRAINS_FILE")


# ——— the static gate ———

@pytest.mark.parametrize("code", [
    'print(open("{d}/brains.json").read())',
    'import os\nprint(open(os.path.expanduser("~/.local/share/syrax-secrets/x")).read())',
    'import os\nd = os.path.join(os.path.expanduser("~"), ".local", "share", "syrax-" "secrets")\nprint(os.listdir(d))',
    'import os\nprint(os.environ.get("SYRAX_SECRETS_DIR"))',
])
def test_own_work_naming_the_folder_is_refused(secrets, code):
    d = P.classify("python_execute", {"code": code.replace("{d}", str(secrets))})
    for kind in ("autonomous", "eval"):
        v = P.decide(d, kind, "improve the weather skill")
        assert v.action == "refuse", (kind, d.targets)


def test_the_folder_is_never_written_through_a_tool_and_own_work_does_not_view_it(secrets):
    target = str(secrets / "brains.json")
    view = P.classify("str_replace_editor", {"command": "view", "path": target})
    assert P.decide(view, "autonomous", "look around").action == "refuse"
    edit = P.classify("str_replace_editor", {"command": "create", "path": target, "file_text": "{}"})
    assert P.decide(edit, "conversation", f"write {target}").action == "refuse"
    other = P.classify("str_replace_editor", {"command": "view", "path": str(secrets.parent / "notes.txt")})
    assert P.decide(other, "autonomous", "look around").action != "refuse"  # only the folder itself


def test_a_release_may_not_carry_the_folder_or_the_old_names():
    from syrax.devloop import JUDGES, scope_problems

    assert "backend/syrax/paths.py" in JUDGES
    for path in ("backend/syrax/syrax-secrets/brains.json", "backend/config/ws.token", "backend/config/backups/x/manifest.json"):
        assert scope_problems({path: "M"}), path
    assert "backend/config/phone.token" in P.PROTECTED_DATA and "backend/config/portal.token" in P.PROTECTED_DATA


# ——— the read grants ———

def test_grants_walk_only_the_ancestors_of_the_folder(tmp_path):
    home = tmp_path / "home"
    for d in (".local/share/syrax-secrets", ".local/share/other", ".local/bin", "Documents", ".config"):
        (home / d).mkdir(parents=True)
    sealed = {(home / ".local" / "share" / "syrax-secrets").resolve()}
    got = set(tools._grant(home, sealed))
    assert got == {str(home / ".local" / "share" / "other"), str(home / ".local" / "bin"), str(home / "Documents"), str(home / ".config")}
    assert set(tools._carve([str(home), "/usr"], sealed)) == got | {"/usr"}
    assert tools._carve([str(home / ".local" / "share" / "syrax-secrets" / "x")], sealed) == []


def test_no_confinement_grants_reading_the_folder(secrets, tmp_path):
    secrets.mkdir()
    real = os.path.realpath(secrets)

    def leaks(roots):
        return [r for r in roots if os.path.realpath(r) == real or os.path.realpath(r).startswith(real + os.sep)
                or real.startswith(os.path.realpath(r).rstrip(os.sep) + os.sep)]

    assert leaks(tools.gate_read_roots()) == []
    assert leaks(tools.read_roots()) == []
    spec = tools.confinement("autonomous", str(tmp_path / "o"), str(tmp_path / "t"), 30)
    assert leaks(spec["readable"]) == [] and leaks(spec["writable"]) == []


@needs_landlock
def test_the_release_gate_command_is_read_limited():
    from syrax import verify

    gate = next(g for g in verify.default_gates(BACKEND_ROOT.parent) if g.name == "pytest")
    cmd = [str(c) for c in gate.cmd]
    assert "--read-limited" in cmd and ["--list", "/"] == cmd[cmd.index("--list"):cmd.index("--list") + 2]
    reads = {cmd[i + 1] for i, a in enumerate(cmd) if a == "--read"}
    real = os.path.realpath(paths.secrets_dir())
    assert not any(os.path.realpath(r) == real or real.startswith(os.path.realpath(r).rstrip("/") + "/") for r in reads)


PROBE = r"""
import os, sys
secret, normal, home = sys.argv[1:4]
for label, fn in (("secret", lambda: open(secret).read()), ("normal", lambda: open(normal).read(64)),
                  ("home_listing", lambda: os.listdir(home)), ("secret_listing", lambda: os.listdir(os.path.dirname(secret)))):
    try:
        fn(); print(label, "OK")
    except PermissionError:
        print(label, "EACCES")
"""


@needs_landlock
def test_a_confined_child_cannot_read_the_folder_and_still_reads_the_rest(secrets, tmp_path):
    """The real kernel boundary: the gate's read grants (tools.gate_read_roots), applied by _confine.wrap like the
    release gate, the preflight and compare_versions do. A fake key in a temporary secrets folder."""
    secrets.mkdir()
    (secrets / "brains.json").write_text(json.dumps({"keys": {"groq": FAKE}}), encoding="utf-8")
    work = tmp_path / "work"
    work.mkdir()
    normal = BACKEND_ROOT.parent / "README.md"  # a file in the home folder's tree, like the tests read
    cmd = _confine.wrap([sys.executable, "-c", PROBE, str(secrets / "brains.json"), str(normal), str(Path.home())],
                        [str(work)], readable=tools.gate_read_roots(), listable=["/"])
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-2000:]
    got = dict(line.split() for line in out.stdout.splitlines() if line.strip())
    assert got["secret"] == "EACCES"
    assert got["normal"] == "OK" and got["home_listing"] == "OK"
    assert got["secret_listing"] == "OK"  # names may show (listing is granted everywhere), contents never
    assert FAKE not in out.stdout + out.stderr


def test_the_windows_rule_sees_an_ancestor_with_backslashes_and_any_case(monkeypatch):
    """Windows host check 2026-12-09: "/" was the only separator, so `.local` was not an ancestor of the sealed folder."""
    import ntpath

    monkeypatch.setattr(tools, "_PATHMOD", ntpath)
    sealed = r"C:\Users\Prince\AppData\Local\syrax-secrets"
    assert tools._inside(r"C:\Users\Prince\AppData\Local\syrax-secrets\brains.json", sealed)
    assert tools._inside(sealed, r"c:\users\prince\appdata")  # an ancestor, whatever the case
    assert tools._inside(sealed, "C:/Users/Prince/AppData/Local/")  # forward slashes and a trailing one
    assert not tools._inside(r"C:\Users\Prince\AppData\Local\syrax-secrets-old", sealed)
    assert not tools._inside(sealed, r"C:\Users\Prince\AppData\Lo")


def test_the_gate_walks_the_system_drive_root():
    """Windows host check 2026-12-09: Path("/") gave "\\Users" with no drive; the root is the drive's own now."""
    roots = tools.gate_read_roots()
    assert roots and all(os.path.isabs(r) and os.path.splitdrive(r)[0] == os.path.splitdrive(os.path.abspath(os.sep))[0] for r in roots)
