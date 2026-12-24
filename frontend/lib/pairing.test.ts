// Audit 2026-12-24: the core wants its token on every connection and no longer serves it to a page (an Origin header
// is not a credential). The launcher opens the UI as /#token=...; the page reads that once, keeps it in this
// browser, removes it from the address bar and sends it on every websocket URL and backend fetch. A browser with no
// token, or a refused one, shows the pairing screen and looks again slowly: never a fast reconnect loop.
// Nothing here reaches a network: the socket, the fetch, the storage and the address bar are all stand-ins.
import assert from "node:assert/strict";
import { mock, test } from "node:test";
import {
  TOKEN_KEY,
  adoptFragment,
  apiFetch,
  cleanToken,
  forgetToken,
  onRefused,
  storeToken,
  storedToken,
  tokenFromFragment,
  tokenFromPaste,
} from "./pairing.ts";
import { SyraxClient, UNAUTHORIZED_CLOSE, UNPAIRED_RETRY_MS, withToken, type LinkState } from "./syraxClient.ts";

class Store {
  items = new Map<string, string>();
  getItem(k: string) {
    return this.items.get(k) ?? null;
  }
  setItem(k: string, v: string) {
    this.items.set(k, v);
  }
  removeItem(k: string) {
    this.items.delete(k);
  }
}

const broken = {
  getItem(): string | null {
    throw new Error("storage is blocked");
  },
  setItem() {
    throw new Error("storage is blocked");
  },
  removeItem() {
    throw new Error("storage is blocked");
  },
};

class Bar {
  urls: string[] = [];
  replaceState(_data: unknown, _unused: string, url?: string | URL | null) {
    this.urls.push(String(url));
  }
}

const TOKEN = "kT3v-9_aBcDeFgHiJkLmNoPqRsTuVwXyZ0123456789";

test("the fragment is read, stored and removed from the address bar", () => {
  const store = new Store();
  const bar = new Bar();
  forgetToken(store);
  assert.equal(adoptFragment({ hash: `#token=${TOKEN}`, pathname: "/", search: "" }, bar, store), true);
  assert.equal(store.items.get(TOKEN_KEY), TOKEN, "kept under the syrax. prefix");
  assert.equal(TOKEN_KEY, "syrax.token");
  assert.deepEqual(bar.urls, ["/"], "the address bar no longer shows the token");
  assert.equal(storedToken(store), TOKEN);
});

test("the rest of the address is kept, and an address without a token is left alone", () => {
  const store = new Store();
  const bar = new Bar();
  forgetToken(store);
  assert.equal(adoptFragment({ hash: `#view=replay&token=${TOKEN}`, pathname: "/replay", search: "?task=7" }, bar, store), true);
  assert.deepEqual(bar.urls, ["/replay?task=7#view=replay"]);
  for (const hash of ["", "#", "#section", "#view=replay"]) {
    assert.equal(adoptFragment({ hash, pathname: "/", search: "" }, bar, store), false, hash);
  }
  assert.equal(bar.urls.length, 1, "nothing was rewritten for an address with no token");
  assert.equal(storedToken(store), TOKEN, "the token already kept stays");
});

test("a token that cannot be one is removed from the address bar and not stored", () => {
  const store = new Store();
  const bar = new Bar();
  forgetToken(store);
  assert.equal(adoptFragment({ hash: "#token=", pathname: "/", search: "" }, bar, store), false);
  assert.equal(adoptFragment({ hash: "#token=two%20words", pathname: "/", search: "" }, bar, store), false);
  assert.deepEqual(bar.urls, ["/", "/"]);
  assert.equal(storedToken(store), null);
  assert.equal(cleanToken("  abc  "), "abc");
  assert.equal(cleanToken("a b"), null);
  assert.equal(cleanToken("x".repeat(513)), null);
  assert.equal(cleanToken(undefined), null);
});

test("an encoded token comes back as it was written", () => {
  assert.equal(tokenFromFragment(`#token=${encodeURIComponent("a/b+c=")}`), "a/b+c=");
  assert.equal(tokenFromFragment("#other=1"), null);
});

test("the human may paste the token or the whole link", () => {
  assert.equal(tokenFromPaste(`  ${TOKEN}\n`), TOKEN);
  assert.equal(tokenFromPaste(`http://localhost:3000/#token=${TOKEN}`), TOKEN);
  assert.equal(tokenFromPaste("python syrax.py --token"), null);
  assert.equal(tokenFromPaste("http://localhost:3000/#nothing"), null);
  assert.equal(tokenFromPaste(""), null);
});

test("without a usable storage the token is kept for the page", () => {
  forgetToken(broken);
  assert.equal(storedToken(broken), null);
  assert.equal(storeToken(TOKEN, broken), true);
  assert.equal(storedToken(broken), TOKEN);
  assert.equal(storedToken(null), TOKEN);
  forgetToken(broken);
  assert.equal(storedToken(null), null);
});

test("the token is on the websocket URL", () => {
  assert.equal(withToken("ws://127.0.0.1:1/ws", TOKEN), `ws://127.0.0.1:1/ws?token=${TOKEN}`);
  assert.equal(withToken("ws://127.0.0.1:1/ws?probe=1", "a/b+c="), "ws://127.0.0.1:1/ws?probe=1&token=a%2Fb%2Bc%3D");
  assert.equal(withToken("ws://127.0.0.1:1/live", null), "ws://127.0.0.1:1/live");
});

test("the token is on a backend fetch, and the caller's own headers stay", async () => {
  const calls: { url: string; headers: Headers; method?: string }[] = [];
  const send = (async (url: string, init?: RequestInit) => {
    calls.push({ url, headers: new Headers(init?.headers), method: init?.method });
    return new Response("{}", { status: 200 });
  }) as typeof fetch;
  const res = await apiFetch("http://core.test/tts", { method: "POST", headers: { "content-type": "application/json" } }, TOKEN, send);
  assert.equal(res.status, 200);
  assert.equal(calls[0].url, "http://core.test/tts");
  assert.equal(calls[0].headers.get("x-syrax-token"), TOKEN);
  assert.equal(calls[0].headers.get("content-type"), "application/json");
  assert.equal(calls[0].method, "POST");
  await apiFetch("http://core.test/stt", {}, null, send);
  assert.equal(calls[1].headers.has("x-syrax-token"), false, "no token: no empty header");
});

test("a 401 from the core is reported as a refused pairing; other answers are not", async () => {
  let refused = 0;
  const stop = onRefused(() => refused++);
  const answer = (status: number) => (async () => new Response("{}", { status })) as typeof fetch;
  assert.equal((await apiFetch("http://core.test/voice", {}, TOKEN, answer(401))).status, 401);
  assert.equal(refused, 1);
  for (const status of [200, 403, 404, 500, 502]) await apiFetch("http://core.test/voice", {}, TOKEN, answer(status));
  assert.equal(refused, 1, "a foreign Origin (403) or a failing core is not a pairing problem");
  const down = (async () => {
    throw new TypeError("fetch failed");
  }) as typeof fetch;
  await assert.rejects(apiFetch("http://core.test/voice", {}, TOKEN, down));
  assert.equal(refused, 1, "a core that is not running is offline, not unpaired");
  stop();
  await apiFetch("http://core.test/voice", {}, TOKEN, answer(401));
  assert.equal(refused, 1, "a listener that stopped is not called");
});

// ——— the websocket client ———

class Socket {
  static OPEN = 1;
  static all: Socket[] = [];
  readyState = 0;
  url: string;
  onopen: (() => void) | null = null;
  onmessage: ((m: { data: string }) => void) | null = null;
  onclose: ((ev?: { code?: number }) => void) | null = null;
  onerror: (() => void) | null = null;
  constructor(url: string) {
    this.url = url;
    Socket.all.push(this);
  }
  send() {}
  close() {
    this.readyState = 3;
  }
  open() {
    this.readyState = Socket.OPEN;
    this.onopen?.();
  }
  /** the core accepts the socket and closes it at once: no token, or a wrong one */
  refuse() {
    this.open();
    this.readyState = 3;
    this.onclose?.({ code: UNAUTHORIZED_CLOSE });
  }
  /** nothing listens: the browser reports an abnormal close */
  fail() {
    this.readyState = 3;
    this.onclose?.({ code: 1006 });
  }
}

function setup(token: () => string | null) {
  Socket.all = [];
  (globalThis as { WebSocket: unknown }).WebSocket = Socket;
  mock.timers.enable({ apis: ["setTimeout", "setInterval"] });
  const links: [LinkState, string | undefined][] = [];
  const client = new SyraxClient("ws://syrax.test/ws", { onEvent: () => {}, onLink: (s, why) => links.push([s, why]) }, { token });
  return { client, links };
}

test("the client sends the token on its websocket URL", () => {
  const { client, links } = setup(() => TOKEN);
  client.connect();
  assert.equal(Socket.all.length, 1);
  assert.equal(Socket.all[0].url, `ws://syrax.test/ws?token=${TOKEN}`);
  Socket.all[0].open();
  assert.deepEqual(links.at(-1), ["online", undefined]);
  client.close();
  mock.timers.reset();
});

test("with no token no socket is opened and the link is unpaired, not offline", () => {
  const { client, links } = setup(() => null);
  client.connect();
  assert.equal(Socket.all.length, 0);
  assert.deepEqual(links, [["unpaired", "missing"]]);
  client.close();
  mock.timers.reset();
});

test("a refused token leads to the pairing state and not to a fast reconnect loop", () => {
  const { client, links } = setup(() => "stale-token");
  client.connect();
  Socket.all[0].refuse();
  assert.deepEqual(links.at(-1), ["unpaired", "refused"]);
  assert.ok(!links.some(([s]) => s === "offline"), "a refused token is never shown as a core that is down");
  // the usual backoff would try again after 0.8 s, and again, for good: the socket did open, so it never grows
  mock.timers.tick(UNPAIRED_RETRY_MS - 1);
  assert.equal(Socket.all.length, 1, "no attempt before the slow retry is due");
  mock.timers.tick(1);
  assert.equal(Socket.all.length, 2);
  Socket.all[1].refuse();
  mock.timers.tick(UNPAIRED_RETRY_MS - 1);
  assert.equal(Socket.all.length, 2, "refused again: the wait does not get shorter");
  // an hour of refusals is an hour of slow retries, nothing more
  for (let i = 0; i < 240; i++) {
    mock.timers.tick(UNPAIRED_RETRY_MS);
    Socket.all.at(-1)?.refuse();
  }
  assert.ok(Socket.all.length <= 243, `sockets opened in an hour: ${Socket.all.length}`);
  assert.ok(UNPAIRED_RETRY_MS >= 10000);
  client.close();
  mock.timers.reset();
});

test("pairing connects at once: the new token is read at the next attempt", () => {
  let token: string | null = null;
  const { client, links } = setup(() => token);
  client.connect();
  assert.deepEqual(links.at(-1), ["unpaired", "missing"]);
  token = TOKEN; // the human pasted it; the UI closes and connects again
  client.close();
  client.connect();
  assert.equal(Socket.all.length, 1);
  assert.equal(Socket.all[0].url, `ws://syrax.test/ws?token=${TOKEN}`);
  Socket.all[0].open();
  assert.deepEqual(links.at(-1), ["online", undefined]);
  mock.timers.tick(UNPAIRED_RETRY_MS * 2);
  assert.equal(Socket.all.length, 1, "the slow retry of the unpaired state was dropped");
  client.close();
  mock.timers.reset();
});

test("a token stored by another tab is picked up by the slow retry", () => {
  let token: string | null = null;
  const { client, links } = setup(() => token);
  client.connect();
  token = TOKEN; // python syrax.py --open opened a new tab, which stored it
  mock.timers.tick(UNPAIRED_RETRY_MS);
  assert.equal(Socket.all.length, 1);
  Socket.all[0].open();
  assert.deepEqual(links.at(-1), ["online", undefined]);
  client.close();
  mock.timers.reset();
});

test("a core that is not running is offline and keeps its usual backoff, token or not", () => {
  const { client, links } = setup(() => TOKEN);
  client.connect();
  Socket.all[0].fail();
  assert.deepEqual(links.at(-1), ["offline", undefined]);
  mock.timers.tick(800);
  assert.equal(Socket.all.length, 2, "the first retry comes after 0.8 s, as before");
  client.close();
  mock.timers.reset();
});
