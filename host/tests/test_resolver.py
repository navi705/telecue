import time

import pytest

from telecue_host import resolver


@pytest.mark.parametrize("url, site", [
    ("https://www.youtube.com/watch?v=aqz-KE-bpKQ", "youtube.com"),
    ("https://m.youtube.com/watch?v=x", "m.youtube.com"),
    ("https://WWW.Example.COM:8443/a", "example.com"),
    ("http://vimeo.com/123", "vimeo.com"),
    ("not a url", ""),
    ("", ""),
])
def test_site_of(url, site):
    assert resolver.site_of(url) == site


def test_expiry_from_formats():
    info = {"formats": [{"url": "https://a.example/x"},
                        {"url": "https://rr1.googlevideo.com/videoplayback?expire=1797686376&ip=x"}]}
    assert resolver._expiry(info) == 1797686376.0


def test_expiry_skips_bad_values():
    info = {"formats": [{"url": "https://a.example/v?expire=soon"}, {"url": "https://b.example/v?expire=42"}]}
    assert resolver._expiry(info) == 42.0


def test_expiry_single_format_info():
    assert resolver._expiry({"url": "https://a.example/v?expire=100"}) == 100.0


@pytest.mark.parametrize("info", [{}, {"formats": [{"url": None}, {}]}, {"formats": []},
                                  {"url": "https://a.example/v?expire="}])
def test_expiry_unknown_is_short(info):
    t = time.time()
    assert t + 19 * 60 <= resolver._expiry(info) <= time.time() + 21 * 60


@pytest.mark.parametrize("info, url, vid", [
    ({"extractor_key": "Youtube", "id": "aqz-KE-bpKQ"}, "https://www.youtube.com/watch?v=aqz-KE-bpKQ", "aqz-KE-bpKQ"),
    ({"ie_key": "Youtube", "id": "aqz-KE-bpKQ"}, "aqz-KE-bpKQ", "aqz-KE-bpKQ"),
    ({"extractor_key": "YoutubeTab", "id": "PLxyz-not-a-video-id"}, "https://www.youtube.com/playlist?list=PLx", None),
    ({"extractor_key": "Generic"}, "https://www.youtube.com/watch?v=aqz-KE-bpKQ&t=10", "aqz-KE-bpKQ"),
    ({}, "https://music.youtube.com/watch?v=aqz-KE-bpKQ", "aqz-KE-bpKQ"),
    ({}, "https://youtu.be/aqz-KE-bpKQ", "aqz-KE-bpKQ"),
    ({}, "https://youtu.be/aqz-KE-bpKQ?si=abc", "aqz-KE-bpKQ"),
    ({}, "https://www.youtube.com/watch?v=short", None),
    ({}, "https://youtu.be/", None),
    ({}, "https://notyoutube.example/watch?v=aqz-KE-bpKQ", None),
    ({"extractor_key": "Vimeo", "id": "12345678901"}, "https://vimeo.com/12345678901", None),
])
def test_youtube_id(info, url, vid):
    assert resolver._youtube_id(info, url) == vid


@pytest.mark.parametrize("raw, clean", [
    ("ERROR: [youtube] aqz-KE-bpKQ: Video unavailable\nThis video is private", "Video unavailable"),
    ("ERROR: [generic] Unable to download webpage: HTTP Error 404", "Unable to download webpage: HTTP Error 404"),
    ("[youtube:tab] PLabc: This playlist does not exist", "This playlist does not exist"),
    ("plain message", "plain message"),
    ("\x1b[0;31mERROR:\x1b[0m [soundcloud] someone/some-track: Unable to download JSON metadata: HTTP Error 404",
     "Unable to download JSON metadata: HTTP Error 404"),
    ("ERROR: [example] a1B2c3: Failed to parse JSON (caused by X); please report this issue on "
     "https://github.com/yt-dlp/yt-dlp/issues?q= , filling out the template. Confirm you are on the "
     "latest version using  yt-dlp -U", "Failed to parse JSON (caused by X)"),
    ("ERROR: Unsupported URL: https://player.example/seria/1", "no video found on this page (the site is not supported)"),
])
def test_clean_error(raw, clean):
    assert resolver._clean_error(Exception(raw)) == clean


def test_clean_error_truncates():
    assert len(resolver._clean_error(Exception("x" * 1000))) == 300


def test_media_cookie_header():
    m = resolver.Media(url="https://a.example/")
    assert m.cookie_header("https://a.example/v") == ""

    class Jar:
        def get_cookie_header(self, url):
            return "a=b"

    class BadJar:
        def get_cookie_header(self, url):
            raise RuntimeError("boom")

    m.cookiejar = Jar()
    assert m.cookie_header("https://a.example/v") == "a=b"
    m.cookiejar = BadJar()
    assert m.cookie_header("https://a.example/v") == ""


# ---- playlists and mixes opened at a video --------------------------------------------------------

@pytest.mark.parametrize("url, lid", [
    ("https://www.youtube.com/watch?v=LKJjNN3iSxI&list=RDM1TsLsfAu7s&index=3", "RDM1TsLsfAu7s"),
    ("https://music.youtube.com/watch?v=LKJjNN3iSxI&list=RDAMVMx", "RDAMVMx"),
    ("https://youtu.be/LKJjNN3iSxI?list=PLabc_-1", "PLabc_-1"),
    ("https://www.youtube.com/watch?v=LKJjNN3iSxI", None),
    ("https://www.youtube.com/playlist?list=PLabc", None),        # resolve() expands those itself
    ("https://www.youtube.com/watch?v=LKJjNN3iSxI&list=WL", None),  # needs a login
    ("https://www.youtube.com/watch?v=LKJjNN3iSxI&list=LL", None),
    ("https://www.youtube.com/watch?v=LKJjNN3iSxI&list=a%20b", None),
    ("https://example.com/watch?v=LKJjNN3iSxI&list=RDx", None),
])
def test_list_id(url, lid):
    assert resolver.list_id(url) == lid


def test_is_mix():
    assert resolver.is_mix("RDM1TsLsfAu7s") and not resolver.is_mix("PLabc") and not resolver.is_mix(None)


class FakeYDL:
    calls = []
    info = None

    def __init__(self, opts):
        self.opts = opts

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def extract_info(self, url, download=False):
        FakeYDL.calls.append((url, self.opts["playliststart"], self.opts["playlistend"],
                              self.opts["noplaylist"]))
        return FakeYDL.info


def flat(ids, start=1):
    return {"_type": "playlist", "title": "Mix - a", "extractor_key": "YoutubeTab", "entries": [
        {"_type": "url", "ie_key": "Youtube", "id": i, "url": f"https://www.youtube.com/watch?v={i}",
         "title": f"t {i}", "duration": 100, "playlist_index": start + k} for k, i in enumerate(ids)]}


@pytest.fixture
def ydl(monkeypatch):
    import yt_dlp
    FakeYDL.calls = []
    monkeypatch.setattr(yt_dlp, "YoutubeDL", FakeYDL)
    return FakeYDL


def test_mix_after_drops_the_current_video(ydl):
    ydl.info = flat(["LKJjNN3iSxI", "M1TsLsfAu7s", "e0PuIWamf28"])
    m = resolver.playlist_after("https://www.youtube.com/watch?v=LKJjNN3iSxI&list=RDM1TsLsfAu7s&index=3")
    assert [e.youtube_id for e in m.entries] == ["M1TsLsfAu7s", "e0PuIWamf28"]
    assert m.title == "Mix - a"
    assert ydl.calls[0][1:] == (1, 51, False)   # a mix starts at the video it was opened at


def test_playlist_after_starts_at_the_index(ydl):
    ydl.info = flat(["LKJjNN3iSxI", "M1TsLsfAu7s"], start=7)
    m = resolver.playlist_after("https://www.youtube.com/watch?v=LKJjNN3iSxI&list=PLabc&index=7", limit=10)
    assert [(e.youtube_id, e.playlist_index) for e in m.entries] == [("M1TsLsfAu7s", 8)]
    assert ydl.calls[0][1:] == (7, 17, False)


def test_playlist_after_keeps_everything_when_the_video_is_missing(ydl):
    ydl.info = flat(["M1TsLsfAu7s", "e0PuIWamf28"])
    m = resolver.playlist_after("https://www.youtube.com/watch?v=LKJjNN3iSxI&list=PLabc")
    assert len(m.entries) == 2


def test_playlist_after_refuses_other_links(ydl):
    with pytest.raises(resolver.ResolveError):
        resolver.playlist_after("https://www.youtube.com/watch?v=LKJjNN3iSxI")
    assert ydl.calls == []


class FakeResolve:
    """resolver.resolve stand-in: links in `ok` resolve, the others fail with their error."""

    def __init__(self, ok, errors=None):
        self.ok, self.errors, self.calls = set(ok), errors or {}, []

    def __call__(self, url, referer=None):
        self.calls.append((url, referer))
        if url in self.ok:
            return resolver.Media(url=url, title="index", site=resolver.site_of(url), referer=referer)
        raise resolver.ResolveError(self.errors.get(url, resolver.UNSUPPORTED))


PAGE = "https://videos.example/watch/1"
STREAM = ("https://cdn.example/hls/master.m3u8", "https://player.example/", "media")
PLAYER = ("https://player.example/embed/1", PAGE, "player")


@pytest.fixture
def page_rig(monkeypatch):
    def make(ok, known=False, errors=None):
        fake = FakeResolve(ok, errors)
        monkeypatch.setattr(resolver, "resolve", fake)
        monkeypatch.setattr(resolver, "has_extractor", lambda url: known)
        monkeypatch.setattr(resolver, "crosses_into_lan", lambda a, b: "192.168." in b)
        return fake
    return make


def test_a_page_without_alts_is_resolved_alone(page_rig):
    fake = page_rig({PAGE})
    assert resolver.resolve_page(PAGE, None, None).url == PAGE
    assert fake.calls == [(PAGE, None)]


def test_an_unknown_page_plays_the_stream_its_player_loaded(page_rig):
    fake = page_rig({STREAM[0], PAGE})
    m = resolver.resolve_page(PAGE, None, [STREAM, PLAYER])
    assert fake.calls == [(STREAM[0], STREAM[1])]  # the stream first, with the player's Referer
    assert m.url == STREAM[0] and m.referer == STREAM[1]
    assert m.title is None and m.site == "videos.example"  # the page's title and site stay


def test_a_known_page_is_tried_before_what_was_found_on_it(page_rig):
    fake = page_rig({PAGE, STREAM[0]}, known=True)
    assert resolver.resolve_page(PAGE, None, [STREAM]).url == PAGE
    assert fake.calls == [(PAGE, None)]


def test_an_embedded_player_keeps_its_own_title(page_rig):
    fake = page_rig({PLAYER[0]})
    m = resolver.resolve_page(PAGE, None, [STREAM, PLAYER])
    assert [c[0] for c in fake.calls] == [STREAM[0], PLAYER[0]]
    assert m.title == "index" and m.site == "player.example"


def test_when_everything_fails_the_most_telling_error_is_shown(page_rig):
    page_rig(set(), errors={STREAM[0]: "HTTP Error 403: Forbidden"})
    with pytest.raises(resolver.ResolveError, match="403"):
        resolver.resolve_page(PAGE, None, [STREAM, PLAYER])
    page_rig(set())
    with pytest.raises(resolver.ResolveError, match="not supported"):
        resolver.resolve_page(PAGE, None, [PLAYER])


def test_links_on_a_public_page_never_lead_into_the_lan(page_rig):
    lan = ("http://192.168.1.1/index.m3u8", None, "media")
    fake = page_rig({lan[0], PAGE})
    assert resolver.resolve_page(PAGE, None, [lan]).url == PAGE
    assert [c[0] for c in fake.calls] == [PAGE]


def test_the_alts_stop_after_the_deadline(page_rig, monkeypatch):
    fake = page_rig({PAGE})
    clock = iter([0.0, 0.0, resolver.ALTS_DEADLINE + 1])
    monkeypatch.setattr(resolver.time, "time", lambda: next(clock, 999.0))
    assert resolver.resolve_page(PAGE, None, [STREAM, PLAYER]).url == PAGE
    assert [c[0] for c in fake.calls] == [STREAM[0], PAGE]


def test_has_extractor_ignores_the_generic_one():
    assert resolver.has_extractor("https://www.youtube.com/watch?v=dQw4w9WgXcQ")
    assert not resolver.has_extractor("https://videos.example/watch/1")
