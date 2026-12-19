// One native messaging port to the Telecue host, with numbered requests and timeouts.
// The port is passed in (openPort), so this module has no chrome.* access and tests can fake it.

export const HOST_NAME = "com.telecue.host";

const ENQUEUE_TIMEOUT = 20000;
const DEFAULT_TIMEOUT = 10000;

export function timeoutFor(cmd) {
  return cmd === "enqueue" ? ENQUEUE_TIMEOUT : DEFAULT_TIMEOUT;
}

/**
 * Why the port closed, from chrome.runtime.lastError.message:
 * "missing" (not installed or not allowed for this extension), "exited" (the host quit, which is
 * normal after it has been idle) or "failed" (it could not start or broke the protocol).
 */
export function classifyDisconnect(message) {
  const text = String(message ?? "").toLowerCase();
  if (!text || text.includes("has exited")) return "exited";
  if (text.includes("not found") || text.includes("forbidden")) return "missing";
  return "failed";
}

export class HostError extends Error {
  constructor(message, status = null) {
    super(message);
    this.name = "HostError";
    this.status = status;
  }
}

export class HostLink {
  /**
   * @param {object} o
   * @param {() => object} o.openPort       returns a Port (chrome.runtime.connectNative)
   * @param {() => string|undefined} o.lastError  chrome.runtime.lastError?.message
   * @param {(msg: object) => void} o.onPush      host messages that are not results (state, toast)
   * @param {(status: string, error: string|null) => void} o.onStatus
   * @param {(cmd: string) => number} [o.timeout]
   */
  constructor({ openPort, lastError, onPush, onStatus, timeout = timeoutFor }) {
    this._openPort = openPort;
    this._lastError = lastError;
    this._onPush = onPush;
    this._onStatus = onStatus;
    this._timeout = timeout;
    this._port = null;
    this._ready = null; // promise of the hello result while connecting or connected
    this._pending = new Map();
    this._seq = 0;
    this.status = "idle"; // idle | connecting | ready | exited | missing | failed
    this.error = null;
  }

  get connected() {
    return this._port !== null;
  }

  /** Connect if needed. Resolves with the hello result ({state, version}). */
  connect(settings) {
    if (this._ready) return this._ready;
    let port;
    try {
      port = this._openPort();
    } catch (e) {
      this._setStatus("failed", e.message);
      return Promise.reject(new HostError(e.message, "failed"));
    }
    this._port = port;
    this._setStatus("connecting");
    port.onMessage.addListener((msg) => this._onMessage(port, msg));
    port.onDisconnect.addListener(() => this._onDisconnect(port));
    const ready = this._send("hello", { settings }).then(
      (result) => {
        if (this._port === port) this._setStatus("ready");
        return result;
      },
      (err) => {
        if (this._port === port) this.disconnect(err.status || "failed", err.message);
        throw err;
      },
    );
    this._ready = ready;
    return ready;
  }

  /** Send a command; resolves with the result message, rejects with HostError. */
  request(cmd, args = {}) {
    if (!this._port) return Promise.reject(new HostError("not connected", this.status));
    return this._send(cmd, args);
  }

  /** Close the port ourselves (Chrome sends no onDisconnect for that). */
  disconnect(status = "idle", error = null) {
    const port = this._port;
    if (!port) return;
    this._closed(error || "disconnected", status, error);
    try {
      port.disconnect();
    } catch {
      // already gone
    }
  }

  _send(cmd, args) {
    const id = ++this._seq;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this._pending.delete(id);
        reject(new HostError(`no answer to "${cmd}"`));
      }, this._timeout(cmd));
      this._pending.set(id, { resolve, reject, timer });
      try {
        this._port.postMessage({ ...args, id, cmd });
      } catch (e) {
        clearTimeout(timer);
        this._pending.delete(id);
        reject(new HostError(e.message, this.status));
      }
    });
  }

  _onMessage(port, msg) {
    if (port !== this._port || !msg || typeof msg !== "object") return;
    if (msg.type !== "result") {
      this._onPush(msg);
      return;
    }
    const waiter = this._pending.get(msg.id);
    if (!waiter) return; // timed out earlier
    this._pending.delete(msg.id);
    clearTimeout(waiter.timer);
    if (msg.ok) waiter.resolve(msg);
    else waiter.reject(new HostError(String(msg.error || "failed")));
  }

  _onDisconnect(port) {
    if (port !== this._port) return;
    const message = this._lastError() || null;
    let status = classifyDisconnect(message);
    // Quitting before the hello answer is a failed start (broken install), not a normal exit.
    if (status === "exited" && this.status === "connecting") status = "failed";
    this._closed(message || "host exited", status,
      status === "exited" ? null : message || "host quit during startup");
  }

  _closed(reason, status, error) {
    this._port = null;
    this._ready = null;
    for (const { reject, timer } of this._pending.values()) {
      clearTimeout(timer);
      reject(new HostError(reason, status));
    }
    this._pending.clear();
    this._setStatus(status, error);
  }

  _setStatus(status, error = null) {
    this.status = status;
    this.error = error;
    this._onStatus(status, error);
  }
}
