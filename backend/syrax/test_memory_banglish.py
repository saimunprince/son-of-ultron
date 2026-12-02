"""Live 2026-12-02 (stress test): "mone rakho amar priyo rong lal. na na, nil. asole sobuj" was stored as an
observation, and an older "favourite colour is teal" preference answered the question. Asking in Banglish or Bengali
to remember is explicit, and British and American spellings name the same subject."""

from syrax import claims
from syrax.memory import MemoryStore


def store(tmp_path):
    return MemoryStore(tmp_path / "memory.json", tmp_path / "history.jsonl")


def test_a_banglish_remember_keeps_the_humans_word_and_replaces_the_old_value(tmp_path):
    m = store(tmp_path)
    m.remember("The human's favourite colour is teal.", "preference")
    said = "mone rakho amar priyo rong lal. na na, nil. asole sobuj, final. ekhon bolo amar priyo rong ki?"
    out = m.remember("The human's favorite color is green.", "preference", said=said)
    assert out.startswith("Updated memory"), out
    facts = m.facts()
    assert [(f["text"], f["type"]) for f in facts] == [("The human's favorite color is green.", "preference")]


def test_bengali_script_remember_is_explicit_too(tmp_path):
    m = store(tmp_path)
    out = m.remember("The human's birthday is in March.", "fact", said="মনে রাখো আমার জন্মদিন মার্চে")
    assert out.startswith("Remembered (fact)")


def test_without_a_remember_word_banglish_stays_an_observation(tmp_path):
    m = store(tmp_path)
    out = m.remember("The human likes tea.", "preference", said="ajke onek kaj ache")
    assert out.startswith("Stored as an observation")


def test_power_question_in_banglish_is_banglish():
    assert claims.banglish("2 er 10 ghat koto?")
    assert not claims.banglish("What is 2 to the power of 10?")
