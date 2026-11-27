"""Download logic: one work, one artist, and a full run over several artists."""

import json
from concurrent.futures import (ProcessPoolExecutor, ThreadPoolExecutor,
                                as_completed)
from concurrent.futures import TimeoutError as FutureTimeout
from pathlib import Path

from . import config
from .client import api_get, download, make_session
from .config import (ALL_FORMATS, CONVERT_WORKERS, DELAY_BETWEEN_PAGES,
                     DELAY_BETWEEN_WORKS, RETRY_ROUND_WAIT, RETRY_ROUNDS)
from .control import STOP, StopRequested, check_stop, log, progress, sleep
from .state import (allocate_numbers, find_author_dir, is_complete,
                    load_state, save_state)
from .ugoira import (HAS_PIL, make_previews, pack_animation_json,
                     preview_paths, ugoira_needs_work, zip_frames)
from .utils import find_ffmpeg, safe_name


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
            old_json = base.with_suffix(".json")       # layout used by older versions of this script
            if zip_path.exists() and old_json.exists():
                frames = json.loads(old_json.read_text(encoding="utf-8"))["frames"]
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
        args = (str(zip_path), str(base), formats, opts["webm_quality"], opts["ffmpeg"])
        if converter is None:
            make_previews(*args)
            w["done"] = [0]
            return True
        return converter.submit(make_previews, *args)

    # ----- illust / manga -----
    pages = api_get(s, f"/illust/{wid}/pages")
    if len(pages) > len(w["numbers"]):          # the artist added pages after we downloaded
        extra = len(pages) - len(w["numbers"])
        w["numbers"] += allocate_numbers(state, folder, extra)
        save_state(author_dir, state)

    done = set(w.get("done", []))
    jobs = {}
    stopped = False
    with ThreadPoolExecutor(max_workers=config.DOWNLOAD_THREADS) as pool:
        for idx, page in enumerate(pages):
            if idx in done:
                continue
            url = page["urls"]["original"]
            ext = url.rsplit(".", 1)[-1].split("?")[0]
            dest = work_dir / f"{prefix} - {w['numbers'][idx]}.{ext}"
            jobs[pool.submit(_download_page, s, url, dest)] = idx
        ok = True
        for fut in as_completed(jobs):            # update state on the main thread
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
            log(f"    [!] Could not get info for work {wid} (hidden/deleted?) — skipped")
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
                progress(phase="Downloading", i=n - 1, n=len(todo), work=w["folder"])
                try:
                    result = process_work(s, author_dir, state, wid, opts, converter)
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
    formats = [f for f in ALL_FORMATS if f in formats]       # keep order, drop duplicates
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
    converter = ProcessPoolExecutor(max_workers=CONVERT_WORKERS) if opts["formats"] else None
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
