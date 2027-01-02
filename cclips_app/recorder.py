"""Replay buffer: ffmpeg records rolling 1 s MPEG-TS pieces; saving a clip feeds the newest ones back through ffmpeg
as ONE continuous stream (stream copy, so it is instant and every frame keeps its exact time). Desktop audio and mic
are kept as two separate audio tracks so the editor can mix them.

Picture and sound are recorded by two separate ffmpeg processes. Inside one process ffmpeg 7+ pauses whichever input runs
ahead until the other catches up; for a live screen that means lost frames (bursts of 5 frames, then 300 ms of nothing).
Both stamp their data with the same wall clock (seconds since `t_zero`), so they line up exactly when a clip is joined.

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
PENDING = ".cclips_pending"     # hidden folder inside the clips folder: clips whose overlay is still being drawn
BORN = time.time_ns()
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
    for f in [f for g in ("seg_*.ts", "aud_*.ts", "join_*.ts") for f in folder.glob(g)] + [folder / MARKER, folder / "list.txt"]:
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
    n = core.stop_strays(root)
    if n:
        errors.append(f"{n} recorder process{'es' if n > 1 else ''} from an earlier cclips that did not close properly {'were' if n > 1 else 'was'} still running and slowing your PC down. Stopped.")
        time.sleep(0.5)                          # let go of their files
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
        try:                                     # a session this very run has started (replay turned on right after launch) is in use
            _, pid, born = d.name.split("_")
            if int(pid) == os.getpid() and int(born) >= BORN:
                continue
        except ValueError:
            pass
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
        return ["-c:v", "libx265", "-preset", "ultrafast", "-x265-params", f"log-level=error:keyint={g}:min-keyint={g}:scenecut=0:bframes=0"] + (rate if abr else ["-crf", q]) + tag
    return ["-c:v", "libx264", "-preset", "veryfast", "-bf", "0"] + (rate if abr else ["-crf", q]) + ["-g", g, "-sc_threshold", "0"]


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
        self.aproc: subprocess.Popen | None = None     # the sound recorder
        self._alog = None
        self._aepoch = 0              # goes up when the set of sound sources changes, so tracks never get mixed up
        self._afails: list = []
        self.notes: list[str] = []    # things the app should put in the log
        self.t_zero = 0.0
        self._lead = 0.0
        self.clip_times: dict = {}    # saved file -> wall clock time of its first frame (0 = unknown)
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
        self.bad_gpu = False          # the picture made on the graphics card does not look like the screen
        self._off_color = 0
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

    def gpu_path(self) -> str:
        """How pictures travel: "nvenc" or "amf" when they never leave the graphics card, "" when the CPU converts their colours.
        NVIDIA's encoder takes the captured picture as it is. AMD's refused it on a real PC (ffmpeg 9.1), so there AMD's own converter
        on the card (vpp_amf) turns it into the format the encoder wants. If a card refuses, _diagnose goes back to the CPU way."""
        s, geom = self.s, self.s.get("display_geom")
        h = int(s.get("max_height") or 0)
        if not (IS_WIN and not TEST_SOURCE and s.get("gpu_direct", True) and s["capture"] == "ddagrab"
                and not (s.get("capture_source") == "window" and s.get("window_title"))):
            return ""
        enc = real_encoder(s)
        if enc.endswith("_nvenc") and (not h or (geom and geom[3] <= h)):
            return "nvenc"
        if enc.endswith("_amf") and core.filter_has_option(self.tools.ffmpeg, "vpp_amf", "color_profile"):
            return "amf"
        return ""

    def gpu_direct(self) -> bool:
        return bool(self.gpu_path())

    def cpu_time(self) -> float:
        """Processor seconds the running recorder processes have used."""
        return sum(core.cpu_time(getattr(p, "_handle", None), p.pid) for p in (self.proc, self.aproc) if p and p.poll() is None)

    def by_updates(self) -> bool:
        return bool(IS_WIN and not TEST_SOURCE and self.s["capture"] == "ddagrab" and not (self.s.get("capture_source") == "window" and self.s.get("window_title"))
                    and core.filter_has_option(self.tools.ffmpeg, "ddagrab", "dup_frames"))

    def needs_tick(self) -> bool:
        """True when a completely still screen has to be nudged into giving one frame. A still screen needs no frames (the picture is
        the same anyway), so this is only for starting, for the moment of a save, and every few seconds so that no backlog builds up.
        While anything moves, a game for example, it is never true."""
        if not self.running or self._stop.is_set() or not self.by_updates():
            return False
        quiet = time.time() - self._moved
        return quiet > (0.12 if self.hurry else 4.0)

    @property
    def hurry(self) -> bool:
        """Somebody is waiting for a picture right now: the recorder has just started, or a clip is being saved."""
        return bool(self._busy or self.stats["frame"] < 1)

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
            src = f"ddagrab=output_idx={int(s.get('display_index', 0))}:draw_mouse={m}"
            if self.by_updates():
                # Let the screen set the pace. Asked for a fixed rate, ffmpeg sleeps between frames, and Windows' 15.6 ms timer turns
                # 120 fps into 66. Waiting for screen updates gives every frame the monitor shows; `fps` then thins them out before
                # anything is copied. Measured on a 240 Hz display: 66 frames a second the old way, 200 this way.
                src += f":framerate={max(240, fps * 2)}:dup_frames=0,fps={fps}"
            else:
                src += f":framerate={fps}"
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

    def build_cmd(self) -> list:
        s, ff, fps = self.s, self.tools.ffmpeg, int(self.s["fps"])
        direct = self.gpu_path()
        cmd = [ff, "-hide_banner", "-loglevel", "warning", "-nostats", "-progress", "pipe:1", "-y"]
        cmd += ["-filter_complex_threads", "1" if direct else "2"] + self._video_input()
        # Shift the picture onto the shared clock but keep the capture's own even spacing. The offset is the smallest delay seen
        # so far between a frame's stamp and the real time, so ffmpeg's slow first frame does not count.
        vf = ["settb=1/90000", f"setpts='st(0,(RTCTIME/1000000-{self.t_zero:.6f})/TB-(PTS-STARTPTS));"
                               "st(1,if(eq(N,0),ld(0),min(ld(1),ld(0))));PTS-STARTPTS+ld(1)'"]
        mh = int(s["max_height"])
        size = f"w=-2:h='trunc(min({mh},ih)/2)*2':" if mh else "w='trunc(iw/2)*2':h='trunc(ih/2)*2':"
        tags = "setparams=range=tv:color_primaries=bt709:color_trc=bt709:colorspace=bt709"
        if direct == "amf":
            vf += [f"vpp_amf={size}format=nv12:scale_type=bicubic:color_profile=bt709:in_color_range=full:out_color_range=studio", tags]
        if not direct:
            # HD video is BT.709 everywhere; saying so (and converting that way) keeps colours true to the game
            vf.append(f"scale={size}flags=bicubic:out_color_matrix=bt709:out_range=tv")
            vf.append("format=" + ("nv12" if s["encoder"] not in ("libx264", "libx265") else "yuv420p"))
            vf.append(tags)
        cmd += ["-filter_complex", f"[0:v]{','.join(vf)}[v]", "-map", "[v]"]
        cmd += venc_args(s, fps, self.SEG, ff) + ["-r", str(fps)] + fps_mode_args(ff)
        return cmd + ["-force_key_frames", f"expr:gte(t,n_forced*{self.SEG})", "-f", "segment", "-segment_time", str(self.SEG),
                      "-segment_format", "mpegts", "-segment_start_number", "0", str(self.dir / "seg_%06d.ts")]

    def build_audio_cmd(self, start_number: int = 0) -> tuple[list, list]:
        """The sound recorder: every source on its own track, plus a Mix track first. ([], []) when nothing is recorded."""
        s, ff = self.s, self.tools.ffmpeg
        cmd = [ff, "-hide_banner", "-loglevel", "warning", "-nostats", "-y", "-copyts"]
        clock = ["-use_wallclock_as_timestamps", "1"]
        shift: list = []              # per input: how its own stamps become "seconds since t_zero"
        labels, idx = [], 0
        self._stop_feeders()
        for key, label, freq in (("desktop_audio", "Desktop", 440), ("mic_audio", "Mic", 880)):
            dev = s.get(key)
            if TEST_SOURCE:
                cmd += [*clock, "-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate=48000,arealtime"]
            elif not dev:
                continue
            elif dev.startswith("loop:"):
                fd = LoopbackFeeder(dev)
                try:
                    args = fd.prepare()
                    cmd += args
                    shift.append(f"PTS-STARTPTS+{fd.t0 - self.t_zero:.6f}/TB")      # an unbroken stream that starts at fd.t0
                except LoopbackError as e:
                    fd.stop()
                    self._stop_feeders()
                    raise RecorderError(str(e), f"{dev} {e}")
                self.feeders.append(fd)
            elif IS_WIN:
                # blocks of 50 ms are stamped when they are complete, so their sound began 50 ms earlier
                cmd += [*core.tq_args(ff), *clock,
                        "-f", "dshow", "-audio_buffer_size", "50", "-i", f"audio={dev}"]
            else:
                cmd += [*core.tq_args(ff), *clock, "-f", "pulse", "-i", dev]
            if len(shift) == len(labels):
                late = 0.05 if IS_WIN and not TEST_SOURCE else 0.0
                shift.append(f"PTS-{self.t_zero + late:.6f}/TB")
            labels.append((label, idx))
            idx += 1
        if not labels:
            return [], []
        fc, first = [], max(int((time.time() - self.t_zero) * 48000), 0)
        for n, (_, i) in enumerate(labels):
            vol = int(s.get("desktop_vol" if labels[n][0] == "Desktop" else "mic_vol", 100))
            vol_f = f",volume={vol / 100:.2f}" if vol != 100 else ""
            fc.append(f"[{i}:a]asetpts={shift[n]},aresample=48000:async=1:first_pts={first},aformat=channel_layouts=stereo{vol_f}[a{n}]")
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
        cmd += ["-filter_complex", ";".join(fc)]
        if mixed:
            cmd += ["-map", "[amix]"]
        for o in outs:
            cmd += ["-map", o]
        cmd += ["-c:a", "aac", "-b:a", f"{int(s['audio_kbps'])}k", "-ar", "48000", "-f", "segment", "-segment_time", "1",
                "-segment_format", "mpegts", "-segment_format_options", "flush_packets=1",
                "-segment_start_number", str(start_number), str(self.dir / f"aud_{self._aepoch:02d}_%06d.ts")]
        return cmd, names

    # -- lifecycle ----------------------------------------------------------------
    def _priority(self) -> str:
        p = str(self.s.get("recorder_prio", "auto"))
        # The game always comes first. "Above normal" pushed games and their mouse handling aside (lower fps, a jumpy cursor).
        return "normal" if p == "auto" else p

    def start(self):
        if self.running:
            return
        _wipe(self.dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.t_zero = time.time()
        cmd = self.build_cmd()
        self._log = open(self.log_path, "wb")
        prio = self._priority()
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=self._log, creationflags=NOWIN | core.prio_flags(prio))
        core.tie(self.proc)
        core.lower_priority(self.proc, prio)
        self.t_start = self._moved = time.time()
        self._frozen = ""
        self.stats = dict(frame=0, dup=0, drop=0, speed=0.0, fps=0.0)
        self._stop.clear()
        threading.Thread(target=self._read_progress, args=(self.proc,), daemon=True).start()
        try:
            self._start_audio()
        except RecorderError:
            self._kill()
            _wipe(self.dir)
            raise
        # started = real frames are arriving, not just "the process has not died yet"
        deadline = time.time() + (7 if self.gpu_path() == "amf" else 15)          # do not wait long for a card that will not do it
        while self.stats["frame"] < 1 and self.proc.poll() is None and time.time() < deadline:
            time.sleep(0.05)
        if self.proc.poll() is not None or self.stats["frame"] < 1:
            died = self.proc.poll() is not None
            self._kill()
            log = self.log_path.read_text(errors="replace")
            _wipe(self.dir)
            raise RecorderError("ffmpeg stopped right after starting." if died else "The capture started but no picture arrived.",
                                log or ("no video from " + str(self.s.get("capture"))))
        if self.aproc and self.aproc.poll() is not None:       # a sound device that cannot be opened shows up by now
            log = self._audio_log()
            self._kill()
            _wipe(self.dir)
            raise RecorderError("The sound recorder stopped right after starting.", log)
        self._stop.clear()
        threading.Thread(target=self._janitor, daemon=True).start()

    def _start_audio(self, start_number: int = 0):
        cmd, self.labels = self.build_audio_cmd(start_number)
        if not cmd:
            return
        self._alog = open(data_dir() / "recorder_sound.log", "wb")
        prio = "above" if self._priority() == "above" else "normal"     # only when chosen by hand
        self.aproc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=self._alog,
                                      creationflags=NOWIN | core.prio_flags(prio))
        core.tie(self.aproc)
        for f in self.feeders:
            f.serve()
        t = time.time()
        while time.time() - t < 1.0 and self.aproc.poll() is None:
            time.sleep(0.05)

    def _audio_log(self) -> str:
        try:
            return (data_dir() / "recorder_sound.log").read_text(errors="replace")[-3000:]
        except OSError:
            return ""

    def _stop_audio(self, wait: float = 0.0):
        p, self.aproc = self.aproc, None
        if p and p.poll() is None:
            try:
                if wait:
                    p.stdin.write(b"q")
                    p.stdin.flush()
                    p.wait(wait)
            except Exception:  # noqa: BLE001
                pass
            if p.poll() is None:
                try:
                    p.kill()
                    p.wait(2)
                except Exception:  # noqa: BLE001
                    pass
        self._stop_feeders()
        try:
            self._alog and self._alog.close()
        except OSError:
            pass

    def _mend_audio(self):
        """A headset was unplugged or a device hiccuped: the picture keeps recording, only the sound recorder is restarted."""
        if self.aproc is None or self.aproc.poll() is None or self._stop.is_set():
            return
        now = time.time()
        self._afails = [t for t in self._afails if now - t < 60] + [now]
        log, before = self._audio_log(), list(self.labels)
        self._stop_audio()
        if len(self._afails) > 6:
            self.notes.append("Sound recording keeps failing, so clips have no sound until replay is turned off and on. " + log[-200:])
            return
        if len(self._afails) > 1:
            fix = self._diagnose(log, audio_only=True)
            fix and self.notes.append(fix)
        nums = [int(f.stem.split("_")[2]) for f in self.dir.glob(f"aud_{self._aepoch:02d}_*.ts")]
        try:
            want = self.build_audio_cmd()[1]           # which tracks will there be now?
            if want != before:
                self._aepoch, nums = self._aepoch + 1, []
            self._start_audio(max(nums, default=-1) + 1)
            self.rec_from is not None and self._mark()
        except RecorderError as e:
            self.notes.append(f"Sound could not be restarted: {e}")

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
        self._stop_audio()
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

    def _diagnose(self, log: str, audio_only: bool = False) -> str | None:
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
        if audio_only:
            return None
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
        self._stop_audio(wait=3)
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
                    try:                       # sound pieces older than the oldest picture piece
                        old = next(f.stat().st_mtime for f in segs if _idx(f) >= cutoff) - self.SEG - 6
                        for f in self.dir.glob("aud_*.ts"):
                            f.stat().st_mtime < old and f.unlink()
                    except (OSError, StopIteration):
                        pass
            self._mend_audio()
            if n % 5 == 0 and float(self.s.get("min_free_gb") or 0) > 0:
                need = float(self.s["min_free_gb"])
                if self.rec_from is not None:      # writing the finished recording needs room for a second copy
                    need += sum(f.stat().st_size for f in segs if f.exists()) / 1024 ** 3
                if disk_free_gb(self.dir) < need:
                    self.low_disk = True
            if not self._frozen and self.by_updates() and 3.0 < time.time() - self._moved < 12.0:
                try:
                    before = self._moved
                    if core.screen_is_moving(self.s.get("display_geom")) and self._moved == before:
                        self._frozen = "the screen was moving but no video arrived"
                except Exception:  # noqa: BLE001
                    pass
            # When the screen sets the pace, a new picture only comes when something changed, so a stuck one is rare: look less often,
            # because each look starts ffmpeg.
            if n in (5, 9, 13) and self.gpu_path() == "amf" and not self._frozen:
                try:
                    self._color_check(segs)
                except Exception:  # noqa: BLE001
                    pass
            if n % (16 if self.by_updates() else 4) == 0 and not self._frozen:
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
        # When the screen sets the pace, silence can simply mean that nothing moved. It is a freeze only if the real screen is
        # moving (see _janitor) or if even the nudges bring nothing.
        limit = 12.0 if self.by_updates() else self.stall_after
        why = f"no new video for {int(quiet)} s" if quiet >= limit else self._frozen
        if not why:
            return None
        self._kill()
        self._stop.set()
        return f"STALL: capture froze, {why}. Restarting the capture."

    def _color_check(self, segs: list):
        """The first seconds after starting: does the picture made on the graphics card look like the screen? A card can accept
        everything and still deliver green or black. Twice clearly different = use the standard path."""
        if len(segs) < 2:
            return
        # last frame of the newest finished piece, next to the screen right now
        real, own = core.mean_color(core.screen_sample(self.s.get("display_geom"), True)), core.mean_color(self._thumb(segs[-2], "bgra", True))
        if not real or not own or max(real) < 12:             # exclusive fullscreen can look black from outside: no verdict
            return
        if max(abs(a - b) for a, b in zip(real, own)) > 55:
            self._off_color += 1
            if self._off_color >= 2:
                self.bad_gpu, self._frozen = True, "the picture made on the graphics card did not look like the screen"

    def _thumb(self, seg: Path, fmt: str = "gray", last: bool = False) -> bytes:
        r = subprocess.run([self.tools.ffmpeg, "-v", "error", "-i", str(seg), *([] if last else ["-frames:v", "1"]), "-an", "-vf",
                            f"scale=64:36:flags=area,format={fmt}", "-f", "rawvideo", "-"], capture_output=True,
                           creationflags=NOWIN | core.prio_flags("idle"), timeout=10)
        size = 64 * 36 * (4 if fmt == "bgra" else 1)
        return r.stdout[-size:] if last else r.stdout[:size]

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
    def _length(self, segs: list, until: float) -> float:
        """How long these pieces are when they are cut at the wall clock time `until`."""
        full = len(segs) * self.SEG
        if not until or not self.t_zero:
            return full
        try:
            began = self.t_zero + self._starts_at(segs[0]) + 0.001 + self._lead - 1.4
        except RuntimeError:
            return full
        return min(full, max(until - began, 0.5))

    def _ffmpeg_join(self, segs: list, out: Path, skip_bad=False, until: float = 0.0):
        """All picture pieces go through one pipe, so their timestamps stay continuous: no hitch where two pieces meet.
        The sound comes from its own file; both carry the same clock, so cutting both at the first picture keeps them in sync."""
        sound, labels = self._sound_for(segs)
        cmd = [self.tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y"]
        cmd += ["-fflags", "+genpts+discardcorrupt"] if skip_bad else []
        cmd += ["-copyts", "-f", "mpegts", "-i", "pipe:0"]
        cmd += ["-f", "mpegts", "-i", str(sound), "-map", "0:v:0", "-map", "1:a?"] if sound else ["-map", "0:v:0"]
        cmd += ["-ss", f"{self._starts_at(segs[0]):.6f}", "-t", f"{self._length(segs, until):.3f}"]
        cmd += ["-c", "copy", "-bsf:a", "aac_adtstoasc", "-avoid_negative_ts", "make_zero"]
        if self.s.get("strip_metadata"):
            cmd += ["-map_metadata", "-1"]
        if self.s.get("codec") == "hevc" and out.suffix == ".mp4":
            cmd += ["-tag:v", "hvc1"]
        for i, label in enumerate(labels if sound else []):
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
            try:
                sound and sound.unlink()
            except OSError:
                pass
            err.seek(0)
            return code, err.read().decode("utf-8", "replace").strip()

    def _starts_at(self, seg: Path) -> float:
        """The first packet's decode time. Cutting any later (even between its decode and display time) loses a whole second."""
        r = run([self.tools.ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts_time,dts_time",
                 "-read_intervals", "%+#1", "-of", "csv=p=0", str(seg)], timeout=20)
        try:
            stamps = [float(x) for x in r.stdout.strip().splitlines()[0].split(",") if x and x != "N/A"]
            self._lead = max(stamps) - min(stamps)
            return min(stamps) - 0.001
        except (ValueError, IndexError):
            raise RuntimeError("A piece of the video could not be read.")

    def _sound_for(self, segs: list) -> tuple:
        """The sound recorded during these pieces as one file, and its track names. (None, []) without sound."""
        try:
            a, b = segs[0].stat().st_mtime - self.SEG - 3, segs[-1].stat().st_mtime + 4
            files = [(f.name, f) for f in self.dir.glob("aud_*.ts") if a <= f.stat().st_mtime <= b and f.stat().st_size > 0]
        except OSError:
            files = []
        if not files:
            return None, []
        files.sort()
        epoch = files[-1][0].split("_")[1]             # only the current set of tracks: mixing two sets would scramble them
        out = self.dir / f"join_{time.time_ns()}.ts"
        with open(out, "wb") as dst:
            for name, f in files:
                if name.split("_")[1] == epoch:
                    with open(f, "rb") as src:
                        shutil.copyfileobj(src, dst, 1 << 20)
        return out, self.labels

    def _write(self, segs: list, out_dir: str, kind: str, game: str = "", hold: bool = False, until: float = 0.0) -> Path:
        folder = Path(out_dir)
        final = folder
        if hold:                                 # the overlay is drawn first, then the clip appears (see overlay_burn)
            folder = folder / PENDING
        folder.mkdir(parents=True, exist_ok=True)
        hold and core.hide_path(folder)
        ext = ".mkv" if self.s.get("clip_format") == "mkv" else ".mp4"
        tmp = folder / f".cclips_{os.getpid()}_{time.time_ns()}{ext}"     # hidden until it is complete and checked
        want, best = self._length(segs, until), ""
        try:
            for attempt, bad in ((segs, False), (segs, True), (segs[:-1], True)):
                if not attempt:
                    continue
                code, best = self._ffmpeg_join(attempt, tmp, bad, until)
                d = self._duration(tmp) if code == 0 else 0.0
                if d > 0.3 and d >= min(want * 0.8, want - 1.5):
                    break
            else:
                if self._duration(tmp) <= 0.5:
                    raise RuntimeError("Saving failed: " + (best[-400:] or "the video file could not be written"))
            out = name_from_template(self.s.get("name_template") or "{game} {date} {time}", ext, final,
                                     game or self.s.get("window_title") or "", kind)
            if hold:
                out, n = folder / out.name, 2
                while out.exists():
                    out = folder / f"{Path(out.name).stem} {n}{ext}"
                    n += 1
            os.replace(tmp, out)
            return out
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass

    def _remember(self, out: Path, segs: list):
        """Real time of the clip's first frame, so the key and controller overlay can be drawn in exact sync."""
        try:
            # mpegts adds a fixed 1.4 s to every stamp (its default mux delay)
            self.clip_times[str(out)] = self.t_zero + self._starts_at(segs[0]) + 0.001 + self._lead - 1.4 if self.t_zero else 0.0
        except RuntimeError:
            self.clip_times[str(out)] = 0.0

    def _duration(self, f: Path) -> float:
        try:
            return float(core.probe(self.tools, str(f)).get("duration") or 0) if f.stat().st_size > 1024 else 0.0
        except Exception:  # noqa: BLE001
            return 0.0

    def _ends_at(self, seg: Path) -> float:
        """Wall clock time up to which this finished piece shows the game."""
        return self.t_zero + self._starts_at(seg) + 0.001 + self._lead - 1.4 + self.SEG

    def _finished_pieces(self, until: float = 0.0) -> list:
        """Every complete piece, up to and including the one that shows the moment `until`. Normally that is the piece being written
        now. On a busy PC the recorder can be a few seconds behind the game: then it waits until the recording has really got there,
        because a clip that ends before the key press has lost the very thing it was made for."""
        segs = self._segs()
        if not segs:
            return []
        cur, deadline = _idx(segs[-1]), time.time() + self.SEG + 1.5
        last_chance = time.time() + 20
        while self.running and time.time() < min(deadline, last_chance):
            segs = self._segs()
            if segs and _idx(segs[-1]) > cur:
                done = [f for f in segs if _idx(f) < _idx(segs[-1])]
                try:
                    behind = until - self._ends_at(done[-1]) if until and self.t_zero else 0.0
                except (RuntimeError, OSError):
                    behind = 0.0
                if behind > 0.02:
                    cur, deadline = _idx(segs[-1]), time.time() + self.SEG + 3.0       # one more piece, as long as they keep coming
                    continue
                if self.aproc:                   # sound arrives a moment after the picture: let the last bit come in
                    time.sleep(max(0.0, min(done[-1].stat().st_mtime + 0.6 - time.time(), 0.6)))
                return done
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

    def save(self, game: str = "", hold: bool = False, until: float = 0.0) -> Path:
        """Save the last `buffer_seconds` as a clip that ends at `until` (the key press; 0 = now). `game` is the focused window title."""
        until = until or time.time()
        if not self.running:
            raise RuntimeError("The replay buffer is not running.")
        self._begin()
        pin = None
        try:
            n = int(math.ceil(self.s["buffer_seconds"] / self.SEG)) + 1      # one more, because the last piece is cut at the key press
            with self._lock:
                have = self._segs()
                pin = max(_idx(have[-1]) - n, 0) if have else 0
                self._pins.append(pin)
            segs = [f for f in self._finished_pieces(until)[-n:] if f.exists() and f.stat().st_size > 0]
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
            out = self._write(tail, self.s["output_dir"], "clip", game, hold, until)
            self._remember(out, tail)
            self._last_saved = _idx(tail[-1])
            return out
        finally:
            self._end(pin)

    # -- after the capture stopped by itself (a game went full screen, alt-tab, a driver hiccup)
    def park(self):
        """Stop, but keep the footage for a while, so the moment before the interruption can still be clipped."""
        self._keep = True
        self.stop()

    def unpark(self):
        self._keep = False
        self._cleanup()

    def save_parked(self, game: str = "", hold: bool = False) -> Path:
        """The last `buffer_seconds` before the capture stopped."""
        n = int(math.ceil(self.s["buffer_seconds"] / self.SEG))
        segs = [f for f in self._segs() if f.stat().st_size > 0][-n:]
        if not segs:
            raise RuntimeError("Nothing was buffered before the capture restarted.")
        with self._lock:
            self._busy += 1
        try:
            out = self._write(segs, self.s["output_dir"], "clip", game, hold)
            self._remember(out, segs)
            return out
        finally:
            self._end()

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
            self._mark()

    def _mark(self):
        try:
            (self.dir / MARKER).write_text(json.dumps({"from": self.rec_from, "labels": self.labels, "game": self.rec_game}), "utf-8")
        except OSError:
            pass

    def stop_recording(self, game: str = "", hold_under: float = 0.0) -> Path:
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
            return self._finish(segs, game or self.rec_game, len(segs) * self.SEG < hold_under)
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

    def _finish(self, segs: list, game: str, hold: bool = False) -> Path:
        if not segs:
            raise NothingRecorded("Nothing was recorded.")
        try:
            out = self._write(segs, self.s["recordings_dir"], "recording", game, hold)
            self._remember(out, segs)
        except Exception as e:
            self._keep = True
            raise RuntimeError(f"{e}. The recording is not lost: cclips tries again the next time it opens.") from e
        try:
            (self.dir / MARKER).unlink()
        except OSError:
            pass
        return out


SESSION_ONLY = ("capture", "gpu_direct")      # fallbacks that must not stick: a login screen or alt-tab is not a broken PC
