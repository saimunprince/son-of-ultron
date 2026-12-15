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
