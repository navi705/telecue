"""LAN HTTP server the TV fetches media from.

Paths: /<token>/manifest.mpd, /<token>/f/<stream>, /<token>/h/<id> (HLS). The token is random per
queue item; unknown tokens get 404. Only the cast device (and this PC, for debugging) may connect.
The proxy never re-encodes: it relays the original bytes.
"""
import logging
import re
import secrets
import socket
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import hls
from .fetch import (NoRanges, UpstreamError, crosses_into_lan, discard, open_upstream, read_capped,
                    thread_connections)

log = logging.getLogger(__name__)

_RANGE = re.compile(r"bytes=(\d*)-(\d*)")


class Session:
    def __init__(self, kind):
        self.token = secrets.token_urlsafe(16)
        self.kind = kind
        self.streams = {}
        self.mpd = None
        self.hls_root = None
        self.hls_max_height = 0
        self.headers = {}
        self.table = hls.UrlTable()
        self.last_used = time.monotonic()

    def close(self):
        for st in self.streams.values():
            st.close()
        self.streams.clear()


def lan_ip_for(target):
    """The local address the OS would use to reach target (no packet is sent)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((target, 8009))
        return s.getsockname()[0]
    finally:
        s.close()


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False
    max_connections = 64  # the TV opens a handful; this only stops a flood

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._slots = threading.BoundedSemaphore(self.max_connections)

    def verify_request(self, request, client_address):
        # Strangers are dropped here, before a thread is spent on them.
        proxy = getattr(self, "proxy", None)
        return proxy is not None and client_address[0] in proxy.allowed

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            log.warning("too many connections, refused %s", client_address[0])
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


class ProxyServer:
    def __init__(self):
        self._sessions = {}
        self._lock = threading.Lock()
        self._httpd = None
        self.ip = None
        self.allowed = set()
        self.bytes_out = 0
        self.last_request = 0.0

    @property
    def port(self):
        return self._httpd.server_address[1] if self._httpd else None

    def start(self, ip):
        if self._httpd and self.ip == ip:
            return
        port = self.port or 0
        self.stop()
        try:
            httpd = _Server((ip, port), Handler)
        except OSError:
            httpd = _Server((ip, 0), Handler)
        httpd.proxy = self
        self._httpd, self.ip = httpd, ip
        threading.Thread(target=httpd.serve_forever, name="proxy", daemon=True).start()
        log.info("proxy listening on %s:%s", ip, self.port)

    def stop(self):
        if self._httpd:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None

    def allow(self, *ips):
        """Only these addresses may connect (the TV, and this PC). Nobody until it is called."""
        self.allowed = {ip for ip in ips if ip}

    def base(self, session):
        return f"http://{self.ip}:{self.port}/{session.token}"

    def add(self, session):
        with self._lock:
            self._sessions[session.token] = session

    def remove(self, session):
        if session is None:
            return
        with self._lock:
            self._sessions.pop(session.token, None)
        session.close()

    def get(self, token):
        with self._lock:
            return self._sessions.get(token)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"  # keep-alive to the TV; every response has a length or closes
    server_version = "Telecue"
    timeout = 300

    def log_message(self, *args):
        pass

    def handle(self):
        try:
            super().handle()
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, TimeoutError):
            pass

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Access-Control-Expose-Headers", "Content-Length, Content-Range, Accept-Ranges")

    def _empty(self, code, extra=None):
        self.send_response(code)
        self._cors()
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _text(self, body, ctype, head=False):
        data = body.encode("utf-8")
        self.send_response(200)
        self._cors()
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if not head:
            self.wfile.write(data)

    def do_OPTIONS(self):
        self._empty(204, {"Access-Control-Allow-Methods": "GET, HEAD, OPTIONS"})

    def do_GET(self):
        self._serve(head=False)

    def do_HEAD(self):
        self._serve(head=True)

    def _serve(self, head):
        proxy = self.server.proxy
        client = self.client_address[0]
        if client not in proxy.allowed:
            log.warning("refused request from %s", client)
            return self._empty(403)
        parts = urllib.parse.urlsplit(self.path).path.split("/")
        log.debug("%s %s %s range=%s", client, self.command, "/".join(parts[2:]), self.headers.get("Range"))
        session = proxy.get(parts[1]) if len(parts) > 2 else None
        if session is None:
            return self._empty(404)
        session.last_used = proxy.last_request = time.monotonic()
        what = parts[2]
        if what == "manifest.mpd" and session.mpd:
            return self._text(session.mpd, "application/dash+xml", head)
        if what == "f" and len(parts) > 3 and parts[3] in session.streams:
            return self._stream(session.streams[parts[3]], head)
        if what == "h" and len(parts) > 3:
            return self._hls(session, parts[3], head)
        return self._empty(404)

    # ---- chunked files (DASH representations, progressive files) --------------------------------

    def _stream(self, st, head):
        rng = self.headers.get("Range")
        if st.no_ranges:
            return self._relay(st.url, st.headers, head, None)
        try:
            total = st.ensure_total()
        except NoRanges:
            return self._relay(st.url, st.headers, head, None)
        except Exception as e:  # noqa: BLE001
            log.warning("%s: cannot start: %s", st.name, e)
            return self._empty(502)
        if not total:  # the server does not say how big the file is: pass the TV's request through
            return self._relay(st.url, st.headers, head, rng)
        m = _RANGE.fullmatch((rng or "").strip())
        if m and (m.group(1) or m.group(2)):
            if m.group(1):
                a = int(m.group(1))
                b = min(int(m.group(2)), total - 1) if m.group(2) else total - 1
            else:  # suffix range: the last N bytes
                a, b = max(0, total - int(m.group(2))), total - 1
            if a >= total or a > b:
                return self._empty(416, {"Content-Range": f"bytes */{total}"})
            partial = True
        else:
            a, b, partial = 0, total - 1, False
        if not head:
            st.request(a, b)
        self.send_response(206 if partial else 200)
        self._cors()
        self.send_header("Content-Type", st.mime)
        self.send_header("Content-Length", str(b - a + 1))
        self.send_header("Accept-Ranges", "bytes")
        if partial:
            self.send_header("Content-Range", f"bytes {a}-{b}/{total}")
        self.end_headers()
        if head:
            return
        sent, t0 = 0, time.monotonic()
        try:
            for piece in st.pieces(a, b):
                self.wfile.write(piece)
                sent += len(piece)
        except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError):
            self.close_connection = True
        except (UpstreamError, TimeoutError, OSError) as e:
            log.warning("%s %d-%d: upstream failed after %d bytes: %s", st.name, a, b, sent, e)
            self.close_connection = True  # the TV sees a short body and retries
        self.server.proxy.bytes_out += sent
        log.debug("%s %d-%d %.1f MB in %.2fs", st.name, a, b, sent / 1e6, time.monotonic() - t0)

    # ---- pass-through (HLS segments, servers without Range support) -----------------------------

    def _relay(self, url, headers, head, rng, response=None):
        conns = thread_connections()
        try:
            r = response or open_upstream(conns, url, headers, {"Range": rng} if rng else None,
                                          method="HEAD" if head else "GET")[0]
        except Exception as e:  # noqa: BLE001
            log.warning("relay failed: %s", e)
            return self._empty(502)
        self.send_response(r.status)
        self._cors()
        for h in ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges"):
            if r.getheader(h):
                self.send_header(h, r.getheader(h))
        if r.getheader("Content-Length") is None and not head:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        if head:
            discard(conns, r, r.conn_key)
            return
        sent = 0
        try:
            while True:
                buf = r.read(256 * 1024)
                if not buf:
                    break
                self.wfile.write(buf)
                sent += len(buf)
        except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError):
            self.close_connection = True
            conns.drop(*r.conn_key)
        except OSError as e:
            log.warning("relay upstream failed after %d bytes: %s", sent, e)
            self.close_connection = True
            conns.drop(*r.conn_key)
        self.server.proxy.bytes_out += sent

    def _hls(self, session, uid, head):
        url = session.hls_root if uid == "index" else session.table.get(uid)
        if not url:
            return self._empty(404)
        if url is not session.hls_root and crosses_into_lan(session.hls_root, url):
            log.warning("hls: refused a local address in a public playlist")
            return self._empty(403)
        rng = self.headers.get("Range")
        conns = thread_connections()
        try:
            r, final = open_upstream(conns, url, session.headers, {"Range": rng} if rng else None)
        except Exception as e:  # noqa: BLE001
            log.warning("hls fetch failed: %s", e)
            return self._empty(502)
        ctype = r.getheader("Content-Type") or ""
        path = urllib.parse.urlsplit(final).path.lower()
        if r.status == 200 and ("mpegurl" in ctype.lower() or path.endswith(".m3u8")
                                or r.peek(7)[:7] == b"#EXTM3U"):
            try:
                body = read_capped(conns, r, r.conn_key)
            except UpstreamError as e:
                log.warning("hls playlist refused: %s", e)
                return self._empty(502)
            text = body.decode("utf-8", "replace")
            if uid == "index" and session.hls_max_height:
                text = hls.filter_variants(text, session.hls_max_height)
            text = hls.rewrite(hls.drop_stub(text), final, session.table, self.server.proxy.base(session))
            return self._text(text, "application/vnd.apple.mpegurl", head)
        return self._relay(url, session.headers, head, rng, response=r)
