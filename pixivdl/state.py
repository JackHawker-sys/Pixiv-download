"""Per-artist download state (.pixiv_state.json), folders and image numbering."""

import json
from pathlib import Path

from . import config
from .config import STATE_FILE
from .utils import safe_name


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
    config.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    suffix = f"({user_id})"
    for d in config.OUTPUT_DIR.iterdir():
        if d.is_dir() and d.name.endswith(suffix):
            return d
    d = config.OUTPUT_DIR / f"{safe_name(name, 60)} ({user_id})"
    d.mkdir(parents=True, exist_ok=True)
    return d


def allocate_numbers(state: dict, folder: str, count: int) -> list:
    """Reserve the next `count` numbers in `folder` (case-insensitive, like Windows)."""
    key = folder.lower()
    start = state["counters"].get(key, 0) + 1
    state["counters"][key] = start + count - 1
    state["folders"].setdefault(key, folder)   # keep the spelling of the first work
    return list(range(start, start + count))


def is_complete(w: dict) -> bool:
    return len(w.get("done", [])) >= len(w["numbers"])
