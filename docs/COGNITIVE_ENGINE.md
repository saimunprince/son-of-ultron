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
done only when the journal holds the evidence. A step with no check counts as done once a later checked step is
proven, or, at the end of the plan, once every checked step is. An objective is closed only by the judge and its
contract (`contracts.assess`); a task that ended SUCCESS does not close it. Progress is journaled per attempt
(`plan.progressed`), and a plan with no new proven step for three days is reported as stalled.

## 4. Judging its own answer

- **Claims against evidence** (`claims.py`, called from the agent): an answer that says a file was changed, a
  message sent or a test passed is checked against the journaled tool calls. An unproven claim makes the task
  PARTIAL.
- **Certainty** (`certainty.py`): each finished task gets `high`, `medium` or `low` from what it did: `high` when
  every change was read back or the answer rests on successful readings; `low` when the task did not end SUCCESS,
  a claim was rejected, or a failed call was never followed by a successful one. Shown as one line after the answer.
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
- **No plan per conversation request**, and no comparison of alternative approaches before acting.
- **"Hard" changes nothing**: no stronger brain, no larger budget.
- **Risk analysis is free text** in a release, never checked.
- **No knows / assumes / verified split in the answer itself**; only the certainty line.
- **Lessons reach only SYRAX's own work.** A conversation gets no lesson from an earlier failed conversation.
