"""Replay buffer: ffmpeg records rolling 1 s MPEG-TS pieces; saving a clip feeds the newest ones back through ffmpeg
as ONE continuous stream (stream copy, so it is instant and every frame keeps its exact time). Desktop audio and mic
are kept as two separate audio tracks so the editor can mix them.

Safety rules:
- every start gets its own session folder, and only cclips' own files inside it are ever deleted;
- a clip is only made from fresh pieces. If the capture froze, it is restarted instead of saving old footage;
- a running recording survives a crash, a freeze, "Stop replay buffer" and even cclips being killed."""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from functools import lru_cache
from pathlib import Path

from . import core
from .core import IS_WIN, NOWIN, TEST_SOURCE, Tools, data_dir, disk_free_gb, fps_mode_args, name_from_template, run
from .loopback import LoopbackError, LoopbackFeeder

MARKER = "recording.json"       # written while a full recording runs, so it can be rescued after a crash
STALE_S = 10.0                  # never make a clip out of footage older than this


def _idx(f: Path) -> int:
    return int(f.stem.split("_")[1])


class RecorderError(RuntimeError):
    def __init__(self, msg, log=""):
        super().__init__(msg)
        self.log = log


# --------------------------------------------------------------------------- session folders
def buffer_root(settings: dict) -> Path:
    """The user's own folder is never used directly: cclips works in a sub-folder of it."""
    d = (settings.get("buffer_dir") or "").strip()
    return Path(d) / "cclips_buffer" if d else data_dir() / "buffer"


def _wipe(folder: Path) -> None:
    """Delete only what cclips itself wrote, then the folder if nothing else is left in it."""
    if not folder.is_dir():
        return
    for f in list(folder.glob("seg_*.ts")) + [folder / MARKER, folder / "list.txt"]:
        try:
            f.unlink()
        except OSError:
            pass
    try:
        folder.rmdir()
    except OSError:
        pass


def recover_sessions(tools: Tools, settings: dict, keep: Path | None = None) -> tuple[list, list]:
    """At launch: turn recordings left behind by a crash into files and clear old buffers. Returns (saved paths, errors)."""
    saved, errors = [], []
    root = buffer_root(settings)
    if not root.is_dir():
        return saved, errors
    if root == data_dir() / "buffer":
        for f in root.glob("seg_*.ts"):          # leftovers from cclips 1.2
            try:
                f.unlink()
            except OSError:
                pass
    for d in sorted(root.glob("session_*")):
        if not d.is_dir() or d == keep:
            continue
        m = d / MARKER
        if m.exists():
            try:
                info = json.loads(m.read_text("utf-8"))
                rb = ReplayBuffer(tools, settings)
                rb.dir, rb.labels, rb.rec_from = d, list(info.get("labels", [])), int(info.get("from", 0))
                saved.append(rb.salvage(info.get("game", "")))
                continue
            except NothingRecorded:
                pass
            except Exception as e:  # noqa: BLE001
                errors.append(f"An interrupted recording could not be rescued yet: {e}. Its pieces are still in {d}")
                continue
        _wipe(d)
    return saved, errors


class NothingRecorded(RuntimeError):
    pass


# --------------------------------------------------------------------------- encoder arguments
@lru_cache(maxsize=None)
def enc_help(ffmpeg: str, enc: str) -> str:
    r = run([ffmpeg, "-hide_banner", "-h", f"encoder={enc}"])
    return r.stdout + r.stderr


def _opt(ffmpeg: str, enc: str, names: tuple, value: str) -> list:
    """['-name', value] for the first spelling this ffmpeg build knows, else nothing."""
    h = enc_help(ffmpeg, enc) if ffmpeg else ""
    for n in names:
        if re.search(rf"^\s*-{re.escape(n)}\s", h, re.M):
            return [f"-{n}", value]
    return []


def real_encoder(s: dict) -> str:
    e = s["encoder"]
    return e.replace("h264_", "hevc_") if s.get("codec") == "hevc" and e.startswith("h264_") else e


def venc_args(s: dict, fps: int, seg: int = 1, ffmpeg: str = "") -> list:
    """Capture encoder arguments. The GOP equals one segment so every segment starts on a key frame."""
    e, q, g = real_encoder(s), str(int(s["quality"])), str(fps * seg)
    hevc = s.get("codec") == "hevc"
    kb = int(s.get("video_kbps", 12000))
    abr = s.get("rate_control") == "bitrate"
    rate = ["-b:v", f"{kb}k", "-maxrate", f"{int(kb * 1.3)}k", "-bufsize", f"{kb * 2}k"]
    tag = ["-tag:v", "hvc1"] if hevc else []
    if e.endswith("_nvenc"):
        return (["-c:v", e, "-preset", "p4", "-tune", "hq", "-bf", "0"]
                + _opt(ffmpeg, e, ("spatial-aq", "spatial_aq"), "1") + _opt(ffmpeg, e, ("forced-idr",), "1")
                + (["-rc", "vbr"] + rate if abr else ["-rc", "vbr", "-cq", q, "-b:v", "0"]) + ["-g", g] + tag)
    if e.endswith("_amf"):
        return (["-c:v", e, "-quality", "balanced"]
                + (["-rc", "vbr_peak"] + rate if abr else ["-rc", "cqp", "-qp_i", q, "-qp_p", q] + ([] if hevc else ["-qp_b", q]))
                + ["-g", g] + tag)
    if e.endswith("_qsv"):
        return (["-c:v", e, "-preset", "medium"] + _opt(ffmpeg, e, ("forced_idr",), "1")
                + (rate if abr else ["-global_quality", q]) + ["-g", g] + tag)
    if hevc:
        return ["-c:v", "libx265", "-preset", "ultrafast", "-x265-params", f"log-level=error:keyint={g}:min-keyint={g}:scenecut=0"] + (rate if abr else ["-crf", q]) + tag
    return ["-c:v", "libx264", "-preset", "veryfast"] + (rate if abr else ["-crf", q]) + ["-g", g, "-sc_threshold", "0"]


class ReplayBuffer:
    _last_motion_restart = 0.0         # shared: a wrong guess about a frozen picture must never cause a restart loop

    def __init__(self, tools: Tools, settings: dict):
        self.tools = tools
        self.s = dict(settings)
        self.SEG = max(1, int(self.s.get("segment_len") or 1))    # seconds per segment (and per GOP)
        self.dir = buffer_root(self.s) / f"session_{os.getpid()}_{time.time_ns()}"
        self.low_disk = False
        self.log_path = data_dir() / "recorder.log"
        self.proc: subprocess.Popen | None = None
        self.labels: list[str] = []
        self.feeders: list = []
        self.changes: dict = {}       # settings auto-fix changed while starting
        self.rec_from: int | None = None   # first segment index of a running full recording
        self.rec_started = 0.0
        self.rec_game = ""
        self._stop = threading.Event()
        self._lock = threading.RLock()     # guards the fields below and every deletion
        self._busy = 0                # saves in progress
        self._closed = False          # stop() was called: the last save cleans up
        self._keep = False            # a recording could not be written: keep its pieces for a later rescue
        self._pins: list = []         # segment indexes being read by a save; never deleted
        self._log = None
        self._frozen = ""             # set by the picture check
        self._last_saved = -1
        self.t_start = 0.0
        self.stats = dict(frame=0, dup=0, drop=0, speed=0.0, fps=0.0)
        self._moved = 0.0             # when the frame counter last went up
        self.stall_after = float(os.environ.get("CCLIPS_STALL_S", "4"))

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    # -- command ------------------------------------------------------------------
    def _stop_feeders(self):
        for f in self.feeders:
            f.stop()
        self.feeders = []

    def gpu_direct(self) -> bool:
        """Frames go from Desktop Duplication straight into the graphics card's encoder and never touch the CPU.
        NVIDIA only: AMD's encoder refused these frames on a real PC (ffmpeg 9.1), and the standard path held 60 fps there."""
        s, geom = self.s, self.s.get("display_geom")
        h = int(s.get("max_height") or 0)
        return bool(IS_WIN and not TEST_SOURCE and s.get("gpu_direct", True) and s["capture"] == "ddagrab"
                    and not (s.get("capture_source") == "window" and s.get("window_title"))
                    and real_encoder(s).endswith("_nvenc") and (not h or (geom and geom[3] <= h)))

    def _video_input(self) -> list:
        s, fps, m = self.s, int(self.s["fps"]), int(bool(self.s["draw_mouse"]))
        if TEST_SOURCE:
            return ["-re", "-f", "lavfi", "-i", os.environ.get("CCLIPS_TEST_VIDEO") or f"testsrc2=size=1280x720:rate={fps}"]
        geom = s.get("display_geom")          # [x, y, w, h] in physical pixels, filled in by the UI
        if IS_WIN and s.get("capture_source") == "window" and s.get("window_title"):
            # Captures only that window (works for windowed/borderless games; overlays are not included)
            return ["-f", "gdigrab", "-rtbufsize", "512M", "-framerate", str(fps), "-draw_mouse", str(m),
                    "-i", f"title={s['window_title']}"]
        if IS_WIN and s["capture"] == "ddagrab":
            # DXGI Desktop Duplication: the best choice for fullscreen games and a whole monitor
            src = f"ddagrab=output_idx={int(s.get('display_index', 0))}:framerate={fps}:draw_mouse={m}"
            return ["-f", "lavfi", "-i", src if self.gpu_direct() else src + ",hwdownload,format=bgra"]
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
        direct = self.gpu_direct()
        cmd = [ff, "-hide_banner", "-loglevel", "warning", "-nostats", "-progress", "pipe:1", "-y"] + self._video_input()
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
        fc = []
        if not direct:
            vf, mh = [], int(s["max_height"])
            size = f"w=-2:h='trunc(min({mh},ih)/2)*2':" if mh else "w='trunc(iw/2)*2':h='trunc(ih/2)*2':"
            # HD video is BT.709 everywhere; saying so (and converting that way) keeps colours true to the game
            vf.append(f"scale={size}flags=bicubic:out_color_matrix=bt709:out_range=tv")
            vf.append("format=" + ("nv12" if s["encoder"] not in ("libx264", "libx265") else "yuv420p"))
            vf.append("setparams=range=tv:color_primaries=bt709:color_trc=bt709:colorspace=bt709")
            fc.append(f"[0:v]{','.join(vf)}[v]")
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
        if fc:
            cmd += ["-filter_complex", ";".join(fc)]
        cmd += ["-map", "0:v:0" if direct else "[v]"]
        if mixed:
            cmd += ["-map", "[amix]"]
        for o in outs:
            cmd += ["-map", o]
        cmd += venc_args(s, fps, self.SEG, ff) + ["-r", str(fps)] + fps_mode_args(ff)
        cmd += ["-force_key_frames", f"expr:gte(t,n_forced*{self.SEG})"]
        if labels:
            cmd += ["-c:a", "aac", "-b:a", f"{int(s['audio_kbps'])}k", "-ar", "48000"]
        cmd += ["-f", "segment", "-segment_time", str(self.SEG), "-segment_format", "mpegts",
                "-segment_start_number", "0", "-max_muxing_queue_size", "4096", str(self.dir / "seg_%06d.ts")]
        return cmd, names

    # -- lifecycle ----------------------------------------------------------------
    def _priority(self) -> str:
        p = str(self.s.get("recorder_prio", "auto"))
        if p == "auto":      # with GPU encoding the recorder needs almost no CPU, but it must get it on time
            return "normal" if self.s["encoder"] == "libx264" else "above"
        return p

    def start(self):
        if self.running:
            return
        _wipe(self.dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        cmd, self.labels = self.build_cmd()
        self._log = open(self.log_path, "wb")
        prio = self._priority()
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=self._log, creationflags=NOWIN | core.prio_flags(prio))
        core.lower_priority(self.proc, prio)
        self.t_start = self._moved = time.time()
        self._frozen = ""
        self.stats = dict(frame=0, dup=0, drop=0, speed=0.0, fps=0.0)
        threading.Thread(target=self._read_progress, args=(self.proc,), daemon=True).start()
        for f in self.feeders:
            f.serve()
        # started = real frames are arriving, not just "the process has not died yet"
        deadline = time.time() + 15
        while self.stats["frame"] < 1 and self.proc.poll() is None and time.time() < deadline:
            time.sleep(0.05)
        if self.proc.poll() is not None or self.stats["frame"] < 1:
            died = self.proc.poll() is not None
            self._kill()
            log = self.log_path.read_text(errors="replace")
            _wipe(self.dir)
            raise RecorderError("ffmpeg stopped right after starting." if died else "The capture started but no picture arrived.",
                                log or ("no video from " + str(self.s.get("capture"))))
        self._stop.clear()
        threading.Thread(target=self._janitor, daemon=True).start()

    def _read_progress(self, proc):
        """ffmpeg reports its frame counter twice a second: the one reliable sign that new video is really being made."""
        last_f, last_t = 0, time.time()
        try:
            for raw in proc.stdout:
                k, _, v = raw.decode("ascii", "replace").strip().partition("=")
                try:
                    if k == "frame":
                        n, now = int(v), time.time()
                        if n > self.stats["frame"]:
                            self._moved = now
                        self.stats["frame"] = n
                        if now - last_t >= 1.0:
                            self.stats["fps"] = (n - last_f) / (now - last_t)
                            last_f, last_t = n, now
                    elif k == "dup_frames":
                        self.stats["dup"] = int(v)
                    elif k == "drop_frames":
                        self.stats["drop"] = int(v)
                    elif k == "speed":
                        self.stats["speed"] = float(v.rstrip("x") or 0)
                except ValueError:
                    pass
        except (OSError, ValueError):
            pass

    def _kill(self):
        p, self.proc = self.proc, None
        if p:
            try:
                p.kill()
                p.wait(3)
            except Exception:  # noqa: BLE001
                pass
        self._stop_feeders()
        try:
            self._log and self._log.close()
        except OSError:
            pass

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
        for _ in range(6):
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
        """Change one thing that explains the log. Capture changes are for this session only (see SESSION_ONLY)."""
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
        if self.gpu_direct():
            s["gpu_direct"] = self.changes["gpu_direct"] = False
            return "Direct GPU recording is not supported here, switched to the standard GPU path."
        if re.search(r"ddagrab|d3d11|hwdownload|hwaccel", log, re.I) and s["capture"] == "ddagrab":
            s["capture"] = self.changes["capture"] = "gdigrab"
            return "Desktop Duplication capture (ddagrab) failed, using GDI capture for now."
        if s["encoder"] != "libx264" and re.search(
                r"nvenc|nvcuda|cuda|amf|qsv|unknown encoder|encoder.*not|openencodesession|libcuda|No capable devices", log, re.I):
            s["encoder"] = self.changes["encoder"] = "libx264"
            if s.get("codec") == "hevc":      # software HEVC cannot keep up with live capture
                s["codec"] = self.changes["codec"] = "h264"
                return "Hardware encoder unavailable, switched to CPU (x264, H.264)."
            return "Hardware encoder unavailable, switched to CPU (x264)."
        if int(s["fps"]) > 30 and re.search(r"too many packets|buffer underflow|cannot keep up", log, re.I):
            s["fps"] = self.changes["fps"] = 30
            return "System could not keep up at 60 fps, lowered to 30 fps."
        return None

    def stop(self):
        """Stop capturing. A save that is still running finishes first; the last one out cleans up."""
        self._stop.set()
        p = self.proc
        if p and p.poll() is None:
            try:
                p.stdin.write(b"q")
                p.stdin.flush()
            except Exception:  # noqa: BLE001
                pass
            try:
                p.wait(4)
            except subprocess.TimeoutExpired:
                p.kill()
        self.proc = None
        self._stop_feeders()
        try:
            self._log and self._log.close()
        except OSError:
            pass
        with self._lock:
            self._closed = True
        self._cleanup()

    def _cleanup(self):
        with self._lock:
            if self._closed and not self._busy and not self._keep:
                _wipe(self.dir)

    def _segs(self) -> list:
        try:
            return sorted(self.dir.glob("seg_*.ts"), key=_idx)
        except (OSError, ValueError):
            return []

    def _janitor(self):
        n = 0
        while not self._stop.wait(1.0):
            n += 1
            keep = int(math.ceil(self.s["buffer_seconds"] / self.SEG)) + 4
            with self._lock:
                segs = self._segs()
                if segs:
                    cutoff = min([_idx(segs[-1]) - keep + 1] + self._pins + ([self.rec_from] if self.rec_from is not None else []))
                    for f in segs:
                        if _idx(f) < cutoff:
                            try:
                                f.unlink()
                            except OSError:
                                pass
            if n % 5 == 0 and float(self.s.get("min_free_gb") or 0) > 0:
                need = float(self.s["min_free_gb"])
                if self.rec_from is not None:      # writing the finished recording needs room for a second copy
                    need += sum(f.stat().st_size for f in segs if f.exists()) / 1024 ** 3
                if disk_free_gb(self.dir) < need:
                    self.low_disk = True
            if n % 4 == 0 and not self._frozen:
                try:
                    self._frozen = self._picture_check(segs)
                except Exception:  # noqa: BLE001 - a helper check must never hurt the recording
                    pass

    # -- health -------------------------------------------------------------------
    def alive_error(self) -> str | None:
        """Call periodically; returns an error text if ffmpeg died or stopped making new video."""
        if self.proc is not None and self.proc.poll() is not None:
            code = self.proc.returncode
            self._kill()
            self._stop.set()
            tail = self.log_path.read_text(errors="replace")[-600:] if self.log_path.exists() else ""
            return f"Recorder stopped unexpectedly (exit {code}). {tail}"
        if self.proc is None or self._stop.is_set():
            return None
        quiet = time.time() - self._moved
        why = f"no new video for {int(quiet)} s" if quiet >= self.stall_after else self._frozen
        if not why:
            return None
        self._kill()
        self._stop.set()
        return f"STALL: capture froze, {why}. Restarting the capture."

    def _thumb(self, seg: Path) -> bytes:
        r = subprocess.run([self.tools.ffmpeg, "-v", "error", "-i", str(seg), "-frames:v", "1", "-an", "-vf",
                            "scale=64:36:flags=area,format=gray", "-f", "rawvideo", "-"], capture_output=True,
                           creationflags=NOWIN | core.prio_flags("idle"), timeout=10)
        return r.stdout[:64 * 36]

    def _picture_check(self, segs: list) -> str:
        """Desktop Duplication can keep repeating one old picture while time runs on. If the recorded picture has not changed
        for several seconds but the real screen is moving, the capture is frozen. Costs nothing while the picture moves."""
        done = segs[:-1][-4:]
        if len(done) < 4 or self.s.get("capture_source") == "window":
            return ""
        sizes = [f.stat().st_size for f in done]
        if max(sizes) - min(sizes) > 0.15 * max(sizes):
            return ""
        if time.time() - ReplayBuffer._last_motion_restart < 60:
            return ""
        a, b = self._thumb(done[0]), self._thumb(done[-1])
        if len(a) != 64 * 36 or len(b) != len(a) or core.frames_differ(a, b, 2, 0.001):
            return ""
        if not core.screen_is_moving(self.s.get("display_geom")):
            return ""
        ReplayBuffer._last_motion_restart = time.time()
        return "the recorded picture was stuck while the screen kept moving"

    # -- saving -------------------------------------------------------------------
    def _ffmpeg_join(self, segs: list, out: Path, skip_bad=False):
        """All pieces go through one pipe, so the original timestamps stay continuous: no hitch where two pieces meet."""
        cmd = [self.tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y"]
        cmd += ["-fflags", "+genpts+discardcorrupt"] if skip_bad else []
        cmd += ["-f", "mpegts", "-i", "pipe:0", "-map", "0:v:0", "-map", "0:a?", "-c", "copy",
                "-bsf:a", "aac_adtstoasc", "-avoid_negative_ts", "make_zero"]
        if self.s.get("strip_metadata"):
            cmd += ["-map_metadata", "-1"]
        if self.s.get("codec") == "hevc" and out.suffix == ".mp4":
            cmd += ["-tag:v", "hvc1"]
        for i, label in enumerate(self.labels):
            cmd += [f"-metadata:s:a:{i}", f"title={label}", f"-metadata:s:a:{i}", f"handler_name={label}"]
        if out.suffix == ".mp4":
            cmd += ["-movflags", "+faststart"]
        with tempfile.TemporaryFile() as err:
            p = subprocess.Popen(cmd + [str(out)], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=err, creationflags=NOWIN)
            try:
                for f in segs:
                    with open(f, "rb") as src:
                        shutil.copyfileobj(src, p.stdin, 1 << 20)
            except (BrokenPipeError, OSError):
                pass
            finally:
                try:
                    p.stdin.close()
                except OSError:
                    pass
            code = p.wait()
            err.seek(0)
            return code, err.read().decode("utf-8", "replace").strip()

    def _write(self, segs: list, out_dir: str, kind: str, game: str = "") -> Path:
        folder = Path(out_dir)
        folder.mkdir(parents=True, exist_ok=True)
        ext = ".mkv" if self.s.get("clip_format") == "mkv" else ".mp4"
        tmp = folder / f".cclips_{os.getpid()}_{time.time_ns()}{ext}"     # hidden until it is complete and checked
        want, best = len(segs) * self.SEG, ""
        try:
            for attempt, bad in ((segs, False), (segs, True), (segs[:-1], True)):
                if not attempt:
                    continue
                code, best = self._ffmpeg_join(attempt, tmp, bad)
                d = self._duration(tmp) if code == 0 else 0.0
                if d > 0.3 and d >= min(want * 0.8, want - 1.5):
                    break
            else:
                if self._duration(tmp) <= 0.5:
                    raise RuntimeError("Saving failed: " + (best[-400:] or "the video file could not be written"))
            out = name_from_template(self.s.get("name_template") or "{game} {date} {time}", ext, folder,
                                     game or self.s.get("window_title") or "", kind)
            os.replace(tmp, out)
            return out
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass

    def _duration(self, f: Path) -> float:
        try:
            return float(core.probe(self.tools, str(f)).get("duration") or 0) if f.stat().st_size > 1024 else 0.0
        except Exception:  # noqa: BLE001
            return 0.0

    def _finished_pieces(self) -> list:
        """Every complete piece up to this very moment. Waits (about a second at most) for the one being written, so a clip
        ends at the key press and not before it."""
        segs = self._segs()
        if not segs:
            return []
        cur, deadline = _idx(segs[-1]), time.time() + self.SEG + 1.5
        while self.running and time.time() < deadline:
            segs = self._segs()
            if segs and _idx(segs[-1]) > cur:
                return [f for f in segs if _idx(f) <= cur]
            time.sleep(0.04)
        return segs[:-1] if self.running else segs       # after a stop the last piece is complete too

    def _begin(self):
        with self._lock:
            if self._closed:
                raise RuntimeError("The replay buffer is not running.")
            self._busy += 1

    def _end(self, pin=None):
        with self._lock:
            self._busy -= 1
            if pin is not None and pin in self._pins:
                self._pins.remove(pin)
        self._cleanup()

    def save(self, game: str = "") -> Path:
        """Save the last `buffer_seconds` as a clip. `game` is the focused window title (for {game})."""
        if not self.running:
            raise RuntimeError("The replay buffer is not running.")
        self._begin()
        pin = None
        try:
            n = int(math.ceil(self.s["buffer_seconds"] / self.SEG))
            with self._lock:
                have = self._segs()
                pin = max(_idx(have[-1]) - n, 0) if have else 0
                self._pins.append(pin)
            segs = [f for f in self._finished_pieces() if f.stat().st_size > 0]
            if self.s.get("fresh_clips"):
                segs = [f for f in segs if _idx(f) > self._last_saved]
            tail: list = []                     # only an unbroken run of pieces that ends right now
            for f in reversed(segs[-n:]):
                if tail and _idx(tail[0]) != _idx(f) + 1:
                    break
                tail.insert(0, f)
            if not tail:
                raise RuntimeError("Nothing new is buffered yet, try again in a couple of seconds.")
            if time.time() - tail[-1].stat().st_mtime > STALE_S + self.SEG:
                self._frozen = self._frozen or "the newest footage was too old to save"
                raise RuntimeError("The capture had frozen, so no old footage was saved. It is restarting now.")
            out = self._write(tail, self.s["output_dir"], "clip", game)
            self._last_saved = _idx(tail[-1])
            return out
        finally:
            self._end(pin)

    # -- full recordings (same capture process, segments are simply kept) ----------
    @property
    def recording(self) -> bool:
        return self.rec_from is not None

    def start_recording(self, game: str = ""):
        if not self.running:
            raise RuntimeError("Start the replay buffer first.")
        with self._lock:
            segs = self._segs()
            self.rec_from = _idx(segs[-1]) if segs else 0
            self.rec_started, self.rec_game = time.time(), game
            try:
                (self.dir / MARKER).write_text(json.dumps({"from": self.rec_from, "labels": self.labels, "game": game}), "utf-8")
            except OSError:
                pass

    def stop_recording(self, game: str = "") -> Path:
        """Write the recording to a file. If that fails its pieces are kept and rescued the next time cclips opens."""
        first = self.rec_from
        if first is None:
            raise RuntimeError("No recording is running.")
        self._begin()
        try:
            segs = [f for f in self._finished_pieces() if _idx(f) >= first and f.stat().st_size > 0]
            with self._lock:
                self._pins.append(first)
                self.rec_from = None
            return self._finish(segs, game or self.rec_game)
        finally:
            self._end(first)

    def salvage(self, game: str = "") -> Path:
        """Save what was recorded before the capture died. Call on a buffer that is no longer running."""
        first = self.rec_from or 0
        self.rec_from = None
        with self._lock:
            self._closed = True
            self._busy += 1
        try:
            segs = [f for f in self._segs() if _idx(f) >= first and f.stat().st_size > 0]
            return self._finish(segs, game or self.rec_game)
        finally:
            self._end()

    def _finish(self, segs: list, game: str) -> Path:
        if not segs:
            raise NothingRecorded("Nothing was recorded.")
        try:
            out = self._write(segs, self.s["recordings_dir"], "recording", game)
        except Exception as e:
            self._keep = True
            raise RuntimeError(f"{e}. The recording is not lost: cclips tries again the next time it opens.") from e
        try:
            (self.dir / MARKER).unlink()
        except OSError:
            pass
        return out


SESSION_ONLY = ("capture", "gpu_direct")      # fallbacks that must not stick: a login screen or alt-tab is not a broken PC
