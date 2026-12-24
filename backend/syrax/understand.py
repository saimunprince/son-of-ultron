"""What a request asks, as one record, read from its words before any brain is asked (2026-12-24).

Why. The audit of 2026-12-24 found no intent object. What a request asks was spread over separate readings that never
met: complexity.assess (how much it needs), routing.kind_of (what kind of work), instant.match (answerable at once),
claims.exact_form / given_patch / goal_paths (the form, the patch and the files its words name), agent.named_tools
(the tools its words name) and memory.rule_conflicts. Nothing recorded which part of that the human SAID and which
part SYRAX ASSUMED, and nothing looked for a request that can be read two ways: "delete the old files" went to the
brain like any other request, and whichever files the brain took for old were the ones deleted.

What it does. `read(text, previous)` returns one JSON-serialisable record:
- goal: the request in one line, in its own words;
- kind (routing.kind_of) and level (complexity.assess);
- explicit: what the human's words state, each with the words that state it: an exact answer form, a given patch,
  files, named tools, a time or deadline, a count or limit, a language, a prohibition;
- inferred: what SYRAX assumes with no words for it, each with its basis: the kind of work, the level, that it
  changes something, that it continues the request before, that it disputes the last answer, the reply language of
  a Banglish request, that it is answerable at once. Nothing inferred is ever listed under explicit: the two lists
  never share a `what`;
- ambiguities: what can be read two ways, each with the words that raised it: a word that points at something
  ("it", "that", "eta", as in "yes, do it") with no request before it, an action with no object ("delete", "send it"),
  two alternatives in an instruction with no choice made ("save it as pdf or docx"), a destructive verb with a vague
  target ("delete the old files", "clean up everything");
- confidence and its reason: high (no ambiguity, at least one explicit anchor), low (an ambiguity on a request that
  acts on the machine), medium otherwise;
- clarify: one short question to ask first, only when confidence is low AND the request would change something (or
  is a bare go-ahead for nobody knows what) AND it does not continue a request before it. A read-only question is never held up by a question back.
`note(record)` is the one line for the agent when `clarify` is set. The core journals the record as `task.intent`
(rise.ambiguous_requests and rise.ambiguity_outcomes judge the flags against how the tasks ended).

No model call, no network, nothing stored: the existing helpers are imported and asked, their patterns are not copied.
What they cannot read (Banglish beyond their word lists, a file named without a path) this cannot read either.
`SYRAX_UNDERSTAND=0` switches the journaling and the note off; `read` itself is a pure function."""

from __future__ import annotations

import os
import re
import time
from typing import Any, Callable, Dict, Iterable, List, Optional

from syrax import claims, complexity, instant, permissions, routing

GOAL_MAX = 200
WORDS_MAX = 120
ITEMS_MAX = 6  # per list of the record: a journal event stays small whatever was pasted
PREVIOUS_WITHIN_S = 3600.0  # a request that ended longer ago than this is not "the request before" a bare "fix it"

# What no existing helper reads. A time or a deadline: a clock time needs am/pm, a colon or "o'clock" ("by 5" may be a
# division, "at 5" a line number); the Banglish forms are "5 tar moddhe", "5tay", "kal", "aaj".
_WHEN = re.compile(
    r"\b(?:by|before|until|till|at|after|around)\s+(?:\d{1,2}:\d{2}(?:\s*[ap]m)?|\d{1,2}\s*[ap]m|\d{1,2}\s*o'?clock|noon|midnight|"
    r"tonight|tomorrow|today|(?:next |this )?(?:mon|tues|wednes|thurs|fri|satur|sun)day|the end of (?:the )?(?:day|week|month))\b"
    r"|\b(?:within|in)\s+(?:\d+|a|an|one|two|three|four|five|six|ten|half an)\s*(?:min(?:ute)?s?|hours?|hrs?|days?|weeks?)\b"
    r"|\b(?:today|tonight|tomorrow|yesterday|right now|asap|this (?:week|month|morning|afternoon|evening)|next (?:week|month)|"
    r"aaj|ajke|ajkei|kal|kalke|agamikal|gotokal|ekhoni|ekhuni|\d{1,2}\s*(?:ta|tar) (?:moddhe|age|somoy)|\d{1,2}\s*tay)\b", re.I)
_NUM = r"(?:\d{1,4}|one|two|three|four|five|six|seven|eight|nine|ten|ek|dui|tin|char|pach)"
_MANY = r"(?:\d{1,4}|two|three|four|five|six|seven|eight|nine|ten|dui|tin|char|pach)"  # "one" alone is mostly a pronoun
_UNIT = (r"(?:sentences?|lines?|words?|items?|points?|bullets?|paragraphs?|examples?|files?|steps?|results?|options?|reasons?|"
         r"ideas?|names?|things?|ways?|pages?|rows?|entries|times|tips?|facts?|questions?|line e|bakk?o|ta|ti|bar)")
_COUNT = re.compile(
    rf"\b(?:at (?:most|least)|no more than|not more than|up to|maximum(?: of)?|max|minimum(?: of)?|exactly|only|top|first|last)\s+{_NUM}\b(?:\s+{_UNIT}\b)?"
    rf"|\bin\s+(?:{_NUM}|a single|a)\s+(?:sentence|line|word|paragraph)s?\b"
    rf"|\b{_MANY}\s+{_UNIT}\b|\b(?:two|three|four|five|six|seven|eight|nine|ten)\s+[a-z]+\b", re.I)
_LANGUAGE = re.compile(r"\bin (?:english|bengali|bangla|banglish|hindi|urdu|arabic|spanish|french|german|japanese|chinese)\b"
                       r"|\b(?:banglay|banglate|bangla te|english e|ingreji ?te|hindi ?te)\b", re.I)
_PROHIBIT = re.compile(
    r"\b(?:don'?t|do not|never|without|must not|mustn'?t|should not|shouldn'?t|avoid|except|but not)\b[^.!?\n;]{0,60}"
    r"|[^.!?\n;,]{0,40}\b(?:na kore|na diye|korba na|koro na|korben na|koris na|dio na|diyo na|chara|baad diye|bad diye)\b", re.I)

# A word that points at something said before. Not the "it" of "is it raining" or "it is late", not the "that" of
# "remember that I like tea", not the "this" of "this week" or "this machine" (the one SYRAX runs on).
_POINTS = re.compile(
    r"\b(?:(?<!is )(?<!was )(?<!does )(?<!did )(?<!will )(?<!would )it(?! (?:is|was|will|would|does|did|has)\b)(?!'s\b)"
    r"|that(?! (?:i|you|we|he|she|they|the|a|an|is|are|was|were|it|there|my|your|our)\b)"
    r"|this(?! (?:week|month|year|morning|afternoon|evening|time|is|machine|computer|pc|laptop|device|system|conversation|chat)\b)|them|those|these|eta|ota|oita|seta|egulo|ogulo|shegulo)\b", re.I)
# "that" also opens a relative clause ("a script that prints primes", "the file that I sent"): it points at something
# said before only at the end of a clause, or right after a word that takes an object ("do that", "about that").
_THAT_AFTER = re.compile(r"\b(?:do|did|does|fix|send|delete|remove|open|run|close|move|copy|save|undo|change|update|try|use|check|"
                         r"read|show|play|stop|explain|want|need|take|get|see|about|with|like|for|of|on|to|koro|dao)\s+$", re.I)
_THAT_BEFORE = re.compile(r"\s*(?:$|[.!?,;:)]|(?:one|too|again|please|now|then|first|instead)\b)", re.I)
_FORMATS_A_DISK = re.compile(r"\b(?:disk|drive|partition|usb|pendrive|pen drive|sd card|ssd|hdd|volume)\b", re.I)


def _points_at(raw: str):
    """The first word of `raw` that points at something said before (`_POINTS`), a relative "that" set aside."""
    for m in _POINTS.finditer(raw):
        if m.group(0).lower() == "that" and not (_THAT_AFTER.search(raw[:m.start()]) or _THAT_BEFORE.match(raw[m.end():])):
            continue
        return m
    return None


_POINTER = r"(?:it|that|this|them|those|these|eta|ota|oita|seta|egulo|ogulo)"
# An action with nothing to act on, as the whole request (instant.normal has taken the greeting, "please", "now" and
# the Banglish "koro"/"dao" off). "stop", "cancel", "undo", "retry" and "continue" are about the running or the last
# task and complete as they are; "pause", "mute", "lock" are instant.match's.
_BARE = re.compile(
    rf"(?:{_POINTER}\s+)?(?P<verb>delete|remove|erase|send|fix|repair|install|uninstall|deploy|update|upgrade|move|copy|rename|save|"
    rf"build|run|open|close|upload|download|commit|push|merge|revert|restore|clean|clean up|clear|reset|restart|kill|print|share|"
    rf"submit|publish|post|email|pay|buy|order|book|muche|muche felo|pathao|pathiye|thik|bondho|chalu|kholo)(?:\s+{_POINTER})?"
    rf"(?:\s+(?:up|out|again|too|asap|ekhon|ekhoni|abar))*", re.I)
_OR = re.compile(r"\b(?P<a>[\w.+#-]+)\s+(?:or|naki|othoba)\s+(?:(?:a|an|the|as|to|in)\s+)?(?P<b>[\w.+#-]+)", re.I)
_NOT_A_CHOICE = frozenset("not so more less fewer else later earlier something anything whatever higher lower newer older both "
                          "now never whether sooner one two three if when".split())
_DELEGATED = re.compile(r"\b(?:whichever|either (?:one )?(?:is|works|will)|you (?:decide|choose|pick)|your (?:choice|call|pick)|up to you|"
                        r"jeta (?:valo|bhalo|shohoj)|tomar iccha)\b", re.I)
# A request that opens with a question word asks; it does not instruct ("who wrote Hamlet", "how do I delete a file").
# "do" is not one of them: "do it" is a go-ahead.
_ASKS = re.compile(r"(?:which|should|shall|what|whats|what's|is|are|was|were|does|did|will|would|who|whose|why|how|when|where|ki|kon|konta|keno)\b", re.I)
_CLEAN = re.compile(r"\b(?:clean(?:s|ed|ing)?(?: up)?|tidy(?:ing)?(?: up)?|empty|emptied|porishkar)\b", re.I)
_VAGUE = re.compile(r"\b(?:everything|anything|all|every|any|whatever|stuff|things|old|older|unused|unneeded|unnecessary|useless|junk|"
                    r"temp|temporary|extra|duplicates?|some|a few|the rest|the others?|sob ?kichu|shob ?kichu|sob|shob|purono|purano|"
                    r"faltu|baki|onno)\b", re.I)
_NOT_DESTRUCTIVE = frozenset({"felo", "fele"})  # "kore felo" is "get it done"; a deletion says "muche" beside it
# The request carries what it points at: a path, a file name, a quoted name, a link, pasted text after a colon or a line break
_ANCHOR = re.compile(r"(?:^|\s)(?:~|\.{0,2})/[\w./-]+|\b[A-Za-z]:[\\/]|\b[\w-]+\.[A-Za-z][A-Za-z0-9]{0,4}\b|[\"`“][^\"`”\n]{2,}[\"`”]|https?://|:\s+\S|\n")

FLAGS = {  # each flag in plain words, for the note and for a reader of the journal
    "dangling_reference": "it points at something, and no request came before it",
    "no_object": "it names an action and nothing to act on",
    "unchosen_alternatives": "it names two alternatives and does not choose",
    "vague_destructive_target": "it destroys something and does not say exactly what",
}


def enabled() -> bool:
    return os.getenv("SYRAX_UNDERSTAND", "1") != "0"


def _cut(text: Any, n: int = WORDS_MAX) -> str:
    return " ".join(str(text or "").split())[:n]


def _stated_by(raw: str, holds: Callable[[str], bool]) -> str:
    """The words that state something a helper found: the shortest sentence or line of the request on which the
    helper still finds it (the helpers return what they read, not where), else the request itself, cut."""
    pieces = [p.strip() for p in re.split(r"(?<=[.!?])\s+|\n+", raw) if p.strip()]
    for piece in sorted(pieces, key=len):
        try:
            if holds(piece):
                return _cut(piece)
        except Exception:  # a helper that cannot read a fragment says nothing about it
            continue
    return _cut(raw)


def _kind_basis(raw: str, kind: str) -> str:
    """Why routing.kind_of gave this kind: the word (or two) of the request it reads that way on its own."""
    if kind == "chat":
        return "a short message that names no kind of work"
    if kind == "other":
        return "longer than small talk, and it names no kind of work routing knows"
    words = re.findall(r"[\w.'-]+", raw)
    for n in (1, 2):
        for i in range(len(words) - n + 1):
            piece = " ".join(words[i:i + n])
            if routing.kind_of(piece) == kind:
                return f'"{piece.lower()}" is a word for {kind} work'
    return f"routing.kind_of reads the whole request as {kind} work"


def _change(raw: str) -> Optional[tuple]:
    """(what it does, the word) when the request would change something: destroy, send, or change (the existing
    patterns of permissions and claims, which err toward "it changes"), else None. A request that opens with a
    question word changes nothing: "who wrote Hamlet" holds a word for a change and asks for none."""
    if _ASKS.match(instant.normal(raw)):
        return None
    for m in permissions.DESTRUCTIVE_VERBS.finditer(raw):
        word = m.group(0).lower()
        # "format the dates nicely" lays text out; only a disk is destroyed by formatting it
        if word.startswith("format") and not _FORMATS_A_DISK.search(raw[m.end():m.end() + 40]):
            continue
        if word not in _NOT_DESTRUCTIVE:
            return "destroys something", m.group(0).lower()
    m = _CLEAN.search(raw)
    if m:
        return "destroys something", m.group(0).lower()
    m = permissions.SEND_VERBS.search(raw)
    if m:
        return "sends something out", m.group(0).lower()
    m = claims.CHANGE_ASKED.search(raw)
    if m:
        return "changes something", m.group(0).lower()
    return None


def _explicit(raw: str, tools: Optional[Iterable[str]]) -> List[dict]:
    out: List[dict] = []

    def add(what: str, value: Any, words: str) -> None:
        item = {"what": what, "value": value, "words": _cut(words)}
        if item not in out:
            out.append(item)

    form = claims.exact_form(raw)
    if form:
        add("answer_form", form["text"], _stated_by(raw, lambda s: (claims.exact_form(s) or {}).get("text") == form["text"]))
    patch = claims.given_patch(raw)
    if patch:
        add("patch", sorted(patch["files"]), _stated_by(raw, lambda s: claims.given_patch(s) is not None))
    for path in claims.goal_paths(raw):
        at = raw.find(path)  # goal_paths gives the folder when the file is still to be created: the words name the file
        add("path", path, raw[at:].split()[0].rstrip(".,;:!?") if at >= 0 else path)
    if tools:
        try:  # the agent's own reading of "use X" / "with the X tool"; the agent stack is loaded wherever a core runs
            from syrax.agent import named_tools

            for name in named_tools(raw, tools):
                add("tool", name, _stated_by(raw, lambda s, name=name: name in named_tools(s, [name])))
        except Exception:  # no agent stack here (a bare install, a journal-only test): no tool is read, nothing is claimed
            pass
    for what, rx in (("time", _WHEN), ("count", _COUNT), ("language", _LANGUAGE), ("prohibition", _PROHIBIT)):
        for m in rx.finditer(raw):
            add(what, m.group(0).strip().lower() if what != "prohibition" else _cut(m.group(0)), m.group(0))
    if not any(i["what"] == "language" for i in out):
        m = claims.WANTS_BENGALI.search(raw)
        if m:
            add("language", m.group(0).lower(), m.group(0))
    return out[:ITEMS_MAX * 2]


def _ambiguities(raw: str, previous: str, acts: bool) -> List[dict]:
    out: List[dict] = []
    anchored = bool(_ANCHOR.search(raw) or claims.goal_paths(raw))
    normal = instant.normal(raw)
    bare = _BARE.fullmatch(normal)
    if not previous and not anchored and instant.match(raw, apps=[]) is None:
        points = _points_at(raw)
        if bare:
            out.append({"flag": "no_object", "words": _cut(normal)})
        elif points:
            out.append({"flag": "dangling_reference", "words": points.group(0).lower()})
        # a bare "ok" or "yes" with nothing before it is an acknowledgement, not an instruction: no flag
    if acts and not _ASKS.match(normal) and not _DELEGATED.search(raw):
        for m in _OR.finditer(raw):
            if not {m.group("a").lower(), m.group("b").lower()} & _NOT_A_CHOICE:
                out.append({"flag": "unchosen_alternatives", "words": _cut(m.group(0))})
                break
    doing = _change(raw)
    vague = _VAGUE.search(raw)
    if doing and doing[0] == "destroys something" and vague and not anchored:
        at = raw.lower().find(doing[1])
        words = raw[at:vague.end()] if 0 <= at < vague.start() else f"{doing[1]} ... {vague.group(0)}"
        out.append({"flag": "vague_destructive_target", "words": _cut(words)})
    return out


def _question(flag: dict) -> str:
    words = flag["words"]
    return {
        "dangling_reference": f'What does "{words}" refer to?',
        "no_object": f'"{words}": on what exactly?',
        "unchosen_alternatives": f'Which one: "{words}"?',
        "vague_destructive_target": f'"{words}": which ones exactly? Name the files or the folder.',
    }[flag["flag"]]


def read(text: str, previous: Optional[str] = None, tools: Optional[Iterable[str]] = None) -> Dict[str, Any]:
    """The intent record of one request (the module docstring lists its fields). `previous` is the human's request
    before this one, or None when there is none at hand; `tools` the names of the tools a request may name."""
    raw = str(text or "").strip()
    before = _cut(previous, 80)
    kind = routing.kind_of(raw)
    level = complexity.assess(raw)
    explicit = _explicit(raw, tools)
    stated = {i["what"] for i in explicit}
    doing = _change(raw)
    lean = complexity.continues(raw)
    bare = _BARE.fullmatch(instant.normal(raw))
    go_ahead = bool(permissions.AFFIRMATIVE.match(raw))  # "yes", "do it", "thik ache": it approves an action
    acts = bool(doing or go_ahead or complexity.acts(raw))

    inferred: List[dict] = [
        {"what": "kind", "value": kind, "basis": _kind_basis(raw, kind)},
        {"what": "level", "value": level["level"], "basis": "; ".join(level["why"][:4])},
    ]
    if doing:
        inferred.append({"what": "effect", "value": doing[0], "basis": f'"{doing[1]}" is a word for it'})
    continues = bool(before and (lean or bare))
    if continues:
        how = f'"{lean}" leans on what came before' if lean else f'"{_cut(bare.group(0))}" names no object of its own'
        inferred.append({"what": "continues", "value": "the previous request", "basis": f'{how}, and the request before it was "{before}"'})
    if claims.is_dispute(raw):
        inferred.append({"what": "dispute", "value": "the last answer or action is denied", "basis": "claims.is_dispute reads it as a denial"})
    if "language" not in stated and claims.banglish(raw):
        inferred.append({"what": "reply_language", "value": "banglish", "basis": "the request is written in Banglish"})
    quick = instant.match(raw, apps=[])  # no app list is read here: opening an app is the instant path's own lookup
    if quick:
        inferred.append({"what": "instant", "value": quick["kind"], "basis": "instant.match answers it with no brain"})

    ambiguities = _ambiguities(raw, before, acts)
    if ambiguities and acts:
        confidence, why = "low", f"{FLAGS[ambiguities[0]['flag']]}, and it acts on the machine"
    elif ambiguities:
        confidence, why = "medium", f"{FLAGS[ambiguities[0]['flag']]}, but it only asks"
    elif explicit:
        confidence, why = "high", f"nothing ambiguous, and its words state {len(explicit)} thing{'s' if len(explicit) != 1 else ''} to hold it to"
    else:
        confidence, why = "medium", "nothing ambiguous, but its words state no form, file, limit or time to hold it to"
    clarify = _question(ambiguities[0]) if confidence == "low" and (doing or go_ahead) and not continues else None
    return {"goal": _cut(raw, GOAL_MAX), "kind": kind, "level": level["level"], "explicit": explicit[:ITEMS_MAX],
            "inferred": inferred[:ITEMS_MAX + 2], "ambiguities": ambiguities[:ITEMS_MAX], "confidence": confidence, "why": why,
            "clarify": clarify}


def note(record: Optional[dict]) -> Optional[str]:
    """The one line for the agent when the record asks to clarify first, else None."""
    if not record or not record.get("clarify"):
        return None
    why = "; ".join(f'{FLAGS.get(a["flag"], a["flag"])} ("{a["words"]}")' for a in (record.get("ambiguities") or [])[:2])
    return f"The request is ambiguous: {why}. Ask the human one short question before changing anything."


def previous_of(exchanges: List[dict], now: Optional[float] = None) -> Optional[str]:
    """The human's request before this one, from journal.recent_exchanges (oldest first, each {"ts", "user"}): the
    last one, when it ended within PREVIOUS_WITHIN_S. An older one is history, not what a bare "fix it" continues."""
    if not exchanges:
        return None
    last = exchanges[-1]
    now = time.time() if now is None else now
    if now - float(last.get("ts") or 0.0) > PREVIOUS_WITHIN_S:
        return None
    return str(last.get("user") or "").strip() or None
