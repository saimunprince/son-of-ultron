"""The owner's name stays on this computer (2026-12-16).

Why. Everything a cloud brain is asked contains what the owner typed and what SYRAX remembers of them, their name
included: "The owner's name is ...", "Reply to ... in Banglish". The model needs to know that there is an owner and
what they like, not what they are called.

How. The owner writes the names to keep (first name, full name, an email address; one per line) in the file
`owner.names` in SYRAX's secrets folder. On the way to a brain that is not on this computer, every one of them is
replaced in every message by a stand-in, `[OWNER-1]`, `[OWNER-2]`, ...; in the answer (the text and the arguments of
the tool calls) the stand-ins are put back before anything else sees it. So the journal, the memory, the screen, the
voice and the tools work with the real name, and the provider never receives it. The local brain (Ollama) gets the
messages as they are.

Where. privatename.install(router) wraps the router's one provider call from outside (core.py does it at start);
brains.py is not changed. Switch: SYRAX_PRIVATE_NAME=0, or no `owner.names` file, leaves everything as it was.

Limits. A name that is also a common word is replaced wherever it stands as a word ("prince of Wales" too): the answer
reads the same after the swap back, but the model saw the stand-in. A name inside an image or a screenshot is not
covered, nor is what other tools send on the owner's request (a web search for their own name, online speech
recognition and the online voice). The idea of keeping the name local comes from OpenUltron (Apache-2.0); this code
is SYRAX's own.

On this computer (audit 2026-12-24). `is_local` is the one test of whether a brain is on this computer, used here
and by privacy.py (the owner's private memory). It was "the provider's tier is local"; the local provider's address
comes from SYRAX_OLLAMA_URL, and an Ollama on another machine is not this computer, so the address must also be this
machine's own (`on_this_computer`), unless the owner says that machine is theirs with SYRAX_OLLAMA_TRUSTED=1."""

from __future__ import annotations

import json
import os
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

from syrax import paths

FILE = "owner.names"
MAX_NAMES = 8
MIN_LEN = 3  # shorter than this would be replaced inside ordinary text too often
_STAND_IN = re.compile(r"\[OWNER-(\d+)\]", re.I)
_cache: Tuple[float, List[str]] = (-1.0, [])


def enabled() -> bool:
    return os.getenv("SYRAX_PRIVATE_NAME", "1") != "0"


def on_this_computer(url: str) -> bool:
    """True when `url` names this machine (localhost, 127.x.x.x, ::1), or the owner vouches for the machine it
    names (SYRAX_OLLAMA_TRUSTED=1, read on every call)."""
    if os.getenv("SYRAX_OLLAMA_TRUSTED", "0") == "1":
        return True
    from urllib.parse import urlsplit

    try:
        host = (urlsplit(url if "//" in str(url) else f"//{url}").hostname or "").lower()
    except ValueError:
        return False
    return host in ("localhost", "::1") or host.startswith("127.") or host.endswith(".localhost")


def is_local(pid: str) -> bool:
    """True when the brain `pid` runs on this computer: a provider of the local tier at an address of this machine."""
    from syrax.brains import PROVIDERS

    p = PROVIDERS.get(pid)
    return p is not None and p.tier == "local" and on_this_computer(getattr(p, "base_url", "") or "")


def parse(text: str) -> List[str]:
    """The names in the file's text: one per line, `#` lines skipped, longest first (a full name before its parts)."""
    out: List[str] = []
    for line in (text or "").splitlines():
        name = " ".join(line.split())
        if len(name) >= MIN_LEN and not name.startswith("#") and name.lower() not in (n.lower() for n in out):
            out.append(name[:80])
    return out[:MAX_NAMES]


def names() -> List[str]:
    """The owner's names from the secrets folder, in the file's order ([] when there is no file or the switch is off).
    The order is the numbering of the stand-ins, so it must not change between a question and its answer."""
    global _cache
    if not enabled():
        return []
    try:
        f = paths.secret_file(FILE)
        stamp = f.stat().st_mtime
        if stamp != _cache[0]:
            _cache = (stamp, parse(f.read_text(encoding="utf-8")))
    except OSError:
        _cache = (-1.0, [])
    return list(_cache[1])


def _pattern(known: List[str]) -> Optional[re.Pattern]:
    if not known:
        return None
    by_length = sorted(known, key=len, reverse=True)
    return re.compile(r"(?<![\w@.-])(" + "|".join(re.escape(n).replace(r"\ ", r"\s+") for n in by_length) + r")(?![\w@-])", re.I)


def hide(text: str, known: List[str]) -> str:
    """`text` with every known name replaced by its stand-in."""
    rx = _pattern(known)
    if rx is None or not text:
        return text
    lowered = [" ".join(n.lower().split()) for n in known]

    def stand_in(m: re.Match) -> str:
        return f"[OWNER-{lowered.index(' '.join(m.group(1).lower().split())) + 1}]"

    return rx.sub(stand_in, text)


def show(text: str, known: List[str], as_json: bool = False) -> str:
    """`text` with the stand-ins put back; `as_json` for a JSON document's text (a tool call's arguments)."""
    if not known or not text or "[OWNER-" not in text.upper():
        return text

    def name(m: re.Match) -> str:
        i = int(m.group(1)) - 1
        if not 0 <= i < len(known):
            return m.group(0)
        return json.dumps(known[i], ensure_ascii=False)[1:-1] if as_json else known[i]

    return _STAND_IN.sub(name, text)


def hide_deep(value: Any, known: List[str]) -> Any:
    """A copy of a message structure with the names hidden in every text; images and other data are left alone."""
    if isinstance(value, str):
        return value if value.startswith("data:") else hide(value, known)
    if isinstance(value, list):
        return [hide_deep(v, known) for v in value]
    if isinstance(value, dict):
        return {k: (v if k in ("role", "type", "name", "id", "tool_call_id") else hide_deep(v, known)) for k, v in value.items()}
    return value


def show_message(msg: Any, known: List[str]) -> Any:
    """The brain's answer with the stand-ins put back, in its text and in the arguments of its tool calls."""
    try:
        if isinstance(getattr(msg, "content", None), str):
            msg.content = show(msg.content, known)
        for call in getattr(msg, "tool_calls", None) or []:
            fn = getattr(call, "function", None)
            if fn is not None and isinstance(getattr(fn, "arguments", None), str):
                fn.arguments = show(fn.arguments, known, as_json=True)
    except Exception:
        pass  # an answer of an unexpected shape is passed on as it came
    return msg


NOTE = ("`[OWNER-1]` (and `[OWNER-2]`, ...) stand for the owner's name, which is kept on their computer. "
        "Write the stand-in exactly as it is wherever you would write their name; it is replaced before they read it.")


def install(router: Any, known: Optional[Callable[[], List[str]]] = None, local: Optional[Callable[[str], bool]] = None) -> bool:
    """Wrap `router._call` so a brain that is not on this computer never receives the owner's names. Idempotent."""
    inner = getattr(router, "_call", None)
    if getattr(router, "_private_name", False) or inner is None:  # None: not a brain router (a test's stand-in)
        return False
    known = known or names
    local = local or is_local

    async def call(pid: str, messages: List[dict], *args: Any, **kwargs: Any):
        who = known()
        if not who or local(pid):
            return await inner(pid, messages, *args, **kwargs)
        hidden = hide_deep(messages, who)
        if hidden != messages:
            for i, m in enumerate(hidden):  # tell the model once what the stand-in is, where it reads its instructions
                if isinstance(m, dict) and m.get("role") == "system" and isinstance(m.get("content"), str):
                    hidden[i] = {**m, "content": m["content"] + "\n\n" + NOTE}
                    break
            else:
                hidden.insert(0, {"role": "system", "content": NOTE})
        return show_message(await inner(pid, hidden, *args, **kwargs), who)

    router._call = call
    router._private_name = True
    return True
