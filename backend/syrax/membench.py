"""A retrieval benchmark for memory (audit 2026-12-24): how often `recall` finds the fact that answers a question.

Why. Retrieval was not measured anywhere: the ranking was changed by feel (a raw count of shared words, then facts
near in meaning appended at the end) and nothing said whether a change found more or less. This module holds a fixed
fixture and reports three numbers for each ranking, so a change to `memory.ranked`, `memory.hybrid` or the embedding
model is compared with what was there before.

What. FACTS are about forty facts about an INVENTED person (no real private data), in English and Banglish, with near
duplicates and distractors that share common words ("the owner", "likes", "lives", "project"). QUERIES are labelled
with the fact(s) that answer them: plain questions, paraphrases that share no word with their fact, questions whose
only words in common with the distractors are function words, and Banglish questions. `run` loads the facts into a
store on a temporary journal (never the live one) and ranks every query three ways:

- baseline: the ranking before this audit, kept here as a tiny reference (`_baseline`: the raw count of shared words,
  newest first among equals). It is NOT used by SYRAX any more; it is the "before" of the comparison.
- words:    `memory.ranked` (rare words weigh more, function words nothing).
- hybrid:   `memory.hybrid`, the word ranking fused with a meaning ranking.

For each: hit@1 and hit@5 (the share of queries with an answering fact first, or in the first five) and MRR (the mean
of 1 / rank of the first answering fact, 0 when it is not in the first LIMIT).

The meaning ranking in tests comes from a FAKE embedder (`fake_scores`: hashed character trigrams of the words after
a small synonym map, SYNONYMS, defined beside the fixture). It is deterministic and needs no model, and it only
measures the FUSION LOGIC: that a fact a second ranking names is lifted to where it belongs. It says nothing about how
good the real embedding model is. `python -m syrax.membench --real` asks the real local model through meaning.py
instead (never run by the test suite; the vectors of the fixture are not written to any journal).

`python -m syrax.membench` prints the table; `--json` prints the numbers as JSON."""

from __future__ import annotations

import json
import math
import re
import zlib
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from syrax import meaning, memory

LIMIT = 15  # what `recall` returns: a fact ranked lower was not found

# (key, type, text). The person is invented; nothing here describes anybody real.
FACTS: Tuple[Tuple[str, str, str], ...] = (
    ("name", "fact", "The owner's name is Ilan Verro."),
    ("home", "fact", "The owner lives in Rajshahi near the river."),
    ("born", "fact", "The owner was born in Khulna."),
    ("job", "fact", "The owner works at Lumen Freight as a route planner."),
    ("wife", "fact", "The owner's wife Mira teaches chemistry at a college."),
    ("daughter", "fact", "The owner's daughter Tuli is in class four."),
    ("brother", "fact", "The owner's brother Sami lives in Toronto."),
    ("car", "fact", "The owner drives a red Suzuki hatchback."),
    ("tea", "preference", "The owner likes masala tea without sugar."),
    ("coffee", "preference", "The owner likes black coffee in the morning."),
    ("editor", "preference", "The owner's favourite editor is Helix."),
    ("colour", "preference", "The owner's favourite colour is teal."),
    ("food", "preference", "The owner's favourite food is beef tehari."),
    ("allergy", "fact", "The owner is allergic to peanuts."),
    ("rust", "fact", "The owner writes backend code in Rust."),
    ("laptop", "fact", "The owner's laptop is a ThinkPad running Fedora."),
    ("phone", "fact", "The owner's phone is a Pixel."),
    ("email_rule", "rule", "Never send email without asking the owner first."),
    ("bullets_rule", "rule", "Always answer the owner in short bullet points."),
    ("photos_rule", "rule", "Never delete the owner's photos."),
    ("badminton", "fact", "The owner plays badminton on Friday evenings."),
    ("cat", "fact", "The owner's cat is called Biscuit."),
    ("degree", "fact", "The owner studied statistics at university."),
    ("birthday", "fact", "The owner's birthday is the ninth of March."),
    ("bed", "fact", "The owner goes to bed around midnight."),
    ("run", "fact", "The owner wakes up at six for a run."),
    ("baba", "fact", 'The owner said: "amar baba ekjon doctor chilen"'),
    ("cha", "fact", 'The owner said: "ami protidin shokale cha khai"'),
    ("bari", "fact", 'The owner said: "amar gramer bari Bogura te"'),
    ("meye", "fact", 'The owner said: "amar chele nei, ekta meye ache"'),
    ("kestrel", "fact", "The owner's project Kestrel is a delivery tracking app."),
    ("marlin", "fact", "The owner's project Marlin is a bookkeeping tool for shops."),
    ("dentist", "fact", "The owner's dentist is Doctor Anwar in Shaheb Bazar."),
    ("bill", "fact", "The owner pays the electricity bill on the fifth of each month."),
    ("bank", "fact", "The owner's bank is Padma Mutual."),
    ("themes", "preference", "The owner prefers dark themes in every app."),
    ("trains", "preference", "The owner prefers trains over buses for long trips."),
    ("japanese", "fact", "The owner is learning Japanese on weekends."),
    ("mother", "fact", "The owner's mother lives in the village with his sister."),
    ("late", "observation", "The owner seems to work late on Thursdays."),
)

# (query, keys of the facts that answer it)
QUERIES: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    # plain questions: a word of the fact is in the question, and so are words of the distractors
    ("where does the owner live", ("home",)),
    ("what is the owner's name", ("name",)),
    ("where was the owner born", ("born",)),
    ("where does the owner work", ("job",)),
    ("what does the owner's wife do", ("wife",)),
    ("which class is the owner's daughter in", ("daughter",)),
    ("who lives in Toronto", ("brother",)),
    ("does the owner take sugar in tea", ("tea",)),
    ("how does the owner like coffee", ("coffee",)),
    ("favourite editor", ("editor",)),
    ("what is the owner's favorite color", ("colour",)),
    ("is the owner allergic to anything", ("allergy",)),
    ("what laptop does the owner have", ("laptop",)),
    ("which phone does the owner use", ("phone",)),
    ("may I send an email for the owner", ("email_rule",)),
    ("can the old photos be deleted", ("photos_rule",)),
    ("what sport does the owner play", ("badminton",)),
    ("what is the cat's name", ("cat",)),
    ("when is the owner's birthday", ("birthday",)),
    ("what is Kestrel", ("kestrel",)),
    ("which project is about bookkeeping", ("marlin",)),
    ("who is the owner's dentist", ("dentist",)),
    ("when is the electricity bill due", ("bill",)),
    ("which bank does the owner use", ("bank",)),
    ("does the owner want a light or dark theme", ("themes",)),
    ("which language is the owner learning", ("japanese",)),
    ("where does the owner's mother live", ("mother",)),
    ("what food does the owner love most", ("food",)),
    # paraphrases: no word of the fact is in the question; only function words are shared with anything
    ("what car does the owner have", ("car",)),
    ("what is the owner's job", ("job",)),
    ("which programming language does the owner use", ("rust",)),
    ("how should replies to the owner be formatted", ("bullets_rule",)),
    ("what did the owner study", ("degree",)),
    ("when does the owner go to sleep", ("bed",)),
    ("does the owner exercise in the morning", ("run",)),
    ("how does the owner like to travel long distances", ("trains",)),
    ("who is the owner married to", ("wife",)),
    ("what does the owner's father do", ("baba",)),
    # Banglish
    ("amar baba ki korten", ("baba",)),
    ("ami shokale ki khai", ("cha",)),
    ("amar gramer bari kothay", ("bari",)),
    ("amar koyta chele meye ache", ("meye",)),
    ("ami kothay thaki", ("home",)),
    ("amar priyo khabar ki", ("food",)),
)

# The fake embedder's whole knowledge of meaning: words it holds to be one idea. A real model needs no such list;
# this one lets a paraphrase be found without a model, so the fusion can be measured.
SYNONYMS: Dict[str, str] = {
    "car": "vehicle", "hatchback": "vehicle", "drive": "vehicle", "suzuki": "vehicle",
    "job": "work", "works": "work", "work": "work", "planner": "work",
    "programming": "coding", "code": "coding", "rust": "coding", "backend": "coding",
    "language": "tongue", "japanese": "tongue",
    "replies": "answer", "reply": "answer", "answer": "answer", "formatted": "bullet", "bullet": "bullet",
    "study": "studied", "studied": "studied", "university": "studied",
    "sleep": "bed", "bed": "bed", "exercise": "run", "run": "run",
    "travel": "trip", "trip": "trip", "distance": "trip", "train": "trip",
    "married": "wife", "wife": "wife", "father": "baba", "baba": "baba",
    "thaki": "live", "live": "live", "priyo": "favorite", "favorite": "favorite", "love": "favorite",
    "khabar": "food", "food": "food",
}
FAKE_DIM = 256
# The fake's own bar (its cosines are not the real model's: meaning.MIN_SIM was measured on nomic-embed-text)
FAKE_MIN_SIM = 0.30
FAKE_BELOW_BEST = 0.15

Scores = Callable[[str, List[dict]], Optional[List[float]]]


def _fake_vector(text: str) -> List[float]:
    vec = [0.0] * FAKE_DIM
    for word in sorted(memory._terms(text)):
        word = SYNONYMS.get(word, word)
        padded = f"#{word}#"
        for gram in [padded] + [padded[i:i + 3] for i in range(len(padded) - 2)]:
            vec[zlib.crc32(gram.encode("utf-8")) % FAKE_DIM] += 1.0  # crc32, not hash(): the same in every process
    return vec


def fake_scores(query: str, facts: List[dict]) -> List[float]:
    """The stand-in for `meaning.scores`: one cosine per fact from `_fake_vector`. Deterministic, no model."""
    q = _fake_vector(query)
    return [meaning._cos(q, _fake_vector(f.get("text", ""))) for f in facts]


def _baseline(query: str, facts: List[dict]) -> List[dict]:
    """REFERENCE ONLY: `MemoryStore.recall` as it ranked before 2026-12-24 (the count of shared words of three
    letters or more, the newer fact first among equals). Kept so the benchmark has its "before"."""
    q = memory._words(query)
    scored = [(len(q & memory._words(f["text"])), i, f) for i, f in enumerate(facts)]
    return [f for s, _, f in sorted(scored, key=lambda x: (-x[0], -x[1])) if s > 0][:LIMIT]


def load(store: memory.MemoryStore) -> Dict[str, str]:
    """Remember the fixture in `store`; {key: fact id}. Raises when the store merged two of them: every fact of the
    fixture must stay a row of its own, or the labels would point at nothing."""
    ids: Dict[str, str] = {}
    for key, kind, text in FACTS:
        store.remember(text, kind)
        found = [f["id"] for f in store.facts() if f["text"] == text]
        if not found:
            raise RuntimeError(f"membench: the fixture fact {key!r} was not stored as written")
        ids[key] = found[0]
    if len(set(ids.values())) != len(FACTS) or len(store.facts()) != len(FACTS):
        raise RuntimeError("membench: the store merged fixture facts; the fixture must stay one row per fact")
    return ids


def _measure(ranks: List[Optional[int]]) -> Dict[str, float]:
    n = max(1, len(ranks))
    return {"hit@1": round(sum(1 for r in ranks if r == 1) / n, 3),
            "hit@5": round(sum(1 for r in ranks if r is not None and r <= 5) / n, 3),
            "mrr": round(sum(1.0 / r for r in ranks if r is not None) / n, 3)}


def _rank_of(found: List[dict], want: set) -> Optional[int]:
    return next((r for r, f in enumerate(found[:LIMIT], 1) if f["id"] in want), None)


def run(store_factory: Callable[[], memory.MemoryStore], embed: Optional[Scores] = None) -> dict:
    """Load the fixture into `store_factory()` (a fresh, empty store on a temporary journal) and measure the three
    rankings. `embed(query, facts)` gives one similarity per fact, or None when its model cannot be asked (as
    `meaning.scores`); None here means the fake embedder. Returns {facts, queries, embedder, answered, rankings:
    {baseline|words|hybrid: {hit@1, hit@5, mrr}}, misses: {ranking: [queries not found in the first five]}}."""
    store = store_factory()
    ids = load(store)
    facts = store.facts()
    fake = embed is None
    min_sim, below = (FAKE_MIN_SIM, FAKE_BELOW_BEST) if fake else (meaning.MIN_SIM, meaning.MAX_BELOW_BEST)
    ranks: Dict[str, List[Optional[int]]] = {"baseline": [], "words": [], "hybrid": []}
    misses: Dict[str, List[str]] = {k: [] for k in ranks}
    answered = 0
    for query, keys in QUERIES:
        want = {ids[k] for k in keys}
        sims = fake_scores(query, facts) if fake else embed(query, facts)
        answered += sims is not None
        near = [facts[i]["id"] for i in meaning.near(sims, 5, min_sim, below)]
        found = {"baseline": _baseline(query, facts), "words": memory.ranked(query, facts)[:LIMIT],
                 "hybrid": memory.hybrid(query, facts, near, LIMIT)}
        for name, hits in found.items():
            rank = _rank_of(hits, want)
            ranks[name].append(rank)
            if rank is None or rank > 5:
                misses[name].append(query)
    return {"facts": len(facts), "queries": len(QUERIES), "embedder": "fake" if fake else "real", "answered": answered,
            "rankings": {name: _measure(r) for name, r in ranks.items()}, "misses": misses}


def temp_store(directory) -> memory.MemoryStore:
    """A MemoryStore on a journal of its own in `directory` (a temporary folder): the benchmark never opens the
    live journal."""
    from syrax.journal import Journal

    journal = Journal(Path(directory) / "membench.db", recover=False)
    store = memory.MemoryStore(Path(directory) / "memory.json", Path(directory) / "history.jsonl")
    store._journal = lambda: journal
    return store


def table(result: dict) -> str:
    """The result as the text `python -m syrax.membench` prints."""
    labels = {"baseline": "baseline (shared-word count, before)", "words": "words (IDF, stop words)",
              "hybrid": f"hybrid (words + {result['embedder']} embedder, RRF)"}
    lines = [f"memory retrieval benchmark: {result['facts']} facts, {result['queries']} queries, first {LIMIT} counted",
             f"{'ranking':<42} {'hit@1':>6} {'hit@5':>6} {'MRR':>6}"]
    for name, m in result["rankings"].items():
        lines.append(f"{labels[name]:<42} {m['hit@1']:>6.3f} {m['hit@5']:>6.3f} {m['mrr']:>6.3f}")
    if result["embedder"] == "real" and result["answered"] < result["queries"]:
        lines.append(f"the embedding model answered {result['answered']} of {result['queries']} queries: "
                     "where it did not, hybrid is the word ranking")
    if result["embedder"] == "fake":
        lines.append("the fake embedder measures the fusion logic only, not the real model (--real asks the local model)")
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    import argparse
    import tempfile

    p = argparse.ArgumentParser(prog="python -m syrax.membench", description="SYRAX memory retrieval benchmark")
    p.add_argument("--real", action="store_true", help="ask the real local embedding model (meaning.py) instead of the fake")
    p.add_argument("--json", action="store_true", help="print the numbers as JSON")
    p.add_argument("--misses", action="store_true", help="also list the queries each ranking did not find in the first five")
    a = p.parse_args(argv)
    with tempfile.TemporaryDirectory(prefix="syrax-membench-") as tmp:
        result = run(lambda: temp_store(tmp), embed=(lambda q, facts: meaning.scores(q, facts)) if a.real else None)
    if a.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0
    print(table(result))
    if a.misses:
        for name, qs in result["misses"].items():
            print(f"\n{name}: not in the first five ({len(qs)})" + "".join(f"\n- {q}" for q in qs))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
