"""Quiet mode: SYRAX does not speak up while the human records, is in a call or asked not to be disturbed (2026-12-24).

Quiet hours (resources.py) are by the clock. This is by what the human does:

- **Said**: "meeting mode on", "I am recording for two hours", "do not disturb" set a mode with an end time
  (`quiet_mode` tool, the human's only). It ends by itself, or with "quiet mode off".
- **Seen** (SYRAX_QUIET_DETECT=0 turns it off): a screen recorder is running (OBS, SimpleScreenRecorder, Kazam,
  vokoscreen, Kooha, Peek), or a call program holds the microphone (PipeWire's `pw-dump`: Zoom, Teams, Skype,
  Discord, Slack, Telegram, Signal, Webex, WhatsApp). A call in a browser tab is NOT seen: the browser's
  microphone stream looks the same as SYRAX's own wake-word listener. Say "meeting mode on" for those.

While it holds, what SYRAX would say unasked waits: alerts, check-ins and untimed reminders, as in quiet hours.
An answer to a request and a reminder set for an exact time are not held: the human asked for those.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from pydantic import Field

from app.tool.base import BaseTool, ToolResult
from syrax.journal import Journal, get_journal

UNTIL, MODE = "quiet.until", "quiet.mode"
MODES = {"do_not_disturb": 60, "meeting": 60, "recording": 120, "gaming": 120}  # the default length in minutes
MAX_MIN = 12 * 60
SAY = {"do_not_disturb": "do not disturb", "meeting": "meeting mode", "recording": "recording mode", "gaming": "gaming mode"}

RECORDERS = {"obs": "OBS", "obs-studio": "OBS", "obs64.exe": "OBS", "simplescreenrecorder": "SimpleScreenRecorder", "kazam": "Kazam",
             "vokoscreen": "vokoscreen", "vokoscreenng": "vokoscreen", "kooha": "Kooha", "peek": "Peek"}
CALL_APPS = {"zoom": "Zoom", "teams": "Microsoft Teams", "ms-teams": "Microsoft Teams", "skype": "Skype", "skypeforlinux": "Skype",
             "discord": "Discord", "slack": "Slack", "telegram-desktop": "Telegram", "telegram": "Telegram",
             "signal-desktop": "Signal", "webex": "Webex", "whatsapp": "WhatsApp"}
CACHE_S = 20.0

_lock = threading.Lock()
_cache: Tuple[float, Optional[str]] = (0.0, None)


def detect_enabled() -> bool:
    return os.environ.get("SYRAX_QUIET_DETECT", "1").strip().lower() not in ("0", "false", "no", "off")


def _process_names() -> List[str]:
    try:
        import psutil

        return [str(p.info.get("name") or "").lower() for p in psutil.process_iter(["name"])]
    except Exception:
        return []


def _mic_users() -> List[str]:
    """The programs that hold a microphone stream now (PipeWire); [] where that cannot be read."""
    if not sys.platform.startswith("linux"):
        return []
    try:
        out = subprocess.run(["pw-dump"], capture_output=True, text=True, timeout=3).stdout
        nodes = json.loads(out)
    except Exception:
        return []
    users = []
    for o in nodes if isinstance(nodes, list) else []:
        info = o.get("info") if isinstance(o, dict) else None
        props = (info or {}).get("props") or {}
        if props.get("media.class") == "Stream/Input/Audio" and (info or {}).get("state") == "running":
            users.append(str(props.get("application.process.binary") or props.get("application.name") or "").lower())
    return users


def seen(processes: Optional[Callable[[], List[str]]] = None, mics: Optional[Callable[[], List[str]]] = None) -> Optional[str]:
    """What the machine shows: "recording (OBS is running)", "a call (Zoom uses the microphone)", or None."""
    for name in (processes or _process_names)():
        if name in RECORDERS:
            return f"recording ({RECORDERS[name]} is running)"
    for name in (mics or _mic_users)():
        base = os.path.basename(name).removesuffix(".exe")
        if base in CALL_APPS:
            return f"a call ({CALL_APPS[base]} uses the microphone)"
    return None


def seen_cached(now: Optional[float] = None) -> Optional[str]:
    global _cache
    wall = time.time() if now is None else now
    with _lock:
        at, value = _cache
        if at and wall - at < CACHE_S:
            return value
    value = seen()
    with _lock:
        _cache = (wall, value)
    return value


def said(journal: Journal, now: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """The mode the human set and when it ends; None when none holds."""
    now = time.time() if now is None else now
    try:
        until = float(journal.get_meta(UNTIL) or 0)
    except (TypeError, ValueError):
        until = 0.0
    if until <= now:
        return None
    mode = journal.get_meta(MODE) or "do_not_disturb"
    return {"mode": mode if mode in MODES else "do_not_disturb", "until": until}


def turn_on(journal: Journal, mode: str, minutes: Optional[float], now: Optional[float] = None) -> Dict[str, Any]:
    now = time.time() if now is None else now
    mode = mode if mode in MODES else "do_not_disturb"
    mins = MODES[mode] if not minutes or minutes <= 0 else min(float(minutes), MAX_MIN)
    journal.set_meta(MODE, mode)
    journal.set_meta(UNTIL, str(now + mins * 60))
    return {"mode": mode, "until": now + mins * 60, "minutes": mins}


def turn_off(journal: Journal) -> None:
    journal.set_meta(UNTIL, "0")


def active(journal: Optional[Journal] = None, now: Optional[float] = None) -> Optional[str]:
    """Why SYRAX keeps quiet now, in words; None when it need not. Blocking (a subprocess on Linux)."""
    try:
        s = said(journal if journal is not None else get_journal(), now)
    except Exception:
        s = None
    if s:
        return f"{SAY[s['mode']]} until {time.strftime('%H:%M', time.localtime(s['until']))} (the human set it)"
    if not detect_enabled():
        return None
    try:
        return seen_cached(now)
    except Exception:
        return None


class QuietModeTool(BaseTool):
    name: str = "quiet_mode"
    description: str = (
        "Keep SYRAX from speaking up unasked while the human is in a meeting, records, plays, or wants no interruptions: "
        "alerts, check-ins and untimed reminders wait; answers to requests and reminders set for an exact time still come. "
        "action=on with mode (do_not_disturb, meeting, recording, gaming) and optionally minutes (default 60, or 120 for "
        "recording and gaming; at most 720); action=off ends it; action=status says whether it holds and why (also when "
        "SYRAX itself sees a screen recorder running or a call program using the microphone). Only when the human asks."
    )
    parameters: dict = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["on", "off", "status"]},
            "mode": {"type": "string", "enum": list(MODES)},
            "minutes": {"type": "number", "description": "how long, for action=on"},
        },
        "required": ["action"],
    }
    journal_provider: Callable[[], Journal] = Field(default=get_journal, exclude=True)
    clock: Callable[[], float] = Field(default=time.time, exclude=True)

    async def execute(self, action: str, mode: str = "", minutes: Optional[float] = None, **_: Any) -> ToolResult:
        journal, now = self.journal_provider(), self.clock()
        if action == "on":
            if mode and mode not in MODES:
                return ToolResult(error=f"mode must be one of {', '.join(MODES)}")
            try:
                mins = float(minutes) if minutes not in (None, "") else None
            except (TypeError, ValueError):
                return ToolResult(error="minutes must be a number")
            s = await asyncio.to_thread(turn_on, journal, mode or "do_not_disturb", mins, now)
            return ToolResult(output=f"{SAY[s['mode']].capitalize()} is on until {time.strftime('%H:%M', time.localtime(s['until']))} "
                                     f"({int(s['minutes'])} min): alerts, check-ins and untimed reminders wait. Say 'quiet mode off' to end it sooner.")
        if action == "off":
            was = await asyncio.to_thread(said, journal, now)
            await asyncio.to_thread(turn_off, journal)
            still = await asyncio.to_thread(active, journal, now)
            tail = f" SYRAX still keeps quiet by itself: {still}." if still else ""
            return ToolResult(output=(f"{SAY[was['mode']].capitalize()} is off." if was else "No quiet mode was set.") + tail)
        if action == "status":
            why = await asyncio.to_thread(active, journal, now)
            return ToolResult(output=f"Quiet now: {why}." if why else "Not quiet: SYRAX speaks up as usual (outside quiet hours).")
        return ToolResult(error="action must be on, off or status")
