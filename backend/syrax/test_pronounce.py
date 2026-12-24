"""pronounce.py (2026-12-24): the owner's list of how a name is said changes what the voice is given, nothing else."""

import os

from syrax import pronounce, voice


def rules(text):
    return pronounce.compiled(pronounce.parse(text))


def test_pairs_are_read_and_notes_and_broken_lines_left_out():
    text = "# names\nnginx = engine x\n\nSaimun=Sai-moon\nno pair here\n = nothing\nword =\n" + "x" * 90 + " = long\n"
    assert pronounce.parse(text) == [("nginx", "engine x"), ("Saimun", "Sai-moon")]


def test_whole_words_any_capitals():
    r = rules("nginx = engine x\nSQL = sequel")
    assert pronounce.apply("Restart NGINX, then nginx-proxy and the SQL server.", r) == "Restart engine x, then engine x-proxy and the sequel server."
    assert pronounce.apply("MySQL and SQLite stay as they are.", r) == "MySQL and SQLite stay as they are."  # inside a word


def test_the_longer_entry_wins_and_a_dotted_name_is_one_word():
    r = rules("node = nohd\nnode.js = node J S")
    assert pronounce.apply("Use node.js here, node there.", r) == "Use node J S here, nohd there."


def test_what_is_spoken_is_taken_as_written():
    assert pronounce.apply(r"say C++ now", rules(r"C++ = C plus plus \1")) == r"say C plus plus \1 now"


def test_no_file_changes_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("SYRAX_PRONOUNCE_FILE", str(tmp_path / "none.txt"))
    assert pronounce.rules() is None and voice.speakable("Restart nginx.") == "Restart nginx."


def test_the_voice_gets_the_owners_way_and_a_changed_file_is_read_again(tmp_path, monkeypatch):
    f = tmp_path / "pronounce.txt"
    monkeypatch.setenv("SYRAX_PRONOUNCE_FILE", str(f))
    f.write_text("nginx = engine x\n", encoding="utf-8")
    assert voice.speakable("Restart **nginx** now.") == "Restart engine x now."
    f.write_text("nginx = en-jinx\n", encoding="utf-8")
    os.utime(f, (1_900_000_000, 1_900_000_000))  # a later change, whatever the clock's grain
    assert voice.speakable("Restart nginx now.") == "Restart en-jinx now."


def test_the_example_file_parses():
    from pathlib import Path

    example = Path(pronounce.__file__).resolve().parents[1] / "config" / "pronounce.example.txt"
    assert ("nginx", "engine x") in pronounce.parse(example.read_text(encoding="utf-8"))
