"""Unit tests for fixes in the 5 non-CCR Keithley 6517B High-Resistance modules.

Covers:
1. Worker-error traceback formatting (no silent "NoneType: None").
2. Keithley 6517B +9.9e37 overflow / non-finite resistance -> NaN resistance and NaN current.
3. No *RST sent to the Lakeshore 350 on connect in sensing-only mode.
"""

import ast
import importlib.util
import math
import pathlib
import queue
import sys
import threading
import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
HIGH_RES_DIR = REPO_ROOT / "pica" / "keithley" / "k6517b" / "High_Resistance"

ALL_FIVE = [
    "RT_K6517B_L350_T_Control_GUI.py",
    "RT_K6517B_L350_T_Sensing_GUI.py",
    "RT_K6517B_L340_T_Control_GUI.py",
    "RT_K6517B_L340_T_Sensing_GUI.py",
    "RT_K6517B_CC34_T_Sensing_GUI.py",
]

TRACEBACK_FIXED = [
    "RT_K6517B_L350_T_Control_GUI.py",
    "RT_K6517B_L350_T_Sensing_GUI.py",
    "RT_K6517B_L340_T_Sensing_GUI.py",
]


def _load_module(filename):
    path = HIGH_RES_DIR / filename
    name = "k6517b_hr_fix_test_" + path.stem
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class _FakeTempController:
    def __init__(self):
        self.writes = []

    def write(self, cmd):
        self.writes.append(cmd)

    def get_temperature(self, *args, **kwargs):
        return 300.0

    def get_reading_status(self, *args, **kwargs):
        return 0

    def get_heater_output(self, *args, **kwargs):
        return 0.0


class _FakeKeithley:
    def __init__(self, resistance):
        self.resistance = resistance


def _make_backend(mod, resistance, source_voltage=10.0):
    backend = mod.Combined_Backend()
    backend.params = {"delay": 0, "source_voltage": source_voltage}
    if hasattr(backend, "lakeshore"):
        backend.lakeshore = _FakeTempController()
    if hasattr(backend, "cryocon"):
        backend.cryocon = _FakeTempController()
    backend.keithley = _FakeKeithley(resistance)
    return backend


@pytest.mark.parametrize("filename", ALL_FIVE)
def test_module_parses(filename):
    path = HIGH_RES_DIR / filename
    ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


@pytest.mark.parametrize("filename", ALL_FIVE)
@pytest.mark.parametrize(
    "raw_res",
    [9.9e37, 9.91e37, -9.9e37, float("inf"), float("-inf"), float("nan"), None],
)
def test_overflow_and_nonfinite_map_to_nan(filename, raw_res):
    mod = _load_module(filename)
    assert mod.K6517B_OVERFLOW == 9.9e37
    backend = _make_backend(mod, raw_res)
    result = backend.get_measurement()
    cur, res = result[2], result[3]
    assert math.isnan(res), f"{filename}: expected NaN resistance for {raw_res!r}, got {res!r}"
    assert math.isnan(cur), f"{filename}: expected NaN current for {raw_res!r}, got {cur!r}"


@pytest.mark.parametrize("filename", ALL_FIVE)
def test_zero_and_normal_resistance_current(filename):
    mod = _load_module(filename)
    zero_backend = _make_backend(mod, 0.0, source_voltage=10.0)
    _, _, cur_zero, res_zero = zero_backend.get_measurement()[:4]
    assert res_zero == 0.0
    assert math.isnan(cur_zero)

    ok_backend = _make_backend(mod, 1.0e9, source_voltage=10.0)
    _, _, cur_ok, res_ok = ok_backend.get_measurement()[:4]
    assert res_ok == 1.0e9
    assert math.isclose(cur_ok, 1.0e-8)


@pytest.mark.parametrize("filename", TRACEBACK_FIXED)
def test_no_silent_format_exc_in_runtime_error_log(filename):
    src = (HIGH_RES_DIR / filename).read_text(encoding="utf-8")
    assert "RUNTIME ERROR: {traceback.format_exc()}" not in src
    assert "traceback.format_exception(" in src


def test_l350_control_handler_logs_worker_traceback(monkeypatch):
    mod = _load_module("RT_K6517B_L350_T_Control_GUI.py")
    monkeypatch.setattr(mod.messagebox, "showerror", lambda *a, **k: None)

    logs = []
    gui = mod.Integrated_RT_GUI.__new__(mod.Integrated_RT_GUI)
    gui.log = logs.append
    gui.stop_measurement = lambda from_user=True: None

    q = queue.Queue()

    def worker():
        try:
            raise ValueError("bad K6517B reading")
        except Exception as exc:
            q.put(exc)

    t = threading.Thread(target=worker)
    t.start()
    t.join()
    gui._handle_runtime_error(q.get_nowait())

    combined = "\n".join(logs)
    assert "NoneType: None" not in combined
    assert "ValueError: bad K6517B reading" in combined
    assert "worker" in combined


@pytest.mark.parametrize(
    "filename",
    ["RT_K6517B_L350_T_Sensing_GUI.py", "RT_K6517B_L340_T_Sensing_GUI.py"],
)
def test_sensing_queue_logs_worker_traceback(filename, monkeypatch):
    mod = _load_module(filename)
    monkeypatch.setattr(mod.messagebox, "showerror", lambda *a, **k: None)

    logs = []
    gui = mod.Integrated_RT_GUI.__new__(mod.Integrated_RT_GUI)
    gui.log = logs.append
    gui.stop_measurement = lambda from_user=True: None
    gui.is_running = False
    gui.data_queue = queue.Queue()

    def worker():
        try:
            raise RuntimeError("sensor fault")
        except Exception as exc:
            gui.data_queue.put(exc)

    t = threading.Thread(target=worker)
    t.start()
    t.join()
    gui._process_data_queue()

    combined = "\n".join(logs)
    assert "NoneType: None" not in combined
    assert "RuntimeError: sensor fault" in combined
    assert "worker" in combined


def test_l350_sensing_does_not_send_rst(monkeypatch):
    mod = _load_module("RT_K6517B_L350_T_Sensing_GUI.py")
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)

    ls = mod.Lakeshore350_Backend.__new__(mod.Lakeshore350_Backend)
    fake_inst = _FakeTempController()
    ls.instrument = fake_inst
    ls.reset_and_clear()

    assert "*RST" not in fake_inst.writes
    assert "*CLS" in fake_inst.writes


def test_l350_control_upper_temp_safety_limit(monkeypatch):
    import types
    from unittest.mock import MagicMock

    mod = _load_module("RT_K6517B_L350_T_Control_GUI.py")
    assert mod.Integrated_RT_GUI.MAX_SAFE_TEMP_K == 350.0

    def _attempt(start, end, rate, cutoff):
        gui = mod.Integrated_RT_GUI.__new__(mod.Integrated_RT_GUI)
        gui.file_location_path = "/tmp"
        gui.lakeshore_cb = types.SimpleNamespace(get=lambda: "GPIB0::12::INSTR")
        gui.keithley_cb = types.SimpleNamespace(get=lambda: "GPIB0::27::INSTR")
        vals = {
            "Sample Name": "TestSample",
            "Start Temp": str(start),
            "End Temp": str(end),
            "Rate": str(rate),
            "Cutoff": str(cutoff),
            "Source Voltage": "10",
            "Delay": "1",
        }
        gui.entries = {k: types.SimpleNamespace(get=lambda v=v: v) for k, v in vals.items()}
        gui.backend = MagicMock()
        gui.backend.initialize_instruments.side_effect = RuntimeError("REACHED_HARDWARE")
        gui.log = MagicMock()
        gui.start_button = MagicMock()
        gui.stop_button = MagicMock()
        errors = []
        monkeypatch.setattr(mod.messagebox, "showerror", lambda _t, m: errors.append(m))
        gui.start_measurement()
        return gui.backend.initialize_instruments.called, errors

    # Defaults (end=310, cutoff=320) and exact 350 K accepted
    for case in ((300, 310, 2, 320), (300, 340, 2, 350)):
        reached, errs = _attempt(*case)
        assert reached is True, (case, errs)

    # Cutoff > 350 K refused before hardware init
    for bad_cutoff in (351, 3200):
        reached, errs = _attempt(300, 340, 2, bad_cutoff)
        assert reached is False
        assert errs and "350" in errs[0]

    # Non-finite values refused before hardware init
    for bad in ("nan", "inf", "-inf"):
        reached, _ = _attempt(300, 310, 2, bad)
        assert reached is False

    # K6517B L350 is heating-only (cooling sweeps remain rejected by order/rate checks)
    reached, _ = _attempt(300, 100, -2, 90)
    assert reached is False
