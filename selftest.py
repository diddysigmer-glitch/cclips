import subprocess
"""Headless engine self-test. Uses synthetic sources, never touches your desktop.
Run:  python selftest.py   (needs ffmpeg + ffprobe on PATH or in ./ffmpeg)"""
import os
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

print("\nALL PASSED" if ok_all else "\nSOME FAILED")
sys.exit(0 if ok_all else 1)
