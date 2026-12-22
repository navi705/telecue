"""Page URL to playable media with yt-dlp (used as a library: no shell, no downloads)."""
import logging
import re
import threading
import time
import urllib.parse
from dataclasses import dataclass, field

from .account import fill as fill_cookies
from .fetch import crosses_into_lan
from .media import wait_available

log = logging.getLogger(__name__)

YOUTUBE_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_REPORT = re.compile(r"[;.]?\s*please report this issue on .*", re.I | re.S)
UNSUPPORTED = "no video found on this page (the site is not supported)"
SIGN_IN = "YouTube wants a signed-in viewer for this video"
SIGN_IN_FAILED = "YouTube did not accept the sign-in from Chrome"
_SIGN_IN = re.compile(r"\bsign in\b", re.I)
SIGNED_IN_FOR = 30 * 60  # s to go on with the sign-in after YouTube took this PC for a bot
EMBEDDED_FOR = 30 * 60   # s to go on with the embedded player after that
# What YouTube still plays without a sign-in for a PC it took for a bot: its player for other sites
# (HLS, 1080p at most) and, for a video that may not be embedded, YouTube Music (one 360p file).
# In this order: both list that 360p file, and only the link from YouTube Music always works.
EMBEDDED = ("web_music", "web_embedded")
_EXPIRE = re.compile(r"(?:[?&]expire=|/expire/)(\d+)(?=[&/#]|$)")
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


def _opts(referer=None, skip_hls=True, embedded=False):
    youtube = {"skip": ["translated_subs"] + (["hls"] if skip_hls and not embedded else [])}
    if embedded:
        youtube["player_client"] = list(EMBEDDED)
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
        "extractor_args": {"youtube": youtube},
    }
    if referer:
        opts["http_headers"] = {"Referer": referer}
    return opts


_local = threading.local()


def _ydl(referer=None, skip_hls=True, embedded=False):
    import yt_dlp  # imported on first use: keeps host startup fast

    if referer or not (skip_hls or embedded):
        return yt_dlp.YoutubeDL(_opts(referer, skip_hls, embedded))
    name = "embedded" if embedded else "ydl"
    if not hasattr(_local, name):
        setattr(_local, name, yt_dlp.YoutubeDL(_opts(embedded=embedded)))
    return getattr(_local, name)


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
    """When the signed media URLs stop working (googlevideo puts it in ?expire=, and in /expire/ in
    the address of an HLS playlist)."""
    for f in info.get("formats") or [info]:
        m = _EXPIRE.search(f.get("url") or "")
        if m:
            return float(m.group(1))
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


account = None           # account.Account: the user's YouTube sign-in, when they allow it (set by app.py)
_embedded_until = 0.0    # until then YouTube links go to the embedded player at once
_signed_in_until = 0.0   # until then YouTube links skip the try without the sign-in


def _extract(url, referer, cookies=None, embedded=False):
    """(info, ydl) from yt-dlp: signed in to YouTube when there are cookies, or as YouTube's
    embedded player (see EMBEDDED)."""
    import yt_dlp

    def make(skip_hls=True):
        if cookies is None:
            return _ydl(referer, skip_hls, embedded)
        ydl = yt_dlp.YoutubeDL(_opts(referer, skip_hls))  # its own: the sign-in is never kept
        fill_cookies(ydl.cookiejar, cookies)
        return ydl

    try:
        ydl = make()
        info = ydl.extract_info(url, download=False)
        if info.get("_type") not in ("playlist", "multi_video") and (
                info.get("is_live") or info.get("live_status") == "is_live") and not any(
                (f.get("protocol") or "").startswith("m3u8") for f in info.get("formats") or []):
            ydl = make(skip_hls=False)
            info = ydl.extract_info(url, download=False)
    except yt_dlp.utils.DownloadError as e:
        raise ResolveError(_clean_error(e)) from None
    except Exception as e:  # noqa: BLE001 - extractor bugs must not kill the host
        log.exception("yt-dlp crashed on %s", url)
        raise ResolveError(f"yt-dlp: {e}") from None
    return info, ydl


def _embedded(url, referer):
    """_extract() as YouTube's embedded player, or None when the video does not play there."""
    try:
        return _extract(url, referer, embedded=True)
    except ResolveError as e:
        log.info("YouTube's embedded player did not play it: %s", e)
        return None


def _extract_youtube(url, referer):
    """_extract() for a YouTube link, as (info, ydl, signed in). The usual way first, without an
    account. When YouTube takes this PC for a bot: as its embedded player, still without an account,
    and so at once for the next EMBEDDED_FOR seconds. The cookies from Chrome come last and only
    when the user allowed them: for a bot check the embedded player did not get past, and for a
    video for signed-in viewers."""
    global _embedded_until, _signed_in_until
    tried = time.time() < _embedded_until
    if tried:
        found = _embedded(url, referer)
        if found:
            return (*found, False)
        # not this video (its owner may forbid embedding): the usual way tells what is wrong
    bot = time.time() < _signed_in_until
    if not bot:
        try:
            info, ydl = _extract(url, referer)
        except ResolveError as e:
            if not _SIGN_IN.search(str(e)):
                raise
            bot = "not a bot" in str(e)
        else:
            _embedded_until = 0.0  # YouTube is done with the bot check
            return info, ydl, False
        if bot and not tried:
            found = _embedded(url, referer)
            if found:
                _embedded_until = time.time() + EMBEDDED_FOR
                log.info("YouTube takes this PC for a bot: its embedded player is used for %d min "
                         "(1080p at most)", EMBEDDED_FOR // 60)
                return (*found, False)
    if account is None or not account.enabled:
        _signed_in_until = 0.0
        raise ResolveError(SIGN_IN)
    cookies = account.cookies()
    try:
        if not cookies:
            raise ResolveError(SIGN_IN_FAILED)
        info, ydl = _extract(url, referer, cookies)
    except ResolveError as e:
        _signed_in_until = 0.0
        raise ResolveError(SIGN_IN_FAILED) if _SIGN_IN.search(str(e)) else e from None
    if bot and time.time() >= _signed_in_until:
        _signed_in_until = time.time() + SIGNED_IN_FOR
    return info, ydl, True


def resolve(url, referer=None):
    """Return Media. For a playlist, Media.entries holds the (not yet resolved) items."""
    if not url.startswith(("http://", "https://")):
        raise ResolveError("only http(s) links can be played")
    t0, signed_in = time.time(), False
    if (urllib.parse.urlsplit(url).hostname or "").lower() in _YOUTUBE_HOSTS:
        info, ydl, signed_in = _extract_youtube(url, referer)
    else:
        info, ydl = _extract(url, referer)
    log.info("resolved %s in %.2fs (%s%s)", site_of(url), time.time() - t0, info.get("extractor_key"),
             ", signed in" if signed_in else "")

    if info.get("_type") in ("playlist", "multi_video"):
        m = _media(info, url)
        m.entries = _entries(info)
        if not m.entries:
            raise ResolveError("playlist is empty")
        return m

    m = _media(info, url)
    m.info = info
    m.expires_at = _expiry(info)
    # the relay never gets the account's cookies: the streams are on googlevideo.com, without them
    m.cookiejar = None if signed_in else ydl.cookiejar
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
