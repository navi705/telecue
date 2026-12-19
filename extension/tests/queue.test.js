import assert from "node:assert/strict";
import { test } from "node:test";

import { itemTitle, moveIndex, nowItem, upcomingCount } from "../lib/queue.js";

const items = (n) => Array.from({ length: n }, (_, i) => ({ id: i + 1, url: `https://x/${i + 1}` }));

test("upcomingCount", () => {
  assert.equal(upcomingCount({ cur: 0, items: items(4) }), 3);
  assert.equal(upcomingCount({ cur: 3, items: items(4) }), 0);
  assert.equal(upcomingCount({ cur: -1, items: items(2) }), 2);
  assert.equal(upcomingCount({ cur: -1, items: [] }), 0);
  assert.equal(upcomingCount(undefined), 0);
});

test("nowItem prefers the loaded item, then the current one", () => {
  const list = items(3);
  assert.equal(nowItem({ player: { item: 3 }, queue: { cur: 1, items: list } }).id, 3);
  assert.equal(nowItem({ player: { item: null }, queue: { cur: 1, items: list } }).id, 2);
  assert.equal(nowItem({ player: { item: 99 }, queue: { cur: 0, items: list } }).id, 1);
  assert.equal(nowItem({ player: { item: null }, queue: { cur: -1, items: list } }), null);
  assert.equal(nowItem({ player: { external: true, item: null }, queue: { cur: 0, items: list } }), null);
  assert.equal(nowItem(null), null);
});

test("itemTitle falls back to the URL", () => {
  assert.equal(itemTitle({ title: "A", url: "https://x" }), "A");
  assert.equal(itemTitle({ title: null, url: "https://x" }), "https://x");
});

// Simulates the host: pop the item, clamp, insert at the index.
function applyMove(list, from, to) {
  const copy = [...list];
  const [item] = copy.splice(from, 1);
  copy.splice(Math.max(0, Math.min(to, copy.length)), 0, item);
  return copy;
}

test("moveIndex gives the host the final position", () => {
  const list = ["A", "B", "C", "D"];
  const drop = (from, over, after) => applyMove(list, from, moveIndex(from, over, after)).join("");
  assert.equal(drop(0, 2, false), "BACD"); // A before C
  assert.equal(drop(0, 2, true), "BCAD"); // A after C
  assert.equal(drop(0, 3, true), "BCDA"); // A to the end
  assert.equal(drop(3, 1, false), "ADBC"); // D before B
  assert.equal(drop(3, 0, false), "DABC"); // D to the top
  assert.equal(drop(3, 1, true), "ABDC"); // D after B
  assert.equal(moveIndex(1, 1, false), 1); // dropped on itself
  assert.equal(moveIndex(1, 0, true), 1); // right after the one above: no move
  assert.equal(moveIndex(1, 2, false), 1); // right before the one below: no move
});
