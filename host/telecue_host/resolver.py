"""Page URL to playable media with yt-dlp (used as a library: no shell, no downloads)."""
import logging
import re
import threading
import time
import urllib.parse
from dataclasses import dataclass, field

from .fetch import crosses_into_lan
from .media import wait_available

log = logging.getLogger(__name__)

YOUTUBE_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_REPORT = re.compile(r"[;.]?\s*please report this issue on .*", re.I | re.S)
UNSUPPORTED = "no video found on this page (the site is not supported)"
ALT_KINDS = ("media", "player")
ALTS_DEADLINE = 45.0  # seconds for all the other links of one page together


class ResolveError(Exception):
    pass


class _YtdlLog:
    def debug(self, msg):
        pass

    def info(self, msg):
        pass

    def warning(self, msg):
        if "Unknown codec" not in msg:
            log.info("yt-dlp: %s", _ANSI.sub("", msg))

    def error(self, msg):
        log.warning("yt-dlp: %s", _ANSI.sub("", msg))


def _opts(referer=None, skip_hls=True):
    opts = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "skip_download": True,
        "noplaylist": True,
        "extract_flat": "in_playlist",
        "socket_timeout": 15,
        "logger": _YtdlLog(),
        "color": {"stdout": "never", "stderr": "never"},
        "js_runtimes": {"deno": {}, "node": {}},
        "extractor_args": {"youtube": {"skip": ["translated_subs"] + (["hls"] if skip_hls else [])}},
    }
    if referer:
        opts["http_headers"] = {"Referer": referer}
    return opts


_local = threading.local()


def _ydl(referer=None, skip_hls=True):
    import yt_dlp  # imported on first use: keeps host startup fast

    if referer or not skip_hls:
        return yt_dlp.YoutubeDL(_opts(referer, skip_hls))
    if not hasattr(_local, "ydl"):
        _local.ydl = yt_dlp.YoutubeDL(_opts())
    return _local.ydl


def _clean_error(e):
    """The first line of a yt-dlp error, without colors, the [extractor] id: prefix and the plea to
    report the bug (the user cannot act on it)."""
    msg = _ANSI.sub("", str(e)).strip()
    msg = re.sub(r"^ERROR:\s*", "", msg)
    msg = re.sub(r"\[[\w:]+\]\s*(?:[^\s:]*:\s*)?", "", msg, count=1)
    msg = _REPORT.sub("", msg.split("\n")[0]).strip()
    if msg.startswith("Unsupported URL"):
        msg = UNSUPPORTED
    return msg[:300]


def site_of(url):
    host = urllib.parse.urlsplit(url).hostname or ""
    return host[4:] if host.startswith("www.") else host


def _expiry(info):
    """When the signed media URLs stop working (googlevideo puts it in ?expire=)."""
    for f in info.get("formats") or [info]:
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(f.get("url") or "").query)
        if "expire" in q:
            try:
                return float(q["expire"][0])
            except ValueError:
                pass
    return time.time() + 20 * 60  # unknown: assume short-lived


def _thumb(info):
    if info.get("thumbnail"):
        return info["thumbnail"]
    thumbs = [t for t in info.get("thumbnails") or [] if t.get("url")]
    return thumbs[-1]["url"] if thumbs else None


@dataclass
class Media:
    url: str
    title: str | None = None
    thumbnail: str | None = None
    duration: float | None = None
    site: str = ""
    youtube_id: str | None = None
    is_live: bool = False
    info: dict | None = None             # full info with formats; None for flat playlist entries
    expires_at: float = 0.0
    entries: list = field(default_factory=list)   # playlist: list of Media
    cookiejar: object = None             # cookies the extractor set, needed by some media servers
    playlist_index: int | None = None    # position in its playlist (flat playlist entries)
    referer: str | None = None           # the Referer url was resolved with (and must be fetched with)

    def cookie_header(self, url):
        try:
            return self.cookiejar.get_cookie_header(url) if self.cookiejar is not None else ""
        except Exception:  # noqa: BLE001
            return ""

    @property
    def fresh(self):
        return self.info is not None and time.time() < self.expires_at - 300


def _youtube_id(info, url):
    if (info.get("extractor_key") or info.get("ie_key") or "").lower().startswith("youtube"):
        vid = info.get("id")
        if vid and YOUTUBE_ID.match(vid):
            return vid
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
    host = site_of(url)
    if host.endswith("youtube.com") and q.get("v") and YOUTUBE_ID.match(q["v"][0]):
        return q["v"][0]
    if host == "youtu.be":
        vid = urllib.parse.urlsplit(url).path.strip("/")
        if YOUTUBE_ID.match(vid):
            return vid
    return None


def _media(info, url):
    page = info.get("webpage_url") or info.get("url") or url
    return Media(
        url=page,
        title=info.get("title") or info.get("fulltitle"),
        thumbnail=_thumb(info),
        duration=info.get("duration"),
        site=site_of(page),
        youtube_id=_youtube_id(info, page),
        is_live=bool(info.get("is_live") or info.get("live_status") == "is_live"),
    )


def resolve(url, referer=None):
    """Return Media. For a playlist, Media.entries holds the (not yet resolved) items."""
    import yt_dlp

    if not url.startswith(("http://", "https://")):
        raise ResolveError("only http(s) links can be played")
    t0 = time.time()
    try:
        ydl = _ydl(referer)
        info = ydl.extract_info(url, download=False)
        if info.get("_type") not in ("playlist", "multi_video") and (
                info.get("is_live") or info.get("live_status") == "is_live") and not any(
                (f.get("protocol") or "").startswith("m3u8") for f in info.get("formats") or []):
            ydl = _ydl(referer, skip_hls=False)
            info = ydl.extract_info(url, download=False)
    except yt_dlp.utils.DownloadError as e:
        raise ResolveError(_clean_error(e)) from None
    except Exception as e:  # noqa: BLE001 - extractor bugs must not kill the host
        log.exception("yt-dlp crashed on %s", url)
        raise ResolveError(f"yt-dlp: {e}") from None
    log.info("resolved %s in %.2fs (%s)", site_of(url), time.time() - t0, info.get("extractor_key"))

    if info.get("_type") in ("playlist", "multi_video"):
        m = _media(info, url)
        m.entries = _entries(info)
        if not m.entries:
            raise ResolveError("playlist is empty")
        return m

    m = _media(info, url)
    m.info = info
    m.expires_at = _expiry(info)
    m.cookiejar = ydl.cookiejar
    m.referer = referer
    return m


_extractor_cache = {}


def has_extractor(url):
    """True when a yt-dlp extractor made for this site takes the link (the generic one does not
    count: it takes every link and only guesses)."""
    if url in _extractor_cache:
        return _extractor_cache[url]
    from yt_dlp.extractor import gen_extractor_classes

    found = False
    for ie in gen_extractor_classes():
        try:
            if ie.ie_key() != "Generic" and ie.suitable(url):
                found = True
                break
        except Exception:  # noqa: BLE001 - one broken extractor must not stop the search
            continue
    if len(_extractor_cache) > 256:
        _extractor_cache.clear()
    _extractor_cache[url] = found
    return found


def resolve_page(url, referer=None, alts=None):
    """resolve() for a page the extension also looked inside.

    alts are (url, referer, kind) in the order to try them: "media" is a stream the page's player
    loaded (an m3u8, an mpd, a file), "player" a player the page embeds from another site. A page
    that a yt-dlp extractor knows is tried first, any other page last, after its alts. A stream
    keeps the page's title (yt-dlp names it after the file) and site.
    """
    if not alts:
        return resolve(url, referer)
    page = (url, referer, "page")
    tries = [page, *alts] if has_extractor(url) else [*alts, page]
    errors, t0 = [], time.time()
    for u, ref, kind in tries:
        if kind != "page":
            if time.time() - t0 > ALTS_DEADLINE:
                continue
            if crosses_into_lan(url, u):
                log.warning("skipped a link on the page that points to a local address")
                continue
        try:
            m = resolve(u, ref)
        except ResolveError as e:
            errors.append(str(e))
            continue
        if kind == "media":
            m.title, m.site = None, site_of(url)
        if kind != "page":
            log.info("%s: played the %s found on the page (%s)", site_of(url), kind, site_of(u))
        return m
    raise ResolveError(next((e for e in errors if e != UNSUPPORTED), UNSUPPORTED))


def _entries(info):
    out = []
    for e in info.get("entries") or []:
        if not e:
            continue
        eu = e.get("webpage_url") or e.get("url")
        if not eu:
            continue
        if not eu.startswith("http") and e.get("ie_key", "").lower().startswith("youtube"):
            eu = f"https://www.youtube.com/watch?v={eu}"
        m = _media(e, eu)
        idx = e.get("playlist_index")
        m.playlist_index = idx if isinstance(idx, int) else None
        out.append(m)
    return out


_LIST_ID = re.compile(r"^[A-Za-z0-9_-]{2,80}$")
_YOUTUBE_HOSTS = ("youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be")


def list_id(url):
    """The playlist or mix a YouTube video link was opened from (its list= id), or None."""
    parts = urllib.parse.urlsplit(url)
    if (parts.hostname or "").lower() not in _YOUTUBE_HOSTS:
        return None
    q = urllib.parse.parse_qs(parts.query)
    lid = (q.get("list") or [None])[0]
    if not lid or not _LIST_ID.match(lid) or lid in ("WL", "LL"):  # private lists need a login
        return None
    if parts.hostname.lower() != "youtu.be" and not q.get("v"):
        return None  # a bare playlist link: resolve() expands it already
    return lid


def is_mix(lid):
    """YouTube mixes (RD...) are endless: YouTube keeps making more from the last video."""
    return bool(lid) and lid.startswith("RD")


def playlist_after(url, limit=50):
    """The videos of the playlist or mix that come after the video in url.

    Returns Media with title and entries (not resolved). Only for links list_id() accepts.
    """
    import yt_dlp

    lid = list_id(url)
    if not lid:
        raise ResolveError("not a playlist link")
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
    vid = _youtube_id({}, url)
    opts = _opts(None, True)
    opts["noplaylist"] = False
    if is_mix(lid):
        start = 1  # a mix opened at a video starts with that video
    else:
        try:
            start = max(1, int((q.get("index") or ["1"])[0]))
        except ValueError:
            start = 1
    opts["playliststart"], opts["playlistend"] = start, start + limit
    t0 = time.time()
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except yt_dlp.utils.DownloadError as e:
        raise ResolveError(_clean_error(e)) from None
    except Exception as e:  # noqa: BLE001 - extractor bugs must not kill the host
        log.exception("yt-dlp crashed on the playlist of %s", site_of(url))
        raise ResolveError(f"yt-dlp: {e}") from None
    entries = _entries(info)
    ids = [e.youtube_id for e in entries]
    if vid in ids:  # drop the video itself and anything before it
        entries = entries[ids.index(vid) + 1:]
    log.info("playlist %s: %d videos after the current one in %.2fs", lid[:4], len(entries),
             time.time() - t0)
    m = _media(info, url)
    m.entries = entries[:limit]
    return m


def fresh_format(page_url, format_id, referer=None):
    """A new signed URL and headers for one format, after the old one expired."""
    m = resolve(page_url, referer)
    for f in (m.info or {}).get("formats") or []:
        if f.get("format_id") == format_id:
            wait_available([f])
            return f["url"], f.get("http_headers")
    return None
