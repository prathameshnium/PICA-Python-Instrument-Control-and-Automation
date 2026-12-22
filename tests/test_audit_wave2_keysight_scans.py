"""Wave 2 Keysight E4980A audit regression suite (22 Dec 2026).

Covers all verified Wave 2-A fixes across the 10 Keysight modules:
  - FINAL-C-01: Stabilization SAFETY_KILL_TEMP_K (350 K) check, Start temp
                bounds (0 < start < end < cutoff <= 350 K), L340 consecutive
                invalid RDGST? abort limit, L340 prepare_loop() RANGE 0
                before and after CSET.
  - FINAL-C-02: Isolated try/except steps in LCR_Backend.close_instrument()
                across all 9 scan modules so :BIAS:STAT OFF is never skipped.
  - FINAL-C-03: Overflow-safe calculate_impedance_parameters(), all raw
                instrument data preserved in files & plots (never masked),
                clear warnings on status != 0 or overload (+/-9.9E37), and
                :FETC? Status flags saved cleanly to disk.
  - FINAL-C-04: Confirmed kill tracking (kill_heater_confirmed) across all 5
                non-CCR T-scans, honest unconfirmed CRITICAL warnings, and
                close-time kill retry in all 3 Passive T-scans.
  - FINAL-C-05: Strict MODEL350 *IDN? matching (never matching Model 340 via
                'LSCI' or serial '350'), close-and-raise on mismatch, and
                removal of unsafe found[0] combobox fallback.
  - FINAL-C-09: Thread-safe queued backend logger in Passive_CC34_E4980A and
                data_queue drain on start_sweep in Frequency_Scan_E4980A.
  - FINAL-C-11: Correction_OpenShort_E4980A _on_closing() busy guard before
                cancelling _poll_id with separate _force_close_armed flag,
                plus DC bias disabled in apply_settings().
  - Scroll bleed: TCombobox/TSpinbox <MouseWheel>/<Button-4>/<Button-5> unbind
                  across all 10 files.

Hardware-free and Tk-window-free.
"""

import contextlib
import importlib.util
import inspect
import io
import math
import os
import queue
import sys
import threading
import types
from collections import deque
from unittest.mock import MagicMock

import matplotlib
matplotlib.use("Agg")
import pytest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

KEYSIGHT_DIR = os.path.join(REPO_ROOT, "pica", "keysight")

ALL_10_FILES = [
    "Temprature_Scan_E4980A_GUI.py",
    "Temprature_Scan_L340_E4980A_GUI.py",
    "Temprature_Scan_Passive_E4980A_GUI.py",
    "Temprature_Scan_Passive_L340_E4980A_GUI.py",
    "Temprature_Scan_Passive_CC34_E4980A_GUI.py",
    "Time_Scan_Dielectric_E4980A_GUI.py",
    "Step_Frequency_Scan_E4980A_GUI.py",
    "Step_Frequency_Scan_L340_E4980A_GUI.py",
    "Frequency_Scan_E4980A_GUI.py",
    "Correction_OpenShort_E4980A_GUI.py",
]

NINE_SCAN_FILES = [f for f in ALL_10_FILES if f != "Correction_OpenShort_E4980A_GUI.py"]

FIVE_TSCAN_FILES = [
    "Temprature_Scan_E4980A_GUI.py",
    "Temprature_Scan_L340_E4980A_GUI.py",
    "Temprature_Scan_Passive_E4980A_GUI.py",
    "Temprature_Scan_Passive_L340_E4980A_GUI.py",
    "Temprature_Scan_Passive_CC34_E4980A_GUI.py",
]

THREE_PASSIVE_FILES = [
    "Temprature_Scan_Passive_E4980A_GUI.py",
    "Temprature_Scan_Passive_L340_E4980A_GUI.py",
    "Temprature_Scan_Passive_CC34_E4980A_GUI.py",
]

L350_FROZEN_ORIGINALS = [
    "Temprature_Scan_E4980A_GUI.py",
    "Temprature_Scan_Passive_E4980A_GUI.py",
    "Step_Frequency_Scan_E4980A_GUI.py",
]

_MOD_CACHE = {}


def _load(filename):
    if filename not in _MOD_CACHE:
        alias = "w2a_test_" + os.path.splitext(filename)[0]
        spec = importlib.util.spec_from_file_location(
            alias, os.path.join(KEYSIGHT_DIR, filename)
        )
        mod = importlib.util.module_from_spec(spec)
        sys.modules[alias] = mod
        spec.loader.exec_module(mod)
        _MOD_CACHE[filename] = mod
    return _MOD_CACHE[filename]


def _src(filename):
    with open(os.path.join(KEYSIGHT_DIR, filename), encoding="utf-8") as fh:
        return fh.read()


class _FakeCombo(dict):
    def __init__(self):
        super().__init__()
        self.value = "<unset>"

    def set(self, val):
        self.value = val

    def get(self):
        return self.value


class _FakeEntry:
    def __init__(self, val):
        self._val = val

    def get(self, *_a):
        return self._val


class _FakeVar:
    def __init__(self, val):
        self._val = val

    def get(self):
        return self._val

    def set(self, val):
        self._val = val


# ===========================================================================
# 1. FINAL-C-01: Stabilization 350 K kill, Start temp bounds, L340 RDGST & CSET
# ===========================================================================

@pytest.mark.parametrize("filename", [
    "Temprature_Scan_E4980A_GUI.py",
    "Temprature_Scan_L340_E4980A_GUI.py",
])
def test_final_c01_stabilization_enforces_safety_kill_at_350k(filename, monkeypatch):
    mod = _load(filename)
    monkeypatch.setattr(mod.time, "sleep", lambda *_: None)
    gui = object.__new__(mod.Integrated_CT_GUI)
    gui.is_stabilizing = True
    gui.is_running = False
    gui.stop_event = threading.Event()
    gui.data_queue = queue.Queue()
    gui._last_htr_error = 0

    ls = MagicMock()
    ls.get_temperature.return_value = 355.0
    ls.get_reading_status.return_value = (0, "")
    ls.get_heater_status.return_value = (0, "No error")
    ls.instrument.query.return_value = "0"

    be = mod.Combined_Backend()
    be.lakeshore = ls
    be.params = {
        "start_temp": 300.0,
        "end_temp": 320.0,
        "cutoff": 340.0,
        "rate": 2.0,
        "delay": 0.0,
        "sensor": "A",
    }
    gui.backend = be
    gui.frequencies = [1000.0]

    gui._measurement_worker()

    assert gui.is_stabilizing is False
    assert gui.is_running is False
    assert be.kill_heater_confirmed is True
    if "L340" in filename:
        ls.heater_off.assert_called_once()
        ls.start_ramp.assert_not_called()
    else:
        ls.set_heater_range.assert_called_once_with(1, "off")
        ls.setup_ramp.assert_not_called()
    msgs = []
    while not gui.data_queue.empty():
        msgs.append(gui.data_queue.get_nowait())
    assert "CUTOFF" in msgs


@pytest.mark.parametrize("filename", [
    "Temprature_Scan_E4980A_GUI.py",
    "Temprature_Scan_L340_E4980A_GUI.py",
])
@pytest.mark.parametrize("start_t,end_t,cutoff_t", [
    ("0", "200", "300"),
    ("-5", "200", "300"),
    ("350", "360", "370"),
    ("300", "340", "351"),
    ("300", "350", "350"),
    ("nan", "300", "340"),
    ("80", "inf", "340"),
])
def test_final_c01_start_rejects_out_of_bounds_temperatures(
    filename, start_t, end_t, cutoff_t, tmp_path, monkeypatch
):
    mod = _load(filename)
    shown = []
    monkeypatch.setattr(mod.messagebox, "showerror", lambda t, m: shown.append(m))

    gui = object.__new__(mod.Integrated_CT_GUI)
    gui.backend = MagicMock()
    gui.backend.SAFETY_KILL_TEMP_K = 350.0
    gui.log = MagicMock()
    gui.file_location_path = str(tmp_path)
    gui.freq_text = _FakeEntry("1000, 2000")
    gui.entries = {
        "Sample Name": _FakeEntry("S1"),
        "Start Temp": _FakeEntry(start_t),
        "End Temp": _FakeEntry(end_t),
        "Rate": _FakeEntry("2.0"),
        "Cutoff": _FakeEntry(cutoff_t),
        "AC Bias": _FakeEntry("1.0"),
        "DC Bias": _FakeEntry("0.0"),
        "Delay": _FakeEntry("0.1"),
    }
    gui.aper_combobox = _FakeEntry("MED")
    gui.var_alc = _FakeVar(False)
    gui.var_corr = _FakeVar(False)
    gui.cable_len_combobox = _FakeEntry("1")
    gui.sensor_combobox = _FakeEntry("A")
    gui.lakeshore_cb = _FakeEntry("GPIB0::12::INSTR")
    gui.lcr_cb = _FakeEntry("GPIB0::17::INSTR")

    gui.start_measurement()
    gui.backend.initialize_instruments.assert_not_called()
    assert shown, "expected error dialog on invalid temperature bounds"


def test_final_c01_l340_prepare_loop_range0_before_and_after_cset(monkeypatch):
    mod = _load("Temprature_Scan_L340_E4980A_GUI.py")
    monkeypatch.setattr(mod.time, "sleep", lambda *_: None)

    traffic = []

    class _FakeInst:
        def write(self, cmd):
            traffic.append(("write", cmd))

        def query(self, cmd):
            traffic.append(("query", cmd))
            return {
                "CSET? 1": "A,1,1,0",
                "CMODE? 1": "1",
                "RANGE?": "0",
                "CLIMIT? 1": "350,0,0,3,5",
            }[cmd]

    ls = object.__new__(mod.Lakeshore340_Backend)
    ls.instrument = _FakeInst()
    ls.prepare_loop("A")

    cset_idx = traffic.index(("write", "CSET 1,A,1,1"))
    assert traffic.index(("write", "RANGE 0")) < cset_idx
    after = traffic[cset_idx:]
    assert ("write", "RANGE 0") in after
    assert after.index(("query", "RANGE?")) > after.index(("write", "RANGE 0"))


def test_final_c01_l340_heater_off_still_runs_range0_if_ramp_fails(monkeypatch):
    mod = _load("Temprature_Scan_L340_E4980A_GUI.py")
    monkeypatch.setattr(mod.time, "sleep", lambda *_: None)

    writes = []

    class _FakeInst:
        def write(self, cmd):
            writes.append(cmd)
            if cmd == "RAMP 1,0,0":
                raise OSError("transient RAMP timeout")

        def query(self, cmd):
            return "0"

    ls = object.__new__(mod.Lakeshore340_Backend)
    ls.instrument = _FakeInst()
    with pytest.raises(OSError):
        ls.heater_off()
    assert "RANGE 0" in writes


def test_final_c01_l340_consecutive_invalid_rdgst_aborts_with_heater_off(monkeypatch):
    mod = _load("Temprature_Scan_L340_E4980A_GUI.py")
    monkeypatch.setattr(mod.time, "sleep", lambda *_: None)

    # 1) Stabilization loop aborts on 10 consecutive invalid RDGST? readings
    gui = object.__new__(mod.Integrated_CT_GUI)
    gui.is_stabilizing = True
    gui.is_running = False
    gui.stop_event = MagicMock()
    gui.stop_event.is_set.return_value = False
    gui.stop_event.wait.return_value = False
    gui.data_queue = queue.Queue()
    gui._last_htr_error = 0

    ls = MagicMock()
    ls.get_temperature.return_value = 100.0
    ls.get_reading_status.return_value = (1, "invalid reading")
    ls.get_heater_status.return_value = (0, "No error")

    be = mod.Combined_Backend()
    be.lakeshore = ls
    be.params = {
        "start_temp": 100.0,
        "end_temp": 200.0,
        "cutoff": 300.0,
        "rate": 2.0,
        "delay": 0.0,
        "sensor": "A",
    }
    gui.backend = be
    gui.frequencies = [1000.0]

    gui._measurement_worker()
    ls.heater_off.assert_called()
    items = []
    while not gui.data_queue.empty():
        items.append(gui.data_queue.get_nowait())
    errs = [
        x[1] if (isinstance(x, tuple) and len(x) >= 2 and x[0] == "ERROR" and isinstance(x[1], RuntimeError))
        else x
        for x in items
        if isinstance(x, RuntimeError)
        or (isinstance(x, tuple) and len(x) >= 2 and x[0] == "ERROR" and isinstance(x[1], RuntimeError))
    ]
    assert errs and "consecutive invalid readings" in str(errs[0])

    # 2) Measurement loop tolerates a single flagged reading, aborts after 10
    gui2 = object.__new__(mod.Integrated_CT_GUI)
    gui2.is_stabilizing = False
    gui2.is_running = True
    gui2.stop_event = threading.Event()
    gui2.data_queue = queue.Queue()
    gui2._last_htr_error = 0
    gui2.frequencies = [1000.0]

    ls2 = MagicMock()
    ls2.get_temperature.return_value = 150.0
    ls2.get_heater_status.return_value = (0, "No error")
    ls2.range_code.return_value = 5

    be2 = MagicMock()
    be2.lakeshore = ls2
    be2.params = be.params
    calls = {"n": 0}

    def fake_sweep(freqs, delay, stop_event=None):
        calls["n"] += 1
        return {
            "heater": 50.0,
            "heater_status": (0, "No error"),
            "points": [(150.0, 1000.0, 100.0, -200.0, 0)],
            "tstatus": [(32, "temp overrange")],
            "last_valid_temp": None,
            "killed": False,
        }

    be2.measure_frequency_sweep.side_effect = fake_sweep
    gui2.backend = be2
    gui2._measurement_worker()

    assert calls["n"] == gui2.MAX_CONSECUTIVE_INVALID_READINGS == 10
    ls2.heater_off.assert_called()
    items2 = []
    while not gui2.data_queue.empty():
        items2.append(gui2.data_queue.get_nowait())
    errs2 = [
        x[1] if (isinstance(x, tuple) and len(x) >= 2 and x[0] == "ERROR" and isinstance(x[1], RuntimeError))
        else x
        for x in items2
        if isinstance(x, RuntimeError)
        or (isinstance(x, tuple) and len(x) >= 2 and x[0] == "ERROR" and isinstance(x[1], RuntimeError))
    ]
    assert errs2 and "consecutive invalid readings" in str(errs2[0])


# ===========================================================================
# 2. FINAL-C-02: Isolated close_instrument() across all 9 E4980A scan modules
# ===========================================================================

@pytest.mark.parametrize("filename", NINE_SCAN_FILES)
def test_final_c02_close_instrument_never_skips_bias_stat_off(filename, monkeypatch):
    mod = _load(filename)
    monkeypatch.setattr(mod.time, "sleep", lambda *_: None)

    # Case A: :BIAS:VOLT? timeout inside safe_ramp_dc_bias -> fallback :BIAS:VOLT 0 + :BIAS:STAT OFF
    class _TimeoutBiasQuery:
        def __init__(self, fail_volt0=False):
            self.writes = []
            self.closed = False
            self.fail_volt0 = fail_volt0

        def query(self, cmd):
            if cmd == ":BIAS:VOLT?":
                raise TimeoutError("VI_ERROR_TMO on :BIAS:VOLT?")
            return "0"

        def write(self, cmd):
            self.writes.append(cmd)
            if self.fail_volt0 and cmd == ":BIAS:VOLT 0":
                raise TimeoutError("VI_ERROR_TMO on :BIAS:VOLT 0")

        def close(self):
            self.closed = True

    inst = _TimeoutBiasQuery(fail_volt0=False)
    lcr = object.__new__(mod.LCR_Backend)
    lcr.instrument = inst
    lcr.has_opt001 = True
    lcr.close_instrument()

    assert ":BIAS:VOLT 0" in inst.writes
    assert ":BIAS:STAT OFF" in inst.writes
    assert inst.writes.index(":BIAS:VOLT 0") < inst.writes.index(":BIAS:STAT OFF")
    assert inst.closed is True
    assert lcr.instrument is None

    # Case B: BOTH :BIAS:VOLT? and :BIAS:VOLT 0 fail -> :BIAS:STAT OFF STILL runs
    inst2 = _TimeoutBiasQuery(fail_volt0=True)
    lcr2 = object.__new__(mod.LCR_Backend)
    lcr2.instrument = inst2
    lcr2.has_opt001 = True
    lcr2.close_instrument()

    assert ":BIAS:STAT OFF" in inst2.writes
    assert inst2.closed is True
    assert lcr2.instrument is None


# ===========================================================================
# 3. FINAL-C-03: Overload-safe math, raw data preserved, Status saved + warned
# ===========================================================================

@pytest.mark.parametrize("filename", NINE_SCAN_FILES)
def test_final_c03_calc_never_crashes_and_preserves_raw_rx(filename):
    mod = _load(filename)
    if hasattr(mod, "calculate_impedance_parameters"):
        calc_fn = mod.calculate_impedance_parameters
    elif hasattr(mod, "Integrated_CT_GUI"):
        calc_fn = lambda f, R, X: mod.Integrated_CT_GUI.calculate_impedance_parameters(None, f, R, X)
    elif hasattr(mod, "CombinedGUI"):
        calc_fn = lambda f, R, X: mod.CombinedGUI.calculate_impedance_parameters(None, f, R, X)
    else:
        calc_fn = lambda f, R, X: mod.LCR_Freq_GUI.calculate_impedance_parameters(None, f, R, X)

    for R, X in (
        (9.9e37, 9.9e37),
        (-9.9e37, 9.9e37),
        (1e200, -1e200),
        (1e308, 0.0),
        (0.0, 0.0),
        (1e3, -2e5),
    ):
        vals = calc_fn(1000.0, R, X)
        assert len(vals) == 18
        # Raw X (index 10) and Raw R (index 11) must NEVER be masked/discarded
        assert vals[10] == X
        assert vals[11] == R


@pytest.mark.parametrize("filename", [
    "Step_Frequency_Scan_E4980A_GUI.py",
    "Step_Frequency_Scan_L340_E4980A_GUI.py",
])
def test_final_c03_step_freq_saves_status_column_and_keeps_raw_overload(filename, tmp_path):
    mod = _load(filename)
    assert mod.LCR_Backend.DATA_HEADER.endswith("\tStatus")
    assert len(mod.LCR_Backend.DATA_HEADER.split("\t")) == 21

    gui = object.__new__(mod.CombinedGUI)
    gui.save_dir = str(tmp_path)
    gui.lcr_params = {
        "sample_name": "OVTest",
        "ac_bias": 1.0,
        "dc_bias": 0.0,
        "aper": "MED",
        "delay": 0.0,
    }
    gui.sweep_frequencies = [1000.0, 2000.0]
    gui.is_running = True
    gui._paused = False
    gui._skip_requested = False
    gui._worker_phase = None
    gui.gui_queue = queue.Queue()
    gui.cmd_queue = queue.Queue()
    gui._process_cmd_queue = lambda: False
    gui._log_temperature_point = lambda target, measuring_flag: None
    gui.lcr_backend = MagicMock()
    gui.lcr_backend.DATA_HEADER = mod.LCR_Backend.DATA_HEADER
    gui.lcr_backend.perform_measurement.side_effect = [
        (1e3, -2e5, 0),
        (9.9e37, 9.9e37, 1),
    ]

    gui._run_frequency_sweep(300.0, 0, 2)

    files = [f for f in os.listdir(tmp_path) if f.endswith("_FreqScan.txt")]
    assert len(files) == 1
    lines = open(os.path.join(tmp_path, files[0]), encoding="utf-8").read().splitlines()
    assert lines[1] == mod.LCR_Backend.DATA_HEADER
    row0 = lines[2].split("\t")
    row1 = lines[3].split("\t")
    assert len(row0) == 21 and row0[-1] == "0"
    assert len(row1) == 21 and row1[-1] == "1"
    # Raw overload values preserved (never replaced with NaN)
    assert float(row1[11]) == pytest.approx(9.9e37, rel=1e-5)
    assert float(row1[12]) == pytest.approx(9.9e37, rel=1e-5)

    logs = []
    while not gui.gui_queue.empty():
        msg = gui.gui_queue.get_nowait()
        if msg.get("type") == "log":
            logs.append(msg["text"])
    assert any("OVERLOAD" in m and "status 1" in m for m in logs), logs


@pytest.mark.parametrize("filename", FIVE_TSCAN_FILES)
def test_final_c03_tscan_preserves_raw_19col_and_writes_status_flags(filename, tmp_path):
    mod = _load(filename)
    gui = object.__new__(mod.Integrated_CT_GUI)
    gui.logs = []
    gui.log = gui.logs.append
    gui.file_location_path = str(tmp_path)
    gui.frequencies = [1000.0]
    gui.freq_filepaths = {}
    gui.t_log_path = None
    gui.status_log_path = None
    gui._pending_rows = deque()
    gui._write_error_logged = False
    gui.var_plot_thin = _FakeVar(False)
    gui.data_storage = {
        "time": [],
        "temperature": [],
        "cp": {1000.0: {"T": [], "v": []}},
        "g": {1000.0: {"T": [], "v": []}},
    }
    gui._update_live_plots = lambda force=False: None
    gui.backend = types.SimpleNamespace(
        cryocon=types.SimpleNamespace(heater_query="HEATER:OUTPWR?"),
        params={"channel": "A"},
    )

    gui._create_per_frequency_files("SampleOV")
    assert os.path.isfile(gui.status_log_path)

    cycle = {
        "heater": 10.0,
        "points": [(300.0, 1000.0, 9.9e37, -9.9e37, 2)],
        "tstatus": [(0, "")],
        "reading_status": [],
        "last_reading_status": 0,
    }
    gui._process_cycle(cycle, 1.5)

    # Primary 19-col file preserves raw data untouched
    data_lines = open(gui.freq_filepaths[1000.0], encoding="utf-8").read().splitlines()
    assert len(data_lines[0].split("\t")) == 19
    cols = data_lines[1].split("\t")
    assert len(cols) == 19
    assert float(cols[11]) == pytest.approx(-9.9e37, rel=1e-5)   # chi (X)
    assert float(cols[12]) == pytest.approx(9.9e37, rel=1e-5)    # R(Rs)

    # Companion status file records status=2 and overload=1
    st_lines = open(gui.status_log_path, encoding="utf-8").read().splitlines()
    assert st_lines[0].endswith("E4980A_Status\tOverload_Flag")
    st_cols = st_lines[1].split("\t")
    assert st_cols[-2:] == ["2", "1"]

    assert any("OVERLOAD" in m and "status=2" in m for m in gui.logs), gui.logs


def test_final_c03_freq_scan_preserves_raw_19col_and_writes_status_flags(tmp_path):
    mod = _load("Frequency_Scan_E4980A_GUI.py")
    gui = object.__new__(mod.LCR_Freq_GUI)
    gui.logs = []
    gui.log = gui.logs.append
    gui.data_storage = mod.new_data_storage()
    gui.data_filepath = str(tmp_path / "scan.txt")
    gui.status_filepath = str(tmp_path / "scan_StatusFlags.txt")
    with open(gui.data_filepath, "w", encoding="utf-8") as fh:
        fh.write(gui.DATA_HEADER + "\n")
    with open(gui.status_filepath, "w", encoding="utf-8") as fh:
        fh.write("Frequency(Hz)\tR(Ohm)\tX(Ohm)\tE4980A_Status\tOverload_Flag\n")

    gui._process_sweep_point(1000.0, 9.9e37, -9.9e37, status=3)

    dlines = open(gui.data_filepath, encoding="utf-8").read().splitlines()
    assert len(dlines[0].split("\t")) == 19
    cols = dlines[1].split("\t")
    assert len(cols) == 19
    assert float(cols[11]) == pytest.approx(-9.9e37, rel=1e-5)
    assert float(cols[12]) == pytest.approx(9.9e37, rel=1e-5)

    slines = open(gui.status_filepath, encoding="utf-8").read().splitlines()
    assert slines[1].split("\t")[-2:] == ["3", "1"]
    assert any("OVERLOAD" in m and "status 3" in m for m in gui.logs), gui.logs


def test_final_c03_time_scan_warns_on_overload_and_keeps_raw_and_master_status(tmp_path):
    mod = _load("Time_Scan_Dielectric_E4980A_GUI.py")

    class _OverloadBackend:
        def __init__(self):
            self.n = 0

        def measure_point(self, freq, delay, stop_event=None):
            self.n += 1
            if self.n > 1:
                stop_event.set()
                return None
            return 9.9e37, -9.9e37, 1

        def close_instruments(self, final=False):
            pass

    q = queue.Queue()
    stop = threading.Event()
    w = mod.DataWriter(str(tmp_path), "OV", [1000.0])
    w.create_files()
    runner = mod.TimeScanRunner(_OverloadBackend(), w, [1000.0], 0.0, q, stop)
    runner.run()

    logs = []
    while not q.empty():
        item = q.get_nowait()
        if isinstance(item, str) and item.startswith("LOG:"):
            logs.append(item[4:])
    assert any("OVERLOAD" in m and "status=1" in m for m in logs), logs

    mlines = open(w.master_path, encoding="utf-8").read().splitlines()
    mcols = mlines[1].split("\t")
    assert mcols[6] == "1"
    assert float(mcols[7 + 10]) == pytest.approx(-9.9e37, rel=1e-5)
    assert float(mcols[7 + 11]) == pytest.approx(9.9e37, rel=1e-5)


# ===========================================================================
# 4. FINAL-C-04: Confirmed safety kill tracking + passive close-time retry
# ===========================================================================

@pytest.mark.parametrize("filename", FIVE_TSCAN_FILES)
def test_final_c04_kill_confirmation_and_unconfirmed_warning(filename, monkeypatch):
    mod = _load(filename)
    monkeypatch.setattr(mod.time, "sleep", lambda *_: None)

    def _make_be(fail_kill):
        be = mod.Combined_Backend()
        if "CC34" in filename:
            dev = MagicMock()
            dev.link.query.return_value = "1"
            if fail_kill:
                dev.stop_control_loops.side_effect = OSError("GPIB TMO")
            be.cryocon = dev
        else:
            dev = MagicMock()
            dev.instrument.query.return_value = "0"
            if fail_kill:
                dev.set_heater_range.side_effect = OSError("GPIB TMO")
                dev.heater_off.side_effect = OSError("GPIB TMO")
            be.lakeshore = dev
        return be

    # Below threshold -> False, confirmed remains None
    be_low = _make_be(fail_kill=False)
    assert be_low.check_safety_kill(100.0) is False
    assert be_low.kill_heater_confirmed is None

    # Confirmed kill
    be_ok = _make_be(fail_kill=False)
    buf_ok = io.StringIO()
    with contextlib.redirect_stdout(buf_ok):
        assert be_ok.check_safety_kill(be_ok.SAFETY_KILL_TEMP_K) is True
    assert be_ok.kill_heater_confirmed is True
    assert "UNCONFIRMED" not in buf_ok.getvalue()

    # Unconfirmed kill (all 3 attempts fail)
    be_fail = _make_be(fail_kill=True)
    buf_fail = io.StringIO()
    with contextlib.redirect_stdout(buf_fail):
        assert be_fail.check_safety_kill(be_fail.SAFETY_KILL_TEMP_K) is True
    assert be_fail.kill_heater_confirmed is False
    out = buf_fail.getvalue()
    assert "CRITICAL: SAFETY KILL UNCONFIRMED" in out
    assert "TURN OFF HEATER MANUALLY" in out
    assert "Heater turned OFF" not in out
    assert "Cryocon STOP sent" not in out


@pytest.mark.parametrize("filename", THREE_PASSIVE_FILES)
def test_final_c04_passive_close_retries_only_when_kill_unconfirmed(filename, monkeypatch):
    mod = _load(filename)
    monkeypatch.setattr(mod.time, "sleep", lambda *_: None)

    # Normal passive close (kill_heater_confirmed=None): ZERO kill commands sent
    be_norm = mod.Combined_Backend()
    be_norm.lcr = MagicMock()
    dev_norm = MagicMock()
    if "CC34" in filename:
        be_norm.cryocon = dev_norm
    else:
        be_norm.lakeshore = dev_norm
    be_norm.close_instruments()
    dev_norm.set_heater_range.assert_not_called()
    dev_norm.heater_off.assert_not_called()
    dev_norm.stop_control_loops.assert_not_called()
    dev_norm.close.assert_called_once()

    # Failed kill -> close_instruments() MUST retry kill command before close()
    be_retry = mod.Combined_Backend()
    be_retry.lcr = MagicMock()
    dev_retry = MagicMock()
    if "CC34" in filename:
        dev_retry.link.query.return_value = "1"
        be_retry.cryocon = dev_retry
    else:
        dev_retry.instrument.query.return_value = "0"
        be_retry.lakeshore = dev_retry
    be_retry.kill_heater_confirmed = False
    be_retry.close_instruments()
    if "CC34" in filename:
        dev_retry.stop_control_loops.assert_called_once()
    elif "L340" in filename:
        dev_retry.heater_off.assert_called_once()
    else:
        dev_retry.set_heater_range.assert_called_once_with(1, "off")
    assert be_retry.kill_heater_confirmed is True
    dev_retry.close.assert_called_once()


# ===========================================================================
# 5. FINAL-C-05: Strict MODEL350 matching + no found[0] fallback
# ===========================================================================

@pytest.mark.parametrize("filename", L350_FROZEN_ORIGINALS)
def test_final_c05_strict_model350_identity_and_rejects_l340(filename, monkeypatch):
    mod = _load(filename)
    assert mod.is_model_350_idn("LSCI,MODEL350,LSA1234,1.0") is True
    assert mod.is_model_350_idn("LSCI,MODEL 350,LSA1234,1.0") is True
    assert mod.is_model_350_idn("LSCI,MODEL340,340350,1.0") is False
    assert mod.is_model_350_idn("Cryocon Model 34") is False

    fake_340 = MagicMock()
    fake_340.query.return_value = "LSCI,MODEL340,340350,111196"
    fake_rm = types.SimpleNamespace(open_resource=lambda addr: fake_340)

    if filename == "Step_Frequency_Scan_E4980A_GUI.py":
        be = mod.Lakeshore_Backend()
        be.rm = fake_rm
        with pytest.raises(ConnectionError, match="Model 350"):
            be.connect("GPIB0::19::INSTR")
        assert be.lakeshore is None
    else:
        monkeypatch.setattr(mod.pyvisa, "ResourceManager", lambda: fake_rm)
        with pytest.raises(ConnectionError, match="Model 350"):
            mod.Lakeshore350_Backend("GPIB0::19::INSTR")

    fake_340.write.assert_not_called()
    fake_340.close.assert_called_once()


@pytest.mark.parametrize("filename", NINE_SCAN_FILES)
def test_final_c05_visa_scan_never_falls_back_to_found0(filename, monkeypatch):
    mod = _load(filename)
    # No source line may assign found[0] to any combobox
    assert "found[0]" not in _src(filename), f"{filename} still has found[0] fallback"

    # Also run the scan on a bus containing ONLY a Model 340 and verify
    # LS350 files do NOT auto-select it as a Lakeshore 350.
    if filename in L350_FROZEN_ORIGINALS:
        class _FakeDev:
            def __init__(self, idn):
                self._idn = idn
                self.timeout = None
                self.read_termination = None
                self.write_termination = None

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def query(self, cmd):
                return self._idn

        fake_rm = types.SimpleNamespace(
            list_resources=lambda: ("GPIB0::19::INSTR",),
            open_resource=lambda res: _FakeDev("LSCI,MODEL340,340350,1.0"),
        )
        monkeypatch.setattr(mod, "PYVISA_AVAILABLE", True)
        if filename == "Step_Frequency_Scan_E4980A_GUI.py":
            gui = object.__new__(mod.CombinedGUI)
            gui.ls_backend = types.SimpleNamespace(rm=fake_rm)
            gui.lcr_backend = types.SimpleNamespace(rm=fake_rm)
            gui.ls_cb = _FakeCombo()
            gui.lcr_cb = _FakeCombo()
            gui.log = MagicMock()
            gui._scan_for_visa()
            assert gui.ls_cb.value == ""
            assert gui.lcr_cb.value == ""
        else:
            monkeypatch.setattr(mod.pyvisa, "ResourceManager", lambda: fake_rm)
            gui = object.__new__(mod.Integrated_CT_GUI)
            gui.lakeshore_cb = _FakeCombo()
            gui.lcr_cb = _FakeCombo()
            gui.log = MagicMock()
            gui._scan_for_visa_instruments()
            assert gui.lakeshore_cb.value == ""
            assert gui.lcr_cb.value == ""


# ===========================================================================
# 6. FINAL-C-09: Passive_CC34 thread-safe queued logger + FreqScan queue drain
# ===========================================================================

def test_final_c09_passive_cc34_routes_worker_logs_through_queue():
    mod = _load("Temprature_Scan_Passive_CC34_E4980A_GUI.py")
    src = inspect.getsource(mod.Integrated_CT_GUI.__init__)
    assert "Combined_Backend(log=self._thread_safe_log)" in src
    assert "Combined_Backend(log=self.log)" not in src

    gui = object.__new__(mod.Integrated_CT_GUI)
    gui._ui_thread_id = threading.get_ident()
    gui.data_queue = queue.Queue()
    direct_calls = []
    gui.log = direct_calls.append

    # Main thread -> direct log
    gui._thread_safe_log("from-main")
    assert direct_calls == ["from-main"]
    assert gui.data_queue.empty()

    # Worker thread -> queued, never calls self.log directly
    err = []

    def worker():
        try:
            gui._thread_safe_log("from-worker")
        except Exception as exc:
            err.append(exc)

    th = threading.Thread(target=worker)
    th.start()
    th.join(5)
    assert not err
    assert direct_calls == ["from-main"]
    assert gui.data_queue.get_nowait() == "LOG:from-worker"


def test_final_c09_freq_scan_start_drains_stale_queue(tmp_path, monkeypatch):
    mod = _load("Frequency_Scan_E4980A_GUI.py")
    gui = object.__new__(mod.LCR_Freq_GUI)
    gui.root = MagicMock()
    gui.log = MagicMock()
    gui.progress_bar = MagicMock()
    gui.data_storage = mod.new_data_storage()
    gui.y_scale_var = _FakeVar("auto")
    gui.top_y_var = _FakeVar(mod.DEFAULT_TOP_Y)
    gui.bottom_y_var = _FakeVar(mod.DEFAULT_BOTTOM_Y)
    gui._decade_ylims = {}
    gui._plotted_columns = {}
    gui.line_cp = MagicMock()
    gui.line_g = MagicMock()
    gui.canvas = MagicMock()
    gui.lcr_combobox = _FakeEntry("GPIB0::17::INSTR")
    gui.entries = {
        k: _FakeEntry(v)
        for k, v in {"sample_name": "S1", "ac_bias": "1", "dc_bias": "0", "delay": "0.1"}.items()
    }
    gui.aper_combobox = _FakeEntry("MED")
    gui.cable_len_combobox = _FakeEntry("1")
    gui.var_alc = _FakeVar(False)
    gui.var_corr = _FakeVar(False)
    gui.file_location_path = str(tmp_path)
    gui.sweep_frequencies = [1000.0, 2000.0]
    gui.backend = MagicMock()
    gui.start_button = gui.stop_button = gui.scan_button = MagicMock()
    gui.stop_event = MagicMock()
    gui.data_queue = queue.Queue()
    gui.data_queue.put(("DONE", None, None, None, None))
    gui.data_queue.put(("ERROR", RuntimeError("stale"), "tb", None, None))

    monkeypatch.setattr(mod.threading, "Thread", MagicMock())
    monkeypatch.setattr(mod.messagebox, "showerror", MagicMock())

    gui.start_sweep()
    mod.messagebox.showerror.assert_not_called()
    assert gui.data_queue.empty()


# ===========================================================================
# 7. FINAL-C-11: Correction_OpenShort _on_closing() & apply_settings()
# ===========================================================================

def test_final_c11_correction_on_closing_busy_guard_and_force_close():
    mod = _load("Correction_OpenShort_E4980A_GUI.py")
    gui = object.__new__(mod.CorrectionGUI)
    gui.root = MagicMock()
    gui.backend = MagicMock()
    gui._stop_live = MagicMock()
    gui.logs = []
    gui.log = gui.logs.append
    gui._poll_id = "after#42"
    gui.busy = True
    gui._force_close_armed = False

    # First click while busy: must NOT cancel _poll_id, must NOT clear self.busy
    gui._on_closing()
    gui.root.after_cancel.assert_not_called()
    gui.backend.close.assert_not_called()
    gui.root.destroy.assert_not_called()
    assert gui.busy is True
    assert gui._force_close_armed is True
    assert gui._poll_id == "after#42"

    # Second click while still busy: armed -> cancels _poll_id, closes, destroys
    gui._on_closing()
    gui.root.after_cancel.assert_called_once_with("after#42")
    gui.backend.close.assert_called_once()
    gui.root.destroy.assert_called_once()


def test_final_c11_correction_apply_settings_disables_dc_bias():
    mod = _load("Correction_OpenShort_E4980A_GUI.py")
    be = mod.E4980A_CorrectionBackend()
    fake = MagicMock()
    be.inst = fake
    be.apply_settings(1, 1.0, True, "LONG")
    sent = [c.args[0] for c in fake.write.call_args_list]
    assert ":BIAS:VOLT 0" in sent
    assert ":BIAS:STAT OFF" in sent
    assert sent.index(":BIAS:VOLT 0") < sent.index(":BIAS:STAT OFF")


# ===========================================================================
# 8. Scroll bleed unbind across all 10 files & Frozen L350 audit markers
# ===========================================================================

@pytest.mark.parametrize("filename", ALL_10_FILES)
def test_mousewheel_scroll_bleed_unbind_present(filename):
    src = _src(filename)
    assert "unbind_class" in src
    assert '"TCombobox"' in src and '"TSpinbox"' in src
    for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
        assert seq in src, (filename, seq)


@pytest.mark.parametrize("filename", L350_FROZEN_ORIGINALS)
def test_frozen_l350_originals_carry_audit_marker(filename):
    assert "# AUDIT-FIX-2026-12-22" in _src(filename)
