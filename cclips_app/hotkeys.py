"""Global hotkeys. One listener, a tiny state machine: plain keys fire on press; in 'one key' mode the replay key
fires on release when tapped and starts/stops a recording when held.

On Windows the chosen keys are looked at 100 times a second. There is no keyboard hook: a hook puts a program in the path of every key
press on the PC, so a busy moment in cclips could delay or lose keys meant for others (Stream Deck, media keys, games)."""
from __future__ import annotations

import threading
import time

from .core import IS_WIN

_ALIASES = {"control": "ctrl", "win": "cmd", "meta": "cmd", "super": "cmd", "windows": "cmd", "return": "enter",
            "escape": "esc", "del": "delete", "option": "alt"}


def parse_combo(text: str) -> frozenset:
    return frozenset(_ALIASES.get(p.strip().lower(), p.strip().lower()) for p in text.split("+") if p.strip())


def norm_key(key) -> str:
    """pynput key -> the lowercase name used in settings ('ctrl', 'f9', 'a', ...)."""
    name = getattr(key, "name", None)
    if name:                                        # special keys
        for suf in ("_l", "_r", "_gr"):
            if name.endswith(suf):
                name = name[: -len(suf)]
        return _ALIASES.get(name, name)
    vk = getattr(key, "vk", None)
    if vk is not None and (0x41 <= vk <= 0x5A):
        return chr(vk).lower()
    if vk is not None and (0x30 <= vk <= 0x39):
        return chr(vk)
    ch = getattr(key, "char", None)
    return ch.lower() if ch else str(vk)


# key name -> Windows key code
VKS = {**{f"f{i}": 0x6F + i for i in range(1, 25)}, **{chr(c).lower(): c for c in range(0x41, 0x5B)}, **{chr(c): c for c in range(0x30, 0x3A)},
       "ctrl": 0x11, "shift": 0x10, "alt": 0x12, "cmd": 0x5B, "space": 0x20, "enter": 0x0D, "tab": 0x09, "esc": 0x1B, "backspace": 0x08,
       "delete": 0x2E, "ins": 0x2D, "insert": 0x2D, "home": 0x24, "end": 0x23, "pgup": 0x21, "page_up": 0x21, "pgdown": 0x22, "page_down": 0x22,
       "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27, "pause": 0x13, "print": 0x2C, "print_screen": 0x2C, "scrolllock": 0x91, "scroll_lock": 0x91,
       "capslock": 0x14, "caps_lock": 0x14, "numlock": 0x90, "num_lock": 0x90, "menu": 0x5D}
MODS = ("ctrl", "shift", "alt", "cmd")


def vk_of(name: str) -> int:
    """Windows key code of a key name, 0 when unknown."""
    if name in VKS:
        return VKS[name]
    if len(name) == 1 and IS_WIN:                      # punctuation sits on different keys on different keyboards
        import ctypes
        r = ctypes.WinDLL("user32").VkKeyScanW(ctypes.c_wchar(name)) & 0xFFFF
        return 0 if r == 0xFFFF else r & 0xFF
    return 0


class KeyPoller(threading.Thread):
    """Looks at the chosen keys only, and reports presses and releases to the tracker."""

    def __init__(self, tracker, keys: dict, state=None, pause: float = 0.01):
        super().__init__(daemon=True)
        self.tr, self.pause, self.quit = tracker, pause, threading.Event()
        self.keys = sorted(keys.items(), key=lambda kv: kv[0] not in MODS)          # Ctrl, Shift and friends first, so combinations work
        self.down: set = set()
        if state is None:
            import ctypes
            state = ctypes.WinDLL("user32").GetAsyncKeyState
            state.restype, state.argtypes = ctypes.c_short, [ctypes.c_int]
        self.state = state

    def look(self):
        for name, vk in self.keys:
            s = self.state(vk)
            held = bool(s & 0x8000)
            if held and name not in self.down:
                self.down.add(name)
                self.tr.press(name)
            elif not held and name in self.down:
                self.down.discard(name)
                self.tr.release(name)
            elif not held and s & 1 and name not in MODS:       # pressed and let go between two looks (macro keys are that fast)
                self.tr.press(name)
                self.tr.release(name)

    def run(self):
        for _, vk in self.keys:
            self.state(vk)                             # forget what was pressed before
        while not self.quit.is_set():
            self.look()
            time.sleep(self.pause)

    def stop(self):
        self.quit.set()


class Binding:
    def __init__(self, combo: frozenset, on_press=None, on_tap=None, on_hold=None, on_down=None):
        self.combo, self.on_press, self.on_tap, self.on_hold = combo, on_press, on_tap, on_hold
        self.on_down = on_down             # right away, before it is known whether this is a tap or a hold
        self.active = False
        self.timer: threading.Timer | None = None
        self.held_fired = False


class KeyTracker:
    """Feed it press/release events (normalised key names). Independent of pynput so it can be tested."""

    def __init__(self, hold_s: float = 0.7, timer=threading.Timer):
        self.down: set = set()
        self.bindings: list[Binding] = []
        self.hold_s, self._timer = hold_s, timer

    def add(self, b: Binding):
        if b.combo:
            self.bindings.append(b)

    def press(self, name: str):
        self.down.add(name)
        for b in self.bindings:
            if not b.active and b.combo <= self.down:
                b.active, b.held_fired = True, False
                if b.on_hold:
                    b.timer = self._timer(self.hold_s, self._fire_hold, (b,))
                    b.timer.daemon = True
                    b.timer.start()
                    b.on_down and b.on_down()
                elif b.on_press:
                    b.on_press()

    def _fire_hold(self, b: Binding):
        if b.active and not b.held_fired:
            b.held_fired = True
            b.on_hold()

    def release(self, name: str):
        self.down.discard(name)
        for b in self.bindings:
            if b.active and not b.combo <= self.down:
                b.active = False
                if b.timer:
                    b.timer.cancel()
                    b.timer = None
                if b.on_hold and not b.held_fired and b.on_tap:
                    b.on_tap()

    def clear(self):
        self.down.clear()
        for b in self.bindings:
            b.active = False
            if b.timer:
                b.timer.cancel()


class HotkeyManager:
    def __init__(self, bridge):
        self.bridge, self.listener, self.tracker = bridge, None, None

    def set(self, clip: str, rec: str, shot: str = "", hold: bool = False, hold_ms: int = 700) -> str | None:
        self.stop()
        try:
            tr = KeyTracker(hold_ms / 1000.0)
            if hold:       # one key: tap saves a clip, hold starts/stops a recording
                tr.add(Binding(parse_combo(clip), on_tap=self.bridge.clip.emit, on_hold=self.bridge.record.emit, on_down=self.bridge.down.emit))
            else:
                tr.add(Binding(parse_combo(clip), on_press=self.bridge.clip.emit))
                tr.add(Binding(parse_combo(rec), on_press=self.bridge.record.emit))
            if shot:
                tr.add(Binding(parse_combo(shot), on_press=self.bridge.shot.emit))
            self.tracker = tr
            names = {k for b in tr.bindings for k in b.combo}
            codes = {k: vk_of(k) for k in names} if IS_WIN else {}
            if IS_WIN and all(codes.values()):
                self.listener = KeyPoller(tr, codes)
                self.listener.start()
                return None
            from pynput import keyboard               # other systems, and the rare key without a known code
            self.listener = keyboard.Listener(on_press=lambda k: tr.press(norm_key(k)), on_release=lambda k: tr.release(norm_key(k)))
            self.listener.daemon = True
            self.listener.start()
        except Exception as e:  # noqa: BLE001
            return str(e)
        return None

    def stop(self):
        try:
            self.listener and self.listener.stop()
            self.tracker and self.tracker.clear()
        except Exception:
            pass
        self.listener = self.tracker = None
