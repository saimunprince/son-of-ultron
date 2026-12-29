# SYRAX rise ledger

> Written by the daily publish before its own gate and commit: this publish's verification, commit and matrix appear in the next one (audit 2026-11-01, D1).

Generated 2026-12-29 11:04 by `python -m syrax.rise` at commit `b4d5c46` from the journal (67083 events, 2026-10-28 15:17 to 2026-12-29 11:04). Every number is a read-only query over the journal; nothing here is typed by hand. **Last** is the last 7 days, **previous** the 7 days before, **trend** compares the two in the metric's own better direction. A dash means there is no evidence, which is reported as such.

The milestones in [EXECUTION_PLAN.md](EXECUTION_PLAN.md) are judged by these numbers.

## Brain

| Metric | Last | Previous | All time | Better when | Trend |
|---|---|---|---|---|---|
| Quality suite pass rate | 95.7 % (run #70, 70 cases) | 88.6 % (run #63, 70 cases) | 95.7 % (run #70, 70 cases) | higher | better |
| Machine-checked objectives done | 36.4 % (4/11) | 50 % (3/6) | 68.5 % (85/124) | higher | worse |
| Objectives done that needed a landed change | 0 | 0 | 12 | higher | same |
| Attempts per objective done | 1 (median of 4) | 1 (median of 3) | 1 (median of 85) | lower | same |
| Objectives that repeated a failed strategy | 12.5 % (1/8) | 0 % (0/3) | 33.9 % (20/59) | lower | worse |
| Brain calls per verified objective (median) | 6 (median of 4) | 8 (median of 3) | 0 (median of 85) | lower | better |
| Minutes per verified objective (median) | 0.6 (median of 4) | 0.8 (median of 3) | 0.3 (median of 85) | lower | better |
| Tool calls that failed | 3.5 % (18/514) | 2 % (10/500) | 1.9 % (125/6699) | lower | worse |
| Failures by origin | 57 (tasks cancelled: other 1, quality_timeout 1; tool calls: crash 16, refused 14, not_found 9, other 7, misuse 6, mismatch 3) | 71 (tasks failed: brain 1; tasks cancelled: human 4, other 4, quality_timeout 4; tool calls: not_found 17, refused 12, misuse 10, other 8, mismatch 6, crash 5) | 709 (tasks failed: unclassified 21, brain 4; tasks cancelled: quality_timeout 29, other 20, human 15, unclassified 4, deadline 1; tool calls: other 126, refused 126, crash 100, not_found 95, misuse 89, mismatch 78, timeout 1) | - | — |
| Simple-budgeted requests that did not fit the budget | 0 % (0/4) | 0 % (0/10) | 0 % (0/14) | lower | same |
| Routed tasks the routed brain answered | 28.6 % (8/28: quota saver 8/28) | 28.6 % (10/35: quota saver 10/35) | 28.9 % (33/114: quota saver 33/114) | higher | same |
| Routed tasks that ended SUCCESS | 96.4 % (27/28 routed; in the human's order 100 % (137/137); proven 3/24 of the routed tasks that were judged) | 100 % (35/35 routed; in the human's order 99.4 % (171/172); proven 3/13 of the routed tasks that were judged) | 96.9 % (246/254 routed; in the human's order 99.7 % (397/398); proven 6/37 of the routed tasks that were judged) | - | — |
| Requests read as ambiguous | 0 % (0/11) | — | 0 % (0/11) | - | — |
| Ambiguous requests that ended badly | — | — | — | - | — |
| Tokens per task (median, provider-reported) | 46173.5 (median of 54 tasks, p90 276504; 257 answers with the provider's numbers, 444 without (in no sum)) | — | 46173.5 (median of 54 tasks, p90 276504; 257 answers with the provider's numbers, 3402 without (in no sum)) | - | — |
| Second attempts rated above the first | — | — | — | higher | — |
| Finished requests whose stated criteria were all met | 0 % (0/11 judged; no criteria 7, partly 4; 1 without a verdict) | — | 0 % (0/11 judged; no criteria 7, partly 4; 578 without a verdict) | higher | — |
| Own tasks left unfinished | 4.2 % (1/24) | 0 % (0/17) | 11 % (32/292) | lower | worse |
| Quality runs that regressed | 0 % (0/5) | 0 % (0/5) | 6.9 % (5/72) | lower | same |

- **Quality suite pass rate**: Latest full quality run in the window (at least 10 cases and 90 % of the largest run so far; a rotation subset is not the suite): real tasks through the real brains, judged by checks on disk and in the journal.
- **Machine-checked objectives done**: Objectives closed in the window whose check is evidence (not task_success): DONE out of DONE + BLOCKED.
- **Objectives done that needed a landed change**: Objectives closed DONE in the window whose check passes only after a change landed and was measured (a release, a quality case or run, tool reliability, a repro hunt, a benchmark, a GREEN gate); research objectives are not counted.
- **Attempts per objective done**: Median attempts of the machine-checked objectives closed DONE in the window.
- **Objectives that repeated a failed strategy**: Objectives with two or more attempts, updated in the window, whose attempts_log holds two attempts that were not DONE and used the same strategy fingerprint (the distinct tool calls of the attempt, as autonomy records them), out of all objectives with two or more attempts.
- **Brain calls per verified objective (median)**: Median over the machine-checked objectives closed DONE in the window of the brain.answered events of all their tasks (every attempt, from attempts_log, evidence.task_id and last_task_id); objectives closed without a task are left out and counted in the detail.
- **Minutes per verified objective (median)**: Median over the same objectives of the wall time of all their tasks, each from its start to the event that ended it (completed, failed, cancelled or interrupted; its last update when none did).
- **Tool calls that failed**: tool.failed out of all finished tool calls in the window; calls a guard refused and calls refused for the caller's own mistake (journal.misuse) are left out. This PC's own rows only.
- **Failures by origin**: task.failed, task.cancelled and tool.failed events in the window, counted by the cause class each carries (a task: journal, brain, timeout, tool, other; a cancel: deadline, human, quality_timeout, preempted, environment, other; a tool call: refused, timeout, mismatch, misuse, not_found, external, crash, other). An event older than its class field counts as unclassified.
- **Simple-budgeted requests that did not fit the budget**: Tasks given the small budget (task.budget with level simple: 6 steps, a 1,500-token answer, a lighter brain first) in the window that ended PARTIAL (step limit or loop stop) or FAILED, out of those that ended SUCCESS, PARTIAL or FAILED.
- **Routed tasks the routed brain answered**: Tasks with a brain.routed event in the window (at most the 500 newest) whose routed brain gave most of the task's answers, out of the routed tasks any brain answered; the rest failed over. Per rule in the detail: the measured choice, the quota saver, the owner's brain for SYRAX's own code.
- **Routed tasks that ended SUCCESS**: Tasks with a brain.routed event in the window that ended SUCCESS, out of those that ended SUCCESS, PARTIAL or FAILED; the detail gives the same share for the tasks created in the window with no routing (the human's own brain order) and, where own work was judged (task.judged), how many routed tasks were proven. The two groups are different work (small talk and own work are routed, real requests mostly are not), so this is context, not a verdict.
- **Requests read as ambiguous**: task.intent records in the window that hold at least one ambiguity flag (a word that points at nothing, an action with no object, two alternatives with no choice, a destructive verb with a vague target), out of all task.intent records.
- **Ambiguous requests that ended badly**: Requests with an ambiguity flag that ended PARTIAL or FAILED or were disputed by the human's next request, out of the flagged requests that ended SUCCESS, PARTIAL or FAILED; the detail gives the same share for the requests without a flag, so the flags can be judged against outcomes.
- **Tokens per task (median, provider-reported)**: Median over the tasks answered in the window of the task's prompt + completion tokens, summed from the brain.answered events whose numbers the provider reported (usage "provider"); the detail gives the p90, how many tasks and answers that is, and how many answers carried no provider numbers (they are in no sum, and nothing is estimated in their place).
- **Second attempts rated above the first**: task.escalated events in the window (a low-certainty, unproven or non-answer reply asked again of a stronger brain) whose second task completed with a higher certainty than the first, out of those where both attempts completed with a certainty; the detail gives the same, lower and total counts.
- **Finished requests whose stated criteria were all met**: Conversation tasks of the window that ended SUCCESS with the verdict `verified` (outcome.py: every criterion the request's own words state was met, by the task's journaled events), out of those that ended SUCCESS with any verdict; the detail counts `no_criteria` (nothing in the words that code can check) and `partly` apart, and the tasks with no verdict.
- **Own tasks left unfinished**: Autonomous tasks that ended PARTIAL (step limit, loop stop) or FAILED, out of all finished ones.
- **Quality runs that regressed**: Quality runs in the window (full suite or a subset re-run) whose status was REGRESSION: a pass rate below the run they were compared to, out of all quality runs.

## Evolution

| Metric | Last | Previous | All time | Better when | Trend |
|---|---|---|---|---|---|
| Commits SYRAX made to itself | 0 | 0 | 3 | higher | same |
| Commits that only regenerated docs | 1 | 1 | 32 | - | — |
| Releases that landed | 50 % (1/2) | 100 % (1/1) | 57.4 % (35/61) | higher | worse |
| Own edits in the running tree | 0 | 0 | 4 | lower | same |
| Changes rolled back by the gate or the review | 0 | 0 | 21 | lower | same |
| Unreleased edits cleaned up after a task | 6 | 13 | 126 | lower | better |
| Changes a second brain rejected | 0 | 0 | 0 | - | — |
| Experiments run | 2 | 3 | 75 | higher | worse |
| Human interventions | 0 | 5 | 39 | lower | better |
| Times the human put SYRAX right | 2 | 2 | 28 | lower | same |
| The human's requests that cost them nothing more | 83.3 % (10 of 12 requests; 2 permission) | 98.2 % (56 of 57 requests; 1 not SUCCESS, 1 asked) | 95.5 % (575 of 602 requests; 13 not SUCCESS, 7 asked, 12 permission, 2 disputed, 3 undone) | higher | worse |
| Commits a person made | 98.4 % (62/63) | 98.2 % (56/57) | — | - | — |

- **Commits SYRAX made to itself**: commit.created that changed a file outside docs/: code, tests or config that passed the gate and was committed by SYRAX's release, after a second brain's review (or, for a change the human asked for in the chat, the human's own approval of the shown diff). The daily regeneration of the docs is counted apart.
- **Commits that only regenerated docs**: commit.created whose files are all under docs/: the daily publish of the ledger, the devlog, the archive and the capability matrix through the same gate and review, with no code changed.
- **Releases that landed**: commit.created out of release attempts in the window: gate runs (verification.completed; every release that reaches the gate runs it once, the daily ledger publish included, which releases without a tool call) plus release calls refused before the gate (tool.failed).
- **Own edits in the running tree**: Editor edits by SYRAX's own tasks that landed in the running tree instead of the task's isolated worktree (M1; every edit before it counts).
- **Changes rolled back by the gate or the review**: rollback.created by a release: the gate was BLOCKED, a second brain rejected the change, or no second brain could review it (any reason but the end-of-task cleanup).
- **Unreleased edits cleaned up after a task**: rollback.created with reason "task ended without a committed release": a task left edits it never released (step limit, failure, cancel) and they were restored or kept as a diff; no verdict on the change.
- **Changes a second brain rejected**: review.completed with approve false.
- **Experiments run**: Rows in the experiments table: baseline against candidate, verdict computed from numbers.
- **Human interventions**: Times a person had to step in: ask events (SYRAX asked a question), permission.authorized with authorized_by human, objective.* events whose note a human wrote ("human: ...", a dismissal), and task.cancelled by a human (aborted, removed from the queue or dismissed).
- **Times the human put SYRAX right**: knowledge.updated events that keep `previous` (the human rewrote a memory), plus the human's requests that ended in the window and whose next request disputed them or called undo within 10 minutes.
- **The human's requests that cost them nothing more**: Conversation tasks that ended in the window SUCCESS, with no question asked, no permission prompted or refused, and not disputed or undone by the next request (an undo within 10 minutes), out of all that ended: what SYRAX costs the human, not only whether its tasks pass (direction 298).
- **Commits a person made**: Commits in the repository in the window by any author but SYRAX, out of all commits (git log): how much of the change still comes from people.

## Memory

| Metric | Last | Previous | All time | Better when | Trend |
|---|---|---|---|---|---|
| Conclusions stored | 11 | 14 | 322 | - | — |
| Conclusions read back | 30 | 9 | 173 | higher | better |
| Conclusions reinforced or contradicted | 0 | 1 | 19 | - | — |

- **Conclusions stored**: knowledge.stored events (verified conclusions with sources).
- **Conclusions read back**: Stored conclusions whose last use falls in the window: memory that was used, not only kept.
- **Conclusions reinforced or contradicted**: knowledge.reinforced and knowledge.contradiction: memory checked against new evidence.

## Evidence

| Metric | Last | Previous | All time | Better when | Trend |
|---|---|---|---|---|---|
| Final answers claiming work not done | 1 | 0 | 2 | lower | worse |
| False claims sent back | 5 | 6 | 51 | - | — |
| Objectives closed on words | 0 % (0/4) | 0 % (0/3) | 0 % (0/85) | lower | same |
| Gate verdicts GREEN | 100 % (1/1) | 100 % (1/1) | 92.9 % (52/56) | higher | same |
| Guards that held | 14 | 12 | 120 | - | — |
| Interrupted tasks resumed or dismissed | — | — | 100 % (4/4) | higher | — |

- **Final answers claiming work not done**: Own tasks whose final answer claims a change (the agent's CLAIM and OWN_WORK_CLAIM patterns) while the task changed, committed and learned nothing.
- **False claims sent back**: claim.rejected: a final answer claimed work its task did not do and was sent back to be rewritten (journaled since M3).
- **Objectives closed on words**: Objectives closed DONE whose check was only task_success.
- **Gate verdicts GREEN**: Journaled verifications that were GREEN.
- **Guards that held**: Releases refused for touching a judge or an existing test, and calls refused by the permission gate.
- **Interrupted tasks resumed or dismissed**: Tasks marked task.interrupted in the window (a crash or restart cut them) that have since reached a terminal status: resumed and finished, failed, or dismissed by a human (task.cancelled), out of all tasks interrupted in the window.

## Demonstration

| Metric | Last | Previous | All time | Better when | Trend |
|---|---|---|---|---|---|
| Days since the capability matrix was generated | 7 | 0 | 7 | lower | worse |

- **Days since the capability matrix was generated**: Age of docs/CAPABILITY_MATRIX.md at the end of the window, from its own header.
