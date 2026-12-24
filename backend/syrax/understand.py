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
  files (and whether the words ask to write or to read them), named tools, a time or deadline, a count or limit,
  a language, a prohibition;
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
- steps: the request cut into its ordered parts when its words carry several ("X, then Y", "first ... then ...
  finally", a numbered or bulleted list, "and also", "tarpor", "age ... pore"), each {n, do, depends_on}: `do` is a
  cut of the request's own words, never a paraphrase, and a part depends on the one before it when it points at its
  product ("then run it", "and send that file", "the result"). A request with one part has one step;
- criteria: what must be true at the end for the request to count as done, each {id, what, kind, source, words,
  value}, built from the record's own `explicit` and `inferred` lists and from nothing else (`criteria_of`). The
  kind says how it will be checked (outcome.py), so no criterion is a wish in free text: final_form, final_limit,
  final_language, file_changed, file_read, tool_used, patch_applied, not_done, scheduled (source "explicit": words
  of the request state them), change_verified, send_confirmed, sourced (source "inferred": they follow from the
  assumed effect or kind). A criterion never mixes the two: an explicit one quotes the request, an inferred one
  quotes the basis of the assumption.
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


STEPS_MAX = 8  # a request cut into more parts than this is a paste, not a plan: the record stays small

# Audit 2026-12-24 (outcome verification): the record said what was asked and nothing said in what order, or what
# "done" would mean. The words that carry an order, and the words by which a later part leans on an earlier one.
_LIST_ITEM = re.compile(r"(?m)^[ \t]*(?:\d{1,2}[.)]|[-*•])[ \t]+(?=\S)")
_INLINE_NUMBER = re.compile(r"(?<![\w.,:/])\(?(\d{1,2})[.)][ \t]+(?=\S)")
_HOLDS_A_DIFF = re.compile(r"(?m)^(?:@@ |\+\+\+ |--- )")
# "then" orders two parts, unless it closes a condition ("if it fails then tell me") or means "at that time" ("since
# then", "by then", "back then"); "than" is another word. "and also", "after that", "finally" and the Banglish
# "tarpor", "erpor", "tar por", "sheshe" order parts too; "age X, pore Y" is "first X, later Y".
_NEXT_PART = re.compile(
    r"[,;.]?\s+(?:and\s+)?(?<!since )(?<!by )(?<!until )(?<!till )(?<!back )(?<!even )(?<!just )(?<!right )then\b(?!\s*[.!?,;]|\s*$)[,:]?"
    r"|[,;.]?\s+(?:and\s+)?(?:after\s+that|afterwards|once\s+(?:that(?:'s|\s+is)|it(?:'s|\s+is))\s+done|finally|lastly)\b[,:]?"
    r"|[,;.]?\s+and\s+also\b[,:]?|[;.]\s+also\b[,:]?"
    r"|[,;.]?\s+(?:tarpor|tar\s+por|tarpore|erpor|er\s+por|erpore|sheshe|seshe)\b[,:]?"
    r"|,\s*pore\b[,:]?", re.I)
_CONDITION = re.compile(r"\b(?:if|when|unless|jodi)\b(?![^,;.]*[,;.])", re.I)
_FIRST = re.compile(r"^\s*(?:first(?:ly)?(?:\s+of\s+all)?|to\s+start(?:\s+with)?|age|prothome)\b[,:]?\s*", re.I)
# a later part points at what an earlier one made: a pointing word (_points_at), or its product named as such
_PRODUCT = re.compile(r"\bthe\s+(?:result|results|output|outcome|answer|summary|findings|total|sum|list|same|new\s+file|"
                      r"file\s+you|script\s+you|one\s+you)\b|\b(?:fol|folafol|uttor)\s*(?:ta|ti)?\b", re.I)

# What the words ask of a file they name. To write it: claims' own patterns (unwritten_targets reads the same two).
# To read it: a verb of reading before the path, in the same sentence.
_READS = re.compile(r"\b(?:read|reads|summari[sz]e|open|show|view|print|cat|check|inspect|review|analy[sz]e|explain|describe|count|"
                    r"list|parse|load|look\s+(?:at|in|into|through)|what(?:'s|\s+is)\s+in|poro|pore\s+dekho|dekho|dekhao)\b", re.I)
_NUMBERS = {"a": 1, "a single": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
            "ten": 10, "ek": 1, "dui": 2, "tin": 3, "char": 4, "pach": 5}
# the units a final answer can be measured in; "three files" or "5 times" limit the work, not the answer
_TEXT_UNITS = {"sentence": "sentence", "sentences": "sentence", "bakko": "sentence", "bakyo": "sentence", "line": "line",
               "lines": "line", "line e": "line", "word": "word", "words": "word", "paragraph": "paragraph", "paragraphs": "paragraph"}
_ITEM_UNITS = frozenset("item items point points bullet bullets example examples reason reasons idea ideas name names thing things "
                        "way ways tip tips fact facts question questions step steps option options result results".split())
_LIMIT = re.compile(
    rf"^(?P<op>at most|at least|no more than|not more than|up to|maximum(?: of)?|max|minimum(?: of)?|exactly|only|top|first|last|in)?\s*"
    rf"(?P<n>\d{{1,4}}|a single|[a-z]+)\s+(?P<unit>[a-z]+(?: e)?)$", re.I)
_LANGUAGES = (("bengali", re.compile(r"bengali|bangla(?!sh)|banglay|banglate", re.I)), ("banglish", re.compile(r"banglish", re.I)),
              ("english", re.compile(r"english|ingreji", re.I)), ("hindi", re.compile(r"hindi", re.I)), ("urdu", re.compile(r"urdu", re.I)),
              ("arabic", re.compile(r"arabic", re.I)), ("spanish", re.compile(r"spanish", re.I)), ("french", re.compile(r"french", re.I)),
              ("german", re.compile(r"german", re.I)), ("japanese", re.compile(r"japanese", re.I)), ("chinese", re.compile(r"chinese", re.I)))
# What a prohibition forbids, when its words name one checkable thing; two at once ("don't delete without asking")
# can be read two ways and are left unclassified, as are things no journal shows ("don't touch the backup").
_FORBIDS = (("ask", re.compile(r"\b(?:ask\w*|confirm\w*|question\w*|permission|jigg?es\w*|jiggasha)\b", re.I)),
            ("push", re.compile(r"\bpush\w*\b", re.I)), ("commit", re.compile(r"\bcommit\w*\b", re.I)),
            ("install", re.compile(r"\binstall\w*\b", re.I)), ("browser", re.compile(r"\bbrowser\b", re.I)),
            ("web", re.compile(r"\b(?:internet|the web|online|web search|network)\b", re.I)))
_REMINDS = re.compile(r"\b(?:remind\w*|reminder|alarm|wake me|schedule\w*|mone koriye|mone kor(?:iye|ie) di\w*|alarm dao)\b", re.I)
# a question about the present or the web: the answer must rest on a reading, not on the model's memory
_PRESENT = re.compile(r"\b(?:latest|news|current(?:ly)?|right now|today|tonight|this (?:week|month|year)|look up|search|find out|research|"
                      r"cite|sources?|weather|price|score|ajker|ajke|ekhon|khobor)\b", re.I)
CRITERION_KINDS = ("final_form", "final_limit", "final_language", "file_changed", "file_read", "tool_used", "patch_applied", "not_done",
                   "scheduled", "change_verified", "send_confirmed", "sourced")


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
    for rx in (claims._WRITE_TO, claims._PATH_THEN_WRITE):  # "write ... into P", "P e likho": the file is to be written
        for m in rx.finditer(raw):
            add("write_target", m.group(1).rstrip(".,;:"), " ".join(m.group(0).split())[-WORDS_MAX:])
    written = {i["value"] for i in out if i["what"] == "write_target"}
    for item in [i for i in out if i["what"] == "path"]:
        at = raw.find(item["words"])
        if at <= 0 or item["words"] in written:
            continue
        start = max(0, at - 100)
        start += max(raw[start:at].rfind(c) for c in ".!?;\n") + 1  # the sentence the path stands in, up to the path
        m = _READS.search(raw[start:at])
        if m:
            add("read_target", item["words"], " ".join(raw[start + m.start():at + len(item["words"])].split())[-WORDS_MAX:])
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


def _parts(raw: str) -> List[str]:
    """The request cut into its ordered parts, each a cut of its own words; one part when no words order it. A
    request that carries a diff or a long paste is one part: what is pasted is data, not a list of instructions."""
    if not raw or len(raw) > claims.PASTE_CHARS or _HOLDS_A_DIFF.search(raw):
        return [raw] if raw else []
    marks = list(_LIST_ITEM.finditer(raw))
    if len(marks) >= 2:  # a list: its items are the parts, the line that introduces it is a heading
        return [raw[m.end():(marks[i + 1].start() if i + 1 < len(marks) else len(raw))].strip() for i, m in enumerate(marks)]
    numbers = list(_INLINE_NUMBER.finditer(raw))
    if len(numbers) >= 2 and [int(m.group(1)) for m in numbers] == list(range(1, len(numbers) + 1)):  # "1) x 2) y"
        return [raw[m.end():(numbers[i + 1].start() if i + 1 < len(numbers) else len(raw))].strip(" ,;") for i, m in enumerate(numbers)]
    parts, start = [], 0
    for m in _NEXT_PART.finditer(raw):
        head = raw[start:m.start()]
        if not head.strip() or (re.search(r"\bthen\b", m.group(0), re.I) and _CONDITION.search(head)):
            continue  # "if it fails then tell me" is one part
        parts.append(head)
        start = m.end()
    parts.append(raw[start:])
    parts = [p.strip(" \t\n,;") for p in parts]
    if len(parts) > 1:
        parts[0] = _FIRST.sub("", parts[0], count=1)
    return [p for p in parts if p] or [raw]


def _steps(raw: str) -> List[dict]:
    out: List[dict] = []
    for n, part in enumerate(_parts(raw)[:STEPS_MAX], 1):
        leans = n > 1 and bool(_points_at(part) or _PRODUCT.search(part))
        out.append({"n": n, "do": _cut(part), "depends_on": [n - 1] if leans else []})
    return out


def _limit(value: str) -> Optional[dict]:
    """{"op": max|min|exact, "n", "unit"} for a count that limits the final answer, else None ("three files", "5 times"
    and "two birds" limit something else). In text units a bare number is an upper bound ("in three sentences", "3
    line e"); of listed things it is the number asked for ("three examples")."""
    m = _LIMIT.match(" ".join(str(value or "").lower().split()))
    if not m:
        return None
    n = int(m.group("n")) if m.group("n").isdigit() else _NUMBERS.get(m.group("n"))
    unit = m.group("unit")
    text_unit = _TEXT_UNITS.get(unit)
    if n is None or not (text_unit or unit in _ITEM_UNITS):
        return None
    op = (m.group("op") or "").split()[0:2]
    word = " ".join(op)
    if word.startswith(("at least", "minimum")):
        how = "min"
    elif word.startswith("exactly"):
        how = "exact"
    elif word or text_unit:
        how = "max"
    else:
        how = "exact"
    return {"op": how, "n": n, "unit": text_unit or "item"}


def _forbids(words: str) -> Optional[str]:
    found = [name for name, rx in _FORBIDS if rx.search(words)]
    if any(m.group(0).lower() not in _NOT_DESTRUCTIVE for m in permissions.DESTRUCTIVE_VERBS.finditer(words)):
        found.append("destructive")
    if permissions.SEND_VERBS.search(words):
        found.append("send")
    return found[0] if len(found) == 1 else None


def criteria_of(record: Dict[str, Any]) -> List[dict]:
    """What must be true at the end for the request to count as done, from the record's `explicit` and `inferred`
    lists and its `goal` only. Each criterion names how it is checked (`kind`, one of CRITERION_KINDS), where it comes
    from (`source`: "explicit" with the request's words, "inferred" with the basis of the assumption) and the value
    the check needs. A small-talk request yields none: nothing in it can be held to anything."""
    out: List[dict] = []
    explicit, inferred = record.get("explicit") or [], record.get("inferred") or []

    def add(kind: str, what: str, source: str, words: str, value: Any = None) -> None:
        if not any(c["kind"] == kind and c["value"] == value for c in out):
            out.append({"id": f"c{len(out) + 1}", "what": what, "kind": kind, "source": source, "words": words, "value": value})

    roles = {i["value"]: i["what"] for i in explicit if i["what"] in ("write_target", "read_target")}
    effect = next((i for i in inferred if i["what"] == "effect"), None)
    if effect:
        # "list the folder but don't delete anything": the word the effect was read from stands only inside a
        # prohibition, so it names what must NOT happen. Nothing is assumed to be changed or sent on its account.
        word = (re.search(r'"([^"]+)"', effect["basis"]) or [None, ""])[1].lower()
        goal = str(record.get("goal") or "").lower()
        if word and goal.count(word) <= sum(str(i["words"]).lower().count(word) for i in explicit if i["what"] == "prohibition"):
            effect = None
    reminds = bool(_REMINDS.search(str(record.get("goal") or "")))
    for i in explicit:
        what, value, words = i["what"], i["value"], i["words"]
        if what == "answer_form":
            add("final_form", f"the final answer is {value}", "explicit", words, value)
        elif what == "count":
            limit = _limit(value)
            if limit:
                bound = {"max": "at most", "min": "at least", "exact": "exactly"}[limit["op"]]
                add("final_limit", f"the final answer has {bound} {limit['n']} {limit['unit']}(s)", "explicit", words, limit)
        elif what == "language":
            language = next((name for name, rx in _LANGUAGES if rx.search(str(value))), None)
            if language:
                add("final_language", f"the final answer is in {language}", "explicit", words, language)
        elif what == "write_target":
            add("file_changed", f"{value} is written, and read back or tested afterwards", "explicit", words, value)
        elif what == "read_target":
            add("file_read", f"{value} is read by a tool", "explicit", words, value)
        elif what == "tool":
            add("tool_used", f"the {value} tool is called and succeeds", "explicit", words, value)
        elif what == "patch":
            add("patch_applied", "the given patch is applied as given: " + ", ".join(value), "explicit", words, list(value))
        elif what == "prohibition":
            add("not_done", f'what the words forbid is not done: "{words}"', "explicit", words, _forbids(words))
        elif what == "time" and reminds:
            add("scheduled", f"a reminder or a background task is set ({value})", "explicit", words, value)
    for i in explicit:  # a named file with no words for what to do with it: its role follows from the assumed effect
        if i["what"] == "path" and i["words"] not in roles:
            if effect and effect["value"] == "changes something":
                add("file_changed", f"{i['words']} is changed, and read back or tested afterwards", "inferred", effect["basis"], i["words"])
            elif not effect:
                add("file_read", f"{i['words']} is read by a tool", "inferred", "the request names the file and asks for no change", i["words"])
    if effect and effect["value"] in ("changes something", "destroys something"):
        add("change_verified", "what was changed is read back or tested after the change", "inferred", effect["basis"], effect["value"])
    elif effect and effect["value"] == "sends something out":
        add("send_confirmed", "what was sent is confirmed by the send ledger", "inferred", effect["basis"], effect["value"])
    kind = next((i for i in inferred if i["what"] == "kind"), None)
    present = _PRESENT.search(str(record.get("goal") or ""))
    if kind and kind["value"] == "research" and present and not effect:
        add("sourced", "the answer rests on a successful reading tool, not on the model's memory", "inferred",
            f'{kind["basis"]}; "{present.group(0).lower()}" asks about the present or the web', "research")
    return out[:ITEMS_MAX * 2]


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
    record = {"goal": _cut(raw, GOAL_MAX), "kind": kind, "level": level["level"], "explicit": explicit[:ITEMS_MAX],
              "inferred": inferred[:ITEMS_MAX + 2], "ambiguities": ambiguities[:ITEMS_MAX], "confidence": confidence, "why": why,
              "clarify": clarify, "steps": _steps(raw)}
    record["criteria"] = criteria_of(record)  # from the record as journaled, so a reader of the journal can rebuild them
    return record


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
