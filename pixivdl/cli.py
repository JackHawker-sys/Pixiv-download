"""Command-line mode."""

import sys
from pathlib import Path

from . import config
from .config import ALL_FORMATS, WEBM_LABELS, load_settings, remember_author, save_settings
from .control import STOP, log
from .downloader import prepare_options, run_job
from .utils import parse_user_ids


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
            quality = {"1": "lossless", "2": "high", "3": "light"}.get(ans, quality)
        settings.update(formats=formats, webm_quality=quality)

    opts = prepare_options(formats, quality)
    if settings.get("output_dir"):
        config.OUTPUT_DIR = Path(settings["output_dir"])
    try:
        run_job(user_ids, opts, ask_cookie=True,
                on_author_done=lambda uid, name: remember_author(settings, uid, name))
    except KeyboardInterrupt:
        STOP.set()
        log("\nStopped. Run again to resume where you left off.")
    save_settings(settings)
