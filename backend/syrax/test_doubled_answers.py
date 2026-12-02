"""Live 2026-12-02 (stress test): answers written twice, a language re-ask answered with the instruction itself, and
the old answer with the new one glued on. claims.collapse_doubled / clean_reask clean what reaches the human."""

from syrax.claims import LANG_ASK_EN, LANG_ASK_BANGLISH, clean_reask, collapse_doubled

W = "আজ ঢাকা‑এর আবহাওয়া: পরিষ্কার আকাশ, বৃষ্টির সম্ভাবনা ০ %।"


def test_the_same_answer_twice_becomes_once():
    assert collapse_doubled(W + W) == W
    assert collapse_doubled("Done. " + "Done.") == "Done."
    assert collapse_doubled("Tomar priyo rong sobuj.\nTomar priyo rong sobuj.") == "Tomar priyo rong sobuj."


def test_other_answers_stay_as_they_are():
    for t in ("ha ha", "abcabc def", "391.", "The file holds 'x' and 'x'.", "pagol pagol pagol"):
        assert collapse_doubled(t) == t


def test_an_echoed_instruction_keeps_the_previous_answer():
    assert clean_reask(LANG_ASK_EN + LANG_ASK_EN, LANG_ASK_EN, "২০") == ""
    assert clean_reask(LANG_ASK_BANGLISH, LANG_ASK_BANGLISH, "x") == ""


def test_the_old_answer_glued_in_front_is_dropped():
    assert clean_reask("Quick brown foxes.Shiggo brown foxgula.", LANG_ASK_BANGLISH, "Quick brown foxes.") == "Shiggo brown foxgula."


def test_a_plain_reask_answer_passes():
    assert clean_reask("Tomar priyo rong sobuj.", LANG_ASK_BANGLISH, "Your favourite colour is green.") == "Tomar priyo rong sobuj."


def test_a_short_answer_that_is_a_word_of_the_ask_is_kept():
    assert clean_reask("ready", 'Answer in exactly this form: the single word "ready".', "") == "ready"
