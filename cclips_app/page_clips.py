"""Clips library: thumbnails, show in folder, copy the clip file, share link, delete."""
from __future__ import annotations

import hashlib
import os
import time
from pathlib import Path

from PySide6.QtCore import QMimeData, QSize, Qt, QUrl
from PySide6.QtGui import QGuiApplication, QIcon, QPixmap
from PySide6.QtWidgets import (QComboBox, QFileDialog, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QMenu, QMessageBox, QVBoxLayout, QWidget)

from . import core, theme
from .ui_common import Ctx, button, card, muted


def library(settings) -> list[dict]:
    """All mp4 files in the clips and recordings folders, newest first."""
    out = []
    for key, kind in (("output_dir", "clip"), ("recordings_dir", "rec")):
        d = Path(settings.get(key, ""))
        if not d.is_dir():
            continue
        for f in (x for x in d.iterdir() if x.suffix.lower() in core.CLIP_EXTS):
            if f.name.startswith(".") or ".fixing" in f.name:
                continue
            try:
                st = f.stat()
            except OSError:
                continue
            out.append(dict(path=str(f), kind=kind, mtime=st.st_mtime, size=st.st_size))
    seen, res = set(), []
    for it in sorted(out, key=lambda x: -x["mtime"]):
        if it["path"] not in seen:
            seen.add(it["path"])
            res.append(it)
    return res


def make_thumb(tools, path: str, mtime: float) -> dict:
    info = {}
    try:
        info = core.probe(tools, path)
    except Exception:
        pass
    key = hashlib.md5(f"{path}{mtime}".encode()).hexdigest()
    d = core.data_dir() / "thumbs"
    d.mkdir(exist_ok=True)
    out = d / f"{key}.jpg"
    if not out.exists() and info:
        ss = min(1.0, info["duration"] / 2)
        core.run([tools.ffmpeg, "-y", "-loglevel", "error", "-ss", f"{ss:.2f}", "-i", path, "-frames:v", "1",
                  "-vf", "scale=360:-2", "-q:v", "5", str(out)])
    return dict(path=path, thumb=str(out) if out.exists() else "", duration=info.get("duration", 0),
                tracks=len(info.get("audio", [])))


class ClipsPage(QWidget):
    def __init__(self, ctx: Ctx):
        super().__init__()
        self.ctx, self.items, self.meta = ctx, {}, {}
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(14)

        top = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search clips...")
        self.search.textChanged.connect(self.apply_filter)
        self.kind = QComboBox()
        self.kind.addItems(["All", "Clips", "Recordings"])
        self.kind.currentIndexChanged.connect(self.apply_filter)
        top.addWidget(self.search, 1)
        top.addWidget(self.kind)
        top.addWidget(button("Refresh", cb=self.refresh))
        top.addWidget(button("Import...", cb=self.import_file))
        top.addWidget(button("Clips folder", cb=lambda: self._open_dir("output_dir")))
        top.addWidget(button("Recordings folder", cb=lambda: self._open_dir("recordings_dir")))
        lay.addLayout(top)

        self.list = QListWidget()
        self.list.setViewMode(QListWidget.IconMode)
        self.list.setResizeMode(QListWidget.Adjust)
        self.list.setMovement(QListWidget.Static)
        self.list.setIconSize(QSize(250, 140))
        self.list.setGridSize(QSize(272, 212))
        self.list.setSpacing(4)
        self.list.setWordWrap(True)
        self.list.setUniformItemSizes(True)
        self.list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self.menu)
        self.list.itemDoubleClicked.connect(lambda *_: self.watch())
        self.list.currentItemChanged.connect(self._sel)
        lay.addWidget(self.list, 1)

        bar, bl = card()
        row = QHBoxLayout()
        self.lbl = QLabel("Select a clip")
        self.lbl.setObjectName("h2")
        row.addWidget(self.lbl, 1)
        self.btns = [
            button("Edit", "primary", self.edit, "Open in the editor"),
            button("Show in folder", None, self.reveal, "Open the folder with the file selected"),
            button("Copy clip", None, self.copy_clip, "Copies the video file itself. Paste it into Explorer, Discord, WhatsApp..."),
            button("Copy path", None, self.copy_path),
            button("Share link", None, self.share, "Upload and get a link anyone can open in a browser"),
            button("Delete", "danger", self.delete),
        ]
        for b in self.btns:
            row.addWidget(b)
        bl.addLayout(row)
        self.detail = muted("")
        bl.addWidget(self.detail)
        lay.addWidget(bar)
        self._sel()
        ctx.clipsChanged.connect(self.refresh)
        ctx.issuesChanged.connect(self._paint_flags)
        ctx.themeChanged.connect(self._placeholder_refresh)
        self.refresh()

    # --- data
    def refresh(self):
        cur = self.cur()
        self.list.clear()
        self.items.clear()
        for it in library(self.ctx.settings):
            li = QListWidgetItem(self._label(it, None))
            li.setData(Qt.UserRole, it["path"])
            li.setData(Qt.UserRole + 1, it["kind"])
            li.setIcon(self._placeholder())
            li.setSizeHint(QSize(262, 204))
            self.list.addItem(li)
            self.items[it["path"]] = (li, it)
        self.apply_filter()
        if self.ctx.tools:
            todo = [(p, it["mtime"]) for p, (li, it) in self.items.items() if p not in self.meta or
                    self.meta[p].get("mtime") != it["mtime"]]
            tools = self.ctx.tools
            self.ctx.run(lambda emit, cancel: [emit(make_thumb(tools, p, m) | {"mtime": m}) for p, m in todo] and None,
                         partial=self._thumb_ready)
        for p, m in self.meta.items():
            self._apply_meta(p, m)
        if cur and cur in self.items:
            self.list.setCurrentItem(self.items[cur][0])
        self._paint_flags()

    def _placeholder(self) -> QIcon:
        pm = QPixmap(250, 140)
        pm.fill(Qt.GlobalColor.transparent)
        from PySide6.QtGui import QColor, QPainter
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        p.setBrush(QColor(theme.current["panel2"]))
        p.setPen(Qt.NoPen)
        p.drawRoundedRect(0, 0, 250, 140, 10, 10)
        p.end()
        return QIcon(pm)

    def _placeholder_refresh(self):
        self.refresh()

    def _thumb_ready(self, m: dict):
        self.meta[m["path"]] = m
        self._apply_meta(m["path"], m)

    def _apply_meta(self, path, m):
        if path not in self.items:
            return
        li, it = self.items[path]
        if m.get("thumb"):
            pm = QPixmap(m["thumb"])
            if not pm.isNull():
                li.setIcon(QIcon(pm.scaled(250, 140, Qt.KeepAspectRatio, Qt.SmoothTransformation)))
        li.setText(self._label(it, m))

    def _label(self, it, m) -> str:
        name = Path(it["path"]).name
        bits = [core.fmt_size(it["size"])]
        if m and m.get("duration"):
            bits.insert(0, core.fmt_time(m["duration"]))
        bits.append(time.strftime("%b %d %H:%M", time.localtime(it["mtime"])))
        tag = "REC  " if it["kind"] == "rec" else ""
        flag = "!  " if any(i.path == it["path"] and i.severity != "info" for i in self.ctx.issues) else ""
        return f"{flag}{tag}{name}\n" + " \u00b7 ".join(bits)

    def _paint_flags(self):
        for p, (li, it) in self.items.items():
            li.setText(self._label(it, self.meta.get(p)))

    def apply_filter(self):
        q, k = self.search.text().lower(), self.kind.currentIndex()
        for p, (li, it) in self.items.items():
            ok = q in Path(p).name.lower() and (k == 0 or (k == 1 and it["kind"] == "clip") or (k == 2 and it["kind"] == "rec"))
            li.setHidden(not ok)

    # --- selection / actions
    def cur(self) -> str | None:
        li = self.list.currentItem()
        return li.data(Qt.UserRole) if li else None

    def _sel(self, *_):
        p = self.cur()
        for b in self.btns:
            b.setEnabled(bool(p))
        if not p:
            self.lbl.setText("Select a clip")
            self.detail.setText("Double-click a clip to edit it. Use Copy clip to paste the file straight into Discord or a folder.")
            return
        self.lbl.setText(Path(p).name)
        m = self.meta.get(p, {})
        issues = [i for i in self.ctx.issues if i.path == p and i.severity != "info"]
        parts = [p]
        if m.get("tracks", 0) > 1:
            parts.append(f"{m['tracks']} audio tracks (desktop + mic): mixed when you export or share")
        if issues:
            parts.append("Problem: " + issues[0].text + " Open the Errors page to auto-fix.")
        self.detail.setText("\n".join(parts))

    def watch(self):
        p = self.cur()
        p and self.ctx.watchClip.emit(p)

    def edit(self):
        p = self.cur()
        p and self.ctx.editClip.emit(p)

    def reveal(self):
        p = self.cur()
        p and core.reveal_in_folder(p)

    def copy_clip(self):
        p = self.cur()
        if not p:
            return
        md = QMimeData()
        md.setUrls([QUrl.fromLocalFile(p)])
        QGuiApplication.clipboard().setMimeData(md)
        self.ctx.toast("Clip copied. Paste it into a folder, Discord, or any chat.")

    def copy_path(self):
        p = self.cur()
        if p:
            QGuiApplication.clipboard().setText(os.path.normpath(p))
            self.ctx.toast("File path copied.")

    def share(self):
        p = self.cur()
        p and self.ctx.shareClip.emit(p)

    def delete(self):
        p = self.cur()
        if not p:
            return
        if QMessageBox.question(self, "Delete clip", f"Move {Path(p).name} to the recycle bin?") != QMessageBox.Yes:
            return
        try:
            try:
                from send2trash import send2trash
                send2trash(os.path.normpath(p))
            except ImportError:
                os.remove(p)
            self.ctx.toast("Clip deleted.")
            self.ctx.clipsChanged.emit()
        except OSError as e:
            self.ctx.log("Delete", str(e), path=p)

    def import_file(self):
        f, _ = QFileDialog.getOpenFileName(self, "Open a video", self.ctx.settings["output_dir"], "Video (*.mp4 *.mkv *.mov *.webm)")
        f and self.ctx.editClip.emit(f)

    def _open_dir(self, key):
        d = Path(self.ctx.settings[key])
        d.mkdir(parents=True, exist_ok=True)
        core.open_folder(d)

    def menu(self, pos):
        if not self.cur():
            return
        m = QMenu(self)
        for text, fn in (("Edit", self.edit), ("Show in folder", self.reveal), ("Copy clip", self.copy_clip),
                         ("Copy path", self.copy_path), ("Share link", self.share), ("Delete", self.delete)):
            m.addAction(text, fn)
        m.exec(self.list.mapToGlobal(pos))
