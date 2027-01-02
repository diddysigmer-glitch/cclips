"""On-screen notifications with the cclips mascot, and the small REC timer.
Click-through, never take focus from the game, and (Windows 10 2004+) are left out of the recording itself."""
from __future__ import annotations

import time

from PySide6.QtCore import QEasingCurve, QPoint, QPropertyAnimation, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetrics, QGuiApplication, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QWidget

from . import core, icons, theme

W, H, MARGIN, SHADOW = 348, 84, 22, 10
# kind -> (icon, colour; "" = theme accent)
KINDS = {"clip": ("check", ""), "rec_start": ("record", "#ff3b4e"), "rec_stop": ("save", ""), "rec_saved": ("check", ""),
         "shot": ("camera", ""), "on": ("play", theme.GOOD), "off": ("stop", ""), "busy": ("clips", ""), "hold": ("record", "#ff3b4e"), "warn": ("warn", theme.WARN), "error": ("warn", theme.BAD)}


def hide_from_capture(w: QWidget, on: bool = True) -> bool:
    """Visible to you, invisible to screen capture (WDA_EXCLUDEFROMCAPTURE)."""
    if not core.IS_WIN:
        return False
    try:
        import ctypes
        from ctypes import wintypes
        f = ctypes.WinDLL("user32").SetWindowDisplayAffinity
        f.argtypes, f.restype = [wintypes.HWND, wintypes.DWORD], wintypes.BOOL
        return bool(f(int(w.winId()), 0x11 if on else 0))
    except Exception:  # noqa: BLE001 - older Windows: the card is simply recorded too
        return False


class _Floating(QWidget):
    def __init__(self, w: int, h: int):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.WindowDoesNotAcceptFocus
                         | Qt.WindowTransparentForInput | Qt.NoDropShadowWindowHint)
        for a in (Qt.WA_TranslucentBackground, Qt.WA_ShowWithoutActivating, Qt.WA_TransparentForMouseEvents):
            self.setAttribute(a)
        self.setFixedSize(w, h)
        self.hidden_capture = True

    def spot(self, screen_index: int, corner: str, extra: int = 0) -> QPoint:
        screens = QGuiApplication.screens()
        g = screens[min(max(screen_index, 0), len(screens) - 1)].geometry()
        x = g.left() + MARGIN - SHADOW if corner.endswith("left") else g.right() + 1 - self.width() - MARGIN + SHADOW
        y = g.top() + MARGIN - SHADOW + extra if corner.startswith("top") else g.bottom() + 1 - self.height() - MARGIN + SHADOW - extra
        return QPoint(x, y)

    def showEvent(self, e):
        super().showEvent(e)
        hide_from_capture(self, self.hidden_capture)


def _mascot(size: int) -> QPixmap:
    f = core.asset("mascot_head.png")
    return QPixmap(str(f)).scaled(size, size, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation) if f.exists() else QPixmap()


class ClipPopup(_Floating):
    """One card that slides in from the nearest edge. A newer message replaces the one on screen."""

    def __init__(self):
        super().__init__(W + 2 * SHADOW, H + 2 * SHADOW)
        self.kind, self.title, self.text = "clip", "", ""
        self.pm = _mascot(112)
        self.t0, self.ms = 0.0, 2600
        self.fade = QPropertyAnimation(self, b"windowOpacity", self)
        self.slide = QPropertyAnimation(self, b"pos", self)
        self.slide.setEasingCurve(QEasingCurve.OutCubic)
        self.fade.finished.connect(lambda: self.hide() if self._hiding else None)
        self.hold = QTimer(self)
        self.hold.setSingleShot(True)
        self.hold.timeout.connect(self._out)
        self.tick = QTimer(self)
        self.tick.setInterval(33)
        self.tick.timeout.connect(self.update)
        self._hiding, self._corner = False, "top-right"
        self.setWindowOpacity(0.0)

    def notify(self, kind: str, title: str, text: str = "", screen: int = 0, corner: str = "top-right", ms: int = 2600, hidden=True):
        self.kind, self.title, self.text = kind if kind in KINDS else "clip", title, text
        self.ms, self._corner, self.hidden_capture = max(int(ms), 400), corner, hidden
        end = self.spot(screen, corner)
        was = self.isVisible() and not self._hiding
        self._hiding = False
        self.fade.stop()
        self.slide.stop()
        if not was:
            self.move(end + QPoint(-30 if corner.endswith("left") else 30, 0))
            self.setWindowOpacity(0.75)          # readable from the very first frame
        self.show()
        self.raise_()
        self.fade.setDuration(90)
        self.fade.setStartValue(self.windowOpacity())
        self.fade.setEndValue(1.0)
        self.fade.start()
        self.slide.setDuration(140)
        self.slide.setStartValue(self.pos())
        self.slide.setEndValue(end)
        self.slide.start()
        self.t0 = time.time()
        self.hold.start(self.ms)
        self.tick.start()
        self.repaint()

    def _out(self):
        self._hiding = True
        self.tick.stop()
        self.fade.setDuration(240)
        self.fade.setStartValue(self.windowOpacity())
        self.fade.setEndValue(0.0)
        self.fade.start()

    def paintEvent(self, _):
        t = theme.current or theme.resolve("Six")
        ic, col = KINDS[self.kind]
        col = col or t["accent"]
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        p.setPen(Qt.NoPen)
        for i in range(SHADOW):                                     # soft shadow so it reads on any game
            p.setBrush(QColor(0, 0, 0, 7))
            p.drawRoundedRect(QRectF(i, i + 2, self.width() - 2 * i, self.height() - 2 * i), 24 - i / 2, 24 - i / 2)
        r = QRectF(SHADOW, SHADOW, W, H)
        path = QPainterPath()
        path.addRoundedRect(r, 18, 18)
        bg = QLinearGradient(r.topLeft(), r.topRight())
        a, b = QColor(theme.mix(t["panel"], col, 0.20)), QColor(t["panel"])
        a.setAlpha(246); b.setAlpha(246)
        bg.setColorAt(0, a); bg.setColorAt(0.55, b)
        p.fillPath(path, bg)
        p.setPen(QPen(QColor(theme.mix(t["border"], col, 0.35)), 1))
        p.drawPath(path)
        # mascot
        d = 56
        c = QRectF(r.left() + 14, r.top() + (H - d) / 2 - 1, d, d)
        clip = QPainterPath()
        clip.addEllipse(c)
        p.save()
        p.setClipPath(clip)
        p.fillRect(c, QColor(t["panel2"]))
        if not self.pm.isNull():
            p.drawPixmap(c, self.pm, QRectF(self.pm.rect()))
        p.restore()
        p.setPen(QPen(QColor(col), 2))
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(c)
        # text
        x, right = c.right() + 14, r.right() - 48
        f = QFont("Segoe UI"); f.setPixelSize(15); f.setBold(True)
        p.setFont(f); p.setPen(QColor(t["text"]))
        y = r.top() + (18 if self.text else 30)
        p.drawText(QRectF(x, y, right - x, 22), Qt.AlignVCenter, QFontMetrics(f).elidedText(self.title, Qt.ElideRight, int(right - x)))
        if self.text:
            f = QFont("Segoe UI"); f.setPixelSize(12)
            p.setFont(f); p.setPen(QColor(theme.mix(t["muted"], t["text"], 0.25)))
            p.drawText(QRectF(x, y + 24, right - x, 18), Qt.AlignVCenter, QFontMetrics(f).elidedText(self.text, Qt.ElideRight, int(right - x)))
        k = QRectF(r.right() - 42, r.top() + H / 2 - 15, 28, 28)
        p.setPen(Qt.NoPen); p.setBrush(QColor(theme.mix(t["panel"], col, 0.24)))
        p.drawEllipse(k)
        p.drawPixmap(QPoint(int(k.center().x() - 8), int(k.center().y() - 8)), icons.pixmap(ic, col, 16))
        # time left
        left = max(0.0, 1 - (time.time() - self.t0) * 1000 / self.ms)
        p.setClipPath(path)
        p.fillRect(QRectF(r.left(), r.bottom() - 3, W * left, 3), QColor(col))


class RecBadge(_Floating):
    """Red dot and running time while a recording is on."""

    def __init__(self):
        super().__init__(96 + 2 * SHADOW, 30 + 2 * SHADOW)
        self.start = 0.0
        self.timer = QTimer(self)
        self.timer.setInterval(500)
        self.timer.timeout.connect(self.update)

    def set_on(self, on: bool, started: float = 0.0, screen: int = 0, corner: str = "top-right", hidden=True):
        if not on:
            self.timer.stop()
            self.hide()
            return
        self.start, self.hidden_capture = started, hidden
        self.move(self.spot(screen, corner, H + 12))
        if not self.isVisible():
            self.show()
            self.raise_()
            self.timer.start()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(SHADOW, SHADOW, self.width() - 2 * SHADOW, self.height() - 2 * SHADOW)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(10, 10, 12, 205))
        p.drawRoundedRect(r, 15, 15)
        s = max(0, int(time.time() - self.start))
        p.setBrush(QColor(255, 59, 78, 255 if int(time.time() * 2) % 2 else 130))
        p.drawEllipse(QRectF(r.left() + 12, r.center().y() - 4.5, 9, 9))
        f = QFont("Segoe UI"); f.setPixelSize(13); f.setBold(True)
        p.setFont(f); p.setPen(QColor("#ffffff"))
        txt = f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"
        p.drawText(r.adjusted(28, 0, -8, 0), Qt.AlignVCenter | Qt.AlignHCenter, txt)


class Ticker(_Floating):
    """One nearly black pixel in the corner that is repainted only while the screen is completely still. Screen capture delivers a
    frame when something changes; this makes sure it does. Hidden the moment anything else moves, so it never sits over a game."""

    def __init__(self):
        super().__init__(1, 1)
        self.hidden_capture, self.n = False, 0

    def tick(self, screen_index: int):
        screens = QGuiApplication.screens()
        g = screens[min(max(screen_index, 0), len(screens) - 1)].geometry()
        if not self.isVisible():
            self.move(g.right(), g.bottom())
            self.show()
        self.n ^= 1
        self.repaint()

    def paintEvent(self, _):
        QPainter(self).fillRect(self.rect(), QColor(self.n * 3, self.n * 3, self.n * 3))
