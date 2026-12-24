# Adaptive brain routing

How SYRAX picks which model ("brain") answers a task, what it does when one fails, what it knows about each brain,
and how all of that is measured. This page describes what runs after the audit of 2026-12-24. The router is
`brains.py`; the choice per task is made in `core._route` with `routing.py` and `capability.py`; a second attempt is
decided in `escalation.py`.

One rule holds everywhere on this page: **no invented numbers**. A score, a token count, a latency or a cost is shown
only when it was measured or the provider returned it, and always with its sample size `n`. Anything else is `null`
and reads "not measured" or "not known". SYRAX keeps no price list of its own.

## 1. What is known about each brain: the profile

`capability.profiles(journal)` returns one profile per brain, in two parts that are never mixed. `self_inspect`
shows it in the `brains` section (`profiles`, and `profiles_summary` in plain lines).

**Declared** (from the provider's definition and the owner's settings; labelled `source: configuration`):

| Field | Where it comes from |
|---|---|
| `tier` | `brains.PROVIDERS`: `local`, `no-key`, `free` or `paid`. |
| `local` | The tier is `local`: the brain runs on this computer. |
| `vision` | The provider's definition. |
| `max_request_tokens` | The configured request limit (Groq's free tier, the local context); `null` when none is set. |
| `tools` | `BrainRouter.tool_capable`: not a key-less tier used without a key (plain chat only), and not a model of a kind that never chats with tools (`POOL_DENY`). Derived, not listed by hand. |
| `last_resort` | `BrainRouter._last_resort`: asked only after every stronger brain. |
| `price` | Only what the owner wrote under `price` in the brain's settings (`input_per_mtok`, `output_per_mtok`, `currency`); absent by default. |

**Measured** (from the journal, the last 30 days; the journal prunes `brain.*` events of tasks that ended more than
30 days ago, so nothing older can be counted):

| Field | What is counted |
|---|---|
| `skills.<skill>` | Graded quality cases, each credited to the brain that answered most of its steps and counted under the one skill `capability.CASE_SKILL` gives the case. `passed`, `n`; `pass_rate` and `score` (Laplace-smoothed, `(passed + 1) / (n + 2)`) only from 5 cases (`routing.MIN_GRADED`), else `null`. A case lost to a provider outage is not scored. |
| `tool_validity` | The tool calls journaled after a brain's answer that did not fail as `misuse` or `mismatch`, out of all its finished calls. |
| `reliability` | `brain.answered` out of `brain.answered` + `brain.failover`, with the failovers by class: `rate_limit`, `auth_payment`, `server`, `timeout`, `unreachable`, `not_found`, `bad_output`, `too_large`, `bad_request`, `other`. `reliability_recent` is the same over the last 24 hours. |
| `latency_ms` | p50 and p90 (nearest rank) of `brain.answered.ms`. |
| `tokens_per_answer` | Median prompt and completion tokens, only from answers whose numbers the provider reported; `estimated` and `not_reported` answers are counted apart. |
| `context` | The largest prompt (provider-reported tokens) the brain answered; and how often a request was too large for it, with the smallest such request by SYRAX's own count where the failure kept it. |
| `cost_per_answer` | The owner's configured price times provider-reported tokens; "not known" when no price is configured. |
| `models.<model>` | Skills, latency, tokens and largest prompt per model, where the journal names the model. Failovers carry no model, so reliability is per brain only. |

The skills are `coding`, `reasoning`, `research`, `planning`, `mathematics`, `data_analysis`, `tool_use`; `other` holds
the cases that test none of them and is not a skill. The suite of 70 cases maps to: coding 17, tool use 12, data
analysis 6, mathematics 4, reasoning 4, research 2, planning 0, other 25. No case tests planning, so no brain has a
planning score. A test fails when a quality case has no entry in `CASE_SKILL`.

## 2. What a request needs

`routing.requirements(intent_record, budget, kind, task_kind, text, local_only, has_image)` turns what is known
before the task starts into what the brain must be able to do. It asks no brain.

| Field | How it is read |
|---|---|
| `skill` | One table, `routing.SKILL_TABLE`, first match wins: a word for code → coding; a word for looking something up, or the kind `research` → research; a word for data (csv, table, rows, logs), or an aggregate with no numbers given → data analysis; a word for calculating, an arithmetic expression, or an aggregate of given numbers → mathematics; plan, steps, schedule, strategy → planning; the level `hard`, several steps, or a word for proving or comparing → reasoning. Otherwise `tool_use` when it acts on the machine, else `other`. English and Banglish words. |
| `needs_tools` | Anything but pure chat: own work, a kind other than chat, a request that acts, continues or changes something, or any skill but reasoning. |
| `needs_vision` | The caller says an image is attached, or the words ask to look at the screen or a picture. |
| `context` | The request's tokens by SYRAX's counter, and `small` / `medium` / `large` (600 and 4,000 tokens). |
| `risk` | From the intent record's inferred effect: `none`, `changes`, `destructive`. |
| `local_only` | The privacy reading of another module, handed in by the caller. Default false. |
| `clarify` | The intent record asks to clarify first. |

## 3. The choice

`routing.choose(order, needs, profiles, state)`; `state` is each brain's readiness right now.

**Hard constraints first, in this order.** Each removes brains from the candidates; one that no brain meets is
listed in `unmet` and dropped.

1. Privacy: `local_only` keeps only a brain on this computer that can take the call. When there is none, the
   owner's order stands and the event carries `privacy_unmet: true`; the privacy wrappers still mask what they must.
   Routing chooses the first brain only: a failover of a local-only request can still reach a brain elsewhere.
2. Tools: `needs_tools` removes a plain-chat brain.
3. Vision: `needs_vision` removes a brain that cannot read an image.
4. Context: the request's tokens over a brain's configured request limit remove that brain.
5. Circuit: a brain whose circuit is open is not a candidate.

**Then the owner's order is the prior.** The first candidate stays first unless one of two things is measured:

- **Measured skill** (`rule: routed`): another candidate that can take the call now has a score for the needed
  skill at least 0.15 above the first's (`routing.MIN_GAP`), both over at least 5 graded cases. Never for `other`.
  Among several such, those within 0.15 of the best are a tie: the faster p50 first (when each has 5 answers), then a
  free or local brain before a paid one, then the higher score, then the owner's order. Latency and cost break ties
  only; they never override a measured gap, and never move the owner's first brain by themselves.
- **Reliability** (`rule: reliability`): the first answered under 50 % of at least 10 calls in the last 24 hours,
  and another candidate that can take the call answered at least 50 % of at least 10: the first such in the owner's
  order. A brain under the floor is never the target of a skill choice.

When a constraint removed the owner's first brain and nothing above applies, the first candidate left goes first
(`rule: constraint`), unless that candidate is a last resort: last resorts are fallbacks and stay in the owner's
order, as the router asks them (with no key at all, anonymous chat still answers before the local brain is waited
for). Privacy is the exception: a local-only request goes to the local brain. Otherwise the owner's order stands
(`rule: default`).

**Unchanged rules.** The quota saver still takes SYRAX's own background work and small talk, among the brains the
constraints left. A task that changes SYRAX's own code still goes to the owner's brain for that work, before any of
the above. New: a request of level `hard` never takes the quota saver.

With an empty journal the result is exactly the owner's order. `SYRAX_ADAPTIVE_ROUTING=0` restores the single rule
that ran before (`routing.preferred`: the kind's measured pass rate), event for event.

## 4. When a brain fails

- **Fallback.** Brains are tried in order, last resorts after the others; one in cooldown is skipped. Each failover
  is journaled (`brain.failover`) with its reason and its class.
- **Cooldowns.** As before: a rate limit or a server error rests the brain for a short time; an authentication or
  payment error (401, 402, 403) for an hour.
- **Health survives a restart.** The cooldowns in force, the pool models resting and the circuits not closed are
  kept in `brain_health.json` beside the brain settings and read back at start. An entry whose time has passed, or
  whose model the owner has changed since, is dropped. `SYRAX_BRAIN_HEALTH=0` keeps it in memory only.
- **Circuit breaker**, per brain. *Closed*: calls go through. It *opens* after 3 failures in a row, or when at
  least half of the last 10 calls failed (and at least 6 were made); the open time is the cooldown the failure earned
  anyway, never shorter. When it ends the circuit is *half-open*: one trial call goes through. An answer closes it; a
  failure opens it again for longer, the cooldown doubled per reopening and capped at one hour (a longer cooldown,
  a spent daily quota, stays as long as it is). A failure that is the request's own fault (`too_large`,
  `bad_request`) is not counted. Each change of state is journaled as `brain.circuit` when a task is running.
  `SYRAX_CIRCUIT=0` leaves only the cooldowns.
- **Bounded rounds.** One step makes at most 4 attempts over the brain list and waits for a stronger brain at most 8
  times (`SYRAX_BRAIN_PAUSE_ROUNDS`): 12 rounds in all, whatever the cooldowns are. In a round a brain is called
  once, plus at most one retry of its own, 3 other models of its pool, or its smaller local models.
- **Deadlines.** One step, every brain and every wait included, is bounded (`SYRAX_STEP_DEADLINE_S`, 600 s). One
  call is given up as a whole after twice its provider's time-out plus 60 s, wherever it was made from: a review
  or the BRAIN panel's test, which run outside a step, are bounded too.
- **Model pool.** A provider with several models and separate quotas moves to its next model when one is spent. The
  retry after a 5xx now stays on the pool model that is answering (it used to go back to the spent one).
- **No brain left.** The task fails with the class `brain`; it is not retried in a loop.

## 5. Token accounting

Every brain is reached through one OpenAI-compatible call, so usage is read in one place (`brains.usage_of`). Each
`brain.answered` event carries `usage` and the numbers:

- `usage: "provider"`: `prompt_tokens` and `completion_tokens` exactly as the response reported them, and
  `cached_tokens` / `reasoning_tokens` when it carried them.
- `usage: "estimated"`: the provider reported nothing, and SYRAX's own counter had already run to fit the request
  (a brain with a request limit). Only `prompt_tokens` is given; `completion_tokens` is `null`.
- `usage: "none"`: no numbers. Nothing is estimated for the sake of the record.

Replies thrown away inside the step (an empty reply, a loop, another model of the pool) are counted apart as
`discarded_responses`, `discarded_prompt_tokens`, `discarded_completion_tokens`.

`capability.task_tokens(journal, task_id)` sums a task's tokens per brain and says for how many answers the provider
reported. The ledger metric `tokens_per_task` gives the median and p90 over the window, provider-reported only, with
the number of tasks and of answers left out.

## 6. Escalation: a second attempt by a stronger brain

`escalation.decide(summary)` returns `{to, why, trigger, from}` or nothing. The rules:

1. At most once per human request.
2. Only a conversation task that ended by itself, SUCCESS or PARTIAL; never one ended by the human's stop, a
   deadline or a shutdown, or one in which a permission was refused.
3. Never when the task called a tool that is not read-only: a second run would repeat the side effect.
4. A trigger must hold: the answer is a non-answer (`claims.NON_ANSWER`); or the task ended PARTIAL because a claim
   was not proven; or its certainty is `low`.
5. A request with the `simple` budget escalates only for a non-answer.
6. The target can take the call now (usable, circuit not open) and is not the brain that answered: the first such
   brain that stands before the answering one in the owner's order; else the brain with the best measured score for
   the request's skill, when it leads by at least 0.15 with 5 graded cases on both sides.

`escalation.note(first_attempt)` is the second attempt's request: what was asked, that a first answer was judged
unsure and why, and to do the work again and verify. The first transcript is not replayed. `escalation.plan(journal,
task_id, router)` does all of it in one read-only call; the second task carries `task.escalated {from, to, why,
first_task_id}`. `SYRAX_ESCALATION=0` switches it off. **The decision is built and tested; the call at the end of a
task is wired separately.**

## 7. A second brain as reviewer

A change to SYRAX's own code, and a new skill, are reviewed by a second brain of a different model family before
they are released. When no independent brain can be asked, the change is held, not released.

## 8. Privacy on the way out

The owner's names (listed in the secrets folder) are replaced by stand-ins on the way to a brain that is not on
this computer and put back in the answer (`privatename.py`). Keys are masked in everything that is shown or
journaled (`redact.py`). A request read as local-only is routed to a brain on this computer (section 3).

## 9. What is journaled

- `brain.routed`: `kind`, `brain`, `instead_of`, `reason`, and from the adaptive choice `rule` (`routed`,
  `reliability`, `constraint`, `quota_saver`, `default`, `escalation`), `skill`, `needs` (section 2), `candidates`
  (each with its skill score, reliability and p50 and their `n`), `excluded` (brain: why), `unmet`, and
  `privacy_unmet` when it applies. A decision to keep the owner's order is journaled only when an intent record was
  read for the task (a human's request with `understand.py` on).
- `brain.answered`: `provider`, `label`, `model`, `ms`, and the token fields of section 5.
- `brain.failover`: `provider`, `reason`, `class`, and `discarded_*` when replies were thrown away.
- `brain.circuit`: `provider`, `label`, `from`, `to`, `why`, `reopens`, and `open_s` when it opens.

## 10. How routing is measured

`routing.accuracy(journal)` joins each routed task of the last 30 days (at most 500) to how it ended and to the
brain that really answered it. Per rule it gives how many tasks were routed, **held** (how often the routed brain
gave most of the task's answers), the success rate, and where SYRAX's own work was judged, how many tasks were
proven. The adaptive rules that put another brain first count as `routed`; a journaled decision to keep the order
counts as `default`; a second attempt is left out and measured by its own metric.

Ledger metrics (`docs/RISE.md`): `routing_held`, `routing_success`, `simple_overrun`, `tokens_per_task`, and
`escalation_gain` (second attempts rated above the first, out of those where both attempts were rated).

## 11. Switches

| Variable | Default | Effect when `0` |
|---|---|---|
| `SYRAX_ADAPTIVE_ROUTING` | on | The single measured-choice rule from before. |
| `SYRAX_CIRCUIT` | on | Cooldowns only, no circuit. |
| `SYRAX_BRAIN_HEALTH` | on | Health is not kept across a restart. |
| `SYRAX_ESCALATION` | on | No second attempt is planned. |

`SYRAX_CIRCUIT_FAILS` (3), `SYRAX_BRAIN_PAUSE_ROUNDS` (8), `SYRAX_STEP_DEADLINE_S` (600) and `SYRAX_BRAIN_PAUSE_S`
(180) set the bounds named above.

## 12. What is not built, and what is not measured

- **Escalation is not wired** into the end of a task yet; only the decision, the note and the metric exist.
- **Planning has no evidence**: no quality case tests it. A planning request keeps the owner's order.
- **Cost is not known** for any brain until the owner configures a price; the BRAIN panel has no field for it yet
  (it is set in the brain settings file or through the router's `update`).
- **Reliability and too-large failures are per brain, not per model**: a failover event names no model.
- **A call made outside a step** (a review, the BRAIN panel's test) is bounded by the call deadline but does not
  count toward the circuit, and its failure is not journaled.
- **Evidence for skills comes from quality runs only**; outcomes of real tasks are not fed back into the scores.
- **Routing picks the first brain only.** The failover chain after it is the owner's order, also for a local-only
  request.
- **An attached image is not known to the core**: `has_image` is always false until a caller passes it; only the
  request's words can ask for vision today.
- **The context limit of a brain is the configured one**; a model's real context window is not measured beyond the
  largest prompt it has answered.
