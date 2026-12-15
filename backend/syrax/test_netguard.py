"""The public-address guard for research and the browser (2026-12-16): netsafe.local_host / private_urls, research's
fetch_public, browser_page's checks, and the permission gate's rule for addresses inside the machine or the network."""

import asyncio
import json

import httpx
import pytest

from syrax import axtree, netsafe, permissions, research
from syrax.test_axtree import FakePage

PUBLIC = {"news.example.org": ["93.184.216.34"], "trick.example.org": ["127.0.0.1"], "lan.example.org": ["192.168.1.1"],
          "cdn.example.org": ["93.184.216.35"]}


def resolver(host, port):
    if host not in PUBLIC:
        raise OSError("unknown host")
    return PUBLIC[host]


def test_a_host_is_judged_local_by_its_spelling():
    for h in ("localhost", "LOCALHOST.", "127.0.0.1", "127.1", "2130706433", "0x7f000001", "0177.0.0.1", "10.0.0.5", "192.168.1.1",
              "169.254.169.254", "[::1]", "::ffff:127.0.0.1", "fd00::1", "0.0.0.0", "router", "printer.local", "db.internal",
              "app.localhost", "nas.lan", "myshop.test", "100.64.0.1"):
        assert netsafe.local_host(h), h
    for h in ("example.org", "8.8.8.8", "93.184.216.34", "2606:4700:4700::1111", "sub.domain.co.uk", "localhost.evil.org", ""):
        assert not netsafe.local_host(h), h


def test_private_addresses_are_found_in_a_calls_strings():
    code = "page.goto('http://192.168.1.1/admin'); fetch(\"http://localhost:5432/x\"); open https://example.org/a ws://127.0.0.1:9222/devtools"
    assert netsafe.private_urls(code) == ["http://192.168.1.1/admin", "http://localhost:5432/x", "ws://127.0.0.1:9222/devtools"]
    assert netsafe.private_urls("see https://example.org/localhost and http://localhost.evil.org/") == []


def _client(routes):
    def handler(request):
        status, headers, body = routes[str(request.url)]
        return httpx.Response(status, headers=headers, text=body)

    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)


def test_research_reads_public_pages_only(monkeypatch):
    routes = {
        "https://news.example.org/a": (200, {}, "<html><nav>menu</nav><p>Kettles boil water.</p><script>x()</script></html>"),
        "https://news.example.org/moved": (302, {"location": "http://127.0.0.1:8765/self"}, ""),
        "https://news.example.org/lan": (302, {"location": "https://lan.example.org/"}, ""),
    }
    real = netsafe.fetch_text
    asked = []

    def fetch(url, max_bytes=2_000_000, resolver_=None, client=None, headers=None):
        asked.append(headers)
        return real(url, max_bytes, resolver, _client(routes))

    monkeypatch.setattr(netsafe, "fetch_text", fetch)
    assert asyncio.run(research.fetch_public("https://news.example.org/a")) == "Kettles boil water."
    assert asked[0] == research.UA
    for url in ("http://127.0.0.1:8765/self", "http://192.168.1.1/", "https://trick.example.org/", "https://news.example.org/moved",
                "https://news.example.org/lan", "file:///etc/passwd", "http://169.254.169.254/latest/meta-data/"):
        assert asyncio.run(research.fetch_public(url)) is None, url


def test_the_researcher_fetches_through_the_guard():
    assert research.Researcher.__init__.__defaults__ is not None
    r = research.Researcher.__new__(research.Researcher)
    research.Researcher.__init__(r, journal=None)
    assert r.fetch is research.fetch_public


class Page(FakePage):
    def __init__(self, landed=""):
        super().__init__()
        self.landed = landed

    async def send(self, raw):
        m = json.loads(raw)
        if m["method"] == "Runtime.evaluate" and m["params"].get("expression") == "location.href":
            self.sent.append((m["method"], m["params"]))
            self.queue.insert(0, json.dumps({"id": m["id"], "result": {"result": {"value": self.landed}}}))
            return
        await super().send(raw)


def page_tool(page):
    async def connect(tab=""):
        return page, {"url": "about:blank"}

    return axtree.BrowserPageTool(connect=connect, resolver=resolver)


def test_browser_page_refuses_a_name_that_resolves_inside():
    for url in ("https://trick.example.org/", "http://lan.example.org/x", "https://nowhere.example.org/"):
        page = Page()
        out = asyncio.run(page_tool(page).execute("open", url=url))
        assert out.error and "not opened" in out.error and page.sent == [], url


def test_browser_page_leaves_a_page_that_sends_it_inside():
    for landed in ("http://127.0.0.1:8765/", "http://192.168.1.1/admin", "https://trick.example.org/"):
        page = Page(landed=landed)
        out = asyncio.run(page_tool(page).execute("open", url="https://news.example.org/"))
        assert out.error and "closed" in out.error, landed
        assert page.sent[-1] == ("Page.navigate", {"url": "about:blank"})


def test_browser_page_opens_public_pages_and_follows_public_redirects():
    for landed in ("https://news.example.org/home", "https://cdn.example.org/a"):
        page = Page(landed=landed)
        out = asyncio.run(page_tool(page).execute("open", url="https://news.example.org/"))
        assert out.output and not out.error, landed


def test_only_the_human_sends_the_browser_inside():
    for name, args in (("browser_page", {"action": "open", "url": "http://192.168.1.1/admin"}),
                       ("browser_navigate", {"url": "http://localhost:5432/"}),
                       ("browser_run_code", {"code": "await page.goto('http://10.0.0.7/status')"}),
                       ("desktop", {"action": "open", "target": "http://router.lan/"})):
        d = permissions.classify(name, args)
        assert d.inside, name
        host = netsafe.host_of(d.inside[0])
        for kind in ("autonomous", "eval"):
            v = permissions.decide(d, kind, f"open {d.inside[0]}")
            assert v.action == "refuse" and "public addresses only" in v.reason, name
        asked = permissions.decide(d, "conversation", "summarise that article for me")
        assert asked.action == "ask" and host in asked.reason, name
        named = permissions.decide(d, "conversation", f"open {host} and tell me what it shows")
        assert "did not name" not in named.reason, name


def test_public_addresses_and_other_tools_are_untouched():
    assert permissions.classify("browser_page", {"action": "open", "url": "https://example.org/"}).inside == []
    assert permissions.classify("desktop", {"action": "open", "target": "https://example.org/"}).inside == []
    assert permissions.classify("desktop", {"action": "type", "value": "http://localhost:3000"}).inside == []
    assert permissions.classify("python_execute", {"code": "print('http://localhost:3000')"}).inside == []


def test_the_question_names_the_address_and_why():
    q = permissions.question(permissions.classify("browser_page", {"action": "open", "url": "http://127.0.0.1:5173/"}))
    assert "http://127.0.0.1:5173/" in q and "on this computer or your private network" in q and q.count("did not name") == 1
