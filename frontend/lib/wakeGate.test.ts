import assert from "node:assert/strict";
import { test } from "node:test";
import { browserEarAllowed, sttPath } from "./wakeGate.ts";

test("with the local wake word on, an unaddressed sentence is read through the local gate", () => {
  assert.equal(sttPath({ local: true, pushed: false, armed: false }), "/stt?gate=name");
});

test("a sentence said to SYRAX (push-to-talk, follow-up window, a pending question) goes straight to /stt", () => {
  assert.equal(sttPath({ local: true, pushed: true, armed: false }), "/stt");
  assert.equal(sttPath({ local: true, pushed: false, armed: true }), "/stt");
  assert.equal(sttPath({ local: true, pushed: false, armed: false, speaking: true }), "/stt"); // talking over SYRAX: "stop"
});

test("with the local wake word off nothing changes", () => {
  assert.equal(sttPath({ local: false, pushed: false, armed: false }), "/stt");
  assert.equal(browserEarAllowed(false, true, false), true);
});

test("the browser's recogniser never listens while the local wake word is on", () => {
  assert.equal(browserEarAllowed(true, true, false), false);
  assert.equal(browserEarAllowed(false, false, false), false);
  assert.equal(browserEarAllowed(false, true, true), false);
});
