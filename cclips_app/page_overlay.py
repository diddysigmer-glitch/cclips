"""Overlays page: a live preview of what clips will look like, and every option for keyboard, mouse and controller."""
from __future__ import annotations

import time

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QGuiApplication, QLinearGradient, QPainter, QPainterPath, QPixmap, QPolygonF
from PySide6.QtWidgets import (QColorDialog, QComboBox, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QSizePolicy,
                               QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from . import theme
from .inputs import VK
from .overlay import ANCHORS, LAYOUTS, PADS, PRESET, OverlayRenderer, demo_state, split_keys, wanted_keys
from .ui_common import Ctx, Seg, SliderField, SmoothScrollArea, Switch, button, card, muted


class Preview(QWidget):
    """A 16:9 stand-in for a clip with the overlay on top, drawn by the same code that draws it into clips."""

    def __init__(self, ctx: Ctx):
        super().__init__()
        self.ctx, self.live, self.rd = ctx, False, None
        p = QSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        p.setHeightForWidth(True)
        self.setSizePolicy(p)
        self.setMinimumWidth(480)
        self.timer = QTimer(self)
        self.timer.setInterval(33)            # 30 pictures a second is plenty for a preview
        self.timer.timeout.connect(self._tick)
        self.scene = QPixmap()
        self.reload()

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, w):
        return min(int(w * 9 / 16), 440)

    def sizeHint(self):
        from PySide6.QtCore import QSize
        return QSize(900, 506)

    def reload(self):
        self.rd = OverlayRenderer(self.ctx.settings["overlay"])
        self.update()

    def showEvent(self, e):
        super().showEvent(e)
        self.timer.start()

    def hideEvent(self, e):
        self.timer.stop()
        super().hideEvent(e)

    def _tick(self):
        if not self.window().isActiveWindow() and not self.live and QGuiApplication.platformName() != "offscreen":
            return                            # nobody is looking: a game is in front
        now = time.time()
        self.rd.step(now, self.ctx.hub.state if self.live else demo_state(now % 1000))
        self.update()

    def _backdrop(self, w: int, h: int) -> QPixmap:
        """A quiet made-up game scene, so you can judge contrast and size."""
        pm = QPixmap(w, h)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        g = QLinearGradient(0, 0, 0, h)
        for at, c in ((0, "#22375c"), (.45, "#8a6f86"), (.58, "#e0a079"), (.6, "#3d4a3f"), (1, "#1b241e")):
            g.setColorAt(at, QColor(c))
        p.fillRect(0, 0, w, h, g)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#ffe2b8"))
        p.drawEllipse(QPointF(w * .66, h * .5), h * .07, h * .07)
        for col, base, peaks in (("#4c4a63", .6, (.0, .46, .12, .36, .25, .5, .4, .3, .55, .48, .7, .38, .85, .5, 1, .4)),
                                 ("#2c3538", .66, (.0, .56, .1, .5, .22, .6, .36, .47, .5, .6, .62, .52, .8, .6, .92, .49, 1, .57))):
            pts = [QPointF(0, h * base)] + [QPointF(w * peaks[i], h * peaks[i + 1]) for i in range(0, len(peaks), 2)] + [QPointF(w, h * base)]
            p.setBrush(QColor(col))
            p.drawPolygon(QPolygonF(pts))
            p.drawRect(QRectF(0, h * base - 1, w, h * .06))
        p.setPen(QColor(255, 255, 255, 190))
        c = QPointF(w / 2, h / 2)
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            p.drawLine(c + QPointF(dx * h * .008, dy * h * .008), c + QPointF(dx * h * .022, dy * h * .022))
        p.end()
        return pm

    def paintEvent(self, _):
        r = QRectF(self.rect())
        w = min(r.width(), r.height() * 16 / 9)
        h = w * 9 / 16
        box = QRectF((r.width() - w) / 2, 0, w, h)
        dpr = self.devicePixelRatioF()
        want = (max(int(w * dpr), 2), max(int(h * dpr), 2))
        if (self.scene.width(), self.scene.height()) != want:
            self.scene = self._backdrop(*want)
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        path = QPainterPath()
        path.addRoundedRect(box, 16, 16)
        p.setClipPath(path)
        p.drawPixmap(box, self.scene, QRectF(self.scene.rect()))
        k = w / 1920
        op = self.ctx.settings["overlay"].get("opacity", 92) / 100
        for g, x, y in self.rd.place(1920, 1080):
            pm = QPixmap(max(int(g["w"] * k * dpr), 1), max(int(g["h"] * k * dpr), 1))
            pm.fill(Qt.transparent)
            q = QPainter(pm)
            q.scale(k * dpr, k * dpr)
            self.rd.paint(q, g)
            q.end()
            p.setOpacity(op)
            p.drawPixmap(QRectF(box.x() + x * k, box.y() + y * k, g["w"] * k, g["h"] * k), pm, QRectF(pm.rect()))
        p.setOpacity(1)
        if not self.ctx.settings["overlay"]["enabled"]:
            t = "PREVIEW  \u00b7  overlay is off"
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(0, 0, 0, 150))
            fw = p.fontMetrics().horizontalAdvance(t) + 24
            tag = QRectF(box.center().x() - fw / 2, box.y() + 12, fw, 26)
            p.drawRoundedRect(tag, 13, 13)
            p.setPen(QColor("#ffffff"))
            p.drawText(tag, Qt.AlignCenter, t)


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
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        holder = QWidget()
        col = QVBoxLayout(holder)
        col.setContentsMargins(0, 0, 10, 0)
        col.setSpacing(14)
        scroll.setWidget(holder)
        outer.addWidget(scroll)

        c, l = card()
        row = QHBoxLayout()
        self.enabled = Switch("Add the overlay to my clips")
        self.enabled.setChecked(bool(o["enabled"]))
        row.addWidget(self.enabled, 1)
        row.addWidget(QLabel("Preview"))
        self.source = Seg([("Demo", False), ("My inputs", True)], False)
        self.source.changed.connect(self._source)
        row.addWidget(self.source)
        l.addLayout(row)
        l.addWidget(muted("You never see the overlay while you play. cclips notes your inputs and draws them into the finished clip, in any capture mode, "
                          "even in exclusive fullscreen. The clip appears in your folder as soon as the overlay is in it, usually within seconds."))
        self.preview = Preview(ctx)
        l.addWidget(self.preview)
        self.note = muted("")
        self.note.hide()
        l.addWidget(self.note)
        col.addWidget(c)

        two = QHBoxLayout()
        two.setSpacing(14)
        col.addLayout(two)

        # ---- keyboard and mouse
        c, l = card("Keyboard and mouse")
        row = QHBoxLayout()
        self.kb, self.ms = Switch("Keyboard"), Switch("Mouse")
        row.addWidget(self.kb)
        row.addWidget(self.ms)
        row.addStretch(1)
        l.addLayout(row)
        g = self._grid(l)
        self.layout_cb = self._combo(self._layouts(), o["key_layout"])
        self.keys = QLineEdit(o["keys"])
        self.keys.setPlaceholderText("Q W E | A S D | SHIFT SPACE")
        self.keys.setToolTip("Put a space between keys. | starts a new row.")
        self.preset_box = QWidget()
        pb = QHBoxLayout(self.preset_box)
        pb.setContentsMargins(0, 0, 0, 0)
        self.preset_name = QLineEdit()
        self.preset_name.setPlaceholderText("Name, for example Valorant")
        self.preset_name.setMaxLength(30)
        self.preset_name.returnPressed.connect(self.save_preset)
        self.preset_del = button("Delete", "danger", self.delete_preset)
        pb.addWidget(self.preset_name, 1)
        pb.addWidget(button("Save preset", "primary", self.save_preset))
        pb.addWidget(self.preset_del)
        self.preset_lbl = QLabel("Preset")
        self.pos = self._combo([(a, a) for a in ANCHORS], o["position"])
        self.scale = SliderField(50, 250, int(o["scale"]), 5, suffix="%", width=0)
        self.keys_lbl = QLabel("Keys")
        for r, (t, w) in enumerate((("Layout", self.layout_cb), (self.keys_lbl, self.keys), (self.preset_lbl, self.preset_box), ("Position", self.pos), ("Size", self.scale))):
            g.addWidget(t if isinstance(t, QLabel) else QLabel(t), r, 0)
            g.addWidget(w, r, 1)
        self.keys_note = muted("")
        l.addWidget(self.keys_note)
        self.move, self.cps = Switch("Mouse movement"), Switch("Clicks per second")
        row = QHBoxLayout()
        row.addWidget(self.move)
        row.addWidget(self.cps)
        row.addStretch(1)
        l.addLayout(row)
        l.addStretch(1)
        two.addWidget(c, 1)

        # ---- controller
        c, l = card("Controller")
        row = QHBoxLayout()
        self.pad, self.pct = Switch("Controller"), Switch("Trigger percentage")
        row.addWidget(self.pad)
        row.addWidget(self.pct)
        row.addStretch(1)
        l.addLayout(row)
        g = self._grid(l)
        self.skin = self._combo(PADS, o["pad_skin"])
        self.pad_pos = self._combo([(a, a) for a in ANCHORS], o["pad_position"])
        self.pad_scale = SliderField(50, 250, int(o["pad_scale"]), 5, suffix="%", width=0)
        for r, (t, w) in enumerate((("Design", self.skin), ("Position", self.pad_pos), ("Size", self.pad_scale))):
            g.addWidget(QLabel(t), r, 0)
            g.addWidget(w, r, 1)
        l.addWidget(muted("The design only changes the look, so you can show any controller with any of them. Xbox pads and anything that acts like one work "
                          "as is. PS4 and PS5 pads are read directly, by cable or Bluetooth. A PS3 pad needs a driver that makes it act like an Xbox pad."))
        l.addStretch(1)
        two.addWidget(c, 1)

        # ---- look
        c, l = card("Look")
        g = self._grid(l)
        self.opacity = SliderField(30, 100, int(o["opacity"]), 1, suffix="%", width=0)
        self.margin = SliderField(0, 300, int(o["margin"]), 2, suffix=" px", width=0)
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(button("Choose colour...", None, self.pick_color))
        h.addWidget(button("Use theme colour", None, self.reset_color))
        h.addStretch(1)
        for r, (t, x) in enumerate((("Opacity", self.opacity), ("Distance from edge", self.margin), ("Highlight", w))):
            g.addWidget(QLabel(t), r, 0)
            g.addWidget(x, r, 1)
        row = QHBoxLayout()
        self.hist, self.cmb = Switch("Input history"), Switch("Combo callouts")
        self.recs, self.clean = Switch("Also in full recordings"), Switch("Keep a copy without the overlay")
        for x in (self.hist, self.cmb, self.recs, self.clean):
            row.addWidget(x)
        row.addStretch(1)
        l.addLayout(row)
        col.addWidget(c)
        for sw, key in ((self.kb, "keyboard"), (self.ms, "mouse"), (self.pad, "controller"), (self.move, "mouse_move"), (self.cps, "show_cps"), (self.pct, "trigger_pct"),
                        (self.hist, "show_history"), (self.cmb, "show_combos"), (self.recs, "recordings"), (self.clean, "keep_clean")):
            sw.setChecked(bool(o[key]))

        # ---- combos
        c, l = card("Combos")
        l.addWidget(muted("Press a sequence within the time window and its name pops up, with a counter when you repeat it. Put a space between steps. Use keys "
                          "(W, SPACE, CTRL), mouse (LMB, RMB, MMB, WHEELUP, WHEELDOWN) or controller (A B X Y LB RB LT RT UP DOWN LEFT RIGHT START BACK). "
                          "CTRL+C means both at once."))
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Name", "Sequence", "Window (ms)"])
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.setMinimumHeight(170)
        for cdef in o["combos"]:
            self._add_row(cdef["name"], cdef["seq"].replace(",", " "), cdef["window"])
        l.addWidget(self.table)
        row = QHBoxLayout()
        row.addWidget(button("Add combo", None, lambda: (self._add_row("New combo", "A B", 700), self.changed())))
        row.addWidget(button("Remove selected", "danger", self.remove_row))
        row.addStretch(1)
        l.addLayout(row)
        col.addWidget(c)
        col.addStretch(1)

        self._loading = False
        for w in (self.enabled, self.kb, self.ms, self.pad, self.move, self.cps, self.pct, self.hist, self.cmb, self.recs, self.clean):
            w.toggled.connect(self.changed)
        for w in (self.pos, self.skin, self.pad_pos):
            w.currentIndexChanged.connect(self.changed)
        self.layout_cb.currentIndexChanged.connect(self._picked)
        for w in (self.scale, self.pad_scale, self.opacity, self.margin):
            w.valueChanged.connect(self.changed)
        self.keys.textEdited.connect(self.changed)
        self.table.itemChanged.connect(self.changed)
        ctx.themeChanged.connect(self.preview.reload)
        self._picked()

    # ------------------------------------------------------------------ small helpers
    @staticmethod
    def _grid(l):
        g = QGridLayout()
        g.setColumnStretch(1, 1)
        g.setVerticalSpacing(9)
        g.setHorizontalSpacing(14)
        l.addLayout(g)
        return g

    @staticmethod
    def _combo(items, cur):
        cb = QComboBox()
        for t, v in items:
            cb.addItem(t, v)
        cb.setCurrentIndex(max(cb.findData(cur), 0))
        return cb

    def _layouts(self) -> list:
        mine = [(n, PRESET + n) for n in sorted(self.ctx.settings["overlay"].get("key_presets", {}), key=str.lower)]
        return [(n, n) for n in LAYOUTS if n != "Custom"] + mine + [("Custom" if not mine else "New custom", "Custom")]

    def _fill_layouts(self, pick: str):
        self._loading = True
        self.layout_cb.clear()
        for t, v in self._layouts():
            self.layout_cb.addItem(t, v)
        self.layout_cb.setCurrentIndex(max(self.layout_cb.findData(pick), 0))
        self._loading = False
        self._picked()

    def _picked(self, *_):
        """Another layout was chosen: show its keys and name."""
        if self._loading:
            return
        name, o = self.layout_cb.currentData() or "", self.ctx.settings["overlay"]
        self._loading = True
        if name.startswith(PRESET):
            self.preset_name.setText(name[len(PRESET):])
            self.keys.setText(o["key_presets"].get(name[len(PRESET):], ""))
        elif name == "Custom":
            self.preset_name.clear()
            self.keys.setText(" ".join(split_keys(o["keys"])))
        self._loading = False
        self.changed()

    def save_preset(self):
        name, keys = self.preset_name.text().strip(), split_keys(self.keys.text())
        if not name or not [k for k in keys if k != "|"]:
            self.ctx.toast("Type some keys and give the preset a name first.")
            return
        o, old = self.ctx.settings["overlay"], self.layout_cb.currentData() or ""
        new = name not in o["key_presets"]
        o["key_presets"][name] = " ".join(keys)
        if old.startswith(PRESET) and old != PRESET + name:       # the name was changed: rename instead of leaving a double
            o["key_presets"].pop(old[len(PRESET):], None)
            new = False
        self._fill_layouts(PRESET + name)
        self.ctx.toast(f"Preset {name} {'saved' if new else 'updated'}.")

    def delete_preset(self):
        name = self.layout_cb.currentData() or ""
        if name.startswith(PRESET):
            self.ctx.settings["overlay"]["key_presets"].pop(name[len(PRESET):], None)
            self._fill_layouts("WASD")
            self.ctx.toast(f"Preset {name[len(PRESET):]} deleted.")

    def _keys_row(self):
        name = self.layout_cb.currentData() or ""
        custom = name == "Custom" or name.startswith(PRESET)
        for w in (self.keys, self.keys_lbl, self.preset_box, self.preset_lbl):
            w.setVisible(custom)
        self.preset_del.setVisible(name.startswith(PRESET))
        bad = [k for k in wanted_keys(self.ctx.settings["overlay"]) if k not in VK] if custom else []
        self.keys_note.setText(("cclips does not know these keys: " + ", ".join(bad)) if bad else
                               ("Put a space between keys, and | where a new row should start. " if custom else "") + "Only the keys shown here are ever read. Anything else you type is ignored, and inputs are never written to disk.")

    def _source(self, live):
        self.preview.live = bool(live)
        self.ctx.overlayChanged.emit(self.preview.live and self.isVisible())
        self.note.setVisible(bool(live))
        self.note.setText("Press keys, move the mouse or use your controller." + (f" Mouse movement and PlayStation pads are not available: {self.ctx.hub.error()}" if self.ctx.hub.error() else ""))

    def showEvent(self, e):
        super().showEvent(e)
        self.ctx.overlayChanged.emit(self.preview.live)

    def hideEvent(self, e):
        super().hideEvent(e)
        self.ctx.overlayChanged.emit(False)

    def _add_row(self, name, seq, window):
        was, self._loading = self._loading, True
        r = self.table.rowCount()
        self.table.insertRow(r)
        for c, v in enumerate((name, seq, str(window))):
            self.table.setItem(r, c, QTableWidgetItem(v))
        self._loading = was

    def remove_row(self):
        r = self.table.currentRow()
        if r >= 0:
            self.table.removeRow(r)
            self.changed()

    def pick_color(self):
        c = QColorDialog.getColor(QColor(self.ctx.settings["overlay"].get("accent") or theme.current["accent"]), self, "Overlay highlight colour")
        if c.isValid():
            self.ctx.settings["overlay"]["accent"] = c.name()
            self.changed()

    def reset_color(self):
        self.ctx.settings["overlay"]["accent"] = ""
        self.changed()

    def changed(self, *_):
        if self._loading:
            return
        o, name = self.ctx.settings["overlay"], self.layout_cb.currentData() or "WASD"
        if name.startswith(PRESET):                               # edits to a saved preset are kept as you type
            o["key_presets"][name[len(PRESET):]] = " ".join(split_keys(self.keys.text()))
        o.update(enabled=self.enabled.isChecked(), keyboard=self.kb.isChecked(), mouse=self.ms.isChecked(), controller=self.pad.isChecked(),
                 show_history=self.hist.isChecked(), show_combos=self.cmb.isChecked(), key_layout=name, keys=self.keys.text() if name == "Custom" else o["keys"],
                 position=self.pos.currentData(), pad_position=self.pad_pos.currentData(), margin=self.margin.value(), scale=self.scale.value(),
                 pad_scale=self.pad_scale.value(), pad_skin=self.skin.currentData(), opacity=self.opacity.value(), trigger_pct=self.pct.isChecked(),
                 mouse_move=self.move.isChecked(), show_cps=self.cps.isChecked(), recordings=self.recs.isChecked(), keep_clean=self.clean.isChecked())
        combos = []
        for r in range(self.table.rowCount()):
            name, seq, win = ((self.table.item(r, c).text() if self.table.item(r, c) else "").strip() for c in range(3))
            if name and seq:
                combos.append(dict(name=name, seq=seq, window=int(win) if win.isdigit() else 700))
        o["combos"] = combos
        self.ctx.settings.save()
        self._keys_row()
        self.preview.reload()
        self.ctx.overlayChanged.emit(self.preview.live and self.isVisible())
