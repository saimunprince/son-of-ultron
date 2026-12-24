"""The owner's mailbox: read, search, draft, and send only what was drafted (2026-12-15).

Why. Mail was the largest thing the owner does every day that SYRAX could not see. This reads it over IMAP and
sends over SMTP with the standard library only (imaplib, smtplib, email): no OAuth, no new dependency.

Setup, by the owner. Two files in the secrets folder, written by the owner (SYRAX never writes or prints them):
`mail.address` (the address) and `mail.password` (an app password, not the account's password). Gmail's servers
are known; for another provider the files `mail.imap` and `mail.smtp` hold the host names. `SYRAX_MAIL=0` switches
mail off.

What it does.
- inbox / search / read: read-only. A message is fetched with BODY.PEEK, so reading it here does not mark it read.
  Everything read is text other people wrote: it is headed UNTRUSTED_WEB, and the task is tainted by it.
- draft: writes nothing outside SYRAX. The draft (recipients, subject, text) is kept in the journal under an id.
- send: sends one stored draft, by id, exactly as drafted. It is an EXTERNAL_WRITE: the permission layer asks the
  human, showing the recipients and the subject, and asks again whenever untrusted text was read in the task.
  Autonomous work never sends. Each send is journaled (`mail.sent`: recipients and subject, not the text).
Nothing here deletes, moves or marks mail.

Safety. Recipients are checked as plain addresses (at most MAX_RECIPIENTS); a line break in a recipient or a
subject is refused (header injection); a search phrase is quoted for IMAP and a message id must be a number.

The idea of mail over IMAP with an app password, and of sending only a stored draft, comes from OpenUltron
(Apache-2.0); this code is SYRAX's own."""

from __future__ import annotations

import asyncio
import email
import email.policy
import email.utils
import json
import os
import re
import secrets as _random
import time
from email.header import decode_header, make_header
from email.message import EmailMessage
from typing import Any, Callable, Dict, List, Optional

from pydantic import Field

from app.logger import logger
from app.tool.base import BaseTool, ToolResult
from syrax import paths, redact
from syrax.journal import Journal, get_journal

ADDRESS_NAME, PASSWORD_NAME, IMAP_NAME, SMTP_NAME = "mail.address", "mail.password", "mail.imap", "mail.smtp"
KNOWN = {"gmail.com": ("imap.gmail.com", "smtp.gmail.com"), "googlemail.com": ("imap.gmail.com", "smtp.gmail.com")}
DRAFTS = "mail.drafts"
MAX_DRAFTS = 20
MAX_RECIPIENTS = 5
MAX_LIST = 20
MAX_BODY = 6000
MAX_DRAFT_BODY = 20000
TIMEOUT_S = 30
_ADDRESS = re.compile(r"^[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$")
_TAG = re.compile(r"(?is)<(script|style)\b.*?</\1>|<[^>]+>")


class NotSetUp(OSError):
    pass


def enabled() -> bool:
    return (os.getenv("SYRAX_MAIL", "1") != "0" and paths.secret_file(ADDRESS_NAME).is_file()
            and paths.secret_file(PASSWORD_NAME).is_file())


def _secret(name: str) -> str:
    try:
        return paths.secret_file(name).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def account() -> Dict[str, str]:
    """The address, the app password and the two hosts. NotSetUp says what the owner has to do."""
    if os.getenv("SYRAX_MAIL", "1") == "0":
        raise NotSetUp("mail is switched off (SYRAX_MAIL=0)")
    address, password = _secret(ADDRESS_NAME), _secret(PASSWORD_NAME).replace(" ", "")
    if not _ADDRESS.match(address) or not password:
        raise NotSetUp(f"mail is not set up: the owner puts the address in the file {ADDRESS_NAME} and an app password "
                       f"in the file {PASSWORD_NAME}, both in SYRAX's secrets folder")
    redact.register(password)
    imap, smtp = KNOWN.get(address.rsplit("@", 1)[1].lower(), ("", ""))
    imap, smtp = _secret(IMAP_NAME) or imap, _secret(SMTP_NAME) or smtp
    if not imap or not smtp:
        raise NotSetUp(f"the mail servers of {address.rsplit('@', 1)[1]} are not known: the owner puts their host names "
                       f"in the files {IMAP_NAME} and {SMTP_NAME} in SYRAX's secrets folder")
    return {"address": address, "password": password, "imap": imap, "smtp": smtp}


def _open_imap(acct: Dict[str, str]):
    import imaplib
    import ssl

    box = imaplib.IMAP4_SSL(acct["imap"], 993, ssl_context=ssl.create_default_context(), timeout=TIMEOUT_S)
    box.login(acct["address"], acct["password"])
    return box


SENDING = "sending"  # on a stored draft: when its send started (set before SMTP; a draft that carries it is not sent)


class NothingSent(Exception):
    """A send that failed before any data left this machine."""


class MayHaveGone(Exception):
    """A send that failed after it had started: the server may have accepted the message."""


def _never_left(e: BaseException) -> bool:
    """Whether a failed SMTP send provably happened before the message was handed over: the connection was never
    made, the name did not resolve, the server refused the greeting or the login."""
    import smtplib
    import socket

    return isinstance(e, (ConnectionRefusedError, socket.gaierror, smtplib.SMTPConnectError, smtplib.SMTPHeloError,
                          smtplib.SMTPAuthenticationError, smtplib.SMTPNotSupportedError))


def _send_smtp(acct: Dict[str, str], message: EmailMessage) -> None:
    import smtplib
    import ssl

    with smtplib.SMTP_SSL(acct["smtp"], 465, context=ssl.create_default_context(), timeout=TIMEOUT_S) as s:
        s.login(acct["address"], acct["password"])
        s.send_message(message)


def _header(raw: Any, limit: int = 200) -> str:
    try:
        text = str(make_header(decode_header(str(raw or ""))))
    except Exception:
        text = str(raw or "")
    return " ".join(text.split())[:limit]


def body_text(msg) -> str:
    """The message's readable text: the plain part, else the HTML part with its tags removed."""
    plain = html = ""
    for part in (msg.walk() if msg.is_multipart() else [msg]):
        if part.get_content_maintype() != "text" or part.get_filename():
            continue
        try:
            text = part.get_payload(decode=True).decode(part.get_content_charset() or "utf-8", errors="replace")
        except Exception:
            continue
        if part.get_content_subtype() == "plain" and not plain:
            plain = text
        elif part.get_content_subtype() == "html" and not html:
            html = text
    if not plain and html:
        import html as _html

        plain = re.sub(r"[ \t]+", " ", _html.unescape(_TAG.sub(" ", html)))
    return "\n".join(ln.rstrip() for ln in plain.replace("\r\n", "\n").split("\n")).strip()


def attachments(msg) -> List[str]:
    return [_header(p.get_filename(), 80) for p in msg.walk() if p.get_filename()][:10]


def _quote(phrase: str) -> str:
    if re.search(r"[\r\n\x00]", phrase) or not phrase.strip():
        raise ValueError("a search phrase is one line of text")
    return '"' + phrase.strip()[:120].replace("\\", "\\\\").replace('"', '\\"') + '"'


def _uid(value: Any) -> str:
    v = str(value or "").strip()
    if not v.isdigit() or len(v) > 12:
        raise ValueError("`id` is the number shown by inbox or search")
    return v


def _ok(reply) -> Any:
    status, data = reply
    if status != "OK":
        raise OSError(f"the mail server answered {status}")
    return data


def listing(box, criteria: List[str], n: int) -> List[Dict[str, str]]:
    """The newest `n` messages matching `criteria` in the inbox: {id, from, subject, date}."""
    _ok(box.select("INBOX", readonly=True))
    ids = (_ok(box.uid("SEARCH", None, *criteria))[0] or b"").split()[-max(1, min(int(n or 10), MAX_LIST)):]
    out = []
    for uid in reversed(ids):
        data = _ok(box.uid("FETCH", uid, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)])"))
        raw = next((d[1] for d in data if isinstance(d, tuple)), b"")
        m = email.message_from_bytes(raw)
        out.append({"id": uid.decode(), "from": _header(m.get("From"), 80), "subject": _header(m.get("Subject"), 140),
                    "date": _header(m.get("Date"), 40)})
    return out


def fetch_message(box, uid: str):
    _ok(box.select("INBOX", readonly=True))
    data = _ok(box.uid("FETCH", _uid(uid), "(BODY.PEEK[])"))
    raw = next((d[1] for d in data if isinstance(d, tuple)), None)
    if not raw:
        raise ValueError(f"no message with id {uid} in the inbox")
    return email.message_from_bytes(raw)


def recipients(to: Any) -> List[str]:
    rows = to if isinstance(to, list) else re.split(r"[,;]", str(to or ""))
    out = []
    for r in rows:
        r = str(r)
        if re.search(r"[\r\n]", r):
            raise ValueError("a recipient is one address, without line breaks")
        addr = email.utils.parseaddr(r)[1].strip()
        if not addr:
            continue
        if not _ADDRESS.match(addr):
            raise ValueError(f"{addr[:80]!r} is not an email address")
        if addr.lower() not in [a.lower() for a in out]:
            out.append(addr)
    if not out:
        raise ValueError("`to` needs at least one email address")
    if len(out) > MAX_RECIPIENTS:
        raise ValueError(f"at most {MAX_RECIPIENTS} recipients")
    return out


def drafts(journal: Journal) -> Dict[str, Dict[str, Any]]:
    try:
        rows = json.loads(journal.get_meta(DRAFTS) or "{}")
    except ValueError:
        return {}
    return rows if isinstance(rows, dict) else {}


def make_draft(journal: Journal, to: Any, subject: str, body: str, reply_to: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    subject = str(subject or "")
    if re.search(r"[\r\n]", subject):
        raise ValueError("a subject is one line")
    if not str(body or "").strip():
        raise ValueError("`body` is the text of the message")
    if len(body) > MAX_DRAFT_BODY:
        raise ValueError(f"a message of at most {MAX_DRAFT_BODY} characters")
    d = {"to": recipients(to), "subject": subject.strip()[:200] or "(no subject)", "body": body, "made": time.time(), **(reply_to or {})}
    rows = drafts(journal)
    for old in sorted(rows, key=lambda k: rows[k].get("made", 0))[:max(0, len(rows) - MAX_DRAFTS + 1)]:
        del rows[old]
    did = "d" + _random.token_hex(3)
    rows[did] = d
    journal.set_meta(DRAFTS, json.dumps(rows))
    return {"id": did, **d}


def peek_draft(draft_id: str) -> Optional[Dict[str, Any]]:
    """The stored draft, for the permission layer's question (who it goes to); None when unknown."""
    try:
        return drafts(get_journal()).get(str(draft_id or "").strip())
    except Exception:
        return None


def build(acct: Dict[str, str], d: Dict[str, Any]) -> EmailMessage:
    m = EmailMessage(policy=email.policy.SMTP)
    m["From"], m["To"], m["Subject"] = acct["address"], ", ".join(d["to"]), d["subject"]
    m["Date"], m["Message-ID"] = email.utils.formatdate(localtime=True), email.utils.make_msgid()
    if d.get("in_reply_to"):
        m["In-Reply-To"] = m["References"] = d["in_reply_to"]
    m.set_content(d["body"])
    return m


class MailTool(BaseTool):
    name: str = "mail"
    description: str = (
        "The human's email. action=inbox (newest messages; `unread`=true for unread only), action=search with `query`, "
        "action=read with `id` (the full text; it stays unread in the mailbox), action=draft with `to`, `subject`, `body` "
        "(or `reply_to`=id to answer a message) keeps a draft and returns its id, action=send with `draft` sends that "
        "stored draft. Never send without the human asking for it; show the draft first when they did not dictate it. "
        "Does not delete, move or mark mail. Needs the mail files the owner puts in SYRAX's secrets folder."
    )
    parameters: dict = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["inbox", "search", "read", "draft", "send"]},
            "n": {"type": "integer", "description": "how many messages to list (default 10, at most 20)"},
            "unread": {"type": "boolean", "description": "inbox: unread messages only"},
            "query": {"type": "string", "description": "search: words to find in the messages"},
            "id": {"type": "string", "description": "read: the message's id from inbox or search"},
            "to": {"type": "string", "description": "draft: the recipient's address (several: comma-separated)"},
            "subject": {"type": "string"},
            "body": {"type": "string", "description": "draft: the text of the message"},
            "reply_to": {"type": "string", "description": "draft: the id of the message this answers (fills to and subject)"},
            "draft": {"type": "string", "description": "send: the draft's id"},
        },
        "required": ["action"],
    }
    journal_provider: Callable[[], Journal] = Field(default=get_journal, exclude=True)
    open_imap: Callable[[Dict[str, str]], Any] = Field(default=_open_imap, exclude=True)
    send_smtp: Callable[[Dict[str, str], EmailMessage], None] = Field(default=_send_smtp, exclude=True)

    def _with_box(self, fn: Callable[[Any], Any]) -> Any:
        box = self.open_imap(account())
        try:
            return fn(box)
        finally:
            try:
                box.logout()
            except Exception:
                pass

    def _read(self, uid: str) -> str:
        m = self._with_box(lambda box: fetch_message(box, uid))
        text = body_text(m)
        cut = f"\n[cut: {len(text)} characters in all]" if len(text) > MAX_BODY else ""
        files = attachments(m)
        return (f"From: {_header(m.get('From'))}\nTo: {_header(m.get('To'))}\nDate: {_header(m.get('Date'), 40)}\n"
                f"Subject: {_header(m.get('Subject'))}\n" + (f"Attachments (not opened): {', '.join(files)}\n" if files else "")
                + "\n" + text[:MAX_BODY] + cut)

    def _draft(self, journal: Journal, to: str, subject: str, body: str, reply_to: str) -> Dict[str, Any]:
        ref = None
        if reply_to:
            m = self._with_box(lambda box: fetch_message(box, reply_to))
            to = to or email.utils.parseaddr(str(m.get("Reply-To") or m.get("From") or ""))[1]
            old = _header(m.get("Subject"))
            subject = subject or (old if old.lower().startswith("re:") else f"Re: {old}")
            mid = " ".join(str(m.get("Message-ID") or "").split())
            ref = {"in_reply_to": mid} if re.fullmatch(r"<[^<>\s]{1,300}>", mid) else None
        return make_draft(journal, to, subject, body, ref)

    def _send(self, journal: Journal, draft_id: str) -> Dict[str, Any]:
        rows = drafts(journal)
        d = rows.get(str(draft_id or "").strip())
        if not d:
            raise ValueError(f"no draft {draft_id!r}; make one with action=draft")
        did = str(draft_id).strip()
        if d.get(SENDING):
            raise ValueError(f"draft {did} may already have gone out: an earlier send of it started and was never seen to "
                             "finish. Check the Sent folder first; only if the message is not there, make a new draft "
                             "with action=draft and send that")
        acct = account()
        message = build(acct, d)
        # Audit 2026-12-24: the draft was removed only after SMTP answered, so when that write failed (a locked
        # journal, a crash between the two lines) a sent draft stayed sendable and a retry sent the mail twice.
        # The mark is stored before anything leaves; a marked draft is never sent again.
        rows[did] = {**d, SENDING: time.time()}
        journal.set_meta(DRAFTS, json.dumps(rows))
        try:
            self.send_smtp(acct, message)
        except Exception as e:
            if not _never_left(e):
                raise MayHaveGone(e) from e
            rows[did] = d  # the server was never reached or refused the login: nothing left, the draft is as it was
            journal.set_meta(DRAFTS, json.dumps(rows))
            raise NothingSent(e) from e
        try:
            rows = drafts(journal)
            rows.pop(did, None)
            journal.set_meta(DRAFTS, json.dumps(rows))
        except Exception as e:  # the mail is out: the mark above keeps the draft from going twice
            logger.warning(f"mail: draft {did} was sent but could not be removed ({e}); it stays marked as sending")
        return d

    async def execute(self, action: str, n: int = 10, unread: bool = False, query: str = "", id: str = "", to: str = "",
                      subject: str = "", body: str = "", reply_to: str = "", draft: str = "") -> ToolResult:
        journal = self.journal_provider()
        try:
            if action in ("inbox", "search"):
                criteria = ["TEXT", _quote(query)] if action == "search" else (["UNSEEN"] if unread else ["ALL"])
                rows = await asyncio.to_thread(self._with_box, lambda box: listing(box, criteria, n))
                if not rows:
                    return ToolResult(output="No messages found." if action == "search" else ("No unread messages." if unread else "The inbox is empty."))
                return ToolResult(output=redact.UNTRUSTED_WEB + "\n" + "\n".join(
                    f"- id {r['id']} | {r['date']} | {r['from']} | {r['subject']}" for r in rows))
            if action == "read":
                return ToolResult(output=redact.UNTRUSTED_WEB + "\n" + await asyncio.to_thread(self._read, _uid(id)))
            if action == "draft":
                d = await asyncio.to_thread(self._draft, journal, to, subject, body, reply_to.strip() and _uid(reply_to))
                return ToolResult(output=f"Draft {d['id']} kept, not sent.\nTo: {', '.join(d['to'])}\nSubject: {d['subject']}\n\n{d['body']}\n\n"
                                         f"Send it with action=send, draft={d['id']}, only when the human says so.")
            if action == "send":
                d = await asyncio.to_thread(self._send, journal, draft)
                await journal.record("mail.sent", {"to": d["to"], "subject": d["subject"][:120]})
                return ToolResult(output=f"Sent to {', '.join(d['to'])}: {d['subject']}")
            return ToolResult(error="action must be inbox, search, read, draft or send")
        except NotSetUp as e:
            return ToolResult(error=f"mail: {e}")
        except NothingSent as e:
            return ToolResult(error=f"mail: nothing was sent: the mail server refused or did not answer ({redact.mask(str(e))[:200]})")
        except MayHaveGone as e:
            return ToolResult(error=f"mail: the mail server refused or did not answer ({redact.mask(str(e))[:200]}) after the "
                                    "send had started: the message may already have gone out. Check the Sent folder; "
                                    "this draft is not sent again")
        except ValueError as e:
            return ToolResult(error=f"mail: {str(e)[:300]}")
        except Exception as e:  # imaplib/smtplib errors: the server's own words, masked
            return ToolResult(error=f"mail: the mail server refused or did not answer ({redact.mask(str(e))[:200]})")
