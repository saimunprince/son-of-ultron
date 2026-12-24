# Learning and self-improvement

How SYRAX learns from what happened and how it changes its own code. This page describes what runs today
(2026-12-24). Detail on the autonomy cycle is in [AUTONOMY.md](AUTONOMY.md); on the release pipeline in
[DEVLOOP.md](DEVLOOP.md).

## 1. Learning from an attempt

SYRAX's own work is organised as objectives. One cycle picks one objective, runs one task, and then:

1. **Judges from the journal only.** The objective's check and its contract decide (`autonomy.judge`,
   `contracts.assess`). A task that ended SUCCESS does not close an objective; the verdict is journaled as
   `task.judged`.
2. **Writes a lesson** for the attempt: what the check still says, which plan steps are proven, where to resume.
3. **Retries with the lesson**, or blocks the objective after three attempts.
4. **Derives what comes next** from why it blocked (`followup.py`): a change was released and the check still
   failed → a follow-up told which commits did not do it; nothing was released or learned → first a learning
   objective, then a retry briefed with what was learned. Follow-ups stop at depth 2.

The brief of the next attempt carries the lessons of earlier attempts at the same subject (`past_experience`).

## 2. Guards against learning the wrong thing

- **One success is not a rule.** A request becomes a skill candidate only after three similar tasks, and it is
  proposed, not built (`skillevo.py`).
- **Experiments need statistics.** A claimed improvement is compared with a permutation test
  (`experiments.py`); a result without enough runs is recorded as not verified.
- **Observations weigh half.** What SYRAX inferred is stored at confidence 0.5 and never overwrites the owner's
  word.
- **Conclusions need sources.** `learn` stores a conclusion only with the passages that support it; a
  contradiction with an older conclusion is marked, not overwritten.
- **Predictions are scored.** The predicted chance of success of each objective is scored against its outcome
  (`calibrate.py`).

## 3. Changing its own code

The lifecycle, each step enforced in code:

| Step | What enforces it |
|---|---|
| Observe, diagnose | Weaknesses from the self-model, ranked limitations from the journal (`limits.py`), failing skills (`skillevo.py`). |
| Isolated work | The task edits a separate git work tree, never the running code (`devloop.py`; the launcher switches it on). |
| Test | The full release gate: compile, the whole test suite, type check, lint, UI tests, UI build, a scan of the diff (`verify.py`). The gate runs confined, with no network beyond what tests need. |
| Review | A second brain of another model family reads the diff. No independent reviewer → the change is held. |
| Protected files | SYRAX cannot change its own judges: the permission gate, the guard, the gate itself, the journal, the quality cases, existing tests' meaning (`guard.py`, `devloop.py`). |
| Release | Fast-forward only, with a record of why, the risk and the tests (`release`). |
| Monitor | At the next start a quick check of the released commit (imports, `/health`, `/ready`); a quality run that drops is traced to the commit. |
| Roll back | A failed check reverts the commit through the same pipeline (`revert.py`, `releasecheck.py`). The launcher keeps a known-good commit and falls back to it when the new code cannot start (`knowngood.py`). |
| Audit trail | Every step is a journal event; the journal is hash-chained. |

SYRAX never pushes without the owner's setting for it, never touches the secrets folder, and stops at once on the
emergency stop.

## 4. Is learning working? What is measured

From the journal, in `docs/RISE.md` (`rise.py`):

- objectives done per attempt; attempts needed to finish; repeated failures of the same kind;
- regressions caught and reverted; times the owner put SYRAX right;
- knowledge read back after it was stored;
- **new on 2026-12-24:** failures by origin (`failure_origins`): tasks by cause class (journal, brain, timeout,
  tool, deadline, shutdown, human, other) and tool calls by class (refused, timeout, misuse, not found, external,
  crash, other).

## 5. What is not built

- **Lessons are templates**, keyed by the kind of check. There is no root-cause diagnosis of a failure.
- **Conversations do not learn.** Lessons reach only SYRAX's own work.
- **No measurement of whether a recalled lesson helps**: attempts with and without past experience are not
  compared.
- **A detected drift is journaled and nothing acts on it.** The calibration verdict is shown and triggers nothing.
- **Failure classes at task level are coarse**: no class for reasoning, planning, permission or memory; a task
  that fails without an exception is `other`.
