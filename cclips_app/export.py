"""Export engine: cut list + per-track audio mixing + optional two-pass target-size encode."""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import threading
from collections import deque
from functools import lru_cache
from dataclasses import dataclass, field

from . import core
from .core import NOWIN, filter_has_option, fps_mode_args, lower_priority, prio_flags, tie


class Cancelled(Exception):
    pass


@dataclass
class Track:
    index: int
    title: str = ""
    volume: float = 1.0       # 1.0 = 100 %
    offset_ms: int = 0        # positive = audio plays later
    enabled: bool = True
    mutes: list = field(default_factory=list)   # [(start, end)] source seconds where this track is silent (deleted audio blocks)


@dataclass
class Layer:
    """Text / picture / GIF placed on the finished (cut) timeline. Times are output seconds."""
    kind: str = "text"            # "text" | "image"
    text: str = "Text"
    path: str = ""                # image or GIF file
    color: str = "#ffffff"
    size: float = 0.08            # text: fraction of video height; image: fraction of video width
    x: float = 0.5                # centre, fraction of width
    y: float = 0.5                # centre, fraction of height
    start: float = 0.0
    end: float = 3.0
    outline: bool = True

    def to_dict(self):
        return dict(self.__dict__)

    @staticmethod
    def from_dict(d):
        return Layer(**{k: v for k, v in d.items() if k in Layer.__dataclass_fields__})


# codec / encoder tables ------------------------------------------------------------------------
ENCODERS = {
    "h264": ("libx264", "h264_nvenc", "h264_qsv", "h264_amf"),
    "hevc": ("libx265", "hevc_nvenc", "hevc_qsv", "hevc_amf"),
    "av1": ("libsvtav1", "libaom-av1", "av1_nvenc", "av1_qsv", "av1_amf"),
    "vp9": ("libvpx-vp9",),
}
DEFAULT_CRF = {"h264": 23, "hevc": 26, "av1": 32, "vp9": 32}
BPP_FLOOR = {"h264": 0.04, "hevc": 0.03, "av1": 0.025, "vp9": 0.03}   # bits per pixel per frame for auto resolution
HW_MARKERS = ("nvenc", "qsv", "amf")
CONTAINER_EXT = {"mp4": ".mp4", "mkv": ".mkv", "webm": ".webm"}


@lru_cache(maxsize=None)
def encoder_works(ffmpeg: str, enc: str) -> bool:
    """Real 1-frame test (hardware encoders are listed by ffmpeg even when no GPU can run them)."""
    r = core.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=black:s=256x144:d=0.2",
                  "-frames:v", "2", "-c:v", enc, "-f", "null", os.devnull], timeout=25)
    return r.returncode == 0


def encoder_choices(ffmpeg: str, vcodec: str) -> list:
    have = core.available_encoders(ffmpeg)
    return [e for e in ENCODERS.get(vcodec, ()) if e in have]


def resolve_encoder(ffmpeg: str, vcodec: str, choice: str = "auto", prefer_hw: bool = False) -> str:
    have = encoder_choices(ffmpeg, vcodec)
    if not have:
        raise RuntimeError(f"This ffmpeg build cannot encode {vcodec.upper()}.")
    if choice and choice != "auto" and choice in have:
        return choice
    soft = next((e for e in have if not any(m in e for m in HW_MARKERS)), None)
    if prefer_hw:
        for e in have:
            if any(m in e for m in HW_MARKERS) and encoder_works(ffmpeg, e):
                return e
    return soft or have[0]


def video_args(enc: str, vcodec: str, preset: str, mode: str, crf: int, kbps: float, container: str) -> list:
    """ffmpeg video codec arguments for constant quality (mode 'crf') or average bitrate ('abr')."""
    a = ["-c:v", enc]
    speed = {"veryfast": 0, "fast": 1, "medium": 2, "slow": 3}.get(preset, 2)
    hw = any(m in enc for m in HW_MARKERS)
    if enc in ("libx264", "libx265"):
        a += ["-preset", preset]
        if mode == "crf":
            a += ["-crf", str(crf)]
        if enc == "libx265":
            a += ["-x265-params", "log-level=error"]
    elif enc == "libsvtav1":
        a += ["-preset", str([10, 8, 7, 5][speed])]
        if mode == "crf":
            a += ["-crf", str(crf)]
    elif enc == "libaom-av1":
        a += ["-cpu-used", str([8, 6, 5, 4][speed])]
        if mode == "crf":
            a += ["-crf", str(crf), "-b:v", "0"]
    elif enc == "libvpx-vp9":
        a += ["-deadline", "good", "-cpu-used", str([5, 4, 3, 1][speed]), "-row-mt", "1"]
        if mode == "crf":
            a += ["-crf", str(crf), "-b:v", "0"]
    elif "nvenc" in enc:
        a += ["-preset", ["p2", "p4", "p5", "p6"][speed]]
        if mode == "crf":
            a += ["-rc", "vbr", "-cq", str(crf), "-b:v", "0"]
    elif "qsv" in enc:
        a += ["-preset", ["veryfast", "faster", "medium", "slow"][speed]]
        if mode == "crf":
            a += ["-global_quality", str(crf)]
    elif "amf" in enc:
        a += ["-quality", ["speed", "balanced", "balanced", "quality"][speed]]
        if mode == "crf":
            a += ["-rc", "cqp", "-qp_i", str(crf), "-qp_p", str(crf), "-qp_b", str(crf)]
    if mode == "abr":
        a += ["-b:v", f"{kbps:.0f}k"]
        if enc not in ("libsvtav1", "libaom-av1"):          # SVT-AV1 refuses a peak limit together with an average bitrate
            a += ["-maxrate", f"{kbps * 1.25:.0f}k", "-bufsize", f"{kbps * 1.5:.0f}k"]
    if vcodec == "hevc" and container == "mp4":
        a += ["-tag:v", "hvc1"]
    if not hw or vcodec != "av1":
        a += ["-pix_fmt", "yuv420p"]
    return a


@dataclass
class Job:
    src: str
    out: str
    segments: list                       # [(start, end), ...] in source seconds
    tracks: list                         # [Track]
    info: dict                           # from core.probe
    mix: bool = True                     # mix enabled tracks into one
    mode: str = "quality"                # "quality" | "size" | "bitrate"
    crf: int = 18
    preset: str = "medium"
    target_mb: float = 10.0
    audio_kbps: int = 0                  # 0 = auto
    height: str = "auto"                 # "auto" | "source" | "1080" ...
    fps_cap: int = 0                     # 0 = keep
    vcodec: str = "h264"                 # h264 | hevc | av1 | vp9
    encoder: str = "auto"                # auto | libx264 | h264_nvenc | ...
    container: str = "mp4"               # mp4 | mkv | webm
    acodec: str = "aac"                  # aac | opus
    bitrate_kbps: int = 8000             # mode "bitrate": video bitrate
    layers: list = field(default_factory=list)
    strip_metadata: bool = False
    master_gain: float = 1.0             # louder / quieter final audio (1.0 = unchanged)
    result: dict = field(default_factory=dict)


def active_tracks(job: Job) -> list:
    return [t for t in job.tracks if t.enabled]


def out_duration(job: Job) -> float:
    return sum(b - a for a, b in job.segments)


def make_plan(job: Job) -> dict:
    info, d = job.info, max(out_duration(job), 0.001)
    sh, sw = info["height"], info["width"]
    fps = min(info["fps"], job.fps_cap) if job.fps_cap else info["fps"]
    tr = active_tracks(job)
    n_out = 0 if not tr else (1 if job.mix else len(tr))
    plan = dict(duration=d, fps=fps, audio_tracks_out=n_out)

    total_kbps = job.target_mb * 1024 * 1024 * 8 * 0.96 / d / 1000   # 4 % safety margin
    if job.audio_kbps:
        ab = job.audio_kbps
    elif job.mode != "size":
        ab = 160 if job.acodec == "aac" else 128
    else:  # auto: keep audio transparent unless the budget is tight
        ab = 128 if total_kbps >= 1200 else 96 if total_kbps >= 600 else 64
    if n_out and total_kbps - ab * n_out < 150 and ab > 64:
        ab = 64
    vb = max(total_kbps - ab * n_out, 40.0)
    if job.mode == "bitrate":
        vb = float(job.bitrate_kbps)

    cands = sorted({h for h in (sh, 1440, 1080, 720, 480, 360, 240) if 0 < h <= sh}, reverse=True)
    if job.mode != "size" or job.height == "source" or not cands:
        h = sh
        if job.mode != "size" and job.height not in ("auto", "source"):
            h = min(int(job.height), sh)
    elif job.height == "auto":
        h = cands[-1]
        for c in cands:
            if vb * 1000 / ((sw * c / sh) * c * fps) >= BPP_FLOOR.get(job.vcodec, 0.04):    # bits per pixel per frame
                h = c
                break
    else:
        h = min(int(job.height), sh)
    plan.update(video_kbps=vb, audio_kbps=ab if n_out else 0, height=h,
                width=int(round(sw * h / sh / 2) * 2) if sh else sw)
    return plan


def _font_path() -> str:
    for f in ("C:/Windows/Fonts/segoeuib.ttf", "C:/Windows/Fonts/arialbd.ttf", "C:/Windows/Fonts/arial.ttf",
              "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
              "/System/Library/Fonts/Supplemental/Arial Bold.ttf"):
        if os.path.exists(f):
            return f.replace(":", "\\:")
    return ""


def _q(path: str) -> str:
    return path.replace("\\", "/").replace(":", "\\:")


def layer_input_args(job: Job) -> list:
    """Extra ffmpeg inputs (pictures / GIFs) in the order layer_graph numbers them (1, 2, ...)."""
    a: list = []
    for l in job.layers:
        if l.end > l.start and l.kind == "image":
            a += (["-ignore_loop", "0"] if l.path.lower().endswith(".gif") else ["-loop", "1"]) + ["-i", l.path]
    return a


def layer_graph(job: Job, plan: dict, layers: list, tmpdir: str):
    W, H, idx, cur, out = plan["width"], plan["height"], 1, "vb0", []
    for k, l in enumerate(layers):
        nxt = "vout" if k == len(layers) - 1 else f"vb{k + 1}"
        en = f"enable='between(t,{l.start:.3f},{l.end:.3f})'"
        if l.kind == "text":
            tf = os.path.join(tmpdir, f"layer{k}.txt")
            with open(tf, "w", encoding="utf-8") as fh:
                fh.write(l.text or " ")
            size = max(10, int(H * l.size))
            font = _font_path()
            box = f"borderw={max(1, size // 14)}:bordercolor=black@0.85:" if l.outline else ""
            out.append(f"[{cur}]drawtext={'fontfile=' + chr(39) + font + chr(39) + ':' if font else ''}"
                       f"textfile='{_q(tf)}':expansion=none:reload=0:fontsize={size}:fontcolor=0x{l.color.lstrip('#')}:{box}"
                       f"x={W}*{l.x:.4f}-text_w/2:y={H}*{l.y:.4f}-text_h/2:{en}[{nxt}]")
        else:
            w = max(8, int(W * l.size) // 2 * 2)
            out.append(f"[{idx}:v]scale={w}:-2,format=rgba,setpts=PTS-STARTPTS+{l.start:.3f}/TB[im{k}]")
            out.append(f"[{cur}][im{k}]overlay=x={W}*{l.x:.4f}-w/2:y={H}*{l.y:.4f}-h/2:{en}:eof_action=pass:shortest=1[{nxt}]")
            idx += 1
        cur = nxt
    return out, idx


def build_graph(job: Job, plan: dict, with_audio: bool, tmpdir: str = "") -> tuple[str, list]:
    info, ff = job.info, job.info.get("_ffmpeg", "ffmpeg")
    tr = active_tracks(job) if with_audio else []
    T, n, g, cin = len(tr), len(job.segments), [], []
    for i, (a, b) in enumerate(job.segments):
        L = b - a
        g.append(f"[0:v]trim=start={a:.6f}:end={b:.6f},setpts=PTS-STARTPTS[v{i}]")
        cin.append(f"[v{i}]")
        for k, t in enumerate(tr):
            off = t.offset_ms / 1000.0
            s, e = a - off, b - off
            f = f"[0:a:{t.index}]aformat=sample_rates=48000:channel_layouts=stereo"
            for ma, mb in t.mutes:
                if mb > a - off and ma < b - off:
                    f += f",volume=enable='between(t,{ma:.4f},{mb:.4f})':volume=0"
            if s < 0:
                f += (f",atrim=start=0:end={max(e, 0):.6f},asetpts=PTS-STARTPTS,"
                      f"adelay={int(round(-s * 1000))}:all=1")
            else:
                f += f",atrim=start={s:.6f}:end={e:.6f},asetpts=PTS-STARTPTS"
            f += f",apad=whole_dur={L:.6f},atrim=end={L:.6f},asetpts=PTS-STARTPTS"
            if abs(t.volume - 1) > 1e-3:
                f += f",volume={t.volume:.4f}"
            f += f"[a{k}_{i}]"
            g.append(f)
            cin.append(f"[a{k}_{i}]")
    outs = "[vc]" + "".join(f"[ac{k}]" for k in range(T))
    g.append("".join(cin) + f"concat=n={n}:v=1:a={T}{outs}")
    vf = []
    if plan["height"] != info["height"]:
        vf.append(f"scale=-2:{plan['height']}:flags=lanczos")
    if job.fps_cap and job.fps_cap < info["fps"] - 0.5:
        vf.append(f"fps={job.fps_cap}")
    vf.append("format=yuv420p")
    layers = [l for l in job.layers if l.end > l.start]
    g.append("[vc]" + ",".join(vf) + ("[vb0]" if layers else "[vout]"))
    if layers:
        g += layer_graph(job, plan, layers, tmpdir or tempfile.gettempdir())[0]
    maps: list = []
    gain = f",volume={job.master_gain:.4f}" if abs(job.master_gain - 1) > 1e-3 else ""
    if T:
        if job.mix and T > 1:
            ins = "".join(f"[ac{k}]" for k in range(T))
            if filter_has_option(ff, "amix", "normalize"):
                g.append(f"{ins}amix=inputs={T}:duration=longest:normalize=0{gain},alimiter=limit=0.95[aout]")
            else:
                g.append(f"{ins}amix=inputs={T}:duration=longest,volume={T * job.master_gain:.4f},alimiter=limit=0.95[aout]")
            maps = ["[aout]"]
        else:
            for k in range(T):
                g.append(f"[ac{k}]{gain.lstrip(',')}{',' if gain else ''}alimiter=limit=0.95[ao{k}]")
            maps = [f"[ao{k}]" for k in range(T)]
    return ";".join(g), maps


_PROGRESS_KEYS = {"frame", "fps", "bitrate", "total_size", "out_time_us", "out_time_ms", "out_time",
                  "dup_frames", "drop_frames", "speed", "progress"}


PRIORITY = "below"      # set from Settings by the main window: idle | below | normal
THREADS = 0             # 0 = let ffmpeg decide


def _run(cmd, total, cb, cancel: threading.Event):
    cmd = list(cmd)
    if THREADS and "-threads" not in cmd:
        cmd[-1:-1] = ["-threads", str(int(THREADS))]      # as an output option, so it limits the encoder
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            errors="replace", creationflags=NOWIN | prio_flags(PRIORITY), bufsize=1)
    tie(proc)
    lower_priority(proc, PRIORITY)
    tail = deque(maxlen=20)
    for line in proc.stdout:
        if cancel.is_set():
            proc.kill()
            proc.wait()
            raise Cancelled()
        line = line.strip()
        key, _, val = line.partition("=")
        if key in _PROGRESS_KEYS:
            if key in ("out_time_us", "out_time_ms"):
                try:
                    cb(min(max(int(val) / 1e6 / total, 0.0), 1.0))
                except ValueError:
                    pass
        elif line:
            tail.append(line)
            # ffmpeg can deadlock after these fatal errors with multi-stream graphs: kill it ourselves
            if "Error while filtering" in line or "Error submitting video frame" in line:
                proc.kill()
                proc.wait()
                raise RuntimeError("ffmpeg failed:\n" + "\n".join(list(tail)[-8:]))
    if proc.wait() != 0:
        raise RuntimeError("ffmpeg failed:\n" + "\n".join(list(tail)[-8:]))


def run_export(job: Job, ffmpeg: str, progress=lambda f: None, cancel: threading.Event | None = None) -> dict:
    cancel = cancel or threading.Event()
    job.info = dict(job.info, _ffmpeg=ffmpeg)
    if not job.segments:
        raise RuntimeError("Nothing to export: every segment was deleted.")
    if job.container == "webm" and job.vcodec not in ("vp9", "av1"):
        raise RuntimeError("WebM only holds VP9 or AV1 video. Pick one of those codecs, or use MP4 / MKV.")
    enc = resolve_encoder(ffmpeg, job.vcodec, job.encoder, prefer_hw=(job.encoder in ("auto", "") and job.mode != "size"))
    acodec = "opus" if job.container == "webm" else job.acodec
    if acodec == "opus" and "libopus" not in core.available_encoders(ffmpeg):
        acodec = "aac"
    plan = make_plan(job)
    plan["encoder"] = enc
    total = max(plan["duration"], 0.001)
    has_audio = bool(active_tracks(job))
    tmpdir = tempfile.mkdtemp(prefix="cclips_")
    layers_on = any(l.end > l.start for l in job.layers)
    base = [ffmpeg, "-hide_banner", "-y", "-i", job.src] + layer_input_args(job)
    prog = ["-progress", "pipe:1", "-nostats"]
    tail = ["-t", f"{total:.3f}"] if layers_on else []
    meta = ["-map_metadata", "-1"] if job.strip_metadata else []
    mov = ["-movflags", "+faststart"] if job.container == "mp4" else []
    os.makedirs(os.path.dirname(os.path.abspath(job.out)), exist_ok=True)
    try:
        def audio_args(maps):
            a = []
            for m in maps:
                a += ["-map", m]
            codec = ["-c:a", "libopus"] if acodec == "opus" else ["-c:a", "aac"]
            a += codec + ["-b:a", f"{plan['audio_kbps']}k", "-ar", "48000"]
            tr = active_tracks(job)
            titles = ["Mixed"] if (job.mix and len(tr) > 1) else [t.title for t in tr]
            for n, t in enumerate(titles):
                a += [f"-metadata:s:a:{n}", f"title={t or 'Audio'}", f"-metadata:s:a:{n}", f"handler_name={t or 'Audio'}"]
            return a

        def finish(size, **kw):
            progress(1.0)
            return dict(size=size, plan=plan, **kw)

        if job.mode in ("quality", "bitrate"):
            graph, maps = build_graph(job, plan, has_audio, tmpdir)
            plan["audio_kbps"] = plan["audio_kbps"] or (job.audio_kbps or 160)
            vmode = "crf" if job.mode == "quality" else "abr"
            cmd = base + ["-filter_complex", graph, "-map", "[vout]"] + video_args(
                enc, job.vcodec, job.preset, vmode, job.crf, plan["video_kbps"], job.container)
            cmd += (audio_args(maps) if maps else ["-an"]) + meta + mov + tail + prog + [job.out]
            _run(cmd, total, progress, cancel)
            return finish(os.path.getsize(job.out), met_target=True, attempts=0)

        # --- target size
        target = job.target_mb * 1024 * 1024
        vb = plan["video_kbps"]
        cfr = fps_mode_args(ffmpeg)   # both passes must see the same frame count (null muxer defaults to VFR)
        attempts = 0
        if enc == "libx264":          # two-pass, the most accurate route
            passlog = os.path.join(tmpdir, "pass")
            vgraph, _ = build_graph(job, plan, False, tmpdir)
            cmd1 = base + ["-filter_complex", vgraph, "-map", "[vout]"] + video_args(
                enc, job.vcodec, job.preset, "abr", 0, vb, job.container) + cfr
            cmd1 += ["-pass:v", "1", "-passlogfile:v", passlog, "-an"] + tail + prog + ["-f", "null", os.devnull]
            _run(cmd1, total, lambda f: progress(f * 0.35), cancel)
            if not any(n.startswith("pass") for n in os.listdir(tmpdir)):
                raise RuntimeError("First encoding pass produced no statistics.")
            graph, maps = build_graph(job, plan, has_audio, tmpdir)
            while True:
                cmd2 = base + ["-filter_complex", graph, "-map", "[vout]"] + video_args(
                    enc, job.vcodec, job.preset, "abr", 0, vb, job.container) + cfr
                cmd2 += ["-pass:v", "2", "-passlogfile:v", passlog]
                cmd2 += (audio_args(maps) if maps else ["-an"]) + meta + mov + tail + prog + [job.out]
                base_p = 0.35 + attempts * 0.05
                _run(cmd2, total, lambda f: progress(min(base_p + f * (0.65 - attempts * 0.05), 0.999)), cancel)
                size = os.path.getsize(job.out)
                if size <= target or attempts >= 3:
                    break
                vb *= target * 0.985 / size
                attempts += 1
        else:                         # single-pass average bitrate with automatic retries
            graph, maps = build_graph(job, plan, has_audio, tmpdir)
            while True:
                cmd = base + ["-filter_complex", graph, "-map", "[vout]"] + video_args(
                    enc, job.vcodec, job.preset, "abr", 0, vb, job.container) + cfr
                cmd += (audio_args(maps) if maps else ["-an"]) + meta + mov + tail + prog + [job.out]
                base_p = attempts * 0.2
                _run(cmd, total, lambda f: progress(min(base_p + f * (1 - base_p), 0.999)), cancel)
                size = os.path.getsize(job.out)
                if size <= target or attempts >= 4:
                    break
                vb *= target * 0.97 / size
                attempts += 1
        plan["video_kbps"] = vb
        return finish(size, met_target=size <= target, attempts=attempts)
    except BaseException:
        try:
            os.remove(job.out)
        except OSError:
            pass
        raise
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
