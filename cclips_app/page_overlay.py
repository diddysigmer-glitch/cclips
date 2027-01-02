"""Overlay settings: keyboard / mouse / controller overlays and combo definitions."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QGuiApplication
from PySide6.QtWidgets import (QColorDialog, QComboBox, QGridLayout, QHBoxLayout, QHeaderView, QLabel,
                               QLineEdit, QTableWidget, QTableWidgetItem,
                               QVBoxLayout, QWidget)

from . import theme
from .overlay import ANCHORS
from .ui_common import Ctx, button, card, muted, Slider, SliderField, SmoothScrollArea, Switch


class OverlayPage(QWidget):
    def __init__(self, ctx: Ctx):
        super().__init__()
        self.ctx = ctx
        o = ctx.settings["overlay"]
        self._loading = True
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = SmoothScrollArea()
        scroll.setWidgetResizable(True)
        holder = QWidget()
        col = QVBoxLayout(holder)
        col.setContentsMargins(0, 0, 10, 0)
        col.setSpacing(14)
        scroll.setWidget(holder)
        outer.addWidget(scroll)

        c, l = card("Input overlays")
        l.addWidget(muted("Shows your keys, mouse and controller on screen, plus combo callouts, so viewers can see what you are pressing. "
                          "The overlay is click-through and sits on top of your games. It is recorded with your clips when you capture a whole display "
                          "(not when you capture a single window, and not in exclusive-fullscreen games that block overlays; use borderless fullscreen)."))
        row = QHBoxLayout()
        self.enabled = Switch("Show overlay")
        self.enabled.setChecked(o["enabled"])
        self.preview = button("Preview with sample input", None, self.toggle_preview)
        row.addWidget(self.enabled)
        row.addStretch(1)
        row.addWidget(self.preview)
        l.addLayout(row)
        row = QHBoxLayout()
        self.kb = Switch("Keyboard")
        self.ms = Switch("Mouse")
        self.pad = Switch("Controller")
        self.hist = Switch("Input history")
        self.cmb = Switch("Combo callouts")
        for cb, v in ((self.kb, o["keyboard"]), (self.ms, o["mouse"]), (self.pad, o["controller"]), (self.hist, o["show_history"]), (self.cmb, o["show_combos"])):
            cb.setChecked(v)
            row.addWidget(cb)
        row.addStretch(1)
        l.addLayout(row)
        l.addWidget(muted("Controller: Xbox-compatible pads (XInput) on Windows. PlayStation and Switch pads work through Steam Input or DS4Windows."))
        col.addWidget(c)

        c, l = card("Keyboard keys to show")
        self.keys = QLineEdit(o["keys"])
        self.keys.setPlaceholderText("W,A,S,D,SHIFT,CTRL,SPACE,E,Q")
        l.addWidget(self.keys)
        l.addWidget(muted("Comma-separated. Use letters, digits, F1 to F12, SHIFT, CTRL, ALT, SPACE, TAB, ENTER, ESC, UP, DOWN, LEFT, RIGHT. "
                          "You can add LMB and RMB here too to show mouse clicks as keys."))
        col.addWidget(c)

        c, l = card("Layout")
        g = QGridLayout()
        g.setColumnStretch(1, 1)
        g.setVerticalSpacing(9)
        self.pos = QComboBox()
        self.pos.addItems(ANCHORS)
        self.pos.setCurrentText(o["position"])
        self.margin = SliderField(width=0)
        self.margin.setRange(0, 400)
        self.margin.setSuffix(" px")
        self.margin.setValue(int(o["margin"]))
        self.screen = QComboBox()
        for i, sc in enumerate(QGuiApplication.screens()):
            self.screen.addItem(f"Display {i + 1}", i)
        self.screen.setCurrentIndex(min(int(o["screen"]), max(self.screen.count() - 1, 0)))
        self.scale = Slider(Qt.Horizontal)
        self.scale.setRange(50, 250)
        self.scale.setValue(int(o["scale"]))
        self.scale_lbl = QLabel(f"{o['scale']}%")
        self.opacity = Slider(Qt.Horizontal)
        self.opacity.setRange(30, 100)
        self.opacity.setValue(int(o["opacity"]))
        self.opacity_lbl = QLabel(f"{o['opacity']}%")
        self.accent = button("Overlay color...", None, self.pick_color)
        self.accent_reset = button("Use theme color", None, self.reset_color)
        rows = [("Position", self.pos), ("Margin", self.margin), ("Display", self.screen),
                ("Size", self._pair(self.scale, self.scale_lbl)), ("Opacity", self._pair(self.opacity, self.opacity_lbl)),
                ("Highlight", self._pair(self.accent, self.accent_reset))]
        for r, (t, w) in enumerate(rows):
            g.addWidget(QLabel(t), r, 0)
            g.addWidget(w, r, 1)
        l.addLayout(g)
        col.addWidget(c)

        c, l = card("Combos")
        l.addWidget(muted("When you press a sequence within the time window, the overlay flashes its name and counts repeats (Hadouken x3). "
                          "Sequence = comma-separated presses. Tokens: keys (W, SPACE, CTRL), mouse (LMB, RMB, MMB, WHEELUP, WHEELDOWN), "
                          "controller (A B X Y LB RB LT RT UP DOWN LEFT RIGHT START BACK). Use + for a chord like CTRL+C. "
                          "Arrow keys and the D-pad share the same tokens, so one combo works for both."))
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Name", "Sequence", "Window (ms)"])
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.setMinimumHeight(180)
        for cdef in o["combos"]:
            self._add_row(cdef["name"], cdef["seq"], cdef["window"])
        l.addWidget(self.table)
        row = QHBoxLayout()
        row.addWidget(button("Add combo", None, lambda: (self._add_row("New combo", "A,B", 700), self.changed())))
        row.addWidget(button("Remove selected", "danger", self.remove_row))
        row.addStretch(1)
        l.addLayout(row)
        col.addWidget(c)
        col.addStretch(1)

        self._loading = False
        for w in (self.enabled, self.kb, self.ms, self.pad, self.hist, self.cmb):
            w.toggled.connect(self.changed)
        self.keys.editingFinished.connect(self.changed)
        self.pos.currentIndexChanged.connect(self.changed)
        self.screen.currentIndexChanged.connect(self.changed)
        self.margin.valueChanged.connect(self.changed)
        self.scale.valueChanged.connect(lambda v: (self.scale_lbl.setText(f"{v}%"), self.changed()))
        self.opacity.valueChanged.connect(lambda v: (self.opacity_lbl.setText(f"{v}%"), self.changed()))
        self.table.itemChanged.connect(self.changed)
        self._preview = False

    def _pair(self, a, b):
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(a, 1)
        h.addWidget(b)
        return w

    def _add_row(self, name, seq, window):
        self._loading = True
        r = self.table.rowCount()
        self.table.insertRow(r)
        for c, v in enumerate((name, seq, str(window))):
            self.table.setItem(r, c, QTableWidgetItem(v))
        self._loading = False

    def remove_row(self):
        r = self.table.currentRow()
        if r >= 0:
            self.table.removeRow(r)
            self.changed()

    def pick_color(self):
        cur = self.ctx.settings["overlay"].get("accent") or theme.current["accent"]
        c = QColorDialog.getColor(QColor(cur), self, "Overlay highlight color")
        if c.isValid():
            self.ctx.settings["overlay"]["accent"] = c.name()
            self.changed()

    def reset_color(self):
        self.ctx.settings["overlay"]["accent"] = ""
        self.changed()

    def toggle_preview(self):
        self._preview = not self._preview
        self.preview.setText("Stop preview" if self._preview else "Preview with sample input")
        self.changed()

    def changed(self, *_):
        if self._loading:
            return
        o = self.ctx.settings["overlay"]
        o.update(enabled=self.enabled.isChecked(), keyboard=self.kb.isChecked(), mouse=self.ms.isChecked(),
                 controller=self.pad.isChecked(), show_history=self.hist.isChecked(), show_combos=self.cmb.isChecked(),
                 keys=self.keys.text(), position=self.pos.currentText(), margin=self.margin.value(),
                 screen=int(self.screen.currentData() or 0), scale=self.scale.value(), opacity=self.opacity.value())
        combos = []
        for r in range(self.table.rowCount()):
            name = (self.table.item(r, 0).text() if self.table.item(r, 0) else "").strip()
            seq = (self.table.item(r, 1).text() if self.table.item(r, 1) else "").strip()
            try:
                win = int((self.table.item(r, 2).text() if self.table.item(r, 2) else "700").strip())
            except ValueError:
                win = 700
            if name and seq:
                combos.append(dict(name=name, seq=seq, window=win))
        o["combos"] = combos
        self.ctx.settings.save()
        self.ctx.overlayChanged.emit(self._preview)
