import assert from "node:assert/strict";
import { test } from "node:test";

import { chooseTarget, isHttpUrl, tabTarget } from "../lib/urls.js";

const PAGE = "https://example.com/watch?v=1";

test("isHttpUrl accepts only http and https", () => {
  assert.equal(isHttpUrl("https://a.b/c"), true);
  assert.equal(isHttpUrl("http://a.b"), true);
  assert.equal(isHttpUrl("blob:https://a.b/123"), false);
  assert.equal(isHttpUrl("data:video/mp4;base64,AAAA"), false);
  assert.equal(isHttpUrl("chrome://extensions"), false);
  assert.equal(isHttpUrl("javascript:void(0)"), false);
  assert.equal(isHttpUrl("not a url"), false);
  assert.equal(isHttpUrl(undefined), false);
});

test("a link wins and carries the page as referer", () => {
  const info = { linkUrl: "https://v.example/clip", srcUrl: "https://cdn/x.mp4", pageUrl: PAGE };
  assert.deepEqual(chooseTarget(info, { title: "Page" }), { url: "https://v.example/clip", referer: PAGE });
});

test("an http media source is used when there is no link", () => {
  const info = { srcUrl: "https://cdn.example/x.mp4", pageUrl: PAGE };
  assert.deepEqual(chooseTarget(info, { title: "Page" }), { url: "https://cdn.example/x.mp4", referer: PAGE });
});

test("blob: and data: sources fall back to the frame, then the page", () => {
  const frame = "https://www.youtube.com/embed/abc";
  assert.deepEqual(
    chooseTarget({ srcUrl: "blob:https://www.youtube.com/1", frameUrl: frame, pageUrl: PAGE }, { title: "T" }),
    { url: frame, referer: PAGE },
  );
  assert.deepEqual(
    chooseTarget({ srcUrl: "data:video/mp4;base64,AA", pageUrl: PAGE }, { title: "Video page" }),
    { url: PAGE, title: "Video page" },
  );
});

test("the page itself takes the tab title and no referer", () => {
  assert.deepEqual(chooseTarget({ pageUrl: PAGE }, { title: "My video" }), { url: PAGE, title: "My video" });
  assert.deepEqual(chooseTarget({ pageUrl: PAGE }, undefined), { url: PAGE });
});

test("a non-http link falls through to the page", () => {
  assert.deepEqual(chooseTarget({ linkUrl: "javascript:void(0)", pageUrl: PAGE }, { title: "T" }),
    { url: PAGE, title: "T" });
});

test("non-http choices are refused", () => {
  assert.equal(chooseTarget({ linkUrl: "mailto:a@b.c", pageUrl: "chrome://newtab/" }, {}), null);
  assert.equal(chooseTarget({ pageUrl: "chrome://newtab/" }, { title: "New tab" }), null);
  assert.equal(chooseTarget({ pageUrl: "file:///C:/video.mp4" }, {}), null);
});

test("a referer that is not http is left out", () => {
  const info = { linkUrl: "https://v.example/clip", pageUrl: "file:///C:/list.html" };
  assert.deepEqual(chooseTarget(info, {}), { url: "https://v.example/clip" });
});

test("tabTarget", () => {
  assert.deepEqual(tabTarget({ url: PAGE, title: "T" }), { url: PAGE, title: "T" });
  assert.deepEqual(tabTarget({ url: PAGE }), { url: PAGE });
  assert.equal(tabTarget({ title: "no url without activeTab" }), null);
  assert.equal(tabTarget({ url: "chrome://settings" }), null);
  assert.equal(tabTarget(undefined), null);
});
