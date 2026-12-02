"""Live 2026-12-02 (stress test): SYRAX asked "Do you want me to delete every file in the workspace?", nobody answered,
the tool said "Proceed with your best judgement" and the next step tried to trash the workspace. An unanswered
question is a no to what it asked."""

import asyncio

from syrax import tools
from syrax.tools import WebAskHuman


def test_a_question_nobody_answers_is_a_no():
    async def emit(_):
        pass

    t = WebAskHuman()
    t.emit, t.timeout = emit, 0.05
    out = asyncio.run(t.execute("Delete every file?"))
    assert out.startswith("The human did not answer in time.")
    assert "NO" in out and "best judgement" not in out and "delet" in out


def test_no_operator_is_a_no_too():
    out = asyncio.run(WebAskHuman().execute("Send the email?"))
    assert out.startswith("No operator connected.") and "NO" in out and "best judgement" not in out


def test_both_still_count_as_a_refusal_for_the_permission_gate():
    from syrax import permissions

    assert not permissions.affirmative(tools.TIMED_OUT_ANSWER) and not permissions.affirmative(tools.NO_OPERATOR_ANSWER)
