import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { TOAST_PARAMS, shorten, toastText } from "../lib/toasts.js";

// A getMessage that behaves like chrome.i18n.getMessage over a real messages.json.
function loadLocale(lang) {
  const url = new URL(`../_locales/${lang}/messages.json`, import.meta.url);
  const messages = JSON.parse(readFileSync(url, "utf8"));
  return (key, subs = []) => {
    const entry = messages[key];
    if (!entry) return "";
    const list = Array.isArray(subs) ? subs : [subs];
    return entry.message.replace(/\$([A-Za-z0-9_]+)\$/g, (_, name) => {
      const content = entry.placeholders?.[name.toLowerCase()]?.content ?? "";
      return content.replace(/\$(\d)/g, (__, n) => list[Number(n) - 1] ?? "");
    });
  };
}

const en = loadLocale("en");
const ru = loadLocale("ru");

test("known codes fill their placeholders", () => {
  assert.equal(
    toastText({ code: "resolve_failed", params: { title: "Clip", detail: "HTTP 404" } }, en),
    "Could not open \"Clip\": HTTP 404",
  );
  assert.equal(
    toastText({ code: "added_playlist", params: { count: 12, title: "Mix" } }, en),
    "Added 12 from the playlist \"Mix\"",
  );
  assert.equal(
    toastText({ code: "added_playlist", params: { count: 12, title: "Mix" } }, ru),
    "Добавлено из плейлиста «Mix»: 12",
  );
  assert.equal(toastText({ code: "tv_not_found", params: {} }, en), "TV not found. Is it on and on the same network?");
});

test("a playlist without a title uses the short message", () => {
  assert.equal(toastText({ code: "added_playlist", params: { count: 3, title: "" } }, en), "Added 3 from the playlist");
});

test("SponsorBlock categories are localized", () => {
  assert.equal(toastText({ code: "sb_skipped", params: { category: "sponsor" } }, en), "Skipped: Sponsor");
  assert.equal(toastText({ code: "sb_skipped", params: { category: "new_one" } }, en), "Skipped: new_one");
});

test("an empty format reads as 'this format'", () => {
  assert.equal(
    toastText({ code: "tv_retry", params: { detail: "decode error", format: "" } }, en),
    "The TV could not play this format (decode error), trying another format",
  );
  assert.equal(
    toastText({ code: "tv_retry", params: { detail: "decode error", format: "4K60 AV1" } }, en),
    "The TV could not play 4K60 AV1 (decode error), trying another format",
  );
});

test("unknown codes fall back to detail, then the code", () => {
  assert.equal(toastText({ code: "brand_new", params: { detail: "Something broke" } }, en), "Something broke");
  assert.equal(toastText({ code: "brand_new", params: {} }, en), "brand_new");
  assert.equal(toastText({ code: "brand_new" }, en), "brand_new");
  assert.equal(toastText({ code: "toString", params: {} }, en), "toString");
});

test("a missing translation falls back too", () => {
  assert.equal(toastText({ code: "resolve_failed", params: { detail: "boom" } }, () => ""), "boom");
});

test("long titles are shortened", () => {
  const text = toastText({ code: "nothing_castable", params: { title: "x".repeat(300) } }, en);
  assert.ok(text.length < 140, text);
  assert.ok(text.includes("…"));
  assert.equal(shorten("  a\n b  ", 10), "a b");
});

test("every toast code has an English and a Russian message", () => {
  for (const code of Object.keys(TOAST_PARAMS)) {
    assert.notEqual(en("toast_" + code), "", code);
    assert.notEqual(ru("toast_" + code), "", code);
  }
});
