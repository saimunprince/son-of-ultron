"""App usage: how long each program was in front while the human was at the computer (2026-12-16).

Why. "How long was I in the editor today?", "what took my week?" had no answer: SYRAX saw the window in front only
when it acted itself (presence.window). Now a small sampler looks every 30 seconds at which program has focus and,
when the keyboard or mouse was used in the last 5 minutes, adds that time to the program's total for the day.

What is kept. Per day, per program: seconds. Nothing else: no window titles, no addresses, no text, no screenshots.
The totals live in this computer's journal (the meta table) for 90 days and go nowhere. `app_usage` reads them
(today, yesterday, one day, the last 7 days) and the human can pause, resume or forget them; SYRAX's own work may only
read. The daily briefing gets one line.

How. The program in front comes from the readers presence.py already uses (GNOME: SYRAX's focus extension; Windows:
the foreground window), the idle time from attention.py. When either cannot be read, nothing is counted: an hour that
was not measured is missing, not guessed. A gap longer than two samples (sleep, a busy loop) counts as one sample.

Switch: SYRAX_APP_USAGE=0 turns the sampler and the tool off. No new dependency. The idea of an app usage tracker
comes from OpenUltron (Apache-2.0); this code is SYRAX's own."""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from typing import Any, Callable, Dict, List, Optional

from pydantic import Field

from app.tool.base import BaseTool, ToolResult
from syrax.journal import Journal, get_journal

STEP_S = 30
IDLE_S = 300  # no key or mouse for this long: the human is not using the program in front
KEEP_DAYS = 90
MAX_APPS = 60  # per day; the rest is added to "other"
DAY = "usage.day."
DAYS = "usage.days"
PAUSED = "usage.paused"
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

NAMES = {
    "code": "VS Code", "vscode": "VS Code", "code-url-handler": "VS Code", "google-chrome": "Chrome", "chrome": "Chrome",
    "firefox": "Firefox", "firefox_firefox": "Firefox", "firefox-esr": "Firefox", "msedge": "Edge", "microsoft-edge": "Edge",
    "nautilus": "Files", "explorer": "File Explorer", "gnome-terminal-server": "Terminal", "ptyxis": "Terminal",
    "kgx": "Terminal", "console": "Terminal", "windowsterminal": "Terminal", "gnome-shell": "Desktop",
    "telegram-desktop": "Telegram", "telegramdesktop": "Telegram", "soffice": "LibreOffice", "evince": "Document Viewer",
    "papers": "Document Viewer", "eog": "Image Viewer", "loupe": "Image Viewer", "totem": "Videos", "vlc": "VLC",
    "winword": "Word", "excel": "Excel", "powerpnt": "PowerPoint", "gnome-control-center": "Settings",
    "systemsettings": "Settings", "texteditor": "Text Editor", "gedit": "Text Editor", "notepad": "Notepad",
}


def enabled() -> bool:
    return os.getenv("SYRAX_APP_USAGE", "1") != "0"


def app_name(program: str) -> str:
    """A readable program name from a window class or a process name: "com.microsoft.VSCode" and "Code.exe" are
    both "VS Code"; an unknown one keeps its own last part ("org.gnome.Calculator" -> "Calculator")."""
    p = " ".join(str(program or "").split())[:80]
    if not p:
        return ""
    if p.lower().endswith(".exe"):
        p = p[:-4]
    if re.fullmatch(r"[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+){2,}", p):  # reverse-DNS application id
        p = p.rsplit(".", 1)[1]
    known = NAMES.get(p.lower())
    if known:
        return known
    return p if any(c.isupper() for c in p) else p.replace("-", " ").replace("_", " ").strip().title()


def day_of(ts: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(ts))


def read_day(journal: Journal, day: str) -> Dict[str, float]:
    try:
        data = json.loads(journal.get_meta(DAY + day) or "{}")
    except ValueError:
        return {}
    return {str(k): float(v) for k, v in data.items() if isinstance(v, (int, float)) and v > 0} if isinstance(data, dict) else {}


def days(journal: Journal) -> List[str]:
    try:
        rows = json.loads(journal.get_meta(DAYS) or "[]")
    except ValueError:
        return []
    return sorted({d for d in rows if isinstance(d, str) and _DATE.match(d)}) if isinstance(rows, list) else []


def add(journal: Journal, app: str, seconds: float, now: float) -> None:
    """Add `seconds` in front for `app` to the day of `now`; days older than KEEP_DAYS are emptied."""
    if not app or seconds <= 0:
        return
    day = day_of(now)
    totals = read_day(journal, day)
    if app not in totals and len(totals) >= MAX_APPS:
        app = "other"
    totals[app] = round(totals.get(app, 0.0) + seconds, 1)
    journal.set_meta(DAY + day, json.dumps(totals))
    known = days(journal)
    if day not in known:
        known.append(day)
        oldest = day_of(now - KEEP_DAYS * 86400)
        for d in [d for d in known if d < oldest]:
            journal.set_meta(DAY + d, "{}")
        journal.set_meta(DAYS, json.dumps(sorted(d for d in known if d >= oldest)))


def paused(journal: Journal) -> bool:
    return (journal.get_meta(PAUSED) or "") == "1"


def forget(journal: Journal) -> int:
    known = days(journal)
    for d in known:
        journal.set_meta(DAY + d, "{}")
    journal.set_meta(DAYS, "[]")
    return len(known)


def span(seconds: float) -> str:
    m = int(round(seconds / 60))
    if m < 1:
        return "under a minute"
    h, m = divmod(m, 60)
    return (f"{h} h {m} min" if m else f"{h} h") if h else f"{m} min"


def top(totals: Dict[str, float], n: int = 8) -> str:
    rows = sorted(totals.items(), key=lambda kv: (-kv[1], kv[0]))
    shown = [f"{a} {span(s)}" for a, s in rows[:n] if s >= 30]
    rest = sum(s for _, s in rows[n:])
    if rest >= 60:
        shown.append(f"the rest {span(rest)}")
    return ", ".join(shown)


def week(journal: Journal, now: float, n_days: int = 7) -> Dict[str, Dict[str, float]]:
    return {d: read_day(journal, d) for d in (day_of(now - i * 86400) for i in range(n_days - 1, -1, -1))}


def day_line(journal: Journal, day: str) -> str:
    totals = read_day(journal, day)
    if sum(totals.values()) < 30:
        return ""
    return f"{span(sum(totals.values()))} ({top(totals, 5)})"


def briefing_lines(journal: Journal, now: Optional[float] = None) -> List[str]:
    now = now or time.time()
    lines = []
    for label, day in (("yesterday", day_of(now - 86400)), ("today so far", day_of(now))):
        text = day_line(journal, day)
        if text:
            lines.append(f"- at the screen {label}: {text}")
    return lines


def _front() -> Optional[str]:
    """The program in front, None when it cannot be read or nothing has focus. Only the program: the title is dropped."""
    from syrax.presence import observe_window

    w = observe_window()
    return (w.get("process") or None) if w else None


class Tracker:
    """Samples the program in front. `front` and `idle` are injectable (tests); both are blocking readers."""

    def __init__(self, journal: Journal, front: Optional[Callable[[], Optional[str]]] = None,
                 idle: Optional[Callable[[], Optional[float]]] = None, clock: Callable[[], float] = time.time):
        self.journal = journal
        self.front = front or _front
        if idle is None:
            from syrax.attention import read_idle_s as idle
        self.idle = idle
        self.clock = clock
        self.last: Optional[float] = None
        self.task: Optional[asyncio.Task] = None

    def sample(self) -> Optional[str]:
        """One look: the time since the last look goes to the program in front, when the human was using the
        computer. Returns the program counted, None when nothing was."""
        now = self.clock()
        since, self.last = self.last, now
        if since is None or paused(self.journal):
            return None
        elapsed = min(max(now - since, 0.0), 2 * STEP_S)
        try:
            idle = self.idle()
            if idle is None or idle >= IDLE_S:
                return None
            app = app_name(self.front() or "")
        except Exception:
            return None
        if not app:
            return None
        add(self.journal, app, elapsed, now)
        return app

    async def run(self, step: float = STEP_S) -> None:
        while True:
            try:
                await asyncio.to_thread(self.sample)
            except Exception:
                pass  # a journal that cannot be written loses one sample, not the sampler
            await asyncio.sleep(step)

    def start(self) -> None:
        if enabled() and (self.task is None or self.task.done()):
            self.task = asyncio.get_running_loop().create_task(self.run())

    async def stop(self) -> None:
        if self.task is not None and not self.task.done():
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        self.task = None


class AppUsageTool(BaseTool):
    name: str = "app_usage"
    description: str = (
        "How long each program was in front on this computer while the human was using it (screen time per app). "
        "action=today, action=yesterday, action=day with `date` (YYYY-MM-DD), action=week (the last 7 days). "
        "action=pause / resume stops or restarts the counting; action=forget erases all totals (the human's only). "
        "Counts programs only (no window titles, no websites), sampled every 30 seconds, kept 90 days on this computer. "
        "Not for what is running now or for CPU and memory (use `desktop`)."
    )
    parameters: dict = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["today", "yesterday", "day", "week", "pause", "resume", "forget"]},
            "date": {"type": "string", "description": "YYYY-MM-DD, for action=day"},
        },
        "required": ["action"],
    }
    journal_provider: Callable[[], Journal] = Field(default=get_journal, exclude=True)
    clock: Callable[[], float] = Field(default=time.time, exclude=True)

    def _day(self, journal: Journal, day: str, label: str) -> str:
        totals = read_day(journal, day)
        total = sum(totals.values())
        if total < 30:
            note = " Counting is paused." if paused(journal) else ""
            return f"Nothing counted for {label} ({day}).{note}"
        return f"{label.capitalize()} ({day}): {span(total)} at the screen. {top(totals)}."

    async def execute(self, action: str, date: str = "", **_: Any) -> ToolResult:
        journal = self.journal_provider()
        now = self.clock()
        if action in ("today", "yesterday"):
            day = day_of(now if action == "today" else now - 86400)
            return ToolResult(output=await asyncio.to_thread(self._day, journal, day, action))
        if action == "day":
            if not _DATE.match(date.strip()):
                return ToolResult(error="action=day needs `date` as YYYY-MM-DD")
            return ToolResult(output=await asyncio.to_thread(self._day, journal, date.strip(), "that day"))
        if action == "week":
            rows = await asyncio.to_thread(week, journal, now)
            merged: Dict[str, float] = {}
            for totals in rows.values():
                for app, s in totals.items():
                    merged[app] = merged.get(app, 0.0) + s
            total = sum(merged.values())
            if total < 30:
                return ToolResult(output="Nothing counted in the last 7 days." + (" Counting is paused." if paused(journal) else ""))
            per_day = "; ".join(f"{d[5:]} {span(sum(t.values()))}" for d, t in rows.items() if sum(t.values()) >= 30)
            return ToolResult(output=f"Last 7 days: {span(total)} at the screen. {top(merged)}. Per day: {per_day}.")
        if action in ("pause", "resume"):
            await asyncio.to_thread(journal.set_meta, PAUSED, "1" if action == "pause" else "0")
            return ToolResult(output="App usage counting is paused; nothing is added until you say resume." if action == "pause"
                              else "App usage counting is on again.")
        if action == "forget":
            n = await asyncio.to_thread(forget, journal)
            return ToolResult(output=f"Erased the app usage totals of {n} day(s). Counting goes on from now" +
                              (" (it is paused)." if paused(journal) else "."))
        return ToolResult(error="action must be today, yesterday, day, week, pause, resume or forget")
