"""Test isolation for the SYRAX layer.

Every test gets its own journal file and a fresh core, so no test can touch
backend/config/journal.db or inherit a running task from another test.
"""

import os
import tempfile

import pytest

_tmp = tempfile.mkdtemp()
os.environ.setdefault("SYRAX_DISABLE_BROWSER_USE", "1")
os.environ.setdefault("SYRAX_DISABLE_WHISPER_WARMUP", "1")
os.environ.setdefault("SYRAX_BROWSER", "0")
os.environ.setdefault("SYRAX_REVIEW", "0")  # no real brain calls for cross-review in tests (test_devloop uses fake reviewers)
os.environ.setdefault("SYRAX_RADAR", "0")  # no network catalogue scans from tests (test_radar calls scan directly)
os.environ.setdefault("SYRAX_AUDIT", "0")  # no real npm audit inside radar scans (test_radar_audit fakes it)
# never the real keyboard or mouse from a test (2026-10-30: a gate run pressed a real ctrl+c through GNOME's portal)
os.environ["SYRAX_NO_REAL_INPUT"] = "1"
os.environ.setdefault("SYRAX_MEMORY_FILE", os.path.join(_tmp, "memory.json"))
os.environ.setdefault("SYRAX_HISTORY_FILE", os.path.join(_tmp, "history.jsonl"))
os.environ.setdefault("SYRAX_BRAINS_FILE", os.path.join(_tmp, "brains.json"))
os.environ.setdefault("SYRAX_JOURNAL_FILE", os.path.join(_tmp, "journal.db"))
# 2026-12-01: the keys' folder (syrax.paths) is a temporary one in every test run, set over anything inherited, and the
# start-up migration never moves the real backend/config's files from a test (a launcher test calls launch())
os.environ["SYRAX_SECRETS_DIR"] = os.path.join(_tmp, "secrets")
os.environ["SYRAX_NO_SECRETS_MIGRATION"] = "1"
# 2026-12-15: a test's conversation never wakes the local model to look for facts (autofacts); its own tests switch it on
os.environ["SYRAX_AUTO_MEMORY"] = "0"
# 2026-12-15: the suite's short test requests run under the usual limits (complexity.py); its own tests switch it on
os.environ["SYRAX_COMPLEXITY"] = "0"
# 2026-12-24: the suite's tasks journal no intent record (understand.py: tests compare a task's exact events) and
# carry no note to clarify; its own tests switch it on
os.environ["SYRAX_UNDERSTAND"] = "0"
# 2026-12-24: the suite's tasks journal no verdict (outcome.py: `task.verified` before `task.completed`, for the same
# reason) and no task ends PARTIAL on a criterion; its own tests switch it on
os.environ["SYRAX_OUTCOME"] = "0"
# 2026-12-24: a suite task is never answered a second time by another brain (escalation.py: a default-on second
# attempt would add a task to tests that count them); its own tests switch it on
os.environ["SYRAX_ESCALATION"] = "0"
# 2026-12-16: a test server never samples the real desktop (usage.py); its own tests drive the tracker by hand
os.environ["SYRAX_APP_USAGE"] = "0"
# 2026-12-20: the self-model does not open a connection to measure the network in a test (selfmodel.network)
os.environ["SYRAX_NET_CHECK"] = "0"
os.environ["SYRAX_QUIET_DETECT"] = "0"  # the machine's own recorders and calls are not read in tests
os.environ["SYRAX_HANDS_YIELD"] = "0"  # the real idle monitor is not read in tests; test_handsyield turns it on with its own reader
# 2026-12-24: a test server never starts the housekeeping loop (housekeeping.py: the real daily backup and the
# journal's pruning); its own tests call tick() by hand
os.environ["SYRAX_HOUSEKEEPING"] = "0"


@pytest.fixture(autouse=True)
def fresh_journal_and_core(tmp_path):
    import syrax.journal as journal_mod

    # A MonkeyPatch of its own, not the test's `monkeypatch`: live 2026-10-15 (objective 232) a test that
    # called monkeypatch.undo() undid this isolation too, and its later rows went to another journal.
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setenv("SYRAX_JOURNAL_FILE", str(tmp_path / "journal.db"))
    monkeypatch.setattr(journal_mod, "_journal", None)
    try:
        import syrax.skills as skills_mod

        monkeypatch.setattr(skills_mod, "SKILLS_ROOT", tmp_path / "skills")  # never write into backend/skills
    except Exception:
        pass
    try:
        import syrax.brains as brains_mod

        async def _no_local(self, wait_s):  # never wait for, or call, the real Ollama on this machine in a test
            return False

        monkeypatch.setattr(brains_mod.BrainRouter, "_local_ready", _no_local)
    except Exception:
        pass
    try:
        import syrax.core as core_mod
    except Exception:  # core imports the agent stack; journal-only tests don't need it
        core_mod = None
    if core_mod is not None:
        monkeypatch.setattr(core_mod, "_core", None)
    yield
    j = journal_mod._journal
    if j is not None:
        j.close()
    monkeypatch.undo()
