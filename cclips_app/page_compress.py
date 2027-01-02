"""Compressor: drop videos, pick a preset, hit a target file size / constant quality / bitrate. Batch, queued."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QComboBox, QFileDialog, QGridLayout, QHBoxLayout, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem, QVBoxLayout,
                               QWidget)

from . import core
from .export import CONTAINER_EXT, DEFAULT_CRF, ENCODERS, Job, Track, encoder_choices, encoder_works, run_export
from .page_editor import BitrateGuide
from .ui_common import Ctx, Seg, SliderField, SmoothScrollArea, Switch, button, card, fit_combo, muted, polish

VIDEO_EXTS = (".mp4", ".mkv", ".mov", ".webm", ".avi", ".m4v", ".flv", ".ts", ".wmv")

PRESETS = {
    "Balanced":         dict(rate="crf", crf=23, codec="h264", speed="medium", container="mp4", audio="mix"),
    "High quality":     dict(rate="crf", crf=18, codec="h264", speed="slow", container="mp4", audio="mix"),
    "Small file (HEVC)": dict(rate="crf", crf=28, codec="hevc", speed="medium", container="mp4", audio="mix"),
    "Share under 8 MB":  dict(rate="size", mb=8, codec="h264", speed="medium", container="mp4", audio="mix"),
    "Share under 10 MB": dict(rate="size", mb=10, codec="h264", speed="medium", container="mp4", audio="mix"),
    "Share under 25 MB": dict(rate="size", mb=25, codec="h264", speed="medium", container="mp4", audio="mix"),
    "Share under 50 MB": dict(rate="size", mb=50, codec="h264", speed="medium", container="mp4", audio="mix"),
    "Custom":           None,
}
ENC_LABEL = {"libx264": "x264 (CPU)", "libx265": "x265 (CPU)", "libsvtav1": "SVT-AV1 (CPU)", "libaom-av1": "libaom AV1 (CPU, slow)",
             "libvpx-vp9": "libvpx VP9 (CPU)"}


def enc_label(e: str) -> str:
    if e in ENC_LABEL:
        return ENC_LABEL[e]
    return {"nvenc": "NVIDIA NVENC (GPU)", "qsv": "Intel QuickSync (GPU)", "amf": "AMD AMF (GPU)"}[next(k for k in ("nvenc", "qsv", "amf") if k in e)]


class CompressPage(QWidget):
    def __init__(self, ctx: Ctx):
        super().__init__()
        self.ctx = ctx
        self.setAcceptDrops(True)
        self.hw_ok: dict = {}
        self._loading = False

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(16)

        # ---------------- left: files
        left = QVBoxLayout()
        left.addWidget(muted("Exact file sizes, constant quality or bitrate. Your originals are never touched: results are new files."))
        row = QHBoxLayout()
        row.addWidget(button("Add files...", None, self.add_files))
        row.addWidget(button("From my clips...", None, self.add_from_clips))
        row.addWidget(button("Remove", None, self.remove_sel))
        row.addWidget(button("Clear", None, lambda: self.files.clear() or self._refresh_btn()))
        row.addStretch(1)
        left.addLayout(row)
        self.files = QListWidget()
        self.files.setSelectionMode(QListWidget.ExtendedSelection)
        left.addWidget(self.files, 1)
        self.drop_hint = muted("Drop videos here, or use Add files. Several files share the same settings (batch).")
        self.drop_hint.setAlignment(Qt.AlignCenter)
        left.addWidget(self.drop_hint)
        root.addLayout(left, 1)

        # ---------------- right: settings
        scroll = SmoothScrollArea()
        scroll.setWidgetResizable(True)
        scroll.fit_width(470)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        holder = QWidget()
        right = QVBoxLayout(holder)
        right.setContentsMargins(0, 0, 8, 0)
        right.setSpacing(12)

        c, l = card("Preset")
        self.preset = QComboBox()
        self.preset.addItems(list(PRESETS))
        self.preset.currentTextChanged.connect(self._apply_preset)
        l.addWidget(self.preset)
        self.preset_note = muted("")
        l.addWidget(self.preset_note)
        right.addWidget(c)

        c, l = card("Rate control")
        self.rate = Seg([("Target file size", "size"), ("Constant quality", "crf"), ("Target bitrate", "abr")], "crf")
        self.rate.changed.connect(lambda *_: self._rate_changed())
        l.addWidget(self.rate)
        self.size_row = QWidget()
        sr = QVBoxLayout(self.size_row)
        sr.setContentsMargins(0, 0, 0, 0)
        r1 = QHBoxLayout()
        r1.addWidget(QLabel("Size"))
        self.mb = SliderField(0.5, 500, 10, 0.5, suffix=" MB", decimals=1, width=0, curve=2)
        self.mb.valueChanged.connect(self._custom)
        r1.addWidget(self.mb, 1)
        sr.addLayout(r1)
        r2 = QHBoxLayout()
        for mb in (8, 10, 25, 50, 100):
            r2.addWidget(button(str(mb), "chip", lambda _=False, m=mb: self.mb.setValue(m)))
        sr.addLayout(r2)
        sr.addWidget(muted("Lands just under the target; it retries by itself if it overshoots. Upload limits change, so check yours."))
        l.addWidget(self.size_row)
        self.q_row = QWidget()
        qr = QHBoxLayout(self.q_row)
        qr.setContentsMargins(0, 0, 0, 0)
        qr.addWidget(QLabel("Quality"))
        self.q_spin = SliderField(10, 45, 23, 1, width=0)
        self.q_spin.valueChanged.connect(self._custom)
        qr.addWidget(self.q_spin, 1)
        l.addWidget(self.q_row)
        self.b_row = QWidget()
        br = QHBoxLayout(self.b_row)
        br.setContentsMargins(0, 0, 0, 0)
        br.addWidget(QLabel("Bitrate"))
        self.kbps = SliderField(300, 100000, 8000, 100, suffix=" kb/s", width=0, curve=2.5)
        self.kbps.valueChanged.connect(self._custom)
        br.addWidget(self.kbps, 1)
        l.addWidget(self.b_row)
        right.addWidget(c)

        c, l = card("Video")
        self.codec = Seg([("H.264", "h264"), ("HEVC", "hevc"), ("AV1", "av1"), ("VP9", "vp9")], "h264")
        self.codec.changed.connect(lambda *_: self._codec_changed())
        l.addWidget(self.codec)
        self.compat = muted("")
        l.addWidget(self.compat)
        g = QGridLayout()
        g.setVerticalSpacing(8)
        g.setColumnStretch(1, 1)
        self.enc = QComboBox()
        self.speed = QComboBox()
        for t, v in (("Fast", "veryfast"), ("Medium", "medium"), ("Slow (smaller)", "slow")):
            self.speed.addItem(t, v)
        self.speed.setCurrentIndex(1)
        self.res = QComboBox()
        self.res.addItem("Keep source resolution", "source")
        self.res.addItem("Auto (for target size)", "auto")
        for h in (1440, 1080, 720, 480, 360, 240):
            self.res.addItem(f"{h}p", str(h))
        self.fps = QComboBox()
        for t, v in (("Same as source", 0), ("Limit to 60", 60), ("Limit to 30", 30), ("Limit to 24", 24)):
            self.fps.addItem(t, v)
        self.container = Seg([("MP4", "mp4"), ("MKV", "mkv"), ("WebM", "webm")], "mp4")
        self.container.changed.connect(lambda *_: self._container_changed())
        for r, (t, w) in enumerate((("Encoder", self.enc), ("Speed", self.speed), ("Resolution", self.res),
                                    ("Frame rate", self.fps), ("Container", self.container))):
            g.addWidget(QLabel(t), r, 0)
            g.addWidget(w, r, 1)
        l.addLayout(g)
        right.addWidget(c)

        c, l = card("Audio")
        self.audio = Seg([("Mix into one", "mix"), ("Keep tracks", "keep"), ("No audio", "none")], "mix")
        l.addWidget(self.audio)
        g = QGridLayout()
        g.setColumnStretch(1, 1)
        self.acodec = Seg([("AAC", "aac"), ("Opus", "opus")], "aac")
        self.abr = QComboBox()
        self.abr.addItem("Auto (recommended)", 0)
        for k, title, _ in core.AUDIO_BITRATES:
            self.abr.addItem(f"{k} kb/s  -  {title}", k)
        g.addWidget(QLabel("Codec"), 0, 0)
        g.addWidget(self.acodec, 0, 1)
        g.addWidget(QLabel("Bitrate"), 1, 0)
        g.addWidget(self.abr, 1, 1)
        l.addLayout(g)
        l.addWidget(button("Audio bitrate guide", None, lambda: BitrateGuide(self).exec()))
        right.addWidget(c)

        c, l = card("Output")
        self.out_dir = QLineEdit()
        self.out_dir.setPlaceholderText("Same folder as each source")
        row = QHBoxLayout()
        row.addWidget(self.out_dir, 1)
        row.addWidget(button("Browse...", None, self._browse))
        l.addLayout(row)
        self.name_t = QLineEdit("{name}_compressed")
        l.addWidget(QLabel("File name  ({name} = original name)"))
        l.addWidget(self.name_t)
        self.strip = Switch("Remove metadata")
        l.addWidget(self.strip)
        right.addWidget(c)

        self.go = button("Compress", "primary", self.start)
        right.addWidget(self.go)
        right.addStretch(1)
        scroll.setWidget(holder)
        polish(holder)
        root.addWidget(scroll)

        self._restore()
        self._rate_changed()
        self._refresh_btn()
        self._probed = False

    # ------------------------------------------------------------------ files
    def add_paths(self, paths):
        have = {self.files.item(i).data(Qt.UserRole) for i in range(self.files.count())}
        for p in paths:
            if p in have or not p.lower().endswith(VIDEO_EXTS):
                continue
            it = QListWidgetItem(f"{Path(p).name}\n{core.fmt_size(Path(p).stat().st_size)}  \u00b7  {Path(p).parent}")
            it.setData(Qt.UserRole, p)
            self.files.addItem(it)
        self._refresh_btn()

    def add_files(self):
        ps, _ = QFileDialog.getOpenFileNames(self, "Choose videos", self.ctx.settings["output_dir"],
                                             "Video (" + " ".join("*" + e for e in VIDEO_EXTS) + ")")
        self.add_paths(ps)

    def add_from_clips(self):
        ps, _ = QFileDialog.getOpenFileNames(self, "Choose clips", self.ctx.settings["output_dir"],
                                             "Video (" + " ".join("*" + e for e in core.CLIP_EXTS) + ")")
        self.add_paths(ps)

    def remove_sel(self):
        for it in self.files.selectedItems():
            self.files.takeItem(self.files.row(it))
        self._refresh_btn()

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        self.add_paths([u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()])

    def _refresh_btn(self):
        n = self.files.count()
        self.go.setText(f"Compress {n} file{'s' if n != 1 else ''}" if n else "Compress")
        self.go.setEnabled(n > 0)
        self.drop_hint.setVisible(n == 0)

    def _browse(self):
        d = QFileDialog.getExistingDirectory(self, "Output folder", self.out_dir.text() or self.ctx.settings["output_dir"])
        if d:
            self.out_dir.setText(d)

    # ------------------------------------------------------------------ settings logic
    def showEvent(self, e):
        super().showEvent(e)
        if not self._probed and self.ctx.tools:
            self._probed = True
            self._populate_codecs()

    def _populate_codecs(self):
        ff = self.ctx.tools.ffmpeg
        avail = {c for c in ENCODERS if encoder_choices(ff, c)}
        self.codec.set_enabled_values(avail)
        self._fill_encoders()
        hw = [e for c in ENCODERS for e in encoder_choices(ff, c) if any(m in e for m in ("nvenc", "qsv", "amf"))]
        if hw:       # test the GPU encoders in the background, they are listed even without a matching GPU
            self.ctx.run(lambda emit, cancel: {e: encoder_works(ff, e) for e in hw}, self._hw_done)

    def _hw_done(self, res):
        self.hw_ok = res
        self._fill_encoders()

    def _fill_encoders(self):
        if not self.ctx.tools:
            return
        cur = self.enc.currentData()
        self.enc.blockSignals(True)
        self.enc.clear()
        self.enc.addItem("Auto (GPU if it works, else CPU)", "auto")
        for e in encoder_choices(self.ctx.tools.ffmpeg, self.codec.value()):
            ok = self.hw_ok.get(e, True)
            self.enc.addItem(enc_label(e) + ("" if ok else "  - not available on this PC"), e)
            if not ok:
                self.enc.model().item(self.enc.count() - 1).setEnabled(False)
        self.enc.setCurrentIndex(max(self.enc.findData(cur), 0))
        self.enc.blockSignals(False)
        fit_combo(self.enc, 400)

    def _codec_changed(self):
        c = self.codec.value()
        self.q_spin.blockSignals(True)
        self.q_spin.setValue(DEFAULT_CRF[c])
        self.q_spin.blockSignals(False)
        self.compat.setText({"h264": "Plays everywhere: Discord, browsers, phones.",
                             "hevc": "About half the size of H.264, but many browsers and Discord will not play it. Great for storage.",
                             "av1": "Smallest files, slow to encode. Newer devices and browsers only.",
                             "vp9": "Good for WebM and the web, slow to encode."}[c])
        if c in ("vp9", "av1") and self.container.value() == "mp4" and c == "vp9":
            pass
        if self.container.value() == "webm" and c not in ("vp9", "av1"):
            self.container.set("mp4")
        self._fill_encoders()
        self._custom()

    def _container_changed(self):
        if self.container.value() == "webm":
            if self.codec.value() not in ("vp9", "av1"):
                self.codec.set("vp9" if "vp9" in [c for c in ENCODERS if self.ctx.tools and encoder_choices(self.ctx.tools.ffmpeg, c)] else "av1")
                self._codec_changed()
            self.acodec.set("opus")
        self._custom()

    def _rate_changed(self):
        r = self.rate.value()
        self.size_row.setVisible(r == "size")
        self.q_row.setVisible(r == "crf")
        self.b_row.setVisible(r == "abr")
        self._custom()

    def _custom(self, *_):
        if self._loading:
            return
        if self.preset.currentText() != "Custom":
            self.preset.blockSignals(True)
            self.preset.setCurrentText("Custom")
            self.preset.blockSignals(False)
        self.preset_note.setText("")

    def _apply_preset(self, name):
        p = PRESETS.get(name)
        if not p:
            return
        self._loading = True
        try:
            self.rate.set(p["rate"])
            self.container.set(p["container"])
            self.codec.set(p["codec"])
            self._codec_changed()
            if p["rate"] == "crf":
                self.q_spin.setValue(p["crf"])
            if p["rate"] == "size":
                self.mb.setValue(p["mb"])
                self.res.setCurrentIndex(max(self.res.findData("auto"), 0))
            else:
                self.res.setCurrentIndex(max(self.res.findData("source"), 0))
            self.speed.setCurrentIndex(max(self.speed.findData(p["speed"]), 0))
            self.audio.set(p["audio"])
            self.acodec.set("aac")
            for cb in (self.fps, self.abr, self.enc):           # a preset means all of it, not "plus what was set before"
                cb.setCurrentIndex(0)
            self._rate_changed()
        finally:
            self._loading = False
        self.preset_note.setText({"Balanced": "Good quality at a sensible size. Plays everywhere.",
                                  "High quality": "Near-lossless looking, bigger files.",
                                  "Small file (HEVC)": "Roughly half the size of typical recordings. Some apps cannot play HEVC."}.get(
            name, "Exact size, H.264 + AAC so it plays in browsers and chat apps." if name.startswith("Share") else ""))

    # ------------------------------------------------------------------ persistence
    def _state(self) -> dict:
        return dict(preset=self.preset.currentText(), rate=self.rate.value(), mb=self.mb.value(), crf=self.q_spin.value(),
                    kbps=self.kbps.value(), codec=self.codec.value(), enc=self.enc.currentData() or "auto",
                    speed=self.speed.currentData(), res=self.res.currentData(), fps=self.fps.currentData(),
                    container=self.container.value(), audio=self.audio.value(), acodec=self.acodec.value(),
                    abr=self.abr.currentData(), out_dir=self.out_dir.text(), name=self.name_t.text(), strip=self.strip.isChecked())

    def _restore(self):
        st = self.ctx.settings.get("compressor") or {}
        self._loading = True
        try:
            if not st:
                self._apply_preset("Balanced")
                self.preset.setCurrentText("Balanced")
                return
            self.rate.set(st.get("rate", "crf"))
            self.mb.setValue(st.get("mb", 10))
            self.codec.set(st.get("codec", "h264"))
            self._codec_changed()
            self.q_spin.setValue(st.get("crf", 23))
            self.kbps.setValue(st.get("kbps", 8000))
            self.speed.setCurrentIndex(max(self.speed.findData(st.get("speed", "medium")), 0))
            self.res.setCurrentIndex(max(self.res.findData(st.get("res", "source")), 0))
            self.fps.setCurrentIndex(max(self.fps.findData(st.get("fps", 0)), 0))
            self.container.set(st.get("container", "mp4"))
            self.audio.set(st.get("audio", "mix"))
            self.acodec.set(st.get("acodec", "aac"))
            self.abr.setCurrentIndex(max(self.abr.findData(st.get("abr", 0)), 0))
            self.out_dir.setText(st.get("out_dir", ""))
            self.name_t.setText(st.get("name", "{name}_compressed"))
            self.strip.setChecked(bool(st.get("strip")))
            self.preset.setCurrentText(st.get("preset", "Custom"))
        finally:
            self._loading = False

    # ------------------------------------------------------------------ go
    def out_path(self, src: str, st: dict) -> Path:
        s = Path(src)
        folder = Path(st["out_dir"]) if st["out_dir"] else s.parent
        name = core.safe_name((st["name"] or "{name}_compressed").replace("{name}", s.stem))
        ext = CONTAINER_EXT[st["container"]]
        out = folder / f"{name}{ext}"
        n = 2
        taken = {Path(j.out) for j in self.ctx.jobs.active() if j.out}      # queued files do not exist yet but own their name
        while out.exists() or out == s or out in taken:
            out = folder / f"{name} ({n}){ext}"
            n += 1
        return out

    def make_job(self, src: str, out: str, st: dict) -> tuple:
        """Returns (fn, title) where fn(emit, cancel) probes the file and runs the export."""
        tools = self.ctx.tools

        def fn(emit, cancel):
            info = core.probe(tools, src)
            if not info["has_video"] or info["duration"] <= 0:
                raise RuntimeError("This file has no readable video.")
            tracks = [Track(a["index"], a["title"], enabled=st["audio"] != "none") for a in info["audio"]]
            job = Job(src, out, [(0.0, info["duration"])], tracks, info, mix=st["audio"] == "mix",
                      mode={"size": "size", "crf": "quality", "abr": "bitrate"}[st["rate"]], crf=st["crf"],
                      preset=st["speed"], target_mb=st["mb"], audio_kbps=st["abr"] or 0, height=st["res"],
                      fps_cap=st["fps"], vcodec=st["codec"], encoder=st["enc"], container=st["container"],
                      acodec=st["acodec"], bitrate_kbps=st["kbps"], strip_metadata=st["strip"])
            res = run_export(job, tools.ffmpeg, emit, cancel)
            same = info["vcodec"] == st["codec"] or (info["vcodec"] == "h264" and st["codec"] != "h264")
            if st["rate"] == "crf" and res["size"] >= info["size"] * 0.97 and same and st["audio"] != "keep":
                # the source was already packed tighter than this quality needs: aim below its own bitrate, so it really gets smaller
                total = info["size"] * 8 / info["duration"] / 1000
                job.mode, job.bitrate_kbps = "bitrate", max(int((total - res["plan"]["audio_kbps"]) * 0.75), 100)
                res = dict(run_export(job, tools.ffmpeg, emit, cancel), squeezed=True)
            res["before"] = info["size"]
            return res
        return fn, f"Compress {Path(src).name}"

    def _finished(self, r: dict, out: Path):
        a, b = r.get("before", 0), r["size"]
        less = f", {100 - b * 100 / a:.0f}% smaller" if a and b < a else ", not smaller than the original: pick a lower quality or a target size" if a else ""
        self.ctx.toast(f"Compressed: {out.name}  ({core.fmt_size(b)}{less})")

    def start(self):
        if not self.ctx.tools:
            self.ctx.toast("ffmpeg is needed first (Settings > ffmpeg).")
            return
        st = self._state()
        if st["container"] == "webm" and st["codec"] not in ("vp9", "av1"):
            self.ctx.toast("WebM needs VP9 or AV1 video.")
            return
        self.ctx.settings["compressor"] = st
        self.ctx.settings.save()
        n = self.files.count()
        for i in range(n):
            src = self.files.item(i).data(Qt.UserRole)
            out = self.out_path(src, st)
            fn, title = self.make_job(src, str(out), st)
            self.ctx.jobs.submit(title, "compress", fn, True, str(out),
                                 on_done=lambda r, o=out: self._finished(r, o))
        self.files.clear()
        self._refresh_btn()
        self.ctx.toast(f"{n} job{'s' if n != 1 else ''} added to the queue.")
        self.ctx.gotoPage.emit("queue")
