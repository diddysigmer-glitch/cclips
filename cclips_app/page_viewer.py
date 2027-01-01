"""Watch a clip full-size with nothing over the picture. An Edit button sits at the bottom right."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QTimer, QUrl, Qt
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import QHBoxLayout, QLabel, QSlider, QVBoxLayout, QWidget

from .ui_common import Ctx, button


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
        self.pos = QSlider(Qt.Horizontal)
        self.pos.setRange(0, 1000)
        self.pos.sliderMoved.connect(lambda v: self.player.setPosition(int(v / 1000 * max(self.player.duration(), 1))))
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
            self.player.setPosition(max(0, self.player.position() + (5000 if k == Qt.Key_Right else -5000)))
        else:
            super().keyPressEvent(e)

    def hideEvent(self, e):
        self.player.pause()
        super().hideEvent(e)
