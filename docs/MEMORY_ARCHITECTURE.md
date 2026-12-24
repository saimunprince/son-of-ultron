# Memory architecture

What SYRAX remembers, where it is kept, how it is found again and how well. This page describes what runs today
(2026-12-24). Everything is stored in one SQLite file, the journal (`journal.db`, mode 0600, on this computer).

## 1. Kinds of memory

| Kind | What it is | Where | How it is read back |
|---|---|---|---|
| Working | The running task's messages and state. | In the process; saved in `checkpoints` after every step. | Restored on resume. |
| Episodic | Every task, event and answer. | `tasks`, `events`. | The last few exchanges go into each prompt; `recall past=true` searches earlier conversations (`pastsearch.py`, full-text). |
| Semantic | Facts about the owner, and knowledge from research with its source. | `knowledge`. | `recall` (the owner's facts), `know` (research and conclusions). |
| Procedural | Skills that passed their tests; the lesson of each attempt at an objective. | `skills`; objective progress. | Skills are tools; lessons go into the brief of SYRAX's own work. |
| Project | Not built. Knowledge has no project key. | — | — |

## 2. Where a fact comes from

Each fact about the owner carries a type, a confidence and a basis.

| Source | Type | Confidence | Basis |
|---|---|---|---|
| The owner said it and asked to keep it (`remember`) | fact, preference or rule | 1.0 | human said |
| Taken automatically from the owner's own words (`autofacts.py`; kept only with a verbatim first-person quote) | fact or preference | 0.8 | human's own words, not an explicit remember |
| The owner rewrote it in the memory panel | as before | 1.0 | corrected by the human |
| SYRAX noticed it; the owner never said it | observation | 0.5 | observed or inferred |
| Research | web excerpt or conclusion | from the evidence | the URL and the passage |

**An inference never becomes the owner's word.** A text that is not grounded in what the owner said this task is
stored as an observation. The word "remember" vouches only for the words that follow it: "remember to buy sugar"
does not make "the human is diabetic" a fact. An observation never overwrites what the owner said.

**Known limit.** A Banglish or Bengali "remember" phrase still vouches for any text, because the stored sentence
is English and cannot be compared with those words.

## 3. Keeping it consistent

- **Duplicates.** A new fact that shares more than 80 % of its words with an old one, or has the same subject,
  updates the old row.
- **One value, one row.** Two statements about a single-valued thing are one row: "lives in Dhaka", then "lives in
  Chittagong". The newer replaces the older, which is kept as a SUPERSEDED row. The list of such forms is narrow on
  purpose (lives in, works at, is called, was born, age, prefers A over B). "Likes tea" and "likes coffee" both stay.
- **Contradictions between conclusions** from research are marked DISPUTED (`consolidate.py`).
- **Corrections** keep the old text as a SUPERSEDED row.
- **Secrets are refused.** A text that looks like a password, key or token is never stored.
- **Expiry.** An observation not confirmed or used for 30 days leaves the prompt; it can still be recalled.
  Nothing is deleted automatically.

## 4. What goes into every prompt

`MemoryStore.prompt_block()`:

- every rule and every preference the owner set (the newest 40 of each when there are more);
- then up to 60 facts, newest first;
- then observations in the room that is left;
- at most 12,000 characters in all. Rules are written first, so they are the last to be cut.

The agent passes the request (`prompt_block(query=..., kind=...)`), so the facts are chosen by their relevance to
it (words only, no model). For SYRAX's own work and for quality runs (`kind` autonomous, eval, background) the
block holds no fact, no observation and no earlier conversation at all: only the rules and preferences a cloud
brain may read. What a brain actually receives of the block is decided per request: see section 7.

## 5. Finding a fact: `recall`

1. **Words.** Each word the query shares with a fact counts by how rare it is among the facts (IDF). Function
   words of English and Banglish count for nothing. Ties go to the newer fact, then the surer one.
2. **Meaning.** The query and the facts become vectors with the local embedding model (Ollama,
   `nomic-embed-text`). Facts above a similarity bar count as near.
3. **Fusion.** Both rankings are fused by reciprocal rank fusion, so a fact both name comes first.
4. A fact that is read back counts as used.

Without the local model, the result is the word ranking alone.

**Vectors are kept.** A fact's vector is stored in the journal database (`knowledge_vectors`), so a restart does
not embed the whole memory again. Query vectors are never stored. Forgetting a fact removes its vector; the daily
maintenance removes vectors of texts no fact holds any more. `SYRAX_MEANING=0` switches meaning off;
`SYRAX_MEANING_STORE=0` keeps vectors in memory only.

## 6. Isolation

- A quality run's rows are tagged and hidden from the owner's memory; `recall` and `know` return them only to a
  task of the same kind.
- `forget` is refused for SYRAX's own work and for quality runs.
- The notes search reads the owner's folders only on the owner's request.
- The prompts of SYRAX's own work and of quality runs carry nothing of the owner's life (section 4).

## 7. What may leave this computer

The owner's rule: private memory does not reach cloud providers by default. The brain is chosen per request
inside the router, and a local first choice can fail over to a cloud brain in the middle of a task, so the rule is
enforced where the request is sent, not where the prompt is built.

**Classification** (`memory.reach_of`, pure code). Every row has a `reach`, shown in the memory panel's data as
`reach`, `reach_why` and `reach_set`:

| Row | Reach | Why |
|---|---|---|
| rule, preference | `cloud` | It says how SYRAX must behave; whichever brain answers needs it. |
| rule or preference whose words are in a sensitive category | `local` | "a rule about health", ... |
| fact, observation | `local` | It is about the owner's life. The reason is the category, or "a fact about the owner". |
| any row tagged `reach:cloud` | `cloud` | The owner released that row. |
| any row tagged `reach:local` | `local` | The owner pinned it. |
| a quality run's own row | `cloud` | A test fixture; the case must read it back. |

Sensitive categories (`memory.SENSITIVE`, English and Banglish words, one table): health; money; address and
location; contact and identity numbers (email, phone, account, national id, passport, tax); family and
relationships; religion, politics and sexuality; date of birth and age; employer and legal matters; anything that
looks like a secret. The words are narrow on purpose: a rule that is wrongly withheld is a rule a cloud brain
cannot follow.

**Marking** (`privacy.mark`). The prompt block, `recall`, `recall past=true` and `notes` name each private piece
to `privacy.py`. The text itself is not changed: tools, the journal, the screen and the voice work with the plain
text, and no marker exists anywhere that would have to be removed. Private are: every `local` row; each earlier
conversation in the block and each hit of the search over past conversations (as a whole exchange); everything
the notes tool reads, file names included. The reply-style block is derived from how the owner writes and is not
private.

**Enforcement** (`privacy.install`, wraps the router's one provider call beside `privatename.py`). A brain on this
computer gets the request as it is. Any other brain gets a copy in which every marked text is replaced by
`[private memory kept on this computer: <reason>]`: in the system prompt, in every message (plain and
multi-part), in tool results, and in the arguments of earlier tool calls. Because the whole request is screened,
a private row that the local brain repeated in an answer or wrote into a tool call is also kept from the cloud
brain that takes the next step. An email address or a long number inside a private row is kept by itself too.
"On this computer" means a provider of the local tier at this machine's own address; an Ollama on another
machine is treated as a cloud brain unless `SYRAX_OLLAMA_TRUSTED=1`.

**The switch.** `SYRAX_MEMORY_CLOUD`, read on every request:

| Value | Effect |
|---|---|
| `strict` (default) | The table above. |
| `all` | Nothing is withheld (how it was before 2026-12-24). |
| `none` | No remembered row goes to a cloud brain, not even a rule. |

**Consent.**

- One row, for good: `MemoryStore.set_reach(id, "cloud" | "local")`, journaled as `knowledge.updated` with the
  change. `remember` takes `share`, honoured only when the owner's own words in that request allow it ("you can
  share this with cloud models", "eta cloud e pathate paro"); the model alone can never release a row.
- One task: when the request itself allows the cloud model ("use the cloud model, it's fine", "cloud e pathao"),
  the private rows that fit the request (word ranking, ten at most) are sent for that task only. Nothing is
  stored. Journaled as `privacy.consent` with the row ids. A sentence that also refuses ("do not", "na") is no
  permission.

**Fallback.** A cloud brain that meets a stand-in is told (in its instructions) never to guess, to say that the
answer is in private memory that is not sent to cloud models, and to name the two ways on: ask again with the
local brain, or release that memory. For a withheld rule it asks the owner before acting on what the reason
names. `privacy.needs_local(request_text, store)` tells which requests a cloud brain cannot answer (the request
asks what SYRAX knows about the owner, or its words fit a `local` row), so the routing can ask the local brain
first.

**Record.** `privacy.masked`, once per task, the first time something is withheld: the provider and the number of
pieces per reason. Never the text.

**Limits.**

- The owner's own request is sent as typed to the brain that answers. So are the earlier messages of the current
  conversation, except where they repeat a private row word for word.
- A private text is found by its words in order (any case, spacing and punctuation). A paraphrase by a brain is
  not found; only email addresses and long numbers survive a paraphrase.
- Images and screenshots are not read.
- `privacy.masked` counts the first withheld request of a task, not every later one.
- The background lane's router is not wrapped (its prompts hold no memory and it has no memory tool).
- Tools that read the journal (`journal_query`, `data_query`, `self_inspect`) can return earlier requests and
  answers; remembered rows inside them are screened, the rest of that text is not.
- What tools send out on the owner's request (a web search, online speech recognition, the online voice,
  Telegram) is outside this rule.

Tests: `test_privacy.py` builds the real router with a transport that keeps each request body, and asserts on
what a cloud and a local provider would receive, failover in both directions included.

## 8. How well it works: `membench.py`

A reproducible benchmark: 40 facts about an invented person and 44 labelled queries, in English and Banglish,
with paraphrases that share no word with the fact and distractors that share common words.

```
python -m syrax.membench          # a deterministic stand-in for the model
python -m syrax.membench --real   # the local embedding model
```

Measured on 2026-12-24:

| Ranking | hit@1 | hit@5 | MRR |
|---|---|---|---|
| Before (count of shared words) | 0.545 | 0.568 | 0.561 |
| Words (rare words weigh more, no function words) | 0.705 | 0.750 | 0.723 |
| Words + the local embedding model, fused | 0.795 | 0.909 | 0.845 |

The first two rows are pinned by a test. The third depends on the installed model and is not.

**What this does not show.** The fixture is invented. No measurement of retrieval on the owner's real memory, or
of whether a recalled fact improved an answer, exists yet.
