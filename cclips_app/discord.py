"""Discord Rich Presence: shows what cclips is doing on your Discord profile. Talks to the Discord app on this PC through its
local pipe; needs no account access and no extra packages."""
from __future__ import annotations

import json
import os
import queue
import socket
import struct
import threading
import time
import uuid

from .core import IS_WIN


class DiscordError(RuntimeError):
    pass


class _Pipe:
    """One connection to the Discord client. Frames are <opcode, length> + JSON."""

    def __init__(self):
        self.f = self.s = None
        for i in range(10):
            try:
                if IS_WIN:
                    self.f = open(rf"\\?\pipe\discord-ipc-{i}", "r+b", buffering=0)
                else:
                    self.s = socket.socket(socket.AF_UNIX)
                    self.s.settimeout(5)
                    self.s.connect(os.path.join(os.environ.get("XDG_RUNTIME_DIR") or os.environ.get("TMPDIR") or "/tmp", f"discord-ipc-{i}"))
                return
            except OSError:
                self.close()
        raise DiscordError("Discord is not running")

    def close(self):
        for x in (self.f, self.s):
            try:
                x and x.close()
            except OSError:
                pass
        self.f = self.s = None

    def _read(self, n: int) -> bytes:
        out = b""
        while len(out) < n:
            part = self.f.read(n - len(out)) if self.f else self.s.recv(n - len(out))
            if not part:
                raise DiscordError("Discord closed the connection")
            out += part
        return out

    def ask(self, op: int, data: dict) -> dict:
        raw = json.dumps(data).encode()
        msg = struct.pack("<II", op, len(raw)) + raw
        self.f.write(msg) if self.f else self.s.sendall(msg)
        rop, n = struct.unpack("<II", self._read(8))
        if n > 1 << 20:
            raise DiscordError("Unexpected answer from Discord")
        r = json.loads(self._read(n) or b"{}")
        if rop == 2 or r.get("evt") == "ERROR":
            d = r.get("data") or r
            raise DiscordError(str(d.get("message") or "Discord refused the request"))
        return r


class Presence:
    """set(activity) from any thread; a worker sends the newest one, at most once every few seconds, and reconnects by itself."""
    GAP, RETRY = 4.0, 20.0

    def __init__(self):
        self.q: queue.Queue = queue.Queue()
        self.thread: threading.Thread | None = None
        self.app_id, self.status, self._last = "", "Off", None

    def start(self, app_id: str):
        app_id = "".join(ch for ch in str(app_id) if ch.isdigit())
        if self.thread and self.thread.is_alive() and app_id == self.app_id:
            return
        self.stop()
        self.app_id, self._last = app_id, None
        if not app_id:
            self.status = "Needs an application ID"
            return
        self.status = "Connecting..."
        self.q = queue.Queue()
        self.thread = threading.Thread(target=self._run, args=(app_id, self.q), daemon=True)
        self.thread.start()

    def stop(self):
        if self.thread and self.thread.is_alive():
            self.q.put(None)
            self.thread.join(1.5)
        self.thread, self.status, self._last = None, "Off", None

    def set(self, activity: dict):
        if self.thread and activity != self._last:
            self._last = activity
            self.q.put(activity)

    def _run(self, app_id, q):
        pipe, want, sent, next_try = None, None, None, 0.0
        while True:
            try:
                item = q.get(timeout=1.0)
                while True:                          # only the newest state matters
                    if item is None:
                        try:
                            pipe and pipe.ask(1, self._frame(None))
                        except (DiscordError, OSError, ValueError):
                            pass
                        pipe and pipe.close()
                        return
                    want = item
                    item = q.get_nowait()
            except queue.Empty:
                pass
            if want is None or time.time() < next_try or (pipe and want == sent):
                continue
            try:
                if pipe is None:
                    pipe = _Pipe()
                    pipe.ask(0, dict(v=1, client_id=app_id))
                pipe.ask(1, self._frame(want))
                sent, next_try = want, time.time() + self.GAP
                self.status = "Connected"
            except (DiscordError, OSError, ValueError) as e:
                self.status = "Waiting for Discord to start" if "not running" in str(e) else f"Discord: {e}"
                pipe and pipe.close()
                pipe, sent, next_try = None, None, time.time() + self.RETRY

    @staticmethod
    def _frame(activity):
        return dict(cmd="SET_ACTIVITY", args=dict(pid=os.getpid(), activity=activity), nonce=uuid.uuid4().hex)


def activity(state: str, details: str, since: float, clips: int, repo: str, buttons: bool = True) -> dict:
    a = dict(details=details[:120], state=state[:120], instance=False,
             assets=dict(large_image=f"https://raw.githubusercontent.com/{repo}/main/assets/mascot_head.png",
                         large_text=f"{clips} clip{'s' if clips != 1 else ''} this session" if clips else "cclips"))
    if since:
        a["timestamps"] = dict(start=int(since))
    if buttons:
        a["buttons"] = [dict(label="Get cclips", url=f"https://github.com/{repo}")]
    return a
