import assert from "node:assert/strict";
import { test } from "node:test";

import { DEFAULTS, normalize } from "../lib/settings.js";

test("nothing stored gives the defaults", () => {
  assert.deepEqual(normalize(undefined), { ...DEFAULTS });
  assert.deepEqual(normalize(null), { ...DEFAULTS });
  assert.deepEqual(normalize("junk"), { ...DEFAULTS });
});

test("defaults match the host", () => {
  assert.deepEqual(DEFAULTS, {
    device: null,
    codecs: ["av1", "vp9", "h264"],
    max_height: 2160,
    max_fps: 60,
    hdr: false,
    audio: "opus",
    sponsorblock: true,
    sb_categories: ["sponsor", "selfpromo", "interaction"],
    idle_minutes: 15,
    youtube_login: false,
    auto_update: true,
    playlist: true,
    hotkeys: {
      toggle: "Alt+Shift+P", next: "Alt+Shift+N", prev: "", volume_up: "", volume_down: "", mute: "",
    },
    media_keys: false,
    toolbar: "popup",
  });
});

test("valid values are kept", () => {
  const s = {
    device: "2f4b7c1e-0a3d-4e5f-9b8a-6c1d2e3f4a5b",
    codecs: ["vp9", "h264"],
    max_height: 1080,
    max_fps: 30,
    hdr: true,
    audio: "aac",
    sponsorblock: false,
    sb_categories: [],
    idle_minutes: 0,
    youtube_login: true,
    auto_update: false,
    playlist: false,
    hotkeys: {
      toggle: "Ctrl+Alt+Space", next: "Ctrl+Alt+Right", prev: "Ctrl+Alt+Left",
      volume_up: "Ctrl+Alt+Up", volume_down: "Ctrl+Alt+Down", mute: "F13",
    },
    media_keys: true,
    toolbar: "panel",
  };
  assert.deepEqual(normalize(s), s);
});

test("bad values are replaced", () => {
  const s = normalize({
    device: 42,
    codecs: ["hevc", "vp9", "vp9"],
    max_height: 999,
    max_fps: "60",
    hdr: "yes",
    audio: "mp3",
    sb_categories: ["sponsor", "nope"],
    idle_minutes: -5,
    playlist: "no",
    hotkeys: "Alt+P",
    media_keys: 1,
    toolbar: "window",
  });
  assert.equal(s.playlist, true);
  assert.deepEqual(s.hotkeys, DEFAULTS.hotkeys);
  assert.equal(s.media_keys, false);
  assert.equal(s.toolbar, "popup");
  assert.equal(s.device, null);
  assert.deepEqual(s.codecs, ["vp9"]);
  assert.equal(s.max_height, 2160);
  assert.equal(s.max_fps, 60);
  assert.equal(s.hdr, false);
  assert.equal(s.audio, "opus");
  assert.deepEqual(s.sb_categories, ["sponsor"]);
  assert.equal(s.idle_minutes, 0);
  assert.deepEqual(normalize({ codecs: [] }).codecs, ["av1", "vp9", "h264"]);
  assert.equal(normalize({ idle_minutes: 1.5 }).idle_minutes, 15);
  assert.equal(normalize({ idle_minutes: 1e9 }).idle_minutes, 1440);
  assert.equal(normalize({ device: "" }).device, null);
});
