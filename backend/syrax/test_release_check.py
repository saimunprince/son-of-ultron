"""Audit 2026-11-01 (self-improvement F12, second half): a landed own release was first measured by the next full
quality run, hours later and with brains. Now SYRAX checks the release it boots on (imports, /health; no brain),
once per commit, and a failure reverts it through the release path, never twice and never a revert."""

import asyncio
import json

from syrax import estop, releasecheck
from syrax.journal import Journal
from syrax.test_devloop import PASS, git, repo
from syrax.test_review_unavailable import approve

HEAD = "a" * 40


def own_release(j, commit=HEAD, files=("backend/syrax/mod.py",)):
    t = j.start_task_sync("own work", kind="autonomous")
    j.record_sync("commit.created", {"commit": commit, "files": list(files), "summary": "bump VALUE"}, task_id=t)


def ok(name):
    async def check(*_):
        return {"name": name, "ok": True, "detail": "fine"}
    return check


def bad(name):
    async def check(*_):
        return {"name": name, "ok": False, "detail": "broken"}
    return check


class Reverter:
    def __init__(self, outcome="COMMITTED"):
        self.calls, self.outcome = [], outcome

    async def __call__(self, journal, commit, cause, summary, plan, record, root=None, reviewer=None):
        self.calls.append(commit)
        return {"outcome": self.outcome, "commit": "b" * 40}


def boot(j, rv, health=None, imports=None, level=5, head=HEAD, current=HEAD):
    return asyncio.run(releasecheck.after_boot(j, head, lambda: level, current_head=lambda: current,
                                               health=health or ok("health"), imports=imports or ok("imports"), reverter=rv))


def checked(j):
    return [e["payload"] for e in j.events_of_type("release.checked")]


def test_a_healthy_release_passes_once_and_is_not_checked_again(tmp_path):
    j = Journal(tmp_path / "j.db")
    own_release(j)
    rv = Reverter()
    rec = boot(j, rv)
    assert rec["ok"] is True and rec["outcome"] == "PASSED" and rv.calls == []
    assert boot(j, rv) is None and len(checked(j)) == 1  # the next boot on the same commit checks nothing


def test_a_failed_check_reverts_through_the_release_path_once(tmp_path):
    j = Journal(tmp_path / "j.db")
    own_release(j)
    rv = Reverter()
    rec = boot(j, rv, imports=bad("imports"))
    assert rec["ok"] is False and rec["action"] == "revert" and rv.calls == [HEAD]
    assert rec["revert"]["outcome"] == "COMMITTED" and checked(j)[0]["checks"][0]["detail"] == "broken"
    assert boot(j, rv, imports=bad("imports")) is None and rv.calls == [HEAD]  # never a second time


def test_a_revert_that_fails_its_check_is_not_reverted_again(tmp_path):
    j = Journal(tmp_path / "j.db")
    rev = "c" * 40
    t = j.start_task_sync("[MAINTENANCE] revert", kind="autonomous")
    j.record_sync("release.reverted", {"commit": HEAD, "outcome": "COMMITTED", "revert_commit": rev}, task_id=t)
    own_release(j, commit=rev)
    rv = Reverter()
    rec = boot(j, rv, health=bad("health"), head=rev, current=rev)
    assert rv.calls == [] and "itself a revert" in rec["action"]
    assert [e["payload"]["kind"] for e in j.events_of_type("alert.raised")] == ["release_check"]


def test_no_revert_under_estop_low_level_moved_tree_or_cooldown(tmp_path):
    for i, (setup, level, current, words) in enumerate([
        (lambda j: estop.set_stop(j, "test"), 5, HEAD, "emergency stop"),
        (lambda j: None, 2, HEAD, "autonomy level 2"),
        (lambda j: None, 5, "d" * 40, "moved on"),
        (lambda j: j.set_meta("release_check_reverted_at", str(__import__("time").time())), 5, HEAD, "a human looks first"),
    ]):
        j = Journal(tmp_path / f"j{i}.db")
        own_release(j)
        setup(j)
        rv = Reverter()
        rec = boot(j, rv, health=bad("health"), level=level, current=current)
        assert rv.calls == [] and words in rec["action"], rec


def test_restarts_mid_check_rerun_then_abandon_without_a_revert(tmp_path):
    j = Journal(tmp_path / "j.db")
    own_release(j)
    for n in (1, 2):  # two boots cut in the middle of the check
        j.set_meta(releasecheck._meta_key(HEAD), json.dumps({"state": "running", "attempts": n}))
    rv = Reverter()
    rec = boot(j, rv, imports=bad("imports"))
    assert rec["outcome"] == "ABANDONED" and rv.calls == []
    j2 = Journal(tmp_path / "j2.db")
    own_release(j2)
    j2.set_meta(releasecheck._meta_key(HEAD), json.dumps({"state": "running", "attempts": 1}))
    rec2 = boot(j2, Reverter())
    assert rec2["outcome"] == "PASSED" and rec2["attempt"] == 2


def test_human_commits_docs_only_releases_and_the_switch_are_not_checked(tmp_path, monkeypatch):
    j = Journal(tmp_path / "j.db")
    own_release(j)
    assert boot(j, Reverter(), head="e" * 40) is None  # the running commit is not the own release
    j2 = Journal(tmp_path / "j2.db")
    own_release(j2, files=("docs/x.md",))
    assert boot(j2, Reverter()) is None
    j3 = Journal(tmp_path / "j3.db")
    own_release(j3)
    monkeypatch.setenv("SYRAX_RELEASE_CHECK", "0")
    assert boot(j3, Reverter()) is None


def test_a_check_past_the_budget_fails(tmp_path):
    async def slow(*_):
        await asyncio.sleep(5)

    out = asyncio.run(releasecheck.run_checks([], health=slow, imports=ok("imports"), budget=0.2))
    assert out[0]["ok"] is True and out[1]["ok"] is False and "budget" in out[1]["detail"]


def test_imports_probe_finds_a_broken_changed_module(tmp_path):
    root = tmp_path / "r"
    (root / "backend" / "syrax").mkdir(parents=True)
    (root / "backend" / "syrax" / "__init__.py").write_text("")
    (root / "backend" / "syrax" / "server.py").write_text("X = 1\n")
    (root / "backend" / "syrax" / "good.py").write_text("Y = 1\n")
    (root / "backend" / "syrax" / "broken.py").write_text("import not_a_module_anywhere\n")
    (root / "tool.py").write_text("def f(:\n")
    good = releasecheck.check_imports(["backend/syrax/good.py", "backend/syrax/test_x.py", "README.md"], root=root)
    assert good["ok"] is True and "2 module(s)" in good["detail"], good
    worse = releasecheck.check_imports(["backend/syrax/broken.py", "tool.py"], root=root)
    assert worse["ok"] is False and "syrax.broken" in worse["detail"] and "tool.py" in worse["detail"], worse


def test_health_polls_until_syrax_answers():
    answers = iter([None, {"name": "other"}, {"name": "SYRAX", "status": "online"}])
    rec = asyncio.run(releasecheck.check_health("http://x/health", wait=5, every=0.01, get=lambda url: next(answers)))
    assert rec["ok"] is True
    rec = asyncio.run(releasecheck.check_health("http://x/health", wait=0.05, every=0.01, get=lambda url: None))
    assert rec["ok"] is False


def test_the_real_revert_path_lands_the_revert(tmp_path):
    root = repo(tmp_path)
    j = Journal(tmp_path / "j.db")
    (root / "backend" / "syrax" / "mod.py").write_text("VALUE = 2\n")
    git(root, "add", "-A")
    git(root, "-c", "user.email=s@x", "-c", "user.name=SYRAX", "commit", "-q", "-m", "syrax: bump VALUE")
    head = git(root, "rev-parse", "HEAD")
    own_release(j, commit=head)
    from syrax import revert

    async def go():
        async def rv(journal, commit, cause, summary, plan, record, root=None, reviewer=None):
            return await revert.revert_commit(journal, commit, cause, summary, plan, record, root=root,
                                              gates=lambda: PASS, reviewer=approve)
        return await releasecheck.after_boot(j, head, lambda: 5, root=root, health=ok("health"),
                                             imports=bad("imports"), reverter=rv)

    rec = asyncio.run(go())
    assert rec["revert"]["outcome"] == "COMMITTED", rec
    assert (root / "backend" / "syrax" / "mod.py").read_text() == "VALUE = 1\n"
    ev = j.events_of_type("release.reverted")
    assert ev[-1]["payload"]["cause"] == "runtime check" and ev[-1]["payload"]["commit"] == head
    assert releasecheck.is_revert(j, rec["revert"]["commit"])
