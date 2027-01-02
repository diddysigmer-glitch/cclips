"""A grid of all your clips to pick from, plus any other video you add. Used by the compressor and the MP3 converter."""
from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QFileDialog, QHBoxLayout, QLineEdit, QListWidget, QListWidgetItem, QStyle,
                               QStyledItemDelegate, QVBoxLayout, QWidget)

from . import core, theme
from .convert import VIDEO_EXTS
from .page_clips import library, make_thumb
from .ui_common import Ctx, button, muted, rounded

FILTER = "Video (" + " ".join("*" + e for e in VIDEO_EXTS) + ");;All files (*)"
W, H = 208, 117


class _Tick(QStyledItemDelegate):
    """Draws the clip, a frame around it when picked, and a round tick in its corner."""

    def paint(self, p, opt, idx):
        t = theme.current
        on = bool(opt.state & QStyle.State_Selected)
        hover = bool(opt.state & QStyle.State_MouseOver)
        p.save()
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        r = QRectF(opt.rect)
        pic = QRectF(r.center().x() - W / 2, r.top() + 6, W, H)
        idx.data(Qt.DecorationRole).paint(p, pic.toRect())
        if on or hover:
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor(t["accent"] if on else t["muted"]), 3 if on else 2))
            p.drawRoundedRect(pic, 10, 10)
        c = QRectF(pic.right() - 30, pic.top() + 8, 22, 22)
        p.setPen(QPen(QColor("#ffffff"), 1.6))
        p.setBrush(QColor(t["accent"]) if on else QColor(0, 0, 0, 130))
        p.drawEllipse(c)
        if on:
            p.setPen(QPen(QColor(t["on_accent"]), 2.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.drawPolyline([QPointF(c.left() + 6, c.center().y() + .5), QPointF(c.left() + 9.7, c.center().y() + 4), QPointF(c.left() + 16, c.center().y() - 3.5)])
        name, _, sub = idx.data(Qt.DisplayRole).partition("\n")
        fm = opt.fontMetrics
        p.setPen(QColor(t["text"]))
        p.drawText(QRectF(pic.left(), pic.bottom() + 6, W, 18), Qt.AlignLeft | Qt.AlignVCenter, fm.elidedText(name, Qt.ElideMiddle, W))
        p.setPen(QColor(t["muted"]))
        p.drawText(QRectF(pic.left(), pic.bottom() + 24, W, 18), Qt.AlignLeft | Qt.AlignVCenter, fm.elidedText(sub, Qt.ElideRight, W))
        p.restore()

    def sizeHint(self, _o, _i):
        return QSize(W + 16, H + 54)


class ClipPicker(QWidget):
    changed = Signal()

    def __init__(self, ctx: Ctx):
        super().__init__()
        self.ctx, self.extra, self.meta, self.items = ctx, [], {}, {}
        self._stale, self._task = True, None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)
        row = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search your clips...")
        self.search.textChanged.connect(self._filter)
        row.addWidget(self.search, 1)
        row.addWidget(button("Other videos...", None, self.browse, "Add any video on this PC. You can also drop files here."))
        self.all_b = button("Select all", None, self.toggle_all)
        row.addWidget(self.all_b)
        lay.addLayout(row)
        self.list = QListWidget()
        self.list.setObjectName("grid")
        self.list.setViewMode(QListWidget.IconMode)
        self.list.setResizeMode(QListWidget.Adjust)
        self.list.setMovement(QListWidget.Static)
        self.list.setIconSize(QSize(W, H))
        self.list.setGridSize(QSize(W + 18, H + 58))
        self.list.setUniformItemSizes(True)
        self.list.setMouseTracking(True)
        self.list.setSelectionMode(QAbstractItemView.MultiSelection)          # one click picks, another click lets go
        self.list.setSelectionRectVisible(True)
        self.list.setItemDelegate(_Tick(self.list))
        self.list.itemSelectionChanged.connect(self._sel)
        lay.addWidget(self.list, 1)
        self.empty = muted("No clips yet. Save one with your clip key, or add any video with Other videos.")
        self.empty.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.empty, 1)
        ctx.clipsChanged.connect(self._mark)
        ctx.themeChanged.connect(self._mark)
        self.refresh()

    # --- what is picked
    def paths(self) -> list:
        return [self.list.item(i).data(Qt.UserRole) for i in range(self.list.count()) if self.list.item(i).isSelected()]

    def count(self) -> int:
        return len(self.list.selectedItems())

    def clear(self):
        self.list.clearSelection()

    def add(self, paths):
        """Pick these files. Ones that are not in the library are added in front."""
        self._stale and self.refresh()
        new = [str(p) for p in paths if Path(p).is_file() and Path(p).suffix.lower() in VIDEO_EXTS]
        known = {Path(p): p for p in self.items}
        add = [p for p in new if Path(p) not in known]
        if add:
            self.extra = add + self.extra
            self.refresh()
            known = {Path(p): p for p in self.items}
        for p in new:
            self.items[known[Path(p)]][0].setSelected(True)
        skipped = len(list(paths)) - len(new)
        skipped and self.ctx.toast(f"{skipped} file{'s are' if skipped != 1 else ' is'} not a video and was left out.")

    def browse(self):
        ps, _ = QFileDialog.getOpenFileNames(self, "Choose videos", str(Path.home() / "Videos"), FILTER)
        ps and self.add(ps)

    def toggle_all(self):
        shown = [self.list.item(i) for i in range(self.list.count()) if not self.list.item(i).isHidden()]
        if self.count():
            self.list.clearSelection()
        else:
            for li in shown:
                li.setSelected(True)

    # --- data
    def _mark(self):
        self._stale = True
        self.isVisible() and self.refresh()

    def showEvent(self, e):
        super().showEvent(e)
        self._stale and self.refresh()

    def refresh(self):
        self._stale = False
        picked = set(self.paths())
        self.list.blockSignals(True)
        self.list.clear()
        self.items.clear()
        rows = []
        self.extra = [p for p in self.extra if Path(p).is_file()]
        for p in self.extra:
            st = Path(p).stat()
            rows.append(dict(path=p, kind="other", mtime=st.st_mtime, size=st.st_size))
        rows += [it for it in library(self.ctx.settings) if it["path"] not in self.extra]
        for it in rows:
            sub = Path(it["path"]).parent.name if it["kind"] == "other" else time.strftime("%b %d %H:%M", time.localtime(it["mtime"]))
            li = QListWidgetItem(f"{Path(it['path']).stem}\n{core.fmt_mb(it['size'])} \u00b7 {sub}")
            li.setData(Qt.UserRole, it["path"])
            li.setToolTip(it["path"])
            self.list.addItem(li)
            self.items[it["path"]] = (li, it)
            self._picture(it["path"])
            li.setSelected(it["path"] in picked)
        self.list.blockSignals(False)
        self.list.setVisible(bool(rows))
        self.empty.setVisible(not rows)
        self._filter()
        self._sel()
        tools = self.ctx.tools
        todo = [(it["path"], it["mtime"]) for it in rows if self.meta.get(it["path"], {}).get("mtime") != it["mtime"]]
        if self._task:
            self._task.cancel.set()
            self._task = None
        if tools and todo:
            def work(emit, cancel):
                for p, m in todo:
                    if cancel.is_set():
                        return
                    emit(make_thumb(tools, p, m) | {"mtime": m})
            self._task = self.ctx.run(work, partial=self._thumb)

    def _thumb(self, m):
        self.meta[m["path"]] = m
        self._picture(m["path"])

    def _picture(self, p):
        if p in self.items:
            li, it = self.items[p]
            m = self.meta.get(p, {})
            li.setIcon(QIcon(rounded(QPixmap(m.get("thumb", "")), W, H, 10, core.fmt_time(m["duration"]) if m.get("duration") else "",
                                     {"rec": "REC", "other": "ADDED"}.get(it["kind"], ""), core.fmt_mb(it["size"]))))

    def _filter(self, *_):
        q = self.search.text().lower()
        for p, (li, _it) in self.items.items():
            li.setHidden(q not in Path(p).name.lower())
            li.isHidden() and li.setSelected(False)                # never act on something you cannot see

    def _sel(self):
        self.all_b.setText("Clear selection" if self.count() else "Select all")
        self.changed.emit()
