"""Colour themes + stylesheet generator. Every colour in the UI comes from the active theme."""
from __future__ import annotations

from string import Template

THEMES = {
    "Six":      dict(bg="#0b0b0d", panel="#131316", panel2="#1c1c21", border="#292930", text="#f3f3f5", muted="#92929e", accent="#ff3347"),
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
    t = dict(THEMES.get(name, THEMES["Six"]))
    if accent and len(accent) == 7:
        t["accent"] = accent
    a, bg = t["accent"], t["bg"]
    t["name"] = name
    t["accent_hover"] = mix(a, "#ffffff", 0.18)
    t["accent_dim"] = mix(a, bg, 0.80)
    t["on_accent"] = "#0b0d12" if _lum(a) > 0.62 else "#ffffff"
    t["good"], t["warn"], t["bad"] = GOOD, WARN, BAD
    t["bad_dim"] = mix(BAD, bg, 0.82)
    t["accent_soft"] = mix(a, t["panel"], 0.84)
    t["raise"] = mix(t["panel2"], t["text"], 0.07)
    t["faint"] = mix(t["muted"], t["panel"], 0.5)
    try:
        t["arrow"] = _arrow(t["muted"])
    except Exception:  # noqa: BLE001 - cosmetic only
        t["arrow"] = ""
    return t


def set_current(t: dict) -> None:
    current.clear()
    current.update(t)


QSS = Template(r"""
* { font-family: "Segoe UI Variable Text", "Segoe UI", "Inter", "Helvetica Neue", sans-serif; font-size: 13px; color: $text; }
QMainWindow, QDialog, QWidget#root { background: $bg; }
QWidget#nav { background: $panel; border: none; }
QLabel { background: transparent; }
QLabel#title { font-size: 26px; font-weight: 700; }
QLabel#h2 { font-size: 15px; font-weight: 600; }
QLabel[muted="true"] { color: $muted; }
QLabel#brand { font-size: 21px; font-weight: 800; }
QLabel#live { font-size: 14px; font-weight: 700; }
QLabel#toast { background: $panel2; border: 1px solid $border; border-radius: 14px; padding: 12px 20px; font-weight: 600; }
QFrame#card { background: $panel; border: none; border-radius: 18px; }
QFrame#card QLabel#h2 { background: transparent; }
QFrame#status { background: $panel2; border: none; border-radius: 16px; }
QPushButton { background: $panel2; border: 1px solid transparent; border-radius: 10px; padding: 8px 15px; font-weight: 600; }
QPushButton:hover { background: $raise; }
QPushButton:pressed { background: $accent_dim; }
QPushButton:focus { border-color: $accent; }
QPushButton:disabled { color: $faint; background: $panel2; }
QFrame#status QPushButton { background: $raise; }
QFrame#status QPushButton:hover { background: $border; }
QFrame#status QPushButton:disabled { color: $faint; background: $panel; }
QPushButton[kind="primary"], QFrame#status QPushButton[kind="primary"] { background: $accent; color: $on_accent; }
QPushButton[kind="primary"]:hover, QFrame#status QPushButton[kind="primary"]:hover { background: $accent_hover; }
QPushButton[kind="primary"]:disabled { background: $accent_dim; color: $muted; }
QPushButton[kind="danger"] { color: $bad; }
QPushButton[kind="danger"]:hover { background: $bad_dim; }
QPushButton[kind="danger"]:disabled { color: $faint; }
QPushButton[kind="good"] { background: $good; color: #08160d; }
QPushButton[kind="glass"] { background: rgba(255,255,255,0.10); color: #ffffff; padding: 11px 18px; font-size: 14px; }
QPushButton[kind="glass"]:hover { background: rgba(255,255,255,0.18); }
QPushButton[kind="glass"]:disabled { color: rgba(255,255,255,0.35); background: rgba(255,255,255,0.05); }
QPushButton[kind="hero"] { background: $accent; color: $on_accent; padding: 11px 20px; font-size: 14px; }
QPushButton[kind="hero"]:hover { background: $accent_hover; }
QPushButton[kind="nav"] { text-align: left; padding: 9px 12px; border: none; border-radius: 12px; background: transparent; font-size: 14px; font-weight: 500; color: $muted; }
QPushButton[kind="nav"]:hover { background: $panel2; color: $text; }
QPushButton[kind="nav"]:checked { background: $accent_soft; color: $text; font-weight: 700; }
QPushButton[kind="tool"], QPushButton[kind="tool_bad"] { background: transparent; border: none; border-radius: 9px; padding: 7px 9px; font-weight: 600; }
QPushButton[kind="tool"]:hover { background: $raise; }
QPushButton[kind="tool_bad"] { color: $bad; }
QPushButton[kind="tool_bad"]:hover { background: $bad_dim; }
QPushButton[kind="tool"]:disabled, QPushButton[kind="tool_bad"]:disabled { color: $faint; background: transparent; }
QPushButton[kind="tool"]::menu-indicator { image: none; width: 0; }
QPushButton[kind="round"] { background: $accent; border: none; border-radius: 21px; padding: 0; min-width: 42px; max-width: 42px; min-height: 42px; max-height: 42px; }
QPushButton[kind="round"]:hover { background: $accent_hover; }
QPushButton[kind="round"]:disabled { background: $accent_dim; }
QLabel#madeby { color: $accent; font-weight: 700; }
QFrame#toolbar { background: $panel; border: none; border-radius: 16px; }
QFrame#sep { background: $border; border: none; max-width: 1px; min-width: 1px; }
QPushButton[kind="chip"] { padding: 5px 11px; border-radius: 13px; }
QPushButton[kind="chip"]:checked { background: $accent; color: $on_accent; }
QFrame#seg { background: $panel2; border: none; border-radius: 12px; }
QFrame#seg QPushButton { background: transparent; border: none; border-radius: 9px; padding: 6px 14px; color: $muted; }
QFrame#seg QPushButton:hover { color: $text; }
QFrame#seg QPushButton:checked { background: $accent; color: $on_accent; font-weight: 700; }
QFrame#seg QPushButton:disabled { color: $faint; }
QFrame#tile { background: $panel; border: 1px solid transparent; border-radius: 16px; }
QFrame#tile:hover { background: $panel2; }
QFrame#tile QLabel { background: transparent; }
QFrame#row { background: transparent; border: none; border-bottom: 1px solid $panel2; }
QLabel#sect { font-size: 15px; font-weight: 700; padding-top: 14px; padding-bottom: 2px; }
QListWidget#cats { background: transparent; border: none; }
QListWidget#cats::item { padding: 10px 12px; border-radius: 10px; color: $muted; font-size: 14px; }
QListWidget#cats::item:hover { background: $panel; color: $text; }
QListWidget#cats::item:selected { background: $accent_soft; color: $text; border: none; font-weight: 700; }
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QKeySequenceEdit, QPlainTextEdit, QTextEdit {
  background: $panel2; border: 1px solid transparent; border-radius: 10px; padding: 7px 11px; selection-background-color: $accent; selection-color: $on_accent; }
QLineEdit:hover, QComboBox:hover, QKeySequenceEdit:hover { background: $raise; }
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus, QKeySequenceEdit:focus { border-color: $accent; }
QKeySequenceEdit QLineEdit { background: transparent; border: none; padding: 0; }
QComboBox { min-height: 20px; padding-right: 8px; }
QComboBox::drop-down { border: none; width: 26px; }
QComboBox::down-arrow { image: url("$arrow"); width: 12px; height: 12px; }
QComboBox:disabled, QLineEdit:disabled { color: $faint; }
QLabel#valbox { background: $panel2; border: none; border-radius: 9px; padding: 5px 7px; font-weight: 600; }
QLabel#valbox:disabled { color: $faint; }
QComboBox QAbstractItemView { background: $panel2; border: 1px solid $border; selection-background-color: $accent_soft; selection-color: $text; outline: 0; padding: 5px; }
QSpinBox::up-button, QSpinBox::down-button, QDoubleSpinBox::up-button, QDoubleSpinBox::down-button { width: 16px; border: none; background: transparent; }
QListWidget, QTableWidget, QTreeWidget { background: $panel; border: none; border-radius: 16px; outline: 0; gridline-color: $panel2; alternate-background-color: $panel2; }
QListWidget#grid { background: transparent; }
QListWidget::item { border-radius: 10px; padding: 7px; color: $text; }
QListWidget::item:hover { background: $panel2; }
QListWidget::item:selected, QTableWidget::item:selected { background: $accent_soft; color: $text; }
QTableWidget::item { padding: 6px 8px; }
QHeaderView { background: transparent; }
QHeaderView::section { background: $panel; border: none; border-bottom: 1px solid $border; padding: 9px; color: $muted; font-weight: 600; }
QTableCornerButton::section { background: $panel; border: none; }
QScrollArea, QScrollArea > QWidget > QWidget, QAbstractScrollArea#flat { border: none; background: transparent; }
QScrollBar:vertical { background: transparent; width: 10px; margin: 3px 1px; }
QScrollBar::handle:vertical { background: $border; border-radius: 4px; min-height: 36px; }
QScrollBar::handle:vertical:hover, QScrollBar::handle:vertical:pressed { background: $muted; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 1px 3px; }
QScrollBar::handle:horizontal { background: $border; border-radius: 4px; min-width: 36px; }
QScrollBar::handle:horizontal:hover, QScrollBar::handle:horizontal:pressed { background: $muted; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
QProgressBar { background: $panel2; border: none; border-radius: 4px; min-height: 8px; max-height: 8px; text-align: center; color: transparent; }
QProgressBar::chunk { background: $accent; border-radius: 4px; }
QToolTip { background: $panel2; color: $text; border: 1px solid $border; padding: 7px 9px; }
QMenu { background: $panel2; border: 1px solid $border; padding: 6px; border-radius: 12px; }
QMenu::item { padding: 8px 22px; border-radius: 7px; }
QMenu::item:selected { background: $accent_soft; }
QMenu::separator { height: 1px; background: $border; margin: 5px 8px; }
QTabWidget::pane { border: none; }
QTabBar { background: transparent; }
QTabBar::tab { background: transparent; padding: 9px 4px; margin-right: 22px; border-bottom: 2px solid transparent; color: $muted; font-weight: 600; }
QTabBar::tab:selected { color: $text; border-bottom: 2px solid $accent; }
QSplitter::handle { background: transparent; }
QMessageBox, QProgressDialog { background: $panel; }
""")


def qss(t: dict) -> str:
    return QSS.substitute(t)
