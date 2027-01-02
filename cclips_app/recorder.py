"""Replay buffer: ffmpeg records rolling 2 s MPEG-TS segments; saving a clip concatenates
the newest ones into an MP4 (stream copy, so it is instant). Desktop audio and mic are kept
as two separate audio tracks so the editor can mix them."""
from __future__ import annotations

import math
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

from . import core
from .loopback import LoopbackError, LoopbackFeeder
from .core import IS_WIN, NOWIN, TEST_SOURCE, Tools, data_dir, disk_free_gb, foreground_title, fps_mode_args, name_from_template, run


def _idx(f: Path) -> int:
    return int(f.stem.split("_")[1])


class RecorderError(RuntimeError):
    def __init__(self, msg, log=""):
        super().__init__(msg)
        self.log = log


def venc_args(s: dict, fps: int, seg: int = 1) -> list:
    """Capture encoder arguments. The GOP equals one segment so every segment starts on a key frame."""
    e, q, g = s["encoder"], str(int(s["quality"])), str(fps * seg)
    hevc = s.get("codec") == "hevc"
    e = e.replace("h264_", "hevc_") if hevc and e.startswith("h264_") else e
    kb = int(s.get("video_kbps", 12000))
    abr = s.get("rate_control") == "bitrate"
    rate = ["-b:v", f"{kb}k", "-maxrate", f"{int(kb * 1.3)}k", "-bufsize", f"{kb * 2}k"]
    tag = ["-tag:v", "hvc1"] if hevc else []
    if e.endswith("_nvenc"):
        return ["-c:v", e, "-preset", "p3", "-tune", "ll", "-bf", "0"] + (["-rc", "vbr"] + rate if abr else ["-rc", "vbr", "-cq", q, "-b:v", "0"]) + ["-g", g] + tag
    if e.endswith("_amf"):
        return ["-c:v", e, "-quality", "speed"] + (["-rc", "vbr_peak"] + rate if abr else ["-rc", "cqp", "-qp_i", q, "-qp_p", q, "-qp_b", q]) + ["-g", g] + tag
    if e.endswith("_qsv"):
        return ["-c:v", e] + (rate if abr else ["-global_quality", q]) + ["-g", g] + tag
    if hevc:
        return ["-c:v", "libx265", "-preset", "ultrafast", "-x265-params", f"log-level=error:keyint={g}:min-keyint={g}:scenecut=0"] + (rate if abr else ["-crf", q]) + tag
    return ["-c:v", "libx264", "-preset", "veryfast"] + (rate if abr else ["-crf", q]) + ["-g", g, "-sc_threshold", "0"]


class ReplayBuffer:
    def __init__(self, tools: Tools, settings: dict):
        self.tools = tools
        self.s = dict(settings)
        self.SEG = max(1, int(self.s.get("segment_len") or 1))    # seconds per segment (and per GOP)
        self.dir = Path(self.s["buffer_dir"]) if self.s.get("buffer_dir") else data_dir() / "buffer"
        self.low_disk = False
        self.log_path = data_dir() / "recorder.log"
        self.proc: subprocess.Popen | None = None
        self.labels: list[str] = []
        self.feeders: list = []
        self.changes: dict = {}       # settings auto-fix changed while starting
        self.rec_from: int | None = None   # first segment index of a running full recording
        self.rec_started = 0.0
        self._stop = threading.Event()
        self._hold = threading.Lock()
        self._log = None
        self.t_start = 0.0
        self._prog = (-1, -1, 0.0)    # (newest segment index, its size, when it last changed)
        self.stall_after = float(os.environ.get("CCLIPS_STALL_S", "8"))

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    # -- command ------------------------------------------------------------------
    def _stop_feeders(self):
        for f in getattr(self, "feeders", []):
            f.stop()
        self.feeders = []

    def _video_input(self) -> list:
        s, fps, m = self.s, int(self.s["fps"]), int(bool(self.s["draw_mouse"]))
        if TEST_SOURCE:
            return ["-re", "-f", "lavfi", "-i", f"testsrc2=size=1280x720:rate={fps}"]
        geom = s.get("display_geom")          # [x, y, w, h] in physical pixels, filled in by the UI
        if IS_WIN and s.get("capture_source") == "window" and s.get("window_title"):
            # Captures only that window (works for windowed/borderless games; overlays are not included)
            return ["-f", "gdigrab", "-rtbufsize", "512M", "-framerate", str(fps), "-draw_mouse", str(m),
                    "-i", f"title={s['window_title']}"]
        if IS_WIN and s["capture"] == "ddagrab":
            # DXGI Desktop Duplication: the best choice for fullscreen games and a whole monitor
            return ["-f", "lavfi", "-i",
                    f"ddagrab=output_idx={int(s.get('display_index', 0))}:framerate={fps}:draw_mouse={m},hwdownload,format=bgra"]
        if IS_WIN:
            a = ["-f", "gdigrab", "-rtbufsize", "512M", "-framerate", str(fps), "-draw_mouse", str(m)]
            if geom:
                a += ["-offset_x", str(geom[0]), "-offset_y", str(geom[1]), "-video_size", f"{geom[2]}x{geom[3]}"]
            return a + ["-i", "desktop"]
        disp = os.environ.get("DISPLAY", ":0.0")
        if geom:
            return ["-f", "x11grab", "-framerate", str(fps), "-draw_mouse", str(m),
                    "-video_size", f"{geom[2]}x{geom[3]}", "-i", f"{disp}+{geom[0]},{geom[1]}"]
        return ["-f", "x11grab", "-framerate", str(fps), "-draw_mouse", str(m), "-i", disp]

    def build_cmd(self) -> tuple[list, list]:
        s, ff, fps = self.s, self.tools.ffmpeg, int(self.s["fps"])
        cmd = [ff, "-hide_banner", "-loglevel", "warning", "-y"] + self._video_input()
        labels, idx = [], 1
        self._stop_feeders()
        for key, label, freq in (("desktop_audio", "Desktop", 440), ("mic_audio", "Mic", 880)):
            dev = s.get(key)
            if TEST_SOURCE:
                cmd += ["-re", "-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate=48000"]
            elif not dev:
                continue
            elif dev.startswith("loop:"):
                fd = LoopbackFeeder(dev)
                try:
                    cmd += fd.prepare()
                except LoopbackError as e:
                    fd.stop()
                    self._stop_feeders()
                    raise RecorderError(str(e), f"{dev} {e}")
                self.feeders.append(fd)
            elif IS_WIN:
                cmd += [*core.tq_args(ff), "-use_wallclock_as_timestamps", "1",
                        "-f", "dshow", "-audio_buffer_size", "50", "-i", f"audio={dev}"]
            else:
                cmd += [*core.tq_args(ff), "-f", "pulse", "-i", dev]
            labels.append((label, idx))
            idx += 1
        vf = []
        if int(s["max_height"]):
            vf.append(f"scale=-2:'trunc(min({int(s['max_height'])},ih)/2)*2'")
        vf.append("format=yuv420p")
        fc = [f"[0:v]{','.join(vf)}[v]"]
        for n, (_, i) in enumerate(labels):
            vol = int(s.get("desktop_vol" if labels[n][0] == "Desktop" else "mic_vol", 100))
            vol_f = f",volume={vol / 100:.2f}" if vol != 100 else ""
            fc.append(f"[{i}:a]aresample=48000:async=1:first_pts=0,aformat=channel_layouts=stereo{vol_f}[a{n}]")
        names = [l for l, _ in labels]
        mixed = len(labels) >= 2 and s.get("mix_track", True)
        outs = [f"[a{n}]" for n in range(len(labels))]
        if mixed:
            for n in range(len(labels)):            # each source feeds both the Mix track and its own track
                fc.append(f"[a{n}]asplit=2[m{n}][o{n}]")
            outs = [f"[o{n}]" for n in range(len(labels))]
            ins = "".join(f"[m{n}]" for n in range(len(labels)))
            norm = ":normalize=0" if core.filter_has_option(self.tools.ffmpeg, "amix", "normalize") else ""
            fc.append(f"{ins}amix=inputs={len(labels)}:duration=longest{norm},alimiter=limit=0.97[amix]")
            names = [core.MIX_TITLE] + names
        cmd += ["-filter_complex", ";".join(fc), "-map", "[v]"]
        if mixed:
            cmd += ["-map", "[amix]"]
        for o in outs:
            cmd += ["-map", o]
        cmd += venc_args(s, fps, self.SEG) + ["-r", str(fps)] + fps_mode_args(self.tools.ffmpeg)
        cmd += ["-force_key_frames", f"expr:gte(t,n_forced*{self.SEG})"]
        if labels:
            cmd += ["-c:a", "aac", "-b:a", f"{int(s['audio_kbps'])}k", "-ar", "48000"]
        cmd += ["-f", "segment", "-segment_time", str(self.SEG), "-segment_format", "mpegts",
                "-segment_start_number", "0", "-max_muxing_queue_size", "4096", str(self.dir / "seg_%06d.ts")]
        return cmd, names

    # -- lifecycle ----------------------------------------------------------------
    def start(self):
        if self.running:
            return
        shutil.rmtree(self.dir, ignore_errors=True)
        self.dir.mkdir(parents=True, exist_ok=True)
        cmd, self.labels = self.build_cmd()
        self._log = open(self.log_path, "wb")
        prio = str(self.s.get("recorder_prio", "below")) if hasattr(self, "s") else "below"
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                     stderr=self._log, creationflags=NOWIN | core.prio_flags(prio))
        core.lower_priority(self.proc, prio)
        self.t_start = time.time()
        self._prog = (-1, -1, self.t_start)
        for f in self.feeders:
            f.serve()
        time.sleep(1.6)
        if self.proc.poll() is not None:
            self._stop_feeders()
            self._log.close()
            self.proc = None
            log = self.log_path.read_text(errors="replace")
            raise RecorderError("ffmpeg stopped right after starting.", log)
        self._stop.clear()
        threading.Thread(target=self._janitor, daemon=True).start()

    def start_with_autofix(self, enabled=True) -> list[str]:
        """Start; on failure try to repair the settings (fallback encoder/capture/devices)."""
        notes: list[str] = []
        if IS_WIN and self.s.get("prefer_gpu", True) and self.s["encoder"] == "libx264" and not TEST_SOURCE:
            # Encoding on the CPU competes with the game and is the main cause of stutter in clips, so use the GPU when one works.
            from . import export as _ex
            hevc = self.s.get("codec") == "hevc"
            for e in _ex.encoder_choices(self.tools.ffmpeg, "hevc" if hevc else "h264"):
                if any(m in e for m in _ex.HW_MARKERS) and _ex.encoder_works(self.tools.ffmpeg, e):
                    self.s["encoder"] = self.changes["encoder"] = e.replace("hevc_", "h264_")
                    notes.append(f"Recording with your graphics card ({e}) instead of the CPU so the game stays smooth.")
                    break
        for _ in range(5):
            try:
                self.start()
                return notes
            except RecorderError as e:
                fix = self._diagnose(e.log) if enabled else None
                if not fix:
                    raise
                notes.append(fix)
        raise RecorderError("Could not start even after auto-fix attempts.", "\n".join(notes))

    def _diagnose(self, log: str) -> str | None:
        s = self.s
        if "tcp://127.0.0.1" in log and str(s.get("desktop_audio", "")).startswith("loop:"):
            dev = s["desktop_audio"]
            s["desktop_audio"] = ""
            self.changes["desktop_audio"] = ""
            return f"Recording the playback device '{dev[5:] or 'default'}' failed, so system audio was turned off. Pick Stereo Mix or a virtual cable instead."
        for key, name in (("desktop_audio", "Desktop audio"), ("mic_audio", "Microphone")):
            dev = s.get(key)
            if dev and dev in log:
                s[key] = ""
                self.changes[key] = ""
                return f"{name} device '{dev}' could not be opened, so it was disabled."
        if re.search(r"ddagrab|d3d11|hwdownload|hwaccel", log, re.I) and s["capture"] == "ddagrab":
            s["capture"] = "gdigrab"
            self.changes["capture"] = "gdigrab"
            return "Desktop Duplication capture (ddagrab) failed, switched to GDI capture."
        if s["encoder"] != "libx264" and re.search(
                r"nvenc|nvcuda|cuda|amf|qsv|unknown encoder|encoder.*not|openencodesession|libcuda|No capable devices", log, re.I):
            s["encoder"] = "libx264"
            self.changes["encoder"] = "libx264"
            if s.get("codec") == "hevc":      # software HEVC cannot keep up with live capture
                s["codec"] = "h264"
                self.changes["codec"] = "h264"
                return "Hardware encoder unavailable, switched to CPU (x264, H.264)."
            return "Hardware encoder unavailable, switched to CPU (x264)."
        if int(s["fps"]) > 30 and re.search(r"too many packets|buffer underflow|cannot keep up", log, re.I):
            s["fps"] = 30
            self.changes["fps"] = 30
            return "System could not keep up at 60 fps, lowered to 30 fps."
        return None

    def stop(self):
        self._stop.set()
        p = self.proc
        if p and p.poll() is None:
            try:
                p.stdin.write(b"q")
                p.stdin.flush()
            except Exception:
                pass
            try:
                p.wait(4)
            except subprocess.TimeoutExpired:
                p.kill()
        self.proc = None
        self._stop_feeders()
        try:
            self._log and self._log.close()
        except Exception:
            pass
        shutil.rmtree(self.dir, ignore_errors=True)

    def _janitor(self):
        keep = int(math.ceil(self.s["buffer_seconds"] / self.SEG)) + 3
        n = 0
        while not self._stop.wait(1.0):
            n += 1
            if n % 5 == 0 and self.s.get("min_free_gb"):
                free = disk_free_gb(self.dir)
                if free < float(self.s["min_free_gb"]):
                    self.low_disk = True
            if not self._hold.acquire(blocking=False):
                continue
            try:
                segs = sorted(self.dir.glob("seg_*.ts"))
                if segs:
                    cutoff = _idx(segs[-1]) - keep + 1
                    if self.rec_from is not None:
                        cutoff = min(cutoff, self.rec_from)
                    for f in segs:
                        if _idx(f) < cutoff:
                            try:
                                f.unlink()
                            except OSError:
                                pass
            finally:
                self._hold.release()

    def alive_error(self) -> str | None:
        """Call periodically; returns an error text if ffmpeg died on its own."""
        if self.proc is not None and self.proc.poll() is not None:
            code = self.proc.returncode
            self.proc = None
            tail = self.log_path.read_text(errors="replace")[-600:] if self.log_path.exists() else ""
            return f"Recorder stopped unexpectedly (exit {code}). {tail}"
        return self._stalled()

    def _stalled(self) -> str | None:
        """ffmpeg is alive but the capture froze (no new data in the newest segment): kill it so the app restarts it."""
        if self.proc is None or self.proc.poll() is not None or self._stop.is_set():
            return None
        now = time.time()
        try:
            segs = sorted(self.dir.glob("seg_*.ts"))
            cur = (_idx(segs[-1]), segs[-1].stat().st_size) if segs else (-1, -1)
        except (OSError, ValueError):
            return None
        if cur != self._prog[:2]:
            self._prog = (cur[0], cur[1], now)
            return None
        quiet = now - self._prog[2]
        limit = self.stall_after + (10 if cur[0] < 0 else 0)   # the first frame may take a moment
        if quiet < limit:
            return None
        p = self.proc
        self.proc = None
        try:
            p.kill()
            p.wait(3)
        except Exception:
            pass
        self._stop_feeders()
        return f"STALL: capture froze, no new video for {int(quiet)} s. Restarting the capture."

    # -- saving -------------------------------------------------------------------
    def _concat(self, segs: list, out_dir: str, kind: str, game: str = "") -> Path:
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        fmt = "mkv" if self.s.get("clip_format") == "mkv" else "mp4"
        out = name_from_template(self.s.get("name_template") or "{game} {date} {time}", f".{fmt}", out_dir,
                                 game or self.s.get("window_title") or "", kind)
        lst = self.dir / "list.txt"
        lst.write_text("".join("file '%s'\n" % str(f).replace("\\", "/").replace("'", "'\\''")
                               for f in segs), "utf-8")
        cmd = [self.tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "concat",
               "-safe", "0", "-i", str(lst), "-map", "0:v", "-map", "0:a?", "-c", "copy",
               "-bsf:a", "aac_adtstoasc", "-avoid_negative_ts", "make_zero"]
        if self.s.get("strip_metadata"):
            cmd += ["-map_metadata", "-1"]
        for i, label in enumerate(self.labels):
            cmd += [f"-metadata:s:a:{i}", f"title={label}", f"-metadata:s:a:{i}", f"handler_name={label}"]
        if fmt == "mp4":
            cmd += ["-movflags", "+faststart"]
        cmd += [str(out)]
        r = run(cmd)
        if not self._clip_ok(out, r):
            # auto-fix: rebuild the clip from the segments, repairing timestamps and skipping a damaged newest one
            try:
                out.unlink()
            except OSError:
                pass
            fix = list(cmd)
            fix[fix.index("-i"):fix.index("-i")] = ["-fflags", "+genpts+discardcorrupt"]
            if len(segs) > 1:
                lst.write_text("".join("file '%s'\n" % str(f).replace("\\", "/").replace("'", "'\\''")
                                       for f in segs[:-1]), "utf-8")
            r = run(fix)
            if not self._clip_ok(out, r):
                raise RuntimeError("Saving failed: " + (r.stderr.strip()[-400:] or "unknown error"))
        return out

    def _clip_ok(self, out: Path, r) -> bool:
        if r.returncode or not out.exists() or out.stat().st_size < 1024:
            return False
        try:
            return float(core.probe(self.tools, str(out)).get("duration") or 0) > 0.5
        except Exception:
            return False

    def save(self, game: str = "") -> Path:
        """Save the last `buffer_seconds` as a clip. `game` is the focused window title (for {game})."""
        if not self.running:
            raise RuntimeError("The replay buffer is not running.")
        with self._hold:
            n = int(math.ceil(self.s["buffer_seconds"] / self.SEG)) + 1
            # the newest segment is still being written (a truncated last frame would show up as a decode
            # error), so it is left out: the clip ends at most one second before the key press
            segs = [f for f in sorted(self.dir.glob("seg_*.ts"))[:-1][-n:] if f.stat().st_size > 0]
            if not segs:
                raise RuntimeError("Nothing buffered yet, try again in a couple of seconds.")
            return self._concat(segs, self.s["output_dir"], "clip", game)

    # -- full recordings (same capture process, segments are simply kept) ----------
    @property
    def recording(self) -> bool:
        return self.rec_from is not None

    def start_recording(self):
        if not self.running:
            raise RuntimeError("Start the replay buffer first.")
        segs = sorted(self.dir.glob("seg_*.ts"))
        self.rec_from = _idx(segs[-1]) if segs else 0
        self.rec_started = time.time()

    def stop_recording(self, game: str = "") -> Path:
        if self.rec_from is None:
            raise RuntimeError("No recording is running.")
        with self._hold:
            segs = [f for f in sorted(self.dir.glob("seg_*.ts"))[:-1]
                    if _idx(f) >= self.rec_from and f.stat().st_size > 0]
            self.rec_from = None
            if not segs:
                raise RuntimeError("Nothing was recorded.")
            return self._concat(segs, self.s["recordings_dir"], "recording", game)
