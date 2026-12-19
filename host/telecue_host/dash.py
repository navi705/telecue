"""A static on-demand DASH manifest for separate video and audio files served by the proxy."""
from xml.sax.saxutils import quoteattr


def container(fmt):
    return "webm" if fmt.get("ext") == "webm" else "mp4"


def mime(fmt, kind):
    return f"{kind}/{container(fmt)}"


def representation(fmt, kind, url, init_end, index):
    codec = fmt.get("vcodec") if kind == "video" else fmt.get("acodec")
    attrs = {
        "id": str(fmt.get("format_id")),
        "codecs": codec or "",
        "bandwidth": str(int((fmt.get("tbr") or (8000 if kind == "video" else 128)) * 1000)),
    }
    if kind == "video":
        attrs.update(width=str(fmt.get("width") or 0), height=str(fmt.get("height") or 0),
                     frameRate=str(fmt.get("fps") or 30))
    else:
        attrs["audioSamplingRate"] = str(fmt.get("asr") or 48000)
    a = " ".join(f"{k}={quoteattr(v)}" for k, v in attrs.items())
    return (f"<Representation {a}><BaseURL>{url}</BaseURL>"
            f'<SegmentBase indexRange="{index[0]}-{index[1]}">'
            f'<Initialization range="0-{init_end}"/></SegmentBase></Representation>')


def build_mpd(duration, video, audio):
    """video/audio: (fmt, url, init_end, (index_start, index_end))."""
    vf, af = video[0], audio[0]
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" profiles="urn:mpeg:dash:profile:isoff-on-demand:2011" type="static" mediaPresentationDuration="PT{float(duration or 0):.3f}S" minBufferTime="PT1S">
  <Period>
    <AdaptationSet contentType="video" mimeType="{mime(vf, 'video')}" subsegmentAlignment="true">
      {representation(vf, "video", *video[1:])}
    </AdaptationSet>
    <AdaptationSet contentType="audio" mimeType="{mime(af, 'audio')}" subsegmentAlignment="true">
      {representation(af, "audio", *audio[1:])}
    </AdaptationSet>
  </Period>
</MPD>
"""
