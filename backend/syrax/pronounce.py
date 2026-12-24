"""How SYRAX says a name: the owner's own list, read before every sentence is spoken (2026-12-24).

A voice reads "Kokoro", "nginx" or a person's name its own way. `backend/config/pronounce.txt` (or the file named by
SYRAX_PRONOUNCE_FILE) holds one pair per line, as written = as spoken:

    nginx = engine x
    Saimun = Sai-moon
    # a line that starts with # is a note

Whole words only, capital letters ignored, the longer entry first. The text on the screen is not changed: only what
the voice is given. No file, nothing changes.
"""

import os
import re
import threading
from pathlib import Path
from typing import Dict, List, Optional, Tuple

MAX_ENTRIES = 300
MAX_LEN = 80
_lock = threading.Lock()
Rules = Optional[Tuple["re.Pattern[str]", Dict[str, str]]]
_cache: Tuple[Optional[str], float, Rules] = (None, 0.0, None)


def path() -> Path:
    return Path(os.environ.get("SYRAX_PRONOUNCE_FILE") or Path(__file__).resolve().parents[1] / "config" / "pronounce.txt")


def parse(text: str) -> List[Tuple[str, str]]:
    """(written, spoken) pairs of a file's text; lines without " = " and over-long sides are left out."""
    pairs = []
    for line in str(text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        written, _, spoken = line.partition("=")
        written, spoken = written.strip(), spoken.strip()
        if written and spoken and len(written) <= MAX_LEN and len(spoken) <= MAX_LEN:
            pairs.append((written, spoken))
    return pairs[:MAX_ENTRIES]


def compiled(pairs: List[Tuple[str, str]]) -> Rules:
    """One pattern for all entries, the longer first, and what each is spoken as. One pass over the text: what was
    put in for one entry is never read again for another ("node.js = node J S" beside "node = nohd")."""
    if not pairs:
        return None
    spoken = {w.lower(): s for w, s in reversed(pairs)}  # the first line of a repeated entry wins
    words = sorted(spoken, key=lambda w: -len(w))
    # a "word" may hold dots and dashes (node.js, wi-fi): the borders are "not a letter or digit" on both sides
    return re.compile(r"(?<![\w])(?:" + "|".join(re.escape(w) for w in words) + r")(?![\w])", re.IGNORECASE), spoken


def rules() -> Rules:
    """The file's rules, read again only when the file changed; None without a file."""
    global _cache
    p = path()
    try:
        mtime = p.stat().st_mtime
    except OSError:
        return None
    with _lock:
        if _cache[0] == str(p) and _cache[1] == mtime:
            return _cache[2]
    try:
        made = compiled(parse(p.read_text(encoding="utf-8", errors="replace")))
    except OSError:
        return None
    with _lock:
        _cache = (str(p), mtime, made)
    return made


_UNSET = object()


def apply(text: str, using: object = _UNSET) -> str:
    made = rules() if using is _UNSET else using
    if not made:
        return text
    pattern, spoken = made
    return pattern.sub(lambda m: spoken.get(m.group(0).lower(), m.group(0)), text)
