import hashlib
import io
import json
import urllib.error
import urllib.parse

import pytest

from telecue_host import sponsorblock

VID = "aqz-KE-bpKQ"
PREFIX = hashlib.sha256(VID.encode()).hexdigest()[:4]


@pytest.fixture
def api(monkeypatch):
    """Replace urlopen; set api.reply to bytes, a JSON-able value, or an exception to raise."""
    class Api:
        reply = []
        requests = []

    def fake_urlopen(req, timeout=None):
        Api.requests.append((req, timeout))
        if isinstance(Api.reply, BaseException):
            raise Api.reply
        body = Api.reply if isinstance(Api.reply, bytes) else json.dumps(Api.reply).encode()
        return io.BytesIO(body)

    Api.requests = []
    monkeypatch.setattr(sponsorblock.urllib.request, "urlopen", fake_urlopen)
    return Api


def seg(start, end, category="sponsor", action="skip"):
    return {"segment": [start, end], "category": category, "actionType": action, "UUID": "u"}


def test_url_sends_only_hash_prefix(api):
    api.reply = []
    sponsorblock.segments(VID, ["sponsor", "intro"], timeout=3)
    (req, timeout), = api.requests
    assert timeout == 3
    url = urllib.parse.urlsplit(req.full_url)
    assert url.netloc == "sponsor.ajay.app"
    assert url.path == f"/api/skipSegments/{PREFIX}"
    assert VID not in req.full_url
    q = urllib.parse.parse_qs(url.query)
    assert json.loads(q["categories"][0]) == ["sponsor", "intro"]
    assert json.loads(q["actionTypes"][0]) == ["skip"]


def test_filters_by_video_and_sorts(api):
    api.reply = [
        {"videoID": "other-video", "segments": [seg(1, 50)]},
        {"videoID": VID, "segments": [
            seg(300, 320.5, "outro"),
            seg(10, 40),
            seg(100, 100.5),                  # shorter than a second
            seg(200, 230, "poi", "poi"),      # not a skip
            {"segment": ["x", 5]},            # malformed
            {"segment": [1]},                 # malformed
            {"category": "sponsor"},          # no segment at all
            {"segment": [60, 70]},            # no category / actionType: defaults
        ]},
    ]
    assert sponsorblock.segments(VID, ["sponsor", "outro"]) == [
        (10.0, 40.0, "sponsor"), (60.0, 70.0, "sponsor"), (300.0, 320.5, "outro")]


def test_no_matching_video(api):
    api.reply = [{"videoID": "zzzzzzzzzzz", "segments": [seg(1, 50)]}]
    assert sponsorblock.segments(VID, ["sponsor"]) == []


def test_junk_entries_and_bad_numbers(api):
    api.reply = ["x", None, 7, {"videoID": VID, "segments": "nope"},
                 {"videoID": VID, "segments": [seg(float("nan"), 50), seg(-5, 10), seg(10, float("inf")),
                                                 seg(20, 30)]}]
    assert sponsorblock.segments(VID, ["sponsor"]) == [(20.0, 30.0, "sponsor")]


def test_unexpected_shape(api):
    api.reply = {"message": "hi"}
    assert sponsorblock.segments(VID, ["sponsor"]) == []


@pytest.mark.parametrize("code", [404, 400, 500])
def test_http_errors(api, code):
    api.reply = urllib.error.HTTPError("https://sponsor.ajay.app/", code, "err", {}, None)
    assert sponsorblock.segments(VID, ["sponsor"]) == []


@pytest.mark.parametrize("exc", [urllib.error.URLError("no route"), TimeoutError("slow"), ConnectionResetError()])
def test_network_errors(api, exc):
    api.reply = exc
    assert sponsorblock.segments(VID, ["sponsor"]) == []


def test_bad_json(api):
    api.reply = b"<html>not json</html>"
    assert sponsorblock.segments(VID, ["sponsor"]) == []


@pytest.mark.parametrize("vid, cats", [(None, ["sponsor"]), ("", ["sponsor"]), (VID, []), (VID, None)])
def test_nothing_to_ask(api, vid, cats):
    assert sponsorblock.segments(vid, cats) == []
    assert api.requests == []
