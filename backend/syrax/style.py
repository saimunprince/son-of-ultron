"""Personality adaptation (plan item 157, 2026-12-01): the reply STYLE follows how the human talks to SYRAX.

What adapts is the style only, never the persona, the name or a rule: the persona (syrax/prompt.py) and the
owner's rules stay exactly as they are. The profile is learned deterministically, without a brain call, from the
human's own requests in the journal (`Journal.human_messages`: conversation tasks, the masked copy of what the
human said):

- length (short | normal | detailed): the human's explicit corrections ("keep it short", "choto kore",
  "sorkhepe", "explain more", "elaborate", "bistarito" ...) first, else the median length of their own messages.
- speakable (yes | no): most recent requests came by voice (live talk, or a voice task the server marked
  `task.voice`), so replies are read aloud: speakable sentences, no tables or code blocks unless asked.

Only these two knobs: they are the ones the journal holds real evidence for. Nothing adapts before MIN_MESSAGES
requests; a preference or rule the human stored in memory always wins over an adapted knob, and a knob a stored
preference already covers is left out of the block. A change of a knob is journaled once (`style.adapted`
{knob, from, to, evidence}); SYRAX_STYLE_ADAPT=0 turns adaptation off; "reset style" (server.py) starts the
evidence again from that moment (`style.reset`).
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from statistics import median
from typing import Callable, Iterable, List, Optional

log = logging.getLogger(__name__)

WINDOW = 40  # the human's last requests the profile reads: recent enough to follow a change of habit
MIN_MESSAGES = 8  # below this the evidence is too thin, and the persona's default style stands
CUE_MIN = 2  # explicit corrections one way (net of the other) that decide the length on their own
SHORT_WORDS = 6  # median words per message at or below: the human talks tersely
DETAILED_WORDS = 35  # median words per message at or above: the human writes at length
VOICE_SHARE = 0.5  # share of the window asked by voice from which replies are made speakable
BARE_CUE_WORDS = 8  # a bare "short" / "details" counts only in a message this short (a correction, not a topic)

PROFILE_KEY = "style.profile"  # journal meta: the knob values last journaled, so a change is journaled once
SINCE_KEY = "style.since"  # journal meta: evidence older than a "reset style" is not read

DEFAULTS = {"length": "normal", "speakable": False}

_SHORT = re.compile(
    r"\b(keep it (short|brief)|(be|more) (brief|concise)|briefly|in short|concise(ly)?|too long|tl;?dr|"
    r"short(er)? (answer|reply|replies|please)|answer short|cho+t+o kore|chhoto kore|sh?orkhepe)\b"
    r"|সংক্ষেপে|ছোট করে",
    re.I,
)
_SHORT_BARE = re.compile(r"\b(short|shorter|brief)\b", re.I)
_DETAIL = re.compile(
    r"\b(explain more|more details?|in (more )?detail|detailed|elaborate|in depth|go deeper|explain (it )?fully|"
    r"bistarito|bishtarito|bistarit)\b"
    r"|বিস্তারিত",
    re.I,
)
_DETAIL_BARE = re.compile(r"\b(details|longer)\b", re.I)

# what a stored preference or rule already says about a knob (then it wins, and the knob is not in the block)
_PREF_LENGTH = re.compile(r"\b(short|shorter|brief|concise|detail(s|ed)?|long|longer|verbose|length|elaborate|"
                          r"sorkhepe|bistarito)\b|সংক্ষেপে|বিস্তারিত", re.I)
_PREF_SPEAKABLE = re.compile(r"\b(voice|spoken|aloud|tables?|markdown|code blocks?)\b", re.I)
_PREF_PATTERNS = {"length": _PREF_LENGTH, "speakable": _PREF_SPEAKABLE}

_RESET = re.compile(r"^(?:syrax[,.]?\s+)?(?:(?:reset|forget|clear)\s+(?:your\s+|the\s+|my\s+)?(?:reply\s+|adapted\s+)?style"
                    r"|(?:reply\s+)?style\s+reset)[.!]?$", re.I)

_cache: dict = {}  # journal path -> (signature, profile): the prompt is built every task, the evidence rarely changes


def enabled() -> bool:
    return os.getenv("SYRAX_STYLE_ADAPT", "1").strip().lower() not in ("0", "false", "no", "off")


def parse_command(text: str) -> bool:
    """True for the short "reset style" command (handled by the server like a presence command, never a task)."""
    t = " ".join(str(text or "").split())
    return len(t) <= 40 and bool(_RESET.match(t))


def _words(text: str) -> int:
    return len(str(text or "").split())


def _cues(texts: Iterable[str]) -> tuple:
    short = detail = 0
    for t in texts:
        t = str(t or "")
        terse = _words(t) <= BARE_CUE_WORDS
        if _SHORT.search(t) or (terse and _SHORT_BARE.search(t)):
            short += 1
        if _DETAIL.search(t) or (terse and _DETAIL_BARE.search(t)):
            detail += 1
    return short, detail


def _covered(facts: Optional[List[dict]]) -> dict:
    """knob -> the stored preference or rule that already speaks to it."""
    out = {}
    for f in facts or []:
        if f.get("type") not in ("preference", "rule") or f.get("status") == "DISPUTED":
            continue
        text = str(f.get("text") or "")
        for knob, rx in _PREF_PATTERNS.items():
            if knob not in out and rx.search(text):
                out[knob] = text[:120]
    return out


def profile(messages: List[dict], facts: Optional[List[dict]] = None) -> dict:
    """The style profile from the human's requests (dicts with `text` and `voice`, oldest first) and the stored
    memory facts: each knob with its value, its evidence (counts) and the preference that overrides it, if any.
    Pure: reads nothing, journals nothing; identity is not a knob, so nothing here can touch it."""
    msgs = [m for m in (messages or []) if str(m.get("text") or "").strip()][-WINDOW:]
    n = len(msgs)
    prof = {"enabled": enabled(), "messages": n, "min_messages": MIN_MESSAGES, "adapted": False, "knobs": {}}
    if not prof["enabled"]:
        return prof
    texts = [str(m["text"]) for m in msgs]
    words = [_words(t) for t in texts]
    med = median(words) if words else 0
    short, detail = _cues(texts)
    voiced = sum(1 for m in msgs if m.get("voice"))
    adapted = n >= MIN_MESSAGES
    prof["adapted"] = adapted

    length, basis = DEFAULTS["length"], "too little evidence"
    if adapted:
        if short - detail >= CUE_MIN:
            length, basis = "short", "the human asked for shorter replies"
        elif detail - short >= CUE_MIN:
            length, basis = "detailed", "the human asked for more detail"
        elif med <= SHORT_WORDS:
            length, basis = "short", "the human writes short messages"
        elif med >= DETAILED_WORDS:
            length, basis = "detailed", "the human writes long messages"
        else:
            basis = "neither short nor long"
    speakable = adapted and voiced / n >= VOICE_SHARE if n else False
    covered = _covered(facts)
    prof["knobs"] = {
        "length": {"value": length, "default": DEFAULTS["length"], "basis": basis, "overridden_by": covered.get("length"),
                   "evidence": {"messages": n, "median_words": med, "asked_shorter": short, "asked_more_detail": detail}},
        "speakable": {"value": bool(speakable), "default": DEFAULTS["speakable"], "overridden_by": covered.get("speakable"),
                      "evidence": {"messages": n, "by_voice": voiced}},
    }
    return prof


def prompt_block(prof: dict) -> str:
    """The REPLY STYLE block for the system prompt, or "" when adaptation is off, the evidence is too thin, or no
    knob differs from the default (a knob a stored preference covers is left out: the preference speaks)."""
    if not prof or not prof.get("enabled") or not prof.get("adapted"):
        return ""
    lines = []
    for knob, k in (prof.get("knobs") or {}).items():
        if k.get("overridden_by") or k.get("value") == k.get("default"):
            continue
        ev = k.get("evidence") or {}
        if knob == "length" and k["value"] == "short":
            lines.append(f"- Keep replies short: the answer first, a few sentences, no padding ({k.get('basis')}; "
                         f"{ev.get('asked_shorter', 0)} asks for shorter, median {ev.get('median_words')} words "
                         f"over {ev.get('messages')} messages).")
        elif knob == "length" and k["value"] == "detailed":
            lines.append(f"- Give fuller replies: explain the steps and the why ({k.get('basis')}; "
                         f"{ev.get('asked_more_detail', 0)} asks for more detail, median {ev.get('median_words')} words "
                         f"over {ev.get('messages')} messages).")
        elif knob == "speakable" and k["value"]:
            lines.append(f"- Most requests come by voice ({ev.get('by_voice')} of {ev.get('messages')}): write replies "
                         "that read well aloud; no tables or code blocks unless the human asks for them.")
    if not lines:
        return ""
    return ("REPLY STYLE (adapted from how the human talks to you; the persona and rules stay as they are):\n"
            + "\n".join(lines)
            + "\nA preference or rule the human stored in memory always wins over this block.")


def _values(prof: dict) -> dict:
    return {knob: k["value"] for knob, k in (prof.get("knobs") or {}).items()}


def _journal_changes(journal, prof: dict) -> None:
    """Journal each knob whose value changed since the last journaled profile, once (`style.adapted`)."""
    try:
        old = json.loads(journal.get_meta(PROFILE_KEY) or "{}")
    except ValueError:
        old = {}
    new = _values(prof)
    changed = [k for k, v in new.items() if old.get(k, DEFAULTS.get(k)) != v]
    if not changed:
        return
    for knob in changed:
        journal.record_sync("style.adapted", {"knob": knob, "from": old.get(knob, DEFAULTS.get(knob)), "to": new[knob],
                                              "evidence": prof["knobs"][knob]["evidence"]})
    journal.set_meta(PROFILE_KEY, json.dumps(new, sort_keys=True))


def current(facts: Optional[List[dict]] = None, journal=None,
            fallback: Optional[Callable[[], List[str]]] = None) -> dict:
    """The profile from the journal's human requests (`fallback`: a callable giving the legacy history's human lines,
    called only when the journal has none), cached by the evidence it read; a change is journaled once."""
    if not enabled():
        return profile([], facts)
    if journal is None:
        from syrax.journal import get_journal

        journal = get_journal()
    since = None
    try:
        since = float(journal.get_meta(SINCE_KEY) or 0) or None
    except (TypeError, ValueError):
        since = None
    msgs = journal.human_messages(WINDOW, since=since)
    if not msgs and not since and fallback:
        msgs = [{"text": t, "voice": False} for t in fallback()]
    sig = (since, tuple((m.get("task_id") or m.get("text"), m.get("voice")) for m in msgs), len(msgs),
           tuple(sorted(_covered(facts).items())))
    key = str(getattr(journal, "path", id(journal)))
    hit = _cache.get(key)
    if hit and hit[0] == sig:
        return hit[1]
    prof = profile(msgs, facts)
    try:
        _journal_changes(journal, prof)
    except Exception as e:  # a read-only journal (another process owns it) still gets the block
        log.debug("style change not journaled: %s", e)
    _cache[key] = (sig, prof)
    return prof


def reset(journal) -> None:
    """Start the evidence again from now: older requests are not read, and the journaled profile is the default."""
    journal.set_meta(SINCE_KEY, repr(time.time()))
    journal.set_meta(PROFILE_KEY, json.dumps(DEFAULTS, sort_keys=True))
    journal.record_sync("style.reset", {"since": time.time()})
    _cache.pop(str(getattr(journal, "path", id(journal))), None)
