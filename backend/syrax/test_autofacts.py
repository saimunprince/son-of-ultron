"""Auto facts (2026-12-15): lasting facts from the human's own words, kept only when the model can point at them.
The local model is faked; no model is ever called here."""

import asyncio
import json

import pytest

from syrax import autofacts, memory
from syrax.journal import Journal


@pytest.fixture
def kit(tmp_path, monkeypatch):
    monkeypatch.setenv("SYRAX_AUTO_MEMORY", "1")
    j = Journal(tmp_path / "j.db")
    store = memory.MemoryStore(tmp_path / "m.json", tmp_path / "h.jsonl")
    store._journal = lambda: j
    return j, store


def answer(*facts):
    return lambda said: json.dumps({"facts": [dict(zip(("text", "type", "quote"), f)) for f in facts]})


def texts(store):
    return sorted(f["text"] for f in store.facts())


@pytest.mark.parametrize("said,read", [
    ("I moved to Dhaka last month, can you find me a good dentist there?", True),
    ("ami Rajshahi te thaki, amar ekta dokan ache", True),
    ("from now on always reply to me in short bullet points", True),
    ("can you check why my script fails with a KeyError", False),   # asks, tells nothing
    ("what is the capital of France", False), ("thanks", False), ("my bad", False),
    ("my api key is abc123, store it please", False),                # a secret is never read
])
def test_only_requests_that_tell_something_about_the_human_are_read(said, read):
    assert autofacts.worth_reading(said) is read


def test_a_fact_in_the_humans_words_is_kept_with_its_origin(kit):
    j, store = kit
    said = "I moved to Dhaka last month, can you find me a good dentist there?"
    out = autofacts.extract(said, j, store, ask=answer(("The owner moved to Dhaka last month.", "fact", "I moved to Dhaka last month")))
    assert out == {"kept": [{"text": "The owner moved to Dhaka last month."}], "skipped": None}
    row = store.facts()[0]
    assert row["type"] == "fact" and "taken automatically" in row["basis"]
    # the same fact again updates the row instead of adding one
    autofacts.extract(said, j, store, ask=answer(("The owner moved to Dhaka last month.", "fact", "I moved to Dhaka last month")))
    assert len(store.facts()) == 1


def test_what_the_model_cannot_point_at_is_never_kept(kit):
    j, store = kit
    said = "summarise this for me: The owner of the company, Mr Karim, lives in Chittagong and loves golf."
    out = autofacts.extract(said, j, store, ask=answer(
        ("The owner loves golf.", "preference", "loves golf"),                                   # not first person
        ("The owner lives in Chittagong.", "fact", "Mr Karim, lives in Chittagong"),             # somebody else
        ("The owner is rich.", "fact", "I am rich"),                                             # words that are not in the message
        ("The owner wants a summary.", "fact", "")))                                             # no quote at all
    assert out["kept"] == [] and store.facts() == []


def test_banglish_is_kept_in_the_humans_own_words_not_the_models_reading(kit):
    j, store = kit
    said = "amar priyo rong sobuj ar ami cha khete bhalobashi"
    out = autofacts.extract(said, j, store, ask=answer(("The owner's favorite person is Sobuj.", "preference", "Amar priyo rong  sobuj")))
    assert texts(store) == ['The owner said: "amar priyo rong sobuj"'] and out["kept"][0]["text"].startswith("The owner said")


def test_secrets_limits_and_a_missing_model(kit):
    j, store = kit
    said = "I live in Sylhet and my wifi router is in the hall, also I like tea and I like rain and I like cats"
    many = answer(*[(f"The owner likes {w}.", "preference", f"I like {w}") for w in ("tea", "rain", "cats")],
                  ("The owner lives in Sylhet.", "fact", "I live in Sylhet"))
    assert len(autofacts.extract(said, j, store, ask=many)["kept"]) == autofacts.MAX_PER_REQUEST
    j.set_meta(autofacts.DAY_KEY, __import__("time").strftime("%Y-%m-%d") + f":{autofacts.MAX_PER_DAY}")
    assert autofacts.extract(said, j, store, ask=many)["skipped"] == "daily limit"
    j.set_meta(autofacts.DAY_KEY, "")
    assert autofacts.extract(said, j, store, ask=lambda s: None)["skipped"] == "no local model"
    for junk in ("not json", '{"facts": "none"}', '{"facts": [{"text": "x"}]}', ""):
        assert autofacts.extract(said, j, store, ask=lambda s, a=junk: a)["kept"] == []
    before = texts(store)
    leak = "I keep my door code written down, my pin code is on the fridge"
    out = autofacts.extract(leak, j, store, ask=answer(("The owner's code is on the fridge.", "fact", "my pin code is on the fridge")))
    assert out["kept"] == [] and texts(store) == before


def test_the_background_step_journals_and_tells_the_ui_and_never_raises(kit, monkeypatch):
    j, store = kit
    seen = []

    async def broadcast(e):
        seen.append(e)

    said = "I work as a Laravel developer, fix this bug for me"
    out = asyncio.run(autofacts.after(said, j, None, broadcast, ask=answer(("The owner works as a Laravel developer.", "fact", "I work as a Laravel developer")), store=store))
    assert out["kept"] and seen[0]["type"] == "notice" and "Noted: The owner works as a Laravel developer." in seen[0]["text"]
    ev = j.events_of_type("memory.auto", limit=5)
    assert ev[0]["payload"]["kept"] == [{"text": "The owner works as a Laravel developer."}]

    def boom(s):
        raise RuntimeError("model crashed")

    assert asyncio.run(autofacts.after(said, j, None, broadcast, ask=boom, store=store))["skipped"] == "error"
    monkeypatch.setenv("SYRAX_AUTO_MEMORY", "0")
    assert asyncio.run(autofacts.after(said, j, None, broadcast, ask=boom, store=store))["skipped"] == "off"
