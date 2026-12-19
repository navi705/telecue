import assert from "node:assert/strict";
import { test } from "node:test";

import {
  DEFAULT_HOTKEYS, assignHotkey, keyName, normalizeHotkeys, playerKey, recordKey, validAccelerator,
} from "../lib/keys.js";

const press = (code, mods = {}) => ({ code, ctrlKey: false, altKey: false, shiftKey: false, metaKey: false, ...mods });

test("key names come from the physical key", () => {
  assert.equal(keyName("KeyA"), "A");
  assert.equal(keyName("Digit7"), "7");
  assert.equal(keyName("F1"), "F1");
  assert.equal(keyName("F24"), "F24");
  assert.equal(keyName("ArrowLeft"), "Left");
  assert.equal(keyName("Space"), "Space");
  assert.equal(keyName("Period"), "Period");
  for (const code of ["F25", "F0", "Numpad1", "Backquote", "ShiftLeft", "", undefined, 5]) {
    assert.equal(keyName(code), null, String(code));
  }
});

test("valid accelerators", () => {
  for (const accel of ["Alt+Shift+P", "Ctrl+Alt+Right", "Ctrl+F5", "Win+K", "Ctrl+Alt+Shift+Win+F24",
    "F13", "Shift+F20", "Alt+Comma", "Ctrl+0"]) {
    assert.ok(validAccelerator(accel), accel);
  }
});

test("invalid accelerators", () => {
  for (const accel of ["", "P", "Shift+P", "F5", "Shift+F5", "Alt+Ctrl+P", "Alt+Alt+P", "Ctrl+",
    "Ctrl+Alt", "Ctrl+Numpad1", "ctrl+p", "Ctrl+p", "Meta+P", "Ctrl+Alt+F25", null, 42, ["Ctrl+P"]]) {
    assert.ok(!validAccelerator(accel), String(accel));
  }
});

test("recording a shortcut", () => {
  assert.deepEqual(recordKey(press("ControlLeft", { ctrlKey: true })), { wait: true });
  assert.deepEqual(recordKey(press("AltRight", { altKey: true })), { wait: true });
  assert.deepEqual(recordKey(press("KeyK", { ctrlKey: true, altKey: true })), { accel: "Ctrl+Alt+K" });
  assert.deepEqual(recordKey(press("ArrowRight", { metaKey: true, shiftKey: true })), { accel: "Shift+Win+Right" });
  assert.deepEqual(recordKey(press("F14")), { accel: "F14" });
  assert.deepEqual(recordKey(press("KeyK", { shiftKey: true })), { invalid: "Shift+K" });
  assert.deepEqual(recordKey(press("KeyK")), { invalid: "K" });
  assert.deepEqual(recordKey(press("Numpad5", { ctrlKey: true })), { invalid: null });
});

test("stored shortcuts are cleaned", () => {
  assert.deepEqual(normalizeHotkeys(undefined), DEFAULT_HOTKEYS);
  assert.deepEqual(normalizeHotkeys(["Alt+Shift+P"]), DEFAULT_HOTKEYS);
  assert.deepEqual(
    normalizeHotkeys({ toggle: "", next: "Shift+N", prev: "Ctrl+Alt+P", mute: "Ctrl+Alt+P", junk: "Ctrl+Alt+J" }),
    { toggle: "", next: "Alt+Shift+N", prev: "Ctrl+Alt+P", volume_up: "", volume_down: "", mute: "" },
  );
});

test("a shortcut moves to the action that takes it", () => {
  const out = assignHotkey(DEFAULT_HOTKEYS, "prev", "Alt+Shift+N");
  assert.equal(out.prev, "Alt+Shift+N");
  assert.equal(out.next, "");
  assert.equal(out.toggle, "Alt+Shift+P");
  assert.equal(assignHotkey(DEFAULT_HOTKEYS, "toggle", "").toggle, "");
  assert.equal(DEFAULT_HOTKEYS.next, "Alt+Shift+N", "the input is not changed");
});

test("player keys", () => {
  assert.deepEqual(playerKey(press("Space")), { cmd: "toggle" });
  assert.deepEqual(playerKey(press("KeyK")), { cmd: "toggle" });
  assert.deepEqual(playerKey(press("ArrowRight")), { seek: 10 });
  assert.deepEqual(playerKey(press("ArrowLeft", { shiftKey: true })), { seek: -10 });
  assert.deepEqual(playerKey(press("ArrowUp")), { volume: 0.05 });
  assert.deepEqual(playerKey(press("ArrowDown")), { volume: -0.05 });
  assert.deepEqual(playerKey(press("KeyN")), { cmd: "next" });
  assert.deepEqual(playerKey(press("KeyP")), { cmd: "prev" });
  assert.deepEqual(playerKey(press("KeyM")), { cmd: "mute" });
  assert.equal(playerKey(press("KeyN", { ctrlKey: true })), null);
  assert.equal(playerKey(press("ArrowUp", { altKey: true })), null, "Alt+arrows move queue items");
  assert.equal(playerKey(press("KeyQ")), null);
});
