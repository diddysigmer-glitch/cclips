"""Errors page: clip health scan, one-click auto-fix, and the event log."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (QHBoxLayout, QHeaderView, QLabel, QTableWidget, QTableWidgetItem,
                               QTabWidget, QVBoxLayout, QWidget)

from . import fixer, theme
from .page_clips import library
from .ui_common import Ctx, button, card, muted, Switch

SEV = {"error": ("Error", theme.BAD), "warn": ("Needs fix", theme.WARN), "info": ("Notice", "#7aa2ff")}


class ErrorsPage(QWidget):
    def __init__(self, ctx: Ctx):
        super().__init__()
        self.ctx, self.busy = ctx, False
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(14)

        c, cl = card("Auto-fix")
        self.summary = QLabel("")
        self.summary.setObjectName("h2")
        cl.addWidget(self.summary)
        cl.addWidget(muted("cclips checks clips for things that break playback or sharing: a missing index, wrong codec or pixel format, audio out of sync, "
                           "decode errors and damaged files. Fixes are applied safely: the repaired file is verified first and your original is kept in a "
                           "hidden .cclips_backup folder."))
        row = QHBoxLayout()
        self.auto = Switch("Check and auto-fix every new clip right after it is saved")
        self.auto.setChecked(ctx.settings.get("autofix_clips", True))
        self.auto.toggled.connect(self._auto)
        row.addWidget(self.auto, 1)
        self.deep = Switch("Deep scan (decodes every frame, slower)")
        self.deep.setChecked(True)
        row.addWidget(self.deep)
        cl.addLayout(row)
        row = QHBoxLayout()
        self.scan_btn = button("Scan all clips", None, self.scan)
        self.fix_all = button("Auto-fix everything", "primary", lambda: self.fix(None))
        self.fix_sel = button("Fix selected", None, self.fix_selected)
        for b in (self.scan_btn, self.fix_all, self.fix_sel):
            row.addWidget(b)
        row.addStretch(1)
        self.status = muted("")
        row.addWidget(self.status)
        cl.addLayout(row)
        lay.addWidget(c)

        tabs = QTabWidget()
        self.issue_table = QTableWidget(0, 4)
        self.issue_table.setHorizontalHeaderLabels(["Clip", "Problem", "Status", "Fix"])
        self.issue_table.verticalHeader().hide()
        self.issue_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.issue_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.issue_table.setWordWrap(True)
        h = self.issue_table.horizontalHeader()
        h.setSectionResizeMode(1, QHeaderView.Stretch)
        h.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        h.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        h.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.event_table = QTableWidget(0, 3)
        self.event_table.setHorizontalHeaderLabels(["Time", "Source", "Message"])
        self.event_table.verticalHeader().hide()
        self.event_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.event_table.setWordWrap(True)
        self.event_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        ev = QWidget()
        el = QVBoxLayout(ev)
        el.setContentsMargins(0, 8, 0, 0)
        el.addWidget(self.event_table)
        el.addWidget(button("Clear log", None, self.clear_log))
        iv = QWidget()
        il = QVBoxLayout(iv)
        il.setContentsMargins(0, 8, 0, 0)
        il.addWidget(self.issue_table)
        tabs.addTab(iv, "Clip issues")
        tabs.addTab(ev, "Event log")
        self.tabs = tabs
        lay.addWidget(tabs, 1)
        ctx.issuesChanged.connect(self.fill)
        ctx.eventsChanged.connect(self.fill_events)
        self.fill()
        self.fill_events()

    def _auto(self, on):
        self.ctx.settings["autofix_clips"] = on
        self.ctx.settings.save()

    # --- tables
    def fill(self):
        iss = sorted(self.ctx.issues, key=lambda i: ("error", "warn", "info").index(i.severity))
        self.issue_table.setRowCount(len(iss))
        self._rows = iss
        for r, i in enumerate(iss):
            name, col = SEV[i.severity]
            it = QTableWidgetItem(name)
            it.setForeground(QBrush(QColor(col)))
            for c, v in enumerate((Path(i.path).name, i.text)):
                self.issue_table.setItem(r, c, QTableWidgetItem(v))
            self.issue_table.setItem(r, 2, it)
            self.issue_table.setItem(r, 3, QTableWidgetItem(i.action if i.fixable else "Cannot be repaired"))
        self.issue_table.resizeRowsToContents()
        n = len([i for i in iss if i.severity != "info"])
        self.summary.setText("No problems found. Your clips look healthy." if not iss else
                             f"{n} clip problem{'s' if n != 1 else ''} found" + (f" and {len(iss) - n} notice{'s' if len(iss) - n != 1 else ''}" if len(iss) > n else ""))
        self.fix_all.setEnabled(any(i.fixable for i in iss) and not self.busy)
        self.fix_sel.setEnabled(bool(iss) and not self.busy)

    def fill_events(self):
        ev = self.ctx.events
        self.event_table.setRowCount(len(ev))
        for r, e in enumerate(ev):
            col = {"error": theme.BAD, "fixed": theme.GOOD, "info": theme.current.get("muted", "#999")}.get(e["level"], "#999")
            for c, v in enumerate((e["time"], e["source"], e["message"])):
                it = QTableWidgetItem(v)
                if c == 1:
                    it.setForeground(QBrush(QColor(col)))
                self.event_table.setItem(r, c, it)
        self.event_table.resizeRowsToContents()

    def clear_log(self):
        self.ctx.events.clear()
        self.ctx.eventsChanged.emit()

    # --- scan / fix
    def _busy(self, on, text=""):
        self.busy = on
        self.scan_btn.setEnabled(not on)
        self.status.setText(text)
        self.fill()

    def scan(self):
        if self.busy or not self.ctx.tools:
            return
        tools, deep = self.ctx.tools, self.deep.isChecked()
        files = [it["path"] for it in library(self.ctx.settings)]
        self._busy(True, f"Scanning {len(files)} clips...")
        found: list = []

        def work(emit, cancel):
            for n, p in enumerate(files):
                emit(("p", n + 1, len(files), fixer.diagnose(tools, p, deep)))
            return None

        def part(m):
            _, n, total, iss = m
            found.extend(iss)
            self.status.setText(f"Scanning {n}/{total}...")

        def done(_):
            self.ctx.issues = found
            self.ctx.issuesChanged.emit()
            self._busy(False, f"Scanned {len(files)} clips.")

        self.ctx.run(work, done, lambda m: (self._busy(False, "Scan failed."), self.ctx.log("Scan", m)), part)

    def fix_selected(self):
        r = self.issue_table.currentRow()
        if 0 <= r < len(self._rows):
            self.fix(self._rows[r].path)

    def fix(self, only_path: str | None):
        if self.busy or not self.ctx.tools:
            return
        todo: dict[str, list] = {}
        for i in self.ctx.issues:
            if i.fixable and (only_path is None or i.path == only_path):
                todo.setdefault(i.path, []).append(i)
        if not todo:
            self.ctx.toast("Nothing here can be fixed automatically.")
            return
        tools, keep = self.ctx.tools, self.ctx.settings.get("keep_backups", True)
        self._busy(True, f"Fixing {len(todo)} clip(s)...")

        def work(emit, cancel):
            res = []
            for p, iss in todo.items():
                ok, msg, newp = fixer.apply_fix(tools, p, iss, keep)
                emit((p, ok, msg))
                res.append((p, ok, msg))
            return res

        def part(m):
            p, ok, msg = m
            self.ctx.log("Auto-fix", f"{Path(p).name}: {msg}", "fixed" if ok else "error", p)

        def done(res):
            fixed = {p for p, ok, _ in res if ok}
            self.ctx.issues = [i for i in self.ctx.issues if i.path not in fixed and
                               not (i.code == "multitrack" and i.path in todo and False)]
            self._busy(False, f"Fixed {len(fixed)} of {len(res)}.")
            self.ctx.issuesChanged.emit()
            self.ctx.clipsChanged.emit()
            self.ctx.toast(f"Auto-fix finished: {len(fixed)} of {len(res)} repaired.")

        self.ctx.run(work, done, lambda m: (self._busy(False, "Fix failed."), self.ctx.log("Auto-fix", m)), part)

    # --- called by the main window after a clip is saved
    def check_new(self, path: str):
        tools = self.ctx.tools
        if not tools:
            return
        auto, keep = self.ctx.settings.get("autofix_clips", True), self.ctx.settings.get("keep_backups", True)

        def work(emit, cancel):
            iss = fixer.diagnose(tools, path, False)      # the recorder already verified it; decoding it all would steal CPU from the game
            fixable = [i for i in iss if i.fixable and i.severity != "info"]
            msg = None
            if auto and fixable:
                ok, msg, _ = fixer.apply_fix(tools, path, fixable, keep)
                if ok:
                    iss = [i for i in iss if i not in fixable]
                emit(("fix", ok, msg))
            return iss

        def part(m):
            _, ok, msg = m
            self.ctx.log("Auto-fix", f"{Path(path).name}: {msg}", "fixed" if ok else "error", path)
            self.ctx.toast(("Clip repaired automatically. " if ok else "Clip has a problem: ") + msg[:90])

        def done(iss):
            self.ctx.issues = [i for i in self.ctx.issues if i.path != path] + iss
            self.ctx.issuesChanged.emit()
            self.ctx.clipsChanged.emit()

        self.ctx.run(work, done, lambda m: self.ctx.log("Clip check", m, path=path), part)
