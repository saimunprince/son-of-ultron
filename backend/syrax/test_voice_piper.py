"""2026-12-15: an offline voice. With the network down the online voice failed and SYRAX was mute; Piper (optional,
local) now speaks when the online voice fails, or first when SYRAX_TTS_ENGINE=piper. Bengali stays online."""

import asyncio

import pytest

from syrax import voice


def _setup(monkeypatch, engine, ready=True, edge=None):
    said = []
    monkeypatch.setattr(voice, "TTS_ENGINE", engine)
    monkeypatch.setattr(voice, "piper_ready", lambda: ready)
    monkeypatch.setattr(voice, "piper_wav", lambda text: said.append(text) or b"RIFFlocal")

    async def online(text):
        if edge is None:
            raise OSError("no network")
        return edge

    monkeypatch.setattr(voice, "_edge", online)
    return said


def test_the_local_voice_speaks_when_the_online_one_fails(monkeypatch):
    said = _setup(monkeypatch, "auto")
    audio = asyncio.run(voice.synthesize("All systems ready."))
    assert audio == b"RIFFlocal" and said and voice.media_type(audio) == "audio/wav"


def test_the_online_voice_is_used_when_it_works(monkeypatch):
    said = _setup(monkeypatch, "auto", edge=b"\xff\xf3mp3")
    audio = asyncio.run(voice.synthesize("All systems ready."))
    assert audio == b"\xff\xf3mp3" and not said and voice.media_type(audio) == "audio/mpeg"


def test_piper_first_when_asked_and_never_when_switched_off(monkeypatch):
    said = _setup(monkeypatch, "piper", edge=b"\xff\xf3mp3")
    assert asyncio.run(voice.synthesize("Ready.")) == b"RIFFlocal" and said
    _setup(monkeypatch, "edge")
    with pytest.raises(OSError):
        asyncio.run(voice.synthesize("Ready."))


def test_without_piper_a_failure_is_a_failure_and_bengali_stays_online(monkeypatch):
    _setup(monkeypatch, "auto", ready=False)
    with pytest.raises(OSError):
        asyncio.run(voice.synthesize("Ready."))
    said = _setup(monkeypatch, "piper")
    with pytest.raises(OSError):
        asyncio.run(voice.synthesize("আমি প্রস্তুত।"))
    assert not said


def test_ready_needs_the_voice_file(tmp_path, monkeypatch):
    monkeypatch.setattr(voice, "PIPER_DIR", tmp_path)
    assert voice.piper_ready() is False


def test_local_speech_recognition_decodes_a_wav_itself():
    """2026-12-15: the local Whisper's own decoder failed on every input (a PyAV argument); samples are made here."""
    import io
    import math
    import struct
    import wave

    from syrax import voice

    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(2), w.setsampwidth(2), w.setframerate(44100)
        w.writeframes(b"".join(struct.pack("<hh", int(16000 * math.sin(i / 10)), 0) for i in range(44100)))
    x = voice.pcm16k(buf.getvalue())
    assert x.dtype.name == "float32" and abs(len(x) - 16000) <= 1 and 0.2 < float(abs(x).max()) <= 0.5  # two channels averaged
    assert voice.pcm16k(b"RIFFbroken") is None

    class Model:
        def transcribe(self, audio, **kw):
            self.got = audio
            return [type("S", (), {"text": " hello"})()], None

    lw = voice.LocalWhisper()
    lw._model = Model()
    assert lw.transcribe(buf.getvalue()) == "hello" and hasattr(lw._model.got, "shape")
