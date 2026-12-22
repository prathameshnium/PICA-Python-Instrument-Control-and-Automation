"""Regression tests for Wave 1-A audit fixes (2026-12-22).

Covers:
  - FINAL-A-001: Lakeshore350Controller.start_ramp() verified ramp sequence
    (RAMP 1,0,0 -> SETP pin -> RANGE -> RAMP 1,1,rate -> SETP target) and
    stabilise pre-SETP ramp disarm in K197A & SR830 L350 T_Control GUIs.
  - FINAL-A-002: Strict Model 350 IDN guard + RDGST?, HTRST?, OUTMODE/OUTMODE?,
    and RANGE/RANGE? readback verification across all 4 LS350 AC RT modules.
  - FINAL-A-006: Guaranteed ('done', reason) after _safe_shutdown() on every
    early Stop exit in _run_worker() across all 8 Lake Shore RT_AC_* GUIs.
  - FINAL-A-010: Main-thread channel_cb.get() in connect() across all 10
    RT_AC_* GUIs, and thread-safe self.log() marshalling via root.after(0, ...)
    in IV_K6221_DC_Sweep_GUI and the 5 non-CCR Delta_RT_* GUIs.
  - FINAL-A-082: Consistent CSV columns 5-6 (Compliance, Reading Status)
    between RT_K6221_K2182_L340_T_Sensing_GUI and L350_T_Sensing_GUI.

No hardware and no real Tk windows required.
"""

import csv
import importlib.util
import os
import queue
import sys
import threading
import types
from unittest.mock import MagicMock

import pytest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

L350_CONTROL_FILES = [
    "pica/keithley/k6221_k197a/RT_AC_K6221_K197A_L350_T_Control_GUI.py",
    "pica/lockin/sr830/RT_AC_K6221_SR830_L350_T_Control_GUI.py",
]

L350_SENSING_FILES = [
    "pica/keithley/k6221_k197a/RT_AC_K6221_K197A_L350_T_Sensing_GUI.py",
    "pica/lockin/sr830/RT_AC_K6221_SR830_L350_T_Sensing_GUI.py",
]

L340_CONTROL_FILES = [
    "pica/keithley/k6221_k197a/RT_AC_K6221_K197A_L340_T_Control_GUI.py",
    "pica/lockin/sr830/RT_AC_K6221_SR830_L340_T_Control_GUI.py",
]

L340_SENSING_FILES = [
    "pica/keithley/k6221_k197a/RT_AC_K6221_K197A_L340_T_Sensing_GUI.py",
    "pica/lockin/sr830/RT_AC_K6221_SR830_L340_T_Sensing_GUI.py",
]

CC34_SENSING_FILES = [
    "pica/keithley/k6221_k197a/RT_AC_K6221_K197A_CC34_T_Sensing_GUI.py",
    "pica/lockin/sr830/RT_AC_K6221_SR830_CC34_T_Sensing_GUI.py",
]

ALL_8_LS_RT_AC_FILES = (
    L350_CONTROL_FILES + L350_SENSING_FILES
    + L340_CONTROL_FILES + L340_SENSING_FILES
)

ALL_10_RT_AC_FILES = ALL_8_LS_RT_AC_FILES + CC34_SENSING_FILES

THREADSAFE_LOG_FILES = [
    ("pica/keithley/delta_mode/IV_K6221_DC_Sweep_GUI.py",
     "Passthrough_IV_GUI", "console"),
    ("pica/keithley/delta_mode/Delta_RT_K6221_K2182_CC34_Sensing_GUI.py",
     "MeasurementAppGUI", "console_widget"),
    ("pica/keithley/delta_mode/Delta_RT_K6221_K2182_L340_Sensing_GUI.py",
     "MeasurementAppGUI", "console_widget"),
    ("pica/keithley/delta_mode/Delta_RT_K6221_K2182_L340_T_Control_GUI.py",
     "Advanced_Delta_GUI", "console_widget"),
    ("pica/keithley/delta_mode/Delta_RT_K6221_K2182_L350_Sensing_GUI.py",
     "MeasurementAppGUI", "console_widget"),
    ("pica/keithley/delta_mode/Delta_RT_K6221_K2182_L350_T_Control_GUI.py",
     "Advanced_Delta_GUI", "console_widget"),
]


def _load(rel_path):
    abs_path = os.path.join(REPO_ROOT, rel_path)
    mod_name = "w1a_test_" + os.path.basename(rel_path)[:-3]
    if mod_name not in sys.modules:
        spec = importlib.util.spec_from_file_location(mod_name, abs_path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = mod
        spec.loader.exec_module(mod)
    return sys.modules[mod_name]


def _find_gui_class(mod):
    for obj in vars(mod).values():
        if isinstance(obj, type) and hasattr(obj, "_run_worker") and hasattr(obj, "_connect_worker"):
            return obj
    raise AssertionError(f"No RT_AC GUI class found in {mod.__name__}")


class FakeLS350Session:
    """Minimal Model 350 SCPI session for testing."""

    def __init__(self, idn="LSCI,MODEL350,LSA1234,1.5", temp="295.0",
                 rdgst="0", htrst="0", htr="12.5",
                 force_range_back=None, force_outmode_back=None):
        self.idn = idn
        self.temp = temp
        self.rdgst = rdgst
        self.htrst = htrst
        self.htr = htr
        self.range_val = 0
        self.outmode = (1, 1, 0)
        self.force_range_back = force_range_back
        self.force_outmode_back = force_outmode_back
        self.writes = []
        self.queries = []
        self.closed = False
        self.read_termination = None
        self.write_termination = None
        self.timeout = None

    def write(self, cmd):
        self.writes.append(cmd)
        head, _, rest = cmd.strip().partition(" ")
        args = [a.strip() for a in rest.split(",")] if rest else []
        if head == "RANGE" and len(args) == 2:
            self.range_val = int(args[1])
        elif head == "OUTMODE" and len(args) >= 4:
            self.outmode = (int(args[1]), int(args[2]), int(args[3]))

    def query(self, cmd):
        self.queries.append(cmd)
        c = cmd.strip()
        if c == "*IDN?":
            return self.idn
        if c.startswith("KRDG?"):
            return self.temp
        if c.startswith("RDGST?"):
            return self.rdgst
        if c.startswith("HTRST?"):
            return self.htrst
        if c.startswith("HTR?"):
            return self.htr
        if c.startswith("RANGE?"):
            val = self.range_val if self.force_range_back is None else self.force_range_back
            return str(val)
        if c.startswith("OUTMODE?"):
            if self.force_outmode_back is not None:
                return self.force_outmode_back
            return "%d,%d,%d" % self.outmode
        raise AssertionError(f"Unexpected LS350 query: {cmd!r}")

    def close(self):
        self.closed = True


def _patch_visa(monkeypatch, mod, session):
    fake_rm = types.SimpleNamespace(open_resource=lambda _addr: session)
    fake_visa = types.SimpleNamespace(ResourceManager=lambda: fake_rm)
    monkeypatch.setattr(mod, "pyvisa", fake_visa)
    monkeypatch.setattr(mod, "PYVISA_AVAILABLE", True)
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)


# -----------------------------------------------------------------------------
# FINAL-A-002: Strict Model 350 IDN + RDGST? / HTRST? / OUTMODE / RANGE?
# -----------------------------------------------------------------------------

@pytest.mark.parametrize("rel", L350_CONTROL_FILES + L350_SENSING_FILES)
def test_l350_idn_accepts_only_model_350(rel, monkeypatch):
    mod = _load(rel)
    assert mod.is_lakeshore_idn("LSCI,MODEL350,LSA1234,1.5") is True
    assert mod.is_lakeshore_idn("LSCI,MODEL 350,LSA1234,1.5") is True
    assert mod.is_lakeshore_idn("LSCI,MODEL340,340219,111196") is False
    assert mod.is_lakeshore_idn("LSCI,MODEL331,12345,1.0") is False
    assert mod.is_lakeshore_idn("Cryocon,34,204683,3.03A") is False
    assert mod.is_lakeshore_idn("") is False
    assert mod.is_lakeshore_idn(None) is False

    # Model 340 on bus must be rejected before any writes, with session closed.
    wrong = FakeLS350Session(idn="LSCI,MODEL340,340219,111196")
    _patch_visa(monkeypatch, mod, wrong)
    cls = getattr(mod, "Lakeshore350Controller", None) or getattr(mod, "Lakeshore350Monitor")
    with pytest.raises(ConnectionError, match="Model 350"):
        cls("GPIB1::12::INSTR", "A")
    assert wrong.writes == []
    assert wrong.closed is True


@pytest.mark.parametrize("rel", L350_CONTROL_FILES)
def test_l350_controller_prepare_outmode_and_range_readback(rel, monkeypatch):
    mod = _load(rel)
    sess = FakeLS350Session()
    _patch_visa(monkeypatch, mod, sess)
    ctl = mod.Lakeshore350Controller("GPIB1::12::INSTR", channel="B", output=1)
    ctl.prepare()

    assert "*RST" not in sess.writes
    assert "*CLS" in sess.writes
    assert "OUTMODE 1,1,2,0" in sess.writes  # channel B -> input 2
    assert "OUTMODE? 1" in sess.queries
    assert "RAMP 1,0,0" in sess.writes
    assert "RANGE 1,0" in sess.writes
    assert "RANGE? 1" in sess.queries

    # OUTMODE readback mismatch must raise
    bad_om = FakeLS350Session(force_outmode_back="0,1,0")
    _patch_visa(monkeypatch, mod, bad_om)
    ctl_bad = mod.Lakeshore350Controller("GPIB1::12::INSTR", channel="A", output=1)
    with pytest.raises(RuntimeError, match="OUTMODE 1,1,1,0 did not stick"):
        ctl_bad.prepare()

    # RANGE readback mismatch must raise
    bad_rng = FakeLS350Session(force_range_back=0)
    _patch_visa(monkeypatch, mod, bad_rng)
    ctl_rng = mod.Lakeshore350Controller("GPIB1::12::INSTR", channel="A", output=1)
    with pytest.raises(RuntimeError, match="RANGE 1,5 did not stick"):
        ctl_rng.set_heater_range("High")


# -----------------------------------------------------------------------------
# FINAL-A-001: Lakeshore350Controller.start_ramp() verified sequence & shutdown
# -----------------------------------------------------------------------------

@pytest.mark.parametrize("rel", L350_CONTROL_FILES)
def test_l350_start_ramp_pins_setpoint_before_arming_ramp(rel, monkeypatch):
    mod = _load(rel)
    sess = FakeLS350Session(temp="298.500", rdgst="0")
    _patch_visa(monkeypatch, mod, sess)
    ctl = mod.Lakeshore350Controller("GPIB1::12::INSTR", channel="A", output=1)

    # Cooling ramp (negative rate) uses abs(rate) and pins current T first.
    ctl.start_ramp(100.0, -2.5, "High", current_temperature=298.5)
    assert sess.writes == [
        "RAMP 1,0,0",
        "SETP 1,298.5000",
        "RANGE 1,5",
        "RAMP 1,1,2.5000",
        "SETP 1,100.0000",
    ]
    assert "RANGE? 1" in sess.queries

    # Out-of-range / NaN rates are rejected without any writes.
    before = len(sess.writes)
    for bad_rate in (0.0, 200.0, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            ctl.start_ramp(100.0, bad_rate, "High", current_temperature=298.5)
    assert len(sess.writes) == before

    # Sensor fault when current_temperature=None refuses to start ramp.
    sess.rdgst = "16"
    with pytest.raises(RuntimeError, match="RDGST"):
        ctl.start_ramp(100.0, 2.0, "High")
    assert len(sess.writes) == before

    # Shutdown turns heater OFF (RANGE 1,0) BEFORE RAMP 1,0,0 and verifies RANGE? 1.
    sess.writes.clear()
    sess.queries.clear()
    ctl.shutdown()
    assert sess.writes[:2] == ["RANGE 1,0", "RAMP 1,0,0"]
    assert "RANGE? 1" in sess.queries


@pytest.mark.parametrize("rel", L350_CONTROL_FILES)
def test_l350_stabilise_disarms_ramp_and_handles_rdgst_and_htrst(rel, monkeypatch):
    mod = _load(rel)
    gui_cls = _find_gui_class(mod)
    gui = object.__new__(gui_cls)
    gui.io_lock = threading.Lock()
    gui.data_queue = queue.Queue()
    gui.stop_requested = False
    gui.last_htr_error = 0
    gui.start_time = 0.0
    gui.params = {
        "frequency": 133.0,
        "current_peak": 1e-5,
        "settle": 0.1,
        "geometry": {"code": 0, "width": 0.0, "thickness": 0.0, "length": 0.0},
        "temperature": {
            "channel": "A", "heater_range": "High",
            "start_temp": 300.0, "end_temp": 310.0, "rate": 2.0,
            "cutoff": 320.0, "stabilise_window": 1.0, "interval": 0.1,
        },
    }

    calls = []
    # Stabilisation: 1 invalid reading (ignored), 1 heating step below target,
    # 1 stabilised reading, then 1 valid pin read, then 1 ramp point reaching end_temp.
    temp_seq = [(0.0, 16), (290.0, 0), (300.0, 0), (300.0, 0), (311.0, 0)]
    htrst_seq = [(0, "No error"), (1, "Heater open load"), (1, "Heater open load"), (1, "Heater open load")]

    class FakeThermo:
        channel = "A"
        output = 1

        def read_temperature_status(self):
            return temp_seq.pop(0)

        def read_heater_status(self):
            return htrst_seq.pop(0) if htrst_seq else (0, "No error")

        def read_heater_output(self):
            return 25.0

        def stop_ramp(self):
            calls.append("stop_ramp")

        def set_setpoint(self, t):
            calls.append(("set_setpoint", t))

        def set_heater_range(self, r):
            calls.append(("set_heater_range", r))

        def start_ramp(self, end_t, rate, hr, cur_t):
            calls.append(("start_ramp", end_t, rate, hr, cur_t))

        def shutdown(self):
            calls.append("thermo_shutdown")

    gui.thermometer = FakeThermo()
    gui.source = types.SimpleNamespace(output_off=lambda: calls.append("source_off"))
    gui._prepare_instruments = lambda: "test.dat"
    gui._apply_drive = lambda f, i: calls.append("apply_drive")
    gui._auto_functions = lambda first: False
    gui._sleep_interruptibly = lambda s: True
    gui._measure_point = lambda f, i: {"resistance": 100.0, "problems": []}
    gui._emit_point = lambda *a: calls.append("emit_point")

    gui._run_worker()

    # Pre-stabilisation heating step must disarm ramp BEFORE set_setpoint.
    idx_stop = calls.index("stop_ramp")
    idx_setp = calls.index(("set_setpoint", 300.0))
    idx_rng = calls.index(("set_heater_range", "High"))
    assert idx_stop < idx_setp < idx_rng
    # start_ramp received the verified pin temperature (300.0)
    assert ("start_ramp", 310.0, 2.0, "High", 300.0) in calls

    events = []
    while not gui.data_queue.empty():
        events.append(gui.data_queue.get_nowait())
    assert any(k == "bell" for k, _ in events)
    assert any(k == "log" and "HEATER ERROR" in v for k, v in events)
    assert events[-1] == ("done", "End temperature reached at 311.000 K.")


@pytest.mark.parametrize("rel", L350_CONTROL_FILES)
def test_l350_control_never_stops_on_bad_readings(rel):
    mod = _load(rel)
    gui_cls = _find_gui_class(mod)
    gui = object.__new__(gui_cls)
    gui.io_lock = threading.Lock()
    gui.data_queue = queue.Queue()
    gui.stop_requested = False
    gui.last_htr_error = 0
    gui.params = {
        "frequency": 133.0, "current_peak": 1e-5, "settle": 0.1,
        "geometry": {"code": 0, "width": 0.0, "thickness": 0.0, "length": 0.0},
        "temperature": {
            "channel": "A", "heater_range": "High",
            "start_temp": 300.0, "end_temp": 310.0, "rate": 2.0,
            "cutoff": 320.0, "stabilise_window": 1.0, "interval": 0.1,
        },
    }
    shutdown_called = []
    reads = [0]

    class FaultyThermo:
        channel = "A"
        output = 1

        def read_temperature_status(self):
            reads[0] += 1
            gui.stop_requested = reads[0] >= 50      # the operator's Stop
            return 0.0, 16  # underrange

        def read_heater_status(self):
            return 0, "No error"

        def shutdown(self):
            shutdown_called.append(True)

    gui.thermometer = FaultyThermo()
    gui.source = types.SimpleNamespace(output_off=lambda: None)
    gui._prepare_instruments = lambda: "test.dat"
    gui._sleep_interruptibly = lambda _s: True

    gui._run_worker()

    assert shutdown_called == [True]
    events = []
    while not gui.data_queue.empty():
        events.append(gui.data_queue.get_nowait())
    assert events[-1][0] == "done"
    assert reads[0] == 50
    assert "Aborted" not in str(events[-1][1])


@pytest.mark.parametrize("rel", L350_SENSING_FILES)
def test_l350_sensing_ignores_invalid_rdgst_for_stop_window(rel, monkeypatch):
    mod = _load(rel)
    # Verify read-only monitor helpers work
    sess = FakeLS350Session(temp="0.000", rdgst="16", htrst="0")
    sess.range_val = 3
    _patch_visa(monkeypatch, mod, sess)
    mon = mod.Lakeshore350Monitor("GPIB1::12::INSTR", "A")
    assert mon.read_temperature() == 0.0
    assert mon.read_status() == 16
    assert mon.read_heater_range() == 3
    assert mon.read_heater_status() == (0, "No error")
    assert sess.writes == []  # strictly read-only

    # In _run_worker(), a 0.000 K sample with RDGST?=16 must NOT trigger stop_low=5 K.
    gui_cls = _find_gui_class(mod)
    gui = object.__new__(gui_cls)
    gui.io_lock = threading.Lock()
    gui.data_queue = queue.Queue()
    gui.stop_requested = False
    gui.start_time = 0.0
    gui.params = {
        "frequency": 133.0, "current_peak": 1e-5, "settle": 0.1,
        "geometry": {"code": 0, "width": 0.0, "thickness": 0.0, "length": 0.0},
        "temperature": {"channel": "A", "interval": 0.1,
                        "stop_low": 5.0, "stop_high": 400.0},
    }
    reads = [(0.0, 16), (4.0, 0)]  # first invalid (must not stop), second valid <= stop_low
    emitted = []

    class FakeMon:
        channel = "A"

        def read_temperature(self):
            return reads[0][0]

        def read_status(self):
            return reads.pop(0)[1]

        def shutdown(self):
            pass

    gui.thermometer = FakeMon()
    gui.source = types.SimpleNamespace(output_off=lambda: None)
    gui._prepare_instruments = lambda: "test.dat"
    gui._apply_drive = lambda f, i: None
    gui._auto_functions = lambda first: False
    gui._sleep_interruptibly = lambda _s: True
    gui._measure_point = lambda f, i: {"resistance": 50.0, "problems": []}
    gui._emit_point = lambda pt, f, ip, ir, t: emitted.append((t, list(pt["problems"])))

    gui._run_worker()

    assert len(emitted) == 2
    assert any("RDGST? 16" in p for p in emitted[0][1])
    assert emitted[1][0] == 4.0
    events = []
    while not gui.data_queue.empty():
        events.append(gui.data_queue.get_nowait())
    assert events[-1][0] == "done"
    assert "4.000 K" in events[-1][1]


# -----------------------------------------------------------------------------
# FINAL-A-006: Early Stop during stabilise/settle ALWAYS posts ('done', ...)
#              after _safe_shutdown() in all 8 Lake Shore RT_AC_* GUIs
# -----------------------------------------------------------------------------

@pytest.mark.parametrize("rel", ALL_8_LS_RT_AC_FILES)
@pytest.mark.parametrize("stop_phase", ["stabilise", "settle1", "auto_stop", "settle2"])
def test_all_8_lakeshore_rt_ac_workers_always_post_done_after_shutdown(rel, stop_phase):
    is_control = "_T_Control_" in rel
    if stop_phase == "stabilise" and not is_control:
        pytest.skip("T_Sensing has no stabilisation loop")

    mod = _load(rel)
    gui_cls = _find_gui_class(mod)
    gui = object.__new__(gui_cls)
    gui.io_lock = threading.Lock()
    gui.data_queue = queue.Queue()
    gui.stop_requested = False
    gui.last_htr_error = 0
    gui.start_time = 0.0
    gui.params = {
        "frequency": 133.0, "current_peak": 1e-5, "settle": 1.0,
        "geometry": {"code": 0, "width": 0.0, "thickness": 0.0, "length": 0.0},
        "temperature": (
            {"channel": "A", "heater_range": "High", "start_temp": 300.0,
             "end_temp": 310.0, "rate": 2.0, "cutoff": 320.0,
             "stabilise_window": 1.0, "interval": 1.0}
            if is_control else
            {"channel": "A", "interval": 1.0, "stop_low": 5.0, "stop_high": 400.0}
        ),
    }

    order = []

    class FakeThermo:
        channel = "A"
        output = 1

        def read_temperature_status(self):
            return (290.0 if stop_phase == "stabilise" else 300.0), 0

        def read_temperature(self):
            return 300.0

        def read_status(self):
            return 0

        def read_heater_status(self):
            return 0, "No error"

        def stop_ramp(self):
            pass

        def set_setpoint(self, _t):
            pass

        def set_heater_range(self, _r):
            pass

        def start_ramp(self, *a):
            order.append("start_ramp")

        def shutdown(self):
            order.append("shutdown")

    gui.thermometer = FakeThermo()
    gui.source = types.SimpleNamespace(output_off=lambda: order.append("source_off"))
    gui._prepare_instruments = lambda: "test.dat"
    gui._apply_drive = lambda f, i: order.append("apply_drive")
    gui._measure_point = lambda f, i: (order.append("measure"), {"resistance": 1.0, "problems": []})[1]

    sleep_calls = [0]

    def fake_sleep(_s):
        sleep_calls[0] += 1
        if stop_phase == "stabilise":
            gui.stop_requested = True
            return False
        if stop_phase == "settle1" and sleep_calls[0] == 1:
            gui.stop_requested = True
            return False
        if stop_phase == "settle2" and sleep_calls[0] == 2:
            gui.stop_requested = True
            return False
        return True

    def fake_auto(_first):
        if stop_phase == "auto_stop":
            gui.stop_requested = True
            return False
        return stop_phase == "settle2"

    gui._sleep_interruptibly = fake_sleep
    gui._auto_functions = fake_auto

    real_put = gui.data_queue.put

    def spy_put(item):
        if item[0] in ("done", "failed"):
            order.append(("queue", item[0]))
        real_put(item)

    gui.data_queue.put = spy_put

    gui._run_worker()

    # Must NEVER start ramp or measure after Stop, MUST shut down BEFORE 'done'.
    assert "start_ramp" not in order
    assert "measure" not in order
    assert ("queue", "done") in order
    assert order.index("source_off") < order.index(("queue", "done"))
    assert order.index("shutdown") < order.index(("queue", "done"))

    events = []
    while not gui.data_queue.empty():
        events.append(gui.data_queue.get_nowait())
    assert events[-1] == ("done", "Stopped.")


# -----------------------------------------------------------------------------
# FINAL-A-010 (Part A): All 10 RT_AC_* GUIs read channel_cb on main thread
# -----------------------------------------------------------------------------

@pytest.mark.parametrize("rel", ALL_10_RT_AC_FILES)
def test_all_10_rt_ac_connect_passes_channel_without_offthread_tk_call(rel, monkeypatch):
    mod = _load(rel)
    gui_cls = _find_gui_class(mod)
    gui = object.__new__(gui_cls)
    gui.io_lock = threading.Lock()
    gui.action_queue = queue.Queue()
    gui.connect_button = MagicMock()
    gui.log = MagicMock()
    gui.source_cb = types.SimpleNamespace(get=lambda: "GPIB0::13::INSTR")
    gui.detector_cb = types.SimpleNamespace(get=lambda: "GPIB0::8::INSTR")
    gui.thermometer_cb = types.SimpleNamespace(get=lambda: "GPIB0::12::INSTR")

    channel_reads = []
    gui.channel_cb = types.SimpleNamespace(
        get=lambda: (channel_reads.append(threading.current_thread() is threading.main_thread()), "C")[1]
    )

    spawned = []

    class FakeThread:
        def __init__(self, target, args=(), daemon=True):
            spawned.append((target, args))

        def start(self):
            pass

    real_thread_cls = threading.Thread
    monkeypatch.setattr(mod.threading, "Thread", FakeThread)
    gui.connect()
    monkeypatch.setattr(mod.threading, "Thread", real_thread_cls)

    assert channel_reads == [True]
    assert len(spawned) == 1
    target, args = spawned[0]
    assert target == gui._connect_worker
    assert args == (["GPIB0::13::INSTR", "GPIB0::8::INSTR", "GPIB0::12::INSTR"], "C")

    # Now run _connect_worker on a real background thread with channel_cb poisoned
    # so any off-thread Tk access raises immediately.
    gui.channel_cb = types.SimpleNamespace(
        get=lambda: (_ for _ in ()).throw(AssertionError("off-thread channel_cb.get()!"))
    )
    captured_channel = []

    class FakeDev:
        def __init__(self, addr, ch=None):
            self.address = addr
            if ch is not None:
                captured_channel.append(ch)
                self.channel = ch
            self.idn = "FAKE"

        def close(self):
            pass

    monkeypatch.setattr(mod, "K6221WaveSource", FakeDev)
    if hasattr(mod, "SR830Lockin"):
        monkeypatch.setattr(mod, "SR830Lockin", FakeDev)
    else:
        monkeypatch.setattr(mod, "Keithley197AMeter", FakeDev)
    for thermo_name in ("Lakeshore350Controller", "Lakeshore350Monitor",
                        "Lakeshore340Controller", "Lakeshore340Monitor",
                        "Cryocon34Monitor"):
        if hasattr(mod, thermo_name):
            monkeypatch.setattr(mod, thermo_name, FakeDev)

    worker_exc = []

    def run_bg():
        try:
            gui._connect_worker(*args)
        except BaseException as exc:
            worker_exc.append(exc)

    t = threading.Thread(target=run_bg)
    t.start()
    t.join(timeout=5.0)

    assert not worker_exc, worker_exc
    assert captured_channel == ["C"]
    item = gui.action_queue.get_nowait()
    assert item[0] == "ok"


# -----------------------------------------------------------------------------
# FINAL-A-010 (Part B): Thread-safe self.log() in IV_K6221_DC_Sweep & 5 Delta GUIs
# -----------------------------------------------------------------------------

@pytest.mark.parametrize("rel,cls_name,console_attr", THREADSAFE_LOG_FILES)
def test_log_marshals_off_thread_calls_via_root_after(rel, cls_name, console_attr):
    mod = _load(rel)
    cls = getattr(mod, cls_name)
    gui = object.__new__(cls)
    if hasattr(cls, "CONSOLE_MAX_LINES"):
        gui.CONSOLE_MAX_LINES = 500

    scheduled = []
    console_calls = []

    class ThreadCheckedConsole:
        def config(self, **_kw):
            assert threading.current_thread() is threading.main_thread(), "off-thread console.config!"

        def insert(self, _pos, text):
            assert threading.current_thread() is threading.main_thread(), "off-thread console.insert!"
            console_calls.append(text)

        def index(self, _spec):
            return "1.0"

        def delete(self, *_a):
            pass

        def see(self, _pos):
            assert threading.current_thread() is threading.main_thread(), "off-thread console.see!"

    class FakeRoot:
        def after(self, delay, fn, *args):
            scheduled.append((delay, fn, args))

    gui.root = FakeRoot()
    setattr(gui, console_attr, ThreadCheckedConsole())

    # 1. Main-thread call writes synchronously without scheduling root.after
    gui.log("main-thread message")
    assert len(scheduled) == 0
    assert len(console_calls) == 1 and "main-thread message" in console_calls[0]

    # 2. Worker-thread call does NOT touch console directly; queues via root.after(0, ...)
    worker_errors = []

    def bg_log():
        try:
            gui.log("worker-thread message")
        except BaseException as exc:
            worker_errors.append(exc)

    t = threading.Thread(target=bg_log)
    t.start()
    t.join(timeout=5.0)

    assert not worker_errors, worker_errors
    assert len(console_calls) == 1  # untouched from worker thread
    assert len(scheduled) == 1
    delay, fn, args = scheduled[0]
    assert delay == 0
    # Execute scheduled callback on main thread -> appends to console cleanly
    fn(*args)
    assert len(console_calls) == 2 and "worker-thread message" in console_calls[1]


# -----------------------------------------------------------------------------
# FINAL-A-082: Consistent CSV columns 5-6 in RT_K6221_K2182 L340 vs L350 Sensing
# -----------------------------------------------------------------------------

@pytest.mark.parametrize("rel,status_col,is_l340", [
    ("pica/keithley/k6221_2182/RT_K6221_K2182_L340_T_Sensing_GUI.py",
     "LS340 Reading Status", True),
    ("pica/keithley/k6221_2182/RT_K6221_K2182_L350_T_Sensing_GUI.py",
     "LS350 Reading Status", False),
])
def test_rt_k6221_k2182_sensing_csv_columns_5_and_6_aligned(rel, status_col, is_l340, tmp_path):
    mod = _load(rel)
    gui = object.__new__(mod.VT_GUI_Passive)
    gui.root = MagicMock()
    gui.canvas = MagicMock()
    gui.ax_main = MagicMock()
    gui.line_main = MagicMock()
    gui.log = MagicMock()
    gui.set_ui_state = lambda running: setattr(gui, "is_running", running)
    gui.is_running = False
    gui.data_storage = {"temperature": [], "voltage": [], "resistance": []}
    gui.params = {
        "name": "SampleX", "save_path": str(tmp_path), "ls_visa": "GPIB0::12::INSTR",
        "k6221_visa": "GPIB0::13::INSTR", "k2182_visa": "GPIB0::7::INSTR",
        "current_ma": 1.0, "compliance_v": 10.0, "delay_s": 1.0,
        "sensor": "A", "heater_off": True,
        "enable_lpas": False, "enable_dfil": True,
    }
    gui._validate_and_get_params = lambda: dict(gui.params)

    class FakeBackend:
        lakeshore_idn = "LSCI,MODEL340,1,1" if is_l340 else "LSCI,MODEL350,1,1"
        last_compliance_tripped = True

        def connect(self, *_a):
            pass

        def configure_instruments(self, *_a, **_kw):
            return {}

        def get_reading_status(self):
            return 32

        def get_measurement(self, *_a):
            return (150.0, 2.5e-3, 32) if is_l340 else (150.0, 2.5e-3)

        def shutdown(self, **_kw):
            pass

    gui.backend = FakeBackend()
    gui.start_experiment()
    gui._experiment_loop()

    with open(gui.data_filepath, newline="", encoding="utf-8") as fh:
        rows = [r for r in csv.reader(fh) if r and not r[0].startswith("#")]

    assert rows[0] == [
        "Temperature (K)", "Voltage (V)", "Resistance (Ohm)",
        "Elapsed Time (s)", "Compliance", status_col,
    ]
    assert rows[1][4] == "1"   # Compliance = tripped
    assert rows[1][5] == "32"  # Reading Status = 32


# -----------------------------------------------------------------------------
# L350 rewrite/audit markers preserved
# -----------------------------------------------------------------------------

def test_l350_markers_preserved_and_added():
    expected_markers = {
        "pica/keithley/k6221_k197a/RT_AC_K6221_K197A_L350_T_Control_GUI.py":
            "AUDIT-FIX-2026-12-22",
        "pica/keithley/k6221_k197a/RT_AC_K6221_K197A_L350_T_Sensing_GUI.py":
            "AUDIT-FIX-2026-12-22",
        "pica/lockin/sr830/RT_AC_K6221_SR830_L350_T_Control_GUI.py":
            "VOLTAGE_ISRC_CODES",
        "pica/lockin/sr830/RT_AC_K6221_SR830_L350_T_Sensing_GUI.py":
            "VOLTAGE_ISRC_CODES",
        "pica/keithley/delta_mode/Delta_RT_K6221_K2182_L350_Sensing_GUI.py":
            "issue #53 H",
        "pica/keithley/delta_mode/Delta_RT_K6221_K2182_L350_T_Control_GUI.py":
            "configure_delta_filters",
    }
    for rel, marker in expected_markers.items():
        text = open(os.path.join(REPO_ROOT, rel), encoding="utf-8").read()
        assert marker in text, (rel, marker)
