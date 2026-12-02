"""Live 2026-12-02 (triage of 36 BLOCKED objectives): a known limitation whose research was BLOCKED came back the
next week, twice each for two subjects. A blocked research counts as researched until RESEARCHED_FOR_S ends."""

from syrax import limits
from syrax.journal import Journal
from syrax.test_hunting_quiets_loops import KNOWN
from syrax.test_limits import FakeSelf


def test_a_blocked_research_is_not_offered_again(tmp_path, monkeypatch):
    j = Journal(tmp_path / "j.db")
    monkeypatch.setenv("SYRAX_REPRO", "1")
    first = limits.choose(j, FakeSelf(KNOWN))
    j.update_objective_sync(first["objective_id"], status="BLOCKED", note="two attempts, nothing changed")
    assert limits.researched_subjects(j) == {first["subject"]}
    second = limits.choose(j, FakeSelf(KNOWN))
    assert second is not None and second["subject"] != first["subject"]
