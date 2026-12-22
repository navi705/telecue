"""hls: playlist rewriting for the proxy, variant filtering and segment sniffing."""
import pytest

from telecue_host import hls

BASE = "http://192.0.2.10:8765/tok"
PL_URL = "https://cdn.example.com/live/master.m3u8?sig=abc"

MASTER = """#EXTM3U
#EXT-X-VERSION:6
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",NAME="en",DEFAULT=YES,URI="audio/en.m3u8"
#EXT-X-STREAM-INF:BANDWIDTH=800000,RESOLUTION=640x360,AUDIO="aud"
v360/index.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=2500000,RESOLUTION=1280x720,AUDIO="aud"
v720/index.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=6000000,RESOLUTION=1920x1080,AUDIO="aud"
https://other.example.net/v1080/index.m3u8
"""

MEDIA = """#EXTM3U
#EXT-X-TARGETDURATION:4
#EXT-X-MEDIA-SEQUENCE:7
#EXT-X-MAP:URI="init.mp4"
#EXT-X-KEY:METHOD=AES-128,URI="/keys/k1.bin",IV=0x0123
#EXTINF:4.000,Title with a, comma
seg7.m4s
#EXTINF:4.000,
/abs/seg8.m4s
#EXTINF:4.000,
https://cdn2.example.com/seg9.m4s?token=1

# a comment
#EXT-X-ENDLIST
"""


def resolve_ids(text, table):
    """Map every proxied URL in a rewritten playlist back to the upstream URL."""
    prefix = BASE + "/h/"
    out = []
    for line in text.splitlines():
        for part in line.split('"'):
            if part.startswith(prefix):
                out.append(table.get(part[len(prefix):]))
    return out


# ---- UrlTable / is_playlist --------------------------------------------------------------------

def test_url_table_dedupes():
    t = hls.UrlTable()
    a = t.add("https://e.x/a")
    b = t.add("https://e.x/b")
    assert a != b
    assert t.add("https://e.x/a") == a
    assert t.get(a) == "https://e.x/a"
    assert t.get(b) == "https://e.x/b"
    assert t.get("999") is None


@pytest.mark.parametrize("body,ctype,expected", [
    (b"#EXTM3U\n#EXTINF:1,\na.ts\n", "", True),
    (b"  \n#EXTM3U\n", "text/plain", True),
    (b"whatever", "application/vnd.apple.mpegurl", True),
    (b"whatever", "audio/x-mpegURL", True),
    (b"\x47\x40\x00", "video/mp2t", False),
    (b"", None, False),
])
def test_is_playlist(body, ctype, expected):
    assert hls.is_playlist(body, ctype) is expected


# ---- rewrite -----------------------------------------------------------------------------------

def test_rewrite_media_playlist():
    table = hls.UrlTable()
    out = hls.rewrite(MEDIA, PL_URL, table, BASE)
    lines = out.splitlines()
    assert out.endswith("\n")
    # comments, tags without URIs and blank lines are untouched
    for keep in ("#EXTM3U", "#EXT-X-TARGETDURATION:4", "#EXT-X-MEDIA-SEQUENCE:7",
                 "#EXTINF:4.000,Title with a, comma", "#EXTINF:4.000,", "", "# a comment",
                 "#EXT-X-ENDLIST"):
        assert keep in lines
    assert len(lines) == len(MEDIA.splitlines())
    # every URI now points at the proxy
    assert lines[3] == f'#EXT-X-MAP:URI="{BASE}/h/{table.add("https://cdn.example.com/live/init.mp4")}"'
    assert lines[4].startswith("#EXT-X-KEY:METHOD=AES-128,URI=\"" + BASE + "/h/")
    assert lines[4].endswith('",IV=0x0123')
    assert resolve_ids(out, table) == [
        "https://cdn.example.com/live/init.mp4",
        "https://cdn.example.com/keys/k1.bin",
        "https://cdn.example.com/live/seg7.m4s",
        "https://cdn.example.com/abs/seg8.m4s",
        "https://cdn2.example.com/seg9.m4s?token=1",
    ]
    assert "seg7.m4s" not in out and "cdn" not in out


def test_rewrite_master_playlist_media_uri():
    table = hls.UrlTable()
    out = hls.rewrite(MASTER, PL_URL, table, BASE)
    lines = out.splitlines()
    media = next(l for l in lines if l.startswith("#EXT-X-MEDIA:"))
    assert media.startswith('#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",NAME="en",DEFAULT=YES,URI="' + BASE)
    stream_infs = [l for l in lines if l.startswith("#EXT-X-STREAM-INF")]
    assert stream_infs == [l for l in MASTER.splitlines() if l.startswith("#EXT-X-STREAM-INF")]
    variants = [l for l in lines if l.startswith(BASE)]
    assert [table.get(v.rsplit("/", 1)[1]) for v in variants] == [
        "https://cdn.example.com/live/v360/index.m3u8",
        "https://cdn.example.com/live/v720/index.m3u8",
        "https://other.example.net/v1080/index.m3u8",
    ]
    assert table.get(media.split('URI="')[1].rstrip('"').rsplit("/", 1)[1]) == \
        "https://cdn.example.com/live/audio/en.m3u8"


def test_rewrite_same_uri_twice_gets_one_id():
    table = hls.UrlTable()
    out = hls.rewrite("#EXTM3U\na.ts\na.ts\n", "http://h/p/x.m3u8", table, BASE)
    a, b = out.splitlines()[1:]
    assert a == b == f"{BASE}/h/0"


def test_rewrite_keeps_non_http_uris():
    text = ('#EXTM3U\n'
            '#EXT-X-KEY:METHOD=SAMPLE-AES,URI="skd://key-id-123",KEYFORMAT="com.apple.streamingkeydelivery"\n'
            '#EXT-X-KEY:METHOD=AES-128,URI="data:text/plain;base64,AAECAwQFBgcICQoLDA0ODw=="\n'
            '#EXTINF:2,\n'
            'seg.ts\n')
    table = hls.UrlTable()
    out = hls.rewrite(text, "https://e.x/a/b.m3u8", table, BASE)
    assert 'URI="skd://key-id-123"' in out
    assert 'URI="data:text/plain;base64,AAECAwQFBgcICQoLDA0ODw=="' in out
    assert out.splitlines()[-1] == f"{BASE}/h/0"
    assert table.get("0") == "https://e.x/a/seg.ts"
    assert table.get("1") is None


def test_rewrite_strips_whitespace_around_uri_lines():
    table = hls.UrlTable()
    out = hls.rewrite("#EXTM3U\r\n  seg.ts  \r\n", "https://e.x/p/l.m3u8", table, BASE)
    assert out == f"#EXTM3U\n{BASE}/h/0\n"
    assert table.get("0") == "https://e.x/p/seg.ts"


# ---- filter_variants ---------------------------------------------------------------------------

def variant_uris(text):
    lines = text.splitlines()
    return [lines[i + 1] for i, l in enumerate(lines) if l.startswith("#EXT-X-STREAM-INF")]


def test_filter_variants_drops_taller():
    out = hls.filter_variants(MASTER, 720)
    assert variant_uris(out) == ["v360/index.m3u8", "v720/index.m3u8"]
    assert out.splitlines()[0] == "#EXTM3U"
    assert any(l.startswith("#EXT-X-MEDIA:") for l in out.splitlines())


def test_filter_variants_keeps_all_when_they_fit():
    assert variant_uris(hls.filter_variants(MASTER, 2160)) == variant_uris(MASTER)


def test_filter_variants_keeps_the_smallest_when_none_fit():
    assert variant_uris(hls.filter_variants(MASTER, 240)) == ["v360/index.m3u8"]


def test_filter_variants_keeps_variants_without_resolution():
    text = ("#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=64000\naudio.m3u8\n"
            "#EXT-X-STREAM-INF:BANDWIDTH=9000000,RESOLUTION=3840x2160\nuhd.m3u8\n")
    assert variant_uris(hls.filter_variants(text, 1080)) == ["audio.m3u8"]


def test_filter_variants_leaves_media_playlists_alone():
    assert hls.filter_variants(MEDIA, 360) == MEDIA


# ---- drop_stub ---------------------------------------------------------------------------------

def vod(*durations, end=True, before_last=""):
    """A media playlist with one segment for each duration, as YouTube writes them."""
    out = ["#EXTM3U", "#EXT-X-VERSION:3", "#EXT-X-PLAYLIST-TYPE:VOD", "#EXT-X-TARGETDURATION:6"]
    for n, d in enumerate(durations):
        if before_last and n == len(durations) - 1:
            out.append(before_last)
        out += [f"#EXTINF:{d},", f"https://rr1.example.com/videoplayback/sq/{n}/file/seg.ts"]
    return "\n".join(out + (["#EXT-X-ENDLIST"] if end else [])) + "\n"


@pytest.mark.parametrize("stub", ["0.015", "0.058", "0.0", "0"])
def test_drop_stub_takes_the_tail_that_holds_no_picture(stub):
    assert hls.drop_stub(vod("5.12", "1.84", stub)) == vod("5.12", "1.84")


def test_drop_stub_takes_the_tags_of_the_stub_with_it():
    assert hls.drop_stub(vod("5.12", "1.84", "0.015", before_last="#EXT-X-DISCONTINUITY")) == vod("5.12", "1.84")


@pytest.mark.parametrize("text", [
    vod("5.12", "1.84", "0.1"),              # short, but a real end
    vod("5.12", "0.015", "1.84"),            # only the last segment counts
    vod("5.12", "1.84", "0.015", end=False),  # live: more segments follow
    vod("0.015"),                            # never the only segment
    MASTER,
    "",
])
def test_drop_stub_leaves_everything_else_alone(text):
    assert hls.drop_stub(text) == text


# ---- first_media_playlist / first_segment ------------------------------------------------------

def test_first_media_playlist():
    assert hls.first_media_playlist(MASTER, PL_URL) == "https://cdn.example.com/live/v360/index.m3u8"
    assert hls.first_media_playlist(MEDIA, PL_URL) is None


def test_first_segment():
    assert hls.first_segment(MEDIA, PL_URL) == ("https://cdn.example.com/live/seg7.m4s", True)
    ts = "#EXTM3U\n#EXTINF:6,\n\n  ../ts/s0.ts \n#EXTINF:6,\ns1.ts\n"
    assert hls.first_segment(ts, "http://h/a/b/pl.m3u8") == ("http://h/a/ts/s0.ts", False)


def test_first_segment_of_an_empty_playlist():
    assert hls.first_segment("#EXTM3U\n#EXT-X-MAP:URI=\"i.mp4\"\n", "http://h/x.m3u8") == (None, True)
    assert hls.first_segment("#EXTM3U\n", "http://h/x.m3u8") == (None, False)


# ---- segment_hints -----------------------------------------------------------------------------

FMP4 = {"hlsSegmentFormat": "fmp4", "hlsVideoSegmentFormat": "fmp4"}
TS = {"hlsSegmentFormat": "ts", "hlsVideoSegmentFormat": "mpeg2_ts"}
AAC = {"hlsSegmentFormat": "aac"}


@pytest.mark.parametrize("head,has_map,expected", [
    (b"\x47\x40\x00\x10" + bytes(184), False, TS),
    (b"ID3\x04\x00" + bytes(20), False, AAC),
    (b"\xff\xf1\x50\x80", False, AAC),           # ADTS, MPEG-4, no CRC
    (b"\xff\xf9\x50\x80", False, AAC),           # ADTS, MPEG-2, no CRC
    (b"\xff\xf0\x50\x80", False, AAC),           # ADTS, MPEG-4, CRC present
    (b"\xff\xf8\x50\x80", False, AAC),           # ADTS, MPEG-2, CRC present
    (b"\xff\xfb\x90\x00", False, FMP4),          # MP3 frame: layer bits are not 00, not ADTS
    (b"\x00\x00\x00\x18ftypiso6", False, FMP4),
    (b"\x47\x40\x00\x10", True, FMP4),           # EXT-X-MAP wins over sniffing
    (b"", False, FMP4),
    (b"\xff", False, FMP4),
])
def test_segment_hints(head, has_map, expected):
    assert hls.segment_hints(head, has_map) == expected
