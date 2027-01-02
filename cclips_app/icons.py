"""Small line icons, drawn from SVG so they stay sharp on every display and follow the theme colour."""
from __future__ import annotations

from functools import lru_cache

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

P = {
    "convert": '<path d="M4 9h13m0 0l-3.500-3.500M17 9l-3.500 3.500M20 15H7m0 0l3.500-3.500M7 15l3.500 3.500"/>',
    "gif": '<rect x="3" y="5" width="18" height="14" rx="3"/><path d="M9.500 10.200A2 2 0 1 0 9.800 13v-1H8.600M12.300 9.800v4.400M15 14.200V9.800h2.400M15 12h2"/>',
    "music": '<path d="M9 17.500V6l10-2v11.500"/><circle cx="6.500" cy="17.500" r="2.500"/><circle cx="16.500" cy="15.500" r="2.500"/>',
    "undo": '<path d="M8.500 5L4.500 9l4 4M5 9h9a5 5 0 0 1 0 10h-3"/>', "redo": '<path d="M15.500 5l4 4-4 4M19 9h-9a5 5 0 0 0 0 10h3"/>',
    "pause": '<path d="M8.500 5.500v13M15.500 5.500v13" stroke-width="3"/>', "prev": '<path d="M14.500 6L8.500 12l6 6"/>', "next": '<path d="M9.500 6l6 6-6 6"/>',
    "marker": '<path d="M7 4h10v16l-5-4-5 4z"/>', "tin": '<path d="M6 5v14M20 12H10m0 0l3.500-3.500M10 12l3.500 3.500"/>', "tout": '<path d="M18 5v14M4 12h10m0 0l-3.500-3.500M14 12l-3.500 3.500"/>',
    "reset": '<path d="M4.500 12a7.500 7.500 0 1 0 2.300-5.400M4.500 3.500v4h4"/>', "vol": '<path d="M5 9.500v5h3l4.500 4v-13L8 9.500zM16 9a4.200 4.200 0 0 1 0 6"/>',
    "zoom": '<circle cx="10.500" cy="10.500" r="6"/><path d="M15 15l5 5M8 10.500h5M10.500 8v5"/>', "text": '<path d="M5 7V5h14v2M12 5v14M9 19h6"/>', "help": '<circle cx="12" cy="12" r="8.500"/><path d="M9.700 9.500a2.400 2.400 0 1 1 3.500 2.100c-.800.400-1.200.900-1.200 1.900M12 16.300v.200"/>',
    "home": '<path d="M4 11l8-7 8 7v8a1 1 0 0 1-1 1h-4v-6H9v6H5a1 1 0 0 1-1-1z"/>',
    "clips": '<rect x="3" y="5" width="18" height="14" rx="2.5"/><path d="M10 9.2v5.6l4.8-2.8z"/>',
    "editor": '<circle cx="6" cy="6.5" r="2.6"/><circle cx="6" cy="17.5" r="2.6"/><path d="M8.2 8l12 9.5M8.2 16l12-9.5"/>',
    "compress": '<path d="M12 3v6m0 0L9 6.4M12 9l3-2.6M12 21v-6m0 0l-3 2.6M12 15l3 2.6M4 12h16"/>',
    "queue": '<path d="M9 6h11M9 12h11M9 18h11"/><circle cx="4.7" cy="6" r="1"/><circle cx="4.7" cy="12" r="1"/><circle cx="4.7" cy="18" r="1"/>',
    "share": '<path d="M12 15V4m0 0L8 8m4-4l4 4M5 13v5a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-5"/>',
    "overlay": '<rect x="2.5" y="7" width="19" height="11" rx="5.5"/><path d="M7 11v3M5.5 12.5h3"/><circle cx="15.5" cy="13.7" r=".8"/><circle cx="17.8" cy="11.4" r=".8"/>',
    "errors": '<path d="M12 3l8 3v6c0 4.6-3.3 7.9-8 9-4.700-1.100-8-4.400-8-9V6z"/><path d="M8.800 12l2.300 2.300 4.200-4.600"/>',
    "settings": '<path d="M4 7h9M17 7h3M4 17h3M11 17h9"/><circle cx="15" cy="7" r="2.100"/><circle cx="9" cy="17" r="2.100"/>',
    "play": '<path d="M7 4.800v14.400L19 12z"/>',
    "stop": '<rect x="6" y="6" width="12" height="12" rx="2"/>',
    "record": '<circle cx="12" cy="12" r="8.500"/><circle cx="12" cy="12" r="3.600" fill="{c}"/>',
    "save": '<path d="M12 4v10m0 0l-4-4m4 4l4-4M5 19h14"/>',
    "camera": '<path d="M4 8.500A1.500 1.500 0 0 1 5.500 7H8l1.500-2.500h5L16 7h2.500A1.500 1.500 0 0 1 20 8.500v9a1.500 1.500 0 0 1-1.500 1.500h-13A1.500 1.500 0 0 1 4 17.500z"/><circle cx="12" cy="13" r="3.400"/>',
    "folder": '<path d="M3.500 7A1.500 1.500 0 0 1 5 5.500h4.200l2 2.300H19A1.500 1.500 0 0 1 20.500 9.300V17a1.500 1.500 0 0 1-1.500 1.500H5A1.500 1.500 0 0 1 3.500 17z"/>',
    "project": '<path d="M6 3.500h8L19 8.500V19a1.500 1.500 0 0 1-1.500 1.500h-11A1.500 1.500 0 0 1 5 19V4.500a1 1 0 0 1 1-1zM13.500 3.800V9H19"/>',
    "check": '<path d="M5 12.500l4.500 4.500L19 7.500"/>',
    "warn": '<path d="M12 4l9 15.500H3zM12 10v4.500M12 17v.300"/>',
    "update": '<path d="M19.500 12a7.500 7.500 0 1 1-2.300-5.400M19.500 3.500v4h-4"/>',
    "trash": '<path d="M4.500 7h15M9.500 7V4.500h5V7M6.500 7l.900 12.500h9.200L17.500 7M10.300 11v5M13.700 11v5"/>',
}


@lru_cache(maxsize=400)
def pixmap(name: str, color: str, size: int = 20, ratio: float = 2.0) -> QPixmap:
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="1.8" '
           f'stroke-linecap="round" stroke-linejoin="round">{P[name].replace("{c}", color)}</svg>')
    pm = QPixmap(int(size * ratio), int(size * ratio))
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    QSvgRenderer(QByteArray(svg.encode())).render(p, QRectF(0, 0, pm.width(), pm.height()))
    p.end()
    pm.setDevicePixelRatio(ratio)
    return pm


def icon(name: str, color: str, on: str = "", size: int = 20) -> QIcon:
    ic = QIcon(pixmap(name, color, size))
    if on:
        ic.addPixmap(pixmap(name, on, size), QIcon.Normal, QIcon.On)
    return ic
