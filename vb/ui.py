"""ValheimBench desktop UI (tkinter, stdlib only) — Cubi-style card library + server workspace."""

from __future__ import annotations

import math
import os
import queue
import re
import shutil
import socket
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from . import APP_NAME, APP_VERSION, store
from .server import (
    Manager,
    SCRIPT_NAME,
    SERVER_EXE,
    read_start_script,
    render_start_script,
    start_script_path,
    write_start_script,
)

# ------------------------------------------------------------ design tokens (Cubi 2.0.2 palette)
GROUND = "#0a0e0d"
PANEL = "#111715"
RAISED = "#1b2320"
LINE = "#242f2b"
INK = "#ecf3f0"
INK_DIM = "#aabab3"
INK_FAINT = "#7c8e87"
DIM = "#5f6e69"
GRASS = "#10b981"
MINT = "#6ee7b7"
DEEP = "#047857"
GOLD = "#f5be46"
REDSTONE = "#f46060"
DIAMOND = "#60c8fa"
ACCENT_TEXT = "#34d399"
ZINC_400 = "#a1a1aa"
RED_HOVER = "#ef4444"
RED_SOFT = "#f87171"

# legacy names kept as aliases so older callers/tests keep working
BG = GROUND
CARD = PANEL
CARD_HI = RAISED
BORDER = LINE
TEXT = INK
MUTED = INK_FAINT
ACCENT = GRASS
ACCENT_HOVER = MINT
ACCENT_DARK = GROUND
BLUE = DIAMOND
GREEN = ACCENT_TEXT
RED = RED_SOFT
YELLOW = GOLD

PILL_LOOK = {
    "running": ("Online", GRASS, 0.10, 0.30, ACCENT_TEXT),
    "starting": ("Starting", GOLD, 0.10, 0.30, GOLD),
    "stopping": ("Stopping", GOLD, 0.10, 0.30, GOLD),
    "installing": ("Setting up", DIAMOND, 0.10, 0.30, DIAMOND),
    "crashed": ("Crashed", REDSTONE, 0.10, 0.30, RED_SOFT),
    "stopped": ("Offline", "#ffffff", 0.05, 0.10, INK_FAINT),
}

STREAM_COLORS = {
    "out": "#d7e2dd", "err": "#ff8a80", "sys": "#8ab4f8", "cmd": "#d2a8ff",
    "steam": "#e3b341", "fix": "#4ce3b6", "playit": "#79c0ff",
}

HISTORY_RE = re.compile(r"^\[(\d\d:\d\d:\d\d)\] \[(\w+)\] (.*)$")

VIEW_BREAKS = ((768, 1), (1280, 2), (1536, 3))
LIVE_STATUSES = ("starting", "running", "stopping")
TAB_TITLES = {
    "dashboard": "Dashboard",
    "console": "Console",
    "script": "Start script",
    "backups": "Backups",
    "settings": "Settings",
}
TAB_NAV = (
    ("dashboard", "Dashboard", "dashboard"),
    ("console", "Console", "console"),
    ("script", "Start script", "script"),
    ("backups", "Backups", "backups"),
    ("settings", "Settings", "settings"),
)

# ------------------------------------------------------------ fonts (families resolved in App._init_fonts)
_SANS = "Segoe UI"
_BRAND = "Segoe UI"
_OUTFIT = "Segoe UI"
_MONO = "Consolas"

FONT = (_SANS, 10)
FONT_BODY = (_SANS, 10)
FONT_SM = (_SANS, 9)
FONT_XS = (_SANS, 8)
FONT_MICRO = (_SANS, 8, "bold")
FONT_SECTION = (_SANS, 8, "bold")
FONT_TILE_LBL = (_SANS, 7, "bold")
FONT_BOLD = (_SANS, 10, "bold")
FONT_SM_BOLD = (_SANS, 9, "bold")
FONT_CARD = (_SANS, 11, "bold")
FONT_H2 = (_SANS, 12, "bold")
FONT_H1 = (_SANS, 17, "bold")
FONT_NAV = (_SANS, 11)
FONT_MONO = (_MONO, 10)
FONT_MONO_BOLD = (_MONO, 10, "bold")
FONT_ADDR = (_MONO, 16, "bold")
FONT_BRAND = (_BRAND, 15, "bold")
FONT_TILE_NUM = (_OUTFIT, 18, "bold")
FONT_MINECRAFT = (_OUTFIT, 10, "bold")
FONT_LOGO = (_SANS, 15, "bold")
FONT_EMPTY_TITLE = (_OUTFIT, 16, "bold")


# ------------------------------------------------------------ small shared helpers
def _hex_rgb(color: str) -> tuple[int, int, int]:
    c = str(color).lstrip("#")
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)


def mix(color: str, base: str, alpha: float) -> str:
    """Blend `color` over `base` (Tk has no alpha channels)."""
    alpha = max(0.0, min(1.0, float(alpha)))
    cr, cg, cb = _hex_rgb(color)
    br, bg, bb = _hex_rgb(base)
    r = round(cr * alpha + br * (1.0 - alpha))
    g = round(cg * alpha + bg * (1.0 - alpha))
    b = round(cb * alpha + bb * (1.0 - alpha))
    return f"#{r:02x}{g:02x}{b:02x}"


_mix = mix

FIELD = mix("#000000", PANEL, 0.30)
SEARCH_BG = mix("#000000", GROUND, 0.30)
DETAIL_SIDE_BG = mix(PANEL, GROUND, 0.70)
SIDE_LINE = mix("#ffffff", GROUND, 0.10)
NAV_ACTIVE_BG = mix("#ffffff", GROUND, 0.10)
NAV_HOVER_BG = mix("#ffffff", GROUND, 0.05)
CARD_BORDER = mix("#ffffff", GROUND, 0.07)
WHITE_05 = mix("#ffffff", GROUND, 0.05)
WHITE_10 = mix("#ffffff", GROUND, 0.10)

TOAST_LOOK = {
    "ok": (mix(GRASS, PANEL, 0.20), "#a7f3d6"),
    "error": (mix(REDSTONE, PANEL, 0.20), "#ffb3ad"),
    "warn": (mix(GOLD, PANEL, 0.18), "#ffd98a"),
    "info": (mix(DIAMOND, PANEL, 0.14), "#cfe3ff"),
}


def track(text: str) -> str:
    """Simulate wide letter-spacing: single spaces between letters, wider between words."""
    words = str(text).upper().split()
    return "   ".join(" ".join(w) for w in words)


def lan_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.settimeout(0.2)
            s.connect(("10.255.255.255", 1))
            ip = s.getsockname()[0]
        finally:
            s.close()
        if ip and not ip.startswith("127."):
            return ip
    except OSError:
        pass
    try:
        ip = socket.gethostbyname(socket.gethostname())
        return ip or "127.0.0.1"
    except OSError:
        return "127.0.0.1"


def human_size(n: int) -> str:
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024.0
    return f"{n:.1f} GB"


def fmt_uptime(seconds: float) -> str:
    seconds = max(0, int(seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h:d}:{m:02d}:{s:02d}"


def fmt_when(ms: int) -> str:
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ms / 1000.0))
    except (OverflowError, OSError, ValueError):
        return "?"


def logo_metrics(size: float) -> float:
    """Shield half-height so the mark sits nicely inside a square tile of `size`."""
    return size * 0.34


def draw_logo(cv: tk.Canvas, cx: float, cy: float, s: float) -> None:
    """Original ValheimBench mark: emerald rune-shield with a carved V."""
    def pt(x: float, y: float) -> tuple[float, float]:
        return (cx + x * s, cy + y * s)

    shield = [pt(0, -1.0), pt(0.84, -0.76), pt(0.84, -0.06), pt(0.56, 0.56),
              pt(0, 1.0), pt(-0.56, 0.56), pt(-0.84, -0.06), pt(-0.84, -0.76)]
    cv.create_polygon(*[c for p in shield for c in p], fill=GRASS, outline=MINT,
                      width=max(1.0, s * 0.05), joinstyle=tk.ROUND)
    inner = [pt(0, -0.78), pt(0.66, -0.6), pt(0.66, -0.08), pt(0.43, 0.42),
             pt(0, 0.76), pt(-0.43, 0.42), pt(-0.66, -0.08), pt(-0.66, -0.6)]
    cv.create_polygon(*[c for p in inner for c in p], fill="", outline="#8ef5d8",
                      width=max(1.0, s * 0.055), joinstyle=tk.ROUND)
    # carved "V" rune
    lw = max(1.6, s * 0.19)
    cv.create_line(*pt(-0.36, -0.3), *pt(0, 0.3), *pt(0.36, -0.3), fill="#05130e",
                   width=lw, capstyle=tk.ROUND, joinstyle=tk.ROUND)
    cv.create_line(*pt(0, 0.3), *pt(0, 0.52), fill="#05130e", width=max(1.2, lw * 0.62),
                   capstyle=tk.ROUND)
    cv.create_line(*pt(-0.6, -0.62), *pt(0, -0.8), fill="#9bf7de", width=max(1.0, s * 0.05),
                   capstyle=tk.ROUND)


def draw_icon(cv: tk.Canvas, kind: str, x: float, y: float, color: str,
              size: float = 16.0, width: float = 1.5) -> None:
    """Draw a 16-grid stroke icon at (x, y) scaled to `size` pixels."""
    k = float(size) / 16.0
    lw = max(1.0, width * k)

    def px(a):
        return x + a * k

    def py(b):
        return y + b * k

    def ln(pts, w=None):
        coords = []
        for a, b in pts:
            coords.extend((px(a), py(b)))
        cv.create_line(*coords, fill=color, width=w or lw, capstyle=tk.ROUND, joinstyle=tk.ROUND)

    def poly(pts, fill="", outline=None, w=None, smooth=False):
        coords = []
        for a, b in pts:
            coords.extend((px(a), py(b)))
        cv.create_polygon(*coords, fill=fill, outline=outline if outline is not None else color,
                          width=w or lw, joinstyle=tk.ROUND, smooth=smooth)

    def rrect(x0, y0, x1, y1, r, fill="", outline=None):
        r = min(r, (x1 - x0) / 2.0, (y1 - y0) / 2.0)
        pts = [(x0 + r, y0), (x1 - r, y0), (x1, y0), (x1, y0 + r), (x1, y1 - r), (x1, y1),
               (x1 - r, y1), (x0 + r, y1), (x0, y1), (x0, y1 - r), (x0, y0 + r), (x0, y0)]
        coords = []
        for a, b in pts:
            coords.extend((px(a), py(b)))
        cv.create_polygon(*coords, fill=fill, outline=(outline if outline is not None else (color if not fill else "")),
                          width=lw, smooth=True, joinstyle=tk.ROUND, splinesteps=6)

    if kind == "grid":
        s = 5.2
        for ox, oy in ((2.0, 2.0), (8.8, 2.0), (2.0, 8.8), (8.8, 8.8)):
            cv.create_rectangle(px(ox), py(oy), px(ox + s), py(oy + s), outline=color, width=lw)
    elif kind == "list":
        for yy in (4.0, 8.0, 12.0):
            cv.create_oval(px(2.0), py(yy - 1.1), px(4.2), py(yy + 1.1), fill=color, outline="")
            ln([(6.2, yy), (14.0, yy)])
    elif kind == "server":
        rrect(2.2, 2.2, 13.8, 7.4, 1.6, outline=color)
        rrect(2.2, 8.6, 13.8, 13.8, 1.6, outline=color)
        cv.create_oval(px(4.4), py(4.2), px(6.0), py(5.8), fill=color, outline="")
        cv.create_oval(px(4.4), py(10.6), px(6.0), py(12.2), fill=color, outline="")
    elif kind == "pulse":
        ln([(1.6, 8.6), (4.6, 8.6), (6.2, 4.4), (8.8, 12.4), (10.6, 8.6), (14.4, 8.6)],
           w=max(1.2, lw * 1.05))
    elif kind == "offline":
        cv.create_oval(px(2.2), py(2.2), px(13.8), py(13.8), outline=color, width=lw)
        ln([(3.8, 3.8), (12.2, 12.2)])
    elif kind == "settings":
        cv.create_oval(px(5.3), py(5.3), px(10.7), py(10.7), outline=color, width=lw)
        cv.create_oval(px(6.8), py(6.8), px(9.2), py(9.2), fill=color, outline="")
        for i in range(8):
            ang = math.radians(i * 45)
            ca, sa = math.cos(ang), math.sin(ang)
            ln([(8 + 5.6 * ca, 8 + 5.6 * sa), (8 + 7.6 * ca, 8 + 7.6 * sa)],
               w=max(1.5, lw * 1.5))
    elif kind == "plus":
        ln([(8, 3.0), (8, 13.0)], w=max(1.5, lw * 1.15))
        ln([(3.0, 8), (13.0, 8)], w=max(1.5, lw * 1.15))
    elif kind == "search":
        cv.create_oval(px(2.0), py(2.0), px(10.6), py(10.6), outline=color, width=lw)
        ln([(9.5, 9.5), (14.0, 14.0)], w=max(1.4, lw * 1.1))
    elif kind == "x":
        ln([(4.0, 4.0), (12.0, 12.0)])
        ln([(12.0, 4.0), (4.0, 12.0)])
    elif kind == "trash":
        ln([(2.4, 4.4), (13.6, 4.4)])
        ln([(6.0, 4.2), (6.0, 2.6), (10.0, 2.6), (10.0, 4.2)])
        ln([(3.8, 4.6), (4.6, 13.4), (11.4, 13.4), (12.2, 4.6)])
        ln([(6.6, 7.0), (6.6, 11.2)])
        ln([(9.4, 7.0), (9.4, 11.2)])
    elif kind == "play":
        poly([(4.6, 2.8), (12.8, 8.0), (4.6, 13.2)], fill=color, w=max(1.0, lw * 0.6))
    elif kind == "stop":
        cv.create_rectangle(px(3.4), py(3.4), px(12.6), py(12.6), fill=color, outline=color,
                            width=max(1.0, lw * 0.6))
    elif kind == "restart":
        cv.create_arc(px(2.6), py(2.8), px(13.4), py(13.6), start=40, extent=-280,
                      style="arc", outline=color, width=lw)
        ln([(10.2, 1.8), (11.6, 4.8), (8.4, 5.4)])
    elif kind == "power":
        cv.create_arc(px(2.2), py(3.0), px(13.8), py(14.6), start=300, extent=-240,
                      style="arc", outline=color, width=lw)
        ln([(8, 1.8), (8, 7.6)], w=max(1.5, lw * 1.1))
    elif kind == "back":
        ln([(13.2, 8.0), (3.4, 8.0)])
        ln([(7.4, 4.0), (3.4, 8.0), (7.4, 12.0)])
    elif kind == "dashboard":
        cv.create_rectangle(px(2.0), py(2.0), px(7.0), py(9.2), outline=color, width=lw)
        cv.create_rectangle(px(9.0), py(2.0), px(14.0), py(6.0), outline=color, width=lw)
        cv.create_rectangle(px(9.0), py(8.0), px(14.0), py(14.0), outline=color, width=lw)
        cv.create_rectangle(px(2.0), py(11.2), px(7.0), py(14.0), outline=color, width=lw)
    elif kind == "console":
        rrect(1.6, 2.4, 14.4, 13.6, 1.8, outline=color)
        ln([(4.4, 5.6), (6.8, 8.0), (4.4, 10.4)])
        ln([(8.2, 10.8), (11.6, 10.8)])
    elif kind == "script":
        poly([(3.4, 1.8), (9.0, 1.8), (12.6, 5.4), (12.6, 14.2), (3.4, 14.2)], outline=color, fill="")
        ln([(9.0, 1.8), (9.0, 5.4), (12.6, 5.4)])
        ln([(5.6, 8.2), (10.4, 8.2)])
        ln([(5.6, 11.0), (9.2, 11.0)])
    elif kind in ("backups", "clock"):
        cv.create_oval(px(1.8), py(1.8), px(14.2), py(14.2), outline=color, width=lw)
        ln([(8, 4.4), (8, 8.0), (10.6, 9.6)])
    elif kind == "folder":
        ln([(1.8, 4.0), (6.0, 4.0), (7.6, 5.8), (14.2, 5.8), (14.2, 12.8), (1.8, 12.8), (1.8, 4.0)])
    elif kind == "copy":
        cv.create_rectangle(px(5.4), py(5.4), px(13.8), py(13.8), outline=color, width=lw)
        ln([(3.2, 10.6), (2.2, 10.6), (2.2, 2.2), (10.6, 2.2), (10.6, 3.2)])
    elif kind == "check":
        ln([(3.2, 8.4), (6.6, 11.6), (12.8, 4.6)], w=max(1.6, lw * 1.15))
    elif kind == "clock":
        cv.create_oval(px(1.8), py(1.8), px(14.2), py(14.2), outline=color, width=lw)
        ln([(8, 4.4), (8, 8.0), (10.6, 9.6)])
    else:
        cv.create_oval(px(3), py(3), px(13), py(13), outline=color, width=lw)


# ------------------------------------------------------------ reusable widgets
class ScrollArea(tk.Frame):
    """Vertical scroll container: Canvas + inner `body` Frame + slim dark scrollbar.

    Children go inside `sa.body`. Content shorter than the viewport is stretched to
    viewport height (so `place(relx=.5, rely=.5)` centering works); taller content scrolls.
    """

    def __init__(self, parent, bg: str = GROUND, fill_height: bool = True):
        super().__init__(parent, bg=bg, highlightthickness=0, bd=0)
        self.bg = bg
        self.fill_height = fill_height
        self.grid_rowconfigure(0, weight=1)
        self.grid_columnconfigure(0, weight=1)
        self.canvas = tk.Canvas(self, bg=bg, highlightthickness=0, bd=0, yscrollincrement=24,
                                takefocus=0)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.sb = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview,
                                style="Dark.Vertical.TScrollbar")
        self.sb.grid(row=0, column=1, sticky="ns")
        self.sb.grid_remove()
        self.body = tk.Frame(self.canvas, bg=bg)
        self._win = self.canvas.create_window((0, 0), window=self.body, anchor="nw")
        self.canvas.configure(yscrollcommand=self._on_scroll)
        self.body.bind("<Configure>", self._on_body, add="+")
        self.canvas.bind("<Configure>", self._on_canvas, add="+")
        self._overflow = False
        self._sb_visible = False

    def _on_scroll(self, first, last) -> None:
        self.sb.set(first, last)
        try:
            over = float(first) > 0.0005 or float(last) < 0.9995
        except (TypeError, ValueError):
            over = False
        self._overflow = over
        if over and not self._sb_visible:
            self.sb.grid()
            self._sb_visible = True
        elif not over and self._sb_visible:
            self.sb.grid_remove()
            self._sb_visible = False
            self.canvas.yview_moveto(0.0)

    def _sync(self) -> None:
        try:
            cw = self.canvas.winfo_width()
            ch = self.canvas.winfo_height()
        except tk.TclError:
            return
        if cw <= 1:
            return
        try:
            self.canvas.itemconfigure(self._win, width=cw)
            req = self.body.winfo_reqheight()
            h = max(req, ch) if self.fill_height else req
            self.canvas.itemconfigure(self._win, height=h)
            self.canvas.configure(scrollregion=(0, 0, cw, h))
        except tk.TclError:
            pass

    def _on_body(self, _event=None) -> None:
        self._sync()

    def _on_canvas(self, _event=None) -> None:
        self._sync()

    def scroll_units(self, units: int) -> None:
        if not self._overflow:
            return
        try:
            self.canvas.yview_scroll(int(units), "units")
        except tk.TclError:
            pass

    def scroll_to_top(self) -> None:
        try:
            self.canvas.yview_moveto(0.0)
        except tk.TclError:
            pass

    def refresh(self) -> None:
        try:
            self.body.update_idletasks()
        except tk.TclError:
            pass
        self._sync()


class FlatButton(tk.Frame):
    """Flat button with optional leading canvas icon (accent / light / outline / danger / ghost)."""

    def __init__(self, parent, app, text: str, command, kind: str = "accent", icon: str | None = None,
                 icon_size: int = 14, font=None, padx: int = 14, pady: int = 8, width: int | None = None):
        self._app = app
        self._command = command
        self._kind = kind
        self._enabled = True
        self._hover = False
        self._pal, self._base = app._flat_palette(kind, parent)
        bg, fg, _hbg, _hfg, border = self._pal
        super().__init__(parent, bg=bg, highlightthickness=1 if border else 0,
                         highlightbackground=border or bg, bd=0, cursor="hand2")
        if width:
            self.configure(width=width)
            self.pack_propagate(False)
        self._icon_cv = None
        self._icon_kind = icon
        self._icon_size = icon_size
        if icon:
            self._icon_cv = tk.Canvas(self, width=icon_size, height=icon_size, bg=bg,
                                      highlightthickness=0, bd=0)
            self._icon_cv.pack(side="left", padx=(padx, 6), pady=pady)
        self._lbl = tk.Label(self, text=text, bg=bg, fg=fg, font=font or FONT_BOLD, bd=0, padx=0, pady=0)
        if icon:
            self._lbl.pack(side="left", padx=(0, padx), pady=pady)
        else:
            self._lbl.pack(side="left", padx=padx, pady=pady)
        self._paint()
        for w in self._parts():
            w.bind("<Button-1>", self._on_click)
            w.bind("<Enter>", lambda _e: self._set_hover(True))
            w.bind("<Leave>", lambda _e: self._set_hover(False))

    def _parts(self):
        return [w for w in (self, self._icon_cv, self._lbl) if w is not None]

    def _paint(self) -> None:
        bg, fg, hbg, hfg, border = self._pal
        if not self._enabled:
            bg = mix("#ffffff", self._base, 0.03)
            fg = "#4d5b55"
            hbg, hfg = bg, fg
            border = mix("#ffffff", self._base, 0.05)
        elif self._hover:
            bg, fg = hbg, hfg
        self.configure(bg=bg, highlightbackground=border or bg,
                       cursor="hand2" if self._enabled else "")
        self._lbl.configure(bg=bg, fg=fg)
        if self._icon_cv is not None:
            self._icon_cv.configure(bg=bg)
            self._icon_cv.delete("all")
            draw_icon(self._icon_cv, self._icon_kind, 0, 0, fg, size=self._icon_size)

    def _set_hover(self, inside: bool) -> None:
        if self._hover != inside:
            self._hover = inside
            self._paint()

    def _on_click(self, _event=None):
        self.invoke()
        return "break"

    def invoke(self):
        if self._enabled and self._command:
            return self._command()
        return None

    def set_enabled(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if enabled == self._enabled:
            return
        self._enabled = enabled
        self._paint()

    def set_text(self, text: str) -> None:
        if self._lbl.cget("text") != text:
            self._lbl.configure(text=text)

    def get_text(self) -> str:
        return self._lbl.cget("text")

    def cget_text(self) -> str:
        return self._lbl.cget("text")

class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(f"{APP_NAME} {APP_VERSION}")
        self.configure(bg=GROUND)
        self.geometry("1200x800")
        self.minsize(1060, 700)
        self.q: queue.Queue = queue.Queue()
        self.mgr = Manager(self.q.put)
        self.profiles: list[dict] = []
        self.current_id: str | None = None
        self.tunnels: dict[str, dict] = {}
        self.reports: dict[str, dict] = {}
        self.cmd_history: list[str] = []
        self.cmd_hist_idx = 0
        self._pub_controls_sig = None
        self._toast_after = None
        self._loading = False
        self._tab_name = "dashboard"
        self._backup_meta: dict[str, dict] = {}
        self._filter = "all"
        self._search = ""
        self._view = "grid"
        self._list_ids: list[str] = []
        self._screen = "library"
        self._script_pid: str | None = None
        self._script_dirty = False
        self._script_loading = False
        self._loaded_pid: str | None = None
        self._settings_baseline: dict | None = None
        self._measure_fonts: dict = {}
        self.card_rows: dict[str, dict] = {}
        self._grid_cols = 0
        self._lib_sig = None
        self._cards_frame = None
        self._lib_refresh_after = None
        self._pump_after = None
        self._tick_after = None
        self._init_fonts()
        self._build_style()
        self._build()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.mgr.require_steam = os.environ.get("VALHEIMBENCH_SKIP_STEAM", "") != "1"
        store.load()
        self._load_profiles(select_first=True)
        self._show_library()
        self._pump_after = self.after(50, self._pump)
        self._tick_after = self.after(1000, self._tick)
        self.after(60, self._apply_dark_titlebar)

    def _schedule_library_refresh(self) -> None:
        if self._lib_refresh_after is not None:
            try:
                self.after_cancel(self._lib_refresh_after)
            except tk.TclError:
                pass
        self._lib_refresh_after = self.after_idle(self._run_library_refresh)

    def _run_library_refresh(self) -> None:
        self._lib_refresh_after = None
        try:
            if self.library_body.winfo_exists():
                self.library_body.refresh()
        except tk.TclError:
            pass

    def destroy(self) -> None:
        for attr in ("_lib_refresh_after", "_pump_after", "_tick_after", "_toast_after"):
            aid = getattr(self, attr, None)
            if aid is not None:
                try:
                    self.after_cancel(aid)
                except (tk.TclError, ValueError):
                    pass
                setattr(self, attr, None)
        try:
            super().destroy()
        except tk.TclError:
            pass

    # ------------------------------------------------------------ helpers
    def _init_fonts(self) -> None:
        global _SANS, _BRAND, _OUTFIT, _MONO
        global FONT, FONT_BODY, FONT_SM, FONT_XS, FONT_MICRO, FONT_SECTION, FONT_TILE_LBL
        global FONT_BOLD, FONT_SM_BOLD, FONT_CARD, FONT_H2, FONT_H1, FONT_NAV, FONT_MONO
        global FONT_MONO_BOLD, FONT_ADDR, FONT_BRAND, FONT_TILE_NUM, FONT_MINECRAFT
        global FONT_LOGO, FONT_EMPTY_TITLE
        try:
            fams = {f.lower(): f for f in tkfont.families(self)}
        except tk.TclError:
            fams = {}

        def pick(choices, fallback):
            for name in choices:
                hit = fams.get(name.lower())
                if hit:
                    return hit
            return fallback

        _SANS = pick(("Figtree", "Segoe UI Variable Text", "Segoe UI", "Tahoma"), "Segoe UI")
        _BRAND = pick(("Fredoka", "Fredoka One", "Baloo 2", "Segoe UI Variable Display", "Segoe UI"), _SANS)
        _OUTFIT = pick(("Outfit", "Segoe UI Variable Display", "Segoe UI Semibold", "Segoe UI"), _SANS)
        _MONO = pick(("Consolas", "Cascadia Mono", "Courier New"), "Consolas")
        FONT = (_SANS, 10)
        FONT_BODY = (_SANS, 10)
        FONT_SM = (_SANS, 9)
        FONT_XS = (_SANS, 8)
        FONT_MICRO = (_SANS, 8, "bold")
        FONT_SECTION = (_SANS, 8, "bold")
        FONT_TILE_LBL = (_SANS, 7, "bold")
        FONT_BOLD = (_SANS, 10, "bold")
        FONT_SM_BOLD = (_SANS, 9, "bold")
        FONT_CARD = (_SANS, 11, "bold")
        FONT_H2 = (_SANS, 12, "bold")
        FONT_H1 = (_SANS, 17, "bold")
        FONT_NAV = (_SANS, 11)
        FONT_MONO = (_MONO, 10)
        FONT_MONO_BOLD = (_MONO, 10, "bold")
        FONT_ADDR = (_MONO, 16, "bold")
        FONT_BRAND = (_BRAND, 15, "bold")
        FONT_TILE_NUM = (_OUTFIT, 18, "bold")
        FONT_MINECRAFT = (_OUTFIT, 10, "bold")
        FONT_LOGO = (_SANS, 15, "bold")
        FONT_EMPTY_TITLE = (_OUTFIT, 16, "bold")
        self._measure_fonts = {}
        self._mono_family = _MONO
        self._sans_family = _SANS
        self._outfit_family = _OUTFIT

    def _build_style(self) -> None:
        st = ttk.Style(self)
        try:
            st.theme_use("clam")
        except tk.TclError:
            pass
        sb_bg = mix("#ffffff", GROUND, 0.10)
        sb_hi = mix("#ffffff", GROUND, 0.18)
        st.configure(
            "Dark.Vertical.TScrollbar", background=sb_bg, troughcolor=GROUND,
            bordercolor=GROUND, arrowcolor=INK_FAINT, darkcolor=sb_bg, lightcolor=sb_bg,
            gripcount=0, relief="flat", arrowsize=10, width=9,
        )
        st.map("Dark.Vertical.TScrollbar", background=[("active", sb_hi)], arrowcolor=[("active", INK)])
        st.configure("Dark.Treeview", background=PANEL, fieldbackground=PANEL, foreground=INK,
                     rowheight=32, borderwidth=0, font=FONT)
        st.configure("Dark.Treeview.Heading", background=mix("#ffffff", GROUND, 0.03), foreground=INK_FAINT,
                     relief="flat", font=FONT_SECTION, padding=(8, 7))
        st.map("Dark.Treeview", background=[("selected", mix(GRASS, PANEL, 0.18))],
               foreground=[("selected", INK)])
        st.map("Dark.Treeview.Heading", background=[("active", mix("#ffffff", GROUND, 0.06))])

    def _flat_palette(self, kind: str, parent):
        try:
            base = parent.cget("bg")
        except Exception:
            base = GROUND
        if kind == "accent":
            pal = (GRASS, GROUND, MINT, GROUND, None)
        elif kind == "light":
            pal = ("#ffffff", "#09090b", "#e4e4e7", "#09090b", None)
        elif kind == "outline":
            pal = (mix("#ffffff", base, 0.05), INK_DIM, mix("#ffffff", base, 0.10), INK,
                   mix("#ffffff", base, 0.10))
        elif kind == "danger":
            pal = (mix(REDSTONE, base, 0.12), "#fca5a5", mix(REDSTONE, base, 0.22), "#fecaca",
                   mix(REDSTONE, base, 0.30))
        elif kind == "ghost":
            pal = (base, INK_DIM, mix("#ffffff", base, 0.06), INK, None)
        elif kind == "boot":
            pal = (mix("#ffffff", base, 0.05), INK, GRASS, GROUND, mix("#ffffff", base, 0.10))
        else:
            pal = (GRASS, GROUND, MINT, GROUND, None)
        return pal, base

    def _mk_btn(self, parent, text, command, kind="ghost", small=False, pad=(14, 6), base=None):
        if base is None:
            try:
                base = parent.cget("bg")
            except Exception:
                base = GROUND
        hover = mix("#ffffff", base, 0.09)
        palettes = {
            "accent": (GRASS, GROUND, MINT, GROUND),
            "on": (GRASS, GROUND, MINT, GROUND),
            "ghost": (mix("#ffffff", base, 0.04), INK_DIM, hover, INK),
            "outline": (mix("#ffffff", base, 0.05), INK_DIM, hover, INK),
            "danger": (mix(REDSTONE, base, 0.10), "#fca5a5", mix(REDSTONE, base, 0.20), "#fecaca"),
            "link": (base, ACCENT_TEXT, base, MINT),
            "light": ("#ffffff", "#09090b", "#e4e4e7", "#09090b"),
        }
        bg, fg, abg, afg = palettes.get(kind, palettes["ghost"])
        size = 9 if small else 10
        font = (self._sans_family, size, "bold") if kind in ("accent", "on", "light") else (self._sans_family, size)
        b = tk.Button(parent, text=text, command=command, bg=bg, fg=fg, activebackground=abg,
                      activeforeground=afg, disabledforeground="#4d5b55", relief="flat", bd=0,
                      highlightthickness=0, cursor="hand2", font=font, padx=pad[0], pady=pad[1],
                      takefocus=0)
        b._palette = (bg, fg, abg, afg)
        b._disabled_bg = mix("#ffffff", base, 0.03)
        b._enabled = True
        return b

    def _enable_btn(self, btn, enabled: bool) -> None:
        enabled = bool(enabled)
        if getattr(btn, "_enabled", None) == enabled:
            return
        btn._enabled = enabled
        if enabled:
            bg, fg, abg, afg = btn._palette
            btn.configure(state="normal", bg=bg, fg=fg, activebackground=abg, activeforeground=afg)
        else:
            dbg = getattr(btn, "_disabled_bg", mix("#ffffff", GROUND, 0.03))
            btn.configure(state="disabled", bg=dbg, fg="#4d5b55", activebackground=dbg)

    def _mk_card(self, parent, **kw):
        return tk.Frame(parent, bg=PANEL, highlightbackground=mix("#ffffff", GROUND, 0.08),
                        highlightthickness=1, bd=0, **kw)

    def _section(self, parent, text):
        return tk.Label(parent, text=text.upper(), bg=parent["bg"], fg=INK_FAINT, font=FONT_SECTION)

    def _track(self, text: str) -> str:
        return track(text)

    def _draw_logo(self, cv: tk.Canvas, cx: float, cy: float, s: float) -> None:
        draw_logo(cv, cx, cy, s)

    def _draw_icon(self, cv: tk.Canvas, kind: str, x: float, y: float, color: str,
                   size: float = 16.0, width: float = 1.5) -> None:
        draw_icon(cv, kind, x, y, color, size=size, width=width)

    def profile(self, pid: str | None = None) -> dict | None:
        pid = pid or self.current_id
        for p in self.profiles:
            if p["id"] == pid:
                return p
        return None

    def _copy(self, text: str) -> None:
        if not text:
            return
        try:
            self.clipboard_clear()
            self.clipboard_append(text)
            self.update_idletasks()
            self._show_toast("info", f"Copied: {text}")
        except tk.TclError:
            pass

    def _show_toast(self, level: str, message: str) -> None:
        bg, fg = TOAST_LOOK.get(level, TOAST_LOOK["info"])
        self.toast.configure(text=str(message)[:240], bg=bg, fg=fg)
        self.toast.place(relx=1.0, rely=1.0, x=-20, y=-20, anchor="se")
        self.toast.lift()
        if self._toast_after:
            try:
                self.after_cancel(self._toast_after)
            except tk.TclError:
                pass
        self._toast_after = self.after(4200, self._hide_toast)

    def _hide_toast(self) -> None:
        self._toast_after = None
        try:
            self.toast.place_forget()
        except tk.TclError:
            pass

    def _short_path(self, path) -> str:
        try:
            parts = Path(path).parts
        except (TypeError, ValueError):
            return str(path)
        if len(parts) <= 3:
            return str(path)
        return "…\\" + "\\".join(parts[-3:])

    def _fit_text(self, text: str, font_spec, max_px: float) -> str:
        text = str(text or "")
        if max_px is None or max_px <= 8 or not text:
            return text
        key = tuple(font_spec)
        f = self._measure_fonts.get(key)
        if f is None:
            try:
                f = tkfont.Font(root=self, font=font_spec)
            except tk.TclError:
                return text
            self._measure_fonts[key] = f
        try:
            if f.measure(text) <= max_px:
                return text
        except tk.TclError:
            return text
        lo, hi = 0, len(text)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if f.measure(text[:mid].rstrip() + "…") <= max_px:
                lo = mid
            else:
                hi = mid - 1
        return (text[:lo].rstrip() + "…") if lo > 0 else "…"

    # ------------------------------------------------------------ status pills
    def _pill_spec(self, status: str, base: str) -> tuple[str, str, str, str]:
        label, color, a_bg, a_border, fg = PILL_LOOK.get(status, PILL_LOOK["stopped"])
        return f"●  {label}", mix(color, base, a_bg), mix(color, base, a_border), fg

    def _apply_pill(self, lbl: tk.Label, status: str, base: str) -> None:
        text, bg, border, fg = self._pill_spec(status, base)
        lbl.configure(text=text, bg=bg, fg=fg, highlightbackground=border, highlightcolor=border)

    def _mk_pill(self, parent, status: str = "stopped", base: str = GROUND) -> tk.Label:
        lbl = tk.Label(parent, text="", bg=base, fg=INK_FAINT, font=FONT_SM, highlightthickness=1,
                       highlightbackground=base, padx=7, pady=1, bd=0)
        self._apply_pill(lbl, status, base)
        return lbl

    def _apply_dark_titlebar(self) -> None:
        if os.name != "nt":
            return
        try:
            import ctypes
            self.update_idletasks()
            hwnd = ctypes.windll.user32.GetParent(self.winfo_id())
            if not hwnd:
                hwnd = self.winfo_id()
            val = ctypes.c_int(1)
            for attr in (20, 19):
                try:
                    ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(val),
                                                               ctypes.sizeof(val))
                except Exception:
                    pass
            col = ctypes.c_int(0x000D0E0A)  # caption #0a0e0d (COLORREF is 0x00BBGGRR)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(col), ctypes.sizeof(col))
            col = ctypes.c_int(0x00F0F3EC)  # caption text #ecf3f0
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 36, ctypes.byref(col), ctypes.sizeof(col))
        except Exception:
            pass

    # ------------------------------------------------------------ layout
    def _build(self) -> None:
        self.grid_rowconfigure(0, weight=1)
        self.grid_columnconfigure(0, weight=1)
        self.stage = tk.Frame(self, bg=GROUND)
        self.stage.grid(row=0, column=0, sticky="nsew")
        self.stage.grid_rowconfigure(0, weight=1)
        self.stage.grid_columnconfigure(0, weight=1)
        self.library_screen = tk.Frame(self.stage, bg=GROUND)
        self.library_screen.grid(row=0, column=0, sticky="nsew")
        self.detail_screen = tk.Frame(self.stage, bg=GROUND)
        self.detail_screen.grid(row=0, column=0, sticky="nsew")
        self._build_library()
        self._build_detail()
        self.library_screen.tkraise()
        self.toast = tk.Label(self, text="", bg=PANEL, fg=INK, padx=16, pady=10, font=FONT,
                              highlightthickness=1, highlightbackground=LINE, bd=0)
        self.bind_all("<MouseWheel>", self._on_mousewheel, add="+")

    def _on_mousewheel(self, event):
        try:
            steps = int(event.delta / 120) if getattr(event, "delta", 0) else 0
            w = event.widget
        except Exception:
            return None
        if not steps:
            return None
        cur = w
        while cur is not None:
            if isinstance(cur, (tk.Text, tk.Listbox, ttk.Treeview)):
                try:
                    first, last = cur.yview()
                    if float(first) > 0.0001 or float(last) < 0.9999:
                        return None
                except (tk.TclError, TypeError, ValueError):
                    return None
            elif isinstance(cur, ScrollArea):
                if cur._overflow:
                    cur.scroll_units(-steps * 3)
                    return "break"
                return None
            cur = getattr(cur, "master", None)
        return None

    # ============================================================ LIBRARY (Home)
    def _build_library(self) -> None:
        scr = self.library_screen
        scr.grid_rowconfigure(0, weight=1)
        scr.grid_columnconfigure(2, weight=1)
        self.library_sidebar = self._build_library_sidebar(scr)
        self.library_sidebar.grid(row=0, column=0, sticky="nsew")
        div = tk.Frame(scr, bg=SIDE_LINE, width=1)
        div.grid(row=0, column=1, sticky="ns")
        main = tk.Frame(scr, bg=GROUND)
        main.grid(row=0, column=2, sticky="nsew")
        main.grid_rowconfigure(1, weight=1)
        main.grid_columnconfigure(0, weight=1)
        self.library_main = main
        # --- header
        hdr = tk.Frame(main, bg=GROUND)
        hdr.grid(row=0, column=0, sticky="ew")
        hdr.grid_columnconfigure(0, weight=1)
        inner = tk.Frame(hdr, bg=GROUND)
        inner.grid(row=0, column=0, sticky="ew", padx=32, pady=(26, 18))
        inner.grid_columnconfigure(0, weight=1)
        tcol = tk.Frame(inner, bg=GROUND)
        tcol.grid(row=0, column=0, sticky="w")
        self.lbl_lib_title = tk.Label(tcol, text="Server Library", bg=GROUND, fg=INK, font=FONT_H1,
                                      anchor="w")
        self.lbl_lib_title.pack(anchor="w")
        self.lbl_lib_sub = tk.Label(tcol, text="0 total servers", bg=GROUND, fg=INK_FAINT, font=FONT,
                                    anchor="w")
        self.lbl_lib_sub.pack(anchor="w", pady=(1, 0))
        self._build_search(inner).grid(row=0, column=1, sticky="e", padx=(16, 12))
        self.btn_new_server = FlatButton(inner, self, "New Server", self._new_profile, kind="accent",
                                         icon="plus", icon_size=14, font=FONT_BOLD, padx=14, pady=9)
        self.btn_new_server.grid(row=0, column=2, sticky="e")
        tk.Frame(hdr, bg=LINE, height=1).grid(row=1, column=0, sticky="ew")
        # --- body
        self.library_body = ScrollArea(main, bg=GROUND)
        self.library_body.grid(row=1, column=0, sticky="nsew")
        self.library_body.canvas.bind("<Configure>", self._on_library_canvas_configure, add="+")
        self.library_pad = tk.Frame(self.library_body.body, bg=GROUND)
        self.library_pad.pack(fill="both", expand=True, padx=32, pady=28)
        self.library_content = tk.Frame(self.library_pad, bg=GROUND)
        self.library_content.pack(fill="both", expand=True)
        self._style_filters()
        self._style_views()

    def _build_library_sidebar(self, parent) -> tk.Frame:
        side = tk.Frame(parent, bg=GROUND, width=256)
        side.grid_propagate(False)
        side.pack_propagate(False)
        side.grid_columnconfigure(0, weight=1)
        top = tk.Frame(side, bg=GROUND)
        top.pack(side="top", fill="x")
        # brand (p-6)
        brand = tk.Frame(top, bg=GROUND)
        brand.pack(fill="x", padx=24, pady=(24, 0))
        logo = tk.Canvas(brand, width=44, height=44, bg=GROUND, highlightthickness=0, bd=0)
        logo.pack(side="left")
        self._draw_logo(logo, 21, 23, 17)
        btxt = tk.Frame(brand, bg=GROUND)
        btxt.pack(side="left", padx=(11, 0))
        self.lbl_brand = tk.Label(btxt, text="ValheimBench", bg=GROUND, fg=INK, font=FONT_BRAND, anchor="w")
        self.lbl_brand.pack(anchor="w")
        tk.Label(btxt, text="Server Library", bg=GROUND, fg=INK_FAINT, font=FONT_SM,
                 anchor="w").pack(anchor="w", pady=(2, 0))
        # stats tiles
        stats = tk.Frame(top, bg=GROUND)
        stats.pack(fill="x", padx=24, pady=(26, 0))
        stats.grid_columnconfigure(0, weight=1, uniform="stat")
        stats.grid_columnconfigure(1, weight=1, uniform="stat")
        t1_bg = mix("#000000", GROUND, 0.30)
        t1 = tk.Frame(stats, bg=t1_bg, highlightthickness=1,
                      highlightbackground=mix("#ffffff", GROUND, 0.05), bd=0)
        t1.grid(row=0, column=0, sticky="nsew", padx=(0, 4))
        self.lbl_stat_total = tk.Label(t1, text="0", bg=t1_bg, fg=INK, font=FONT_TILE_NUM, anchor="w")
        self.lbl_stat_total.pack(fill="x", padx=12, pady=(9, 0))
        tk.Label(t1, text="TOTAL SERVERS", bg=t1_bg, fg=INK_FAINT, font=FONT_TILE_LBL,
                 anchor="w").pack(fill="x", padx=12, pady=(0, 9))
        t2_bg = mix(GRASS, GROUND, 0.05)
        t2 = tk.Frame(stats, bg=t2_bg, highlightthickness=1,
                      highlightbackground=mix(GRASS, GROUND, 0.15), bd=0)
        t2.grid(row=0, column=1, sticky="nsew", padx=(4, 0))
        self.lbl_stat_active = tk.Label(t2, text="0", bg=t2_bg, fg=ACCENT_TEXT, font=FONT_TILE_NUM,
                                        anchor="w")
        self.lbl_stat_active.pack(fill="x", padx=12, pady=(9, 0))
        tk.Label(t2, text="ACTIVE NOW", bg=t2_bg, fg=mix(ACCENT_TEXT, t2_bg, 0.70), font=FONT_TILE_LBL,
                 anchor="w").pack(fill="x", padx=12, pady=(0, 9))
        # quick filters
        tk.Label(top, text=track("QUICK FILTERS"), bg=GROUND, fg=INK_FAINT, font=FONT_MICRO,
                 anchor="w").pack(fill="x", padx=24, pady=(26, 10))
        filters = tk.Frame(top, bg=GROUND)
        filters.pack(fill="x", padx=24)
        self.filter_rows: dict[str, tuple] = {}
        for key, label, icon in (("all", "All servers", "server"), ("online", "Online", "pulse"),
                                 ("offline", "Offline", "offline")):
            row, cv, lbl, _n, ic = self._mk_nav_row(filters, label, icon,
                                                    lambda k=key: self._set_filter(k))
            self.filter_rows[key] = (row, cv, lbl, None, ic)
            self._bind_nav_hover(row, cv, lbl, self.filter_rows, "filter", key)
        # view mode
        tk.Label(top, text=track("VIEW MODE"), bg=GROUND, fg=INK_FAINT, font=FONT_MICRO,
                 anchor="w").pack(fill="x", padx=24, pady=(24, 10))
        views = tk.Frame(top, bg=GROUND)
        views.pack(fill="x", padx=24)
        self.view_rows: dict[str, tuple] = {}
        for key, label, icon in (("grid", "Grid View", "grid"), ("detailed", "Detailed", "list")):
            row, cv, lbl, _n, ic = self._mk_nav_row(views, label, icon, lambda k=key: self._set_view(k))
            self.view_rows[key] = (row, cv, lbl, None, ic)
            self._bind_nav_hover(row, cv, lbl, self.view_rows, "view", key)
        # footer pinned bottom: SETTINGS
        foot_wrap = tk.Frame(side, bg=GROUND)
        foot_wrap.pack(side="bottom", fill="x")
        tk.Frame(foot_wrap, bg=mix("#ffffff", GROUND, 0.05), height=1).pack(fill="x")
        foot_inner = tk.Frame(foot_wrap, bg=GROUND)
        foot_inner.pack(fill="x", padx=16, pady=16)
        frow = tk.Frame(foot_inner, bg=GROUND, cursor="hand2")
        frow.pack(fill="x")
        fcv = tk.Canvas(frow, width=16, height=16, bg=GROUND, highlightthickness=0, bd=0)
        fcv.pack(side="left", padx=(16, 12), pady=11)
        flbl = tk.Label(frow, text=track("SETTINGS"), bg=GROUND, fg=ZINC_400, font=FONT_SECTION,
                        anchor="w")
        flbl.pack(side="left", fill="x", expand=True, pady=11)
        self._foot_widgets = (frow, fcv, flbl)
        self.btn_lib_settings = frow
        frow.invoke = self._open_library_settings
        for w in (frow, fcv, flbl):
            w.bind("<Button-1>", lambda _e: self._open_library_settings())
            w.bind("<Enter>", lambda _e: self._style_foot_row(True))
            w.bind("<Leave>", lambda _e: self._style_foot_row(False))
        self._style_foot_row(False)
        return side

    def _mk_nav_row(self, parent, label, icon, command):
        row = tk.Frame(parent, bg=GROUND, cursor="hand2")
        row.pack(fill="x", pady=(0, 4))
        cv = tk.Canvas(row, width=14, height=14, bg=GROUND, highlightthickness=0, bd=0)
        cv.pack(side="left", padx=(12, 12), pady=8)
        lbl = tk.Label(row, text=label, bg=GROUND, fg=ZINC_400, font=FONT_SM, anchor="w")
        lbl.pack(side="left", fill="x", expand=True, pady=8)
        for w in (row, cv, lbl):
            w.bind("<Button-1>", lambda _e, c=command: (c(), "break")[1])
        return row, cv, lbl, None, icon

    def _bind_nav_hover(self, row, cv, lbl, rows, kind, key) -> None:
        def enter(_e=None):
            self._hover_nav_row(kind, rows, key, True)

        def leave(_e=None):
            self._hover_nav_row(kind, rows, key, False)

        for w in (row, cv, lbl):
            w.bind("<Enter>", enter, add="+")
            w.bind("<Leave>", leave, add="+")

    def _paint_nav_rows(self, rows: dict, active_key: str) -> None:
        for key, (row, cv, lbl, _n, ic) in rows.items():
            active = key == active_key
            bg = NAV_ACTIVE_BG if active else GROUND
            fg = "#ffffff" if active else ZINC_400
            ic_col = ACCENT_TEXT if active else INK_FAINT
            row.configure(bg=bg)
            lbl.configure(bg=bg, fg=fg)
            cv.configure(bg=bg)
            cv.delete("all")
            self._draw_icon(cv, ic, 0, 0, ic_col, size=14)

    def _style_filters(self) -> None:
        self._paint_nav_rows(getattr(self, "filter_rows", {}), self._filter)

    def _style_views(self) -> None:
        self._paint_nav_rows(getattr(self, "view_rows", {}), self._view)

    def _hover_nav_row(self, kind: str, rows: dict, key: str, inside: bool) -> None:
        active_key = self._filter if kind == "filter" else self._view
        if key == active_key or key not in rows:
            return
        row, cv, lbl, _n, _ic = rows[key]
        bg = NAV_HOVER_BG if inside else GROUND
        fg = "#ffffff" if inside else ZINC_400
        row.configure(bg=bg)
        lbl.configure(bg=bg, fg=fg)
        cv.configure(bg=bg)

    def _hover_filter(self, key: str, inside: bool) -> None:
        self._hover_nav_row("filter", self.filter_rows, key, inside)

    def _hover_view(self, key: str, inside: bool) -> None:
        self._hover_nav_row("view", self.view_rows, key, inside)

    def _style_foot_row(self, inside: bool) -> None:
        row, cv, lbl = self._foot_widgets
        bg = NAV_HOVER_BG if inside else GROUND
        fg = "#ffffff" if inside else ZINC_400
        row.configure(bg=bg)
        cv.configure(bg=bg)
        lbl.configure(bg=bg, fg=fg)
        cv.delete("all")
        self._draw_icon(cv, "settings", 0, 0, fg, size=16)

    def _build_search(self, parent):
        wrap = tk.Frame(parent, bg=SEARCH_BG, width=288, height=42, highlightthickness=1,
                        highlightbackground=mix("#ffffff", GROUND, 0.10), bd=0)
        wrap.pack_propagate(False)
        wrap.grid_propagate(False)
        self.search_wrap = wrap
        self.search_icon = tk.Canvas(wrap, width=16, height=16, bg=SEARCH_BG, highlightthickness=0, bd=0)
        self.search_icon.place(x=13, rely=0.5, anchor="w")
        self._draw_icon(self.search_icon, "search", 0, 0, INK_FAINT, size=16)
        self.search_var = tk.StringVar(value="")
        self.search_entry = tk.Entry(wrap, textvariable=self.search_var, bg=SEARCH_BG, fg=INK,
                                     insertbackground=INK, relief="flat", bd=0, highlightthickness=0,
                                     font=FONT, width=1)
        self.search_entry.place(x=39, rely=0.5, anchor="w", width=214, height=26)
        self.search_placeholder = tk.Label(wrap, text="Search servers...", bg=SEARCH_BG, fg=INK_FAINT,
                                           font=FONT, anchor="w")
        self.search_placeholder.place(x=40, rely=0.5, anchor="w")
        self.search_placeholder.lift()
        self.search_placeholder.bind("<Button-1>", lambda _e: self.search_entry.focus_set())
        self.search_clear = tk.Canvas(wrap, width=22, height=22, bg=SEARCH_BG, highlightthickness=0,
                                      bd=0, cursor="hand2")
        self.search_clear.bind("<Button-1>", lambda _e: (self._clear_search(), "break")[1])
        self.search_clear.bind("<Enter>", lambda _e: self._paint_search_clear(True))
        self.search_clear.bind("<Leave>", lambda _e: self._paint_search_clear(False))
        self.search_entry.bind("<Escape>", lambda _e: (self._clear_search(), "break")[1])
        self.search_entry.bind("<FocusIn>", lambda _e: self._focus_search(True))
        self.search_entry.bind("<FocusOut>", lambda _e: self._focus_search(False))
        self._search_trace = self.search_var.trace_add("write", self._on_search_changed)
        return wrap

    def _paint_search_clear(self, hover: bool) -> None:
        bg = mix("#ffffff", SEARCH_BG, 0.10) if hover else SEARCH_BG
        self.search_clear.configure(bg=bg)
        self.search_clear.delete("all")
        self._draw_icon(self.search_clear, "x", 4, 4, INK if hover else INK_FAINT, size=14)

    def _focus_search(self, focused: bool) -> None:
        border = mix(GRASS, GROUND, 0.50) if focused else mix("#ffffff", GROUND, 0.10)
        self.search_wrap.configure(highlightbackground=border, highlightcolor=border)
        self.search_icon.delete("all")
        self._draw_icon(self.search_icon, "search", 0, 0, ACCENT_TEXT if focused else INK_FAINT, size=16)

    def _update_search_chrome(self) -> None:
        val = self.search_var.get()
        if val:
            self.search_placeholder.place_forget()
            self._paint_search_clear(False)
            self.search_clear.place(relx=1.0, x=-7, rely=0.5, anchor="e")
        else:
            self.search_clear.place_forget()
            self.search_placeholder.place(x=40, rely=0.5, anchor="w")
            self.search_placeholder.lift()

    def _on_search_changed(self, *_args) -> None:
        if not hasattr(self, "library_content"):
            return
        self._update_search_chrome()
        q = self.search_var.get()
        if q == self._search:
            return
        self._search = q
        self._refresh_library_cards(reset_scroll=True)

    def _on_search(self, _event=None) -> None:
        if not hasattr(self, "library_content"):
            return
        self._update_search_chrome()
        self._search = self.search_var.get()
        self._refresh_library_cards(reset_scroll=True)

    def _clear_search(self) -> None:
        if self.search_var.get():
            self.search_var.set("")
        else:
            self._update_search_chrome()
            self._on_search_changed()

    def _set_filter(self, key: str) -> None:
        if key not in self.filter_rows:
            return
        self._filter = key
        self._style_filters()
        self._refresh_library_cards(reset_scroll=True)

    def _set_view(self, view: str) -> None:
        if view not in self.view_rows:
            return
        self._view = view
        self._style_views()
        self._refresh_library_cards(reset_scroll=True)

    def _matches_filter(self, status: str) -> bool:
        live = status in LIVE_STATUSES
        if self._filter == "online":
            return live
        if self._filter == "offline":
            return not live
        return True

    def _refresh_sidebar_stats(self) -> None:
        if not hasattr(self, "lbl_stat_total"):
            return
        active = 0
        for p in self.profiles:
            if self.mgr.status(p["id"]) in LIVE_STATUSES:
                active += 1
        self.lbl_stat_total.configure(text=str(len(self.profiles)))
        self.lbl_stat_active.configure(text=str(active))

    def _refresh_library_stats(self) -> None:
        self._refresh_sidebar_stats()

    def _open_library_settings(self) -> None:
        if not self.profiles:
            self._show_toast("info", "Create a server first — its settings open here.")
            return
        pid = getattr(self, "_loaded_pid", None)
        if not self.profile(pid):
            pid = self.current_id if self.profile(self.current_id) else self.profiles[0]["id"]
        self._open_server(pid)
        self._show_tab("settings")

    # ------------------------------------------------------------ library body cards
    def _visible_profiles(self):
        q = (self._search or "").strip().lower()
        out = []
        for p in self.profiles:
            status = self.mgr.status(p["id"])
            if not self._matches_filter(status):
                continue
            if q:
                hay = (f"{p.get('name', '')}\n{p.get('serverName', '')}\n{p.get('worldName', '')}\n"
                       f"{p.get('port', '')}").lower()
                if q not in hay:
                    continue
            out.append((p, status))
        out.sort(key=lambda item: (0 if item[1] in LIVE_STATUSES else 1,
                                   -int(item[0].get("updatedAt") or 0)))
        return out

    def _grid_cols_for(self, width: int) -> int:
        if width < 768:
            return 1
        if width < 1280:
            return 2
        if width < 1536:
            return 3
        return 4

    def _on_library_canvas_configure(self, event=None) -> None:
        try:
            cw = int(event.width) if event is not None else self.library_body.canvas.winfo_width()
        except (tk.TclError, TypeError, ValueError):
            return
        if cw <= 1:
            return
        cols = self._grid_cols_for(cw + 256)
        if cols != self._grid_cols:
            self._grid_cols = cols
            if self._view == "grid" and self.profiles and self._screen == "library":
                self.after_idle(lambda: self._refresh_library_cards())

    def _card_subtitle(self, p: dict) -> str:
        sub = f"{p.get('worldName') or 'Dedicated'}  ·  UDP {p.get('port')}"
        try:
            st = self.mgr.playit_state(p["id"])
            addr = st.get("address") or ""
            if addr and st.get("status") == "online":
                sub += f"  ·  {addr}"
        except Exception:
            pass
        return sub

    def _draw_card_icon(self, cv: tk.Canvas, card_bg: str, size: int) -> None:
        cv.configure(bg=card_bg)
        cv.delete("all")
        tile = mix("#ffffff", card_bg, 0.04)
        edge = mix("#ffffff", card_bg, 0.06)
        cv.create_rectangle(1, 1, size - 1, size - 1, fill=tile, outline=edge)
        draw_logo(cv, size / 2.0, size / 2.0 + 0.5, size * 0.29)

    def _mk_icon_tile_button(self, parent, icon: str, command, size: int = 36, bg: str | None = None,
                             border: str | None = None, fg: str = INK, hover_bg: str | None = None,
                             hover_fg: str | None = None, hover_border: str | None = None,
                             idle_icon: str | None = "show") -> tk.Frame:
        bg = bg or mix("#ffffff", GROUND, 0.05)
        border = border or mix("#ffffff", GROUND, 0.10)
        hover_bg = hover_bg or mix("#ffffff", bg, 0.10)
        hover_fg = hover_fg or INK
        frame = tk.Frame(parent, bg=bg, width=size, height=size, highlightthickness=1,
                         highlightbackground=border, highlightcolor=border, bd=0, cursor="hand2")
        frame.pack_propagate(False)
        frame.grid_propagate(False)
        inner = max(1, size - 2)
        cv = tk.Canvas(frame, width=inner, height=inner, bg=bg, highlightthickness=0, bd=0, cursor="hand2")
        cv.pack(fill="both", expand=True)
        st = {"hover": False, "bg": bg, "border": border, "fg": fg}

        def paint() -> None:
            b = hover_bg if st["hover"] else st["bg"]
            f = hover_fg if st["hover"] else st["fg"]
            bd = (hover_border or st["border"]) if st["hover"] else st["border"]
            frame.configure(bg=b, highlightbackground=bd, highlightcolor=bd)
            cv.configure(bg=b)
            cv.delete("all")
            if st["hover"] or idle_icon is not None:
                off = max(0, (inner - 16) // 2)
                draw_icon(cv, icon, off, off, f, size=16)

        def enter(_e=None):
            if not st["hover"]:
                st["hover"] = True
                paint()

        def leave(_e=None):
            if st["hover"]:
                st["hover"] = False
                paint()

        def click(_e=None):
            command()
            return "break"

        for w in (frame, cv):
            w.bind("<Enter>", enter)
            w.bind("<Leave>", leave)
            w.bind("<Button-1>", click)
        frame.invoke = command
        frame._canvas = cv
        frame._state = st
        frame._paint = paint
        paint()
        return frame

    def _bind_card_events(self, widgets, pid: str, click: bool = True) -> None:
        for w in widgets:
            if click:
                w.bind("<Button-1>", lambda _e, p=pid: (self._open_server(p), "break")[1])
            w.bind("<Enter>", lambda _e, p=pid: self._set_card_hover(p, True), add="+")
            w.bind("<Leave>", lambda _e, p=pid: self.after(45, lambda: self._card_pointer_check(p)), add="+")

    def _card_pointer_check(self, pid: str) -> None:
        info = self.card_rows.get(pid)
        if not info:
            return
        try:
            x, y = self.winfo_pointerxy()
            w = self.winfo_containing(x, y)
        except tk.TclError:
            w = None
        inside = False
        cur = w
        card = info["card"]
        while cur is not None:
            if cur is card:
                inside = True
                break
            cur = getattr(cur, "master", None)
        self._set_card_hover(pid, inside)

    def _card_colors(self, status: str, hover: bool) -> tuple[str, str]:
        if status in LIVE_STATUSES:
            bg = mix(GRASS, GROUND, 0.06)
            border = mix(GRASS, GROUND, 0.45 if hover else 0.25)
        else:
            bg = mix(RAISED, GROUND, 0.60) if hover else mix(PANEL, GROUND, 0.70)
            border = mix("#ffffff", GROUND, 0.15 if hover else 0.06)
        return bg, border

    def _set_card_hover(self, pid: str, inside: bool) -> None:
        info = self.card_rows.get(pid)
        if not info or info.get("hover") == inside:
            return
        info["hover"] = inside
        status = info["status"]
        bg, border = self._card_colors(status, inside)
        info["bg"], info["border"] = bg, border
        try:
            info["card"].configure(bg=bg, highlightbackground=border, highlightcolor=border)
            for w in info["bg_widgets"]:
                w.configure(bg=bg)
            self._draw_card_icon(info["icon_cv"], bg, info["icon_size"])
            if info.get("pill") is not None:
                self._apply_pill(info["pill"], status, bg)
            trash = info.get("trash")
            if trash is not None:
                ts = trash._state
                ts["bg"] = bg
                ts["border"] = bg
                if not ts["hover"]:
                    trash._paint()
        except tk.TclError:
            pass

    def _refresh_library_cards(self, reset_scroll: bool = False) -> None:
        if not hasattr(self, "library_content"):
            return
        try:
            cw = self.library_body.canvas.winfo_width()
        except tk.TclError:
            cw = 0
        if cw > 1:
            self._grid_cols = self._grid_cols_for(cw + 256)
        elif not self._grid_cols:
            self._grid_cols = 2
        content = self.library_content
        for w in content.winfo_children():
            w.destroy()
        self.card_rows = {}
        visible = self._visible_profiles()
        self._list_ids = [p["id"] for p, _st in visible]
        total = len(self.profiles)
        active = sum(1 for p in self.profiles if self.mgr.status(p["id"]) in LIVE_STATUSES)
        if hasattr(self, "lbl_stat_total"):
            self.lbl_stat_total.configure(text=str(total))
            self.lbl_stat_active.configure(text=str(active))
            self.lbl_lib_sub.configure(text=f"{total} total server{'s' if total != 1 else ''}")
        if total == 0:
            self._build_library_empty(content)
        else:
            searching = bool((self._search or "").strip())
            if searching:
                hdr = tk.Frame(content, bg=GROUND)
                hdr.pack(fill="x", pady=(0, 14))
                self.lbl_search_results = tk.Label(
                    hdr, text=f"Search Results  {len(visible)}", bg=GROUND, fg=INK_DIM,
                    font=FONT_SM, anchor="w")
                self.lbl_search_results.pack(side="left")
            if not visible:
                self._build_library_no_matches(content)
            elif self._view == "grid":
                self._build_library_grid(content, visible)
            else:
                self._build_library_rows(content, visible)
        if reset_scroll:
            self.library_body.scroll_to_top()
        try:
            if reset_scroll:
                self.library_body.canvas.yview_moveto(0.0)
            self._schedule_library_refresh()
        except tk.TclError:
            pass

    def _build_library_empty(self, parent) -> None:
        wrap = tk.Frame(parent, bg=GROUND)
        wrap.pack(expand=True, fill="both")
        box = tk.Frame(wrap, bg=GROUND)
        box.pack(expand=True, pady=(56, 48))
        cv = tk.Canvas(box, width=112, height=112, bg=GROUND, highlightthickness=0, bd=0)
        cv.pack()
        cv.create_oval(8, 8, 104, 104, outline=mix(GRASS, GROUND, 0.12), width=2)
        cv.create_oval(18, 18, 94, 94, outline=mix(GRASS, GROUND, 0.07), width=2)
        draw_logo(cv, 56, 57, 34)
        tk.Label(box, text="No servers yet", bg=GROUND, fg=INK, font=FONT_EMPTY_TITLE).pack(pady=(18, 6))
        tk.Label(box, text="Create your first server and play with your friends in a minute.",
                 bg=GROUND, fg=INK_FAINT, font=FONT_SM).pack(pady=(0, 20))
        self.btn_empty_new = FlatButton(box, self, "NEW SERVER", self._new_profile, kind="light",
                                        icon="plus", icon_size=14, font=FONT_MINECRAFT, padx=18, pady=11)
        self.btn_empty_new.pack()

    def _build_library_no_matches(self, parent) -> None:
        wrap = tk.Frame(parent, bg=GROUND)
        wrap.pack(expand=True, fill="both")
        box = tk.Frame(wrap, bg=GROUND)
        box.pack(expand=True, pady=(72, 60))
        cv = tk.Canvas(box, width=40, height=40, bg=GROUND, highlightthickness=0, bd=0)
        cv.pack(pady=(0, 14))
        draw_icon(cv, "search", 4, 4, mix(INK_FAINT, GROUND, 0.35), size=32)
        self.lbl_no_matches = tk.Label(box, text="NO MATCHES FOUND", bg=GROUND, fg=mix(INK_FAINT, GROUND, 0.60),
                                       font=FONT_SM_BOLD)
        self.lbl_no_matches.pack()

    def _build_library_grid(self, parent, visible) -> None:
        cols = max(1, min(4, self._grid_cols or 2))
        grid = tk.Frame(parent, bg=GROUND)
        grid.pack(fill="x", anchor="n")
        for c in range(cols):
            grid.grid_columnconfigure(c, weight=1, uniform="libcard")
        self._cards_frame = grid
        for i, (p, status) in enumerate(visible):
            r, c = divmod(i, cols)
            card = self._build_library_card(grid, p, status)
            card.grid(row=r, column=c, sticky="nsew", padx=(0 if c == 0 else 6, 0 if c == cols - 1 else 6),
                      pady=(0, 12))

    def _build_library_card(self, parent, p: dict, status: str) -> tk.Frame:
        pid = p["id"]
        bg, border = self._card_colors(status, False)
        card = tk.Frame(parent, bg=bg, highlightthickness=1, highlightbackground=border,
                        highlightcolor=border, bd=0, cursor="hand2")
        card.grid_columnconfigure(1, weight=1)
        icon_cv = tk.Canvas(card, width=44, height=44, bg=bg, highlightthickness=0, bd=0, cursor="hand2")
        icon_cv.grid(row=0, column=0, padx=(12, 12), pady=12)
        self._draw_card_icon(icon_cv, bg, 44)
        mid = tk.Frame(card, bg=bg, cursor="hand2")
        mid.grid(row=0, column=1, sticky="ew", pady=10)
        mid.grid_columnconfigure(0, weight=1)
        trow = tk.Frame(mid, bg=bg, cursor="hand2")
        trow.grid(row=0, column=0, sticky="ew")
        trow.grid_columnconfigure(0, weight=1)
        title = tk.Label(trow, text=p.get("name") or "Server", bg=bg, fg=INK, font=FONT_CARD,
                         anchor="w", width=1, cursor="hand2")
        title.grid(row=0, column=0, sticky="ew")
        pill = None
        if status in ("running", "starting", "stopping", "installing", "crashed"):
            pill = self._mk_pill(trow, status, bg)
            pill.grid(row=0, column=1, sticky="e", padx=(8, 0))
        sub = tk.Label(mid, text=self._card_subtitle(p), bg=bg, fg=INK_FAINT, font=FONT_XS,
                       anchor="w", width=1, cursor="hand2")
        sub.grid(row=1, column=0, sticky="ew", pady=(2, 0))
        right = tk.Frame(card, bg=bg)
        right.grid(row=0, column=2, sticky="e", padx=(8, 12))
        trash = self._mk_icon_tile_button(
            right, "trash", lambda pid=pid: self._request_delete_profile(pid), size=28, bg=bg, border=bg,
            fg=RED_SOFT, hover_bg=mix(REDSTONE, bg, 0.20), hover_fg="#fecaca",
            hover_border=mix(REDSTONE, bg, 0.35), idle_icon=None)
        trash.pack(side="left", padx=(0, 6))
        boot = None
        if status not in ("starting", "running", "stopping", "installing"):
            boot = self._mk_icon_tile_button(
                right, "play", lambda pid=pid: self._boot_from_library(pid), size=36,
                bg=mix("#ffffff", GROUND, 0.05), border=mix("#ffffff", GROUND, 0.10), fg=INK,
                hover_bg=GRASS, hover_fg=GROUND, hover_border=GRASS)
            boot.pack(side="left")
        bg_widgets = [icon_cv, mid, trow, title, sub, right, card]
        self._bind_card_events([card, icon_cv, mid, trow, title, sub], pid)
        self.card_rows[pid] = {
            "card": card, "kind": "card", "bg": bg, "border": border, "icon_cv": icon_cv,
            "icon_size": 44, "bg_widgets": bg_widgets, "pill": pill, "status": status,
            "trash": trash, "boot": boot, "title": title, "sub": sub, "hover": False,
        }
        return card

    def _build_library_rows(self, parent, visible) -> None:
        rows = tk.Frame(parent, bg=GROUND)
        rows.pack(fill="x", anchor="n")
        rows.grid_columnconfigure(0, weight=1)
        self._cards_frame = rows
        for i, (p, status) in enumerate(visible):
            row = self._build_library_row(rows, p, status)
            row.grid(row=i, column=0, sticky="ew", pady=(0, 8), padx=(0, 4))

    def _build_library_row(self, parent, p: dict, status: str) -> tk.Frame:
        pid = p["id"]
        bg, border = self._card_colors(status, False)
        row = tk.Frame(parent, bg=bg, highlightthickness=1, highlightbackground=border,
                       highlightcolor=border, bd=0, cursor="hand2")
        row.grid_columnconfigure(1, weight=1)
        icon_cv = tk.Canvas(row, width=38, height=38, bg=bg, highlightthickness=0, bd=0, cursor="hand2")
        icon_cv.grid(row=0, column=0, padx=(12, 12), pady=10)
        self._draw_card_icon(icon_cv, bg, 38)
        mid = tk.Frame(row, bg=bg, cursor="hand2")
        mid.grid(row=0, column=1, sticky="ew", pady=8)
        mid.grid_columnconfigure(0, weight=1)
        trow = tk.Frame(mid, bg=bg, cursor="hand2")
        trow.grid(row=0, column=0, sticky="ew")
        trow.grid_columnconfigure(0, weight=1)
        title = tk.Label(trow, text=p.get("name") or "Server", bg=bg, fg=INK, font=FONT_CARD,
                         anchor="w", width=1, cursor="hand2")
        title.grid(row=0, column=0, sticky="ew")
        pill = self._mk_pill(trow, status, bg)
        pill.grid(row=0, column=1, sticky="e", padx=(8, 0))
        sub = tk.Label(mid, text=self._card_subtitle(p), bg=bg, fg=INK_FAINT, font=FONT_XS,
                       anchor="w", width=1, cursor="hand2")
        sub.grid(row=1, column=0, sticky="ew", pady=(2, 0))
        trash = self._mk_icon_tile_button(
            row, "trash", lambda pid=pid: self._request_delete_profile(pid), size=28, bg=bg, border=bg,
            fg=INK_FAINT, hover_bg=mix(REDSTONE, bg, 0.20), hover_fg="#fecaca",
            hover_border=mix(REDSTONE, bg, 0.35), idle_icon="trash")
        trash.grid(row=0, column=2, padx=(8, 8))
        boot = None
        if status not in ("starting", "running", "stopping", "installing"):
            boot = FlatButton(row, self, "Boot", lambda pid=pid: self._boot_from_library(pid),
                              kind="boot", icon="play", icon_size=14, font=FONT_SM_BOLD, padx=12, pady=8)
            boot.grid(row=0, column=3, padx=(0, 12))
        bg_widgets = [icon_cv, mid, trow, title, sub, row]
        self._bind_card_events([row, icon_cv, mid, trow, title, sub], pid)
        self.card_rows[pid] = {
            "card": row, "kind": "row", "bg": bg, "border": border, "icon_cv": icon_cv,
            "icon_size": 38, "bg_widgets": bg_widgets, "pill": pill, "status": status,
            "trash": trash, "boot": boot, "title": title, "sub": sub, "hover": False,
        }
        return row

    def _boot_from_library(self, pid: str) -> None:
        p = self.profile(pid)
        if not p:
            return
        if not self._flush_settings_for(pid):
            return
        try:
            self.mgr.start(pid)
        except Exception as exc:
            self._show_toast("error", f"Could not start the server: {exc}")
        self._refresh_sidebar_stats()
        self.after_idle(lambda: self._refresh_library_cards())

    # ------------------------------------------------------------ profile actions + switching
    def _ask_delete_profile(self, p: dict) -> str | None:
        result = {"mode": None}
        win = tk.Toplevel(self)
        win.title("Delete Server")
        win.configure(bg=GROUND)
        win.resizable(False, False)
        try:
            win.transient(self)
        except tk.TclError:
            pass
        body = tk.Frame(win, bg=GROUND, padx=24, pady=20)
        body.pack(fill="both", expand=True)
        tk.Label(body, text="Delete Server", bg=GROUND, fg=INK, font=FONT_H2, anchor="w").pack(fill="x")
        msg = (f'Delete "{p.get("name", "")}"?\n\n'
               "You can remove only the profile, or also delete every server file on disk.")
        tk.Label(body, text=msg, bg=GROUND, fg=INK_FAINT, font=FONT_SM, justify="left",
                 anchor="w", wraplength=430).pack(fill="x", pady=(10, 18))

        def choose(mode):
            result["mode"] = mode
            try:
                win.grab_release()
            except tk.TclError:
                pass
            win.destroy()

        btns = tk.Frame(body, bg=GROUND)
        btns.pack(fill="x")
        FlatButton(btns, self, "Cancel", lambda: choose(None), kind="ghost", font=FONT_SM_BOLD,
                   padx=12, pady=8).pack(side="right")
        FlatButton(btns, self, "Delete Profile & Files", lambda: choose("files"), kind="danger",
                   font=FONT_SM_BOLD, padx=12, pady=8).pack(side="right", padx=(0, 8))
        FlatButton(btns, self, "Delete Profile Only", lambda: choose("profile"), kind="outline",
                   font=FONT_SM_BOLD, padx=12, pady=8).pack(side="right", padx=(0, 8))
        win.protocol("WM_DELETE_WINDOW", lambda: choose(None))
        win.update_idletasks()
        try:
            x = self.winfo_rootx() + max(0, (self.winfo_width() - win.winfo_reqwidth()) // 2)
            y = self.winfo_rooty() + max(0, (self.winfo_height() - win.winfo_reqheight()) // 2)
            win.geometry(f"+{x}+{y}")
        except tk.TclError:
            pass
        try:
            win.grab_set()
        except tk.TclError:
            pass
        self.wait_window(win)
        return result["mode"]

    def _request_delete_profile(self, pid: str) -> None:
        p = self.profile(pid)
        if not p:
            return
        mode = self._ask_delete_profile(p)
        if mode:
            self._delete_profile(pid, mode)

    @staticmethod
    def _norm_path(path) -> str:
        try:
            return os.path.normcase(str(Path(path).expanduser().resolve()))
        except (OSError, ValueError, RuntimeError):
            return os.path.normcase(os.path.abspath(str(path)))

    @classmethod
    def _is_within(cls, child, parent) -> bool:
        try:
            c = cls._norm_path(child)
            p = cls._norm_path(parent)
            return os.path.commonpath([c, p]) == p
        except (OSError, ValueError):
            return False

    def _delete_profile_files(self, p: dict) -> None:
        pid = p["id"]
        remaining = [q for q in store.list_profiles() if q.get("id") != pid]
        shared_savedirs = {self._norm_path(store.resolve_savedir(q)) for q in remaining}
        shared_dirs = {self._norm_path(q.get("serverDir") or store.DEFAULT_SERVER_DIR) for q in remaining}
        targets: list[Path] = []
        savedir = Path(store.resolve_savedir(p))
        if self._norm_path(savedir) not in shared_savedirs:
            targets.append(savedir)
        targets.extend((store.instance_dir(pid), store.backup_root(pid)))
        srv = str(p.get("serverDir") or "").strip()
        if srv:
            sd = Path(srv)
            custom = (self._norm_path(sd) not in shared_dirs
                      and not self._is_within(sd, store.DEFAULT_SERVER_DIR))
            if custom:
                targets.append(sd)
        seen = set()
        for t in targets:
            key = self._norm_path(t)
            if key in seen:
                continue
            seen.add(key)
            try:
                if t.is_symlink() or t.is_file():
                    t.unlink()
                elif t.is_dir():
                    shutil.rmtree(t, ignore_errors=True)
            except OSError:
                pass

    def _delete_profile(self, pid: str | None = None, mode: str | None = None):
        pid = pid or getattr(self, "_loaded_pid", None) or self.current_id
        p = self.profile(pid)
        if not p:
            return False
        if mode is None:
            mode = self._ask_delete_profile(p)
            if not mode:
                return False
        name = p.get("name") or "Server"
        try:
            self.mgr.forget(pid)
        except Exception:
            pass
        store.remove(pid)
        if mode == "files":
            self._delete_profile_files(p)
        if self.current_id == pid:
            self.current_id = None
        if getattr(self, "_loaded_pid", None) == pid:
            self._loaded_pid = None
        if getattr(self, "_script_pid", None) == pid:
            self._script_pid = None
        self._reload_profiles()
        self._show_toast("info", f"Profile '{name}' deleted" + (" with its server files." if mode == "files" else "."))
        return True

    def _rename_profile(self, pid: str | None = None, event=None) -> None:
        if isinstance(pid, str):
            target = pid
        else:
            target = getattr(self, "_loaded_pid", None) or self.current_id
        p = self.profile(target)
        if not p:
            return
        new = simpledialog.askstring("Rename server", "Server profile name:", initialvalue=p["name"], parent=self)
        if new is None:
            return
        new = new.strip()[:60]
        if not new or new == p["name"]:
            return
        store.update(p["id"], {"name": new})
        self._reload_profiles()
        cur = self.profile(p["id"])
        if cur:
            self._update_settings_info(cur)
            if self._tab_name != "settings":
                self._load_settings_form(cur)
            if p["id"] == getattr(self, "_loaded_pid", None):
                self._refresh_header()
        self._refresh_library_cards()
        self._show_toast("ok", "Profile renamed.")

    def _new_profile(self) -> None:
        if getattr(self, "_loaded_pid", None) and not self._flush_settings_for():
            return
        existing = {p["name"] for p in store.list_profiles()}
        n = len(existing) + 1
        name = f"Valheim Server {n}"
        while name in existing:
            n += 1
            name = f"Valheim Server {n}"
        p = store.create(name)
        self.current_id = p["id"]
        self._loaded_pid = None
        self._filter = "all"
        self._search = ""
        if hasattr(self, "search_var"):
            self.search_var.set("")
        self._style_filters()
        self._update_search_chrome()
        self._load_profiles()
        self._show_tab("settings")
        self._show_toast("info", "Profile created — set it up in Settings, then pick your Online-Fix .zip on the Dashboard.")

    def _show_library(self) -> None:
        if not self._flush_settings_for():
            return
        self._screen = "library"
        try:
            self.library_screen.tkraise()
        except tk.TclError:
            return
        self._refresh_library_cards()

    def _open_server(self, pid: str) -> None:
        p = self.profile(pid)
        if not p:
            return
        if getattr(self, "_loaded_pid", None) != pid and not self._flush_settings_for():
            return
        self.current_id = pid
        if getattr(self, "_loaded_pid", None) != pid:
            self._load_profile_ui(pid)
        self._show_tab("dashboard")

    def _style_tabs(self) -> None:
        for name, row in getattr(self, "tab_btns", {}).items():
            w = getattr(self, "_tab_widgets", {}).get(name)
            if not w:
                continue
            bar, cv, lbl, icon = w
            active = name == self._tab_name
            bg = mix(GRASS, DETAIL_SIDE_BG, 0.10) if active else DETAIL_SIDE_BG
            fg = INK if active else INK_DIM
            ic = MINT if active else INK_FAINT
            row.configure(bg=bg)
            bar.configure(bg=MINT if active else bg)
            lbl.configure(bg=bg, fg=fg)
            cv.configure(bg=bg)
            cv.delete("all")
            self._draw_icon(cv, icon, 0, 0, ic, size=16)

    def _show_tab(self, name: str) -> None:
        if name not in getattr(self, "frames", {}):
            name = "dashboard"
        if getattr(self, "_tab_name", None) == "settings" and name != "settings":
            if not self._flush_settings_for():
                return
        self._tab_name = name
        self._screen = "detail"
        self.detail_screen.tkraise()
        self._style_tabs()
        if hasattr(self, "lbl_tab_title"):
            self.lbl_tab_title.configure(text=TAB_TITLES.get(name, name.title()))
        self.frames[name].tkraise()
        if name == "backups":
            self._refresh_backups()
        elif name == "script":
            self._refresh_script()
        elif name == "dashboard":
            self._refresh_public_card()
        sa = getattr(self, f"{name}_scroll", None)
        if sa is not None:
            sa.scroll_to_top()

    # ------------------------------------------------------------ profile bookkeeping + events
    def _load_profiles(self, select_first: bool = False) -> None:
        self.profiles = store.list_profiles()
        ids = [p["id"] for p in self.profiles]
        if not self.profiles:
            self.current_id = None
            self._loaded_pid = None
            self._script_pid = None
            self._refresh_library_cards()
            return
        cur = self.current_id if self.current_id in ids else ids[0]
        self.current_id = cur
        self._refresh_library_cards()
        if select_first or getattr(self, "_loaded_pid", None) != cur:
            self._load_profile_ui(cur)

    def _reload_profiles(self) -> None:
        cur = self.current_id
        self.profiles = store.list_profiles()
        ids = [p["id"] for p in self.profiles]
        if cur not in ids:
            self.current_id = None
            self._loaded_pid = None
            if self._script_pid not in ids:
                self._script_pid = None
            self._refresh_library_cards()
            self._show_library()
            return
        self.current_id = cur
        p = self.profile(cur)
        if p and self._tab_name != "settings":
            self._load_settings_form(p)
        if p:
            if getattr(self, "_loaded_pid", None) != cur:
                self._load_profile_ui(cur)
            else:
                self._update_direct_rows(p)
                self._update_settings_info(p)
                self._refresh_header()
                self._refresh_steps()
                self._refresh_public_card()
                self._refresh_backups()
                if self._tab_name == "script" and not self._script_dirty:
                    self._load_script(p)
        self._refresh_library_cards()

    def _load_profile_ui(self, pid: str) -> None:
        p = self.profile(pid)
        if not p:
            return
        self.current_id = pid
        self._loaded_pid = pid
        self._load_settings_form(p)
        self._load_console_history(pid)
        self._load_script(p)
        self._update_direct_rows(p)
        self._pub_controls_sig = None
        self._refresh_header()
        self._refresh_public_card()
        self._refresh_steps()
        self._refresh_backups()

    def _sidebar_dot(self, pid: str, status: str = "stopped") -> None:
        self._refresh_sidebar_stats()
        self._refresh_library_cards()

    def _pump(self) -> None:
        try:
            for _ in range(500):
                try:
                    ev = self.q.get_nowait()
                except queue.Empty:
                    break
                try:
                    self._handle_event(ev)
                except Exception:
                    pass
        finally:
            try:
                self._pump_after = self.after(50, self._pump)
            except tk.TclError:
                pass

    def _handle_event(self, ev: dict) -> None:
        t = ev.get("type")
        pid = ev.get("profileId")
        if t == "log":
            if pid == self.current_id and hasattr(self, "console_text"):
                self._append_log(ev.get("stream", "sys"), ev.get("line", ""), ev.get("ts"))
        elif t == "state":
            self._sidebar_dot(pid, ev.get("status", "stopped"))
            if pid == self.current_id:
                self._refresh_header()
                self._refresh_steps()
                self._refresh_public_card()
        elif t == "tunnel":
            if pid == self.current_id:
                self._refresh_public_card()
                self._refresh_header()
        elif t == "toast":
            self._show_toast(ev.get("level", "info"), ev.get("message", ""))
        elif t == "profiles":
            self._reload_profiles()
        elif t == "report":
            self.reports[pid] = ev.get("report")
            if pid == self.current_id:
                self._refresh_steps()
        elif t == "backups-changed":
            if pid == self.current_id:
                self._refresh_backups()

    def _tick(self) -> None:
        try:
            if getattr(self, "_loaded_pid", None):
                self._refresh_header()
        finally:
            try:
                self._tick_after = self.after(1000, self._tick)
            except tk.TclError:
                pass

    # ------------------------------------------------------------ header + actions
    def _refresh_header(self) -> None:
        pid = getattr(self, "_loaded_pid", None)
        prof = self.profile(pid) if pid else None
        if not prof:
            return
        snap = self.mgr.snapshot(pid)
        status = snap["status"]
        if hasattr(self, "lbl_name") and self.lbl_name.cget("text") != prof["name"]:
            self.lbl_name.configure(text=prof["name"])
        if hasattr(self, "lbl_pill"):
            self._apply_pill(self.lbl_pill, status, DETAIL_SIDE_BG)
        if hasattr(self, "lbl_tab_title"):
            self.lbl_tab_title.configure(text=TAB_TITLES.get(self._tab_name, self._tab_name.title()))
        task = snap["task"]
        if task:
            extra = f"Setup task: {task.get('label', '')}"
        elif snap["pid"]:
            extra = (f"PID {snap['pid']}  ·  up {fmt_uptime(time.time() - snap['startedAt'])}  ·  "
                     f"UDP {prof['port']}  ·  world '{prof['worldName']}'")
        elif status == "crashed":
            ec = snap.get("exitCode")
            extra = ("Crashed" + (f" (exit code {ec})" if ec is not None else "")
                     + f"  ·  UDP {prof['port']}")
        else:
            saved = self._short_path(store.resolve_savedir(prof))
            extra = f"UDP {prof['port']}  ·  world '{prof['worldName']}'  ·  saved in {saved}"
        if hasattr(self, "lbl_pid") and self.lbl_pid.cget("text") != extra:
            self.lbl_pid.configure(text=extra)
        busy = task is not None
        if hasattr(self, "btn_start"):
            self._enable_btn(self.btn_start, status in ("stopped", "crashed") and not busy and not snap["busy"])
            self._enable_btn(self.btn_stop, status in ("starting", "running") and not busy)
            self._enable_btn(self.btn_restart, status in ("starting", "running") and not busy)
            self._enable_btn(self.btn_kill, (status in ("starting", "running", "stopping") and not busy)
                             or (status == "crashed" and snap["busy"]))

    def _act_start(self) -> None:
        pid = getattr(self, "_loaded_pid", None)
        if pid and self._flush_settings_for(pid):
            self.mgr.start(pid)

    def _act_stop(self) -> None:
        pid = getattr(self, "_loaded_pid", None)
        if pid:
            self.mgr.stop(pid)

    def _act_restart(self) -> None:
        pid = getattr(self, "_loaded_pid", None)
        if pid and self._flush_settings_for(pid):
            self.mgr.restart(pid)

    def _act_kill(self) -> None:
        pid = getattr(self, "_loaded_pid", None)
        if pid:
            self.mgr.kill(pid)

    def _choose_zip(self) -> None:
        pid = getattr(self, "_loaded_pid", None)
        p = self.profile(pid)
        if not p:
            return
        if not self._flush_settings_for(pid):
            return
        p = self.profile(pid) or p
        snap = self.mgr.snapshot(pid)
        if snap["task"]:
            self.mgr.cancel_task(pid)
            return
        if snap["status"] in ("starting", "running", "stopping"):
            self._show_toast("error", "Stop the server before applying the Online-Fix .zip.")
            return
        initial = None
        if p.get("fixZip"):
            try:
                d = Path(p["fixZip"]).parent
                if d.is_dir():
                    initial = str(d)
            except OSError:
                pass
        path = filedialog.askopenfilename(
            parent=self, title="Choose the Online-Fix Valheim .zip",
            initialdir=initial, filetypes=[("Zip archives", "*.zip"), ("All files", "*.*")],
        )
        if path:
            self.mgr.setup_from_zip(pid, path)

    def _cancel_task(self) -> None:
        pid = getattr(self, "_loaded_pid", None)
        if pid:
            self.mgr.cancel_task(pid)

    def _backup_now(self) -> None:
        pid = getattr(self, "_loaded_pid", None)
        p = self.profile(pid)
        if not p:
            return

        def work() -> None:
            try:
                meta = store.create_backup(p, "manual")
                try:
                    store.prune_backups(p, 8)
                except Exception:
                    pass
                self.q.put({"type": "toast", "level": "ok", "message": f"Backup created: {meta['name']}"})
            except Exception as exc:
                self.q.put({"type": "toast", "level": "error", "message": f"Backup failed: {exc}"})
            self.q.put({"type": "backups-changed", "profileId": pid})

        threading.Thread(target=work, name="vb-backup", daemon=True).start()

    def _open_path(self, path: Path | str) -> None:
        p = Path(path)
        try:
            p.mkdir(parents=True, exist_ok=True)
            os.startfile(str(p))  # noqa: S606 - Windows shell open
        except Exception as exc:
            self._show_toast("error", f"Could not open {p}: {exc}")

    # ------------------------------------------------------------ detail (server workspace)
    def _build_detail(self) -> None:
        scr = self.detail_screen
        scr.grid_rowconfigure(0, weight=1)
        scr.grid_columnconfigure(2, weight=1)
        side = self._build_detail_sidebar(scr)
        side.grid(row=0, column=0, sticky="nsew")
        tk.Frame(scr, bg=mix("#ffffff", DETAIL_SIDE_BG, 0.10), width=1).grid(row=0, column=1, sticky="ns")
        main = tk.Frame(scr, bg=GROUND)
        main.grid(row=0, column=2, sticky="nsew")
        main.grid_columnconfigure(0, weight=1)
        main.grid_rowconfigure(1, weight=1)
        self.detail_main = main
        # header
        hdr = tk.Frame(main, bg=GROUND)
        hdr.grid(row=0, column=0, sticky="ew")
        hrow = tk.Frame(hdr, bg=GROUND)
        hrow.pack(fill="x", padx=28, pady=(20, 6))
        self.lbl_tab_title = tk.Label(hrow, text=TAB_TITLES.get(self._tab_name, "Dashboard"), bg=GROUND,
                                      fg=INK, font=FONT_H1, anchor="w")
        self.lbl_tab_title.pack(side="left")
        btns = tk.Frame(hrow, bg=GROUND)
        btns.pack(side="right")
        self.btn_kill = self._mk_btn(btns, "Force kill", self._act_kill, kind="danger", small=True, pad=(12, 7))
        self.btn_kill.pack(side="right")
        self.btn_restart = self._mk_btn(btns, "Restart", self._act_restart, kind="ghost", small=True, pad=(12, 7))
        self.btn_restart.pack(side="right", padx=(0, 6))
        self.btn_stop = self._mk_btn(btns, "Stop", self._act_stop, kind="ghost", small=True, pad=(12, 7))
        self.btn_stop.pack(side="right", padx=(0, 6))
        self.btn_start = self._mk_btn(btns, "Start", self._act_start, kind="accent", small=True, pad=(14, 7))
        self.btn_start.pack(side="right", padx=(0, 6))
        self.lbl_pid = tk.Label(hdr, text="", bg=GROUND, fg=INK_FAINT, font=FONT_SM, anchor="w")
        self.lbl_pid.pack(fill="x", padx=28, pady=(0, 14))
        tk.Frame(hdr, bg=LINE, height=1).pack(fill="x")
        # content frames
        self.content = tk.Frame(main, bg=GROUND)
        self.content.grid(row=1, column=0, sticky="nsew", padx=28, pady=(18, 20))
        self.content.grid_columnconfigure(0, weight=1)
        self.content.grid_rowconfigure(0, weight=1)
        self.frames: dict[str, tk.Frame] = {}
        for name in ("dashboard", "console", "settings", "script", "backups"):
            holder = tk.Frame(self.content, bg=GROUND)
            holder.grid(row=0, column=0, sticky="nsew")
            self.frames[name] = holder
        # dashboard (scrollable)
        dash_sa = ScrollArea(self.frames["dashboard"], bg=GROUND)
        dash_sa.pack(fill="both", expand=True)
        self.dashboard_scroll = dash_sa
        self._build_dashboard(dash_sa.body)
        # console
        self._build_console(self.frames["console"])
        # settings (scrollable)
        set_sa = ScrollArea(self.frames["settings"], bg=GROUND)
        set_sa.pack(fill="both", expand=True)
        self.settings_scroll = set_sa
        self._build_settings(set_sa.body)
        # script + backups
        self._build_script(self.frames["script"])
        self._build_backups(self.frames["backups"])
        self.frames[self._tab_name].tkraise()

    def _build_detail_sidebar(self, parent) -> tk.Frame:
        side = tk.Frame(parent, bg=DETAIL_SIDE_BG, width=240)
        side.grid_propagate(False)
        side.pack_propagate(False)
        side.grid_columnconfigure(0, weight=1)
        side.grid_rowconfigure(1, weight=1)
        top = tk.Frame(side, bg=DETAIL_SIDE_BG)
        top.grid(row=0, column=0, sticky="ew")
        back_wrap = tk.Frame(top, bg=DETAIL_SIDE_BG)
        back_wrap.pack(fill="x", padx=14, pady=(14, 4))
        self.btn_back = FlatButton(back_wrap, self, "Back to Library", self._show_library, kind="ghost",
                                   icon="back", icon_size=14, font=FONT_SM, padx=10, pady=7)
        self.btn_back.pack(anchor="w")
        pblock = tk.Frame(top, bg=DETAIL_SIDE_BG)
        pblock.pack(fill="x", padx=14, pady=(8, 8))
        logo = tk.Canvas(pblock, width=72, height=72, bg=DETAIL_SIDE_BG, highlightthickness=0, bd=0)
        logo.pack()
        self._draw_logo(logo, 36, 37, 27)
        self.lbl_name = tk.Label(pblock, text="", bg=DETAIL_SIDE_BG, fg=INK, font=FONT_CARD,
                                 anchor="center", justify="center", wraplength=196, cursor="hand2")
        self.lbl_name.pack(pady=(8, 6))
        self.lbl_name.bind("<Double-Button-1>", self._rename_profile)
        self.lbl_pill = self._mk_pill(pblock, "stopped", DETAIL_SIDE_BG)
        self.lbl_pill.pack()
        nav = tk.Frame(side, bg=DETAIL_SIDE_BG)
        nav.grid(row=1, column=0, sticky="new", padx=10, pady=(10, 4))
        self.tab_btns: dict[str, tk.Frame] = {}
        self._tab_widgets: dict[str, tuple] = {}
        for name, label, icon in TAB_NAV:
            row = tk.Frame(nav, bg=DETAIL_SIDE_BG, cursor="hand2")
            row.pack(fill="x", pady=(0, 3))
            row.grid_columnconfigure(2, weight=1)
            bar = tk.Frame(row, bg=DETAIL_SIDE_BG, width=3, bd=0)
            bar.grid(row=0, column=0, sticky="ns", padx=(0, 5), pady=5)
            bar.grid_propagate(False)
            cv = tk.Canvas(row, width=16, height=16, bg=DETAIL_SIDE_BG, highlightthickness=0, bd=0, cursor="hand2")
            cv.grid(row=0, column=1, padx=(8, 10), pady=10)
            lbl = tk.Label(row, text=label, bg=DETAIL_SIDE_BG, fg=INK_DIM, font=FONT_NAV, anchor="w", cursor="hand2")
            lbl.grid(row=0, column=2, sticky="ew", padx=(0, 10), pady=9)
            self.tab_btns[name] = row
            self._tab_widgets[name] = (bar, cv, lbl, icon)
            for w in (row, cv, lbl):
                w.bind("<Button-1>", lambda _e, n=name: (self._show_tab(n), "break")[1])
                w.bind("<Enter>", lambda _e, n=name: self._hover_tab(n, True))
                w.bind("<Leave>", lambda _e, n=name: self._hover_tab(n, False))
        foot = tk.Frame(side, bg=DETAIL_SIDE_BG)
        foot.grid(row=2, column=0, sticky="sew")
        tk.Frame(foot, bg=LINE, height=1).pack(fill="x")
        tk.Label(foot, text=f"ValheimBench v{APP_VERSION}", bg=DETAIL_SIDE_BG, fg=INK_FAINT,
                 font=FONT_XS, anchor="w").pack(fill="x", padx=20, pady=14)
        return side

    def _hover_tab(self, name: str, inside: bool) -> None:
        if name == self._tab_name:
            return
        w = getattr(self, "_tab_widgets", {}).get(name)
        row = getattr(self, "tab_btns", {}).get(name)
        if not w or row is None:
            return
        bar, cv, lbl, icon = w
        bg = mix("#ffffff", DETAIL_SIDE_BG, 0.05) if inside else DETAIL_SIDE_BG
        fg = INK if inside else INK_DIM
        ic = INK_DIM if inside else INK_FAINT
        row.configure(bg=bg)
        bar.configure(bg=bg)
        lbl.configure(bg=bg, fg=fg)
        cv.configure(bg=bg)
        cv.delete("all")
        self._draw_icon(cv, icon, 0, 0, ic, size=16)

    # ------------------------------------------------------------ dashboard
    def _build_dashboard(self, f: tk.Frame) -> None:
        f.grid_columnconfigure(0, weight=1)
        # public address card
        card = self._mk_card(f)
        card.grid(row=0, column=0, sticky="ew")
        card.grid_columnconfigure(0, weight=1)
        inner = tk.Frame(card, bg=PANEL)
        inner.grid(row=0, column=0, sticky="ew", padx=18, pady=14)
        inner.grid_columnconfigure(0, weight=1)
        head = tk.Frame(inner, bg=PANEL)
        head.grid(row=0, column=0, sticky="ew")
        head.grid_columnconfigure(0, weight=1)
        left = tk.Frame(head, bg=PANEL)
        left.grid(row=0, column=0, sticky="w")
        tk.Label(left, text="PUBLIC ADDRESS", bg=PANEL, fg=INK_FAINT, font=FONT_SECTION).pack(anchor="w")
        tk.Label(left, text="Friends anywhere join with this address — no port forwarding, works behind CGNAT.",
                 bg=PANEL, fg=INK, font=FONT_SM).pack(anchor="w", pady=(3, 0))
        self.pub_chip = tk.Label(head, text="NOT LINKED", bg=mix("#ffffff", PANEL, 0.05), fg=INK_FAINT,
                                 font=(self._sans_family, 8, "bold"), padx=10, pady=4,
                                 highlightthickness=1, highlightbackground=mix("#ffffff", PANEL, 0.08), bd=0)
        self.pub_chip.grid(row=0, column=1, sticky="e")
        addr_row = tk.Frame(inner, bg=PANEL)
        addr_row.grid(row=1, column=0, sticky="ew", pady=(12, 4))
        addr_row.grid_columnconfigure(0, weight=1)
        box = tk.Frame(addr_row, bg=FIELD, highlightbackground=LINE, highlightthickness=1)
        box.grid(row=0, column=0, sticky="ew")
        self.pub_addr = tk.Label(box, text="—", bg=FIELD, fg=INK_FAINT, font=FONT_ADDR, anchor="w", padx=14, pady=8)
        self.pub_addr.pack(fill="x")
        self.btn_pub_copy = self._mk_btn(addr_row, "Copy address", self._copy_pub, kind="accent", pad=(16, 10))
        self.btn_pub_copy.grid(row=0, column=1, sticky="ns", padx=(10, 0))
        self.pub_sub = tk.Label(inner, text="", bg=PANEL, fg=INK_FAINT, font=FONT_SM, anchor="w",
                                justify="left", wraplength=720)
        self.pub_sub.grid(row=2, column=0, sticky="ew", pady=(4, 0))
        self.pub_controls = tk.Frame(inner, bg=PANEL)
        self.pub_controls.grid(row=3, column=0, sticky="ew", pady=(10, 0))
        # setup steps card
        card2 = self._mk_card(f)
        card2.grid(row=1, column=0, sticky="ew", pady=(12, 0))
        card2.grid_columnconfigure(0, weight=1)
        s2 = tk.Frame(card2, bg=PANEL)
        s2.grid(row=0, column=0, sticky="ew", padx=18, pady=12)
        s2.grid_columnconfigure(0, weight=1)
        shead = tk.Frame(s2, bg=PANEL)
        shead.grid(row=0, column=0, sticky="ew")
        tk.Label(shead, text="SETUP", bg=PANEL, fg=INK_FAINT, font=FONT_SECTION).pack(side="left")
        tk.Label(shead, text="Fully automatic — you only pick the Online-Fix .zip.", bg=PANEL, fg=INK_FAINT,
                 font=FONT_SM).pack(side="left", padx=(10, 0))
        cols = tk.Frame(s2, bg=PANEL)
        cols.grid(row=1, column=0, sticky="ew", pady=(10, 0))
        for c in range(3):
            cols.grid_columnconfigure(c, weight=1, uniform="steps")
        self._step_widgets = {}
        self._step_col(cols, 0, "1 · Dedicated server")
        self._step_col(cols, 1, "2 · Online-Fix files")
        self._step_col(cols, 2, "3 · Launch")
        self.step1_box, self.step1_state, self.step1_detail = self._step_widgets[0]
        self.step2_box, self.step2_state, self.step2_detail = self._step_widgets[1]
        self.step3_box, self.step3_state, self.step3_detail = self._step_widgets[2]
        zrow = tk.Frame(self.step2_box, bg=PANEL)
        zrow.grid(row=3, column=0, sticky="w", pady=(8, 0))
        self.btn_zip = self._mk_btn(zrow, "Choose Online-Fix .zip…", self._choose_zip, kind="accent",
                                    small=True, pad=(12, 6))
        self.btn_zip.pack(side="left")
        task_bg = mix(GOLD, PANEL, 0.10)
        self.task_bar = tk.Frame(s2, bg=task_bg, highlightthickness=1,
                                 highlightbackground=mix(GOLD, PANEL, 0.20), bd=0)
        self.lbl_task = tk.Label(self.task_bar, text="", bg=task_bg, fg=GOLD, font=FONT_SM, anchor="w")
        self.lbl_task.pack(side="left", padx=(10, 8), pady=6)
        self.btn_task_cancel = self._mk_btn(self.task_bar, "Cancel", self._cancel_task, kind="ghost", small=True, pad=(10, 4))
        self.btn_task_cancel.configure(bg=task_bg, activebackground=mix(GOLD, PANEL, 0.18))
        self.btn_task_cancel.pack(side="right", padx=6, pady=4)
        self.task_bar.grid(row=2, column=0, sticky="ew", pady=(8, 0))
        self.task_bar.grid_remove()
        # bottom row: direct connect + quick actions
        bottom = tk.Frame(f, bg=GROUND)
        bottom.grid(row=2, column=0, sticky="ew", pady=(12, 0))
        bottom.grid_columnconfigure(0, weight=3, uniform="b")
        bottom.grid_columnconfigure(1, weight=2, uniform="b")
        dcard = self._mk_card(bottom)
        dcard.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        dcard.grid_columnconfigure(0, weight=1)
        din = tk.Frame(dcard, bg=PANEL)
        din.grid(row=0, column=0, sticky="ew", padx=18, pady=12)
        din.grid_columnconfigure(0, weight=1)
        tk.Label(din, text="DIRECT CONNECT", bg=PANEL, fg=INK_FAINT, font=FONT_SECTION).grid(row=0, column=0, sticky="w")
        tk.Label(din, text="Valheim → Join Game → Join IP — paste an address:port.", bg=PANEL, fg=INK_FAINT,
                 font=FONT_SM).grid(row=1, column=0, sticky="w", pady=(2, 6))
        self.d_rows: dict[str, tuple[tk.Label, tk.Button]] = {}
        self.d_values: dict[str, str] = {}
        for r, (key, title) in enumerate((("local", "This PC"), ("lan", "LAN / VPN"), ("public", "Public (playit.gg)"))):
            row = tk.Frame(din, bg=PANEL)
            row.grid(row=2 + r, column=0, sticky="ew", pady=2)
            row.grid_columnconfigure(1, weight=1)
            tk.Label(row, text=title, bg=PANEL, fg=INK_FAINT, font=FONT_SM, width=17, anchor="w").grid(row=0, column=0, sticky="w")
            val = tk.Label(row, text="", bg=PANEL, fg=INK, font=FONT_MONO, anchor="w")
            val.grid(row=0, column=1, sticky="w")
            cp = self._mk_btn(row, "Copy", lambda k=key: self._copy(self.d_values.get(k, "")), kind="ghost",
                              small=True, pad=(10, 3))
            cp.grid(row=0, column=2, sticky="e")
            self.d_rows[key] = (val, cp)
        qcard = self._mk_card(bottom)
        qcard.grid(row=0, column=1, sticky="nsew")
        qcard.grid_columnconfigure(0, weight=1)
        qin = tk.Frame(qcard, bg=PANEL)
        qin.grid(row=0, column=0, sticky="ew", padx=16, pady=12)
        qin.grid_columnconfigure(0, weight=1, uniform="qa")
        qin.grid_columnconfigure(1, weight=1, uniform="qa")
        tk.Label(qin, text="QUICK ACTIONS", bg=PANEL, fg=INK_FAINT, font=FONT_SECTION).grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 6))
        actions = (
            ("Open server folder", self._open_server_dir),
            ("Open logs folder", self._open_logs_dir),
            ("Open save folder", self._open_save_dir),
            ("Open backups", self._open_backups_dir),
            ("Back up world now", self._backup_now),
            ("Copy LAN address", lambda: self._copy(self.d_values.get("lan", ""))),
        )
        for i, (label, cmd) in enumerate(actions):
            b = self._mk_btn(qin, label, cmd, kind="ghost", small=True, pad=(6, 7))
            b.grid(row=1 + i // 2, column=i % 2, sticky="ew", padx=2, pady=2)

    def _step_col(self, parent, col, heading):
        box = tk.Frame(parent, bg=PANEL)
        box.grid(row=0, column=col, sticky="nsew", padx=(0 if col == 0 else 12, 0))
        box.grid_columnconfigure(0, weight=1)
        tk.Label(box, text=heading, bg=PANEL, fg=INK, font=FONT_BOLD).grid(row=0, column=0, sticky="w")
        state = tk.Label(box, text="", bg=PANEL, fg=INK_FAINT, font=(self._sans_family, 10, "bold"), anchor="w")
        state.grid(row=1, column=0, sticky="w", pady=(4, 0))
        detail = tk.Label(box, text="", bg=PANEL, fg=INK_FAINT, font=FONT_SM, anchor="w", justify="left", wraplength=220)
        detail.grid(row=2, column=0, sticky="w", pady=(2, 0))
        self._step_widgets[col] = (box, state, detail)
        return state

    def _update_direct_rows(self, p: dict) -> None:
        if not hasattr(self, "d_rows"):
            return
        port = p["port"]
        st = self.mgr.playit_state(p["id"])
        pub = st.get("address") or ""
        self.d_values = {"local": f"127.0.0.1:{port}", "lan": f"{lan_ip()}:{port}", "public": pub}
        for key, text in (("local", self.d_values["local"]),
                          ("lan", self.d_values["lan"]),
                          ("public", pub or "Not linked yet — use playit.gg above")):
            val, btn = self.d_rows[key]
            val.configure(text=text, fg=INK if (key != "public" or pub) else DIM)
            self._enable_btn(btn, bool(self.d_values[key]))

    def _refresh_public_card(self) -> None:
        pid = getattr(self, "_loaded_pid", None)
        p = self.profile(pid) if pid else None
        if not p:
            return
        st = self.mgr.playit_state(pid)
        linked, linking, ts, active, err = st["linked"], st["linking"], st["status"], st["serverActive"], st["error"]
        if linking:
            chip = ("LINKING…", mix(DIAMOND, PANEL, 0.14), DIAMOND)
        elif not linked:
            chip = ("NOT LINKED", mix("#ffffff", PANEL, 0.05), INK_FAINT)
        elif ts == "online":
            chip = ("ONLINE", mix(GRASS, PANEL, 0.14), ACCENT_TEXT)
        elif ts == "starting":
            chip = ("STARTING…", mix(GOLD, PANEL, 0.14), GOLD)
        elif ts == "error":
            chip = ("ERROR", mix(REDSTONE, PANEL, 0.14), RED_SOFT)
        elif active:
            chip = ("READY", mix(DIAMOND, PANEL, 0.14), DIAMOND)
        else:
            chip = ("OFFLINE", mix("#ffffff", PANEL, 0.05), INK_FAINT)
        self.pub_chip.configure(text=chip[0], bg=chip[1], fg=chip[2])
        addr = st["address"]
        if addr:
            self.pub_addr.configure(text=addr, fg=INK if ts == "online" else INK_DIM)
            self._enable_btn(self.btn_pub_copy, True)
        else:
            self.pub_addr.configure(text="Not created yet", fg=DIM)
            self._enable_btn(self.btn_pub_copy, False)
        if linking:
            sub = "Approve the link in your browser — this page updates by itself when you're done."
        elif not linked:
            sub = ("playit.gg is free: one click links this PC, then the server gets a permanent address "
                   "(like name.gl.at.ply.gg:12345). Friends paste it into Valheim → Join Game → Join IP.")
        elif ts == "online":
            sub = (f"Live on UDP {p['port']} (this PC). Friends paste the address above into Valheim → Join Game → Join IP. "
                   "The address stays the same between sessions.")
        elif ts == "starting":
            sub = "Setting up the tunnel with playit.gg…"
        elif ts == "error":
            sub = f"Tunnel problem: {err}"
        elif active:
            sub = "Server is up but not shared yet — turn on the public address below."
        else:
            sub = ("Start the server and the public address comes online automatically "
                   "(when 'Start with the server' is on).")
        self.pub_sub.configure(text=sub)
        self._rebuild_pub_controls(st, p)
        self._update_direct_rows(p)

    def _rebuild_pub_controls(self, st: dict, p: dict) -> None:
        sig = (st["linked"], st["linking"], st["status"], st["serverActive"],
               bool(p.get("tunnelAuto", True)), st["claim_url"])
        if sig == self._pub_controls_sig:
            return
        self._pub_controls_sig = sig
        c = self.pub_controls
        for w in c.winfo_children():
            w.destroy()
        if st["linking"]:
            url = st["claim_url"] or ""
            tk.Label(c, text="Open this page and approve this PC:", bg=PANEL, fg=INK, font=FONT_SM).pack(side="left")
            if url:
                l = tk.Label(c, text=url, bg=PANEL, fg=DIAMOND, font=FONT_MONO, cursor="hand2")
                l.pack(side="left", padx=(8, 8))
                l.bind("<Button-1>", lambda _e, u=url: self._open_url_safe(u))
            self._mk_btn(c, "Open browser again", self._reopen_claim, kind="ghost", small=True).pack(side="left", padx=(4, 0))
            self._mk_btn(c, "Cancel", self.mgr.cancel_link, kind="ghost", small=True).pack(side="left", padx=(6, 0))
        elif not st["linked"]:
            self._mk_btn(c, "Link playit.gg", self._link_playit, kind="accent", small=True).pack(side="left")
            tk.Label(c, text="Free · opens playit.gg in your browser — approve once, done.", bg=PANEL,
                     fg=INK_FAINT, font=FONT_SM).pack(side="left", padx=(12, 0))
        else:
            status = st["status"]
            on = status in ("starting", "online")
            if on:
                btn = self._mk_btn(c, "Turn off public address", self._toggle_tunnel, kind="ghost", small=True)
            elif status == "error" or st["serverActive"]:
                btn = self._mk_btn(c, "Retry tunnel" if status == "error" else "Turn on public address",
                                   self._toggle_tunnel, kind="accent", small=True)
            else:
                btn = self._mk_btn(c, "Turn on public address", self._toggle_tunnel, kind="accent", small=True)
                self._enable_btn(btn, False)
            btn.pack(side="left")
            self.var_tunnel_auto = tk.BooleanVar(value=bool(p.get("tunnelAuto", True)))
            cb = tk.Checkbutton(c, text="Start with the server", variable=self.var_tunnel_auto,
                                command=self._save_tunnel_auto, bg=PANEL, fg=INK, activebackground=PANEL,
                                activeforeground=INK, selectcolor=FIELD, highlightthickness=0, bd=0,
                                font=FONT_SM, cursor="hand2")
            cb.pack(side="left", padx=(16, 0))
            if not st["serverActive"] and status == "off":
                tk.Label(c, text="(start the server first)", bg=PANEL, fg=INK_FAINT, font=FONT_SM).pack(side="left", padx=(8, 0))
            unl = tk.Button(c, text="Unlink playit.gg", command=self._confirm_unlink, bg=PANEL, fg=INK_FAINT,
                            activebackground=PANEL, activeforeground="#fecaca", relief="flat", bd=0,
                            highlightthickness=0, cursor="hand2", font=(self._sans_family, 9, "underline"),
                            padx=4, pady=2)
            unl.pack(side="right")

    def _open_url_safe(self, url: str) -> None:
        try:
            self.mgr._open_url(url)
        except Exception:
            pass

    def _copy_pub(self) -> None:
        pid = getattr(self, "_loaded_pid", None)
        if pid:
            addr = self.mgr.playit_state(pid).get("address") or ""
            self._copy(addr)

    def _link_playit(self) -> None:
        self.mgr.link_playit()

    def _reopen_claim(self) -> None:
        pid = getattr(self, "_loaded_pid", None)
        if pid:
            url = self.mgr.playit_state(pid).get("claim_url") or ""
            if url:
                self._open_url_safe(url)

    def _toggle_tunnel(self) -> None:
        pid = getattr(self, "_loaded_pid", None)
        if not pid:
            return
        st = self.mgr.playit_state(pid)
        if st["status"] in ("starting", "online"):
            self.mgr.stop_tunnel(pid)
        else:
            self.mgr.start_tunnel(pid)

    def _save_tunnel_auto(self) -> None:
        pid = getattr(self, "_loaded_pid", None)
        if not pid:
            return
        val = bool(self.var_tunnel_auto.get())
        store.update(pid, {"tunnelAuto": val})
        self._reload_profiles()
        if val:
            st = self.mgr.playit_state(pid)
            if st["linked"] and st["serverActive"] and st["status"] in ("off", "error"):
                self.mgr.start_tunnel(pid)

    def _confirm_unlink(self) -> None:
        if not messagebox.askyesno("Unlink playit.gg",
                                   "Unlink playit.gg from this app?\n\nThe public address stops (the server keeps running). "
                                   "You can link again at any time.", parent=self):
            return
        self.mgr.unlink_playit()

    def _refresh_steps(self) -> None:
        pid = getattr(self, "_loaded_pid", None)
        p = self.profile(pid) if pid else None
        if not p:
            return
        snap = self.mgr.snapshot(pid)
        status = snap["status"]
        task = snap["task"]
        task_label = (task or {}).get("label", "") if task else ""
        low = task_label.lower()
        sdir = Path(p.get("serverDir") or store.DEFAULT_SERVER_DIR)
        data_ok = any((sdir / n).is_dir() for n in ("valheim_server_Data", "valheim_Data", "valheim_dedicated_data"))
        exe_ok = (sdir / SERVER_EXE).is_file() and data_ok
        installing_now = bool(task) and ("steamcmd" in low or "installing valheim" in low)
        if exe_ok:
            self.step1_state.configure(text="Installed", fg=GREEN)
            self.step1_detail.configure(text=str(sdir))
        elif installing_now:
            self.step1_state.configure(text="Installing…", fg=BLUE)
            self.step1_detail.configure(text="SteamCMD is downloading app 896660 (beta default_old). This is automatic — grab a coffee.")
        else:
            self.step1_state.configure(text="Not installed yet", fg=INK_FAINT)
            self.step1_detail.configure(text="Nothing to download yourself: SteamCMD is fetched and the server (app 896660, -beta default_old) installs when you pick the .zip.")
        report_lines = p.get("fixReport") or []
        applied = bool(p.get("fixAppliedAt"))
        if task and not installing_now:
            self.step2_state.configure(text="Applying…", fg=BLUE)
            self.step2_detail.configure(text="Extracting the Online-Fix archive, copying files and linking the Managed folder.")
        elif applied:
            summary = report_lines[-1] if report_lines else ""
            self.step2_state.configure(text="Applied", fg=GREEN)
            self.step2_detail.configure(text=f"{fmt_when(p['fixAppliedAt'])} · {summary}" if summary else fmt_when(p["fixAppliedAt"]))
        elif task:
            self.step2_state.configure(text="Queued", fg=INK_FAINT)
            self.step2_detail.configure(text="The Online-Fix files are applied right after the server finishes installing.")
        else:
            self.step2_state.configure(text="Not applied yet", fg=INK_FAINT)
            self.step2_detail.configure(text="Choose the Online-Fix Valheim .zip you downloaded — everything else happens by itself.")
        if status == "running":
            self.step3_state.configure(text="Running", fg=GREEN)
            self.step3_detail.configure(text=f"Up {fmt_uptime(time.time() - snap['startedAt'])} · UDP {p['port']} · world '{p['worldName']}'")
        elif status == "starting":
            self.step3_state.configure(text="Starting…", fg=GOLD)
            self.step3_detail.configure(text="Waiting for the server to come up. Steam opens automatically if it isn't running.")
        elif status == "stopping":
            self.step3_state.configure(text="Stopping…", fg=GOLD)
            self.step3_detail.configure(text="Saving the world and shutting down cleanly.")
        elif status == "crashed":
            self.step3_state.configure(text="Crashed", fg=RED)
            self.step3_detail.configure(text="Check the Console tab. Auto-restart kicks in if it is enabled in Settings.")
        elif status == "installing":
            self.step3_state.configure(text="Waiting for setup", fg=INK_FAINT)
            self.step3_detail.configure(text="Launch becomes available as soon as setup finishes.")
        else:
            self.step3_state.configure(text="Stopped", fg=INK_FAINT)
            self.step3_detail.configure(text=f"Press Start above. World backs up first, then the server launches on UDP {p['port']}.")
        active = status in ("starting", "running", "stopping")
        if task:
            self._enable_btn(self.btn_zip, False)
            self.btn_zip.configure(text="Setting up…")
        else:
            self.btn_zip.configure(text="Re-apply .zip…" if applied else "Choose Online-Fix .zip…")
            self._enable_btn(self.btn_zip, not active)
        if task:
            detail = task.get("detail") or ""
            self.lbl_task.configure(text=f"{task_label}   {detail}".strip())
            self.task_bar.grid()
        else:
            self.task_bar.grid_remove()

    def _open_server_dir(self) -> None:
        p = self.profile(getattr(self, "_loaded_pid", None))
        if p:
            self._open_path(p.get("serverDir") or store.DEFAULT_SERVER_DIR)

    def _open_logs_dir(self) -> None:
        pid = getattr(self, "_loaded_pid", None)
        if pid:
            self._open_path(store.logs_dir(pid))

    def _open_save_dir(self) -> None:
        p = self.profile(getattr(self, "_loaded_pid", None))
        if p:
            self._open_path(store.resolve_savedir(p))

    def _open_backups_dir(self) -> None:
        pid = getattr(self, "_loaded_pid", None)
        if pid:
            self._open_path(store.backup_root(pid))

    # ------------------------------------------------------------ console
    def _build_console(self, f: tk.Frame) -> None:
        f.grid_columnconfigure(0, weight=1)
        f.grid_rowconfigure(1, weight=1)
        bar = tk.Frame(f, bg=GROUND)
        bar.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        tk.Label(bar, text="CONSOLE", bg=GROUND, fg=INK_FAINT, font=FONT_SECTION).pack(side="left")
        tk.Label(bar, text="Live server output, SteamCMD and playit.gg messages.", bg=GROUND, fg=INK_FAINT,
                 font=FONT_SM).pack(side="left", padx=(10, 0))
        self.var_autoscroll = tk.BooleanVar(value=True)
        cb = tk.Checkbutton(bar, text="Auto-scroll", variable=self.var_autoscroll, bg=GROUND, fg=INK_FAINT,
                            activebackground=GROUND, activeforeground=INK, selectcolor=PANEL,
                            highlightthickness=0, bd=0, font=FONT_SM, cursor="hand2")
        cb.pack(side="right")
        self._mk_btn(bar, "Clear view", self._clear_console_view, kind="ghost", small=True).pack(side="right", padx=(0, 10))
        wrap = tk.Frame(f, bg=PANEL, highlightbackground=LINE, highlightthickness=1)
        wrap.grid(row=1, column=0, sticky="nsew")
        wrap.grid_columnconfigure(0, weight=1)
        wrap.grid_rowconfigure(0, weight=1)
        self.console_text = tk.Text(wrap, bg="#070b0a", fg="#d7e2dd", font=FONT_MONO, relief="flat",
                                    bd=0, highlightthickness=0, insertbackground=INK, wrap="word",
                                    state="disabled", padx=12, pady=10, selectbackground="#173029")
        self.console_text.grid(row=0, column=0, sticky="nsew")
        sb = ttk.Scrollbar(wrap, orient="vertical", command=self.console_text.yview, style="Dark.Vertical.TScrollbar")
        sb.grid(row=0, column=1, sticky="ns")
        self.console_text.configure(yscrollcommand=sb.set)
        for tag, colr in STREAM_COLORS.items():
            self.console_text.tag_configure(tag, foreground=colr)
        sendbar = tk.Frame(f, bg=GROUND)
        sendbar.grid(row=2, column=0, sticky="ew", pady=(8, 0))
        sendbar.grid_columnconfigure(1, weight=1)
        tk.Label(sendbar, text="Command", bg=GROUND, fg=INK_FAINT, font=FONT_SM).grid(row=0, column=0, padx=(0, 8))
        self.cmd_entry = tk.Entry(sendbar, bg=FIELD, fg=INK, insertbackground=INK, relief="flat",
                                  highlightthickness=1, highlightbackground=LINE, highlightcolor=GRASS, font=FONT_MONO)
        self.cmd_entry.grid(row=0, column=1, sticky="ew", ipady=6)
        self.cmd_entry.bind("<Return>", self._send_command)
        self.cmd_entry.bind("<Up>", self._cmd_prev)
        self.cmd_entry.bind("<Down>", self._cmd_next)
        self._mk_btn(sendbar, "Send", self._send_command, kind="accent", small=True, pad=(16, 7)).grid(row=0, column=2, padx=(8, 0))
        tk.Label(f, text="Server console commands: save, exit, kick <player>, ban <player>, say <message> …   Use ↑ / ↓ for history.",
                 bg=GROUND, fg=DIM, font=FONT_XS).grid(row=3, column=0, sticky="w", pady=(6, 0))

    def _clear_console_view(self) -> None:
        self.console_text.configure(state="normal")
        self.console_text.delete("1.0", tk.END)
        self.console_text.configure(state="disabled")

    def _console_insert(self, stamp: str, stream: str, line: str) -> None:
        tag = stream if stream in STREAM_COLORS else "sys"
        self.console_text.insert(tk.END, f"[{stamp}] {line}\n", tag)

    def _append_log(self, stream: str, line: str, ts: float | None = None) -> None:
        line = str(line).rstrip()
        if not line:
            return
        stamp = time.strftime("%H:%M:%S", time.localtime(ts or time.time()))
        t = self.console_text
        t.configure(state="normal")
        try:
            total = int(t.index("end-1c").split(".")[0])
            if total > 1600:
                t.delete("1.0", f"{total - 1500}.0")
            self._console_insert(stamp, stream or "sys", line)
        finally:
            t.configure(state="disabled")
        if self.var_autoscroll.get():
            t.see(tk.END)

    def _load_console_history(self, pid: str) -> None:
        t = self.console_text
        t.configure(state="normal")
        try:
            t.delete("1.0", tk.END)
            p = store.logs_dir(pid) / "console.log"
            if p.is_file():
                try:
                    with open(p, "r", encoding="utf-8", errors="replace") as f:
                        lines = f.readlines()[-700:]
                except OSError:
                    lines = []
                for raw in lines:
                    raw = raw.rstrip("\r\n")
                    if not raw:
                        continue
                    m = HISTORY_RE.match(raw)
                    if m:
                        self._console_insert(m.group(1), m.group(2), m.group(3))
                    else:
                        self._console_insert("--:--:--", "sys", raw)
        finally:
            t.configure(state="disabled")
        if self.var_autoscroll.get():
            t.see(tk.END)

    def _send_command(self, _event=None):
        line = self.cmd_entry.get().strip()
        if not line:
            return "break"
        pid = getattr(self, "_loaded_pid", None)
        if pid and self.mgr.send_command(pid, line):
            if not self.cmd_history or self.cmd_history[-1] != line:
                self.cmd_history.append(line)
            self.cmd_hist_idx = len(self.cmd_history)
            self.cmd_entry.delete(0, tk.END)
        return "break"

    def _cmd_prev(self, _event=None):
        if not self.cmd_history:
            return "break"
        self.cmd_hist_idx = max(0, self.cmd_hist_idx - 1)
        self.cmd_entry.delete(0, tk.END)
        self.cmd_entry.insert(0, self.cmd_history[self.cmd_hist_idx])
        return "break"

    def _cmd_next(self, _event=None):
        if not self.cmd_history:
            return "break"
        self.cmd_hist_idx = min(len(self.cmd_history), self.cmd_hist_idx + 1)
        self.cmd_entry.delete(0, tk.END)
        if self.cmd_hist_idx < len(self.cmd_history):
            self.cmd_entry.insert(0, self.cmd_history[self.cmd_hist_idx])
        return "break"

    # ------------------------------------------------------------ settings
    def _choice(self, parent, text, key):
        v = tk.BooleanVar(value=False)
        self.set_bools[key] = v
        return tk.Checkbutton(parent, text=text, variable=v, bg=PANEL, fg=INK, activebackground=PANEL,
                              activeforeground=INK, selectcolor=FIELD, highlightthickness=0, bd=0,
                              font=FONT_SM, cursor="hand2", anchor="w")

    def _field(self, parent, row, col, label, key, hint="", span=1):
        v = tk.StringVar()
        self.set_vars[key] = v
        cell = tk.Frame(parent, bg=PANEL)
        padx = (0, 14) if (span == 1 and col == 0) else (0, 0)
        cell.grid(row=row, column=col, columnspan=span, sticky="ew", padx=padx, pady=(0, 6))
        cell.grid_columnconfigure(0, weight=1)
        tk.Label(cell, text=label, bg=PANEL, fg=INK_FAINT, font=FONT_XS).grid(row=0, column=0, columnspan=2, sticky="w")
        e = tk.Entry(cell, textvariable=v, bg=FIELD, fg=INK, insertbackground=INK, relief="flat",
                     highlightthickness=1, highlightbackground=LINE, highlightcolor=GRASS, font=FONT_SM)
        e.grid(row=1, column=0, sticky="ew", ipady=4, pady=(2, 0))
        return cell, e

    def _build_settings(self, f: tk.Frame) -> None:
        f.grid_columnconfigure(0, weight=1)
        self.set_vars: dict[str, tk.StringVar] = {}
        self.set_bools: dict[str, tk.BooleanVar] = {}
        card = self._mk_card(f)
        card.grid(row=0, column=0, sticky="ew")
        card.grid_columnconfigure(0, weight=1)
        inner = tk.Frame(card, bg=PANEL)
        inner.grid(row=0, column=0, sticky="ew", padx=18, pady=12)
        inner.grid_columnconfigure(0, weight=1, uniform="set")
        inner.grid_columnconfigure(1, weight=1, uniform="set")
        tk.Label(inner, text="SERVER SETTINGS", bg=PANEL, fg=INK_FAINT, font=FONT_SECTION).grid(
            row=0, column=0, columnspan=2, sticky="w")
        opts = tk.Frame(inner, bg=PANEL)
        opts.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(4, 6))
        opts.grid_columnconfigure(0, weight=1)
        opts.grid_columnconfigure(1, weight=1)
        self._choice(opts, "List on the Steam server browser  (-public 1)", "isPublic").grid(row=0, column=0, sticky="w", pady=1)
        self._choice(opts, "Crossplay: Xbox / Microsoft Store players  (-crossplay)", "crossplay").grid(row=0, column=1, sticky="w", pady=1)
        self._choice(opts, "Auto-restart the server after a crash", "autoRestart").grid(row=1, column=0, sticky="w", pady=1)
        self._choice(opts, "Start the playit.gg public address with the server", "tunnelAuto").grid(row=1, column=1, sticky="w", pady=1)
        self._field(inner, 2, 0, "Server name", "serverName", "Shown in the Valheim server list.")
        self._field(inner, 2, 1, "World name", "worldName", "1–32 characters: letters, numbers, _ or - (no spaces).")
        self._field(inner, 3, 0, "Password", "password", "At least 5 characters, no spaces or quotes.")
        self._field(inner, 3, 1, "Port (UDP)", "port", "2456 by default; the server uses port, port+1 and port+2.")
        self._field(inner, 4, 0, "Extra server arguments (optional)", "extraArgs", "Example: -preset hard -modifier combat hard")
        self._field(inner, 4, 1, "Restart delay in seconds", "restartDelay", "Wait before auto-restarting a crashed server (1–600).")
        cell, _e = self._field(inner, 5, 0, "Server folder", "serverDir", "Where valheim_server.exe lives (installed automatically).")
        self._mk_btn(cell, "Browse…", lambda: self._browse_dir("serverDir"), kind="ghost", small=True, pad=(10, 5)).grid(
            row=1, column=1, padx=(6, 0), pady=(2, 0))
        cell, _e = self._field(inner, 5, 1, "SteamCMD path (optional)", "steamcmdPath", "Leave empty to auto-detect or download it.")
        self._mk_btn(cell, "Browse…", self._browse_steamcmd, kind="ghost", small=True, pad=(10, 5)).grid(
            row=1, column=1, padx=(6, 0), pady=(2, 0))
        envcell = tk.Frame(inner, bg=PANEL)
        envcell.grid(row=6, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        envcell.grid_columnconfigure(0, weight=1)
        tk.Label(envcell, text="Environment variables (optional) — one KEY=VALUE per line", bg=PANEL, fg=INK_FAINT,
                 font=FONT_XS).grid(row=0, column=0, sticky="w")
        self.env_text = tk.Text(envcell, height=2, bg=FIELD, fg=INK, insertbackground=INK, relief="flat",
                                highlightthickness=1, highlightbackground=LINE, highlightcolor=GRASS,
                                font=FONT_MONO, wrap="none", padx=6, pady=4)
        self.env_text.grid(row=1, column=0, sticky="ew", pady=(2, 0))
        foot = tk.Frame(inner, bg=PANEL)
        foot.grid(row=7, column=0, columnspan=2, sticky="ew")
        self._mk_btn(foot, "Save settings", self._save_settings, kind="accent", small=True, pad=(14, 7)).pack(side="left")
        self._mk_btn(foot, "Revert", self._revert_settings, kind="ghost", small=True, pad=(12, 7)).pack(side="left", padx=(8, 0))
        self.lbl_set_status = tk.Label(foot, text="", bg=PANEL, fg=GREEN, font=FONT_XS)
        self.lbl_set_status.pack(side="left", padx=(12, 0))
        tk.Label(foot, text="Saved settings apply next time the server starts.", bg=PANEL, fg=DIM,
                 font=FONT_XS).pack(side="right")
        info_card = self._mk_card(f)
        info_card.grid(row=1, column=0, sticky="ew", pady=(10, 0))
        info_card.grid_columnconfigure(0, weight=1)
        iin = tk.Frame(info_card, bg=PANEL)
        iin.grid(row=0, column=0, sticky="ew", padx=18, pady=12)
        iin.grid_columnconfigure(0, weight=1)
        self.lbl_set_info = tk.Label(iin, text="", bg=PANEL, fg=INK_FAINT, font=FONT_XS, justify="left",
                                     anchor="w", wraplength=690)
        self.lbl_set_info.grid(row=0, column=0, columnspan=2, sticky="w")
        btns = tk.Frame(iin, bg=PANEL)
        btns.grid(row=1, column=0, columnspan=2, sticky="w", pady=(8, 0))
        self.btn_rename = self._mk_btn(btns, "Rename…", lambda: self._rename_profile(), kind="ghost", small=True, pad=(12, 6))
        self.btn_rename.pack(side="left")
        self.btn_delete_profile = self._mk_btn(
            btns, "Delete Profile…",
            lambda: self._request_delete_profile(getattr(self, "_loaded_pid", None) or self.current_id),
            kind="danger", small=True, pad=(12, 6))
        self.btn_delete_profile.pack(side="left", padx=(8, 0))

    def _settings_snapshot(self) -> dict | None:
        if not hasattr(self, "env_text") or not getattr(self, "set_vars", None):
            return None
        v = self.set_vars
        try:
            return {
                "serverName": v["serverName"].get(),
                "worldName": v["worldName"].get(),
                "password": v["password"].get(),
                "port": v["port"].get(),
                "extraArgs": v["extraArgs"].get(),
                "restartDelay": v["restartDelay"].get(),
                "serverDir": v["serverDir"].get(),
                "steamcmdPath": v["steamcmdPath"].get(),
                "isPublic": bool(self.set_bools["isPublic"].get()),
                "crossplay": bool(self.set_bools["crossplay"].get()),
                "autoRestart": bool(self.set_bools["autoRestart"].get()),
                "tunnelAuto": bool(self.set_bools["tunnelAuto"].get()),
                "env": self.env_text.get("1.0", "end-1c"),
            }
        except (KeyError, tk.TclError):
            return None

    def _settings_dirty(self) -> bool:
        if getattr(self, "_loading", False):
            return False
        baseline = getattr(self, "_settings_baseline", None)
        if baseline is None:
            return False
        current = self._settings_snapshot()
        return current is not None and current != baseline

    def _flush_settings_for(self, pid: str | None = None) -> bool:
        """Persist unsaved valid Settings edits before an action or tab switch."""
        loaded = getattr(self, "_loaded_pid", None)
        if not loaded or (pid is not None and pid != loaded):
            return True
        if not self._settings_dirty():
            return True
        if self._save_settings(silent=True):
            return True
        self._show_toast("error", "Fix the Settings fields before continuing.")
        return False

    def _load_settings_form(self, p: dict | None) -> None:
        if not p:
            return
        self._loading = True
        try:
            v = self.set_vars
            v["serverName"].set(p.get("serverName") or "")
            v["worldName"].set(p.get("worldName") or "")
            v["password"].set(p.get("password") or "")
            v["port"].set(str(p.get("port") or 2456))
            v["extraArgs"].set(p.get("extraArgs") or "")
            v["restartDelay"].set(str(p.get("restartDelaySec") or 10))
            v["serverDir"].set(p.get("serverDir") or str(store.DEFAULT_SERVER_DIR))
            v["steamcmdPath"].set(p.get("steamcmdPath") or "")
            for key, val in (("isPublic", p.get("isPublic")), ("crossplay", p.get("crossplay")),
                             ("autoRestart", p.get("autoRestart", True)), ("tunnelAuto", p.get("tunnelAuto", True))):
                self.set_bools[key].set(bool(val))
            self.env_text.delete("1.0", tk.END)
            self.env_text.insert("1.0", p.get("env") or "")
            self.lbl_set_status.configure(text="")
            self._update_settings_info(p)
            self._settings_baseline = self._settings_snapshot()
        finally:
            self._loading = False

    def _update_settings_info(self, p: dict) -> None:
        try:
            from . import steamcmd_tool
            steam = steamcmd_tool.find_steamcmd(p) or "not found yet — downloaded automatically when needed"
        except Exception:
            steam = "unknown"
        fix = p.get("fixZip") or "none yet"
        applied = fmt_when(p["fixAppliedAt"]) if p.get("fixAppliedAt") else "not applied yet"
        lines = [
            f"Profile '{p.get('name', '')}' — use Rename… to change the profile name.",
            f"Save folder: {store.resolve_savedir(p)}",
            f"Online-Fix archive: {fix}   ·   Fix applied: {applied}",
            f"SteamCMD: {steam}   ·   Steam app {p.get('steamBeta') or 'default_old'} (beta) · Valheim dedicated server 896660",
        ]
        self.lbl_set_info.configure(text="\n".join(lines))

    def _set_settings_status(self, text: str, ok: bool = True) -> None:
        self.lbl_set_status.configure(text=text, fg=GREEN if ok else "#fca5a5")

    def _save_settings(self, silent: bool = False) -> bool:
        pid = getattr(self, "_loaded_pid", None)
        p = self.profile(pid)
        if not p:
            return False
        v = self.set_vars
        server_name = v["serverName"].get().strip()
        world = v["worldName"].get().strip()
        password = v["password"].get()
        try:
            port = int(v["port"].get().strip())
        except ValueError:
            self._set_settings_status("Port must be a number between 1024 and 65535.", ok=False)
            return False
        try:
            delay = int(v["restartDelay"].get().strip())
        except ValueError:
            self._set_settings_status("Restart delay must be a whole number of seconds (1–600).", ok=False)
            return False
        server_dir = v["serverDir"].get().strip()
        if not server_name:
            self._set_settings_status("Server name cannot be empty.", ok=False)
            return False
        if not store.WORLD_RE.match(world):
            self._set_settings_status("World name must be 1–32 characters: letters, numbers, underscore or dash (no spaces).", ok=False)
            return False
        if len(password) < 5 or re.search(r"[\s\"']", password):
            self._set_settings_status("Password must be at least 5 characters with no spaces or quotes.", ok=False)
            return False
        if not (1024 <= port <= 65535):
            self._set_settings_status("Port must be between 1024 and 65535.", ok=False)
            return False
        if not (1 <= delay <= 600):
            self._set_settings_status("Restart delay must be between 1 and 600 seconds.", ok=False)
            return False
        if not server_dir:
            self._set_settings_status("Server folder cannot be empty.", ok=False)
            return False
        patch = {
            "serverName": server_name, "worldName": world, "password": password, "port": port,
            "extraArgs": v["extraArgs"].get().strip(), "restartDelaySec": delay,
            "serverDir": server_dir, "steamcmdPath": v["steamcmdPath"].get().strip(),
            "isPublic": bool(self.set_bools["isPublic"].get()),
            "crossplay": bool(self.set_bools["crossplay"].get()),
            "autoRestart": bool(self.set_bools["autoRestart"].get()),
            "tunnelAuto": bool(self.set_bools["tunnelAuto"].get()),
            "env": self.env_text.get("1.0", "end-1c").strip(),
        }
        store.update(pid, patch)
        self._settings_baseline = self._settings_snapshot()
        self._set_settings_status("Saved. Changes apply next time the server starts.", ok=True)
        self._reload_profiles()
        updated = self.profile(pid)
        if updated:
            self._update_settings_info(updated)
        if not silent:
            self._show_toast("ok", "Settings saved.")
        return True

    def _revert_settings(self) -> None:
        pid = getattr(self, "_loaded_pid", None)
        p = self.profile(pid)
        if p:
            self.profiles = store.list_profiles()
            fresh = self.profile(pid) or p
            self._load_settings_form(fresh)
            self._set_settings_status("Reverted to the saved settings.", ok=True)

    def _browse_dir(self, key: str) -> None:
        cur = self.set_vars[key].get().strip()
        initial = cur if cur and Path(cur).is_dir() else str(store.APP_ROOT)
        path = filedialog.askdirectory(parent=self, title="Choose folder", initialdir=initial, mustexist=False)
        if path:
            self.set_vars[key].set(os.path.normpath(path))

    def _browse_steamcmd(self) -> None:
        cur = self.set_vars["steamcmdPath"].get().strip()
        initial = str(Path(cur).parent) if cur else str(store.APP_ROOT)
        path = filedialog.askopenfilename(parent=self, title="Choose steamcmd.exe", initialdir=initial,
                                          filetypes=[("SteamCMD", "steamcmd.exe"), ("Executables", "*.exe"), ("All files", "*.*")])
        if path:
            self.set_vars["steamcmdPath"].set(os.path.normpath(path))

    # ------------------------------------------------------------ start script
    def _build_script(self, f: tk.Frame) -> None:
        f.grid_columnconfigure(0, weight=1)
        f.grid_rowconfigure(2, weight=1)
        bar = tk.Frame(f, bg=GROUND)
        bar.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        left = tk.Frame(bar, bg=GROUND)
        left.pack(side="left")
        tk.Label(left, text="START SCRIPT", bg=GROUND, fg=INK_FAINT, font=FONT_SECTION).pack(anchor="w")
        tk.Label(left, text="Edit start_headless_server.bat — the manual launch helper kept in the server folder.",
                 bg=GROUND, fg=INK_FAINT, font=FONT_SM).pack(anchor="w", pady=(2, 0))
        self.btn_script_save = self._mk_btn(bar, "Save script", self._save_script, kind="accent", small=True, pad=(16, 7))
        self.btn_script_save.pack(side="right")
        self._mk_btn(bar, "Open folder", self._open_script_folder, kind="ghost", small=True, pad=(12, 7)).pack(side="right", padx=(0, 6))
        self._mk_btn(bar, "Reload", self._reload_script, kind="ghost", small=True, pad=(12, 7)).pack(side="right", padx=(0, 6))
        self._mk_btn(bar, "Sync from settings", self._sync_script, kind="ghost", small=True, pad=(12, 7)).pack(side="right", padx=(0, 6))
        info = self._mk_card(f)
        info.grid(row=1, column=0, sticky="ew", pady=(0, 8))
        info.grid_columnconfigure(1, weight=1)
        tk.Label(info, text="FILE", bg=PANEL, fg=INK_FAINT, font=FONT_SECTION).grid(
            row=0, column=0, sticky="w", padx=(14, 10), pady=(8, 2))
        self.lbl_script_path = tk.Label(info, text="", bg=PANEL, fg=INK, font=FONT_MONO, anchor="w")
        self.lbl_script_path.grid(row=0, column=1, sticky="w", padx=(0, 14), pady=(8, 2))
        tk.Label(info, text="Manual use only — ValheimBench launches the server itself from Settings and never runs this file. "
                            "Use Sync from settings to rebuild it from the saved profile.",
                 bg=PANEL, fg=INK_FAINT, font=FONT_SM, justify="left", anchor="w").grid(
            row=1, column=0, columnspan=2, sticky="w", padx=14, pady=(0, 8))
        wrap = tk.Frame(f, bg=PANEL, highlightbackground=LINE, highlightthickness=1)
        wrap.grid(row=2, column=0, sticky="nsew")
        wrap.grid_columnconfigure(0, weight=1)
        wrap.grid_rowconfigure(0, weight=1)
        self.script_text = tk.Text(
            wrap, bg=FIELD, fg=INK, insertbackground=INK, relief="flat", bd=0,
            highlightthickness=0, font=FONT_MONO, wrap="word", undo=True, maxundo=-1,
            selectbackground="#173029", padx=12, pady=10, tabs=("2c",), state="normal",
        )
        self.script_text.grid(row=0, column=0, sticky="nsew")
        sb = ttk.Scrollbar(wrap, orient="vertical", command=self.script_text.yview, style="Dark.Vertical.TScrollbar")
        sb.grid(row=0, column=1, sticky="ns")
        self.script_text.configure(yscrollcommand=sb.set)
        self.script_text.bind("<<Modified>>", self._on_script_modified)
        self.bind("<Control-s>", self._on_ctrl_s)
        foot = tk.Frame(f, bg=GROUND)
        foot.grid(row=3, column=0, sticky="ew", pady=(8, 0))
        foot.grid_columnconfigure(0, weight=1)
        self.lbl_script_status = tk.Label(foot, text="", bg=GROUND, fg=INK_FAINT, font=FONT_SM, anchor="w")
        self.lbl_script_status.grid(row=0, column=0, sticky="w")
        tk.Label(foot, text="Ctrl+S saves · previous version kept as .bak · CRLF line endings",
                 bg=GROUND, fg=DIM, font=FONT_XS).grid(row=0, column=1, sticky="e")

    def _set_script_status(self, text: str, level: str = "muted") -> None:
        if not hasattr(self, "lbl_script_status"):
            return
        colors = {"ok": GREEN, "error": RED, "warn": GOLD, "muted": INK_FAINT}
        self.lbl_script_status.configure(text=text, fg=colors.get(level, INK_FAINT))

    def _script_set_text(self, text: str) -> None:
        text = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
        self._script_loading = True
        try:
            self.script_text.delete("1.0", tk.END)
            if text:
                self.script_text.insert("1.0", text)
            self.script_text.edit_reset()
            self.script_text.edit_modified(False)
        finally:
            self._script_loading = False

    def _load_script(self, p: dict | None, verb: str = "Loaded") -> bool:
        if not p or not hasattr(self, "script_text"):
            return False
        text = read_start_script(p)
        path = start_script_path(p)
        self._script_set_text(text or "")
        self._script_pid = p.get("id")
        self._script_dirty = False
        self.lbl_script_path.configure(text=str(path))
        if text is None:
            self._set_script_status(
                f"Start script not found at {path.name} — click Sync from settings to create it.", "warn")
            return False
        self._set_script_status(f"{verb} {len(text.splitlines())} lines · {len(text.encode('utf-8'))} bytes.",
                                "ok" if verb != "Loaded" else "muted")
        return True

    def _refresh_script(self) -> None:
        if not hasattr(self, "script_text"):
            return
        p = self.profile(getattr(self, "_loaded_pid", None))
        if not p:
            return
        if self._script_dirty and self._script_pid == p["id"]:
            return
        self._load_script(p)

    def _on_script_modified(self, _event=None) -> None:
        if self._script_loading:
            return
        try:
            changed = bool(self.script_text.edit_modified())
        except tk.TclError:
            return
        if not changed:
            return
        self.script_text.edit_modified(False)
        if not self._script_dirty:
            self._script_dirty = True
            self._set_script_status("Unsaved changes — press Ctrl+S or click Save script.", "warn")

    def _on_ctrl_s(self, _event=None):
        if getattr(self, "_tab_name", "") != "script":
            return None
        self._save_script()
        return "break"

    def _save_script(self) -> bool:
        p = self.profile(getattr(self, "_loaded_pid", None))
        if not p or not hasattr(self, "script_text"):
            return False
        text = self.script_text.get("1.0", "end-1c")
        if not text.strip():
            self._set_script_status("Nothing saved — the script is empty.", "error")
            self._show_toast("error", "Start script is empty — nothing saved.")
            return False
        try:
            res = write_start_script(p, text)
        except OSError as exc:
            self._set_script_status(f"Save failed: {exc}", "error")
            self._show_toast("error", f"Could not save start script: {exc}")
            return False
        self._script_pid = p["id"]
        self._script_dirty = False
        try:
            self.script_text.edit_modified(False)
        except tk.TclError:
            pass
        self.lbl_script_path.configure(text=res["path"])
        msg = f"Saved {res['bytes']} bytes to {Path(res['path']).name}"
        if res.get("backup"):
            msg += f" · previous kept as {res['backup']}"
        self._set_script_status(msg, "ok")
        self._show_toast("ok", "Start script saved.")
        return True

    def _reload_script(self) -> None:
        p = self.profile(getattr(self, "_loaded_pid", None))
        if not p:
            return
        had_edits = self._script_dirty
        ok = self._load_script(p, verb="Reloaded")
        if ok:
            if had_edits:
                self._show_toast("info", "Script reloaded from disk — unsaved edits discarded.")
            else:
                self._show_toast("info", "Start script reloaded.")
        else:
            self._show_toast("warn", f"No {SCRIPT_NAME} in the server folder yet — click Sync from settings to create it.")

    def _sync_script(self) -> None:
        p = self.profile(getattr(self, "_loaded_pid", None))
        if not p or not hasattr(self, "script_text"):
            return
        text = render_start_script(p)
        try:
            res = write_start_script(p, text)
        except OSError as exc:
            self._set_script_status(f"Sync failed: {exc}", "error")
            self._show_toast("error", f"Could not write start script: {exc}")
            return
        self._script_pid = p["id"]
        self._script_dirty = False
        self._script_set_text(text)
        self.lbl_script_path.configure(text=res["path"])
        msg = f"Synced from saved settings · {res['bytes']} bytes"
        if res.get("backup"):
            msg += f" · previous kept as {res['backup']}"
        self._set_script_status(msg, "ok")
        self._show_toast("ok", "Start script rebuilt from the saved settings.")

    def _open_script_folder(self) -> None:
        p = self.profile(getattr(self, "_loaded_pid", None))
        if p:
            self._open_path(start_script_path(p).parent)

    # ------------------------------------------------------------ backups
    def _build_backups(self, f: tk.Frame) -> None:
        f.grid_columnconfigure(0, weight=1)
        f.grid_rowconfigure(1, weight=1)
        bar = tk.Frame(f, bg=GROUND)
        bar.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        tk.Label(bar, text="BACKUPS", bg=GROUND, fg=INK_FAINT, font=FONT_SECTION).pack(side="left")
        tk.Label(bar, text="World backups — made automatically before every start and before each restore.",
                 bg=GROUND, fg=INK_FAINT, font=FONT_SM).pack(side="left", padx=(10, 0))
        self._mk_btn(bar, "Back up now", self._backup_now, kind="accent", small=True).pack(side="right")
        self._mk_btn(bar, "Open folder", self._open_backups_dir, kind="ghost", small=True).pack(side="right", padx=(0, 6))
        self.btn_bk_delete = self._mk_btn(bar, "Delete selected", self._backup_delete, kind="danger", small=True)
        self.btn_bk_delete.pack(side="right", padx=(0, 6))
        self.btn_bk_restore = self._mk_btn(bar, "Restore selected", self._backup_restore, kind="ghost", small=True)
        self.btn_bk_restore.pack(side="right", padx=(0, 6))
        wrap = tk.Frame(f, bg=PANEL, highlightbackground=LINE, highlightthickness=1)
        wrap.grid(row=1, column=0, sticky="nsew")
        wrap.grid_columnconfigure(0, weight=1)
        wrap.grid_rowconfigure(0, weight=1)
        self.bk_tree = ttk.Treeview(wrap, columns=("when", "reason", "size", "files"), show="headings",
                                    style="Dark.Treeview", selectmode="browse")
        for col, text, width, anchor in (("when", "When", 190, "w"), ("reason", "Reason", 130, "center"),
                                         ("size", "Size", 100, "e"), ("files", "Files", 80, "e")):
            self.bk_tree.heading(col, text=text, anchor=anchor)
            self.bk_tree.column(col, width=width, anchor=anchor, stretch=(col == "when"))
        self.bk_tree.grid(row=0, column=0, sticky="nsew", padx=(1, 0), pady=1)
        sb = ttk.Scrollbar(wrap, orient="vertical", command=self.bk_tree.yview, style="Dark.Vertical.TScrollbar")
        sb.grid(row=0, column=1, sticky="ns")
        self.bk_tree.configure(yscrollcommand=sb.set)
        self.bk_tree.bind("<<TreeviewSelect>>", lambda _e: self._backup_sel_changed())
        tk.Label(f, text="Restoring needs the server stopped. A safety backup of the current world is always created first.",
                 bg=GROUND, fg=DIM, font=FONT_XS).grid(row=2, column=0, sticky="w", pady=(6, 0))
        self._backup_sel_changed()

    def _backup_sel_changed(self) -> None:
        if not hasattr(self, "bk_tree"):
            return
        has = bool(self.bk_tree.selection())
        self._enable_btn(self.btn_bk_restore, has)
        self._enable_btn(self.btn_bk_delete, has)

    def _refresh_backups(self) -> None:
        if not hasattr(self, "bk_tree"):
            return
        for iid in self.bk_tree.get_children():
            self.bk_tree.delete(iid)
        self._backup_meta = {}
        p = self.profile(getattr(self, "_loaded_pid", None))
        if p:
            try:
                items = store.list_backups(p)
            except Exception:
                items = []
            for b in items:
                name = b["name"]
                self._backup_meta[name] = b
                try:
                    self.bk_tree.insert("", tk.END, iid=name, values=(
                        fmt_when(int(b.get("createdAt") or 0)), b.get("reason") or "backup",
                        human_size(int(b.get("sizeBytes") or 0)), int(b.get("files") or 0),
                    ))
                except tk.TclError:
                    pass
        self._backup_sel_changed()

    def _backup_restore(self) -> None:
        sel = self.bk_tree.selection() if hasattr(self, "bk_tree") else ()
        pid = getattr(self, "_loaded_pid", None)
        p = self.profile(pid)
        if not sel or not p:
            return
        name = sel[0]
        snap = self.mgr.snapshot(pid)
        if snap["status"] in ("starting", "running", "stopping", "installing") or snap["busy"]:
            self._show_toast("error", "Stop the server before restoring a backup.")
            return
        if not messagebox.askyesno("Restore backup",
                                   f"Restore the backup from {fmt_when(int(self._backup_meta.get(name, {}).get('createdAt') or 0))}?\n\n"
                                   "The current world is replaced. A safety backup of the current world is created first.",
                                   parent=self):
            return
        try:
            res = store.restore_backup(p, name)
            msg = f"Backup restored ({res.get('safetyBackup')} kept as safety copy)."
            self._show_toast("ok", msg)
        except Exception as exc:
            self._show_toast("error", f"Restore failed: {exc}")
        self._refresh_backups()

    def _backup_delete(self) -> None:
        sel = self.bk_tree.selection() if hasattr(self, "bk_tree") else ()
        pid = getattr(self, "_loaded_pid", None)
        p = self.profile(pid)
        if not sel or not p:
            return
        name = sel[0]
        if not messagebox.askyesno("Delete backup",
                                   f"Delete the backup from {fmt_when(int(self._backup_meta.get(name, {}).get('createdAt') or 0))}?\n\nThis cannot be undone.",
                                   parent=self):
            return
        try:
            store.delete_backup(p, name)
            self._show_toast("info", "Backup deleted.")
        except Exception as exc:
            self._show_toast("error", f"Could not delete backup: {exc}")
        self._refresh_backups()

    # ------------------------------------------------------------ close
    def _on_close(self) -> None:
        self._flush_settings_for()
        active = False
        for p in self.profiles:
            snap = self.mgr.snapshot(p["id"])
            if snap["status"] in ("starting", "running", "stopping", "installing") or snap["busy"]:
                active = True
                break
        if active:
            if not messagebox.askyesno("Quit ValheimBench",
                                       "A server or setup task is still active.\n\nStop everything and quit?", parent=self):
                return
        try:
            self.mgr.shutdown()
        except Exception:
            pass
        try:
            self.destroy()
        except tk.TclError:
            pass


def main() -> None:
    app = App()
    app.mainloop()

