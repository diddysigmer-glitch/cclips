"""cclips core: settings, ffmpeg discovery/download, probing, devices, helpers."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

APP = "cclips"
VERSION = "1.6.1"
UPDATE_REPO = "diddysigmer-glitch/cclips"     # fixed: updates only ever come from this GitHub repo
# Discord Rich Presence: the Application ID from https://discord.com/developers/applications. Put yours here to switch it on for everyone.
DISCORD_APP_ID = "1588821967300067454"
IS_WIN = sys.platform.startswith("win")
IS_MAC = sys.platform == "darwin"
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0) if IS_WIN else 0
# Developer switch: record synthetic lavfi sources instead of the real desktop.
TEST_SOURCE = bool(os.environ.get("CCLIPS_TEST"))


# --------------------------------------------------------------------------- paths
def app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


def asset(name: str) -> Path:
    """Bundled resource (works from source and from a PyInstaller build)."""
    base = Path(getattr(sys, "_MEIPASS", app_dir()))
    for d in (base / "assets", app_dir() / "assets"):
        if (d / name).exists():
            return d / name
    return base / "assets" / name


def data_dir() -> Path:
    if os.environ.get("CCLIPS_HOME"):
        base = Path(os.environ["CCLIPS_HOME"])
    elif IS_WIN:
        base = Path(os.environ.get("APPDATA") or Path.home()) / APP
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / APP
    base.mkdir(parents=True, exist_ok=True)
    return base


def run(cmd, timeout=None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, errors="replace",
                          creationflags=NOWIN, timeout=timeout)


# --------------------------------------------------------------------------- settings
DEFAULTS = dict(
    output_dir=str(Path.home() / "Videos" / "cclips"),                    # saved replay clips
    recordings_dir=str(Path.home() / "Videos" / "cclips" / "Recordings"),  # full recordings
    capture_source="display",   # display | window
    display_index=0,            # which monitor (0 = primary / first)
    window_title="",            # for capture_source == "window"
    buffer_seconds=30,
    fps=60,
    capture="ddagrab",          # ddagrab (GPU desktop duplication: smooth, works with fullscreen games) | gdigrab (old, slow) on Windows
    encoder="libx264",          # libx264 | h264_nvenc | h264_amf | h264_qsv
    quality=18,                 # CRF / CQ, lower = better
    codec="h264",               # capture codec: h264 | hevc
    rate_control="crf",         # crf (constant quality) | bitrate
    video_kbps=12000,           # used when rate_control == "bitrate"
    clip_format="mp4",          # mp4 | mkv
    segment_len=1,              # replay buffer segment length in seconds (1 | 2 | 4)
    buffer_dir="",              # replay buffer scratch folder ("" = inside the cclips data folder)
    desktop_vol=100,            # percent
    mic_vol=100,
    max_height=0,               # 0 = native
    draw_mouse=True,
    desktop_audio="",
    mic_audio="",
    hotkey="f9",                # save replay clip
    record_hotkey="f10",        # start/stop full recording
    audio_kbps=160,
    ffmpeg_dir="",
    theme="Six",
    accent="",                  # custom accent colour override, "#rrggbb"
    start_buffer_on_launch=False,
    minimize_to_tray=True,
    autofix_clips=True,
    autofix_recorder=True,
    keep_backups=True,
    shot_hotkey="f11",          # screenshot
    shot_area=True,             # drag to choose an area
    shot_clipboard=True,        # copy the screenshot to the clipboard
    shot_hide_cursor=False,
    screenshots_dir="",         # "" = <clips folder>/Screenshots
    name_template="{game} {date} {time}",
    strip_metadata=False,
    min_free_gb=2,              # stop recording safely below this much free space
    cache_limit_gb=10,
    cleanup_cache="never",      # never | 1 | 7 | 30  (days)
    cleanup_clips="never",
    cleanup_jobs="never",
    heavy_jobs=1,               # encodes running at once
    light_jobs=3,
    hold_jobs_while_recording=True,
    start_with_windows=False,
    compressor=dict(),          # last used compressor settings
    recent_projects=[],
    window_mode="maximized",    # maximized | fullscreen | normal: how the window opens every time
    clip_popup=True,            # show the cclips logo for a moment when a clip is saved
    popup_ms=2600,
    notify_hidden=True,         # keep notifications out of recordings (Windows 10 2004+)
    rec_badge=True,             # small REC timer on screen while recording
    fresh_clips=False,          # a new clip never repeats footage that is already in the previous clip
    gpu_direct=True,            # capture -> encoder without leaving the graphics card
    popup_corner="top-right",   # top-right | top-left | bottom-right | bottom-left
    hold_record=False,          # one key: tap = save replay, hold = start/stop recording
    hold_ms=700,
    schema=5,
    discord=False,              # Discord Rich Presence
    discord_app_id="",          # your own application ID ("" = the built-in one)
    discord_game=False,         # also show the name of the game
    mix_track=True,             # write a game+mic mixed track first so every player hears both
    prefer_gpu=True,            # use NVENC/AMF/QuickSync automatically when the encoder is still the CPU default
    recorder_prio="auto",       # CPU priority of the recorder: auto | normal | above (never below: starving it makes the clip stutter)
    job_priority="below",       # CPU priority of exports and compressions: idle | below | normal
    job_threads=0,              # encoder threads for exports (0 = automatic)
    auto_install_updates=False,
    overlay=dict(
        enabled=False, keyboard=True, mouse=True, controller=True,
        key_layout="WASD", keys="Q W E R | SHIFT A S D F | CTRL SPACE", position="Bottom left", margin=28,
        pad_skin="auto", pad_position="Bottom right", pad_scale=100, trigger_pct=True, mouse_move=True, show_cps=True,
        key_presets={},         # name -> keys
        scale=100, opacity=92, show_history=True, show_combos=True, accent="", recordings=True, keep_clean=False,
        combos=[dict(name="Quick combo", seq="LMB,LMB,RMB", window=900),
                dict(name="Hadouken", seq="DOWN,RIGHT,A", window=700)],
    ),
    share_consent=False,
    share_fast=True,            # make a smaller copy first when that gives you the link sooner
    share_speed=0.0,            # measured upload speed, bytes per second
    share_provider="Litterbox (temporary)",
    share_expiry="72h",
)


class Settings(dict):
    def __init__(self):
        super().__init__(DEFAULTS)
        self["share_history"] = []
        self["compressor"] = {}
        self["recent_projects"] = []
        self["overlay"] = json.loads(json.dumps(DEFAULTS["overlay"]))
        self.path = data_dir() / "settings.json"
        try:
            saved = json.loads(self.path.read_text("utf-8"))
            ov = dict(self["overlay"], **saved.pop("overlay", {}))
            self.update(saved)
            self["overlay"] = ov
        except Exception:
            saved = {}
        if saved and int(saved.get("schema", 0)) < 2:      # 1.2.2: smoother defaults for people who still have the old ones
            if self.get("capture") == "gdigrab":
                self["capture"] = "ddagrab"
            if self.get("recorder_prio") == "below":
                self["recorder_prio"] = "normal"
            self["schema"] = 2
        if saved and int(saved.get("schema", 0)) < 3:      # 1.3: undo the slow fallbacks older versions made permanent
            if self.get("capture") == "gdigrab":
                self["capture"] = "ddagrab"
            if self.get("recorder_prio") == "normal":
                self["recorder_prio"] = "auto"
            if int(self.get("quality", 21)) == 21:
                self["quality"] = 18
            if self.get("theme") == "Midnight":
                self["theme"] = "Six"
            if int(self.get("popup_ms", 1000)) == 1000:
                self["popup_ms"] = 2600
            self["schema"] = 3
        if saved and int(saved.get("schema", 0)) < 4:      # 1.4: the overlay moved from the screen into the clips, with real layouts
            if self["overlay"].get("keys") not in ("W,A,S,D,SHIFT,CTRL,SPACE,E,Q,R,F", DEFAULTS["overlay"]["keys"]):
                self["overlay"]["key_layout"] = "Custom"
            self["schema"] = 4
            self.save()
        if saved and int(saved.get("schema", 0)) < 5:      # 1.6.1: AMD cards have a new way to record on the card, so a "no" from before does not count
            self["gpu_direct"], self["schema"] = True, 5
            self.save()

    def save(self):
        try:
            tmp = self.path.with_suffix(".tmp")           # write aside, then swap: a crash can never leave half a file
            tmp.write_text(json.dumps(self, indent=2), "utf-8")
            os.replace(tmp, self.path)
        except OSError:
            pass


def hide_path(p) -> None:
    """Mark a folder hidden on Windows (dot-folders are already hidden elsewhere)."""
    if IS_WIN:
        try:
            import ctypes
            ctypes.windll.kernel32.SetFileAttributesW(str(p), 0x02)
        except Exception:  # noqa: BLE001
            pass


# --------------------------------------------------------------------------- process priority
_PRIO = {"idle": 0x00000040, "below": 0x00004000, "normal": 0, "above": 0x00008000}


_JOB = None             # Windows job object that holds every helper; its handle lives exactly as long as cclips does


def tie(proc):
    """A helper must never outlive cclips. Windows ends everything in this job the moment cclips is gone, even after a crash or a
    forced close in Task Manager. Without it a recorder keeps running unseen and slows the whole PC down. Returns `proc`."""
    global _JOB
    if not IS_WIN:
        return proc
    try:
        import ctypes
        from ctypes import wintypes as w
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateJobObjectW.restype, k.CreateJobObjectW.argtypes = w.HANDLE, [ctypes.c_void_p, w.LPCWSTR]
        k.SetInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD]
        k.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
        if _JOB is None:
            class Basic(ctypes.Structure):
                _fields_ = [("a", ctypes.c_int64), ("b", ctypes.c_int64), ("LimitFlags", w.DWORD), ("c", ctypes.c_size_t), ("d", ctypes.c_size_t),
                            ("e", w.DWORD), ("f", ctypes.c_size_t), ("g", w.DWORD), ("h", w.DWORD)]

            class Extended(ctypes.Structure):
                _fields_ = [("basic", Basic), ("io", ctypes.c_uint64 * 6), ("m", ctypes.c_size_t * 4)]
            job, info = k.CreateJobObjectW(None, None), Extended()
            info.basic.LimitFlags = 0x2000                     # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not job or not k.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
                return proc
            _JOB = job
        k.AssignProcessToJobObject(_JOB, int(proc._handle))
    except Exception:  # noqa: BLE001 - only a safety net
        pass
    return proc


def stop_strays(root: Path) -> int:
    """Recorders left running by an earlier cclips that crashed or was closed by force (up to 1.6.0 nothing ended them).
    Only ffmpeg processes that write into cclips' own buffer folder are touched, never another program's ffmpeg."""
    want, found = str(root).replace("\\", "/").lower().rstrip("/") + "/session_", []
    try:
        if IS_WIN:
            r = run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                     "Get-CimInstance Win32_Process -Filter \"Name='ffmpeg.exe'\" | Select-Object ProcessId,CommandLine | ConvertTo-Json -Compress"], timeout=25)
            rows = json.loads(r.stdout or "[]")
            rows = [(x["ProcessId"], x.get("CommandLine") or "") for x in (rows if isinstance(rows, list) else [rows])]
        else:
            rows = []
            for p in Path("/proc").glob("[0-9]*/cmdline"):
                try:
                    rows.append((int(p.parent.name), p.read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")))
                except OSError:
                    pass
        for pid, line in rows:
            line = line.replace("\\", "/").lower()
            i = line.find(want)
            if i >= 0 and "ffmpeg" in line and not line[i + len(want):].startswith(f"{os.getpid()}_"):
                found.append(pid)
        import signal
        for pid in found:
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
    except Exception:  # noqa: BLE001
        pass
    return len(found)


def prio_flags(level: str) -> int:
    """Windows creationflags that start a child process at a lower CPU priority (0 elsewhere)."""
    return _PRIO.get(level, 0) if IS_WIN else 0


def lower_priority(proc, level: str):
    """Non-Windows fallback: renice a running child."""
    if IS_WIN or level == "normal" or proc is None:
        return
    try:
        import psutil  # optional
        psutil.Process(proc.pid).nice(19 if level == "idle" else 10)
    except Exception:  # noqa: BLE001
        try:
            os.setpriority(os.PRIO_PROCESS, proc.pid, 19 if level == "idle" else 10)
        except Exception:  # noqa: BLE001
            pass


# --------------------------------------------------------------------------- ffmpeg tools
@dataclass
class Tools:
    ffmpeg: str
    ffprobe: str


def find_tools(settings=None) -> Tools | None:
    f, p = ("ffmpeg.exe", "ffprobe.exe") if IS_WIN else ("ffmpeg", "ffprobe")
    dirs = []
    if settings and settings.get("ffmpeg_dir"):
        dirs.append(Path(settings["ffmpeg_dir"]))
    dirs += [app_dir() / "ffmpeg", app_dir(), data_dir() / "ffmpeg"]
    for d in dirs:
        if (d / f).exists() and (d / p).exists():
            return Tools(str(d / f), str(d / p))
    a, b = shutil.which("ffmpeg"), shutil.which("ffprobe")
    return Tools(a, b) if a and b else None


FFMPEG_URLS = [
    "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip",
    "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip",
]


def download_ffmpeg(progress=None):
    """Windows only: fetch a static ffmpeg build into %APPDATA%/cclips/ffmpeg."""
    if not IS_WIN:
        raise RuntimeError("Automatic download is Windows-only. Install ffmpeg with your package manager.")
    dest = data_dir() / "ffmpeg"
    dest.mkdir(exist_ok=True)
    last = None
    for url in FFMPEG_URLS:
        tmp = dest / "download.zip"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": f"cclips/{VERSION}"})
            with urllib.request.urlopen(req, timeout=30) as r, open(tmp, "wb") as out:
                total = int(r.headers.get("Content-Length") or 0)
                got = 0
                while True:
                    chunk = r.read(1 << 20)
                    if not chunk:
                        break
                    out.write(chunk)
                    got += len(chunk)
                    if progress and total:
                        progress(got / total)
            with zipfile.ZipFile(tmp) as z:
                for name in z.namelist():
                    base = name.rsplit("/", 1)[-1]
                    if base in ("ffmpeg.exe", "ffprobe.exe"):
                        with z.open(name) as s, open(dest / base, "wb") as o:
                            shutil.copyfileobj(s, o)
            tmp.unlink(missing_ok=True)
            if (dest / "ffmpeg.exe").exists() and (dest / "ffprobe.exe").exists():
                return dest
        except Exception as e:  # try next mirror
            last = e
            tmp.unlink(missing_ok=True)
    raise RuntimeError(f"Could not download ffmpeg: {last}")


@lru_cache(maxsize=None)
def filter_has_option(ffmpeg: str, flt: str, opt: str) -> bool:
    r = run([ffmpeg, "-hide_banner", "-h", f"filter={flt}"])
    return opt in (r.stdout + r.stderr)


@lru_cache(maxsize=None)
def tq_args(ffmpeg: str, n: int = 1024) -> tuple:
    """'-thread_queue_size N' only if this ffmpeg accepts it as an input option (some newer builds refuse it)."""
    r = run([ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-thread_queue_size", str(n),
             "-i", "anullsrc=d=0.1", "-t", "0.1", "-f", "null", os.devnull], timeout=20)
    return ("-thread_queue_size", str(n)) if r.returncode == 0 else ()


@lru_cache(maxsize=None)
def fps_mode_args(ffmpeg: str) -> list:
    r = run([ffmpeg, "-hide_banner", "-h", "full"])
    return ["-fps_mode", "cfr"] if "-fps_mode" in (r.stdout + r.stderr) else ["-vsync", "cfr"]


def ffmpeg_version(tools: Tools) -> str:
    r = run([tools.ffmpeg, "-version"])
    return (r.stdout.splitlines() or ["ffmpeg"])[0][:80]


# --------------------------------------------------------------------------- probing
def _f(x, d=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def _track_title(s: dict, i: int) -> str:
    tags = s.get("tags") or {}
    if tags.get("title"):
        return tags["title"]
    h = tags.get("handler_name", "")
    if h and "handler" not in h.lower() and not h.lower().startswith(("isomedia", "core media", "sound")):
        return h
    return f"Track {i + 1}"


MIX_TITLE = "Mix"          # first audio track cclips writes: game + mic together, so any player hears both


def probe(tools: Tools, path) -> dict:
    r = run([tools.ffprobe, "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)])
    if r.returncode:
        raise RuntimeError(r.stderr.strip() or "ffprobe could not read this file")
    j = json.loads(r.stdout or "{}")
    streams, fmt = j.get("streams", []), j.get("format", {})
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    aud = [s for s in streams if s.get("codec_type") == "audio"]
    fps = 0.0
    if v:
        for key in ("avg_frame_rate", "r_frame_rate"):
            n, _, d = (v.get(key) or "0/1").partition("/")
            d = _f(d, 1.0)
            if d and _f(n):
                fps = _f(n) / d
                break
    dur = _f(fmt.get("duration")) or _f(v.get("duration") if v else 0)
    all_audio = [dict(index=i, codec=s.get("codec_name", ""), start=_f(s.get("start_time")),
                      channels=int(s.get("channels", 2) or 2), title=_track_title(s, i)) for i, s in enumerate(aud)]
    mix_idx = next((a["index"] for a in all_audio if a["title"] == MIX_TITLE), None)
    sep = [a for a in all_audio if a["title"] != MIX_TITLE] if mix_idx is not None and len(all_audio) > 1 else all_audio
    return dict(
        path=str(path),
        duration=dur,
        size=int(_f(fmt.get("size"))) or os.path.getsize(path),
        has_video=bool(v),
        width=int(v.get("width", 0)) if v else 0,
        height=int(v.get("height", 0)) if v else 0,
        fps=fps or 30.0,
        vcodec=(v or {}).get("codec_name", ""),
        pix_fmt=(v or {}).get("pix_fmt", ""),
        v_start=_f((v or {}).get("start_time")),
        audio=sep,
        mix_index=mix_idx if len(sep) != len(all_audio) else None,
        n_audio=len(all_audio),
    )


def list_windows() -> list[str]:
    """Titles of visible top-level windows (Windows only), for game-window capture."""
    if not IS_WIN:
        return []
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    titles: list[str] = []
    proto = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def enum(hwnd, _lp):
        if user32.IsWindowVisible(hwnd):
            n = user32.GetWindowTextLengthW(hwnd)
            if n:
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                t = buf.value.strip()
                if t and t not in titles and t not in ("Program Manager", "Settings", "cclips"):
                    titles.append(t)
        return True

    user32.EnumWindows(proto(enum), 0)
    return titles


# --------------------------------------------------------------------------- audio devices
LOOPBACK_HINTS = ("stereo mix", "virtual-audio-capturer", "what u hear", "loopback", "wave out",
                  "cable output", "monitor of", ".monitor")
MIC_HINTS = ("microphone", "mic", "headset", "line in", "input", "webcam")


def list_audio_devices(tools: Tools) -> list[str]:
    """Names of capture-capable audio devices (DirectShow on Windows, PulseAudio on Linux)."""
    names: list[str] = []
    if IS_WIN:
        r = run([tools.ffmpeg, "-hide_banner", "-list_devices", "true", "-f", "dshow", "-i", "dummy"])
        in_audio = False
        for line in r.stderr.splitlines():
            if "DirectShow audio devices" in line:
                in_audio = True
                continue
            if "DirectShow video devices" in line:
                in_audio = False
                continue
            if "Alternative name" in line:
                continue
            m = re.search(r'"([^"]+)"\s*\((audio|video|none)[^)]*\)', line)
            if m:
                if m.group(2) == "audio" and m.group(1) not in names:
                    names.append(m.group(1))
                continue
            m = re.search(r'"([^"]+)"', line)
            if in_audio and m and m.group(1) not in names:
                names.append(m.group(1))
    elif shutil.which("pactl"):
        r = run(["pactl", "list", "short", "sources"])
        for line in r.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) > 1:
                names.append(parts[1])
    return names


def qt_audio_devices() -> dict:
    """Every playback and recording device Windows (or the OS) knows about, with the default flagged. GUI thread only."""
    try:
        from PySide6.QtMultimedia import QMediaDevices
        outs = [(d.description(), bool(d.isDefault())) for d in QMediaDevices.audioOutputs()]
        ins = [(d.description(), bool(d.isDefault())) for d in QMediaDevices.audioInputs()]
    except Exception:  # noqa: BLE001
        outs, ins = [], []
    return dict(outputs=outs, inputs=ins)


def _nm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


def same_device(a: str, b: str) -> bool:
    a, b = _nm(a), _nm(b)
    return bool(a and b and (a == b or a.startswith(b) or b.startswith(a)))


def loopback_supported() -> bool:
    if os.environ.get("CCLIPS_FAKE_LOOPBACK"):
        return True
    if not IS_WIN:
        return False
    try:
        import pyaudiowpatch  # noqa: F401
        return True
    except ImportError:
        return False


def playback_devices(qt: dict) -> list:
    """Playback devices as (name, is_default). Prefer the exact WASAPI names (the ones loopback recording needs); fall back to Qt's list."""
    if IS_WIN and not os.environ.get("CCLIPS_FAKE_LOOPBACK"):
        try:
            from .loopback import list_playback
            got = list_playback()
            if got:
                return got
        except Exception:  # noqa: BLE001
            pass
    return list(qt.get("outputs", []))


def audio_choices(capture_names: list[str], qt: dict, current_desk: str = "", current_mic: str = "") -> dict:
    """Two separate dropdowns, never mixed:
    inputs  (Microphone)         = recording devices only.
    outputs (System / game audio) = playback devices (recorded by loopback) + loopback-style capture devices (Stereo Mix, virtual cables).
    Each list holds ('Header', None) or (label, saved_value)."""
    loop_caps = [n for n in capture_names if any(h in n.lower() for h in LOOPBACK_HINTS)]
    mics = [n for n in capture_names if n not in loop_caps]
    def_in = next((n for n, d in qt.get("inputs", []) if d), "")
    outs = playback_devices(qt)
    def_out = next((n for n, d in outs if d), "")

    inputs: list = []
    if mics:
        inputs.append(("Microphones and recording devices", None))
        for n in mics:
            inputs.append((n + ("   \u2605 default" if def_in and same_device(n, def_in) else ""), n))

    outputs: list = []
    can_loop = IS_WIN or bool(os.environ.get("CCLIPS_FAKE_LOOPBACK"))
    if can_loop and outs:
        outputs.append(("Playback devices (records what you hear)", None))
        outputs.append(("Default playback device" + (f"   ({def_out})" if def_out else ""), "loop:"))
        for n, d in outs:
            outputs.append((n + ("   \u2605 default" if d else ""), f"loop:{n}"))
    if loop_caps:
        outputs.append(("Loopback devices (Stereo Mix, virtual cables)", None))
        outputs += [(n, n) for n in loop_caps]
    return dict(inputs=inputs, outputs=outputs, default_in=def_in, default_out=def_out,
                auto_desk="loop:" if (can_loop and outs) else (loop_caps[0] if loop_caps else ""),
                auto_mic=next((n for n in mics if def_in and same_device(n, def_in)), mics[0] if mics else ""))


def guess_devices(names: list[str]) -> tuple[str, str]:
    """(desktop_loopback_device, microphone_device) best guesses."""
    low = [n.lower() for n in names]
    desk = next((names[i] for i, n in enumerate(low) if any(h in n for h in LOOPBACK_HINTS)), "")
    mic = next((names[i] for i, n in enumerate(low)
                if names[i] != desk and any(h in n for h in MIC_HINTS) and
                not any(h in n for h in LOOPBACK_HINTS)), "")
    return desk, mic


# --------------------------------------------------------------------------- audio bitrate guide
AUDIO_BITRATES = [
    (64, "Voice only / tight size limits",
     "Speech stays clear but game audio and music sound thin. Use only to squeeze a clip under a strict size limit."),
    (96, "Small clips",
     "Fine for typical game audio. You may notice a little loss on cymbals, music and fast effects."),
    (128, "Recommended for sharing",
     "Sounds transparent for most game and voice audio. Best default when exporting to a target file size."),
    (160, "Recommended for recording",
     "Small safety margin for clips you will edit later. Default for the replay buffer."),
    (192, "High quality",
     "Choose it for music-heavy clips or when size is not a concern."),
    (256, "Overkill for clips",
     "AAC is already transparent around 160 to 192 kbps. Only worth it for music-focused clips."),
    (320, "Maximum",
     "No audible benefit for clips. Those bytes are better spent on video quality."),
]


def mb_per_min(kbps: int) -> float:
    return kbps * 1000 / 8 * 60 / (1024 * 1024)


def bitrate_note(kbps: int) -> str:
    for k, title, text in AUDIO_BITRATES:
        if k == kbps:
            return f"{title}: {text} (about {mb_per_min(k):.2f} MB per minute, per audio track)"
    return ""


# --------------------------------------------------------------------------- misc
def fmt_time(t: float, ms=False) -> str:
    t = max(0.0, t)
    h, m, s = int(t // 3600), int(t % 3600 // 60), t % 60
    sec = f"{s:04.1f}" if ms else f"{int(s):02d}"
    return f"{h}:{m:02d}:{sec}" if h else f"{m}:{sec}"


def fmt_size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def fmt_mb(n: float) -> str:
    """File size the way people compare clips: always in MB (GB from 1000 MB)."""
    mb = n / 1024 ** 2
    return f"{mb / 1024:.2f} GB" if mb >= 1000 else f"{mb:.0f} MB" if mb >= 100 else f"{mb:.1f} MB" if mb >= 0.1 else "0.1 MB"


def reveal_in_folder(path) -> None:
    path = os.path.normpath(str(path))
    if IS_WIN:
        subprocess.Popen(f'explorer /select,"{path}"')
    elif IS_MAC:
        subprocess.Popen(["open", "-R", path])
    else:
        subprocess.Popen(["xdg-open", os.path.dirname(path)])


def open_folder(path) -> None:
    path = os.path.normpath(str(path))
    if IS_WIN:
        os.startfile(path)  # type: ignore[attr-defined]
    elif IS_MAC:
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])


# --------------------------------------------------------------------------- is the real screen moving?
def frames_differ(a: bytes, b: bytes, level: int = 12, share: float = 0.02) -> bool:
    """True if more than `share` of the pixels changed by more than `level`."""
    return sum(1 for x, y in zip(a, b) if abs(x - y) > level) > share * max(len(a), 1)


def screen_sample(geom=None, color: bool = False) -> bytes | None:
    """A 64x36 greyscale (or BGRA) look at the real screen, independent of ffmpeg. Windows only."""
    if not IS_WIN:
        return None
    import ctypes
    from ctypes import wintypes
    u, g = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32")
    for fn, res, args in ((u.GetDC, wintypes.HDC, [wintypes.HWND]), (u.ReleaseDC, ctypes.c_int, [wintypes.HWND, wintypes.HDC]),
                          (g.CreateCompatibleDC, wintypes.HDC, [wintypes.HDC]), (g.DeleteDC, wintypes.BOOL, [wintypes.HDC]),
                          (g.CreateCompatibleBitmap, wintypes.HBITMAP, [wintypes.HDC, ctypes.c_int, ctypes.c_int]),
                          (g.SelectObject, wintypes.HGDIOBJ, [wintypes.HDC, wintypes.HGDIOBJ]), (g.DeleteObject, wintypes.BOOL, [wintypes.HGDIOBJ]),
                          (g.StretchBlt, wintypes.BOOL, [wintypes.HDC] + [ctypes.c_int] * 4 + [wintypes.HDC] + [ctypes.c_int] * 4 + [wintypes.DWORD]),
                          (g.SetStretchBltMode, ctypes.c_int, [wintypes.HDC, ctypes.c_int]),
                          (g.GetDIBits, ctypes.c_int, [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT, ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT])):
        fn.restype, fn.argtypes = res, args
    x, y, w, h = geom or (0, 0, u.GetSystemMetrics(0), u.GetSystemMetrics(1))
    dc = u.GetDC(None)
    mem = g.CreateCompatibleDC(dc)
    bmp = g.CreateCompatibleBitmap(dc, 64, 36)
    old = g.SelectObject(mem, bmp)
    try:
        g.SetStretchBltMode(mem, 3)                       # COLORONCOLOR: cheap
        if not g.StretchBlt(mem, 0, 0, 64, 36, dc, x, y, w, h, 0x00CC0020):
            return None
        g.SelectObject(mem, old)
        hdr = (ctypes.c_uint32 * 10)(40, 64, 0xFFFFFFFF & -36, 1 | (32 << 16), 0, 0, 0, 0, 0, 0)     # BITMAPINFOHEADER, top-down 32 bit
        buf = ctypes.create_string_buffer(64 * 36 * 4)
        if g.GetDIBits(mem, bmp, 0, 36, buf, hdr, 0) != 36:
            return None
        raw = buf.raw
        if color:
            return raw
        return bytes((raw[i] + raw[i + 1] * 2 + raw[i + 2]) >> 2 for i in range(0, len(raw), 4))
    finally:
        g.DeleteObject(bmp)
        g.DeleteDC(mem)
        u.ReleaseDC(None, dc)


def mean_color(raw: bytes | None, step: int = 4) -> tuple | None:
    """Average blue, green and red of a small BGR(A) picture."""
    n = len(raw) // step if raw else 0
    return tuple(sum(raw[c::step]) / n for c in range(3)) if n else None


def cpu_time(handle=None, pid: int = 0) -> float:
    """Processor seconds a process has used so far; this program when nothing is given. 0 when it cannot be read."""
    try:
        if not IS_WIN:
            if not pid:
                import time as _t
                return _t.process_time()
            f = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
            return (int(f[11]) + int(f[12])) / os.sysconf("SC_CLK_TCK")
        import ctypes
        from ctypes import wintypes as w
        k = ctypes.WinDLL("kernel32")
        k.GetCurrentProcess.restype = w.HANDLE
        k.GetProcessTimes.argtypes = [w.HANDLE] + [ctypes.POINTER(w.FILETIME)] * 4
        t = [w.FILETIME() for _ in range(4)]
        if not k.GetProcessTimes(w.HANDLE(int(handle)) if handle else k.GetCurrentProcess(), *[ctypes.byref(x) for x in t]):
            return 0.0
        return sum((x.dwHighDateTime << 32) + x.dwLowDateTime for x in t[2:]) / 1e7
    except (OSError, ValueError, IndexError):
        return 0.0


def screen_is_moving(geom=None) -> bool:
    """Look at the screen three times. Moving means it changed every time, so a blinking cursor or one click does not count."""
    import time as _t
    shots = [screen_sample(geom)]
    for _ in range(2):
        _t.sleep(0.5)
        shots.append(screen_sample(geom))
    return all(shots) and frames_differ(shots[0], shots[1]) and frames_differ(shots[1], shots[2])


# --------------------------------------------------------------------------- encoders, names, disk
@lru_cache(maxsize=None)
def available_encoders(ffmpeg: str) -> frozenset:
    r = run([ffmpeg, "-hide_banner", "-encoders"])
    names = set()
    for line in r.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 2 and line.startswith((" V", " A")):
            names.add(parts[1])
    return frozenset(names)


CLIP_EXTS = (".mp4", ".mkv", ".webm")


def foreground_title() -> str:
    """Title of the window that has focus (used for the {game} name part)."""
    if not IS_WIN:
        return ""
    try:
        import ctypes
        u = ctypes.windll.user32
        h = u.GetForegroundWindow()
        n = u.GetWindowTextLengthW(h)
        buf = ctypes.create_unicode_buffer(n + 1)
        u.GetWindowTextW(h, buf, n + 1)
        return buf.value.strip()
    except Exception:
        return ""


def safe_name(text: str) -> str:
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", text)
    return re.sub(r"\s+", " ", text).strip(" .") or "clip"


def name_from_template(template: str, ext: str, folder, game: str = "", kind: str = "") -> Path:
    """{game} {date} {time} {kind} {n} -> a free, filesystem-safe path inside `folder`."""
    import time as _t
    game = safe_name(game) if game else "Desktop"
    name = (template or "{game} {date} {time}")
    name = name.replace("{game}", game).replace("{date}", _t.strftime("%Y-%m-%d")) \
               .replace("{time}", _t.strftime("%H-%M-%S")).replace("{kind}", kind)
    base = safe_name(name.replace("{n}", ""))
    folder = Path(folder)
    out = folder / f"{base}{ext}"
    n = 2
    while out.exists():
        out = folder / f"{base} ({n}){ext}"
        n += 1
    return out


def disk_free_gb(path) -> float:
    p = Path(path)
    while not p.exists() and p.parent != p:
        p = p.parent
    try:
        return shutil.disk_usage(p).free / 1024 ** 3
    except OSError:
        return 1e9


def set_start_with_windows(on: bool) -> str | None:
    """Register / remove cclips in the current user's Run key (Windows only). Returns an error text or None."""
    if not IS_WIN:
        return "Start with Windows is only available on Windows."
    try:
        import winreg
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0,
                             winreg.KEY_SET_VALUE)
        if on:
            exe = sys.executable if getattr(sys, "frozen", False) else f'"{sys.executable}" "{app_dir() / "cclips.py"}"'
            winreg.SetValueEx(key, APP, 0, winreg.REG_SZ, exe if getattr(sys, "frozen", False) else exe)
        else:
            try:
                winreg.DeleteValue(key, APP)
            except FileNotFoundError:
                pass
        winreg.CloseKey(key)
    except Exception as e:  # noqa: BLE001
        return str(e)
    return None


def dir_size(path) -> tuple[int, int]:
    total = count = 0
    for root, _d, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
                count += 1
            except OSError:
                pass
    return total, count


def clean_old_files(path, days: int, patterns=None) -> int:
    """Delete files older than `days` days in `path`. Returns how many were removed."""
    import time as _t
    cutoff, n = _t.time() - days * 86400, 0
    for root, _d, files in os.walk(path):
        for f in files:
            fp = os.path.join(root, f)
            try:
                if os.path.getmtime(fp) < cutoff:
                    os.remove(fp)
                    n += 1
            except OSError:
                pass
    return n
