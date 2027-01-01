"""Screenshots: whole display or a dragged area, saved as PNG and optionally copied to the clipboard."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QPoint, QRect, Qt, Signal
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QWidget

from . import core


def shots_dir(settings) -> Path:
    return Path(settings.get("screenshots_dir") or Path(settings["output_dir"]) / "Screenshots")


def save_shot(pm: QPixmap, settings) -> Path:
    d = shots_dir(settings)
    d.mkdir(parents=True, exist_ok=True)
    out = core.name_from_template(settings.get("name_template") or "{game} {date} {time}", ".png", d,
                                  core.foreground_title() or "Screenshot", "screenshot")
    if not pm.save(str(out), "PNG"):
        raise RuntimeError("Could not write the screenshot file.")
    if settings.get("shot_clipboard", True):
        QGuiApplication.clipboard().setPixmap(pm)
    return out


def grab_screen(index: int = 0) -> QPixmap:
    screens = QGuiApplication.screens()
    if not screens:
        raise RuntimeError("No display found.")
    return screens[min(max(index, 0), len(screens) - 1)].grabWindow(0)


class AreaPicker(QWidget):
    """Full-screen dimmed overlay; drag a rectangle. Esc or right-click cancels."""
    picked = Signal(QPixmap)
    cancelled = Signal()

    def __init__(self, shot: QPixmap, screen):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.shot, self.a, self.b = shot, None, None
        self.setGeometry(screen.geometry())
        self.setCursor(Qt.CrossCursor)
        self.setAttribute(Qt.WA_DeleteOnClose)

    def _rect(self):
        return QRect(self.a, self.b).normalized() if self.a and self.b else QRect()

    def paintEvent(self, _):
        p = QPainter(self)
        p.drawPixmap(self.rect(), self.shot)
        p.fillRect(self.rect(), QColor(0, 0, 0, 120))
        r = self._rect()
        if not r.isEmpty():
            p.drawPixmap(r, self.shot, QRect(int(r.x() * self.shot.width() / self.width()), int(r.y() * self.shot.height() / self.height()),
                                             int(r.width() * self.shot.width() / self.width()), int(r.height() * self.shot.height() / self.height())))
            p.setPen(QPen(QColor("#ffffff"), 2))
            p.drawRect(r)
            p.setPen(QColor("#ffffff"))
            p.drawText(r.x() + 4, max(r.y() - 6, 14), f"{r.width()} x {r.height()}")
        else:
            p.setPen(QColor("#ffffff"))
            p.drawText(self.rect().adjusted(0, 40, 0, 0), Qt.AlignHCenter | Qt.AlignTop, "Drag to choose an area. Esc cancels.")

    def mousePressEvent(self, e):
        if e.button() == Qt.RightButton:
            self.cancelled.emit()
            self.close()
            return
        self.a = self.b = e.position().toPoint()

    def mouseMoveEvent(self, e):
        if self.a:
            self.b = e.position().toPoint()
            self.update()

    def mouseReleaseEvent(self, e):
        r = self._rect()
        if r.width() < 6 or r.height() < 6:
            self.a = self.b = None
            self.update()
            return
        sx, sy = self.shot.width() / self.width(), self.shot.height() / self.height()
        crop = self.shot.copy(QRect(int(r.x() * sx), int(r.y() * sy), int(r.width() * sx), int(r.height() * sy)))
        self.picked.emit(crop)
        self.close()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            self.cancelled.emit()
            self.close()
