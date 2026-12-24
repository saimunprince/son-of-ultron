"""Audit 2026-12-24: (1) intent.uncertain listed the failures that "may have gone out" and took every other one as "did
not happen", so SMTP's "Connection unexpectedly closed", a broken pipe, an SSL EOF or a killed worker let a retry send
twice; a failed send is now uncertain unless its text proves nothing left. (2) A mail draft was removed only after SMTP
answered: when that write failed, the sent draft stayed sendable. It is marked before SMTP and a marked draft is refused."""
import asyncio
import smtplib
import socket

import pytest

from syrax import intent, mail, paths
from syrax.journal import Journal


@pytest.mark.parametrize("output", [
    "mail: the mail server refused or did not answer (Connection unexpectedly closed)",
    "Error: BrokenPipeError: [Errno 32] Broken pipe",
    "Error: ssl.SSLEOFError: EOF occurred in violation of protocol (_ssl.c:2427)",
    "Error: the worker was killed (exit -9)",
    "Error: 500 Internal Server Error",
    "Error: HTTP 429 Too Many Requests",
    "Error: status 408",
    "Traceback (most recent call last):\n  File \"<string>\", line 4, in <module>\nKeyError: 'ok'",
])
def test_a_failed_send_without_proof_is_uncertain(output):
    assert intent.uncertain(output)


@pytest.mark.parametrize("output", [
    "Error: ConnectionRefusedError: [Errno 111] Connection refused",
    "Error: socket.gaierror: [Errno -2] Name or service not known",
    "Error: requests.exceptions.ConnectionError: Failed to resolve 'api.example.org' ([Errno -3] Temporary failure in name resolution)",
    "mail: nothing was sent: the mail server refused or did not answer ((535, b'5.7.8 Username and Password not accepted'))",
    "Error: smtplib.SMTPAuthenticationError: (535, b'bad')",
    "Error: refused: sends an email (EXTERNAL_WRITE) was not named in the request",
    "Error: notify() got an unexpected keyword argument 'sheet'",
    "Error: 1 validation error for SendArgs",
    "Error: HTTPError: 404 Client Error: Not Found for url: https://example.org/x",
    "Error: status code: 403",
    "  File \"<string>\", line 1\n    post(\nSyntaxError: '(' was never closed",
])
def test_a_failure_that_proves_nothing_left_is_not(output):
    assert intent.uncertain(output) is None


def test_the_cut_off_reasons_keep_their_names():
    assert intent.uncertain("Error: TimeoutError: timed out") == "timed out"
    assert intent.uncertain("Error: Connection unexpectedly closed") == "connection lost"
    assert intent.uncertain("Error: the worker was killed (exit -9)") == intent.UNPROVEN


# ——— the mail draft ———


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


@pytest.fixture
def box(tmp_path):
    paths.secret_file(mail.ADDRESS_NAME).parent.mkdir(parents=True, exist_ok=True)
    paths.secret_file(mail.ADDRESS_NAME).write_text("me@gmail.com\n")
    paths.secret_file(mail.PASSWORD_NAME).write_text("abcd efgh ijkl mnop\n")
    j = Journal(tmp_path / "j.db")
    yield j
    j.close()
    for name in (mail.ADDRESS_NAME, mail.PASSWORD_NAME):
        paths.secret_file(name).unlink(missing_ok=True)


def tool_with(j, send):
    tool = mail.MailTool(journal_provider=lambda: j, send_smtp=send)
    did = run(tool.execute("draft", to="bob@example.com", subject="Hello", body="Hi Bob.")).output.split()[1]
    return tool, did


def test_a_sent_draft_whose_removal_failed_is_not_sent_twice(box, monkeypatch):
    sent = []
    tool, did = tool_with(box, lambda acct, m: sent.append(m))
    real, calls = box.set_meta, []

    def failing_after_the_mark(key, value):
        calls.append(key)
        if len(calls) > 1:
            raise RuntimeError("database is locked")
        real(key, value)

    monkeypatch.setattr(box, "set_meta", failing_after_the_mark)
    first = run(tool.execute("send", draft=did))
    assert first.output and "Sent to bob@example.com" in first.output and len(sent) == 1  # it went out: said so
    monkeypatch.setattr(box, "set_meta", real)
    again = run(tool.execute("send", draft=did))
    assert len(sent) == 1 and again.error and "may already have gone out" in again.error and "Sent folder" in again.error
    assert intent.uncertain(f"Error: {again.error}")  # and the ledger keeps holding it


def test_the_mark_is_stored_before_smtp_is_called(box):
    seen = {}
    tool, did = tool_with(box, lambda acct, m: seen.update(mail.drafts(box)[did]))
    assert run(tool.execute("send", draft=did)).output
    assert seen.get(mail.SENDING) and did not in mail.drafts(box)


def test_a_send_cut_off_midway_leaves_the_draft_unsendable(box):
    def cut(acct, m):
        raise smtplib.SMTPServerDisconnected("Connection unexpectedly closed")

    tool, did = tool_with(box, cut)
    out = run(tool.execute("send", draft=did))
    assert out.error and "may already have gone out" in out.error and intent.uncertain(f"Error: {out.error}")
    sent = []
    tool.send_smtp = lambda acct, m: sent.append(m)
    again = run(tool.execute("send", draft=did))
    assert again.error and "may already have gone out" in again.error and not sent


@pytest.mark.parametrize("error", [ConnectionRefusedError(111, "Connection refused"), socket.gaierror(-2, "Name or service not known"),
                                   smtplib.SMTPAuthenticationError(535, b"5.7.8 Username and Password not accepted")])
def test_a_failure_before_anything_left_keeps_the_draft_sendable(box, error):
    def refuse(acct, m):
        raise error

    tool, did = tool_with(box, refuse)
    out = run(tool.execute("send", draft=did))
    assert out.error and "nothing was sent" in out.error and intent.uncertain(f"Error: {out.error}") is None
    assert mail.SENDING not in mail.drafts(box)[did]
    sent = []
    tool.send_smtp = lambda acct, m: sent.append(m)
    assert run(tool.execute("send", draft=did)).output and len(sent) == 1
