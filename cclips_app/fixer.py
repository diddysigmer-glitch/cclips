"""Clip health checks and the auto-fix engine."""
from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path

from .core import Tools, filter_has_option, probe, run


@dataclass
class Issue:
    path: str
    code: str
    severity: str        # "error" | "warn" | "info"
    text: str
    fixable: bool = True
    action: str = "Fix"  # button label


def mp4_atoms(path) -> list[str]:
    """Top-level MP4 box types in file order."""
    out, size = [], os.path.getsize(path)
    with open(path, "rb") as f:
        pos = 0
        while pos + 8 <= size:
            f.seek(pos)
            hdr = f.read(8)
            if len(hdr) < 8:
                break
            sz = int.from_bytes(hdr[:4], "big")
            typ = hdr[4:8].decode("latin1")
            if sz == 1:
                sz = int.from_bytes(f.read(8), "big")
            elif sz == 0:
                sz = size - pos
            out.append(typ)
            if sz < 8:
                break
            pos += sz
    return out


def diagnose(tools: Tools, path, deep=True) -> list[Issue]:
    path = str(path)
    iss: list[Issue] = []
    try:
        size = os.path.getsize(path)
    except OSError as e:
        return [Issue(path, "missing", "error", f"File cannot be read: {e}", False)]
    if size < 2048:
        return [Issue(path, "empty", "error", "The file is empty or almost empty.", False)]
    try:
        atoms = mp4_atoms(path)
    except OSError:
        atoms = []
    try:
        info = probe(tools, path)
    except Exception:
        return [Issue(path, "unreadable", "error",
                      "The file is damaged (no readable MP4 index). Usually the recording was cut off.",
                      True, "Try repair")]
    if not info["has_video"] or info["duration"] <= 0:
        return [Issue(path, "no_video", "error", "No playable video stream was found.", False)]
    if "moov" in atoms and "mdat" in atoms and atoms.index("moov") > atoms.index("mdat"):
        iss.append(Issue(path, "no_faststart", "warn",
                         "The index is at the end of the file, so browsers and chat apps cannot start it quickly."))
    webm = path.lower().endswith(".webm")          # VP9/AV1 + Opus is exactly what belongs in a WebM
    if info["vcodec"] != "h264" and not webm:
        good = info["vcodec"] in ("hevc", "av1")    # a choice, not a fault: say so, but never convert it behind the user's back
        iss.append(Issue(path, "vcodec", "info" if good else "warn",
                         f"Video codec is {info['vcodec'] or 'unknown'}, not H.264. Many browsers and Discord will not preview it.",
                         True, "Convert to H.264" if good else "Fix"))
    elif info["pix_fmt"] and info["pix_fmt"] != "yuv420p":
        iss.append(Issue(path, "pixfmt", "warn",
                         f"Pixel format is {info['pix_fmt']}. Browsers and Discord only play yuv420p."))
    bad_a = [a for a in info["audio"] if a["codec"] != "aac" and not webm]
    if bad_a:
        iss.append(Issue(path, "acodec", "warn", f"Audio codec is {bad_a[0]['codec']}, not AAC."))
    if info["audio"]:
        starts = [a["start"] for a in info["audio"]]
        if abs(max(starts + [info["v_start"]]) - min(starts + [info["v_start"]])) > 0.15:
            iss.append(Issue(path, "av_offset", "warn",
                             "Audio and video start at different times, so sound may be out of sync."))
    if len(info["audio"]) > 1 and info.get("mix_index") is None:    # clips with a Mix track already play everything
        iss.append(Issue(path, "multitrack", "info",
                         f"{len(info['audio'])} separate audio tracks. Most players and Discord only play the first, "
                         "so your mic or desktop sound may be missing when shared.",
                         True, "Make shareable copy"))
    if deep:
        r = run([tools.ffmpeg, "-v", "error", "-i", path, "-f", "null", "-"])
        err = [l for l in r.stderr.splitlines() if l.strip()]
        if err or r.returncode:
            iss.append(Issue(path, "decode", "error",
                             f"Decoding errors found ({len(err)}): {err[0][:110] if err else 'decode failed'}"))
    return iss


def _replace_original(tools, path: Path, fixed: Path, orig_info: dict | None, backup_dir: Path | None) -> None:
    new = probe(tools, fixed)
    if not new["has_video"] or new["duration"] < 0.5:
        raise RuntimeError("The repaired file is not playable.")
    if orig_info and orig_info["duration"] > 2 and new["duration"] < orig_info["duration"] * 0.5:
        raise RuntimeError("The repair would have dropped more than half of the clip, so it was not applied.")
    if backup_dir is not None:
        backup_dir.mkdir(parents=True, exist_ok=True)
        dest = backup_dir / path.name
        n = 1
        while dest.exists():
            dest = backup_dir / f"{path.stem}.{n}{path.suffix}"
            n += 1
        shutil.move(str(path), dest)
    os.replace(str(fixed), str(path))


def apply_fix(tools: Tools, path, issues: list[Issue], keep_backup=True) -> tuple[bool, str, str]:
    """Fix everything fixable for one file. Returns (ok, message, resulting_path)."""
    path = Path(path)
    codes = {i.code for i in issues if i.path == str(path)}
    if "multitrack" in codes and not (codes - {"multitrack", "no_faststart"}):
        out = path.with_name(path.stem + "_share.mp4")
        make_share_copy(tools, path, out)
        return True, f"Created shareable copy {out.name} with mic and desktop mixed.", str(out)
    reencode_v = bool(codes & {"vcodec", "pixfmt", "decode"})
    reencode_a = bool(codes & {"acodec", "av_offset", "decode"})
    damaged = "unreadable" in codes
    orig = None
    if not damaged:
        try:
            orig = probe(tools, path)
        except Exception:
            damaged = True
    ext = path.suffix.lower() if path.suffix.lower() in (".mp4", ".mkv", ".mov", ".webm") else ".mp4"
    tmp = path.with_name(path.stem + ".fixing" + ext)        # keep the container the file name promises
    cmd = [tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y"]
    if damaged or "decode" in codes:
        cmd += ["-fflags", "+genpts+discardcorrupt", "-err_detect", "ignore_err"]
    cmd += ["-i", str(path), "-map", "0:v:0", "-map", "0:a?"]
    cmd += ["-c:v", "libx264", "-crf", "18", "-preset", "veryfast", "-pix_fmt", "yuv420p"] if reencode_v else ["-c:v", "copy"]
    cmd += ["-c:a", "aac", "-b:a", "160k", "-af", "aresample=async=1:first_pts=0"] if reencode_a else ["-c:a", "copy"]
    cmd += ["-avoid_negative_ts", "make_zero"] + (["-movflags", "+faststart"] if ext in (".mp4", ".mov") else []) + [str(tmp)]
    r = run(cmd)
    if r.returncode != 0 or not tmp.exists():
        tmp.unlink(missing_ok=True)
        msg = r.stderr.strip().splitlines()[-1] if r.stderr.strip() else "ffmpeg failed"
        if damaged:
            msg = "Repair failed, the recording's index is missing so nothing can be recovered. " + msg
        return False, msg, str(path)
    try:
        _replace_original(tools, path, tmp, orig, Path(path.parent / ".cclips_backup") if keep_backup else None)
    except Exception as e:
        tmp.unlink(missing_ok=True)
        return False, str(e), str(path)
    what = []
    if "no_faststart" in codes: what.append("moved index to the front")
    if reencode_v: what.append("re-encoded video to H.264")
    if reencode_a: what.append("re-aligned and re-encoded audio")
    if damaged: what.append("rebuilt the file")
    return True, "Fixed: " + (", ".join(what) or "remuxed") + ("." if not keep_backup else ". Original kept in .cclips_backup."), str(path)


def make_share_copy(tools: Tools, src, out) -> None:
    """Copy for sharing: H.264/AAC, all audio tracks mixed into one, index at the front."""
    info = probe(tools, src)
    cmd = [tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(src), "-map", "0:v:0"]
    n = len(info["audio"])
    if n > 1:
        ins = "".join(f"[0:a:{i}]" for i in range(n))
        mix = (f"amix=inputs={n}:duration=longest:normalize=0" if filter_has_option(tools.ffmpeg, "amix", "normalize")
               else f"amix=inputs={n}:duration=longest,volume={n}")
        cmd += ["-filter_complex", f"{ins}{mix},alimiter=limit=0.95[a]", "-map", "[a]"]
    elif n == 1:
        cmd += ["-map", "0:a:0"]
    if info["vcodec"] == "h264" and info["pix_fmt"] in ("", "yuv420p"):
        cmd += ["-c:v", "copy"]
    else:
        cmd += ["-c:v", "libx264", "-crf", "18", "-preset", "veryfast", "-pix_fmt", "yuv420p"]
    if n:
        cmd += ["-c:a", "aac", "-b:a", "160k", "-metadata:s:a:0", "title=Mixed",
                "-metadata:s:a:0", "handler_name=Mixed"]
    cmd += ["-movflags", "+faststart", str(out)]
    r = run(cmd)
    if r.returncode or not Path(out).exists():
        raise RuntimeError("Could not create the shareable copy: " + r.stderr.strip()[-300:])
