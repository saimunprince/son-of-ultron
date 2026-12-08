"""Stress round 5, 2026-12-08: what the live run showed, fixed in claims.py and permissions.py."""

import time

from syrax import claims
from syrax.permissions import Decision, question


def test_a_relative_path_is_not_read_as_an_absolute_one(tmp_path):
    goal = ("backend/workspace/stress5 folder e ... hisab kore backend/workspace/stress5/report.md e ekta markdown "
            "table e likho")
    assert claims.unwritten_targets(goal, time.time()) == []
    goal2 = "backend/workspace/stress5/note.txt e ei text ta likho hubohu"
    assert claims.unwritten_targets(goal2, time.time()) == []
    target = tmp_path / "out.md"
    assert claims.unwritten_targets(f"{target} e ekta table likho", time.time()) == [str(target)]


def test_banglish_words_of_the_round():
    assert claims.banglish("stress5 folder e kotogulo file ache ar shobcheye boro file konta?")


def test_an_answer_without_words_is_in_no_language():
    assert claims.banglish("3.24", share=0.08, hits=1)
    assert not claims.banglish("3.24")  # a request: no
    assert not claims.banglish("", share=0.08, hits=1)
    assert not claims.banglish("The average is 3.24.", share=0.08, hits=1)


def test_the_permission_question_reads_as_a_sentence():
    fields = Decision.__dataclass_fields__ if hasattr(Decision, "__dataclass_fields__") else {}
    d = Decision(**{k: v for k, v in {"tool": "python_execute", "reason": "deletes files", "targets": ["/tmp/x.md"],
                                      "level": "DESTRUCTIVE", "allowed": False}.items() if not fields or k in fields})
    q = question(d)
    assert "`python_execute` deletes files -> /tmp/x.md" in q and "would deletes" not in q
