"""Выбор папки и просмотр записей.

Системный диалог папок в Tk 9 на Windows открывается невидимым и вешает окно,
поэтому выбор папки — свой. Плеер тоже свой: ffmpeg отдаёт кадры, рисуем на Canvas,
звук (если есть ffplay) играет рядом.
"""

import os
import queue
import shutil
import subprocess
import threading
import time
import tkinter as tk
from pathlib import Path

from PIL import Image, ImageTk

from .config import (
    ACCENT, ACCENT_HOVER, BG, BORDER, CARD, CREATE_FLAGS, FIELD, MUTED, REC, REC_HOVER,
    TEXT, UI_FONT,
)
from .core import FFMPEG, FFPROBE, FFPLAY, HAVE_FFPLAY, fmt_time, media_info
from .widgets import Button, rounded_rect


class FolderPicker(tk.Toplevel):
    """Свой диалог выбора папки (системный в Tk 9.0 сломан на Windows)."""

    def __init__(self, master, initial: str):
        super().__init__(master)
        self.result = None
        self.title("Куда сохранять записи")
        self.configure(bg=CARD)
        self.transient(master)
        self.resizable(False, False)
        self.protocol("WM_DELETE_WINDOW", self._cancel)

        start = Path(initial) if initial else Path.home()
        while not start.exists() and start.parent != start:
            start = start.parent
        self.current = start

        self.var_path = tk.StringVar(value=str(self.current))
        entry = tk.Entry(self, textvariable=self.var_path, bg=FIELD, fg=TEXT, relief="flat",
                         insertbackground=TEXT, font=(UI_FONT, 9))
        entry.pack(fill="x", padx=14, pady=(14, 8), ipady=7)
        entry.bind("<Return>", lambda _e: self._go(self.var_path.get()))

        mid = tk.Frame(self, bg=CARD)
        mid.pack(fill="both", expand=True, padx=14)
        self.listbox = tk.Listbox(mid, bg=FIELD, fg=TEXT, relief="flat", activestyle="none",
                                  highlightthickness=0, selectbackground="#4a4035",
                                  selectforeground=TEXT, font=(UI_FONT, 9), height=9, bd=0)
        sb = tk.Scrollbar(mid, orient="vertical", command=self.listbox.yview,
                          bg=FIELD, troughcolor=CARD, activebackground=BORDER,
                          highlightthickness=0, bd=0, width=10)
        self.listbox.configure(yscrollcommand=sb.set)
        self.listbox.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.listbox.bind("<Double-Button-1>", lambda _e: self._enter())
        self.listbox.bind("<Return>", lambda _e: self._enter())

        row = tk.Frame(self, bg=CARD)
        row.pack(fill="x", padx=14, pady=12)
        Button(row, "Наверх", self._up, parent_bg=CARD, bg=FIELD, fg=TEXT,
               hover=BORDER, radius=10, height=32, width=92).pack(side="left")
        Button(row, "Отмена", self._cancel, parent_bg=CARD, bg=FIELD, fg=MUTED,
               hover=BORDER, radius=10, height=32, width=92).pack(side="right")
        Button(row, "Выбрать", self._ok, parent_bg=CARD, bg=REC, fg="#ffffff",
               hover=REC_HOVER, radius=10, height=32, width=110).pack(side="right", padx=(0, 8))

        self.bind("<Escape>", lambda _e: self._cancel())
        self.geometry("520x380")
        self._fill()
        self.update_idletasks()
        x = master.winfo_rootx() + (master.winfo_width() - 520) // 2
        y = master.winfo_rooty() + (master.winfo_height() - 380) // 2
        self.geometry(f"+{max(0, x)}+{max(0, y)}")
        self.lift()
        try:
            self.grab_set()
        except Exception:
            pass
        entry.focus_set()
        entry.icursor("end")

    def _fill(self):
        self.var_path.set(str(self.current))
        self.listbox.delete(0, "end")
        self.paths = []
        try:
            dirs = sorted([d for d in self.current.iterdir() if d.is_dir()],
                          key=lambda p: p.name.lower())
        except Exception:
            dirs = []
        if self.current.parent != self.current:
            self.paths.append(self.current.parent)
            self.listbox.insert("end", "⤴  ..")
        for d in dirs:
            if d.name.startswith("."):
                continue
            self.paths.append(d)
            self.listbox.insert("end", "   " + d.name)
        drives = [f"{c}:\\" for c in "CDEFGH" if Path(f"{c}:\\").exists()]
        if drives:
            self.listbox.insert("end", "   ")
            for dr in drives:
                self.paths.append(Path(dr))
                self.listbox.insert("end", "   " + dr)

    def _enter(self):
        sel = self.listbox.curselection()
        if not sel or sel[0] >= len(self.paths):
            return
        target = self.paths[sel[0]]
        if target.is_dir():
            self.current = target
            self._fill()

    def _up(self):
        if self.current.parent != self.current:
            self.current = self.current.parent
            self._fill()

    def _go(self, text):
        p = Path(text.strip().strip('"'))
        if p.is_dir():
            self.current = p
            self._fill()

    def _ok(self):
        self.result = str(self.current)
        self.destroy()

    def _cancel(self):
        self.result = None
        self.destroy()


class Player(tk.Toplevel):
    """Просмотр записей: список слева, кадры справа, полоса перемотки снизу."""

    def __init__(self, master, folder: Path):
        super().__init__(master)
        self.title("Записи")
        self.configure(bg=BG)
        self.geometry("1080x680")
        self.minsize(780, 500)
        self.transient(master)
        self.protocol("WM_DELETE_WINDOW", self._close)

        self.folder = Path(folder)
        self.files: list[Path] = []
        self.current = None
        self.duration = 0.0
        self.position = 0.0
        self.playing = False
        self.video_proc = None
        self.audio_proc = None
        self.queue = None
        self.frame_size = (0, 0)
        self.video_size = (0, 0)
        self.photo = None
        self._base = 0.0
        self._t0 = 0.0
        self._resize_job = None
        self.sound_enabled = HAVE_FFPLAY
        self.var_time = tk.StringVar(value="—:— / —:—")
        self.var_hint = tk.StringVar(value="Двойной клик по записи — воспроизвести")

        self._build()
        self._load()
        self.bind("<space>", lambda _e: self._toggle())
        self.bind("<Escape>", lambda _e: self._close())
        self.after(60, self._tick)

    def _build(self):
        body = tk.Frame(self, bg=BG)
        body.pack(fill="both", expand=True, padx=14, pady=14)
        body.grid_rowconfigure(0, weight=1)
        body.grid_columnconfigure(1, weight=1)

        side = tk.Frame(body, bg=CARD, width=300)
        side.grid(row=0, column=0, sticky="ns")
        side.grid_propagate(False)
        tk.Label(side, text="Записи", bg=CARD, fg=TEXT, font=(UI_FONT, 10, "bold"),
                 anchor="w").pack(fill="x", padx=12, pady=(12, 0))
        tk.Label(side, textvariable=self.var_hint, bg=CARD, fg=MUTED, font=(UI_FONT, 8),
                 anchor="w", wraplength=270, justify="left").pack(fill="x", padx=12, pady=(2, 8))

        wrap = tk.Frame(side, bg=CARD)
        wrap.pack(fill="both", expand=True, padx=12)
        self.listbox = tk.Listbox(wrap, bg=FIELD, fg=TEXT, relief="flat", bd=0,
                                  selectbackground="#4a4035", selectforeground=TEXT,
                                  font=(UI_FONT, 9), highlightthickness=0, activestyle="none",
                                  exportselection=False)
        sb = tk.Scrollbar(wrap, orient="vertical", command=self.listbox.yview,
                          bg=FIELD, troughcolor=CARD, activebackground=BORDER,
                          highlightthickness=0, bd=0, width=10)
        self.listbox.configure(yscrollcommand=sb.set)
        self.listbox.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.listbox.bind("<Double-Button-1>", lambda _e: self._play_selected())

        row = tk.Frame(side, bg=CARD)
        row.pack(fill="x", padx=12, pady=12)
        Button(row, "Обновить", self._load, parent_bg=CARD, bg=FIELD, fg=MUTED,
               hover=BORDER, radius=10, height=32, width=104).pack(side="left")
        Button(row, "Папка", self._open_folder, parent_bg=CARD, bg=FIELD, fg=TEXT,
               hover=BORDER, radius=10, height=32, width=140).pack(side="right")

        right = tk.Frame(body, bg=BG)
        right.grid(row=0, column=1, sticky="nsew", padx=(12, 0))
        right.grid_rowconfigure(0, weight=1)
        right.grid_columnconfigure(0, weight=1)

        self.canvas = tk.Canvas(right, bg="#000000", highlightthickness=0, bd=0)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.canvas.bind("<Configure>", self._on_resize)

        controls = tk.Frame(right, bg=CARD)
        controls.grid(row=1, column=0, sticky="ew", pady=(10, 0))
        controls.grid_columnconfigure(2, weight=1)

        self.btn_play = Button(controls, "▶ Смотреть", self._toggle, parent_bg=CARD,
                               bg=ACCENT, fg="#ffffff", hover=ACCENT_HOVER, radius=12,
                               height=38, width=132, font=(UI_FONT, 9, "bold"))
        self.btn_play.grid(row=0, column=0, padx=(10, 10), pady=10)
        self.btn_sound = Button(
            controls, "Звук: вкл" if self.sound_enabled else "Звук: н/д",
            self._toggle_sound, parent_bg=CARD, bg=FIELD, fg=TEXT, hover=BORDER,
            radius=12, height=38, width=104)
        self.btn_sound.grid(row=0, column=1, pady=10)
        if not self.sound_enabled:
            self.btn_sound.set_state("disabled")

        mid = tk.Frame(controls, bg=CARD)
        mid.grid(row=0, column=2, sticky="ew", padx=12)
        mid.grid_columnconfigure(0, weight=1)
        self.bar = tk.Canvas(mid, height=8, bg=CARD, highlightthickness=0, bd=0,
                             cursor="hand2")
        self.bar.grid(row=0, column=0, sticky="ew")
        self.bar.bind("<Button-1>", self._seek)
        self.bar.bind("<B1-Motion>", self._seek)
        tk.Label(mid, textvariable=self.var_time, bg=CARD, fg=MUTED, font=("Consolas", 9),
                 anchor="w").grid(row=1, column=0, sticky="w", pady=(4, 0))

        Button(controls, "Закрыть", self._close, parent_bg=CARD, bg=FIELD, fg=MUTED,
               hover=BORDER, radius=12, height=38, width=104).grid(row=0, column=3,
                                                                   padx=(0, 10))

    def _open_folder(self):
        self.folder.mkdir(parents=True, exist_ok=True)
        os.startfile(str(self.folder))

    def _load(self):
        found = list(self.folder.glob("*.mp4")) + list(self.folder.glob("*.mkv")) \
            if self.folder.exists() else []
        self.files = sorted(found, key=lambda p: p.stat().st_mtime, reverse=True)
        self.listbox.delete(0, "end")
        for f in self.files:
            mb = f.stat().st_size / 1048576
            size = f"{mb / 1024:.1f} ГБ" if mb >= 1024 else f"{mb:.0f} МБ"
            self.listbox.insert("end", f"  {f.name}  ·  {size}")
        if not self.files:
            self.listbox.insert("end", "  Записей пока нет")
        else:
            self.listbox.selection_set(0)

    def _play_selected(self):
        sel = self.listbox.curselection()
        if not sel or sel[0] >= len(self.files):
            return
        self._open_file(self.files[sel[0]])

    def _open_file(self, path):
        self._stop_playback()
        self.current = Path(path)
        w, h, self.duration = media_info(self.current)
        self.video_size = (w, h)
        self.position = 0.0
        self._start(0.0)

    def _fit(self):
        w = max(64, self.canvas.winfo_width() - 4)
        h = max(36, self.canvas.winfo_height() - 4)
        vw, vh = self.video_size if self.video_size[0] else (16, 9)
        ratio = vw / vh if vh else 16 / 9
        if w / h > ratio:
            tw, th = int(h * ratio), h
        else:
            tw, th = w, int(w / ratio)
        return max(64, tw // 2 * 2), max(36, th // 2 * 2)

    def _start(self, at: float):
        if not self.current:
            return
        self._stop_procs()
        at = max(0.0, min(at, max(0.0, self.duration - 0.05)))
        self._base = at
        self.position = at
        self.frame_size = self._fit()
        w, h = self.frame_size
        cmd = [FFMPEG, "-hide_banner", "-loglevel", "error", "-ss", f"{at:.2f}",
               "-i", str(self.current), "-an", "-vf", f"scale={w}:{h}:flags=bilinear",
               "-r", "30", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
        try:
            self.video_proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                               stderr=subprocess.DEVNULL,
                                               creationflags=CREATE_FLAGS)
        except Exception:
            self.video_proc = None
            return
        self.queue = queue.Queue(maxsize=3)
        threading.Thread(target=self._reader, args=(self.video_proc, self.queue,
                                                    w * h * 3), daemon=True).start()
        if self.sound_enabled:
            self._start_audio(at)
        self.playing = True
        self._t0 = time.monotonic()
        self.btn_play.set_text("❚❚ Пауза")
        self.var_hint.set(self.current.name)

    def _reader(self, proc, q, frame_size):
        while True:
            try:
                buf = proc.stdout.read(frame_size)
            except Exception:
                break
            if not buf or len(buf) < frame_size:
                break
            try:
                if q.full():
                    q.get_nowait()
                q.put_nowait(buf)
            except Exception:
                break

    def _start_audio(self, at: float):
        cmd = [FFPLAY, "-nodisp", "-autoexit", "-loglevel", "quiet",
               "-ss", f"{at:.2f}", "-i", str(self.current)]
        try:
            self.audio_proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL,
                                               stdout=subprocess.DEVNULL,
                                               stderr=subprocess.DEVNULL,
                                               creationflags=CREATE_FLAGS)
        except Exception:
            self.audio_proc = None

    def _stop_procs(self):
        for p in (self.video_proc, self.audio_proc):
            if p and p.poll() is None:
                try:
                    p.kill()
                    p.wait(timeout=2)
                except Exception:
                    pass
        self.video_proc = None
        self.audio_proc = None
        self.queue = None

    def _stop_playback(self):
        if self.playing:
            self.position = self._base + (time.monotonic() - self._t0)
        self._stop_procs()
        self.playing = False
        if hasattr(self, "btn_play"):
            self.btn_play.set_text("▶ Смотреть")

    def _toggle(self):
        if not self.current:
            self._play_selected()
            if not self.current:
                return
        if self.playing:
            self.position = self._base + (time.monotonic() - self._t0)
            self._stop_procs()
            self.playing = False
            self.btn_play.set_text("▶ Смотреть")
        else:
            self._start(self.position)

    def _toggle_sound(self):
        if not HAVE_FFPLAY:
            return
        self.sound_enabled = not self.sound_enabled
        self.btn_sound.set_text("Звук: вкл" if self.sound_enabled else "Звук: выкл")
        if not self.sound_enabled:
            if self.audio_proc and self.audio_proc.poll() is None:
                try:
                    self.audio_proc.kill()
                except Exception:
                    pass
            self.audio_proc = None
        elif self.playing:
            at = self._base + (time.monotonic() - self._t0)
            self._start_audio(at)

    def _seek(self, e):
        if not self.current or not self.duration:
            return
        frac = max(0.0, min(1.0, e.x / max(1, self.bar.winfo_width())))
        target = self.duration * frac
        was_playing = self.playing
        self._stop_procs()
        if was_playing:
            self._start(target)
        else:
            self.position = target
            self._grab_frame(target)
            self._sync_ui()

    def _grab_frame(self, at: float):
        """Один кадр на позиции (для перемотки на паузе)."""
        w, h = self._fit()
        cmd = [FFMPEG, "-hide_banner", "-loglevel", "error", "-ss", f"{at:.2f}",
               "-i", str(self.current), "-frames:v", "1", "-an", "-vf", f"scale={w}:{h}",
               "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
        try:
            buf = subprocess.run(cmd, capture_output=True, timeout=30,
                                 creationflags=CREATE_FLAGS).stdout
        except Exception:
            return
        if len(buf) >= w * h * 3:
            self.frame_size = (w, h)
            try:
                self.photo = ImageTk.PhotoImage(Image.frombytes("RGB", (w, h),
                                                                buf[:w * h * 3]))
                self._show()
            except Exception:
                pass

    def _show(self):
        c = self.canvas
        c.delete("frame")
        if self.photo:
            c.create_image(c.winfo_width() / 2, c.winfo_height() / 2,
                           image=self.photo, tags="frame")

    def _draw_bar(self):
        c = self.bar
        c.delete("all")
        w = c.winfo_width()
        h = max(2, c.winfo_height())
        if w < 4:
            return
        frac = self.position / self.duration if self.duration else 0.0
        frac = max(0.0, min(1.0, frac))
        rounded_rect(c, 0, 0, w, h, h // 2, fill=FIELD, outline="")
        if frac > 0:
            rounded_rect(c, 0, 0, max(h, int(w * frac)), h, h // 2, fill=ACCENT,
                         outline="")

    def _sync_ui(self):
        if self.duration:
            self.var_time.set(f"{fmt_time(self.position)} / {fmt_time(self.duration)}")
        else:
            self.var_time.set("—:— / —:—")
        self._draw_bar()

    def _on_resize(self, _=None):
        self._show()
        if self._resize_job:
            self.after_cancel(self._resize_job)
        self._resize_job = self.after(400, self._after_resize)

    def _after_resize(self):
        self._resize_job = None
        if not self.current:
            return
        at = self.position
        if self.playing:
            self._stop_procs()
            self._start(at)
        else:
            self._grab_frame(at)

    def _tick(self):
        if self.playing and self.queue is not None and self.frame_size[0]:
            buf = None
            while True:
                try:
                    buf = self.queue.get_nowait()
                except queue.Empty:
                    break
            if buf:
                try:
                    self.photo = ImageTk.PhotoImage(Image.frombytes("RGB", self.frame_size,
                                                                    buf))
                    self._show()
                except Exception:
                    pass
            self.position = self._base + (time.monotonic() - self._t0)
            if self.duration and self.position >= self.duration - 0.05:
                self.position = self.duration
                self._stop_playback()
            self._sync_ui()
        self.after(33, self._tick)

    def _close(self):
        self._stop_procs()
        self.destroy()