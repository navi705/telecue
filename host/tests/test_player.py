"""Queue and playback logic, with a fake TV, proxy and resolver (no network, no threads)."""
import itertools
import json
import time
from types import SimpleNamespace

import pytest

from telecue_host import resolver
from telecue_host.devices import MediaSnapshot
from telecue_host.media import Prepared
from telecue_host.player import CommandError, Item, Player, public_https, start_time_of
from telecue_host.resolver import Media

MIB = 1024 * 1024


class SyncPool:
    def submit(self, fn, *args):
        fn(*args)


class FakeInfo:
    friendly_name = "Living room"
    host = "10.0.0.5"


class FakeDevices:
    def __init__(self):
        self.found = True

    def list(self):
        return [{"uuid": "u1", "name": "Living room", "model": "TV", "host": "10.0.0.5"}]

    def find(self, uuid=None, timeout=8):
        return FakeInfo() if self.found else None

    def connect(self, info):
        class CC:
            def wait(self, timeout=None):
                pass
        return CC()


class FakeDevice:
    uuid, name, host = "u1", "Living room", "10.0.0.5"

    def __init__(self, cc, post):
        self.post = post
        self.calls = []

    def __getattr__(self, name):
        def record(*args, **kwargs):
            self.calls.append((name, args))
        return record

    def loads(self):
        return [c[1] for c in self.calls if c[0] == "load"]


class FakeSession:
    _n = 0

    def __init__(self):
        FakeSession._n += 1
        self.token = f"tok{FakeSession._n}"


class FakeProxy:
    def __init__(self):
        self.ip, self.port = None, 8000
        self.removed = []
        self.allowed = set()

    def start(self, ip):
        self.ip = "10.0.0.2"

    def allow(self, *ips):
        self.allowed = set(ips)

    def base(self, session):
        return f"http://{self.ip}:{self.port}/{session.token}"

    def add(self, session):
        pass

    def remove(self, session):
        self.removed.append(session)


def video(fid, codec, height=2160, fps=60):
    return {"format_id": fid, "url": f"https://cdn/{fid}", "protocol": "https", "ext": "mp4",
            "vcodec": codec, "acodec": "none", "height": height, "fps": fps, "tbr": 10000,
            "filesize": 100 * MIB}


AUDIO = {"format_id": "140", "url": "https://cdn/140", "protocol": "https", "ext": "m4a",
         "vcodec": "none", "acodec": "mp4a.40.2", "abr": 128, "filesize": 3 * MIB}


def youtube_media(url, vid="dQw4w9WgXcQ", duration=200):
    info = {"formats": [video("401", "av01.0.13M.08"), video("315", "vp09.00.51.08"), AUDIO],
            "duration": duration}
    return Media(url=url, title=f"title of {url}", duration=duration, site="youtube.com",
                 youtube_id=vid, info=info, expires_at=time.time() + 6 * 3600)


class Harness:
    def __init__(self, resolve=None, segments=None, more=None, pool=None, hotkeys=None):
        self.sent = []
        self.more_calls = []
        self.more = more
        self.resolved = []
        self.alts = []
        self.segments = segments
        self.proxy = FakeProxy()
        self.devices = FakeDevices()
        self.resolve = resolve or (lambda url, referer: youtube_media(url))
        self.p = Player(self.sent.append, self.devices, self.proxy, fetcher=None,
                        resolve_fn=self._resolve, prepare_fn=self._prepare,
                        sponsor_fn=lambda vid, cats: self.segments,
                        device_factory=FakeDevice, pool=pool or SyncPool(),
                        more_fn=self._more if more else None, hotkeys=hotkeys)

    def _more(self, url):
        self.more_calls.append(url)
        return self.more(url)

    def _resolve(self, url, referer, alts=None):
        self.resolved.append(url)
        self.alts.append(alts)
        return self.resolve(url, referer)

    def _prepare(self, item_id, key, media, plan, fetcher, refresh, max_height, allow_direct, warm):
        return Prepared(item_id, key, plan, "application/dash+xml", session=FakeSession(),
                        path="/manifest.mpd")

    def cmd(self, cmd, **kw):
        self.sent.clear()
        self.p.post("cmd", {"id": 1, "cmd": cmd, **kw})
        self.p.drain()
        return next(m for m in self.sent if m.get("type") == "result")

    @property
    def dev(self):
        return self.p.device

    def last_load(self):
        return self.dev.loads()[-1]

    def tv(self, state, pos=0.0, idle_reason=None, content_id=None, duration=200.0):
        cid = content_id or self.p.loaded.content_id
        self.p.post("media", MediaSnapshot(state, idle_reason, pos, duration, cid, 1.0, time.time()))
        self.p.drain()

    def state(self):
        self.p.drain()
        return self.p.snapshot()

    def toasts(self):
        return [m["code"] for m in self.sent if m.get("type") == "toast"]


@pytest.fixture
def h():
    return Harness()


def test_first_item_plays_at_once(h):
    r = h.cmd("enqueue", url="https://youtu.be/a", where="end")
    assert r["ok"]
    url, ctype, meta, start, extra = h.last_load()
    assert url.startswith("http://10.0.0.2:8000/") and url.endswith("/manifest.mpd")
    assert ctype == "application/dash+xml"
    assert meta["title"] == "title of https://youtu.be/a"
    assert h.state()["player"]["state"] == "LOADING"
    h.tv("PLAYING", 1)
    s = h.state()
    assert s["player"]["state"] == "PLAYING"
    assert s["queue"]["items"][0]["label"] == "4K60 AV1"


def test_queue_advances_on_finish(h):
    h.cmd("enqueue", url="https://youtu.be/a", where="end")
    h.tv("PLAYING", 1)
    h.cmd("enqueue", url="https://youtu.be/b", where="end")
    h.cmd("enqueue", url="https://youtu.be/c", where="next")
    assert len(h.dev.loads()) == 1
    assert [i["url"] for i in h.state()["queue"]["items"]] == [
        "https://youtu.be/a", "https://youtu.be/c", "https://youtu.be/b"]
    h.tv("IDLE", 200, "FINISHED")
    assert h.p.cur == 1
    assert len(h.dev.loads()) == 2
    h.tv("PLAYING", 0)
    h.tv("IDLE", 200, "FINISHED")
    assert h.p.cur == 2
    h.tv("PLAYING", 0)
    h.tv("IDLE", 200, "FINISHED")
    assert h.p.loaded is None and h.p.want is None
    assert h.state()["player"]["state"] == "IDLE"


def test_play_now_interrupts(h):
    h.cmd("enqueue", url="https://youtu.be/a", where="end")
    h.tv("PLAYING", 50)
    h.cmd("enqueue", url="https://youtu.be/b", where="now")
    assert h.p.cur == 1 and len(h.dev.loads()) == 2


def test_next_prev_jump_remove(h):
    for u in "abcd":
        h.cmd("enqueue", url=f"https://youtu.be/{u}", where="end")
    h.tv("PLAYING", 1)
    h.cmd("next")
    assert h.p.cur == 1
    h.tv("PLAYING", 2)
    h.cmd("prev")  # near the start: previous item
    assert h.p.cur == 0
    h.tv("PLAYING", 60)
    h.cmd("prev")  # well into the item: restart it
    assert h.p.cur == 0 and h.dev.calls[-1] == ("seek", (0,))
    ids = [i["id"] for i in h.state()["queue"]["items"]]
    h.cmd("jump", item=ids[3])
    assert h.p.cur == 3
    h.tv("PLAYING", 1)
    loads = len(h.dev.loads())
    h.cmd("remove", item=ids[1])
    assert h.p.cur == 2 and len(h.dev.loads()) == loads
    h.cmd("remove", item=ids[3])  # the playing one, nothing after it: stop
    assert h.p.cur == 1 and h.p.loaded is None
    assert h.dev.calls[-1][0] == "stop"


def test_move_keeps_current(h):
    for u in "abc":
        h.cmd("enqueue", url=f"https://youtu.be/{u}", where="end")
    ids = [i["id"] for i in h.state()["queue"]["items"]]
    h.cmd("move", item=ids[2], index=0)
    items = h.state()["queue"]["items"]
    assert [i["id"] for i in items] == [ids[2], ids[0], ids[1]]
    assert items[h.p.cur]["id"] == ids[0]


def test_clear_keeps_current(h):
    for u in "abc":
        h.cmd("enqueue", url=f"https://youtu.be/{u}", where="end")
    h.cmd("next")
    h.cmd("clear")
    items = h.state()["queue"]["items"]
    assert len(items) == 1 and items[0]["url"] == "https://youtu.be/b" and h.p.cur == 0


def test_codec_fallback_before_first_frame(h):
    h.cmd("enqueue", url="https://youtu.be/a", where="end")
    h.tv("IDLE", 0, "ERROR")
    assert len(h.dev.loads()) == 2
    assert h.p.loaded.prepared.plan.label == "4K60 VP9"
    assert "tv_retry" in h.toasts()
    h.tv("PLAYING", 1)
    assert h.state()["player"]["state"] == "PLAYING"


def test_error_after_start_skips(h):
    h.cmd("enqueue", url="https://youtu.be/a", where="end")
    h.cmd("enqueue", url="https://youtu.be/b", where="end")
    h.tv("PLAYING", 1)
    h.tv("IDLE", 30, "ERROR")
    assert h.p.cur == 1
    assert h.state()["queue"]["items"][0]["error"]


def test_resolve_failure_skips_to_next(h):
    def resolve(url, referer):
        if url.endswith("/bad"):
            raise RuntimeError("Video unavailable")
        return youtube_media(url)

    h = Harness(resolve)
    h.cmd("enqueue", url="https://youtu.be/a", where="end")
    h.tv("PLAYING", 1)
    h.cmd("enqueue", url="https://youtu.be/bad", where="end")
    h.cmd("enqueue", url="https://youtu.be/c", where="end")
    h.tv("IDLE", 200, "FINISHED")
    assert h.p.cur == 2
    assert h.p.loaded.item_id == h.p.items[2].id
    assert h.p.items[1].error == "Video unavailable"


def test_links_found_inside_a_page_go_with_it_to_the_resolver(h):
    alts = [{"url": "https://cdn.example/a.m3u8", "referer": "https://player.example/", "kind": "media"},
            {"url": "javascript:alert(1)", "kind": "media"},
            {"url": "https://player.example/e/1", "referer": "ftp://x.example/", "kind": "player"},
            {"url": "https://x.example/", "kind": "ad"}, "junk"]
    h.cmd("enqueue", url="https://youtu.be/a", where="end", alts=alts)
    assert h.alts == [[("https://cdn.example/a.m3u8", "https://player.example/", "media"),
                       ("https://player.example/e/1", None, "player")]]
    h.alts.clear()
    h.cmd("enqueue", url="https://youtu.be/b", where="now", alts="junk")
    assert h.alts == [None]


def test_the_stream_found_on_a_page_is_fetched_with_its_referer():
    def resolve(url, referer):
        m = youtube_media("https://youtu.be/a")
        m.url, m.referer, m.title, m.youtube_id = "https://cdn.example/a.m3u8", "https://player.example/", None, None
        return m

    h = Harness(resolve)
    h.cmd("enqueue", url="https://videos.example/1", title="Episode 1", where="end",
          alts=[{"url": "https://cdn.example/a.m3u8", "referer": "https://player.example/", "kind": "media"}])
    item = h.p.items[0]
    assert (item.url, item.referer, item.title, item.alts) == (
        "https://cdn.example/a.m3u8", "https://player.example/", "Episode 1", None)


def test_a_failed_page_names_its_item_in_the_toast():
    def resolve(url, referer):
        raise RuntimeError("no video")

    h = Harness(resolve)
    r = h.cmd("enqueue", url="https://videos.example/1", where="end")
    toast = next(m for m in h.sent if m.get("type") == "toast")
    assert toast["code"] == "resolve_failed" and toast["params"]["item"] == r["item"]
    assert toast["params"]["no_video"] is False  # yt-dlp found the page but failed for its own reason


@pytest.mark.parametrize("error, code", [
    (resolver.SIGN_IN, "sign_in"), (resolver.SIGN_IN_FAILED, "sign_in_failed"), ("no video", "resolve_failed")])
def test_a_needed_sign_in_gets_its_own_toast(error, code):
    def resolve(url, referer):
        raise resolver.ResolveError(error)

    h = Harness(resolve)
    h.cmd("enqueue", url="https://youtu.be/a", where="end")
    assert next(m for m in h.sent if m.get("type") == "toast")["code"] == code


def test_found_cookies_reach_the_lookup_that_asked(h):
    got = []
    h.p.account = SimpleNamespace(answer=lambda *a: got.append(a))
    assert h.cmd("cookies_found", rid=3, cookies=[{"name": "n"}])["ok"]
    assert got == [(3, [{"name": "n"}])]


def test_playlist_expands(h):
    def resolve(url, referer):
        if "list=" in url:
            return Media(url=url, title="Mix", entries=[
                Media(url=f"https://www.youtube.com/watch?v={c * 11}", title=c) for c in "xyz"])
        return youtube_media(url)

    h = Harness(resolve)
    h.cmd("enqueue", url="https://www.youtube.com/playlist?list=PL1", where="end")
    items = h.state()["queue"]["items"]
    assert [i["title"] for i in items] == ["title of https://www.youtube.com/watch?v=xxxxxxxxxxx", "y", "z"]
    assert h.p.cur == 0 and len(h.dev.loads()) == 1
    assert "added_playlist" in h.toasts()


def test_external_takeover(h):
    h.cmd("enqueue", url="https://youtu.be/a", where="end")
    h.tv("PLAYING", 10)
    h.tv("PLAYING", 0, content_id="https://other.example/video.mp4")
    s = h.state()
    assert h.p.loaded is None
    assert s["player"]["external"] is True and s["player"]["state"] == "PLAYING"
    h.cmd("pause")
    assert h.dev.calls[-1][0] == "pause"


def test_cancelled_does_not_advance(h):
    h.cmd("enqueue", url="https://youtu.be/a", where="end")
    h.cmd("enqueue", url="https://youtu.be/b", where="end")
    h.tv("PLAYING", 10)
    h.tv("IDLE", 10, "CANCELLED")
    assert h.p.cur == 0 and h.p.loaded is None


def test_sponsorblock_skips_once():
    h = Harness(segments=[(10.0, 25.0, "sponsor")])
    h.cmd("enqueue", url="https://youtu.be/a", where="end")
    h.tv("PLAYING", 5)
    assert "sb" in h.p._timers
    h.tv("PLAYING", 10.1)
    assert ("seek", (25.0,)) in h.dev.calls
    seeks = h.dev.calls.count(("seek", (25.0,)))
    h.tv("PLAYING", 10.2)  # the TV reports an old position once more: no second skip
    assert h.dev.calls.count(("seek", (25.0,))) == seeks


def test_next_item_prepared_before_end(h):
    h.cmd("enqueue", url="https://youtu.be/a", where="end")
    h.cmd("enqueue", url="https://youtu.be/b", where="end")
    h.tv("PLAYING", 150)  # 50 s left: inside the window
    h.p._fire_timers(time.monotonic() + 10)
    h.p.drain()
    nxt = h.p.items[1]
    assert nxt.id in h.p._prepared
    h.tv("IDLE", 200, "FINISHED")
    assert h.p.loaded.item_id == nxt.id
    assert h.resolved.count("https://youtu.be/b") == 1


def test_loop_plays_the_same_item_again(h):
    h.cmd("enqueue", url="https://youtu.be/a?t=30", where="end")
    h.cmd("enqueue", url="https://youtu.be/b", where="end")
    assert h.state()["loop"] is False
    h.cmd("loop", on=True)
    assert h.state()["loop"] is True
    first = h.p.items[0]
    h.tv("PLAYING", 150)  # 50 s left: the same item is warmed, not the one after it
    h.p._fire_timers(time.monotonic() + 10)
    h.p.drain()
    assert list(h.p._prepared) == [first.id]
    for _ in range(3):
        h.tv("IDLE", 200, "FINISHED")
        assert h.p.loaded.item_id == first.id and h.p.cur == 0
        assert h.last_load()[3] == 0  # from the start, not from ?t=30 or where it ended
        h.tv("PLAYING", 1)
    assert h.resolved.count("https://youtu.be/a?t=30") == 1
    h.cmd("loop", on=False)
    h.tv("IDLE", 200, "FINISHED")
    assert h.p.cur == 1


def test_loop_off_drops_the_warmed_repeat(h):
    h.cmd("enqueue", url="https://youtu.be/a", where="end")
    h.cmd("loop", on=True)
    h.tv("PLAYING", 150)
    h.p._fire_timers(time.monotonic() + 10)
    h.p.drain()
    assert h.p._prepared
    h.cmd("loop", on=False)
    assert not h.p._prepared
    h.tv("IDLE", 200, "FINISHED")
    assert h.p.loaded is None and h.p.want is None


def test_next_leaves_a_looped_item(h):
    h.cmd("enqueue", url="https://youtu.be/a", where="end")
    h.cmd("enqueue", url="https://youtu.be/b", where="end")
    h.cmd("loop", on=True)
    h.tv("PLAYING", 5)
    h.cmd("next")
    assert h.p.cur == 1
    h.tv("PLAYING", 5)
    h.tv("IDLE", 200, "FINISHED")
    assert h.p.cur == 1  # the loop now holds the new item


def test_a_looped_item_that_fails_does_not_repeat(h):
    h.cmd("enqueue", url="https://youtu.be/a", where="end")
    h.cmd("enqueue", url="https://youtu.be/b", where="end")
    h.cmd("loop", on=True)
    h.tv("PLAYING", 5)
    h.tv("IDLE", 5, "ERROR")
    assert h.p.cur == 1


def test_an_item_picked_before_the_end_is_not_skipped(h):
    for n in "abc":
        h.cmd("enqueue", url=f"https://youtu.be/{n}", where="end")
    h.tv("PLAYING", 198)
    h.p._resolving.add(h.p.items[1].id)  # the next one takes a while to resolve
    h.p.items[1].media = None
    h.cmd("next")
    h.tv("IDLE", 200, "FINISHED")  # the old one ends meanwhile
    assert h.p.cur == 1 and h.p.want.item_id == h.p.items[1].id


def test_quality_override_reloads_at_position(h):
    h.cmd("enqueue", url="https://youtu.be/a", where="end")
    h.tv("PLAYING", 42)
    item = h.state()["queue"]["items"][0]
    assert {c["id"] for c in item["choices"]} >= {"401", "315"}
    h.cmd("quality", item=item["id"], format="315")
    url, ctype, meta, start, extra = h.last_load()
    assert h.p.loaded.prepared.plan.video["format_id"] == "315"
    assert start == pytest.approx(42, abs=1)


def test_stop_remembers_position(h):
    h.cmd("enqueue", url="https://youtu.be/a", where="end")
    h.tv("PLAYING", 80)
    h.cmd("stop")
    assert h.p.loaded is None
    h.cmd("play")
    assert h.last_load()[3] == pytest.approx(80, abs=1)


def test_start_time_from_url(h):
    h.cmd("enqueue", url="https://youtu.be/a?t=95", where="end")
    assert h.last_load()[3] == 95


def test_tv_not_found(h):
    h.devices.found = False
    h.cmd("enqueue", url="https://youtu.be/a", where="end")
    assert "tv_not_found" in h.toasts()
    assert h.p.want is None


def test_bad_commands(h):
    assert not h.cmd("enqueue", url="file:///etc/passwd")["ok"]
    assert not h.cmd("enqueue", url="https://x", where="sideways")["ok"]
    assert not h.cmd("seek", time="soon")["ok"]
    assert not h.cmd("nope")["ok"]
    assert not h.cmd("jump", item=999)["ok"]


@pytest.mark.parametrize("url,expected", [
    ("https://youtu.be/x?t=90", 90), ("https://www.youtube.com/watch?v=x&t=1m30s", 90),
    ("https://youtu.be/x?t=1h2m3s", 3723), ("https://example.com/v.mp4#t=12.5", 12.5),
    ("https://youtu.be/x", 0), ("https://youtu.be/x?t=abc", 0),
])
def test_start_time_of(url, expected):
    assert start_time_of(url) == expected


# ---- YouTube mixes and playlists ---------------------------------------------------------------

MIX_URL = "https://www.youtube.com/watch?v=aaaaaaaaaaa&list=RDmix&index=3"


def fake_list(count=30, title="Mix - a", start=0):
    """more_fn: every call returns the next `count` new videos."""
    n = itertools.count(start)

    def more(url):
        ids = [f"v{next(n):010d}" for _ in range(count)]
        return Media(url=url, title=title, entries=[
            Media(url=f"https://www.youtube.com/watch?v={i}", title=i, youtube_id=i,
                  playlist_index=k + 4) for k, i in enumerate(ids)])
    return more


class HoldMorePool(SyncPool):
    """Runs everything at once except playlist fetches, which wait for release()."""
    def __init__(self):
        self.held = []

    def submit(self, fn, *args):
        if fn.__name__ == "fetch_more":
            self.held.append(fn)
        else:
            fn(*args)

    def release(self):
        held, self.held = self.held, []
        for fn in held:
            fn()


def titles(h):
    return [i["title"] for i in h.state()["queue"]["items"]]


def test_mix_link_queues_what_follows():
    h = Harness(more=fake_list())
    h.cmd("enqueue", url=MIX_URL, where="now")
    assert h.more_calls == [MIX_URL]
    assert len(h.p.items) == 1 + 25
    assert h.p.cur == 0 and len(h.dev.loads()) == 1
    assert "added_playlist" in h.toasts()
    assert h.p.items[1].url == "https://www.youtube.com/watch?v=v0000000000"
    assert h.p.items[1].source == "RDmix"
    assert h.p.items[1].more_url == "https://www.youtube.com/watch?v=v0000000000&list=RDmix"


def test_mix_continues_near_its_end():
    h = Harness(more=fake_list())
    h.cmd("enqueue", url=MIX_URL, where="now")
    h.tv("PLAYING", 1)
    h.cmd("jump", item=h.p.items[21].id)
    assert len(h.more_calls) == 1           # 4 videos left: not yet
    h.cmd("jump", item=h.p.items[23].id)
    assert h.more_calls[1] == "https://www.youtube.com/watch?v=v0000000024&list=RDmix"
    assert len(h.p.items) == 1 + 25 + 25
    assert h.p.items[26].title == "v0000000030"
    assert h.toasts().count("added_playlist") == 0   # only the first batch is announced


def test_mix_goes_right_after_its_last_video_not_after_the_users_items():
    h = Harness(more=fake_list(count=3))
    h.cmd("enqueue", url=MIX_URL, where="now")
    h.tv("PLAYING", 1)
    h.cmd("enqueue", url="https://youtu.be/mine", where="end")
    # the mix has 3 videos queued, the user's item comes after them; the next batch goes between
    assert titles(h)[4:] == ["title of https://youtu.be/mine"]
    h.cmd("next")
    assert titles(h)[4:] == ["v0000000003", "v0000000004", "v0000000005", "title of https://youtu.be/mine"]


def test_mix_skips_videos_already_queued():
    h = Harness(more=lambda url: Media(url=url, title="Mix", entries=[
        Media(url="https://www.youtube.com/watch?v=dQw4w9WgXcQ", youtube_id="dQw4w9WgXcQ"),
        Media(url="https://www.youtube.com/watch?v=bbbbbbbbbbb", youtube_id="bbbbbbbbbbb"),
        Media(url="https://www.youtube.com/watch?v=bbbbbbbbbbb", youtube_id="bbbbbbbbbbb")]))
    h.cmd("enqueue", url=MIX_URL, where="now")   # resolves as dQw4w9WgXcQ
    assert [it.youtube_id for it in h.p.items] == ["dQw4w9WgXcQ", "bbbbbbbbbbb"]
    h.cmd("next")
    assert len(h.more_calls) == 2
    assert len(h.p.items) == 2      # nothing new: the mix ends here
    h.cmd("prev")
    h.cmd("next")
    assert len(h.more_calls) == 2   # and is not asked again


def test_playlist_continuation_keeps_the_index():
    h = Harness(more=fake_list(count=3))
    h.cmd("enqueue", url="https://www.youtube.com/watch?v=aaaaaaaaaaa&list=PLabc&index=3", where="now")
    assert h.p.items[-1].more_url == "https://www.youtube.com/watch?v=v0000000002&list=PLabc&index=6"


def test_plain_video_links_fetch_nothing():
    h = Harness(more=fake_list())
    h.cmd("enqueue", url="https://www.youtube.com/watch?v=aaaaaaaaaaa", where="now")
    h.cmd("enqueue", url="https://youtu.be/b?list=WL", where="end")   # Watch later needs a login
    assert h.more_calls == []


def test_cleared_queue_is_not_refilled():
    h = Harness(more=fake_list())
    h.cmd("enqueue", url=MIX_URL, where="now")
    h.cmd("clear")
    assert len(h.p.items) == 1
    h.cmd("enqueue", url="https://youtu.be/b", where="end")
    assert len(h.more_calls) == 1


def test_first_fetch_failure_is_reported_once():
    def more(url):
        raise RuntimeError("This playlist does not exist")
    h = Harness(more=more)
    h.cmd("enqueue", url=MIX_URL, where="now")
    assert "playlist_failed" in h.toasts()
    h.tv("PLAYING", 1)
    assert len(h.more_calls) == 1


def test_later_fetch_failure_is_retried(monkeypatch):
    calls = itertools.count()
    good = fake_list(count=2)

    def more(url):
        if next(calls) == 1:
            raise RuntimeError("HTTP Error 503")
        return good(url)
    h = Harness(more=more)
    h.cmd("enqueue", url=MIX_URL, where="now")
    h.tv("PLAYING", 1)
    assert len(h.more_calls) == 2 and len(h.p.items) == 3 and "playlist_failed" not in h.toasts()
    h.tv("PLAYING", 2)
    assert len(h.more_calls) == 2          # waits before trying again
    monkeypatch.setattr(h.p, "_more_retry_at", 0.0)
    h.tv("PLAYING", 3)
    assert len(h.more_calls) == 3 and len(h.p.items) == 5


def test_queue_that_ran_dry_plays_the_late_batch():
    pool = HoldMorePool()
    h = Harness(more=fake_list(count=2), pool=pool)
    h.cmd("enqueue", url=MIX_URL, where="now")
    pool.release()
    h.p.drain()
    h.tv("PLAYING", 1)
    h.cmd("jump", item=h.p.items[2].id)      # the last one: a fetch starts and hangs
    h.tv("PLAYING", 1)
    assert pool.held
    h.tv("IDLE", 200, "FINISHED")
    assert h.p.loaded is None and h.p.want is None
    pool.release()
    h.p.drain()
    assert h.p.cur == 3 and h.p._active()


def test_stopped_queue_does_not_start_on_a_late_batch():
    pool = HoldMorePool()
    h = Harness(more=fake_list(count=2), pool=pool)
    h.cmd("enqueue", url=MIX_URL, where="now")
    pool.release()
    h.p.drain()
    h.cmd("jump", item=h.p.items[2].id)
    h.tv("PLAYING", 1)
    h.cmd("stop")
    pool.release()
    h.p.drain()
    assert len(h.p.items) == 5 and h.p.want is None and h.p.loaded is None


# ---- audio --------------------------------------------------------------------------------------

OPUS = {"format_id": "251", "url": "https://cdn/251", "protocol": "https", "ext": "webm",
        "vcodec": "none", "acodec": "opus", "abr": 135, "filesize": 3 * MIB}


def test_opus_is_dropped_only_after_every_video_codec_failed():
    def resolve(url, referer):
        m = youtube_media(url)
        m.info["formats"] = [video("401", "av01.0.13M.08"), video("315", "vp09.00.51.08"),
                             video("137", "avc1.640028", 1080, 30), AUDIO, OPUS]
        return m
    h = Harness(resolve)
    h.cmd("enqueue", url="https://youtu.be/a", where="end")
    seen = []
    for _ in range(4):
        plan = h.p.loaded.prepared.plan
        seen.append((plan.video["format_id"], plan.audio["format_id"]))
        if len(seen) < 4:
            h.tv("IDLE", 0, "ERROR")
    assert seen == [("401", "251"), ("315", "251"), ("137", "251"), ("137", "140")]
    h.tv("PLAYING", 1)
    assert h.state()["player"]["state"] == "PLAYING"


# ---- review fixes -------------------------------------------------------------------------------

def test_huge_queue_state_stays_under_chromes_limit(h):
    long_url = "https://example.com/" + "x" * 8000
    h.cmd("enqueue", url="https://youtu.be/a", where="end")
    for _ in range(1500):
        h.p.items.append(Item(long_url, "t" * 300))
    snap = h.p.snapshot()
    body = json.dumps(snap, ensure_ascii=False, separators=(",", ":")).encode()
    assert len(body) < 1024 * 1024
    assert snap["queue"]["items"][1]["url"] == long_url          # near the current one: complete
    assert snap["queue"]["items"][-1]["url"] is None             # far: title is enough


def test_a_failing_send_does_not_stop_the_player(h):
    h.cmd("enqueue", url="https://youtu.be/a", where="end")

    def broken(msg):
        raise ValueError("message too large")
    h.p.send = broken
    h.p._dirty = True
    h.p._flush(force=True)   # logs, does not raise


def test_automatic_device_keeps_the_connected_tv(h):
    h.cmd("settings", settings={"device": "u1"})
    h.cmd("enqueue", url="https://youtu.be/a", where="end")
    dev = h.dev
    h.cmd("settings", settings={"device": None})
    assert h.dev is dev and "stop" not in [c[0] for c in dev.calls]


@pytest.mark.parametrize("url, ok", [
    ("https://i.ytimg.com/vi/x/hq.jpg", True),
    ("https://cdn.example.com/a.jpg", True),
    ("http://cdn.example.com/a.jpg", False),
    ("https://192.168.1.1/a.jpg", False),
    ("https://10.0.0.5/a.jpg", False),
    ("https://127.0.0.1/a.jpg", False),
    ("https://[::1]/a.jpg", False),
    ("https://localhost/a.jpg", False),
    ("https://router.lan/a.jpg", False),
    ("https://tv.local/a.jpg", False),
    ("https://8.8.8.8/a.jpg", True),
    ("javascript:alert(1)", False),
    (None, False),
])
def test_public_https(url, ok):
    assert public_https(url) is ok


# ---- playlists read from the user's page ------------------------------------------------------------

def page_entries(ids, lid="RDmix"):
    return [{"url": f"https://www.youtube.com/watch?v={i}&list={lid}", "title": f"page {i}", "dur": 125}
            for i in ids]


PAGE_IDS = [f"p{n:010d}" for n in range(4)]


def test_page_list_is_queued_as_sent():
    h = Harness(more=fake_list())
    h.cmd("enqueue", url=MIX_URL, where="now", entries=page_entries(PAGE_IDS), list_title="My Mix")
    assert h.more_calls == []               # the page list comes first; no anonymous fetch yet
    assert [it.youtube_id for it in h.p.items[1:]] == PAGE_IDS
    assert h.p.items[1].title == "page p0000000000" and h.p.items[1].duration == 125
    assert h.p.items[0].continued and h.p.items[-1].source == "RDmix"
    assert h.resolved == [MIX_URL]          # titled entries are not resolved ahead of time
    toast = next(m for m in h.sent if m.get("type") == "toast")
    assert toast["code"] == "added_playlist" and toast["params"] == {"count": 4, "title": "My Mix"}


def test_page_list_without_fetching():
    h = Harness()                           # no more_fn: the page list still works
    h.cmd("enqueue", url=MIX_URL, where="end", entries=page_entries(PAGE_IDS))
    assert len(h.p.items) == 5


def test_page_entries_are_checked():
    h = Harness(more=fake_list())
    h.cmd("enqueue", url="https://youtu.be/zzzzzzzzzzz", where="now")
    entries = page_entries(["p0000000000"]) + [
        {"url": "https://www.youtube.com/watch?v=p0000000001&list=PLother"},       # another list
        {"url": "https://evil.example/watch?v=p0000000002&list=RDmix"},            # not YouTube
        {"url": "https://www.youtube.com/watch?v=short&list=RDmix"},               # bad id
        "junk", None, {"url": 5},
        {"url": "https://www.youtube.com/watch?v=p0000000000&list=RDmix"},         # repeated
        {"url": "https://www.youtube.com/watch?v=aaaaaaaaaaa&list=RDmix"},         # the video itself
        {"url": "https://www.youtube.com/watch?v=p0000000003&list=RDmix", "title": " t ", "dur": True},
        {"url": "https://www.youtube.com/watch?v=p0000000004&list=RDmix", "title": 7, "dur": -1},
    ]
    h.cmd("enqueue", url=MIX_URL, where="next", entries=entries)
    added = h.p.items[2:]
    assert [it.youtube_id for it in added[:2]] == ["p0000000000", "p0000000003"]
    assert added[1].title == "t" and added[1].duration is None
    assert len(added) == 3 and h.resolved[-1].startswith("https://www.youtube.com/watch?v=p0000000004")


def test_page_list_skips_videos_already_waiting():
    h = Harness(more=fake_list())
    h.cmd("enqueue", url="https://youtu.be/zzzzzzzzzzz", where="now")
    h.cmd("enqueue", url="https://www.youtube.com/watch?v=p0000000001", where="end")
    h.cmd("enqueue", url=MIX_URL, where="end", entries=page_entries(PAGE_IDS))
    assert [it.youtube_id for it in h.p.items].count("p0000000001") == 1


def test_empty_page_list_falls_back_to_fetching():
    h = Harness(more=fake_list())
    h.cmd("enqueue", url=MIX_URL, where="now", entries=[])
    assert h.more_calls == [MIX_URL]


def test_single_ignores_the_list():
    h = Harness(more=fake_list())
    h.cmd("enqueue", url=MIX_URL, where="now", single=True, entries=page_entries(PAGE_IDS))
    assert len(h.p.items) == 1 and h.more_calls == [] and h.p.items[0].source is None


def test_page_list_respects_the_queue_limit(monkeypatch):
    monkeypatch.setattr("telecue_host.player.MAX_ITEMS", 3)
    h = Harness(more=fake_list())
    h.cmd("enqueue", url=MIX_URL, where="now", entries=page_entries(PAGE_IDS))
    assert len(h.p.items) == 3


# ---- more of a personal mix, from the user's page ----------------------------------------------------

def wanted(h):
    return [m for m in h.sent if m.get("type") == "more_wanted"]


def near_end_of_page_list(more=True):
    h = Harness(more=fake_list() if more else None)
    h.cmd("enqueue", url=MIX_URL, where="now", entries=page_entries(PAGE_IDS))
    h.tv("PLAYING", 1)
    h.sent.clear()
    h.p.post("cmd", {"id": 1, "cmd": "jump", "item": h.p.items[2].id})
    h.p.drain()
    return h


def test_personal_mix_asks_the_page_first():
    h = near_end_of_page_list()
    asks = wanted(h)
    assert asks == [{"type": "more_wanted", "rid": asks[0]["rid"],
                     "url": f"https://www.youtube.com/watch?v={PAGE_IDS[-1]}&list=RDmix"}]
    assert h.more_calls == []
    r = h.cmd("more_found", rid=asks[0]["rid"], entries=page_entries(["q0000000000", PAGE_IDS[0], "q0000000001"]))
    assert r["added"] == 2                  # a video already in the queue is not added again
    assert [it.youtube_id for it in h.p.items[-2:]] == ["q0000000000", "q0000000001"]
    assert h.p.items[-1].personal and h.more_calls == []


def test_personal_mix_works_without_fetching():
    h = near_end_of_page_list(more=False)
    r = h.cmd("more_found", rid=wanted(h)[0]["rid"], entries=page_entries(["q0000000000"]))
    assert r["added"] == 1


def test_page_without_more_falls_back_to_fetching():
    h = near_end_of_page_list()
    h.cmd("more_found", rid=wanted(h)[0]["rid"], entries=None)
    assert h.more_calls == [f"https://www.youtube.com/watch?v={PAGE_IDS[-1]}&list=RDmix"]
    assert len(h.p.items) == 1 + 4 + 25
    assert h.p.items[-1].personal           # the next part is asked from the page again


def test_late_or_wrong_answers_are_ignored():
    h = near_end_of_page_list()
    rid = wanted(h)[0]["rid"]
    for bad in (rid + 1, True, str(rid)):
        assert "added" not in h.cmd("more_found", rid=bad, entries=page_entries(["q0000000000"]))
    assert len(h.p.items) == 5
    h.p._fire_timers(time.monotonic() + 1000)   # the extension never answered
    h.p.drain()
    assert len(h.more_calls) == 1
    assert "added" not in h.cmd("more_found", rid=rid, entries=page_entries(["q0000000000"]))


@pytest.mark.parametrize("t", [float("nan"), float("inf"), -5, True])
def test_seek_needs_a_real_time(h, t):
    h.cmd("enqueue", url="https://youtu.be/a", where="end")
    h.tv("PLAYING", 1)
    assert not h.cmd("seek", time=t)["ok"]
    assert not any(c[0] == "seek" for c in h.dev.calls)


@pytest.mark.parametrize("level", [float("nan"), float("inf"), "loud", None])
def test_volume_needs_a_real_level(h, level):
    h.cmd("enqueue", url="https://youtu.be/a", where="end")
    assert not h.cmd("volume", level=level)["ok"]


def test_volume_is_clamped_before_the_tv(h):
    h.cmd("enqueue", url="https://youtu.be/a", where="end")
    assert h.cmd("volume", level=7)["ok"]
    assert ("set_volume", (1.0,)) in h.dev.calls


@pytest.mark.parametrize("thumb,expected", [
    ("http://192.168.1.1/admin.png", None),
    ("https://10.0.0.1/x.jpg", None),
    ("https://cdn.example.com/x.jpg", "https://cdn.example.com/x.jpg"),
])
def test_tv_only_gets_a_public_picture(thumb, expected):
    def media(url, referer):
        m = youtube_media(url)
        m.youtube_id, m.site, m.thumbnail = None, "example.com", thumb
        return m

    h = Harness(resolve=media)
    h.cmd("enqueue", url="https://example.com/v", where="end")
    meta = h.last_load()[2]
    assert meta.get("images") == ([{"url": expected}] if expected else None)


def test_youtube_picture_comes_from_ytimg(h):
    h.cmd("enqueue", url="https://youtu.be/a", where="end")
    assert h.last_load()[2]["images"] == [{"url": "https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg"}]


def test_sponsorblock_failure_still_plays():
    h = Harness()
    h.p.sponsor_fn = lambda vid, cats: 1 / 0
    h.cmd("enqueue", url="https://youtu.be/a", where="end")
    assert h.dev.loads()
    assert not h.p._resolving


def test_proxy_is_open_to_the_tv_only(h):
    h.cmd("enqueue", url="https://youtu.be/a", where="end")
    assert h.proxy.allowed == {"10.0.0.5", "10.0.0.2"}


# ---- system-wide hotkeys --------------------------------------------------------------------------

class FakeHotkeys:
    supported = True

    def __init__(self):
        self.applied = []

    def apply(self, keys, media_keys):
        self.applied.append((dict(keys), media_keys))


def press(h, action):
    h.p.post("hotkey", action)
    h.p.drain()


def test_settings_reach_the_hotkeys():
    keys = FakeHotkeys()
    h = Harness(hotkeys=keys)
    h.cmd("hello", settings={"hotkeys": {"prev": "Ctrl+Alt+Left"}, "media_keys": True})
    assert keys.applied[-1] == ({"toggle": "Alt+Shift+P", "next": "Alt+Shift+N", "prev": "Ctrl+Alt+Left",
                                 "volume_up": "", "volume_down": "", "mute": ""}, True)
    h.cmd("settings", settings={"media_keys": False})
    assert keys.applied[-1][1] is False and keys.applied[-1][0]["prev"] == "Ctrl+Alt+Left"


def test_hotkey_toggles_playback(h):
    h.cmd("enqueue", url="https://youtu.be/a", where="end")
    h.tv("PLAYING", 1)
    press(h, "toggle")
    assert h.dev.calls[-1] == ("pause", ())
    h.tv("PAUSED", 1)
    press(h, "toggle")
    assert h.dev.calls[-1] == ("play", ())


def test_hotkeys_next_and_prev(h):
    for u in "ab":
        h.cmd("enqueue", url=f"https://youtu.be/{u}", where="end")
    h.tv("PLAYING", 1)
    press(h, "next")
    assert h.p.cur == 1
    h.tv("PLAYING", 1)
    press(h, "prev")
    assert h.p.cur == 0


def volumes(h):
    return [c[1][0] for c in h.dev.calls if c[0] == "set_volume"]


def test_volume_hotkeys_step_and_clamp(h):
    h.cmd("hello")
    h.p.volume = {"level": 0.5, "muted": False}
    press(h, "volume_up")
    assert volumes(h)[-1] == pytest.approx(0.55) and h.p.volume["level"] == pytest.approx(0.55)
    press(h, "volume_down")
    press(h, "volume_down")
    assert volumes(h)[-1] == pytest.approx(0.45)
    h.p.volume = {"level": 0.98, "muted": False}
    press(h, "volume_up")
    assert volumes(h)[-1] == 1.0
    h.p.volume = {"level": 0.02, "muted": False}
    press(h, "volume_down")
    assert volumes(h)[-1] == 0.0


def test_volume_hotkeys_wait_for_a_known_level(h):
    h.cmd("hello")
    assert h.p.volume["level"] is None
    press(h, "volume_up")
    press(h, "volume_down")
    assert volumes(h) == []


def test_mute_hotkey_flips(h):
    h.cmd("hello")
    press(h, "mute")
    assert h.dev.calls[-1] == ("set_muted", (True,)) and h.p.volume["muted"] is True
    press(h, "mute")
    assert h.dev.calls[-1] == ("set_muted", (False,)) and h.p.volume["muted"] is False


@pytest.mark.parametrize("action", ["toggle", "next", "prev", "volume_up", "volume_down", "mute", "bogus", None, [1]])
def test_hotkeys_without_a_tv(h, action):
    h.p.volume = {"level": 0.5, "muted": False}
    h.p._last_activity = 0.0
    h.p._on_hotkey(action)  # must not raise
    assert h.p.device is None and h.p.volume == {"level": 0.5, "muted": False}
    assert h.p._last_activity > 0


def test_hotkey_errors_stay_inside(h, monkeypatch):
    def refuse(_msg):
        raise CommandError("no")
    monkeypatch.setattr(h.p, "cmd_next", refuse)
    h.p._on_hotkey("next")


def test_hotkey_status_is_in_the_state(h):
    assert h.state()["hotkeys"] == {"supported": False, "taken": []}
    assert Harness(hotkeys=FakeHotkeys()).state()["hotkeys"] == {"supported": True, "taken": []}
    h.sent.clear()
    h.p.post("hotkey_status", {"supported": True, "taken": ["next"]})
    h.p.drain()
    states = [m for m in h.sent if m.get("type") == "state"]
    assert states and states[-1]["hotkeys"] == {"supported": True, "taken": ["next"]}
    h.sent.clear()
    h.p.post("hotkey_status", {"supported": True, "taken": ["next"]})  # no change: nothing to send
    h.p.drain()
    assert not [m for m in h.sent if m.get("type") == "state"]
