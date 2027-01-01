"""Watch a clip full-size with nothing over the picture. An Edit button sits at the bottom right."""
from __future__ import annotations

import hashlib
from pathlib import Path

from PySide6.QtCore import QTimer, QUrl, Qt, Signal
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import QHBoxLayout, QLabel, QSlider, QStyle, QVBoxLayout, QWidget

from . import core
from .ui_common import Ctx, button


class SeekSlider(QSlider):
    """A slider where clicking anywhere jumps there (a plain QSlider only pages toward the click)."""
    jumped = Signal(int)

    def _val(self, e):
        x = e.position().x() if hasattr(e, "position") else e.x()
        return QStyle.sliderValueFromPosition(self.minimum(), self.maximum(), int(x), max(self.width(), 1))

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            v = self._val(e)
            self.setValue(v)
            self.jumped.emit(v)
            self.setSliderDown(True)
            e.accept()
        else:
            super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self.isSliderDown():
            v = self._val(e)
            self.setValue(v)
            self.jumped.emit(v)
            e.accept()
        else:
            super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        if self.isSliderDown():
            self.setSliderDown(False)
            e.accept()
        else:
            super().mouseReleaseEvent(e)


def _t(ms: int) -> str:
    s = max(0, int(ms / 1000))
    return f"{s // 60}:{s % 60:02d}"


class ViewerPage(QWidget):
    def __init__(self, ctx: Ctx):
        super().__init__()
        self.ctx, self.path = ctx, ""
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        self.video = QVideoWidget()
        self.video.setStyleSheet("background:#000;")
        self.video.setCursor(Qt.PointingHandCursor)
        self.video.mousePressEvent = lambda e: self.toggle()
        lay.addWidget(self.video, 1)

        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.player.setAudioOutput(self.audio)
        self.player.setVideoOutput(self.video)

        bar = QHBoxLayout()
        bar.setContentsMargins(4, 0, 4, 2)
        bar.setSpacing(10)
        self.back = button("\u2190  Back", None, self.close_viewer, "Back to your clips (Esc)")
        self.play = button("Pause", "primary", self.toggle, "Play / pause (Space)")
        self.play.setMinimumWidth(84)
        self.pos = SeekSlider(Qt.Horizontal)
        self.pos.setRange(0, 1000)
        self.pos.jumped.connect(self._seek_to)
        self.time = QLabel("0:00 / 0:00")
        self.time.setMinimumWidth(92)
        self.vol = QSlider(Qt.Horizontal)
        self.vol.setRange(0, 100)
        self.vol.setValue(80)
        self.vol.setFixedWidth(90)
        self.vol.valueChanged.connect(lambda v: self.audio.setVolume(v / 100))
        self.audio.setVolume(0.8)
        self.edit = button("Edit", "primary", self.to_editor, "Open this clip in the editor (E)")
        self.edit.setMinimumWidth(96)
        for w in (self.back, self.play):
            bar.addWidget(w)
        bar.addWidget(self.pos, 1)
        bar.addWidget(self.time)
        bar.addWidget(QLabel("Vol"))
        bar.addWidget(self.vol)
        bar.addWidget(self.edit)            # bottom right
        lay.addLayout(bar)

        self.player.positionChanged.connect(self._pos)
        self.player.durationChanged.connect(lambda _d: self._pos(self.player.position()))
        self.player.playbackStateChanged.connect(lambda _s: self.play.setText("Pause" if self.player.isPlaying() else "Play"))
        self.player.mediaStatusChanged.connect(self._status)
        self.setFocusPolicy(Qt.StrongFocus)

    def show_clip(self, path: str):
        self.path = path
        self.player.setSource(QUrl.fromLocalFile(str(Path(path))))
        self.player.play()
        self.setFocus()
        self._maybe_mixed_preview(path)

    def _maybe_mixed_preview(self, path: str):
        """Players only play the first audio track. Older clips keep game and mic on separate tracks, so for those a quick
        video-copy + mixed-audio preview is made in the background and swapped in (same position) as soon as it is ready."""
        tools = self.ctx.tools
        if not tools:
            return

        def work(emit, cancel):
            info = core.probe(tools, path)
            if info.get("n_audio", len(info["audio"])) < 2 or info.get("mix_index") is not None or len(info["audio"]) < 2:
                return None
            st = Path(path).stat()
            d = core.data_dir() / "preview"
            d.mkdir(parents=True, exist_ok=True)
            out = d / (hashlib.md5(f"{path}|{st.st_mtime_ns}|{st.st_size}".encode()).hexdigest() + ".mp4")
            if out.exists() and out.stat().st_size > 1024:
                return str(out)
            n = len(info["audio"])
            ins = "".join(f"[0:a:{a['index']}]" for a in info["audio"])
            norm = ":normalize=0" if core.filter_has_option(tools.ffmpeg, "amix", "normalize") else ""
            tmp = out.with_suffix(".part.mp4")
            cmd = [tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", path, "-filter_complex",
                   f"{ins}amix=inputs={n}:duration=longest{norm},alimiter=limit=0.97[m]", "-map", "0:v:0", "-map", "[m]",
                   "-c:v", "copy", "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(tmp)]
            r = core.run(cmd, timeout=900)
            if r.returncode or not tmp.exists():
                return None
            tmp.replace(out)
            for old in sorted(d.glob("*.mp4"), key=lambda x: x.stat().st_mtime)[:-20]:      # keep the cache small
                try:
                    old.unlink()
                except OSError:
                    pass
            return str(out)

        def done(res):
            if not res or self.path != path:
                return
            pos, playing = self.player.position(), self.player.isPlaying()
            self.player.setSource(QUrl.fromLocalFile(res))
            self.player.setPosition(pos)
            self.player.play() if playing else self.player.pause()

        self.ctx.run(work, done)

    def _seek_to(self, v: int):
        d = self.player.duration()
        if d > 0:
            self.player.setPosition(int(v / 1000 * d))

    def _pos(self, ms):
        d = max(self.player.duration(), 1)
        if not self.pos.isSliderDown():
            self.pos.blockSignals(True)
            self.pos.setValue(int(ms / d * 1000))
            self.pos.blockSignals(False)
        self.time.setText(f"{_t(ms)} / {_t(self.player.duration())}")

    def _status(self, st):
        if st == QMediaPlayer.EndOfMedia:
            self.player.setPosition(0)
            self.player.pause()

    def toggle(self):
        self.player.pause() if self.player.isPlaying() else self.player.play()

    def release(self, paths):
        """Let go of the file (Windows cannot delete a file that is still open)."""
        if self.path and any(Path(self.path) == Path(x) for x in paths):
            self.player.stop()
            self.player.setSource(QUrl())
            self.path = ""

    def stop(self):
        self.player.pause()

    def close_viewer(self):
        self.stop()
        self.ctx.gotoPage.emit("clips")

    def to_editor(self):
        self.stop()
        p = self.path
        p and self.ctx.editClip.emit(p)

    def keyPressEvent(self, e):
        k = e.key()
        if k == Qt.Key_Space:
            self.toggle()
        elif k == Qt.Key_E:
            self.to_editor()
        elif k == Qt.Key_Escape:
            self.close_viewer()
        elif k in (Qt.Key_Left, Qt.Key_Right):
            d = self.player.duration()
            t = self.player.position() + (5000 if k == Qt.Key_Right else -5000)
            self.player.setPosition(max(0, min(t, d - 100 if d > 100 else t)))
        else:
            super().keyPressEvent(e)

    def hideEvent(self, e):
        self.player.pause()
        super().hideEvent(e)
