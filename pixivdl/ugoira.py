"""Ugoira (animated works): zip + animation.json handling and GIF/APNG/WebM building.

make_previews() runs inside worker processes, so this module must stay importable
on its own (no GUI imports)."""

import io
import json
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path

try:
    from PIL import Image
    HAS_PIL = True
except ImportError:
    HAS_PIL = False

from .config import NO_WINDOW, WEBM_ARGS


ANIMATION_JSON = "animation.json"


def zip_frames(zip_path: Path):
    """Return the frame list from the zip's animation.json, or None if missing/broken."""
    try:
        with zipfile.ZipFile(zip_path) as zf:
            if ANIMATION_JSON in zf.namelist():
                return json.loads(zf.read(ANIMATION_JSON).decode("utf-8"))
    except (OSError, zipfile.BadZipFile, ValueError):
        pass
    return None


def pack_animation_json(zip_path: Path, frames: list) -> None:
    """Write animation.json into the zip (same as Pixiv Toolkit Next's default format)."""
    with zipfile.ZipFile(zip_path, "a") as zf:
        zf.writestr(ANIMATION_JSON, json.dumps(frames, ensure_ascii=False))


def preview_paths(base: Path, formats) -> list:
    return [base.with_name(f"{base.name}.{ext}") for ext in formats]


def _make_webm(zf, frames, dest: Path, quality: str, ffmpeg: str) -> None:
    """Build a VP9 WebM with ffmpeg, keeping the exact frame count and per-frame timing."""
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        lines = ["ffconcat version 1.0"]
        last = None
        for i, fr in enumerate(frames):
            name = f"{i:06d}{Path(fr['file']).suffix or '.jpg'}"
            (td / name).write_bytes(zf.read(fr["file"]))
            # framerate 1000 -> millisecond-accurate timing (ffmpeg rounds to 40ms by default)
            lines += [f"file '{name}'", "option framerate 1000",
                      f"duration {int(fr['delay']) / 1000:.3f}"]
            last = name
        # repeat the last frame so the video keeps the last frame's display time
        lines += [f"file '{last}'", "option framerate 1000"]
        (td / "list.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
        out = td / "out.webm"
        cmd = [ffmpeg, "-y", "-v", "error", "-f", "concat", "-safe", "0",
               "-i", str(td / "list.txt"), "-fps_mode", "passthrough",
               "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2",
               "-c:v", "libvpx-vp9", *WEBM_ARGS.get(quality, WEBM_ARGS["lossless"]),
               "-row-mt", "1", "-deadline", "good", "-cpu-used", "4", "-an", str(out)]
        res = subprocess.run(cmd, capture_output=True, creationflags=NO_WINDOW)
        if res.returncode != 0:
            err = res.stderr.decode("utf-8", "replace").strip().splitlines()
            raise RuntimeError("ffmpeg: " + (err[-1] if err else f"exit code {res.returncode}"))
        tmp = dest.with_name(dest.name + ".part")
        shutil.move(str(out), str(tmp))
        tmp.replace(dest)


def make_previews(zip_path: str, base: str, formats, webm_quality="lossless",
                  ffmpeg=None) -> list:
    """Runs in a background process: builds GIF/APNG/WebM from the zip (frames + animation.json)."""
    zip_path, base = Path(zip_path), Path(base)
    targets = {ext: base.with_name(f"{base.name}.{ext}") for ext in formats}
    targets = {ext: p for ext, p in targets.items() if not p.exists()}
    if not targets:
        return []
    made = []
    with zipfile.ZipFile(zip_path) as zf:
        frames = json.loads(zf.read(ANIMATION_JSON).decode("utf-8"))
        delays = [int(fr["delay"]) for fr in frames]
        images = None
        if {"apng", "gif"} & targets.keys():
            images = [Image.open(io.BytesIO(zf.read(fr["file"]))).convert("RGB")
                      for fr in frames]
        for ext, dest in targets.items():
            tmp = dest.with_name(dest.name + ".part")
            if ext == "apng":
                # PNG is lossless -> every pixel of the original frames is preserved
                images[0].save(tmp, format="PNG", save_all=True,
                               append_images=images[1:], duration=delays, loop=0,
                               default_image=False, disposal=0, blend=0)
                tmp.replace(dest)
            elif ext == "gif":
                # FASTOCTREE is ~15x faster than Pillow's default quantizer
                pal = [im.quantize(256, method=Image.Quantize.FASTOCTREE,
                                   dither=Image.Dither.FLOYDSTEINBERG) for im in images]
                pal[0].save(tmp, format="GIF", save_all=True, append_images=pal[1:],
                            duration=delays, loop=0, optimize=False, disposal=2)
                tmp.replace(dest)
            elif ext == "webm":
                _make_webm(zf, frames, dest, webm_quality, ffmpeg)
            else:
                continue
            made.append(ext)
    return made


def ugoira_needs_work(author_dir: Path, state: dict, w: dict, opts: dict) -> bool:
    """Is an animated work marked done but missing its zip or a selected format?"""
    folder = state["folders"].get(w["folder"].lower(), w["folder"])
    base = author_dir / folder / f"{folder} - {w['numbers'][0]}"
    if zip_frames(base.with_suffix(".zip")) is None:
        return True
    return not all(p.exists() for p in preview_paths(base, opts["formats"]))
