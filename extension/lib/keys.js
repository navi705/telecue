// Keyboard helpers, pure so tests can import them.
//
// Two kinds of keys:
// - global shortcuts: the host registers them with Windows, so they work in any program while it
//   runs. Written as accelerators such as "Ctrl+Alt+Right"; the host parses the same grammar.
// - player keys: single keys that work while the Telecue popup or side panel has the focus.
//
// Keys come from KeyboardEvent.code, the physical key, so a Russian or any other layout records the
// same shortcut as an English one.

export const HOTKEY_ACTIONS = ["toggle", "next", "prev", "volume_up", "volume_down", "mute"];

export const DEFAULT_HOTKEYS = Object.freeze({
  toggle: "Alt+Shift+P",
  next: "Alt+Shift+N",
  prev: "",
  volume_up: "",
  volume_down: "",
  mute: "",
});

const MODIFIERS = ["Ctrl", "Alt", "Shift", "Win"];

const NAMED = {
  Space: "Space",
  ArrowUp: "Up",
  ArrowDown: "Down",
  ArrowLeft: "Left",
  ArrowRight: "Right",
  Home: "Home",
  End: "End",
  PageUp: "PageUp",
  PageDown: "PageDown",
  Insert: "Insert",
  Delete: "Delete",
  Comma: "Comma",
  Period: "Period",
  Minus: "Minus",
  Equal: "Equal",
};
const KEYS = new Set(Object.values(NAMED));

/** The key part of an accelerator for a KeyboardEvent.code, or null for keys we do not offer. */
export function keyName(code) {
  if (typeof code !== "string") return null;
  let m = /^Key([A-Z])$/.exec(code) || /^Digit([0-9])$/.exec(code);
  if (m) return m[1];
  m = /^F([1-9]|1[0-9]|2[0-4])$/.exec(code);
  if (m) return code;
  return NAMED[code] ?? null;
}

function isKey(name) {
  if (/^[A-Z0-9]$/.test(name) || KEYS.has(name)) return true;
  const m = /^F([1-9]|1[0-9]|2[0-4])$/.exec(name);
  return Boolean(m);
}

/** F13 to F24: no program uses them, so they may be used without a modifier. */
function isBareKey(name) {
  const m = /^F(\d+)$/.exec(name);
  return Boolean(m) && Number(m[1]) >= 13;
}

/**
 * True for a shortcut the host can register: modifiers in the order Ctrl, Alt, Shift, Win (each at
 * most once), then one key. Ctrl, Alt or Win is required, since a letter alone or with Shift is
 * typing; F13 to F24 are allowed alone.
 */
export function validAccelerator(accel) {
  if (typeof accel !== "string" || !accel) return false;
  const parts = accel.split("+");
  const key = parts.pop();
  if (!isKey(key)) return false;
  let last = -1;
  for (const mod of parts) {
    const at = MODIFIERS.indexOf(mod);
    if (at <= last) return false; // unknown, repeated or out of order
    last = at;
  }
  return isBareKey(key) || parts.some((m) => m !== "Shift");
}

/**
 * What a key press in the shortcut recorder means:
 *   {wait: true}            only modifiers so far, keep listening
 *   {accel: "Ctrl+Alt+K"}   a shortcut that can be used
 *   {invalid: "Shift+K"}    a key that cannot be a global shortcut (or null when not offered)
 */
export function recordKey(event) {
  const key = keyName(event.code);
  if (!key) {
    const modifierOnly = /^(Control|Alt|Shift|Meta|OS)(Left|Right)?$/.test(event.code ?? "");
    return modifierOnly ? { wait: true } : { invalid: null };
  }
  const mods = [];
  if (event.ctrlKey) mods.push("Ctrl");
  if (event.altKey) mods.push("Alt");
  if (event.shiftKey) mods.push("Shift");
  if (event.metaKey) mods.push("Win");
  const accel = [...mods, key].join("+");
  return validAccelerator(accel) ? { accel } : { invalid: accel };
}

/** Clean stored shortcuts: known actions only, valid or "", and no combination used twice. */
export function normalizeHotkeys(raw) {
  const src = raw && typeof raw === "object" && !Array.isArray(raw) ? raw : {};
  const out = {};
  const used = new Set();
  for (const action of HOTKEY_ACTIONS) {
    const value = action in src ? src[action] : DEFAULT_HOTKEYS[action];
    const accel = value === "" || validAccelerator(value) ? value : DEFAULT_HOTKEYS[action];
    out[action] = accel && !used.has(accel) ? accel : "";
    if (accel) used.add(accel);
  }
  return out;
}

/** Give `action` the shortcut `accel` and take it away from any other action that had it. */
export function assignHotkey(hotkeys, action, accel) {
  const out = { ...hotkeys };
  if (accel) {
    for (const other of HOTKEY_ACTIONS) if (out[other] === accel) out[other] = "";
  }
  out[action] = accel;
  return out;
}

export const SEEK_STEP = 10; // seconds
export const VOLUME_STEP = 0.05;

/**
 * The player action for a key press in the popup or side panel, or null. Plain keys only: with Ctrl,
 * Alt or Win the key belongs to Chrome (Alt+arrows also move queue items).
 *   {cmd: "toggle"} | {cmd: "next"} | {cmd: "prev"} | {cmd: "mute"}
 *   {seek: +10 | -10}   relative, in seconds
 *   {volume: +0.05 | -0.05}
 */
export function playerKey(event) {
  if (event.ctrlKey || event.altKey || event.metaKey) return null;
  switch (event.code) {
    case "Space": return { cmd: "toggle" };
    case "KeyK": return { cmd: "toggle" };
    case "ArrowRight": return { seek: SEEK_STEP };
    case "ArrowLeft": return { seek: -SEEK_STEP };
    case "ArrowUp": return { volume: VOLUME_STEP };
    case "ArrowDown": return { volume: -VOLUME_STEP };
    case "KeyN": return { cmd: "next" };
    case "KeyP": return { cmd: "prev" };
    case "KeyM": return { cmd: "mute" };
    default: return null;
  }
}
