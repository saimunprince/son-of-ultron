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

`prompt_block(query=...)` can choose the facts by relevance to the request. The agent does not pass a query yet
(that needs a change in `agent.py`).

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
- **Open:** the memory block is also built into the prompts of SYRAX's own work and of quality runs.

## 7. How well it works: `membench.py`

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
