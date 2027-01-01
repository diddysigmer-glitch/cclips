"""Colour themes + stylesheet generator. Every colour in the UI comes from the active theme."""
from __future__ import annotations

from string import Template

THEMES = {
    "Midnight": dict(bg="#0e1016", panel="#161923", panel2="#1e2230", border="#2a3042", text="#e8ebf4", muted="#8b93aa", accent="#7c5cff"),
    "Ocean":    dict(bg="#0a1317", panel="#101c22", panel2="#16272f", border="#213742", text="#e2f0f5", muted="#7da0ac", accent="#1fb6e0"),
    "Emerald":  dict(bg="#0b130f", panel="#111c16", panel2="#17281f", border="#223a2d", text="#e3f2ea", muted="#7fa28e", accent="#2ecc8f"),
    "Crimson":  dict(bg="#130c0e", panel="#1c1216", panel2="#27191f", border="#3a2229", text="#f5e6ea", muted="#a98590", accent="#ff4d6d"),
    "Sunset":   dict(bg="#140f0b", panel="#1d1610", panel2="#2a1f16", border="#3d2e20", text="#f6ece2", muted="#ad9882", accent="#ff9f43"),
    "Rose":     dict(bg="#140d13", panel="#1d131c", panel2="#2a1c28", border="#3d2a39", text="#f7e8f3", muted="#ab8aa1", accent="#ff6bd6"),
    "Graphite": dict(bg="#121214", panel="#1a1a1e", panel2="#24242a", border="#34343c", text="#ececf0", muted="#92929e", accent="#a4b0c4"),
    "Snow":     dict(bg="#f3f5fa", panel="#ffffff", panel2="#eef1f8", border="#d8deeb", text="#1a2030", muted="#667089", accent="#5b5bff"),
}
GOOD, WARN, BAD = "#2ecc71", "#f5a524", "#ff5d6c"

current: dict = {}


def _rgb(h: str):
    h = h.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def mix(a: str, b: str, t: float) -> str:
    ra, rb = _rgb(a), _rgb(b)
    return "#%02x%02x%02x" % tuple(round(x + (y - x) * t) for x, y in zip(ra, rb))


def _lum(h: str) -> float:
    r, g, b = _rgb(h)
    return (0.299 * r + 0.587 * g + 0.114 * b) / 255


def _arrow(color: str) -> str:
    """A small chevron PNG used for combo boxes (QSS cannot draw arrows by itself)."""
    import os
    import tempfile
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtGui import QColor, QImage, QPainter, QPen
    path = os.path.join(tempfile.gettempdir(), f"cclips_arrow_{color.lstrip('#')}.png")
    if not os.path.exists(path):
        img = QImage(24, 24, QImage.Format_ARGB32)
        img.fill(0)
        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QPen(QColor(color), 2.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawPolyline([QPointF(6, 9), QPointF(12, 15), QPointF(18, 9)])
        p.end()
        img.save(path)
    return path.replace("\\", "/")


def resolve(name: str, accent: str = "") -> dict:
    t = dict(THEMES.get(name, THEMES["Midnight"]))
    if accent and len(accent) == 7:
        t["accent"] = accent
    a, bg = t["accent"], t["bg"]
    t["name"] = name
    t["accent_hover"] = mix(a, "#ffffff", 0.18)
    t["accent_dim"] = mix(a, bg, 0.80)
    t["on_accent"] = "#0b0d12" if _lum(a) > 0.62 else "#ffffff"
    t["good"], t["warn"], t["bad"] = GOOD, WARN, BAD
    t["bad_dim"] = mix(BAD, bg, 0.82)
    t["accent_soft"] = mix(a, t["panel"], 0.88)
    try:
        t["arrow"] = _arrow(t["muted"])
    except Exception:  # noqa: BLE001 - cosmetic only
        t["arrow"] = ""
    return t


def set_current(t: dict) -> None:
    current.clear()
    current.update(t)


QSS = Template(r"""
* { font-family: "Segoe UI", "Inter", "Helvetica Neue", sans-serif; font-size: 13px; color: $text; }
QMainWindow, QDialog, QWidget#root { background: $bg; }
QWidget#nav { background: $panel; border-right: 1px solid $border; }
QWidget#page { background: $bg; }
QLabel { background: transparent; }
QLabel#title { font-size: 22px; font-weight: 700; }
QLabel#h2 { font-size: 15px; font-weight: 600; }
QLabel[muted="true"] { color: $muted; }
QLabel#brand { font-size: 20px; font-weight: 800; color: $accent; letter-spacing: 1px; }
QLabel#pill { background: $panel2; border: 1px solid $border; border-radius: 10px; padding: 2px 10px; color: $muted; }
QLabel#toast { background: $panel2; border: 1px solid $accent; border-radius: 10px; padding: 10px 18px; font-weight: 600; }
QFrame#card { background: $panel; border: 1px solid $border; border-radius: 16px; }
QFrame#card QLabel#h2 { background: transparent; }
QPushButton { background: $panel2; border: 1px solid $border; border-radius: 9px; padding: 7px 14px; }
QPushButton:hover { border-color: $accent; }
QPushButton:pressed { background: $accent_dim; }
QPushButton:disabled { color: $muted; border-color: $border; background: $panel; }
QPushButton[kind="primary"] { background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 $accent_hover, stop:1 $accent); color: $on_accent; border: 1px solid $accent; font-weight: 600; }
QPushButton[kind="primary"]:hover { background: $accent_hover; border-color: $accent_hover; }
QPushButton[kind="primary"]:disabled { background: $accent_dim; color: $muted; border-color: $accent_dim; }
QPushButton[kind="danger"] { color: $bad; }
QPushButton[kind="danger"]:hover { border-color: $bad; background: $bad_dim; }
QPushButton[kind="good"] { background: $good; color: #08160d; border: 1px solid $good; font-weight: 700; }
QPushButton[kind="nav"] { text-align: left; padding: 10px 14px; border: none; border-radius: 10px; background: transparent; font-size: 14px; }
QPushButton[kind="nav"]:hover { background: $panel2; }
QPushButton[kind="nav"]:checked { background: $accent_soft; color: $accent; font-weight: 700; border-left: 3px solid $accent; border-top-left-radius: 4px; border-bottom-left-radius: 4px; }
QPushButton[kind="chip"] { padding: 4px 10px; border-radius: 12px; }
QPushButton[kind="chip"]:checked { background: $accent; color: $on_accent; border-color: $accent; }
QFrame#seg { background: $bg; border: 1px solid $border; border-radius: 15px; }
QFrame#seg QPushButton { background: transparent; border: none; border-radius: 12px; padding: 4px 13px; color: $muted; }
QFrame#seg QPushButton:hover { color: $text; }
QFrame#seg QPushButton:checked { background: $accent_dim; color: $accent; border: 1px solid $accent; font-weight: 700; }
QFrame#tile { background: $panel; border: 1px solid $border; border-radius: 12px; }
QFrame#tile:hover { border-color: $accent; background: $panel2; }
QFrame#tile[off="true"] { background: $panel; }
QFrame#tile[off="true"]:hover { border-color: $border; }
QFrame#tile QLabel { background: transparent; }
QFrame#row { background: transparent; border: none; border-bottom: 1px solid $border; }
QLabel#sect { font-size: 13px; font-weight: 700; color: $accent; padding-top: 6px; }
QListWidget#cats { background: transparent; border: none; }
QListWidget#cats::item { padding: 9px 12px; border-radius: 10px; color: $muted; font-size: 14px; }
QListWidget#cats::item:selected { background: $accent_dim; color: $accent; border: none; font-weight: 700; }
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QKeySequenceEdit, QPlainTextEdit, QTextEdit {
  background: $bg; border: 1px solid $border; border-radius: 8px; padding: 6px 9px; selection-background-color: $accent; selection-color: $on_accent; }
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus, QKeySequenceEdit:focus { border-color: $accent; }
QComboBox { min-height: 20px; padding-right: 8px; }
QComboBox:hover { border-color: $accent; }
QComboBox::drop-down { border: none; width: 26px; }
QComboBox::down-arrow { image: url("$arrow"); width: 12px; height: 12px; }
QLabel#valbox { background: $bg; border: 1px solid $border; border-radius: 8px; padding: 4px 6px; font-weight: 600; }
QComboBox QAbstractItemView { background: $panel; border: 1px solid $border; selection-background-color: $accent_dim; selection-color: $text; outline: 0; padding: 4px; }
QSpinBox::up-button, QSpinBox::down-button, QDoubleSpinBox::up-button, QDoubleSpinBox::down-button { width: 16px; border: none; background: transparent; }
QListWidget, QTableWidget, QTreeWidget { background: $panel; border: 1px solid $border; border-radius: 12px; outline: 0; gridline-color: $border; alternate-background-color: $panel2; }
QListWidget::item { border-radius: 10px; padding: 6px; color: $text; }
QListWidget::item:hover { background: $panel2; }
QListWidget::item:selected, QTableWidget::item:selected { background: $accent_dim; color: $text; border: 1px solid $accent; }
QTableWidget::item { padding: 4px 6px; }
QHeaderView::section { background: $panel2; border: none; border-bottom: 1px solid $border; padding: 7px; color: $muted; font-weight: 600; }
QTableCornerButton::section { background: $panel2; border: none; }
QScrollArea, QScrollArea > QWidget > QWidget, QAbstractScrollArea#flat { border: none; background: transparent; }
QScrollBar:vertical { background: transparent; width: 9px; margin: 3px 1px; }
QScrollBar::handle:vertical { background: $border; border-radius: 3px; min-height: 36px; }
QScrollBar::handle:vertical:hover, QScrollBar::handle:vertical:pressed { background: $accent; }
QScrollBar:horizontal { background: transparent; height: 9px; margin: 1px 3px; }
QScrollBar::handle:horizontal { background: $border; border-radius: 3px; min-width: 36px; }
QScrollBar::handle:horizontal:hover, QScrollBar::handle:horizontal:pressed { background: $accent; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
QSlider::groove:horizontal { height: 6px; background: $panel2; border: 1px solid $border; border-radius: 4px; }
QSlider::sub-page:horizontal { background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 $accent_dim, stop:1 $accent); border-radius: 4px; }
QSlider::handle:horizontal { background: #ffffff; border: 3px solid $accent; width: 10px; height: 10px; margin: -7px 0; border-radius: 8px; }
QSlider::handle:horizontal:hover { border-color: $accent_hover; }
QProgressBar { background: $panel2; border: none; border-radius: 6px; min-height: 10px; max-height: 10px; text-align: center; color: transparent; }
QProgressBar::chunk { background: $accent; border-radius: 6px; }
QRadioButton { spacing: 8px; background: transparent; }
QToolTip { background: $panel2; color: $text; border: 1px solid $accent; padding: 6px 8px; }
QMenu { background: $panel; border: 1px solid $border; padding: 6px; border-radius: 10px; }
QMenu::item { padding: 7px 22px; border-radius: 6px; }
QMenu::item:selected { background: $accent_dim; }
QMenu::separator { height: 1px; background: $border; margin: 5px 8px; }
QTabWidget::pane { border: none; }
QTabBar::tab { background: transparent; padding: 8px 16px; margin-right: 4px; border-bottom: 2px solid transparent; color: $muted; font-weight: 600; }
QTabBar::tab:selected { color: $accent; border-bottom: 2px solid $accent; }
QSplitter::handle { background: transparent; }
QMessageBox, QProgressDialog { background: $panel; }
""")


def qss(t: dict) -> str:
    return QSS.substitute(t)
