"""Regression tests for Group 2 audit fixes (Keithley K6221 Delta, DC 6221+2182, AC 6221+197A).

Covers Waves 1, 2, 3, and 5 verified findings:
  - H2-04 & N-A-NEW-02: L340 IDN check before binding; CC34 cleanup on connect error;
    CLIMIT?/HTRST? check before enabling K6221 DC output.
  - H2-05: Passive LS350 T-Sensing never kills heater at shutdown and makes
    start-time RANGE 1,0 opt-in (unticked by default) with RANGE? 1 readback.
  - H2-06 & N-A-NEW-01: RAMP 1,0,0 & SETP strictly precede RANGE 5 in L340
    start_ramp() and _stabilization_loop(); bad readings never stop
    Delta_RT_K6221_K2182_L340_T_Control_GUI.py.
  - H2-07: RT_AC_K6221_K197A_L340_T_Control_GUI.py L350 safety parity (pre-ramp
    RDGST?, 10-invalid abort, RANGE 0 first + retry + RANGE? readback, heater-first).
  - H2-08: No blind hardcoded HTRSET 1,1,2,0,1 in K197A & K2182 L350 T_Control.
  - H2-09, H2-17, H2-18: Delta L350 T_Control RDGST?/HTRST?/RANGE?/cooling parity;
    RANGE-first + clear + retry + RANGE? readback on shutdown; Delta L350 CLI RDGST? abort.
  - H2-11, H2-13, H2-14, H2-21, H2-23: K197A non-blocking close poll & after_cancel,
    tightened is_k6221_idn(), OUTP? readback & SYST:ERR? drain; CC34 live-worker guard;
    Delta L350 Sensing Model 350 IDN & RDGST? A logging.
  - H2-12, H2-15, H2-16, H2-22: 9.9e37 overflow masking, math.isfinite() & K6221 bounds,
    flush()+os.fsync()+utf-8 durability, self.rm = None when pyvisa missing.

No hardware and no real Tk windows required.
"""

import importlib.util
import math
import queue
import sys
import threading
import types
from pathlib import Path
from unittest.mock import MagicMock

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

K197A_DIR = ROOT / "pica" / "keithley" / "k6221_k197a"
K2182_DIR = ROOT / "pica" / "keithley" / "k6221_2182"
DELTA_DIR = ROOT / "pica" / "keithley" / "delta_mode"

ALL_7_K197A = [
    "Frequency_Scan_K6221_K197A_GUI.py",
    "IV_AC_K6221_K197A_GUI.py",
    "RT_AC_K6221_K197A_CC34_T_Sensing_GUI.py",
    "RT_AC_K6221_K197A_L340_T_Control_GUI.py",
    "RT_AC_K6221_K197A_L340_T_Sensing_GUI.py",
    "RT_AC_K6221_K197A_L350_T_Control_GUI.py",
    "RT_AC_K6221_K197A_L350_T_Sensing_GUI.py",
]


def _load(rel_path: str):
    abs_path = ROOT / rel_path
    mod_name = "audit_k6221_" + abs_path.stem
    if mod_name not in sys.modules:
        spec = importlib.util.spec_from_file_location(mod_name, str(abs_path))
        mod = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = mod
        spec.loader.exec_module(mod)
    return sys.modules[mod_name]


class _FakeK6221:
    def __init__(self, idn="KEITHLEY INSTRUMENTS INC.,MODEL 6221,12345,D04"):
        self.idn = idn
        self.writes = []
        self.queries = []
        self.closed = False
        self.timeout = 0
        self.output_on = False

    def clear(self):
        pass

    def write(self, cmd):
        self.writes.append(cmd)
        up = cmd.strip().upper()
        if up == "OUTP ON":
            self.output_on = True
        elif up in ("OUTP OFF", "SOUR:CLE:IMM", "*RST"):
            self.output_on = False

    def query(self, cmd):
        self.queries.append(cmd)
        up = cmd.strip().upper()
        if up == "*IDN?":
            return self.idn
        if up == "*OPC?":
            return "1"
        if up == "OUTP?":
            return "1" if self.output_on else "0"
        if up in ("SYST:ERR?", ":SYST:ERR?"):
            return '0,"No error"'
        return "0"

    def close(self):
        self.closed = True


class _FakeK2182:
    def __init__(self, idn="KEITHLEY INSTRUMENTS INC.,MODEL 2182,54321,C01"):
        self.idn = idn
        self.writes = []
        self.queries = []
        self.closed = False
        self.timeout = 0

    def clear(self):
        pass

    def write(self, cmd):
        self.writes.append(cmd)

    def query(self, cmd):
        self.queries.append(cmd)
        if cmd == "*IDN?":
            return self.idn
        if cmd == "*OPC?":
            return "1"
        if cmd == ":SENS:VOLT:CHAN1:LPAS?":
            return "0"
        if cmd == ":SENS:VOLT:CHAN1:DFIL?":
            return "1"
        return "0"

    def close(self):
        self.closed = True


class _FakeLS:
    def __init__(self, idn="LSCI,MODEL340,1234,1.0", temp="295.0",
                 rdgst="0", htrst="0", climit="325,0,0,1,5",
                 range_val=0, sticky_range=None, fail_first_off=False):
        self.idn = idn
        self.temp = temp
        self.rdgst = rdgst
        self.htrst = htrst
        self.climit = climit
        self.range_val = range_val
        self.sticky_range = sticky_range
        self.fail_first_off = fail_first_off
        self.off_attempts = 0
        self.writes = []
        self.queries = []
        self.clears = 0
        self.closed = False
        self.timeout = 0
        self.read_termination = "\n"
        self.write_termination = "\n"

    def clear(self):
        self.clears += 1

    def write(self, cmd):
        self.writes.append(cmd)
        up = cmd.strip().upper()
        if up in ("RANGE 0", "RANGE 1,0"):
            self.off_attempts += 1
            if self.fail_first_off and self.off_attempts == 1:
                raise RuntimeError("VI_ERROR_TMO")
            self.range_val = 0
        elif up.startswith("RANGE "):
            arg = up.split()[-1]
            self.range_val = int(arg.split(",")[-1])

    def query(self, cmd):
        self.queries.append(cmd)
        up = cmd.strip().upper()
        if up == "*IDN?":
            return self.idn
        if up.startswith("KRDG?"):
            return self.temp
        if up.startswith("RDGST?"):
            return self.rdgst
        if up.startswith("HTRST?"):
            return self.htrst
        if up.startswith("HTR?"):
            return "12.0"
        if up.startswith("HTRSET?"):
            return "1,2,0.000,1"
        if up.startswith("CSET?"):
            return "A,1,1,1"
        if up.startswith("CMODE?"):
            return "1"
        if up.startswith("CLIMIT?"):
            return self.climit
        if up.startswith("RANGE?"):
            val = self.range_val if self.sticky_range is None else self.sticky_range
            return str(val)
        return "0"

    def close(self):
        self.closed = True


class _FakeRM:
    def __init__(self, mapping):
        self.mapping = mapping

    def open_resource(self, addr):
        return self.mapping[addr]


# ---------------------------------------------------------------------------
# 1. H2-05: Passive LS350 T-Sensing must not kill heater unconditionally
# ---------------------------------------------------------------------------

def test_h2_05_l350_sensing_leaves_heater_alone_by_default_and_on_shutdown(monkeypatch):
    mod = _load("pica/keithley/k6221_2182/RT_K6221_K2182_L350_T_Sensing_GUI.py")
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)

    k6221 = _FakeK6221()
    k2182 = _FakeK2182()
    ls350 = _FakeLS(idn="LSCI,MODEL350,1,1", range_val=4)
    be = mod.VT_Backend_Passive()
    be.rm = _FakeRM({"K": k6221, "V": k2182, "L": ls350})
    be.connect("K", "V", "L")

    # Default heater_off=False must NOT write RANGE 1,0
    be.configure_instruments(1.0, 10.0)
    assert "RANGE 1,0" not in ls350.writes
    be.shutdown()
    assert "RANGE 1,0" not in ls350.writes
    assert ls350.closed is True

    # Opt-in heater_off=True writes RANGE 1,0 and verifies RANGE? 1 == 0
    ls350_2 = _FakeLS(idn="LSCI,MODEL350,1,1", range_val=4)
    be2 = mod.VT_Backend_Passive()
    be2.rm = _FakeRM({"K": _FakeK6221(), "V": _FakeK2182(), "L": ls350_2})
    be2.connect("K", "V", "L")
    be2.configure_instruments(1.0, 10.0, heater_off=True)
    assert "RANGE 1,0" in ls350_2.writes
    assert "RANGE? 1" in ls350_2.queries

    # Failed readback raises
    ls350_stuck = _FakeLS(idn="LSCI,MODEL350,1,1", range_val=4, sticky_range=4)
    be3 = mod.VT_Backend_Passive()
    be3.rm = _FakeRM({"K": _FakeK6221(), "V": _FakeK2182(), "L": ls350_stuck})
    be3.connect("K", "V", "L")
    with pytest.raises(RuntimeError, match="NOT off"):
        be3.configure_instruments(1.0, 10.0, heater_off=True)

    # Checkbox default in GUI source is unticked (value=False)
    src = (K2182_DIR / "RT_K6221_K2182_L350_T_Sensing_GUI.py").read_text(encoding="utf-8")
    assert "self.heater_off_var = tk.BooleanVar(master=self.root, value=False)" in src


# ---------------------------------------------------------------------------
# 2. H2-06 & N-A-NEW-01: RAMP 1,0,0 & SETP precede RANGE 5; 10-invalid abort
# ---------------------------------------------------------------------------

def test_h2_06_l340_k2182_start_ramp_and_stabilization_order(monkeypatch):
    mod = _load("pica/keithley/k6221_2182/RT_K6221_K2182_L340_T_Control_GUI.py")
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)

    ls = _FakeLS(idn="LSCI,MODEL340,1,1", temp="295.0")
    be = mod.VT_Backend()
    be.lakeshore = ls
    be.start_ramp(310.0, 2.0, 295.0)
    assert ls.writes == ["RAMP 1,0,0", "SETP 1,295.000", "RAMP 1,1,2", "SETP 1,310.0", "RANGE 5"]

    # Stabilization heating branch: RAMP 1,0,0 & SETP precede RANGE 5
    ls.writes.clear()
    gui = object.__new__(mod.VT_GUI_Active)
    gui.root = MagicMock()
    gui.log = MagicMock()
    gui.backend = be
    gui.experiment_state = "stabilizing"
    gui.last_htr_error = 0
    gui.params = {"start_temp": 300.0}
    gui._stabilization_loop()
    assert ls.writes.index("RAMP 1,0,0") < ls.writes.index("SETP 1,300.0") < ls.writes.index("RANGE 5")


def test_h2_06_na_new_01_delta_l340_order_and_bad_readings_never_stop(monkeypatch):
    mod = _load("pica/keithley/delta_mode/Delta_RT_K6221_K2182_L340_T_Control_GUI.py")
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)

    ls = _FakeLS(idn="LSCI,MODEL340,1,1", temp="290.0")
    be = object.__new__(mod.Active_Delta_Backend)
    be.lakeshore = ls
    be.control_input = "A"

    # start_ramp pins SETP before RANGE 5
    be.start_ramp(310.0, 2.0, 290.0)
    assert ls.writes == ["RAMP 1,0,0", "SETP 1,290.000", "RAMP 1,1,2", "SETP 1,310.0", "RANGE 5"]

    # _stabilization_loop: RAMP 1,0,0 & SETP precede RANGE 5
    ls.writes.clear()
    gui = object.__new__(mod.Advanced_Delta_GUI)
    gui.root = MagicMock()
    gui.log = MagicMock()
    gui._set_ls_banner = MagicMock()
    gui._beep = MagicMock()
    gui.stop_measurement = MagicMock()
    gui.backend = be
    gui.is_stabilizing = True
    gui.last_htr_error = 0
    gui.current_heater_range = None
    gui.params = {"start_temp": 300.0, "end_temp": 310.0, "rate": 2.0, "cutoff": 320.0}
    gui._stabilization_loop()
    assert ls.writes.index("RAMP 1,0,0") < ls.writes.index("SETP 1,300.0") < ls.writes.index("RANGE 5")

    # Repeated invalid RDGST readings never stop the run (user rule, 23 Dec 2026)
    ls.rdgst = "16"
    gui._invalid_temp_count = 0
    for _ in range(50):
        gui._stabilization_loop()
    gui.stop_measurement.assert_not_called()
    assert gui._invalid_temp_count == 50
    ls.rdgst = "0"
    gui._stabilization_loop()
    assert gui._invalid_temp_count == 0


# ---------------------------------------------------------------------------
# 3. H2-04 & N-A-NEW-02: IDN-before-bind, CC34 cleanup, CLIMIT/HTRST before OUTP ON
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("rel,cls_name", [
    ("pica/keithley/k6221_2182/RT_K6221_K2182_L340_T_Control_GUI.py", "VT_Backend"),
    ("pica/keithley/k6221_2182/RT_K6221_K2182_L340_T_Sensing_GUI.py", "VT_Backend_Passive"),
])
def test_h2_04_l340_idn_mismatch_closes_all_and_never_writes_range0(rel, cls_name):
    mod = _load(rel)
    k6221 = _FakeK6221()
    k2182 = _FakeK2182()
    wrong_box = _FakeLS(idn="LSCI,MODEL350,999,1.0")
    be = getattr(mod, cls_name)()
    be.rm = _FakeRM({"K": k6221, "V": k2182, "L": wrong_box})

    with pytest.raises(RuntimeError, match="Model 340"):
        be.connect("K", "V", "L")
    assert be.lakeshore is None
    assert be.k6221 is None
    assert be.k2182 is None
    assert wrong_box.writes == []
    assert wrong_box.closed and k2182.closed and k6221.closed

    # Subsequent shutdown must still never touch wrong_box
    be.shutdown()
    assert wrong_box.writes == []


def test_h2_04_cc34_connect_error_closes_k6221_and_k2182(monkeypatch):
    mod = _load("pica/keithley/k6221_2182/RT_K6221_K2182_CC34_T_Sensing_GUI.py")
    k6221 = _FakeK6221()
    k2182 = _FakeK2182()
    be = mod.VT_Backend_Passive()
    be.rm = _FakeRM({"K": k6221, "V": k2182})
    monkeypatch.setattr(mod, "open_cryocon_session", lambda _a: (_ for _ in ()).throw(RuntimeError("no cc34")))

    with pytest.raises(RuntimeError, match="no cc34"):
        be.connect("K", "V", "C")
    assert be.k6221 is None and be.k2182 is None and be.cryocon is None
    assert k6221.closed and k2182.closed


def test_na_new_02_l340_control_checks_climit_and_htrst_before_k6221_outp_on(monkeypatch):
    mod = _load("pica/keithley/k6221_2182/RT_K6221_K2182_L340_T_Control_GUI.py")
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)

    # Case 1: target > CLIMIT sp_limit
    k6221 = _FakeK6221()
    k2182 = _FakeK2182()
    ls = _FakeLS(idn="LSCI,MODEL340,1,1", climit="300,0,0,1,5")
    be = mod.VT_Backend()
    be.rm = _FakeRM({"K": k6221, "V": k2182, "L": ls})
    be.connect("K", "V", "L")
    with pytest.raises(ValueError, match="setpoint limit"):
        be.configure_instruments(1.0, 10.0, start_temp=290.0, end_temp=310.0, check_heater_status=True)
    assert "OUTP ON" not in k6221.writes

    # Case 2: non-zero HTRST?
    k6221_2 = _FakeK6221()
    ls_2 = _FakeLS(idn="LSCI,MODEL340,1,1", climit="350,0,0,1,5", htrst="5")
    be2 = mod.VT_Backend()
    be2.rm = _FakeRM({"K": k6221_2, "V": _FakeK2182(), "L": ls_2})
    be2.connect("K", "V", "L")
    with pytest.raises(RuntimeError, match="HTRST"):
        be2.configure_instruments(1.0, 10.0, start_temp=290.0, end_temp=310.0, check_heater_status=True)
    assert "OUTP ON" not in k6221_2.writes


# ---------------------------------------------------------------------------
# 4. H2-07: K197A L340 T-Control safety parity
# ---------------------------------------------------------------------------

def test_h2_07_k197a_l340_start_ramp_shutdown_and_bad_readings_never_stop(monkeypatch):
    mod = _load("pica/keithley/k6221_k197a/RT_AC_K6221_K197A_L340_T_Control_GUI.py")
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)

    ls = _FakeLS(idn="LSCI,MODEL340,1,1", temp="295.0", rdgst="16", fail_first_off=True)
    ctl = object.__new__(mod.Lakeshore340Controller)
    ctl.instrument = ls
    ctl.channel = "A"

    # Non-zero RDGST refuses start_ramp before any writes
    with pytest.raises(RuntimeError, match="RDGST"):
        ctl.start_ramp(310.0, 2.0, "High")
    assert ls.writes == []

    # Shutdown sends RANGE 0 first, retries with clear(), verifies RANGE?, then RAMP 1,0,0
    ctl.shutdown()
    assert ls.writes == ["RANGE 0", "RANGE 0", "RAMP 1,0,0"]
    assert ls.clears == 1
    assert "RANGE?" in ls.queries

    # Repeated invalid readings never end the worker; Stop does, heater first
    gui = object.__new__(mod.ACResistanceTControlGUI)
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
    order = []
    reads = [0]

    class _FaultyThermo:
        channel = "A"

        def read_temperature_status(self):
            reads[0] += 1
            gui.stop_requested = reads[0] >= 50
            return 0.0, 16

        def read_heater_status(self):
            return 0, "No error"

        def shutdown(self):
            order.append("heater_off")

    gui.thermometer = _FaultyThermo()
    gui.source = types.SimpleNamespace(output_off=lambda: order.append("k6221_off"))
    gui._prepare_instruments = lambda: "out.dat"
    gui._sleep_interruptibly = lambda _s: True

    gui._run_worker()
    assert order == ["heater_off", "k6221_off"]
    events = []
    while not gui.data_queue.empty():
        events.append(gui.data_queue.get_nowait())
    assert reads[0] == 50
    assert events[-1][0] == "done" and "Aborted" not in str(events[-1][1])


# ---------------------------------------------------------------------------
# 5. H2-08: No blind hardcoded HTRSET 1,1,2,0,1 in L350 T_Control modules
# ---------------------------------------------------------------------------

def test_h2_08_no_hardcoded_htrset_in_l350_t_control(monkeypatch):
    # K6221 + K2182 L350 T_Control
    mod_dc = _load("pica/keithley/k6221_2182/RT_K6221_K2182_L350_T_Control_GUI.py")
    monkeypatch.setattr(mod_dc.time, "sleep", lambda _s: None)
    ls_dc = _FakeLS(idn="LSCI,MODEL350,1,1")
    be = mod_dc.VT_Backend()
    be.rm = _FakeRM({"K": _FakeK6221(), "V": _FakeK2182(), "L": ls_dc})
    be.connect("K", "V", "L")
    logs = []
    be.configure_instruments(1.0, 10.0, log_fn=logs.append)
    assert not any(w.startswith("HTRSET ") for w in ls_dc.writes)
    assert "HTRSET? 1" in ls_dc.queries
    assert any("HTRSET? 1" in m for m in logs)

    # K6221 + K197A L350 T_Control
    mod_ac = _load("pica/keithley/k6221_k197a/RT_AC_K6221_K197A_L350_T_Control_GUI.py")
    monkeypatch.setattr(mod_ac.time, "sleep", lambda _s: None)
    ls_ac = _FakeLS(idn="LSCI,MODEL350,1,1")
    ls_ac.query_orig = ls_ac.query

    def _query_ac(cmd):
        if cmd.startswith("OUTMODE?"):
            return "1,1,0"
        return ls_ac.query_orig(cmd)

    ls_ac.query = _query_ac
    ctl = object.__new__(mod_ac.Lakeshore350Controller)
    ctl.instrument = ls_ac
    ctl.channel = "A"
    ctl.output = 1
    ctl.prepare()
    assert not any(w.startswith("HTRSET ") for w in ls_ac.writes)
    assert "HTRSET? 1" in ls_ac.queries


# ---------------------------------------------------------------------------
# 6. H2-09, H2-17, H2-18: Delta L350 parity, RANGE? shutdown, CLI RDGST? abort
# ---------------------------------------------------------------------------

def test_h2_09_delta_l350_rdgst_htrst_cooling_and_shutdown(monkeypatch):
    mod = _load("pica/keithley/delta_mode/Delta_RT_K6221_K2182_L350_T_Control_GUI.py")
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)

    # start_ramp checks RDGST? A before any writes
    ls = _FakeLS(idn="LSCI,MODEL350,1,1", temp="295.0", rdgst="32", fail_first_off=True)
    be = object.__new__(mod.Active_Delta_Backend)
    be.lakeshore = ls
    be.keithley = None
    be.rm = None
    be.k6221_visa = None
    be.k6221_status = "never_connected"
    be.k6221_problems = []
    with pytest.raises(RuntimeError, match="RDGST"):
        be.start_ramp(310.0, 2.0)
    assert ls.writes == []

    # HTRST? 1 returns (code, text)
    ls.htrst = "1"
    assert be.get_heater_status()[0] == 1

    # close_instruments sends RANGE 1,0 first, retries after clear, verifies RANGE? 1, then RAMP 1,0,0
    be.close_instruments()
    assert ls.writes == ["RANGE 1,0", "RANGE 1,0", "RAMP 1,0,0"]
    assert ls.clears == 1
    assert "RANGE? 1" in ls.queries
    assert be.heater_problem == ""

    # Cooling sweep end condition
    gui = object.__new__(mod.Advanced_Delta_GUI)
    gui.root = MagicMock()
    gui.log = MagicMock()
    gui.stop_measurement = MagicMock()
    gui.is_running = True
    gui.start_time = 0.0
    gui.current_heater_range = "high"
    gui.data_file_handle = None
    gui._plot_dirty = False
    gui.data_storage = {"time": [], "temperature": [], "voltage": [], "resistance": []}
    gui.params = {"current": 1e-3, "rate": -2.0, "end_temp": 100.0, "cutoff": 90.0}
    gui.backend = MagicMock()
    gui.backend.get_temperature.return_value = 99.0
    gui.backend.get_reading_status.return_value = 0
    gui.backend.get_heater_output.return_value = 5.0
    gui.backend.get_heater_status.return_value = (0, "No error")
    gui.backend.get_delta_measurement.return_value = 1e-3
    gui._update_measurement_loop()
    gui.stop_measurement.assert_called_once()


def test_h2_17_shutdown_reports_heater_problem_on_stuck_range(monkeypatch):
    for rel, cls_name in (
        ("pica/keithley/k6221_2182/RT_K6221_K2182_L340_T_Control_GUI.py", "VT_Backend"),
        ("pica/keithley/k6221_2182/RT_K6221_K2182_L350_T_Control_GUI.py", "VT_Backend"),
    ):
        mod = _load(rel)
        monkeypatch.setattr(mod.time, "sleep", lambda _s: None)
        be = getattr(mod, cls_name)()
        be.lakeshore = _FakeLS(
            idn="LSCI,MODEL340,1,1" if "L340" in rel else "LSCI,MODEL350,1,1",
            range_val=5, sticky_range=5,
        )
        be.k6221 = None
        be.k2182 = None
        ok = be.shutdown(log_fn=lambda _m: None)
        assert ok is False
        assert be.heater_problem

    # Delta L340 T_Control close_instruments(): RANGE 0 first + clear + retry + RANGE? + RAMP 1,0,0
    mod_d340 = _load("pica/keithley/delta_mode/Delta_RT_K6221_K2182_L340_T_Control_GUI.py")
    monkeypatch.setattr(mod_d340.time, "sleep", lambda _s: None)
    ls340 = _FakeLS(idn="LSCI,MODEL340,1,1", range_val=5, fail_first_off=True)
    be_d = object.__new__(mod_d340.Active_Delta_Backend)
    be_d.lakeshore = ls340
    be_d.keithley = None
    be_d.rm = None
    be_d.k6221_visa = None
    be_d.k6221_status = "never_connected"
    be_d.k6221_problems = []
    be_d.close_instruments()
    assert ls340.writes == ["RANGE 0", "RANGE 0", "RAMP 1,0,0"]
    assert ls340.clears == 1
    assert "RANGE?" in ls340.queries
    assert be_d.heater_problem == ""


def test_h2_18_delta_l350_cli_bad_readings_never_stop(monkeypatch, tmp_path):
    mod = _load("pica/keithley/delta_mode/Instrument_Control/Delta_K6221_K2182_L350_T_Sensing_Instrument_Control.py")
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(mod, "OUTPUT_FILENAME", str(tmp_path / "out.csv"))

    k6221 = _FakeK6221()
    k6221.query = lambda cmd: ("KEITHLEY INSTRUMENTS INC.,MODEL 6221,1,D04"
                               if cmd == "*IDN?" else "+1.0E-3,+1.0")
    ls = _FakeLS(idn="LSCI,MODEL350,1,1", temp="295.0", rdgst="0")
    rdgst_calls = [0]
    orig_q = ls.query

    def _q(cmd):
        if cmd == "RDGST? A":
            rdgst_calls[0] += 1
            # First call is start_heater_ramp (valid), all later ones are invalid;
            # only the operator (Ctrl+C) ends the run.
            if rdgst_calls[0] == 50:
                raise KeyboardInterrupt
            return "0" if rdgst_calls[0] == 1 else "16"
        return orig_q(cmd)

    ls.query = _q
    fake_rm = types.SimpleNamespace(
        list_resources=lambda: (mod.KEITHLEY_6221_ADDRESS, mod.LAKESHORE_350_ADDRESS),
        open_resource=lambda a: k6221 if a == mod.KEITHLEY_6221_ADDRESS else ls,
    )
    monkeypatch.setattr(mod.pyvisa, "ResourceManager", lambda: fake_rm)

    mod.run_combined_measurement()
    assert rdgst_calls[0] == 50
    assert "RANGE 1,0" in ls.writes


# ---------------------------------------------------------------------------
# 7. H2-11, H2-13, H2-14, H2-21, H2-23: K197A & Delta Sensing hardening
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("filename", ALL_7_K197A)
def test_h2_11_13_14_21_k197a_all_seven_modules(filename, monkeypatch):
    mod = _load(f"pica/keithley/k6221_k197a/{filename}")
    src = (K197A_DIR / filename).read_text(encoding="utf-8")

    # No re-entrant root.update() close loop
    assert "self.root.update()" not in src
    assert "def _poll_close_ready" in src
    assert "def _cancel_after" in src
    assert "os.fsync" in src

    # H2-13: tightened is_k6221_idn()
    assert mod.is_k6221_idn("KEITHLEY INSTRUMENTS INC.,MODEL 6221,1234,D04") is True
    assert mod.is_k6221_idn("KEITHLEY,6221,1,1") is True
    for bad in ("LSCI,MODEL350,6221001,1.0", "+1.662210E-03,+1.0", "", None,
                "KEITHLEY INSTRUMENTS INC.,MODEL 2400,6221001,C32"):
        assert mod.is_k6221_idn(bad) is False, (filename, bad)

    # H2-14: output_off() verifies OUTP? with retry, and drain_errors() drains queue
    src_obj = object.__new__(mod.K6221WaveSource)
    outp_replies = ["1", "0"]
    err_queue = ['-113,"Undefined header"', '-221,"Settings conflict"', '0,"No error"']
    writes = []

    class _FakeWave:
        def write(self, c):
            writes.append(c)

        def query(self, c):
            if c == "OUTP?":
                return outp_replies.pop(0)
            if c == "SYST:ERR?":
                return err_queue.pop(0)
            return "0"

    src_obj.instrument = _FakeWave()
    src_obj.output_on = True
    assert src_obj.output_off() is True
    assert src_obj.output_off_verified is True
    assert writes.count("OUTP OFF") == 2
    errs = src_obj.drain_errors()
    assert len(errs) == 2 and errs[0][0] == -113 and errs[1][0] == -221

    # H2-12: overflow 9.9e37 filtered to NaN and flagged by meter_health
    meter = object.__new__(mod.Keithley197AMeter)
    meter.instrument = types.SimpleNamespace(read=lambda: "NACV+9.91E+37\n")
    val = meter.read_once()
    assert math.isnan(val)
    mean, spread, _ = meter.read_average(1)
    assert math.isnan(mean) and math.isnan(spread)
    assert any("non-finite" in p.lower() for p in mod.meter_health(mean, spread, 133.0, [val]))

    # H2-16: validate_drive rejects NaN and Inf
    for bad_args in (
        (float("nan"), 1e-5, 10.0),
        (133.0, float("inf"), 10.0),
        (133.0, 1e-5, float("nan")),
    ):
        with pytest.raises(ValueError):
            mod.validate_drive(*bad_args)


def test_h2_11_k197a_close_poll_never_disconnects_alive_worker(monkeypatch):
    mod = _load("pica/keithley/k6221_k197a/Frequency_Scan_K6221_K197A_GUI.py")
    monkeypatch.setattr(mod.messagebox, "askyesno", lambda *a, **k: True)
    gui = object.__new__(mod.ACFrequencyScanGUI)
    gui.root = MagicMock()
    gui.log = MagicMock()
    gui.disconnect = MagicMock()
    gui.data_queue = queue.Queue()
    gui.is_running = True
    gui._worker_thread = types.SimpleNamespace(is_alive=lambda: True)
    gui._action_after_id = "a1"
    gui._queue_after_id = "q1"
    gui._close_after_id = None
    gui._close_deadline = 0.0  # already expired

    gui._poll_close_ready()
    gui.disconnect.assert_not_called()
    gui.root.after_cancel.assert_any_call("a1")
    gui.root.after_cancel.assert_any_call("q1")
    gui.root.destroy.assert_called_once()


@pytest.mark.parametrize("rel,cls_name,is_l350", [
    ("pica/keithley/k6221_k197a/RT_AC_K6221_K197A_L340_T_Control_GUI.py", "ACResistanceTControlGUI", False),
    ("pica/keithley/k6221_k197a/RT_AC_K6221_K197A_L350_T_Control_GUI.py", "ACResistanceTControlGUI", True),
])
def test_opus_item1_k197a_unconfirmed_output_or_heater_never_claims_off(rel, cls_name, is_l350, monkeypatch):
    mod = _load(rel)
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)

    # 1. Stuck OUTP? = 1 and stuck RANGE? = 5
    ls = _FakeLS(idn="LSCI,MODEL350,1,1" if is_l350 else "LSCI,MODEL340,1,1",
                 range_val=5, sticky_range=5)
    ctl_cls = mod.Lakeshore350Controller if is_l350 else mod.Lakeshore340Controller
    ctl = object.__new__(ctl_cls)
    ctl.instrument = ls
    ctl.channel = "A"
    if is_l350:
        ctl.output = 1

    src_obj = object.__new__(mod.K6221WaveSource)
    src_obj.instrument = types.SimpleNamespace(
        write=lambda _c: None,
        query=lambda c: "1" if c == "OUTP?" else "0",
    )
    src_obj.output_on = True

    gui = object.__new__(getattr(mod, cls_name))
    gui.io_lock = threading.Lock()
    gui.data_queue = queue.Queue()
    gui.root = MagicMock()
    gui.start_button = MagicMock()
    gui.stop_button = MagicMock()
    gui.disconnect_button = MagicMock()
    gui.idn_var = MagicMock()
    gui.status_var = MagicMock()
    gui._set_controls_enabled = MagicMock()
    logs = []
    gui.log = logs.append
    gui.is_running = True
    gui.stop_requested = False
    gui._worker_thread = None
    gui._queue_after_id = None
    gui.source = src_obj
    gui.thermometer = ctl
    gui.detector = None

    gui._safe_shutdown()
    assert gui._heater_off_confirmed is False
    assert gui._output_off_confirmed is False
    assert ctl.heater_problem
    assert ls.clears == 1  # retry with clear() attempted on both L340 & L350

    gui.data_queue.put(("done", "Stopped."))
    gui._process_data_queue(reschedule=False)

    status_set = gui.status_var.set.call_args[0][0]
    assert "OUTPUT / HEATER STATE UNKNOWN - CHECK FRONT PANEL" in status_set
    assert not any("The 6221 output is off." in m for m in logs)
    assert any("CRITICAL" in m for m in logs)

    # Also test 'failed' path
    gui.status_var.reset_mock()
    logs.clear()
    gui.data_queue.put(("failed", RuntimeError("bus err")))
    gui._process_data_queue(reschedule=False)
    assert "OUTPUT / HEATER STATE UNKNOWN - CHECK FRONT PANEL" in gui.status_var.set.call_args[0][0]
    assert not any("Current is off." in m for m in logs)

    # Also test disconnect() path
    gui.status_var.reset_mock()
    logs.clear()
    gui.disconnect()
    assert "OUTPUT / HEATER STATE UNKNOWN - CHECK FRONT PANEL" in gui.status_var.set.call_args[0][0]
    assert not any("output was switched off" in m for m in logs)


def test_opus_item2_k197a_poll_close_drains_final_points_and_done_before_destroy():
    mod = _load("pica/keithley/k6221_k197a/Frequency_Scan_K6221_K197A_GUI.py")
    gui = object.__new__(mod.ACFrequencyScanGUI)
    gui.root = MagicMock()
    gui.start_button = MagicMock()
    gui.stop_button = MagicMock()
    gui.disconnect_button = MagicMock()
    gui.status_var = MagicMock()
    gui.log = MagicMock()
    gui.is_running = True
    gui.stop_requested = True
    gui._worker_thread = types.SimpleNamespace(is_alive=lambda: False)
    gui._action_after_id = "a1"
    gui._queue_after_id = "q1"
    gui._close_after_id = None
    gui._output_off_confirmed = True
    gui.source = None
    gui.data_queue = queue.Queue()

    events_order = []
    gui._record_point = lambda pt: events_order.append(("point", pt["resistance"]))
    gui.disconnect = lambda: events_order.append("disconnect")
    gui.root.destroy = lambda: events_order.append("destroy")

    gui.data_queue.put(("point", {"resistance": 42.0}))
    gui.data_queue.put(("done", "Stopped."))
    gui._poll_close_ready()

    assert events_order == [("point", 42.0), "disconnect", "destroy"]
    gui.root.after.assert_not_called()
    assert gui.data_queue.empty()


def test_opus_item3_nan_temp_with_rdgst_zero_never_heats_and_never_stops():
    # 1. K6221 + K197A L350 T_Control
    mod_ac = _load("pica/keithley/k6221_k197a/RT_AC_K6221_K197A_L350_T_Control_GUI.py")
    gui_ac = object.__new__(mod_ac.ACResistanceTControlGUI)
    gui_ac.io_lock = threading.Lock()
    gui_ac.data_queue = queue.Queue()
    gui_ac.stop_requested = False
    gui_ac.last_htr_error = 0
    gui_ac.params = {
        "frequency": 133.0, "current_peak": 1e-5, "settle": 0.1,
        "geometry": {"code": 0, "width": 0.0, "thickness": 0.0, "length": 0.0},
        "temperature": {
            "channel": "A", "heater_range": "High",
            "start_temp": 300.0, "end_temp": 310.0, "rate": 2.0,
            "cutoff": 320.0, "stabilise_window": 1.0, "interval": 0.1,
        },
    }
    heated = []
    reads = [0]

    class _NaNThermo:
        channel = "A"
        output = 1

        def read_temperature_status(self):
            reads[0] += 1
            gui_ac.stop_requested = reads[0] >= 50
            return float("nan"), 0

        def read_heater_status(self):
            return 0, "No error"

        def set_heater_range(self, r):
            heated.append(r)

        def set_setpoint(self, t):
            heated.append(("setp", t))

        def stop_ramp(self):
            pass

        def shutdown(self):
            return True

    gui_ac.thermometer = _NaNThermo()
    gui_ac.source = types.SimpleNamespace(output_off=lambda: True)
    gui_ac._prepare_instruments = lambda: "out.dat"
    gui_ac._sleep_interruptibly = lambda _s: True
    gui_ac._run_worker()
    assert heated == []
    events = []
    while not gui_ac.data_queue.empty():
        events.append(gui_ac.data_queue.get_nowait())
    assert reads[0] == 50
    assert events[-1][0] == "done" and "Aborted" not in str(events[-1][1])

    # 2. K6221 + K2182 L350 T_Control
    mod_dc = _load("pica/keithley/k6221_2182/RT_K6221_K2182_L350_T_Control_GUI.py")
    gui_dc = object.__new__(mod_dc.VT_GUI_Active)
    gui_dc.root = MagicMock()
    gui_dc.log = MagicMock()
    gui_dc.stop_experiment = MagicMock()
    gui_dc.experiment_state = "stabilizing"
    gui_dc.params = {"start_temp": 300.0}
    gui_dc.backend = MagicMock()
    gui_dc.backend.get_reading_status.return_value = 0
    gui_dc.backend.get_temperature.return_value = float("nan")
    for _ in range(50):
        gui_dc._stabilization_loop()
    gui_dc.backend.set_heater_range.assert_not_called()
    gui_dc.stop_experiment.assert_not_called()


def test_opus_item4_delta_l350_sensing_failed_rdgst_never_masked_as_zero(tmp_path):
    mod = _load("pica/keithley/delta_mode/Delta_RT_K6221_K2182_L350_Sensing_GUI.py")
    be = object.__new__(mod.Combined_Backend)
    be.params = {"apply_current": 1e-3}
    be.keithley = types.SimpleNamespace(query=lambda _c: "+1.0E-3,+1.0")

    class _FailRdgstLS:
        def query(self, cmd):
            if cmd.startswith("RDGST?"):
                raise RuntimeError("VI_ERROR_TMO")
            return "295.0"

    be.lakeshore = _FailRdgstLS()
    be.get_measurement()
    assert be.last_reading_status == -1

    # Queue tuple carries -1 -> logs UNKNOWN and writes UNKNOWN in CSV
    gui = object.__new__(mod.MeasurementAppGUI)
    gui.backend = be
    gui.data_filepath = str(tmp_path / "l350.dat")
    gui.data_storage = {"time": [], "temperature": [], "voltage": [], "resistance": []}
    logs = []
    gui.log = logs.append
    gui._handle_new_data_point((1.0, 1e-3, 295.0, -1, 1.5))
    assert any("RDGST? A = UNKNOWN" in m for m in logs)
    assert "UNKNOWN" in Path(gui.data_filepath).read_text(encoding="utf-8")


def test_opus_item5_delta_l350_cli_flagged_overtemp_aborts_immediately(monkeypatch, tmp_path):
    mod = _load("pica/keithley/delta_mode/Instrument_Control/Delta_K6221_K2182_L350_T_Sensing_Instrument_Control.py")
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(mod, "OUTPUT_FILENAME", str(tmp_path / "overtemp.csv"))

    k6221 = _FakeK6221()
    k6221.query = lambda cmd: ("KEITHLEY INSTRUMENTS INC.,MODEL 6221,1,D04"
                               if cmd == "*IDN?" else "+1.0E-3,+1.0")
    ls = _FakeLS(idn="LSCI,MODEL350,1,1", temp="295.0", rdgst="0")
    loop_reads = [0]
    orig_q = ls.query

    def _q(cmd):
        if cmd == "KRDG? A":
            loop_reads[0] += 1
            # First call is start_heater_ramp (295 K); second is first loop poll (400 K!)
            return "295.0" if loop_reads[0] == 1 else "400.0"
        if cmd == "RDGST? A":
            return "0" if loop_reads[0] == 1 else "32"  # flagged overrange!
        return orig_q(cmd)

    ls.query = _q
    fake_rm = types.SimpleNamespace(
        list_resources=lambda: (mod.KEITHLEY_6221_ADDRESS, mod.LAKESHORE_350_ADDRESS),
        open_resource=lambda a: k6221 if a == mod.KEITHLEY_6221_ADDRESS else ls,
    )
    monkeypatch.setattr(mod.pyvisa, "ResourceManager", lambda: fake_rm)

    mod.run_combined_measurement()
    assert loop_reads[0] == 2  # 1 ramp-pin read + 1 overtemp loop read -> immediate abort
    assert "RANGE 1,0" in ls.writes


def test_h2_11_delta_cc34_refuses_close_instruments_under_alive_worker():
    mod = _load("pica/keithley/delta_mode/Delta_RT_K6221_K2182_CC34_Sensing_GUI.py")
    gui = object.__new__(mod.MeasurementAppGUI)
    gui.root = MagicMock()
    gui.canvas = MagicMock()
    gui.start_button = MagicMock()
    gui.log = MagicMock()
    gui._set_keep_awake = MagicMock()
    gui._process_data_queue = MagicMock()
    gui._flush_pending_rows = MagicMock()
    gui._refresh_plot = MagicMock()
    gui._beep = MagicMock()
    gui._alert = MagicMock()
    gui.show_k6221_state = MagicMock(return_value=True)
    gui._pending_rows = []
    gui._close_after_stop = False
    gui._stopping = True
    gui.measurement_thread = types.SimpleNamespace(is_alive=lambda: True)
    gui.backend = MagicMock()

    gui._finalize_stop(from_user=True)
    gui.backend.close_instruments.assert_not_called()
    assert gui.backend.k6221_status == "not_confirmed"


def test_h2_13_23_delta_l350_sensing_checks_model350_idn_and_logs_rdgst():
    mod = _load("pica/keithley/delta_mode/Delta_RT_K6221_K2182_L350_Sensing_GUI.py")
    be = object.__new__(mod.Combined_Backend)
    be.keithley = None
    be.lakeshore = None
    wrong_ls = _FakeLS(idn="LSCI,MODEL340,1,1")
    be.rm = _FakeRM({"L": wrong_ls})
    be.connect_k6221 = lambda _a, _l: setattr(be, "keithley", _FakeK6221())

    orig_setup = mod.setup_keithley_delta
    mod.setup_keithley_delta = lambda *a, **k: {}
    try:
        with pytest.raises(RuntimeError, match="Model 350"):
            be.initialize_instruments({
                "keithley_visa": "K", "lakeshore_visa": "L",
                "apply_current": 1e-3, "compliance_v": 10.0,
            })
    finally:
        mod.setup_keithley_delta = orig_setup
    assert be.lakeshore is None
    assert wrong_ls.closed is True

    # RDGST? A queried and overflow 9.9e37 masked to NaN
    be.params = {"apply_current": 1e-3}
    be.keithley = types.SimpleNamespace(query=lambda _c: "+9.91E+37,+1.0")
    be.lakeshore = _FakeLS(idn="LSCI,MODEL350,1,1", temp="295.0", rdgst="16")
    res, volt, temp = be.get_measurement()
    assert math.isnan(volt) and math.isnan(res) and temp == 295.0
    assert be.last_reading_status == 16


# ---------------------------------------------------------------------------
# 8. H2-12, H2-15, H2-16, H2-22: Overflow, fsync, bounds, rm=None
# ---------------------------------------------------------------------------

def test_h2_12_overflow_filtering_in_delta_vs_time_and_delta_guis():
    mod_vt = _load("pica/keithley/delta_mode/Delta_vs_Time_K6221_K2182_GUI.py")
    fake_k = types.SimpleNamespace(query=lambda _c: "9.91E+37,1")
    assert math.isnan(mod_vt.read_keithley_delta_voltage(fake_k))
    fake_k_ok = types.SimpleNamespace(query=lambda _c: "1.25E-3,1")
    assert mod_vt.read_keithley_delta_voltage(fake_k_ok) == pytest.approx(1.25e-3)

    for rel in (
        "pica/keithley/delta_mode/Delta_RT_K6221_K2182_CC34_Sensing_GUI.py",
        "pica/keithley/delta_mode/Delta_RT_K6221_K2182_L340_Sensing_GUI.py",
    ):
        mod = _load(rel)
        be = object.__new__(mod.Combined_Backend)
        be.params = {"apply_current": 1e-3, "sensor": "A"}
        be.keithley = types.SimpleNamespace(query=lambda _c: "-9.9e37,0")
        if "CC34" in rel:
            be.cryocon = True
            be.read_temperature = lambda: 300.0
            res, volt, _t = be.get_measurement()
        else:
            be.lakeshore = _FakeLS(idn="LSCI,MODEL340,1,1")
            res, volt, _t, _st = be.get_measurement()
        assert math.isnan(volt) and math.isnan(res)


def test_h2_22_rm_is_none_when_pyvisa_missing(monkeypatch):
    for rel in (
        "pica/keithley/k6221_2182/RT_K6221_K2182_L350_T_Sensing_GUI.py",
        "pica/keithley/k6221_2182/RT_K6221_K2182_L340_T_Sensing_GUI.py",
        "pica/keithley/k6221_2182/RT_K6221_K2182_CC34_T_Sensing_GUI.py",
    ):
        mod = _load(rel)
        monkeypatch.setattr(mod, "pyvisa", None)
        be = mod.VT_Backend_Passive()
        assert be.rm is None


def test_h2_15_fsync_and_utf8_in_delta_and_k2182_guis():
    for path in (
        K2182_DIR / "RT_K6221_K2182_L350_T_Sensing_GUI.py",
        K2182_DIR / "RT_K6221_K2182_L340_T_Sensing_GUI.py",
        K2182_DIR / "RT_K6221_K2182_L340_T_Control_GUI.py",
        K2182_DIR / "RT_K6221_K2182_L350_T_Control_GUI.py",
        DELTA_DIR / "Delta_RT_K6221_K2182_L340_T_Control_GUI.py",
        DELTA_DIR / "Delta_RT_K6221_K2182_L350_T_Control_GUI.py",
        DELTA_DIR / "Delta_RT_K6221_K2182_L350_Sensing_GUI.py",
        DELTA_DIR / "Delta_RT_K6221_K2182_L340_Sensing_GUI.py",
        DELTA_DIR / "Delta_RT_K6221_K2182_CC34_Sensing_GUI.py",
        DELTA_DIR / "Instrument_Control" / "Delta_K6221_K2182_L350_T_Sensing_Instrument_Control.py",
    ):
        txt = path.read_text(encoding="utf-8")
        assert "os.fsync(" in txt, path.name
        assert "encoding='utf-8'" in txt, path.name
