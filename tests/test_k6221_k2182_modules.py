"""
Tests for the 9 non-Delta (separate GPIB) Keithley 6221 + 2182/2182A modules
in pica/keithley/k6221_2182/.

No real hardware or Tk window is opened. All VISA traffic runs against mock
instrument sessions verifying manual-backed SCPI sequences:
  - K6221: *RST, *OPC?, *CLS, SOUR:CURR:RANG / AUTO, SOUR:CURR:COMP (NOT
    SOUR:DELT:PROT), SOUR:CURR, OUTP ON/OFF, SOUR:CLE:IMM, STAT:MEAS:COND?
    bit B3 (value 8 = Compliance, error/status +114), NO SOUR:FUNC CURR.
  - K2182/2182A: *RST, *OPC?, *CLS, :INIT:CONT OFF; :ABOR, DCV ch1 autorange,
    :TRIG:SOUR IMM, :SAMP:COUN 2, LPAS/DFIL query+toggle+readback,
    :TRAC:CLE + :READ? (NO wait_for_srq, NO RS-232 passthrough).
"""

import csv
import importlib.util
import math
import os
import queue
import sys
import threading
import time
import types
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parent.parent
PKG_DIR = ROOT / "pica" / "keithley" / "k6221_2182"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

MODULE_NAMES = [
    "IV_K6221_K2182_GUI.py",
    "RT_K6221_K2182_L350_T_Control_GUI.py",
    "RT_K6221_K2182_L340_T_Control_GUI.py",
    "RT_K6221_K2182_CCR_T_Control_GUI.py",
    "RT_K6221_K2182_L350_T_Sensing_GUI.py",
    "RT_K6221_K2182_L340_T_Sensing_GUI.py",
    "RT_K6221_K2182_CC34_T_Sensing_GUI.py",
    "RT_K6221_K2182_CCR_T_Sensing_GUI.py",
    "R_vs_Time_K6221_K2182_GUI.py",
]

CCR_MODULES = [
    "RT_K6221_K2182_CCR_T_Control_GUI.py",
    "RT_K6221_K2182_CCR_T_Sensing_GUI.py",
]

SENSING_MODULES = [
    "RT_K6221_K2182_L350_T_Sensing_GUI.py",
    "RT_K6221_K2182_L340_T_Sensing_GUI.py",
    "RT_K6221_K2182_CC34_T_Sensing_GUI.py",
    "RT_K6221_K2182_CCR_T_Sensing_GUI.py",
]


def _load(filename):
    path = PKG_DIR / filename
    name = "k6221_k2182_test_" + path.stem
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _extract_block(path: Path, start: str, end: str) -> str:
    txt = path.read_text(encoding="utf-8")
    return txt[txt.index(start):txt.index(end) + len(end)]


class FakeK6221:
    def __init__(self, idn="KEITHLEY INSTRUMENTS INC.,MODEL 6221,1234567,D03",
                 cond=2, even=0, fail_opc=False, block_output=False,
                 err_queue=None, fail_cond=False):
        self.idn = idn
        self.cond = cond
        self.even = even
        self.fail_opc = fail_opc
        self.block_output = block_output
        self.err_queue = list(err_queue) if err_queue is not None else []
        self.fail_cond = fail_cond
        self.output_on = False
        self.timeout = 0
        self.writes = []
        self.queries = []
        self.clears = 0
        self.closed = False

    def clear(self):
        self.clears += 1

    def write(self, cmd):
        self.writes.append(cmd)
        up = cmd.strip().upper()
        if up == "OUTP ON":
            self.output_on = not self.block_output
        elif up in ("OUTP OFF", "SOUR:CLE:IMM", "*RST"):
            self.output_on = False

    def query(self, cmd):
        self.queries.append(cmd)
        up = cmd.strip().upper()
        if up == "*IDN?":
            return self.idn
        if up == "*OPC?":
            if self.fail_opc:
                raise RuntimeError("VI_ERROR_TMO")
            return "1"
        if up == "OUTP?":
            return "1" if self.output_on else "0"
        if up == "STAT:MEAS:COND?":
            if self.fail_cond:
                raise RuntimeError("VI_ERROR_TMO")
            return str(self.cond)
        if up == "STAT:MEAS:EVEN?":
            val = self.even
            self.even = 0
            return str(val)
        if up in ("SYST:ERR?", ":SYST:ERR?"):
            if self.err_queue:
                return self.err_queue.pop(0)
            return '0,"No error"'
        return "0"

    def close(self):
        self.closed = True


class FakeK2182:
    def __init__(self, idn="KEITHLEY INSTRUMENTS INC.,MODEL 2182,7654321,C01",
                 readings=(1.2e-3, 1.4e-3), lpas="0", dfil="1",
                 fail_read=False, fail_trac_cle=False, fail_opc=False,
                 err_queue=None, lpas_readback=None):
        self.idn = idn
        self.readings = list(readings)
        self.lpas = lpas
        self.dfil = dfil
        self.lpas_readback = lpas_readback
        self.fail_read = fail_read
        self.fail_trac_cle = fail_trac_cle
        self.fail_opc = fail_opc
        self.err_queue = list(err_queue) if err_queue is not None else []
        self.timeout = 0
        self.timeouts_seen = []
        self.writes = []
        self.queries = []
        self.clears = 0
        self.closed = False

    def clear(self):
        self.clears += 1

    def write(self, cmd):
        self.writes.append(cmd)
        if self.fail_trac_cle and cmd == ":TRAC:CLE":
            raise RuntimeError("VI_ERROR_TMO on :TRAC:CLE")
        up = cmd.upper()
        if up.startswith(":SENS:VOLT:CHAN1:LPAS "):
            if self.lpas_readback == "FAIL":
                raise RuntimeError("LPAS write failed")
            if self.lpas_readback is not None:
                self.lpas = self.lpas_readback
            else:
                val = up.split()[-1]
                self.lpas = "1" if val == "ON" else "0"
        elif up.startswith(":SENS:VOLT:CHAN1:DFIL "):
            val = up.split()[-1]
            self.dfil = "1" if val == "ON" else "0"

    def query(self, cmd):
        self.queries.append(cmd)
        if cmd == "*IDN?":
            return self.idn
        if cmd == "*OPC?":
            if self.fail_opc:
                raise RuntimeError("VI_ERROR_TMO")
            return "1"
        if cmd == ":SENS:VOLT:CHAN1:LPAS?":
            if self.lpas_readback == "EMPTY":
                return ""
            return self.lpas
        if cmd == ":SENS:VOLT:CHAN1:DFIL?":
            return self.dfil
        if cmd == ":SYST:ERR?":
            self.timeouts_seen.append(self.timeout)
            if self.err_queue:
                return self.err_queue.pop(0)
            return '-200,"Execution error"'
        return "0"

    def query_ascii_values(self, cmd):
        self.queries.append(cmd)
        if self.fail_read:
            raise RuntimeError("VI_ERROR_TMO")
        return list(self.readings)

    def close(self):
        self.closed = True


class FakeTempCtrl:
    def __init__(self, idn="LSCI,MODEL350,1234,1.0", temp="300.0"):
        self.idn = idn
        self.temp = temp
        self.timeout = 0
        self.read_termination = "\n"
        self.write_termination = "\n"
        self.writes = []
        self.queries = []
        self.closed = False

    def write(self, cmd):
        self.writes.append(cmd)

    def query(self, cmd):
        self.queries.append(cmd)
        if cmd == "*IDN?":
            return self.idn
        if cmd.startswith("KRDG?"):
            return self.temp
        if cmd.startswith("RDGST?"):
            return "0"
        if cmd.startswith("RANGE?"):
            return "0"
        if cmd.startswith("CSET?"):
            return "A,1,1,1"
        if cmd.startswith("CMODE?"):
            return "1"
        if cmd.startswith("CLIMIT?"):
            return "325,0,0,1,5"
        if cmd.startswith("INPUT?"):
            return f"{self.temp}K"
        if cmd.endswith("UNITS?"):
            return "K"
        return "0"

    def close(self):
        self.closed = True


class FakeRM:
    def __init__(self, mapping):
        self.mapping = mapping

    def open_resource(self, addr):
        return self.mapping[addr]

    def list_resources(self):
        return tuple(self.mapping.keys())


# -----------------------------------------------------------------------------
# 1. Static architecture, import, self-containedness, and asset paths
# -----------------------------------------------------------------------------
@pytest.mark.parametrize("filename", MODULE_NAMES)
def test_module_imports_cleanly_and_is_self_contained(filename):
    path = PKG_DIR / filename
    assert path.exists(), f"Missing {path}"
    mod = _load(filename)
    assert mod.K6221_MAX_CURRENT_A == 0.105
    assert mod.K6221_MIN_COMPLIANCE_V == 0.1
    assert mod.K6221_MAX_COMPLIANCE_V == 105.0
    assert mod.K6221_COMPLIANCE_BIT == 8
    assert mod.K6221_ADDRESS_HINT == "::13::"
    assert mod.K2182_ADDRESS_HINT == "::7::"

    txt = path.read_text(encoding="utf-8")
    for line_no, ln in enumerate(txt.splitlines(), 1):
        stripped = ln.lstrip()
        if stripped.startswith("#"):
            continue
        # pica.logo is the one shared import the repo allows, always with a
        # standalone fallback (see tests/test_repo_wide_guards.py).
        if not stripped.startswith("from pica.logo import "):
            assert "from pica." not in ln, f"{filename}:{line_no}: cross-module import"
        assert "wait_for_srq" not in ln, f"{filename}:{line_no}: SRQ forbidden"
        assert "SYST:COMM:SER:" not in ln, f"{filename}:{line_no}: RS-232 passthrough forbidden"
        assert "from pymeasure" not in ln, f"{filename}:{line_no}: PyMeasure forbidden"
        assert "Keithley2400" not in ln, f"{filename}:{line_no}: Keithley2400 forbidden"
        assert "terminals_cb" not in ln, f"{filename}:{line_no}: K2400 terminals UI forbidden"
        if "NOT " not in ln and "NO " not in ln:
            assert "SOUR:DELT:PROT" not in ln, f"{filename}:{line_no}: SOUR:DELT:PROT forbidden"
            assert "SOUR:FUNC CURR" not in ln, f"{filename}:{line_no}: SOUR:FUNC CURR forbidden"

    if filename in SENSING_MODULES:
        assert "lakeshore.write('*RST')" not in txt
        assert 'lakeshore.write("*RST")' not in txt


def test_relative_asset_and_util_paths_exist():
    assert (PKG_DIR / ".." / ".." / "utils" / "PlotterUtil_GUI.py").resolve().exists()
    assert (PKG_DIR / ".." / ".." / "utils" / "GPIB_Instrument_Scanner_GUI.py").resolve().exists()
    assert (PKG_DIR / ".." / ".." / "assets" / "LOGO" / "UGC_DAE_CSR_NBG.png").resolve().exists()


def test_ccr_blocks_byte_identical_and_ascii():
    ref_path = ROOT / "pica" / "keithley" / "k2400_2182" / "RT_K2400_K2182_CCR_T_Control_GUI.py"
    ref_ccr = _extract_block(ref_path, "# CCR COMMON BLOCK", "# END OF CCR COMMON BLOCK")
    ref_api = _extract_block(ref_path, "# PARAMETER API BLOCK", "# END OF PARAMETER API BLOCK")
    assert ref_ccr.isascii() and ref_api.isascii()
    for filename in CCR_MODULES:
        p = PKG_DIR / filename
        assert _extract_block(p, "# CCR COMMON BLOCK", "# END OF CCR COMMON BLOCK") == ref_ccr
        assert _extract_block(p, "# PARAMETER API BLOCK", "# END OF PARAMETER API BLOCK") == ref_api


# -----------------------------------------------------------------------------
# 2. Validation and low-level helper behavior
# -----------------------------------------------------------------------------
def test_validation_and_idn_checks():
    mod = _load("IV_K6221_K2182_GUI.py")
    mod.validate_k6221_idn("KEITHLEY INSTRUMENTS,MODEL 6221,1,D03")
    mod.validate_k2182_idn("KEITHLEY INSTRUMENTS,MODEL 2182,1,C01")
    mod.validate_k2182_idn("KEITHLEY INSTRUMENTS,MODEL 2182A,1,C02")

    with pytest.raises(RuntimeError):
        mod.validate_k6221_idn("KEITHLEY INSTRUMENTS,MODEL 2400,1,C32")
    with pytest.raises(RuntimeError):
        mod.validate_k2182_idn("LSCI,MODEL350,1,1")

    mod.validate_k6221_current(0.105)
    mod.validate_k6221_current(-0.105)
    mod.validate_k6221_current(0.0, allow_zero=True)
    for bad_i in (0.0, 0.106, -0.106, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            mod.validate_k6221_current(bad_i, allow_zero=False)

    mod.validate_k6221_compliance(0.1)
    mod.validate_k6221_compliance(105.0)
    for bad_v in (0.0, 0.09, 105.1, -5.0, float("nan")):
        with pytest.raises(ValueError):
            mod.validate_k6221_compliance(bad_v)


def test_setup_compliance_ramp_and_shutdown_helpers():
    mod = _load("IV_K6221_K2182_GUI.py")
    k6221 = FakeK6221(cond=8)
    k2182 = FakeK2182(readings=(1.0e-3, 3.0e-3), lpas="1", dfil="0")

    with mock.patch.object(mod.time, "sleep", return_value=None):
        last_i = mod.setup_k6221(k6221, 10.0, current_range_a=2e-3, initial_current_a=1e-3)
        flt = mod.setup_k2182(k2182, enable_lpas=False, enable_dfil=True, log_fn=lambda _m: None)

    assert last_i == pytest.approx(1e-3)
    assert "*RST" in k6221.writes
    assert "*OPC?" in k6221.queries
    assert "*CLS" in k6221.writes
    assert "SOUR:CURR:COMP 10" in k6221.writes
    assert "OUTP ON" in k6221.writes
    assert not any("SOUR:FUNC" in c for c in k6221.writes)
    assert not any("SOUR:DELT" in c for c in k6221.writes)
    assert k6221.timeout == 10000

    assert mod.k6221_compliance_tripped(k6221) is True
    k6221.cond = 2  # Interlock bit only, NOT compliance
    assert mod.k6221_compliance_tripped(k6221) is False

    # 2182 setup & filter toggle
    assert k2182.timeout == 30000
    assert "*RST" in k2182.writes and "*OPC?" in k2182.queries
    assert ":INIT:CONT OFF; :ABOR" in k2182.writes
    assert ":SENS:VOLT:CHAN1:LPAS OFF" in k2182.writes
    assert ":SENS:VOLT:CHAN1:DFIL ON" in k2182.writes
    assert flt["k2182_lpas_initial"] == "ON" and flt["k2182_lpas_final"] == "OFF"
    assert flt["k2182_dfil_initial"] == "OFF" and flt["k2182_dfil_final"] == "ON"

    v = mod.read_k2182_voltage(k2182)
    assert v == pytest.approx(2.0e-3)
    assert ":TRAC:CLE" in k2182.writes and ":READ?" in k2182.queries

    # Overflow reading -> NaN
    k2182.readings = [9.91e37, 9.91e37]
    assert math.isnan(mod.read_k2182_voltage(k2182))

    # Error detail includes :SYST:ERR?
    k2182.fail_read = True
    with pytest.raises(RuntimeError, match="SYST:ERR"):
        mod.read_k2182_voltage(k2182)

    # Safe shutdown never raises
    with mock.patch.object(mod.time, "sleep", return_value=None):
        probs = mod.shutdown_k6221(k6221, last_current_a=1e-3, close=True)
    assert probs == []
    assert "SOUR:CURR 0" in k6221.writes
    assert "OUTP OFF" in k6221.writes
    assert "SOUR:CLE:IMM" in k6221.writes
    assert k6221.closed is True


# -----------------------------------------------------------------------------
# 3. Mock run paths across IV, R vs Time, and all RT modules
# -----------------------------------------------------------------------------
def test_iv_backend_mock_run():
    mod = _load("IV_K6221_K2182_GUI.py")
    k6221 = FakeK6221(cond=0)
    k2182 = FakeK2182(readings=(2.5e-3, 2.5e-3))
    backend = mod.IV_Backend()
    backend.rm = FakeRM({"GPIB0::13::INSTR": k6221, "GPIB0::7::INSTR": k2182})
    with mock.patch.object(mod.time, "sleep", return_value=None):
        backend.connect("GPIB0::13::INSTR", "GPIB0::7::INSTR", log=lambda _m: None)
        backend.configure_instruments(12.0, 5e-3, enable_lpas=False, enable_dfil=True, log=lambda _m: None)
        v, tripped = backend.measure_voltage_at_current(1e-3, 0.0, wait=lambda _s: False)
        backend.shutdown(log=lambda _m: None)
    assert v == pytest.approx(2.5e-3)
    assert tripped is False
    assert "SOUR:CURR:COMP 12" in k6221.writes
    assert "OUTP OFF" in k6221.writes and "SOUR:CLE:IMM" in k6221.writes
    assert k6221.closed and k2182.closed


def test_r_vs_time_worker_mock_run(tmp_path):
    mod = _load("R_vs_Time_K6221_K2182_GUI.py")
    k6221 = FakeK6221(cond=8)
    k2182 = FakeK2182(readings=(5.0e-3, 5.0e-3), lpas="0", dfil="1")
    ls350 = FakeTempCtrl(temp="295.125")

    gui = object.__new__(mod.RVsTimeK6221K2182GUI)
    gui.worker_done = threading.Event()
    gui._open_rm = lambda: FakeRM({
        "GPIB0::13::INSTR": k6221,
        "GPIB0::7::INSTR": k2182,
        "GPIB0::12::INSTR": ls350,
    })

    out_csv = tmp_path / "run_time.csv"
    cfg = {
        "sample": "Test_Sample",
        "current": 1e-3,
        "compliance": 5.0,
        "delay": 0.01,
        "duration_s": 0.001,  # stop after first point
        "window": 3,
        "k_visa": "GPIB0::13::INSTR",
        "k2182_visa": "GPIB0::7::INSTR",
        "ls350_visa": "GPIB0::12::INSTR",
        "input": "A",
        "filepath": str(out_csv),
        "out_dir": str(tmp_path),
        "enable_2182_analog_filter": False,
        "enable_2182_digital_filter": True,
    }
    q = queue.Queue()
    stop_event = threading.Event()
    with mock.patch.object(mod.time, "sleep", return_value=None):
        gui._run_worker(cfg, q, stop_event)

    assert gui.worker_done.is_set()
    assert out_csv.exists()
    raw = out_csv.read_text(encoding="utf-8")
    assert raw.isascii()
    assert "2182_LPAS=OFF; 2182_DFIL=ON" in raw
    lines = raw.splitlines()
    # '#' comment lines must NOT be wrapped in double quotes by csv.writer
    assert lines[0].startswith("# ") and not lines[0].startswith('"#')
    assert lines[1].startswith("# ") and not lines[1].startswith('"#')
    rows = list(csv.reader(lines))
    assert "Compliance" in rows[2]
    assert rows[3][6] == "1"  # bit B3 compliance tripped
    assert "SOUR:CURR:COMP 5" in k6221.writes
    assert "OUTP OFF" in k6221.writes and "SOUR:CLE:IMM" in k6221.writes
    assert k6221.closed and k2182.closed and ls350.closed
    assert not any("RST" in w.upper() for w in ls350.writes)


@pytest.mark.parametrize("filename,cls_name,ctrl_idn,is_l340_sens", [
    ("RT_K6221_K2182_L350_T_Control_GUI.py", "VT_Backend", "LSCI,MODEL350,1,1", False),
    ("RT_K6221_K2182_L340_T_Control_GUI.py", "VT_Backend", "LSCI,MODEL340,1,1", False),
    ("RT_K6221_K2182_L350_T_Sensing_GUI.py", "VT_Backend_Passive", "LSCI,MODEL350,1,1", False),
    ("RT_K6221_K2182_L340_T_Sensing_GUI.py", "VT_Backend_Passive", "LSCI,MODEL340,1,1", True),
    ("RT_K6221_K2182_CC34_T_Sensing_GUI.py", "VT_Backend_Passive", "Cryo-con,24C,1,1", False),
])
def test_non_ccr_rt_backend_mock_run(filename, cls_name, ctrl_idn, is_l340_sens):
    mod = _load(filename)
    k6221 = FakeK6221(cond=0)
    k2182 = FakeK2182(readings=(4.0e-3, 6.0e-3))
    temp_ctrl = FakeTempCtrl(idn=ctrl_idn, temp="100.0")
    backend = getattr(mod, cls_name)()
    fake_rm = FakeRM({
        "GPIB0::13::INSTR": k6221,
        "GPIB0::7::INSTR": k2182,
        "GPIB0::12::INSTR": temp_ctrl,
    })
    backend.rm = fake_rm
    with mock.patch.object(mod.time, "sleep", return_value=None), \
            mock.patch.object(mod, "pyvisa", types.SimpleNamespace(ResourceManager=lambda: fake_rm)):
        backend.connect("GPIB0::13::INSTR", "GPIB0::7::INSTR", "GPIB0::12::INSTR")
        if is_l340_sens:
            backend.configure_instruments(1.0, 10.0, heater_off=True, enable_lpas=False, enable_dfil=True)
        else:
            backend.configure_instruments(1.0, 10.0, enable_lpas=False, enable_dfil=True)
        meas = backend.get_measurement()
        backend.shutdown()

    assert meas[0] == pytest.approx(100.0)
    assert meas[1] == pytest.approx(5.0e-3)
    assert "SOUR:CURR:COMP 10" in k6221.writes
    assert "OUTP ON" in k6221.writes
    assert "OUTP OFF" in k6221.writes and "SOUR:CLE:IMM" in k6221.writes
    assert ":TRAC:CLE" in k2182.writes and ":READ?" in k2182.queries
    assert k6221.closed and k2182.closed
    if filename in SENSING_MODULES:
        assert not any("RST" in w.upper() for w in temp_ctrl.writes)


@pytest.mark.parametrize("filename", CCR_MODULES)
def test_ccr_rt_helpers_mock_run(filename):
    mod = _load(filename)
    k6221 = FakeK6221(cond=8)
    k2182 = FakeK2182(readings=(1.5e-3, 2.5e-3))
    rm = FakeRM({"GPIB0::13::INSTR": k6221, "GPIB0::7::INSTR": k2182})

    dev_k, idn_k = mod.connect_k6221(rm, "GPIB0::13::INSTR")
    dev_v, idn_v = mod.connect_k2182(rm, "GPIB0::7::INSTR")
    assert "6221" in idn_k and "2182" in idn_v

    with mock.patch.object(mod.time, "sleep", return_value=None):
        last_i = mod.setup_k6221(dev_k, 15.0, current_range_a=1e-3, initial_current_a=1e-3)
        mod.setup_k2182(dev_v, enable_lpas=False, enable_dfil=True, log_fn=lambda _m: None)
        v = mod.read_k2182_voltage(dev_v)
        assert v == pytest.approx(2.0e-3)
        assert mod.k6221_compliance_tripped(dev_k) is True
        probs = mod.safe_shutdown_k6221(
            ls350=None, ls340=None, k6221=dev_k, k2182=dev_v,
            last_current_a=last_i, turn_off_ls350=False, close_sessions=True,
        )
    assert probs == []
    assert "SOUR:CURR:COMP 15" in k6221.writes
    assert "OUTP OFF" in k6221.writes and "SOUR:CLE:IMM" in k6221.writes
    assert k6221.closed and k2182.closed


# -----------------------------------------------------------------------------
# 4. Expanded P0 / P1 / P2 regression tests (from Neon + Opus review)
# -----------------------------------------------------------------------------
def test_opc_clear_fallback_err_drain_and_read_recovery():
    mod = _load("IV_K6221_K2182_GUI.py")
    k6221 = FakeK6221(fail_opc=True)
    k2182 = FakeK2182(
        fail_opc=True,
        err_queue=['-113,"Undefined header"', '0,"No error"'],
    )
    with mock.patch.object(mod.time, "sleep", return_value=None):
        mod.setup_k6221(k6221, 10.0)
        mod.setup_k2182(k2182, enable_lpas=False, enable_dfil=True, log_fn=lambda _m: None)
    assert k6221.clears == 1
    assert k2182.clears == 1
    assert k2182.queries.count(":SYST:ERR?") == 2

    # Mixed overflow rejects whole reading as NaN
    k2182.readings = [1.0e-3, 9.9e37]
    assert math.isnan(mod.read_k2182_voltage(k2182))

    # :TRAC:CLE error triggers clear(), :ABOR, 2 s timeout cap & restore
    k2182.fail_trac_cle = True
    k2182.timeout = 15000
    k2182.clears = 0
    k2182.timeouts_seen.clear()
    k2182.writes.clear()
    with pytest.raises(RuntimeError, match="SYST:ERR"):
        mod.read_k2182_voltage(k2182)
    assert k2182.clears == 1
    assert ":ABOR" in k2182.writes
    assert k2182.timeouts_seen == [2000]
    assert k2182.timeout == 15000

    # :READ? error also triggers clear(), :ABOR, 2 s timeout cap & restore
    k2182.fail_trac_cle = False
    k2182.fail_read = True
    k2182.clears = 0
    k2182.timeouts_seen.clear()
    k2182.writes.clear()
    with pytest.raises(RuntimeError, match="SYST:ERR"):
        mod.read_k2182_voltage(k2182)
    assert k2182.clears == 1
    assert ":ABOR" in k2182.writes
    assert k2182.timeouts_seen == [2000]
    assert k2182.timeout == 15000


def test_filter_readback_mismatch_failure_and_semicolon_header():
    mod = _load("IV_K6221_K2182_GUI.py")
    assert mod.format_k2182_filter_header(False, True) == "Filters: 2182_LPAS=OFF; 2182_DFIL=ON"

    # Mismatch readback logs WARN instead of confirmed
    logs = []
    k2182_mis = FakeK2182(lpas="0", dfil="1", lpas_readback="0")
    res_mis = mod.configure_k2182_filters(k2182_mis, enable_lpas=True, enable_dfil=True, log_fn=logs.append)
    assert res_mis["k2182_lpas_final"] == "OFF"
    assert any("WARN:" in m and "mismatch" in m for m in logs)
    assert not any("LPAS) confirmed" in m for m in logs)

    # Write/readback failure sets final = 'unknown'
    logs2 = []
    k2182_fail = FakeK2182(lpas="0", dfil="1", lpas_readback="FAIL")
    res_fail = mod.configure_k2182_filters(k2182_fail, enable_lpas=True, enable_dfil=True, log_fn=logs2.append)
    assert res_fail["k2182_lpas_final"] == "unknown"
    assert any("WARN:" in m for m in logs2)


def test_r_vs_time_control_locking():
    mod = _load("R_vs_Time_K6221_K2182_GUI.py")

    class FakeWidget:
        def __init__(self):
            self.state = None

        def config(self, **kw):
            if "state" in kw:
                self.state = kw["state"]

    gui = object.__new__(mod.RVsTimeK6221K2182GUI)
    gui.entries = {"Sample Name": FakeWidget(), "Apply Current (A)": FakeWidget()}
    gui.keithley_cb = FakeWidget()
    gui.k2182_cb = FakeWidget()
    gui.ls350_cb = FakeWidget()
    gui.input_cb = FakeWidget()
    gui.filter_2182_analog_cb = FakeWidget()
    gui.filter_2182_digital_cb = FakeWidget()
    gui.scan_button = FakeWidget()

    gui._set_controls_enabled(False)
    for w in (gui.filter_2182_analog_cb, gui.filter_2182_digital_cb,
              gui.keithley_cb, gui.k2182_cb, gui.ls350_cb, gui.input_cb,
              gui.scan_button, *gui.entries.values()):
        assert w.state == "disabled"

    gui._set_controls_enabled(True)
    assert gui.filter_2182_analog_cb.state == "normal"
    assert gui.filter_2182_digital_cb.state == "normal"
    assert gui.input_cb.state == "readonly"
    assert gui.keithley_cb.state == "normal"


@pytest.mark.parametrize("filename", CCR_MODULES)
def test_ccr_log_classifies_warn_before_error(filename):
    mod = _load(filename)

    class FakeConsole:
        def __init__(self):
            self.inserted = []

        def config(self, **_kw):
            pass

        def insert(self, _pos, text, tag=None):
            self.inserted.append((text, tag))

        def index(self, _spec):
            return "1.0"

        def delete(self, *_a):
            pass

        def see(self, _pos):
            pass

    cls = mod.K6221K2182CCRTControlGUI if hasattr(mod, "K6221K2182CCRTControlGUI") else mod.K6221K2182CCRSensingGUI
    gui = object.__new__(cls)
    gui.console = FakeConsole()
    gui.CONSOLE_MAX_LINES = 500
    gui.log("WARN: K2182/2182A check failed (VisaIOError: timeout)")
    assert gui.console.inserted[-1][1] == "warn"
    gui.log("ERROR: something broke")
    assert gui.console.inserted[-1][1] == "err"


@pytest.mark.parametrize("filename,is_sensing", [
    ("RT_K6221_K2182_CCR_T_Control_GUI.py", False),
    ("RT_K6221_K2182_CCR_T_Sensing_GUI.py", True),
])
def test_ccr_run_worker_mock_execution_and_setup_order(filename, is_sensing, tmp_path):
    """Exercises the real _run_worker() (catches NameError: q, setup order, unquoted CSV # headers)."""
    mod = _load(filename)
    order = []

    class FakeLS350:
        is_connected = True
        idn = "LSCI,MODEL350,1,1"

        def __init__(self):
            self.rm = FakeRM({
                "GPIB0::13::INSTR": k6221,
                "GPIB0::7::INSTR": k2182,
            })

        def connect(self, _addr, timeout_ms=5000):
            return "LSCI,MODEL350,1,1"

        def clear_status(self):
            pass

        def get_input_type(self, _inp):
            return {"sensor": 1, "units": 1}

        def get_heater_setup(self, _out):
            return {"resistance": 1, "max_current": 2, "user_current": 0.0,
                    "display": 1, "display2": 1}

        def get_heater_range(self, _out):
            return 0

        def get_temperature(self, _inp):
            return 300.0

        def get_reading_status(self, _inp):
            return 0

        def get_setpoint(self, _out):
            return 300.0

        def get_heater_output(self, _out):
            return 0.0

        def get_heater_status(self, _out):
            return 0, "no error"

        def check_analog_outputs_active(self):
            return []

        def pin_idle(self, *_a, **_kw):
            pass

        def start_ramp(self, *_a, **_kw):
            pass

        def set_heater_range(self, *_a, **_kw):
            pass

        def set_setpoint(self, *_a, **_kw):
            pass

        def set_pid(self, *_a, **_kw):
            pass

        def set_mout(self, *_a, **_kw):
            pass

        def set_ramp(self, *_a, **_kw):
            pass

        def prepare_output(self, *_a, **_kw):
            pass

        def pin_setpoints(self, *_a, **_kw):
            pass

        def set_output_mode(self, *_a, **_kw):
            pass

        def send_output_settings(self, *_a, **_kw):
            pass

        START_STATUS_WARNING_PREFIXES = mod.LS350Control.START_STATUS_WARNING_PREFIXES

        def apply_tlimit(self, _inp, smax):
            return float(smax), False, ""

        def start_warnings(self, *_a, **_kw):
            return []

        def safe_off(self, *_a, **_kw):
            return []

        def close(self):
            pass

    k6221 = FakeK6221(cond=0)
    k2182 = FakeK2182(readings=(2.0e-3, 2.0e-3), lpas="0", dfil="1")

    orig_setup_k2182 = mod.setup_k2182
    orig_setup_k6221 = mod.setup_k6221

    def spy_setup_2182(*a, **kw):
        order.append("setup_k2182")
        # Also invoke log_fn to verify it pushes into self.data_queue (not undefined q!)
        if kw.get("log_fn"):
            kw["log_fn"]("WARN: synthetic filter note")
        return orig_setup_k2182(*a, **kw)

    def spy_setup_6221(*a, **kw):
        order.append("setup_k6221")
        return orig_setup_k6221(*a, **kw)

    cls = mod.K6221K2182CCRSensingGUI if is_sensing else mod.K6221K2182CCRTControlGUI
    gui = object.__new__(cls)
    gui.data_queue = queue.Queue()
    gui.stop_event = threading.Event()  # set after header/metadata so start-up completes cleanly
    gui.worker_done = threading.Event()
    orig_meta_start = mod.CCRRunMetadata.start

    def _stop_after_header(self_meta, *a, **kw):
        res = orig_meta_start(self_meta, *a, **kw)
        gui.stop_event.set()
        return res
    gui.PROGRAM_VERSION = "1.0"
    gui.CLR_ACCENT_GREEN = "#0f0"
    gui.CLR_FRAME_BG = "#eee"

    out_csv = tmp_path / f"ccr_{'sens' if is_sensing else 'ctrl'}.csv"
    cfg = {
        "sample": "Test_CCR",
        "current": 1e-3,
        "current_ma": 1.0,
        "compliance": 10.0,
        "ls350_visa": "GPIB0::12::INSTR",
        "ls340_visa": "",
        "use_ls340": False,
        "k_visa": "GPIB0::13::INSTR",
        "k2182_visa": "GPIB0::7::INSTR",
        "input": "A",
        "filepath": str(out_csv),
        "delay": 0.1,
        "guard": "Warn only",
        "cutoff": 350.0,
        "stop_temp": None,
        "label_a": "ColdHead",
        "label_b": "SampleStage",
        "rate_cap": False,
        "rate_table": "",
        "tlimit": False,
        "lag_guard": False,
        "ls340_off_start": False,
        "window_s": 30.0,
        "enable_lpas": False,
        "enable_dfil": True,
        "passive_mode": "Natural cooling",
        "target_t": 300.0,
        "rate": 1.0,
        "preset_name": "Default",
        "zones": list(mod.ZONES_CCR_DUAL),
        "rate_caps": (),
        "use_rate_cap": False,
        "out1_full_w": 75.0,
        "out2_full_w": 0.25,
        "active_outputs": (1,),
        "control_delay": 0.1,
        "use_ls350_wait": False,
        "wait_temp": 300.0,
        "tol": 0.5,
        "hold_s": 0.0,
        "check_analog_off": False,
    }

    with mock.patch.object(mod, "LS350Control", FakeLS350), \
            mock.patch.object(mod, "setup_k2182", spy_setup_2182), \
            mock.patch.object(mod, "setup_k6221", spy_setup_6221), \
            mock.patch.object(mod.CCRRunMetadata, "start", _stop_after_header), \
            mock.patch.object(mod.time, "sleep", return_value=None):
        gui._run_worker(cfg)

    assert gui.worker_done.is_set()
    assert order == ["setup_k2182", "setup_k6221"]
    msgs = []
    while not gui.data_queue.empty():
        msgs.append(gui.data_queue.get_nowait())
    assert not any(k == "error" for k, _ in msgs), f"Worker errored: {msgs}"
    assert any("WARN: synthetic filter note" in str(v) for k, v in msgs if k == "log")
    assert out_csv.exists()
    raw = out_csv.read_text(encoding="utf-8")
    assert raw.isascii()
    assert "2182_LPAS=OFF; 2182_DFIL=ON" in raw
    for ln in raw.splitlines():
        if ln.startswith('"#'):
            raise AssertionError(f"CSV comment line wrapped in quotes: {ln}")


@pytest.mark.parametrize("filename", MODULE_NAMES)
def test_no_stale_2400_rear_or_prot_trip_text(filename):
    txt = (PKG_DIR / filename).read_text(encoding="utf-8")
    in_ccr = in_api = False
    for i, ln in enumerate(txt.splitlines(), 1):
        if "# CCR COMMON BLOCK" in ln:
            in_ccr = True
        if "# END OF CCR COMMON BLOCK" in ln:
            in_ccr = False
        if "# PARAMETER API BLOCK" in ln:
            in_api = True
        if "# END OF PARAMETER API BLOCK" in ln:
            in_api = False
        if in_ccr or in_api:
            continue
        for bad in ("2400", "Rear", "PROT:TRIP"):
            assert bad not in ln, f"{filename}:{i}: leftover {bad!r}: {ln.strip()}"


# -----------------------------------------------------------------------------
# 5. SCPI & safety hardening tests (Opus 5.5 + Opus 5.6 + Neon review)
# -----------------------------------------------------------------------------
def test_setup_k6221_outp_readback_interlock_and_compliance_states():
    mod = _load("IV_K6221_K2182_GUI.py")

    # Blocked output (open interlock +402) must raise and log error queue
    logs = []
    k_blocked = FakeK6221(
        block_output=True,
        err_queue=['+402,"Output blocked by interlock"', '0,"No error"'],
    )
    with mock.patch.object(mod.time, "sleep", return_value=None):
        with pytest.raises(RuntimeError, match="402"):
            mod.setup_k6221(k_blocked, 10.0, log_fn=logs.append)
    assert "OUTP?" in k_blocked.queries
    assert any("402" in m for m in logs)

    # Latched STAT:MEAS:EVEN? bit B3=8 is caught even if COND? is clear
    k_even = FakeK6221(cond=2, even=8)
    assert mod.k6221_compliance_tripped(k_even) is True
    assert mod.k6221_compliance_tripped(k_even) is False  # cleared on read
    # Numbers of the lab 6221, 28 Dec 2026: 128 is no fault, bit 3 is compliance.
    for cond, even, tripped in (("128\n", "0\n", False), ("136\n", "0\n", True), ("128\n", "169\n", True)):
        assert mod.k6221_compliance_tripped(FakeK6221(cond=cond, even=even)) is tripped, (cond, even)

    # Query failure returns None (unknown), never silently False
    k_fail = FakeK6221(fail_cond=True)
    assert mod.k6221_compliance_tripped(k_fail) is None


def test_setup_k2182_repeating_filter_and_error_queue_logging():
    mod = _load("IV_K6221_K2182_GUI.py")
    logs = []
    k2182 = FakeK2182(err_queue=['-113,"Undefined header"', '0,"No error"'])
    with mock.patch.object(mod.time, "sleep", return_value=None):
        mod.setup_k2182(k2182, enable_lpas=False, enable_dfil=True, log_fn=logs.append)
    assert ":SENS:VOLT:CHAN1:DFIL:TCON REP" in k2182.writes
    assert ":SENS:VOLT:CHAN1:DFIL:WIND 0" in k2182.writes
    assert any("-113" in m for m in logs)


def test_l350_control_idn_no_rst_ramp_order_and_shutdown_order():
    mod = _load("RT_K6221_K2182_L350_T_Control_GUI.py")

    # Wrong LS350 IDN rejected before any write
    k6221 = FakeK6221()
    k2182 = FakeK2182()
    wrong_ls = FakeTempCtrl(idn="LSCI,MODEL340,1,1")
    be = mod.VT_Backend()
    be.rm = FakeRM({
        "GPIB0::13::INSTR": k6221,
        "GPIB0::7::INSTR": k2182,
        "GPIB0::12::INSTR": wrong_ls,
    })
    with pytest.raises(RuntimeError, match="Model 350"):
        be.connect("GPIB0::13::INSTR", "GPIB0::7::INSTR", "GPIB0::12::INSTR")
    assert wrong_ls.writes == []
    assert k6221.closed and k2182.closed and wrong_ls.closed

    # Valid LS350: no *RST, OUTMODE 1,1,1,0 sent, ramp order pins setpoint first
    k6221 = FakeK6221()
    k2182 = FakeK2182()
    ls350 = FakeTempCtrl(idn="LSCI,MODEL350,1,1", temp="250.0")
    be2 = mod.VT_Backend()
    be2.rm = FakeRM({
        "GPIB0::13::INSTR": k6221,
        "GPIB0::7::INSTR": k2182,
        "GPIB0::12::INSTR": ls350,
    })
    with mock.patch.object(mod.time, "sleep", return_value=None):
        be2.connect("GPIB0::13::INSTR", "GPIB0::7::INSTR", "GPIB0::12::INSTR")
        be2.configure_instruments(1.0, 10.0)
        be2.start_ramp(300.0, -2.5)  # negative rate -> abs(2.5)
        be2.shutdown()

    assert "*RST" not in ls350.writes
    assert "OUTMODE 1,1,1,0" in ls350.writes
    # Explicit pre-config safe clears before OUTMODE (and no blind HTRSET overwrite)
    i_range0 = ls350.writes.index("RANGE 1,0")
    i_ramp0 = ls350.writes.index("RAMP 1,0,0")
    i_mout0 = ls350.writes.index("MOUT 1,0")
    i_outmode = ls350.writes.index("OUTMODE 1,1,1,0")
    assert not any(w.startswith("HTRSET ") for w in ls350.writes)
    assert "HTRSET? 1" in ls350.queries
    assert max(i_range0, i_ramp0, i_mout0) < i_outmode
    # Ramp sequence pins setpoint before RAMP on and target
    i_pin = ls350.writes.index("SETP 1,250.000")
    i_ramp_on = ls350.writes.index("RAMP 1,1,2.5")
    i_target = ls350.writes.index("SETP 1,300.0")
    i_range5 = ls350.writes.index("RANGE 1,5")
    assert i_pin < i_ramp_on < i_target < i_range5
    assert ":INIT:CONT ON" in k2182.writes
    assert ls350.writes.count("RANGE 1,0") >= 2  # setup + shutdown


def test_l350_and_l340_control_shutdown_heater_off_survives_ramp_write_failure():
    class FailRampCtrl(FakeTempCtrl):
        def write(self, cmd):
            self.writes.append(cmd)
            if cmd.strip().upper().startswith("RAMP"):
                raise RuntimeError("RAMP write failed")

    # LS350 Control
    mod350 = _load("RT_K6221_K2182_L350_T_Control_GUI.py")
    ctrl350 = FailRampCtrl(idn="LSCI,MODEL350,1,1")
    be350 = mod350.VT_Backend()
    be350.lakeshore = ctrl350
    be350.k6221 = FakeK6221()
    be350.k2182 = FakeK2182()
    ok350 = be350.shutdown(log_fn=lambda _m: None)
    assert ok350 is True
    assert ctrl350.writes[0] == "RANGE 1,0"

    # LS340 Control
    mod340 = _load("RT_K6221_K2182_L340_T_Control_GUI.py")
    ctrl340 = FailRampCtrl(idn="LSCI,MODEL340,1,1")
    be340 = mod340.VT_Backend()
    be340.lakeshore = ctrl340
    be340.k6221 = FakeK6221()
    be340.k2182 = FakeK2182()
    ok340 = be340.shutdown(log_fn=lambda _m: None)
    assert ok340 is True
    assert ctrl340.writes[0] == "RANGE 0"


@pytest.mark.parametrize("filename", MODULE_NAMES)
def test_all_9_modules_restore_2182_init_cont_on_and_pass_log_fn_to_setup_k6221(filename):
    txt = (PKG_DIR / filename).read_text(encoding="utf-8")
    assert ':INIT:CONT ON' in txt, f"{filename}: missing :INIT:CONT ON in K2182 shutdown"
    # Every call site of setup_k6221 (outside its def) must pass log_fn=
    lines = txt.splitlines()
    for idx, ln in enumerate(lines):
        if "setup_k6221(" in ln and not ln.lstrip().startswith("def "):
            snippet = "\n".join(lines[idx:idx + 8])
            assert "log_fn=" in snippet, f"{filename}:{idx + 1}: setup_k6221 called without log_fn="


def test_l350_sensing_idn_check_blocks_wrong_instrument():
    mod = _load("RT_K6221_K2182_L350_T_Sensing_GUI.py")
    k6221 = FakeK6221()
    k2182 = FakeK2182()
    wrong_ls = FakeTempCtrl(idn="KEITHLEY INSTRUMENTS,MODEL 2400,1,1")
    be = mod.VT_Backend_Passive()
    be.rm = FakeRM({
        "GPIB0::13::INSTR": k6221,
        "GPIB0::7::INSTR": k2182,
        "GPIB0::12::INSTR": wrong_ls,
    })
    with pytest.raises(RuntimeError, match="Model 350"):
        be.connect("GPIB0::13::INSTR", "GPIB0::7::INSTR", "GPIB0::12::INSTR")
    assert wrong_ls.writes == []
    assert k6221.closed and k2182.closed and wrong_ls.closed


def test_l350_t_control_upper_temp_safety_limit():
    mod = _load("RT_K6221_K2182_L350_T_Control_GUI.py")
    assert mod.VT_GUI_Active.MAX_SAFE_TEMP_K == 350.0

    def _validate(start, end, rate, cutoff):
        g = object.__new__(mod.VT_GUI_Active)
        g.ls_cb = types.SimpleNamespace(get=lambda: "GPIB0::12::INSTR")
        g.k6221_cb = types.SimpleNamespace(get=lambda: "GPIB0::13::INSTR")
        g.k2182_cb = types.SimpleNamespace(get=lambda: "GPIB0::7::INSTR")
        g.filter_2182_analog_var = types.SimpleNamespace(get=lambda: False)
        g.filter_2182_digital_var = types.SimpleNamespace(get=lambda: True)
        vals = {
            "Sample Name": "TestSample",
            "Save Location": "/tmp",
            "Start Temp (K)": str(start),
            "End Temp (K)": str(end),
            "Ramp Rate (K/min)": str(rate),
            "Safety Cutoff (K)": str(cutoff),
            "Source Current (mA)": "1",
            "Compliance (V)": "10",
            "Logging Delay (s)": "1",
        }
        g.entries = {k: types.SimpleNamespace(get=lambda v=v: v) for k, v in vals.items()}
        return g._validate_and_get_params()

    # Defaults and exact 350 K accepted
    assert _validate(300, 310, 2, 320)["cutoff"] == 320.0
    assert _validate(300, 340, 2, 350)["cutoff"] == 350.0

    # Valid cooling runs (including starting at 350 K) accepted
    assert _validate(300, 100, -2, 90)["cutoff"] == 90.0
    assert _validate(350, 100, -2, 90)["start_temp"] == 350.0

    # Heating cutoff above 350 K refused
    for bad_cutoff in (351, 3200):
        with pytest.raises(ValueError, match="350"):
            _validate(300, 340, 2, bad_cutoff)

    # Cooling start_temp above 350 K refused
    for bad_start in (351, 3200):
        with pytest.raises(ValueError, match="350"):
            _validate(bad_start, 100, -2, 90)

    # Non-finite values refused
    for bad in ("nan", "inf", "-inf"):
        with pytest.raises(ValueError):
            _validate(300, 310, 2, bad)
        with pytest.raises(ValueError):
            _validate(bad, 100, -2, 90)
