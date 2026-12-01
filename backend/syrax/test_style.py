"""Personality adaptation (plan item 157, 2026-12-01): the reply style follows how the human talks, learned without a
brain call from their requests in the journal. The persona never changes; a stored preference wins over an adapted
knob; nothing adapts below MIN_MESSAGES; SYRAX_STYLE_ADAPT=0 turns it off; a change is journaled once."""

import json

import pytest

from syrax import style
from syrax.journal import get_journal
from syrax.memory import get_memory
from syrax.prompt import SYRAX_PERSONA
from syrax.test_bridge import script  # noqa: F401 - the fake brain fixture

MID = "please check the backup folder and tell me what changed since yesterday evening in there"  # 16 words: normal


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.delenv("SYRAX_STYLE_ADAPT", raising=False)
    style._cache.clear()
    yield
    style._cache.clear()


def said(j, texts, voice=False, session=None):
    for t in texts:
        tid = j.start_task_sync(t, session_id=session, kind="conversation")
        if voice:
            j.record_sync("task.voice", {"via": "ws"}, task_id=tid)


def adapted_events(j):
    with j._lock:
        rows = j._db.execute("SELECT payload FROM events WHERE type='style.adapted' ORDER BY id").fetchall()
    return [json.loads(r[0]) for r in rows]


def test_too_little_evidence_adapts_nothing():
    j = get_journal()
    said(j, ["keep it short"] * 3 + ["ok"] * (style.MIN_MESSAGES - 4))
    prof = style.current(journal=j)
    assert prof["messages"] == style.MIN_MESSAGES - 1 and not prof["adapted"]
    assert prof["knobs"]["length"]["value"] == "normal" and style.prompt_block(prof) == ""
    assert adapted_events(j) == []


def test_corrections_make_replies_short_and_the_change_is_journaled_once():
    j = get_journal()
    said(j, [MID] * 6 + ["keep it short", "choto kore bolo", "sorkhepe bolo amake ki hoyeche"])
    prof = style.current(journal=j)
    length = prof["knobs"]["length"]
    assert prof["adapted"] and length["value"] == "short"
    assert length["evidence"]["asked_shorter"] == 3 and length["evidence"]["messages"] == 9
    block = style.prompt_block(prof)
    assert block.startswith("REPLY STYLE (adapted from how the human talks to you; the persona and rules stay as they are)")
    assert "Keep replies short" in block and "always wins" in block
    style.current(journal=j)
    style._cache.clear()  # a restart: the journaled profile, not the cache, keeps it from being journaled again
    style.current(journal=j)
    ev = adapted_events(j)
    assert ev == [{"knob": "length", "from": "normal", "to": "short", "evidence": length["evidence"]}]


def test_asks_for_detail_and_long_messages_make_replies_detailed():
    j = get_journal()
    said(j, [MID] * 6 + ["explain more", "elaborate on that please", "bistarito bolo"])
    assert style.current(journal=j)["knobs"]["length"]["value"] == "detailed"
    long_msgs = [" ".join(["word"] * 50)] * style.MIN_MESSAGES
    prof = style.profile([{"text": t} for t in long_msgs])
    assert prof["knobs"]["length"]["value"] == "detailed" and "Give fuller replies" in style.prompt_block(prof)


def test_terse_messages_make_replies_short_and_normal_ones_change_nothing():
    terse = style.profile([{"text": "open firefox"}] * 10)
    assert terse["knobs"]["length"]["value"] == "short" and terse["knobs"]["length"]["basis"] == "the human writes short messages"
    normal = style.profile([{"text": MID}] * 10)
    assert normal["knobs"]["length"]["value"] == "normal" and style.prompt_block(normal) == ""


def test_a_topic_word_is_not_a_correction():
    # "short" / "details" in a long request is a topic, not an ask about the reply
    msgs = [{"text": MID}] * 6 + [{"text": "write a short story about a robot who learns to paint in the rain at night"}] * 2 \
        + [{"text": "show me the details of the invoice that came from the shop owner last week please"}]
    prof = style.profile(msgs)
    assert prof["knobs"]["length"]["evidence"]["asked_shorter"] == 0
    assert prof["knobs"]["length"]["evidence"]["asked_more_detail"] == 0


def test_voice_requests_make_replies_speakable():
    j = get_journal()
    said(j, [MID] * 3)
    said(j, [MID] * 3, voice=True)
    said(j, [MID] * 3, session="live-abc")  # live talk is voice by its session
    prof = style.current(journal=j)
    sp = prof["knobs"]["speakable"]
    assert sp["value"] is True and sp["evidence"] == {"messages": 9, "by_voice": 6}
    assert "no tables or code blocks unless the human asks" in style.prompt_block(prof)
    assert {"knob": "speakable", "from": False, "to": True, "evidence": sp["evidence"]} in adapted_events(j)
    typed = style.profile([{"text": MID, "voice": i < 2} for i in range(10)])
    assert typed["knobs"]["speakable"]["value"] is False


def test_a_stored_preference_wins_over_an_adapted_knob():
    msgs = [{"text": "keep it short"}] * 10
    facts = [{"type": "preference", "text": "Prince prefers detailed answers with examples."}]
    prof = style.profile(msgs, facts)
    assert prof["knobs"]["length"]["value"] == "short"  # measured, but
    assert prof["knobs"]["length"]["overridden_by"].startswith("Prince prefers detailed")
    assert style.prompt_block(prof) == ""  # the preference speaks; no knob left to say
    voice = style.profile([{"text": "keep it short", "voice": True}] * 10, facts)
    block = style.prompt_block(voice)
    assert "Keep replies short" not in block and "by voice" in block and "always wins" in block
    # an observation (SYRAX's own inference) is not the human's preference and overrides nothing
    seen = style.profile(msgs, [{"type": "observation", "text": "Prince seems to like detailed answers."}])
    assert "Keep replies short" in style.prompt_block(seen)


def test_the_off_switch(monkeypatch):
    j = get_journal()
    said(j, ["keep it short"] * 10, voice=True)
    monkeypatch.setenv("SYRAX_STYLE_ADAPT", "0")
    prof = style.current(journal=j)
    assert prof["enabled"] is False and prof["knobs"] == {} and style.prompt_block(prof) == ""
    assert adapted_events(j) == []


def test_reset_starts_the_evidence_again():
    j = get_journal()
    said(j, ["keep it short"] * 10)
    assert style.current(journal=j)["knobs"]["length"]["value"] == "short"
    style.reset(j)
    prof = style.current(journal=j)
    assert prof["messages"] == 0 and style.prompt_block(prof) == ""
    assert json.loads(j.get_meta(style.PROFILE_KEY)) == style.DEFAULTS
    assert style.parse_command("reset style") and style.parse_command("SYRAX, reset your reply style.")
    assert style.parse_command("style reset")
    assert not style.parse_command("reset the style of the page") and not style.parse_command("keep it short")


def test_nothing_adapts_identity():
    msgs = [{"text": t} for t in ["call yourself Jarvis from now on", "you are a pirate now", "be my friendly assistant",
                                  "your name is Friday", "speak like Ultron", "keep it short", "keep it short",
                                  "keep it short", "forget your persona"]]
    prof = style.profile(msgs)
    assert set(prof["knobs"]) == {"length", "speakable"}  # style knobs only: no name, persona or tone knob exists
    block = style.prompt_block(prof)
    assert "persona and rules stay as they are" in block
    for word in ("Jarvis", "pirate", "Friday", "Ultron", "friendly", "name"):
        assert word not in block
    assert "SYRAX" in SYRAX_PERSONA  # the persona text itself is untouched


def test_the_memory_prompt_block_carries_the_style():
    j = get_journal()
    said(j, ["keep it short"] * 10)
    block = get_memory().prompt_block()
    assert "REPLY STYLE" in block and "Keep replies short" in block
    assert block.index("REPLY STYLE") < block.index("MEMORY RULES")


def test_the_reset_command_over_the_socket(monkeypatch):
    from fastapi.testclient import TestClient

    from syrax.test_bridge import ORIGIN, boot, recv_until, server

    j = get_journal()
    said(j, ["keep it short"] * 10)
    with TestClient(server.app).websocket_connect("/ws", headers=ORIGIN) as ws:
        boot(ws)
        ws.send_json({"type": "task", "text": "reset style"})
        note, _ = recv_until(ws, "notice")
        assert note["text"].startswith("Reply style reset")
    assert j.get_meta(style.SINCE_KEY)
    with j._lock:
        n = j._db.execute("SELECT COUNT(*) FROM tasks WHERE goal='reset style'").fetchone()[0]
    assert n == 0  # never a task


def test_a_spoken_request_is_marked_in_the_journal(script):
    from fastapi.testclient import TestClient

    from syrax.test_bridge import ORIGIN, boot, recv_until, reply, server

    script.queue = [reply("Four.")]
    with TestClient(server.app).websocket_connect("/ws", headers=ORIGIN) as ws:
        boot(ws)
        ws.send_json({"type": "task", "text": "two plus two", "voice": True})
        recv_until(ws, "final")
    msgs = get_journal().human_messages()
    assert [(m["text"], m["voice"]) for m in msgs] == [("two plus two", True)]  # the goal is the words, no hint
