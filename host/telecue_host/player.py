"""The queue and the playback state machine.

One thread owns all state. Chrome commands, TV status updates and finished background jobs
(resolution, preparation, device connection) arrive as events on one queue, so there are no locks
around the queue and nothing here blocks on the network.

Playing an item goes through: resolve (yt-dlp) and find the TV, in parallel; prepare (choose formats,
start the proxy session, warm the first seconds on the PC); LOAD on the TV. The next item is resolved
and warmed about a minute before the current one ends, so the switch takes ~2-3 s.
"""
import ipaddress
import itertools
import json
import math
import logging
import queue
import re
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace

from . import formats
from .devices import DEFAULT_MEDIA_RECEIVER, CastDevice
from .formats import Prefs
from . import __version__
from .proxy import lan_ip_for
from .resolver import ALT_KINDS, SIGN_IN, SIGN_IN_FAILED, UNSUPPORTED, YOUTUBE_ID, is_mix, list_id
from .settings import CODECS, Settings

log = logging.getLogger(__name__)

PREP_NEXT_BEFORE_END = 60     # s
LOAD_TIMEOUT = 45             # s without the first frame before we look at what went wrong
HISTORY_LIMIT = 50            # played items kept above the current one
MAX_ITEMS = 2000
MORE_AHEAD = 3                # fetch more of a mix or playlist when this few of its videos are left
MORE_BATCH = 25               # videos added per fetch
MORE_RETRY = 60               # s before trying again after a failed fetch
SNAPSHOT_LIMIT = 900 * 1024   # bytes; Chrome drops the host for a message over 1 MiB
NEAR = 30                     # items this close to the current one always keep their full details
MAX_PAGE_ENTRIES = 500        # videos of a playlist the extension may send with one link
PAGE_MORE_TIMEOUT = 20        # s to wait for the extension before fetching more without it
VOLUME_STEP = 0.05            # one press of a volume hotkey
MAX_ALTS = 8                  # links found inside a page that are tried with it


class CommandError(Exception):
    pass


def _video_id(url):
    """The v= id of a YouTube watch link (or youtu.be link), else None."""
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").lower()
    if host == "youtu.be":
        vid = parts.path.strip("/")
    elif host in ("youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com") and parts.path == "/watch":
        vid = (urllib.parse.parse_qs(parts.query).get("v") or [""])[0]
    else:
        return None
    return vid if YOUTUBE_ID.fullmatch(vid) else None


def _http_link(value):
    return isinstance(value, str) and value.startswith(("http://", "https://")) and len(value) <= 8192


def _alts(raw):
    """The (url, referer, kind) links the extension found inside a page; anything else is dropped."""
    if not isinstance(raw, list):
        return None
    out = []
    for a in raw[:MAX_ALTS]:
        if not isinstance(a, dict) or not _http_link(a.get("url")) or a.get("kind") not in ALT_KINDS:
            continue
        out.append((a["url"], a["referer"] if _http_link(a.get("referer")) else None, a["kind"]))
    return out or None


def start_time_of(url):
    """Start offset from ?t=90, ?t=1m30s, ?start=90 or #t=90, in seconds."""
    u = urllib.parse.urlsplit(url)
    q = urllib.parse.parse_qs(u.query)
    frag = urllib.parse.parse_qs(u.fragment)
    raw = (q.get("t") or q.get("start") or frag.get("t") or [""])[0].strip()
    if not raw:
        return 0.0
    if re.fullmatch(r"\d+(\.\d+)?", raw):
        return float(raw)
    m = re.fullmatch(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?", raw)
    if m and any(m.groups()):
        h, mi, s = (int(x or 0) for x in m.groups())
        return float(h * 3600 + mi * 60 + s)
    return 0.0


def public_https(url):
    """True for an https URL that does not name this machine or the LAN.

    Thumbnail URLs come from the pages we play; the popup loads them as images, and a page must not
    be able to make it send requests to a router or a local service. Host names are not resolved:
    this only stops the plain cases (IP literals, localhost, .local and .lan names).
    """
    if not isinstance(url, str) or len(url) > 2048:
        return False
    try:
        parts = urllib.parse.urlsplit(url)
        host = (parts.hostname or "").lower().rstrip(".")
    except ValueError:
        return False
    if parts.scheme != "https" or not host or "." not in host:
        return False
    if host == "localhost" or host.endswith((".localhost", ".local", ".lan", ".home.arpa", ".internal")):
        return False
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        return True  # a name, not an address


def _site(url):
    host = urllib.parse.urlsplit(url).hostname or ""
    return host[4:] if host.startswith("www.") else host


class Item:
    _ids = itertools.count(1)

    def __init__(self, url, title=None, thumb=None, duration=None, start=0.0, referer=None,
                 youtube_id=None):
        self.id = next(Item._ids)
        self.url = url
        self.title = title
        self.thumb = thumb
        self.duration = duration
        self.start = start
        self.referer = referer
        self.alts = None           # [(url, referer, kind)] found inside the page, tried with it
        self.site = _site(url)
        self.youtube_id = youtube_id
        self.media = None          # resolver.Media with formats
        self.error = None
        self.quality = None        # video format_id picked by the user; None = automatic
        self.exclude = set()       # codec families the TV failed to play for this item
        self.force_proxy = False
        self.segments = None       # SponsorBlock [(start, end, category)]
        self.resume = 0.0
        self.label = None          # quality actually loaded, e.g. "4K60 AV1"
        self.source = None         # YouTube playlist or mix (list= id) this video continues
        self.more_url = None       # link that yields the videos after this one in that list
        self.continued = False     # the videos after this one were fetched already
        self.seed = False          # the user added this item (not a continuation)
        self.personal = False      # the list came from the user's YouTube page: ask it for more first
        self.page_tried = False    # the page could not give more after this item

    def absorb(self, media):
        self.media = media
        self.url = media.url or self.url
        self.title = media.title or self.title
        self.thumb = media.thumbnail or self.thumb
        self.duration = media.duration or self.duration
        self.site = media.site or self.site
        self.youtube_id = media.youtube_id or self.youtube_id
        self.referer = media.referer or self.referer
        self.alts = None  # self.url is the link that played now

    def small_thumb(self):
        if self.youtube_id:
            return f"https://i.ytimg.com/vi/{self.youtube_id}/mqdefault.jpg"
        return self.thumb if public_https(self.thumb) else None

    def start_position(self):
        dur = self.duration or 0
        if self.resume > 10 and (not dur or self.resume < dur - 30):
            return self.resume
        return self.start


@dataclass
class Want:
    """An item we are getting ready to LOAD."""
    item_id: int
    position: float
    auto: bool                 # True when the queue advanced by itself
    attempts: int = 0
    prepared: object = None


@dataclass
class Loaded:
    """What we last sent to the TV."""
    item_id: int
    prepared: object
    content_id: str
    auto: bool
    attempts: int
    sent_at: float = field(default_factory=time.monotonic)
    started: bool = False
    skipped: set = field(default_factory=set)


class Player:
    def __init__(self, send, devices, proxy, fetcher, resolve_fn, prepare_fn, fresh_fn=None,
                 sponsor_fn=None, device_factory=CastDevice, pool=None, settings=None, on_quit=None,
                 more_fn=None, hotkeys=None, account=None):
        self.send = send
        self.devices = devices
        self.proxy = proxy
        self.fetcher = fetcher
        self.resolve_fn = resolve_fn
        self.prepare_fn = prepare_fn
        self.fresh_fn = fresh_fn
        self.sponsor_fn = sponsor_fn
        self.more_fn = more_fn      # url -> Media with the videos after it in its playlist or mix
        self.device_factory = device_factory
        self.pool = pool or ThreadPoolExecutor(4, thread_name_prefix="work")
        self.settings = settings or Settings()
        self.on_quit = on_quit
        self.account = account      # account.Account: passes on the cookies it asked for
        self.hotkeys = hotkeys      # hotkeys.Hotkeys: gets the keys from the settings
        self.hotkey_status = {"supported": bool(hotkeys and hotkeys.supported), "taken": []}

        self.items = []
        self.cur = -1
        self.loop = False           # play the current item again when it ends
        self.want = None
        self.loaded = None
        self.external = False
        self.media = None
        self.volume = {"level": None, "muted": False}
        self.app_id = None
        self.device = None
        self.conn = "DISCONNECTED"
        self.device_list = []
        self._connecting = False
        self._resolving = set()
        self._prep_after_resolve = set()
        self._preparing = set()
        self._prepared = {}
        self._retired = []
        self._direct_urls = []
        self._error_detail = (0.0, None)
        self._timers = {}
        self._events = queue.Queue()
        self._dirty = True
        self._last_sent = 0.0
        self._last_activity = time.monotonic()
        self._stopping = threading.Event()
        self._more_busy = False
        self._more_retry_at = 0.0
        self._page_rids = itertools.count(1)
        self._page_wait = None       # (rid, anchor item id) while the extension looks for more
        self._ran_dry = False        # the queue ended by itself (not stopped by the user)
        self._timer("idle_check", 60)

    # ---- event loop -------------------------------------------------------------------------

    def post(self, kind, payload=None):
        self._events.put((kind, payload))

    def run(self):
        while not self._stopping.is_set():
            try:
                kind, payload = self._events.get(timeout=self._wait_time())
            except queue.Empty:
                kind = None
            if kind == "quit":
                break
            if kind:
                self._dispatch(kind, payload)
            self._fire_timers()
            self._flush()
        self._shutdown()

    def drain(self):
        """Process everything queued so far (tests)."""
        while True:
            try:
                kind, payload = self._events.get_nowait()
            except queue.Empty:
                break
            if kind != "quit":
                self._dispatch(kind, payload)
        self._fire_timers()
        self._flush(force=True)

    def _dispatch(self, kind, payload):
        handler = getattr(self, "_on_" + kind, None)
        if handler is None:
            log.warning("unknown event %s", kind)
            return
        try:
            handler(payload)
            self._top_up()
        except Exception:  # noqa: BLE001
            log.exception("event %s failed", kind)

    def _wait_time(self):
        if not self._timers:
            return 0.25
        soonest = min(t[0] for t in self._timers.values())
        return max(0.0, min(0.25, soonest - time.monotonic()))

    def _timer(self, name, delay, payload=None):
        self._timers[name] = (time.monotonic() + max(0.0, delay), payload)

    def _cancel(self, name):
        self._timers.pop(name, None)

    def _fire_timers(self, now=None):
        now = now or time.monotonic()
        for name, (when, payload) in list(self._timers.items()):
            if when <= now and self._timers.get(name) == (when, payload):
                del self._timers[name]
                self._dispatch("timer_" + name, payload)

    def _flush(self, force=False):
        if self._dirty and (force or time.monotonic() - self._last_sent >= 0.15):
            self._dirty = False
            self._last_sent = time.monotonic()
            try:
                self.send(self.snapshot())
            except Exception:  # noqa: BLE001 - a bad state message must not stop the player
                log.exception("could not send the state")

    def _toast(self, code, level="error", **params):
        self.send({"type": "toast", "level": level, "code": code, "params": params})

    # ---- state for the extension ----------------------------------------------------------------

    def _item(self, item_id):
        for it in self.items:
            if it.id == item_id:
                return it
        return None

    def _index(self, item_id):
        for i, it in enumerate(self.items):
            if it.id == item_id:
                return i
        return -1

    def _active(self):
        return self.loaded is not None or self.want is not None

    def _ours(self, content_id):
        if not content_id:
            return False
        if self.proxy.ip and content_id.startswith(f"http://{self.proxy.ip}:{self.proxy.port}/"):
            return True
        return content_id in self._direct_urls

    def snapshot(self):
        """The state for the extension, kept under Chrome's message size limit."""
        snap = self._snapshot()
        if len(self.items) > 2 * NEAR:
            size = len(json.dumps(snap, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
            if size > SNAPSHOT_LIMIT:
                snap = self._snapshot(compact=True)
        return snap

    def _snapshot(self, compact=False):
        now_ms = time.time() * 1000
        player = {"state": "IDLE", "pos": 0.0, "at": now_ms, "dur": None, "rate": 1.0, "item": None,
                  "external": False}
        snap, L = self.media, self.loaded
        if self.want is not None:  # switching: the old item may still play until the new LOAD
            want_item = self._item(self.want.item_id)
            player.update(state="LOADING", item=self.want.item_id, pos=self.want.position,
                          dur=want_item.duration if want_item else None)
        elif L is not None:
            item = self._item(L.item_id)
            player["item"] = L.item_id
            player["dur"] = item.duration if item else None
            if snap and snap.content_id == L.content_id and snap.state != "IDLE":
                player.update(state=snap.state if L.started else "LOADING", pos=snap.position,
                              at=snap.at * 1000, rate=snap.rate, dur=snap.duration or player["dur"])
            else:
                player["state"] = "LOADING"
        elif self.external and snap and snap.state in ("PLAYING", "PAUSED", "BUFFERING"):
            player.update(state=snap.state, pos=snap.position, at=snap.at * 1000, rate=snap.rate,
                          dur=snap.duration, external=True)
        items = []
        for i, it in enumerate(self.items):
            d = {"id": it.id, "url": it.url, "title": it.title, "thumb": it.small_thumb(),
                 "dur": it.duration, "site": it.site, "error": it.error, "q": it.quality,
                 "label": it.label, "busy": it.id in self._resolving or it.id in self._preparing}
            if compact and abs(i - self.cur) > NEAR:  # far items: enough to list them
                d["thumb"] = None
                d["url"] = None if it.title else (it.url or "")[:120]
                d["title"] = (it.title or "")[:120] or None
                d["error"] = (it.error or "")[:120] or None
            if i == self.cur and it.media and it.media.info:
                d["choices"] = [{"id": f["format_id"], "label": formats.video_label(f)} for f in
                                formats.video_choices(it.media.info.get("formats") or [],
                                                      Prefs(codecs=list(CODECS), hdr=True))][:16]
            items.append(d)
        dev = {"uuid": self.device.uuid, "name": self.device.name} if self.device else None
        return {"type": "state", "device": dev, "conn": self.conn, "devices": self.device_list,
                "player": player, "volume": self.volume, "queue": {"cur": self.cur, "items": items},
                "loop": self.loop, "hotkeys": self.hotkey_status}

    # ---- commands from the extension ------------------------------------------------------------

    def _on_cmd(self, msg):
        rid = msg.get("id")
        self._last_activity = time.monotonic()
        try:
            fn = getattr(self, "cmd_" + str(msg.get("cmd")), None)
            if fn is None:
                raise CommandError(f"unknown command {msg.get('cmd')!r}")
            result = fn(msg) or {}
            self.send({"type": "result", "id": rid, "ok": True, **result})
        except CommandError as e:
            self.send({"type": "result", "id": rid, "ok": False, "error": str(e)})
        except Exception as e:  # noqa: BLE001
            log.exception("command %s failed", msg.get("cmd"))
            self.send({"type": "result", "id": rid, "ok": False, "error": f"internal error: {e}"})
        self._dirty = True

    def cmd_hello(self, msg):
        self.settings.update(msg.get("settings") or {})
        self._apply_hotkeys()
        self.device_list = self.devices.list()
        if not self._device_ready():
            self._connect_device()
        return {"state": self.snapshot(), "version": __version__}

    def cmd_settings(self, msg):
        old_device = self.settings.device
        self.settings.update(msg.get("settings") or {})
        self._apply_hotkeys()
        new = self.settings.device
        # None means "any TV": keep the one we are connected to
        if new is not None and new != old_device and self.device and self.device.uuid != new:
            self._switch_device()

    def cmd_state(self, _msg):
        return {"state": self.snapshot()}

    def cmd_devices(self, _msg):
        self.device_list = self.devices.list()
        return {"devices": self.device_list}

    def cmd_enqueue(self, msg):
        url = msg.get("url")
        if not isinstance(url, str) or not url.startswith(("http://", "https://")) or len(url) > 8192:
            raise CommandError("only http(s) links can be played")
        where = msg.get("where", "end")
        if where not in ("now", "next", "end"):
            raise CommandError("where must be now, next or end")
        if len(self.items) >= MAX_ITEMS:
            raise CommandError("the queue is full")
        title = msg.get("title") if isinstance(msg.get("title"), str) else None
        referer = msg.get("referer") if isinstance(msg.get("referer"), str) else None
        if referer and (not referer.startswith(("http://", "https://")) or len(referer) > 8192):
            referer = None
        item = Item(url, title[:300] if title else None, start=start_time_of(url), referer=referer)
        item.alts = _alts(msg.get("alts"))
        lid = None if msg.get("single") is True else list_id(url)
        new_items = [item]
        if lid:  # a video opened from a playlist or mix: what follows it is queued after it
            upcoming = {it.youtube_id for it in self.items[self.cur + 1:] if it.youtube_id}
            entries = self._page_entries(msg.get("entries"), lid, url, MAX_ITEMS - len(self.items) - 1, upcoming)
            if entries or self.more_fn:
                item.source, item.more_url, item.seed = lid, url, True
            if entries:
                # The list as the user's page shows it (a mix is made for each viewer); fetching
                # more starts after its last video.
                item.continued = item.personal = True
                new_items += entries
                list_title = msg.get("list_title") if isinstance(msg.get("list_title"), str) else ""
                self._toast("added_playlist", level="info", count=len(entries), title=list_title[:300])
        idx = len(self.items) if where == "end" else self.cur + 1
        self._insert(idx, new_items, where)
        return {"item": item.id}

    def _page_entries(self, raw, lid, url, room, seen):
        """Items for the videos the extension read from the user's YouTube page.

        Each entry is {url, title?, dur?}; the url must be a YouTube video of the same list. Videos
        in `seen` (YouTube ids) are skipped.
        """
        if not isinstance(raw, list) or room <= 0:
            return []
        upcoming = set(seen)
        upcoming.add(_video_id(url))
        out = []
        for e in raw[:MAX_PAGE_ENTRIES]:
            if not isinstance(e, dict) or not isinstance(e.get("url"), str) or len(e["url"]) > 300:
                continue
            link = e["url"]
            vid = _video_id(link)
            if not vid or vid in upcoming or list_id(link) != lid:
                continue
            upcoming.add(vid)
            title = e.get("title") if isinstance(e.get("title"), str) and e["title"].strip() else None
            dur = e.get("dur")
            dur = float(dur) if isinstance(dur, (int, float)) and not isinstance(dur, bool) and 0 < dur < 1e6 else None
            it = Item(link, title.strip()[:300] if title else None, duration=dur, youtube_id=vid)
            it.source, it.more_url, it.personal = lid, link, True
            out.append(it)
            if len(out) >= room:
                break
        return out

    def _insert(self, idx, new_items, where):
        self.items[idx:idx] = new_items
        if where == "now":
            self._play_index(idx)
        elif not self._active() and idx == self.cur + 1:
            self._play_index(idx, auto=True)
        else:
            for it in new_items:
                if not it.title and len(self._resolving) < 4:
                    self._resolve(it)
            self._schedule_prep_next()
        self._trim_history()
        self._dirty = True

    def cmd_play(self, _msg):
        if self.loaded is not None or self.external:
            if self.device:
                self.device.play()
        elif self.want is None:
            if 0 <= self.cur < len(self.items):
                self._play_index(self.cur)
            elif self.items:
                self._play_index(0)

    def cmd_pause(self, _msg):
        if self.device and (self.loaded is not None or self.external):
            self.device.pause()

    def cmd_toggle(self, msg):
        if self.media and self.media.state in ("PLAYING", "BUFFERING") and (self.loaded or self.external):
            return self.cmd_pause(msg)
        return self.cmd_play(msg)

    def cmd_seek(self, msg):
        t = msg.get("time")
        if not isinstance(t, (int, float)) or isinstance(t, bool) or not math.isfinite(t) or t < 0:
            raise CommandError("time must be a number of seconds")
        if self.device and (self.loaded is not None or self.external):
            self.device.seek(t)
            if self.media:
                self.media = replace(self.media, position=float(t), at=time.time())

    def cmd_next(self, _msg):
        if self.cur + 1 < len(self.items):
            self._play_index(self.cur + 1)

    def cmd_prev(self, _msg):
        pos = self.media.position_now() if self.media and self.loaded else 0
        if self.loaded and pos > 5 or self.cur <= 0:
            if self.device and self.loaded:
                self.device.seek(0)
            return
        self._play_index(self.cur - 1, position=self.items[self.cur - 1].start)

    def cmd_jump(self, msg):
        idx = self._index(msg.get("item"))
        if idx < 0:
            raise CommandError("no such item")
        self._play_index(idx)

    def cmd_remove(self, msg):
        idx = self._index(msg.get("item"))
        if idx < 0:
            raise CommandError("no such item")
        item = self.items.pop(idx)
        self._forget(item)
        if idx < self.cur:
            self.cur -= 1
        elif idx == self.cur:
            playing = (self.loaded and self.loaded.item_id == item.id) or (
                self.want and self.want.item_id == item.id)
            self.cur -= 1
            if playing:
                if self.loaded and self.loaded.item_id == item.id:
                    self._retire(self.loaded.prepared)
                    self.loaded = None
                self.want = None
                if self.cur + 1 < len(self.items):
                    self._play_index(self.cur + 1)
                elif self.device:
                    self.device.stop()
        self._schedule_prep_next()

    def cmd_move(self, msg):
        idx = self._index(msg.get("item"))
        to = msg.get("index")
        if idx < 0 or not isinstance(to, int):
            raise CommandError("bad move")
        current = self.items[self.cur] if 0 <= self.cur < len(self.items) else None
        item = self.items.pop(idx)
        to = max(0, min(to, len(self.items)))
        self.items.insert(to, item)
        if current is not None:
            self.cur = self.items.index(current)
        self._schedule_prep_next()

    def cmd_clear(self, _msg):
        current = self.items[self.cur] if 0 <= self.cur < len(self.items) else None
        for it in self.items:
            if it is not current:
                self._forget(it)
        self.items = [current] if current else []
        self.cur = 0 if current else -1
        if current:
            current.source = None  # a cleared queue stays empty: the mix does not refill it
        if self.want and not self._item(self.want.item_id):
            self.want = None

    def cmd_stop(self, _msg):
        self.want = None
        self._ran_dry = False
        if self.loaded is not None:
            item = self._item(self.loaded.item_id)
            if item and self.media:
                item.resume = self.media.position_now()
            self._retire(self.loaded.prepared)
            self.loaded = None
        self.external = False
        self._cancel("prep_next")
        self._cancel("sb")
        if self.device:
            self.device.stop()

    def cmd_volume(self, msg):
        level = msg.get("level")
        if not isinstance(level, (int, float)) or isinstance(level, bool) or not math.isfinite(level):
            raise CommandError("level must be a number")
        level = min(1.0, max(0.0, float(level)))
        if self.device:
            self.device.set_volume(level)
            self.volume = {**self.volume, "level": level}

    def cmd_mute(self, msg):
        if self.device:
            self.device.set_muted(bool(msg.get("muted")))
            self.volume = {**self.volume, "muted": bool(msg.get("muted"))}

    def cmd_loop(self, msg):
        self.loop = bool(msg.get("on"))
        if not self.loop and self.loaded is not None:
            self._drop_prepared(self.loaded.item_id)  # it was warmed to play again
        self._schedule_prep_next()

    def cmd_quality(self, msg):
        item = self._item(msg.get("item"))
        if item is None:
            raise CommandError("no such item")
        fmt = msg.get("format")
        item.quality = fmt if isinstance(fmt, str) and fmt else None
        item.exclude.clear()
        self._drop_prepared(item.id)
        if self.loaded and self.loaded.item_id == item.id and self.media:
            self._play_index(self._index(item.id), position=self.media.position_now())

    # ---- system-wide hotkeys (hotkeys.py) -------------------------------------------------------

    def _apply_hotkeys(self):
        if self.hotkeys is not None:
            self.hotkeys.apply(self.settings.hotkeys, self.settings.media_keys)

    def _on_hotkey(self, action):
        self._last_activity = time.monotonic()
        try:
            if action in ("toggle", "next", "prev"):
                getattr(self, "cmd_" + action)({})
            elif action == "mute":
                self.cmd_mute({"muted": not self.volume["muted"]})
            elif action in ("volume_up", "volume_down") and self.volume["level"] is not None:
                step = VOLUME_STEP if action == "volume_up" else -VOLUME_STEP
                self.cmd_volume({"level": self.volume["level"] + step})
        except CommandError as e:
            log.info("hotkey %s: %s", action, e)
        self._dirty = True

    def _on_hotkey_status(self, status):
        if status != self.hotkey_status:
            self.hotkey_status = status
            self._dirty = True

    # ---- playing --------------------------------------------------------------------------------

    def _play_index(self, idx, auto=False, position=None):
        item = self.items[idx]
        self.cur = idx
        self._ran_dry = False
        item.error = None
        pos = item.start_position() if position is None else position
        self.want = Want(item.id, pos, auto)
        self._cancel("prep_next")
        self._dirty = True
        self._pump()

    def _advance(self):
        if self.cur + 1 < len(self.items):
            self._play_index(self.cur + 1, auto=True)
        else:
            self.want = None
            self._ran_dry = True
            self._dirty = True

    # ---- YouTube mixes and playlists ------------------------------------------------------------

    def _top_up(self):
        """Keep a YouTube mix or playlist going: queue what follows it before its videos run out."""
        if self._more_busy or time.monotonic() < self._more_retry_at:
            return
        anchor = None
        for idx in range(len(self.items) - 1, max(self.cur, 0) - 1, -1):
            if self.items[idx].source:
                anchor = self.items[idx]
                break
        # only the last video of the list counts, and only once the current one gets close to it;
        # a list that is behind the current video (the user moved on) is not continued
        if anchor is None or anchor.continued or idx - self.cur >= MORE_AHEAD:
            return
        if len(self.items) >= MAX_ITEMS:
            return
        if anchor.personal and not anchor.page_tried:
            # A mix is made for each viewer: the extension asks YouTube for the next part as the
            # user's own page would, and says so if it cannot (no YouTube tab, signed out, ...).
            anchor.continued = True
            self._more_busy = True
            rid = next(self._page_rids)
            self._page_wait = (rid, anchor.id)
            self._timer("page_more", PAGE_MORE_TIMEOUT, rid)
            self.send({"type": "more_wanted", "rid": rid, "url": anchor.more_url})
            return
        if self.more_fn is None:
            return
        anchor.continued = True
        self._more_busy = True
        anchor_id, url, lid, seed = anchor.id, anchor.more_url, anchor.source, anchor.seed

        def fetch_more():
            try:
                media = self.more_fn(url)
            except Exception as e:  # noqa: BLE001
                self.post("more", (anchor_id, lid, seed, None, str(e) or e.__class__.__name__))
                return
            self.post("more", (anchor_id, lid, seed, media, None))

        self.pool.submit(fetch_more)

    def _on_more(self, payload):
        anchor_id, lid, seed, media, err = payload
        self._more_busy = False
        anchor = self._item(anchor_id)
        if err:
            log.warning("could not get more of playlist %s: %s", lid[:4], err)
            if anchor is not None and not seed:
                anchor.continued = False  # try again later: a mix should not stop on one hiccup
                self._more_retry_at = time.monotonic() + MORE_RETRY
            elif seed:
                self._toast("playlist_failed", detail=err)
            return
        if anchor is None or media is None:
            return
        seen = {it.youtube_id for it in self.items if it.youtube_id}
        new = []
        for m in media.entries:
            if not m.youtube_id or m.youtube_id in seen:
                continue
            seen.add(m.youtube_id)
            it = Item(m.url, m.title, m.thumbnail, m.duration, youtube_id=m.youtube_id)
            it.source, it.personal = lid, anchor.personal
            it.more_url = f"https://www.youtube.com/watch?v={m.youtube_id}&list={lid}"
            if not is_mix(lid) and m.playlist_index:
                it.more_url += f"&index={m.playlist_index}"
            new.append(it)
            if len(new) >= MORE_BATCH:
                break
        new = new[:max(0, MAX_ITEMS - len(self.items))]
        if not new:
            log.info("playlist %s has nothing new after item %s", lid[:4], anchor_id)
            return
        self._add_more(anchor_id, new, lid)
        if seed:
            self._toast("added_playlist", level="info", count=len(new), title=media.title or "")

    def _add_more(self, anchor_id, new, lid):
        pos = max(self._index(anchor_id) + 1, self.cur + 1)
        self.items[pos:pos] = new
        log.info("queued %d more videos of playlist %s", len(new), lid[:4])
        self._dirty = True
        if self._ran_dry and not self._active() and pos == self.cur + 1:
            self._play_index(pos, auto=True)  # the queue ended while we were fetching
        else:
            self._schedule_prep_next()

    def cmd_more_found(self, msg):
        """The extension's answer to more_wanted: {rid, entries} (entries null when it found none)."""
        wait = self._page_wait
        rid = msg.get("rid")
        if not wait or type(rid) is not int or rid != wait[0]:
            return {}  # too late: we stopped waiting
        self._page_wait = None
        self._cancel("page_more")
        anchor = self._item(wait[1])
        room = MAX_ITEMS - len(self.items)
        new = []
        if anchor is not None and anchor.source:
            seen = {it.youtube_id for it in self.items if it.youtube_id}
            new = self._page_entries(msg.get("entries"), anchor.source, anchor.more_url, min(room, MAX_PAGE_ENTRIES), seen)
        if not new:
            self._page_gave_up(anchor)
            return {}
        self._more_busy = False
        self._add_more(anchor.id, new, anchor.source)
        return {"added": len(new)}

    def cmd_cookies_found(self, msg):
        """The extension's answer to cookies_wanted: {rid, cookies} (cookies null when there are none)."""
        if self.account is not None:
            self.account.answer(msg.get("rid"), msg.get("cookies"))

    def _page_gave_up(self, anchor):
        """Fetch the rest without the page (anonymous: not the user's own mix, but it goes on)."""
        self._more_busy = False
        if anchor is not None:
            log.info("the page gave nothing after item %s; fetching more without it", anchor.id)
            anchor.page_tried = True
            anchor.continued = False

    def _on_timer_page_more(self, rid):
        if self._page_wait and self._page_wait[0] == rid:
            anchor = self._item(self._page_wait[1])
            self._page_wait = None
            log.warning("the extension did not answer more_wanted in %ds", PAGE_MORE_TIMEOUT)
            self._page_gave_up(anchor)

    def _device_ready(self):
        return self.device is not None and self.conn == "CONNECTED"

    def _pump(self):
        """Move the wanted item one step closer to playing."""
        w = self.want
        if w is None:
            return
        item = self._item(w.item_id)
        if item is None:
            self.want = None
            return
        if not self._device_ready():
            self._connect_device()
        if not (item.media and item.media.fresh):
            self._resolve(item)
            return
        if w.prepared is None:
            p = self._take_prepared(item)
            if p is None:
                if self.proxy.ip is not None:
                    self._prepare(item)
                return
            w.prepared = p
        if self._device_ready():
            self._load(w, item)

    def _load(self, w, item):
        p = w.prepared
        dev = self.device
        self.proxy.allow(dev.host, self.proxy.ip)
        url = p.url(self.proxy)
        if p.direct_url:
            self._direct_urls = (self._direct_urls + [url])[-20:]
        meta = {"metadataType": 0, "title": item.title or item.site, "subtitle": item.site}
        thumb = item.youtube_id and f"https://i.ytimg.com/vi/{item.youtube_id}/hqdefault.jpg" or (
            item.thumb if public_https(item.thumb) else None)
        if thumb:  # the TV fetches it: never a LAN address from the page
            meta["images"] = [{"url": thumb}]
        old = self.loaded
        self.loaded = Loaded(item.id, p, url, w.auto, w.attempts)
        self.want = None
        self.external = False
        item.label = p.plan.label
        dev.load(url, p.content_type, meta, w.position, p.extra)
        audio = (p.plan.audio or {}).get("format_id") if p.plan.kind == "dash" else None
        log.info("LOAD item %s (%s, %s%s) at %.0fs", item.id, p.plan.kind, item.label,
                 f", audio {audio}" if audio else "", w.position)
        if old is not None and old.prepared is not p:
            self._retire(old.prepared)
        self._timer("load_timeout", LOAD_TIMEOUT)
        self._dirty = True

    def _resolve(self, item):
        if item.id in self._resolving:
            return
        self._resolving.add(item.id)
        want_sb = self.settings.sponsorblock and self.sponsor_fn is not None
        categories = list(self.settings.sb_categories)
        url, referer, alts, item_id = item.url, item.referer, item.alts, item.id

        def job():
            try:
                media = self.resolve_fn(url, referer, alts) if alts else self.resolve_fn(url, referer)
            except Exception as e:  # noqa: BLE001
                self.post("resolved", (item_id, None, None, str(e) or e.__class__.__name__))
                return
            segs = None
            if want_sb and media.youtube_id and not media.entries:
                try:
                    segs = self.sponsor_fn(media.youtube_id, categories)
                except Exception:  # noqa: BLE001 - play without skips
                    log.exception("sponsorblock failed")
            self.post("resolved", (item_id, media, segs, None))

        self._dirty = True
        self.pool.submit(job)

    def _on_resolved(self, payload):
        item_id, media, segs, err = payload
        self._resolving.discard(item_id)
        then_prepare = item_id in self._prep_after_resolve
        self._prep_after_resolve.discard(item_id)
        item = self._item(item_id)
        self._dirty = True
        if item is None:
            return
        wanted = self.want is not None and self.want.item_id == item_id
        if err:
            item.error = err
            code = {SIGN_IN: "sign_in", SIGN_IN_FAILED: "sign_in_failed"}.get(err, "resolve_failed")
            self._toast(code, detail=err, title=item.title or item.url, item=item.id,
                        no_video=err == UNSUPPORTED)
            if wanted:
                auto = self.want.auto
                self.want = None
                if auto:
                    self._advance()
            return
        if media.entries:  # a playlist: it replaces this item
            idx = self._index(item_id)
            new = [Item(m.url, m.title, m.thumbnail, m.duration, youtube_id=m.youtube_id,
                        referer=item.referer) for m in media.entries]
            new = new[:max(0, MAX_ITEMS - len(self.items) + 1)]
            self.items[idx:idx + 1] = new
            if idx < self.cur:
                self.cur += len(new) - 1
            self._toast("added_playlist", level="info", count=len(new), title=media.title or "")
            if wanted:
                self.want = None
                if new:
                    self._play_index(idx, auto=True)
            else:
                self._schedule_prep_next()
            return
        item.absorb(media)
        item.segments = segs
        item.error = None
        if wanted:
            self._pump()
        elif then_prepare and self._is_next(item):
            self._prepare(item)
        elif self.loaded and self.media:
            self._schedule_prep_next()

    def _prefs(self, item):
        s = self.settings
        codecs = [c for c in s.codecs if c not in item.exclude]
        audio = "aac" if "opus" in item.exclude else s.audio
        return Prefs(codecs=codecs, max_height=s.max_height or 2160, max_fps=s.max_fps or 60,
                     hdr=s.hdr, audio=audio)

    def _prep_key(self, item):
        p = self._prefs(item)
        return (item.quality, tuple(p.codecs), p.max_height, p.max_fps, p.hdr, p.audio, item.force_proxy)

    def _take_prepared(self, item):
        p = self._prepared.pop(item.id, None)
        if p is None:
            return None
        if p.key == self._prep_key(item) and time.time() - p.created < 3600 and item.media.fresh:
            return p
        self._retire(p, now=True)
        return None

    def _drop_prepared(self, item_id):
        p = self._prepared.pop(item_id, None)
        if p is not None:
            self._retire(p, now=True)

    def _prepare(self, item, warm=True):
        if item.id in self._preparing or item.id in self._prepared:
            return
        plan = formats.choose(item.media.info, self._prefs(item), item.quality)
        if plan is None:
            item.error = "nothing castable"
            self._toast("nothing_castable", title=item.title or item.url)
            if self.want and self.want.item_id == item.id:
                auto = self.want.auto
                self.want = None
                if auto:
                    self._advance()
            return
        self._preparing.add(item.id)
        key, media, item_id, referer = self._prep_key(item), item.media, item.id, item.referer
        max_height, force_proxy = self.settings.max_height or 2160, item.force_proxy

        def refresh(format_id):
            return self.fresh_fn(media.url, format_id, referer) if self.fresh_fn else None

        def job():
            try:
                p = self.prepare_fn(item_id, key, media, plan, self.fetcher, refresh, max_height,
                                    allow_direct=not force_proxy, warm=warm)
            except Exception as e:  # noqa: BLE001
                log.warning("prepare failed: %s", e)
                self.post("prepared", (item_id, None, str(e) or e.__class__.__name__))
                return
            if p.session is not None:
                self.proxy.add(p.session)
            self.post("prepared", (item_id, p, None))

        self._dirty = True
        self.pool.submit(job)

    def _on_prepared(self, payload):
        item_id, p, err = payload
        self._preparing.discard(item_id)
        self._dirty = True
        item = self._item(item_id)
        if item is None:
            if p is not None:
                self._retire(p, now=True)
            return
        if err:
            item.error = err
            self._toast("prepare_failed", detail=err, title=item.title or item.url)
            if self.want and self.want.item_id == item_id:
                auto = self.want.auto
                self.want = None
                if auto:
                    self._advance()
            return
        self._prepared[item_id] = p
        if self.want and self.want.item_id == item_id:
            self._pump()

    def _retire(self, p, now=False):
        """Free a proxy session, after a delay in case the TV is still reading it."""
        if p is None or p.session is None:
            return
        if now:
            self.proxy.remove(p.session)
            return
        self._retired.append((time.monotonic() + 30, p.session))
        self._timer("gc", 31)

    def _on_timer_gc(self, _):
        now = time.monotonic()
        keep = []
        for when, session in self._retired:
            if when <= now:
                self.proxy.remove(session)
            else:
                keep.append((when, session))
        self._retired = keep
        if keep:
            self._timer("gc", 31)

    def _forget(self, item):
        self._drop_prepared(item.id)
        self._prep_after_resolve.discard(item.id)

    def _trim_history(self):
        extra = self.cur - HISTORY_LIMIT
        if extra > 0:
            for it in self.items[:extra]:
                self._forget(it)
            del self.items[:extra]
            self.cur -= extra

    def _next_item(self):
        """What plays when the current item ends: the same one again in a loop. None at the end."""
        if self.loop and self.loaded is not None:
            item = self._item(self.loaded.item_id)
            if item is not None:
                return item
        return self.items[self.cur + 1] if 0 <= self.cur + 1 < len(self.items) else None

    def _is_next(self, item):
        return self._next_item() is item

    def _schedule_prep_next(self):
        """Resolve and warm the next item about a minute before the current one ends."""
        L, snap = self.loaded, self.media
        if L is None or not L.started or snap is None or snap.content_id != L.content_id:
            return
        nxt = self._next_item()
        if nxt is None:
            self._cancel("prep_next")
            return
        if nxt.id in self._prepared or nxt.id in self._preparing:
            return
        dur = snap.duration or (self._item(L.item_id) or nxt).duration
        if snap.state != "PLAYING" or not dur:
            delay = 20 if not dur else None
        else:
            delay = (dur - PREP_NEXT_BEFORE_END - snap.position_now()) / max(snap.rate, 0.1)
        if delay is not None:
            self._timer("prep_next", max(delay, 5))

    def _on_timer_prep_next(self, _):
        nxt = self._next_item()
        if nxt is None or nxt.error:
            return
        if nxt.media and nxt.media.fresh:
            if self.proxy.ip is not None:
                self._prepare(nxt)
        else:
            self._prep_after_resolve.add(nxt.id)
            self._resolve(nxt)

    # ---- device ---------------------------------------------------------------------------------

    def _connect_device(self):
        if self._connecting or self._device_ready():
            return
        self._connecting = True
        uuid = self.settings.device

        def job():
            info = self.devices.find(uuid, timeout=8)
            if info is None:
                self.post("device_failed", uuid)
                return
            self.post("device_found", info.host)
            try:
                cc = self.devices.connect(info)
                cc.wait(timeout=10)
            except Exception as e:  # noqa: BLE001
                log.warning("connecting to %s failed: %s", info.friendly_name, e)
                self.post("device_failed", uuid)
                return
            self.post("device_connected", cc)

        self.pool.submit(job)

    def _start_proxy(self, host):
        """Listen on the interface that reaches the TV (its address may change), for the TV only."""
        try:
            self.proxy.start(lan_ip_for(host))
            self.proxy.allow(host, self.proxy.ip)
            return True
        except OSError as e:
            log.warning("cannot start proxy: %s", e)
            return False

    def _on_device_found(self, host):
        # Start preparing (and warming) while the cast connection is still being set up.
        if self._start_proxy(host):
            self._pump()

    def _on_device_connected(self, cc):
        self._connecting = False
        if self.device is not None:
            self.device.close()
        self.device = self.device_factory(cc, self.post)
        self.conn = "CONNECTED"
        self._start_proxy(self.device.host)
        self.device.refresh()
        self.device_list = self.devices.list()
        self._dirty = True
        self._pump()

    def _on_device_failed(self, _uuid):
        self._connecting = False
        self._dirty = True
        if self.want is not None:
            self.want = None
            self._toast("tv_not_found")

    def _on_devices_changed(self, _):
        self.device_list = self.devices.list()
        self._dirty = True
        if self.want is not None and not self._device_ready():
            self._connect_device()

    def _switch_device(self):
        position = self.media.position_now() if self.media and self.loaded else None
        replay = self.cur if self.loaded is not None else None
        if self.loaded is not None:
            self._retire(self.loaded.prepared)
            self.loaded = None
        if self.device is not None:
            self.device.stop()
            self.device.close()
            self.device = None
        self.conn = "DISCONNECTED"
        self.media = None
        if replay is not None and 0 <= replay < len(self.items):
            self._play_index(replay, position=position)
        else:
            self._connect_device()

    def _on_connection(self, status):
        self.conn = status
        self._dirty = True
        if status == "CONNECTED" and self.device:
            # The TV may have come back with a new address.
            self._start_proxy(self.device.host)
            self.device.refresh()
            self._pump()

    def _on_receiver(self, d):
        self.volume = {"level": d.get("volume"), "muted": bool(d.get("muted"))}
        prev, self.app_id = self.app_id, d.get("app_id")
        self._dirty = True
        L = self.loaded
        if L is not None and L.started and self.app_id != DEFAULT_MEDIA_RECEIVER and prev == DEFAULT_MEDIA_RECEIVER:
            # The receiver closed (TV off, another app opened): our item is no longer playing.
            item = self._item(L.item_id)
            if item and self.media:
                item.resume = self.media.position_now()
            self._retire(L.prepared)
            self.loaded = None
            self._cancel("sb")
            self._cancel("prep_next")
            if self.app_id is not None:
                self._toast("taken_over", level="info")

    # ---- TV media status --------------------------------------------------------------------

    def _on_media(self, snap):
        self.media = snap
        self._dirty = True
        L = self.loaded
        active = snap.state in ("PLAYING", "PAUSED", "BUFFERING")
        if L is None:
            self.external = active and bool(snap.content_id) and not self._ours(snap.content_id)
            return
        if snap.content_id != L.content_id:
            if active and snap.content_id and not self._ours(snap.content_id):
                self._retire(L.prepared)
                self.loaded = None
                self.external = True
                self._cancel("sb")
                self._cancel("prep_next")
                self._toast("taken_over", level="info")
            return
        item = self._item(L.item_id)
        self._last_activity = time.monotonic()
        if active:
            if snap.state == "PLAYING" and not L.started:
                L.started = True
                self._cancel("load_timeout")
                log.info("item %s playing %.1fs after LOAD", L.item_id, time.monotonic() - L.sent_at)
            if item is not None and L.started:
                item.resume = snap.position
            if snap.state == "PLAYING":
                self._sb_check()
            self._schedule_prep_next()
            self._timer("refresh", 30)
            return
        if snap.state != "IDLE":
            return
        reason = snap.idle_reason
        near_end = bool(snap.duration) and snap.position >= (snap.duration or 0) - 3
        if reason == "FINISHED" or (reason is None and L.started and near_end):
            if item is not None:
                item.resume = 0.0
            self._retire(L.prepared)
            self.loaded = None
            self._cancel("sb")
            self._cancel("load_timeout")
            if self.want is not None:
                return  # the user already picked what plays now
            if self.loop and L.started and item is not None:
                self._play_index(self._index(item.id), auto=True, position=0.0)
            else:
                self._advance()
        elif reason == "ERROR":
            self._tv_failed(L, self._recent_error("playback error"))
        elif reason == "CANCELLED":
            self._retire(L.prepared)
            self.loaded = None
            self._cancel("sb")
            self._cancel("prep_next")
            self._cancel("load_timeout")

    def _on_receiver_error(self, d):
        """CAF also reports errors it recovers from (severity 1 and 2): only remember those, for the
        message if the media status later goes IDLE with ERROR. Severity 3 and LOAD_FAILED are fatal."""
        L = self.loaded
        detail = d.get("reason") or str(d.get("code") or d.get("type"))
        self._error_detail = (time.monotonic(), detail)
        if L is None or L.started:
            return
        if d.get("type") == "LOAD_FAILED":
            self._tv_failed(L, detail)
        elif (d.get("severity") or 0) >= 3 and time.monotonic() - L.sent_at > 0.3:
            # (an ERROR within 0.3 s of a LOAD most likely belongs to the media it replaced)
            self._tv_failed(L, detail)

    def _recent_error(self, default):
        when, detail = self._error_detail
        return detail if detail and time.monotonic() - when < 10 else default

    def _on_command_failed(self, d):
        if d.get("command") == "load" and self.loaded is not None and not self.loaded.started:
            self._tv_failed(self.loaded, d.get("error") or "load failed")

    def _on_timer_load_timeout(self, _):
        L = self.loaded
        if L is None or L.started:
            return
        snap = self.media
        if snap and snap.content_id == L.content_id and snap.state == "BUFFERING":
            self._timer("load_timeout", LOAD_TIMEOUT)  # slow, but working
            return
        self._tv_failed(L, "no picture after 45 s")

    def _on_timer_refresh(self, _):
        if self.device and self.loaded is not None:
            self.device.refresh()

    def _tv_failed(self, L, detail):
        """The TV could not play what we sent. Try a safer format before giving up."""
        if self.loaded is not L:
            return
        self.loaded = None
        self._cancel("load_timeout")
        self._cancel("sb")
        self._retire(L.prepared)
        item = self._item(L.item_id)
        if item is None:
            return
        self._dirty = True
        plan = L.prepared.plan
        if not L.started and L.attempts < 4:
            retry = False
            if plan.kind == "dash":
                family = formats.codec_family(plan.video.get("vcodec"))
                opus = (plan.audio.get("acodec") or "").lower() == "opus" and "opus" not in item.exclude
                others = [c for c in self.settings.codecs if c not in item.exclude and c != family]
                if opus and (not family or not others):
                    item.exclude.add("opus")  # no other video codec left to try: blame the audio
                    retry = True
                elif family:
                    item.exclude.add(family)
                    item.quality = None
                    retry = True
            elif plan.kind == "progressive" and L.prepared.direct_url and not item.force_proxy:
                item.force_proxy = True
                retry = True
            if retry:
                log.info("TV failed item %s (%s); retrying with another format", item.id, detail)
                self._toast("tv_retry", level="info", detail=detail, format=item.label or "")
                position = self.want.position if self.want else item.start_position()
                self.want = Want(item.id, position, L.auto, L.attempts + 1)
                self._pump()
                return
        item.error = f"TV: {detail}"
        self._toast("tv_failed", detail=detail, title=item.title or item.url)
        self._advance()

    # ---- SponsorBlock -----------------------------------------------------------------------

    def _sb_check(self):
        L, snap = self.loaded, self.media
        item = self._item(L.item_id) if L else None
        if not (L and L.started and snap and snap.state == "PLAYING" and item and item.segments
                and self.settings.sponsorblock and self.device):
            self._cancel("sb")
            return
        pos = snap.position_now()
        upcoming = None
        for start, end, category in item.segments:
            if (start, end) in L.skipped or end <= pos + 0.5:
                continue
            if start <= pos + 0.3:
                L.skipped.add((start, end))
                self.device.seek(end)
                self.media = replace(snap, position=end, at=time.time())
                self._toast("sb_skipped", level="info", category=category)
                self._timer("sb", 1.0)
                return
            upcoming = start if upcoming is None else min(upcoming, start)
        if upcoming is None:
            self._cancel("sb")
        else:
            self._timer("sb", max(0.05, (upcoming - pos) / max(snap.rate, 0.1)))

    def _on_timer_sb(self, _):
        self._sb_check()

    # ---- lifetime -------------------------------------------------------------------------------

    def _on_timer_idle_check(self, _):
        self._timer("idle_check", 60)
        minutes = self.settings.idle_minutes
        if not minutes or self._active() or self._resolving or self._preparing:
            return
        if time.monotonic() - self._last_activity > minutes * 60:
            log.info("idle for %d min, quitting", minutes)
            if self.on_quit:
                self.on_quit()
            self.post("quit")

    def stop(self):
        self.post("quit")

    def _shutdown(self):
        self._stopping.set()
        if self.device is None:
            return
        L = self.loaded
        if L is not None and L.prepared.session is not None:
            # The TV reads this item through us and we are going away: stop it cleanly instead
            # of leaving it stuck on a spinner when its buffer runs out.
            self.device.stop()
        self.device.close(wait=3.0)
