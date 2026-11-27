# Pixiv Downloader

A Python script that downloads every illustration, manga and animated work (ugoira) from one or more pixiv artists. It has a simple GUI and a command-line mode. It resumes where it left off, and it can turn ugoira into GIF, APNG and/or WebM.

> **For personal use only.** Respect the artists. Do not repost their work without permission.

---

## Features

- Downloads every illust and manga work of an artist at original resolution.
- Downloads **ugoira** (animated works) as the original frame `.zip`, with `animation.json` packed inside (same layout as Pixiv Toolkit Next). It can also build:
  - **APNG**: lossless.
  - **GIF**: 256 colours.
  - **WebM**: VP9 video, lossless or lossy.
- Animations are built in background processes while the next works keep downloading.
- **Resumable**: works that are already downloaded are skipped, and failed images are retried on the next run.
- Tidy folder layout: one folder per artist and one folder per work title. Works that share a title share a folder and continue the numbering.
- Downloads several images of a work in parallel, retries automatically and handles rate limits (HTTP 429).
- GUI built with CustomTkinter, with a light/dark theme. It remembers your choices, but never your cookie.

---

## Requirements

| Requirement | Needed for |
|---|---|
| Python 3.9+ | everything |
| `requests` | downloading |
| `pillow` | APNG / GIF |
| `customtkinter` | the GUI (without it, the script falls back to the command line) |
| `ffmpeg` 5.1+ | WebM only |

---

## Installation

```powershell
# 1. Get the files
git clone <your-repo-url> PixivScript
cd PixivScript

# 2. (Recommended) create a virtual environment
python -m venv .venv
.venv\Scripts\Activate.ps1          # Windows PowerShell
# source .venv/bin/activate         # macOS / Linux

# 3. Install the dependencies
pip install requests pillow customtkinter

# 4. (Optional, for WebM) install ffmpeg
winget install Gyan.FFmpeg
```

After installing ffmpeg, open a **new** terminal or VS Code window so that Windows can find it. You can also copy `ffmpeg.exe` into the same folder as `pixiv_downloader.py`.

If PowerShell refuses to run `Activate.ps1`, run this once:
`Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`

To leave the virtual environment, run `deactivate`.

---

## Configuration (`.env`)

Your cookie and the ffmpeg path are kept in a `.env` file. **`.env` is listed in `.gitignore`, so it is never pushed to GitHub.**

1. Copy `.env.example` to `.env`.
2. Fill it in:

```ini
# Either just the PHPSESSID value...
PIXIV_COOKIE=12345678_aBcDeFgHiJkLmNoPqRsTuVwXyZ
# ...or the full Cookie string copied from DevTools:
# PIXIV_COOKIE=first_visit_datetime_pc=...; p_ab_id=8; PHPSESSID=12345678_...; ...

# Leave empty to auto-detect ffmpeg
FFMPEG_PATH=
```

### Getting your cookie

You can use either method below. Both work in Chrome, Edge and Firefox.

#### Method A — From the Network tab (full Cookie string)

This copies the exact `Cookie` header that your browser sends to pixiv.

1. Log in to pixiv and open any pixiv page, for example your home page or an artist's profile.
2. Open DevTools with **F12** or **Ctrl+Shift+I**, then go to the **Network** tab.
3. Click the **Fetch/XHR** filter so that only API calls are listed.
4. Press **F5** to reload the page. The list fills with requests.
5. In the **Filter** box, type `pixiv.net` to hide requests to other sites (ads, analytics, image servers).
6. Click a request whose **Request URL** starts with `https://www.pixiv.net/`. Good choices are:
   - `https://www.pixiv.net/ajax/...` (for example `ajax/user/...` or `ajax/illust/...`)
   - `https://www.pixiv.net/rpc/notify_count.php?op=count_unread...`
   - `https://www.pixiv.net/rpc/...`
7. In the **Headers** panel, check that the **Request URL** is on `www.pixiv.net`, then scroll down to **Request Headers**.
8. Find the `cookie:` line. It is long and contains entries separated by `;`. Make sure it includes `PHPSESSID=...`.
9. Right-click the `cookie` line, choose **Copy value**, and paste it after `PIXIV_COOKIE=` in `.env`.

```ini
PIXIV_COOKIE=first_visit_datetime_pc=...; p_ab_id=8; PHPSESSID=12345678_aBcDeF...; yuid_b=...
```

Tips:
- Only requests to `www.pixiv.net` carry your login cookie. Requests to `i.pximg.net` (images), `s.pximg.net` (scripts) or ad/analytics domains do **not** have it, so skip those.
- If you see no `cookie` line, you are probably looking at **Response Headers**. Scroll down to **Request Headers**.
- If the cookie has no `PHPSESSID`, you are not logged in. Log in and reload the page.
- Most of the cookie string is tracking/analytics data (`_ga`, `p_ab_id`, `yuid_b`, ...). Only `PHPSESSID` is needed to log in, but pasting the whole string is fine. The script also accepts it if you accidentally copy the leading `Cookie: `.

#### Method B — From the Application tab (PHPSESSID only)

1. Log in to pixiv in your browser.
2. Open DevTools (**F12**) and go to **Application → Storage → Cookies → https://www.pixiv.net**. In Firefox this is **Storage → Cookies**.
3. Find the row named `PHPSESSID` and copy its **Value**.
4. Paste it into `.env`:

```ini
PIXIV_COOKIE=12345678_aBcDeFgHiJkLmNoPqRsTuVwXyZ
```

The `PHPSESSID` cookie is marked **HttpOnly**, so `document.cookie` in the Console cannot read it. Use one of the two methods above instead.

A cookie is required for **R-18 / R-18G** works. Your account must also have R-18 display enabled in its pixiv settings. Cookies expire over time: if downloads that used to work start failing with `403` or "not logged in", get a fresh cookie.

> ⚠️ Your `PHPSESSID` gives full access to your pixiv account. Never share it or commit it. If it leaks, log out of pixiv and log back in to invalidate it.

---

## Usage

### GUI

```powershell
python pixiv_downloader.py
```

1. **Artists**: enter one artist ID or profile link per line. For example, `1234567` or `https://www.pixiv.net/users/1234567`. The **Recent ▾** menu re-adds artists you have downloaded before.
2. **Cookie**: leave empty to use the one in `.env`, or paste one for this session only. It is never saved.
3. **Animations**: tick any of **GIF**, **APNG** and **WebM**, and pick a WebM quality.
4. **Save to**: choose the output folder. The default is the script's folder.
5. **Parallel downloads**: the number of images downloaded at once per work. Keep it at 3 or below to avoid rate limits.
6. Press **▶ Start**. Press **■ Stop** at any time; the next run resumes where this one stopped.

### Command line

```powershell
# Interactive: asks for artists and animation formats
python pixiv_downloader.py --cli

# Direct: uses the formats saved in settings.json
python pixiv_downloader.py 1234567 https://www.pixiv.net/users/7654321
```

Press **Ctrl+C** to stop. Running the command again resumes the download.

---

## Output layout

```
<Artist name> (<artist ID>)/
├── <Work title>/
│   ├── <Work title> - 1.jpg
│   ├── <Work title> - 2.png
│   └── ...
├── <Animated work title>/
│   ├── <Work title> - 1.zip      # original frames + animation.json
│   ├── <Work title> - 1.apng     # if APNG is enabled
│   ├── <Work title> - 1.gif      # if GIF is enabled
│   └── <Work title> - 1.webm     # if WebM is enabled
├── failed.txt                    # only if some works did not finish
└── .pixiv_state.json             # download state — do not delete
```

### Naming rules

- Works are processed from **oldest to newest**, and image numbers start at **1**.
- Works with the **same title** go into the same folder, and newer works continue the numbering. For example, if two works are titled "Miku" and have 3 and 2 images, they become `Miku - 1…3` and `Miku - 4…5`. A later "Miku" work starts at `Miku - 6`.
- An animated work takes **one number**. Its `.zip`, `.apng`, `.gif` and `.webm` files all share that number.
- Titles are matched case-insensitively, as Windows does: "Miku" and "miku" share a folder.
- Characters that Windows does not allow (`\ / : * ? " < > |`) are replaced with `_`.

### Tracking

- Works are tracked **by ID** in `.pixiv_state.json`. A work that is already downloaded is skipped, even if the artist renames it later.
- If the artist changes their display name, the existing `... (<ID>)` folder is still used.
- If the artist adds pages to an old work, the new pages get the next free numbers.
- If you enable another animation format later, the next run builds it from the existing `.zip` without downloading again.
- Turning a format off does **not** delete files that were already created.

> Do not delete `.pixiv_state.json`. Without it, the numbering would be rebuilt from scratch.

---

## Animation formats

| Format | Quality | Size | Opens in |
|---|---|---|---|
| `.zip` + `animation.json` | Original (always kept) | Small | Pixiv Toolkit Next, other tools |
| **APNG** | Lossless | Largest | Browsers, VS Code, ImageGlass, Honeyview, XnView MP |
| **GIF** | 256 colours, dithered | Medium | Everything |
| **WebM – Lossless** | Lossless | Medium | Browsers, VLC, mpv |
| **WebM – High (CRF 18)** | Visually near-identical | Small | Almost every player |
| **WebM – Light (CRF 30)** | Slight softening of fine lines | Very small | Almost every player |

Notes:
- The ugoira frames on pixiv are JPEGs. "Lossless" means the output matches the decoded original frames exactly; it cannot be better than the source.
- Frame timing is preserved to the millisecond.
- WebM files contain **one extra frame** at the end, a copy of the last frame. Video formats have no way to store how long the last frame is shown, so the copy makes the last frame stay on screen for its full duration. You will not see any difference.
- Windows Photos shows APNG as a still image. Use a browser or one of the viewers listed in the table instead.

---

## Configuration constants

These are in the **Settings** block of `pixivdl/config.py`:

| Constant | Default | Meaning |
|---|---|---|
| `DELAY_BETWEEN_WORKS` | `1.0` | Seconds to wait between works |
| `DELAY_BETWEEN_PAGES` | `0.3` | Seconds to wait after each image, per thread |
| `DOWNLOAD_THREADS` | `3` | Images downloaded in parallel (the GUI can override it) |
| `CONVERT_WORKERS` | CPU cores − 1 | Processes used to build animations |
| `UGOIRA_FORMATS` | `("apng", "gif")` | Default formats on the first run |
| `WEBM_QUALITY` | `"lossless"` | `"lossless"`, `"high"` or `"light"` |
| `REQUEST_RETRIES` | `3` | Retries per request |
| `RETRY_ROUNDS` | `2` | Extra rounds for failed works at the end of a run |
| `RETRY_ROUND_WAIT` | `30` | Seconds to wait before each retry round |
| `MAX_TITLE_LEN` | `80` | Max folder/file name length (avoids long-path errors) |

The GUI saves your choices in `settings.json`: formats, WebM quality, parallel downloads, output folder, recent artists and theme. **The cookie is never stored there.**

---

## Troubleshooting

| Problem | Fix |
|---|---|
| `No PHPSESSID -> not logged in` | Set `PIXIV_COOKIE` in `.env` or paste a cookie in the GUI. |
| R-18 works fail with `HTTP 403` / errors | Your cookie has expired, or R-18 is disabled in your pixiv settings. Get a fresh cookie. |
| `[429] Rate limited` | The script waits and retries automatically. Lower **Parallel downloads** or raise the delays. |
| `ffmpeg not found -> skipping WebM` | Install ffmpeg, then open a new terminal. Or set `FFMPEG_PATH` in `.env`, or copy `ffmpeg.exe` next to the script. |
| `ffmpeg: Unrecognized option 'fps_mode'` | Your ffmpeg is too old. Install ffmpeg 5.1 or newer. |
| `Pillow is not installed` | `pip install pillow` |
| The GUI does not open and the script asks questions in the terminal | `pip install customtkinter` (in the same environment you run the script from). |
| `ERROR: No matching distribution found for request` | The package name is `requests`, with an **s**. |
| Some works are listed in `failed.txt` | Run the script again; it resumes from the failed images. |
| Works say "hidden/deleted? — skipped" | The work was deleted, made private, or needs a cookie to be visible. |

---

## Project structure

```
PixivScript/
├── pixiv_downloader.py      # entry point — run this
├── pixivdl/                 # the package
│   ├── __init__.py
│   ├── __main__.py          # allows `python -m pixivdl`
│   ├── app.py               # chooses GUI or command-line mode
│   ├── cli.py               # command-line mode
│   ├── gui.py               # CustomTkinter window
│   ├── config.py            # constants, paths, .env loading, settings.json
│   ├── control.py           # Stop flag, log and progress hooks
│   ├── client.py            # HTTP session, cookies, retries, pixiv API, downloads
│   ├── downloader.py        # download logic for one work / one artist / a full run
│   ├── state.py             # .pixiv_state.json, artist folders, image numbering
│   ├── ugoira.py            # zip + animation.json, GIF / APNG / WebM building
│   └── utils.py             # safe file names, artist ID parsing, finding ffmpeg
├── .env.example
├── .gitignore
└── README.md
```

How the modules depend on each other (arrows point to what a module imports):

```
app ──► cli ──► downloader ──► client ──► config ──► control
  └───► gui ──┘      │    └──► state ──► utils
                     └───────► ugoira
```

- `control` and `config` have no project dependencies, so any module can import them.
- `ugoira.make_previews()` runs in separate worker processes, so `ugoira.py` must not import the GUI.
- Runtime-changeable settings (`config.OUTPUT_DIR`, `config.DOWNLOAD_THREADS`) are always read as `config.X`, so changes made by the GUI or CLI are seen by every module.

You can also start the program with `python -m pixivdl` (same options as `pixiv_downloader.py`).

## Project files

| File | Commit to git? | Purpose |
|---|---|---|
| `pixiv_downloader.py` | ✅ | Entry point |
| `pixivdl/` | ✅ | The package (see above) |
| `README.md` | ✅ | This guide |
| `.env.example` | ✅ | Template for `.env`. Never put a real cookie here |
| `.gitignore` | ✅ | Keeps secrets and downloads out of git |
| `.env` | ❌ | Your cookie and ffmpeg path |
| `settings.json` | ❌ | Your GUI choices |
| `<Artist> (<ID>)/` | ❌ | Downloaded images |

If you ever committed `.env` by mistake, stop tracking it with the commands below, then log out of pixiv and back in to invalidate the leaked cookie:

```powershell
git rm --cached .env
git commit -m "Stop tracking .env"
```

---

## Disclaimer

This project is not affiliated with pixiv. It uses the same web endpoints that the pixiv website uses, which may change without notice. Use it responsibly: keep the request rate low, follow pixiv's Terms of Service, and respect the artists' rights.
