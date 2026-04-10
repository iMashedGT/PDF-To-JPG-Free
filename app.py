"""
PDF to JPG Converter - Windows Desktop Application
===================================================
Features:
  - Drag-and-drop or browse for PDF files
  - Live per-page preview with navigation
  - Adjustable DPI with automatic max-DPI capping
  - Width / Height with unit selector (px, mm, cm, m)
  - Dimensions auto-filled from the selected PDF
  - Aspect-ratio lock with auto-update
  - Multi-PDF batch conversion into one output folder

Build:
    pyinstaller --onefile --noconsole --add-data "poppler;poppler" app.py
"""

import ctypes
import ctypes.wintypes as wt
import math
import os
import queue
import re
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageTk
from pdf2image import convert_from_path, pdfinfo_from_path

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
DEFAULT_DPI = 200
PREVIEW_DPI = 72
OUTPUT_FORMAT = "JPEG"
WINDOW_TITLE = "iMas Helper (PDF To JPG)"
WINDOW_SIZE = "920x640"
LOGO_FILE = "Logo.jpg"

# Safety limits (prevents out-of-memory crashes)
MAX_PIXELS = 200_000_000     # 200 mega-pixels (~600 MB RAM)
MAX_DIMENSION = 65535        # JPEG pixel limit per axis

# Unit definitions: how many of this unit fit in one inch
UNITS = {
    "px": None,   # special: depends on DPI
    "mm": 25.4,
    "cm": 2.54,
    "m":  0.0254,
}

# Display formatting per unit
UNIT_DECIMALS = {"px": 0, "mm": 1, "cm": 2, "m": 4}

# ---------------------------------------------------------------------------
# Win32 drag-and-drop via ctypes  (no external dependency)
# ---------------------------------------------------------------------------
# Uses a queue + tkinter polling so the Win32 callback never touches
# Python objects directly.  This avoids the GIL crash that windnd has
# on Python 3.12+.
# ---------------------------------------------------------------------------

WM_DROPFILES = 0x0233
GWL_WNDPROC = -4

WNDPROCTYPE = ctypes.WINFUNCTYPE(
    ctypes.c_long, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM,
)

_user32 = ctypes.windll.user32
_shell32 = ctypes.windll.shell32

# -- function signatures ---------------------------------------------------
_user32.GetWindowLongPtrW.restype = ctypes.c_void_p
_user32.GetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int]

_user32.SetWindowLongPtrW.restype = ctypes.c_void_p
_user32.SetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_void_p]

_user32.CallWindowProcW.restype = ctypes.c_long
_user32.CallWindowProcW.argtypes = [
    ctypes.c_void_p, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM,
]

_user32.GetParent.restype = wt.HWND
_user32.GetParent.argtypes = [wt.HWND]

_shell32.DragAcceptFiles.argtypes = [wt.HWND, wt.BOOL]
_shell32.DragQueryFileW.restype = wt.UINT
_shell32.DragQueryFileW.argtypes = [
    wt.HANDLE, wt.UINT, ctypes.c_wchar_p, wt.UINT,
]
_shell32.DragFinish.argtypes = [wt.HANDLE]


def setup_file_drop(tk_root, callback):
    """Enable native file drag-and-drop on a tkinter window.

    *callback(list[str])* is called on the **main** thread via
    ``root.after()`` polling -- never from a Win32 thread.
    """
    tk_root.update_idletasks()  # ensure window exists

    # Get the top-level Win32 HWND that wraps the Tk frame
    hwnd = _user32.GetParent(tk_root.winfo_id())

    # Tell Windows this window accepts file drops
    _shell32.DragAcceptFiles(hwnd, True)

    # Save original window procedure
    old_proc = _user32.GetWindowLongPtrW(hwnd, GWL_WNDPROC)

    # Thread-safe queue -- the wndproc only does queue.put()
    drop_q = queue.Queue()

    def _wndproc(hwnd, msg, wparam, lparam):
        if msg == WM_DROPFILES:
            hdrop = wparam
            count = _shell32.DragQueryFileW(hdrop, 0xFFFFFFFF, None, 0)
            files = []
            for i in range(count):
                buf_len = _shell32.DragQueryFileW(hdrop, i, None, 0) + 1
                buf = ctypes.create_unicode_buffer(buf_len)
                _shell32.DragQueryFileW(hdrop, i, buf, buf_len)
                files.append(buf.value)
            _shell32.DragFinish(hdrop)
            drop_q.put(files)
            return 0
        return _user32.CallWindowProcW(old_proc, hwnd, msg, wparam, lparam)

    proc = WNDPROCTYPE(_wndproc)

    # Store references on the root to prevent garbage collection
    tk_root._drop_proc = proc
    tk_root._drop_queue = drop_q

    _user32.SetWindowLongPtrW(hwnd, GWL_WNDPROC, ctypes.cast(proc, ctypes.c_void_p))

    # Poll the queue from tkinter's own event loop (100 % GIL-safe)
    def _poll():
        try:
            while True:
                files = drop_q.get_nowait()
                callback(files)
        except queue.Empty:
            pass
        tk_root.after(120, _poll)

    _poll()


# ---------------------------------------------------------------------------
# Asset path helper
# ---------------------------------------------------------------------------

def _asset_path(filename: str) -> str:
    """Return absolute path to a bundled asset file.

    Works both when running as a script and from a PyInstaller .exe.
    """
    if getattr(sys, "frozen", False):
        base = sys._MEIPASS
    else:
        base = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base, filename)


def _load_icon(root):
    """Load Logo.jpg and set it as the window icon."""
    try:
        logo_path = _asset_path(LOGO_FILE)
        if not os.path.isfile(logo_path):
            return
        logo_img = Image.open(logo_path)
        logo_img = logo_img.resize((64, 64), Image.LANCZOS)
        icon = ImageTk.PhotoImage(logo_img)
        root.iconphoto(True, icon)
        root._icon_ref = icon  # prevent garbage collection
    except Exception:
        pass  # no icon is fine, don't crash


# ---------------------------------------------------------------------------
# Poppler
# ---------------------------------------------------------------------------

def _get_poppler_path() -> str:
    if getattr(sys, "frozen", False):
        base = sys._MEIPASS
    else:
        base = os.path.dirname(os.path.abspath(__file__))
    poppler_bin = os.path.join(base, "poppler", "Library", "bin")
    if not os.path.isdir(poppler_bin):
        raise FileNotFoundError(
            f"Poppler binaries not found at:\n{poppler_bin}\n\n"
            "Run  python setup_poppler.py  to download them automatically,\n"
            "or place the Poppler binaries in  poppler/Library/bin/  manually."
        )
    return poppler_bin


POPPLER_PATH = None


def _resolve_poppler():
    global POPPLER_PATH
    if POPPLER_PATH is None:
        POPPLER_PATH = _get_poppler_path()
    return POPPLER_PATH


# ---------------------------------------------------------------------------
# PDF helpers
# ---------------------------------------------------------------------------

def _get_pdf_info(pdf_path: str) -> dict:
    """Return pdfinfo dict with an additional 'PageSizePts' key."""
    info = pdfinfo_from_path(pdf_path, poppler_path=_resolve_poppler())
    raw = info.get("Page size", "")
    m = re.match(r"([\d.]+)\s*x\s*([\d.]+)", raw)
    if m:
        info["PageSizePts"] = (float(m.group(1)), float(m.group(2)))
    else:
        info["PageSizePts"] = None
    return info


def _render_page(pdf_path: str, page: int, dpi: int) -> Image.Image:
    images = convert_from_path(
        pdf_path, dpi=dpi, poppler_path=_resolve_poppler(),
        fmt="png", first_page=page, last_page=page,
    )
    img = images[0]
    del images
    return img


# ---------------------------------------------------------------------------
# Unit conversion
# ---------------------------------------------------------------------------

def pts_to_unit(pts: float, unit: str, dpi: int) -> float:
    """Convert PDF points to the requested display unit."""
    inches = pts / 72.0
    if unit == "px":
        return inches * dpi
    return inches * UNITS[unit]


def unit_to_px(value: float, unit: str, dpi: int) -> int:
    """Convert a display-unit value to output pixels."""
    if unit == "px":
        return int(round(value))
    inches = value / UNITS[unit]
    return int(round(inches * dpi))


def _format_val(value: float, unit: str) -> str:
    dec = UNIT_DECIMALS[unit]
    return f"{value:.{dec}f}"


# ---------------------------------------------------------------------------
# Max DPI calculation
# ---------------------------------------------------------------------------

def compute_max_dpi(w_pts: float, h_pts: float) -> int:
    """Return the highest DPI that stays within safety limits."""
    w_in = w_pts / 72.0
    h_in = h_pts / 72.0
    if w_in <= 0 or h_in <= 0:
        return 600
    max_by_w = MAX_DIMENSION / w_in
    max_by_h = MAX_DIMENSION / h_in
    max_by_mem = math.sqrt(MAX_PIXELS / (w_in * h_in))
    return int(min(max_by_w, max_by_h, max_by_mem))


# ---------------------------------------------------------------------------
# Resize helper
# ---------------------------------------------------------------------------

def resize_image(img: Image.Image, width_px, height_px, keep_aspect: bool):
    if not width_px and not height_px:
        return img
    orig_w, orig_h = img.size
    if width_px and not height_px:
        ratio = width_px / orig_w
        height_px = int(orig_h * ratio)
    elif height_px and not width_px:
        ratio = height_px / orig_h
        width_px = int(orig_w * ratio)
    elif keep_aspect:
        cp = img.copy()
        cp.thumbnail((width_px, height_px), Image.LANCZOS)
        return cp
    return img.resize((width_px, height_px), Image.LANCZOS)


# ---------------------------------------------------------------------------
# Batch conversion (worker thread)
# ---------------------------------------------------------------------------

def convert_batch(pdf_list, output_dir, dpi, width_px, height_px, keep_aspect,
                  on_progress, on_page, on_done, on_error):
    try:
        poppler = _resolve_poppler()
        page_counts = {}
        for pdf in pdf_list:
            on_progress(f"Reading: {os.path.basename(pdf)} ...")
            info = pdfinfo_from_path(pdf, poppler_path=poppler)
            page_counts[pdf] = info["Pages"]

        grand_total = sum(page_counts.values())
        done = 0
        multi = len(pdf_list) > 1

        for pdf in pdf_list:
            total = page_counts[pdf]
            base_name = os.path.splitext(os.path.basename(pdf))[0]
            for pg in range(1, total + 1):
                done += 1
                on_progress(
                    f"[{done}/{grand_total}]  {base_name}  "
                    f"page {pg}/{total} ..."
                )
                images = convert_from_path(
                    pdf, dpi=dpi, poppler_path=poppler, fmt=OUTPUT_FORMAT,
                    first_page=pg, last_page=pg,
                )
                img = images[0]; del images
                img = resize_image(img, width_px, height_px, keep_aspect)
                fname = (f"{base_name}_page_{pg}.jpg" if multi
                         else f"page_{pg}.jpg")
                img.save(os.path.join(output_dir, fname), OUTPUT_FORMAT)
                del img
                on_page(done, grand_total)
        on_done(grand_total)
    except Exception as exc:
        on_error(str(exc))


# ---------------------------------------------------------------------------
# Application
# ---------------------------------------------------------------------------

class App:
    def __init__(self) -> None:
        self.root = tk.Tk()
        self.root.title(WINDOW_TITLE)
        self.root.geometry(WINDOW_SIZE)
        self.root.minsize(800, 540)
        _load_icon(self.root)

        # PDF data
        self.pdf_files: list[str] = []
        self.pdf_pages: dict[str, int] = {}
        self.pdf_size_pts: dict[str, tuple[float, float]] = {}

        # Preview state
        self._pv_pdf: str | None = None
        self._pv_page = 0
        self._pv_total = 0
        self._pv_tk: ImageTk.PhotoImage | None = None

        # Dimension state
        self._page_w_pts = 0.0
        self._page_h_pts = 0.0
        self._aspect = 1.0
        self._updating = False

        self._converting = False

        self._build_ui()

        # Native Win32 drag-and-drop (GIL-safe, no external library)
        try:
            setup_file_drop(self.root, self._on_drop)
            self._has_dnd = True
        except Exception:
            self._has_dnd = False

    # ======================================================================
    # UI construction
    # ======================================================================

    def _build_ui(self):
        top = tk.Frame(self.root)
        top.pack(fill="both", expand=True, padx=10, pady=(10, 0))
        self._build_left(top)
        self._build_right(top)
        self._build_bottom()

    # -- left: file list + settings ----------------------------------------

    def _build_left(self, parent):
        left = tk.Frame(parent, width=330)
        left.pack(side="left", fill="y", padx=(0, 10))
        left.pack_propagate(False)

        # file list header
        hdr = tk.Frame(left)
        hdr.pack(fill="x")
        tk.Label(hdr, text="PDF Files", font=("Segoe UI", 10, "bold")
                 ).pack(side="left")
        tk.Label(hdr, text="(drop files here)", fg="#999",
                 font=("Segoe UI", 8)).pack(side="left", padx=6)

        lf = tk.Frame(left)
        lf.pack(fill="both", expand=True, pady=(4, 0))
        self.listbox = tk.Listbox(lf, selectmode="extended",
                                  activestyle="dotbox")
        sb = tk.Scrollbar(lf, command=self.listbox.yview)
        self.listbox.config(yscrollcommand=sb.set)
        self.listbox.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.listbox.bind("<<ListboxSelect>>", self._on_listbox_select)

        bf = tk.Frame(left)
        bf.pack(fill="x", pady=6)
        tk.Button(bf, text="Add PDF(s)", width=10,
                  command=self._add_pdfs).pack(side="left", padx=(0, 4))
        tk.Button(bf, text="Remove", width=10,
                  command=self._remove_selected).pack(side="left", padx=(0, 4))
        tk.Button(bf, text="Clear All", width=10,
                  command=self._clear_all).pack(side="left")

        # ---- settings ----
        sf = tk.LabelFrame(left, text="Settings", padx=10, pady=8)
        sf.pack(fill="x", pady=(4, 0))

        # DPI
        r1 = tk.Frame(sf); r1.pack(fill="x", pady=2)
        tk.Label(r1, text="DPI:", width=8, anchor="w").pack(side="left")
        self.dpi_var = tk.IntVar(value=DEFAULT_DPI)
        self.dpi_spin = tk.Spinbox(
            r1, from_=72, to=2400, increment=50,
            textvariable=self.dpi_var, width=7,
            command=self._on_dpi_spin,
        )
        self.dpi_spin.pack(side="left")
        self.dpi_spin.bind("<Return>", lambda e: self._on_dpi_spin())
        self.dpi_spin.bind("<FocusOut>", lambda e: self._on_dpi_spin())
        self.max_dpi_lbl = tk.Label(r1, text="", fg="#b00",
                                    font=("Segoe UI", 8))
        self.max_dpi_lbl.pack(side="left", padx=6)

        # Unit
        r_unit = tk.Frame(sf); r_unit.pack(fill="x", pady=2)
        tk.Label(r_unit, text="Unit:", width=8, anchor="w").pack(side="left")
        self.unit_var = tk.StringVar(value="px")
        ttk.Combobox(r_unit, textvariable=self.unit_var,
                     values=list(UNITS.keys()), state="readonly",
                     width=6).pack(side="left")
        self.unit_var.trace_add("write", self._on_unit_change)

        # Width
        r2 = tk.Frame(sf); r2.pack(fill="x", pady=2)
        tk.Label(r2, text="Width:", width=8, anchor="w").pack(side="left")
        self.width_var = tk.StringVar(value="")
        tk.Entry(r2, textvariable=self.width_var, width=10).pack(side="left")
        self.width_unit_lbl = tk.Label(r2, text="px", fg="#888", width=4,
                                       anchor="w")
        self.width_unit_lbl.pack(side="left")
        self.width_var.trace_add("write", self._on_width_change)

        # Height
        r3 = tk.Frame(sf); r3.pack(fill="x", pady=2)
        tk.Label(r3, text="Height:", width=8, anchor="w").pack(side="left")
        self.height_var = tk.StringVar(value="")
        tk.Entry(r3, textvariable=self.height_var, width=10).pack(side="left")
        self.height_unit_lbl = tk.Label(r3, text="px", fg="#888", width=4,
                                        anchor="w")
        self.height_unit_lbl.pack(side="left")
        self.height_var.trace_add("write", self._on_height_change)

        # Aspect ratio
        self.aspect_var = tk.BooleanVar(value=True)
        tk.Checkbutton(sf, text="Keep aspect ratio",
                       variable=self.aspect_var).pack(anchor="w", pady=(4, 0))

    # -- right: preview ----------------------------------------------------

    def _build_right(self, parent):
        right = tk.Frame(parent)
        right.pack(side="right", fill="both", expand=True)
        tk.Label(right, text="Preview", font=("Segoe UI", 10, "bold")
                 ).pack(anchor="w")
        self.canvas = tk.Canvas(right, bg="#e8e8e8", highlightthickness=0)
        self.canvas.pack(fill="both", expand=True, pady=(4, 0))
        self._c_txt = self.canvas.create_text(
            0, 0, text="Select a PDF to preview", fill="#888",
            font=("Segoe UI", 11))
        self._c_img = self.canvas.create_image(0, 0, anchor="center")
        self.canvas.bind("<Configure>", self._on_canvas_resize)

        nav = tk.Frame(right)
        nav.pack(fill="x", pady=6)
        self.prev_btn = tk.Button(nav, text="< Prev", width=8,
                                  command=self._prev_page, state="disabled")
        self.prev_btn.pack(side="left")
        self.page_var = tk.StringVar(value="Page  -  /  -")
        tk.Label(nav, textvariable=self.page_var, width=18).pack(
            side="left", padx=8)
        self.next_btn = tk.Button(nav, text="Next >", width=8,
                                  command=self._next_page, state="disabled")
        self.next_btn.pack(side="left")

    # -- bottom: output, progress, convert ---------------------------------

    def _build_bottom(self):
        bot = tk.Frame(self.root, padx=10, pady=8)
        bot.pack(fill="x", side="bottom")

        of = tk.Frame(bot); of.pack(fill="x", pady=(0, 6))
        tk.Label(of, text="Output Folder:").pack(side="left")
        self.output_var = tk.StringVar()
        tk.Entry(of, textvariable=self.output_var,
                 state="readonly").pack(side="left", fill="x",
                                        expand=True, padx=6)
        tk.Button(of, text="Browse ...",
                  command=self._browse_output).pack(side="right")

        self.progress = ttk.Progressbar(bot, orient="horizontal",
                                        mode="determinate")
        self.progress.pack(fill="x", pady=(0, 4))

        row = tk.Frame(bot); row.pack(fill="x")
        self.status_var = tk.StringVar(value="Ready")
        tk.Label(row, textvariable=self.status_var, fg="#555",
                 anchor="w").pack(side="left", fill="x", expand=True)
        self.convert_btn = tk.Button(
            row, text="Convert All", width=16,
            bg="#4CAF50", fg="white", font=("Segoe UI", 10, "bold"),
            activebackground="#45a049", command=self._start_convert)
        self.convert_btn.pack(side="right")

    # ======================================================================
    # Drag & drop  (callback runs on main thread via queue polling)
    # ======================================================================

    def _on_drop(self, files: list[str]):
        for path in files:
            path = path.strip().strip('"')
            if path.lower().endswith(".pdf"):
                self._add_single_pdf(path)

    # ======================================================================
    # PDF list management
    # ======================================================================

    def _add_pdfs(self):
        paths = filedialog.askopenfilenames(
            title="Select PDF file(s)",
            filetypes=[("PDF files", "*.pdf")],
        )
        for p in paths:
            self._add_single_pdf(p)

    def _add_single_pdf(self, path: str):
        if path in self.pdf_pages:
            return
        try:
            info = _get_pdf_info(path)
        except Exception as exc:
            messagebox.showerror("Error", f"Cannot read:\n{path}\n\n{exc}")
            return
        count = info["Pages"]
        size = info.get("PageSizePts")
        self.pdf_files.append(path)
        self.pdf_pages[path] = count
        if size:
            self.pdf_size_pts[path] = size
        self.listbox.insert("end",
                            f"{os.path.basename(path)}  ({count} pages)")
        if self.listbox.size() == 1:
            self.listbox.selection_set(0)
            self._on_listbox_select(None)

    def _remove_selected(self):
        for idx in reversed(self.listbox.curselection()):
            p = self.pdf_files.pop(idx)
            del self.pdf_pages[p]
            self.pdf_size_pts.pop(p, None)
            self.listbox.delete(idx)
        self._clear_preview()

    def _clear_all(self):
        self.pdf_files.clear()
        self.pdf_pages.clear()
        self.pdf_size_pts.clear()
        self.listbox.delete(0, "end")
        self._clear_preview()
        self._page_w_pts = 0
        self._page_h_pts = 0

    # ======================================================================
    # Dimension / DPI logic  (CorelDRAW-style behaviour)
    # ======================================================================

    def _fill_dimensions_from_page(self):
        if self._page_w_pts <= 0:
            return
        unit = self.unit_var.get()
        dpi = self._safe_dpi()
        w = pts_to_unit(self._page_w_pts, unit, dpi)
        h = pts_to_unit(self._page_h_pts, unit, dpi)
        self._aspect = w / h if h else 1.0
        self._set_wh(w, h, unit)
        self._update_max_dpi_label()

    def _set_wh(self, w: float, h: float, unit: str):
        self._updating = True
        self.width_var.set(_format_val(w, unit))
        self.height_var.set(_format_val(h, unit))
        self._updating = False

    def _safe_dpi(self) -> int:
        try:
            v = self.dpi_var.get()
            return max(1, v)
        except (tk.TclError, ValueError):
            return DEFAULT_DPI

    def _clamp_dpi(self):
        if self._page_w_pts <= 0:
            return
        mx = compute_max_dpi(self._page_w_pts, self._page_h_pts)
        dpi = self._safe_dpi()
        if dpi > mx:
            self._updating = True
            self.dpi_var.set(mx)
            self._updating = False
            self.status_var.set(
                f"DPI clamped to {mx} (maximum for this page size)")

    def _update_max_dpi_label(self):
        if self._page_w_pts <= 0:
            self.max_dpi_lbl.config(text="")
            return
        mx = compute_max_dpi(self._page_w_pts, self._page_h_pts)
        self.max_dpi_lbl.config(text=f"max: {mx}")

    # -- settings callbacks ------------------------------------------------

    def _on_dpi_spin(self):
        if self._updating:
            return
        self._clamp_dpi()
        self._fill_dimensions_from_page()

    def _on_unit_change(self, *_args):
        if self._updating:
            return
        unit = self.unit_var.get()
        self.width_unit_lbl.config(text=unit)
        self.height_unit_lbl.config(text=unit)
        self._fill_dimensions_from_page()

    def _on_width_change(self, *_args):
        if self._updating or not self.aspect_var.get():
            return
        try:
            w = float(self.width_var.get())
        except ValueError:
            return
        if self._aspect <= 0:
            return
        h = w / self._aspect
        unit = self.unit_var.get()
        self._updating = True
        self.height_var.set(_format_val(h, unit))
        self._updating = False

    def _on_height_change(self, *_args):
        if self._updating or not self.aspect_var.get():
            return
        try:
            h = float(self.height_var.get())
        except ValueError:
            return
        if self._aspect <= 0:
            return
        w = h * self._aspect
        unit = self.unit_var.get()
        self._updating = True
        self.width_var.set(_format_val(w, unit))
        self._updating = False

    # ======================================================================
    # Preview
    # ======================================================================

    def _on_listbox_select(self, _event):
        sel = self.listbox.curselection()
        if not sel:
            return
        pdf = self.pdf_files[sel[0]]

        if pdf in self.pdf_size_pts:
            self._page_w_pts, self._page_h_pts = self.pdf_size_pts[pdf]
        else:
            self._page_w_pts, self._page_h_pts = 0.0, 0.0
        self._clamp_dpi()
        self._fill_dimensions_from_page()
        self._update_max_dpi_label()

        if pdf == self._pv_pdf:
            return
        self._pv_pdf = pdf
        self._pv_total = self.pdf_pages[pdf]
        self._pv_page = 1
        self._load_preview()

    def _prev_page(self):
        if self._pv_page > 1:
            self._pv_page -= 1
            self._load_preview()

    def _next_page(self):
        if self._pv_page < self._pv_total:
            self._pv_page += 1
            self._load_preview()

    def _load_preview(self):
        pdf, pg, tot = self._pv_pdf, self._pv_page, self._pv_total
        self.page_var.set(f"Page  {pg}  /  {tot}")
        self.prev_btn.config(state="normal" if pg > 1 else "disabled")
        self.next_btn.config(state="normal" if pg < tot else "disabled")

        def _worker():
            try:
                img = _render_page(pdf, pg, PREVIEW_DPI)
                self.root.after(0, self._show_preview, img)
            except Exception:
                pass
        threading.Thread(target=_worker, daemon=True).start()

    def _show_preview(self, pil_img: Image.Image):
        cw = self.canvas.winfo_width()
        ch = self.canvas.winfo_height()
        if cw < 10 or ch < 10:
            return
        pil_img.thumbnail((cw - 20, ch - 20), Image.LANCZOS)
        self._pv_tk = ImageTk.PhotoImage(pil_img)
        self.canvas.itemconfig(self._c_img, image=self._pv_tk)
        self.canvas.coords(self._c_img, cw // 2, ch // 2)
        self.canvas.itemconfig(self._c_txt, text="")

    def _on_canvas_resize(self, _e):
        cw = self.canvas.winfo_width()
        ch = self.canvas.winfo_height()
        self.canvas.coords(self._c_txt, cw // 2, ch // 2)
        self.canvas.coords(self._c_img, cw // 2, ch // 2)

    def _clear_preview(self):
        self._pv_pdf = None
        self._pv_page = self._pv_total = 0
        self._pv_tk = None
        self.canvas.itemconfig(self._c_img, image="")
        self.canvas.itemconfig(self._c_txt, text="Select a PDF to preview")
        self.page_var.set("Page  -  /  -")
        self.prev_btn.config(state="disabled")
        self.next_btn.config(state="disabled")

    # ======================================================================
    # Output folder
    # ======================================================================

    def _browse_output(self):
        d = filedialog.askdirectory(title="Select output folder")
        if d:
            self.output_var.set(d)

    # ======================================================================
    # Conversion
    # ======================================================================

    def _parse_dim(self, var: tk.StringVar) -> int | None:
        raw = var.get().strip()
        if not raw:
            return None
        try:
            val = float(raw)
        except ValueError:
            return None
        if val <= 0:
            return None
        return unit_to_px(val, self.unit_var.get(), self._safe_dpi())

    def _start_convert(self):
        if self._converting:
            return
        if not self.pdf_files:
            messagebox.showwarning("No files", "Add at least one PDF first.")
            return

        output_dir = self.output_var.get().strip()
        if not output_dir:
            output_dir = filedialog.askdirectory(title="Select output folder")
            if not output_dir:
                return
            self.output_var.set(output_dir)

        dpi = self._safe_dpi()
        width_px = self._parse_dim(self.width_var)
        height_px = self._parse_dim(self.height_var)
        keep_aspect = self.aspect_var.get()

        self._converting = True
        self.convert_btn.config(state="disabled")
        self.progress["value"] = 0
        self.status_var.set("Starting ...")

        threading.Thread(
            target=convert_batch,
            args=(
                list(self.pdf_files), output_dir, dpi,
                width_px, height_px, keep_aspect,
                self._cb_progress, self._cb_page,
                self._cb_done, self._cb_error,
            ),
            daemon=True,
        ).start()

    # -- thread-safe callbacks ---------------------------------------------

    def _cb_progress(self, msg):
        self.root.after(0, self.status_var.set, msg)

    def _cb_page(self, cur, total):
        pct = int(cur / total * 100)
        self.root.after(0, self._set_prog, pct)

    def _set_prog(self, v):
        self.progress["value"] = v

    def _cb_done(self, total):
        def _ui():
            self._converting = False
            self.convert_btn.config(state="normal")
            self.progress["value"] = 100
            self.status_var.set("Ready")
            messagebox.showinfo(
                "Done",
                f"Converted {total} page(s) to JPG successfully!")
            self.progress["value"] = 0
        self.root.after(0, _ui)

    def _cb_error(self, msg):
        def _ui():
            self._converting = False
            self.convert_btn.config(state="normal")
            self.progress["value"] = 0
            self.status_var.set("Ready")
            messagebox.showerror("Conversion Error", msg)
        self.root.after(0, _ui)

    # ======================================================================
    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    App().run()
