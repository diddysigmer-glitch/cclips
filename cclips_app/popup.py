"""The cclips logo that flashes in a screen corner when a clip is saved. Click-through, never takes focus."""
from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QPropertyAnimation, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPixmap
from PySide6.QtWidgets import QWidget

from . import core, theme

SIZE = 104
MARGIN = 26


class ClipPopup(QWidget):
    def __init__(self):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.WindowDoesNotAcceptFocus
                         | Qt.WindowTransparentForInput | Qt.NoDropShadowWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setFixedSize(SIZE, SIZE)
        art = core.asset("cclips.png")
        self.pm = QPixmap(str(art)).scaled(SIZE - 28, SIZE - 28, Qt.KeepAspectRatio, Qt.SmoothTransformation) if art.exists() else QPixmap()
        self.anim = QPropertyAnimation(self, b"windowOpacity", self)
        self.anim.setEasingCurve(QEasingCurve.OutCubic)
        self.hold = QTimer(self)
        self.hold.setSingleShot(True)
        self.hold.timeout.connect(self._fade_out)
        self.anim.finished.connect(self._after_anim)
        self._hiding = False
        self.setWindowOpacity(0.0)

    def flash(self, screen_index: int = 0, corner: str = "top-right", ms: int = 1000):
        screens = QGuiApplication.screens()
        sc = screens[min(max(screen_index, 0), len(screens) - 1)] if screens else QGuiApplication.primaryScreen()
        g = sc.geometry()
        x = g.left() + MARGIN if corner.endswith("left") else g.right() - SIZE - MARGIN + 1
        y = g.top() + MARGIN if corner.startswith("top") else g.bottom() - SIZE - MARGIN + 1
        self.move(x, y)
        self._hiding = False
        self.hold.stop()
        self.anim.stop()
        self.show()
        self.raise_()
        self.anim.setDuration(140)
        self.anim.setStartValue(self.windowOpacity())
        self.anim.setEndValue(1.0)
        self.anim.start()
        self.hold.start(max(int(ms), 300))

    def _fade_out(self):
        self._hiding = True
        self.anim.setDuration(260)
        self.anim.setStartValue(self.windowOpacity())
        self.anim.setEndValue(0.0)
        self.anim.start()

    def _after_anim(self):
        if self._hiding:
            self.hide()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        t = theme.current or theme.resolve("Midnight")
        r = QRectF(2, 2, SIZE - 4, SIZE - 4)
        p.setPen(QColor(t["accent"]))
        bg = QColor(t["panel"])
        bg.setAlpha(235)
        p.setBrush(bg)
        p.drawRoundedRect(r, 24, 24)
        if not self.pm.isNull():
            p.drawPixmap((SIZE - self.pm.width()) // 2, (SIZE - self.pm.height()) // 2, self.pm)
