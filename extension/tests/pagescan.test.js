import { test } from "node:test";
import assert from "node:assert/strict";

import { MAX_SOURCES, accessPattern, pickSources, scanFrame, siteOf, worthScanning } from "../lib/pagescan.js";

const PAGE = "https://videos.example/show/1";
const big = (src) => ({ src, area: 800 * 450 });

function frame(url, { videos = [], manifests = [], frames = [] } = {}) {
  return { url, videos, manifests, frames };
}

test("the stream the page's own player loaded comes first, with the page as Referer", () => {
  const found = pickSources([frame(PAGE, {
    videos: [{ src: null, area: 800 * 450, playing: true }],
    manifests: ["https://videos.example/hls/1/master.m3u8"],
  })]);
  assert.deepEqual(found.sources, [
    { url: "https://videos.example/hls/1/master.m3u8", referer: PAGE, kind: "media" },
  ]);
  assert.deepEqual(found.locked, []);
  assert.equal(found.hint, null);
});

test("a stream from another site is fetched with the origin of the frame that loaded it", () => {
  const found = pickSources([
    frame(PAGE, { frames: [big("https://player.example/e/1")] }),
    frame("https://player.example/e/1#t=2", { manifests: ["https://cdn.example/a/b.m3u8?sig=1"] }),
  ]);
  assert.deepEqual(found.sources[0], { url: "https://cdn.example/a/b.m3u8?sig=1", referer: "https://player.example/", kind: "media" });
  // the player itself goes along too, after the streams, and is not locked: Telecue saw inside it
  assert.deepEqual(found.sources[1], { url: "https://player.example/e/1", referer: "https://videos.example/", kind: "player" });
  assert.deepEqual(found.locked, []);
});

test("the frame playing a video wins over a bigger one that is not", () => {
  const found = pickSources([
    frame("https://a.example/", { videos: [{ src: "https://a.example/trailer.mp4", area: 1e6, playing: false }] }),
    frame("https://b.example/", { videos: [{ src: "https://b.example/episode.mp4", area: 1e4, playing: true }] }),
  ]);
  assert.deepEqual(found.sources.map((s) => s.url), ["https://b.example/episode.mp4", "https://a.example/trailer.mp4"]);
});

test("a player from another site Telecue could not look inside is locked and named", () => {
  const found = pickSources([frame(PAGE, {
    frames: [big("https://cdn3.player-host.example/embed/9"), { src: "https://tiny.example/pixel", area: 100 }],
  })]);
  assert.deepEqual(found.locked, ["*://*.player-host.example/*"]);
  assert.equal(found.site, "player-host.example");
  assert.equal(found.hint, "locked");
  assert.deepEqual(found.sources, [
    { url: "https://cdn3.player-host.example/embed/9", referer: "https://videos.example/", kind: "player" },
  ]);
});

test("players yt-dlp knows are sent as they are, without asking for anything", () => {
  const found = pickSources([frame(PAGE, {
    frames: [big("https://player.vimeo.com/video/1"), big("https://www.youtube-nocookie.com/embed/abc")],
  })]);
  assert.deepEqual(found.locked, []);
  assert.deepEqual(found.sources.map((s) => s.kind), ["player", "player"]);
  assert.equal(found.hint, "start");
});

test("ads are left out", () => {
  const found = pickSources([frame(PAGE, {
    videos: [{ src: "https://ads.example/vast/1.mp4", area: 1e5, playing: true }],
    manifests: ["https://x.doubleclick.net/a.m3u8"],
    frames: [big("https://tpc.googlesyndication.com/frame"), big("https://imasdk.googleapis.com/js/core")],
  })]);
  assert.deepEqual(found, { sources: [], locked: [], site: null, hint: "start" });
});

test("a page with nothing that looks like a video says nothing", () => {
  assert.deepEqual(pickSources([frame(PAGE)]), { sources: [], locked: [], site: null, hint: null });
  assert.deepEqual(pickSources([undefined, null, { url: 5 }]), { sources: [], locked: [], site: null, hint: null });
  assert.deepEqual(pickSources(null), { sources: [], locked: [], site: null, hint: null });
});

test("a video the page shows but did not load yet asks the user to start it", () => {
  assert.equal(pickSources([frame(PAGE, { videos: [{ src: null, area: 1e5, playing: false }] })]).hint, "start");
});

test("links are http only, unique, and few", () => {
  const manifests = Array.from({ length: 10 }, (_, i) => `https://cdn.example/${i}.m3u8`);
  const found = pickSources([frame(PAGE, {
    manifests: ["blob:https://videos.example/1", "data:,x", ...manifests, manifests[0]],
    videos: [{ src: manifests[1], area: 1, playing: false }],
  })]);
  assert.equal(found.sources.length, MAX_SOURCES);
  assert.deepEqual(found.sources.map((s) => s.url), manifests.slice(0, MAX_SOURCES));
});

test("at most two player sites are asked for at once", () => {
  const found = pickSources([frame(PAGE, {
    frames: ["a", "b", "c"].map((n) => big(`https://${n}.example/embed`)),
  })]);
  assert.equal(found.locked.length, 2);
});

test("sites and permission patterns", () => {
  assert.equal(siteOf("https://a.b.player.example/x"), "player.example");
  assert.equal(siteOf("https://video.example.co.uk/x"), "example.co.uk");
  assert.equal(siteOf("http://192.168.1.5:8080/x"), "192.168.1.5");
  assert.equal(accessPattern("https://a.player.example/x"), "*://*.player.example/*");
  assert.equal(accessPattern("http://10.0.0.1/x"), "*://10.0.0.1/*");
  assert.equal(worthScanning(PAGE), true);
  assert.equal(worthScanning("https://www.youtube.com/watch?v=x"), false);
  assert.equal(worthScanning("https://youtu.be/x"), false);
  assert.equal(worthScanning("chrome://extensions"), false);
});

test("scanFrame reads the videos, the manifests and the frames of a page", (t) => {
  const rect = (w, h) => () => ({ width: w, height: h });
  const video = {
    currentSrc: "blob:https://videos.example/x", src: "", paused: false, currentTime: 3,
    getBoundingClientRect: rect(800, 450),
    querySelectorAll: () => [{ src: "https://videos.example/v.mp4" }],
  };
  const iframes = [
    { src: "https://player.example/e/1", getBoundingClientRect: rect(640, 360) },
    { src: "about:blank", getBoundingClientRect: rect(640, 360) },
  ];
  const globals = {
    document: { querySelectorAll: (sel) => (sel === "video" ? [video] : iframes) },
    performance: {
      getEntriesByType: () => [
        { name: "https://cdn.example/master.m3u8?t=1" }, { name: "https://cdn.example/seg1.ts" },
        { name: "https://cdn.example/hls/index-v1-a1.m3u8/seg.ts" }, { name: "https://cdn.example/d.mpd" },
        { name: "https://cdn.example/play/m3u8/abc" },
      ],
    },
    location: { href: PAGE },
  };
  for (const [name, value] of Object.entries(globals)) {
    const before = Object.getOwnPropertyDescriptor(globalThis, name);
    Object.defineProperty(globalThis, name, { value, configurable: true, writable: true });
    t.after(() => (before ? Object.defineProperty(globalThis, name, before) : delete globalThis[name]));
  }
  assert.deepEqual(scanFrame(), {
    url: PAGE,
    videos: [{ src: "https://videos.example/v.mp4", area: 360000, playing: true }],
    manifests: ["https://cdn.example/master.m3u8?t=1", "https://cdn.example/d.mpd", "https://cdn.example/play/m3u8/abc"],
    frames: [{ src: "https://player.example/e/1", area: 230400 }],
  });
});

test("scanFrame uses nothing from outside itself, as chrome.scripting requires", () => {
  // executeScript sends the function's source to the page: no imports or module names in it
  const source = scanFrame.toString();
  for (const name of ["pickSources", "siteOf", "KNOWN_PLAYERS", "ADS", "parse(", "MAX_SOURCES"]) {
    assert.ok(!source.includes(name), name);
  }
});
