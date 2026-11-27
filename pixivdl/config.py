"""Paths, tunable constants, .env loading and GUI settings (settings.json)."""

import json
import os
import subprocess
from pathlib import Path

from .control import log

# Project root = the folder that contains pixiv_downloader.py and the pixivdl/ package.
SCRIPT_DIR = Path(__file__).resolve().parent.parent


def load_env(path: Path) -> None:
    """Load a .env file (one KEY=VALUE per line) into environment variables.
    No extra library needed; variables already set in the system take priority."""
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        return
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip().removeprefix("export ").strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ.setdefault(key, value)


# ===================== Settings =====================
# The cookie and ffmpeg path live in a .env file next to this .py file (see .env.example):
#   PIXIV_COOKIE=PHPSESSID=12345678_xxxx; ...   (or just the PHPSESSID value)
#   FFMPEG_PATH=C:\ffmpeg\bin\ffmpeg.exe        (leave empty = auto-detect)
# .env is listed in .gitignore, so it is never pushed to GitHub.
load_env(SCRIPT_DIR / ".env")
COOKIE = os.environ.get("PIXIV_COOKIE", "") or os.environ.get("PIXIV_PHPSESSID", "")
FFMPEG_PATH = os.environ.get("FFMPEG_PATH", "")

OUTPUT_DIR = SCRIPT_DIR        # where images are saved (can be changed in the GUI)
SETTINGS_FILE = SCRIPT_DIR / "settings.json"

DELAY_BETWEEN_WORKS = 1.0      # seconds to wait between works
DELAY_BETWEEN_PAGES = 0.3      # seconds to wait after each image (per download thread)
DOWNLOAD_THREADS = 3           # images downloaded in parallel per work (keep it low)
CONVERT_WORKERS = max(1, (os.cpu_count() or 2) - 1)   # processes used to build animations

# Defaults for the first run (afterwards the GUI remembers choices in settings.json)
UGOIRA_FORMATS = ("apng", "gif")   # any of: "gif", "apng", "webm"
WEBM_QUALITY = "lossless"          # "lossless" | "high" | "light"

REQUEST_RETRIES = 3            # retries per request
RETRY_ROUNDS = 2               # extra rounds for failed works at the end of a run
RETRY_ROUND_WAIT = 30          # seconds to wait before each retry round
MAX_TITLE_LEN = 80             # max name length (avoids long-path errors on Windows)
STATE_FILE = ".pixiv_state.json"

ALL_FORMATS = ("gif", "apng", "webm")
WEBM_ARGS = {
    "lossless": ["-lossless", "1"],
    "high": ["-crf", "18", "-b:v", "0", "-pix_fmt", "yuv420p"],
    "light": ["-crf", "30", "-b:v", "0", "-pix_fmt", "yuv420p"],
}
WEBM_LABELS = {"lossless": "Lossless", "high": "High (CRF 18)", "light": "Light (CRF 30)"}

API = "https://www.pixiv.net/ajax"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
    ),
    "Referer": "https://www.pixiv.net/",   # i.pximg.net returns 403 without it
    "Accept-Language": "ja,en;q=0.9",
}
WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL",
                    *(f"COM{i}" for i in range(1, 10)),
                    *(f"LPT{i}" for i in range(1, 10))}
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)   # no console window pops up on Windows


def load_settings() -> dict:
    s = {"formats": list(UGOIRA_FORMATS), "webm_quality": WEBM_QUALITY,
         "threads": DOWNLOAD_THREADS, "output_dir": "", "recent": [],
         "authors_text": "", "appearance": "System"}
    try:
        s.update(json.loads(SETTINGS_FILE.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        pass
    s.pop("cookie", None)     # never store the cookie
    return s


def save_settings(s: dict) -> None:
    s = {k: v for k, v in s.items() if k != "cookie"}
    try:
        SETTINGS_FILE.write_text(json.dumps(s, ensure_ascii=False, indent=1),
                                 encoding="utf-8")
    except OSError as e:
        log(f"[!] Could not save settings.json: {e}")


def remember_author(settings: dict, uid: str, name: str) -> None:
    recent = [r for r in settings.get("recent", []) if r.get("id") != uid]
    recent.insert(0, {"id": uid, "name": name})
    settings["recent"] = recent[:20]
