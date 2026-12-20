import assert from "node:assert/strict";
import { test } from "node:test";

import { BOOT_MS, NAME_AT, REST, loudness, reach, wave } from "./bootWave.ts";

test("the line is silent before it speaks and when the name appears", () => {
  assert.equal(loudness(0), 0);
  assert.equal(loudness(0.6), 0);
  assert.equal(loudness(NAME_AT), 0);
  assert.equal(loudness(BOOT_MS / 1000), 0);
});

test("it speaks two syllables, the second the louder one", () => {
  let first = 0;
  let second = 0;
  for (let s = 0.65; s < 1.2; s += 0.01) first = Math.max(first, loudness(s));
  for (let s = 1.22; s < 2.07; s += 0.01) second = Math.max(second, loudness(s));
  assert.ok(first > 0.5 && first < second);
  assert.ok(second <= 1);
});

test("the line opens from nothing, fills the width, and rests under the name", () => {
  assert.equal(reach(0), 0);
  assert.equal(reach(1), 1);
  assert.ok(Math.abs(reach(3) - REST) < 1e-9);
  let last = 0;
  for (let s = 0; s <= 2; s += 0.05) {
    assert.ok(reach(s) >= last);
    last = reach(s);
  }
});

test("the ends of the line never move and the height stays in bounds", () => {
  for (let s = 0; s < 4; s += 0.07) {
    assert.equal(wave(-1, s), 0);
    assert.equal(wave(1, s), 0);
    for (let x = -1; x <= 1; x += 0.1) assert.ok(Math.abs(wave(x, s, 2)) <= 1);
  }
});
