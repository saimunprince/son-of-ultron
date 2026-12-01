"""Where SYRAX keeps its secrets: a folder outside the repository (2026-12-01, AUDIT_2026-11-01 section 7).

Why. The release gate runs tests SYRAX may have written, confined by Landlock (syrax._confine). Landlock only grants,
it cannot carve a folder out of a granted tree, and the tests need to read the home folder and the repository; so
backend/config, which held the brain keys, stayed readable to them. The secrets now live in a folder of their own
that every confinement leaves out of its read grants (tools.gate_read_roots, read_roots, human_boundary):

- Linux / macOS: ``~/.local/share/syrax-secrets`` (mode 700)
- Windows: ``%LOCALAPPDATA%\\syrax-secrets`` (no Landlock there: the move is for one layout everywhere)
- ``SYRAX_SECRETS_DIR`` overrides both (tests point it at a temporary folder).

What lives there: SECRET_NAMES (the brain keys and their temp file, the UI, phone and portal tokens, the journal
chain's HMAC key) and the verified backups (backups/<stamp>/, each holding a copy of the keys and of the journal).

``migrate()`` moves them once from backend/config at start (syrax.py launch, ``python -m syrax.server``): a file present
in backend/config and absent in the secrets folder is moved (os.replace on one filesystem, else copied with its mode,
fsynced and the old one removed); a destination that exists is never overwritten (the old file stays, a warning names
it). Only names are logged, never contents. Standard library only: the launcher imports it before any venv exists.

It is a judge file (devloop.JUDGES): only a human moves the secrets.
"""

from __future__ import annotations

import logging
import os
import shutil
import stat
import sys
from pathlib import Path
from typing import Dict, List, Optional

log = logging.getLogger("syrax.paths")

ENV = "SYRAX_SECRETS_DIR"
NO_MIGRATE = "SYRAX_NO_SECRETS_MIGRATION"  # set by the test suite: migrate() without arguments does nothing
FOLDER = "syrax-secrets"
BACKEND_ROOT = Path(__file__).resolve().parents[1]
OLD_CONFIG = BACKEND_ROOT / "config"
# the files that moved; brains.tmp is brains.py's temp file while it saves (normally absent)
SECRET_NAMES = ("brains.json", "brains.tmp", "ws.token", "phone.token", "portal.token", "journal.db.key")
BACKUPS = "backups"
JOURNAL_KEY = "journal.db.key"


def default_dir() -> Path:
    """The secrets folder when SYRAX_SECRETS_DIR is not set."""
    if sys.platform == "win32":
        base = os.getenv("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / FOLDER
    return Path.home() / ".local" / "share" / FOLDER


def secrets_dir() -> Path:
    """The secrets folder, read from the environment on every call (absolute; not created here)."""
    raw = os.getenv(ENV, "").strip()
    return Path(os.path.abspath(os.path.expanduser(raw))) if raw else default_dir()


def secret_file(name: str) -> Path:
    return secrets_dir() / name


def backups_dir() -> Path:
    """Where the verified snapshots go (backup.snapshot): beside the keys they copy."""
    return secrets_dir() / BACKUPS


def brains_file() -> Path:
    return Path(os.getenv("SYRAX_BRAINS_FILE") or secret_file("brains.json"))


def token_file() -> Path:
    return Path(os.getenv("SYRAX_TOKEN_FILE") or secret_file("ws.token"))


def is_live_config(config_dir) -> bool:
    """A folder laid out like the live one (<...>/backend/config): its secrets are in the secrets folder. Any other
    folder (a test's, a snapshot's rehearsal) keeps them beside its journal, as before. The fallback core runs from
    another tree and is pointed at the live journal, which is a backend/config too."""
    p = Path(os.path.abspath(str(config_dir)))
    return p.name == "config" and p.parent.name == "backend"


def journal_key_file(journal_path) -> Path:
    """The HMAC key of the journal at ``journal_path``: in the secrets folder for the live journal, else beside it."""
    jp = Path(os.path.abspath(str(journal_path)))
    if jp.name == "journal.db" and is_live_config(jp.parent):
        return secret_file(JOURNAL_KEY)
    return Path(f"{journal_path}.key")


def secret_home(config_dir) -> Path:
    """Where the secret files that belong with ``config_dir`` live (backup.snapshot and restore)."""
    return secrets_dir() if is_live_config(config_dir) else Path(config_dir)


def make_private(d: Path) -> Path:
    """Create ``d`` (and its parents) and make it owner-only on POSIX. Returns it."""
    d = Path(d)
    d.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        try:
            os.chmod(d, 0o700)
        except OSError as e:
            log.warning(f"could not make {d.name} owner-only: {e}")
    return d


def ensure_parent(path: Path) -> None:
    """Create the folder a secret file is written into; the secrets folder itself is made owner-only."""
    parent = Path(path).parent
    if os.path.abspath(parent) == os.path.abspath(secrets_dir()):
        make_private(parent)
    else:
        parent.mkdir(parents=True, exist_ok=True)


def _fsync_dir(d: Path) -> None:
    if os.name != "posix":
        return
    try:
        fd = os.open(str(d), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _copy_file(src: Path, dst: Path) -> None:
    """Copy with the same permissions, fsync, then remove the source (a move across filesystems)."""
    tmp = dst.with_name(dst.name + ".migrating")
    shutil.copy2(src, tmp)
    with open(tmp, "rb+") as f:
        os.fsync(f.fileno())
    os.replace(tmp, dst)
    _fsync_dir(dst.parent)
    os.remove(src)


def _move(src: Path, dst: Path) -> None:
    try:
        os.replace(src, dst)  # one filesystem: atomic
    except OSError:
        if src.is_dir():
            shutil.copytree(src, dst, copy_function=shutil.copy2, symlinks=True)
            shutil.rmtree(src)
        else:
            _copy_file(src, dst)
    _fsync_dir(dst.parent)


def migrate(old_dir: Optional[Path] = None, dest: Optional[Path] = None) -> Dict[str, List[str]]:
    """Move the secret files (and the backups folder) from ``old_dir`` (backend/config) into ``dest`` (the secrets
    folder), once. Returns {"moved": [...], "kept_both": [...], "failed": [...]} with file names only. Idempotent: a
    second call finds nothing to move. A name present in both places is left alone and warned about."""
    out: Dict[str, List[str]] = {"moved": [], "kept_both": [], "failed": []}
    if old_dir is None and os.getenv(NO_MIGRATE) == "1":
        return out  # the test suite (conftest): never the real backend/config
    old_dir = Path(old_dir) if old_dir is not None else OLD_CONFIG
    dest = Path(dest) if dest is not None else secrets_dir()
    if os.path.abspath(old_dir) == os.path.abspath(dest):
        return out
    todo = [n for n in (*SECRET_NAMES, BACKUPS) if os.path.lexists(old_dir / n)]
    if not todo:
        if dest.is_dir():
            make_private(dest)  # every start: the folder stays owner-only
        return out
    make_private(dest)
    for name in todo:
        src, dst = old_dir / name, dest / name
        if src.is_symlink():  # never follow a link into the secrets folder or out of it
            out["failed"].append(name)
            log.warning(f"secrets: backend/config/{name} is a symbolic link; left in place, move it by hand")
            continue
        if os.path.lexists(dst):
            out["kept_both"].append(name)
            log.warning(f"secrets: {name} exists in both backend/config and the secrets folder; the secrets folder's copy "
                        f"is used, the old one is left in place (remove it by hand once checked)")
            continue
        try:
            _move(src, dst)
            if dst.is_file() and os.name == "posix":
                os.chmod(dst, stat.S_IMODE(os.stat(dst).st_mode) & 0o700 or 0o600)
            out["moved"].append(name)
        except OSError as e:
            out["failed"].append(name)
            log.warning(f"secrets: could not move {name}: {type(e).__name__}")
    if out["moved"]:
        log.warning(f"secrets: moved {', '.join(out['moved'])} from backend/config to {dest}")
    return out


def main() -> int:
    """python -m syrax.paths: run the migration and print what moved (names only)."""
    r = migrate()
    lines = [f"secrets folder: {secrets_dir()}"] + [f"{k}: {', '.join(v)}" for k, v in r.items() if v]
    sys.stdout.write("\n".join(lines) + "\n")
    return 1 if r["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
