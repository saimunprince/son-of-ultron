# Host check: Windows 11 (build 10.0.26300)

- When: 2026-12-01 11:13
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

- Result: BLOCKED on e0fe925

| Gate | Result | Seconds |
|---|---|---|
| py_compile | PASS | 1 |
| pytest | FAIL | 1104 |
| tsc | PASS | 27 |
| eslint | PASS | 23 |
| node_test | PASS | 1 |
| hud_test | PASS | 1 |
| next_build | PASS | 31 |
| diff_scan | PASS | 0 |
| performance (optional) | PASS | 4 |

Failing tests:

- `FAILED syrax/test_background_lane.py::test_background_writes_stay_in_their_own_folder`

## Causes

- `test_background_lane.py::test_background_writes_stay_in_their_own_folder`: the test fails at its own setup at line 114, `os.symlink(tmp_path, folder / "out")`, with `OSError: [WinError 1314] A required privilege is not held by the client`. On Windows a symlink needs admin rights or Developer Mode, and neither is on here. The permission code is never reached. Suggested fix (test only): create the link in a `try`. On `OSError` under Windows, either fall back to a directory junction (`_winapi.CreateJunction(str(tmp_path), str(folder / "out"))`) or skip only the `"out/x.md"` case. The other refusals should still be checked.

## This round

- "This round" in TEST_PLAN.md was not updated after 2026-11-25, so this run is the full gate on the 27 commits that came after 35e0705.
- Gate on e0fe925: BLOCKED by the one test above. Every other pytest test passed, and so did all the other gates.
- `sysinfo.gpu()` returns `{'name': 'AMD Radeon(TM) Graphics', 'memory_total_mb': 512, 'memory_used_mb': None, 'utilization_pct': None}`.
- Host check: ALL AS PREDICTED.
- Note: this PC's SYRAX committed `docs/CAPABILITY_MATRIX.md` locally on 2026-11-28 (74101e6, autonomy on). It conflicted on pull with the main PC's version. 74101e6 is kept on a local branch, and main was set to origin/main. Setting `SYRAX_AUTONOMY=0` on this PC would prevent this; it is the owner's setting and was not changed.
