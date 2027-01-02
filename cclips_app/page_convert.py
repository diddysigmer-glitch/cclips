"""Convert page: GIF maker and MP3 converter, for your clips and for any other video on the PC."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QMimeData, QRectF, QSize, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QGuiApplication, QMovie, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import (QComboBox, QFileDialog, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
                               QStackedWidget, QVBoxLayout, QWidget)

from . import core, theme
from .clip_picker import FILTER, ClipPicker
from .convert import Gif, free_path, make_gif, to_sound
from .page_clips import library
from .preview import PreviewView
from .ui_common import Ctx, Seg, SmoothScrollArea, Switch, button, card, fit_combo, muted, polish


class RangeBar(QWidget):
    """Filmstrip with two handles. Drag the handles to resize the part, drag inside to move it, click outside to look around."""
    changed = Signal(float, float)          # start, end
    seek = Signal(float)
    PAD = 10

    def __init__(self):
        super().__init__()
        self.setFixedHeight(74)
        self.setMouseTracking(True)
        self.dur, self.a, self.b, self.pos, self.longest = 0.0, 0.0, 0.0, 0.0, 60.0
        self.strip = QPixmap()
        self._grab, self._off = "", 0.0

    def load(self, dur: float):
        self.dur, self.a, self.b, self.pos, self.strip = dur, 0.0, min(4.0, dur), 0.0, QPixmap()
        self.update()

    def set_range(self, a: float, b: float, tell=True):
        a = min(max(a, 0.0), max(self.dur - 0.2, 0.0))
        b = min(max(b, a + 0.2), self.dur, a + self.longest)
        if (a, b) != (self.a, self.b):
            self.a, self.b = a, b
            tell and self.changed.emit(a, b)
        self.update()

    def _x(self, t):
        return self.PAD + t / max(self.dur, 0.001) * (self.width() - 2 * self.PAD)

    def _t(self, x):
        return min(max((x - self.PAD) / max(self.width() - 2 * self.PAD, 1) * self.dur, 0.0), self.dur)

    def paintEvent(self, _):
        t = theme.current
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        r = QRectF(self.PAD, 6, self.width() - 2 * self.PAD, self.height() - 12)
        path = QPainterPath()
        path.addRoundedRect(r, 10, 10)
        p.setClipPath(path)
        p.fillRect(r, QColor(t["panel2"]))
        if not self.strip.isNull():
            p.drawPixmap(r, self.strip, QRectF(self.strip.rect()))
        if self.dur <= 0:
            return
        xa, xb = self._x(self.a), self._x(self.b)
        p.fillRect(QRectF(r.left(), r.top(), xa - r.left(), r.height()), QColor(0, 0, 0, 165))
        p.fillRect(QRectF(xb, r.top(), r.right() - xb, r.height()), QColor(0, 0, 0, 165))
        p.setClipping(False)
        p.setPen(QPen(QColor(t["accent"]), 3))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(QRectF(xa, r.top(), max(xb - xa, 4), r.height()), 8, 8)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(t["accent"]))
        for x in (xa, xb):
            p.drawRoundedRect(QRectF(x - 5, r.center().y() - 15, 10, 30), 4, 4)
        x = self._x(self.pos)
        p.setBrush(QColor("#ffffff"))
        p.drawRoundedRect(QRectF(x - 1, r.top() - 3, 2, r.height() + 6), 1, 1)

    def mousePressEvent(self, e):
        if self.dur <= 0 or e.button() != Qt.LeftButton:
            return
        x, t = e.position().x(), self._t(e.position().x())
        da, db = abs(x - self._x(self.a)), abs(x - self._x(self.b))
        self._grab = "a" if da <= 11 and da <= db else "b" if db <= 11 else "move" if self.a < t < self.b else "seek"
        self._off = t - self.a
        self._grab == "seek" and self.seek.emit(t)

    def mouseMoveEvent(self, e):
        x, t = e.position().x(), self._t(e.position().x())
        if not (e.buttons() & Qt.LeftButton) or not self._grab:
            near = min(abs(x - self._x(self.a)), abs(x - self._x(self.b))) <= 11
            self.setCursor(Qt.SizeHorCursor if near else Qt.OpenHandCursor if self.a < t < self.b else Qt.ArrowCursor)
            return
        if self._grab == "a":
            self.set_range(min(max(t, self.b - self.longest), self.b - 0.2), self.b)
            self.seek.emit(self.a)
        elif self._grab == "b":
            self.set_range(self.a, t)
            self.seek.emit(self.b)
        elif self._grab == "move":
            n = self.b - self.a
            a = min(max(t - self._off, 0.0), self.dur - n)
            self.set_range(a, a + n)
            self.seek.emit(a)
        else:
            self.seek.emit(t)

    def mouseReleaseEvent(self, _):
        self._grab = ""


class GifTab(QWidget):
    def __init__(self, ctx: Ctx):
        super().__init__()
        self.ctx, self.path, self.info, self.job_id, self.last = ctx, "", None, "", ""
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(16)

        left = QVBoxLayout()
        left.setSpacing(12)
        row = QHBoxLayout()
        self.pick = QComboBox()
        self.pick.setMinimumWidth(200)
        self.pick.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.pick.activated.connect(lambda _i: self.pick.currentData() and self.load(self.pick.currentData()))
        row.addWidget(self.pick, 1)
        row.addWidget(button("Other video...", None, self.browse))
        left.addLayout(row)
        self.view = PreviewView()
        self.movie_lbl = QLabel()
        self.movie_lbl.setAlignment(Qt.AlignCenter)
        self.movie_lbl.setStyleSheet("background:#000; border-radius:14px;")
        self.stage = QStackedWidget()
        self.stage.addWidget(self.view)
        self.stage.addWidget(self.movie_lbl)
        left.addWidget(self.stage, 1)
        self.range = RangeBar()
        self.range.changed.connect(self._range)
        self.range.seek.connect(self._seek)
        left.addWidget(self.range)
        row = QHBoxLayout()
        self.play = button("Play", None, self.toggle)
        row.addWidget(self.play)
        self.when = muted("Pick a clip to start.", wrap=False)
        row.addWidget(self.when, 1)
        left.addLayout(row)
        root.addLayout(left, 1)

        side = SmoothScrollArea()
        side.setWidgetResizable(True)
        side.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        side.fit_width(380)
        holder = QWidget()
        col = QVBoxLayout(holder)
        col.setContentsMargins(0, 0, 8, 0)
        col.setSpacing(14)
        c, l = card("GIF")
        g = QGridLayout()
        g.setColumnStretch(1, 1)
        g.setVerticalSpacing(11)
        g.setHorizontalSpacing(12)
        self.width_cb = self._combo((("Small, 320 px", 320), ("Medium, 480 px", 480), ("Large, 640 px", 640), ("Huge, 800 px", 800), ("Like the video", 0)), 1)
        self.fps = Seg([("10", 10), ("15", 15), ("20", 20), ("25", 25), ("50", 50)], 15)
        self.speed = Seg([("0.5x", 0.5), ("1x", 1.0), ("1.5x", 1.5), ("2x", 2.0)], 1.0)
        self.limit = self._combo((("Any size", 0), ("Under 8 MB", 8), ("Under 10 MB (Discord)", 10), ("Under 25 MB", 25), ("Under 50 MB", 50)), 2)
        self.caption = QLineEdit()
        self.caption.setPlaceholderText("Text at the bottom")
        self.caption.setMaxLength(120)
        for r, (t, w) in enumerate((("Width", self.width_cb), ("Frames / s", self.fps), ("Speed", self.speed), ("File size", self.limit), ("Caption", self.caption))):
            g.addWidget(QLabel(t), r, 0)
            g.addWidget(w, r, 1)
        l.addLayout(g)
        self.boom, self.smooth = Switch("Boomerang (forwards, then backwards)"), Switch("Smooth colours")
        self.smooth.setChecked(True)
        l.addWidget(self.boom)
        l.addWidget(self.smooth)
        l.addWidget(muted("With a size limit the GIF is made smaller, a step at a time, until it fits."))
        self.go = button("Make GIF", "primary", self.make)
        self.go.setEnabled(False)
        l.addWidget(self.go)
        col.addWidget(c)
        c, l = card("Result")
        self.res = muted("Your GIF shows up here.")
        l.addWidget(self.res)
        row = QHBoxLayout()
        self.copy = button("Copy", None, self.copy_gif, "Copies the GIF file. Paste it into Discord or a folder.")
        self.show_b = button("Show in folder", None, lambda: self.last and core.reveal_in_folder(self.last))
        self.again = button("Back to video", None, self.back_to_video)
        for b in (self.copy, self.show_b, self.again):
            b.setEnabled(False)
            row.addWidget(b)
        l.addLayout(row)
        col.addWidget(c)
        col.addStretch(1)
        side.setWidget(holder)
        polish(holder)
        root.addWidget(side)

        self.player = QMediaPlayer(self)
        self.aout = QAudioOutput(self)
        self.aout.setMuted(True)
        self.player.setAudioOutput(self.aout)
        self.player.setVideoOutput(self.view.video)
        self.player.positionChanged.connect(self._pos)
        self.player.playbackStateChanged.connect(lambda _s: self.play.setText("Pause" if self.player.isPlaying() else "Play"))
        self.movie: QMovie | None = None
        ctx.jobs.changed.connect(self._job)
        ctx.clipsChanged.connect(self.refresh)
        self.refresh()

    @staticmethod
    def _combo(items, i):
        cb = QComboBox()
        for t, v in items:
            cb.addItem(t, v)
        cb.setCurrentIndex(i)
        return cb

    def refresh(self):
        self.pick.blockSignals(True)
        self.pick.clear()
        self.pick.addItem("Choose one of your clips...", "")
        for it in library(self.ctx.settings):
            self.pick.addItem(f"{Path(it['path']).stem}   \u00b7   {core.fmt_mb(it['size'])}", it["path"])
        if self.path and self.pick.findData(self.path) < 0:
            self.pick.addItem(Path(self.path).name, self.path)
        self.pick.setCurrentIndex(max(self.pick.findData(self.path), 0))
        self.pick.blockSignals(False)

    def browse(self):
        p, _ = QFileDialog.getOpenFileName(self, "Choose a video", self.ctx.settings["output_dir"], FILTER)
        p and self.load(p)

    def load(self, path: str):
        try:
            info = core.probe(self.ctx.tools, path)
            if not info["has_video"] or info["duration"] <= 0:
                raise RuntimeError("it has no picture")
        except Exception as e:  # noqa: BLE001
            self.ctx.toast(f"Could not open {Path(path).name}: {e}")
            return
        self.back_to_video()
        self.path, self.info = path, info
        self.refresh()
        self.view.set_video_size(info["width"], info["height"])
        self.range.load(info["duration"])
        self.player.setSource(QUrl.fromLocalFile(path))
        self.player.pause()
        self._range(self.range.a, self.range.b)
        self.go.setEnabled(not self.job_id)
        from .page_editor import filmstrip
        st = Path(path).stat()
        cache = core.data_dir() / "thumbs" / f"strip_{core.safe_name(f'{Path(path).stem}_{int(st.st_mtime)}_{st.st_size}')}.jpg"
        tools = self.ctx.tools
        self.ctx.run(lambda e, c: str(cache) if cache.exists() else filmstrip(tools, path, info["duration"], cache),
                     lambda f: f and self.path == path and (setattr(self.range, "strip", QPixmap(f)), self.range.update()))

    def release(self, paths):
        if self.path and any(Path(self.path) == Path(x) for x in paths):
            self.player.stop()
            self.player.setSource(QUrl())
            self.path, self.info = "", None
            self.range.load(0)
            self.go.setEnabled(False)

    def _range(self, a, b):
        self.when.setText(f"{core.fmt_time(a, ms=True)} to {core.fmt_time(b, ms=True)}   \u00b7   {b - a:.1f} s")

    def _seek(self, t):
        self.back_to_video()
        self.player.setPosition(int(t * 1000))
        self.range.pos = t
        self.range.update()

    def _pos(self, ms):
        t = ms / 1000
        self.range.pos = t
        self.range.update()
        if self.player.isPlaying() and (t >= self.range.b or t < self.range.a - 0.3):       # loop the chosen part, like the GIF will
            self.player.setPosition(int(self.range.a * 1000))

    def toggle(self):
        if not self.path:
            return
        self.back_to_video()
        if self.player.isPlaying():
            self.player.pause()
        else:
            self.player.setPlaybackRate(self.speed.value())
            self.player.setPosition(int(self.range.a * 1000))
            self.player.play()

    def stop(self):
        self.player.pause()
        self.movie and self.movie.setPaused(True)

    def back_to_video(self):
        if self.movie:
            self.movie.stop()
            self.movie_lbl.clear()
            self.movie.deleteLater()
            self.movie = None
        self.stage.setCurrentWidget(self.view)
        self.again.setEnabled(False)

    def make(self):
        if not self.path or self.job_id:
            return
        self.player.pause()
        folder = Path(self.ctx.settings["output_dir"]) / "GIFs"
        out = free_path(folder, Path(self.path).stem, ".gif", {Path(j.out) for j in self.ctx.jobs.active() if j.out})
        g = Gif(self.path, str(out), self.range.a, self.range.b - self.range.a, self.width_cb.currentData(), self.fps.value(), self.speed.value(),
                256, self.smooth.isChecked(), self.boom.isChecked(), self.caption.text().strip(), float(self.limit.currentData()))
        if g.boomerang and g.length > 10:
            self.ctx.toast("Boomerang works for up to 10 seconds. Pick a shorter part.")
            return
        tools = self.ctx.tools
        self.job_id = "..."
        self.job_id = self.ctx.jobs.submit(f"GIF: {out.stem}", "gif", lambda emit, cancel: make_gif(tools, g, emit, cancel), heavy=False, out=str(out),
                                           on_done=lambda r: self._done(str(out), r)).id
        self.go.setEnabled(False)
        self._job()

    def _job(self):
        j = self.ctx.jobs.get(self.job_id) if self.job_id else None
        if not j:
            return
        if j.status in ("queued", "running"):
            self.go.setText(f"Making it...  {int(j.progress * 100)}%")
            return
        self.job_id = ""
        self.go.setText("Make GIF")
        self.go.setEnabled(bool(self.path))
        if j.status == "failed":
            self.res.setText("That did not work: " + j.message[-200:])

    def _done(self, out: str, r: dict):
        self.last = out
        self.res.setText(f"{Path(out).name}\n{core.fmt_mb(r['size'])}   \u00b7   {r['width']} px wide   \u00b7   {r['fps']:.0f} frames / s"
                         + ("" if r["met_target"] else "\nIt could not get under the limit. Pick a shorter part."))
        for b in (self.copy, self.show_b):
            b.setEnabled(True)
        self.back_to_video()
        self.movie = QMovie(out)
        self.movie.jumpToFrame(0)
        size = self.movie.currentPixmap().size()
        if size.isValid() and not size.isEmpty():
            self.movie.setScaledSize(size.scaled(self.stage.size() - QSize(20, 20), Qt.KeepAspectRatio))
        self.movie_lbl.setMovie(self.movie)
        self.stage.setCurrentWidget(self.movie_lbl)
        self.again.setEnabled(True)
        self.isVisible() and self.movie.start()
        self.ctx.toast(f"GIF ready: {Path(out).name}  ({core.fmt_mb(r['size'])})")

    def copy_gif(self):
        if self.last and Path(self.last).exists():
            md = QMimeData()
            md.setUrls([QUrl.fromLocalFile(self.last)])
            QGuiApplication.clipboard().setMimeData(md)
            self.ctx.toast("GIF copied. Paste it into Discord or a folder.")


class SoundTab(QWidget):
    def __init__(self, ctx: Ctx):
        super().__init__()
        self.ctx = ctx
        self.setAcceptDrops(True)
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(16)
        left = QVBoxLayout()
        left.setSpacing(12)
        self.go = button("Convert", "primary", self.start)
        left.addWidget(muted("Click the clips you want the sound of, or add any other video (MP4, MKV, MOV, WebM, AVI...)."))
        self.files = ClipPicker(ctx)
        self.files.changed.connect(self._count)
        left.addWidget(self.files, 1)
        root.addLayout(left, 1)

        side = QWidget()
        side.setFixedWidth(400)
        col = QVBoxLayout(side)
        col.setContentsMargins(0, 0, 0, 0)
        c, l = card("Sound file")
        g = QGridLayout()
        g.setColumnStretch(1, 1)
        g.setVerticalSpacing(11)
        g.setHorizontalSpacing(12)
        self.fmt = Seg([("MP3", "mp3"), ("M4A", "m4a"), ("WAV", "wav")], "mp3")
        self.fmt.changed.connect(lambda v: self.kbps.setEnabled(v != "wav"))
        self.kbps = GifTab._combo((("320 kb/s, best", 320), ("256 kb/s", 256), ("192 kb/s, recommended", 192), ("128 kb/s, small", 128), ("96 kb/s, smallest", 96)), 2)
        self.which = GifTab._combo((("Everything mixed", "mix"), ("Game sound only", "Desktop"), ("Microphone only", "Mic"), ("Every track as its own file", "each")), 0)
        self.dir = QLineEdit()
        self.dir.setPlaceholderText("Same folder as each video")
        for r, (t, w) in enumerate((("Format", self.fmt), ("Quality", self.kbps), ("Sound", self.which), ("Save to", self.dir))):
            g.addWidget(QLabel(t), r, 0)
            g.addWidget(w, r, 1)
        l.addLayout(g)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(button("Choose folder...", None, self._folder))
        l.addLayout(row)
        self.even = Switch("Even out the loudness")
        l.addWidget(self.even)
        l.addWidget(muted("Game sound and microphone are separate only in clips recorded with cclips. Other videos use the sound they have."))
        l.addWidget(self.go)
        col.addWidget(c)
        col.addStretch(1)
        root.addWidget(side)
        for cb in (self.kbps, self.which):
            fit_combo(cb, 300)
        self._count()

    def add(self, paths):
        self.files.add(paths)

    def _folder(self):
        d = QFileDialog.getExistingDirectory(self, "Where should the sound files go?", self.dir.text() or str(Path.home()))
        d and self.dir.setText(d)

    def _count(self):
        n = self.files.count()
        self.go.setText(f"Convert {n} video{'s' if n != 1 else ''}" if n else "Pick a video to convert")
        self.go.setEnabled(n > 0)

    def dragEnterEvent(self, e):
        e.mimeData().hasUrls() and e.acceptProposedAction()

    def dropEvent(self, e):
        self.add([u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()])

    def start(self):
        if not self.ctx.tools:
            self.ctx.toast("ffmpeg is needed first (Settings > ffmpeg).")
            return
        tools, fmt, kbps, which, even = self.ctx.tools, self.fmt.value(), self.kbps.currentData(), self.which.currentData(), self.even.isChecked()
        picked = self.files.paths()
        n = len(picked)
        for src in picked:
            folder = Path(self.dir.text().strip()) if self.dir.text().strip() else Path(src).parent
            out = free_path(folder, Path(src).stem, "." + fmt, {Path(j.out) for j in self.ctx.jobs.active() if j.out})
            self.ctx.jobs.submit(f"{fmt.upper()}: {Path(src).name}", "sound",
                                 lambda emit, cancel, src=src, out=out: to_sound(tools, src, str(out), fmt, kbps, which, even, progress=emit, cancel=cancel),
                                 heavy=False, out=str(out), on_done=self._done)
        self.files.clear()
        self._count()
        self.ctx.toast(f"Converting {n} video{'s' if n != 1 else ''}. Follow it on the Queue page.")

    def _done(self, r):
        names = [Path(x).name for x in r["outs"]]
        self.ctx.toast(f"Ready: {names[0]}" + (f" and {len(names) - 1} more" if len(names) > 1 else "") + f"  ({core.fmt_mb(r['size'])})")


class ConvertPage(QWidget):
    def __init__(self, ctx: Ctx):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(14)
        row = QHBoxLayout()
        self.tab = Seg([("GIF maker", "gif"), ("Video to MP3", "mp3")], "gif")
        self.tab.changed.connect(self.open_tab)
        row.addWidget(self.tab)
        row.addStretch(1)
        lay.addLayout(row)
        self.gif, self.sound = GifTab(ctx), SoundTab(ctx)
        self.stack = QStackedWidget()
        self.stack.addWidget(self.gif)
        self.stack.addWidget(self.sound)
        lay.addWidget(self.stack, 1)

    def open_tab(self, which: str):
        self.tab.set(which)
        self.stack.setCurrentWidget(self.gif if which == "gif" else self.sound)
        which != "gif" and self.gif.stop()

    def release(self, paths):
        self.gif.release(paths)

    def hideEvent(self, e):
        self.gif.stop()
        super().hideEvent(e)
