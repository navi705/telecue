import xml.etree.ElementTree as ET

from telecue_host import dash

NS = {"d": "urn:mpeg:dash:schema:mpd:2011"}

VIDEO = {"format_id": "401", "ext": "mp4", "vcodec": "av01.0.13M.08", "acodec": "none", "width": 3840,
         "height": 2160, "fps": 60, "tbr": 8844.395}
AUDIO = {"format_id": "251", "ext": "webm", "vcodec": "none", "acodec": "opus", "asr": 48000, "tbr": 128.668}


def build(video=VIDEO, audio=AUDIO, duration=634.5):
    return dash.build_mpd(duration, (video, "f/v", 741, (742, 1981)), (audio, "f/a", 258, (259, 1300)))


def adaptation(root, kind):
    sets = [s for s in root.iterfind("d:Period/d:AdaptationSet", NS) if s.get("contentType") == kind]
    assert len(sets) == 1
    return sets[0]


def test_container_and_mime():
    assert dash.container({"ext": "webm"}) == "webm"
    assert dash.container({"ext": "m4a"}) == "mp4"
    assert dash.container({}) == "mp4"
    assert dash.mime({"ext": "webm"}, "audio") == "audio/webm"
    assert dash.mime({"ext": "mp4"}, "video") == "video/mp4"


def test_mpd_structure():
    root = ET.fromstring(build().encode("utf-8"))
    assert root.tag == "{urn:mpeg:dash:schema:mpd:2011}MPD"
    assert root.get("type") == "static"
    assert root.get("profiles") == "urn:mpeg:dash:profile:isoff-on-demand:2011"
    assert root.get("mediaPresentationDuration") == "PT634.500S"
    assert len(root.findall("d:Period", NS)) == 1
    assert len(root.findall(".//d:Representation", NS)) == 2


def test_video_representation():
    root = ET.fromstring(build())
    aset = adaptation(root, "video")
    assert aset.get("mimeType") == "video/mp4"
    reps = aset.findall("d:Representation", NS)
    assert len(reps) == 1
    rep = reps[0]
    assert rep.get("id") == "401"
    assert rep.get("codecs") == "av01.0.13M.08"
    assert rep.get("width") == "3840" and rep.get("height") == "2160"
    assert rep.get("frameRate") == "60"
    assert rep.get("bandwidth") == str(int(8844.395 * 1000))
    assert rep.find("d:BaseURL", NS).text == "f/v"
    sb = rep.find("d:SegmentBase", NS)
    assert sb.get("indexRange") == "742-1981"
    assert sb.find("d:Initialization", NS).get("range") == "0-741"


def test_audio_representation():
    root = ET.fromstring(build())
    aset = adaptation(root, "audio")
    assert aset.get("mimeType") == "audio/webm"
    reps = aset.findall("d:Representation", NS)
    assert len(reps) == 1
    rep = reps[0]
    assert rep.get("id") == "251"
    assert rep.get("codecs") == "opus"
    assert rep.get("audioSamplingRate") == "48000"
    assert rep.get("width") is None
    assert rep.find("d:BaseURL", NS).text == "f/a"
    sb = rep.find("d:SegmentBase", NS)
    assert sb.get("indexRange") == "259-1300"
    assert sb.find("d:Initialization", NS).get("range") == "0-258"


def test_defaults_for_missing_fields():
    video = {"format_id": "x", "ext": "mp4", "vcodec": "avc1.4d401f"}
    audio = {"format_id": "y", "ext": "m4a", "acodec": "mp4a.40.2"}
    root = ET.fromstring(build(video, audio, duration=None))
    assert root.get("mediaPresentationDuration") == "PT0.000S"
    v = adaptation(root, "video").find("d:Representation", NS)
    a = adaptation(root, "audio").find("d:Representation", NS)
    assert v.get("bandwidth") == "8000000"
    assert v.get("frameRate") == "30"
    assert v.get("width") == "0"
    assert a.get("bandwidth") == "128000"
    assert a.get("audioSamplingRate") == "48000"


def test_attributes_escaped():
    nasty = 'a"b&c<d>\'e'
    video = dict(VIDEO, format_id=nasty, vcodec='avc1"&<>')
    audio = dict(AUDIO, format_id="<&>", acodec='mp4a"40')
    text = build(video, audio)
    root = ET.fromstring(text)
    v = adaptation(root, "video").find("d:Representation", NS)
    a = adaptation(root, "audio").find("d:Representation", NS)
    assert v.get("id") == nasty
    assert v.get("codecs") == 'avc1"&<>'
    assert a.get("id") == "<&>"
    assert a.get("codecs") == 'mp4a"40'
