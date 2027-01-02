"""Headless engine self-test. Uses synthetic sources, never touches your desktop.
Run:  python selftest.py   (needs ffmpeg + ffprobe on PATH or in ./ffmpeg)"""
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

home = tempfile.mkdtemp(prefix="cclips_test_")
os.environ["CCLIPS_HOME"] = home
os.environ["CCLIPS_TEST"] = "1"

from cclips_app import core, export, fixer, recorder, share  # noqa: E402

ok_all = True


def check(name, cond, extra=""):
    global ok_all
    ok_all &= bool(cond)
    print(("PASS " if cond else "FAIL ") + name + (f"  [{extra}]" if extra else ""))


s = core.Settings()
s["output_dir"] = str(Path(home) / "clips")
s["buffer_seconds"] = 8
s["fps"] = 30
s["encoder"] = "h264_nvenc"            # should fail here and be auto-fixed to x264
tools = core.find_tools(s)
check("ffmpeg found", tools is not None)

rb = recorder.ReplayBuffer(tools, s)
notes = rb.start_with_autofix(True)
check("recorder auto-fix fallback encoder", rb.s["encoder"] == "libx264" and notes, notes)
time.sleep(11)
clip = rb.save()
rb.stop()
info = core.probe(tools, clip)
check("clip saved with 2 audio tracks", len(info["audio"]) == 2, [a["title"] for a in info["audio"]])
check("clip length roughly buffer size", 6 <= info["duration"] <= 13, f"{info['duration']:.1f}s")
check("no issues on fresh clip", not [i for i in fixer.diagnose(tools, clip) if i.severity != "info"],
      [i.code for i in fixer.diagnose(tools, clip)])

tr = [export.Track(a["index"], a["title"]) for a in info["audio"]]
tr[1].volume, tr[1].offset_ms = 0.5, 250
d = info["duration"]
segs = [(0.5, 2.0), (3.0, d - 1)]
out1 = str(Path(home) / "q.mp4")
r = export.run_export(export.Job(str(clip), out1, segs, tr, info, mode="quality", preset="veryfast"), tools.ffmpeg)
i1 = core.probe(tools, out1)
check("quality export: cut list + mix -> 1 audio track", len(i1["audio"]) == 1 and abs(i1["duration"] - (1.5 + d - 4)) < 0.4,
      f"{i1['duration']:.2f}s expected {1.5 + d - 4:.2f}")

out2 = str(Path(home) / "s.mp4")
target = 0.25
prog = []
r = export.run_export(export.Job(str(clip), out2, [(0, d)], tr, info, mode="size", target_mb=target, preset="veryfast"),
                      tools.ffmpeg, prog.append)
sz = os.path.getsize(out2)
check("target-size export lands under target", sz <= target * 1048576, f"{sz / 1048576:.3f} MB <= {target} MB, attempts={r['attempts']}, {r['plan']['height']}p {r['plan']['video_kbps']:.0f}k")
check("progress reached 100%", prog and prog[-1] == 1.0)

out3 = str(Path(home) / "sep.mp4")
export.run_export(export.Job(str(clip), out3, [(0, 3)], tr, info, mix=False, preset="veryfast"), tools.ffmpeg)
check("separate-tracks export keeps 2 tracks", len(core.probe(tools, out3)["audio"]) == 2)

# fixer: damage the faststart flag and check the auto-fix restores it
nofs = Path(home) / "clips" / "nofast.mp4"
core.run([tools.ffmpeg, "-y", "-loglevel", "error", "-i", str(clip), "-c", "copy", "-movflags", "-faststart", str(nofs)])
iss = fixer.diagnose(tools, nofs)
check("diagnose finds no_faststart", any(i.code == "no_faststart" for i in iss), [i.code for i in iss])
ok, msg, p = fixer.apply_fix(tools, nofs, [i for i in iss if i.fixable])
check("auto-fix no_faststart", ok and not any(i.code == "no_faststart" for i in fixer.diagnose(tools, nofs)), msg)
check("backup of original kept", (nofs.parent / ".cclips_backup" / "nofast.mp4").exists())

# fixer: wrong pixel format / codec
bad = Path(home) / "clips" / "hevc.mp4"
core.run([tools.ffmpeg, "-y", "-loglevel", "error", "-i", str(clip), "-c:v", "libx265", "-preset", "ultrafast", "-c:a", "aac", str(bad)])
iss = fixer.diagnose(tools, bad)
check("diagnose finds non-H.264", any(i.code == "vcodec" for i in iss), [i.code for i in iss])
ok, msg, p = fixer.apply_fix(tools, bad, [i for i in iss if i.fixable])
check("HEVC is a choice, not a fault to auto-convert", all(i.severity == "info" for i in iss if i.code == "vcodec"))
check("auto-fix re-encodes to H.264", ok and core.probe(tools, bad)["vcodec"] == "h264", msg)

# fixer: truncated file
trunc = Path(home) / "clips" / "trunc.mp4"
trunc.write_bytes(Path(clip).read_bytes()[: 40000])
iss = fixer.diagnose(tools, trunc)
check("diagnose flags damaged file", any(i.severity == "error" for i in iss), [i.code for i in iss])

# share prep
pth, tmp, note = share.prepare(tools, clip, "Catbox (permanent)")
ci = core.probe(tools, clip)
check("new clip has a Mix track first and needs no share copy", ci["mix_index"] == 0 and not tmp, (ci["mix_index"], note))
# an older clip (separate tracks only) still gets mixed into one track for sharing
old = Path(home) / "clips" / "legacy.mp4"
subprocess.run([tools.ffmpeg, "-y", "-loglevel", "error", "-i", str(clip), "-map", "0:v", "-map", "0:a:1", "-map", "0:a:2",
                "-metadata:s:a:0", "title=Desktop", "-metadata:s:a:0", "handler_name=Desktop",
                "-metadata:s:a:1", "title=Mic", "-metadata:s:a:1", "handler_name=Mic", "-c", "copy", str(old)], check=True)
pth, tmp, note = share.prepare(tools, old, "Catbox (permanent)")
check("share prepare mixes 2 old tracks into 1", tmp and core.probe(tools, pth)["n_audio"] == 1, note)

# ---------------------------------------------------------------- v1.1 engine checks
from cclips_app.export import Layer  # noqa: E402

def vid(path):
    return core.probe(tools, path)

# codecs + containers through the generalized exporter
for name, kw, want in (("hevc mp4", dict(vcodec="hevc", container="mp4"), "hevc"),
                       ("vp9 webm", dict(vcodec="vp9", container="webm", acodec="opus"), "vp9"),
                       ("av1 mkv", dict(vcodec="av1", container="mkv"), "av1"),
                       ("h264 mkv bitrate", dict(vcodec="h264", container="mkv", mode="bitrate", bitrate_kbps=600), "h264")):
    o = str(Path(home) / ("c_" + name.replace(" ", "_") + "." + kw["container"]))
    try:
        export.run_export(export.Job(str(clip), o, [(0, 2.0)], tr, info, preset="veryfast", crf=34, **kw), tools.ffmpeg)
        check(f"export {name}", vid(o)["vcodec"] == want, vid(o)["vcodec"])
    except Exception as e:
        check(f"export {name}", False, str(e)[-200:])

# target size with a non-x264 encoder (single pass + retry)
o = str(Path(home) / "size_hevc.mp4")
r = export.run_export(export.Job(str(clip), o, [(0, d)], tr, info, mode="size", target_mb=0.3, vcodec="hevc", preset="veryfast"), tools.ffmpeg)
check("target size with HEVC", os.path.getsize(o) <= 0.3 * 1048576, f"{os.path.getsize(o) / 1048576:.3f} MB attempts={r['attempts']}")

# layers: text + picture over the video
from PIL import Image  # noqa: E402
png = str(Path(home) / "st.png"); Image.new("RGBA", (120, 80), (255, 0, 0, 255)).save(png)
gif = str(Path(home) / "an.gif")
fr = [Image.new("RGB", (60, 60), c) for c in ((255, 0, 0), (0, 255, 0), (0, 0, 255))]
fr[0].save(gif, save_all=True, append_images=fr[1:], duration=150, loop=0)
o = str(Path(home) / "layers.mp4")
try:
    r = export.run_export(export.Job(str(clip), o, [(0.0, 4.0)], tr, info, preset="veryfast",
                          layers=[Layer(kind="text", text="cclips: it's a test", start=0.5, end=2.5),
                                  Layer(kind="image", path=png, size=0.25, x=0.8, y=0.2, start=1.0, end=3.0),
                                  Layer(kind="image", path=gif, size=0.15, x=0.2, y=0.2, start=0.0, end=3.5)]), tools.ffmpeg)
    li = vid(o)
    check("layers export (text + picture + gif)", abs(li["duration"] - 4.0) < 0.5, f"{li['duration']:.2f}s")
    # layer really drawn? compare a frame inside vs outside the layer window
    def frame(t):
        out = Path(home) / f"f{t}.png"
        core.run([tools.ffmpeg, "-y", "-loglevel", "error", "-ss", str(t), "-i", o, "-frames:v", "1", str(out)])
        return Image.open(out).convert("RGB")
    a, b = frame(1.5), frame(3.8)
    diff = sum(1 for x, y in zip(a.getdata(), b.getdata()) if sum(abs(i - j) for i, j in zip(x, y)) > 120)
    check("layers visible only in their time window", diff > 500, f"{diff} differing px")
except Exception as e:
    check("layers export", False, str(e)[-300:])

# name template + disk helpers
p1 = core.name_from_template("{game} {date} {time}", ".mp4", home, "Some: Game?")
check("file name template", "Some Game" in p1.name and p1.suffix == ".mp4", p1.name)
check("disk_free_gb works", core.disk_free_gb(home) > 0)

# recorder: hevc (software) + mkv + bitrate + template naming
s2 = core.Settings(); s2["output_dir"] = str(Path(home) / "clips2"); s2["buffer_seconds"] = 4; s2["fps"] = 30
s2["codec"] = "hevc"; s2["rate_control"] = "bitrate"; s2["video_kbps"] = 2000; s2["clip_format"] = "mkv"; s2["segment_len"] = 2
s2["name_template"] = "{game} test {date}"; s2["desktop_vol"] = 50
rb2 = recorder.ReplayBuffer(tools, s2)
try:
    rb2.start_with_autofix(True)
    time.sleep(9)
    c2 = rb2.save("My Game")
    rb2.stop()
    i2 = core.probe(tools, c2)
    check("recorder hevc + mkv + template", c2.suffix == ".mkv" and i2["vcodec"] == "hevc" and "My Game test" in c2.name, f"{c2.name} {i2['vcodec']} {i2['duration']:.1f}s")
except Exception as e:
    rb2.stop()
    check("recorder hevc + mkv", False, str(e)[-300:])

# ---------------------------------------------------------------- v1.3: smooth, fresh clips and recordings that cannot be lost
def pts(path, stream="v"):
    r = core.run([tools.ffprobe, "-v", "error", "-select_streams", stream, "-show_entries", "packet=pts_time", "-of", "csv=p=0", str(path)])
    return sorted(float(x.strip(",")) for x in r.stdout.split() if x.strip(","))


def rec(**kw):
    st = core.Settings()
    st.update(output_dir=str(Path(home) / "c3"), recordings_dir=str(Path(home) / "r3"), fps=60, buffer_seconds=5, encoder="libx264")
    st.update(kw)
    return recorder.ReplayBuffer(tools, st)


mine = Path(home) / "MyVideos"
(mine / "sub").mkdir(parents=True)
(mine / "important.txt").write_text("x"); (mine / "sub" / "photo.jpg").write_text("x"); (mine / "seg_notes.ts").write_text("x")
b = rec(buffer_dir=str(mine)); b.start(); time.sleep(8)
t0 = time.time(); c = b.save("Pacing", until=t0); took = time.time() - t0
ends = b.clip_times[str(c)] + core.probe(tools, c)["duration"] - t0
check("the clip ends at the key press, before the notification", -0.1 < ends < 0.06, f"{ends * 1000:+.0f} ms")
v = pts(c); gaps = [(y - x) * 1000 for x, y in zip(v, v[1:])]
check("every frame evenly spaced (no hitch where pieces meet)", max(gaps) < 18.5 and min(gaps) > 15, f"{len(v)} frames, {min(gaps):.1f} to {max(gaps):.1f} ms")
a_ = pts(c, "a:0"); ag = [(y - x) * 1000 for x, y in zip(a_, a_[1:])]
check("sound has no gaps either", max(ag) < 23.5, f"worst {max(ag):.1f} ms")
check("clip is exactly the chosen length", 5 <= core.probe(tools, c)["duration"] + 0.05 <= 6.1, f"{core.probe(tools, c)['duration']:.2f} s, saved in {took:.1f} s")
check("colours are tagged BT.709", "bt709" in core.run([tools.ffprobe, "-v", "error", "-select_streams", "v", "-show_entries", "stream=color_space", "-of", "csv=p=0", str(c)]).stdout)
b.stop()
check("a chosen buffer folder keeps all its own files", (mine / "important.txt").exists() and (mine / "sub" / "photo.jpg").exists() and (mine / "seg_notes.ts").exists())
check("buffer cleans up after itself", not list(mine.rglob("session_*")))

# two clips in a row: the second one is new footage
b = rec(fresh_clips=True, buffer_seconds=10); b.start(); time.sleep(5); c1 = b.save("one"); time.sleep(3); c2_ = b.save("two"); b.stop()
d2 = core.probe(tools, c2_)["duration"]
check("fresh clips: nothing repeated from the previous clip", 2 <= d2 <= 5.2, f"{core.probe(tools, c1)['duration']:.1f} s then {d2:.1f} s")

# picture capture ends while the sound goes on (display change, UAC screen, driver reset)
os.environ["CCLIPS_TEST_VIDEO"] = "testsrc2=size=640x360:rate=60:duration=5"
b = rec(); b.start(); t0 = time.time(); err = None
while not err and time.time() - t0 < 25:
    time.sleep(0.5); err = b.alive_error()
check("dead picture is noticed quickly", err and time.time() - t0 < 12, f"{time.time() - t0 - 5:.1f} s after it died")
try:
    b.save(); check("no clip from a dead capture", False)
except RuntimeError as e:
    check("no clip from a dead capture", True, str(e))
b.stop()

# capture repeats one old picture although the screen moves / although the screen is really still
os.environ["CCLIPS_TEST_VIDEO"] = "color=c=navy:size=640x360:rate=60"
real = core.screen_is_moving
for moving in (False, True):
    recorder.ReplayBuffer._last_motion_restart = 0.0
    core.screen_is_moving = lambda geom=None, m=moving: m
    b = rec(); b.start(); t0 = time.time(); err = None
    while not err and time.time() - t0 < 14:
        time.sleep(0.5); err = b.alive_error()
    b.stop()
    check("stuck picture is noticed while the screen moves" if moving else "a still desktop is not mistaken for a freeze", bool(err) == moving, err or "kept running")
core.screen_is_moving = real
del os.environ["CCLIPS_TEST_VIDEO"]

# recordings: stop + save at the same time, crash, and cclips itself being killed
b = rec(); b.start(); b.start_recording("Big")
time.sleep(4)
real_join = b._ffmpeg_join
b._ffmpeg_join = lambda *a, **k: (time.sleep(3), real_join(*a, **k))[1]         # a long recording takes a while to write
res = {}
th = threading.Thread(target=lambda: res.update(p=b.stop_recording())); th.start(); time.sleep(0.3); b.stop(); th.join()
check("stopping the buffer while a recording is being written keeps it whole", core.probe(tools, res["p"])["duration"] > 3.5, f"{core.probe(tools, res['p'])['duration']:.1f} s")
check("and then cleans up", not b.dir.exists())
b = rec(); b.start(); b.start_recording("Crash"); time.sleep(5); b.proc.kill(); b.proc.wait(); err = b.alive_error()
b2 = rec(); b2.start(); p = b.salvage(); dur = core.probe(tools, p)["duration"]
check("recorder crash: recording rescued while a new buffer runs", dur > 3.5 and b2.running, f"{dur:.1f} s")
recorder.recover_sessions(tools, b2.s); time.sleep(1)
check("clean-up at launch leaves a running session alone", b2.running and len(b2._segs()) > 0)
recorder.BORN = time.time_ns() * 2          # from here on sessions count as left over from an earlier run
b2.start_recording("Killed"); time.sleep(4); b2._stop.set(); b2.proc.kill(); b2.proc.wait()
ok_, bad_ = recorder.recover_sessions(tools, b2.s)
check("cclips killed: recording rescued at the next start", len(ok_) == 1 and core.probe(tools, ok_[0])["duration"] > 2.5 and not b2.dir.exists(), [str(x) for x in ok_ + bad_][:2])
b = rec(recordings_dir=str(mine / "important.txt" / "x")); b.start(); b.start_recording("NoDisk"); time.sleep(3)
try:
    b.stop_recording(); failed = False
except Exception:  # noqa: BLE001
    failed = True
b.stop(); b.s["recordings_dir"] = str(Path(home) / "r3")
ok_, bad_ = recorder.recover_sessions(tools, b.s)
check("a recording that could not be written is kept and rescued later", failed and len(ok_) == 1)

# command line for a real Windows PC (only built here, the capture itself needs Windows)
recorder.IS_WIN, recorder.TEST_SOURCE = True, False
def cmdline(**kw):
    x = rec(**{"encoder": "h264_nvenc", "display_geom": [0, 0, 2560, 1440], **kw})
    return x, " ".join(x.build_cmd())
x, line = cmdline()
check("GPU path never touches the CPU", x.gpu_direct() and "hwdownload" not in line and "h264_nvenc" in line)
core.filter_has_option.cache_clear(); opt0, core.filter_has_option = core.filter_has_option, lambda f, flt, o: flt != "vpp_amf"
check("AMD uses the standard path when ffmpeg has no AMD converter", not rec(encoder="h264_amf", display_geom=[0, 0, 1920, 1080]).gpu_direct())
core.filter_has_option = lambda *a: True
xa, la = cmdline(encoder="h264_amf", fps=120, max_height=720)
check("AMD: capture, colours, size and encoding stay on the graphics card", xa.gpu_path() == "amf" and "hwdownload" not in la and ",scale=" not in la
      and "vpp_amf=w=-2:h='trunc(min(720,ih)/2)*2':format=nv12" in la and "color_profile=bt709" in la, la[la.index("vpp_amf"):][:150])
na = xa._diagnose("Error while filtering: vpp_amf")
check("and goes back to the standard path when the card refuses", "Direct GPU" in na and "hwdownload" in " ".join(xa.build_cmd()) and "vpp_amf" not in " ".join(xa.build_cmd()))
core.filter_has_option = opt0
note = x._diagnose("Error: No capable devices found d3d11")
x2, line2 = cmdline(gpu_direct=False)
check("and falls back to the standard path first", "Direct GPU" in note and not x.gpu_direct() and "hwdownload" in line2 and "format=nv12" in line2)
core.filter_has_option.cache_clear(); real_opt, core.filter_has_option = core.filter_has_option, lambda *a: True
by = cmdline(fps=120, encoder="h264_amf", gpu_direct=False)[1]
check("the screen sets the pace, and frames are thinned out before they are copied", "framerate=240:dup_frames=0,fps=120,hwdownload" in by, by[by.index("ddagrab"):][:110])
core.filter_has_option = lambda *a: False
check("older ffmpeg without that option still works", "dup_frames" not in cmdline(fps=120)[1])
core.filter_has_option = real_opt
check("scaling down uses the standard path", "hwdownload" in cmdline(max_height=1080)[1])
recorder.IS_WIN, recorder.TEST_SOURCE = core.IS_WIN, True

from cclips_app import updater  # noqa: E402
import hashlib  # noqa: E402
f_ = Path(home) / "upd.bin"; f_.write_bytes(b"abc")
updater.verify(f_, "sha256:" + hashlib.sha256(b"abc").hexdigest())
try:
    updater.verify(f_, "sha256:" + "0" * 64); check("tampered update is refused", False)
except RuntimeError:
    check("tampered update is refused", True)

# ---------------------------------------------------------------- v1.4: sound never holds up the picture, overlay in clips, Discord
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtGui import QGuiApplication  # noqa: E402
qapp = QGuiApplication.instance() or QGuiApplication([])
from cclips_app import discord, inputs, overlay, overlay_burn  # noqa: E402

b = rec(desktop_audio="x"); b.start(); time.sleep(3); d0_ = b.stats["drop"]
b.aproc.kill(); time.sleep(5); st_ = dict(b.stats)
check("sound recorder dies: picture goes on and sound comes back", b.running and not b.alive_error() and b.aproc and b.aproc.poll() is None and st_["drop"] - d0_ < 3, (d0_, st_))
time.sleep(4); c = b.save("x"); i_ = core.probe(tools, c); b.stop()
check("and the next clip has both", i_["n_audio"] == 3 and 4.9 <= i_["duration"] <= 6.1, f"{i_['n_audio']} tracks, {i_['duration']:.2f} s")
w0 = b.clip_times[str(c)]
check("the clip knows when it happened", 0 < time.time() - w0 < 12, f"began {time.time() - w0:.1f} s ago")

# controllers: reports as the pads send them
d4 = bytes([1, 0, 128, 255, 0, 0x20 | 2, 0x01 | 0x20, 0x01, 128, 255]) + bytes(54)
r4 = inputs.parse_sony(0x09CC, d4)
check("PS4 pad", r4["buttons"] == {"A", "RIGHT", "LB", "START", "GUIDE"} and r4["lx"] == -1 and r4["rx"] == 1 and r4["ry"] == 1 and round(r4["lt"] * 100) == 50 and r4["rt"] == 1, r4)
d5 = bytes([1, 128, 255, 128, 128, 64, 255, 0, 0x80 | 8, 0x02, 0x04]) + bytes(53)
r5 = inputs.parse_sony(0x0CE6, d5)
check("PS5 pad by cable", r5["buttons"] == {"Y", "RB", "MUTE"} and r5["ly"] == -1 and round(r5["lt"] * 100) == 25 and r5["rt"] == 1, r5)
check("PS5 pad by Bluetooth", inputs.parse_sony(0x0CE6, b"\x31\x00" + d5[1:] + bytes(14))["buttons"] == r5["buttons"])
raw_ = inputs.RawInput(True, False)
raw_.handle(0, 0, (0).to_bytes(4, "little") + (0x0400).to_bytes(2, "little") + (-120).to_bytes(2, "little", signed=True) + bytes(4) + (7).to_bytes(4, "little", signed=True) + (-3).to_bytes(4, "little", signed=True) + bytes(4), None)
check("mouse movement and wheel", raw_.take() == (7, -3, -1))

# the overlay is drawn at the right moment, with the right percentage, and nothing else changes
cfg = dict(core.DEFAULTS["overlay"], pad_skin="ps5", accent="#ff0000", show_history=False, show_combos=False, opacity=100)
log = inputs.InputLog()
pad_ = dict(inputs.NO_PAD, on=True)
log.add(w0 - 1, (frozenset(), 0, 0, 0, pad_))
log.add(w0 + 2.0, (frozenset({"W"}), 0, 0, 0, dict(pad_, rt=0.5)))
log.add(w0 + 3.0, (frozenset(), 0, 0, 0, pad_))
plain = Path(home) / "plain.mp4"; plain.write_bytes(Path(c).read_bytes())
import shutil as _sh, resource as _rs  # noqa: E401,E402
slow_ = c.with_name("gentle.mp4"); _sh.copy(c, slow_); len_ = core.probe(tools, slow_)["duration"]
t_, u_ = time.time(), _rs.getrusage(_rs.RUSAGE_CHILDREN).ru_utime
overlay_burn.burn(tools, str(slow_), w0, log, cfg, gentle=lambda: True); t_ = time.time() - t_
check("overlay is drawn gently while you play", t_ >= len_ / overlay_burn.GENTLE * 0.9 and abs(core.probe(tools, slow_)["duration"] - len_) < 0.1,
      f"{len_:.0f} s clip in {t_:.1f} s, {(_rs.getrusage(_rs.RUSAGE_CHILDREN).ru_utime - u_) / t_ * 100:.0f}% of one core (x264 here)")
slow_.unlink()
burned = overlay_burn.burn(tools, str(c), w0, log, cfg)
i2_ = core.probe(tools, c)
check("overlay job keeps length, sound and frame rate", i2_["n_audio"] == 3 and i2_["mix_index"] == 0 and abs(i2_["duration"] - i_["duration"]) < 0.1 and round(i2_["fps"]) == 60, burned)
from PIL import Image as _I  # noqa: E402


def still(path, t):
    o_ = Path(home) / "still.png"
    core.run([tools.ffmpeg, "-y", "-loglevel", "error", "-ss", str(t), "-i", str(path), "-frames:v", "1", str(o_)])
    return _I.open(o_).convert("RGB")


rd_ = overlay.OverlayRenderer(cfg, 720 / 1080)
(gk, kx, ky), (gp, px_, py_) = rd_.place(1280, 720)
wkey = (int(kx + gk["keys"].x() + rd_.ku * 1.15), int(ky + gk["keys"].y() + rd_.ku * 0.25))           # a corner of W (rows start with Q W E R, half a key in)
wkey = (int(kx + gk["keys"].x() + rd_.ku * 1.68), int(ky + gk["keys"].y() + rd_.ku * 0.25))
red = lambda px: px[0] > 150 and px[1] < 110 and px[2] < 110  # noqa: E731
on_ = [red(still(c, t).getpixel(wkey)) for t in (1.9, 2.1, 2.9, 3.3)]
check("W lights up exactly while it is held", on_ == [False, True, True, False], on_)
gauge = [still(c, 2.5).getpixel((int(px_ + gp["pad"].x() + rd_.pu * 70), int(py_ + gp["pad"].y() + rd_.pu * y_))) for y_ in (6.5, 11.5)]
check("trigger at 50% is filled half way up", [red(x) for x in gauge] == [False, True], gauge)
a_, b_ = still(plain, 2.5), still(c, 2.5)
check("the rest of the picture is untouched", max(abs(x - y) for x, y in zip(a_.getpixel((640, 200)), b_.getpixel((640, 200)))) < 14, (a_.getpixel((640, 200)), b_.getpixel((640, 200))))
check("keys outside the layout are never looked at", "P" not in overlay.wanted_keys(cfg) and "W" in overlay.wanted_keys(cfg))

# Discord, against a stand-in for the Discord app
if not core.IS_WIN:
    import json as _j, socket as _s, struct as _st  # noqa: E401,E402
    os.environ["XDG_RUNTIME_DIR"] = home
    srv, got = _s.socket(_s.AF_UNIX), []
    srv.bind(home + "/discord-ipc-0"); srv.listen(1)

    def fake():
        cn, _ = srv.accept()
        while True:
            h_ = cn.recv(8)
            if len(h_) < 8:
                return
            op, n_ = _st.unpack("<II", h_); got.append((op, _j.loads(cn.recv(n_))))
            a_ = _j.dumps({"cmd": "DISPATCH", "evt": "READY"}).encode(); cn.sendall(_st.pack("<II", 1, len(a_)) + a_)
    threading.Thread(target=fake, daemon=True).start()
    pr_ = discord.Presence(); pr_.start("123456789"); act = discord.activity("2 clips this session", "Recording", time.time(), 2, core.UPDATE_REPO)
    pr_.set(act); pr_.set(act); time.sleep(2.5); ok_s = pr_.status; pr_.stop()
    check("Discord gets the status once, and it is cleared at the end", got[0] == (0, {"v": 1, "client_id": "123456789"}) and [g[1]["args"]["activity"] for g in got[1:]] == [act, None] and ok_s == "Connected", ok_s)

# ---------------------------------------------------------------- v1.6: GIF maker, MP3, faster links
from cclips_app import convert  # noqa: E402
big = Path(home) / "big clip, 50% off.mp4"
core.run([tools.ffmpeg, "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=60:duration=6,noise=alls=14:allf=t", "-f", "lavfi", "-i", "sine=440:duration=6", "-f", "lavfi", "-i", "sine=1500:duration=6",
          "-map", "0:v", "-map", "1:a", "-map", "2:a", "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-pix_fmt", "yuv420p", "-c:a", "aac",
          "-metadata:s:a:0", "title=Desktop", "-metadata:s:a:0", "handler_name=Desktop", "-metadata:s:a:1", "title=Mic", "-metadata:s:a:1", "handler_name=Mic", str(big)])
g_ = convert.make_gif(tools, convert.Gif(str(big), home + "/a.gif", 1.0, 2.0, 320, 15, caption="it's 100%: \\ wow"))
im_ = _I.open(home + "/a.gif"); n_ = im_.n_frames
check("GIF: size, frames and length", im_.size == (320, 180) and 28 <= n_ <= 32 and g_["met_target"], (im_.size, n_, core.fmt_mb(g_["size"])))
convert.make_gif(tools, convert.Gif(str(big), home + "/b.gif", 1.0, 2.0, 200, 10, speed=2.0, boomerang=True, smooth=False))
check("GIF: double speed and boomerang", 18 <= _I.open(home + "/b.gif").n_frames <= 22, _I.open(home + "/b.gif").n_frames)
g_ = convert.make_gif(tools, convert.Gif(str(big), home + "/c.gif", 0, 6.0, 800, 25, max_mb=3))
check("GIF: shrinks until it fits the limit", g_["met_target"] and 0.8 < g_["size"] / 1048576 <= 3, g_)
try:
    convert.make_gif(tools, convert.Gif(str(big), home + "/d.gif"), cancel=type("C", (), {"is_set": lambda s: True})()); check("GIF: cancel", False)
except export.Cancelled:
    check("GIF: cancel leaves nothing behind", not Path(home, "d.gif").exists())


def snd(path):
    r = core.run([tools.ffprobe, "-v", "error", "-show_entries", "stream=codec_name,codec_type:format=duration,bit_rate", "-of", "csv=p=0", str(path)]).stdout.split()
    return r[0].split(",")[0], float(r[-1].split(",")[0]), len(r) - 1


def tone(path, hz):
    """How loud one frequency is (dB)."""
    r = core.run([tools.ffmpeg, "-hide_banner", "-i", str(path), "-af", f"bandpass=f={hz}:width_type=h:w=40,volumedetect", "-f", "null", "-"]).stderr
    return float(r.split("mean_volume:")[1].split("dB")[0])


r_ = convert.to_sound(tools, str(big), home + "/s.mp3", "mp3", 320)
check("MP3 with both sounds mixed", snd(home + "/s.mp3") == ("mp3", snd(home + "/s.mp3")[1], 1) and abs(snd(home + "/s.mp3")[1] - 6) < 0.2 and tone(home + "/s.mp3", 440) > -45 and tone(home + "/s.mp3", 1500) > -45, r_)
r_ = convert.to_sound(tools, str(big), home + "/m.mp3", "mp3", 128, "Mic")
check("MP3 of the microphone only", len(r_["outs"]) == 1 and "(Mic)" in r_["outs"][0] and tone(r_["outs"][0], 1500) > tone(r_["outs"][0], 440) + 20, r_["outs"])
r_ = convert.to_sound(tools, str(big), home + "/e.m4a", "m4a", 128, "each", even=True)
check("every track as its own file", [snd(x)[0] for x in r_["outs"]] == ["aac", "aac"], r_["outs"])
other = Path(home) / "phone video.mov"
core.run([tools.ffmpeg, "-y", "-v", "error", "-f", "lavfi", "-i", "sine=300:duration=2", "-f", "lavfi", "-i", "color=red:size=320x240:duration=2", "-c:a", "aac", str(other)])
convert.to_sound(tools, str(other), home + "/o.wav", "wav", which="Mic")
check("works on videos that are not from cclips", snd(home + "/o.wav")[0] == "pcm_s16le" and abs(snd(home + "/o.wav")[1] - 2) < 0.1)
mute = Path(home) / "mute.mp4"
core.run([tools.ffmpeg, "-y", "-v", "error", "-i", str(big), "-an", "-t", "1", "-c", "copy", str(mute)])
try:
    convert.to_sound(tools, str(mute), home + "/x.mp3"); check("no sound in the video", False)
except RuntimeError as e:
    check("a video without sound is explained", "no sound" in str(e) and not Path(home, "x.mp3").exists())
check("sizes read in MB", [core.fmt_mb(x) for x in (300_000, 5_976_883, 160_000_000, 1_500_000_000)] == ["0.3 MB", "5.7 MB", "153 MB", "1.40 GB"])

i_ = core.probe(tools, big); lim = 1000 << 20
slow, quick = share.fast_plan(i_, lim, 1e6, True), share.fast_plan(i_, lim, 200e6, True)
check("fast links: smaller copy on a slow line, straight upload on a fast one", slow["go"] and not quick["go"], f"{slow['direct']:.0f} s becomes {slow['via']:.0f} s")
p_, tmp_, note_ = share.prepare(tools, big, "Litterbox (temporary)", fast=True, speed=1e6); j_ = core.probe(tools, p_)
check("the small copy is whole and plays everywhere", tmp_ and j_["size"] < i_["size"] * 0.5 and j_["n_audio"] == 1 and j_["vcodec"] == "h264" and abs(j_["duration"] - 6) < 0.2, note_)
import http.client as _h, http.server as _hs  # noqa: E401,E402
seen_ = {}


class _Up(_hs.BaseHTTPRequestHandler):
    def do_POST(self):
        b_ = self.rfile.read(int(self.headers["Content-Length"])); seen_["body"] = b_
        self.send_response(200); self.end_headers(); self.wfile.write(b"https://litter.example/abc.mp4")

    def log_message(self, *a):
        pass


sv_ = _hs.HTTPServer(("127.0.0.1", 0), _Up); threading.Thread(target=sv_.serve_forever, daemon=True).start()
real_c, _h.HTTPSConnection = _h.HTTPSConnection, lambda host, timeout: _h.HTTPConnection("127.0.0.1", sv_.server_port, timeout=timeout)
st_ = {}; url_ = share.upload(p_, "Litterbox (temporary)", "1h", stats=st_); _h.HTTPSConnection = real_c
check("upload arrives complete and the speed is measured", url_.endswith("abc.mp4") and Path(p_).read_bytes() in seen_["body"] and st_["speed"] > 0, f"{st_['speed'] / 1e6:.0f} MB/s")

# ---------------------------------------------------------------- v1.6.1: fewer resources
import struct  # noqa: E402
from cclips_app.inputs import RawInput  # noqa: E402
def report(kind, body):
    return (struct.pack("<IIQQ", kind, 24 + len(body), 7, 0) + body).ljust((24 + len(body) + 7) & ~7, b"\0")
mouse_ = lambda x, y, btn=0, data=0: struct.pack("<HHHhIiiI", 0, 0, btn, data, 0, x, y, 0)
pad_ = bytes([1, 128, 128, 128, 128, 0x28, 0, 0, 255, 0]); blk = b"".join([report(0, mouse_(3, -2)), report(0, mouse_(4, 5)), report(0, mouse_(0, 0, 0x400, 120)), report(2, struct.pack("<II", len(pad_), 1) + pad_)])
ri = RawInput(True, True); ri.handle_many(memoryview(blk), 4, 24, lambda h: (0x054C, 0x05C4) if h == 7 else (0, 0))
check("mouse and pad reports read in one block", ri.take() == (7, 3, 1) and ri.pad and "A" in ri.pad["buttons"] and ri.pad["lt"] == 1.0, ri.pad and sorted(ri.pad["buttons"]))
many = report(0, mouse_(1, 1)) * 1000; c0 = time.process_time()
for _ in range(8): ri.handle_many(memoryview(many), 1000, 24, None)
check("an 8000 Hz mouse costs next to nothing", ri.take()[0] == 8000 and time.process_time() - c0 < 0.08, f"{(time.process_time() - c0) * 100:.1f}% of one core")
b = rec(); b.start(); time.sleep(3); c1 = b.cpu_time(); time.sleep(1.5); c2 = b.cpu_time()
check("CPU use of the recorder can be measured", 0 < c1 < c2, f"{(c2 - c1) / 1.5 * 100:.0f}% of one core with x264")
seg_ = b._segs()[-2]; th_ = b._thumb(seg_, "bgra", True)
real_s = core.screen_sample
for name_, shot_, want_ in (("same picture", th_, False), ("green picture", bytes([0, 250, 0, 255]) * 2304, True), ("screen cannot be read", None, False), ("black fullscreen", bytes(9216), False)):
    b.bad_gpu, b._off_color, b._frozen = False, 0, ""; core.screen_sample = lambda g=None, c=False, s=shot_: s
    b._color_check(b._segs()); b._color_check(b._segs()); check(f"colour check: {name_}", b.bad_gpu == want_)
core.screen_sample = real_s; b.stop()

from cclips_app import hotkeys  # noqa: E402
ev_ = []; tk_ = hotkeys.KeyTracker(0.05)
tk_.add(hotkeys.Binding(frozenset({"f9"}), on_press=lambda: ev_.append("clip"))); tk_.add(hotkeys.Binding(frozenset({"ctrl", "f10"}), on_press=lambda: ev_.append("rec")))
pressed_, asked_ = {}, set()
def state_(vk):
    asked_.add(vk); return pressed_.get(vk, 0)
kp_ = hotkeys.KeyPoller(tk_, {k: hotkeys.vk_of(k) for k in ("f10", "f9", "ctrl")}, state_)
for st_ in ({0x78: -32768}, {0x78: -32768}, {}, {0x78: 1}, {}, {0x79: -32768}, {}, {0x79: -32768, 0x11: -32768}, {}, {0xB3: -32768}):
    pressed_ = st_; kp_.look()
check("hotkeys without a keyboard hook: press, very quick tap, combination", ev_ == ["clip", "clip", "rec"], ev_)
check("media and other keys are never even looked at", asked_ == {0x78, 0x79, 0x11}, sorted(map(hex, asked_)))

# ---------------------------------------------------------------- v1.6.1: clipping on a busy PC, and right after the capture restarted
import subprocess as _sp  # noqa: E402
b = rec(); b.start(); time.sleep(6)
hogs = [_sp.Popen([sys.executable, "-c", "while 1: pass"]) for _ in range(6)]           # a game that takes the whole CPU
try:
    time.sleep(4); t_ = time.time(); c_ = b.save("busy", until=t_)
    e_ = b.clip_times[str(c_)] + core.probe(tools, c_)["duration"] - t_
finally:
    [h.kill() for h in hogs]
check("on a busy PC the clip still ends at the key press", -0.15 < e_ < 0.1, f"{e_ * 1000:+.0f} ms, saved after {time.time() - t_:.1f} s")
b.park(); left_ = len(b._segs()); c_ = b.save_parked("alt tab")
check("footage from before a capture restart can still be clipped", left_ > 3 and abs(core.probe(tools, c_)["duration"] - 5) < 1.2, core.probe(tools, c_)["duration"])
b.unpark(); check("and is cleaned up afterwards", not b.dir.exists())
from cclips_app.overlay import parse_combos, split_keys  # noqa: E402
check("keys with spaces, commas or nothing between them", split_keys("w a s d") == split_keys("W,A, S,D") == split_keys("wasd") == list("WASD") and split_keys("SHIFT Q|f1") == ["SHIFT", "Q", "|", "F1"])
check("combos with spaces or commas", parse_combos([dict(name="x", seq="a b ctrl + c")])[0][1] == parse_combos([dict(name="x", seq="A,B,CTRL+C")])[0][1] == [["A"], ["B"], ["CTRL", "C"]])

# a cclips that is closed by force must not leave its recorder running
code_ = f"""import sys, os, time; sys.path.insert(0, {str(Path(__file__).parent)!r})
from cclips_app import core, recorder
s = core.Settings(); s.update(fps=30, encoder='libx264', buffer_dir={str(Path(home) / "stray")!r})
b = recorder.ReplayBuffer(core.find_tools(s), s); b.start(); print('pid', b.proc.pid, b.aproc.pid, flush=True); os._exit(1)"""
r_ = subprocess.run([sys.executable, "-c", code_], stdout=subprocess.PIPE, text=True); pids_ = [int(x) for x in r_.stdout.split()[1:]]
alive_ = lambda p: Path(f"/proc/{p}/stat").exists() and Path(f"/proc/{p}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"  # noqa: E731
was_ = [alive_(p) for p in pids_]; b = rec(); b.start()
n_ = core.stop_strays(Path(home) / "stray" / "cclips_buffer"); time.sleep(1)
check("recorders left by a crashed cclips are found and stopped", len(pids_) == 2 and n_ == sum(was_) >= 1 and not any(map(alive_, pids_)) and b.running, (was_, n_))
b.stop()

print("\nALL PASSED" if ok_all else "\nSOME FAILED")
sys.exit(0 if ok_all else 1)
