"""File logging. Media URLs carry the user's IP and signatures, so their query strings are cut, and
so is the /ip/<address>/ part that googlevideo manifest URLs have in their path. This covers
tracebacks too: users attach these logs to bug reports."""
import logging
import re
from logging.handlers import RotatingFileHandler

from .paths import data_file

_QUERY = re.compile(r"(https?://[^\s?\"'<>]+)\?[^\s\"'<>]*")
_PATH_IP = re.compile(r"/ip/[^/\s\"'<>?]+")


def redact(text):
    return _QUERY.sub(r"\1?...", _PATH_IP.sub("/ip/...", text))


class _Redacting(logging.Formatter):
    def format(self, record):
        return redact(super().format(record))


def setup(verbose=False):
    handler = RotatingFileHandler(data_file("logs", "host.log"), maxBytes=2_000_000, backupCount=2,
                                  encoding="utf-8")
    handler.setFormatter(_Redacting("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.addHandler(handler)
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    for noisy in ("pychromecast", "zeroconf", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
