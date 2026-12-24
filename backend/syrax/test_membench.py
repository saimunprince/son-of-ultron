"""Audit 2026-12-24: the memory retrieval benchmark (membench.py) gives the same numbers every time, on a journal of
its own, and the word ranking of today is not worse than the count of shared words it replaced."""

from syrax import membench, memory
from syrax.journal import get_journal


def test_the_numbers_are_reproducible_and_the_new_ranking_is_not_worse(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    first = membench.run(lambda: membench.temp_store(tmp_path / "a"))
    second = membench.run(lambda: membench.temp_store(tmp_path / "b"))
    assert first == second
    assert first["facts"] == len(membench.FACTS) >= 40 and first["queries"] == len(membench.QUERIES) >= 40
    assert first["embedder"] == "fake" and first["answered"] == first["queries"]
    base, words, hyb = (first["rankings"][k] for k in ("baseline", "words", "hybrid"))
    assert words["mrr"] >= base["mrr"] and words["hit@5"] >= base["hit@5"]
    assert hyb["mrr"] >= words["mrr"] and hyb["hit@5"] >= words["hit@5"]  # the fusion never loses what words found
    # the measured state of 2026-12-24; a change to the ranking moves these and must say why
    assert first["rankings"] == {"baseline": {"hit@1": 0.545, "hit@5": 0.568, "mrr": 0.561},
                                 "words": {"hit@1": 0.705, "hit@5": 0.75, "mrr": 0.723},
                                 "hybrid": {"hit@1": 0.955, "hit@5": 0.977, "mrr": 0.966}}
    assert get_journal().human_facts() == []  # the fixture went to its own journal, not to the one in use


def test_the_fixture_is_labelled_and_the_embedder_can_be_absent(tmp_path, capsys):
    keys = [k for k, _, _ in membench.FACTS]
    assert len(set(keys)) == len(keys) and all(t in memory.TYPES for _, t, _ in membench.FACTS)
    assert all(want and set(want) <= set(keys) for _, want in membench.QUERIES)
    # a model that cannot be asked (as meaning.scores returns None): hybrid is the word ranking
    absent = membench.run(lambda: membench.temp_store(tmp_path), embed=lambda q, facts: None)
    assert absent["embedder"] == "real" and absent["answered"] == 0
    assert absent["rankings"]["hybrid"] == absent["rankings"]["words"]
    assert "answered 0 of" in membench.table(absent)
    assert membench.main([]) == 0
    out = capsys.readouterr().out
    assert "baseline (shared-word count, before)" in out and "fusion logic only" in out
    assert membench.fake_scores("car", [{"text": "drives a hatchback"}, {"text": "likes tea"}])[0] > 0.5
