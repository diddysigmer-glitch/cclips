"""Share a clip through a free anonymous file host and get a link anyone can open in a browser."""
from __future__ import annotations

import http.client
import os
import re
import socket
import tempfile
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlparse

from . import fixer
from .core import VERSION, Tools, probe
from .export import HW_MARKERS, Job, Track, resolve_encoder, run_export

PROVIDERS = {
    "Litterbox (temporary)": dict(
        url="https://litterbox.catbox.moe/resources/internals/api.php", limit_mb=1000,
        expiries=["1h", "12h", "24h", "72h"], temp=True,
        blurb="Free, no account. Link expires automatically. Files up to 1 GB."),
    "Catbox (permanent)": dict(
        url="https://catbox.moe/user/api.php", limit_mb=200, expiries=[], temp=False,
        blurb="Free, no account. Link stays up. Files up to 200 MB."),
}

CONSENT_TEXT = (
    "Uploading sends this clip to a free third-party host ({host}). Nothing is encrypted and "
    "anyone who has the link can watch and download it, including your desktop audio and microphone.\n\n"
    "Do not upload clips that show passwords, private chats or personal information. You cannot "
    "delete a file from cclips once it is uploaded."
)


def _safe_name(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", name)[:80] or "clip.mp4"


def upload(path, provider: str, expiry: str = "72h", progress=lambda f: None,
           cancel: threading.Event | None = None, stats: dict | None = None) -> str:
    cancel = cancel or threading.Event()
    prov = PROVIDERS[provider]
    size = os.path.getsize(path)
    if size > prov["limit_mb"] * 1024 * 1024:
        raise RuntimeError(f"{provider} accepts files up to {prov['limit_mb']} MB, this one is {size / 1048576:.0f} MB.")
    u = urlparse(prov["url"])
    boundary = "----cclips" + uuid.uuid4().hex
    fields = {"reqtype": "fileupload"}
    if prov["temp"]:
        fields["time"] = expiry
    else:
        fields["userhash"] = ""
    head = "".join(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'
                   for k, v in fields.items())
    head += (f'--{boundary}\r\nContent-Disposition: form-data; name="fileToUpload"; '
             f'filename="{_safe_name(os.path.basename(str(path)))}"\r\nContent-Type: video/mp4\r\n\r\n')
    head, tail = head.encode(), f"\r\n--{boundary}--\r\n".encode()
    conn = http.client.HTTPSConnection(u.netloc, timeout=120)
    try:
        conn.connect()
        try:      # a big send buffer keeps the line full on fast connections to far away servers
            conn.sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4 << 20)
        except OSError:
            pass
        t0 = time.time()
        conn.putrequest("POST", u.path)
        conn.putheader("Content-Type", f"multipart/form-data; boundary={boundary}")
        conn.putheader("Content-Length", str(len(head) + size + len(tail)))
        conn.putheader("User-Agent", f"cclips/{VERSION}")
        conn.endheaders()
        conn.send(head)
        sent = 0
        with open(path, "rb") as f:
            while True:
                if cancel.is_set():
                    raise RuntimeError("Upload cancelled.")
                chunk = f.read(1 << 20)
                if not chunk:
                    break
                conn.send(chunk)
                sent += len(chunk)
                progress(sent / size * 0.97)
        conn.send(tail)
        resp = conn.getresponse()
        body = resp.read().decode("utf-8", "replace").strip()
        if stats is not None:
            stats["speed"] = size / max(time.time() - t0, 0.05)          # bytes per second, for the next plan
    finally:
        conn.close()
    if resp.status != 200 or not body.startswith("http"):
        raise RuntimeError(f"The host rejected the upload ({resp.status}): {body[:200]}")
    progress(1.0)
    return body.splitlines()[0].strip()


def fast_plan(info: dict, limit: int, speed: float, gpu: bool) -> dict:
    """Is a smaller copy worth making? Compares `make it + send it` with `send the original`. speed: bytes per second."""
    dur, h = max(info["duration"], 0.1), min(info["height"], 1080)
    w = info["width"] * h / max(info["height"], 1)
    fps = min(info["fps"], 60)
    kbps = min(max(w * h * fps * 0.065 / 1000, 1500), 9000)                       # 1080p60: about 8000, looks clean
    kbps = min(kbps, limit * 0.92 * 8 / dur / 1000 - 160)
    small = (kbps + 160) * 1000 / 8 * dur
    rate = (420 if gpu else 130) * (1920 * 1080) / max(info["width"] * info["height"], 1)          # frames per second, careful guesses
    make = dur * info["fps"] / rate + 1.0
    direct, via = info["size"] / speed, make + small / speed
    must = info["size"] > limit * 0.97
    return dict(go=must or via < direct * 0.8, kbps=int(max(kbps, 200)), height=h, fps=60 if info["fps"] > 61 else 0, small=small, direct=direct, via=via)


def prepare(tools: Tools, src, provider: str, progress=lambda f: None, cancel=None, fast: bool = False, speed: float = 0.0) -> tuple[str, bool, str]:
    """Make a copy that plays everywhere and fits the host. Returns (path, is_temp, note)."""
    limit = PROVIDERS[provider]["limit_mb"] * 1024 * 1024
    info = probe(tools, src)
    issues = [i for i in fixer.diagnose(tools, src, deep=False) if i.fixable]
    codes = {i.code for i in issues}
    tmpdir = Path(tempfile.mkdtemp(prefix="cclips_share_"))
    out = tmpdir / (Path(src).stem + "_share.mp4")
    if fast and info["has_video"]:
        gpu = any(m in resolve_encoder(tools.ffmpeg, "h264", "auto", prefer_hw=True) for m in HW_MARKERS)
        plan = fast_plan(info, limit, speed or 2.5e6, gpu)
        if plan["go"]:
            mix = info.get("mix_index")
            tracks = [Track(mix, "Mix")] if mix is not None else [Track(a["index"], a["title"]) for a in info["audio"]]
            job = Job(str(src), str(out), [(0.0, info["duration"])], tracks, info, mix=True, mode="bitrate", bitrate_kbps=plan["kbps"],
                      height=str(plan["height"]), fps_cap=plan["fps"], preset="veryfast", audio_kbps=128)
            res = run_export(job, tools.ffmpeg, progress, cancel)
            if res["size"] < info["size"] and res["size"] <= limit:
                return str(out), True, f"Made a smaller copy first ({info['size'] / 1048576:.0f} MB to {res['size'] / 1048576:.0f} MB), so it uploads faster."
    if info["size"] > limit * 0.97:
        target_mb = limit / 1048576 * 0.93
        tracks = [Track(a["index"], a["title"]) for a in info["audio"]]
        job = Job(str(src), str(out), [(0.0, info["duration"])], tracks, info, mix=True, mode="size",
                  target_mb=target_mb, preset="medium")
        run_export(job, tools.ffmpeg, progress, cancel)
        return str(out), True, f"Compressed to fit {provider}'s {PROVIDERS[provider]['limit_mb']} MB limit."
    if codes:
        fixer.make_share_copy(tools, src, out)
        return str(out), True, "Prepared a compatible copy (mixed audio, web-ready)."
    return str(src), False, "Clip is already compatible."
