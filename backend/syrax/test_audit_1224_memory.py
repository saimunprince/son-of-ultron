"""Audit 2026-12-24, memory: an explicit "remember" vouches only for what follows it; rules and preferences never
leave the prompt and every fact is loaded; recall weighs rare words and fuses the word and the meaning ranking;
vectors of facts live in the journal database; `know` hides the fixtures of quality runs and a look does not count as
a use; an automatic fact weighs less than an explicit one; two statements about one single-valued thing are one row."""

import asyncio
import sqlite3
import time

import pytest

from syrax import autofacts, meaning, memory
from syrax.journal import Journal, get_journal
from syrax.memory import MemoryStore, RecallTool, hybrid, ranked, same_slot, vouched
from syrax.research import KnowTool


def store(tmp_path):
    return MemoryStore(tmp_path / "memory.json", tmp_path / "history.jsonl")


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def fact(i, text, created=None, confidence=1.0):
    return {"id": str(i), "text": text, "created": float(i if created is None else created), "confidence": confidence}


# ——— 1. the explicit phrase vouches only for the words that follow it ———


def test_remember_to_buy_sugar_does_not_make_an_inference_a_fact(tmp_path):
    m = store(tmp_path)
    out = m.remember("The human is diabetic.", said="remember to buy sugar")
    assert out.startswith("Stored as an observation"), out
    f = m.facts()[0]
    assert f["type"] == "observation" and f["confidence"] == 0.5 and f["basis"] == memory.INFERRED_BASIS


@pytest.mark.parametrize("text,said", [
    ("The human is vegetarian.", "remember that I am vegetarian"),
    ("Prince prefers dark themes.", "please note that I like dark themes"),
    ("The human is allergic to peanuts.", "I am allergic to peanuts. Remember that."),
    ("The human's sister is called Mitu.", "Don't forget my sister is called Mitu"),
    ("The human's favourite colour is green.", "mone rakho amar priyo rong sobuj"),  # Banglish: vouches as before
])
def test_what_follows_the_phrase_is_still_the_humans_fact(tmp_path, text, said):
    m = store(tmp_path)
    assert m.remember(text, said=said).startswith("Remembered"), (text, said)
    assert m.facts()[0]["confidence"] == 1.0 and m.facts()[0]["type"] != "observation"


def test_vouched_measures_the_tail_not_the_whole_message():
    assert not vouched("The human is diabetic.", "remember to buy sugar")
    assert not vouched("The human owns a boat.", "I feel tired today. Remember this.")  # points back, nothing there
    assert not vouched("The human lives in Dhaka.", "I live in Dhaka. Remember to call the bank.")
    assert vouched("The human must call the bank.", "I live in Dhaka. Remember to call the bank.")
    assert not vouched("The human is vegetarian.", "I am vegetarian")  # no phrase at all: `grounded` decides that


# ——— 2. the prompt keeps every rule; every fact is loaded ———


def test_an_old_rule_stays_in_the_prompt_under_many_newer_facts(tmp_path):
    m = store(tmp_path)
    m.remember("Never send email without asking Prince first.", "rule")
    m.remember("Prince prefers short answers.")
    for i in range(memory.PROMPT_FACTS + 30):
        m.remember(f"Prince visited the town number{i} once upon alpha{i} beta{i} gamma{i}.", "fact")
    assert len(m.facts()) == memory.PROMPT_FACTS + 32
    block = m.prompt_block()
    assert "Never send email without asking Prince first." in block and "Prince prefers short answers." in block
    assert f"number{memory.PROMPT_FACTS + 29} " in block and "number0 " not in block  # facts: the newest only
    shown = [ln for ln in block.split("RECENT CONVERSATIONS")[0].splitlines() if ln.startswith("- Prince visited")]
    assert len(shown) == memory.PROMPT_FACTS


def test_the_301st_oldest_fact_is_still_recalled_and_deduped(tmp_path):
    m = store(tmp_path)
    j = get_journal()
    j.add_knowledge_sync("Prince keeps a zebrafish aquarium.", "human", tags=["memory", "type:fact"])
    for i in range(320):
        j.add_knowledge_sync(f"Filler row word{i} other{i} thing{i}.", "human", tags=["memory", "type:fact"])
    assert len(m.facts()) == 321
    assert [f["text"] for f in m.recall("zebrafish")] == ["Prince keeps a zebrafish aquarium."]
    assert m.remember("Prince keeps a zebrafish aquarium.").startswith("Updated memory") and len(m.facts()) == 321


def test_rules_are_capped_newest_kept_and_the_block_is_bounded(tmp_path, monkeypatch):
    m = store(tmp_path)
    j = get_journal()
    for i in range(memory.PROMPT_RULES + 5):
        j.add_knowledge_sync(f"Never do thing{i} for item{i}.", "human", tags=["memory", "type:rule"])
    block = m.prompt_block()
    assert "thing0 " not in block and "thing5 " in block and f"thing{memory.PROMPT_RULES + 4} " in block
    # the character cap: rules are written first, facts are what gives way
    for i in range(30):
        j.add_knowledge_sync(f"Long fact {i} " + "x" * 380, "human", tags=["memory", "type:fact"])
    monkeypatch.setattr(memory, "PROMPT_MEMORY_CHARS", 4000)
    shown = m._prompt_facts()
    assert sum(len(f["text"]) + 3 for f in shown) <= 4000
    assert sum(1 for f in shown if f["type"] == "rule") == memory.PROMPT_RULES
    assert 0 < sum(1 for f in shown if f["type"] == "fact") < 30


def test_a_query_chooses_the_facts_by_relevance_with_the_newest_as_fallback(tmp_path):
    m = store(tmp_path)
    m.remember("Prince keeps a zebrafish aquarium.", "fact")
    m.remember("Prince seemed curious about zebrafish genetics.", "observation")
    for i in range(memory.PROMPT_FACTS + 10):
        m.remember(f"Prince visited the town number{i} once upon alpha{i} beta{i} gamma{i}.", "fact")
    assert "zebrafish" not in m.prompt_block()  # 70 newer facts: out of the newest sixty
    block = m.prompt_block(query="how is my zebrafish doing")
    assert "Prince keeps a zebrafish aquarium." in block
    assert f"number{memory.PROMPT_FACTS + 9} " in block  # the rest of the room: the newest
    assert "zebrafish genetics" not in block  # the room is full of facts: an observation waits, as before
    assert m.prompt_block(query="   ") == m.prompt_block()


# ——— 3. recall: rare words weigh more, function words nothing; fusion; a hit is a use ———


def test_function_words_do_not_match_and_rare_words_weigh_more():
    facts = [fact(1, "The owner's favourite editor is Helix."), fact(2, "The owner likes the tea of the owner."),
             fact(3, "The owner likes coffee."), fact(4, "The owner drinks tea and likes rain.")]
    assert ranked("what is the owner like", facts) != []  # "like" is a word of three facts
    assert [f["id"] for f in ranked("what does the owner use", facts)] == []  # nothing but function words in common
    # the old count: "the" + "owner" made fact 2 the best hit for "the owner's editor"
    assert [f["id"] for f in ranked("the owner's editor", facts)] == ["1"]
    # "editor" (one fact) outweighs "like" (three facts)
    assert [f["id"] for f in ranked("editors the owner likes", facts)][0] == "1"
    # a query of function words only is still searched by its plain words
    assert len(ranked("the owner", facts)) == 4


def test_ties_go_to_the_newer_then_to_the_surer_fact():
    facts = [fact(1, "Prince likes tea.", created=10), fact(2, "Prince likes tea.", created=30, confidence=0.5),
             fact(3, "Prince likes tea.", created=30, confidence=1.0), fact(4, "Prince likes rain.", created=40)]
    assert [f["id"] for f in ranked("tea", facts)] == ["3", "2", "1"]


def test_hybrid_is_the_word_ranking_without_a_model_and_fuses_with_one():
    facts = [fact(1, "The owner writes code in VS Code."), fact(2, "The owner's favourite colour is teal."),
             fact(3, "The owner's favourite food is tehari."), fact(4, "The owner lives in Dhaka.")]
    words = ranked("favourite editor", facts)
    assert [f["id"] for f in words] == ["3", "2"]
    assert hybrid("favourite editor", facts) == words and hybrid("favourite editor", facts, []) == words
    # the fact nearest in meaning shares no word: it used to come after every word hit, now it leads
    assert [f["id"] for f in hybrid("favourite editor", facts, ["1"])] == ["1", "3", "2"]
    # a fact both rankings name beats both
    assert [f["id"] for f in hybrid("favourite editor", facts, ["1", "2"])] == ["2", "1", "3"]
    assert [f["id"] for f in hybrid("favourite editor", facts, ["1", "9"], limit=1)] == ["1"]  # unknown ids are skipped


def test_recall_fuses_both_rankings_and_counts_a_use(tmp_path, monkeypatch):
    vec = {"editor": [1.0, 0.0, 0.0], "code": [0.95, 0.1, 0.0], "teal": [0.0, 1.0, 0.0], "dhaka": [0.0, 0.0, 1.0]}
    monkeypatch.setattr(meaning, "_post", lambda texts: [next((v for k, v in vec.items() if k in t.lower()), [0.3, 0.3, 0.3]) for t in texts])
    meaning._CACHE.clear()
    m = store(tmp_path)
    m.remember("The human writes code in VS Code.")
    m.remember("The human's favourite colour is teal.")
    m.remember("The human lives in Dhaka.")
    out = run(RecallTool(store=m).execute("favourite editor")).splitlines()
    assert "VS Code" in out[0] and "teal" in out[1] and len(out) == 2
    uses = {f["text"]: f["uses"] for f in m.facts()}
    assert uses == {"The human writes code in VS Code.": 1, "The human's favourite colour is teal.": 1, "The human lives in Dhaka.": 0}
    assert get_journal().knowledge_stats()["never_used"] == 1
    run(RecallTool(store=m).execute(""))  # the latest facts, no search: not a use
    assert sum(f["uses"] for f in m.facts()) == 2


def test_scores_and_near_keep_ranks_contract(monkeypatch):
    vec = {"editor": [1.0, 0.0], "vim": [0.9, 0.1], "tea": [0.0, 1.0]}
    monkeypatch.setattr(meaning, "_post", lambda texts: [next(v for k, v in vec.items() if k in t.lower()) for t in texts])
    meaning._CACHE.clear()
    facts = [{"id": "1", "text": "likes tea"}, {"id": "2", "text": "uses vim"}]
    sims = meaning.scores("which editor", facts)
    assert len(sims) == 2 and sims[1] > 0.9 > 0.1 > sims[0]
    assert meaning.near(sims) == [1] and [facts[i] for i in meaning.near(sims)] == meaning.rank("which editor", facts)
    assert meaning.near(None) == [] and meaning.scores("", facts) is None and meaning.scores("x", []) is None
    monkeypatch.setenv("SYRAX_MEANING", "0")
    assert meaning.scores("which editor", facts) is None


# ——— 4. vectors of facts are kept in the journal database ———


@pytest.fixture
def counted(monkeypatch):
    calls = []

    def post(texts):
        calls.append(list(texts))
        return [[float(len(t)), 1.0, 0.5] for t in texts]

    monkeypatch.setattr(meaning, "_post", post)
    monkeypatch.setenv("SYRAX_MEANING", "1")
    monkeypatch.delenv("SYRAX_MEANING_STORE", raising=False)
    meaning._CACHE.clear()
    return calls


FACTS = [{"id": "1", "text": "The human lives in Dhaka."}, {"id": "2", "text": "The human likes tea."}]


def test_after_a_restart_known_facts_are_not_embedded_again(tmp_path, counted):
    j = Journal(tmp_path / "j.db")
    first = meaning.scores("where do I live", FACTS, j)
    assert len(counted) == 1 and len(counted[0]) == 3
    meaning._CACHE.clear()  # a restart: the process forgot, the database did not
    again = meaning.scores("where do I live", FACTS, j)
    assert counted[1] == ["search_query: where do I live"]  # the question only; it is never stored
    assert again == pytest.approx(first, abs=1e-6)
    rows = j._db.execute("SELECT text_hash, model, dim, length(vec) FROM knowledge_vectors ORDER BY text_hash").fetchall()
    assert sorted(r[0] for r in rows) == sorted(meaning.doc_hash(f["text"]) for f in FACTS)
    assert all(r[1] == meaning.MODEL and r[2] == 3 and r[3] == 12 for r in rows)  # float32, packed
    assert Journal._vector_hash("The human likes tea.") == meaning.doc_hash("The human likes tea.")
    # a new fact costs one vector, not the memory again
    meaning._CACHE.clear()
    meaning.scores("where do I live", FACTS + [{"id": "3", "text": "The human owns a boat."}], j)
    assert counted[2] == ["search_query: where do I live", "search_document: The human owns a boat."]


def test_another_model_does_not_reuse_the_vectors(tmp_path, counted, monkeypatch):
    j = Journal(tmp_path / "j.db")
    meaning.scores("where do I live", FACTS, j)
    meaning._CACHE.clear()
    monkeypatch.setattr(meaning, "MODEL", "another-embedder")
    meaning.scores("where do I live", FACTS, j)
    assert len(counted[1]) == 3  # everything embedded again under the new model
    assert j._db.execute("SELECT COUNT(*) FROM knowledge_vectors").fetchone()[0] == 4
    assert j.prune_knowledge_vectors(keep_model="another-embedder") == 4  # no such claims are stored: all are orphans


def test_forgetting_a_fact_removes_its_vector_and_prune_removes_orphans(tmp_path, counted):
    m = store(tmp_path)
    j = get_journal()
    m.remember("The human lives in Dhaka.")
    m.remember("The human likes tea.")
    m.remember("The human owns a boat.")
    run(RecallTool(store=m).execute("anything at all"))
    hashes = lambda: {r[0] for r in j._db.execute("SELECT text_hash FROM knowledge_vectors")}
    assert len(hashes()) == 3
    m.forget("tea")
    assert meaning.doc_hash("The human likes tea.") not in hashes() and len(hashes()) == 2
    # a rewritten fact: its old text is a SUPERSEDED row, not retrievable, so its vector is an orphan
    m.correct(m.facts()[-1]["id"], "The human owns a kayak.")
    assert j.prune_knowledge_vectors() == 1
    assert hashes() == {meaning.doc_hash("The human lives in Dhaka.")}
    assert j.prune_knowledge_vectors() == 0
    # forgetting the corrected fact forgets its earlier version's vector too
    j.knowledge_vectors_put([(meaning.doc_hash("The human owns a boat."), [1.0, 2.0])], meaning.MODEL)
    m.forget("kayak")
    assert hashes() == {meaning.doc_hash("The human lives in Dhaka.")}


def test_a_database_from_before_gets_the_table_and_a_read_only_handle_writes_nothing(tmp_path, counted):
    path = tmp_path / "old.db"
    j = Journal(path)
    j.add_knowledge_sync("The human lives in Dhaka.", "human")
    j._db.execute("DROP TABLE knowledge_vectors")  # as a file written before 2026-12-24
    assert j.knowledge_vectors_get(["x"], meaning.MODEL) == {}  # a handle on such a file reads nothing, without an error
    j.close()
    raw = sqlite3.connect(path)
    assert raw.execute("SELECT name FROM sqlite_master WHERE name='knowledge_vectors'").fetchone() is None
    raw.close()
    j = Journal(path)
    assert j._db.execute("SELECT COUNT(*) FROM knowledge_vectors").fetchone()[0] == 0
    assert [k["claim"] for k in j.human_facts()] == ["The human lives in Dhaka."]  # the stored data is as it was
    second = Journal(path, recover=False)
    second.read_only = True  # what a second process gets
    try:
        assert second.knowledge_vectors_put([("h", [1.0])], meaning.MODEL) == 0 and second.touch_knowledge_sync([1]) == 0
        assert second.prune_knowledge_vectors() == 0
        assert meaning.scores("where do I live", FACTS, second) is not None  # recall works, nothing is written
        assert j._db.execute("SELECT COUNT(*) FROM knowledge_vectors").fetchone()[0] == 0
    finally:
        second.read_only = False
        second.close()
        j.close()


def test_the_cache_drops_its_oldest_entries_and_notes_passages_are_not_stored(tmp_path, counted, monkeypatch):
    monkeypatch.setattr(meaning, "MAX_CACHE", 3)
    assert len(meaning.embed(["a", "b", "c", "d", "e"])) == 5  # more than the cache holds is still answered
    assert len(meaning._CACHE) == 3
    meaning.embed(["e"])
    assert len(counted) == 1  # "e" is among the newest three: still there
    meaning.embed(["a"])
    assert len(counted) == 2  # "a" was the oldest: gone
    j = Journal(tmp_path / "j.db")
    meaning.embed(["search_document: a passage of the notes vault"])  # notes.py: no store, no row
    meaning.embed(["search_query: q", "search_document: d"], j, [None, None])
    assert j._db.execute("SELECT COUNT(*) FROM knowledge_vectors").fetchone()[0] == 0
    monkeypatch.setenv("SYRAX_MEANING_STORE", "0")
    meaning.scores("anything", FACTS, j)
    assert j._db.execute("SELECT COUNT(*) FROM knowledge_vectors").fetchone()[0] == 0


# ——— 5. isolation and honest counts ———


def test_know_hides_the_fixtures_of_quality_runs_and_a_look_is_not_a_use(tmp_path):
    j = Journal(tmp_path / "j.db")
    mine = j.add_knowledge_sync("The human's favourite editor is Helix.", "human", tags=["memory", "type:preference"])
    fixture = j.add_knowledge_sync("The human's favourite editor is Vim.", "human", tags=["memory", "type:preference", "origin:eval"])
    assert {k["id"] for k in j.knowledge_search("favourite editor", count_use=False)} == {mine["id"], fixture["id"]}
    assert j.knowledge(mine["id"])["uses"] == 0 and j.knowledge(mine["id"])["last_used"] is None  # looked at, not used
    assert [k["id"] for k in j.knowledge_search("favourite editor", exclude_origins=("eval",))] == [mine["id"]]
    assert j.knowledge(mine["id"])["uses"] == 1 and j.knowledge(fixture["id"])["uses"] == 0
    out = run(KnowTool(journal=j).execute("favourite editor")).output
    assert "Helix" in out and "Vim" not in out
    tool = KnowTool(journal=j)
    tool.origin_provider = lambda: ("eval", "t1")  # the quality case reads back what it stored itself
    assert "Vim" in run(tool.execute("favourite editor")).output
    tool.origin_provider = lambda: ("autonomous", "t2")
    assert "Vim" not in run(tool.execute("favourite editor")).output
    assert j.touch_knowledge_sync([mine["id"], mine["id"]]) == 1 and j.knowledge(mine["id"])["uses"] == 5  # 1, three `know` calls, this one


def test_an_automatic_fact_weighs_less_and_says_where_it_came_from(tmp_path, monkeypatch):
    monkeypatch.setenv("SYRAX_AUTO_MEMORY", "1")
    m = store(tmp_path)
    j = get_journal()
    said = "I moved to Dhaka last month, can you find me a good dentist there?"
    ask = lambda s: '{"facts": [{"text": "The owner moved to Dhaka last month.", "type": "fact", "quote": "I moved to Dhaka last month"}]}'
    assert autofacts.extract(said, j, m, ask=ask)["kept"] == [{"text": "The owner moved to Dhaka last month."}]
    row = m.facts()[0]
    assert row["confidence"] == memory.AUTO_CONFIDENCE == 0.8 and row["type"] == "fact"
    assert row["basis"] == f"{memory.AUTO_BASIS}; {autofacts.VIA}" and "remember tool" not in row["basis"]
    # the human then says it explicitly: the row is theirs at full weight ...
    m.remember("The owner moved to Dhaka last month.", said="remember that I moved to Dhaka last month")
    assert m.facts()[0]["confidence"] == 1.0 and m.facts()[0]["basis"] == "human said (remember tool)"
    # ... and reading the same sentence again automatically does not pull it back down
    assert autofacts.extract(said, j, m, ask=ask)["kept"] == []
    assert len(m.facts()) == 1 and m.facts()[0]["confidence"] == 1.0


# ——— 6. two statements about one single-valued thing ———


@pytest.mark.parametrize("old,new", [
    ("The owner lives in Dhaka.", "The owner lives in Chittagong."),
    ("Prince works at Acme Freight.", "Prince now works for Lumen Labs."),
    ("The owner was born in Khulna.", "The owner was born in Bogura."),
    ("Prince's cat is called Biscuit.", "Prince's cat is named Toffee."),
    ("The owner is 30 years old.", "The owner is 31 years old."),
    ("The owner prefers tea over coffee.", "The owner prefers coffee over tea."),
    ("The owner's favourite editor is Vim.", "The owner's favourite editor is Helix."),  # `_subject`, as before
    ('The owner said: "ami Dhaka te thaki"', 'The owner said: "ami Sylhet e thaki"'),
    ("Prince thake Dhaka te", "Prince thake Khulna te"),
])
def test_the_newer_statement_replaces_the_older_one(tmp_path, old, new):
    m = store(tmp_path)
    m.remember(old)
    out = m.remember(new)
    assert out == f"Updated memory: {old} -> {new}", out
    assert [f["text"] for f in m.facts()] == [new] and m.facts()[0]["status"] == "ACTIVE"
    kept = [k for k in get_journal().knowledge_of_kind(("human",)) if k["status"] == "SUPERSEDED"]
    assert [k["claim"] for k in kept] == [old] and kept[0]["superseded_by"] == int(m.facts()[0]["id"])


@pytest.mark.parametrize("a,b", [
    ("The owner likes tea.", "The owner likes coffee."),
    ("The owner has a brother named Sami.", "The owner has a sister named Mitu."),
    ("The owner knows Python.", "The owner knows Go."),
    ("The owner lives in Dhaka.", "The owner's brother lives in Toronto."),   # another subject
    ("The owner lives in Dhaka.", "The owner lives in a rented flat."),       # not a place name: both can be true
    ("The owner works at Lumen Freight.", "The owner works at night."),
    ("The owner lives in Dhaka.", "The owner was born in Khulna."),           # another relation
    ("The owner prefers tea over coffee.", "The owner prefers trains over buses."),
    ("The owner speaks Bengali.", "The owner speaks English."),
])
def test_statements_that_can_both_be_true_are_both_kept(tmp_path, a, b):
    m = store(tmp_path)
    m.remember(a)
    assert m.remember(b).startswith("Remembered"), (a, b)
    assert [f["text"] for f in m.facts()] == [a, b] and not same_slot(b, a)


def test_an_observation_never_replaces_the_humans_word_about_the_same_slot(tmp_path):
    m = store(tmp_path)
    m.remember("The owner lives in Dhaka.")
    out = m.remember("The owner lives in Chittagong.", said="book me a hotel in Chittagong")
    assert out.startswith("Kept what the human said: The owner lives in Dhaka."), out
    assert [(f["text"], f["type"]) for f in m.facts()] == [("The owner lives in Dhaka.", "fact")]
    # the human's own later word does replace an observation
    m2 = MemoryStore(tmp_path / "m2.json", tmp_path / "h2.jsonl")
    m2.forget("everything")
    m2.remember("The owner lives in Sylhet.", "observation")
    assert "was an observation, now a fact at 1.0" in m2.remember("The owner lives in Khulna.", said="remember that I live in Khulna")
    assert time.time() - m2.facts()[0]["created"] < 60


def test_a_surname_is_not_the_verb_to_live():
    from syrax import memory

    assert memory._slot("Rabindranath Thakur wrote Gitanjali") is None
    assert not memory.same_slot("Rabindranath Thakur wrote Gitanjali", "Rabindranath Thakur won the Nobel Prize")
    assert memory.same_slot("Prince thake Dhaka te", "Prince thake Sylhet te")
