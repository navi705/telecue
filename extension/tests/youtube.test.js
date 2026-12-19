import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { test } from "node:test";

import {
  MAX_ENTRIES, fetchYoutubeList, listIndex, pageListArgs, pageShowsList, parseDuration, readYoutubePanel,
  youtubeList,
} from "../lib/youtube.js";

const URL_AT = "https://www.youtube.com/watch?v=bbbbbbbbbbb&list=RDmix&index=2";
const id = (n) => `v${String(n).padStart(10, "0")}`;

test("youtubeList finds videos opened from a list", () => {
  assert.deepEqual(youtubeList(URL_AT), { v: "bbbbbbbbbbb", list: "RDmix" });
  assert.deepEqual(youtubeList("https://youtu.be/bbbbbbbbbbb?list=PLx"), { v: "bbbbbbbbbbb", list: "PLx" });
  assert.deepEqual(youtubeList("https://music.youtube.com/watch?v=bbbbbbbbbbb&list=RDAMx"),
    { v: "bbbbbbbbbbb", list: "RDAMx" });
  for (const url of [
    "https://www.youtube.com/watch?v=bbbbbbbbbbb",               // no list
    "https://www.youtube.com/playlist?list=PLx",                  // no video
    "https://www.youtube.com/watch?v=bbbbbbbbbbb&list=WL",        // needs a login
    "https://www.youtube.com/watch?v=short&list=RDmix",
    "https://www.youtube.com/watch?v=bbbbbbbbbbb&list=bad%20id",
    "https://evil.example/watch?v=bbbbbbbbbbb&list=RDmix",
    "javascript:alert(1)", "not a url", null,
  ]) {
    assert.equal(youtubeList(url), null, url);
  }
});

test("parseDuration reads overlay times", () => {
  assert.equal(parseDuration("2:07"), 127);
  assert.equal(parseDuration(" 1:02:03 "), 3723);
  assert.equal(parseDuration("LIVE"), null);
  assert.equal(parseDuration("2:7"), null);
  assert.equal(parseDuration(42), null);
});

function panel(ids, extra = {}) {
  return { list: "RDmix", title: "My Mix",
           items: ids.map((v, k) => ({ v, title: `t${k}`, dur: "3:00", index: k + 1, list: "RDmix" })), ...extra };
}

test("pageListArgs sends the videos after the added one", () => {
  const ids = [id(0), "bbbbbbbbbbb", id(2), id(3)];
  const args = pageListArgs(panel(ids), URL_AT);
  assert.equal(args.list_title, "My Mix");
  assert.deepEqual(args.entries, [
    { url: `https://www.youtube.com/watch?v=${id(2)}&list=RDmix&index=3`, title: "t2", dur: 180 },
    { url: `https://www.youtube.com/watch?v=${id(3)}&list=RDmix&index=4`, title: "t3", dur: 180 },
  ]);
});

test("pageListArgs works from a clicked link in the panel", () => {
  const ids = [id(0), "bbbbbbbbbbb", id(2), id(3)];
  const args = pageListArgs(panel(ids), `https://www.youtube.com/watch?v=${id(2)}&list=RDmix`);
  assert.deepEqual(args.entries.map((e) => e.title), ["t3"]);
});

test("pageListArgs gives up when the page shows something else", () => {
  const ids = [id(0), "bbbbbbbbbbb", id(2)];
  assert.equal(pageListArgs(panel(ids, { list: "PLother" }), URL_AT), null);
  assert.equal(pageListArgs(panel([id(0), id(2)]), URL_AT), null);       // video not in it
  const stale = panel(ids);
  stale.items[0].list = "PLother";
  assert.equal(pageListArgs(stale, URL_AT), null);
  assert.equal(pageListArgs(null, URL_AT), null);
  assert.equal(pageListArgs({ items: "x" }, URL_AT), null);
  assert.equal(pageListArgs(panel(ids), "https://www.youtube.com/watch?v=bbbbbbbbbbb"), null);
});

test("pageListArgs cleans what the page gave", () => {
  const items = [
    { v: "bbbbbbbbbbb" }, { v: "bad" }, null, { v: id(1), title: "  x ".repeat(200) },
    { v: id(1) }, { v: "bbbbbbbbbbb" }, { v: id(2), dur: 61, index: 0 }, { v: id(3), title: 5, dur: "LIVE" },
  ];
  const args = pageListArgs({ items }, URL_AT);
  assert.equal(args.list_title, undefined);
  assert.deepEqual(args.entries.map((e) => e.url.slice(32, 43)), [id(1), id(2), id(3)]);
  assert.equal(args.entries[0].title.length, 300);
  assert.deepEqual(args.entries[1], { url: `https://www.youtube.com/watch?v=${id(2)}&list=RDmix`, dur: 61 });
  assert.deepEqual(args.entries[2], { url: `https://www.youtube.com/watch?v=${id(3)}&list=RDmix` });
});

test("pageListArgs caps the entries", () => {
  const ids = ["bbbbbbbbbbb", ...Array.from({ length: MAX_ENTRIES + 50 }, (_, k) => id(k))];
  assert.equal(pageListArgs(panel(ids), URL_AT).entries.length, MAX_ENTRIES);
});

// readYoutubePanel runs in the page through chrome.scripting, which sends only its source: build it
// from the source the same way, so it fails here if it uses anything from the module.
const inPage = new Function(`return (${readYoutubePanel.toString()})`)();

function withPage(panels, host, fn) {
  const saved = [globalThis.document, globalThis.location];
  globalThis.document = { querySelectorAll: (sel) => (sel === "ytd-playlist-panel-renderer" ? panels : []) };
  globalThis.location = { hostname: host, href: `https://${host}/watch?v=bbbbbbbbbbb` };
  try {
    return fn();
  } finally {
    [globalThis.document, globalThis.location] = saved;
  }
}

test("readYoutubePanel reads the panel data", () => {
  const video = (v, i) => ({ playlistPanelVideoRenderer: {
    videoId: v, title: { simpleText: `t ${v}` }, lengthText: { runs: [{ text: "2:" }, { text: "07" }] },
    navigationEndpoint: { watchEndpoint: { videoId: v, playlistId: "RDmix", index: i } } } });
  const el = { data: { playlistId: "RDmix", title: "Mix - a", contents: [video(id(0), 0), {}, video(id(1), 1)] },
               querySelectorAll: () => [] };
  const got = withPage([{ data: { contents: [] }, querySelectorAll: () => [] }, el], "www.youtube.com", inPage);
  assert.deepEqual(got, { list: "RDmix", title: "Mix - a", items: [
    { v: id(0), title: `t ${id(0)}`, dur: "2:07", index: 1, list: "RDmix" },
    { v: id(1), title: `t ${id(1)}`, dur: "2:07", index: 2, list: "RDmix" },
  ] });
});

test("readYoutubePanel falls back to the DOM", () => {
  const row = (v, i) => ({
    querySelector: (sel) => {
      if (sel.startsWith("a#wc-endpoint")) return { href: `/watch?v=${v}&list=RDmix&index=${i}` };
      if (sel === "#video-title") return { getAttribute: () => null, textContent: ` T${i} ` };
      if (sel.startsWith("ytd-thumbnail")) return { textContent: "\n 3:05 \n Now playing" };
      return null;
    },
  });
  const el = {
    querySelectorAll: () => [row(id(0), 1), row(id(1), 2)],
    querySelector: () => ({ textContent: " Mix - b " }),
  };
  const got = withPage([el], "www.youtube.com", inPage);
  assert.equal(got.title, "Mix - b");
  assert.deepEqual(got.items[1], { v: id(1), title: "T2", dur: "3:05", index: 2, list: "RDmix" });
  assert.equal(pageListArgs(got, `https://www.youtube.com/watch?v=${id(0)}&list=RDmix`).entries.length, 1);
});

test("readYoutubePanel does nothing off YouTube", () => {
  assert.equal(withPage([], "evil.example", inPage), null);
  assert.equal(withPage([], "www.youtube.com", inPage), null);
});

// ---- the next part of a personal mix --------------------------------------------------------------


const fetchInPage = new Function(`return (${fetchYoutubeList.toString()})`)();

const NEXT_RESPONSE = {
  contents: { twoColumnWatchNextResults: { playlist: { playlist: {
    playlistId: "RDmix", title: "Mix - a",
    contents: [
      { playlistPanelVideoRenderer: { videoId: id(1), title: { simpleText: "one" }, lengthText: { simpleText: "1:00" },
        navigationEndpoint: { watchEndpoint: { videoId: id(1), playlistId: "RDmix", index: 24 } } } },
      { automixPreviewVideoRenderer: {} },
    ],
  } } } },
};

async function withYoutube({ loggedIn = true, cookie = "", host = "www.youtube.com", ok = true } = {}, fn) {
  const saved = { window: globalThis.window, location: globalThis.location, document: globalThis.document,
                  fetch: globalThis.fetch };
  const calls = [];
  const cfg = { INNERTUBE_CONTEXT: { client: { clientName: "WEB" } }, INNERTUBE_CONTEXT_CLIENT_NAME: 1,
                INNERTUBE_CONTEXT_CLIENT_VERSION: "2.2026", LOGGED_IN: loggedIn, SESSION_INDEX: 0 };
  globalThis.window = { ytcfg: { get: (k) => cfg[k] } };
  globalThis.location = { hostname: host, origin: `https://${host}` };
  globalThis.document = { cookie };
  globalThis.fetch = async (url, init) => {
    calls.push({ url, init });
    return { ok, json: async () => NEXT_RESPONSE };
  };
  try {
    return { result: await fn(), calls };
  } finally {
    Object.assign(globalThis, saved);
  }
}

test("fetchYoutubeList asks YouTube as the signed-in page does", async () => {
  const cookie = "PREF=x; SAPISID=abc/def; __Secure-3PAPISID=ghi";
  const { result, calls } = await withYoutube({ cookie }, () => fetchInPage(id(0), "RDmix", 24));
  assert.equal(calls.length, 1);
  const { url, init } = calls[0];
  assert.equal(url, "/youtubei/v1/next?prettyPrint=false");
  assert.equal(init.credentials, "same-origin");
  assert.deepEqual(JSON.parse(init.body), { context: { client: { clientName: "WEB" } }, videoId: id(0),
                                            playlistId: "RDmix", playlistIndex: 23 });
  const auth = init.headers.Authorization;
  const m = auth.match(/^SAPISIDHASH (\d+)_([0-9a-f]{40}) SAPISID3PHASH \1_([0-9a-f]{40})$/);
  assert.ok(m, auth);
  const sha1 = (v) => createHash("sha1").update(`${m[1]} ${v} https://www.youtube.com`).digest("hex");
  assert.equal(m[2], sha1("abc/def"));
  assert.equal(m[3], sha1("ghi"));
  assert.equal(init.headers["X-Goog-AuthUser"], "0");
  assert.deepEqual(result, { list: "RDmix", title: "Mix - a", items: [
    { v: id(1), title: "one", dur: "1:00", index: 25, list: "RDmix" },
  ] });
});

test("fetchYoutubeList signed out sends no proof", async () => {
  const { calls } = await withYoutube({ loggedIn: false, cookie: "SAPISID=abc" }, () => fetchInPage(id(0), "RDmix", null));
  assert.equal(calls[0].init.headers.Authorization, undefined);
  assert.equal(JSON.parse(calls[0].init.body).playlistIndex, undefined);
});

test("fetchYoutubeList stays on www.youtube.com", async () => {
  const { result, calls } = await withYoutube({ host: "evil.example" }, () => fetchInPage(id(0), "RDmix", 1));
  assert.equal(result, null);
  assert.equal(calls.length, 0);
  const failed = await withYoutube({ ok: false }, () => fetchInPage(id(0), "RDmix", 1));
  assert.equal(failed.result, null);
});

test("listIndex reads index=", () => {
  assert.equal(listIndex(URL_AT), 2);
  assert.equal(listIndex("https://www.youtube.com/watch?v=x&index=0"), null);
  assert.equal(listIndex("nope"), null);
});

test("pageShowsList: only a YouTube page with the same list is read", () => {
  const target = "https://www.youtube.com/watch?v=WhWc3b3KhnY&list=PL1234567890abcdef";
  assert.equal(pageShowsList("https://www.youtube.com/watch?v=PVGeM40dABA&list=PL1234567890abcdef", target), true);
  assert.equal(pageShowsList("https://www.youtube.com/watch?v=PVGeM40dABA&list=PLother_list_000000", target), false);
  assert.equal(pageShowsList("https://www.youtube.com/watch?v=PVGeM40dABA", target), false);
  assert.equal(pageShowsList("https://evil.example/watch?v=PVGeM40dABA&list=PL1234567890abcdef", target), false);
  assert.equal(pageShowsList("https://www.youtube.com.evil.example/watch?v=PVGeM40dABA&list=PL1234567890abcdef", target), false);
  assert.equal(pageShowsList("http://www.youtube.com/watch?v=PVGeM40dABA&list=PL1234567890abcdef", target), false);
  assert.equal(pageShowsList(undefined, target), false);
  assert.equal(pageShowsList("https://www.youtube.com/watch?v=PVGeM40dABA&list=PL1234567890abcdef", "https://youtu.be/x"), false);
});
