// Finding the video on a page that yt-dlp does not know: the stream the page's own player loaded,
// or a player the page embeds from another site. scanFrame() runs inside each frame of the tab
// (chrome.scripting); pickSources() is pure and turns what the frames saw into links for the host,
// which tries them after (or, for a page no extractor knows, before) the page itself.

export const MAX_SOURCES = 6;
const PLAYER_AREA = 200 * 150; // an iframe smaller than this on screen is not a video player

// Sites whose embedded players yt-dlp opens from the player's own link: no need to look inside.
const KNOWN_PLAYERS = [
  "youtube.com", "youtube-nocookie.com", "vimeo.com", "vk.com", "vkvideo.ru", "ok.ru", "rutube.ru",
  "dailymotion.com", "twitch.tv", "streamable.com", "coub.com", "mail.ru", "soundcloud.com",
  "bilibili.com", "facebook.com", "archive.org", "wistia.com", "wistia.net", "jwplayer.com",
  "jwplatform.com", "brightcove.net", "kaltura.com",
];
// Ad networks: their videos and frames are never what the user wants on the TV.
const ADS = [
  "doubleclick.net", "googlesyndication.com", "googleadservices.com", "imasdk.googleapis.com",
  "adfox.ru", "adriver.ru", "betweendigital.com", "an.yandex.ru", "ads.yandex.ru",
];
const AD_PATH = /\/(vast|vpaid)\b/i;
const SECOND_LEVEL = new Set(["co", "com", "net", "org", "ac", "gov", "edu"]);

/**
 * Runs in a frame of the page (it must not use anything outside itself): the videos it shows, the
 * stream manifests it fetched (from the browser's resource timing, so it sees what hls.js or
 * dash.js loaded) and the iframes it embeds.
 */
export function scanFrame() {
  const http = (u) => typeof u === "string" && /^https?:\/\//i.test(u);
  // A playlist, not a piece of one: some players name the stream ".../index.m3u8/seg-1.ts".
  const manifest = (u) => {
    try {
      const path = new URL(u).pathname;
      return /\.(m3u8|mpd)$/i.test(path)
        || (/m3u8/i.test(path) && !/\.(ts|m4s|m4a|m4v|mp4|aac|vtt|key|jpe?g|png)$/i.test(path));
    } catch {
      return false;
    }
  };
  const area = (el) => {
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0 ? Math.round(r.width * r.height) : 0;
  };
  const videos = [...document.querySelectorAll("video")].slice(0, 20).map((v) => ({
    src: [v.currentSrc, v.src, ...[...v.querySelectorAll("source")].map((s) => s.src)].find(http) || null,
    area: area(v),
    playing: !v.paused && v.currentTime > 0,
  }));
  let manifests = [];
  try {
    manifests = performance.getEntriesByType("resource").map((e) => e.name).filter((u) => http(u) && manifest(u));
  } catch {
    // no resource timing in this frame
  }
  const frames = [...document.querySelectorAll("iframe")].slice(0, 50)
    .map((f) => ({ src: f.src, area: area(f) }))
    .filter((f) => http(f.src));
  return { url: location.href, videos, manifests: manifests.slice(0, 20), frames };
}

function parse(url) {
  try {
    return new URL(url);
  } catch {
    return null;
  }
}

function hostIn(url, domains) {
  const host = parse(url)?.hostname.toLowerCase() ?? "";
  return domains.some((d) => host === d || host.endsWith("." + d));
}

const isAd = (url) => hostIn(url, ADS) || AD_PATH.test(parse(url)?.pathname ?? "");
const origin = (url) => parse(url)?.origin ?? null;

/** The site a host belongs to: player.example.co.uk -> example.co.uk. */
export function siteOf(url) {
  const host = parse(url)?.hostname.toLowerCase() ?? "";
  if (/^[\d.]+$/.test(host) || host.includes(":")) return host; // an IP address
  const labels = host.split(".");
  const n = labels.length >= 3 && SECOND_LEVEL.has(labels.at(-2)) && labels.at(-1).length === 2 ? 3 : 2;
  return labels.slice(-n).join(".");
}

/** The permission pattern for a player's site, its subdomains included. */
export function accessPattern(url) {
  const site = siteOf(url);
  return /^[\d.]+$/.test(site) ? `*://${site}/*` : `*://*.${site}/*`;
}

/** The Referer the browser itself sends: the full page for its own site, only the origin elsewhere. */
function refererFor(frameUrl, url) {
  const from = parse(frameUrl);
  if (!from || !/^https?:$/.test(from.protocol)) return undefined;
  if (from.origin === origin(url)) return frameUrl.split("#")[0];
  return from.origin + "/";
}

/**
 * Turn what scanFrame() saw in each frame into what to send with the page:
 *  sources: [{url, referer?, kind}] to try, streams ("media") before players ("player"); frames
 *           playing a video come first, then the ones with the largest video.
 *  locked:  permission patterns for players from other sites Telecue could not look inside.
 *  site:    the site of the first of those, to name it to the user.
 *  hint:    what to tell the user if nothing plays: "locked" (allow the player) or "start" (start
 *           the video on the page first: its player loads the stream only then), or null.
 */
export function pickSources(frames) {
  const seen = (frames ?? []).filter((f) => f && typeof f.url === "string");
  const score = (f) => Math.max(0, ...(f.videos ?? []).map((v) => (v.area || 0) + (v.playing ? 1e9 : 0)));
  const ranked = [...seen].sort((a, b) => score(b) - score(a));
  const sources = [];
  const add = (url, referer, kind) => {
    if (!/^https?:\/\//i.test(url ?? "") || isAd(url) || sources.some((s) => s.url === url)) return;
    sources.push(referer ? { url, referer, kind } : { url, kind });
  };
  for (const f of ranked) {
    for (const url of f.manifests ?? []) add(url, refererFor(f.url, url), "media");
    for (const v of f.videos ?? []) add(v.src, refererFor(f.url, v.src), "media");
  }
  const streams = sources.length;

  const opened = new Set(seen.map((f) => origin(f.url)));
  const players = seen.flatMap((f) => (f.frames ?? [])
    .filter((p) => p.area >= PLAYER_AREA && !isAd(p.src))
    .map((p) => ({ ...p, parent: f.url })))
    .sort((a, b) => b.area - a.area);
  const locked = [];
  let site = null;
  for (const p of players.filter((p) => hostIn(p.src, KNOWN_PLAYERS))) add(p.src, refererFor(p.parent, p.src), "player");
  for (const p of players.filter((p) => !hostIn(p.src, KNOWN_PLAYERS))) {
    add(p.src, refererFor(p.parent, p.src), "player");
    if (!opened.has(origin(p.src)) && locked.length < 2) {
      const pattern = accessPattern(p.src);
      if (!locked.includes(pattern)) locked.push(pattern);
      site ??= siteOf(p.src);
    }
  }
  const hasPlayer = players.length > 0 || seen.some((f) => (f.videos ?? []).some((v) => v.area > 0));
  const hint = streams ? null : locked.length ? "locked" : hasPlayer ? "start" : null;
  return { sources: sources.slice(0, MAX_SOURCES), locked, site, hint };
}

const YOUTUBE = ["youtube.com", "youtu.be"];

/** Pages worth looking inside: not YouTube, which yt-dlp always knows. */
export function worthScanning(url) {
  return /^https?:\/\//i.test(url ?? "") && !hostIn(url, YOUTUBE);
}
