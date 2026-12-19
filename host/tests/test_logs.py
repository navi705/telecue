import logging
import sys

import pytest

from telecue_host import logs


@pytest.mark.parametrize("text, expected", [
    ("GET https://rr1.googlevideo.com/videoplayback?expire=1&ip=1.2.3.4&sig=abc done",
     "GET https://rr1.googlevideo.com/videoplayback?... done"),
    ("http://a.example/x.m3u8?token=1", "http://a.example/x.m3u8?..."),
    ('url "https://a.example/p?q=1" and \'https://b.example/?z=2\'',
     'url "https://a.example/p?..." and \'https://b.example/?...\''),
    ("<https://a.example/v?x=1>", "<https://a.example/v?...>"),
    ("two: https://a.example/1?a=1 https://b.example/2?b=2",
     "two: https://a.example/1?... https://b.example/2?..."),
    ("no query https://example.com/watch here", "no query https://example.com/watch here"),
    ("not a url ?a=1", "not a url ?a=1"),
    ("", ""),
])
def test_redact(text, expected):
    assert logs.redact(text) == expected


def test_redact_keeps_no_ip():
    out = logs.redact("fetch https://h.example/v?ip=203.0.113.7&expire=9\nnext https://h.example/a?ip=203.0.113.7")
    assert "203.0.113.7" not in out
    assert out.count("?...") == 2


def test_redact_ip_in_the_path():
    url = "https://manifest.googlevideo.com/api/manifest/dash/expire/9/ip/203.0.113.7/id/abc/file.mpd"
    out = logs.redact(f"load {url} failed")
    assert "203.0.113.7" not in out
    assert "/ip/.../id/abc/" in out


def formatted(record):
    return logs._Redacting("%(levelname)s %(message)s").format(record)


def test_formatter_redacts_args():
    record = logging.LogRecord("t", logging.INFO, __file__, 1, "loaded %s in %.1fs",
                               ("https://x.example/v?sig=SECRET", 1.25), None)
    assert formatted(record) == "INFO loaded https://x.example/v?... in 1.2s"


def test_formatter_redacts_tracebacks():
    try:
        raise ValueError("bad https://r.example/v?ip=203.0.113.7&sig=SECRET")
    except ValueError:
        record = logging.LogRecord("t", logging.ERROR, __file__, 1, "failed", None, sys.exc_info())
    out = formatted(record)
    assert "Traceback" in out and "ValueError" in out
    assert "203.0.113.7" not in out and "SECRET" not in out
