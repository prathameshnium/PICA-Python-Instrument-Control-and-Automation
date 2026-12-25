"""Focused regression tests for Group 4 verified audit fixes (Waves 1, 2, 3, 5)
covering Keysight E4980A LCR and Novocontrol Alpha-AN modules.

Hardware-free and Tk-window-free: all VISA / GPIB calls are faked in memory.
"""

import ast
import importlib.util
import inspect
import math
import os
import sys
import threading
from types import SimpleNamespace
from unittest.mock import patch

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_MOD_CACHE = {}


def _load(rel_path):
    if rel_path in _MOD_CACHE:
        return _MOD_CACHE[rel_path]
    abs_path = os.path.join(REPO_ROOT, rel_path)
    mod_name = "audit_g4_" + rel_path.replace("/", "_").replace("\\", "_").replace(".py", "")
    spec = importlib.util.spec_from_file_location(mod_name, abs_path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    _MOD_CACHE[rel_path] = mod
    return mod


def _src(rel_path):
    with open(os.path.join(REPO_ROOT, rel_path), encoding="utf-8") as fh:
        return fh.read()


# =============================================================================
# Wave 1: N-C-NEW-01 & H5-05 — Heater-first shutdown order
# =============================================================================

@pytest.mark.parametrize("rel_path", [
    "pica/keysight/Temprature_Scan_E4980A_GUI.py",
    "pica/keysight/Temprature_Scan_L340_E4980A_GUI.py",
    "pica/keysight/Temprature_Scan_Passive_E4980A_GUI.py",
    "pica/keysight/Temprature_Scan_Passive_L340_E4980A_GUI.py",
    "pica/keysight/Temprature_Scan_Passive_CC34_E4980A_GUI.py",
    "pica/novocontrol/Temprature_Scan_AlphaAN_GUI.py",
    "pica/novocontrol/Temprature_Scan_L340_AlphaAN_GUI.py",
    "pica/novocontrol/Temprature_Scan_Passive_AlphaAN_GUI.py",
    "pica/novocontrol/Temprature_Scan_Passive_L340_AlphaAN_GUI.py",
])
def test_n_c_new_01_h5_05_combined_backend_closes_temp_controller_before_analyzer(rel_path):
    mod = _load(rel_path)
    events = []

    cb = mod.Combined_Backend.__new__(mod.Combined_Backend)

    class _FakeTemp:
        def close(self):
            events.append("temp_close")

        def close_instrument(self):
            events.append("temp_close")

    class _FakeAnalyzer:
        def close(self):
            events.append("analyzer_close")

        def close_instrument(self):
            events.append("analyzer_close")

    cb.lakeshore = _FakeTemp()
    cb.cryocon = _FakeTemp()
    cb.lcr = _FakeAnalyzer()
    cb.alpha = _FakeAnalyzer()
    cb.kill_heater_confirmed = True
    cb._passive_mode = False
    cb.close_instruments()

    assert "temp_close" in events and "analyzer_close" in events, (rel_path, events)
    assert events.index("temp_close") < events.index("analyzer_close"), (rel_path, events)


@pytest.mark.parametrize("rel_path", [
    "pica/keysight/Step_Frequency_Scan_E4980A_GUI.py",
    "pica/keysight/Step_Frequency_Scan_L340_E4980A_GUI.py",
    "pica/novocontrol/Step_Frequency_Scan_AlphaAN_GUI.py",
    "pica/novocontrol/Step_Frequency_Scan_L340_AlphaAN_GUI.py",
])
def test_n_c_new_01_h5_05_step_fscan_atexit_closes_lakeshore_before_analyzer(rel_path):
    mod = _load(rel_path)
    events = []

    gui = mod.CombinedGUI.__new__(mod.CombinedGUI)

    class _FakeLS:
        def shutdown(self):
            events.append("ls_shutdown")
            return True

    class _FakeAnalyzer:
        def close_instrument(self):
            events.append("analyzer_close")

    gui.ls_backend = _FakeLS()
    gui.lcr_backend = _FakeAnalyzer()
    gui.alpha_backend = _FakeAnalyzer()
    gui._atexit_shutdown()

    assert events == ["ls_shutdown", "analyzer_close"], (rel_path, events)


# =============================================================================
# Wave 1: N-C-NEW-02 — Fail-closed _verify_heater_range_off()
# =============================================================================

@pytest.mark.parametrize("rel_path", [
    "pica/keysight/Temprature_Scan_E4980A_GUI.py",
    "pica/keysight/Temprature_Scan_Passive_E4980A_GUI.py",
    "pica/novocontrol/Temprature_Scan_AlphaAN_GUI.py",
    "pica/novocontrol/Temprature_Scan_Passive_AlphaAN_GUI.py",
])
def test_n_c_new_02_verify_heater_range_off_is_fail_closed(rel_path):
    mod = _load(rel_path)
    cb = mod.Combined_Backend.__new__(mod.Combined_Backend)

    # None instrument -> False
    cb.lakeshore = SimpleNamespace(instrument=None)
    assert cb._verify_heater_range_off() is False

    # Empty string, None, garbage, non-zero, exception -> False
    for bad in ("", "   ", None, "1", "3", "ERR"):
        cb.lakeshore = SimpleNamespace(instrument=SimpleNamespace(query=lambda cmd, r=bad: r))
        assert cb._verify_heater_range_off() is False, (rel_path, bad)

    cb.lakeshore = SimpleNamespace(
        instrument=SimpleNamespace(query=lambda cmd: (_ for _ in ()).throw(RuntimeError("tmo")))
    )
    assert cb._verify_heater_range_off() is False

    # Confirmed zero -> True
    for good in ("0", "0\r\n", "0.0", 0):
        cb.lakeshore = SimpleNamespace(instrument=SimpleNamespace(query=lambda cmd, r=good: r))
        assert cb._verify_heater_range_off() is True, (rel_path, good)


# =============================================================================
# Wave 2: H4-01, H5-04, H5-12 — Setpoint pinning & RANGE last + shutdown False
# =============================================================================

@pytest.mark.parametrize("rel_path,cls_name,method,args", [
    ("pica/keysight/Temprature_Scan_E4980A_GUI.py", "Lakeshore350_Backend", "start_ramp", (1, 350.0, 2.0, 300.0)),
    ("pica/novocontrol/Temprature_Scan_AlphaAN_GUI.py", "Lakeshore350_Backend", "start_ramp", (1, 350.0, 2.0, 300.0)),
    ("pica/keysight/Step_Frequency_Scan_E4980A_GUI.py", "Lakeshore_Backend", "configure_ramp", (350.0, 2.0, "3", 300.0)),
    ("pica/novocontrol/Step_Frequency_Scan_AlphaAN_GUI.py", "Lakeshore_Backend", "configure_ramp", (350.0, 2.0, "3", 300.0)),
])
def test_h4_01_h5_12_ls350_pins_setpoint_before_enabling_ramp_and_range(rel_path, cls_name, method, args):
    mod = _load(rel_path)
    cls = getattr(mod, cls_name)
    ls = cls.__new__(cls)
    cmds = []

    class _FakeLS350:
        def write(self, c):
            cmds.append(c)

        def query(self, c):
            cmds.append(c)
            if c.startswith("KRDG?"):
                return "300.0"
            return "0"

    fake = _FakeLS350()
    ls.instrument = fake
    ls.lakeshore = fake
    with patch.object(mod.time, "sleep"):
        getattr(ls, method)(*args)

    idx_ramp0 = next(i for i, c in enumerate(cmds) if c.startswith("RAMP 1,0"))
    idx_pin = next(i for i, c in enumerate(cmds) if c.startswith("SETP 1,300"))
    idx_ramp1 = next(i for i, c in enumerate(cmds) if c.startswith("RAMP 1,1,2"))
    idx_target = next(i for i, c in enumerate(cmds) if c.startswith("SETP 1,350"))
    assert idx_ramp0 < idx_pin < idx_ramp1 < idx_target, (rel_path, cmds)

    range_idxs = [i for i, c in enumerate(cmds) if c.startswith("RANGE 1,") and not c.endswith(",0")]
    if range_idxs:
        assert range_idxs[0] > idx_target, (rel_path, cmds)


@pytest.mark.parametrize("rel_path", [
    "pica/keysight/Step_Frequency_Scan_L340_E4980A_GUI.py",
    "pica/novocontrol/Step_Frequency_Scan_L340_AlphaAN_GUI.py",
])
def test_h4_01_h5_04_ls340_step_fscan_enables_heater_range_after_setp(rel_path):
    mod = _load(rel_path)
    ls = mod.Lakeshore_Backend.__new__(mod.Lakeshore_Backend)
    cmds = []

    class _FakeLS340:
        def __init__(self):
            self._range = "0"

        def write(self, c):
            cmds.append(c)
            if c.startswith("RANGE "):
                self._range = c.split()[1]

        def query(self, c):
            cmds.append(c)
            if c.startswith("KRDG?"):
                return "300.0"
            if c == "RANGE?":
                return self._range
            return "0"

    ls.lakeshore = _FakeLS340()
    with patch.object(mod.time, "sleep"):
        ls.configure_ramp(350.0, 2.0, "high", 300.0)

    idx_target = next(i for i, c in enumerate(cmds) if c.startswith("SETP 1,350"))
    idx_range = next(i for i, c in enumerate(cmds) if c == "RANGE 5")
    assert idx_range > idx_target, (rel_path, cmds)


@pytest.mark.parametrize("rel_path", [
    "pica/novocontrol/Step_Frequency_Scan_AlphaAN_GUI.py",
    "pica/novocontrol/Step_Frequency_Scan_L340_AlphaAN_GUI.py",
])
def test_h5_04_step_fscan_alphaan_shutdown_returns_false_when_heater_stays_on(rel_path):
    mod = _load(rel_path)
    ls = mod.Lakeshore_Backend.__new__(mod.Lakeshore_Backend)
    closed = []

    class _StuckHeater:
        def write(self, c):
            pass

        def query(self, c):
            return "3"  # heater stuck ON

        def close(self):
            closed.append(True)

    ls.lakeshore = _StuckHeater()
    with patch.object(mod.time, "sleep"):
        ok = ls.shutdown()
    assert ok is False, rel_path
    assert closed == [True]


def test_h5_12_tscan_alphaan_sends_ramp_off_in_kill_and_close():
    mod = _load("pica/novocontrol/Temprature_Scan_AlphaAN_GUI.py")
    cmds = []

    class _FakeLS:
        def write(self, c):
            cmds.append(c)

        def query(self, c):
            cmds.append(c)
            return "0"

        def close(self):
            cmds.append("CLOSE")

    ls = mod.Lakeshore350_Backend.__new__(mod.Lakeshore350_Backend)
    ls.instrument = _FakeLS()
    cb = mod.Combined_Backend.__new__(mod.Combined_Backend)
    cb.lakeshore = ls
    cb.kill_heater_confirmed = False
    with patch.object(mod.time, "sleep"):
        tripped = cb.check_safety_kill(410.0)
    assert tripped is True
    assert any(c.startswith("RAMP 1,0") for c in cmds), cmds

    cmds.clear()
    with patch.object(mod.time, "sleep"):
        ls.close()
    assert any(c.startswith("RAMP 1,0") for c in cmds), cmds
    assert "RANGE 1,0" in cmds and "RANGE? 1" in cmds


# =============================================================================
# Wave 2: H4-02, H5-06, H5-11, H5-16
# =============================================================================

@pytest.mark.parametrize("rel_path", [
    "pica/keysight/Temprature_Scan_Passive_E4980A_GUI.py",
    "pica/keysight/Temprature_Scan_Passive_L340_E4980A_GUI.py",
])
def test_h4_02_passive_keysight_safety_kill_ignores_nan_sensor(rel_path):
    src = _src(rel_path)
    # Verify math.isfinite() filtering is applied before max() in the passive loop
    assert "math.isfinite" in src
    # Verify check_safety_kill itself ignores NaN and trips on finite >= 400 K
    mod = _load(rel_path)
    cb = mod.Combined_Backend.__new__(mod.Combined_Backend)

    class _FakeLS:
        def __init__(self):
            self.off_called = False
            self.instrument = SimpleNamespace(write=lambda c: None, query=lambda c: "0")

        def set_heater_range(self, *a, **k):
            self.off_called = True

        def heater_off(self):
            self.off_called = True
            return True

    cb.lakeshore = _FakeLS()
    cb.kill_heater_confirmed = False
    assert cb.check_safety_kill(float("nan")) is False
    with patch.object(mod.time, "sleep"):
        assert cb.check_safety_kill(410.0) is True
    assert cb.lakeshore.off_called is True


def test_h5_06_passive_l340_alphaan_retries_heater_off_at_close_when_unconfirmed():
    mod = _load("pica/novocontrol/Temprature_Scan_Passive_L340_AlphaAN_GUI.py")
    events = []
    cb = mod.Combined_Backend.__new__(mod.Combined_Backend)

    class _FakeLS:
        def heater_off(self):
            events.append("heater_off")
            return True

        def close(self):
            events.append("ls_close")

    class _FakeAlpha:
        def close_instrument(self):
            events.append("alpha_close")

    cb.lakeshore = _FakeLS()
    cb.lcr = _FakeAlpha()
    cb.kill_heater_confirmed = False
    cb.close_instruments()

    assert events[0] == "heater_off"
    assert events.index("ls_close") < events.index("alpha_close")


def test_h5_16_cc34_alphaan_verifies_opc_without_refused_control_query():
    mod = _load("pica/novocontrol/Temprature_Scan_Passive_CC34_AlphaAN_GUI.py")
    queries = []
    writes = []

    class _FakeLink:
        def query(self, cmd):
            queries.append(cmd)
            if cmd == "*OPC?":
                return "1"
            raise AssertionError(f"Unexpected query: {cmd}")

    class _FakeCC34:
        def __init__(self):
            self.link = _FakeLink()

        def stop_control_loops(self):
            writes.append("STOP")

    cb = mod.Combined_Backend.__new__(mod.Combined_Backend)
    cb.cryocon = _FakeCC34()
    cb.kill_heater_confirmed = False
    with patch.object(mod.time, "sleep"):
        tripped = cb.check_safety_kill(410.0)
    assert tripped is True
    assert writes == ["STOP"]
    assert "*OPC?" in queries
    assert not any("CONTROL" in q.upper() for q in queries)


@pytest.mark.parametrize("rel_path,cls_name", [
    ("pica/keysight/Temprature_Scan_E4980A_GUI.py", "Lakeshore350_Backend"),
    ("pica/keysight/Step_Frequency_Scan_E4980A_GUI.py", "Lakeshore_Backend"),
    ("pica/novocontrol/Temprature_Scan_AlphaAN_GUI.py", "Lakeshore350_Backend"),
    ("pica/novocontrol/Temprature_Scan_Passive_AlphaAN_GUI.py", "Lakeshore350_Backend"),
    ("pica/novocontrol/Step_Frequency_Scan_AlphaAN_GUI.py", "Lakeshore_Backend"),
])
def test_h5_11_rdgst_polling_exists_on_ls350_backends(rel_path, cls_name):
    mod = _load(rel_path)
    cls = getattr(mod, cls_name)
    src = inspect.getsource(cls)
    assert "RDGST?" in src, (rel_path, cls_name)


# =============================================================================
# Wave 2: H4-05 & H4-09 — Parameter validation & *IDN? before *CLS on L340
# =============================================================================

@pytest.mark.parametrize("rel_path", [
    "pica/keysight/Step_Frequency_Scan_E4980A_GUI.py",
    "pica/keysight/Step_Frequency_Scan_L340_E4980A_GUI.py",
])
def test_h4_05_step_fscan_e4980a_rejects_nonfinite_and_invalid_live_updates(rel_path):
    mod = _load(rel_path)
    gui = mod.CombinedGUI.__new__(mod.CombinedGUI)
    valid = {
        "ls_visa": "GPIB0::12::INSTR",
        "tol": 0.2,
        "soak": 10.0,
        "rate": 2.0,
        "delay": 0.5,
        "app_band": 2.0,
        "app_rate": 1.0,
        "drift": 0.1,
        "stab_timeout": 30.0,
        "max_temp": 320.0,
        "step_factor": 1.5,
        "first_factor": 0.5,
        "min_rate": 0.5,
        "max_rate": 10.0,
        "heater_range": "3",
        "ramp_default_cap": 10.0,
        "ramp_caps": [(100.0, 5.0)],
    }
    gui._check_ls_params(valid)

    for bad_patch in (
        {"rate": float("nan")},
        {"rate": 0.0},
        {"max_temp": 999.0},
        {"delay": 0.0},
        {"delay": float("inf")},
        {"tol": 0.0},
    ):
        bad = dict(valid, **bad_patch)
        with pytest.raises(ValueError):
            gui._check_ls_params(bad)


@pytest.mark.parametrize("rel_path,cls_name", [
    ("pica/keysight/Step_Frequency_Scan_L340_E4980A_GUI.py", "Lakeshore_Backend"),
    ("pica/keysight/PPMS_Dielectric_Master_Tscan_Fscan_L340_E4980A_GUI.py", "Probe_Thermometer_Backend"),
    ("pica/keysight/PPMS_Sync_Freq_Scan_L340_E4980A_GUI.py", "Probe_Thermometer_Backend"),
])
def test_h4_09_l340_e4980a_verifies_idn_before_cls(rel_path, cls_name):
    mod = _load(rel_path)
    sent = []
    closed = []

    class _WrongDevice:
        timeout = 5000

        def query(self, cmd):
            sent.append(cmd)
            if cmd == "*IDN?":
                return "KEITHLEY INSTRUMENTS INC.,MODEL 2400"
            return "0"

        def write(self, cmd):
            sent.append(cmd)

        def close(self):
            closed.append(True)

    class _FakeRM:
        def open_resource(self, addr):
            return _WrongDevice()

    cls = getattr(mod, cls_name)
    ls = cls.__new__(cls)
    ls.rm = _FakeRM()
    ls.inst = None
    with pytest.raises((ConnectionError, RuntimeError, ValueError)):
        ls.connect("GPIB0::12::INSTR")

    assert sent == ["*IDN?"], (rel_path, sent)
    assert "*CLS" not in sent, (rel_path, sent)
    assert closed == [True], (rel_path, closed)


# =============================================================================
# Wave 3: H4-07 — Gate :FUNC:SMON:VDC/IDC OFF behind has_opt001 across all 16
# =============================================================================

H4_07_FILES = [
    "pica/keysight/Temprature_Scan_E4980A_GUI.py",
    "pica/keysight/Temprature_Scan_L340_E4980A_GUI.py",
    "pica/keysight/Temprature_Scan_Passive_E4980A_GUI.py",
    "pica/keysight/Temprature_Scan_Passive_L340_E4980A_GUI.py",
    "pica/keysight/Temprature_Scan_Passive_CC34_E4980A_GUI.py",
    "pica/keysight/Step_Frequency_Scan_E4980A_GUI.py",
    "pica/keysight/Step_Frequency_Scan_L340_E4980A_GUI.py",
    "pica/keysight/Frequency_Scan_E4980A_GUI.py",
    "pica/keysight/Field_Step_Freq_Scan_E4980A_GUI.py",
    "pica/keysight/Time_Scan_Dielectric_E4980A_GUI.py",
    "pica/keysight/PPMS_Dielectric_Master_Tscan_Fscan_E4980A_GUI.py",
    "pica/keysight/PPMS_Dielectric_Master_Tscan_Fscan_L340_E4980A_GUI.py",
    "pica/keysight/PPMS_Dielectric_Master_Tscan_Fscan_CC34_E4980A_GUI.py",
    "pica/keysight/PPMS_Sync_Freq_Scan_E4980A_GUI.py",
    "pica/keysight/PPMS_Sync_Freq_Scan_L340_E4980A_GUI.py",
    "pica/keysight/PPMS_Sync_Freq_Scan_CC34_E4980A_GUI.py",
]


@pytest.mark.parametrize("rel_path", H4_07_FILES)
def test_h4_07_smon_vdc_idc_off_gated_on_has_opt001_source(rel_path):
    src = _src(rel_path)
    assert "self.has_opt001" in src, rel_path
    lines = src.splitlines()
    for idx, line in enumerate(lines):
        if ":FUNC:SMON:VDC OFF" in line or ":FUNC:SMON:IDC OFF" in line:
            context = "\n".join(lines[max(0, idx - 4):idx + 1])
            assert "has_opt001" in context, f"{rel_path}:{idx+1} ungated SMON OFF"


def test_h4_07_e4980a_skips_smon_off_without_opt001_and_sends_with_opt001():
    mod = _load("pica/keysight/Frequency_Scan_E4980A_GUI.py")

    def _run_init(opt_str):
        writes = []

        class _FakeLCR:
            timeout = 10000

            def write(self, cmd):
                writes.append(cmd)

            def query(self, cmd):
                writes.append(cmd)
                if cmd == "*IDN?":
                    return "Agilent Technologies,E4980A,MY1234,A.02.00"
                if cmd == "*OPT?":
                    return opt_str
                if cmd == ":SYST:ERR?":
                    return '+0,"No error"'
                return "1"

            def close(self):
                pass

        class _FakeRM:
            def open_resource(self, addr):
                return _FakeLCR()

        be = mod.LCR_Backend()
        be.rm = _FakeRM()
        with patch.object(mod.time, "sleep"):
            be.initialize_instrument({
                "lcr_visa": "GPIB0::17::INSTR",
                "ac_bias": 1.0,
                "dc_bias": 0.0,
                "aper": "MED,1",
                "speed": "MED",
                "avg": 1,
                "alc_enabled": True,
                "cable_len": 0,
                "corr_enabled": False,
                "frequencies": [1000.0],
                "delay": 0.0,
            })
        return writes

    writes_no_opt = _run_init("0,0")
    assert not any(":FUNC:SMON:VDC OFF" in w for w in writes_no_opt)
    assert not any(":FUNC:SMON:IDC OFF" in w for w in writes_no_opt)

    writes_opt001 = _run_init("001")
    assert any(":FUNC:SMON:VDC OFF" in w for w in writes_opt001)
    assert any(":FUNC:SMON:IDC OFF" in w for w in writes_opt001)


# =============================================================================
# Wave 3 & 5: H4-04, H4-06, H4-08, H4-11, H4-13
# =============================================================================

def test_h4_08_correction_openshort_judge_residuals_rejects_nonzero_status_and_overload():
    mod = _load("pica/keysight/Correction_OpenShort_E4980A_GUI.py")
    thresh = {"open_cp_F": 1e-12, "open_g_S": 1e-6, "short_rs_Ohm": 0.1, "short_ls_H": 1e-6}

    # Valid nominal short + open passes
    ok, _ = mod.judge_residuals(
        [{"f": 1000.0, "open_cp_on": 1e-14, "open_g_on": 1e-9, "open_status_on": 0,
          "short_rs_on": 0.01, "short_ls_on": 1e-8, "short_status_on": 0}],
        thresh,
    )
    assert ok is True

    # Non-zero status fails
    ok_st, msg_st = mod.judge_residuals(
        [{"f": 1000.0, "open_cp_on": 1e-14, "open_g_on": 1e-9, "open_status_on": 1,
          "short_rs_on": 0.01, "short_ls_on": 1e-8, "short_status_on": 0}],
        thresh,
    )
    assert ok_st is False and "status" in msg_st.lower()

    # Overload (9.9E37) fails
    ok_ov, _ = mod.judge_residuals(
        [{"f": 1000.0, "open_cp_on": 1e-14, "open_g_on": 1e-9, "open_status_on": 0,
          "short_rs_on": 9.9e37, "short_ls_on": 1e-8, "short_status_on": 0}],
        thresh,
    )
    assert ok_ov is False


def test_h4_08_derived_impedance_nan_masks_overload_but_preserves_raw_r_and_x():
    mod = _load("pica/keysight/Temprature_Scan_E4980A_GUI.py")
    gui = mod.Integrated_CT_GUI.__new__(mod.Integrated_CT_GUI)
    res = gui.calculate_impedance_parameters(1000.0, 9.9e37, 100.0)
    # Index 10 = raw X, index 11 = raw R, index 15 = omega
    assert res[11] == 9.9e37
    assert res[10] == 100.0
    assert math.isfinite(res[15])
    # Derived columns are NaN-masked
    assert math.isnan(res[0]) and math.isnan(res[4]) and math.isnan(res[8])


def test_h4_13_field_step_generate_field_list_caps_length_and_rejects_nonfinite():
    mod = _load("pica/keysight/Field_Step_Freq_Scan_E4980A_GUI.py")
    with pytest.raises(ValueError):
        mod.generate_field_list(0.0, 10.0, 1e-5)  # > 5000 points
    with pytest.raises(ValueError):
        mod.generate_field_list(float("nan"), 10.0, 1.0)


@pytest.mark.parametrize("rel_path", [
    "pica/keysight/Temprature_Scan_E4980A_GUI.py",
    "pica/keysight/Temprature_Scan_L340_E4980A_GUI.py",
])
def test_h4_11_worker_sends_traceback_not_main_thread_format_exc(rel_path):
    src = _src(rel_path)
    idx = src.index("def _handle_runtime_error")
    handler = src[idx:idx + 600]
    assert "traceback.format_exc()" not in handler, rel_path


@pytest.mark.parametrize("rel_path,cls_name", [
    ("pica/keysight/Frequency_Scan_E4980A_GUI.py", "LCR_Freq_GUI"),
    ("pica/novocontrol/Frequency_Scan_AlphaAN_GUI.py", "AlphaAN_FreqScan_GUI"),
    ("pica/novocontrol/Frequency_Scan_AlphaAN_32bit_GUI.py", "AlphaAN_FreqScan_GUI"),
    ("pica/novocontrol/Temprature_Scan_AlphaAN_GUI.py", "Integrated_CT_GUI"),
])
def test_h4_04_h5_07_poll_worker_stopped_never_closes_visa_while_worker_alive(rel_path, cls_name):
    mod = _load(rel_path)
    cls = getattr(mod, cls_name)
    gui = cls.__new__(cls)
    closed = []
    scheduled = []

    class _AliveThread:
        def is_alive(self):
            return True

    gui.worker_thread = _AliveThread()
    gui.measurement_thread = _AliveThread()
    gui._stop_deadline = 0.0  # already past deadline
    gui._stop_overdue_logged = False
    gui.log = lambda msg: None
    gui._set_status = lambda *a, **k: None
    gui.root = SimpleNamespace(after=lambda ms, fn: scheduled.append(ms))
    gui.backend = SimpleNamespace(
        close_instrument=lambda: closed.append("closed"),
        close_instruments=lambda: closed.append("closed"),
    )
    gui._finalize_stop = lambda *a, **k: closed.append("finalized")

    gui._poll_worker_stopped("test")
    assert closed == [], (rel_path, closed)
    assert len(scheduled) == 1, rel_path


# =============================================================================
# Wave 3 & 5: Novocontrol Alpha-AN — H5-08, H5-09, H5-10, H5-13, H5-14, H5-17..19
# =============================================================================

@pytest.mark.parametrize("rel_path", [
    "pica/novocontrol/Temprature_Scan_AlphaAN_GUI.py",
    "pica/novocontrol/Temprature_Scan_L340_AlphaAN_GUI.py",
    "pica/novocontrol/Temprature_Scan_Passive_AlphaAN_GUI.py",
    "pica/novocontrol/Temprature_Scan_Passive_L340_AlphaAN_GUI.py",
    "pica/novocontrol/Temprature_Scan_Passive_CC34_AlphaAN_GUI.py",
    "pica/novocontrol/Step_Frequency_Scan_AlphaAN_GUI.py",
    "pica/novocontrol/Step_Frequency_Scan_L340_AlphaAN_GUI.py",
])
def test_h5_09_multi_instrument_alphaan_defaults_allow_ifc_false(rel_path):
    mod = _load(rel_path)
    sig = inspect.signature(mod.AlphaAN_Backend.send_interface_clear)
    assert "allow_ifc" in sig.parameters, rel_path
    assert sig.parameters["allow_ifc"].default is False, rel_path


@pytest.mark.parametrize("rel_path", [
    "pica/novocontrol/Frequency_Scan_AlphaAN_GUI.py",
    "pica/novocontrol/Frequency_Scan_AlphaAN_32bit_GUI.py",
    "pica/novocontrol/Correction_OpenShort_AlphaAN_GUI.py",
    "pica/novocontrol/Step_Frequency_Scan_AlphaAN_GUI.py",
    "pica/novocontrol/Step_Frequency_Scan_L340_AlphaAN_GUI.py",
])
def test_h5_10_alpha_rebooting_skips_bus_writes_but_closes_handle(rel_path):
    mod = _load(rel_path)
    be = mod.AlphaAN_Backend.__new__(mod.AlphaAN_Backend)
    sent = []
    closed = []

    class _FakeInst:
        def write(self, c):
            sent.append(c)

        def query(self, c):
            sent.append(c)
            return "OK"

        def close(self):
            closed.append(True)

    be.instrument = _FakeInst()
    be._task_may_be_running = True
    be._alpha_rebooting = True

    assert be._still_resetting() is True
    be.safe_state()
    assert sent == []

    be.close_instrument()
    assert sent == []
    assert closed == [True]
    assert be.instrument is None
    assert be._alpha_rebooting is False


@pytest.mark.parametrize("rel_path", [
    "pica/novocontrol/CV_AlphaAN_GUI.py",
    "pica/novocontrol/Instrument_Control/CV_AlphaAN_Simple_Instrument_Control.py",
])
def test_h5_13_cv_alphaan_ramp_bias_checks_stop_event_and_deduplicates_endpoints(rel_path):
    mod = _load(rel_path)
    written = []

    class _FakeBackend:
        def __init__(self):
            self.v = 0.0

        def set_dc_bias(self, v):
            self.v = float(v)
            written.append(self.v)

    link = mod.AlphaANLink.__new__(mod.AlphaANLink)
    link.backend = _FakeBackend()
    link.bias_voltage = lambda: link.backend.v
    link.stop_event = None
    link.sleep = lambda s: None

    # Normal ramp: no duplicate endpoint when target is an exact multiple of step
    link.ramp_bias(2.0, step=1.0, dwell=0.0)
    assert written == [1.0, 2.0], (rel_path, written)

    # Stop set during non-zero ramp aborts before sending any step
    written.clear()
    stop = threading.Event()
    stop.set()
    link.stop_event = stop
    with pytest.raises(mod.StopRequested):
        link.ramp_bias(5.0, step=1.0, dwell=0.0)
    assert written == []

    # Ramp down to 0.0 ALWAYS completes even if stop_event is set
    link.ramp_bias(0.0, step=1.0, dwell=0.0)
    assert written[-1] == 0.0, (rel_path, written)


@pytest.mark.parametrize("rel_path", [
    "pica/novocontrol/Frequency_Scan_AlphaAN_GUI.py",
    "pica/novocontrol/Temprature_Scan_AlphaAN_GUI.py",
    "pica/novocontrol/Step_Frequency_Scan_AlphaAN_GUI.py",
    "pica/novocontrol/Step_Frequency_Scan_CCR_AlphaAN_GUI.py",
    "pica/novocontrol/Temprature_Scan_CCR_AlphaAN_GUI.py",
    "pica/novocontrol/Temprature_Scan_Passive_CCR_AlphaAN_GUI.py",
])
def test_h5_14_wait_for_srq_sliced_aborts_on_stop_event(rel_path):
    mod = _load(rel_path)
    be = mod.AlphaAN_Backend.__new__(mod.AlphaAN_Backend)
    stop = threading.Event()
    slices = []
    queries = []

    class _SlowAlpha:
        def wait_for_srq(self, ms):
            slices.append(ms)
            stop.set()
            raise TimeoutError("slice timeout")

        def query(self, cmd):
            queries.append(cmd)
            return "OK"

    be.instrument = _SlowAlpha()
    be._task_may_be_running = True
    be.stop_event = stop

    stop_exc = getattr(mod, "StopRequested", InterruptedError)
    with pytest.raises(stop_exc):
        be._wait_for_srq(300.0, "low-f point")

    assert len(slices) == 1 and slices[0] <= 2000, (rel_path, slices)
    assert "MBK" in queries, (rel_path, queries)


def test_h5_08_h5_17_h5_18_alphaan_cli_timeout_geometry_and_single_safe_state():
    mod = _load("pica/novocontrol/Instrument_Control/AlphaAN_FreqScan_Instrument_Control.py")

    # H5-08: point_timeout_s scales above 120 s at low frequency
    assert mod.point_timeout_s(1000.0, 0.5) == 120.0
    assert mod.point_timeout_s(0.01, 0.5) == pytest.approx(1860.0)

    # H5-17: rejects inf / nan geometry and parameters
    with pytest.raises(ValueError):
        mod.compute_c0(float("inf"), 1.0)
    with pytest.raises(ValueError):
        mod.compute_c0(10.0, float("nan"))
    with pytest.raises(ValueError):
        mod.validate(1.0, 0.5, "2", float("inf"), 1.0)
    with pytest.raises(ValueError):
        mod.validate(float("nan"), 0.5, "2", 10.0, 1.0)

    # H5-10: _still_resetting skips bus commands during shutdown but closes handle
    sent = []
    closed = []

    class _FakeInst:
        def write(self, c):
            sent.append(c)

        def query(self, c):
            sent.append(c)
            return "OK"

        def close(self):
            closed.append(True)

    inst = _FakeInst()
    mod._REBOOTING_INSTS.add(id(inst))
    mod.shutdown(inst)
    assert sent == []
    assert closed == [True]
    assert id(inst) not in mod._REBOOTING_INSTS

    # H5-18: main() does not call safe_state() directly (only shutdown() in finally does)
    tree = ast.parse(inspect.getsource(mod.main))
    calls = [n.func.id for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)]
    assert "safe_state" not in calls
    assert "shutdown" in calls


def test_h5_19_diagnostics_hardening():
    visa_src = _src("pica/novocontrol/Alpha_VISA_Diagnostic_64bit.py")
    assert "max(1, int(poll_s * 1000))" in visa_src

    gpib_src = _src("pica/novocontrol/Alpha_GPIB_Diagnostic_32bit.py")
    assert "if task_running:" in gpib_src and 'alpha.query("MBK")' in gpib_src
    assert "ibclr" in gpib_src


# =============================================================================
# Opus 5.6 Verification Follow-Up Regression Tests (#1 - #9)
# =============================================================================

def test_opus_1_l340_alphaan_heater_off_sends_range_0_even_if_ramp_times_out():
    mod = _load("pica/novocontrol/Temprature_Scan_L340_AlphaAN_GUI.py")
    ls = mod.Lakeshore340_Backend.__new__(mod.Lakeshore340_Backend)
    events = []
    closed = []

    class _RampFailsInst:
        def __init__(self):
            self.rng = 5

        def write(self, cmd):
            events.append(("W", cmd))
            if cmd == "RAMP 1,0,0":
                raise TimeoutError("RAMP timed out")
            if cmd == "RANGE 0":
                self.rng = 0

        def query(self, cmd):
            events.append(("Q", cmd))
            if cmd == "RANGE?":
                return str(self.rng)
            return "0"

        def close(self):
            closed.append(True)

    ls.instrument = _RampFailsInst()
    with patch.object(mod.time, "sleep"):
        with pytest.raises(TimeoutError):
            ls.heater_off()
    # Even when RAMP 1,0,0 times out, RANGE 0 must STILL be written and verified
    assert ("W", "RANGE 0") in events
    assert ("Q", "RANGE?") in events

    # close() retries 3x and ALWAYS closes the handle even if RAMP keeps timing out
    events.clear()
    ls.instrument = _RampFailsInst()
    with patch.object(mod.time, "sleep"):
        ls.close()
    assert events.count(("W", "RANGE 0")) == 3
    assert closed == [True]
    assert ls.instrument is None


def test_opus_2_l340_alphaan_arms_ramp_before_enabling_heater_and_checks_isfinite():
    mod = _load("pica/novocontrol/Temprature_Scan_L340_AlphaAN_GUI.py")
    import queue as _q

    calls = []

    class _FakeL340:
        def get_temperature(self, s):
            return 300.0

        def get_reading_status(self, s):
            return (0, "")

        def get_heater_status(self):
            return (0, "No error")

        def range_code(self, r):
            return 5

        def start_ramp(self, target, rate, t_now):
            calls.append(("start_ramp", target, rate, t_now))

        def set_heater_range(self, r):
            calls.append(("set_heater_range", r))

    gui = mod.Integrated_CT_GUI.__new__(mod.Integrated_CT_GUI)
    gui.backend = SimpleNamespace(
        params={"sensor": "A", "start_temp": 300.0, "end_temp": 320.0, "rate": 2.0,
                "delay": 0.0, "cutoff": 350.0},
        lakeshore=_FakeL340(),
        SAFETY_KILL_TEMP_K=350.0,
        measure_frequency_sweep=lambda *a, **k: {"points": []},
    )
    gui.frequencies = [1000.0]
    gui.is_stabilizing = False
    gui.is_running = True
    gui.stop_event = threading.Event()
    gui.data_queue = _q.Queue()
    gui._check_heater_status = lambda *a, **k: None

    gui._measurement_worker()
    assert calls == [("start_ramp", 320.0, 2.0, 300.0), ("set_heater_range", "high")]

    # Non-finite current_temp must abort before touching heater range
    calls.clear()
    gui.backend.lakeshore.get_temperature = lambda s: float("nan")
    gui.is_running = True
    gui._measurement_worker()
    assert calls == []
    errs = []
    while not gui.data_queue.empty():
        errs.append(gui.data_queue.get_nowait())
    assert any(
        isinstance(m, Exception) or (isinstance(m, tuple) and m[0] == "ERROR")
        for m in errs
    ), errs


def test_opus_3_correction_openshort_serializes_live_and_worker_and_supports_new():
    mod = _load("pica/keysight/Correction_OpenShort_E4980A_GUI.py")
    import queue as _q
    import time as _time

    gui = object.__new__(mod.CorrectionGUI)
    gui.connected = True
    gui.busy = False
    gui.step = 2
    gui.live_func = "CPG"
    gui._live_widget = SimpleNamespace(config=lambda **k: None)
    gui._live_id = None
    gui._poll_id = None
    gui._live_in_flight = False
    gui.queue = _q.Queue()
    gui.log = lambda m: None
    gui.root = SimpleNamespace(after=lambda ms, fn: 1, after_cancel=lambda i: None,
                               destroy=lambda: None)

    active = {"count": 0, "overlap": False}
    started_live = threading.Event()
    release_live = threading.Event()

    class _FakeBackend:
        def __init__(self):
            self.closed = False

        def measure(self, func, freq):
            active["count"] += 1
            if active["count"] > 1:
                active["overlap"] = True
            started_live.set()
            release_live.wait(2.0)
            active["count"] -= 1
            return (1e-13, 1e-9, 0)

        def close(self):
            active["count"] += 1
            if active["count"] > 1:
                active["overlap"] = True
            self.closed = True
            active["count"] -= 1

    gui.backend = _FakeBackend()
    gui._live_tick()
    assert started_live.wait(2.0)

    worker_ran = threading.Event()

    def _worker_step():
        active["count"] += 1
        if active["count"] > 1:
            active["overlap"] = True
        worker_ran.set()
        active["count"] -= 1

    gui._run_worker(_worker_step)
    _time.sleep(0.05)
    assert not worker_ran.is_set(), "worker entered while live measurement held lock"
    release_live.set()
    assert worker_ran.wait(2.0)
    gui.worker.join(2.0)
    assert active["overlap"] is False

    # _on_closing on bare object.__new__ must not raise AttributeError for _bus_lock
    gui2 = object.__new__(mod.CorrectionGUI)
    gui2.busy = False
    gui2._live_id = None
    gui2._poll_id = None
    gui2.backend = _FakeBackend()
    gui2.root = SimpleNamespace(after_cancel=lambda i: None, destroy=lambda: None)
    gui2._on_closing()
    assert gui2.backend.closed is True


@pytest.mark.parametrize("rel_path", [
    "pica/keysight/Step_Frequency_Scan_E4980A_GUI.py",
    "pica/keysight/Step_Frequency_Scan_L340_E4980A_GUI.py",
    "pica/novocontrol/Step_Frequency_Scan_AlphaAN_GUI.py",
    "pica/novocontrol/Step_Frequency_Scan_L340_AlphaAN_GUI.py",
])
def test_opus_4_step_fscan_never_logs_false_heater_off_when_range_stuck_at_5(rel_path):
    mod = _load(rel_path)
    import queue as _q

    class _StuckInst:
        def write(self, c):
            pass

        def query(self, c):
            return "5"

        def close(self):
            pass

    ls = mod.Lakeshore_Backend.__new__(mod.Lakeshore_Backend)
    ls.lakeshore = _StuckInst()
    ls.last_reading_status = (0, "")
    ls.last_heater_status = (0, "No error")

    gui = mod.CombinedGUI.__new__(mod.CombinedGUI)
    gui.ls_backend = ls
    gui.gui_queue = _q.Queue()
    gui.params = {"max_temp": 330.0, "sensor": "A"}
    gui.is_running = True
    gui._last_rdgst = 0
    gui._last_htr_error = 0
    gui._consec_invalid_rdgst = 0
    gui._get_status_hardened = lambda: (345.0, 100.0, 50.0)

    with patch.object(mod.time, "sleep"):
        with pytest.raises(RuntimeError, match="overtemperature"):
            gui._log_temperature_point(300.0, 0)

    msgs = []
    while not gui.gui_queue.empty():
        msgs.append(gui.gui_queue.get_nowait())
    logs = [m["text"] for m in msgs if m["type"] == "log"]
    assert any("HEATER OFF NOT CONFIRMED" in t for t in logs), (rel_path, logs)
    assert not any("Heater OFF." in t for t in logs), (rel_path, logs)
    assert any(m["type"] == "beep" for m in msgs), rel_path


@pytest.mark.parametrize("rel_path", [
    "pica/novocontrol/Step_Frequency_Scan_AlphaAN_GUI.py",
    "pica/novocontrol/Step_Frequency_Scan_L340_AlphaAN_GUI.py",
])
def test_opus_5_step_fscan_alphaan_wires_stop_event_and_handles_interrupted(rel_path):
    mod = _load(rel_path)
    import queue as _q

    gui = mod.CombinedGUI.__new__(mod.CombinedGUI)
    gui.is_running = True
    gui.stop_event = threading.Event()
    gui.cmd_queue = _q.Queue()
    gui.gui_queue = _q.Queue()
    gui.log = lambda m: None
    gui._update_status_ui = lambda *a, **k: None

    gui.stop_sequence("user")
    assert gui.stop_event.is_set() is True

    # InterruptedError inside _run_frequency_sweep must NOT trigger _comm_recover
    src = inspect.getsource(mod.CombinedGUI._run_frequency_sweep)
    assert "except InterruptedError:" in src
    assert src.index("except InterruptedError:") < src.index("except Exception as e:")


@pytest.mark.parametrize("rel_path", [
    "pica/novocontrol/Step_Frequency_Scan_AlphaAN_GUI.py",
    "pica/novocontrol/Step_Frequency_Scan_L340_AlphaAN_GUI.py",
    "pica/novocontrol/Temprature_Scan_AlphaAN_GUI.py",
    "pica/novocontrol/Temprature_Scan_L340_AlphaAN_GUI.py",
    "pica/novocontrol/Temprature_Scan_Passive_AlphaAN_GUI.py",
    "pica/novocontrol/Temprature_Scan_Passive_L340_AlphaAN_GUI.py",
    "pica/novocontrol/Temprature_Scan_Passive_CC34_AlphaAN_GUI.py",
])
def test_opus_6_alphaan_scan_handlers_do_not_call_1arg_send_interface_clear(rel_path):
    src = _src(rel_path)
    assert "send_interface_clear(board)" not in src, rel_path
    assert "Sending one Interface Clear" not in src, rel_path


def test_opus_7_cv_ke4980a_cli_atexit_always_forces_zero_bias_even_if_worker_alive():
    mod = _load("pica/keysight/Instrument_Control/CV_KE4980A_Simple_Instrument_Control.py")
    src = inspect.getsource(mod.main)
    assert "if not t.is_alive() and link.inst is not None:" not in src
    assert "stop.set()" in src and "link.force_zero_bias()" in src


def test_opus_8_freq_scan_e4980a_closes_instrument_if_file_open_fails():
    mod = _load("pica/keysight/Frequency_Scan_E4980A_GUI.py")
    src = inspect.getsource(mod.LCR_Freq_GUI.start_sweep)
    idx_init = src.index("self.backend.initialize_instrument(params)")
    idx_try = src.index("try:", idx_init)
    idx_open = src.index("with open(self.data_filepath", idx_init)
    assert idx_init < idx_try < idx_open


def test_opus_9a_step_fscan_resets_rdgst_htrst_state_at_start():
    for rel_path in (
        "pica/keysight/Step_Frequency_Scan_E4980A_GUI.py",
        "pica/novocontrol/Step_Frequency_Scan_AlphaAN_GUI.py",
    ):
        mod = _load(rel_path)
        src = inspect.getsource(mod.CombinedGUI.start_sequence)
        assert "self._consec_invalid_rdgst = 0" in src, rel_path
        assert "self._last_rdgst = 0" in src, rel_path
        assert "self._last_htr_error = 0" in src, rel_path


@pytest.mark.parametrize("rel_path", [
    "pica/keysight/Frequency_Scan_E4980A_GUI.py",
    "pica/keysight/Step_Frequency_Scan_E4980A_GUI.py",
    "pica/keysight/Step_Frequency_Scan_L340_E4980A_GUI.py",
    "pica/keysight/Temprature_Scan_E4980A_GUI.py",
    "pica/keysight/Temprature_Scan_L340_E4980A_GUI.py",
    "pica/keysight/Temprature_Scan_Passive_E4980A_GUI.py",
    "pica/keysight/Temprature_Scan_Passive_L340_E4980A_GUI.py",
    "pica/keysight/Temprature_Scan_Passive_CC34_E4980A_GUI.py",
])
def test_opus_9b_e4980a_wrong_idn_does_not_write_bias_scpi_on_cleanup(rel_path):
    mod = _load(rel_path)
    writes = []
    closed = []

    class _WrongDevice:
        timeout = 10000

        def query(self, cmd):
            if cmd == "*IDN?":
                return "KEITHLEY INSTRUMENTS INC.,MODEL 2400"
            return "0"

        def write(self, cmd):
            writes.append(cmd)

        def close(self):
            closed.append(True)

    be = mod.LCR_Backend()
    be.rm = SimpleNamespace(open_resource=lambda addr: _WrongDevice())
    with pytest.raises(ConnectionError):
        be.initialize_instrument({"lcr_visa": "GPIB0::17::INSTR", "ac_bias": 1.0, "dc_bias": 0.0})

    assert writes == [], (rel_path, writes)
    assert closed == [True], rel_path
    assert be.instrument is None


@pytest.mark.parametrize("rel_path", [
    "pica/keysight/Temprature_Scan_Passive_CC34_E4980A_GUI.py",
    "pica/novocontrol/Temprature_Scan_Passive_CC34_AlphaAN_GUI.py",
])
def test_opus_9c_cc34_kill_only_confirms_on_opc_1_not_0(rel_path):
    mod = _load(rel_path)

    def _run_kill(opc_reply):
        writes = []
        queries = []

        class _FakeCC34:
            link = SimpleNamespace(query=lambda cmd: (queries.append(cmd), opc_reply)[1])

            def stop_control_loops(self):
                writes.append("STOP")

        cb = mod.Combined_Backend.__new__(mod.Combined_Backend)
        cb.cryocon = _FakeCC34()
        cb.kill_heater_confirmed = None
        with patch.object(mod.time, "sleep"):
            tripped = cb.check_safety_kill(405.0)
        return tripped, cb.kill_heater_confirmed, writes, queries

    tripped1, conf1, w1, q1 = _run_kill("1")
    assert tripped1 is True and conf1 is True and w1 == ["STOP"] and q1 == ["*OPC?"]

    tripped0, conf0, w0, q0 = _run_kill("0")
    assert tripped0 is True and conf0 is False and w0 == ["STOP", "STOP", "STOP"]
    assert q0 == ["*OPC?"] * 9

    # Recovery on attempt 2: 3 failed polls on attempt 1, then '1' on attempt 2.
    replies = iter(["0", "0", "0", "1"])
    w_rec = []

    class _RecoverCC34:
        link = SimpleNamespace(query=lambda cmd: next(replies))

        def stop_control_loops(self):
            w_rec.append("STOP")

    cb2 = mod.Combined_Backend.__new__(mod.Combined_Backend)
    cb2.cryocon = _RecoverCC34()
    cb2.kill_heater_confirmed = None
    with patch.object(mod.time, "sleep"):
        assert cb2.check_safety_kill(405.0) is True
    assert cb2.kill_heater_confirmed is True
    assert w_rec == ["STOP", "STOP"]


@pytest.mark.parametrize("rel_path", [
    "pica/keysight/Step_Frequency_Scan_E4980A_GUI.py",
    "pica/keysight/Step_Frequency_Scan_L340_E4980A_GUI.py",
])
def test_pass2_4a_step_e4980a_worker_done_preserves_final_status_banner(rel_path):
    import queue as _q
    mod = _load(rel_path)
    app = mod.CombinedGUI.__new__(mod.CombinedGUI)
    app.gui_queue = _q.Queue()
    app.worker_thread = None
    app._final_status = False
    app.CLR_HEADER = "#222"
    app.CLR_ACCENT_RED = "#f00"
    statuses = []
    app._update_status_ui = lambda text, color: statuses.append((text, color))
    app.set_ui_state = lambda running=False: None
    app._set_keep_awake = lambda on: None
    app.log = lambda msg: None
    app._beep = lambda times=1: None

    # Final red banner must survive worker_done
    app._put_gui_msg("status", text="HEATER OFF NOT CONFIRMED — CHECK INSTRUMENT",
                     color=app.CLR_ACCENT_RED, final=True)
    app._put_gui_msg("worker_done")
    app._process_gui_queue()
    assert statuses == [("HEATER OFF NOT CONFIRMED — CHECK INSTRUMENT", "#f00")]

    # Non-final status (e.g. user stop) still transitions to IDLE on worker_done
    statuses.clear()
    app._final_status = False
    app._put_gui_msg("status", text="STOPPING...", color="#888")
    app._put_gui_msg("worker_done")
    app._process_gui_queue()
    assert statuses[-1] == ("IDLE", "#222")


@pytest.mark.parametrize("rel_path", [
    "pica/novocontrol/Temprature_Scan_AlphaAN_GUI.py",
    "pica/keysight/Temprature_Scan_E4980A_GUI.py",
])
def test_pass2_4b_temp_scan_propagates_unconfirmed_heater_off_on_finalize(rel_path):
    mod = _load(rel_path)
    cb = mod.Combined_Backend.__new__(mod.Combined_Backend)
    lcr_closed = []
    cb.lakeshore = SimpleNamespace(close=lambda: False)
    cb.lcr = SimpleNamespace(close_instrument=lambda: lcr_closed.append(True))
    cb.kill_heater_confirmed = None

    assert cb.close_instruments() is False
    assert cb.last_heater_off_confirmed is False
    assert lcr_closed == [True]

    gui = mod.Integrated_CT_GUI.__new__(mod.Integrated_CT_GUI)
    gui.backend = cb
    gui.start_button = SimpleNamespace(config=lambda **kw: None)
    gui.scan_button = SimpleNamespace(config=lambda **kw: None)
    gui._set_inputs_locked = lambda locked: None
    gui._drain_queue_at_stop = lambda: None
    gui._stopping = True
    gui._close_after_stop = False
    gui._startup_error = None
    gui.CLR_STATUS_BAD = "#f00"
    logs, banners, statuses, bells = [], [], [], []
    gui.log = logs.append
    gui._banner = banners.append
    gui._set_status = lambda txt, *a: statuses.append(txt)
    gui._alert_bell = lambda: bells.append(True)
    gui.root = SimpleNamespace(bell=lambda: bells.append(True), destroy=lambda: None)

    warns, infos = [], []
    with patch.object(mod.messagebox, "showwarning", side_effect=lambda *a: warns.append(a)), \
         patch.object(mod.messagebox, "showinfo", side_effect=lambda *a: infos.append(a)):
        gui._finalize_stop(from_user=True)

    assert any("HEATER OFF NOT CONFIRMED" in m for m in logs)
    assert len(warns) == 1
    assert infos == []
    assert bells


@pytest.mark.parametrize("rel_path,cls_name", [
    ("pica/keysight/CV_KE4980A_GUI.py", "E4980ALink"),
    ("pica/keysight/Instrument_Control/CV_KE4980A_Simple_Instrument_Control.py", "E4980ALink"),
])
def test_pass2_10b_cv_identify_closes_wrong_instrument_before_raising(rel_path, cls_name):
    mod = _load(rel_path)
    cls = getattr(mod, cls_name)
    link = cls.__new__(cls)
    writes = []
    closed = []
    link.inst = SimpleNamespace(
        query=lambda cmd: "KEITHLEY INSTRUMENTS,MODEL 2400,12345",
        write=lambda cmd: writes.append(cmd),
        close=lambda: closed.append(True),
    )
    link.idn = ""
    link.opt = ""
    link.has_opt001 = False

    with pytest.raises(RuntimeError, match="Not an E4980A"):
        link.identify()

    assert closed == [True]
    assert link.inst is None
    assert writes == []
