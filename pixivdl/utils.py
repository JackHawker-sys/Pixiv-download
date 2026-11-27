"""Small helpers: safe file names, parsing artist IDs, locating ffmpeg."""

import os
import re
import shutil
from pathlib import Path

from .config import FFMPEG_PATH, MAX_TITLE_LEN, SCRIPT_DIR, WINDOWS_RESERVED
from .control import log


def safe_name(name: str, max_len: int = MAX_TITLE_LEN) -> str:
    """Turn a title into a valid Windows folder/file name."""
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name or "")
    name = re.sub(r"\s+", " ", name).strip()
    name = name[:max_len].rstrip(" .")
    if not name:
        name = "untitled"
    if name.upper() in WINDOWS_RESERVED:
        name += "_"
    return name


def parse_user_ids(texts) -> list:
    ids = []
    for text in texts:
        for token in re.split(r"[\s,;]+", text.strip()):
            if not token:
                continue
            m = (re.search(r"users/(\d+)", token)
                 or re.search(r"[?&]id=(\d+)", token)
                 or re.fullmatch(r"(\d+)", token))
            if m:
                if m.group(1) not in ids:
                    ids.append(m.group(1))
            else:
                log(f"[!] Unrecognised ID/link: {token}")
    return ids


def find_ffmpeg():
    if FFMPEG_PATH and Path(FFMPEG_PATH).exists():
        return FFMPEG_PATH
    local = SCRIPT_DIR / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
    if local.exists():
        return str(local)
    return shutil.which("ffmpeg")
