"""User settings. The extension owns them (chrome.storage) and sends them on connect and on change."""
from dataclasses import dataclass, field, fields

from .hotkeys import ACTIONS as HOTKEY_ACTIONS, DEFAULTS as DEFAULT_HOTKEYS, parse as parse_hotkey

CODECS = ("av1", "vp9", "h264")
SB_CATEGORIES = ("sponsor", "selfpromo", "interaction", "intro", "outro", "preview", "music_offtopic", "filler")


@dataclass
class Settings:
    device: str | None = None          # Cast device UUID; None = the only one found
    codecs: list = field(default_factory=lambda: list(CODECS))  # preference order
    max_height: int = 2160
    max_fps: int = 60
    hdr: bool = False
    audio: str = "opus"                # "opus" (better sound) or "aac"
    sponsorblock: bool = True
    sb_categories: list = field(default_factory=lambda: ["sponsor", "selfpromo", "interaction"])
    idle_minutes: int = 15             # quit the host after this long with nothing to do (0 = never)
    youtube_login: bool = False        # use the YouTube sign-in from Chrome when YouTube asks for one
    auto_update: bool = True           # keep yt-dlp current (sites change, old versions break)
    hotkeys: dict = field(default_factory=lambda: dict(DEFAULT_HOTKEYS))  # action -> "Alt+Shift+P", "" = none
    media_keys: bool = False           # the keyboard's play/pause, next and previous keys too

    def update(self, data):
        """Apply known keys from the extension, ignoring junk and wrong types."""
        if not isinstance(data, dict):
            return
        for f in fields(self):
            if f.name not in data:
                continue
            value = data[f.name]
            if f.name == "codecs":
                value = [c for c in value if c in CODECS] if isinstance(value, list) else None
                if not value:
                    continue
            elif f.name == "sb_categories":
                if not isinstance(value, list):
                    continue
                value = [c for c in value if c in SB_CATEGORIES]
            elif f.name == "audio":
                if value not in ("aac", "opus"):
                    continue
            elif f.name == "device":
                if value is not None and not isinstance(value, str):
                    continue
            elif f.name in ("max_height", "max_fps", "idle_minutes"):
                if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                    continue
            elif f.name == "hotkeys":
                if not isinstance(value, dict):
                    continue
                value = _checked_hotkeys(value, self.hotkeys)
            elif f.name in ("hdr", "sponsorblock", "youtube_login", "auto_update", "media_keys"):
                if not isinstance(value, bool):
                    continue
            setattr(self, f.name, value)


def _checked_hotkeys(value, current):
    """Known actions with "" or a valid accelerator; any other value keeps the current one. A combo
    an earlier action already has is dropped to ""."""
    out, used = {}, set()
    for action in HOTKEY_ACTIONS:
        accel = value.get(action)
        if accel != "" and parse_hotkey(accel) is None:
            accel = current.get(action, "")
        combo = parse_hotkey(accel)
        if combo in used:
            accel = ""
        elif combo:
            used.add(combo)
        out[action] = accel
    return out
