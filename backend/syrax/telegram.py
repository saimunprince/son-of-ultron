"""SYRAX on Telegram (2026-12-15): the owner writes to a bot, SYRAX works, the answer comes back.

Why. SYRAX could be reached from the browser UI and the phone page on the same WiFi only. A Telegram bot reaches the
owner anywhere without opening a port: this process asks Telegram for new messages (long polling), nothing listens.

Who may command. One chat only, the owner's. The bot token lives in the secrets folder (`telegram.token`, written by
the owner; SYRAX never writes or prints it) and the owner's chat id beside it (`telegram.chat`, a number). Until
`telegram.chat` exists the bot is unpaired: it runs nothing and answers any private message with that chat's id, which
the owner then puts in the file. A message from any other chat, a group, or a bot is answered "not authorised" and
journaled, never run. What the owner writes is a request of kind `conversation`, with the same permissions and asks
as one typed in the UI: an ask is sent to the chat and the next message is its answer.

How. The bridge is a client of SYRAX's own WebSocket (the same protocol the UI speaks), authenticated with the UI
token, so nothing in the core changes. Commands: /stop (stop the running task), /status, /help. Answers are masked
(redact) and cut into Telegram's 4,096-character messages. `SYRAX_TELEGRAM=0` switches the bridge off.

Voice notes (2026-12-15). A voice note from the owner is downloaded (at most MAX_VOICE_S seconds and
MAX_VOICE_BYTES), turned into words by the same speech recognition the UI's microphone uses (voice.transcribe: Groq
with a key, the local Whisper without), and run as a spoken request; the chat is first told what was heard, so a
misheard request is seen before its answer. The answer comes back as text and as a voice note (voice.synthesize;
an OGG/Opus voice note when ffmpeg is installed, else an audio file). Two limits on purpose: a question SYRAX asks
("Delete 12 files?") is answered in writing only, since a misheard "yes" is not consent, and commands (/stop) are
text. Idea from OpenUltron (Apache-2.0); this code is SYRAX's own.

Only standard dependencies (httpx, websockets). The Telegram API and the WebSocket are injectable for tests."""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any, Awaitable, Callable, List, Optional

from app.logger import logger
from syrax import paths, redact

TOKEN_NAME = "telegram.token"
CHAT_NAME = "telegram.chat"
API = "https://api.telegram.org/bot{token}/{method}"
FILE = "https://api.telegram.org/file/bot{token}/{path}"
POLL_S = 30
MAX_MESSAGE = 4000
HELP = ("I am SYRAX. Write what you want done. /stop stops the running task, /status says what I am doing.")
UNPAIRED = ("This bot is not paired yet. Your chat id is {chat}. To pair, put that number in the file telegram.chat "
            "in SYRAX's secrets folder and restart SYRAX.")
NOT_AUTHORISED = "Not authorised."
MAX_VOICE_S = 180
MAX_VOICE_BYTES = 8 * 1024 * 1024
VOICE_OFF = "Voice notes are not available here; write it instead."
VOICE_LONG = f"That voice note is too long (at most {MAX_VOICE_S // 60} minutes); say it shorter or write it."
VOICE_UNCLEAR = "I could not make out any words in that voice note."
VOICE_FAILED = "I could not listen to that voice note ({why}). Write it instead."
ASK_IN_WRITING = "I asked you a question: please answer it in writing, so a misheard word is never taken as your yes."
MAX_SPOKEN_CHARS = 900  # a longer answer comes as text only


def enabled() -> bool:
    return os.getenv("SYRAX_TELEGRAM", "1") != "0" and paths.secret_file(TOKEN_NAME).is_file()


def read_token() -> str:
    t = paths.secret_file(TOKEN_NAME).read_text(encoding="utf-8").strip()
    redact.register(t)  # masked by value wherever it would be logged or journaled
    return t


def owner_chat() -> Optional[int]:
    try:
        return int(paths.secret_file(CHAT_NAME).read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def pieces(text: str, size: int = MAX_MESSAGE) -> List[str]:
    """`text` in messages Telegram accepts, cut at a line end where one is near."""
    text = (text or "").strip() or "(empty answer)"
    out = []
    while len(text) > size:
        cut = text.rfind("\n", size // 2, size)
        cut = cut if cut > 0 else size
        out.append(text[:cut])
        text = text[cut:].lstrip("\n")
    out.append(text)
    return out


class Bridge:
    """One owner chat <-> one SYRAX session. `api(method, params)` calls Telegram; `send(event)` writes to SYRAX's
    WebSocket; `on_event(event)` is fed every event SYRAX sends."""

    def __init__(self, api: Callable[[str, dict], Awaitable[Any]], send: Callable[[dict], Awaitable[None]],
                 owner: Optional[int], journal: Any = None,
                 fetch: Optional[Callable[[str], Awaitable[bytes]]] = None,
                 hear: Optional[Callable[[bytes], Awaitable[str]]] = None,
                 speak: Optional[Callable[[int, str], Awaitable[None]]] = None):
        self.api, self.send, self.owner, self.journal = api, send, owner, journal
        # voice notes: fetch(file_id) downloads one, hear(audio) gives its words, speak(chat, text) sends a spoken answer
        self.fetch, self.hear, self.speak = fetch, hear, speak
        self.spoken: List[bool] = []  # one entry per request in work, oldest first: did it come as a voice note
        self.waiting = 0          # requests sent from the chat whose answer has not come back
        self.asked = False        # SYRAX asked a question; the chat's next message is the answer

    async def say(self, chat: int, text: str) -> None:
        for part in pieces(redact.mask(text)):
            await self.api("sendMessage", {"chat_id": chat, "text": part, "disable_web_page_preview": True})

    async def on_update(self, update: dict) -> None:
        msg = update.get("message") or {}
        chat = (msg.get("chat") or {})
        sender = msg.get("from") or {}
        text = str(msg.get("text") or "").strip()
        note = msg.get("voice") if isinstance(msg.get("voice"), dict) else None
        chat_id = chat.get("id")
        if chat_id is None or not (text or note):
            return
        private = chat.get("type") == "private" and not sender.get("is_bot")
        if self.owner is None:
            if private:
                await self.say(chat_id, UNPAIRED.format(chat=chat_id))
            return
        if chat_id != self.owner or not private:
            await self._refused(chat_id, chat.get("type"))
            return
        by_voice = False
        if not text:  # a voice note, from the owner's private chat (checked above)
            if self.asked:
                await self.say(chat_id, ASK_IN_WRITING)
                return
            text = await self._heard(chat_id, note)
            if not text:
                return
            by_voice = True
        low = text.lower()
        if by_voice:
            pass  # spoken words are a request, never a command
        elif low in ("/start", "/help"):
            await self.say(chat_id, HELP)
            return
        elif low == "/stop":
            await self.send({"type": "stop", "reason": "stopped from Telegram"})
            await self.say(chat_id, "Stop sent.")
            return
        elif low == "/status":
            await self.say(chat_id, f"{self.waiting} request(s) of yours in work." + (" I am waiting for your answer." if self.asked else ""))
            return
        elif self.asked:
            self.asked = False
            await self.send({"type": "answer", "text": text})
            return
        self.waiting += 1
        self.spoken.append(by_voice)
        await self.send({"type": "task", "text": text, "queue": True, **({"voice": True} if by_voice else {})})

    async def _heard(self, chat_id: int, note: dict) -> str:
        """The words of the owner's voice note, after telling the chat what was heard; "" when there are none."""
        if self.fetch is None or self.hear is None:
            await self.say(chat_id, VOICE_OFF)
            return ""
        try:
            too_long = int(note.get("duration") or 0) > MAX_VOICE_S or int(note.get("file_size") or 0) > MAX_VOICE_BYTES
        except (TypeError, ValueError):
            too_long = True
        if too_long or not note.get("file_id"):
            await self.say(chat_id, VOICE_LONG)
            return ""
        try:
            audio = await self.fetch(str(note["file_id"]))
            if len(audio) > MAX_VOICE_BYTES:
                await self.say(chat_id, VOICE_LONG)
                return ""
            text = " ".join(str(await self.hear(audio) or "").split())
        except Exception as e:
            await self.say(chat_id, VOICE_FAILED.format(why=redact.mask(str(e))[:120] or type(e).__name__))
            return ""
        if not text:
            await self.say(chat_id, VOICE_UNCLEAR)
            return ""
        await self.say(chat_id, f"Heard: {text}")
        return text

    async def _refused(self, chat_id: Any, kind: Any) -> None:
        if self.journal is not None:
            try:
                await self.journal.record("telegram.refused", {"chat": chat_id, "chat_type": kind})
            except Exception:
                pass
        try:
            await self.say(chat_id, NOT_AUTHORISED)
        except Exception:
            pass

    async def on_event(self, e: dict) -> None:
        """An event from SYRAX: what belongs to the chat's own requests goes to the chat."""
        if self.owner is None or self.waiting <= 0:
            return
        t = e.get("type")
        if t == "final":
            text = str(e.get("text") or "")
            await self.say(self.owner, text)
            if self.spoken and self.spoken[0] and self.speak is not None and 0 < len(text) <= MAX_SPOKEN_CHARS:
                try:
                    await self.speak(self.owner, redact.mask(text))
                except Exception as err:  # the text already went out: a voice that failed costs nothing
                    logger.warning(f"telegram: the spoken answer was not sent: {redact.mask(str(err))[:200]}")
        elif t == "ask":
            self.asked = True
            await self.say(self.owner, f"I need your answer: {e.get('question') or e.get('text') or ''}")
        elif t == "notice" and str(e.get("text") or "").startswith("Queued"):
            await self.say(self.owner, str(e.get("text")))
        elif t == "task" and e.get("event") in ("completed", "failed", "cancelled", "blocked"):
            self.waiting = max(0, self.waiting - 1)
            if self.spoken:
                self.spoken.pop(0)
            self.asked = False
            if e.get("event") != "completed":
                await self.say(self.owner, f"The task ended {e.get('event')}: {str(e.get('error') or e.get('status') or '')[:300]}")


async def convert(audio: bytes, *out_args: str) -> Optional[bytes]:
    """`audio` through ffmpeg into the format `out_args` name; None when ffmpeg is not installed or fails."""
    import shutil

    exe = shutil.which("ffmpeg")
    if not exe or not audio:
        return None
    try:
        proc = await asyncio.create_subprocess_exec(
            exe, "-hide_banner", "-loglevel", "error", "-i", "pipe:0", *out_args, "pipe:1",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        out, _ = await asyncio.wait_for(proc.communicate(audio), 60)
    except (OSError, asyncio.TimeoutError):
        return None
    return out if proc.returncode == 0 and out else None


async def words_of(audio: bytes) -> str:
    """A voice note's words: 16 kHz mono WAV when ffmpeg can make it (Telegram sends OGG/Opus), then voice.transcribe."""
    from syrax import voice
    from syrax.brains import get_router

    wav = await convert(audio, "-ac", "1", "-ar", "16000", "-f", "wav")
    try:
        key = get_router().store.key("groq") or None
    except Exception:
        key = None
    return str((await voice.transcribe(wav or audio, key)).get("text") or "")


async def voice_note(text: str) -> tuple:
    """The answer as audio: (method, field, file name, bytes, media type) for Telegram; a real voice note needs OGG/Opus."""
    from syrax import voice

    audio = await voice.synthesize(text)
    if not audio:
        raise RuntimeError("the voice produced no audio")
    ogg = await convert(audio, "-c:a", "libopus", "-b:a", "32k", "-f", "ogg")
    if ogg:
        return "sendVoice", "voice", "answer.ogg", ogg, "audio/ogg"
    wav = voice.media_type(audio) == "audio/wav"
    return "sendAudio", "audio", "answer.wav" if wav else "answer.mp3", audio, voice.media_type(audio)


async def run(port: int, journal: Any = None) -> None:
    """The bridge's life: connect to SYRAX, poll Telegram, pass messages both ways; reconnect after any failure."""
    import httpx
    import websockets

    from syrax import auth

    token = read_token()
    backoff = 5
    while True:
        try:
            async with httpx.AsyncClient(timeout=POLL_S + 15) as http, websockets.connect(
                    f"ws://127.0.0.1:{port}/ws", additional_headers={auth.HEADER: auth.token()}, max_size=None) as ws:

                async def api(method: str, params: dict) -> Any:
                    r = await http.post(API.format(token=token, method=method), json=params)
                    return r.json().get("result")

                async def send(event: dict) -> None:
                    await ws.send(json.dumps(event))

                async def fetch(file_id: str) -> bytes:
                    info = await api("getFile", {"file_id": file_id}) or {}
                    if not info.get("file_path") or int(info.get("file_size") or 0) > MAX_VOICE_BYTES:
                        raise OSError("Telegram did not give the file")
                    r = await http.get(FILE.format(token=token, path=info["file_path"]))
                    r.raise_for_status()
                    return r.content

                async def speak(chat: int, text: str) -> None:
                    method, field, name, audio, kind = await voice_note(text)
                    await http.post(API.format(token=token, method=method), data={"chat_id": str(chat)},
                                    files={field: (name, audio, kind)})

                bridge = Bridge(api, send, owner_chat(), journal, fetch=fetch, hear=words_of, speak=speak)

                async def from_syrax() -> None:
                    async for raw in ws:
                        try:
                            await bridge.on_event(json.loads(raw))
                        except Exception as e:
                            logger.warning(f"telegram: an event was not passed on: {redact.mask(str(e))[:200]}")

                reader = asyncio.create_task(from_syrax())
                logger.info("telegram: bridge connected" + ("" if bridge.owner else " (unpaired: it runs nothing yet)"))
                offset = 0
                backoff = 5
                try:
                    while not reader.done():
                        updates = await api("getUpdates", {"timeout": POLL_S, "offset": offset, "allowed_updates": ["message"]}) or []
                        for u in updates:
                            offset = max(offset, int(u.get("update_id", 0)) + 1)
                            try:
                                await bridge.on_update(u)
                            except Exception as e:
                                logger.warning(f"telegram: a message was not handled: {redact.mask(str(e))[:200]}")
                finally:
                    reader.cancel()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning(f"telegram: bridge down ({redact.mask(str(e))[:200]}); again in {backoff} s")
        await asyncio.sleep(backoff)
        backoff = min(backoff * 2, 300)
