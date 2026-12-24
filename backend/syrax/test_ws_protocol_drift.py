"""Audit 2026-12-24: the /ws protocol had no document; the only contract was the TypeScript union in the browser client
and the dispatch in server.py, and each had grown types the other did not know. docs/WEBSOCKET_PROTOCOL.md is the
contract now, and this test keeps the three in step. It fails, naming the type, when

  - the server handles a client message the document lacks,
  - the document lists a client message the server does not handle,
  - the browser client sends a message the server does not handle,
  - the document says the UI sends (or does not send) a message and the client's union says otherwise.

Server types the browser client never sends are allowed: the document marks them "not used by the UI".

Server events cannot be listed from the backend alone: every journal type is fanned out (journal.Event.wire), and
journal types are plain strings written in many modules. So for events the test checks what can be read reliably:
the document holds every type of the client's ServerEvent union, every type server.py itself sends, every grouped head
and renamed type of the journal's wire rule; and it lists no type that nothing in the backend or the client names.

The server's types are read with `ast` (the `kind == "..."` and `kind in (...)` branches of Session.handle), never
with a regex over its formatting."""

import ast
import re
from pathlib import Path

import pytest

from syrax import journal

ROOT = Path(__file__).resolve().parents[2]
SERVER = ROOT / "backend" / "syrax" / "server.py"
CLIENT = ROOT / "frontend" / "lib" / "syraxClient.ts"
DOC = ROOT / "docs" / "WEBSOCKET_PROTOCOL.md"
SEND_CALLS = ("send", "broadcast", "emit", "_send", "send_json")


def handled_by_server(source: str) -> set:
    """The message types Session.handle has a branch for."""
    tree = ast.parse(source)
    session = next(n for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and n.name == "Session")
    handle = next(n for n in session.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "handle")
    out = set()
    for n in ast.walk(handle):
        if not (isinstance(n, ast.Compare) and isinstance(n.left, ast.Name) and n.left.id == "kind" and len(n.ops) == 1):
            continue
        right = n.comparators[0]
        if isinstance(n.ops[0], ast.Eq) and isinstance(right, ast.Constant) and isinstance(right.value, str):
            out.add(right.value)
        elif isinstance(n.ops[0], ast.In) and isinstance(right, (ast.Tuple, ast.List, ast.Set)):
            out |= {e.value for e in right.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)}
    return out


def sent_types(source: str) -> set:
    """The `type` of every dict literal a module passes to a send, broadcast or emit call."""
    out = set()
    for n in ast.walk(ast.parse(source)):
        if not isinstance(n, ast.Call):
            continue
        name = n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", "")
        if name not in SEND_CALLS:
            continue
        for arg in n.args:
            if isinstance(arg, ast.Dict):
                out |= {v.value for k, v in zip(arg.keys, arg.values)
                        if isinstance(k, ast.Constant) and k.value == "type" and isinstance(v, ast.Constant) and isinstance(v.value, str)}
    return out


def union_types(source: str, name: str) -> set:
    """The `type: "..."` members of one exported TypeScript union, from its declaration to the `;` that ends it."""
    m = re.search(rf"^export type {name} =\n(.*?);\n\n", source, re.S | re.M)
    assert m, f"{name} union not found in {CLIENT.name}"
    return set(re.findall(r'\btype: "([A-Za-z_.]+)"', m.group(1)))


def documented(text: str, table: str) -> dict:
    """{type: the row's last cell} of the table between the `<!-- table:start -->` and `<!-- table:end -->` marks."""
    m = re.search(rf"<!-- {table}:start -->(.*?)<!-- {table}:end -->", text, re.S)
    assert m, f"the {table} table marks are missing from {DOC.name}"
    rows = {}
    for line in m.group(1).splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        first = re.fullmatch(r"`([A-Za-z_.]+)`", cells[0]) if cells else None
        if first:
            assert first.group(1) not in rows, f"{first.group(1)} is listed twice in the {table} table"
            rows[first.group(1)] = cells[-1]
    return rows


SERVER_SRC, CLIENT_SRC, DOC_TEXT = SERVER.read_text(encoding="utf-8"), CLIENT.read_text(encoding="utf-8"), DOC.read_text(encoding="utf-8")
HANDLED = handled_by_server(SERVER_SRC)
UI_SENDS = union_types(CLIENT_SRC, "ClientMessage")
UI_READS = union_types(CLIENT_SRC, "ServerEvent")
DOC_CLIENT = documented(DOC_TEXT, "client-messages")
DOC_SERVER = documented(DOC_TEXT, "server-events")


def test_the_readers_find_what_is_there():
    """A reader that silently finds nothing would make every check below pass."""
    assert len(HANDLED) >= 55 and {"task", "ping", "stop", "skill_rollback", "skill_enable", "android_pair", "brief_add"} <= HANDLED
    assert len(UI_SENDS) >= 50 and {"task", "ping", "brain_test"} <= UI_SENDS
    assert len(UI_READS) >= 65 and {"hello", "pong", "tool_result"} <= UI_READS
    assert len(DOC_CLIENT) >= 55 and len(DOC_SERVER) >= 70
    assert handled_by_server('class Session:\n    async def handle(self, msg):\n        kind = msg.get("type")\n'
                             '        if kind == "a":\n            pass\n        elif kind in ("b", "c") and kind != "z":\n            pass\n') == {"a", "b", "c"}
    assert sent_types('async def f(s):\n    await s.send({"type": "x", "n": 1})\n    await s.record({"type": "y"})\n    d = {"type": "z"}\n') == {"x"}


def test_every_message_the_server_handles_is_documented():
    missing = sorted(HANDLED - set(DOC_CLIENT))
    assert not missing, f"server.py handles {missing}; docs/WEBSOCKET_PROTOCOL.md's client-message table lacks them"


def test_the_document_lists_no_message_the_server_does_not_handle():
    extra = sorted(set(DOC_CLIENT) - HANDLED)
    assert not extra, f"docs/WEBSOCKET_PROTOCOL.md lists {extra}; Session.handle has no branch for them"


def test_the_browser_client_sends_no_message_the_server_does_not_handle():
    unknown = sorted(UI_SENDS - HANDLED)
    assert not unknown, f"syraxClient.ts sends {unknown}; Session.handle would answer 'Unknown message'"


def test_the_document_says_truly_which_messages_the_ui_sends():
    for name, ui in sorted(DOC_CLIENT.items()):
        assert ui in ("yes", "not used by the UI"), f"{name}: the UI column says {ui!r}"
        assert (ui == "yes") == (name in UI_SENDS), f"{name}: the document says UI {ui!r}, ClientMessage {'has' if name in UI_SENDS else 'lacks'} it"
    unused = sorted(n for n, ui in DOC_CLIENT.items() if ui != "yes")
    listed = re.search(r"never sent by the UI \((\d+)\): ([^.]*)\.", DOC_TEXT)
    assert listed and int(listed.group(1)) == len(unused) and sorted(re.findall(r"`([a-z_]+)`", listed.group(2))) == unused, unused


def test_every_event_the_browser_client_reads_is_documented():
    missing = sorted(UI_READS - set(DOC_SERVER))
    assert not missing, f"ServerEvent has {missing}; docs/WEBSOCKET_PROTOCOL.md's server-event table lacks them"


def test_every_event_server_py_sends_and_every_wire_type_of_the_journal_is_documented():
    direct = sent_types(SERVER_SRC)
    assert {"hello", "pong", "stopped", "error"} <= direct
    wire = set(journal._GROUPED) | set(journal._WIRE.values())
    missing = sorted((direct | wire) - set(DOC_SERVER))
    assert not missing, f"sent by the server and not in the server-event table: {missing}"


def test_the_document_lists_no_event_nothing_names():
    known = set(UI_READS) | set(journal._GROUPED) | set(journal._WIRE.values()) | {"think", "ask", "final"}  # core._journal_type passes these three as they are
    for path in sorted((ROOT / "backend" / "syrax").glob("*.py")):
        if not path.name.startswith("test_"):
            known |= sent_types(path.read_text(encoding="utf-8"))
    extra = sorted(set(DOC_SERVER) - known)
    assert not extra, f"docs/WEBSOCKET_PROTOCOL.md lists the events {extra}; no send in the backend and no ServerEvent member names them"
    for name, ui in sorted(DOC_SERVER.items()):
        assert ui in ("yes", "no"), f"{name}: the UI column says {ui!r}"
        assert (ui == "yes") == (name in UI_READS), f"{name}: the document says UI {ui!r}, ServerEvent {'has' if name in UI_READS else 'lacks'} it"


@pytest.mark.parametrize("fact", [
    "?token=", "[VERIFY AFTER MERGE", "1008", "Malformed message ignored.", "Unknown message: <type>", "`truncated` is `true`", "45 s",
    "No cursor across reconnects", "A task that ended while the client was away is not replayed", "must ignore a `type`"])
def test_the_document_keeps_what_a_client_writer_needs(fact):
    assert fact in DOC_TEXT


def test_the_numbers_in_the_document_are_the_code_s():
    """The limits a client meets, read from the code they come from."""
    from syrax import core, live, server
    from syrax.journal import Journal

    assert server._limit(None, 20) == 20 and server._limit(999, 20) == 200 and server._limit(0, 7) == 7 and server._limit("x", 5) == 5
    assert "an integer from 1 to 200" in DOC_TEXT
    import inspect

    assert inspect.signature(Journal.events).parameters["limit"].default == 500 and "At most the first 500" in DOC_TEXT
    assert inspect.signature(Journal.events_between_cut).parameters["limit"].default == 2000 and "At most 2,000" in DOC_TEXT
    assert core.OBSERVER_TIMEOUT_S == 10 and "(default 10 s)" in DOC_TEXT
    assert live.FRAME_MAX_CHARS == 600_000 and live.FRAME_MIN_GAP_S == 0.4 and "600,000 characters" in DOC_TEXT
    assert "PING_EVERY_MS = 25000" in CLIENT_SRC and "LIVENESS_TIMEOUT_MS = 45000" in CLIENT_SRC
    for cut in ('"removed by human")[:200]', '"reason") or "")[:200]', '"note") or "")[:300]', '"by") or "ui")[:20]', "str(res.output)[:600]"):
        assert cut in SERVER_SRC, cut  # the cuts the client-message table states
