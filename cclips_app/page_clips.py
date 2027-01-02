"""Clips library: thumbnails, show in folder, copy the clip file, share link, delete."""
from __future__ import annotations

import hashlib
import os
import time
from pathlib import Path

from PySide6.QtCore import QMimeData, QSize, Qt, QUrl
from PySide6.QtGui import QGuiApplication, QIcon, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QFileDialog, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QMenu, QMessageBox, QVBoxLayout, QWidget)

from . import core
from .ui_common import Ctx, Empty, button, card, muted, rounded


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


def delete_files(paths, log=None) -> tuple:
    """Remove clips from disk (Recycle Bin when possible) together with their leftovers. Returns (deleted, failed)."""
    done = failed = 0
    for p in paths:
        try:
            try:
                from send2trash import send2trash
                send2trash(os.path.normpath(p))
            except ImportError:
                os.remove(p)
            except Exception:  # noqa: BLE001  (e.g. a drive without a recycle bin)
                os.remove(p)
            if os.path.exists(p):
                raise OSError("the file is still there after deleting (is another program using it?)")
            done += 1
        except OSError as e:
            failed += 1
            log and log("Delete", f"{Path(p).name}: {e}", path=p)
            continue
        for extra in (Path(p).with_suffix(".cclips"), Path(p).with_suffix(".srt")):
            try:
                extra.exists() and extra.unlink()
            except OSError:
                pass
    return done, failed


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
        self.list.setObjectName("grid")
        self.list.setViewMode(QListWidget.IconMode)
        self.list.setResizeMode(QListWidget.Adjust)
        self.list.setMovement(QListWidget.Static)
        self.list.setIconSize(QSize(256, 144))
        self.list.setGridSize(QSize(284, 214))
        self.list.setSpacing(4)
        self.list.setWordWrap(True)
        self.list.setUniformItemSizes(True)
        self.list.setSelectionMode(QAbstractItemView.ExtendedSelection)     # Ctrl/Shift-click or drag for several
        self.list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self.menu)
        self.list.itemDoubleClicked.connect(lambda *_: self.watch())
        self.list.currentItemChanged.connect(self._sel)
        self.list.itemSelectionChanged.connect(self._sel)
        self._del_key = QShortcut(QKeySequence(Qt.Key_Delete), self.list)
        self._del_key.setContext(Qt.WidgetShortcut)
        self._del_key.activated.connect(self.delete)
        lay.addWidget(self.list, 1)
        self.empty = Empty("No clips yet", "Turn replay on, play, and press your clip key. Your clips show up here.")
        lay.addWidget(self.empty, 1)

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
            button("GIF", None, self.gif, "Make a GIF from this clip"),
            button("MP3", None, self.mp3, "Save the sound as an MP3"),
            button("Share link", None, self.share, "Upload and get a link anyone can open in a browser"),
            button("Delete", "danger", self.delete),
        ]
        for b in self.btns:
            row.addWidget(b)
        bl.addLayout(row)
        self.detail = muted("")
        bl.addWidget(self.detail)
        lay.addWidget(bar)
        self.bar = bar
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
            li.setIcon(QIcon(rounded(QPixmap(), 256, 144, 12, size=core.fmt_mb(it["size"]))))
            li.setSizeHint(QSize(274, 204))
            self.list.addItem(li)
            self.items[it["path"]] = (li, it)
        none = not self.items
        self.list.setVisible(not none)
        self.bar.setVisible(not none)
        self.empty.setVisible(none)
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
        return QIcon(rounded(QPixmap(), 256, 144, 12))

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
                li.setIcon(QIcon(rounded(pm, 256, 144, 12, core.fmt_time(m["duration"]) if m.get("duration") else "", "REC" if it["kind"] == "rec" else "", core.fmt_mb(it["size"]))))
        li.setText(self._label(it, m))

    def _label(self, it, m) -> str:
        name = Path(it["path"]).stem
        bits = [core.fmt_mb(it["size"])]
        bits.append(time.strftime("%b %d %H:%M", time.localtime(it["mtime"])))
        flag = "!  " if any(i.path == it["path"] and i.severity != "info" for i in self.ctx.issues) else ""
        return f"{flag}{name}\n" + " \u00b7 ".join(bits)

    def _paint_flags(self):
        for p, (li, it) in self.items.items():
            li.setText(self._label(it, self.meta.get(p)))

    def apply_filter(self):
        q, k = self.search.text().lower(), self.kind.currentIndex()
        for p, (li, it) in self.items.items():
            ok = q in Path(p).name.lower() and (k == 0 or (k == 1 and it["kind"] == "clip") or (k == 2 and it["kind"] == "rec"))
            li.setHidden(not ok)

    # --- selection / actions
    def sel_paths(self) -> list:
        return [li.data(Qt.UserRole) for li in self.list.selectedItems() if not li.isHidden()]   # never act on clips hidden by the filter

    def cur(self) -> str | None:
        """The one selected clip, or None when nothing or several are selected."""
        ps = self.sel_paths()
        if len(ps) == 1:
            return ps[0]
        if not ps:
            li = self.list.currentItem()
            return li.data(Qt.UserRole) if li and li.isSelected() else None
        return None

    def _sel(self, *_):
        ps = self.sel_paths()
        p = self.cur()
        for b in self.btns:
            b.setEnabled(bool(p))
        self.btns[-1].setEnabled(bool(ps))            # Delete works on one or many
        self.btns[-1].setText(f"Delete {len(ps)} clips" if len(ps) > 1 else "Delete")
        self.btns[2].setEnabled(bool(ps))             # Copy clip and MP3 work on many too
        self.btns[5].setEnabled(bool(ps))
        if len(ps) > 1:
            total = 0
            for x in ps:
                try:
                    total += os.path.getsize(x)
                except OSError:
                    pass
            self.lbl.setText(f"{len(ps)} clips selected")
            self.detail.setText(f"{core.fmt_mb(total)} in total. Press Delete or the red button to remove them from your folder (Recycle Bin).")
            return
        if not p:
            self.lbl.setText("Select a clip")
            self.detail.setText("Click a clip to select it, Ctrl/Shift-click to pick several. Double-click to watch it.")
            return
        self.lbl.setText(Path(p).name + f"   \u00b7   {core.fmt_mb(os.path.getsize(p))}" if os.path.exists(p) else Path(p).name)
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
        ps = self.sel_paths()
        if not ps:
            return
        md = QMimeData()
        md.setUrls([QUrl.fromLocalFile(x) for x in ps])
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

    def gif(self):
        p = self.cur()
        p and self.ctx.convert.emit("gif", [p])

    def mp3(self):
        ps = self.sel_paths()
        ps and self.ctx.convert.emit("mp3", ps)

    def delete(self):
        ps = [p for p in self.sel_paths() if os.path.exists(p)]
        if not ps:
            return
        if len(ps) == 1:
            q = f"Delete {Path(ps[0]).name}?\n\nIt is removed from your clips folder (moved to the Recycle Bin)."
        else:
            names = "\n".join("  " + Path(x).name for x in ps[:8]) + (f"\n  ...and {len(ps) - 8} more" if len(ps) > 8 else "")
            q = f"Delete these {len(ps)} clips?\n\n{names}\n\nThey are removed from your folder (moved to the Recycle Bin)."
        if QMessageBox.question(self, "Delete clips", q) != QMessageBox.Yes:
            return
        self.ctx.releaseFiles.emit(ps)               # the viewer / editor let go of the file first (Windows locks open files)
        done, failed = delete_files(ps, self.ctx.log)
        self.ctx.toast(f"Deleted {done} clip{'s' if done != 1 else ''}." + (f" {failed} could not be deleted, see Errors." if failed else ""))
        self.ctx.clipsChanged.emit()

    def import_file(self):
        f, _ = QFileDialog.getOpenFileName(self, "Open a video", self.ctx.settings["output_dir"], "Video (*.mp4 *.mkv *.mov *.webm)")
        f and self.ctx.editClip.emit(f)

    def _open_dir(self, key):
        d = Path(self.ctx.settings[key])
        d.mkdir(parents=True, exist_ok=True)
        core.open_folder(d)

    def menu(self, pos):
        if not self.sel_paths():
            return
        m = QMenu(self)
        for text, fn in (("Edit", self.edit), ("Show in folder", self.reveal), ("Copy clip", self.copy_clip),
                         ("Copy path", self.copy_path), ("Make a GIF", self.gif), ("Save as MP3", self.mp3), ("Share link", self.share), ("Delete", self.delete)):
            m.addAction(text, fn)
        if len(self.sel_paths()) > 1:
            m.clear()
            m.addAction("Copy clips", self.copy_clip)
            m.addAction("Save as MP3", self.mp3)
            m.addAction(f"Delete {len(self.sel_paths())} clips", self.delete)
        m.exec(self.list.mapToGlobal(pos))
