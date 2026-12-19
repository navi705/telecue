"""System-wide hotkeys: the accelerator grammar, and the hotkey thread with a fake user32."""
import queue
import sys

import pytest

from support import within
from telecue_host import hotkeys
from telecue_host.hotkeys import (DEFAULTS, MOD_ALT, MOD_CONTROL, MOD_NOREPEAT, MOD_SHIFT, MOD_WIN, WM_HOTKEY,
                                  WM_QUIT, Hotkeys, parse)

CTRL_ALT = MOD_CONTROL | MOD_ALT


@pytest.mark.parametrize("accel, expected", [
    ("Ctrl+Alt+Right", (CTRL_ALT, 0x27)),
    ("Alt+Shift+P", (MOD_ALT | MOD_SHIFT, ord("P"))),
    ("Ctrl+Alt+Shift+Win+F24", (CTRL_ALT | MOD_SHIFT | MOD_WIN, 0x87)),
    ("Win+Space", (MOD_WIN, 0x20)),
    ("Ctrl+0", (MOD_CONTROL, 0x30)),
    ("Ctrl+F1", (MOD_CONTROL, 0x70)),
    ("Alt+PageDown", (MOD_ALT, 0x22)),
    ("Ctrl+Shift+Comma", (MOD_CONTROL | MOD_SHIFT, 0xBC)),
    ("Ctrl+Equal", (MOD_CONTROL, 0xBB)),
    ("F13", (0, 0x7C)),
    ("F24", (0, 0x87)),
    ("Shift+F20", (MOD_SHIFT, 0x83)),
])
def test_parse_valid(accel, expected):
    assert parse(accel) == expected


@pytest.mark.parametrize("accel", [
    "", "P", "Space", "F5", "F12",             # bare keys (only F13..F24 may be bare)
    "Shift+P", "Shift+Up", "Shift+F5",        # Shift alone is not enough
    "Alt+Ctrl+P", "Shift+Alt+P", "Win+Ctrl+P",  # modifiers out of order
    "Ctrl+Ctrl+P", "Ctrl+Alt+Alt+P",          # a modifier twice
    "Ctrl+Alt", "Ctrl+", "Ctrl++", "+P", "Ctrl+Alt+P+Q",
    "ctrl+p", "Ctrl+p", "Control+P", "Ctrl + P", " Ctrl+P",
    "Ctrl+Alt+Escape", "Ctrl+Alt+Tab", "Ctrl+Alt+F25", "Ctrl+Alt+F0", "Ctrl+Alt+Plus",
    "Ctrl+Alt+" + "P" * 50,
    None, 5, True, ["Ctrl+P"], b"Ctrl+P", {"Ctrl": "P"},
])
def test_parse_invalid(accel):
    assert parse(accel) is None


def test_defaults_are_valid():
    assert set(DEFAULTS) == set(hotkeys.ACTIONS)
    assert all(v == "" or parse(v) for v in DEFAULTS.values())


# ---- the hotkey thread, with a fake user32 ------------------------------------------------------

class FakeBackend:
    """Records registrations; combos in `held` belong to another program."""

    def __init__(self, held=()):
        self.held = set(held)
        self.registered = {}     # hotkey id -> (modifiers, vk)
        self.log = []
        self.messages = queue.Queue()
        self._handling = False

    def start(self):
        pass

    def register(self, hotkey_id, mods, vk):
        self.log.append(("register", hotkey_id, mods, vk))
        if (mods & ~MOD_NOREPEAT, vk) in self.held or hotkey_id in self.registered:
            return 1409
        self.registered[hotkey_id] = (mods, vk)
        return 0

    def unregister(self, hotkey_id):
        self.log.append(("unregister", hotkey_id))
        self.registered.pop(hotkey_id, None)

    def post(self, thread_id, message, wparam=0):
        self.messages.put((message, wparam))
        return True

    def get_message(self):
        if self._handling:
            self.messages.task_done()  # the previous message is fully handled
        msg = self.messages.get()
        self._handling = True
        return None if msg[0] == WM_QUIT else msg

    def settle(self):
        """Wait until the hotkey thread has handled everything posted so far."""
        within(5, self.messages.join)

    def combos(self):
        return {(mods & ~MOD_NOREPEAT, vk) for mods, vk in self.registered.values()}

    def press(self, combo):
        hotkey_id = next(i for i, (mods, vk) in self.registered.items() if (mods & ~MOD_NOREPEAT, vk) == combo)
        self.post(None, WM_HOTKEY, hotkey_id)
        self.settle()


class Rig:
    def __init__(self, held=(), on_press=None):
        self.backend = FakeBackend(held)
        self.presses, self.statuses = [], []
        self.hk = Hotkeys(on_press or self.presses.append, self.statuses.append, backend=self.backend)

    def apply(self, keys, media_keys=False):
        self.hk.apply(keys, media_keys)
        self.backend.settle()


@pytest.fixture
def rig():
    r = Rig()
    r.hk.start()
    yield r
    r.hk.stop()
    assert not r.hk._thread.is_alive()
    assert r.backend.registered == {}


def test_registers_the_wanted_keys(rig):
    rig.apply({"toggle": "Ctrl+Alt+P", "next": "Alt+Shift+N", "prev": ""})
    assert rig.backend.combos() == {(CTRL_ALT, ord("P")), (MOD_ALT | MOD_SHIFT, ord("N"))}
    assert all(mods & MOD_NOREPEAT for mods, _ in rig.backend.registered.values())
    assert rig.statuses[-1] == {"supported": True, "taken": []}
    assert rig.hk.status() == {"supported": True, "taken": []}


def test_new_keys_replace_the_old_ones(rig):
    rig.apply({"toggle": "Ctrl+Alt+P"})
    rig.apply({"toggle": "Ctrl+Alt+O", "mute": "Ctrl+Alt+M"})
    assert rig.backend.combos() == {(CTRL_ALT, ord("O")), (CTRL_ALT, ord("M"))}
    first_new = rig.backend.log.index(("register", 1, CTRL_ALT | MOD_NOREPEAT, ord("O")))
    assert ("unregister", 1) in rig.backend.log[:first_new]


def test_same_settings_are_not_registered_again(rig):
    rig.apply(DEFAULTS)
    calls = len(rig.backend.log)
    rig.apply(dict(DEFAULTS))
    assert len(rig.backend.log) == calls


def test_a_key_held_by_another_program_is_reported():
    r = Rig(held={(CTRL_ALT, ord("P"))})
    r.hk.start()
    try:
        r.apply({"toggle": "Ctrl+Alt+P", "next": "Ctrl+Alt+N"})
        assert r.backend.combos() == {(CTRL_ALT, ord("N"))}
        assert r.statuses[-1] == {"supported": True, "taken": ["toggle"]}
        r.backend.held.clear()  # the other program let it go: the same settings try again
        r.apply({"toggle": "Ctrl+Alt+P", "next": "Ctrl+Alt+N"})
        assert r.backend.combos() == {(CTRL_ALT, ord("P")), (CTRL_ALT, ord("N"))}
        assert r.statuses[-1] == {"supported": True, "taken": []}
    finally:
        r.hk.stop()


def test_media_keys_only_when_enabled(rig):
    media = {(0, 0xB3), (0, 0xB0), (0, 0xB1)}
    rig.apply(DEFAULTS, False)
    assert not rig.backend.combos() & media
    rig.apply(DEFAULTS, True)
    assert rig.backend.combos() >= media
    rig.backend.press((0, 0xB0))
    assert rig.presses == ["next"]
    rig.apply(DEFAULTS, False)
    assert not rig.backend.combos() & media


def test_a_combo_is_registered_once(rig):
    rig.apply({"toggle": "Ctrl+Alt+P", "next": "Ctrl+Alt+P"})
    assert len([c for c in rig.backend.log if c[0] == "register"]) == 1
    rig.backend.press((CTRL_ALT, ord("P")))
    assert rig.presses == ["toggle"]


def test_presses_name_the_action(rig):
    rig.apply({"toggle": "Ctrl+Alt+P", "volume_down": "Ctrl+Alt+Down"})
    rig.backend.press((CTRL_ALT, 0x28))
    rig.backend.press((CTRL_ALT, ord("P")))
    rig.backend.post(None, WM_HOTKEY, 99)  # not ours
    rig.backend.settle()
    assert rig.presses == ["volume_down", "toggle"]


def test_junk_registers_nothing(rig):
    rig.apply(None)
    rig.apply({"toggle": 5, "next": "N", "prev": "Shift+Left", "bogus": "Ctrl+Alt+B"})
    assert rig.backend.registered == {}


def test_a_failing_callback_does_not_stop_the_thread():
    calls = []

    def on_press(action):
        calls.append(action)
        raise RuntimeError("boom")

    r = Rig(on_press=on_press)
    r.hk.start()
    try:
        r.apply({"toggle": "Ctrl+Alt+P"})
        r.backend.press((CTRL_ALT, ord("P")))
        r.backend.press((CTRL_ALT, ord("P")))
        assert calls == ["toggle", "toggle"] and r.hk._thread.is_alive()
    finally:
        r.hk.stop()


def test_keys_asked_for_before_start_are_registered_on_start():
    r = Rig()
    r.hk.apply({"next": "Ctrl+Alt+N"})
    r.hk.start()
    try:
        assert r.backend.combos() == {(CTRL_ALT, ord("N"))}
    finally:
        r.hk.stop()
    assert r.backend.registered == {}


def test_nothing_happens_off_windows(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    hk = Hotkeys(print)
    assert hk.supported is False
    hk.start()
    hk.apply(DEFAULTS, True)
    hk.stop()
    assert hk._thread is None
    assert hk.status() == {"supported": False, "taken": []}


# ---- real Windows -------------------------------------------------------------------------------

@pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")
def test_real_hotkey_is_held_and_then_released():
    combo = "Ctrl+Alt+Shift+F24"
    mods, vk = parse(combo)
    other = hotkeys.Win32()  # stands for another program: registers from this thread

    def other_program_gets_it():
        err = other.register(0xBFFF, mods | MOD_NOREPEAT, vk)
        if not err:
            other.unregister(0xBFFF)
        return err == 0

    presses, statuses = queue.Queue(), queue.Queue()
    hk = Hotkeys(presses.put, statuses.put)
    assert hk.supported
    hk.start()
    try:
        hk.apply({"toggle": combo}, False)
        assert statuses.get(timeout=5) == {"supported": True, "taken": []}
        assert not other_program_gets_it()
        hk._backend.post(hk._thread_id, WM_HOTKEY, 1)  # what Windows posts on a press
        assert presses.get(timeout=5) == "toggle"
    finally:
        hk.stop()
    assert not hk._thread.is_alive()
    assert other_program_gets_it()


def test_a_held_media_key_is_reported_apart_from_the_shortcut():
    r = Rig(held={(0, 0xB3)})
    r.hk.start()
    try:
        r.apply({"toggle": "Ctrl+Alt+P"}, True)
        assert (CTRL_ALT, ord("P")) in r.backend.combos()
        assert r.statuses[-1] == {"supported": True, "taken": ["media_keys"]}
    finally:
        r.hk.stop()
