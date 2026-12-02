# Test plan for a second computer

For a coding agent (Claude Code or another) on a computer other than the main Linux PC, mostly the owner's
Windows 11 PC. When the owner says "test SYRAX", "test koro" or similar, follow these steps. The owner does not
need to say more.

## Steps

1. **Update.** Stop SYRAX if it runs (`python syrax.py --stop`), then `git pull --ff-only`. If the pull fails
   because of local changes, report it and stop: never reset or discard the owner's changes.
2. **Run.** `python syrax.py --testhere` (`py` instead of `python` if needed). It installs what is missing, runs
   the host check (safe desktop actions) and the full release gate, and writes one report to
   `docs/hostchecks/<os>-<desktop>-<display>-<date>.md`. It takes 10 to 20 minutes.
   - Keep the screen unlocked: a locked screen gives a black screenshot.
   - Add `hands` (`python syrax.py --testhere hands`) only when the owner is at the computer: it presses Shift once.
3. **Explain.** For every failing test and every MISMATCH row, find the cause in the code and add it to the report
   under `## Causes`, one item each: the test, what happens, and the fix you suggest (file and change). Do not
   edit SYRAX's code here: the fixes are made on the main PC, so the two computers never fight over the same files.
4. **The round's own checks.** Do what "This round" below asks and add the results under `## This round`.
5. **Send it back.** Commit only `docs/hostchecks/`, with a message like `hostcheck: <system> on <commit>`, then
   `git push`. If the push is refused, `git pull --rebase` once and push again.
6. **Tell the owner** in two or three lines: GREEN or BLOCKED, how many failures, and that the report is pushed.

## Rules

- Never commit secrets: `backend/config/` stays out of git, and so does any key or token you see.
- Never run the quality suite or anything that sends many brain requests: the free brain quota is shared with the
  main PC.
- Never start SYRAX as a service or change the owner's environment variables; only report what is set.

## This round

Updated on the main PC with every push that needs a check here. Last update: 2026-12-02, the desktop HUD removed.

- The gate on e0fe925 failed only `test_background_lane.py::test_background_writes_stay_in_their_own_folder`: its
  setup made a symlink, which Windows refuses without admin rights or Developer Mode. The test now falls back to a
  directory junction. Confirm the gate is GREEN; if the test fails at `"out/x.md"`, the background lane does not see
  through junctions on Windows: report that, it is a real finding.
- New since 11-26, check they pass here: `test_vendored_packages.py` (S10: installs and vendored packages refused;
  the Landlock part skips on Windows), `test_release_check.py` (F12: the runtime check after an own release),
  `test_patch_new_file_plus.py`, `test_workspace_basenames.py`, `test_rename_check.py`, `test_screen_tree.py`.
- Run `python -c "from syrax import verify; print({k: len(v) for k, v in verify.installed_packages().items()})"` from
  `backend` with the venv python and report it: the S10 package baseline must find the Windows venv's site-packages.
- The keys moved out of the repository. After `git pull`, the first start (`.\syrax.ps1`) moves `brains.json`,
  `ws.token`, `phone.token`, `portal.token`, `journal.db.key` and `backups\` from `backend\config` into
  `%LOCALAPPDATA%\syrax-secrets`. Confirm three things: the launcher prints `secrets: ... moved to ...` once (and not on
  the second start), SYRAX still has its brains (the BRAIN panel shows the same providers as keyed, a short chat gets
  an answer), and `backend\config` no longer holds those files. Report only file names and yes/no: never open, print
  or copy the contents of any key or token file. New tests to check: `test_secrets_folder.py` (the Landlock parts skip
  on Windows).
- S11: a skill's tests now run at Low integrity on Windows (`backend/syrax/_winconfine.py`). Run
  `python -m pytest -q syrax/test_winconfine.py` from `backend` with the venv python: on Windows nothing may skip, and
  `test_low_integrity_writes_only_the_labelled_folder` must print nothing but a pass. If it fails, report its output
  (it holds only `ok` / `denied` words and a Windows error, no secrets). Then ask SYRAX for one small new skill (for
  example "make a skill that counts words in a text") and report whether it ends VERIFIED.
- Login start: after the next reboot, SYRAX must start in the background with no window of its own (no
  browser tab). Report yes/no; `python syrax.py --status` should still show it running.
- The desktop HUD (the Electron app that opened like a desktop app) is removed: the browser UI
  (http://localhost:3000) is SYRAX's only face. After `git pull`, an old `hud` folder may stay behind in the
  checkout because its `node_modules` is untracked; the owner can delete that folder by hand. Do not delete it
  yourself. Report yes/no: the folder is still there, `python syrax.py` opens only the browser UI, and the gate
  no longer has a `hud_test` step.
