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
    try:  # the owner's pronunciation list (pronounce.py); a broken file never silences the voice
        from syrax import pronounce

        text = pronounce.apply(text)
    except Exception:
        pass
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


def pcm16k(audio: bytes):
    """The audio as 16 kHz mono float samples, or None when it cannot be decoded here.

    Found 2026-12-15 (Telegram voice notes, first real round trip): the local Whisper failed on every input with
    "open() got an unexpected keyword argument 'metadata_errors'": faster-whisper 1.2.1 decodes through PyAV with an
    argument the installed PyAV 19 does not take, so the offline fallback of speech recognition was dead whenever
    Groq was not used. Whisper takes samples as well as a file: a WAV is decoded with the standard library (any
    rate, any channel count), anything else goes through ffmpeg when it is installed. Only when both fail is the
    file handed to faster-whisper's own decoder as before."""
    import shutil
    import subprocess
    import wave

    import numpy as np

    if audio[:4] != b"RIFF":
        exe = shutil.which("ffmpeg")
        if not exe:
            return None
        try:
            done = subprocess.run([exe, "-hide_banner", "-loglevel", "error", "-i", "pipe:0", "-ac", "1", "-ar", "16000",
                                   "-f", "wav", "pipe:1"], input=audio, capture_output=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if done.returncode != 0 or done.stdout[:4] != b"RIFF":
            return None
        audio = done.stdout
    try:
        with wave.open(io.BytesIO(audio), "rb") as w:
            channels, width, rate, frames = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.readframes(w.getnframes() if w.getnframes() < 2**31 - 1 else 10**9)
    except (wave.Error, EOFError):
        return None
    if width not in (1, 2, 4) or not channels or not rate:
        return None
    if width == 1:
        x = (np.frombuffer(frames, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    else:
        x = np.frombuffer(frames[:len(frames) - len(frames) % width], dtype="<i2" if width == 2 else "<i4").astype(np.float32) / float(2 ** (8 * width - 1))
    x = x[:len(x) - len(x) % channels].reshape(-1, channels).mean(axis=1)
    if rate != 16000 and len(x):
        n = int(round(len(x) * 16000 / rate))
        x = np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x).astype(np.float32)
    return x.astype(np.float32)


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
            samples = pcm16k(audio)
            segments, _ = model.transcribe(
                samples if samples is not None else io.BytesIO(audio),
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


# The local wake word (2026-12-16). With the name required, every sentence said in the room still went to a speech
# service (the browser's, or Groq) only to find out whether it began with "SYRAX". With gate=True the sentence is read
# on this computer first; it goes to the better online recogniser only when the local reading has the name in it (or a
# word that stops SYRAX). Everything else stays here. The patterns are the ones frontend/lib/wake.ts decides with.
_NAME = re.compile(
    r"\b(?:syrax|sy\s?rax|sirax|siraks|syracks|cyrax|cirax|sairax|sai\s?rax|syrex|sirex|syrix|zyrax|sy-rax|saraks|serax|sorax)\b", re.I)
_NAME_BN = re.compile("(?:সাইরাক্স|সাইরেক্স|সিরাক্স|সিরেক্স|সায়রাক্স|সাইর্যাক্স|সাইরাক্\u200cস|সাইরাস)")
_CONTROL = re.compile(
    r"^\W*(?:please\s+)?(?:stop|abort|cancel|halt|terminate|kill it|enough|thamo|tham|bondho koro|shut up|be quiet|quiet|"
    r"silence|mute|hush|chup|থামো|থাম|স্টপ|বন্ধ কর|চুপ)", re.I)


def addressed(text: str) -> bool:
    """Whether a heard sentence names SYRAX or starts with a word that stops it."""
    t = str(text or "")
    return bool(_NAME.search(t) or _NAME_BN.search(t) or _CONTROL.match(t))


async def transcribe(audio: bytes, groq_key: Optional[str], gate: bool = False) -> dict:
    if not audio:
        return {"text": "", "engine": "none", "ms": 0}
    if len(audio) > MAX_AUDIO_BYTES:
        raise ValueError("audio too long")
    started = time.time()
    if gate:
        local = _clean(await asyncio.to_thread(local_whisper.transcribe, audio))
        named = addressed(local)
        out = {"text": local, "engine": f"whisper-{local_whisper.size}", "gate": "local", "addressed": named}
        if named and groq_key:
            try:  # the human spoke to SYRAX: the better recogniser may read the command
                better = _clean(await groq_transcribe(audio, groq_key))
                if addressed(better):  # a reading that lost the name would make the frontend drop the command
                    out.update(text=better, engine="groq")
            except Exception as e:
                logger.warning(f"Groq STT failed after the local wake word, keeping the local reading: {e}")
        out["ms"] = int((time.time() - started) * 1000)
        logger.info(f"STT gate {out['engine']} {out['ms']}ms addressed={named}")  # the words of an unaddressed sentence stay out of the log
        return out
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
