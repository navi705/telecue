"""Cast device discovery (mDNS, plus the last known address of each device) and the connection to one.

The TV's IP is dynamic, so devices are always found by UUID. Discovery keeps running, so an address
change is picked up, and pychromecast reconnects on its own.
"""
import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from .paths import data_file

log = logging.getLogger(__name__)

DEFAULT_MEDIA_RECEIVER = "CC1AD845"
_KNOWN = "known_hosts.json"


def _load_known():
    try:
        with open(data_file(_KNOWN), encoding="utf-8") as f:
            data = json.load(f)
        return {k: v for k, v in data.items() if isinstance(v, str)}
    except (OSError, ValueError, AttributeError):
        return {}


def _save_known(known):
    try:
        with open(data_file(_KNOWN), "w", encoding="utf-8") as f:
            json.dump(known, f)
    except OSError:
        pass


class DeviceManager:
    def __init__(self, on_change):
        import pychromecast
        import zeroconf
        from pychromecast.discovery import CastBrowser, SimpleCastListener

        self._pychromecast = pychromecast
        self._on_change = on_change
        self._known = _load_known()
        self._cond = threading.Condition()
        self.zconf = zeroconf.Zeroconf()
        self.browser = CastBrowser(SimpleCastListener(self._changed, self._removed, self._changed),
                                   self.zconf, list(set(self._known.values())))
        self.browser.start_discovery()

    def _changed(self, uuid, _service):
        info = self.browser.devices.get(uuid)
        if info and info.host and self._known.get(str(uuid)) != info.host:
            self._known[str(uuid)] = info.host
            _save_known(self._known)
        with self._cond:
            self._cond.notify_all()
        self._on_change()

    def _removed(self, _uuid, _service, _info):
        self._on_change()

    def _infos(self):
        for _ in range(3):
            try:
                return dict(self.browser.devices)
            except RuntimeError:  # changed while copying
                time.sleep(0.01)
        return {}

    def list(self):
        out = []
        for uuid, ci in self._infos().items():
            if ci.cast_type not in (None, "cast"):  # groups and speakers cannot show video
                continue
            out.append({"uuid": str(uuid), "name": ci.friendly_name or "?", "model": ci.model_name or "",
                        "host": ci.host})
        return sorted(out, key=lambda d: d["name"].lower())

    def find(self, uuid=None, timeout=8.0):
        """CastInfo of the wanted device (or of the only video device), waiting for discovery."""
        deadline = time.monotonic() + timeout
        with self._cond:
            while True:
                infos = {str(k): v for k, v in self._infos().items() if v.cast_type in (None, "cast")}
                if uuid and uuid in infos:
                    return infos[uuid]
                if not uuid and len(infos) == 1:
                    return next(iter(infos.values()))
                left = deadline - time.monotonic()
                if left <= 0:
                    return None
                self._cond.wait(min(left, 0.5))

    def connect(self, cast_info):
        cc = self._pychromecast.get_chromecast_from_cast_info(cast_info, self.zconf, tries=None,
                                                              retry_wait=3, timeout=10)
        cc.start()
        return cc

    def close(self):
        try:
            self.browser.stop_discovery()
        except Exception:  # noqa: BLE001
            pass


@dataclass
class MediaSnapshot:
    state: str                  # PLAYING, PAUSED, BUFFERING, IDLE, UNKNOWN
    idle_reason: str | None
    position: float
    duration: float | None
    content_id: str | None
    rate: float
    at: float                   # time.time() when position was measured

    def position_now(self):
        if self.state == "PLAYING":
            return self.position + (time.time() - self.at) * (self.rate or 1)
        return self.position


class CastDevice:
    """pychromecast callbacks become player events; commands run in order on one IO thread so
    the player never blocks on the network."""

    def __init__(self, cc, post):
        self.cc = cc
        self.mc = cc.media_controller
        self.post = post
        self.uuid = str(cc.uuid)
        self.name = cc.cast_info.friendly_name or "TV"
        self._io = ThreadPoolExecutor(1, thread_name_prefix="cast-io")
        self.mc.register_status_listener(self)
        cc.register_status_listener(self)
        cc.register_connection_listener(self)
        self._spy()

    @property
    def host(self):
        return getattr(self.cc.socket_client, "host", None) or self.cc.cast_info.host

    def _spy(self):
        """pychromecast hides receiver ERROR messages (detailedErrorCode, severity); catch them.
        LOAD_FAILED is not handled here: pychromecast reports it through load_media_failed."""
        orig = self.mc.receive_message

        def receive(message, data):
            if data.get("type") == "ERROR":
                log.info("receiver ERROR: %s", {k: v for k, v in data.items() if k not in ("type", "media")})
                self.post("receiver_error", {"type": "ERROR", "reason": data.get("reason"),
                                             "code": data.get("detailedErrorCode"),
                                             "severity": data.get("severity")})
            return orig(message, data)

        self.mc.receive_message = receive

    # ---- listeners (pychromecast socket thread) -----------------------------------------------

    def new_media_status(self, s):
        self.post("media", MediaSnapshot(
            state=s.player_state or "UNKNOWN", idle_reason=s.idle_reason,
            position=float(s.current_time or 0), duration=s.duration, content_id=s.content_id,
            rate=float(s.playback_rate or 1), at=time.time()))

    def load_media_failed(self, _item_id, error_code):
        self.post("receiver_error", {"type": "LOAD_FAILED", "code": error_code})

    def new_cast_status(self, s):
        self.post("receiver", {"volume": s.volume_level, "muted": s.volume_muted, "app_id": s.app_id,
                               "app": s.display_name})

    def new_connection_status(self, s):
        self.post("connection", s.status)

    # ---- commands -----------------------------------------------------------------------------

    def _run(self, name, fn, *args, **kwargs):
        def job():
            try:
                fn(*args, **kwargs)
            except Exception as e:  # noqa: BLE001
                log.warning("cast %s failed: %s", name, e)
                self.post("command_failed", {"command": name, "error": str(e)})

        self._io.submit(job)

    def load(self, url, content_type, metadata, start=0.0, extra=None):
        self._run("load", self.mc.play_media, url, content_type, stream_type="BUFFERED",
                  metadata=metadata, current_time=start or None, autoplay=True, media_info=extra or {})

    def play(self):
        self._run("play", self.mc.play)

    def pause(self):
        self._run("pause", self.mc.pause)

    def seek(self, t):
        self._run("seek", self.mc.seek, max(0.0, float(t)))

    def stop(self, quit_app=True):
        def job():
            try:
                self.mc.stop(timeout=5)
            except Exception:  # noqa: BLE001
                pass
            if quit_app and self.cc.app_id == DEFAULT_MEDIA_RECEIVER:
                self.cc.quit_app()

        self._run("stop", job)

    def set_volume(self, level):
        self._run("volume", self.cc.set_volume, min(1.0, max(0.0, float(level))))

    def set_muted(self, muted):
        self._run("mute", self.cc.set_volume_muted, bool(muted))

    def refresh(self):
        self._run("status", self.mc.update_status)

    def close(self, wait=0.0):
        """Disconnect. With wait > 0, first give queued commands (like a final stop) that long."""
        if wait > 0:
            done = threading.Event()
            self._io.submit(done.set)
            done.wait(wait)
        self._io.shutdown(wait=False, cancel_futures=True)
        try:
            self.cc.disconnect(timeout=2)
        except Exception:  # noqa: BLE001
            pass
