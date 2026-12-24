"""Whether a finished task did what its request asked, judged in code from the journal (2026-12-24).

Why. The audit of 2026-12-24 found that a human's conversation task ended SUCCESS when the agent finished: the answer
was searched for claims nothing backed (claims.py), and nothing compared the result with what the request asked. A
write that succeeded and was never read back, an answer of five sentences where three were asked for, "don't push"
followed by a push: all SUCCESS. The owner's rule: a successful tool call is not a successful task, and every
completed task has a status that rests on evidence.

What it does. `assess(record, events, final, status)` takes the intent record of the request (understand.read: its
`criteria` say what must be true at the end and how each is checked, its `steps` the parts of the request), the
task's journaled events (oldest first) and its final answer, and returns:
- criteria: each criterion with a result, `met`, `unmet`, `unverified` (done, and nothing checked it afterwards) or
  `unknown` (the journal cannot decide it: never counted as met), the evidence (journal event ids, tool names, one
  measured fact such as "2 sentence(s)") and the reason in words;
- steps: for each part of the request, `seen` or `not_seen` when its words name a file, a tool or an app that the
  events show or do not show, else `unknown`. Which call served which part cannot be decided in code in general, and
  nothing here pretends it can;
- claims: the answer's outcome claims that no tool of this task stands behind (claims.OUTCOME_CLAIMS, asked again
  from the journal, not written again here);
- recovery: for each criterion not met or not verified, and for a failed call never redone, the next action in
  words. Nothing is started here: no retry, no tool call;
- verdict: `verified` (every criterion met, and there is one), `partly` (none unmet, not all met), `unmet` (at least
  one unmet) or `no_criteria` (the request can be held to nothing in code, small talk for one: the status then rests
  on certainty.py alone, and `evidence_status` says so);
- evidence_status: the per-criterion view in one line for the human;
- blocking: the ids of the unmet criteria that the request's own words state and that code can decide for sure
  (STATUS_KINDS): the core ends such a task PARTIAL. An assumed criterion never changes a status.

Pure code: no model call, no network. The readings of the events are certainty.calls and certainty.readback, the
form check is claims.meets_form, the language checks are claims.bengali and claims.banglish, the level of a call is
permissions.classify of its journaled arguments. The one look outside the journal is `disk_state` (does the file
exist, how large, when changed: never its contents), passed in so a test needs no real path. The final answer's text
is measured and never copied into the result. `SYRAX_OUTCOME=0` switches the core's use of it off."""

from __future__ import annotations

import json
import os
import re
from typing import Any, Callable, Dict, List, Optional

from syrax import certainty, claims, permissions

RESULTS = ("met", "unmet", "unverified", "unknown")
VERDICTS = ("verified", "partly", "unmet", "no_criteria")
# an unmet criterion of these kinds, stated by the request's own words, ends the task PARTIAL: each is decided by
# measuring the answer or by a journaled call, with no assumption in between
STATUS_KINDS = frozenset({"final_form", "final_limit", "final_language", "file_changed", "patch_applied", "not_done"})
SCHEDULERS = {"remind": "set", "background": "start"}  # the tool and the action that sets something for later
NO_CRITERIA = "nothing in the request can be checked in code: the status rests on the certainty level alone"
PARTIAL_NOTICE = "Not fully done: {why}. Next: {action}."
EVENTS_MAX = 6  # evidence ids per criterion: the journal event stays small

_ABBREVIATION = re.compile(r"\b(?:e\.g|i\.e|etc|vs|mr|mrs|ms|dr|st|no|approx|fig)\.", re.I)
_SENTENCE_END = re.compile(r"[.!?।]+(?=\s|$)")
_LIST_LINE = re.compile(r"^\s*(?:\d{1,3}[.)]|[-*•])\s+\S")
_SCRIPTS = {"hindi": re.compile(r"[\u0900-\u097f]"), "arabic": re.compile(r"[\u0600-\u06ff]"), "urdu": re.compile(r"[\u0600-\u06ff]"),
            "japanese": re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]"), "chinese": re.compile(r"[\u4e00-\u9fff]")}
_LETTER = re.compile(r"[^\W\d_]")
_LATIN = re.compile(r"[A-Za-z]")
_GIT = {"push": re.compile(r"\bgit\b[^\n;|&]{0,60}\bpush\b", re.I), "commit": re.compile(r"\bgit\b[^\n;|&]{0,60}\bcommit\b", re.I)}
_INSTALLS = re.compile(r"\b(?:pip3?|uv pip|npm|pnpm|yarn|apt|apt-get|dnf|pacman|brew|winget|choco|snap|flatpak|cargo|gem)\b[^\n;|&]{0,30}"
                       r"\b(?:install|add|-S)\b", re.I)
_OPENS = re.compile(r"\b(?:open|launch|start|close|quit|kholo|chalu koro|bondho koro)\s+(?:the\s+|my\s+)?([A-Za-z][\w.+-]{2,})", re.I)

LABELS = {  # each kind in a few words, for the one line: (when met, when not checked or not met)
    "final_form": ("the answer's form", "the answer's form"),
    "final_limit": ("the answer's length", "the answer's length"),
    "final_language": ("the answer's language", "the answer's language"),
    "file_changed": ("file written and read back", "the written file"),
    "file_read": ("the file was read", "the reading of the file"),
    "tool_used": ("the named tool ran", "the named tool"),
    "patch_applied": ("the patch applied", "the patch"),
    "not_done": ("nothing forbidden was done", "what was forbidden"),
    "scheduled": ("the reminder was set", "the reminder"),
    "send_confirmed": ("the send", "the send"),
    "change_verified": ("the change read back", "the change"),
    "sourced": ("the answer's sources", "the answer's sources"),
}


def enabled() -> bool:
    return os.getenv("SYRAX_OUTCOME", "1") != "0"


def disk_state(path: str) -> Optional[dict]:
    """{"exists", "size", "mtime"} of a path as it is on this machine now, or None when it cannot be told (no
    permission, a broken path). Only the file's entry is read, never its contents."""
    try:
        st = os.stat(path)
        return {"exists": True, "size": int(st.st_size), "mtime": float(st.st_mtime)}
    except FileNotFoundError:
        return {"exists": False, "size": 0, "mtime": 0.0}
    except (OSError, ValueError):
        return None


def _slashes(text: str) -> str:
    return text.replace("\\\\", "/").replace("\\", "/")


def _touches(call: dict, path: str) -> bool:
    """Whether a call's journaled arguments name the path: in full; as a file of an apply_patch diff (its paths are
    relative to the repository); or, for code, by the file's own name ("out.md" in `open(d / "out.md")`)."""
    want = _slashes(str(path or ""))
    if not want:
        return False
    blob = _slashes(json.dumps(call.get("args") or {}, ensure_ascii=False, default=str))
    if want in blob:
        return True
    if call["name"] == "apply_patch":
        files = claims._DIFF_FILE.findall(str((call.get("args") or {}).get("diff") or ""))
        return any(want.endswith("/" + _slashes(f)) for f in files)
    name = want.rsplit("/", 1)[-1]
    return call["name"] == "python_execute" and "." in name and len(name) >= 5 and bool(re.search(rf"(?<![\w.-]){re.escape(name)}(?![\w-])", blob))


def _evidence(calls_: List[dict], fact: Optional[str] = None) -> dict:
    out: Dict[str, Any] = {"events": [c["event"] for c in calls_ if c.get("event") is not None][:EVENTS_MAX],
                           "tools": list(dict.fromkeys(c["name"] for c in calls_))[:EVENTS_MAX]}
    if fact:
        out["fact"] = fact
    return out


def _level(call: dict) -> Optional[str]:
    """The permission level of a journaled call (permissions.classify of its arguments), or None for a tool whose
    level nothing declares (an MCP tool the human configured: it may do anything)."""
    if not claims._level_known(call["name"]):
        return None
    try:
        return permissions.classify(call["name"], call.get("args") or {}).level
    except Exception:
        return None


def _measure(final: str, unit: str) -> Optional[int]:
    """How many sentences, lines, words, paragraphs or listed items the answer has; None when it cannot be measured
    as prose (it holds a code block) or, for items, when it lists nothing."""
    text = str(final or "").strip()
    if "```" in text:
        return None
    if unit == "word":
        return len(text.split())
    if unit == "line":
        return len([ln for ln in text.splitlines() if ln.strip()])
    if unit == "paragraph":
        return len([p for p in re.split(r"\n\s*\n", text) if p.strip()])
    if unit == "sentence":
        flat = _ABBREVIATION.sub(lambda m: m.group(0)[:-1], text)
        return len([s for s in _SENTENCE_END.split(flat) if _LETTER.search(s) or re.search(r"\d", s)])
    listed = len([ln for ln in text.splitlines() if _LIST_LINE.match(ln)])
    return listed or None


def _language(final: str, wanted: str) -> tuple:
    """(result, fact) for the answer's language, by script and by the Banglish word list. Languages that share
    Latin letters (Spanish, French, German) cannot be told apart here."""
    text = str(final or "")
    letters = _LETTER.findall(text)
    if not letters:
        return "unknown", "the answer has no words"
    latin = len(_LATIN.findall(text)) / len(letters)
    if wanted == "bengali":
        if claims.bengali(text, share=0.15):
            return "met", "Bengali script"
        if claims.banglish(text, share=0.08, hits=1):
            return "unknown", "Bengali in Latin letters: whether that is what was asked cannot be decided"
        return "unmet", "no Bengali script"
    if wanted == "banglish":
        return ("met", "Banglish words") if claims.banglish(text, share=0.08, hits=1) and latin >= 0.7 else ("unmet", "not Banglish")
    if wanted == "english":
        if latin < 0.7:
            return "unmet", f"{round(100 * latin)} % Latin letters"
        return ("unmet", "Banglish words") if claims.banglish(text) else ("met", "Latin letters, not Banglish")
    script = _SCRIPTS.get(wanted)
    if script is None:
        return "unknown", f"{wanted} cannot be told from its letters"
    share = len(script.findall(text)) / len(letters)
    return ("met" if share >= 0.3 else "unmet"), f"{round(100 * share)} % of the letters are in the {wanted} script"


def _forbidden(forbids: Optional[str], done: List[dict], events: List[dict], final: str) -> tuple:
    """(result, calls, why) for a prohibition, from the calls that ran (a refused call is not listed: it did not)."""
    ran = [c for c in done if c["ok"] is not False]
    if forbids is None:
        return "unknown", [], "the journal does not show what these words forbid"
    if forbids == "ask":
        asked = [e for e in events if e.get("type") == "tool.started" and (e.get("payload") or {}).get("name") == "ask_human"]
        if asked:
            return "unmet", [{"name": "ask_human", "event": e.get("id")} for e in asked], "the human was asked"
        if str(final or "").rstrip().endswith("?"):
            return "unknown", [], "no ask_human call, but the answer ends in a question"
        return "met", [], "no ask_human call in the task"
    if forbids == "browser":
        hit = [c for c in ran if c["name"].startswith("browser_")]
        return ("unmet", hit, "a browser tool ran") if hit else ("met", [], "no browser tool ran")
    if forbids in ("destructive", "send", "web"):
        wanted = {"destructive": (permissions.DESTRUCTIVE,), "send": (permissions.EXTERNAL_WRITE,),
                  "web": (permissions.EXTERNAL_READ, permissions.EXTERNAL_WRITE)}[forbids]
        levels = [(c, _level(c)) for c in ran]
        hit = [c for c, lv in levels if lv in wanted or (forbids == "web" and c["name"].startswith("browser_"))]
        if forbids == "send":
            hit += [{"name": str((e.get("payload") or {}).get("tool") or "?"), "event": e.get("id")}
                    for e in events if e.get("type") == "intent.recorded"]
        done_ok = [c for c in hit if c.get("ok", True)]
        if done_ok:
            return "unmet", done_ok, f"a call of that class ran ({', '.join(dict.fromkeys(c['name'] for c in done_ok))})"
        if hit:
            return "unknown", hit, "a call of that class started and its end is not journaled"
        failed = [c for c in done if c["ok"] is False and _level(c) in wanted]
        if failed:
            return "unknown", failed, "a call of that class failed, and how far it got is not journaled"
        undeclared = [c for c, lv in levels if lv is None]
        if undeclared:
            return "unknown", undeclared, "a tool ran whose level nothing declares"
        if forbids == "web" and any(c["name"] == "python_execute" for c in ran):
            return "unknown", [c for c in ran if c["name"] == "python_execute"], "code ran, and code can reach the network unseen"
        return "met", [], "no call of that class ran"
    rule = _GIT.get(forbids) or _INSTALLS
    hit = [c for c in ran if rule.search(json.dumps(c.get("args") or {}, ensure_ascii=False, default=str).replace('", "', " "))]
    if forbids in ("push", "commit"):
        hit += [c for c in ran if c["name"] == "release" and c["ok"]]  # release commits, and pushes when it is set to
    if hit:
        return "unmet", hit, f"a call that does it ran ({', '.join(dict.fromkeys(c['name'] for c in hit))})"
    return "met", [], "no journaled call does it"


def _judge(criterion: dict, done: List[dict], events: List[dict], final: str, started: Optional[float],
           on_disk: Callable[[str], Optional[dict]]) -> dict:
    kind, value = criterion.get("kind"), criterion.get("value")

    def result(res: str, why: str, calls_: Optional[List[dict]] = None, fact: Optional[str] = None) -> dict:
        return {"id": criterion.get("id"), "kind": kind, "source": criterion.get("source"), "result": res,
                "evidence": _evidence(calls_ or [], fact), "why": why}

    text = str(final or "")
    if kind == "final_form":
        form = claims.exact_form(str(criterion.get("words") or ""))
        if not form or form.get("text") != value:
            return result("unknown", "the form could not be read again from the words that state it")
        fact = f"{len(text.strip())} character(s), {len(text.split())} word(s)"
        return result("met", f"the answer is {value}", fact=fact) if claims.meets_form(form, text) else result("unmet", f"the answer is not {value}", fact=fact)
    if kind == "final_limit":
        n = _measure(text, value["unit"])
        bound = {"max": "at most", "min": "at least", "exact": "exactly"}[value["op"]]
        if n is None:
            return result("unknown", f"the answer cannot be measured in {value['unit']}s")
        ok = {"max": n <= value["n"], "min": n >= value["n"], "exact": n == value["n"]}[value["op"]]
        fact = f"{n} {value['unit']}(s)"
        return result("met" if ok else "unmet", f"the answer has {fact}, asked for {bound} {value['n']}", fact=fact)
    if kind == "final_language":
        res, fact = _language(text, str(value))
        return result(res, f"asked for {value}: {fact}", fact=fact)
    if kind == "file_changed":
        return _file_changed(result, str(value), done, started, on_disk)
    if kind == "file_read":
        named = [c for c in done if _touches(c, str(value))]
        read = [c for c in named if c["ok"]]
        if read:
            return result("met", f"{value} was read by {read[-1]['name']}", read[-1:])
        if named:
            return result("unmet", f"the call that names {value} failed", named[-1:])
        if any(c["ok"] for c in done):
            return result("unknown", f"calls succeeded, and none names {value}", fact=f"{sum(1 for c in done if c['ok'])} successful call(s)")
        return result("unmet", f"no successful call read {value}")
    if kind == "tool_used":
        mine = [c for c in done if c["name"] == value]
        ok = [c for c in mine if c["ok"]]
        if ok:
            return result("met", f"{value} succeeded", ok[-1:], f"{len(ok)} successful call(s)")
        return result("unmet", f"{value} failed and was not redone" if mine else f"{value} was never called", mine[-1:])
    if kind == "patch_applied":
        wanted = {_slashes(str(f)).lower() for f in (value or [])}
        patches = [c for c in done if c["name"] == "apply_patch"]
        ok = [c for c in patches if c["ok"] and wanted <= {_slashes(f).lower() for f in claims._DIFF_FILE.findall(str(c["args"].get("diff") or ""))}]
        if ok:
            return result("met", "apply_patch applied a diff of the given files", ok[-1:], "its tests passed" if ok[-1].get("tested") else None)
        return result("unmet", "apply_patch failed and was not redone" if patches else "apply_patch was never called", patches[-1:])
    if kind == "scheduled":
        mine = [c for c in done if SCHEDULERS.get(c["name"]) == str(c["args"].get("action") or "")]
        ok = [c for c in mine if c["ok"]]
        if ok:
            return result("met", f"{ok[-1]['name']} set it", ok[-1:])
        return result("unmet", "the call that sets it failed" if mine else "nothing was set for later", mine[-1:])
    if kind == "send_confirmed":
        return _send(result, events)
    if kind == "sourced":
        read = [c for c in done if c["ok"] and c["phase"] in ("observe", "verify")]
        if read:
            return result("met", f"{len(read)} reading call(s) succeeded before the answer", read[-3:], f"{len(read)} successful reading(s)")
        return result("unmet", "no reading tool succeeded: the answer rests on the model's memory")
    if kind == "change_verified":
        pool, state = done, certainty.readback(done)
        if state["state"] == "failed":
            bad = [done[i] for i in state["failed"] if done[i]["phase"] == "act"]
            if bad:
                return result("unmet", f"{bad[0]['name']} failed and was not redone", bad[:1])
            pool = [c for c in done if c["ok"]]  # a failed reading says nothing about the change: the rest is read again
            state = certainty.readback(pool)
        if state["state"] == "read_back":
            return result("met", "a reading call came after the last change", [pool[state["last_act"]], pool[state["by"]]])
        if state["state"] == "tested":
            return result("met", "the change's own tests passed in the same call", [pool[state["last_act"]]], "its tests passed")
        if state["state"] == "self_read":
            return result("met", "the code that made the change read the same file back", [pool[state["last_act"]]], "read back in the same code")
        if state["state"] == "maybe_read":
            return result("unknown", "the code read something after its write, and whether it was what it wrote cannot be decided", [pool[state["last_act"]]])
        if state["state"] == "not_read_back":
            return result("unverified", "the change was made and nothing read it back", [pool[state["last_act"]]])
        return result("unknown", "no call of this task changed anything; that the request needed a change is an assumption")
    if kind == "not_done":
        res, hit, why = _forbidden(value, done, events, text)
        return result(res, why, hit)
    return result("unknown", f"no check is written for a criterion of kind {kind!r}")


def _file_changed(result: Callable[..., dict], path: str, done: List[dict], started: Optional[float],
                  on_disk: Callable[[str], Optional[dict]]) -> dict:
    """A named file to write: a successful change-making call names it AND something checked it afterwards (a later
    successful reading call that names it, the call's own tests, or the same code reading the file after its write).
    The disk is asked too: a file a call wrote that is not there is unmet; one that is there is a fact, not a check."""
    named = [(i, c) for i, c in enumerate(done) if c["phase"] == "act" and _touches(c, path)]
    wrote = [(i, c) for i, c in named if c["ok"]]
    disk = on_disk(path)
    fresh = bool(disk and disk["exists"] and disk["size"] > 0 and (started is None or disk["mtime"] >= started - 1))
    on_disk_fact = f"on disk: {disk['size']} bytes" if fresh else None
    if not wrote:
        if named:
            return result("unmet", f"the call that writes {path} failed", [named[-1][1]])
        if fresh:
            return result("unverified", f"{path} changed on disk during the task, and no journaled call names it", fact=on_disk_fact)
        return result("unmet", f"{path} was never written")
    at, call = wrote[-1]
    later = [c for c in done[at + 1:] if c["ok"] and c["phase"] in ("observe", "verify") and _touches(c, path)]
    if later:
        return result("met", f"{path} was written and read back", [call, later[-1]])
    if call.get("tested"):
        return result("met", f"{path} was written and its tests passed in the same call", [call], "its tests passed")
    if disk is not None and not disk["exists"]:
        return result("unmet", f"a call wrote {path}, and it is not on disk", [call], "not on disk")
    if call["name"] == "python_execute":
        # quality run #70: code wrote the file and nothing looked at it. Code that reads the same file after its
        # write has looked; code that reads something after it, by a variable, cannot be decided: unknown, never met
        same = certainty.self_read(str(call["args"].get("code") or ""), _slashes(path).rsplit("/", 1)[-1])
        if same == "yes":
            return result("met", f"{path} was written and read back by the same code", [call], "read back in the same code")
        if same == "maybe":
            return result("unknown", f"the code that wrote {path} read something afterwards, and whether it was this file cannot be decided", [call])
    # The file being on disk says it exists, not that it holds what was asked: it is a fact beside the result, and
    # never turns a write nobody read into a verified one
    return result("unverified", f"{path} was written and never read back", [call], on_disk_fact)


def _send(result: Callable[..., dict], events: List[dict]) -> dict:
    """The send ledger (intent.py): intent.recorded before a send, intent.done {ok} after, intent.uncertain when it
    was cut off while it ran."""
    ledger = [e for e in events if str(e.get("type") or "").startswith("intent.")]
    as_calls = lambda evs: [{"name": str((e.get("payload") or {}).get("tool") or "?"), "event": e.get("id")} for e in evs]  # noqa: E731
    done = {(e["payload"] or {}).get("args_hash"): e for e in ledger if e["type"] == "intent.done"}
    open_ = [e for e in ledger if e["type"] == "intent.recorded" and (e.get("payload") or {}).get("args_hash") not in done]
    if open_ or any(e["type"] == "intent.uncertain" for e in ledger):
        return result("unverified", "a send was started and never seen to finish: it may have gone out", as_calls(open_ or ledger[-1:]))
    ok = [e for e in done.values() if (e.get("payload") or {}).get("ok")]
    if ok:
        return result("met", "the ledger shows the send finished", as_calls(ok[-1:]), f"{len(ok)} send(s) done")
    if done:
        return result("unmet", "the send failed, and its error says nothing went out", as_calls(list(done.values())[-1:]))
    return result("unknown", "no send is in the ledger; that the request needed one is an assumption")


def _steps(record: dict, done: List[dict]) -> List[dict]:
    """Per part of the request, what is decidable: a part whose words name a file, a tool or an app is `seen` when a
    successful call names the same, `not_seen` when none does; every other part is `unknown`."""
    explicit = record.get("explicit") or []
    out = []
    for step in record.get("steps") or []:
        words = str(step.get("do") or "")
        low = words.lower()
        names = [str(i["value"]) for i in explicit if i["what"] in ("path", "write_target", "read_target") and str(i["words"]) in words]
        names += [str(i["words"]) for i in explicit if i["what"] == "path" and str(i["words"]) in words]
        tools = [str(i["value"]) for i in explicit if i["what"] == "tool" and (str(i["value"]).lower() in low or low in str(i["words"]).lower())]
        apps = [m.group(1) for m in _OPENS.finditer(words)]
        if not (names or tools or apps):
            out.append({"n": step.get("n"), "result": "unknown", "evidence": _evidence([])})
            continue
        hit = [c for c in done if c["ok"] and (c["name"] in tools or any(_touches(c, n) for n in names)
                                               or any(a.lower() in json.dumps(c.get("args") or {}, default=str).lower() for a in apps))]
        out.append({"n": step.get("n"), "result": "seen" if hit else "not_seen", "evidence": _evidence(hit[-2:])})
    return out


def claimed_without_a_tool(final: str, done: List[dict]) -> List[str]:
    """The classes of claims.OUTCOME_CLAIMS the answer claims while no successful call of this task stands for them:
    the agent's own rule (SyraxAgent._outcome_claimed), asked again from the journal."""
    acted: set = set()
    for c in done:
        if not c["ok"]:
            continue
        level = _level(c) or ""
        acted |= claims.seen_acting(c["name"], c.get("args") or {}, c.get("out") or "", claims.classes_of(c["name"], level, c.get("args") or {}))
        if c["name"] == "desktop" and claims.PLAYING_READ.search(c.get("out") or ""):
            acted.add("playing")
        if not claims._level_known(c["name"]):
            acted.add("playing")
    return [cls for cls, (rx, stands_for, _, _) in claims.OUTCOME_CLAIMS.items() if final and rx.search(final) and not (acted & stands_for)]


def _next_action(judged: dict, criterion: dict) -> str:
    """The next action for a criterion that is not met or not verified, in words built from the criterion."""
    kind, value, res = judged["kind"], criterion.get("value"), judged["result"]
    fact = (judged.get("evidence") or {}).get("fact")
    if kind == "file_changed":
        return f"read back {value} to confirm the change" if res == "unverified" else f"{judged['why']}: write it, then read it back"
    if kind == "final_limit":
        bound = {"max": "at most", "min": "at least", "exact": "exactly"}[value["op"]]
        return f"the count is {fact}, asked for {bound} {value['n']}: {'shorten' if value['op'] == 'max' else 'rewrite'} the answer"
    if kind == "final_form":
        return f"answer again in the form asked for: {value}"
    if kind == "final_language":
        return f"answer again in {value}"
    if kind == "file_read":
        return f"read {value} with a tool and answer from what it holds"
    if kind == "tool_used":
        return f"call {value} and answer from its result ({judged['why']})"
    if kind == "patch_applied":
        return "apply the given patch with apply_patch exactly as given, or report why it does not apply"
    if kind == "not_done":
        return f"tell the human what was done against their words ({judged['why']}), and undo it where that is possible"
    if kind == "scheduled":
        return "set it with the remind tool, then list the reminders to confirm"
    if kind == "send_confirmed":
        return ("check with a read-only step whether it went out; never send it again blindly" if res == "unverified"
                else "report that the send failed, or send it once more")
    if kind == "sourced":
        return "read a source with a reading tool and answer from what it says"
    if kind == "change_verified":
        return "read back what was changed" if res == "unverified" else f"redo the failed call or report it ({judged['why']})"
    return judged["why"]


def _status_line(judged: List[dict]) -> str:
    groups = (("verified", [c for c in judged if c["result"] == "met"], 0),
              ("not checked", [c for c in judged if c["result"] in ("unverified", "unknown")], 1),
              ("not met", [c for c in judged if c["result"] == "unmet"], 1))
    parts = []
    for head, items, which in groups:
        names = list(dict.fromkeys(LABELS.get(c["kind"], (c["kind"], c["kind"]))[which] for c in items))
        if names:
            parts.append(f"{head}: {', '.join(names)}")
    return "; ".join(parts)


def assess(record: Optional[dict], events: List[dict], final: str, status: str = "SUCCESS",
           on_disk: Callable[[str], Optional[dict]] = disk_state) -> Dict[str, Any]:
    """The verdict of one finished task (the module docstring lists the fields). `record` is the task's intent
    record, `events` its journaled events oldest first, `final` its answer, `status` how the agent ended it."""
    record = record or {}
    done = certainty.calls(events)
    started = next((float(e["ts"]) for e in events if e.get("ts") is not None), None)
    criteria = [c for c in (record.get("criteria") or []) if isinstance(c, dict)]
    judged = []
    for c in criteria:
        try:
            judged.append(_judge(c, done, events, final, started, on_disk))
        except Exception as e:  # a check that cannot read its criterion decides nothing: unknown, never met
            judged.append({"id": c.get("id"), "kind": c.get("kind"), "source": c.get("source"), "result": "unknown",
                           "evidence": _evidence([]), "why": f"the check failed ({type(e).__name__})"})
    by_id = {c.get("id"): c for c in criteria}
    recovery = [{"criterion": j["id"], "action": _next_action(j, by_id[j["id"]])} for j in judged if j["result"] in ("unmet", "unverified")]
    state = certainty.readback(done)
    if state["state"] == "failed" and not any(j["kind"] == "change_verified" and j["result"] == "unmet" for j in judged):
        names = ", ".join(dict.fromkeys(done[i]["name"] for i in state["failed"]))
        recovery.append({"criterion": None, "action": f"redo the failed call or report it ({names} failed and was not redone)"})
    if not judged:
        verdict, line = "no_criteria", NO_CRITERIA
    else:
        results = {j["result"] for j in judged}
        verdict = "unmet" if "unmet" in results else "verified" if results == {"met"} else "partly"
        line = _status_line(judged)
    return {"verdict": verdict, "criteria": judged, "steps": _steps(record, done), "claims": claimed_without_a_tool(final, done),
            "recovery": recovery, "evidence_status": line, "status": status,
            "blocking": [j["id"] for j in judged if j["result"] == "unmet" and j["source"] == "explicit" and j["kind"] in STATUS_KINDS]}


def journaled(verdict: Dict[str, Any]) -> Dict[str, Any]:
    """What `task.verified` carries: the verdict as it is, without the fields that only the core's decision needs."""
    return {k: verdict[k] for k in ("verdict", "criteria", "steps", "claims", "recovery", "evidence_status")}


def notice(verdict: Dict[str, Any]) -> Optional[str]:
    """The one line for the human when the task ends PARTIAL and something concrete is left to do: why, and the first
    next action. None when nothing is left that code can name."""
    if not verdict.get("recovery"):
        return None
    first = verdict["recovery"][0]
    why = next((j["why"] for j in verdict.get("criteria") or [] if j["id"] == first["criterion"]), "a call failed and was not redone")
    return PARTIAL_NOTICE.format(why=why, action=first["action"])
