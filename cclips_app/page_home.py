"""Home: big action tiles, recent clips, active jobs, recent projects and exports."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFontMetrics, QLinearGradient, QPainter, QPainterPath, QPixmap, QRadialGradient
from PySide6.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from . import core, icons, theme
from .page_clips import library, make_thumb
from .page_queue import JobList
from .ui_common import Ctx, Tile, button, card, muted, rounded, SmoothScrollArea


class Hero(QFrame):
    """The banner: what cclips is doing right now, the three main buttons, and the mascot."""

    def __init__(self, act):
        super().__init__()
        self.setFixedHeight(264)
        self.live = ""                       # "" | "on" | "rec"
        f = core.asset("mascot.png")
        self.pm = QPixmap(str(f)) if f.exists() else QPixmap()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(34, 30, 34, 30)
        lay.setSpacing(6)
        self.tag = QLabel("")
        self.tag.setObjectName("live")
        self.head = QLabel("")
        self.head.setStyleSheet("font-size:34px; font-weight:800; color:#ffffff;")
        self.sub = QLabel("")
        self.sub.setStyleSheet("font-size:14px; color:rgba(255,255,255,0.72);")
        lay.addWidget(self.tag)
        lay.addWidget(self.head)
        lay.addWidget(self.sub)
        lay.addStretch(1)
        row = QHBoxLayout()
        row.setSpacing(10)
        self.main = button("", "hero", lambda: act("save_clip" if self.live else "toggle_buffer"))
        self.rec = button("", "glass", lambda: act("toggle_record"))
        self.off = button("Turn replay off", "glass", lambda: act("toggle_buffer"))
        for b in (self.main, self.rec, self.off):
            b.setIconSize(QSize(18, 18))
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        self._was = None

    def set_state(self, on: bool, rec: bool, rec_time: str, secs: int, k_clip: str, k_rec: str):
        now = (on, rec, rec_time, secs, k_clip, k_rec, theme.current["accent"])
        if now == self._was:
            return
        self._was = now
        self.live = "rec" if rec else "on" if on else ""
        length = f"{secs // 60} min {secs % 60} s" if secs >= 60 and secs % 60 else f"{secs // 60} min" if secs >= 60 else f"{secs} s"
        self.tag.setText(f"\u25cf  RECORDING  {rec_time}" if rec else "\u25cf  REPLAY IS ON" if on else "\u25cf  REPLAY IS OFF")
        self.tag.setStyleSheet(f"color:{'#ff5d6c' if rec else theme.GOOD if on else 'rgba(255,255,255,0.55)'};")
        self.head.setText("We're rolling." if rec else "Something good happen?" if on else "Ready to clip?")
        self.sub.setText(f"Everything is being recorded. {k_rec} stops it and saves the file." if rec else
                         f"Press {k_clip} in game to keep the last {length}." if on else
                         f"Turn replay on, play, and press {k_clip} when something happens.")
        oa = theme.current["on_accent"]
        self.main.setText(f"Save clip   {k_clip}" if on else "Turn replay on")
        self.main.setIcon(icons.icon("save" if on else "play", oa))
        self.rec.setText(f"Stop recording   {k_rec}" if rec else f"Record   {k_rec}")
        self.rec.setIcon(icons.icon("stop" if rec else "record", "#ffffff"))
        self.off.setIcon(icons.icon("stop", "#ffffff"))
        self.off.setVisible(on and not rec)
        self.update()

    def paintEvent(self, _):
        t = theme.current
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        r = QRectF(self.rect())
        path = QPainterPath()
        path.addRoundedRect(r, 24, 24)
        p.setClipPath(path)
        dark = "#0e0e11"
        g = QLinearGradient(r.topLeft(), r.topRight())
        g.setColorAt(0, QColor(theme.mix(dark, t["accent"], 0.10)))
        g.setColorAt(1, QColor(theme.mix(dark, t["accent"], 0.34)))
        p.fillRect(r, g)
        glow = QRadialGradient(r.right() - 250, r.bottom() - 60, 380)
        a = QColor(t["accent"])
        a.setAlpha(150)
        glow.setColorAt(0, a)
        a.setAlpha(0)
        glow.setColorAt(1, a)
        p.fillRect(r, glow)
        if not self.pm.isNull() and r.width() > 700:
            h = r.height() * 1.20                     # sized so the chain and pendant are fully visible
            w = h * self.pm.width() / self.pm.height()
            p.drawPixmap(QRectF(r.right() - w - 10, 8, w, h), self.pm, QRectF(self.pm.rect()))


class ClipCard(QFrame):
    def __init__(self, ctx: Ctx, item: dict):
        super().__init__()
        self.ctx, self.path, self.size_txt = ctx, item["path"], core.fmt_mb(item["size"])
        self.setObjectName("tile")
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedWidth(210)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(4)
        self.thumb = QLabel()
        self.thumb.setFixedSize(194, 109)
        self.thumb.setPixmap(rounded(QPixmap(), 194, 109, 10, size=self.size_txt))
        lay.addWidget(self.thumb)
        name = QLabel()
        name.setStyleSheet("font-weight:600;")
        name.setMaximumWidth(194)
        f = name.font()
        f.setPixelSize(13)
        f.setBold(True)
        name.setText(QFontMetrics(f).elidedText(Path(item["path"]).stem, Qt.ElideRight, 186))
        lay.addWidget(name)
        import time
        ago = max(0, time.time() - item["mtime"])
        when = f"{int(ago // 60)} min ago" if ago < 3600 else f"{int(ago // 3600)} h ago" if ago < 86400 else f"{int(ago // 86400)} d ago"
        lay.addWidget(muted(f"{when}  \u00b7  {core.fmt_mb(item['size'])}"))

    def set_thumb(self, path: str, dur: float = 0):
        pm = QPixmap(path)
        if not pm.isNull():
            self.thumb.setPixmap(rounded(pm, 194, 109, 10, core.fmt_time(dur) if dur else "", size=self.size_txt))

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

        act = ctx.action.emit
        self.hero = Hero(act)
        col.addWidget(self.hero)
        self.tiles = [Tile("Screenshot", "Whole screen or an area", lambda: act("screenshot"), "camera"),
                      Tile("New edit", "Trim, split, add text", lambda: act("new_edit"), "editor"),
                      Tile("Compress", "Hit an exact file size", lambda: act("compress"), "compress"),
                      Tile("Make a GIF", "From a clip or any video", lambda: ctx.gotoPage.emit("convert"), "gif"),
                      Tile("Open project", "Pick up where you left off", lambda: act("open_project"), "project"),
                      Tile("Clips folder", "See your saved files", lambda: act("open_folder"), "folder")]
        g = QGridLayout()
        g.setSpacing(12)
        for i, tl in enumerate(self.tiles):
            g.addWidget(tl, 0, i)
            g.setColumnStretch(i, 1)
        col.addLayout(g)

        c, l = card()
        top = QHBoxLayout()
        t = QLabel("Recent clips")
        t.setObjectName("h2")
        top.addWidget(t, 1)
        top.addWidget(button("All clips", None, lambda: ctx.gotoPage.emit("clips")))
        l.addLayout(top)
        self.clips_row = QHBoxLayout()
        self.clips_row.setSpacing(10)
        self.clips_empty = muted("No clips yet. Turn replay on and press your clip key in game.", wrap=False)
        self.clips_row.addWidget(self.clips_empty)
        self.clips_row.addStretch(1)
        l.addLayout(self.clips_row)
        col.addWidget(c)

        two = QHBoxLayout()
        two.setSpacing(14)
        c, l = card("Active jobs")
        l.addWidget(JobList(ctx, lambda j: j.status in ("queued", "running"), True, 4, "Nothing running."))
        l.addWidget(button("Open queue", None, lambda: ctx.gotoPage.emit("queue")))
        l.addStretch(1)
        two.addWidget(c, 1)
        c, l = card("Recent exports")
        self.exports = QVBoxLayout()
        l.addLayout(self.exports)
        l.addStretch(1)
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
    def set_state(self, buffer_on: bool, recording: bool, rec_time: str = ""):
        s = self.ctx.settings
        clip, rec = s["hotkey"].upper(), s["record_hotkey"].upper()
        if s["hold_record"]:
            rec = f"Hold {clip}"
        self.hero.set_state(buffer_on, recording, rec_time, int(s["buffer_seconds"]), clip, rec)

    def retheme(self):
        for t in self.tiles:
            t.retheme()

    # ------------------------------------------------------------------ content
    def showEvent(self, e):
        super().showEvent(e)
        self.refresh()

    def _clear(self, lay):
        while lay.count():
            w = lay.takeAt(0).widget()
            w and (w.hide(), w.deleteLater())

    def refresh(self):
        s = self.ctx.settings
        items = library(s)[:5]
        for i in reversed(range(self.clips_row.count())):
            w = self.clips_row.itemAt(i).widget()
            if isinstance(w, ClipCard):
                self.clips_row.takeAt(i)
                w.hide()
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
                self._cards[m["path"]].set_thumb(m["thumb"], m.get("duration") or 0)
            except RuntimeError:
                pass
