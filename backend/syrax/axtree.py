"""A web page as text with numbered elements: `browser_page` (2026-12-15).

Why. To see a page SYRAX had a screenshot (an image every brain must be able to read, and many free ones cannot)
or the page's HTML (long, and it says little about what can be clicked). Chrome already keeps a tree of what a page
means: headings, links, buttons, fields, each with its name and state (the accessibility tree a screen reader
uses). This tool prints that tree as short lines, each element with a number, and clicks or types into an element
by its number. It is smaller than a screenshot or the HTML, and a click lands on the element, not on a pixel.
Idea from OpenUltron's browser_axtree (Apache-2.0); this code is SYRAX's own.

How. It talks to SYRAX's own browser (browser.py, the same one the Browser Use tools drive) over the Chrome
DevTools Protocol on 127.0.0.1: `Accessibility.getFullAXTree` for the outline; `DOM.getBoxModel` and
`Input.dispatchMouseEvent` for a click; `DOM.focus` and `Input.insertText` for typing; `Page.navigate` to open an
address. An element's number is Chrome's own node id for it, valid until the page changes; after a click, a typed
text or a new page, the outline is read again.

Safety. The tool's name starts with `browser_`, so it gets what every browser tool gets: its text is headed as
untrusted web content, the task is tainted by it, the core's own pages and local secret files are refused by the
permission layer, and a call that does not answer is abandoned. It only ever talks to the local debug port.
No new dependency (websockets, httpx)."""

from __future__ import annotations

import asyncio
import json
from typing import Any, Callable, Dict, List, Optional

from pydantic import Field

from app.tool.base import BaseTool, ToolResult
from syrax import netsafe

MAX_LINES = 350
MAX_CHARS = 14000
NAME_CHARS = 140
CALL_TIMEOUT_S = 15.0
LOAD_TIMEOUT_S = 20.0
# what a human can act on: these always get a number
INTERACTIVE = frozenset({"link", "button", "textbox", "searchbox", "combobox", "checkbox", "radio", "switch", "slider", "spinbutton",
                         "menuitem", "menuitemcheckbox", "menuitemradio", "tab", "option", "listbox", "treeitem", "textarea"})
# containers that say nothing themselves: their children are printed, they are not
SKIP = frozenset({"generic", "none", "presentation", "group", "paragraph", "div", "section", "sectionheader", "sectionfooter", "list",
                  "listitem", "rowgroup", "row", "cell", "gridcell", "layouttable", "layouttablerow", "layouttablecell", "strong",
                  "emphasis", "mark", "time", "blockquote", "figure", "form", "labeltext", "legend", "linebreak", "inlinetextbox",
                  "listmarker", "ignored", "rootwebarea", "webarea", "document", "iframe", "iframepresentational", "superscript",
                  "subscript", "code", "pre", "term", "definition", "descriptionlist", "caption", "abbr", "ruby"})
LANDMARKS = frozenset({"main", "navigation", "banner", "contentinfo", "complementary", "search", "region", "article", "dialog",
                       "alertdialog", "alert", "table", "status"})
FIELDS = frozenset({"textbox", "searchbox", "textarea", "spinbutton", "slider"})
STATES = ("disabled", "checked", "expanded", "selected", "required", "focused", "invalid", "pressed")
Send = Callable[[str, Optional[dict]], Any]


def _v(field: Any) -> str:
    """The value inside a CDP {type, value} field, as one line of text."""
    v = field.get("value") if isinstance(field, dict) else field
    return " ".join(str(v).split()) if v not in (None, "") else ""


def outline(nodes: List[dict], find: str = "", interactive_only: bool = False) -> Dict[str, Any]:
    """The accessibility tree as lines: {"lines": [...], "refs": [...], "left_out": n}.
    An element a human can act on reads `[ref] role "name"` with its value and states; a heading `# name` (one # per
    level); a landmark `-- role: name --`; plain text as it stands. Text that only repeats the name of the link or
    button around it is not printed twice."""
    by_id = {n.get("nodeId"): n for n in nodes}
    children = set()
    for n in nodes:
        children.update(n.get("childIds") or [])
    roots = [n for n in nodes if n.get("nodeId") not in children] or nodes[:1]
    lines: List[str] = []
    refs: List[int] = []
    needle = " ".join(find.lower().split())

    def walk(node: dict, depth: int, inside: str) -> None:
        role = _v(node.get("role")).lower()
        name = _v(node.get("name"))[:NAME_CHARS]
        shown = inside
        if not node.get("ignored") and role:
            props = {str(p.get("name")): _v(p.get("value")) for p in node.get("properties") or []}
            ref = node.get("backendDOMNodeId")
            pad = "  " * min(depth, 6)
            line = None
            if role in INTERACTIVE and ref is not None:
                value = _v(node.get("value"))[:NAME_CHARS]
                states = [s if props[s].lower() == "true" else f"{s}={props[s]}" for s in STATES
                          if props.get(s) and props[s].lower() != "false"]
                line = f'{pad}[{ref}] {role} "{name}"' + (f" value={value!r}" if value and value != name else "") + (f" ({', '.join(states)})" if states else "")
                refs.append(int(ref))
                shown = name or inside
                if role in FIELDS:  # a field's children are its own text, already shown as its value
                    if line and (not needle or needle in line.lower()):
                        lines.append(line)
                    return
            elif interactive_only:
                pass
            elif role == "heading":
                level = props.get("level")
                line = f"{pad}{'#' * (int(level) if str(level).isdigit() else 1)} {name}" if name else None
                shown = name or inside
            elif role in ("statictext", "text"):
                line = f"{pad}{name}" if name and name != inside and name not in inside else None
            elif role in ("image", "img"):
                line = f"{pad}(image: {name})" if name else None
            elif role in LANDMARKS:
                line = f"{pad}-- {role}{': ' + name if name else ''} --"
            elif role not in SKIP and name and name != inside:
                line = f"{pad}{role}: {name}"
            if line and (not needle or needle in line.lower()):
                lines.append(line)
            if line:
                depth += 1
        for cid in node.get("childIds") or []:
            child = by_id.get(cid)
            if child is not None:
                walk(child, depth, shown)

    import sys

    limit = sys.getrecursionlimit()
    sys.setrecursionlimit(max(limit, 4000))  # a deep page: the tree is walked to its leaves
    try:
        for r in roots:
            walk(r, 0, "")
    finally:
        sys.setrecursionlimit(limit)
    kept, size = [], 0
    for ln in lines:
        if len(kept) >= MAX_LINES or size + len(ln) + 1 > MAX_CHARS:
            break
        kept.append(ln)
        size += len(ln) + 1
    return {"lines": kept, "refs": refs, "left_out": len(lines) - len(kept)}


class Cdp:
    """One page of SYRAX's browser over the DevTools Protocol: `await send(method, params)` returns the result."""

    def __init__(self, ws):
        self.ws, self._id, self.events = ws, 0, []

    async def send(self, method: str, params: Optional[dict] = None) -> dict:
        self._id += 1
        mine = self._id
        await self.ws.send(json.dumps({"id": mine, "method": method, "params": params or {}}))
        while True:
            msg = json.loads(await asyncio.wait_for(self.ws.recv(), CALL_TIMEOUT_S))
            if msg.get("id") == mine:
                if "error" in msg:
                    raise RuntimeError(f"{method}: {str((msg['error'] or {}).get('message'))[:200]}")
                return msg.get("result") or {}
            if "method" in msg:
                self.events.append(msg["method"])

    async def wait_event(self, name: str, timeout: float) -> bool:
        """True once the event `name` has come (events seen during earlier calls count)."""
        if name in self.events:
            return True
        try:
            end = asyncio.get_running_loop().time() + timeout
            while True:
                left = end - asyncio.get_running_loop().time()
                if left <= 0:
                    return False
                msg = json.loads(await asyncio.wait_for(self.ws.recv(), left))
                if msg.get("method") == name:
                    return True
        except asyncio.TimeoutError:
            return False


def pick_page(targets: List[dict], tab: str = "") -> Optional[dict]:
    """The page to work on: the first real page (Chrome lists the most recently used first), or the first whose
    address or title contains `tab`."""
    pages = [t for t in targets if t.get("type") == "page" and t.get("webSocketDebuggerUrl")
             and not str(t.get("url") or "").startswith(("devtools://", "chrome-extension://"))]
    if tab:
        low = tab.lower()
        pages = [t for t in pages if low in str(t.get("url") or "").lower() or low in str(t.get("title") or "").lower()]
    return pages[0] if pages else None


async def _connect(tab: str = ""):
    import httpx
    import websockets

    from syrax import browser

    async with httpx.AsyncClient(timeout=5) as http:
        targets = (await http.get(f"{browser.CDP_URL}/json/list")).json()
    page = pick_page(targets, tab)
    if page is None:
        raise RuntimeError(f"no open tab matches {tab!r}" if tab else "the browser has no open page; open one with action=open")
    return await websockets.connect(page["webSocketDebuggerUrl"], max_size=None, open_timeout=10), page


async def _where(cdp: Cdp) -> str:
    """The address the page is at now, "" when it cannot be read."""
    try:
        got = await cdp.send("Runtime.evaluate", {"expression": "location.href", "returnByValue": True})
        return str((got.get("result") or {}).get("value") or "")
    except Exception:
        return ""


async def read_outline(cdp: Cdp, find: str = "", interactive_only: bool = False) -> str:
    await cdp.send("Accessibility.enable")
    tree = await cdp.send("Accessibility.getFullAXTree")
    info = await cdp.send("Runtime.evaluate", {"expression": "JSON.stringify([document.title, location.href])", "returnByValue": True})
    try:
        title, url = json.loads((info.get("result") or {}).get("value") or '["", ""]')
    except ValueError:
        title, url = "", ""
    out = outline(tree.get("nodes") or [], find, interactive_only)
    head = f"Page: {' '.join(str(title).split())[:120]} | {str(url)[:300]}"
    if not out["lines"]:
        return head + ("\nNo element matches." if find else "\nThe page shows nothing readable (still loading, or only an image).")
    more = f"\n[{out['left_out']} more lines not shown: narrow it with `find`, or only=interactive]" if out["left_out"] else ""
    return head + "\n" + "\n".join(out["lines"]) + more


async def click(cdp: Cdp, ref: int) -> None:
    await cdp.send("DOM.enable")
    try:
        await cdp.send("DOM.scrollIntoViewIfNeeded", {"backendNodeId": ref})
        quad = (await cdp.send("DOM.getContentQuads", {"backendNodeId": ref})).get("quads") or []
    except RuntimeError as e:
        raise ValueError(f"element {ref} is not on the page any more (read the page again): {e}")
    if not quad or len(quad[0]) < 8:
        raise ValueError(f"element {ref} has no place on the page (hidden); read the page again")
    q = quad[0]
    x, y = sum(q[0::2]) / 4, sum(q[1::2]) / 4
    for kind in ("mousePressed", "mouseReleased"):
        await cdp.send("Input.dispatchMouseEvent", {"type": kind, "x": x, "y": y, "button": "left", "clickCount": 1})


async def type_into(cdp: Cdp, ref: int, text: str, clear: bool = True) -> None:
    await cdp.send("DOM.enable")
    try:
        await cdp.send("DOM.focus", {"backendNodeId": ref})
        if clear:
            obj = (await cdp.send("DOM.resolveNode", {"backendNodeId": ref})).get("object") or {}
            if obj.get("objectId"):
                await cdp.send("Runtime.callFunctionOn", {"objectId": obj["objectId"], "functionDeclaration":
                               "function(){ if (typeof this.select === 'function') this.select(); "
                               "else if (this.isContentEditable) document.getSelection().selectAllChildren(this); }"})
    except RuntimeError as e:
        raise ValueError(f"element {ref} cannot take text (read the page again): {e}")
    await cdp.send("Input.insertText", {"text": text})


class BrowserPageTool(BaseTool):
    name: str = "browser_page"
    description: str = (
        "Read and use a web page in SYRAX's browser as text, without a screenshot. action=read lists what the page "
        "shows: headings, text, and every link, button and field with a number, e.g. [412] button \"Sign in\". "
        "action=click with `ref` clicks that element; action=type with `ref` and `text` fills that field; action=open "
        "with `url` opens an address first. `find` keeps only the lines containing some words; only=interactive lists "
        "just the things that can be clicked or filled. Prefer this to a screenshot for reading a page or finding a "
        "control. Numbers are valid until the page changes: after a click, a typed text or a new page, read again. "
        "Only for web pages; not for the desktop's own windows."
    )
    parameters: dict = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["read", "click", "type", "open"]},
            "ref": {"type": "integer", "description": "click/type: the element's number from action=read"},
            "text": {"type": "string", "description": "type: the text to put in the field (it replaces what is there)"},
            "url": {"type": "string", "description": "open: the address"},
            "find": {"type": "string", "description": "read: keep only lines containing these words"},
            "only": {"type": "string", "enum": ["interactive"], "description": "read: only what can be clicked or filled"},
            "tab": {"type": "string", "description": "work on the open tab whose address or title contains this (default: the tab in front)"},
        },
        "required": ["action"],
    }
    connect: Optional[Callable[..., Any]] = Field(default=None, exclude=True)  # tests: a fake page
    resolver: Optional[Callable[[str, int], List[str]]] = Field(default=None, exclude=True)  # tests: host -> addresses

    async def execute(self, action: str = "read", ref: Optional[int] = None, text: str = "", url: str = "", find: str = "",
                      only: str = "", tab: str = "") -> ToolResult:
        if action not in ("read", "click", "type", "open"):
            return ToolResult(error="action must be read, click, type or open")
        if action in ("click", "type") and not isinstance(ref, int):
            return ToolResult(error=f"{action} needs `ref`, the element's number from action=read")
        if action == "open" and not str(url).strip().lower().startswith(("http://", "https://", "file://")):
            return ToolResult(error="open needs `url`, an http(s) or file address")
        asked = str(url).strip() if action == "open" else ""
        if asked.lower().startswith(("http://", "https://")) and not netsafe.local_host(netsafe.host_of(asked)):
            # a private address by its spelling is the permission gate's to decide (the human named it or was asked);
            # a public-looking name that resolves to a private address is a trick, refused here
            try:
                await asyncio.to_thread(netsafe.check_public, asked, self.resolver)
            except netsafe.Refused as e:
                return ToolResult(error=f"browser_page: not opened: {e}")
        try:
            if self.connect is None:
                from syrax import browser

                problem = await browser.ensure_browser()
                if problem:
                    return ToolResult(error=f"browser_page: {problem}")
            ws, _page = await (self.connect or _connect)(tab)
        except Exception as e:
            return ToolResult(error=f"browser_page: {str(e)[:300]}")
        try:
            cdp = Cdp(ws)
            if action == "open":
                await cdp.send("Page.enable")
                got = await cdp.send("Page.navigate", {"url": url.strip()})
                if got.get("errorText"):
                    return ToolResult(error=f"browser_page: the address did not open ({got['errorText'][:120]})")
                await cdp.wait_event("Page.loadEventFired", LOAD_TIMEOUT_S)
                if asked.lower().startswith(("http://", "https://")) and not netsafe.local_host(netsafe.host_of(asked)):
                    landed = await _where(cdp)
                    if landed.lower().startswith(("http://", "https://")) and netsafe.host_of(landed) != netsafe.host_of(asked):
                        try:  # the page sent the browser on: the place it landed is checked like the one asked for
                            if netsafe.local_host(netsafe.host_of(landed)):
                                raise netsafe.Refused(f"the host {netsafe.host_of(landed)} is on this machine or a private network")
                            await asyncio.to_thread(netsafe.check_public, landed, self.resolver)
                        except netsafe.Refused as e:
                            await cdp.send("Page.navigate", {"url": "about:blank"})
                            return ToolResult(error=f"browser_page: the page sent the browser to another address and it was closed: {e}")
            elif action == "click":
                await click(cdp, ref)
                await asyncio.sleep(0.6)  # what the click starts (a menu, a page) gets a moment before the page is read
            elif action == "type":
                await type_into(cdp, ref, str(text))
            body = await read_outline(cdp, find, only == "interactive")
            did = {"read": "", "open": f"Opened {url.strip()[:200]}.\n", "click": f"Clicked element {ref}. The page now:\n",
                   "type": f"Typed into element {ref}. The page now:\n"}[action]
            return ToolResult(output=did + body)
        except ValueError as e:
            return ToolResult(error=f"browser_page: {str(e)[:300]}")
        except Exception as e:
            return ToolResult(error=f"browser_page: the browser did not answer ({type(e).__name__}: {str(e)[:200]})")
        finally:
            try:
                await ws.close()
            except Exception:
                pass
