// Turn toast codes into localized text. Pure: the caller passes chrome.i18n.getMessage (or a fake).

// Message key "toast_<code>" and the params it takes, in placeholder order ($1, $2, ...).
export const TOAST_PARAMS = {
  resolve_failed: ["title", "detail"],
  sign_in: ["title"],
  sign_in_failed: ["title"],
  added_playlist: ["count", "title"],
  playlist_failed: ["detail"],
  nothing_castable: ["title"],
  prepare_failed: ["title", "detail"],
  tv_not_found: [],
  taken_over: [],
  tv_retry: ["format", "detail"],
  tv_failed: ["title", "detail"],
  sb_skipped: ["category"],
  update_ready: ["version"],
  // Raised by the extension itself.
  not_http: [],
  command_failed: ["detail"],
  player_locked: ["site"],
  start_video: ["title"],
};

const LIMITS = { title: 80, detail: 160 };

export function shorten(text, max) {
  const s = String(text ?? "").replace(/\s+/g, " ").trim();
  return s.length > max ? s.slice(0, max - 1).trimEnd() + "…" : s;
}

function paramText(name, value, getMessage) {
  if (name === "category") return getMessage("sb_" + value) || String(value ?? "");
  if (name === "format" && !value) return getMessage("thisFormat") || "";
  return shorten(value, LIMITS[name] ?? 40);
}

/** Localized text of a toast {code, params}; unknown codes fall back to params.detail or the code. */
export function toastText(toast, getMessage) {
  const code = String(toast?.code ?? "");
  const params = toast?.params && typeof toast.params === "object" ? toast.params : {};
  const names = Object.hasOwn(TOAST_PARAMS, code) ? TOAST_PARAMS[code] : null;
  if (names) {
    let key = "toast_" + code;
    if (code === "added_playlist" && !params.title) key += "_untitled";
    const text = getMessage(key, names.map((n) => paramText(n, params[n], getMessage)));
    if (text) return text;
  }
  return shorten(params.detail || code, LIMITS.detail);
}
