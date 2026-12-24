# SYRAX production audit, 2026-12-24

The audit that opened the production mission of 2026-12-24. It lists what was found, how bad it is, how to see
it, and what became of it. What was built in answer is in [CHANGELOG.md](CHANGELOG.md); the verdict is in
[PRODUCTION_READINESS.md](PRODUCTION_READINESS.md).

## 1. How it was done

- **Baseline first.** The full release gate ran on `main` (`a52f8c8`) before any change:
  3,711 tests passed, 12 skipped, 1 failed; type check, lint, UI tests, UI build and the diff scan passed.
  The one failure was a real defect (B-2 below), not a flaky test.
- **Four read-only audits in parallel**, one per area: cognition and learning; memory and brain routing; tool
  execution, crash recovery and the database; API, UI, observability, installation and documents.
- **Every finding acted on was re-read in the code first.** A finding marked *confirmed* was reproduced by reading
  the code path or by a small in-memory run. A finding marked *reported* was not rechecked.
- **Not audited again:** the items the audit of 2026-12-15 already closed (see `PROGRESS.md`, 2026-12-15).
- **Limits of this audit:** nothing was run on Windows or macOS; the desktop, phone and camera tools were not
  exercised; `agent.py` and `brains.py` were read but not changed (they need the owner's approval).

Severity: **High** = wrong or unsafe behaviour a normal day can reach. **Medium** = wrong behaviour in a state that
does occur. **Low** = a wrong number, a stale statement, or a cost.

## 2. Findings

### A. Security

| # | Severity | Finding | How to see it | Status |
|---|---|---|---|---|
| A-1 | High | `data_query` could read the secrets folder (keys, tokens, journal backups) and any file in the owner's home, for every task kind. Its own check named only `backend/config`; the keys moved out of there on 2026-12-01. The permission gate saw no path at all. | `data_query(path="<secrets folder>/brains.json")` from an autonomous task | **Fixed.** The tool refuses the secrets folder by resolved path; the gate now sees the path, refuses the secrets folder for every kind, and keeps SYRAX's own work inside its roots. `test_audit_1224_data_query_reach.py` |
| A-2 | Medium | `/self?section=goals` answers without the token and returns objective text, lessons and the running task. | `curl http://127.0.0.1:8765/self?section=goals` | **Open, by an earlier decision.** Two existing tests require this section to be open. Changing it is the owner's call. |
| A-3 | Medium | A local process that sends the UI's `Origin` header is trusted and can read the token from `/token`. | `curl -H 'Origin: http://localhost:3000' :8765/token` | **Open, known since 2026-11-01** (SEC-F1). SYRAX's own code paths are closed at the kernel; another program of the same user is not. |
| A-4 | Low | `/upload` and `/stt` read the whole body before they check its size. | read `server.py` | Open. Reachable only from the allowed origin. |

### B. Reliability and recovery

| # | Severity | Finding | How to see it | Status |
|---|---|---|---|---|
| B-1 | High | A resume could repeat a call that had already run. The checkpoint is taken after a whole step; a call that finished (an edit, a click, code) while the process died later in the same step left the task RESUMABLE from a context that did not hold it. | two calls in one step, kill during the second, resume | **Fixed.** The recovery report lists such calls; the task needs the owner's confirmation and the resumed agent is told not to repeat them. `test_resume_completed_calls.py` |
| B-2 | Medium | The launcher's interpreter folder was put first on `PATH` only when it was absent; when it stood later, another `python` won. This was the baseline's one failing test. | start with the venv second on `PATH` | **Fixed.** `test_venv_path.py` |
| B-3 | High | A failed send counted as "did not happen" unless its text was on a short list. A closed SMTP connection, a broken pipe or a killed worker was treated as a certain failure, so a retry could send twice. A mail whose draft could not be cleared after sending could also be sent twice. | make `set_meta` fail after `send_smtp` | **Fixed.** The default is inverted: a failed send is uncertain unless its text proves nothing left. A draft is marked before sending. `test_audit_1224_sends.py` |
| B-4 | Medium | Backups and journal pruning ran only inside an idle autonomy cycle. With autonomy off, the emergency stop on, or an objective always open, they never ran. | switch autonomy off for a day | **Fixed.** A housekeeping loop of its own. `test_audit_1224_ops.py` |
| B-5 | Medium | A restart ended the owner's running task as "aborted by human" and the ledger counted a human stop. | restart during a task | **Fixed.** Its own reason and class (`shutdown`). |
| B-6 | Medium | When the list of changed files could not be read at task start, the baseline became empty and the clean-up after the task treated the owner's uncommitted edits as the task's. | make `changed_files` fail once | **Fixed.** An unknown baseline owns nothing. `test_baseline_unknown.py` |
| B-7 | Medium | `/health` answered "online" whatever the state; the launcher and the release check read it as "works". | a core with a read-only journal | **Fixed.** `/ready` checks the journal, the core, the event loop and the brains. |
| B-8 | Low | No detection of a core that is alive but hung: the launcher acts only when the process exits. | stop the process with SIGSTOP | **Partly fixed.** `/ready` and the UI's liveness timeout now see it; nothing restarts it. |
| B-9 | Low | A refused `tool.started` journal write still runs the tool. | reported | Open. |
| B-10 | Low | 139 broad exception handlers are silent. Most are cosmetic; ten matter (list in section 3). | `grep -c "except Exception"` | Three of the ten fixed (B-4, B-6, the housekeeping loop); the rest open. |

### C. Database

| # | Severity | Finding | How to see it | Status |
|---|---|---|---|---|
| C-1 | Medium | Two of the most used queries read the whole `events` table under the journal's one lock (`events_of_type`: about fifty call sites, one at every task start; `events_between`). | `EXPLAIN QUERY PLAN` says `SCAN events` | **Fixed.** Two indexes. On a copy of the real journal (99,820 events): 25 ms → under 1 ms each. |
| C-2 | Medium | The stored schema version was written and never read: an older SYRAX would open and write a newer file. | open a newer file with older code | **Fixed.** A newer file is refused before any write. |
| C-3 | Medium | The TODAY replay returned the oldest 2,000 events of the day, so a busy day ended in the morning. | 2,001 events in a day | **Fixed.** The newest are returned and the UI says the day was cut. |
| C-4 | Low | The journal file never shrinks (no `VACUUM`); events without a task are kept forever. | 110 MB after three months | Open. Size is not a problem yet. |
| C-5 | Low | No downgrade path: migrations only add. | read `journal.py` | Open, by design. A backup is the way back. |

### D. Cognition

| # | Severity | Finding | How to see it | Status |
|---|---|---|---|---|
| D-1 | High | No intent object. What a request asks was spread over six separate readings; nothing recorded what the owner said and what SYRAX assumed; ambiguity was never detected. "Delete the old files" went to the brain like any request. | read `agent.py`, `core.py` | **Built.** `understand.py`: one record per request, journaled. See [COGNITIVE_ENGINE.md](COGNITIVE_ENGINE.md). |
| D-2 | High | The "simple" budget (6 steps, 1,500 answer tokens, a lighter brain) caught requests that need tools or a long answer: "Who is the prime minister of Bangladesh now?", "amar laptop ta slow keno", "update the readme". | `complexity.assess(...)` | **Fixed.** `test_complexity.py` (table of 30 requests). |
| D-3 | High | Short follow-ups ("yes, go ahead", "fix it") went to the lighter brain, though they continue an earlier and possibly large request. | `quota_saver("conversation", "chat", ...)` | **Fixed.** |
| D-4 | Medium | The calibration score used an objective's first prediction, not its last, against its own description. | two predictions for one objective | **Fixed.** |
| D-5 | Medium | A plan whose last step has no check could never be fully proven; autonomy wrote "resume at step N" for a step that cannot be proven. | a plan ending in "report" | **Fixed.** |
| D-6 | Medium | Three measurements were written and never read: the budget of each task, the brain routing decision, the failure class. | `grep` for readers | **Fixed.** Five new ledger metrics read them. |
| D-7 | Medium | The certainty level (high / medium / low) is never scored against outcomes. | read `certainty.py` | Open. |
| D-8 | Medium | No comparison of alternative approaches before acting; no plan made per conversation request. | read `plan.py` | Open. Plans exist for SYRAX's own objectives only. |
| D-9 | Medium | SYRAX's own work runs outside a separate work tree unless the launcher started it. | start the backend directly | Open. The launcher always sets it. |

### E. Memory

| # | Severity | Finding | How to see it | Status |
|---|---|---|---|---|
| E-1 | High | An inference could be stored as the owner's own word at full confidence: the word "remember" anywhere in the message vouched for any text. | `remember("The human is diabetic", said="remember to buy sugar")` | **Fixed** for English. Banglish and Bengali phrases still vouch for any text (the stored sentence is English and cannot be compared). |
| E-2 | High | Old rules left the prompt: the newest 60 rows were taken before grouping by type. | one rule, then 60 facts | **Fixed.** Rules and preferences are always in the prompt. |
| E-3 | Medium | Recall ranked by a raw count of shared words; "the" and "owner" matched everything; hits by meaning came last. | `recall("where does the owner live")` | **Fixed.** Weighted words, fused with meaning. Measured: section 4. |
| E-4 | Medium | Fact vectors were recomputed after every restart. | restart, recall | **Fixed.** Kept in the journal database. |
| E-5 | Medium | Facts beyond the newest 300 left recall and the duplicate check. | store 301 facts | **Fixed.** |
| E-6 | Medium | Two statements about one single-valued thing both stayed active ("lives in Dhaka", "lives in Chittagong"). | say both | **Fixed** for a narrow list of single-valued forms. |
| E-7 | Medium | `know` returned rows a quality run had stored as fixtures; looking at the knowledge panel counted as use. | run a quality case, then `know` | **Fixed.** |
| E-8 | Medium | Facts extracted automatically were stored as if the owner had asked for them, at full confidence. | read `autofacts.py` | **Fixed.** Their own basis and a lower confidence. |
| E-9 | Medium | The owner's memory block reaches autonomous and quality-run prompts, and through them cloud brains. | inspect an autonomous task's prompt | Open. Needs a change in `agent.py`. |
| E-10 | Low | No project memory: knowledge has no project key. | read the schema | Open. |
| E-11 | — | Retrieval quality was not measured anywhere. | — | **Built.** `membench.py`. |

### F. Brain routing

| # | Severity | Finding | Status |
|---|---|---|---|
| F-1 | Medium | Whether routing helps was not measured. | **Built.** `routing.accuracy`, two ledger metrics. |
| F-2 | Medium | No capability profile per model (tools, coding, context window, cost); tool ability is implied by two lists. | Open. Needs `brains.py`. |
| F-3 | Medium | Latency and error rate are shown, never used for the order; health is lost at restart. | Open. Needs `brains.py`. |
| F-4 | Medium | No escalation to a stronger brain when certainty is low. | Open. Needs `brains.py`. |
| F-5 | Medium | Tokens and cost per task are not journaled. | Open. Needs `brains.py`. |
| F-6 | Medium | A retry after a server error does not keep the pool's chosen model. | Open. Needs `brains.py`. Reported, not rechecked. |

### G. API, UI, installation, documents

| # | Severity | Finding | Status |
|---|---|---|---|
| G-1 | Medium | The UI never noticed a half-open connection: it stayed "online" with a frozen core. | **Fixed.** A liveness timeout. |
| G-2 | Low | A render error outside the guarded parts blanked the page. | **Fixed.** Two error pages. |
| G-3 | Low | The reset notice said "Memory wiped." though only the conversation is cleared. | **Fixed.** |
| G-4 | Low | CI never ran the type check. | **Fixed.** |
| G-5 | Low | `setup.py` contradicted the requirement files; the lock file could go stale unseen. | **Fixed.** One source; a test checks the lock. |
| G-6 | Low | The lock file is not used by the launcher, so installs are not reproducible. | Open. Changing every install is the owner's call. |
| G-7 | Low | `backend/Dockerfile` cannot start SYRAX. | Marked as unsupported in its header. Not deleted. |
| G-8 | Low | Four stale statements in `ARCHITECTURE.md`, `README.md`, `STATUS.md`. | **Fixed.** |
| G-9 | Low | No document of the WebSocket protocol; the UI's type list is the only contract. | Open. |
| G-10 | Low | No rate limit on the API. | Open. One owner, loopback only. |

## 3. Silent handlers that still matter

Seven of the ten worst silent `except Exception` handlers are open. Each hides a real failure from the journal:

- `reminders.py`: the loop swallows every error of `fire_due`.
- `permissions.py` (front window unreadable): a message sent with Enter is not asked about.
- `permissions.py` (`outbound()` error): the carry-out question after untrusted content is skipped.
- `agent.py` (three places, owner-protected): the standing-rule check, the memory block and unreadable messages
  on resume are dropped without a word.
- `quality.py`: a lost archive score.

## 4. Measurements taken

| What | Before | After | How |
|---|---|---|---|
| Full gate, tests | 3,711 passed, 1 failed | see [PRODUCTION_READINESS.md](PRODUCTION_READINESS.md) | `awake_gate.py` on the work tree |
| `events_of_type` on the real journal | 25 ms | under 1 ms | copy of the backup of 2026-12-23, 99,820 events |
| `events_between` on the real journal | 25 ms | under 1 ms | same |
| Opening the real journal with the new schema | — | 0.12 s, no row lost, integrity ok | same |
| Memory retrieval, MRR | 0.561 | 0.723 words only; 0.845 with the local embedding model | `python -m syrax.membench --real`, 40 facts, 44 queries |
| Memory retrieval, hit@5 | 0.568 | 0.750 words only; 0.909 with the model | same |

The retrieval fixture is an invented person, not the owner's memory. It measures the ranking, not real use.

## 5. What this audit did not settle

- **Quality after the merge:** run #70 on the live instance, 95.7 % of 70 cases (#63: 88.6 %). The cases are in
  [PRODUCTION_READINESS.md](PRODUCTION_READINESS.md), section 17. One run; it shows nothing broke, not how much
  was gained.
- **The clarifying question was not tried live.** It is covered by tests only.
- **Windows and macOS were not touched.**
