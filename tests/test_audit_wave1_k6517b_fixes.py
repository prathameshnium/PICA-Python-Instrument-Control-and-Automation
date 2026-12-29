"""Regression tests for Wave 1B Keithley 6517B audit fixes.

Covers every verified bug fixed in the K6517B Pyroelectric, Poling,
High-Resistance RT, and High-Resistance IV modules:
  - FINAL-B-001: Pyroelectric L340/L350 VISA lock + worker join before close
  - FINAL-B-002: Isolated keithley.shutdown() before lakeshore.close()
  - FINAL-B-004: Fresh data_queue on Start + drain on Stop (no stale sentinel freeze)
  - FINAL-B-005: Pyroelectric None/9.9e37 current guards, resilient queue pump,
                 heater-off on start_stabilization() failure, logged shutdown errors
  - FINAL-B-006: RT_K6517B_* worker join before close + L340 5 s dwell stop check
  - FINAL-B-007: Pyroelectric HV source zeroed & disabled BEFORE SYST:ZCH OFF
  - FINAL-B-016: +/-1000 V finite validation + :SOURce:VOLTage:RANGe 1000 when |V| > 100
  - FINAL-B-017: Polling_K6517B safe stepped HV ramp UP & DOWN, stop-interruptible,
                 guaranteed raw :SOUR:VOLT:LEV 0 + :OUTP OFF fallback, init leak cleanup
  - FINAL-B-018: Verified LS350 OUTMODE / RAMP pinning / RAMP 1,0,0 shutdown / RDGST? / HTRST?
  - FINAL-B-019: Startup exceptions after initialize_instruments() always close instruments
  - FINAL-B-048: Non-*RST Pyro zero-correction sends SYST:ZCOR OFF and :INIT before ACQ
  - FINAL-B-053 / FINAL-B-099: resistance_nplc in resistance mode + signed I = V/R & overflow guard

No real hardware and no Tk windows.
"""

import builtins
import importlib.util
import math
import pathlib
import queue
import sys
import tempfile
import threading
import time
import types
from unittest.mock import MagicMock

import matplotlib
matplotlib.use("Agg")
import pytest  # noqa: E402

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
K6517B_DIR = REPO_ROOT / "pica" / "keithley" / "k6517b"
PYRO_DIR = K6517B_DIR / "Pyroelectricity"
HR_DIR = K6517B_DIR / "High_Resistance"
HR_CLI_DIR = HR_DIR / "Instrument_Control"


def _load(rel_path, cache_prefix="w1b_test_"):
    path = REPO_ROOT / rel_path
    mod_name = cache_prefix + path.stem
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    spec = importlib.util.spec_from_file_location(mod_name, str(path))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------
# Shared lightweight test doubles
# ---------------------------------------------------------------------------

class FakeAdapter:
    def __init__(self):
        self.closed = False
        self.connection = types.SimpleNamespace(timeout=2000, clear=lambda: None)

    def close(self):
        self.closed = True


class FakeK6517B:
    """In-memory Keithley 6517B fake recording writes, sets, and calls."""

    def __init__(self, address="GPIB1::27::INSTR", timeout=None, **kwargs):
        self.address = address
        self.timeout = timeout
        self.id = "KEITHLEY INSTRUMENTS INC.,MODEL 6517B,12345,A09"
        self.adapter = FakeAdapter()
        self.writes = []
        self.calls = []
        self.voltage_history = []
        self._source_voltage = 0.0
        self.current = 1.23e-10
        self.resistance = 1.0e9
        self.resistance_nplc = None
        self.current_nplc = None
        self.fail_reset = False
        self.fail_shutdown = False
        self.source_enabled = False

    @property
    def source_voltage(self):
        return self._source_voltage

    @source_voltage.setter
    def source_voltage(self, val):
        self._source_voltage = float(val)
        self.voltage_history.append(float(val))
        self.calls.append(("source_voltage", float(val)))

    def reset(self):
        self.calls.append(("reset",))
        if self.fail_reset:
            raise RuntimeError("simulated reset VISA timeout")

    def measure_current(self):
        self.calls.append(("measure_current",))

    def measure_resistance(self):
        self.calls.append(("measure_resistance",))

    def write(self, cmd):
        self.writes.append(cmd)
        self.calls.append(("write", cmd))
        if cmd in (":OUTP OFF", "OUTPUT OFF"):
            self.source_enabled = False

    def ask(self, cmd):
        return ("1" if self.source_enabled else "0") if cmd == ":OUTP?" else '0,"No error"'

    def enable_source(self):
        self.source_enabled = True
        self.calls.append(("enable_source", self._source_voltage))

    def disable_source(self):
        self.source_enabled = False
        self.calls.append(("disable_source", self._source_voltage))

    def shutdown(self):
        self.calls.append(("shutdown",))
        if self.fail_shutdown:
            raise RuntimeError("simulated shutdown VISA error")
        self.source_enabled = False


class FakeLakeShoreSession:
    """Thread-safe checkable fake VISA session for Model 340 or 350."""

    def __init__(self, model="MODEL350", temp=300.0, rdgst=0, htrst=0):
        self.model = model
        self.temp = temp
        self.rdgst = rdgst
        self.htrst = htrst
        self.range_val = 0
        self.writes = []
        self.queries = []
        self.closed = False
        self.timeout = 10000
        self.read_termination = "\n"
        self.write_termination = "\n"
        self._in_call = False
        self.overlap_detected = False
        self.slow_query_s = 0.0

    def _enter(self):
        if self._in_call:
            self.overlap_detected = True
        self._in_call = True

    def _exit(self):
        self._in_call = False

    def write(self, cmd):
        self._enter()
        try:
            self.writes.append(cmd)
            if cmd.startswith("RANGE "):
                parts = cmd.split()[1].split(",")
                self.range_val = int(parts[-1].strip())
        finally:
            self._exit()

    def query(self, cmd):
        self._enter()
        try:
            self.queries.append(cmd)
            if self.slow_query_s > 0:
                time.sleep(self.slow_query_s)
            if cmd == "*IDN?":
                return f"LSCI,{self.model},12345,1.0"
            if cmd.startswith("CSET?"):
                return "A,1,1,1"
            if cmd.startswith("CMODE?"):
                return "1"
            if cmd.startswith("CLIMIT?"):
                return "350.0,10.0,10.0,3,5"
            if cmd.startswith("RANGE?"):
                return str(self.range_val)
            if cmd.startswith("KRDG?"):
                return f"{self.temp:.3f}"
            if cmd.startswith("RDGST?"):
                return str(self.rdgst)
            if cmd.startswith("HTRST?"):
                return str(self.htrst)
            if cmd.startswith("HTR?"):
                return "12.5"
            return "0"
        finally:
            self._exit()

    def close(self):
        self.closed = True


class _EntryStub:
    def __init__(self, value):
        self._value = str(value)

    def get(self):
        return self._value

    def config(self, **kwargs):
        pass


# ---------------------------------------------------------------------------
# Frozen L350 Audit Markers
# ---------------------------------------------------------------------------

def test_frozen_l350_markers_present():
    pyro_l350 = (PYRO_DIR / "Pyroelectric_K6517B_L350_GUI.py").read_text(encoding="utf-8")
    rt_sens_l350 = (HR_DIR / "RT_K6517B_L350_T_Sensing_GUI.py").read_text(encoding="utf-8")
    rt_ctrl_l350 = (HR_DIR / "RT_K6517B_L350_T_Control_GUI.py").read_text(encoding="utf-8")
    assert "# AUDIT-FIX-2026-12-22" in pyro_l350
    assert "# AUDIT-FIX-2026-12-22" in rt_sens_l350
    assert "LS350-RAMP-ORDER" in rt_ctrl_l350


# ---------------------------------------------------------------------------
# FINAL-B-001: Pyroelectric VISA lock + clean worker join before close
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "rel_path,model",
    [
        ("pica/keithley/k6517b/Pyroelectricity/Pyroelectric_K6517B_L340_GUI.py", "MODEL340"),
        ("pica/keithley/k6517b/Pyroelectricity/Pyroelectric_K6517B_L350_GUI.py", "MODEL350"),
    ],
)
def test_final_b_001_pyro_backend_lock_prevents_concurrent_visa(rel_path, model, monkeypatch):
    mod = _load(rel_path)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)

    be = mod.PyroelectricBackend()
    ls = FakeLakeShoreSession(model=model, temp=300.0)
    ls.slow_query_s = 0.015
    be.lakeshore = ls
    be.keithley = FakeK6517B()
    be.params = {"start_temp": 300.0, "end_temp": 350.0, "rate": 5.0}

    errors = []

    def run_measure():
        try:
            for _ in range(5):
                be.get_measurement()
        except Exception as exc:
            errors.append(exc)

    def run_ramp():
        try:
            for _ in range(3):
                be.start_ramp()
        except Exception as exc:
            errors.append(exc)

    t1 = threading.Thread(target=run_measure)
    t2 = threading.Thread(target=run_ramp)
    t1.start()
    t2.start()
    t1.join(timeout=5)
    t2.join(timeout=5)
    assert not errors, errors
    assert not ls.overlap_detected, "Concurrent PyVISA calls overlapped without lock!"


@pytest.mark.parametrize(
    "rel_path",
    [
        "pica/keithley/k6517b/Pyroelectricity/Pyroelectric_K6517B_L340_GUI.py",
        "pica/keithley/k6517b/Pyroelectricity/Pyroelectric_K6517B_L350_GUI.py",
    ],
)
def test_final_b_001_pyro_stop_joins_worker_before_close(rel_path):
    mod = _load(rel_path)
    gui = object.__new__(mod.PyroelectricAppGUI)
    gui.is_running = True
    gui.experiment_state = "ramping"
    gui.stop_event = threading.Event()
    gui.data_queue = queue.Queue()
    gui.logs = []
    gui.log = gui.logs.append
    gui._beep = lambda: None
    gui.start_button = MagicMock()
    gui.stop_button = MagicMock()
    gui.ax_main = MagicMock()
    gui.canvas = MagicMock()

    events = []

    def fake_worker():
        events.append("worker_started")
        gui.stop_event.wait(5.0)
        time.sleep(0.03)
        events.append("worker_exited")

    class _Be:
        def close_instruments(self):
            events.append("close_instruments")
            return []

    gui.backend = _Be()
    gui.measurement_thread = threading.Thread(target=fake_worker)
    gui.measurement_thread.start()
    time.sleep(0.02)

    gui.stop_measurement("stopped by user")
    assert events == ["worker_started", "worker_exited", "close_instruments"]


# ---------------------------------------------------------------------------
# FINAL-B-002: Isolated keithley.shutdown() before lakeshore.close()
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "rel_path",
    [
        "pica/keithley/k6517b/High_Resistance/RT_K6517B_L350_T_Control_GUI.py",
        "pica/keithley/k6517b/High_Resistance/RT_K6517B_L350_T_Sensing_GUI.py",
        "pica/keithley/k6517b/High_Resistance/RT_K6517B_L340_T_Control_GUI.py",
        "pica/keithley/k6517b/High_Resistance/RT_K6517B_L340_T_Sensing_GUI.py",
    ],
)
def test_final_b_002_rt_keithley_shutdown_error_never_skips_lakeshore_close(rel_path):
    mod = _load(rel_path)
    be = mod.Combined_Backend()
    k = FakeK6517B()
    k.fail_shutdown = True
    ls_closed = []

    class _LS:
        def close(self):
            ls_closed.append("closed")

    be.keithley = k
    be.lakeshore = _LS()
    be.close_instruments()

    assert ls_closed == ["closed"], "lakeshore.close() was skipped after keithley.shutdown() failed!"
    assert ":SOUR:VOLT:LEV 0" in k.writes
    assert ":OUTP OFF" in k.writes
    assert k.adapter.closed is True
    assert be.keithley is None
    assert be.lakeshore is None


def test_final_b_002_cli_keithley_shutdown_error_never_skips_lakeshore_close(monkeypatch, tmp_path):
    mod = _load(
        "pica/keithley/k6517b/High_Resistance/Instrument_Control/"
        "IV_K6517B_L350_T_Control_Instrument_Control.py"
    )
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)

    ls_closed = []
    fake_k = FakeK6517B()
    fake_k.fail_shutdown = True

    class _FakeLS:
        def __init__(self, addr):
            pass

        def reset_and_clear(self):
            pass

        def setup_heater(self, *a):
            pass

        def start_ramp(self, *a, **k):
            pass

        def close(self):
            ls_closed.append("closed")

    monkeypatch.setattr(mod.tk, "Tk", lambda: MagicMock())
    monkeypatch.setattr(mod.filedialog, "asksaveasfilename", lambda **k: str(tmp_path / "out.csv"))
    monkeypatch.setattr(mod, "get_user_parameters", lambda: (300.0, 310.0, 2.0, 320.0, 10.0, 0.0))
    monkeypatch.setattr(mod, "Lakeshore350", _FakeLS)
    monkeypatch.setattr(mod, "Keithley6517B", lambda addr, **kw: fake_k)
    monkeypatch.setattr(mod, "stabilize_temperature", lambda ls, t: (_ for _ in ()).throw(RuntimeError("abort")))
    monkeypatch.setattr(mod.plt, "ion", lambda: None)
    monkeypatch.setattr(mod.plt, "ioff", lambda: None)
    monkeypatch.setattr(mod.plt, "show", lambda: None)

    mod.main()
    assert ls_closed == ["closed"]
    assert ":SOUR:VOLT:LEV 0" in fake_k.writes
    assert ":OUTP OFF" in fake_k.writes
    assert fake_k.adapter.closed is True


# ---------------------------------------------------------------------------
# FINAL-B-004: Fresh data_queue on Start + drain on Stop
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "rel_path",
    [
        "pica/keithley/k6517b/Pyroelectricity/Pyroelectric_K6517B_L340_GUI.py",
        "pica/keithley/k6517b/Pyroelectricity/Pyroelectric_K6517B_L350_GUI.py",
    ],
)
def test_final_b_004_pyro_fresh_queue_on_start_clears_stale_none(rel_path, tmp_path, monkeypatch):
    mod = _load(rel_path)
    monkeypatch.setattr(mod.messagebox, "showerror", lambda *a, **k: None)

    gui = object.__new__(mod.PyroelectricAppGUI)
    gui.root = MagicMock()
    gui.is_running = False
    gui.experiment_state = "idle"
    gui.last_htr_error = 0
    gui.start_time = None
    gui.logs = []
    gui.log = gui.logs.append
    gui._beep = lambda: None
    gui.file_location_path = str(tmp_path)
    gui.entries = {
        "Sample Name": _EntryStub("S1"),
        "Start Temp": _EntryStub("300"),
        "End Temp": _EntryStub("350"),
        "Ramp Rate": _EntryStub("5"),
        "Safety Cutoff": _EntryStub("380"),
    }
    gui.lakeshore_combobox = _EntryStub("GPIB0::19::INSTR")
    gui.keithley_combobox = _EntryStub("GPIB0::27::INSTR")
    gui.input_var = _EntryStub("A")
    gui.start_button = MagicMock()
    gui.stop_button = MagicMock()
    gui.data_storage = {"time": [], "temperature": [], "current": []}
    gui.line_main = MagicMock()
    gui.line_sub1 = MagicMock()
    gui.line_sub2 = MagicMock()
    gui.ax_main = MagicMock()
    gui.axes = [MagicMock(), MagicMock(), MagicMock()]
    gui.figure = MagicMock()
    gui.canvas = MagicMock()

    old_queue = queue.Queue()
    old_queue.put(None)  # Stale sentinel from Run 1
    gui.data_queue = old_queue
    gui.stop_event = threading.Event()
    gui.measurement_thread = None

    class _FakeBackend:
        RAMP_RANGE = 5
        MAX_CURRENT_CODES = {3: "1.0 A"}
        lakeshore_idn = "LSCI,MODEL340,1,1"
        control_input = "A"
        limits = {"sp_limit": 400.0, "max_current": 3, "max_range": 5}
        keithley = None
        lakeshore = None

        def initialize_instruments(self, params):
            self.params = params

        def get_heater_status(self):
            return 0, "No error"

        def start_stabilization(self):
            pass

        def close_instruments(self):
            return []

    gui.backend = _FakeBackend()
    # Prevent real background thread from running
    monkeypatch.setattr(mod.threading, "Thread", lambda *a, **k: MagicMock())

    gui.start_measurement()
    assert gui.is_running is True
    assert gui.data_queue is not old_queue, "start_measurement must allocate a fresh Queue!"
    assert gui.data_queue.empty(), "Fresh Queue must not contain Run 1's stale None!"


@pytest.mark.parametrize(
    "rel_path,is_control,is_l340",
    [
        ("pica/keithley/k6517b/High_Resistance/RT_K6517B_L350_T_Control_GUI.py", True, False),
        ("pica/keithley/k6517b/High_Resistance/RT_K6517B_L350_T_Sensing_GUI.py", False, False),
        ("pica/keithley/k6517b/High_Resistance/RT_K6517B_L340_T_Control_GUI.py", True, True),
        ("pica/keithley/k6517b/High_Resistance/RT_K6517B_L340_T_Sensing_GUI.py", False, True),
    ],
)
def test_final_b_004_rt_fresh_queue_on_start_clears_stale_items(
    rel_path, is_control, is_l340, tmp_path, monkeypatch
):
    mod = _load(rel_path)
    monkeypatch.setattr(mod.messagebox, "showerror", lambda *a, **k: None)

    gui = object.__new__(mod.Integrated_RT_GUI)
    gui.root = MagicMock()
    gui.is_running = False
    gui.is_stabilizing = False
    gui.start_time = None
    gui.logs = []
    gui.log = gui.logs.append
    gui.file_location_path = str(tmp_path)
    gui.entries = {
        "Sample Name": _EntryStub("S1"),
        "Start Temp": _EntryStub("300"),
        "End Temp": _EntryStub("310"),
        "Rate": _EntryStub("5"),
        "Cutoff": _EntryStub("320"),
        "Source Voltage": _EntryStub("10"),
        "Delay": _EntryStub("0"),
    }
    gui.lakeshore_cb = _EntryStub("GPIB0::12::INSTR")
    gui.keithley_cb = _EntryStub("GPIB0::27::INSTR")
    gui.input_var = _EntryStub("A")
    gui.sensor_var = _EntryStub("A")
    gui.heater_off_var = MagicMock(get=lambda: True)
    gui.sensor_cb = MagicMock()
    gui.heater_off_cb = MagicMock()
    gui.start_button = MagicMock()
    gui.stop_button = MagicMock()
    gui.data_storage = {"time": [], "temperature": [], "current": [], "resistance": []}
    gui.line_main = MagicMock()
    gui.line_sub1 = MagicMock()
    gui.line_sub2 = MagicMock()
    gui.ax_main = MagicMock()
    gui.canvas = MagicMock()

    old_queue = queue.Queue()
    old_queue.put("CUTOFF")
    old_queue.put(RuntimeError("stale run 1 error"))
    gui.data_queue = old_queue
    gui.stop_event = threading.Event()
    gui.measurement_thread = None

    class _FakeLS:
        MAX_CURRENT_CODES = {3: "1.0 A"}
        idn = "LSCI,MODEL340,1,1"
        control_input = "A"

        def get_heater_status(self):
            return 0, "No error"

    class _FakeBackend:
        RAMP_RANGE = 5
        limits = {"sp_limit": 400.0, "max_current": 3, "max_range": 5}
        lakeshore = _FakeLS()
        keithley = None

        def initialize_instruments(self, params):
            self.params = params

        def close_instruments(self):
            pass

    gui.backend = _FakeBackend()
    monkeypatch.setattr(mod.threading, "Thread", lambda *a, **k: MagicMock())

    gui.start_measurement()
    assert gui.data_queue is not old_queue
    assert gui.data_queue.empty()


# ---------------------------------------------------------------------------
# FINAL-B-005: Pyroelectric None/overflow current, queue resilience,
#              start_stabilization failure closes instruments, shutdown errors surfaced
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "rel_path,model",
    [
        ("pica/keithley/k6517b/Pyroelectricity/Pyroelectric_K6517B_L340_GUI.py", "MODEL340"),
        ("pica/keithley/k6517b/Pyroelectricity/Pyroelectric_K6517B_L350_GUI.py", "MODEL350"),
    ],
)
@pytest.mark.parametrize("raw_curr", [None, 9.9e37, 9.91e37, -9.9e37, float("inf"), float("nan")])
def test_final_b_005_pyro_filters_none_and_overflow_current(rel_path, model, raw_curr):
    mod = _load(rel_path)
    be = mod.PyroelectricBackend()
    be.lakeshore = FakeLakeShoreSession(model=model, temp=300.0)
    k = FakeK6517B()
    k.current = raw_curr
    be.keithley = k
    res = be.get_measurement()
    temp, curr = res[0], res[1]
    assert temp == 300.0
    assert math.isnan(curr)


@pytest.mark.parametrize(
    "rel_path",
    [
        "pica/keithley/k6517b/Pyroelectricity/Pyroelectric_K6517B_L340_GUI.py",
        "pica/keithley/k6517b/Pyroelectricity/Pyroelectric_K6517B_L350_GUI.py",
    ],
)
def test_final_b_005_pyro_queue_pump_survives_none_current_and_bad_item(rel_path, tmp_path):
    mod = _load(rel_path)
    gui = object.__new__(mod.PyroelectricAppGUI)
    gui.root = MagicMock()
    gui.is_running = True
    gui.experiment_state = "ramping"
    gui.start_time = time.time() - 5.0
    gui.last_htr_error = 0
    gui.data_filepath = str(tmp_path / "pyro.csv")
    gui.data_storage = {"time": [], "temperature": [], "current": []}
    gui.line_main = MagicMock()
    gui.line_sub1 = MagicMock()
    gui.line_sub2 = MagicMock()
    gui.axes = [MagicMock(), MagicMock(), MagicMock()]
    gui.canvas = MagicMock()
    gui.logs = []
    gui.log = gui.logs.append
    gui._beep = lambda: None
    gui.backend = types.SimpleNamespace(
        control_input="A",
        params={"start_temp": 300.0, "end_temp": 350.0, "safety_cutoff": 380.0},
    )
    gui.data_queue = queue.Queue()
    # Queue both a None current tuple AND a malformed tuple that would raise
    gui.data_queue.put((305.0, None, "ramping", 0, 0, "No error"))
    gui.data_queue.put(("bad_tuple_only_two",))

    gui._process_data_queue()
    # Poll chain MUST remain alive!
    assert gui.is_running is True
    assert gui.root.after.called, "Poll chain was killed by bad queue item!"


@pytest.mark.parametrize(
    "rel_path",
    [
        "pica/keithley/k6517b/Pyroelectricity/Pyroelectric_K6517B_L340_GUI.py",
        "pica/keithley/k6517b/Pyroelectricity/Pyroelectric_K6517B_L350_GUI.py",
    ],
)
def test_final_b_005_pyro_start_stabilization_error_closes_instruments_and_logs_shutdown_err(
    rel_path, tmp_path, monkeypatch
):
    mod = _load(rel_path)
    monkeypatch.setattr(mod.messagebox, "showerror", lambda *a, **k: None)

    gui = object.__new__(mod.PyroelectricAppGUI)
    gui.root = MagicMock()
    gui.is_running = False
    gui.experiment_state = "idle"
    gui.last_htr_error = 0
    gui.logs = []
    gui.log = gui.logs.append
    gui.file_location_path = str(tmp_path)
    gui.entries = {
        "Sample Name": _EntryStub("S1"),
        "Start Temp": _EntryStub("300"),
        "End Temp": _EntryStub("350"),
        "Ramp Rate": _EntryStub("5"),
        "Safety Cutoff": _EntryStub("380"),
    }
    gui.lakeshore_combobox = _EntryStub("GPIB0::19::INSTR")
    gui.keithley_combobox = _EntryStub("GPIB0::27::INSTR")
    gui.input_var = _EntryStub("A")
    gui.start_button = MagicMock()
    gui.stop_button = MagicMock()
    gui.data_storage = {"time": [], "temperature": [], "current": []}
    gui.line_main = MagicMock()
    gui.line_sub1 = MagicMock()
    gui.line_sub2 = MagicMock()
    gui.ax_main = MagicMock()
    gui.axes = [MagicMock(), MagicMock(), MagicMock()]
    gui.figure = MagicMock()
    gui.canvas = MagicMock()

    closed = []

    class _FailStabBackend:
        RAMP_RANGE = 5
        MAX_CURRENT_CODES = {3: "1.0 A"}
        lakeshore_idn = "LSCI,MODEL340,1,1"
        control_input = "A"
        limits = {"sp_limit": 400.0, "max_current": 3, "max_range": 5}

        def initialize_instruments(self, params):
            self.params = params

        def get_heater_status(self):
            return 0, "No error"

        def start_stabilization(self):
            raise RuntimeError("RANGE verify failed")

        def close_instruments(self):
            closed.append(True)
            return ["simulated shutdown warning"]

    gui.backend = _FailStabBackend()
    gui.start_measurement()
    assert closed == [True], "start_stabilization failure did not call close_instruments()!"
    assert gui.is_running is False
    assert any("simulated shutdown warning" in m for m in gui.logs)


# ---------------------------------------------------------------------------
# FINAL-B-006: RT_K6517B_* worker join + L340 5 s dwell stop check
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "rel_path",
    [
        "pica/keithley/k6517b/High_Resistance/RT_K6517B_L350_T_Control_GUI.py",
        "pica/keithley/k6517b/High_Resistance/RT_K6517B_L350_T_Sensing_GUI.py",
        "pica/keithley/k6517b/High_Resistance/RT_K6517B_L340_T_Control_GUI.py",
        "pica/keithley/k6517b/High_Resistance/RT_K6517B_L340_T_Sensing_GUI.py",
    ],
)
def test_final_b_006_rt_stop_joins_worker_before_close(rel_path, monkeypatch):
    mod = _load(rel_path)
    monkeypatch.setattr(mod.messagebox, "showinfo", lambda *a, **k: None)

    gui = object.__new__(mod.Integrated_RT_GUI)
    gui.is_running = True
    gui.is_stabilizing = False
    gui.stop_event = threading.Event()
    gui.data_queue = queue.Queue()
    gui.logs = []
    gui.log = gui.logs.append
    gui._beep = lambda: None
    gui.start_button = MagicMock()
    gui.stop_button = MagicMock()
    gui.sensor_cb = MagicMock()
    gui.heater_off_cb = MagicMock()
    gui.canvas = MagicMock()

    events = []

    def fake_worker():
        events.append("worker_started")
        gui.stop_event.wait(5.0)
        time.sleep(0.03)
        events.append("worker_exited")

    class _Be:
        def close_instruments(self):
            events.append("close_instruments")

    gui.backend = _Be()
    gui.measurement_thread = threading.Thread(target=fake_worker)
    gui.measurement_thread.start()
    time.sleep(0.02)

    gui.stop_measurement(from_user=False)
    assert events == ["worker_started", "worker_exited", "close_instruments"]


def test_final_b_006_l340_control_stop_during_5s_dwell_never_rearms_is_running():
    mod = _load("pica/keithley/k6517b/High_Resistance/RT_K6517B_L340_T_Control_GUI.py")
    gui = object.__new__(mod.Integrated_RT_GUI)
    gui.is_stabilizing = True
    gui.is_running = False
    gui.last_htr_error = 0
    gui.data_queue = queue.Queue()
    gui.stop_event = threading.Event()

    ramp_started = []

    class _FakeLS:
        control_input = "A"

        def get_temperature(self):
            return 300.0  # Already within 5 K of start_temp=300 -> enters 5 s dwell

        def get_reading_status(self):
            return 0

        def get_heater_status(self):
            return 0, "No error"

        def set_heater_range(self, r):
            pass

        def set_setpoint(self, sp):
            pass

        def start_ramp(self, *a, **k):
            ramp_started.append(a)

    be = mod.Combined_Backend()
    be.lakeshore = _FakeLS()
    be.params = {"start_temp": 300.0, "end_temp": 350.0, "rate": 5.0, "cutoff": 380.0, "delay": 0.0}
    gui.backend = be

    t = threading.Thread(target=gui._measurement_worker, args=(gui.data_queue,))
    t.start()
    time.sleep(0.05)  # Worker is now waiting in the 5 s dwell
    gui.is_stabilizing = False
    gui.stop_event.set()
    t.join(timeout=3.0)

    assert not t.is_alive()
    assert gui.is_running is False, "Stop during 5 s dwell illegally re-armed is_running=True!"
    assert ramp_started == [], "start_ramp() must NEVER run after Stop during 5 s dwell!"


# ---------------------------------------------------------------------------
# FINAL-B-007 & FINAL-B-048: Pyroelectric HV source OFF before ZCH OFF
#                            + non-*RST ZCOR OFF & :INIT before ZCOR:ACQ
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "rel_path,model",
    [
        ("pica/keithley/k6517b/Pyroelectricity/Pyroelectric_K6517B_L340_GUI.py", "MODEL340"),
        ("pica/keithley/k6517b/Pyroelectricity/Pyroelectric_K6517B_L350_GUI.py", "MODEL350"),
    ],
)
def test_final_b_007_and_048_pyro_disables_hv_before_zch_off_and_resets_zcor(
    rel_path, model, monkeypatch
):
    mod = _load(rel_path)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)

    ls_session = FakeLakeShoreSession(model=model)
    fake_k = FakeK6517B()
    monkeypatch.setattr(mod, "Keithley6517B", lambda addr, **kw: fake_k)

    be = mod.PyroelectricBackend()
    be.rm = MagicMock()
    be.rm.open_resource.return_value = ls_session

    be.initialize_instruments({
        "lakeshore_visa": "GPIB0::19::INSTR",
        "keithley_visa": "GPIB0::27::INSTR",
        "input": "A",
        "start_temp": 300.0,
        "end_temp": 350.0,
        "rate": 5.0,
        "safety_cutoff": 380.0,
    })

    w = fake_k.writes
    # FINAL-B-007: HV zero & OFF strictly before first SYST:ZCH OFF
    i_lev0 = w.index(":SOUR:VOLT:LEV 0")
    i_outoff = w.index(":OUTP OFF")
    i_zch_off = w.index("SYST:ZCH OFF")
    assert i_lev0 < i_zch_off and i_outoff < i_zch_off, w

    # FINAL-B-048: SYST:ZCOR OFF and :INIT strictly before SYST:ZCOR:ACQ
    i_zcor_off = w.index("SYST:ZCOR OFF")
    i_init = w.index(":INIT")
    i_acq = w.index("SYST:ZCOR:ACQ")
    assert i_zcor_off < i_init < i_acq, w


# ---------------------------------------------------------------------------
# FINAL-B-016 + FINAL-B-017: Mandatory High-Voltage Co-Fix
# ---------------------------------------------------------------------------

def test_final_b_016_017_polling_bounds_range_stepped_ramp_and_emergency_fallback(monkeypatch):
    mod = _load("pica/keithley/k6517b/Pyroelectricity/Polling_K6517B_GUI.py")
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    monkeypatch.setattr(mod, "PYMEASURE_AVAILABLE", True)

    # 1. Bounds validation rejects >1000, <-1000, NaN, Inf
    for bad in (1000.1, -1000.1, float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError):
            mod.validate_source_voltage(bad)
    assert mod.source_range_for(100.0) == 100.0
    assert mod.source_range_for(-100.0) == 100.0
    assert mod.source_range_for(100.1) == 1000.0
    assert mod.source_range_for(-500.0) == 1000.0

    # 2. Stepped ramp UP to +500 V selects 1000 V range, enables at 0 V, steps <= 10 V
    fake_k = FakeK6517B()
    monkeypatch.setattr(mod, "Keithley6517B", lambda addr, **kw: fake_k)
    be = mod.Keithley6517B_Backend()
    be.initialize_instruments({"keithley_visa": "GPIB1::27::INSTR", "voltage": 500.0})
    assert ":SOURce:VOLTage:RANGe 1000" in fake_k.writes
    assert fake_k.source_enabled is False

    reached = be.set_voltage(500.0, step_v=10.0, dwell_s=0.0)
    assert reached is True
    assert ("enable_source", 0.0) in fake_k.calls, "Output must enable at 0 V before ramping!"
    vh = fake_k.voltage_history
    assert vh[-1] == 500.0
    # Every step delta must be <= 10 V
    for a, b in zip(vh, vh[1:]):
        assert abs(b - a) <= 10.0 + 1e-9, f"Unsafe voltage jump {a} -> {b}!"

    # 3. close_instruments ramps DOWN in <= 10 V steps to 0 V
    pre_close_len = len(fake_k.voltage_history)
    be.close_instruments()
    down_vh = fake_k.voltage_history[pre_close_len:]
    assert down_vh and down_vh[-1] == 0.0
    prev = 500.0
    for v in down_vh:
        assert abs(v - prev) <= 10.0 + 1e-9, f"Unsafe ramp-down jump {prev} -> {v}!"
        prev = v
    assert fake_k.adapter.closed is True

    # 4. Mid-ramp-up Stop interrupts immediately and ramps cleanly back down to 0 V
    fake_k2 = FakeK6517B()
    monkeypatch.setattr(mod, "Keithley6517B", lambda addr, **kw: fake_k2)
    be2 = mod.Keithley6517B_Backend()
    be2.initialize_instruments({"keithley_visa": "GPIB1::27::INSTR", "voltage": -200.0})
    stop_ev = threading.Event()

    def abort_at_50(v):
        if abs(v) >= 50.0:
            stop_ev.set()

    reached2 = be2.set_voltage(-200.0, step_v=10.0, dwell_s=0.0,
                               stop_event=stop_ev, on_step=abort_at_50)
    assert reached2 is False
    assert fake_k2.source_voltage == 0.0
    assert fake_k2.source_enabled is False
    assert min(fake_k2.voltage_history) >= -60.0  # Never continued to -200 V

    # 5. Guaranteed raw :SOUR:VOLT:LEV 0 + :OUTP OFF fallback if shutdown() raises
    fake_k3 = FakeK6517B()
    fake_k3.fail_shutdown = True
    monkeypatch.setattr(mod, "Keithley6517B", lambda addr, **kw: fake_k3)
    be3 = mod.Keithley6517B_Backend()
    be3.initialize_instruments({"keithley_visa": "GPIB1::27::INSTR", "voltage": 250.0})
    be3.set_voltage(250.0, step_v=25.0, dwell_s=0.0)
    be3.close_instruments()
    assert ":SOUR:VOLT:LEV 0" in fake_k3.writes
    assert ":OUTP OFF" in fake_k3.writes
    assert fake_k3.adapter.closed is True
    assert be3.keithley is None and be3.is_connected is False

    # 6. VISA session cleanup if reset() raises BEFORE is_connected=True
    fake_k4 = FakeK6517B()
    fake_k4.fail_reset = True
    monkeypatch.setattr(mod, "Keithley6517B", lambda addr, **kw: fake_k4)
    be4 = mod.Keithley6517B_Backend()
    with pytest.raises(RuntimeError, match="reset"):
        be4.initialize_instruments({"keithley_visa": "GPIB1::27::INSTR", "voltage": 100.0})
    assert fake_k4.adapter.closed is True, "VISA handle leaked when reset() failed!"
    assert be4.keithley is None and be4.is_connected is False


@pytest.mark.parametrize(
    "rel_path,is_cc34",
    [
        ("pica/keithley/k6517b/High_Resistance/RT_K6517B_L350_T_Control_GUI.py", False),
        ("pica/keithley/k6517b/High_Resistance/RT_K6517B_L350_T_Sensing_GUI.py", False),
        ("pica/keithley/k6517b/High_Resistance/RT_K6517B_L340_T_Control_GUI.py", False),
        ("pica/keithley/k6517b/High_Resistance/RT_K6517B_L340_T_Sensing_GUI.py", False),
        ("pica/keithley/k6517b/High_Resistance/RT_K6517B_CC34_T_Sensing_GUI.py", True),
    ],
)
def test_final_b_016_and_099_rt_modules_validate_voltage_set_1000v_range_and_resistance_nplc(
    rel_path, is_cc34, monkeypatch
):
    mod = _load(rel_path)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)

    for bad in (1001.0, -1500.0, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            mod.validate_source_voltage(bad)

    fake_k = FakeK6517B()
    monkeypatch.setattr(mod, "Keithley6517B", lambda addr, **kw: fake_k)

    be = mod.Combined_Backend()
    if is_cc34:
        class _FakeCC:
            def __init__(self, addr):
                self.heater_query = "HEATER:OUTPWR?"

            def verify_units(self, ch):
                pass

            def probe_heater_command(self, loop):
                pass

            def close(self):
                pass

        monkeypatch.setattr(mod, "Cryocon34_Backend", _FakeCC)
        params = {
            "cryocon_visa": "GPIB0::23::INSTR",
            "keithley_visa": "GPIB0::27::INSTR",
            "source_voltage": 250.0,
            "delay": 0.0,
        }
    else:
        class _FakeLS:
            MAX_CURRENT_CODES = {3: "1.0 A"}
            idn = "LSCI,MODEL340,1,1"
            control_input = "A"
            instrument = MagicMock()

            def __init__(self, addr):
                pass

            def reset_and_clear(self):
                pass

            def clear_status(self):
                pass

            def setup_heater(self, *a):
                pass

            def prepare_loop(self, inp):
                return {"sp_limit": 400.0, "max_current": 3, "max_range": 5}

            def is_model_340(self):
                return True

            def configure_for_monitoring(self, heater_off=True):
                return 0

            def close(self):
                pass

        if hasattr(mod, "Lakeshore350_Backend"):
            monkeypatch.setattr(mod, "Lakeshore350_Backend", _FakeLS)
        if hasattr(mod, "Lakeshore340_Backend"):
            monkeypatch.setattr(mod, "Lakeshore340_Backend", _FakeLS)
        params = {
            "lakeshore_visa": "GPIB0::12::INSTR",
            "keithley_visa": "GPIB0::27::INSTR",
            "source_voltage": 250.0,
            "delay": 0.0,
            "input": "A",
            "heater_off": True,
        }

    be.initialize_instruments(params)
    assert ":SOURce:VOLTage:RANGe 1000" in fake_k.writes
    assert fake_k.resistance_nplc == 1
    assert fake_k.current_nplc is None
    assert fake_k.source_voltage == 250.0
    be.close_instruments()


# ---------------------------------------------------------------------------
# FINAL-B-018: Verified Lake Shore 350 commands
# ---------------------------------------------------------------------------

def test_final_b_018_pyro_l350_verified_commands(monkeypatch):
    mod = _load("pica/keithley/k6517b/Pyroelectricity/Pyroelectric_K6517B_L350_GUI.py")
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)

    ls = FakeLakeShoreSession(model="MODEL350", temp=298.5, rdgst=0, htrst=0)
    fake_k = FakeK6517B()
    monkeypatch.setattr(mod, "Keithley6517B", lambda addr, **kw: fake_k)

    be = mod.PyroelectricBackend()
    be.rm = MagicMock()
    be.rm.open_resource.return_value = ls

    be.initialize_instruments({
        "lakeshore_visa": "GPIB0::12::INSTR",
        "keithley_visa": "GPIB0::27::INSTR",
        "start_temp": 300.0,
        "end_temp": 350.0,
        "rate": 2.0,
        "safety_cutoff": 380.0,
    })
    assert "OUTMODE 1,1,1,0" in ls.writes

    ls.writes.clear()
    be.start_stabilization()
    assert ls.writes == ["RAMP 1,0,0", "SETP 1,300.0", "RANGE 1,5"]

    ls.writes.clear()
    be.start_ramp()
    assert ls.writes == ["RAMP 1,0,0", "SETP 1,298.500", "RAMP 1,1,2", "SETP 1,350.0", "RANGE 1,5"]

    assert be.get_reading_status() == 0
    assert "RDGST? A" in ls.queries
    assert be.get_heater_status() == (0, "No error")
    assert "HTRST? 1" in ls.queries

    ls.writes.clear()
    be.close_instruments()
    # Heater off before the 6517B is touched, then again with the checks.
    assert ls.writes == ["RANGE 1,0", "RANGE 1,0", "RAMP 1,0,0"]
    assert ls.closed is True


def test_final_b_018_rt_l350_control_and_sensing_and_cli_verified_commands(monkeypatch):
    # 1. RT_K6517B_L350_T_Control_GUI: RAMP 1,0,0 on close + RDGST? / HTRST?
    mod_ctrl = _load("pica/keithley/k6517b/High_Resistance/RT_K6517B_L350_T_Control_GUI.py")
    monkeypatch.setattr(mod_ctrl.time, "sleep", lambda s: None)
    ls = FakeLakeShoreSession(model="MODEL350", temp=300.0, rdgst=32, htrst=1)
    ls_be = object.__new__(mod_ctrl.Lakeshore350_Backend)
    ls_be.instrument = ls
    assert ls_be.get_reading_status("A") == 32
    assert ls_be.get_heater_status(1) == 1
    ls_be.close()
    assert "RANGE 1,0" in ls.writes and "RAMP 1,0,0" in ls.writes

    # 2. RT_K6517B_L350_T_Sensing_GUI: RDGST? query
    mod_sens = _load("pica/keithley/k6517b/High_Resistance/RT_K6517B_L350_T_Sensing_GUI.py")
    ls_s = FakeLakeShoreSession(model="MODEL350", temp=300.0, rdgst=16)
    ls_s_be = object.__new__(mod_sens.Lakeshore350_Backend)
    ls_s_be.instrument = ls_s
    assert ls_s_be.get_reading_status("A") == 16
    assert "RDGST? A" in ls_s.queries

    # 3. IV_K6517B_L350_T_Control CLI: OUTMODE, pinned start_ramp, RAMP 1,0,0 on close
    mod_cli = _load(
        "pica/keithley/k6517b/High_Resistance/Instrument_Control/"
        "IV_K6517B_L350_T_Control_Instrument_Control.py"
    )
    monkeypatch.setattr(mod_cli.time, "sleep", lambda s: None)
    ls_c = FakeLakeShoreSession(model="MODEL350", temp=297.2)
    cli_ls = object.__new__(mod_cli.Lakeshore350)
    cli_ls.instrument = ls_c
    cli_ls.setup_heater(1, 1, 2)
    assert "OUTMODE 1,1,1,0" in ls_c.writes
    ls_c.writes.clear()
    cli_ls.start_ramp(1, 350.0, 3.0, heater_range="medium")
    assert ls_c.writes == ["RAMP 1,0,0", "SETP 1,297.200", "RAMP 1,1,3", "SETP 1,350.0", "RANGE 1,4"]
    ls_c.writes.clear()
    cli_ls.close()
    assert ls_c.writes == ["RANGE 1,0", "RAMP 1,0,0"]


# ---------------------------------------------------------------------------
# FINAL-B-019: Startup exceptions after initialize_instruments() always close
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "rel_path,gui_cls_name,kind",
    [
        ("pica/keithley/k6517b/Pyroelectricity/Pyroelectric_K6517B_L340_GUI.py", "PyroelectricAppGUI", "pyro"),
        ("pica/keithley/k6517b/Pyroelectricity/Pyroelectric_K6517B_L350_GUI.py", "PyroelectricAppGUI", "pyro"),
        ("pica/keithley/k6517b/High_Resistance/RT_K6517B_L350_T_Control_GUI.py", "Integrated_RT_GUI", "rt_ctrl"),
        ("pica/keithley/k6517b/High_Resistance/RT_K6517B_L350_T_Sensing_GUI.py", "Integrated_RT_GUI", "rt_sens"),
        ("pica/keithley/k6517b/High_Resistance/RT_K6517B_L340_T_Control_GUI.py", "Integrated_RT_GUI", "rt_ctrl"),
        ("pica/keithley/k6517b/High_Resistance/RT_K6517B_L340_T_Sensing_GUI.py", "Integrated_RT_GUI", "rt_sens"),
        ("pica/keithley/k6517b/High_Resistance/RT_K6517B_CC34_T_Sensing_GUI.py", "Integrated_RT_GUI", "cc34"),
    ],
)
def test_final_b_019_startup_csv_open_failure_closes_instruments(
    rel_path, gui_cls_name, kind, tmp_path, monkeypatch
):
    mod = _load(rel_path)
    monkeypatch.setattr(mod.messagebox, "showerror", lambda *a, **k: None)

    gui = object.__new__(getattr(mod, gui_cls_name))
    gui.root = MagicMock()
    gui.is_running = False
    gui.is_stabilizing = False
    gui.experiment_state = "idle"
    gui.measurement_thread = None
    gui.logs = []
    gui.log = gui.logs.append
    gui.file_location_path = str(tmp_path)
    gui.start_button = MagicMock()
    gui.stop_button = MagicMock()
    gui.sensor_cb = MagicMock()
    gui.heater_off_cb = MagicMock()
    gui._set_keep_awake = lambda on: None

    # Use an invalid path character so open() raises OSError after initialize_instruments()
    bad_name = "bad:sample*name?"
    gui.entries = {
        "Sample Name": _EntryStub(bad_name),
        "Start Temp": _EntryStub("300"),
        "End Temp": _EntryStub("310"),
        "Ramp Rate": _EntryStub("5"),
        "Rate": _EntryStub("5"),
        "Safety Cutoff": _EntryStub("320"),
        "Cutoff": _EntryStub("320"),
        "Source Voltage": _EntryStub("10"),
        "Delay": _EntryStub("0"),
    }
    gui.lakeshore_combobox = _EntryStub("GPIB0::12::INSTR")
    gui.keithley_combobox = _EntryStub("GPIB0::27::INSTR")
    gui.lakeshore_cb = _EntryStub("GPIB0::12::INSTR")
    gui.cryocon_cb = _EntryStub("GPIB0::23::INSTR")
    gui.keithley_cb = _EntryStub("GPIB0::27::INSTR")
    gui.input_var = _EntryStub("A")
    gui.sensor_var = _EntryStub("A")
    gui.heater_off_var = MagicMock(get=lambda: True)

    closed = []

    class _LS:
        MAX_CURRENT_CODES = {3: "1.0 A"}
        idn = "LSCI,MODEL340,1,1"
        control_input = "A"

        def get_heater_status(self):
            return 0, "No error"

    class _Be:
        RAMP_RANGE = 5
        MAX_CURRENT_CODES = {3: "1.0 A"}
        lakeshore_idn = "LSCI,MODEL340,1,1"
        control_input = "A"
        limits = {"sp_limit": 400.0, "max_current": 3, "max_range": 5}
        lakeshore = _LS()
        keithley = None

        def initialize_instruments(self, params):
            self.params = params

        def get_heater_status(self):
            return 0, "No error"

        def close_instruments(self):
            closed.append(True)
            return []

    gui.backend = _Be()

    # Force builtins.open to raise OSError for the CSV file regardless of OS filename rules
    real_open = builtins.open

    def fail_csv_open(file, *a, **k):
        if bad_name in str(file):
            raise OSError("invalid CSV filename")
        return real_open(file, *a, **k)

    monkeypatch.setattr(builtins, "open", fail_csv_open)

    gui.start_measurement()
    assert closed == [True], f"{rel_path}: instruments leaked after CSV open() failure!"
    assert gui.is_running is False


def test_final_b_019_l340_sensing_closes_lakeshore_on_wrong_idn(monkeypatch):
    mod = _load("pica/keithley/k6517b/High_Resistance/RT_K6517B_L340_T_Sensing_GUI.py")
    closed = []

    class _WrongModelLS:
        idn = "LSCI,MODEL350,1,1"

        def __init__(self, addr):
            pass

        def is_model_340(self):
            return False

        def close(self):
            closed.append(True)

    monkeypatch.setattr(mod, "Lakeshore340_Backend", _WrongModelLS)
    be = mod.Combined_Backend()
    with pytest.raises(RuntimeError, match="not a Lake Shore Model 340"):
        be.initialize_instruments({
            "lakeshore_visa": "GPIB0::12::INSTR",
            "keithley_visa": "GPIB0::27::INSTR",
            "source_voltage": 10.0,
            "delay": 0.0,
        })
    assert closed == [True]
    assert be.lakeshore is None


# ---------------------------------------------------------------------------
# FINAL-B-053 & FINAL-B-099: Signed current + overflow guards + resistance_nplc
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "rel_path",
    [
        "pica/keithley/k6517b/High_Resistance/Instrument_Control/IV_K6517B_Simple_Instrument_Control.py",
        "pica/keithley/k6517b/High_Resistance/Instrument_Control/IV_K6517B_L350_T_Control_Instrument_Control.py",
    ],
)
def test_final_b_053_cli_preserves_signed_current_and_filters_overflow(rel_path):
    mod = _load(rel_path)

    # Signed current preserved for negative applied voltage!
    r_neg, i_neg = mod.compute_current_from_resistance(-10.0, 1.0e9)
    assert r_neg == 1.0e9
    assert math.isclose(i_neg, -1.0e-8), f"Sign lost: got {i_neg}"

    # Positive applied voltage
    r_pos, i_pos = mod.compute_current_from_resistance(10.0, 1.0e9)
    assert r_pos == 1.0e9
    assert math.isclose(i_pos, 1.0e-8)

    # Overflow / None / non-finite -> NaN
    for raw in (None, 9.9e37, 9.91e37, -9.9e37, float("inf"), float("nan")):
        r, i = mod.compute_current_from_resistance(10.0, raw)
        assert math.isnan(r) and math.isnan(i)

    # Zero resistance -> (0.0, nan), not inf
    r0, i0 = mod.compute_current_from_resistance(10.0, 0.0)
    assert r0 == 0.0 and math.isnan(i0)

    # Range helper & bounds validation
    assert mod.source_range_for(50.0) == 100.0
    assert mod.source_range_for(-500.0) == 1000.0
    with pytest.raises(ValueError):
        mod.validate_source_voltage(1200.0)
    with pytest.raises(ValueError):
        mod.validate_source_voltage(float("nan"))


def test_final_b_099_iv_gui_sets_resistance_nplc(monkeypatch):
    mod = _load("pica/keithley/k6517b/High_Resistance/IV_K6517B_GUI.py")
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    monkeypatch.setattr(mod, "PYMEASURE_AVAILABLE", True)
    fake_k = FakeK6517B()
    monkeypatch.setattr(mod, "Keithley6517B", lambda addr, **kw: fake_k)

    be = mod.Keithley6517B_Backend()
    be.initialize_instruments({"keithley_visa": "GPIB1::27::INSTR", "max_abs_voltage": 250.0},
                              log=lambda m: None)
    assert fake_k.resistance_nplc == 1
    assert ":SOURce:VOLTage:RANGe 1000" in fake_k.writes
    be.close_instruments(log=lambda m: None)
