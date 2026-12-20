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


def run_script_process(script_path, argv=None):
    """
    Execute a script with runpy, from its own directory, as __main__.
    os.chdir is fine here: this runs in a separate spawned process and does
    not touch the launcher's working directory.

    'argv' is an optional list of command-line arguments (e.g. data files to
    pre-load); it is placed in sys.argv exactly as a shell invocation would.
    """
    use_pica_icon()
    bring_to_front_once()
    try:
        os.chdir(os.path.dirname(script_path))
        sys.argv = [script_path] + list(argv or [])
        runpy.run_path(script_path, run_name="__main__")
    except Exception as e:
        print(f"--- Sub-process Error in {os.path.basename(script_path)} ---")
        print(e)
        print("-------------------------")


# ------------------------------------------------------------ warm spare
# Most of a module's start-up is not the module at all: a fresh spawned
# Python spends 3-4 s importing matplotlib, numpy, Pillow, pyvisa and
# pymeasure before the script draws a single widget. The launcher keeps one
# spare process that has already paid for those imports and sits idle on a
# pipe. A click hands it the script path, so the module starts with every
# library loaded, and a fresh spare is started behind it. The scripts are
# run unchanged, exactly as run_script_process runs them.

# What the modules import (tallied over pica/): Tk dialogs on every window,
# matplotlib's TkAgg canvas in ~105 scripts, pyvisa in ~125, pymeasure's
# Keithley drivers in ~28. Each is optional; a missing one is just skipped.
# pyplot is left out on purpose: it is rare in the modules and importing it
# would settle matplotlib's backend before the script chooses its own.
PREWARM_MODULES = (
    "tkinter", "tkinter.ttk", "tkinter.filedialog", "tkinter.messagebox",
    "tkinter.scrolledtext", "tkinter.font",
    "numpy",
    "matplotlib", "matplotlib.figure", "matplotlib.gridspec",
    "matplotlib.ticker", "matplotlib.backends.backend_tkagg",
    "PIL.Image", "PIL.ImageTk",
    "pyvisa", "pyvisa.errors",
    "pymeasure.instruments.keithley",
)

# Opt out (e.g. on a low-memory PC): set PICA_NO_WARM_SPARE=1.
WARM_SPARE_ENV = "PICA_NO_WARM_SPARE"


def warm_spare_enabled():
    return os.environ.get(WARM_SPARE_ENV, "").strip().lower() not in (
        "1", "true", "yes", "on")


def _prewarm():
    """Import what the modules use, then warm matplotlib's font caches.

    Warnings are silenced only here (gpib_ctypes complains when no GPIB
    library is installed); a module that imports the same package later
    simply finds it loaded. Nothing global is changed: no backend is
    selected, no rcParams are touched and no Tk window is made.
    """
    import importlib
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        for name in PREWARM_MODULES:
            try:
                importlib.import_module(name)
            except Exception:
                pass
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


def warm_spare_main(conn):
    """Process target of the spare: preload, then wait for one script.

    The launcher sends (script_path, argv); closing the pipe instead (the
    launcher quit or replaced the spare) ends the process quietly.
    """
    _prewarm()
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
    script_path, argv = job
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

    def take(self, script_path, argv=None):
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
            conn.send((script_path, list(argv or [])))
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
