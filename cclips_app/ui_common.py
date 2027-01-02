"""Shared UI pieces: app context, background tasks, toast, refresh button, timeline widget."""
from __future__ import annotations

import math
import threading
import time

from PySide6.QtCore import (QEasingCurve, QEvent, QObject, QPointF, QPropertyAnimation, QRect, QRectF, QSize, Qt, QThread,
                            QTimer, QVariantAnimation, Signal)
from PySide6.QtGui import QColor, QFontMetrics, QIcon, QPainter, QPainterPath, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import (QAbstractItemView, QAbstractScrollArea, QApplication, QButtonGroup, QCheckBox, QComboBox, QFrame,
                               QGraphicsOpacityEffect, QHBoxLayout, QLabel, QPushButton, QScrollArea, QSizePolicy,
                               QSlider, QToolButton, QVBoxLayout, QWidget)

from . import icons, theme
from .core import Settings, Tools, asset, fmt_time
from .export import Cancelled


# --------------------------------------------------------------------------- tasks
class Task(QThread):
    done = Signal(object, object)
    failed = Signal(object, str)
    partial = Signal(object, object)

    def __init__(self, fn, cb_done=None, cb_fail=None, cb_partial=None):
        super().__init__()
        self.fn, self.cb_done, self.cb_fail, self.cb_partial = fn, cb_done, cb_fail, cb_partial
        self.cancel = threading.Event()

    def run(self):
        try:
            res = self.fn(lambda o: self.partial.emit(self, o), self.cancel)
        except Cancelled:
            self.failed.emit(self, "Cancelled")
        except Exception as e:  # noqa: BLE001 - surfaced to the UI
            self.failed.emit(self, str(e) or e.__class__.__name__)
        else:
            self.done.emit(self, res)


class Ctx(QObject):
    """Shared state + signals for all pages."""
    clipsChanged = Signal()
    issuesChanged = Signal()
    eventsChanged = Signal()
    themeChanged = Signal()
    settingsChanged = Signal()
    toastRequested = Signal(str)
    gotoPage = Signal(str)
    editClip = Signal(str)
    watchClip = Signal(str)
    releaseFiles = Signal(list)       # about to delete/replace these files: stop using them
    shareClip = Signal(str)
    convert = Signal(str, list)       # "gif" | "mp3", files
    clipSaved = Signal(str)
    overlayChanged = Signal(bool)
    action = Signal(str)              # home tiles / shortcuts -> main window
    openProject = Signal(str)
    projectsChanged = Signal()

    def __init__(self, settings: Settings, tools: Tools | None):
        super().__init__()
        self.settings, self.tools = settings, tools
        self.issues: list = []           # fixer.Issue
        self.events: list[dict] = []     # runtime log
        self._tasks: set = set()
        self.buffer = None               # recorder.ReplayBuffer
        from .inputs import InputHub
        self.hub = InputHub()            # keys, mouse and controller for the clip overlay
        from .jobs import JobQueue       # late import: jobs needs core only, but keeps Ctx importable in tests
        self.jobs = JobQueue(self)

    def run(self, fn, done=None, failed=None, partial=None) -> Task:
        t = Task(fn, done, failed, partial)
        t.done.connect(self._on_done)
        t.failed.connect(self._on_failed)
        t.partial.connect(self._on_partial)
        t.finished.connect(lambda t=t: self._tasks.discard(t))
        self._tasks.add(t)
        t.start()
        return t

    def _on_done(self, t, res):
        if t.cb_done:
            t.cb_done(res)

    def _on_failed(self, t, msg):
        if t.cb_fail:
            t.cb_fail(msg)
        else:
            self.log("Task", msg)

    def _on_partial(self, t, obj):
        if t.cb_partial:
            t.cb_partial(obj)

    def log(self, source: str, message: str, level: str = "error", path: str = ""):
        self.events.insert(0, dict(time=time.strftime("%H:%M:%S"), source=source, message=message,
                                   level=level, path=path))
        del self.events[300:]
        self.eventsChanged.emit()

    def toast(self, text: str):
        self.toastRequested.emit(text)

    def open_issue_count(self) -> int:
        return len([i for i in self.issues if i.severity != "info"]) + len([e for e in self.events[:50] if e["level"] == "error" and e.get("new", True)])


# --------------------------------------------------------------------------- helpers
class IconButton(QPushButton):
    """A small button with an icon that follows the theme. The name shows as a tooltip, and next to the icon if `label` is given."""

    def __init__(self, icon: str, tip: str, cb=None, label: str = "", kind: str = "tool", size: int = 18):
        super().__init__(label)
        self.icon_name, self._kind, self._px = icon, kind, size
        self.setProperty("kind", kind)
        self.setToolTip(tip)
        self.setIconSize(QSize(size, size))
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.NoFocus)                 # so keyboard shortcuts keep going to the timeline
        cb and self.clicked.connect(lambda *_: cb())
        self.retheme()

    def set_icon(self, name: str):
        if name != self.icon_name:
            self.icon_name = name
            self.retheme()

    def retheme(self):
        t = theme.current
        if t:
            col = t["on_accent"] if self._kind in ("round", "primary") else t["bad"] if self._kind == "tool_bad" else t["text"]
            ic = icons.icon(self.icon_name, col, size=self._px)
            ic.addPixmap(icons.pixmap(self.icon_name, t["faint"], self._px), QIcon.Disabled)
            self.setIcon(ic)


def button(text, kind=None, cb=None, tip=None) -> QPushButton:
    b = QPushButton(text)
    b.setMinimumWidth(b.fontMetrics().horizontalAdvance(text) + 42)     # never shrink below the label
    if kind:
        b.setProperty("kind", kind)
    if cb:
        b.clicked.connect(cb)
    if tip:
        b.setToolTip(tip)
    b.setCursor(Qt.PointingHandCursor)
    return b


def rounded(pm: QPixmap, w: int, h: int, r: int = 12, badge: str = "", tag: str = "", size: str = "") -> QPixmap:
    """Picture cropped to fill w x h with round corners, plus an optional length badge (bottom right) and tag (top left)."""
    k = 2
    out = QPixmap(w * k, h * k)
    out.fill(Qt.transparent)
    p = QPainter(out)
    p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
    p.scale(k, k)
    path = QPainterPath()
    path.addRoundedRect(QRectF(0, 0, w, h), r, r)
    p.setClipPath(path)
    t = theme.current
    p.fillRect(QRectF(0, 0, w, h), QColor(t["panel2"] if pm.isNull() else "#000000"))
    if pm.isNull():
        p.drawPixmap(int(w / 2 - 14), int(h / 2 - 14), icons.pixmap("clips", t["faint"], 28))
    else:
        s = pm.scaled(w * k, h * k, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
        p.drawPixmap(QRectF(0, 0, w, h), s, QRectF((s.width() - w * k) / 2, (s.height() - h * k) / 2, w * k, h * k))
    f = p.font()
    f.setPixelSize(11)
    f.setBold(True)
    p.setFont(f)
    for text, right, top, col in ((badge, True, False, QColor(0, 0, 0, 185)), (size, False, False, QColor(0, 0, 0, 185)), (tag, False, True, QColor("#e5283c"))):
        if text:
            bw = p.fontMetrics().horizontalAdvance(text) + 12
            b = QRectF(w - bw - 7 if right else 7, 7 if top else h - 26, bw, 19)
            p.setPen(Qt.NoPen)
            p.setBrush(col)
            p.drawRoundedRect(b, 6, 6)
            p.setPen(QColor("#ffffff"))
            p.drawText(b, Qt.AlignCenter, text)
    p.end()
    out.setDevicePixelRatio(k)
    return out


def muted(text: str, wrap=True) -> QLabel:
    l = QLabel(text)
    l.setProperty("muted", True)
    l.setWordWrap(wrap)
    return l


class Empty(QWidget):
    """Shown where a list would be: the mascot, a headline and what to do next."""

    def __init__(self, title: str, text: str):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setSpacing(6)
        lay.addStretch(2)
        pic = QLabel()
        f = asset("mascot_head.png")
        f.exists() and pic.setPixmap(rounded(QPixmap(str(f)), 132, 132, 66))
        t = QLabel(title)
        t.setStyleSheet("font-size:18px; font-weight:700;")
        for w in (pic, t, muted(text)):
            w.setAlignment(Qt.AlignCenter)
            lay.addWidget(w)
            w is pic and lay.addSpacing(8)
        lay.addStretch(3)


def h2(text: str) -> QLabel:
    l = QLabel(text)
    l.setObjectName("h2")
    return l


def card(title: str | None = None) -> tuple[QFrame, QVBoxLayout]:
    f = QFrame()
    f.setObjectName("card")
    lay = QVBoxLayout(f)
    lay.setContentsMargins(18, 16, 18, 16)
    lay.setSpacing(10)
    if title:
        lay.addWidget(h2(title))
    return f, lay


class Seg(QFrame):
    """Segmented pill control: options are (label, value) pairs; one is always selected."""
    changed = Signal(object)

    def __init__(self, options, value=None):
        super().__init__()
        self.setObjectName("seg")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(3, 3, 3, 3)
        lay.setSpacing(2)
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.btns = {}
        for label, val in options:
            b = QPushButton(label)
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            self.group.addButton(b)
            lay.addWidget(b)
            self.btns[val] = b
            b.clicked.connect(lambda _=False, v=val: self.changed.emit(v))
        self.set(value if value in self.btns else next(iter(self.btns)))

    def set(self, v):
        if v in self.btns:
            self.btns[v].setChecked(True)

    def value(self):
        return next((v for v, b in self.btns.items() if b.isChecked()), None)

    def set_enabled_values(self, values):
        for v, b in self.btns.items():
            b.setEnabled(v in values)


class Tile(QFrame):
    """Clickable action tile with a title and a one-line hint."""
    clicked = Signal()

    def __init__(self, title: str, hint: str, cb=None, icon: str = ""):
        super().__init__()
        self.setObjectName("tile")
        self.setCursor(Qt.PointingHandCursor)
        self.icon = icon
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(2)
        self.ic = QLabel()
        if icon:
            lay.addWidget(self.ic)
            lay.addSpacing(6)
        self.t = QLabel(title)
        self.t.setStyleSheet("font-weight:700; font-size:14px;")
        self.h = QLabel(hint)
        self.h.setProperty("muted", True)
        lay.addWidget(self.t)
        lay.addWidget(self.h)
        self.setMinimumHeight(66)
        if cb:
            self.clicked.connect(cb)

    def set_text(self, title=None, hint=None):
        title is not None and self.t.setText(title)
        hint is not None and self.h.setText(hint)

    def retheme(self):
        self.icon and self.ic.setPixmap(icons.pixmap(self.icon, theme.current["accent"], 24))

    def set_off(self, off: bool):
        self.setProperty("off", off)
        self.setCursor(Qt.ArrowCursor if off else Qt.PointingHandCursor)
        self.t.setEnabled(not off)
        self.style().unpolish(self)
        self.style().polish(self)

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton and not self.property("off") and self.rect().contains(e.position().toPoint()):
            self.clicked.emit()


class Toast(QLabel):
    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setObjectName("toast")
        self.hide()
        self._t = QTimer(self)
        self._t.setSingleShot(True)
        self._t.timeout.connect(self.hide)

    def show_msg(self, text: str, ms: int = 3400):
        self.setText(text)
        self.adjustSize()
        self.reposition()
        self.show()
        self.raise_()
        self._t.start(ms)

    def reposition(self):
        p = self.parentWidget()
        if p:
            self.move((p.width() - self.width()) // 2, p.height() - self.height() - 28)


class RefreshButton(QToolButton):
    """Circular refresh icon. Green when an update is available, spins while checking."""

    def __init__(self):
        super().__init__()
        self.setFixedSize(36, 36)
        self.setCursor(Qt.PointingHandCursor)
        self.state, self.angle = "idle", 0.0
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._spin)

    def set_state(self, s: str):
        self.state = s
        if s == "checking":
            self._timer.start(25)
        else:
            self._timer.stop()
            self.angle = 0
        self.update()

    def _spin(self):
        self.angle = (self.angle + 14) % 360
        self.update()

    def paintEvent(self, _):
        t = theme.current
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(1.5, 1.5, self.width() - 3, self.height() - 3)
        hover = self.underMouse()
        if self.state == "update":
            bg, fg, ring = QColor(theme.GOOD), QColor("#08160d"), QColor(theme.GOOD)
        else:
            bg = QColor(t["panel2"])
            fg = QColor(theme.GOOD if self.state == "current" else t["text"])
            ring = QColor(t["accent"] if hover or self.state == "checking" else t["border"])
        p.setPen(QPen(ring, 1.4))
        p.setBrush(bg)
        p.drawEllipse(r)
        c = r.center()
        p.translate(c)
        p.rotate(self.angle)
        rad = self.width() * 0.25
        p.setPen(QPen(fg, 2.2, Qt.SolidLine, Qt.RoundCap))
        p.setBrush(Qt.NoBrush)
        start, span = 40, 280
        p.drawArc(QRectF(-rad, -rad, 2 * rad, 2 * rad), start * 16, span * 16)
        th = math.radians(start + span)
        px, py = rad * math.cos(th), -rad * math.sin(th)
        tx, ty = -math.sin(th), -math.cos(th)         # tangent (direction of travel)
        nx, ny = math.cos(th), -math.sin(th)          # normal
        a = 4.6
        poly = QPolygonF([QPointF(px + tx * a * 1.2, py + ty * a * 1.2),
                          QPointF(px + nx * a, py + ny * a), QPointF(px - nx * a, py - ny * a)])
        p.setBrush(fg)
        p.setPen(Qt.NoPen)
        p.drawPolygon(poly)

    def enterEvent(self, e):
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self.update()
        super().leaveEvent(e)


# --------------------------------------------------------------------------- switch, slider field, smooth scroll
class Switch(QCheckBox):
    """Light-switch toggle (slides left/right). Same API as QCheckBox; the label, if any, sits to the right and wraps."""
    TW, TH = 42, 24

    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self._pos = 1.0 if self.isChecked() else 0.0
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(150)
        self._anim.setEasingCurve(QEasingCurve.OutCubic)
        self._anim.valueChanged.connect(self._set_pos)
        self.toggled.connect(self._animate)
        self.setCursor(Qt.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self.setFocusPolicy(Qt.TabFocus)

    def _set_pos(self, v):
        self._pos = float(v)
        self.update()

    def _animate(self, on):
        target = 1.0 if on else 0.0
        if not self.isVisible():
            self._set_pos(target)
            return
        self._anim.stop()
        self._anim.setStartValue(self._pos)
        self._anim.setEndValue(target)
        self._anim.start()

    def setChecked(self, on):
        super().setChecked(on)
        if not self._anim.state() == QVariantAnimation.Running:
            self._set_pos(1.0 if self.isChecked() else 0.0)

    def _avail(self, w):
        return max(w - self.TW - 12, 40)

    def sizeHint(self):
        if not self.text():
            return QSize(self.TW + 2, self.TH + 4)
        fm = QFontMetrics(self.font())
        tw = min(fm.horizontalAdvance(self.text()) + 4, 520)
        r = fm.boundingRect(0, 0, tw, 10000, Qt.TextWordWrap, self.text())
        return QSize(self.TW + 12 + tw, max(self.TH + 4, r.height() + 6))

    def minimumSizeHint(self):
        return QSize(self.TW + 2 + (120 if self.text() else 0), self.TH + 4)

    def hasHeightForWidth(self):
        return bool(self.text())

    def heightForWidth(self, w):
        fm = QFontMetrics(self.font())
        r = fm.boundingRect(0, 0, self._avail(w), 10000, Qt.TextWordWrap, self.text())
        return max(self.TH + 4, r.height() + 6)

    def hitButton(self, pos):
        return self.rect().contains(pos)

    def paintEvent(self, _):
        t = theme.current
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        on_en = self.isEnabled()
        p.setOpacity(1.0 if on_en else 0.45)
        y0 = (self.height() - self.TH) / 2 if not self.text() else 2
        track = QRectF(1, y0, self.TW, self.TH)
        col = QColor(theme.mix(t["border"], t["accent"], self._pos))
        if not self.text() or True:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(theme.mix(t["panel2"], t["accent"], self._pos)))
            p.drawRoundedRect(track, self.TH / 2, self.TH / 2)
            p.setPen(QPen(col, 1.2))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(track.adjusted(0.6, 0.6, -0.6, -0.6), self.TH / 2, self.TH / 2)
        d = self.TH - 8
        x = track.left() + 4 + (self.TW - 8 - d) * self._pos
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 50))
        p.drawEllipse(QRectF(x, y0 + 4.8, d, d))
        p.setBrush(QColor("#ffffff") if self._pos > 0.5 else QColor(theme.mix(t["muted"], "#ffffff", 0.45)))
        p.drawEllipse(QRectF(x, y0 + 4, d, d))
        if self.hasFocus():
            p.setPen(QPen(QColor(t["accent"]), 1.5))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(track.adjusted(-2, -2, 2, 2), self.TH / 2 + 2, self.TH / 2 + 2)
        if self.text():
            p.setPen(QColor(t["text"] if on_en else t["muted"]))
            area = QRect(self.TW + 12, 0, self.width() - self.TW - 12, self.height())
            p.drawText(area, int(Qt.AlignVCenter | Qt.AlignLeft | Qt.TextWordWrap), self.text())


class Slider(QSlider):
    """Horizontal slider you can click or grab anywhere: the handle jumps to the mouse and follows it."""
    jumped = Signal(int)
    R = 8.0             # handle radius

    def __init__(self, orientation=Qt.Horizontal, parent=None):
        super().__init__(Qt.Horizontal, parent)
        self.setMinimumHeight(26)
        self.setCursor(Qt.PointingHandCursor)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WA_Hover)

    def _at(self, x: float) -> int:
        span = max(self.width() - 2 * self.R - 2, 1.0)
        f = min(max((x - self.R - 1) / span, 0.0), 1.0)
        return int(round(self.minimum() + f * (self.maximum() - self.minimum())))

    def _go(self, e):
        v = self._at(e.position().x())
        self.setValue(v)
        self.jumped.emit(v)
        e.accept()

    def mousePressEvent(self, e):
        if e.button() != Qt.LeftButton:
            e.ignore()
            return
        self.setSliderDown(True)
        self._go(e)

    def mouseMoveEvent(self, e):
        if self.isSliderDown() and e.buttons() & Qt.LeftButton:
            self._go(e)

    def mouseReleaseEvent(self, e):
        if self.isSliderDown():
            self.setSliderDown(False)
            self.update()
            e.accept()

    def paintEvent(self, _):
        t = theme.current
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        on, cy, r = self.isEnabled(), self.height() / 2, self.R
        n = max(self.maximum() - self.minimum(), 1)
        x = r + 1 + (self.value() - self.minimum()) / n * (self.width() - 2 * r - 2)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(t["border"] if on else t["panel2"]))
        p.drawRoundedRect(QRectF(1, cy - 2.5, self.width() - 2, 5), 2.5, 2.5)
        col = QColor(t["accent"] if on else t["faint"])
        p.setBrush(col)
        p.drawRoundedRect(QRectF(1, cy - 2.5, max(x - 1, 5), 5), 2.5, 2.5)
        if on and (self.underMouse() or self.isSliderDown() or self.hasFocus()):
            halo = QColor(col)
            halo.setAlpha(55)
            p.setBrush(halo)
            p.drawEllipse(QPointF(x, cy), r + 4, r + 4)
        p.setBrush(QColor("#ffffff") if on else QColor(t["muted"]))
        p.drawEllipse(QPointF(x, cy), r, r)
        p.setBrush(col)
        p.drawEllipse(QPointF(x, cy), 3.2, 3.2)


class SliderField(QWidget):
    """Slider with a value box on the right. Replaces number spin boxes: you drag, you never type."""
    valueChanged = Signal(object)

    def __init__(self, lo=0, hi=100, value=None, step=1, suffix="", decimals=0, width=230, zero_text="", fmt=None, parent=None, curve=1.0):
        super().__init__(parent)
        self._fmt, self._curve = fmt, curve       # curve > 1: finer control at the low end of a big range
        self._lo, self._hi, self._step, self._suffix, self._dec, self._zero = lo, hi, step, suffix, decimals, zero_text
        self._v = lo if value is None else value
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        self.slider = Slider()
        tame(self.slider)
        if width:
            self.slider.setFixedWidth(width)
        else:
            self.slider.setMinimumWidth(120)
        self.box = QLabel()
        self.box.setObjectName("valbox")
        self.box.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.slider, 1 if not width else 0)
        lay.addWidget(self.box)
        self.slider.valueChanged.connect(self._moved)
        self._sync()

    # --- QSpinBox-compatible API
    def setRange(self, lo, hi):
        self._lo, self._hi = lo, hi
        self._v = min(max(self._v, lo), hi)
        self._sync()

    def setSuffix(self, s):
        self._suffix = s
        self._sync()

    def setDecimals(self, d):
        self._dec = d
        self._sync()

    def setSingleStep(self, st):
        self._step = st
        self._sync()

    def setSpecialValueText(self, t):
        self._zero = t
        self._sync()

    def value(self):
        return round(self._v, self._dec) if self._dec else int(round(self._v))

    def setValue(self, v):
        v = min(max(float(v), self._lo), self._hi)
        v = self._lo + round((v - self._lo) / self._step) * self._step
        changed = abs(v - self._v) > 1e-9
        self._v = v
        self._sync()
        if changed:
            self.valueChanged.emit(self.value())

    def setEnabled(self, on):
        super().setEnabled(on)

    # --- internals
    def _text(self, v):
        if self._fmt:
            return self._fmt(v)
        if self._zero and abs(v - self._lo) < 1e-9 and self._lo == 0:
            return self._zero
        return (f"{v:.{self._dec}f}" if self._dec else f"{int(round(v))}") + self._suffix

    def _sync(self):
        n = max(int(round((self._hi - self._lo) / self._step)), 1)
        pos = (self._v - self._lo) / self._step
        if self._curve != 1:
            n, pos = 1000, 1000 * max((self._v - self._lo) / max(self._hi - self._lo, 1e-9), 0.0) ** (1 / self._curve)
        self.slider.blockSignals(True)
        self.slider.setRange(0, n)
        self.slider.setPageStep(max(n // 10, 1))
        self.slider.setValue(int(round(pos)))
        self.slider.blockSignals(False)
        fm = QFontMetrics(self.font())
        wmax = max(fm.horizontalAdvance(self._text(x)) for x in (self._lo, self._hi, self._lo + (self._hi - self._lo) * 0.5))
        self.box.setFixedWidth(max(wmax + 26, 56))
        self.box.setText(self._text(self._v))

    def _moved(self, i):
        v = self._lo + i * self._step
        if self._curve != 1:
            v = self._lo + round((self._hi - self._lo) * (i / 1000) ** self._curve / self._step) * self._step
        v = min(v, self._hi)
        if abs(v - self._v) > 1e-9:
            self._v = v
            self.box.setText(self._text(v))
            self.valueChanged.emit(self.value())


class ScrollRouter(QObject):
    """Decides what the mouse wheel does, for the whole app.
    - It never changes a slider, drop-down or number: the page scrolls instead, even right after you clicked one.
    - It scrolls the list or page under the mouse. When that one is at its end, the page around it carries on, so nothing gets stuck.
    - Movement is eased, and adds up when you spin fast."""

    def __init__(self, app):
        super().__init__(app)
        self.bar, self.pos, self.goal, self.sent, self.t = None, 0.0, 0.0, 0, 0.0
        self.timer = QTimer(self)
        self.timer.setInterval(8)
        self.timer.timeout.connect(self._glide)
        app.installEventFilter(self)

    def eventFilter(self, obj, e):
        if e.type() != QEvent.Wheel or not isinstance(obj, QWidget) or isinstance(obj, Timeline):
            return False
        w = obj
        while w is not None:                       # an open drop-down list, or something that handles the wheel itself
            if isinstance(w, Timeline) or w.windowType() == Qt.Popup:
                return False
            w = None if w.isWindow() else w.parentWidget()
        if e.modifiers() & (Qt.ControlModifier | Qt.ShiftModifier | Qt.AltModifier):
            return isinstance(obj, (QSlider, QComboBox))
        px = e.pixelDelta().y()
        dy = float(px or e.angleDelta().y() * 0.9)
        if not dy:
            return True
        bar = self._find(obj, dy)
        if bar is not None:
            self._push(bar, -dy, bool(px))
        e.accept()
        return True                                # nothing else may react to the wheel

    def _find(self, w, dy):
        """The innermost scrollable thing under the mouse that still has room in this direction."""
        while w is not None:
            if isinstance(w, QAbstractScrollArea):
                b = w.verticalScrollBar()
                at = self.goal if b is self.bar and self.timer.isActive() else b.value()
                if b.maximum() > b.minimum() and (at > b.minimum() + 0.5 if dy > 0 else at < b.maximum() - 0.5):
                    return b
            w = None if w.isWindow() else w.parentWidget()
        return None

    def _push(self, bar, by, direct):
        if bar is not self.bar or not self.timer.isActive() or bar.value() != self.sent:      # new target, or someone moved the bar
            self.bar, self.pos, self.goal, self.sent = bar, float(bar.value()), float(bar.value()), bar.value()
        self.goal = min(max(self.goal + by, bar.minimum()), bar.maximum())
        if direct:                                 # touchpads are smooth already
            self.timer.stop()
            self.pos = self.goal
            bar.setValue(round(self.goal))
            return
        self.t = time.perf_counter()
        self.timer.start()

    def _glide(self):
        try:
            b = self.bar
            if b.value() != self.sent or b.isSliderDown():       # the scrollbar was dragged or the page moved: let go
                self.timer.stop()
                return
            now = time.perf_counter()
            self.goal = min(max(self.goal, b.minimum()), b.maximum())
            self.pos += (self.goal - self.pos) * (1 - math.exp(-(now - self.t) / 0.055))
            self.t = now
            if abs(self.goal - self.pos) < 0.6:
                self.pos = self.goal
                self.timer.stop()
            b.setValue(round(self.pos))
            self.sent = b.value()
        except RuntimeError:                       # the page is gone
            self.timer.stop()


_ROUTER = None


def smooth(area: QAbstractScrollArea):
    global _ROUTER
    if _ROUTER is None:
        _ROUTER = ScrollRouter(QApplication.instance())
    if hasattr(area, "setVerticalScrollMode"):
        area.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
    area.verticalScrollBar().setSingleStep(20)
    return area


class SmoothScrollArea(QScrollArea):
    def __init__(self, *a):
        super().__init__(*a)
        self.setFrameShape(QFrame.NoFrame)
        smooth(self)
        self._minw = 0

    def fit_width(self, least: int):
        """A side panel that is always wide enough for its content, whatever the font or display scaling."""
        self._minw = least
        self.setFixedWidth(least)

    def _fit(self):
        if self._minw and self.widget():
            need = max(self._minw, self.widget().minimumSizeHint().width() + 14)
            need != self.width() and self.setFixedWidth(min(need, 620))

    def event(self, e):
        r = super().event(e)
        if e.type() in (QEvent.Show, QEvent.LayoutRequest, QEvent.StyleChange):
            self._fit()
        return r


def fit_combo(cb: QComboBox, maxw: int = 440):
    """Size a combo box to its longest entry (up to maxw) and make the popup wide enough, so nothing is cut off."""
    fm = QFontMetrics(cb.font())
    longest = max([fm.horizontalAdvance(cb.itemText(i)) for i in range(cb.count())] + [fm.horizontalAdvance(cb.currentText()), 60])
    cb.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
    cb.setMinimumContentsLength(1)
    cb.setMinimumWidth(min(longest + 76, maxw + 20))
    cb.view().setMinimumWidth(longest + 60)
    cb.setToolTip(cb.currentText())


def polish(root: QWidget):
    """Final pass over a page: every combo fitted to its text, wheel guard friendly."""
    for sl in root.findChildren(QSlider):
        tame(sl)
    for cb in root.findChildren(QComboBox):
        tame(cb)
        fit_combo(cb)
        try:
            cb.currentTextChanged.disconnect(cb._tip)
        except Exception:  # noqa: BLE001
            pass
        cb._tip = lambda t, cb=cb: cb.setToolTip(t)
        cb.currentTextChanged.connect(cb._tip)


def tame(w: QWidget):
    """Keyboard focus for sliders and drop-downs; what the wheel does is decided by ScrollRouter."""
    if isinstance(w, (QComboBox, QSlider)):
        w.setFocusPolicy(Qt.StrongFocus)
    if isinstance(w, QComboBox):
        smooth(w.view())


def fade_in(w: QWidget, ms: int = 170):
    """Short opacity fade. The effect is removed afterwards so it costs nothing while the page is in use."""
    eff = QGraphicsOpacityEffect(w)
    eff.setOpacity(0.0)
    w.setGraphicsEffect(eff)
    a = QPropertyAnimation(eff, b"opacity", w)
    a.setDuration(ms)
    a.setStartValue(0.0)
    a.setEndValue(1.0)
    a.setEasingCurve(QEasingCurve.OutCubic)
    a.finished.connect(lambda: w.setGraphicsEffect(None))
    a.start(QPropertyAnimation.DeleteWhenStopped)
    w._fade = a


# --------------------------------------------------------------------------- timeline
def _fmt_tick(t, ms=False):
    return fmt_time(t, ms=ms)


class Timeline(QWidget):
    """Lane timeline: a ruler, a video lane with a filmstrip and the kept segments, and one waveform lane per audio track.
    Drag segment edges in the video lane to trim, click to seek, wheel to zoom, Shift+wheel to pan."""
    seek = Signal(float)
    edited = Signal()
    selected = Signal(int)
    muteToggled = Signal(int)
    viewChanged = Signal()
    M = 12
    HW = 140            # lane header width
    RULER = 26
    VH = 54             # video lane height
    AH = 40             # audio lane height
    GAP = 6
    MIN = 0.05

    def __init__(self):
        super().__init__()
        self.setMouseTracking(True)
        self.dur, self.segs, self.sel, self.pos = 0.0, [], -1, 0.0
        self.sel_lane = -1                 # -1 = video lane, 0.. = audio lane holding the selection (index in `sel`)
        self.markers: list = []
        self.v0, self.v1 = 0.0, 1.0
        self.tracks: list[dict] = []       # name, on, peaks(list[float]|None), segs (kept audio blocks)
        self.strip = None                  # QPixmap filmstrip of the whole clip
        self._drag = self._cand = None
        self._press_x, self._scrub = 0.0, False
        self._fit_height()

    def _fit_height(self):
        self.setMinimumHeight(self.RULER + self.VH + len(self.tracks) * (self.AH + self.GAP) + self.GAP + 14)

    # --- model
    def set_tracks(self, tracks):
        self.tracks = [dict(name=n, on=on, peaks=None, segs=[[0.0, self.dur]] if self.dur > 0 else []) for n, on in tracks]
        self.sel_lane = -1
        self._fit_height()
        self.update()

    def set_peaks(self, i, peaks):
        if 0 <= i < len(self.tracks):
            self.tracks[i]["peaks"] = peaks
            self.update()

    def set_track_on(self, i, on):
        if 0 <= i < len(self.tracks) and self.tracks[i]["on"] != on:
            self.tracks[i]["on"] = on
            self.update()

    def set_strip(self, pm):
        self.strip = pm
        self.update()

    def set_duration(self, d: float):
        self.dur = d
        self.markers = []
        self.segs = [[0.0, d]] if d > 0 else []
        self.sel, self.sel_lane = (0 if d > 0 else -1), -1
        for tr in self.tracks:
            tr["segs"] = [[0.0, d]] if d > 0 else []
        self.v0, self.v1 = 0.0, max(d, 0.001)
        self.strip = None
        self.update()
        self.viewChanged.emit()

    def fit(self):
        self.v0, self.v1 = 0.0, max(self.dur, 0.001)
        self.update()
        self.viewChanged.emit()

    def set_view(self, v0, span):
        span = min(max(span, min(0.5, self.dur or 0.5)), max(self.dur, 0.001))
        self.v0 = min(max(v0, 0.0), max(self.dur - span, 0.0))
        self.v1 = self.v0 + span
        self.update()

    def _x0(self):
        return self.HW + self.M

    def t2x(self, t):
        return self._x0() + (t - self.v0) / (self.v1 - self.v0) * (self.width() - self._x0() - self.M)

    def x2t(self, x):
        return self.v0 + (x - self._x0()) / (self.width() - self._x0() - self.M) * (self.v1 - self.v0)

    def _clamp(self, t):
        return min(max(t, 0.0), self.dur)

    def kept(self):
        return sum(b - a for a, b in self.segs)

    def lane_segs(self, lane):
        return self.segs if lane < 0 else self.tracks[lane]["segs"]

    def sel_video(self):
        return self.sel if self.sel_lane < 0 else -1

    def _lane_y(self, i):
        """i = -1 video lane, 0.. audio lanes -> (top, height)."""
        if i < 0:
            return self.RULER, self.VH
        return self.RULER + self.VH + self.GAP + i * (self.AH + self.GAP), self.AH

    def _mute_rect(self, i):
        top, h = self._lane_y(i)
        return QRectF(self.HW - 28, top + h / 2 - 9, 18, 18)

    # --- paint
    def paintEvent(self, _):
        t = theme.current
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor(t["panel"]))
        W, H = self.width(), self.height()
        x_l, x_r = self._x0(), W - self.M
        span = max(self.v1 - self.v0, 1e-6)
        pxs = (x_r - x_l) / span
        f = p.font(); f.setPixelSize(11); p.setFont(f)
        # lane backgrounds + headers
        for i in range(-1, len(self.tracks)):
            top, h = self._lane_y(i)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(t["bg"]))
            p.drawRoundedRect(QRectF(6, top, W - 12, h), 9, 9)
            p.setBrush(QColor(t["panel2"]))
            p.drawRoundedRect(QRectF(6, top, self.HW - 6, h), 9, 9)
            p.setPen(QColor(t["text"]))
            f2 = p.font(); f2.setBold(True); p.setFont(f2)
            if i < 0:
                p.drawText(QRectF(16, top, self.HW - 22, h), Qt.AlignVCenter | Qt.AlignLeft, "V1  Video")
            else:
                name = self.tracks[i]["name"]
                fm = p.fontMetrics()
                p.drawText(QRectF(16, top, self.HW - 50, h), Qt.AlignVCenter | Qt.AlignLeft,
                           fm.elidedText(f"A{i + 1}  {name}", Qt.ElideRight, int(self.HW - 50)))
                r = self._mute_rect(i)
                on = self.tracks[i]["on"]
                p.setPen(QPen(QColor(t["accent"] if on else t["muted"]), 1.4))
                p.setBrush(QColor(t["accent_dim"]) if on else Qt.NoBrush)
                p.drawRoundedRect(r, 5, 5)
                p.setPen(QPen(QColor(t["accent"] if on else t["muted"]), 1.8, Qt.SolidLine, Qt.RoundCap))
                c = r.center()
                if on:       # speaker
                    p.drawLine(QPointF(c.x() - 3, c.y() - 2), QPointF(c.x() - 3, c.y() + 2))
                    p.drawLine(QPointF(c.x() - 3, c.y() - 2), QPointF(c.x() + 1, c.y() - 4))
                    p.drawLine(QPointF(c.x() - 3, c.y() + 2), QPointF(c.x() + 1, c.y() + 4))
                    p.drawLine(QPointF(c.x() + 1, c.y() - 4), QPointF(c.x() + 1, c.y() + 4))
                else:        # muted: slash
                    p.drawLine(QPointF(c.x() - 4, c.y() + 4), QPointF(c.x() + 4, c.y() - 4))
            f2.setBold(False); p.setFont(f2)
        # ruler
        step = next((s for s in (0.1, 0.25, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 1800, 3600) if s * pxs >= 70), 3600)
        p.setPen(QColor(t["muted"]))
        k = math.ceil(self.v0 / step)
        while k * step <= self.v1:
            x = self.t2x(k * step)
            p.drawLine(QPointF(x, self.RULER - 7), QPointF(x, self.RULER - 2))
            p.drawText(QPointF(x + 4, self.RULER - 10), _fmt_tick(k * step, ms=step < 1))
            k += 1
        if self.dur <= 0:
            return
        p.save()
        p.setClipRect(QRectF(x_l - 1, 0, x_r - x_l + 2, H))
        # video lane: filmstrip under the kept segments
        vt, vh = self._lane_y(-1)
        for i, (a, b) in enumerate(self.segs):
            r = QRectF(self.t2x(a) + 1.5, vt + 3, max(self.t2x(b) - self.t2x(a) - 3, 2), vh - 6)      # the gap makes a split easy to see
            sel = i == self.sel and self.sel_lane < 0
            if self.strip is not None and not self.strip.isNull():
                p.save()
                path = __import__("PySide6.QtGui", fromlist=["QPainterPath"]).QPainterPath()
                path.addRoundedRect(r, 7, 7)
                p.setClipPath(path, Qt.IntersectClip)
                X0, X1 = self.t2x(0), self.t2x(self.dur)
                p.drawPixmap(QRectF(X0, vt + 3, X1 - X0, vh - 6), self.strip, QRectF(self.strip.rect()))
                p.fillRect(r, QColor(0, 0, 0, 70 if sel else 140))
                p.restore()
            else:
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(t["accent_dim"]))
                p.drawRoundedRect(r, 7, 7)
            p.setPen(QPen(QColor(t["accent"]), 2.2 if sel else 1.2))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(r, 7, 7)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(t["accent"]))
            for ex in (r.left() + 2, r.right() - 6):
                p.drawRoundedRect(QRectF(ex, vt + vh * 0.3, 4, vh * 0.4), 2, 2)
            if r.width() > 70:
                p.setPen(QColor("#ffffff"))
                p.drawText(r.adjusted(14, 0, -14, 0), Qt.AlignVCenter | Qt.AlignLeft, f"{i + 1}  {fmt_time(b - a, ms=True)}")
        # audio lanes: waveform inside the kept segments
        for li, tr in enumerate(self.tracks):
            top, h = self._lane_y(li)
            pk = tr["peaks"]
            col = QColor(t["accent"] if tr["on"] else t["muted"])
            for bi, (a, b) in enumerate(tr["segs"]):
                r = QRectF(self.t2x(a) + 1.5, top + 3, max(self.t2x(b) - self.t2x(a) - 3, 2), h - 6)
                bsel = self.sel_lane == li and self.sel == bi
                p.setPen(QPen(QColor(t["accent"]), 2.0) if bsel else Qt.NoPen)
                p.setBrush(QColor(t["accent_dim"]) if tr["on"] else QColor(t["panel2"]))
                p.drawRoundedRect(r, 6, 6)
                if bsel:
                    p.setPen(Qt.NoPen)
                    p.setBrush(QColor(t["accent"]))
                    for ex in (r.left() + 2, r.right() - 6):
                        p.drawRoundedRect(QRectF(ex, top + h * 0.3, 4, h * 0.4), 2, 2)
                if not pk:
                    continue
                n = len(pk)
                mid, amp = r.center().y(), (h - 12) / 2
                p.setPen(QPen(col, 1.4))
                x = max(r.left() + 3, x_l)
                end = min(r.right() - 3, x_r)
                while x < end:
                    tt = self.x2t(x)
                    idx = min(max(int(tt / self.dur * n), 0), n - 1)
                    idx2 = min(max(int(self.x2t(x + 2) / self.dur * n), idx + 1), n)
                    v = max(pk[idx:idx2]) if idx2 > idx else pk[idx]
                    hh = max(1.0, v * amp)
                    p.drawLine(QPointF(x, mid - hh), QPointF(x, mid + hh))
                    x += 2
        # dim the parts of the audio lanes that are cut out of the video
        if self.tracks:
            top0 = self._lane_y(0)[0]
            bot = self._lane_y(len(self.tracks) - 1)
            cuts, prev = [], 0.0
            for a, b in self.segs:
                if a > prev:
                    cuts.append((prev, a))
                prev = b
            if prev < self.dur:
                cuts.append((prev, self.dur))
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(t["panel"]).lighter(100))
            for a, b in cuts:
                p.setOpacity(0.72)
                p.drawRect(QRectF(self.t2x(a), top0, self.t2x(b) - self.t2x(a), bot[0] + bot[1] - top0))
            p.setOpacity(1.0)
        # markers
        for m in self.markers:
            mx = self.t2x(m)
            p.setPen(QPen(QColor(theme.WARN), 1.2, Qt.DashLine))
            p.drawLine(QPointF(mx, self.RULER - 4), QPointF(mx, H - 6))
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(theme.WARN))
            p.drawPolygon(QPolygonF([QPointF(mx - 5, self.RULER - 1), QPointF(mx + 5, self.RULER - 1), QPointF(mx, self.RULER - 9)]))
        # playhead
        x = self.t2x(self.pos)
        p.setPen(QPen(QColor(theme.BAD), 2))
        p.drawLine(QPointF(x, 6), QPointF(x, H - 4))
        p.setBrush(QColor(theme.BAD)); p.setPen(Qt.NoPen)
        p.drawPolygon(QPolygonF([QPointF(x - 6, 2), QPointF(x + 6, 2), QPointF(x, 12)]))
        p.restore()

    # --- interaction
    def _lane_at(self, y):
        """Lane under a y coordinate: -1 video, 0.. audio, -2 none."""
        for i in range(-1, len(self.tracks)):
            top, h = self._lane_y(i)
            if top - 2 <= y <= top + h + 2:
                return i
        return -2

    def _edges(self, x, lane=-1):
        out = []
        for i, (a, b) in enumerate(self.lane_segs(lane)):
            if abs(self.t2x(a) - x) <= 7:
                out.append((lane, i, 0))
            if abs(self.t2x(b) - x) <= 7:
                out.append((lane, i, 1))
        return out

    def _select_at(self, t, lane=-1):
        for i, (a, b) in enumerate(self.lane_segs(lane)):
            if a <= t <= b:
                if self.sel != i or self.sel_lane != lane:
                    self.sel, self.sel_lane = i, lane
                    self.selected.emit(i)
                return
        if lane >= 0:              # clicked empty (deleted) audio area: clear the selection
            self.sel, self.sel_lane = -1, lane
        self.update()

    def _mute_hit(self, pos):
        for i in range(len(self.tracks)):
            if self._mute_rect(i).adjusted(-4, -4, 4, 4).contains(pos):
                return i
        return -1

    def mousePressEvent(self, e):
        if e.button() != Qt.LeftButton or self.dur <= 0:
            return
        m = self._mute_hit(e.position())
        if m >= 0:
            self.muteToggled.emit(m)
            return
        x, y = e.position().x(), e.position().y()
        if x < self._x0() - 4:
            return
        lane = self._lane_at(y)
        edges = self._edges(x, lane) if lane > -2 else []
        if edges:
            self._cand, self._press_x = edges, x
            self._drag = edges[0] if len(edges) == 1 else None
        else:
            self._scrub = True
            t = self._clamp(self.x2t(x))
            self._select_at(t, lane if lane > -2 else -1)
            self.seek.emit(t)
            self.update()

    def mouseMoveEvent(self, e):
        x = e.position().x()
        if self._cand and e.buttons() & Qt.LeftButton:
            if self._drag is None and abs(x - self._press_x) > 2:
                self._drag = next((c for c in self._cand if (c[2] == 1) == (x < self._press_x)), self._cand[0])
            if self._drag:
                lane, i, side = self._drag
                segs = self.lane_segs(lane)
                t = self._clamp(self.x2t(x))
                seg = segs[i]
                if side == 0:
                    lo = segs[i - 1][1] if i > 0 else 0.0
                    seg[0] = min(max(t, lo), seg[1] - self.MIN)
                else:
                    hi = segs[i + 1][0] if i + 1 < len(segs) else self.dur
                    seg[1] = max(min(t, hi), seg[0] + self.MIN)
                self.sel, self.sel_lane = i, lane
                self.edited.emit()
                self.seek.emit(seg[side])
                self.update()
        elif self._scrub and e.buttons() & Qt.LeftButton:
            self.seek.emit(self._clamp(self.x2t(x)))
        else:
            lane = self._lane_at(e.position().y())
            over_mute = self._mute_hit(e.position()) >= 0
            self.setCursor(Qt.PointingHandCursor if over_mute else Qt.SizeHorCursor if (lane > -2 and self._edges(x, lane)) else Qt.ArrowCursor)

    def mouseReleaseEvent(self, _):
        self._drag = self._cand = None
        self._scrub = False

    def wheelEvent(self, e):
        if self.dur <= 0:
            return
        d = e.angleDelta().y() or e.angleDelta().x()
        span = self.v1 - self.v0
        if e.modifiers() & Qt.ShiftModifier:
            self.set_view(self.v0 + span * 0.12 * (-1 if d > 0 else 1), span)
        else:
            tm = self.x2t(e.position().x())
            ratio = (tm - self.v0) / span
            ns = min(max(span * (0.8 if d > 0 else 1.25), 0.5), self.dur)
            self.set_view(tm - ratio * ns, ns)
        self.viewChanged.emit()
