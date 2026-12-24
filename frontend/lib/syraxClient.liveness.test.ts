// Audit 2026-12-24: the client pinged every 25 s and never looked at the answer, so a half-open socket (the backend
// frozen, the machine back from sleep) stayed "online" for good. A link that stays silent after a ping is closed by
// the client, reported offline, and the usual backoff reconnects.
import assert from "node:assert/strict";
import { mock, test } from "node:test";
import { LIVENESS_TIMEOUT_MS, PING_EVERY_MS, SyraxClient, type LinkState } from "./syraxClient.ts";

// a half-open socket: it takes what is sent, answers nothing, and its close event never comes
class SilentSocket {
  static OPEN = 1;
  static all: SilentSocket[] = [];
  readyState = 0;
  sent: string[] = [];
  closed = 0;
  onopen: (() => void) | null = null;
  onmessage: ((m: { data: string }) => void) | null = null;
  onclose: (() => void) | null = null;
  onerror: (() => void) | null = null;
  constructor() {
    SilentSocket.all.push(this);
  }
  send(data: string) {
    this.sent.push(data);
  }
  close() {
    this.closed++;
    this.readyState = 3;
  }
  open() {
    this.readyState = SilentSocket.OPEN;
    this.onopen?.();
  }
}

function setup() {
  SilentSocket.all = [];
  (globalThis as { WebSocket: unknown }).WebSocket = SilentSocket;
  mock.timers.enable({ apis: ["setTimeout", "setInterval"] });
  const links: LinkState[] = [];
  const client = new SyraxClient("ws://syrax/ws", { onEvent: () => {}, onLink: (s) => links.push(s) });
  return { client, links };
}

test("a socket that stays silent after a ping is closed, reported offline and reconnected", () => {
  const { client, links } = setup();
  client.connect();
  const ws = SilentSocket.all[0];
  ws.open();
  mock.timers.tick(PING_EVERY_MS); // the first ping goes out and the clock starts
  assert.deepEqual(ws.sent, ['{"type":"ping"}']);
  mock.timers.tick(LIVENESS_TIMEOUT_MS - 1);
  assert.equal(links.at(-1), "online", "not before the limit");
  assert.equal(ws.closed, 0);
  mock.timers.tick(1);
  assert.equal(ws.closed, 1, "the client closes the dead socket itself");
  assert.equal(links.at(-1), "offline");
  assert.equal(client.send({ type: "ping" }), false, "nothing is sent into the dead socket");
  const pings = ws.sent.length;
  mock.timers.tick(800); // the first backoff step
  assert.equal(SilentSocket.all.length, 2, "the usual reconnect runs");
  assert.equal(links.at(-1), "connecting");
  SilentSocket.all[1].open();
  assert.equal(links.at(-1), "online");
  mock.timers.tick(PING_EVERY_MS);
  assert.equal(ws.sent.length, pings, "the old socket gets no more pings");
  assert.equal(SilentSocket.all[1].sent.length, 1);
  client.close();
  mock.timers.reset();
});

test("any frame after a ping keeps the link, a pong or an event alike", () => {
  const { client, links } = setup();
  client.connect();
  const ws = SilentSocket.all[0];
  ws.open();
  for (let i = 0; i < 8; i++) {
    mock.timers.tick(PING_EVERY_MS);
    ws.onmessage?.({ data: JSON.stringify(i % 2 ? { type: "pong" } : { type: "state", state: "idle" }) });
  }
  ws.onmessage?.({ data: "{not json" }); // a malformed frame is still a sign of life
  mock.timers.tick(LIVENESS_TIMEOUT_MS - 1);
  assert.equal(ws.closed, 0);
  assert.deepEqual(links, ["connecting", "online"]);
  assert.equal(SilentSocket.all.length, 1);
  client.close();
  mock.timers.reset();
});

test("close() ends the liveness clock: a closed client never reconnects", () => {
  const { client, links } = setup();
  client.connect();
  SilentSocket.all[0].open();
  mock.timers.tick(PING_EVERY_MS);
  client.close();
  mock.timers.tick(LIVENESS_TIMEOUT_MS * 3);
  assert.equal(SilentSocket.all.length, 1);
  assert.deepEqual(links, ["connecting", "online", "offline"]);
  mock.timers.reset();
});
