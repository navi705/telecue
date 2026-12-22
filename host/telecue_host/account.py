"""The user's own YouTube sign-in, for when YouTube refuses to play without one.

Off unless the user turns it on (setting youtube_login). The extension reads the YouTube cookies from
Chrome and sends them here only when a video needs them. They stay in memory for that one lookup:
never on disk, never in the log, and they go to youtube.com only.
"""
import http.cookiejar
import itertools
import re
import threading

ANSWER_TIMEOUT = 8   # s to wait for the extension
MAX_COOKIES = 200
_NAME = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]{1,256}$")
_VALUE = re.compile(r"^[\x20-\x3a\x3c-\x7e]{0,8192}$")  # printable ASCII without ";"


class Account:
    def __init__(self, send, enabled):
        self._send = send
        self._enabled = enabled
        self._rids = itertools.count(1)
        self._lock = threading.Lock()
        self._waiting = {}   # rid -> [event, cookies]

    @property
    def enabled(self):
        return bool(self._enabled())

    def cookies(self):
        """Fresh (domain, path, name, value) cookies from Chrome, or None. Blocks: call it from a
        worker thread."""
        if not self.enabled:
            return None
        wait = [threading.Event(), None]
        with self._lock:
            rid = next(self._rids)
            self._waiting[rid] = wait
        try:
            self._send({"type": "cookies_wanted", "rid": rid})
            wait[0].wait(ANSWER_TIMEOUT)
        finally:
            with self._lock:
                self._waiting.pop(rid, None)
        return wait[1]

    def answer(self, rid, raw):
        """What the extension sent back for request rid (a late or unknown one is ignored)."""
        with self._lock:
            wait = self._waiting.get(rid) if type(rid) is int else None
        if wait is not None:
            wait[1] = checked(raw)
            wait[0].set()


def checked(raw):
    """Valid youtube.com cookies out of what the extension sent, or None when there are none."""
    out = []
    for c in raw[:MAX_COOKIES] if isinstance(raw, list) else []:
        if not isinstance(c, dict):
            continue
        domain, path, name, value = (c.get(k) for k in ("domain", "path", "name", "value"))
        if not all(isinstance(v, str) for v in (domain, path, name, value)):
            continue
        host = domain.lower().lstrip(".")
        if host != "youtube.com" and not host.endswith(".youtube.com"):
            continue
        if not path.startswith("/") or not _NAME.match(name) or not _VALUE.match(value):
            continue
        out.append((domain.lower(), path, name, value))
    return out or None


def fill(jar, cookies):
    """Put cookies() into a cookie jar. Secure: they are never sent over plain http."""
    for domain, path, name, value in cookies:
        jar.set_cookie(http.cookiejar.Cookie(
            version=0, name=name, value=value, port=None, port_specified=False, domain=domain,
            domain_specified=domain.startswith("."), domain_initial_dot=domain.startswith("."),
            path=path, path_specified=True, secure=True, expires=None, discard=True, comment=None,
            comment_url=None, rest={}))
