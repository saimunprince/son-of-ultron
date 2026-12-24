# Installing and running SYRAX

How to install SYRAX on a computer, start it, check that it works, upgrade it and get it back after a failure.
Every command on this page was run on Linux on 2026-12-24 unless it says otherwise. Day-to-day operation is in
[OPERATIONS.md](OPERATIONS.md).

SYRAX is a program for one owner on their own computer. It is not a hosted service: it binds to the loopback
address and there is no multi-user setup.

## 1. What is supported

| System | State |
|---|---|
| Linux, GNOME on Wayland (Ubuntu) | The development system. Installed fresh and started on 2026-12-24. |
| Windows 11 | Tested by host checks up to 2026-12-09 (`docs/hostchecks/`). Not run in this mission. |
| macOS | Code exists. Never run on a Mac. |

## 2. What you need

- git
- Python 3.12, or `uv` (it fetches Python 3.12 itself)
- Node.js 22 or newer
- Chrome, Chromium or Edge, for the browser tool
- Optional: Ollama with `nomic-embed-text`, for recall by meaning and a local brain

## 3. Fresh install

```bash
git clone git@github.com:saimunprince/son-of-ultron.git
cd son-of-ultron
python3 syrax.py --setup
```

`--setup` creates `backend/.venv`, installs the Python requirements (from `backend/requirements.lock` where it
applies, see below), installs the UI's packages with `npm ci`, and copies the example configuration to
`backend/config/config.toml`. No key is
needed to start. It is safe to run again.

Start it:

```bash
python3 syrax.py                      # the core on :8765, the UI on :3000
python3 syrax.py --install-service    # or: start at every login (systemd user service)
```

The journal database is created on the first start.

**Pair your browser.** The core answers only to its token (`ws.token` in the secrets folder), so the browser
has to be given it once:

```bash
python3 syrax.py --open     # opens http://localhost:3000 with the token in the link, in your browser
```

The page keeps the token in that browser and removes it from the address bar; from then on the plain address
works there. A start that opens the UI by itself (a login start on Linux and macOS, or `SYRAX_OPEN_UI=1`) pairs
the browser the same way. A browser that was never paired shows a pairing screen with that command and a field
to paste the token, which `python3 syrax.py --token` prints. With no browser to open, `--open` prints the link.
The link is never written to `syrax.log`. Use `localhost`, not `127.0.0.1`: a browser keeps storage per address.

Then press BRAIN and paste the keys of the brains you use. Keys are stored only in the secrets folder (`~/.local/share/syrax-secrets`), never in the
repository.

**Verified on 2026-12-24** in a fresh clone of this branch: setup completed; 188 tests of a sample of seven test
files passed with the new environment; the UI built; the core started with an empty secrets folder and a new
journal; `/ready` answered 200; it stopped cleanly on SIGTERM; the new journal passed its integrity check.

**Reproducible on one platform, not everywhere.** `backend/requirements.lock` holds the exact versions the suite
last passed with. Its header carries a marker, `# syrax-lock: platform=linux machine=x86_64 python=3.12`, and the
launcher installs from the lock only when all three match the computer and the venv, and the lock pins every
package the requirements files declare. Anywhere else (Windows, macOS, another processor or Python, a lock with
no marker) it prints the reason and installs from the version ranges in `requirements-syrax.txt`, as it always
did; it does the same if a locked version can no longer be installed. The lock was taken from one working
environment: it pins versions, not file hashes, so it is not reproducible to the byte, and it says nothing for
other platforms. The UI's packages come from `frontend/package-lock.json` through `npm ci` on a fresh install.

A changed lock reinstalls at the next start. An install made before 2026-12-24 is not reinstalled by the upgrade
alone: it is the environment the lock was written from.

To write the lock again, from an environment in which the full suite has just passed:

```bash
python3 syrax.py --lock     # backend/requirements.lock from what backend/.venv holds; downloads nothing
```

It refuses when a package is not an exact version from the package index (an editable or local install).

**Verified on 2026-12-24:** the rule and `--lock` by tests of the decision (`test_audit_1224_launcher.py`), and the
lock itself by a dry run in an empty Python 3.12 venv on Linux x86_64
(`uv pip install --dry-run -r backend/requirements.lock`): all 145 pinned versions resolved together and nothing
else was asked for. A real install from the lock into an empty venv was not run.

## 4. Is it working?

```bash
curl http://127.0.0.1:8765/health   # liveness: the process answers
curl http://127.0.0.1:8765/ready    # readiness: 200 when ready, 503 with reasons when not
```

`/ready` checks, and reports each:

| Check | Meaning |
|---|---|
| `journal` | Open, owned by this process, and a write just succeeded. |
| `core` | The core exists. Its agent is built at the first task; "not built yet" is stated, not a failure. |
| `loop` | The event loop answered the stall watchdog recently. |
| `brains` | At least one brain is switched on, has its key and is not resting after a failure. |
| `estop` | The emergency stop's state. Reported only. |

Two answers: `ready` (journal, core and loop: SYRAX can serve its UI and record what happens) and `can_work`
(ready, and a brain can take a call now). A fresh install with no key is `ready`, so the UI opens and the keys can
be pasted.

**Known limit.** A local Ollama counts as a ready brain when it is switched on, whether or not Ollama is running.

Full check of an install:

```bash
cd backend
.venv/bin/python -m pytest syrax -q      # about 7 minutes
.venv/bin/python -m syrax.verify         # the whole release gate
```

## 5. Upgrading an existing install

```bash
python3 syrax.py --backup     # a verified snapshot first
git pull
python3 syrax.py --restart
```

- **The data is upgraded in place** at the next start. Upgrades only add: new tables, columns and indexes. No row
  is rewritten or removed.
- **Rehearsed on 2026-12-24** on a copy of the real journal (110 MB; 99,820 events, 4,294 tasks, 1,034 knowledge
  rows): opened by the new code in 0.12 s, the same row counts after, integrity check ok.
- **Going back.** An older SYRAX refuses to open a journal a newer one has written to, before changing anything.
  At present the schema version is unchanged (1), so today's code and yesterday's open the same file. To go back
  after a future schema change, restore the backup taken before the upgrade.
- **The browser must be paired once after the upgrade of 2026-12-24.** The core no longer trusts the UI's address
  alone, so an open UI tab shows the pairing screen. Run `python3 syrax.py --open` (or paste what
  `python3 syrax.py --token` prints). Scripts that sent only an `Origin` header must send the token too:
  `?token=` on `/ws` and `/live`, the `X-SYRAX-Token` header on HTTP.
- **If the new code cannot start**, the launcher falls back to the last commit that ran well (the known-good
  commit) by itself.

## 6. Backups and restore

- A verified snapshot of the journal, the keys and the configuration is taken once a day into the secrets
  folder's `backups`, and restored once aside to prove it comes back whole. Seven are kept. Since 2026-12-24 this
  runs whether or not autonomy is on.
- By hand: `python3 syrax.py --backup`.
- Restore, while SYRAX is stopped: `python3 syrax.py --restore <backup folder>`.

## 7. Stopping

```bash
python3 syrax.py --stop
```

A running task is ended first and recorded as stopped by the shutdown, not by the owner. Its half-made edits are
put back. The emergency stop (UI, phone page) halts everything at once and stays on across restarts.

## 8. After a crash

At the next start SYRAX reads its journal and reports each task that was running: which steps completed, and
whether it is safe to continue.

- A task whose last call only read something can be resumed.
- A task with a call in flight that may have changed something is UNCERTAIN: it resumes only when the owner
  confirms with a note.
- A send whose outcome is unknown is never repeated by itself.
- Since 2026-12-24: a task with a call that completed after its last saved point is UNCERTAIN too, and the
  resumed agent is told which calls already ran.

## 9. Not covered

- No container image: `backend/Dockerfile` is the old engine's and does not start SYRAX.
- Nothing restarts a core that is alive but hung; `/ready` and the UI show it.
- No remote access setup, no TLS: the core is for the loopback address.
