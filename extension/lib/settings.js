// User settings. The extension owns them (chrome.storage.local, key "settings") and sends the whole
// object to the host in "hello" and whenever it changes. normalize() is pure so tests can import it.

import { DEFAULT_HOTKEYS, normalizeHotkeys } from "./keys.js";

export const STORAGE_KEY = "settings";
const MIGRATIONS_KEY = "migrations";

export const CODECS = ["av1", "vp9", "h264"];
export const HEIGHTS = [2160, 1440, 1080, 720, 480];
export const FPS = [60, 30];
export const AUDIO = ["opus", "aac"];
export const SB_CATEGORIES = [
  "sponsor", "selfpromo", "interaction", "intro", "outro", "preview", "music_offtopic", "filler",
];
export const MAX_IDLE_MINUTES = 1440;
export const TOOLBAR = ["popup", "panel"]; // what the toolbar button opens

export const DEFAULTS = Object.freeze({
  device: null,
  codecs: ["av1", "vp9", "h264"],
  max_height: 2160,
  max_fps: 60,
  hdr: false,
  audio: "opus",
  sponsorblock: true,
  sb_categories: ["sponsor", "selfpromo", "interaction"],
  idle_minutes: 15,
  youtube_login: false, // when YouTube asks for a sign-in, let the host use the one in Chrome
  auto_update: true,
  playlist: true, // with a YouTube video opened from a playlist or mix, also queue what follows it
  hotkeys: DEFAULT_HOTKEYS, // global shortcuts the host registers (Windows), action -> "Ctrl+Alt+K"
  media_keys: false, // the keyboard's play/pause, next and previous keys, also through the host
  toolbar: "popup",
});

function pick(value, allowed, fallback) {
  return allowed.includes(value) ? value : fallback;
}

function bool(value, fallback) {
  return typeof value === "boolean" ? value : fallback;
}

function subset(value, allowed) {
  if (!Array.isArray(value)) return null;
  return [...new Set(value.filter((v) => allowed.includes(v)))];
}

/** Return a complete, valid settings object built from whatever was stored. */
export function normalize(raw) {
  const s = raw && typeof raw === "object" ? raw : {};
  const codecs = subset(s.codecs, CODECS);
  const categories = subset(s.sb_categories, SB_CATEGORIES);
  const idle = Number.isInteger(s.idle_minutes) ? s.idle_minutes : DEFAULTS.idle_minutes;
  return {
    device: typeof s.device === "string" && s.device ? s.device : null,
    codecs: codecs && codecs.length ? codecs : [...DEFAULTS.codecs],
    max_height: pick(s.max_height, HEIGHTS, DEFAULTS.max_height),
    max_fps: pick(s.max_fps, FPS, DEFAULTS.max_fps),
    hdr: bool(s.hdr, DEFAULTS.hdr),
    audio: pick(s.audio, AUDIO, DEFAULTS.audio),
    sponsorblock: bool(s.sponsorblock, DEFAULTS.sponsorblock),
    sb_categories: categories ?? [...DEFAULTS.sb_categories],
    idle_minutes: Math.min(MAX_IDLE_MINUTES, Math.max(0, idle)),
    youtube_login: bool(s.youtube_login, DEFAULTS.youtube_login),
    auto_update: bool(s.auto_update, DEFAULTS.auto_update),
    playlist: bool(s.playlist, DEFAULTS.playlist),
    hotkeys: normalizeHotkeys(s.hotkeys),
    media_keys: bool(s.media_keys, DEFAULTS.media_keys),
    toolbar: pick(s.toolbar, TOOLBAR, DEFAULTS.toolbar),
  };
}

export async function loadSettings() {
  const stored = await chrome.storage.local.get(STORAGE_KEY);
  return normalize(stored[STORAGE_KEY]);
}

/**
 * One-time changes to stored settings. "audio_opus": early builds stored AAC as the default;
 * Opus sounds better at the same bitrate and the TVs we know play it, so move those users over.
 */
export async function migrateSettings() {
  const got = await chrome.storage.local.get([MIGRATIONS_KEY, STORAGE_KEY]);
  const done = Array.isArray(got[MIGRATIONS_KEY]) ? got[MIGRATIONS_KEY] : [];
  if (done.includes("audio_opus")) return;
  const stored = got[STORAGE_KEY];
  if (stored && typeof stored === "object" && stored.audio === "aac") {
    await chrome.storage.local.set({ [STORAGE_KEY]: { ...stored, audio: "opus" } });
  }
  await chrome.storage.local.set({ [MIGRATIONS_KEY]: [...done, "audio_opus"] });
}

/** Merge a partial change into the stored settings and save. Returns the new settings. */
export async function saveSettings(patch) {
  const next = normalize({ ...(await loadSettings()), ...patch });
  await chrome.storage.local.set({ [STORAGE_KEY]: next });
  return next;
}
