"""Main window: sidebar navigation, recorder controls, tray, hotkeys, updates."""
from __future__ import annotations

import sys
import time
import os
import webbrowser
from pathlib import Path

from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtCore import QLockFile, QObject, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QGuiApplication, QIcon, QKeySequence, QPainter, QPixmap, QShortcut
from PySide6.QtWidgets import (QApplication, QButtonGroup, QFrame, QHBoxLayout, QLabel,
                               QMainWindow, QMenu, QMessageBox, QProgressDialog, QPushButton, QStackedWidget,
                               QSystemTrayIcon, QVBoxLayout, QWidget)

from . import core, icons, theme, updater
from . import export as export_mod
from .hotkeys import HotkeyManager
from .popup import ClipPopup, RecBadge, Ticker
from .core import Settings
from . import discord, overlay_burn
from .overlay import wanted_keys
from .recorder import PENDING
from .page_clips import ClipsPage
from .page_compress import CompressPage
from .page_convert import ConvertPage
from .page_editor import EditorPage
from .page_viewer import ViewerPage
from .page_errors import ErrorsPage
from .page_home import HomePage
from .page_overlay import OverlayPage
from .page_queue import QueuePage
from .page_settings import SettingsPage
from .page_share import SharePage
from .recorder import SESSION_ONLY, RecorderError, ReplayBuffer, recover_sessions
from . import screenshot
from .ui_common import Ctx, IconButton, RefreshButton, Toast, button, fade_in, rounded


def make_icon(accent: str) -> QIcon:
    art = core.asset("cclips.png")
    if art.exists():
        return QIcon(str(art))
    pm = QPixmap(128, 128)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setBrush(QColor(accent))
    p.setPen(Qt.NoPen)
    p.drawRoundedRect(8, 8, 112, 112, 28, 28)
    f = QFont("Segoe UI")
    f.setPixelSize(78)
    f.setBold(True)
    p.setFont(f)
    p.setPen(QColor(theme.current.get("on_accent", "#ffffff")))
    p.drawText(pm.rect(), Qt.AlignCenter, "C")
    p.end()
    return QIcon(pm)


def s_len(sec: int) -> str:
    return f"{sec // 60} min {sec % 60} s" if sec >= 60 and sec % 60 else f"{sec // 60} min" if sec >= 60 else f"{sec} s"


class Bridge(QObject):
    clip = Signal()
    record = Signal()
    shot = Signal()
    down = Signal()        # the one-key hotkey went down: tap or hold is not known yet


# settings a running recorder can take over without restarting (a restart would empty the buffer)
LIVE = ("output_dir", "recordings_dir", "name_template", "clip_format", "strip_metadata", "fresh_clips", "min_free_gb", "buffer_seconds")
RESTART = ("capture_source", "display_index", "window_title", "fps", "capture", "encoder", "quality", "codec", "rate_control", "video_kbps",
           "segment_len", "buffer_dir", "desktop_vol", "mic_vol", "max_height", "draw_mouse", "desktop_audio", "mic_audio", "audio_kbps",
           "mix_track", "prefer_gpu", "recorder_prio")

NAV = [("home", "Home"), ("clips", "Clips"), ("editor", "Editor"), ("compress", "Compressor"), ("convert", "Convert"), ("queue", "Queue"),
       ("share", "Share"), ("overlay", "Overlays"), ("errors", "Errors"), ("settings", "Settings")]


class MainWindow(QMainWindow):
    def __init__(self, settings: Settings, tools):
        super().__init__()
        self.ctx = Ctx(settings, tools)
        ctx = self.ctx
        self.setWindowTitle("cclips")
        self.resize(1320, 820)
        self.setMinimumSize(1100, 740)
        self.update_info = None
        self.really_quit = False
        self.last_died_fix = 0.0
        self.bridge = Bridge()
        self.hotkeys = HotkeyManager(self.bridge)
        self.popup = ClipPopup()
        self.badge = RecBadge()
        self.ticker, self._starting_rb = Ticker(), None
        self._still = QTimer(self)
        self._still.timeout.connect(self._keep_time)
        self._still.start(50)
        self._saves: list = []             # clips and recordings being written; quitting waits for them
        self._starting = self._recovered = False
        self._applied = {k: settings[k] for k in RESTART}
        self._restart = QTimer(self)        # several quick changes cause one restart
        self._restart.setSingleShot(True)
        self._restart.setInterval(900)
        self._restart.timeout.connect(self._restart_buffer)
        self.hub = ctx.hub
        self.hub.keep_from = self._inputs_needed
        self._over = {}
        self._preview_inputs = False
        self.presence, self._born, self._clips_made = discord.Presence(), time.time(), 0
        theme.set_current(theme.resolve(settings["theme"], settings["accent"]))

        root = QWidget()
        root.setObjectName("root")
        self.setCentralWidget(root)
        h = QHBoxLayout(root)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)

        # ---------------- nav rail
        nav = QWidget()
        nav.setObjectName("nav")
        nav.setFixedWidth(236)
        self.navw = nav
        nl = QVBoxLayout(nav)
        nl.setContentsMargins(16, 18, 16, 16)
        nl.setSpacing(3)
        brand_row = QHBoxLayout()
        logo = QLabel()
        art = core.asset("cclips.png")
        if art.exists():
            logo.setPixmap(rounded(QPixmap(str(art)), 38, 38, 11))
            brand_row.setSpacing(11)
            brand_row.addWidget(logo)
        brand = QLabel("cclips")
        brand.setObjectName("brand")
        brand_row.addWidget(brand)
        brand_row.addStretch(1)
        nl.addLayout(brand_row)
        nl.addSpacing(18)
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.nav_btns: dict[str, QPushButton] = {}
        for key, label in NAV:
            b = QPushButton(label)
            b.setProperty("kind", "nav")
            b.setCheckable(True)
            b.setIconSize(QSize(20, 20))
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, k=key: self.goto(k))
            self.group.addButton(b)
            self.nav_btns[key] = b
            nl.addWidget(b)
        nl.addStretch(1)

        st = QFrame()
        st.setObjectName("status")
        sl = QVBoxLayout(st)
        sl.setContentsMargins(14, 12, 14, 14)
        sl.setSpacing(8)
        self.status = QLabel("Replay is off")
        self.status.setObjectName("h2")
        self.status_sub = QLabel("")
        self.status_sub.setProperty("muted", True)
        self.status_sub.setWordWrap(True)
        sl.addWidget(self.status)
        sl.addWidget(self.status_sub)
        self.buf_btn = button("Turn replay on", "primary", self.toggle_buffer)
        self.save_btn = button("Save clip", None, self.save_clip)
        self.rec_btn = button("Start recording", None, self.toggle_record)
        for b in (self.buf_btn, self.save_btn, self.rec_btn):
            sl.addWidget(b)
        nl.addWidget(st)
        self.ver = QLabel(f"v{core.VERSION}")
        self.ver.setProperty("muted", True)
        foot = QHBoxLayout()
        foot.setContentsMargins(4, 4, 4, 0)
        self.made_by = QLabel("ccrepz made this")
        self.made_by.setObjectName("madeby")
        foot.addWidget(self.made_by)
        foot.addStretch(1)
        foot.addWidget(self.ver)
        nl.addLayout(foot)
        h.addWidget(nav)

        # ---------------- main column
        col = QVBoxLayout()
        col.setContentsMargins(30, 22, 30, 24)
        col.setSpacing(18)
        self.col = col
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        self.title = QLabel("Home")
        self.title.setObjectName("title")
        top.addWidget(self.title)
        top.addStretch(1)
        self.upd_lbl = QLabel("")
        self.upd_lbl.setStyleSheet(f"color:{theme.GOOD}; font-weight:700;")
        self.upd_lbl.hide()
        top.addWidget(self.upd_lbl)
        self.refresh_btn = RefreshButton()
        self.refresh_btn.setToolTip("Check for updates")
        self.refresh_btn.clicked.connect(self.update_clicked)
        top.addWidget(self.refresh_btn)
        self.topbar = QWidget()
        self.topbar.setLayout(top)
        col.addWidget(self.topbar)
        self.stack = QStackedWidget()
        col.addWidget(self.stack, 1)
        h.addLayout(col, 1)

        # ---------------- pages
        self.pages = dict(home=HomePage(ctx), clips=ClipsPage(ctx), editor=EditorPage(ctx), compress=CompressPage(ctx), convert=ConvertPage(ctx),
                          queue=QueuePage(ctx), share=SharePage(ctx), overlay=OverlayPage(ctx), errors=ErrorsPage(ctx),
                          settings=SettingsPage(ctx), viewer=ViewerPage(ctx))
        for k in self.pages:
            self.stack.addWidget(self.pages[k])
        self.toast = Toast(root)

        # ---------------- tray
        self.tray = QSystemTrayIcon(self)
        self.tray.setToolTip("cclips")
        menu = QMenu()
        menu.addAction("Open cclips", self.show_normal)
        menu.addAction("Save clip", self.save_clip)
        menu.addAction("Start / stop recording", self.toggle_record)
        menu.addSeparator()
        menu.addAction("Quit", self.quit_app)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(lambda r: self.show_normal() if r == QSystemTrayIcon.Trigger else None)
        self.tray.messageClicked.connect(self.show_normal)
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray.show()

        # ---------------- wiring
        ctx.toastRequested.connect(self.toast.show_msg)
        ctx.themeChanged.connect(self.apply_theme)
        ctx.settingsChanged.connect(self.apply_settings)
        ctx.editClip.connect(self.open_in_editor)
        ctx.watchClip.connect(self.watch_clip)
        ctx.releaseFiles.connect(self.release_files)
        ctx.shareClip.connect(self.open_in_share)
        ctx.convert.connect(self.open_convert)
        ctx.gotoPage.connect(self._pseudo)
        ctx.action.connect(self._action)
        ctx.openProject.connect(self.open_project)
        ctx.jobs.changed.connect(self.update_queue_badge)
        self.bridge.shot.connect(self.screenshot)
        for n, (k, _) in enumerate(NAV[:9]):
            sc = QShortcut(QKeySequence(f"Ctrl+{n + 1}"), self)
            sc.activated.connect(lambda k=k: self.goto(k))
        ctx.overlayChanged.connect(self._overlay_changed)
        ctx.issuesChanged.connect(self.update_badge)
        ctx.eventsChanged.connect(self.update_badge)
        self.bridge.clip.connect(self.save_clip)
        self.bridge.down.connect(self._key_down)
        self.bridge.record.connect(self.toggle_record)
        self.tick = QTimer(self)
        self.tick.timeout.connect(self._tick)
        self.tick.start(1000)
        self.upd_timer = QTimer(self)
        self.upd_timer.timeout.connect(lambda: self.check_updates(False))
        self.upd_timer.start(6 * 3600 * 1000)

        self.apply_theme()
        self.goto("home")
        self._register_hotkeys()
        self._apply_priorities()
        self._refresh_status()
        QTimer.singleShot(400, self._startup)

    # ------------------------------------------------------------------ startup
    def _startup(self):
        if not self.ctx.tools:
            self.ask_ffmpeg()
        else:
            self._after_tools()
        QTimer.singleShot(4000, lambda: self.check_updates(False))

    def _housekeeping(self):
        """Apply the cache limit and the cache clean-up rule."""
        s = self.ctx.settings
        cache = core.data_dir() / "thumbs"
        for d in (s["output_dir"], s["recordings_dir"]):           # half-written files from a run that was killed
            for f in Path(d).glob(".cclips_*") if Path(d).is_dir() else ():
                try:
                    time.time() - f.stat().st_mtime > 3600 and f.unlink()
                except OSError:
                    pass
        try:
            if s["cleanup_cache"] != "never":
                core.clean_old_files(cache, int(s["cleanup_cache"]))
            limit = float(s["cache_limit_gb"]) * 1024 ** 3
            size, _ = core.dir_size(cache)
            if size > limit:
                files = sorted((f for f in cache.rglob("*") if f.is_file()), key=lambda f: f.stat().st_mtime)
                for f in files:
                    size -= f.stat().st_size
                    f.unlink()
                    if size <= limit * 0.8:
                        break
        except OSError:
            pass

    def _after_tools(self):
        s = self.ctx.settings
        self._housekeeping()
        if not self._recovered:
            overlay_burn.publish_all((s["output_dir"], s["recordings_dir"]))      # clips whose overlay was cut short last time
            self._recovered = True
            tools, snap = self.ctx.tools, dict(s)

            def rescued(res):
                for p in res[0]:
                    self.ctx.log("Recording", f"Rescued {Path(p).name} after cclips was closed unexpectedly.", "fixed", str(p))
                for e in res[1]:
                    self.ctx.log("Recording", e)
                if res[0]:
                    self.notify("rec_saved", "Recording rescued", Path(res[0][0]).stem)
                    self.ctx.clipsChanged.emit()
                if s["start_buffer_on_launch"]:
                    self.start_buffer()
            self.ctx.run(lambda e, c: recover_sessions(tools, snap), rescued, lambda m: (self.ctx.log("Recording", m), rescued(([], []))))
        self.pages["clips"].refresh()

    def ask_ffmpeg(self):
        box = QMessageBox(self)
        box.setWindowTitle("ffmpeg needed")
        box.setText("cclips uses ffmpeg to record, edit and compress video, and it was not found on this computer.")
        dl = box.addButton("Download ffmpeg" if core.IS_WIN else "OK", QMessageBox.AcceptRole)
        folder = box.addButton("I have it, choose folder", QMessageBox.ActionRole)
        box.addButton("Later", QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() == dl and core.IS_WIN:
            self.download_ffmpeg()
        elif box.clickedButton() == folder:
            self.pages["settings"].pick_ffmpeg()

    def download_ffmpeg(self):
        self._restart_buf = bool(self.rb) and not self.rb.recording
        if self._restart_buf:
            self.stop_buffer()         # ffmpeg.exe cannot be replaced while it is running
        dlg = QProgressDialog("Downloading ffmpeg (about 100 MB)...", "Cancel", 0, 100, self)
        dlg.setWindowModality(Qt.WindowModal)
        dlg.setMinimumDuration(0)
        dlg.setValue(0)

        def done(_):
            dlg.close()
            self.reload_tools()

        def failed(msg):
            dlg.close()
            self._restart_buf and self.start_buffer()
            self.ctx.log("ffmpeg", msg)
            QMessageBox.warning(self, "Download failed", msg + "\n\nYou can also download ffmpeg yourself and choose its folder in Settings.")

        self.ctx.run(lambda emit, cancel: core.download_ffmpeg(lambda f: emit(int(f * 100))), done, failed,
                     lambda v: dlg.setValue(v))

    def reload_tools(self):
        self.ctx.tools = core.find_tools(self.ctx.settings)
        self.pages["settings"].refresh_tools()
        self.pages["settings"].load_devices()
        if self.ctx.tools:
            self.toast.show_msg("ffmpeg is ready.")
            self._after_tools()
            if getattr(self, "_restart_buf", False) and not self.rb:
                self._restart_buf = False
                self.start_buffer()

    def _pseudo(self, name: str):
        if name in self.pages:
            self.goto(name)
        elif name == "__check_update__":
            self.check_updates(True)
        elif name == "__download_ffmpeg__":
            self.download_ffmpeg()
        elif name == "__reload_tools__":
            self.reload_tools()

    # ------------------------------------------------------------------ navigation / theme
    def goto(self, key: str):
        ed = self.pages["editor"]
        if self.stack.currentWidget() is ed and key != "editor":
            ed.stop()
        nav_key = "clips" if key == "viewer" else key
        self._immersive(key == "viewer")
        prev = self.stack.currentWidget()
        self.stack.setCurrentWidget(self.pages[key])
        if prev is not self.pages[key] and key != "editor" and self.isVisible():
            fade_in(self.pages[key], 160)
        self.nav_btns[nav_key].setChecked(True)
        self.title.setText(dict(NAV)[nav_key] if key != "viewer" else Path(self.pages["viewer"].path).stem or "Clip")
        if key == "errors":
            for e in self.ctx.events:
                e["seen"] = True
            self.update_badge()
        if prev is self.pages["settings"] and key != "settings":
            self.pages["settings"].flush()
        if key == "clips":
            self.pages["clips"].refresh()
        if key == "settings":
            self.pages["settings"].refresh_cache()
        if key == "editor":
            self.pages["editor"].setFocus()

    def _action(self, name: str):
        s = self.ctx.settings
        if name == "toggle_buffer":
            self.toggle_buffer()
        elif name == "save_clip":
            self.save_clip()
        elif name == "toggle_record":
            self.toggle_record()
        elif name == "screenshot":
            self.screenshot()
        elif name == "test_popup":
            self.notify("clip", "Clip saved", "This is how it looks in game", force=True)
        elif name == "new_edit":
            self.goto("editor")
            self.pages["editor"].choose_clip()
        elif name == "open_project":
            self.goto("editor")
            self.pages["editor"].open_project_dialog()
        elif name == "compress":
            self.goto("compress")
        elif name == "open_folder":
            Path(s["output_dir"]).mkdir(parents=True, exist_ok=True)
            core.open_folder(s["output_dir"])

    def open_project(self, path: str):
        if not self.ctx.tools:
            self.ask_ffmpeg()
            return
        self.goto("editor")
        self.pages["editor"].open_project(path)

    def update_queue_badge(self):
        n = len(self.ctx.jobs.active())
        self.nav_btns["queue"].setText("Queue" + (f"   ({n})" if n else ""))

    def _immersive(self, on: bool):
        """While watching a clip the side menu and top bar are hidden so only the video and its controls remain."""
        self.navw.setVisible(not on)
        self.topbar.setVisible(not on)
        self.col.setContentsMargins(*((12, 12, 12, 12) if on else (30, 22, 30, 24)))

    def release_files(self, paths: list):
        self.pages["viewer"].release(paths)
        self.pages["editor"].release(paths)
        self.pages["convert"].release(paths)
        if self.stack.currentWidget() is self.pages["viewer"] and not self.pages["viewer"].path:
            self.goto("clips")

    def watch_clip(self, path: str):
        if not Path(path).exists():
            return
        self.goto("viewer")
        self.pages["viewer"].show_clip(path)

    def open_in_editor(self, path: str):
        if not self.ctx.tools:
            self.ask_ffmpeg()
            return
        self.goto("editor")
        self.pages["editor"].load(path)

    def open_convert(self, kind: str, paths: list):
        if not self.ctx.tools:
            self.ask_ffmpeg()
            return
        self.goto("convert")
        pg = self.pages["convert"]
        pg.open_tab(kind)
        pg.gif.load(paths[0]) if kind == "gif" else pg.sound.add(paths)

    def open_in_share(self, path: str):
        self.goto("share")
        self.pages["share"].set_clip(path)

    def update_badge(self):
        unseen = len([e for e in self.ctx.events if e["level"] == "error" and not e.get("seen")])
        n = len([i for i in self.ctx.issues if i.severity != "info"]) + unseen
        self.nav_btns["errors"].setText("Errors" + (f"   ({n})" if n else ""))

    def apply_theme(self):
        s = self.ctx.settings
        t = theme.resolve(s["theme"], s["accent"])
        theme.set_current(t)
        QApplication.instance().setStyleSheet(theme.qss(t))
        icon = make_icon(t["accent"])
        self.setWindowIcon(icon)
        self.tray.setIcon(icon)
        cb = self.pages["settings"].theme
        cb.blockSignals(True)
        cb.setCurrentText(s["theme"])
        cb.blockSignals(False)
        for key, b in self.nav_btns.items():
            b.setIcon(icons.icon(key, t["muted"], t["accent"]))
        self.pages["home"].retheme()
        for b in self.findChildren(IconButton):
            b.retheme()
        self.upd_lbl.setStyleSheet(f"color:{theme.GOOD}; font-weight:700;")
        self.pages["editor"].tl.update()
        self.refresh_btn.update()
        self._refresh_status()

    # ------------------------------------------------------------------ recorder
    def _rec_settings(self) -> dict:
        s = dict(self.ctx.settings)
        screens = QGuiApplication.screens()
        if screens:
            sc = screens[min(int(s["display_index"]), len(screens) - 1)]
            g, dpr = sc.geometry(), sc.devicePixelRatio()
            s["display_geom"] = [int(g.x() * dpr), int(g.y() * dpr), int(g.width() * dpr) // 2 * 2, int(g.height() * dpr) // 2 * 2]
        s.update(getattr(self, "_over", {}))       # fallbacks for the current session only
        return s

    @property
    def rb(self) -> ReplayBuffer | None:
        return self.ctx.buffer if self.ctx.buffer and self.ctx.buffer.running else None

    def notify(self, kind: str, title: str, text: str = "", force: bool = False, ms: int = 0):
        """Tell the user, wherever they are: a card over the game, or a Windows notification if the cards are off."""
        s = self.ctx.settings
        if s["clip_popup"] or force:
            self.popup.notify(kind, title, text, int(s["display_index"]), s["popup_corner"], ms or int(s["popup_ms"]), bool(s["notify_hidden"]))
            if self.popup.hidden_ok is False and s["notify_hidden"] and not getattr(self, "_told_hidden", False):
                self._told_hidden = True
                self.ctx.log("Notifications", f"Windows would not hide notifications from recordings (error {self.popup.affinity_error}). "
                                              "This needs Windows 10 version 2004 or newer. Clips still end before the card for that clip appears.", "info")
        elif kind not in ("on", "off", "busy", "hold"):
            self.tray.showMessage(title, text, QSystemTrayIcon.Warning if kind in ("warn", "error") else QSystemTrayIcon.Information, 2500)

    def _save_task(self, fn, done, failed):
        """A background save. cclips never quits in the middle of one."""
        def fin(cb):
            def f(x):
                self._saves = [t for t in self._saves if t.isRunning() and t is not box.get("t")]
                cb(x)
            return f
        box: dict = {}
        box["t"] = self.ctx.run(fn, fin(done), fin(failed))
        self._saves.append(box["t"])

    # ---- key, mouse and controller overlay (only ever drawn into clips)
    def _inputs_needed(self) -> float:
        rb = self.ctx.buffer
        t = time.time() - int(self.ctx.settings["buffer_seconds"]) - 30
        return min(t, rb.rec_started - 5) if rb and rb.recording else t

    def _overlay_changed(self, preview: bool):
        self._preview_inputs = bool(preview)
        self._watch_inputs()

    def _watch_inputs(self):
        """Inputs are read only while a clip could need them, or while the preview shows them."""
        o = self.ctx.settings["overlay"]
        if (o["enabled"] and self.ctx.buffer) or self._preview_inputs:
            self.hub.start(wanted_keys(o), bool(o["mouse"]), bool(o["controller"]))
        elif self.hub.running:
            self.hub.stop()
        err = self.hub.error()
        if err and err != getattr(self, "_hub_err", ""):
            self.ctx.log("Overlay", f"Reading inputs had a problem: {err}")
        self._hub_err = err

    def _wants_overlay(self, is_rec: bool = False) -> bool:
        o = self.ctx.settings["overlay"]
        return bool(o["enabled"] and (o["recordings"] or not is_rec) and any(o[k] for k in ("keyboard", "mouse", "controller")))

    def _add_overlay(self, rb, path: str, kind: str) -> bool:
        """Draw the inputs into a clip that was just written. Returns False when there is nothing to draw (the clip is shown as it is)."""
        t0, hidden = rb.clip_times.pop(path, 0.0), Path(path).parent.name == PENDING
        if not t0 or not self._wants_overlay(kind == "rec_saved"):
            return False
        o = self.ctx.settings["overlay"]
        log = self.hub.log.cut(t0 - 2, time.time())
        cfg, tools, q = core.json.loads(core.json.dumps(o)), self.ctx.tools, int(self.ctx.settings["quality"])
        if o["controller"] and not any(x[4]["on"] for x in log.s):
            self.ctx.log("Overlay", "No controller was seen during this clip, so none was drawn. Check it with \"Live\" on the Overlays page.", "info")
        what = "Recording" if kind == "rec_saved" else "Clip"

        def in_game():
            return bool(self.ctx.buffer)

        def work(emit, cancel):
            if hidden:
                return overlay_burn.finish(tools, path, t0, log, cfg, emit, cancel, q, keep_clean=bool(o["keep_clean"]), gentle=in_game)
            return dict(overlay_burn.burn(tools, path, t0, log, cfg, emit, cancel, q, bool(o["keep_clean"]), in_game), problem="")

        def done(res):
            out = res.get("out", path)
            if res.get("problem"):
                self.ctx.log("Overlay", res["problem"], path=out)
                self.notify("warn", f"{what} saved without the overlay", "See the Errors page")
            else:
                self.notify(kind, f"{what} ready", f"Overlay added  \u00b7  {Path(out).stem}")
            self.ctx.clipsChanged.emit()
            self.pages["errors"].check_new(out)

        # not a "heavy" job: it must not wait behind exports or until a recording ends
        self.ctx.jobs.submit(f"Overlay: {Path(path).stem}", "overlay", work, heavy=False, out=str(Path(path).parent.parent / Path(path).name) if hidden else path, on_done=done)
        return True

    def _keep_time(self):
        rb = self.ctx.buffer or self._starting_rb
        if rb and rb.needs_tick():
            # Waiting for a first frame or a save: nudge until it is there. A still desktop: one nudge, then wait for the recorder to
            # report it, instead of repainting 10 times in a row next to your cursor.
            if not rb.hurry and time.time() - getattr(self, "_nudged", 0.0) < 1.5:
                self.ticker.isVisible() and self.ticker.hide()
                return
            self._nudged = time.time()
            self.ticker.tick(int(self.ctx.settings["display_index"]))
        elif self.ticker.isVisible():
            self.ticker.hide()                  # one repaint is enough; it never stays on the screen

    # ---- Discord
    def _discord(self):
        s = self.ctx.settings
        app = s["discord_app_id"] or core.DISCORD_APP_ID
        if not s["discord"]:
            self.presence.thread and self.presence.stop()
        else:
            self.presence.start(app)
            rb = self.rb
            page = self.stack.currentWidget()
            if rb and rb.recording:
                what, since = "Recording", rb.rec_started
            elif rb:
                what, since = "Instant replay is on", rb.t_start
            elif self.isVisible() and page is self.pages["editor"] and self.pages["editor"].path:
                what, since = "Editing a clip", self._born
            else:
                what, since = "Looking through clips", self._born
            if rb and s["discord_game"]:
                self._dc_game = self._game() or getattr(self, "_dc_game", "")
            game = getattr(self, "_dc_game", "") if rb and s["discord_game"] else ""
            n = self._clips_made
            self.presence.set(discord.activity(game or (f"{n} clip{'s' if n != 1 else ''} this session" if n else "Ready to clip"), what, since, n, core.UPDATE_REPO))
        lbl = self.pages["settings"].dc_state
        lbl.isVisible() and lbl.setText("" if not s["discord"] else f"Discord: {self.presence.status}" if not self.presence.status.startswith("Discord") else self.presence.status)

    def _key_down(self):
        """One-key mode: answer at once, then it turns into a clip or a recording."""
        rb = self.rb
        rec = bool(rb and rb.recording)
        self.notify("hold", "Hold to stop recording" if rec else "Hold to record", "Let go now to save a clip", ms=int(self.ctx.settings["hold_ms"]) + 250)

    def toggle_buffer(self):
        if self.rb:
            self.stop_buffer()
            self.notify("off", "Replay is off", "Clips cannot be saved until you turn it on")
        else:
            self._over = {}
            self.start_buffer(announce=True)

    def start_buffer(self, after=None, announce=False):
        if not self.ctx.tools:
            self.ask_ffmpeg()
            return
        if self.rb:
            after and after()
            return
        if self._starting:
            return
        s = self.ctx.settings
        rb = ReplayBuffer(self.ctx.tools, self._rec_settings())
        self._starting, self._starting_rb = True, rb
        self._applied = {k: s[k] for k in RESTART}
        self.buf_btn.setEnabled(False)
        self.status.setText("Starting...")
        auto = s["autofix_recorder"]

        def done(notes):
            self._starting, self._starting_rb = False, None
            self.buf_btn.setEnabled(True)
            if self.really_quit:
                rb.stop()
                return
            self.ctx.buffer = rb
            self._watch_inputs()
            if rb.changes.get("gpu_direct") is False and rb.s["capture"] == "ddagrab":
                s["gpu_direct"] = False               # this PC really cannot do it: do not try (and report) it at every start
                s.save()
            self._keep_fixes(rb)
            for n in notes:
                self.ctx.log("Auto-fix", n, "fixed")
            self._refresh_status()
            if announce:
                self.notify("on", "Replay is on", f"{s['hotkey'].upper()} saves the last {s['buffer_seconds']} s")
            after and after()

        def failed(msg):
            self._starting, self._starting_rb = False, None
            log = ""
            try:
                log = rb.log_path.read_text(errors="replace")[-500:]
            except OSError:
                pass
            self.ctx.log("Recorder", msg + ("\n" + log if log and log[-200:] not in msg else ""))
            self.notify("error", "Replay could not start", "Open cclips and look at the Errors page")
            self.toast.show_msg("Could not start the replay buffer. See the Errors page.")
            self.buf_btn.setEnabled(True)
            self._refresh_status()

        def work(emit, cancel):
            try:
                Path(rb.s["output_dir"]).mkdir(parents=True, exist_ok=True)
                return rb.start_with_autofix(auto)
            except RecorderError as e:
                raise RuntimeError(f"{e} {e.log[-300:]}")

        self.ctx.run(work, done, failed)

    def _keep_fixes(self, rb: ReplayBuffer):
        """Remember what auto-fix changed, except capture fallbacks: those last only until the next start."""
        s = self.ctx.settings
        lasting = {k: v for k, v in rb.changes.items() if k not in SESSION_ONLY}
        if lasting:
            s.update(lasting)
            s.save()
            self.pages["settings"].reload_from_settings()
        self._applied = {k: s[k] for k in RESTART}

    def stop_buffer(self):
        """Stops at once; a running recording is written to its file first, in the background."""
        rb, self.ctx.buffer = self.ctx.buffer, None
        if rb:
            if rb.recording:
                self._finish_recording(rb, stop=True)
            else:
                rb.stop()
        self._refresh_status()

    def _restart_buffer(self):
        rb = self.rb
        if rb and not rb.recording:
            rb.stop()
            self.ctx.buffer = None
            self.start_buffer()

    def _game(self) -> str:
        t = core.foreground_title()
        return "" if t.lower() in ("", "cclips") or t.lower().startswith("cclips") else t

    def save_clip(self):
        rb, old = self.rb, getattr(self, "_parked", None)
        if old and (not rb or time.time() - rb.t_start < 4):       # the capture has just restarted: the moment is in the footage before it
            game, tools, hold = self._game(), self.ctx.tools, self._wants_overlay()
            self.notify("busy", "Clipping...", "The moments before the capture restarted")

            def lost(m):
                self.ctx.log("Save clip", m)
                self.notify("error", "Clip not saved", m)
            self._save_task(lambda e, c: self._described(tools, old.save_parked(game, hold)), lambda r: self._clip_saved(*r, rb=old), lost)
            return
        if not rb and (self._starting or self.ctx.buffer):
            self.notify("warn", "Capture is restarting", "Try again in a few seconds")
            return
        if not rb:
            self.toast.show_msg("Turn replay on first.")
            self.notify("warn", "Replay is off", "Nothing to save yet. Turn it on in cclips")
            return
        t_press = time.time()
        self.notify("busy", "Clipping...", f"The last {s_len(self.ctx.settings['buffer_seconds'])}")      # first thing, before any work
        game, tools = self._game(), self.ctx.tools

        def failed(m):
            self.ctx.log("Save clip", m)
            self.notify("error", "Clip not saved", m)
            self.toast.show_msg("Saving failed. See the Errors page.")

        hold, pressed = self._wants_overlay(), t_press
        self._save_task(lambda e, c: self._described(tools, rb.save(game, hold, pressed)), lambda r: self._clip_saved(*r, rb=rb), failed)

    @staticmethod
    def _described(tools, path) -> tuple:
        try:
            d = core.fmt_time(core.probe(tools, path)["duration"])
        except Exception:  # noqa: BLE001
            d = ""
        return str(path), "  \u00b7  ".join(x for x in (d, core.fmt_size(Path(path).stat().st_size)) if x)

    def _clip_saved(self, path: str, info: str, kind: str = "clip", rb=None):
        name = Path(path).stem
        what = "Recording saved" if kind == "rec_saved" else "Clip saved"
        self._clips_made += 1
        adding = bool(rb) and self._add_overlay(rb, path, kind)
        if not adding and Path(path).parent.name == PENDING:       # meant to get an overlay, but there is nothing to draw
            path = str(overlay_burn.publish(Path(path)))
        self.toast.show_msg(f"{what}: {name}" + ("  (adding the overlay)" if adding else ""))
        self.notify(kind, what, f"{info}  \u00b7  " + ("adding your overlay" if adding else name))
        self.ctx.log("Recording" if kind == "rec_saved" else "Clip", f"Saved {Path(path).name}", "info", path)
        self.ctx.clipsChanged.emit()
        adding or self.pages["errors"].check_new(path)          # with an overlay the check runs when that is done

    def _finish_recording(self, rb: ReplayBuffer, stop: bool = False):
        game, tools, over = self._game(), self.ctx.tools, self._wants_overlay(True)
        self.rec_btn.setEnabled(False)
        self.badge.set_on(False)
        self.notify("rec_stop", "Saving your recording", "You can keep playing")

        def work(emit, cancel):
            try:
                return self._described(tools, rb.stop_recording(game, 300 if over else 0))      # long ones are shown first and get the overlay after
            finally:
                if stop:
                    rb.stop()

        def done(r):
            self.rec_btn.setEnabled(True)
            self._clip_saved(*r, kind="rec_saved", rb=rb)
            self.apply_settings()                     # capture changes made while recording take effect now

        def failed(m):
            self.rec_btn.setEnabled(True)
            self.ctx.log("Recording", m)
            self.notify("error", "Recording not saved yet", m)
            self.toast.show_msg("Saving the recording failed. See the Errors page.")
            self._refresh_status()

        self._save_task(work, done, failed)

    def toggle_record(self):
        rb = self.rb
        if not rb:
            self.notify("rec_start", "Starting the recording", "One moment")
            self.start_buffer(after=self.toggle_record)
            return
        if not self.rec_btn.isEnabled():
            return                                    # still writing the last one
        if rb.recording:
            self._finish_recording(rb)
        else:
            self._begin_recording(rb)
        self._refresh_status()

    def _begin_recording(self, rb: ReplayBuffer, again: bool = False):
        s = self.ctx.settings
        rb.start_recording(self._game())
        key = f"Hold {s['hotkey'].upper()}" if s["hold_record"] else s["record_hotkey"].upper()
        self.notify("rec_start", "Recording continues" if again else "Recording started",
                    "The first part is being saved" if again else f"{key} stops it")
        self.toast.show_msg("Recording started.")
        self._refresh_status()

    def _tick(self):
        self._watch_inputs()
        self._discord()
        rb = self.ctx.buffer
        self._measure_load(rb)
        while rb and rb.notes:
            self.ctx.log("Sound", rb.notes.pop(0))
        if rb:
            err = rb.alive_error()
            if err:
                self._recorder_died(rb, err)
            elif rb.low_disk:
                rb.low_disk = False
                self._low_disk(rb)
        self._refresh_status()

    def _measure_load(self, rb):
        """How much of the whole processor cclips uses, the same number Task Manager shows. Counted only while it is on the screen."""
        pg = self.pages["settings"]
        if not pg.load_lbl.isVisible():
            self._load = None
            return
        now = (time.time(), core.cpu_time(), rb.cpu_time() if rb else 0.0, rb)
        old, self._load = getattr(self, "_load", None), now
        if old and now[0] - old[0] > 0.2:
            span = (now[0] - old[0]) * (os.cpu_count() or 1)
            app = max(now[1] - old[1], 0) / span * 100
            rec = max(now[2] - old[2], 0) / span * 100 if old[3] is rb else 0.0
            pg.show_load(app, rec, rb)

    def _park(self, rb):
        old, self._parked = getattr(self, "_parked", None), rb
        old and old.unpark()
        rb.park()

        def drop():
            rb.unpark()
            if self._parked is rb:
                self._parked = None
        QTimer.singleShot(int(self.ctx.settings["buffer_seconds"]) * 1000, drop)

    def _low_disk(self, rb: ReplayBuffer):
        self.ctx.log("Disk space", "Your drive is nearly full, so cclips stopped while there is still room to save.")
        self.notify("warn", "Replay stopped", "Your drive is nearly full")
        self.stop_buffer()

    def _recorder_died(self, rb: ReplayBuffer, err: str):
        """The capture crashed or froze: rescue a running recording, start a fresh buffer, carry on recording."""
        self.ctx.buffer = None
        self.ctx.log("Recorder", err)
        s, now, stall, was_rec = self.ctx.settings, time.time(), err.startswith("STALL"), rb.recording
        self.badge.set_on(False)
        if was_rec:
            game, tools = rb.rec_game, self.ctx.tools
            self._save_task(lambda e, c: self._described(tools, rb.salvage(game)), lambda r: self._clip_saved(*r, kind="rec_saved", rb=rb),
                            lambda m: (self.ctx.log("Recording", m), self.notify("error", "Recording not saved yet", m)))
        else:
            self._park(rb)                            # its footage stays for a while: see save_clip
        self.died_times = [x for x in getattr(self, "died_times", []) if now - x < 180] + [now]
        n, fix = len(self.died_times), None
        over = {}
        if s["autofix_recorder"]:
            if stall:
                # one freeze is normal (alt-tab, display change). Only a capture that keeps freezing gets a steadier method, for this session.
                if n >= 5 and s["encoder"] != "libx264":
                    over, fix = dict(capture="gdigrab", gpu_direct=False), "The capture keeps freezing, using GDI capture for now."
                elif n >= 3 or rb.bad_gpu:
                    over = dict(gpu_direct=False)
                    fix = "The picture made on the graphics card looked wrong, using the standard path for now." if rb.bad_gpu else "The capture froze several times, using the standard GPU path for now."
            else:
                fix = rb._diagnose(err)
                self._keep_fixes(rb)
                over = {k: v for k, v in rb.changes.items() if k in SESSION_ONLY}
        self._over = over
        if fix:
            self.ctx.log("Auto-fix", fix, "fixed")
        again = (lambda: self._begin_recording(self.rb, True) if self.rb else None) if was_rec else None
        if n > 5:                                     # back off instead of giving up for good
            wait = min(15 * (n - 5), 60)
            self.notify("error", "Capture keeps failing", f"Trying again in {wait} s. See the Errors page")
            QTimer.singleShot(wait * 1000, lambda: None if self.ctx.buffer or self.really_quit else self.start_buffer(after=again))
            return
        if not was_rec:
            self.notify("warn", "Capture restarted", "The screen capture stopped, so a fresh replay has begun")
        self.start_buffer(after=again)

    def _refresh_status(self):
        rb = self.rb
        s = self.ctx.settings
        if rb:
            if rb.recording:
                el = int(time.time() - rb.rec_started)
                self.status.setText(f"Recording  {el // 60}:{el % 60:02d}")
                self.rec_btn.setText("Stop recording")
                self.rec_btn.setProperty("kind", "danger")
            else:
                self.status.setText("Replay is on")
                self.rec_btn.setText("Start recording")
                self.rec_btn.setProperty("kind", None)
            tracks = " + ".join(rb.labels) or "no audio"
            st = rb.stats
            made = f"{st['fps']:.0f} fps" if st["fps"] else f"{rb.s['fps']} fps"
            if st["speed"] and st["speed"] < 0.9 and time.time() - rb.t_start > 20:
                made += ", your PC cannot keep up: lower the frame rate or resolution"
            self.status_sub.setText(f"Last {s['buffer_seconds']} s  \u00b7  {made}\n{tracks}")
            self.buf_btn.setText("Turn replay off")
            self.buf_btn.setProperty("kind", None)
        else:
            self.status.setText("Replay is off")
            self.status_sub.setText("Turn it on to save clips with a key.")
            self.buf_btn.setText("Turn replay on")
            self.buf_btn.setProperty("kind", "primary")
            self.rec_btn.setText("Start recording")
            self.rec_btn.setProperty("kind", None)
        for b in (self.buf_btn, self.rec_btn):
            b.style().unpolish(b)
            b.style().polish(b)
        rec_txt = ""
        if rb and rb.recording:
            el = int(time.time() - rb.rec_started)
            rec_txt = f"{el // 60}:{el % 60:02d}"
        on = bool(rb and rb.recording)
        self.badge.set_on(on and bool(s["rec_badge"]), rb.rec_started if on else 0, int(s["display_index"]), s["popup_corner"], bool(s["notify_hidden"]))
        self.pages["home"].set_state(bool(rb), bool(rb and rb.recording), rec_txt)
        self.save_btn.setText(f"Save clip  ({s['hotkey'].upper()})")
        self.rec_btn.setText(self.rec_btn.text() + (f"  (hold {s['hotkey'].upper()})" if s["hold_record"] else f"  ({s['record_hotkey'].upper()})"))
        self.save_btn.setEnabled(bool(rb))

    def _register_hotkeys(self):
        s = self.ctx.settings
        self._keys = tuple(s[k] for k in ("hotkey", "record_hotkey", "shot_hotkey", "hold_record", "hold_ms"))
        err = self.hotkeys.set(s["hotkey"], s["record_hotkey"], s["shot_hotkey"], bool(s["hold_record"]), int(s["hold_ms"]))
        err and self.ctx.log("Hotkeys", f"Global hotkeys unavailable: {err}")

    def _apply_priorities(self):
        s = self.ctx.settings
        export_mod.PRIORITY, export_mod.THREADS = s["job_priority"], int(s["job_threads"])

    def apply_settings(self):
        s = self.ctx.settings
        keys = tuple(s[k] for k in ("hotkey", "record_hotkey", "shot_hotkey", "hold_record", "hold_ms"))
        if keys != getattr(self, "_keys", None):
            self._register_hotkeys()
        self._apply_priorities()
        dirs = (s["output_dir"], s["recordings_dir"])
        if dirs != getattr(self, "_dirs", None):
            self._dirs = dirs
            for d in dirs:
                try:
                    Path(d).mkdir(parents=True, exist_ok=True)
                except OSError as e:
                    self.ctx.log("Settings", f"This folder cannot be used: {d} ({e})")
                    self.toast.show_msg("That folder cannot be used. See the Errors page.")
            self.ctx.clipsChanged.emit()
        rb = self.rb
        if rb:
            rb.s.update({k: s[k] for k in LIVE})       # no restart needed for these
            if any(s[k] != self._applied.get(k) for k in RESTART):
                self._over = {}
                if rb.recording:
                    self.toast.show_msg("Saved. Capture changes apply after the recording stops.")
                else:
                    self._restart.start()
        self._refresh_status()

    # ------------------------------------------------------------------ screenshots
    def screenshot(self):
        self._shot_restore = self.isVisible() and not self.isMinimized()
        if self._shot_restore:
            self.hide()
        QTimer.singleShot(260, self._shoot)

    def _shoot(self):
        s = self.ctx.settings
        idx = int(s["display_index"])
        try:
            pm = screenshot.grab_screen(idx)
        except Exception as e:  # noqa: BLE001
            self.ctx.log("Screenshot", str(e))
            self._shot_done(None)
            return
        if s["shot_area"]:
            screens = QGuiApplication.screens()
            self._picker = screenshot.AreaPicker(pm, screens[min(idx, len(screens) - 1)])
            self._picker.picked.connect(self._shot_done)
            self._picker.cancelled.connect(lambda: self._shot_done(None, cancelled=True))
            self._picker.showFullScreen()
            self._picker.activateWindow()
        else:
            self._shot_done(pm)

    def _shot_done(self, pm, cancelled=False):
        if getattr(self, "_shot_restore", False):
            self.show_normal()
        if cancelled:
            return
        if pm is None:
            self.toast.show_msg("Screenshot failed. See the Errors page.")
            return
        try:
            out = screenshot.save_shot(pm, self.ctx.settings)
        except Exception as e:  # noqa: BLE001
            self.ctx.log("Screenshot", str(e))
            self.toast.show_msg("Could not save the screenshot. See the Errors page.")
            return
        extra = " and copied" if self.ctx.settings["shot_clipboard"] else ""
        self.toast.show_msg(f"Screenshot saved{extra}: {out.name}")
        self.notify("shot", f"Screenshot saved{extra}", out.stem)
        self.ctx.log("Screenshot", f"Saved {out.name}", "info", str(out))

    # ------------------------------------------------------------------ updates
    def check_updates(self, manual: bool):
        src = core.UPDATE_REPO
        if not src:
            if manual:
                self.toast.show_msg("Set an update source in Settings first (your GitHub owner/repo).")
                self.goto("settings")
            return
        self.refresh_btn.set_state("checking")

        def done(r):
            if r["newer"]:
                self.update_info = r
                self.refresh_btn.set_state("update")
                self.upd_lbl.setText(f"Update available: v{r['latest']}")
                self.upd_lbl.show()
                self.refresh_btn.setToolTip(f"Update to v{r['latest']} (you have v{r['current']}). Click to download.")
                manual and self.toast.show_msg(f"Update v{r['latest']} is available.")
            else:
                self.update_info = None
                self.upd_lbl.hide()
                self.refresh_btn.set_state("current")
                self.refresh_btn.setToolTip("You are up to date. Click to check again.")
                QTimer.singleShot(2500, lambda: self.refresh_btn.set_state("idle") if not self.update_info else None)
                manual and self.toast.show_msg(f"You're up to date (v{r['current']}).")

        def failed(msg):
            self.refresh_btn.set_state("update" if self.update_info else "idle")
            self.ctx.log("Update check", msg)
            manual and self.toast.show_msg(msg[:140])

        self.ctx.run(lambda e, c: updater.check(src), done, failed)

    def update_clicked(self):
        r = self.update_info
        if not r:
            self.check_updates(True)
            return
        kind = updater.kind_of(r.get("url", ""))
        if kind == "page":                       # no installer attached to the release: open its page
            box = QMessageBox(self)
            box.setWindowTitle("Update available")
            box.setText(f"cclips v{r['latest']} is available (you have v{r['current']}).\n\nThis release has no installer file attached, so it can only be opened in your browser.")
            box.addButton("Open download page", QMessageBox.AcceptRole)
            box.addButton("Later", QMessageBox.RejectRole)
            box.exec()
            if box.clickedButton().text() == "Open download page" and r.get("url"):
                webbrowser.open(r["url"])
            return
        if self.rb and self.rb.recording:
            self.toast.show_msg("Stop the recording first, then update.")
            return
        if not self.ctx.settings["auto_install_updates"]:
            box = QMessageBox(self)
            box.setWindowTitle("Update cclips")
            box.setText(f"Update to v{r['latest']} now? (you have v{r['current']})")
            box.setInformativeText((r.get("notes") or "") + "\n\ncclips downloads the update, closes, installs it and opens again. Your settings and clips are kept.")
            box.addButton("Update now", QMessageBox.AcceptRole)
            box.addButton("Later", QMessageBox.RejectRole)
            box.exec()
            if box.clickedButton().text() != "Update now":
                return
        self.install_update(r)

    def install_update(self, r: dict):
        dlg = QProgressDialog(f"Downloading cclips v{r['latest']}...", "Cancel", 0, 100, self)
        dlg.setWindowModality(Qt.WindowModal)
        dlg.setMinimumDuration(0)
        dlg.setValue(0)
        task = {}

        def done(prep):
            dlg.close()
            try:
                updater.launch(prep)
            except Exception as e:  # noqa: BLE001
                self.ctx.log("Update", str(e))
                QMessageBox.warning(self, "Update failed", str(e))
                return
            self.toast.show_msg("Installing the update. cclips will open again in a moment.")
            QTimer.singleShot(400, self.quit_app)

        def failed(msg):
            dlg.close()
            if msg != "Cancelled":
                self.ctx.log("Update", msg)
                QMessageBox.warning(self, "Update failed", msg + "\n\nYou can still download it from the release page.")

        task["t"] = self.ctx.run(lambda emit, cancel: updater.prepare(r["url"], lambda f: emit(int(f * 100)), cancel, r.get("digest", "")), done, failed,
                                 lambda v: dlg.setValue(v))
        dlg.canceled.connect(lambda: task["t"].cancel.set())

    # ------------------------------------------------------------------ window lifecycle
    def show_normal(self):
        self.show_launch()
        self.raise_()
        self.activateWindow()

    def show_launch(self):
        """Open the way the user wants: maximized (default), full screen, or a normal window."""
        mode = self.ctx.settings["window_mode"]
        if mode == "fullscreen":
            self.showFullScreen()
        elif mode == "maximized":
            self.showMaximized()
        else:
            self.showNormal()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.toast.reposition()

    def closeEvent(self, e):
        """The X button hides cclips to the tray (recording keeps running). Quit from the tray menu."""
        s = self.ctx.settings
        if not self.really_quit and s["minimize_to_tray"]:
            e.ignore()
            if self.tray.isVisible():
                self.hide()
                self.tray.showMessage("cclips is still running", "Open it again from the tray icon or the cclips shortcut. Right-click the tray icon to quit.",
                                      QSystemTrayIcon.Information, 3000)
            else:
                self.showMinimized()        # no system tray available: minimize instead of quitting
            return
        self.quit_app()

    def quit_app(self):
        if self.really_quit:
            return
        self.really_quit = True
        try:
            self.pages["settings"].flush()
            self.pages["editor"].stop()
            self.hotkeys.stop()
            self.hide()
            rb, self.ctx.buffer = self.ctx.buffer, None
            if rb:
                if rb.recording:
                    self.badge.set_on(False)
                    self.notify("rec_stop", "Saving your recording", "cclips closes when it is done")
                    QApplication.processEvents()
                    try:
                        rb.stop_recording()
                    except Exception:  # noqa: BLE001 - its pieces are kept and rescued at the next start
                        pass
                rb.stop()
            for t in list(self._saves):
                t.wait(600000)
            for j in self.ctx.jobs.active():
                if j.task:
                    j.task.cancel.set()
            for j in self.ctx.jobs.active():
                j.task and j.task.wait(8000)
            overlay_burn.publish_all((self.ctx.settings["output_dir"], self.ctx.settings["recordings_dir"]))
            self.hub.stop()
            self.presence.stop()
            self.tray.hide()
        finally:
            QApplication.instance().quit()


def main():
    if core.IS_WIN:
        try:   # own taskbar identity, so the taskbar shows the cclips icon instead of python's
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("cclips.app")
        except Exception:
            pass
    app = QApplication(sys.argv)
    app.setApplicationName("cclips")
    app.setStyle("Fusion")
    app.setQuitOnLastWindowClosed(False)
    # One copy only. Opening cclips again (desktop icon, Start menu, taskbar) brings the running one back from the tray.
    name = "cclips-single-instance"
    probe = QLocalSocket()
    probe.connectToServer(name)
    if probe.waitForConnected(400):
        probe.write(b"show")
        probe.flush()
        probe.waitForBytesWritten(400)
        probe.disconnectFromServer()
        return 0
    QLocalServer.removeServer(name)            # clears a stale socket left by a crash
    server = QLocalServer()
    server.listen(name)
    lock = QLockFile(str(core.data_dir() / "cclips.lock"))
    lock.setStaleLockTime(5000)
    lock.tryLock(50)
    settings = Settings()
    win = MainWindow(settings, core.find_tools(settings))
    win.show_launch()

    def _wake():
        c = server.nextPendingConnection()
        if c:
            c.waitForReadyRead(100)
            c.close()
        win.show_normal()
    server.newConnection.connect(_wake)
    code = app.exec()
    lock.unlock()
    return code
