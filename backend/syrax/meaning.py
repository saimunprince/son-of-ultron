"""Recall by meaning (audit 2026-12-15): remembered facts ranked by what they mean, not only by shared words.

Why. `recall` scored a fact by the words it shares with the query: "favourite editor" never found "The human writes
code in VS Code". A small embedding model already runs on this machine (Ollama, `nomic-embed-text`): the query and
the facts become vectors and the nearest facts are added to the word hits.

Everything stays local: the only address contacted is the local Ollama (SYRAX_OLLAMA_URL's host). When Ollama or
the model is absent the search by meaning is silently skipped and recall works by words as before.
`SYRAX_MEANING=0` switches it off; `SYRAX_EMBED_MODEL` names another model. The caller runs `rank` and `scores` in a
worker thread (RecallTool does).

Where the vectors live (audit 2026-12-24). They were kept in this process only, so every restart embedded the whole
memory again on the first recall. The first level is still `_CACHE`; the second is the journal database, table
`knowledge_vectors`, for the vectors of remembered facts only (`scores`, through the journal handed in). No new file
appears: a vector describes a private fact, and the fact itself already lives in that database (mode 0600, in the
git-ignored config folder), so the vector is exactly as private there as the text it was made from. A vector is
stored under `doc_hash` of the fact's text and the model's name: another `SYRAX_EMBED_MODEL` never reads the old
ones. `forget` deletes the vectors of what it forgets, and `Journal.prune_knowledge_vectors` those whose text is
gone. A query's vector is never stored (the owner's questions are private and without end), and neither are the
passages of the notes vault (notes.py calls `embed` without a store). A journal that is read-only here (a second
process) is read but not written.

`SYRAX_MEANING_STORE=0` keeps the vectors in the process only, as before."""

from __future__ import annotations

import hashlib
import json
import math
import os
import urllib.request
from typing import Dict, List, Optional

MODEL = os.getenv("SYRAX_EMBED_MODEL", "nomic-embed-text")
TIMEOUT_S = 8.0
# Measured live 2026-12-15 (nomic-embed-text, six facts, nine questions): unrelated pairs score 0.37-0.54, the fact
# a question is about 0.57-0.75. The model separates them by little, so the bar is high and only the best counts.
MIN_SIM = 0.55        # a fact below this is not about the query
MAX_BELOW_BEST = 0.05  # ... nor one this far under the best hit
MAX_CACHE = 5000      # vectors held in the process; past it the oldest go (it was: all of them, at once)
_CACHE: Dict[str, List[float]] = {}


def stored() -> bool:
    return os.getenv("SYRAX_MEANING_STORE", "1") != "0"


def doc_hash(text: str) -> str:
    """The key a fact's vector is stored under (with the model's name): sha256 of the fact's own text.
    journal.forget_knowledge_sync and prune_knowledge_vectors compute the same from the claim (journal._vector_hash)."""
    return hashlib.sha256(str(text or "").encode("utf-8")).hexdigest()


def _keep(key: str, vec: List[float]) -> None:
    _CACHE.pop(key, None)
    _CACHE[key] = vec
    while len(_CACHE) > MAX_CACHE:  # a dict keeps insertion order: the first key is the oldest
        del _CACHE[next(iter(_CACHE))]


def enabled() -> bool:
    return os.getenv("SYRAX_MEANING", "1") != "0"


def _url() -> str:
    base = os.getenv("SYRAX_OLLAMA_URL", "http://127.0.0.1:11434/v1").rstrip("/")
    return (base[:-3] if base.endswith("/v1") else base) + "/api/embed"


def _real_post(texts: List[str]) -> Optional[List[List[float]]]:
    # Audit 2026-12-24: the texts are the owner's facts. "The local model only" held only while SYRAX_OLLAMA_URL
    # named this machine; an Ollama elsewhere is not sent them unless the owner vouches for it
    # (SYRAX_OLLAMA_TRUSTED=1, the same rule as autofacts and the privacy screen). None means "cannot be asked":
    # retrieval falls back to words.
    from syrax import privatename

    if not privatename.on_this_computer(os.getenv("SYRAX_OLLAMA_URL", "http://127.0.0.1:11434/v1")):
        return None
    req = urllib.request.Request(_url(), data=json.dumps({"model": MODEL, "input": texts}).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:  # the local model only
        return json.loads(r.read().decode("utf-8")).get("embeddings")


_post = _real_post  # a test replaces this; the suite itself never calls a model


def embed(texts: List[str], store=None, documents: Optional[List[Optional[str]]] = None) -> Optional[List[List[float]]]:
    """One vector per text, or None when the local model cannot be asked. Known texts come from the cache; with
    `store` (the journal) the texts that have a `documents` entry (the bare fact text of texts[i], None for a
    query) are also looked up there before the model is asked, and written there after it answered."""
    if not enabled() or (_post is _real_post and os.environ.get("PYTEST_CURRENT_TEST")):
        return None
    keys = [hashlib.sha256(f"{MODEL}\n{t}".encode("utf-8")).hexdigest() for t in texts]
    docs = {}  # cache key -> doc_hash, for the texts that may be stored
    if store is not None and documents and stored():
        docs = {k: doc_hash(d) for k, d in zip(keys, documents) if d is not None}
    wanted = {h: k for k, h in docs.items() if k not in _CACHE}
    if wanted:
        try:
            for h, vec in store.knowledge_vectors_get(list(wanted), MODEL).items():
                if h in wanted and vec:
                    _keep(wanted[h], vec)
        except Exception:  # the store is a saving, never a reason for recall to fail
            pass
    missing = [(k, t) for k, t in dict(zip(keys, texts)).items() if k not in _CACHE]
    got: List[List[float]] = []
    if missing:
        try:
            got = _post([t for _, t in missing])
        except Exception:
            return None
        if not got or len(got) != len(missing):
            return None
    fresh = {k: v for (k, _), v in zip(missing, got)}
    if docs and fresh:
        try:
            store.knowledge_vectors_put([(docs[k], v) for k, v in fresh.items() if k in docs], MODEL)
        except Exception:
            pass
    # a request larger than the cache must still be answered: read from both, then keep
    out = [fresh[k] if k in fresh else _CACHE[k] for k in keys]
    for k, v in fresh.items():
        _keep(k, v)
    return out


def _cos(a: List[float], b: List[float]) -> float:
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(y * y for y in b))
    return sum(x * y for x, y in zip(a, b)) / (na * nb) if na and nb else 0.0


def rank(query: str, facts: List[dict], limit: int = 5) -> List[dict]:
    """The facts nearest in meaning to `query`, best first ([] when the model cannot be asked or nothing is near)."""
    if not query.strip() or not facts:
        return []
    vecs = embed([f"search_query: {query.strip()}"] + [f"search_document: {f.get('text', '')}" for f in facts])
    if not vecs:
        return []
    scored = sorted(((_cos(vecs[0], v), i) for i, v in enumerate(vecs[1:])), reverse=True)
    best = scored[0][0]
    return [facts[i] for s, i in scored if s >= MIN_SIM and s >= best - MAX_BELOW_BEST][:limit]


def scores(query: str, facts: List[dict], store=None) -> Optional[List[float]]:
    """The cosine of `query` with every fact, in the order of `facts` (audit 2026-12-24: what `memory.hybrid` fuses
    with the word ranking); None when the model cannot be asked. `store` is the journal: the facts' vectors are
    read from it and kept in it, the query's never."""
    if not query.strip() or not facts:
        return None
    texts = [str(f.get("text", "")) for f in facts]
    vecs = embed([f"search_query: {query.strip()}"] + [f"search_document: {t}" for t in texts], store, [None] + texts)
    if not vecs:
        return None
    return [_cos(vecs[0], v) for v in vecs[1:]]


def near(sims: Optional[List[float]], limit: int = 5, min_sim: float = MIN_SIM, below_best: float = MAX_BELOW_BEST) -> List[int]:
    """The positions `rank` would keep, best first: at least `min_sim`, and within `below_best` of the best one."""
    if not sims:
        return []
    order = sorted(range(len(sims)), key=lambda i: (-sims[i], i))
    best = sims[order[0]]
    return [i for i in order if sims[i] >= min_sim and sims[i] >= best - below_best][:limit]
