"""Draws the recorded inputs into a finished clip. The clip is saved clean and at once; this runs afterwards as a queue job."""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from PySide6.QtGui import QImage, QPainter

from . import core, export
from .inputs import EMPTY, InputLog
from .overlay import OverlayRenderer
from .recorder import PENDING


def publish(pending: Path) -> Path:
    """Move a clip out of the hidden folder to where the user sees it."""
    out = _free(pending.parent.parent / pending.name)
    os.replace(pending, out)
    try:
        pending.parent.rmdir()                      # only works when it is empty
    except OSError:
        pass
    return out


def publish_all(folders) -> list:
    """After a crash or when quitting: clips whose overlay never got finished appear without it. Nothing is ever lost."""
    out = []
    for d in folders:
        p = Path(d) / PENDING
        for f in sorted(p.iterdir()) if p.is_dir() else ():
            try:
                if f.name.startswith("."):
                    f.unlink()                      # a half-drawn overlay
                elif f.suffix.lower() in core.CLIP_EXTS:
                    out.append(str(publish(f)))
            except OSError:
                pass
        try:
            p.rmdir()
        except OSError:
            pass
    return out


def finish(tools, pending: str, *a, keep_clean: bool = False, **k) -> dict:
    """Draw the overlay into a hidden clip, then publish it. Whatever happens, a playable clip ends up in the clips folder."""
    src = Path(pending)
    try:
        clean = None
        if keep_clean:
            clean = src.with_name(f"{src.stem} (no overlay){src.suffix}")
            shutil.copyfile(src, clean)
        try:
            burn(tools, str(src), *a, **k)
        finally:
            clean and clean.exists() and publish(clean)
        out = publish(src)
        return dict(size=out.stat().st_size, out=str(out), problem="")
    except Exception as e:  # noqa: BLE001
        out = publish(src)
        if isinstance(e, export.Cancelled):
            return dict(size=out.stat().st_size, out=str(out), problem="")
        return dict(size=out.stat().st_size, out=str(out), problem=str(e) or type(e).__name__)


GENTLE = 4.0            # times real time while replay is on


def _thread_priority(level: int) -> None:
    """Of the thread that draws the overlay (Windows): -2 lowest, 0 normal."""
    if core.IS_WIN:
        try:
            import ctypes
            k = ctypes.WinDLL("kernel32")
            k.GetCurrentThread.restype, k.SetThreadPriority.argtypes = ctypes.c_void_p, [ctypes.c_void_p, ctypes.c_int]
            k.SetThreadPriority(k.GetCurrentThread(), level)
        except OSError:
            pass


def burn(tools, src: str, t0: float, log: InputLog, cfg: dict, progress=lambda f: None, cancel: threading.Event | None = None,
         quality: int = 18, keep_clean: bool = False, gentle=lambda: False) -> dict:
    """`t0` is the wall clock time of the clip's first frame. Replaces `src` when done; on any problem the clean clip stays."""
    cancel = cancel or threading.Event()
    src_p = Path(src)
    info = core.probe(tools, src)
    W, H, dur = info["width"], info["height"], info["duration"]
    fps = min(info["fps"], 60.0)
    fps = round(fps) if abs(fps - round(fps)) < 0.02 else fps
    if cfg.get("controller", True) and not any(st[4]["on"] for st in log.s):
        if not (cfg.get("keyboard", True) or cfg.get("mouse", True)):
            raise RuntimeError("No controller was connected, so there was nothing to draw.")
        cfg = dict(cfg, controller=False)                          # no controller, no greyed-out picture of one
    rd = OverlayRenderer(cfg, H / 1080)
    spots = rd.place(W, H)
    if not spots:
        return dict(size=src_p.stat().st_size)
    aw, ah = max(g["w"] for g, _, _ in spots), sum(g["h"] for g, _, _ in spots)          # all groups travel in one picture, stacked
    codec = info["vcodec"] if info["vcodec"] in export.ENCODERS else "h264"
    enc = export.resolve_encoder(tools.ffmpeg, codec, "auto", prefer_hw=True)
    ext = src_p.suffix.lower()
    op = max(min(cfg.get("opacity", 92), 100), 10) / 100
    fade = f"colorchannelmixer=rr={op}:gg={op}:bb={op}:aa={op}," if op < 1 else ""        # premultiplied, so every channel
    chain, cur, y = [f"[1:v]{fade}scale=out_color_matrix=bt709:out_range=tv,format=yuva420p,split={len(spots)}" + "".join(f"[s{i}]" for i in range(len(spots)))], "0:v", 0
    for i, (g, x, top) in enumerate(spots):
        chain.append(f"[s{i}]crop={g['w']}:{g['h']}:0:{y}[g{i}]")
        chain.append(f"[{cur}][g{i}]overlay={x}:{top}:alpha=premultiplied:eof_action=repeat:format=yuv420[o{i}]")
        cur, y = f"o{i}", y + g["h"]
    titles = {a["index"]: a["title"] for a in info["audio"]}
    if info.get("mix_index") is not None:
        titles[info["mix_index"]] = core.MIX_TITLE
    fd, tmp = tempfile.mkstemp(prefix=".cclips_ov_", suffix=ext, dir=src_p.parent)          # hidden until it is complete
    os.close(fd)
    # While replay is on you are probably in a game: low priority, three threads, and no faster than GENTLE times real time.
    calm = bool(gentle())
    few = ["-threads", "3"] if calm else []
    prio = "below" if calm else export.PRIORITY
    cmd = [tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostats", "-y", *(["-filter_complex_threads", "2"] if calm else []), *few, "-i", src, "-f", "rawvideo", "-pix_fmt", "rgba",
           "-video_size", f"{aw}x{ah}", "-framerate", str(fps), "-i", "pipe:0", "-filter_complex", ";".join(chain), "-map", f"[{cur}]", "-map", "0:a?"]
    cmd += export.video_args(enc, codec, "fast", "crf", max(quality - 1, 12), 0, ext.lstrip(".")) + ["-c:a", "copy", "-t", f"{dur:.3f}"]
    for i, t in titles.items():
        cmd += [f"-metadata:s:a:{i}", f"title={t}", f"-metadata:s:a:{i}", f"handler_name={t}"]
    cmd += (["-movflags", "+faststart"] if ext == ".mp4" else []) + (["-threads", str(export.THREADS)] if export.THREADS else few) + [tmp]
    try:
        with tempfile.TemporaryFile() as err:
            pr = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=err, creationflags=core.NOWIN | core.prio_flags(prio))
            core.tie(pr)
            core.lower_priority(pr, prio)
            _thread_priority(-1 if calm else 0)
            clock = time.time()
            img, last, data = QImage(aw, ah, QImage.Format_RGBA8888_Premultiplied), None, b""
            warm = t0 - 1.5                                        # run in, so history and combos from just before the clip are right
            while warm < t0:
                rd.step(warm, log.at(warm) or EMPTY)
                warm += 1 / 60
            n, total = 0, int(dur * fps) + 2
            seen = log.t[0] if log.t else 0.0
            idx = 0
            try:
                while n < total:
                    if cancel.is_set():
                        pr.kill()
                        raise export.Cancelled()
                    t = t0 + n / fps
                    # every change since the last frame counts, so a tap shorter than one frame still shows
                    while idx < len(log.t) and log.t[idx] <= t:
                        if log.t[idx] > max(t0, seen):
                            rd.step(log.t[idx], log.s[idx])
                        idx += 1
                    held = log.at(t) or EMPTY
                    rd.step(t, (held[0], held[1], held[2], 0, held[4]))
                    sig = rd.signature()
                    if sig != last:
                        img.fill(0)
                        p = QPainter(img)
                        top = 0
                        for g, _x, _y in spots:
                            p.save()
                            p.translate(0, top)
                            p.setClipRect(0, 0, g["w"], g["h"])
                            rd.paint(p, g)
                            p.restore()
                            top += g["h"]
                        p.end()
                        data, last = bytes(img.constBits()), sig
                    pr.stdin.write(data)
                    n += 1
                    if calm and n % 4 == 0:
                        time.sleep(min(max(0.0, clock + n / (fps * GENTLE) - time.time()), 0.25))
                    if n % 15 == 0:
                        if calm and not gentle():
                            calm = False                       # replay was turned off: finish quickly
                        progress(min(n / total, 0.99))
                pr.stdin.close()
            except (BrokenPipeError, OSError):
                pass
            finally:
                try:
                    pr.stdin.close()
                except OSError:
                    pass
            code = pr.wait()
            err.seek(0)
            log_txt = err.read().decode("utf-8", "replace").strip()
        new = core.probe(tools, tmp) if code == 0 else None
        if not new or abs(new["duration"] - dur) > max(0.5, dur * 0.02) or new["n_audio"] != info["n_audio"]:
            raise RuntimeError("The overlay could not be added, so your clip stays as it was. " + log_txt[-300:])
        out = src_p
        if keep_clean:
            out = _free(src_p.with_name(f"{src_p.stem} (overlay){src_p.suffix}"))
            os.replace(tmp, out)
        else:
            for k in range(8):
                try:
                    os.replace(tmp, src_p)
                    break
                except OSError:                                    # open in a player right now
                    if k == 7:
                        out = _free(src_p.with_name(f"{src_p.stem} (overlay){src_p.suffix}"))
                        os.replace(tmp, out)
                    time.sleep(0.5)
        progress(1.0)
        return dict(size=out.stat().st_size, out=str(out))
    finally:
        _thread_priority(0)
        try:
            os.unlink(tmp)
        except OSError:
            pass


def _free(p: Path) -> Path:
    n, q = 2, p
    while q.exists():
        q = p.with_name(f"{p.stem} {n}{p.suffix}")
        n += 1
    return q
