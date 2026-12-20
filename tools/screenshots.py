"""Render the popup, the side panel and the options page with demo data, for the README.

The extension pages are served from a local web server with a stand-in for the chrome.* API, so no
host, TV or browser profile is involved. The demo queue is the Blender open movies.

    python tools/screenshots.py [--chrome PATH] [--out docs/images]
"""
import argparse
import functools
import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXT = ROOT / "extension"

MOVIES = [  # (YouTube id, title, seconds)
    ("PVGeM40dABA", "Coffee Run - Blender Open Movie", 185),
    ("WhWc3b3KhnY", "Spring - Blender Open Movie", 464),
    ("mN0zPOpADL4", "Agent 327: Operation Barbershop", 232),
    ("UXqq0ZvbOnk", "CHARGE - Blender Open Movie", 263),
    ("_cMxraX_5RE", "Sprite Fright - Blender Open Movie", 630),
    ("aqz-KE-bpKQ", "Big Buck Bunny 60fps 4K - Official Blender Foundation Short Film", 635),
    ("eRsGyueVLvQ", "Sintel - Open Movie by Blender Foundation", 888),
    ("R6MlUcmOul8", "Tears of Steel - Blender VFX Open Movie", 734),
    ("Y-rmzh0PI3c", "Cosmos Laundromat - First Cycle. Official Blender Foundation release.", 731),
]
CUR = 1
TV = {"uuid": "00000000-0000-4000-8000-000000000001", "name": "Living room TV", "model": "Google TV"}
DEVICES = [TV, {"uuid": "00000000-0000-4000-8000-000000000002", "name": "Bedroom speaker",
                "model": "Google Nest Mini"}]


def demo_state():
    items = []
    for n, (vid, title, dur) in enumerate(MOVIES):
        item = {"id": n + 1, "url": f"https://www.youtube.com/watch?v={vid}", "title": title,
                "thumb": f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg", "dur": dur, "site": "youtube.com",
                "error": None, "q": None, "label": None, "busy": n == CUR + 1}
        if n == CUR:
            item["label"] = "4K AV1"
            item["choices"] = [{"id": f, "label": label} for f, label in [
                ("401", "4K AV1"), ("313", "4K VP9"), ("400", "1440p AV1"), ("271", "1440p VP9"),
                ("399", "1080p AV1"), ("137", "1080p H.264"), ("398", "720p AV1")]]
        items.append(item)
    return {"type": "state", "device": TV, "conn": "CONNECTED", "devices": DEVICES,
            "player": {"state": "PLAYING", "pos": 151.0, "at": None, "dur": MOVIES[CUR][2], "rate": 1.0,
                       "item": CUR + 1, "external": False},
            "loop": False,
            "volume": {"level": 0.35, "muted": False},
            "queue": {"cur": CUR, "items": items},
            "hotkeys": {"supported": True, "taken": []}}


# A stand-in for the chrome.* API that extension pages use. Loaded as a classic script before the
# page's module, so it is in place when the module runs.
STUB = r"""
(() => {
  const DEMO = __DEMO__;
  const LANG = DEMO.lang;
  const xhr = new XMLHttpRequest();
  xhr.open("GET", `/_locales/${LANG}/messages.json`, false);
  xhr.send();
  const messages = JSON.parse(xhr.responseText);
  const getMessage = (key, subs) => {
    const m = messages[key];
    if (!m) return "";
    const list = subs == null ? [] : Array.isArray(subs) ? subs.map(String) : [String(subs)];
    let text = m.message.replace(/\$([A-Za-z0-9_]+)\$/g, (all, name) => {
      const ph = m.placeholders && m.placeholders[name.toLowerCase()];
      return ph ? ph.content : all;
    });
    return text.replace(/\$(\d)/g, (all, d) => list[Number(d) - 1] ?? "");
  };
  const state = DEMO.state;
  if (state) state.player.at = Date.now();
  const port = (name) => {
    const listeners = [];
    const push = (message) => setTimeout(() => listeners.forEach((fn) => fn(message)), 0);
    push({ type: "status", status: "ready", error: null, version: "0.2.0" });
    if (state) push({ type: "state", state });
    if (name === "popup") push({ type: "toasts", toasts: DEMO.toasts });
    return {
      onMessage: { addListener: (fn) => listeners.push(fn) },
      onDisconnect: { addListener() {} },
      postMessage(message) {
        const extra = message.cmd === "devices" ? { devices: state.devices } : {};
        push({ type: "result", rid: message.rid, ok: true, ...extra });
      },
    };
  };
  const listeners = () => ({ addListener() {}, removeListener() {} });
  window.chrome = {
    i18n: { getMessage, getUILanguage: () => LANG },
    runtime: { connect: ({ name }) => port(name), openOptionsPage() {}, id: "demo", getManifest: () => ({ version: "0.2.0" }) },
    storage: { local: { get: async () => ({ settings: DEMO.settings }), set: async () => {} }, onChanged: listeners() },
    tabs: { query: async () => [DEMO.tab], create() {}, onActivated: listeners(), onUpdated: listeners() },
    commands: { getAll: async () => DEMO.commands },
    // popup.html?panel renders as the side panel
    extension: { getViews: () => (location.search.includes("panel") ? [] : [window]) },
    sidePanel: { open: async () => {}, setPanelBehavior: async () => {} },
    windows: { getCurrent: async () => ({ id: 1 }) },
  };
  // popup.html?settings opens the settings inside the player
  if (location.search.includes("settings")) {
    addEventListener("load", () => setTimeout(() => document.getElementById("optionsButton").click(), 100));
  }
})();
"""


def demo(lang):
    return {
        "lang": lang,
        "state": demo_state(),
        "toasts": [],
        "settings": {"device": TV["uuid"]},
        "tab": {"id": 7, "url": "https://www.youtube.com/watch?v=WhWc3b3KhnY&list=PLdemo",
                "title": "Spring - Blender Open Movie - YouTube"},
        "commands": commands(lang),
    }


def commands(lang):
    """chrome.commands.getAll() as Chrome gives it: descriptions localized, default shortcuts."""
    manifest = json.loads((EXT / "manifest.json").read_text(encoding="utf-8"))
    messages = json.loads((EXT / "_locales" / lang / "messages.json").read_text(encoding="utf-8"))
    out = []
    for name, c in manifest.get("commands", {}).items():
        desc = c.get("description", "")
        if desc.startswith("__MSG_") and desc.endswith("__"):
            desc = messages.get(desc[6:-2], {}).get("message", "")
        out.append({"name": name, "description": desc,
                    "shortcut": c.get("suggested_key", {}).get("default", "")})
    return out


class Handler(http.server.SimpleHTTPRequestHandler):
    """Serves extension/ and puts the stub in front of the page's own scripts."""
    lang = "en"

    def log_message(self, *args):
        pass

    def do_GET(self):  # noqa: N802
        path = self.path.split("?")[0]
        if path in ("/popup.html", "/options.html"):
            html = (EXT / path.lstrip("/")).read_text(encoding="utf-8")
            stub = STUB.replace("__DEMO__", json.dumps(demo(self.lang)))
            html = html.replace("<head>", f"<head><script>{stub}</script>", 1)
            body = html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        super().do_GET()


def find_chrome(given):
    for c in [given, os.environ.get("CHROME"),
              r"C:\Program Files\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
              "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
              shutil.which("google-chrome"), shutil.which("chromium"), shutil.which("chrome")]:
        if c and Path(c).exists():
            return c
    sys.exit("Chrome not found: pass --chrome")


def shoot(chrome, url, out, size, dark):
    with tempfile.TemporaryDirectory() as profile:
        args = [chrome, "--headless=new", f"--user-data-dir={profile}", "--hide-scrollbars",
                "--force-device-scale-factor=2", f"--window-size={size[0]},{size[1]}",
                "--virtual-time-budget=4000", f"--screenshot={out}", url]
        # Blink's PreferredColorScheme: 0 is dark, 1 is light
        args.insert(2, f"--blink-settings=preferredColorScheme={0 if dark else 1}")
        subprocess.run(args, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
    print("wrote", out)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--chrome")
    ap.add_argument("--out", default=str(ROOT / "docs" / "images"))
    ap.add_argument("--lang", action="append", choices=["en", "ru"],
                    help="UI language, may repeat (default: en)")
    a = ap.parse_args()
    chrome = find_chrome(a.chrome)
    out = Path(a.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    for lang in a.lang or ["en"]:
        handler = type("H", (Handler,), {"lang": lang})
        server = http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0), functools.partial(handler, directory=str(EXT)))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        suffix = "" if lang == "en" else "-ru"
        try:
            shoot(chrome, f"{base}/popup.html", out / f"popup{suffix}.png", (360, 560), dark=False)
            shoot(chrome, f"{base}/popup.html", out / f"popup-dark{suffix}.png", (360, 560), dark=True)
            shoot(chrome, f"{base}/popup.html?panel", out / f"panel{suffix}.png", (500, 900), dark=True)
            shoot(chrome, f"{base}/options.html", out / f"options{suffix}.png", (600, 1720), dark=False)
        finally:
            server.shutdown()
        time.sleep(0.2)


if __name__ == "__main__":
    main()
