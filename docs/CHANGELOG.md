# Changelog

What changed in SYRAX, newest first, in plain words. One entry per mission or release round. Day-by-day detail is
in [`PROGRESS.md`](../PROGRESS.md); the reasons are in the commit messages.

## 2026-12-24, second round: security, privacy, brains, verification

Not merged and not live when this was written: the work is on the branch `readiness-2`. The evidence is in
[PRODUCTION_READINESS.md](PRODUCTION_READINESS.md), section 18.

### What the owner will notice

- **The browser must be paired once.** After the upgrade the open UI tab shows "not paired". Run
  `python syrax.py --open` (or paste the output of `python syrax.py --token`). Scripts must send the token too.
- **A cloud brain no longer sees private memory.** Asked "where do I live?", a cloud brain says the answer is in
  private memory; such a question is sent to the brain on this computer first. `SYRAX_MEMORY_CLOUD=all` brings the
  old behaviour back; "use the cloud model, it's fine" releases the matching facts for one request.
- **An unsure answer may be answered a second time**, once, by a stronger brain, with a one-line notice. Only when
  the first attempt changed nothing. `SYRAX_ESCALATION=0` switches it off.
- **The certainty line says what was checked**: "verified: file written and read back; not checked: ...". A
  request whose own stated condition was not met ends PARTIAL with the next action.

### Security

- **The Origin header no longer signs anyone in.** Every `/ws`, `/live` and HTTP route except `/health` and
  `/ready` needs the token; a foreign Origin is refused even with it. `GET /token` answers 410.
- **Every `/self` section needs the token**, `goals` included.
- **A session that is not authenticated can do nothing but `ping`**, checked again at the message dispatch.
- The token file is created owner-only from its first byte; the API description pages are switched off.

### Memory privacy

- **Private rows are withheld at the provider call itself**, in the system prompt, messages, tool results and
  tool-call arguments, also after a failover from the local brain to a cloud brain. Facts and observations are
  private by default; rules and preferences are sent unless they touch a sensitive subject.
- **SYRAX's own work and quality runs get no facts about the owner at all.**
- Facts are not sent for embedding, and the owner's words are not sent for fact reading, to an Ollama on another
  computer unless `SYRAX_OLLAMA_TRUSTED=1`.

### Brains and routing

- **Token numbers are journaled** on every answer, exactly as the provider reported them; nothing is estimated
  silently.
- **A brain that keeps failing is rested** (circuit breaker), and that state survives a restart.
- **Measured capability profiles per brain** (skill pass rates from quality runs, reliability, latency, tokens),
  each with its sample size; nothing without at least five graded cases. Shown by `self_inspect`.
- **Routing reads what the request needs** (skill, tools, vision, size, privacy) and leaves the owner's order
  only on a measured gap or a hard constraint. `SYRAX_ADAPTIVE_ROUTING=0` restores the old rule.
- Fixed: the retry after a server error went to the wrong model while the chosen one was resting.

### Reasoning and verification

- **Each request is split into steps and acceptance criteria** read from its own words, and **each finished
  request is judged against them** from the journal (`task.verified`): verified, partly, unmet or no criteria.
- A file written by code and never read back is no longer counted as a reading (quality run #70 rated such a
  task "high").
- A repeated call that the loop guard answered no longer counts as a successful call.

### Execution

- **Every tool call has a time limit**; a timed-out call that could change something is reported as "may have
  taken effect".
- The same send with different spacing or key order is recognised as the same send.
- `data_query` has a query time limit; a resumed task gets the same write limits as a fresh one; an opt-in
  watchdog restarts a core that hangs (`SYRAX_HANG_RESTART=1`).

### Quality cases, installs, documents

- `browser_read` accepts either browser tool, but only when that tool's own output held the page's code.
- One general rule in the prompt: read a file before computing from it, and read back the file that code wrote.
- **Installs come from `requirements.lock`** on the platform it was made for, and from `npm ci`.
- New: [WEBSOCKET_PROTOCOL.md](WEBSOCKET_PROTOCOL.md), with a test that keeps it in step with the code.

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
- **Documents corrected** where they were stale, and ten new ones written.

### Not changed, on purpose

- `agent.py` and `brains.py`: they need the owner's approval. What waits on them is listed in
  [PRODUCTION_READINESS.md](PRODUCTION_READINESS.md).
- Nothing was deleted. `backend/Dockerfile` is marked as unsupported in its header.

## Earlier

Before this file existed, changes were recorded in [`PROGRESS.md`](../PROGRESS.md) and in the audit reports
`docs/AUDIT_*.md`.
