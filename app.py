"""
app.py — Image Optimizer desktop GUI (Tkinter)
==============================================

A modern, flat, card-based front-end over optimizer.py.

Pick images or a folder, toggle the steps you want (fix extension / resize /
compress + format), choose an output location, and Run. Each run writes into the
next v1, v2, ... subfolder inside your chosen output folder, preserving names.

Run:  python app.py     (or double-click run.pyw)
"""
import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import colorchooser, filedialog, ttk

import optimizer as core
from PIL import Image, ImageOps, ImageTk

# Optional drag-and-drop support (pip install tkinterdnd2). Falls back to the
# Add buttons if the package isn't installed.
try:
    from tkinterdnd2 import DND_FILES, TkinterDnD
    _BASE = TkinterDnD.Tk
    _HAS_DND = True
except Exception:  # ImportError, or missing tkdnd binaries
    _BASE = tk.Tk
    _HAS_DND = False
    DND_FILES = None

# ---------------------------------------------------------------------------
# palette / theme  (Photoshop-style neutral dark)
# ---------------------------------------------------------------------------
BG      = "#1b1b1b"   # window background (workspace canvas)
CARD    = "#323232"   # panel surface
HEAD    = "#2a2a2a"   # panel header bar
CARD2   = "#252526"   # recessed inputs / list / log
BORDER  = "#151515"   # outer recess line
SEP     = "#3d3d3d"   # light separator inside panels
TEXT    = "#e8e8e8"   # primary text
MUTED   = "#9a9a9a"   # secondary text
ACCENT  = "#1473e6"   # Adobe blue accent
ACCENT2 = "#2b8ff0"   # accent hover/active
ACCENT_SOFT = "#26364a"  # blue-tinted surface (selection / drop)
BTN     = "#3a3a3a"   # neutral button
BTN2    = "#464646"   # neutral button hover
DANGER  = "#f05a5a"
OKGREEN = "#5bbd8a"

# platform-appropriate font families (Tk falls back gracefully if absent)
if sys.platform == "darwin":
    _UI, _MONO = "Helvetica Neue", "Menlo"
elif sys.platform.startswith("win"):
    _UI, _MONO = "Segoe UI", "Consolas"
else:
    _UI, _MONO = "DejaVu Sans", "DejaVu Sans Mono"

FONT      = (_UI, 10)
FONT_SM   = (_UI, 9)
FONT_BOLD = (_UI, 10, "bold")
FONT_H1   = (_UI, 17, "bold")
FONT_H2   = (_UI, 10, "bold")


def human_size(n):
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n/1024:.1f} KB"
    return f"{n/1024/1024:.1f} MB"


class FlatButton(tk.Label):
    """A Label-based flat button with full color control on every platform.

    tk.Button on macOS renders as a native Aqua button and ignores bg/fg,
    so all the themed colors disappear. This widget behaves like a button
    (hover, click, disabled state) while honoring bg/fg everywhere.
    """
    def __init__(self, master, text, command, bg, fg, active, font,
                 disabled_fg="#5f5f5f"):
        super().__init__(master, text=text, bg=bg, fg=fg, font=font,
                         padx=14, pady=7, cursor="hand2", bd=0,
                         highlightthickness=1, highlightbackground=BORDER,
                         highlightcolor=BORDER)
        self._cmd = command
        self._bg = bg
        self._fg = fg
        self._active = active
        self._disabled_fg = disabled_fg
        self._state = "normal"
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<Button-1>", self._on_click)

    def _on_enter(self, _e):
        if self._state == "normal":
            tk.Label.configure(self, bg=self._active)

    def _on_leave(self, _e):
        if self._state == "normal":
            tk.Label.configure(self, bg=self._bg)

    def _on_click(self, _e):
        if self._state == "normal" and self._cmd:
            self._cmd()

    def configure(self, cnf=None, **kw):
        if cnf and isinstance(cnf, dict):
            kw = {**cnf, **kw}
        if "state" in kw:
            state = kw.pop("state")
            self._state = "disabled" if state in ("disabled", tk.DISABLED) else "normal"
            if self._state == "disabled":
                kw.setdefault("bg", self._bg)
                kw.setdefault("fg", self._disabled_fg)
                kw.setdefault("cursor", "")
            else:
                kw.setdefault("bg", self._bg)
                kw.setdefault("fg", self._fg)
                kw.setdefault("cursor", "hand2")
        return tk.Label.configure(self, **kw)

    config = configure


class Card(tk.Frame):
    """A Photoshop-style panel: dark header bar + separator + body area."""
    def __init__(self, master, title):
        super().__init__(master, bg=CARD, highlightbackground=BORDER,
                         highlightthickness=1, bd=0)
        head = tk.Frame(self, bg=HEAD)
        head.pack(fill="x")
        tk.Label(head, text=title.upper(), bg=HEAD, fg=MUTED, font=FONT_H2,
                 anchor="w").pack(fill="x", padx=14, pady=7)
        tk.Frame(self, bg=BORDER, height=1).pack(fill="x")
        self.body = tk.Frame(self, bg=CARD)
        self.body.pack(fill="both", expand=True, padx=14, pady=12)


class App(_BASE):
    def __init__(self):
        super().__init__()
        self.title("Image Optimizer")
        self.configure(bg=BG)
        self.geometry("980x950")
        self.minsize(900, 720)

        self.inputs = []            # list of file/folder paths
        self.out_root = tk.StringVar(value="")
        self.msg_q = queue.Queue()
        self.running = False
        self._cancel = threading.Event()      # cooperative batch cancel
        self._est_after = None                # debounce handle for estimates
        self.last_results = {}                # src abspath -> FileResult (after a run)

        self._init_style()
        self._build()
        self._bind_estimate_triggers()
        self._refresh_input_list()
        self._update_next_version_label()

    # ------------------------------------------------------------------ style
    def _init_style(self):
        st = ttk.Style(self)
        try:
            st.theme_use("clam")
        except tk.TclError:
            pass
        st.configure(".", background=CARD, foreground=TEXT, font=FONT,
                     fieldbackground=CARD2, bordercolor=BORDER)

        # radio / check
        for cls in ("TRadiobutton", "TCheckbutton"):
            st.configure(cls, background=CARD, foreground=TEXT, font=FONT,
                         focuscolor=CARD)
            st.map(cls,
                   background=[("active", CARD)],
                   foreground=[("disabled", "#5f5f5f")],
                   indicatorcolor=[("selected", ACCENT), ("!selected", CARD2)])
        # checkbox that sits on the workspace background (action bar)
        st.configure("Bar.TCheckbutton", background=BG, foreground=MUTED, focuscolor=BG)
        st.map("Bar.TCheckbutton", background=[("active", BG)],
               indicatorcolor=[("selected", ACCENT), ("!selected", CARD2)])

        # combobox + its dropdown list
        st.configure("TCombobox", fieldbackground=CARD2, background=BTN,
                     foreground=TEXT, arrowcolor=TEXT, bordercolor=BORDER,
                     lightcolor=BORDER, darkcolor=BORDER, selectbackground=CARD2,
                     selectforeground=TEXT)
        st.map("TCombobox",
               fieldbackground=[("readonly", CARD2)],
               foreground=[("readonly", TEXT)],
               background=[("active", BTN2)])
        self.option_add("*TCombobox*Listbox.background", CARD2)
        self.option_add("*TCombobox*Listbox.foreground", TEXT)
        self.option_add("*TCombobox*Listbox.selectBackground", ACCENT)
        self.option_add("*TCombobox*Listbox.selectForeground", "#ffffff")

        # scrollbars
        for orient in ("Vertical", "Horizontal"):
            st.configure(f"{orient}.TScrollbar", background=BTN, troughcolor=BG,
                         bordercolor=BG, arrowcolor=MUTED, relief="flat")
            st.map(f"{orient}.TScrollbar", background=[("active", BTN2)])

        # progressbar
        st.configure("Accent.Horizontal.TProgressbar",
                     troughcolor=CARD2, background=ACCENT, bordercolor=BORDER,
                     lightcolor=ACCENT, darkcolor=ACCENT, thickness=8)

        # tree (input structure)
        st.configure("Treeview", background=CARD2, fieldbackground=CARD2,
                     foreground=TEXT, bordercolor=BORDER, borderwidth=0,
                     rowheight=24, font=FONT_SM)
        st.map("Treeview",
               background=[("selected", ACCENT_SOFT)],
               foreground=[("selected", TEXT)])

    # button factory (Label-based so colors are honored on macOS Aqua too)
    def _btn(self, master, text, cmd, kind="primary"):
        colors = {
            "primary": (ACCENT, "#ffffff", ACCENT2),
            "ghost":   (BTN,  TEXT,   BTN2),
            "neutral": (BTN,  MUTED,  BTN2),
            "danger":  ("#3a2626", DANGER, "#4a2e2e"),
        }
        bg, fg, active = colors[kind]
        font = FONT_BOLD if kind == "primary" else FONT
        return FlatButton(master, text=text, command=cmd,
                          bg=bg, fg=fg, active=active, font=font)

    # ------------------------------------------------------------------ build
    def _build(self):
        # header
        header = tk.Frame(self, bg=BG)
        header.pack(fill="x", padx=20, pady=(16, 8))
        mark = tk.Label(header, text="◨", bg=BG, fg=ACCENT, font=(_UI, 18))
        mark.pack(side="left", padx=(0, 8))
        tk.Label(header, text="Image Optimizer", bg=BG, fg=TEXT,
                 font=FONT_H1).pack(side="left")
        tk.Label(header, text="fix extensions · resize · compress · batch",
                 bg=BG, fg=MUTED, font=FONT_SM).pack(side="left", padx=(12, 0), pady=(6, 0))
        tk.Frame(self, bg=BORDER, height=1).pack(fill="x", padx=20)

        # bottom action bar FIRST, pinned to the bottom, so it always stays
        # visible and main fills the space above it
        self._build_action_bar()

        # main split: left (inputs) | right (settings)
        main = tk.Frame(self, bg=BG)
        main.pack(side="top", fill="both", expand=True, padx=20, pady=8)
        main.columnconfigure(0, weight=3, uniform="col")
        main.columnconfigure(1, weight=4, uniform="col")
        main.rowconfigure(0, weight=1)

        self._build_input_card(main)
        self._build_settings_column(main)

    # -- input card --
    def _build_input_card(self, parent):
        card = Card(parent, "Input images")
        card.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        b = card.body

        btns = tk.Frame(b, bg=CARD)
        btns.pack(fill="x")
        self._btn(btns, "＋ Add images", self.add_images, "ghost").pack(side="left")
        self._btn(btns, "＋ Add folder", self.add_folder, "ghost").pack(side="left", padx=6)
        self._btn(btns, "Clear", self.clear_inputs, "neutral").pack(side="right")

        hint = "Drag & drop images or folders here" if _HAS_DND else \
               "Use the buttons above to add images or folders"
        self.drop_hint = tk.Label(b, text="⭳  " + hint, bg=CARD, fg=MUTED, font=FONT_SM)
        self.drop_hint.pack(anchor="w", pady=(8, 0))

        # structure tree (also the drop target)
        treewrap = tk.Frame(b, bg=CARD2, highlightthickness=1, highlightbackground=BORDER)
        treewrap.pack(fill="both", expand=True, pady=(6, 6))
        self.tree = ttk.Treeview(treewrap, show="tree", selectmode="browse")
        sb = ttk.Scrollbar(treewrap, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", self._on_tree_select)
        self.tree_paths = {}          # tree item id -> abs path
        self._preview_img = None      # keep a ref so the thumbnail isn't GC'd

        if _HAS_DND:
            self._register_drop(treewrap)
            self._register_drop(self.tree)

        # preview panel (single image + estimate, or before/after after a run)
        prev = tk.Frame(b, bg=CARD2, highlightthickness=1, highlightbackground=BORDER,
                        height=200)
        prev.pack(fill="x", pady=(0, 6))
        prev.pack_propagate(False)
        self.preview_info = tk.Label(prev, bg=CARD2, fg=MUTED, font=FONT_SM,
                                     justify="center")
        self.preview_info.pack(side="bottom", pady=(0, 8))
        imgrow = tk.Frame(prev, bg=CARD2)
        imgrow.pack(expand=True)
        self.preview_img_label = tk.Label(imgrow, bg=CARD2, fg=MUTED, font=FONT_SM,
                                          text="Select an image to preview")
        self.preview_img_label.pack(side="left", padx=6)
        self.preview_arrow = tk.Label(imgrow, text="→", bg=CARD2, fg=ACCENT,
                                      font=(_UI, 16))
        self.preview_img2_label = tk.Label(imgrow, bg=CARD2)   # result (before/after)
        self._preview_img2 = None

        foot = tk.Frame(b, bg=CARD)
        foot.pack(fill="x")
        self.input_summary = tk.Label(foot, text="", bg=CARD, fg=MUTED, font=FONT_SM)
        self.input_summary.pack(side="left")
        self._btn(foot, "Remove selected", self.remove_selected, "neutral").pack(side="right")

    # -- settings column (steps + output) --
    def _build_settings_column(self, parent):
        col = tk.Frame(parent, bg=BG)
        col.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        col.rowconfigure(0, weight=1)
        col.columnconfigure(0, weight=1)

        # scroll region for settings (only scrolls when content overflows)
        canvas = tk.Canvas(col, bg=BG, highlightthickness=0)
        vs = ttk.Scrollbar(col, orient="vertical", command=canvas.yview)
        inner = tk.Frame(canvas, bg=BG)
        win = canvas.create_window((0, 0), window=inner, anchor="nw")
        canvas.configure(yscrollcommand=vs.set)
        canvas.grid(row=0, column=0, sticky="nsew")

        def _sync(_event=None):
            canvas.itemconfig(win, width=canvas.winfo_width())
            bbox = canvas.bbox("all")
            if not bbox:
                return
            content_h = bbox[3] - bbox[1]
            canvas_h = canvas.winfo_height()
            if content_h > canvas_h + 1:                 # overflow: enable scroll
                canvas.configure(scrollregion=(0, 0, bbox[2], content_h))
                vs.grid(row=0, column=1, sticky="ns")
            else:                                        # fits: pin to top, no scroll
                canvas.configure(scrollregion=(0, 0, bbox[2], canvas_h))
                canvas.yview_moveto(0)
                vs.grid_remove()

        inner.bind("<Configure>", _sync)
        canvas.bind("<Configure>", _sync)

        def on_wheel(e):
            bbox = canvas.bbox("all")
            if bbox and (bbox[3] - bbox[1]) > canvas.winfo_height() + 1:
                canvas.yview_scroll(int(-e.delta / 120), "units")
        canvas.bind_all("<MouseWheel>", on_wheel)

        self._build_steps_card(inner)
        self._build_output_card(inner)

    # -- steps card --
    def _build_steps_card(self, parent):
        card = Card(parent, "Steps")
        card.pack(fill="x", pady=(0, 12))
        b = card.body

        # fix extension
        self.v_fix = tk.BooleanVar(value=True)
        ttk.Checkbutton(b, text="Fix extension to match the real image format",
                        variable=self.v_fix).pack(anchor="w")
        tk.Label(b, text="A file whose bytes are really PNG but named .jpg is saved as .png.",
                 bg=CARD, fg=MUTED, font=FONT_SM).pack(anchor="w", padx=(24, 0), pady=(0, 8))

        self._sep(b)

        # resize
        self.v_resize = tk.BooleanVar(value=False)
        ttk.Checkbutton(b, text="Resize", variable=self.v_resize,
                        command=self._sync_enabled).pack(anchor="w")
        self.resize_box = tk.Frame(b, bg=CARD)
        self.resize_box.pack(fill="x", padx=(24, 0), pady=(4, 8))
        self._build_resize_controls(self.resize_box)

        self._sep(b)

        # compress
        self.v_compress = tk.BooleanVar(value=False)
        ttk.Checkbutton(b, text="Compress", variable=self.v_compress,
                        command=self._sync_enabled).pack(anchor="w")
        self.compress_box = tk.Frame(b, bg=CARD)
        self.compress_box.pack(fill="x", padx=(24, 0), pady=(4, 8))
        self._build_compress_controls(self.compress_box)

        self._sep(b)

        # output format
        row = tk.Frame(b, bg=CARD)
        row.pack(fill="x", pady=(4, 0))
        tk.Label(row, text="Output format", bg=CARD, fg=TEXT, font=FONT).pack(side="left")
        self.v_format = tk.StringVar(value="keep")
        self.format_cb = ttk.Combobox(row, textvariable=self.v_format, width=10,
                                      state="readonly",
                                      values=["keep", "JPEG", "PNG", "WEBP"])
        self.format_cb.pack(side="left", padx=(10, 16))
        self.format_cb.bind("<<ComboboxSelected>>", lambda e: (self._sync_enabled(),
                                                               self._schedule_estimate()))
        # JPEG background (used when flattening transparency to JPEG)
        tk.Label(row, text="JPEG bg", bg=CARD, fg=TEXT, font=FONT).pack(side="left")
        self.bg_color = tk.StringVar(value="#ffffff")
        self.bg_swatch = tk.Label(row, bg="#ffffff", width=3, relief="flat",
                                  highlightthickness=1, highlightbackground=BORDER,
                                  cursor="hand2")
        self.bg_swatch.pack(side="left", padx=(8, 0), ipady=3)
        self.bg_swatch.bind("<Button-1>", lambda e: self._pick_bg_color())

        # strip metadata
        self.v_strip = tk.BooleanVar(value=False)
        ttk.Checkbutton(b, text="Strip metadata (EXIF, GPS, colour profile)",
                        variable=self.v_strip,
                        command=self._schedule_estimate).pack(anchor="w", pady=(8, 0))

    def _build_resize_controls(self, b):
        self.v_resize_mode = tk.StringVar(value="longest_edge")

        r1 = tk.Frame(b, bg=CARD); r1.pack(fill="x", pady=2)
        ttk.Radiobutton(r1, text="Max longest edge", value="longest_edge",
                        variable=self.v_resize_mode, command=self._sync_enabled).pack(side="left")
        self.e_edge = self._entry(r1, "700", 6); self.e_edge.pack(side="left", padx=(8, 2))
        tk.Label(r1, text="px", bg=CARD, fg=MUTED, font=FONT_SM).pack(side="left")

        r2 = tk.Frame(b, bg=CARD); r2.pack(fill="x", pady=2)
        ttk.Radiobutton(r2, text="Exact", value="exact",
                        variable=self.v_resize_mode, command=self._sync_enabled).pack(side="left")
        self.e_w = self._entry(r2, "800", 6); self.e_w.pack(side="left", padx=(8, 2))
        tk.Label(r2, text="×", bg=CARD, fg=MUTED).pack(side="left")
        self.e_h = self._entry(r2, "600", 6); self.e_h.pack(side="left", padx=(2, 8))
        self.v_keep_aspect = tk.BooleanVar(value=True)
        ttk.Checkbutton(r2, text="keep aspect", variable=self.v_keep_aspect).pack(side="left")

        r3 = tk.Frame(b, bg=CARD); r3.pack(fill="x", pady=2)
        ttk.Radiobutton(r3, text="Percent", value="percent",
                        variable=self.v_resize_mode, command=self._sync_enabled).pack(side="left")
        self.e_pct = self._entry(r3, "50", 6); self.e_pct.pack(side="left", padx=(8, 2))
        tk.Label(r3, text="%", bg=CARD, fg=MUTED, font=FONT_SM).pack(side="left")

        r4 = tk.Frame(b, bg=CARD); r4.pack(fill="x", pady=(4, 0))
        self.v_no_upscale = tk.BooleanVar(value=True)
        ttk.Checkbutton(r4, text="Never upscale", variable=self.v_no_upscale).pack(side="left")

    def _build_compress_controls(self, b):
        self.v_compress_mode = tk.StringVar(value="quality")

        r1 = tk.Frame(b, bg=CARD); r1.pack(fill="x", pady=2)
        ttk.Radiobutton(r1, text="Quality", value="quality",
                        variable=self.v_compress_mode, command=self._sync_enabled).pack(side="left")
        self.e_q = self._entry(r1, "85", 6); self.e_q.pack(side="left", padx=(8, 2))
        tk.Label(r1, text="(1-100, JPEG/WebP)", bg=CARD, fg=MUTED, font=FONT_SM).pack(side="left")

        r2 = tk.Frame(b, bg=CARD); r2.pack(fill="x", pady=2)
        ttk.Radiobutton(r2, text="Target size", value="target_size",
                        variable=self.v_compress_mode, command=self._sync_enabled).pack(side="left")
        self.e_kb = self._entry(r2, "200", 6); self.e_kb.pack(side="left", padx=(8, 2))
        tk.Label(r2, text="kB", bg=CARD, fg=MUTED, font=FONT_SM).pack(side="left")

        r3 = tk.Frame(b, bg=CARD); r3.pack(fill="x", pady=2)
        ttk.Radiobutton(r3, text="Reduce by", value="reduce_by",
                        variable=self.v_compress_mode, command=self._sync_enabled).pack(side="left")
        self.e_reduce = self._entry(r3, "40", 6); self.e_reduce.pack(side="left", padx=(8, 2))
        tk.Label(r3, text="% smaller", bg=CARD, fg=MUTED, font=FONT_SM).pack(side="left")

        r4 = tk.Frame(b, bg=CARD); r4.pack(fill="x", pady=(4, 0))
        tk.Label(r4, text="Quality floor", bg=CARD, fg=TEXT, font=FONT_SM).pack(side="left")
        self.e_floor = self._entry(r4, "85", 6); self.e_floor.pack(side="left", padx=(8, 0))
        tk.Label(r4, text="(never go below, for target/reduce)", bg=CARD, fg=MUTED,
                 font=FONT_SM).pack(side="left", padx=(6, 0))

    # -- output card --
    def _build_output_card(self, parent):
        card = Card(parent, "Output")
        card.pack(fill="x", pady=(0, 12))
        b = card.body

        row = tk.Frame(b, bg=CARD); row.pack(fill="x")
        self._btn(row, "Choose folder…", self.choose_output, "ghost").pack(side="left")
        self.out_label = tk.Label(row, text="(no folder chosen)", bg=CARD, fg=MUTED,
                                  font=FONT_SM, anchor="w")
        self.out_label.pack(side="left", fill="x", expand=True, padx=(10, 0))

        # required output name prefix -> folders become <name>_v1, <name>_v2, ...
        namerow = tk.Frame(b, bg=CARD); namerow.pack(fill="x", pady=(10, 0))
        tk.Label(namerow, text="Output name", bg=CARD, fg=TEXT, font=FONT).pack(side="left")
        self.out_name = tk.StringVar(value="")
        self.out_name.trace_add("write", lambda *_: self._update_next_version_label())
        self.e_name = tk.Entry(namerow, textvariable=self.out_name, width=18, bd=0,
                               highlightthickness=1, highlightbackground=BORDER,
                               highlightcolor=ACCENT, font=FONT, bg=CARD2, fg=TEXT,
                               insertbackground=TEXT, relief="flat")
        self.e_name.pack(side="left", padx=(10, 6), ipady=2)
        tk.Label(namerow, text="(required)", bg=CARD, fg=MUTED, font=FONT_SM).pack(side="left")

        self.next_ver_label = tk.Label(b, text="", bg=CARD, fg=ACCENT, font=FONT_SM,
                                       anchor="w", justify="left")
        self.next_ver_label.pack(anchor="w", pady=(8, 0), fill="x")

    # -- action bar --
    def _build_action_bar(self):
        bar = tk.Frame(self, bg=BG)
        bar.pack(side="bottom", fill="x", padx=20, pady=(4, 12))

        top = tk.Frame(bar, bg=BG); top.pack(fill="x")
        self.run_btn = self._btn(top, "Run", self.run, "primary")
        self.run_btn.pack(side="left")
        self.cancel_btn = self._btn(top, "Cancel", self.cancel_run, "danger")
        self.cancel_btn.pack(side="left", padx=(8, 0))
        self.cancel_btn.pack_forget()          # only shown while running
        self.progress = ttk.Progressbar(top, style="Accent.Horizontal.TProgressbar",
                                        mode="determinate")
        self.progress.pack(side="left", fill="x", expand=True, padx=12, pady=6)
        self.status = tk.Label(top, text="Ready", bg=BG, fg=MUTED, font=FONT_SM, width=22,
                               anchor="e")
        self.status.pack(side="right")

        # options row: open-folder controls
        opts = tk.Frame(bar, bg=BG); opts.pack(fill="x", pady=(6, 0))
        self.v_open_done = tk.BooleanVar(value=True)
        ttk.Checkbutton(opts, text="Open output folder when done",
                        variable=self.v_open_done, style="Bar.TCheckbutton").pack(side="left")
        self.open_btn = self._btn(opts, "📂  Open output folder", self.open_output, "neutral")
        self.open_btn.pack(side="right")
        self.open_btn.configure(state="disabled")
        self._last_out_dir = None

        # log (console-like, recessed)
        logwrap = tk.Frame(bar, bg=CARD2, highlightbackground=BORDER, highlightthickness=1)
        logwrap.pack(fill="x", pady=(8, 0))
        self.log = tk.Text(logwrap, height=3, bd=0, bg=CARD2, fg=TEXT,
                           font=(_MONO, 9), wrap="none", state="disabled",
                           insertbackground=TEXT, relief="flat", padx=4)
        self.log.pack(fill="x", padx=8, pady=6)

    # ------------------------------------------------------------------ small ui helpers
    def _entry(self, master, default, width):
        e = tk.Entry(master, width=width, bd=0, highlightthickness=1,
                     highlightbackground=BORDER, highlightcolor=ACCENT, font=FONT,
                     bg=CARD2, fg=TEXT, insertbackground=TEXT,
                     disabledbackground=CARD, disabledforeground="#5f5f5f",
                     relief="flat")
        e.insert(0, default)
        return e

    def _sep(self, master):
        # beveled divider: dark line + light line, Photoshop-style
        wrap = tk.Frame(master, bg=CARD)
        wrap.pack(fill="x", pady=6)
        tk.Frame(wrap, bg=BORDER, height=1).pack(fill="x")
        tk.Frame(wrap, bg=SEP, height=1).pack(fill="x")

    def _logline(self, text, color=TEXT):
        self.log.configure(state="normal")
        self.log.insert("end", text + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _sync_enabled(self):
        def setstate(widgets, on):
            for w in widgets:
                try:
                    w.configure(state="normal" if on else "disabled")
                except tk.TclError:
                    pass
        rz = self.v_resize.get(); rm = self.v_resize_mode.get()
        setstate([self.e_edge], rz and rm == "longest_edge")
        setstate([self.e_w, self.e_h], rz and rm == "exact")
        setstate([self.e_pct], rz and rm == "percent")
        cz = self.v_compress.get(); cm = self.v_compress_mode.get()
        setstate([self.e_q], cz and cm == "quality")
        setstate([self.e_kb], cz and cm == "target_size")
        setstate([self.e_reduce], cz and cm == "reduce_by")
        setstate([self.e_floor], cz and cm in ("target_size", "reduce_by"))
        self._schedule_estimate()

    def _bind_estimate_triggers(self):
        for e in (self.e_edge, self.e_w, self.e_h, self.e_pct,
                  self.e_q, self.e_kb, self.e_reduce, self.e_floor):
            e.bind("<KeyRelease>", lambda ev: self._schedule_estimate())

    def _pick_bg_color(self):
        rgb, hexc = colorchooser.askcolor(color=self.bg_color.get(),
                                          title="JPEG background colour")
        if hexc:
            self.bg_color.set(hexc)
            self.bg_swatch.configure(bg=hexc)
            self._schedule_estimate()

    # ------------------------------------------------------------------ drag & drop
    def _register_drop(self, widget):
        widget.drop_target_register(DND_FILES)
        widget.dnd_bind("<<Drop>>", self._on_drop)
        widget.dnd_bind("<<DropEnter>>", self._on_drop_enter)
        widget.dnd_bind("<<DropLeave>>", self._on_drop_leave)

    def _on_drop_enter(self, event):
        self.drop_hint.configure(fg=ACCENT, text="⭳  Release to add")
        return event.action

    def _on_drop_leave(self, event):
        self.drop_hint.configure(fg=MUTED, text="⭳  Drag & drop images or folders here")
        return event.action

    def _on_drop(self, event):
        self._on_drop_leave(event)
        # tk.splitlist correctly handles {paths with spaces} produced by tkdnd
        added = 0
        for p in self.tk.splitlist(event.data):
            p = p.strip()
            if not p:
                continue
            if os.path.isdir(p) or os.path.isfile(p):
                if p not in self.inputs:
                    self.inputs.append(p)
                    added += 1
        self._refresh_input_list()
        if added:
            self._set_status(f"Added {added} item(s)", OKGREEN)
        return event.action

    # ------------------------------------------------------------------ input actions
    def add_images(self):
        paths = filedialog.askopenfilenames(
            title="Select images",
            filetypes=[("Images", "*.jpg *.jpeg *.png *.webp *.gif *.bmp *.tif *.tiff *.ico"),
                       ("All files", "*.*")])
        for p in paths:
            if p not in self.inputs:
                self.inputs.append(p)
        self._refresh_input_list()

    def add_folder(self):
        d = filedialog.askdirectory(title="Select a folder of images")
        if d and d not in self.inputs:
            self.inputs.append(d)
        self._refresh_input_list()

    def clear_inputs(self):
        self.inputs.clear()
        self._refresh_input_list()
        self._clear_preview()

    def remove_selected(self):
        sel = self.tree.selection()
        if not sel:
            return
        # climb to the top-level ancestor (the originally-added file/folder)
        item = sel[0]
        while self.tree.parent(item):
            item = self.tree.parent(item)
        path = self.tree_paths.get(item)
        if path in self.inputs:
            self.inputs.remove(path)
        self._refresh_input_list()
        self._clear_preview()

    # -- tree population --
    def _refresh_input_list(self):
        self.tree.delete(*self.tree.get_children())
        self.tree_paths = {}
        nfiles = 0
        total = 0
        for p in self.inputs:
            if os.path.isdir(p):
                name = os.path.basename(os.path.normpath(p)) or p
                node = self.tree.insert("", "end", text=f"📁  {name}", open=True)
                self.tree_paths[node] = p
                cnt, sz = self._add_dir_nodes(node, p)
                self.tree.item(node, text=f"📁  {name}   ({cnt})")
                nfiles += cnt; total += sz
            elif os.path.isfile(p):
                try: sz = os.path.getsize(p)
                except OSError: sz = 0
                node = self.tree.insert("", "end", text=f"🖼  {os.path.basename(p)}")
                self.tree_paths[node] = p
                nfiles += 1; total += sz
        self.input_summary.configure(
            text=f"{nfiles} image(s) · {human_size(total)} total" if nfiles else "No images added")
        self._refresh_run_state()

    def _add_dir_nodes(self, parent, dirpath):
        """Recursively add a folder's subfolders and image files. Returns (count, bytes)."""
        cnt = 0
        total = 0
        try:
            entries = sorted(os.scandir(dirpath),
                             key=lambda e: (e.is_file(), e.name.lower()))
        except OSError:
            return 0, 0
        for e in entries:
            if e.is_dir():
                node = self.tree.insert(parent, "end", text=f"📁  {e.name}", open=False)
                self.tree_paths[node] = e.path
                c, s = self._add_dir_nodes(node, e.path)
                self.tree.item(node, text=f"📁  {e.name}   ({c})")
                cnt += c; total += s
            else:
                ext = os.path.splitext(e.name)[1].lower()
                if ext in core.KNOWN_IMAGE_EXTS or ext == "":
                    node = self.tree.insert(parent, "end", text=f"🖼  {e.name}")
                    self.tree_paths[node] = e.path
                    try: total += e.stat().st_size
                    except OSError: pass
                    cnt += 1
        return cnt, total

    # -- preview / estimate --
    def _selected_file(self):
        sel = self.tree.selection()
        if not sel:
            return None
        path = self.tree_paths.get(sel[0])
        return path if path and os.path.isfile(path) else None

    def _thumb(self, path_or_img, box=(150, 138)):
        im = Image.open(path_or_img) if isinstance(path_or_img, str) else path_or_img
        im = ImageOps.exif_transpose(im)
        if im.mode not in ("RGB", "RGBA", "L"):
            im = im.convert("RGBA")
        im = im.copy()
        im.thumbnail(box, Image.LANCZOS)
        return ImageTk.PhotoImage(im)

    def _hide_after(self):
        self.preview_arrow.pack_forget()
        self.preview_img2_label.pack_forget()
        self._preview_img2 = None

    def _on_tree_select(self, _event=None):
        sel = self.tree.selection()
        if not sel:
            return
        path = self.tree_paths.get(sel[0])
        if not path:
            return
        if os.path.isdir(path):
            self._show_folder_info(path)
        elif os.path.isfile(path):
            r = self.last_results.get(path)
            if r and r.dst and os.path.isfile(r.dst):
                self._show_before_after(path, r)     # after a run
            else:
                self._show_preview(path)             # + live estimate

    def _show_preview(self, path):
        self._hide_after()
        try:
            with Image.open(path) as im:
                w, h = im.size
                fmt = im.format or "?"
            self._preview_img = self._thumb(path, (300, 138))
            self.preview_img_label.configure(image=self._preview_img, text="")
            sz = os.path.getsize(path)
            info = f"{os.path.basename(path)}\n{w}×{h} · {fmt} · {human_size(sz)}"
            self.preview_info.configure(text=info, fg=TEXT)
            self._schedule_estimate()
        except Exception as e:
            self._clear_preview(f"Cannot preview this file\n({str(e)[:60]})")

    def _show_before_after(self, src, r):
        try:
            self._preview_img = self._thumb(src, (150, 138))
            self._preview_img2 = self._thumb(r.dst, (150, 138))
            self.preview_img_label.configure(image=self._preview_img, text="")
            self.preview_img2_label.configure(image=self._preview_img2)
            self.preview_arrow.pack(side="left", padx=4)
            self.preview_img2_label.pack(side="left", padx=6)
            pct = (r.new_bytes / r.orig_bytes - 1) * 100 if r.orig_bytes else 0
            fx = f"  [{r.src_ext}→{r.dst_ext}]" if r.ext_fixed else ""
            self.preview_info.configure(
                text=(f"{os.path.basename(src)}{fx}\n"
                      f"{r.orig_size[0]}×{r.orig_size[1]} · {human_size(r.orig_bytes)}"
                      f"   →   {r.new_size[0]}×{r.new_size[1]} · {human_size(r.new_bytes)}"
                      f"   ({pct:+.0f}%)"),
                fg=OKGREEN if r.new_bytes <= r.orig_bytes else TEXT)
        except Exception as e:
            self._show_preview(src)

    def _show_folder_info(self, path):
        self._hide_after()
        cnt = 0; sz = 0
        for ap, _ in core.iter_folder_images(path):
            cnt += 1
            try: sz += os.path.getsize(ap)
            except OSError: pass
        self._preview_img = None
        self.preview_img_label.configure(image="", text="📁", font=(_UI, 30), fg=MUTED)
        self.preview_info.configure(
            text=f"{os.path.basename(os.path.normpath(path))}\n{cnt} images · {human_size(sz)}",
            fg=TEXT)

    def _clear_preview(self, msg="Select an image to preview"):
        self._hide_after()
        self._preview_img = None
        self.preview_img_label.configure(image="", text=msg, font=FONT_SM, fg=MUTED)
        self.preview_info.configure(text="")

    def _schedule_estimate(self):
        if getattr(self, "_est_after", None):
            self.after_cancel(self._est_after)
        self._est_after = self.after(350, self._run_estimate)

    def _run_estimate(self):
        self._est_after = None
        if self.running:
            return
        path = self._selected_file()
        # only when showing a live (pre-run) preview, not a before/after result
        if not path or path in self.last_results:
            return
        try:
            est = core.estimate_image(path, self._collect_options())
        except Exception:
            return
        base = self.preview_info.cget("text").split("\n")[0]
        pct = (est.new_bytes / est.orig_bytes - 1) * 100 if est.orig_bytes else 0
        self.preview_info.configure(
            text=(f"{base}\n"
                  f"{est.orig_size[0]}×{est.orig_size[1]} · {human_size(est.orig_bytes)}"
                  f"   ≈→   {est.new_size[0]}×{est.new_size[1]} · {human_size(est.new_bytes)}"
                  f"   ({pct:+.0f}%)"),
            fg=TEXT)

    # ------------------------------------------------------------------ output
    def choose_output(self):
        d = filedialog.askdirectory(title="Choose output location")
        if d:
            self.out_root.set(d)
            self.out_label.configure(text=d, fg=TEXT)
            self._update_next_version_label()

    def _update_next_version_label(self):
        root = self.out_root.get()
        name = self.out_name.get().strip() if hasattr(self, "out_name") else ""
        if not root or not os.path.isdir(root):
            self.next_ver_label.configure(text="Choose an output folder", fg=MUTED)
        elif not core._sanitize_name(name):
            self.next_ver_label.configure(text="Enter an output name to enable Run", fg=DANGER)
        else:
            nv = os.path.basename(core.next_version_dir(root, name))
            self.next_ver_label.configure(
                text=f"This run will create:  {os.path.join(root, nv)}", fg=ACCENT)
        self._refresh_run_state()

    def _refresh_run_state(self):
        """Enable Run only when inputs, an output folder, and a name are all set."""
        if not hasattr(self, "run_btn") or self.running:
            return
        ready = (bool(self.inputs)
                 and os.path.isdir(self.out_root.get() or "")
                 and bool(core._sanitize_name(self.out_name.get())))
        self.run_btn.configure(state="normal" if ready else "disabled",
                               cursor="hand2" if ready else "arrow")

    # ------------------------------------------------------------------ options
    def _int(self, entry, default):
        try:
            return int(float(entry.get()))
        except (ValueError, tk.TclError):
            return default

    def _float(self, entry, default):
        try:
            return float(entry.get())
        except (ValueError, tk.TclError):
            return default

    def _collect_options(self):
        return core.Options(
            fix_extension=self.v_fix.get(),
            resize=self.v_resize.get(),
            resize_mode=self.v_resize_mode.get(),
            max_edge=self._int(self.e_edge, 700),
            no_upscale=self.v_no_upscale.get(),
            exact_w=self._int(self.e_w, 0),
            exact_h=self._int(self.e_h, 0),
            keep_aspect=self.v_keep_aspect.get(),
            percent=self._float(self.e_pct, 50.0),
            compress=self.v_compress.get(),
            compress_mode=self.v_compress_mode.get(),
            quality=self._int(self.e_q, 85),
            target_kb=self._int(self.e_kb, 200),
            quality_floor=self._int(self.e_floor, 85),
            reduce_pct=self._float(self.e_reduce, 40.0),
            out_format=self.v_format.get(),
            strip_metadata=self.v_strip.get(),
            bg_color=self.bg_color.get(),
        )

    # ------------------------------------------------------------------ run
    def run(self):
        if self.running:
            return
        if not self.inputs:
            self._set_status("Add some images first", DANGER); return
        if not self.out_root.get() or not os.path.isdir(self.out_root.get()):
            self._set_status("Choose an output folder", DANGER); return
        name = self.out_name.get().strip()
        if not core._sanitize_name(name):
            self._set_status("Enter an output name", DANGER)
            self.e_name.focus_set()
            return

        opts = self._collect_options()
        inputs = list(self.inputs)
        out_root = self.out_root.get()

        self.running = True
        self._cancel.clear()
        self.run_btn.configure(state="disabled", text="Running…")
        self.cancel_btn.pack(side="left", padx=(8, 0))          # show Cancel
        self.open_btn.configure(state="disabled")
        self.progress.configure(value=0, maximum=100)
        self._set_status("Working…", MUTED)
        self.log.configure(state="normal"); self.log.delete("1.0", "end")
        self.log.configure(state="disabled")

        t = threading.Thread(target=self._worker, args=(inputs, out_root, opts, name),
                             daemon=True)
        t.start()
        self.after(80, self._poll)

    def cancel_run(self):
        if self.running:
            self._cancel.set()
            self._set_status("Cancelling…", DANGER)
            self.cancel_btn.configure(state="disabled")

    def _worker(self, inputs, out_root, opts, name_prefix):
        def progress(done, total, r):
            self.msg_q.put(("progress", (done, total, r)))
        try:
            out_dir, results, cancelled = core.optimize_batch(
                inputs, out_root, opts, progress=progress, name_prefix=name_prefix,
                should_cancel=self._cancel.is_set)
            self.msg_q.put(("done", (out_dir, results, cancelled)))
        except Exception as e:
            self.msg_q.put(("error", str(e)))

    def _poll(self):
        try:
            while True:
                kind, payload = self.msg_q.get_nowait()
                if kind == "progress":
                    done, total, r = payload
                    self.progress.configure(maximum=max(1, total), value=done)
                    self._set_status(f"{done}/{total}", MUTED)
                    self._logline(self._fmt_result(r))
                elif kind == "done":
                    self._on_done(*payload)
                elif kind == "error":
                    self._set_status("Error", DANGER)
                    self._logline("ERROR: " + payload)
                    self._finish()
        except queue.Empty:
            pass
        if self.running:
            self.after(80, self._poll)

    def _fmt_result(self, r):
        name = os.path.basename(r.dst or r.src)
        if r.status == "error":
            return f"✗  {name}  — {r.error}"
        if r.status == "copied-corrupt":
            return f"•  {name}  — unreadable, copied"
        fx = f"  [{r.src_ext}→{r.dst_ext}]" if r.ext_fixed else ""
        dim = f"{r.orig_size[0]}×{r.orig_size[1]}→{r.new_size[0]}×{r.new_size[1]}"
        return (f"✓  {name}{fx}  {dim}  "
                f"{human_size(r.orig_bytes)}→{human_size(r.new_bytes)}")

    def _on_done(self, out_dir, results, cancelled=False):
        ok = [r for r in results if r.ok]
        fixed = sum(1 for r in ok if r.ext_fixed)
        saved = sum(r.saved_bytes for r in ok)
        errors = sum(1 for r in results if r.status == "error")
        # remember results so the preview can show before/after per file
        self.last_results = {r.src: r for r in results if r.dst}
        self._last_out_dir = out_dir
        self.progress.configure(value=self.progress["maximum"])
        self._logline("")
        self._logline(("Cancelled — partial output → " if cancelled else "Done → ") + out_dir)
        self._logline(f"{len(ok)}/{len(results)} processed · {fixed} extension(s) fixed · "
                      f"{human_size(saved)} saved" + (f" · {errors} error(s)" if errors else ""))
        self._set_status("Cancelled" if cancelled else "Done ✓",
                         DANGER if cancelled else OKGREEN)
        self.open_btn.configure(state="normal")
        self._update_next_version_label()
        self._finish()
        # re-show the currently selected image as before/after
        self._on_tree_select()
        if self.v_open_done.get() and not cancelled:
            self.open_output()

    def open_output(self):
        d = self._last_out_dir
        if not (d and os.path.isdir(d)):
            return
        try:
            if sys.platform.startswith("win"):
                os.startfile(d)                              # noqa: bandit — Windows
            elif sys.platform == "darwin":
                subprocess.run(["open", d], check=False)     # macOS
            else:
                subprocess.run(["xdg-open", d], check=False)  # Linux
        except Exception as e:
            self._set_status(f"Can't open folder: {e}", DANGER)

    def _finish(self):
        self.running = False
        self._cancel.clear()
        self.run_btn.configure(text="Run")
        self.cancel_btn.configure(state="normal")
        self.cancel_btn.pack_forget()           # hide Cancel when idle
        self._refresh_run_state()

    def _set_status(self, text, color=MUTED):
        self.status.configure(text=text, fg=color)


def main():
    """Entry point (used by `python app.py` and the console script)."""
    app = App()
    app._sync_enabled()
    app.mainloop()


if __name__ == "__main__":
    main()
