"""browser_page (2026-12-15): a page as text with numbered elements. The browser is faked; no Chrome runs here."""

import asyncio
import json

from syrax import axtree, permissions


def node(i, role, name="", children=(), ref=None, value=None, props=None, ignored=False):
    n = {"nodeId": str(i), "ignored": ignored, "role": {"value": role}, "name": {"value": name},
         "childIds": [str(c) for c in children], "properties": [{"name": k, "value": {"value": v}} for k, v in (props or {}).items()]}
    if ref is not None:
        n["backendDOMNodeId"] = ref
    if value is not None:
        n["value"] = {"value": value}
    return n


PAGE = [
    node(1, "RootWebArea", "Shop", [2, 5]),
    node(2, "navigation", "", [3]),
    node(3, "link", "Cart (2)", [4], ref=18),
    node(4, "StaticText", "Cart (2)"),                      # repeats its link: not printed twice
    node(5, "main", "", [6, 7, 8, 10, 12, 13, 14, 15]),
    node(6, "heading", "Kettles", props={"level": 1}),
    node(7, "StaticText", "Two kettles are in stock today."),
    node(8, "button", "Add to cart", [9], ref=4),
    node(9, "StaticText", "Add to cart"),
    node(10, "textbox", "Search products", [11], ref=5, value="old", props={"required": False, "focused": True}),
    node(11, "StaticText", "old"),                          # the field's own text: shown as its value only
    node(12, "checkbox", "In stock only", ref=37, props={"checked": "true", "disabled": False}),
    node(13, "image", "A blue kettle"),
    node(14, "button", "Hidden", ref=99, ignored=True),     # Chrome marks what is not shown as ignored
    node(15, "generic", "", [16]),
    node(16, "heading", "Reviews", props={"level": 2}),
]


def test_the_outline_is_short_readable_and_numbers_what_can_be_used():
    out = axtree.outline(PAGE)
    assert out["lines"] == [
        "-- navigation --", '  [18] link "Cart (2)"', "-- main --", "  # Kettles", "  Two kettles are in stock today.",
        '  [4] button "Add to cart"', "  [5] textbox \"Search products\" value='old' (focused)", '  [37] checkbox "In stock only" (checked)',
        "  (image: A blue kettle)", "  ## Reviews"]
    assert out["refs"] == [18, 4, 5, 37] and out["left_out"] == 0


def test_find_and_interactive_only_narrow_it_and_a_long_page_is_cut_with_a_count():
    assert axtree.outline(PAGE, find="CART")["lines"] == ['  [18] link "Cart (2)"', '  [4] button "Add to cart"']
    only = axtree.outline(PAGE, interactive_only=True)["lines"]
    assert len(only) == 4 and all(ln.lstrip().startswith("[") for ln in only)
    big = [node(0, "RootWebArea", "Long", range(1, 2001))] + [node(i, "link", f"Item {i}", ref=i) for i in range(1, 2001)]
    out = axtree.outline(big)
    assert len(out["lines"]) == axtree.MAX_LINES and out["left_out"] == 2000 - axtree.MAX_LINES and len(out["refs"]) == 2000


def test_the_front_page_is_picked_and_a_tab_can_be_named():
    targets = [{"type": "page", "url": "devtools://x", "webSocketDebuggerUrl": "ws://d"}, {"type": "service_worker", "url": "https://sw", "webSocketDebuggerUrl": "ws://s"},
               {"type": "page", "url": "https://mail.example/inbox", "title": "Inbox", "webSocketDebuggerUrl": "ws://a"},
               {"type": "page", "url": "https://shop.example/", "title": "Shop", "webSocketDebuggerUrl": "ws://b"}]
    assert axtree.pick_page(targets)["webSocketDebuggerUrl"] == "ws://a"
    assert axtree.pick_page(targets, "shop")["webSocketDebuggerUrl"] == "ws://b" and axtree.pick_page(targets, "bank") is None


class FakePage:
    """A websocket that answers the DevTools calls the tool makes."""

    def __init__(self, gone=()):
        self.sent, self.queue, self.gone, self.closed = [], [], set(gone), False

    async def send(self, raw):
        m = json.loads(raw)
        self.sent.append((m["method"], m["params"]))
        p, result, error = m["params"], {}, None
        if m["method"] == "Accessibility.getFullAXTree":
            result = {"nodes": PAGE}
        elif m["method"] == "Runtime.evaluate":
            result = {"result": {"value": json.dumps(["Shop", "https://shop.example/"])}}
        elif m["method"] in ("DOM.scrollIntoViewIfNeeded", "DOM.focus") and p.get("backendNodeId") in self.gone:
            error = {"message": "No node found for given backend id"}
        elif m["method"] == "DOM.getContentQuads":
            result = {"quads": [[10, 20, 110, 20, 110, 60, 10, 60]]}
        elif m["method"] == "DOM.resolveNode":
            result = {"object": {"objectId": "obj-1"}}
        elif m["method"] == "Page.navigate":
            self.queue.append(json.dumps({"method": "Page.loadEventFired", "params": {}}))
        self.queue.insert(0, json.dumps({"id": m["id"], **({"error": error} if error else {"result": result})}))

    async def recv(self):
        while not self.queue:
            await asyncio.sleep(0.01)
        return self.queue.pop(0)

    async def close(self):
        self.closed = True


def tool(page):
    async def connect(tab=""):
        return page, {"url": "https://shop.example/"}

    return axtree.BrowserPageTool(connect=connect)


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 20))


def test_read_click_type_and_open_drive_the_page(monkeypatch):
    monkeypatch.setattr(axtree.asyncio, "sleep", asyncio.sleep)
    page = FakePage()
    out = run(tool(page).execute("read")).output
    assert out.startswith("Page: Shop | https://shop.example/") and '[4] button "Add to cart"' in out and page.closed
    page = FakePage()
    out = run(tool(page).execute("click", ref=4)).output
    presses = [p for m, p in page.sent if m == "Input.dispatchMouseEvent"]
    assert [p["type"] for p in presses] == ["mousePressed", "mouseReleased"] and (presses[0]["x"], presses[0]["y"]) == (60, 40)
    assert out.startswith("Clicked element 4. The page now:")
    page = FakePage()
    out = run(tool(page).execute("type", ref=5, text="red kettle")).output
    assert ("Input.insertText", {"text": "red kettle"}) in page.sent and ("DOM.focus", {"backendNodeId": 5}) in page.sent
    page = FakePage()
    out = run(tool(page).execute("open", url="https://shop.example/")).output
    assert ("Page.navigate", {"url": "https://shop.example/"}) in page.sent and out.startswith("Opened https://shop.example/.")


def test_a_stale_number_wrong_arguments_and_a_dead_browser_are_errors_not_crashes():
    assert "not on the page any more" in run(tool(FakePage(gone=[77])).execute("click", ref=77)).error
    assert "cannot take text" in run(tool(FakePage(gone=[77])).execute("type", ref=77, text="x")).error
    t = tool(FakePage())
    assert run(t.execute("click")).error and run(t.execute("type", text="x")).error and run(t.execute("dance")).error
    assert run(t.execute("open", url="javascript:alert(1)")).error and run(t.execute("open", url="")).error

    async def no_browser(tab=""):
        raise RuntimeError("the browser has no open page; open one with action=open")

    assert "no open page" in run(axtree.BrowserPageTool(connect=no_browser).execute("read")).error


def test_it_is_judged_like_every_browser_tool():
    d = permissions.classify("browser_page", {"action": "read"})
    assert d.level == permissions.EXTERNAL_READ and not d.harm
    secret = permissions.classify("browser_page", {"action": "open", "url": "file:///home/someone/.local/share/syrax-secrets/brains.json"})
    assert secret.targets  # a local file a page names is a target the permission layer judges
