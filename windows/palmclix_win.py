#!/usr/bin/env python3
"""PalmClix for Windows 2.0: the original camera-shaped interface.

A frameless window drawn from the original MyDSC artwork. Every option lives
in the right-click menu (File / Edit / View / Go / Camera / Window) and in
keyboard shortcuts, mirroring the macOS menu bar.

Downloads stay inside PalmClix (%LOCALAPPDATA%\\PalmClix\\Sessions) until a
new download replaces them; Save writes copies into one folder holding only
the photos. Edit image opens the original Image Process dialog; Transfer
opens the selected photos in your image viewer; double-click a photo for the
Photo Close-Up.

USB work and decoding are done by the shared read-only backend (palmclix.py,
packaged as palmclix_backend.exe), run as a child process so the window never
freezes. This file is the Tk front end only; everything else is in
palmclix_core.py (tested headless) and palmclix_selftest.py (hidden flags).
"""
from __future__ import annotations

import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path

HIDDEN_MODES = ("--self-test", "--dump-luts", "--render-snapshots")


def hidden_mode_requested(argv=None) -> bool:
    """A verification run (build_windows.ps1, CI): it must never wait on a dialog."""
    argv = sys.argv[1:] if argv is None else argv
    return bool(argv) and argv[0] in HIDDEN_MODES


try:
    from PIL import Image

    import palmclix_core as core
    from palmclix_core import APP_VERSION, H, IS_WINDOWS, KEY_HEX, W
except Exception:
    # A packaging gap. A hidden-flag run of the windowed exe ends with a crash-log entry
    # and exit code 1: PyInstaller's error box would wait for a click nobody makes.
    if __name__ == "__main__" and hidden_mode_requested():
        try:
            with open(Path(os.environ.get("TEMP") or tempfile.gettempdir()) / "PalmClix-crash.log", "a",
                      encoding="utf-8") as handle:
                handle.write(f"--- {datetime.now():%Y-%m-%d %H:%M:%S} PalmClix for Windows\n{traceback.format_exc()}")
        except OSError:
            pass
        sys.exit(1)
    raise

try:
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk
    from tkinter import font as tkfont

    from PIL import ImageTk
except ImportError:      # a Python without Tk: the hidden verification modes still work
    tk = filedialog = messagebox = ttk = tkfont = ImageTk = None

CLOSEUP_BACKGROUND = "#333333"
USB_ACTIVITIES = ("download", "usbCheck")    # a helper process has the camera open

RECOVERY_PROMPT = (
    "Windows DSC transferred seven frames while the catalog reported eight slots. Slot 1 (marker 0x01) "
    "has NO known decoding rule — PalmClix skips it exactly like the original software — and the "
    "captured USB traffic contains NO extra frame. This one-time experiment reads at most ONE "
    "additional stream after the recognized photos have been received. It cannot address slot 1 "
    "directly. It may time out, return duplicate data, or leave the camera requiring reconnection. "
    "Only proceed after backing up your photos through Windows XP. No erase command is included. "
    "This is NOT guaranteed recovery.")
RECOVERY_NOTICE = (
    "A candidate raw sensor frame was stored in this session's recovery folder. This does NOT confirm "
    "recovery of catalog slot 1; the normal photos are unaffected. Copy the folder somewhere safe "
    "before downloading again, because a new download replaces this session.")
DRIVER_HELP = (
    "Windows needs a generic USB driver before PalmClix can talk to the camera.\n\n"
    "1. Plug in the camera.\n"
    "2. Download Zadig from https://zadig.akeo.ie and run it.\n"
    "3. Options ▸ List All Devices, then choose the device with USB ID 2770 9120.\n"
    "4. Select the WinUSB driver and click Install/Replace Driver.\n\n"
    "This replaces the original XP driver for that camera only. To go back, "
    "uninstall the device in Device Manager.")
ABOUT_TEXT = (
    "The PalmClix keychain camera software (2002), revived for Windows.\n"
    "Download Ctrl+D · Save Ctrl+S · Edit Image Ctrl+E · Transfer Ctrl+T\n"
    "Downloaded photos stay in PalmClix until a new download replaces them.\n"
    "Right-click the camera for every other option.\n\n"
    "Compressed photos are decoded with a port of libgphoto2's SQ905 decoder "
    "(© 2003 Theodore Kilgore, LGPL-2.1-or-later). USB access uses libusb "
    "(© 2001 Johannes Erdfelt and other libusb authors, LGPL-2.1-or-later). "
    "The licence texts are in the LICENSES folder next to PalmClix.exe; see NOTICE.md.")


# ---------------------------------------------------------------------------
# Crash log and Windows helpers


def append_crash_log(text: str):
    """Appends to %TEMP%\\PalmClix-crash.log (the windowed exe has no console)."""
    path = core.crash_log_path()
    try:
        if path.exists() and path.stat().st_size > 1_000_000:
            path.unlink()
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(f"--- {datetime.now():%Y-%m-%d %H:%M:%S} PalmClix for Windows {APP_VERSION}\n{text.rstrip()}\n")
    except OSError:
        pass


def pictures_folder() -> Path:
    """The user's Pictures folder (also when OneDrive or Group Policy moved it)."""
    if IS_WINDOWS:
        try:
            import ctypes
            from ctypes import wintypes

            class GUID(ctypes.Structure):
                _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                            ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]
            folder_id = GUID(0x33E28130, 0x4E1E, 0x4676,           # FOLDERID_Pictures
                             (ctypes.c_ubyte * 8)(0x83, 0x5A, 0x98, 0x39, 0x5C, 0x3B, 0xC3, 0xBB))
            path = ctypes.c_wchar_p()
            if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(folder_id), 0, None, ctypes.byref(path)) == 0:
                try:
                    if path.value:
                        return Path(path.value)
                finally:
                    ctypes.windll.ole32.CoTaskMemFree(path)
        except Exception:
            pass
    return Path.home() / "Pictures"


def work_area(root) -> tuple:
    """(x, y, width, height) of the primary screen without the taskbar."""
    if IS_WINDOWS:
        try:
            import ctypes
            from ctypes import wintypes
            rect = wintypes.RECT()
            if ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0):  # SPI_GETWORKAREA
                return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top
        except Exception:
            pass
    return 0, 0, root.winfo_screenwidth(), root.winfo_screenheight()


def open_path(path) -> str | None:
    """Opens a file or folder with its default program; returns an error text or None."""
    try:
        if IS_WINDOWS:
            os.startfile(str(path))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(path)])
        else:
            subprocess.Popen(["xdg-open", str(path)])
    except OSError as exc:
        return str(exc)
    return None


def reveal(paths) -> str | None:
    """Shows one item selected in File Explorer, or the folder holding several."""
    paths = [Path(p) for p in paths]
    if not paths:
        return None
    if len(paths) > 1:
        return open_path(paths[0].parent)
    if IS_WINDOWS:
        try:
            subprocess.Popen(f'explorer /select,"{os.path.normpath(paths[0])}"')
        except OSError as exc:
            return str(exc)
        return None
    return open_path(paths[0].parent)


# ---------------------------------------------------------------------------
# Dialogs (ordinary framed windows; never colour-keyed)


def press_return(top, default_action):
    """Enter in a dialog presses the push button that has the focus, as everywhere on
    Windows (Tab to Cancel, then Enter, cancels); anywhere else it is the default action.
    ttk buttons have no Enter binding of their own, so the key reaches the dialog."""
    try:
        focused = top.focus_get()
    except (KeyError, tk.TclError):      # the focus is in a Tk-internal widget
        focused = None
    if isinstance(focused, ttk.Button):
        focused.invoke()
    else:
        default_action()
    return "break"


def default_follows_focus(buttons, default_button):
    """As in Windows dialogs, the focused push button shows the default ring, otherwise
    the dialog's default button does: the highlighted button is the one Enter presses."""
    def mark(chosen):
        for button in buttons:
            button.configure(default="active" if button is chosen else "normal")
    for button in buttons:
        button.bind("<FocusIn>", lambda event, chosen=button: mark(chosen), add="+")
        button.bind("<FocusOut>", lambda event: mark(default_button), add="+")


class _Dialog:
    """A modal Toplevel: transient to the camera window, grabbed, centred over it."""

    def __init__(self, app, title):
        self.app = app
        self.result = None
        self.top = tk.Toplevel(app.root)
        self.top.withdraw()
        self.top.title(title)
        self.top.resizable(False, False)
        self.top.transient(app.root)

    def place_over_camera(self):
        top, root = self.top, self.app.root
        top.update_idletasks()
        width, height = top.winfo_reqwidth(), top.winfo_reqheight()
        x = root.winfo_x() + (W - width) // 2
        y = root.winfo_y() + (H - height) // 2
        vx, vy, vw, vh = work_area(root)
        x = max(vx, min(x, vx + vw - width))
        y = max(vy, min(y, vy + vh - height))
        top.geometry(f"+{x}+{y}")

    def show_modal(self, focus=None):
        root = self.app.root
        if root.state() == "iconic":
            root.deiconify()
        self.top.deiconify()
        self.top.lift()
        self.top.wait_visibility()
        self.top.grab_set()
        (focus or self.top).focus_force()
        self.top.wait_window()
        return self.result

    def close(self, result=None):
        self.result = result
        try:
            self.top.grab_release()
        except tk.TclError:
            pass
        self.top.destroy()


class AskDialog(_Dialog):
    """A question with custom buttons (Tk's message boxes cannot relabel theirs)."""

    def __init__(self, app, title, text, buttons, default, cancel):
        super().__init__(app, title)
        self.cancel_choice = cancel
        body = ttk.Frame(self.top, padding=(18, 16, 18, 14))
        body.pack(fill="both", expand=True)
        bold = tkfont.nametofont("TkDefaultFont").copy()
        bold.configure(weight="bold")
        self.bold = bold
        ttk.Label(body, text=title, font=bold, wraplength=440, justify="left").pack(anchor="w")
        ttk.Label(body, text=text, wraplength=440, justify="left").pack(anchor="w", pady=(8, 16))
        row = ttk.Frame(body)
        row.pack(anchor="e")
        self.default_button = None
        widgets = []
        for label in buttons:
            button = ttk.Button(row, text=label, command=lambda choice=label: self.close(choice),
                                default="active" if label == default else "normal")
            button.pack(side="left", padx=(8, 0))
            widgets.append(button)
            if label == default:
                self.default_button = button
        default_follows_focus(widgets, self.default_button)
        self.top.protocol("WM_DELETE_WINDOW", lambda: self.close(cancel))
        self.top.bind("<Return>", lambda e: press_return(self.top, lambda: self.close(default)))
        self.top.bind("<Escape>", lambda e: self.close(cancel))
        self.place_over_camera()

    def run(self):
        return self.show_modal(self.default_button)


class SaveDialog(_Dialog):
    """'Save photos': name, folder, the original hint, selected/all and the format."""

    def __init__(self, app, name, folder, has_selection, fmt):
        super().__init__(app, "Save photos")
        self.has_selection = has_selection
        frame = ttk.Frame(self.top, padding=(16, 14, 16, 14))
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(1, weight=1)
        self.name = tk.StringVar(value=name)
        self.folder = tk.StringVar(value=str(folder))
        self.scope = tk.StringVar(value="selected" if has_selection else "all")
        self.format = tk.StringVar(value=core.format_title(fmt))

        ttk.Label(frame, text="File name:").grid(row=0, column=0, sticky="w", padx=(0, 8))
        self.name_entry = ttk.Entry(frame, textvariable=self.name, width=46)
        self.name_entry.grid(row=0, column=1, columnspan=2, sticky="we")
        ttk.Label(frame, text="Save in:").grid(row=1, column=0, sticky="w", padx=(0, 8), pady=(8, 0))
        ttk.Entry(frame, textvariable=self.folder, width=46).grid(row=1, column=1, sticky="we", pady=(8, 0))
        browse = ttk.Button(frame, text="Browse…", command=self.browse)
        browse.grid(row=1, column=2, padx=(6, 0), pady=(8, 0))
        ttk.Label(frame, text=core.SAVE_HINT + "\n" + core.SAVE_FOLDER_HINT, foreground="#555555",
                  wraplength=470, justify="left").grid(row=2, column=0, columnspan=3, sticky="w", pady=(12, 8))
        scope = ttk.Frame(frame)
        scope.grid(row=3, column=0, columnspan=3, sticky="w")
        selected = ttk.Radiobutton(scope, text="Save selected photos", value="selected", variable=self.scope)
        selected.pack(side="left", padx=(0, 24))
        ttk.Radiobutton(scope, text="Save all photos", value="all", variable=self.scope).pack(side="left")
        if not has_selection:
            selected.state(["disabled"])
        ttk.Label(frame, text="Format:").grid(row=4, column=0, sticky="w", padx=(0, 8), pady=(12, 0))
        ttk.Combobox(frame, textvariable=self.format, state="readonly", width=24,
                     values=[title for _, title, _ in core.SAVE_FORMATS]).grid(row=4, column=1, sticky="w", pady=(12, 0))
        buttons = ttk.Frame(frame)
        buttons.grid(row=5, column=0, columnspan=3, sticky="e", pady=(18, 0))
        save = ttk.Button(buttons, text="Save", default="active", command=self.confirm)
        save.pack(side="left")
        cancel = ttk.Button(buttons, text="Cancel", command=self.close)
        cancel.pack(side="left", padx=(8, 0))
        default_follows_focus([browse, save, cancel], save)
        self.top.protocol("WM_DELETE_WINDOW", self.close)
        self.top.bind("<Return>", lambda e: press_return(self.top, self.confirm))
        self.top.bind("<Escape>", lambda e: self.close())
        self.place_over_camera()

    def browse(self):
        start = self.folder.get().strip()
        chosen = filedialog.askdirectory(parent=self.top, title="Save in",
                                         initialdir=start if start and Path(start).is_dir() else str(pictures_folder()))
        if chosen:
            self.folder.set(str(Path(chosen)))       # Tk returns '/' separators

    def confirm(self):
        base = core.base_name(self.name.get())
        problem = core.windows_name_problem(base)
        if problem:
            messagebox.showerror("Please enter file name" if not base else "Cannot save photos", problem, parent=self.top)
            self.name_entry.focus_set()
            return
        typed = self.folder.get().strip()
        folder = Path(os.path.expandvars(os.path.expanduser(typed))) if typed else None
        if folder is None or not folder.is_absolute():
            # 'Pictures' or '.' would be relative to wherever PalmClix.exe was started.
            problem = (f"“{typed}” is not a full folder path. " if typed else "No folder is given. ")
            messagebox.showerror("Cannot save photos", problem + f"Type one such as {pictures_folder()}, or choose "
                                 "a folder with Browse…", parent=self.top)
            return
        if not folder.is_dir():
            messagebox.showerror("Cannot save photos", f"The folder “{typed}” does not exist. Choose a folder with Browse…",
                                 parent=self.top)
            return
        fmt = next((key for key, title, _ in core.SAVE_FORMATS if title == self.format.get()), "png")
        self.close((base, folder, self.has_selection and self.scope.get() == "selected", fmt))

    def run(self):
        self.name_entry.select_range(0, "end")
        return self.show_modal(self.name_entry)


class ImageProcessDialog(_Dialog):
    """The original Image Process editor (MyDSC dialog 3000, spec 1.2): Brightness and
    Contrast -100...+100, High Quality / High Speed, Default and OK. Every change is
    previewed live; OK keeps it, the close box or Esc restores the earlier settings."""

    def __init__(self, app, settings: core.ToneSettings):
        super().__init__(app, "ImageProcess")
        self.original = self.settings = settings
        self.updating = False
        width, height = core.IMAGE_PROCESS_SIZE
        self.top.geometry(f"{width}x{height}")
        layout = core.IMAGE_PROCESS_LAYOUT

        def place(widget, key):
            x, y, w, h = layout[key]
            widget.place(x=x, y=y, width=w, height=h)
            return widget
        # Group boxes first: later siblings are drawn on top of them.
        place(ttk.LabelFrame(self.top, text="ImageProcess", labelanchor="n"), "group")
        place(ttk.LabelFrame(self.top, text=""), "quality_box")
        place(ttk.Label(self.top, text="Brightness"), "brightness_label")
        place(ttk.Label(self.top, text="Contrast"), "contrast_label")
        self.brightness_value = place(ttk.Label(self.top, text="0", anchor="center"), "brightness_value")
        self.contrast_value = place(ttk.Label(self.top, text="0", anchor="center"), "contrast_value")
        self.brightness = place(ttk.Scale(self.top, from_=-100, to=100, orient="horizontal",
                                          command=lambda value: self.slider_moved("brightness", value)),
                                "brightness_slider")
        self.contrast = place(ttk.Scale(self.top, from_=-100, to=100, orient="horizontal",
                                        command=lambda value: self.slider_moved("contrast", value)),
                              "contrast_slider")
        self.quality = tk.IntVar(value=1)
        place(ttk.Radiobutton(self.top, text="High Quality Mode", value=1, variable=self.quality,
                              command=self.quality_chosen), "high_quality")
        place(ttk.Radiobutton(self.top, text="High Speed Mode", value=0, variable=self.quality,
                              command=self.quality_chosen), "high_speed")
        default = place(ttk.Button(self.top, text="Default", command=lambda: self.update(core.NEUTRAL)), "default")
        self.ok = place(ttk.Button(self.top, text="OK", default="active", command=lambda: self.close(self.settings)), "ok")
        default_follows_focus([default, self.ok], self.ok)
        self.top.protocol("WM_DELETE_WINDOW", self.cancel)
        self.top.bind("<Return>", lambda e: press_return(self.top, lambda: self.close(self.settings)))
        self.top.bind("<Escape>", lambda e: self.cancel())
        self.show(settings)

    def show(self, settings):
        """Puts settings into the controls without previewing them again."""
        self.updating = True
        try:
            self.brightness.set(settings.brightness)
            self.contrast.set(settings.contrast)
            self.brightness_value.configure(text=f"{settings.brightness:d}")
            self.contrast_value.configure(text=f"{settings.contrast:d}")
            self.quality.set(1 if settings.high_quality else 0)
        finally:
            self.updating = False

    def update(self, new):
        if new == self.settings:
            self.show(new)
            return
        self.settings = new
        self.show(new)
        self.app.preview_tone(new)

    def slider_moved(self, which, value):
        if self.updating:
            return
        number = core.round_setting(float(value))
        current = self.settings
        self.update(core.ToneSettings(number if which == "brightness" else current.brightness,
                                      number if which == "contrast" else current.contrast, current.high_quality))

    def quality_chosen(self):
        current = self.settings
        self.update(core.ToneSettings(current.brightness, current.contrast, self.quality.get() == 1))

    def cancel(self):
        self.settings = self.original
        self.app.preview_tone(self.original)
        self.close(None)

    def run(self):
        root = self.app.root
        self.top.update_idletasks()
        width, height = core.IMAGE_PROCESS_SIZE
        x, y = core.image_process_origin((width + 16, height + 39), (root.winfo_x(), root.winfo_y(), W, H),
                                         work_area(root))
        self.top.geometry(f"{width}x{height}+{x}+{y}")
        return self.show_modal(self.ok)


class CloseUp:
    """The original Photo Close-Up: one reusable, non-modal window showing the
    processed photo at 100 %, Zoom In / Zoom Out / Actual Size, Left/Right for
    the previous / next photo. Closing it never quits PalmClix."""

    def __init__(self, app):
        self.app = app
        self.index, self.zoom = 0, 1.0
        self.base = self.shown = self.photo = None
        top = self.top = tk.Toplevel(app.root)
        top.withdraw()
        top.title(core.closeup_title(0, 0))
        top.minsize(200, 150)
        top.protocol("WM_DELETE_WINDOW", self.close)
        menubar = tk.Menu(top)
        view = tk.Menu(menubar, tearoff=False)
        view.add_command(label="Zoom In", accelerator="Ctrl+=", command=self.zoom_in)
        view.add_command(label="Zoom Out", accelerator="Ctrl+-", command=self.zoom_out)
        view.add_command(label="Actual Size", accelerator="Ctrl+0", command=self.actual_size)
        view.add_separator()
        view.add_command(label="Close", accelerator="Ctrl+W", command=self.close)
        go = tk.Menu(menubar, tearoff=False)
        go.add_command(label="Previous Photo", accelerator="Left", command=lambda: self.step(-1))
        go.add_command(label="Next Photo", accelerator="Right", command=lambda: self.step(1))
        menubar.add_cascade(label="View", menu=view)
        menubar.add_cascade(label="Go", menu=go)
        top.configure(menu=menubar)
        self.area = tk.Frame(top, bg=CLOSEUP_BACKGROUND, highlightthickness=0, bd=0)
        self.area.pack(fill="both", expand=True)
        self.area.grid_rowconfigure(0, weight=1)
        self.area.grid_columnconfigure(0, weight=1)
        self.canvas = tk.Canvas(self.area, bg=CLOSEUP_BACKGROUND, highlightthickness=0, bd=0,
                                xscrollincrement=1, yscrollincrement=1)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.vbar = ttk.Scrollbar(self.area, orient="vertical", command=self.canvas.yview)
        self.hbar = ttk.Scrollbar(self.area, orient="horizontal", command=self.canvas.xview)
        self.canvas.configure(xscrollcommand=self.hbar.set, yscrollcommand=self.vbar.set)
        self.item = self.canvas.create_image(0, 0, anchor="nw")
        self.area.bind("<Configure>", lambda e: self.layout())
        bindings = {"<Left>": lambda e: self.step(-1), "<Right>": lambda e: self.step(1),
                    "<Escape>": lambda e: self.close(), "<Control-w>": lambda e: self.close(),
                    "<Control-W>": lambda e: self.close(), "<Control-equal>": lambda e: self.zoom_in(),
                    "<Control-plus>": lambda e: self.zoom_in(), "<Control-minus>": lambda e: self.zoom_out(),
                    "<Control-Key-0>": lambda e: self.actual_size(), "<Control-m>": lambda e: top.iconify(),
                    "<Control-M>": lambda e: top.iconify()}
        for sequence, handler in bindings.items():
            top.bind(sequence, handler)
        self.canvas.bind("<MouseWheel>", self.on_wheel)
        self.canvas.bind("<Shift-MouseWheel>", lambda e: self.on_wheel(e, horizontal=True))
        self.canvas.bind("<Control-MouseWheel>", lambda e: self.zoom_in() if e.delta > 0 else self.zoom_out())
        self.canvas.bind("<ButtonPress-1>", lambda e: self.canvas.scan_mark(e.x, e.y))
        self.canvas.bind("<B1-Motion>", lambda e: self.canvas.scan_dragto(e.x, e.y, gain=1))

    @property
    def state(self) -> str:
        try:
            return self.top.state() if self.top.winfo_exists() else "withdrawn"
        except tk.TclError:
            return "withdrawn"

    @property
    def visible(self) -> bool:
        return self.state in ("normal", "zoomed")

    @property
    def is_open(self) -> bool:
        """On screen or minimized: either way it follows the Image Process preview."""
        return self.state in ("normal", "zoomed", "iconic")

    def show(self, index):
        was_open = self.is_open
        self.index = index
        if not was_open:
            self.zoom = 1.0
        self.reload()
        if not was_open:
            self.fit_window()
        self.top.deiconify()
        self.top.lift()
        self.top.focus_force()

    def reload(self):
        total = len(self.app.store.photos)
        if total == 0:
            self.base = None
            self.top.title(core.closeup_title(0, 0))
        else:
            self.index = min(max(0, self.index), total - 1)
            self.base = self.app.store.processed_full(self.index)
            self.top.title(core.closeup_title(self.index, total))
        self.render()

    def render(self):
        if self.base is None:
            self.shown = self.photo = None
            self.canvas.itemconfigure(self.item, image="")
            return
        x0, x1 = self.canvas.xview()
        y0, y1 = self.canvas.yview()
        self.shown = core.zoomed(self.base, self.zoom)
        self.photo = ImageTk.PhotoImage(self.shown)
        self.canvas.itemconfigure(self.item, image=self.photo)
        self.layout()
        # Keep the same spot of the photo in the middle while zooming.
        nx0, nx1 = self.canvas.xview()
        ny0, ny1 = self.canvas.yview()
        self.canvas.xview_moveto(max(0.0, (x0 + x1) / 2 - (nx1 - nx0) / 2))
        self.canvas.yview_moveto(max(0.0, (y0 + y1) / 2 - (ny1 - ny0) / 2))

    def layout(self):
        """Centres a photo smaller than the window; scroll bars only when needed."""
        if self.shown is None:
            return
        area_w, area_h = self.area.winfo_width(), self.area.winfo_height()
        if area_w <= 1 or area_h <= 1:
            return
        image_w, image_h = self.shown.size
        bar_w, bar_h = self.vbar.winfo_reqwidth(), self.hbar.winfo_reqheight()
        need_h = image_w > area_w
        need_v = image_h > area_h - (bar_h if need_h else 0)
        if need_v and not need_h:
            need_h = image_w > area_w - bar_w
        for bar, needed, place in ((self.vbar, need_v, dict(row=0, column=1, sticky="ns")),
                                   (self.hbar, need_h, dict(row=1, column=0, sticky="we"))):
            if needed:
                bar.grid(**place)
            else:
                bar.grid_remove()
        view_w, view_h = area_w - (bar_w if need_v else 0), area_h - (bar_h if need_h else 0)
        self.canvas.coords(self.item, max(0, (view_w - image_w) // 2), max(0, (view_h - image_h) // 2))
        self.canvas.configure(scrollregion=(0, 0, max(image_w, view_w), max(image_h, view_h)))

    def fit_window(self):
        root = self.app.root
        size = self.base.size if self.base is not None else (640, 480)
        width, height = core.closeup_size(size, (root.winfo_screenwidth(), root.winfo_screenheight()))
        x = max(0, (root.winfo_screenwidth() - width) // 2)
        y = max(0, (root.winfo_screenheight() - height) // 2 - 20)
        self.top.geometry(f"{width}x{height}+{x}+{y}")

    def step(self, delta):
        total = len(self.app.store.photos)
        if total == 0:
            return
        target = min(max(0, self.index + delta), total - 1)
        if target == self.index:
            self.top.bell()
            return
        self.index = target
        self.reload()

    def zoom_in(self):
        self.zoom = core.zoom_in(self.zoom)
        self.render()

    def zoom_out(self):
        self.zoom = core.zoom_out(self.zoom)
        self.render()

    def actual_size(self):
        self.zoom = 1.0
        self.render()

    def on_wheel(self, event, horizontal=False):
        steps = -1 if event.delta > 0 else 1
        (self.canvas.xview_scroll if horizontal else self.canvas.yview_scroll)(steps * 40, "units")

    def close(self):
        self.top.withdraw()
        self.base = self.shown = self.photo = None
        self.canvas.itemconfigure(self.item, image="")


# ---------------------------------------------------------------------------
# The camera window


class PalmClixApp:
    def __init__(self, root):
        self.root = root
        self.events = queue.Queue()
        self.log_lines = []
        self.settings_file = core.settings_path()
        self.settings = core.load_settings(self.settings_file)
        if core.migrate_settings(self.settings):
            self.save_settings()
            self.append_log("Removed the PalmClix 1.1 settings (output format, colour processing, import folder, demo)")
        self.tone = core.ToneSettings.from_settings(self.settings)
        self.library = core.SessionLibrary(core.library_root())
        self.store = core.PhotoStore()
        self.store.set_preview(self.tone)
        self.current_id = None
        self.clip_frames = frozenset()
        self.selected = set()
        self.page = 0
        self.hovered_button = self.hovered_photo = self.pressed = None
        self.drag_origin = None
        self.suppress_release = False
        self.activity = None           # "download" | "saving" | "transfer" | "usbCheck"
        self.inspecting = False        # a camera check's helper (--inspect) is running
        self.announce_inspect = False  # ... and its result is to be shown in an alert
        self.after_inspect = None      # a live download / USB check asked for meanwhile
        self.modal = None
        self.status, self.progress, self.fraction = core.READY, core.EMPTY_GALLERY, 0.0
        self.download = None
        self.process = None
        self.probe_next = False        # Recovery Lab: consumed by the next LIVE download only
        self.demo_choice = None
        self.closeup = None
        self.tip = self.tip_job = None
        self.render_job = self.preview_job = None
        self.loader = None
        self.error_shown = False
        self.hwnd = None
        self.icon = None
        saved = self.settings.get("last_saved_folder")
        self.last_saved_folder = Path(saved) if isinstance(saved, str) and saved else None

        self.artwork = core.Artwork()
        if not self.artwork.complete:
            raise SystemExit(f"PalmClix artwork not found in {core.ASSETS}")
        if self.artwork.missing:
            self.append_log(f"Artwork missing in {core.ASSETS}: " + ", ".join(self.artwork.missing))
        self.font = core.load_font(11)
        self.build_window()
        self.build_menu()
        self.bind_keys()
        self.append_log(f"PalmClix for Windows {APP_VERSION} · library {self.library.root}")
        self.load_current_session()
        self.render()
        self.root.after(50, self.poll_events)
        self.check_camera(announce=False)
        threading.Thread(target=core.prune_transfer_folders, args=(core.transfer_root(),), daemon=True).start()

    # ------------------------------------------------------------ state
    @property
    def busy(self) -> bool:
        return self.activity is not None

    @property
    def photo_count(self) -> int:
        return len(self.store.photos)

    def gallery_line(self) -> str:
        return core.gallery_line(self.photo_count, self.store.unsaved_count)

    def append_log(self, text):
        if text:
            self.log_lines.append(text)
            del self.log_lines[:-1000]

    def save_settings(self):
        try:
            core.save_settings(self.settings_file, self.settings)
        except OSError as exc:
            self.append_log(f"Could not save {self.settings_file}: {exc}")

    def write_log(self, path):
        try:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            core.atomic_write_bytes(path, ("\n".join(self.log_lines) + "\n").encode("utf-8"))
        except OSError as exc:
            self.append_log(f"Could not write {Path(path).name}: {exc}")

    def later(self, action):
        """Runs a dialog after the current event, so the window keeps updating meanwhile."""
        self.root.after(10, action)

    def report_exception(self, exc_type, exc, tb):
        """Tk callback errors: crash log + diagnostics, and one error box per run."""
        details = "".join(traceback.format_exception(exc_type, exc, tb))
        append_crash_log(details)
        self.append_log("Internal error: " + details.strip().splitlines()[-1])
        if not self.error_shown:
            self.error_shown = True
            try:
                messagebox.showerror("PalmClix internal error",
                                     f"{details[-1200:]}\nSaved to {core.crash_log_path()}", parent=self.root)
            except Exception:
                pass

    # ------------------------------------------------------------ window
    def build_window(self):
        root = self.root
        root.title("PalmClix")
        root.overrideredirect(True)
        root.configure(bg=KEY_HEX)
        if IS_WINDOWS:
            root.attributes("-transparentcolor", KEY_HEX)
        if core.ICON_PNG.exists():
            try:
                with Image.open(core.ICON_PNG) as icon:
                    self.icon = ImageTk.PhotoImage(icon.convert("RGBA").resize((64, 64), Image.Resampling.LANCZOS))
                root.iconphoto(True, self.icon)
            except Exception:
                pass
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        position = self.settings.get("window_pos")
        try:
            x, y = (int(position[0]), int(position[1]))
        except (TypeError, ValueError, IndexError):
            x, y = (sw - W) // 2, (sh - H) // 2
        x = min(max(0, x), max(0, sw - W))
        y = min(max(0, y), max(0, sh - H))
        root.geometry(f"{W}x{H}+{x}+{y}")
        self.canvas = tk.Canvas(root, width=W, height=H, bg=KEY_HEX, highlightthickness=0, bd=0)
        self.canvas.pack()
        self.frame_item = self.canvas.create_image(0, 0, anchor="nw")
        c = self.canvas
        c.bind("<Motion>", self.on_motion)
        c.bind("<Leave>", lambda e: self.clear_hover())
        c.bind("<ButtonPress-1>", self.on_press)
        c.bind("<B1-Motion>", self.on_drag)
        c.bind("<ButtonRelease-1>", self.on_release)
        c.bind("<Double-Button-1>", self.on_double)
        c.bind("<Button-3>", self.show_menu)
        if sys.platform == "darwin":
            c.bind("<Button-2>", self.show_menu)
        root.protocol("WM_DELETE_WINDOW", self.quit)
        root.bind("<Map>", self.on_map)
        if IS_WINDOWS:
            root.after(20, self.make_taskbar_window)

    def make_taskbar_window(self):
        """Frameless Tk windows are hidden from the taskbar; give PalmClix a taskbar button."""
        try:
            import ctypes
            user32 = ctypes.windll.user32
            hwnd = user32.GetParent(self.root.winfo_id())
            GWL_EXSTYLE, WS_EX_APPWINDOW, WS_EX_TOOLWINDOW = -20, 0x00040000, 0x00000080
            style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            user32.SetWindowLongW(hwnd, GWL_EXSTYLE, (style & ~WS_EX_TOOLWINDOW) | WS_EX_APPWINDOW)
            self.hwnd = hwnd
            self.root.withdraw()
            self.root.after(10, self.root.deiconify)
            self.root.after(30, self.root.focus_force)
        except Exception:
            self.hwnd = None

    def frame_state(self) -> core.FrameState:
        return core.FrameState(status=self.status, progress=self.progress, fraction=self.fraction,
                               photo_count=self.photo_count, page=self.page, selected=frozenset(self.selected),
                               hovered_photo=self.hovered_photo, hovered_button=self.hovered_button,
                               pressed_button=self.pressed, busy=self.busy, clip_frames=self.clip_frames)

    def render(self):
        if self.render_job is not None:
            self.root.after_cancel(self.render_job)
            self.render_job = None
        frame = core.compose_frame(self.frame_state(), self.artwork, self.font, self.store.thumbnail)
        self.frame_image = ImageTk.PhotoImage(frame)
        self.canvas.itemconfigure(self.frame_item, image=self.frame_image)

    def schedule_render(self):
        if self.render_job is None:
            self.render_job = self.root.after_idle(self.render)

    # ------------------------------------------------------------ mouse and tooltips
    def on_motion(self, event):
        name = core.button_at(event.x, event.y)
        photo = None if name else core.photo_at(event.x, event.y, self.page, self.photo_count)
        if name != self.hovered_button:
            self.hide_tip()
            if name in core.TIPS:
                self.tip_job = self.root.after(600, lambda n=name: self.show_tip(n))
        if (name, photo) != (self.hovered_button, self.hovered_photo):
            self.hovered_button, self.hovered_photo = name, photo
            self.schedule_render()

    def clear_hover(self):
        self.hide_tip()
        if self.hovered_button or self.hovered_photo is not None:
            self.hovered_button = self.hovered_photo = None
            self.schedule_render()

    def show_tip(self, name):
        self.tip_job = None
        if self.hovered_button != name or self.modal is not None:
            return
        self.hide_tip()
        tip = tk.Toplevel(self.root)
        tip.overrideredirect(True)
        tip.attributes("-topmost", True)
        tk.Label(tip, text=core.TIPS[name], bg="#ffffe1", fg="#000000", relief="solid", bd=1,
                 font=("Tahoma", 8), padx=4, pady=2).pack()
        tip.geometry(f"+{self.root.winfo_pointerx() + 14}+{self.root.winfo_pointery() + 18}")
        self.tip = tip

    def hide_tip(self):
        if self.tip_job is not None:
            self.root.after_cancel(self.tip_job)
            self.tip_job = None
        if self.tip is not None:
            self.tip.destroy()
            self.tip = None

    def on_press(self, event):
        self.root.focus_force()
        self.hide_tip()
        self.suppress_release = False
        self.pressed = core.button_at(event.x, event.y)
        self.drag_origin = None
        if self.pressed:
            self.render()
        elif core.cell_at(event.x, event.y) is None and self.artwork.is_body(event.x, event.y):
            self.drag_origin = (event.x_root - self.root.winfo_x(), event.y_root - self.root.winfo_y())

    def on_drag(self, event):
        if self.drag_origin:
            dx, dy = self.drag_origin
            self.root.geometry(f"+{event.x_root - dx}+{event.y_root - dy}")

    def on_release(self, event):
        if self.drag_origin:
            self.drag_origin = None
            self.remember_position()
            return
        if self.suppress_release:        # the second release of a double-click
            self.suppress_release = False
            return
        name, self.pressed = self.pressed, None
        if name:
            # Drawn released before the action runs: Save, ImageProcess and the
            # Replace question are modal, and the button must not stay pressed.
            self.render()
            if core.button_at(event.x, event.y) == name:
                self.handle(name)
            return
        index = core.photo_at(event.x, event.y, self.page, self.photo_count)
        if index is not None and not self.busy and self.modal is None:
            self.selected ^= {index}
            self.render()

    def on_double(self, event):
        index = core.photo_at(event.x, event.y, self.page, self.photo_count)
        if index is None:
            self.on_press(event)         # a quick second click on a button counts as a click
            return
        # The first click already toggled the photo; keep it selected (1.1 toggled it off again).
        self.suppress_release = True
        self.pressed = None
        if not self.busy and self.modal is None:
            self.selected.add(index)
            self.render()
        self.open_closeup(index)

    def remember_position(self):
        self.settings["window_pos"] = [self.root.winfo_x(), self.root.winfo_y()]
        self.save_settings()

    # ------------------------------------------------------------ menu and keys
    def build_menu(self):
        menu = tk.Menu(self.root, tearoff=False)
        self.menu = menu
        self.items = {}

        def submenu(label):
            child = tk.Menu(menu, tearoff=False)
            menu.add_cascade(label=label, menu=child)
            return child

        def add(parent, key, label, command, accelerator=""):
            parent.add_command(label=label, command=command, accelerator=accelerator)
            self.items[key] = (parent, parent.index("end"))

        f = submenu("File")
        add(f, "download", "Download Photos", lambda: self.handle("Download"), "Ctrl+D")
        add(f, "demo", "Download Offline Demo", lambda: self.start_download(demo=True), "Ctrl+Shift+D")
        f.add_separator()
        add(f, "save", "Save Photos…", lambda: self.handle("Save"), "Ctrl+S")
        add(f, "transfer", "Transfer Photos", lambda: self.handle("Twain"), "Ctrl+T")
        f.add_separator()
        add(f, "last_saved", "Show Last Saved Folder", self.reveal_last_saved, "Ctrl+Shift+R")
        f.add_separator()
        add(f, "quit_file", "Quit PalmClix", self.quit, "Alt+F4")
        e = submenu("Edit")
        add(e, "select_all", "Select All Photos", self.select_all, "Ctrl+A")
        add(e, "select_page", "Select Page", lambda: self.handle("SelectAll"), "Ctrl+Alt+A")
        add(e, "deselect_all", "Deselect All", self.deselect_all, "Ctrl+Shift+A")
        e.add_separator()
        add(e, "edit_image", "Edit Image…", lambda: self.handle("ImageAdjust"), "Ctrl+E")
        add(e, "closeup", "Photo Close-Up", self.closeup_action, "Ctrl+Y")
        e.add_separator()
        add(e, "copy_diagnostics", "Copy Diagnostics", self.copy_diagnostics, "Ctrl+Alt+C")
        v = submenu("View")
        add(v, "zoom_in", "Zoom In", lambda: self.closeup_zoom("in"), "Ctrl+=")
        add(v, "zoom_out", "Zoom Out", lambda: self.closeup_zoom("out"), "Ctrl+-")
        add(v, "actual_size", "Actual Size", lambda: self.closeup_zoom("actual"), "Ctrl+0")
        v.add_separator()
        add(v, "show_log", "Show Diagnostics Log", self.show_log, "Ctrl+Alt+L")
        g = submenu("Go")
        add(g, "previous", "Previous Page", lambda: self.handle("PreviousPage"), "Ctrl+[")
        add(g, "next", "Next Page", lambda: self.handle("NextPage"), "Ctrl+]")
        g.add_separator()
        add(g, "first", "First Page", self.first_page, "Home")
        add(g, "last", "Last Page", self.last_page, "End")
        c = submenu("Camera")
        add(c, "check", "Check Camera Connection", lambda: self.check_camera(True), "Ctrl+K")
        add(c, "verify", "Verify USB Access…", self.verify_usb)
        c.add_separator()
        add(c, "recovery", "Recovery Lab: Experimental Extra Frame…", self.recovery_lab)
        c.add_separator()
        add(c, "driver_help", "USB Driver Help (Zadig)…", self.driver_help)
        w = submenu("Window")
        add(w, "minimize", "Minimize", lambda: self.handle("Minimize"), "Ctrl+M")
        add(w, "center", "Center on Screen", self.center)
        menu.add_separator()
        add(menu, "about", "About PalmClix", self.show_about)
        add(menu, "quit", "Quit PalmClix", self.quit)

    def menu_rules(self) -> dict:
        """The Mac's menu validation: what is possible while busy, without photos, and so on."""
        free = self.modal is None
        idle = free and not self.busy
        photos = self.photo_count > 0
        pages = core.page_count(self.photo_count)
        closeup = self.closeup is not None and self.closeup.visible
        rules = {
            "copy_diagnostics": free and bool(self.log_lines), "show_log": free and bool(self.log_lines),
            "download": idle, "demo": idle, "verify": idle, "recovery": idle, "edit_image": idle,
            "save": idle and photos, "transfer": idle and photos, "select_all": idle and photos,
            "select_page": idle and photos, "deselect_all": idle and bool(self.selected),
            "closeup": free and photos,
            "zoom_in": free and closeup, "zoom_out": free and closeup, "actual_size": free and closeup,
            "previous": idle and self.page > 0, "first": idle and self.page > 0,
            "next": idle and self.page < pages - 1, "last": idle and self.page < pages - 1,
            "last_saved": free and self.last_saved_folder is not None,
            # Unlike the Mac's passive check, --inspect is a second libusb client: never during a transfer.
            "check": free and self.activity not in USB_ACTIVITIES,
        }
        return {key: rules.get(key, free) for key in self.items}

    def refresh_menu(self):
        rules = self.menu_rules()
        for key, (menu, index) in self.items.items():
            menu.entryconfigure(index, state="normal" if rules[key] else "disabled")
        menu, index = self.items["select_page"]
        full = core.is_page_fully_selected(self.selected, self.page, self.photo_count)
        menu.entryconfigure(index, label="Deselect Page" if full else "Select Page")

    def show_menu(self, event):
        if self.modal is not None:
            return
        self.hide_tip()
        self.refresh_menu()
        x = event.x_root if event is not None else self.root.winfo_rootx() + W // 2
        y = event.y_root if event is not None else self.root.winfo_rooty() + H // 2
        try:
            self.menu.tk_popup(x, y)
        finally:
            self.menu.grab_release()

    def bind_keys(self):
        root = self.root

        def bind(sequence, action):
            def handler(event):
                action()
                return "break"
            try:
                root.bind(sequence, handler)
            except tk.TclError:          # a key this platform's Tk does not know
                pass

        def ctrl(letter, plain, shifted=None):
            # Bound for both cases, so Caps Lock does not turn Ctrl+D into Ctrl+Shift+D.
            def handler(event):
                (shifted if shifted is not None and event.state & 0x0001 else plain)()
                return "break"
            for key in (letter.lower(), letter.upper()):
                root.bind(f"<Control-{key}>", handler)

        ctrl("d", lambda: self.handle("Download"), lambda: self.start_download(demo=True))
        ctrl("s", lambda: self.handle("Save"))
        ctrl("t", lambda: self.handle("Twain"))
        ctrl("o", lambda: self.handle("Twain"))       # 1.1's "open photos" shortcut
        ctrl("e", lambda: self.handle("ImageAdjust"))
        ctrl("y", self.closeup_action)
        ctrl("r", lambda: None, self.reveal_last_saved)
        ctrl("a", self.select_all, self.deselect_all)
        ctrl("k", lambda: self.check_camera(True))
        ctrl("m", lambda: self.handle("Minimize"))
        ctrl("q", self.quit)
        for key in ("a", "A"):
            bind(f"<Control-Alt-{key}>", lambda: self.handle("SelectAll"))
        for key in ("c", "C"):
            bind(f"<Control-Alt-{key}>", self.copy_diagnostics)
        for key in ("l", "L"):
            bind(f"<Control-Alt-{key}>", self.show_log)
        for sequence in ("<Control-bracketleft>", "<Left>", "<Prior>"):
            bind(sequence, lambda: self.handle("PreviousPage"))
        for sequence in ("<Control-bracketright>", "<Right>", "<Next>"):
            bind(sequence, lambda: self.handle("NextPage"))
        bind("<Home>", self.first_page)
        bind("<End>", self.last_page)
        bind("<Control-equal>", lambda: self.closeup_zoom("in"))
        bind("<Control-plus>", lambda: self.closeup_zoom("in"))
        bind("<Control-minus>", lambda: self.closeup_zoom("out"))
        bind("<Control-Key-0>", lambda: self.closeup_zoom("actual"))
        bind("<Alt-F4>", self.quit)
        bind("<Escape>", self.clear_hover)
        bind("<Shift-F10>", lambda: self.show_menu(None))
        bind("<App>", lambda: self.show_menu(None))

    # ------------------------------------------------------------ buttons and simple actions
    def handle(self, name):
        if self.modal is not None or (self.busy and name != "Minimize"):
            return
        if name == "Exit":
            self.quit()
        elif name == "Minimize":
            self.minimize()
        elif name == "About":
            self.show_about()
        elif name == "Download":
            self.start_download(demo=False)
        elif name == "Save":
            self.show_save_dialog()
        elif name == "Twain":
            self.transfer()
        elif name == "SelectAll":
            self.selected = core.toggle_page(self.selected, self.page, self.photo_count)
            self.render()
        elif name == "ImageAdjust":
            self.edit_image()
        elif name == "PreviousPage":
            self.set_page(self.page - 1)
        elif name == "NextPage":
            self.set_page(self.page + 1)

    def set_page(self, page):
        page = min(max(0, page), max(0, core.page_count(self.photo_count) - 1))
        if page != self.page:
            self.page = page
            self.hovered_photo = None
            self.render()

    def first_page(self):
        if not self.busy and self.modal is None:
            self.set_page(0)

    def last_page(self):
        if not self.busy and self.modal is None:
            self.set_page(core.page_count(self.photo_count) - 1)

    def select_all(self):
        if not self.busy and self.modal is None and self.photo_count:
            self.selected = set(range(self.photo_count))
            self.render()

    def deselect_all(self):
        if not self.busy and self.modal is None:
            self.selected = set()
            self.render()

    def minimize(self):
        self.hide_tip()
        if IS_WINDOWS and self.hwnd:
            import ctypes
            ctypes.windll.user32.ShowWindow(self.hwnd, 6)  # SW_MINIMIZE
            return
        # Other platforms: a frameless window must regain its frame to iconify.
        self.root.overrideredirect(False)
        self.root.iconify()

    def on_map(self, _event):
        if not IS_WINDOWS and not self.root.overrideredirect():
            self.root.after(10, lambda: self.root.overrideredirect(True))

    def center(self):
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        self.root.geometry(f"+{(sw - W) // 2}+{(sh - H) // 2}")
        self.remember_position()

    def quit(self):
        if self.activity == "download":
            self.alert("Transfer in progress", "Let the camera transfer finish before quitting. Abrupt "
                       "interruption may leave the camera in an unknown state.", "warning")
            return
        if self.activity in ("saving", "transfer"):
            self.alert("Saving in progress", "Wait until PalmClix has finished writing the photos, then quit.",
                       "warning")
            return
        if self.modal is not None:
            return
        self.hide_tip()
        self.cancel_loader()
        self.remember_position()
        self.root.destroy()

    def show_about(self):
        if self.modal is None:
            messagebox.showinfo(f"PalmClix for Windows — v{APP_VERSION}", ABOUT_TEXT, parent=self.root)

    # ------------------------------------------------------------ dialogs
    def run_modal(self, dialog):
        self.hide_tip()
        self.pressed = None
        self.modal = dialog
        try:
            return dialog.run()
        finally:
            self.modal = None

    def alert(self, title, detail, icon="info"):
        show = {"warning": messagebox.showwarning, "error": messagebox.showerror}.get(icon, messagebox.showinfo)
        self.hide_tip()
        show(title, detail, parent=self.root)

    def ask(self, title, text, buttons, default, cancel):
        return self.run_modal(AskDialog(self, title, text, buttons, default, cancel))

    def reveal(self, paths):
        problem = reveal(paths)
        if problem:
            self.alert("Could not open File Explorer", problem, "error")

    # ------------------------------------------------------------ the session in the app
    def load_current_session(self):
        unusable = None
        session_id = self.settings.get("current_session")
        if session_id is not None:
            if not core.is_valid_session_id(session_id):
                self.append_log(f"Ignoring malformed current-session id {session_id!r}")
            else:
                try:
                    self.open_session(session_id, core.SessionManifest.load(self.library.folder(session_id)))
                    return
                except core.SessionError as exc:
                    # Not adopted as current: a later download asks before it deletes this folder.
                    self.append_log(f"Could not open session {session_id}: {exc}")
                    unusable = session_id
        newest = self.library.newest_session(excluding=unusable)
        if newest is not None:
            session_id, manifest = newest
            self.settings["current_session"] = session_id
            self.save_settings()
            self.open_session(session_id, manifest)
            self.append_log("Opened the newest session in the library instead")
            return
        self.show_session(None)

    def open_session(self, session_id, manifest):
        self.current_id = session_id
        self.show_session(manifest)
        self.append_log(f"Opened session {session_id}: {core.count(len(manifest.photos), 'photo')}, "
                        f"{self.store.unsaved_count} not saved")
        if manifest.dropped_photos:
            self.append_log("Ignored photo records with missing files: " + ", ".join(manifest.dropped_photos))
        others = sum(1 for f in self.library.managed_folders() if f.id != session_id or f.is_staging)
        if others:
            self.append_log(f"The library also holds {core.count(others, 'other session folder')}")

    def show_session(self, manifest):
        """Shows a session's photos: page 1, nothing selected."""
        if self.closeup is not None:
            self.closeup.close()
        self.cancel_loader()
        generation = self.store.open(manifest)
        self.clip_frames = frozenset(i for i, p in enumerate(self.store.photos) if p.is_clip_frame)
        self.selected = set()
        self.page = 0
        self.hovered_photo = None
        self.progress = self.gallery_line()
        self.start_loader(generation)
        self.render()

    def start_loader(self, generation):
        photos = list(self.store.photos)
        if not photos:
            return
        stop = threading.Event()

        def work():
            for index, record in enumerate(photos):
                if stop.is_set():
                    return
                self.events.put(("thumb", (generation, index) + core.PhotoStore.load_bases(record)))
        thread = threading.Thread(target=work, daemon=True, name="palmclix-thumbnails")
        self.loader = (thread, stop)
        thread.start()

    def cancel_loader(self, wait=0.0):
        if self.loader is not None:
            thread, stop = self.loader
            stop.set()
            if wait:
                thread.join(wait)          # it may be reading a file of a folder about to be deleted
            self.loader = None

    def poll_events(self):
        changed = False
        try:
            for _ in range(400):
                kind, payload = self.events.get_nowait()
                if kind == "line":
                    self.handle_backend_line(payload)
                    changed = True
                elif kind == "finished":
                    self.finish_download(payload)
                    changed = True
                elif kind == "thumb":
                    generation, index, hq, hs, errors = payload
                    if self.store.install(generation, index, hq, hs, errors):
                        changed = changed or index in core.page_indices(self.page, self.photo_count)
                        for problem in errors:
                            self.append_log("Could not read " + problem)
                elif kind == "call":
                    payload()
                    changed = True
        except queue.Empty:
            pass
        finally:
            self.root.after(50, self.poll_events)
            if changed:
                self.schedule_render()

    # ------------------------------------------------------------ download (stays in the app until Save)
    def find_demo(self):
        capture = core.demo_capture()
        if capture is not None:
            return capture
        if self.demo_choice is not None and self.demo_choice.is_file():
            return self.demo_choice
        chosen = filedialog.askopenfilename(parent=self.root, title="Choose a recorded PalmClix USB capture (.pcap)",
                                            filetypes=[("USB capture", "*.pcap"), ("All files", "*.*")])
        if chosen:
            self.demo_choice = Path(chosen)
            return self.demo_choice
        return None

    def start_download(self, demo):
        if self.busy or self.modal is not None:
            return
        if not demo and self.inspecting:
            self.wait_for_camera_check(lambda: self.start_download(demo=False))
            return
        # Everything this download will replace, including what the gallery cannot show.
        plan = self.library.replacement_plan(self.current_id, self.store.session, self.store.app_state)
        if plan.needs_consent:
            buttons = ["Download", "Cancel"] + ([core.SHOW_IN_EXPLORER] if plan.has_hidden_data else [])
            choice = self.ask(core.REPLACE_TITLE, core.replace_prompt_message(plan, demo), buttons,
                              default="Download", cancel="Cancel")
            if choice == core.SHOW_IN_EXPLORER:
                self.reveal(plan.revealable)
                return
            if choice != "Download":
                return
        if demo:
            capture = self.find_demo()
            if capture is None:
                return
            arguments = ["--simulate", str(capture)]
        else:
            arguments = ["--download", "auto", "--i-accept-experimental-usb"]
        problem = core.backend_problem()
        if problem:
            self.alert(*problem, "error")
            return
        session_id = self.library.new_session_id()
        staging = self.library.staging_folder(session_id)
        arguments += ["--json-progress", "--output", str(staging)]
        probe = not demo and self.probe_next       # consumed only once this live download has started
        if probe:
            arguments += ["--probe-extra-frame", "--i-accept-experimental-probe"]
        try:
            self.library.sessions_folder.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self.alert("PalmClix library unavailable", f"{self.library.sessions_folder}\n\n{exc}", "error")
            return
        command = core.backend_command(arguments)
        self.log_lines = []
        self.append_log(f"PalmClix for Windows {APP_VERSION} · " + ("offline replay" if demo else "live camera download"))
        if probe:
            self.append_log("EXPERIMENTAL RECOVERY PROBE ENABLED for this download only.")
        self.append_log("Command: " + subprocess.list2cmdline(command))
        try:
            process = core.start_backend(command, self.library.sessions_folder)
        except OSError as exc:
            self.status = "Cannot run the USB helper"
            self.progress = "Recovery probe still armed for the next live download" if probe else self.gallery_line()
            self.append_log(f"Backend launch failed: {exc}")
            self.render()
            self.alert("Failed to start the USB helper",
                       f"{exc}\n\nKeep palmclix_backend.exe and the _internal folder next to PalmClix.exe, "
                       "and check that your antivirus has not blocked palmclix_backend.exe.", "error")
            return
        if probe:
            self.probe_next = False           # never kept beyond this one live download
        self.process = process
        self.download = core.DownloadRun(session_id, staging, demo, plan.folders)
        self.activity = "download"
        self.fraction = 0.0
        self.status = "Offline recording replay…" if demo else "Reading PalmClix…"
        self.progress = "Starting transfer…"
        self.render()
        threading.Thread(target=self.read_backend, args=(process,), daemon=True, name="palmclix-backend").start()

    def read_backend(self, process):
        try:
            for line in process.stdout:
                self.events.put(("line", line.rstrip("\r\n")))
        finally:
            process.stdout.close()
            self.events.put(("finished", process.wait()))

    def handle_backend_line(self, line):
        if self.download is None:
            return
        update = self.download.handle_line(line)
        for text in update["log"]:
            self.append_log(text)
        self.status = update.get("status", self.status)
        self.progress = update.get("progress", self.progress)
        self.fraction = update.get("fraction", self.fraction)

    def finish_download(self, code):
        self.process = None
        run, self.download = self.download, None
        self.activity = None
        if run is None:
            return
        self.append_log(f"USB helper {core.exit_description(code)}")
        try:
            staged = core.SessionManifest.load(run.staging)
        except core.SessionError:
            staged = None
        failure = core.failure_reason(code, run.last_error, staged.error if staged else None, run.last_diagnostic)
        if code == 0 and staged is not None:
            manifest = self.adopt(run)
            if manifest is not None:
                self.report_success(manifest, run)
        elif code != 0 and staged is not None and staged.photos:
            manifest = self.adopt(run)
            if manifest is None:
                return
            received = len(manifest.photos)
            self.status = f"Transfer interrupted — {core.count(received, 'photo')} received"
            self.progress = self.gallery_line()
            self.append_log("INTERRUPTED: " + failure)
            self.write_log(manifest.directory / "app_session.log")
            self.render()
            self.later(lambda: self.alert(
                f"Transfer interrupted — {received} photo(s) received",
                failure + "\n\nThe photos received before the interruption are in PalmClix now. "
                "Unplug and reconnect the camera before trying again.", "warning"))
        else:
            reason = ("The USB helper finished without writing a readable session manifest."
                      if code == 0 and run.last_error is None else failure)
            if run.staging.exists():
                try:
                    shutil.rmtree(run.staging)
                except OSError as exc:
                    self.append_log(f"Could not remove {run.staging}: {exc}")
            self.status = "Transfer failed — previous photos kept"
            self.progress = self.gallery_line()
            self.fraction = 0.0
            self.append_log("FAILED: " + reason)
            self.write_log(self.library.failed_download_log)
            self.render()
            self.later(lambda: self.alert(
                "PalmClix transfer failed",
                reason + "\n\nThe photos already in PalmClix are unchanged. "
                "Avoid repeated attempts after unexpected USB failures.", "error"))

    def adopt(self, run):
        """Renames <id>.partial to <id>, makes it current, shows it and deletes what it replaces."""
        try:
            final = core.adopt_staged_session(self.library, run.session_id)
        except OSError as exc:
            self.append_log(f"Could not store the session: {exc}")
            self.status = "Could not store the downloaded photos"
            self.progress = self.gallery_line()
            self.render()
            self.later(lambda: self.alert("Could not store the downloaded photos",
                                          f"{exc}\n\nThe received files remain in {run.staging}.", "error"))
            return None
        self.settings["current_session"] = run.session_id
        self.save_settings()
        self.current_id = run.session_id
        problem = None
        try:
            manifest = core.SessionManifest.load(final)
        except core.SessionError as exc:
            manifest, problem = None, exc
        self.cancel_loader(wait=2.0)
        self.show_session(manifest)
        # The previous session and every other folder left in the library, as assessed
        # (and, where anything was unsaved, agreed to) when this download started.
        for line in self.library.remove(run.replaces, keeping=final):
            self.append_log(line)
        if manifest is None:
            self.append_log(f"Could not open the new session: {problem}")
            self.write_log(final / "app_session.log")
            self.later(lambda: self.alert("Could not open the downloaded photos", str(problem), "error"))
        return manifest

    def report_success(self, manifest, run):
        photos = len(manifest.photos)
        stop = manifest.unsupported_stop
        self.status = core.download_result(photos, len(manifest.skipped_slots),
                                           stop["remaining_records"] if stop else None, len(manifest.decode_failures))
        self.fraction = 1.0
        self.progress = self.gallery_line() + (" • " + core.count(len(run.warnings), "warning") if run.warnings else "")
        self.append_log(f"Complete: {core.count(photos, 'photo')} in session {run.session_id}")
        self.write_log(manifest.directory / "app_session.log")
        self.render()
        problems = core.download_problems(manifest, run.warnings)

        def dialogs():
            if problems:
                self.alert(*problems, "warning")
            if run.recovery_candidate:
                choice = self.ask("Unverified extra stream saved", RECOVERY_NOTICE, [core.SHOW_IN_EXPLORER, "OK"],
                                  default="OK", cancel="OK")
                if choice == core.SHOW_IN_EXPLORER:
                    recovery = manifest.directory / "recovery"
                    self.reveal([recovery if recovery.exists() else manifest.directory])
        if problems or run.recovery_candidate:
            self.later(dialogs)

    # ------------------------------------------------------------ Save (one folder with only the photos)
    def show_save_dialog(self):
        if not self.store.photos:
            self.alert("No photo", "Download photos from the camera first (Ctrl+D).")
            return
        directory = self.settings.get("save_directory")
        folder = Path(directory) if isinstance(directory, str) and directory and Path(directory).is_dir() else pictures_folder()
        dialog = SaveDialog(self, core.default_save_name(self.store.session), folder, bool(self.selected),
                            core.save_format_of(self.settings))
        result = self.run_modal(dialog)
        if not result:
            return
        base, parent, selected_only, fmt = result
        self.settings["save_format"] = fmt
        self.save_settings()
        indices = sorted(self.selected) if selected_only else list(range(self.photo_count))
        self.save(indices, parent, base, fmt)

    def save(self, indices, parent, base, fmt):
        folder = parent / base
        if folder.exists() and not folder.is_dir():
            self.alert("Cannot save photos", f"“{base}” in {parent} is a file, not a folder. Choose another name.", "error")
            return
        photos = self.store.photos
        chosen = [photos[i] for i in indices if 0 <= i < len(photos)]
        if not chosen:
            self.alert("Please select photo", "Select the photos to save, or choose “Save all photos”.")
            return
        extension = core.format_extension(fmt)
        items = [(photo, folder / core.file_name(base, number, extension)) for number, photo in enumerate(chosen, 1)]
        too_long = core.path_too_long(folder, [target.name for _, target in items])
        if IS_WINDOWS and too_long is not None:
            self.alert("Cannot save photos", f"The path {too_long} is too long for Windows. Choose a shorter name "
                       "or a folder closer to the drive root.", "error")
            return
        if any(target.exists() for _, target in items):
            if self.ask("File name duplicated, overwrite it?", f"Photos with these names already exist in “{base}”.",
                        ["Overwrite", "Cancel"], default="Overwrite", cancel="Cancel") != "Overwrite":
                return
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self.alert("Cannot save photos", str(exc), "error")
            return
        self.settings["save_directory"] = str(parent)
        self.save_settings()
        total, tone = len(items), self.tone
        self.activity = "saving"
        self.status, self.progress, self.fraction = "Saving photos…", f"Saving photo 0/{total}", 0.0
        self.append_log(f"Saving {total} photo(s) as {fmt.upper()} to {folder} (brightness {tone.brightness}, "
                        f"contrast {tone.contrast}, {tone.quality_name})")
        self.render()
        self.run_export(items, fmt, tone, "Saving photo",
                        lambda written, failure: self.finish_save(written, total, folder, failure))

    def run_export(self, items, fmt, tone, label, done):
        """Writes the photos on a worker thread; progress and the result come back via the queue."""
        total = len(items)

        def work():
            written, failure = [], None
            for number, (photo, target) in enumerate(items, 1):
                try:
                    core.export_photo(photo, target, fmt, tone)
                except Exception as exc:
                    failure = f"{target.name}: {exc}"
                    break
                written.append(photo.id)
                self.events.put(("call", lambda n=number: self.export_progress(label, n, total)))
            self.events.put(("call", lambda: done(written, failure)))
        threading.Thread(target=work, daemon=True, name="palmclix-export").start()

    def export_progress(self, label, number, total):
        self.progress = f"{label} {number}/{total}"
        self.fraction = number / total

    def finish_save(self, written, total, folder, failure):
        self.activity = None
        try:
            self.store.mark_saved(written)
        except OSError as exc:
            self.append_log(f"Could not record the saved photos: {exc}")
        if written:
            self.last_saved_folder = folder
            self.settings["last_saved_folder"] = str(folder)
            self.save_settings()
        self.status = f"Saved {core.count(len(written), 'photo')} to {folder.name}"
        self.progress = self.gallery_line()
        self.append_log(f"Saved {len(written)} of {total} photo(s) to {folder}")
        self.render()
        if failure:
            self.append_log("Save error: " + failure)
            self.later(lambda: self.alert("Save error", f"{len(written)} of {total} photo(s) were saved before an "
                                          f"error occurred:\n{failure}", "error"))

    def reveal_last_saved(self):
        if self.modal is not None:
            return
        folder = self.last_saved_folder
        if folder is None or not folder.exists():
            self.alert("No saved folder", "Save photos first (Ctrl+S); the folder they were saved to can then be "
                       "shown in File Explorer.")
            return
        self.reveal([folder])

    # ------------------------------------------------------------ Transfer (the original "Transfer photos")
    def transfer(self):
        if not self.selected:
            self.alert("Please select photo", "Click the thumbnails you want to transfer, then click Transfer again (Ctrl+T).")
            return
        folder = core.unique_folder(core.transfer_root())
        try:
            folder.mkdir(parents=True)
        except OSError as exc:
            self.alert("Transfer failed", str(exc), "error")
            return
        photos = self.store.photos
        indices = [i for i in sorted(self.selected) if 0 <= i < len(photos)]
        items = [(photos[i], folder / f"Photo{number:03d}.png") for number, i in enumerate(indices, 1)]
        self.activity = "transfer"
        self.status, self.progress, self.fraction = "Transferring photos…", f"Preparing photo 0/{len(items)}", 0.0
        self.render()
        self.run_export(items, "png", self.tone, "Preparing photo",
                        lambda written, failure: self.finish_transfer(items, folder, failure))

    def finish_transfer(self, items, folder, failure):
        self.activity = None
        self.progress = self.gallery_line()
        if failure:
            self.status = "Transfer failed"
            self.render()
            self.later(lambda: self.alert("Transfer failed", failure, "error"))
            return
        target = items[0][1] if len(items) == 1 else folder
        problem = open_path(target)
        if problem:
            self.status = "Transfer failed"
            self.render()
            self.later(lambda: self.alert("No image viewer", f"Windows could not open {target}:\n{problem}", "error"))
            return
        self.status = ("Opened 1 photo in your photo viewer" if len(items) == 1
                       else f"Opened {len(items)} photos in File Explorer")
        self.fraction = 1.0
        self.append_log(f"Transferred {len(items)} photo(s) to {folder}")
        self.render()

    # ------------------------------------------------------------ Image Process and Photo Close-Up
    def edit_image(self):
        chosen = self.run_modal(ImageProcessDialog(self, self.tone))
        if chosen is not None:
            self.tone = chosen
            chosen.store(self.settings)
            self.save_settings()
            self.progress = chosen.summary
            self.append_log(f"Image Process: brightness {chosen.brightness}, contrast {chosen.contrast}, "
                            f"{chosen.quality_name}")
        self.preview_tone(self.tone)
        self.store.commit_quality(self.tone.high_quality)
        self.render()

    def preview_tone(self, tone):
        """Live preview on the 12 thumbnails and an open Close-Up (coalesced)."""
        self.store.set_preview(tone)
        self.schedule_render()
        if self.closeup is not None and self.closeup.is_open and self.preview_job is None:
            def reload():
                self.preview_job = None
                if self.closeup is not None and self.closeup.is_open:
                    self.closeup.reload()
            self.preview_job = self.root.after_idle(reload)

    def open_closeup(self, index):
        if self.modal is not None or not 0 <= index < self.photo_count:
            return
        if self.closeup is None:
            self.closeup = CloseUp(self)
        self.closeup.show(index)

    def closeup_action(self):
        if self.modal is not None or not self.photo_count:
            return
        first = core.page_indices(self.page, self.photo_count)
        self.open_closeup(min(self.selected) if self.selected else (first[0] if len(first) else 0))

    def closeup_zoom(self, how):
        if self.modal is None and self.closeup is not None and self.closeup.visible:
            {"in": self.closeup.zoom_in, "out": self.closeup.zoom_out, "actual": self.closeup.actual_size}[how]()

    # ------------------------------------------------------------ camera
    def check_camera(self, announce):
        """Check Camera Connection, and the silent check at start: the helper's --inspect
        reads the USB descriptors. The Mac asks IOKit passively; here it is a second libusb
        client, so it never runs while a download or USB check has the camera (1.1 refused
        that too), and only one runs at a time."""
        if self.activity in USB_ACTIVITIES:
            self.append_log("Camera check skipped while the camera is busy")
            return
        if announce and not self.busy:
            self.status = "Checking USB…"
            self.render()
        if self.inspecting:
            self.announce_inspect = self.announce_inspect or announce
            return
        problem = core.backend_problem()
        if problem:
            self.append_log("USB detection unavailable — " + problem[1])
            if not self.busy:
                self.status = "USB detection unavailable"
                self.render()
            if announce:
                self.alert(*problem, "error")
            return

        def work():
            code, output = None, "The USB helper could not be run."
            try:
                code, output = core.run_backend_quick(["--inspect"])
            except Exception as exc:        # the check must always end, or downloads would wait for it
                output = f"The USB helper could not be run: {exc}"
            finally:
                self.events.put(("call", lambda: self.camera_checked(code, output)))
        threading.Thread(target=work, daemon=True, name="palmclix-inspect").start()
        self.inspecting, self.announce_inspect = True, announce

    def wait_for_camera_check(self, action):
        """A live download or USB check asked for while --inspect still runs: it starts
        when the check has finished (the first request counts)."""
        if self.after_inspect is None:
            self.after_inspect = action
        self.status = "Checking USB…"
        self.render()

    def camera_checked(self, code, output):
        announce, pending = self.announce_inspect, self.after_inspect
        self.inspecting, self.announce_inspect, self.after_inspect = False, False, None
        found = "Detected device" in output
        text = "PalmClix connected — 2770:9120" if found else "PalmClix not connected"
        if code not in (0, 1):
            text = "USB detection unavailable"
        self.append_log(text + (" — " + output if output and not found else ""))
        if not self.busy:
            self.status = text
        if announce and not found:
            if pending is not None:
                self.append_log("The download or USB check asked for during the camera check was not started")
            self.later(lambda: self.alert(text, "Plug in the camera. If it is plugged in, Windows may still need the "
                                                "WinUSB driver: right-click ▸ Camera ▸ USB Driver Help (Zadig).\n\n"
                                          + output[-600:]))
        elif pending is not None:
            self.later(pending)

    def verify_usb(self):
        """Standard USB setup only (--ready-check): no SQ905 commands, no photo requests."""
        if self.busy or self.modal is not None:
            return
        if self.inspecting:
            self.wait_for_camera_check(self.verify_usb)
            return
        problem = core.backend_problem()
        if problem:
            self.alert(*problem, "error")
            return
        self.activity = "usbCheck"
        self.status = "Verifying USB access…"
        self.append_log("Checking camera USB configuration and interface access…")
        self.render()

        def work():
            code, output = None, "The USB helper could not be run."
            try:
                code, output = core.run_backend_quick(["--ready-check"], timeout=120)
            except Exception as exc:        # always report back, or PalmClix would stay busy
                output = f"The USB helper could not be run: {exc}"
            finally:
                self.events.put(("call", lambda: self.usb_verified(code, output)))
        threading.Thread(target=work, daemon=True, name="palmclix-ready-check").start()

    def usb_verified(self, code, output):
        self.activity = None
        if code is None:
            self.status = "USB check could not run"
            self.append_log("USB check could not run: " + output)
            self.later(lambda: self.alert("USB check could not run", output, "error"))
            return
        ok = code == 0
        result = "PalmClix USB interface ready" if ok else "USB interface unavailable"
        self.append_log(result + (" — " + output if output else "") + ("" if ok else f" (helper {core.exit_description(code)})"))
        self.status = result
        message = output or ("The camera's USB interface can be claimed." if ok
                             else f"The USB helper {core.exit_description(code)} and reported no details.")
        self.later(lambda: self.alert(result, message, "info" if ok else "warning"))

    def recovery_lab(self):
        if self.busy or self.modal is not None:
            return
        choice = self.ask("Experimental extra-frame investigation", RECOVERY_PROMPT,
                          ["Enable for Next Live Download", "Cancel"], default="Cancel", cancel="Cancel")
        if choice == "Enable for Next Live Download":
            self.probe_next = True
            self.append_log("Recovery probe armed ONCE. Only the next LIVE download uses it.")
            self.progress = "Recovery probe armed for the next live download"
            self.render()
            self.alert("Recovery Lab armed", "Back up your camera first. Click Download (Ctrl+D) to run one bounded "
                       "test; the recognized photos are received before any extra read. Do not repeat after a timeout.")

    def driver_help(self):
        if self.modal is None:
            self.alert("USB driver for PalmClix", DRIVER_HELP)

    # ------------------------------------------------------------ diagnostics
    def copy_diagnostics(self):
        if not self.log_lines or self.modal is not None:
            return
        self.root.clipboard_clear()
        self.root.clipboard_append("\n".join(self.log_lines))
        if not self.busy:
            self.progress = "Diagnostics copied to clipboard"
            self.render()

    def show_log(self):
        if not self.log_lines or self.modal is not None:
            return
        path = core.diagnostics_log_path()
        try:
            path.write_text("\n".join(self.log_lines) + "\n", encoding="utf-8")
        except OSError as exc:
            self.alert("Could not show log", str(exc), "error")
            return
        problem = open_path(path)
        if problem:
            self.alert("Could not show log", problem, "error")


# ---------------------------------------------------------------------------
# Entry point


def run_hidden_mode(argv):
    """The exit code of a hidden verification flag (handled before any Tk window
    exists), or None to start the app."""
    if not argv or argv[0] not in HIDDEN_MODES:
        return None
    mode, rest = argv[0], list(argv[1:])
    if not rest or rest[0].startswith("--"):
        return 2
    target, session = rest[0], None
    if rest[1:]:
        if mode == "--dump-luts" or len(rest) != 3 or rest[1] != "--session":
            return 2
        session = rest[2]
    try:
        import palmclix_selftest as selftest       # inside the try: a packaging gap is a result too
        if mode == "--self-test":
            return selftest.run_self_test(target, session)
        if mode == "--dump-luts":
            return selftest.dump_luts(target)
        return selftest.render_snapshots(target, session)
    except Exception:
        append_crash_log(f"{mode} failed:\n{traceback.format_exc()}")
        return 1


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    code = run_hidden_mode(argv)
    if code is not None:
        return code
    if tk is None:
        raise SystemExit("PalmClix needs Tk (tkinter), which this Python does not include.")
    root = tk.Tk()
    app = PalmClixApp(root)
    root.report_callback_exception = app.report_exception
    root.mainloop()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception:
        details = traceback.format_exc()
        append_crash_log(details)
        if hidden_mode_requested():
            sys.exit(1)          # a verification run: the crash log and exit code 1, never an error box
        try:
            messagebox.showerror("PalmClix could not start", details[-1500:] + f"\n\nSaved to {core.crash_log_path()}")
        except Exception:
            pass
        if core.FROZEN:
            sys.exit(1)          # PyInstaller would show the same traceback in a second box
        raise
