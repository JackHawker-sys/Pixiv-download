"""CustomTkinter GUI. Imported only when the GUI is launched."""

import os
import queue
import re
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk

from . import config, control
from .config import (ALL_FORMATS, COOKIE, SCRIPT_DIR, WEBM_LABELS,
                     load_settings, remember_author, save_settings)
from .control import STOP
from .downloader import prepare_options, run_job
from .ugoira import HAS_PIL
from .utils import find_ffmpeg, parse_user_ids


def run_gui() -> None:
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
    control.LOG_HOOK = lambda m: events.put(("log", m))
    control.PROGRESS_HOOK = lambda d: events.put(("progress", d))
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
    txt_auth.grid(row=1, column=0, columnspan=2, sticky="ew", padx=10, pady=(0, 10))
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
                    command=lambda: ent_ck.configure(show="" if show_ck.get() else "•")
                    ).grid(row=0, column=2, padx=10)

    # ---- Animations ----
    f_fmt = ctk.CTkFrame(app)
    f_fmt.grid(row=2, column=0, sticky="ew", **pad)
    ctk.CTkLabel(f_fmt, text="Animations", font=ctk.CTkFont(weight="bold")).grid(
        row=0, column=0, padx=10, pady=10, sticky="w")
    fmt_vars = {f: tk.BooleanVar(value=f in settings["formats"]) for f in ALL_FORMATS}
    tips = {"gif": "GIF (256 colours)", "apng": "APNG (lossless)", "webm": "WebM (video)"}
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
    lbl_ff.grid(row=2, column=0, columnspan=4, sticky="w", padx=10, pady=(0, 8))
    ctk.CTkLabel(f_fmt, text="The original .zip (with animation.json) is always kept.",
                 text_color="gray").grid(row=3, column=0, columnspan=4, sticky="w",
                                         padx=10, pady=(0, 8))

    def refresh_webm():
        seg_q.configure(state="normal" if fmt_vars["webm"].get() else "disabled")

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
        d = filedialog.askdirectory(initialdir=ent_out.get() or str(SCRIPT_DIR))
        if d:
            ent_out.delete(0, "end")
            ent_out.insert(0, d)

    def open_dir():
        p = Path(ent_out.get() or SCRIPT_DIR)
        p.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            os.startfile(p)
        else:
            subprocess.Popen(["xdg-open" if sys.platform != "darwin" else "open", str(p)])

    ctk.CTkButton(f_out, text="Browse…", width=70, command=pick_dir).grid(row=0, column=2, padx=6)
    ctk.CTkButton(f_out, text="Open", width=60, command=open_dir).grid(row=0, column=3, padx=(0, 10))
    ctk.CTkLabel(f_out, text="Parallel downloads").grid(row=1, column=0, padx=10, pady=(0, 10))
    seg_thr = ctk.CTkSegmentedButton(f_out, values=["1", "2", "3", "4", "5"])
    seg_thr.set(str(settings.get("threads", config.DOWNLOAD_THREADS)))
    seg_thr.grid(row=1, column=1, sticky="w", pady=(0, 10))
    seg_theme = ctk.CTkSegmentedButton(f_out, values=["Light", "Dark", "System"],
                                       command=lambda v: ctk.set_appearance_mode(v))
    seg_theme.set(settings.get("appearance", "System"))
    seg_theme.grid(row=1, column=2, columnspan=2, padx=10, pady=(0, 10), sticky="e")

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
            threads=int(seg_thr.get() or config.DOWNLOAD_THREADS),
            output_dir=ent_out.get().strip(),
            authors_text=txt_auth.get("1.0", "end").strip(),
            appearance=seg_theme.get() or "System",
        )

    def set_running(on: bool):
        btn_start.configure(state="disabled" if on else "normal")
        btn_stop.configure(state="normal" if on else "disabled")

    def start():
        ids = parse_user_ids([txt_auth.get("1.0", "end")])
        if not ids:
            messagebox.showwarning("No artist", "Enter at least one artist ID or link.")
            return
        collect_settings()
        save_settings(settings)
        config.OUTPUT_DIR = Path(settings["output_dir"] or SCRIPT_DIR)
        config.DOWNLOAD_THREADS = settings["threads"]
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
        lbl_status.configure(text="Stopping… (waiting for current images to finish)")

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
                    lbl_status.configure(text="Stopped" if STOP.is_set() else "Done ✓")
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
        write_log("[!] Pillow is not installed: GIF/APNG will be skipped (pip install pillow).")
    write_log("Ready. Enter artists, then press Start.")
    poll()
    app.mainloop()
