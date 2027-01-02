"""Headless end-to-end test of the window: real clicks on a real cclips window, with synthetic video.
Run:  python uitest.py [folder for screenshots]   (needs ffmpeg)"""
import os
import sys
import tempfile
import time
from pathlib import Path

home = tempfile.mkdtemp(prefix="cclips_ui_")
os.environ.update(CCLIPS_HOME=home, CCLIPS_TEST="1")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
shots = Path(sys.argv[1]) if len(sys.argv) > 1 else None
shots and shots.mkdir(parents=True, exist_ok=True)

from PySide6.QtCore import QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QWheelEvent  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from cclips_app import core, updater  # noqa: E402
from cclips_app.main_window import NAV, MainWindow  # noqa: E402
from cclips_app.ui_common import Slider, SliderField  # noqa: E402

updater.check = lambda src: dict(current=core.VERSION, latest=core.VERSION, newer=False, url="", notes="")
ok_all = True


def check(name, cond, extra=""):
    global ok_all
    ok_all &= bool(cond)
    print(("PASS " if cond else "FAIL ") + name + (f"  [{extra}]" if extra else ""), flush=True)


app = QApplication([])
app.setStyle("Fusion")
s = core.Settings()
s.update(output_dir=home + "/clips", recordings_dir=home + "/rec", buffer_seconds=10, fps=30, window_mode="normal", encoder="libx264")
win = MainWindow(s, core.find_tools(s))
win.hotkeys.stop()
win.resize(1440, 900)
win.show()
sent = []
real = win.popup.notify
win.popup.notify = lambda kind, title, text="", *a, **k: (sent.append((kind, title, text)), real(kind, title, text, *a, **k))


def wait(cond, sec=15):
    t = time.time()
    while time.time() - t < sec:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    return bool(cond())


def shot(name, w=None):
    if shots:
        wait(lambda: False, 0.35)
        (w or win).grab().save(str(shots / f"{name}.png"))


wait(lambda: False, 1.2)
shot("home_off")

# ---- every slider in the app: click far right, far left, drag to the middle
for page in win.pages:
    w = win.pages[page]
    win.stack.setCurrentWidget(w)
    bad, n = [], 0
    for sl in w.findChildren(Slider):
        top = sl.parentWidget()
        if not sl.isEnabled():
            sl.setEnabled(True)
            isinstance(top, SliderField) and top.setEnabled(True)
        if page == "settings":
            p = sl
            while p is not None and p.parentWidget() is not w.stack:
                p = p.parentWidget()
            w.stack.setCurrentWidget(p)
        app.processEvents()
        if sl.width() < 30:
            continue
        n += 1
        before, y = sl.value(), sl.height() // 2
        QTest.mouseClick(sl, Qt.LeftButton, Qt.NoModifier, QPoint(sl.width() - 2, y))
        hi = sl.value()
        QTest.mouseClick(sl, Qt.LeftButton, Qt.NoModifier, QPoint(2, y))
        lo = sl.value()
        QTest.mousePress(sl, Qt.LeftButton, Qt.NoModifier, QPoint(2, y))
        for k in range(1, 11):
            QTest.mouseMove(sl, QPoint(2 + (sl.width() // 2 - 2) * k // 10, y))
        QTest.mouseRelease(sl, Qt.LeftButton, Qt.NoModifier, QPoint(sl.width() // 2, y))
        mid = (sl.minimum() + sl.maximum()) / 2
        if hi != sl.maximum() or lo != sl.minimum() or abs(sl.value() - mid) > max(2, (sl.maximum() - sl.minimum()) * 0.06):
            bad.append((hi, lo, sl.value(), sl.maximum()))
        sl.setValue(before)
    if n:
        check(f"sliders on {page}: click and drag", not bad, f"{n} sliders {bad[:2]}")
win.pages["settings"]._later.stop()
win.pages["settings"].quality.setValue(18); win.pages["settings"].replay.setValue(10)
win.pages["settings"]._later.stop()

# ---- the mouse wheel scrolls, and never changes a setting
def wheel(w, notches, n=1):
    for _ in range(n):
        c = QPointF(w.width() / 2, w.height() / 2)
        app.sendEvent(w, QWheelEvent(c, QPointF(w.mapToGlobal(c.toPoint())), QPoint(0, 0), QPoint(0, int(120 * notches)), Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False))
        wait(lambda: False, 0.012)


from PySide6.QtWidgets import QComboBox  # noqa: E402
win.goto("settings")
st = win.pages["settings"]
st.cats.setCurrentRow(1); wait(lambda: False, 0.3)
area = st.stack.currentWidget(); bar = area.verticalScrollBar()
before = (st.quality.value(), st.fps.value(), st.enc.currentIndex(), st.replay.value())
st.quality.slider.setFocus(); bar.setValue(0)
wheel(st.quality.slider, -1, 3); wait(lambda: False, 0.5); moved = bar.value()
st.enc.setFocus(); wheel(st.enc, -1, 3); wait(lambda: False, 0.5)
check("wheel over a slider or list you just clicked scrolls the page instead", bar.value() > moved > 100 and before == (st.quality.value(), st.fps.value(), st.enc.currentIndex(), st.replay.value()), f"{moved} then {bar.value()} of {bar.maximum()}")
wheel(st.quality.slider, -1, 60); wait(lambda: bar.value() == bar.maximum(), 2); low = bar.value()
wheel(st.quality.slider, 1, 60); wait(lambda: bar.value() == 0, 2)
check("fast scrolling reaches both ends without sticking", low == bar.maximum() and bar.value() == 0, (low, bar.value()))
win.goto("overlay"); wait(lambda: False, 0.3)
pg = win.pages["overlay"]; outer = pg.preview
while not hasattr(outer, "fit_width"):
    outer = outer.parentWidget()
ob = outer.verticalScrollBar(); ob.setValue(ob.maximum()); wait(lambda: False, 0.1)
wheel(pg.table.viewport(), 1, 6); wait(lambda: False, 0.5)
check("a list inside a page passes the wheel on when it is at its end", ob.value() < ob.maximum(), f"{ob.value()} of {ob.maximum()}")
ob.setValue(0); wheel(pg.preview, -1, 2); wait(lambda: False, 0.02); ob.setValue(ob.maximum()); wait(lambda: False, 0.4)
check("moving the scrollbar yourself always wins", ob.value() == ob.maximum())
moves = [pg.move.isChecked()]
for _ in range(4):
    pg.move.click(); moves.append(s["overlay"]["mouse_move"] == pg.move.isChecked() == pg.preview.rd.cfg["mouse_move"])
check("the mouse movement switch always reaches the preview", all(moves[1:]), moves)
st._later.stop()

# ---- settings apply by themselves, without emptying a running buffer when they do not have to
win.goto("home")
win.toggle_buffer()
check("replay turns on", wait(lambda: win.rb is not None, 20))
first = win.rb
win.goto("settings")
st = win.pages["settings"]
st.replay.setValue(10); st._later.stop()
sl = st.replay.slider
st.cats.setCurrentRow(1); app.processEvents()
QTest.mouseClick(sl, Qt.LeftButton, Qt.NoModifier, QPoint(sl.width() // 3, sl.height() // 2))
want = st.replay.value()
check("moving a slider saves by itself", wait(lambda: s["buffer_seconds"] == want and want != 10, 3), f"{want} s")
wait(lambda: False, 1.3)
check("replay length changes without restarting the buffer", win.rb is first and first.s["buffer_seconds"] == want)
st.quality.setValue(20)
check("a quality change restarts the capture once", wait(lambda: win.rb is not None and win.rb is not first, 20) and win.rb.s["quality"] == 20)
st.quality.setValue(18); st.replay.setValue(10)
wait(lambda: False, 1.5); wait(lambda: win.rb is not None and win.rb.s["quality"] == 18, 20)
saved = core.json.loads((Path(home) / "settings.json").read_text())
check("and it is on disk", saved["buffer_seconds"] == 10 and saved["quality"] == 18)
for i in range(st.cats.count()):
    st.cats.setCurrentRow(i)
    shot(f"settings_{i}")

# ---- clip, record, notifications
win.goto("home")
s["overlay"]["enabled"] = True
wait(lambda: False, 2)
from cclips_app import overlay as ov  # noqa: E402
hub = win.hub
for k in range(200):                          # made-up inputs
    hub.log.add(time.time(), ov.demo_state(k / 20)); wait(lambda: False, 0.01)
sent.clear()
t_key = time.time()
win.save_clip()
check("the notification is up the moment the key is pressed", sent and sent[0][0] == "busy" and win.popup.isVisible() and time.time() - t_key < 0.15, f"{(time.time() - t_key) * 1000:.0f} ms")
check("clip saved and announced", wait(lambda: any(k == "clip" for k, *_ in sent), 15), sent[:1])
shot("popup", win.popup)
pend = Path(home) / "clips" / ".cclips_pending"
check("a clip only shows up once its overlay is in", pend.is_dir() and not list(Path(home, "clips").glob("*.mp4")))
check("the overlay is added to the clip by itself", wait(lambda: any(j.kind == "overlay" and j.status == "done" for j in win.ctx.jobs.jobs), 60), [(j.kind, j.status, j.message) for j in win.ctx.jobs.jobs])
check("then the finished clip appears", wait(lambda: len(list(Path(home, "clips").glob("*.mp4"))) == 1 and not pend.exists(), 5) and any(x[1] == "Clip ready" for x in sent), [x[1] for x in sent])
check("the overlay is never a window on the screen", not any("verlay" in type(x).__name__ and x.isVisible() and x is not win.pages["overlay"] for x in app.topLevelWidgets()))
s["overlay"]["enabled"] = False
win._key_down()
check("one-key mode answers on key down", sent[-1][0] == "hold")
win.toggle_record()
check("recording start announced", wait(lambda: any(k == "rec_start" for k, *_ in sent), 5))
wait(lambda: False, 2.2)
shot("home_rec"); shot("badge", win.badge)
check("REC timer is on screen", win.badge.isVisible())
win.toggle_record()
check("recording saved and announced", wait(lambda: any(k == "rec_saved" for k, *_ in sent), 20), [x for x in sent if x[0] == "rec_saved"])

# ---- the capture dies in the middle of a recording
sent.clear()
wait(lambda: win.rec_btn.isEnabled(), 5)
win.toggle_record(); wait(lambda: False, 4)
old = win.rb; old.proc.kill()
check("crash: first part saved and recording goes on by itself",
      wait(lambda: any(k == "rec_saved" for k, *_ in sent) and win.rb is not None and win.rb is not old and win.rb.recording, 30), [x[1] for x in sent])
wait(lambda: False, 3)
sent.clear()
win.toggle_buffer()                        # turn replay off while recording: must still save it
check("turning replay off while recording saves the recording", wait(lambda: any(k == "rec_saved" for k, *_ in sent), 20))
check("no buffer folders left behind", wait(lambda: not list((Path(home) / "buffer").glob("session_*")), 5))

# ---- pages
for key, _ in NAV:
    if key != "settings":
        win.goto(key); wait(lambda: False, 1.0)
        if key == "clips":
            check("clips are listed", win.pages["clips"].list.count() == 4, win.pages["clips"].list.count())
            win.pages["clips"].list.setCurrentRow(0)
        if key == "editor":
            win.open_in_editor(str(sorted(Path(home, "clips").glob("*.mp4"))[0])); wait(lambda: False, 2.5)
            ed, tl = win.pages["editor"], win.pages["editor"].tl
            ed.tl.setFocus()
            press_key = lambda k: next(x for x in ed._shortcuts if x.key().toString() == k).activated.emit()  # noqa: E731  (headless windows get no shortcuts)
            ed.seek_to(4.0); wait(lambda: False, 0.3)
            base = tl.grab().toImage(); paints = []
            real_update, tl.update = tl.update, lambda *a: (paints.append(1), real_update())
            press_key("S")
            shown = bool(paints); tl.update = real_update
            check("S splits and the timeline shows it at once", len(tl.segs) == 2 and shown and tl.grab().toImage() != base, tl.segs)
            shot("editor_split")
            press_key("Backspace")
            check("Backspace deletes the selected block", len(tl.segs) == 1 and tl.segs[0][1] < 4.1, tl.segs)
            ed.l_text.show(); ed.add_text(); ed.l_text.setFocus(); ed.l_text.setText("abc"); QTest.keyClick(ed.l_text, Qt.Key_Backspace); win.activateWindow(); wait(lambda: False, 0.1)
            QApplication.focusWidget() is ed.l_text and press_key("Backspace")
            check("but not while you type in a text box", ed.l_text.text() == "ab" and len(tl.segs) == 1)
            ed.undo(); ed.undo(); ed.undo()
        shot(key)
ov = win.pages["overlay"]; win.goto("overlay"); oc = s["overlay"]
ov.layout_cb.setCurrentIndex(ov.layout_cb.findData("Custom")); ov.keys.setText("q w e | a s d space"); ov.keys.textEdited.emit(ov.keys.text())
check("custom keys need only spaces", [[k for k, _ in r] for r in __import__("cclips_app.overlay", fromlist=["x"]).layout_rows(oc)] == [["Q", "W", "E"], ["A", "S", "D", "SPACE"]])
ov.preset_name.setText("My game"); ov.save_preset()
check("a custom layout can be saved and named", oc["key_layout"] == "preset:My game" and oc["key_presets"] == {"My game": "Q W E | A S D SPACE"} and ov.layout_cb.currentText() == "My game", oc["key_presets"])
ov.layout_cb.setCurrentIndex(ov.layout_cb.findData("WASD")); ov.layout_cb.setCurrentIndex(ov.layout_cb.findData("preset:My game"))
ov.keys.setText("Z X"); ov.keys.textEdited.emit("Z X"); ov.preset_name.setText("Fighter"); ov.save_preset(); wait(lambda: False, .4); shot("overlay_preset")
check("presets can be changed and renamed", oc["key_presets"] == {"Fighter": "Z X"} and ov.keys.text() == "Z X", oc["key_presets"])
ov.delete_preset(); check("and deleted", oc["key_presets"] == {} and oc["key_layout"] == "WASD")
cv = win.pages["convert"]
clip_ = str(sorted(Path(home, "clips").glob("*.mp4"))[0])
win.pages["clips"].refresh(); win.pages["clips"].list.setCurrentRow(3)
win.open_convert("gif", [clip_]); wait(lambda: False, 1.5); shot("gif_video")
rb_ = cv.gif.range; w_ = rb_.width()
QTest.mousePress(rb_, Qt.LeftButton, Qt.NoModifier, QPoint(int(rb_._x(rb_.b)), 37)); QTest.mouseMove(rb_, QPoint(int(rb_._x(3.0)), 37)); QTest.mouseRelease(rb_, Qt.LeftButton, Qt.NoModifier, QPoint(int(rb_._x(3.0)), 37))
check("GIF range handles can be dragged", abs(rb_.b - 3.0) < 0.1 and rb_.a == 0, (rb_.a, rb_.b))
cv.gif.caption.setText("nice shot"); cv.gif.make()
check("GIF is made and shown", wait(lambda: bool(cv.gif.last), 60) and Path(cv.gif.last).exists() and cv.gif.movie is not None, cv.gif.res.text())
shot("gif_done")
check("the maker is named in the side bar", win.made_by.isVisible() and "ccrepz" in win.made_by.text())
cp = win.pages["compress"]; win.goto("compress"); n_ = len(win.pages["clips"].items)
check("compressor lists all clips by itself", len(cp.files.items) == n_ >= 3 and not cp.go.isEnabled(), len(cp.files.items))
wait(lambda: len(cp.files.meta) >= n_, 20)
vp_ = cp.files.list.viewport()
for k_ in (0, 2):
    QTest.mouseClick(vp_, Qt.LeftButton, Qt.NoModifier, cp.files.list.visualItemRect(cp.files.list.item(k_)).center())
check("a click picks a clip, several work", cp.files.count() == 2 and cp.go.text() == "Compress 2 videos", cp.go.text())
ext_ = Path(home) / "from my phone.mp4"; ext_.write_bytes(Path(clip_).read_bytes())
cp.add_paths([str(ext_)]); check("other videos still work and keep the selection", cp.files.count() == 3 and len(cp.files.items) == n_ + 1)
wait(lambda: False, 1.2); shot("compress_pick")
ctx_n = cp.files.count(); win.ctx.clipsChanged.emit(); check("selection survives a refresh", cp.files.count() == ctx_n)
cp.files.clear(); ext_.unlink()
win.open_convert("mp3", [clip_]); check("MP3 list takes clips", cv.sound.files.count() == 1); shot("mp3")
cv.sound.start(); mp3_ = Path(clip_).with_suffix(".mp3")
check("MP3 is written next to the clip", wait(lambda: mp3_.exists(), 30), mp3_.name)
win.watch_clip(str(sorted(Path(home, "clips").glob("*.mp4"))[0])); wait(lambda: False, 0.8); shot("viewer")
vw = win.pages["viewer"]; tr_ = vw.back.mapTo(vw, vw.back.rect().topRight())
check("Back is at the top right of the viewer", vw.width() - tr_.x() < 12 and tr_.y() < 30, (tr_.x(), tr_.y(), vw.width()))
win.goto("home"); shot("home_clips")
for name in ("Snow", "Emerald"):
    s["theme"] = name; win.apply_theme(); win.goto("home"); shot("theme_" + name)
s["theme"] = "Six"; win.apply_theme()

# ---- quitting in the middle of a recording keeps it
n = len(list(Path(home, "rec").glob("*.mp4")))
win.toggle_record(); wait(lambda: win.rb is not None and win.rb.recording, 20); wait(lambda: False, 3)
win.quit_app()
check("quitting while recording keeps the recording", len(list(Path(home, "rec").glob("*.mp4"))) == n + 1)
errs = [e for e in win.ctx.events if e["level"] == "error" and e["source"] not in ("Recorder", "Hotkeys")]
check("nothing unexpected in the error log", not errs, [(e["source"], e["message"][:120]) for e in errs][:3])
print("\nALL PASSED" if ok_all else "\nSOME FAILED", flush=True)
os._exit(0 if ok_all else 1)
