"""Главное окно: превью, вкладки настроек, запись.

Три зоны: сверху заголовок и статус, по центру превью + карточка с вкладками,
снизу таймер и кнопки.
"""

import ctypes
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
import traceback
from datetime import datetime
from pathlib import Path
from tkinter import messagebox, ttk

from PIL import Image, ImageTk

from .audio import AudioRecorder, list_audio_sources
from .config import (
    ACCENT, ACCENT_HOVER, AUTOSTOP_CHOICES, BG, BORDER, CARD, CODECS, CONFIG_PATH,
    COUNTDOWN_CHOICES, CREATE_FLAGS, DEFAULT_OUT_DIR, FIELD, FPS_CHOICES, LOG_PATH,
    MUTED, NO_AUDIO, OK, PRESETS, PREVIEW_FPS, REC, REC_HOVER, SCALES, TEXT, UI_FONT,
)
from .core import (
    FFMPEG, audio_level, build_capture_cmd, get_monitors, mux_av,
)
from .dialogs import FolderPicker, Player
from .widgets import Button, Card, Segmented, Slider, Switch, style_combobox

TABS = ("Экран", "Качество", "Звук", "Ещё")


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass  # на старых Windows может не быть этой функции — не страшно

        self.title("Kadro — запись экрана")
        self.configure(bg=BG)
        self.geometry("1020x680")
        self.minsize(920, 620)

        # Иконка окна — тот же логотип, что на витрине GitHub.
        # В собранном exe картинки лежат во временной папке _MEIPASS, в исходниках — в assets/
        try:
            base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
            ico_path = base / "assets" / "kadro.ico"
            if ico_path.exists():
                self.iconbitmap(str(ico_path))
            else:
                png_path = base / "assets" / "kadro.png"
                if png_path.exists():
                    self._icon_photo = ImageTk.PhotoImage(
                        Image.open(png_path).convert("RGBA").resize((32, 32)))
                    self.iconphoto(True, self._icon_photo)
        except Exception:
            pass

        # Состояние записи
        self.video_proc = None
        self.recorders: list[AudioRecorder] = []
        self.video_started = 0.0
        self.tmp_video = None
        self.tmp_audio: list[Path] = []
        self.started_at = 0.0
        self.out_file = None
        self.had_audio = False
        self.stopping = False
        self.counting_down = False
        self.countdown_job = None
        self.ffmpeg_log = None

        # Превью
        self.photo = None
        self.preview_proc = None
        self.preview_queue = None
        self.preview_size = None
        self.preview_restart_job = None

        self.pending_status = None
        self.tick_count = 0
        self.cfg = self._read_config()

        self.report_callback_exception = self._on_callback_error
        self.monitors = get_monitors()
        self.audio_sources = list_audio_sources()
        self.audio_map = dict(self.audio_sources)

        style_combobox(self)
        self._build()
        self._apply_config()
        self.update_idletasks()
        self._light_titlebar()
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        # Иконку в заголовке Windows ставит только после того, как окно реально показано,
        # поэтому откладываем на первый кадр.
        self.after(100, self._apply_window_icon)

        # Глобальный хоткей F9: старт/стоп, даже когда игра в фокусе.
        # Делаем на message-only окне, чтобы не мешать ничему на рабочем столе.
        self._hotkey_queue = queue.Queue()
        self._start_hotkey_thread()
        self.after(200, self._poll_hotkey)

        self.after(200, self._preview_start)
        self.after(33, self._preview_poll)
        self.after(500, self._tick)

    # ---------- глобальный хоткей ----------

    def _log(self, text):
        try:
            with open(Path(os.environ.get("TEMP", ".")) / "kadro_crash.log", "a",
                      encoding="utf-8") as f:
                f.write(f"\n{datetime.now():%H:%M:%S}  {text}\n")
        except Exception:
            pass

    def _start_hotkey_thread(self):
        """Отдельный поток: невидимое окно ловит WM_HOTKEY и кладёт событие в очередь."""
        import threading as _t
        self._hotkey_thread = _t.Thread(
            target=App._hotkey_loop, args=(self._hotkey_queue,), daemon=True)
        self._hotkey_thread.start()

    @staticmethod
    def _hotkey_loop(q):
        import ctypes as ct
        from ctypes import wintypes as wt

        user32 = ct.WinDLL("user32", use_last_error=True)
        kernel32 = ct.WinDLL("kernel32", use_last_error=True)

        WNDPROC = ct.WINFUNCTYPE(ct.c_longlong, wt.HWND, ct.c_uint, wt.WPARAM, wt.LPARAM)

        class WNDCLASSW(ct.Structure):
            _fields_ = [
                ("style", ct.c_uint),
                ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ct.c_int),
                ("cbWndExtra", ct.c_int),
                ("hInstance", wt.HINSTANCE),
                ("hIcon", wt.HICON),
                ("hCursor", wt.HANDLE),
                ("hbrBackground", wt.HBRUSH),
                ("lpszMenuName", wt.LPCWSTR),
                ("lpszClassName", wt.LPCWSTR),
            ]

        msg = wt.MSG()

        @WNDPROC
        def wnd_proc(hwnd, uMsg, wParam, lParam):
            if uMsg == 0x0312:  # WM_HOTKEY
                q.put("toggle")
                return 0
            return user32.DefWindowProcW(hwnd, uMsg, wParam, lParam)

        cls = WNDCLASSW()
        cls.lpfnWndProc = wnd_proc
        cls.hInstance = kernel32.GetModuleHandleW(None)
        cls.lpszClassName = "KadroHotkeyWnd"
        user32.RegisterClassW.argtypes = [ct.POINTER(WNDCLASSW)]
        user32.RegisterClassW.restype = wt.ATOM
        user32.CreateWindowExW.argtypes = [
            ct.c_uint, wt.LPCWSTR, wt.LPCWSTR, ct.c_uint, ct.c_int, ct.c_int,
            ct.c_int, ct.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID]
        user32.CreateWindowExW.restype = wt.HWND
        user32.RegisterHotKey.argtypes = [wt.HWND, ct.c_int, ct.c_uint, ct.c_uint]
        user32.RegisterHotKey.restype = wt.BOOL
        user32.RegisterClassW(ct.byref(cls))
        hwnd = user32.CreateWindowExW(0, "KadroHotkeyWnd", None, 0,
                                      0, 0, 0, 0, -3, None,
                                      cls.hInstance, None)
        # MOD_NOREPEAT(0x4000) + VK_F9(0x78) — нажал раз, сработало один раз
        ok = user32.RegisterHotKey(hwnd, 1, 0x4000, 0x78)
        try:
            with open(Path(os.environ.get("TEMP", ".")) / "kadro_crash.log", "a",
                      encoding="utf-8") as f:
                f.write(f"\n{datetime.now():%H:%M:%S}  hotkey thread ok={ok} hwnd={hwnd}\n")
        except Exception:
            pass

        while True:
            r = user32.GetMessageW(ct.byref(msg), None, 0, 0)
            if r in (0, -1):
                break
            user32.TranslateMessage(ct.byref(msg))
            user32.DispatchMessageW(ct.byref(msg))

    def _poll_hotkey(self):
        """Tk забирает нажатия из очереди (поток не может трогать Tk напрямую)."""
        try:
            while True:
                self._hotkey_queue.get_nowait()
                self._on_hotkey()
        except queue.Empty:
            pass
        self.after(200, self._poll_hotkey)

    def _on_hotkey(self):
        """F9: если пишем — стоп, иначе — старт."""
        running = self.video_proc and self.video_proc.poll() is None
        if running or self.counting_down:
            self.stop()
        else:
            self.start()

    def _apply_window_icon(self):
        # В собранном exe картинки лежат во временной папке _MEIPASS, в исходниках — в assets/
        try:
            base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
            ico_path = base / "assets" / "kadro.ico"
            if ico_path.exists():
                self.iconbitmap(str(ico_path))
            else:
                png_path = base / "assets" / "kadro.png"
                if png_path.exists():
                    self._icon_photo = ImageTk.PhotoImage(
                        Image.open(png_path).convert("RGBA").resize((32, 32)))
                    self.iconphoto(True, self._icon_photo)
        except Exception as exc:
            # Если иконка не применилась, не молчим: пишем причину в лог.
            try:
                with open(Path(os.environ.get("TEMP", ".")) / "kadro_crash.log", "a",
                          encoding="utf-8") as f:
                    f.write(f"\n{datetime.now():%Y-%m-%d %H:%M:%S}  icon error: {exc}\n")
            except Exception:
                pass

    def _on_callback_error(self, exc_type, exc, tb):
        """Любая ошибка в Tk-колбэке пишется в лог, а не молча роняет окно."""
        try:
            with open(Path(os.environ.get("TEMP", ".")) / "kadro_crash.log", "a",
                      encoding="utf-8") as f:
                f.write(f"\n{datetime.now():%Y-%m-%d %H:%M:%S}  {exc_type.__name__}: {exc}\n")
                traceback.print_exception(exc_type, exc, tb, file=f)
        except Exception:
            pass
        try:
            self.var_status.set(f"Ошибка: {exc}")
        except Exception:
            pass

    def _logo_image(self, size=44):
        """Логотип для шапки окна. Возвращает PhotoImage или None, если файла нет."""
        try:
            base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
            png = base / "assets" / "kadro.png"
            if not png.exists():
                return None
            return ImageTk.PhotoImage(
                Image.open(png).convert("RGBA").resize((size, size), Image.LANCZOS))
        except Exception:
            return None

    def _light_titlebar(self):
        """Просим Windows нарисовать светлый заголовок окна (не зависит от темы системы)."""
        try:
            hwnd = ctypes.windll.user32.GetParent(self.winfo_id())
            value = ctypes.c_int(0)
            for attr in (20, 19):
                if ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr,
                                                              ctypes.byref(value), 4) == 0:
                    break
        except Exception:
            pass

    # ---------- сборка интерфейса ----------

    def _build(self):
        self.var_mon = tk.StringVar()
        self.var_fps = tk.StringVar()
        self.var_scale = tk.StringVar()
        self.var_codec = tk.StringVar()
        self.var_preset = tk.StringVar()
        self.var_audio = tk.StringVar()
        self.var_folder = tk.StringVar()
        self.var_status = tk.StringVar(value="Готов к записи")
        self.var_time = tk.StringVar(value="00:00")
        self.var_disk = tk.StringVar(value="")
        self.var_cursor = tk.BooleanVar(value=True)
        self.var_mix = tk.BooleanVar(value=False)
        self.var_countdown = tk.StringVar(value="0")
        self.var_container = tk.StringVar(value="MP4")
        self.var_autostop = tk.StringVar(value="Без ограничения")
        self.var_open_after = tk.BooleanVar(value=False)
        self.var_quality = tk.IntVar(value=22)
        self.var_quality_label = tk.StringVar(value="22 · стандарт")
        self.var_tab = tk.StringVar(value="Экран")
        self.var_state = tk.StringVar(value="Готов")

        monitor_names = [f"Монитор {i + 1} · {w}×{h}"
                         for i, (_, _, w, h) in enumerate(self.monitors)]
        audio_names = [label for label, _ in self.audio_sources]

        self.grid_rowconfigure(1, weight=1)
        self.grid_columnconfigure(0, weight=1)

        self._build_header()
        self._build_body(monitor_names, audio_names)
        self._build_footer()

        for var in (self.var_mon, self.var_fps, self.var_scale, self.var_audio):
            var.trace_add("write", lambda *a: self._refresh_preview())
        self._show_tab()
        self._refresh_preview()

    def _build_header(self):
        head = tk.Frame(self, bg=BG)
        head.grid(row=0, column=0, sticky="ew", padx=24, pady=(22, 16))
        head.grid_columnconfigure(1, weight=1)

        titles = tk.Frame(head, bg=BG)
        titles.grid(row=0, column=0, sticky="w")
        logo = self._logo_image()
        if logo:
            tk.Label(titles, image=logo, bg=BG).pack(side="left", padx=(0, 12))
        tk.Label(titles, text="Kadro", bg=BG, fg=TEXT,
                 font=(UI_FONT, 22, "bold")).pack(side="left", anchor="w")
        tk.Label(titles, text="Снимай, не отвлекаясь", bg=BG, fg=MUTED,
                 font=(UI_FONT, 11)).pack(anchor="w", pady=(2, 0))

        self.status_pill = tk.Canvas(head, width=136, height=34, bg=BG,
                                     highlightthickness=0, bd=0)
        self.status_pill.grid(row=0, column=2, sticky="e")
        self._draw_status_pill()

    def _build_body(self, monitor_names, audio_names):
        body = tk.Frame(self, bg=BG)
        body.grid(row=1, column=0, sticky="nsew", padx=24)
        body.grid_rowconfigure(0, weight=1)
        body.grid_columnconfigure(0, weight=1)

        self.preview = tk.Canvas(body, bg=BG, highlightthickness=0, bd=0)
        self.preview.grid(row=0, column=0, sticky="nsew")
        self.preview.bind("<Configure>", self._on_preview_resize)

        side = Card(body, width=372)
        side.grid(row=0, column=1, sticky="ns", padx=(20, 0))
        holder = side.inner

        self.tab_bar = Segmented(holder, TABS, self.var_tab)
        self.tab_bar.pack(fill="x")

        pages = tk.Frame(holder, bg=CARD)
        pages.pack(fill="both", expand=True, pady=(14, 0))
        self.pages = {}
        for name in TABS:
            self.pages[name] = tk.Frame(pages, bg=CARD)
        self.var_tab.trace_add("write", lambda *a: self._show_tab())

        self._build_screen_tab(self.pages["Экран"], monitor_names)
        self._build_quality_tab(self.pages["Качество"])
        self._build_sound_tab(self.pages["Звук"], audio_names)
        self._build_more_tab(self.pages["Ещё"])

        foot = tk.Frame(holder, bg=CARD)
        foot.pack(fill="x", pady=(12, 0))
        foot.grid_columnconfigure(0, weight=1)
        foot.grid_columnconfigure(1, weight=1)
        self.folder_button = Button(foot, "Папка", self._pick_folder, parent_bg=CARD,
                                    bg=FIELD, fg=TEXT, hover=BORDER, radius=10,
                                    height=38, font=(UI_FONT, 11))
        self.folder_button.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        self.library_button = Button(foot, "Записи", self._open_player, parent_bg=CARD,
                                     bg=FIELD, fg=TEXT, hover=BORDER, radius=10,
                                     height=38, font=(UI_FONT, 11))
        self.library_button.grid(row=0, column=1, sticky="ew", padx=(6, 0))
        tk.Label(holder, textvariable=self.var_disk, bg=CARD, fg=MUTED,
                 font=(UI_FONT, 10), anchor="w", wraplength=330,
                 justify="left").pack(fill="x", pady=(8, 0))

    def _caption(self, parent, text):
        tk.Label(parent, text=text, bg=CARD, fg=MUTED, font=(UI_FONT, 10),
                 anchor="w").pack(fill="x", pady=(12, 0))

    def _combo(self, parent, var, values):
        cb = ttk.Combobox(parent, textvariable=var, values=values, state="readonly",
                          style="Flat.TCombobox", width=1)
        cb.pack(fill="x", pady=(5, 0))
        self.combos.append(cb)
        return cb

    def _two_column(self, parent, left, right):
        row = tk.Frame(parent, bg=CARD)
        row.pack(fill="x", pady=(8, 0))
        row.grid_columnconfigure(0, weight=1)
        row.grid_columnconfigure(1, weight=1)
        for i, (label, values, var) in enumerate((left, right)):
            cell = tk.Frame(row, bg=CARD)
            cell.grid(row=0, column=i, sticky="ew", padx=(0, 6) if i == 0 else (6, 0))
            self._caption(cell, label)
            self._combo(cell, var, values)

    def _switch_row(self, parent, text, var, hint=None):
        row = tk.Frame(parent, bg=CARD)
        row.pack(fill="x", pady=(10, 0))
        box = tk.Frame(row, bg=CARD)
        box.pack(side="left", fill="x", expand=True)
        tk.Label(box, text=text, bg=CARD, fg=TEXT, font=(UI_FONT, 11),
                 anchor="w").pack(fill="x")
        if hint:
            tk.Label(box, text=hint, bg=CARD, fg=MUTED, font=(UI_FONT, 10),
                     anchor="w", wraplength=210, justify="left").pack(fill="x", pady=(1, 0))

        right = tk.Frame(row, bg=CARD)
        right.pack(side="right")
        state_label = tk.Label(right, text="Вкл" if var.get() else "Выкл", bg=CARD,
                               fg=ACCENT if var.get() else MUTED,
                               font=(UI_FONT, 10, "bold"))
        state_label.pack(side="left", padx=(0, 8))
        sw = Switch(right, var, parent_bg=CARD)
        sw.pack(side="left")

        def sync(*_a):
            on = bool(var.get())
            state_label.configure(text="Вкл" if on else "Выкл",
                                  fg=ACCENT if on else MUTED)

        var.trace_add("write", sync)
        self.switches.append(sw)
        return sw

    def _build_screen_tab(self, page, monitor_names):
        self.combos = []
        self.switches = []
        self.segments = []
        self.sliders = []
        self._caption(page, "Монитор")
        self.combo_mon = self._combo(page, self.var_mon, monitor_names)
        self._two_column(page,
                         ("Кадры", [f"{v} fps" for v in FPS_CHOICES], self.var_fps),
                         ("Размер", list(SCALES), self.var_scale))
        self._switch_row(page, "Курсор в записи", self.var_cursor,
                         "точка мыши попадает в кадр")

    def _build_quality_tab(self, page):
        self._caption(page, "Пресет")
        self.preset_seg = Segmented(page, list(PRESETS), self.var_preset, self._on_preset)
        self.preset_seg.pack(fill="x", pady=(8, 0))
        self.segments.append(self.preset_seg)

        cqp_row = tk.Frame(page, bg=CARD)
        cqp_row.pack(fill="x", pady=(16, 0))
        tk.Label(cqp_row, text="Сжатие", bg=CARD, fg=TEXT, font=(UI_FONT, 11),
                 ).pack(side="left")
        tk.Label(cqp_row, textvariable=self.var_quality_label, bg=CARD, fg=MUTED,
                 font=(UI_FONT, 10)).pack(side="right")
        self.quality_slider = Slider(page, self.var_quality, 14, 34, self._on_quality,
                                     parent_bg=CARD)
        self.quality_slider.pack(fill="x", pady=(2, 0))
        self.sliders = [self.quality_slider]

        self._caption(page, "Кодек")
        self.combo_codec = self._combo(page, self.var_codec, list(CODECS))

    def _build_sound_tab(self, page, audio_names):
        self._caption(page, "Источник")
        self.combo_audio = self._combo(page, self.var_audio, audio_names)
        self._switch_row(page, "Микрофон + система", self.var_mix,
                         "две дорожки, сводятся при остановке")

    def _build_more_tab(self, page):
        self._caption(page, "Отсчёт перед стартом")
        self.countdown_seg = Segmented(page, COUNTDOWN_CHOICES, self.var_countdown)
        self.countdown_seg.pack(fill="x", pady=(8, 0))
        self.segments.append(self.countdown_seg)

        self._caption(page, "Формат файла")
        self.format_seg = Segmented(page, ["MP4", "MKV"], self.var_container)
        self.format_seg.pack(fill="x", pady=(8, 0))
        self.segments.append(self.format_seg)

        tk.Frame(page, bg=CARD, height=14).pack(fill="x")
        self._caption(page, "Автостоп")
        self.combo_autostop = self._combo(page, self.var_autostop, AUTOSTOP_CHOICES)
        self._switch_row(page, "Открыть запись после", self.var_open_after,
                         "плеер запустится сам")

    def _build_footer(self):
        bar = Card(self, height=92)
        bar.grid(row=2, column=0, sticky="ew", padx=24, pady=(16, 20))
        b = bar.inner
        b.grid_columnconfigure(1, weight=1)
        tk.Label(b, textvariable=self.var_time, bg=CARD, fg=TEXT,
                 font=(UI_FONT, 24, "bold"), width=5, anchor="w").grid(
            row=0, column=0, rowspan=2, sticky="w")
        tk.Label(b, textvariable=self.var_status, bg=CARD, fg=MUTED,
                 font=(UI_FONT, 11), anchor="w").grid(row=0, column=1,
                                                      sticky="w", padx=(16, 0))
        self.stop_button = Button(b, "■", self.stop, parent_bg=CARD, bg=FIELD,
                                  fg=MUTED, hover=BORDER, radius=24, height=48,
                                  width=48, font=(UI_FONT, 12, "bold"))
        self.stop_button.grid(row=0, column=2, rowspan=2, padx=(10, 10))
        self.stop_button.set_state("disabled")
        self.hint_f9 = tk.Label(b, text="F9 — старт/стоп", bg=CARD, fg=MUTED,
                                font=(UI_FONT, 10))
        self.hint_f9.grid(row=1, column=1, sticky="w", padx=(16, 0))
        self.record_button = Button(b, "Запись", self.start, parent_bg=CARD, bg=REC,
                                    fg="#ffffff", hover=REC_HOVER, disabled_bg="#4a2a28",
                                    disabled_fg="#ffffff", radius=24, height=48, width=180,
                                    font=(UI_FONT, 13, "bold"), dot="#ffffff")
        self.record_button.grid(row=0, column=3, rowspan=2)

    # ---------- статус и пилюля ----------

    def _draw_status_pill(self):
        c = self.status_pill
        c.delete("all")
        w, h = 136, 34
        state = self.var_state.get()
        busy = state in ("Запись", "Сохранение")
        from .widgets import rounded_rect
        rounded_rect(c, 0, 0, w - 1, h - 1, h / 2,
                     fill="#3a2525" if busy else "#26272e",
                     outline="#4a2a28" if busy else "#35363e")
        c.create_oval(15, h / 2 - 4, 23, h / 2 + 4,
                      fill=REC if busy else OK, outline="")
        c.create_text(32, h / 2, text=state, anchor="w", fill=TEXT, font=(UI_FONT, 11))

    def _set_state(self, state: str):
        self.var_state.set(state)
        self._draw_status_pill()
        self.update_idletasks()

    # ---------- вкладки ----------

    def _show_tab(self):
        current = self.var_tab.get()
        for name, page in self.pages.items():
            if name == current:
                page.pack(fill="both", expand=True)
            else:
                page.pack_forget()

    def _on_preset(self):
        self.var_fps.set("30 fps" if self.var_preset.get() == "Лёгкое" else "60 fps")
        self.var_quality.set(PRESETS[self.var_preset.get()][0])

    def _on_quality(self, value):
        v = int(value)
        names = {14: "максимум качества", 18: "очень высокое", 22: "стандарт",
                 26: "компактно", 30: "малый файл", 34: "экономия места"}
        self.var_quality_label.set(f"{v} · {names.get(v, 'своё')}")
        # Если ползунок совпал с пресетом — подсветим его
        if getattr(self, "_quality_guard", False):
            return
        for name, qp in PRESETS.items():
            if qp[0] == v and name != self.var_preset.get():
                self._quality_guard = True
                self.var_preset.set(name)
                self._quality_guard = False
                break

    # ---------- превью ----------

    def _preview_geometry(self):
        w, h = self.preview.winfo_width(), self.preview.winfo_height()
        if w < 60 or h < 60:
            return None
        mon = self._monitor_index()
        mw, mh = self.monitors[mon][2], self.monitors[mon][3]
        ratio = mw / mh if mh else 16 / 9
        bw, bh = w - 12, h - 12
        if bw / bh > ratio:
            tw, th = int(bh * ratio), bh
        else:
            tw, th = bw, int(bw / ratio)
        return max(64, tw // 2 * 2), max(36, th // 2 * 2)

    def _monitor_index(self):
        try:
            return list(self.combo_mon["values"]).index(self.var_mon.get())
        except Exception:
            return 0

    def _on_preview_resize(self, _=None):
        self._draw_preview()
        if self.preview_restart_job:
            self.after_cancel(self.preview_restart_job)
        self.preview_restart_job = self.after(350, self._preview_start)

    def _preview_start(self):
        """Запускает ffmpeg, отдающий кадры экрана маленького размера."""
        self.preview_restart_job = None
        geometry = self._preview_geometry()
        if not geometry:
            return
        if self.video_proc and self.video_proc.poll() is None:
            return  # идёт запись — превью не нужно, это лишняя нагрузка на GPU
        if not self.winfo_viewable():
            return
        if geometry == self.preview_size and self.preview_proc and \
                self.preview_proc.poll() is None:
            return

        self._preview_stop()
        tw, th = geometry
        self.preview_size = (tw, th)
        chain = (f"ddagrab=output_idx={self._monitor_index()}:framerate={PREVIEW_FPS}:"
                 f"draw_mouse=1,hwdownload,format=bgra,scale={tw}:{th}")
        cmd = [FFMPEG, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", chain,
               "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
        try:
            self.preview_proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                                 stderr=subprocess.DEVNULL,
                                                 creationflags=CREATE_FLAGS)
        except Exception:
            self.preview_proc = None
            return
        self.preview_queue = queue.Queue(maxsize=2)
        threading.Thread(target=self._preview_reader,
                         args=(self.preview_proc, self.preview_queue, tw * th * 3),
                         daemon=True).start()

    def _preview_stop(self):
        proc = self.preview_proc
        self.preview_proc = None
        self.preview_queue = None
        if proc and proc.poll() is None:
            try:
                proc.kill()
                proc.wait(timeout=3)
            except Exception:
                pass

    @staticmethod
    def _preview_reader(proc, q, frame_size):
        while True:
            buf = proc.stdout.read(frame_size)
            if not buf or len(buf) < frame_size:
                break
            try:
                if q.full():
                    q.get_nowait()
                q.put_nowait(buf)
            except Exception:
                break

    def _preview_poll(self):
        q = self.preview_queue
        if q is not None:
            try:
                buf = q.get_nowait()
            except queue.Empty:
                buf = None
            if buf and self.preview_size:
                try:
                    self.photo = ImageTk.PhotoImage(
                        Image.frombytes("RGB", self.preview_size, buf))
                    self._draw_preview()
                except Exception:
                    pass
        self.after(33, self._preview_poll)

    @staticmethod
    def _chip(canvas, x, y, text, fg="#d8d8dd", bg="#232327"):
        t = canvas.create_text(x + 10, y + 8, text=text, anchor="nw", fill=fg,
                               font=(UI_FONT, 10))
        b = canvas.bbox(t)
        canvas.create_rectangle(b[0] - 10, b[1] - 6, b[2] + 10, b[3] + 6,
                                fill=bg, outline="", tags="chipbg")
        return t

    def _draw_preview(self):
        canvas = self.preview
        canvas.delete("all")
        w, h = canvas.winfo_width(), canvas.winfo_height()
        if w < 20 or h < 20:
            return
        from .widgets import rounded_rect
        rounded_rect(canvas, 0, 0, w - 1, h - 1, 16, fill="#0b0b0d", outline="")
        geometry = self._preview_geometry()
        if geometry and self.photo:
            canvas.create_image(w / 2, h / 2, image=self.photo)
        elif geometry:
            canvas.create_text(w / 2, h / 2, text="Превью экрана", fill="#7d7d84",
                               font=(UI_FONT, 12))
        mon = self._monitor_index()
        mw, mh = self.monitors[mon][2], self.monitors[mon][3]
        scale = SCALES.get(self.var_scale.get(), 1.0)
        tw, th = (scale if isinstance(scale, tuple) else (int(mw * scale), int(mh * scale)))
        self._chip(canvas, 12, 10, f"{tw}×{th} · {self.var_fps.get()}")
        if self.video_proc and self.video_proc.poll() is None:
            self._chip(canvas, w - 92, 10, "● REC", fg="#ffffff", bg="#ff3b30")

    def _refresh_preview(self):
        if not hasattr(self, "preview"):
            return
        self._draw_preview()
        self._update_folder_button()
        self._preview_start()

    def _update_folder_button(self):
        path = self.var_folder.get() or str(DEFAULT_OUT_DIR)
        short = path if len(path) <= 34 else path[:14] + "…" + path[-16:]
        self.folder_button.set_text(short)

    # ---------- настройки из файла ----------

    def _apply_config(self):
        c = self.cfg
        names = self.combo_mon["values"]
        self.var_mon.set(c.get("monitor") if c.get("monitor") in names else names[0])
        fps = str(c.get("fps", 60)) + " fps"
        fps_values = [f"{v} fps" for v in FPS_CHOICES]
        self.var_fps.set(fps if fps in fps_values else "60 fps")
        scale = c.get("scale")
        self.var_scale.set(scale if scale in SCALES else "100%")
        codec = c.get("codec")
        self.var_codec.set(codec if codec in CODECS else list(CODECS)[0])
        preset = c.get("preset")
        self.var_preset.set(preset if preset in PRESETS else list(PRESETS)[0])
        audio = c.get("audio")
        audio_values = list(self.combo_audio["values"])
        self.var_audio.set(audio if audio in audio_values else self._default_audio())
        self.var_folder.set(c.get("outdir") or str(DEFAULT_OUT_DIR))
        try:
            self.var_quality.set(int(c.get("quality", PRESETS[self.var_preset.get()][0])))
        except Exception:
            self.var_quality.set(PRESETS[self.var_preset.get()][0])
        self.var_cursor.set(bool(c.get("cursor", True)))
        self.var_mix.set(bool(c.get("mix", False)))
        self.var_open_after.set(bool(c.get("open_after", False)))
        cd = str(c.get("countdown", "0"))
        self.var_countdown.set(cd if cd in COUNTDOWN_CHOICES else "0")
        fmt = str(c.get("container", "MP4")).upper()
        self.var_container.set(fmt if fmt in ("MP4", "MKV") else "MP4")
        autostop = c.get("autostop") or "Без ограничения"
        self.var_autostop.set(autostop if autostop in AUTOSTOP_CHOICES else "Без ограничения")
        self._on_quality(self.var_quality.get())
        self._refresh_preview()
        self._update_disk()

    def _default_audio(self):
        values = list(self.combo_audio["values"])
        for v in values:
            if v.startswith("Звук системы"):
                return v
        return values[0] if values else NO_AUDIO

    def _read_config(self):
        try:
            return json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))
        except Exception:
            pass
        # Раньше программа называлась ScreenRec и жила в своём каталоге настроек.
        # Переносим старые настройки один раз, с переименованием ключа cqp -> quality.
        old = Path(os.environ.get("APPDATA") or Path.home()) / "ScreenRec" / "config.json"
        try:
            data = json.loads(old.read_text(encoding="utf-8-sig"))
            if "cqp" in data and "quality" not in data:
                data["quality"] = data.pop("cqp")
            return data
        except Exception:
            return {}

    def _save_config(self):
        data = {
            "monitor": self.var_mon.get(),
            "fps": int(self.var_fps.get().rstrip(" fps")),
            "scale": self.var_scale.get(),
            "codec": self.var_codec.get(),
            "preset": self.var_preset.get(),
            "audio": self.var_audio.get(),
            "outdir": self.var_folder.get(),
            "quality": int(self.var_quality.get()),
            "cursor": bool(self.var_cursor.get()),
            "mix": bool(self.var_mix.get()),
            "countdown": self.var_countdown.get(),
            "container": self.var_container.get(),
            "autostop": self.var_autostop.get(),
            "open_after": bool(self.var_open_after.get()),
        }
        try:
            CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
            CONFIG_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                                   encoding="utf-8")
        except Exception:
            pass

    # ---------- вспомогательное ----------

    def _pick_folder(self):
        dialog = FolderPicker(self, self.var_folder.get() or str(DEFAULT_OUT_DIR))
        self.wait_window(dialog)
        if dialog.result:
            self.var_folder.set(dialog.result)
            self._update_folder_button()
            self._update_disk()

    def _open_player(self):
        if self.video_proc and self.video_proc.poll() is None:
            self.var_status.set("Сначала останови запись")
            return
        self._preview_stop()
        win = Player(self, Path(self.var_folder.get() or DEFAULT_OUT_DIR))
        self.wait_window(win)
        self._preview_start()

    def _open_folder(self):
        folder = Path(self.var_folder.get() or DEFAULT_OUT_DIR)
        folder.mkdir(parents=True, exist_ok=True)
        os.startfile(str(folder))

    def _update_disk(self):
        try:
            free = shutil.disk_usage(self.var_folder.get() or str(DEFAULT_OUT_DIR)).free / 2 ** 30
            self.var_disk.set(f"Свободно {free:.0f} ГБ в папке записей")
        except Exception:
            self.var_disk.set(self.var_folder.get())

    def _lock_settings(self, locked: bool):
        """На время записи настройки не трогаем — они к текущей записи уже не применятся."""
        state = "disabled" if locked else "readonly"
        for combo in self.combos:
            try:
                combo.configure(state=state)
            except Exception:
                pass
        for seg in self.segments:
            seg.set_state("disabled" if locked else "normal")
        for sw in self.switches:
            sw.set_state("disabled" if locked else "normal")
        for slider in self.sliders:
            slider.set_state("disabled" if locked else "normal")

    def _set_busy(self, busy: bool):
        self.record_button.set_state("disabled" if busy else "normal")
        self.stop_button.set_state("normal" if busy else "disabled")
        self.stop_button.bg = REC if busy else FIELD
        self.stop_button.hover = REC_HOVER if busy else BORDER
        self.stop_button.fg = "#ffffff" if busy else MUTED
        self.stop_button._draw()
        self._lock_settings(busy)

    # ---------- запись ----------

    def start(self):
        if self.video_proc and self.video_proc.poll() is None or self.counting_down:
            return
        countdown = int(self.var_countdown.get() or 0)
        if countdown > 0:
            self.counting_down = True
            self._countdown(countdown)
            return
        self._start_recording()

    def _countdown(self, seconds: int):
        if seconds <= 0:
            self.counting_down = False
            self._start_recording()
            return
        self.var_status.set(f"Старт через {seconds}…")
        self._set_state("Отсчёт")
        self.record_button.set_state("disabled")
        self.countdown_job = self.after(1000, lambda: self._countdown(seconds - 1))

    def _audio_specs(self):
        """Какие звуковые дорожки пишем: выбранный источник или микрофон + система."""
        chosen = self.audio_map.get(self.var_audio.get())
        specs = []
        if self.var_mix.get():
            loopback = next((s for _label, s in self.audio_sources if s and s[0] == "loop"),
                            None)
            mic = next((s for _label, s in self.audio_sources if s and s[0] == "mic"), None)
            for s in (loopback, mic):
                if s and s not in specs:
                    specs.append(s)
        if not specs and chosen:
            specs = [chosen]
        return specs

    def _quality(self):
        v = int(self.var_quality.get())
        return v, min(51, v + 2), min(51, v + 4)

    def _start_recording(self):
        self.counting_down = False
        self.record_button.set_state("normal")
        out_dir = Path(self.var_folder.get() or DEFAULT_OUT_DIR)
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
        except Exception as e:
            messagebox.showerror("Папка недоступна",
                                 f"Не удалось создать папку:\n{out_dir}\n\n{e}")
            return

        mon_idx = self._monitor_index()
        w, h = self.monitors[mon_idx][2], self.monitors[mon_idx][3]
        stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        ext = "mkv" if self.var_container.get() == "MKV" else "mp4"
        self.out_file = out_dir / f"Kadro_{stamp}.{ext}"
        self.tmp_video = out_dir / f"Kadro_{stamp}.video.{ext}"

        audio_specs = self._audio_specs()
        self.tmp_audio = [out_dir / f"{stamp}.a{i}.m4a" for i in range(len(audio_specs))]

        cmd = build_capture_cmd(
            mon_idx, (w, h), self.tmp_video,
            fps=int(self.var_fps.get().rstrip(" fps")),
            scale=SCALES[self.var_scale.get()],
            qp=self._quality(),
            codec=CODECS[self.var_codec.get()],
            cursor=self.var_cursor.get(),
        )
        self.ffmpeg_log = open(LOG_PATH, "w", encoding="utf-8", errors="replace")
        self.video_started = time.monotonic()
        try:
            self.video_proc = subprocess.Popen(cmd, stdin=subprocess.PIPE,
                                               stdout=subprocess.DEVNULL,
                                               stderr=self.ffmpeg_log,
                                               creationflags=CREATE_FLAGS)
        except Exception as e:
            self.ffmpeg_log.close()
            self.ffmpeg_log = None
            messagebox.showerror("Ошибка запуска", f"ffmpeg не запустился:\n{e}")
            return

        self.recorders = []
        for spec, path in zip(audio_specs, self.tmp_audio):
            try:
                rec = AudioRecorder(spec, path)
                rec.start()
                self.recorders.append(rec)
            except Exception:
                pass
        self.had_audio = bool(self.recorders)

        self.stopping = False
        self._preview_stop()
        self.started_at = time.time()
        self.var_time.set("00:00")
        self.var_status.set("Идёт запись")
        self._set_state("Запись")
        self._set_busy(True)
        self._draw_preview()
        self._save_config()

    def _stop_video(self):
        """Вежливо просим ffmpeg закрыть файл (q в stdin), а не убиваем процесс."""
        if not (self.video_proc and self.video_proc.poll() is None):
            return
        try:
            self.video_proc.stdin.write(b"q")
            self.video_proc.stdin.flush()
        except Exception:
            pass
        try:
            self.video_proc.wait(timeout=25)
        except subprocess.TimeoutExpired:
            self.video_proc.kill()
            self.video_proc.wait()

    def stop(self):
        if not (self.video_proc and self.video_proc.poll() is None) or self.stopping:
            return
        self.stopping = True
        self.var_status.set("Сохраняю запись…")
        self._set_state("Сохранение")
        self.update_idletasks()
        self._stop_video()

        # Собираем звук. offset — сколько звук отстал от видео по времени,
        # чтобы при склейке всё встало на свои места
        audios = []
        offset = 0.0
        for rec in self.recorders:
            if rec.started:
                offset = max(offset, rec.started - self.video_started)
        for rec in self.recorders:
            try:
                path = rec.stop()
                if path:
                    audios.append(path)
            except Exception:
                pass
        self.recorders = []

        if self.ffmpeg_log:
            self.ffmpeg_log.close()
            self.ffmpeg_log = None

        ok = False
        if audios:
            ok = mux_av(self.tmp_video, audios, self.out_file, offset)
        if not ok:
            # Звука не было или склейка не вышла — оставляем как есть
            try:
                if self.tmp_video and self.tmp_video.exists():
                    os.replace(self.tmp_video, self.out_file)
                    ok = self.out_file.exists() and self.out_file.stat().st_size > 0
            except Exception:
                ok = False
        for tmp in [self.tmp_video] + list(self.tmp_audio):
            try:
                if tmp and Path(tmp).exists():
                    Path(tmp).unlink()
            except Exception:
                pass
        self.stopping = False
        self.video_proc = None
        self._finish(ok)

    def _finish(self, ok=None):
        self._set_state("Готов")
        self._set_busy(False)
        if self.ffmpeg_log:
            self.ffmpeg_log.close()
            self.ffmpeg_log = None
        if ok is None:
            ok = bool(self.out_file and self.out_file.exists()
                      and self.out_file.stat().st_size > 0)
        if ok:
            mb = self.out_file.stat().st_size / 1048576
            self.pending_status = f"Сохранено: {self.out_file.name} · {mb:.1f} МБ"
            if self.had_audio:
                threading.Thread(target=self._warn_quiet_audio,
                                 args=(self.out_file,), daemon=True).start()
            if self.var_open_after.get():
                try:
                    os.startfile(str(self.out_file))
                except Exception:
                    pass
        else:
            err = ""
            try:
                err = LOG_PATH.read_text(encoding="utf-8", errors="replace").strip()[-1200:]
            except Exception:
                pass
            self.var_status.set("Запись не удалась")
            messagebox.showerror("Запись не удалась",
                                 "ffmpeg завершился с ошибкой.\n\n" + (err or "Подробностей нет."))
        self._draw_preview()
        self._update_disk()
        self.after(300, self._preview_start)

    def _warn_quiet_audio(self, path):
        level = audio_level(path)
        if level is not None and level < -50:
            self.pending_status = f"{path.name} · звук почти тишина — проверь источник"

    def _tick(self):
        if self.pending_status:
            self.var_status.set(self.pending_status)
            self.pending_status = None
        running = self.video_proc and self.video_proc.poll() is None
        if running:
            seconds = int(time.time() - self.started_at)
            self.var_time.set(f"{seconds // 60:02d}:{seconds % 60:02d}")
            limit = self._autostop_seconds()
            if limit and seconds >= limit:
                self.stop()
        elif self.started_at and self.video_proc is not None and not self.stopping:
            self._finish()
        self.tick_count += 1
        if self.tick_count % 8 == 0:
            self._update_disk()
        self.after(500, self._tick)

    def _autostop_seconds(self) -> int:
        m = re.match(r"(\d+)", self.var_autostop.get() or "")
        return int(m.group(1)) * 60 if m else 0

    def _on_close(self):
        if self.countdown_job:
            try:
                self.after_cancel(self.countdown_job)
            except Exception:
                pass
        if self.video_proc and self.video_proc.poll() is None:
            self._stop_video()
        self._preview_stop()
        for rec in self.recorders:
            try:
                rec.stop()
            except Exception:
                pass
        self._save_config()
        self.destroy()


def run():
    App().mainloop()