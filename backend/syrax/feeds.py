"""News feeds (RSS and Atom) the human follows (2026-12-15).

Why. Watched topics (topics.py) search the news for a subject; a feed is a source the human chose: a newspaper, a
blog, a release page. `feeds` adds, lists, removes and reads them. Twice a day, when idle, SYRAX reads each feed and
journals only the stories not reported before, as `topic.news` under the feed's name, so the UI, the voice and the
daily briefing show them the way they show watched topics.

Safety. A feed address is fetched from public hosts only (netsafe). A feed's text is somebody else's: what `read`
returns is headed UNTRUSTED_WEB. The XML is parsed with the standard library; a feed that declares a DOCTYPE or an
ENTITY is refused (entity expansion), and titles are cut to plain text.

The feed list lives in the journal's meta table. No new dependency. The idea of an RSS connector comes from
OpenUltron (Apache-2.0); this code is SYRAX's own."""

from __future__ import annotations

import asyncio
import html
import json
import re
import time
import xml.etree.ElementTree as ET
from typing import Any, Callable, Dict, List, Optional

from pydantic import Field

from app.tool.base import BaseTool, ToolResult
from syrax import netsafe, redact
from syrax.journal import Journal, get_journal

META = "feeds"
CHECKED = "feed.checked."
EVERY_S = 12 * 3600
MAX_FEEDS = 20
MAX_ITEMS = 5
_TAG = re.compile(r"<[^>]+>")
_NAME = re.compile(r"[^\w .&'-]+", re.UNICODE)
Fetch = Callable[[str], str]
# 2026-12-20: sources people ask for by name; their feed address is public and needs no key
KNOWN = {"hacker news": "https://news.ycombinator.com/rss", "hackernews": "https://news.ycombinator.com/rss", "hn": "https://news.ycombinator.com/rss"}


def _plain(text: Any, limit: int = 160) -> str:
    return " ".join(html.unescape(_TAG.sub(" ", str(text or ""))).split())[:limit]


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def parse(xml_text: str, n: int = MAX_ITEMS) -> List[Dict[str, str]]:
    """The newest `n` stories of an RSS or Atom document, as {title, url, date}. ValueError when it is not a feed."""
    head = xml_text[:4000].lower()
    if "<!doctype" in head or "<!entity" in xml_text.lower():
        raise ValueError("a feed that declares a DOCTYPE or an ENTITY is not read")
    try:
        root = ET.fromstring(xml_text.encode("utf-8"))
    except ET.ParseError as e:
        raise ValueError(f"not a feed (XML error: {e})")
    out: List[Dict[str, str]] = []
    for node in root.iter():
        if _local(node.tag) not in ("item", "entry"):
            continue
        title = url = date = ""
        for child in node:
            tag = _local(child.tag)
            if tag == "title":
                title = _plain("".join(child.itertext()))
            elif tag == "link" and not url:
                url = (child.get("href") or child.text or "").strip() if child.get("rel") in (None, "alternate") else ""
            elif tag in ("pubdate", "updated", "published", "date") and not date:
                date = _plain(child.text, 40)
        if title and url.startswith(("http://", "https://")):
            out.append({"title": title, "url": url[:500], "date": date})
        if len(out) >= n:
            break
    if not out and _local(root.tag) not in ("rss", "feed", "rdf"):
        raise ValueError("not an RSS or Atom feed")
    return out


def followed(journal: Journal) -> List[Dict[str, str]]:
    try:
        rows = json.loads(journal.get_meta(META) or "[]")
    except ValueError:
        return []
    return [r for r in rows if isinstance(r, dict) and r.get("name") and r.get("url")]


def follow(journal: Journal, url: str, name: str = "", fetch: Optional[Fetch] = None) -> Dict[str, Any]:
    """Add a feed after reading it once (so a wrong address is refused now, not at night)."""
    known = KNOWN.get(" ".join((url or "").lower().split()))
    if known:
        url, name = known, name or "Hacker News"
    url = netsafe.check_public(url) if fetch is None else url.strip()
    items = parse((fetch or netsafe.fetch_text)(url))
    rows = followed(journal)
    name = " ".join(_NAME.sub(" ", name or "").split())[:40]
    if not name:
        from urllib.parse import urlsplit

        name = (urlsplit(url).hostname or "feed").removeprefix("www.")[:40]
    if any(r["url"] == url or r["name"].lower() == name.lower() for r in rows):
        raise ValueError(f"already following {name!r} or that address")
    if len(rows) >= MAX_FEEDS:
        raise ValueError(f"at most {MAX_FEEDS} feeds; remove one first")
    journal.set_meta(META, json.dumps(rows + [{"name": name, "url": url}]))
    return {"name": name, "url": url, "items": items}


def unfollow(journal: Journal, name: str) -> bool:
    rows = followed(journal)
    keep = [r for r in rows if r["name"].lower() != (name or "").strip().lower()]
    if len(keep) == len(rows):
        return False
    journal.set_meta(META, json.dumps(keep))
    return True


def due(journal: Journal, now: Optional[float] = None) -> List[Dict[str, str]]:
    now = now or time.time()
    out = []
    for r in followed(journal):
        try:
            last = float(journal.get_meta(CHECKED + r["name"].lower()) or 0)
        except ValueError:
            last = 0.0
        if now - last >= EVERY_S:
            out.append(r)
    return out


async def check(journal: Journal, fetch: Optional[Fetch] = None, now: Optional[float] = None) -> List[Dict[str, Any]]:
    """Read every due feed once; journal the stories not reported before (topic.news under the feed's name)."""
    from syrax import topics

    now = now or time.time()
    found = []
    for r in await asyncio.to_thread(due, journal, now):
        await asyncio.to_thread(journal.set_meta, CHECKED + r["name"].lower(), str(now))  # a broken feed waits its turn too
        try:
            items = parse(await asyncio.to_thread(fetch or netsafe.fetch_text, r["url"]), MAX_ITEMS * 2)
        except Exception:
            continue
        seen = await asyncio.to_thread(topics.reported_urls, journal, r["name"])
        new = [{**i, "source": r["name"]} for i in items if i["url"] not in seen][:MAX_ITEMS]
        if new:
            await journal.record("topic.news", {"topic": r["name"], "items": new, "feed": True})
            found.append({"topic": r["name"], "items": new})
    return found


class FeedsTool(BaseTool):
    name: str = "feeds"
    description: str = (
        "News feeds (RSS/Atom) the human follows. action=add with `url` (and a short `name`; `url` may be just \"hacker news\"), action=list, "
        "action=remove with `name`, action=read (the newest headlines of one feed by `name`, or of all). "
        "Twice a day SYRAX reads each feed and reports only new stories (a notice and the daily briefing). "
        "Only for feed addresses; to search the news for a subject use `watch_topic` or `research`."
    )
    parameters: dict = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["add", "list", "remove", "read"]},
            "url": {"type": "string", "description": "the feed's address, for add"},
            "name": {"type": "string", "description": "a short name for the feed"},
        },
        "required": ["action"],
    }
    journal_provider: Callable[[], Journal] = Field(default=get_journal, exclude=True)
    fetch: Optional[Fetch] = Field(default=None, exclude=True)

    async def execute(self, action: str, url: str = "", name: str = "") -> ToolResult:
        journal = self.journal_provider()
        try:
            if action == "add":
                f = await asyncio.to_thread(follow, journal, url, name, self.fetch)
                return ToolResult(output=f"Following '{f['name']}' ({len(f['items'])} stories there now). New ones are reported twice a day.")
            if action == "list":
                rows = await asyncio.to_thread(followed, journal)
                return ToolResult(output="Feeds: " + "; ".join(f"{r['name']} ({r['url']})" for r in rows) if rows else "No feeds followed.")
            if action == "remove":
                ok = await asyncio.to_thread(unfollow, journal, name)
                return ToolResult(output=f"No longer following '{name}'.") if ok else ToolResult(error=f"not following {name!r}")
            if action == "read":
                rows = [r for r in await asyncio.to_thread(followed, journal) if not name or r["name"].lower() == name.strip().lower()]
                if not rows:
                    return ToolResult(error=f"not following {name!r}" if name else "no feeds followed; add one with action=add")
                lines = []
                for r in rows:
                    try:
                        items = parse(await asyncio.to_thread(self.fetch or netsafe.fetch_text, r["url"]))
                    except Exception as e:
                        lines.append(f"{r['name']}: could not be read ({str(e)[:120]})")
                        continue
                    lines.append(f"{r['name']}:" + "".join(f"\n- {i['title']} ({i['date'] or 'no date'}) {i['url']}" for i in items))
                return ToolResult(output=redact.UNTRUSTED_WEB + "\n" + "\n".join(lines))
            return ToolResult(error="action must be add, list, remove or read")
        except (ValueError, OSError) as e:
            return ToolResult(error=f"feeds: {str(e)[:300]}")
