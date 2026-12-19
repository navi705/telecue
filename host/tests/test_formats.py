"""formats.choose and friends against a real yt-dlp info dict (YouTube, Big Buck Bunny, URLs cut)."""
import copy
import json
import pathlib

import pytest

from telecue_host import formats as F
from telecue_host.formats import Prefs

FIXTURE = pathlib.Path(__file__).parent / "fixtures" / "bbb.json"


@pytest.fixture(scope="module")
def bbb_raw():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


@pytest.fixture
def bbb(bbb_raw):
    return copy.deepcopy(bbb_raw)


def fmt(info, format_id):
    return next(f for f in info["formats"] if f["format_id"] == format_id)


def with_hdr(info, base_id="401", new_id="701"):
    """Add an HDR copy of a format, with a higher bitrate so it is clearly the better one."""
    hdr = dict(fmt(info, base_id), format_id=new_id, dynamic_range="HDR10")
    hdr["tbr"] = (hdr.get("tbr") or 0) * 1.5
    info["formats"].append(hdr)
    return info


# ---- choose: DASH ------------------------------------------------------------------------------

def test_default_prefs_pick_dash_av1_at_highest_height(bbb):
    plan = F.choose(bbb, Prefs())
    assert plan.kind == "dash"
    assert plan.video["format_id"] == "401"
    assert F.codec_family(plan.video["vcodec"]) == "av1"
    assert plan.video["height"] == 2160
    assert plan.audio["acodec"] == "opus"
    assert plan.label == "4K60 AV1"


def test_default_audio_is_opus_251(bbb):
    # Opus sounds better than AAC-LC at the same bitrate; the TV plays it (checked on a TCL Google TV)
    assert Prefs().audio == "opus"
    assert F.choose(bbb, Prefs()).audio["format_id"] == "251"


def test_aac_audio_is_the_highest_bitrate_stereo_aac(bbb):
    plan = F.choose(bbb, Prefs(audio="aac"))
    aac = [f for f in bbb["formats"] if F.is_adaptive_audio(f) and f["acodec"].startswith("mp4a")
           and f["audio_channels"] <= 2]
    assert plan.audio["format_id"] == max(aac, key=lambda f: f["abr"])["format_id"] == "140"
    assert plan.audio["audio_channels"] == 2


def test_surround_aac_is_not_chosen_over_stereo(bbb):
    # bbb has 5.1 AAC (256, 258) at higher bitrates than stereo 140; the TV refuses those.
    assert {fmt(bbb, i)["audio_channels"] for i in ("256", "258")} == {6}
    louder = dict(fmt(bbb, "140"), format_id="140-51", audio_channels=6, abr=999, tbr=999)
    bbb["formats"].append(louder)
    assert F.pick_audio(bbb["formats"], Prefs(audio="aac"))["format_id"] == "140"


def test_surround_aac_is_used_when_nothing_else_exists(bbb):
    only = [fmt(bbb, "258"), fmt(bbb, "256")]
    assert F.pick_audio(only, Prefs())["format_id"] == "258"
    assert F.pick_audio(only, Prefs(audio="aac"))["format_id"] == "258"


def test_unknown_channel_count_counts_as_stereo(bbb):
    a = dict(fmt(bbb, "140"), format_id="140-x", audio_channels=None, abr=200)
    assert F.pick_audio([fmt(bbb, "140"), a, fmt(bbb, "258")], Prefs(audio="aac"))["format_id"] == "140-x"


def test_max_height_1080(bbb):
    plan = F.choose(bbb, Prefs(max_height=1080))
    assert plan.kind == "dash"
    assert plan.video["format_id"] == "399"
    assert plan.video["height"] == 1080
    assert plan.label == "1080p60 AV1"


def test_codecs_without_av1_prefers_vp9(bbb):
    plan = F.choose(bbb, Prefs(codecs=["vp9", "h264"]))
    assert plan.video["format_id"] == "315"
    assert F.codec_family(plan.video["vcodec"]) == "vp9"


def test_h264_only_takes_the_tallest_h264(bbb):
    plan = F.choose(bbb, Prefs(codecs=["h264"]))
    assert plan.video["format_id"] == "299"
    assert plan.video["height"] == 1080


def test_max_fps_30_prefers_height_over_codec_rank(bbb):
    plan = F.choose(bbb, Prefs(max_fps=30))
    assert plan.video["format_id"] == "247"  # VP9 720p30 beats AV1 480p30
    assert plan.video["fps"] <= 30


def test_nothing_small_enough_takes_the_smallest(bbb):
    plan = F.choose(bbb, Prefs(max_height=100))
    assert plan.video["format_id"] == "394"
    assert plan.video["height"] == 144


def test_override_format_id(bbb):
    plan = F.choose(bbb, Prefs(), override="303")
    assert plan.kind == "dash"
    assert plan.video["format_id"] == "303"


@pytest.mark.parametrize("override", ["nope", "18", "140"])
def test_override_that_is_not_adaptive_video_is_ignored(bbb, override):
    plan = F.choose(bbb, Prefs(), override=override)
    assert plan.video["format_id"] == "401"


def test_hdr_filtered_out_by_default(bbb):
    with_hdr(bbb)
    assert F.choose(bbb, Prefs()).video["format_id"] == "401"


def test_hdr_allowed_wins_a_tie(bbb):
    with_hdr(bbb)
    plan = F.choose(bbb, Prefs(hdr=True))
    assert plan.video["format_id"] == "701"
    assert plan.label == "4K60 AV1 HDR"


def test_only_hdr_and_hdr_off_falls_back(bbb):
    """With every adaptive video HDR and hdr off, no DASH video is usable."""
    for f in bbb["formats"]:
        if F.is_adaptive_video(f):
            f["dynamic_range"] = "HDR10"
    assert F.pick_video(bbb["formats"], Prefs()) is None
    plan = F.choose(bbb, Prefs())
    assert plan.kind != "dash"


def test_audio_opus(bbb):
    plan = F.choose(bbb, Prefs(audio="opus"))
    assert plan.audio["format_id"] == "251"
    assert plan.audio["acodec"] == "opus"


def test_audio_never_picks_drc_or_surround_codecs(bbb):
    for prefs in (Prefs(), Prefs(audio="opus")):
        a = F.pick_audio(bbb["formats"], prefs)
        assert "drc" not in a["format_id"]
        assert a["acodec"] not in ("ac-3", "ec-3")


def test_audio_original_language_before_dubs(bbb):
    dub = dict(fmt(bbb, "140"), format_id="140-dub", language_preference=-10, abr=999)
    orig = dict(fmt(bbb, "140"), format_id="140-orig", language_preference=10)
    bbb["formats"] += [dub, orig]
    assert F.pick_audio(bbb["formats"], Prefs(audio="aac"))["format_id"] == "140-orig"
    assert F.pick_audio(bbb["formats"], Prefs())["format_id"] == "140-orig"


def test_no_filesizes_prefers_hls_over_dash(bbb):
    for f in bbb["formats"]:
        f.pop("filesize", None)
    plan = F.choose(bbb, Prefs())
    assert plan.kind == "hls"
    assert plan.single["format_id"] == "628"


def test_no_filesizes_and_no_alternatives_still_dash(bbb):
    bbb["formats"] = [dict(f, filesize=None) for f in bbb["formats"]
                      if F.is_adaptive_video(f) or F.is_adaptive_audio(f)]
    plan = F.choose(bbb, Prefs())
    assert plan.kind == "dash"
    assert plan.video["format_id"] == "401"


# ---- choose: live, generic, nothing ------------------------------------------------------------

def test_live_picks_hls(bbb):
    bbb["is_live"] = True
    plan = F.choose(bbb, Prefs())
    assert plan.kind == "hls"
    assert plan.single["format_id"] == "628"
    assert F.is_hls(plan.single)
    assert plan.label == "2160p"


def test_live_status_with_max_height(bbb):
    bbb["live_status"] = "is_live"
    plan = F.choose(bbb, Prefs(max_height=1080))
    assert plan.kind == "hls"
    assert plan.single["format_id"] == "312"
    assert plan.single["height"] == 1080


def test_live_without_hls_is_not_castable(bbb):
    bbb["is_live"] = True
    bbb["formats"] = [f for f in bbb["formats"] if not F.is_hls(f)]
    assert F.choose(bbb, Prefs()) is None


def test_live_hls_without_video_is_skipped():
    info = {"is_live": True, "formats": [
        {"format_id": "a", "protocol": "m3u8_native", "url": "https://e.x/a.m3u8", "vcodec": "none"},
        {"format_id": "v", "protocol": "m3u8", "url": "https://e.x/v.m3u8"},
    ]}
    plan = F.choose(info, Prefs())
    assert plan.single["format_id"] == "v"
    assert plan.label == "HLS"


def test_generic_site_single_progressive_mp4_unknown_codecs():
    info = {"id": "clip", "formats": [
        {"format_id": "0", "url": "https://example.com/clip.mp4", "ext": "mp4", "protocol": "https",
         "vcodec": None, "acodec": None},
    ]}
    plan = F.choose(info, Prefs())
    assert plan.kind == "progressive"
    assert plan.single["url"] == "https://example.com/clip.mp4"
    assert plan.label == ""


def test_generic_info_without_formats_list_uses_the_info_itself():
    info = {"url": "https://example.com/v.mp4", "ext": "mp4", "protocol": "https", "height": 720}
    plan = F.choose(info, Prefs())
    assert plan.kind == "progressive"
    assert plan.single is info
    assert plan.label == "720p"


def test_progressive_taller_than_hls_wins():
    formats = [
        {"format_id": "p", "url": "https://e.x/p.mp4", "ext": "mp4", "protocol": "https", "height": 720},
        {"format_id": "h", "url": "https://e.x/h.m3u8", "protocol": "m3u8_native", "height": 480},
    ]
    assert F.choose({"formats": formats}, Prefs()).single["format_id"] == "p"
    formats[1]["height"] = 1080
    assert F.choose({"formats": formats}, Prefs()).single["format_id"] == "h"


def test_progressive_respects_max_height():
    formats = [
        {"format_id": "hi", "url": "https://e.x/1.mp4", "ext": "mp4", "protocol": "https", "height": 2160},
        {"format_id": "lo", "url": "https://e.x/2.mp4", "ext": "mp4", "protocol": "https", "height": 720},
    ]
    assert F.choose({"formats": formats}, Prefs(max_height=1080)).single["format_id"] == "lo"


def test_nothing_castable_returns_none(bbb):
    storyboards = [f for f in bbb["formats"] if f["protocol"] == "mhtml"]
    assert storyboards
    assert F.choose({"formats": storyboards}, Prefs()) is None
    assert F.choose({"formats": [
        {"format_id": "a", "url": "https://e.x/a", "protocol": "https", "vcodec": "none", "acodec": "opus"},
        {"format_id": "r", "url": "rtmp://e.x/live", "protocol": "rtmp"},
    ]}, Prefs()) is None


# ---- labels and choices ------------------------------------------------------------------------

@pytest.mark.parametrize("f,label", [
    ({"height": 2160, "fps": 60, "vcodec": "av01.0.13M.08"}, "4K60 AV1"),
    ({"height": 1080, "fps": 60, "vcodec": "avc1.64002A"}, "1080p60 H.264"),
    ({"height": 720, "fps": 30, "vcodec": "avc1.4D401F"}, "720p H.264"),
    ({"height": 4320, "fps": 30, "vcodec": "vp09.00.51.08"}, "8K VP9"),
    ({"height": 2160, "fps": 60, "vcodec": "vp9", "dynamic_range": "HDR10"}, "4K60 VP9 HDR"),
    ({"height": 480, "fps": None, "vcodec": "hev1.1.6"}, "480p ?"),
    ({"height": 1440, "fps": 59.94, "vcodec": "av01"}, "1440p59 AV1"),
])
def test_video_label(f, label):
    assert F.video_label(f) == label


def test_video_label_on_real_formats(bbb):
    assert F.video_label(fmt(bbb, "401")) == "4K60 AV1"
    assert F.video_label(fmt(bbb, "299")) == "1080p60 H.264"
    assert F.video_label(fmt(bbb, "136")) == "720p H.264"


def test_video_choices_default(bbb):
    choices = F.video_choices(bbb["formats"], Prefs())
    ids = [f["format_id"] for f in choices]
    assert ids[:6] == ["401", "315", "400", "308", "399", "303"]
    assert len(ids) == 24
    assert all(F.is_adaptive_video(f) for f in choices)
    keys = [(f["height"], f["fps"], F.codec_family(f["vcodec"])) for f in choices]
    assert len(set(keys)) == len(keys)
    heights = [f["height"] for f in choices]
    assert heights == sorted(heights, reverse=True)


def test_video_choices_respects_codecs(bbb):
    choices = F.video_choices(bbb["formats"], Prefs(codecs=["h264"]))
    assert choices[0]["format_id"] == "299"
    assert {F.codec_family(f["vcodec"]) for f in choices} == {"h264"}


def test_video_choices_keeps_hdr_and_sdr_apart(bbb):
    with_hdr(bbb)
    ids = [f["format_id"] for f in F.video_choices(bbb["formats"], Prefs())]
    assert "401" in ids and "701" in ids


def test_codec_family():
    assert F.codec_family("av01.0.13M.08") == "av1"
    assert F.codec_family("vp09.00.51.08") == "vp9"
    assert F.codec_family("VP9") == "vp9"
    assert F.codec_family("avc3.640028") == "h264"
    assert F.codec_family("hvc1.2.4.L153") is None
    assert F.codec_family(None) is None
