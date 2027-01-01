"""Home: big action tiles, recent clips, active jobs, recent projects and exports."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from . import core
from .page_clips import library, make_thumb
from .page_queue import JobList
from .ui_common import Ctx, Tile, button, card, h2, muted, SmoothScrollArea


class ClipCard(QFrame):
    def __init__(self, ctx: Ctx, item: dict):
        super().__init__()
        self.ctx, self.path = ctx, item["path"]
        self.setObjectName("tile")
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedWidth(210)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(4)
        self.thumb = QLabel()
        self.thumb.setFixedSize(194, 109)
        self.thumb.setAlignment(Qt.AlignCenter)
        self.thumb.setStyleSheet("background:#000; border-radius:8px;")
        lay.addWidget(self.thumb)
        name = QLabel(Path(item["path"]).name)
        name.setStyleSheet("font-weight:600;")
        name.setMaximumWidth(194)
        fm = name.fontMetrics()
        name.setText(fm.elidedText(Path(item["path"]).name, Qt.ElideMiddle, 190))
        lay.addWidget(name)
        import time
        ago = max(0, time.time() - item["mtime"])
        when = f"{int(ago // 60)} min ago" if ago < 3600 else f"{int(ago // 3600)} h ago" if ago < 86400 else f"{int(ago // 86400)} d ago"
        lay.addWidget(muted(f"{when}  \u00b7  {core.fmt_size(item['size'])}"))

    def set_thumb(self, path: str):
        pm = QPixmap(path)
        if not pm.isNull():
            self.thumb.setPixmap(pm.scaled(QSize(194, 109), Qt.KeepAspectRatio, Qt.SmoothTransformation))

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.ctx.watchClip.emit(self.path)


class HomePage(QWidget):
    def __init__(self, ctx: Ctx):
        super().__init__()
        self.ctx = ctx
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        sc = SmoothScrollArea()
        sc.setWidgetResizable(True)
        sc.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        outer.addWidget(sc)
        holder = QWidget()
        col = QVBoxLayout(holder)
        col.setContentsMargins(0, 0, 10, 0)
        col.setSpacing(14)
        sc.setWidget(holder)

        head = QVBoxLayout()
        t = QLabel("Ready to clip?")
        t.setStyleSheet("font-size:22px; font-weight:800;")
        head.addWidget(t)
        head.addWidget(muted("Clip, edit and compress. Everything stays on this PC."))
        col.addLayout(head)

        act = ctx.action.emit
        self.t_buf = Tile("Start instant replay", "Keep the last moments ready to save", lambda: act("toggle_buffer"))
        self.t_save = Tile("Save replay", "Turn instant replay on first", lambda: act("save_clip"))
        self.t_rec = Tile("Record", "Desktop or game, with audio", lambda: act("toggle_record"))
        self.t_shot = Tile("Screenshot", "PNG of your screen", lambda: act("screenshot"))
        tiles = [self.t_buf, self.t_save, self.t_rec, self.t_shot,
                 Tile("New edit", "Trim, split, text and export", lambda: act("new_edit")),
                 Tile("Open project", "Browse .cclips projects", lambda: act("open_project")),
                 Tile("Compress", "Hit a file size or quality", lambda: act("compress")),
                 Tile("Open clips folder", "See your saved files", lambda: act("open_folder"))]
        g = QGridLayout()
        g.setSpacing(10)
        for i, tl in enumerate(tiles):
            g.addWidget(tl, i // 4, i % 4)
        for c in range(4):
            g.setColumnStretch(c, 1)
        col.addLayout(g)

        c, l = card("Recent clips")
        top = QHBoxLayout()
        top.addStretch(1)
        top.addWidget(button("All clips", None, lambda: ctx.gotoPage.emit("clips")))
        l.addLayout(top)
        self.clips_row = QHBoxLayout()
        self.clips_row.setSpacing(10)
        self.clips_empty = muted("No clips yet. Start instant replay and press your save hotkey.")
        self.clips_row.addWidget(self.clips_empty)
        self.clips_row.addStretch(1)
        l.addLayout(self.clips_row)
        col.addWidget(c)

        two = QHBoxLayout()
        two.setSpacing(14)
        c, l = card("Active jobs")
        l.addWidget(JobList(ctx, lambda j: j.status in ("queued", "running"), True, 4, "Nothing running."))
        l.addWidget(button("Open queue", None, lambda: ctx.gotoPage.emit("queue")))
        two.addWidget(c, 1)
        c, l = card("Recent exports")
        self.exports = QVBoxLayout()
        l.addLayout(self.exports)
        two.addWidget(c, 1)
        col.addLayout(two)

        c, l = card("Recent projects")
        self.projects = QVBoxLayout()
        l.addLayout(self.projects)
        col.addWidget(c)
        col.addStretch(1)

        ctx.clipsChanged.connect(self.refresh)
        ctx.jobs.jobFinished.connect(lambda *_: self.refresh())
        ctx.projectsChanged.connect(self.refresh)
        self._cards: dict[str, ClipCard] = {}

    # ------------------------------------------------------------------ state from the main window
    def set_state(self, buffer_on: bool, recording: bool, rec_text: str = ""):
        self.t_buf.set_text("Stop instant replay" if buffer_on else "Start instant replay",
                            "Replay is on, clips are ready" if buffer_on else "Keep the last moments ready to save")
        self.t_save.set_text(hint="Save the last moments now" if buffer_on else "Turn instant replay on first")
        self.t_save.set_off(not buffer_on)
        self.t_rec.set_text("Stop recording" if recording else "Record", rec_text if recording else "Desktop or game, with audio")

    # ------------------------------------------------------------------ content
    def showEvent(self, e):
        super().showEvent(e)
        self.refresh()

    def _clear(self, lay):
        while lay.count():
            w = lay.takeAt(0).widget()
            w and w.deleteLater()

    def refresh(self):
        s = self.ctx.settings
        items = library(s)[:5]
        for i in reversed(range(self.clips_row.count())):
            w = self.clips_row.itemAt(i).widget()
            if isinstance(w, ClipCard):
                self.clips_row.takeAt(i)
                w.deleteLater()
        self.clips_empty.setVisible(not items)
        self._cards = {}
        for n, it in enumerate(items):
            cc = ClipCard(self.ctx, it)
            self.clips_row.insertWidget(n, cc)
            self._cards[it["path"]] = cc
        tools = self.ctx.tools
        if items and tools:
            self.ctx.run(lambda emit, cancel: [emit(make_thumb(tools, it["path"], it["mtime"])) for it in items] and None,
                         partial=self._thumb)
        # exports
        self._clear(self.exports)
        done = self.ctx.jobs.recent_done(5)
        if not done:
            self.exports.addWidget(muted("Finished exports and compressions appear here."))
        for j in done:
            self.exports.addWidget(button(f"{Path(j.out).name}   \u00b7   {j.message}", None, lambda _=False, p=j.out: self.ctx.editClip.emit(p)))
        # projects
        self._clear(self.projects)
        rec = [p for p in s.get("recent_projects", []) if Path(p).exists()][:5]
        if not rec:
            self.projects.addWidget(muted("Projects you save in the editor appear here."))
        for p in rec:
            self.projects.addWidget(button(Path(p).name, None, lambda _=False, p=p: self.ctx.openProject.emit(p)))

    def _thumb(self, m):
        if isinstance(m, dict) and m.get("thumb") and m["path"] in self._cards:
            try:
                self._cards[m["path"]].set_thumb(m["thumb"])
            except RuntimeError:
                pass
