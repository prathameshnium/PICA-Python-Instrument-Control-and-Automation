"""Regression tests for verified K2400 & K2400+K2182 audit fixes (H1-01..H1-21).

No hardware and no real Tk windows required.
"""

import csv
import importlib.util
import math
import os
import queue
import sys
import threading
import types
from unittest.mock import MagicMock, patch

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import matplotlib  # noqa: E402
matplotlib.use("Agg")

K = "pica/keithley/"
L340_CTRL = [
    (K + "k2400/RT_K2400_L340_T_Control_GUI.py", "RT_Backend_Active", "RT_GUI_Active", False),
    (K + "k2400_2182/RT_K2400_K2182_L340_T_Control_GUI.py", "VT_Backend", "VT_GUI_Active", True),
]
L350_CTRL = [
    (K + "k2400/RT_K2400_L350_T_Control_GUI.py", "RT_Backend_Active", "RT_GUI_Active", False),
    (K + "k2400_2182/RT_K2400_K2182_T_Control_GUI.py", "VT_Backend", "VT_GUI_Active", True),
]
ALL_CTRL = L340_CTRL + L350_CTRL
L350_SENS = [
    (K + "k2400/RT_K2400_L350_T_Sensing_GUI.py", "RT_Backend_Passive", "RT_GUI_Passive", False),
    (K + "k2400_2182/RT_K2400_K2182_L350_T_Sensing_GUI.py", "VT_Backend_Passive", "VT_GUI_Passive", True),
]
L340_SENS = [
    (K + "k2400/RT_K2400_L340_T_Sensing_GUI.py", "RT_Backend_Passive", "RT_GUI_Passive", False),
    (K + "k2400_2182/RT_K2400_K2182_L340_T_Sensing_GUI.py", "VT_Backend_Passive", "VT_GUI_Passive", True),
]
ALL_8_LS_RT = ALL_CTRL + L350_SENS + L340_SENS
CC34_SENS = [
    (K + "k2400/RT_K2400_CC34_T_Sensing_GUI.py", "RT_GUI_Passive"),
    (K + "k2400_2182/RT_K2400_K2182_CC34_T_Sensing_GUI.py", "VT_GUI_Passive"),
]
CCR_ALL = [
    K + "k2400/RT_K2400_CCR_T_Control_GUI.py",
    K + "k2400/RT_K2400_CCR_T_Sensing_GUI.py",
    K + "k2400_2182/RT_K2400_K2182_CCR_T_Control_GUI.py",
    K + "k2400_2182/RT_K2400_K2182_CCR_T_Sensing_GUI.py",
]
MEMRISTOR_ALL = [
    K + "k2400/Memristor_Endurance_K2400_GUI.py",
    K + "k2400/Memristor_Retention_K2400_GUI.py",
    K + "k2400/Memristor_Sweep_K2400_GUI.py",
]
DIRECT_CTRL = K + "k2400/K2400_DirectControl_GUI.py"
IV_ALL = [
    (K + "k2400/IV_K2400_GUI.py", "MeasurementAppGUI"),
    (K + "k2400_2182/IV_K2400_K2182_GUI.py", "IV_GUI"),
]


def _load(rel):
    name = "audit_k2400_" + os.path.basename(rel)[:-3]
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, rel))
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return sys.modules[name]


def _src(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as fh:
        return fh.read()


class _FakeLS:
    def __init__(self, climit="400.0,10.0,10.0,3,5", htrst="0", range_val="0", htrset="1,1,2,0,1"):
        self.writes = []
        self.queries = []
        self.climit = climit
        self.htrst = htrst
        self.range_val = range_val
        self.htrset = htrset
        self.closed = False

    def write(self, cmd):
        self.writes.append(cmd)
        if cmd.startswith("RANGE "):
            self.range_val = cmd.split()[-1].split(",")[-1]

    def query(self, cmd):
        self.queries.append(cmd)
        c = cmd.strip().upper()
        if c == "CSET? 1":
            return "A,1,1,1"
        if c == "CMODE? 1":
            return "1"
        if c == "CLIMIT? 1":
            return self.climit
        if c == "HTRST?":
            return self.htrst
        if c.startswith("HTRSET?"):
            return self.htrset
        if c.startswith("RANGE?"):
            return self.range_val
        if c.startswith("KRDG?"):
            return "300.0"
        if c.startswith("RDGST?"):
            return "0"
        return "0"

    def clear(self):
        pass

    def close(self):
        self.closed = True


class _FakeK2400:
    def __init__(self):
        object.__setattr__(self, "calls", [])
        object.__setattr__(self, "id", "KEITHLEY INSTRUMENTS INC.,MODEL 2400,1,C32")
        object.__setattr__(self, "compliance_voltage", 10.0)
        object.__setattr__(self, "wires", 4)
        object.__setattr__(self, "source_current_range", 1e-3)
        object.__setattr__(self, "source_current", 1e-3)

    def reset(self):
        self.calls.append("reset")

    def use_rear_terminals(self):
        self.calls.append("use_rear_terminals")

    def use_front_terminals(self):
        self.calls.append("use_front_terminals")

    def apply_current(self):
        self.calls.append("apply_current")

    def measure_voltage(self, *a, **k):
        self.calls.append("measure_voltage")

    def enable_source(self):
        self.calls.append("enable_source")

    def ask(self, cmd):
        if "SYST:ERR" in cmd:
            return '+0,"No error"'
        return "0"

    def write(self, cmd):
        self.calls.append(("write", cmd))

    def shutdown(self):
        self.calls.append("shutdown")

    @property
    def voltage(self):
        return 1e-3


class _FakeK2182:
    timeout = 15000

    def write(self, cmd):
        pass

    def query(self, cmd):
        return '0,"No error"' if "ERR" in cmd else "1"

    def query_ascii_values(self, cmd):
        return [1e-3, 1e-3]

    def close(self):
        pass


# ------------------------------------------------------------------ H1-01

@pytest.mark.parametrize("rel,be_cls,gui_cls,_two", L340_CTRL)
def test_h1_01_l340_setp_and_ramp_always_precede_range_high(rel, be_cls, gui_cls, _two, monkeypatch):
    mod = _load(rel)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    be = object.__new__(getattr(mod, be_cls))
    ls = _FakeLS()
    be.lakeshore = ls
    be.control_input = "A"

    # start_ramp: RAMP 1,0,0 -> SETP T_now -> RAMP 1,1,rate -> SETP target -> RANGE 5
    be.start_ramp(350.0, 2.0, 299.5)
    assert ls.writes == [
        "RAMP 1,0,0",
        "SETP 1,299.500",
        "RAMP 1,1,2.0",
        "SETP 1,350.0",
        "RANGE 5",
    ], ls.writes

    # _stabilization_loop heating branch: RAMP 1,0,0 & SETP before RANGE 5
    ls.writes.clear()
    gui = object.__new__(getattr(mod, gui_cls))
    gui.backend = be
    gui.root = MagicMock()
    gui.logs = []
    gui.log = gui.logs.append
    gui._beep = lambda: None
    gui.experiment_state = "stabilizing"
    gui.last_htr_error = 0
    gui._invalid_readings = 0
    gui.params = dict(start_temp=310.0, end_temp=350.0, rate=2.0, cutoff=360.0)
    gui._stabilization_loop()
    assert ls.writes == ["RAMP 1,0,0", "SETP 1,310.0", "RANGE 5"], ls.writes


# ------------------------------------------------------------------ H1-02

@pytest.mark.parametrize("rel,be_cls,_gui,_two", L350_SENS)
def test_h1_02_l350_sensing_is_passive_by_default_and_verifies_opt_in(rel, be_cls, _gui, _two, monkeypatch):
    mod = _load(rel)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    assert "BooleanVar(master=self.root, value=False)" in _src(rel)

    # Default configure_instruments() and shutdown() never write RANGE 1,0
    be = object.__new__(getattr(mod, be_cls))
    ls = _FakeLS(range_val="5")
    be.lakeshore = ls
    be.k2400 = _FakeK2400()
    be.k2400_idn = be.k2400.id
    if _two:
        be.k2182 = _FakeK2182()
    be.configure_instruments(1.0, 10.0)
    assert not any("RANGE" in w for w in ls.writes), ls.writes
    be.shutdown()
    assert not any("RANGE" in w for w in ls.writes), ls.writes
    assert ls.closed

    # Opt-in heater_off=True writes RANGE 1,0 and checks RANGE? 1
    ls2 = _FakeLS(range_val="5")
    be.lakeshore = ls2
    be.k2400 = _FakeK2400()
    if _two:
        be.k2182 = _FakeK2182()      # shutdown() let go of the old one
    be.configure_instruments(1.0, 10.0, heater_off=True)
    assert "RANGE 1,0" in ls2.writes and "RANGE? 1" in ls2.queries

    # If RANGE? 1 does not read back 0, refuse Start
    ls_stuck = _FakeLS(range_val="5")
    ls_stuck.write = lambda cmd: ls_stuck.writes.append(cmd)  # heater stays at 5
    be.lakeshore = ls_stuck
    with pytest.raises(RuntimeError, match="RANGE\\? 1 reads back 5"):
        be.configure_instruments(1.0, 10.0, heater_off=True)


# ------------------------------------------------------------------ H1-03

@pytest.mark.parametrize("rel", MEMRISTOR_ALL)
def test_h1_03_memristor_k2400_power_and_low_voltage_model_limits(rel):
    mod = _load(rel)
    # Exact documented corners allowed on 2400
    mod.validate_k2400_envelope(21.0, 1.05)
    mod.validate_k2400_envelope(210.0, 0.105)
    # Exceeds 22.05 W
    with pytest.raises(ValueError, match="22 W"):
        mod.validate_k2400_envelope(21.0, 1.06)
    # Above 21 V with I_cc > 105 mA (even when V*I < 22 W)
    with pytest.raises(ValueError, match="105 mA"):
        mod.validate_k2400_envelope(22.0, 0.2)
    # 2401 and 2400-LV capped at 21 V; serial number containing "2401" on a 2400 is NOT capped
    assert not mod.is_low_voltage_k2400("KEITHLEY INSTRUMENTS INC.,MODEL 2400,1240187,C32")
    mod.validate_k2400_envelope(100.0, 0.01, idn="KEITHLEY INSTRUMENTS INC.,MODEL 2400,1240187,C32")
    for idn in ("KEITHLEY INSTRUMENTS INC.,MODEL 2401,1,B02",
                "KEITHLEY INSTRUMENTS INC.,MODEL 2400-LV,1,C32",
                "KEITHLEY INSTRUMENTS INC.,MODEL 2400LV,1,C32"):
        assert mod.is_low_voltage_k2400(idn)
        mod.validate_k2400_envelope(21.0, 0.1, idn=idn)
        with pytest.raises(ValueError, match="21 V"):
            mod.validate_k2400_envelope(21.5, 1e-4, idn=idn)

    # Shared fixed source range across legs: SET 5 V @ 1 A + RESET 60 V @ 10 mA must be refused
    with pytest.raises(ValueError, match="Shared 200 V source range"):
        mod.validate_k2400_run_envelope([5.0, 60.0], [1.0, 0.01])
    # Shared 20 V source range (max 21 V) allows 1 A on both legs
    mod.validate_k2400_run_envelope([5.0, 21.0], [1.0, 0.5])
    # Shared 200 V source range allows <= 105 mA on all legs
    mod.validate_k2400_run_envelope([5.0, 60.0], [0.105, 0.01])


@pytest.mark.parametrize("rel,worker_cls_name", [
    (MEMRISTOR_ALL[0], "EnduranceWorker"),
    (MEMRISTOR_ALL[1], "RetentionWorker"),
    (MEMRISTOR_ALL[2], "SweepWorker"),
])
def test_h1_03_memristor_worker_startup_blocks_2401_above_21v(rel, worker_cls_name):
    mod = _load(rel)
    writes = []

    class _FakeLink:
        def __init__(self):
            self.idn = "KEITHLEY INSTRUMENTS INC.,MODEL 2401,123,B02"
            self.ramp_step_v = 0.1

        def open(self):
            pass

        def reset_and_identify(self):
            return self.idn

        def configure(self, *a, **k):
            writes.append("configure")

        def output(self, on):
            writes.append(("output", on))

    w = object.__new__(getattr(mod, worker_cls_name))
    w.p = {"step_v": 0.5, "terminals": "Rear", "sense": "2-Wire"}
    w.link = _FakeLink()
    w.q = queue.Queue()
    w.state = ""
    with pytest.raises(mod.ConfigMismatch, match="21 V"):
        w.startup(200.0, 40.0, 1e-4, 0.1, max_voltage_v=25.0)
    assert writes == []


# ------------------------------------------------------------------ H1-04

def test_h1_04_endurance_pulse_leg_ovp_not_swallowed_and_output_stays_off():
    mod = _load(MEMRISTOR_ALL[0])
    calls = []

    class _OvpThenBusErrorLink:
        def ensure(self):
            pass

        def source(self, v):
            calls.append(("source", v))
            if v == 0.0 and any(c[0] == "read_point" for c in calls):
                raise mod.BusError("bus died in finally")

        def set_output_off_mode(self, m):
            calls.append(("smode", m))

        def output(self, on):
            calls.append(("output", on))

        def set_clear_auto(self, en):
            calls.append(("clear_auto", en))
            if not en:
                raise mod.BusError("bus died on clear_auto")

        def set_nplc(self, n):
            calls.append(("nplc", n))

        def set_source_delay(self, d):
            calls.append(("delay", d))

        def read_point(self, query_trip=False):
            calls.append(("read_point", query_trip))
            return mod.Reading(5.0, 1e-5, 0.0, mod.STAT_OVP, None)

    w = object.__new__(mod.EnduranceWorker)
    w.p = {"pulse_nplc": 0.01, "pulse_delay_s": 0.0, "pulses_per_leg": 3}
    w.link = _OvpThenBusErrorLink()
    w.stop_event = threading.Event()
    w.ensure_compliance = lambda i_cc: None
    w.write_raw = lambda *a, **k: None

    with pytest.raises(mod.OvpTrip):
        w.pulse_leg(1, "set", 5.0, 1e-4)
    assert ("output", True) not in calls, calls


# ------------------------------------------------------- H1-05, H1-19, H1-20

def test_h1_05_h1_14_h1_19_h1_20_direct_control_safety_fixes():
    mod = _load(DIRECT_CTRL)

    # H1-14: NaN/Inf rejected by SourceMeterLimits
    lim = mod.SourceMeterLimits("2400")
    for bad_v, bad_i in ((math.nan, 0.1), (10.0, math.inf), (math.inf, 0.1)):
        with pytest.raises(mod.SafetyError):
            lim.set_soft_limits(bad_v, bad_i)
        with pytest.raises(mod.SafetyError):
            lim.check_operating_point("voltage", bad_v, bad_i)

    # H1-20: 9.9e37 overflow display
    assert mod.K2400DirectControlGUI._format_reading(9.91e37, "V") == "OVERFLOW"
    assert mod.K2400DirectControlGUI._format_reading(-9.9e37, "A") == "OVERFLOW"
    assert mod.K2400DirectControlGUI._format_reading(float("nan"), "V") == "---"
    assert mod.K2400DirectControlGUI._format_reading(float("inf"), "V") == "---"

    # H1-19: set_compliance reads back and raises SafetyError on mismatch
    be = mod.Keithley2400Backend()
    fake = MagicMock()
    fake.query.return_value = "21.0"
    be.instrument = fake
    be.set_compliance("current", 21.0)
    fake.query.assert_called_with(":SENSe:VOLTage:PROTection?")
    with pytest.raises(mod.SafetyError, match="mismatch"):
        be.set_compliance("current", 100.0)

    # H1-05: failed ramp attempts output_off BEFORE _error; if output_off fails,
    # output_live stays True, button shows "Turn output OFF", blinking starts.
    def _make_gui(fail_off=False):
        g = object.__new__(mod.K2400DirectControlGUI)
        order = []
        g.is_connected = True
        g.output_live = False
        g.compliance_confirmed = True
        g._ramping = False
        g._poll_after_id = None
        g.poll_var = types.SimpleNamespace(get=lambda: False)
        g.ramp_var = types.SimpleNamespace(get=lambda: True)
        g._current_operating_point = lambda: ("current", 1e-3, 10.0)
        g._validate_against_active_compliance = lambda f, lv: None
        g._ensure_manual_ohms_current_source = lambda: None
        g.logs = []
        g.log = g.logs.append
        g.output_btn = MagicMock()
        g._start_blinking = lambda: order.append("blink")
        g._error = lambda title, msg: order.append(("error", title))

        class _Be:
            def set_source_level(self, f, lv):
                order.append(("level", lv))

            def output_on(self):
                order.append("output_on")

            def ramp_source_level(self, f, lv, start=0.0):
                order.append("ramp")
                raise RuntimeError("bus glitch")

            def output_off(self):
                order.append("output_off")
                if fail_off:
                    raise RuntimeError("off failed")

        g.backend = _Be()
        return g, order

    g1, order1 = _make_gui(fail_off=False)
    g1._output_on()
    assert order1.index("output_off") < order1.index(("error", "Command failed")), order1
    assert g1.output_live is False

    g2, order2 = _make_gui(fail_off=True)
    g2._output_on()
    assert g2.output_live is True
    assert "blink" in order2
    assert ("error", "OUTPUT STILL LIVE") in order2
    g2.output_btn.configure.assert_called_with(text="Turn output OFF")

    # H1-05 (review item 3): when output_on() itself raises (both non-ramp & auto-ohms),
    # output_off() is still attempted before _error().
    for auto_ohms in (False, True):
        g3, order3 = _make_gui(fail_off=False)
        g3.ramp_var = types.SimpleNamespace(get=lambda: False)
        if auto_ohms:
            g3._current_operating_point = lambda: (None, None, None)

        def _boom_on(_order=order3):
            _order.append("output_on")
            raise RuntimeError("timeout on output_on")

        g3.backend.output_on = _boom_on
        g3._output_on()
        assert order3.index("output_off") < order3.index(("error", "Command failed")), (auto_ohms, order3)
        assert g3.output_live is False

    # Review item 7b: compliance readback returning None logs NOT verified warning
    g4 = object.__new__(mod.K2400DirectControlGUI)
    g4.is_connected = True
    g4._active_compliance = {}
    g4.compliance_confirmed = False
    g4.logs = []
    g4.log = g4.logs.append
    g4._current_operating_point = lambda: ("current", 1e-3, 10.0)
    g4.backend = types.SimpleNamespace(set_compliance=lambda f, c: None)
    g4._apply_compliance()
    assert any("compliance readback NOT verified" in m for m in g4.logs), g4.logs


# ------------------------------------------------------------------ H1-06

@pytest.mark.parametrize("rel,gui_cls", CC34_SENS)
def test_h1_06_cc34_start_failure_shuts_down_before_dialog(rel, gui_cls, monkeypatch):
    mod = _load(rel)
    order = []
    monkeypatch.setattr(mod.messagebox, "showerror", lambda *a, **k: order.append("showerror"))
    g = object.__new__(getattr(mod, gui_cls))
    g.is_running = False
    g.log = lambda m: None
    g._validate_and_get_params = lambda: (_ for _ in ()).throw(ValueError("bad"))
    g._set_keep_awake = lambda on: order.append(("keep_awake", on))
    g.backend = types.SimpleNamespace(shutdown=lambda: order.append("shutdown"))
    g.start_experiment()
    assert order == ["shutdown", ("keep_awake", False), "showerror"], order


# ---------------------------------------------------------- H1-07, H1-08, H1-09

@pytest.mark.parametrize("rel,_be,gui_cls,_two", ALL_CTRL)
def test_h1_07_stabilization_cutoff_timeout_and_cooling_no_heat(rel, _be, gui_cls, _two):
    mod = _load(rel)

    def _make(temps, **params):
        t_iter = iter(temps if isinstance(temps, (list, tuple)) else [temps])
        last_t = [temps[0] if isinstance(temps, (list, tuple)) else temps]

        def _get_t():
            try:
                last_t[0] = next(t_iter)
            except StopIteration:
                pass
            return last_t[0]

        g = object.__new__(getattr(mod, gui_cls))
        g.root = MagicMock()
        g.logs = []
        g.log = g.logs.append
        g.stopped = []
        g.stop_experiment = lambda r="": g.stopped.append(r)
        g.experiment_state = "stabilizing"
        g.last_htr_error = 0
        g._invalid_readings = 0
        g._stab_cutoff_armed = False
        g.params = dict(start_temp=300.0, end_temp=100.0, rate=-2.0, cutoff=90.0)
        g.params.update(params)
        calls = []
        g.backend = types.SimpleNamespace(
            control_input="A",
            get_temperature=_get_t,
            get_reading_status=lambda: 0,
            get_heater_status=lambda: (0, "ok"),
            set_setpoint=lambda *a: calls.append(("setp", a)),
            set_heater_range=lambda *a: calls.append(("range", a)),
        )
        return g, calls

    # Cooling sweep at 302 K (within 5 K above start=300 K): NEVER commands high!
    g, calls = _make(302.0, start_temp=300.0, end_temp=100.0, rate=-2.0, cutoff=90.0)
    g._stabilization_loop()
    assert not any("high" in str(c) for c in calls), calls
    assert any("off" in str(c) for c in calls), calls

    # Review item 1: valid warming run (80 -> 250 K, cutoff 260) starting at 300 K MUST NOT abort on poll 1
    g, calls = _make(300.0, start_temp=80.0, end_temp=250.0, rate=2.0, cutoff=260.0)
    g._stabilization_loop()
    assert g.stopped == [], g.stopped
    assert any("off" in str(c) for c in calls), calls

    # Review item 1: valid cooling run (300 -> 20 K, cutoff 15) starting at 10 K MUST NOT abort on poll 1
    g, calls = _make(10.0, start_temp=300.0, end_temp=20.0, rate=-2.0, cutoff=15.0)
    g._stabilization_loop()
    assert g.stopped == [], g.stopped
    assert any("high" in str(c) for c in calls), calls

    # Armed-then-crossed safety cutoff during stabilization DOES stop
    g, calls = _make([200.0, 85.0], start_temp=300.0, end_temp=100.0, rate=-2.0, cutoff=90.0)
    g._stabilization_loop()  # 200 K > 90 K -> arms cutoff
    assert g.stopped == [] and g._stab_cutoff_armed is True
    g._stabilization_loop()  # 85 K <= 90 K -> trips!
    assert g.stopped and "Safety cutoff" in g.stopped[0]

    # No time limit on reaching the start temperature: a slow warm-up or
    # cooldown keeps polling, however long it takes.
    for t_now, wanted in ((320.0, "off"), (250.0, "high")):
        g, calls = _make(t_now, start_temp=300.0, end_temp=350.0, rate=2.0, cutoff=360.0)
        clock = iter(range(0, 10**9, 36000))   # 10 h between polls
        with patch.object(mod.time, "monotonic", lambda: float(next(clock))):
            for _ in range(5):
                g._stabilization_loop()
        assert g.stopped == [], g.stopped
        assert sum(wanted in str(c) for c in calls) == 5, calls


@pytest.mark.parametrize("rel,be_cls,_gui,_two", L350_CTRL)
def test_h1_08_l350_control_preserves_htrset(rel, be_cls, _gui, _two):
    mod = _load(rel)
    assert "HTRSET 1,1,2,0,1" not in _src(rel)
    be = object.__new__(getattr(mod, be_cls))
    ls = _FakeLS(htrset="1,2,1,0,1")
    be.lakeshore = ls
    be.k2400 = _FakeK2400()
    be.k2400_idn = be.k2400.id
    if _two:
        be.k2182 = _FakeK2182()
    be.configure_instruments(1.0, 10.0)
    assert not any(w.startswith("HTRSET ") for w in ls.writes), ls.writes
    assert "HTRSET? 1" in ls.queries
    assert be.lakeshore_htrset == "1,2,1,0,1"


@pytest.mark.parametrize("rel,be_cls,_gui,_two", L340_CTRL)
def test_h1_09_l340_checks_climit_and_htrst_before_enabling_k2400(rel, be_cls, _gui, _two, monkeypatch):
    mod = _load(rel)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)

    for kwargs, ls_kwargs, exc_cls in (
        (dict(max_target_temp=450.0), dict(climit="400.0,10,10,3,5"), ValueError),
        (dict(max_target_temp=300.0), dict(climit="400.0,10,10,3,3"), ValueError),
        (dict(max_target_temp=300.0), dict(htrst="5"), RuntimeError),
    ):
        be = object.__new__(getattr(mod, be_cls))
        be.control_input = "A"
        be.lakeshore = _FakeLS(**ls_kwargs)
        be.k2400 = _FakeK2400()
        be.k2400_idn = be.k2400.id
        if _two:
            be.k2182 = _FakeK2182()
        with pytest.raises(exc_cls):
            be.configure_instruments(1.0, 10.0, **kwargs)
        assert "enable_source" not in be.k2400.calls, (rel, kwargs, ls_kwargs)


# ------------------------------------ H1-10, H1-12, H1-14, H1-15, H1-16, H1-17, H1-21

@pytest.mark.parametrize("rel,_be,gui_cls,_two", ALL_8_LS_RT)
def test_h1_10_and_h1_17_cancel_timers_and_no_unattended_showinfo(rel, _be, gui_cls, _two):
    src = _src(rel)
    assert 'showinfo("Experiment Finished"' not in src, rel
    mod = _load(rel)
    g = object.__new__(getattr(mod, gui_cls))
    g.root = MagicMock()
    g.canvas = MagicMock()
    g.ax_main = MagicMock()
    g.log = lambda m: None
    g._beep = lambda: None
    g.set_ui_state = lambda running=False: None
    g._refresh_plot = lambda *a, **k: None
    g.backend = types.SimpleNamespace(shutdown=lambda: None, heater_problem="")
    g.experiment_state = "ramping"
    g.is_running = True
    g._loop_after_id = "loop#1"
    g._plot_after_id = "plot#2"
    g.stop_experiment("Done")
    cancelled = [c.args[0] for c in g.root.after_cancel.call_args_list]
    assert "loop#1" in cancelled, (rel, cancelled)


@pytest.mark.parametrize("rel,_be,gui_cls,_two", ALL_CTRL)
def test_h1_17_on_closing_warns_when_heater_problem_present(rel, _be, gui_cls, _two, monkeypatch):
    mod = _load(rel)
    for state in ("ramping", "idle"):  # both active close AND post-unattended-stop close
        warned = []
        monkeypatch.setattr(mod.messagebox, "askyesno", lambda *a, **k: True)
        monkeypatch.setattr(mod.messagebox, "showwarning", lambda title, *a, **k: warned.append(title))
        g = object.__new__(getattr(mod, gui_cls))
        g.root = MagicMock()
        g.experiment_state = state
        g.backend = types.SimpleNamespace(heater_problem="RANGE? reads 5 after RANGE 0")
        g.stop_experiment = lambda r="": None
        g._on_closing()
        assert warned and "HEATER STATE UNKNOWN" in warned[0], (rel, state)
        g.root.destroy.assert_called_once()


@pytest.mark.parametrize("rel,gui_cls", IV_ALL)
def test_h1_12_iv_on_closing_warns_if_worker_still_alive(rel, gui_cls, monkeypatch):
    mod = _load(rel)
    answers = [True, True, True, False]  # 1st close: yes stop, yes keep waiting; 2nd: yes stop, no force close
    asked = []
    monkeypatch.setattr(mod.messagebox, "askyesno",
                        lambda title, *a, **k: (asked.append(title), answers.pop(0))[1])

    class _StuckThread:
        def is_alive(self):
            return True

        def join(self, timeout=None):
            pass

    g = object.__new__(getattr(mod, gui_cls))
    g.is_running = True
    g.stop_event = threading.Event()
    g.measurement_thread = _StuckThread()
    g._pump_after_id = "p#1"
    g.root = MagicMock()
    g.log = lambda m: None

    # Keep waiting -> root NOT destroyed
    g._on_closing()
    g.root.destroy.assert_not_called()
    assert any("Shutdown" in t for t in asked)

    # Choose No (force close) -> root destroyed
    g._on_closing()
    g.root.destroy.assert_called_once()


@pytest.mark.parametrize("rel", CCR_ALL)
def test_h1_16_ccr_close_warning_includes_k2400_problems(rel, monkeypatch):
    src = _src(rel)
    assert 'self._k2400_problems = [p for p in probs if p.startswith("K2400")]' in src, rel
    mod = _load(rel)
    gui_cls = next(
        obj for obj in vars(mod).values()
        if isinstance(obj, type) and hasattr(obj, "_finish_close")
    )
    # K2400-only problem shows Keithley 2400 warning (NOT LS350 heater label)
    seen = []
    monkeypatch.setattr(mod.messagebox, "showwarning", lambda t, m, *a, **k: seen.append((t, m)))
    g = object.__new__(gui_cls)
    g.root = MagicMock()
    g._heater_problems = []
    g._k2400_problems = ["K2400 output off failed: timeout"]
    g._finish_close()
    assert len(seen) == 1
    assert "K2400" in seen[0][0] and "Keithley 2400" in seen[0][1]
    assert "LS350" not in seen[0][0]

    # Both heater and K2400 problems mention both instruments
    seen.clear()
    g2 = object.__new__(gui_cls)
    g2.root = MagicMock()
    g2._heater_problems = ["RANGE 1,0 failed: timeout"]
    g2._k2400_problems = ["K2400 output off failed: timeout"]
    g2._finish_close()
    assert len(seen) == 1
    assert "HEATER" in seen[0][0] and "K2400" in seen[0][0]
    assert "LS350" in seen[0][1] and "Keithley 2400" in seen[0][1]


def test_h1_15_csv_compliance_and_rdgst_columns_present():
    six_rt = [
        K + "k2400/RT_K2400_L340_T_Control_GUI.py",
        K + "k2400/RT_K2400_L350_T_Control_GUI.py",
        K + "k2400/RT_K2400_L340_T_Sensing_GUI.py",
        K + "k2400/RT_K2400_L350_T_Sensing_GUI.py",
        K + "k2400_2182/RT_K2400_K2182_L340_T_Sensing_GUI.py",
        K + "k2400_2182/RT_K2400_K2182_L350_T_Sensing_GUI.py",
    ]
    for rel in six_rt:
        src = _src(rel)
        assert '"Compliance"' in src, rel
    assert '"LS340 Reading Status"' in _src(K + "k2400/RT_K2400_L340_T_Control_GUI.py")


def test_h1_21_retention_rest_restores_output_and_l340_masks_invalid_temp(tmp_path):
    # MasterRetentionWorker.rest() checks output_is_on() return value
    ret = _load(MEMRISTOR_ALL[1])
    calls = []
    w = object.__new__(ret.MasterRetentionWorker)
    w.master_p = {"rest_s": 0.05, "t_stop": 1.0}
    w.stop_event = threading.Event()
    w.sleep = lambda s: None
    w.logs = []
    w.log = w.logs.append
    w.status = lambda **kw: None
    w.post_overall = lambda done: None
    events = []
    w.master_event = events.append
    w.shutdown_step_v = lambda: 0.1
    w.with_retry = lambda fn, what="": fn()
    w.link = types.SimpleNamespace(
        ramp_to_zero=lambda step: calls.append(("ramp_zero", step)),
        output_is_on=lambda: (calls.append(("output_is_on",)), False)[1],
        source=lambda v: calls.append(("source", v)),
        output=lambda on: calls.append(("output", on)),
    )
    old_interval = ret.REST_CHECK_INTERVAL_S
    ret.REST_CHECK_INTERVAL_S = 0.0
    try:
        assert w.rest(1) is False
    finally:
        ret.REST_CHECK_INTERVAL_S = old_interval
    assert ("output_is_on",) in calls
    assert ("source", 0.0) in calls and ("output", True) in calls
    assert any(e.startswith("REST_OUTPUT_OFF") for e in events), events
    assert any(e.startswith("REST_OUTPUT_RESTORED") for e in events), events

    # RT_K2400_K2182_L340_T_Sensing masks invalid RDGST temp as NaN on plot
    sens = _load(L340_SENS[1][0])
    g = object.__new__(sens.VT_GUI_Passive)
    g.is_running = True
    g.root = MagicMock()
    g.canvas = MagicMock()
    g.ax_main = MagicMock()
    g.line_main = MagicMock()
    g.log = lambda m: None
    g.start_time = 0.0
    g.data_filepath = str(tmp_path / "l340_sens.csv")
    g.data_storage = {"temperature": [], "voltage": [], "resistance": []}
    g.params = {"sensor": "A", "current_ma": 1.0, "delay_s": 1.0}
    g.backend = types.SimpleNamespace(
        last_compliance_tripped=False,
        get_measurement=lambda sensor: (0.0, 1e-3, 32),  # status=32 (invalid)
    )
    g._experiment_loop()
    assert math.isnan(g.data_storage["temperature"][0])
    with open(g.data_filepath, newline="") as fh:
        row = list(csv.reader(fh))[0]
    assert row[4] == "0" and row[5] == "32"


@pytest.mark.parametrize("rel,_be,gui_cls,_two", ALL_8_LS_RT)
def test_h1_21_visa_scan_guards_list_resources_errors(rel, _be, gui_cls, _two):
    mod = _load(rel)
    g = object.__new__(getattr(mod, gui_cls))
    g.logs = []
    g.log = g.logs.append
    g.backend = types.SimpleNamespace(
        rm=types.SimpleNamespace(list_resources=lambda: (_ for _ in ()).throw(RuntimeError("NI-VISA broken")))
    )
    g._scan_for_visa()
    assert any("VISA scan error" in m for m in g.logs), g.logs


@pytest.mark.parametrize("rel", [
    K + "k2400/RT_K2400_L340_T_Control_GUI.py",
    K + "k2400/RT_K2400_L350_T_Control_GUI.py",
    K + "k2400/RT_K2400_L340_T_Sensing_GUI.py",
    K + "k2400/RT_K2400_L350_T_Sensing_GUI.py",
    K + "k2400/RT_K2400_CC34_T_Sensing_GUI.py",
    K + "k2400/IV_K2400_GUI.py",
    K + "k2400_2182/IV_K2400_K2182_GUI.py",
] + CCR_ALL)
def test_h1_14_isfinite_validation_present(rel):
    assert "math.isfinite" in _src(rel), rel


def test_k2400_l350_upper_temp_safety_limit():
    mod = _load(K + "k2400/RT_K2400_L350_T_Control_GUI.py")
    assert mod.RT_GUI_Active.MAX_SAFE_TEMP_K == 350.0

    def _validate(start, end, rate, cutoff):
        g = object.__new__(mod.RT_GUI_Active)
        g.terminals_var = types.SimpleNamespace(get=lambda: mod.TERMINAL_REAR)
        g.sense_mode_var = types.SimpleNamespace(get=lambda: mod.SENSE_4WIRE)
        g.ls_cb = types.SimpleNamespace(get=lambda: "GPIB0::12::INSTR")
        g.k2400_cb = types.SimpleNamespace(get=lambda: "GPIB0::24::INSTR")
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
