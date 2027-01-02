"""Draws the input overlay (keyboard, mouse, controller, history, combos). Nothing here is ever shown over the game: the same
drawing goes into finished clips (overlay_burn) and into the live preview on the Overlays page."""
from __future__ import annotations

import math
import re
from collections import deque

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QFontMetricsF, QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen, QPolygonF

from . import theme
from .inputs import EMPTY, NO_PAD, VK

ANCHORS = ["Top left", "Top center", "Top right", "Bottom left", "Bottom center", "Bottom right"]
PADS = [("Automatic", "auto"), ("cclips white", "pro"), ("Xbox 360", "x360"), ("Xbox One", "xone"), ("Xbox Elite", "elite"), ("PS3", "ps3"), ("PS4", "ps4"), ("PS5", "ps5")]
SKIN = {  # shell, bumpers and d-pad, buttons, letters, stick well, grips
    "pro": ("#f1f1f3", "#33363e", "#cfd1d6", "#6d717b", "#d3d5da", "#e2e3e7"),
    "x360": ("#e9eaed", "#a7abb4", "#d2d4d9", "#5f636d", "#c3c6cd", "#dcdee2"),
    "xone": ("#24262c", "#3d4049", "#33363e", "#e8e9ec", "#15161a", "#1c1e23"),
    "elite": ("#2b2d33", "#aeb2bb", "#3b3e46", "#e8e9ec", "#17181c", "#1a1b1f"),
    "ps3": ("#1d1e22", "#3a3c44", "#31333a", "#dcdee3", "#101114", "#17181b"),
    "ps4": ("#2c2e35", "#494c56", "#3a3d45", "#e8e9ec", "#17181c", "#24262c"),
    "ps5": ("#f3f4f6", "#c3c7cf", "#d9dce1", "#6b707b", "#3a3d45", "#1d1e23"),
}
FACE = {"A": "#5fd35f", "B": "#ff5252", "X": "#4aa3ff", "Y": "#ffcf3f"}
PS_COL = {"A": "#7fb2ff", "B": "#ff6b6b", "X": "#f39ad0", "Y": "#4fd6b0"}
PS_NAME = {"A": "\u2715", "B": "\u25cb", "X": "\u25a1", "Y": "\u25b3", "LB": "L1", "RB": "R1", "LT": "L2", "RT": "R2", "LS": "L3", "RS": "R3",
           "BACK": "Share", "START": "Options", "GUIDE": "PS", "TOUCH": "Touch", "MUTE": "Mute"}
GLYPH = {"UP": "\u2191", "DOWN": "\u2193", "LEFT": "\u2190", "RIGHT": "\u2192", "WHEELUP": "Wheel\u2191", "WHEELDOWN": "Wheel\u2193",
         "RSHIFT": "SHIFT", "RCTRL": "CTRL", "RALT": "ALT", "BKSP": "\u232b", "BACK": "View", "START": "Menu", "GUIDE": "Home"}

# keyboard layouts: rows of (key, width in key units); "" is a gap
_R = lambda s: [(k, 1.0) for k in s.split()]  # noqa: E731
LAYOUTS = {
    "WASD": [[("", .5)] + _R("Q W E R"), [("SHIFT", 1.5)] + _R("A S D F"), [("CTRL", 1.5), ("SPACE", 4.0)]],
    "WASD + numbers": [[("TAB", 1.0)] + _R("1 2 3 4 5"), [("CAPS", 1.5)] + _R("Q W E R T"), [("SHIFT", 1.75)] + _R("A S D F G"),
                       [("CTRL", 1.25), ("ALT", 1.25), ("SPACE", 4.0)]],
    "Arrow keys": [[("", 1.0), ("UP", 1.0)], _R("LEFT DOWN RIGHT")],
    "Fighting game": [_R("A S D") + [("", .6)] + _R("U I O P"), [("SPACE", 3.0), ("", .6)] + _R("J K L ;")],
    "Full keyboard": [_R("ESC 1 2 3 4 5 6 7 8 9 0 - =") + [("BKSP", 2.0)], [("TAB", 1.5)] + _R("Q W E R T Y U I O P [ ]") + [("\\", 1.5)],
                      [("CAPS", 1.75)] + _R("A S D F G H J K L ; '") + [("ENTER", 2.25)],
                      [("SHIFT", 2.25)] + _R("Z X C V B N M , . /") + [("RSHIFT", 2.75)],
                      [("CTRL", 1.25), ("WIN", 1.25), ("ALT", 1.25), ("SPACE", 6.25), ("RALT", 1.25), ("RCTRL", 1.25), ("LEFT", .625), ("DOWN", .625), ("UP", .625), ("RIGHT", .625)]],
    "Custom": [],
}


PRESET = "preset:"          # layout names of saved key sets start with this


def split_keys(text: str) -> list:
    """Keys as typed: a space between them is enough, commas work too. "WASD" means W A S D. "|" starts a new row."""
    out = []
    for k in re.split(r"[\s,]+", str(text).replace("|", " | ").strip().upper()):
        if k and k != "|" and k not in VK and len(k) > 1 and all(c in VK for c in k):
            out += list(k)
        elif k:
            out.append(k)
    return out


def layout_rows(cfg: dict) -> list:
    name = cfg.get("key_layout", "WASD")
    if name.startswith(PRESET):
        text = cfg.get("key_presets", {}).get(name[len(PRESET):], "")
    elif name == "Custom":
        text = cfg.get("keys", "")
    else:
        return LAYOUTS.get(name, LAYOUTS["WASD"])
    rows, row, w = [], [], 0.0
    for k in split_keys(text)[:60]:
        if k == "|":                                   # a new row
            row and rows.append(row)
            row, w = [], 0.0
            continue
        kw = 4.0 if k == "SPACE" else 1.0 if len(k) <= 2 else min(1.0 + 0.22 * (len(k) - 2), 2.0)
        if row and w + kw > 7.01:
            rows.append(row)
            row, w = [], 0.0
        row.append((k, kw))
        w += kw
    return rows + ([row] if row else [])


def wanted_keys(cfg: dict) -> list:
    """Only these keys are ever looked at."""
    return list(dict.fromkeys(k for row in layout_rows(cfg) for k, _ in row if k)) if cfg.get("keyboard", True) else []


def parse_combos(combos: list) -> list:
    out = []
    for c in combos:
        seq = re.sub(r"\s*\+\s*", "+", str(c.get("seq", "")).upper())          # steps are separated by spaces or commas
        steps = [[p for p in s.split("+") if p] for s in re.split(r"[\s,]+", seq) if s]
        steps = [s for s in steps if s]
        if steps and c.get("name"):
            out.append((c["name"], steps, max(int(c.get("window", 800)), 100) / 1000.0))
    return out


def _font(px: float, bold=True) -> QFont:
    f = QFont("Segoe UI")
    f.setPixelSize(max(int(px), 7))
    f.setBold(bold)
    return f


class OverlayRenderer:
    """Feed it states in time order with step(), then paint the groups. Sizes are for a 1080p picture times `scale`."""

    def __init__(self, cfg: dict, scale: float = 1.0):
        self.cfg, self.k = cfg, scale
        self.t, self.st = 0.0, EMPTY
        self.heat: dict = {}                 # token -> how lit it is (1 while held, then fades)
        self.clicks = {"LMB": deque(), "RMB": deque()}
        self.hist: deque = deque(maxlen=14)
        self.events: deque = deque(maxlen=24)
        self.flash, self.wheel, self.down = None, (0, -9.0), frozenset()
        self.mx = self.my = 0.0
        self.combos = parse_combos(cfg.get("combos", []))
        self.skin = "pro" if cfg.get("pad_skin", "auto") == "auto" else cfg["pad_skin"]
        t = theme.current or theme.resolve("Six")
        self.acc = QColor(cfg.get("accent") or t["accent"])
        self.on = QColor("#0b0d12" if theme._lum(self.acc.name()) > 0.62 else "#ffffff")
        self._measure()

    # ------------------------------------------------------------------ state
    def step(self, t: float, st: tuple):
        dt = max(min(t - self.t, 0.5), 0.0) if self.t else 0.0
        self.t, self.st = t, st
        held, vx, vy, wheel, pad = st
        now = set(held) | {"p:" + b for b in pad["buttons"]}         # "p:" = on the controller, so pad B is not keyboard B
        for tok, v in (("LT", pad["lt"]), ("RT", pad["rt"])):
            if v > (0.25 if "p:" + tok in self.down else 0.35):
                now.add("p:" + tok)
        for tok in sorted(now - self.down):
            self._pressed(tok, now)
        if wheel:
            self.wheel = (1 if wheel > 0 else -1, t)
            self._pressed("WHEELUP" if wheel > 0 else "WHEELDOWN", now)
        self.down = frozenset(now)
        for tok in list(self.heat):
            if tok not in now:
                self.heat[tok] -= dt / 0.14
                if self.heat[tok] <= 0:
                    del self.heat[tok]
        for tok in now:
            self.heat[tok] = 1.0
        for d in self.clicks.values():
            while d and t - d[0] > 1.0:
                d.popleft()
        a = 1 - math.exp(-dt / 0.045) if dt else 1.0
        self.mx += (vx - self.mx) * a
        self.my += (vy - self.my) * a
        if self.cfg.get("pad_skin", "auto") == "auto" and pad["on"]:
            self.skin = {"ps4": "ps4", "ps5": "ps5"}.get(pad["kind"], "pro")

    def _pressed(self, tok: str, now: set):
        t = self.t
        if tok in self.clicks:
            self.clicks[tok].append(t)
        self.events.append((t, tok))
        self.hist.append((t, tok))
        for name, steps, win in self.combos:
            n = len(steps)
            last = list(self.events)[-n:]
            plain = {x.removeprefix("p:") for x in now | {tok}}      # combos do not care where a button sits
            if len(last) == n and t - last[0][0] <= win and all(last[i][1].removeprefix("p:") == steps[i][-1] for i in range(n)) and plain.issuperset(steps[-1]):
                again = self.flash and self.flash[0] == name and t - self.flash[2] < 2.5
                self.flash = (name, self.flash[1] + 1 if again else 1, t)
                break

    def signature(self) -> tuple:
        """Two equal signatures look the same, so the picture can be reused."""
        held, _vx, _vy, _w, p = self.st
        t = self.t
        return (held, p["on"], p["buttons"], *(round(p[a], 2) for a in ("lt", "rt", "lx", "ly", "rx", "ry")), tuple(sorted((k, round(v, 1)) for k, v in self.heat.items() if v < 1)),
                round(self.mx), round(self.my), t - self.wheel[1] < 0.25, len(self.clicks["LMB"]), len(self.clicks["RMB"]), self.skin,
                int(t * 20) if (self.hist and t - self.hist[-1][0] < 3.1) or (self.flash and t - self.flash[2] < 1.7) else 0)

    # ------------------------------------------------------------------ layout
    def _measure(self):
        c, k = self.cfg, self.k
        self.ku = 46.0 * k * c.get("scale", 100) / 100
        self.pu = 3.5 * k * c.get("pad_scale", 100) / 100          # one controller unit; a controller is 100 units wide
        self.rows = layout_rows(c) if c.get("keyboard", True) else []
        kw = max((sum(w for _, w in r) for r in self.rows), default=0) * self.ku
        kh = len(self.rows) * self.ku
        mw, mh = (self.ku * 2.0, self.ku * 3.0) if c.get("mouse", True) else (0, 0)
        gap = self.ku * 0.45 if kw and mw else 0
        pw, ph = (self.pu * 100, self.pu * 99) if c.get("controller", True) else (0, 0)
        hist, comb = c.get("show_history", True), c.get("show_combos", True)
        hh, ch = (self.ku * 0.95 if hist else 0), (self.ku * 1.0 if comb else 0)
        main = bool(kw or mw)
        self.groups = []
        if main:
            w, h = kw + gap + mw, max(kh, mh)
            self.groups.append(dict(id="kb", w=max(w, self.ku * 7) + 8, h=h + hh + ch + 8, pos=c.get("position", "Bottom left"),
                                    keys=QRectF(4, 4 + ch + h - kh, kw, kh), mouse=QRectF(4 + kw + gap, 4 + ch + h - mh, mw, mh) if mw else None,
                                    combo=QRectF(4, 4, max(w, self.ku * 7), ch * 0.86) if comb else None, hist=QRectF(4, 4 + ch + h + self.ku * .15, max(w, self.ku * 7), hh * .8) if hist else None))
        if pw:
            own = not main                                      # history and combos go with the controller when it is alone
            a, b = (ch, hh) if own else (0, 0)
            self.groups.append(dict(id="pad", w=pw + 8, h=ph + a + b + 8, pos=c.get("pad_position", "Bottom right"), pad=QRectF(4, 4 + a, pw, ph),
                                    combo=QRectF(4, 4, pw, a * .86) if a else None, hist=QRectF(4, 4 + a + ph + self.ku * .1, pw, b * .8) if b else None))
        for g in self.groups:
            g["w"], g["h"] = int(g["w"] / 2 + 1) * 2, int(g["h"] / 2 + 1) * 2

    def place(self, W: int, H: int) -> list:
        """[(group, x, y)] inside a W x H picture."""
        m, out, used = int(self.cfg.get("margin", 28) * self.k), [], {}
        for g in self.groups:
            pos = g["pos"]
            x = m if "left" in pos else W - g["w"] - m if "right" in pos else (W - g["w"]) // 2
            y = m if pos.startswith("Top") else H - g["h"] - m
            if pos in used:                                     # two groups in one corner: stack them
                y += used[pos] if pos.startswith("Top") else -used[pos]
            used[pos] = used.get(pos, 0) + g["h"] + m // 2
            out.append((g, max(int(x), 0) // 2 * 2, max(int(y), 0) // 2 * 2))
        return out

    # ------------------------------------------------------------------ painting
    def paint(self, p: QPainter, g: dict):
        p.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
        if g.get("combo"):
            self._combo(p, g["combo"])
        if g["id"] == "kb":
            self._keys(p, g["keys"])
            g["mouse"] and self._mouse(p, g["mouse"])
        else:
            self._pad(p, g["pad"])
        if g.get("hist"):
            self._history(p, g["hist"])

    def _lit(self, base: QColor, tok: str) -> QColor:
        h = self.heat.get(tok, 0.0)
        if h <= 0:
            return base
        a = self.acc
        c = QColor(*(int(x + (y - x) * h) for x, y in zip((base.red(), base.green(), base.blue()), (a.red(), a.green(), a.blue()))))
        c.setAlpha(int(base.alpha() + (255 - base.alpha()) * h))
        return c

    def _name(self, tok: str) -> str:
        pad, tok = tok.startswith("p:"), tok.removeprefix("p:")
        if pad and self.skin.startswith("ps") and tok in PS_NAME:
            n = PS_NAME[tok]
            return {"Share": "Select", "Options": "Start"}.get(n, n) if self.skin == "ps3" else "Create" if n == "Share" and self.skin == "ps5" else n
        return GLYPH.get(tok, tok)

    def _keys(self, p, r):
        u, y = self.ku, r.y()
        g = u * 0.06
        for row in self.rows:
            x = r.x()
            for key, w in row:
                if key:
                    h = self.heat.get(key, 0.0)
                    sink = u * 0.05 * h
                    cap = QRectF(x + g, y + g + sink, w * u - 2 * g, u - 2 * g - u * 0.05)
                    p.setPen(Qt.NoPen)
                    p.setBrush(QColor(0, 0, 0, 150))                      # the key's side
                    p.drawRoundedRect(QRectF(x + g, y + g + u * 0.05, w * u - 2 * g, u - 2 * g), u * .17, u * .17)
                    c = self._lit(QColor(30, 31, 37, 225), key)
                    gr = QLinearGradient(cap.topLeft(), cap.bottomLeft())
                    gr.setColorAt(0, c.lighter(118))
                    gr.setColorAt(1, c)
                    p.setBrush(gr)
                    p.setPen(QPen(QColor(255, 255, 255, 40 + int(70 * h)), max(1.0, u * .022)))
                    p.drawRoundedRect(cap, u * .17, u * .17)
                    name = GLYPH.get(key, key)
                    px = u * (0.40 if len(name) == 1 else 0.24)
                    f = _font(px)
                    tw = QFontMetricsF(f).horizontalAdvance(name)
                    if tw > cap.width() * .88:
                        f = _font(px * cap.width() * .88 / tw)
                    p.setFont(f)
                    p.setPen(self.on if h > .5 else QColor(255, 255, 255, 235))
                    if key == "SPACE":
                        p.setPen(QPen(self.on if h > .5 else QColor(255, 255, 255, 170), u * .05, Qt.SolidLine, Qt.RoundCap))
                        p.drawLine(QPointF(cap.center().x() - u * .5, cap.center().y()), QPointF(cap.center().x() + u * .5, cap.center().y()))
                    else:
                        p.drawText(cap, Qt.AlignCenter, name)
                x += w * u
            y += u

    def _mouse(self, p, r):
        W, H, u = r.width(), r.height(), self.ku
        b = QRectF(r.x() + W * .14, r.y() + H * .02, W * .72, H * .74)
        rad = W * .34
        body = QPainterPath()
        body.addRoundedRect(b, rad, rad)
        gr = QLinearGradient(b.topLeft(), b.bottomLeft())
        gr.setColorAt(0, QColor(44, 46, 54, 232)); gr.setColorAt(1, QColor(22, 23, 28, 232))
        edge = QPen(QColor(255, 255, 255, 55), max(1.0, u * .025))
        p.setPen(edge); p.setBrush(gr); p.drawPath(body)
        cut = b.height() * .43
        for tok, x in (("LMB", b.x()), ("RMB", b.center().x())):
            half = QPainterPath()
            half.addRect(QRectF(x, b.y(), b.width() / 2, cut))
            p.setPen(edge); p.setBrush(self._lit(QColor(255, 255, 255, 14), tok)); p.drawPath(body.intersected(half))
        wh = QRectF(b.center().x() - W * .065, b.y() + b.height() * .11, W * .13, b.height() * .23)
        spin = self.t - self.wheel[1] < .25
        p.setPen(edge); p.setBrush(self.acc if spin else self._lit(QColor(70, 73, 84), "MMB")); p.drawRoundedRect(wh, W * .06, W * .06)
        if spin:
            s, cx = self.wheel[0], wh.center().x()
            y0 = wh.top() - u * .05 if s > 0 else wh.bottom() + u * .05
            p.setPen(Qt.NoPen); p.setBrush(QColor("#ffffff"))
            p.drawPolygon(QPolygonF([QPointF(cx, y0 - s * u * .16), QPointF(cx - u * .11, y0), QPointF(cx + u * .11, y0)]))
        for i, tok in enumerate(("M5", "M4")):
            p.setPen(edge); p.setBrush(self._lit(QColor(70, 73, 84), tok))
            p.drawRoundedRect(QRectF(b.x() - W * .05, b.y() + b.height() * (.47 + i * .17), W * .1, b.height() * .145), W * .04, W * .04)
        if self.cfg.get("mouse_move", True):
            c, rr = QPointF(b.center().x(), b.y() + b.height() * .70), W * .19
            p.setPen(edge); p.setBrush(QColor(0, 0, 0, 90)); p.drawEllipse(c, rr, rr)
            d = math.hypot(self.mx, self.my)
            f = min(d / 26.0, 1.0) ** .6 if d > .4 else 0
            tip = QPointF(c.x() + (self.mx / d * f * rr * .8 if d else 0), c.y() + (self.my / d * f * rr * .8 if d else 0))
            p.setPen(QPen(self.acc, W * .05, Qt.SolidLine, Qt.RoundCap)); p.drawLine(c, tip)
            p.setPen(Qt.NoPen); p.setBrush(self.acc if f else QColor(255, 255, 255, 120)); p.drawEllipse(tip, W * .055, W * .055)
        if self.cfg.get("show_cps", True):
            p.setFont(_font(u * .27))
            box = QRectF(r.x(), b.bottom() + u * .1, W, u * .44)
            p.setPen(Qt.NoPen); p.setBrush(QColor(22, 23, 28, 225)); p.drawRoundedRect(box, u * .16, u * .16)
            p.setPen(QColor(255, 255, 255, 235))
            p.drawText(box, Qt.AlignCenter, f"{len(self.clicks['LMB'])} | {len(self.clicks['RMB'])} CPS")

    # ------------------------------------------------------------------ controllers (100 units wide, triggers on top)
    @staticmethod
    def _body(skin: str) -> QPainterPath:
        q = QPainterPath()
        def c(*a):
            q.cubicTo(*(QPointF(a[i], a[i + 1]) for i in range(0, 6, 2)))
        if skin in ("pro", "x360", "xone", "elite"):
            q.moveTo(25, 20)
            c(32, 17, 38, 18, 42, 20); q.lineTo(58, 20); c(62, 18, 68, 17, 75, 20)
            c(86, 24, 92, 42, 96.500, 60); c(100, 76, 91, 83, 83, 74); c(77, 67, 73, 62, 66, 62); q.lineTo(34, 62)
            c(27, 62, 23, 67, 17, 74); c(9, 83, 0, 76, 3.500, 60); c(8, 42, 14, 24, 25, 20)
        elif skin == "ps3":
            q.moveTo(21, 19)
            c(27, 17, 33, 18, 36, 21); q.lineTo(64, 21); c(67, 18, 73, 17, 79, 19)
            c(89, 23, 93, 42, 96, 62); c(98, 80, 86, 84, 81, 73); c(78, 65, 75, 59, 69, 59); q.lineTo(31, 59)
            c(25, 59, 22, 65, 19, 73); c(14, 84, 2, 80, 4, 62); c(7, 42, 11, 23, 21, 19)
        else:
            q.moveTo(20, 20)
            c(25, 18, 31, 18, 34, 19.500); q.lineTo(66, 19.500); c(69, 18, 75, 18, 80, 20)
            c(89, 24, 94, 44, 97, 63); c(99, 80, 89, 85, 83, 74); c(79, 66, 76, 61, 69, 61); q.lineTo(31, 61)
            c(24, 61, 21, 66, 17, 74); c(11, 85, 1, 80, 3, 63); c(6, 44, 11, 24, 20, 20)
        q.closeSubpath()
        return q

    def _pad(self, p, r):
        """Solid controller seen from the front. Triggers stand above it with a curved gauge each; everything pressed turns accent."""
        s, pad = self.skin, self.st[4] if self.st[4] else NO_PAD
        shell, trim, key, ink, well, wing = (QColor(x) for x in SKIN[s])
        ps, acc = s.startswith("ps"), self.acc
        light = theme._lum(SKIN[s][0]) > .5
        heat = lambda tok: self.heat.get("p:" + tok, 0.0)  # noqa: E731
        lit = lambda base, tok: self._lit(QColor(base), "p:" + tok)  # noqa: E731
        p.save()
        p.translate(r.topLeft())
        p.scale(self.pu, self.pu)
        p.setOpacity(1.0 if pad["on"] else 0.55)
        line = QPen(QColor(0, 0, 0, 38) if light else QColor(255, 255, 255, 34), .5)

        def text(rect, t, px, col, outline=False):
            p.save()
            p.translate(rect.center())
            p.scale(.1, .1)                                   # big font, small scale: crisp at any size
            f = _font(px * 10)
            if outline:                                       # readable on any game: dark edge around the letters
                path = QPainterPath()
                fm = QFontMetricsF(f)
                path.addText(QPointF(-fm.horizontalAdvance(t) / 2, fm.capHeight() / 2), f, t)
                p.setPen(QPen(QColor(8, 9, 12, 210), px * 2.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)); p.setBrush(Qt.NoBrush); p.drawPath(path)
                p.setPen(Qt.NoPen); p.setBrush(col); p.drawPath(path)
            else:
                p.setFont(f); p.setPen(col)
                p.drawText(QRectF(-300, -100, 600, 200), Qt.AlignCenter, t)
            p.restore()

        def mix(a, b, k):
            a, b = QColor(a), QColor(b)
            return QColor(*(int(x + (y - x) * k) for x, y in zip((a.red(), a.green(), a.blue()), (b.red(), b.green(), b.blue()))))

        # ---- triggers and their gauges
        for tok, side, v in (("LT", -1, pad["lt"]), ("RT", 1, pad["rt"])):
            p.save()
            p.translate(50 + side * 24, 1.5 * v)
            p.scale(side, 1)                                   # drawn once for the right, mirrored for the left
            fin = QPainterPath()
            if ps:                                             # broad and round
                fin.moveTo(-8.4, 21.5); fin.cubicTo(QPointF(-8.4, 13), QPointF(-6.5, 5.5), QPointF(-.5, 5.2)); fin.cubicTo(QPointF(5.8, 5), QPointF(8.3, 12), QPointF(8.8, 23.5))
            else:                                              # tall, with a curved tip
                fin.moveTo(-8, 21.5); fin.cubicTo(QPointF(-6.6, 13), QPointF(-5, 4.2), QPointF(-.6, 3.4)); fin.cubicTo(QPointF(4.8, 2.6), QPointF(7.8, 9), QPointF(8.6, 23.5))
            fin.closeSubpath()
            p.setPen(Qt.NoPen); p.setBrush(mix("#a2a5ac" if light else "#5b5e67", acc, min(v * 1.05, 1))); p.drawPath(fin)
            p.setClipPath(fin)                                 # the inner side is in shade
            p.setBrush(QColor(0, 0, 0, 34)); p.drawPath(fin.translated(-4.2, 2.2))
            p.restore()
            text(QRectF(50 + side * 24 - 6, 16.2 + 1.5 * v, 12, 5), self._name("p:" + tok), 3.5, QColor(255, 255, 255, 235))
            if self.cfg.get("trigger_pct", True):
                box = QRectF(50 + side * 29 - 19, 3.4, 38, 38)
                a0, span = (208, -116) if side < 0 else (-28, 116)          # from the shoulder up to the top
                p.setBrush(Qt.NoBrush)
                p.setPen(QPen(QColor(20, 21, 26, 215), 2.5, Qt.SolidLine, Qt.RoundCap)); p.drawArc(box, a0 * 16, span * 16)
                p.setPen(QPen(QColor(120, 124, 134, 210), 1.3, Qt.SolidLine, Qt.RoundCap)); p.drawArc(box, a0 * 16, span * 16)
                p.setPen(QPen(acc, 1.9, Qt.SolidLine, Qt.RoundCap)); p.drawArc(box, a0 * 16, int(span * 16 * v) or (1 if span > 0 else -1))
                text(QRectF(50 + side * 40.2 - 7, 17.6, 14, 6), f"{round(v * 100)}%", 4.7, QColor("#ffffff"), True)

        p.translate(0, 14)                                     # from here on: body units
        body = self._body(s)
        # ---- bumpers follow the curve of the shell
        for tok, x in (("LB", 7), ("RB", 63)):
            part, cut = body.translated(0, -5), QPainterPath()
            cut.addRect(QRectF(x, 5, 30, 26))
            p.setPen(Qt.NoPen); p.setBrush(lit(trim, tok)); p.drawPath(part.intersected(cut))
            text(QRectF(x + (4.6 if x < 50 else 1.4), 14.1, 24, 5), self._name("p:" + tok), 2.9, self.on if heat(tok) > .5 else QColor("#ffffff") if theme._lum(trim.name()) < .5 else QColor("#33363d"))
        # ---- shell
        p.setPen(Qt.NoPen); p.setBrush(shell); p.drawPath(body)
        p.save()
        p.setClipPath(body)
        g = QLinearGradient(0, 18, 0, 80); g.setColorAt(0, QColor(255, 255, 255, 40 if light else 20)); g.setColorAt(.45, QColor(0, 0, 0, 0)); g.setColorAt(1, QColor(0, 0, 0, 30 if light else 70))
        p.setBrush(g); p.drawRect(QRectF(0, 0, 100, 90))
        for side in (-1, 1):                                   # grips
            p.save(); p.translate(50, 0); p.scale(side, 1)
            grip = QPainterPath(); grip.moveTo(38, 24); grip.cubicTo(QPointF(35.5, 42), QPointF(36, 54), QPointF(28.5, 90)); grip.lineTo(60, 90); grip.lineTo(60, 24); grip.closeSubpath()
            if s != "ps5":
                p.setBrush(wing); p.drawPath(grip)
            if s in ("pro", "elite"):                          # fine grip pattern
                p.setClipPath(grip, Qt.IntersectClip); p.setBrush(QColor(0, 0, 0, 30 if light else 80))
                for a in range(16):
                    for b in range(7):
                        p.drawEllipse(QPointF(31 + b * 2.6, 34 + a * 2.9 + (b % 2) * 1.45), .6, .6)
            p.restore()
        if s == "ps5":                                         # two-tone middle
            mid = QPainterPath(); mid.moveTo(35, 41); mid.lineTo(65, 41); mid.cubicTo(QPointF(74, 45), QPointF(76, 54), QPointF(71, 64)); mid.lineTo(29, 64); mid.cubicTo(QPointF(24, 54), QPointF(26, 45), QPointF(35, 41)); mid.closeSubpath()
            p.setBrush(wing); p.drawPath(mid)
        p.restore()
        p.setPen(line); p.setBrush(Qt.NoBrush); p.drawPath(body)

        # ---- middle
        if s in ("ps4", "ps5"):
            tp = QPainterPath()
            if s == "ps4":
                tp.addRoundedRect(QRectF(35, 21, 30, 16.5), 2.2, 2.2)
            else:
                tp.addPolygon(QPolygonF([QPointF(33.5, 21.5), QPointF(66.5, 21.5), QPointF(63.5, 38.5), QPointF(36.5, 38.5)])); tp.closeSubpath()
            p.setPen(line); p.setBrush(lit(key, "TOUCH")); p.drawPath(tp)
        small = ((("BACK", 31.2, 25), ("START", 68.8, 25)) if s == "ps4" else (("BACK", 30, 25), ("START", 70, 25)) if s == "ps5"
                 else (("BACK", 43.3, 41), ("START", 56.7, 41)) if s == "ps3" else (("BACK", 40.6, 33.5), ("START", 59.4, 33.5)))
        for tok, x, y in small:
            p.setPen(line); p.setBrush(lit(key, tok))
            p.drawRoundedRect(QRectF(x - 1.2, y - 2.3, 2.4, 4.6) if s in ("ps4", "ps5") else QRectF(x - 2.7, y - 1.4, 5.4, 2.8), 1.2, 1.2)
        gx, gy, gr = (50, 51, 2.8) if ps else (50, 27, 4.3)
        p.setPen(QPen(acc, .9)); p.setBrush(lit(key, "GUIDE")); p.drawEllipse(QPointF(gx, gy), gr, gr)
        u = gr / 4.4                                           # cclips' own scissors on the centre button
        p.setPen(QPen(self.on if heat("GUIDE") > .5 else ink, .75 * u, Qt.SolidLine, Qt.RoundCap)); p.setBrush(Qt.NoBrush)
        for k in (-1, 1):
            p.drawEllipse(QPointF(gx - 1.9 * u, gy + k * 1.25 * u), .85 * u, .85 * u)
            p.drawLine(QPointF(gx - 1.15 * u, gy + k * .8 * u), QPointF(gx + 2.5 * u, gy - k * 1.35 * u))

        # ---- d-pad
        dx, dy = (20.5, 36) if ps else (36.5, 51.5)
        p.setPen(Qt.NoPen)
        if not ps:
            cross = QPainterPath(); cross.addRoundedRect(QRectF(dx - 2.5, dy - 7.4, 5, 14.8), 1.1, 1.1)
            bar = QPainterPath(); bar.addRoundedRect(QRectF(dx - 7.4, dy - 2.5, 14.8, 5), 1.1, 1.1)
            cross = cross.united(bar)
            p.setBrush(QColor(0, 0, 0, 40)); p.drawPath(cross.translated(0, .8))
            p.setBrush(trim); p.drawPath(cross)
        for tok, turn in (("UP", 0), ("RIGHT", 90), ("DOWN", 180), ("LEFT", 270)):
            p.save(); p.translate(dx, dy); p.rotate(turn)
            arm = QPainterPath()
            if ps:                                             # four separate keys
                arm.addPolygon(QPolygonF([QPointF(*q) for q in ((-2.5, -7.8), (2.5, -7.8), (2.5, -3.8), (0, -1.4), (-2.5, -3.8))])); arm.closeSubpath()
                p.setBrush(lit(trim, tok)); p.drawPath(arm)
            elif heat(tok) > 0:
                arm.addRoundedRect(QRectF(-2.5, -7.4, 5, 5.6), 1.1, 1.1)
                p.setBrush(lit(trim, tok)); p.drawPath(arm)
            p.restore()

        # ---- sticks: a ring, and a disc that follows your thumb
        for tok, cx, cy, x, y in ((("LS", 36, 51.5, pad["lx"], pad["ly"]), ("RS", 64, 51.5, pad["rx"], pad["ry"])) if ps
                                  else (("LS", 23.5, 35, pad["lx"], pad["ly"]), ("RS", 63, 51.5, pad["rx"], pad["ry"]))):
            c, far = QPointF(cx, cy), min(math.hypot(x, y), 1.0)
            p.setPen(Qt.NoPen); p.setBrush(well); p.drawEllipse(c, 7.6, 7.6)
            inner = QPainterPath(); inner.addEllipse(c, 7.6, 7.6)
            p.save(); p.setClipPath(inner)
            k = max(min((far - .06) * 3, 1.0), heat(tok), 0.0)
            q = QPointF(cx + x * 3.6, cy - y * 3.6)
            p.setBrush(QColor(0, 0, 0, 34)); p.drawEllipse(q + QPointF(0, .7), 5.5, 5.5)
            p.setBrush(mix(well.darker(108) if light else well.lighter(128), acc, k)); p.drawEllipse(q, 5.3, 5.3)
            p.setPen(QPen(QColor(0, 0, 0, 46), .4)); p.setBrush(Qt.NoBrush); p.drawEllipse(q, 3.6, 3.6)
            p.restore()
            p.setPen(QPen(acc.lighter(125) if heat(tok) > .5 else acc, 1.7 if heat(tok) > .5 else 1.1)); p.setBrush(Qt.NoBrush); p.drawEllipse(c, 7.9, 7.9)

        # ---- face buttons
        fx, fy, d = (79.5, 36, 6.3) if ps else (76.5, 35, 6.3)
        for tok, ax, ay in (("Y", 0, -1), ("A", 0, 1), ("X", -1, 0), ("B", 1, 0)):
            h, c = heat(tok), QPointF(fx + ax * d, fy + ay * d)
            p.setPen(Qt.NoPen); p.setBrush(QColor(0, 0, 0, 36)); p.drawEllipse(c + QPointF(0, .5), 3.9, 3.9)
            p.setBrush(lit(key, tok)); p.drawEllipse(c, 3.8, 3.8)
            col = self.on if h > .5 else ink if light else QColor((PS_COL if ps else FACE)[tok])
            if ps:
                self._symbol(p, tok, c, col)
            else:
                text(QRectF(c.x() - 3, c.y() - 3, 6, 6), tok, 4.6, col)
        if not pad["on"]:
            p.setOpacity(1)
            text(QRectF(20, 65, 60, 8), "No controller", 4.4, QColor("#ffffff"), True)
        p.restore()

    @staticmethod
    def _symbol(p, tok, c, col):
        p.setPen(QPen(col, .75, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)); p.setBrush(Qt.NoBrush)
        x, y, a = c.x(), c.y(), 1.55
        if tok == "A":
            p.drawLine(QPointF(x - a, y - a), QPointF(x + a, y + a)); p.drawLine(QPointF(x - a, y + a), QPointF(x + a, y - a))
        elif tok == "B":
            p.drawEllipse(c, a * 1.15, a * 1.15)
        elif tok == "X":
            p.drawRect(QRectF(x - a, y - a, 2 * a, 2 * a))
        else:
            p.drawPolygon(QPolygonF([QPointF(x, y - a * 1.25), QPointF(x + a * 1.2, y + a * .85), QPointF(x - a * 1.2, y + a * .85)]))

    # ------------------------------------------------------------------ combos and history
    def _combo(self, p, r):
        if not self.flash or self.t - self.flash[2] > 1.6:
            return
        age = self.t - self.flash[2]
        name = self.flash[0] + (f"  x{self.flash[1]}" if self.flash[1] > 1 else "")
        p.save()
        p.setOpacity(1.0 if age < 1.0 else max((1.6 - age) / .6, 0))
        f = _font(r.height() * .56); p.setFont(f)
        w = min(QFontMetricsF(f).horizontalAdvance(name) + r.height(), r.width())
        pop = 1 + .12 * max(0, 1 - age / .15)
        box = QRectF(r.x(), r.y(), w, r.height())
        p.translate(box.left(), box.center().y()); p.scale(min(pop, r.width() / max(w, 1)), min(pop, 1.0)); p.translate(-box.left(), -box.center().y())
        p.setPen(Qt.NoPen); p.setBrush(self.acc); p.drawRoundedRect(box, r.height() * .3, r.height() * .3)
        p.setPen(self.on); p.drawText(box, Qt.AlignCenter, name)
        p.restore()

    def _history(self, p, r):
        x, h = r.x(), r.height()
        f = _font(h * .42); p.setFont(f)
        fm = QFontMetricsF(f)
        for t, tok in reversed(self.hist):                      # newest first, older ones move right and fade
            age = self.t - t
            if age > 3.0:
                break
            name = self._name(tok)
            w = max(h, fm.horizontalAdvance(name) + h * .6)
            if x + w > r.right() + 1:
                break
            a = min(1.0, (3.0 - age) / 1.0)
            p.setOpacity(a)
            new = max(0.0, 1 - age / .25)
            c = QColor(30, 31, 37, 225)
            p.setPen(QPen(QColor(255, 255, 255, 40), 1))
            p.setBrush(QColor(theme.mix(c.name(), self.acc.name(), new)) if new else c)
            p.drawRoundedRect(QRectF(x, r.y(), w, h), h * .26, h * .26)
            p.setPen(QColor(255, 255, 255, 240)); p.drawText(QRectF(x, r.y(), w, h), Qt.AlignCenter, name)
            x += w + h * .12
        p.setOpacity(1.0)


def demo_state(t: float) -> tuple:
    """Plausible inputs for the preview when nothing is being pressed."""
    step, f = int(t * 2.2), t * 2.2 % 1
    keys = [{"W"}, {"W", "SHIFT"}, {"W", "D"}, {"D", "SPACE"}, {"A"}, {"A", "S"}, {"E"}, {"W", "CTRL"}][step % 8]
    if f > .8:
        keys = keys - {"SPACE", "E"}
    clicks = {"LMB"} if int(t * 14) % 2 and step % 8 in (1, 2, 3) else set()
    clicks |= {"RMB"} if step % 8 in (4, 5) else set()
    btn = set([("A",), ("B",), ("RB",), ("X", "LB"), ("Y",), ("UP",), ("RIGHT",), ("LS",)][step % 8]) if f < .55 else set()
    pad = dict(on=True, kind="", buttons=frozenset(btn), lt=max(0.0, math.sin(t * 1.3)), rt=max(0.0, math.sin(t * 2.1 + 2)) ** .7,
               lx=math.cos(t * 1.7) * .9, ly=math.sin(t * 1.7) * .9, rx=math.sin(t * 2.3) * .8, ry=math.sin(t * 1.1) * .5)
    return frozenset(keys | clicks), round(18 * math.cos(t * 3), 1), round(12 * math.sin(t * 2), 1), 1 if step % 8 == 6 and f < .02 else 0, pad
