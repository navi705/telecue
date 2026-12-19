"""fetch.py: ranged GETs against the local fake upstream, the chunk scheduler and Stream."""
import http.server
import random
import threading

import pytest

from support import MiB, within
from telecue_host import fetch
from telecue_host.fetch import (CANCELLED, CHUNK, DEMAND, QUEUED, READAHEAD, Connections, Expired,
                                Fetcher, NoRanges, Stream, UpstreamError, get_range, open_upstream)


@pytest.fixture
def conns():
    c = Connections()
    yield c
    c.close()


# ---- get_range / open_upstream -----------------------------------------------------------------

def test_get_range_returns_bytes_and_total(upstream, blob, conns):
    url = upstream.add("/blob", blob)
    assert get_range(conns, url, {}, 0, 99) == (blob[:100], len(blob))
    assert get_range(conns, url, {}, CHUNK - 3, CHUNK + 2) == (blob[CHUNK - 3:CHUNK + 3], len(blob))


def test_get_range_sends_own_range_and_identity_encoding(upstream, blob, conns):
    url = upstream.add("/blob", blob)
    get_range(conns, url, {"Referer": "https://site.example/", "Range": "bytes=5-6",
                           "Accept-Encoding": "gzip"}, 10, 19)
    hit = upstream.hits_for("/blob")[-1]
    assert hit.range == "bytes=10-19"
    assert hit.headers["referer"] == "https://site.example/"
    assert hit.headers["accept-encoding"] == "identity"


def test_get_range_end_past_the_file_is_truncated(upstream, blob, conns):
    url = upstream.add("/blob", blob)
    body, total = get_range(conns, url, {}, len(blob) - 10, len(blob) + 1000)
    assert (body, total) == (blob[-10:], len(blob))


def test_get_range_start_past_the_file_is_empty(upstream, blob, conns):
    url = upstream.add("/blob", blob)
    assert get_range(conns, url, {}, len(blob), len(blob) + 10) == (b"", len(blob))


@pytest.mark.parametrize("location", ["/blob", "absolute"])
def test_get_range_follows_redirects(upstream, blob, conns, location):
    upstream.add("/blob", blob)
    url = upstream.add("/old", redirect=upstream.url("/blob") if location == "absolute" else location)
    assert get_range(conns, url, {}, 0, 9) == (blob[:10], len(blob))
    r, final = open_upstream(conns, url, {})
    r.read()
    assert final == upstream.url("/blob")


def test_redirect_to_another_host_drops_cookies(upstream, blob, conns):
    other = upstream.url("/blob").replace("127.0.0.1", "localhost")
    upstream.add("/blob", blob)
    url = upstream.add("/jump", redirect=other)
    get_range(conns, url, {"Cookie": "SID=secret", "Authorization": "x", "Referer": "https://a.example/"},
              0, 9)
    first, then = upstream.hits_for("/jump")[-1], upstream.hits_for("/blob")[-1]
    assert first.headers["cookie"] == "SID=secret"
    assert "cookie" not in then.headers and "authorization" not in then.headers
    assert then.headers["referer"] == "https://a.example/"


def test_redirect_on_the_same_host_keeps_cookies(upstream, blob, conns):
    upstream.add("/blob", blob)
    url = upstream.add("/jump", redirect="/blob")
    get_range(conns, url, {"Cookie": "SID=secret"}, 0, 9)
    assert upstream.hits_for("/blob")[-1].headers["cookie"] == "SID=secret"


def test_public_page_cannot_redirect_into_the_lan(upstream, blob, conns, monkeypatch):
    # pretend 127.0.0.1 is a public server and localhost is the user's router
    monkeypatch.setattr(fetch, "is_local_host", lambda host: host == "localhost")
    upstream.add("/blob", blob)
    url = upstream.add("/jump", redirect=upstream.url("/blob").replace("127.0.0.1", "localhost"))
    with pytest.raises(UpstreamError, match="local address"):
        get_range(conns, url, {}, 0, 9)
    assert not upstream.hits_for("/blob")


def test_media_on_the_lan_may_redirect_within_it(upstream, blob, conns):
    upstream.add("/blob", blob)
    url = upstream.add("/jump", redirect=upstream.url("/blob").replace("127.0.0.1", "localhost"))
    assert get_range(conns, url, {}, 0, 9)[0] == blob[:10]


def test_is_local_host():
    assert fetch.is_local_host("127.0.0.1") and fetch.is_local_host("192.168.1.1")
    assert fetch.is_local_host("169.254.1.1") and fetch.is_local_host("::1")
    assert not fetch.is_local_host("8.8.8.8") and not fetch.is_local_host("")
    assert not fetch.is_local_host("no-such-host.invalid")


def test_range_answer_longer_than_asked_is_refused(conns):
    """A hostile server answering a small range with an endless body must not fill the memory."""
    class Endless(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_response(206)
            self.send_header("Content-Range", "bytes 0-9/1000000000")
            self.end_headers()  # no length: the body runs until the socket closes
            try:
                for _ in range(64):
                    self.wfile.write(b"x" * 65536)
            except OSError:
                pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Endless)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with pytest.raises(UpstreamError, match="more than"):
            get_range(conns, f"http://127.0.0.1:{srv.server_address[1]}/x", {}, 0, 9)
    finally:
        srv.shutdown()
        srv.server_close()


def test_read_capped(conns):
    class Body:
        def __init__(self, n):
            self.n = n

        def read(self, amt):
            return b"x" * min(amt, self.n)

    assert fetch.read_capped(conns, Body(10), ("http", "h"), limit=10) == b"x" * 10
    with pytest.raises(UpstreamError, match="larger"):
        fetch.read_capped(conns, Body(11), ("http", "h"), limit=10)


def test_read_ahead_window_is_capped(fetcher):
    st = Stream(fetcher, "http://127.0.0.1:9/x", {}, "video/mp4", total=10**12, lookahead=10**12)
    queued = []
    fetcher.job = lambda stream, idx, prio: queued.append(idx)
    st._schedule(0, 0)
    assert len(queued) <= fetch.MAX_WINDOW + 1


def test_redirect_loop_gives_up(upstream, conns):
    url = upstream.add("/loop", redirect="/loop")
    with pytest.raises(UpstreamError) as e:
        get_range(conns, url, {}, 0, 9)
    assert e.value.status == 302
    assert len(upstream.hits_for("/loop")) == 6  # the first request and 5 redirects


@pytest.mark.parametrize("status", [401, 403, 410])
def test_get_range_expired(upstream, conns, status):
    url = upstream.add("/gone", status=status)
    with pytest.raises(Expired) as e:
        get_range(conns, url, {}, 0, 9)
    assert e.value.status == status


def test_get_range_not_found_is_not_expired(upstream, conns):
    url = upstream.add("/missing", status=404)
    with pytest.raises(UpstreamError) as e:
        get_range(conns, url, {}, 0, 9)
    assert not isinstance(e.value, Expired)
    assert e.value.status == 404


def test_get_range_retries_server_errors(upstream, conns):
    url = upstream.add("/busy", status=503)
    with pytest.raises(UpstreamError) as e:
        get_range(conns, url, {}, 0, 9)
    assert e.value.status == 503
    assert len(upstream.hits_for("/busy")) == 3


def test_server_without_ranges_small_file_is_returned_whole(upstream, conns):
    url = upstream.add("/small", b"x" * 1000, ranges=False)
    assert get_range(conns, url, {}, 0, CHUNK - 1) == (b"x" * 1000, 1000)


def test_server_without_ranges_large_file_raises(upstream, blob, conns):
    url = upstream.add("/nr", blob, ranges=False)
    with pytest.raises(NoRanges):
        get_range(conns, url, {}, 0, CHUNK - 1)


def test_unsupported_scheme(conns):
    with pytest.raises(UpstreamError):
        open_upstream(conns, "ftp://127.0.0.1/file", {})


def test_connections_are_reused(upstream, blob, conns):
    url = upstream.add("/blob", blob)
    get_range(conns, url, {}, 0, 9)
    first = conns.get("http", url.split("/")[2])
    get_range(conns, url, {}, 10, 19)
    assert conns.get("http", url.split("/")[2]) is first


# ---- scheduler (no worker threads: jobs stay queued so their state can be inspected) ------------

def test_lru_evicts_and_cancels_queued_jobs():
    f = Fetcher(workers=0, max_chunks=4)
    st = Stream(f, "http://127.0.0.1:9/x", {}, "video/mp4", total=10 * CHUNK)
    jobs = [f.job(st, i, READAHEAD) for i in range(6)]
    assert [j.state for j in jobs[:2]] == [CANCELLED, CANCELLED]
    assert all(j.done.is_set() for j in jobs[:2])
    assert all(j.state == QUEUED for j in jobs[2:])
    assert f.job(st, 0, DEMAND) is not jobs[0]  # a cancelled chunk is queued again on demand


def test_seek_cancels_old_readahead():
    f = Fetcher(workers=0)
    st = Stream(f, "http://127.0.0.1:9/x", {}, "video/mp4", total=64 * CHUNK, lookahead=8 * CHUNK)
    st.request(0, CHUNK - 1)
    jobs = {k[1]: j for k, j in f._cache.items()}
    assert jobs[0].prio == DEMAND
    assert sorted(i for i, j in jobs.items() if j.prio == READAHEAD) == list(range(1, 9))
    st.request(40 * CHUNK, 41 * CHUNK - 1)  # the TV jumped far ahead
    assert all(jobs[i].state == CANCELLED and jobs[i].done.is_set() for i in range(1, 9))
    assert jobs[0].state == QUEUED  # what the TV asked for is never dropped
    assert {k[1] for k in f._cache} == {0} | set(range(40, 49))


def test_drop_stream_forgets_its_chunks():
    f = Fetcher(workers=0)
    a = Stream(f, "http://127.0.0.1:9/a", {}, "video/mp4", total=4 * CHUNK)
    b = Stream(f, "http://127.0.0.1:9/b", {}, "video/mp4", total=4 * CHUNK)
    a.prefetch(0, 4 * CHUNK)
    b.prefetch(0, 4 * CHUNK)
    a.close()
    assert {k[0] for k in f._cache} == {b.sid}


# ---- Stream against the fake upstream -----------------------------------------------------------

def test_stream_reads_across_chunk_boundaries(upstream, blob, fetcher):
    st = Stream(fetcher, upstream.add("/blob", blob), {}, "video/mp4", name="t")
    assert within(10, st.ensure_total, 5) == len(blob)
    for a, b in [(0, 99), (CHUNK - 10, CHUNK + 9), (CHUNK - 1, 3 * CHUNK), (len(blob) - 5, len(blob) - 1),
                 (0, len(blob) - 1)]:
        assert within(10, st.read, a, b, 5) == blob[a:b + 1], (a, b)
    assert fetcher.bytes_in == len(blob)  # every chunk was fetched once
    assert fetcher.cached_chunks() == 4


def test_stream_with_known_total(upstream, blob, fetcher):
    st = Stream(fetcher, upstream.add("/blob", blob), {}, "video/mp4", total=len(blob))
    assert within(10, st.read, len(blob) - 100, len(blob) - 1, 5) == blob[-100:]
    assert upstream.hits_for("/blob")[0].range == f"bytes={3 * CHUNK}-{len(blob) - 1}"


def test_stream_read_past_the_end_raises(upstream, blob, fetcher):
    st = Stream(fetcher, upstream.add("/blob", blob), {}, "video/mp4")
    with pytest.raises(UpstreamError):
        within(10, st.read, len(blob), len(blob) + 10, 5)


def test_pieces_open_ended(upstream, blob, fetcher):
    st = Stream(fetcher, upstream.add("/blob", blob), {}, "video/mp4")
    total = within(10, st.ensure_total, 5)
    st.request(5, total - 1)
    pieces = within(10, lambda: list(st.pieces(5, total - 1, timeout=5)))
    assert [len(p) for p in pieces] == [CHUNK - 5, CHUNK, CHUNK, total - 3 * CHUNK]
    assert b"".join(pieces) == blob[5:]


def test_open_ended_request_does_not_queue_the_whole_file(upstream, fetcher, monkeypatch):
    small = 64 * 1024
    monkeypatch.setattr(fetch, "CHUNK", small)
    data = random.Random(3).randbytes(64 * small)
    st = Stream(fetcher, upstream.add("/many", data), {}, "video/mp4", lookahead=4 * small)
    total = within(10, st.ensure_total, 5)
    st.request(0, total - 1)
    gen = st.pieces(0, total - 1, timeout=5)
    first = within(10, next, gen)
    assert len([k for k in fetcher._cache if k[0] == st.sid]) <= 6  # a window, not 64 chunks
    assert first + within(20, lambda: b"".join(gen)) == data


def test_seeking_far_ahead_and_back_does_not_hang(upstream, blob, fetcher):
    st = Stream(fetcher, upstream.add("/blob", blob), {}, "video/mp4", lookahead=8 * CHUNK)
    st.request(0, CHUNK - 1)
    assert within(10, st.read, 0, CHUNK - 1, 5) == blob[:CHUNK]
    a = 6 * MiB
    st.request(a, len(blob) - 1)
    assert within(10, st.read, a, len(blob) - 1, 5) == blob[a:]
    st.request(100, 199)
    assert within(10, st.read, 100, 199, 5) == blob[100:200]


def test_expired_url_is_refreshed_once(upstream, blob, fetcher):
    old = upstream.add("/old", blob, forbid=1)
    new = upstream.add("/new", blob)
    calls = []

    def refresh():
        calls.append(1)
        return new + "?sig=2", {"X-Token": "fresh"}

    st = Stream(fetcher, old, {"X-Token": "stale"}, "video/mp4", refresh=refresh, name="r")
    assert within(10, st.read, 0, 99, 5) == blob[:100]
    assert calls == [1]
    assert st.url == new + "?sig=2"
    assert upstream.hits_for("/new")[0].headers["x-token"] == "fresh"
    assert within(10, st.read, CHUNK, CHUNK + 9, 5) == blob[CHUNK:CHUNK + 10]
    assert calls == [1]
    assert len(upstream.hits_for("/old")) == 1


def test_refresh_keeps_headers_when_none_are_returned(upstream, blob, fetcher):
    old = upstream.add("/old", blob, forbid=1)
    new = upstream.add("/new", blob)
    st = Stream(fetcher, old, {"X-Token": "same"}, "video/mp4", refresh=lambda: (new, None))
    assert within(10, st.read, 0, 9, 5) == blob[:10]
    assert upstream.hits_for("/new")[0].headers["x-token"] == "same"


@pytest.mark.parametrize("refresh", [None, lambda: None])
def test_expired_without_a_fresh_url_raises(upstream, blob, fetcher, refresh):
    st = Stream(fetcher, upstream.add("/old", blob, forbid=99), {}, "video/mp4", refresh=refresh)
    with pytest.raises(Expired):
        within(10, st.read, 0, 9, 5)


def test_refresh_is_not_repeated_when_the_fresh_url_fails_too(upstream, blob, fetcher):
    old = upstream.add("/old", blob, forbid=99)
    new = upstream.add("/new", blob, forbid=99)
    calls = []
    st = Stream(fetcher, old, {}, "video/mp4", refresh=lambda: calls.append(1) or (new, {}))
    with pytest.raises(Expired):
        within(10, st.read, 0, 9, 5)
    with pytest.raises(Expired):
        within(10, st.read, 0, 9, 5)
    assert calls == [1]


def test_stream_on_server_without_ranges(upstream, blob, fetcher):
    st = Stream(fetcher, upstream.add("/nr", blob, ranges=False), {}, "video/mp4")
    with pytest.raises(NoRanges):
        within(10, st.ensure_total, 5)
    assert st.no_ranges


def test_wait_times_out_instead_of_hanging():
    f = Fetcher(workers=0)  # nobody will ever fetch the chunk
    st = Stream(f, "http://127.0.0.1:9/x", {}, "video/mp4")
    with pytest.raises(TimeoutError):
        within(5, st.read, 0, 9, 0.2)
