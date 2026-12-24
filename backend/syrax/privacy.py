"""Private memory stays on this computer (audit 2026-12-24).

Why. The owner's rule: private user memory must not reach cloud providers by default. Until today the memory block
(every fact about the owner, the last conversations) was in the system prompt of every task, and `recall`, `notes`
and `recall past=true` put more of it into tool results; all of it went to whichever brain answered, mostly a cloud
one. The brain is chosen per call inside the router (a local first choice fails over to a cloud brain in the middle
of a task), so nothing decided when the prompt is built can keep the rule.

What. Three parts, each in one place.

1. The source says what is private, and does not decide. memory.py classifies every row (`reach_of`); the prompt
   block, `recall`, `notes` and the search over past conversations call `mark(text, why)` for each private piece.
   A mark is kept HERE, beside the text, never in it: the text the tools return, the journal stores, the screen
   shows and the voice speaks is the plain text, which belongs on this computer.
2. The router's one provider call is wrapped from outside (`install`, as privatename.py does; brains.py is not
   changed). A brain on this computer gets the request as it is. For any other brain a COPY of the request is made
   in which every marked text is replaced by a stand-in that names the reason and never the content
   (`[private memory kept on this computer: health]`), in every part that carries text: the system prompt, every
   message (plain and multi-part), tool results, and the arguments of earlier tool calls. Because the marks are
   looked up in the whole request, a private row that a local brain repeated in its answer or in a tool call is
   also kept from the cloud brain that takes the next step, in this task and in later ones.
3. The stand-in tells the brain what to do (NOTE): never guess, say that the answer is in private memory, and name
   the two ways on: ask again with the local brain, or release that memory.

Why marks beside the text and not markers inside it. A marker written into the prompt or into a tool result would
have to be taken out again at every place text is shown or stored: the journal's copy of each tool result, the
checkpoint, the final answer, the screen, the voice, Telegram, the exports. Each of those is a place a marker could
leak, and most are in files that do other work. With the mark kept here, a marker exists nowhere, so there is no
place to strip one and no way for a note's or a fact's own text to forge one. The price: a private text is found by
its words (letters and digits in order, whatever the case, spacing and punctuation), so a brain's paraphrase of
it ("you live near the lake") is not found; an email address or a long number inside a private text is also marked
by itself, so the identifiers survive a paraphrase.

What the owner can change. SYRAX_MEMORY_CLOUD=strict (default) | all (nothing is withheld: as before) | none (no
remembered row goes to a cloud brain, not even a rule), read on every call. One row: memory.set_reach, or `remember`
with `share` when the human's words allow it. One task: when the request itself says that the cloud model may be
used for it (`memory.said_cloud_ok`), the private rows that fit the request are released for that task only
(`begin_task`, journaled as `privacy.consent` with the row ids; nothing is stored).

Records. The first time a task's request is sent to a cloud brain with something withheld, `privacy.masked` is
journaled once for the task: how many pieces per reason, and the provider. Never the text.

Limits. The human's own request is sent as typed to the brain that answers. Images are not read. A paraphrase by a
brain is not found. What the tools send out on the owner's request (a web search, online speech) is not this
module's. `needs_local` tells the routing which requests a cloud brain cannot answer; using it is the routing's part.
"""

from __future__ import annotations

import asyncio
import json
import re
import threading
from typing import Any, Callable, Dict, List, Optional, Tuple

from app.logger import logger

COPIES = "copies"    # kept from a cloud brain wherever it stands: also in what a brain wrote after reading it
SOURCES = "sources"  # kept only where SYRAX itself put it: the system prompt and tool results (an earlier
#                      conversation is also the current one's own messages, and those are not touched)
WHY_CONVERSATION = "an earlier conversation"
WHY_NOTES = "the owner's notes"
STAND_IN = "[private memory kept on this computer: {why}]"
NOTE = ("PRIVATE MEMORY: parts of what SYRAX remembers about the owner are kept on the owner's computer and were not "
        "sent to you; each shows as `[private memory kept on this computer: <reason>]`. Never guess or invent what "
        "one says. If the answer needs one, say plainly that it is in private memory that is not sent to cloud "
        "models, and that the owner has two ways: ask again with the local brain, or say that this memory may be "
        "shared with cloud models. Where the stand-in is for a rule or a preference, ask the owner before acting on "
        "what its reason names.")
MAX_MARKS = 20000      # the newest marks kept; a memory of 5,000 rows and a day of notes fit several times
LINE_TOKENS = 4        # a line of a note is marked by itself only from this many words: "buy milk" names too much
NUMBER_TAIL = 9        # the digits of a number that are compared: a national number without its country code
SHORT_CHARS = 8        # a one-word text shorter than this is only matched as a whole line
THREAD_FROM = 400      # with more marks than this, a request is screened in a worker thread, not on the event loop
CONSENT_ROWS = 10      # at most this many rows are released for one task by the human's word
_TOKEN = re.compile(r"[^\W_]+")
_SEP = r"[\W_]+"
# an email address, or nine digits and more (a phone, an account or an id number): kept by itself too
_VALUE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+|(?<![\w.-])\+?\d(?:[\s().-]?\d){8,}(?![\w-])")
_LINE_HEAD = r"(?m)^[ \t]*(?:[-*][ \t]*|\[\d+\][ \t]*\(\w+\)[ \t]*)?(?:\(disputed\)[ \t]*)?"
_ORPHAN_RESULT = "[An earlier tool result:"  # brains._normalize_messages: a tool result whose call was trimmed away
_KEEP_KEYS = ("role", "type", "name", "id", "tool_call_id")


class _Mark:
    __slots__ = ("text", "why", "where", "row", "parent", "_rx", "_hidden")

    def __init__(self, text: str, why: str, where: str, row: Optional[str], parent: Optional[str]):
        self.text, self.why, self.where, self.row, self.parent = text, why, where, row, parent
        self._rx: Dict[str, "re.Pattern"] = {}
        self._hidden: Tuple[tuple, List[Tuple[Optional[str], str]]] = ((), [])

    def forms(self, known: List[str]) -> List[Tuple[Optional[str], str]]:
        """The forms the text can take in a request, each with its cheap hint: its own and, when privatename ran
        first, the one with the stand-in for the owner's name. Kept until the owner's names change."""
        who = tuple(known)
        if self._hidden[0] != who or not self._hidden[1]:
            forms = [self.text]
            if known:
                from syrax import privatename

                hidden = privatename.hide(self.text, known)
                if hidden != self.text:
                    forms.append(hidden)
            self._hidden = (who, [(self.hint(f), f) for f in forms])
        return self._hidden[1]

    def number(self, tokens: List[str]) -> Optional[str]:
        """The digits of a phone or an id number that was marked by itself (`mark`), None for any other text."""
        digits = "".join(tokens)
        return digits if self.parent is not None and digits.isdigit() else None

    def hint(self, form: str) -> Optional[str]:
        """A word of `form` that any text holding it must contain, in lower case: the cheap test before the pattern.
        "" for a number (its digits may be spaced in any way: always looked for), None for a form without a word."""
        tokens = _TOKEN.findall(form)
        if not tokens:
            return None
        return "" if self.number(tokens) else max(tokens, key=len).lower()

    def pattern(self, form: str) -> Optional["re.Pattern"]:
        """The pattern that finds `form` (the text, or the text with the owner's name hidden) whatever its case,
        spacing and punctuation; built once for each form."""
        rx = self._rx.get(form)
        if rx is None:
            tokens = _TOKEN.findall(form)
            if not tokens:
                return None
            digits = self.number(tokens)
            if digits:
                # a phone or an id number is the same number however it is spaced, and with or without the country
                # code in front: its last NUMBER_TAIL digits are looked for, any separators between them
                rx = re.compile(r"(?<!\d)(?:\d[\s().-]?){0,6}" + r"[\s().-]?".join(digits[-NUMBER_TAIL:]) + r"(?!\d)")
            else:
                body = _SEP.join(re.escape(t) for t in tokens)
                if len(tokens) == 1 and len(tokens[0]) < SHORT_CHARS and self.parent is None:
                    rx = re.compile(_LINE_HEAD + body + r"[ \t.!?]*$", re.I)
                else:
                    rx = re.compile(r"(?<![^\W_])" + body + r"(?![^\W_])", re.I)
            self._rx[form] = rx
        return rx


_MARKS: Dict[str, _Mark] = {}
_lock = threading.Lock()


def _key(text: str) -> str:
    return " ".join(_TOKEN.findall(str(text or ""))).lower()


def _put(text: str, why: str, where: str, row: Optional[str], parent: Optional[str]) -> Optional[str]:
    key = _key(text)
    if not key:
        return None
    with _lock:
        old = _MARKS.pop(key, None)
        if old is not None and old.where == COPIES:
            where = COPIES  # the wider mark stays: a row is not narrowed by a later, narrower source
        _MARKS[key] = old if old is not None and (old.why, old.where, old.row) == (why, where, row) else _Mark(text, why, where, row, parent)
        while len(_MARKS) > MAX_MARKS:
            del _MARKS[next(iter(_MARKS))]
    return key


def mark(text: str, why: str, where: str = COPIES, row: Any = None) -> str:
    """Say that `text` is private, for the reason `why` (a few words that name a category, never the content).
    `text` comes back unchanged: the mark is kept here, not in it. `where`: COPIES (the default: kept from a cloud
    brain wherever the text stands in a request) or SOURCES (only in the system prompt and in tool results).
    `row` is the remembered row's id, when it is one. An email address or a long number inside a COPIES text is
    marked by itself too."""
    text = str(text or "")
    row = None if row is None else str(row)
    key = _put(text, why, where, row, None)
    if key and where == COPIES:
        for m in _VALUE.finditer(text):
            if _key(m.group(0)) != key:
                _put(m.group(0), why, COPIES, row, key)
    return text


def mark_lines(text: str, why: str, where: str = COPIES) -> str:
    """Mark a longer text (a passage of the owner's notes): as a whole, and each of its lines of LINE_TOKENS words
    or more by itself, so a line a brain copied out of it is still found."""
    mark(text, why, where)
    for line in str(text or "").splitlines():
        if len(_TOKEN.findall(line)) >= LINE_TOKENS:
            mark(line.strip(), why, where)
    return text


def unmark(text: str) -> bool:
    """Take the mark of `text` away (the owner released the row, or it was rewritten). True when there was one."""
    key = _key(text)
    with _lock:
        gone = _MARKS.pop(key, None)
        for k in [k for k, m in _MARKS.items() if m.parent == key]:
            del _MARKS[k]
    return gone is not None


def reset() -> None:
    """Forget every mark and the task at hand (a test's clean start)."""
    global _task
    with _lock:
        _MARKS.clear()
    _task = None


def marks() -> int:
    return len(_MARKS)


class Task:
    """What the wrapper knows about the task whose requests pass: set by `begin_task`, read on every call."""

    def __init__(self, task_id: Optional[str], kind: str, said: str):
        self.task_id, self.kind = task_id, kind
        self.said = _key(said)
        self.allowed: set = set()    # keys of the marks the human released for this task
        self.rows: List[str] = []    # their row ids
        self.withheld: Dict[str, int] = {}
        self.provider: Optional[str] = None
        self.journaled = False


# The task at hand is kept on the router whose requests it is (`begin_task(router=...)`: the chat's router and the
# background lane's are two), and here for a caller that names none. Not a context variable: the step's model call
# does not run in the context that built the prompt.
_task: Optional[Task] = None


def current(router: Any = None) -> Optional[Task]:
    """The task whose requests pass through `router` (the last one announced, when the router has none of its own)."""
    return getattr(router, "_private_task", None) or _task


def _local_rows(store: Any) -> List[dict]:
    return [f for f in store.facts() if f.get("reach") == "local"]


def _refresh(store: Any) -> List[dict]:
    """Every row that must stay here is marked and every row that may go is not, read from the store: so a context
    restored after a restart, or a tool that quotes a remembered row, is screened like the prompt block."""
    rows = store.facts(everything=True)
    local = set()
    for f in rows:
        if f.get("reach") == "local":
            local.add(_key(mark(f["text"], f.get("reach_why") or "private memory", row=f.get("id"))))
    for f in rows:  # a row that may go, and that no row that must stay repeats word for word
        key = _key(f["text"])
        if f.get("reach") != "local" and key not in local:
            with _lock:
                known = _MARKS.get(key)
            if known is not None and known.row is not None:
                unmark(f["text"])
    return rows


async def begin_task(task_id: Optional[str], kind: str, said: str, store: Any = None, router: Any = None) -> Task:
    """Called by the agent when a task's prompt is built, with the router its requests go through. Brings the marks
    in line with the memory as it is now, and
    reads the human's own words (`said`; empty for SYRAX's own work): when they allow the cloud model for this
    request (`memory.said_cloud_ok`), the private rows that fit the request (word ranking, CONSENT_ROWS at most)
    are released for this task only, and `privacy.consent` is journaled with their ids. Nothing is stored."""
    from syrax import memory

    global _task
    task = Task(task_id, kind, said)
    _task = task
    if router is not None:
        try:
            router._private_task = task
        except Exception:  # a stand-in router that takes no attribute: the module's own note of the task is used
            pass
    store = store or memory.get_memory()
    try:
        await asyncio.to_thread(_refresh, store)
    except Exception as e:  # the marks of the prompt block and of the tools are still there
        logger.warning(f"privacy: the memory could not be read for marking ({str(e)[:120]})")
    if kind == memory.OWNER_ORIGIN and said and memory.memory_cloud() == "strict" and memory.said_cloud_ok(said):
        try:
            rows = memory.ranked(said, await asyncio.to_thread(_local_rows, store))[:CONSENT_ROWS]
        except Exception:
            rows = []
        task.allowed = {_key(f["text"]) for f in rows}
        task.rows = [str(f["id"]) for f in rows]
        if rows:
            await _record("privacy.consent", {"rows": task.rows, "count": len(rows), "basis": "the human's words in this request"}, task_id)
    return task


async def _record(type_: str, payload: dict, task_id: Optional[str]) -> None:
    try:
        from syrax.journal import get_journal

        j = get_journal()
        known = task_id if task_id and await asyncio.to_thread(j.task, task_id) is not None else None
        await j.record(type_, payload if known or not task_id else {**payload, "task": task_id}, task_id=known)
    except Exception as e:  # a record about privacy: the journal refusing it never stops the request
        logger.warning(f"privacy: {type_} was not journaled ({str(e)[:120]})")


_SELF_QUESTION = re.compile(
    r"^\W*(?:what|where|when|who|whom|which|how (?:old|many|much|long)|do|does|did|am|is|are|was|have|can you tell)\b[^.\n]{0,80}\b(?:i|my|me|mine)\b"
    r"|\b(?:amar|amake|ami)\b[^.\n]{0,60}\b(?:ki|koto|kothay|kobe|ke|kon|kisher)\b"
    r"|\b(?:ki|koto|kothay|kobe|ke|kon)\b[^.\n]{0,60}\b(?:amar|amake|ami)\b", re.I)
_ASKS_MEMORY = re.compile(
    r"\b(?:what|anything|everything|all)\b[^.\n]{0,40}\byou\b[^.\n]{0,20}\b(?:know|remember|recall|have (?:stored|saved|noted))\b[^.\n]{0,40}\b(?:me|my|i)\b"
    r"|\b(?:list|show|tell me|read)\b[^.\n]{0,30}\b(?:my memor(?:y|ies)|what you remember|everything you (?:know|remember))\b"
    r"|\bwho am i\b|\bwhat do you (?:know|remember) about me\b"
    r"|\bamar (?:somporke|shomporke|bapare|byapare)\b[^.\n]{0,40}\b(?:ki|jano|bolo|mone)\b"
    r"|\bamar (?:kotha |bapare )?ki (?:ki )?(?:jano|mone (?:ache|rekhecho|rekhechho))\b", re.I)


def needs_local(request_text: str, store: Any = None) -> bool:
    """True when a cloud brain could not answer `request_text`, because the answer is in private memory: the request
    asks what SYRAX knows or remembers about the owner, or its words fit a row that stays on this computer (word
    ranking only, no model: two shared words that are at least half of the row's, or one shared word when the
    request is a question about the owner themselves, "where do I live?"). False when nothing is withheld
    (SYRAX_MEMORY_CLOUD=all) or the request itself allows the cloud model. Reads the memory: call it in a worker
    thread. For the routing, which can then ask a brain on this computer first."""
    from syrax import memory

    text = str(request_text or "")
    if not text.strip() or memory.memory_cloud() == "all" or memory.said_cloud_ok(text):
        return False
    if _ASKS_MEMORY.search(text):
        return True
    try:
        rows = _local_rows(store or memory.get_memory())
    except Exception:
        return False
    want = memory._terms(text)
    if not want:
        return False
    about_self = bool(_SELF_QUESTION.search(text))
    for f in rows:
        have = memory._terms(f["text"]) - memory._SUBJECT_FILLER
        shared = want & have
        if (len(shared) >= 2 and len(shared) * 2 >= len(have)) or (about_self and shared):
            return True
    return False


Found = List[Tuple[_Mark, List[Tuple[Optional[str], str]]]]  # each mark with its forms: (the cheap hint, the form)


def _forms(found: List[_Mark], known: List[str]) -> Found:
    return [(m, m.forms(known)) for m in found]


def _spans(text: str, found: Found) -> List[Tuple[int, int, str]]:
    # one pass over the text for its words, then one set lookup for each mark: a memory of thousands of rows is
    # screened in milliseconds, and the pattern runs only for the few marks whose longest word is really there
    words = set(_TOKEN.findall(text.lower()))
    spans: List[Tuple[int, int, str]] = []
    for m, forms in found:
        for hint, form in forms:
            if hint is None or (hint and hint not in words):
                continue
            rx = m.pattern(form)
            if rx is not None:
                spans.extend((hit.start(), hit.end(), m.why) for hit in rx.finditer(text))
    return spans


def _replace(text: str, found: Found, counts: Dict[str, int]) -> str:
    """`text` with every marked piece replaced by its stand-in. Pieces that overlap are withheld as one, under the
    reason of the longest: the union is what leaves, never a tail."""
    if not text or text.startswith("data:"):
        return text
    spans = sorted(_spans(text, found), key=lambda s: (s[0], -(s[1] - s[0])))
    if not spans:
        return text
    merged: List[List[Any]] = []
    for a, b, why in spans:
        if merged and a < merged[-1][1]:
            if b - a > merged[-1][3]:
                merged[-1][2], merged[-1][3] = why, b - a
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b, why, b - a])
    out, at = [], 0
    for a, b, why, _ in merged:
        out.append(text[at:a])
        out.append(STAND_IN.format(why=why))
        counts[why] = counts.get(why, 0) + 1
        at = b
    out.append(text[at:])
    return "".join(out)


def _deep(value: Any, found: Found, counts: Dict[str, int]) -> Any:
    if isinstance(value, str):
        return _replace(value, found, counts)
    if isinstance(value, list):
        return [_deep(v, found, counts) for v in value]
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if k in _KEEP_KEYS:
                out[k] = v
            elif k == "arguments" and isinstance(v, str):
                out[k] = _arguments(v, found, counts)
            else:
                out[k] = _deep(v, found, counts)
        return out
    return value


def _arguments(text: str, found: Found, counts: Dict[str, int]) -> str:
    """A tool call's arguments are a JSON document: its strings are screened one by one, so a quote or a Bengali
    letter that JSON writes with a backslash is still found, and the document stays valid."""
    try:
        doc = json.loads(text)
    except ValueError:
        return _replace(text, found, counts)
    before = dict(counts)
    screened = _deep(doc, found, counts)
    return text if counts == before else json.dumps(screened, ensure_ascii=False)


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(str(p.get("text") or "") for p in content if isinstance(p, dict))
    return ""


def screen(messages: List[dict], task: Optional[Task] = None, known: Optional[List[str]] = None) -> Tuple[List[dict], Dict[str, int]]:
    """A copy of `messages` for a brain that is not on this computer, and how many pieces were withheld per reason.
    System messages and tool results lose every marked text; an assistant's own messages and the earlier turns of
    the human lose the COPIES marks (a private row a brain repeated); the request at hand is left as the human typed
    it. `messages` itself is never changed: it is what SYRAX keeps."""
    allowed = task.allowed if task is not None else set()
    with _lock:
        live = [(k, m) for k, m in _MARKS.items() if k not in allowed and m.parent not in allowed]
    everything = _forms([m for _, m in live], list(known or []))
    copies = [x for x in everything if x[0].where == COPIES]
    counts: Dict[str, int] = {}
    out: List[dict] = []
    for msg in messages:
        if not isinstance(msg, dict):
            out.append(msg)
            continue
        role = msg.get("role")
        if role == "user":
            said = _key(_text_of(msg.get("content")))
            if _text_of(msg.get("content")).lstrip().startswith(_ORPHAN_RESULT):
                found = everything
            elif task is not None and task.said and task.said in said:
                out.append(msg)  # the request at hand: the human's own words go to the brain that answers
                continue
            else:
                found = copies
        else:
            found = everything if role in ("system", "tool", "function", "developer") else copies
        out.append(_deep(msg, found, counts) if found else msg)
    return out, counts


def _with_note(messages: List[dict]) -> List[dict]:
    for i, m in enumerate(messages):
        if isinstance(m, dict) and m.get("role") == "system" and isinstance(m.get("content"), str):
            if NOTE not in m["content"]:
                messages[i] = {**m, "content": m["content"] + "\n\n" + NOTE}
            return messages
    return [{"role": "system", "content": NOTE}] + messages


def _short_systems(messages: List[dict], task: Optional[Task], known: List[str]) -> None:
    """brains.py swaps a task's full system prompt for its short one when a brain cannot fit it, and finds the full
    one by its exact text. The screened prompt is another text: its short version is registered under it, screened
    the same way, so a small cloud brain still gets the short prompt and never the unscreened one."""
    try:
        from syrax import brains

        table = getattr(brains, "SHORT_SYSTEMS", None)
        if not isinstance(table, dict) or not table:
            return
        systems = [m["content"] for m in messages if isinstance(m, dict) and m.get("role") == "system" and isinstance(m.get("content"), str)]
        for full, short in list(table.items()):
            if not any(full in s for s in systems):
                continue
            pair, _ = screen([{"role": "system", "content": full}, {"role": "system", "content": short}], task, known)
            if pair[0]["content"] != full and table.get(pair[0]["content"]) != pair[1]["content"]:
                brains.register_short_system(pair[0]["content"], pair[1]["content"])
    except Exception as e:  # the short prompt is a fallback for small brains: the screened full one is still correct
        logger.warning(f"privacy: the short prompt was not registered ({str(e)[:120]})")


def install(router: Any, local: Optional[Callable[[str], bool]] = None, known: Optional[Callable[[], List[str]]] = None) -> bool:
    """Wrap `router._call` so a brain that is not on this computer never receives a marked text. Idempotent, and it
    composes with privatename.install in either order. `local` says whether a provider id is on this computer
    (privatename.is_local: one test for both wrappers); `known` gives the owner's names (privatename.names), needed
    only to find a marked text after privatename has put the stand-in for the name into it."""
    inner = getattr(router, "_call", None)
    if getattr(router, "_private_memory", False) or inner is None:  # None: not a brain router (a test's stand-in)
        return False
    from syrax import memory, privatename

    local = local or privatename.is_local
    known = known or privatename.names

    async def call(pid: str, messages: List[dict], *args: Any, **kwargs: Any):
        if not _MARKS or memory.memory_cloud() == "all" or local(pid):
            return await inner(pid, messages, *args, **kwargs)
        task = current(router)
        who = known()
        if len(_MARKS) > THREAD_FROM:
            screened, counts = await asyncio.to_thread(screen, messages, task, who)
        else:
            screened, counts = screen(messages, task, who)
        if not counts:
            return await inner(pid, messages, *args, **kwargs)
        _short_systems(messages, task, who)
        screened = _with_note(screened)
        if task is not None:
            task.provider = task.provider or pid
            for why, n in counts.items():
                task.withheld[why] = max(task.withheld.get(why, 0), n)
            if not task.journaled:
                task.journaled = True
                await _record("privacy.masked", {"provider": pid, "withheld": dict(counts), "pieces": sum(counts.values()),
                                                 "mode": memory.memory_cloud()}, task.task_id)
        return await inner(pid, screened, *args, **kwargs)

    router._call = call
    router._private_memory = True
    return True
