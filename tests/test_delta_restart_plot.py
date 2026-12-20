# tests/test_delta_restart_plot.py
"""Issue #53 item H: Delta Mode passive -- the live plot stopped updating
when Start was pressed a second time without closing the window.

Each test runs Start -> run 1 -> Stop -> worker exits -> Start -> run 2 on
the REAL start/stop/queue-pump/plot-refresh code of one module, and checks
that run 2's points reach the plotted lines.

No Tk window: a bare instance (Class.__new__) gets a fake root whose
after() only records callbacks (pump() runs them), a real Agg canvas, and
a fake Thread that records the worker instead of starting it. The run-1
worker's exit is then played exactly as the real thread does it after
Stop: its loop sees is_running False and it leaves its end-of-run marker
on the queue -- the marker that, before the fix, sat in the queue and made
the second run's queue pump return without ever rescheduling itself.
"""
import importlib
import queue
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from matplotlib.figure import Figure
from matplotlib.backends.backend_agg import FigureCanvasAgg

PKG = "pica.keithley.delta_mode."


class _FakeRoot:
    def __init__(self):
        self.pending = []

    def after(self, _ms, fn=None, *args):
        self.pending.append((fn, args))
        return f"after#{len(self.pending)}"

    def after_cancel(self, _after_id):
        pass

    def destroy(self):
        pass

    def pump(self, rounds=6):
        for _ in range(rounds):
            todo, self.pending = self.pending, []
            for fn, args in todo:
                fn(*args)


class _FakeThread:
    made = []

    def __init__(self, target=None, args=(), kwargs=None, daemon=None):
        self.target, self.args, self.kwargs = target, args, kwargs or {}
        _FakeThread.made.append(self)

    def start(self):
        pass

    def is_alive(self):
        return False

    def run_exit_path(self):
        """The real worker after Stop: loop condition is False at once."""
        self.target(*self.args, **self.kwargs)


def _entry(value):
    return SimpleNamespace(get=lambda: value)


def _bare_gui(modname, tmp_path, monkeypatch):
    mod = importlib.import_module(PKG + modname)
    cls = mod.MeasurementAppGUI
    monkeypatch.setattr(mod, "messagebox", MagicMock())
    monkeypatch.setattr(mod.threading, "Thread", _FakeThread)
    _FakeThread.made = []

    gui = cls.__new__(cls)
    gui.root = _FakeRoot()
    gui.log = MagicMock()
    gui.entries = {"Sample Name": _entry("S1"),
                   "Apply Current": _entry("1e-6"),
                   "Compliance Voltage": _entry("10")}
    gui.keithley_cb = _entry("GPIB0::13::INSTR")
    gui.lakeshore_cb = _entry("GPIB0::12::INSTR")
    gui.file_location_path = str(tmp_path)
    gui.backend = MagicMock()
    gui.start_button = MagicMock()
    gui.stop_button = MagicMock()
    fig = Figure()
    gui.figure = fig
    gui.ax_main = fig.add_subplot(211)
    gui.ax_sub1 = fig.add_subplot(223)
    gui.ax_sub2 = fig.add_subplot(224)
    gui.line_main, = gui.ax_main.plot([], [])
    gui.line_sub1, = gui.ax_sub1.plot([], [])
    gui.line_sub2, = gui.ax_sub2.plot([], [])
    gui.canvas = FigureCanvasAgg(fig)
    gui.data_storage = {'time': [], 'temperature': [],
                        'voltage': [], 'resistance': []}
    gui.data_queue = queue.Queue()
    gui.is_running = False
    gui._plot_dirty = False
    gui.measurement_thread = None
    return mod, gui


def _point(modname, res, volt, temp, elapsed):
    if "L340" in modname:      # the L340 worker also queues RDGST status
        return (res, volt, temp, 0, elapsed)
    return (res, volt, temp, elapsed)


def _run(gui, modname, temps):
    """Feed one run's points the way its worker does, then pump the GUI."""
    for i, t in enumerate(temps):
        gui.data_queue.put(_point(modname, 100.0 + t, 1e-4 * t, t, float(i)))
    gui.root.pump()


def _start_finish_start(modname, gui):
    gui.start_measurement()
    assert gui.is_running
    _run(gui, modname, [300.0, 299.0, 298.0])
    assert list(gui.line_main.get_xdata()) == [300.0, 299.0, 298.0]

    gui.stop_measurement()
    gui.root.pump()
    assert not gui.is_running
    run1_worker = _FakeThread.made[-1]
    run1_worker.run_exit_path()        # leaves its end-of-run marker
    gui.root.pump()

    gui.start_measurement()            # Start again, same window
    assert gui.is_running
    assert list(gui.line_main.get_xdata()) == []   # plot reset on Start
    run2 = [10.0, 11.0, 12.0, 13.0]
    _run(gui, modname, run2)
    return run2


@pytest.mark.parametrize("modname", [
    "Delta_RT_K6221_K2182_L350_Sensing_GUI",
    "Delta_RT_K6221_K2182_L340_Sensing_GUI",
])
def test_second_start_points_reach_the_plot(modname, tmp_path, monkeypatch):
    mod, gui = _bare_gui(modname, tmp_path, monkeypatch)
    if "L340" in modname:
        gui.sensor_var = _entry("A")
        gui.heater_off_var = _entry(True)
        gui.sensor_cb = MagicMock()
        gui.heater_off_cb = MagicMock()
        gui.backend.lakeshore_idn = "LSCI,MODEL340,0,0"

    run2 = _start_finish_start(modname, gui)

    assert gui.data_storage['temperature'] == run2
    assert list(gui.line_main.get_xdata()) == run2
    assert list(gui.line_sub2.get_ydata()) == run2
    lo, hi = gui.ax_main.get_xlim()
    assert lo <= min(run2) and max(run2) <= hi
    # The pump is still alive for later points of run 2.
    gui.data_queue.put(_point(modname, 1.0, 1e-6, 14.0, 9.0))
    gui.root.pump()
    assert gui.line_main.get_xdata()[-1] == 14.0


def test_second_start_ignores_a_late_run1_worker(tmp_path, monkeypatch):
    """Start pressed again while run 1's worker was still in its 1 s
    sleep: that worker must exit instead of feeding run 2 (it would also
    share the instruments with run 2's worker)."""
    modname = "Delta_RT_K6221_K2182_L350_Sensing_GUI"
    mod, gui = _bare_gui(modname, tmp_path, monkeypatch)
    gui.start_measurement()
    gui.stop_measurement()
    gui.root.pump()
    run1_worker = _FakeThread.made[-1]
    gui.start_measurement()            # before run 1's worker woke up
    gui.backend.get_measurement.return_value = (1.0, 2.0, 3.0)

    class _Bail(BaseException):
        pass

    def _no_sleep(_s):                 # bound the loop if the bug is back
        raise _Bail
    monkeypatch.setattr(mod.time, "sleep", _no_sleep)
    try:
        run1_worker.run_exit_path()    # wakes with is_running True again
    except _Bail:
        pass
    gui.backend.get_measurement.assert_not_called()
    _run(gui, modname, [50.0])
    assert list(gui.line_main.get_xdata()) == [50.0]


def test_cc34_sibling_second_start_points_reach_the_plot(tmp_path,
                                                         monkeypatch):
    """The CC34 edition already drained the queue on Start (v8.2); keep it
    covered by the same Start -> finish -> Start scenario."""
    modname = "Delta_RT_K6221_K2182_CC34_Sensing_GUI"
    mod, gui = _bare_gui(modname, tmp_path, monkeypatch)
    gui.cryocon_cb = _entry("GPIB0::12::INSTR")
    gui.stop_event = threading.Event()
    gui._stopping = False
    gui._close_after_stop = False
    gui._pending_rows = []
    gui._write_error_logged = False
    gui._clear_banner = MagicMock()
    gui._show_banner = MagicMock()
    gui._set_keep_awake = MagicMock()
    gui._alert = MagicMock()
    gui._flush_pending_rows = MagicMock()
    gui._handle_runtime_error = MagicMock()

    run2 = _start_finish_start(modname, gui)

    assert gui.data_storage['temperature'] == run2
    assert list(gui.line_main.get_xdata()) == run2
