"""The instant path: a few everyday requests answered on this machine, with no brain call (2026-12-15).

Why. "What time is it?", "volume up", "pause", "lock the screen", "open Firefox" each cost a brain call or two
(1.5 to 5 seconds on a good day, a failover chain on a bad one) and a share of the free daily quota, to do what one
local call does in a tenth of a second. Idea from OpenUltron's instant local path (Apache-2.0); this code is SYRAX's.

What matches. Only a whole request that is one of these, after "hey syrax", "please" and the punctuation are set
aside; anything longer, a second clause, a question about it ("why is the volume low?") goes to the brain as before:
- the time, the date
- volume: up, down, mute, unmute, a level (0 to 100), or "what is the volume"
- media: pause, resume, next, previous
- lock the screen; turn the display off; dark mode on or off
- open / launch / start <app>, only when the words are exactly an installed app's name (or a known alias)
A few Banglish forms are known too ("koyta baje", "volume barao", "awaj komao").

How it runs. The same desktop tool the brain would have called, judged by the same permission layer first
(permissions.classify and decide, as a conversation request): what policy would ask or refuse is not done here and
goes the normal way. The request is journaled as a task like any other (task.started, tool.started, tool.completed,
final, task.completed with `instant: true`), so the UI, the voice, undo and the history see nothing new. A tool call
that fails is journaled (`instant.failed`) and the request goes to the brain. Only a human's request (a conversation)
is answered this way, and only when SYRAX is idle. `SYRAX_INSTANT=0` switches the path off.

`match` is a pure function; `Core.instant` (core.py) does the rest."""

from __future__ import annotations

import os
import re
import time
from typing import Any, Dict, List, Optional

MAX_WORDS = 9
_LEAD = re.compile(r"^(?:(?:hey|ok|okay|hi|yo)\s+)?(?:syrax[\s,]+)?(?:(?:can|could|would|will)\s+you\s+)?(?:please\s+)?(?:just\s+)?")
_TAIL = re.compile(r"(?:\s+(?:please|now|for me|right now|to|ta|koro|kore dao|dao|den))+$")
_THE = r"(?:the |my |this )?"

_TIME = re.compile(r"(?:what(?:'s| is)? (?:the )?time(?: is it)?(?: now)?|what time is it(?: now)?|(?:the |current )?time|tell me the time|"
                   r"(?:ekhon )?(?:koyta|kota|koy ta|koita) baje(?: ekhon)?|somoy koto|time koto)")
_DATE = re.compile(r"(?:what(?:'s| is)? (?:the |today's )?date(?: today)?|what day is it(?: today)?|what(?:'s| is) today|today's date|"
                   r"(?:the )?date|aj(?:ke)? ki bar|aj(?:ker)? (?:tarikh|date)(?: koto| ki)?|aj koto tarikh)")
_UP, _DOWN = r"(?:up|louder|higher|barao|baraw|bariye)", r"(?:down|lower|quieter|komao|komaw|komiye)"
_VOL = rf"{_THE}(?:volume|sound|awaj|awaz)"
_VOLUME = (
    (re.compile(rf"(?:(?:turn|put) (?:{_VOL} {_UP}|up {_VOL})|{_VOL} {_UP}|(?:increase|raise) {_VOL}|louder|make it louder)"), "up"),
    (re.compile(rf"(?:(?:turn|put) (?:{_VOL} {_DOWN}|down {_VOL})|{_VOL} {_DOWN}|(?:decrease|lower|reduce) {_VOL}|quieter|make it quieter)"), "down"),
    (re.compile(rf"(?:mute(?: {_VOL}| it)?|{_VOL} mute|{_VOL} off|(?:turn|switch) off {_VOL}|silence)"), "mute"),
    (re.compile(rf"(?:unmute(?: {_VOL}| it)?|{_VOL} unmute)"), "unmute"),
    (re.compile(rf"(?:what(?:'s| is) {_VOL}(?: level| at)?|{_VOL} (?:level|koto)|how loud is it)"), "get"),
)
_LEVEL = re.compile(rf"(?:set |put |turn |make )?{_VOL}(?: level)? (?:to |at )?(\d{{1,3}})(?: ?%| percent)?")
_WHAT = r"(?: {the}(?:music|song|track|video|playback|gaan))?".format(the=_THE)
_NOUN = r"(?:song|track|video|one|gaan)"
_MEDIA = (  # "stop" and "continue" are not here: said alone they are about the running task, not the music
    (re.compile(rf"(?:pause|pause it){_WHAT}"), "pause"),
    (re.compile(rf"(?:resume|unpause|play){_WHAT}"), "play"),
    (re.compile(rf"(?:skip(?: {_THE}{_NOUN})?|(?:next|porer) {_NOUN}|skip to {_THE}next {_NOUN})"), "next"),
    (re.compile(rf"(?:(?:go back to {_THE})?(?:previous|prev|last|ager) {_NOUN})"), "previous"),
)
_LOCK = re.compile(rf"lock(?: {_THE}(?:screen|pc|computer|laptop|machine|desktop|it))?|(?:screen|pc|computer) lock")
_DISPLAY_OFF = re.compile(rf"(?:turn|switch) (?:off {_THE}(?:screen|display|monitor)|{_THE}(?:screen|display|monitor) off)|(?:screen|display|monitor) off")
_DARK = re.compile(rf"(?:(?:turn|switch) (?P<a>on|off) {_THE}dark (?:mode|theme)|(?:turn|switch) {_THE}dark (?:mode|theme) (?P<b>on|off)|"
                   rf"dark (?:mode|theme) (?P<c>on|off)|(?P<d>enable|disable) {_THE}dark (?:mode|theme))")
_OPEN = re.compile(r"(?:open|launch|start|run)(?: up)? (?:the )?(?P<app>[\w+.' -]{2,40}?)(?: app| application)?|(?P<app2>[\w+.' -]{2,40}?) (?:kholo|khulo|chalu|open)")
_NOT_APPS = frozenset({"it", "this", "that", "up", "the door", "file", "folder", "link", "website", "url", "a new tab", "new tab"})


def enabled() -> bool:
    return os.getenv("SYRAX_INSTANT", "1") != "0"


def normal(text: str) -> str:
    """The request in lower case without the greeting, the politeness and the closing punctuation."""
    t = " ".join(str(text or "").lower().replace("’", "'").replace(",", " ").split())
    t = re.sub(r"[.!?;:\s]+$", "", t)
    t = _LEAD.sub("", t, count=1)
    return _TAIL.sub("", t).strip()


def _app(name: str, apps: Optional[List[dict]]) -> Optional[str]:
    """The installed app the words name exactly (its name or a known alias), as launch_app's target."""
    from syrax import desktop

    q = " ".join(name.split())
    if not q or q in _NOT_APPS:
        return None
    wanted = {q, desktop.ALIASES.get(q, q)}
    for a in (apps if apps is not None else desktop.installed_apps()):
        if str(a.get("name") or "").lower() in wanted:
            return a["name"]
    return None


def match(text: str, apps: Optional[List[dict]] = None) -> Optional[Dict[str, Any]]:
    """What the request is, when it is one of the instant ones: {"kind": "time" | "date"} or
    {"kind": "desktop", "args": {action, target/value}}; None for everything else."""
    raw = str(text or "")
    if "\n" in raw.strip() or len(raw) > 120:
        return None
    t = normal(raw)
    if not t or len(t.split()) > MAX_WORDS:
        return None
    if _TIME.fullmatch(t):
        return {"kind": "time"}
    if _DATE.fullmatch(t):
        return {"kind": "date"}
    for pattern, value in _VOLUME:
        if pattern.fullmatch(t):
            return {"kind": "desktop", "args": {"action": "volume", "value": value}}
    m = _LEVEL.fullmatch(t)
    if m and 0 <= int(m.group(1)) <= 100:
        return {"kind": "desktop", "args": {"action": "volume", "value": str(int(m.group(1)))}}
    for pattern, value in _MEDIA:
        if pattern.fullmatch(t):
            return {"kind": "desktop", "args": {"action": "media", "value": value}}
    if _LOCK.fullmatch(t):
        return {"kind": "desktop", "args": {"action": "lock_screen"}}
    if _DISPLAY_OFF.fullmatch(t):
        return {"kind": "desktop", "args": {"action": "display_off"}}
    m = _DARK.fullmatch(t)
    if m:
        word = next(v for v in m.groupdict().values() if v)
        return {"kind": "desktop", "args": {"action": "dark_mode", "value": "on" if word in ("on", "enable") else "off"}}
    m = _OPEN.fullmatch(t)
    if m:
        app = _app(m.group("app") or m.group("app2") or "", apps)
        if app:
            return {"kind": "desktop", "args": {"action": "launch_app", "target": app}}
    return None


def clock(kind: str, now: Optional[float] = None) -> str:
    lt = time.localtime(now or time.time())
    if kind == "time":
        return f"It is {time.strftime('%H:%M', lt)}."
    return f"Today is {time.strftime('%A', lt)}, {lt.tm_mday} {time.strftime('%B %Y', lt)}."
