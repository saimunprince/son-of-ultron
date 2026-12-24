"""Browser recovery (audit 2026-12-24): Chrome died under a task, the page is gone while the port answers, a
navigation that never ends. The agent is told the page state is lost; nothing that may have acted is replayed."""

import asyncio
import subprocess
import types

import pytest
from app.tool.base import BaseTool, ToolResult

from syrax import agent as agent_mod, browser, core as core_mod
from syrax.agent import SyraxAgent
from syrax.journal import get_journal
from syrax.test_bridge import call, reply, script  # noqa: F401
from syrax.test_browser_retry import UNREACHABLE


class FakeChrome:
    """Stands in for the process and the debug port: `up` is whether the port answers, `started` counts launches."""

    def __init__(self):
        self.up, self.started, self.tabs = False, 0, 0

    def poll(self):
        return None

    pid = 4242


@pytest.fixture
def chrome(tmp_path, monkeypatch):
    c = FakeChrome()

    async def alive():
        return c.up

    def popen(args, **kw):
        c.started += 1
        c.up = True
        return c

    async def new_tab():
        c.tabs += 1
        return True

    monkeypatch.setattr(browser, "PROFILE", tmp_path / "prof")
    monkeypatch.setattr(browser, "MANAGED", True)
    monkeypatch.setattr(browser, "_proc", None)
    monkeypatch.setattr(browser, "_adopted", None)
    monkeypatch.setattr(browser, "_was_up", False)
    monkeypatch.setattr(browser, "_lost", None)
    monkeypatch.setattr(browser, "_alive", alive)
    monkeypatch.setattr(browser, "_new_tab", new_tab)
    monkeypatch.setattr(browser, "find_chrome", lambda: "/usr/bin/fake-chrome")
    # browser's own view of subprocess only: the real Popen stays what it is for everything else in the process
    monkeypatch.setattr(browser, "subprocess", types.SimpleNamespace(Popen=popen, DEVNULL=subprocess.DEVNULL))
    monkeypatch.setattr(browser, "shutdown", lambda: None)
    return c


def test_the_first_start_loses_nothing_and_a_restart_says_the_pages_are_gone(chrome):
    assert asyncio.run(browser.ensure_browser()) is None and chrome.started == 1
    assert browser.take_lost() is None  # nothing was open before the first start
    assert asyncio.run(browser.ensure_browser()) is None and chrome.started == 1 and browser.take_lost() is None  # still up
    chrome.up = False  # Chrome died under the task
    assert asyncio.run(browser.ensure_browser()) is None and chrome.started == 2  # restarted, once
    out = asyncio.run(browser.after_call("Example Domain"))
    assert out.startswith("Example Domain\n[SYRAX browser] Chrome had stopped and was started again before this call")
    assert "Open the page again" in out and "never assume the old tab" in out
    assert asyncio.run(browser.after_call("Example Domain")) == "Example Domain"  # said once


def test_a_page_that_is_gone_while_the_port_answers_gets_a_blank_tab_and_the_note(chrome):
    asyncio.run(browser.ensure_browser())
    for gone in ("Error: Target page, context or browser has been closed", "RuntimeError: Target crashed", "Error: Page crashed",
                 "Protocol error (Runtime.evaluate): Session closed. Most likely the page has been closed.", "No target with given id found"):
        assert browser.page_gone(gone), gone
    for fine in ("Example Domain", "RuntimeError: fatal: WebSocket connection closed", UNREACHABLE, "TimeoutError: Timeout 30000ms exceeded", ""):
        assert not browser.page_gone(fine), fine
    out = asyncio.run(browser.after_call("RuntimeError: Target crashed"))
    assert chrome.tabs == 1 and chrome.started == 1  # the browser was not restarted: only a tab was opened
    assert "the page this call worked on is gone (its tab was closed or it crashed); a new blank tab was opened" in out
    chrome.up = False  # the port no longer answers either: the next call's ensure_browser restarts it
    out = asyncio.run(browser.after_call("RuntimeError: Target crashed"))
    assert chrome.tabs == 1 and "a new blank tab was opened" not in out and "is gone" in out


def test_a_browser_the_human_runs_is_left_alone(chrome, monkeypatch):
    monkeypatch.setattr(browser, "MANAGED", False)
    assert asyncio.run(browser.after_call("RuntimeError: Target crashed")) == "RuntimeError: Target crashed" and chrome.tabs == 0


def through_the_agent(script, monkeypatch, outcomes, calls_, delay=0.0):
    ran = []

    class FakeBrowser(BaseTool):
        name: str = "browser_exec"
        description: str = "runs browser code"
        parameters: dict = {"type": "object", "properties": {"code": {"type": "string"}}}

        async def execute(self, code: str = ""):
            ran.append(code)
            await asyncio.sleep(delay)
            out = outcomes[min(len(ran), len(outcomes)) - 1]
            return ToolResult(error=out) if out.startswith(("RuntimeError", "Error")) else ToolResult(output=out)

    patched = SyraxAgent.create.__func__

    async def create(cls, **kw):
        agent = await patched(cls, **kw)
        agent.available_tools.add_tool(FakeBrowser())
        return agent

    monkeypatch.setattr(SyraxAgent, "create", classmethod(create))
    script.queue = calls_
    core = core_mod.get_core()

    async def go():
        tid = await core.submit("read the page", said="read the page", session_id=None, kind="conversation")
        await asyncio.wait_for(core.wait(), 60)
        return tid

    tid = asyncio.run(go())
    return ran, [e for e in get_journal().events(tid, 200) if e["type"] in ("tool.completed", "tool.failed")]


def test_chrome_died_mid_task_the_next_call_runs_once_on_the_new_browser_and_is_told(script, monkeypatch, chrome):
    asyncio.run(browser.ensure_browser())
    chrome.up = False
    ran, results = through_the_agent(script, monkeypatch, ["about:blank"],
                                     [call("browser_exec", {"code": "print(page_info())"}, cid="b1"), reply("The page is gone; I must open it again.")])
    assert chrome.started == 2 and len(ran) == 1  # one restart, and the call ran once
    assert results[0]["type"] == "tool.completed" and "Chrome had stopped and was started again" in results[0]["payload"]["output"]


def test_a_call_whose_page_crashed_is_not_replayed_even_when_it_only_reads(script, monkeypatch, chrome):
    asyncio.run(browser.ensure_browser())
    ran, results = through_the_agent(script, monkeypatch, ["RuntimeError: Target crashed", "Example Domain"],
                                     [call("browser_exec", {"code": "click('Submit order')"}, cid="b1"), reply("The page crashed.")])
    assert len(ran) == 1 and chrome.tabs == 1  # never run a second time: it may have submitted the form
    assert results[0]["type"] == "tool.failed" and "is gone" in results[0]["payload"]["output"]
    assert "Open the page again" in results[0]["payload"]["output"]


def test_a_navigation_that_never_finishes_is_ended_by_the_bound_and_the_task_goes_on(script, monkeypatch, chrome):
    asyncio.run(browser.ensure_browser())
    monkeypatch.setattr(agent_mod, "MCP_TOOL_TIMEOUT_S", 0.2)
    ran, results = through_the_agent(script, monkeypatch, ["never"],
                                     [call("browser_exec", {"code": "wait_for_load()"}, cid="b1"), reply("The page did not load.")], delay=5)
    assert len(ran) == 1 and results[0]["type"] == "tool.failed"
    assert results[0]["payload"]["error_class"] == "timeout" and "did not answer within 0.2 s" in results[0]["payload"]["output"]
    assert get_journal().tasks()[0]["status"] in ("SUCCESS", "PARTIAL")  # it ended; the hung page did not hold it
