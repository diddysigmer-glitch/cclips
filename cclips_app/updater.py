"""Update checks. Source is either a GitHub "owner/repo" (latest release) or a URL to a
version.json manifest: {"version": "1.2.0", "url": "https://...", "notes": "..."}"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

from .core import IS_WIN, VERSION


def parse_version(s: str) -> tuple:
    nums = [int(n) for n in re.findall(r"\d+", str(s))[:4]]
    return tuple(nums + [0] * (4 - len(nums)))


def pick_asset(assets: list) -> str:
    """The release file this install can apply by itself: the setup .exe for an installed app, the .zip for a source copy."""
    files = [(a.get("name", "").lower(), a.get("browser_download_url", "")) for a in assets]
    frozen = bool(getattr(sys, "frozen", False))
    order = ([lambda n: n.endswith(".exe") and "setup" in n, lambda n: n.endswith(".zip")] if frozen
             else [lambda n: n.endswith(".zip") and "setup" not in n, lambda n: n.endswith(".zip")])
    order.append(lambda n: n.endswith((".exe", ".zip", ".msi")))
    for ok in order:
        for n, u in files:
            if u and ok(n):
                return u
    return ""


def kind_of(url: str) -> str:
    u = (url or "").lower().split("?")[0]
    return "installer" if u.endswith(".exe") else "zip" if u.endswith(".zip") else "page"


def check(source: str, timeout: float = 10.0) -> dict:
    """Returns dict(current, latest, newer(bool), url, notes). Raises RuntimeError on failure."""
    source = (source or "").strip()
    if not source:
        raise RuntimeError("No update source set. Add your GitHub repo (owner/repo) in Settings > Updates.")
    if source.startswith("http"):
        url = source
    else:
        url = f"https://api.github.com/repos/{source.strip('/')}/releases/latest"
    req = urllib.request.Request(url, headers={"User-Agent": f"cclips/{VERSION}", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
    except Exception as e:
        raise RuntimeError(f"Could not reach the update server: {e}")
    if "tag_name" in data:                      # GitHub release
        latest, page = data["tag_name"], data.get("html_url", "")
        assets = data.get("assets") or []
        dl = pick_asset(assets) or page
        digest = next((str(a.get("digest") or "") for a in assets if a.get("browser_download_url") == dl), "")
        notes = (data.get("body") or "")[:600]
    else:                                       # manifest
        latest = str(data.get("version", ""))
        dl, notes = data.get("url", ""), str(data.get("notes", ""))[:600]
        digest = str(data.get("digest", ""))
    if not latest:
        raise RuntimeError("The update source did not list a version.")
    return dict(current=VERSION, latest=latest.lstrip("vV"), newer=parse_version(latest) > parse_version(VERSION),
                url=dl, notes=notes, digest=digest)


# --------------------------------------------------------------------------- installing
def app_root() -> Path:
    return Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent


def download(url: str, dest_dir: Path, progress=None, cancel=None) -> Path:
    name = re.sub(r"[^\w.\-]", "_", url.split("?")[0].rsplit("/", 1)[-1]) or "update.bin"
    out = dest_dir / name
    req = urllib.request.Request(url, headers={"User-Agent": f"cclips/{VERSION}"})
    with urllib.request.urlopen(req, timeout=30) as r, open(out, "wb") as f:
        total, got = int(r.headers.get("Content-Length") or 0), 0
        while True:
            if cancel is not None and cancel.is_set():
                raise RuntimeError("Cancelled")
            chunk = r.read(1 << 18)
            if not chunk:
                break
            f.write(chunk)
            got += len(chunk)
            if progress and total:
                progress(got / total)
    return out


def _safe_extract(zpath: Path, dest: Path):
    with zipfile.ZipFile(zpath) as z:
        root = dest.resolve()
        for m in z.namelist():
            if not (dest / m).resolve().is_relative_to(root):
                raise RuntimeError("The update file contains an unsafe path.")
        z.extractall(dest)


def _content_root(d: Path) -> Path:
    """If the zip holds one top folder (cclips/...), the app files are inside it."""
    items = [p for p in d.iterdir()]
    return items[0] if len(items) == 1 and items[0].is_dir() else d


def verify(f: Path, digest: str) -> None:
    """Compare with the SHA-256 GitHub lists for the file. Catches broken or swapped downloads."""
    algo, _, want = (digest or "").partition(":")
    if algo.lower() != "sha256" or not want:
        return
    h = hashlib.sha256()
    with open(f, "rb") as src:
        while chunk := src.read(1 << 20):
            h.update(chunk)
    if h.hexdigest() != want.strip().lower():
        raise RuntimeError("The downloaded update does not match the release on GitHub, so it was not installed. Try again.")


def prepare(url: str, progress=None, cancel=None, digest: str = "") -> dict:
    """Download the update and unpack it. Returns what launch() needs."""
    work = Path(tempfile.mkdtemp(prefix="cclips_update_"))
    kind = kind_of(url)
    if kind == "page":
        raise RuntimeError("This release has no installer or zip to install from inside the app.")
    f = download(url, work, progress, cancel)
    verify(f, digest)
    if kind == "installer":
        return dict(kind="installer", path=str(f), work=str(work))
    ex = work / "files"
    ex.mkdir()
    _safe_extract(f, ex)
    src = _content_root(ex)
    if not any((src / n).exists() for n in ("cclips.py", "cclips.exe", "cclips_app")):
        raise RuntimeError("The update zip does not look like cclips.")
    return dict(kind="zip", src=str(src), work=str(work))


def _relaunch_cmd(root: Path) -> list:
    if getattr(sys, "frozen", False):
        return [str(Path(sys.executable))]
    exe = sys.executable
    if IS_WIN and exe.lower().endswith("python.exe"):
        exe = exe[:-10] + "pythonw.exe"
    return [exe, str(root / "cclips.py")]


def write_script(prep: dict, pid: int, root: Path | None = None) -> Path:
    """Script that waits for cclips to exit, copies the new files over the old, and starts cclips again."""
    root = root or app_root()
    cmd = _relaunch_cmd(root)
    work = Path(prep["work"])
    if IS_WIN:
        p = work / "apply_update.bat"
        quoted = " ".join(f'"{c}"' for c in cmd)
        p.write_text(
            "@echo off\r\nchcp 65001 >nul\r\n"
            f":wait\r\ntasklist /FI \"PID eq {pid}\" 2>nul | find \"{pid}\" >nul\r\n"
            "if not errorlevel 1 (timeout /t 1 /nobreak >nul & goto wait)\r\n"
            f'xcopy /E /Y /I /Q "{prep["src"]}\\*" "{root}\\" >nul\r\n'
            f'start "" {quoted}\r\n'
            "(goto) 2>nul & del \"%~f0\"\r\n", "utf-8")
        return p
    p = work / "apply_update.sh"
    quoted = " ".join(f"'{c}'" for c in cmd)
    p.write_text("#!/bin/sh\n"
                 f"while kill -0 {pid} 2>/dev/null; do sleep 1; done\n"
                 f"cp -R '{prep['src']}'/. '{root}'/\n"
                 f"nohup {quoted} >/dev/null 2>&1 &\n", "utf-8")
    p.chmod(0o755)
    return p


def launch(prep: dict, pid: int | None = None, root: Path | None = None):
    """Start the installer / apply script detached. The caller must quit cclips right after."""
    pid = pid or os.getpid()
    if prep["kind"] == "installer":
        cmd = [prep["path"], "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CLOSEAPPLICATIONS"]
    else:
        sc = write_script(prep, pid, root)
        cmd = ["cmd", "/c", str(sc)] if IS_WIN else ["/bin/sh", str(sc)]
    flags = (0x00000008 | 0x00000200 | 0x08000000) if IS_WIN else 0     # detached, new group, no window
    subprocess.Popen(cmd, creationflags=flags, close_fds=True, start_new_session=not IS_WIN,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
