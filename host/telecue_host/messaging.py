"""Chrome Native Messaging framing: a 4-byte little-endian length, then UTF-8 JSON."""
import json
import os
import struct
import sys
import threading

MAX_TO_CHROME = 1024 * 1024  # Chrome drops the host if a message is larger
MAX_FROM_CHROME = 64 * 1024 * 1024


class BadMessage(Exception):
    """A message that arrived whole but is not valid JSON (or nests too deep); the next may be fine."""


def _no_constant(name):
    raise ValueError(f"{name} is not allowed")


class Channel:
    def __init__(self, inp, out):
        self._inp = inp
        self._out = out
        self._lock = threading.Lock()
        self.closed = False

    def read(self):
        """Return the next message, or None when Chrome closed the pipe."""
        header = self._read_exact(4)
        if header is None:
            return None
        (size,) = struct.unpack("<I", header)
        if size > MAX_FROM_CHROME:
            raise ValueError(f"message of {size} bytes is too large")
        body = self._read_exact(size)
        if body is None:
            return None
        try:
            return json.loads(body.decode("utf-8"), parse_constant=_no_constant)
        except (ValueError, RecursionError) as e:  # the framing is intact: only this message is lost
            raise BadMessage(str(e)[:200]) from None

    def _read_exact(self, n):
        buf = bytearray()
        while len(buf) < n:
            part = self._inp.read(n - len(buf))
            if not part:
                return None
            buf += part
        return bytes(buf)

    def send(self, msg):
        body = json.dumps(msg, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(body) > MAX_TO_CHROME:
            raise ValueError(f"message of {len(body)} bytes is too large for Chrome")
        with self._lock:
            if self.closed:
                return
            try:
                self._out.write(struct.pack("<I", len(body)) + body)
                self._out.flush()
            except (BrokenPipeError, OSError, ValueError):
                self.closed = True


def stdio_channel():
    """Take over stdin/stdout for messages. Anything printed later goes to stderr instead."""
    if sys.platform == "win32":
        import msvcrt

        msvcrt.setmode(sys.stdin.fileno(), os.O_BINARY)
        msvcrt.setmode(sys.stdout.fileno(), os.O_BINARY)
    channel = Channel(sys.stdin.buffer, sys.stdout.buffer)
    sys.stdout = sys.stderr
    return channel
