"""2026-12-15: SYRAX on Telegram. Only the owner's private chat commands it; an unpaired bot runs nothing."""

import asyncio

from syrax import paths, telegram

OWNER = 4242


def bridge(owner=OWNER):
    sent, to_syrax = [], []

    async def api(method, params):
        sent.append((method, params))

    async def send(event):
        to_syrax.append(event)

    return telegram.Bridge(api, send, owner), sent, to_syrax


def msg(text, chat=OWNER, kind="private", bot=False):
    return {"update_id": 1, "message": {"text": text, "chat": {"id": chat, "type": kind}, "from": {"id": chat, "is_bot": bot}}}


def test_the_owners_message_becomes_a_request_and_the_answer_comes_back():
    b, sent, to_syrax = bridge()
    asyncio.run(b.on_update(msg("what is 2 + 2")))
    assert to_syrax == [{"type": "task", "text": "what is 2 + 2", "queue": True}] and b.waiting == 1
    asyncio.run(b.on_event({"type": "final", "text": "4"}))
    asyncio.run(b.on_event({"type": "task", "event": "completed", "status": "SUCCESS"}))
    assert sent == [("sendMessage", {"chat_id": OWNER, "text": "4", "disable_web_page_preview": True})] and b.waiting == 0


def test_another_chat_a_group_and_a_bot_run_nothing():
    b, sent, to_syrax = bridge()
    for update in (msg("delete everything", chat=999), msg("hi", kind="group"), msg("hi", bot=True)):
        asyncio.run(b.on_update(update))
    assert to_syrax == [] and [p["text"] for _, p in sent] == [telegram.NOT_AUTHORISED] * 3


def test_an_unpaired_bot_runs_nothing_and_tells_the_chat_its_id():
    b, sent, to_syrax = bridge(owner=None)
    asyncio.run(b.on_update(msg("hello", chat=777)))
    asyncio.run(b.on_update(msg("hello", chat=-5, kind="group")))
    assert to_syrax == [] and len(sent) == 1 and "777" in sent[0][1]["text"]


def test_an_ask_goes_to_the_chat_and_the_next_message_answers_it():
    b, sent, to_syrax = bridge()
    asyncio.run(b.on_update(msg("clean my downloads")))
    asyncio.run(b.on_event({"type": "ask", "question": "Delete 12 files?"}))
    assert "Delete 12 files?" in sent[-1][1]["text"] and b.asked
    asyncio.run(b.on_update(msg("yes")))
    assert to_syrax[-1] == {"type": "answer", "text": "yes"} and not b.asked


def test_stop_and_events_of_other_sessions():
    b, sent, to_syrax = bridge()
    asyncio.run(b.on_event({"type": "final", "text": "an answer to the UI"}))  # nothing of the chat's is in work
    assert sent == []
    asyncio.run(b.on_update(msg("/stop")))
    assert to_syrax == [{"type": "stop", "reason": "stopped from Telegram"}]


def test_keys_are_masked_and_long_answers_are_cut():
    b, sent, _ = bridge()
    b.waiting = 1
    asyncio.run(b.on_event({"type": "final", "text": "the key is sk-ant-" + "a" * 40}))
    assert "a" * 40 not in sent[-1][1]["text"]
    parts = telegram.pieces("line\n" * 3000)
    assert len(parts) > 1 and all(len(p) <= telegram.MAX_MESSAGE for p in parts)


def test_off_without_a_token_and_the_chat_file_is_a_number(tmp_path, monkeypatch):
    monkeypatch.setenv(paths.ENV, str(tmp_path))
    assert telegram.enabled() is False and telegram.owner_chat() is None
    (tmp_path / telegram.TOKEN_NAME).write_text("123:test-token-of-the-suite")
    (tmp_path / telegram.CHAT_NAME).write_text("4242\n")
    assert telegram.enabled() is True and telegram.owner_chat() == 4242
    monkeypatch.setenv("SYRAX_TELEGRAM", "0")
    assert telegram.enabled() is False


# ——— voice notes (2026-12-15) ———

def voice_bridge(heard="what is the time", fetch_error=None, speak_error=None):
    sent, to_syrax, spoken, fetched = [], [], [], []

    async def api(method, params):
        sent.append((method, params))

    async def send(event):
        to_syrax.append(event)

    async def fetch(file_id):
        fetched.append(file_id)
        if fetch_error:
            raise fetch_error
        return b"OggS-audio"

    async def hear(audio):
        return heard

    async def speak(chat, text):
        if speak_error:
            raise speak_error
        spoken.append((chat, text))

    b = telegram.Bridge(api, send, OWNER, fetch=fetch, hear=hear, speak=speak)
    return b, sent, to_syrax, spoken, fetched


def note(chat=OWNER, kind="private", duration=4, size=9000, bot=False):
    return {"update_id": 2, "message": {"voice": {"file_id": "F1", "duration": duration, "file_size": size},
                                        "chat": {"id": chat, "type": kind}, "from": {"id": chat, "is_bot": bot}}}


def texts(sent):
    return [p["text"] for _, p in sent]


def test_a_voice_note_is_heard_run_as_a_spoken_request_and_answered_by_voice_too():
    b, sent, to_syrax, spoken, fetched = voice_bridge(heard="  what is   the time ")
    asyncio.run(b.on_update(note()))
    assert fetched == ["F1"] and texts(sent) == ["Heard: what is the time"]
    assert to_syrax == [{"type": "task", "text": "what is the time", "queue": True, "voice": True}] and b.waiting == 1
    asyncio.run(b.on_event({"type": "final", "text": "It is 15:53."}))
    asyncio.run(b.on_event({"type": "task", "event": "completed", "status": "SUCCESS"}))
    assert texts(sent)[-1] == "It is 15:53." and spoken == [(OWNER, "It is 15:53.")] and b.spoken == []
    # a written request after it is answered in writing only
    asyncio.run(b.on_update(msg("and the date?")))
    asyncio.run(b.on_event({"type": "final", "text": "Tuesday."}))
    assert len(spoken) == 1 and "voice" not in to_syrax[-1]


def test_a_voice_note_from_anyone_else_is_never_downloaded():
    b, sent, to_syrax, spoken, fetched = voice_bridge()
    for update in (note(chat=999), note(kind="group"), note(bot=True)):
        asyncio.run(b.on_update(update))
    assert fetched == [] and to_syrax == [] and texts(sent) == [telegram.NOT_AUTHORISED] * 3
    unpaired = telegram.Bridge(b.api, b.send, None, fetch=b.fetch, hear=b.hear)
    asyncio.run(unpaired.on_update(note(chat=777)))
    assert fetched == [] and to_syrax == [] and "777" in texts(sent)[-1]


def test_a_question_is_never_answered_by_voice_and_spoken_words_are_never_a_command():
    b, sent, to_syrax, spoken, fetched = voice_bridge(heard="yes")
    asyncio.run(b.on_update(msg("clean my downloads")))
    asyncio.run(b.on_event({"type": "ask", "question": "Delete 12 files?"}))
    asyncio.run(b.on_update(note()))
    assert texts(sent)[-1] == telegram.ASK_IN_WRITING and fetched == [] and b.asked
    assert not any(e["type"] == "answer" for e in to_syrax)
    b2, sent2, to_syrax2, _, _ = voice_bridge(heard="/stop")
    asyncio.run(b2.on_update(note()))
    assert to_syrax2 == [{"type": "task", "text": "/stop", "queue": True, "voice": True}]  # a request, not the stop command


def test_long_silent_and_broken_voice_notes_say_so_and_run_nothing():
    for update, heard, error, want in ((note(duration=telegram.MAX_VOICE_S + 1), "x", None, telegram.VOICE_LONG),
                                       (note(size=telegram.MAX_VOICE_BYTES + 1), "x", None, telegram.VOICE_LONG),
                                       (note(), "", None, telegram.VOICE_UNCLEAR),
                                       (note(), "x", OSError("Telegram did not give the file"), None)):
        b, sent, to_syrax, spoken, fetched = voice_bridge(heard=heard, fetch_error=error)
        asyncio.run(b.on_update(update))
        assert to_syrax == [] and b.waiting == 0 and len(sent) == 1
        assert texts(sent)[0] == want if want else "could not listen" in texts(sent)[0]
    plain, sent, to_syrax = bridge()  # a bridge without the voice functions
    asyncio.run(plain.on_update(note()))
    assert to_syrax == [] and texts(sent) == [telegram.VOICE_OFF]


def test_a_failed_or_long_spoken_answer_still_arrives_as_text():
    b, sent, to_syrax, spoken, fetched = voice_bridge(speak_error=RuntimeError("no voice"))
    asyncio.run(b.on_update(note()))
    asyncio.run(b.on_event({"type": "final", "text": "Done."}))
    assert texts(sent)[-1] == "Done." and spoken == []
    b, sent, to_syrax, spoken, fetched = voice_bridge()
    asyncio.run(b.on_update(note()))
    asyncio.run(b.on_event({"type": "final", "text": "x" * (telegram.MAX_SPOKEN_CHARS + 1)}))
    assert spoken == [] and len(texts(sent)[-1]) == telegram.MAX_SPOKEN_CHARS + 1


def test_ffmpeg_turns_a_wav_into_an_opus_voice_note_when_it_is_installed():
    import io
    import math
    import shutil
    import struct
    import wave

    import pytest

    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg is not installed")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(16000)
        w.writeframes(b"".join(struct.pack("<h", int(8000 * math.sin(i / 8))) for i in range(8000)))
    ogg = asyncio.run(telegram.convert(buf.getvalue(), "-c:a", "libopus", "-b:a", "32k", "-f", "ogg"))
    if ogg is None:
        pytest.skip("this ffmpeg has no libopus")
    assert ogg[:4] == b"OggS"
    back = asyncio.run(telegram.convert(ogg, "-ac", "1", "-ar", "16000", "-f", "wav"))
    assert back[:4] == b"RIFF"
    assert asyncio.run(telegram.convert(b"not audio", "-f", "wav")) is None
