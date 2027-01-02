"""Editor: trim, split, mix desktop + mic audio, compress to a target size."""
from __future__ import annotations

import json
import math
import shutil
import os
import time
from pathlib import Path

import subprocess
from array import array

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QKeySequence, QPixmap, QShortcut
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import (QColorDialog, QComboBox, QDialog, QFileDialog, QGridLayout,
                               QHBoxLayout, QHeaderView, QLabel, QFrame, QLineEdit, QListWidget, QMenu, QMessageBox, QProgressBar,
                               QApplication, QScrollBar, QStackedWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from . import core, theme
from .export import Job, Layer, Track, make_plan, run_export
from .preview import PreviewView
from .ui_common import (Ctx, IconButton, Seg, Slider, SliderField, SmoothScrollArea, Switch, Timeline, button, card, h2, muted,
                        polish)

PROJECT_EXT = ".cclips"


class BitrateGuide(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Audio bitrate guide")
        self.resize(760, 420)
        lay = QVBoxLayout(self)
        lay.addWidget(h2("Which audio bitrate should I use?"))
        lay.addWidget(muted("AAC audio. Bitrate is per audio track, so a mixed clip (desktop + mic merged) uses one track's worth. "
                            "Higher is not always better: for clips, 128 to 160 kbps already sounds transparent to most people."))
        t = QTableWidget(len(core.AUDIO_BITRATES), 4)
        t.setHorizontalHeaderLabels(["Bitrate", "Best for", "What to expect", "Size per minute"])
        t.verticalHeader().hide()
        t.setEditTriggers(QTableWidget.NoEditTriggers)
        t.setWordWrap(True)
        for r, (k, title, text) in enumerate(core.AUDIO_BITRATES):
            for c, v in enumerate((f"{k} kbps", title, text, f"{core.mb_per_min(k):.2f} MB")):
                it = QTableWidgetItem(v)
                if k in (128, 160):
                    it.setForeground(__import__("PySide6.QtGui", fromlist=["QColor"]).QColor(theme.GOOD))
                t.setItem(r, c, it)
        hh = t.horizontalHeader()
        hh.setSectionResizeMode(2, QHeaderView.Stretch)
        hh.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        t.resizeRowsToContents()
        lay.addWidget(t, 1)
        lay.addWidget(muted("Rule of thumb: record at 160, share at 128. Drop to 96 or 64 only when you are squeezing a long clip under a tight upload limit, "
                            "so more of the size budget goes to video. \"Auto\" does that for you."))
        lay.addWidget(button("Close", "primary", self.accept))


def audio_peaks(tools, path: str, index: int, per_sec: int = 25) -> list:
    """Loudness envelope of one audio track (0..1 per 1/per_sec s). Runs ffmpeg at low priority; called from a worker thread."""
    rate = 4000
    cmd = [tools.ffmpeg, "-v", "error", "-i", path, "-map", f"0:a:{index}", "-ac", "1", "-ar", str(rate), "-f", "s16le", "-"]
    r = subprocess.run(cmd, capture_output=True, creationflags=core.NOWIN | core.prio_flags("idle"), timeout=600)
    a = array("h")
    a.frombytes(r.stdout[: len(r.stdout) // 2 * 2])
    chunk = rate // per_sec
    peaks = [max(max(a[i:i + chunk]), -min(a[i:i + chunk])) for i in range(0, len(a) - chunk + 1, chunk)] if len(a) >= chunk else []
    top = max(peaks) if peaks else 0
    if top <= 0:
        return [0.0] * len(peaks)
    return [min((v / top) ** 0.7, 1.0) for v in peaks]      # gentle curve so quiet parts stay visible


def filmstrip(tools, path: str, dur: float, cache: Path) -> str:
    """One JPEG with evenly spaced frames of the whole clip, used as the video lane background."""
    n = max(8, min(48, int(round(dur / 2))))
    cache.parent.mkdir(parents=True, exist_ok=True)
    cmd = [tools.ffmpeg, "-v", "error", "-y", "-i", path, "-an", "-vf",
           f"fps={n}/{max(dur, 0.1):.3f},scale=-2:96,tile={n}x1", "-frames:v", "1", "-q:v", "6", str(cache)]
    subprocess.run(cmd, capture_output=True, creationflags=core.NOWIN | core.prio_flags("idle"), timeout=600)
    return str(cache) if cache.exists() else ""


class EditorPage(QWidget):
    def __init__(self, ctx: Ctx):
        super().__init__()
        self.ctx, self.path, self.info = ctx, None, None
        self.player = QMediaPlayer(self)
        self.aout = QAudioOutput(self)
        self.player.setAudioOutput(self.aout)
        self.view = PreviewView()
        self.player.setVideoOutput(self.view.video)
        self.job_id = None
        self.rows: list = []
        self.layers: list[Layer] = []
        self.proj_path: str | None = None
        self.dirty = False
        self.undo_stack: list = []
        self.redo_stack: list = []
        self._last = None
        self._last_t = 0.0
        self._rate_i = 0

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(12)

        # ---------------- top: what you are editing, and where it goes
        head = QHBoxLayout()
        head.setSpacing(4)
        self.title = QLabel("No clip loaded")
        self.title.setObjectName("h2")
        self.title.setMinimumWidth(60)
        head.addWidget(self.title, 1)
        self.undo_btn = IconButton("undo", "Undo (Ctrl+Z)", self.undo)
        self.redo_btn = IconButton("redo", "Redo (Ctrl+Y)", self.redo)
        head.addWidget(self.undo_btn)
        head.addWidget(self.redo_btn)
        head.addSpacing(8)
        files = button("File", None)
        m = QMenu(files)
        m.addAction("Open a clip...", self.choose_clip)
        m.addAction("Open a project...\tCtrl+O", self.open_project_dialog)
        m.addSeparator()
        m.addAction("Save project\tCtrl+S", self.save_project)
        m.addAction("Save project as...", lambda: self.save_project(True))
        files.setMenu(m)
        head.addWidget(files)
        head.addSpacing(4)
        self.to_export = button("Export...", "primary", lambda: self.show_panel("export"), "Choose quality or size, then save the finished video")
        head.addWidget(self.to_export)
        root.addLayout(head)

        # ---------------- middle: picture on the left, one panel of options on the right
        mid = QHBoxLayout()
        mid.setSpacing(14)
        mid.addWidget(self.view, 1)
        side = QWidget()
        sv = QVBoxLayout(side)
        sv.setContentsMargins(0, 0, 0, 0)
        sv.setSpacing(10)
        self.tabs = Seg([("Audio", "audio"), ("Text and images", "layers"), ("Export", "export")], "audio")
        self.tabs.changed.connect(self.show_panel)
        sv.addWidget(self.tabs)
        self.panels = QStackedWidget()
        self._panel_of: dict = {}
        sv.addWidget(self.panels, 1)
        self._side = side
        mid.addWidget(side)
        root.addLayout(mid, 1)

        ac, al = self._panel()
        al.addWidget(muted("Every source has its own track. Set its level, or shift it to line it up."))
        self.tracks_box = QGridLayout()
        self.tracks_box.setVerticalSpacing(8)
        self.tracks_box.setColumnStretch(1, 1)
        al.addLayout(self.tracks_box)
        self.mix = Switch("Mix tracks into one (plays everywhere)")
        self.mix.setChecked(True)
        self.mix.setToolTip("Discord, browsers and most players only play the first audio track, so mixing is recommended for sharing.")
        self.mix.toggled.connect(lambda *_: self._changed())
        al.addWidget(self.mix)
        gl = QHBoxLayout()
        gl.addWidget(QLabel("Loudness"))
        self.gain = SliderField(0, 400, 100, 5, suffix="%", width=0)
        self.gain.valueChanged.connect(lambda *_: self._changed(True))
        gl.addWidget(self.gain, 1)
        al.addLayout(gl)
        al.addWidget(muted("Above 100% makes the exported clip louder. You hear the difference in the export, not in this preview."))
        self._add_panel("audio", ac)
        lc, ll = self._panel()
        ll.addWidget(muted("Text, pictures and GIFs on top of the video. Times count after your cuts."))
        r = QHBoxLayout()
        r.addWidget(button("Add text", "primary", self.add_text, "Text at the playhead (T)"))
        r.addWidget(button("Picture / GIF...", None, self.add_image))
        ll.addLayout(r)
        self.layer_list = QListWidget()
        self.layer_list.setMaximumHeight(112)
        self.layer_list.currentRowChanged.connect(self._layer_selected)
        ll.addWidget(self.layer_list)
        self.lp = QWidget()
        pg = QGridLayout(self.lp)
        pg.setContentsMargins(0, 0, 0, 0)
        pg.setVerticalSpacing(7)
        self.l_text = QLineEdit()
        self.l_text.textChanged.connect(lambda *_: self._layer_edit("text"))
        self.l_color = button("Colour", None, self._layer_color)
        self.l_outline = Switch("Outline")
        self.l_outline.toggled.connect(lambda *_: self._layer_edit("outline"))
        self.l_size = SliderField(1, 100, 10, 1, suffix="%", width=0)
        self.l_x = SliderField(0, 100, 50, 1, suffix="%", width=0)
        self.l_y = SliderField(0, 100, 50, 1, suffix="%", width=0)
        for sl in (self.l_size, self.l_x, self.l_y):
            sl.valueChanged.connect(lambda *_: self._layer_edit("geom"))
        self.l_start = SliderField(0, 60, 0, 0.05, suffix=" s", decimals=2, width=0)
        self.l_end = SliderField(0, 60, 3, 0.05, suffix=" s", decimals=2, width=0)
        for sp in (self.l_start, self.l_end):
            sp.valueChanged.connect(lambda *_: self._layer_edit("time"))
        self.l_text_lbl = QLabel("Text")
        pg.addWidget(self.l_text_lbl, 0, 0)
        pg.addWidget(self.l_text, 0, 1, 1, 2)
        pg.addWidget(self.l_color, 1, 1)
        pg.addWidget(self.l_outline, 1, 2)
        self.l_size_lbl = QLabel("Size")
        pg.addWidget(self.l_size_lbl, 2, 0)
        pg.addWidget(self.l_size, 2, 1, 1, 2)
        pg.addWidget(QLabel("Left / right"), 3, 0)
        pg.addWidget(self.l_x, 3, 1, 1, 2)
        pg.addWidget(QLabel("Up / down"), 4, 0)
        pg.addWidget(self.l_y, 4, 1, 1, 2)
        pg.addWidget(QLabel("Starts"), 5, 0)
        pg.addWidget(self.l_start, 5, 1)
        pg.addWidget(button("= playhead", None, lambda: self._layer_time_here(0)), 5, 2)
        pg.addWidget(QLabel("Ends"), 6, 0)
        pg.addWidget(self.l_end, 6, 1)
        pg.addWidget(button("= playhead", None, lambda: self._layer_time_here(1)), 6, 2)
        pg.addWidget(button("Remove layer", "danger", self.remove_layer), 7, 0, 1, 3)
        ll.addWidget(self.lp)
        self.lp.hide()
        self._add_panel("layers", lc)
        ec, el = self._panel()
        self.mode = QComboBox()
        self.mode.addItems(["Best quality", "Target file size"])
        self.mode.currentIndexChanged.connect(self._mode_changed)
        el.addWidget(self.mode)
        self.size_row = QWidget()
        sr = QVBoxLayout(self.size_row)
        sr.setContentsMargins(0, 0, 0, 0)
        r1 = QHBoxLayout()
        self.target = SliderField(0.5, 2000, 10, 0.5, width=0, curve=3)
        self.target.setValue(10)
        self.target.setSuffix(" MB")
        self.target.setDecimals(1)
        self.target.valueChanged.connect(self._edited)
        r1.addWidget(QLabel("Target"))
        r1.addWidget(self.target, 1)
        sr.addLayout(r1)
        r2 = QHBoxLayout()
        for mb in (8, 10, 25, 50, 100):
            b = button(f"{mb}", "chip", lambda _=False, m=mb: self.target.setValue(m))
            r2.addWidget(b)
        sr.addLayout(r2)
        sr.addWidget(muted("Lands just under this size."))
        el.addWidget(self.size_row)
        self.qual = QComboBox()
        self.qual.addItem("High (larger file)", 16)
        self.qual.addItem("Balanced", 20)
        self.qual.addItem("Small", 24)
        self.qual.setCurrentIndex(1)
        el.addWidget(self.qual)
        g = QGridLayout()
        g.setVerticalSpacing(8)
        self.res = QComboBox()
        self.res.addItem("Auto", "auto")
        self.res.addItem("Same as source", "source")
        for h in (1440, 1080, 720, 480, 360):
            self.res.addItem(f"{h}p", str(h))
        self.res.currentIndexChanged.connect(self._edited)
        self.fps = QComboBox()
        self.fps.addItem("Keep", 0)
        self.fps.addItem("Limit to 30", 30)
        self.fps.addItem("Limit to 24", 24)
        self.fps.currentIndexChanged.connect(self._edited)
        self.abr = QComboBox()
        self.abr.addItem("Auto (recommended)", 0)
        for k, title, _ in core.AUDIO_BITRATES:
            self.abr.addItem(f"{k} kbps  -  {title}", k)
        self.abr.currentIndexChanged.connect(self._abr_changed)
        self.abr.setMinimumContentsLength(18)
        self.effort = QComboBox()
        self.effort.addItem("Fast", "veryfast")
        self.effort.addItem("Balanced", "medium")
        self.effort.addItem("Best compression (slow)", "slow")
        self.effort.setCurrentIndex(1)
        for r, (t, w) in enumerate((("Resolution", self.res), ("Frame rate", self.fps), ("Audio bitrate", self.abr), ("Effort", self.effort))):
            g.addWidget(QLabel(t), r, 0)
            g.addWidget(w, r, 1)
        el.addLayout(g)
        self.abr_note = muted("")
        el.addWidget(self.abr_note)
        el.addWidget(button("Audio bitrate guide", None, lambda: BitrateGuide(self).exec()))
        self.estimate = muted("")
        el.addWidget(self.estimate)
        self.save_mode = Seg([("Save as new clip", "new"), ("Replace original", "replace")], "new")
        self.save_mode.changed.connect(self._save_mode_changed)
        el.addWidget(self.save_mode)
        self.save_note = muted("")
        el.addWidget(self.save_note)
        self.export_btn = button("Export now", "primary", self.export)
        el.addWidget(self.export_btn)
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.hide()
        el.addWidget(self.bar)
        self.cancel_btn = button("Cancel", "danger", self.cancel_export)
        self.cancel_btn.hide()
        el.addWidget(self.cancel_btn)
        self._add_panel("export", ec)
        side.setFixedWidth(max(372, max(p.minimumSizeHint().width() for p in self._panel_of.values())))
        self.layer_list.setSizeAdjustPolicy(QListWidget.AdjustIgnored)

        # ---------------- one toolbar: cut on the left, play in the middle, view on the right
        bar = QFrame()
        bar.setObjectName("toolbar")
        tb = QHBoxLayout(bar)
        tb.setContentsMargins(10, 7, 14, 7)
        tb.setSpacing(2)
        self.tools = [IconButton("editor", "Split the selected block at the playhead (S)", self.split, "Split"),
                      IconButton("trash", "Delete the selected block (Delete or Backspace)", self.delete_seg, kind="tool_bad"),
                      IconButton("tin", "Start the selected block here (I)", self.set_in),
                      IconButton("tout", "End the selected block here (O)", self.set_out),
                      IconButton("marker", "Add or remove a marker (M)", self.toggle_marker),
                      IconButton("reset", "Bring back everything that was cut", self.reset)]
        left = QHBoxLayout()
        left.setSpacing(2)
        for n, b in enumerate(self.tools):
            left.addWidget(b)
            if n in (1, 3):
                left.addWidget(self._sep())
        left.addStretch(1)
        mid = QHBoxLayout()
        mid.setSpacing(6)
        mid.addWidget(IconButton("prev", "Back one frame (Left)", lambda: self.step(-1)))
        self.play = IconButton("play", "Play or pause (Space)", self.toggle_play, kind="round", size=20)
        mid.addWidget(self.play)
        mid.addWidget(IconButton("next", "Forward one frame (Right)", lambda: self.step(1)))
        self.time_lbl = QLabel("0:00.0 / 0:00.0")
        self.time_lbl.setMinimumWidth(118)
        mid.addWidget(self.time_lbl)
        right = QHBoxLayout()
        right.setSpacing(6)
        right.addStretch(1)
        self.prev_track = QComboBox()
        self.prev_track.setToolTip("Which track you hear in this preview")
        self.prev_track.setMinimumWidth(96)
        self.prev_track.currentIndexChanged.connect(self._preview_track)
        right.addWidget(self.prev_track)
        right.addWidget(IconButton("vol", "Preview volume"))
        self.vol = Slider(Qt.Horizontal)
        self.vol.setRange(0, 100)
        self.vol.setValue(80)
        self.vol.setFixedWidth(84)
        self.vol.valueChanged.connect(lambda v: self.aout.setVolume(v / 100))
        self.aout.setVolume(0.8)
        right.addWidget(self.vol)
        right.addWidget(self._sep())
        right.addWidget(IconButton("zoom", "Show the whole clip", lambda: self.tl.fit()))
        self.zoom = Slider(Qt.Horizontal)
        self.zoom.setRange(0, 100)
        self.zoom.setFixedWidth(104)
        self.zoom.setToolTip("Zoom the timeline (or use the mouse wheel over it)")
        self.zoom.valueChanged.connect(self._zoom_changed)
        right.addWidget(self.zoom)
        tb.addLayout(left, 1)
        tb.addLayout(mid)
        tb.addLayout(right, 1)
        root.addWidget(bar)

        # ---------------- bottom: the timeline over the full width
        self.tl = Timeline()
        self.tl.seek.connect(self.seek_to)
        self.tl.edited.connect(lambda: self._changed(True))
        self.tl.selected.connect(lambda *_: self._edited())
        self.tl.muteToggled.connect(self._mute_lane)
        self.tl.viewChanged.connect(self._view_changed)
        root.addWidget(self.tl)
        self.hbar = QScrollBar(Qt.Horizontal)
        self.hbar.valueChanged.connect(self._scrolled)
        root.addWidget(self.hbar)
        foot = QHBoxLayout()
        self.result_lbl = muted("", wrap=False)
        foot.addWidget(self.result_lbl)
        foot.addStretch(1)
        foot.addWidget(IconButton("help", "Click a block to select it, drag its edges to trim.\nS split, Delete remove, I / O start and end, M marker, Space play,\n"
                                          "J K L play back, pause and faster, Left / Right one frame.\nA deleted sound block is silent in the export. Wheel zooms, Shift+wheel moves.",
                                  label="Shortcuts"))
        root.addLayout(foot)

        # ---------------- player wiring + shortcuts
        self.player.positionChanged.connect(self._pos)
        self.player.mediaStatusChanged.connect(self._media_status)
        keys = (("Space", self.toggle_play), ("K", self.toggle_play), ("S", self.split), ("Delete", self.delete_seg), ("Backspace", self.delete_seg),
                ("Shift+Delete", self.delete_seg), ("I", self.set_in), ("O", self.set_out),
                ("Left", lambda: self.step(-1)), ("Right", lambda: self.step(1)),
                ("Shift+Left", lambda: self.step(-30)), ("Shift+Right", lambda: self.step(30)),
                ("J", lambda: self.seek_to(max(self.tl.pos - 1.0, 0))), ("L", self.faster),
                ("M", self.toggle_marker), ("[", lambda: self.jump_marker(-1)), ("]", lambda: self.jump_marker(1)),
                ("T", self.add_text), ("Ctrl+Z", self.undo), ("Ctrl+Y", self.redo), ("Ctrl+Shift+Z", self.redo),
                ("Ctrl+S", self.save_project), ("Ctrl+O", self.open_project_dialog), ("Ctrl+E", self.export))
        self._shortcuts = []
        for key, fn in keys:
            sc = QShortcut(QKeySequence(key), self)
            sc.setContext(Qt.WindowShortcut)          # works wherever the focus is inside the window, not only inside the editor
            sc.activated.connect(lambda fn=fn: self._shortcut(fn))
            self._shortcuts.append(sc)
        self.tl.setFocusPolicy(Qt.ClickFocus)
        self._mode_changed()
        self._save_mode_changed()
        self._abr_changed()
        self._set_enabled(False)
        ctx.jobs.changed.connect(self._jobs_changed)
        self.autosave = QTimer(self)
        self.autosave.timeout.connect(self._autosave)
        self.autosave.start(60000)

    # ------------------------------------------------------------------ layout helpers
    @staticmethod
    def _panel():
        f, lay = card()
        lay.setSpacing(11)
        return f, lay

    def _add_panel(self, key: str, frame):
        sc = SmoothScrollArea()
        sc.setWidgetResizable(True)
        sc.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        holder = QWidget()
        v = QVBoxLayout(holder)
        v.setContentsMargins(0, 0, 4, 0)
        v.addWidget(frame)
        v.addStretch(1)
        polish(holder)
        sc.setWidget(holder)
        self.panels.addWidget(sc)
        self._panel_of[key] = holder
        setattr(sc, "key", key)

    def show_panel(self, key: str):
        self.tabs.set(key)
        for n in range(self.panels.count()):
            if self.panels.widget(n).key == key:
                self.panels.setCurrentIndex(n)

    def showEvent(self, e):
        super().showEvent(e)
        need = max(p.minimumSizeHint().width() for p in self._panel_of.values()) + 14
        self._side.setFixedWidth(min(max(372, need), 470))

    @staticmethod
    def _sep():
        f = QFrame()
        f.setObjectName("sep")
        f.setFixedHeight(22)
        return f

    # ------------------------------------------------------------------ loading
    def load(self, path: str):
        try:
            info = core.probe(self.ctx.tools, path)
            if not info["has_video"] or info["duration"] <= 0:
                raise RuntimeError("This file has no playable video. Open the Errors page to try an auto-fix.")
        except Exception as e:
            self.ctx.log("Editor", f"Could not open {Path(path).name}: {e}", path=path)
            self.ctx.toast(f"Could not open the clip: {e}")
            return
        self.path, self.info = path, info
        self.proj_path, self.dirty = None, False
        self.layers = []
        self.view.set_video_size(info["width"], info["height"])
        self.tl.set_duration(info["duration"])
        self.player.setSource(QUrl.fromLocalFile(path))
        self.player.pause()
        self._build_tracks()
        self.zoom.blockSignals(True)
        self.zoom.setValue(0)
        self.zoom.blockSignals(False)
        self._load_visuals(path, info)
        self._save_mode_changed()
        self._set_enabled(True)
        self._refresh_layers()
        self._edited()
        self._pos(0)
        self.undo_stack, self.redo_stack = [], []
        self._last, self._last_t = self._snap(), 0.0
        self._update_title()
        self._update_undo_buttons()

    def _load_visuals(self, path: str, info: dict):
        """Filmstrip and waveforms are built in the background and appear in the timeline when ready."""
        tools = self.ctx.tools
        key = f"{Path(path).stem}_{int(Path(path).stat().st_mtime)}_{Path(path).stat().st_size}"
        cache = core.data_dir() / "thumbs" / f"strip_{core.safe_name(key)}.jpg"

        def strip_done(f):
            if f and self.path == path:
                self.tl.set_strip(QPixmap(f))
        if cache.exists():
            strip_done(str(cache))
        else:
            self.ctx.run(lambda emit, cancel: filmstrip(tools, path, info["duration"], cache), strip_done)
        for i, a in enumerate(info["audio"]):
            self.ctx.run(lambda emit, cancel, a=a: audio_peaks(tools, path, a["index"]),
                         lambda pk, i=i: self.path == path and self.tl.set_peaks(i, pk))

    def _shortcut(self, fn):
        """Run an editor shortcut only while the editor is showing and the user is not typing in a text box."""
        if not self.isVisible():
            return
        fw = QApplication.focusWidget()
        if isinstance(fw, (QLineEdit,)) or (isinstance(fw, QComboBox) and fw.isEditable()):
            return
        fn()

    def _mute_lane(self, i: int):
        if 0 <= i < len(self.rows):
            en = self.rows[i][1]
            en.setChecked(not en.isChecked())

    def _view_changed(self):
        tl = self.tl
        if tl.dur <= 0:
            return
        span = tl.v1 - tl.v0
        self.hbar.blockSignals(True)
        self.hbar.setRange(0, int(max(tl.dur - span, 0) * 100))
        self.hbar.setPageStep(int(span * 100))
        self.hbar.setValue(int(tl.v0 * 100))
        self.hbar.blockSignals(False)
        lo = min(0.5, tl.dur)
        z = 0 if tl.dur <= lo else round(100 * math.log(tl.dur / max(span, lo)) / math.log(tl.dur / lo))
        self.zoom.blockSignals(True)
        self.zoom.setValue(min(max(z, 0), 100))
        self.zoom.blockSignals(False)

    def _zoom_changed(self, z: int):
        tl = self.tl
        if tl.dur <= 0:
            return
        lo = min(0.5, tl.dur)
        span = tl.dur * math.exp(-math.log(tl.dur / lo) * z / 100) if tl.dur > lo else tl.dur
        center = tl.pos if tl.v0 <= tl.pos <= tl.v1 else (tl.v0 + tl.v1) / 2
        tl.set_view(center - span / 2, span)
        self._view_changed()

    def _scrolled(self, v: int):
        self.tl.set_view(v / 100.0, self.tl.v1 - self.tl.v0)

    def _set_enabled(self, on: bool):
        for w in (self.export_btn, self.to_export, self.play, self.tl, self.undo_btn, self.redo_btn, *self.tools):
            w.setEnabled(on)
        on or self.lp.hide()

    def _build_tracks(self):
        while self.tracks_box.count():
            w = self.tracks_box.takeAt(0).widget()
            w and w.deleteLater()
        self.rows.clear()
        self.prev_track.blockSignals(True)
        self.prev_track.clear()
        aud = self.info["audio"]
        if not aud:
            self.tracks_box.addWidget(muted("This clip has no audio."), 0, 0, 1, 3)
        for r, a in enumerate(aud):
            en = Switch(a["title"])
            en.setChecked(True)
            en.toggled.connect(lambda on, r=r: (self.tl.set_track_on(r, on), self._changed()))
            sl = SliderField(0, 400, 100, 5, suffix="%", width=0)
            sl.valueChanged.connect(lambda *_: self._changed(True))
            off = SliderField(-3000, 3000, 0, 10, suffix=" ms", width=0)
            off.setToolTip("Delay (+) or advance (-) this track. Use it to line the mic up with the game sound.")
            off.valueChanged.connect(lambda *_: self._changed(True))
            self.tracks_box.addWidget(en, r * 3, 0, 1, 2)
            self.tracks_box.addWidget(QLabel("Volume"), r * 3 + 1, 0)
            self.tracks_box.addWidget(sl, r * 3 + 1, 1)
            self.tracks_box.addWidget(QLabel("Sync"), r * 3 + 2, 0)
            self.tracks_box.addWidget(off, r * 3 + 2, 1)
            self.rows.append((a, en, sl, off))
            self.prev_track.addItem(a["title"])
        self.tl.set_tracks([(a["title"], True) for a in aud])
        self.prev_track.blockSignals(False)
        self.mix.setEnabled(len(aud) > 1)

    def release(self, paths):
        """A file is about to be deleted: stop previewing it if it is the open clip."""
        if self.path and any(Path(self.path) == Path(x) for x in paths):
            self.stop()
            self.player.setSource(QUrl())
            self.path = ""
            self.info = None

    def _preview_track(self, i):
        if i >= 0:
            try:
                aud = self.info["audio"] if self.info else []
                self.player.setActiveAudioTrack(aud[i]["index"] if i < len(aud) else i)
            except Exception:
                pass

    def _media_status(self, st):
        if st == QMediaPlayer.LoadedMedia and self.prev_track.count():
            self._preview_track(self.prev_track.currentIndex())

    # ------------------------------------------------------------------ playback
    def toggle_play(self):
        if not self.path:
            return
        if self.player.playbackState() == QMediaPlayer.PlayingState:
            self.player.pause()
            self.play.set_icon("play")
            self._rate_i = 0
            self.player.setPlaybackRate(1.0)
        else:
            t = self.tl.pos
            if not any(a <= t < b for a, b in self.tl.segs) and self.tl.segs:
                self.seek_to(next((a for a, b in self.tl.segs if a >= t), self.tl.segs[0][0]))
            self.player.play()
            self.play.set_icon("pause")

    def seek_to(self, t: float):
        self.tl.pos = t
        self.player.setPosition(int(t * 1000))
        self.tl.update()
        self._time()
        self.view.set_time(self.src2out(t))

    def step(self, n: int):
        if self.info:
            fps = self.info["fps"] or 30
            self.seek_to(min(max(self.tl.pos + n / fps, 0), self.info["duration"]))

    def _preview_muted(self, t: float) -> bool:
        i = self.prev_track.currentIndex()
        if not (0 <= i < len(self.tl.tracks)):
            return False
        tr = self.tl.tracks[i]
        return (not tr["on"]) or not any(a <= t <= b for a, b in tr["segs"])

    def _pos(self, ms):
        t = ms / 1000.0
        self.aout.setMuted(self._preview_muted(t))
        self.tl.pos = t
        self.tl.update()
        self._time()
        self.view.set_time(self.src2out(t))
        if self.player.playbackState() == QMediaPlayer.PlayingState and self.tl.segs:
            if not any(a - 0.02 <= t <= b for a, b in self.tl.segs):
                nxt = next((a for a, b in self.tl.segs if a > t), None)
                if nxt is None:
                    self.player.pause()
                    self.play.set_icon("play")
                    self.seek_to(self.tl.segs[-1][1])
                else:
                    self.seek_to(nxt)

    def _time(self):
        d = self.info["duration"] if self.info else 0
        self.time_lbl.setText(f"{core.fmt_time(self.tl.pos, ms=True)} / {core.fmt_time(d, ms=True)}")

    # ------------------------------------------------------------------ editing
    def split(self):
        t, lane = self.tl.pos, self.tl.sel_lane
        segs = self.tl.lane_segs(lane) if lane < len(self.tl.tracks) else self.tl.segs
        for i, (a, b) in enumerate(segs):
            if a + 0.05 < t < b - 0.05:
                segs[i:i + 1] = [[a, t], [t, b]]
                self.tl.sel = i + 1
                self._changed()
                return
        self.ctx.toast("Move the playhead inside the selected block, away from its edges, to split it.")

    def delete_seg(self):
        lane, i = self.tl.sel_lane, self.tl.sel
        segs = self.tl.lane_segs(lane)
        if 0 <= i < len(segs):
            del segs[i]
            self.tl.sel = min(i, len(segs) - 1) if lane < 0 else -1
            if lane >= 0:
                name = self.tl.tracks[lane]["name"]
                self.ctx.toast(f"{name} audio deleted there. It will be silent in the export.")
            self._changed()

    def set_in(self):
        segs, i, t = self.tl.lane_segs(self.tl.sel_lane), self.tl.sel, self.tl.pos
        if 0 <= i < len(segs):
            lo = segs[i - 1][1] if i > 0 else 0.0
            segs[i][0] = min(max(t, lo), segs[i][1] - 0.05)
            self._changed()

    def set_out(self):
        segs, i, t = self.tl.lane_segs(self.tl.sel_lane), self.tl.sel, self.tl.pos
        if 0 <= i < len(segs):
            hi = segs[i + 1][0] if i + 1 < len(segs) else self.info["duration"]
            segs[i][1] = max(min(t, hi), segs[i][0] + 0.05)
            self._changed()

    def reset(self):
        if self.info:
            m = list(self.tl.markers)
            self.tl.set_duration(self.info["duration"])
            self.tl.markers = m
            self._view_changed()
            self._changed()

    # ------------------------------------------------------------------ export settings
    def _mode_changed(self):
        size = self.mode.currentIndex() == 1
        self.size_row.setVisible(size)
        self.qual.setVisible(not size)
        self._edited()

    def _abr_changed(self):
        k = self.abr.currentData()
        self.abr_note.setText(core.bitrate_note(k) if k else
                              "Auto uses 128 kbps normally and only drops to 96 or 64 when the size budget is tight. "
                              "Best choice for most clips.")
        self._edited()

    def _tracks(self) -> list[Track]:
        out = []
        dur = self.info["duration"] if self.info else 0.0
        for k, (a, en, sl, off) in enumerate(self.rows):
            out.append(Track(a["index"], a["title"], sl.value() / 100.0, off.value(), en.isChecked(),
                             mutes=self._mutes(self.tl.tracks[k]["segs"], dur) if k < len(self.tl.tracks) else []))
        return out

    @staticmethod
    def _mutes(segs, dur):
        """Gaps between the kept audio blocks = the parts that were deleted."""
        out, prev = [], 0.0
        for a, b in sorted(map(tuple, segs)):
            if a > prev + 1e-3:
                out.append((prev, a))
            prev = max(prev, b)
        if prev < dur - 1e-3:
            out.append((prev, dur))
        return out

    def _job(self, out: str = "") -> Job | None:
        if not self.info:
            return None
        return Job(self.path, out, [tuple(s) for s in self.tl.segs], self._tracks(), self.info,
                   mix=self.mix.isChecked(), mode="size" if self.mode.currentIndex() == 1 else "quality",
                   crf=self.qual.currentData() or 20, preset=self.effort.currentData(),
                   target_mb=self.target.value(), audio_kbps=self.abr.currentData() or 0,
                   height=self.res.currentData(), fps_cap=self.fps.currentData() or 0,
                   layers=[Layer.from_dict(l.to_dict()) for l in self.layers], encoder="libx264",
                   master_gain=self.gain.value() / 100.0)

    def _edited(self, *_):
        if not self.info:
            return
        self.tl.update()                     # every edit shows at once
        n = len(self.tl.segs)
        self.result_lbl.setText(f"{n} segment{'s' if n != 1 else ''}  \u00b7  result {core.fmt_time(self.tl.kept(), ms=True)}")
        self.export_btn.setEnabled(n > 0 and not self.job_id)
        if n == 0:
            self.estimate.setText("Everything is deleted. Press Reset to bring the clip back.")
            return
        job = self._job()
        plan = make_plan(job)
        if job.mode == "size":
            low = plan["video_kbps"] < 250
            self.estimate.setText(
                f"Result: {plan['width']}x{plan['height']} at {plan['fps']:.0f} fps, video about {plan['video_kbps']:.0f} kbps"
                + (f", audio {plan['audio_kbps']} kbps" if plan["audio_tracks_out"] else ", no audio")
                + (".\nVery low bitrate: expect blocky video. Pick a bigger target or a lower resolution." if low else "."))
        else:
            self.estimate.setText(f"Result: {plan['width']}x{plan['height']} at {plan['fps']:.0f} fps. File size depends on the content.")

    # ------------------------------------------------------------------ export
    def _save_mode_changed(self):
        src = Path(self.path) if self.path else None
        if self.save_mode.value() == "replace":
            ok = src is not None and src.suffix.lower() == ".mp4"
            self.save_note.setText("The edited video takes the place of the original file. The original is kept in a hidden .cclips_backup folder."
                                   if ok else "Only .mp4 clips can be replaced. This one will be saved as a new clip instead.")
        else:
            self.save_note.setText("Saved next to the original with (edited) added to the name. The original is untouched.")

    def _new_name(self, src: Path) -> Path:
        base = src.with_name(f"{src.stem} (edited)")
        out, n = base.with_suffix(".mp4"), 2
        while out.exists():
            out = src.with_name(f"{src.stem} (edited {n})").with_suffix(".mp4")
            n += 1
        return out

    def export(self):
        if not self.info or not self.tl.segs or self.job_id:
            return
        src = Path(self.path)
        replace = self.save_mode.value() == "replace" and src.suffix.lower() == ".mp4"
        if replace:
            if QMessageBox.question(self, "Replace the original?",
                                    f"The edited video will replace\n{src.name}\n\nA copy of the original is kept in a hidden .cclips_backup folder next to it. Continue?",
                                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                return
            out = str(src.with_name(src.stem + ".cclips_tmp.mp4"))
        else:
            out = str(self._new_name(src))
        job = self._job(out)
        tools = self.ctx.tools
        self.export_btn.setEnabled(False)
        self.bar.setValue(0)
        self.bar.show()
        self.cancel_btn.show()
        size_mode = self.mode.currentIndex() == 1
        target = self.target.value()
        q = self.ctx.jobs.submit(f"Export {src.name}" if replace else f"Export {Path(out).name}", "export",
                                 lambda emit, cancel: run_export(job, tools.ffmpeg, emit, cancel), True, out,
                                 on_done=lambda r: self._export_done(out, r, size_mode, target, replace))
        self.job_id = q.id
        self.ctx.toast("Export added to the queue.")

    def _jobs_changed(self):
        if not self.job_id:
            return
        j = self.ctx.jobs.get(self.job_id)
        if j is None or j.status in ("done", "failed", "cancelled"):
            failed = j is not None and j.status == "failed"
            msg = j.message if j is not None else ""
            self._export_reset()
            if failed:
                QMessageBox.warning(self, "Export failed", msg[-800:])
            return
        self.bar.setValue(int(j.progress * 1000))
        self.bar.setFormat("")
        self.cancel_btn.setText("Cancel" if j.status == "running" else "Cancel (waiting in the queue)")

    def _export_done(self, out, r, size_mode, target, replace=False):
        if replace:
            out = self._swap_in(out)
        mb = r["size"] / 1048576
        if size_mode and not r["met_target"]:
            msg = f"Exported {mb:.2f} MB, slightly over the {target:g} MB target. Try a lower resolution or a smaller target."
        else:
            msg = f"Exported {Path(out).name}  ({mb:.2f} MB)"
        self.ctx.toast(msg)
        self.ctx.log("Export", msg, "info", out)

    def _swap_in(self, tmp: str) -> str:
        """Replace the original clip with the finished export (after backing the original up)."""
        orig = Path(self.path)
        try:
            if self.ctx.settings["keep_backups"]:
                bd = orig.parent / ".cclips_backup"
                bd.mkdir(exist_ok=True)
                core.hide_path(bd)
                shutil.copy2(orig, bd / f"{orig.stem}_{time.strftime('%Y%m%d-%H%M%S')}{orig.suffix}")
            os.replace(tmp, orig)
        except OSError as e:
            self.ctx.toast(f"Could not replace the original: {e}. The edit was saved as {Path(tmp).name}.")
            return tmp
        self.ctx.clipsChanged.emit()
        QTimer.singleShot(0, lambda: self.path == str(orig) and self.load(str(orig)))
        return str(orig)

    def _export_reset(self):
        self.job_id = None
        self.bar.hide()
        self.cancel_btn.hide()
        self._edited()

    def cancel_export(self):
        if self.job_id:
            self.ctx.jobs.cancel(self.job_id)

    def stop(self):
        self.player.pause()
        self.play.set_icon("play")


    # ------------------------------------------------------------------ timeline maths
    def src2out(self, t: float) -> float:
        """Playhead (source seconds) -> position on the finished, cut timeline."""
        acc = 0.0
        for a, b in self.tl.segs:
            if t < a:
                return acc
            if t <= b:
                return acc + (t - a)
            acc += b - a
        return acc

    def out2src(self, t: float) -> float:
        acc = 0.0
        for a, b in self.tl.segs:
            if t <= acc + (b - a):
                return a + (t - acc)
            acc += b - a
        return self.tl.segs[-1][1] if self.tl.segs else 0.0

    # ------------------------------------------------------------------ undo / redo
    def _snap(self) -> dict:
        return dict(segs=[list(x) for x in self.tl.segs], sel=self.tl.sel, sel_lane=self.tl.sel_lane, markers=list(self.tl.markers),
                    layers=[l.to_dict() for l in self.layers],
                    tracks=[(en.isChecked(), sl.value(), off.value()) for _a, en, sl, off in self.rows],
                    aseg=[[list(x) for x in tr["segs"]] for tr in self.tl.tracks],
                    mix=self.mix.isChecked(), gain=self.gain.value())

    def _apply(self, sn: dict):
        self.tl.segs = [list(x) for x in sn["segs"]]
        self.tl.sel_lane = sn.get("sel_lane", -1)
        self.tl.sel = min(sn["sel"], len(self.tl.lane_segs(self.tl.sel_lane)) - 1) if self.tl.sel_lane < len(self.tl.tracks) else -1
        for tr, sg in zip(self.tl.tracks, sn.get("aseg", [])):
            tr["segs"] = [list(x) for x in sg]
        for k, (en_v, _sl, _off) in enumerate(sn["tracks"]):
            self.tl.set_track_on(k, en_v)
        self.tl.markers = list(sn["markers"])
        self.layers = [Layer.from_dict(d) for d in sn["layers"]]
        for (en_v, sl_v, off_v), (_a, en, sl, off) in zip(sn["tracks"], self.rows):
            for w, v, fn in ((en, en_v, en.setChecked), (sl, sl_v, sl.setValue), (off, off_v, off.setValue)):
                w.blockSignals(True)
                fn(v)
                w.blockSignals(False)
        self.mix.blockSignals(True)
        self.mix.setChecked(sn["mix"])
        self.mix.blockSignals(False)
        self.gain.blockSignals(True)
        self.gain.setValue(sn.get("gain", 100))
        self.gain.blockSignals(False)
        self._refresh_layers()
        self.tl.update()
        self._edited()

    def _changed(self, merge: bool = False):
        """Record an undo step (merge=True folds rapid changes, like dragging a slider, into one)."""
        if not self.info:
            return
        cur = self._snap()
        if cur != self._last:
            now = time.time()
            if not (merge and now - self._last_t < 0.8):
                self.undo_stack.append(self._last)
                del self.undo_stack[:-100]
                self.redo_stack.clear()
            self._last, self._last_t = cur, now
            self.dirty = True
            self._update_title()
            self._update_undo_buttons()
        self._edited()

    def undo(self):
        if self.undo_stack:
            self.redo_stack.append(self._last)
            self._last = self.undo_stack.pop()
            self._apply(self._last)
            self.dirty = True
            self._update_undo_buttons()
            self._update_title()

    def redo(self):
        if self.redo_stack:
            self.undo_stack.append(self._last)
            self._last = self.redo_stack.pop()
            self._apply(self._last)
            self.dirty = True
            self._update_undo_buttons()
            self._update_title()

    def _update_undo_buttons(self):
        self.undo_btn.setEnabled(bool(self.info) and bool(self.undo_stack))
        self.redo_btn.setEnabled(bool(self.info) and bool(self.redo_stack))

    def _update_title(self):
        if not self.path:
            return
        name = Path(self.proj_path).stem if self.proj_path else Path(self.path).name
        txt = name + (" *" if self.dirty else "")
        self.title.setToolTip(txt)
        self.title.setText(self.title.fontMetrics().elidedText(txt, Qt.ElideMiddle, max(self.title.width(), 260)))

    # ------------------------------------------------------------------ playback extras
    def faster(self):
        if not self.path:
            return
        self._rate_i = min(self._rate_i + 1, 3) if self.player.playbackState() == QMediaPlayer.PlayingState else 0
        self.player.setPlaybackRate([1.0, 2.0, 4.0, 8.0][self._rate_i])
        if self.player.playbackState() != QMediaPlayer.PlayingState:
            self.toggle_play()
        self.ctx.toast(f"Playing at {int([1, 2, 4, 8][self._rate_i])}x")

    # ------------------------------------------------------------------ markers
    def toggle_marker(self):
        if not self.info:
            return
        t = self.tl.pos
        near = next((m for m in self.tl.markers if abs(m - t) < 0.15), None)
        if near is not None:
            self.tl.markers.remove(near)
        else:
            self.tl.markers.append(t)
            self.tl.markers.sort()
        self.tl.update()
        self._changed()

    def jump_marker(self, d: int):
        ms = self.tl.markers
        t = self.tl.pos
        tgt = next((m for m in ms if m > t + 0.02), None) if d > 0 else next((m for m in reversed(ms) if m < t - 0.02), None)
        if tgt is not None:
            self.seek_to(tgt)

    # ------------------------------------------------------------------ layers
    def _layer_default_time(self) -> tuple[float, float]:
        total = self.tl.kept()
        start = min(self.src2out(self.tl.pos), max(total - 0.5, 0))
        return start, min(start + 3.0, total) if total > start + 0.2 else start + 3.0

    def add_text(self):
        if not self.info:
            return
        a, b = self._layer_default_time()
        self.show_panel("layers")
        self.layers.append(Layer(kind="text", text="Your text", size=0.09, x=0.5, y=0.85, start=a, end=b))
        self._layers_changed(select=len(self.layers) - 1)

    def add_image(self):
        if not self.info:
            return
        p, _ = QFileDialog.getOpenFileName(self, "Picture, sticker or GIF", "",
                                           "Images (*.png *.gif *.jpg *.jpeg *.webp *.bmp)")
        if not p:
            return
        a, b = self._layer_default_time()
        self.layers.append(Layer(kind="image", path=p, size=0.2, x=0.85, y=0.15, start=a, end=b))
        self._layers_changed(select=len(self.layers) - 1)

    def remove_layer(self):
        i = self.layer_list.currentRow()
        if 0 <= i < len(self.layers):
            del self.layers[i]
            self._layers_changed()

    def _layers_changed(self, select: int = -1, merge: bool = False):
        self._refresh_layers(select)
        self._changed(merge)

    def _refresh_layers(self, select: int = -1):
        cur = self.layer_list.currentRow() if select < 0 else select
        self.layer_list.blockSignals(True)
        self.layer_list.clear()
        for l in self.layers:
            name = (l.text[:22] if l.kind == "text" else Path(l.path).name[:22])
            self.layer_list.addItem(f"{'T' if l.kind == 'text' else 'Img'}  {name}   {l.start:.1f}-{l.end:.1f}s")
        self.layer_list.blockSignals(False)
        if self.layers:
            self.layer_list.setCurrentRow(min(max(cur, 0), len(self.layers) - 1))
        self._layer_selected(self.layer_list.currentRow())
        self.view.set_layers(self.layers)
        self.view.set_time(self.src2out(self.tl.pos))

    def _layer_selected(self, i: int):
        if not (0 <= i < len(self.layers)):
            self.lp.hide()
            return
        l = self.layers[i]
        widgets = (self.l_text, self.l_outline, self.l_size, self.l_x, self.l_y, self.l_start, self.l_end)
        for w in widgets:
            w.blockSignals(True)
        self.l_text.setText(l.text)
        self.l_outline.setChecked(l.outline)
        top = max(self.tl.kept(), l.end, 1.0)
        self.l_start.setRange(0, top)
        self.l_end.setRange(0, top)
        self.l_size.setValue(int(l.size * 100))
        self.l_x.setValue(int(l.x * 100))
        self.l_y.setValue(int(l.y * 100))
        self.l_start.setValue(l.start)
        self.l_end.setValue(l.end)
        for w in widgets:
            w.blockSignals(False)
        txt = l.kind == "text"
        for w in (self.l_text, self.l_text_lbl, self.l_color, self.l_outline):
            w.setVisible(txt)
        self.l_size_lbl.setText("Text size" if txt else "Width")
        self.l_color.setStyleSheet(f"border-left: 14px solid {l.color};")
        self.lp.show()

    def _layer_edit(self, what: str):
        i = self.layer_list.currentRow()
        if not (0 <= i < len(self.layers)):
            return
        l = self.layers[i]
        if what == "text":
            l.text = self.l_text.text()
        elif what == "outline":
            l.outline = self.l_outline.isChecked()
        elif what == "geom":
            l.size, l.x, l.y = self.l_size.value() / 100, self.l_x.value() / 100, self.l_y.value() / 100
        elif what == "time":
            l.start, l.end = self.l_start.value(), max(self.l_end.value(), self.l_start.value() + 0.1)
        self.view.set_layers(self.layers)
        self.view.set_time(self.src2out(self.tl.pos))
        self.layer_list.blockSignals(True)
        it = self.layer_list.item(i)
        name = (l.text[:22] if l.kind == "text" else Path(l.path).name[:22])
        it and it.setText(f"{'T' if l.kind == 'text' else 'Img'}  {name}   {l.start:.1f}-{l.end:.1f}s")
        self.layer_list.blockSignals(False)
        self._changed(True)

    def _layer_color(self):
        i = self.layer_list.currentRow()
        if 0 <= i < len(self.layers):
            c = QColorDialog.getColor(QColor(self.layers[i].color), self, "Text colour")
            if c.isValid():
                self.layers[i].color = c.name()
                self.l_color.setStyleSheet(f"border-left: 14px solid {c.name()};")
                self._layers_changed(merge=False)

    def _layer_time_here(self, which: int):
        t = self.src2out(self.tl.pos)
        (self.l_end if which else self.l_start).setValue(t)

    # ------------------------------------------------------------------ projects
    def choose_clip(self):
        p, _ = QFileDialog.getOpenFileName(self, "Choose a video to edit", self.ctx.settings["output_dir"],
                                           "Video (" + " ".join("*" + e for e in (".mp4", ".mkv", ".mov", ".webm", ".avi", ".m4v")) + ")")
        if p:
            self.load(p)

    def _project_dict(self) -> dict:
        return dict(version=2, source=self.path, segments=[list(x) for x in self.tl.segs], markers=list(self.tl.markers),
                    tracks={str(a["index"]): dict(enabled=en.isChecked(), volume=sl.value(), offset=off.value(),
                                                  segments=[list(x) for x in self.tl.tracks[k]["segs"]] if k < len(self.tl.tracks) else [])
                            for k, (a, en, sl, off) in enumerate(self.rows)},
                    gain=self.gain.value(), mix=self.mix.isChecked(), layers=[l.to_dict() for l in self.layers],
                    export=dict(mode=self.mode.currentIndex(), target=self.target.value(), quality=self.qual.currentIndex(),
                                res=self.res.currentIndex(), fps=self.fps.currentIndex(), abr=self.abr.currentIndex(),
                                effort=self.effort.currentIndex()))

    def save_project(self, as_new: bool = False):
        if not self.info:
            return
        path = self.proj_path
        if as_new or not path:
            d = Path(self.ctx.settings["output_dir"]) / "Projects"
            d.mkdir(parents=True, exist_ok=True)
            path, _ = QFileDialog.getSaveFileName(self, "Save project", str(d / (Path(self.path).stem + PROJECT_EXT)),
                                                  f"cclips project (*{PROJECT_EXT})")
            if not path:
                return
        try:
            Path(path).write_text(json.dumps(self._project_dict(), indent=1), "utf-8")
        except OSError as e:
            self.ctx.toast(f"Could not save the project: {e}")
            return
        self.proj_path, self.dirty = path, False
        rec = [p for p in self.ctx.settings.get("recent_projects", []) if p != path]
        self.ctx.settings["recent_projects"] = ([path] + rec)[:10]
        self.ctx.settings.save()
        self.ctx.projectsChanged.emit()
        self._update_title()
        self.ctx.toast(f"Project saved: {Path(path).name}")

    def open_project_dialog(self):
        d = Path(self.ctx.settings["output_dir"]) / "Projects"
        p, _ = QFileDialog.getOpenFileName(self, "Open project", str(d if d.exists() else self.ctx.settings["output_dir"]),
                                           f"cclips project (*{PROJECT_EXT})")
        if p:
            self.open_project(p)

    def open_project(self, path: str):
        try:
            d = json.loads(Path(path).read_text("utf-8"))
            src = d["source"]
        except Exception as e:  # noqa: BLE001
            self.ctx.toast(f"Could not read the project: {e}")
            return
        if not Path(src).exists():
            self.ctx.toast(f"The video for this project is missing: {src}")
            return
        self.load(src)
        if not self.info:
            return
        self.tl.segs = [list(x) for x in d.get("segments", [])] or self.tl.segs
        self.tl.sel = 0 if self.tl.segs else -1
        self.tl.markers = list(d.get("markers", []))
        self.layers = [Layer.from_dict(x) for x in d.get("layers", []) if x.get("kind") != "image" or Path(x.get("path", "")).exists()]
        for k, (a, en, sl, off) in enumerate(self.rows):
            t = d.get("tracks", {}).get(str(a["index"]))
            if t:
                en.setChecked(bool(t.get("enabled", True)))
                sl.setValue(int(t.get("volume", 100)))
                off.setValue(int(t.get("offset", 0)))
                if t.get("segments") and k < len(self.tl.tracks):
                    self.tl.tracks[k]["segs"] = [list(x) for x in t["segments"]]
        self.gain.setValue(int(d.get("gain", 100)))
        self.mix.setChecked(bool(d.get("mix", True)))
        ex = d.get("export", {})
        for cb, key in ((self.mode, "mode"), (self.qual, "quality"), (self.res, "res"), (self.fps, "fps"), (self.abr, "abr"), (self.effort, "effort")):
            if key in ex:
                cb.setCurrentIndex(min(int(ex[key]), cb.count() - 1))
        if "target" in ex:
            self.target.setValue(float(ex["target"]))
        self.proj_path, self.dirty = path, False
        self._refresh_layers()
        self.tl.update()
        self._edited()
        self.undo_stack, self.redo_stack = [], []
        self._last = self._snap()
        self._update_title()
        self._update_undo_buttons()

    def _autosave(self):
        """Every minute, if there are unsaved changes, drop a backup next to the app data."""
        if not (self.info and self.dirty):
            return
        try:
            d = core.data_dir() / "backups"
            d.mkdir(exist_ok=True)
            (d / (Path(self.proj_path or self.path).stem + "_autosave" + PROJECT_EXT)).write_text(
                json.dumps(self._project_dict(), indent=1), "utf-8")
            for old in sorted(d.glob("*" + PROJECT_EXT), key=lambda f: f.stat().st_mtime)[:-20]:
                old.unlink()
        except OSError:
            pass
