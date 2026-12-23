"""Tests for Delta_vs_Time_K6221_K2182_GUI.py (issue #53 item V).

No hardware and no Tk root: the module is loaded as a private copy, its
`time` is a virtual clock, the measurement worker runs in the test thread
against fake VISA sessions, and GUI methods run on bare instances
(Class.__new__) with a real Agg canvas and fake labels.

Runnable as plain Python as well as under pytest.
"""

import contextlib
import csv
import importlib.util
import math
import os
import queue
import shutil
import sys
import tempfile
import threading
from unittest.mock import MagicMock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import matplotlib  # noqa: E402
matplotlib.use("Agg")
from matplotlib.backends.backend_agg import FigureCanvasAgg  # noqa: E402
from matplotlib.figure import Figure  # noqa: E402

MODULE_PATH = os.path.join(REPO_ROOT, "pica", "keithley", "delta_mode",
                           "Delta_vs_Time_K6221_K2182_GUI.py")


def _load():
    name = "delta_vs_time_under_test"
    spec = importlib.util.spec_from_file_location(name, MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


MOD = _load()
GUI = MOD.DeltaVsTimeGUI

K_ADDR = "GPIB0::13::INSTR"
L_ADDR = "GPIB0::12::INSTR"
K_IDN = "KEITHLEY INSTRUMENTS INC.,MODEL 6221,4101234,D03"
L_IDN = "LSCI,MODEL350,LSA12345,1.0"


# ----------------------------------------------------------------- fakes --
class VirtualClock:
    """Stands in for the module's `time`: sleep() advances the clock."""

    def __init__(self):
        self.now = 1000.0

    def time(self):
        return self.now

    def monotonic(self):
        return self.now

    def sleep(self, s):
        self.now += s


class Fake6221:
    def __init__(self, idn=K_IDN, voltages=None, stop_after=None, stop_event=None):
        self.idn = idn
        self.voltages = list(voltages or [])
        self.stop_after = stop_after
        self.stop_event = stop_event
        self.log = []          # ("w"|"q", command) in order
        self.reads = 0
        self.armed = "0"
        self.clears = 0
        self.closed = False
        self.timeout = None

    def clear(self):
        self.clears += 1

    def write(self, cmd):
        self.log.append(("w", cmd))
        if cmd == "SOUR:DELT:ARM":
            self.armed = "1"
        elif cmd == "SOUR:SWE:ABOR":
            self.armed = "0"

    def query(self, cmd):
        self.log.append(("q", cmd))
        if cmd == "*IDN?":
            return self.idn
        if cmd == "SOUR:DELT:NVPR?":
            return "1"
        if cmd == "SOUR:DELT:ARM?":
            return self.armed
        if cmd == "SENSe:DATA:FRESh?":
            self.reads += 1
            if self.stop_after is not None and self.reads >= self.stop_after:
                self.stop_event.set()
            v = self.voltages.pop(0) if self.voltages else 1.0e-3
            if isinstance(v, Exception):
                raise v
            return f"{v:+.6E},+0.000000E+00"
        return "0"

    def close(self):
        self.closed = True

    @property
    def writes(self):
        return [c for k, c in self.log if k == "w"]


class FakeLS350:
    def __init__(self, idn=L_IDN, temps=None):
        self.idn = idn
        self.temps = list(temps or [])
        self.log = []
        self.closed = False

    def write(self, cmd):
        self.log.append(("w", cmd))

    def query(self, cmd):
        self.log.append(("q", cmd))
        if cmd == "*IDN?":
            return self.idn
        if cmd.startswith("KRDG?"):
            t = self.temps.pop(0) if self.temps else 300.0
            if isinstance(t, Exception):
                raise t
            return f"+{t:.4f}"
        raise IOError("VI_ERROR_TMO")

    def close(self):
        self.closed = True


class FakeRM:
    def __init__(self, sessions):
        self.sessions = sessions
        self.opened = []

    def open_resource(self, addr, **_kw):
        self.opened.append(addr)
        if addr not in self.sessions:
            raise IOError("VI_ERROR_RSRC_NFOUND")
        return self.sessions[addr]

    def list_resources(self):
        return tuple(self.sessions)


class FakeLabel:
    def __init__(self):
        self.text = None
        self.kw = {}

    def config(self, **kw):
        self.kw.update(kw)
        if "text" in kw:
            self.text = kw["text"]

    configure = config


class FakeVar:
    def __init__(self, v):
        self.v = v

    def get(self):
        return self.v

    def set(self, v):
        self.v = v


class FakeEntry:
    def __init__(self, v):
        self.v = v

    def get(self):
        return self.v


class FakeRoot:
    def __init__(self):
        self.pending = []
        self.cancelled = []

    def after(self, _ms, fn=None, *args):
        self.pending.append((fn, args))
        return f"after#{len(self.pending)}"

    def after_cancel(self, aid):
        self.cancelled.append(aid)

    def destroy(self):
        pass

    def bell(self):
        pass


@contextlib.contextmanager
def patched(obj, **attrs):
    old = {k: getattr(obj, k) for k in attrs}
    for k, v in attrs.items():
        setattr(obj, k, v)
    try:
        yield
    finally:
        for k, v in old.items():
            setattr(obj, k, v)


@contextlib.contextmanager
def virtual_time():
    clock = VirtualClock()
    with patched(MOD, time=clock):
        yield clock


def _worker_gui(rm):
    gui = GUI.__new__(GUI)
    gui.worker_done = threading.Event()
    gui._open_rm = lambda: rm
    return gui


def _cfg(tmpdir, **over):
    cfg = {
        'sample': "Sample_A", 'current': 1e-6, 'compliance': 10.0, 'delay': 1.0,
        'duration_s': None, 'window': 5, 'k_visa': K_ADDR, 'ls350_visa': "",
        'input': "A", 'filepath': os.path.join(tmpdir, "Sample_A_Delta_vs_Time.csv"),
        'out_dir': tmpdir,
    }
    cfg.update(over)
    return cfg


def _drain(q):
    out = []
    while True:
        try:
            out.append(q.get_nowait())
        except queue.Empty:
            return out


def _run(cfg, sessions, stop_event):
    rm = FakeRM(sessions)
    gui = _worker_gui(rm)
    q = queue.Queue()
    with virtual_time():
        gui._run_worker(cfg, q, stop_event)
    assert gui.worker_done.is_set()
    msgs = _drain(q)
    assert msgs[-1] == ("done", None)
    return msgs, rm


def _read_csv(path):
    with open(path, encoding="utf-8") as f:
        return list(csv.reader(f))


@contextlib.contextmanager
def tmpdir():
    d = tempfile.mkdtemp(prefix="pica_dvt_")
    try:
        yield d
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ------------------------------------------------------------ pure logic --
def test_running_average_trailing_window():
    ra = MOD.RunningAverage(3)
    assert [ra.add(v) for v in (1.0, 2.0, 3.0, 4.0)] == [1.0, 1.5, 2.0, 3.0]


def test_running_average_skips_nan_but_keeps_slot():
    ra = MOD.RunningAverage(2)
    assert math.isnan(ra.add(math.nan))
    assert ra.add(4.0) == 4.0
    assert ra.add(6.0) == 5.0       # the NaN has left the window


def test_running_average_series_matches_incremental():
    vals = [1.0, math.nan, 3.0, 5.0, 7.0]
    ra = MOD.RunningAverage(2)
    assert MOD.running_average(vals, 2)[1:] == [ra.add(v) for v in vals][1:]


def test_parse_window_and_duration():
    assert MOD.parse_window("10") == 10
    for bad in ("0", "-2", "abc"):
        try:
            MOD.parse_window(bad)
        except ValueError:
            pass
        else:
            raise AssertionError(bad)
    assert MOD.parse_duration_min("  ") is None
    assert MOD.parse_duration_min("2.5") == 2.5
    for bad in ("0", "-1", "nan"):
        try:
            MOD.parse_duration_min(bad)
        except ValueError:
            pass
        else:
            raise AssertionError(bad)


def test_keithley_idn_and_param_validation():
    MOD.validate_keithley_idn(K_IDN)
    for bad in (L_IDN, "", None):
        try:
            MOD.validate_keithley_idn(bad)
        except RuntimeError:
            pass
        else:
            raise AssertionError(bad)
    MOD.validate_delta_params(1e-6, 10)
    for cur, comp in ((0, 10), (0.2, 10), (1e-6, 200), (1e-6, 0.01)):
        try:
            MOD.validate_delta_params(cur, comp)
        except ValueError:
            pass
        else:
            raise AssertionError((cur, comp))


def test_compliance_uses_the_documented_command_before_arming():
    src = open(MODULE_PATH, encoding="utf-8").read()
    assert "keithley.write(f\"SOUR:DELT:PROT" not in src
    i = src.index('keithley.write(f"SOUR:CURR:COMP')
    assert i < src.index('SOUR:DELT:ARM")', i)


def test_version_header_marks_experimental():
    doc = MOD.__doc__
    assert "Version: 1.0 (20 Dec 2026)" in doc
    assert "EXPERIMENTAL" in doc


# ----------------------------------------------------------------- worker --
def test_worker_happy_path_commands_csv_and_shutdown():
    with tmpdir() as d:
        stop = threading.Event()
        k = Fake6221(voltages=[1e-3, 2e-3, 3e-3], stop_after=3, stop_event=stop)
        fsyncs = []
        real_fsync = os.fsync
        with patched(MOD.os, fsync=lambda fd: (fsyncs.append(fd), real_fsync(fd))):
            msgs, rm = _run(_cfg(d), {K_ADDR: k}, stop)

        # *IDN? is the very first exchange; nothing is written before it.
        assert k.log[0] == ("q", "*IDN?")
        w = k.writes
        # Pre-flight: end any Delta run left on the 6221, check, then reset.
        assert w[:3] == ["SOUR:SWE:ABOR", "SOUR:CLE:IMM", "*rst; status:preset; *cls"]
        assert "SOUR:DELT:HIGH 1e-06" in w
        assert "SOUR:CURR:COMP 10.0" in w
        assert w.index("SOUR:DELT:ARM") < w.index("INIT:IMM")
        assert w[-2:] == ["SOUR:SWE:ABOR", "SOUR:CLE:IMM"]
        assert k.closed
        assert rm.opened == [K_ADDR]   # LS350 off: never opened

        points = [p for kind, p in msgs if kind == "point"]
        assert [round(p['res'], 6) for p in points] == [1000.0, 2000.0, 3000.0]
        assert all(math.isnan(p['temp']) for p in points)
        assert not [m for m in msgs if m[0] == "error"]

        rows = _read_csv(_cfg(d)['filepath'])
        assert rows[0][0].startswith("# Sample: Sample_A | Delta vs time | I=1.0000e-06 A")
        assert "Duration=until Stop" in rows[0][0]
        assert rows[1][0].startswith("# K6221: " + K_IDN + " | LS350: not used")
        assert rows[2] == MOD.DATA_COLUMNS
        data = rows[3:]
        assert len(data) == 3
        assert data[0][2] == "1.000000e-03" and data[0][3] == "1.000000e+03"
        assert data[0][4] == "1.0000e-06" and data[0][5] == "NaN"
        assert float(data[1][1]) > float(data[0][1])
        for line in open(_cfg(d)['filepath'], encoding="utf-8"):
            line.encode("ascii")
        assert len(fsyncs) >= 4      # header + every row


def test_wrong_instrument_at_keithley_address_gets_no_command():
    with tmpdir() as d:
        stop = threading.Event()
        impostor = Fake6221(idn=L_IDN)
        msgs, _rm = _run(_cfg(d), {K_ADDR: impostor}, stop)
        # Asked again after one device clear; no reset, abort or other write.
        assert impostor.log == [("q", "*IDN?"), ("q", "*IDN?")]
        assert impostor.writes == [] and impostor.clears == 1
        assert impostor.closed
        errs = [p for kind, p in msgs if kind == "error"]
        assert errs and "not a Keithley Model 6221" in errs[0]
        assert not os.path.exists(_cfg(d)['filepath'])


def test_ls350_readout_is_read_only_and_fills_t_column():
    with tmpdir() as d:
        stop = threading.Event()
        k = Fake6221(stop_after=2, stop_event=stop)
        ls = FakeLS350(temps=[77.5, 77.6])
        cfg = _cfg(d, ls350_visa=L_ADDR, input="B")
        msgs, rm = _run(cfg, {K_ADDR: k, L_ADDR: ls}, stop)
        assert not [c for kind, c in ls.log if kind == "w"]
        assert [c for _k, c in ls.log] == ["*IDN?", "KRDG? B", "KRDG? B"]
        assert ls.closed
        rows = _read_csv(cfg['filepath'])
        assert "LS350: " + L_IDN + " (In B, read-only)" in rows[1][0]
        assert [r[5] for r in rows[3:]] == ["77.5000", "77.6000"]


def test_wrong_ls350_idn_stops_before_keithley_is_opened():
    with tmpdir() as d:
        stop = threading.Event()
        k = Fake6221()
        ls = FakeLS350(idn=K_IDN)    # the 6221 sitting at the LS350 address
        msgs, rm = _run(_cfg(d, ls350_visa=L_ADDR), {K_ADDR: k, L_ADDR: ls}, stop)
        assert rm.opened == [L_ADDR]
        assert ls.closed and ls.log == [("q", "*IDN?")]
        assert k.log == []
        assert any(kind == "error" and "not a Lake Shore Model 350" in p for kind, p in msgs)


def test_ls350_misses_give_nan_and_never_end_the_run():
    with tmpdir() as d:
        stop = threading.Event()
        k = Fake6221(stop_after=4, stop_event=stop)
        ls = FakeLS350(temps=[IOError("tmo"), IOError("tmo"), 80.0, 80.1])
        cfg = _cfg(d, ls350_visa=L_ADDR)
        msgs, _rm = _run(cfg, {K_ADDR: k, L_ADDR: ls}, stop)
        assert not [m for m in msgs if m[0] == "error"]
        rows = _read_csv(cfg['filepath'])[3:]
        assert [r[5] for r in rows] == ["NaN", "NaN", "80.0000", "80.1000"]
        assert any(kind == "log" and "recovered" in p for kind, p in msgs)


def test_keithley_misses_never_end_the_run():
    with tmpdir() as d:
        stop = threading.Event()
        k = Fake6221(voltages=[IOError("a"), IOError("b"), 1e-3], stop_after=3, stop_event=stop)
        msgs, _rm = _run(_cfg(d), {K_ADDR: k}, stop)
        assert not [m for m in msgs if m[0] == "error"]
        rows = _read_csv(_cfg(d)['filepath'])[3:]
        assert [r[3] for r in rows] == ["NaN", "NaN", "1.000000e+03"]
        assert rows[0][6] == "K6221 miss"

    with tmpdir() as d:
        stop = threading.Event()
        k = Fake6221(voltages=[IOError("a"), IOError("b"), IOError("c"), 1e-3],
                     stop_after=4, stop_event=stop)
        msgs, _rm = _run(_cfg(d), {K_ADDR: k}, stop)
        assert not [m for m in msgs if m[0] == "error"]
        text = "\n".join(str(p) for kind, p in msgs if kind == "log")
        assert "NOT ANSWERING" in text and "answers again after 3" in text
        assert [p for kind, p in msgs if kind == "alert"] == ["K6221 NOT ANSWERING - TRYING AGAIN", ""]
        assert k.writes[-2:] == ["SOUR:SWE:ABOR", "SOUR:CLE:IMM"] and k.closed
        rows = _read_csv(_cfg(d)['filepath'])[3:]
        assert len(rows) >= 4 and rows[2][3] == "NaN" and rows[-1][3] == "1.000000e+03"


def test_duration_limit_ends_the_run_by_itself():
    with tmpdir() as d:
        stop = threading.Event()
        k = Fake6221()
        cfg = _cfg(d, delay=1.0, duration_s=5.0)
        msgs, _rm = _run(cfg, {K_ADDR: k}, stop)
        assert not stop.is_set()
        status = [p for kind, p in msgs if kind == "status"]
        assert status and status[0][0].startswith("COMPLETE")
        rows = _read_csv(cfg['filepath'])
        assert "Duration=0.0833333 min" in rows[0][0]
        elapsed = [float(r[1]) for r in rows[3:]]
        assert elapsed[-1] >= 5.0 and all(e < 5.0 for e in elapsed[:-1])
        assert k.writes[-2:] == ["SOUR:SWE:ABOR", "SOUR:CLE:IMM"]


def test_stop_cuts_the_read_delay_short():
    with tmpdir() as d:
        stop = threading.Event()
        k = Fake6221(stop_after=1, stop_event=stop)
        rm = FakeRM({K_ADDR: k})
        gui = _worker_gui(rm)
        clock = VirtualClock()
        with patched(MOD, time=clock):
            t0 = clock.now
            gui._run_worker(_cfg(d, delay=600.0), queue.Queue(), stop)
        assert clock.now - t0 < 5.0     # 0.8 s arm wait, no 600 s delay


# ------------------------------------------------------------------- GUI --
def _bare_gui():
    gui = GUI.__new__(GUI)
    gui.root = FakeRoot()
    gui.is_running = False
    gui.data_storage = {'time': [], 'voltage': [], 'resistance': [],
                        'temperature': [], 'avg': []}
    gui.avg_window = 3
    gui._avg = MOD.RunningAverage(3)
    gui.show_avg_var = FakeVar(True)
    gui.log_scale_var = FakeVar(False)
    gui.use_ls350_var = FakeVar(False)
    gui.lbl_elapsed = FakeLabel()
    gui.lbl_status = FakeLabel()
    gui.start_button = FakeLabel()
    gui.stop_button = FakeLabel()
    gui.present = {n: FakeLabel() for n in
                   ("R (last)", "R (running avg)", "Voltage", "T (LS350)", "Points")}
    gui.logged = []
    gui.log = gui.logged.append
    gui._plot_dirty = False
    gui._plot_id = None
    gui._pump_id = None
    gui._terminal_status = None
    gui._closing_pending = False
    gui.worker_done = threading.Event()
    gui.worker_done.set()
    gui.stop_event = threading.Event()
    gui.data_queue = queue.Queue()
    gui.figure = Figure()
    gui.canvas = FigureCanvasAgg(gui.figure)
    gui._build_axes()
    return gui


def test_points_update_readouts_and_running_average():
    gui = _bare_gui()
    for i, r in enumerate((10.0, 20.0, 30.0, 40.0)):
        gui._handle_point({'time': float(i), 'voltage': r * 1e-6, 'res': r, 'temp': math.nan})
    assert gui.data_storage['avg'] == [10.0, 15.0, 20.0, 30.0]
    assert gui.present["R (running avg)"].text == "3.0000e+01 Ohm"
    assert gui.present["R (last)"].text == "4.0000e+01 Ohm"
    assert gui.present["T (LS350)"].text == "NaN"
    assert gui.present["Points"].text == "4"
    assert gui._plot_dirty


def test_window_change_recomputes_the_displayed_average():
    gui = _bare_gui()
    for i, r in enumerate((10.0, 20.0, 30.0, 40.0)):
        gui._handle_point({'time': float(i), 'voltage': 0.0, 'res': r, 'temp': math.nan})
    gui.entries = {"Average Window (points)": FakeEntry("2")}
    gui._apply_avg_window()
    assert gui.avg_window == 2
    assert gui.data_storage['avg'] == [10.0, 15.0, 25.0, 35.0]
    gui._handle_point({'time': 4.0, 'voltage': 0.0, 'res': 50.0, 'temp': math.nan})
    assert gui.data_storage['avg'][-1] == 45.0
    gui.entries = {"Average Window (points)": FakeEntry("zero")}
    gui._apply_avg_window()
    assert gui.avg_window == 2 and "WARN" in gui.logged[-1]


def test_redraw_shows_and_hides_the_average_line():
    gui = _bare_gui()
    for i, r in enumerate((1.0, 2.0, math.nan, 4.0)):
        gui._handle_point({'time': float(i), 'voltage': 0.0, 'res': r, 'temp': 300.0})
    gui._redraw_plots()
    assert len(gui.line_avg.get_xdata()) == 4
    assert gui.ax_main.get_legend() is not None
    gui.show_avg_var.set(False)
    gui._redraw_plots()
    assert len(gui.line_avg.get_xdata()) == 0
    assert gui.ax_main.get_legend() is None
    assert len(gui.line_main.get_xdata()) == 4
    gui.log_scale_var.set(True)
    gui._redraw_plots()
    assert gui.ax_main.get_yscale() == "log"
    gui.canvas.draw()


def test_done_message_resets_buttons_and_cancels_plot_timer():
    gui = _bare_gui()
    gui.is_running = True
    gui._plot_id = "after#plot"
    gui.data_queue.put(("point", {'time': 0.0, 'voltage': 1e-3, 'res': 1e3, 'temp': math.nan}))
    gui.data_queue.put(("error", "boom"))
    gui.data_queue.put(("done", None))
    gui._process_data_queue()
    assert not gui.is_running
    assert "after#plot" in gui.root.cancelled
    assert gui.start_button.kw["state"] == "normal"
    assert gui.stop_button.kw["state"] == "disabled"
    assert gui.lbl_status.text.startswith("ERROR: boom")
    assert gui.root.pending == []        # pump did not reschedule


def test_bad_input_at_start_logs_and_shows_banner_without_dialog():
    gui = _bare_gui()
    gui.entries = {
        "Sample Name": FakeEntry("Sample_A"), "Apply Current (A)": FakeEntry("1"),
        "Compliance (V)": FakeEntry("10"), "Read Delay (s)": FakeEntry("1"),
        "Duration (min, opt)": FakeEntry(""), "Average Window (points)": FakeEntry("10"),
    }
    gui.keithley_cb = FakeEntry(K_ADDR)
    gui.ls350_cb = FakeEntry("")
    gui.input_cb = FakeEntry("A")
    gui.save_dir = ""
    box = MagicMock()
    with patched(MOD, messagebox=box):
        gui.start_measurement()
    assert not box.method_calls
    assert not gui.is_running
    assert gui.lbl_status.text.startswith("NOT STARTED")
    assert "105 mA" in gui.logged[-1]


def test_start_builds_config_and_launches_worker_with_fresh_queue():
    with tmpdir() as d:
        gui = _bare_gui()
        gui.entries = {
            "Sample Name": FakeEntry("Sample A/1"), "Apply Current (A)": FakeEntry("1e-5"),
            "Compliance (V)": FakeEntry("5"), "Read Delay (s)": FakeEntry("0.01"),
            "Duration (min, opt)": FakeEntry("2"), "Average Window (points)": FakeEntry("4"),
        }
        gui.keithley_cb = FakeEntry(K_ADDR)
        gui.ls350_cb = FakeEntry(L_ADDR)
        gui.input_cb = FakeEntry("C")
        gui.use_ls350_var.set(True)
        gui.save_dir = d
        made = []

        class T:
            def __init__(self, target=None, args=(), daemon=None):
                made.append((target, args))

            def start(self):
                pass
        old_q = gui.data_queue
        with patched(MOD.threading, Thread=T):
            gui.start_measurement()
        assert gui.is_running
        (_target, (cfg, q, stop)), = made
        assert q is gui.data_queue and q is not old_q
        assert cfg['delay'] == GUI.MIN_DELAY_S
        assert cfg['duration_s'] == 120.0
        assert cfg['window'] == 4 and gui.avg_window == 4
        assert cfg['ls350_visa'] == L_ADDR and cfg['input'] == "C"
        assert os.path.basename(cfg['filepath']).startswith("Sample_A_1_")
        assert cfg['filepath'].endswith("_Delta_vs_Time.csv")
        # A second Start while running does nothing.
        gui.start_measurement()
        assert len(made) == 1


def test_registered_for_the_instantiation_test():
    from pica import cli
    assert "pica.keithley.delta_mode.Delta_vs_Time_K6221_K2182_GUI" in cli.ALL_GUI_MODULES


if __name__ == "__main__":
    failed = 0
    tests = [(n, f) for n, f in sorted(globals().items())
             if n.startswith("test_") and callable(f)]
    for name, fn in tests:
        try:
            fn()
            print(f"PASS {name}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"FAIL {name}: {type(e).__name__}: {e}")
    print(f"{len(tests) - failed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
