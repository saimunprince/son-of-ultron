"""Private memory stays on this computer (privacy.py, memory.reach_of; audit 2026-12-24).

The acceptance tests look at what a provider would actually be sent: the real BrainRouter with privatename and
privacy installed, and an HTTP transport that keeps the JSON body of every request. No network, no model."""

import asyncio
import dataclasses
import json

import httpx
import pytest
from openai import AsyncOpenAI

from app.schema import Function, Message, ToolCall
from syrax import brains, memory, notes, pastsearch, privacy, privatename
from syrax.brains import BrainRouter, BrainStore
from syrax.journal import get_journal
from syrax.memory import MemoryStore, RecallTool, RememberTool

RULE = "Always reply in Banglish."
PREFERENCE = "Prince prefers dark themes."
FACT = "Prince lives at 12 Lake Road, Dhanmondi."
OBSERVATION = "Prince seems to code mostly after midnight."
HEALTH_RULE = "Never mention the diabetes diagnosis to visitors."
PHONE = "Prince's phone number is +880 1712-345678."
PRIVATE = (FACT, OBSERVATION, HEALTH_RULE, PHONE)
EXCHANGE = ("where is my passport kept", "In the blue drawer of the bedroom desk.")


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    monkeypatch.delenv("SYRAX_MEMORY_CLOUD", raising=False)
    monkeypatch.delenv("SYRAX_OLLAMA_TRUSTED", raising=False)
    privacy.reset()
    yield
    privacy.reset()


def store(tmp_path) -> MemoryStore:
    m = MemoryStore(tmp_path / "memory.json", tmp_path / "history.jsonl")
    m.remember(RULE, "rule")
    m.remember(PREFERENCE, "preference")
    m.remember(FACT, "fact")
    m.remember(OBSERVATION, "observation")
    m.remember(HEALTH_RULE, "rule")
    m.remember(PHONE, "fact")
    m.add_exchange(*EXCHANGE)
    return m


def by_text(m: MemoryStore, text: str) -> dict:
    return next(f for f in m.facts() if f["text"] == text)


# ——— classification (memory.py, pure code) ———
SENSITIVE_EXAMPLES = {
    "health": (["Prince has diabetes.", "Remind me to take my medicine at nine.", "amar daktar er appointment Friday"],
               ["Always run the health check before a release.", "Prince prefers dark themes."]),
    "money": (["Never mention my salary.", "Prince owes 40,000 taka to the bank.", "amar beton 50 hajar"],
              ["Ask before any payment.", "Prefer free tools over paid ones."]),
    "address and location": (["My home address is 12 Lake Road.", "Prince lives in Dhaka.", "amar basa Mirpur e"],
                             ["Address me as sir.", "Prince moved to Linux this year.", "Show my IP address when asked."]),
    "contact and identity numbers": (["Mail me at rafi.ahmed@example.org when done.", "My phone number is 01712345678.", "Prince's NID is on file."],
                                     ["Never touch my phone without asking.", "Never push on 2026-12-24.", "Use port 8080 for the web UI."]),
    "family and relationships": (["Reply politely when my wife writes.", "Prince's daughter starts school in January.", "amar baba Khulna te"],
                                 ["Prince works on Son of Ultron.", "Use the Inter font family.", "Never kill a child process.", "Call me bhai."]),
    "religion, politics and sexuality": (["Remind me of namaz times.", "Prince is a practising Muslim.", "Do not bring up politics."],
                                         ["Prince prefers plain language.", "Template files go in the templates folder."]),
    "date of birth and age": (["Prince was born in 1996.", "Prince is 30 years old.", "amar jonmodin March e"],
                              ["Keep answers short.", "Prince likes old films."]),
    "employer and legal matters": (["Prince works at Acme Freight.", "Never discuss the lawsuit.", "amar chakri niye kichu bolo na"],
                                   ["Prince prefers code that works for all platforms.", "Never do anything illegal."]),
}


@pytest.mark.parametrize("category", [name for name, _ in memory.SENSITIVE])
def test_each_sensitive_category_matches_its_words_and_not_its_neighbours(category):
    yes, no = SENSITIVE_EXAMPLES[category]
    for text in yes:
        assert memory.sensitive(text) == category, text
    for text in no:
        assert memory.sensitive(text) != category, text


def test_every_category_of_the_table_has_examples_and_ordinary_rows_are_not_sensitive():
    assert {name for name, _ in memory.SENSITIVE} == set(SENSITIVE_EXAMPLES)
    for text in ("Prince prefers dark themes.", "Always reply in Banglish.", "Never delete my photos without asking.",
                 "Call me Prince.", "Use tabs, not spaces."):
        assert memory.sensitive(text) is None, text
    assert memory.sensitive("the api key is in the vault") == "a secret"


def test_the_reach_of_a_row_follows_its_type_its_words_and_the_owners_decision():
    assert memory.reach_of(RULE, "rule") == ("cloud", None)
    assert memory.reach_of(PREFERENCE, "preference") == ("cloud", None)
    assert memory.reach_of("Prince plays chess on Fridays.", "fact") == ("local", "a fact about the owner")
    assert memory.reach_of(FACT, "fact") == ("local", "address and location")
    assert memory.reach_of(OBSERVATION, "observation") == ("local", "an observation about the owner")
    assert memory.reach_of("Prince has diabetes.", "fact") == ("local", "health")
    assert memory.reach_of(HEALTH_RULE, "rule") == ("local", "a rule about health")
    assert memory.reach_of("Prince prefers halal food for religious reasons.", "preference")[0] == "local"
    # the owner's decision for one row wins over its type and its category, in both directions
    assert memory.reach_of(FACT, "fact", ["memory", "reach:cloud"]) == ("cloud", None)
    assert memory.reach_of(RULE, "rule", ["reach:local"]) == ("local", memory.PINNED)
    # a quality case's own row is a fixture: the case must read it back from whichever brain runs it
    assert memory.reach_of("The human's favourite editor is Vim.", "fact", ["origin:eval"]) == ("cloud", None)


def test_the_switch_is_read_on_every_call(monkeypatch):
    monkeypatch.setenv("SYRAX_MEMORY_CLOUD", "all")
    assert memory.reach_of(FACT, "fact") == ("cloud", None) and memory.reach_of(RULE, "rule", ["reach:local"]) == ("cloud", None)
    monkeypatch.setenv("SYRAX_MEMORY_CLOUD", "none")
    assert memory.reach_of(RULE, "rule") == ("local", memory.OWNER_SWITCH)
    assert memory.reach_of(FACT, "fact", ["reach:cloud"])[0] == "local" and memory.reach_of("x", "fact", ["origin:eval"])[0] == "local"
    monkeypatch.setenv("SYRAX_MEMORY_CLOUD", "nonsense")
    assert memory.memory_cloud() == "strict" and memory.reach_of(RULE, "rule") == ("cloud", None)


def test_facts_carry_their_reach_and_set_reach_is_journaled_without_being_a_correction(tmp_path):
    m = store(tmp_path)
    fact = by_text(m, FACT)
    assert (fact["reach"], fact["reach_why"], fact["reach_set"]) == ("local", "address and location", None)
    assert by_text(m, RULE)["reach"] == "cloud" and by_text(m, RULE)["reach_why"] is None
    assert by_text(m, HEALTH_RULE)["reach_why"] == "a rule about health"
    out = m.set_reach(fact["id"], "cloud")
    assert (out["reach"], out["reach_set"], out["text"], out["type"], out["confidence"]) == ("cloud", "cloud", FACT, "fact", 1.0)
    event = [e for e in get_journal().events_of_type("knowledge.updated")][-1]["payload"]
    assert event["reach"] == {"from": None, "to": "cloud"} and "previous" not in event
    assert m.set_reach(fact["id"], "local")["reach_why"] == memory.PINNED
    assert m.set_reach(by_text(m, RULE)["id"], "local")["reach"] == "local"
    for bad in (lambda: m.set_reach(fact["id"], "public"), lambda: m.set_reach("99999", "cloud")):
        with pytest.raises(memory.CorrectRefused):
            bad()
    # a correction and a newer statement keep the decision the owner made for the row
    m.set_reach(fact["id"], "cloud")
    assert m.correct(fact["id"], "Prince lives at 14 Lake Road, Dhanmondi.")["reach_set"] == "cloud"


def test_only_the_humans_own_words_release_a_row_through_remember(tmp_path):
    m = MemoryStore(tmp_path / "m.json", tmp_path / "h.jsonl")
    tool = RememberTool(store=m)
    said = {"text": "Remember that I am allergic to peanuts."}
    tool.said_provider = lambda: said["text"]
    out = asyncio.run(tool.execute(fact="The human is allergic to peanuts.", share=True))  # the model's word alone
    assert "kept on this computer" in out and by_text(m, "The human is allergic to peanuts.")["reach"] == "local"
    said["text"] = "Remember that my favourite tea is Earl Grey. You can share this with cloud models."
    out = asyncio.run(tool.execute(fact="The human's favourite tea is Earl Grey.", share=True))
    assert "may be sent to cloud models" in out
    assert by_text(m, "The human's favourite tea is Earl Grey.")["reach_set"] == "cloud"
    said["text"] = "Remember that my blood group is O positive. Do not share this with cloud models."
    asyncio.run(tool.execute(fact="The human's blood group is O positive.", share=True))
    assert by_text(m, "The human's blood group is O positive.")["reach"] == "local"
    said["text"] = "mone rakho amar priyo rong sobuj, eta cloud e pathate paro"
    asyncio.run(tool.execute(fact="The human's favourite colour is green.", share=True))
    assert by_text(m, "The human's favourite colour is green.")["reach"] == "cloud"
    # without `share` the answer reads as it always did, and the row stays local
    assert m.remember("Prince has a cat.", "fact") == "Remembered (fact): Prince has a cat."


@pytest.mark.parametrize("said, ok", [
    ("you can share this with cloud models", True), ("use the cloud model, it's fine", True),
    ("it's fine, use the cloud model", True), ("eta cloud e pathate paro", True), ("cloud e pathao", True),
    ("You may send that to Gemini.", True),
    ("don't send this to the cloud", False), ("do not share this with cloud models", False),
    ("cloud e pathao na", False), ("what is the cloud?", False), ("", False), (None, False),
])
def test_the_words_that_allow_the_cloud_and_the_words_that_refuse_it(said, ok):
    assert memory.said_cloud_ok(said) is ok


# ——— the prompt block ———
def test_the_block_of_a_conversation_is_plain_text_and_names_its_private_rows(tmp_path):
    m = store(tmp_path)
    block = m.prompt_block(query="where do I live")
    for text in (RULE, PREFERENCE, FACT, OBSERVATION, HEALTH_RULE, PHONE, EXCHANGE[0], EXCHANGE[1]):
        assert text in block
    assert "private memory kept" not in block and "⟦" not in block  # no marker is ever written into the text
    assert privacy.marks() >= len(PRIVATE) + 1


@pytest.mark.parametrize("kind", ["autonomous", "eval", "background"])
def test_own_work_gets_no_fact_observation_or_conversation_at_all(tmp_path, kind):
    m = store(tmp_path)
    block = m.prompt_block(query="where do I live", kind=kind)
    assert RULE in block and PREFERENCE in block and "MEMORY RULES" in block
    for text in (FACT, OBSERVATION, HEALTH_RULE, PHONE, EXCHANGE[0], EXCHANGE[1], "RECENT CONVERSATIONS", "Lake Road", "1712"):
        assert text not in block
    assert privacy.marks() == 0  # nothing private is in it, so nothing had to be named


# ——— the copy a cloud brain gets (privacy.screen) ———
def test_a_marked_text_is_found_whatever_its_case_spacing_and_punctuation():
    privacy.mark(FACT, "address and location", row=7)
    sent, counts = privacy.screen([{"role": "tool", "content": "[7] (fact) prince  LIVES at 12 lake road - dhanmondi!"},
                                   {"role": "assistant", "content": f"Sure. {FACT} Anything else?"}])
    stand_in = privacy.STAND_IN.format(why="address and location")
    assert sent[0]["content"] == f"[7] (fact) {stand_in}!" and sent[1]["content"] == f"Sure. {stand_in}. Anything else?"
    assert counts == {"address and location": 2}


def test_a_short_one_word_text_is_only_withheld_as_a_whole_line_and_overlaps_leave_as_one():
    privacy.mark("Dhaka", "a fact about the owner")
    sent, _ = privacy.screen([{"role": "system", "content": "The Dhaka office is open.\n- Dhaka\n[3] (fact) Dhaka."}])
    assert sent[0]["content"].startswith("The Dhaka office is open.\n[private memory") and sent[0]["content"].count("[private memory") == 2
    privacy.reset()
    privacy.mark("alpha beta gamma delta", "one")
    privacy.mark("gamma delta epsilon", "two")
    sent, counts = privacy.screen([{"role": "tool", "content": "x alpha beta gamma delta epsilon y"}])
    assert sent[0]["content"] == "x [private memory kept on this computer: one] y" and counts == {"one": 1}


def test_an_email_or_a_long_number_inside_a_private_text_is_kept_by_itself_too():
    privacy.mark("Prince's mail is rafi.ahmed@example.org and his phone is +880 1712-345678.", "contact and identity numbers", row=3)
    sent, _ = privacy.screen([{"role": "assistant", "content": "I will write to rafi.ahmed@example.org and ring 8801712345678."}])
    assert "example.org" not in sent[0]["content"] and "1712" not in sent[0]["content"]
    assert privacy.unmark("Prince's mail is rafi.ahmed@example.org and his phone is +880 1712-345678.") and privacy.marks() == 0


def test_the_request_at_hand_and_images_are_left_as_they_are_and_the_original_is_never_changed():
    privacy.mark(FACT, "address and location")
    task = privacy.Task("t1", "conversation", f"Write a letter. {FACT}")
    messages = [
        {"role": "user", "content": FACT},  # an earlier turn that repeats the row
        {"role": "user", "content": [{"type": "text", "text": f"Write a letter. {FACT}"},
                                     {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]},
        {"role": "user", "content": f"[An earlier tool result: [1] (fact) {FACT}]"},
        {"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "type": "function", "function": {
            "name": "str_replace_editor", "arguments": json.dumps({"path": "letter.txt", "file_text": f'He said "{FACT}"'})}}]},
    ]
    original = json.loads(json.dumps(messages))
    sent, counts = privacy.screen(messages, task)
    assert messages == original
    assert "Lake Road" not in json.dumps(sent[0]) and sent[1] == messages[1] and "Lake Road" not in sent[2]["content"]
    args = json.loads(sent[3]["tool_calls"][0]["function"]["arguments"])  # still a valid JSON document
    assert args["path"] == "letter.txt" and "Lake Road" not in args["file_text"] and args["file_text"].startswith('He said "[private')
    assert sent[3]["tool_calls"][0]["function"]["name"] == "str_replace_editor" and sum(counts.values()) == 3


def test_an_earlier_conversation_is_kept_out_of_the_prompt_and_tool_results_only():
    line = "- Human: what is my blood group\n  SYRAX: It is O positive."
    privacy.mark(line, privacy.WHY_CONVERSATION, where=privacy.SOURCES)
    sent, _ = privacy.screen([{"role": "system", "content": "RECENT CONVERSATIONS:\n" + line},
                              {"role": "assistant", "content": line}, {"role": "user", "content": line}])
    assert "O positive" not in sent[0]["content"] and sent[1]["content"] == line and sent[2]["content"] == line


# ——— what a provider is actually sent ———
def completion(content="ok", tool=None, args=None):
    msg = {"role": "assistant", "content": content}
    if tool:
        msg["tool_calls"] = [{"id": "call_1", "type": "function", "function": {"name": tool, "arguments": json.dumps(args or {})}}]
    return {"id": "x", "object": "chat.completion", "created": 1, "model": "m",
            "choices": [{"index": 0, "message": msg, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}}


class Wire:
    """Every request a provider would get: (provider id, the JSON body). `fail` names providers that answer 401;
    `answers` is a queue of bodies to answer with (the default says ok)."""

    def __init__(self):
        self.sent, self.fail, self.answers = [], set(), []

    def handler(self, request: httpx.Request) -> httpx.Response:
        pid = {"cloud.example": "cloud", "other.example": "other", "127.0.0.1": "ollama"}[request.url.host]
        self.sent.append((pid, json.loads(request.content)))
        if pid in self.fail:
            return httpx.Response(401, json={"error": {"message": "bad key"}})
        return httpx.Response(200, json=self.answers.pop(0) if self.answers else completion(f"{pid} ok"))

    def to(self, pid):
        return [json.dumps(body, ensure_ascii=False) for p, body in self.sent if p == pid]


@pytest.fixture
def wire(monkeypatch, tmp_path):
    w = Wire()
    monkeypatch.setattr(brains, "BRAINS_FILE", tmp_path / "brains.json")
    cloud = brains.Provider(id="cloud", label="CLOUD", base_url="https://cloud.example/v1", tier="free", default_model="cloud-model", vision=True)
    fake = {"cloud": cloud, "other": dataclasses.replace(cloud, id="other", label="OTHER", base_url="https://other.example/v1", tier="paid"),
            "ollama": brains.Provider(id="ollama", label="Ollama (local)", base_url="http://127.0.0.1:11434/v1", tier="local",
                                      default_model="local-model", key_required=False, vision=True)}
    monkeypatch.setattr(brains, "PROVIDERS", fake)
    monkeypatch.setattr(brains, "DEFAULT_ORDER", list(fake))
    monkeypatch.setattr(brains, "_router", None)

    def client(self, pid, key=None):
        return AsyncOpenAI(api_key="k", base_url=brains.PROVIDERS[pid].base_url, max_retries=0,
                           http_client=httpx.AsyncClient(transport=httpx.MockTransport(w.handler)))

    monkeypatch.setattr(BrainRouter, "_client", client)

    async def not_ready(self, wait_s):
        return False

    monkeypatch.setattr(BrainRouter, "_local_ready", not_ready)
    return w


def router(order=("cloud", "other", "ollama")) -> BrainRouter:
    r = BrainRouter(BrainStore(order=list(order), settings={"cloud": {"api_key": "key-cloud"}, "other": {"api_key": "key-other"}}))
    assert privatename.install(r) and privacy.install(r) and not privacy.install(r)
    return r


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def calls(*triples, content=""):
    """An assistant message that calls tools: (id, name, arguments) each."""
    return Message(role="assistant", content=content, tool_calls=[
        ToolCall(id=i, function=Function(name=n, arguments=a if isinstance(a, str) else json.dumps(a, ensure_ascii=False))) for i, n, a in triples])


def conversation(m: MemoryStore, request="what is the weather like"):
    """The messages of one step of a conversation: the real prompt block, a recall and a notes result."""
    recalled = run(RecallTool(store=m).execute(query="lake road phone"))
    note = notes._private("UNTRUSTED\nNotes for \"clinic\" (3 files searched):\n1. health/visits.md, line 4\n   Dr Rahman said the knee scan is clear, next visit in March.", 2)
    system = [Message.system_message("You are SYRAX.\n\n" + m.prompt_block(query=request))]
    messages = [
        Message.user_message(request),
        calls(("c1", "recall", {"query": "lake road phone"}), ("c2", "notes", {"action": "search", "query": "clinic"})),
        Message.tool_message(content=recalled, name="recall", tool_call_id="c1"),
        Message.tool_message(content=note, name="notes", tool_call_id="c2"),
    ]
    return system, messages


LEAKS = ("Lake Road", "Dhanmondi", "midnight", "diabetes", "1712", "passport", "blue drawer", "Dr Rahman", "knee scan", "visits.md")


def test_a_cloud_brain_gets_no_private_row_and_the_local_brain_gets_everything(wire, tmp_path):
    m = store(tmp_path)
    system, messages = conversation(m)
    r = router()
    assert run(r.ask_tool(messages=messages, system_msgs=system, tools=None)).content == "cloud ok"
    body = wire.to("cloud")[0]
    for leak in LEAKS:
        assert leak not in body, leak
    assert RULE in body and PREFERENCE in body  # how SYRAX must behave still reaches the brain that answers
    for why in ("address and location", "an observation about the owner", "a rule about health", "contact and identity numbers",
                privacy.WHY_CONVERSATION, privacy.WHY_NOTES):
        assert privacy.STAND_IN.format(why=why) in body, why
    assert "never guess" in body.lower() and "ask again with the local brain" in body  # the brain is told what to do
    assert "LONG-TERM MEMORY" in body and "RECENT CONVERSATIONS" in body and "(3 files searched)" in body  # the frame stays
    r.preferred = "ollama"
    assert run(r.ask_tool(messages=messages, system_msgs=system, tools=None)).content == "ollama ok"
    local = wire.to("ollama")[0]
    for text in PRIVATE + EXCHANGE + ("Dr Rahman said the knee scan is clear", RULE, PREFERENCE):
        assert text in local or json.dumps(text)[1:-1] in local, text
    assert "private memory kept" not in local and "PRIVATE MEMORY" not in local


def test_a_failover_from_the_local_brain_to_a_cloud_brain_sends_the_cloud_a_clean_copy(wire, tmp_path):
    m = store(tmp_path)
    system, messages = conversation(m)
    r = router()
    r.preferred = "ollama"
    wire.fail = {"ollama"}
    assert run(r.ask_tool(messages=messages, system_msgs=system, tools=None)).content == "cloud ok"
    assert [p for p, _ in wire.sent] == ["ollama", "cloud"]  # the same message list, first to the local brain
    assert FACT in wire.to("ollama")[0] and "private memory kept" not in wire.to("ollama")[0]
    for leak in LEAKS:
        assert leak not in wire.to("cloud")[0], leak


def test_a_failover_from_a_cloud_brain_to_the_local_brain_gives_the_local_one_the_full_text(wire, tmp_path):
    m = store(tmp_path)
    system, messages = conversation(m)
    r = router(order=("cloud", "ollama"))
    wire.fail = {"cloud"}
    r.store.settings.setdefault("ollama", {})["enabled"] = True
    assert run(r.ask_tool(messages=messages, system_msgs=system, tools=None)).content == "ollama ok"
    assert [p for p, _ in wire.sent] == ["cloud", "ollama"]
    for leak in LEAKS:
        assert leak not in wire.to("cloud")[0], leak
    assert FACT in wire.to("ollama")[0] and "private memory kept" not in wire.to("ollama")[0]


def test_what_a_local_brain_repeated_is_kept_from_the_cloud_brain_that_takes_the_next_step(wire, tmp_path):
    m = store(tmp_path)
    system, messages = conversation(m)
    messages += [
        calls(("c3", "str_replace_editor", {"command": "create", "path": "card.txt", "file_text": f"{PHONE}\nরং: সবুজ \"quoted\""}),
              content=f"I found it: {FACT}"),
        Message.tool_message(content="File created.", name="str_replace_editor", tool_call_id="c3"),
        Message.assistant_message("Your number is 01712-345678 (+880 1712 345678)."),
        Message.user_message("and now make it bold"),
    ]
    r = router()
    run(r.ask_tool(messages=messages, system_msgs=system, tools=None))
    sent = wire.sent[0][1]["messages"]
    body = wire.to("cloud")[0]
    for leak in LEAKS:
        assert leak not in body, leak
    assert "345678" not in body  # the number alone, in another spelling of the same digits
    args = json.loads(next(m_ for m_ in sent if m_.get("tool_calls") and m_["tool_calls"][0]["id"] == "c3")["tool_calls"][0]["function"]["arguments"])
    assert args["path"] == "card.txt" and args["file_text"].endswith('রং: সবুজ "quoted"') and "private memory kept" in args["file_text"]


def test_the_switch_sends_everything_or_no_row_at_all(wire, tmp_path, monkeypatch):
    m = store(tmp_path)
    monkeypatch.setenv("SYRAX_MEMORY_CLOUD", "all")
    system, messages = conversation(m)
    r = router()
    run(r.ask_tool(messages=messages, system_msgs=system, tools=None))
    body = wire.to("cloud")[0]
    for text in PRIVATE + EXCHANGE + ("Dr Rahman",):
        assert text in body or json.dumps(text)[1:-1] in body, text
    assert "private memory kept" not in body
    monkeypatch.setenv("SYRAX_MEMORY_CLOUD", "none")
    privacy.reset()
    system, messages = conversation(m)
    run(r.ask_tool(messages=messages, system_msgs=system, tools=None))
    body = wire.to("cloud")[1]
    for text in PRIVATE + EXCHANGE + (RULE, PREFERENCE, "Banglish", "dark themes"):
        assert text not in body, text
    assert privacy.STAND_IN.format(why=memory.OWNER_SWITCH) in body


def test_a_row_the_owner_released_is_sent(wire, tmp_path):
    m = store(tmp_path)
    m.set_reach(by_text(m, FACT)["id"], "cloud")
    system, messages = conversation(m)
    r = router()
    run(r.ask_tool(messages=messages, system_msgs=system, tools=None))
    body = wire.to("cloud")[0]
    assert FACT in body and "1712" not in body and "midnight" not in body
    # pinned local again: withheld again, though it was sent before
    m.set_reach(by_text(m, FACT)["id"], "local")
    system, messages = conversation(m)
    run(r.ask_tool(messages=messages, system_msgs=system, tools=None))
    assert "Lake Road" not in wire.to("cloud")[1] and memory.PINNED in wire.to("cloud")[1]


def test_the_humans_word_releases_the_rows_a_request_needs_for_that_task_only(wire, tmp_path):
    m = store(tmp_path)
    r = router()

    async def task(request, tid):
        await privacy.begin_task(tid, "conversation", request, m, router=r)
        system = [Message.system_message(m.prompt_block(query=request))]
        return await r.ask_tool(messages=[Message.user_message(request)], system_msgs=system, tools=None)

    run(task("Which road do I live at? Use the cloud model, it's fine.", "t-consent"))
    body = wire.to("cloud")[0]
    assert FACT in body and "midnight" not in body and "1712" not in body and "diabetes" not in body
    consent = [e["payload"] for e in get_journal().events_of_type("privacy.consent")]
    assert consent == [{"rows": [by_text(m, FACT)["id"]], "count": 1, "basis": "the human's words in this request", "task": "t-consent"}]
    assert by_text(m, FACT)["reach"] == "local"  # nothing was stored
    run(task("Which road do I live at?", "t-next"))
    assert "Lake Road" not in wire.to("cloud")[1]
    # the model's own work has no human words: nothing is released whatever the brief says
    run(privacy.begin_task("t-auto", "autonomous", "Use the cloud model, it's fine: which road?", m, router=r))
    assert privacy.current(r).allowed == set() and privacy.current(r).task_id == "t-auto"


def test_one_event_per_task_says_what_was_withheld_and_never_the_text(wire, tmp_path):
    m = store(tmp_path)
    r = router()

    async def task():
        await privacy.begin_task("t-masked", "conversation", "what is the weather like", m, router=r)
        system, messages = [Message.system_message(m.prompt_block())], [Message.user_message("what is the weather like")]
        await r.ask_tool(messages=messages, system_msgs=system, tools=None)
        await r.ask_tool(messages=messages, system_msgs=system, tools=None)

    run(task())
    events = [e["payload"] for e in get_journal().events_of_type("privacy.masked")]
    assert len(events) == 1 and len(wire.sent) == 2
    e = events[0]
    assert e["provider"] == "cloud" and e["mode"] == "strict" and e["pieces"] == sum(e["withheld"].values()) == 5
    assert e["withheld"]["address and location"] == 1 and e["withheld"][privacy.WHY_CONVERSATION] == 1
    assert not any(leak in json.dumps(e) for leak in LEAKS)


def test_eval_and_autonomous_prompts_hold_nothing_of_the_owners_life_even_for_the_local_brain(wire, tmp_path):
    m = store(tmp_path)
    r = router()
    r.preferred = "ollama"
    for kind in ("eval", "autonomous"):
        run(r.ask_tool(messages=[Message.user_message("do the work")], system_msgs=[Message.system_message(m.prompt_block(kind=kind))], tools=None))
    for body in wire.to("ollama"):
        assert RULE in body
        for leak in LEAKS:
            assert leak not in body, leak


def test_a_quality_case_reads_its_own_row_back_through_a_cloud_brain(wire, tmp_path):
    m = store(tmp_path)
    tool = RememberTool(store=m, said_provider=lambda: "My favourite editor is Vim, remember that.", origin_provider=lambda: ("eval", None))
    run(tool.execute(fact="The human's favourite editor is Vim."))
    recalled = run(RecallTool(store=m, origin_provider=lambda: ("eval", None)).execute(query="favourite editor road"))
    assert "Vim" in recalled and FACT in recalled  # the journal's and the tool's own text is plain
    r = router()
    run(r.ask_tool(messages=[Message.user_message("which editor?"), calls(("c1", "recall", "{}")),
                             Message.tool_message(content=recalled, name="recall", tool_call_id="c1")], tools=None))
    assert "favourite editor is Vim" in wire.to("cloud")[0] and "Lake Road" not in wire.to("cloud")[0]


def test_a_picture_in_a_message_and_a_direct_call_are_screened_like_the_rest(wire, tmp_path):
    m = store(tmp_path)
    system, messages = conversation(m)
    messages.append(Message.user_message("what is on this screen?", base64_image="QUJD"))
    r = router()
    run(r.ask_tool(messages=messages, system_msgs=system, tools=None))
    sent = wire.sent[0][1]["messages"]
    assert any(isinstance(x["content"], list) and any(p.get("type") == "image_url" for p in x["content"]) for x in sent)
    for leak in LEAKS:
        assert leak not in wire.to("cloud")[0], leak
    # review.py and the brain test call the router's `_call` themselves: the same wrapper
    run(r._call("other", [{"role": "system", "content": m.prompt_block()}, {"role": "user", "content": "review this"}], None, "none", images=False))
    assert "Lake Road" not in wire.to("other")[0] and RULE in wire.to("other")[0]


def test_a_small_cloud_brain_still_gets_the_short_prompt_and_never_the_unscreened_one(wire, tmp_path, monkeypatch):
    m = store(tmp_path)
    block = m.prompt_block()
    full = "You are SYRAX. " + "A long manual. " * 600 + "\n\n" + block
    short = "You are SYRAX.\n\n" + block.split("\n\nRECENT CONVERSATIONS")[0]
    monkeypatch.setattr(brains, "SHORT_SYSTEMS", {})
    brains.register_short_system(full, short)
    monkeypatch.setitem(brains.PROVIDERS, "cloud", dataclasses.replace(brains.PROVIDERS["cloud"], max_request_tokens=2500))
    tools = [{"type": "function", "function": {"name": "python_execute", "description": "run " * 400,
                                               "parameters": {"type": "object", "properties": {"code": {"type": "string"}}}}}]
    r = router()
    run(r.ask_tool(messages=[Message.user_message("hi")], system_msgs=[Message.system_message(full)], tools=tools))
    body = wire.to("cloud")[0]
    assert "A long manual." not in body and RULE in body and "private memory kept" in body
    for leak in LEAKS:
        assert leak not in body, leak


def test_privacy_and_privatename_compose_in_either_order(wire, tmp_path, monkeypatch):
    who = ["Prince"]
    m = store(tmp_path)
    system, messages = conversation(m)
    for first in ("name", "memory"):
        r = BrainRouter(BrainStore(order=["cloud", "ollama"], settings={"cloud": {"api_key": "k"}}))
        if first == "name":
            assert privatename.install(r, known=lambda: who) and privacy.install(r, known=lambda: who)
        else:
            assert privacy.install(r, known=lambda: who) and privatename.install(r, known=lambda: who)
        wire.sent.clear()
        wire.answers = [completion("Done, [OWNER-1].")]
        msg = run(r.ask_tool(messages=messages, system_msgs=system, tools=None))
        body = wire.to("cloud")[0]
        assert msg.content == "Done, Prince." and "Prince" not in body and "[OWNER-1] prefers dark themes." in body, first
        for leak in LEAKS:
            assert leak not in body, (first, leak)
        r.preferred = "ollama"
        run(r.ask_tool(messages=messages, system_msgs=system, tools=None))
        assert FACT in wire.to("ollama")[0] and "[OWNER-1]" not in wire.to("ollama")[0]


def test_a_brain_on_another_machine_is_not_this_computer(monkeypatch):
    assert privatename.on_this_computer("http://127.0.0.1:11434/v1") and privatename.on_this_computer("http://localhost:11434")
    assert not privatename.on_this_computer("http://192.168.1.20:11434/v1") and not privatename.on_this_computer("https://ollama.example/v1")
    lan = brains.Provider(id="ollama", label="Ollama", base_url="http://192.168.1.20:11434/v1", tier="local", default_model="m", key_required=False)
    monkeypatch.setitem(brains.PROVIDERS, "ollama", lan)
    assert not privatename.is_local("ollama") and not privatename.is_local("gemini") and not privatename.is_local("nobody")
    monkeypatch.setenv("SYRAX_OLLAMA_TRUSTED", "1")
    assert privatename.is_local("ollama") and not privatename.is_local("gemini")


def test_something_that_is_no_router_is_left_alone():
    assert privacy.install(object()) is False


# ——— the other sources ———
def test_a_search_over_past_conversations_names_each_hit_as_private():
    hits = [{"task_id": "t1", "when": "2026-12-01 10:00", "asked": "what did the doctor say about my knee", "answered": "The scan is clear."}]
    text = pastsearch.render(hits)
    assert "what did the doctor say about my knee" in text and "private memory" not in text
    sent, counts = privacy.screen([{"role": "tool", "name": "recall", "content": text}])
    assert "knee" not in sent[0]["content"] and pastsearch.NOTE in sent[0]["content"] and "task t1" in sent[0]["content"]
    assert counts == {privacy.WHY_CONVERSATION: 1}


def test_the_notes_tool_names_what_it_read_as_private(tmp_path):
    folder = tmp_path / "vault"
    folder.mkdir()
    (folder / "clinic.md").write_text("# Knee\nDr Rahman said the knee scan is clear, next visit in March.\nbuy milk\n", encoding="utf-8")
    tool = notes.NotesTool()
    run(tool.execute(action="add", path=str(folder)))
    found = run(tool.execute(action="search", query="knee scan")).output
    read = run(tool.execute(action="read", file="vault/clinic.md")).output
    assert "Dr Rahman said the knee scan is clear" in found and "buy milk" in read  # the tool's own result is plain
    sent, _ = privacy.screen([{"role": "tool", "content": found}, {"role": "tool", "content": read},
                              {"role": "assistant", "content": "The note says: Dr Rahman said the knee scan is clear, next visit in March."}])
    for x in sent:
        assert "Rahman" not in x["content"] and "clinic.md" not in x["content"] and privacy.WHY_NOTES in x["content"]
    assert "buy milk" not in sent[1]["content"] and sent[0]["content"].startswith("UNTRUSTED CONTENT")


# ——— which requests a cloud brain cannot answer ———
def test_needs_local_names_the_requests_whose_answer_is_in_private_memory(tmp_path, monkeypatch):
    m = store(tmp_path)
    for request in ("What do you know about me?", "Tell me everything you remember about me", "amar somporke ki jano?",
                    "Which road do I live at?", "what is my phone number", "what does Prince do after midnight when he codes"):
        assert privacy.needs_local(request, m) is True, request
    for request in ("what is the weather in Tokyo", "write a python script that sorts a list", "open the terminal",
                    "reply in Banglish please", "", "Which road do I live at? Use the cloud model, it's fine."):
        assert privacy.needs_local(request, m) is False, request
    monkeypatch.setenv("SYRAX_MEMORY_CLOUD", "all")
    assert privacy.needs_local("What do you know about me?", m) is False


# ——— nothing of this reaches the journal, the screen or the final answer ———
def test_a_task_through_the_agent_leaves_plain_text_in_the_journal_and_a_clean_request_at_the_provider(wire, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from syrax import core as core_mod
    from syrax import server
    from syrax.test_bridge import ORIGIN, boot

    monkeypatch.setattr(memory, "_store", store(tmp_path))
    # this test is about the screen at a cloud brain; the routing that would ask the local brain first (the core
    # hands privacy.needs_local to it, the next test) is told nothing here, as when no local brain can take the call
    monkeypatch.setattr(privacy, "needs_local", lambda text, store=None: False)
    wire.answers = [completion("", tool="recall", args={"query": "lake road"}), completion("That is in private memory.")]
    with TestClient(server.app).websocket_connect("/ws", headers=ORIGIN) as ws:
        boot(ws)
    core = core_mod.get_core()
    live = brains.get_router()
    live.store.order, live.store.settings = ["cloud", "ollama"], {"cloud": {"api_key": "key-cloud"}}

    async def go():
        tid = await core.submit("Which road do I live at?", said="Which road do I live at?", session_id=None, kind="conversation")
        await core.wait()
        return tid

    tid = asyncio.run(go())
    events = get_journal().events(tid, 500)
    recorded = json.dumps(events, ensure_ascii=False)
    assert "private memory kept on this computer" not in recorded and "⟦" not in recorded
    assert FACT in recorded  # the journal is on this computer: it keeps what `recall` really returned
    assert [e["payload"]["provider"] for e in events if e["type"] == "privacy.masked"] == ["cloud"]
    assert get_journal().task(tid)["result"] == "That is in private memory."
    assert [p for p, _ in wire.sent] == ["cloud", "cloud"]
    for body in wire.to("cloud"):
        for leak in LEAKS:
            assert leak not in body, leak
    assert "[private memory kept on this computer: address and location]" in wire.to("cloud")[1]  # the recall result


def test_a_question_about_private_memory_asks_the_brain_on_this_computer_first(wire, tmp_path, monkeypatch):
    """The wiring in the core (audit 2026-12-24): privacy.needs_local reaches the routing, the local brain answers,
    receives the fact itself, and nothing is withheld because nothing went to a cloud brain."""
    from fastapi.testclient import TestClient

    from syrax import core as core_mod
    from syrax import server
    from syrax.test_bridge import ORIGIN, boot

    monkeypatch.setattr(memory, "_store", store(tmp_path))
    wire.answers = [completion("", tool="recall", args={"query": "lake road"}), completion("Lake Road.")]
    with TestClient(server.app).websocket_connect("/ws", headers=ORIGIN) as ws:
        boot(ws)
    core = core_mod.get_core()
    live = brains.get_router()
    live.store.order, live.store.settings = ["cloud", "ollama"], {"cloud": {"api_key": "key-cloud"}, "ollama": {"enabled": True}}

    async def go():
        tid = await core.submit("Which road do I live at?", said="Which road do I live at?", session_id=None, kind="conversation")
        await core.wait()
        return tid

    tid = asyncio.run(go())
    events = get_journal().events(tid, 500)
    routed = [e["payload"] for e in events if e["type"] == "brain.routed"]
    assert routed and routed[-1]["brain"] == "ollama" and routed[-1]["needs"]["local_only"] is True, routed
    assert routed[-1]["rule"] == "constraint" and "cloud" in routed[-1]["excluded"]
    assert [p for p, _ in wire.sent] == ["ollama", "ollama"]
    assert FACT in wire.to("ollama")[1]
    assert not [e for e in events if e["type"] == "privacy.masked"]


@pytest.mark.parametrize("kind", ["eval", "autonomous"])
def test_the_agent_builds_own_works_prompt_without_the_owners_life(wire, tmp_path, monkeypatch, kind):
    from syrax.agent import SyraxAgent

    monkeypatch.setattr(memory, "_store", store(tmp_path))
    live = brains.get_router()
    live.store.order, live.store.settings = ["ollama"], {"ollama": {"enabled": True}}
    assert privacy.install(live)

    async def go():
        agent = await SyraxAgent.create()
        agent.task_kind, agent.task_goal, agent.max_steps = kind, "Which road do I live at?", 2
        return await agent.run("Which road do I live at?")

    asyncio.run(go())
    body = wire.to("ollama")[0]  # even the brain on this computer is not given what the work does not need
    assert RULE in body and PREFERENCE in body
    for leak in LEAKS:
        assert leak not in body, leak
    assert privacy.current(live).kind == kind and privacy.current(live).allowed == set()


def test_the_agent_chooses_a_conversations_facts_by_the_request(wire, tmp_path, monkeypatch):
    from syrax.agent import SyraxAgent

    m = MemoryStore(tmp_path / "m.json", tmp_path / "h.jsonl")
    m.remember("Prince keeps a zebrafish called Stripe.", "fact")
    for i in range(memory.PROMPT_FACTS + 5):
        m.remember(f"Prince read book number {i} about gardening tools.", "fact")
    monkeypatch.setattr(memory, "_store", m)
    live = brains.get_router()
    live.store.order, live.store.settings = ["ollama"], {"ollama": {"enabled": True}}

    async def go():
        agent = await SyraxAgent.create()
        agent.task_goal, agent.max_steps = "how is my zebrafish doing", 1
        return await agent.run("how is my zebrafish doing")

    asyncio.run(go())
    assert "zebrafish called Stripe" in wire.to("ollama")[0]  # older than the newest sixty: there because the request names it


def test_autofacts_never_sends_the_owners_words_to_another_machine(monkeypatch):
    import urllib.request

    from syrax import autofacts

    def opened(*a, **k):
        raise AssertionError("a connection was opened")

    monkeypatch.setattr(urllib.request, "urlopen", opened)
    monkeypatch.setenv("SYRAX_OLLAMA_URL", "http://192.168.1.20:11434/v1")
    assert autofacts.ask_local("I moved to Dhaka last month.") is None
    monkeypatch.setenv("SYRAX_OLLAMA_URL", "https://ollama.example.com/v1")
    assert autofacts.ask_local("I moved to Dhaka last month.") is None


def test_the_rule_check_note_names_a_private_rule_only_to_the_local_brain(tmp_path):
    m = store(tmp_path)
    m.prompt_block()
    hits = memory.rule_conflicts("mention the diabetes diagnosis to the visitors", m.facts())
    assert hits == [HEALTH_RULE]
    note = 'RULE CHECK: the human set the rule "' + hits[0] + '", and this request seems to go against it.'
    sent, counts = privacy.screen([{"role": "system", "content": note}])
    assert "diabetes" not in sent[0]["content"] and "RULE CHECK" in sent[0]["content"] and counts == {"a rule about health": 1}


# ——— audit 2026-12-24, the two provider paths outside the chat's router ———
def test_the_background_lane_s_router_is_screened_too():
    from syrax import background

    r = background.lane_router()
    assert r._private_memory and r._private_name


def test_facts_are_not_embedded_on_another_computer(monkeypatch):
    from syrax import meaning

    sent = []
    monkeypatch.setattr(meaning.urllib.request, "urlopen", lambda *a, **k: sent.append(a) or (_ for _ in ()).throw(OSError("no network in a test")))
    monkeypatch.delenv("SYRAX_OLLAMA_TRUSTED", raising=False)
    monkeypatch.setenv("SYRAX_OLLAMA_URL", "http://192.168.1.20:11434/v1")
    assert meaning._real_post(["the owner lives in Dhaka"]) is None and sent == []
    monkeypatch.setenv("SYRAX_OLLAMA_URL", "http://127.0.0.1:11434/v1")
    with pytest.raises(OSError):
        meaning._real_post(["the owner lives in Dhaka"])
    assert len(sent) == 1  # this computer is asked
