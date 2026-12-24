"""Audit 2026-12-24: a resumed task did not set python_execute's write boundary (tools.TASK_KIND, tools.WRITE_ROOTS)
the way a fresh start does, so it ran under whatever the task before it had left there."""

import asyncio
import os

os.environ.setdefault("SYRAX_DISABLE_BROWSER_USE", "1")

from syrax import tools  # noqa: E402
from syrax.core import Core  # noqa: E402
from syrax.journal import Journal  # noqa: E402
from syrax.test_resume_human_context import ContextAgent, say  # noqa: E402
from syrax.test_resume_race import interrupted  # noqa: E402


def core_with(tmp_path, agent):
    c = Core(Journal(tmp_path / "j.db"))
    c.devloop.begin_task = lambda: None
    c._dirty_repo_info = lambda: None

    async def build():
        return agent

    c._build_agent = build
    return c


def test_a_resumed_conversation_runs_under_a_conversations_boundary_not_the_last_tasks(tmp_path, monkeypatch):
    seen = []

    class Watching(ContextAgent):
        async def run(self, request):
            seen.append((request, tools.TASK_KIND, tools.WRITE_ROOTS))
            return await super().run(request)

    c = core_with(tmp_path, Watching())
    t = interrupted(c.journal, "the old conversation")
    c.journal.checkpoint_sync(t, "thinking", completed_steps=[], verified={}, context=[say("the resumed chat")], evidence_state="PARTIAL")
    # what own work, or a quality case, left behind before the resume
    monkeypatch.setattr(tools, "TASK_KIND", "autonomous")
    monkeypatch.setattr(tools, "WRITE_ROOTS", ("/somewhere/else",))

    async def go():
        assert await c.resume(t, "s1") is None
        await c.wait()
        assert await c.submit("a fresh one", "a fresh one", "s1")
        await c.wait()

    asyncio.run(go())
    assert seen == [("Continue the interrupted task: the old conversation", "conversation", ()), ("a fresh one", "conversation", ())]


def test_one_helper_sets_the_boundary_for_every_kind(tmp_path, monkeypatch):
    c = core_with(tmp_path, ContextAgent())
    monkeypatch.setattr(tools, "TASK_KIND", None)
    monkeypatch.setattr(tools, "WRITE_ROOTS", ("/stale",))
    c._confine("autonomous")
    assert (tools.TASK_KIND, tools.WRITE_ROOTS) == ("autonomous", ())
    c.quality.ws = tmp_path / "case"
    c._confine("eval")
    assert (tools.TASK_KIND, tools.WRITE_ROOTS) == ("eval", (tmp_path / "case",))  # a quality case writes its own folder
    c._confine("conversation")
    assert (tools.TASK_KIND, tools.WRITE_ROOTS) == ("conversation", ())
