"""Queue: every export / compression, running or waiting, with progress and cancel."""
from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QProgressBar, QVBoxLayout, QWidget

from . import core, theme
from .jobs import QJob
from .ui_common import Ctx, Empty, button, muted, SmoothScrollArea

STATUS = {"queued": "Waiting", "running": "Working", "done": "Done", "failed": "Failed", "cancelled": "Cancelled"}


class JobRow(QFrame):
    def __init__(self, ctx: Ctx, j: QJob, compact=False):
        super().__init__()
        self.ctx, self.jid, self.compact = ctx, j.id, compact
        self.setObjectName("card")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(5)
        top = QHBoxLayout()
        self.title = QLabel()
        self.title.setStyleSheet("font-weight:600;")
        self.state = QLabel()
        self.state.setProperty("muted", True)
        top.addWidget(self.title, 1)
        top.addWidget(self.state)
        self.b_cancel = button("Cancel", "danger", lambda: ctx.jobs.cancel(self.jid))
        self.b_show = button("Show in folder", None, self._show)
        self.b_edit = button("Edit", None, self._edit)
        for b in (self.b_cancel, self.b_show, self.b_edit):
            top.addWidget(b)
        lay.addLayout(top)
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        lay.addWidget(self.bar)
        self.msg = muted("")
        lay.addWidget(self.msg)
        self.update_from(j)

    def _show(self):
        j = self.ctx.jobs.get(self.jid)
        j and j.out and Path(j.out).exists() and core.reveal_in_folder(j.out)

    def _edit(self):
        j = self.ctx.jobs.get(self.jid)
        j and j.out and Path(j.out).exists() and self.ctx.editClip.emit(j.out)

    def update_from(self, j: QJob):
        self.title.setText(j.title)
        st = STATUS[j.status]
        if j.status == "running":
            st += f"  {int(j.progress * 100)}%"
            el = time.time() - j.started
            if j.progress > 0.03:
                st += f"  \u00b7  about {core.fmt_time(el / j.progress - el)} left"
        elif j.ended:
            st += "  \u00b7  " + time.strftime("%H:%M", time.localtime(j.ended))
        self.state.setText(st)
        self.bar.setVisible(j.status in ("queued", "running"))
        self.bar.setValue(int(j.progress * 1000))
        self.msg.setText(j.message or (j.out if not self.compact else ""))
        self.msg.setVisible(bool(self.msg.text()))
        self.b_cancel.setVisible(j.status in ("queued", "running"))
        ok = j.status == "done" and bool(j.out) and Path(j.out).exists() and not self.compact
        self.b_show.setVisible(ok)
        self.b_edit.setVisible(ok)
        if j.status == "failed":
            self.msg.setStyleSheet(f"color:{theme.BAD};")
        else:
            self.msg.setStyleSheet("")


class JobList(QWidget):
    """Keeps a column of JobRows in sync with ctx.jobs. `filt` picks which jobs to show."""

    def __init__(self, ctx: Ctx, filt=None, compact=False, limit=200, empty="Nothing here yet."):
        super().__init__()
        self.ctx, self.filt, self.compact, self.limit = ctx, filt or (lambda j: True), compact, limit
        self.rows: dict[str, JobRow] = {}
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(0, 0, 0, 0)
        self.lay.setSpacing(8)
        self.empty = muted(empty) if compact else Empty("Nothing in the queue", empty)
        self.lay.addWidget(self.empty)
        self.lay.addStretch(1)
        ctx.jobs.changed.connect(self.sync)
        self.sync()

    def sync(self):
        jobs = [j for j in self.ctx.jobs.jobs if self.filt(j)][:self.limit]
        ids = {j.id for j in jobs}
        for jid in list(self.rows):
            if jid not in ids:
                self.rows.pop(jid).deleteLater()
        for n, j in enumerate(jobs):
            row = self.rows.get(j.id)
            if not row:
                row = self.rows[j.id] = JobRow(self.ctx, j, self.compact)
            else:
                row.update_from(j)
            if self.lay.indexOf(row) != n:
                self.lay.insertWidget(n, row)
        self.empty.setVisible(not jobs)


class QueuePage(QWidget):
    def __init__(self, ctx: Ctx):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        top = QHBoxLayout()
        top.addWidget(muted("Exports and compressions run here a few at a time. Change how many in Settings > Performance."), 1)
        top.addWidget(button("Clear finished", None, ctx.jobs.clear_finished))
        lay.addLayout(top)
        sc = SmoothScrollArea()
        sc.setWidgetResizable(True)
        sc.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        sc.setWidget(JobList(ctx, empty="Exports and compressions will show up here."))
        lay.addWidget(sc, 1)
