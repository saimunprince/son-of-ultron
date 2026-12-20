"""The owner's GitHub notifications, read-only (2026-12-20).

Why. "Anything on GitHub for me?" had no answer: `github_search` searches public projects without a token and sees
nothing addressed to the owner. With a token of the owner's, GitHub's notifications list says which pull requests
ask for a review, where they were mentioned and which issues moved; the daily briefing gets one line.

Setup, by the owner. A classic personal access token with the `notifications` scope only (GitHub > Settings >
Developer settings > Personal access tokens > Tokens (classic)), alone in the file `github.token` in the secrets
folder. That scope reads notifications of public repositories; private ones need `repo`, which the owner may choose
to give. SYRAX never writes or prints the token and masks it wherever it would be logged.

What is read. The unread notifications (or all of the last weeks): repository, kind, title, why it reached the owner,
when. Nothing is marked as read, no thread is muted, nothing is posted: this module sends GET requests only.

Safety. The token goes to api.github.com alone, over HTTPS, and a redirect is refused, so no other host ever sees
it. Titles are text other people wrote: the tool's answer is headed UNTRUSTED_WEB.

Switch: SYRAX_GITHUB_INBOX=0 removes the tool. No new dependency. The idea of a notifications connector comes from
OpenUltron (Apache-2.0); this code is SYRAX's own."""

from __future__ import annotations

import asyncio
import json
import os
import time
from typing import Any, Callable, Dict, List, Optional

from pydantic import Field

from app.tool.base import BaseTool, ToolResult
from syrax import netsafe, paths, redact

TOKEN_NAME = "github.token"
API = "https://api.github.com/notifications"
TIMEOUT_S = 15.0
MAX_ROWS = 50
SHOWN = 20
TODAY = "github.today"  # journal meta: "<day>\n<line>", written by the idle cycle for the briefing
REASONS = {
    "review_requested": "review requested", "mention": "mentioned you", "team_mention": "your team was mentioned",
    "assign": "assigned to you", "author": "your thread", "comment": "you commented", "ci_activity": "CI run",
    "state_change": "you changed its state", "subscribed": "watching", "manual": "subscribed", "invitation": "invitation",
    "security_alert": "security alert", "approval_requested": "approval requested", "member_feature_requested": "feature request",
}
FIRST = ("security_alert", "review_requested", "approval_requested", "mention", "team_mention", "assign")  # shown first
Fetch = Callable[[str, str], str]  # (url, token) -> the body


def enabled() -> bool:
    return os.getenv("SYRAX_GITHUB_INBOX", "1") != "0" and paths.secret_file(TOKEN_NAME).is_file()


def token() -> str:
    try:
        rows = [ln.strip() for ln in paths.secret_file(TOKEN_NAME).read_text(encoding="utf-8").splitlines()]
    except OSError:
        return ""
    value = next((r for r in rows if r and not r.startswith("#")), "")
    if value:
        redact.register(value)
    return value


def _get(url: str, tok: str) -> str:
    """One GET to api.github.com with the token. A redirect is an error: the token is never sent to a second host."""
    import httpx

    url = netsafe.check_public(url)
    if netsafe.host_of(url) != "api.github.com" or not url.startswith("https://"):
        raise OSError("the token is sent to https://api.github.com only")
    headers = {"Authorization": f"Bearer {tok}", "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
               "User-Agent": "notification-reader/1.0"}
    with httpx.Client(timeout=TIMEOUT_S, follow_redirects=False, headers=headers) as client:
        r = client.get(url)
    if r.status_code == 401:
        raise OSError("GitHub refused the token (expired or revoked); the owner puts a new one in github.token")
    if r.status_code in (403, 404):
        raise OSError(f"GitHub answered {r.status_code}: the token needs the `notifications` scope (a classic token), or the limit is reached")
    if r.status_code != 200:
        raise OSError(f"GitHub answered HTTP {r.status_code}")
    if len(r.content) > 2_000_000:
        raise OSError("the answer is too large")
    return r.text


def parse(body: str) -> List[Dict[str, Any]]:
    """[{repo, kind, title, reason, when, unread}] from the API's answer, the ones that ask for the owner first."""
    try:
        data = json.loads(body)
    except ValueError:
        raise OSError("GitHub's answer was not JSON")
    if not isinstance(data, list):
        raise OSError("GitHub's answer was not a list of notifications")
    out: List[Dict[str, Any]] = []
    for n in data[:MAX_ROWS]:
        if not isinstance(n, dict):
            continue
        subject = n.get("subject") if isinstance(n.get("subject"), dict) else {}
        repo = n.get("repository") if isinstance(n.get("repository"), dict) else {}
        title = " ".join(str(subject.get("title") or "").split())[:160]
        if not title:
            continue
        out.append({"repo": " ".join(str(repo.get("full_name") or "?").split())[:80],
                    "kind": {"PullRequest": "PR", "Issue": "issue"}.get(str(subject.get("type") or ""), str(subject.get("type") or "?")[:24]),
                    "title": title, "reason": str(n.get("reason") or "")[:40], "when": str(n.get("updated_at") or "")[:10],
                    "unread": bool(n.get("unread", True))})
    out.sort(key=lambda r: (FIRST.index(r["reason"]) if r["reason"] in FIRST else len(FIRST)))  # stable: newest first within a group
    return out


def read(all_: bool = False, repo: str = "", fetch: Optional[Fetch] = None) -> List[Dict[str, Any]]:
    tok = token()
    if not tok:
        raise OSError("not set up: the owner puts a GitHub token in the file github.token in SYRAX's secrets folder")
    rows = parse((fetch or _get)(f"{API}?per_page={MAX_ROWS}&all={'true' if all_ else 'false'}", tok))
    want = repo.strip().lower()
    return [r for r in rows if (all_ or r["unread"]) and (not want or want in r["repo"].lower())]


def lines(rows: List[Dict[str, Any]]) -> List[str]:
    return [f"- {r['repo']}: {r['kind']} \"{r['title']}\" ({REASONS.get(r['reason'], r['reason'] or 'notification')}"
            f"{', ' + r['when'] if r['when'] else ''}{'' if r['unread'] else ', read'})" for r in rows]


def summary(rows: List[Dict[str, Any]]) -> str:
    """One line for the briefing: how many are unread and how many ask for the owner. No titles (other people's text)."""
    if not rows:
        return "nothing unread"
    asks = [f"{sum(1 for r in rows if r['reason'] == k)} {label}" for k, label in
            (("security_alert", "security alerts"), ("review_requested", "review requests"), ("mention", "mentions"), ("assign", "assignments"))
            if any(r["reason"] == k for r in rows)]
    repos = sorted({r["repo"] for r in rows})
    return (f"{len(rows)}{'+' if len(rows) >= MAX_ROWS else ''} unread" + (f" ({', '.join(asks)})" if asks else "")
            + f" in {len(repos)} repositor{'y' if len(repos) == 1 else 'ies'}")


async def refresh(journal, fetch: Optional[Fetch] = None, now: Optional[float] = None) -> Optional[int]:
    """Once a day (idle cycle): the unread count kept in the journal for the briefing. None when not due or not set up."""
    day = time.strftime("%Y-%m-%d", time.localtime(now or time.time()))
    if not enabled() or (await asyncio.to_thread(journal.get_meta, TODAY) or "").split("\n", 1)[0] == day:
        return None
    try:
        rows: Optional[List[Dict[str, Any]]] = await asyncio.to_thread(read, False, "", fetch)
    except OSError:
        rows = None
    await asyncio.to_thread(journal.set_meta, TODAY, day + "\n" + (summary(rows) if rows is not None else "(could not be read)"))
    return len(rows or [])


def briefing_lines(journal, now: Optional[float] = None) -> List[str]:
    day, _, body = (journal.get_meta(TODAY) or "").partition("\n")
    if day != time.strftime("%Y-%m-%d", time.localtime(now or time.time())) or not body.strip():
        return []
    return [f"- GitHub: {body.strip()[:160]}"]


class GithubInboxTool(BaseTool):
    name: str = "github_inbox"
    description: str = (
        "The owner's GitHub notifications, read-only: review requests, mentions, assignments, activity on watched "
        "threads. action=list shows the unread ones (`all`=true includes the read ones, `repo` keeps one repository). "
        "It only reads: nothing is marked as read and nothing is posted. To search public projects use `github_search`."
    )
    parameters: dict = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["list"]},
            "all": {"type": "boolean", "description": "also the ones already read (default false)"},
            "repo": {"type": "string", "description": "only this repository (a part of owner/name)"},
        },
        "required": ["action"],
    }
    fetch: Optional[Fetch] = Field(default=None, exclude=True)

    async def execute(self, action: str = "list", all: bool = False, repo: str = "") -> ToolResult:  # noqa: A002 (the API's word)
        if action != "list":
            return ToolResult(error="action must be list")
        try:
            rows = await asyncio.to_thread(read, bool(all), repo, self.fetch)
        except (OSError, ValueError) as e:
            return ToolResult(error=redact.mask(f"github_inbox: {str(e)[:300]}"))
        what = "notifications" if all else "unread notifications"
        if not rows:
            return ToolResult(output=f"No {what} on GitHub" + (f" for {repo}" if repo.strip() else "") + ".")
        more = f"\n(the first {SHOWN} of {len(rows)})" if len(rows) > SHOWN else ""
        return ToolResult(output=redact.mask(redact.UNTRUSTED_WEB + f"\nGitHub, {len(rows)} {what}:\n" + "\n".join(lines(rows[:SHOWN])) + more))
