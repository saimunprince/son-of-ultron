"""Live 2026-12-04 (daily quality, research_report): the request said "write it ... into /.../ethanol.md", the answer
came in the chat and the file was never written. claims.unwritten_targets finds such files; the agent asks once."""

import os
import time

from syrax.claims import unwritten_targets


def test_a_file_asked_for_and_never_written_is_found(tmp_path):
    target = tmp_path / "report" / "ethanol.md"
    goal = f"Research the boiling point of ethanol at sea level and write it, with one source URL, into {target}."
    assert unwritten_targets(goal, time.time()) == [str(target)]


def test_a_written_file_is_not(tmp_path):
    start = time.time()
    target = tmp_path / "out.md"
    target.write_text("78.37 C")
    assert unwritten_targets(f"Save the result to {target}", start) == []


def test_an_old_file_not_changed_this_task_is(tmp_path):
    target = tmp_path / "old.md"
    target.write_text("x")
    os.utime(target, (time.time() - 3600, time.time() - 3600))
    assert unwritten_targets(f"write the summary into {target}", time.time()) == [str(target)]


def test_a_file_only_read_is_never_flagged(tmp_path):
    src = tmp_path / "notes.json"
    src.write_text("{}")
    os.utime(src, (time.time() - 3600, time.time() - 3600))
    assert unwritten_targets(f"In {src}, who is the owner? Reply with the name only.", time.time()) == []
    assert unwritten_targets(f"Read {src} and tell me the owner.", time.time()) == []


def test_banglish_write_request(tmp_path):
    target = tmp_path / "primes.txt"
    assert unwritten_targets(f"{target} e prime gulo likho", time.time()) == [str(target)]
