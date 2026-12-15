"""A lean request for every brain (audit 2026-12-15).

Every request carried the full manual of every tool (29 built-in tools, about 6,800 tokens; with the persona and the
guide about 10,000 tokens before any history) and every tool result ever read in the task, up to 10,000 characters
each. Only two brains had a request budget, so the others got all of it: a 46,000-token request was measured, and the
first failover to an 8,000-token brain then had to cut it down under pressure.

Two steps, applied to every call (brains._call), neither of which takes a tool away:

- `slim_tools`: the tools a request is likely to need keep their full manual: the essential ones, the ones this
  conversation already called, the ones the request names, and the ones whose name or description shares words with
  the request. Every other tool stays callable with its compact manual (brains.compact_tools: name, first sentence,
  parameter names, types, enums, required).
- `clear_old_results`: once a conversation is past SOFT_TOKENS, tool results older than the newest KEEP_RESULTS are
  cut to CLEARED_TO characters (head and tail), with a line saying so. The agent's own memory keeps the full text;
  only the copy sent to the brain is cut, and the tool can be called again.

Pure functions; nothing here calls a brain."""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

SOFT_TOKENS = int(os.getenv("SYRAX_SOFT_TOKENS", "20000"))
KEEP_RESULTS = 8
CLEARED_TO = 1200
CLEARED_NOTE = "\n[an older tool result, shortened to save context; call the tool again if you need all of it]"
MIN_SHARED = 2  # words a tool's name and description share with the request before its full manual is sent
ALWAYS_FULL = frozenset({"str_replace_editor"})  # file work is everyday work; its manual is short
ENABLED = os.getenv("SYRAX_SLIM", "1") != "0"


def _name(t: dict) -> str:
    return str((t.get("function") or {}).get("name") or "")


def _text_of(content: Any) -> str:
    """A message's text; a content made of parts (text and images) gives its text parts."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(str(p.get("text") or "") for p in content if isinstance(p, dict))
    return ""


def _request_text(messages: List[dict]) -> str:
    """The two newest human turns (never a console step prompt), as text."""
    from syrax import brains

    turns = [_text_of(m.get("content")) for m in messages if m.get("role") == "user"]
    return " ".join([t for t in turns if t and t not in brains.STEP_PROMPTS][-2:])


def relevant(tools: List[dict], messages: List[dict]) -> set:
    """Names of the tools whose full manual this request should carry."""
    from syrax import brains

    text = _request_text(messages)
    low, want = text.lower(), brains._words(text)
    keep = {n for n in map(_name, tools) if n in brains.ESSENTIAL_TOOLS or n in ALWAYS_FULL}
    keep |= {_name(t) for t in brains.tools_in_use(tools, messages)}
    for t in tools:
        n = _name(t)
        if not n or n in keep:
            continue
        own = brains._words(n.replace("_", " "))
        if n.lower() in low or n.replace("_", " ").lower() in low or (own and own <= want):
            keep.add(n)
            continue
        described = brains._words(str((t.get("function") or {}).get("description") or ""))
        if len(want & (own | described)) >= MIN_SHARED and (want & own):
            keep.add(n)
    return keep


def slim_tools(tools: Optional[List[dict]], messages: List[dict]) -> Optional[List[dict]]:
    """`tools` with a compact manual for the ones this request is unlikely to need; the same list when off or empty."""
    if not ENABLED or not tools:
        return tools
    from syrax import brains

    keep = relevant(tools, messages)
    if len(keep) >= len(tools):
        return tools
    small = {_name(t): t for t in brains.compact_tools(tools)}
    return [t if _name(t) in keep else small.get(_name(t), t) for t in tools]


def clear_old_results(messages: List[dict], soft_tokens: Optional[int] = None) -> List[dict]:
    """The messages with old, long tool results shortened once the conversation is past the soft budget."""
    if not ENABLED:
        return messages
    from syrax import brains

    limit = SOFT_TOKENS if soft_tokens is None else soft_tokens
    if brains.count_tokens(messages) <= limit:
        return messages
    results = [i for i, m in enumerate(messages) if m.get("role") == "tool"]
    old = set(results[:-KEEP_RESULTS]) if len(results) > KEEP_RESULTS else set()
    out: List[dict] = []
    for i, m in enumerate(messages):
        c = m.get("content")
        if i in old and isinstance(c, str) and len(c) > CLEARED_TO + len(CLEARED_NOTE) + 80:
            m = {**m, "content": brains._clip_text(c, CLEARED_TO) + CLEARED_NOTE}
        out.append(m)
    return out


def saving(tools: Optional[List[dict]], messages: List[dict]) -> Dict[str, Any]:
    """What the two steps save on this request, in tokens (for the log and the tests)."""
    from syrax import brains

    lean_tools, lean_msgs = slim_tools(tools, messages), clear_old_results(messages)
    return {"tools_before": brains.count_tokens(tools or []), "tools_after": brains.count_tokens(lean_tools or []),
            "messages_before": brains.count_tokens(messages), "messages_after": brains.count_tokens(lean_msgs),
            "full_manuals": len(relevant(tools or [], messages)), "tools": len(tools or [])}
