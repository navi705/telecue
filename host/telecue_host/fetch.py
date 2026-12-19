"""Fetching remote media for the TV.

One googlevideo connection serving a large range is throttled to ~25-35 Mbit/s, but 2 MiB ranges on
keep-alive connections, several in parallel, reach ~200 Mbit/s. So every file is split into 2 MiB
chunks. A pool of workers fetches them by priority: chunks the TV is waiting for first, read-ahead
after. A global LRU keeps recent chunks in memory, so the TV mostly gets bytes at LAN speed.
"""
import functools
import http.client
import ipaddress
import itertools
import logging
import socket
import queue
import threading
import time
import urllib.parse
from collections import OrderedDict

log = logging.getLogger(__name__)

CHUNK = 2 * 1024 * 1024
MAX_WINDOW = 64  # chunks one stream may queue ahead (128 MiB), whatever bitrate the site claims
REDIRECTS = (301, 302, 303, 307, 308)
TIMEOUT = 20
MAX_TEXT = 4 * 1024 * 1024  # playlists and other bodies read whole
DISCARD = 64 * 1024  # an unwanted body up to this size is read so the connection can be reused
_CREDENTIALS = ("cookie", "authorization")


class UpstreamError(Exception):
    def __init__(self, msg, status=None):
        super().__init__(msg)
        self.status = status


class Expired(UpstreamError):
    """403/410: the signed URL expired or was refused; resolving the page again gives a fresh one."""


class NoRanges(UpstreamError):
    """The server ignores Range requests."""


class Connections:
    """Keep-alive connections owned by one thread, one per scheme+host."""

    def __init__(self):
        self._conns = {}

    def get(self, scheme, netloc):
        conn = self._conns.get((scheme, netloc))
        if conn is None:
            cls = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
            conn = self._conns[(scheme, netloc)] = cls(netloc, timeout=TIMEOUT)
        return conn

    def drop(self, scheme, netloc):
        conn = self._conns.pop((scheme, netloc), None)
        if conn:
            conn.close()

    def close(self):
        for conn in self._conns.values():
            conn.close()
        self._conns.clear()


_thread = threading.local()


@functools.lru_cache(maxsize=256)
def is_local_host(host):
    """True if host is, or resolves to, an address on this machine or the LAN."""
    if not host:
        return False
    try:
        addrs = {info[4][0] for info in socket.getaddrinfo(host, None)}
    except (OSError, UnicodeError):
        return False
    return any(not ipaddress.ip_address(a.split("%")[0]).is_global for a in addrs)


def crosses_into_lan(from_url, to_url):
    """A public source must not lead the host to a machine on the user's network (a page could use
    the host to reach a router or a local service). Media that starts on the LAN may stay there."""
    return (is_local_host(urllib.parse.urlsplit(to_url).hostname)
            and not is_local_host(urllib.parse.urlsplit(from_url).hostname))


def read_capped(conns, r, key, limit=MAX_TEXT):
    """The whole body, or UpstreamError if it is longer than limit (a hostile server can send an
    endless one)."""
    body = r.read(limit + 1)
    if len(body) > limit:
        conns.drop(*key)
        raise UpstreamError(f"response larger than {limit} bytes")
    return body


def discard(conns, r, key):
    """Throw away a body we do not need: a short one is read to keep the connection, a long one
    costs the connection."""
    r.read(DISCARD)
    if not r.isclosed():
        conns.drop(*key)


def thread_connections():
    if not hasattr(_thread, "conns"):
        _thread.conns = Connections()
    return _thread.conns


def open_upstream(conns, url, headers, extra=None, method="GET", hops=0):
    """Send one request, following redirects. Returns (response, final_url).
    The caller must read the whole body (keeps the connection reusable) or drop the connection."""
    u = urllib.parse.urlsplit(url)
    if u.scheme not in ("http", "https") or not u.netloc:
        raise UpstreamError(f"unsupported URL scheme {u.scheme!r}")
    path = (u.path or "/") + ("?" + u.query if u.query else "")
    hdrs = {k: v for k, v in (headers or {}).items() if k.lower() not in ("range", "accept-encoding", "host")}
    hdrs.update(extra or {})
    hdrs["Accept-Encoding"] = "identity"
    for attempt in range(3):
        conn = conns.get(u.scheme, u.netloc)
        try:
            conn.request(method, path, headers=hdrs)
            r = conn.getresponse()
        except (http.client.HTTPException, OSError):
            conns.drop(u.scheme, u.netloc)
            if attempt == 2:
                raise
            continue
        if r.status in REDIRECTS and hops < 5 and r.getheader("Location"):
            discard(conns, r, (u.scheme, u.netloc))
            target = urllib.parse.urljoin(url, r.getheader("Location"))
            t = urllib.parse.urlsplit(target)
            if (t.scheme, t.netloc) != (u.scheme, u.netloc):
                if crosses_into_lan(url, target):
                    raise UpstreamError("redirect to a local address refused")
                # the cookies were for the first site only
                headers = {k: v for k, v in (headers or {}).items() if k.lower() not in _CREDENTIALS}
            return open_upstream(conns, target, headers, extra, method, hops + 1)
        r.conn_key = (u.scheme, u.netloc)
        return r, url
    raise UpstreamError("unreachable")


def _total_from(content_range):
    try:
        total = content_range.rsplit("/", 1)[1]
        return None if total == "*" else int(total)
    except (AttributeError, IndexError, ValueError):
        return None


def get_range(conns, url, headers, start, end):
    """Bytes [start, end] of url, and the file's total size (None if the server does not say)."""
    for attempt in range(3):
        try:
            r, _ = open_upstream(conns, url, headers, {"Range": f"bytes={start}-{end}"})
            if r.status == 206:
                want = end - start + 1
                body = r.read(want + 1)
                if len(body) > want:
                    conns.drop(*r.conn_key)
                    raise UpstreamError("upstream sent more than the range asked for")
                return body, _total_from(r.getheader("Content-Range"))
            if r.status == 200:
                length = r.getheader("Content-Length")
                if start == 0 and length is not None and int(length) <= end - start + 1:
                    body = r.read()
                    return body, len(body)
                conns.drop(*r.conn_key)
                raise NoRanges("server ignores Range", 200)
            if r.status == 416:
                discard(conns, r, r.conn_key)
                return b"", _total_from(r.getheader("Content-Range"))
            discard(conns, r, r.conn_key)
            if r.status in (401, 403, 410):
                raise Expired(f"upstream HTTP {r.status}", r.status)
            if r.status >= 500 and attempt < 2:
                time.sleep(0.3 * (attempt + 1))
                continue
            raise UpstreamError(f"upstream HTTP {r.status}", r.status)
        except (http.client.HTTPException, OSError):
            conns.drop(*urllib.parse.urlsplit(url)[:2])
            if attempt == 2:
                raise
    raise UpstreamError("unreachable")


# ---- scheduler -----------------------------------------------------------------------------------

QUEUED, RUNNING, DONE, FAILED, CANCELLED = range(5)
DEMAND, READAHEAD = 0, 1


class Job:
    __slots__ = ("stream", "idx", "prio", "state", "data", "error", "done")

    def __init__(self, stream, idx, prio):
        self.stream, self.idx, self.prio = stream, idx, prio
        self.state, self.data, self.error = QUEUED, None, None
        self.done = threading.Event()


class Fetcher:
    def __init__(self, workers=8, max_chunks=192):
        self._q = queue.PriorityQueue()
        self._seq = itertools.count()
        self._lock = threading.Lock()
        self._cache = OrderedDict()  # (stream id, chunk index) -> Job
        self.max_chunks = max_chunks
        self.bytes_in = 0
        self._threads = [threading.Thread(target=self._work, name=f"fetch-{i}", daemon=True)
                         for i in range(workers)]
        for t in self._threads:
            t.start()

    def job(self, stream, idx, prio):
        key = (stream.sid, idx)
        with self._lock:
            j = self._cache.get(key)
            if j is not None and j.state in (FAILED, CANCELLED):
                j = None
            if j is None:
                j = self._cache[key] = Job(stream, idx, prio)
                self._q.put((prio, next(self._seq), j))
                self._evict()
            else:
                self._cache.move_to_end(key)
                if j.state == QUEUED and prio < j.prio:
                    j.prio = prio
                    self._q.put((prio, next(self._seq), j))
            return j

    def _evict(self):
        while len(self._cache) > self.max_chunks:
            _, j = self._cache.popitem(last=False)
            if j.state == QUEUED:
                j.state = CANCELLED
                j.done.set()

    def cancel_readahead(self, stream, keep_from, keep_to):
        """The TV jumped: stop fetching read-ahead for the old position."""
        with self._lock:
            for key in [k for k, j in self._cache.items()
                        if k[0] == stream.sid and j.state == QUEUED and j.prio == READAHEAD
                        and not keep_from <= j.idx <= keep_to]:
                j = self._cache.pop(key)
                j.state = CANCELLED
                j.done.set()

    def drop_stream(self, stream):
        with self._lock:
            for key in [k for k in self._cache if k[0] == stream.sid]:
                j = self._cache.pop(key)
                if j.state == QUEUED:
                    j.state = CANCELLED
                    j.done.set()

    def cached_chunks(self):
        with self._lock:
            return sum(1 for j in self._cache.values() if j.state == DONE)

    def _work(self):
        conns = Connections()
        while True:
            _, _, j = self._q.get()
            if j is None:
                conns.close()
                return
            with self._lock:
                if j.state != QUEUED:
                    continue
                j.state = RUNNING
            try:
                data = j.stream.fetch_chunk(conns, j.idx)
                with self._lock:
                    j.data, j.state = data, DONE
                    self.bytes_in += len(data)
            except Exception as e:  # noqa: BLE001 - handed to whoever waits for the chunk
                with self._lock:
                    j.error, j.state = e, FAILED
                if not isinstance(e, NoRanges):
                    log.warning("chunk %s of %s failed: %s", j.idx, j.stream.name, e)
            j.done.set()

    def shutdown(self):
        for _ in self._threads:
            self._q.put((-1, next(self._seq), None))


class Stream:
    """One remote file seen as a sequence of cached chunks."""

    _ids = itertools.count(1)

    def __init__(self, fetcher, url, headers, mime, total=None, lookahead=8 * CHUNK,
                 refresh=None, name=""):
        self.sid = next(Stream._ids)
        self.fetcher, self.url, self.headers, self.mime = fetcher, url, dict(headers or {}), mime
        self.total, self.lookahead, self.refresh, self.name = total, lookahead, refresh, name
        self.no_ranges = False
        self._last_end = None
        self._lock = threading.Lock()
        self._refreshed_at = 0.0

    def fetch_chunk(self, conns, idx):
        start = idx * CHUNK
        if self.total is not None and start >= self.total:
            return b""
        end = start + CHUNK - 1 if self.total is None else min(start + CHUNK, self.total) - 1
        url, headers = self.url, self.headers
        try:
            body, total = get_range(conns, url, headers, start, end)
        except Expired:
            if not self._refresh_url(url):
                raise
            body, total = get_range(conns, self.url, self.headers, start, end)
        except NoRanges:
            self.no_ranges = True
            raise
        if total:
            self.total = total
        return body

    def _refresh_url(self, failed_url):
        """Get a fresh signed URL once, however many workers hit the expiry at the same time."""
        if not self.refresh:
            return False
        with self._lock:
            if self.url != failed_url:
                return True
            if time.monotonic() - self._refreshed_at < 30:
                return False
            self._refreshed_at = time.monotonic()
            log.info("refreshing expired URL of %s", self.name)
            fresh = self.refresh()
            if not fresh:
                return False
            self.url, headers = fresh
            self.headers = dict(headers or self.headers)
            return True

    def ensure_total(self, timeout=30):
        if self.total is None:
            self._wait(0, timeout)
        return self.total

    def request(self, a, b):
        """The TV asked for bytes [a, b]: fetch those first, then read ahead of them."""
        last = self._last_end
        if last is not None and abs(a - last) > 2 * CHUNK:
            self.fetcher.cancel_readahead(self, a // CHUNK, (b + self.lookahead) // CHUNK)
        self._last_end = b + 1
        self._schedule(a // CHUNK, b)

    def _schedule(self, idx, b):
        """Make sure a window of chunks from idx on is fetched: the requested ones (up to byte b)
        first, then read-ahead. pieces() slides this window, so one open-ended request for a
        whole file never queues the whole file at once."""
        window = min(max(4, self.lookahead // CHUNK), MAX_WINDOW)
        last_wanted = b // CHUNK
        end = idx + window
        if self.total:
            end = min(end, (self.total - 1) // CHUNK)
        for i in range(idx, end + 1):
            self.fetcher.job(self, i, DEMAND if i <= last_wanted else READAHEAD)

    def prefetch(self, a, b, prio=READAHEAD):
        if self.total:
            b = min(b, self.total - 1)
        for idx in range(a // CHUNK, b // CHUNK + 1):
            self.fetcher.job(self, idx, prio)

    def _wait(self, idx, timeout):
        deadline = time.monotonic() + timeout
        while True:
            j = self.fetcher.job(self, idx, DEMAND)
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError(f"chunk {idx} of {self.name} timed out")
            j.done.wait(left)
            if j.state == DONE:
                return j.data
            if j.state == FAILED:
                raise j.error

    def pieces(self, a, b, timeout=30):
        """Bytes [a, b] in order, one chunk at a time, each as soon as it is in memory."""
        first = a // CHUNK
        for idx in range(first, b // CHUNK + 1):
            if idx > first:
                self._schedule(idx, b)
            data = self._wait(idx, timeout)
            base = idx * CHUNK
            piece = data[max(a, base) - base:min(b, base + len(data) - 1) - base + 1]
            if not piece:
                raise UpstreamError(f"{self.name}: no data at {max(a, base)}")
            yield piece

    def read(self, a, b, timeout=30):
        return b"".join(self.pieces(a, b, timeout))

    def close(self):
        self.fetcher.drop_stream(self)
