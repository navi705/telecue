"""Test support: a fake upstream media server on 127.0.0.1, an HTTP helper that never raises on
HTTP errors, and a guard that turns a hang into a test failure. No network beyond 127.0.0.1."""
import re
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

MiB = 1024 * 1024
_RANGE = re.compile(r"bytes=(\d*)-(\d*)$")


@dataclass
class Resource:
    body: bytes = b""
    content_type: str = "application/octet-stream"
    ranges: bool = True          # False: ignore Range, always 200 with the whole body
    forbid: int = 0              # answer 403 this many times before serving
    status: int = 0              # always answer this status (e.g. 404, 500)
    redirect: str | None = None  # answer 302 with this Location


@dataclass
class Hit:
    method: str
    path: str
    headers: dict = field(default_factory=dict)

    @property
    def range(self):
        return self.headers.get("range")


class _UpstreamHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def handle(self):
        try:
            super().handle()
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
            pass  # the client took the start of a body and hung up

    def do_GET(self):
        self._serve(head=False)

    def do_HEAD(self):
        self._serve(head=True)

    def _reply(self, code, body=b"", headers=None, head=False):
        self.send_response(code)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body and not head:
            self.wfile.write(body)

    def _serve(self, head):
        up = self.server.upstream
        with up.lock:
            up.hits.append(Hit(self.command, self.path, {k.lower(): v for k, v in self.headers.items()}))
            res = up.routes.get(self.path) or up.routes.get(self.path.split("?", 1)[0])
            forbidden = False
            if res is not None and res.forbid > 0:
                res.forbid -= 1
                forbidden = True
        if res is None:
            return self._reply(404, b"not found", head=head)
        if forbidden:
            return self._reply(403, head=head)
        if res.status:
            return self._reply(res.status, head=head)
        if res.redirect:
            return self._reply(302, headers={"Location": res.redirect}, head=head)
        body, total = res.body, len(res.body)
        base = {"Content-Type": res.content_type}
        m = _RANGE.match(self.headers.get("Range") or "")
        if not res.ranges or not m or not (m.group(1) or m.group(2)):
            return self._reply(200, body, {**base, "Accept-Ranges": "bytes" if res.ranges else "none"},
                               head)
        if m.group(1):
            a = int(m.group(1))
            b = min(int(m.group(2)), total - 1) if m.group(2) else total - 1
        else:
            a, b = max(0, total - int(m.group(2))), total - 1
        if a >= total or a > b:
            return self._reply(416, headers={"Content-Range": f"bytes */{total}"}, head=head)
        return self._reply(206, body[a:b + 1], {**base, "Content-Range": f"bytes {a}-{b}/{total}"}, head)


class Upstream:
    """A media server on 127.0.0.1 with real Range support (206, Content-Range, 416) plus
    per-path quirks: no Range support, 403 a given number of times, a fixed status, redirects."""

    def __init__(self):
        self.routes = {}
        self.hits = []
        self.lock = threading.Lock()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _UpstreamHandler)
        self.httpd.daemon_threads = True
        self.httpd.upstream = self
        self.thread = threading.Thread(target=self.httpd.serve_forever, args=(0.05,), name="upstream",
                                       daemon=True)
        self.thread.start()

    @property
    def base(self):
        return f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def url(self, path):
        return self.base + path

    def add(self, path, body=b"", **kw):
        self.routes[path] = Resource(body, **kw)
        return self.url(path)

    def hits_for(self, path):
        with self.lock:
            return [h for h in self.hits if h.path.split("?", 1)[0] == path.split("?", 1)[0]]

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(5)


# ---- helpers -----------------------------------------------------------------------------------

_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # ignore system proxies


@dataclass
class Reply:
    status: int
    headers: dict
    body: bytes


def request(url, headers=None, method="GET", timeout=10):
    """One request with urllib; HTTP errors come back as a Reply instead of raising."""
    req = urllib.request.Request(url, headers=headers or {}, method=method)
    try:
        with _opener.open(req, timeout=timeout) as r:
            return Reply(r.status, {k.lower(): v for k, v in r.headers.items()}, r.read())
    except urllib.error.HTTPError as e:
        with e:
            return Reply(e.code, {k.lower(): v for k, v in e.headers.items()}, e.read())


def within(seconds, fn, *args, **kw):
    """Run fn in a thread and fail the test (instead of hanging) if it takes too long."""
    out = {}

    def run():
        try:
            out["value"] = fn(*args, **kw)
        except BaseException as e:  # noqa: BLE001 - re-raised in the test thread
            out["error"] = e

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(seconds)
    if t.is_alive():
        pytest.fail(f"{getattr(fn, '__name__', fn)} did not finish within {seconds}s")
    if "error" in out:
        raise out["error"]
    return out.get("value")
