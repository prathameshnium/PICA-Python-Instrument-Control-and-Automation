"""Global Tkinter UI responsiveness tweaks (pica/spawn_target.py).

Headless tests: tkinter and matplotlib.backends.backend_tkagg are replaced by
fakes so no window is created and matplotlib is never eagerly imported."""
import os
import subprocess
import sys
import types

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from pica import spawn_target                     # noqa: E402


# ---------------------------------------------------------------- fakes
class FakeTclError(Exception):
    pass


class FakeTimerHost:
    """Minimal stand-in for _tkcanvas implementing after / after_cancel."""

    def __init__(self, fail_after=False):
        self._next_id = 1
        self._scheduled = {}
        self.after_calls = []
        self.cancelled = []
        self.fail_after = fail_after

    def after(self, ms, func):
        if self.fail_after:
            raise FakeTclError("invalid command name")
        token = f"after#{self._next_id}"
        self._next_id += 1
        self.after_calls.append((ms, token))
        self._scheduled[token] = func
        return token

    def after_cancel(self, token):
        self.cancelled.append(token)
        self._scheduled.pop(token, None)

    def fire_all(self):
        pending = list(self._scheduled.items())
        self._scheduled.clear()
        for _token, func in pending:
            func()


def _fake_tkinter(monkeypatch, bind_fails=False):
    """Fake tkinter with Tk and PanedWindow."""
    handlers = []

    class Tk:
        def __init__(self, *a, **k):
            pass

        def bind_class(self, cls, seq, func, add=None):
            if bind_fails:
                raise RuntimeError("bind_class")
            handlers.append((cls, seq, func, add))

    class PanedWindow:
        def __init__(self, *args, **kwargs):
            self.args = args
            self.kwargs = dict(kwargs)

    mod = types.ModuleType("tkinter")
    mod.Tk = Tk
    mod.PanedWindow = PanedWindow
    mod.TclError = FakeTclError
    monkeypatch.setitem(sys.modules, "tkinter", mod)
    return mod, handlers


def _fake_mpl_module(monkeypatch, fail_on_resize=False):
    calls = []

    class FigureCanvasTkAgg:
        def __init__(self, tkcanvas=None):
            if tkcanvas is not None:
                self._tkcanvas = tkcanvas

        def resize(self, event):
            calls.append((event.width, event.height))
            if fail_on_resize:
                raise FakeTclError("widget destroyed")

    mod = types.ModuleType("matplotlib.backends.backend_tkagg")
    mod.FigureCanvasTkAgg = FigureCanvasTkAgg
    monkeypatch.setitem(sys.modules, "matplotlib.backends.backend_tkagg", mod)
    return mod, FigureCanvasTkAgg, calls


def _ev(w, h):
    return types.SimpleNamespace(width=w, height=h)


# ----------------------------------------------------------- import hygiene
def test_importing_spawn_target_stays_tk_and_mpl_free():
    code = (
        "import sys; import pica.spawn_target; "
        "bad = [m for m in ('tkinter', 'matplotlib', 'matplotlib.pyplot', "
        "'matplotlib.backends.backend_tkagg') if m in sys.modules]; "
        "assert not bad, f'unexpected imports: {bad}'"
    )
    res = subprocess.run([sys.executable, "-c", code], cwd=REPO,
                         capture_output=True, text=True)
    assert res.returncode == 0, res.stderr or res.stdout


# -------------------------------------------------------------- env opt-out
def test_env_opt_out_disables_patching(monkeypatch):
    tk = _fake_tk_with_text_and_canvas(monkeypatch)
    _mod, canvas_cls, _calls = _fake_mpl_module(monkeypatch)
    orig_tk_init = tk.Tk.__init__
    orig_paned_init = tk.PanedWindow.__init__
    orig_text_insert = tk.Text.insert
    orig_text_see = tk.Text.see
    orig_misc_bind = tk.Misc.bind
    orig_resize = canvas_cls.resize

    monkeypatch.setenv(spawn_target.TK_OPT_ENV, "1")
    assert not spawn_target.tk_opt_enabled()
    spawn_target.optimize_tk_responsiveness()

    assert tk.Tk.__init__ is orig_tk_init
    assert tk.PanedWindow.__init__ is orig_paned_init
    assert tk.Text.insert is orig_text_insert
    assert tk.Text.see is orig_text_see
    assert tk.Misc.bind is orig_misc_bind
    assert canvas_cls.resize is orig_resize

    monkeypatch.delenv(spawn_target.TK_OPT_ENV)
    assert spawn_target.tk_opt_enabled()


# ------------------------------------------------------------- PanedWindow
def test_paned_window_defaults_opaqueresize_false_and_honors_explicit(
        monkeypatch):
    tk, _ = _fake_tkinter(monkeypatch)
    monkeypatch.delenv(spawn_target.TK_OPT_ENV, raising=False)
    monkeypatch.delitem(sys.modules, "matplotlib.backends.backend_tkagg",
                        raising=False)

    spawn_target.optimize_tk_responsiveness()

    pw_default = tk.PanedWindow("root", orient="horizontal")
    assert pw_default.kwargs["opaqueresize"] is False

    pw_true = tk.PanedWindow("root", orient="horizontal", opaqueresize=True)
    assert pw_true.kwargs["opaqueresize"] is True

    pw_false = tk.PanedWindow("root", orient="horizontal", opaqueresize=False)
    assert pw_false.kwargs["opaqueresize"] is False

    pw_cnf = tk.PanedWindow("root", {"opaqueresize": True})
    assert "opaqueresize" not in pw_cnf.kwargs


def test_optimize_is_idempotent_and_safe_on_bind_failure(monkeypatch):
    tk, _ = _fake_tkinter(monkeypatch, bind_fails=True)
    monkeypatch.delenv(spawn_target.TK_OPT_ENV, raising=False)
    monkeypatch.delitem(sys.modules, "matplotlib.backends.backend_tkagg",
                        raising=False)

    spawn_target.optimize_tk_responsiveness()
    tk_init_1 = tk.Tk.__init__
    pw_init_1 = tk.PanedWindow.__init__

    spawn_target.optimize_tk_responsiveness()
    assert tk.Tk.__init__ is tk_init_1
    assert tk.PanedWindow.__init__ is pw_init_1

    tk.Tk()  # must not raise even though bind_class fails


def test_optimize_swallows_missing_tkinter(monkeypatch):
    monkeypatch.delenv(spawn_target.TK_OPT_ENV, raising=False)
    monkeypatch.setitem(sys.modules, "tkinter", None)  # raises ImportError
    spawn_target.optimize_tk_responsiveness()          # must not raise


# -------------------------------------------- Matplotlib resize debouncing
def test_patch_mpl_does_nothing_when_mpl_not_loaded(monkeypatch):
    monkeypatch.delitem(sys.modules, "matplotlib.backends.backend_tkagg",
                        raising=False)
    assert spawn_target._patch_mpl_tk_resize() is False
    assert "matplotlib.backends.backend_tkagg" not in sys.modules


def test_map_binding_patches_mpl_lazily(monkeypatch):
    tk, handlers = _fake_tkinter(monkeypatch)
    monkeypatch.delenv(spawn_target.TK_OPT_ENV, raising=False)
    monkeypatch.delitem(sys.modules, "matplotlib.backends.backend_tkagg",
                        raising=False)

    spawn_target.optimize_tk_responsiveness()
    tk.Tk()
    assert {h[0] for h in handlers} == {"Tk", "Toplevel"}
    assert all(h[1] == "<Map>" and h[3] == "+" for h in handlers)

    # Matplotlib imported later; next <Map> event installs the debounce.
    _mod, canvas_cls, _calls = _fake_mpl_module(monkeypatch)
    assert not getattr(canvas_cls, "_pica_debounced_resize", False)
    handlers[0][2](types.SimpleNamespace(widget=object()))
    assert getattr(canvas_cls, "_pica_debounced_resize", False)


def test_debounced_resize_first_immediate_then_coalesced_and_deduped(
        monkeypatch):
    _fake_tkinter(monkeypatch)
    _mod, canvas_cls, calls = _fake_mpl_module(monkeypatch)
    assert spawn_target._patch_mpl_tk_resize() is True

    host = FakeTimerHost()
    canvas = canvas_cls(tkcanvas=host)

    # 1. Very first resize runs immediately (no delay on initial map).
    canvas.resize(_ev(800, 600))
    assert calls == [(800, 600)]
    assert host.after_calls == []

    # 2. Duplicate unchanged size is ignored.
    canvas.resize(_ev(800, 600))
    assert calls == [(800, 600)]
    assert host.after_calls == []

    # 3. 10 rapid resize events coalesce into 1 final call with latest size.
    for i in range(1, 11):
        canvas.resize(_ev(800 + i * 10, 600 + i * 5))
    assert calls == [(800, 600)]
    assert len(host.after_calls) == 10
    assert all(ms == spawn_target.MPL_RESIZE_DEBOUNCE_MS
               for ms, _ in host.after_calls)
    assert len(host.cancelled) == 9

    host.fire_all()
    assert calls == [(800, 600), (900, 650)]

    # 4. Duplicate of the newly applied size is ignored.
    canvas.resize(_ev(900, 650))
    assert calls == [(800, 600), (900, 650)]
    assert len(host._scheduled) == 0


def test_debounced_resize_cancels_stale_pending_when_returning_to_last_size(
        monkeypatch):
    _fake_tkinter(monkeypatch)
    _mod, canvas_cls, calls = _fake_mpl_module(monkeypatch)
    spawn_target._patch_mpl_tk_resize()

    host = FakeTimerHost()
    canvas = canvas_cls(tkcanvas=host)
    canvas.resize(_ev(640, 480))
    canvas.resize(_ev(700, 500))
    canvas.resize(_ev(640, 480))
    host.fire_all()
    assert calls == [(640, 480)]
    assert len(host.cancelled) == 1


def test_debounced_resize_ignores_duplicate_pending_size(monkeypatch):
    _fake_tkinter(monkeypatch)
    _mod, canvas_cls, calls = _fake_mpl_module(monkeypatch)
    spawn_target._patch_mpl_tk_resize()

    host = FakeTimerHost()
    canvas = canvas_cls(tkcanvas=host)
    canvas.resize(_ev(640, 480))
    canvas.resize(_ev(700, 500))
    canvas.resize(_ev(700, 500))
    assert len(host.after_calls) == 1
    host.fire_all()
    assert calls == [(640, 480), (700, 500)]


def test_debounced_resize_fallback_without_tkcanvas(monkeypatch):
    _fake_tkinter(monkeypatch)
    _mod, canvas_cls, calls = _fake_mpl_module(monkeypatch)
    spawn_target._patch_mpl_tk_resize()

    canvas = canvas_cls(tkcanvas=None)
    canvas.resize(_ev(500, 400))
    canvas.resize(_ev(600, 450))
    assert calls == [(500, 400), (600, 450)]


def test_debounced_resize_handles_destroyed_widget(monkeypatch):
    _fake_tkinter(monkeypatch)
    _mod, canvas_cls, calls = _fake_mpl_module(monkeypatch)
    spawn_target._patch_mpl_tk_resize()

    host = FakeTimerHost(fail_after=True)
    canvas = canvas_cls(tkcanvas=host)
    canvas.resize(_ev(500, 400))
    canvas.resize(_ev(600, 450))  # after() raises TclError -> swallowed
    assert calls == [(500, 400)]


# ------------------------------------------------------------------ wiring
def _source(*parts):
    with open(os.path.join(REPO, "pica", *parts), encoding="utf-8") as f:
        return f.read()


def test_runners_and_launchers_call_optimize_tk_responsiveness():
    for src in (_source("spawn_target.py"), _source("main.py")):
        body = src.split("def run_script_process", 1)[1].split("\ndef ", 1)[0]
        assert "optimize_tk_responsiveness()" in body
        assert "maximize_first_window_once()" in body
    assert _source("main.py").count("optimize_tk_responsiveness()") >= 2
    assert "optimize_tk_responsiveness()" in _source("main_v2.py")


# ------------------------------------------- auto-maximize launched modules
def test_maximize_window_zooms_resizable_and_skips_fixed(monkeypatch):
    class _FakeWin:
        def __init__(self, resizable=(True, True)):
            self._resizable = resizable
            self.states = []
            self.attrs = []

        def resizable(self):
            return self._resizable

        def state(self, s):
            self.states.append(s)

        def attributes(self, k, v):
            self.attrs.append((k, v))

    monkeypatch.setattr(spawn_target.sys, "platform", "win32")
    w = _FakeWin((True, True))
    spawn_target._maximize_window(w)
    assert w.states == ["zoomed"]

    fixed = _FakeWin((False, False))
    spawn_target._maximize_window(fixed)
    assert fixed.states == [] and fixed.attrs == []

    monkeypatch.setattr(spawn_target.sys, "platform", "linux")
    w_x11 = _FakeWin((True, True))
    spawn_target._maximize_window(w_x11)
    assert w_x11.attrs == [("-zoomed", True)]


def test_maximize_first_window_once_fires_once_and_respects_env(monkeypatch):
    fake_tk, handlers = _fake_tkinter(monkeypatch)
    monkeypatch.setenv(spawn_target.AUTO_MAXIMIZE_ENV, "1")
    spawn_target.maximize_first_window_once()
    assert not getattr(fake_tk.Tk, "_pica_auto_max", False)

    monkeypatch.delenv(spawn_target.AUTO_MAXIMIZE_ENV, raising=False)
    monkeypatch.setattr(spawn_target.sys, "platform", "win32")
    spawn_target.maximize_first_window_once()
    assert getattr(fake_tk.Tk, "_pica_auto_max", False)

    root = fake_tk.Tk()
    states = []
    root.resizable = lambda: (True, True)
    root.winfo_toplevel = lambda: root
    root.state = lambda s: states.append(s)
    root.after_idle = lambda fn, *a: fn(*a)

    map_cb = [cb for cls, seq, cb, _add in handlers
              if cls == "Tk" and seq == "<Map>"][0]
    ev = types.SimpleNamespace(widget=root)
    map_cb(ev)
    map_cb(ev)  # second Map must be ignored
    assert states == ["zoomed"]


def test_should_auto_maximize_skips_scanners_and_mini_utilities():
    for skip in (
        "pica/utils/GPIB_Instrument_Scanner_GUI.py",
        "pica/utils/GPIB_Scanner_32bit_GUI.py",
        "pica/utils/Quick_Calc_GUI.py",
        "pica/utils/Time_Utility_GUI.py",
        "pica/utils/Unit_Converter_GUI.py",
        "pica/utils/Ohms_Law_Calculator_GUI.py",
        "pica/utils/List_Maker_GUI.py",
        "pica/utils/SCPI_Console_GUI.py",
        "pica/utils/PICA_Console_GUI.py",
        "pica/utils/Diagnostics_Full_System_GUI.py",
        "pica/utils/Diagnostics_System_Info_GUI.py",
        "pica/cryocon/Diagnostics_CC34_GUI.py",
    ):
        assert spawn_target.should_auto_maximize(skip) is False, skip

    for keep in (
        "pica/keysight/PPMS_Dielectric_Master_Tscan_Fscan_E4980A_GUI.py",
        "pica/keysight/Field_Step_Freq_Scan_E4980A_GUI.py",
        "pica/lakeshore/T_Control_L350_L340_CCR_GUI.py",
        "pica/keithley/k2400/IV_K2400_GUI.py",
        "pica/utils/PlotterUtil_GUI.py",
    ):
        assert spawn_target.should_auto_maximize(keep) is True, keep


def test_main_v2_logo_prescaled_path_uses_splitext():
    src = _source("main_v2.py")
    assert ".replace('.jpeg'" not in src
    assert "os.path.splitext(self.LOGO_FILE)" in src


# ----------------------------------- global Matplotlib fast rcParams & draw_idle
def test_apply_mpl_fast_rcparams_lazy(monkeypatch):
    monkeypatch.delitem(sys.modules, "matplotlib", raising=False)
    assert spawn_target._apply_mpl_fast_rcparams() is False

    fake_mpl = types.ModuleType("matplotlib")
    fake_mpl.rcParams = {
        "path.simplify": False,
        "path.simplify_threshold": 0.111,
        "agg.path.chunksize": 0,
    }
    monkeypatch.setitem(sys.modules, "matplotlib", fake_mpl)
    assert spawn_target._apply_mpl_fast_rcparams() is True
    assert fake_mpl.rcParams["path.simplify"] is True
    # Must NOT raise simplify_threshold (would silently thin saved PDF/EPS)
    assert fake_mpl.rcParams["path.simplify_threshold"] == 0.111
    assert fake_mpl.rcParams["agg.path.chunksize"] == 10000


def test_patch_mpl_draw_idle_coalesces_bursts(monkeypatch):
    draws = []

    class _FakeCanvas:
        def __init__(self, tkcanvas):
            self._tkcanvas = tkcanvas
            self._idle_draw_id = None

        def draw(self):
            draws.append(1)

        def draw_idle(self):
            self.draw()

    class _FakeTkCanvas:
        def __init__(self):
            self.idle_cbs = []
            self.after_cbs = []
            self._tok = 0

        def after_idle(self, cb):
            self._tok += 1
            self.idle_cbs.append(cb)
            return f"idle_{self._tok}"

        def after(self, ms, cb):
            self._tok += 1
            self.after_cbs.append((ms, cb))
            return f"after_{self._tok}"

    fake_mod = types.ModuleType("matplotlib.backends.backend_tkagg")
    fake_mod.FigureCanvasTkAgg = _FakeCanvas
    monkeypatch.setitem(sys.modules, "matplotlib.backends.backend_tkagg",
                        fake_mod)
    assert spawn_target._patch_mpl_draw_idle() is True

    host = _FakeTkCanvas()
    c = _FakeCanvas(host)
    # First draw_idle schedules immediately via after_idle
    c.draw_idle()
    c.draw_idle()  # ignored while pending
    assert len(host.idle_cbs) == 1 and len(host.after_cbs) == 0
    host.idle_cbs.pop(0)()
    assert len(draws) == 1

    # Immediate follow-up within 33 ms coalesces via after(delay_ms)
    # and accepts optional *args, **kwargs just like FigureCanvasBase.draw_idle.
    c.draw_idle("extra_arg", foo=1)
    c.draw_idle()
    assert len(host.after_cbs) == 1
    ms, cb = host.after_cbs.pop(0)
    assert 1 <= ms <= spawn_target.MPL_DRAW_IDLE_MIN_MS
    cb()
    assert len(draws) == 2


def test_patch_mpl_draw_idle_adapts_spacing_to_slow_draws_and_caps(monkeypatch):
    import time as _time

    clock = [100.0]
    draw_cost = [0.15]  # 150 ms slow draw (> 33 ms floor)
    draws = []

    class _FakeCanvas:
        def __init__(self, tkcanvas):
            self._tkcanvas = tkcanvas
            self._idle_draw_id = None

        def draw(self):
            draws.append(1)
            clock[0] += draw_cost[0]

        def draw_idle(self):
            self.draw()

    class _FakeTkCanvas:
        def __init__(self):
            self.idle_cbs = []
            self.after_cbs = []
            self._tok = 0

        def after_idle(self, cb):
            self._tok += 1
            self.idle_cbs.append(cb)
            return f"idle_{self._tok}"

        def after(self, ms, cb):
            self._tok += 1
            self.after_cbs.append((ms, cb))
            return f"after_{self._tok}"

    fake_mod = types.ModuleType("matplotlib.backends.backend_tkagg")
    fake_mod.FigureCanvasTkAgg = _FakeCanvas
    monkeypatch.setitem(sys.modules, "matplotlib.backends.backend_tkagg",
                        fake_mod)
    monkeypatch.setattr(_time, "monotonic", lambda: clock[0])
    assert spawn_target._patch_mpl_draw_idle() is True

    host = _FakeTkCanvas()
    c = _FakeCanvas(host)

    # First draw runs via after_idle and takes 150 ms.
    c.draw_idle()
    assert len(host.idle_cbs) == 1
    host.idle_cbs.pop(0)()
    assert len(draws) == 1

    # Immediate follow-up right after completion must wait ~150 ms (not 0 ms).
    c.draw_idle()
    assert len(host.after_cbs) == 1
    ms, cb = host.after_cbs.pop(0)
    assert ms == 150

    # A very slow 2.0 s draw must cap spacing at MPL_DRAW_IDLE_MAX_MS.
    draw_cost[0] = 2.0
    cb()
    assert len(draws) == 2
    c.draw_idle()
    assert len(host.after_cbs) == 1
    ms2, _cb2 = host.after_cbs.pop(0)
    assert ms2 == spawn_target.MPL_DRAW_IDLE_MAX_MS

    # Non-Tcl exception during draw() still clears _idle_draw_id so later draws run.
    c._idle_draw_id = None
    c._pica_last_idle_draw = 0.0
    orig_draw = c.draw

    def _boom():
        raise ValueError("transient draw error")

    c.draw = _boom
    c.draw_idle()
    try:
        host.idle_cbs.pop(0)()
        assert False, "expected ValueError"
    except ValueError:
        pass
    assert c._idle_draw_id is None
    c.draw = orig_draw
    clock[0] += 1.0
    c.draw_idle()
    assert len(host.idle_cbs) == 1
    host.idle_cbs.pop(0)()
    assert len(draws) == 3


# ------------------------------------ batched tk.Text console flush (zero-loss)
def _fake_tk_with_text_and_canvas(monkeypatch):
    """Fake tkinter with Misc, Canvas, Frame, Text, PanedWindow, Tk."""
    class Misc:
        def __init__(self, master=None):
            self.master = master
            self._bindings = []
            self._next_id = 1
            self._timers = {}
            self._idle = {}
            self.after_calls = []
            self.after_idle_calls = []
            self.cancelled = []

        def bind(self, sequence=None, func=None, add=None):
            if func is None:
                return list(self._bindings)
            self._bindings.append((sequence, func, add))
            return f"bind#{len(self._bindings)}"

        def after(self, ms, func):
            tok = f"after#{self._next_id}"
            self._next_id += 1
            self.after_calls.append((ms, tok))
            self._timers[tok] = func
            return tok

        def after_idle(self, func):
            tok = f"idle#{self._next_id}"
            self._next_id += 1
            self.after_idle_calls.append(tok)
            self._idle[tok] = func
            return tok

        def after_cancel(self, tok):
            self.cancelled.append(tok)
            self._timers.pop(tok, None)
            self._idle.pop(tok, None)

        def fire_timers(self):
            items = list(self._timers.items())
            self._timers.clear()
            for _tok, fn in items:
                fn()

        def fire_idle(self):
            items = list(self._idle.items())
            self._idle.clear()
            for _tok, fn in items:
                fn()

    class Tk(Misc):
        def bind_class(self, cls, seq, func, add=None):
            pass

    class PanedWindow(Misc):
        def __init__(self, *args, **kwargs):
            super().__init__()
            self.kwargs = dict(kwargs)

    class Canvas(Misc):
        pass

    class Frame(Misc):
        pass

    class Text(Misc):
        def __init__(self, master=None):
            super().__init__(master)
            self._state = "normal"
            self._content = ""
            self._yview = (0.0, 1.0)
            self._mapped = True
            self.raw_inserts = []
            self.raw_sees = []
            self.destroyed = False

        def cget(self, key):
            if key == "state":
                return self._state
            raise KeyError(key)

        def configure(self, **kwargs):
            if "state" in kwargs:
                self._state = kwargs["state"]

        config = configure

        def winfo_ismapped(self):
            return self._mapped

        def yview(self):
            return self._yview

        def insert(self, index, chars, *args):
            if self._state == "disabled":
                return
            self.raw_inserts.append((index, chars, args))
            if not args:
                added = str(chars)
            elif len(args) == 1:
                added = str(chars)
            else:
                added = str(chars) + "".join(
                    str(args[i]) for i in range(1, len(args), 2))
            if str(index).lower() == "end":
                self._content += added
            else:
                self._content = added + self._content

        def see(self, index):
            self.raw_sees.append(index)

        def get(self, *_args):
            return self._content

        def delete(self, *_args):
            self._content = ""

        def index(self, idx):
            return str(idx)

        def destroy(self):
            self.destroyed = True

    mod = types.ModuleType("tkinter")
    mod.Misc = Misc
    mod.Tk = Tk
    mod.PanedWindow = PanedWindow
    mod.Canvas = Canvas
    mod.Frame = Frame
    mod.Text = Text
    mod.TclError = FakeTclError
    monkeypatch.setitem(sys.modules, "tkinter", mod)
    return mod


def test_text_batched_flush_coalesces_burst_and_keeps_100_percent_lines(
        monkeypatch):
    tk = _fake_tk_with_text_and_canvas(monkeypatch)
    monkeypatch.delenv(spawn_target.TK_OPT_ENV, raising=False)
    monkeypatch.delitem(sys.modules, "matplotlib.backends.backend_tkagg",
                        raising=False)
    spawn_target.optimize_tk_responsiveness()

    t = tk.Text()
    t._yview = (0.5, 1.0)  # at bottom

    # Simulate 100 classic console log() calls with state toggling
    for i in range(100):
        t.config(state="normal")
        t.insert("end", f"line {i}\n")
        t.see("end")
        t.config(state="disabled")

    # Nothing hit raw Tcl yet; only 1 after_idle callback was scheduled.
    assert t.raw_inserts == []
    assert t.raw_sees == []
    assert len(t.after_idle_calls) == 1
    assert t.cget("state") == "disabled"

    # Idle flush runs ONCE, inserts ALL 100 lines, calls see('end') ONCE,
    # and restores disabled state.
    t.fire_idle()
    assert len(t.raw_inserts) == 1
    assert t.raw_sees == ["end"]
    assert t.cget("state") == "disabled"
    expected = "".join(f"line {i}\n" for i in range(100))
    assert t.get("1.0", "end") == expected
    assert len(t.get("1.0", "end").splitlines()) == 100


def test_text_smart_see_does_not_yank_scrolled_up_user(monkeypatch):
    tk = _fake_tk_with_text_and_canvas(monkeypatch)
    monkeypatch.delenv(spawn_target.TK_OPT_ENV, raising=False)
    spawn_target.optimize_tk_responsiveness()

    t = tk.Text()
    t._yview = (0.15, 0.65)  # user scrolled up to read earlier output

    for i in range(10):
        t.config(state="normal")
        t.insert("end", f"msg {i}\n")
        t.see("end")
        t.config(state="disabled")

    t.fire_idle()
    # All 10 lines MUST be inserted (zero loss), but see('end') NOT called!
    assert len(t.raw_inserts) == 1
    assert t.raw_sees == []
    assert len(t.get("1.0", "end").splitlines()) == 10

    # Explicit see('end') with no pending batch still works immediately.
    t.see("end")
    assert t.raw_sees == ["end"]


def test_text_batched_flush_preserves_mixed_tags_and_synchronous_reads(
        monkeypatch):
    tk = _fake_tk_with_text_and_canvas(monkeypatch)
    monkeypatch.delenv(spawn_target.TK_OPT_ENV, raising=False)
    spawn_target.optimize_tk_responsiveness()

    t = tk.Text()
    t.insert("end", "a\n", "info")
    t.insert("end", "b\n", "info")
    t.insert("end", "c\n", ("err", "bold"))
    t.insert("end", "d\n", ())
    t.insert("end", "e\n")

    # Synchronous get() flushes immediately and cancels the idle callback.
    content = t.get("1.0", "end")
    assert content == "a\nb\nc\nd\ne\n"
    assert len(t.raw_inserts) == 1
    assert t.raw_inserts[0] == (
        "end", "a\nb\n", ("info", "c\n", ("err", "bold"), "d\ne\n", ""))
    assert len(t.cancelled) == 1

    # Disabled widget ignores insert() just like native Tk.
    t.config(state="disabled")
    t.insert("end", "ignored\n")
    t.fire_idle()
    assert t.get("1.0", "end") == "a\nb\nc\nd\ne\n"

    # Non-end insert flushes pending end-inserts first, then runs in order.
    t.config(state="normal")
    t.insert("end", "tail\n")
    t.insert("1.0", "head\n")
    assert t.get("1.0", "end") == "head\na\nb\nc\nd\ne\ntail\n"


def test_text_destroy_cancels_pending_flush(monkeypatch):
    tk = _fake_tk_with_text_and_canvas(monkeypatch)
    monkeypatch.delenv(spawn_target.TK_OPT_ENV, raising=False)
    spawn_target.optimize_tk_responsiveness()

    t = tk.Text()
    t.insert("end", "pending\n")
    t.destroy()
    assert t.destroyed is True
    assert len(t.cancelled) == 1
    t.fire_idle()
    assert t.raw_inserts == []


# ----------------------- debounced scrollable Canvas inner-frame <Configure>
def test_canvas_child_configure_debounces_and_runs_first_immediately(
        monkeypatch):
    tk = _fake_tk_with_text_and_canvas(monkeypatch)
    monkeypatch.delenv(spawn_target.TK_OPT_ENV, raising=False)
    spawn_target.optimize_tk_responsiveness()

    canvas = tk.Canvas()
    inner = tk.Frame(master=canvas)
    seen = []
    inner.bind("<Configure>", lambda e: seen.append((e.width, e.height)))

    cb = inner._bindings[0][1]
    # 1. First Configure runs immediately.
    cb(_ev(320, 800))
    assert seen == [(320, 800)]
    assert inner.after_calls == []

    # 2. Duplicate unchanged size is ignored.
    cb(_ev(320, 800))
    assert seen == [(320, 800)]
    assert inner.after_calls == []

    # 3. 10 rapid Configure events within the 40 ms window coalesce to 1 call.
    for i in range(1, 11):
        cb(_ev(320 + i, 800 + i * 2))
    assert seen == [(320, 800)]
    assert len(inner.after_calls) == 10
    assert all(1 <= ms <= spawn_target.CANVAS_SCROLLREGION_DEBOUNCE_MS
               for ms, _ in inner.after_calls)
    assert len(inner.cancelled) == 9

    inner.fire_timers()
    assert seen == [(320, 800), (330, 820)]

    # 4. Returning to last applied size cancels pending timer.
    cb(_ev(350, 850))
    cb(_ev(330, 820))
    inner.fire_timers()
    assert seen == [(320, 800), (330, 820)]

    # 5. Replacing a <Configure> binding cancels pending timer from old one.
    cb(_ev(360, 860))
    seen2 = []
    inner.bind("<Configure>", lambda e: seen2.append((e.width, e.height)))
    inner.fire_timers()
    assert seen == [(320, 800), (330, 820)]
    assert seen2 == []

    # 6. Leading-edge: after >= 40 ms quiet interval (e.g. Quick_Calc Enter),
    # next Configure runs immediately so after_idle(yview_moveto(1.0)) works.
    import time
    time.sleep((spawn_target.CANVAS_SCROLLREGION_DEBOUNCE_MS + 10) / 1000.0)
    cb2 = inner._bindings[-1][1]
    cb2(_ev(360, 900))
    assert seen2 == [(360, 900)]
    assert inner._timers == {}


def test_canvas_configure_only_wraps_canvas_children(monkeypatch):
    tk = _fake_tk_with_text_and_canvas(monkeypatch)
    monkeypatch.delenv(spawn_target.TK_OPT_ENV, raising=False)
    spawn_target.optimize_tk_responsiveness()

    root = tk.Tk()
    canvas = tk.Canvas(master=root)
    outer_frame = tk.Frame(master=root)

    canvas_seen = []
    outer_seen = []
    canvas.bind("<Configure>", lambda e: canvas_seen.append(e.width))
    outer_frame.bind("<Configure>", lambda e: outer_seen.append(e.width))

    for w in (100, 120, 140):
        canvas._bindings[0][1](_ev(w, 200))
        outer_frame._bindings[0][1](_ev(w, 200))

    # Neither Canvas itself nor non-Canvas children are debounced.
    assert canvas_seen == [100, 120, 140]
    assert outer_seen == [100, 120, 140]
    assert canvas.after_calls == []
    assert outer_frame.after_calls == []


def test_real_tk_text_batching_and_canvas_debounce():
    """End-to-end verification against real CPython Tkinter Text/Canvas."""
    code = r"""
import tkinter as tk
from tkinter import scrolledtext, ttk
from pica import spawn_target

spawn_target.optimize_tk_responsiveness()
root = tk.Tk()
root.geometry("420x260+3000+3000")

# 1. Real ScrolledText: 300 lines with mixed tags + disabled state + smart see
st = scrolledtext.ScrolledText(root, width=40, height=8)
st.pack(fill="both", expand=True)
st.tag_configure("warn", foreground="red")
root.update()

for i in range(300):
    st.config(state="normal")
    if i % 50 == 0:
        st.insert(tk.END, f"WARN {i}\n", "warn")
    else:
        st.insert(tk.END, f"line {i}\n")
    st.see(tk.END)
    st.config(state="disabled")

root.update()
assert str(st.cget("state")) == "disabled"
lines = st.get("1.0", "end-1c").splitlines()
assert len(lines) == 300, f"expected 300 lines, got {len(lines)}"
assert lines[0] == "WARN 0" and lines[-1] == "line 299"
assert len(st.tag_ranges("warn")) == 12  # 6 tagged lines * 2 endpoints
assert st.yview()[1] >= 0.999

# Scroll up to top, log 20 more lines: viewport must NOT snap back down!
st.yview_moveto(0.0)
root.update()
top_before = st.yview()[0]
assert top_before < 0.05

for i in range(300, 320):
    st.config(state="normal")
    st.insert(tk.END, f"extra {i}\n")
    st.see(tk.END)
    st.config(state="disabled")

root.update()
lines2 = st.get("1.0", "end-1c").splitlines()
assert len(lines2) == 320, f"expected 320 lines, got {len(lines2)}"
assert st.yview()[0] < 0.05, f"viewport snapped down: {st.yview()}"

# 2. Real Canvas + inner ttk.Frame <Configure> scrollregion update + Quick_Calc
# pattern: adding rows after >= 40 ms quiet interval + after_idle(yview_moveto(1.0))
import time
c = tk.Canvas(root, width=200, height=100)
inner = ttk.Frame(c)
hits = []
inner.bind("<Configure>", lambda e: (hits.append((e.width, e.height)),
                                     c.configure(scrollregion=c.bbox("all"))))
c.create_window((0, 0), window=inner, anchor="nw")
for i in range(10):
    ttk.Label(inner, text=f"Item {i}").pack()
c.pack()
root.update()
assert len(hits) >= 1
sr = c.cget("scrollregion")
assert sr and len(str(sr).split()) == 4

# Add 10 new rows spaced > 45 ms apart with after_idle(yview_moveto(1.0));
# every single addition must scroll all the way to the new bottom (yview[1]==1.0).
for j in range(10):
    time.sleep(0.05)
    ttk.Label(inner, text=f"Extra {j}").pack()
    root.after_idle(lambda: c.yview_moveto(1.0))
    root.update()
    assert c.yview()[1] >= 0.999, f"row {j} hidden: yview={c.yview()}"

root.destroy()
print("REAL_TK_OK")
"""
    res = subprocess.run([sys.executable, "-c", code], cwd=REPO,
                         capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, res.stderr or res.stdout
    assert "REAL_TK_OK" in res.stdout


# ----------------------------------------- PyPI / ZIP / Portable logo packaging
def test_packaged_logos_consistent_across_manifest_gitattributes_and_spec():
    logo_dir = os.path.join(REPO, "pica", "assets", "LOGO")
    expected_runtime = {
        "UGC_DAE_CSR_NBG.png",
        "UGC_DAE_CSR_NBG_140.png",
        "UGC_DAE_CSR_NBG_110.png",
        "UGC_DAE_CSR_NBG_104.png",
        "UGC_DAE_CSR_NBG_64.png",
        "PICA_LOGO_ICON.ico",
    }
    for name in expected_runtime:
        assert os.path.isfile(os.path.join(logo_dir, name)), name

    manifest = open(os.path.join(REPO, "MANIFEST.in"), encoding="utf-8").read()
    gitattrs = open(os.path.join(REPO, ".gitattributes"),
                    encoding="utf-8").read()
    spec = open(os.path.join(REPO, "PICA_Utils_Portable.spec"),
                encoding="utf-8").read()

    assert "recursive-include pica/assets *" in manifest
    for name in expected_runtime:
        assert f"exclude pica/assets/LOGO/{name}" not in manifest
        assert f"/pica/assets/LOGO/{name} export-ignore" not in gitattrs
    assert "UGC_DAE_CSR_NBG_Full_Size.png" in manifest
    assert "UGC_DAE_CSR_NBG_Full_Size.png" in gitattrs
    assert "UGC_DAE_CSR_New_Original.png" in manifest
    assert "UGC_DAE_CSR_New_Original.png" in gitattrs
    assert "icon='pica/assets/LOGO/PICA_LOGO_ICON.ico'" in spec
    for name in expected_runtime:
        assert f"('pica/assets/LOGO/{name}', 'pica/assets/LOGO')" in spec
    assert "UGC_DAE_CSR_NBG_Full_Size.png" not in spec
    assert "UGC_DAE_CSR_New_Original.png" not in spec
