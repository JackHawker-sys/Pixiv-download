"""HTTP layer: session with cookies, retrying requests, pixiv AJAX API, file downloads."""

import getpass
import re
from pathlib import Path

import requests

from . import config
from .config import API, COOKIE, HEADERS, REQUEST_RETRIES
from .control import FatalError, StopRequested, check_stop, log, sleep


def make_session(cookie: str = None, ask: bool = False) -> requests.Session:
    s = requests.Session()
    s.headers.update(HEADERS)
    adapter = requests.adapters.HTTPAdapter(pool_connections=4,
                                            pool_maxsize=config.DOWNLOAD_THREADS + 4)
    s.mount("https://", adapter)
    raw = (cookie or "").strip() or COOKIE.strip()
    if not raw and ask:
        try:
            raw = getpass.getpass(
                "Paste PHPSESSID or the full Cookie string (hidden while typing, Enter to skip): "
            ).strip()
        except (EOFError, KeyboardInterrupt):
            raw = ""
    raw = re.sub(r"^\s*cookie\s*:\s*", "", raw, flags=re.I)   # in case "Cookie: " was copied too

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
