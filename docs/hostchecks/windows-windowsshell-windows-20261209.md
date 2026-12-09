# Host check: Windows 11 (build 10.0.26300)

- When: 2026-12-09 10:19
- System: Windows 11 (build 10.0.26300), kernel 11, AMD64
- Desktop: Windows shell on windows
- Helper programs found: python3
- Python: 3.12.10
- Result: ALL AS PREDICTED

| Action | Predicted | Result | Detail |
|---|---|---|---|
| system_info | yes | OK |  |
| list_apps | yes | OK |  |
| volume | yes | OK |  |
| media | yes | OK |  |
| notify | yes | OK |  |
| dark_mode | yes | OK |  |
| window | yes | OK |  |
| find_text | yes | OK |  |
| phone | no: adb is not installed | NO (as predicted) | adb is not installed on this computer (Ubuntu: sudo apt install adb). |
| screenshot | yes | OK |  |
| clipboard | yes | OK |  |
| open | yes | NOT TRIED | not tried: opens a window |
| launch_app | yes | NOT TRIED | not tried: starts an app |
| type_text | yes | NOT TRIED | not tried: types into the window in front |
| click | yes | NOT TRIED | not tried: clicks the mouse |
| click_text | yes | NOT TRIED | not tried: clicks the mouse |
| lock_screen | yes | NOT TRIED | not tried: locks the screen |
| display_off | yes | NOT TRIED | not tried: turns the display off |
| trash | yes | NOT TRIED | not tried: moves a file to the trash |
| view_video | no: ffmpeg is not installed | NOT TRIED | not tried: needs a video file |
| hotkey | yes | NOT TRIED | not tried (add: --hostcheck hands) |
| camera | yes | NOT TRIED | not tried (add: --hostcheck camera) |

A MISMATCH means hostprofile.py predicted one thing and the action did the other.

## Release gate

- Result: BLOCKED on b96b5b4

| Gate | Result | Seconds |
|---|---|---|
| py_compile | PASS | 2 |
| pytest | FAIL | 1252 |
| tsc | PASS | 15 |
| eslint | PASS | 21 |
| node_test | PASS | 1 |
| next_build | PASS | 35 |
| diff_scan | FAIL | 0 |
| performance (optional) | PASS | 4 |

Failing tests:

- `FAILED syrax/test_secrets_folder.py::test_default_folder_per_system_and_the_override`
- `FAILED syrax/test_secrets_folder.py::test_grants_walk_only_the_ancestors_of_the_folder`
- `FAILED syrax/test_secrets_folder.py::test_no_confinement_grants_reading_the_folder`
- `FAILED syrax/test_watch.py::test_on_and_off_are_journaled_with_by_and_reason_and_frames_go_nowhere`

## Causes

- `diff_scan` FAIL: all 593 findings are under `hud/node_modules/`, the untracked Electron install left behind when the HUD was removed. With that folder in the checkout the gate cannot be GREEN on this PC. No finding is outside `hud/`. The owner is to delete the folder (not deleted here, as the plan says). Suggested fix in code: have `diff_scan` ignore untracked, git-ignored `node_modules` folders of removed apps, or have the launcher tell the owner the stale `hud/` folder blocks the gate.
- `test_secrets_folder.py::test_default_folder_per_system_and_the_override`: the test sets `HOME`, but on Windows `Path.home()` reads `USERPROFILE`, so `secrets_dir()` returns the real `C:\Users\<user>\.local\share\syrax-secrets` for the forced "linux" case. Fix (test): also set `USERPROFILE` to the same folder, or stub `Path.home`.
- `test_secrets_folder.py::test_grants_walk_only_the_ancestors_of_the_folder`: on Windows `tools._grant` grants `home\.local` whole instead of walking into it, so the sealed `.local\share\syrax-secrets` would be readable through that grant. The ancestor check does not see `.local` as an ancestor of the sealed folder on Windows, probably a POSIX separator or a case-sensitive comparison in `_grant`. Fix (code, tools.py `_grant`): compare `os.path.normcase(os.path.normpath(...))` paths with `os.sep`.
- `test_secrets_folder.py::test_no_confinement_grants_reading_the_folder`: `tools.gate_read_roots()` on Windows returns `\Users` and `\Documents and Settings`, POSIX-style roots without a drive. They resolve to `C:\Users`, which contains `%LOCALAPPDATA%\syrax-secrets`, so the gate's read roots include the secrets folder. Fix (code, tools.py): build Windows read roots with the drive, and carve the sealed folder out (`_carve`) on Windows too.
- `test_watch.py::test_on_and_off_are_journaled_with_by_and_reason_and_frames_go_nowhere`: the test expects `cv2.opened_with == (0, 0)` ("V4L2 default backend off Windows") while running on Windows, where the code rightly opens with `(0, 700)` (CAP_DSHOW). Fix (test): expect 700 when `sys.platform == "win32"`, or patch the platform the code reads.

## This round

- Gate on b96b5b4: BLOCKED, with 4 pytest failures plus `diff_scan` (the leftover `hud` folder). `test_background_lane.py` passes now, so the junction fallback works and the lane sees through junctions.
- `test_vendored_packages.py`, `test_release_check.py`, `test_patch_new_file_plus.py`, `test_workspace_basenames.py`, `test_rename_check.py` and `test_screen_tree.py` were run in the gate and pass.
- `verify.installed_packages()` returns `{'...\backend\.venv\Lib\site-packages': 404, '...\frontend\node_modules': 149}`, so the Windows venv is found.
- Secrets move. First start: yes, the launcher printed `secrets: brains.json, ws.token, journal.db.key, backups moved to %LOCALAPPDATA%\syrax-secrets` (`phone.token` and `portal.token` did not exist here). Second start: no secrets line. `backend\config` no longer holds those files: yes. Brains: yes, after the move groq and gemini answered (a short chat got "Hello."). No key or token file was opened.
- `test_secrets_folder.py`: 3 failures, listed above.
- `test_winconfine.py`: 8 passed, none skipped.
- Skill check: asked for "a skill that counts the words in a text". It ended VERIFIED as `word_counter` v1 (1 test passed, review approved). The first `skill_create` attempt was refused for unannotated pydantic fields, and the brain fixed it.
- Login start: not checked, because there was no reboot in this round. The launcher reports a Startup folder entry (`SYRAX.vbs`), and after a start `python syrax.py --status` shows `running`.
- HUD: the `hud` folder is still there (yes). `syrax.ps1` opened only the browser UI (yes; the electron.exe processes running belong to another project). The gate has no `hud_test` step (yes).
- Host check: ALL AS PREDICTED.
