"""On-screen notifications with the cclips mascot, and the small REC timer.
Click-through, never take focus from the game, and (Windows 10 2004+) are left out of the recording itself."""
from __future__ import annotations

import time

from PySide6.QtCore import QEasingCurve, QPoint, QPropertyAnimation, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetrics, QGuiApplication, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QRegion
from PySide6.QtWidgets import QWidget

from . import core, icons, theme

W, H, MARGIN = 348, 84, 22
# kind -> (icon, colour; "" = theme accent)
KINDS = {"clip": ("check", ""), "rec_start": ("record", "#ff3b4e"), "rec_stop": ("save", ""), "rec_saved": ("check", ""),
         "shot": ("camera", ""), "on": ("play", theme.GOOD), "off": ("stop", ""), "busy": ("clips", ""), "hold": ("record", "#ff3b4e"), "warn": ("warn", theme.WARN), "error": ("warn", theme.BAD)}


def hide_from_capture(w: QWidget, on: bool = True) -> bool:
    """Visible to you, invisible to every kind of screen capture (WDA_EXCLUDEFROMCAPTURE, Windows 10 2004+)."""
    if not core.IS_WIN:
        return False
    try:
        import ctypes
        from ctypes import wintypes
        u = ctypes.WinDLL("user32", use_last_error=True)
        u.SetWindowDisplayAffinity.argtypes, u.SetWindowDisplayAffinity.restype = [wintypes.HWND, wintypes.DWORD], wintypes.BOOL
        ok = bool(u.SetWindowDisplayAffinity(int(w.winId()), 0x11 if on else 0))
        w.affinity_error = 0 if ok else ctypes.get_last_error()
        return ok
    except Exception:  # noqa: BLE001
        return False


def _click_through(w: QWidget, radius: int):
    """Let clicks pass and round the corners WITHOUT a layered window: Windows refuses to hide layered windows from capture."""
    if not core.IS_WIN:
        return
    try:
        import ctypes
        from ctypes import wintypes
        u, h = ctypes.WinDLL("user32"), int(w.winId())
        u.GetWindowLongPtrW.argtypes, u.GetWindowLongPtrW.restype = [wintypes.HWND, ctypes.c_int], ctypes.c_ssize_t
        u.SetWindowLongPtrW.argtypes, u.SetWindowLongPtrW.restype = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t], ctypes.c_ssize_t
        u.SetWindowLongPtrW(h, -16, u.GetWindowLongPtrW(h, -16) | 0x08000000)                       # WS_DISABLED: the mouse goes to what is below
        u.SetWindowLongPtrW(h, -20, (u.GetWindowLongPtrW(h, -20) | 0x08000000) & ~0x00080000)       # WS_EX_NOACTIVATE, never WS_EX_LAYERED
        pref = ctypes.c_int(2)                                                                      # Windows 11: smooth round corners
        if ctypes.WinDLL("dwmapi").DwmSetWindowAttribute(wintypes.HWND(h), 33, ctypes.byref(pref), 4) != 0:
            raise OSError
    except Exception:  # noqa: BLE001 - Windows 10: cut the corners off instead
        path = QPainterPath()
        path.addRoundedRect(QRectF(w.rect()), radius, radius)
        w.setMask(QRegion(path.toFillPolygon().toPolygon()))


class _Floating(QWidget):
    """A small solid window above everything that never takes the mouse or the keyboard."""

    def __init__(self, w: int, h: int, radius: int = 14):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.WindowDoesNotAcceptFocus | Qt.NoDropShadowWindowHint)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_OpaquePaintEvent)
        self.setFixedSize(w, h)
        self.hidden_capture, self.radius, self._ready, self.affinity_error = True, radius, False, 0
        self.hidden_ok = None             # True / False once Windows has answered

    def appear(self):
        """Hide from capture first, then show: not even the first frame can get into a clip."""
        if not self._ready:
            self._ready = True
            _click_through(self, self.radius)
        if core.IS_WIN:
            self.hidden_ok = hide_from_capture(self, self.hidden_capture)
        if not self.isVisible():
            self.show()
            self.raise_()

    def spot(self, screen_index: int, corner: str, extra: int = 0) -> QPoint:
        screens = QGuiApplication.screens()
        g = screens[min(max(screen_index, 0), len(screens) - 1)].geometry()
        x = g.left() + MARGIN if corner.endswith("left") else g.right() + 1 - self.width() - MARGIN
        y = g.top() + MARGIN + extra if corner.startswith("top") else g.bottom() + 1 - self.height() - MARGIN - extra
        return QPoint(x, y)


def _mascot(size: int) -> QPixmap:
    f = core.asset("mascot_head.png")
    return QPixmap(str(f)).scaled(size, size, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation) if f.exists() else QPixmap()


class ClipPopup(_Floating):
    """One card that slides in from the nearest edge. A newer message replaces the one on screen."""

    def __init__(self):
        super().__init__(W, H)
        self.kind, self.title, self.text = "clip", "", ""
        self.pm = _mascot(112)
        self.t0, self.ms = 0.0, 2600
        self.slide = QPropertyAnimation(self, b"pos", self)
        self.slide.setEasingCurve(QEasingCurve.OutCubic)
        self.hold = QTimer(self)
        self.hold.setSingleShot(True)
        self.hold.timeout.connect(self._out)
        self.tick = QTimer(self)
        self.tick.setInterval(33)
        self.tick.timeout.connect(self.update)

    def notify(self, kind: str, title: str, text: str = "", screen: int = 0, corner: str = "top-right", ms: int = 2600, hidden=True):
        self.kind, self.title, self.text = kind if kind in KINDS else "clip", title, text
        self.ms, self.hidden_capture = max(int(ms), 400), hidden
        end = self.spot(screen, corner)
        self.slide.stop()
        if not self.isVisible():
            self.move(end + QPoint(-18 if corner.endswith("left") else 18, 0))
        self.t0 = time.time()
        self.appear()
        self.slide.setDuration(140)
        self.slide.setStartValue(self.pos())
        self.slide.setEndValue(end)
        self.slide.start()
        self.hold.start(self.ms)
        self.tick.start()
        self.repaint()

    def _out(self):
        self.tick.stop()
        self.hide()

    def paintEvent(self, _):
        t = theme.current or theme.resolve("Six")
        ic, col = KINDS[self.kind]
        col = col or t["accent"]
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        r = QRectF(self.rect())
        path = QPainterPath()
        path.addRect(r)
        bg = QLinearGradient(r.topLeft(), r.topRight())
        bg.setColorAt(0, QColor(theme.mix(t["panel"], col, 0.20))); bg.setColorAt(0.55, QColor(t["panel"]))
        p.fillRect(r, bg)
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
        super().__init__(96, 30, 10)
        self.start = 0.0
        self.timer = QTimer(self)
        self.timer.setInterval(500)
        self.timer.timeout.connect(self.update)

    def set_on(self, on: bool, started: float = 0.0, screen: int = 0, corner: str = "top-right", hidden=True):
        if not on:
            self.timer.stop()
            self.isVisible() and self.hide()
            return
        self.start = started
        if not self.isVisible() or hidden != self.hidden_capture:
            self.hidden_capture = hidden
            self.move(self.spot(screen, corner, H + 12))
            self.appear()
            self.timer.start()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect())
        p.fillRect(r, QColor(14, 14, 17))
        p.setPen(Qt.NoPen)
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
        super().__init__(1, 1, 0)
        self.hidden_capture, self.n = False, 0

    def tick(self, screen_index: int):
        screens = QGuiApplication.screens()
        g = screens[min(max(screen_index, 0), len(screens) - 1)].geometry()
        if not self.isVisible():
            self.move(g.right(), g.bottom())
            self.appear()
        self.n ^= 1
        self.repaint()

    def paintEvent(self, _):
        QPainter(self).fillRect(self.rect(), QColor(self.n * 3, self.n * 3, self.n * 3))
