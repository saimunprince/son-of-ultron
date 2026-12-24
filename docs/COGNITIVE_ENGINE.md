# The cognitive engine

How SYRAX reads a request, decides how much it needs, plans, judges its own result and says how sure it is. This
page describes what runs today (2026-12-24). What is missing is listed at the end and in
[PRODUCTION_AUDIT.md](PRODUCTION_AUDIT.md), section D.

Nothing on this page calls a model. Every reading below is code over the request's words or over the journal, so
it costs nothing, works with no brain available and gives the same answer twice.

## 1. Reading the request: `understand.py`

`understand.read(text, previous)` returns one record per request. The core journals it as `task.intent` for every
conversation request (`core._understand`).

| Field | What it holds |
|---|---|
| `goal` | The request in one line, in its own words (not a paraphrase). |
| `kind` | `chat`, `research`, `code`, `desktop` or `other` (`routing.kind_of`). |
| `level` | `simple`, `normal` or `hard` (`complexity.assess`). |
| `explicit` | What the owner's words state, each with the words that state it: an exact answer form, a given patch, files, named tools, a time or deadline, a count or limit, a language, a prohibition. |
| `inferred` | What SYRAX assumes with no words for it, each with its basis: the kind of work, the level, that it changes something, that it continues the request before. |
| `ambiguities` | What can be read two ways, each with the words that raised it (four flags, below). |
| `confidence` | `high`, `medium` or `low`, with the reason. Derived only from the fields above. |
| `clarify` | One short question to ask first, or nothing. |
| `steps` | The request cut into its ordered parts, each `{n, do, depends_on}` (below). |
| `criteria` | What must be true at the end for the request to count as done, each `{id, what, kind, source, words, value}` (below). |

**Said and assumed never mix.** An item under `inferred` never appears under `explicit`; a test checks this for
every request in its table.

**The four ambiguity flags:**

- `dangling_reference`: a word points at something ("it", "that", "eta") and no request came before it.
- `no_object`: an action with nothing to act on ("delete", "send it").
- `unchosen_alternatives`: two alternatives in an instruction with no choice made ("save it as pdf or docx").
- `vague_destructive_target`: a destructive verb with a vague target ("delete the old files").

**When SYRAX asks first.** `clarify` is set only when all three hold: confidence is low, the request would change
something, and it does not continue an earlier request. A question that only reads is never held up. When it is
set, the core adds one line to the request the agent receives, marked as SYRAX's note and not the owner's words:
"The request is ambiguous: … Ask the human one short question before changing anything." The owner's own words are
journaled unchanged.

`SYRAX_UNDERSTAND=0` switches the record and the note off.

**Steps.** A request is cut where its own words order it: "X, then Y", "first … then … finally", "after that", "and
also", a numbered or bulleted list, "1) … 2) …", and the Banglish "tarpor", "erpor", "age … pore". Each `do` is a
cut of the request's words, never a paraphrase. A part depends on the part before it when it points at its product
("then run it", "send that", "the result", "seta"); otherwise it stands alone. "If it fails then tell me" is a
condition, not an order, and stays one part. A request with no such words has one step, a pasted text or a diff is
one step, and at most 8 are kept.

**Criteria.** Each criterion names how it will be checked (its `kind`), so none is a wish in free text, and where
it comes from. They are built from the record's own `explicit` and `inferred` lists and from nothing else
(`understand.criteria_of`), so a reader of the journal can rebuild them.

| Kind | Source | From | Example request |
|---|---|---|---|
| `final_form` | explicit | an exact answer form | "Reply with the single word: ready" |
| `final_limit` | explicit | a count that limits the answer | "explain recursion in one sentence", "three examples" |
| `final_language` | explicit | a language | "explain it in Bengali", "banglay bolo" |
| `file_changed` | explicit | a file the words ask to write | "write the summary to /home/me/out.md" |
| `file_read` | explicit | a file the words ask to read | "summarize /home/me/notes.txt" |
| `tool_used` | explicit | a named tool | "using the desktop tool, how many cores" |
| `patch_applied` | explicit | a patch given to apply exactly | "apply exactly this patch: …" |
| `not_done` | explicit | a prohibition | "commit it but don't push", "without asking" |
| `scheduled` | explicit | a time, in a request for a reminder | "remind me at 5pm to call mom" |
| `change_verified` | inferred | the assumed effect: it changes or destroys something | "fix the typo in the readme" |
| `send_confirmed` | inferred | the assumed effect: it sends something | "email the invoice to the client" |
| `sourced` | inferred | research by kind, and a word about the present | "what is the latest news about SQLite" |

A named file with no word for what to do with it gets `file_changed` or `file_read` as an *inferred* criterion,
by the assumed effect. An explicit criterion quotes the request; an inferred one quotes the basis of the
assumption. Small talk yields no criteria. Not turned into a criterion: a count of something other than the answer
("three files"), a deadline that is not a reminder, a prohibition whose object no journal shows ("don't touch the
backup": kept, and judged `unknown`), and a verb that stands only inside a prohibition ("don't delete anything"
assumes no deletion).

**Limits.** It reads what its helpers read. Banglish beyond their word lists, and a file named without a path, are
not recognised. The flags are patterns, so they can be wrong both ways; the ledger metric `ambiguity_outcomes`
compares how flagged and unflagged requests ended, so the flags can be judged on real use.

## 2. How much a request needs: `complexity.py`

- **simple**: one short remark or question that names nothing to do, is small talk by kind (`routing.kind_of` says
  `chat`), is not about the present ("now", "today", "kal", prices, weather), does not ask for a long answer, is not
  about the owner's own machine, and does not continue an earlier request. It gets 6 steps, a 1,500-token answer and
  a lighter brain first.
- **hard**: several steps, 60 words or more, or deep work. Nothing is cut. Nothing is added either (see Missing).
- **normal**: everything else. Nothing is cut.

The budget is journaled as `task.budget`. The ledger metric `simple_overrun` gives the share of simple-budgeted
requests that did not fit.

## 3. Planning: `plan.py`, `contracts.py`

Plans exist for SYRAX's own objectives. Each step may carry a check (`tool_ok`, `released`, `learned`); a step is
done only when the journal holds the evidence. A failed or refused call never meets `tool_ok`, and neither does a
repeat that the loop guard answered without running the tool (2026-12-24). A step with no check counts as done once a later checked step is
proven, or, at the end of the plan, once every checked step is. An objective is closed only by the judge and its
contract (`contracts.assess`); a task that ended SUCCESS does not close it. Progress is journaled per attempt
(`plan.progressed`), and a plan with no new proven step for three days is reported as stalled.

## 4. Judging its own answer

- **Claims against evidence** (`claims.py`, called from the agent): an answer that says a file was changed, a
  message sent or a test passed is checked against the journaled tool calls. An unproven claim makes the task
  PARTIAL.
- **Certainty** (`certainty.py`): each finished task gets `high`, `medium` or `low` from what it did: `high` when
  every change was read back or the answer rests on successful readings; `low` when the task did not end SUCCESS,
  a claim was rejected, a failed call was never followed by a successful one, or a criterion of the request is not
  met. Shown as one line after the answer, at most 160 characters, with what was verified and what was not:
  "Certainty: high, the change was read back after it was made; verified: file written and read back; not checked:
  the answer's sources."
- **What counts as a reading** (fixed 2026-12-24, quality run #70): python code that opens a file for writing,
  dumps into a file handle, writes a table out or copies files is a change. It was classed as a reading, so a
  report nobody read back gave "high, read from 2 successful tool reading(s)". A repeat that the loop guard
  answered without running the tool is no call at all.

### 4a. Outcome verification: `outcome.py`

The owner's rule: a successful tool call is not a successful task, and every completed task has a status that
rests on evidence. For a conversation task with an intent record, `outcome.assess(record, events, final, status)`
judges each criterion against the task's journaled events and its answer, in code, after the answer and before
`task.completed`.

| Kind | Met when | Otherwise |
|---|---|---|
| `final_form` | the answer is the form (`claims.meets_form`) | `unmet` |
| `final_limit` | the measured sentences, lines, words, paragraphs or listed items are within the limit | `unmet`; `unknown` when the answer holds a code block or lists nothing |
| `final_language` | the script, or the Banglish word list, says so | `unmet`; `unknown` for languages that share Latin letters, and for Bengali in Latin letters |
| `file_changed` | a successful change-making call names the file AND a later successful reading call names it, or the call's own tests passed, or the same code read the file after writing it | `unverified`: written and never read back (the file being on disk is a fact, not a check); `unmet`: never written, the write failed, or it is not on disk; `unknown`: the code read something afterwards by a variable |
| `file_read` | a successful call names the file | `unmet`; `unknown` when calls ran and none names it |
| `tool_used` | the tool succeeded | `unmet` |
| `patch_applied` | `apply_patch` succeeded on the given files | `unmet` |
| `scheduled` | `remind` (set) or `background` (start) succeeded | `unmet` |
| `send_confirmed` | the send ledger shows `intent.done` ok | `unverified`: started, never seen to finish; `unmet`: it failed; `unknown`: no send in the ledger |
| `sourced` | a reading call succeeded before the answer | `unmet` |
| `change_verified` | certainty's own read-back reading: read back, tested, or read by the same code | `unverified`: not read back; `unmet`: the change failed; `unknown`: nothing was changed |
| `not_done` | no journaled call of the forbidden kind (by permission level, tool name, or the command in its arguments) | `unmet`; `unknown` when the journal cannot show it. Never `met` by default |

Each result carries its evidence: journal event ids, tool names and one measured fact ("3 sentence(s)"). The
answer's text is measured and never copied.

**The verdict**: `verified` (every criterion met, and there is at least one), `partly` (none unmet, not all met),
`unmet` (at least one unmet), `no_criteria` (nothing in the request can be checked in code; the status then rests
on the certainty level alone, and the verdict says so).

**What it changes.** The core journals `task.verified` and names the verdict on `task.completed`. A criterion that
the request's own words state, that code can decide for sure (`final_form`, `final_limit`, `final_language`,
`file_changed`, `patch_applied`, `not_done`) and that is `unmet` ends the task PARTIAL (reason `criterion_unmet`),
with one notice: why, and the first next action. `unverified`, `unknown` and every assumed criterion never change a
status; they show in the certainty line. An `unmet` verdict forces certainty `low`; a `verified` one that rests on
a tool's evidence, not only on the answer's shape, supports `high`.

**Recovery.** For each criterion not met or not verified, and for a failed call never redone, the verdict names
the next action in words built from the criterion ("read back /home/me/out.md to confirm the change", "the count is
5 sentence(s), asked for at most 3: shorten the answer"). Nothing is retried here.

**Step coverage.** Which call served which part of a request cannot be decided in code in general. A step is
`seen` or `not_seen` only when its words name a file, a tool or an app; every other step is `unknown`.

**Claims.** The answer's outcome claims that no tool of the task stands behind are claims.py's finding
(`OUTCOME_CLAIMS`), asked again from the journal and included in the verdict.

`SYRAX_OUTCOME=0` switches it off. SYRAX's own objectives are not judged here: they close on their contract
(section 3).
- **Quotes** (`quotecheck.py`) and **contradictions** between stored conclusions (`consolidate.py`) are checked
  when knowledge is stored.

## 5. Calibration: `calibrate.py`

Before SYRAX picks an objective it predicts the chance of success from past outcomes of the same kind. When the
objective ends, the prediction is scored against the outcome (Brier score), using the last prediction made for
that objective. The prior strength is re-tuned daily from the history and adopted only when it scores better by a
margin on at least a minimum number of cases. Tool reliability is predicted the same way and a note warns the
agent about a tool that has been failing.

## 6. Recovery

Covered in [ARCHITECTURE.md](ARCHITECTURE.md) and `EXECUTION_MODEL.md`. New on 2026-12-24: a call that completed
after the last saved point is listed in the recovery report, the task then needs the owner's confirmation, and the
resumed agent is told not to repeat it.

## 7. Missing

- **Certainty is not calibrated.** The level is never scored against graded outcomes.
- **No plan is generated for a conversation request.** `steps` is the request cut at its own words; no model
  proposes steps, and no alternative approaches are compared before acting.
- **Step attribution is mostly unknown.** Only a step that names a file, a tool or an app can be matched to a call.
- **Criteria are patterns.** A file named without an absolute path, a deadline that is not a reminder, a
  prohibition whose object no journal shows, and anything said in words the helpers do not read yield no criterion
  or an `unknown` one. Most everyday requests therefore end `no_criteria` or `partly`, not `verified`.
- **Content is not verified.** `file_changed` proves the file was written and looked at afterwards, not that it
  holds what was asked; `sourced` proves a reading ran, not that the answer follows from it; `final_limit` counts
  sentences by punctuation.
- **Nothing acts on the verdict yet.** Recovery is words for the owner; no retry and no escalation to a stronger
  brain is started (the core has the hook, `after_verdict`, and nothing is attached to it).
- **The verdict is not measured over time.** No ledger metric reads `task.verified` yet.
- **"Hard" changes nothing**: no stronger brain, no larger budget.
- **Risk analysis is free text** in a release, never checked.
- **No knows / assumes / verified split in the answer itself**; only the certainty line.
- **Lessons reach only SYRAX's own work.** A conversation gets no lesson from an earlier failed conversation.
