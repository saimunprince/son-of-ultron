# Changelog

What changed in SYRAX, newest first, in plain words. One entry per mission or release round. Day-by-day detail is
in [`PROGRESS.md`](../PROGRESS.md); the reasons are in the commit messages.

## 2026-12-24: production mission

A full audit ([PRODUCTION_AUDIT.md](PRODUCTION_AUDIT.md)) and the fixes for what it found. The verdict is in
[PRODUCTION_READINESS.md](PRODUCTION_READINESS.md).

### Security

- **`data_query` can no longer read the secrets folder**, and SYRAX's own work can no longer read the owner's
  home with it.

### Recovery and reliability

- **A resume no longer repeats a call that already ran.** Calls that completed after the last saved point are
  listed; the task then needs the owner's confirmation, and the resumed agent is told not to repeat them.
- **A failed send is treated as "may have gone out"** unless its error proves nothing left. A mail draft is
  marked before sending, so it cannot be sent twice.
- **Backups and journal pruning run without autonomy**, from a housekeeping loop of their own.
- **A restart is no longer recorded as the owner stopping the task.**
- **The owner's uncommitted edits are safe** when the list of changed files cannot be read at task start.
- **`/ready`** really checks the journal, the core, the event loop and the brains. `/health` stays the cheap
  liveness answer.
- **The launcher's Python is first on `PATH`** even when it was already further back.

### Database

- **Two indexes** on the events table: the two most used queries went from 25 ms to under 1 ms on the real
  journal.
- **A journal written by a newer SYRAX is refused** by an older one, before any change.
- **The TODAY replay shows the newest events** of a busy day and says when the day was cut.

### Understanding the request

- **One intent record per request** (`understand.py`): what the owner said, what SYRAX assumed, what is
  ambiguous, how sure the reading is. Journaled as `task.intent`.
- **SYRAX asks one short question first** when a request that would change something is ambiguous ("delete the
  old files").
- **The small budget no longer catches real work**: questions about the present, requests for a long answer,
  questions about the owner's own machine, short instructions that change something.
- **A short follow-up keeps the best brain** ("yes, go ahead", "fix it").
- **Two scoring bugs fixed**: calibration used the first prediction instead of the last; a plan ending in an
  unchecked step could never be finished.

### Memory

- **An inference can no longer be stored as the owner's own word** through a stray "remember".
- **Rules and preferences never leave the prompt.**
- **Recall is better**: rare words weigh more, function words nothing, and word and meaning rankings are fused.
  Measured on the new benchmark: MRR 0.561 → 0.723, and 0.845 with the local embedding model.
- **Fact vectors are kept** across restarts, in the journal database.
- **Every fact is searched**, not only the newest 300.
- **One row per single-valued statement**: a new city replaces the old one.
- **Facts taken automatically** carry their own basis and a lower confidence than an explicit "remember".
- **`know` no longer returns a quality run's fixtures**, and looking at the knowledge panel no longer counts as use.

### Measured now

- A memory retrieval benchmark (`python -m syrax.membench`).
- Six new ledger measures: failures by origin, simple-budgeted requests that did not fit, routed tasks the routed
  brain answered, routed tasks that succeeded, requests read as ambiguous, ambiguous requests that ended badly.

### Interface and installation

- **The UI notices a frozen core**: a connection with no answer for 45 s is dropped and reconnected.
- **A page error no longer blanks the page.**
- **The reset notice says what happens**: the conversation is cleared, memory is kept.
- **CI runs the type check.** `setup.py` reads the requirement files. A test keeps the lock file complete.
- **Documents corrected** where they were stale, and eight new ones written.

### Not changed, on purpose

- `agent.py` and `brains.py`: they need the owner's approval. What waits on them is listed in
  [PRODUCTION_READINESS.md](PRODUCTION_READINESS.md).
- Nothing was deleted. `backend/Dockerfile` is marked as unsupported in its header.

## Earlier

Before this file existed, changes were recorded in [`PROGRESS.md`](../PROGRESS.md) and in the audit reports
`docs/AUDIT_*.md`.
