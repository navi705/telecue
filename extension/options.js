// Options page: every setting saves to chrome.storage.local on change; the service worker passes
// changes on to the host. The list of TVs comes from the host through the worker.
// The player shows this page in a frame (options.html?embedded=1); Chrome's options window still works.

import { localize, t } from "./lib/i18n.js";
import { fillIcons, icon } from "./lib/icons.js";
import { HOTKEY_ACTIONS, assignHotkey, recordKey } from "./lib/keys.js";
import {
  AUDIO, CODECS, FPS, HEIGHTS, MAX_IDLE_MINUTES, SB_CATEGORIES, STORAGE_KEY, TOOLBAR,
  loadSettings, normalize, saveSettings,
} from "./lib/settings.js";

const CODEC_NAMES = { av1: "AV1", vp9: "VP9", h264: "H.264" };
const HEIGHT_NAMES = { 2160: "2160p (4K)", 1440: "1440p (2K)" };
const SAVED_MS = 1500;
const EMBEDDED = new URLSearchParams(location.search).has("embedded");
const SHORTCUTS_PAGE = "chrome://extensions/shortcuts";
// Keys that work while the player has focus (lib/keys.js playerKey): [keys, i18n key of the action].
const PLAYER_KEYS = [
  ["Space, K", "hotkey_toggle"],
  ["\u2190 \u2192", "keySeek"],
  ["\u2191 \u2193", "keyVolume"],
  ["N, P", "keyNextPrev"],
  ["M", "hotkey_mute"],
];

const $ = (id) => document.getElementById(id);
const els = {
  device: $("device"),
  refreshDevices: $("refreshDevices"),
  hostNote: $("hostNote"),
  codecs: $("codecs"),
  maxHeight: $("maxHeight"),
  maxFps: $("maxFps"),
  hdr: $("hdr"),
  audio: $("audio"),
  sponsorblock: $("sponsorblock"),
  sbCategories: $("sbCategories"),
  idleMinutes: $("idleMinutes"),
  youtubeLogin: $("youtubeLogin"),
  autoUpdate: $("autoUpdate"),
  hostVersion: $("hostVersion"),
  shortcuts: $("shortcuts"),
  toolbar: $("toolbar"),
  hotkeys: $("hotkeys"),
  hotkeysNote: $("hotkeysNote"),
  mediaKeys: $("mediaKeys"),
  mediaKeysNote: $("mediaKeysNote"),
  playerKeys: $("playerKeys"),
  changeInChrome: $("changeInChrome"),
  saved: $("saved"),
};

let settings = normalize(null);
let devices = [];
let host = { status: "idle", error: null, version: null };
let port = null;
let nextRid = 0;
const waiting = new Map();
let savedTimer = null;
let hotkeyStatus = null; // {supported, taken} from the host while it runs
let recording = null; // the action whose shortcut is being recorded
let badKey = null; // {action, accel} the last refused combo, shown under that row
let redrawing = false; // Chrome blurs a focused button as the list is rebuilt: not a real blur

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
}

function option(value, text) {
  const node = el("option", null, text);
  node.value = String(value);
  return node;
}

// ---- service worker -------------------------------------------------------------------------------

function connect() {
  port = chrome.runtime.connect({ name: "options" });
  port.onMessage.addListener(onMessage);
  port.onDisconnect.addListener(() => {
    port = null;
    for (const resolve of waiting.values()) resolve({ ok: false, error: "disconnected" });
    waiting.clear();
  });
}

function send(cmd, args = {}) {
  return new Promise((resolve) => {
    if (!port) connect();
    const rid = ++nextRid;
    waiting.set(rid, resolve);
    port.postMessage({ ...args, cmd, rid });
  });
}

function onMessage(message) {
  if (message.type === "status") {
    const wasReady = host.status === "ready";
    host = message;
    renderHost();
    if (host.status === "ready" && !wasReady) refreshDevices();
  } else if (message.type === "state") {
    if (Array.isArray(message.state?.devices)) setDevices(message.state.devices);
    setHotkeyStatus(message.state?.hotkeys ?? null);
  } else if (message.type === "result") {
    const resolve = waiting.get(message.rid);
    waiting.delete(message.rid);
    resolve?.(message);
  }
}

async function refreshDevices() {
  const result = await send("devices");
  if (result.ok && Array.isArray(result.devices)) setDevices(result.devices);
}

function setDevices(list) {
  const key = (l) => JSON.stringify(l.map((d) => [d.uuid, d.name, d.model]));
  if (key(list) === key(devices)) return;
  devices = list;
  renderDevices();
}

// ---- rendering ------------------------------------------------------------------------------------

function setHotkeyStatus(status) {
  const valid = status && typeof status === "object" ? {
    supported: status.supported !== false,
    taken: Array.isArray(status.taken) ? status.taken.map(String) : [],
  } : null;
  if (JSON.stringify(valid) === JSON.stringify(hotkeyStatus)) return;
  hotkeyStatus = valid;
  renderHotkeys();
}

function renderHost() {
  let note = "";
  if (host.status === "missing") note = `${t("hostMissing")} ${t("hostMissingHint")}`;
  else if (host.status === "failed") note = `${t("hostFailed")} ${host.error || ""}`.trim();
  else if (host.status === "exited") note = t("hostStopped");
  else if (host.status !== "ready") note = t("hostConnecting");
  els.hostNote.textContent = note;
  els.hostNote.hidden = !note;
  els.hostVersion.textContent = host.version ? t("hostVersion", [host.version]) : "";
  els.hostVersion.hidden = !host.version;
}

function renderDevices() {
  const options = [option("", t("deviceAuto"))];
  for (const d of devices) {
    options.push(option(d.uuid, d.model ? `${d.name} (${d.model})` : d.name));
  }
  if (settings.device && !devices.some((d) => d.uuid === settings.device)) {
    options.push(option(settings.device, t("deviceOffline")));
  }
  els.device.replaceChildren(...options);
  els.device.value = settings.device ?? "";
}

function codecRow(codec, index) {
  const on = index >= 0;
  const name = CODEC_NAMES[codec] ?? codec;
  const li = el("li", "codec" + (on ? "" : " off"));

  const box = el("input");
  box.type = "checkbox";
  box.id = "codec-" + codec;
  box.checked = on;
  box.disabled = on && settings.codecs.length === 1; // keep at least one codec
  box.addEventListener("change", () => {
    const codecs = box.checked ? [...settings.codecs, codec] : settings.codecs.filter((c) => c !== codec);
    update({ codecs }, `#codec-${codec}`);
  });
  const label = el("label", "codec-name", name);
  label.htmlFor = box.id;

  const arrow = (dir) => {
    const button = el("button", "icon-button");
    button.type = "button";
    button.dataset.codec = codec;
    button.dataset.dir = dir;
    const text = t(dir === "up" ? "moveUp" : "moveDown", [name]);
    button.setAttribute("aria-label", text);
    button.title = text;
    button.append(icon(dir));
    button.disabled = !on || (dir === "up" ? index === 0 : index === settings.codecs.length - 1);
    button.addEventListener("click", () => {
      const codecs = [...settings.codecs];
      const to = index + (dir === "up" ? -1 : 1);
      [codecs[index], codecs[to]] = [codecs[to], codecs[index]];
      const other = dir === "up" ? "down" : "up";
      update({ codecs }, `[data-codec="${codec}"][data-dir="${dir}"]`, `[data-codec="${codec}"][data-dir="${other}"]`);
    });
    return button;
  };

  li.append(box, label, el("span", "spacer"), arrow("up"), arrow("down"));
  return li;
}

function render() {
  renderDevices();
  const order = [...settings.codecs, ...CODECS.filter((c) => !settings.codecs.includes(c))];
  els.codecs.replaceChildren(...order.map((c) => codecRow(c, settings.codecs.indexOf(c))));
  els.maxHeight.value = String(settings.max_height);
  els.maxFps.value = String(settings.max_fps);
  els.hdr.checked = settings.hdr;
  els.audio.value = settings.audio;
  els.sponsorblock.checked = settings.sponsorblock;
  els.sbCategories.disabled = !settings.sponsorblock;
  for (const box of els.sbCategories.querySelectorAll("input")) {
    box.checked = settings.sb_categories.includes(box.value);
  }
  if (document.activeElement !== els.idleMinutes) els.idleMinutes.value = String(settings.idle_minutes);
  els.youtubeLogin.checked = settings.youtube_login;
  els.autoUpdate.checked = settings.auto_update;
  els.toolbar.value = settings.toolbar;
  renderHotkeys();
}

// ---- global shortcuts -----------------------------------------------------------------------------

function hotkeyRow(action) {
  const name = t("hotkey_" + action);
  const accel = settings.hotkeys[action];
  const li = el("li");
  li.append(el("span", null, name));

  const key = el("button", "key-button" + (recording === action ? " recording" : ""));
  key.type = "button";
  key.dataset.action = action;
  key.setAttribute("aria-label", t("changeShortcut", [name]));
  key.title = t("changeShortcut", [name]);
  if (recording === action) key.append(el("kbd", null, t("pressKeys")));
  else key.append(el("kbd", accel ? null : "unset", accel || t("shortcutNotSet")));
  key.addEventListener("click", () => startRecording(action));
  key.addEventListener("keydown", (e) => onRecordKey(e, action));
  key.addEventListener("blur", () => {
    if (!redrawing && recording === action) stopRecording();
  });

  const clear = el("button", "icon-button");
  clear.type = "button";
  clear.dataset.clear = action;
  clear.setAttribute("aria-label", t("clearShortcut", [name]));
  clear.title = t("clearShortcut", [name]);
  clear.append(icon("close"));
  clear.disabled = !accel;
  clear.addEventListener("click", () => saveHotkey(action, "", `[data-action="${action}"]`));
  li.append(key, clear);

  if (badKey?.action === action) {
    li.append(el("span", "bad-key taken", t("needModifier", [badKey.accel || "?"])));
  } else if (accel && hotkeyStatus?.supported && hotkeyStatus.taken.includes(action)) {
    li.append(el("span", "taken", t("hotkeyTaken")));
  }
  return li;
}

function renderHotkeys() {
  const focused = document.activeElement?.closest?.("#hotkeys") ? document.activeElement : null;
  const focusSelector = focused?.dataset.action ? `[data-action="${focused.dataset.action}"]`
    : focused?.dataset.clear ? `[data-clear="${focused.dataset.clear}"]` : null;
  redrawing = true;
  try {
    els.hotkeys.replaceChildren(...HOTKEY_ACTIONS.map(hotkeyRow));
    if (focusSelector) els.hotkeys.querySelector(focusSelector)?.focus();
  } finally {
    redrawing = false;
  }
  els.mediaKeys.checked = settings.media_keys;
  const unsupported = hotkeyStatus && !hotkeyStatus.supported;
  els.hotkeysNote.textContent = unsupported ? t("hotkeysUnsupported") : "";
  els.hotkeysNote.hidden = !unsupported;
  els.mediaKeysNote.hidden = !(settings.media_keys && hotkeyStatus?.supported &&
    hotkeyStatus.taken.includes("media_keys"));
}

function startRecording(action) {
  recording = recording === action ? null : action;
  badKey = null;
  renderHotkeys();
}

function stopRecording() {
  recording = null;
  renderHotkeys();
}

function saveHotkey(action, accel, focusSelector) {
  recording = null;
  badKey = null;
  update({ hotkeys: assignHotkey(settings.hotkeys, action, accel) }, focusSelector);
}

/** Keys pressed on a shortcut button while it records: Esc cancels, Backspace or Delete clears. */
function onRecordKey(e, action) {
  if (recording !== action) return;
  const plain = !e.ctrlKey && !e.altKey && !e.shiftKey && !e.metaKey;
  if (plain && e.key === "Tab") return; // leave the button as usual (blur cancels)
  e.preventDefault();
  e.stopPropagation();
  if (e.repeat) return;
  if (plain && e.key === "Escape") {
    stopRecording();
  } else if (plain && (e.key === "Backspace" || e.key === "Delete")) {
    saveHotkey(action, "", `[data-action="${action}"]`);
  } else {
    const got = recordKey(e);
    if (got.accel) {
      saveHotkey(action, got.accel, `[data-action="${action}"]`);
    } else if ("invalid" in got) {
      badKey = { action, accel: got.invalid };
      renderHotkeys();
    }
  }
}

/** Save a change, redraw, and put the focus back on the control that moved (first one enabled). */
async function update(patch, ...focusSelectors) {
  settings = await saveSettings(patch);
  render();
  for (const selector of focusSelectors) {
    const target = document.querySelector(selector);
    if (target && !target.disabled) {
      target.focus();
      break;
    }
  }
  els.saved.textContent = t("saved");
  els.saved.classList.add("show");
  clearTimeout(savedTimer);
  savedTimer = setTimeout(() => els.saved.classList.remove("show"), SAVED_MS);
}

/**
 * Reading cookies needs a permission Chrome asks for right here, in answer to the click, before
 * anything is awaited. The popup around this page may close meanwhile, so the setting is saved at
 * once and taken back on a no; the worker also turns it off when it finds no permission.
 */
function onYoutubeLogin() {
  const on = els.youtubeLogin.checked;
  const permissions = ["cookies"];
  if (on) {
    chrome.permissions.request({ permissions }).catch(() => false).then((granted) => {
      if (!granted) update({ youtube_login: false });
    });
  } else {
    chrome.permissions.remove({ permissions }).catch(() => {});
  }
  update({ youtube_login: on });
}

// ---- static parts ---------------------------------------------------------------------------------

function buildForm() {
  els.maxHeight.replaceChildren(...HEIGHTS.map((h) => option(h, HEIGHT_NAMES[h] ?? `${h}p`)));
  els.maxFps.replaceChildren(...FPS.map((f) => option(f, t("fps", [String(f)]))));
  els.audio.replaceChildren(...AUDIO.map((a) => option(a, t("audio_" + a))));
  els.idleMinutes.max = String(MAX_IDLE_MINUTES);

  for (const category of SB_CATEGORIES) {
    const row = el("div", "check");
    const box = el("input");
    box.type = "checkbox";
    box.id = "sb-" + category;
    box.value = category;
    box.addEventListener("change", () => {
      const chosen = [...els.sbCategories.querySelectorAll("input:checked")].map((b) => b.value);
      update({ sb_categories: chosen });
    });
    const label = el("label", null, chrome.i18n.getMessage("sb_" + category) || category);
    label.htmlFor = box.id;
    row.append(box, label);
    els.sbCategories.append(row);
  }

  els.device.addEventListener("change", () => update({ device: els.device.value || null }));
  els.refreshDevices.addEventListener("click", refreshDevices);
  els.maxHeight.addEventListener("change", () => update({ max_height: Number(els.maxHeight.value) }));
  els.maxFps.addEventListener("change", () => update({ max_fps: Number(els.maxFps.value) }));
  els.hdr.addEventListener("change", () => update({ hdr: els.hdr.checked }));
  els.audio.addEventListener("change", () => update({ audio: els.audio.value }));
  els.sponsorblock.addEventListener("change", () => update({ sponsorblock: els.sponsorblock.checked }));
  els.youtubeLogin.addEventListener("change", onYoutubeLogin);
  els.autoUpdate.addEventListener("change", () => update({ auto_update: els.autoUpdate.checked }));
  els.toolbar.replaceChildren(...TOOLBAR.map((v) => option(v, t("toolbar_" + v))));
  els.toolbar.addEventListener("change", () => update({ toolbar: els.toolbar.value }));
  els.mediaKeys.addEventListener("change", () => update({ media_keys: els.mediaKeys.checked }));
  els.changeInChrome.addEventListener("click", () => chrome.tabs.create({ url: SHORTCUTS_PAGE }));
  els.playerKeys.replaceChildren(...PLAYER_KEYS.map(([keys, name]) => {
    const li = el("li");
    li.append(el("span", null, t(name)), el("kbd", null, keys));
    return li;
  }));
  els.idleMinutes.addEventListener("change", () => {
    const value = Math.round(Number(els.idleMinutes.value));
    if (Number.isFinite(value) && els.idleMinutes.value !== "") {
      update({ idle_minutes: Math.min(MAX_IDLE_MINUTES, Math.max(0, value)) });
    } else {
      els.idleMinutes.value = String(settings.idle_minutes);
    }
  });
}

async function renderShortcuts() {
  const commands = await chrome.commands.getAll();
  els.shortcuts.replaceChildren(...commands.map((c) => {
    const li = el("li");
    const name = c.name === "_execute_action" ? t("cmdOpenPopup") : c.description || c.name;
    li.append(el("span", null, name), el("kbd", c.shortcut ? null : "unset", c.shortcut || t("shortcutNotSet")));
    return li;
  }));
}

chrome.storage.onChanged.addListener((changes, area) => {
  if (area !== "local" || !changes[STORAGE_KEY]) return;
  const next = normalize(changes[STORAGE_KEY].newValue);
  if (JSON.stringify(next) === JSON.stringify(settings)) return; // our own save, already drawn
  settings = next;
  render();
});

if (EMBEDDED) {
  document.documentElement.classList.add("embedded");
  // Esc closes the settings and goes back to the player (unless a shortcut is being recorded).
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape" || e.defaultPrevented || recording) return;
    e.preventDefault();
    window.parent.postMessage({ type: "close-settings" }, location.origin);
  });
}

localize();
fillIcons();
buildForm();
renderHost();
connect();
settings = await loadSettings();
render();
renderShortcuts();
