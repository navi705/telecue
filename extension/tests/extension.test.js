// Static checks over the extension files: manifest, locales, message keys, and project rules.
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { existsSync, readFileSync, readdirSync } from "node:fs";
import { join, relative } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

import { HOTKEY_ACTIONS } from "../lib/keys.js";
import { AUDIO, SB_CATEGORIES, TOOLBAR } from "../lib/settings.js";
import { TOAST_PARAMS } from "../lib/toasts.js";

const ROOT = fileURLToPath(new URL("..", import.meta.url));
const read = (path) => readFileSync(join(ROOT, path), "utf8");

function files(dir = ROOT, out = []) {
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const path = join(dir, entry.name);
    if (entry.isDirectory()) files(path, out);
    else out.push(relative(ROOT, path).replaceAll("\\", "/"));
  }
  return out;
}

const ALL = files();
const SOURCES = ALL.filter((f) => /\.(js|html)$/.test(f) && !f.startsWith("tests/"));
const manifest = JSON.parse(read("manifest.json"));
const locales = {
  en: JSON.parse(read("_locales/en/messages.json")),
  ru: JSON.parse(read("_locales/ru/messages.json")),
};

// Keys built at run time, so the scan below cannot see them.
const DYNAMIC_KEYS = [
  "menuPlayNow", "menuPlayNext", "menuAddEnd", // background.js MENU_ITEMS
  ...Object.keys(TOAST_PARAMS).map((code) => "toast_" + code),
  "toast_added_playlist_untitled", "thisFormat",
  ...SB_CATEGORIES.map((c) => "sb_" + c),
  ...AUDIO.map((a) => "audio_" + a),
  ...HOTKEY_ACTIONS.map((a) => "hotkey_" + a),
  ...TOOLBAR.map((v) => "toolbar_" + v),
  ...["connected", "connecting", "disconnected", "lost", "failed"].map((c) => "conn_" + c),
];

function usedKeys() {
  const keys = new Set(DYNAMIC_KEYS);
  const patterns = [
    /__MSG_(\w+)__/g,
    /data-i18n(?:-label|-title)?="(\w+)"/g,
    // A literal key, not a prefix such as getMessage("sb_" + name).
    /\b(?:t|msg|getMessage)\(\s*"(\w+)"\s*[,)]/g,
  ];
  for (const file of [...SOURCES, "manifest.json"]) {
    const text = read(file);
    for (const re of patterns) for (const m of text.matchAll(re)) keys.add(m[1]);
  }
  return keys;
}

test("manifest basics", () => {
  assert.equal(manifest.manifest_version, 3);
  assert.equal(manifest.version, "0.2.0");
  assert.equal(manifest.default_locale, "en");
  assert.equal(manifest.background.type, "module");
  assert.deepEqual([...manifest.permissions].sort(), ["activeTab", "contextMenus", "nativeMessaging", "scripting", "sidePanel", "storage"]);
  // YouTube only: the playlist next to the player, and the next part of a personal mix
  assert.deepEqual(manifest.host_permissions, ["https://www.youtube.com/*"]);
  // Asked for one site at a time, when a page plays its video in a player from another site
  assert.deepEqual(manifest.optional_host_permissions, ["*://*/*"]);
  // Asked for when the user turns on "Use my YouTube sign-in"
  assert.deepEqual(manifest.optional_permissions, ["cookies"]);
  for (const key of ["content_scripts",
    "web_accessible_resources", "externally_connectable"]) {
    assert.equal(manifest[key], undefined, key);
  }
  const suggested = Object.values(manifest.commands).filter((c) => c.suggested_key);
  assert.ok(suggested.length <= 4, "Chrome allows at most 4 suggested keys");
});

test("files named in the manifest exist", () => {
  const paths = [
    manifest.background.service_worker,
    manifest.action.default_popup,
    manifest.options_ui.page,
    manifest.side_panel.default_path,
    ...Object.values(manifest.icons),
    ...Object.values(manifest.action.default_icon),
  ];
  for (const path of paths) assert.ok(existsSync(join(ROOT, path)), path);
});

test("the manifest key gives the ID in EXTENSION_ID.txt", () => {
  const der = Buffer.from(manifest.key, "base64");
  const hex = createHash("sha256").update(der).digest("hex").slice(0, 32);
  const id = [...hex].map((c) => String.fromCharCode(97 + parseInt(c, 16))).join("");
  assert.equal(read("EXTENSION_ID.txt").trim(), id);
});

test("both locales have the same keys and placeholders", () => {
  assert.deepEqual(Object.keys(locales.ru).sort(), Object.keys(locales.en).sort());
  for (const [key, en] of Object.entries(locales.en)) {
    const ru = locales.ru[key];
    assert.deepEqual(ru.placeholders ?? {}, en.placeholders ?? {}, key);
  }
});

test("every placeholder used in a message is defined, and none is unused", () => {
  for (const [lang, messages] of Object.entries(locales)) {
    for (const [key, entry] of Object.entries(messages)) {
      assert.ok(entry.message, `${lang}/${key} has no message`);
      const used = [...entry.message.matchAll(/\$([A-Za-z0-9_]+)\$/g)].map((m) => m[1].toLowerCase());
      const defined = Object.keys(entry.placeholders ?? {});
      assert.deepEqual([...new Set(used)].sort(), defined.sort(), `${lang}/${key}`);
    }
  }
});

test("every message key used in the code exists in both locales", () => {
  for (const key of usedKeys()) {
    assert.ok(locales.en[key], `en is missing ${key}`);
    assert.ok(locales.ru[key], `ru is missing ${key}`);
  }
});

test("no em or en dashes anywhere", () => {
  const dashes = new RegExp("[" + String.fromCharCode(0x2013, 0x2014) + "]");
  const extra = ["../tools/make_icons.py"].filter((f) => existsSync(join(ROOT, f)));
  for (const file of [...ALL.filter((f) => !f.endsWith(".png")), ...extra]) {
    assert.ok(!dashes.test(read(file)), file);
  }
});

test("no HTML injection, eval or remote code", () => {
  for (const file of SOURCES) {
    const text = read(file);
    assert.ok(!/innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\(|new Function\(/.test(text), file);
    assert.ok(!/<script[^>]+src="https?:/i.test(text), file);
    assert.ok(!/import[^;]+from\s+"https?:/.test(text), file);
  }
});
