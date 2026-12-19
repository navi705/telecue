import assert from "node:assert/strict";
import { test } from "node:test";

import { HostLink, classifyDisconnect, timeoutFor } from "../lib/host.js";

// A stand-in for the Port that chrome.runtime.connectNative returns.
function fakePort() {
  const onMessage = [];
  const onDisconnect = [];
  return {
    sent: [],
    dead: false,
    postMessage(message) {
      if (this.dead) throw new Error("Attempting to use a disconnected port object");
      this.sent.push(message);
    },
    disconnect() {
      this.dead = true;
    },
    onMessage: { addListener: (fn) => onMessage.push(fn) },
    onDisconnect: { addListener: (fn) => onDisconnect.push(fn) },
    reply(message) {
      for (const fn of onMessage) fn(message);
    },
    drop() {
      this.dead = true;
      for (const fn of onDisconnect) fn(this);
    },
  };
}

function setup({ timeout } = {}) {
  const ports = [];
  const pushes = [];
  const statuses = [];
  let lastError;
  const link = new HostLink({
    openPort: () => {
      const port = fakePort();
      ports.push(port);
      return port;
    },
    lastError: () => lastError,
    onPush: (m) => pushes.push(m),
    onStatus: (s, e) => statuses.push([s, e]),
    ...(timeout ? { timeout } : {}),
  });
  return { link, ports, pushes, statuses, setLastError: (e) => { lastError = e; } };
}

test("hello goes first and connect resolves with its result", async () => {
  const { link, ports, statuses } = setup();
  const settings = { device: null };
  const ready = link.connect(settings);
  const port = ports[0];
  assert.deepEqual(port.sent[0], { settings, id: 1, cmd: "hello" });
  assert.equal(link.status, "connecting");
  port.reply({ type: "result", id: 1, ok: true, state: { type: "state" }, version: "0.1.0" });
  const result = await ready;
  assert.equal(result.version, "0.1.0");
  assert.equal(link.status, "ready");
  assert.deepEqual(statuses.map((s) => s[0]), ["connecting", "ready"]);
  assert.equal(link.connect(settings), link.connect(settings), "one connection at a time");
  assert.equal(ports.length, 1);
});

test("requests are matched by id; errors reject", async () => {
  const { link, ports } = setup();
  const ready = link.connect({});
  const port = ports[0];
  port.reply({ type: "result", id: 1, ok: true, state: null });
  await ready;

  const a = link.request("enqueue", { url: "https://x", where: "end" });
  const b = link.request("seek", { time: 5 });
  assert.deepEqual(port.sent[1], { url: "https://x", where: "end", id: 2, cmd: "enqueue" });
  port.reply({ type: "result", id: 3, ok: false, error: "time must be a number" });
  port.reply({ type: "result", id: 2, ok: true, item: 7 });
  assert.equal((await a).item, 7);
  await assert.rejects(b, { name: "HostError", message: "time must be a number" });
});

test("args cannot override id or cmd", async () => {
  const { link, ports } = setup();
  link.connect({}).catch(() => {});
  link.request("play", { id: 999, cmd: "stop" }).catch(() => {});
  assert.deepEqual(ports[0].sent[1], { id: 2, cmd: "play" });
  ports[0].drop();
});

test("pushed messages go to onPush", async () => {
  const { link, ports, pushes } = setup();
  link.connect({}).catch(() => {});
  ports[0].reply({ type: "state", queue: { cur: -1, items: [] } });
  ports[0].reply({ type: "toast", level: "info", code: "taken_over", params: {} });
  assert.deepEqual(pushes.map((m) => m.type), ["state", "toast"]);
  ports[0].drop();
});

test("a missing host rejects everything and reports 'missing'", async () => {
  const { link, ports, setLastError } = setup();
  const ready = link.connect({});
  setLastError("Specified native messaging host not found.");
  ports[0].drop();
  await assert.rejects(ready, { status: "missing" });
  assert.equal(link.status, "missing");
  assert.equal(link.error, "Specified native messaging host not found.");
  assert.equal(link.connected, false);
  await assert.rejects(link.request("play"), { message: "not connected" });
});

test("a normal exit is not an error, and connect opens a new port", async () => {
  const { link, ports, setLastError } = setup();
  const first = link.connect({});
  ports[0].reply({ type: "result", id: 1, ok: true });
  await first;
  const pending = link.request("state");
  setLastError("Native host has exited.");
  ports[0].drop();
  await assert.rejects(pending, { status: "exited" });
  assert.equal(link.status, "exited");
  assert.equal(link.error, null);

  const second = link.connect({});
  assert.equal(ports.length, 2);
  ports[1].reply({ type: "result", id: 3, ok: true });
  await second;
  assert.equal(link.status, "ready");
});

test("a host that quits before answering hello failed to start", async () => {
  const { link, ports, setLastError } = setup();
  const ready = link.connect({});
  setLastError("Native host has exited.");
  ports[0].drop();
  await assert.rejects(ready, { status: "failed" });
  assert.equal(link.status, "failed");
  assert.equal(link.error, "Native host has exited.");
});

test("messages from an old port are ignored", async () => {
  const { link, ports, pushes } = setup();
  link.connect({}).catch(() => {});
  const old = ports[0];
  old.drop();
  link.connect({}).catch(() => {});
  old.reply({ type: "state" });
  assert.equal(pushes.length, 0);
  ports[1].drop();
});

test("requests time out", async () => {
  const { link, ports } = setup({ timeout: () => 5 });
  link.connect({}).catch(() => {});
  ports[0].reply({ type: "result", id: 1, ok: true });
  await assert.rejects(link.request("devices"), { message: 'no answer to "devices"' });
  ports[0].drop();
});

test("a hello that times out closes the port", async () => {
  const { link, ports } = setup({ timeout: () => 5 });
  await assert.rejects(link.connect({}), { name: "HostError" });
  assert.equal(ports[0].dead, true);
  assert.equal(link.status, "failed");
  assert.equal(link.connected, false);
});

test("timeouts and disconnect reasons", () => {
  assert.equal(timeoutFor("enqueue"), 20000);
  assert.equal(timeoutFor("seek"), 10000);
  assert.equal(classifyDisconnect("Specified native messaging host not found."), "missing");
  assert.equal(classifyDisconnect("Access to the specified native messaging host is forbidden."), "missing");
  assert.equal(classifyDisconnect("Native host has exited."), "exited");
  assert.equal(classifyDisconnect(undefined), "exited");
  assert.equal(classifyDisconnect("Error when communicating with the native messaging host."), "failed");
  assert.equal(classifyDisconnect("Failed to start native messaging host."), "failed");
});
