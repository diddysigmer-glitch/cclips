"""Settings: categories with search. Behaviour, Capture, Audio, Hotkeys, Storage, Performance, Appearance, Updates."""
from __future__ import annotations

import shutil
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QGuiApplication, QKeySequence
from PySide6.QtWidgets import (QColorDialog, QComboBox, QFileDialog, QFrame, QHBoxLayout, QKeySequenceEdit,
                               QLabel, QLineEdit, QListWidget, QStackedWidget,
                               QVBoxLayout, QWidget)

from . import core, theme
from .page_editor import BitrateGuide
from .ui_common import Ctx, Seg, SliderField, SmoothScrollArea, Switch, button, fit_combo, muted, polish


def to_seq(s: str) -> QKeySequence:
    return QKeySequence("+".join(p.strip().capitalize() for p in s.split("+") if p.strip()))


def from_seq(q: QKeySequenceEdit) -> str:
    return q.keySequence().toString(QKeySequence.PortableText).lower()


def _mmss(v):
    v = int(v)
    return f"{v // 60}m {v % 60:02d}s" if v >= 60 else f"{v} s"


def _qual(v):
    v = int(v)
    return f"{v}  " + ("Maximum" if v <= 16 else "Very high" if v <= 19 else "High" if v <= 23 else "Medium" if v <= 27 else "Low")


CATS = ["Behaviour", "Capture", "Audio", "Hotkeys", "Storage", "Performance", "Appearance", "Updates and ffmpeg"]
REPLAY = [("15s", 15), ("30s", 30), ("1m", 60), ("2m", 120), ("3m", 180), ("5m", 300), ("Custom", 0)]
IN_APP_KEYS = [("Space / K", "Play / pause"), ("J / L", "Back 1 s / play faster (2x, 4x, 8x)"), ("Left / Right", "Previous / next frame"),
               ("S", "Split at the playhead"), ("Delete / Backspace", "Delete the selected segment"), ("I / O", "Set segment start / end"),
               ("M", "Add or remove a marker"), ("[ / ]", "Previous / next marker"), ("T", "Add text at the playhead"),
               ("Ctrl+Z / Ctrl+Y", "Undo / redo"), ("Ctrl+S / Ctrl+O", "Save / open project"), ("Ctrl+E", "Export"),
               ("Ctrl+1 ... 8", "Switch section")]


class SettingsPage(QWidget):
    def __init__(self, ctx: Ctx):
        super().__init__()
        self.ctx = ctx
        s = ctx.settings
        self.rows: list = []          # (category, row widget, search text)
        self.hidden_rows: set = set()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        body = QHBoxLayout()
        body.setSpacing(18)
        outer.addLayout(body, 1)

        side = QVBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search settings")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        side.addWidget(self.search)
        self.cats = QListWidget()
        self.cats.setObjectName("cats")
        self.cats.addItems(CATS)
        self.cats.setFixedWidth(210)
        self.cats.currentRowChanged.connect(lambda i: self.stack.setCurrentIndex(max(i, 0)))
        side.addWidget(self.cats, 1)
        body.addLayout(side)
        self.stack = QStackedWidget()
        body.addWidget(self.stack, 1)
        self.cols: list[QVBoxLayout] = []
        for name in CATS:
            sc = SmoothScrollArea()
            sc.setWidgetResizable(True)
            sc.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            h = QWidget()
            col = QVBoxLayout(h)
            col.setContentsMargins(0, 0, 14, 0)
            col.setSpacing(0)
            title = QLabel(name)
            title.setObjectName("title")
            col.addWidget(title)
            col.addSpacing(6)
            sc.setWidget(h)
            self.stack.addWidget(sc)
            self.cols.append(col)

        self._build_behaviour(s)
        self._build_capture(s)
        self._build_audio(s)
        self._build_hotkeys(s)
        self._build_storage(s)
        self._build_performance(s)
        self._build_appearance(s)
        self._build_updates(s)
        for col in self.cols:
            col.addStretch(1)
        polish(self)

        bar = QHBoxLayout()
        self.saved = muted("Changes are saved and applied automatically.")
        bar.addWidget(self.saved, 1)
        self._later = QTimer(self)
        self._later.setSingleShot(True)
        self._later.setInterval(450)
        self._later.timeout.connect(self.save)
        outer.addLayout(bar)
        self.cats.setCurrentRow(0)
        self.load_devices()
        self.load_windows()
        self._src()
        self._hold_changed()
        self._rate_changed()
        self._name_preview()
        self.refresh_cache()
        self._watch()

    def _watch(self):
        """Every control saves by itself: no button to forget. Programmatic changes do not trigger it."""
        for w in self.stack.findChildren(Switch):
            w.toggled.connect(self.touch)
        for w in self.stack.findChildren(Seg):
            w.changed.connect(self.touch)
        for w in self.stack.findChildren(SliderField):
            w.valueChanged.connect(self.touch)
        for w in self.stack.findChildren(QComboBox):
            w is not self.theme and w.activated.connect(self.touch)
        for w in (self.clips_dir, self.rec_dir, self.shot_dir, self.buf_dir, self.name_t, self.dc_id):
            w.editingFinished.connect(self.touch)
        for w in (self.hk_clip, self.hk_rec, self.hk_shot):
            w.editingFinished.connect(self.touch)

    def touch(self, *_):
        self.saved.setText("Saving...")
        self._later.start()

    def flush(self):
        """Save a change that is still waiting (leaving the page, quitting)."""
        if self._later.isActive():
            self._later.stop()
            self.save()

    # ------------------------------------------------------------------ building blocks
    def section(self, cat: int, text: str):
        l = QLabel(text)
        l.setObjectName("sect")
        self.cols[cat].addSpacing(10)
        self.cols[cat].addWidget(l)

    def row(self, cat: int, label: str, widget, hint: str = "", keywords: str = ""):
        f = QFrame()
        f.setObjectName("row")
        v = QVBoxLayout(f)
        v.setContentsMargins(0, 9, 0, 9)
        v.setSpacing(3)
        h = QHBoxLayout()
        lab = QLabel(label)
        lab.setMinimumWidth(230)
        lab.setMaximumWidth(230)
        lab.setWordWrap(True)
        h.addWidget(lab, 0, Qt.AlignTop)
        if isinstance(widget, QWidget):
            h.addWidget(widget, 0, Qt.AlignLeft)
        else:
            h.addLayout(widget)
        h.addStretch(1)
        v.addLayout(h)
        if hint:
            hl = muted(hint)
            hl.setContentsMargins(238, 0, 0, 0)
            v.addWidget(hl)
        self.cols[cat].addWidget(f)
        self.rows.append((cat, f, label, f"{label} {hint} {keywords}".lower()))
        return f

    def note(self, cat: int, text: str):
        n = muted(text)
        self.cols[cat].addWidget(n)
        return n

    def folder_row(self, cat: int, label: str, value: str, hint: str = "", placeholder: str = ""):
        e = QLineEdit(value)
        e.setMinimumWidth(320)
        e.setPlaceholderText(placeholder)
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(e, 1)
        h.addWidget(button("Browse...", None, lambda: self._browse(e)))
        h.addWidget(button("Open", None, lambda: self._open(e)))
        self.row(cat, label, w, hint, "folder path location")
        return e

    def _browse(self, edit: QLineEdit):
        d = QFileDialog.getExistingDirectory(self, "Choose a folder", edit.text() or str(Path.home()))
        if d:
            edit.setText(d)
            self.touch()

    def _open(self, e: QLineEdit):
        if e.text().strip():
            Path(e.text()).mkdir(parents=True, exist_ok=True)
            core.open_folder(e.text())

    def _filter(self):
        q = self.search.text().strip().lower()
        first = None
        hit_cats = set()
        for cat, f, label, text in self.rows:
            vis = (not q or q in text) and label not in self.hidden_rows
            f.setVisible(vis)
            if q and q in text:
                hit_cats.add(cat)
                first = cat if first is None else first
        for i in range(self.cats.count()):
            it = self.cats.item(i)
            it.setHidden(bool(q) and i not in hit_cats)
        if q and first is not None and self.cats.currentRow() not in hit_cats:
            self.cats.setCurrentRow(first)

    # ------------------------------------------------------------------ Behaviour
    def _build_behaviour(self, s):
        self.section(0, "Startup and closing")
        self.wmode = QComboBox()
        for label, v in (("Maximized (recommended)", "maximized"), ("Full screen", "fullscreen"), ("Normal window", "normal")):
            self.wmode.addItem(label, v)
        self.wmode.setCurrentIndex(max(self.wmode.findData(s["window_mode"]), 0))
        self.row(0, "Window when cclips opens", self.wmode, "cclips opens this way every time. Maximized fills the screen and keeps the taskbar. Full screen hides it too.", "fullscreen maximize start size")
        self.tray = Switch()
        self.tray.setChecked(s["minimize_to_tray"])
        self.row(0, "Run in background", self.tray, "The X button hides cclips to the system tray instead of closing it, so your hotkeys and recording keep working. Quit from the tray icon.", "tray close minimize")
        self.auto_start = Switch()
        self.auto_start.setChecked(s["start_buffer_on_launch"])
        self.row(0, "Auto-start instant replay", self.auto_start, "Start the replay buffer as soon as cclips opens.", "launch startup replay buffer instant")
        self.win_start = Switch()
        self.win_start.setChecked(bool(s["start_with_windows"]))
        self.row(0, "Start with Windows", self.win_start, "Opens cclips when you sign in to Windows. Windows only.", "boot login startup")
        self.section(0, "Notifications")
        self.popup = Switch()
        self.popup.setChecked(bool(s["clip_popup"]))
        self.row(0, "On-screen notifications", self.popup, "A card slides in over your game when a clip or recording is saved, a recording starts, or something needs you. It cannot show over true exclusive fullscreen.", "popup notification logo saved clip mascot")
        self.notify_hidden = Switch()
        self.notify_hidden.setChecked(bool(s["notify_hidden"]))
        self.row(0, "Keep them out of clips", self.notify_hidden, "You see notifications, your clips do not. Needs Windows 10 version 2004 or newer.", "popup notification hide capture")
        self.rec_badge = Switch()
        self.rec_badge.setChecked(bool(s["rec_badge"]))
        self.row(0, "Recording timer", self.rec_badge, "A small red timer on screen while a recording runs.", "rec badge indicator")
        self.popup_ms = SliderField(500, 10000, int(s["popup_ms"]), 100, width=260, fmt=lambda v: f"{v / 1000:.1f} s", curve=1.6)
        self.row(0, "How long they stay", self.popup_ms, "For clip, recording and screenshot notifications. They appear the moment you press the key.", "popup notification duration time screen")
        self.popup_corner = QComboBox()
        for label, v in (("Top right", "top-right"), ("Top left", "top-left"), ("Bottom right", "bottom-right"), ("Bottom left", "bottom-left")):
            self.popup_corner.addItem(label, v)
        self.popup_corner.setCurrentIndex(max(self.popup_corner.findData(s["popup_corner"]), 0))
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(self.popup_corner)
        h.addWidget(button("Show me", None, lambda: (self.flush(), self.ctx.action.emit("test_popup"))))
        self.row(0, "Position", w, "", "popup notification corner test")
        self.section(0, "Discord")
        self.dc = Switch()
        self.dc.setChecked(bool(s["discord"]))
        self.row(0, "Show on my Discord profile", self.dc, "Shows when replay is on, when you are recording and how many clips you made.", "discord rich presence status rpc")
        self.dc_game = Switch()
        self.dc_game.setChecked(bool(s["discord_game"]))
        self.row(0, "Include the game's name", self.dc_game, "Uses the title of the window in front while replay is on. Off by default, because a title can give away more than a game.", "discord game title privacy")
        self.dc_id = QLineEdit(s["discord_app_id"])
        self.dc_id.setMinimumWidth(240)
        self.dc_id.setPlaceholderText("Built in" if core.DISCORD_APP_ID else "Application ID, numbers only")
        self.row(0, "Application ID", self.dc_id, "" if core.DISCORD_APP_ID else "Discord needs one. At discord.com/developers/applications press New Application, name it cclips, and copy its Application ID here.", "discord client id")
        self.dc_state = muted("")
        self.cols[0].addWidget(self.dc_state)
        self.section(0, "Auto-fix")
        self.fix_clips = Switch()
        self.fix_clips.setChecked(s["autofix_clips"])
        self.row(0, "Repair new clips", self.fix_clips, "Check every new clip and fix problems automatically.", "autofix errors repair")
        self.fix_rec = Switch()
        self.fix_rec.setChecked(s["autofix_recorder"])
        self.row(0, "Repair the recorder", self.fix_rec, "Missing devices or a failing GPU encoder are replaced by one that works.", "autofix errors repair")
        self.keep_bak = Switch()
        self.keep_bak.setChecked(s["keep_backups"])
        self.row(0, "Keep backups", self.keep_bak, "Keep the original file when a clip is repaired.", "autofix backup")

    # ------------------------------------------------------------------ Capture
    def _build_capture(self, s):
        self.section(1, "Video")
        self.source = Seg([("Whole screen", "display"), ("One window", "window")], s["capture_source"])
        self.source.changed.connect(lambda *_: self._src())
        self.row(1, "Record", self.source, "Whole screen records fullscreen games too (keep Desktop Duplication below). One window only works for windowed and borderless games.", "capture display window")
        self.display = QComboBox()
        for i, sc in enumerate(QGuiApplication.screens()):
            size, dpr = sc.size(), sc.devicePixelRatio()
            self.display.addItem(f"Display {i + 1}  -  {int(size.width() * dpr)}x{int(size.height() * dpr)}" + ("  (primary)" if sc == QGuiApplication.primaryScreen() else ""), i)
        self.display.setCurrentIndex(min(int(s["display_index"]), max(self.display.count() - 1, 0)))
        self.row(1, "Monitor", self.display, "", "display screen")
        self.window = QComboBox()
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(self.window, 1)
        h.addWidget(button("Refresh", None, self.load_windows))
        self.row(1, "Game window", w, "", "window game title")
        self.method = Seg([("Desktop Duplication", "ddagrab"), ("GDI (compatible)", "gdigrab")], s["capture"])
        self.row(1, "Capture method", self.method, "Desktop Duplication is smoother, uses the GPU and captures fullscreen games. GDI is slower and only for when Desktop Duplication fails.", "ddagrab gdigrab dxgi")
        self.height = QComboBox()
        for label, v in (("Native resolution", 0), ("Limit to 1440p", 1440), ("Limit to 1080p", 1080), ("Limit to 720p", 720)):
            self.height.addItem(label, v)
        self.height.setCurrentIndex(max(self.height.findData(int(s["max_height"])), 0))
        self.row(1, "Resolution", self.height, "", "scale size")
        self.fps = Seg([("30", 30), ("60", 60), ("120", 120), ("144", 144)], int(s["fps"]))
        self.row(1, "Frame rate", self.fps, "120 and 144 need a fast PC and a GPU encoder.", "fps")
        self.enc = QComboBox()
        for name, val in (("x264 (CPU, works everywhere)", "libx264"), ("NVIDIA NVENC (GPU, lowest impact)", "h264_nvenc"),
                          ("AMD AMF (GPU)", "h264_amf"), ("Intel QuickSync (GPU)", "h264_qsv")):
            self.enc.addItem(name, val)
        self.enc.setCurrentIndex(max(self.enc.findData(s["encoder"]), 0))
        self.row(1, "Encoder", self.enc, "If a GPU encoder is not available cclips falls back to x264 by itself.", "nvenc amf qsv gpu cpu")
        self.codec = Seg([("H.264", "h264"), ("HEVC", "hevc")], s["codec"])
        self.row(1, "Codec", self.codec, "HEVC gives smaller files. Many chat apps and browsers cannot play HEVC, so use H.264 for sharing.", "h264 hevc h265")
        self.rate = Seg([("Constant quality", "crf"), ("Bitrate", "bitrate")], s["rate_control"])
        self.rate.changed.connect(lambda *_: self._rate_changed())
        self.row(1, "Rate control", self.rate, "", "bitrate quality crf")
        self.quality = SliderField(14, 32, int(s["quality"]), width=260, fmt=_qual)
        self.row(1, "Quality", self.quality, "Lower numbers look better and make bigger files. 18 is hard to tell from the game itself.", "crf cq")
        self.kbps = SliderField(1000, 120000, int(s["video_kbps"]), 500, suffix=" kb/s", width=260, curve=2)
        self.row(1, "Video bitrate", self.kbps, "Constant bitrate. 8000 to 20000 suits most games; higher uses more disk.", "bitrate kbps constant")
        self.fmt = Seg([("MP4", "mp4"), ("MKV", "mkv")], s["clip_format"])
        self.row(1, "Saved clip format", self.fmt, "MP4 plays everywhere. MKV survives a crash better.", "mp4 mkv container")
        self.mouse = Switch()
        self.mouse.setChecked(s["draw_mouse"])
        self.row(1, "Mouse cursor", self.mouse, "Show the cursor in clips.", "cursor pointer")

        self.section(1, "Screenshots")
        self.shot_area = Switch()
        self.shot_area.setChecked(s["shot_area"])
        self.row(1, "Choose an area", self.shot_area, "Drag to pick a region. Off takes the whole screen.", "screenshot snip region")
        self.shot_clip = Switch()
        self.shot_clip.setChecked(s["shot_clipboard"])
        self.row(1, "Copy to the clipboard", self.shot_clip, "", "screenshot clipboard")

        self.section(1, "Instant replay")
        self.replay = SliderField(10, 600, int(s["buffer_seconds"]), 5, width=280, fmt=_mmss, curve=2)
        self.row(1, "Replay length", self.replay, "How far back a saved clip reaches. Longer replays use more disk space while they run.", "buffer seconds minutes length")
        self.fresh = Switch()
        self.fresh.setChecked(bool(s["fresh_clips"]))
        self.row(1, "Never repeat footage", self.fresh, "If you clip twice in a row, the second clip starts where the first one ended instead of overlapping it.", "fresh new overlap duplicate")
        self.seg_len = Seg([("1s", 1), ("2s", 2), ("4s", 4)], int(s["segment_len"]))
        self.row(1, "Segment length", self.seg_len, "Shorter segments save closer to the moment you press the hotkey. 1s is best for most PCs.", "segment")
        self.note(1, "Fullscreen games: use Whole screen with Desktop Duplication. Single window capture does not include the overlays.")

    # ------------------------------------------------------------------ Audio
    def _build_audio(self, s):
        self.section(2, "Devices")
        self.desk = QComboBox()
        self.mic = QComboBox()
        for cb, cur in ((self.desk, s["desktop_audio"]), (self.mic, s["mic_audio"])):
            self._fill_dev(cb, [], cur)
        self.row(2, "System / game audio", self.desk, "Pick the speakers or headset you hear the game on and cclips records exactly that. Stereo Mix and virtual cables work too.", "desktop playback loopback stereo mix output speakers headset")
        self.row(2, "Microphone", self.mic, "Every recording device Windows knows about. Pick 'Not recording' to skip it.", "mic input recording device")
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(button("Refresh devices", None, self.load_devices))
        h.addWidget(button("Auto-detect", None, self.autodetect))
        self.row(2, "Devices", w, "", "refresh detect")
        self.dev_note = muted("")
        self.cols[2].addWidget(self.dev_note)
        self.section(2, "Levels")
        self.desk_vol = self._vol(s["desktop_vol"])
        self.mic_vol = self._vol(s["mic_vol"])
        self.row(2, "System audio volume", self.desk_vol[0], "", "volume level")
        self.row(2, "Microphone volume", self.mic_vol[0], "100% is exactly what Windows sends. If a device is quiet, raise it here (up to 400%) or turn up its level in Windows Sound settings. Both are saved as separate tracks, so you can rebalance them later in the editor.", "volume level")
        self.section(2, "Quality")
        self.abr = QComboBox()
        for k, title, _ in core.AUDIO_BITRATES:
            self.abr.addItem(f"{k} kb/s  -  {title}", k)
        self.abr.setCurrentIndex(max(self.abr.findData(int(s["audio_kbps"])), 0))
        self.abr_note = muted("")
        self.abr.currentIndexChanged.connect(lambda: self.abr_note.setText(core.bitrate_note(self.abr.currentData())))
        self.abr_note.setText(core.bitrate_note(self.abr.currentData()))
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(self.abr)
        h.addWidget(button("Guide", None, lambda: BitrateGuide(self).exec()))
        self.row(2, "Recording audio bitrate", w, "", "bitrate kbps aac")
        self.cols[2].addWidget(self.abr_note)

    def _vol(self, v):
        f = SliderField(0, 400, int(v), 5, suffix="%", width=260)
        return f, f

    def _fill_dev(self, cb: QComboBox, entries, cur, first="Not recording"):
        """entries: [(label, value)] where value None marks a non-selectable group header."""
        from PySide6.QtGui import QStandardItem
        cb.blockSignals(True)
        cb.clear()
        cb.addItem(first, "")
        for label, val in entries:
            if val is None:
                it = QStandardItem(label)
                it.setFlags(Qt.NoItemFlags)
                f = it.font()
                f.setBold(True)
                it.setFont(f)
                cb.model().appendRow(it)
            else:
                cb.addItem(label, val)
        if cur and cb.findData(cur) < 0:
            cb.addItem(f"{cur.replace('loop:', '')}  (not currently found)", cur)
        cb.setCurrentIndex(max(cb.findData(cur), 0))
        cb.blockSignals(False)
        fit_combo(cb)

    # ------------------------------------------------------------------ Hotkeys
    def _build_hotkeys(self, s):
        self.note(3, "Global shortcuts work while a game is focused. Click a box and press the combination; "
                     "Backspace clears it. Any combination works, for example Alt+F9, Ctrl+Shift+F12 or Win+F9.")
        self.section(3, "Global shortcuts")
        self.hold = Switch()
        self.hold.setChecked(bool(s["hold_record"]))
        self.hold.toggled.connect(lambda *_: self._hold_changed())
        self.row(3, "One key for both", self.hold, "Tap the replay key to save a clip. Hold it to start or stop a recording. No second key needed.", "hold tap single same key record")
        self.hold_ms = SliderField(300, 2000, int(s["hold_ms"]), 50, width=240, fmt=lambda v: f"{v / 1000:.2f} s")
        self.row(3, "Hold time", self.hold_ms, "How long to hold the key before a recording starts or stops.", "hold duration time")
        self.hk_clip = QKeySequenceEdit(to_seq(s["hotkey"]))
        self.hk_rec = QKeySequenceEdit(to_seq(s["record_hotkey"]))
        self.hk_shot = QKeySequenceEdit(to_seq(s["shot_hotkey"]))
        for label, e in (("Save instant replay", self.hk_clip), ("Start / stop recording", self.hk_rec), ("Take a screenshot", self.hk_shot)):
            if hasattr(e, "setMaximumSequenceLength"):
                e.setMaximumSequenceLength(1)
            e.setMinimumWidth(220)
            self.row(3, label, e, "", "hotkey shortcut key")
        self.note(3, "If pressing a shortcut does nothing, another program grabbed it first. NVIDIA's overlay helper (nvsphelper64.exe) and AMD Radeon "
                     "software keep Alt+Z, Alt+F9, Alt+F10 and Alt+R registered even when their overlays are off. Pick another combination, "
                     "or change theirs in the GeForce / Radeon overlay settings. If your game runs as administrator, start cclips as administrator too.")
        self.section(3, "In-app shortcuts")
        for k, d in IN_APP_KEYS:
            w = QWidget()
            h = QHBoxLayout(w)
            h.setContentsMargins(0, 2, 0, 2)
            kl = QLabel(k)
            kl.setMinimumWidth(170)
            kl.setProperty("muted", True)
            h.addWidget(kl)
            h.addWidget(QLabel(d))
            h.addStretch(1)
            self.cols[3].addWidget(w)
            self.rows.append((3, w, k, f"{k} {d}".lower()))

    # ------------------------------------------------------------------ Storage
    def _build_storage(self, s):
        self.section(4, "Folders")
        self.clips_dir = self.folder_row(4, "Clips folder", s["output_dir"], "Saved replay clips. Existing files stay where they are.")
        self.rec_dir = self.folder_row(4, "Recordings folder", s["recordings_dir"])
        self.shot_dir = self.folder_row(4, "Screenshots folder", s["screenshots_dir"], "", "Clips folder / Screenshots")
        self.buf_dir = self.folder_row(4, "Replay buffer folder", s["buffer_dir"], "The scratch space the live replay writes to. Put it on a fast drive with free space.", "Inside the cclips data folder")
        self.section(4, "Saving")
        self.name_t = QLineEdit(s["name_template"])
        self.name_t.setMinimumWidth(300)
        self.name_t.textChanged.connect(self._name_preview)
        self.row(4, "File name", self.name_t, "", "template name game date time")
        self.name_prev = muted("")
        self.cols[4].addWidget(self.name_prev)
        self.strip = Switch()
        self.strip.setChecked(bool(s["strip_metadata"]))
        self.row(4, "Remove metadata", self.strip, "Strip tags from saved clips.", "privacy")
        self.min_free = SliderField(0, 100, int(s["min_free_gb"]), 1, suffix=" GB", zero_text="Off")
        self.row(4, "Stop safely below", self.min_free, "Recording stops and keeps what it has when free space drops under this.", "disk space")
        self.section(4, "Cache")
        self.cache_limit = SliderField(1, 100, int(s["cache_limit_gb"]), 1, suffix=" GB")
        self.row(4, "Cache limit", self.cache_limit, "Thumbnails and temporary files. The oldest are removed when it is full.", "thumbnails")
        self.cache_lbl = muted("")
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(button("Clear cache", "danger", self.clear_cache))
        h.addWidget(self.cache_lbl)
        self.row(4, "Cache", w, "", "clear thumbnails")
        self.section(4, "Clean up")
        self.clean_cache = self._days(s["cleanup_cache"])
        self.clean_jobs = self._days(s["cleanup_jobs"])
        self.row(4, "Delete cache files", self.clean_cache, "Your clips are never deleted automatically.", "cleanup old")
        self.row(4, "Remove finished jobs", self.clean_jobs, "Kept until you clear them in the Queue (the newest 300 are remembered).", "cleanup queue")
        self.section(4, "App folders")
        for label, path in (("Settings and logs", core.data_dir()), ("Cache", core.data_dir() / "thumbs")):
            w = QWidget()
            h = QHBoxLayout(w)
            h.setContentsMargins(0, 0, 0, 0)
            l = QLabel(str(path))
            l.setTextInteractionFlags(Qt.TextSelectableByMouse)
            h.addWidget(l)
            h.addWidget(button("Open", None, lambda _=False, p=path: (Path(p).mkdir(parents=True, exist_ok=True), core.open_folder(p))))
            self.row(4, label, w, "", "folder")

    def _days(self, cur):
        cb = QComboBox()
        for t, v in (("Never (keep until I delete them)", "never"), ("After 1 day", "1"), ("After 7 days", "7"), ("After 30 days", "30")):
            cb.addItem(t, v)
        cb.setCurrentIndex(max(cb.findData(str(cur)), 0))
        return cb

    def _name_preview(self):
        p = core.name_from_template(self.name_t.text(), ".mp4", "/nonexistent-preview", "Ascendia Online", "clip")
        self.name_prev.setText("Example:  " + p.name)

    def refresh_cache(self):
        size, n = core.dir_size(core.data_dir() / "thumbs")
        self.cache_lbl.setText(f"{core.fmt_size(size)} in {n} file{'s' if n != 1 else ''}")

    def clear_cache(self):
        shutil.rmtree(core.data_dir() / "thumbs", ignore_errors=True)
        self.refresh_cache()
        self.ctx.toast("Cache cleared.")

    # ------------------------------------------------------------------ Performance
    def _build_performance(self, s):
        self.section(5, "Job scheduling")
        self.heavy = Seg([("1", 1), ("2", 2), ("3", 3)], int(s["heavy_jobs"]))
        self.light = Seg([("1", 1), ("2", 2), ("3", 3), ("4", 4), ("6", 6)], int(s["light_jobs"]))
        self.hold_jobs = Switch()
        self.hold_jobs.setChecked(s["hold_jobs_while_recording"])
        self.row(5, "Heavy jobs at once", self.heavy, "Exports and compressions. More at once is faster overall only if your CPU or GPU has room.", "encode export compress parallel")
        self.row(5, "Light jobs at once", self.light, "Quick jobs like repairs and stream-copy saves.", "parallel")
        self.row(5, "Hold heavy jobs while recording", self.hold_jobs, "Exports and compressions wait until you stop, so they never compete with your game.", "record pause queue")
        self.section(5, "Keeping games smooth")
        self.rec_prio = QComboBox()
        for label, v in (("Automatic (recommended)", "auto"), ("Normal", "normal"), ("Above normal", "above")):
            self.rec_prio.addItem(label, v)
        self.rec_prio.setCurrentIndex(max(self.rec_prio.findData(s["recorder_prio"]), 0))
        self.gpu = Switch()
        self.gpu.setChecked(bool(s.get("prefer_gpu", True)))
        self.row(5, "Use graphics card to record", self.gpu, "Encodes on NVENC / AMF / QuickSync when one works, so the CPU stays free for the game. This is the biggest fix for stutter.", "gpu nvenc stutter lag encoder")
        self.load_lbl = muted("Measuring...")
        self.row(5, "CPU use right now", self.load_lbl, "The whole processor is 100%, like in Task Manager.", "cpu usage resources load lag")
        self.row(5, "Recorder priority", self.rec_prio, "Automatic gives the recorder no priority over your game. Above normal can make clips steadier when the CPU is full, but it can cost game fps and make the mouse jumpy.", "cpu stutter lag fps priority")
        self.job_prio = QComboBox()
        for label, v in (("Lowest (background)", "idle"), ("Below normal (recommended)", "below"), ("Normal", "normal")):
            self.job_prio.addItem(label, v)
        self.job_prio.setCurrentIndex(max(self.job_prio.findData(s["job_priority"]), 0))
        self.row(5, "Export priority", self.job_prio, "Exports and compressions run behind everything else.", "cpu stutter lag priority")
        self.job_threads = SliderField(0, 16, int(s["job_threads"]), 1, zero_text="Automatic", width=220)
        self.row(5, "Export CPU threads", self.job_threads, "Cap how many CPU threads exports may use. Automatic uses as many as are free.", "cpu threads cores")

    def show_load(self, app: float, rec: float, rb):
        t = f"cclips: {app + rec:.1f}%   (recording {rec:.1f}%, window {app:.1f}%)"
        if rb:
            s = rb.s
            way = ("Everything happens on your graphics card." if rb.gpu_direct() else "The processor converts the picture, the graphics card encodes it."
                   if s["encoder"] != "libx264" else "The processor does the encoding. Turn on the graphics card above if you can.")
            t += f"\n{way}  {s['fps']} frames / s" + (", fewer frames use less" if int(s["fps"]) > 60 and not rb.gpu_direct() else "")
        else:
            t += "\nReplay is off. Turn it on to see what recording uses."
        self.load_lbl.setText(t)

    # ------------------------------------------------------------------ Appearance
    def _build_appearance(self, s):
        self.section(6, "Theme")
        self.theme = QComboBox()
        self.theme.addItems(list(theme.THEMES))
        self.theme.setCurrentText(s["theme"])
        self.theme.currentTextChanged.connect(self._theme)
        self.row(6, "Colour theme", self.theme, "", "colors colours dark light")
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(button("Custom accent colour...", None, self.pick_accent))
        h.addWidget(button("Reset accent", None, self.reset_accent))
        self.row(6, "Accent colour", w, "", "color custom")

    # ------------------------------------------------------------------ Updates and ffmpeg
    def _build_updates(self, s):
        self.section(7, "Updates")
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(muted(f"Updates come from github.com/{core.UPDATE_REPO}"), 1)
        h.addWidget(button("Check now", None, lambda: self.ctx.gotoPage.emit("__check_update__")))
        self.row(7, "Updates", w, f"You have cclips {core.VERSION}. It checks for new releases when it starts.", "github version update")
        self.auto_inst = Switch()
        self.auto_inst.setChecked(bool(s["auto_install_updates"]))
        self.row(7, "Update without asking", self.auto_inst, "Pressing the green update button downloads and installs the new version straight away, then restarts cclips. Off shows a confirmation first.", "update install automatic")
        self.section(7, "ffmpeg")
        self.ff_lbl = muted("")
        self.cols[7].addWidget(self.ff_lbl)
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        self.dl_btn = button("Download / update ffmpeg", None, lambda: self.ctx.gotoPage.emit("__download_ffmpeg__"))
        h.addWidget(self.dl_btn)
        h.addWidget(button("Choose ffmpeg folder...", None, self.pick_ffmpeg))
        self.row(7, "ffmpeg", w, "", "encoder tools download")
        self.refresh_tools()

    # ------------------------------------------------------------------ logic
    def _src(self):
        win = self.source.value() == "window"
        self.hidden_rows -= {"Game window", "Monitor", "Capture method"}
        self.hidden_rows |= {"Game window"} if not win else {"Monitor", "Capture method"}
        self._filter()

    def _hold_changed(self):
        on = self.hold.isChecked()
        self.hidden_rows.discard("Start / stop recording")
        self.hidden_rows.discard("Hold time")
        if on:
            self.hidden_rows.add("Start / stop recording")
        else:
            self.hidden_rows.add("Hold time")
        self._filter()

    def _rate_changed(self):
        crf = self.rate.value() == "crf"
        self.quality.setEnabled(crf)
        self.kbps.setEnabled(not crf)

    def load_windows(self):
        cur = self.ctx.settings["window_title"]
        self.window.clear()
        self.window.addItem("Choose a window...", "")
        for t in core.list_windows():
            self.window.addItem(t, t)
        if cur and self.window.findData(cur) < 0:
            self.window.addItem(f"{cur}  (not open right now)", cur)
        self.window.setCurrentIndex(max(self.window.findData(cur), 0))
        fit_combo(self.window)

    def load_devices(self):
        tools = self.ctx.tools
        if not tools:
            return
        d, m = self.desk.currentData() or "", self.mic.currentData() or ""
        qt = core.qt_audio_devices()              # must be read on the GUI thread
        self.ctx.run(lambda emit, cancel: core.list_audio_devices(tools), lambda names: self._devices(names, qt, d, m))

    def _devices(self, names, qt, d, m):
        self.choices = ch = core.audio_choices(names, qt)
        self._fill_dev(self.desk, ch["outputs"], d, "Not recording")
        self._fill_dev(self.mic, ch["inputs"], m, "Not recording")
        n_out = len([o for o in ch["outputs"] if o[1] and o[1] != "loop:"])
        n_in = len([o for o in ch["inputs"] if o[1]])
        msg = f"{n_in} recording device(s) and {n_out} playback/loopback device(s) found."
        if core.IS_WIN and not core.loopback_supported():
            msg += " Recording a playback device needs the 'pyaudiowpatch' package (pip install pyaudiowpatch); until then use Stereo Mix or a virtual cable."
        elif not n_in and not n_out:
            msg = "No audio devices were found. Check that they are enabled in Windows Sound settings."
        self.dev_note.setText(msg)

    def autodetect(self):
        ch = getattr(self, "choices", None)
        if not ch:
            self.load_devices()
            return
        desk, mic = ch["auto_desk"], ch["auto_mic"]
        if desk == "loop:" and not core.loopback_supported():
            names = [v for _, v in ch["outputs"] if v and not v.startswith("loop:") and any(h in v.lower() for h in core.LOOPBACK_HINTS)]
            desk = names[0] if names else ""
        desk and self.desk.setCurrentIndex(max(self.desk.findData(desk), 0))
        mic and self.mic.setCurrentIndex(max(self.mic.findData(mic), 0))
        self.touch()
        self.ctx.toast(f"System audio: {self.desk.currentText().split('   ')[0] if desk else 'none found'}   Mic: {self.mic.currentText().split('   ')[0] if mic else 'none found'}")

    def _theme(self, name):
        self.ctx.settings["theme"] = name
        self.ctx.settings.save()
        self.ctx.themeChanged.emit()

    def pick_accent(self):
        c = QColorDialog.getColor(QColor(theme.current["accent"]), self, "Accent colour")
        if c.isValid():
            self.ctx.settings["accent"] = c.name()
            self.ctx.settings.save()
            self.ctx.themeChanged.emit()

    def reset_accent(self):
        self.ctx.settings["accent"] = ""
        self.ctx.settings.save()
        self.ctx.themeChanged.emit()

    def pick_ffmpeg(self):
        d = QFileDialog.getExistingDirectory(self, "Folder containing ffmpeg and ffprobe")
        if d:
            self.ctx.settings["ffmpeg_dir"] = d
            self.ctx.settings.save()
            self.ctx.gotoPage.emit("__reload_tools__")

    def refresh_tools(self):
        t = self.ctx.tools
        if t:
            self.ff_lbl.setText(f"ffmpeg ready: {core.ffmpeg_version(t)}\n{t.ffmpeg}")
            self.dl_btn.setVisible(core.IS_WIN)
        else:
            self.ff_lbl.setText("ffmpeg was not found. cclips needs it to record, edit and compress.")
            self.dl_btn.setVisible(core.IS_WIN)

    def collect(self):
        s = self.ctx.settings
        s["output_dir"] = self.clips_dir.text().strip() or core.DEFAULTS["output_dir"]
        s["recordings_dir"] = self.rec_dir.text().strip() or core.DEFAULTS["recordings_dir"]
        s["screenshots_dir"], s["buffer_dir"] = self.shot_dir.text().strip(), self.buf_dir.text().strip()
        s["start_buffer_on_launch"], s["minimize_to_tray"] = self.auto_start.isChecked(), self.tray.isChecked()
        s["start_with_windows"] = self.win_start.isChecked()
        s["autofix_clips"], s["autofix_recorder"], s["keep_backups"] = self.fix_clips.isChecked(), self.fix_rec.isChecked(), self.keep_bak.isChecked()
        s["capture_source"], s["display_index"] = self.source.value(), int(self.display.currentData() or 0)
        s["window_title"], s["capture"] = self.window.currentData() or "", self.method.value()
        s["fps"], s["encoder"], s["quality"] = self.fps.value(), self.enc.currentData(), self.quality.value()
        s["codec"], s["rate_control"], s["video_kbps"], s["clip_format"] = self.codec.value(), self.rate.value(), self.kbps.value(), self.fmt.value()
        s["max_height"], s["draw_mouse"] = self.height.currentData(), self.mouse.isChecked()
        s["buffer_seconds"] = self.replay.value()
        s["segment_len"] = self.seg_len.value()
        s["desktop_audio"], s["mic_audio"] = self.desk.currentData() or "", self.mic.currentData() or ""
        s["desktop_vol"], s["mic_vol"] = self.desk_vol[1].value(), self.mic_vol[1].value()
        s["audio_kbps"] = self.abr.currentData()
        s["hotkey"], s["record_hotkey"] = from_seq(self.hk_clip) or "f9", from_seq(self.hk_rec) or "f10"
        s["shot_hotkey"] = from_seq(self.hk_shot) or "f11"
        s["shot_area"], s["shot_clipboard"] = self.shot_area.isChecked(), self.shot_clip.isChecked()
        s["hold_record"], s["hold_ms"] = self.hold.isChecked(), self.hold_ms.value()
        s["clip_popup"], s["popup_ms"], s["popup_corner"] = self.popup.isChecked(), self.popup_ms.value(), self.popup_corner.currentData()
        s["notify_hidden"], s["rec_badge"] = self.notify_hidden.isChecked(), self.rec_badge.isChecked()
        s["fresh_clips"] = self.fresh.isChecked()
        s["discord"], s["discord_game"], s["discord_app_id"] = self.dc.isChecked(), self.dc_game.isChecked(), self.dc_id.text().strip()
        s["prefer_gpu"] = self.gpu.isChecked()
        s["recorder_prio"], s["job_priority"], s["job_threads"] = self.rec_prio.currentData(), self.job_prio.currentData(), self.job_threads.value()
        s["auto_install_updates"] = self.auto_inst.isChecked()
        s["window_mode"] = self.wmode.currentData()
        s["name_template"] = self.name_t.text().strip() or "{game} {date} {time}"
        s["strip_metadata"], s["min_free_gb"] = self.strip.isChecked(), self.min_free.value()
        s["cache_limit_gb"] = self.cache_limit.value()
        s["cleanup_cache"], s["cleanup_jobs"] = self.clean_cache.currentData(), self.clean_jobs.currentData()
        s["heavy_jobs"], s["light_jobs"], s["hold_jobs_while_recording"] = self.heavy.value(), self.light.value(), self.hold_jobs.isChecked()
        s.save()

    def save(self):
        before = self.ctx.settings["start_with_windows"]
        self.collect()
        s = self.ctx.settings
        if s["desktop_audio"].startswith("loop:") and not core.loopback_supported():
            s["desktop_audio"] = ""
            self.ctx.log("Audio", "Recording a playback device needs the 'pyaudiowpatch' package, which is missing, so system audio was turned off. "
                                  "Reinstall cclips from the latest setup, or pick Stereo Mix / a virtual cable.")
            self.ctx.toast("System audio needs 'pyaudiowpatch' and isn't available, so it was turned off. See Errors.")
            self._fill_dev(self.desk, (getattr(self, "choices", None) or {"outputs": []})["outputs"], "")
        if s["desktop_audio"] and s["desktop_audio"] == s["mic_audio"]:
            self.ctx.toast("System audio and microphone are the same device, so the microphone was turned off.")
            s["mic_audio"] = ""
            self._fill_dev(self.mic, (getattr(self, "choices", None) or {"inputs": []})["inputs"], "")
        if self.ctx.settings["start_with_windows"] != before and core.IS_WIN:
            err = core.set_start_with_windows(self.ctx.settings["start_with_windows"])
            err and self.ctx.log("Settings", f"Start with Windows: {err}")
        self.saved.setText("Saved.")
        self.ctx.settingsChanged.emit()

    def reload_from_settings(self):
        """After auto-fix changed encoder/devices."""
        s = self.ctx.settings
        self.enc.setCurrentIndex(max(self.enc.findData(s["encoder"]), 0))
        self.method.set(s["capture"])
        self.fps.set(int(s["fps"]))
        self.codec.set(s["codec"])
        ch = getattr(self, "choices", None) or {"outputs": [], "inputs": []}
        self._fill_dev(self.desk, ch["outputs"], s["desktop_audio"])
        self._fill_dev(self.mic, ch["inputs"], s["mic_audio"])
