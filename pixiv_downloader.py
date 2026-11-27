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

from pixivdl.app import main

if __name__ == "__main__":
    main()
