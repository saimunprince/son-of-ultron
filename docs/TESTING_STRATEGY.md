# Testing strategy

What is tested, how, and what a green result does and does not prove. This page describes the state on
2026-12-24.

## 1. The layers

| Layer | What it is | How to run | What it proves |
|---|---|---|---|
| Unit and integration tests | About 3,900 tests in `backend/syrax/test_*.py`, beside the code. Most use a real temporary journal and a fake brain; none calls a model or the network. | `cd backend && .venv/bin/python -m pytest syrax -q` (about 7 minutes) | The code does what each test states, with a scripted brain. |
| UI tests | 121 tests in `frontend/**/*.test.ts`, plus the type check and lint. | `cd frontend && npm test && npx tsc --noEmit && npm run lint` | The client's logic: reconnect, liveness, message handling. Not the rendered page. |
| The release gate | Compile, all tests, type check, lint, UI tests, UI build, a scan of the diff, a performance check. | `python3 syrax.py --gate` | A change is fit to merge. Every merge and every change SYRAX makes to itself must pass it. |
| Quality run | 70 real requests through the real agent and real brains, each graded by code. | QUALITY in the UI | The whole system answers real requests. The only layer that measures intelligence. |
| Stress rounds | Hand-written hard tasks sent to the live system, results read by a person. | `syrax-tools/stress.py` | Behaviour under unusual requests, including a planted instruction. |
| Host checks | A scripted check of a computer: tools, desktop, browser, voice. | `python3 syrax.py --hostcheck` | SYRAX works on that computer. This is the evidence for a platform claim. |
| CI | Backend tests, UI tests, lint and the type check on GitHub. | Manual, and on pull requests | The suite passes off the owner's computer. |

## 2. What the suites cover

- **Security:** the permission gate per level and task kind, reach of SYRAX's own work, the secrets folder,
  taint and the carry-out rule, private addresses, key masking, endpoint authentication, protected judge files,
  weakening of the guard. Three injection cases run in the quality run.
- **Reliability:** a matrix of kills at each point of a task (`test_journal.py`), recovery and resume, sends
  after a crash, a call completed after the last saved point, abandoned workers, a slow client, shutdown, the
  step deadline, brain outages and failover.
- **Data:** journal transitions, the hash chain, schema upgrade from an older file, refusal of a newer file,
  query plans of the two heaviest queries, backup, restore and the restore rehearsal.
- **Intelligence, in code:** tables of requests with the expected reading: 40 for the intent record, 30 for the
  budget level; memory typing and grounding; plan progress; calibration; claims against evidence.
- **Installation truth:** declared packages match imports; `setup.py` matches the requirement files; the lock
  file names every declared package.

## 3. Benchmarks that keep a history

| Benchmark | Measures | Baseline | Kept in |
|---|---|---|---|
| Quality run | Share of 70 graded requests passed | #63: 88.6 % (2026-12-15) | `quality_runs` in the journal |
| Memory retrieval (`membench.py`) | hit@1, hit@5, MRR on 44 labelled queries | 0.561 MRR before, 0.723 after (words); 0.845 with the local model | Pinned by `test_membench.py` |
| Performance (`bench.py`) | Latency of journal and core operations, with a noise floor | Kept per run | `benchmarks` in the journal |
| Code tasks (`codebench.py`) | Small coding tasks solved | Kept per run | The journal |
| The ledger (`docs/RISE.md`) | About 50 measures from the journal over time | Regenerated weekly | `docs/RISE.md` |

A quality run counts a case as INFRA, not FAIL, when no brain could be reached, so an outage does not read as a
loss of ability.

## 4. Rules

- **A test is never weakened or removed to get a green gate.** SYRAX itself cannot change the meaning of an
  existing test.
- **A fix comes with a test that fails without it.**
- **Tests never call a model or the network.** What needs a real brain belongs in the quality run.
- **A number is reported with its conditions**: which commit, which brains, how many cases.
- **A platform is called supported only with a host check from that platform.**

## 5. What a green gate does not prove

- **It does not prove the answers are good.** Tests use a scripted brain. Only a quality run measures that, and
  it depends on which brains have quota that day.
- **It does not prove the UI looks or behaves right in a browser.** There is no browser test of the rendered page.
- **It does not prove Windows or macOS.**
- **It does not prove the desktop, phone, camera, mail, calendar, Telegram or GitHub tools against the real
  thing.** Mail, calendar, Telegram and GitHub have never run against their real services (they wait for the
  owner's files).
- **There is no load test.** One owner, one task at a time.
- **The memory benchmark's fixture is invented**; it measures the ranking, not real use.
