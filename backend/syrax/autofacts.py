"""Lasting facts taken from what the human says, without being asked (2026-12-15).

Why. Memory grew only when the brain chose to call `remember`. "I moved to Dhaka last month, can you find me a
dentist there?" was answered and the move was forgotten. After each conversation request, in the background, a
small model on this machine reads the human's own words and names the lasting facts in them. Idea from OpenUltron's
memory extractor (Apache-2.0); this code is SYRAX's own.

Private and free. Only the local model (Ollama) is asked, never a cloud brain: the words stay on the machine and no
quota is spent. When Ollama is not running, nothing happens.

What may become a memory.
- Only the human's own words of a conversation request are read: never a tool's output, a web page or SYRAX's answer,
  so text from outside cannot plant a memory. Own work and quality cases are never read.
- A request is read only when it speaks in the first person (I, my, me, amar, ami ...), is not a secret (memory's own
  rule), and is not an instant request.
- The model must point at the words: a fact is kept only with a quote that stands letter for letter in the message
  and is in the first person (`own_words`). So a pasted text about somebody else, or a sentence the model made up,
  is not kept. When the model's English sentence is made of the human's words it is stored; when it is not (Banglish,
  which a small model reads wrongly) the human's own words are stored as they wrote them ('The owner said: "..."').
- At most MAX_PER_REQUEST per request and MAX_PER_DAY a day; a duplicate updates the row it matches
  (`MemoryStore.remember`). Each row's basis says it was taken automatically, and the UI is told what was kept
  ("Noted: ..."), so the owner can correct or delete it in the memory panel. Every run is journaled (`memory.auto`).
- Audit 2026-12-24: such a row was stored at confidence 1.0 with the basis "human said (remember tool)", as if the
  human had asked for it. It is their words, but a small model chose the sentence and nobody asked: `remember` now
  files a `via` row at memory.AUTO_CONFIDENCE (0.8) with the basis memory.AUTO_BASIS, so an explicit `remember`
  outweighs it, and it never pulls a row the human stated explicitly down to its own weight.

`SYRAX_AUTO_MEMORY=0` switches it off. The model call is injectable; the test suite never calls a model."""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
import urllib.request
from typing import Any, Callable, Dict, List, Optional

from app.logger import logger
from syrax import memory, redact

MAX_PER_REQUEST = 3
MAX_PER_DAY = 25
MAX_SAID = 1500
MIN_WORDS = 4
MIN_QUOTE_WORDS = 3
TIMEOUT_S = 90.0
VIA = "taken automatically from the human's words (autofacts)"
DAY_KEY = "autofacts.day"
_FIRST_PERSON = re.compile(r"(?<![\w'])(i|i'm|i've|i'd|i'll|im|my|me|mine|myself|we|our|ami|amar|amake|amader|amra|amr)(?![\w])"
                           r"|আমি|আমার|আমাকে|আমাদের|আমরা", re.I)
_TASKY = re.compile(r"^(?:please\s+)?(?:can|could|would|will)\s+you\b|^(?:what|who|when|where|why|how|which|is|are|do|does|did)\b", re.I)
_ABOUT_SELF = re.compile(r"\b(i am|i'm|im|i have|i've|i live|i work|i like|i love|i hate|i prefer|i use|i moved|i was|i study|i own|i need you to always|"
                         r"my \w+ (?:is|are|was|lives|works|likes)|call me|ami|amar|amr)\b|আমি|আমার", re.I)
SYSTEM = (
    "You read one message a person sent to their assistant and list the lasting facts the person states about "
    "themselves in it: who they are, where they live, family, work, projects, what they own, what they like or "
    "dislike, habits, and standing instructions for the assistant. A message is often a request that also tells "
    "something about the person along the way: list that, and ignore the request itself. Ignore questions, moods, "
    "plans for today, opinions about the world and things they only ask about. Never guess or add anything the "
    "message does not say. The message may be in English, Bengali or Banglish. Write each fact as one short English "
    "sentence starting with 'The owner', keeping the person's own words and names. type is 'preference' for likes "
    "and dislikes, 'rule' for standing instructions to the assistant, else 'fact'. quote is the exact words of the "
    "message the fact comes from, copied letter for letter. Answer with JSON only.\n"
    "Examples:\n"
    "Message: I just got a golden retriever called Bruno, what food is safe for puppies?\n"
    '{"facts": [{"text": "The owner has a golden retriever called Bruno.", "type": "fact", "quote": "I just got a golden retriever called Bruno"}]}\n'
    "Message: what is the weather like in my city today\n"
    '{"facts": []}\n'
    "Message: amar chele Rafi class five e pore, or jonno ekta math quiz banao\n"
    '{"facts": [{"text": "The owner\'s son Rafi is in class five.", "type": "fact", "quote": "amar chele Rafi class five e pore"}]}\n'
    "Message: rename my files and never use emojis when you answer me\n"
    '{"facts": [{"text": "The owner wants answers without emojis.", "type": "rule", "quote": "never use emojis when you answer me"}]}'
)
Ask = Callable[[str], Optional[str]]


def enabled() -> bool:
    return os.getenv("SYRAX_AUTO_MEMORY", "1") != "0"


def worth_reading(said: str) -> bool:
    """A cheap gate before any model is asked: the human speaks about themselves, in more than a few words."""
    s = " ".join(str(said or "").split())
    if len(s.split()) < MIN_WORDS or not _FIRST_PERSON.search(s) or memory._SECRET.search(s):
        return False
    if _TASKY.search(s) and not _ABOUT_SELF.search(s):
        return False  # "can you find my file" asks; "can you find a dentist, I moved to Dhaka" also tells
    return True


def _model() -> str:
    name = os.getenv("SYRAX_AUTO_MEMORY_MODEL")
    if name:
        return name
    try:
        from syrax.brains import get_router

        return get_router().store.model("ollama")
    except Exception:
        return "qwen2.5:3b"


def ask_local(said: str) -> Optional[str]:
    """The local model's answer (JSON text), or None when Ollama is not there. Never a cloud brain."""
    base = os.getenv("SYRAX_OLLAMA_URL", "http://127.0.0.1:11434/v1").rstrip("/")
    url = (base[:-3] if base.endswith("/v1") else base) + "/api/chat"
    # audit 2026-12-24: "never a cloud brain" held only while SYRAX_OLLAMA_URL named this machine; an Ollama on
    # another machine is not asked about the owner's words, unless the owner vouches for it (SYRAX_OLLAMA_TRUSTED=1)
    from syrax import privatename

    if not privatename.on_this_computer(base):
        logger.info("autofacts: SYRAX_OLLAMA_URL is not this computer; the owner's words are not sent there")
        return None
    body = {"model": _model(), "stream": False, "format": "json", "think": False, "options": {"temperature": 0, "num_predict": 300},
            "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": "Message: " + said}]}
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
            return str((json.loads(r.read().decode("utf-8")).get("message") or {}).get("content") or "")
    except Exception as e:
        logger.info(f"autofacts: the local model did not answer ({str(e)[:120]})")
        return None


def parse(answer: Optional[str]) -> List[Dict[str, str]]:
    """The facts in the model's answer: [{text, type, quote}], cleaned; [] for anything that is not the asked JSON."""
    if not answer:
        return []
    m = re.search(r"\{.*\}", answer, re.S)
    try:
        rows = json.loads(m.group(0) if m else answer).get("facts")
    except (ValueError, AttributeError):
        return []
    out = []
    for r in rows if isinstance(rows, list) else []:
        text = " ".join(str((r.get("text") if isinstance(r, dict) else r) or "").split())
        kind = str(r.get("type") or "") if isinstance(r, dict) else ""
        quote = " ".join(str((r.get("quote") if isinstance(r, dict) else "") or "").split())[:200]
        if 12 <= len(text) <= 200 and len(text.split()) >= 3 and not text.endswith("?") and text.lower() not in {o["text"].lower() for o in out}:
            out.append({"text": text, "type": kind if kind in ("fact", "preference", "rule") else "", "quote": quote})
    return out


def _grounded(text: str, said: str) -> bool:
    """memory.grounded, with the fact's subject ("The owner") and plural endings set aside."""
    mine = memory._stems(re.sub(r"(?i)^the (owner|user|person)('s)?\s+", "", text))
    theirs = memory._stems(said) | memory._words(said)
    return bool(mine) and len(mine & theirs) / len(mine) >= memory.GROUNDING


def own_words(quote: str, said: str) -> Optional[str]:
    """The quote as the human wrote it, when it is theirs: letter for letter in the message (case and spacing aside),
    at least MIN_QUOTE_WORDS words, and in the first person. None otherwise.

    Tried live 2026-12-15 with the local 4B model: "summarise this for me: The owner of the company, Mr Karim, lives
    in Chittagong" gave three "facts" about the owner, each made of words from the message; and "amar priyo rong
    sobuj" (my favourite colour is green) came back as "The owner's favorite person is Sobuj". A fact is therefore
    kept only when the model can point at first-person words of the message; what the model wrote is never enough."""
    q, low = " ".join(str(quote or "").split()).strip(" \"'.,;:"), " ".join(said.split())
    at = low.lower().find(q.lower()) if q else -1
    if at < 0 or len(q.split()) < MIN_QUOTE_WORDS or not _FIRST_PERSON.search(q):
        return None
    return low[at:at + len(q)]


def _today(journal, now: float) -> int:
    day, _, n = (journal.get_meta(DAY_KEY) or "").partition(":")
    return int(n or 0) if day == time.strftime("%Y-%m-%d", time.localtime(now)) and n.isdigit() else 0


def extract(said: str, journal, store: Optional[memory.MemoryStore] = None, ask: Optional[Ask] = None,
            task_id: Optional[str] = None, now: Optional[float] = None) -> Dict[str, Any]:
    """Read one request and store what it tells about the human. Returns {kept: [...], skipped: reason or None}."""
    now = now or time.time()
    said = " ".join(str(said or "").split())[:MAX_SAID]
    if not enabled():
        return {"kept": [], "skipped": "off"}
    if not worth_reading(said):
        return {"kept": [], "skipped": "nothing about the human"}
    used = _today(journal, now)
    if used >= MAX_PER_DAY:
        return {"kept": [], "skipped": "daily limit"}
    answer = (ask or ask_local)(said)
    if answer is None:
        return {"kept": [], "skipped": "no local model"}
    store = store or memory.get_memory()
    kept: List[Dict[str, str]] = []
    for f in parse(answer):
        if len(kept) >= min(MAX_PER_REQUEST, MAX_PER_DAY - used):
            break
        if memory._SECRET.search(f["text"]) or redact.mask(f["text"]) != f["text"]:
            continue
        quote = own_words(f["quote"], said)
        if quote is None or memory._SECRET.search(quote):
            continue  # nothing of the human's own to point at: not kept, whatever the model wrote
        # the model's English sentence when its words are the human's; else the human's own words as they wrote them
        # (Banglish is read wrongly by a small model; the brain that later reads the memory understands it)
        text = f["text"] if _grounded(f["text"], said) else f'The owner said: "{quote}"'
        result = store.remember(text, f["type"] or None, said=None, task_id=task_id, via=VIA)
        if result.startswith(("Remembered", "Updated")):
            kept.append({"text": text})
    if kept:
        journal.set_meta(DAY_KEY, f"{time.strftime('%Y-%m-%d', time.localtime(now))}:{used + len(kept)}")
    return {"kept": kept, "skipped": None}


async def after(said: str, journal, task_id: Optional[str], broadcast=None, ask: Optional[Ask] = None,
                store: Optional[memory.MemoryStore] = None) -> Dict[str, Any]:
    """The background step after a conversation request: extract, journal, tell the UI. Never raises."""
    started = time.monotonic()
    try:
        async with _LOCK:  # one reading at a time: the local model is small and so is the machine
            out = await asyncio.to_thread(extract, said, journal, store, ask, task_id)
        if out["skipped"] in ("off", "nothing about the human"):
            return out
        await journal.record("memory.auto", {"task_id": task_id, "kept": out["kept"], "skipped": out["skipped"],
                                             "ms": round((time.monotonic() - started) * 1000)})
        if out["kept"] and broadcast is not None:
            await broadcast({"type": "notice", "text": "Noted: " + "; ".join(k["text"] for k in out["kept"])
                             + " (memory panel: correct or delete)"})
        return out
    except Exception as e:
        logger.warning(f"autofacts failed: {redact.mask(str(e))[:200]}")
        return {"kept": [], "skipped": "error"}


_LOCK = asyncio.Lock()
