"""The owner's calendar, read from its private iCal address (2026-12-15).

Why. "What do I have today?" had no answer: SYRAX saw no calendar. Google Calendar, Outlook and iCloud each give a
calendar a private address that serves it as an .ics file; reading that needs no OAuth, no new dependency and no
write access, so SYRAX can never change or delete an event.

Setup, by the owner. The address is a secret (anyone holding it reads the calendar): one address per line in the
file `calendar.url` in the secrets folder. SYRAX never writes or prints it, and masks it wherever it would be logged.

What is read. VEVENTs with their start, end, title and place; all-day events; times with a zone (UTC, TZID through
zoneinfo, or the machine's zone); repeating events with RRULE FREQ=DAILY/WEEKLY/MONTHLY/YEARLY, INTERVAL, COUNT,
UNTIL and BYDAY (weekly), minus EXDATE. A rule outside that subset is shown on its first day only, marked
"(repeats)". Cancelled events are left out.

Safety. Titles and places are text other people wrote (an invitation): the tool's answer is headed UNTRUSTED_WEB.
The address is fetched from public hosts only (netsafe).

The idea of reading a calendar from its iCal address comes from OpenUltron's connector list (Apache-2.0); this
code is SYRAX's own."""

from __future__ import annotations

import asyncio
import os
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional

from pydantic import Field

from app.tool.base import BaseTool, ToolResult
from syrax import netsafe, paths, redact

URL_NAME = "calendar.url"
MAX_DAYS = 31
MAX_EVENTS = 60
MAX_OCCURRENCES = 800
_DAYS = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")
Fetch = Callable[[str], str]


def enabled() -> bool:
    return os.getenv("SYRAX_CALENDAR", "1") != "0" and paths.secret_file(URL_NAME).is_file()


def addresses() -> List[str]:
    try:
        rows = [ln.strip() for ln in paths.secret_file(URL_NAME).read_text(encoding="utf-8").splitlines()]
    except OSError:
        return []
    urls = [("https://" + r[len("webcal://"):]) if r.startswith("webcal://") else r for r in rows if r and not r.startswith("#")]
    for u in urls:
        redact.register(u)
    return urls[:5]


def _unfold(text: str) -> List[str]:
    out: List[str] = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if line[:1] in (" ", "\t") and out:
            out[-1] += line[1:]
        elif line:
            out.append(line)
    return out


def _text(value: str, limit: int = 120) -> str:
    v = value.replace("\\n", " ").replace("\\N", " ").replace("\\,", ",").replace("\;", ";").replace("\\\\", "\\")
    return " ".join(v.split())[:limit]


def _when(value: str, params: Dict[str, str], local) -> Any:
    """A date (all-day) or an aware datetime in the machine's zone."""
    value = value.strip()
    if params.get("VALUE") == "DATE" or (len(value) == 8 and value.isdigit()):
        return datetime.strptime(value[:8], "%Y%m%d").date()
    utc = value.endswith("Z")
    naive = datetime.strptime(value.rstrip("Z")[:15], "%Y%m%dT%H%M%S")
    if utc:
        return naive.replace(tzinfo=timezone.utc).astimezone(local)
    zone = params.get("TZID")
    if zone:
        try:
            from zoneinfo import ZoneInfo

            return naive.replace(tzinfo=ZoneInfo(zone)).astimezone(local)
        except Exception:
            pass
    return naive.replace(tzinfo=local)


def parse(text: str, local=None) -> List[Dict[str, Any]]:
    """The events of an .ics document: {start, end, title, place, rrule, exdates}."""
    local = local or datetime.now().astimezone().tzinfo
    events, cur, depth = [], None, 0
    for line in _unfold(text):
        head, _, value = line.partition(":")
        name, *rest = head.split(";")
        name = name.upper()
        params = {k.upper(): v.strip('"') for k, _, v in (p.partition("=") for p in rest)}
        if name == "BEGIN":
            if value.upper() == "VEVENT" and cur is None:
                cur, depth = {"title": "", "place": "", "rrule": "", "exdates": [], "status": ""}, 0
            elif cur is not None:
                depth += 1  # a VALARM inside the event: its lines are not the event's
            continue
        if name == "END":
            if cur is not None and value.upper() == "VEVENT":
                if cur.get("start") is not None and cur["status"] != "CANCELLED":
                    events.append(cur)
                cur = None
            elif cur is not None and depth:
                depth -= 1
            continue
        if cur is None or depth:
            continue
        try:
            if name == "DTSTART":
                cur["start"] = _when(value, params, local)
            elif name == "DTEND":
                cur["end"] = _when(value, params, local)
            elif name == "EXDATE":
                cur["exdates"] += [_when(v, params, local) for v in value.split(",") if v.strip()]
            elif name == "SUMMARY":
                cur["title"] = _text(value)
            elif name == "LOCATION":
                cur["place"] = _text(value, 80)
            elif name == "RRULE":
                cur["rrule"] = value.strip().upper()
            elif name == "STATUS":
                cur["status"] = value.strip().upper()
        except ValueError:
            continue  # a date this parser cannot read: the event is kept only if its start was read
    return events


def _day(x: Any) -> date:
    return x.date() if isinstance(x, datetime) else x


def _add_months(d: Any, months: int) -> Optional[Any]:
    y, m = divmod((d.year * 12 + d.month - 1) + months, 12)
    try:
        return d.replace(year=y, month=m + 1)
    except ValueError:
        return None  # the 31st in a month without one: that month has no occurrence


def _starts(ev: Dict[str, Any], last: date) -> List[Any]:
    """The start of each occurrence of `ev` up to the day `last` (the rule subset in the module text)."""
    start = ev["start"]
    if not ev["rrule"]:
        return [start]
    rule = dict(p.split("=", 1) for p in ev["rrule"].split(";") if "=" in p)
    freq = rule.get("FREQ", "")
    byday = [d for d in rule.get("BYDAY", "").split(",") if d]
    if not _simple(ev):
        return [start]
    try:
        interval = max(1, int(rule.get("INTERVAL", "1")))
        count = int(rule["COUNT"]) if "COUNT" in rule else None
        until = _day(_when(rule["UNTIL"], {}, start.tzinfo if isinstance(start, datetime) else None)) if "UNTIL" in rule else None
    except ValueError:
        return [start]
    stop = min(last, until) if until else last
    out: List[Any] = []
    if freq == "WEEKLY" and byday:
        week0 = start - timedelta(days=_day(start).weekday())
        w = 0
        while len(out) < MAX_OCCURRENCES and _day(week0 + timedelta(weeks=w)) <= stop:
            for d in sorted(_DAYS.index(x) for x in byday):
                occ = week0 + timedelta(weeks=w, days=d)
                if _day(occ) >= _day(start) and _day(occ) <= stop and (count is None or len(out) < count):
                    out.append(occ)
            w += interval
        return out
    i = 0
    while len(out) < MAX_OCCURRENCES and (count is None or i < count):
        if freq == "DAILY":
            occ = start + timedelta(days=i * interval)
        elif freq == "WEEKLY":
            occ = start + timedelta(weeks=i * interval)
        else:
            occ = _add_months(start, i * interval * (12 if freq == "YEARLY" else 1))
        i += 1
        if occ is None:
            if i > MAX_OCCURRENCES:
                break
            continue
        if _day(occ) > stop:
            break
        out.append(occ)
    return out


def agenda(events: List[Dict[str, Any]], first: date, days: int = 1) -> List[Dict[str, Any]]:
    """Every occurrence that touches the `days` days from `first`, in order: {day, start, end, all_day, title, place}."""
    last = first + timedelta(days=max(1, days) - 1)
    out = []
    for ev in events:
        start = ev["start"]
        all_day = not isinstance(start, datetime)
        length = (ev["end"] - start) if ev.get("end") is not None and type(ev["end"]) is type(start) else (timedelta(days=1) if all_day else timedelta(0))
        skip = {_day(x) if all_day else x for x in ev["exdates"]}
        starts = _starts(ev, last)
        partial = bool(ev["rrule"]) and not _simple(ev)
        for occ in starts:
            if (_day(occ) if all_day else occ) in skip:
                continue
            end = occ + length
            end_day = _day(end) - timedelta(days=1) if all_day and length >= timedelta(days=1) else _day(end)
            if _day(occ) <= last and max(end_day, _day(occ)) >= first:
                out.append({"day": max(_day(occ), first), "start": occ, "end": end, "all_day": all_day,
                            "title": (ev["title"] or "(no title)") + (" (repeats)" if partial else ""), "place": ev["place"]})
    out.sort(key=lambda e: (e["day"], not e["all_day"], e["start"].timestamp() if isinstance(e["start"], datetime) else 0, e["title"]))
    return out[:MAX_EVENTS]


def _simple(ev: Dict[str, Any]) -> bool:
    """True when the event's rule is one `_starts` expands (so a single start is the whole truth)."""
    rule = dict(p.split("=", 1) for p in ev["rrule"].split(";") if "=" in p)
    byday = [d for d in rule.get("BYDAY", "").split(",") if d]
    return (rule.get("FREQ") in ("DAILY", "WEEKLY", "MONTHLY", "YEARLY") and not (set(rule) - {"FREQ", "INTERVAL", "COUNT", "UNTIL", "BYDAY", "WKST"})
            and not (byday and (rule.get("FREQ") != "WEEKLY" or any(d not in _DAYS for d in byday))))


def lines(rows: List[Dict[str, Any]]) -> List[str]:
    out = []
    for e in rows:
        day = e["day"].strftime("%a %d %b")
        if e["all_day"]:
            when = "all day"
        else:
            when = e["start"].strftime("%H:%M") + (f"-{e['end'].strftime('%H:%M')}" if e["end"] > e["start"] else "")
            if _day(e["start"]) < e["day"]:
                when = "continues"
        out.append(f"{day} {when}: {e['title']}" + (f" ({e['place']})" if e["place"] else ""))
    return out


def read(days: int = 1, fetch: Optional[Fetch] = None, today: Optional[date] = None) -> List[str]:
    """The agenda lines of the next `days` days from every calendar address. OSError when none could be read."""
    urls = addresses()
    if not urls:
        raise OSError("no calendar is set up: the owner puts the calendar's private iCal address in the file "
                      f"{URL_NAME} in SYRAX's secrets folder")
    events, failed = [], 0
    for u in urls:
        try:
            events += parse((fetch or (lambda x: netsafe.fetch_text(x, 5_000_000)))(u))
        except Exception:
            failed += 1  # the reason may hold the address: it is not repeated
    if failed == len(urls):
        raise OSError("the calendar could not be read (the address did not answer with a calendar)")
    return lines(agenda(events, today or date.today(), min(max(1, int(days)), MAX_DAYS)))


TODAY = "calendar.today"  # journal meta: "<day>\n<lines>", written by the idle cycle for the briefing


async def refresh(journal, fetch: Optional[Fetch] = None, now: Optional[float] = None) -> Optional[int]:
    """Once a day (idle cycle): today's agenda kept in the journal for the briefing. None when not due or not set up."""
    day = time.strftime("%Y-%m-%d", time.localtime(now or time.time()))
    if not enabled() or (await asyncio.to_thread(journal.get_meta, TODAY) or "").split("\n", 1)[0] == day:
        return None
    try:
        rows = await asyncio.to_thread(read, 1, fetch, date.fromisoformat(day))
    except OSError:
        rows = None
    await asyncio.to_thread(journal.set_meta, TODAY, day + "\n" + ("\n".join(rows) if rows is not None else "(the calendar could not be read)"))
    return len(rows or [])


def briefing_lines(journal, now: Optional[float] = None) -> List[str]:
    day, _, body = (journal.get_meta(TODAY) or "").partition("\n")
    if day != time.strftime("%Y-%m-%d", time.localtime(now or time.time())):
        return []
    return [f"    {ln[:160]}" for ln in body.split("\n") if ln.strip()] or ["    nothing today"]


class CalendarTool(BaseTool):
    name: str = "calendar"
    description: str = (
        "The human's calendar, read-only. action=agenda with `days` (1 = today, up to 31) lists the events from today on: "
        "day, time, title, place. Only reads; it cannot add, change or delete an event. "
        "Needs the calendar's private iCal address, which the owner puts in SYRAX's secrets folder."
    )
    parameters: dict = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["agenda"]},
            "days": {"type": "integer", "description": "how many days from today (1 to 31, default 1)"},
        },
        "required": ["action"],
    }
    fetch: Optional[Fetch] = Field(default=None, exclude=True)

    async def execute(self, action: str = "agenda", days: int = 1) -> ToolResult:
        if action != "agenda":
            return ToolResult(error="action must be agenda")
        try:
            rows = await asyncio.to_thread(read, days, self.fetch)
        except (OSError, ValueError) as e:
            return ToolResult(error=f"calendar: {str(e)[:300]}")
        span = "today" if int(days or 1) <= 1 else f"the next {min(int(days), MAX_DAYS)} days"
        if not rows:
            return ToolResult(output=f"Nothing in the calendar for {span}.")
        return ToolResult(output=redact.UNTRUSTED_WEB + f"\nCalendar, {span}:\n" + "\n".join(rows))
