// YouTube playlists and mixes as the user sees them on the page.
//
// A mix (list=RD...) is made for each viewer: the list yt-dlp gets without the user's cookies is a
// different one. So when a YouTube watch page with a list is added, the extension reads the list
// from the page and sends the videos after the added one; the host fetches more only once those run
// out. readYoutubePanel() runs in the page; the rest is pure so tests can import it.

const VIDEO_ID = /^[A-Za-z0-9_-]{11}$/;
const LIST_ID = /^[A-Za-z0-9_-]{2,80}$/;
const YOUTUBE_HOSTS = new Set(["youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"]);
export const MAX_ENTRIES = 200;
const MAX_TITLE = 300;

/** {v, list} for a YouTube video link opened from a playlist or mix, else null. */
export function youtubeList(url) {
  let u;
  try {
    u = new URL(url);
  } catch {
    return null;
  }
  if (u.protocol !== "https:" && u.protocol !== "http:") return null;
  const host = u.hostname.toLowerCase();
  let v;
  if (host === "youtu.be") v = u.pathname.slice(1);
  else if (YOUTUBE_HOSTS.has(host) && u.pathname === "/watch") v = u.searchParams.get("v");
  else return null;
  const list = u.searchParams.get("list");
  if (!v || !VIDEO_ID.test(v) || !list || !LIST_ID.test(list) || list === "WL" || list === "LL") return null;
  return { v, list };
}

/**
 * Whether the page in a tab may be read for the list in `targetUrl`: only a YouTube watch page
 * playing that same list. Any other page could fake the panel.
 */
export function pageShowsList(tabUrl, targetUrl) {
  const want = youtubeList(targetUrl);
  if (!want) return false;
  let u;
  try {
    u = new URL(tabUrl);
  } catch {
    return false;
  }
  if (u.protocol !== "https:" || u.hostname !== "www.youtube.com") return false;
  return youtubeList(tabUrl)?.list === want.list;
}

/** "1:02:03" or "2:07" to seconds; null for anything else. */
export function parseDuration(text) {
  if (typeof text !== "string") return null;
  const m = text.trim().match(/^(\d{1,3})(?::([0-5]\d))(?::([0-5]\d))?$/);
  if (!m) return null;
  const parts = [m[1], m[2], m[3]].filter((p) => p !== undefined).map(Number);
  return parts.reduce((total, p) => total * 60 + p, 0);
}

/**
 * Turn what readYoutubePanel() found into enqueue arguments: {entries, list_title} with the videos
 * that follow `url`'s video in its list. Returns null when the page does not show that list (another
 * list, a stale panel, the video is not in it) so the host falls back to fetching it.
 */
export function pageListArgs(panel, url) {
  const want = youtubeList(url);
  if (!want || !panel || typeof panel !== "object" || !Array.isArray(panel.items)) return null;
  if (panel.list && panel.list !== want.list) return null;
  const items = panel.items.filter((it) => it && typeof it === "object" && VIDEO_ID.test(String(it.v)));
  if (items.some((it) => it.list && it.list !== want.list)) return null; // left over from another list
  const at = items.findIndex((it) => it.v === want.v);
  if (at < 0) return null;
  const seen = new Set([want.v]);
  const entries = [];
  for (const it of items.slice(at + 1)) {
    if (seen.has(it.v)) continue;
    seen.add(it.v);
    let link = `https://www.youtube.com/watch?v=${it.v}&list=${want.list}`;
    if (Number.isInteger(it.index) && it.index > 0) link += `&index=${it.index}`;
    const entry = { url: link };
    if (typeof it.title === "string" && it.title.trim()) entry.title = it.title.trim().slice(0, MAX_TITLE);
    const dur = typeof it.dur === "number" ? it.dur : parseDuration(it.dur);
    if (dur) entry.dur = dur;
    entries.push(entry);
    if (entries.length >= MAX_ENTRIES) break;
  }
  const args = { entries };
  if (typeof panel.title === "string" && panel.title.trim()) args.list_title = panel.title.trim().slice(0, MAX_TITLE);
  return args;
}

/**
 * Runs in the YouTube tab (main world, through chrome.scripting): must not use anything from this
 * module. Reads the playlist panel next to the player: first from the element's data (complete, with
 * indexes), then from the DOM if YouTube changed how elements keep their data. Returns
 * {list, title, items: [{v, title, dur, index, list}]} or null.
 */
export function readYoutubePanel() {
  const text = (t) => {
    if (typeof t === "string") return t;
    if (t && typeof t.simpleText === "string") return t.simpleText;
    if (t && Array.isArray(t.runs)) return t.runs.map((r) => (r && r.text) || "").join("");
    return null;
  };
  if (!/(^|\.)youtube\.com$/.test(location.hostname)) return null;
  const panels = [...document.querySelectorAll("ytd-playlist-panel-renderer")];
  for (const panel of panels) {
    let data = null;
    try {
      data = panel.data || (panel.__data && panel.__data.data) || (panel.polymerController && panel.polymerController.data);
    } catch {
      data = null;
    }
    const contents = data && Array.isArray(data.contents) ? data.contents : null;
    if (!contents || !contents.length) continue;
    const items = [];
    for (const c of contents) {
      const r = c && c.playlistPanelVideoRenderer;
      if (!r) continue;
      const w = (r.navigationEndpoint && r.navigationEndpoint.watchEndpoint) || {};
      items.push({ v: r.videoId, title: text(r.title), dur: text(r.lengthText),
                   index: typeof w.index === "number" ? w.index + 1 : null, list: w.playlistId || null });
    }
    if (items.length) return { list: data.playlistId || null, title: text(data.title), items };
  }
  for (const panel of panels) {
    const rows = [...panel.querySelectorAll("ytd-playlist-panel-video-renderer")];
    if (!rows.length) continue;
    const items = [];
    for (const row of rows) {
      const a = row.querySelector("a#wc-endpoint") || row.querySelector("a[href*='/watch?']");
      if (!a) continue;
      let u;
      try {
        u = new URL(a.href, location.href);
      } catch {
        continue;
      }
      const titleEl = row.querySelector("#video-title");
      const thumb = row.querySelector("ytd-thumbnail, #thumbnail");
      const time = thumb ? (thumb.textContent || "").match(/\d{1,3}(?::[0-5]\d){1,2}/) : null;
      items.push({ v: u.searchParams.get("v"),
                   title: titleEl ? (titleEl.getAttribute("title") || titleEl.textContent || "").trim() : null,
                   dur: time ? time[0] : null,
                   index: Number(u.searchParams.get("index")) || null,
                   list: u.searchParams.get("list") });
    }
    if (items.length) {
      const head = panel.querySelector("#header-description .title, .header .title, h3 .title");
      return { list: null, title: head ? (head.textContent || "").trim() : null, items };
    }
  }
  return null;
}

/**
 * Runs in a YouTube tab (main world): asks YouTube for the part of a playlist or mix around a video,
 * the same request the page makes when its mix runs out, so a signed-in user gets their own mix.
 * The sign-in proof (SAPISIDHASH, built from the page's own cookie as YouTube's script does) goes
 * only to youtube.com and never leaves the page. Returns what readYoutubePanel() returns, or null.
 * Must not use anything from this module.
 */
export async function fetchYoutubeList(videoId, playlistId, index) {
  const text = (t) => {
    if (typeof t === "string") return t;
    if (t && typeof t.simpleText === "string") return t.simpleText;
    if (t && Array.isArray(t.runs)) return t.runs.map((r) => (r && r.text) || "").join("");
    return null;
  };
  const cfg = window.ytcfg;
  if (location.hostname !== "www.youtube.com" || !cfg || typeof cfg.get !== "function") return null;
  const context = cfg.get("INNERTUBE_CONTEXT");
  if (!context || typeof context !== "object") return null;
  const headers = { "Content-Type": "application/json", "X-Origin": location.origin };
  const name = cfg.get("INNERTUBE_CONTEXT_CLIENT_NAME");
  const version = cfg.get("INNERTUBE_CONTEXT_CLIENT_VERSION");
  if (name != null) headers["X-Youtube-Client-Name"] = String(name);
  if (version != null) headers["X-Youtube-Client-Version"] = String(version);
  if (cfg.get("LOGGED_IN")) {
    headers["X-Goog-AuthUser"] = String(cfg.get("SESSION_INDEX") ?? 0);
    const pageId = cfg.get("DELEGATED_SESSION_ID");
    if (pageId) headers["X-Goog-PageId"] = String(pageId);
    const jar = {};
    for (const part of document.cookie.split(";")) {
      const i = part.indexOf("=");
      if (i > 0) jar[part.slice(0, i).trim()] = part.slice(i + 1).trim();
    }
    const ts = Math.floor(Date.now() / 1000);
    const proofs = [];
    for (const [cookie, scheme] of [["SAPISID", "SAPISIDHASH"], ["__Secure-1PAPISID", "SAPISID1PHASH"],
                                    ["__Secure-3PAPISID", "SAPISID3PHASH"]]) {
      if (!jar[cookie]) continue;
      const digest = await crypto.subtle.digest("SHA-1", new TextEncoder().encode(`${ts} ${jar[cookie]} ${location.origin}`));
      const hex = [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("");
      proofs.push(`${scheme} ${ts}_${hex}`);
    }
    if (proofs.length) headers.Authorization = proofs.join(" ");
  }
  const body = { context, videoId, playlistId };
  if (Number.isInteger(index) && index > 0) body.playlistIndex = index - 1;
  const res = await fetch("/youtubei/v1/next?prettyPrint=false", {
    method: "POST", headers, body: JSON.stringify(body), credentials: "same-origin",
  });
  if (!res.ok) return null;
  const data = await res.json();
  const list = data && data.contents && data.contents.twoColumnWatchNextResults
    && data.contents.twoColumnWatchNextResults.playlist && data.contents.twoColumnWatchNextResults.playlist.playlist;
  if (!list || !Array.isArray(list.contents)) return null;
  const items = [];
  for (const c of list.contents) {
    const r = c && c.playlistPanelVideoRenderer;
    if (!r) continue;
    const w = (r.navigationEndpoint && r.navigationEndpoint.watchEndpoint) || {};
    items.push({ v: r.videoId, title: text(r.title), dur: text(r.lengthText),
                 index: typeof w.index === "number" ? w.index + 1 : null, list: w.playlistId || null });
  }
  return { list: list.playlistId || null, title: text(list.title), items };
}

/** The index= of a watch link, or null. */
export function listIndex(url) {
  try {
    const n = Number(new URL(url).searchParams.get("index"));
    return Number.isInteger(n) && n > 0 ? n : null;
  } catch {
    return null;
  }
}
