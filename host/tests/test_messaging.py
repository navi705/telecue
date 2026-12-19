import io
import json
import struct

import pytest

from telecue_host import messaging
from telecue_host.messaging import Channel


def frame(obj):
    body = json.dumps(obj).encode("utf-8")
    return struct.pack("<I", len(body)) + body


def test_round_trip():
    out = io.BytesIO()
    ch = Channel(io.BytesIO(), out)
    msgs = [{"type": "hello", "n": 1}, {"text": "Привет, 日本 é"}, [1, 2, 3], "plain", None]
    for m in msgs:
        ch.send(m)
    raw = out.getvalue()
    (size,) = struct.unpack("<I", raw[:4])
    assert json.loads(raw[4:4 + size].decode("utf-8")) == msgs[0]
    back = Channel(io.BytesIO(raw), io.BytesIO())
    assert [back.read() for _ in msgs] == msgs
    assert back.read() is None


def test_send_is_compact_utf8():
    out = io.BytesIO()
    Channel(io.BytesIO(), out).send({"a": "é", "b": [1, 2]})
    assert out.getvalue()[4:] == '{"a":"é","b":[1,2]}'.encode("utf-8")


def test_read_frames_from_chrome():
    ch = Channel(io.BytesIO(frame({"cmd": "play"}) + frame({"cmd": "stop"})), io.BytesIO())
    assert ch.read() == {"cmd": "play"}
    assert ch.read() == {"cmd": "stop"}
    assert ch.read() is None


class Trickle(io.RawIOBase):
    """Returns one byte per read call, like a slow pipe."""

    def __init__(self, data):
        self._data = data
        self._pos = 0

    def read(self, n=-1):
        if self._pos >= len(self._data):
            return b""
        self._pos += 1
        return self._data[self._pos - 1:self._pos]


def test_read_short_reads():
    ch = Channel(Trickle(frame({"x": "y" * 50})), io.BytesIO())
    assert ch.read() == {"x": "y" * 50}
    assert ch.read() is None


@pytest.mark.parametrize("data", [b"", b"\x05\x00", struct.pack("<I", 10) + b'{"a":'])
def test_eof_returns_none(data):
    assert Channel(io.BytesIO(data), io.BytesIO()).read() is None


def raw(body):
    return struct.pack("<I", len(body)) + body


@pytest.mark.parametrize("body", [b'{"t": NaN}', b'{"t": Infinity}', b"[" * 100000 + b"]" * 100000,
                                  b"{not json", b"\xff\xfe"])
def test_bad_message_is_skipped_not_fatal(body):
    ch = Channel(io.BytesIO(raw(body) + frame({"cmd": "play"})), io.BytesIO())
    with pytest.raises(messaging.BadMessage):
        ch.read()
    assert ch.read() == {"cmd": "play"}  # the framing is intact


def test_bad_message_is_not_a_framing_error():
    assert not issubclass(messaging.BadMessage, ValueError)


def test_oversized_incoming():
    data = struct.pack("<I", messaging.MAX_FROM_CHROME + 1)
    with pytest.raises(ValueError):
        Channel(io.BytesIO(data), io.BytesIO()).read()


def test_oversized_outgoing():
    out = io.BytesIO()
    ch = Channel(io.BytesIO(), out)
    with pytest.raises(ValueError):
        ch.send({"x": "a" * messaging.MAX_TO_CHROME})
    assert out.getvalue() == b""
    assert not ch.closed
    ch.send({"ok": True})
    assert out.getvalue() != b""


class Broken:
    def __init__(self, exc):
        self.exc = exc
        self.writes = 0

    def write(self, data):
        self.writes += 1
        raise self.exc

    def flush(self):
        pass


@pytest.mark.parametrize("exc", [BrokenPipeError(), OSError(22, "invalid"), ValueError("closed file")])
def test_send_after_broken_pipe(exc):
    out = Broken(exc)
    ch = Channel(io.BytesIO(), out)
    ch.send({"a": 1})  # must not raise
    assert ch.closed
    ch.send({"a": 2})
    assert out.writes == 1  # nothing more is attempted once closed


def test_send_to_closed_bytesio():
    out = io.BytesIO()
    out.close()
    ch = Channel(io.BytesIO(), out)
    ch.send({"a": 1})
    assert ch.closed
