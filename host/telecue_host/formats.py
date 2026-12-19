"""Choosing what the TV plays from yt-dlp's format list. Pure functions, no network.

Plans:
  dash        separate video + audio files (YouTube adaptive formats), served as a DASH manifest
  progressive one file with both audio and video
  hls         an m3u8 playlist
"""
from dataclasses import dataclass, field

HTTP = ("https", "http")
HLS = ("m3u8_native", "m3u8")


def codec_family(vcodec):
    v = (vcodec or "").lower()
    if v.startswith("av01"):
        return "av1"
    if v.startswith(("vp09", "vp9")):
        return "vp9"
    if v.startswith(("avc1", "avc3", "h264")):
        return "h264"
    return None


def _has(codec):
    return codec not in (None, "none")


def is_adaptive_video(f):
    return (f.get("protocol") in HTTP and _has(f.get("vcodec")) and not _has(f.get("acodec"))
            and f.get("height") and f.get("url") and codec_family(f.get("vcodec")))


def is_adaptive_audio(f):
    codec = (f.get("acodec") or "").lower()
    return (f.get("protocol") in HTTP and _has(f.get("acodec")) and not _has(f.get("vcodec"))
            and f.get("url") and (codec.startswith("mp4a") or codec == "opus")
            and "drc" not in (f.get("format_id") or "").lower())


def is_progressive(f):
    # yt-dlp leaves codecs unknown (None) for many generic sites; treat unknown as "has both"
    if f.get("protocol") not in HTTP or not f.get("url"):
        return False
    if f.get("vcodec") == "none" or f.get("acodec") == "none":
        return False
    return (f.get("ext") or "") in ("mp4", "webm", "m4v", "mov", "") or _has(f.get("vcodec"))


def is_hls(f):
    return f.get("protocol") in HLS and f.get("url") and f.get("vcodec") != "none"


def is_hdr(f):
    return (f.get("dynamic_range") or "SDR").upper() != "SDR"


@dataclass
class Prefs:
    codecs: list = field(default_factory=lambda: ["av1", "vp9", "h264"])
    max_height: int = 2160
    max_fps: int = 60
    hdr: bool = False
    audio: str = "opus"


def video_label(f):
    fps = f.get("fps") or 0
    codec = {"av1": "AV1", "vp9": "VP9", "h264": "H.264"}.get(codec_family(f.get("vcodec")), "?")
    h = f.get("height") or 0
    name = {2160: "4K", 4320: "8K"}.get(h, f"{h}p")
    return f"{name}{int(fps) if fps > 30 else ''} {codec}{' HDR' if is_hdr(f) else ''}".strip()


def video_choices(formats, prefs):
    """Adaptive video formats the user may pick from, best first (one per height/fps/codec/HDR)."""
    rank = {c: i for i, c in enumerate(prefs.codecs)}
    seen, out = set(), []
    cands = [f for f in formats if is_adaptive_video(f) and codec_family(f["vcodec"]) in rank]
    cands.sort(key=lambda f: (f["height"], f.get("fps") or 0, -rank[codec_family(f["vcodec"])],
                              f.get("tbr") or 0), reverse=True)
    for f in cands:
        key = (f["height"], round(f.get("fps") or 0), codec_family(f["vcodec"]), is_hdr(f))
        if key not in seen:
            seen.add(key)
            out.append(f)
    return out


def pick_video(formats, prefs, override=None):
    if override:
        for f in formats:
            if f.get("format_id") == override and is_adaptive_video(f):
                return f
    rank = {c: i for i, c in enumerate(prefs.codecs)}
    usable = [f for f in formats if is_adaptive_video(f) and codec_family(f["vcodec"]) in rank
              and (prefs.hdr or not is_hdr(f))]
    if not usable:
        return None
    fitting = [f for f in usable if f["height"] <= prefs.max_height
               and (f.get("fps") or 0) <= prefs.max_fps + 1]
    if not fitting:  # nothing small enough: take the smallest there is
        return min(usable, key=lambda f: (f["height"], rank[codec_family(f["vcodec"])]))
    return max(fitting, key=lambda f: (f["height"], min(f.get("fps") or 0, prefs.max_fps),
                                       -rank[codec_family(f["vcodec"])], is_hdr(f), f.get("tbr") or 0))


def pick_audio(formats, prefs):
    usable = [f for f in formats if is_adaptive_audio(f)]
    if not usable:
        return None
    want = "opus" if prefs.audio == "opus" else "mp4a"

    def key(f):
        return (f.get("language_preference") or 0,          # original track before dubs
                (f.get("audio_channels") or 2) <= 2,         # the TV refuses 5.1 AAC (formats 256, 258)
                (f.get("acodec") or "").lower().startswith(want),
                f.get("abr") or f.get("tbr") or 0)

    return max(usable, key=key)


def pick_progressive(formats, prefs):
    usable = [f for f in formats if is_progressive(f)]
    if not usable:
        return None
    fitting = [f for f in usable if (f.get("height") or 0) <= prefs.max_height] or usable
    return max(fitting, key=lambda f: (f.get("height") or 0, f.get("tbr") or 0,
                                       f.get("ext") == "mp4"))


def pick_hls(formats, prefs):
    usable = [f for f in formats if is_hls(f)]
    if not usable:
        return None
    fitting = [f for f in usable if (f.get("height") or 0) <= prefs.max_height] or usable
    return max(fitting, key=lambda f: (f.get("height") or 0, f.get("tbr") or 0))


@dataclass
class Plan:
    kind: str                       # "dash" | "progressive" | "hls"
    video: dict | None = None       # dash: the video format
    audio: dict | None = None       # dash: the audio format
    single: dict | None = None      # progressive / hls: the one format

    @property
    def label(self):
        if self.kind == "dash":
            return video_label(self.video)
        f = self.single or {}
        h = f.get("height")
        return f"{h}p" if h else ("HLS" if self.kind == "hls" else "")


def choose(info, prefs, override=None):
    """Pick a plan for a yt-dlp info dict, or None if nothing is castable."""
    formats = info.get("formats") or [info]
    if info.get("is_live") or info.get("live_status") == "is_live":
        hls = pick_hls(formats, prefs)
        return Plan("hls", single=hls) if hls else None
    video, audio = pick_video(formats, prefs, override), pick_audio(formats, prefs)
    if video and audio and video.get("filesize") and audio.get("filesize"):
        return Plan("dash", video=video, audio=audio)
    prog, hls = pick_progressive(formats, prefs), pick_hls(formats, prefs)
    if prog and (not hls or (prog.get("height") or 0) >= (hls.get("height") or 0)):
        return Plan("progressive", single=prog)
    if hls:
        return Plan("hls", single=hls)
    if video and audio:  # sizes unknown: the proxy learns them from the first response
        return Plan("dash", video=video, audio=audio)
    return None
