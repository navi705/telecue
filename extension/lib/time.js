// Pure time helpers for the player UI. No chrome.* access.

function pad(n) {
  return String(n).padStart(2, "0");
}

/** "m:ss" under an hour, "h:mm:ss" from an hour on. Empty string for unknown values. */
export function formatTime(seconds) {
  if (typeof seconds !== "number" || !Number.isFinite(seconds)) return "";
  const total = Math.floor(Math.max(0, seconds));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  return h ? `${h}:${pad(m)}:${pad(s)}` : `${m}:${pad(s)}`;
}

/**
 * The playback position right now. The host reports `pos` as measured at `at` (ms since epoch);
 * while playing the position moves on by `rate` seconds per second.
 */
export function currentPosition(player, now = Date.now()) {
  if (!player) return 0;
  let pos = Number.isFinite(player.pos) ? player.pos : 0;
  if (player.state === "PLAYING" && Number.isFinite(player.at)) {
    const rate = Number.isFinite(player.rate) ? player.rate : 1;
    pos += (Math.max(0, now - player.at) / 1000) * rate;
  }
  if (Number.isFinite(player.dur) && player.dur > 0) pos = Math.min(pos, player.dur);
  return Math.max(0, pos);
}
