"""
Pixiv downloader — downloads every illust/manga/ugoira of a pixiv artist.

Run:
    python pixiv_downloader.py                 -> open the GUI (needs customtkinter)
    python pixiv_downloader.py --cli           -> run in the terminal
    python pixiv_downloader.py 1234567 https://www.pixiv.net/users/7654321
                                               -> download right away in the terminal

Setup:
    pip install requests pillow customtkinter
    WebM also needs ffmpeg (5.1 or newer):   winget install Gyan.FFmpeg
    (after installing, open a new terminal / VS Code window so Windows picks up ffmpeg,
     or copy ffmpeg.exe next to this .py file)
    Cookie / ffmpeg path: copy .env.example to .env and fill it in (.env is never pushed to GitHub)

Folder layout:
    <Artist name> (<ID>)/
        <Work title>/
            <Work title> - 1.jpg
            <Work title> - 2.png
        <Animated work title>/
            <Work title> - 1.zip     (original frames + animation.json inside)
            <Work title> - 1.apng    (optional — lossless)
            <Work title> - 1.gif     (optional — 256 colours)
            <Work title> - 1.webm    (optional — VP9 video)
        failed.txt                   (works that did not finish, if any)
        .pixiv_state.json            (managed by the script — DO NOT delete)
    settings.json (next to the .py)  (GUI choices — never contains the cookie)

Rules:
  - Works are downloaded oldest -> newest; image numbers start at 1.
  - Works sharing a title share one folder; older works get the lower numbers,
    newer works continue the sequence.
  - Works are tracked by ID: once downloaded they are skipped, even if the artist renames them.
  - If the artist changes their name, the existing "... (<ID>)" folder is reused.
  - Enabling another animation format later builds it from the existing zip (no re-download).
  - Failed works are retried at the end of the run; anything still failing goes to failed.txt.

For personal use only. Do not repost artwork without the artist's permission.
"""

import getpass
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from concurrent.futures import (ProcessPoolExecutor, ThreadPoolExecutor,
                                as_completed)
from concurrent.futures import TimeoutError as FutureTimeout
from pathlib import Path

import requests

try:
    from PIL import Image
    HAS_PIL = True
except ImportError:
    HAS_PIL = False

SCRIPT_DIR = Path(__file__).resolve().parent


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
COOKIE = os.environ.get("PIXIV_COOKIE", "") or os.environ.get(
    "PIXIV_PHPSESSID", "")
FFMPEG_PATH = os.environ.get("FFMPEG_PATH", "")

# where images are saved (can be changed in the GUI)
OUTPUT_DIR = SCRIPT_DIR
SETTINGS_FILE = SCRIPT_DIR / "settings.json"

DELAY_BETWEEN_WORKS = 1.0      # seconds to wait between works
# seconds to wait after each image (per download thread)
DELAY_BETWEEN_PAGES = 0.3
# images downloaded in parallel per work (keep it low)
DOWNLOAD_THREADS = 3
# processes used to build animations
CONVERT_WORKERS = max(1, (os.cpu_count() or 2) - 1)

# Defaults for the first run (afterwards the GUI remembers choices in settings.json)
UGOIRA_FORMATS = ("apng", "gif")   # any of: "gif", "apng", "webm"
WEBM_QUALITY = "lossless"          # "lossless" | "high" | "light"

REQUEST_RETRIES = 3            # retries per request
RETRY_ROUNDS = 2               # extra rounds for failed works at the end of a run
RETRY_ROUND_WAIT = 30          # seconds to wait before each retry round
# max name length (avoids long-path errors on Windows)
MAX_TITLE_LEN = 80
STATE_FILE = ".pixiv_state.json"
# ====================================================

ALL_FORMATS = ("gif", "apng", "webm")
WEBM_ARGS = {
    "lossless": ["-lossless", "1"],
    "high": ["-crf", "18", "-b:v", "0", "-pix_fmt", "yuv420p"],
    "light": ["-crf", "30", "-b:v", "0", "-pix_fmt", "yuv420p"],
}
WEBM_LABELS = {"lossless": "Lossless",
               "high": "High (CRF 18)", "light": "Light (CRF 30)"}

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
# no console window pops up on Windows
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


# ---------------------------------------------------------------- stop / log / progress
STOP = threading.Event()
LOG_HOOK = None          # set by the GUI to receive log lines
PROGRESS_HOOK = None     # set by the GUI to receive progress updates


class StopRequested(Exception):
    """The user pressed Stop."""


class FatalError(Exception):
    """Error that should not be retried (404, deleted work, no permission...)."""


def check_stop() -> None:
    if STOP.is_set():
        raise StopRequested()


def sleep(sec: float) -> None:
    if STOP.wait(sec):
        raise StopRequested()


def log(msg: str) -> None:
    if LOG_HOOK:
        LOG_HOOK(msg)
        return
    try:
        print(msg, flush=True)
    except Exception:
        pass


def progress(**info) -> None:
    if PROGRESS_HOOK:
        PROGRESS_HOOK(info)


# ---------------------------------------------------------------- helpers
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


# ---------------------------------------------------------------- HTTP
def make_session(cookie: str = None, ask: bool = False) -> requests.Session:
    s = requests.Session()
    s.headers.update(HEADERS)
    adapter = requests.adapters.HTTPAdapter(pool_connections=4,
                                            pool_maxsize=DOWNLOAD_THREADS + 4)
    s.mount("https://", adapter)
    raw = (cookie or "").strip() or COOKIE.strip()
    if not raw and ask:
        try:
            raw = getpass.getpass(
                "Paste PHPSESSID or the full Cookie string (hidden while typing, Enter to skip): "
            ).strip()
        except (EOFError, KeyboardInterrupt):
            raw = ""
    # in case "Cookie: " was copied too
    raw = re.sub(r"^\s*cookie\s*:\s*", "", raw, flags=re.I)

    # Cookies are only sent to *.pixiv.net (the image server i.pximg.net only needs Referer).
    if "=" in raw:                       # full string "a=1; b=2; PHPSESSID=..."
        for part in raw.split(";"):
            if "=" in part:
                k, v = part.split("=", 1)
                s.cookies.set(k.strip(), v.strip(), domain=".pixiv.net")
    elif raw:                            # PHPSESSID value only
        s.cookies.set("PHPSESSID", raw, domain=".pixiv.net")

    if not s.cookies.get("PHPSESSID", domain=".pixiv.net"):
        log("[!] No PHPSESSID -> not logged in, R-18 works will fail to download.")
    return s


def request(s: requests.Session, url: str, *, stream=False, params=None):
    last_err = None
    for attempt in range(1, REQUEST_RETRIES + 1):
        check_stop()
        try:
            r = s.get(url, params=params, stream=stream, timeout=60)
            if r.status_code == 429:
                wait = 60 * attempt
                log(f"    [429] Rate limited, waiting {wait}s...")
                last_err = RuntimeError("429 Too Many Requests")
                sleep(wait)
                continue
            if r.status_code in (401, 403, 404):
                raise FatalError(f"HTTP {r.status_code}")
            r.raise_for_status()
            return r
        except (FatalError, StopRequested):
            raise
        except requests.RequestException as e:
            last_err = e
            if attempt < REQUEST_RETRIES:
                sleep(5 * attempt)
    raise RuntimeError(f"Failed after {REQUEST_RETRIES} attempts: {last_err}")


def api_get(s, path, params=None):
    r = request(s, f"{API}{path}", params=params)
    try:
        data = r.json()
    except ValueError:
        raise RuntimeError("Response is not JSON")
    if data.get("error"):
        raise FatalError(data.get("message") or "API error")
    return data["body"]


def download(s, url: str, dest: Path) -> None:
    tmp = dest.with_name(dest.name + ".part")
    with request(s, url, stream=True) as r:
        with open(tmp, "wb") as f:
            for chunk in r.iter_content(chunk_size=128 * 1024):
                check_stop()
                f.write(chunk)
    tmp.replace(dest)


# ---------------------------------------------------------------- state
def load_state(author_dir: Path, user_id: str) -> dict:
    p = author_dir / STATE_FILE
    if p.exists():
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    return {"user_id": user_id, "counters": {}, "folders": {}, "works": {}}


def save_state(author_dir: Path, state: dict) -> None:
    p = author_dir / STATE_FILE
    tmp = p.with_name(p.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)
    tmp.replace(p)


def find_author_dir(user_id: str, name: str) -> Path:
    """Find an existing '... (<ID>)' folder (the artist may have been renamed), or create one."""
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    suffix = f"({user_id})"
    for d in OUTPUT_DIR.iterdir():
        if d.is_dir() and d.name.endswith(suffix):
            return d
    d = OUTPUT_DIR / f"{safe_name(name, 60)} ({user_id})"
    d.mkdir(parents=True, exist_ok=True)
    return d


def allocate_numbers(state: dict, folder: str, count: int) -> list:
    """Reserve the next `count` numbers in `folder` (case-insensitive, like Windows)."""
    key = folder.lower()
    start = state["counters"].get(key, 0) + 1
    state["counters"][key] = start + count - 1
    # keep the spelling of the first work
    state["folders"].setdefault(key, folder)
    return list(range(start, start + count))


# ---------------------------------------------------------------- ugoira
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
               "-c:v", "libvpx-vp9", *
               WEBM_ARGS.get(quality, WEBM_ARGS["lossless"]),
               "-row-mt", "1", "-deadline", "good", "-cpu-used", "4", "-an", str(out)]
        res = subprocess.run(cmd, capture_output=True, creationflags=NO_WINDOW)
        if res.returncode != 0:
            err = res.stderr.decode("utf-8", "replace").strip().splitlines()
            raise RuntimeError(
                "ffmpeg: " + (err[-1] if err else f"exit code {res.returncode}"))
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


# ---------------------------------------------------------------- one work
def _download_page(s, url: str, dest: Path) -> None:
    if not (dest.exists() and dest.stat().st_size > 0):
        download(s, url, dest)
        sleep(DELAY_BETWEEN_PAGES)


def process_work(s, author_dir: Path, state: dict, wid: str, opts: dict, converter=None):
    """Download whatever is missing for one work.
    Returns True (complete), False (images missing) or a Future (animation building in background)."""
    w = state["works"][wid]
    folder = state["folders"].get(w["folder"].lower(), w["folder"])
    work_dir = author_dir / folder
    work_dir.mkdir(parents=True, exist_ok=True)
    prefix = folder   # file name = "<work folder name> - <number>"

    # ----- animation (ugoira) -----
    if w["type"] == 2:
        base = work_dir / f"{prefix} - {w['numbers'][0]}"
        zip_path = base.with_suffix(".zip")
        if zip_frames(zip_path) is None:
            # layout used by older versions of this script
            old_json = base.with_suffix(".json")
            if zip_path.exists() and old_json.exists():
                frames = json.loads(old_json.read_text(
                    encoding="utf-8"))["frames"]
                pack_animation_json(zip_path, frames)
                old_json.unlink()
            else:
                meta = api_get(s, f"/illust/{wid}/ugoira_meta")
                raw = base.with_name(base.name + ".download.zip")
                download(s, meta["originalSrc"], raw)
                pack_animation_json(raw, meta["frames"])
                raw.replace(zip_path)
        formats = opts["formats"]
        if all(p.exists() for p in preview_paths(base, formats)):
            w["done"] = [0]
            return True
        args = (str(zip_path), str(base), formats,
                opts["webm_quality"], opts["ffmpeg"])
        if converter is None:
            make_previews(*args)
            w["done"] = [0]
            return True
        return converter.submit(make_previews, *args)

    # ----- illust / manga -----
    pages = api_get(s, f"/illust/{wid}/pages")
    # the artist added pages after we downloaded
    if len(pages) > len(w["numbers"]):
        extra = len(pages) - len(w["numbers"])
        w["numbers"] += allocate_numbers(state, folder, extra)
        save_state(author_dir, state)

    done = set(w.get("done", []))
    jobs = {}
    stopped = False
    with ThreadPoolExecutor(max_workers=DOWNLOAD_THREADS) as pool:
        for idx, page in enumerate(pages):
            if idx in done:
                continue
            url = page["urls"]["original"]
            ext = url.rsplit(".", 1)[-1].split("?")[0]
            dest = work_dir / f"{prefix} - {w['numbers'][idx]}.{ext}"
            jobs[pool.submit(_download_page, s, url, dest)] = idx
        ok = True
        # update state on the main thread
        for fut in as_completed(jobs):
            idx = jobs[fut]
            try:
                fut.result()
                done.add(idx)
                w["done"] = sorted(done)
                save_state(author_dir, state)
            except StopRequested:
                stopped = True
                ok = False
            except Exception as e:
                log(f"    [x] Image {w['numbers'][idx]} failed: {e}")
                ok = False
    w["done"] = sorted(done)
    if stopped:
        raise StopRequested()
    return ok and len(done) >= len(pages)


def is_complete(w: dict) -> bool:
    return len(w.get("done", [])) >= len(w["numbers"])


# ---------------------------------------------------------------- one artist
def fetch_new_works(s, user_id: str, state: dict, ids: list) -> None:
    """Fetch title/page count of new works (in batches) and assign numbers, oldest first."""
    new_ids = [i for i in ids if i not in state["works"]]
    if not new_ids:
        return
    info = {}
    for k in range(0, len(new_ids), 48):
        batch = new_ids[k:k + 48]
        progress(phase="Reading work list", i=k, n=len(new_ids))
        body = api_get(s, f"/user/{user_id}/profile/illusts", params={
            "ids[]": batch, "work_category": "illustManga", "is_first_page": 0,
        })
        info.update(body.get("works", {}))
        sleep(DELAY_BETWEEN_PAGES)
    for wid in new_ids:                       # new_ids is sorted oldest -> newest
        meta = info.get(wid)
        if not meta:
            log(
                f"    [!] Could not get info for work {wid} (hidden/deleted?) — skipped")
            continue
        folder = safe_name(meta.get("title", ""))
        wtype = int(meta.get("illustType", 0))
        count = 1 if wtype == 2 else max(1, int(meta.get("pageCount", 1)))
        numbers = allocate_numbers(state, folder, count)
        state["works"][wid] = {
            "title": meta.get("title", ""),
            "folder": state["folders"][folder.lower()],
            "type": wtype,
            "numbers": numbers,
            "done": [],
        }


def process_author(s, user_id: str, opts: dict, converter=None) -> str:
    """Download one artist. Returns the artist's name."""
    log(f"\n========== Artist {user_id} ==========")
    user = api_get(s, f"/user/{user_id}", params={"full": 0})
    name = user.get("name", user_id)
    author_dir = find_author_dir(user_id, name)
    log(f"Name: {name}  ->  {author_dir}")
    progress(author=name)

    profile = api_get(s, f"/user/{user_id}/profile/all")
    ids = set()
    for key in ("illusts", "manga"):
        if isinstance(profile.get(key), dict):
            ids.update(profile[key].keys())
    ids = sorted(ids, key=int)                 # oldest first
    log(f"{len(ids)} works on pixiv.")

    state = load_state(author_dir, user_id)
    try:
        fetch_new_works(s, user_id, state, ids)
    finally:
        save_state(author_dir, state)

    todo = [i for i in ids if i in state["works"] and (
        not is_complete(state["works"][i])
        or (state["works"][i]["type"] == 2
            and ugoira_needs_work(author_dir, state, state["works"][i], opts)))]
    log(f"To download: {len(todo)} works ({len(ids) - len(todo)} already done).")
    fmt_label = ", ".join(f.upper() for f in opts["formats"]) or "zip only"

    failed, converting = {}, {}
    try:
        for rnd in range(RETRY_ROUNDS + 1):
            if rnd > 0:
                if not todo:
                    break
                log(f"\n--- Retrying {len(todo)} failed works (round {rnd}/{RETRY_ROUNDS}), "
                    f"waiting {RETRY_ROUND_WAIT}s ---")
                sleep(RETRY_ROUND_WAIT)
            failed, converting = {}, {}
            for n, wid in enumerate(todo, 1):
                check_stop()
                w = state["works"][wid]
                tag = f"[{n}/{len(todo)}] {wid} {w['folder']}"
                progress(phase="Downloading", i=n - 1,
                         n=len(todo), work=w["folder"])
                try:
                    result = process_work(
                        s, author_dir, state, wid, opts, converter)
                    if result is True:
                        log(f"{tag}  ✓")
                    elif result is False:
                        failed[wid] = "missing images"
                        log(f"{tag}  ✗ incomplete")
                    else:
                        converting[wid] = result
                        log(f"{tag}  ✓ zip ready, building {fmt_label} in background...")
                except StopRequested:
                    raise
                except Exception as e:
                    failed[wid] = str(e)
                    log(f"{tag}  ✗ {e}")
                save_state(author_dir, state)
                sleep(DELAY_BETWEEN_WORKS)
            progress(phase="Downloading", i=len(todo), n=len(todo), work="")

            if converting:
                log(f"Waiting for {len(converting)} animations to finish building...")
            for k, (wid, fut) in enumerate(converting.items(), 1):
                progress(phase="Building animations", i=k - 1, n=len(converting),
                         work=state["works"][wid]["folder"])
                while True:                       # wait, but stay responsive to Stop
                    try:
                        fut.result(timeout=0.5)
                        break
                    except FutureTimeout:
                        check_stop()
                    except Exception:
                        break
                try:
                    made = fut.result()
                    state["works"][wid]["done"] = [0]
                    log(f"    {wid} {state['works'][wid]['folder']}  ✓ "
                        f"{', '.join(m.upper() for m in made) or 'already existed'}")
                except Exception as e:
                    failed[wid] = f"animation build failed: {e}"
                    log(f"    {wid}  ✗ animation build failed: {e}")
            save_state(author_dir, state)
            todo = list(failed)
    finally:
        save_state(author_dir, state)

    # ----- report failed works -----
    fail_file = author_dir / "failed.txt"
    if failed:
        lines = []
        for wid, reason in failed.items():
            w = state["works"][wid]
            missing = [str(w["numbers"][i]) for i in range(len(w["numbers"]))
                       if i not in set(w.get("done", []))]
            lines.append(f"{wid} | {w['folder']} | missing images: "
                         f"{', '.join(missing) or '?'} | error: {reason} | "
                         f"https://www.pixiv.net/artworks/{wid}")
        fail_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        log(f"\n[!] {len(failed)} works did not finish (written to {fail_file.name}):")
        for line in lines:
            log("    " + line)
        log("    -> Run again to resume from the failed images.")
    else:
        if fail_file.exists():
            fail_file.unlink()
        log("\nDone, no failed works.")
    return name


# ---------------------------------------------------------------- full run
def prepare_options(formats, webm_quality) -> dict:
    # keep order, drop duplicates
    formats = [f for f in ALL_FORMATS if f in formats]
    if not HAS_PIL and {"gif", "apng"} & set(formats):
        log("[!] Pillow is not installed -> skipping GIF/APNG (pip install pillow).")
        formats = [f for f in formats if f == "webm"]
    ffmpeg = find_ffmpeg() if "webm" in formats else None
    if "webm" in formats and not ffmpeg:
        log("[!] ffmpeg not found -> skipping WebM (winget install Gyan.FFmpeg).")
        formats.remove("webm")
    return {"formats": tuple(formats), "webm_quality": webm_quality, "ffmpeg": ffmpeg}


def run_job(user_ids, opts: dict, cookie: str = None, ask_cookie=False,
            on_author_done=None) -> None:
    """Download artists one after another. Shared by the GUI and the CLI."""
    STOP.clear()
    s = make_session(cookie, ask=ask_cookie)
    converter = ProcessPoolExecutor(
        max_workers=CONVERT_WORKERS) if opts["formats"] else None
    try:
        for k, uid in enumerate(user_ids, 1):
            progress(author_i=k, author_n=len(user_ids), author=uid)
            try:
                name = process_author(s, uid, opts, converter)
                if on_author_done:
                    on_author_done(uid, name)
            except StopRequested:
                raise
            except Exception as e:
                log(f"[x] Could not process artist {uid}: {e}")
    except StopRequested:
        log("\n■ Stopped. The next run will resume where this one left off.")
    finally:
        if converter:
            converter.shutdown(wait=False, cancel_futures=True)


# ---------------------------------------------------------------- command line
def run_cli(args) -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    settings = load_settings()
    interactive = not args
    if interactive:
        args = [input("Enter artist ID(s) or link(s) "
                      "(separate multiple artists with spaces/commas): ")]
    user_ids = parse_user_ids(args)
    if not user_ids:
        sys.exit("No valid artist ID.")

    formats, quality = settings["formats"], settings["webm_quality"]
    if interactive:
        cur = ",".join(formats) or "none"
        ans = input(f"Animation formats (gif, apng, webm; 'none' = zip only) "
                    f"[Enter = {cur}]: ").strip().lower()
        if ans:
            formats = [] if ans == "none" else [f for f in ALL_FORMATS if f in ans]
        if "webm" in formats:
            ans = input("WebM quality: 1=Lossless 2=High 3=Light "
                        f"[Enter = {WEBM_LABELS[quality]}]: ").strip()
            quality = {"1": "lossless", "2": "high",
                       "3": "light"}.get(ans, quality)
        settings.update(formats=formats, webm_quality=quality)

    opts = prepare_options(formats, quality)
    if settings.get("output_dir"):
        global OUTPUT_DIR
        OUTPUT_DIR = Path(settings["output_dir"])
    try:
        run_job(user_ids, opts, ask_cookie=True,
                on_author_done=lambda uid, name: remember_author(settings, uid, name))
    except KeyboardInterrupt:
        STOP.set()
        log("\nStopped. Run again to resume where you left off.")
    save_settings(settings)


# ---------------------------------------------------------------- GUI
def run_gui() -> None:
    import queue
    import tkinter as tk
    from tkinter import filedialog, messagebox

    import customtkinter as ctk

    global LOG_HOOK, PROGRESS_HOOK
    settings = load_settings()
    ctk.set_appearance_mode(settings.get("appearance", "System"))
    ctk.set_default_color_theme("blue")

    app = ctk.CTk()
    app.title("Pixiv Downloader")
    app.geometry("780x760")
    app.minsize(680, 620)
    app.grid_columnconfigure(0, weight=1)
    app.grid_rowconfigure(6, weight=1)

    events = queue.Queue()
    def LOG_HOOK(m): return events.put(("log", m))
    def PROGRESS_HOOK(d): return events.put(("progress", d))
    worker = {"thread": None}
    prog = {}

    pad = {"padx": 14, "pady": (8, 0)}

    # ---- Artists ----
    f_auth = ctk.CTkFrame(app)
    f_auth.grid(row=0, column=0, sticky="ew", **pad)
    f_auth.grid_columnconfigure(0, weight=1)
    ctk.CTkLabel(f_auth, text="Artists — ID or link, one per line",
                 font=ctk.CTkFont(weight="bold")).grid(row=0, column=0, sticky="w",
                                                       padx=10, pady=(8, 4))

    def recent_values():
        r = settings.get("recent", [])
        return [f"{x['name']} ({x['id']})" for x in r] or ["(none yet)"]

    def add_recent(choice):
        m = re.search(r"\((\d+)\)$", choice)
        if m:
            cur = txt_auth.get("1.0", "end").strip()
            if m.group(1) not in parse_user_ids([cur]):
                txt_auth.insert("end", ("\n" if cur else "") + m.group(1))
        opt_recent.set("Recent ▾")

    opt_recent = ctk.CTkOptionMenu(f_auth, values=recent_values(), command=add_recent,
                                   width=200)
    opt_recent.set("Recent ▾")
    opt_recent.grid(row=0, column=1, padx=10, pady=(8, 4))
    txt_auth = ctk.CTkTextbox(f_auth, height=80)
    txt_auth.grid(row=1, column=0, columnspan=2,
                  sticky="ew", padx=10, pady=(0, 10))
    txt_auth.insert("1.0", settings.get("authors_text", ""))

    # ---- Cookie ----
    f_ck = ctk.CTkFrame(app)
    f_ck.grid(row=1, column=0, sticky="ew", **pad)
    f_ck.grid_columnconfigure(1, weight=1)
    ctk.CTkLabel(f_ck, text="Cookie", font=ctk.CTkFont(weight="bold")).grid(
        row=0, column=0, padx=10, pady=10)
    ent_ck = ctk.CTkEntry(f_ck, show="•", placeholder_text=(
        "Cookie found in .env (leave empty to use it)" if COOKIE.strip()
        else "Paste PHPSESSID or the full Cookie string (never saved)"))
    ent_ck.grid(row=0, column=1, sticky="ew", pady=10)
    show_ck = tk.BooleanVar(value=False)
    ctk.CTkCheckBox(f_ck, text="Show", variable=show_ck, width=60,
                    command=lambda: ent_ck.configure(
                        show="" if show_ck.get() else "•")
                    ).grid(row=0, column=2, padx=10)

    # ---- Animations ----
    f_fmt = ctk.CTkFrame(app)
    f_fmt.grid(row=2, column=0, sticky="ew", **pad)
    ctk.CTkLabel(f_fmt, text="Animations", font=ctk.CTkFont(weight="bold")).grid(
        row=0, column=0, padx=10, pady=10, sticky="w")
    fmt_vars = {f: tk.BooleanVar(
        value=f in settings["formats"]) for f in ALL_FORMATS}
    tips = {"gif": "GIF (256 colours)",
            "apng": "APNG (lossless)", "webm": "WebM (video)"}
    for col, f in enumerate(ALL_FORMATS, 1):
        ctk.CTkCheckBox(f_fmt, text=tips[f], variable=fmt_vars[f],
                        command=lambda: refresh_webm()).grid(row=0, column=col, padx=8)
    ctk.CTkLabel(f_fmt, text="WebM quality").grid(row=1, column=0, padx=10,
                                                  pady=(0, 10), sticky="w")
    label_to_q = {v: k for k, v in WEBM_LABELS.items()}
    seg_q = ctk.CTkSegmentedButton(f_fmt, values=list(WEBM_LABELS.values()))
    seg_q.set(WEBM_LABELS.get(settings["webm_quality"], "Lossless"))
    seg_q.grid(row=1, column=1, columnspan=3, sticky="w", padx=8, pady=(0, 10))
    ff = find_ffmpeg()
    lbl_ff = ctk.CTkLabel(f_fmt, text=("✓ ffmpeg found" if ff else
                                       "✗ ffmpeg not found (winget install Gyan.FFmpeg)"),
                          text_color=("green" if ff else "#d9534f"))
    lbl_ff.grid(row=2, column=0, columnspan=4,
                sticky="w", padx=10, pady=(0, 8))
    ctk.CTkLabel(f_fmt, text="The original .zip (with animation.json) is always kept.",
                 text_color="gray").grid(row=3, column=0, columnspan=4, sticky="w",
                                         padx=10, pady=(0, 8))

    def refresh_webm():
        seg_q.configure(
            state="normal" if fmt_vars["webm"].get() else "disabled")

    refresh_webm()

    # ---- Folder + threads ----
    f_out = ctk.CTkFrame(app)
    f_out.grid(row=3, column=0, sticky="ew", **pad)
    f_out.grid_columnconfigure(1, weight=1)
    ctk.CTkLabel(f_out, text="Save to", font=ctk.CTkFont(weight="bold")).grid(
        row=0, column=0, padx=10, pady=10)
    ent_out = ctk.CTkEntry(f_out)
    ent_out.insert(0, settings.get("output_dir") or str(SCRIPT_DIR))
    ent_out.grid(row=0, column=1, sticky="ew", pady=10)

    def pick_dir():
        d = filedialog.askdirectory(
            initialdir=ent_out.get() or str(SCRIPT_DIR))
        if d:
            ent_out.delete(0, "end")
            ent_out.insert(0, d)

    def open_dir():
        p = Path(ent_out.get() or SCRIPT_DIR)
        p.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            os.startfile(p)
        else:
            subprocess.Popen(["xdg-open" if sys.platform !=
                             "darwin" else "open", str(p)])

    ctk.CTkButton(f_out, text="Browse…", width=70,
                  command=pick_dir).grid(row=0, column=2, padx=6)
    ctk.CTkButton(f_out, text="Open", width=60, command=open_dir).grid(
        row=0, column=3, padx=(0, 10))
    ctk.CTkLabel(f_out, text="Parallel downloads").grid(
        row=1, column=0, padx=10, pady=(0, 10))
    seg_thr = ctk.CTkSegmentedButton(f_out, values=["1", "2", "3", "4", "5"])
    seg_thr.set(str(settings.get("threads", DOWNLOAD_THREADS)))
    seg_thr.grid(row=1, column=1, sticky="w", pady=(0, 10))
    seg_theme = ctk.CTkSegmentedButton(f_out, values=["Light", "Dark", "System"],
                                       command=lambda v: ctk.set_appearance_mode(v))
    seg_theme.set(settings.get("appearance", "System"))
    seg_theme.grid(row=1, column=2, columnspan=2,
                   padx=10, pady=(0, 10), sticky="e")

    # ---- Buttons + progress ----
    f_run = ctk.CTkFrame(app, fg_color="transparent")
    f_run.grid(row=4, column=0, sticky="ew", **pad)
    f_run.grid_columnconfigure(2, weight=1)
    btn_start = ctk.CTkButton(f_run, text="▶  Start", width=130, height=36,
                              command=lambda: start())
    btn_start.grid(row=0, column=0)
    btn_stop = ctk.CTkButton(f_run, text="■  Stop", width=100, height=36,
                             fg_color="#d9534f", hover_color="#b52b27",
                             state="disabled", command=lambda: stop())
    btn_stop.grid(row=0, column=1, padx=8)
    lbl_status = ctk.CTkLabel(f_run, text="Ready", anchor="w")
    lbl_status.grid(row=0, column=2, sticky="ew", padx=8)
    bar = ctk.CTkProgressBar(app)
    bar.set(0)
    bar.grid(row=5, column=0, sticky="ew", padx=14, pady=(8, 0))

    # ---- Log ----
    txt_log = ctk.CTkTextbox(app, font=ctk.CTkFont(family="Consolas", size=12))
    txt_log.grid(row=6, column=0, sticky="nsew", padx=14, pady=10)
    txt_log.configure(state="disabled")

    def write_log(msg):
        txt_log.configure(state="normal")
        txt_log.insert("end", msg + "\n")
        txt_log.see("end")
        txt_log.configure(state="disabled")

    def collect_settings():
        settings.update(
            formats=[f for f in ALL_FORMATS if fmt_vars[f].get()],
            webm_quality=label_to_q.get(seg_q.get(), "lossless"),
            threads=int(seg_thr.get() or DOWNLOAD_THREADS),
            output_dir=ent_out.get().strip(),
            authors_text=txt_auth.get("1.0", "end").strip(),
            appearance=seg_theme.get() or "System",
        )

    def set_running(on: bool):
        btn_start.configure(state="disabled" if on else "normal")
        btn_stop.configure(state="normal" if on else "disabled")

    def start():
        global OUTPUT_DIR, DOWNLOAD_THREADS
        ids = parse_user_ids([txt_auth.get("1.0", "end")])
        if not ids:
            messagebox.showwarning(
                "No artist", "Enter at least one artist ID or link.")
            return
        collect_settings()
        save_settings(settings)
        OUTPUT_DIR = Path(settings["output_dir"] or SCRIPT_DIR)
        DOWNLOAD_THREADS = settings["threads"]
        cookie = ent_ck.get().strip()
        opts = prepare_options(settings["formats"], settings["webm_quality"])
        prog.clear()
        bar.set(0)
        set_running(True)

        def job():
            try:
                run_job(ids, opts, cookie,
                        on_author_done=lambda uid, name: events.put(("author", (uid, name))))
            except Exception as e:
                events.put(("log", f"[x] Error: {e}"))
            events.put(("done", None))

        worker["thread"] = threading.Thread(target=job, daemon=True)
        worker["thread"].start()

    def stop():
        STOP.set()
        btn_stop.configure(state="disabled")
        lbl_status.configure(
            text="Stopping… (waiting for current images to finish)")

    def show_progress():
        a = (f"Artist {prog.get('author_i', 1)}/{prog.get('author_n', 1)}: "
             f"{prog.get('author', '')}")
        if "n" in prog and prog["n"]:
            bar.set(prog["i"] / prog["n"])
            a += f"  •  {prog.get('phase', '')} {min(prog['i'] + 1, prog['n'])}/{prog['n']}"
        if prog.get("work"):
            a += f"  •  {prog['work']}"
        lbl_status.configure(text=a)

    def poll():
        try:
            while True:
                kind, data = events.get_nowait()
                if kind == "log":
                    write_log(data)
                elif kind == "progress":
                    if "author_i" in data:
                        prog.clear()
                    prog.update(data)
                    show_progress()
                elif kind == "author":
                    remember_author(settings, *data)
                    save_settings(settings)
                    opt_recent.configure(values=recent_values())
                elif kind == "done":
                    set_running(False)
                    lbl_status.configure(
                        text="Stopped" if STOP.is_set() else "Done ✓")
                    if not STOP.is_set():
                        bar.set(1)
        except queue.Empty:
            pass
        app.after(100, poll)

    def on_close():
        running = worker["thread"] and worker["thread"].is_alive()
        if running and not messagebox.askyesno(
                "Downloading", "A download is in progress. Stop and quit?\n(The next run will resume where it left off.)"):
            return
        STOP.set()
        collect_settings()
        save_settings(settings)
        app.destroy()

    app.protocol("WM_DELETE_WINDOW", on_close)
    if not HAS_PIL:
        write_log(
            "[!] Pillow is not installed: GIF/APNG will be skipped (pip install pillow).")
    write_log("Ready. Enter artists, then press Start.")
    poll()
    app.mainloop()


# ---------------------------------------------------------------- main
def main():
    args = sys.argv[1:]
    if "--cli" in args or args:
        run_cli([a for a in args if a != "--cli"])
        return
    try:
        import customtkinter  # noqa: F401
    except ImportError:
        print("customtkinter is not installed -> running in command-line mode.\n"
              "(To get the GUI: pip install customtkinter)\n")
        run_cli([])
        return
    run_gui()


if __name__ == "__main__":
    main()
