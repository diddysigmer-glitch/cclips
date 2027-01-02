"""Global hotkeys. One listener, a tiny state machine: plain keys fire on press; in 'one key' mode the replay key
fires on release when tapped and starts/stops a recording when held."""
from __future__ import annotations

import threading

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
            from pynput import keyboard
            tr = KeyTracker(hold_ms / 1000.0)
            if hold:       # one key: tap saves a clip, hold starts/stops a recording
                tr.add(Binding(parse_combo(clip), on_tap=self.bridge.clip.emit, on_hold=self.bridge.record.emit, on_down=self.bridge.down.emit))
            else:
                tr.add(Binding(parse_combo(clip), on_press=self.bridge.clip.emit))
                tr.add(Binding(parse_combo(rec), on_press=self.bridge.record.emit))
            if shot:
                tr.add(Binding(parse_combo(shot), on_press=self.bridge.shot.emit))
            self.tracker = tr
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
