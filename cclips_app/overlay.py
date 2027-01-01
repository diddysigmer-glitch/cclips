"""Input overlays (keyboard, mouse, controller) + configurable combos.

The overlay is a transparent, click-through, always-on-top window. Because it is a normal
window on your desktop, it is recorded together with the screen when you capture a whole
display (ddagrab / gdigrab). It is NOT recorded when you capture a single game window."""
from __future__ import annotations

import ctypes
import os
import threading
import time
from collections import deque

from PySide6.QtCore import QObject, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QGuiApplication, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget

from . import theme
from .core import IS_WIN

ANCHORS = ["Top left", "Top center", "Top right", "Bottom left", "Bottom center", "Bottom right"]

# ------------------------------------------------------------------ XInput (Windows, Xbox-compatible pads)
XBTN = {0x0001: "UP", 0x0002: "DOWN", 0x0004: "LEFT", 0x0008: "RIGHT", 0x0010: "START", 0x0020: "BACK",
        0x0040: "LS", 0x0080: "RS", 0x0100: "LB", 0x0200: "RB", 0x1000: "A", 0x2000: "B", 0x4000: "X", 0x8000: "Y"}


class _Gamepad(ctypes.Structure):
    _fields_ = [("wButtons", ctypes.c_ushort), ("bLeftTrigger", ctypes.c_ubyte), ("bRightTrigger", ctypes.c_ubyte),
                ("sThumbLX", ctypes.c_short), ("sThumbLY", ctypes.c_short),
                ("sThumbRX", ctypes.c_short), ("sThumbRY", ctypes.c_short)]


class _State(ctypes.Structure):
    _fields_ = [("dwPacketNumber", ctypes.c_ulong), ("Gamepad", _Gamepad)]


_xinput = None


def _load_xinput():
    global _xinput
    if _xinput is None and IS_WIN:
        for dll in ("xinput1_4", "xinput1_3", "xinput9_1_0"):
            try:
                _xinput = getattr(ctypes.windll, dll)
                break
            except (OSError, AttributeError):
                continue
    return _xinput


def poll_pad():
    """First connected XInput pad -> dict, or None."""
    x = _load_xinput()
    if not x:
        return None
    st = _State()
    for i in range(4):
        if x.XInputGetState(i, ctypes.byref(st)) == 0:
            g = st.Gamepad
            btn = {name for mask, name in XBTN.items() if g.wButtons & mask}
            if g.bLeftTrigger > 120:
                btn.add("LT")
            if g.bRightTrigger > 120:
                btn.add("RT")
            return dict(connected=True, buttons=btn, lt=g.bLeftTrigger, rt=g.bRightTrigger,
                        lx=g.sThumbLX, ly=g.sThumbLY, rx=g.sThumbRX, ry=g.sThumbRY)
    return None


# ------------------------------------------------------------------ key naming
ALIAS = {"ctrl_l": "CTRL", "ctrl_r": "CTRL", "ctrl": "CTRL", "shift_l": "SHIFT", "shift_r": "SHIFT", "shift": "SHIFT",
         "alt_l": "ALT", "alt_r": "ALT", "alt_gr": "ALT", "alt": "ALT", "cmd": "WIN", "cmd_l": "WIN", "cmd_r": "WIN",
         "space": "SPACE", "enter": "ENTER", "tab": "TAB", "esc": "ESC", "backspace": "BKSP", "caps_lock": "CAPS",
         "up": "UP", "down": "DOWN", "left": "LEFT", "right": "RIGHT", "delete": "DEL", "page_up": "PGUP",
         "page_down": "PGDN"}
GLYPH = {"UP": "\u2191", "DOWN": "\u2193", "LEFT": "\u2190", "RIGHT": "\u2192", "LMB": "LMB", "RMB": "RMB",
         "WHEELUP": "Wheel\u2191", "WHEELDOWN": "Wheel\u2193"}


def norm_key(k) -> str:
    name = getattr(k, "name", None)
    if name:
        return ALIAS.get(name, name.upper())
    vk = getattr(k, "vk", None)
    if vk and (48 <= vk <= 57 or 65 <= vk <= 90):
        return chr(vk)
    ch = getattr(k, "char", None)
    return ch.upper() if ch and ch.isprintable() else (f"VK{vk}" if vk else "?")


# ------------------------------------------------------------------ input hub
class InputHub(QObject):
    changed = Signal()

    def __init__(self):
        super().__init__()
        self.down: set[str] = set()          # every token currently held (keys, mouse, pad)
        self.keys: set[str] = set()
        self.mouse: set[str] = set()
        self.scroll = (0, 0.0)               # (direction, time)
        self.pad = dict(connected=False, buttons=set(), lt=0, rt=0, lx=0, ly=0, rx=0, ry=0)
        self.history: deque = deque(maxlen=16)
        self.combos: list = []
        self.flash = None                    # (name, count, time)
        self._kl = self._ml = None
        self._pad_timer: QTimer | None = None
        self._lock = threading.Lock()
        self.available = True

    # --- listeners
    def start(self, kb: bool, mouse: bool, pad: bool):
        self.stop()
        if os.environ.get("CCLIPS_NO_INPUT"):
            return
        try:
            from pynput import keyboard, mouse as pm
            if kb:
                self._kl = keyboard.Listener(on_press=self._kp, on_release=self._kr)
                self._kl.daemon = True
                self._kl.start()
            if mouse:
                self._ml = pm.Listener(on_click=self._mc, on_scroll=self._ms)
                self._ml.daemon = True
                self._ml.start()
        except Exception:
            self.available = False
        if pad and IS_WIN:
            self._pad_timer = QTimer(self)
            self._pad_timer.setInterval(16)
            self._pad_timer.timeout.connect(self._poll)
            self._pad_timer.start()

    def stop(self):
        for l in (self._kl, self._ml):
            try:
                l and l.stop()
            except Exception:
                pass
        self._kl = self._ml = None
        if self._pad_timer:
            self._pad_timer.stop()
            self._pad_timer = None
        with self._lock:
            self.down.clear(); self.keys.clear(); self.mouse.clear()
            self.pad = dict(connected=False, buttons=set(), lt=0, rt=0, lx=0, ly=0, rx=0, ry=0)
        self.changed.emit()

    # --- events
    def _kp(self, k):
        self._press(norm_key(k), self.keys)

    def _kr(self, k):
        self._release(norm_key(k), self.keys)

    def _mc(self, x, y, button, pressed):
        tok = {"left": "LMB", "right": "RMB", "middle": "MMB", "x1": "M4", "x2": "M5"}.get(getattr(button, "name", ""), "M?")
        (self._press if pressed else self._release)(tok, self.mouse)

    def _ms(self, x, y, dx, dy):
        if dy:
            self.scroll = (1 if dy > 0 else -1, time.time())
            self._event("WHEELUP" if dy > 0 else "WHEELDOWN")
            self.changed.emit()

    def _poll(self):
        p = poll_pad()
        if p is None:
            if self.pad["connected"]:
                self.pad = dict(connected=False, buttons=set(), lt=0, rt=0, lx=0, ly=0, rx=0, ry=0)
                self.changed.emit()
            return
        new = p["buttons"] - self.pad["buttons"]
        gone = self.pad["buttons"] - p["buttons"]
        self.pad = p
        for t in new:
            self.down.add(t)
            self._event(t)
        for t in gone:
            self.down.discard(t)
        self.changed.emit()

    def _press(self, tok, bucket):
        with self._lock:
            if tok in bucket:
                return        # auto-repeat
            bucket.add(tok)
            self.down.add(tok)
        self._event(tok)
        self.changed.emit()

    def _release(self, tok, bucket):
        with self._lock:
            bucket.discard(tok)
            self.down.discard(tok)
        self.changed.emit()

    def _event(self, tok):
        now = time.time()
        self.history.append((now, tok))
        for c in self.combos:
            steps, win = c["steps"], c["window"]
            n = len(steps)
            if len(self.history) < n:
                continue
            last = list(self.history)[-n:]
            if now - last[0][0] > win:
                continue
            if all(last[i][1] == steps[i][-1] for i in range(n)) and all(t in self.down or t == tok for t in steps[-1]):
                cnt = self.flash[1] + 1 if self.flash and self.flash[0] == c["name"] and now - self.flash[2] < 2.5 else 1
                self.flash = (c["name"], cnt, now)
                break

    def set_combos(self, combos: list):
        out = []
        for c in combos:
            seq = [s.strip().upper() for s in str(c.get("seq", "")).split(",") if s.strip()]
            steps = [[p.strip() for p in s.split("+") if p.strip()] for s in seq]
            steps = [s for s in steps if s]
            if steps and c.get("name"):
                out.append(dict(name=c["name"], steps=steps, window=max(int(c.get("window", 800)), 100) / 1000.0))
        self.combos = out

    def snapshot(self) -> dict:
        with self._lock:
            return dict(keys=set(self.keys), mouse=set(self.mouse), scroll=self.scroll, pad=dict(self.pad),
                        history=list(self.history)[-8:], flash=self.flash)


PREVIEW = dict(keys={"W", "SPACE"}, mouse={"LMB"}, scroll=(1, 0.0),
               pad=dict(connected=True, buttons={"A", "RB"}, lt=0, rt=200, lx=18000, ly=12000, rx=-9000, ry=-15000),
               history=[], flash=None)


# ------------------------------------------------------------------ overlay window
class OverlayWindow(QWidget):
    def __init__(self, hub: InputHub):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint |
                         Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus | Qt.NoDropShadowWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.hub = hub
        self.cfg: dict = {}
        self.preview = False
        self._rects: list = []
        self.u = 44.0
        hub.changed.connect(self.update)
        self.tick = QTimer(self)
        self.tick.setInterval(90)
        self.tick.timeout.connect(self.update)

    # --- configuration
    def apply(self, cfg: dict, preview: bool = False):
        self.cfg, self.preview = cfg, preview
        self.hub.set_combos(cfg.get("combos", []))
        active = bool(cfg.get("enabled")) or preview
        if bool(cfg.get("enabled")):
            self.hub.start(cfg.get("keyboard", True), cfg.get("mouse", True), cfg.get("controller", True))
        else:
            self.hub.stop()
        if not active:
            self.tick.stop()
            self.hide()
            return
        self.setWindowOpacity(max(0.2, cfg.get("opacity", 90) / 100))
        self.relayout()
        self.show()
        self.tick.start()

    def _keys(self) -> list:
        return [k.strip().upper() for k in str(self.cfg.get("keys", "")).split(",") if k.strip()]

    def relayout(self):
        c = self.cfg
        u = 44.0 * c.get("scale", 100) / 100.0
        self.u, gap = u, 6 * c.get("scale", 100) / 100.0
        fm = QFontMetricsF(self._font(u * 0.3))
        rects, x_cursor, height = [], 0.0, 0.0
        if c.get("keyboard", True) and self._keys():
            x, y, row_h, widths = 0.0, 0.0, u, []
            keyrects, max_w = [], u * 7
            for k in self._keys():
                w = max(u, fm.horizontalAdvance(k) + u * 0.4)
                if x + w > max_w and x > 0:
                    widths.append(x - gap)
                    x, y = 0.0, y + u + gap
                keyrects.append((k, QRectF(x, y, w, u)))
                x += w + gap
            widths.append(x - gap)
            kw, kh = max(widths), y + u
            rects.append(("keys", QRectF(x_cursor, 0, kw, kh), keyrects))
            x_cursor += kw + u * 0.4
            height = max(height, kh)
        if c.get("mouse", True):
            rects.append(("mouse", QRectF(x_cursor, 0, u * 1.35, u * 2.25), None))
            x_cursor += u * 1.35 + u * 0.4
            height = max(height, u * 2.25)
        if c.get("controller", True):
            rects.append(("pad", QRectF(x_cursor, 0, u * 4.6, u * 2.9), None))
            x_cursor += u * 4.6
            height = max(height, u * 2.9)
        top = u * 0.95 if c.get("show_combos", True) else 0.0
        bot = u * 0.85 if c.get("show_history", True) else 0.0
        pad = 6.0
        total_w = max(x_cursor, u * 3) + pad * 2
        self._rects = [(k, r.translated(pad, top + pad), extra) for k, r, extra in rects]
        self._top, self._bot, self._tw = top, bot, total_w
        self.resize(int(total_w), int(top + height + bot + pad * 2 + (u * 0.15 if bot else 0)))
        self._place()

    def _place(self):
        screens = QGuiApplication.screens()
        if not screens:
            return
        sc = screens[min(int(self.cfg.get("screen", 0)), len(screens) - 1)]
        g, m = sc.geometry(), int(self.cfg.get("margin", 28))
        pos = self.cfg.get("position", "Bottom left")
        x = g.x() + m if "left" in pos else g.x() + g.width() - self.width() - m if "right" in pos else g.x() + (g.width() - self.width()) // 2
        y = g.y() + m if pos.startswith("Top") else g.y() + g.height() - self.height() - m
        self.move(x, y)

    # --- painting
    @staticmethod
    def _font(px, bold=True):
        f = QFont("Segoe UI")
        f.setPixelSize(max(int(px), 8))
        f.setBold(bold)
        return f

    def _colors(self):
        t = theme.current or theme.resolve("Midnight")
        acc = QColor(self.cfg.get("accent") or t["accent"])
        return acc, QColor(t["on_accent"]), QColor(16, 18, 26, 215), QColor(255, 255, 255, 235)

    def paintEvent(self, _):
        if not self._rects:
            return
        st = PREVIEW if self.preview else self.hub.snapshot()
        acc, on_acc, base, txt = self._colors()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        now, u = time.time(), self.u
        # combo banner
        if self.cfg.get("show_combos", True):
            fl = PREVIEW_FLASH if self.preview else st["flash"]
            if fl and (self.preview or now - fl[2] < 1.6):
                age = 0 if self.preview else now - fl[2]
                a = 255 if age < 1.0 else int(255 * (1.6 - age) / 0.6)
                name = f"{fl[0]}  x{fl[1]}" if fl[1] > 1 else fl[0]
                p.setFont(self._font(u * 0.5))
                r = QRectF(6, 4, self._tw - 12, self._top - 6)
                c = QColor(acc); c.setAlpha(a)
                p.setPen(Qt.NoPen); p.setBrush(c)
                p.drawRoundedRect(QRectF(6, 4, min(r.width(), QFontMetricsF(p.font()).horizontalAdvance(name) + u), r.height()), 10, 10)
                tc = QColor(on_acc); tc.setAlpha(a); p.setPen(tc)
                p.drawText(QRectF(6, 4, min(r.width(), QFontMetricsF(p.font()).horizontalAdvance(name) + u), r.height()), Qt.AlignCenter, name)
        for kind, r, extra in self._rects:
            p.save()
            p.translate(r.topLeft())
            size = r.size()
            if kind == "keys":
                p.setFont(self._font(u * 0.3))
                for label, kr in extra:
                    self._key(p, kr, label, label in st["keys"] or label in st["mouse"], acc, on_acc, base, txt)
            elif kind == "mouse":
                self._mouse(p, size, st, acc, base, txt, now)
            else:
                self._pad(p, size, st["pad"], acc, on_acc, base, txt)
            p.restore()
        # history strip
        if self.cfg.get("show_history", True):
            self._history(p, st, now, acc, on_acc, base)

    def _key(self, p, r, label, down, acc, on_acc, base, txt):
        p.setPen(QPen(QColor(255, 255, 255, 60 if not down else 0), 1))
        p.setBrush(acc if down else base)
        p.drawRoundedRect(r, 8, 8)
        p.setPen(on_acc if down else txt)
        p.drawText(r, Qt.AlignCenter, GLYPH.get(label, label))

    def _mouse(self, p, size, st, acc, base, txt, now):
        w, h = size.width(), size.height()
        body = QRectF(w * 0.08, 0, w * 0.84, h)
        p.setPen(QPen(QColor(255, 255, 255, 70), 1)); p.setBrush(base)
        p.drawRoundedRect(body, w * 0.4, w * 0.4)
        halves = [("LMB", QRectF(body.x(), 0, body.width() / 2, h * 0.42)), ("RMB", QRectF(body.center().x(), 0, body.width() / 2, h * 0.42))]
        for tok, r in halves:
            path = QPainterPath(); path.addRoundedRect(r, w * 0.3, w * 0.3)
            p.setPen(QPen(QColor(255, 255, 255, 70), 1)); p.setBrush(acc if tok in st["mouse"] else QColor(255, 255, 255, 18))
            p.drawPath(path)
        wheel = QRectF(body.center().x() - w * 0.08, h * 0.08, w * 0.16, h * 0.26)
        recent = now - st["scroll"][1] < 0.25 if st["scroll"][1] else st["scroll"][0] != 0 and self.preview
        p.setPen(Qt.NoPen); p.setBrush(acc if ("MMB" in st["mouse"] or recent) else QColor(255, 255, 255, 60))
        p.drawRoundedRect(wheel, 4, 4)
        if recent:
            p.setPen(txt); p.setFont(self._font(h * 0.14))
            p.drawText(QRectF(0, h * 0.5, w, h * 0.2), Qt.AlignCenter, "\u25b2" if st["scroll"][0] > 0 else "\u25bc")
        for i, tok in enumerate(("M4", "M5")):
            if tok in st["mouse"]:
                p.setBrush(acc); p.setPen(Qt.NoPen)
                p.drawRoundedRect(QRectF(0, h * (0.5 + i * 0.17), w * 0.09, h * 0.14), 3, 3)

    def _pad(self, p, size, pad, acc, on_acc, base, txt):
        W, H = size.width(), size.height()
        btn, ok = pad["buttons"], pad["connected"]
        p.setOpacity(1.0 if ok else 0.35)
        u = self.u
        # triggers and bumpers
        for side, x0, val, bump in (("L", 0.08, pad["lt"], "LB"), ("R", 0.62, pad["rt"], "RB")):
            tr = QRectF(W * x0, 0, W * 0.3, H * 0.13)
            p.setPen(QPen(QColor(255, 255, 255, 70), 1)); p.setBrush(base); p.drawRoundedRect(tr, 5, 5)
            p.setPen(Qt.NoPen); p.setBrush(acc)
            p.drawRoundedRect(QRectF(tr.x(), tr.y(), tr.width() * val / 255.0, tr.height()), 5, 5)
            br = QRectF(W * (x0 - 0.02), H * 0.16, W * 0.34, H * 0.1)
            p.setPen(QPen(QColor(255, 255, 255, 70), 1)); p.setBrush(acc if bump in btn else base); p.drawRoundedRect(br, 5, 5)
        body = QRectF(0, H * 0.29, W, H * 0.71)
        p.setPen(QPen(QColor(255, 255, 255, 70), 1)); p.setBrush(base); p.drawRoundedRect(body, H * 0.3, H * 0.3)

        def stick(cx, cy, x, y, down):
            r = H * 0.17
            p.setPen(QPen(QColor(255, 255, 255, 80), 1)); p.setBrush(QColor(255, 255, 255, 18)); p.drawEllipse(QRectF(W * cx - r, H * cy - r, 2 * r, 2 * r))
            k = r * 0.62
            ox, oy = x / 32768.0 * r * 0.55, -y / 32768.0 * r * 0.55
            p.setPen(Qt.NoPen); p.setBrush(acc if down else QColor(255, 255, 255, 120))
            p.drawEllipse(QRectF(W * cx - k + ox, H * cy - k + oy, 2 * k, 2 * k))

        stick(0.23, 0.53, pad["lx"], pad["ly"], "LS" in btn)
        stick(0.64, 0.79, pad["rx"], pad["ry"], "RS" in btn)
        # d-pad
        cx, cy, a = W * 0.40, H * 0.79, H * 0.075
        for tok, dx, dy in (("UP", 0, -1), ("DOWN", 0, 1), ("LEFT", -1, 0), ("RIGHT", 1, 0)):
            p.setPen(Qt.NoPen); p.setBrush(acc if tok in btn else QColor(255, 255, 255, 60))
            p.drawRoundedRect(QRectF(cx + dx * a * 1.5 - a * .75, cy + dy * a * 1.5 - a * .75, a * 1.5, a * 1.5), 3, 3)
        # face buttons
        fx, fy, d = W * 0.79, H * 0.53, H * 0.15
        p.setFont(self._font(H * 0.11))
        for tok, dx, dy in (("Y", 0, -1), ("A", 0, 1), ("X", -1, 0), ("B", 1, 0)):
            r = QRectF(fx + dx * d - H * 0.075, fy + dy * d - H * 0.075, H * 0.15, H * 0.15)
            p.setPen(QPen(QColor(255, 255, 255, 80), 1)); p.setBrush(acc if tok in btn else QColor(255, 255, 255, 18)); p.drawEllipse(r)
            p.setPen(on_acc if tok in btn else txt); p.drawText(r, Qt.AlignCenter, tok)
        for tok, x in (("BACK", 0.42), ("START", 0.53)):
            p.setPen(Qt.NoPen); p.setBrush(acc if tok in btn else QColor(255, 255, 255, 70))
            p.drawEllipse(QRectF(W * x - H * 0.03, H * 0.48 - H * 0.03, H * 0.06, H * 0.06))
        p.setOpacity(1.0)

    def _history(self, p, st, now, acc, on_acc, base):
        u = self.u
        hist = [(t, tok) for t, tok in st["history"] if now - t < 3.0] if not self.preview else PREVIEW_HISTORY
        p.setFont(self._font(u * 0.32))
        x, y, h = 6.0, self.height() - self._bot - 2, u * 0.7
        fm = QFontMetricsF(p.font())
        for t, tok in hist:
            label = GLYPH.get(tok, tok)
            w = max(h, fm.horizontalAdvance(label) + u * 0.4)
            a = 255 if self.preview else int(max(0, min(1, (3.0 - (now - t)) / 1.0)) * 255)
            c = QColor(base); c.setAlpha(min(a, 215))
            p.setPen(Qt.NoPen); p.setBrush(c); p.drawRoundedRect(QRectF(x, y, w, h), 8, 8)
            tc = QColor(255, 255, 255, a); p.setPen(tc); p.drawText(QRectF(x, y, w, h), Qt.AlignCenter, label)
            x += w + 5
            if x > self._tw - 20:
                break


PREVIEW_FLASH = ("Hadouken", 2, 0.0)
PREVIEW_HISTORY = [(0.0, "DOWN"), (0.0, "RIGHT"), (0.0, "A"), (0.0, "LMB")]
