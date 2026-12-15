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
POLL_S = 30
MAX_MESSAGE = 4000
HELP = ("I am SYRAX. Write what you want done. /stop stops the running task, /status says what I am doing.")
UNPAIRED = ("This bot is not paired yet. Your chat id is {chat}. To pair, put that number in the file telegram.chat "
            "in SYRAX's secrets folder and restart SYRAX.")
NOT_AUTHORISED = "Not authorised."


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
                 owner: Optional[int], journal: Any = None):
        self.api, self.send, self.owner, self.journal = api, send, owner, journal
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
        chat_id = chat.get("id")
        if chat_id is None or not text:
            return
        private = chat.get("type") == "private" and not sender.get("is_bot")
        if self.owner is None:
            if private:
                await self.say(chat_id, UNPAIRED.format(chat=chat_id))
            return
        if chat_id != self.owner or not private:
            await self._refused(chat_id, chat.get("type"))
            return
        low = text.lower()
        if low in ("/start", "/help"):
            await self.say(chat_id, HELP)
        elif low == "/stop":
            await self.send({"type": "stop", "reason": "stopped from Telegram"})
            await self.say(chat_id, "Stop sent.")
        elif low == "/status":
            await self.say(chat_id, f"{self.waiting} request(s) of yours in work." + (" I am waiting for your answer." if self.asked else ""))
        elif self.asked:
            self.asked = False
            await self.send({"type": "answer", "text": text})
        else:
            self.waiting += 1
            await self.send({"type": "task", "text": text, "queue": True})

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
            await self.say(self.owner, str(e.get("text") or ""))
        elif t == "ask":
            self.asked = True
            await self.say(self.owner, f"I need your answer: {e.get('question') or e.get('text') or ''}")
        elif t == "notice" and str(e.get("text") or "").startswith("Queued"):
            await self.say(self.owner, str(e.get("text")))
        elif t == "task" and e.get("event") in ("completed", "failed", "cancelled", "blocked"):
            self.waiting = max(0, self.waiting - 1)
            self.asked = False
            if e.get("event") != "completed":
                await self.say(self.owner, f"The task ended {e.get('event')}: {str(e.get('error') or e.get('status') or '')[:300]}")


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

                bridge = Bridge(api, send, owner_chat(), journal)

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
