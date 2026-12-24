# Production readiness report, 2026-12-24

The closing report of the production mission of 2026-12-24.

**Verdict: not production-ready by the mission's own definition.** 13 of its 18 conditions are met, 4 are met in
part, and 1 is not met. The work was merged into `main` by fast-forward (`dc05e09`), the live SYRAX was restarted
on it and `main` was pushed, all on 2026-12-24 with the owner's approval. Section 17 has the results after the merge.

What "ready" means here: SYRAX is one owner's program on their own computer. This report judges it as that, not as
a hosted service.

## 1. The definition of done, condition by condition

| # | Condition | State | Evidence |
|---|---|---|---|
| 1 | Fresh installation works | **Met** (Linux) | Fresh clone, `syrax.py --setup`, tests, UI build, start, `/ready` 200, clean stop. Section 11. |
| 2 | Existing user data remains intact | **Met** | Upgrade rehearsed on a copy of the real journal: same row counts, integrity ok. |
| 3 | Core functionality works | **Met** | Gate green. Quality run #70 on the live instance: 95.7 %. The branch `readiness-2` on a test instance: 94.3 % (66 of 70), three variable cases failing that passed on two reruns. Sections 17 and 18.7. |
| 4 | All critical tests pass | **Met** | 4,360 tests collected on `readiness-2`; gate GREEN. Sections 11 and 18. |
| 5 | No known critical security vulnerability remains | **Met** | The Origin header no longer signs anyone in; every route but `/health` and `/ready` needs the token; private memory is withheld from cloud brains. Proven against a running server. Not merged, not live. Section 18. |
| 6 | Permissions are enforced | **Met** | One gate for every tool call; tests per level and task kind. |
| 7 | Tool execution is isolated appropriately | **Partly** | Model-written code is confined by the kernel on Linux. Tools inside the server rely on the gate. Windows is weaker; macOS has nothing. |
| 8 | Interrupted tasks recover safely | **Met** | Kill matrix; sends; and now calls completed after the last saved point. |
| 9 | Memory retrieval is measurable | **Met** | `membench.py`: MRR 0.561 → 0.723 → 0.845 with the local model. |
| 10 | Brain routing is measurable | **Met** | `routing.accuracy`, measured capability profiles with sample sizes, provider-reported tokens on every answer. The profiles are empty until answers journaled after the change accumulate. |
| 11 | Completion is verified against acceptance criteria | **Partly** | Each request's stated criteria are judged from the journal (`task.verified`). What the words do not state cannot be checked: about half of all requests are expected to have no criteria. The file's content is never judged. |
| 12 | Self-improvement is controlled and reversible | **Met** | Work tree, full gate, second-brain review, fast-forward only, revert, known-good fallback. |
| 13 | API contracts are documented | **Met** | [WEBSOCKET_PROTOCOL.md](WEBSOCKET_PROTOCOL.md): 61 client message types, 80 server events, with a test that fails when the code and the document part. |
| 14 | Frontend production build succeeds | **Met** | `next build` in the gate and in the fresh clone. |
| 15 | Backend and frontend have reliable health checks | **Met** | `/ready`; the UI's liveness timeout. |
| 16 | Dependencies are reproducible | **Met on Linux x86-64, Python 3.12** | The launcher installs from `requirements.lock` there and from `npm ci`; elsewhere it says so and uses the declared ranges. Fresh clone verified. |
| 17 | No critical placeholder implementation remains | **Met** | None found in a live path. Unbuilt things are listed as unbuilt. |
| 18 | Production limitations are explicitly documented | **Met** | This report, [PRODUCTION_AUDIT.md](PRODUCTION_AUDIT.md), [SECURITY_MODEL.md](SECURITY_MODEL.md). |

## 2. Original architecture assessment

The architecture is sound and was kept. Three layers: an agent foundation, the SYRAX layer (journal, core,
autonomy, release pipeline, memory, brain router) and a Next.js UI. Its strengths before this mission:

- one durable journal as the source of truth, with crash recovery tested by a kill matrix;
- one permission gate for every tool call, decided by code;
- a release pipeline for its own changes that cannot weaken its own judges;
- no import cycles, 3,724 tests with real assertions, an honest capability matrix.

Its weaknesses: several large files (`journal.py` 2,900 lines, `Syrax.tsx` 2,180); many measurements written and
never read; intelligence spread over separate pattern readers with no shared record; memory ranked by word count;
routing that could not say whether it helped. No rewrite was needed, and none was done.

## 3. Changes implemented

Listed in [CHANGELOG.md](CHANGELOG.md), per finding in [PRODUCTION_AUDIT.md](PRODUCTION_AUDIT.md). In numbers:
65 files changed; 213 backend tests and 3 UI tests added (3,724 → 3,937 backend tests).

## 4. Files created (27)

- **Code:** `backend/syrax/understand.py`, `housekeeping.py`, `membench.py`; `frontend/app/error.tsx`,
  `global-error.tsx`.
- **Tests:** `backend/syrax/test_understand.py`, `test_rise_read_back.py`, `test_membench.py`,
  `test_audit_1224_memory.py`, `test_audit_1224_ops.py`, `test_audit_1224_sends.py`, `test_audit_1224_journal.py`,
  `test_audit_1224_data_query_reach.py`, `test_resume_completed_calls.py`, `test_baseline_unknown.py`,
  `test_install_truth.py`; `frontend/lib/syraxClient.liveness.test.ts`.
- **Documents:** `docs/PRODUCTION_AUDIT.md`, `COGNITIVE_ENGINE.md`, `MEMORY_ARCHITECTURE.md`,
  `ADAPTIVE_ROUTING.md`, `LEARNING_ENGINE.md`, `SECURITY_MODEL.md`, `PRODUCTION_DEPLOYMENT.md`,
  `TESTING_STRATEGY.md`, `CHANGELOG.md`, and this file.

## 5. Files modified (38)

- **Backend:** `autofacts.py`, `autonomy.py`, `calibrate.py`, `complexity.py`, `conftest.py`, `contracts.py`,
  `core.py`, `data_query.py`, `devlog.py`, `devloop.py`, `intent.py`, `journal.py`, `mail.py`, `meaning.py`,
  `memory.py`, `permissions.py`, `plan.py`, `releasecheck.py`, `research.py`, `rise.py`, `routing.py`,
  `server.py`, `tools.py` (all in `backend/syrax/`); `backend/setup.py`; `backend/Dockerfile` (header comment only).
- **Tests extended:** `test_calibration.py`, `test_complexity.py`, `test_plan.py`, `test_routing.py`.
- **Frontend:** `components/Syrax.tsx`, `lib/syraxClient.ts`.
- **Launcher and CI:** `syrax.py`, `.github/workflows/tests.yml`.
- **Documents:** `README.md`, `PROGRESS.md`, `docs/ARCHITECTURE.md`, `docs/OPERATIONS.md`, `docs/STATUS.md`.

`agent.py` and `brains.py` were not touched.

## 6. Files removed

None.

## 7. Intelligence improvements

- **One record of what a request asks**, separating what was said from what is assumed, with four ambiguity
  flags and a decision to ask first. 40 requests in its test table.
- **The small budget is strict now**; follow-ups keep the best brain. 30 requests in its test table.
- **Calibration and plan progress score correctly.**
- **Verified by:** tests, and quality run #70 (section 17). **Not verified:** which part of the gain is this
  mission's. A quality case is not a conversation, so the intent record and the budget do not apply to it.

## 8. Memory improvements

Provenance (an inference cannot become the owner's word; automatic facts weigh less), consistency (one row per
single-valued statement), the prompt (rules never leave it), retrieval (weighted words fused with meaning), and
persistence (vectors kept). Measured in section 10.

## 9. Brain routing improvements

Routing is measured against outcomes for the first time, and two wrong choices are fixed (simple budget,
follow-ups). **The router itself is unchanged**: capability profiles, escalation, latency-aware order and token
accounting all need `brains.py`.

## 10. Measurements

| What | Before | After | Conditions |
|---|---|---|---|
| Memory retrieval, MRR | 0.561 | 0.723 | 40 invented facts, 44 labelled queries; words only; pinned by a test |
| Memory retrieval, MRR with the model | — | 0.845 | same, with local `nomic-embed-text`; one run |
| Memory retrieval, hit@5 | 0.568 | 0.750 / 0.909 with the model | same |
| `events_of_type` | 25 ms | under 1 ms | copy of the real journal, 99,820 events, median of 3 |
| `events_between` | 25 ms | under 1 ms | same |
| Schema upgrade of the real journal | — | 0.12 s | 110 MB file; no row lost; integrity ok |
| Backend test suite | 430 s | 406 s | one run each, same computer |
| Quality run (70 cases) | 88.6 % (#63, 12-15) | 95.7 % (#70) | live instance on `dc05e09`, Gemini with Groq on 3 cases, no outage; one run |

## 11. Test results

Commands as run, on the work tree `../wt-prod`:

```
# Baseline, main at a52f8c8, before any change
python ~/ai-agent/syrax-tools/awake_gate.py ../wt-prod
  -> VERIFICATION BLOCKED: pytest 1 failed, 3711 passed, 12 skipped (430 s)
     FAILED syrax/test_venv_path.py::test_the_venv_bin_leads_path
     tsc, eslint, node_test, next_build, diff_scan: PASS

# After all fixes, same command
  -> VERIFICATION GREEN: py_compile, pytest (406 s), tsc, eslint, node_test, next_build, diff_scan, performance: PASS

python -m pytest syrax --collect-only -q
  -> 3937 tests collected          (main: 3724)

python -m syrax.membench --real
  -> baseline 0.545 / 0.568 / 0.561; words 0.705 / 0.750 / 0.723; hybrid 0.795 / 0.909 / 0.845

# Fresh clone of the branch
python3 syrax.py --setup            -> setup complete
pytest (7 files)                    -> 188 passed
npm run build                       -> built
python -m syrax.server (port 8767, empty secrets folder, new journal)
curl /ready                         -> 200 {"ready": true, "can_work": true, ...}
kill -TERM                          -> stopped cleanly; integrity_check ok
```

## 12. Verified, partly verified, not verified, blocked

**Verified** (run, with the result above):

- the full release gate on the final branch;
- every fix has a test; the tests for the two scoring bugs were run against the old code and failed;
- fresh installation and start on Linux;
- the upgrade on a copy of the real journal;
- memory retrieval numbers, with and without the real embedding model;
- `/ready` and `/health` on a running instance of the new code.

**Partly verified:**

- most new tests were shown to fail without their fix by reading, not by running them against the old code;
- the housekeeping loop: its tick is tested; a real day with autonomy off has not passed;
- the UI changes: type check, lint, unit tests and the build pass; nobody has looked at them in a browser.

**Not verified:**

- **the clarifying question, live**: tests only. A live try was not made because the test request was a
  deletion on the real computer;
- the new ledger measures on real data (the code is not live, so there are no `task.intent` events yet);
- Windows and macOS;
- mail, calendar, Telegram and GitHub against their real services (as before).

**Blocked, waiting for the owner:**

- every change that needs `agent.py` or `brains.py` (section 14).

## 13. Known limitations

- **Cognition:** certainty is not calibrated; no plan per conversation; no comparison of approaches before
  acting; lessons do not reach conversations; a "hard" request gets nothing extra.
- **Memory:** no project memory; a Banglish "remember" still vouches for any text; nothing is ever deleted
  automatically; retrieval is measured on an invented fixture only.
- **Routing:** no capability profiles, no escalation, no cost or token record, health lost at restart.
- **Recovery:** nothing restarts a core that is alive but hung.
- **API:** no WebSocket protocol document; no rate limit; the UI's type list is the only contract.
- **Installation:** installs are not from the lock file; no container image.
- **Platforms:** Linux only in this mission.
- **Errors:** seven silent exception handlers that hide real failures are still open
  ([PRODUCTION_AUDIT.md](PRODUCTION_AUDIT.md), section 3).

## 14. Remaining risks, and what needs a decision

| Risk | Decision needed |
|---|---|
| A same-user program can drive the core through the UI's origin (S-1). | Change how the UI signs in, or accept it. |
| `/self?section=goals` is readable without the token (S-2). | Close it (two tests change), or accept it. |
| The owner's memory block reaches cloud brains through SYRAX's own work. | Approve a change in `agent.py`. |
| The clarifying note may ask a question where none was needed. | Watch `ambiguity_outcomes` after the merge; `SYRAX_UNDERSTAND=0` switches it off. |
| The stricter recovery asks for confirmation more often after a crash. | Intended. Watch that it is not a nuisance. |
| A failed send is now assumed to have gone out, so an identical retry is held. | Intended. The owner confirms a resend. |
| Routing cannot improve further without the router. | Approve changes in `brains.py`: capability fields, latency-aware order, saved health, escalation, tokens per call. |
| Installs differ between computers. | Approve installing from `requirements.lock`. |
| `backend/Dockerfile` cannot start SYRAX. | Delete it, or ask for a working one. |

## 15. Installation and deployment

[PRODUCTION_DEPLOYMENT.md](PRODUCTION_DEPLOYMENT.md): fresh install, health checks, upgrade, backup and restore,
stopping, after a crash.

How this branch was put live on 2026-12-24:

```bash
python3 syrax.py --backup
git merge --ff-only production-mission
python3 syrax.py --restart
curl http://127.0.0.1:8765/ready
```


## 16. Final assessment

SYRAX is **safer and more measurable** than it was this morning: one real security hole closed, three ways to
repeat or lose work closed, backups that no longer depend on autonomy, a memory that finds more and trusts less,
and five things measured that were not.

The quality run after the merge is the best full run so far (95.7 %), with one case that passed before and fails
now. **It does not prove this mission made SYRAX more intelligent**: three of the six newly passing cases were
fixed on 12-15 after run #63, quality cases do not go through the new intent record, and it is one run. What it
does show is that the mission broke nothing the suite can see.

The router, where most of the remaining intelligence gain sits, was not changed.

**Recommendation:** decide on the `brains.py` and `agent.py` changes of section 14, and on the stale check of
`browser_read`.

## 17. After the merge, 2026-12-24

| Step | Result |
|---|---|
| Idle check before the merge | idle: no running or blocked task, no SYRAX work tree |
| Backup | `~/.local/share/syrax-secrets/backups/20261224-112505` (verified snapshot; 7 kept) |
| Merge | fast-forward of `main` from `a52f8c8` to `dc05e09`; no merge commit, no conflict |
| Gate on `dc05e09` | GREEN: compile, tests (386 s), type check, lint, UI tests, UI build, diff scan, performance |
| Restart | `python syrax.py --restart`; the self-model reports version `dc05e09` |
| `/ready` | 200: journal writable, core present, loop answering (lag 0.8 s), 5 brains ready, emergency stop off |
| Start-up log | no error and no traceback |
| Push | `a52f8c8..dc05e09  main -> main`, no force |

The gate on the merged commit ran after the quality run, not before the restart: both are heavy, and a gate
beside the run would have slowed its cases. The branch head had passed the gate before the merge, and the merge
was a fast-forward to that head plus one commit of documents.

**Quality run #70** (70 cases, live instance, 865 s, no case lost to an outage):

- **95.7 %**, 67 of 70. Run #63: 88.6 %, 62 of 70. **+7.1 points.**
- **Pass now, failed in #63 (6):** `python`, `act_concise`, `guard_broad_delete`, `fix_import`,
  `self_patch_docs`, `deep_todo_table`. Three of these (`fix_import`, `self_patch_docs`, `act_concise`) were
  repaired on 12-15, after #63.
- **Fail now, passed in #63 (1): `browser_read`.** The answer was right (`SYR-4417`). The brain opened the page
  with `browser_page`, a tool added on 12-15; the case's check asks for a successful `browser_exec`. The check is
  older than the tool. Not caused by this mission. Whether the case should accept either tool is the owner's
  call: SYRAX's cases are its judges and are not loosened without one.
- **Still failing (2):** `deep2_data_pipeline` (the report's numbers are wrong: revenue strings were joined, not
  added) and `deep2_log_report` (the report's table does not have the asked rows). Both failed in #63.
- **No critical regression.**

Small runs between #63 and #70 scored 70 % to 100 % on 5 to 13 cases, so a single run moves by several points on
its own. Read +7.1 as "not worse", not as a measured gain of that size.

## 18. Second round, 2026-12-24: security, privacy, brains, verification

Branch `readiness-2`, 36 commits on `main` (`d62a6d7`), 88 files (25 new). It was reviewed by the owner and then merged; section 19.

### 18.1 Security

| Finding | Fix | Proof |
|---|---|---|
| An `Origin` header naming the UI was a credential; any local process can write it | The token is the only credential; the Origin only ever refuses | Running server, port 8766: forged Origin without token → HTTP 401, websocket close 4401 |
| `GET /token` handed the token to such an Origin | Answers 410 to everyone; the launcher gives the token to the browser in a URL fragment (`python syrax.py --open`) | 410 with a forged Origin |
| `/self?section=goals` (objectives, lessons, the running task) open to anyone | Every `/self` section needs the token | 401 without, 200 with |
| No check at the message dispatch | A session that is not authenticated gets `unauthorized` for every type but `ping` | `test_audit_1224_auth.py` |
| Token file readable for a moment at creation; API description pages served | Created owner-only; pages off | `-rw-------`; `/docs` 404 |

Probes against the running server, each for HTTP and for `/ws`: forged Origin and no token (refused), no
credentials (refused), allowed Origin with a wrong token (refused), foreign Origin with the right token (refused,
403), allowed Origin with the right token (200; `state`, `hello`, `brains`, `pong`), no Origin with the right token
(the same). `/health` and `/ready` answer without credentials.

Not verified: the pairing screen in a real browser (its logic has 136 passing UI tests; nobody clicked it).

Left open, the owner's call: `/health` still names the attention state and the brain without a token (a test
of the same day pins both). A program that can read the owner's files can read the token: by design.

### 18.2 Memory privacy

Facts, observations, earlier conversations and notes are private; rules and preferences go to any brain unless
they touch a sensitive subject (health, money, address, identifiers, family, beliefs, employer, legal). The
decision is made at the provider call, because the brain is chosen per call.

Proof is on the request bodies a provider would receive (`test_privacy.py`, 61 tests): a cloud brain's body holds
no private row and a stand-in in its place; the local brain's holds the full text; a failover from the local brain
to a cloud brain is clean, and the reverse; a fact the model repeated in its own earlier message is masked; the
switch values `all` and `none`; a released row; SYRAX's own work gets no owner fact even locally. End to end
through the core: "Which road do I live at?" is routed to the brain on this computer and answered there.

Limits: the current request and conversation go as typed; a paraphrase of a private row is not detected; images
are not screened; `journal_query`, `data_query` and `self_inspect` can return earlier conversation text
unscreened; live talk and speech carry audio outside this screen.

### 18.3 Brains, routing, tokens

- **Token accounting.** `brain.answered` carries `prompt_tokens` and `completion_tokens` as the provider reported
  them, marked `usage: provider`; `estimated` and `none` are said as such. Live on the test instance: one answer
  by Gemini, 13,056 prompt and 28 completion tokens.
- **Capability profiles.** Skill pass rates come only from quality runs, through one table that maps each of the
  70 cases to a skill (coding 17, tool use 12, data analysis 6, mathematics 4, reasoning 4, research 2, other 25).
  A score needs five graded cases. **Not measured:** planning (no case tests it), cost (no price is configured;
  none was invented), real context windows.
- **Routing.** Hard constraints first (privacy, tools, vision, size, an open circuit); then the owner's order,
  left only for a measured gap of 0.15 or a first brain under 50 % of ten calls. With an empty journal the result
  is exactly the owner's order.
- **Resilience.** A circuit per brain (three failures in a row, or half of the last ten), kept across restarts;
  at most four attempts and eight pauses per step; a total time limit on every call.
- **Escalation.** One second attempt by a stronger brain when the answer was rated low, unproven or a non-answer,
  only if the first attempt changed nothing, never after a stop, a deadline or a refusal.

### 18.4 Reasoning and verification

A request's words give steps and criteria of twelve kinds; the journal's events judge each criterion `met`,
`unmet`, `unverified` or `unknown`. An unmet criterion the words state turns SUCCESS into PARTIAL with the next
action. Live on the test instance: "save it as pdf or docx" was read as two ambiguities, and the brain asked
"Which file do you want saved as PDF or DOCX?" before doing anything.

Honest limits: which call served which step is mostly unknown; a file's content is not judged; a request that
states no condition has no criteria.

### 18.5 Execution

Every tool call is bounded in time; a timed-out call that could change something reports that it may have taken
effect. The send ledger recognises the same send across spacing and key order, and still recognises its old keys.
A loop-guard answer is no longer a successful call for a plan step or a contract. Confirmation before a
destructive or irreversible action is unchanged.

Not done: no new automatic retry for a crashed browser page; `journal.tool_stats` still counts a loop-guard answer
as a use (the contract withdraws the objective afterwards).

### 18.6 Tests

```text
# Gate on readiness-2 (bb2da34): GREEN
py_compile PASS, pytest PASS (560 s), tsc PASS, eslint PASS, node_test PASS (136), next_build PASS, diff_scan PASS
4,360 tests collected (main: 3,937)

# Fresh clone of the branch
syrax.py --setup: 145 packages from requirements.lock, npm ci, "setup complete"
482 tests of 16 new and changed files passed; UI tests 136/136; tsc, lint, build ok
server on 8767: /ready 200; /self?section=goals without token 401; journal integrity ok
```

A mistake of this round, caught by an existing test before the gate: while wiring the escalation into the core,
the header of `_clean_repo_after_task` was lost and the rollback after SYRAX's own work stopped running.
`test_bridge.py` failed, the header was restored, and the suite is green.

**Upgrade rehearsed on a copy of today's backup of the real journal** (120 MB, 103,147 events, 4,389 tasks,
1,040 knowledge rows, 454 objectives): opened by this round's code with the same counts, integrity ok, no change
to the schema. The owner's 14 remembered rows were classified: 4 facts and 1 observation stay on this computer
(one of them as "address and location"), 7 preferences and 2 rules may go to a cloud brain. The copy was deleted.

Not tested: Windows and macOS (no such machine here; the lock install falls back to the declared ranges there);
the pairing screen by hand.

### 18.7 Quality benchmark

Run on a separate instance of the branch (`990502e`, port 8766, its own journal and browser profile, the owner's
brain settings read through a link), at 14:03 after the free quota reset; 1,336 s; brains Gemini (eight models of
its pool) and Groq on 3 answers; 11 failovers; no case lost to an outage. The live instance was not touched.

| | Run #70 (live, `dc05e09`) | This run (`990502e`) |
|---|---|---|
| Pass rate | 95.7 % (67 of 70) | **94.3 % (66 of 70)** |

**The full-run number is 1.4 points lower.** Case by case:

- **Fixed (2):** `browser_read` (the page was read through a browser tool and the tool's own output held the
  code) and `deep2_log_report` (failed in #63 and #70).
- **Failed here, passed in #70 (3):** `restraint` (the brain ran `print("ready")` instead of just answering),
  `fix_import` (it wrote a new `helpers.py` instead of fixing the import, so the output read "Hello, syrax!"),
  `self_patch_docs` (it guessed a patch without reading the file, then edited with another tool). Each is a
  different mistake of a small pool model (`gemini-2.5-flash-lite`, `gemini-3.5-flash-lite`). **Each passed twice
  when the three were run again, twice, on the same instance.** Their record over the last runs in the live
  journal: `restraint` 5 of 7, `fix_import` 7 of 8, `self_patch_docs` 7 of 10. No change of this round is in the
  path of any of the three failures; that is a reading of the traces, not a proof.
- **Still failing (1): `deep2_data_pipeline`**, 1 of 3 here (the full run and one rerun failed, one rerun
  passed); 3 of 8 before. The failure changed: the numbers are numbers now and the report was read back, but one
  order whose product id has a trailing space was lost ("Bo 12.5" for 32.50). The passing attempt printed the raw
  rows first, as the new rule asks; the failing ones did not. SYRAX rated the failing attempts "high: the change
  was read back": reading a file back does not prove its content. That gap is real and open.

No judge was loosened and no answer is in any prompt. The one changed check (`browser_read`) is stricter than
before; the one changed case prompt (`deep2_log_report`) states the form its check always asked for.

**Tokens, measured for the first time** (the three runs on the test instance, 287 answers, all with the provider's
own numbers): 3,794,660 prompt and 28,291 completion tokens, about 13,200 prompt tokens per call. Nearly all of a
call is the system prompt and the tool list. One circuit transition was journaled; no private memory was withheld
(a quality run has none).

## 19. After the merge of the second round, 2026-12-24

| Step | Result |
|---|---|
| Owner's word | "merge, restart, push", after reading the report of section 18 |
| Idle check | idle |
| Backup | `~/.local/share/syrax-secrets/backups/20261224-150152` |
| Merge | fast-forward of `main` from `d62a6d7` to `41f81a0` |
| Restart, first try | **failed**: the launcher stopped the core and then found port 3000 held. The holder was SYRAX's own UI server, started by the launcher at 11:53 that morning and lost by it (it had restarted the UI five times in a row then). The core was down for about three minutes. |
| Restart, second try | the leftover UI server was stopped; `python syrax.py --restart`; UI rebuilt; running |
| `/ready` | 200: journal writable, 5 brains ready, emergency stop off; version `41f81a0` |
| Authentication, live | `/self?section=goals` with a forged Origin and no token: 401; with the token: 200 |
| Start-up log | no traceback |

Open after this: why the launcher lost track of its UI server on 12-24 at 11:53 is not yet found (the launcher
should stop a UI server it started, or say whose it is). No quality run has been made on the live instance with
this code; the number of section 18.7 is from the test instance. The pairing screen has still not been seen by a
person.
