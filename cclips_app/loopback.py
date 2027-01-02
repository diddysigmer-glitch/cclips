"""Record what a playback device is playing (WASAPI loopback) and hand it to ffmpeg as raw PCM over a local socket.
ffmpeg itself cannot capture loopback, so a small feeder does it. Windows needs the optional 'pyaudiowpatch' package.
When the device is silent WASAPI sends nothing, so the feeder fills the gaps with silence to keep audio in sync."""
from __future__ import annotations

import os
import queue
import re
import socket
import threading
import time


class LoopbackError(RuntimeError):
    pass


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", s.lower().replace("[loopback]", "")).strip()


def _match(a: str, b: str) -> bool:
    """Device names differ slightly between Windows APIs (MME truncates to 31 characters)."""
    a, b = _norm(a), _norm(b)
    return bool(a and b and (a == b or a.startswith(b) or b.startswith(a) or a in b or b in a))


def list_playback() -> list:
    """[(name, is_default)] of playback devices that WASAPI loopback can record. Empty when pyaudiowpatch is missing."""
    try:
        import pyaudiowpatch as pa
    except ImportError:
        return []
    p = pa.PyAudio()
    try:
        api = p.get_host_api_info_by_type(pa.paWASAPI)
        dflt = p.get_device_info_by_index(api["defaultOutputDevice"])["name"]
        names, seen = [], set()
        for l in p.get_loopback_device_info_generator():
            n = l["name"].replace(" [Loopback]", "")
            if n not in seen:
                seen.add(n)
                names.append((n, _match(n, dflt)))
        return names
    except Exception:  # noqa: BLE001
        return []
    finally:
        p.terminate()


class _Fake:
    """Test stand-in: a quiet 440 Hz tone generated in real time, with gaps to exercise the silence filler."""
    rate, channels = 48000, 2

    def __init__(self, name):
        self.name = name
        self.q: queue.Queue = queue.Queue()
        self.stop_ev = threading.Event()

    def start(self):
        def gen():
            import array
            import math
            n, t0 = 0, time.time()
            while not self.stop_ev.is_set():
                frames = 960                                   # 20 ms
                buf = array.array("h")
                for i in range(frames):
                    v = int(6000 * math.sin(2 * math.pi * 440 * (n + i) / self.rate))
                    buf.extend((v, v))
                n += frames
                if 2.0 < n / self.rate < 2.5:                  # a silent stretch: produces no data at all
                    pass
                else:
                    self.q.put(buf.tobytes())
                time.sleep(max(0.0, t0 + n / self.rate - time.time()))
        threading.Thread(target=gen, daemon=True).start()

    def close(self):
        self.stop_ev.set()


class _Wasapi:
    def __init__(self, name: str):
        try:
            import pyaudiowpatch as pa
        except ImportError:
            raise LoopbackError("Recording a playback device needs the 'pyaudiowpatch' package. Install it with: pip install pyaudiowpatch "
                                "(run.bat does this for you), or pick Stereo Mix / a virtual cable as the system audio source.")
        self.pa_mod, self.pa = pa, pa.PyAudio()
        try:
            api = self.pa.get_host_api_info_by_type(pa.paWASAPI)
        except Exception as e:  # noqa: BLE001
            raise LoopbackError(f"WASAPI is not available: {e}")
        target = None
        loops = list(self.pa.get_loopback_device_info_generator())
        if not name:                                   # default playback device
            d = self.pa.get_device_info_by_index(api["defaultOutputDevice"])
            target = next((l for l in loops if _match(l["name"], d["name"])), None)
        else:
            target = next((l for l in loops if _match(l["name"], name)), None)
        if target is None:
            raise LoopbackError(f"Playback device '{name or 'default'}' was not found. Pick another one in Settings > Audio.")
        self.info = target
        self.name = target["name"]
        self.rate = int(target["defaultSampleRate"])
        self.channels = max(1, min(int(target["maxInputChannels"]), 2))
        self.q: queue.Queue = queue.Queue()
        self.stream = None

    def start(self):
        pa = self.pa_mod

        def cb(data, frames, ti, status):
            self.q.put(data)
            return (None, pa.paContinue)
        self.stream = self.pa.open(format=pa.paInt16, channels=self.channels, rate=self.rate, input=True,
                                   input_device_index=self.info["index"], frames_per_buffer=self.rate // 50, stream_callback=cb)

    def close(self):
        try:
            self.stream and (self.stream.stop_stream(), self.stream.close())
            self.pa.terminate()
        except Exception:  # noqa: BLE001
            pass


class LoopbackFeeder:
    """prepare() opens the device and returns the ffmpeg input arguments; serve() then streams audio to ffmpeg."""

    def __init__(self, device: str):
        self.device = device[5:] if device.startswith("loop:") else device
        self.src = None
        self.sock: socket.socket | None = None
        self.stop_ev = threading.Event()
        self.thread: threading.Thread | None = None
        self.port = 0
        self.t0 = 0.0

    def prepare(self) -> list:
        self.src = _Fake(self.device) if os.environ.get("CCLIPS_FAKE_LOOPBACK") else _Wasapi(self.device)
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(1)
        self.sock.settimeout(1.0)
        self.port = self.sock.getsockname()[1]
        self.t0 = time.time()           # sample 0 of the stream is this moment; the recorder places it on its clock
        self.src.start()
        return ["-f", "s16le",
                "-ar", str(self.src.rate), "-ac", str(self.src.channels), "-i", f"tcp://127.0.0.1:{self.port}"]

    def serve(self):
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        conn = None
        while conn is None and not self.stop_ev.is_set():
            try:
                conn, _ = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                return
        if conn is None:
            return
        src = self.src
        rate = src.rate * src.channels * 2           # bytes per second
        frame = src.channels * 2
        sent = 0                                     # the stream's position; byte 0 is the moment `self.t0`
        try:
            while not self.stop_ev.is_set():
                try:
                    data = src.q.get(timeout=0.02)
                except queue.Empty:
                    data = b""
                behind = int((time.time() - self.t0) * rate) - sent
                if data:
                    if len(data) - behind > 0.15 * rate:
                        continue                     # the device clock runs fast and has built up a lead: drop one block
                    if behind - len(data) > 0.25 * rate:
                        data = bytes((behind - len(data)) // frame * frame) + data       # lost blocks or a slow clock: catch up
                elif behind > 0.08 * rate:           # nothing is playing, so Windows sends nothing: keep time with silence
                    data = bytes(int(behind - 0.02 * rate) // frame * frame)
                else:
                    continue                         # just a late block, never cut into it with silence
                conn.sendall(data)
                sent += len(data)
        except OSError:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def stop(self):
        self.stop_ev.set()
        try:
            self.src and self.src.close()
            self.sock and self.sock.close()
        except Exception:  # noqa: BLE001
            pass
