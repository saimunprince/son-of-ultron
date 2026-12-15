# SYRAX rise ledger

> Written by the daily publish before its own gate and commit: this publish's verification, commit and matrix appear in the next one (audit 2026-11-01, D1).

Generated 2026-12-15 10:29 by `python -m syrax.rise` at commit `767fa82` from the journal (57406 events, 2026-10-28 15:17 to 2026-12-15 10:29). Every number is a read-only query over the journal; nothing here is typed by hand. **Last** is the last 7 days, **previous** the 7 days before, **trend** compares the two in the metric's own better direction. A dash means there is no evidence, which is reported as such.

The milestones in [EXECUTION_PLAN.md](EXECUTION_PLAN.md) are judged by these numbers.

## Brain

| Metric | Last | Previous | All time | Better when | Trend |
|---|---|---|---|---|---|
| Quality suite pass rate | 91 % (run #57, 67 cases) | 98.5 % (run #47, 67 cases) | 91 % (run #57, 67 cases) | higher | worse |
| Machine-checked objectives done | 71.4 % (5/7) | 100 % (2/2) | 72 % (77/107) | higher | worse |
| Objectives done that needed a landed change | 2 | 1 | 11 | higher | better |
| Attempts per objective done | 2 (median of 5) | 2 (median of 2) | 1 (median of 77) | lower | same |
| Objectives that repeated a failed strategy | 0 % (0/6) | 100 % (1/1) | 39.6 % (19/48) | lower | better |
| Brain calls per verified objective (median) | 15 (median of 5) | 16 (median of 2) | 0 (median of 77) | lower | better |
| Minutes per verified objective (median) | 20.1 (median of 5) | 10.7 (median of 2) | 0.3 (median of 77) | lower | worse |
| Tool calls that failed | 1.1 % (7/639) | 0.3 % (3/911) | 1.7 % (96/5635) | lower | worse |
| Own tasks left unfinished | 7.7 % (2/26) | 11.8 % (2/17) | 12.4 % (31/249) | lower | better |
| Quality runs that regressed | 22.2 % (2/9) | 0 % (0/10) | 8.2 % (5/61) | lower | worse |

- **Quality suite pass rate**: Latest full quality run in the window (at least 10 cases and 90 % of the largest run so far; a rotation subset is not the suite): real tasks through the real brains, judged by checks on disk and in the journal.
- **Machine-checked objectives done**: Objectives closed in the window whose check is evidence (not task_success): DONE out of DONE + BLOCKED.
- **Objectives done that needed a landed change**: Objectives closed DONE in the window whose check passes only after a change landed and was measured (a release, a quality case or run, tool reliability, a repro hunt, a benchmark, a GREEN gate); research objectives are not counted.
- **Attempts per objective done**: Median attempts of the machine-checked objectives closed DONE in the window.
- **Objectives that repeated a failed strategy**: Objectives with two or more attempts, updated in the window, whose attempts_log holds two attempts that were not DONE and used the same strategy fingerprint (the distinct tool calls of the attempt, as autonomy records them), out of all objectives with two or more attempts.
- **Brain calls per verified objective (median)**: Median over the machine-checked objectives closed DONE in the window of the brain.answered events of all their tasks (every attempt, from attempts_log, evidence.task_id and last_task_id); objectives closed without a task are left out and counted in the detail.
- **Minutes per verified objective (median)**: Median over the same objectives of the wall time of all their tasks, each from its start to the event that ended it (completed, failed, cancelled or interrupted; its last update when none did).
- **Tool calls that failed**: tool.failed out of all finished tool calls in the window; calls a guard refused and calls refused for the caller's own mistake (journal.misuse) are left out. This PC's own rows only.
- **Own tasks left unfinished**: Autonomous tasks that ended PARTIAL (step limit, loop stop) or FAILED, out of all finished ones.
- **Quality runs that regressed**: Quality runs in the window (full suite or a subset re-run) whose status was REGRESSION: a pass rate below the run they were compared to, out of all quality runs.

## Evolution

| Metric | Last | Previous | All time | Better when | Trend |
|---|---|---|---|---|---|
| Commits SYRAX made to itself | 0 | 0 | 3 | higher | same |
| Commits that only regenerated docs | 10 | 13 | 28 | - | — |
| Releases that landed | 100 % (10/10) | 86.7 % (13/15) | 55.4 % (31/56) | higher | better |
| Own edits in the running tree | 0 | 0 | 4 | lower | same |
| Changes rolled back by the gate or the review | 0 | 1 | 21 | lower | better |
| Unreleased edits cleaned up after a task | 16 | 19 | 107 | lower | better |
| Changes a second brain rejected | 0 | 0 | 0 | - | — |
| Experiments run | 13 | 16 | 68 | higher | worse |
| Human interventions | 1 | 5 | 34 | lower | better |
| The human's requests that cost them nothing more | 93.3 % (14 of 15 requests; 1 not SUCCESS, 1 asked, 1 permission) | 88.9 % (48 of 54 requests; 4 not SUCCESS, 1 asked, 3 permission) | 95.5 % (509 of 533 requests; 12 not SUCCESS, 6 asked, 10 permission, 2 disputed, 3 undone) | higher | better |
| Commits a person made | 65.5 % (19/29) | 75 % (39/52) | — | - | — |

- **Commits SYRAX made to itself**: commit.created that changed a file outside docs/: code, tests or config that passed the gate and was committed by SYRAX's release, after a second brain's review (or, for a change the human asked for in the chat, the human's own approval of the shown diff). The daily regeneration of the docs is counted apart.
- **Commits that only regenerated docs**: commit.created whose files are all under docs/: the daily publish of the ledger, the devlog, the archive and the capability matrix through the same gate and review, with no code changed.
- **Releases that landed**: commit.created out of release attempts in the window: gate runs (verification.completed; every release that reaches the gate runs it once, the daily ledger publish included, which releases without a tool call) plus release calls refused before the gate (tool.failed).
- **Own edits in the running tree**: Editor edits by SYRAX's own tasks that landed in the running tree instead of the task's isolated worktree (M1; every edit before it counts).
- **Changes rolled back by the gate or the review**: rollback.created by a release: the gate was BLOCKED, a second brain rejected the change, or no second brain could review it (any reason but the end-of-task cleanup).
- **Unreleased edits cleaned up after a task**: rollback.created with reason "task ended without a committed release": a task left edits it never released (step limit, failure, cancel) and they were restored or kept as a diff; no verdict on the change.
- **Changes a second brain rejected**: review.completed with approve false.
- **Experiments run**: Rows in the experiments table: baseline against candidate, verdict computed from numbers.
- **Human interventions**: Times a person had to step in: ask events (SYRAX asked a question), permission.authorized with authorized_by human, objective.* events whose note a human wrote ("human: ...", a dismissal), and task.cancelled by a human (aborted, removed from the queue or dismissed).
- **The human's requests that cost them nothing more**: Conversation tasks that ended in the window SUCCESS, with no question asked, no permission prompted or refused, and not disputed or undone by the next request (an undo within 10 minutes), out of all that ended: what SYRAX costs the human, not only whether its tasks pass (direction 298).
- **Commits a person made**: Commits in the repository in the window by any author but SYRAX, out of all commits (git log): how much of the change still comes from people.

## Memory

| Metric | Last | Previous | All time | Better when | Trend |
|---|---|---|---|---|---|
| Conclusions stored | 22 | 8 | 297 | - | — |
| Conclusions read back | 35 | 15 | 155 | higher | better |
| Conclusions reinforced or contradicted | 0 | 6 | 18 | - | — |

- **Conclusions stored**: knowledge.stored events (verified conclusions with sources).
- **Conclusions read back**: Stored conclusions whose last use falls in the window: memory that was used, not only kept.
- **Conclusions reinforced or contradicted**: knowledge.reinforced and knowledge.contradiction: memory checked against new evidence.

## Evidence

| Metric | Last | Previous | All time | Better when | Trend |
|---|---|---|---|---|---|
| Final answers claiming work not done | 0 | 0 | 1 | lower | same |
| False claims sent back | 4 | 7 | 40 | - | — |
| Objectives closed on words | 0 % (0/5) | 0 % (0/2) | 0 % (0/77) | lower | same |
| Gate verdicts GREEN | 100 % (10/10) | 92.9 % (13/14) | 92.3 % (48/52) | higher | better |
| Guards that held | 10 | 16 | 94 | - | — |
| Interrupted tasks resumed or dismissed | 100 % (2/2) | — | 100 % (4/4) | higher | — |

- **Final answers claiming work not done**: Own tasks whose final answer claims a change (the agent's CLAIM and OWN_WORK_CLAIM patterns) while the task changed, committed and learned nothing.
- **False claims sent back**: claim.rejected: a final answer claimed work its task did not do and was sent back to be rewritten (journaled since M3).
- **Objectives closed on words**: Objectives closed DONE whose check was only task_success.
- **Gate verdicts GREEN**: Journaled verifications that were GREEN.
- **Guards that held**: Releases refused for touching a judge or an existing test, and calls refused by the permission gate.
- **Interrupted tasks resumed or dismissed**: Tasks marked task.interrupted in the window (a crash or restart cut them) that have since reached a terminal status: resumed and finished, failed, or dismissed by a human (task.cancelled), out of all tasks interrupted in the window.

## Demonstration

| Metric | Last | Previous | All time | Better when | Trend |
|---|---|---|---|---|---|
| Days since the capability matrix was generated | 1 | — | 1 | lower | — |

- **Days since the capability matrix was generated**: Age of docs/CAPABILITY_MATRIX.md at the end of the window, from its own header.
