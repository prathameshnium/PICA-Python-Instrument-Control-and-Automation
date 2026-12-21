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
    tk, _ = _fake_tkinter(monkeypatch)
    _mod, canvas_cls, _calls = _fake_mpl_module(monkeypatch)
    orig_tk_init = tk.Tk.__init__
    orig_paned_init = tk.PanedWindow.__init__
    orig_resize = canvas_cls.resize

    monkeypatch.setenv(spawn_target.TK_OPT_ENV, "1")
    assert not spawn_target.tk_opt_enabled()
    spawn_target.optimize_tk_responsiveness()

    assert tk.Tk.__init__ is orig_tk_init
    assert tk.PanedWindow.__init__ is orig_paned_init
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
    assert fake_mpl.rcParams["path.simplify_threshold"] == 1.0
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
    c.draw_idle()
    c.draw_idle()
    assert len(host.after_cbs) == 1
    ms, cb = host.after_cbs.pop(0)
    assert 1 <= ms <= spawn_target.MPL_DRAW_IDLE_MIN_MS
    cb()
    assert len(draws) == 2
