"""Unit tests for Delta Mode filter controls & pre-arm check across all 8 GUIs.

Covers:
  - configure_delta_filters() logic (NVPR==1, NVPR==0 skip, empty/timeout warn,
    reconciliation + readback verification, console logging)
  - format_filter_header() ASCII safety
  - Backward compatibility of setup_keithley_delta() and initialize_instruments()
    when check_filters=False (default)
  - Pre-arm ordering when check_filters=True
  - GUI source wiring checks for all 8 Delta Mode GUIs (3 checkboxes, defaults,
    tooltips, check_filters=True, CSV header recording)
"""

import csv
import io
import importlib.util
import os
import re
import sys
import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
DELTA_DIR = os.path.join(ROOT, "pica", "keithley", "delta_mode")

ALL_DELTA_GUIS = (
    "Delta_RT_K6221_K2182_CCR_T_Control_GUI.py",
    "Delta_RT_K6221_K2182_CCR_Sensing_GUI.py",
    "Delta_RT_K6221_K2182_CC34_Sensing_GUI.py",
    "Delta_RT_K6221_K2182_L340_T_Control_GUI.py",
    "Delta_RT_K6221_K2182_L340_Sensing_GUI.py",
    "Delta_RT_K6221_K2182_L350_T_Control_GUI.py",
    "Delta_RT_K6221_K2182_L350_Sensing_GUI.py",
    "Delta_vs_Time_K6221_K2182_GUI.py",
)

FUNC_SETUP_GUIS = (
    "Delta_RT_K6221_K2182_CCR_T_Control_GUI.py",
    "Delta_RT_K6221_K2182_CCR_Sensing_GUI.py",
    "Delta_vs_Time_K6221_K2182_GUI.py",
)

METHOD_SETUP_GUIS = (
    ("Delta_RT_K6221_K2182_L340_T_Control_GUI.py", "Active_Delta_Backend"),
    ("Delta_RT_K6221_K2182_L350_T_Control_GUI.py", "Active_Delta_Backend"),
)


def _load(filename):
    path = os.path.join(DELTA_DIR, filename)
    name = "delta_flt_test_" + filename[:-3]
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class FakeK6221:
    def __init__(self, *, nvpr=1, lpas="0", dfil="1", aver="0", ser_empty=False, aver_error=False):
        self.nvpr = nvpr
        self.lpas = lpas
        self.dfil = dfil
        self.aver = aver
        self.ser_empty = ser_empty
        self.aver_error = aver_error
        self._last_ser_reply = ""
        self.armed = "0"
        self.events = []

    def write(self, cmd):
        self.events.append(("w", cmd))
        up = cmd.strip().upper()
        if up == "SOUR:DELT:ARM":
            self.armed = "1"
        elif up == "SOUR:SWE:ABOR" or up.startswith("*RST"):
            self.armed = "0"
        if up == "SENS1:AVER:STAT ON":
            self.aver = "1"
        elif up == "SENS1:AVER:STAT OFF":
            self.aver = "0"
        elif up.startswith('SYST:COMM:SER:SEND "') and up.endswith('"'):
            payload = up[len('SYST:COMM:SER:SEND "'):-1].strip()
            if payload == ":SENS:VOLT:CHAN1:LPAS?":
                self._last_ser_reply = "" if self.ser_empty else str(self.lpas)
            elif payload == ":SENS:VOLT:CHAN1:LPAS ON":
                self.lpas = "1"
            elif payload == ":SENS:VOLT:CHAN1:LPAS OFF":
                self.lpas = "0"
            elif payload == ":SENS:VOLT:CHAN1:DFIL?":
                self._last_ser_reply = "" if self.ser_empty else str(self.dfil)
            elif payload == ":SENS:VOLT:CHAN1:DFIL ON":
                self.dfil = "1"
            elif payload == ":SENS:VOLT:CHAN1:DFIL OFF":
                self.dfil = "0"

    def query(self, cmd):
        self.events.append(("q", cmd))
        up = cmd.strip().upper()
        if up == "*IDN?":
            return "KEITHLEY INSTRUMENTS INC.,MODEL 6221,1234567,D04"
        if up == "SOUR:DELT:NVPR?":
            return str(self.nvpr)
        if up == "SOUR:DELT:ARM?":
            return self.armed
        if up == "SYST:COMM:SER:ENT?":
            reply = self._last_ser_reply
            self._last_ser_reply = ""
            return reply + "\n\n" if reply else "\n"     # as in the lab, 28 Dec 2026
        if up == "SENS1:AVER:STAT?":
            if self.aver_error:
                raise RuntimeError("timeout")
            return str(self.aver)
        return "0"


SENSING_INIT_GUIS = (
    "Delta_RT_K6221_K2182_CC34_Sensing_GUI.py",
    "Delta_RT_K6221_K2182_L340_Sensing_GUI.py",
    "Delta_RT_K6221_K2182_L350_Sensing_GUI.py",
)


@pytest.mark.parametrize("filename", ALL_DELTA_GUIS)
def test_all_8_guis_expose_filter_helpers_and_checkbox_wiring(filename):
    mod = _load(filename)
    assert callable(mod.configure_delta_filters)
    assert callable(mod.format_filter_header)

    src = open(os.path.join(DELTA_DIR, filename), encoding="utf-8").read()
    # All 3 checkboxes and exact variable-to-default bindings
    assert 'text="2182 Analog Filter (LPAS)"' in src
    assert 'text="2182 Digital Filter (DFIL)"' in src
    assert 'text="6221 Avg Filter (SENS1:AVER)"' in src
    assert re.search(
        r"self\.filter_2182_analog_var\s*=\s*tk\.BooleanVar\([^)]*value=False\)", src
    )
    assert re.search(
        r"self\.filter_2182_digital_var\s*=\s*tk\.BooleanVar\([^)]*value=True\)", src
    )
    assert re.search(
        r"self\.filter_6221_avg_var\s*=\s*tk\.BooleanVar\([^)]*value=False\)", src
    )
    assert "125 ms/ADC" in src
    assert "10 mV range AC attenuation" in src
    assert "check_filters" in src
    assert "format_filter_header(" in src

    # Checkbox locking during runs
    if "CCR_" in filename:
        assert "self._set_state(self.filter_2182_analog_cb, idle)" in src
        assert "self._set_state(self.filter_2182_digital_cb, idle)" in src
        assert "self._set_state(self.filter_6221_avg_cb, idle)" in src
    else:
        assert "filter_2182_analog_cb" in src and "state='disabled'" in src and "state='normal'" in src

    # Verify filter header string is strictly ASCII and uses '; ' (no CSV quoting)
    hdr = mod.format_filter_header(False, True, False)
    hdr.encode("ascii")
    assert hdr == "Filters: 2182_LPAS=OFF; 2182_DFIL=ON; 6221_AVER=OFF"
    buf = io.StringIO()
    csv.writer(buf).writerow([f"# Sample: A | {hdr}"])
    line = buf.getvalue()
    assert line.startswith("#") and not line.startswith('"#')


@pytest.mark.parametrize("filename", ALL_DELTA_GUIS)
def test_configure_delta_filters_nvpr1_reconciles_and_logs(filename):
    mod = _load(filename)
    k = FakeK6221(nvpr=1, lpas="0", dfil="0", aver="0")
    logs = []
    res = mod.configure_delta_filters(
        k,
        1,
        enable_2182_analog_filter=True,
        enable_2182_digital_filter=True,
        enable_6221_avg_filter=True,
        log_fn=logs.append,
        ser_wait_s=0.0,
    )
    assert res["k2182_lpas_initial"] == "OFF"
    assert res["k2182_lpas_final"] == "ON"
    assert res["k2182_dfil_initial"] == "OFF"
    assert res["k2182_dfil_final"] == "ON"
    assert res["k6221_aver_initial"] == "OFF"
    assert res["k6221_aver_final"] == "ON"
    assert k.lpas == "1" and k.dfil == "1" and k.aver == "1"
    assert any("K2182 Analog Filter (LPAS) initial state: OFF" in m for m in logs)
    assert any("K2182 Digital Filter (DFIL) initial state: OFF" in m for m in logs)
    assert any("K6221 Avg Filter (SENS1:AVER) initial state: OFF" in m for m in logs)


@pytest.mark.parametrize("filename", ALL_DELTA_GUIS)
def test_configure_delta_filters_nvpr0_skips_2182(filename):
    mod = _load(filename)
    k = FakeK6221(nvpr=0, aver="0")
    logs = []
    res = mod.configure_delta_filters(
        k,
        0,
        enable_2182_analog_filter=True,
        enable_2182_digital_filter=False,
        enable_6221_avg_filter=True,
        log_fn=logs.append,
        ser_wait_s=0.0,
    )
    assert res["k2182_lpas_final"] == "skipped"
    assert res["k2182_dfil_final"] == "skipped"
    assert res["k6221_aver_final"] == "ON"
    assert not any("SYST:COMM:SER" in c.upper() for _t, c in k.events)
    assert any("skipping K2182" in m for m in logs)


def test_configure_delta_filters_handles_empty_reply_and_timeout():
    mod = _load("Delta_vs_Time_K6221_K2182_GUI.py")
    k = FakeK6221(nvpr=1, ser_empty=True, aver_error=True)
    logs = []
    res = mod.configure_delta_filters(k, 1, log_fn=logs.append, ser_wait_s=0.0)
    assert res["k2182_lpas_final"] == "unknown"
    assert res["k2182_dfil_final"] == "unknown"
    assert res["k6221_aver_final"] == "unknown"
    assert sum(1 for m in logs if m.startswith("WARN:")) == 3


@pytest.mark.parametrize("filename", FUNC_SETUP_GUIS)
def test_func_setup_keithley_delta_backward_compat_and_pre_arm(filename, monkeypatch):
    mod = _load(filename)
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)

    k_legacy = FakeK6221(nvpr=1)
    assert mod.setup_keithley_delta(k_legacy, 1e-6, 10.0) is None
    assert not any("SYST:COMM:SER" in c or "SENS1:AVER" in c for _t, c in k_legacy.events)

    k_flt = FakeK6221(nvpr=1, lpas="0", dfil="1", aver="0")
    logs = []
    res = mod.setup_keithley_delta(
        k_flt,
        1e-6,
        10.0,
        log_fn=logs.append,
        check_filters=True,
        enable_2182_analog_filter=True,
        enable_2182_digital_filter=True,
        enable_6221_avg_filter=False,
    )
    assert res["k2182_lpas_final"] == "ON"
    cmds = [c for _t, c in k_flt.events]
    lpas_idx = next(i for i, c in enumerate(cmds) if "LPAS ON" in c)
    arm_idx = cmds.index("SOUR:DELT:ARM")
    assert lpas_idx < arm_idx


@pytest.mark.parametrize("filename,cls_name", METHOD_SETUP_GUIS)
def test_method_setup_keithley_delta_backward_compat_and_pre_arm(filename, cls_name, monkeypatch):
    mod = _load(filename)
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)

    backend = getattr(mod, cls_name).__new__(getattr(mod, cls_name))
    k_legacy = FakeK6221(nvpr=1)
    backend.keithley = k_legacy
    assert backend.setup_keithley_delta(1e-6, 10.0) is None
    assert not any("SYST:COMM:SER" in c or "SENS1:AVER" in c for _t, c in k_legacy.events)

    k_flt = FakeK6221(nvpr=1, lpas="0", dfil="1", aver="0")
    backend.keithley = k_flt
    res = backend.setup_keithley_delta(
        1e-6,
        10.0,
        check_filters=True,
        enable_2182_analog_filter=False,
        enable_2182_digital_filter=False,
        enable_6221_avg_filter=True,
        log_fn=lambda _m: None,
    )
    assert res["k2182_dfil_final"] == "OFF"
    assert res["k6221_aver_final"] == "ON"
    cmds = [c for _t, c in k_flt.events]
    aver_idx = cmds.index("SENS1:AVER:STAT ON")
    arm_idx = cmds.index("SOUR:DELT:ARM")
    assert aver_idx < arm_idx


def test_configure_delta_filters_readback_failure_sets_unknown():
    class FlakyReadbackK6221(FakeK6221):
        def __init__(self):
            super().__init__(nvpr=1, lpas="0", dfil="1", aver="0")
            self.lpas_queries = 0

        def write(self, cmd):
            self.events.append(("w", cmd))
            up = cmd.strip().upper()
            if up == 'SYST:COMM:SER:SEND ":SENS:VOLT:CHAN1:LPAS?"':
                self.lpas_queries += 1
                self._last_ser_reply = "0" if self.lpas_queries == 1 else ""
            elif up == 'SYST:COMM:SER:SEND ":SENS:VOLT:CHAN1:DFIL?"':
                self._last_ser_reply = "1"

        def query(self, cmd):
            if cmd == "SENS1:AVER:STAT?":
                return "0"  # never flips to ON -> mismatch
            return super().query(cmd)

    mod = _load("Delta_vs_Time_K6221_K2182_GUI.py")
    k = FlakyReadbackK6221()
    logs = []
    res = mod.configure_delta_filters(
        k,
        1,
        enable_2182_analog_filter=True,
        enable_2182_digital_filter=True,
        enable_6221_avg_filter=True,
        log_fn=logs.append,
        ser_wait_s=0.0,
    )
    assert res["k2182_lpas_final"] == "unknown"
    assert res["k6221_aver_final"] == "OFF"
    assert any("WARN:" in m and "readback mismatch" in m for m in logs)
    assert not any("K6221 Avg Filter (SENS1:AVER) confirmed" in m for m in logs)


def test_configure_delta_filters_polls_slow_serial_reply():
    class SlowSerialK6221(FakeK6221):
        def __init__(self):
            super().__init__(nvpr=1, lpas="0", dfil="1", aver="0")
            self._pending = []

        def write(self, cmd):
            self.events.append(("w", cmd))
            up = cmd.strip().upper()
            if up == 'SYST:COMM:SER:SEND ":SENS:VOLT:CHAN1:LPAS?"':
                self._pending = ["", "0"]  # empty on 1st poll, ready on 2nd
            elif up == 'SYST:COMM:SER:SEND ":SENS:VOLT:CHAN1:DFIL?"':
                self._pending = ["1"]

        def query(self, cmd):
            if cmd == "SYST:COMM:SER:ENT?":
                part = self._pending.pop(0) if self._pending else ""
                return part + "\n\n" if part else "\n"
            return super().query(cmd)

    mod = _load("Delta_vs_Time_K6221_K2182_GUI.py")
    k = SlowSerialK6221()
    res = mod.configure_delta_filters(k, 1, ser_wait_s=0.0, log_fn=lambda _m: None)
    assert res["k2182_lpas_initial"] == "OFF"
    assert res["k2182_dfil_initial"] == "ON"


@pytest.mark.parametrize("filename", SENSING_INIT_GUIS)
def test_sensing_initialize_instruments_pre_arm_ordering(filename, monkeypatch):
    mod = _load(filename)
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)

    class FakeTempController:
        def write(self, _c):
            pass

        def query(self, c):
            if c == "*IDN?":
                if "CC34" in filename:
                    return "Cryocon,34,123,1.0"
                if "L340" in filename:
                    return "LSCI,MODEL340,123,1.0"
                return "LSCI,MODEL350,123,1.0"
            if "UNITS" in c or "UNIT" in c:
                return "K"
            return "100.0"

    class FakeRM:
        def __init__(self, k_inst):
            self.k_inst = k_inst

        def open_resource(self, addr):
            if "6221" in addr:
                return self.k_inst
            return FakeTempController()

    if hasattr(mod, "open_cryocon_session"):
        monkeypatch.setattr(
            mod,
            "open_cryocon_session",
            lambda _addr: (FakeTempController(), "Cryocon,34,123,1.0"),
        )

    k = FakeK6221(nvpr=1, lpas="0", dfil="1", aver="0")
    backend = mod.Combined_Backend.__new__(mod.Combined_Backend)
    backend.rm = FakeRM(k)
    backend.keithley = None
    backend.lakeshore = None
    backend.cryocon = None
    backend.params = {}

    params = {
        "sample_name": "S1",
        "apply_current": 1e-6,
        "compliance_v": 10.0,
        "keithley_visa": "GPIB0::6221::INSTR",
        "lakeshore_visa": "GPIB0::12::INSTR",
        "cryocon_visa": "GPIB0::12::INSTR",
        "heater_off": False,
        "check_filters": True,
        "enable_2182_analog_filter": True,
        "enable_2182_digital_filter": True,
        "enable_6221_avg_filter": False,
        "log_fn": lambda _m: None,
    }
    backend.initialize_instruments(params)
    cmds = [c for _t, c in k.events]
    lpas_idx = next(i for i, c in enumerate(cmds) if "LPAS ON" in c)
    arm_idx = cmds.index("SOUR:DELT:ARM")
    assert lpas_idx < arm_idx
    assert backend.last_filter_results["k2182_lpas_final"] == "ON"


@pytest.mark.parametrize(
    "filename,cls_name",
    [
        ("Delta_RT_K6221_K2182_CCR_T_Control_GUI.py", "DeltaCCRTControlGUI"),
        ("Delta_RT_K6221_K2182_CCR_Sensing_GUI.py", "DeltaCCRSensingGUI"),
    ],
)
def test_ccr_log_tags_warn_with_visa_error_as_warn(filename, cls_name):
    mod = _load(filename)

    class FakeConsole:
        def __init__(self):
            self.inserts = []

        def config(self, **_kw):
            pass

        def insert(self, _pos, text, tag=None):
            self.inserts.append((text, tag))

        def index(self, _pos):
            return "1.0"

        def delete(self, *_a):
            pass

        def see(self, _pos):
            pass

    gui = getattr(mod, cls_name).__new__(getattr(mod, cls_name))
    gui.console = FakeConsole()
    gui.log("WARN: K2182 Analog Filter (LPAS) check failed (VisaIOError: VI_ERROR_TMO).")
    assert gui.console.inserts[-1][1] == "warn"
    gui.log("ERROR: Keithley disconnected")
    assert gui.console.inserts[-1][1] == "err"

