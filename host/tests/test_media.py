"""media.py: direct vs proxied progressive files, and DASH preparation against the fake upstream."""
import time
import xml.etree.ElementTree as ET

import pytest

from support import MiB, request, within
from synth import make_mp4, make_webm
from telecue_host import media
from telecue_host.formats import Plan
from telecue_host.media import prepare, prepare_dash, prepare_hls, prepare_progressive
from telecue_host.mediaparse import ParseError

NS = {"d": "urn:mpeg:dash:schema:mpd:2011"}


class FakeMedia:
    def __init__(self, cookie="", duration=12.5):
        self.cookie = cookie
        self.duration = duration
        self.asked = []

    def cookie_header(self, url):
        self.asked.append(url)
        return self.cookie


class Refresh:
    def __init__(self):
        self.calls = []

    def __call__(self, format_id):
        self.calls.append(format_id)
        return None


def progressive(url, **fmt):
    return Plan("progressive", single={"format_id": "18", "url": url, "ext": "mp4", "height": 360, **fmt})


# ---- progressive --------------------------------------------------------------------------------

@pytest.mark.parametrize("headers", [None, {}, {"User-Agent": "Mozilla/5.0", "Accept": "*/*",
                                                "Sec-Fetch-Mode": "navigate"}])
def test_progressive_is_direct_without_special_headers(fetcher, proxy, headers):
    media = FakeMedia()
    plan = progressive("https://cdn.example/v.mp4", http_headers=headers)
    p = prepare_progressive(1, ("k", 1), media, plan, fetcher, Refresh(), warm=False)
    assert p.direct_url == "https://cdn.example/v.mp4"
    assert p.session is None
    assert p.url(proxy) == "https://cdn.example/v.mp4"
    assert p.content_type == "video/mp4"
    assert media.asked == ["https://cdn.example/v.mp4"]


@pytest.mark.parametrize("name", ["Referer", "Cookie", "Authorization", "Origin", "referer", "COOKIE"])
def test_progressive_header_forces_the_proxy(fetcher, proxy, name):
    plan = progressive("https://cdn.example/v.mp4", http_headers={name: "x", "User-Agent": "UA"})
    p = prepare_progressive(1, ("k", 1), FakeMedia(), plan, fetcher, Refresh(), warm=False)
    assert p.direct_url is None
    assert p.path == "/f/p"
    assert p.url(proxy) == proxy.base(p.session) + "/f/p"
    st = p.session.streams["p"]
    assert st.url == "https://cdn.example/v.mp4"
    assert st.headers == {name: "x", "User-Agent": "UA"}


def test_progressive_cookie_from_the_jar_forces_the_proxy(fetcher, proxy):
    plan = progressive("https://cdn.example/v.mp4", http_headers={"User-Agent": "UA"})
    p = prepare_progressive(1, ("k", 1), FakeMedia(cookie="sid=1"), plan, fetcher, Refresh(), warm=False)
    assert p.direct_url is None
    assert p.session.streams["p"].headers == {"User-Agent": "UA", "Cookie": "sid=1"}


def test_progressive_proxy_can_be_forced(fetcher, proxy):
    p = prepare_progressive(1, ("k", 1), FakeMedia(), progressive("https://cdn.example/v.mp4"), fetcher,
                            Refresh(), allow_direct=False, warm=False)
    assert p.direct_url is None
    assert p.url(proxy).endswith("/f/p")


@pytest.mark.parametrize("ext,mime", [("mp4", "video/mp4"), ("webm", "video/webm"),
                                      ("mkv", "video/x-matroska"), (None, "video/mp4")])
def test_progressive_mime(fetcher, ext, mime):
    plan = progressive("https://cdn.example/v", ext=ext)
    assert prepare_progressive(1, (), FakeMedia(), plan, fetcher, Refresh(), warm=False).content_type == mime
    proxied = prepare_progressive(1, (), FakeMedia(), plan, fetcher, Refresh(), allow_direct=False,
                                  warm=False)
    assert proxied.content_type == mime
    assert proxied.session.streams["p"].mime == mime


def test_progressive_through_the_proxy(upstream, blob, fetcher, proxy):
    url = upstream.add("/file.mp4", blob)
    refresh = Refresh()
    plan = progressive(url, http_headers={"Referer": "https://site.example/"}, filesize=len(blob))
    p = prepare_progressive(1, ("k", 1), FakeMedia(), plan, fetcher, refresh, warm=True)
    proxy.add(p.session)
    r = request(p.url(proxy), {"Range": "bytes=0-99"})
    assert (r.status, r.body) == (206, blob[:100])
    assert r.headers["content-type"] == "video/mp4"
    assert all(h.headers["referer"] == "https://site.example/" for h in upstream.hits_for("/file.mp4"))
    p.session.streams["p"].refresh()
    assert refresh.calls == ["18"]


# ---- DASH ---------------------------------------------------------------------------------------

def dash_plan(vurl, aurl, video, audio, sizes=True):
    v = {"format_id": "137", "url": vurl, "ext": "mp4", "vcodec": "avc1.640028", "acodec": "none",
         "width": 1920, "height": 1080, "fps": 30, "tbr": 4000.0,
         "filesize": len(video.data) if sizes else None}
    a = {"format_id": "251", "url": aurl, "ext": "webm", "vcodec": "none", "acodec": "opus",
         "asr": 48000, "tbr": 130.0, "filesize": len(audio.data) if sizes else None}
    return Plan("dash", video=v, audio=a)


def representations(mpd):
    root = ET.fromstring(mpd)
    out = {}
    for aset in root.iterfind("d:Period/d:AdaptationSet", NS):
        reps = aset.findall("d:Representation", NS)
        assert len(reps) == 1
        out[aset.get("contentType")] = (aset, reps[0])
    return root, out


@pytest.mark.parametrize("sizes", [True, False])
def test_prepare_dash(upstream, fetcher, proxy, sizes):
    video = make_mp4(mdat_size=300_000)
    audio = make_webm(cues_last=True, cluster_size=3 * MiB)  # the Cues are in the second 2 MiB chunk
    vurl = upstream.add("/v.mp4", video.data)
    aurl = upstream.add("/a.webm", audio.data)
    refresh = Refresh()
    plan = dash_plan(vurl, aurl, video, audio, sizes)

    p = within(20, prepare_dash, 1, ("k", 1), FakeMedia(duration=12.5), plan, fetcher, refresh)

    assert p.content_type == "application/dash+xml"
    assert p.path == "/manifest.mpd"
    assert p.direct_url is None
    assert p.url(proxy) == f"http://127.0.0.1:{proxy.port}/{p.session.token}/manifest.mpd"
    root, reps = representations(p.session.mpd)
    assert root.get("mediaPresentationDuration") == "PT12.500S"
    assert set(reps) == {"video", "audio"}
    for kind, synth, path in (("video", video, "f/v"), ("audio", audio, "f/a")):
        aset, rep = reps[kind]
        assert rep.findtext("d:BaseURL", namespaces=NS) == path
        seg = rep.find("d:SegmentBase", NS)
        assert seg.get("indexRange") == f"{synth.index[0]}-{synth.index[1]}"
        assert seg.find("d:Initialization", NS).get("range") == f"0-{synth.init_end}"
    assert reps["video"][0].get("mimeType") == "video/mp4"
    assert reps["audio"][0].get("mimeType") == "audio/webm"
    assert reps["video"][1].get("codecs") == "avc1.640028"
    assert reps["audio"][1].get("codecs") == "opus"

    p.session.streams["v"].refresh()
    p.session.streams["a"].refresh()
    assert refresh.calls == ["137", "251"]

    # The TV's view: manifest first, then the init and index ranges it names.
    proxy.add(p.session)
    r = request(p.url(proxy))
    assert r.status == 200
    assert r.body.decode() == p.session.mpd
    base = p.url(proxy).rsplit("/", 1)[0]
    r = request(f"{base}/f/v", {"Range": f"bytes=0-{video.init_end}"})
    assert (r.status, r.body) == (206, video.data[:video.init_end + 1])
    a, b = audio.index
    r = request(f"{base}/f/a", {"Range": f"bytes={a}-{b}"})
    assert (r.status, r.body) == (206, audio.data[a:b + 1])


def test_prepare_dash_via_prepare(upstream, fetcher, proxy):
    video, audio = make_mp4(), make_webm()
    plan = dash_plan(upstream.add("/v.mp4", video.data), upstream.add("/a.webm", audio.data), video, audio)
    p = within(20, prepare, 1, ("k", 1), FakeMedia(), plan, fetcher, Refresh(), 1080)
    assert p.path == "/manifest.mpd"
    assert set(p.session.streams) == {"v", "a"}


def test_prepare_dash_with_unparsable_video_closes_the_session(upstream, fetcher):
    video, audio = make_mp4(), make_webm()
    vurl = upstream.add("/v.mp4", b"\x00garbage" * 1000)
    plan = dash_plan(vurl, upstream.add("/a.webm", audio.data), video, audio, sizes=False)
    with pytest.raises(ParseError):
        within(20, prepare_dash, 1, ("k", 1), FakeMedia(), plan, fetcher, Refresh())
    assert not fetcher._cache  # both streams were dropped


def test_wait_available_sleeps_until_youtube_allows_the_stream():
    t = time.monotonic()
    media.wait_available([{"available_at": time.time() + 0.3}, None, {}])
    assert time.monotonic() - t >= 0.3


def test_wait_available_returns_at_once_for_past_or_missing_times():
    t = time.monotonic()
    media.wait_available([{"available_at": time.time() - 100}, {"available_at": None}, None])
    media.wait_available([])
    assert time.monotonic() - t < 0.1



# ---- hls ----------------------------------------------------------------------------------------

PLAYLIST = "#EXTM3U\n#EXT-X-TARGETDURATION:5\n#EXTINF:5.0,\nseg/1.ts\n#EXTINF:5.0,\nseg/2.ts\n#EXT-X-ENDLIST\n"
TS_HINTS = {"hlsSegmentFormat": "ts", "hlsVideoSegmentFormat": "mpeg2_ts"}


@pytest.mark.parametrize("ranges", [True, False])  # YouTube's servers ignore Range for a segment
def test_hls_tells_the_tv_what_the_segments_are(upstream, ranges):
    segment = b"\x47" + bytes(187) + b"\x47" + bytes(40_000)
    upstream.add("/v/seg/1.ts", segment, ranges=ranges)
    url = upstream.add("/v/index.m3u8", PLAYLIST.encode(), content_type="application/vnd.apple.mpegurl")
    plan = Plan("hls", single={"format_id": "96", "url": url, "height": 1080})
    p = prepare_hls(1, ("k", 1), FakeMedia(), plan, 1080)
    assert (p.content_type, p.path, p.extra) == ("application/x-mpegURL", "/h/index", TS_HINTS)
    assert p.session.hls_root == url and p.session.hls_max_height == 1080
    assert [h.range for h in upstream.hits_for("/v/seg/1.ts")][0] == "bytes=0-187"
    assert not upstream.hits_for("/v/seg/2.ts")


def test_hls_still_loads_when_the_first_segment_cannot_be_read(upstream):
    upstream.add("/v/seg/1.ts", status=404)
    url = upstream.add("/v/index.m3u8", PLAYLIST.encode())
    plan = Plan("hls", single={"format_id": "96", "url": url, "height": 1080})
    p = prepare_hls(1, ("k", 1), FakeMedia(), plan, 1080)
    assert p.extra == {} and p.session.hls_root == url
