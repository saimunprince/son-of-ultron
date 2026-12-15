"""The owner's name stays on this computer (privatename.py): hidden on the way to a cloud brain, put back in the answer."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from syrax import paths, privatename

WHO = ["Rafi Ahmed", "Rafi", "rafi.ahmed@example.org"]


def test_names_are_hidden_as_words_and_put_back():
    said = "Rafi asked: mail rafi.ahmed@example.org and tell RAFI  AHMED that rafi's kettle is ready. Giraffi stays."
    hidden = privatename.hide(said, WHO)
    assert hidden == "[OWNER-2] asked: mail [OWNER-3] and tell [OWNER-1] that [OWNER-2]'s kettle is ready. Giraffi stays."
    assert privatename.show(hidden, WHO) == "Rafi asked: mail rafi.ahmed@example.org and tell Rafi Ahmed that Rafi's kettle is ready. Giraffi stays."
    assert privatename.hide("nothing here", WHO) == "nothing here" and privatename.hide("Rafi", []) == "Rafi"
    assert privatename.show("[OWNER-9] and [owner-1]", WHO) == "[OWNER-9] and Rafi Ahmed"


def test_the_file_is_read_from_the_secrets_folder(tmp_path, monkeypatch):
    monkeypatch.setenv(paths.ENV, str(tmp_path))
    monkeypatch.setenv("SYRAX_PRIVATE_NAME", "1")
    assert privatename.names() == []
    (tmp_path / privatename.FILE).write_text("# my names\nRafi  Ahmed\nRafi\nrafi\nAl\n\nrafi.ahmed@example.org\n", encoding="utf-8")
    assert privatename.names() == WHO  # the two-letter line and the repeat are left out
    monkeypatch.setenv("SYRAX_PRIVATE_NAME", "0")
    assert privatename.names() == []


class Router:
    def __init__(self, answer):
        self.seen, self.answer = [], answer

    async def _call(self, pid, messages, tools, tool_choice, images=False, model=None, extra=None):
        self.seen.append((pid, json.loads(json.dumps(messages)), model))
        return self.answer


def reply(content, arguments=None):
    calls = [SimpleNamespace(function=SimpleNamespace(name="remember", arguments=arguments))] if arguments else None
    return SimpleNamespace(content=content, tool_calls=calls)


MESSAGES = [
    {"role": "system", "content": "You are SYRAX. The owner's name is Rafi Ahmed."},
    {"role": "user", "content": [{"type": "text", "text": "I am Rafi, write a note."}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,RafiRafi"}}]},
    {"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "remember", "arguments": '{"fact": "Rafi likes tea"}'}}]},
    {"role": "tool", "tool_call_id": "c1", "name": "remember", "content": "Stored: Rafi likes tea"},
]


def test_a_cloud_brain_never_receives_the_name_and_the_answer_has_it_back():
    r = Router(reply("Done, [OWNER-2]. The note is signed [OWNER-1].", '{"fact": "[OWNER-2] said \\"tea\\"", "who": "[OWNER-1]"}'))
    original = json.loads(json.dumps(MESSAGES))
    assert privatename.install(r, known=lambda: WHO, local=lambda pid: pid == "ollama") is True
    assert privatename.install(r, known=lambda: WHO) is False  # once
    msg = asyncio.run(r._call("gemini", MESSAGES, None, "auto", images=True, model="m"))
    pid, sent, model = r.seen[0]
    wire = json.dumps(sent)
    assert pid == "gemini" and model == "m"
    assert "Rafi" not in wire.replace("RafiRafi", "") and "data:image/png;base64,RafiRafi" in wire  # the image is untouched
    assert "[OWNER-1]" in sent[0]["content"] and privatename.NOTE in sent[0]["content"]
    assert sent[2]["tool_calls"][0]["function"] == {"name": "remember", "arguments": '{"fact": "[OWNER-2] likes tea"}'}
    assert sent[3]["content"] == "Stored: [OWNER-2] likes tea" and sent[3]["name"] == "remember"
    assert MESSAGES == original  # what SYRAX keeps is not changed
    assert msg.content == "Done, Rafi. The note is signed Rafi Ahmed."
    assert json.loads(msg.tool_calls[0].function.arguments) == {"fact": 'Rafi said "tea"', "who": "Rafi Ahmed"}


def test_the_local_brain_and_an_owner_without_a_file_are_left_alone():
    r = Router(reply("Hello Rafi"))
    privatename.install(r, known=lambda: WHO, local=lambda pid: pid == "ollama")
    asyncio.run(r._call("ollama", MESSAGES, None, "auto"))
    assert r.seen[0][1] == MESSAGES
    r2 = Router(reply("Hello [OWNER-1]"))
    privatename.install(r2, known=lambda: [], local=lambda pid: False)
    msg = asyncio.run(r2._call("groq", MESSAGES, None, "auto"))
    assert r2.seen[0][1] == MESSAGES and msg.content == "Hello [OWNER-1]"


def test_messages_without_the_name_get_no_note():
    r = Router(reply("ok"))
    privatename.install(r, known=lambda: WHO, local=lambda pid: False)
    plain = [{"role": "user", "content": "what time is it?"}]
    asyncio.run(r._call("groq", plain, None, "auto"))
    assert r.seen[0][1] == plain


def test_the_real_router_is_wrapped_and_keeps_its_call_shape():
    import inspect

    from syrax import brains

    assert list(inspect.signature(brains.BrainRouter._call).parameters)[:3] == ["self", "pid", "messages"]
    assert brains.PROVIDERS["ollama"].tier == "local"
    router = brains.BrainRouter()
    assert privatename.install(router) is True and router._private_name


def test_the_background_lane_is_wrapped_too():
    from syrax import background

    assert background.lane_router()._private_name


def test_something_that_is_no_router_is_left_alone():
    assert privatename.install(object()) is False
