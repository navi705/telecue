// Telecue service worker: the bridge between Chrome (context menu, keyboard shortcuts, popup,
// side panel, options page) and the native host, which owns the queue and the playback.
//
// The native port is opened lazily (popup or options page opened, menu click, shortcut) and is not
// reopened after it closes: the host quits by itself when idle, and the open port is what keeps this
// worker alive, so when the port is gone the queue is gone too.

import { HOST_NAME, HostLink } from "./lib/host.js";
import { pickSources, scanFrame, worthScanning } from "./lib/pagescan.js";
import { upcomingCount } from "./lib/queue.js";
import { STORAGE_KEY, loadSettings, migrateSettings, normalize, saveSettings } from "./lib/settings.js";
import { toastText } from "./lib/toasts.js";
import { chooseTarget, tabTarget } from "./lib/urls.js";
import {
  fetchYoutubeList, listIndex, pageListArgs, pageShowsList, readYoutubePanel, youtubeList,
} from "./lib/youtube.js";

const MENU_PARENT = "telecue";
const MENU_ITEMS = [
  { id: "play-now", where: "now", title: "menuPlayNow" },
  { id: "play-next", where: "next", title: "menuPlayNext" },
  { id: "add-end", where: "end", title: "menuAddEnd" },
];
const MENU_CONTEXTS = ["page", "link", "video", "audio", "frame"];
const MENU_PANEL = "open-panel";

// Commands pages may send through to the host. "hello" and "settings" belong to this worker.
const HOST_COMMANDS = new Set([
  "state", "devices", "enqueue", "play", "pause", "toggle", "stop", "next", "prev", "seek",
  "jump", "remove", "move", "clear", "volume", "mute", "quality", "loop",
]);

const MAX_TOASTS = 5;
const INFO_TOAST_TTL = 2 * 60 * 1000;
const ACCESS_WAIT = 60 * 1000; // how long a look inside a page waits for the user to answer Chrome
const MAX_HINTS = 50;
const BADGE_COLOR = "#3b5bdb";
const ERROR_COLOR = "#d93025";

const msg = (key, substitutions) => chrome.i18n.getMessage(key, substitutions);

let state = null; // the last state message from the host
let hostVersion = null;
let toasts = []; // recent toasts: {tid, at, level, code, params}
let toastSeq = 0;
let errorMark = null; // set while the badge shows "!": {item, text}
let lastBadge = "";
const pages = new Set(); // ports of open popup, side panel and options pages
const listTabs = new Map(); // YouTube list id -> the tab it was added from
// Tab id -> {url, origins, site}: players from other sites that the page in the tab embeds and
// Telecue could not look inside. Pressing Now there asks Chrome for access to them.
const lockedTabs = new Map();
const pageHints = new Map(); // host item id -> {hint, site, title}: what to say if it finds no video
const accessWaits = new Set(); // callbacks of looks waiting for the user's answer to Chrome
const migrated = migrateSettings().catch((e) => console.warn("settings migration failed", e));

const host = new HostLink({
  openPort: () => chrome.runtime.connectNative(HOST_NAME),
  lastError: () => chrome.runtime.lastError?.message,
  onPush: onHostMessage,
  onStatus: onHostStatus,
});

// ---- host -----------------------------------------------------------------------------------------

let appliedHello = null;

async function ensureHost() {
  if (host.status === "ready") return;
  await migrated;
  const hello = await host.connect(await loadSettings());
  // Callers that waited on the same connection get the same hello; applying its state again
  // later would undo pushes that arrived since.
  if (hello === appliedHello) return;
  appliedHello = hello;
  hostVersion = typeof hello.version === "string" ? hello.version : hostVersion;
  if (hello.state) onHostMessage(hello.state);
  broadcast({ type: "status", ...statusInfo() });
}

async function hostRequest(cmd, args = {}) {
  await ensureHost();
  return host.request(cmd, args);
}

function statusInfo() {
  return { status: host.status, error: host.error, version: hostVersion };
}

function onHostStatus() {
  if (!host.connected) {
    state = null;
    updateBadge();
    broadcast({ type: "state", state: null });
  }
  broadcast({ type: "status", ...statusInfo() });
}

function onHostMessage(message) {
  if (message.type === "state") {
    state = message;
    const player = message.player;
    if (errorMark && player?.state === "PLAYING" && !player.external && player.item !== errorMark.item) {
      errorMark = null; // something played fine since the error
    }
    updateBadge();
    broadcast({ type: "state", state });
  } else if (message.type === "toast") {
    const toast = explainFailure(message);
    addToast(toast.level, toast.code, toast.params);
  } else if (message.type === "more_wanted") {
    pageMore(message.rid, message.url);
  } else if (message.type === "cookies_wanted") {
    sendCookies(message.rid);
  }
}

// ---- toasts and badge -----------------------------------------------------------------------------

function addToast(level, code, params = {}) {
  const toast = {
    tid: ++toastSeq,
    at: Date.now(),
    level: level === "error" ? "error" : "info",
    code: String(code ?? ""),
    params: params && typeof params === "object" ? params : {},
  };
  toasts = [...toasts, toast].slice(-MAX_TOASTS);
  const popupOpen = [...pages].some((p) => p.name === "popup");
  if (toast.level === "error" && !popupOpen) {
    markError(toastText(toast, msg));
  }
  broadcast({ type: "toast", toast }, "popup");
}

/**
 * A page Telecue looked inside and still found no video gets a toast that says what to do: allow
 * the player it embeds from another site, or start the video so its player loads the stream.
 */
function explainFailure(toast) {
  const params = toast.params ?? {};
  const hint = toast.code === "resolve_failed" && params.no_video ? pageHints.get(params.item) : null;
  if (!hint) return toast;
  return hint.hint === "locked"
    ? { ...toast, code: "player_locked", params: { site: hint.site } }
    : { ...toast, code: "start_video", params: { title: hint.title } };
}

function markError(text) {
  const player = state?.player;
  errorMark = { item: player && !player.external ? player.item : null, text };
  updateBadge();
}

function updateBadge() {
  const count = state ? upcomingCount(state.queue) : 0;
  const text = errorMark ? "!" : count > 99 ? "99+" : count ? String(count) : "";
  const title = errorMark ? `${msg("extName")}: ${errorMark.text}` : msg("extName");
  const key = `${text}\n${title}`;
  if (key === lastBadge) return;
  lastBadge = key;
  chrome.action.setBadgeText({ text });
  chrome.action.setBadgeBackgroundColor({ color: errorMark ? ERROR_COLOR : BADGE_COLOR });
  chrome.action.setBadgeTextColor({ color: "#ffffff" });
  chrome.action.setTitle({ title });
}

function reportFailure(err) {
  if (err?.status === "missing" || err?.status === "failed") {
    // The popup explains these in full; the badge only points there.
    markError(msg(err.status === "missing" ? "hostMissing" : "hostFailed"));
    return;
  }
  addToast("error", "command_failed", { detail: err?.message || String(err) });
}

// ---- adding things to the queue -------------------------------------------------------------------

/**
 * Arguments for "enqueue". A YouTube video opened from a playlist or mix brings the videos after it
 * as the page in tab `tabId` shows them (a mix differs for each viewer, and the host only sees the
 * anonymous one); with the "playlist" setting off it comes alone. Reading the page needs activeTab,
 * which the popup, the context menu and the shortcut all grant.
 */
async function enqueueArgs(target, where, tabId) {
  const args = { ...target, where };
  if (!youtubeList(target.url)) return args;
  if (!(await loadSettings()).playlist) return { ...args, single: true };
  if (!Number.isInteger(tabId) || tabId < 0) return args;
  try {
    const tab = await chrome.tabs.get(tabId);
    if (!pageShowsList(tab?.url, target.url)) return args;
    const [res] = await chrome.scripting.executeScript({
      target: { tabId }, world: "MAIN", func: readYoutubePanel,
    });
    const extra = pageListArgs(res?.result, target.url);
    if (extra) {
      listTabs.set(youtubeList(target.url).list, tabId);
      return { ...args, ...extra };
    }
  } catch (err) {
    console.warn("Telecue: could not read the playlist on the page:", err?.message || err);
  }
  return args; // the host fetches the list itself
}

/** YouTube tabs to ask for more of a list: the one it was added from first. */
async function youtubeTabs(list) {
  const tabs = (await chrome.tabs.query({ url: "https://www.youtube.com/*" })).filter((t) => !t.discarded);
  const first = listTabs.get(list);
  tabs.sort((a, b) => (b.id === first) - (a.id === first));
  return tabs.slice(0, 3).map((t) => t.id);
}

/**
 * The host wants the part of a personal mix (or playlist) after the video in `url`. Ask YouTube
 * from an open YouTube tab, so it comes from the user's own mix; answer null when there is no such
 * tab or nothing came back, and the host fetches it without the user (an anonymous mix).
 */
async function pageMore(rid, url) {
  const want = typeof url === "string" ? youtubeList(url) : null;
  let found = null;
  if (want) {
    for (const tabId of await youtubeTabs(want.list).catch(() => [])) {
      try {
        const [res] = await chrome.scripting.executeScript({
          target: { tabId }, world: "MAIN", func: fetchYoutubeList, args: [want.v, want.list, listIndex(url)],
        });
        found = pageListArgs(res?.result, url);
      } catch (err) {
        console.warn("Telecue: could not ask YouTube for more of the list:", err?.message || err);
      }
      if (found?.entries.length) break;
    }
  }
  hostRequest("more_found", { rid, entries: found?.entries?.length ? found.entries : null })
    .catch((err) => console.warn("Telecue: more_found not sent:", err?.message || err));
}

/**
 * YouTube wants a signed-in viewer, and the user turned on "Use my YouTube sign-in": give the host
 * the cookies Chrome would send to www.youtube.com, for this one lookup. Null without the setting,
 * the permission or the cookies; the host then says so.
 */
async function sendCookies(rid) {
  let cookies = null;
  try {
    if ((await loadSettings()).youtube_login) {
      if (await chrome.permissions.contains({ permissions: ["cookies"] })) {
        cookies = (await chrome.cookies.getAll({ url: "https://www.youtube.com/" }))
          .map(({ domain, path, name, value }) => ({ domain, path, name, value }));
      } else {
        await saveSettings({ youtube_login: false }); // the user said no to Chrome, or took it back
      }
    }
  } catch (err) {
    console.warn("Telecue: could not read the YouTube sign-in:", err?.message || err);
  }
  hostRequest("cookies_found", { rid, cookies })
    .catch((err) => console.warn("Telecue: cookies_found not sent:", err?.message || err));
}

// ---- looking inside a page ------------------------------------------------------------------------

/**
 * What the page in tab `tabId` shows inside it: the streams its players loaded, the players it
 * embeds. Every frame Telecue may enter is read; frames from other sites stay closed until the user
 * allows them. Null when the tab moved on from `url` or cannot be read at all.
 */
async function scanPage(tabId, url) {
  try {
    if ((await chrome.tabs.get(tabId))?.url !== url) return null;
  } catch {
    return null;
  }
  let results = null;
  for (const target of [{ tabId, allFrames: true }, { tabId }]) {
    try {
      results = await chrome.scripting.executeScript({ target, func: scanFrame });
      break;
    } catch (err) {
      console.warn("Telecue: could not look inside the page:", err?.message || err);
    }
  }
  if (!results) return null;
  const found = pickSources(results.map((r) => r?.result));
  const before = lockedTabs.get(tabId);
  if (found.locked.length) lockedTabs.set(tabId, { url, origins: found.locked, site: found.site });
  else lockedTabs.delete(tabId);
  if (JSON.stringify(before ?? null) !== JSON.stringify(lockedTabs.get(tabId) ?? null)) {
    broadcast({ type: "locked", tab: tabId, url, origins: found.locked.length ? found.locked : null }, "popup");
  }
  return found;
}

/**
 * Ask Chrome for access to the players an earlier look found locked on the page in tab `tabId`.
 * Chrome asks the user only in answer to a click or a key: call this before anything is awaited.
 * Null when there is nothing to ask.
 */
function askAccess(tabId, url) {
  const locked = lockedTabs.get(tabId);
  if (!locked || locked.url !== url) return null;
  try {
    return chrome.permissions.request({ origins: locked.origins }).catch(() => false);
  } catch {
    return null;
  }
}

/**
 * Wait for the user to answer Chrome about `origins` (asked from the popup, which may close when
 * Chrome asks): true once access is there, false when the popup reports a no or the wait runs out.
 */
function waitAccess(origins) {
  return new Promise((resolve) => {
    let timer = null;
    const onAdded = () => {
      chrome.permissions.contains({ origins }).then((ok) => ok && done(true), () => {});
    };
    const done = (granted) => {
      if (!accessWaits.delete(done)) return;
      clearTimeout(timer);
      chrome.permissions.onAdded.removeListener(onAdded);
      resolve(granted);
    };
    accessWaits.add(done);
    timer = setTimeout(() => done(false), ACCESS_WAIT);
    chrome.permissions.onAdded.addListener(onAdded);
    onAdded();
  });
}

function rememberHint(item, hint) {
  pageHints.set(item, hint);
  for (const key of pageHints.keys()) {
    if (pageHints.size <= MAX_HINTS) break;
    pageHints.delete(key);
  }
}

/**
 * Add `target` to the queue. With `page` (the address of the page in tab `tabId`, when the target
 * is that page or a frame in it) the links found inside the page go along, for the host to try when
 * the target alone does not open: what its own player streams, the players it embeds. `access` is
 * a promise of the user's answer to Chrome about locked players, awaited first so the look reaches
 * inside them too.
 */
async function addToQueue(target, where, tabId, { page = null, access = null } = {}) {
  let args = await enqueueArgs(target, where, tabId);
  let hint = null;
  if (page && Number.isInteger(tabId) && worthScanning(page) && worthScanning(target.url)) {
    if (access) await access;
    const found = await scanPage(tabId, page);
    if (found?.sources.length) args = { ...args, alts: found.sources };
    if (found?.hint) hint = { hint: found.hint, site: found.site, title: target.title || target.url };
  }
  const reply = await hostRequest("enqueue", args);
  if (hint && reply?.item != null) rememberHint(reply.item, hint);
  return reply;
}

async function enqueue(target, where, tabId, options) {
  try {
    await addToQueue(target, where, tabId, options);
  } catch (err) {
    reportFailure(err);
  }
}

async function run(cmd) {
  try {
    await hostRequest(cmd);
  } catch (err) {
    reportFailure(err);
  }
}

async function addTab(tab) {
  const access = askAccess(tab?.id, tab?.url);
  if (!tab?.url) {
    [tab] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
  }
  const target = tabTarget(tab);
  if (target) enqueue(target, "end", tab.id, { page: target.url, access });
  else addToast("error", "not_http");
}

function createMenus() {
  chrome.contextMenus.removeAll(() => {
    const done = () => void chrome.runtime.lastError;
    const add = (props) => chrome.contextMenus.create({ parentId: MENU_PARENT, contexts: MENU_CONTEXTS, ...props }, done);
    chrome.contextMenus.create(
      { id: MENU_PARENT, title: msg("extName"), contexts: MENU_CONTEXTS }, done);
    for (const item of MENU_ITEMS) add({ id: item.id, title: msg(item.title) });
    add({ id: "separator", type: "separator" });
    add({ id: MENU_PANEL, title: msg("menuOpenPanel") });
  });
}

/**
 * Open the player in the side panel of the window. Chrome allows this only in answer to a user
 * gesture, so it must run before anything is awaited in the handler that calls it.
 */
function openPanel(tab) {
  if (!Number.isInteger(tab?.windowId)) return;
  chrome.sidePanel.open({ windowId: tab.windowId })
    .catch((err) => console.warn("Telecue: could not open the side panel:", err?.message || err));
}

/** The toolbar button opens either the popup or the side panel, as the "toolbar" setting says. */
function applyToolbar(settings) {
  const panel = settings.toolbar === "panel";
  chrome.action.setPopup({ popup: panel ? "" : "popup.html" });
  chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: panel })
    .catch((err) => console.warn("Telecue: could not set the side panel behavior:", err?.message || err));
}

chrome.runtime.onInstalled.addListener(createMenus);
chrome.runtime.onStartup.addListener(createMenus);

chrome.contextMenus.onClicked.addListener((info, tab) => {
  if (info.menuItemId === MENU_PANEL) {
    openPanel(tab);
    return;
  }
  const item = MENU_ITEMS.find((m) => m.id === info.menuItemId);
  if (!item) return;
  const target = chooseTarget(info, tab);
  // The page itself (or the frame clicked in it) is looked inside; a link or a file is not.
  const page = target && (target.url === info.pageUrl || target.url === info.frameUrl) ? info.pageUrl : null;
  const access = page ? askAccess(tab?.id, page) : null;
  if (target) enqueue(target, item.where, tab?.id, { page, access });
  else addToast("error", "not_http");
});

chrome.tabs.onRemoved.addListener((tabId) => lockedTabs.delete(tabId));
chrome.permissions.onRemoved.addListener(() => lockedTabs.clear());

chrome.commands.onCommand.addListener((command, tab) => {
  if (command === "toggle-play") run("toggle");
  else if (command === "next-item") run("next");
  else if (command === "add-tab-end") addTab(tab);
  else if (command === "open-panel") openPanel(tab);
});

// ---- popup, side panel and options pages ----------------------------------------------------------

function post(port, message) {
  try {
    port.postMessage(message);
  } catch {
    pages.delete(port);
  }
}

function broadcast(message, name = null) {
  for (const port of pages) {
    if (!name || port.name === name) post(port, message);
  }
}

async function pageCommand(cmd, args) {
  if (cmd === "connect") {
    await ensureHost();
    return {};
  }
  if (cmd === "dismiss") {
    toasts = toasts.filter((t) => t.tid !== args.tid);
    return {};
  }
  if (cmd === "inspect") { // the popup opened on a tab: are there players to ask Chrome about?
    if (!Number.isInteger(args.tab) || !worthScanning(args.url)) return { locked: null };
    const found = await scanPage(args.tab, args.url);
    const locked = found ? found.locked : lockedTabs.get(args.tab)?.url === args.url ? lockedTabs.get(args.tab).origins : [];
    return { locked: locked.length ? locked : null };
  }
  if (cmd === "access") { // the user said no to Chrome in the popup
    for (const done of [...accessWaits]) done(false);
    return {};
  }
  if (!HOST_COMMANDS.has(cmd)) throw new Error(`unknown command ${cmd}`);
  if (cmd === "enqueue") {
    const { tab, where, scan, access, ...target } = args;
    const origins = Array.isArray(access) && access.every((o) => typeof o === "string") ? access : null;
    // Set up before anything is awaited: the popup's "no" may come right behind this message.
    const options = { page: scan === true ? target.url : null, access: origins?.length ? waitAccess(origins) : null };
    const { type: _type, id: _id, ok: _ok, ...extra } = await addToQueue(target, where, tab, options);
    return extra;
  }
  const { type: _type, id: _id, ok: _ok, ...extra } = await hostRequest(cmd, args);
  return extra;
}

async function onPageMessage(port, message) {
  if (!message || typeof message !== "object") return;
  const { rid, cmd, ...args } = message;
  let reply;
  try {
    reply = { ok: true, ...(await pageCommand(String(cmd), args)) };
  } catch (err) {
    reply = { ok: false, error: err?.message || String(err), status: err?.status ?? null };
  }
  if (rid != null) post(port, { ...reply, type: "result", rid });
}

chrome.runtime.onConnect.addListener((port) => {
  if (port.sender?.id !== chrome.runtime.id || !["popup", "options"].includes(port.name)) return;
  pages.add(port);
  port.onDisconnect.addListener(() => pages.delete(port));
  port.onMessage.addListener((message) => onPageMessage(port, message));

  if (port.name === "popup") { // the popup or the side panel: both show the toasts
    errorMark = null;
    updateBadge();
    const now = Date.now();
    toasts = toasts.filter((t) => t.level === "error" || now - t.at < INFO_TOAST_TTL);
  }
  post(port, { type: "status", ...statusInfo() });
  if (state) post(port, { type: "state", state });
  if (port.name === "popup") post(port, { type: "toasts", toasts });
  ensureHost().catch(() => {}); // the status message tells the page what went wrong
});

// ---- settings -------------------------------------------------------------------------------------

chrome.storage.onChanged.addListener((changes, area) => {
  if (area !== "local" || !changes[STORAGE_KEY]) return;
  const settings = normalize(changes[STORAGE_KEY].newValue);
  applyToolbar(settings);
  if (!host.connected) return;
  hostRequest("settings", { settings }).catch((err) => console.warn("Telecue: settings not sent:", err));
});

migrated.then(loadSettings).then(applyToolbar)
  .catch((err) => console.warn("Telecue: toolbar setting not applied:", err?.message || err));

// A fresh worker has no host and so no queue: clear what an earlier run left on the badge.
updateBadge();
