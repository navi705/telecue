"""System-wide hotkeys (Windows), so the player can be driven from any program.

Chrome lets only the user change an extension's shortcuts, on a page of its own, so the extension
sends the wanted keys with its settings and the host registers them with RegisterHotKey. A hotkey
belongs to the thread that registered it and arrives as WM_HOTKEY in that thread's message queue,
so one thread does all the registering and runs the message loop; other threads only store what
they want and wake it with PostThreadMessageW.
"""
import logging
import sys
import threading

log = logging.getLogger(__name__)

ACTIONS = ("toggle", "next", "prev", "volume_up", "volume_down", "mute")
DEFAULTS = {"toggle": "Alt+Shift+P", "next": "Alt+Shift+N", "prev": "", "volume_up": "",
            "volume_down": "", "mute": ""}

MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN = 1, 2, 4, 8
MOD_NOREPEAT = 0x4000         # one WM_HOTKEY per press, not one per auto-repeat
_MODIFIERS = (("Ctrl", MOD_CONTROL), ("Alt", MOD_ALT), ("Shift", MOD_SHIFT), ("Win", MOD_WIN))
_MODIFIER_NAMES = [name for name, _ in _MODIFIERS]

KEYS = {
    **{c: ord(c) for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"},
    **{f"F{n}": 0x6F + n for n in range(1, 25)},
    "Space": 0x20, "PageUp": 0x21, "PageDown": 0x22, "End": 0x23, "Home": 0x24,
    "Left": 0x25, "Up": 0x26, "Right": 0x27, "Down": 0x28, "Insert": 0x2D, "Delete": 0x2E,
    "Equal": 0xBB, "Comma": 0xBC, "Minus": 0xBD, "Period": 0xBE,
}
VK_F13, VK_F24 = 0x7C, 0x87
MEDIA_KEYS = {"toggle": 0xB3, "next": 0xB0, "prev": 0xB1}   # registered with no modifiers

WM_QUIT = 0x0012
WM_HOTKEY = 0x0312
WM_APP = 0x8000
WM_APPLY = WM_APP + 1         # the wanted hotkeys changed
PM_NOREMOVE = 0


def parse(accel):
    """(modifiers, virtual key) for an accelerator such as "Ctrl+Alt+Right", or None if invalid.

    Modifiers come first, in the order Ctrl, Alt, Shift, Win, each at most once, then one key.
    Ctrl, Alt or Win is required (Shift alone would take a key from typing), except for F13..F24,
    which no one types with.
    """
    if not isinstance(accel, str) or len(accel) > 40:
        return None
    *mods, key = accel.split("+")
    bits, last = 0, -1
    for name in mods:
        i = _MODIFIER_NAMES.index(name) if name in _MODIFIER_NAMES else -1
        if i <= last:  # unknown, repeated or out of order
            return None
        last = i
        bits |= _MODIFIERS[i][1]
    vk = KEYS.get(key)
    if vk is None:
        return None
    if not bits & (MOD_CONTROL | MOD_ALT | MOD_WIN) and not VK_F13 <= vk <= VK_F24:
        return None
    return bits, vk


MEDIA_LABEL = "media key"


def bindings(hotkeys, media_keys):
    """What to register: [(action, label, modifiers, vk)] for the valid accelerators, then the media
    keys if wanted. A key combo is registered once, for the first action that has it."""
    hotkeys = hotkeys if isinstance(hotkeys, dict) else {}
    out, seen = [], set()

    def add(action, label, combo):
        if combo not in seen:
            seen.add(combo)
            out.append((action, label, *combo))

    for action in ACTIONS:
        combo = parse(hotkeys.get(action))
        if combo:
            add(action, hotkeys[action], combo)
    if media_keys:
        for action, vk in MEDIA_KEYS.items():
            add(action, MEDIA_LABEL, (0, vk))
    return out


class Hotkeys:
    """Keeps the wanted hotkeys registered in its own thread and reports presses.

    on_press(action) runs for each press, on_status({"supported", "taken"}) after each change of the
    registration ("taken": actions whose keys another program holds, and "media_keys" when a media
    key is held). Both run in the hotkey thread.
    Without a backend (not Windows) this does nothing and reports supported=False.
    """

    def __init__(self, on_press, on_status=None, backend=None):
        self.on_press = on_press
        self.on_status = on_status
        self._backend = backend if backend is not None else _default_backend()
        self.supported = self._backend is not None
        self._lock = threading.Lock()
        self._wanted = None        # (hotkeys, media_keys) last asked for
        self._thread_id = None     # native id of the hotkey thread while it runs
        self._thread = None
        self._ready = threading.Event()
        # owned by the hotkey thread
        self._bound = []           # bindings() registered now
        self._ids = {}             # hotkey id -> action
        self._taken = []

    def start(self):
        """Start the thread and wait until it has registered what was asked for so far."""
        if not self.supported or self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="hotkeys", daemon=True)
        self._thread.start()
        self._ready.wait(5)

    def apply(self, hotkeys, media_keys=False):
        """Ask for these hotkeys (action -> accelerator, "" = none), plus the media keys if wanted."""
        with self._lock:
            self._wanted = (dict(hotkeys) if isinstance(hotkeys, dict) else {}, bool(media_keys))
            tid = self._thread_id
        if tid is not None:
            self._backend.post(tid, WM_APPLY)

    def stop(self, timeout=2.0):
        """Unregister everything and end the thread."""
        with self._lock:
            tid = self._thread_id
        if tid is not None:
            self._backend.post(tid, WM_QUIT)
        if self._thread is not None:
            self._thread.join(timeout)

    def status(self):
        return {"supported": self.supported, "taken": list(self._taken)}

    # ---- the hotkey thread ----------------------------------------------------------------------

    def _run(self):
        try:
            self._backend.start()
            with self._lock:
                self._thread_id = threading.get_native_id()
            self._sync()
            self._ready.set()
            while True:
                msg = self._backend.get_message()
                if msg is None:  # WM_QUIT, or the message loop broke
                    break
                message, wparam = msg
                if message == WM_HOTKEY:
                    self._pressed(wparam)
                elif message == WM_APPLY:
                    self._sync()
        except Exception:  # noqa: BLE001 - hotkeys must never take the host down
            log.exception("the hotkey thread failed")
        finally:
            with self._lock:
                self._thread_id = None
            self._unregister_all()
            self._ready.set()

    def _sync(self):
        with self._lock:
            wanted = self._wanted
        if wanted is None:
            return
        try:
            want = bindings(*wanted)
            if want == self._bound and not self._taken:
                return
            self._unregister_all()
            taken = []
            for hotkey_id, (action, label, mods, vk) in enumerate(want, 1):
                err = self._backend.register(hotkey_id, mods | MOD_NOREPEAT, vk)
                if err:
                    log.warning("hotkey %s (%s) is not available: error %s", label, action, err)
                    # A media key another program holds is reported as "media_keys", so the
                    # action's own shortcut is not shown as taken too.
                    slot = "media_keys" if label == MEDIA_LABEL else action
                    if slot not in taken:
                        taken.append(slot)
                else:
                    self._ids[hotkey_id] = action
            self._bound = want
            self._taken = taken
            log.info("hotkeys: %d registered, %d taken", len(self._ids), len(want) - len(self._ids))
        except Exception:  # noqa: BLE001
            log.exception("could not register the hotkeys")
        if self.on_status:
            try:
                self.on_status(self.status())
            except Exception:  # noqa: BLE001
                log.exception("hotkey status callback failed")

    def _unregister_all(self):
        for hotkey_id in list(self._ids):
            try:
                self._backend.unregister(hotkey_id)
            except Exception:  # noqa: BLE001
                log.exception("could not unregister hotkey %s", hotkey_id)
        self._ids.clear()
        self._bound = []

    def _pressed(self, hotkey_id):
        action = self._ids.get(hotkey_id)
        if action is None:
            return
        try:
            self.on_press(action)
        except Exception:  # noqa: BLE001
            log.exception("hotkey %s failed", action)


def _default_backend():
    if sys.platform != "win32":
        return None
    try:
        return Win32()
    except Exception:  # noqa: BLE001
        log.exception("hotkeys are not available")
        return None


class Win32:
    """The user32 calls the hotkey thread makes. Everything but post() runs in that thread."""

    def __init__(self):
        import ctypes
        from ctypes import wintypes

        self._ctypes = ctypes
        self._msg_type = wintypes.MSG
        user32 = ctypes.WinDLL("user32", use_last_error=True)  # our own copy: argtypes stay ours
        user32.RegisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT)
        user32.RegisterHotKey.restype = wintypes.BOOL
        user32.UnregisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int)
        user32.UnregisterHotKey.restype = wintypes.BOOL
        user32.GetMessageW.argtypes = (ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT,
                                       wintypes.UINT)
        user32.GetMessageW.restype = wintypes.BOOL
        user32.PeekMessageW.argtypes = (ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT,
                                        wintypes.UINT, wintypes.UINT)
        user32.PeekMessageW.restype = wintypes.BOOL
        user32.PostThreadMessageW.argtypes = (wintypes.DWORD, wintypes.UINT, wintypes.WPARAM,
                                              wintypes.LPARAM)
        user32.PostThreadMessageW.restype = wintypes.BOOL
        self._user32 = user32

    def start(self):
        """Give the calling thread a message queue, so messages posted to it are not lost."""
        msg = self._msg_type()
        self._user32.PeekMessageW(self._ctypes.byref(msg), None, 0, 0, PM_NOREMOVE)

    def register(self, hotkey_id, mods, vk):
        """0 when done, else the Windows error (1409: another program has this combo)."""
        if self._user32.RegisterHotKey(None, hotkey_id, mods, vk):
            return 0
        return self._ctypes.get_last_error() or -1

    def unregister(self, hotkey_id):
        self._user32.UnregisterHotKey(None, hotkey_id)

    def get_message(self):
        """Wait for the next message: (message, wparam), or None on WM_QUIT or an error."""
        msg = self._msg_type()
        r = self._user32.GetMessageW(self._ctypes.byref(msg), None, 0, 0)
        if r == -1:
            log.error("GetMessageW failed: error %s", self._ctypes.get_last_error())
            return None
        if r == 0:
            return None
        return msg.message, msg.wParam

    def post(self, thread_id, message, wparam=0):
        if not self._user32.PostThreadMessageW(thread_id, message, wparam, 0):
            log.warning("PostThreadMessageW failed: error %s", self._ctypes.get_last_error())
            return False
        return True
