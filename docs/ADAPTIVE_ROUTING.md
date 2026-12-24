# Adaptive brain routing

How SYRAX picks which model ("brain") answers a task, what it does when one fails, and how the choice is
measured. This page describes what runs today (2026-12-24). The router itself is `brains.py`; the choice per task
is made in `core._route` with `routing.py` and `complexity.py`.

## 1. The order

The owner sets the order of the brains in the BRAIN panel. That order stands unless one of three rules below has
evidence or a reason to put another brain first. Every decision is journaled as `brain.routed` with its rule.

| Rule | When | What it does |
|---|---|---|
| Measured choice | Graded quality runs show one brain clearly better at this kind of task: both brains have at least 5 graded tasks of the kind and the gap is at least 0.15. | That brain is tried first for the kind (`chat`, `research`, `code`, `desktop`, `other`). |
| Quota saver | SYRAX's own background work, or a conversation request that is small talk or has the `simple` budget. | A lighter brain is tried first, so the best brain's free quota is kept for work the owner waits on. |
| Own code | A task that changes SYRAX's own code. | The owner's brain for that work. |
| Default | Everything else. | The owner's order. |

**Changed on 2026-12-24.** The quota saver no longer takes a request that continues an earlier one ("yes, go
ahead", "fix it") or asks for an action; those keep the owner's best brain. The `simple` budget no longer catches
questions about the present, requests for a long answer, questions about the owner's own machine, or short
instructions that change something.

## 2. When a brain fails

- **Fallback.** Brains are tried in order; one in cooldown is skipped. Each failover is journaled
  (`brain.failover`) with its reason.
- **Cooldowns.** A rate limit or a server error rests the brain for a short time; an authentication or payment
  error (401, 402, 403) for an hour.
- **Model pool.** A provider with several models and separate quotas moves to its next model when one is spent.
- **Step deadline.** One step, every brain and every wait included, is bounded (`SYRAX_STEP_DEADLINE_S`, 600 s).
- **Request size.** Providers with a small request limit get a lean request (fewer tool descriptions, compact
  manuals).
- **No brain left.** The task fails with the class `brain`; it is not retried in a loop.

## 3. A second brain as reviewer

A change to SYRAX's own code, and a new skill, are reviewed by a second brain of a different model family before
they are released. When no independent brain can be asked, the change is held, not released.

## 4. Privacy on the way out

The owner's names (listed in the secrets folder) are replaced by stand-ins on the way to a brain that is not on
this computer and put back in the answer (`privatename.py`). Keys are masked in everything that is shown or
journaled (`redact.py`).

## 5. How routing is measured

`routing.accuracy(journal)` joins each routed task of the last 30 days (at most 500) to how it ended and to the
brain that really answered it. Per rule it gives:

- how many tasks were routed;
- **held**: how often the routed brain gave most of the task's answers (it did not fail over);
- the success rate, and where SYRAX's own work was judged, how many tasks were proven.

Two ledger metrics read it (`docs/RISE.md`): `routing_held` and `routing_success`. The second also gives the
success rate of unrouted tasks. Routed and unrouted tasks are different work, so the comparison is context, not a
verdict.

Also in the ledger: `simple_overrun`, the share of `simple`-budgeted requests that ended PARTIAL or FAILED.

## 6. What is not built

All of these need changes in `brains.py`, which waits for the owner's approval:

- **No capability profile per model**: tool use, coding, context window and cost are not recorded as data.
- **Latency and error rate do not change the order**; they are shown only. Health is lost at a restart.
- **No escalation**: a low-certainty answer is not asked again of a stronger brain.
- **Tokens and cost per task are not journaled.**
- **"Hard" requests get no stronger brain.**
- Evidence for the measured choice comes from quality runs only; outcomes of real tasks are not fed back.
