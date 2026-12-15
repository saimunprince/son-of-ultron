"""SYRAX voice: neural text-to-speech and speech-to-text, free.

TTS : Microsoft Edge neural voices via edge-tts (free, no key).
STT : Groq Whisper when a Groq key is saved in the BRAIN panel (free tier,
      fast), otherwise local faster-whisper (offline, English model).
"""

from __future__ import annotations

import asyncio
import io
import os
import re
import threading
import time
from pathlib import Path
from typing import Optional

import httpx

from app.logger import logger

TTS_VOICE = os.getenv("SYRAX_TTS_VOICE", "en-US-ChristopherNeural")
# The voices the human can pick in the UI (feature catalog: voice_picker). English
# only: the persona speaks English. The choice is kept in the journal's meta.
VOICES = [
    "en-US-ChristopherNeural", "en-US-GuyNeural", "en-US-EricNeural", "en-US-AndrewMultilingualNeural",
    "en-GB-RyanNeural", "en-AU-WilliamNeural", "en-US-AriaNeural", "en-GB-SoniaNeural",
]
VOICE_KEY = "tts_voice"
ACTIVE_VOICE: Optional[str] = None  # the human's pick, loaded by the server (load_voice); None = TTS_VOICE


def current_voice(journal=None) -> str:
    """The human's pick from the UI, else SYRAX_TTS_VOICE."""
    try:
        picked = journal.get_meta(VOICE_KEY) if journal is not None else None
    except Exception:
        picked = None
    return picked if picked in VOICES else TTS_VOICE


def set_voice(journal, name: str) -> str:
    global ACTIVE_VOICE
    if name not in VOICES:
        raise ValueError(f"unknown voice {name!r}; one of {', '.join(VOICES)}")
    journal.set_meta(VOICE_KEY, name)
    ACTIVE_VOICE = name
    return name


def load_voice(journal) -> str:
    """At start: speak with the voice the human picked last time."""
    global ACTIVE_VOICE
    ACTIVE_VOICE = current_voice(journal)
    return ACTIVE_VOICE
TTS_RATE = os.getenv("SYRAX_TTS_RATE", "-10%")
TTS_PITCH = os.getenv("SYRAX_TTS_PITCH", "-14Hz")
WHISPER_MODEL = os.getenv("SYRAX_WHISPER_MODEL", "small.en")
# Audit 2026-11-01 (integrations I-06): speech was forced to English, so the owner's Bengali came back as English
# garbage. The language is detected unless SYRAX_STT_LANGUAGE names one; an English-only local model (*.en) stays
# English. For Bengali offline, SYRAX_WHISPER_MODEL=small (a ~460 MB download, the owner's choice).
STT_LANGUAGE = os.getenv("SYRAX_STT_LANGUAGE") or None
TTS_VOICE_BN = os.getenv("SYRAX_TTS_VOICE_BN", "bn-BD-PradeepNeural")


def stt_language(model: str) -> Optional[str]:
    """The language to force for `model`: SYRAX_STT_LANGUAGE, else English for an *.en model, else None (detect)."""
    return STT_LANGUAGE or ("en" if model.endswith(".en") else None)
MAX_TTS_CHARS = 900
MAX_AUDIO_BYTES = 12 * 1024 * 1024

# Bias recognition towards the wake word's spelling.
STT_PROMPT = "SYRAX. Hey SYRAX. Ultron."


def speakable(text: str) -> str:
    """Turn a console reply into something worth hearing."""
    text = re.sub(r"```.*?```", " The code is on screen. ", text or "", flags=re.S)
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"https?://\S+", " link on screen ", text)
    text = re.sub(r"[*_#>|~]+", " ", text)
    text = re.sub(r"^\s*[-•]\s+", "", text, flags=re.M)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > MAX_TTS_CHARS:
        cut = text[:MAX_TTS_CHARS]
        text = cut[: cut.rfind(". ") + 1] or cut
    return text


def voice_for(text: str) -> str:
    """The voice for `text`: a Bengali voice for Bengali script (an English voice reads it as noise), else the pick."""
    from syrax.claims import bengali

    return TTS_VOICE_BN if bengali(text) else (ACTIVE_VOICE or TTS_VOICE)


# ——— offline voice (2026-12-15): Piper, a local neural voice ———
# The neural voices above are Microsoft's, over the internet: with the network down SYRAX was mute. Piper speaks on
# this machine. It is optional: `pip install piper-tts` (GPL-3.0, so it is not in requirements.txt) and one voice
# file, `python -m piper.download_voices en_US-ryan-medium --data-dir backend/workspace/voices`.
# SYRAX_TTS_ENGINE: auto (the online voice, Piper when it fails), piper (Piper first), edge (never Piper).
# Piper has no Bengali voice here: Bengali script is always spoken by the online voice.
TTS_ENGINE = os.getenv("SYRAX_TTS_ENGINE", "auto").strip().lower()
PIPER_VOICE = os.getenv("SYRAX_PIPER_VOICE", "en_US-ryan-medium")
PIPER_DIR = Path(os.getenv("SYRAX_PIPER_DIR", str(Path(__file__).resolve().parents[1] / "workspace" / "voices")))
_piper = None
_piper_lock = threading.Lock()


def piper_model() -> Path:
    return PIPER_DIR / f"{PIPER_VOICE}.onnx"


def piper_ready() -> bool:
    """Piper is installed and its voice file is there."""
    import importlib.util

    try:
        found = importlib.util.find_spec("piper_tts") or importlib.util.find_spec("piper")
    except (ImportError, ValueError):
        found = None
    return bool(found) and piper_model().is_file()


def piper_wav(text: str) -> bytes:
    """`text` spoken by the local voice, as a WAV file's bytes (blocking: run it in a worker thread)."""
    import io
    import wave

    global _piper
    with _piper_lock:
        if _piper is None:
            try:
                from piper_tts import PiperVoice
            except ImportError:
                from piper import PiperVoice
            _piper = PiperVoice.load(str(piper_model()))
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            _piper.synthesize_wav(text, w)
        return buf.getvalue()


def media_type(audio: bytes) -> str:
    """What the bytes are: Piper gives WAV, the online voice MP3."""
    return "audio/wav" if audio[:4] == b"RIFF" else "audio/mpeg"


async def synthesize(text: str) -> bytes:
    import asyncio

    from syrax.claims import bengali

    text = speakable(text)
    if not text:
        return b""
    local = TTS_ENGINE != "edge" and not bengali(text) and piper_ready()
    if local and TTS_ENGINE == "piper":
        try:
            return await asyncio.to_thread(piper_wav, text)
        except Exception as e:
            logger.warning(f"the local voice failed, trying the online one: {e}")
    try:
        audio = await _edge(text)
        if audio or not local:
            return audio
        raise RuntimeError("the online voice returned no audio")
    except Exception as e:
        if not local or TTS_ENGINE == "piper":
            raise
        logger.warning(f"the online voice failed ({str(e)[:120]}); speaking with the local one")
        return await asyncio.to_thread(piper_wav, text)


async def _edge(text: str) -> bytes:
    import edge_tts

    communicate = edge_tts.Communicate(text, voice_for(text), rate=TTS_RATE, pitch=TTS_PITCH)
    audio = bytearray()
    async for chunk in communicate.stream():
        if chunk.get("type") == "audio":
            audio.extend(chunk["data"])
    return bytes(audio)


class LocalWhisper:
    """Lazy, thread-safe faster-whisper wrapper."""

    def __init__(self, size: str = WHISPER_MODEL):
        self.size = size
        self._model = None
        self._lock = threading.Lock()
        self.status = "cold"
        self.error = ""

    def load(self):
        with self._lock:
            if self._model is None:
                from faster_whisper import WhisperModel

                self.status = "loading"
                started = time.time()
                try:
                    self._model = WhisperModel(self.size, device="cpu", compute_type="int8")
                except Exception as e:
                    self.status = "error"
                    self.error = str(e)
                    raise
                self.status = "ready"
                logger.info(f"Whisper {self.size} ready in {time.time() - started:.1f}s")
        return self._model

    def transcribe(self, audio: bytes) -> str:
        model = self.load()
        with self._lock:
            segments, _ = model.transcribe(
                io.BytesIO(audio),
                language=stt_language(self.size),
                beam_size=1,
                vad_filter=True,
                condition_on_previous_text=False,
                initial_prompt=STT_PROMPT,
            )
            return " ".join(s.text for s in segments).strip()


local_whisper = LocalWhisper()


async def groq_transcribe(audio: bytes, key: str) -> str:
    async with httpx.AsyncClient(timeout=30) as http:
        r = await http.post(
            "https://api.groq.com/openai/v1/audio/transcriptions",
            headers={"Authorization": f"Bearer {key}"},
            files={"file": ("speech.wav", audio, "audio/wav")},
            data={
                "model": "whisper-large-v3-turbo",
                **({"language": STT_LANGUAGE} if STT_LANGUAGE else {}),  # multilingual: detected unless set
                "prompt": STT_PROMPT,
                "response_format": "json",
                "temperature": "0",
            },
        )
        r.raise_for_status()
        return str(r.json().get("text") or "").strip()


# Whisper's classic hallucinations on silence / noise
_HALLUCINATIONS = {
    "you", "thank you", "thanks for watching", "thank you for watching",
    "bye", "okay", ".", "", "thanks", "subscribe",
}


def _clean(text: str) -> str:
    t = text.strip()
    if t.lower().strip(" .!?") in _HALLUCINATIONS:
        return ""
    return t


async def transcribe(audio: bytes, groq_key: Optional[str]) -> dict:
    if not audio:
        return {"text": "", "engine": "none", "ms": 0}
    if len(audio) > MAX_AUDIO_BYTES:
        raise ValueError("audio too long")
    started = time.time()
    if groq_key:
        try:
            text = await groq_transcribe(audio, groq_key)
            ms = int((time.time() - started) * 1000)
            logger.info(f"STT groq {ms}ms: {text[:80]!r}")
            return {"text": _clean(text), "engine": "groq", "ms": ms}
        except Exception as e:
            logger.warning(f"Groq STT failed, using local Whisper: {e}")
    text = await asyncio.to_thread(local_whisper.transcribe, audio)
    ms = int((time.time() - started) * 1000)
    logger.info(f"STT whisper-{local_whisper.size} {ms}ms: {text[:80]!r}")
    return {"text": _clean(text), "engine": f"whisper-{local_whisper.size}", "ms": ms}
