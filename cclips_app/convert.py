"""GIF maker and sound converter: the ffmpeg side. Works on any video, not only on cclips' own clips."""
from __future__ import annotations

import math
import os
import shutil
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path

from . import core, export

VIDEO_EXTS = (".mp4", ".mkv", ".mov", ".webm", ".avi", ".m4v", ".flv", ".ts", ".wmv", ".mpg", ".mpeg", ".3gp")
SOUND = {"mp3": ("libmp3lame", ".mp3"), "m4a": ("aac", ".m4a"), "wav": ("pcm_s16le", ".wav")}


def free_path(folder: Path, name: str, ext: str, taken=()) -> Path:
    out, n = folder / f"{name}{ext}", 2
    while out.exists() or out in taken:
        out = folder / f"{name} ({n}){ext}"
        n += 1
    return out


# ------------------------------------------------------------------ GIF
@dataclass
class Gif:
    src: str
    out: str
    start: float = 0.0
    length: float = 4.0
    width: int = 480            # 0 = like the video
    fps: int = 15
    speed: float = 1.0
    colors: int = 256
    smooth: bool = True         # dithering: smoother colours, bigger file
    boomerang: bool = False     # plays forwards, then backwards
    caption: str = ""
    max_mb: float = 0.0         # 0 = any size


def make_gif(tools, g: Gif, progress=lambda f: None, cancel: threading.Event | None = None) -> dict:
    """Two passes: the best palette for exactly these frames, then the GIF. With a size limit it shrinks until it fits."""
    cancel = cancel or threading.Event()
    info = core.probe(tools, g.src)
    if not info["has_video"]:
        raise RuntimeError("This file has no picture to make a GIF from.")
    length = min(g.length, max(info["duration"] - g.start, 0.1))
    if g.boomerang and length > 10:
        raise RuntimeError("Boomerang works for up to 10 seconds. Pick a shorter part.")
    width = min(g.width or info["width"], info["width"])
    fps = min(g.fps, max(info["fps"] * g.speed, 1))
    tmp = Path(tempfile.mkdtemp(prefix="cclips_gif_"))
    Path(g.out).parent.mkdir(parents=True, exist_ok=True)
    part, pal = tmp / "out.gif", tmp / "palette.png"
    cap = tmp / "caption.txt"
    cap.write_text(g.caption, "utf-8")
    total = max(length / g.speed * (2 if g.boomerang else 1), 0.01)
    limit, tries = g.max_mb * 1024 * 1024, 0
    try:
        while True:
            w = max(int(width) // 2 * 2, 2)
            vf = f"setpts=(PTS-STARTPTS)/{g.speed:.4f},fps={fps:.3f},scale={w}:-2:flags=lanczos"
            if g.caption.strip():
                font, size = export._font_path(), max(12, int(w * 0.07))
                lines = g.caption.count("\n") + 1
                size = min(size, int(w * 1.7 / max(max(len(x) for x in g.caption.split("\n")), 1)))
                vf += (f",drawtext={f'fontfile={chr(39)}{font}{chr(39)}:' if font else ''}textfile='{export._q(str(cap))}':expansion=none:reload=0:fontsize={size}:fontcolor=white:"
                       f"borderw={max(1, size // 10)}:bordercolor=black:x=(w-text_w)/2:y=h-text_h-{int(size * .5)}:line_spacing={size // 6 if lines > 1 else 0}")
            if g.boomerang:
                vf += ",split[f][b];[b]reverse[r];[f][r]concat=n=2:v=1"
            head = [tools.ffmpeg, "-hide_banner", "-y", "-ss", f"{g.start:.3f}", "-t", f"{length:.3f}", "-i", g.src]
            prog = ["-progress", "pipe:1", "-nostats"]
            lo, span = (0.0, 0.9) if not limit else (1 - 0.6 ** tries, 0.4 * 0.6 ** tries)
            export._run(head + ["-filter_complex", f"[0:v]{vf},palettegen=max_colors={g.colors}:stats_mode=diff[p]", "-map", "[p]", "-frames:v", "1", *prog, str(pal)],
                        total, lambda f: progress(lo + span * 0.3 * f), cancel)
            dither = "sierra2_4a" if g.smooth else "none"
            export._run(head + ["-i", str(pal), "-filter_complex", f"[0:v]{vf}[x];[x][1:v]paletteuse=dither={dither}:diff_mode=rectangle[v]", "-map", "[v]", "-loop", "0", *prog, str(part)],
                        total, lambda f: progress(lo + span * (0.3 + 0.7 * f)), cancel)
            size = part.stat().st_size
            tries += 1
            if not limit or size <= limit or tries >= 8 or (w <= 120 and fps <= 6):
                break
            need = limit / size                          # fewer pixels first; when that gets too small, fewer frames too
            if w > 240:
                width = max(w * max(math.sqrt(need) * 0.96, 0.5), 120)
            else:
                fps, width = max(fps * max(need ** 0.5 * 0.97, 0.6), 5), max(w * max(need ** 0.25 * 0.98, 0.7), 100)
        shutil.move(str(part), g.out)
        progress(1.0)
        return dict(size=size, width=w, fps=fps, met_target=not limit or size <= limit)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ------------------------------------------------------------------ sound
def track_plan(info: dict, which: str) -> list:
    """Which audio streams become files: [(stream indexes to mix, name suffix)]."""
    aud = info["audio"]
    if not aud:
        return []
    if which == "each" and len(aud) > 1:
        return [([a["index"]], f" ({a['title']})") for a in aud]
    if which in ("Desktop", "Mic"):
        hit = [a["index"] for a in aud if a["title"] == which]
        if hit:
            return [(hit, f" ({which})")]
    if info.get("mix_index") is not None:
        return [([info["mix_index"]], "")]
    return [([a["index"] for a in aud], "")]


def to_sound(tools, src: str, out: str, fmt: str = "mp3", kbps: int = 192, which: str = "mix", even: bool = False, start: float = 0.0, end: float = 0.0,
             progress=lambda f: None, cancel: threading.Event | None = None) -> dict:
    """Write the sound of a video as MP3, M4A or WAV. `which`: mix | each | Desktop | Mic. Extra files get the track's name added."""
    cancel = cancel or threading.Event()
    info = core.probe(tools, src)
    plan = track_plan(info, which)
    if not plan:
        raise RuntimeError("This video has no sound.")
    codec, ext = SOUND[fmt]
    if codec not in core.available_encoders(tools.ffmpeg):
        raise RuntimeError(f"This ffmpeg build cannot write {fmt.upper()} files. Update ffmpeg in Settings.")
    first, size, outs = Path(out), 0, []
    dur = max((end or info["duration"]) - start, 0.1)
    for n, (idx, suffix) in enumerate(plan):
        dst = first if not suffix else free_path(first.parent, first.stem + suffix, ext)
        af = "".join(f"[0:a:{i}]" for i in idx)
        if len(idx) > 1:
            norm = ":normalize=0" if core.filter_has_option(tools.ffmpeg, "amix", "normalize") else ""
            af += f"amix=inputs={len(idx)}:duration=longest{norm},alimiter=limit=0.95"
        else:
            af += "anull"
        af += (",loudnorm=I=-14:TP=-1.5:LRA=11" if even else "") + ",aresample=48000[a]"
        tmp = dst.with_name(f".cclips_{os.getpid()}_{n}{ext}")
        cmd = [tools.ffmpeg, "-hide_banner", "-y"] + (["-ss", f"{start:.3f}"] if start else []) + (["-t", f"{dur:.3f}"] if end else []) + ["-i", src, "-filter_complex", af, "-map", "[a]", "-vn", "-c:a", codec]
        cmd += [] if fmt == "wav" else ["-b:a", f"{kbps}k"]
        cmd += ["-metadata", f"title={dst.stem}", "-progress", "pipe:1", "-nostats", str(tmp)]
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            export._run(cmd, dur, lambda f, n=n: progress((n + f) / len(plan)), cancel)
            os.replace(tmp, dst)
        finally:
            tmp.unlink(missing_ok=True)
        size += dst.stat().st_size
        outs.append(str(dst))
    return dict(size=size, outs=outs)
