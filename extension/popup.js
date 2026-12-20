// The player: the toolbar popup and the side panel are this same page. It shows the host's state
// and sends commands through the service worker. The settings open inside it (options.html in a
// frame), not in a Chrome window.
// Everything from the host or from pages goes into the DOM as text (textContent), never as HTML.

import { localize, t } from "./lib/i18n.js";
import { fillIcons, icon, setIcon } from "./lib/icons.js";
import { playerKey } from "./lib/keys.js";
import { itemTitle, moveIndex, nowItem, upcomingCount } from "./lib/queue.js";
import { STORAGE_KEY, loadSettings, normalize, saveSettings } from "./lib/settings.js";
import { currentPosition, formatTime } from "./lib/time.js";
import { toastText } from "./lib/toasts.js";
import { isHttpUrl, tabTarget } from "./lib/urls.js";
import { youtubeList } from "./lib/youtube.js";

const INFO_TOAST_MS = 6000;
const MAX_TOASTS = 5;
const VOLUME_CLICK = 2; // percent per press of the - and + buttons
const VOLUME_SETTLE = 800; // ms after a change during which the TV may still report older levels
const VOLUME_INTERVAL = 200; // ms between volume commands while dragging (about 5 per second)
const TICK_MS = 250;
const SEEK_WAIT = 300; // ms without another seek key before the seek is sent
const SETTINGS_URL = "options.html?embedded=1";

// The side panel shows this page for as long as it stays open; the popup closes with focus.
const IN_PANEL = !chrome.extension.getViews({ type: "popup" }).includes(window);
if (IN_PANEL) document.documentElement.classList.add("panel");

const $ = (id) => document.getElementById(id);
const els = {
  connDot: $("connDot"),
  deviceName: $("deviceName"),
  deviceSelect: $("deviceSelect"),
  optionsButton: $("optionsButton"),
  panelButton: $("panelButton"),
  settingsView: $("settingsView"),
  settingsFrame: $("settingsFrame"),
  tabHint: $("tabHint"),
  notice: $("notice"),
  noticeText: $("noticeText"),
  noticeHint: $("noticeHint"),
  connectButton: $("connectButton"),
  main: $("main"),
  nowThumb: $("nowThumb"),
  nowTitle: $("nowTitle"),
  nowSite: $("nowSite"),
  nowLabel: $("nowLabel"),
  qualitySelect: $("qualitySelect"),
  elapsed: $("elapsed"),
  seek: $("seek"),
  total: $("total"),
  prevButton: $("prevButton"),
  playButton: $("playButton"),
  nextButton: $("nextButton"),
  stopButton: $("stopButton"),
  muteButton: $("muteButton"),
  loopButton: $("loopButton"),
  volumeDown: $("volumeDown"),
  volumeUp: $("volumeUp"),
  volume: $("volume"),
  volumeValue: $("volumeValue"),
  addButtons: [...document.querySelectorAll("[data-where]")],
  listToggle: $("listToggle"),
  withList: $("withList"),
  historyButton: $("historyButton"),
  clearButton: $("clearButton"),
  queueCount: $("queueCount"),
  queueList: $("queueList"),
  queueEmpty: $("queueEmpty"),
  toasts: $("toasts"),
};

let port = null;
let nextRid = 0;
const waiting = new Map(); // rid -> resolve

let host = { status: "idle", error: null };
let state = null;
let settings = normalize(null);
let activeTab = null; // {url, title} of the tab the popup was opened on, if it can be played
let activeTabId = null;
// {tab, url, origins}: players from other sites on the active tab that Telecue may look inside
// only with the user's leave. The add buttons ask Chrome for it.
let locked = null;
let inspected = "";
let windowId = null; // the window this page belongs to
let settingsOpen = false;
let seekTimer = null;
let seekTo = null; // where a seek key asked to go, until it is sent

let showHistory = false;
let seeking = false; // the user holds the seek bar
let volumeHeld = false; // the user holds the volume slider
let volumeTimer = null;
let volumeSentAt = 0;
let volumeSetAt = 0;
let ticker = null;
let drag = null; // {id, from} while an item is dragged
let queueKey = "";
let qualityKey = "";
let devicesKey = "";
let qualityItem = null;
let currentId = null;

// ---- small DOM helpers ----------------------------------------------------------------------------

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
}

function option(value, text) {
  const node = el("option", null, text);
  node.value = value;
  return node;
}

function iconButton(name, label, className = "icon-button") {
  const button = el("button", className);
  button.type = "button";
  button.setAttribute("aria-label", label);
  button.title = label;
  button.append(icon(name));
  return button;
}

function setLabel(node, key) {
  const text = t(key);
  node.setAttribute("aria-label", text);
  node.title = text;
}

function setThumb(img, url) {
  if (isHttpUrl(url)) {
    if (img.getAttribute("src") !== url) img.src = url;
    img.hidden = false;
  } else {
    img.removeAttribute("src");
    img.hidden = true;
  }
}

function openPage(url) {
  if (isHttpUrl(url)) chrome.tabs.create({ url });
}

// ---- talking to the service worker ----------------------------------------------------------------

function connect() {
  port = chrome.runtime.connect({ name: "popup" });
  port.onMessage.addListener(onMessage);
  port.onDisconnect.addListener(() => {
    port = null;
    for (const resolve of waiting.values()) resolve({ ok: false, error: "disconnected" });
    waiting.clear();
    // The service worker stopped (in a long-open side panel this follows the host quitting when
    // idle). Do not reconnect here: that would start the host again. The next command does.
    host = { status: "exited", error: null };
    state = null;
    render();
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

/** Send a command; failures show up as a toast. */
async function command(cmd, args) {
  const result = await send(cmd, args);
  if (!result.ok) {
    showToast({ level: "error", code: "command_failed", params: { detail: result.error } });
  }
  return result;
}

function onMessage(message) {
  switch (message.type) {
    case "status":
      host = message;
      render();
      break;
    case "state":
      state = message.state;
      render();
      break;
    case "toasts":
      for (const toast of message.toasts) showToast(toast);
      break;
    case "toast":
      showToast(message.toast);
      break;
    case "locked":
      if (message.tab === activeTabId && message.url === activeTab?.url) {
        locked = message.origins ? { tab: message.tab, url: message.url, origins: message.origins } : null;
      }
      break;
    case "result": {
      const resolve = waiting.get(message.rid);
      waiting.delete(message.rid);
      resolve?.(message);
      break;
    }
  }
}

// ---- rendering ------------------------------------------------------------------------------------

function render() {
  renderNotice();
  renderHeader();
  els.main.hidden = !state;
  if (!state) {
    updateTicker();
    return;
  }
  renderNow();
  renderQueue();
  updateTicker();
}

function renderNotice() {
  let text = "";
  let hint = "";
  let button = false;
  if (host.status === "missing") {
    [text, hint, button] = [t("hostMissing"), t("hostMissingHint"), true];
  } else if (host.status === "failed") {
    [text, hint, button] = [t("hostFailed"), host.error || "", true];
  } else if (host.status === "exited") {
    [text, button] = [t("hostStopped"), true];
  } else if (!state) {
    text = t("hostConnecting");
  }
  els.notice.hidden = !text;
  els.noticeText.textContent = text;
  els.noticeHint.textContent = hint;
  els.noticeHint.hidden = !hint;
  els.connectButton.hidden = !button;
}

function connLabel(conn) {
  return chrome.i18n.getMessage("conn_" + String(conn).toLowerCase()) || String(conn);
}

function renderHeader() {
  let dot = "off";
  let label = host.status === "idle" || host.status === "connecting" ? t("hostConnecting") : t("hostOffline");
  if (state && host.status === "ready") {
    const conn = state.conn;
    dot = conn === "CONNECTED" ? "on" : conn === "CONNECTING" ? "wait" : conn === "LOST" || conn === "FAILED" ? "bad" : "off";
    label = connLabel(conn);
  }
  els.connDot.className = "dot " + dot;
  els.connDot.setAttribute("aria-label", label);
  els.connDot.title = label;

  const devices = Array.isArray(state?.devices) ? state.devices : [];
  const known = devices.find((d) => d.uuid === settings.device);
  els.deviceName.textContent =
    state?.device?.name || known?.name || (devices.length === 1 ? devices[0].name : t("noDevice"));

  const several = devices.length > 1;
  els.deviceSelect.hidden = !several;
  els.deviceName.hidden = several;
  if (!several) return;
  const selected = settings.device || state?.device?.uuid || "";
  const key = JSON.stringify([devices.map((d) => [d.uuid, d.name]), selected]);
  if (key === devicesKey) return;
  devicesKey = key;
  const listed = devices.some((d) => d.uuid === selected);
  const options = devices.map((d) => option(d.uuid, d.name));
  if (!listed) options.unshift(option("", t("chooseDevice")));
  els.deviceSelect.replaceChildren(...options);
  els.deviceSelect.value = listed ? selected : "";
}

function renderNow() {
  const player = state.player ?? {};
  const item = nowItem(state);
  const items = state.queue?.items ?? [];
  const cur = state.queue?.cur ?? -1;

  let title = t("nothingPlaying");
  if (player.external) title = t("externalPlaying");
  else if (item) title = itemTitle(item);
  els.nowTitle.textContent = title;
  els.nowTitle.title = title;
  const url = !player.external && isHttpUrl(item?.url) ? item.url : null;
  if (url) els.nowTitle.href = url;
  else els.nowTitle.removeAttribute("href");
  els.nowSite.textContent = player.external ? "" : item?.site || "";
  setThumb(els.nowThumb, player.external ? null : item?.thumb);
  renderQuality(player.external ? null : item);

  const playing = player.state === "PLAYING" || player.state === "BUFFERING";
  setIcon(els.playButton, playing ? "pause" : "play");
  setLabel(els.playButton, playing ? "pause" : "play");
  els.playButton.classList.toggle("busy", player.state === "LOADING" || player.state === "BUFFERING");

  const nothing = !items.length && !player.external;
  els.playButton.disabled = nothing;
  els.stopButton.disabled = nothing;
  els.prevButton.disabled = nothing;
  els.nextButton.disabled = cur + 1 >= items.length;
  els.loopButton.disabled = nothing;
  els.loopButton.setAttribute("aria-pressed", String(Boolean(state.loop)));

  const dur = Number.isFinite(player.dur) && player.dur > 0 ? player.dur : null;
  els.seek.max = dur ? String(Math.ceil(dur)) : "0";
  els.seek.disabled = !dur || player.state === "IDLE" || player.state === "LOADING";
  els.total.textContent = dur ? formatTime(dur) : "";
  updatePosition();

  const volume = state.volume ?? {};
  const known = Number.isFinite(volume.level);
  els.volume.disabled = !known;
  els.muteButton.disabled = !known;
  els.volumeDown.disabled = !known;
  els.volumeUp.disabled = !known;
  if (!volumeHeld && Date.now() - volumeSetAt > VOLUME_SETTLE) els.volume.value = String(Math.round((known ? volume.level : 0) * 100));
  showVolumeValue(known, volume.muted);
  setIcon(els.muteButton, volume.muted ? "muted" : "volume");
  setLabel(els.muteButton, volume.muted ? "unmute" : "mute");
  els.muteButton.setAttribute("aria-pressed", String(Boolean(volume.muted)));
}

function renderQuality(item) {
  const choices = Array.isArray(item?.choices) ? item.choices : [];
  els.qualitySelect.hidden = !choices.length;
  els.nowLabel.textContent = item?.label || "";
  els.nowLabel.hidden = choices.length > 0 || !item?.label;
  if (!choices.length) {
    qualityKey = "";
    qualityItem = null;
    return;
  }
  const key = JSON.stringify([item.id, item.q, item.label, choices]);
  if (key === qualityKey) return;
  qualityKey = key;
  qualityItem = item.id;
  const auto = item.q == null && item.label ? t("qualityAutoLabel", [item.label]) : t("qualityAuto");
  els.qualitySelect.replaceChildren(
    option("", auto),
    ...choices.map((c) => option(String(c.id), String(c.label ?? c.id))),
  );
  const chosen = item.q != null && choices.some((c) => String(c.id) === String(item.q));
  els.qualitySelect.value = chosen ? String(item.q) : "";
}

function updatePosition() {
  if (!state || seeking) return;
  const player = state.player ?? {};
  const pos = player.state === "IDLE" && !player.external ? 0 : currentPosition(player);
  els.seek.value = String(pos);
  els.elapsed.textContent = formatTime(pos);
}

function updateTicker() {
  const playing = state?.player?.state === "PLAYING";
  if (playing && !ticker) ticker = setInterval(updatePosition, TICK_MS);
  if (!playing && ticker) {
    clearInterval(ticker);
    ticker = null;
  }
}

// ---- queue ----------------------------------------------------------------------------------------

function renderQueue() {
  const items = state.queue?.items ?? [];
  const cur = Number.isInteger(state.queue?.cur) ? state.queue.cur : -1;
  const upcoming = upcomingCount(state.queue);
  const history = Math.max(0, Math.min(cur, items.length));
  const hasCurrent = cur >= 0 && cur < items.length;

  els.queueCount.textContent = upcoming ? t("upNext", [String(upcoming)]) : "";
  els.queueEmpty.hidden = items.length > 0;
  els.clearButton.disabled = items.length - (hasCurrent ? 1 : 0) <= 0;
  els.historyButton.hidden = history === 0;
  els.historyButton.textContent = showHistory ? t("hideHistory") : t("showHistory", [String(history)]);
  els.historyButton.setAttribute("aria-expanded", String(showHistory));

  if (drag) return; // rebuilt on dragend
  const key = JSON.stringify([cur, showHistory, items.map((i) =>
    [i.id, i.title, i.url, i.thumb, i.dur, i.site, i.error, i.busy])]);
  if (key === queueKey) return;
  queueKey = key;

  const focus = focusedRow();
  const start = showHistory ? 0 : history;
  const rows = [];
  for (let i = start; i < items.length; i++) rows.push(queueRow(items[i], i, cur));
  els.queueList.replaceChildren(...rows);
  restoreFocus(focus);

  const id = hasCurrent ? items[cur].id : null;
  if (id !== currentId) {
    currentId = id;
    els.queueList.querySelector(".current")?.scrollIntoView({ block: "nearest" });
  }
}

function queueRow(item, index, cur) {
  const li = el("li", "q-item");
  li.dataset.id = String(item.id);
  li.draggable = true;
  if (index === cur) li.classList.add("current");
  else if (index < cur) li.classList.add("history");
  if (item.error) li.classList.add("failed");

  const title = itemTitle(item);
  const main = el("button", "q-main");
  main.type = "button";
  main.title = title;
  if (index === cur) main.setAttribute("aria-current", "true");

  const thumb = el("span", "thumb q-thumb");
  if (isHttpUrl(item.thumb)) {
    const img = el("img");
    img.alt = "";
    img.loading = "lazy";
    img.decoding = "async";
    img.referrerPolicy = "no-referrer";
    img.src = item.thumb;
    thumb.append(img);
  }

  const meta = el("span", "q-meta");
  const sub = el("span", "q-sub");
  if (item.busy) {
    const spin = el("span", "spinner");
    spin.setAttribute("role", "img");
    spin.setAttribute("aria-label", t("itemBusy"));
    spin.title = t("itemBusy");
    sub.append(spin);
  }
  if (item.error) {
    const mark = el("span", "error-mark");
    mark.append(icon("error"));
    mark.setAttribute("role", "img");
    mark.setAttribute("aria-label", t("itemError", [String(item.error)]));
    mark.title = String(item.error);
    sub.append(mark);
  }
  const details = [item.site, formatTime(item.dur)].filter(Boolean).join(" · ");
  sub.append(el("span", "q-details", details));
  meta.append(el("span", "q-title", title), sub);
  main.append(thumb, meta);

  const remove = iconButton("close", t("remove"), "icon-button q-remove");
  li.append(main, remove);

  main.addEventListener("click", () => {
    const player = state?.player;
    const active = player && player.item === item.id && player.state !== "IDLE";
    if (!active) command("jump", { item: item.id });
  });
  main.addEventListener("keydown", (e) => {
    if (!e.altKey || (e.key !== "ArrowUp" && e.key !== "ArrowDown")) return;
    e.preventDefault();
    const items = state?.queue?.items ?? [];
    const from = items.findIndex((it) => it.id === item.id);
    const to = from + (e.key === "ArrowUp" ? -1 : 1);
    if (from >= 0 && to >= 0 && to < items.length) command("move", { item: item.id, index: to });
  });
  remove.addEventListener("click", () => command("remove", { item: item.id }));

  li.addEventListener("dragstart", (e) => {
    drag = { id: item.id };
    li.classList.add("dragging");
    e.dataTransfer.effectAllowed = "move";
    e.dataTransfer.setData("text/plain", String(item.id));
  });
  li.addEventListener("dragend", () => {
    drag = null;
    li.classList.remove("dragging");
    clearDropMarks();
    if (state) renderQueue();
  });
  li.addEventListener("dragover", (e) => {
    if (!drag) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = "move";
    const after = dropAfter(e, li);
    clearDropMarks();
    li.classList.add(after ? "drop-after" : "drop-before");
  });
  li.addEventListener("dragleave", (e) => {
    if (!li.contains(e.relatedTarget)) li.classList.remove("drop-before", "drop-after");
  });
  li.addEventListener("drop", (e) => {
    if (!drag) return;
    e.preventDefault();
    // The queue may have changed during the drag: take both positions from the current state.
    const items = state?.queue?.items ?? [];
    const from = items.findIndex((it) => it.id === drag.id);
    const target = items.findIndex((it) => it.id === item.id);
    if (from < 0 || target < 0) return;
    const to = moveIndex(from, target, dropAfter(e, li));
    if (to !== from) command("move", { item: drag.id, index: to });
  });
  return li;
}

function dropAfter(e, li) {
  const box = li.getBoundingClientRect();
  return e.clientY > box.top + box.height / 2;
}

function clearDropMarks() {
  for (const node of els.queueList.querySelectorAll(".drop-before, .drop-after")) {
    node.classList.remove("drop-before", "drop-after");
  }
}

function focusedRow() {
  const active = document.activeElement;
  const row = active?.closest?.(".q-item");
  if (!row || !els.queueList.contains(row)) return null;
  return { id: row.dataset.id, remove: active.classList.contains("q-remove") };
}

function restoreFocus(focus) {
  if (!focus) return;
  const row = els.queueList.querySelector(`.q-item[data-id="${CSS.escape(focus.id)}"]`);
  row?.querySelector(focus.remove ? ".q-remove" : ".q-main")?.focus();
}

// ---- toasts ---------------------------------------------------------------------------------------

function showToast(toast) {
  const error = toast.level === "error";
  const box = el("div", "toast " + (error ? "error" : "info"));
  const close = iconButton("close", t("dismiss"), "icon-button toast-close");
  box.append(el("span", "toast-text", toastText(toast, (k, s) => chrome.i18n.getMessage(k, s))), close);
  let timer = null;
  const hide = () => {
    clearTimeout(timer);
    box.remove();
    if (toast.tid) send("dismiss", { tid: toast.tid });
  };
  close.addEventListener("click", hide);
  if (!error) timer = setTimeout(hide, INFO_TOAST_MS);
  els.toasts.append(box);
  while (els.toasts.children.length > MAX_TOASTS) els.toasts.firstElementChild.remove();
}

// ---- controls -------------------------------------------------------------------------------------

/** The TV's volume in percent next to the slider (the slider's value while it is dragged). */
function showVolumeValue(known = !els.volume.disabled, muted = Boolean(state?.volume?.muted)) {
  els.volumeValue.textContent = known ? `${els.volume.value}%` : "";
  els.volumeValue.classList.toggle("is-muted", known && muted);
}

function sendVolume() {
  clearTimeout(volumeTimer);
  volumeTimer = null;
  volumeSentAt = Date.now();
  command("volume", { level: Number(els.volume.value) / 100 });
}

/** Send the slider's volume now, or soon if one was just sent (a held key or a drag). */
function volumeSoon() {
  const wait = VOLUME_INTERVAL - (Date.now() - volumeSentAt);
  if (wait <= 0) sendVolume();
  else volumeTimer ??= setTimeout(sendVolume, wait);
}

/** Change the volume by some percent (a button or a key). */
function nudgeVolume(percent) {
  if (els.volume.disabled) return;
  els.volume.value = String(Math.min(100, Math.max(0, Number(els.volume.value) + percent)));
  volumeSetAt = Date.now();
  showVolumeValue();
  volumeSoon();
}

function seekBy(seconds) {
  if (els.seek.disabled || !state?.player) return;
  const from = seekTo ?? currentPosition(state.player);
  seekTo = Math.min(Math.max(0, from + seconds), Number(els.seek.max));
  state.player = { ...state.player, pos: seekTo, at: Date.now() };
  updatePosition();
  clearTimeout(seekTimer);
  seekTimer = setTimeout(() => {
    const time = seekTo;
    seekTo = null;
    command("seek", { time });
  }, SEEK_WAIT);
}

const KEY_BUTTONS = { toggle: "playButton", next: "nextButton", prev: "prevButton", mute: "muteButton" };

/** A player key (see playerKey): the same as the button or slider it stands for. */
function onPlayerKey(key) {
  if (key.cmd) {
    if (!els[KEY_BUTTONS[key.cmd]].disabled) els[KEY_BUTTONS[key.cmd]].click();
  } else if (key.seek) {
    seekBy(key.seek);
  } else if (key.volume) {
    nudgeVolume(Math.round(key.volume * 100));
  }
}

function onKeydown(e) {
  if (e.key === "Escape" && settingsOpen) {
    e.preventDefault();
    toggleSettings(false);
    return;
  }
  if (settingsOpen || els.main.hidden || e.defaultPrevented) return;
  const key = playerKey(e);
  if (!key) return;
  // Leave keys to the control that uses them: text and sliders, and Space on buttons and links.
  if (e.target.closest?.("input, select, textarea, [contenteditable]")) return;
  if (e.code === "Space" && e.target.closest?.("button, a")) return;
  if (e.repeat && key.cmd) return;
  e.preventDefault();
  onPlayerKey(key);
}

/** Show or hide the settings in place of the player. */
function toggleSettings(open = !settingsOpen) {
  settingsOpen = open;
  if (open && !els.settingsFrame.getAttribute("src")) els.settingsFrame.src = SETTINGS_URL;
  document.body.classList.toggle("settings-open", open);
  els.settingsView.hidden = !open;
  setIcon(els.optionsButton, open ? "close" : "settings");
  setLabel(els.optionsButton, open ? "closeSettings" : "openOptions");
  els.optionsButton.setAttribute("aria-expanded", String(open));
  if (open) els.settingsFrame.focus();
}

function openPanel() {
  // Chrome opens the side panel only from a user gesture: nothing may be awaited before this.
  const where = Number.isInteger(windowId) ? { windowId } : { tabId: activeTabId };
  chrome.sidePanel.open(where).then(() => window.close(), (err) => {
    showToast({ level: "error", code: "command_failed", params: { detail: err?.message || String(err) } });
  });
}

function bindControls() {
  els.optionsButton.addEventListener("click", () => toggleSettings());
  els.panelButton.addEventListener("click", openPanel);
  // The settings page asks to be closed (Esc pressed in it).
  window.addEventListener("message", (e) => {
    if (e.origin === location.origin && e.source === els.settingsFrame.contentWindow &&
        e.data?.type === "close-settings") {
      toggleSettings(false);
      els.optionsButton.focus();
    }
  });
  els.connectButton.addEventListener("click", () => send("connect"));

  els.deviceSelect.addEventListener("change", () => {
    saveSettings({ device: els.deviceSelect.value || null });
  });

  els.nowTitle.addEventListener("click", (e) => {
    e.preventDefault();
    openPage(els.nowTitle.getAttribute("href"));
  });

  els.qualitySelect.addEventListener("change", () => {
    if (qualityItem != null) {
      command("quality", { item: qualityItem, format: els.qualitySelect.value || null });
    }
  });

  els.prevButton.addEventListener("click", () => command("prev"));
  els.playButton.addEventListener("click", () => command("toggle"));
  els.nextButton.addEventListener("click", () => command("next"));
  els.stopButton.addEventListener("click", () => command("stop"));
  els.loopButton.addEventListener("click", () => command("loop", { on: !state?.loop }));
  els.volumeDown.addEventListener("click", () => nudgeVolume(-VOLUME_CLICK));
  els.volumeUp.addEventListener("click", () => nudgeVolume(VOLUME_CLICK));
  els.muteButton.addEventListener("click", () => command("mute", { muted: !state?.volume?.muted }));

  // Seek only when the user lets go; the bar keeps moving locally in between.
  els.seek.addEventListener("pointerdown", () => { seeking = true; });
  els.seek.addEventListener("input", () => {
    seeking = true;
    els.elapsed.textContent = formatTime(Number(els.seek.value));
  });
  els.seek.addEventListener("change", () => {
    seeking = false;
    const time = Number(els.seek.value);
    if (state?.player) state.player = { ...state.player, pos: time, at: Date.now() };
    command("seek", { time });
  });
  els.seek.addEventListener("pointerup", () => setTimeout(() => { seeking = false; }, 0));

  els.volume.addEventListener("pointerdown", () => { volumeHeld = true; });
  els.volume.addEventListener("input", () => {
    volumeHeld = true;
    showVolumeValue();
    volumeSoon();
  });
  els.volume.addEventListener("change", () => {
    volumeHeld = false;
    sendVolume();
  });
  els.volume.addEventListener("pointerup", () => setTimeout(() => { volumeHeld = false; }, 0));

  for (const button of els.addButtons) {
    button.addEventListener("click", async () => {
      if (!activeTab) return;
      // The page plays its video in a player from another site: Chrome asks the user (once per
      // site) to let Telecue look inside it. Chrome asks only in answer to the click itself, so
      // this comes before anything is awaited. The popup may close when Chrome asks: the worker
      // gets the command now and waits for the answer itself.
      const origins = locked?.tab === activeTabId && locked.url === activeTab.url ? locked.origins : null;
      const asked = origins ? askChrome(origins) : null;
      button.disabled = true;
      const sent = command("enqueue", {
        ...activeTab, where: button.dataset.where, tab: activeTabId, scan: true, access: origins ?? undefined,
      });
      asked?.then((granted) => {
        if (!granted) send("access", { granted: false });
      });
      await sent;
      button.disabled = false;
    });
  }

  els.historyButton.addEventListener("click", () => {
    showHistory = !showHistory;
    queueKey = "";
    renderQueue();
  });
  els.clearButton.addEventListener("click", () => command("clear"));
  els.withList.addEventListener("change", () => saveSettings({ playlist: els.withList.checked }));

  document.addEventListener("keydown", onKeydown);

  chrome.storage.onChanged.addListener((changes, area) => {
    if (area !== "local" || !changes[STORAGE_KEY]) return;
    settings = normalize(changes[STORAGE_KEY].newValue);
    els.withList.checked = settings.playlist;
    devicesKey = "";
    renderHeader();
  });
}

async function loadActiveTab() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  activeTab = tabTarget(tab);
  activeTabId = Number.isInteger(tab?.id) ? tab.id : null;
  els.listToggle.hidden = !(activeTab && youtubeList(activeTab.url));
  els.withList.checked = settings.playlist;
  for (const button of els.addButtons) {
    button.disabled = !activeTab;
    button.title = activeTab ? button.getAttribute("aria-label") ?? "" : t("tabNotCastable");
  }
  // Chrome shows the side panel a tab's address only after the user picks Telecue on that tab
  // (toolbar button, context menu, shortcut): say so instead of calling the page not castable.
  els.tabHint.hidden = !(IN_PANEL && tab && tab.url === undefined);
  inspectTab();
}

/** Ask Chrome for access to `origins`; resolves to the user's answer, false on any error. */
function askChrome(origins) {
  try {
    return chrome.permissions.request({ origins }).catch(() => false);
  } catch {
    return Promise.resolve(false);
  }
}

/** Once per page: does the active tab embed players Telecue has to ask Chrome about? */
async function inspectTab() {
  const key = activeTab ? `${activeTabId}\n${activeTab.url}` : "";
  if (key === inspected) return;
  locked = null;
  // A side panel left open after the worker stopped has no port: reconnecting only to look at a
  // page would start the host again. The next look after a command does it.
  inspected = port ? key : "";
  if (!activeTab || !port) return;
  const { tab, url } = { tab: activeTabId, url: activeTab.url };
  const result = await send("inspect", { tab, url });
  if (result.ok && result.locked && inspected === key) locked = { tab, url, origins: result.locked };
}

/** The side panel stays open while the user moves between tabs: follow the active one. */
function followActiveTab() {
  const refresh = () => loadActiveTab().catch(() => {});
  chrome.tabs.onActivated.addListener((info) => {
    if (info.windowId === windowId) refresh();
  });
  chrome.tabs.onUpdated.addListener((tabId, change, tab) => {
    if (tab.active && tab.windowId === windowId && (change.url || change.status === "complete")) refresh();
  });
  // Using Telecue on the page (context menu) lets the panel see the tab, with no event for it:
  // look again when the user comes back to the panel.
  window.addEventListener("focus", refresh);
  document.documentElement.addEventListener("pointerenter", refresh);
}

localize();
fillIcons();
els.panelButton.hidden = IN_PANEL || !chrome.sidePanel;
bindControls();
connect();
render();
chrome.windows.getCurrent().then((w) => {
  windowId = w.id;
  if (IN_PANEL) followActiveTab();
}).catch(() => {});
settings = await loadSettings();
renderHeader();
loadActiveTab();
