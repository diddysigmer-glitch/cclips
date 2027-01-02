"""Share: upload a clip to a free host and get a link people can open without any app."""
from __future__ import annotations

import time
import webbrowser
from pathlib import Path

from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (QComboBox, QFileDialog, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
                               QMessageBox, QProgressBar, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from . import core, share
from .page_clips import library
from .ui_common import Ctx, Seg, button, card, muted, Switch


class SharePage(QWidget):
    def __init__(self, ctx: Ctx):
        super().__init__()
        self.ctx, self.task = ctx, None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(14)

        c, cl = card("Get a link for a clip")
        cl.addWidget(muted("Uploads the clip to a free file host and gives you a link. Anyone can open it in a browser and watch it, so it "
                           "works in chats that block big uploads and nobody needs Nitro or an app. Discord usually shows an inline player for these links."))
        row = QHBoxLayout()
        self.clip = QComboBox()
        self.clip.setMinimumWidth(320)
        self.clip.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        row.addWidget(QLabel("Clip"))
        row.addWidget(self.clip, 1)
        row.addWidget(button("Browse...", None, self.browse))
        cl.addLayout(row)
        row = QHBoxLayout()
        self.prov = QComboBox()
        self.prov.addItems(list(share.PROVIDERS))
        self.prov.setCurrentText(ctx.settings.get("share_provider", "Litterbox (temporary)"))
        self.prov.currentTextChanged.connect(self._prov)
        self.exp = QComboBox()
        row.addWidget(QLabel("Host"))
        row.addWidget(self.prov, 1)
        row.addWidget(QLabel("Link lasts"))
        row.addWidget(self.exp)
        cl.addLayout(row)
        self.blurb = muted("")
        cl.addWidget(self.blurb)
        row = QHBoxLayout()
        row.addWidget(QLabel("Link"))
        self.fast = Seg([("Fast", True), ("Full quality", False)], bool(ctx.settings.get("share_fast", True)))
        row.addWidget(self.fast)
        row.addWidget(muted("Fast makes a smaller copy first (up to 1080p, 60 fps) when that gets you the link sooner."), 1)
        cl.addLayout(row)
        self.prep = Switch("Prepare automatically (mix mic + desktop audio, make it web-ready, shrink to fit the host's limit)")
        self.prep.setChecked(True)
        cl.addWidget(self.prep)
        row = QHBoxLayout()
        self.go = button("Upload and get link", "primary", self.upload)
        self.cancel = button("Cancel", "danger", self.cancel_upload)
        self.cancel.hide()
        row.addWidget(self.go)
        row.addWidget(self.cancel)
        row.addStretch(1)
        cl.addLayout(row)
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.hide()
        cl.addWidget(self.bar)
        self.status = muted("")
        cl.addWidget(self.status)
        self.link = QLineEdit()
        self.link.setReadOnly(True)
        self.link.setPlaceholderText("Your link will appear here")
        cl.addWidget(self.link)
        row = QHBoxLayout()
        self.copy = button("Copy link", "primary", self.copy_link)
        self.copy_msg = button("Copy message", None, self.copy_message, "Copies: Watch my clip: <link>")
        self.open = button("Open in browser", None, lambda: self.link.text() and webbrowser.open(self.link.text()))
        for b in (self.copy, self.copy_msg, self.open):
            b.setEnabled(False)
            row.addWidget(b)
        row.addStretch(1)
        cl.addLayout(row)
        lay.addWidget(c)

        hc, hl = card("Shared links")
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Clip", "Host", "Link", "Uploaded"])
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.table.cellDoubleClicked.connect(self._row_copy)
        hl.addWidget(self.table, 1)
        row = QHBoxLayout()
        row.addWidget(muted("Double-click a row to copy its link. Temporary links stop working when they expire."), 1)
        row.addWidget(button("Clear history", None, self.clear_history))
        hl.addLayout(row)
        lay.addWidget(hc, 1)
        self._prov(self.prov.currentText())
        self.refresh_clips()
        self.fill_history()
        ctx.clipsChanged.connect(self.refresh_clips)

    # --- ui helpers
    def _prov(self, name):
        p = share.PROVIDERS[name]
        self.blurb.setText(p["blurb"])
        self.exp.clear()
        self.exp.addItems(p["expiries"] or ["never"])
        self.exp.setEnabled(bool(p["expiries"]))
        if p["expiries"]:
            self.exp.setCurrentText(self.ctx.settings.get("share_expiry", "72h"))

    def refresh_clips(self):
        cur = self.clip.currentData()
        self.clip.clear()
        for it in library(self.ctx.settings):
            self.clip.addItem(Path(it["path"]).name, it["path"])
        if cur:
            self.set_clip(cur)

    def set_clip(self, path: str):
        i = self.clip.findData(path)
        if i < 0:
            self.clip.addItem(Path(path).name, path)
            i = self.clip.count() - 1
        self.clip.setCurrentIndex(i)

    def browse(self):
        f, _ = QFileDialog.getOpenFileName(self, "Choose a video", self.ctx.settings["output_dir"], "Video (*.mp4 *.mkv *.mov *.webm)")
        f and self.set_clip(f)

    # --- upload
    def upload(self):
        path = self.clip.currentData()
        if not path:
            self.ctx.toast("Pick a clip first.")
            return
        prov, exp = self.prov.currentText(), self.exp.currentText()
        s = self.ctx.settings
        if not s.get("share_consent"):
            host = share.PROVIDERS[prov]["url"].split("/")[2]
            box = QMessageBox(self)
            box.setWindowTitle("Upload this clip?")
            box.setIcon(QMessageBox.Warning)
            box.setText(share.CONSENT_TEXT.format(host=host))
            again = Switch("Don't ask me again")
            box.setCheckBox(again)
            box.addButton("Upload", QMessageBox.AcceptRole)
            box.addButton("Cancel", QMessageBox.RejectRole)
            box.exec()
            if box.buttonRole(box.clickedButton()) != QMessageBox.AcceptRole:
                return
            if again.isChecked():
                s["share_consent"] = True
                s.save()
        s["share_provider"], s["share_expiry"] = prov, exp if exp != "never" else s.get("share_expiry", "72h")
        s["share_fast"] = fast = bool(self.fast.value())
        s.save()
        tools, do_prep, speed = self.ctx.tools, self.prep.isChecked(), float(s.get("share_speed") or 0)

        began = time.time()

        def work(emit, cancel):
            send, temp = path, None
            if do_prep:
                emit(("status", "Preparing the clip..."))
                send, is_tmp, note = share.prepare(tools, path, prov, lambda f: emit(("p", f * 0.3)), cancel, fast, speed)
                temp = send if is_tmp else None
                emit(("status", note))
            emit(("status", "Uploading..."))
            base, stats = 0.3 if do_prep else 0.0, {}
            url = share.upload(send, prov, exp, lambda f: emit(("p", base + f * (1 - base))), cancel, stats)
            return dict(speed=stats.get("speed", 0), took=time.time() - began, url=url, prov=prov, exp=exp, path=path, size=core.fmt_size(Path(send).stat().st_size), temp=temp)

        self.go.setEnabled(False)
        self.cancel.show()
        self.bar.setValue(0)
        self.bar.show()
        self.link.clear()
        self.task = self.ctx.run(work, self._done, self._failed, self._partial)

    def _partial(self, m):
        kind, v = m
        if kind == "p":
            self.bar.setValue(int(v * 1000))
        else:
            self.status.setText(v)

    def _reset(self):
        self.task = None
        self.go.setEnabled(True)
        self.cancel.hide()
        self.bar.hide()

    def _done(self, r):
        self._reset()
        if r.get("temp"):
            try:
                import shutil
                shutil.rmtree(Path(r["temp"]).parent, ignore_errors=True)
            except Exception:
                pass
        self.link.setText(r["url"])
        for b in (self.copy, self.copy_msg, self.open):
            b.setEnabled(True)
        if r["speed"]:                               # remember how fast this line is, mostly trusting the newest upload
            old = float(self.ctx.settings.get("share_speed") or 0)
            self.ctx.settings["share_speed"] = r["speed"] if not old else old * 0.3 + r["speed"] * 0.7
        self.status.setText(f"Uploaded {r['size']} in {r['took']:.0f} s. Link copied to your clipboard.")
        QGuiApplication.clipboard().setText(r["url"])
        hist = self.ctx.settings["share_history"]
        hist.insert(0, dict(clip=Path(r["path"]).name, host=r["prov"], url=r["url"], time=time.strftime("%b %d %H:%M"),
                            expires=r["exp"] if share.PROVIDERS[r["prov"]]["temp"] else "never"))
        del hist[100:]
        self.ctx.settings.save()
        self.fill_history()
        self.ctx.log("Share", f"Uploaded {Path(r['path']).name}: {r['url']}", "info", r["path"])
        self.ctx.toast("Link ready and copied.")

    def _failed(self, msg):
        self._reset()
        if msg == "Cancelled" or "cancelled" in msg.lower():
            self.status.setText("Upload cancelled.")
            return
        self.status.setText("Upload failed: " + msg)
        self.ctx.log("Share", msg)

    def cancel_upload(self):
        if self.task:
            self.task.cancel.set()

    def copy_link(self):
        QGuiApplication.clipboard().setText(self.link.text())
        self.ctx.toast("Link copied.")

    def copy_message(self):
        QGuiApplication.clipboard().setText(f"Watch my clip: {self.link.text()}")
        self.ctx.toast("Message copied.")

    def fill_history(self):
        hist = self.ctx.settings["share_history"]
        self.table.setRowCount(len(hist))
        for r, h in enumerate(hist):
            for c, v in enumerate((h["clip"], h["host"].split(" ")[0] + (f" ({h['expires']})" if h["expires"] != "never" else ""), h["url"], h["time"])):
                self.table.setItem(r, c, QTableWidgetItem(v))

    def _row_copy(self, r, _c):
        hist = self.ctx.settings["share_history"]
        if r < len(hist):
            QGuiApplication.clipboard().setText(hist[r]["url"])
            self.ctx.toast("Link copied.")

    def clear_history(self):
        self.ctx.settings["share_history"] = []
        self.ctx.settings.save()
        self.fill_history()
