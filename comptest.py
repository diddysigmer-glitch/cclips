"""Compressor test: runs every preset and every sensible mix of options through the real Compressor page on tricky source files.
Run:  python comptest.py   (needs ffmpeg)"""
import os
import sys
import tempfile
import time
from pathlib import Path

home = Path(tempfile.mkdtemp(prefix="cclips_comp_"))
os.environ.update(CCLIPS_HOME=str(home), CCLIPS_NO_INPUT="1")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication  # noqa: E402

from cclips_app import core, theme  # noqa: E402
from cclips_app.page_compress import PRESETS, CompressPage  # noqa: E402
from cclips_app.ui_common import Ctx  # noqa: E402

app = QApplication([])
theme.set_current(theme.resolve("Six"))
s = core.Settings()
T = core.find_tools(s)
ctx = Ctx(s, T)
page = CompressPage(ctx)
page.show()
ok_all = True


def check(name, cond, extra=""):
    global ok_all
    ok_all &= bool(cond)
    print(("PASS " if cond else "FAIL ") + name + (f"  [{extra}]" if extra else ""), flush=True)


def make(name, *args):
    out = home / "src" / name
    out.parent.mkdir(exist_ok=True)
    r = core.run([T.ffmpeg, "-y", "-v", "error", *args, str(out)])
    assert r.returncode == 0, r.stderr
    return str(out)


V = "testsrc2=size=1280x720:rate=60:duration=4,noise=alls=18:allf=t"
S = ["-f", "lavfi", "-i", "sine=440:duration=4:sample_rate=48000", "-f", "lavfi", "-i", "sine=880:duration=4:sample_rate=48000"]
clip = make("game clip, it's 100% ok.mp4", "-f", "lavfi", "-i", V, *S, "-filter_complex", "[1:a]asplit[x][d];[2:a]asplit[y][m];[x][y]amix=2[mix]", "-map", "0:v", "-map", "[mix]", "-map", "[d]", "-map", "[m]",
            "-c:v", "libx264", "-crf", "17", "-pix_fmt", "yuv420p", "-metadata:s:a:0", "title=Mix", "-metadata:s:a:0", "handler_name=Mix", "-metadata:s:a:1", "title=Desktop", "-metadata:s:a:1", "handler_name=Desktop", "-metadata:s:a:2", "title=Mic", "-metadata:s:a:2", "handler_name=Mic")
same = make("game clip, it's 100% ok.mkv", "-i", clip, "-map", "0", "-c", "copy")
silent = make("silent.mp4", "-f", "lavfi", "-i", V, "-c:v", "libx264", "-crf", "20", "-pix_fmt", "yuv420p")
odd = make("odd.mkv", "-f", "lavfi", "-i", "testsrc2=size=853x481:rate=30:duration=3", *S[:4], "-c:v", "libx264", "-pix_fmt", "yuv444p")
ten = make("ten bit.mkv", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=24:duration=3", "-c:v", "libx265", "-pix_fmt", "yuv420p10le", "-x265-params", "log-level=error")
tiny = make("already small.mp4", "-f", "lavfi", "-i", V, *S[:4], "-c:v", "libx264", "-crf", "42", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "48k", "-shortest")
vfr = make("phone vfr.mp4", "-f", "lavfi", "-i", "testsrc2=size=720x1280:rate=30:duration=4", *S[:4], "-vf", "select='not(mod(n\\,3))+lt(n\\,40)'", "-fps_mode", "vfr", "-c:v", "libx264", "-pix_fmt", "yuv420p")


def go(files, **kw):
    """Set the page up like a user would, press Compress, wait for the queue."""
    if "preset" in kw:
        page.preset.setCurrentText("Custom")
        page.preset.setCurrentText(kw.pop("preset"))
    for k, v in kw.items():
        w = getattr(page, k)
        if hasattr(w, "btns"):
            w.set(v)
            w.changed.emit(v)
        elif hasattr(w, "findData"):
            w.setCurrentIndex(w.findData(v))
            assert w.currentData() == v, (k, v)
        elif hasattr(w, "setText"):
            w.setText(v)
        elif hasattr(w, "setChecked"):
            w.setChecked(v)
        else:
            w.setValue(v)
    page.add_paths(files)
    before = {j.id for j in ctx.jobs.jobs}
    page.start()
    t = time.time()
    while ctx.jobs.active() and time.time() - t < 240:
        app.processEvents()
        time.sleep(0.01)
    js = [j for j in reversed(ctx.jobs.jobs) if j.id not in before]
    return [(j, core.probe(T, j.out) if j.status == "done" else None) for j in js]


def good(j, i, src, codec=None, tracks=None):
    a = core.probe(T, src)
    errs = core.run([T.ffmpeg, "-v", "error", "-i", j.out, "-f", "null", "-"]).stderr.strip() if i else "no file"
    return bool(i and not errs and abs(i["duration"] - a["duration"]) < 0.35 and (not codec or i["vcodec"] == codec) and (tracks is None or i["n_audio"] == tracks)), \
        (j.message[-200:] if not i else f"{core.fmt_size(a['size'])} -> {core.fmt_size(i['size'])} {i['vcodec']} {i['width']}x{i['height']} {i['fps']:.0f}fps audio={i['n_audio']} {errs[:120]}")


for name in PRESETS:
    if name != "Custom":
        (j, i), = go([clip], preset=name, out_dir=str(home / "out"))
        ok, info = good(j, i, clip, tracks=1)
        mb = PRESETS[name].get("mb")
        check(f"preset {name}", ok and (i["size"] <= mb * 1048576 if mb else i["size"] < Path(clip).stat().st_size), info)
page.preset.setCurrentText("Balanced")
for codec, box, ac in (("h264", "mkv", "aac"), ("hevc", "mkv", "opus"), ("av1", "mp4", "aac"), ("av1", "webm", "opus"), ("vp9", "webm", "opus"), ("vp9", "mkv", "aac"), ("vp9", "mp4", "aac")):
    (j, i), = go([clip], codec=codec, container=box, acodec=ac, rate="abr", kbps=1500, speed="veryfast", audio="mix")
    ok, info = good(j, i, clip, codec, 1)
    check(f"{codec} in {box} at 1500 kb/s", ok and Path(j.out).suffix == "." + box and i["size"] * 8 / i["duration"] < 2_600_000, info)
page.preset.setCurrentText("Balanced")
for mode, n in (("keep", 2), ("none", 0), ("mix", 1)):
    (j, i), = go([clip], audio=mode, container="mp4", codec="h264", speed="veryfast")
    check(f"audio {mode}", *good(j, i, clip, "h264", n))
for target, codec in ((0.5, "h264"), (1.0, "hevc"), (1.0, "av1"), (1.0, "vp9")):
    (j, i), = go([clip], codec=codec, container="mkv", rate="size", mb=target, res="auto", speed="veryfast", audio="mix")
    ok, info = good(j, i, clip, codec, 1)
    check(f"{target} MB with {codec}", ok and i["size"] <= target * 1048576 and i["size"] > target * 1048576 * 0.45, info)
page.preset.setCurrentText("Custom")
page.preset.setCurrentText("Balanced")
for src, label in ((silent, "no sound"), (odd, "odd size, 4:4:4"), (ten, "10 bit HEVC"), (vfr, "phone video with uneven frames")):
    (j, i), = go([src], speed="veryfast")
    check(label, *good(j, i, src, "h264"))
(j, i), = go([clip], res="480", fps=30)
check("480p and 30 fps", i and i["height"] == 480 and round(i["fps"]) == 30, good(j, i, clip)[1])
(j, i), = go([tiny], preset="High quality")
check("a file that is already small still gets smaller", i and i["size"] < Path(tiny).stat().st_size and round(i["fps"]) == 60, good(j, i, tiny)[1])
r = go([clip, same, silent], preset="Balanced", out_dir=str(home / "batch"))
check("batch: same names do not overwrite each other", len({j.out for j, _ in r}) == 3 and all(i for _, i in r), [Path(j.out).name for j, _ in r])
(j, i), = go([clip], out_dir="", name_t="{name}_compressed")
check("saved next to the original, which stays", Path(j.out).parent == Path(clip).parent and Path(clip).exists() and "_compressed" in j.out, Path(j.out).name)
page.add_paths([clip])
page.speed.setCurrentIndex(2); page.codec.set("av1"); page._codec_changed(); page.start()
t0 = time.time()
while not any(j.status == "running" for j in ctx.jobs.jobs) and time.time() - t0 < 10:
    app.processEvents()
time.sleep(0.5)
j = next(j for j in ctx.jobs.jobs if j.status == "running"); ctx.jobs.cancel(j.id)
while ctx.jobs.active() and time.time() - t0 < 30:
    app.processEvents(); time.sleep(0.01)
check("cancel stops it and leaves no half file", j.status == "cancelled" and not Path(j.out).exists(), j.status)
print("\nALL PASSED" if ok_all else "\nSOME FAILED", flush=True)
os._exit(0 if ok_all else 1)
