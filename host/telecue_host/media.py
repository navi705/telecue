"""Turn a resolved item into something the TV can load: a proxy session plus the LOAD parameters."""
import logging
import time
from dataclasses import dataclass, field

from . import dash, hls, mediaparse
from .fetch import (CHUNK, DEMAND, MAX_WINDOW, Connections, NoRanges, Stream, UpstreamError,
                    crosses_into_lan, get_range, open_upstream, read_capped)
from .formats import Plan
from .proxy import Session

log = logging.getLogger(__name__)

MiB = 1024 * 1024
_NEEDS_PROXY = ("referer", "cookie", "authorization", "origin")


@dataclass
class Prepared:
    item_id: int
    key: tuple
    plan: Plan
    content_type: str
    session: Session | None = None
    path: str | None = None            # under the session, e.g. "/manifest.mpd"
    direct_url: str | None = None      # the TV fetches this itself (no proxy)
    extra: dict = field(default_factory=dict)
    created: float = field(default_factory=time.time)

    def url(self, proxy):
        return self.direct_url or proxy.base(self.session) + self.path


def _headers(fmt, media):
    headers = dict(fmt.get("http_headers") or {})
    cookie = media.cookie_header(fmt.get("url") or "")
    if cookie:
        headers["Cookie"] = cookie
    return headers


def _file_mime(fmt):
    return {"webm": "video/webm", "mkv": "video/x-matroska"}.get(fmt.get("ext"), "video/mp4")


def prepare_dash(item_id, key, media, plan, fetcher, refresh, warm=True):
    v, a = plan.video, plan.audio
    vbps = (v.get("tbr") or 8000) * 1000 / 8
    session = Session("dash")
    sv = Stream(fetcher, v["url"], _headers(v, media), dash.mime(v, "video"), total=v.get("filesize"),
                lookahead=min(int(vbps * 30), MAX_WINDOW * CHUNK), refresh=lambda: refresh(v["format_id"]),
                name=f"video {v['format_id']}")
    sa = Stream(fetcher, a["url"], _headers(a, media), dash.mime(a, "audio"), total=a.get("filesize"),
                lookahead=4 * CHUNK, refresh=lambda: refresh(a["format_id"]),
                name=f"audio {a['format_id']}")
    session.streams = {"v": sv, "a": sa}
    # Both headers first and at once: a bulk prefetch queued before them would hold every fetch
    # worker and delay the index reads (and so the LOAD) by about a second.
    sv.prefetch(0, 0, DEMAND)
    sa.prefetch(0, 0, DEMAND)
    try:
        vr = mediaparse.ranges(sv.read, dash.container(v))
        ar = mediaparse.ranges(sa.read, dash.container(a))
    except Exception:
        session.close()
        raise
    if warm:
        # The TV wants ~3 segments before the first frame: start them while it handles the LOAD.
        sv.prefetch(0, int(min(max(vbps * 20, 8 * MiB), 48 * MiB)))
        sa.prefetch(0, 2 * CHUNK)
    # BaseURLs are relative to the manifest, so the proxy may change address later.
    session.mpd = dash.build_mpd(media.duration, (v, "f/v", vr[0], vr[1]), (a, "f/a", ar[0], ar[1]))
    return Prepared(item_id, key, plan, "application/dash+xml", session=session, path="/manifest.mpd")


def prepare_progressive(item_id, key, media, plan, fetcher, refresh, allow_direct=True, warm=True):
    f = plan.single
    headers = _headers(f, media)
    if allow_direct and not any(k.lower() in _NEEDS_PROXY for k in headers):
        return Prepared(item_id, key, plan, _file_mime(f), direct_url=f["url"])
    session = Session("progressive")
    st = Stream(fetcher, f["url"], headers, _file_mime(f), total=f.get("filesize"),
                lookahead=8 * CHUNK, refresh=lambda: refresh(f["format_id"]), name="file")
    session.streams = {"p": st}
    if warm:
        st.prefetch(0, 4 * CHUNK)
    return Prepared(item_id, key, plan, st.mime, session=session, path="/f/p")


def _segment_head(conns, url, headers, size=188):
    """The first bytes of an HLS segment. A server that ignores Range (YouTube's do) sends the whole
    segment: its start is read and the connection given up."""
    try:
        return get_range(conns, url, headers, 0, size - 1)[0]
    except NoRanges:
        r, _ = open_upstream(conns, url, headers)
        try:
            if r.status != 200:
                raise UpstreamError(f"upstream HTTP {r.status}", r.status)
            return r.read(size)
        finally:
            conns.drop(*r.conn_key)


def prepare_hls(item_id, key, media, plan, max_height):
    f = plan.single
    session = Session("hls")
    session.hls_root = f["url"]
    session.headers = _headers(f, media)
    session.hls_max_height = max_height
    extra = {}
    conns = Connections()
    try:
        r, final = open_upstream(conns, f["url"], session.headers)
        text = read_capped(conns, r, r.conn_key).decode("utf-8", "replace")
        variant = hls.first_media_playlist(text, final)
        if variant:
            if crosses_into_lan(final, variant):
                raise UpstreamError("playlist points to a local address")
            r, final = open_upstream(conns, variant, session.headers)
            text = read_capped(conns, r, r.conn_key).decode("utf-8", "replace")
        seg, has_map = hls.first_segment(text, final)
        if seg and crosses_into_lan(final, seg):
            raise UpstreamError("playlist points to a local address")
        head = b"" if has_map or not seg else _segment_head(conns, seg, session.headers)
        extra = hls.segment_hints(head, has_map)
    except Exception as e:  # noqa: BLE001 - the receiver may still cope without hints
        log.info("could not sniff HLS segment format: %s", e)
    finally:
        conns.close()
    return Prepared(item_id, key, plan, "application/x-mpegURL", session=session, path="/h/index",
                    extra=extra)


def wait_available(formats, limit=60.0):
    """Sleep until the formats' URLs work.

    For a video with a preroll ad, YouTube refuses (403) the stream URLs until the ad would have
    ended or become skippable; yt-dlp reports that time as the format's available_at.
    """
    at = max((f.get("available_at") or 0) for f in formats if f) if formats else 0
    delay = at - time.time()
    if delay > 0:
        log.info("stream usable in %.1fs (YouTube preroll ad)", delay)
        time.sleep(min(delay + 0.25, limit))


def prepare(item_id, key, media, plan, fetcher, refresh, max_height, allow_direct=True, warm=True):
    wait_available([plan.video, plan.audio, plan.single])
    if plan.kind == "dash":
        return prepare_dash(item_id, key, media, plan, fetcher, refresh, warm)
    if plan.kind == "progressive":
        return prepare_progressive(item_id, key, media, plan, fetcher, refresh, allow_direct, warm)
    return prepare_hls(item_id, key, media, plan, max_height)
