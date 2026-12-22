'''
Process target for modules launched from the v2 launcher.

Kept in its own tiny, Tk-free module on purpose. With the 'spawn' start
method the child process unpickles the target by importing the module that
defines it; when the target lived in pica.main, every launched module first
imported tkinter, PIL and the whole legacy launcher (~0.3 s) before its own
script even started. Importing this file costs only os/sys/runpy.

Copied from run_script_process in pica/main.py (the v1 launcher keeps its
own copy); keep the two in step.
'''
import os
import sys
import runpy

# The window icon every PICA process uses (launchers and launched modules).
PICA_ICON = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         "assets", "LOGO", "PICA_LOGO_ICON.ico")


def use_pica_icon():
    """Give every Tk window this process creates the PICA icon (Windows).

    Called at the start of a process, before any window exists, so no module
    has to know about it. tkinter is imported here, not at the top: importing
    this file must stay Tk-free (see the module docstring). Cosmetic only --
    any failure is ignored and the window keeps Tk's feather.
    """
    if sys.platform != "win32" or not os.path.exists(PICA_ICON):
        return
    try:
        import ctypes
        # Own taskbar identity, so PICA windows group as PICA and show their
        # own icon instead of python.exe's.
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "UGC-DAE-CSR.PICA")
    except Exception:
        pass
    try:
        import tkinter
        if getattr(tkinter.Tk, "_pica_icon", False):
            return
        original_init = tkinter.Tk.__init__

        def init_with_icon(self, *args, **kwargs):
            original_init(self, *args, **kwargs)
            try:
                # default= applies to this root and every Toplevel under it.
                self.iconbitmap(default=PICA_ICON)
                # Tk only hands Windows the 16 / 32 px images, which the
                # taskbar stretches on a scaled display (blurry at 125 %).
                # Each window, as it maps, gets the exact sizes instead.
                for cls in ('Tk', 'Toplevel'):
                    self.bind_class(cls, '<Map>', _sharp_icon, add='+')
            except Exception:
                pass
        tkinter.Tk.__init__ = init_with_icon
        tkinter.Tk._pica_icon = True
    except Exception:
        pass


def _sharp_icon(event):
    """Set a window's small and big icons at the display's real size.

    Tk is not DPI-aware, so it picks 16 / 32 px and the taskbar rescales
    them. The scale factor (125 % -> 20 / 30 px) comes from the display, and
    the .ico carries those sizes (16-48 px in steps of the usual scales).
    Done once per window.
    """
    widget = event.widget
    if getattr(widget, '_pica_sharp_icon', False):
        return
    widget._pica_sharp_icon = True
    try:
        import ctypes
        user32 = ctypes.windll.user32
        user32.LoadImageW.restype = ctypes.c_void_p
        user32.SendMessageW.argtypes = (ctypes.c_void_p, ctypes.c_uint,
                                        ctypes.c_void_p, ctypes.c_void_p)
        scale = ctypes.windll.shcore.GetScaleFactorForDevice(0) / 100.0
        hwnd = int(widget.wm_frame(), 16)
        WM_SETICON, IMAGE_ICON, LR_LOADFROMFILE = 0x0080, 1, 0x0010
        # Small = title bar (16 px at 100 %); big = the taskbar button, which
        # Windows 11 draws at 24 px at 100 % (30 px at 125 %).
        for which, base in ((0, 16), (1, 24)):      # ICON_SMALL, ICON_BIG
            px = int(round(base * scale))
            icon = user32.LoadImageW(None, PICA_ICON, IMAGE_ICON, px, px,
                                     LR_LOADFROMFILE)
            if icon:
                user32.SendMessageW(hwnd, WM_SETICON, which, icon)
    except Exception:
        pass


# ------------------------------------------------------ come to the front
# Windows will not let a background process take the foreground, so a module
# started from the launcher used to open behind it. Two halves fix that: the
# launcher (the foreground process at click time) grants the child the right
# with allow_foreground(pid), and the child raises its first window once with
# bring_to_front_once(). Both are no-ops off Windows and never raise.

# How long the first window stays topmost before going back to normal.
FRONT_TOPMOST_MS = 400
ASFW_ANY = -1


def allow_foreground(pid=None):
    """Launcher side: let the launched process (or, with no pid, any process)
    bring its window to the foreground. Windows only; failures are ignored."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        target = int(pid) if pid else ASFW_ANY
        ctypes.windll.user32.AllowSetForegroundWindow(target)
    except Exception:
        pass


def _raise_window(widget):
    """Lift a window above the others and give it focus, once.

    -topmost is what actually puts it over the launcher; it is always taken
    off again after FRONT_TOPMOST_MS, even if lifting or focusing failed.
    """
    try:
        widget.lift()
        widget.attributes('-topmost', True)
        widget.focus_force()
    except Exception:
        pass
    finally:
        def _clear():
            try:
                widget.attributes('-topmost', False)
            except Exception:
                pass
        try:
            widget.after(FRONT_TOPMOST_MS, _clear)
        except Exception:
            _clear()


def bring_to_front_once():
    """Child side: raise the first window this process shows, one time.

    Hooks tkinter.Tk.__init__ (as use_pica_icon does) so no module has to
    change. The first Tk root gets a class binding on <Map> for 'Tk' and
    'Toplevel' windows; the first one to appear is raised and the binding
    does nothing after that, so a later dialog or a restored window is left
    alone. Called from run_script_process only, never in the launcher; on a
    warm spare that is at hand-over time, not when the spare was made.
    """
    if sys.platform != "win32":
        return
    try:
        import tkinter
        if getattr(tkinter.Tk, "_pica_front", False):
            return
        original_init = tkinter.Tk.__init__
        state = {"hooked": False, "done": False}

        def on_map(event):
            if state["done"]:
                return
            widget = event.widget
            try:
                if widget.winfo_toplevel() is not widget:
                    return      # a child widget mapping, not a window
            except Exception:
                return
            state["done"] = True
            try:
                widget.after_idle(_raise_window, widget)
            except Exception:
                pass

        def init_then_front(self, *args, **kwargs):
            original_init(self, *args, **kwargs)
            if state["hooked"]:
                return
            state["hooked"] = True
            try:
                for cls in ('Tk', 'Toplevel'):
                    self.bind_class(cls, '<Map>', on_map, add='+')
            except Exception:
                pass
        tkinter.Tk.__init__ = init_then_front
        tkinter.Tk._pica_front = True
    except Exception:
        pass


# --------------------------------------------------- auto-maximize on launch
# Every experiment module launched from the main or advanced launcher opens
# maximized (Windows state('zoomed'), X11 attributes('-zoomed', True)) so plots
# and controls fill the display without hiding the title bar or taskbar. Fixed
# compact utility windows that declare resizable(False, False) are left alone.
# Opt out by setting PICA_NO_AUTO_MAXIMIZE=1.

AUTO_MAXIMIZE_ENV = "PICA_NO_AUTO_MAXIMIZE"

# Compact scanners, calculators, consoles, and diagnostics have their own
# smaller designed window geometry (some position beside an experiment window)
# and should NOT be forced full-screen on launch.
NO_AUTO_MAXIMIZE_SCRIPTS = frozenset({
    "GPIB_Instrument_Scanner_GUI.py",
    "GPIB_Scanner_32bit_GUI.py",
    "Quick_Calc_GUI.py",
    "Time_Utility_GUI.py",
    "Unit_Converter_GUI.py",
    "Ohms_Law_Calculator_GUI.py",
    "List_Maker_GUI.py",
    "SCPI_Console_GUI.py",
    "PICA_Console_GUI.py",
    "GUI_Basic_Format.py",
})


def auto_maximize_enabled():
    return os.environ.get(AUTO_MAXIMIZE_ENV, "").strip().lower() not in (
        "1", "true", "yes", "on")


def should_auto_maximize(script_path):
    """True for experiment/plotter modules; False for compact scanners/utilities."""
    if not script_path:
        return True
    name = os.path.basename(str(script_path))
    if name in NO_AUTO_MAXIMIZE_SCRIPTS or name.startswith("Diagnostics_"):
        return False
    return True


def _maximize_window(widget):
    """Maximize a resizable top-level Tk window safely (Windows + X11)."""
    try:
        rw, rh = widget.resizable()
        if not (bool(rw) and bool(rh)):
            return
    except Exception:
        pass
    try:
        if sys.platform == "win32":
            widget.state("zoomed")
            return
    except Exception:
        pass
    try:
        widget.attributes("-zoomed", True)
        return
    except Exception:
        pass
    try:
        widget.state("zoomed")
    except Exception:
        pass


def maximize_first_window_once():
    """Child side: maximize the first resizable window this process shows, once.

    Hooks tkinter.Tk.__init__ (like bring_to_front_once) so launched modules
    from either launcher open full-screen/maximized without modifying each GUI
    or affecting the launcher itself or later pop-up dialogs.
    """
    if not auto_maximize_enabled():
        return
    try:
        import tkinter
        if getattr(tkinter.Tk, "_pica_auto_max", False):
            return
        original_init = tkinter.Tk.__init__
        state = {"hooked": False, "done": False}

        def on_map(event):
            if state["done"]:
                return
            widget = event.widget
            try:
                if widget.winfo_toplevel() is not widget:
                    return      # a child widget mapping, not a top-level window
            except Exception:
                return
            state["done"] = True
            try:
                widget.after_idle(_maximize_window, widget)
            except Exception:
                _maximize_window(widget)

        def init_then_maximize(self, *args, **kwargs):
            original_init(self, *args, **kwargs)
            if state["hooked"]:
                return
            state["hooked"] = True
            try:
                for cls in ('Tk', 'Toplevel'):
                    self.bind_class(cls, '<Map>', on_map, add='+')
            except Exception:
                pass
        tkinter.Tk.__init__ = init_then_maximize
        tkinter.Tk._pica_auto_max = True
    except Exception:
        pass


# ------------------------------------------------------ staged-script badge
# A script run from pica/staging/ (Module Workbench, or a launcher override)
# says so in its window titles, so it is never mistaken for the stock module.
# Off unless PICA_STAGED_BADGE=1: an ordinary launch reads one environment
# variable and nothing is patched.

STAGED_BADGE_ENV = "PICA_STAGED_BADGE"
STAGED_TAG = "[STAGED]"


def take_staged_flag():
    """True if this process runs a staged script. The variable is removed, so
    a stock tool opened from the staged window is not badged as well."""
    return os.environ.pop(STAGED_BADGE_ENV, "") == "1"


def badge_staged_windows():
    """Put [STAGED] in front of every Tk / Toplevel title in this process."""
    try:
        import tkinter
        if getattr(tkinter.Wm, "_pica_staged", False):
            return
        original_title = tkinter.Wm.wm_title
        original_init = tkinter.Tk.__init__

        def tagged_title(self, string=None):
            if string is not None and STAGED_TAG not in str(string):
                string = f"{STAGED_TAG} {string}"
            return original_title(self, string)

        def init_with_badge(self, *args, **kwargs):
            original_init(self, *args, **kwargs)
            try:
                self.wm_title(self.wm_title())  # a window that never sets one
            except Exception:
                pass
        tkinter.Wm.wm_title = tkinter.Wm.title = tagged_title
        tkinter.Tk.__init__ = init_with_badge
        tkinter.Wm._pica_staged = True
    except Exception:
        pass


def fail_staged_run():
    """After a staged script raised: full traceback and exit code 1."""
    import traceback
    traceback.print_exc()
    raise SystemExit(1)


# -------------------------------------------- global Tk / Matplotlib tuning
# Low-risk global patches applied once per process without modifying each GUI:
#   1. Default tk.PanedWindow(opaqueresize=False) so sash dragging does not
#      re-render embedded Matplotlib figures on every pixel of drag.
#   2. Debounce Matplotlib FigureCanvasTkAgg.resize() (~50 ms) without ever
#      importing matplotlib eagerly.
#   3. Apply Matplotlib's built-in 'fast' engine rcParams (path.simplify and
#      agg.path.chunksize=10000, preserving Matplotlib's default
#      path.simplify_threshold) lazily when matplotlib is loaded.
#   4. Coalesce rapid FigureCanvasTkAgg.draw_idle() bursts (33 ms floor) so
#      pan/zoom storms never starve Tk clicks or scrolling.
#   5. Batch tk.Text / ScrolledText append-at-END console writes into a single
#      after_idle flush (keeping 100% of every line completely scrollable, zero
#      truncation) with smart near-bottom see('end') so scrolling up never
#      snaps back down.
#   6. Debounce scrollable left-panel inner-frame <Configure> callbacks
#      (canvas.configure(scrollregion=canvas.bbox("all"))) (~40 ms) across all
#      GUIs while running the first <Configure> immediately.
# Opt out by setting PICA_NO_TK_OPT=1.

TK_OPT_ENV = "PICA_NO_TK_OPT"
MPL_RESIZE_DEBOUNCE_MS = 50
MPL_DRAW_IDLE_MIN_MS = 33
MPL_DRAW_IDLE_MAX_MS = 500
CANVAS_SCROLLREGION_DEBOUNCE_MS = 40
TEXT_NEAR_BOTTOM_FRAC = 0.999

_TEXT_FLUSH_BEFORE_METHODS = (
    "get", "delete", "replace", "index", "compare", "count", "search", "dump",
    "bbox", "dlineinfo", "yview", "yview_moveto", "yview_scroll",
    "yview_pickplace", "tag_add", "tag_remove", "tag_ranges",
    "tag_nextrange", "tag_prevrange", "tag_names", "mark_set", "mark_unset",
    "mark_names", "edit_modified", "edit_reset", "edit_separator",
    "edit_undo", "edit_redo",
)


def tk_opt_enabled():
    return os.environ.get(TK_OPT_ENV, "").strip().lower() not in (
        "1", "true", "yes", "on")


def _apply_mpl_fast_rcparams():
    """Apply safe Matplotlib rendering rcParams if matplotlib is loaded.

    Preserves Matplotlib's default path.simplify_threshold (1/9) so exported
    vector PDF/EPS figures never undergo unexpected point thinning.
    """
    mpl = sys.modules.get("matplotlib")
    if mpl is None:
        return False
    if getattr(mpl, "_pica_fast_rcparams", False):
        return True
    try:
        rc = getattr(mpl, "rcParams", None)
        if rc is None:
            return False
        rc["path.simplify"] = True
        rc["agg.path.chunksize"] = 10000
        mpl._pica_fast_rcparams = True
        return True
    except Exception:
        return False


def _patch_mpl_draw_idle():
    """Coalesce rapid FigureCanvasTkAgg.draw_idle() calls (33 ms floor,
    adapting to the previous draw's duration up to MPL_DRAW_IDLE_MAX_MS) if
    matplotlib's TkAgg backend is already imported. Never imports matplotlib."""
    mod = sys.modules.get("matplotlib.backends.backend_tkagg")
    if mod is None:
        return False
    cls = getattr(mod, "FigureCanvasTkAgg", None)
    if cls is None:
        return False
    if getattr(cls, "_pica_coalesced_draw_idle", False):
        return True
    orig_draw_idle = getattr(cls, "draw_idle", None)
    if orig_draw_idle is None:
        return False
    try:
        import tkinter
        tcl_error = getattr(tkinter, "TclError", Exception)
    except Exception:
        tcl_error = Exception
    import time
    min_interval_s = MPL_DRAW_IDLE_MIN_MS / 1000.0
    max_interval_s = MPL_DRAW_IDLE_MAX_MS / 1000.0

    def coalesced_draw_idle(self, *args, **kwargs):
        if getattr(self, "_idle_draw_id", None):
            return
        tkcanvas = getattr(self, "_tkcanvas", None)
        if tkcanvas is None or not (
                hasattr(tkcanvas, "after_idle") and hasattr(tkcanvas, "after")):
            return orig_draw_idle(self, *args, **kwargs)

        now = time.monotonic()
        last = getattr(self, "_pica_last_idle_draw", 0.0)
        last_dur = getattr(self, "_pica_last_draw_duration", 0.0)
        # Measure spacing from draw completion and adapt to the last draw's
        # duration (capped at MPL_DRAW_IDLE_MAX_MS) so slow renders never run
        # back-to-back and starve Tk input/Stop buttons.
        target_interval_s = min(max_interval_s, max(min_interval_s, last_dur))
        elapsed = now - last

        def _run_idle_draw(*_args):
            t0 = time.monotonic()
            try:
                self.draw()
            except tcl_error:
                pass
            finally:
                t1 = time.monotonic()
                self._pica_last_idle_draw = t1
                self._pica_last_draw_duration = max(0.0, t1 - t0)
                self._idle_draw_id = None

        try:
            if last == 0.0 or elapsed >= target_interval_s:
                self._idle_draw_id = tkcanvas.after_idle(_run_idle_draw)
            else:
                delay_ms = max(1, int((target_interval_s - elapsed) * 1000.0))
                self._idle_draw_id = tkcanvas.after(delay_ms, _run_idle_draw)
        except tcl_error:
            self._idle_draw_id = None

    cls.draw_idle = coalesced_draw_idle
    cls._pica_coalesced_draw_idle = True
    return True


def _patch_mpl_tk_resize():
    """Debounce FigureCanvasTkAgg.resize() if matplotlib's TkAgg backend is
    already imported. Never imports matplotlib itself."""
    mod = sys.modules.get("matplotlib.backends.backend_tkagg")
    if mod is None:
        return False
    cls = getattr(mod, "FigureCanvasTkAgg", None)
    if cls is None:
        return False
    if getattr(cls, "_pica_debounced_resize", False):
        return True
    try:
        import tkinter
        tcl_error = getattr(tkinter, "TclError", Exception)
    except Exception:
        tcl_error = Exception
    orig_resize = cls.resize

    def debounced_resize(self, event):
        try:
            size = (event.width, event.height)
        except Exception:
            return orig_resize(self, event)

        # Initial map: draw immediately so there is no delay or flash.
        if not getattr(self, "_pica_first_resize_done", False):
            self._pica_first_resize_done = True
            self._pica_last_size = size
            self._pica_resize_after = None
            self._pica_pending_size = None
            return orig_resize(self, event)

        tkcanvas = getattr(self, "_tkcanvas", None)
        if tkcanvas is None or not hasattr(tkcanvas, "after"):
            self._pica_last_size = size
            return orig_resize(self, event)

        pending = getattr(self, "_pica_resize_after", None)
        if size == getattr(self, "_pica_last_size", None):
            if pending is not None:
                try:
                    tkcanvas.after_cancel(pending)
                except Exception:
                    pass
                self._pica_resize_after = None
                self._pica_pending_size = None
            return

        if pending is not None:
            if size == getattr(self, "_pica_pending_size", None):
                return
            try:
                tkcanvas.after_cancel(pending)
            except Exception:
                pass
            self._pica_resize_after = None

        self._pica_pending_size = size
        saved_event = event

        def _apply():
            self._pica_resize_after = None
            self._pica_pending_size = None
            self._pica_last_size = size
            try:
                orig_resize(self, saved_event)
            except tcl_error:
                pass

        try:
            self._pica_resize_after = tkcanvas.after(
                MPL_RESIZE_DEBOUNCE_MS, _apply)
        except tcl_error:
            self._pica_resize_after = None
            self._pica_pending_size = None
        except Exception:
            self._pica_resize_after = None
            self._pica_pending_size = None
            self._pica_last_size = size
            return orig_resize(self, event)

    cls.resize = debounced_resize
    cls._pica_debounced_resize = True
    return True


def _wrap_canvas_child_configure(widget, func, tcl_error):
    """Throttle <Configure> callbacks on frames embedded inside a tk.Canvas.

    Uses a leading-edge throttle with trailing coalesce:
    - When at least CANVAS_SCROLLREGION_DEBOUNCE_MS has elapsed since the last
      run (including the first Configure and isolated dynamic row additions
      such as Quick_Calc_GUI's Enter -> after_idle(yview_moveto(1.0))), runs
      immediately so scrollregion is up to date before any after_idle scroll.
    - Duplicate unchanged (width, height) events are skipped.
    - Rapid resize bursts within the throttle window coalesce to one trailing
      call with the latest event.
    """
    import time
    min_interval_s = CANVAS_SCROLLREGION_DEBOUNCE_MS / 1000.0
    state = {
        "last_run": 0.0,
        "last_size": None,
        "pending_size": None,
        "after_id": None,
    }

    def _cancel_pending():
        pending = state["after_id"]
        if pending is not None:
            state["after_id"] = None
            state["pending_size"] = None
            try:
                widget.after_cancel(pending)
            except Exception:
                pass

    def debounced_configure(event):
        w = getattr(event, "width", None)
        h = getattr(event, "height", None)
        size = (w, h) if (w is not None and h is not None) else None

        if size is not None and size == state["last_size"]:
            _cancel_pending()
            return

        now = time.monotonic()
        elapsed = now - state["last_run"]
        if (state["last_run"] == 0.0 or elapsed >= min_interval_s
                or not hasattr(widget, "after")):
            _cancel_pending()
            state["last_run"] = now
            state["last_size"] = size
            return func(event)

        pending = state["after_id"]
        if pending is not None:
            if size is not None and size == state["pending_size"]:
                return
            _cancel_pending()

        state["pending_size"] = size
        saved_event = event

        def _apply():
            state["after_id"] = None
            state["pending_size"] = None
            state["last_run"] = time.monotonic()
            state["last_size"] = size
            try:
                func(saved_event)
            except tcl_error:
                pass

        delay_ms = max(1, int((min_interval_s - elapsed) * 1000.0))
        try:
            state["after_id"] = widget.after(delay_ms, _apply)
        except tcl_error:
            state["after_id"] = None
            state["pending_size"] = None
        except Exception:
            state["after_id"] = None
            state["pending_size"] = None
            state["last_run"] = now
            state["last_size"] = size
            return func(event)

    debounced_configure._pica_cancel = _cancel_pending
    return debounced_configure


def _patch_canvas_child_configure(tkinter):
    """Throttle scrollable-panel inner-frame <Configure> bindings globally."""
    misc_cls = getattr(tkinter, "Misc", None)
    canvas_cls = getattr(tkinter, "Canvas", None)
    if misc_cls is None or canvas_cls is None:
        return False
    if getattr(misc_cls, "_pica_debounced_canvas_configure", False):
        return True
    orig_bind = getattr(misc_cls, "bind", None)
    if orig_bind is None:
        return False
    tcl_error = getattr(tkinter, "TclError", Exception)

    def debounced_bind(self, sequence=None, func=None, add=None):
        if (sequence == "<Configure>" and callable(func)
                and not isinstance(self, canvas_cls)
                and isinstance(getattr(self, "master", None), canvas_cls)):
            if add not in ("+", True):
                prev_cancels = getattr(self, "_pica_canvas_cfg_cancels", None)
                if prev_cancels:
                    for cancel_fn in prev_cancels:
                        cancel_fn()
                    prev_cancels.clear()
            wrapped = _wrap_canvas_child_configure(self, func, tcl_error)
            cancels = getattr(self, "_pica_canvas_cfg_cancels", None)
            if cancels is None:
                cancels = []
                self._pica_canvas_cfg_cancels = cancels
            cancels.append(wrapped._pica_cancel)
            func = wrapped
        return orig_bind(self, sequence, func, add)

    misc_cls.bind = debounced_bind
    misc_cls._pica_debounced_canvas_configure = True
    return True


def _flatten_text_chunks(queue):
    """Coalesce queued (chars, args) appends into minimal args for Text.insert."""
    pairs = []
    for chars, args in queue:
        text = str(chars)
        if not args:
            pairs.append((text, ""))
        elif len(args) == 1:
            tag = "" if args[0] in ("", (), None) else args[0]
            pairs.append((text, tag))
        else:
            tag0 = "" if args[0] in ("", (), None) else args[0]
            pairs.append((text, tag0))
            for i in range(1, len(args), 2):
                c = str(args[i])
                raw_t = args[i + 1] if (i + 1) < len(args) else ""
                t = "" if raw_t in ("", (), None) else raw_t
                pairs.append((c, t))

    merged = []
    for text, tag in pairs:
        if merged and merged[-1][1] == tag:
            merged[-1] = (merged[-1][0] + text, tag)
        else:
            merged.append((text, tag))

    if not merged:
        return ()
    if len(merged) == 1 and merged[0][1] == "":
        return (merged[0][0],)
    flat = []
    for text, tag in merged:
        flat.append(text)
        flat.append(tag)
    return tuple(flat)


def _is_text_disabled(widget):
    """Return True if a tk.Text widget currently has state == 'disabled'."""
    cget = getattr(widget, "cget", None)
    if cget is None:
        return False
    try:
        return str(cget("state")).lower() == "disabled"
    except Exception:
        return False


def _is_text_near_bottom(widget):
    """Return True when the widget is unmapped, fits in view, or is scrolled
    to the bottom so incoming logs auto-follow without yanking a user who has
    scrolled up to read earlier lines."""
    ismapped = getattr(widget, "winfo_ismapped", None)
    if ismapped is not None:
        try:
            if not ismapped():
                return True
        except Exception:
            pass
    yview = getattr(widget, "yview", None)
    if yview is None:
        return True
    try:
        yv = yview()
        if len(yv) >= 2:
            bottom = float(yv[1])
            if bottom <= 0.0:
                return True
            return bottom >= TEXT_NEAR_BOTTOM_FRAC
    except Exception:
        pass
    return True


def _patch_text_batched_flush(tkinter):
    """Batch tk.Text / ScrolledText append-at-END writes into after_idle.

    Zero lines are ever dropped or truncated (100% of text remains scrollable).
    Any read or non-END mutation flushes the queue synchronously first so all
    existing code and tests observe exact standard Tk semantics.
    """
    text_cls = getattr(tkinter, "Text", None)
    if text_cls is None:
        return False
    if getattr(text_cls, "_pica_batched_text", False):
        return True
    orig_insert = getattr(text_cls, "insert", None)
    orig_see = getattr(text_cls, "see", None)
    if orig_insert is None or orig_see is None:
        return False
    orig_configure = getattr(text_cls, "configure", None)
    orig_destroy = getattr(text_cls, "destroy", None)
    tcl_error = getattr(tkinter, "TclError", Exception)

    def _flush(widget, allow_see=True, from_timer=False):
        flush_id = getattr(widget, "_pica_text_flush_id", None)
        if flush_id is not None:
            widget._pica_text_flush_id = None
            if not from_timer:
                after_cancel = getattr(widget, "after_cancel", None)
                if after_cancel is not None:
                    try:
                        after_cancel(flush_id)
                    except Exception:
                        pass

        queue = getattr(widget, "_pica_text_queue", None)
        pending_see = getattr(widget, "_pica_pending_see_end", False)
        widget._pica_pending_see_end = False

        if not queue:
            if pending_see and allow_see and _is_text_near_bottom(widget):
                try:
                    orig_see(widget, "end")
                except tcl_error:
                    pass
            return

        chunks = queue[:]
        del queue[:len(chunks)]

        want_see = (pending_see and allow_see
                    and _is_text_near_bottom(widget))
        was_disabled = _is_text_disabled(widget)
        flat_args = _flatten_text_chunks(chunks)
        if not flat_args:
            return

        try:
            if was_disabled and orig_configure is not None:
                orig_configure(widget, state="normal")
            try:
                orig_insert(widget, "end", *flat_args)
                if want_see:
                    orig_see(widget, "end")
            finally:
                if was_disabled and orig_configure is not None:
                    try:
                        orig_configure(widget, state="disabled")
                    except tcl_error:
                        pass
        except tcl_error:
            pass

    def batched_insert(self, index, chars, *args):
        if (isinstance(index, str) and index.lower() == "end"
                and hasattr(self, "after_idle")):
            if _is_text_disabled(self):
                return orig_insert(self, index, chars, *args)
            queue = getattr(self, "_pica_text_queue", None)
            if queue is None:
                queue = []
                self._pica_text_queue = queue
            queue.append((chars, args))
            if getattr(self, "_pica_text_flush_id", None) is None:
                try:
                    self._pica_text_flush_id = self.after_idle(
                        lambda w=self: _flush(w, allow_see=True,
                                              from_timer=True))
                except tcl_error:
                    self._pica_text_flush_id = None
                    queue.clear()
                except Exception:
                    self._pica_text_flush_id = None
                    _flush(self, allow_see=True)
            return None

        if getattr(self, "_pica_text_queue", None):
            _flush(self, allow_see=True)
        return orig_insert(self, index, chars, *args)

    def smart_see(self, index):
        if (isinstance(index, str) and index.lower() == "end"
                and getattr(self, "_pica_text_queue", None)):
            self._pica_pending_see_end = True
            return None
        if getattr(self, "_pica_text_queue", None):
            _flush(self, allow_see=False)
        return orig_see(self, index)

    def _make_flushing_wrapper(orig_method):
        def wrapped(self, *args, **kwargs):
            if getattr(self, "_pica_text_queue", None):
                _flush(self, allow_see=True)
            return orig_method(self, *args, **kwargs)
        return wrapped

    text_cls.insert = batched_insert
    text_cls.see = smart_see
    text_cls._pica_flush_text = _flush

    for name in _TEXT_FLUSH_BEFORE_METHODS:
        orig_method = getattr(text_cls, name, None)
        if orig_method is not None:
            setattr(text_cls, name, _make_flushing_wrapper(orig_method))

    if orig_destroy is not None:
        def cleanup_destroy(self, *args, **kwargs):
            flush_id = getattr(self, "_pica_text_flush_id", None)
            if flush_id is not None:
                self._pica_text_flush_id = None
                after_cancel = getattr(self, "after_cancel", None)
                if after_cancel is not None:
                    try:
                        after_cancel(flush_id)
                    except Exception:
                        pass
            queue = getattr(self, "_pica_text_queue", None)
            if queue is not None:
                queue.clear()
            self._pica_pending_see_end = False
            return orig_destroy(self, *args, **kwargs)

        text_cls.destroy = cleanup_destroy

    text_cls._pica_batched_text = True
    return True


def optimize_tk_responsiveness():
    """Install low-risk global Tk responsiveness patches.

    Safe to call multiple times (idempotent), never raises on headless or
    mocked environments, and respects PICA_NO_TK_OPT=1. tkinter is imported
    lazily so importing pica.spawn_target stays Tk-free and matplotlib-free.
    """
    if not tk_opt_enabled():
        return
    try:
        import tkinter
    except Exception:
        return

    # A. Default tk.PanedWindow opaqueresize=False (ttk.PanedWindow does not
    # have an opaqueresize option, so only tk.PanedWindow is wrapped).
    try:
        paned_cls = getattr(tkinter, "PanedWindow", None)
        if paned_cls is not None and not getattr(
                paned_cls, "_pica_opaque_false", False):
            original_paned_init = paned_cls.__init__

            def init_paned(self, *args, **kwargs):
                has_cnf_opt = (len(args) >= 2 and isinstance(args[1], dict)
                               and "opaqueresize" in args[1])
                if "opaqueresize" not in kwargs and not has_cnf_opt:
                    kwargs["opaqueresize"] = False
                return original_paned_init(self, *args, **kwargs)

            paned_cls.__init__ = init_paned
            paned_cls._pica_opaque_false = True
    except Exception:
        pass

    # B. Batch tk.Text / ScrolledText append-at-END writes (100% scrollable,
    # zero dropped lines) + smart near-bottom see('end').
    try:
        _patch_text_batched_flush(tkinter)
    except Exception:
        pass

    # C. Debounce scrollable left-panel inner-frame <Configure> callbacks
    # (canvas.configure(scrollregion=canvas.bbox("all"))).
    try:
        _patch_canvas_child_configure(tkinter)
    except Exception:
        pass

    # D. Debounce Matplotlib resize + apply 'fast' rcParams + coalesce draw_idle
    # without ever importing matplotlib eagerly.
    def _patch_mpl_all():
        _apply_mpl_fast_rcparams()
        _patch_mpl_tk_resize()
        _patch_mpl_draw_idle()

    try:
        _patch_mpl_all()
        tk_cls = getattr(tkinter, "Tk", None)
        if tk_cls is not None and not getattr(tk_cls, "_pica_tk_opt", False):
            original_init = tk_cls.__init__
            state = {"hooked": False}

            def _on_map_patch_mpl(_event):
                _patch_mpl_all()

            def init_with_opt(self, *args, **kwargs):
                original_init(self, *args, **kwargs)
                if state["hooked"]:
                    return
                state["hooked"] = True
                try:
                    for cls in ('Tk', 'Toplevel'):
                        self.bind_class(cls, '<Map>', _on_map_patch_mpl,
                                        add='+')
                except Exception:
                    pass
                _patch_mpl_all()

            tk_cls.__init__ = init_with_opt
            tk_cls._pica_tk_opt = True
    except Exception:
        pass


def run_script_process(script_path, argv=None, source=None):
    """
    Execute a script with runpy, from its own directory, as __main__.
    os.chdir is fine here: this runs in a separate spawned process and does
    not touch the launcher's working directory.

    'argv' is an optional list of command-line arguments (e.g. data files to
    pre-load); it is placed in sys.argv exactly as a shell invocation would.
    """
    use_pica_icon()
    bring_to_front_once()
    if should_auto_maximize(script_path):
        maximize_first_window_once()
    optimize_tk_responsiveness()
    staged = take_staged_flag()     # only set for scripts from pica/staging/
    if staged:
        badge_staged_windows()
    log_session = None
    close_reason = "window closed"
    try:
        from pica import console_log
        default_source = "launcher-staged" if staged else "launcher"
        env_source = console_log.take_launch_source(default_source)
        launch_source = source or env_source
        log_session = console_log.install(
            script_path, source=launch_source, staged=staged)
    except Exception:
        log_session = None
    try:
        script_path = os.path.abspath(script_path)
        script_dir = os.path.dirname(script_path)
        if script_dir:
            os.chdir(script_dir)
        sys.argv = [script_path] + list(argv or [])
        runpy.run_path(script_path, run_name="__main__")
    except KeyboardInterrupt:
        close_reason = "interrupted"
        raise
    except SystemExit as e:
        try:
            from pica import console_log as _cl
            close_reason = _cl.handle_system_exit(log_session, e)
        except Exception:
            close_reason = "exit 1"
        raise
    except Exception as e:
        close_reason = "exception"
        if log_session is not None:
            import traceback
            log_session.write_traceback(traceback.format_exc())
        print(f"--- Sub-process Error in {os.path.basename(script_path)} ---")
        print(e)
        print("-------------------------")
        if staged:
            if log_session is not None:
                log_session.close("exception")
            fail_staged_run()
    finally:
        if log_session is not None:
            log_session.close(close_reason)


def run_staged_process(script_path, argv=None, source="launcher-staged"):
    """run_script_process for a script from pica/staging/: [STAGED] in the
    window titles, and a full traceback if it fails."""
    os.environ[STAGED_BADGE_ENV] = "1"
    run_script_process(script_path, argv, source=source)


# ------------------------------------------------------------ warm spare
# Most of a module's start-up is not the module at all: a fresh spawned
# Python spends 3-4 s importing matplotlib, numpy, Pillow, pyvisa and
# pymeasure before the script draws a single widget. The launcher keeps one
# spare process that has already paid for those imports and sits idle on a
# pipe. A click hands it the script path, so the module starts with every
# library loaded, and a fresh spare is started behind it. The scripts are
# run unchanged, exactly as run_script_process runs them.

# What the modules import (tallied over pica/): Tk dialogs on every window,
# Pillow on ~120 scripts, pyvisa on ~127, matplotlib's TkAgg canvas on ~124.
# Ordered fastest/most-universal first so early clicks interrupt cleanly with
# maximum useful warmup already done. pyplot is left out on purpose: it is
# rare in the modules and importing it would settle matplotlib's backend
# before the script chooses its own.
PREWARM_MODULES = (
    "tkinter", "tkinter.ttk", "tkinter.filedialog", "tkinter.messagebox",
    "tkinter.scrolledtext", "tkinter.font",
    "PIL.Image", "PIL.ImageTk",
    "pyvisa", "pyvisa.errors",
    "numpy",
    "matplotlib", "matplotlib.figure", "matplotlib.gridspec",
    "matplotlib.ticker", "matplotlib.backends.backend_tkagg",
)

# Heavy optional tail (~17% of GUIs import pymeasure, which pulls in pandas).
# Runs LAST -- after the Matplotlib Agg font warmup -- and only while the
# spare is still idle, so early clicks on non-pymeasure modules avoid waiting
# on unstarted tail imports. pandas is listed explicitly first to give an
# extra interruption point before the remaining pymeasure drivers load.
PREWARM_TAIL_MODULES = (
    "pandas",
    "pymeasure.instruments.keithley",
)

# Opt out (e.g. on a low-memory PC): set PICA_NO_WARM_SPARE=1.
WARM_SPARE_ENV = "PICA_NO_WARM_SPARE"


def warm_spare_enabled():
    return os.environ.get(WARM_SPARE_ENV, "").strip().lower() not in (
        "1", "true", "yes", "on")


def _prewarm_interrupted(conn):
    """True if a job has arrived on `conn` or the launcher closed the pipe.

    On Windows a closed Pipe raises BrokenPipeError from poll() rather than
    returning True, so treat OSError/EOFError as interrupted and let recv()
    exit cleanly.
    """
    if conn is None:
        return False
    poll = getattr(conn, "poll", None)
    if poll is None:
        return False
    try:
        return bool(poll())
    except (OSError, EOFError):
        return True


def _prewarm(conn=None):
    """Import what the modules use, then warm matplotlib's font caches.

    When `conn` is supplied, checks between steps and returns early as soon
    as a job arrives (or the pipe closes) so an early click never waits for
    unused imports. Warnings are silenced only here (gpib_ctypes complains
    when no GPIB library is installed); nothing global is changed: no backend
    is selected, no rcParams are touched and no Tk window is made.
    """
    import importlib
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        for name in PREWARM_MODULES:
            if _prewarm_interrupted(conn):
                return
            try:
                importlib.import_module(name)
            except Exception:
                pass
        if _prewarm_interrupted(conn):
            return
        try:
            import PIL.Image
            PIL.Image.preinit()
        except Exception:
            pass
        if _prewarm_interrupted(conn):
            return
        # The first figure a process lays out loads the font files and
        # builds the text-metric caches (over a second of tight_layout in a
        # module's first draw). An off-screen Agg figure does that once
        # here; the caches are per process and hold no figure state.
        try:
            from matplotlib.figure import Figure
            from matplotlib.backends.backend_agg import FigureCanvasAgg
            fig = Figure(figsize=(4, 3), dpi=72)
            FigureCanvasAgg(fig)
            ax = fig.add_subplot(111)
            ax.plot([0, 1], [0, 1])
            ax.set_title("T (K)", fontweight="bold")
            ax.set_xlabel("Temperature (K)")
            ax.set_ylabel(r"Resistance ($\Omega$)")
            fig.tight_layout()
            fig.canvas.draw()
        except Exception:
            pass
        for name in PREWARM_TAIL_MODULES:
            if _prewarm_interrupted(conn):
                return
            try:
                importlib.import_module(name)
            except Exception:
                pass


def warm_spare_main(conn):
    """Process target of the spare: preload, then wait for one script.

    The launcher sends (script_path, argv), with a third item for a staged
    script; closing the pipe instead (the
    launcher quit or replaced the spare) ends the process quietly.
    """
    _prewarm(conn)
    try:
        job = conn.recv()
    except (EOFError, OSError):
        return
    finally:
        try:
            conn.close()
        except OSError:
            pass
    if not job:
        return
    script_path, argv = job[:2]
    if len(job) > 2:                # (script_path, argv, "staged")
        run_staged_process(script_path, argv)
    else:
        run_script_process(script_path, argv)


class WarmSpare:
    """One pre-started module process, kept in reserve by the launcher.

    Tk-free and self-contained so it can be tested on its own. Every method
    swallows its own failures: if a spare cannot be made or reached, take()
    returns None and the caller starts a normal process, so launching never
    depends on this working.
    """

    def __init__(self, target=warm_spare_main):
        self._target = target
        self._proc = None
        self._conn = None
        self._closed = False
        import atexit
        # Runs before multiprocessing's own exit hook (atexit is LIFO), which
        # would otherwise wait on the idle spare forever.
        atexit.register(self.shutdown)

    @property
    def ready(self):
        return self._proc is not None and self._proc.is_alive()

    def start(self):
        """Start a spare unless one is already waiting."""
        if self._closed or self.ready:
            return
        self._discard()
        try:
            import multiprocessing
            reader, writer = multiprocessing.Pipe(duplex=False)
            proc = multiprocessing.Process(target=self._target,
                                           args=(reader,),
                                           name="PICA-warm-spare")
            proc.start()
            reader.close()      # the child holds its own copy
        except Exception:
            return
        self._proc, self._conn = proc, writer

    def take(self, script_path, argv=None, staged=False):
        """Hand a script to the spare and return its Process, or None.

        The spare may still be importing; it runs the script as soon as it
        is done, which is still sooner than a cold process would.
        """
        proc, conn = self._proc, self._conn
        self._proc = self._conn = None
        if proc is None:
            return None
        try:
            if not proc.is_alive():
                raise OSError("spare exited")
            job = (script_path, list(argv or []))
            conn.send(job + ("staged",) if staged else job)
            conn.close()
            return proc
        except Exception:
            self._kill(proc, conn)
            return None

    def _discard(self):
        proc, conn = self._proc, self._conn
        self._proc = self._conn = None
        if proc is not None:
            self._kill(proc, conn)

    @staticmethod
    def _kill(proc, conn):
        try:
            if conn is not None:
                conn.close()
        except Exception:
            pass
        try:
            if proc.is_alive():
                proc.terminate()    # idle: never handed a script
            proc.join(1.0)
        except Exception:
            pass

    def shutdown(self):
        """Stop the idle spare (launcher closing). Launched modules, which
        the spare has already become, are not touched."""
        self._closed = True
        self._discard()
