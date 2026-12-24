"""SYRAX WebSocket server.

Run from the backend directory:
    .venv/bin/python -m syrax.server

Protocol (JSON over ws://HOST:PORT/ws)
  client -> server: task {text, voice?, queue?} (queue: a request made while a task runs waits for it
                    instead of being refused) | queue | queue_cancel {task_id, note?} |
                    answer {text} | stop {reason?} (reason "shutdown": the launcher's restart; the queue is held and
                    `stopped` answers once the task ended) | reset | ping |
                    history {limit?} | task_events {task_id} | resume {task_id, force?, note?} |
                    verifications {limit?} | self_model {section?} |
                    objectives {limit?} | objective_add {goal, reason?, priority?, check?} | briefing {hours?} |
                    brief_check {test_path, test_code, files?, fix_diff?} |
                    brief_add {goal, test_path, test_code, files, fix_diff?, reason?, priority?} (repro.py proves the
                    test fails on a clean HEAD, then files a change_released objective pinned to it) |
                    hunt_add {summary, evidence: [str], module?, tasks?, priority?} (SYRAX hunts the code cause:
                    writes the test and the fix; the judge proves both and files the brief) |
                    objective_update {id, status, note} (a human reopens, drops or closes) | proposals {limit?} |
                    dismiss {task_id, note} (cancel an INTERRUPTED task instead of resuming it) |
                    task_detail {task_id} | replay {since?, until?} | knowledge {query?, limit?} |
                    skills | skill_rollback {name} (the newest kept version back in place, re-verified) |
                    skill_enable {name} (a DISABLED skill re-verified and registered) | presentation | benchmarks {limit?} | experiments {limit?} |
                    quality_run {only?, brain?} | quality_runs {limit?} | compare_brains {a, b, only?} |
                    codebench_run {brains?} | features | feature_promote {id} | startup {enabled?} | task_phases {task_id} | memories | memory_forget {id} |
                    memory_correct {id, text} (the human rewrites one remembered fact in place) | memory_export | voice_set {voice} |
                    presentation_feedback {presentation_id, action?} |
                    autonomy {enabled?} | cycle_now |
                    brains_get | brains_save {providers, order} |
                    brain_models {id, api_key?} | brain_test {id} | vitals
  server -> client: hello {name, tools, interrupted, running, queue, recent} | state | queue {items} |
                    user | think | tool_start | tool_result | ask | final | vitals |
                    task {event} | checkpoint | recovery {event} | verification |
                    history | task_events | verifications | self_model |
                    objectives | autonomy_status | autonomy {event} | objective {event} | cycle {event} |
                    task_detail | replay | knowledge_list | research {event} | knowledge {event} |
                    skills | skill {event} | presentation {event} | presentation_plan |
                    benchmarks | experiments | benchmark {event} | experiment {event} |
                    quality_runs | quality {event} | brief {event: checked|filed|refused, proof?, problems?, objective_id?} |
                    hunt {event: filed|refused, objective_id?, problems?} |
                    reflection {event} | memories {facts} | memory_exported {path, count} |
                    notice | error | pong | stopped {queue_held} | brain | brains | brain_models | brain_test |
                    watch {event: started|stopped|hush, by?, reason?} (watch.py; a task "watch me" / "camera off")

Sessions are observers: the task runs in ``syrax.core`` and continues when the
browser disconnects. Journaled events (think, tool_*, ask, answer, final, brain
failover/answered, task/checkpoint/recovery/verification) are written to the
durable journal first and fanned out to every connected session; ``state``,
``notice``, ``error``, panel replies and the ``user`` echo are direct.
"""

import asyncio
import contextlib
import dataclasses
import json
import os
import re
import time
from pathlib import Path
import uuid
from contextlib import asynccontextmanager
from typing import Optional

import starlette.websockets
import uvicorn
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import Response

from app.logger import logger

from syrax import auth, browser, presence, redact, style, voice, watch
from syrax import brains as brains_mod
from syrax.brains import PROVIDERS, get_router
from syrax import core as core_mod
from syrax.core import get_core
from syrax import permissions
from syrax import startup
from syrax.journal import JournalError, get_journal
from syrax.selfmodel import SECTIONS

redact.install()  # every log line of this process has credential-shaped strings masked (audit 2026-10-25)

VOICE_HINT = (
    "\n\n[Spoken aloud by voice. Answer in one or two short spoken sentences, in the language the human "
    "spoke. No markdown, no lists, no code unless asked.]"
)

HOST = os.getenv("SYRAX_HOST", "127.0.0.1")
PORT = int(os.getenv("SYRAX_PORT", "8765"))
ALLOWED_ORIGINS = {
    o.strip()
    for o in os.getenv(
        "SYRAX_ALLOWED_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000"
    ).split(",")
    if o.strip()
}
# 2026-12-02: the desktop HUD page the core served is gone (owner's call), and with it the core's own origin
# as a trusted page origin: the core serves no page now, the browser UI (frontend/) is the only face.


@asynccontextmanager
async def lifespan(_: FastAPI):
    journal = get_journal()  # opens the durable journal and runs crash recovery
    for r in journal.recovered:
        logger.warning(
            f"recovered interrupted task {r['task_id']} at step {r['last_step']} "
            f"({r['last_stage']}): {r['recovery']['state']}"
        )
    core = get_core()
    for tid in await core.auto_resume():
        logger.warning(f"auto-resumed task {tid}")
    try:
        await core.settle_interrupted()  # the boot policy: what a restart cut is dismissed or kept for a human
    except Exception as e:
        logger.warning(f"boot policy for interrupted tasks failed: {e}")
    try:
        rq = await core.requeue_after_boot()  # human requests that waited across the restart
        if rq["dropped"] or rq["started"]:
            logger.warning(f"queued requests after restart: started {rq['started']}, cancelled as stale {rq['dropped']}")
    except Exception as e:
        logger.warning(f"queue after restart failed: {e}")
    try:  # background tasks live in one process: those a restart cut are journaled as interrupted
        await core.background.settle_after_boot()
    except Exception as e:
        logger.warning(f"background settle after restart failed: {e}")
    from syrax import stallwatch

    # if the event loop ever blocks, the stacks of every thread are kept (live 2026-10-12: two silent stalls)
    watchdog = stallwatch.Watchdog(asyncio.get_running_loop(), journal).start()
    app.state.watchdog = watchdog  # /ready reads when the loop last answered it (audit 2026-12-24)
    from syrax.devloop import install_git_safety

    install_git_safety()  # every git this process starts runs with hooks and fsmonitor off (audit 2026-10-28)
    try:  # the journal's integrity chain (journal.verify_chain): checked at every boot, the result is on record
        # the whole chain: on the live journal it takes about 0.05 s for 7,000 chained events (audit 2026-11-01:
        # a window of 5000 trusted its first row, so an edit there passed)
        check = await asyncio.to_thread(journal.verify_chain)
        await journal.record("integrity.checked", check)
        if not check["ok"]:
            logger.warning(f"journal integrity chain broken at event {check['first_bad']}: {check['reason']}")
            # Audit 2026-11-01 (LIFE-4): a broken chain only reached the log, and SYRAX's own work started as usual on a
            # journal that may have been changed. Now the human hears of it and own work holds until they look:
            # the emergency stop is set (persistent; the human clears it) and an alert is journaled.
            from syrax import estop

            note = f"journal integrity chain broken at event {check['first_bad']}: {check['reason']}"[:300]
            await journal.record("alert.raised", {"kind": "integrity", "detail": note})
            await asyncio.to_thread(estop.set_stop, journal, note, "integrity check at boot")
    except Exception as e:
        logger.warning(f"could not check the journal's integrity chain: {e}")
    if core.autonomy.enabled:
        core.autonomy.start()
        logger.info("autonomy loop started")
    core.usage.start()  # app usage sampler (usage.py); SYRAX_APP_USAGE=0 keeps it off
    release_check = None
    try:  # this process runs SYRAX's own last release: record it as running (release.live), once
        from syrax.journal import BACKEND_ROOT as _BACKEND, _git_head

        head = await asyncio.to_thread(_git_head, _BACKEND.parent)
        await core.note_running_release(head)
        # F12 (audit 2026-11-01): a quick runtime check of that release (imports, /health; no brain), once per commit,
        # in the background; a failure reverts it through the release path (releasecheck.py)
        from syrax import releasecheck

        release_check = asyncio.create_task(releasecheck.after_boot(
            journal, head, lambda: core.autonomy.level, reviewer=getattr(core.devloop, "reviewer", None)))
    except Exception as e:
        logger.warning(f"could not check the running release: {e}")
    try:  # who SYRAX is: a changed persona or principles is on record (core.note_identity)
        await core.note_identity()
    except Exception as e:
        logger.warning(f"could not check SYRAX's identity: {e}")
    voice.load_voice(journal)  # the voice the human picked in the UI last time
    from syrax import reminders

    # reminders fire from SYRAX's own loop (journaled; the UI shows and speaks them). 2026-11-25: a routine with a
    # task starts it unattended through reminders.start_routine_task (kind autonomous, never conversation).
    reminder_loop = asyncio.create_task(reminders.loop(
        journal, reminders.desktop_notify, start_task=lambda instruction: reminders.start_routine_task(core, instruction)))
    from syrax import alerts

    alert_loop = asyncio.create_task(alerts.loop(journal))  # spoken warnings when the machine is in trouble
    from syrax import housekeeping

    # Audit 2026-12-24: the daily backup and the journal's pruning ran only inside an autonomy cycle with no open
    # objective, so with autonomy off, the emergency stop on or an objective always open there was never a backup.
    # They have a loop of their own now, whatever autonomy does (SYRAX_HOUSEKEEPING=0 keeps it off).
    housekeeping_loop = asyncio.create_task(housekeeping.loop(core)) if housekeeping.enabled() else None
    from syrax import proactive

    checkin_loop = asyncio.create_task(proactive.loop(journal))  # speaks up when it has something useful
    logger.info(f"SYRAX online at ws://{HOST}:{PORT}/ws")
    # Warm the local ear in the background so the first voice command is fast.
    warm = asyncio.create_task(asyncio.to_thread(_warm_whisper))
    phone_server = phone_task = None
    try:  # the phone page (phone.py): watch and emergency stop only, off until the owner turns it on
        from syrax import phone

        phone_server = phone.server(get_core, emergency_stop)
        if phone_server is not None:
            phone_task = asyncio.create_task(phone_server.serve())
            logger.info(f"SYRAX phone page on http://{phone_server.config.host}:{phone_server.config.port}/ (python syrax.py --phone show)")
    except Exception as e:
        logger.warning(f"phone page did not start: {e}")
    telegram_bridge = None
    try:  # the owner's Telegram bot (telegram.py): only when its token is in the secrets folder
        from syrax import telegram

        if telegram.enabled():
            telegram_bridge = asyncio.create_task(telegram.run(PORT, journal))
    except Exception as e:
        logger.warning(f"telegram bridge not started: {e}")
    yield
    if phone_server is not None:
        phone_server.should_exit = True
        with contextlib.suppress(Exception):
            await asyncio.wait_for(phone_task, 5)
    watchdog.stop()
    app.state.watchdog = None
    if housekeeping_loop is not None:
        housekeeping_loop.cancel()
    if release_check is not None:  # a check cut by the shutdown runs again at the next boot (its attempt count)
        release_check.cancel()
    if telegram_bridge is not None:
        telegram_bridge.cancel()
    reminder_loop.cancel()
    alert_loop.cancel()
    checkin_loop.cancel()
    warm.cancel()
    with contextlib.suppress(Exception):  # watch mode (watch.py) never outlives the server: the camera is let go
        await watch.stop(by="system", reason="shutdown")
    await core.shutdown()
    browser.shutdown()
    journal.close()


def _warm_whisper() -> None:
    if os.getenv("SYRAX_DISABLE_WHISPER_WARMUP"):
        return
    try:
        voice.local_whisper.load()
    except Exception as e:
        logger.error(f"Whisper warm-up failed: {e}")


# Audit 2026-12-24: FastAPI's own pages (/docs, /redoc, /openapi.json) were served to anyone on the machine with no
# token; nothing of SYRAX reads them, so they are off (the phone page's app already had them off).
app = FastAPI(title="SYRAX", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
# Audit 2026-12-15: a request must name this machine as its host. A page on another name that resolves to 127.0.0.1
# (DNS rebinding) is refused before any handler, HTTP and websocket alike; the Origin and token rules stay as they are.
# With SYRAX_HOST set to a LAN address the operator opened it on purpose: SYRAX_ALLOWED_HOSTS names the hosts then.
_HOSTS = [h.strip() for h in os.getenv("SYRAX_ALLOWED_HOSTS", "").split(",") if h.strip()] or (
    ["localhost", "127.0.0.1", "[::1]", "testserver"] if HOST in ("127.0.0.1", "localhost", "::1") else ["*"])
app.add_middleware(TrustedHostMiddleware, allowed_hosts=_HOSTS)
app.add_middleware(
    CORSMiddleware,
    allow_origins=sorted(ALLOWED_ORIGINS),
    allow_methods=["GET", "POST"],
    # Audit 2026-12-24: the UI sends the token on every HTTP request (auth.py), so its preflight must allow the header
    allow_headers=["content-type", auth.HEADER],
)


def _check_auth(request: Request) -> None:
    """Every HTTP route except /health and /ready starts here (audit 2026-12-24, auth.py): the token is required
    whatever the Origin says (401), and a foreign Origin is refused even with it (403)."""
    result = auth.decide(request.headers.get("origin"), ALLOWED_ORIGINS,
                         auth.presented(request.headers.raw, request.query_params.get(auth.QUERY)))
    if result != auth.OK:
        raise HTTPException(status_code=auth.HTTP_STATUS[result], detail=auth.DETAIL[result])


def _ws_allowed(ws: WebSocket) -> tuple:
    """(ok, which refusal): "" when allowed, else auth.ORIGIN_REFUSED or auth.TOKEN_REFUSED."""
    result = auth.decide(ws.headers.get("origin"), ALLOWED_ORIGINS, auth.presented(ws.headers.raw, ws.query_params.get(auth.QUERY)))
    return result == auth.OK, "" if result == auth.OK else result


async def _ws_admit(ws: WebSocket, what: str) -> bool:
    """Accept an authenticated websocket; refuse any other before a single message is read or sent.
    A foreign Origin is refused at the handshake (HTTP 403). A missing or wrong token is accepted and closed at once
    with auth.CLOSE_UNAUTHORIZED: a browser cannot read the status of a refused handshake, and the UI must tell
    "this browser is not paired" from "the core is not running" (audit 2026-12-24)."""
    ok, result = _ws_allowed(ws)
    if ok:
        await ws.accept()
        return True
    if result == auth.ORIGIN_REFUSED:
        logger.warning(f"Rejected {what}: origin {str(ws.headers.get('origin'))[:120]!r} not allowed")
        await ws.close(code=1008)
        return False
    logger.warning(f"Rejected {what}: no valid token")
    await ws.accept()
    await ws.close(code=auth.CLOSE_UNAUTHORIZED, reason=auth.CLOSE_REASON)
    return False


@app.get("/token")
async def token_gone():
    """Audit 2026-12-24: this route handed the token to any request whose Origin header named the UI, and any local
    process can write that header. Nothing serves the token now; the launcher reads its file and gives it to the
    owner's browser (`python syrax.py --open`). The route stays, answering 410 for everyone, so an old UI build or a
    script that still asks is told what changed instead of getting a bare 404."""
    raise HTTPException(status_code=410, detail="the token is not served over HTTP: run `python syrax.py --open` "
                                                "to pair this browser, or `python syrax.py --token` for a script")


@app.post("/stt")
async def stt(request: Request):
    _check_auth(request)
    audio = await request.body()
    if len(audio) > voice.MAX_AUDIO_BYTES:
        raise HTTPException(status_code=413, detail="audio too long")
    groq_key = get_router().store.key("groq") or None
    try:
        # gate=name (the local wake word): read here first, online only once the name was heard (voice.transcribe)
        return await voice.transcribe(audio, groq_key, gate=request.query_params.get("gate") == "name")
    except Exception as e:
        logger.exception("STT failed")
        raise HTTPException(status_code=500, detail=f"speech recognition failed: {str(e)[:200]}")


UPLOAD_MAX_BYTES = 50 * 1024 * 1024


def upload_dir() -> Path:
    from app.config import config

    return Path(config.workspace_root) / "uploads"


@app.post("/upload")
async def upload(request: Request, name: str = ""):
    """A file the human dropped on the UI, saved in the workspace for SYRAX to work on
    (feature catalog: file_processor). Same origin rule as the voice endpoints."""
    _check_auth(request)
    data = await request.body()
    if not data:
        raise HTTPException(status_code=400, detail="empty file")
    if len(data) > UPLOAD_MAX_BYTES:
        raise HTTPException(status_code=413, detail=f"files up to {UPLOAD_MAX_BYTES // (1024 * 1024)} MB")
    safe = re.sub(r"[^\w.\- ]", "_", Path(str(name or "")).name).strip(" .")[:120] or "file"
    dest = upload_dir() / f"{time.strftime('%Y%m%d-%H%M%S')}-{safe}"
    await asyncio.to_thread(lambda: (dest.parent.mkdir(parents=True, exist_ok=True), dest.write_bytes(data)))
    await get_journal().record("file.uploaded", {"path": str(dest), "bytes": len(data), "name": safe})
    return {"path": str(dest), "bytes": len(data)}


@app.post("/tts")
async def tts(request: Request):
    _check_auth(request)
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="json body with 'text' required")
    text = str((body or {}).get("text") or "")[:4000]
    started = asyncio.get_running_loop().time()
    try:
        audio = await voice.synthesize(text)
    except Exception as e:
        logger.warning(f"TTS failed: {e}")
        raise HTTPException(status_code=502, detail="tts unavailable")
    ms = int((asyncio.get_running_loop().time() - started) * 1000)
    logger.info(f"TTS {len(audio)} bytes in {ms}ms: {text[:60]!r}")
    return Response(content=audio, media_type=voice.media_type(audio))


@app.get("/voice")
async def voice_status(request: Request):
    _check_auth(request)  # which ear and voice this machine runs is internal state (audit 2026-10-25)
    return {
        "tts_voice": voice.TTS_VOICE,
        "stt": "groq" if get_router().store.key("groq") else f"whisper-{voice.local_whisper.size}",
        "whisper": voice.local_whisper.status,
    }


# /self needs the token for every section (audit 2026-12-24). Until then ten "story" sections were open to anyone on
# the machine. What they return, read against selfmodel.py:
#   goals        the text of the owner's objectives, the lessons and the running task
#   behavior     the recent, failed and interrupted tasks with the goal the owner typed
#   weaknesses   sentences that quote a task's goal
#   proposals    what SYRAX proposed after the owner's tasks
#   identity     the absolute paths of this checkout and of the journal (the owner's user name is in them)
#   memory       counts only (by status, kind and type), but of what is remembered about the owner
#   performance, capabilities, brains   measures of this installation: timings, which tools and skills, which providers
#   changes      commit subjects: public for a pushed commit, but commits that exist only in this checkout are named too
# Only the last four hold no text of the owner's, and nothing reads them without a token (the UI reads the self-model
# over the websocket, `self_model`; probe.py and a local script send the token). So there is one rule and no list of
# exceptions: a list is how `goals` came to be open. SELF_OPEN_SECTIONS stays, empty, so a test can pin that it is.
SELF_OPEN_SECTIONS: frozenset = frozenset()


@app.get("/self")
async def self_model(request: Request, section: str = "summary"):
    """Read-only self-model (evidence-based). ?section=summary|identity|structure|runtime|behavior|capabilities|weaknesses|all"""
    if section not in SELF_OPEN_SECTIONS:  # an unknown section too: who may ask is settled before what exists
        _check_auth(request)
    try:
        return await asyncio.to_thread(get_core().selfmodel.snapshot, section)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


async def emergency_stop(core, note: str = "", who: str = "operator", session: Optional[str] = None, origin: Optional[str] = None) -> None:
    """Set the emergency stop (syrax.estop), stop the autonomy loop and cancel what runs now. The ws `estop` message
    and the phone page (phone.py) both come here, so a stop means the same wherever it is pressed."""
    from syrax import estop

    # the running task is named first: stopping the autonomy loop cancels its task, and afterwards nothing would say
    # the emergency stop ended it (live 2026-10-29: the record said only "aborted by human")
    running = core.current if core.busy else None
    if running is not None:
        await core.journal.record("task.stop_requested", {"session": session, "origin": origin, "reason": "emergency stop"},
                                  task_id=running.task_id)
    await asyncio.to_thread(estop.set_stop, core.journal, note, who)
    await watch.stop(by="estop", reason="emergency stop")  # 2026-12-01: an emergency stop closes the camera too
    await core.autonomy.stop()
    if running is not None and core.busy:
        await core.cancel()
    # the background lane (background.py) stops too: an emergency stop means nothing of SYRAX keeps working
    background = getattr(core, "background", None)
    if background is not None:
        await background.cancel_all("emergency stop")
    await core.broadcast({"type": "autonomy_status", **await asyncio.to_thread(core.autonomy.status)})


# Readiness (audit 2026-12-24). /health answered "online" whatever the state, and the launcher, the known-good mark and
# the release check read it as "SYRAX works". /health stays what it is, liveness: the process answers. /ready checks:
#   journal  open, owned by this process and writable (a write of one `meta` key; never an event row)
#   core     the core object exists; its agent is built on the first task, so "not built yet" is stated, not a failure
#   loop     the stall watchdog (stallwatch.py) had its last answer from the event loop recently. A loop that is
#            stalled right now cannot answer this request at all: the caller's own time limit is that check
#   brains   at least one brain is switched on, has its key and is not resting after a failure
#   estop    the emergency stop, reported only: a stopped SYRAX still answers its owner
# Two answers, on purpose. `ready` = journal, core and loop: SYRAX can serve its UI and record what happens. A fresh
# install has no brain, and the owner pastes the keys in the UI, so a missing brain must not keep the launcher from
# opening it. `can_work` = ready and a brain that can take a call now. The status is 200 when `ready`, else 503.
# No auth and nothing private: booleans, counts and short reason codes only.
READY_CHECK_TIMEOUT_S = 2.0  # each check that touches the disk, run off the event loop
READY_PROBE_KEY = "ready_probe"  # the meta key the write probe sets (the time of the last probe)


def _ready_core() -> dict:
    core = core_mod._core  # never built from here: a probe must not start the core
    if core is None:
        return {"ok": False, "reason": "missing"}
    return {"ok": True, "agent": "built" if getattr(core, "agent", None) is not None else "not built yet",
            "busy": bool(getattr(core, "busy", False))}


def _ready_loop() -> dict:
    dog = getattr(app.state, "watchdog", None)
    if dog is None:  # no lifespan (a test client without one): nothing measures the loop, and it is answering now
        return {"ok": True, "watched": False}
    lag = round(max(0.0, time.monotonic() - dog.last_answer), 1)
    # the watchdog asks every check_s; three missed answers in a row is a loop that is held for long stretches
    stalled = dog.stalled_since is not None or lag > 3 * dog.check_s
    return {"ok": not stalled, "watched": True, "lag_s": lag, **({"reason": "stalled"} if stalled else {})}


def _ready_brains() -> dict:
    try:
        providers = get_router().describe()["providers"]
    except Exception as e:
        return {"ok": False, "reason": "unavailable", "error": type(e).__name__}
    n = {k: sum(1 for p in providers if p["status"] == k) for k in ("ready", "cooldown")}
    reason = None if n["ready"] else ("all_cooling" if n["cooldown"] else "none_configured")
    return {"ok": reason is None, "ready": n["ready"], "cooldown": n["cooldown"], **({"reason": reason} if reason else {})}


def _journal_state() -> dict:
    """Memory only: the journal this process holds is open, its own and not read-only."""
    from syrax import journal as journal_mod

    j = journal_mod._journal
    if j is None:
        return {"ok": False, "reason": "closed"}
    if getattr(j, "read_only", False) or not getattr(j, "_owner", False):
        return {"ok": False, "reason": "read_only"}
    return {"ok": True}


def _probe_journal() -> tuple:
    """Blocking (a thread runs it): the write probe, then the emergency stop's state from the same journal."""
    from syrax import estop

    journal = get_journal()
    state = _journal_state()
    if state["ok"]:
        journal.set_meta(READY_PROBE_KEY, str(int(time.time())))
        state["writable"] = True
    return state, estop.active(journal)


def _readiness(checks: dict) -> dict:
    reasons = [f"{name}:{c.get('reason') or 'failed'}" for name, c in checks.items() if c.get("ok") is False]
    ready = all(checks[k]["ok"] for k in ("journal", "core", "loop"))
    return {"ready": ready, "can_work": ready and bool(checks["brains"]["ok"]), "checks": checks, "reasons": reasons}


@app.get("/ready")
async def ready():
    stopped = None
    try:
        journal, stopped = await asyncio.wait_for(asyncio.to_thread(_probe_journal), READY_CHECK_TIMEOUT_S)
    except asyncio.TimeoutError:
        journal = {"ok": False, "reason": "timeout"}
    except Exception as e:  # a full disk, a locked or broken file: the class is named, never the path or the text
        logger.warning(f"/ready: the journal write probe failed: {type(e).__name__}: {e}")
        journal = {"ok": False, "reason": "not_writable", "error": type(e).__name__}
    out = _readiness({"journal": journal, "core": _ready_core(), "loop": _ready_loop(), "brains": _ready_brains(),
                      "estop": {"active": stopped}})
    return out if out["ready"] else Response(json.dumps(out), status_code=503, media_type="application/json")


@app.get("/health")
async def health():
    router = get_router()
    from syrax import attention

    # 2026-12-01: whether the human is at the computer, as the proactive loop last saw it (memory only, no I/O)
    # Audit 2026-12-24: `ready` is the memory-only part of /ready (no write probe, no emergency stop: both read the
    # disk), so this stays cheap; `status` stays "online" (liveness: the process answers), as its readers expect.
    summary = _readiness({"journal": _journal_state(), "core": _ready_core(), "loop": _ready_loop(), "brains": _ready_brains()})
    return {"name": "SYRAX", "status": "online", "brain": router.active, "attention": attention.last(),
            "ready": {k: summary[k] for k in ("ready", "can_work", "reasons")}}


# Jobs that belong to the core, not to the browser tab that asked for them
# (quality runs, brain comparisons, a forced cycle). Closing a session must not
# kill them: the UI observes, the core keeps working.
DETACHED: set = set()
QUALITY_RUNS: set = set()  # the running quality runs (a stop cancels them)


# A human objective needs a machine-verifiable check (owner's decision,
# 2026-10-10): task_success, which only asks whether the task said SUCCESS, is
# no longer accepted. Each kind names the field it needs.
OBJECTIVE_CHECKS = {
    "skill_verified": "name", "tool_verified": "tool", "knowledge_stored": "topic",
    "change_released": None, "file_present": "path", "file_absent": "path", "quality_case_passes": "case",
}


def objective_check_problem(check: Optional[dict]) -> Optional[str]:
    if not check:
        return "a check is required, one of " + ", ".join(OBJECTIVE_CHECKS)
    kind = check.get("kind")
    if kind not in OBJECTIVE_CHECKS:
        return "kind must be one of " + ", ".join(OBJECTIVE_CHECKS)
    field = OBJECTIVE_CHECKS[kind]
    if field and not str(check.get(field) or "").strip():
        return f"{kind} needs {field!r}"
    if kind in ("file_present", "file_absent"):
        from syrax.autonomy import check_path
        if check_path(check.get("path")) is None:
            return "path must be inside the repository (or backend/workspace)"
    if kind == "change_released" and "files" in check:
        files = check.get("files")
        if not isinstance(files, list) or not files or not all(isinstance(f, str) and f and not f.startswith(("/", "\\")) and ":" not in f
                                                                and ".." not in f.replace("\\", "/").split("/") for f in files):
            return "files must be a non-empty list of repository-relative paths"
    return None


class Session:
    """One WebSocket connection: observes the core, routes commands to it."""

    def __init__(self, ws: WebSocket, probe: bool = False, authenticated: Optional[str] = None):
        self.ws = ws
        # Audit 2026-12-24: how this connection proved itself ("token"), None when it did not. The endpoint refuses
        # an unauthenticated socket before a Session exists; boot() and handle() check again, so a later path that
        # builds a Session without that step still cannot act (the action boundary, not only the door).
        self.authenticated = authenticated
        self.probe = probe  # syrax.probe checking the service: the human's briefing is not for it
        self.id = uuid.uuid4().hex[:12]
        self.core = get_core()
        self.closed = False
        self._lock = asyncio.Lock()
        self.aux: set = set()

    def spawn(self, coro, detached: bool = False) -> None:
        """Run slow side jobs off the receive loop. Session jobs (model lists,
        brain tests) die with the session; detached jobs outlive it."""
        t = asyncio.create_task(coro)
        owner = DETACHED if detached else self.aux
        owner.add(t)
        t.add_done_callback(owner.discard)

    async def send(self, event: dict) -> None:
        if self.closed:
            return
        async with self._lock:
            try:
                await self.ws.send_json(event)
            except Exception:
                self.closed = True

    async def refuse(self) -> None:
        await self.send({"type": "error", "code": "unauthorized", "message": "This connection is not authenticated."})

    async def boot(self) -> None:
        if not getattr(self, "authenticated", None):  # no hello, no state, no subscription to the core's events
            await self.refuse()
            return
        await self.send({"type": "state", "state": "booting"})
        agent = await self.core.ensure_agent()
        snap = self.core.snapshot()
        self.core.subscribe(self.send)
        await self.send(
            {
                "type": "hello",
                "name": "SYRAX",
                "tools": sorted(agent.available_tools.tool_map.keys()),
                "tool_levels": permissions.levels_for(agent.available_tools.tool_map.keys()),
                "interrupted": snap["interrupted"],
                "running": snap["running"],
                "queue": snap["queue"],
                "recent": snap["recent"],
                "autonomy": await asyncio.to_thread(self.core.autonomy.status),
                "startup": startup.status(),
                "voice": {"current": voice.current_voice(get_journal()), "voices": voice.VOICES},
                "presentation": snap["presentation"],
                "presence": snap["presence"],
                "background": snap.get("background", []),
                "watch": watch.status(),  # the UI's "camera on" badge after a reconnect
            }
        )
        await self.send({"type": "brains", **get_router().describe()})
        if not self.probe:
            await self._daily_briefing()
        if snap["running"]:
            # Reconnect while a task runs: replay what happened so far, then the live state.
            tid = snap["running"]["task_id"]
            events = await asyncio.to_thread(get_journal().events, tid)
            await self.send({"type": "task_events", "task_id": tid, "events": events})
        # Audit 2026-11-01 (I-04): the last state came from the snapshot taken before the hello, the briefing and the
        # replay; a task that ended (or began) meanwhile left the UI showing busy (or idle) until the next change.
        # The state now is what is sent last.
        live = getattr(self.core, "state", None) or {}
        await self.send({"type": "state", **(live if self.core.busy and live.get("state") else {"state": "idle"})})

    async def _watch_command(self, want: Optional[str], by: str) -> None:
        if want == "off":
            if not await watch.stop(by=by, reason="human command"):
                await self.send({"type": "notice", "text": "The camera is not watching."})
            return
        from syrax import estop

        if await asyncio.to_thread(estop.active, self.core.journal):
            await self.send({"type": "notice", "text": "Emergency stop is on: watch mode stays off."})
            return
        try:
            st = await watch.start(self.core.journal, by=by)
        except watch.WatchError as e:
            await self.send({"type": "notice", "text": f"Watch mode is off: {e}."})
            return
        await self.send({"type": "notice", "text": f"Camera on: watching for a face, movement and a palm over the lens "
                                                   f"(hush). Nothing is saved. Off by itself after {st['max_s'] / 60:g} "
                                                   "min; say \"camera off\" to stop."})

    async def handle(self, msg: dict) -> None:
        kind = msg.get("type")
        if kind == "ping":  # the one message that needs no authentication: it reads and changes nothing
            await self.send({"type": "pong"})
            return
        # every other message type, known or not, before anything is read or built; a Session made around the
        # constructor has no such attribute and is refused like any other unauthenticated one
        if not getattr(self, "authenticated", None):
            await self.refuse()
            return
        text = str(msg.get("text") or "").strip()
        journal = get_journal()

        if kind == "vitals":
            # live readings for the UI's gauges (2026-11-03, the JARVIS theme): CPU load, memory, disk, temperatures
            from syrax import resources

            await self.send({"type": "vitals", **await asyncio.to_thread(resources.snapshot)})
        elif kind == "task" and presence.parse_command(text):
            # "hide" / "show" / "go minimal": a visibility change, never a task, allowed while one runs
            visibility = presence.parse_command(text)
            await self.core.presence.set(visibility, by="voice" if msg.get("voice") else "text")
            # Audit 2026-11-01 (I-05): the web UI does not show the visibility, so the command looked ignored. The
            # desktop HUD that acted on it was removed 2026-12-02; the level is still kept and journaled.
            await self.send({"type": "notice", "text": f"Visibility: {visibility}. (\"{text[:60]}\" is a visibility "
                                                       "command, it is not a task; the browser UI has no hidden or minimal view.)"})
        elif kind == "task" and style.parse_command(text):
            # plan item 157 (2026-12-01): "reset style" restarts the adapted reply style's evidence; never a task
            await asyncio.to_thread(style.reset, journal)
            await self.send({"type": "notice", "text": "Reply style reset: it adapts again from your next messages "
                                                       "(SYRAX_STYLE_ADAPT=0 turns adapting off)."})
        elif kind == "task" and watch.parse_command(text):
            # 2026-12-01 (plan 204): "watch me" / "camera off" turn watch mode on or off: a command of the human,
            # never a task and never a tool, so SYRAX's own work cannot open the camera this way
            await self._watch_command(watch.parse_command(text), by="voice" if msg.get("voice") else "text")
        elif kind == "presence":
            try:
                await self.core.presence.set(str(msg.get("visibility") or ""), by=str(msg.get("by") or "ui")[:20])
            except ValueError as e:
                await self.send({"type": "notice", "text": str(e)})
        elif kind == "task":
            if not text:
                return
            queue = bool(msg.get("queue")) or self.core.finishing()  # answered, cleaning up: wait for it, never refuse
            if self.core.busy and not queue:
                await self.send(
                    {"type": "notice", "text": "Already executing. Stop it first."}
                )
                return
            await self.core.broadcast({"type": "user", "text": text, "voice": bool(msg.get("voice"))})
            request = text + VOICE_HINT if msg.get("voice") else text
            try:
                # 2026-12-15: the time, volume, media, lock, an app: done on this machine, no brain call (instant.py)
                started = await self.core.instant(text, self.id)
                if started is None:
                    started = await self.core.submit(request, said=text, session_id=self.id, queue=queue)
            except RuntimeError as e:
                await self.send({"type": "error", "message": str(e)})
                return
            if started and msg.get("voice"):
                # plan item 157 (2026-12-01): the stored goal is the words without VOICE_HINT, so this marks the request
                # as spoken; syrax.style reads it (live talk is known by its "live-" session already)
                try:
                    await journal.record("task.voice", {"via": "ws"}, task_id=started)
                except JournalError:
                    pass
            if started is None:  # another task started while this one waited
                await self.send({"type": "notice", "text": "Already executing. Stop it first."})
                return
            waiting = next((q for q in self.core.queued() if q["task_id"] == started), None)
            if waiting is not None:
                await self.send({"type": "notice", "text": f"Queued (position {waiting['position']}): it runs when the current task ends.",
                                 "action": {"label": "REMOVE", "msg": {"type": "queue_cancel", "task_id": started}}})
        elif kind == "background":
            # Idea from Mark-LVII, 2026-11-26: the background lane from the UI (start | status | finish | cancel | steer);
            # it never waits on the running task, so it is answered while SYRAX works
            # 2026-11-26: the UI's Background panel also reads a saved report (action "report", ws only: the chat's
            # tool has no such action) and lists the tasks with quiet=true (no notice, the panel is the answer)
            from syrax.background import BackgroundError, run_command

            if str(msg.get("action") or "").lower() == "report":
                bid = str(msg.get("id") or "")
                try:
                    text = await asyncio.to_thread(self.core.background.report_text, bid)
                except BackgroundError as e:
                    await self.send({"type": "background", "event": "report", "id": bid, "error": str(e)})
                    return
                await self.send({"type": "background", "event": "report", "id": bid, "text": text})
                return
            res = await run_command(self.core.background, msg, origin=f"ws session {self.id}")
            if res.error or not msg.get("quiet"):
                await self.send({"type": "notice", "text": res.error or str(res.output)[:600]})
            await self.send({"type": "background", "event": "status", "items": self.core.background.status()})
        elif kind == "queue":
            await self.send({"type": "queue", "items": self.core.queued()})
        elif kind == "queue_cancel":
            tid = str(msg.get("task_id") or "")
            note = str(msg.get("note") or "removed by human")[:200]
            if not await self.core.cancel_queued(tid, note=note):
                await self.send({"type": "notice", "text": "No such queued request."})
        elif kind == "answer":
            if not await self.core.answer(text, session_id=self.id):
                await self.send({"type": "notice", "text": "No pending question."})
        elif kind == "stop":
            # Live 2026-10-03: an autonomous release was "aborted by human" and
            # nothing said who sent the stop. Journal where it came from.
            reason = str(msg.get("reason") or "")[:200]
            shutdown = reason == "shutdown"  # the launcher stopping SYRAX for a restart (syrax.py _cancel_running_task)
            if shutdown:
                # review 2026-10-27: the task's cleanup started the next queued request just before the kill, and
                # that request came back INTERRUPTED instead of PENDING; the queue waits for the next process
                self.core.hold_queue()
            running = self.core.current
            if running is not None and self.core.busy:
                await self.core.journal.record("task.stop_requested", {
                    "session": self.id, "origin": self.ws.headers.get("origin"),
                    "client": self.ws.headers.get("user-agent", "")[:120], "reason": reason,
                }, task_id=running.task_id)
            # Live 2026-12-15: a stop during a quality run ended the case in hand and the run went on to the next
            # one (60 more cases, every brain out of quota); only a restart ended it. A stop ends the run too.
            for run in list(QUALITY_RUNS):
                run.cancel()
            # Audit 2026-12-24: the launcher's stop ended the task as "aborted by human" and the ledger counted a human
            # stop nobody made. It carries its own reason and class (core.SHUTDOWN_REASON, "shutdown") now.
            await (self.core.cancel(core_mod.SHUTDOWN_REASON) if shutdown else self.core.cancel())
            if shutdown:  # the launcher kills the process once the task has ended, not before
                await asyncio.shield(self.core.wait())
                await self.send({"type": "stopped", "queue_held": self.core.queue_held()})
        elif kind == "reset":
            await self.core.reset()
            # Audit 2026-12-24: this said "Memory wiped.", but a reset clears the conversation only (core.reset);
            # what SYRAX remembers about its owner (the knowledge rows, memory.py) is kept, and the notice says so.
            await self.send({"type": "notice", "text": "Conversation cleared. What I remember about you is kept."})
        elif kind == "history":
            limit = _limit(msg.get("limit"), 20)
            tasks = await asyncio.to_thread(journal.tasks, limit)
            await self.send({"type": "history", "tasks": tasks})
        elif kind == "task_phases":
            from syrax import phases

            tid = str(msg.get("task_id") or "")
            events = await asyncio.to_thread(journal.events, tid, 5000)
            await self.send({"type": "task_phases", "task_id": tid, "phases": phases.path(events)})
        elif kind == "task_events":
            tid = str(msg.get("task_id") or "")
            events = await asyncio.to_thread(journal.events, tid)
            await self.send({"type": "task_events", "task_id": tid, "events": events})
        elif kind == "quality_run":
            if self.core.busy:
                await self.send({"type": "notice", "text": "Already executing. Stop it first."})
                return
            only = msg.get("only") if isinstance(msg.get("only"), list) else None
            run = asyncio.create_task(self._quality(only, str(msg.get("brain") or "") or None))
            for owner in (DETACHED, QUALITY_RUNS):  # detached: it outlives the session; a stop ends it (below)
                owner.add(run)
                run.add_done_callback(owner.discard)
        elif kind == "compare_brains":
            if self.core.busy:
                await self.send({"type": "notice", "text": "Already executing. Stop it first."})
                return
            a, b = str(msg.get("a") or ""), str(msg.get("b") or "")
            only = msg.get("only") if isinstance(msg.get("only"), list) else None
            self.spawn(self._compare_brains(a, b, only), detached=True)
        elif kind == "memories":
            from syrax.memory import get_memory

            await self.send({"type": "memories", "facts": await asyncio.to_thread(get_memory().facts)})
        elif kind == "memory_forget":
            # the human removes one remembered fact from the memory panel (by its id)
            from syrax.memory import get_memory

            fid = str(msg.get("id") or "").strip()
            gone = await asyncio.to_thread(get_memory().forget, fid) if fid.isdigit() else []
            await self.send({"type": "notice", "text": f"Forgot: {gone[0]}" if gone else f"No remembered fact {fid!r}."})
            await self.send({"type": "memories", "facts": await asyncio.to_thread(get_memory().facts)})
        elif kind == "memory_correct":
            # the human rewrites one remembered fact in place (memory panel EDIT); the old text stays in the journal
            from syrax.memory import CorrectRefused, get_memory

            fid, text = str(msg.get("id") or "").strip(), str(msg.get("text") or "")
            try:
                fact = await asyncio.to_thread(get_memory().correct, fid, text)
            except CorrectRefused as e:
                await self.send({"type": "notice", "text": str(e)})
            else:
                await self.send({"type": "notice", "text": f"Corrected: {fact['text']}"})
            await self.send({"type": "memories", "facts": await asyncio.to_thread(get_memory().facts)})
        elif kind == "memory_export":
            # one JSON file with every fact (provenance included) and the conclusion/web knowledge, credential-masked
            from syrax.memory import get_memory

            try:
                out = await asyncio.to_thread(get_memory().export)
            except Exception as e:  # a full disk or a locked journal: say so, never pretend a file exists
                await self.send({"type": "notice", "text": f"Memory export failed: {e}"})
            else:
                await self.send({"type": "memory_exported", "path": out["path"], "count": out["count"]})
        elif kind == "voice_set":
            try:
                await asyncio.to_thread(voice.set_voice, journal, str(msg.get("voice") or ""))
            except ValueError as e:
                await self.send({"type": "notice", "text": str(e)})
                return
            await self.send({"type": "voice_status", "current": voice.current_voice(journal), "voices": voice.VOICES})
        elif kind == "startup":
            # the human's switch: does SYRAX start at the next login (never stops this run)
            if "enabled" in msg:
                try:
                    st = await asyncio.to_thread(startup.set_enabled, bool(msg.get("enabled")))
                except (RuntimeError, OSError) as e:
                    await self.send({"type": "notice", "text": f"start with Windows: {e}"})
                    return
                await journal.record("startup.toggled", {"enabled": st["enabled"], "how": st["how"]})
            await self.send({"type": "startup_status", **startup.status()})
        elif kind == "features":
            from syrax import catalog

            taken = {o.get("key"): o for o in await asyncio.to_thread(journal.objectives, 500)}
            rows = [{**dataclasses.asdict(f), "objective": (taken.get(catalog.objective_key(f)) or {}).get("id"),
                     "objective_status": (taken.get(catalog.objective_key(f)) or {}).get("status")} for f in catalog.CATALOG]
            await self.send({"type": "features", "features": rows, "counts": catalog.counts()})
        elif kind == "feature_promote":
            from syrax import catalog

            try:
                row = await journal.run(catalog.promote, journal, str(msg.get("id") or ""), "human")
            except (KeyError, ValueError) as e:
                await self.send({"type": "notice", "text": f"feature_promote: {e}"})
                return
            text = "already an objective" if row.get("duplicate") else f"objective #{row.get('id')} created"
            await self.send({"type": "notice", "text": f"feature {msg.get('id')}: {text}"})
        elif kind == "codebench_run":
            if self.core.busy:
                await self.send({"type": "notice", "text": "Already executing. Stop it first."})
                return
            brains = [str(b) for b in msg.get("brains")] if isinstance(msg.get("brains"), list) else None
            self.spawn(self._codebench(brains), detached=True)
        elif kind == "presentation_feedback":
            pid = str(msg.get("presentation_id") or "")
            if not await self.core.presentation.feedback(pid, str(msg.get("action") or "dismiss")):
                await self.send({"type": "notice", "text": "That element is no longer shown."})
        elif kind == "briefing":
            from syrax import briefing

            hours = max(1, min(int(msg.get("hours") or 24), 24 * 14))
            text = await asyncio.to_thread(briefing.compose, journal, time.time() - hours * 3600)
            await self.send({"type": "briefing", "text": text})
        elif kind == "proposals":
            await self.send({"type": "proposals", "proposals": await asyncio.to_thread(self.core.selfmodel.proposals, _limit(msg.get("limit"), 10))})
        elif kind == "quality_runs":
            await self.send({"type": "quality_runs", "runs": await asyncio.to_thread(journal.quality_runs, _limit(msg.get("limit"), 10))})
        elif kind == "benchmarks":
            await self.send({"type": "benchmarks", "benchmarks": await asyncio.to_thread(journal.benchmarks, _limit(msg.get("limit"), 20))})
        elif kind == "experiments":
            await self.send({"type": "experiments", "experiments": await asyncio.to_thread(journal.experiments, _limit(msg.get("limit"), 20))})
        elif kind == "presentation":
            await self.core.presentation.expire()
            await self.send({"type": "presentation_plan", **self.core.presentation.plan()})
        elif kind == "skills":
            await self.send({"type": "skills", "skills": await asyncio.to_thread(self.core.skills.list)})
        elif kind in ("skill_rollback", "skill_enable"):
            # the human's two skill switches (MindPanel ROLLBACK / ENABLE; no agent tool does either): the newest kept
            # version goes back into place, or a DISABLED skill is turned on; both go through the normal verify path
            name = str(msg.get("name") or "").strip()
            try:
                row = await (self.core.skills.rollback(name) if kind == "skill_rollback" else self.core.skills.enable(name))
            except (ValueError, JournalError) as e:
                await self.send({"type": "notice", "text": f"{kind}: {e}"})
            else:
                what = "rolled back to" if kind == "skill_rollback" else "enabled as"
                await self.send({"type": "notice", "text": f"skill `{name}` {what} code v{row.get('code_version')}: {row['status']}"})
            await self.send({"type": "skills", "skills": await asyncio.to_thread(self.core.skills.list)})
        elif kind == "knowledge":
            query = str(msg.get("query") or "").strip()
            limit = _limit(msg.get("limit"), 50)
            rows = await asyncio.to_thread(
                (lambda: journal.knowledge_search(query, limit, count_use=False)) if query  # looking is not using (audit 2026-12-24)
                 else (lambda: journal.knowledge_recent(limit))
            )
            await self.send({"type": "knowledge_list", "query": query, "knowledge": rows})
        elif kind == "task_detail":
            tid = str(msg.get("task_id") or "")
            detail = await asyncio.to_thread(journal.task_detail, tid)
            if detail is None:
                await self.send({"type": "notice", "text": f"Unknown task {tid}."})
            else:
                await self.send({"type": "task_detail", "task_id": tid, **detail})
        elif kind == "replay":
            try:
                since = float(msg.get("since") or (time.time() - 86400))
                until = float(msg["until"]) if msg.get("until") is not None else None
            except (TypeError, ValueError):
                since, until = time.time() - 86400, None
            # audit 2026-12-24: a day with more events than the limit now shows its newest ones, and says it was cut
            events, cut = await asyncio.to_thread(journal.events_between_cut, since, until)
            await self.send({"type": "replay", "since": since, "until": until, "events": events, "truncated": cut})
        elif kind == "verifications":
            limit = _limit(msg.get("limit"), 20)
            rows = await asyncio.to_thread(journal.verifications, limit)
            await self.send({"type": "verifications", "verifications": rows})
        elif kind == "self_model":
            section = str(msg.get("section") or "summary")
            try:
                snap = await asyncio.to_thread(self.core.selfmodel.snapshot, section)
                await self.send({"type": "self_model", "section": section, **snap})
            except ValueError as e:
                await self.send({"type": "error", "message": str(e)})
        elif kind == "objectives":
            limit = _limit(msg.get("limit"), 50)
            rows = await asyncio.to_thread(journal.objectives, limit)
            # EVOLUTION_PLAN 13: when each plan step was first proven, and whether the plan stopped moving (plan.milestones)
            from syrax import plan

            def with_milestones():
                for o in rows:
                    if o.get("status") in ("OPEN", "ACTIVE", "BLOCKED"):
                        try:
                            m = plan.milestones_of(journal, o)
                        except Exception:
                            m = None
                        if m:
                            o["milestones"] = m
                return rows

            rows = await asyncio.to_thread(with_milestones)
            await self.send({"type": "objectives", "objectives": rows})
        elif kind == "objective_add":
            goal = str(msg.get("goal") or "").strip()
            if not goal:
                await self.send({"type": "notice", "text": "Objective needs a goal."})
                return
            try:
                priority = max(1, min(int(msg.get("priority") or 3), 9))
            except (TypeError, ValueError):
                priority = 3
            check = msg.get("check") if isinstance(msg.get("check"), dict) else None
            problem = objective_check_problem(check)
            if problem:
                await self.send({"type": "notice", "text": f"objective_add check: {problem}"})
                return
            await journal.run(journal.add_objective_sync, goal, str(msg.get("reason") or "") or None, priority, "human", check)
        elif kind == "objective_update":
            # The human's override, e.g. reopening an objective that closed on
            # evidence SYRAX fabricated (2026-10-01). Always journaled with a note.
            status = str(msg.get("status") or "").upper()
            note = str(msg.get("note") or "").strip()
            try:
                oid = int(msg.get("id"))
            except (TypeError, ValueError):
                oid = 0
            if status not in ("OPEN", "DONE", "BLOCKED", "DROPPED") or not oid or not note:
                await self.send({"type": "notice", "text": "objective_update needs id, status (OPEN/DONE/BLOCKED/DROPPED) and a note."})
                return
            try:
                current = (await asyncio.to_thread(journal.objective, oid)) or {}
                if current.get("status") == "DONE" and status == "OPEN":
                    await journal.run(journal.reopen_objective_sync, oid, f"human: {note}")
                else:
                    await journal.update_objective(oid, status=status, note=f"human: {note}")
            except JournalError as e:
                await self.send({"type": "notice", "text": str(e)})
        elif kind == "hunt_add":
            from syrax import repro

            evidence = msg.get("evidence") if isinstance(msg.get("evidence"), list) else [msg.get("evidence")]
            tasks = msg.get("tasks") if isinstance(msg.get("tasks"), list) else []
            try:
                priority = int(msg.get("priority") or 1)
            except (TypeError, ValueError):
                priority = 1
            row, problems = await journal.run(repro.human_hunt, journal, str(msg.get("summary") or ""), evidence,
                                              str(msg.get("module") or "") or None, tasks, priority)
            if problems:
                await self.send({"type": "hunt", "event": "refused", "problems": problems})
            else:
                await self.send({"type": "hunt", "event": "filed", "objective_id": row["id"]})
        elif kind in ("brief_check", "brief_add"):
            if self.core.busy or getattr(getattr(self.core, "quality", None), "running", False):
                await self.send({"type": "notice", "text": "A brief is proved while SYRAX is idle: try again when the task ends."})
                return
            self.spawn(self._brief(msg, file=kind == "brief_add"), detached=True)
        elif kind == "estop":
            # The operator's emergency stop (syrax.estop): persistent, survives restarts, blocks the autonomy loop,
            # forced cycles and every self-started task; on, it also stops whatever runs now. Only a human sets or
            # clears it: SYRAX's own code may neither write the journal nor drive this socket (guard.py, auth.py).
            from syrax import estop

            note = str(msg.get("note") or "")[:300]
            who = f"ws session {self.id} ({self.ws.headers.get('origin') or 'no origin'})"
            if msg.get("on", True):
                await emergency_stop(self.core, note, who, session=self.id, origin=self.ws.headers.get("origin"))
            else:
                await asyncio.to_thread(estop.clear_stop, self.core.journal, note, who)  # autonomy stays as it was set
                if self.core.autonomy.enabled:
                    self.core.autonomy.start()
            await self.core.broadcast({"type": "autonomy_status", **await asyncio.to_thread(self.core.autonomy.status)})
        elif kind == "autonomy_level":
            # the operator's ceiling for SYRAX's own work (1 observe/research ... 5 continuous); only a human sets it:
            # own code may neither write the journal nor drive this socket
            try:
                level = int(msg.get("level"))
            except (TypeError, ValueError):
                await self.send({"type": "notice", "text": "autonomy_level needs a level from 1 to 5."})
                return
            who = f"ws session {self.id} ({self.ws.headers.get('origin') or 'no origin'})"
            await asyncio.to_thread(self.core.autonomy.set_level, level, who)
            await self.core.broadcast({"type": "autonomy_status", **await asyncio.to_thread(self.core.autonomy.status)})
        elif kind == "autonomy":
            if "enabled" in msg:
                on = bool(msg.get("enabled"))
                who = (f"ws session {self.id} ({self.ws.headers.get('origin') or 'no origin'}; "
                       f"{self.ws.headers.get('user-agent', '')[:60]})")
                await self.core.autonomy.set_enabled_async(on, who)
                if on and not self.core.autonomy.enabled:  # the emergency stop holds it off
                    await self.send({"type": "notice", "text": "The emergency stop is on: clear it before turning autonomy on."})
                elif on:
                    self.core.autonomy.start()
                else:
                    await self.core.autonomy.stop()
            await self.send({"type": "autonomy_status", **await asyncio.to_thread(self.core.autonomy.status)})
        elif kind == "cycle_now":
            from syrax import estop

            if await asyncio.to_thread(estop.active, self.core.journal):
                await self.send({"type": "notice", "text": "The emergency stop is on: no cycle runs until it is cleared."})
                return
            if self.core.busy:
                await self.send({"type": "notice", "text": "Already executing. Stop it first."})
                return
            self.spawn(self._cycle(), detached=True)
        elif kind == "dismiss":
            # An interrupted task whose in-flight operation is UNCERTAIN waits for
            # a person: resume it, or dismiss it here (journaled as cancelled).
            tid = str(msg.get("task_id") or "")
            note = str(msg.get("note") or "").strip()
            task = journal.task(tid) if tid else None
            if not task or task.get("status") != "INTERRUPTED" or not note:
                await self.send({"type": "notice", "text": "dismiss needs the task_id of an INTERRUPTED task and a note."})
                return
            await journal.record("task.cancelled", {"error": f"dismissed by human: {note}"}, task_id=tid)
            for o in await asyncio.to_thread(journal.objectives, 500, ["OPEN", "ACTIVE", "BLOCKED"]):
                if o.get("key") == f"uncertain-task:{tid}":
                    await journal.update_objective(o["id"], status="DROPPED", note=f"human dismissed task {tid}: {note}")
        elif kind == "resume":
            tid = str(msg.get("task_id") or "")
            try:
                # force + note: the human's word for a task whose last operation is UNCERTAIN (core.resume)
                problem = await self.core.resume(tid, session_id=self.id, force=bool(msg.get("force")),
                                                 note=str(msg.get("note") or "").strip())
            except JournalError as e:
                problem = str(e)
            if problem:
                await self.send({"type": "notice", "text": problem})
        elif kind in ("android_status", "android_pair", "android_connect", "android_find", "android_disconnect"):
            # the ANDROID panel (2026-11-04): link the human's phone over adb; the pairing code is typed by the human
            self.spawn(self._android(kind, msg))
        elif kind == "camera_frame":
            from syrax import camera

            camera.hud_frame(str(msg.get("id") or ""), str(msg.get("data") or ""))
        elif kind == "brains_get":
            await self.send({"type": "brains", **get_router().describe()})
        elif kind == "brains_save":
            router = get_router()
            router.update(msg.get("providers") or {}, msg.get("order"),
                          self_change_brain=msg["self_change_brain"] if "self_change_brain" in msg else brains_mod._UNSET)
            await self.send({"type": "brains", **router.describe()})
        elif kind == "brain_models":
            pid = str(msg.get("id") or "")
            if pid in PROVIDERS:
                key = msg.get("api_key")
                self.spawn(self._models(pid, str(key).strip() if key else None))
        elif kind == "brain_test":
            pid = str(msg.get("id") or "")
            if pid in PROVIDERS:
                self.spawn(self._test(pid))
        else:
            await self.send({"type": "error", "message": f"Unknown message: {kind}"})

    async def _android(self, kind: str, msg: dict) -> None:
        from syrax import android

        message, ok = "", True
        try:
            if kind == "android_pair":
                message = await android.pair(msg.get("host"), msg.get("port"), str(msg.get("code") or ""))
            elif kind == "android_connect":
                message = await android.connect(msg.get("host"), msg.get("port"))
            elif kind == "android_find":
                message = await android.discover()
            elif kind == "android_disconnect":
                message = await android.disconnect()
        except android.PhoneError as e:
            message, ok = str(e), False
        if kind != "android_status":
            await get_journal().record("android." + kind.removeprefix("android_"), {"ok": ok, "message": message})
        await self.send({"type": "android", **await android.status(), "result": message, "ok": ok})

    async def _compare_brains(self, a: str, b: str, only) -> None:
        from syrax.experiments import render as render_exp

        try:
            row = await self.core.quality.compare_brains(a, b, only=only)
        except JournalError as e:
            await self.send({"type": "notice", "text": str(e)})
            return
        await self.core.broadcast({"type": "notice", "text": render_exp(row)})

    async def _codebench(self, brains) -> None:
        from syrax import codebench

        try:
            res = await codebench.run_all(self.core, brains=brains)
        except JournalError as e:
            await self.send({"type": "notice", "text": str(e)})
            return
        await self.core.broadcast({"type": "notice", "text": f"CODE BENCHMARK · {codebench.summary(res)}"})

    async def _brief(self, msg: dict, file: bool) -> None:
        """The human's brief, proved by repro.py: the test must fail on a clean tree of HEAD (and, with a fix diff,
        pass after it) before the change_released objective pinned to it is filed."""
        from syrax import repro
        from syrax.devloop import REPO_ROOT

        test_rel = str(msg.get("test_path") or "").strip()
        code = str(msg.get("test_code") or "")
        files = [str(f) for f in (msg.get("files") or []) if isinstance(f, str) and f.strip()]
        fix = str(msg.get("fix_diff") or "") or None
        goal = str(msg.get("goal") or "").strip()
        if file and (not goal or not files):
            await self.send({"type": "brief", "event": "refused", "problems": ["brief_add needs a goal and the files it changes"]})
            return
        try:
            base = await asyncio.to_thread(repro.resolve, REPO_ROOT, "HEAD")
            problems = await asyncio.to_thread(repro.screen, test_rel, code, files, REPO_ROOT, base)
            if fix:
                problems += await asyncio.to_thread(repro.phantom_paths, fix, REPO_ROOT, base)
            if problems:
                await self.send({"type": "brief", "event": "refused", "problems": problems})
                return
            await self.send({"type": "notice", "text": f"Proving {test_rel} on {base[:7]}..."})
            proof = await asyncio.to_thread(repro.prove, REPO_ROOT, test_rel, code, fix, base)
        except Exception as e:  # a proof that cannot run is not a verdict
            await self.send({"type": "brief", "event": "refused", "problems": [f"the proof could not run: {e}"]})
            return
        ok = proof.get("verdict") in (repro.ACCEPT_WITH_FIX if fix else repro.ACCEPT_WITHOUT_FIX)
        if not file or not ok:
            await self.send({"type": "brief", "event": "checked" if ok else "refused", "proof": repro.compact(proof)})
            return
        try:
            priority = max(1, min(int(msg.get("priority") or 1), 9))
        except (TypeError, ValueError):
            priority = 1
        journal = self.core.journal
        row = await journal.run(repro.file_brief, journal, goal, str(msg.get("reason") or "") or None, test_rel, code, files,
                                proof, priority)
        if row is None:
            await self.send({"type": "brief", "event": "refused", "proof": repro.compact(proof),
                             "problems": ["this test was filed before (same sha256)"]})
            return
        await self.send({"type": "brief", "event": "filed", "objective_id": row["id"], "proof": repro.compact(proof)})

    async def _quality(self, only, brain=None) -> None:
        from syrax.quality import format_report

        try:
            row = await self.core.quality.run(only=only, brain=brain)
        except JournalError as e:
            await self.send({"type": "notice", "text": str(e)})
            return
        await self.core.broadcast({"type": "notice", "text": format_report(row)})

    async def _daily_briefing(self) -> None:
        """Once a day, the first session that opens gets what SYRAX did,
        learned and proposes, composed from the journal (no model call)."""
        from syrax import briefing

        journal = self.core.journal
        try:
            if not await asyncio.to_thread(briefing.due, journal):
                return
            last = float(journal.get_meta(briefing.META_KEY) or 0) or None
            text = await asyncio.to_thread(briefing.compose, journal, last)
            await asyncio.to_thread(briefing.mark_shown, journal)
        except Exception as e:  # a briefing must never break a session
            logger.warning(f"daily briefing failed: {e}")
            return
        await self.send({"type": "briefing", "text": text})
        try:
            await self.core.presentation.show("card", "daily briefing", {"title": "Daily briefing", "text": text},
                                              attention="focus", ttl_s=900, slot="briefing")
        except Exception as e:
            logger.warning(f"briefing card failed: {e}")

    async def _cycle(self) -> None:
        rep = await self.core.autonomy.run_once(force=True)
        await self.core.broadcast({"type": "autonomy_status", **await asyncio.to_thread(self.core.autonomy.status)})
        if rep.outcome != "RAN":
            await self.send({"type": "notice", "text": f"Cycle {rep.outcome.lower()}: {rep.reason}"})

    async def _models(self, pid: str, key: Optional[str]) -> None:
        router = get_router()
        try:
            models = await router.list_models(pid, key)
            await self.send({"type": "brain_models", "id": pid, "models": models})
        except Exception as e:
            await self.send(
                {"type": "brain_models", "id": pid, "models": [], "error": router._reason(e)}
            )

    async def _test(self, pid: str) -> None:
        router = get_router()
        result = await router.test(pid)
        await self.send({"type": "brain_test", **result})
        await self.send({"type": "brains", **router.describe()})

    async def close(self) -> None:
        """Detach. The running task, if any, keeps going in the core."""
        self.core.unsubscribe(self.send)
        for t in list(self.aux):
            t.cancel()
        self.closed = True


def _limit(value, default: int) -> int:
    try:
        return max(1, min(int(value or default), 200))
    except (TypeError, ValueError):
        return default


def _explain(e: Exception) -> str:
    cause = e.__cause__ or e
    text = str(cause) or cause.__class__.__name__
    if "api_key" in text.lower() or "401" in text or "authentication" in text.lower():
        return "LLM authentication failed. Check api_key in backend/config/config.toml."
    return text[:500]


# Live 2026-10-22 18:07: a client connected while the core was still building its agent (~14 s after a start) and
# left before boot ended; Session.send swallowed the failed sends, the loop then read the socket, and starlette 1.x
# raised WebSocketDisconnected, a RuntimeError and not a WebSocketDisconnect: a full "SYRAX session error"
# traceback in the human's console for a client that had simply gone.
CLIENT_GONE = tuple(c for c in (WebSocketDisconnect, getattr(starlette.websockets, "WebSocketDisconnected", None)) if c)


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    if not await _ws_admit(ws, "WebSocket"):
        return
    session = Session(ws, probe=ws.query_params.get("probe") == "1", authenticated="token")
    try:
        await session.boot()
        while not session.closed:  # a send that failed means the client is gone
            raw = await ws.receive_text()
            try:
                msg = json.loads(raw)
            except ValueError:
                await session.send({"type": "error", "message": "Malformed message ignored."})
                continue
            if not isinstance(msg, dict):
                continue
            try:
                await session.handle(msg)
            except Exception as e:  # one bad command must not kill the session
                logger.exception("SYRAX command failed")
                await session.send({"type": "error", "message": _explain(e)})
    except CLIENT_GONE:
        pass
    except Exception as e:
        logger.exception("SYRAX session error")
        await session.send({"type": "error", "message": _explain(e)})
    finally:
        await session.close()


@app.websocket("/live")
async def live_endpoint(ws: WebSocket):
    """Live talk (syrax/live.py): the microphone to Gemini Live and its voice back. Same rule as /ws."""
    if not await _ws_admit(ws, "live WebSocket"):
        return
    from syrax import brains, live

    await live.serve(ws, get_core(), brains.get_router().store.key("gemini"))


def main() -> None:
    # 2026-12-01: the keys and tokens move once from backend/config to the secrets folder (syrax.paths), before the
    # first one is read (the lifespan reads them; importing this module only names their paths). Names only are logged.
    from syrax import paths

    try:
        moved = paths.migrate()
        if moved["kept_both"] or moved["failed"]:
            logger.warning(f"secrets migration: left in backend/config: {', '.join(moved['kept_both'] + moved['failed'])}")
    except OSError as e:
        logger.error(f"secrets migration failed ({type(e).__name__}); the secrets folder is {paths.secrets_dir()}")
    uvicorn.run(app, host=HOST, port=PORT, log_level="warning")


if __name__ == "__main__":
    main()
