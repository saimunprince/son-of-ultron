"""Live 2026-12-02 (stress test): a Banglish count was not seen as a count, a reminder's words were translated, and a
long message was retyped into code instead of read from its saved file."""

from syrax import claims
from syrax.reminders import RemindTool


def test_banglish_and_bengali_counts_are_counts():
    for q in ("ei text e 'pagol' shobdo koybar ache gune bolo", "koto bar ache?", "কয়বার আছে গুনে বলো"):
        assert claims.COUNT_ASK.search(q), q
    assert not claims.COUNT_ASK.search("ei file ta pore summary dao")


def test_the_long_message_note_says_never_retype_it():
    note = claims.PASTE_NOTE.format(chars=9000, lines=1, path="/w/pasted/x.txt")
    assert "/w/pasted/x.txt" in note and "never copy the text into your code" in note


def test_a_reminders_words_stay_the_humans():
    assert "never translated" in RemindTool().parameters["properties"]["text"]["description"]


def test_a_banglish_request_full_of_code_words_is_banglish():
    q = ("workspace/pagol/slow.py e emon script likho jeta 1 theke 5 print kore, prottek ta 1 second por por, tarpor "
         "chaliye output dekhao. 3 second por bondho kore dio")
    assert claims.banglish(q)
    for en in ("Write a script that prints 1 to 5 and run it, then show the output.",
               "Please summarize the README and list the open issues in the tracker for me."):
        assert not claims.banglish(en)
