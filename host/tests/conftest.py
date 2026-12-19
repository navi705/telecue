"""Shared fixtures: the fake upstream, a 7 MiB blob, a Fetcher and a running ProxyServer."""
import random

import pytest

from support import MiB, Upstream
from telecue_host.fetch import Fetcher
from telecue_host.proxy import ProxyServer


@pytest.fixture(scope="session")
def blob():
    """7 MiB of random bytes: four 2 MiB chunks, the last one partial."""
    return random.Random(7).randbytes(7 * MiB)


@pytest.fixture
def upstream():
    up = Upstream()
    yield up
    up.close()


@pytest.fixture
def fetcher():
    f = Fetcher(workers=4)
    yield f
    f.shutdown()
    for t in f._threads:
        t.join(5)


@pytest.fixture(scope="session")
def _proxy_server():
    p = ProxyServer()
    p.start("127.0.0.1")
    yield p
    p.stop()


@pytest.fixture
def proxy(_proxy_server):
    """The running proxy, reset for each test (stopping it takes half a second)."""
    p = _proxy_server
    p.allow("127.0.0.1")  # the tests play the TV
    p.bytes_out = 0
    yield p
    p.allow("127.0.0.1")
    with p._lock:
        p._sessions.clear()
