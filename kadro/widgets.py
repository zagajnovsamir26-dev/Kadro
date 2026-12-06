"""Контролы в духе macOS: кнопки, тумблеры, слайдеры.

В Tk по умолчанию всё выглядит настолько старо, что проще нарисовать
элементы на Canvas руками — так и сделано.
"""

import tkinter as tk
from tkinter import ttk

from .config import (
    ACCENT, ACTIVE_SEG, BG, BORDER, CARD, FIELD, MUTED, SEG_BG, TEXT, UI_FONT,
)


def rounded_rect(canvas, x1, y1, x2, y2, radius, **kwargs):
    """Скруглённый прямоугольник на канвасе (через сглаженный полигон)."""
    radius = min(radius, (x2 - x1) / 2, (y2 - y1) / 2)
    pts = [
        x1 + radius, y1, x1 + radius, y1, x2 - radius, y1, x2 - radius, y1,
        x2, y1, x2, y1 + radius, x2, y1 + radius, x2, y2 - radius, x2, y2 - radius,
        x2, y2, x2 - radius, y2, x2 - radius, y2, x1 + radius, y2, x1 + radius, y2,
        x1, y2, x1, y2 - radius, x1, y2 - radius, x1, y1 + radius, x1, y1 + radius,
        x1, y1,
    ]
    return canvas.create_polygon(pts, smooth=True, **kwargs)


def _shade(hex_color: str, k: float = 0.92) -> str:
    """Чуть затемнить цвет — для эффекта нажатия."""
    try:
        return "#%02x%02x%02x" % tuple(
            int(int(hex_color[i:i + 2], 16) * k) for i in (1, 3, 5)
        )
    except Exception:
        return hex_color


class Button(tk.Canvas):
    """Кнопка-пилюля. Реагирует сразу на нажатие (не на отпускание)."""

    def __init__(self, master, text="", command=None, *, parent_bg=BG, bg=FIELD, fg=TEXT,
                 hover=BORDER, disabled_bg=FIELD, disabled_fg=MUTED, radius=12, height=38,
                 width=None, font=(UI_FONT, 12), dot=None):
        super().__init__(master, height=height, bg=parent_bg, highlightthickness=0, bd=0,
                         cursor="hand2")
        if width:
            self.configure(width=width)
        self.text = text
        self.command = command
        self.bg, self.fg, self.hover = bg, fg, hover
        self.disabled_bg, self.disabled_fg = disabled_bg, disabled_fg
        self.radius, self.font, self.dot = radius, font, dot
        self._enabled, self._over, self._pressed = True, False, False
        self.bind("<Configure>", lambda e: self._draw())
        self.bind("<Enter>", self._enter)
        self.bind("<Leave>", self._leave)
        self.bind("<ButtonPress-1>", self._press)
        self.bind("<ButtonRelease-1>", self._click)

    def _fill(self):
        if not self._enabled:
            return self.disabled_bg
        base = self.hover if self._over else self.bg
        return _shade(base) if self._pressed else base

    def _draw(self):
        self.delete("all")
        w, h = self.winfo_width(), self.winfo_height()
        if w < 2 or h < 2:
            return
        rounded_rect(self, 0, 1, w, h, self.radius, fill=self._fill(), outline="")
        t = self.create_text(w / 2, h / 2, text=self.text, anchor="center", font=self.font,
                             fill=self.fg if self._enabled else self.disabled_fg)
        if self.dot and self._enabled:
            b = self.bbox(t)
            if b:
                self.create_oval(b[0] - 17, h / 2 - 3, b[0] - 11, h / 2 + 3,
                                 fill=self.dot, outline="")

    def _enter(self, _=None):
        self._over = True
        self._draw()

    def _leave(self, _=None):
        self._over = False
        self._pressed = False
        self._draw()

    def _press(self, _=None):
        if self._enabled:
            self._pressed = True
            self._draw()

    def _click(self, _=None):
        fired = self._enabled and self._pressed
        self._pressed = False
        self._draw()
        if fired and self.command:
            self.command()

    def set_state(self, state):
        self._enabled = state == "normal"
        self.configure(cursor="hand2" if self._enabled else "arrow")
        self._draw()

    def set_text(self, text):
        self.text = text
        self._draw()


class Card(tk.Canvas):
    """Белая панель со скруглением и тонкой обводкой."""

    def __init__(self, master, bg=CARD, radius=18, pad=14, height=None, width=None):
        super().__init__(master, bg=BG, highlightthickness=0, bd=0)
        if height:
            self.configure(height=height)
        if width:
            self.configure(width=width)
        self.radius, self.fill, self.pad = radius, bg, pad
        self.inner = tk.Frame(self, bg=bg)
        self._win = self.create_window(pad, pad, anchor="nw", window=self.inner)
        self.bind("<Configure>", self._resize)

    def _resize(self, _=None):
        w, h = self.winfo_width(), self.winfo_height()
        self.delete("shape")
        rounded_rect(self, 0, 0, w - 1, h - 1, self.radius, fill=self.fill, outline=BORDER,
                     tags="shape")
        self.tag_lower("shape")
        self.itemconfigure(self._win, width=max(1, w - 2 * self.pad),
                           height=max(1, h - 2 * self.pad))
        self.coords(self._win, self.pad, self.pad)


class Switch(tk.Canvas):
    """Тумблер вкл/выкл с анимацией ползунка."""

    def __init__(self, master, variable, command=None, *, parent_bg=CARD,
                 width=52, height=30):
        super().__init__(master, width=width, height=height, bg=parent_bg,
                         highlightthickness=0, bd=0, cursor="hand2")
        self.var, self.command = variable, command
        self.w, self.h = width, height
        self._pos = 1.0 if variable.get() else 0.0
        self._enabled = True
        self._anim = None
        self.bind("<Button-1>", self._toggle)
        self.bind("<Configure>", lambda e: self._draw())
        variable.trace_add("write", lambda *a: self._animate(1.0 if variable.get() else 0.0))

    def _draw(self):
        self.delete("all")
        w, h = self.winfo_width() or self.w, self.winfo_height() or self.h
        if w < 4 or h < 4:
            return
        off, on = (0x53, 0x54, 0x5C), (0xFF, 0x7A, 0x18)
        k = max(0.0, min(1.0, self._pos))
        color = "#%02x%02x%02x" % tuple(int(off[i] + (on[i] - off[i]) * k) for i in range(3))

        # Настоящая пилюля: два полукруга + прямоугольник между ними
        rad = h / 2
        self.create_oval(0, 0, 2 * rad, h, fill=color, outline="")
        self.create_oval(w - 2 * rad, 0, w, h, fill=color, outline="")
        self.create_rectangle(rad, 0, w - rad, h, fill=color, outline="")

        # Ползунок с лёгкой «тенью» снизу
        r = rad - 3
        cx = rad + (w - 2 * rad) * k
        cy = h / 2
        self.create_oval(cx - r, cy - r + 1, cx + r, cy + r + 1, fill="#3a3b44", outline="")
        self.create_oval(cx - r, cy - r, cx + r, cy + r, fill="#ffffff", outline="")

    def _toggle(self, _=None):
        if not self._enabled:
            return
        self.var.set(not self.var.get())
        if self.command:
            self.command()

    def _animate(self, target):
        if self._anim:
            try:
                self.after_cancel(self._anim)
            except Exception:
                pass
            self._anim = None

        def step():
            self._pos += (target - self._pos) * 0.35
            if abs(target - self._pos) < 0.01:
                self._pos = target
                self._anim = None
            else:
                self._anim = self.after(16, step)
            self._draw()

        step()

    def set_state(self, state):
        self._enabled = state == "normal"
        self.configure(cursor="hand2" if self._enabled else "arrow")


class Slider(tk.Canvas):
    """Канвас-слайдер. Перетаскивание идёт один к одному, без дёрганий."""

    def __init__(self, master, variable, from_=16, to=34, command=None, *,
                 parent_bg=CARD, width=260, height=28):
        super().__init__(master, width=width, height=height, bg=parent_bg,
                         highlightthickness=0, bd=0, cursor="hand2")
        self.var, self.lo, self.hi, self.command = variable, from_, to, command
        self._locked = False
        self.bind("<Button-1>", self._move)
        self.bind("<B1-Motion>", self._move)
        self.bind("<Configure>", lambda e: self._draw())
        variable.trace_add("write", lambda *a: self._draw())

    def set_state(self, state):
        self._locked = state == "disabled"
        self.configure(cursor="arrow" if self._locked else "hand2")

    def _frac(self):
        try:
            val = float(self.var.get())
        except Exception:
            val = self.lo
        return max(0.0, min(1.0, (val - self.lo) / max(1.0, self.hi - self.lo)))

    def _move(self, e):
        if self._locked:
            return
        w = max(1, self.winfo_width())
        pad = 10
        frac = max(0.0, min(1.0, (e.x - pad) / max(1, w - 2 * pad)))
        val = int(round(self.lo + frac * (self.hi - self.lo)))
        if val != self.var.get():
            self.var.set(val)
            if self.command:
                self.command(val)
        self._draw()

    def _draw(self):
        self.delete("all")
        w = self.winfo_width() or int(self["width"])
        h = self.winfo_height() or int(self["height"])
        pad = 10
        y = h / 2
        rounded_rect(self, pad, y - 2, w - pad, y + 2, 2, fill=BORDER, outline="")
        x = pad + (w - 2 * pad) * self._frac()
        if x > pad + 2:
            rounded_rect(self, pad, y - 2, x, y + 2, 2, fill=ACCENT, outline="")
        self.create_oval(x - 8, y - 8, x + 8, y + 8, fill="#2b2c33", outline="#3a3b44")
        self.create_oval(x - 5, y - 5, x + 5, y + 5, fill=ACCENT, outline="")


class ScrollArea(tk.Frame):
    """Область с вертикальной прокруткой и тонким ползунком."""

    def __init__(self, master, bg=CARD):
        super().__init__(master, bg=bg)
        self.canvas = tk.Canvas(self, bg=bg, highlightthickness=0, bd=0)
        self.bar = tk.Canvas(self, bg=bg, width=8, highlightthickness=0, bd=0)
        self.grid_rowconfigure(0, weight=1)
        self.grid_columnconfigure(0, weight=1)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.bar.grid(row=0, column=1, sticky="ns")

        self.inner = tk.Frame(self.canvas, bg=bg)
        self._win = self.canvas.create_window(0, 0, anchor="nw", window=self.inner,
                                              tags="inner")
        self.canvas.configure(yscrollcommand=self._sync)
        self.canvas.bind("<Configure>", self._on_canvas)
        self.inner.bind("<Configure>", self._on_content)
        self.canvas.bind("<Enter>", lambda e: self.canvas.bind_all("<MouseWheel>", self._wheel))
        self.canvas.bind("<Leave>", lambda e: self.canvas.unbind_all("<MouseWheel>"))
        self.bar.bind("<Configure>", lambda e: self._draw_bar())
        self.bar.bind("<Button-1>", self._bar_jump)
        self.bar.bind("<B1-Motion>", self._bar_jump)

    def _wheel(self, e):
        self.canvas.yview_scroll(int(-e.delta / 120), "units")

    def _on_content(self, _=None):
        self.canvas.configure(scrollregion=(0, 0, self.inner.winfo_reqwidth(),
                                            self.inner.winfo_reqheight()))
        self._draw_bar()

    def _on_canvas(self, _=None):
        self.canvas.itemconfigure("inner", width=self.canvas.winfo_width())
        self.bar.configure(height=max(20, self.canvas.winfo_height()))
        self._draw_bar()

    def _sync(self, _lo, _hi):
        self._draw_bar()

    def _draw_bar(self):
        self.bar.delete("all")
        h = self.bar.winfo_height()
        if h < 20:
            return
        lo, hi = self.canvas.yview()
        if hi - lo > 0.995:
            return
        top = lo * h
        bot = max(top + 24, hi * h)
        rounded_rect(self.bar, 2, top, 8, bot, 3, fill="#4a4b55", outline="")

    def _bar_jump(self, e):
        h = max(1, self.bar.winfo_height())
        self.canvas.yview_moveto(max(0.0, min(1.0, e.y / h)))


class Segmented(tk.Canvas):
    """Сегментный контрол — как на iOS: выбранный пункт белой пилюлей."""

    def __init__(self, master, options, variable, command=None, *, parent_bg=CARD,
                 height=34):
        super().__init__(master, height=height, bg=parent_bg, highlightthickness=0, bd=0,
                         cursor="hand2")
        self.variable, self.command = variable, command
        self.options = list(options)
        self._enabled = True
        self.bind("<Configure>", lambda e: self._draw())
        self.bind("<Button-1>", self._click)
        self.variable.trace_add("write", lambda *a: self._draw())

    def _draw(self):
        self.delete("all")
        w, h = self.winfo_width(), self.winfo_height()
        if w < 10 or h < 10:
            return
        rounded_rect(self, 0, 0, w, h, h / 2, fill=SEG_BG, outline="")
        n = max(1, len(self.options))
        cw = w / n
        cur = self.variable.get()
        idx = self.options.index(cur) if cur in self.options else 0
        x0 = idx * cw
        rounded_rect(self, x0 + 2, 2, x0 + cw - 2, h - 2, (h - 4) / 2, fill=ACTIVE_SEG,
                     outline=BORDER)
        for i, name in enumerate(self.options):
            fg = TEXT if i == idx else MUTED
            if not self._enabled:
                fg = "#5a5b64"
            self.create_text(i * cw + cw / 2, h / 2, text=name, fill=fg, font=(UI_FONT, 11),
                             anchor="center")

    def _click(self, e):
        if not self._enabled:
            return
        n = max(1, len(self.options))
        cw = self.winfo_width() / n
        i = min(n - 1, max(0, int(e.x / max(1, cw))))
        name = self.options[i]
        if name != self.variable.get():
            self.variable.set(name)
            if self.command:
                self.command()
        self._draw()

    def set_state(self, state):
        self._enabled = state != "disabled"
        self.configure(cursor="hand2" if self._enabled else "arrow")
        self._draw()


def style_combobox(root):
    """Единый стиль для всех ttk.Combobox в приложении."""
    st = ttk.Style(root)
    try:
        st.theme_use("clam")
    except Exception:
        pass
    st.configure("Flat.TCombobox", fieldbackground=FIELD, background=FIELD,
                 foreground=TEXT, arrowcolor=MUTED, bordercolor="fieldbackground",
                 lightcolor=FIELD, darkcolor=FIELD, selectbackground=FIELD,
                 selectforeground=TEXT, padding=7, relief="flat", arrowsize=12,
                 font=(UI_FONT, 11))
    st.map("Flat.TCombobox",
           fieldbackground=[("readonly", FIELD), ("disabled", "#232429")],
           background=[("readonly", FIELD), ("active", FIELD), ("pressed", FIELD)],
           foreground=[("disabled", "#6a6b74")],
           arrowcolor=[("disabled", "#5a5b64")],
           bordercolor=[("focus", ACCENT), ("!focus", "fieldbackground")])
    for opt, val in (("background", FIELD), ("foreground", TEXT),
                     ("selectBackground", "#3a3b44"), ("selectForeground", TEXT),
                     ("borderwidth", 0), ("relief", "flat"), ("highlightthickness", 0),
                     ("font", f"{{{UI_FONT}}} 11")):
        root.option_add(f"*TCombobox*Listbox.{opt}", val)