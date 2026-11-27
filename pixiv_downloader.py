"""
Pixiv downloader — tải toàn bộ illust/manga/ugoira của tác giả pixiv.

Cấu trúc thư mục (tạo ngay cạnh file .py này):
    <Tên tác giả> (<ID>)/
        <Tên work>/
            <Tên work> - 1.jpg
            <Tên work> - 2.png
            ...
        <Tên work ảnh động>/
            <Tên work> - 1.zip     (khung hình gốc)
            <Tên work> - 1.json    (thời gian từng khung, giống animation.json)
            <Tên work> - 1.webp    (ảnh động lossless — không mất chất lượng)
            <Tên work> - 1.gif     (ảnh động GIF — 256 màu)
        failed.txt                 (danh sách work chưa tải xong, nếu có)
        .pixiv_state.json          (script tự quản lý — ĐỪNG xoá)

Quy tắc:
  - Tải từ work cũ nhất -> mới nhất, số thứ tự ảnh bắt đầu từ 1.
  - Nhiều work trùng tên -> chung 1 thư mục, work cũ số nhỏ, work mới đánh số nối tiếp.
  - Work được nhận biết theo ID: đã tải rồi thì bỏ qua, kể cả khi tác giả đổi tiêu đề.
  - Tác giả đổi tên -> vẫn dùng thư mục cũ "... (<ID>)".
  - Work lỗi: tự thử lại ở cuối lượt; vẫn lỗi thì ghi vào failed.txt.
    Lần chạy sau sẽ tải tiếp đúng từ những ảnh bị lỗi.

Cài đặt:
    pip install requests pillow        (pillow dùng để tạo WebP/GIF cho ảnh động)

Cookie đăng nhập (cần để tải R-18):
    Windows PowerShell:  $env:PIXIV_PHPSESSID="12345678_xxxxxxxx"
    macOS/Linux:         export PIXIV_PHPSESSID="12345678_xxxxxxxx"
    (Nếu không đặt, script sẽ hỏi lúc chạy — nhấn Enter để bỏ qua.)

Chạy:
    python pixiv_downloader.py
    python pixiv_downloader.py 1234567 https://www.pixiv.net/users/7654321

Chỉ dùng cho mục đích cá nhân. Không đăng lại tác phẩm khi chưa được tác giả cho phép.
"""

import getpass
import io
import json
import os
import re
import sys
import time
import zipfile
from pathlib import Path

import requests

try:
    from PIL import Image
    HAS_PIL = True
except ImportError:
    HAS_PIL = False

# ===================== Cấu hình =====================
# Dán cookie vào giữa hai dấu ngoặc kép. Chấp nhận 1 trong 2 dạng:
#   1) Chỉ giá trị PHPSESSID:
#        COOKIE = "12345678_aBcDeFgHiJkLmNoPqRsTuVwXyZ"
#   2) Nguyên chuỗi header Cookie copy từ DevTools (Network -> request -> Cookie):
#        COOKIE = "first_visit_datetime_pc=...; p_ab_id=8; PHPSESSID=12345678_...; ..."
# Để trống "" thì script sẽ đọc biến môi trường PIXIV_PHPSESSID hoặc hỏi lúc chạy.
# ⚠️ Đừng gửi file này cho người khác / đưa lên GitHub khi đã dán cookie.
COOKIE = ""

BASE_DIR = Path(__file__).resolve().parent   # nơi đặt file .py
DELAY_BETWEEN_WORKS = 1.0      # giây nghỉ giữa các work
DELAY_BETWEEN_PAGES = 0.3      # giây nghỉ giữa các ảnh trong 1 work
REQUEST_RETRIES = 3            # số lần thử lại mỗi request
RETRY_ROUNDS = 2               # số vòng tải lại các work lỗi ở cuối lượt
RETRY_ROUND_WAIT = 30          # giây chờ trước mỗi vòng tải lại
# giới hạn độ dài tên (tránh lỗi đường dẫn dài trên Windows)
MAX_TITLE_LEN = 80
STATE_FILE = ".pixiv_state.json"
# ====================================================

API = "https://www.pixiv.net/ajax"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
    ),
    "Referer": "https://www.pixiv.net/",   # i.pximg.net trả 403 nếu thiếu
    "Accept-Language": "ja,en;q=0.9",
}
WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL",
                    *(f"COM{i}" for i in range(1, 10)),
                    *(f"LPT{i}" for i in range(1, 10))}


# ---------------------------------------------------------------- tiện ích
def log(msg: str) -> None:
    print(msg, flush=True)


def safe_name(name: str, max_len: int = MAX_TITLE_LEN) -> str:
    """Biến tiêu đề thành tên thư mục/file hợp lệ trên Windows."""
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
                log(f"[!] Không nhận ra ID/link: {token}")
    return ids


class FatalError(Exception):
    """Lỗi không nên thử lại (404, work bị xoá, không có quyền...)."""


# ---------------------------------------------------------------- HTTP
def make_session() -> requests.Session:
    s = requests.Session()
    s.headers.update(HEADERS)
    raw = COOKIE.strip() or os.environ.get("PIXIV_PHPSESSID", "").strip()
    if not raw:
        try:
            raw = getpass.getpass(
                "Dán PHPSESSID hoặc cả chuỗi Cookie (ẩn khi gõ, Enter để bỏ qua): "
            ).strip()
        except (EOFError, KeyboardInterrupt):
            raw = ""
    raw = re.sub(r"^\s*cookie\s*:\s*", "", raw,
                 flags=re.I)  # lỡ copy cả "Cookie: "

    # Đưa cookie vào header "Cookie" cho các request tới *.pixiv.net
    # (không gửi sang máy chủ ảnh i.pximg.net — ở đó chỉ cần Referer).
    if "=" in raw:                       # nguyên chuỗi "a=1; b=2; PHPSESSID=..."
        for part in raw.split(";"):
            if "=" in part:
                k, v = part.split("=", 1)
                s.cookies.set(k.strip(), v.strip(), domain=".pixiv.net")
    elif raw:                            # chỉ giá trị PHPSESSID
        s.cookies.set("PHPSESSID", raw, domain=".pixiv.net")

    if not s.cookies.get("PHPSESSID", domain=".pixiv.net"):
        log("[!] Không có PHPSESSID -> chưa đăng nhập, work R-18 sẽ tải thất bại.")
    return s


def request(s: requests.Session, url: str, *, stream=False, params=None):
    last_err = None
    for attempt in range(1, REQUEST_RETRIES + 1):
        try:
            r = s.get(url, params=params, stream=stream, timeout=60)
            if r.status_code == 429:
                wait = 60 * attempt
                log(f"    [429] Bị giới hạn tốc độ, đợi {wait}s...")
                time.sleep(wait)
                last_err = RuntimeError("429 Too Many Requests")
                continue
            if r.status_code in (401, 403, 404):
                raise FatalError(f"HTTP {r.status_code}")
            r.raise_for_status()
            return r
        except FatalError:
            raise
        except requests.RequestException as e:
            last_err = e
            if attempt < REQUEST_RETRIES:
                time.sleep(5 * attempt)
    raise RuntimeError(f"Thất bại sau {REQUEST_RETRIES} lần: {last_err}")


def api_get(s, path, params=None):
    r = request(s, f"{API}{path}", params=params)
    try:
        data = r.json()
    except ValueError:
        raise RuntimeError("Phản hồi không phải JSON")
    if data.get("error"):
        raise FatalError(data.get("message") or "API error")
    return data["body"]


def download(s, url: str, dest: Path) -> None:
    tmp = dest.with_name(dest.name + ".part")
    with request(s, url, stream=True) as r:
        with open(tmp, "wb") as f:
            for chunk in r.iter_content(chunk_size=128 * 1024):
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
    """Tìm thư mục '... (<ID>)' đã có (tác giả có thể đã đổi tên), không có thì tạo mới."""
    suffix = f"({user_id})"
    for d in BASE_DIR.iterdir():
        if d.is_dir() and d.name.endswith(suffix):
            return d
    d = BASE_DIR / f"{safe_name(name, 60)} ({user_id})"
    d.mkdir(parents=True, exist_ok=True)
    return d


def allocate_numbers(state: dict, folder: str, count: int) -> list:
    """Cấp `count` số tiếp theo cho thư mục `folder` (không phân biệt hoa/thường như Windows)."""
    key = folder.lower()
    start = state["counters"].get(key, 0) + 1
    state["counters"][key] = start + count - 1
    # giữ cách viết của work đầu tiên
    state["folders"].setdefault(key, folder)
    return list(range(start, start + count))


# ---------------------------------------------------------------- ugoira
def make_previews(zip_path: Path, frames: list, base: Path) -> None:
    """Từ zip khung hình gốc + danh sách delay -> tạo WebP lossless và GIF."""
    webp, gif = base.with_suffix(".webp"), base.with_suffix(".gif")
    if webp.exists() and gif.exists():
        return
    if not HAS_PIL:
        log("    [!] Chưa cài Pillow -> bỏ qua tạo WebP/GIF (pip install pillow)")
        return
    images, delays = [], []
    with zipfile.ZipFile(zip_path) as zf:
        for fr in frames:
            im = Image.open(io.BytesIO(zf.read(fr["file"])))
            images.append(im.convert("RGB"))
            delays.append(int(fr["delay"]))
    if not images:
        return
    if not webp.exists():
        tmp = webp.with_name(webp.name + ".part")
        images[0].save(tmp, format="WEBP", save_all=True,
                       append_images=images[1:], duration=delays, loop=0,
                       lossless=True, quality=100, method=4)
        tmp.replace(webp)
    if not gif.exists():
        tmp = gif.with_name(gif.name + ".part")
        images[0].save(tmp, format="GIF", save_all=True,
                       append_images=images[1:], duration=delays, loop=0,
                       optimize=False, disposal=2)
        tmp.replace(gif)


# ---------------------------------------------------------------- tải 1 work
def process_work(s, author_dir: Path, state: dict, wid: str) -> bool:
    """Tải phần còn thiếu của 1 work. Trả về True nếu work đã đầy đủ."""
    w = state["works"][wid]
    folder = state["folders"].get(w["folder"].lower(), w["folder"])
    work_dir = author_dir / folder
    work_dir.mkdir(parents=True, exist_ok=True)
    prefix = folder   # tên file = "<tên thư mục work> - <số>"

    # ----- ảnh động -----
    if w["type"] == 2:
        n = w["numbers"][0]
        base = work_dir / f"{prefix} - {n}"
        zip_path, json_path = base.with_suffix(
            ".zip"), base.with_suffix(".json")
        if not (zip_path.exists() and json_path.exists()):
            meta = api_get(s, f"/illust/{wid}/ugoira_meta")
            download(s, meta["originalSrc"], zip_path)
            with open(json_path, "w", encoding="utf-8") as f:
                json.dump({"illustId": wid,
                           "mime_type": meta.get("mime_type"),
                           "frames": meta["frames"]},
                          f, ensure_ascii=False, indent=1)
        with open(json_path, encoding="utf-8") as f:
            frames = json.load(f)["frames"]
        make_previews(zip_path, frames, base)
        w["done"] = [0]
        return True

    # ----- illust / manga -----
    pages = api_get(s, f"/illust/{wid}/pages")
    # tác giả thêm trang sau khi đã tải
    if len(pages) > len(w["numbers"]):
        extra = len(pages) - len(w["numbers"])
        w["numbers"] += allocate_numbers(state, folder, extra)
        save_state(author_dir, state)

    done = set(w.get("done", []))
    ok = True
    for idx, page in enumerate(pages):
        if idx in done:
            continue
        url = page["urls"]["original"]
        ext = url.rsplit(".", 1)[-1].split("?")[0]
        dest = work_dir / f"{prefix} - {w['numbers'][idx]}.{ext}"
        try:
            if not (dest.exists() and dest.stat().st_size > 0):
                download(s, url, dest)
                time.sleep(DELAY_BETWEEN_PAGES)
            done.add(idx)
            w["done"] = sorted(done)
            save_state(author_dir, state)
        except Exception as e:
            log(f"    [x] Ảnh {w['numbers'][idx]} lỗi: {e}")
            ok = False
    w["done"] = sorted(done)
    return ok and len(done) >= len(pages)


def is_complete(w: dict) -> bool:
    return len(w.get("done", [])) >= len(w["numbers"])


# ---------------------------------------------------------------- 1 tác giả
def fetch_new_works(s, user_id: str, state: dict, ids: list) -> None:
    """Lấy tiêu đề/số trang của work mới (theo lô) và cấp số thứ tự, từ cũ đến mới."""
    new_ids = [i for i in ids if i not in state["works"]]
    if not new_ids:
        return
    info = {}
    for k in range(0, len(new_ids), 48):
        batch = new_ids[k:k + 48]
        body = api_get(s, f"/user/{user_id}/profile/illusts", params={
            "ids[]": batch, "work_category": "illustManga", "is_first_page": 0,
        })
        info.update(body.get("works", {}))
        time.sleep(DELAY_BETWEEN_PAGES)
    for wid in new_ids:                       # new_ids đã sắp từ cũ -> mới
        meta = info.get(wid)
        if not meta:
            log(
                f"    [!] Không lấy được thông tin work {wid} (bị ẩn/xoá?) — bỏ qua")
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


def process_author(s, user_id: str) -> None:
    log(f"\n========== Tác giả {user_id} ==========")
    user = api_get(s, f"/user/{user_id}", params={"full": 0})
    name = user.get("name", user_id)
    author_dir = find_author_dir(user_id, name)
    log(f"Tên: {name}  ->  {author_dir.name}/")

    profile = api_get(s, f"/user/{user_id}/profile/all")
    ids = set()
    for key in ("illusts", "manga"):
        if isinstance(profile.get(key), dict):
            ids.update(profile[key].keys())
    ids = sorted(ids, key=int)                 # cũ nhất trước
    log(f"Có {len(ids)} work trên pixiv.")

    state = load_state(author_dir, user_id)
    fetch_new_works(s, user_id, state, ids)
    save_state(author_dir, state)

    todo = [i for i in ids if i in state["works"]
            and not is_complete(state["works"][i])]
    log(f"Cần tải: {len(todo)} work (đã xong {len(ids) - len(todo)}).")

    failed = {}
    for rnd in range(RETRY_ROUNDS + 1):
        if rnd > 0:
            if not todo:
                break
            log(f"\n--- Tải lại {len(todo)} work lỗi (vòng {rnd}/{RETRY_ROUNDS}), "
                f"đợi {RETRY_ROUND_WAIT}s ---")
            time.sleep(RETRY_ROUND_WAIT)
        failed = {}
        for n, wid in enumerate(todo, 1):
            w = state["works"][wid]
            tag = f"[{n}/{len(todo)}] {wid} {w['folder']}"
            try:
                if process_work(s, author_dir, state, wid):
                    log(f"{tag}  ✓")
                else:
                    failed[wid] = "thiếu ảnh"
                    log(f"{tag}  ✗ chưa đủ ảnh")
            except FatalError as e:
                failed[wid] = str(e)
                log(f"{tag}  ✗ {e}")
            except Exception as e:
                failed[wid] = str(e)
                log(f"{tag}  ✗ {e}")
            save_state(author_dir, state)
            time.sleep(DELAY_BETWEEN_WORKS)
        todo = list(failed)

    # ----- báo cáo work lỗi -----
    fail_file = author_dir / "failed.txt"
    if failed:
        lines = []
        for wid, reason in failed.items():
            w = state["works"][wid]
            missing = [str(w["numbers"][i]) for i in range(len(w["numbers"]))
                       if i not in set(w.get("done", []))]
            lines.append(f"{wid} | {w['folder']} | ảnh còn thiếu: "
                         f"{', '.join(missing) or '?'} | lỗi: {reason} | "
                         f"https://www.pixiv.net/artworks/{wid}")
        fail_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        log(f"\n[!] {len(failed)} work chưa tải xong (đã ghi vào {fail_file.name}):")
        for line in lines:
            log("    " + line)
        log("    -> Chạy lại script để tải tiếp từ những ảnh bị lỗi.")
    else:
        if fail_file.exists():
            fail_file.unlink()
        log("\nHoàn tất, không có work lỗi.")


# ---------------------------------------------------------------- main
def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    args = sys.argv[1:]
    if not args:
        args = [input("Nhập ID hoặc link tác giả "
                      "(nhiều tác giả cách nhau bằng dấu cách/dấu phẩy): ")]
    user_ids = parse_user_ids(args)
    if not user_ids:
        sys.exit("Không có ID tác giả hợp lệ.")

    if not HAS_PIL:
        log("[!] Chưa cài Pillow: ảnh động chỉ lưu zip + json (pip install pillow).")

    s = make_session()
    for uid in user_ids:
        try:
            process_author(s, uid)
        except Exception as e:
            log(f"[x] Không xử lý được tác giả {uid}: {e}")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit("\nĐã dừng. Chạy lại sẽ tải tiếp phần còn thiếu.")
