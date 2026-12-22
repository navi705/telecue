from dataclasses import asdict

import pytest

from telecue_host.hotkeys import ACTIONS, DEFAULTS
from telecue_host.settings import CODECS, Settings


def test_defaults():
    s = Settings()
    assert s.device is None
    assert s.codecs == list(CODECS)
    assert s.max_height == 2160 and s.max_fps == 60
    assert s.hdr is False and s.audio == "opus"
    assert s.sponsorblock is True
    assert s.sb_categories == ["sponsor", "selfpromo", "interaction"]
    assert s.idle_minutes == 15 and s.auto_update is True and s.youtube_login is False
    assert s.hotkeys == {"toggle": "Alt+Shift+P", "next": "Alt+Shift+N", "prev": "", "volume_up": "",
                         "volume_down": "", "mute": ""}
    assert s.media_keys is False


def test_defaults_are_not_shared():
    a, b = Settings(), Settings()
    a.codecs.append("x")
    a.hotkeys["prev"] = "Ctrl+Alt+Left"
    assert b.codecs == list(CODECS)
    assert b.hotkeys == DEFAULTS and DEFAULTS["prev"] == ""


KEYS = {"toggle": "Ctrl+Alt+Space", "next": "Ctrl+Alt+Right", "prev": "Ctrl+Alt+Left", "volume_up": "Win+Up",
        "volume_down": "F14", "mute": ""}


def test_update_all_valid():
    s = Settings()
    s.update({"device": "uuid-1", "codecs": ["h264", "vp9"], "max_height": 1080, "max_fps": 30, "hdr": True,
              "audio": "aac", "sponsorblock": False, "sb_categories": ["intro", "outro"], "idle_minutes": 0,
              "youtube_login": True, "auto_update": False, "hotkeys": KEYS, "media_keys": True})
    assert asdict(s) == {"device": "uuid-1", "codecs": ["h264", "vp9"], "max_height": 1080, "max_fps": 30,
                         "hdr": True, "audio": "aac", "sponsorblock": False, "sb_categories": ["intro", "outro"],
                         "idle_minutes": 0, "youtube_login": True, "auto_update": False, "hotkeys": KEYS, "media_keys": True}


def test_unknown_keys_ignored():
    s = Settings()
    s.update({"evil": 1, "__class__": "x", "update": None})
    assert asdict(s) == asdict(Settings())
    assert not hasattr(s, "evil")


@pytest.mark.parametrize("data", [
    {"device": 5}, {"device": ["a"]},
    {"codecs": "av1"}, {"codecs": []}, {"codecs": ["hevc", "mpeg2"]}, {"codecs": None},
    {"max_height": "1080"}, {"max_height": True}, {"max_height": -1}, {"max_height": 720.5},
    {"max_fps": None}, {"idle_minutes": False}, {"idle_minutes": -5},
    {"hdr": 1}, {"hdr": "yes"}, {"sponsorblock": 0}, {"auto_update": None},
    {"audio": "mp3"}, {"audio": None}, {"audio": 1},
    {"sb_categories": "sponsor"}, {"sb_categories": None},
    {"hotkeys": "Alt+Shift+P"}, {"hotkeys": None}, {"hotkeys": ["Ctrl+Alt+A"]}, {"hotkeys": {}},
    {"hotkeys": {"toggle": 5, "next": "Shift+N", "prev": "P", "mute": None, "bogus": "Ctrl+Alt+B"}},
    {"media_keys": 1}, {"media_keys": "yes"}, {"media_keys": None},
])
def test_wrong_types_ignored(data):
    s = Settings()
    s.update(data)
    assert asdict(s) == asdict(Settings())


def test_codecs_filtered_in_order():
    s = Settings()
    s.update({"codecs": ["hevc", "vp9", 3, None, "av1"]})
    assert s.codecs == ["vp9", "av1"]


def test_sb_categories_filtered():
    s = Settings()
    s.update({"sb_categories": ["sponsor", "bogus", 7, "filler"]})
    assert s.sb_categories == ["sponsor", "filler"]
    s.update({"sb_categories": []})  # an empty list is a valid choice: skip nothing
    assert s.sb_categories == []


def test_device_back_to_none():
    s = Settings()
    s.update({"device": "abc"})
    s.update({"device": None})
    assert s.device is None


def test_partial_update_keeps_the_rest():
    s = Settings()
    s.update({"max_height": 720})
    s.update({"hdr": True, "max_height": "junk"})
    assert s.max_height == 720 and s.hdr is True


def test_hotkeys_are_checked():
    s = Settings()
    s.update({"hotkeys": {"mute": "Ctrl+Alt+M"}})
    s.update({"hotkeys": {"toggle": "Ctrl+Alt+Space", "prev": "Ctrl+Alt+Left", "mute": "Shift+M",
                          "evil": "Ctrl+Alt+E"}})
    assert s.hotkeys == {"toggle": "Ctrl+Alt+Space", "next": "Alt+Shift+N", "prev": "Ctrl+Alt+Left",
                         "volume_up": "", "volume_down": "", "mute": "Ctrl+Alt+M"}  # a bad key keeps the old one
    assert list(s.hotkeys) == list(ACTIONS)


def test_hotkey_can_be_cleared():
    s = Settings()
    s.update({"hotkeys": {"next": ""}})
    assert s.hotkeys["next"] == "" and s.hotkeys["toggle"] == "Alt+Shift+P"


def test_a_combo_goes_to_the_first_action_only():
    s = Settings()
    s.update({"hotkeys": {"next": "Ctrl+Alt+P", "toggle": "Ctrl+Alt+P", "mute": "Ctrl+Alt+P"}})
    assert s.hotkeys["toggle"] == "Ctrl+Alt+P"
    assert s.hotkeys["next"] == "" and s.hotkeys["mute"] == ""


def test_a_combo_kept_from_before_counts_too():
    s = Settings()
    s.update({"hotkeys": {"volume_up": "Alt+Shift+P"}})   # toggle still has it
    assert s.hotkeys["volume_up"] == "" and s.hotkeys["toggle"] == "Alt+Shift+P"
    s.update({"hotkeys": {"toggle": "Alt+Shift+N"}})      # taken from next, which comes later
    assert s.hotkeys["toggle"] == "Alt+Shift+N" and s.hotkeys["next"] == ""
