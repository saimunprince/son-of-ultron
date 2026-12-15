"""Recall by meaning (audit 2026-12-15): remembered facts ranked by what they mean, not only by shared words.

Why. `recall` scored a fact by the words it shares with the query: "favourite editor" never found "The human writes
code in VS Code". A small embedding model already runs on this machine (Ollama, `nomic-embed-text`): the query and
the facts become vectors and the nearest facts are added to the word hits.

Everything stays local: the only address contacted is the local Ollama (SYRAX_OLLAMA_URL's host). Vectors are kept
in this process's memory only (no file: they describe private facts). When Ollama or the model is absent the search
by meaning is silently skipped and recall works by words as before. `SYRAX_MEANING=0` switches it off;
`SYRAX_EMBED_MODEL` names another model. The caller runs `rank` in a worker thread (RecallTool does)."""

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
MAX_CACHE = 5000
_CACHE: Dict[str, List[float]] = {}


def enabled() -> bool:
    return os.getenv("SYRAX_MEANING", "1") != "0"


def _url() -> str:
    base = os.getenv("SYRAX_OLLAMA_URL", "http://127.0.0.1:11434/v1").rstrip("/")
    return (base[:-3] if base.endswith("/v1") else base) + "/api/embed"


def _real_post(texts: List[str]) -> Optional[List[List[float]]]:
    req = urllib.request.Request(_url(), data=json.dumps({"model": MODEL, "input": texts}).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:  # the local model only
        return json.loads(r.read().decode("utf-8")).get("embeddings")


_post = _real_post  # a test replaces this; the suite itself never calls a model


def embed(texts: List[str]) -> Optional[List[List[float]]]:
    """One vector per text, or None when the local model cannot be asked. Known texts come from the cache."""
    if not enabled() or (_post is _real_post and os.environ.get("PYTEST_CURRENT_TEST")):
        return None
    keys = [hashlib.sha256(f"{MODEL}\n{t}".encode("utf-8")).hexdigest() for t in texts]
    missing = [(k, t) for k, t in dict(zip(keys, texts)).items() if k not in _CACHE]
    if missing:
        try:
            got = _post([t for _, t in missing])
        except Exception:
            return None
        if not got or len(got) != len(missing):
            return None
        if len(_CACHE) + len(missing) > MAX_CACHE:
            _CACHE.clear()
        for (k, _), v in zip(missing, got):
            _CACHE[k] = v
    return [_CACHE[k] for k in keys]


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
