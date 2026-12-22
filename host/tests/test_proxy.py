"""proxy.py: the LAN HTTP server, end to end with urllib against the local fake upstream."""
import http.client
import random
import socket
import time
import urllib.error
import urllib.parse

import pytest

from support import request
from telecue_host.fetch import CHUNK, Stream
from telecue_host.proxy import Session


def add_session(proxy, streams=None, **attrs):
    s = Session("test")
    s.streams = streams or {}
    for k, v in attrs.items():
        setattr(s, k, v)
    proxy.add(s)
    return s


@pytest.fixture
def base(upstream, blob, fetcher, proxy):
    """Proxy base URL of a session whose stream "v" is the 7 MiB blob."""
    st = Stream(fetcher, upstream.add("/blob", blob), {}, "video/mp4", name="v")
    return proxy.base(add_session(proxy, {"v": st}))


# ---- files with Range ------------------------------------------------------------------------------

def test_whole_file(base, blob):
    r = request(base + "/f/v", timeout=20)
    assert r.status == 200
    assert r.body == blob
    assert r.headers["content-length"] == str(len(blob))
    assert r.headers["accept-ranges"] == "bytes"
    assert r.headers["content-type"] == "video/mp4"
    assert r.headers["access-control-allow-origin"] == "*"
    assert "content-range" not in r.headers


@pytest.mark.parametrize("a,b", [(100, 199), (0, 0), (CHUNK - 5, CHUNK + 4), (CHUNK, 3 * CHUNK + 7)])
def test_range(base, blob, a, b):
    r = request(base + "/f/v", {"Range": f"bytes={a}-{b}"})
    assert r.status == 206
    assert r.headers["content-range"] == f"bytes {a}-{b}/{len(blob)}"
    assert r.headers["content-length"] == str(b - a + 1)
    assert r.body == blob[a:b + 1]


def test_range_end_is_clamped_to_the_file(base, blob):
    r = request(base + "/f/v", {"Range": f"bytes={len(blob) - 10}-{len(blob) * 2}"})
    assert r.status == 206
    assert r.headers["content-range"] == f"bytes {len(blob) - 10}-{len(blob) - 1}/{len(blob)}"
    assert r.body == blob[-10:]


def test_open_ended_range(base, blob):
    a = len(blob) - CHUNK - 1000
    r = request(base + "/f/v", {"Range": f"bytes={a}-"})
    assert r.status == 206
    assert r.headers["content-range"] == f"bytes {a}-{len(blob) - 1}/{len(blob)}"
    assert r.body == blob[a:]


def test_suffix_range(base, blob):
    r = request(base + "/f/v", {"Range": "bytes=-100"})
    assert r.status == 206
    assert r.headers["content-range"] == f"bytes {len(blob) - 100}-{len(blob) - 1}/{len(blob)}"
    assert r.body == blob[-100:]


@pytest.mark.parametrize("rng", ["bytes={n}-", "bytes={n}-{m}", "bytes=500-100", "bytes=-0"])
def test_unsatisfiable_range(base, blob, rng):
    r = request(base + "/f/v", {"Range": rng.format(n=len(blob), m=len(blob) + 5)})
    assert r.status == 416
    assert r.headers["content-range"] == f"bytes */{len(blob)}"
    assert r.body == b""


def test_head(base, blob):
    r = request(base + "/f/v", method="HEAD")
    assert (r.status, r.body) == (200, b"")
    assert r.headers["content-length"] == str(len(blob))
    r = request(base + "/f/v", {"Range": "bytes=10-19"}, method="HEAD")
    assert (r.status, r.body) == (206, b"")
    assert r.headers["content-range"] == f"bytes 10-19/{len(blob)}"


def test_options(base):
    r = request(base + "/f/v", method="OPTIONS")
    assert r.status == 204
    assert "GET" in r.headers["access-control-allow-methods"]


def test_keep_alive_serves_several_requests_on_one_connection(base, blob):
    u = urllib.parse.urlsplit(base)
    conn = http.client.HTTPConnection(u.netloc, timeout=10)
    try:
        for a in (0, CHUNK, 5000):
            conn.request("GET", u.path + "/f/v", headers={"Range": f"bytes={a}-{a + 99}"})
            r = conn.getresponse()
            assert (r.status, r.read()) == (206, blob[a:a + 100])
    finally:
        conn.close()


def test_bytes_out_is_counted(base, proxy):
    request(base + "/f/v", {"Range": "bytes=0-999"})
    deadline = time.monotonic() + 2  # the server thread counts after the client has the body
    while proxy.bytes_out < 1000 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert proxy.bytes_out == 1000
    assert proxy.last_request > 0


# ---- routing and access -----------------------------------------------------------------------------

@pytest.mark.parametrize("path", ["/f/zz", "/f", "/nothing", "/h/0"])
def test_unknown_paths_in_a_session(base, path):
    assert request(base + path).status == 404


def test_unknown_token(proxy):
    root = f"http://127.0.0.1:{proxy.port}"
    assert request(root + "/not-a-token/f/v").status == 404
    assert request(root + "/").status == 404
    assert request(root + "/x").status == 404


def test_removed_session_is_gone(upstream, blob, fetcher, proxy):
    st = Stream(fetcher, upstream.add("/blob", blob), {}, "video/mp4")
    s = add_session(proxy, {"v": st})
    assert request(proxy.base(s) + "/f/v", method="HEAD").status == 200
    proxy.remove(s)
    assert request(proxy.base(s) + "/f/v", method="HEAD").status == 404
    proxy.remove(None)  # harmless


def refused(url):
    """The proxy drops the connection without an answer."""
    with pytest.raises((urllib.error.URLError, http.client.HTTPException, ConnectionError)):
        request(url, method="HEAD")
    return True


def test_ip_allowlist(base, proxy):
    proxy.allow("10.9.9.9")
    assert refused(base + "/f/v")
    proxy.allow("10.9.9.9", "127.0.0.1")
    assert request(base + "/f/v", method="HEAD").status == 200
    proxy.allow(None)  # nobody named: nobody gets in (the TV is not known yet)
    assert refused(base + "/f/v")


def test_connection_flood_is_capped(base, proxy):
    s = proxy._httpd
    held = [socket.create_connection(("127.0.0.1", proxy.port)) for _ in range(s.max_connections)]
    try:
        deadline = time.monotonic() + 5
        while s._slots._value and time.monotonic() < deadline:
            time.sleep(0.02)
        assert s._slots._value == 0  # every slot is taken by an idle socket
        assert refused(base + "/f/v")
    finally:
        for c in held:
            c.close()
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:  # the idle sockets go away and the slots come back
        try:
            if request(base + "/f/v", method="HEAD").status == 200:
                break
        except (urllib.error.URLError, http.client.HTTPException, ConnectionError):
            time.sleep(0.1)
    else:
        pytest.fail("the proxy did not recover")


def test_manifest(proxy):
    s = add_session(proxy, mpd='<?xml version="1.0"?><MPD/>')
    r = request(proxy.base(s) + "/manifest.mpd")
    assert r.status == 200
    assert r.headers["content-type"] == "application/dash+xml"
    assert r.headers["cache-control"] == "no-store"
    assert r.body == b'<?xml version="1.0"?><MPD/>'
    r = request(proxy.base(s) + "/manifest.mpd", method="HEAD")
    assert (r.status, r.body) == (200, b"")
    assert request(proxy.base(add_session(proxy)) + "/manifest.mpd").status == 404


def test_base_uses_the_listening_address(proxy):
    s = add_session(proxy)
    assert proxy.base(s) == f"http://127.0.0.1:{proxy.port}/{s.token}"


def test_restart_on_the_same_ip_is_a_no_op(proxy):
    port = proxy.port
    proxy.start("127.0.0.1")
    assert proxy.port == port


# ---- upstream quirks ------------------------------------------------------------------------------

def test_server_without_ranges_is_relayed_whole(upstream, blob, fetcher, proxy):
    st = Stream(fetcher, upstream.add("/nr", blob, ranges=False), {}, "video/mp4")
    s = add_session(proxy, {"v": st})
    for _ in range(2):  # the second request goes straight to the relay (no_ranges is remembered)
        r = request(proxy.base(s) + "/f/v", {"Range": "bytes=100-199"}, timeout=20)
        assert r.status == 200
        assert r.body == blob
    assert st.no_ranges


def test_upstream_failure_is_502(upstream, fetcher, proxy):
    st = Stream(fetcher, upstream.add("/missing", status=404), {}, "video/mp4")
    s = add_session(proxy, {"v": st})
    assert request(proxy.base(s) + "/f/v").status == 502


# ---- HLS ------------------------------------------------------------------------------------------

MASTER = """#EXTM3U
#EXT-X-VERSION:6
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",NAME="en",URI="audio/index.m3u8"
#EXT-X-STREAM-INF:BANDWIDTH=800000,RESOLUTION=640x360,AUDIO="aud"
low/index.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=6000000,RESOLUTION=1920x1080,AUDIO="aud"
{high}
"""

MEDIA = """#EXTM3U
#EXT-X-TARGETDURATION:4
#EXT-X-MEDIA-SEQUENCE:0
#EXTINF:4.0,
seg0.ts
#EXTINF:4.0,
/hls/low/seg1.ts
#EXT-X-ENDLIST
"""


@pytest.fixture
def hls_site(upstream):
    rnd = random.Random(5)
    segs = [b"\x47" + rnd.randbytes(188 * 50 - 1) for _ in range(2)]
    upstream.add("/hls/master.m3u8", MASTER.format(high=upstream.url("/hls/high/index.m3u8")).encode(),
                 content_type="application/vnd.apple.mpegurl")
    upstream.add("/hls/low/index.m3u8", MEDIA.encode(), content_type="application/octet-stream")
    upstream.add("/hls/low/seg0.ts", segs[0], content_type="video/mp2t")
    upstream.add("/hls/low/seg1.ts", segs[1], content_type="video/mp2t")
    return segs


def uris(text):
    """Every URI in a playlist: plain lines and URI="..." attributes."""
    out = []
    for line in text.splitlines():
        if line.startswith("#"):
            if 'URI="' in line:
                out.append(line.split('URI="', 1)[1].split('"', 1)[0])
        elif line.strip():
            out.append(line.strip())
    return out


def test_hls_playlists_are_rewritten_and_segments_relayed(upstream, proxy, hls_site):
    s = add_session(proxy, hls_root=upstream.url("/hls/master.m3u8"), hls_max_height=720,
                    headers={"Referer": "https://site.example/"})
    base = proxy.base(s)

    r = request(base + "/h/index")
    assert r.status == 200
    assert r.headers["content-type"] == "application/vnd.apple.mpegurl"
    master = r.body.decode()
    assert "1920x1080" not in master  # filtered by hls_max_height
    assert "#EXT-X-VERSION:6" in master
    found = uris(master)
    assert len(found) == 2  # the audio rendition and the 360p variant
    assert all(u.startswith(base + "/h/") for u in found)
    assert s.table.get(found[0].rsplit("/", 1)[1]) == upstream.url("/hls/audio/index.m3u8")

    variant = found[1]
    r = request(variant)
    assert r.status == 200
    media = r.body.decode()
    assert "#EXTINF:4.0," in media and "#EXT-X-ENDLIST" in media
    segs = uris(media)
    assert len(segs) == 2
    assert all(u.startswith(base + "/h/") for u in segs)
    assert [s.table.get(u.rsplit("/", 1)[1]) for u in segs] == [
        upstream.url("/hls/low/seg0.ts"), upstream.url("/hls/low/seg1.ts")]

    for url, expected in zip(segs, hls_site):
        r = request(url)
        assert r.status == 200
        assert r.headers["content-type"] == "video/mp2t"
        assert r.body == expected

    r = request(segs[0], {"Range": "bytes=188-375"})
    assert r.status == 206
    assert r.headers["content-range"] == f"bytes 188-375/{len(hls_site[0])}"
    assert r.body == hls_site[0][188:376]

    assert all(h.headers.get("referer") == "https://site.example/" for h in upstream.hits)


def test_hls_the_tv_never_sees_the_stub_youtube_ends_a_playlist_with(upstream, proxy):
    text = "#EXTM3U\n#EXTINF:5.12,\na.ts\n#EXTINF:1.84,\nb.ts\n#EXTINF:0.015,\nstub.ts\n#EXT-X-ENDLIST\n"
    upstream.add("/yt/index.m3u8", text.encode(), content_type="application/vnd.apple.mpegurl")
    s = add_session(proxy, hls_root=upstream.url("/yt/index.m3u8"))
    media = request(proxy.base(s) + "/h/index").body.decode()
    assert [s.table.get(u.rsplit("/", 1)[1]) for u in uris(media)] == [
        upstream.url("/yt/a.ts"), upstream.url("/yt/b.ts")]
    assert "#EXTINF:0.015" not in media and media.endswith("#EXT-X-ENDLIST\n")


def test_hls_without_height_limit_keeps_all_variants(upstream, proxy, hls_site):
    s = add_session(proxy, hls_root=upstream.url("/hls/master.m3u8"))
    master = request(proxy.base(s) + "/h/index").body.decode()
    assert "1920x1080" in master
    assert len(uris(master)) == 3


def test_hls_playlist_recognised_by_its_body(upstream, proxy):
    upstream.add("/live/playlist", b"#EXTM3U\n#EXTINF:2,\nchunk-1\n", content_type="text/plain")
    s = add_session(proxy, hls_root=upstream.url("/live/playlist"))
    r = request(proxy.base(s) + "/h/index")
    assert r.headers["content-type"] == "application/vnd.apple.mpegurl"
    assert uris(r.body.decode()) == [proxy.base(s) + "/h/0"]
    assert s.table.get("0") == upstream.url("/live/chunk-1")


def test_hls_head(upstream, proxy, hls_site):
    s = add_session(proxy, hls_root=upstream.url("/hls/master.m3u8"))
    r = request(proxy.base(s) + "/h/index", method="HEAD")
    assert (r.status, r.body) == (200, b"")
    assert int(r.headers["content-length"]) > 0


def test_hls_unknown_ids_and_no_root(upstream, proxy, hls_site):
    s = add_session(proxy, hls_root=upstream.url("/hls/master.m3u8"))
    assert request(proxy.base(s) + "/h/999").status == 404
    assert request(proxy.base(add_session(proxy)) + "/h/index").status == 404


def test_hls_upstream_error_is_relayed(upstream, proxy):
    upstream.add("/hls/gone.m3u8", status=410)
    s = add_session(proxy, hls_root=upstream.url("/hls/gone.m3u8"))
    assert request(proxy.base(s) + "/h/index").status == 410
