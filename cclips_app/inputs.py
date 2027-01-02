"""Reads keyboard, mouse and controllers for the clip overlay, and remembers what was pressed when.

- Keys and mouse buttons are polled (GetAsyncKeyState), and only the ones on the chosen layout. There is no keyboard hook: nothing
  sits between you and the game, and other typing is never looked at.
- Mouse movement, the wheel and PlayStation pads come from Windows raw input on a background thread.
- Xbox pads come from XInput.
The log lives in memory only and is cut to the length of the replay buffer."""
from __future__ import annotations

import bisect
import ctypes
import os
import struct
import threading
import time
from collections import deque

from .core import IS_WIN

RATE = 125                       # looks per second

# ------------------------------------------------------------------ names and Windows key codes
VK = {**{chr(c): c for c in range(65, 91)}, **{chr(c): c for c in range(48, 58)}, **{f"F{i}": 0x6F + i for i in range(1, 13)},
      "SHIFT": 0xA0, "RSHIFT": 0xA1, "CTRL": 0xA2, "RCTRL": 0xA3, "ALT": 0xA4, "RALT": 0xA5, "SPACE": 0x20, "ENTER": 0x0D, "TAB": 0x09,
      "ESC": 0x1B, "BKSP": 0x08, "CAPS": 0x14, "UP": 0x26, "DOWN": 0x28, "LEFT": 0x25, "RIGHT": 0x27, "DEL": 0x2E, "INS": 0x2D, "HOME": 0x24,
      "END": 0x23, "PGUP": 0x21, "PGDN": 0x22, "WIN": 0x5B, "`": 0xC0, "-": 0xBD, "=": 0xBB, "[": 0xDB, "]": 0xDD, "\\": 0xDC, ";": 0xBA,
      "'": 0xDE, ",": 0xBC, ".": 0xBE, "/": 0xBF, **{f"NUM{i}": 0x60 + i for i in range(10)}}
MOUSE_VK = {"LMB": 1, "RMB": 2, "MMB": 4, "M4": 5, "M5": 6}

# controller state: buttons use Xbox names everywhere; the drawing turns them into PlayStation symbols
NO_PAD = dict(on=False, kind="", buttons=frozenset(), lt=0.0, rt=0.0, lx=0.0, ly=0.0, rx=0.0, ry=0.0)
XBTN = {0x0001: "UP", 0x0002: "DOWN", 0x0004: "LEFT", 0x0008: "RIGHT", 0x0010: "START", 0x0020: "BACK", 0x0040: "LS", 0x0080: "RS",
        0x0100: "LB", 0x0200: "RB", 0x0400: "GUIDE", 0x1000: "A", 0x2000: "B", 0x4000: "X", 0x8000: "Y"}
HAT = [("UP",), ("UP", "RIGHT"), ("RIGHT",), ("DOWN", "RIGHT"), ("DOWN",), ("DOWN", "LEFT"), ("LEFT",), ("UP", "LEFT")]
SONY = 0x054C
DS4_IDS, DS5_IDS = (0x05C4, 0x09CC, 0x0BA0), (0x0CE6, 0x0DF2)


def _axis(v: int) -> float:
    return max(-1.0, min(1.0, (v - 128) / 127.0))


def parse_sony(pid: int, d: bytes) -> dict | None:
    """One input report of a DualShock 4 or DualSense (USB or Bluetooth) -> controller state."""
    if len(d) < 10:
        return None
    ds5 = pid in DS5_IDS
    if ds5 and ((d[0] == 0x01 and len(d) == 64) or d[0] == 0x31):           # full DualSense report
        o = 1 if d[0] == 0x01 else 2
        lx, ly, rx, ry, l2, r2 = d[o:o + 6]
        b0, b1, b2 = d[o + 7:o + 10]
    elif d[0] in (0x01, 0x11):                                                # DualShock 4, or either pad's short Bluetooth report
        o = 1 if d[0] == 0x01 else 3
        lx, ly, rx, ry, b0, b1, b2, l2, r2 = d[o:o + 9]
    else:
        return None
    btn = set(HAT[b0 & 15] if (b0 & 15) < 8 else ())
    for byte, table in ((b0, {0x10: "X", 0x20: "A", 0x40: "B", 0x80: "Y"}), (b1, {1: "LB", 2: "RB", 16: "BACK", 32: "START", 64: "LS", 128: "RS"}),
                        (b2, {1: "GUIDE", 2: "TOUCH"} | ({4: "MUTE"} if ds5 else {}))):
        btn.update(name for bit, name in table.items() if byte & bit)
    return dict(on=True, kind="ps5" if ds5 else "ps4", buttons=frozenset(btn), lt=l2 / 255, rt=r2 / 255, lx=_axis(lx), ly=-_axis(ly), rx=_axis(rx), ry=-_axis(ry))


# ------------------------------------------------------------------ XInput
class _XPad(ctypes.Structure):
    _fields_ = [("n", ctypes.c_ulong), ("b", ctypes.c_ushort), ("lt", ctypes.c_ubyte), ("rt", ctypes.c_ubyte),
                ("lx", ctypes.c_short), ("ly", ctypes.c_short), ("rx", ctypes.c_short), ("ry", ctypes.c_short), ("spare", ctypes.c_ulong)]


class XInput:
    def __init__(self):
        self.fn, self.slot, self.next_scan = None, None, 0.0
        for dll in ("xinput1_4", "xinput1_3", "xinput9_1_0") if IS_WIN else ():
            try:
                lib = ctypes.WinDLL(dll)
                try:
                    self.fn = lib[100]                 # the variant that also reports the Xbox button
                except (AttributeError, OSError):
                    self.fn = lib.XInputGetState
                break
            except OSError:
                continue

    def read(self) -> dict | None:
        if not self.fn:
            return None
        st, now = _XPad(), time.time()
        slots = [self.slot] if self.slot is not None else range(4) if now >= self.next_scan else []
        for i in slots:                                # asking empty slots is slow, so only look for new pads now and then
            if self.fn(i, ctypes.byref(st)) == 0:
                self.slot = i
                ax = [max(-1.0, v / 32767) for v in (st.lx, st.ly, st.rx, st.ry)]
                return dict(on=True, kind="xbox", buttons=frozenset(n for m, n in XBTN.items() if st.b & m), lt=st.lt / 255, rt=st.rt / 255,
                            lx=ax[0], ly=ax[1], rx=ax[2], ry=ax[3])
        if slots:
            self.slot, self.next_scan = None, now + 2.0
        return None


# ------------------------------------------------------------------ raw input: mouse movement, wheel, PlayStation pads
_HEAD, _MOUSE = struct.Struct("<II"), struct.Struct("<H2xH6xii")          # RAWINPUTHEADER start; RAWMOUSE flags, buttons, x, y


class RawInput(threading.Thread):
    def __init__(self, mouse: bool, pads: bool):
        super().__init__(daemon=True)
        self.want_mouse, self.want_pads = mouse, pads
        self.lock = threading.Lock()
        self.dx = self.dy = self.wheel = 0
        self.pad, self.pad_t = None, 0.0
        self.quit, self.error = threading.Event(), ""

    def take(self) -> tuple:
        with self.lock:
            r = (self.dx, self.dy, self.wheel)
            self.dx = self.dy = self.wheel = 0
            return r

    def handle(self, kind: int, device: int, body: bytes, pid_of) -> None:
        """kind 0 = RAWMOUSE, 2 = RAWHID."""
        if kind == 0 and len(body) >= 20:
            flags = int.from_bytes(body[0:2], "little")
            btn, data = int.from_bytes(body[4:6], "little"), int.from_bytes(body[6:8], "little", signed=True)
            with self.lock:
                if not flags & 1:                      # relative movement (every normal mouse)
                    self.dx += int.from_bytes(body[12:16], "little", signed=True)
                    self.dy += int.from_bytes(body[16:20], "little", signed=True)
                if btn & 0x0400:
                    self.wheel += data // 120 if abs(data) >= 120 else (data > 0) - (data < 0)
        elif kind == 2 and len(body) > 8:
            size, count = int.from_bytes(body[0:4], "little"), int.from_bytes(body[4:8], "little")
            vid, pid = pid_of(device)
            if vid == SONY and count:
                st = parse_sony(pid, body[8 + size * (count - 1):8 + size * count])
                if st:
                    self.pad, self.pad_t = st, time.time()

    def handle_many(self, view, count: int, head: int, pid_of) -> None:
        """A block of reports as GetRawInputBuffer writes it: each starts on an 8 byte border."""
        at = dx = dy = 0
        for _ in range(count):
            kind, size = _HEAD.unpack_from(view, at)
            if size < head:
                break
            if kind == 0 and size >= head + 20:
                flags, btn, x, y = _MOUSE.unpack_from(view, at + head)
                if btn or flags & 1:                   # wheel and buttons, or a tablet: the careful way
                    self.handle(0, 0, bytes(view[at + head:at + size]), pid_of)
                else:
                    dx += x
                    dy += y
            else:
                self.handle(kind, int.from_bytes(view[at + 8:at + 16], "little"), bytes(view[at + head:at + size]), pid_of)
            at += (size + 7) & ~7
        if dx or dy:
            with self.lock:
                self.dx += dx
                self.dy += dy

    def run(self):
        try:
            self._loop()
        except Exception as e:  # noqa: BLE001 - keys, buttons and Xbox pads keep working without this
            self.error = f"{type(e).__name__}: {e}"

    def _loop(self):
        from ctypes import wintypes as w
        u, k = ctypes.WinDLL("user32", use_last_error=True), ctypes.WinDLL("kernel32")

        class Dev(ctypes.Structure):
            _fields_ = [("page", ctypes.c_ushort), ("usage", ctypes.c_ushort), ("flags", w.DWORD), ("hwnd", w.HWND)]

        class Msg(ctypes.Structure):
            _fields_ = [("hwnd", w.HWND), ("message", w.UINT), ("wp", w.WPARAM), ("lp", w.LPARAM), ("time", w.DWORD), ("pt", w.POINT), ("x", w.DWORD)]

        class Info(ctypes.Structure):                  # RID_DEVICE_INFO, HID part (the union is 24 bytes)
            _fields_ = [("size", w.DWORD), ("type", w.DWORD), ("vid", w.DWORD), ("pid", w.DWORD), ("rest", ctypes.c_ubyte * 16)]
        u.CreateWindowExW.restype = w.HWND
        u.CreateWindowExW.argtypes = [w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD] + [ctypes.c_int] * 4 + [w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID]
        u.DestroyWindow.argtypes = [w.HWND]
        u.RegisterRawInputDevices.argtypes = [ctypes.c_void_p, w.UINT, w.UINT]
        u.GetRawInputData.argtypes = [ctypes.c_void_p, w.UINT, ctypes.c_void_p, ctypes.POINTER(w.UINT), w.UINT]
        u.GetRawInputData.restype = w.UINT
        u.GetRawInputDeviceInfoW.argtypes = [ctypes.c_void_p, w.UINT, ctypes.c_void_p, ctypes.POINTER(w.UINT)]
        u.GetRawInputDeviceInfoW.restype = w.UINT
        u.PeekMessageW.argtypes = [ctypes.POINTER(Msg), w.HWND, w.UINT, w.UINT, w.UINT]
        u.DefWindowProcW.argtypes, u.DefWindowProcW.restype = [w.HWND, w.UINT, w.WPARAM, w.LPARAM], ctypes.c_ssize_t
        k.GetModuleHandleW.restype, k.GetModuleHandleW.argtypes = w.HMODULE, [w.LPCWSTR]
        hwnd = u.CreateWindowExW(0, "STATIC", "cclips input", 0, 0, 0, 0, 0, w.HWND(-3), None, k.GetModuleHandleW(None), None)    # message-only
        if not hwnd:
            raise OSError(ctypes.get_last_error(), "no input window")
        use = ([(1, 2)] if self.want_mouse else []) + ([(1, 4), (1, 5)] if self.want_pads else [])
        arr = (Dev * len(use))(*[Dev(p, us, 0x100, hwnd) for p, us in use])          # 0x100: also while the game has focus
        if not u.RegisterRawInputDevices(arr, len(use), ctypes.sizeof(Dev)):
            raise OSError(ctypes.get_last_error(), "raw input refused")
        ids: dict = {}

        def pid_of(h):
            if h not in ids:
                inf = Info(ctypes.sizeof(Info))
                n = w.UINT(ctypes.sizeof(Info))
                ok = u.GetRawInputDeviceInfoW(h, 0x2000000B, ctypes.byref(inf), ctypes.byref(n))
                ids[h] = (inf.vid, inf.pid) if ok not in (0, 0xFFFFFFFF) and inf.type == 2 else (0, 0)
            return ids[h]
        head = 8 + 2 * ctypes.sizeof(ctypes.c_void_p)
        buf, msg = ctypes.create_string_buffer(4096), Msg()
        ptr = ctypes.sizeof(ctypes.c_void_p)
        big = (ctypes.c_uint64 * 8192)()               # 64 KB, lined up the way Windows wants it
        u.GetRawInputBuffer.argtypes, u.GetRawInputBuffer.restype = [ctypes.c_void_p, ctypes.POINTER(w.UINT), w.UINT], w.UINT
        view, bulk = memoryview(big).cast("B"), ptr == 8
        while not self.quit.is_set():
            got = False
            # Gaming mice report 1000 to 8000 times a second. Taking all reports at once costs one call instead of four per report.
            while bulk:
                n = w.UINT(ctypes.sizeof(big))
                r = u.GetRawInputBuffer(big, ctypes.byref(n), head)
                if r == 0xFFFFFFFF:
                    bulk = False                       # not available: one by one, below
                if r in (0, 0xFFFFFFFF):
                    break
                got = True
                self.handle_many(view, r, head, pid_of)
            while u.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                got = True
                if msg.message == 0x00FF:
                    n = w.UINT(4096)
                    r = u.GetRawInputData(msg.lp, 0x10000003, buf, ctypes.byref(n), head)
                    if r not in (0, 0xFFFFFFFF):
                        raw = buf.raw[:r]
                        self.handle(int.from_bytes(raw[0:4], "little"), int.from_bytes(raw[8:8 + ctypes.sizeof(ctypes.c_void_p)], "little"), raw[head:], pid_of)
                u.DefWindowProcW(msg.hwnd, msg.message, msg.wp, msg.lp)
            time.sleep(0.008 if bulk else 0.004 if got else 0.008)
        off = (Dev * len(use))(*[Dev(p, us, 0x1, None) for p, us in use])
        u.RegisterRawInputDevices(off, len(use), ctypes.sizeof(Dev))
        u.DestroyWindow(hwnd)


# ------------------------------------------------------------------ the log
class InputLog:
    """What was held at any moment: full states, stored only when something changed. Each entry is (time, state)."""

    def __init__(self):
        self.t: list = []
        self.s: list = []
        self.lock = threading.Lock()

    def add(self, t: float, state: tuple):
        with self.lock:
            self.t.append(t)
            self.s.append(state)

    def trim(self, before: float):
        with self.lock:
            i = bisect.bisect_right(self.t, before) - 1          # keep the state that was current at `before`
            if i > 500:
                del self.t[:i], self.s[:i]

    def cut(self, a: float, b: float) -> "InputLog":
        out = InputLog()
        with self.lock:
            i, j = max(bisect.bisect_right(self.t, a) - 1, 0), bisect.bisect_right(self.t, b)
            out.t, out.s = self.t[i:j], self.s[i:j]
        return out

    def at(self, t: float) -> tuple | None:
        i = bisect.bisect_right(self.t, t) - 1
        return self.s[i] if i >= 0 else (self.s[0] if self.s and self.t[0] - t < 0.05 else None)


EMPTY = (frozenset(), 0.0, 0.0, 0, NO_PAD)        # held keys and buttons, mouse speed x, y, wheel, controller


class InputHub:
    """One background thread that looks at every chosen input 125 times a second."""

    def __init__(self):
        self.log, self.state = InputLog(), EMPTY
        self.keep_from = lambda: time.time() - 60          # the app says how far back clips can reach
        self.thread: threading.Thread | None = None
        self.raw: RawInput | None = None
        self.stop_ev = threading.Event()
        self.keys: list = []
        self.demo = None
        self.lock = threading.Lock()
        self.failed = ""

    @property
    def running(self) -> bool:
        return bool(self.thread and self.thread.is_alive())

    def start(self, keys: list, mouse: bool, pad: bool):
        want = (tuple(k for k in keys if k in VK), mouse, pad)
        if self.running and want == getattr(self, "_want", None):
            return
        self.stop()
        self._want = want
        if os.environ.get("CCLIPS_NO_INPUT"):
            return
        self.stop_ev = threading.Event()
        self.raw = RawInput(mouse, pad) if IS_WIN and (mouse or pad) else None
        self.raw and self.raw.start()
        self.thread = threading.Thread(target=self._run, args=(want[0], mouse, pad, self.stop_ev, self.raw), daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_ev.set()
        if self.raw:
            self.raw.quit.set()
            # Windows keeps one raw input registration per device type and program. The old reader removes it when it ends, so it
            # must be gone before a new one registers, or the new one goes deaf (mouse movement vanished after changing settings).
            self.raw.is_alive() and self.raw.join(3)
        self.thread and self.thread.join(1)
        self.thread = self.raw = None
        if self.log.s and self.log.s[-1] != EMPTY:
            self.log.add(time.time(), EMPTY)          # nothing stays pressed while nobody is looking
        self.state = EMPTY

    def error(self) -> str:
        return self.failed or (self.raw.error if self.raw else "")

    def _run(self, *a):
        self.failed = ""
        try:
            self._watch(*a)
        except Exception as e:  # noqa: BLE001 - shown on the Overlays page and in the log; the app starts a new reader by itself
            self.failed = f"{type(e).__name__}: {e}"

    def _watch(self, keys, mouse, pad, stop, raw):
        down = ctypes.WinDLL("user32").GetAsyncKeyState if IS_WIN else (lambda _v: 0)
        xin = XInput() if pad else None
        codes = [(k, VK[k]) for k in keys] + ([(k, v) for k, v in MOUSE_VK.items()] if mouse else [])
        vx = vy = 0.0
        recent: deque = deque(maxlen=4)
        last, n = None, 0
        while not stop.wait(1 / RATE):
            now = time.time()
            held = frozenset(k for k, v in codes if down(v) & 0x8000)
            dx, dy, wheel = raw.take() if raw and mouse else (0, 0, 0)
            recent.append((dx, dy))
            vx, vy = sum(r[0] for r in recent) / 4, sum(r[1] for r in recent) / 4
            p = xin.read() if xin else None
            if p is None and raw and raw.pad and now - raw.pad_t < 2.0:
                p = raw.pad
            st = (held, round(vx, 1), round(vy, 1), wheel, p or NO_PAD)
            self.state = st
            if st != last:
                self.log.add(now, st)
                last = st
            n += 1
            if n % 500 == 0:
                self.log.trim(self.keep_from())
