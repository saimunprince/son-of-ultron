"""The human's notes (notes.py): folders they chose, passages by words and by meaning, file and line in every answer."""

import asyncio
import os

import pytest

from syrax import meaning, notes, permissions, redact
from syrax.journal import Journal


@pytest.fixture
def j(tmp_path):
    journal = Journal(tmp_path / "j.db")
    yield journal
    journal.close()
    notes.forget_index()


@pytest.fixture
def vault(tmp_path):
    v = tmp_path / "Vault"
    (v / "home").mkdir(parents=True)
    (v / "home" / "router.md").write_text(
        "# Network\n\nGeneral words about the house.\n\n## Router setup\n\nThe router admin page is at 192.168.0.1.\n"
        "The wifi channel is 11 and the guest network is off.\n\n## Printer\n\nThe printer wants a USB cable.\n", encoding="utf-8")
    (v / "work.txt").write_text("The client's VAT number is 4471 and the invoice goes out on the fifth.\n", encoding="utf-8")
    (v / "bangla.md").write_text("# বাজার\n\nচাল ডাল আর পেঁয়াজ কিনতে হবে।\n", encoding="utf-8")
    (v / "passwords.md").write_text("bank password hunter2\n", encoding="utf-8")
    (v / ".obsidian").mkdir()
    (v / ".obsidian" / "workspace.md").write_text("router router router\n", encoding="utf-8")
    (v / "photo.png").write_bytes(b"\x89PNG router")
    return v


def run(tool, **kw):
    return asyncio.run(tool.execute(**kw))


def test_a_folder_must_be_a_narrow_real_one(j, tmp_path, vault, monkeypatch):
    assert notes.add_folder(j, str(vault)) == os.path.realpath(vault)
    assert notes.folders(j) == [os.path.realpath(vault)]
    with pytest.raises(ValueError, match="already"):
        notes.add_folder(j, str(vault / "home"))
    for bad, why in ((str(tmp_path / "nope"), "not a folder"), ("~", "too wide"), ("/", "too wide"), ("Vault", "full path"),
                     (str(vault / ".obsidian"), "hidden")):
        with pytest.raises(ValueError, match=why):
            notes.check_folder(bad)
    secrets = tmp_path / "keys"
    (secrets / "inner").mkdir(parents=True)
    monkeypatch.setenv("SYRAX_SECRETS_DIR", str(secrets))
    for bad in (secrets, secrets / "inner", tmp_path):  # the folder, a folder in it, a folder that contains it
        with pytest.raises(ValueError, match="keys"):
            notes.check_folder(str(bad))


def test_a_parent_replaces_its_children_and_remove_works_by_name(j, vault):
    notes.add_folder(j, str(vault / "home"))
    notes.add_folder(j, str(vault))
    assert notes.folders(j) == [os.path.realpath(vault)]
    assert notes.remove_folder(j, "vault") and notes.folders(j) == []
    assert not notes.remove_folder(j, "vault")


def test_only_note_files_are_read(vault, tmp_path):
    outside = tmp_path / "outside.md"
    outside.write_text("router secret elsewhere\n", encoding="utf-8")
    os.symlink(outside, vault / "link.md")
    os.symlink(tmp_path, vault / "loop")
    (vault / "big.md").write_text("x" * (notes.MAX_FILE_BYTES + 1), encoding="utf-8")
    files, skipped = notes.scan([str(vault)])
    assert sorted(f[1] for f in files) == ["bangla.md", os.path.join("home", "router.md"), "work.txt"]
    assert skipped == 1


def test_passages_follow_headings_and_keep_their_line():
    text = "# A\n\nfirst\n\n## B\n\nsecond line\nthird\n\n# C\nlast\n"
    got = notes.passages(text)
    assert [(line, head) for line, head, _ in got] == [(1, "A"), (5, "A > B"), (10, "C")]
    assert "second line" in got[1][2]
    long = notes.passages("word " * 1000)
    assert len(long) > 4 and all(len(body) <= notes.PASSAGE for _, _, body in long)
    assert notes.passages("# not a heading in text\n", markdown=False)[0][1] == ""


def test_search_names_file_line_and_heading(vault):
    found = notes.search([str(vault)], "router admin page")
    top = found["hits"][0]
    assert (top["file"], top["line"], top["heading"]) == ("Vault/home/router.md", 5, "Network > Router setup")
    assert "192.168.0.1" in top["text"] and found["files"] == 3 and not found["by_meaning"]
    assert notes.search([str(vault)], "VAT number")["hits"][0]["file"] == "Vault/work.txt"
    assert notes.search([str(vault)], "পেঁয়াজ")["hits"][0]["file"] == "Vault/bangla.md"
    assert notes.search([str(vault)], "hunter2")["hits"] == []  # passwords.md is never indexed
    assert notes.search([str(vault)], 'router" OR body:x NEAR(')["hits"]  # no operator reaches FTS5
    assert notes.search([str(vault)], "!!!")["hits"] == []
    # words that say nothing about the subject do not pull a note in; alone, they are still searched
    assert [h["file"] for h in notes.search([str(vault)], "what is the VAT number of the client")["hits"]] == ["Vault/work.txt"]
    assert notes._match("the of") == '"the" OR "of"' and notes.search([str(vault)], "the")["hits"]


def test_the_index_follows_the_files(vault):
    assert notes.search([str(vault)], "zebra")["hits"] == []
    (vault / "zoo.md").write_text("The zebra is striped.\n", encoding="utf-8")
    assert notes.search([str(vault)], "zebra")["hits"][0]["file"] == "Vault/zoo.md"
    (vault / "zoo.md").unlink()
    assert notes.search([str(vault)], "zebra")["hits"] == []


def test_meaning_reorders_word_hits_and_finds_other_words(vault, monkeypatch):
    def fake(texts):  # one axis per subject: the query about "internet box" is near the router passage only
        def vec(t):
            t = t.lower()
            return [1.0 if ("internet box" in t or "router admin" in t) else 0.0, 1.0 if "printer" in t else 0.0, 0.1]
        return [vec(t) for t in texts]

    monkeypatch.setattr(meaning, "_post", fake)
    monkeypatch.setattr(meaning, "_CACHE", {})
    found = notes.search([str(vault)], "internet box")
    assert found["by_meaning"] and found["hits"][0]["heading"] == "Network > Router setup"
    found = notes.search([str(vault)], "the printer or the router admin page")
    assert found["by_meaning"] and {h["heading"] for h in found["hits"][:2]} == {"Network > Router setup", "Network > Printer"}


def test_read_shows_a_part_and_stays_inside(vault, tmp_path):
    roots = [str(vault)]
    text = notes.read(roots, "Vault/home/router.md", 5)
    assert text.startswith("Vault/home/router.md\n## Router setup") and "the end" in text
    assert notes.read(roots, "home/router.md").startswith("Vault/home/router.md\n# Network")
    (vault / "long.md").write_text("\n".join(f"line {n}" for n in range(1, 400)), encoding="utf-8")
    part = notes.read(roots, "Vault/long.md", 10)
    assert "line 10\n" in part and f"read on with start={10 + notes.READ_LINES}" in part
    outside = tmp_path / "outside.md"
    outside.write_text("elsewhere\n", encoding="utf-8")
    os.symlink(outside, vault / "link.md")
    for bad in ("Vault/../outside.md", str(outside), "Vault/link.md", "Vault/passwords.md", "Vault/.obsidian/workspace.md", "Vault/photo.png", ""):
        with pytest.raises(ValueError):
            notes.read(roots, bad)


def test_the_tool_end_to_end(j, vault):
    tool = notes.NotesTool(journal_provider=lambda: j)
    assert "No notes folder yet" in run(tool, action="list").output
    assert "names one first" in run(tool, action="search", query="router").error
    added = run(tool, action="add", path=str(vault))
    assert "3 note files" in added.output
    out = run(tool, action="search", query="router admin").output
    assert out.startswith(redact.UNTRUSTED_LOCAL) and "Vault/home/router.md, line 5 [Network > Router setup]" in out
    assert "No note matches" in run(tool, action="search", query="quasar").output
    assert run(tool, action="read", file="Vault/work.txt").output.startswith(redact.UNTRUSTED_LOCAL)
    assert "no such note" in run(tool, action="read", file="Vault/nope.md").error
    assert "notes:" in run(tool, action="add", path="~").error
    assert run(tool, action="remove", path=str(vault)).output and "not a notes folder" in run(tool, action="remove", path=str(vault)).error


def test_a_key_in_a_note_is_masked(j, vault):
    (vault / "api.md").write_text("The deploy key is ghp_" + "a1B2" * 9 + " for the server.\n", encoding="utf-8")
    tool = notes.NotesTool(journal_provider=lambda: j)
    run(tool, action="add", path=str(vault))
    for out in (run(tool, action="search", query="deploy key").output, run(tool, action="read", file="Vault/api.md").output):
        assert "ghp_" not in out and redact.MASKED in out


def test_a_missing_folder_is_said(j, vault, tmp_path):
    gone = tmp_path / "Gone"
    gone.mkdir()
    notes.add_folder(j, str(gone))
    gone.rmdir()
    assert "not there now" in run(notes.NotesTool(journal_provider=lambda: j), action="search", query="x").error


def test_permissions_the_notes_are_the_humans():
    read = permissions.classify("notes", {"action": "search", "query": "router"})
    add = permissions.classify("notes", {"action": "add", "path": "/home/someone/Notes"})  # a short path: the reason cuts at 80
    assert read.level == permissions.READ_ONLY and add.level == permissions.WRITE and "/home/someone/Notes" in add.reason
    for d in (read, add, permissions.classify("notes", {"action": "list"})):
        assert permissions.decide(d, "conversation", "find my note").action == "allow"
        for kind in ("autonomous", "eval"):
            v = permissions.decide(d, kind, "improve SYRAX")
            assert v.action == "refuse" and "human" in v.reason


def test_switch(monkeypatch):
    assert notes.enabled()
    monkeypatch.setenv("SYRAX_NOTES", "0")
    assert not notes.enabled()
