"""SYRAX brain router.

A drop-in replacement for the engine's ``LLM`` that talks to many
OpenAI-compatible providers and fails over between them. Free providers come
first; one works with no key at all (Pollinations) and one runs fully local
(Ollama). Keys live in ``brains.json`` in the secrets folder (syrax.paths, 0600) and are
managed from the SYRAX UI.
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import os
import re
import secrets
import string
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx
from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AsyncOpenAI,
    AuthenticationError,
    BadRequestError,
    NotFoundError,
    PermissionDeniedError,
    RateLimitError,
)

from app.config import PROJECT_ROOT
from app.llm import LLM
from app.logger import logger
from app.schema import Message

# the key store lives outside the repository (syrax.paths, 2026-12-01): the release gate's tests cannot read it
from syrax.paths import brains_file as _brains_file  # noqa: E402

BRAINS_FILE = _brains_file()
_UNSET = object()


_ENC = None
KEYLESS_MAX_TOKENS = 1500  # anonymous Pollinations caps replies around here and 402s above it


# Audit 2026-12-15: fitting a request counted the whole conversation again after every dropped turn and every clipped
# message, once per candidate tool, up to six times per call: 7 of 9 stall dumps ended here and the event loop stood
# still for 61-177 s on a 46,000-token history. A text is tokenized once now (this cache), a list is the sum of its
# items, and fit_request keeps a running total.
_COUNTS: Dict[tuple, int] = {}
_COUNTS_MAX = 8192


def count_tokens(obj: Any) -> int:
    """Rough token count of a message list / tool list / string (o200k, the
    tokenizer of the current OpenAI-family models; close enough for budgets).
    A list is the sum of its items plus one token each for the separators."""
    if isinstance(obj, (list, tuple)):
        return 2 + sum(count_tokens(x) + 1 for x in obj)
    text = obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False, default=str)
    key = (len(text), hash(text))
    hit = _COUNTS.get(key)
    if hit is not None:
        return hit
    n = _count_text(text)
    if len(_COUNTS) >= _COUNTS_MAX:
        _COUNTS.clear()
    _COUNTS[key] = n
    return n


def _count_text(text: str) -> int:
    global _ENC
    if _ENC is None:
        try:
            import tiktoken
            _ENC = tiktoken.get_encoding("o200k_base")
        except Exception:
            _ENC = False
    if not _ENC:
        return len(text) // 4 + 1
    return len(_ENC.encode(text, disallowed_special=()))


# Token accounting (audit 2026-12-24). The provider's own usage numbers were added to two in-memory totals and never
# journaled, so no task, brain or day could be given its tokens. Each response's numbers are now kept exactly as the
# provider reported them (usage_of) and travel on the step's `brain.answered` event. A provider that reports none gets
# no silent estimate: `usage` says "estimated" (the prompt only, from this module's counter, and only when that counter
# already ran to fit the request, so nothing is counted for the sake of the record) or "none". _SPENT collects the
# responses of the step in flight; a caller outside a step (a review, the BRAIN panel's test) collects nothing.
_SPENT: contextvars.ContextVar = contextvars.ContextVar("syrax_brain_spent", default=None)


def _whole(n: Any) -> Optional[int]:
    return int(n) if isinstance(n, (int, float)) and not isinstance(n, bool) and n >= 0 else None


def usage_of(resp: Any) -> Optional[Dict[str, int]]:
    """The token numbers of one chat completion as its provider reported them: prompt_tokens and completion_tokens,
    and cached_tokens / reasoning_tokens where the response carries them (prompt_tokens_details,
    completion_tokens_details). None when the response reports no usage, or only zeros (a prompt is never empty)."""
    u = getattr(resp, "usage", None)
    if u is None:
        return None
    prompt, completion = _whole(getattr(u, "prompt_tokens", None)), _whole(getattr(u, "completion_tokens", None))
    if prompt is None or completion is None or (prompt == 0 and completion == 0):
        return None
    out = {"prompt_tokens": prompt, "completion_tokens": completion}
    cached = _whole(getattr(getattr(u, "prompt_tokens_details", None), "cached_tokens", None))
    reasoning = _whole(getattr(getattr(u, "completion_tokens_details", None), "reasoning_tokens", None))
    if cached is not None:
        out["cached_tokens"] = cached
    if reasoning is not None:
        out["reasoning_tokens"] = reasoning
    return out


def accounting(spent: Optional[List[dict]]) -> Dict[str, Any]:
    """The token fields of a `brain.answered` event from the responses of its step, the answering one last. The
    responses before it were thrown away (an empty reply, a loop, another model of the pool): their provider-reported
    tokens were spent all the same, and are given apart as `discarded_*`."""
    if not spent:
        return {"usage": "none", "prompt_tokens": None, "completion_tokens": None}
    out = dict(spent[-1])
    out.update(discarded(spent[:-1]))
    return out


def discarded(spent: Optional[List[dict]]) -> Dict[str, int]:
    """What the responses that did not become the answer cost, where their provider said: {} when there were none."""
    if not spent:
        return {}
    told = [u for u in spent if u.get("usage") == "provider"]
    return {"discarded_responses": len(spent), "discarded_prompt_tokens": sum(u["prompt_tokens"] for u in told),
            "discarded_completion_tokens": sum(u["completion_tokens"] for u in told)}


MIN_COMPLETION = 1024
SYSTEM_JOIN = "\n\n=====\n\n"  # between merged system messages; fit_request splits on it
CLIP_TO = 1200  # characters kept of a clipped message (head + tail)


def _clip_text(text: str, keep: int = CLIP_TO) -> str:
    if len(text) <= keep:
        return text
    head, tail = keep * 2 // 3, keep // 3
    return f"{text[:head]}\n…[{len(text) - head - tail} characters cut to fit this brain]…\n{text[-tail:]}"


# The agent's per-step prompts (the engine adds one as a user message on every
# step). The agent registers them; they are never turn starts in fit_request.
STEP_PROMPTS: set = set()


def fit_request(messages: List[dict], tools: Optional[List[dict]], budget: int, max_tokens: int) -> tuple:
    """Make ``messages`` + ``tools`` + completion fit ``budget`` tokens.
    Returns (messages, max_tokens). System messages always stay. Turns start at
    user messages that are real requests; the agent's registered per-step
    prompts (STEP_PROMPTS) are not turn starts, so a task's own request is
    never cut away from its steps. The same request asked twice is still two
    turns. In order, until it fits: drop the oldest turns; shrink
    the completion to MIN_COMPLETION; clip long contents oldest first (head and
    tail kept, the newest message last, the task's own request after all of
    them and never below CLIP_TO // 3). Raises BrainError when even that does
    not fit."""
    completion = max(256, min(max_tokens, budget // 4))
    system = [m for m in messages if m.get("role") == "system"]
    rest = [m for m in messages if m.get("role") != "system"]
    base = count_tokens(tools or []) + count_tokens(system) + 64
    repeated = STEP_PROMPTS

    def starts_turn(m: dict) -> bool:
        return m.get("role") == "user" and m.get("content") not in repeated

    counts = [count_tokens(m) + 1 for m in rest]  # one per message, kept in step with `rest`
    total = [2 + sum(counts)]

    def over() -> bool:
        return base + completion + total[0] > budget

    while rest and over():
        cut = 1
        while cut < len(rest) and not starts_turn(rest[cut]):
            cut += 1
        if cut >= len(rest):  # only the latest turn is left
            break
        total[0] -= sum(counts[:cut])
        rest, counts = rest[cut:], counts[cut:]
    if over():
        completion = min(completion, MIN_COMPLETION)
    if over():
        rest = [dict(m) for m in rest]
        where = {id(m): i for i, m in enumerate(rest)}
        # The task's own request is clipped last: live 2026-11-25 it was the oldest
        # message, clipped first, and Groq answered a goal it could no longer read.
        goal = next((m for m in reversed(rest) if starts_turn(m)), None)
        others = [m for m in rest if m is not goal]  # oldest first, the newest last
        for group, levels in ((others, (CLIP_TO, CLIP_TO // 3, CLIP_TO // 8)),
                              ([goal] if goal else [], (CLIP_TO * 2, CLIP_TO, CLIP_TO // 3))):
            for keep in levels:  # gentle first, harder only if needed
                for m in group:
                    if isinstance(m.get("content"), str) and len(m["content"]) > keep + 80:
                        m["content"] = _clip_text(m["content"], keep)
                        i, new = where[id(m)], count_tokens(m) + 1
                        total[0] += new - counts[i]
                        counts[i] = new
                        if not over():
                            break
                if not over():
                    break
            if not over():
                break
    if over() and system:
        # Extra system parts (MCP server manuals, resume notes) come after the
        # persona and are reference material: clip them too, the persona never.
        # They arrive either as separate messages or merged by _normalize_messages.
        parts = [m.get("content") or "" for m in system]
        parts = parts[0].split(SYSTEM_JOIN) + parts[1:] if len(parts) == 1 else parts
        if len(parts) > 1:
            for keep in (CLIP_TO * 2, CLIP_TO // 2, CLIP_TO // 8):
                parts = [parts[0]] + [_clip_text(x, keep) if len(x) > keep + 80 else x for x in parts[1:]]
                system = [{"role": "system", "content": SYSTEM_JOIN.join(parts)}]
                base = count_tokens(tools or []) + count_tokens(system) + 64
                if not over():
                    break
    if over():
        raise BrainError(
            f"request too large for this brain even after trimming: system prompt + tools + latest turn ≈ "
            f"{base + completion + total[0]} tokens, limit {budget}"
        )
    return system + rest, completion


_FIRST_SENTENCE = re.compile(r"^(.{20,200}?[.!?])(?:\s|$)", re.S)


def _first_sentence(text: str, limit: int = 200) -> str:
    text = " ".join(str(text or "").split())
    m = _FIRST_SENTENCE.match(text)
    return (m.group(1) if m else text)[:limit]


# Live 2026-10-31: 43 tools, and even their compact manual left a request at ~8,619 tokens, over Groq's 8,000.
# For a brain the compact manual does not fit, the tools are chosen (select_tools): these always, then the tools whose
# name or description shares words with the request, best first, while the request fits.
# the brain on this machine, the last resort when every other brain fails (ask_tool); after a boot Ollama can start
# a minute or two after SYRAX, so SYRAX waits for it this long before saying no brain answered
LOCAL_BRAIN = "ollama"
LOCAL_WAIT_S = float(os.getenv("SYRAX_LOCAL_WAIT_S", "120"))
LOCAL_POLL_S = 3.0
# Live 2026-11-25: Groq answered "rate limited" for a few seconds, the task fell to anonymous Pollinations at once, and
# its made-up answer was marked SUCCESS. When every stronger brain is only briefly out (rate limit, quota, 5xx, time-out:
# Health.transient) and one is back within this many seconds in all, a request waits for it instead of dropping to a
# last resort (anonymous Pollinations, the local brain). A longer rest (a daily quota spent for hours) falls through as before.
BRAIN_PAUSE_S = float(os.getenv("SYRAX_BRAIN_PAUSE_S", "180"))
STEP_DEADLINE_S = float(os.getenv("SYRAX_STEP_DEADLINE_S", "600"))  # one step, every brain and every wait included
# A pooled provider (one quota per model) that keeps answering "rate limited" after trying its other models rests
# longer each time: audit 2026-12-15, Gemini's spent pool was asked again every 15 s, 400 failovers in four hours.
POOL_BACKOFF_S = (15.0, 60.0, 300.0, 900.0)
# Audit 2026-12-24: the rounds of one step were bounded only by the clock (STEP_DEADLINE_S) and the pause budget. A
# brain that came back every fraction of a second and failed again could be waited for hundreds of times inside
# BRAIN_PAUSE_S. One step now makes at most ATTEMPTS_MAX attempts over the brain list and waits for a stronger brain
# at most PAUSE_ROUNDS_MAX times: ATTEMPTS_MAX + PAUSE_ROUNDS_MAX rounds in all, whatever the cooldowns are. In a
# round a brain is called once, plus at most one retry of its own (an empty reply, a 5xx), POOL_TRIES other models of
# its pool, or its smaller local models; one call sends at most two requests.
ATTEMPTS_MAX = 4
PAUSE_ROUNDS_MAX = int(os.getenv("SYRAX_BRAIN_PAUSE_ROUNDS", "8"))
# One call, whole (audit 2026-12-24). The client's time-out (Provider.timeout) is per phase: connecting, and the
# longest silence between two bytes. A server that trickles bytes can hold a call past it, and callers outside a step
# (review.review, the BRAIN panel's test) have no step deadline around them. A call sends at most two requests, so it
# is given up after twice its provider's time-out and this margin, wherever it was made from.
CALL_MARGIN_S = 60.0

# The circuit breaker (audit 2026-12-24). A cooldown rests a brain after ONE failure and forgets it at the next
# answer: a brain that fails again every time it comes back was asked again at the same pace all day. The circuit
# counts over calls. closed: calls go through. It opens after CIRCUIT_FAILS failures in a row, or when at least
# CIRCUIT_SHARE of the last CIRCUIT_WINDOW calls failed (and at least CIRCUIT_MIN_CALLS were made); the open time is
# the cooldown the failure earned anyway (15 s for a rate limit, an hour for a 401/402/403: never shorter). When it
# ends the circuit is half-open: one trial call goes through. An answer closes it; a failure opens it again for
# longer, the cooldown doubled per reopening and capped at CIRCUIT_MAX_OPEN_S (a cooldown that is longer already, a
# daily quota, stays as long as it is). A failure that is the request's own fault (too large, a bad request) is not
# counted. Every change of state is journaled (`brain.circuit`). SYRAX_CIRCUIT=0 leaves only the cooldowns.
CIRCUIT_FAILS = int(os.getenv("SYRAX_CIRCUIT_FAILS", "3"))
CIRCUIT_WINDOW = 10
CIRCUIT_MIN_CALLS = 6
CIRCUIT_SHARE = 0.5
CIRCUIT_MAX_OPEN_S = 3600.0
CIRCUIT_NOT_COUNTED = ("too_large", "bad_request")
# Health that survives a restart (audit 2026-12-24): cooldowns lived in memory, so after a restart a brain that
# answers 402 every time was tried first again. The cooldowns in force, the pool models resting and the circuits not
# closed are kept in this file beside brains.json (the secrets folder, 0600) and read back at start; an entry whose
# time has passed, or whose model the owner has changed since, is dropped. SYRAX_BRAIN_HEALTH=0 keeps it in memory.
HEALTH_FILE_NAME = "brain_health.json"
FAILURE_CLASSES = ("rate_limit", "auth_payment", "server", "timeout", "unreachable", "not_found", "bad_output", "too_large",
                   "bad_request", "other")


def health_file() -> Path:
    return BRAINS_FILE.with_name(HEALTH_FILE_NAME)


def failure_class(e: Optional[BaseException] = None, reason: str = "") -> str:
    """Why one brain call failed, as one of FAILURE_CLASSES: from the exception, or, for a failover journaled before
    the class was (only its `reason` text is left), from the words _reason and this module write."""
    if isinstance(e, (AuthenticationError, PermissionDeniedError)) or (isinstance(e, APIStatusError) and e.status_code == 402):
        return "auth_payment"
    if isinstance(e, RateLimitError):
        return "rate_limit"
    if isinstance(e, NotFoundError):
        return "not_found"
    if isinstance(e, APITimeoutError):
        return "timeout"
    if isinstance(e, APIConnectionError):
        return "unreachable"
    if isinstance(e, APIStatusError):
        if e.status_code == 413:
            return "too_large"
        if e.status_code >= 500:
            return "server"
        if isinstance(e, BadRequestError):
            return "bad_output" if _malformed_generation(e) else "bad_request"
        return "other"
    text = (reason or str(e or "")).lower()
    for cls, words in (
        ("auth_payment", ("invalid api key", "key not allowed", "payment required", "http 401", "http 402", "http 403")),
        ("rate_limit", ("rate limited", "http 429")),
        ("not_found", ("model not found", "http 404")),
        ("timeout", ("timed out",)),
        ("unreachable", ("unreachable",)),
        ("too_large", ("request too large", "http 413")),
        ("bad_output", ("empty response", "repeats itself", "parsing failed", "failed_generation", "tool_use_failed")),
    ):
        if any(w in text for w in words):
            return cls
    if re.search(r"http 5\d\d", text):
        return "server"
    if re.search(r"http 4\d\d", text):
        return "bad_request"
    return "other"

ESSENTIAL_TOOLS = frozenset({"terminate", "ask_human", "python_execute", "desktop", "recall", "remember", "research",
                             "know", "undo", "present"})
_WORD = re.compile(r"[^\W\d_]{3,}", re.UNICODE)


def _words(text: str) -> set:
    """Content words (memory.content_words: no stop words, so "the" never makes a tool relevant)."""
    from syrax.memory import content_words

    return set(content_words(" ".join(_WORD.findall(text or ""))))


def _request_text(messages: List[dict]) -> str:
    """The newest human turn (not a console step prompt), and the one before it, for context."""
    turns = [str(m.get("content") or "") for m in messages if m.get("role") == "user" and m.get("content") not in STEP_PROMPTS]
    return " ".join(turns[-2:])


def select_tools(tools: List[dict], messages: List[dict], budget: int, max_tokens: int) -> List[dict]:
    """The tools that fit `budget` with these messages: all of them if they fit, else the essential ones and then the
    ones sharing the most words with the request, kept in their original order."""
    try:
        fit_request(messages, tools, budget, max_tokens)
        return tools
    except BrainError:
        pass
    want = _words(_request_text(messages))

    def name(t: dict) -> str:
        return str((t.get("function") or {}).get("name") or "")

    def score(t: dict) -> int:
        f = t.get("function") or {}
        return len(want & (_words(name(t).replace("_", " ")) | _words(str(f.get("description") or ""))))

    keep = {name(t) for t in tools if name(t) in ESSENTIAL_TOOLS}
    rest = sorted((t for t in tools if name(t) not in keep), key=lambda t: -score(t))
    for t in rest:
        if score(t) == 0:
            break
        trial = keep | {name(t)}
        try:
            fit_request(messages, [x for x in tools if name(x) in trial], budget, max_tokens)
            keep = trial
        except BrainError:
            continue
    return [t for t in tools if name(t) in keep]


def tools_in_use(tools: List[dict], messages: List[dict]) -> List[dict]:
    """`terminate` and the tools the conversation's recent assistant turns called: the smallest set that lets a tight
    brain carry on the work in hand (or finish it)."""
    used = {"terminate"}
    for m in messages[-12:]:
        for c in m.get("tool_calls") or []:
            name = ((c.get("function") if isinstance(c, dict) else None) or {}).get("name")
            if name:
                used.add(str(name))
    return [t for t in tools if str((t.get("function") or {}).get("name") or "") in used]


# A system prompt and its short version (agent.py registers both per task). A brain that cannot fit the full prompt
# even with the tools chosen per request gets the short one (live 2026-10-31: Ollama, 4,096 tokens).
SHORT_SYSTEMS: Dict[str, str] = {}
SHORT_KEEP = 16


def register_short_system(full: str, short: str) -> None:
    if full and short and len(short) < len(full):
        SHORT_SYSTEMS.pop(full, None)
        SHORT_SYSTEMS[full] = short
        while len(SHORT_SYSTEMS) > SHORT_KEEP:
            SHORT_SYSTEMS.pop(next(iter(SHORT_SYSTEMS)))


def shorten_system(messages: List[dict]) -> Optional[List[dict]]:
    """The messages with each registered system prompt replaced by its short version, or None when none is there."""
    out, changed = [], False
    for m in messages:
        c = m.get("content")
        if m.get("role") == "system" and isinstance(c, str):
            for full, short in SHORT_SYSTEMS.items():
                if full in c:
                    c, changed = c.replace(full, short), True
            m = {**m, "content": c}
        out.append(m)
    return out if changed else None


def compact_tools(tools: List[dict]) -> List[dict]:
    """The tool list for a brain whose request budget the full manual does not fit (live 2026-10-29: Groq's 8k free
    tier refused every SYRAX request, ~5.2k of it tool descriptions, so a Gemini outage left only Pollinations). Each
    tool keeps its name, its description's first sentence and its parameter schema without prose: names, types, enums,
    required and nesting stay, so a call made from it is the same call."""
    import copy

    def strip(node: Any) -> Any:
        """A schema without its prose. Under "properties" the keys are parameter NAMES (skill_create has one called
        description): every name stays, only each parameter's own schema is stripped."""
        if isinstance(node, dict):
            out = {}
            for k, v in node.items():
                if k == "properties" and isinstance(v, dict):
                    out[k] = {name: strip(sub) for name, sub in v.items()}
                elif k in ("description", "examples", "title") and not isinstance(v, (dict, list)):
                    continue
                else:
                    out[k] = strip(v)
            return out
        if isinstance(node, list):
            return [strip(x) for x in node]
        return node

    out = []
    for t in tools or []:
        t = copy.deepcopy(t)
        fn = t.get("function") if isinstance(t.get("function"), dict) else None
        if fn is not None:
            fn["description"] = _first_sentence(fn.get("description", ""))
            if isinstance(fn.get("parameters"), dict):
                fn["parameters"] = strip(fn["parameters"])
        out.append(t)
    return out


def _malformed_generation(e: Exception) -> bool:
    text = str(e).lower()
    return "parsing failed" in text or "failed_generation" in text or "tool_use_failed" in text


def _limit_from_413(e: Exception) -> Optional[int]:
    m = re.search(r"[Ll]imit[^0-9]{0,4}(\d{3,7})", str(e))
    return int(m.group(1)) if m else None


@dataclass(frozen=True)
class Provider:
    id: str
    label: str
    base_url: str
    tier: str  # "no-key" | "local" | "free" | "paid"
    default_model: str
    key_required: bool = True
    vision: bool = False
    signup_url: str = ""
    note: str = ""
    timeout: float = 120.0
    # Only offer models whose id matches (e.g. OpenRouter ":free" models)
    model_filter: Optional[str] = None
    models_url: Optional[str] = None  # when the provider has no OpenAI /models
    static_models: tuple = ()
    # optional-key providers: endpoint + default model once a key is saved
    keyed_base_url: Optional[str] = None
    keyed_default_model: Optional[str] = None
    # local providers: smaller models to try when RAM is short
    fallback_models: tuple = ()
    # extra request params for the key-less endpoint (e.g. reasoning budget)
    free_params: tuple = ()
    # hard cap on prompt + completion tokens per request (free-tier TPM limits,
    # local context windows); None = the model's own context is the limit
    max_request_tokens: Optional[int] = None
    # free model pool: each model has its own free quota, so when the chosen one
    # is rate limited the provider's other chat models are tried before failing over
    pool: bool = False


# Feature catalog (free_model_pool), 2026-10-12. Models that cannot chat with tools are never pooled.
POOL_DENY = re.compile(r"image|tts|audio|live|embed|veo|imagen|aqa|banana|robotics|computer-use|learnlm|gemma|guard|native|transcri"
                       r"|antigravity|deep-research|lyria", re.I)


def kinship(model: str, chosen: str) -> int:
    """How many name parts a model shares with the chosen one: the pool tries the
    closest family first (gemini-3.5-flash-lite -> gemini-3.1-flash-lite before
    gemini-2.5-pro). Live 2026-10-13: the pool went alphabetically, spent its three
    tries on antigravity-preview-* models that are not chat models, and Gemini
    failed over to upstage, whose tool discipline then failed `restraint`."""
    parts = lambda s: {p for p in re.split(r"[-:/_]", s.lower()) if p}
    return len(parts(model) & parts(chosen))
POOL_TRIES = 3
POOL_CACHE_S = 6 * 3600.0
POOL_MODEL_COOLDOWN_S = 300.0
EMPTY_MODEL_COOLDOWN_S = 1800.0  # a model that answers nothing twice in a row rests longer than a rate-limited one


PROVIDERS: Dict[str, Provider] = {
    p.id: p
    for p in [
        Provider(
            id="gemini",
            label="Google Gemini",
            base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
            tier="free",
            # Free keys get a small request quota per model (measured 2026-09-30:
            # gemini-2.5-flash and 2.5-flash-lite both "limit: 20"), so the newest
            # lite model is the default; pick another model in BRAIN when one runs out.
            default_model="gemini-3.5-flash-lite",
            vision=True,
            pool=True,
            signup_url="https://aistudio.google.com/apikey",
            note="Free tier. Strong tool use. Each model has its own small free quota (20 requests on 2.5 models); switch model in BRAIN when one is exhausted.",
        ),
        Provider(
            id="upstage",
            label="Upstage Solar",
            base_url="https://api.upstage.ai/v1",
            tier="free",
            default_model="solar-pro3",  # tool calls verified 2026-09-30 (solar-pro2 too)
            signup_url="https://console.upstage.ai/api-keys",
            note="Free trial credits. OpenAI-compatible, tool calling works on solar-pro models.",
        ),
        Provider(
            id="groq",
            label="Groq",
            base_url="https://api.groq.com/openai/v1",
            tier="free",
            default_model="openai/gpt-oss-120b",  # llama-3.3-70b was retired by Groq (2026-09)
            signup_url="https://console.groq.com/keys",
            note="Free tier. Extremely fast, but 8k tokens per request: history is trimmed to fit.",
            max_request_tokens=8000,  # free-tier TPM; Groq counts prompt + max_tokens (HTTP 413 otherwise)
        ),
        Provider(
            id="cerebras",
            label="Cerebras",
            base_url="https://api.cerebras.ai/v1",
            tier="free",
            default_model="gpt-oss-120b",
            signup_url="https://cloud.cerebras.ai",
            note="Free tier. Very fast.",
        ),
        Provider(
            id="openrouter",
            label="OpenRouter (free models)",
            base_url="https://openrouter.ai/api/v1",
            tier="free",
            default_model="",
            signup_url="https://openrouter.ai/settings/keys",
            note="Free key. Only ':free' models are listed, so it never bills.",
            model_filter=r":free$",
            pool=True,
        ),
        Provider(
            id="mistral",
            label="Mistral",
            base_url="https://api.mistral.ai/v1",
            tier="free",
            default_model="mistral-small-latest",
            signup_url="https://console.mistral.ai/api-keys",
            note="Free 'Experiment' plan.",
        ),
        Provider(
            id="github",
            label="GitHub Models",
            base_url="https://models.github.ai/inference",
            tier="free",
            default_model="openai/gpt-4.1-mini",
            vision=True,
            signup_url="https://github.com/settings/tokens",
            note="Free with a GitHub token (models:read scope).",
            models_url="https://models.github.ai/catalog/models",
        ),
        Provider(
            id="anthropic",
            label="Anthropic Claude",
            base_url="https://api.anthropic.com/v1/",
            tier="paid",
            default_model="claude-sonnet-5",
            vision=True,
            signup_url="https://console.anthropic.com/settings/keys",
            note="Paid. Top quality.",
        ),
        Provider(
            id="openai",
            label="OpenAI",
            base_url="https://api.openai.com/v1",
            tier="paid",
            default_model="gpt-5-mini",
            vision=True,
            signup_url="https://platform.openai.com/api-keys",
            note="Paid.",
        ),
        Provider(
            id="pollinations",
            label="Pollinations",
            base_url="https://text.pollinations.ai/openai",
            tier="no-key",
            default_model="openai-fast",
            key_required=False,
            note="No key: plain replies only (HTTP 402 on tool calls since 2026-09), so SYRAX can talk but not act. A free token from enter.pollinations.ai unlocks tools and stronger models.",
            signup_url="https://enter.pollinations.ai",
            timeout=90.0,
            static_models=("openai-fast", "openai"),
            keyed_base_url="https://gen.pollinations.ai/v1",
            keyed_default_model="openai",
            # the anonymous tier rejects every extra parameter (reasoning_effort, tools) with 402
        ),
        Provider(
            id="ollama",
            label="Ollama (local)",
            base_url=os.getenv("SYRAX_OLLAMA_URL", "http://127.0.0.1:11434/v1"),
            tier="local",
            default_model="qwen2.5:7b",
            key_required=False,
            signup_url="https://ollama.com/download",
            note="Runs on this machine. Offline, private, slow on CPU. Steps down to a smaller installed model when RAM is short.",
            timeout=600.0,
            fallback_models=("qwen2.5:3b", "qwen2.5:1.5b", "llama3.2:3b", "llama3.2:1b"),
            # Measured 2026-10-28 (Ollama 0.40.12, CPU, qwen2.5-coder:7b with a 32k model context): the OpenAI-style
            # /v1 endpoint ignores options.num_ctx and silently cuts a longer prompt to the server's context
            # (4096 by default on a machine without VRAM): a 12k prompt arrived as 2,050 tokens and the answer was
            # made up. 8192 here let 4-8k prompts through to be cut the same way. The budget is the server's real
            # context: OLLAMA_CONTEXT_LENGTH on the Ollama service, told to SYRAX as SYRAX_OLLAMA_NUM_CTX.
            max_request_tokens=int(os.getenv("SYRAX_OLLAMA_NUM_CTX", "4096")),
        ),
    ]
}

DEFAULT_ORDER = [
    "gemini", "upstage", "groq", "cerebras", "openrouter", "mistral", "github",
    "anthropic", "openai", "pollinations", "ollama",
]

_ID_ALPHABET = string.ascii_letters + string.digits


_TEXT_CALL = re.compile(r"<tool_call>(.*?)(?:</tool_call>|\Z)", re.S)
_TEXT_FUNC = re.compile(r"<function=([\w.-]+)>(.*?)(?:</function>|\Z)", re.S)
_TEXT_PARAM = re.compile(r"<parameter=([\w.-]+)>(.*?)</parameter>", re.S)
_FENCE = re.compile(r"\A```(?:json)?\s*(.*?)\s*```\Z", re.S)


def _json_call(obj) -> tuple:
    """(name, arguments) of {"name": ..., "arguments": {...}}, or (None, None)."""
    if not isinstance(obj, dict):
        return None, None
    args = obj.get("arguments") or obj.get("parameters") or {}
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            return None, None
    return obj.get("name"), args


# Live 2026-10-27 (the owner's Linux PC, Upstage Solar Pro): a reply recited "I am the one who will never say I am
# Meta AI, Claude, or GPT." dozens of times, and the loop took it as the answer. A reply whose words mostly repeat
# one run of REPEAT_SPAN words, at least REPEAT_TIMES times, is a model stuck in a loop: that brain fails over.
REPEAT_SPAN = 8
REPEAT_TIMES = 5
REPEAT_SHARE = 0.6
REPEAT_MIN_WORDS = 80


def repetitive(text: str) -> bool:
    """Whether most of the text is the same run of words over and over."""
    words = re.findall(r"\w+", (text or "").lower())
    if len(words) < REPEAT_MIN_WORDS:
        return False
    grams = [tuple(words[i:i + REPEAT_SPAN]) for i in range(len(words) - REPEAT_SPAN + 1)]
    counts: Dict[tuple, int] = {}
    for g in grams:
        counts[g] = counts.get(g, 0) + 1
    looped = sum(1 for g in grams if counts[g] >= REPEAT_TIMES)
    return looped >= REPEAT_SHARE * len(grams)


def text_tool_calls(content: str, tools: Optional[List[dict]]) -> tuple:
    """Tool calls a model wrote as text, in the two shapes seen from open models:
    <tool_call>{"name": ..., "arguments": {...}}</tool_call> and
    <tool_call><function=NAME><parameter=KEY>VALUE</parameter>...</function></tool_call>.
    A third shape, live 2026-10-28 from Ollama qwen2.5-coder:7b on the OpenAI endpoint: the whole reply is the bare
    JSON {"name": ..., "arguments": {...}} (or a list of them, or one in a ```json fence); it counts only when the
    reply is nothing else, so an answer that shows JSON in a sentence stays an answer.
    Only functions that were offered count. Returns (calls, the text before the first call)."""
    from openai.types.chat.chat_completion_message_tool_call import ChatCompletionMessageToolCall, Function

    offered = {(t.get("function") or {}).get("name") for t in tools or []}

    def call(name, args):
        return ChatCompletionMessageToolCall(id=_new_call_id(), type="function", function=Function(name=name, arguments=json.dumps(args)))

    first = content.find("<tool_call>")
    if first < 0:
        body = content.strip()
        fenced = _FENCE.match(body)
        body = fenced.group(1) if fenced else body
        if body[:1] not in "{[":
            return [], content
        try:
            obj = json.loads(body)
        except ValueError:
            return [], content
        pairs = [_json_call(o) for o in (obj if isinstance(obj, list) else [obj])]
        if not pairs or any(name not in offered or not isinstance(args, dict) for name, args in pairs):
            return [], content
        return [call(name, args) for name, args in pairs], ""
    calls = []
    for body in _TEXT_CALL.findall(content):
        body = body.strip()
        name, args = None, None
        if body.startswith("{"):
            try:
                name, args = _json_call(json.loads(body))
            except ValueError:
                continue
        else:
            f = _TEXT_FUNC.search(body)
            if not f:
                continue
            name, args = f.group(1), {}
            for key, raw in _TEXT_PARAM.findall(f.group(2)):
                val = raw.strip("\n").strip() if raw.strip().startswith(("[", "{")) or raw.strip().isdigit() else raw.strip("\n")
                try:
                    args[key] = json.loads(val) if val[:1] in "[{" or val.isdigit() else val
                except ValueError:
                    args[key] = val
        if name in offered and isinstance(args, dict):
            calls.append(call(name, args))
    return calls, content[:first].strip()


def _new_call_id() -> str:
    # 9 alphanumerics: the strictest format any provider enforces (Mistral).
    return "".join(secrets.choice(_ID_ALPHABET) for _ in range(9))


class BrainError(Exception):
    pass


@dataclass
class Health:
    until: float = 0.0
    reason: str = ""
    last_ok: float = 0.0
    last_model: str = ""
    # the cool-down is a rate limit, quota, 5xx or time-out (_penalize): the brain comes back by itself, so a request
    # may wait for it (BRAIN_PAUSE_S); an auth, not-found or bad-request failure never earns a wait
    transient: bool = False
    failure: str = ""  # failure_class of what earned the cooldown (kept with it across a restart)


@dataclass
class Circuit:
    """One provider's circuit (the comment at CIRCUIT_FAILS)."""

    state: str = "closed"  # closed | open | half_open
    recent: List[bool] = field(default_factory=list)  # the last CIRCUIT_WINDOW counted calls, newest last; True: answered
    streak: int = 0  # failures in a row
    reopens: int = 0  # trial calls that failed since it last closed
    until: float = 0.0  # open until then
    trial: float = 0.0  # when the half-open trial call started; 0: none in flight


@dataclass
class BrainStore:
    """Persisted provider settings. Keys never leave this process unmasked."""

    order: List[str] = field(default_factory=lambda: list(DEFAULT_ORDER))
    settings: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    # Phase 2 of the self-improvement plan: the brain the owner wants on SYRAX's own code changes
    # (a release objective), tried before any measured routing; None keeps the benchmark's choice.
    self_change_brain: Optional[str] = None

    @classmethod
    def load(cls) -> "BrainStore":
        store = cls()
        try:
            data = json.loads(BRAINS_FILE.read_text(encoding="utf-8"))
            store.settings = {
                k: v for k, v in (data.get("providers") or {}).items() if k in PROVIDERS
            }
            saved = [p for p in data.get("order") or [] if p in PROVIDERS]
            store.order = saved + [p for p in DEFAULT_ORDER if p not in saved]
            sc = data.get("self_change_brain")
            store.self_change_brain = sc if sc in PROVIDERS else None
            store._register_keys()
        except FileNotFoundError:
            pass
        except Exception as e:  # corrupt file: keep defaults, do not crash boot
            logger.error(f"brains.json unreadable, using defaults: {e}")
        return store

    def _register_keys(self) -> None:
        """Audit 2026-12-15: every stored key is masked by its value in the journal and the logs (redact.register),
        whatever its shape; the shape patterns missed several providers' keys."""
        from syrax import redact

        redact.register(*(str(v.get("api_key") or "") for v in self.settings.values() if isinstance(v, dict)))

    def save(self) -> None:
        self._register_keys()
        BRAINS_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = BRAINS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps({"order": self.order, "providers": self.settings, "self_change_brain": self.self_change_brain}, indent=2))
        os.chmod(tmp, 0o600)
        tmp.replace(BRAINS_FILE)

    def get(self, pid: str) -> Dict[str, Any]:
        return self.settings.setdefault(pid, {})

    def key(self, pid: str) -> str:
        return str(self.get(pid).get("api_key") or "")

    def model(self, pid: str) -> str:
        p = PROVIDERS[pid]
        if self.get(pid).get("model"):
            return str(self.get(pid)["model"])
        if self.key(pid) and p.keyed_default_model:
            return p.keyed_default_model
        return p.default_model

    def price(self, pid: str) -> Optional[Dict[str, Any]]:
        """What the owner wrote down as this brain's price, or None: {"input_per_mtok", "output_per_mtok", "currency"}
        under `price` in the provider's settings. Audit 2026-12-24: SYRAX keeps no price list of its own (one written
        from memory would be wrong the day a provider changes it); a cost is computed only from a price the owner put
        here and the tokens the provider reported, and is "not known" otherwise."""
        return clean_price(self.get(pid).get("price"))

    def enabled(self, pid: str) -> bool:
        p = PROVIDERS[pid]
        s = self.get(pid)
        if "enabled" in s:
            return bool(s["enabled"]) and (bool(self.key(pid)) or not p.key_required)
        return bool(self.key(pid)) or not p.key_required


def clean_price(raw: Any) -> Optional[Dict[str, Any]]:
    """A price the owner configured, with both numbers present and not negative, or None."""
    if not isinstance(raw, dict):
        return None
    try:
        price_in, price_out = float(raw["input_per_mtok"]), float(raw["output_per_mtok"])
    except (KeyError, TypeError, ValueError):
        return None
    if price_in < 0 or price_out < 0:
        return None
    return {"input_per_mtok": price_in, "output_per_mtok": price_out, "currency": str(raw.get("currency") or "USD")[:8]}


def _mask(key: str) -> str:
    return f"••••{key[-4:]}" if len(key) >= 8 else ("••••" if key else "")


_TOOL_NAME_JUNK = re.compile(r"<\|.*$", re.S)


def _clean_tool_name(name: Optional[str]) -> str:
    """Drop chat-template leakage such as 'browser_exec<|channel|>commentary'."""
    name = _TOOL_NAME_JUNK.sub("", name or "").strip()
    return re.sub(r"[^A-Za-z0-9_.-]", "", name)[:64] or "unknown_tool"


def _clean_arguments(name: str, raw: Optional[str], tools: Optional[List[dict]] = None) -> str:
    """Guarantee a JSON-object argument string.

    Weak models sometimes send the raw payload (e.g. bare code). If the tool has
    exactly one required string parameter, wrap the payload into it.
    """
    raw = raw or ""
    try:
        parsed = json.loads(raw) if raw.strip() else {}
        if isinstance(parsed, dict):
            return json.dumps(parsed)
    except (json.JSONDecodeError, TypeError):
        pass
    for tool in tools or []:
        fn = tool.get("function", {}) if isinstance(tool, dict) else {}
        if fn.get("name") != name:
            continue
        params = fn.get("parameters") or {}
        required = params.get("required") or []
        props = params.get("properties") or {}
        if len(required) == 1 and (props.get(required[0]) or {}).get("type") == "string":
            return json.dumps({required[0]: raw})
    return json.dumps({"input": raw})


def _normalize_messages(messages: List[dict]) -> List[dict]:
    """Make one history acceptable to every provider.

    - all system messages merged into a single leading one
    - assistant messages with tool calls keep a string content
    - tool names and arguments in history are sanitised (one bad reply must
      not poison every provider afterwards)
    """
    systems = [m["content"] for m in messages if m.get("role") == "system" and m.get("content")]
    rest = []
    calls: Dict[str, str] = {}  # tool_call_id -> tool name, from the assistant messages so far
    for m in messages:
        if m.get("role") == "system":
            continue
        m = dict(m)
        if m.get("role") == "tool":
            # live 2026-11-01: a result whose call was cut away made Gemini refuse the whole request (HTTP 400,
            # "function_response.name: Name cannot be empty"); it goes as a note, and a result names its tool
            name = calls.get(str(m.get("tool_call_id") or ""))
            if name is None:
                text = m.get("content")
                text = text if isinstance(text, str) else json.dumps(text, ensure_ascii=False, default=str)
                rest.append({"role": "user", "content": f"[An earlier tool result: {text}]"})
                continue
            if not m.get("name"):
                m["name"] = name
        if m.get("role") == "assistant" and m.get("tool_calls"):
            if m.get("content") is None:
                m["content"] = ""
            fixed = []
            for c in m["tool_calls"]:
                c = dict(c)
                fn = dict(c.get("function") or {})
                fn["name"] = _clean_tool_name(fn.get("name"))
                fn["arguments"] = _clean_arguments(fn["name"], fn.get("arguments"))
                c["function"] = fn
                fixed.append(c)
                if c.get("id"):
                    calls[str(c["id"])] = fn["name"]
            m["tool_calls"] = fixed
        if m.get("role") == "tool" and m.get("name"):
            m["name"] = _clean_tool_name(m["name"])
        rest.append(m)
    head = [{"role": "system", "content": SYSTEM_JOIN.join(map(str, systems))}] if systems else []
    return head + rest


def _has_images(messages: List[dict]) -> bool:
    return any(
        isinstance(m.get("content"), list)
        and any(isinstance(p, dict) and p.get("type") == "image_url" for p in m["content"])
        for m in messages
    )


class BrainRouter(LLM):
    """LLM-compatible router with provider failover."""

    def __new__(cls, *args, **kwargs):  # bypass LLM's per-config singleton
        return object.__new__(cls)

    def __init__(self, store: Optional[BrainStore] = None, persist: bool = False):
        self.store = store or BrainStore.load()
        self.health: Dict[str, Health] = {pid: Health() for pid in PROVIDERS}
        self.circuits: Dict[str, Circuit] = {pid: Circuit() for pid in PROVIDERS}
        self._circuit_log: List[dict] = []  # changes of state not yet told to the listeners (the journal)
        # only the process's own router (get_router) keeps its health on disk: one built by hand, a test's or a
        # comparison's, starts clean and leaves no file
        self.persist = persist and os.getenv("SYRAX_BRAIN_HEALTH", "1") != "0"
        self._health_saved: Optional[str] = None
        # free model pool: per-model cooldowns, the pool listing, and the model that answered last
        self.model_cooldown: Dict[tuple, float] = {}
        self.rate_streak: Dict[str, int] = {}  # consecutive pool-wide rate limits per provider (POOL_BACKOFF_S)
        self._pool: Dict[str, tuple] = {}
        self.pool_used: Dict[str, str] = {}
        self.last_model: Dict[str, str] = {}
        self.listeners: set = set()
        self.model = "syrax-router"
        self.max_tokens = 8192
        self.temperature = 0.2
        self.api_type = "router"
        self.base_url = ""
        self.api_key = ""
        self.client = None
        self.total_input_tokens = 0
        self.total_completion_tokens = 0
        self.max_input_tokens = None
        self.active: Optional[str] = None
        self.preferred: Optional[str] = None  # set temporarily (e.g. brain comparison) to try this provider first
        self.routed: Optional[str] = None  # per task: the brain measured best at this kind of work (routing.py)
        if self.persist:
            self.restore_health()

    # ——— introspection for the UI ———
    def describe(self) -> dict:
        now = time.time()
        out = []
        for pid in self.store.order:
            p = PROVIDERS[pid]
            h = self.health[pid]
            key = self.store.key(pid)
            if not self.store.enabled(pid):
                status = "off" if (key or not p.key_required) else "no-key"
            elif h.until > now:
                status = "cooldown"
            else:
                status = "ready"
            out.append(
                {
                    "id": pid,
                    "label": p.label,
                    "tier": p.tier,
                    "note": p.note,
                    "signup_url": p.signup_url,
                    "key_required": p.key_required,
                    "has_key": bool(key),
                    "key_hint": _mask(key),
                    "model": self.store.model(pid),
                    "enabled": self.store.enabled(pid),
                    "status": status,
                    "reason": h.reason if status == "cooldown" or h.reason else "",
                    "cooldown_s": max(0, int(h.until - now)),
                    "circuit": self.circuit_state(pid),
                }
            )
        return {"order": list(self.store.order), "providers": out, "active": self.active,
                "self_change_brain": self.store.self_change_brain}

    def usable(self, pid: str) -> Tuple[bool, str]:
        """Whether a brain can take a call right now, and why not: enabled, keyed if it needs
        a key, not cooling down after a failure."""
        if pid not in PROVIDERS:
            return False, "unknown brain"
        p, h = PROVIDERS[pid], self.health[pid]
        if p.key_required and not self.store.key(pid):
            return False, "no key"  # before "disabled": a keyless keyed brain is both, and the key is the cure
        if not self.store.enabled(pid):
            return False, "disabled"
        if h.until > time.time():
            return False, f"cooldown: {h.reason or 'recent failure'}"
        return True, "ready"

    def update(self, changes: Dict[str, Dict[str, Any]], order: Optional[List[str]], self_change_brain: Any = _UNSET) -> None:
        for pid, ch in (changes or {}).items():
            if pid not in PROVIDERS or not isinstance(ch, dict):
                continue
            s = self.store.get(pid)
            if "api_key" in ch:
                key = str(ch["api_key"] or "").strip()
                if key:
                    s["api_key"] = key
                else:
                    s.pop("api_key", None)
                self.health[pid] = Health()  # new key: forget old failures
                self._circuit_reset(pid)
            if "model" in ch:
                model = str(ch["model"] or "").strip()
                if model:
                    s["model"] = model
                else:
                    s.pop("model", None)
                self.health[pid] = Health()
                self._circuit_reset(pid)
            if "enabled" in ch:
                s["enabled"] = bool(ch["enabled"])
            if "price" in ch:  # the owner's own figure (BrainStore.price); anything that is not one clears it
                price = clean_price(ch["price"])
                if price:
                    s["price"] = price
                else:
                    s.pop("price", None)
        if order:
            valid = [p for p in order if p in PROVIDERS]
            self.store.order = valid + [p for p in DEFAULT_ORDER if p not in valid]
        if self_change_brain is not _UNSET:  # "" or None clears it; an unknown id is ignored, not saved
            sc = str(self_change_brain or "").strip() or None
            if sc is None or sc in PROVIDERS:
                self.store.self_change_brain = sc
        self.store.save()
        self.save_health()

    def _client(self, pid: str, key: Optional[str] = None) -> AsyncOpenAI:
        p = PROVIDERS[pid]
        api_key = key if key is not None else self.store.key(pid)
        base_url = p.keyed_base_url if (api_key and p.keyed_base_url) else p.base_url
        return AsyncOpenAI(
            api_key=api_key or "no-key",
            base_url=base_url,
            timeout=p.timeout,
            max_retries=0,  # the router does its own failover
        )

    async def _auto_model(self, pid: str) -> str:
        """A provider with a key but no chosen model (OpenRouter's free list
        rotates, so it has no fixed default): take the largest listed model,
        remember it, and say so. Live 2026-10-01: "no model selected"."""
        try:
            models = await self.list_models(pid)
        except Exception as e:
            raise BrainError(f"no model selected and the model list failed: {self._reason(e)}")
        if not models:
            raise BrainError("no model selected and the provider lists none")

        def size(m: str) -> float:
            nums = [float(x) for x in re.findall(r"(\d+(?:\.\d+)?)b\b", m.lower())]
            return max(nums) if nums else 0.0

        choice = sorted(models, key=lambda m: (-size(m), m))[0]
        self.store.get(pid)["model"] = choice
        try:
            self.store.save()
        except OSError:
            pass
        logger.info(f"brain {pid}: no model chosen, using {choice} (largest of {len(models)} listed)")
        return choice

    async def list_models(self, pid: str, key: Optional[str] = None) -> List[str]:
        p = PROVIDERS[pid]
        api_key = key if key is not None else self.store.key(pid)
        if p.static_models and not (api_key and p.keyed_base_url):
            return list(p.static_models)
        if p.models_url:
            async with httpx.AsyncClient(timeout=20) as http:
                r = await http.get(p.models_url, headers={"Authorization": f"Bearer {api_key}"})
                r.raise_for_status()
                ids = [m.get("id") for m in r.json() if isinstance(m, dict)]
        else:
            page = await self._client(pid, key).models.list()
            ids = [m.id for m in page.data]
        ids = [i.removeprefix("models/") for i in ids if i]
        if p.model_filter:
            ids = [i for i in ids if re.search(p.model_filter, i)]
        return sorted(set(ids))

    async def test(self, pid: str, model: Optional[str] = None) -> dict:
        tool = {
            "type": "function",
            "function": {
                "name": "report",
                "description": "Report a number.",
                "parameters": {
                    "type": "object",
                    "properties": {"value": {"type": "integer"}},
                    "required": ["value"],
                },
            },
        }
        started = time.time()
        try:
            msg = await self._call(
                pid,
                [{"role": "user", "content": "Call the report tool with value 42."}],
                [tool],
                "auto",
                images=False,
                model=model,
            )
            calls = msg.tool_calls or []
            ok_tools = any(c.function.name == "report" for c in calls)
            return {
                "id": pid,
                "ok": True,
                "tools": ok_tools,
                "model": model or self.store.model(pid),
                "latency_ms": int((time.time() - started) * 1000),
                "reply": (msg.content or "")[:200],
            }
        except Exception as e:
            return {"id": pid, "ok": False, "error": self._reason(e)}

    # ——— the call the engine makes ———
    async def ask_tool(
        self,
        messages: List[Any],
        system_msgs: Optional[List[Any]] = None,
        timeout: int = 300,
        tools: Optional[List[dict]] = None,
        tool_choice: Any = "auto",
        temperature: Optional[float] = None,
        **kwargs,
    ):
        """One step's answer, within STEP_DEADLINE_S in all. Audit 2026-12-15: `timeout` was never used, and a step
        could take four attempts of 120 s, 180 s of pauses, 120 s waiting for the local brain and its 600 s time-out;
        steps of 665 s and 986 s were measured, and three tasks held the one task slot for 46 to 90 minutes."""
        try:
            return await asyncio.wait_for(self._ask_tool(messages, system_msgs, tools, tool_choice), STEP_DEADLINE_S)
        except asyncio.TimeoutError:
            raise BrainError(f"No brain answered this step within {STEP_DEADLINE_S:g} s (rate limits, outages or a slow "
                             "local brain); the step was given up so the task can end or be retried.") from None

    async def _ask_tool(self, messages: List[Any], system_msgs: Optional[List[Any]], tools: Optional[List[dict]], tool_choice: Any):
        chain = [p for p in self.store.order if self.store.enabled(p)]
        # Quality run #35 (2026-11-26): the saved order had Ollama before Cerebras, so with Gemini at 503 and Groq
        # rate-limited the steps went to the slow local brain and seven cases timed out. A last resort is asked only
        # after every stronger brain, whatever the order; an explicit preference or routing pick still goes first.
        chain = [p for p in chain if not self._last_resort(p)] + [p for p in chain if self._last_resort(p)]
        first = self.preferred if self.preferred in chain else self.routed if self.routed in chain else None
        if first:
            chain = [first] + [p for p in chain if p != first]
        if not chain:
            raise BrainError("No brain enabled. Open BRAIN in the UI and add a key.")

        spent: List[dict] = []
        _SPENT.set(spent)  # this step runs in its own asyncio task (ask_tool's wait_for): the list is this step's alone
        wait_rounds = 0
        local_tried = False
        pause_left = BRAIN_PAUSE_S
        pauses = 0
        attempt = 0
        while attempt < ATTEMPTS_MAX:
            failures = []
            soonest = None
            held = False
            # a pause is not an attempt, so it has a bound of its own: after PAUSE_ROUNDS_MAX there is nothing left
            # to wait with, and the round goes on to the last resort as it does when the budget is spent
            budget = pause_left if pauses < PAUSE_ROUNDS_MAX else 0.0
            for pid in chain:
                h = self.health[pid]
                wait = h.until - time.time()
                if wait > 0:
                    failures.append(f"{PROVIDERS[pid].label}: cooling down ({h.reason})")
                    soonest = wait if soonest is None else min(soonest, wait)
                    continue
                if self._last_resort(pid) and self._pause_for(chain, budget):
                    held = True  # a stronger brain is back soon: wait for it below rather than ask this one
                    break
                if not self._circuit_enter(pid):
                    failures.append(f"{PROVIDERS[pid].label}: its one trial call after a run of failures is under way")
                    continue
                await self._circuit_flush()
                formatted = self._format(messages, system_msgs, PROVIDERS[pid].vision)
                spent.clear()
                try:
                    started = time.monotonic()
                    try:
                        msg = await self._call(pid, formatted, tools, tool_choice, images=True, model=self._model_for(pid))
                    except BrainError as e:
                        # Reasoning-only / empty replies are usually one-off glitches.
                        if "empty response" not in str(e):
                            raise
                        logger.info(f"brain {pid} returned an empty reply, retrying once with low reasoning")
                        try:
                            msg = await self._call(
                                pid, formatted, tools, tool_choice, images=True,
                                extra={"reasoning_effort": "low"}, model=self._model_for(pid),
                            )
                        except BrainError as again:
                            # Live 2026-10-17: openrouter's chosen free model answered empty all morning, the
                            # provider cooled down after each try, and upstage took the rest of quality run #46
                            # (gemini had run out). A pooled provider tries its other models first.
                            if "empty response" not in str(again) or not PROVIDERS[pid].pool:
                                raise
                            msg = await self._pool_model(pid, formatted, tools, tool_choice, again)
                    except APIStatusError as e:
                        # 502/503/504 blips are common; one quick retry beats
                        # falling over to a slower brain.
                        if _out_of_memory(e) and PROVIDERS[pid].fallback_models:
                            msg = await self._smaller_model(pid, formatted, tools, tool_choice, e)
                        elif isinstance(e, RateLimitError) and PROVIDERS[pid].pool:
                            msg = await self._pool_model(pid, formatted, tools, tool_choice, e)
                        elif e.status_code in (500, 502, 503, 504):
                            logger.info(f"brain {pid} HTTP {e.status_code}, retrying once")
                            await asyncio.sleep(1.5)
                            # audit 2026-12-24: this retry named no model, so it went to the stored one even while
                            # that model was out of quota and a pool model was answering (the first call's model)
                            msg = await self._call(pid, formatted, tools, tool_choice, images=True, model=self._model_for(pid))
                        else:
                            raise
                except asyncio.CancelledError:
                    if pid in self.circuits:
                        self.circuits[pid].trial = 0.0  # a cancelled trial call proved nothing: the next call is the trial
                    raise
                except Exception as e:
                    reason = self._reason(e)
                    self._penalize(pid, e, reason)
                    self.save_health()
                    failures.append(f"{PROVIDERS[pid].label}: {reason}")
                    logger.warning(f"brain {pid} failed: {reason}")
                    await self._emit({"type": "brain", "event": "failover", "provider": pid, "reason": reason,
                                      "class": failure_class(e, reason), **discarded(spent)})
                    await self._circuit_flush()
                    continue
                self.health[pid] = Health(last_ok=time.time(), last_model=self.last_model.get(pid) or self.store.model(pid))
                if self.active != pid:
                    self.active = pid
                self.rate_streak.pop(pid, None)
                self._circuit_ok(pid)
                self.save_health()
                await self._circuit_flush()
                await self._emit(
                    {
                        "type": "brain",
                        "event": "answered",
                        "provider": pid,
                        "label": PROVIDERS[pid].label,
                        "model": self.last_model.get(pid) or self.store.model(pid),
                        "ms": round((time.monotonic() - started) * 1000),
                        **accounting(spent),
                    }
                )
                return msg
            # Every stronger brain only briefly out: wait for the soonest (bounded per request by BRAIN_PAUSE_S); a
            # wait does not count as an attempt, the budget bounds it
            hold = self._pause_for(chain, budget)
            if hold:
                pauses += 1
                pause_left -= await self._pause(*hold)
                continue
            attempt += 1
            if held:
                continue  # the brain waited for came back between the two checks: try it now
            # Everything failed. If a provider frees up soon, wait once and retry.
            now = time.time()
            waits = [self.health[p].until - now for p in chain if self.health[p].until > now]
            soonest = min(waits) if waits else None
            if wait_rounds < 2 and soonest is not None and soonest <= 30:
                wait_rounds += 1
                await self._emit({"type": "notice", "text": f"All brains busy. Retrying in {int(soonest) + 1}s."})
                await asyncio.sleep(soonest + 0.5)
                continue
            # The owner, 2026-11-04: "no brain may fail; one is always there". Live that evening the PC had just
            # started: no internet yet, and Ollama came up 96 s after SYRAX, so every brain read "unreachable". The
            # brain on this machine is the last resort: wait for it to start, then try it, enabled or not.
            if not local_tried and LOCAL_BRAIN in PROVIDERS:
                local_tried = True
                if await self._local_ready(LOCAL_WAIT_S):
                    self.health[LOCAL_BRAIN] = Health()
                    chain = [LOCAL_BRAIN]
                    await self._emit({"type": "notice", "text": "No other brain answered: the local brain (Ollama) takes over."})
                    continue
            raise BrainError("All brains failed. " + " | ".join(failures[:6]))
        raise BrainError("All brains failed.")

    def _last_resort(self, pid: str) -> bool:
        """A brain asked only when nothing stronger answers: the local one (slow, weak) and a key-less tier (anonymous
        Pollinations: plain chat only, no tools). With a key Pollinations is a full brain."""
        return PROVIDERS[pid].tier == "local" or self.plain_chat_only(pid)

    def plain_chat_only(self, pid: str) -> bool:
        """A key-less tier used without a key: it answers, and refuses every tool (HTTP 402, handled in _call)."""
        return PROVIDERS[pid].tier == "no-key" and not self.store.key(pid)

    def tool_capable(self, pid: str) -> bool:
        """Whether this brain can be given tools, from what this module already knows (no list of its own): not a
        plain-chat tier, and its model is not of a kind that never chats with tools (POOL_DENY)."""
        return not self.plain_chat_only(pid) and not POOL_DENY.search(self.store.model(pid) or "")

    # ——— the circuit breaker (the comment at CIRCUIT_FAILS) ———
    def circuit_state(self, pid: str) -> str:
        """closed, open (calls are not let through until its time ends) or half_open (the next call is the trial)."""
        c = getattr(self, "circuits", {}).get(pid)  # {}: a router made without __init__ (a test's stand-in)
        if c is None or c.state == "closed":
            return "closed"
        return "open" if c.state == "open" and c.until > time.time() else "half_open"

    def _circuit_reset(self, pid: str) -> None:
        if hasattr(self, "circuits"):
            self.circuits[pid] = Circuit()

    def _circuit_move(self, pid: str, to: str, why: str) -> None:
        c = self.circuits[pid]
        event = {"type": "brain", "event": "circuit", "provider": pid, "label": PROVIDERS[pid].label, "from": c.state, "to": to,
                 "why": why, "reopens": c.reopens}
        if to == "open":
            event["open_s"] = round(max(0.0, c.until - time.time()))
        c.state = to
        self._circuit_log.append(event)
        logger.info(f"brain {pid}: circuit {event['from']} -> {to} ({why})")

    async def _circuit_flush(self) -> None:
        while self._circuit_log:
            await self._emit(self._circuit_log.pop(0))

    def _circuit_enter(self, pid: str) -> bool:
        """Before a call whose cooldown has ended: False when the call may not be made now (the circuit is half-open
        and its one trial call is under way, from another task). An open circuit whose time has ended becomes
        half-open here, and this call is its trial."""
        c = getattr(self, "circuits", {}).get(pid)  # {}: a router made without __init__ (a test's stand-in)
        if c is None or c.state == "closed" or os.getenv("SYRAX_CIRCUIT", "1") == "0":
            return True
        now = time.time()
        if c.state == "half_open" and c.trial and now - c.trial < 2 * PROVIDERS[pid].timeout + CALL_MARGIN_S:
            return False
        if c.state == "open":
            self._circuit_move(pid, "half_open", "its open time ended: one trial call")
        c.trial = now
        return True

    def _circuit_ok(self, pid: str) -> None:
        c = getattr(self, "circuits", {}).get(pid)  # {}: a router made without __init__ (a test's stand-in)
        if c is None:
            return
        c.recent = (c.recent + [True])[-CIRCUIT_WINDOW:]
        c.streak, c.trial = 0, 0.0
        if c.state != "closed":
            c.reopens, c.until = 0, 0.0
            c.recent = []  # a closed circuit starts its count again: the failures that opened it are settled
            self._circuit_move(pid, "closed", "the trial call answered")

    def _circuit_fail(self, pid: str, cls: str, cooldown: float) -> float:
        """Count one failure and return how long the brain rests: `cooldown` (what _penalize gave this failure), or
        longer when a trial call failed."""
        c = getattr(self, "circuits", {}).get(pid)  # {}: a router made without __init__ (a test's stand-in)
        if c is None or os.getenv("SYRAX_CIRCUIT", "1") == "0" or cls in CIRCUIT_NOT_COUNTED:
            if c is not None:
                c.trial = 0.0
            return cooldown
        c.recent = (c.recent + [False])[-CIRCUIT_WINDOW:]
        c.streak += 1
        c.trial = 0.0
        now = time.time()
        if c.state != "closed":  # the trial call failed
            c.reopens += 1
            rest = max(cooldown, min(CIRCUIT_MAX_OPEN_S, cooldown * 2 ** c.reopens))
            c.until = now + rest
            self._circuit_move(pid, "open", f"the trial call failed ({cls})")
            return rest
        failed = c.recent.count(False)
        why = None
        if c.streak >= CIRCUIT_FAILS:
            why = f"{c.streak} failures in a row (the last: {cls})"
        elif len(c.recent) >= CIRCUIT_MIN_CALLS and failed >= CIRCUIT_SHARE * len(c.recent):
            why = f"{failed} of its last {len(c.recent)} calls failed (the last: {cls})"
        if why:
            c.until = now + cooldown
            self._circuit_move(pid, "open", why)
        return cooldown

    # ——— health that survives a restart (the comment at HEALTH_FILE_NAME) ———
    def _health_snapshot(self) -> dict:
        from syrax import redact

        now = time.time()
        return {
            "providers": {pid: {"until": round(h.until, 1), "reason": redact.mask(h.reason)[:200], "class": h.failure,
                                "transient": h.transient, "model": self.store.model(pid)}
                          for pid, h in self.health.items() if h.until > now and pid in PROVIDERS},
            "models": [[pid, model, round(until, 1)] for (pid, model), until in self.model_cooldown.items() if until > now],
            "pool_used": {pid: m for pid, m in self.pool_used.items() if pid in PROVIDERS},
            "rate_streak": dict(self.rate_streak),
            "circuits": {pid: {"state": "open", "until": round(c.until, 1), "reopens": c.reopens}
                         for pid, c in self.circuits.items() if c.state != "closed"},
        }

    def save_health(self) -> None:
        """Write the health in force beside brains.json when it changed (a few hundred bytes, atomically). Never
        raises: a disk that refuses it costs the memory across a restart, not the answer in hand."""
        if not getattr(self, "persist", False):  # also a router made without __init__ (a test's stand-in)
            return
        try:
            snap = self._health_snapshot()
            text = json.dumps(snap, sort_keys=True)
            if text == self._health_saved:
                return
            path = health_file()
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"saved": round(time.time(), 1), **snap}, indent=1), encoding="utf-8")
            os.chmod(tmp, 0o600)
            tmp.replace(path)
            self._health_saved = text
        except Exception as e:
            logger.warning(f"brain health not saved: {e}")

    def restore_health(self) -> int:
        """Read back what save_health kept: cooldowns, resting pool models and open circuits whose time has not
        passed. An entry for a brain that is gone, or whose model the owner has changed since, is dropped (a new
        model is a new chance, as in update). Returns how many entries were restored; never raises."""
        try:
            data = json.loads(health_file().read_text(encoding="utf-8"))
        except FileNotFoundError:
            return 0
        except Exception as e:
            logger.warning(f"brain health unreadable, starting clean: {e}")
            return 0
        now, n = time.time(), 0
        try:
            for pid, h in (data.get("providers") or {}).items():
                until = float(h.get("until") or 0)
                if pid in PROVIDERS and until > now and h.get("model") == self.store.model(pid):
                    self.health[pid] = Health(until=until, reason=str(h.get("reason") or "recent failure"),
                                              transient=bool(h.get("transient")), failure=str(h.get("class") or ""))
                    n += 1
            for pid, model, until in data.get("models") or []:
                if pid in PROVIDERS and float(until) > now:
                    self.model_cooldown[(pid, str(model))] = float(until)
                    n += 1
            for pid, model in (data.get("pool_used") or {}).items():
                if pid in PROVIDERS:
                    self.pool_used[pid] = str(model)
            for pid, streak in (data.get("rate_streak") or {}).items():
                if pid in PROVIDERS and self.health[pid].until > now:
                    self.rate_streak[pid] = int(streak)
            for pid, c in (data.get("circuits") or {}).items():
                # a circuit is restored with its cooldown or not at all; one that was half-open is open until its
                # time, and the first call after it is the trial again
                if pid in PROVIDERS and self.health[pid].until > now:
                    self.circuits[pid] = Circuit(state="open", until=float(c.get("until") or 0) or self.health[pid].until,
                                                 reopens=int(c.get("reopens") or 0), streak=CIRCUIT_FAILS)
                    n += 1
        except Exception as e:  # a file of another shape: what was read so far stands
            logger.warning(f"brain health only partly restored: {e}")
        if n:
            logger.info(f"brain health: {n} cooldown(s) restored from before the restart")
        return n

    def _pause_for(self, chain: List[str], budget: float) -> Optional[Tuple[str, float]]:
        """The stronger brain worth waiting for, and how long: every brain of the chain that is not a last resort is
        cooling down, and the soonest of those only briefly out (Health.transient) is back within `budget` seconds.
        None when any stronger brain is ready, or the only ones out are out for a key / model / request problem, or
        the soonest is back too late (a daily quota spent until midnight)."""
        now = time.time()
        strong = [p for p in chain if not self._last_resort(p)]
        if not strong or any(self.health[p].until <= now for p in strong):
            return None
        back = [(self.health[p].until - now, p) for p in strong if self.health[p].transient]
        if not back:
            return None
        wait, pid = min(back)
        return (pid, wait) if wait <= budget else None

    async def _pause(self, pid: str, wait: float) -> float:
        """Wait for one stronger brain to come back; the UI and the journal see it (brain.waiting). A cancelled task
        (E-STOP, cancel) ends the wait at once: CancelledError leaves asyncio.sleep. Returns the seconds spent."""
        secs = wait + 0.5
        label, reason = PROVIDERS[pid].label, self.health[pid].reason
        logger.info(f"brain {pid} {reason}: waiting {secs:.1f}s for it instead of a last-resort brain")
        await self._emit({"type": "brain", "event": "waiting", "provider": pid, "label": label,
                          "seconds": round(secs), "reason": reason})
        await self._emit({"type": "notice", "text": f"Waiting for {label} ({round(secs)} s): {reason}."})
        started = time.monotonic()
        await asyncio.sleep(secs)
        return time.monotonic() - started

    async def _local_ready(self, wait_s: float) -> bool:
        """Whether Ollama answers on this machine, waiting up to wait_s for it to start (after a boot it comes up
        later than SYRAX). False at once when it has no model to run."""
        root = PROVIDERS[LOCAL_BRAIN].base_url.rstrip("/").removesuffix("/v1")
        deadline = time.monotonic() + wait_s
        told = False
        while True:
            try:
                async with httpx.AsyncClient(timeout=3.0) as client:
                    r = await client.get(f"{root}/api/tags")
                if r.status_code == 200:
                    return bool(r.json().get("models"))
            except (httpx.HTTPError, ValueError):
                pass
            if time.monotonic() >= deadline:
                return False
            if not told:
                told = True
                await self._emit({"type": "notice", "text": "No brain reachable: waiting for the local brain (Ollama) to start."})
            await asyncio.sleep(LOCAL_POLL_S)

    def _format(self, messages, system_msgs, vision: bool) -> List[dict]:
        msgs = list(system_msgs or []) + list(messages)
        # format_messages mutates dicts; give it copies
        msgs = [m.model_copy(deep=True) if isinstance(m, Message) else dict(m) for m in msgs]
        return _normalize_messages(LLM.format_messages(msgs, supports_images=vision))

    async def _call(
        self, pid: str, messages: List[dict], tools, tool_choice, images: bool,
        model: Optional[str] = None, extra: Optional[Dict[str, Any]] = None,
    ):
        """One call to one brain, given up as a whole after twice the provider's time-out and CALL_MARGIN_S (the
        comment there): every caller is bounded here, a step's and a review's alike."""
        limit = 2 * PROVIDERS[pid].timeout + CALL_MARGIN_S
        try:
            return await asyncio.wait_for(self._request(pid, messages, tools, tool_choice, images, model, extra), limit)
        except asyncio.TimeoutError:
            raise BrainError(f"timed out: no complete answer within {limit:g} s") from None

    async def _request(
        self, pid: str, messages: List[dict], tools, tool_choice, images: bool,
        model: Optional[str] = None, extra: Optional[Dict[str, Any]] = None,
    ):
        p = PROVIDERS[pid]
        self.last_model[pid] = model or self.store.model(pid)
        params: Dict[str, Any] = {
            "model": model or self.store.model(pid),
            "messages": messages,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
        }
        if p.free_params and not self.store.key(pid):
            params.update(dict(p.free_params))
        if extra:
            params.update(extra)
        if not params["model"]:
            params["model"] = await self._auto_model(pid)
        # Audit 2026-12-15 (slim.py): full manuals only for the tools this request is likely to need, compact ones for
        # the rest (none is taken away), and old tool results shortened once the conversation is long
        from syrax import slim

        if tools or len(messages) > slim.KEEP_RESULTS:
            tools, messages = await asyncio.to_thread(lambda: (slim.slim_tools(tools, messages), slim.clear_old_results(messages)))
            params["messages"] = messages
        if tools:
            params["tools"] = tools
            params["tool_choice"] = tool_choice.value if hasattr(tool_choice, "value") else tool_choice

        def fit() -> None:  # sync and CPU-bound: run in a worker thread, never on the event loop (audit 2026-12-15)
            before = len(messages)
            try:
                params["messages"], params["max_tokens"] = fit_request(messages, tools, p.max_request_tokens, self.max_tokens)
            except BrainError:
                if not tools:
                    raise
                # the full tool manual does not fit this brain: the same tools, their first sentences and their
                # parameters without prose (names, types, enums, required stay, so calls stay exact)
                small = compact_tools(tools)
                chosen = select_tools(small, messages, p.max_request_tokens, self.max_tokens)
                note = ""
                try:
                    params["messages"], params["max_tokens"] = fit_request(messages, chosen, p.max_request_tokens, self.max_tokens)
                except BrainError:
                    shorter = shorten_system(messages) or messages
                    chosen = select_tools(small, shorter, p.max_request_tokens, self.max_tokens)
                    note = ", the short persona" if shorter is not messages else ""
                    try:
                        params["messages"], params["max_tokens"] = fit_request(shorter, chosen, p.max_request_tokens, self.max_tokens)
                    except BrainError:
                        # live 2026-11-03: Ollama (4,096) failed even with the short persona and the essential tools
                        # (≈4,419). Last steps: only the tools this conversation is using, then a plain answer.
                        chosen = tools_in_use(small, shorter)
                        try:
                            params["messages"], params["max_tokens"] = fit_request(shorter, chosen, p.max_request_tokens, self.max_tokens)
                            note += ", only the tools in use"
                        except BrainError:
                            # a plain answer only before any tool ran (a chat): mid-task, a brain without tools
                            # wrote "the todo app has been created" with nothing on disk (quality run #22,
                            # 2026-11-04); there the next brain takes over, as before
                            if any(m.get("role") == "tool" or m.get("tool_calls") for m in shorter):
                                raise
                            params["messages"], params["max_tokens"] = fit_request(shorter, None, p.max_request_tokens, self.max_tokens)
                            chosen = []
                            note += ", no tools (a plain answer)"
                if chosen:
                    params["tools"] = chosen
                else:
                    params.pop("tools", None)
                    params.pop("tool_choice", None)
                logger.info(f"brain {pid}: compact tool descriptions ({count_tokens(tools)} -> {count_tokens(small)} tokens)"
                            + (f", {len(chosen)} of {len(small)} tools chosen for this request" if len(chosen) < len(small) else "") + note)
            if len(params["messages"]) < before:
                logger.info(f"brain {pid}: trimmed {before - len(params['messages'])} old messages to fit {p.max_request_tokens} tokens")

        if p.max_request_tokens:
            await asyncio.to_thread(fit)
        client = self._client(pid)
        try:
            try:
                resp = await client.chat.completions.create(**params)
            except APIStatusError as e:
                # Key-less tiers (Pollinations anonymous) answer plain chat but
                # return 402 for tools or reasoning params. Talking beats
                # silence: retry as plain chat; the caller gets text, no tool call.
                # The anonymous tier also rejects temperature and a large max_tokens
                # (measured 2026-09-30: temperature=0 → 402, max_tokens 8192 → 402, 1500 → 200).
                stripped = [k for k in ("tools", "tool_choice", "temperature", *dict(p.free_params)) if k in params]
                if e.status_code == 402 and not self.store.key(pid) and (stripped or params.get("max_tokens", 0) > KEYLESS_MAX_TOKENS):
                    logger.info(f"brain {pid} answers as plain chat on the key-less tier (HTTP 402; dropped {', '.join(stripped) or 'nothing'})")
                    for k in stripped:
                        params.pop(k)
                    params["max_tokens"] = min(params.get("max_tokens") or KEYLESS_MAX_TOKENS, KEYLESS_MAX_TOKENS)
                    resp = await client.chat.completions.create(**params)
                elif e.status_code == 413:
                    # Request too large: trim to half of what the provider says (or
                    # half of our own budget) and try once more.
                    budget = (_limit_from_413(e) or p.max_request_tokens or 8000) // 2
                    before = len(params["messages"])
                    params["messages"], params["max_tokens"] = fit_request(params["messages"], tools, budget, params["max_tokens"])
                    logger.info(f"brain {pid} HTTP 413: retrying with {before - len(params['messages'])} fewer messages, budget {budget}")
                    resp = await client.chat.completions.create(**params)
                else:
                    raise
        except BadRequestError as e:
            # Some models reject images or temperature; retry once stripped down.
            if images and _has_images(messages):
                text_only = LLM.format_messages(
                    [dict(m, content=_strip_images(m.get("content"))) for m in messages]
                )
                resp = await client.chat.completions.create(**dict(params, messages=text_only))
            elif "temperature" in str(e).lower():
                params.pop("temperature")
                resp = await client.chat.completions.create(**params)
            elif "reasoning" in str(e).lower() and "reasoning_effort" in params:
                params.pop("reasoning_effort")
                resp = await client.chat.completions.create(**params)
            elif _malformed_generation(e):
                # the model produced an unparsable tool call (Groq gpt-oss); a
                # fresh sample usually parses
                logger.info(f"brain {pid}: model output could not be parsed, sampling once more")
                resp = await client.chat.completions.create(**params)
            else:
                raise
        finally:
            await client.close()

        spent = _SPENT.get()
        if spent is not None:  # before the reply is judged: a reply thrown away below was paid for too
            told = usage_of(resp)
            if told is not None:
                spent.append({"usage": "provider", **told})
            elif p.max_request_tokens:  # the counter ran in fit(): its texts are cached, so this counts nothing anew
                sent = await asyncio.to_thread(lambda: count_tokens(params["messages"]) + count_tokens(params.get("tools") or []))
                spent.append({"usage": "estimated", "prompt_tokens": sent, "completion_tokens": None})
            else:
                spent.append({"usage": "none", "prompt_tokens": None, "completion_tokens": None})
        if not resp.choices or not resp.choices[0].message:
            raise BrainError("empty response")
        msg = resp.choices[0].message
        if tools and not msg.tool_calls and msg.content:
            # live 2026-10-14 (objective 224, attempt 2): an openrouter model wrote its tool call as text
            # ("<tool_call> <function=str_replace_editor> <parameter=path> ..."), the loop took the text for
            # the final answer and the task ended "SUCCESS" mid-work. A call written in text is a call.
            parsed, before = text_tool_calls(msg.content, tools)
            if parsed:
                logger.info(f"brain {pid}: {len(parsed)} tool call(s) written as text, taken as calls")
                msg.tool_calls = parsed
                msg.content = before or None
        for call in msg.tool_calls or []:
            call.id = _new_call_id()
            call.function.name = _clean_tool_name(call.function.name)
            call.function.arguments = _clean_arguments(call.function.name, call.function.arguments, tools)
        if not (msg.content or msg.tool_calls):
            if resp.choices[0].finish_reason == "length":
                raise BrainError("empty response (token budget spent on reasoning)")
            raise BrainError("empty response")
        if msg.content and repetitive(msg.content):
            logger.warning(f"brain {pid}: the reply repeats itself in a loop ({len(msg.content)} chars), failing over")
            raise BrainError("the reply repeats itself in a loop")
        if resp.usage:
            self.total_input_tokens += resp.usage.prompt_tokens or 0
            self.total_completion_tokens += resp.usage.completion_tokens or 0
        return msg

    def _model_for(self, pid: str) -> Optional[str]:
        """While the chosen model is out of quota, keep using the pool model that answered."""
        now = time.time()
        if self.model_cooldown.get((pid, self.store.model(pid)), 0) > now:
            other = self.pool_used.get(pid)
            if other and self.model_cooldown.get((pid, other), 0) <= now:
                return other
        return None

    async def pool_models(self, pid: str) -> List[str]:
        """The provider's chat models, listed live and kept for a few hours."""
        hit = self._pool.get(pid)
        if hit and time.time() - hit[0] < POOL_CACHE_S:
            return hit[1]
        try:
            ids = [m for m in await asyncio.wait_for(self.list_models(pid), 20) if not POOL_DENY.search(m)]
        except Exception:
            ids = []
        self._pool[pid] = (time.time(), ids)
        return ids

    async def _pool_model(self, pid, formatted, tools, tool_choice, original: Exception):
        """The chosen model is rate limited: each model has its own free quota, so try the
        provider's other chat models (at most POOL_TRIES) before the provider fails over."""
        tried_model = self.last_model.get(pid) or self.store.model(pid)
        empty = isinstance(original, BrainError)
        self.model_cooldown[(pid, tried_model)] = time.time() + _model_rest(pid, original, empty)
        tries = 0
        for candidate in sorted(await self.pool_models(pid), key=lambda m: (-kinship(m, tried_model), m)):
            if tries >= POOL_TRIES:
                break
            if candidate == tried_model or self.model_cooldown.get((pid, candidate), 0) > time.time():
                continue
            tries += 1
            try:
                msg = await self._call(pid, formatted, tools, tool_choice, images=True, model=candidate)
            except RateLimitError as e:
                self.model_cooldown[(pid, candidate)] = time.time() + _model_rest(pid, e, False)
                continue
            except (NotFoundError, BadRequestError, PermissionDeniedError):
                # a 403 here is this one model refused to this key (a gated or paid model in the pool), not the key:
                # it rests alone, and the provider fails over as the rate limit it was, not benched for an hour.
                # A 401 (the key itself) still ends the pool and benches only this provider (_penalize)
                self.model_cooldown[(pid, candidate)] = time.time() + 3600.0
                continue
            except BrainError as e:
                if "empty response" not in str(e):
                    raise
                self.model_cooldown[(pid, candidate)] = time.time() + EMPTY_MODEL_COOLDOWN_S
                continue
            if self.pool_used.get(pid) != candidate:
                why = "answers empty" if empty else "is out of free quota"
                await self._emit({"type": "notice", "text": f"{PROVIDERS[pid].label}: {tried_model} {why}; answering with {candidate}."})
            self.pool_used[pid] = candidate
            return msg
        raise original

    async def _smaller_model(self, pid, formatted, tools, tool_choice, original: Exception):
        """Local model does not fit in RAM: step down to a smaller installed one."""
        try:
            installed = set(await self.list_models(pid))
        except Exception:
            raise original
        current = self.store.model(pid)
        for candidate in PROVIDERS[pid].fallback_models:
            if candidate == current or candidate not in installed:
                continue
            logger.info(f"brain {pid}: {current} does not fit in RAM, trying {candidate}")
            await self._emit({"type": "notice", "text": f"Low RAM: {PROVIDERS[pid].label} stepping down to {candidate}."})
            try:
                return await self._call(pid, formatted, tools, tool_choice, images=True, model=candidate)
            except APIStatusError as e:
                if not _out_of_memory(e):
                    raise
        raise original

    def _penalize(self, pid: str, e: Exception, reason: str) -> None:
        cooldown = 30.0
        # only these come back by themselves (rate limit, quota, 5xx, time-out); a 401/403 is the key, never a wait
        transient = isinstance(e, (RateLimitError, APITimeoutError)) or (
            isinstance(e, APIStatusError) and e.status_code >= 500)
        if isinstance(e, (AuthenticationError, PermissionDeniedError)):
            cooldown = 3600.0
        elif isinstance(e, APIStatusError) and e.status_code == 402 and self.store.key(pid):
            # Audit 2026-12-15: a keyed provider answering 402 (payment required) rested 30 s like any error, and was
            # tried again all day: 237 wasted round trips in 14 days, 21 % of all failovers. It is the account, like
            # a 401/403: an hour. (The key-less tier's 402 means "no tools here" and is handled before this.)
            cooldown = 3600.0
            reason = f"{reason} (payment required: resting an hour; the key's account needs attention)"
        elif isinstance(e, NotFoundError):
            cooldown = 900.0
        elif isinstance(e, RateLimitError) and _daily_quota(e) and not PROVIDERS.get(pid, Provider).pool:
            # EVOLUTION_PLAN wave 3 (directions 235, 278): a spent daily quota does not come back in 15 s. Retrying it
            # on every request until midnight cost each one a round trip and a failover; it rests until its reset. A
            # pooled provider's quota is per model: those models rest one by one (_pool_model), not the provider
            cooldown = _until_quota_reset(pid)
            reason = f"{reason} (daily quota spent: resting until it resets)"
        elif isinstance(e, RateLimitError) and PROVIDERS.get(pid, Provider).pool:
            n = self.rate_streak.get(pid, 0)
            self.rate_streak[pid] = n + 1
            cooldown = max(_retry_after(e) or 0.0, POOL_BACKOFF_S[min(n, len(POOL_BACKOFF_S) - 1)])
            if cooldown >= 300.0:
                transient = False  # not worth a request's wait: the next brain answers, this one is tried again later
                reason = f"{reason} (its models keep running out: resting {int(cooldown // 60)} min)"
        elif isinstance(e, RateLimitError):
            # free tiers usually free up within seconds; keep it short so the
            # "wait and retry" round can use it again
            cooldown = _retry_after(e) or 15.0
        elif isinstance(e, APIConnectionError) and not isinstance(e, APITimeoutError):
            cooldown = 60.0
        elif isinstance(e, BadRequestError):
            cooldown = 15.0 if _malformed_generation(e) else 120.0  # a bad sample is not a broken provider
        elif isinstance(e, APIStatusError) and e.status_code >= 500:
            cooldown = 15.0  # short, so "all busy, wait and retry" can kick in
        cls = failure_class(e, reason)
        rested = self._circuit_fail(pid, cls, cooldown)
        if rested > cooldown:
            reason = f"{reason} (it failed again when tried: resting {_span_s(rested)})"
            if rested >= 300.0:
                transient = False  # as a pool's long rest: not worth a request's wait
        self.health[pid] = Health(until=time.time() + rested, reason=reason, transient=transient, failure=cls)

    @staticmethod
    def _reason(e: Exception) -> str:
        if isinstance(e, AuthenticationError):
            return "invalid API key"
        if isinstance(e, PermissionDeniedError):
            return "key not allowed (403)"
        if isinstance(e, RateLimitError):
            return "rate limited"
        if isinstance(e, NotFoundError):
            return "model not found"
        if isinstance(e, APITimeoutError):
            return "timed out"
        if isinstance(e, APIConnectionError):
            return "unreachable"
        if isinstance(e, APIStatusError):
            body = e.body if isinstance(e.body, dict) else {}
            detail = (body.get("error") or {}).get("message") if isinstance(body.get("error"), dict) else body.get("message")
            return f"HTTP {e.status_code}: {str(detail or e.message)[:160]}"
        return str(e)[:160] or e.__class__.__name__

    async def _emit(self, event: dict) -> None:
        for listener in list(self.listeners):
            try:
                await listener(event)
            except Exception:
                pass


def _span_s(seconds: float) -> str:
    return f"{int(seconds // 60)} min" if seconds >= 120 else f"{int(round(seconds))} s"


def _out_of_memory(e: Exception) -> bool:
    return "more system memory" in str(e).lower() or "out of memory" in str(e).lower()


def _strip_images(content):
    if isinstance(content, list):
        texts = [p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text"]
        return "\n".join(t for t in texts if t) or "(image omitted)"
    return content


_DAILY = re.compile(r"per[ _-]?day|perday|daily|requests per day|RPD", re.I)


def _daily_quota(e: Exception) -> bool:
    """A 429 that says a per-day quota is spent (Gemini: "GenerateRequestsPerDayPerProjectPerModel"; Groq: "requests
    per day (RPD)"), as opposed to a per-minute burst."""
    text = f"{e} {getattr(e, 'body', '')}"
    return bool(_DAILY.search(text))


def _until_quota_reset(pid: str, now: Optional[float] = None) -> float:
    """Seconds until a provider's daily quota resets: Google resets at midnight Pacific time, the others at midnight
    UTC. At least 60 s, at most a day."""
    import datetime
    from zoneinfo import ZoneInfo

    tz = ZoneInfo("America/Los_Angeles") if pid == "gemini" else datetime.timezone.utc
    t = datetime.datetime.fromtimestamp(now if now is not None else time.time(), tz)
    nxt = (t + datetime.timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return max(60.0, min(86400.0, (nxt - t).total_seconds()))


def _model_rest(pid: str, e: Exception, empty: bool) -> float:
    """How long one pooled model rests: an empty answer a short while, a spent daily quota until it resets (wave 3),
    a per-minute limit what the server asks or POOL_MODEL_COOLDOWN_S."""
    if empty:
        return EMPTY_MODEL_COOLDOWN_S
    if isinstance(e, RateLimitError) and _daily_quota(e):
        return _until_quota_reset(pid)
    return (_retry_after(e) if isinstance(e, APIStatusError) else None) or POOL_MODEL_COOLDOWN_S


def _retry_after(e: APIStatusError) -> Optional[float]:
    try:
        v = e.response.headers.get("retry-after")
        return min(float(v), 3600.0) if v else None
    except Exception:
        return None


_router: Optional[BrainRouter] = None


def get_router() -> BrainRouter:
    global _router
    if _router is None:
        _router = BrainRouter(persist=True)
    return _router
