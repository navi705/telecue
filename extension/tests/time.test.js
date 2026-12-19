import assert from "node:assert/strict";
import { test } from "node:test";

import { currentPosition, formatTime } from "../lib/time.js";

test("formatTime", () => {
  assert.equal(formatTime(0), "0:00");
  assert.equal(formatTime(5.9), "0:05");
  assert.equal(formatTime(65), "1:05");
  assert.equal(formatTime(599), "9:59");
  assert.equal(formatTime(3600), "1:00:00");
  assert.equal(formatTime(3725), "1:02:05");
  assert.equal(formatTime(36000 + 61), "10:01:01");
  assert.equal(formatTime(-3), "0:00");
  assert.equal(formatTime(null), "");
  assert.equal(formatTime(undefined), "");
  assert.equal(formatTime(NaN), "");
  assert.equal(formatTime(Infinity), "");
});

test("position moves on while playing", () => {
  const player = { state: "PLAYING", pos: 10, at: 1_000_000, rate: 1, dur: 100 };
  assert.equal(currentPosition(player, 1_000_000), 10);
  assert.equal(currentPosition(player, 1_002_500), 12.5);
});

test("rate scales the movement", () => {
  const player = { state: "PLAYING", pos: 10, at: 0, rate: 2, dur: null };
  assert.equal(currentPosition(player, 3000), 16);
});

test("position stays put when not playing", () => {
  for (const state of ["PAUSED", "BUFFERING", "LOADING", "IDLE"]) {
    assert.equal(currentPosition({ state, pos: 42, at: 0, rate: 1, dur: 100 }, 60_000), 42);
  }
});

test("position is clamped to the duration and never negative", () => {
  assert.equal(currentPosition({ state: "PLAYING", pos: 95, at: 0, rate: 1, dur: 100 }, 60_000), 100);
  assert.equal(currentPosition({ state: "PLAYING", pos: 5, at: 10_000, rate: 1, dur: 100 }, 0), 5);
  assert.equal(currentPosition({ state: "PAUSED", pos: -1, at: 0 }, 0), 0);
});

test("missing fields are handled", () => {
  assert.equal(currentPosition(null), 0);
  assert.equal(currentPosition({ state: "PLAYING", pos: 3, at: 0 }, 1000), 4);
  assert.equal(currentPosition({ state: "PLAYING", pos: null, at: null }, 1000), 0);
});
