"""Drive the Telecue host the way Chrome does (Native Messaging over stdin/stdout), for manual and
end-to-end testing without the extension.

    python tools/hostctl.py "enqueue url=https://youtu.be/xyz where=end" "wait PLAYING 30" "sleep 20" \
        "seek time=120" "sleep 10" next "sleep 15" stop

Each step is "sleep SECONDS", "wait STATE [TIMEOUT]" (player state: LOADING, PLAYING, PAUSED, IDLE)
or a host command followed by key=value arguments (values are parsed as JSON when possible).
State changes and toasts are printed as they arrive. Closing stdin at the end makes the host exit.
"""
import argparse
import json
import os
import re
import struct
import subprocess
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def mask(text):
    return re.sub(r"(https?://[^\s?\"']+)\?[^\s\"']*", r"\1?...", str(text))


class Host:
    def __init__(self, python, verbose):
        env = dict(os.environ, PYTHONPATH=os.path.join(ROOT, "host"))
        cmd = [python, "-m", "telecue_host"] + (["--verbose"] if verbose else [])
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env)
        self.t0 = time.monotonic()
        self.ids = iter(range(1, 1 << 30))
        self.state = {}
        self.cond = threading.Condition()
        self._last_line = None
        threading.Thread(target=self._read, daemon=True).start()

    def stamp(self):
        return f"{time.monotonic() - self.t0:7.2f}s"

    def send(self, cmd, **args):
        body = json.dumps({"id": next(self.ids), "cmd": cmd, **args}).encode()
        self.proc.stdin.write(struct.pack("<I", len(body)) + body)
        self.proc.stdin.flush()
        print(f"{self.stamp()} > {cmd} {mask(args) if args else ''}")

    def _read(self):
        out = self.proc.stdout
        while True:
            head = out.read(4)
            if len(head) < 4:
                print(f"{self.stamp()} host exited ({self.proc.wait()})")
                with self.cond:
                    self.cond.notify_all()
                return
            msg = json.loads(out.read(struct.unpack("<I", head)[0]))
            if msg.get("type") == "state":
                self._on_state(msg)
            elif msg.get("type") == "toast":
                print(f"{self.stamp()} ! {msg['level']} {msg['code']} {mask(msg.get('params'))}")
            elif msg.get("type") == "result":
                if not msg.get("ok"):
                    print(f"{self.stamp()} < error: {msg.get('error')}")
                elif "state" in msg:
                    self._on_state(msg["state"])

    def _on_state(self, s):
        with self.cond:
            self.state = s
            self.cond.notify_all()
        p, q = s.get("player") or {}, s.get("queue") or {}
        items = q.get("items") or []
        cur = q.get("cur", -1)
        item = items[cur] if 0 <= cur < len(items) else {}
        pos = p.get("pos") or 0
        if p.get("state") == "PLAYING":
            pos += (time.time() * 1000 - (p.get("at") or 0)) / 1000 * (p.get("rate") or 1)
        dev = (s.get("device") or {}).get("name")
        line = (f"{p.get('state')} item {cur + 1}/{len(items)} {item.get('label') or ''} "
                f"| {(item.get('title') or item.get('url') or '')[:50]} | tv={dev} {s.get('conn')}"
                f"{' external' if p.get('external') else ''}")
        if line != self._last_line:
            self._last_line = line
            print(f"{self.stamp()} = {line} pos={pos:.1f}/{p.get('dur') or 0:.0f}")

    def wait(self, state, timeout):
        deadline = time.monotonic() + timeout
        with self.cond:
            while (self.state.get("player") or {}).get("state") != state:
                left = deadline - time.monotonic()
                if left <= 0 or self.proc.poll() is not None:
                    print(f"{self.stamp()} timed out waiting for {state}")
                    return False
                self.cond.wait(left)
        return True


def parse_value(v):
    try:
        return json.loads(v)
    except ValueError:
        return v


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("steps", nargs="*")
    ap.add_argument("--python", default=os.path.join(ROOT, ".venv", "Scripts", "python.exe")
                    if sys.platform == "win32" else sys.executable)
    ap.add_argument("--verbose", action="store_true", help="debug logging in the host log file")
    ap.add_argument("--settings", default="{}", help="JSON settings sent with hello")
    args = ap.parse_args()

    host = Host(args.python, args.verbose)
    host.send("hello", settings=json.loads(args.settings))
    for step in args.steps:
        word, *rest = step.split()
        if word == "sleep":
            time.sleep(float(rest[0]))
        elif word == "wait":
            host.wait(rest[0], float(rest[1]) if len(rest) > 1 else 60)
        else:
            kw = dict(r.split("=", 1) for r in rest)
            host.send(word, **{k: parse_value(v) for k, v in kw.items()})
            time.sleep(0.2)
    host.proc.stdin.close()
    try:
        host.proc.wait(15)
    except subprocess.TimeoutExpired:
        host.proc.kill()


if __name__ == "__main__":
    main()
