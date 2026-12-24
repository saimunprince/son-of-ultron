"""SYRAX long-term memory.

Two stores in backend/config (gitignored, mode 0600):
- memory.json   : lasting facts about the human (name, likes, projects, rules)
- history.jsonl : the last completed exchanges, so a restart does not wipe context

Both are injected into the system prompt at the start of every task, and the
agent manages facts itself with the remember / recall / forget tools.

Inspection, correction and export (2026-10-25): `MemoryStore.facts()` carries each fact's provenance (type, confidence,
basis, created, last_used, uses) for the memory panel; `correct` lets the human rewrite one fact in place (journaled
as `knowledge.updated` with `previous`); `export` writes config/exports/memory-<stamp>.json (gitignored), also reachable
as `python -m syrax.memory --export [path]`.

Retrieval (audit 2026-12-24). Recall ranked a fact by the raw count of words it shares with the query, so "the",
"owner" and "human" matched every fact, and the facts near in meaning were appended after every word hit. Now the
word score weighs each shared word by how rare it is among the facts (`ranked`), function words of English and
Banglish do not count, and the word ranking and the meaning ranking are fused in one place (`hybrid`, reciprocal
rank fusion). `syrax.membench` measures it. The prompt block always carries the owner's rules and preferences
(`prompt_block`), and two statements of the human about the same single-valued thing ("lives in Dhaka", then
"lives in Chittagong") no longer both stay ACTIVE (`_slot`).

What may leave this computer (audit 2026-12-24). Why: the prompt block and the results of `recall` went to whichever
brain answered, mostly a cloud one, so every fact about the owner's life was sent to a provider with every task.
What: each row has a `reach`, `local` or `cloud` (`reach_of`, pure code): rules and preferences say how SYRAX must
behave and are `cloud`, unless their words fall into a sensitive category (`SENSITIVE`); facts and observations are
about the owner's life and are `local`; a `reach:cloud` / `reach:local` tag is the owner's own decision for one row
(`MemoryStore.set_reach`, or `remember` with `share` when the human's own words allow it); SYRAX_MEMORY_CLOUD is the
switch for all of it (`strict`, `all`, `none`). This module only says which text is private (`privacy.mark`); what a
brain receives is decided per call, where the brain is known (privacy.py).
"""

from __future__ import annotations

import json
import math
import os
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from pydantic import Field

from app.config import PROJECT_ROOT
from app.tool.base import BaseTool

MEMORY_FILE = Path(os.getenv("SYRAX_MEMORY_FILE", PROJECT_ROOT / "config" / "memory.json"))
HISTORY_FILE = Path(os.getenv("SYRAX_HISTORY_FILE", PROJECT_ROOT / "config" / "history.jsonl"))
# Audit 2026-12-24: MAX_FACTS was 300 and was the LOAD limit of `facts()`, so the 301st-oldest fact left recall, the
# dedupe of `remember` and the rule check without a word. Every fact is loaded now (a few thousand short rows is one
# indexed read of a few milliseconds; journal.human_facts allows this many); the prompt keeps its own, smaller caps.
MAX_FACTS = 5000
# The prompt block (audit 2026-12-24). It took the newest PROMPT_FACTS rows BEFORE grouping by type, and autofacts
# can add 25 rows a day: a rule the owner set months ago silently left every prompt. Rules and preferences are how the
# owner wants SYRAX to behave, so all of them are in the block (the newest PROMPT_RULES / PROMPT_PREFERENCES when
# there are more); PROMPT_FACTS is the room for facts, then observations. PROMPT_MEMORY_CHARS bounds the whole
# section: 140 rows of the usual 60-80 characters fit in it, and a memory of 400-character rows cannot balloon the
# prompt (about 3,000 tokens at most). Under the cap, rules are written first, then preferences, facts, observations.
PROMPT_FACTS = 60
PROMPT_RULES = 40
PROMPT_PREFERENCES = 40
PROMPT_MEMORY_CHARS = 12000
OBSERVATION_DAYS = 30  # an observation not confirmed or used for this long leaves the prompt (it is still recalled)
PROMPT_EXCHANGES = 6
MAX_HISTORY = 200

# Secret words match as whole words (plural s allowed), 2026-10-27 review: the bare substrings refused "Prince loves
# hotpot." (otp), "Prince's sister is a secretary." (secret) and "Prince is learning tokenizers." (token). A letter
# is the only thing that glues a word on: "access_token", "SECRET_KEY", "otp123456" still match, and so does a
# camelCase name ("githubToken", "dbPassword"), case-sensitively.
_SECRET = re.compile(
    r"(?<![a-z])(password|passwd|api[_ -]?key|secret|token|otp|pin code|credit card|cvv)s?(?![a-z])"
    r"|(?-i:[a-z0-9](?:Password|Passwd|ApiKey|Secret|Token|Otp|Cvv)s?(?![a-z]))"
    r"|\bsk-[A-Za-z0-9]|\bgsk_|\bAIza",
    re.I,
)


# Typed memory (2026-10-14): what the human SAID is kept apart from what SYRAX INFERRED, so an
# inference never speaks with the weight of the human's own words. Stored as a `type:<t>` tag on the
# knowledge row (no schema change); rows from before carry no tag and read as facts.
TYPES = ("fact", "preference", "rule", "observation")

# What may leave this computer (audit 2026-12-24). One table: the category's name, and the words that put a row in it.
# The name is what a cloud brain is told in place of the row ("kept on this computer: health"), so it says nothing
# of the content. The words are English and the Banglish a Bangladeshi owner writes for the same thing. They are kept
# narrow on purpose: a rule that is wrongly withheld is a rule a cloud brain cannot follow, so "money" or "payment"
# alone ("ask before any payment") is no disclosure, a salary or a bank is; "health check", "font family", "address
# me as", "my phone" and "child process" are not about the owner's life; Banglish forms of address ("bhai", "apu")
# are not family. A fact or an observation is local whatever its words; the table decides for rules and preferences.
SENSITIVE: Tuple[Tuple[str, "re.Pattern"], ...] = (
    ("health", re.compile(
        r"\b(my health|health (?:issue|problem|condition)s?|diabet\w*|allerg\w*|asthma\w*|cancer|illness\w*|disease\w*|diagnos\w*|"
        r"medicines?|medicat\w*|pills?|insulin|doctors?|hospitals?|clinics?|surger\w*|therap\w*|depress\w*|anxiety|pregnan\w*|"
        r"blood (?:pressure|sugar|group|type)|prescri\w*|disabilit\w*|disabled|migraine\w*|symptoms?|"
        r"oshukh|osukh|oshudh|osudh|daktar|dactar|hashpatal|haspatal)\b", re.I)),
    ("money", re.compile(
        r"\b(salar\w+|income|earns?|earned|earning|net worth|savings account|bank\w*|debts?|loans?|mortgage|credit card|"
        r"debit card|card number|iban|swift code|account balance|bkash|nagad|beton|bokeya|rin)\b"
        r"|(?:৳|\$|€|£)\s?\d|\b\d[\d,.]*\s?(?:taka|tk|bdt|usd|dollars?|euros?|lakh|crore)\b", re.I)),
    ("address and location", re.compile(
        r"\b((?:home|work|office|house|postal|mailing|my|his|her|their) address\w*|postcode|post code|zip code|"
        r"house (?:no|number)\b\.?|road (?:no|number)\b\.?|flat (?:no|number)\b\.?|gps coordinates|latitude|longitude|"
        r"lives? (?:in|at|on)|living (?:in|at)|resides?|home ?town|thikana|basa|bari|thaki)\b", re.I)),
    ("contact and identity numbers", re.compile(
        # an email address; nine digits or more in a row of digits (a phone or an id number; a date has eight)
        r"[\w.+-]+@[\w-]+\.[\w.-]+|(?<![\w.-])\+?\d(?:[\s().-]?\d){8,}(?![\w-])"
        r"|\b((?:phone|mobile|telephone|whatsapp|imo) (?:number|no)\b\.?|my number is|username|user ?id|"
        r"account (?:name|id|number|no)|nid|national id|passport\w*|tin number|tax (?:id|number|file)|ssn|social security|"
        r"driving licen[cs]e|birth certificate)\b", re.I)),
    ("family and relationships", re.compile(
        r"\b(wife|husband|spouse|partner|girlfriend|boyfriend|fiancee?|married|marriage|wedding|divorc\w*|sons?(?![ -]of[ -]ultron)|"
        r"daughters?|child(?! process)|children|kids?|baby|mother|father|mom|mum|dad|parents?|brothers?|sisters?|uncles?|aunts?|"
        r"cousins?|grand(?:mother|father|parents?|ma|pa)|(?<!font )(?<!font-)family|in a relationship|"
        r"bou|stri|shami|chele|meye|baba|maa|amma|ammu|abbu|abba|poribar|biye)\b", re.I)),
    ("religion, politics and sexuality", re.compile(
        r"\b(religio\w*|muslim\w*|islam\w*|hindu\w*|christian\w*|buddhis\w*|jewish|atheis\w*|agnostic|pray|prays|prayers?|praying|"
        r"namaz|namaj|roza|ramadan|ramzan|mosque|church|temple|politic\w*|political party|bnp|awami|jamaat|"
        r"sexual\w*|gay|lesbian|bisexual|queer|transgender|dhormo|rajniti)\b", re.I)),
    ("date of birth and age", re.compile(
        r"\b(born|birthdays?|birth date|date of birth|dob|\d{1,3}[- ]years?[- ]old|age is|aged \d{1,3}|"
        r"jonmodin|jonmo din|boyosh|boyos)\b", re.I)),
    ("employer and legal matters", re.compile(
        r"\b(employer|employed (?:at|by)|works? at|working at|job at|boss|lawyers?|lawsuit\w*|court|legal|police|arrest\w*|"
        r"visa|immigration|sued|fired|resign\w*|chakri|mamla|ukil)\b", re.I)),
)
REACHES = ("local", "cloud")
OWNER_SWITCH = "the owner's switch (SYRAX_MEMORY_CLOUD=none)"
PINNED = "kept local by the owner"


def memory_cloud() -> str:
    """SYRAX_MEMORY_CLOUD, read on every call: `strict` (the default: `reach_of`'s rule), `all` (every row may go to
    a cloud brain: how it was before, the owner's explicit choice) or `none` (no row at all, not even a rule)."""
    mode = (os.getenv("SYRAX_MEMORY_CLOUD") or "strict").strip().lower()
    return mode if mode in ("strict", "all", "none") else "strict"


def sensitive(text: str) -> Optional[str]:
    """The name of the first sensitive category `text` falls into ("health", "money", ...), None for none."""
    text = str(text or "")
    if _SECRET.search(text):
        return "a secret"
    for name, pattern in SENSITIVE:
        if pattern.search(text):
            return name
    return None


def reach_tag(tags) -> Optional[str]:
    """The owner's decision for one row: "cloud" or "local" from its `reach:` tag, None when they made none."""
    for t in tags or []:
        if str(t).startswith("reach:") and str(t)[6:] in REACHES:
            return str(t)[6:]
    return None


def reach_of(text: str, kind: str = "fact", tags=None) -> Tuple[str, Optional[str]]:
    """(reach, why) of one remembered row: ("cloud", None) when it may be sent to a cloud brain, ("local", the reason
    in a few words) when it never leaves this computer. The reason names a category, never the content."""
    mode = memory_cloud()
    if mode == "all":
        return "cloud", None
    if mode == "none":
        return "local", OWNER_SWITCH
    said = reach_tag(tags)
    if said == "local":
        return "local", PINNED
    if said == "cloud":
        return "cloud", None
    if origin_of(tags) in HIDDEN_ORIGINS:
        return "cloud", None  # a quality case's own row is a test fixture, not the owner's life
    category = sensitive(text)
    if kind in ("rule", "preference"):
        return ("local", f"a {kind} about {category}") if category else ("cloud", None)
    return "local", category or ("an observation about the owner" if kind == "observation" else "a fact about the owner")


# The human's own words that let memory go to a cloud brain: for one row for good (`remember` with `share`), or for
# the rows a request needs, for that one task (privacy.consented). The model alone can never say this. A refusal
# ("don't send this to the cloud") has the same words with a "not" before them and is never a permission.
_CLOUD_OK = re.compile(
    r"\b(?:you (?:can|may)|it(?:'s| is) (?:fine|ok|okay) to|feel free to|ok(?:ay)? to|allowed to)\s+(?:share|send|give|tell|show|use)\b[^.!?\n]{0,60}?\b(?:cloud|online|gemini|groq|openai|chatgpt|claude)\b"
    r"|\b(?:share|send|give)\s+(?:this|that|it|them|these)\s+(?:with|to)\s+(?:the\s+)?(?:cloud|online)\b"
    r"|\buse (?:the |a )?cloud (?:model|brain|ai)s?\b[^.!?\n]{0,30}?\b(?:fine|ok|okay|allowed|no problem)\b"
    r"|\b(?:fine|ok|okay|no problem)\b[^.!?\n]{0,30}?\buse (?:the |a )?cloud (?:model|brain|ai)s?\b"
    r"|\bcloud\s*(?:e|te|ke)\s+(?:pathao|pathate paro|pathaite paro|pathiye dao|dite paro|dao|share koro|share korte paro|bolte paro)\b"
    r"|\bcloud (?:model|brain)\s*(?:ke|e|ta)?\s*(?:use|babohar|bebohar) (?:koro|korte paro)\b", re.I)
_CLOUD_NOT = re.compile(r"\b(?:don'?t|do not|never|not|no|na|koro na|korba na|pathao na|pathaba na|dio na|diba na)\b", re.I)


def said_cloud_ok(said: Optional[str]) -> bool:
    """True when the human's own words allow a cloud brain to receive memory ("you can share this with cloud models",
    "use the cloud model, it's fine", "eta cloud e pathate paro"). A sentence that also refuses ("do not", "na") is
    no permission: when the words can be read both ways, nothing is released."""
    for sentence in re.split(r"(?<=[.!?।])\s+|\n+", str(said or "")):
        m = _CLOUD_OK.search(sentence)
        if m and not _CLOUD_NOT.search(sentence[:m.start()] + " " + sentence[m.end():]) and not _CLOUD_NOT.search(m.group(0)):
            return True
    return False
_PREFERENCE = re.compile(r"\b(prefers?|likes?|loves?|hates?|dislikes?|enjoys?|favou?rite|wants?|would rather|rather than)\b", re.I)
_RULE = re.compile(r"(^|\b)(always|never|don't|do not|must|should|only)\b.*\b(you|syrax|me|reply|answer|ask|use)\b|\b(call me|address me|speak to me)\b", re.I)


# EVOLUTION_PLAN direction 196 (value-conflict analysis): a request that goes against a rule the owner set ("never
# delete my photos" and "delete the old photos") was carried out like any other. A prohibiting rule whose own words the
# request mostly shares is named to the brain before it acts (agent.py), which says so and asks.
_PROHIBIT = re.compile(r"\b(never|don't|dont|do not|must not|mustn't|no more|stop)\b", re.I)
_RULE_FILLER = {"never", "dont", "don't", "must", "always", "syrax", "please", "ever", "anything", "stop"}


def _stems(text: str) -> set:
    return {w[:-1] if len(w) > 3 and w.endswith("s") else w for w in content_words(text) if w not in _RULE_FILLER}


def rule_conflicts(goal: str, facts: List[dict]) -> List[str]:
    """The owner's prohibiting rules that `goal` seems to go against: at least two of the rule's words (or all of them
    when it has fewer) and at least half of them are in the request."""
    want = _stems(goal)
    out = []
    for f in facts:
        text = str(f.get("text") or "")
        if f.get("type") != "rule" or not _PROHIBIT.search(text):
            continue
        words = _stems(text)
        hit = words & want
        if words and len(hit) >= min(2, len(words)) and len(hit) * 2 >= len(words):
            out.append(text)
    return out


def infer_type(text: str) -> str:
    """fact | preference | rule, from the wording; an observation is never inferred (SYRAX says so itself)."""
    if _RULE.search(text):
        return "rule"
    if _PREFERENCE.search(text):
        return "preference"
    return "fact"


# Memory provenance (2026-10-27 audit: the eval case `remember_fact` wrote "The human's favourite editor is Vim" into the
# owner's memory, re-written 12 times, and nothing told it from the owner's word). `remember` records where a row came
# from: the task_id column and, for any task that is not a human conversation, an "origin:<task kind>" tag. Rows of a
# HIDDEN_ORIGINS kind are stored and exported with their origin, but never reach the owner's view (`facts()`, the
# prompt block, the memory panel, `recall` in a conversation); only a task of that same kind recalls them. Rows
# without an origin tag (the human's conversations, and every row older than this) stay as they are. Autonomous work
# is tagged too, but stays visible: it has no human words, so `remember` files it as a labelled observation anyway.
HIDDEN_ORIGINS = ("eval",)  # a quality case is a test fixture, never the owner speaking
OWNER_ORIGIN = "conversation"
OWN_WORK = ("autonomous", "eval", "background")  # task kinds whose prompt carries nothing of the owner's life


def origin_of(tags) -> Optional[str]:
    """The task kind that wrote a memory row ("origin:<kind>" tag), None for the owner's own (no tag)."""
    for t in tags or []:
        if str(t).startswith("origin:") and len(str(t)) > 7:
            return str(t)[7:]
    return None


def type_of(tags) -> str:
    for t in tags or []:
        if str(t).startswith("type:") and str(t)[5:] in TYPES:
            return str(t)[5:]
    return "fact"


def _words(text: str) -> set:
    return {w for w in re.findall(r"[\w']+", text.lower()) if len(w) > 2}


def _overlap(a: set, b: set) -> float:
    """Jaccard overlap of two word sets, 0..1 (the dedupe threshold is 0.8)."""
    return len(a & b) / max(1, len(a | b))


# A subject replaces the old row only when it names one thing about someone ("Prince's favourite editor", 2+ content
# words). A bare name is no subject (2026-10-27 review: "Prince is a developer." overwrote "Prince was born in Dhaka.",
# so every "The human is X" collapsed into one row); those dedupe by the 0.8 overlap rule only.
SUBJECT_MIN_WORDS = 2


# British and American spellings name the same subject ("favourite colour" and "favorite color", 2026-12-02)
_SPELLING = {"favourite": "favorite", "colour": "color", "colours": "colors", "flavour": "flavor", "honour": "honor",
             "behaviour": "behavior", "neighbour": "neighbor", "organisation": "organization", "programme": "program"}


def _subject(text: str) -> Optional[tuple]:
    m = re.match(r"(.+?)\s+(?:is|are|was|were)\s+", text, re.I)
    if not m:
        return None
    words = {_SPELLING.get(w, w) for w in content_words(m.group(1))}
    return tuple(sorted(words)) if len(words) >= SUBJECT_MIN_WORDS else None


# Memory truth (2026-10-25 audit): `remember` is called by the model, so its text may be the model's own inference
# dressed as the human's words. The tool knows what the human said this task (said_provider, wired by the agent);
# only text grounded in those words is stored as a fact, anything else becomes an observation at half the weight.
GROUNDING = 0.6  # share of the fact's content words that must appear in the human's words
_STOP = {"the", "and", "that", "this", "with", "for", "from", "are", "was", "were", "has", "have", "had", "not", "but",
         "they", "them", "their", "you", "your", "his", "her", "its", "about", "into", "also", "very", "than", "then"}
# Live 2026-12-02 (stress test): "mone rakho amar priyo rong ... sobuj" was filed as an observation (the English fact
# shares no words with Banglish), and an older "teal" preference answered "what is my favourite colour?". Asking in
# Banglish or Bengali to remember is as explicit as "remember".
_EXPLICIT = re.compile(r"\b(remember|memori[sz]e|note that|keep in mind|don'?t forget|do not forget|mone rakh\w*|"
                       r"mone rekh\w*|mone thake\w*|yaad rakh\w*|bhule (?:jeo|jaio|jabe) na|bhulo na)\b"
                       r"|মনে রাখ|মনে রেখ|ভুলে যেও না|ভুলো না", re.I)
# Audit 2026-12-24: the explicit phrase vouched for ANY text when it stood anywhere in what the human said:
# remember("The human is diabetic", said="remember to buy sugar") became the human's own fact at 1.0. The phrase
# vouches only for what it introduces: the text must be grounded in the words that FOLLOW it (`vouched`). The bar is
# EXPLICIT_GROUNDING, a little under GROUNDING, with the subject set aside: "remember that I am vegetarian" is
# stored as "The human is vegetarian", and "I like dark themes" as "Prince prefers dark themes".
# The Banglish and Bengali phrases still vouch as before: the stored sentence is English and shares no word with
# "amar priyo rong sobuj", so there is nothing to measure it against (a known limit, see `vouched`).
EXPLICIT_GROUNDING = 0.5
_EXPLICIT_ENGLISH = re.compile(r"remember|memori[sz]e|note that|keep in mind|don'?t forget|do not forget", re.I)
_SUBJECT_FILLER = {"human", "owner", "user", "person"}
_POINTS_BACK = {"please", "thanks", "thank", "okay"}  # "..., remember that please": the phrase points at what came before
# A row taken automatically from the human's words (autofacts, `via`) is theirs, but nobody asked for it to be kept and
# a small model chose the sentence: it weighs less than an explicit `remember`, so the explicit statement wins.
AUTO_CONFIDENCE = 0.8
AUTO_BASIS = "human's own words, not an explicit remember"
INFERRED_BASIS = "SYRAX inferred from the conversation (remember tool): the human never said this"
OBSERVED_BASIS = "SYRAX observed (remember tool, type observation): an inference, not the human's words"
# `forget` by words: the needle must be a whole word or phrase of at least FORGET_MIN_CHARS (test_memory.test_tools
# forgets "tea", so three letters is the floor), and more than FORGET_MAX_UNNAMED rows go only when the human named them.
FORGET_MIN_CHARS = 3
FORGET_MAX_UNNAMED = 5
_SWEEP = re.compile(r"\b(everything|all)\b", re.I)
_NARROWED = re.compile(r"\b(everything|all)\s+(about|on|regarding|concerning)\b", re.I)


class ForgetRefused(ValueError):
    """`forget` turned the call down; str(e) says why (needle too short, or too many rows for words the human never said)."""


class CorrectRefused(ValueError):
    """`correct` turned the call down; str(e) says why (empty or secret-looking text, or no remembered fact with that id)."""


CORRECTED_BASIS = "human corrected (UI)"


def export_dir() -> Path:
    """backend/config/exports (gitignored), or SYRAX_EXPORT_DIR; read at call time so a test can point it elsewhere."""
    return Path(os.getenv("SYRAX_EXPORT_DIR") or PROJECT_ROOT / "config" / "exports")


def _redacted(obj):
    """`obj` with every string leaf run through agent.py's CREDENTIAL mask (imported lazily: agent.py imports this module).
    Dicts, lists and scalars keep their shape, so the exported JSON stays valid."""
    from syrax.agent import CREDENTIAL

    def walk(x):
        if isinstance(x, str):
            return CREDENTIAL.sub("[credential masked]", x)
        if isinstance(x, dict):
            return {k: walk(v) for k, v in x.items()}
        if isinstance(x, (list, tuple)):
            return [walk(v) for v in x]
        return x

    return walk(obj)


def _normal(text: str) -> str:
    return " ".join(re.findall(r"[\w']+", str(text or "").lower()))


def content_words(text: str) -> set:
    return _words(text) - _STOP


def grounded(text: str, said: str) -> bool:
    """True when `text` is in the human's own words: a normalized substring of what they said, or at least GROUNDING of
    its content words appear there."""
    t, s = _normal(text), _normal(said)
    if not t or not s:
        return False
    if t in s:
        return True
    mine = content_words(text)
    return bool(mine) and len(mine & _words(said)) / len(mine) >= GROUNDING


def _stem_set(text: str) -> set:
    """The words of `text` in one form: no possessive 's, one spelling, no plural s (so "editors" is "editor")."""
    out = set()
    for w in _words(text):
        w = w[:-2] if w.endswith("'s") else w.strip("'")
        w = _SPELLING.get(w, w)
        out.add(w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w)
    return out


def vouched(text: str, said: str) -> bool:
    """True when an explicit "remember ..." of the human covers `text` (audit 2026-12-24): at least
    EXPLICIT_GROUNDING of the text's content words, its subject set aside, stand in the words that follow the phrase.
    A phrase with nothing after it ("I am allergic to peanuts. Remember that.") points back, and the text is measured
    against everything the human said. A Banglish or Bengali phrase vouches by itself: the stored English sentence
    cannot be measured against those words. That limit is known: there, the model's sentence is taken at its word."""
    mine = {w for w in _stem_set(text) if w not in _STOP} - _SUBJECT_FILLER
    for m in _EXPLICIT.finditer(said or ""):
        if not _EXPLICIT_ENGLISH.fullmatch(m.group(0)):
            return True
        tail = said[m.end():]
        if not content_words(tail) - _POINTS_BACK:
            tail = said
        if grounded(text, tail) or (mine and len(mine & _stem_set(tail)) / len(mine) >= EXPLICIT_GROUNDING):
            return True
    return False


# Retrieval by words (audit 2026-12-24). The old score was len(query words & fact words): no word was worth more than
# another, so a query's "the", "owner" or "what" pulled in every fact. Function words of English and Banglish are
# set aside (`_words` already drops everything of one or two letters: a, is, of, to, my, er, ki, ta), and each
# remaining shared word counts by its rarity among the facts searched (the BM25 form of IDF: a word in one fact of
# forty weighs about 3.3, a word in half of them 0.7).
_RECALL_STOP = _STOP | {
    "human", "owner", "user", "what", "which", "who", "whom", "whose", "where", "when", "why", "how", "does", "did",
    "tell", "know", "there", "here", "some", "any", "can", "could", "would", "will", "shall", "our", "she", "him",
    "ami", "amar", "amake", "amader", "amra", "tumi", "tomar", "tomra", "apni", "apnar", "kon", "koto", "kothay",
    "keno", "kivabe", "ache", "hoy", "holo", "kore", "bolo", "jano", "eta", "ota", "ebong", "theke", "jonno"}
RRF_K = 60  # reciprocal rank fusion's constant (Cormack, Clarke and Buettcher 2009): score = sum of 1 / (60 + rank)


def _terms(text: str) -> set:
    """The words a fact or a query is searched by: `_stem_set` of what is not a function word."""
    return _stem_set(" ".join(w for w in re.findall(r"[\w']+", str(text or "").lower())
                              if w not in _RECALL_STOP and (w[:-2] if w.endswith("'s") else w) not in _RECALL_STOP))


def word_scores(query: str, facts: List[dict]) -> List[float]:
    """One score per fact: the sum of the IDF weights of the words it shares with `query`, 0.0 for none. A query made
    of function words only ("who am I") is searched by its plain words, so it still finds what the old count found."""
    q, docs = _terms(query), [_terms(f.get("text", "")) for f in facts]
    if not q:
        q, docs = _words(query), [_words(f.get("text", "")) for f in facts]
    n = len(docs)
    idf = {}
    for w in q:
        df = sum(1 for d in docs if w in d)
        idf[w] = math.log(1.0 + (n - df + 0.5) / (df + 0.5))
    return [sum(idf[w] for w in sorted(q & d)) for d in docs]  # sorted: one order of summing, so equal sets tie exactly


def ranked(query: str, facts: List[dict]) -> List[dict]:
    """The facts that share a counted word with `query`, best first by `word_scores`; equal scores go to the newer
    fact, then to the surer one. `facts` is oldest first (`MemoryStore.facts`)."""
    scored = [(s, f.get("created") or 0.0, f.get("confidence") or 0.0, i, f)
              for i, (s, f) in enumerate(zip(word_scores(query, facts), facts)) if s > 0]
    return [x[4] for x in sorted(scored, key=lambda x: (-x[0], -x[1], -x[2], -x[3]))]


def hybrid(query: str, facts: List[dict], near_ids: Optional[List[str]] = None, limit: int = 15) -> List[dict]:
    """Word ranking and meaning ranking fused by reciprocal rank fusion (audit 2026-12-24). `near_ids` are the ids
    of the facts the embedding model holds near the query, best first (`meaning.near` over `meaning.scores`); a fact
    scores 1 / (RRF_K + rank) in each ranking it is in. So a fact both rankings name comes first, and the fact
    nearest in meaning stands beside the best word hit instead of after the last one. Equal scores go to the fact
    the meaning ranking names: its bar is high (meaning.MIN_SIM), while one shared word is enough for a word hit.
    Without `near_ids` (no model) the result is exactly the word ranking."""
    words = ranked(query, facts)
    by_id = {str(f["id"]): f for f in facts}
    near = [str(i) for i in (near_ids or []) if str(i) in by_id]
    if not near:
        return words[:limit]
    score: dict = {}
    word_rank = {str(f["id"]): r for r, f in enumerate(words, 1)}
    near_rank = {i: r for r, i in reversed(list(enumerate(near, 1)))}  # the first place of an id named twice
    for i, r in word_rank.items():
        score[i] = 1.0 / (RRF_K + r)
    for i, r in near_rank.items():
        score[i] = score.get(i, 0.0) + 1.0 / (RRF_K + r)
    far = len(facts) + 1
    order = sorted(score, key=lambda i: (-score[i], near_rank.get(i, far), word_rank.get(i, far)))
    return [by_id[i] for i in order][:limit]


# Same slot (audit 2026-12-24). "The owner lives in Dhaka" and, later, "The owner lives in Chittagong" share no
# `_subject` and only 0.6 of their words, so both stayed ACTIVE and the prompt stated both. A statement of one of the
# forms below names ONE value for its subject: the newer statement of the human replaces the older (which stays as a
# SUPERSEDED row). Deliberately narrow: only verbs that take one value. "likes tea" / "likes coffee", "has a brother
# named A" / "has a sister named B", "knows Python" / "knows Go" can all be true together and are never merged.
# "X's <attribute> is ..." (favourite editor, birthday, age) is already one subject for `_subject`.
_SLOT_FORMS = (
    # (relation, pattern, the value must be a name: "lives in a flat" and "works at night" are not places)
    ("lives in", re.compile(r"(?P<s>.+?)\s+(?:now\s+|currently\s+)?(?:lives?|is living|resides?|is based)\s+in\s+(?P<o>.+)", re.I), True),
    ("works at", re.compile(r"(?P<s>.+?)\s+(?:now\s+|currently\s+)?(?:works?|is working|is employed)\s+(?:at|for)\s+(?P<o>.+)", re.I), True),
    ("is called", re.compile(r"(?P<s>.+?)\s+(?:is|are)\s+(?:called|named)\s+(?P<o>.+)", re.I), False),
    ("was born in", re.compile(r"(?P<s>.+?)\s+(?:was|were)\s+born\s+in\s+(?P<o>.+)", re.I), False),
    ("was born on", re.compile(r"(?P<s>.+?)\s+(?:was|were)\s+born\s+on\s+(?P<o>.+)", re.I), False),
    ("age", re.compile(r"(?P<s>.+?)\s+(?:is|are)\s+(?P<o>\d{1,3})\s+years?\s+old", re.I), False),
    # Banglish: "ami Dhaka te thaki", "Prince thake Dhaka te". The verb forms are spelled out: a bare "thak..."
    # also matched the surname Thakur, and two sentences about a Thakur would have replaced each other.
    ("lives in", re.compile(r"(?P<s>.+?)\s+(?:thaki|thake|thako|thaken|thakchi|thakche|thakchen)\s+(?P<o>.+?)\s*(?:\s(?:te|e))?", re.I), False),
    ("lives in", re.compile(r"(?P<s>.+?)\s+(?P<o>\S+(?:\s\S+)?)\s+(?:te|e)\s+(?:thaki|thake|thako|thaken|thakchi|thakche|thakchen)", re.I), False),
)
_PREFERS_OVER = re.compile(r"(?P<s>.+?)\s+prefers?\s+(?P<a>.+?)\s+(?:over|to|rather than)\s+(?P<b>.+)", re.I)
_SAID_WRAP = re.compile(r'the (?:owner|human|user) said:\s*"(?P<q>.+)"', re.I)  # autofacts keeps Banglish as the quote
_SELF = {"human", "owner", "user", "ami", "i"}
SLOT_SUBJECT_WORDS = 4  # a longer "subject" is a sentence ("my friend who moved last year lives in ..."), not a name


def _slot_subject(words: str) -> Optional[tuple]:
    out = []
    for w in re.findall(r"[\w']+", words.lower()):
        w = w[:-2] if w.endswith("'s") else w
        if w not in ("the", "a", "an"):
            out.append("owner" if w in _SELF else w)
    return tuple(out) if 0 < len(out) <= SLOT_SUBJECT_WORDS else None


def _slot(text: str) -> Optional[tuple]:
    """(subject, relation, value) when `text` states the one value of a single-valued thing about its subject, else
    None. Two texts with the same subject and relation and different values contradict each other."""
    t = str(text or "").strip().rstrip(".!। ").strip()
    wrap = _SAID_WRAP.fullmatch(t)
    if wrap:
        t = wrap.group("q").strip().rstrip(".!। ").strip()
    m = _PREFERS_OVER.fullmatch(t)
    if m and _slot_subject(m.group("s")):
        a, b = _normal(m.group("a")), _normal(m.group("b"))
        if a and b:  # the pair is the slot: "tea over coffee" answers "coffee over tea", not "dark over light themes"
            return _slot_subject(m.group("s")), "prefers " + " / ".join(sorted((a, b))), a
    for relation, pattern, named in _SLOT_FORMS:
        m = pattern.fullmatch(t)
        if not m:
            continue
        subject, value = _slot_subject(m.group("s")), m.group("o").strip()
        if subject is None or not _normal(value) or (named and not (value[0].isupper() or value[0].isdigit())):
            continue
        return subject, relation, _normal(value)
    return None


def same_slot(new: str, old: str) -> bool:
    """True when `new` and `old` name different values for the same single-valued thing (`_slot`)."""
    a, b = _slot(new), _slot(old)
    return a is not None and b is not None and a[:2] == b[:2] and a[2] != b[2]


def names(needle: str, said: str) -> bool:
    """True when the human asked for the sweep `forget` was called with: "forget everything about Vim" names the
    rows matching "Vim"; "forget everything" (not narrowed by "about ...") names the whole memory. "forget vim"
    alone names one memory, not six."""
    said, raw = str(said or ""), str(needle or "").strip().lower()
    if not raw or not _SWEEP.search(said):
        return False
    if raw in {"everything", "all", "*"}:
        return not _NARROWED.search(said)
    q, qw = _normal(raw), _words(raw)
    return bool(q) and (q in _normal(said) or bool(qw and qw <= _words(said)))


def _atomic_write(path: Path, data: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(data, encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(path)


class MemoryStore:
    def __init__(self, memory_file: Path = MEMORY_FILE, history_file: Path = HISTORY_FILE):
        self.memory_file = memory_file
        self.history_file = history_file
        self._lock = threading.Lock()

    # ——— facts (journal-backed; memory.json is migrated once, then left alone) ———
    def _journal(self):
        from syrax.journal import get_journal

        return get_journal()

    def _file_facts(self) -> List[dict]:
        try:
            data = json.loads(self.memory_file.read_text(encoding="utf-8"))
            return [f for f in data.get("facts", []) if isinstance(f, dict) and f.get("text")]
        except Exception:
            return []

    def _migrate(self) -> int:
        """Import legacy memory.json facts into the journal exactly once."""
        j = self._journal()
        if j.get_meta(f"facts_migrated:{self.memory_file}") == "1":
            return 0
        n = 0
        if not j.human_facts(limit=1):
            for f in self._file_facts():
                try:
                    j.add_knowledge_sync(f["text"], "human", tags=["memory"], basis="migrated from memory.json (human said)")
                    n += 1
                except Exception:
                    continue
        j.set_meta(f"facts_migrated:{self.memory_file}", "1")
        return n

    @staticmethod
    def _as_fact(k: dict) -> dict:
        # provenance for the memory panel and the export: how the row came to be, how sure, how often it was used
        # audit 2026-12-24: `reach` says whether a cloud brain may receive the row, `reach_why` why not (a category,
        # never the content), `reach_set` the owner's own decision for this row when they made one
        reach, why = reach_of(k["claim"], type_of(k.get("tags")), k.get("tags"))
        return {"id": str(k["id"]), "text": k["claim"], "created": k["created"], "updated": k.get("last_used"),
                "type": type_of(k.get("tags")), "confidence": k.get("confidence"), "basis": k.get("basis"),
                "last_used": k.get("last_used"), "uses": k.get("uses", 0),
                "origin": origin_of(k.get("tags")), "task_id": k.get("task_id"), "status": k.get("status") or "ACTIVE",
                "reach": reach, "reach_why": why, "reach_set": reach_tag(k.get("tags"))}

    def facts(self, origin: Optional[str] = None, everything: bool = False) -> List[dict]:
        """The owner's memory: rows written by a HIDDEN_ORIGINS task (an eval) are left out, unless `origin` is that
        kind (the eval recalls its own rows too) or `everything` (forget)."""
        try:
            self._migrate()
            rows = [self._as_fact(k) for k in self._journal().human_facts(MAX_FACTS)]
        except Exception:
            return [{"id": f.get("id", "?"), "text": f["text"], "created": f.get("created")} for f in self._file_facts()]
        if everything:
            return rows
        return [f for f in rows if f.get("origin") not in HIDDEN_ORIGINS or f.get("origin") == origin]

    def remember(self, text: str, kind: Optional[str] = None, said: Optional[str] = None,
                 origin: Optional[str] = None, task_id: Optional[str] = None, via: Optional[str] = None,
                 share: Optional[bool] = None) -> str:
        """Store `text`. `said` is what the human said this task (None: unknown, the caller vouches for the text):
        a fact, preference or rule that is not grounded in it is stored as an observation (confidence 0.5, basis
        INFERRED_BASIS), never as the human's own word; "remember that ..." from the human keeps what follows it a
        fact (`vouched`). Two statements of the human about one single-valued thing (`same_slot`: "lives in Dhaka",
        then "lives in Chittagong") are one row: the newer text replaces the older, which stays as a SUPERSEDED row.
        `origin` is the kind of the task that calls (None or "conversation": the owner), `task_id` its id; a row from
        any other kind is tagged "origin:<kind>", and a HIDDEN_ORIGINS row only ever updates rows of its own origin.
        `via` names who called when it was not the remember tool (autofacts): the row is the human's own words taken
        automatically, so its basis says so (AUTO_BASIS and `via`) and it weighs AUTO_CONFIDENCE, under an explicit
        `remember`; it never rewrites a row that already says the same at a higher confidence.
        `share` asks that the row may be sent to cloud brains (a `reach:cloud` tag): honoured only when the human's
        own words this task allow it (`said_cloud_ok`; with `said` None the caller vouches). A row that is rewritten
        keeps the decision the owner made for it before."""
        text = " ".join(str(text or "").split())[:400]
        if not text:
            return "Nothing to remember."
        if _SECRET.search(text):
            return "Refused: that looks like a secret (password/key/token). Secrets are never stored."
        kind = kind if kind in TYPES else infer_type(text)
        inferred = False
        if said is not None and kind != "observation" and not (vouched(text, said) or grounded(text, said)):
            kind, inferred = "observation", True
        new = _words(text)
        origin = origin if origin and origin != OWNER_ORIGIN else None
        hidden = origin in HIDDEN_ORIGINS
        tags = ["memory", f"type:{kind}"] + sorted(new)[:6] + ([f"origin:{origin}"] if origin else [])
        released = bool(share) and (said is None or said_cloud_ok(said))
        refused_share = bool(share) and not released
        if kind == "observation":  # SYRAX's own inference: half the weight of the human's word, and labelled so
            conf, basis = 0.5, (INFERRED_BASIS if inferred else OBSERVED_BASIS)
        elif via:
            conf, basis = AUTO_CONFIDENCE, AUTO_BASIS
        else:
            conf, basis = 1.0, "human said (remember tool)"
        if via:
            basis = f"{basis}; {via}"
        if origin:
            basis = f"{basis}; {origin} task {task_id or '?'}"
        with self._lock:
            j = self._journal()
            self._migrate()
            if task_id and j.task(task_id) is None:  # the column is a task reference: an unknown id stays in the basis only
                task_id = None
            # an eval's rows dedupe among themselves: a test fixture never rewrites the owner's memory
            candidates = [f for f in self.facts(origin) if f.get("origin") == origin] if hidden else self.facts()
            for f in candidates:
                old = _words(f["text"])
                subj_new = _subject(text)
                subj_old = _subject(f["text"])
                same_subject = (subj_new is not None and subj_new == subj_old and text != f["text"]) or same_slot(text, f["text"])
                if not same_subject and not (old and new and _overlap(old, new) > 0.8):
                    continue
                if f.get("type") != "observation" and kind == "observation":
                    return f"Kept what the human said: {f['text']} (an observation never overwrites it)"
                if via and _normal(text) == _normal(f["text"]) and (f.get("confidence") or 0.0) > conf:
                    return f"Already remembered: {f['text']} (the human's explicit word stays as it is)"
                # the new row takes the new type and confidence: a human fact over an observation is a fact at 1.0
                keep = "cloud" if released else f.get("reach_set")
                j.update_knowledge_claim_sync(int(f["id"]), text, task_id=task_id, confidence=conf,
                                              tags=tags + ([f"reach:{keep}"] if keep else []), basis=basis)
                self._unmark(f["text"])  # the old text is superseded: nothing still needs to be kept from a brain by it
                was = f" (was an observation, now a {kind} at {conf:.1f})" if f.get("type") == "observation" and kind != "observation" else ""
                where = self._where(released, refused_share)
                return (f"Updated memory: {f['text']} -> {text}{was}{where}" if same_subject else f"Updated memory: {text}{was}{where}")
            if released:
                tags = tags + ["reach:cloud"]
            j.add_knowledge_sync(text, "human", tags=tags, confidence=conf, basis=basis, task_id=task_id)
        aside = f" (kept with the {origin} task, out of the owner's memory)" if hidden else self._where(released, refused_share)
        if inferred:
            return (f"Stored as an observation, not a fact: the human never said this, SYRAX inferred it from the "
                    f"conversation (confidence 0.5). {text}{aside}")
        return f"Remembered ({kind}): {text}{aside}"

    @staticmethod
    def _where(released: bool, refused_share: bool) -> str:
        """What `remember` adds to its answer when it was asked to share a row with cloud models: that it may go, or
        that it stays here because the human never said so. Without `share` the answer reads as it always did."""
        if released:
            return " (the human allowed it: this may be sent to cloud models)"
        return " (kept on this computer: the human did not say it may go to cloud models)" if refused_share else ""

    @staticmethod
    def _unmark(text: str) -> None:
        try:
            from syrax import privacy

            privacy.unmark(text)
        except Exception:  # privacy's own table: a failure there never fails memory
            pass

    def set_reach(self, fact_id, reach: str) -> dict:
        """The owner's decision for one remembered row: "cloud" (it may be sent to cloud brains, whatever its type or
        category) or "local" (it never is). Stored as a `reach:` tag and journaled as `knowledge.updated` with what
        changed (`reach`: from, to); the text, type and confidence stay. Raises CorrectRefused for another value and
        for an id that is no remembered fact. Returns the refreshed fact."""
        reach = str(reach or "").strip().lower()
        if reach not in REACHES:
            raise CorrectRefused(f"Refused: a memory's reach is 'cloud' or 'local', not {reach!r}.")
        fid = str(fact_id or "").strip()
        with self._lock:
            j = self._journal()
            self._migrate()
            row = j.knowledge(int(fid)) if fid.isdigit() else None
            if row is None or row.get("kind") != "human" or row.get("status") == "SUPERSEDED":
                raise CorrectRefused(f"Refused: no remembered fact {fid!r}.")
            before = reach_tag(row.get("tags"))
            tags = [t for t in row.get("tags") or [] if not str(t).startswith("reach:")] + [f"reach:{reach}"]
            updated = j.set_knowledge_tags_sync(int(fid), tags, {"reach": {"from": before, "to": reach}})
        if reach == "cloud":
            self._unmark(updated["claim"])
        return self._as_fact(updated)

    def recall(self, query: str = "", limit: int = 15, origin: Optional[str] = None) -> List[dict]:
        """The facts that share a counted word with `query`, best first (`ranked`: rare words weigh more, function
        words nothing); the latest facts for an empty query."""
        facts = self.facts(origin)
        if not _words(query):
            return facts[-limit:]
        return ranked(query, facts)[:limit]

    def used(self, facts: List[dict]) -> int:
        """Count a use for facts that were read back (audit 2026-12-24: `know` counted its hits, `recall` did not, so
        the self-model's "never read back" was wrong for memory). Never fails the recall that calls it."""
        try:
            return self._journal().touch_knowledge_sync([int(f["id"]) for f in facts if str(f.get("id")).isdigit()])
        except Exception:
            return 0

    def forget(self, query: str, said: Optional[str] = None, origin: Optional[str] = None) -> List[str]:
        """Delete the memories `query` names (a fact id, 'everything', or words matched as whole words). Raises
        ForgetRefused for a needle under FORGET_MIN_CHARS, and when more than FORGET_MAX_UNNAMED rows would go unless
        the human's words (`said`; None = unknown, the caller vouches) name them. A HIDDEN_ORIGINS task (`origin`)
        forgets only its own rows, never the owner's."""
        q = str(query or "").strip().lower()
        if not q:
            return []
        everything = q in {"everything", "all", "*"}
        if not everything and not q.isdigit() and len(q) < FORGET_MIN_CHARS:
            raise ForgetRefused(f"Refused: {query!r} is too short a needle ({FORGET_MIN_CHARS} characters at least): "
                                "it would match too much. Name the memory, or use its id from `recall`.")
        with self._lock:
            facts = self.facts()
            if origin in HIDDEN_ORIGINS:
                facts = [f for f in self.facts(origin) if f.get("origin") == origin]
            if everything:
                hits = facts
            else:
                qw = _words(q)
                whole = re.compile(r"(?<![\w'])" + re.escape(q) + r"(?![\w'])")
                hits = [f for f in facts if f["id"] == q or (qw and qw <= _words(f["text"])) or bool(whole.search(f["text"].lower()))]
            if not hits:
                return []
            if len(hits) > FORGET_MAX_UNNAMED and said is not None and not names(q, said):
                raise ForgetRefused(f"Refused: {len(hits)} memories match {query!r}, more than {FORGET_MAX_UNNAMED}. Forget them one "
                                    f"at a time, or only when the human says 'forget everything about {query}'.")
            gone = self._journal().forget_knowledge_sync([int(f["id"]) for f in hits if str(f["id"]).isdigit()])
            return [g["claim"] for g in gone]

    # ——— inspection: correction and export (2026-10-25) ———
    def correct(self, fact_id, text: str) -> dict:
        """The human rewrites one remembered fact in place (memory panel EDIT). The row keeps its id and type, takes
        the new text at confidence 1.0 with basis CORRECTED_BASIS, and `knowledge.updated` journals `previous` (what
        it replaced); the old text is kept as a SUPERSEDED row pointing at this one (journal.update_knowledge_claim_sync).
        Raises CorrectRefused for an empty or secret-looking text, and for an id that is no remembered fact (unknown, a
        knowledge row of another kind, or an earlier version a correction already replaced). Returns the refreshed fact."""
        text = " ".join(str(text or "").split())[:400]
        if not text:
            raise CorrectRefused("Refused: a corrected memory needs some text (use FORGET to drop it).")
        if _SECRET.search(text):
            raise CorrectRefused("Refused: that looks like a secret (password/key/token). Secrets are never stored.")
        fid = str(fact_id or "").strip()
        with self._lock:
            j = self._journal()
            self._migrate()
            row = j.knowledge(int(fid)) if fid.isdigit() else None
            if row is None or row.get("kind") != "human" or row.get("status") == "SUPERSEDED":
                raise CorrectRefused(f"Refused: no remembered fact {fid!r}.")
            kind = type_of(row.get("tags"))
            tags = ["memory", f"type:{kind}"] + sorted(_words(text))[:6]
            if reach_tag(row.get("tags")):  # the owner's decision about the row's reach stays with the corrected text
                tags.append(f"reach:{reach_tag(row.get('tags'))}")
            updated = j.update_knowledge_claim_sync(int(fid), text, confidence=1.0, tags=tags, basis=CORRECTED_BASIS)
        self._unmark(row["claim"])
        return self._as_fact(updated)

    def export(self, path=None) -> dict:
        """Write every remembered fact (with its provenance) and the conclusion/web knowledge rows with their sources
        to one JSON document, atomically (`_atomic_write`), at `path` or `export_dir()/memory-<YYYYMMDD-HHMMSS>.json`
        (backend/config/exports, gitignored). Returns {path, count, knowledge, exported}. Every entry carries its
        status (ACTIVE / DISPUTED / SUPERSEDED); `superseded_facts` holds the earlier versions corrections replaced,
        each with the id of the fact that replaced it (`superseded_by`).

        Secrets: `remember` already refuses secret-looking text, and the whole document still goes through agent.py's
        CREDENTIAL mask (`_redacted`), so a key that slipped into a conclusion, an excerpt or a URL leaves the file as
        "[credential masked]"."""
        from syrax.journal import _git_head

        with self._lock:
            j = self._journal()
            self._migrate()
            facts = []
            for k in j.human_facts(MAX_FACTS):
                f = self._as_fact(k)
                if k.get("source_url"):
                    f["source_url"] = k["source_url"]
                facts.append(f)
            superseded = [{"id": k["id"], "text": k["claim"], "status": k["status"], "superseded_by": k.get("superseded_by"),
                           "type": type_of(k.get("tags")), "confidence": k.get("confidence"), "basis": k.get("basis"),
                           "created": k["created"]}
                          for k in j.knowledge_of_kind(("human",), limit=5000) if k.get("status") == "SUPERSEDED"]
            knowledge = [{"id": k["id"], "kind": k["kind"], "text": k["claim"], "confidence": k["confidence"],
                          "basis": k["basis"], "sources": k["sources"], "source_url": k.get("source_url"),
                          "source_title": k.get("source_title"), "question": k.get("question"), "tags": k["tags"],
                          "created": k["created"], "last_used": k.get("last_used"), "uses": k.get("uses", 0),
                          "status": k.get("status") or "ACTIVE", "verified_at": k.get("verified_at"),
                          "superseded_by": k.get("superseded_by")}
                         for k in j.knowledge_of_kind(("conclusion", "web"))]
            now = time.time()
            doc = _redacted({
                "exported": datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds"), "exported_ts": now,
                "git_head": _git_head(j.repo_root), "count": len(facts), "facts": facts, "superseded_facts": superseded,
                "knowledge_count": len(knowledge), "knowledge": knowledge,
            })
            out = Path(path) if path else export_dir() / time.strftime("memory-%Y%m%d-%H%M%S.json", time.localtime(now))
            _atomic_write(out, json.dumps(doc, indent=2, ensure_ascii=False) + "\n")
        return {"path": str(out), "count": len(facts), "knowledge": len(knowledge), "exported": doc["exported"]}

    # ——— conversation history ———
    def add_exchange(self, user: str, reply: str) -> None:
        user, reply = (user or "").strip(), (reply or "").strip()
        if not user or not reply:
            return
        line = json.dumps({"ts": time.time(), "user": user[:600], "reply": reply[:600]}, ensure_ascii=False)
        with self._lock:
            lines = self._history_lines()
            lines.append(line)
            _atomic_write(self.history_file, "\n".join(lines[-MAX_HISTORY:]) + "\n")

    def _history_lines(self) -> List[str]:
        try:
            return [ln for ln in self.history_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
        except FileNotFoundError:
            return []

    def recent(self, n: int = PROMPT_EXCHANGES) -> List[dict]:
        """Recent conversations from the durable journal (single source of truth);
        the legacy history.jsonl is only read when the journal has none yet."""
        try:
            from syrax.journal import get_journal

            rows = get_journal().recent_exchanges(n)
        except Exception:
            rows = []
        if rows:
            return rows
        out = []
        for ln in self._history_lines()[-n:]:
            try:
                out.append(json.loads(ln))
            except ValueError:
                continue
        return out

    def _history_said(self) -> List[str]:
        """What the human said in the legacy history.jsonl (syrax.style's evidence before the journal has any)."""
        out = []
        for ln in self._history_lines()[-MAX_HISTORY:]:
            try:
                out.append(str(json.loads(ln).get("user") or ""))
            except (ValueError, AttributeError):
                continue
        return out

    def clear_history(self) -> None:
        with self._lock:
            _atomic_write(self.history_file, "")

    # ——— prompt block ———
    def _prompt_facts(self, query: Optional[str] = None) -> List[dict]:
        """The facts the prompt block shows, oldest first (audit 2026-12-24). Every rule and preference (the newest
        PROMPT_RULES / PROMPT_PREFERENCES when there are more), then PROMPT_FACTS rows of facts and, in what room is
        left, observations not older than OBSERVATION_DAYS. Newest first; with `query`, the facts and observations
        that match its words come before the newest (`ranked`: words only, no model is asked while a prompt is
        built). PROMPT_MEMORY_CHARS bounds the whole: rules are counted first, so they are the last to be cut."""
        facts = self.facts()
        cut = time.time() - OBSERVATION_DAYS * 86400
        by_type: dict = {t: [] for t in TYPES}
        for f in facts:
            t = f.get("type", "fact") if f.get("type", "fact") in TYPES else "fact"
            if t == "observation":
                eff = f.get("updated") if f.get("updated") is not None else f.get("created")
                if eff is not None and eff < cut:
                    continue
            by_type[t].append(f)

        def pick(rows: List[dict], room: int, relevant: bool) -> List[dict]:
            newest = list(reversed(rows))
            if relevant and query and query.strip():
                first = ranked(query, rows)
                seen = {id(f) for f in first}
                newest = first + [f for f in newest if id(f) not in seen]
            return newest[:max(0, room)]

        chosen = pick(by_type["rule"], PROMPT_RULES, False) + pick(by_type["preference"], PROMPT_PREFERENCES, False)
        told = pick(by_type["fact"], PROMPT_FACTS, True)
        chosen += told + pick(by_type["observation"], PROMPT_FACTS - len(told), True)
        kept, size = set(), 0
        for f in chosen:  # in order of importance: what does not fit under the cap is left out, never cut in half
            size += len(f["text"]) + 3
            if size > PROMPT_MEMORY_CHARS:
                break
            kept.add(id(f))
        return [f for f in facts if id(f) in kept]

    def prompt_block(self, query: Optional[str] = None, kind: str = OWNER_ORIGIN) -> str:
        """The memory part of the system prompt. `query` (the request at hand) chooses the facts and observations by
        their relevance to it instead of the newest only; rules and preferences are always there (`_prompt_facts`).
        `kind` is the kind of the task (audit 2026-12-24): SYRAX's own work (OWN_WORK: autonomous, eval, background)
        does not need the owner's life, so its block has no fact, no observation and no earlier conversation at all,
        whichever brain answers; the rules and preferences a cloud brain may read stay, because they say how SYRAX
        must behave. In a conversation every row is in the block, and the rows that must stay on this computer are
        named to privacy.py (`privacy.mark`: the text is not changed), which keeps them from a cloud brain where the
        request is sent. An earlier conversation is private as a whole: it may hold what a local brain answered from
        private memory, and nothing recorded says it does not."""
        own = kind in OWN_WORK
        facts = self._prompt_facts(None if own else query)
        if own:
            facts = [f for f in facts if f.get("type") in ("rule", "preference") and f.get("reach", "cloud") == "cloud"]
        recent = [] if own else self.recent()
        try:
            from syrax import privacy
        except Exception:  # without privacy.py the block is built as before
            privacy = None
        parts = []
        if facts:
            groups = [("rule", "Rules the human set for you"), ("preference", "What the human prefers"),
                      ("fact", "What the human told you"), ("observation", "What you observed yourself (inference; the human never said it, it may be wrong)")]
            lines = []
            for t, title in groups:
                mine = [f for f in facts if f.get("type", "fact") == t]
                if mine:
                    lines.append(f"{title}:\n" + "\n".join(f"- {_marked(f)}" for f in mine))
                    for f in mine:
                        if privacy is not None and f.get("reach") == "local":
                            privacy.mark(f["text"], f.get("reach_why") or "private memory", row=f.get("id"))
            parts.append("LONG-TERM MEMORY (from earlier sessions):\n" + "\n".join(lines))
        if recent:
            shown = [f"- Human: {r['user'][:200]}\n  SYRAX: {r['reply'][:200]}" for r in recent]
            parts.append("RECENT CONVERSATIONS (previous sessions, oldest first):\n" + "\n".join(shown))
            if privacy is not None and memory_cloud() != "all":
                for line in shown:  # the whole exchange as it is written here: a short "hi" alone would name too much
                    privacy.mark(line, privacy.WHY_CONVERSATION, where=privacy.SOURCES)
        # Plan item 157 (2026-12-01): the reply style adapted from how the human talks (syrax.style); the stored
        # preferences above win over it. Here because this block is in every prompt and agent.py is owner-protected.
        try:
            from syrax import style

            block = style.prompt_block(style.current(facts, fallback=self._history_said))
            if block:
                parts.append(block)
        except Exception:  # the style is a nicety, never a reason for the prompt to fail
            pass
        parts.append(
            "MEMORY RULES: When the human shares a lasting fact about themselves (name, preferences, "
            "projects, people, routines, how they want you to behave), call `remember` with one short "
            "sentence. Something you noticed but they never said is an `observation` (type observation): "
            "it is kept apart and never overrides their words; `remember` keeps only what the human actually "
            "said as a fact and files the rest as observations itself. Use `recall` to search older facts, "
            "`forget` when asked. Never store passwords, keys, tokens or other secrets."
        )
        return "\n\n".join(parts)


def _marked(fact: dict) -> str:
    """The fact's text, with "(disputed)" in front when stored knowledge contradicts it: shown, not stated as fact."""
    return f"(disputed) {fact['text']}" if fact.get("status") == "DISPUTED" else fact["text"]


_store: Optional[MemoryStore] = None


def get_memory() -> MemoryStore:
    global _store
    if _store is None:
        _store = MemoryStore()
    return _store


class RememberTool(BaseTool):
    name: str = "remember"
    description: str = ("Store one lasting fact about the human in long-term memory. type: fact (what they told you), "
                        "preference (what they like), rule (how they want you to behave), or observation (something you "
                        "noticed that they never said: kept apart, half the weight). Leave type out to infer it from the wording.")
    parameters: dict = {
        "type": "object",
        "properties": {
            "fact": {"type": "string", "description": "One short sentence, e.g. 'Prince prefers dark themes.'"},
            "type": {"type": "string", "enum": list(TYPES), "description": "fact | preference | rule | observation"},
            "share": {"type": "boolean", "description": "true ONLY when the human said in this request that this may be "
                      "shared with cloud models; otherwise leave it out (facts about the human stay on their computer)."},
        },
        "required": ["fact"],
    }
    store: Optional[MemoryStore] = Field(default=None, exclude=True)
    # what the human said this task (the agent wires it); None = unknown, and the text is taken at its word
    said_provider: Optional[Callable[[], Optional[str]]] = Field(default=None, exclude=True)
    # memory provenance: (task kind, task_id) of the task that calls (the agent wires it); None = the owner's own
    origin_provider: Optional[Callable[[], Tuple[Optional[str], Optional[str]]]] = Field(default=None, exclude=True)

    async def execute(self, fact: str, type: Optional[str] = None, share: Optional[bool] = None) -> str:  # noqa: A002 - the tool's parameter name
        said = self.said_provider() if self.said_provider else None
        store = self.store or get_memory()
        # audit 2026-12-24: `share` is the model's word; the store honours it only when the human's own words allow it
        if self.origin_provider is None:
            return store.remember(fact, type, said=said, share=bool(share) or None)
        origin, task_id = self.origin_provider()
        return store.remember(fact, type, said=said, origin=origin, task_id=task_id, share=bool(share) or None)


class RecallTool(BaseTool):
    name: str = "recall"
    description: str = ("Search long-term memory for facts about the human. With past=true, also search earlier "
                        "conversations (what was asked and answered before).")
    parameters: dict = {
        "type": "object",
        "properties": {"query": {"type": "string", "description": "Keywords; empty for the latest facts."},
                       "past": {"type": "boolean", "description": "Also search past conversations for the keywords."}},
        "required": [],
    }
    store: Optional[MemoryStore] = Field(default=None, exclude=True)
    origin_provider: Optional[Callable[[], Tuple[Optional[str], Optional[str]]]] = Field(default=None, exclude=True)

    async def execute(self, query: str = "", past: bool = False) -> str:
        store = self.store or get_memory()
        origin, task_id = (None, None) if self.origin_provider is None else self.origin_provider()
        if self.origin_provider is None:
            hits = store.recall(query)
        else:  # an eval recalls what it remembered itself; any other task sees the owner's memory only
            hits = store.recall(query, origin=origin)
        if query.strip():
            # audit 2026-12-15: facts near in meaning that share no word with the query (meaning.py, the local
            # embedding model; skipped silently when it is absent). Audit 2026-12-24: they were appended after every
            # word hit, so the nearest fact could be last; both rankings are fused now (`hybrid`), and the vectors of
            # the facts are kept in the journal database, so a restart does not embed the whole memory again.
            import asyncio as _asyncio

            from syrax import meaning

            try:
                pool = store.facts(origin) if self.origin_provider is not None else store.facts()
                sims = await _asyncio.to_thread(meaning.scores, query, pool, store._journal())
                near = [pool[i]["id"] for i in meaning.near(sims)] if sims else []
                hits = hybrid(query, pool, near)
            except Exception:
                pass
            await _asyncio.to_thread(store.used, hits)  # read back: it counts as a use, as a `know` hit does
        out = "\n".join(f"[{f['id']}] ({f.get('type', 'fact')}) {_marked(f)}" for f in hits) or "No matching memories."
        # audit 2026-12-24: this result is read by whichever brain takes the next step: the rows that stay on this
        # computer are named to privacy.py, which keeps them from a cloud brain (the journal and the screen show them)
        try:
            from syrax import privacy

            for f in hits:
                if f.get("reach") == "local":
                    privacy.mark(f["text"], f.get("reach_why") or "private memory", row=f.get("id"))
        except Exception:
            pass
        if past and query.strip() and origin != "eval":
            # audit 2026-12-15: earlier conversations, ranked by FTS5 (pastsearch); a quality case never reads them
            import asyncio

            from syrax import pastsearch

            try:
                found = await asyncio.to_thread(pastsearch.search, query, 5, None, task_id)
                out += "\n\n" + pastsearch.render(found)
            except Exception as e:  # the search never fails the recall
                out += f"\n\nPast conversations could not be searched: {str(e)[:120]}"
        return out


class ForgetTool(BaseTool):
    name: str = "forget"
    description: str = "Delete memories matching the query (or 'everything'). Only when the human asks."
    parameters: dict = {
        "type": "object",
        "properties": {"query": {"type": "string", "description": "Words or fact id to forget, or 'everything'."}},
        "required": ["query"],
    }
    store: Optional[MemoryStore] = Field(default=None, exclude=True)
    said_provider: Optional[Callable[[], Optional[str]]] = Field(default=None, exclude=True)
    origin_provider: Optional[Callable[[], Tuple[Optional[str], Optional[str]]]] = Field(default=None, exclude=True)

    async def execute(self, query: str) -> str:
        said = self.said_provider() if self.said_provider else None
        try:
            store = self.store or get_memory()
            if self.origin_provider is None:
                removed = store.forget(query, said=said)
            else:
                removed = store.forget(query, said=said, origin=self.origin_provider()[0])
        except ForgetRefused as e:
            return str(e)
        if not removed:
            return "Nothing matched."
        return f"Forgot {len(removed)} {'memory' if len(removed) == 1 else 'memories'} matching {query!r}:\n" + "\n".join(f"- {t}" for t in removed)


def main(argv: Optional[List[str]] = None) -> int:
    """`python -m syrax.memory --export [path]`: write the memory export (see MemoryStore.export) and print its path."""
    import argparse

    p = argparse.ArgumentParser(prog="python -m syrax.memory", description="SYRAX long-term memory")
    p.add_argument("--export", nargs="?", const="", metavar="PATH",
                   help="write memory-<stamp>.json with every fact and the conclusion/web knowledge (default: config/exports/)")
    a = p.parse_args(argv)
    if a.export is None:
        p.print_help()
        return 2
    out = get_memory().export(a.export or None)
    print(f"{out['path']} ({out['count']} facts, {out['knowledge']} knowledge rows)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
