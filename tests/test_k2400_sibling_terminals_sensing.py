"""Sibling parity tests for Keithley 2400 Rear/Front terminals, 2/4-wire
sensing, configuration order, overflow handling, and shutdown fallback
across all K2400 and K2400 + K2182A modules (Issue #53 Section C).

No hardware and no Tk root required. Runnable as plain Python or pytest.
"""

import importlib.util
import math
import os
import sys
import tempfile
import types

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import matplotlib  # noqa: E402
matplotlib.use("Agg")

K2400_RT_SPECS = [
    ("k2400_l350_ctrl", "pica/keithley/k2400/RT_K2400_L350_T_Control_GUI.py",
     "RT_Backend_Active", "RT_GUI_Active", "l350"),
    ("k2400_l350_sens", "pica/keithley/k2400/RT_K2400_L350_T_Sensing_GUI.py",
     "RT_Backend_Passive", "RT_GUI_Passive", "l350"),
    ("k2400_l340_ctrl", "pica/keithley/k2400/RT_K2400_L340_T_Control_GUI.py",
     "RT_Backend_Active", "RT_GUI_Active", "l340_ctrl"),
    ("k2400_l340_sens", "pica/keithley/k2400/RT_K2400_L340_T_Sensing_GUI.py",
     "RT_Backend_Passive", "RT_GUI_Passive", "l340_sens"),
    ("k2400_cc34_sens", "pica/keithley/k2400/RT_K2400_CC34_T_Sensing_GUI.py",
     "RT_Backend_Passive", "RT_GUI_Passive", "cc34"),
]

K2400_2182_RT_SPECS = [
    ("k2182_l350_ctrl", "pica/keithley/k2400_2182/RT_K2400_K2182_T_Control_GUI.py",
     "VT_Backend", "VT_GUI_Active", "l350"),
    ("k2182_l350_sens", "pica/keithley/k2400_2182/RT_K2400_K2182_L350_T_Sensing_GUI.py",
     "VT_Backend_Passive", "VT_GUI_Passive", "l350"),
    ("k2182_l340_ctrl", "pica/keithley/k2400_2182/RT_K2400_K2182_L340_T_Control_GUI.py",
     "VT_Backend", "VT_GUI_Active", "l340_ctrl"),
    ("k2182_l340_sens", "pica/keithley/k2400_2182/RT_K2400_K2182_L340_T_Sensing_GUI.py",
     "VT_Backend_Passive", "VT_GUI_Passive", "l340_sens"),
    ("k2182_cc34_sens", "pica/keithley/k2400_2182/RT_K2400_K2182_CC34_T_Sensing_GUI.py",
     "VT_Backend_Passive", "VT_GUI_Passive", "cc34"),
]


def _load(name, rel_path):
    path = os.path.join(REPO_ROOT, rel_path)
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class FakeK2400:
    TRACKED = ("wires", "source_current_range", "compliance_voltage", "source_current")

    def __init__(self, voltage_value=0.123, fail_shutdown=False, compliance_tripped=False):
        object.__setattr__(self, "events", [])
        object.__setattr__(self, "id", "KEITHLEY INSTRUMENTS INC.,MODEL 2400,1,C32")
        object.__setattr__(self, "voltage_value", voltage_value)
        object.__setattr__(self, "fail_shutdown", fail_shutdown)
        object.__setattr__(self, "compliance_tripped", compliance_tripped)
        object.__setattr__(self, "measured", False)

    def __setattr__(self, name, value):
        if name in self.TRACKED:
            self.events.append(("set", name, value))
            object.__setattr__(self, "measured", False)
        object.__setattr__(self, name, value)

    def reset(self):
        self.events.append(("call", "reset"))

    def use_rear_terminals(self):
        self.events.append(("call", "use_rear_terminals"))

    def use_front_terminals(self):
        self.events.append(("call", "use_front_terminals"))

    def apply_current(self):
        self.events.append(("call", "apply_current"))

    def measure_voltage(self, *args, **kwargs):
        self.events.append(("call", "measure_voltage"))

    def enable_source(self):
        self.events.append(("call", "enable_source"))

    def write(self, cmd):
        self.events.append(("write", cmd))

    def ask(self, cmd):
        self.events.append(("ask", cmd))
        if "PROT:TRIP?" in cmd.upper():
            # The lab 2400 answered 0 until the next :READ? (28 Dec 2026, 3 of 3).
            return "1" if self.compliance_tripped and self.measured else "0"
        return "0"

    def shutdown(self):
        self.events.append(("call", "shutdown"))
        if self.fail_shutdown:
            raise RuntimeError("VISA bus error")

    @property
    def voltage(self):
        object.__setattr__(self, "measured", True)
        return self.voltage_value


class FakeLakeshore:
    def __init__(self):
        self.writes = []
        self.queries = []

    def write(self, cmd):
        self.writes.append(cmd)

    def query(self, cmd):
        self.queries.append(cmd)
        c = cmd.strip().upper()
        if c == "CSET? 1":
            return "A,1,1,1"
        if c == "CMODE? 1":
            return "1"
        if c == "CLIMIT? 1":
            return "400.0,10.0,10.0,3,5"
        if c == "RANGE?":
            return "0"
        if c.startswith("KRDG?"):
            return "300.0"
        if c.startswith("RDGST?"):
            return "0"
        return "0"

    def close(self):
        pass


class FakeK2182:
    def __init__(self, voltages=(0.001, 0.001)):
        self.writes = []
        self.voltages = list(voltages)

    def write(self, cmd):
        self.writes.append(cmd)

    def assert_trigger(self):
        pass

    def wait_for_srq(self, timeout=10):
        pass

    def query_ascii_values(self, cmd):
        return list(self.voltages)

    def query(self, cmd):
        return "0"

    def close(self):
        pass


class FakeCryocon:
    def query(self, cmd):
        return "77.350"

    def close(self):
        pass


def _attach_fakes(mod, cls_name, kind, k2400=None, with_2182=False):
    be = object.__new__(getattr(mod, cls_name))
    be.k2400 = k2400 or FakeK2400()
    be.rm = object()
    if with_2182:
        be.k2182 = FakeK2182()
    if kind == "cc34":
        be.cryocon = FakeCryocon()
    else:
        be.lakeshore = FakeLakeshore()
        if kind == "l340_ctrl":
            be.control_input = "A"
            be.lakeshore_idn = "LSCI,MODEL340,123,1.0"
        elif kind == "l340_sens":
            be.lakeshore_idn = "LSCI,MODEL340,123,1.0"
    return be


# ---------------------------------------------------------------------------
# 1. K2400 R-T modules (5 files): Rear default / Front, 4-Wire default / 2-Wire
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("key,rel,be_cls,gui_cls,kind", K2400_RT_SPECS,
                         ids=[s[0] for s in K2400_RT_SPECS])
def test_k2400_rt_defaults_order_overrides_and_refusals(key, rel, be_cls, gui_cls, kind, monkeypatch):
    mod = _load(f"sib_{key}", rel)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)

    # Default: Rear terminals, 4-Wire, measure_voltage before compliance_voltage
    be = _attach_fakes(mod, be_cls, kind)
    be.configure_instruments(1.0, 10.0)
    names = [e[1] for e in be.k2400.events if e[0] in ("call", "set")]
    # the error queue is emptied before the output goes on
    assert be.k2400.events.index(("ask", ":SYST:ERR?")) < be.k2400.events.index(("call", "enable_source"))
    assert names == [
        "reset", "use_rear_terminals", "wires", "apply_current",
        "measure_voltage", "source_current_range", "compliance_voltage",
        "source_current", "enable_source",
    ], (key, names)
    assert ("set", "wires", 4) in be.k2400.events
    assert ("set", "source_current_range", 1e-3) in be.k2400.events
    assert ("set", "compliance_voltage", 10.0) in be.k2400.events

    # Front + 2-Wire override
    be2 = _attach_fakes(mod, be_cls, kind)
    be2.configure_instruments(2.0, 5.0, terminals=mod.TERMINAL_FRONT, wires=2)
    assert ("call", "use_front_terminals") in be2.k2400.events
    assert ("set", "wires", 2) in be2.k2400.events

    # Invalid terminal / sensing rejected
    be3 = _attach_fakes(mod, be_cls, kind)
    with pytest.raises(ValueError):
        be3.configure_instruments(1.0, 10.0, terminals="Side", wires=4)
    with pytest.raises(ValueError):
        be3.configure_instruments(1.0, 10.0, terminals=mod.TERMINAL_REAR, wires=3)


@pytest.mark.parametrize("key,rel,be_cls,gui_cls,kind", K2400_RT_SPECS,
                         ids=[s[0] for s in K2400_RT_SPECS])
def test_k2400_rt_overflow_and_shutdown_fallback(key, rel, be_cls, gui_cls, kind):
    mod = _load(f"sib_ovf_{key}", rel)

    # Overflow reading (9.91E+37) becomes NaN
    be = _attach_fakes(mod, be_cls, kind, k2400=FakeK2400(voltage_value=9.91e37))
    res = be.get_measurement()
    voltage = res[1]
    assert math.isnan(voltage), (key, res)

    # List/tuple reading unwraps element 0
    be_seq = _attach_fakes(mod, be_cls, kind, k2400=FakeK2400(voltage_value=[0.42, 0.001]))
    assert math.isclose(be_seq.get_measurement()[1], 0.42), key

    # Shutdown failure falls back to OUTPUT OFF without raising
    be_sd = _attach_fakes(mod, be_cls, kind, k2400=FakeK2400(fail_shutdown=True))
    be_sd.shutdown()
    assert ("write", "OUTPUT OFF") in be_sd.k2400.events, key


# ---------------------------------------------------------------------------
# 2. K2400 + K2182A R-T modules (5 files): Rear default / Front, NO wires
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("key,rel,be_cls,gui_cls,kind", K2400_2182_RT_SPECS,
                         ids=[s[0] for s in K2400_2182_RT_SPECS])
def test_k2400_2182_rt_terminals_only_and_shutdown_fallback(key, rel, be_cls, gui_cls, kind, monkeypatch):
    mod = _load(f"sib_{key}", rel)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)

    # Default: Rear terminals; NO wires / RSEN (K2182 measures voltage)
    be = _attach_fakes(mod, be_cls, kind, with_2182=True)
    be.configure_instruments(1.0, 10.0)
    names = [e[1] for e in be.k2400.events if e[0] in ("call", "set")]
    # the error queue is emptied before the output goes on
    assert be.k2400.events.index(("ask", ":SYST:ERR?")) < be.k2400.events.index(("call", "enable_source"))
    assert names == [
        "reset", "use_rear_terminals", "apply_current",
        "measure_voltage", "source_current_range", "compliance_voltage",
        "source_current", "enable_source",
    ], (key, names)
    assert "wires" not in names, key
    assert not hasattr(mod, "SENSE_OPTIONS"), key

    # Front override + invalid refusal
    be2 = _attach_fakes(mod, be_cls, kind, with_2182=True)
    be2.configure_instruments(1.0, 10.0, terminals=mod.TERMINAL_FRONT)
    assert ("call", "use_front_terminals") in be2.k2400.events

    be3 = _attach_fakes(mod, be_cls, kind, with_2182=True)
    with pytest.raises(ValueError):
        be3.configure_instruments(1.0, 10.0, terminals="Side")

    # Shutdown fallback
    be_sd = _attach_fakes(mod, be_cls, kind, k2400=FakeK2400(fail_shutdown=True), with_2182=True)
    be_sd.shutdown()
    assert ("write", "OUTPUT OFF") in be_sd.k2400.events, key


# ---------------------------------------------------------------------------
# 3. CC34 reconnect preserves custom terminals / sensing + K2182 scan fix
# ---------------------------------------------------------------------------

def test_cc34_k2400_reconnect_preserves_front_and_2wire(monkeypatch):
    mod = _load("sib_cc34_k2400_reconn",
                "pica/keithley/k2400/RT_K2400_CC34_T_Sensing_GUI.py")
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)

    made = []

    class TrackK2400(FakeK2400):
        def __init__(self, addr):
            super().__init__()
            object.__setattr__(self, "adapter", types.SimpleNamespace(close=lambda: None))
            made.append(self)

    monkeypatch.setattr(mod, "Keithley2400", TrackK2400)
    monkeypatch.setattr(mod, "PYMEASURE_AVAILABLE", True)
    monkeypatch.setattr(mod, "open_cryocon_session",
                        lambda addr, log=None: (types.SimpleNamespace(
                            query=lambda c: "K" if "UNITS?" in c else "77.3",
                            close=lambda: None), "Cryocon Model 34"))

    be = object.__new__(mod.RT_Backend_Passive)
    be.k2400 = be.cryocon = None
    be.rm = object()
    be.connect("GPIB0::24::INSTR", "GPIB0::23::INSTR")
    be.configure_instruments(1.0, 10.0, terminals=mod.TERMINAL_FRONT, wires=2)
    be.reconnect()

    assert len(made) == 2
    assert made[1].events == made[0].events
    assert ("call", "use_front_terminals") in made[1].events
    assert ("set", "wires", 2) in made[1].events


def test_cc34_k2400_2182_scan_always_selects_k2182_even_when_cryocon_found(monkeypatch):
    mod = _load("sib_cc34_k2182_scan",
                "pica/keithley/k2400_2182/RT_K2400_K2182_CC34_T_Sensing_GUI.py")

    class FakeCB(dict):
        def __init__(self):
            super().__init__()
            self.value = ""

        def set(self, v):
            self.value = v

    gui = object.__new__(mod.VT_GUI_Passive)
    gui.logs = []
    gui.log = gui.logs.append
    gui.cc_cb = FakeCB()
    gui.k2400_cb = FakeCB()
    gui.k2182_cb = FakeCB()
    resources = ("GPIB0::7::INSTR", "GPIB0::23::INSTR", "GPIB0::24::INSTR")
    gui.backend = types.SimpleNamespace(
        rm=types.SimpleNamespace(list_resources=lambda: resources))

    monkeypatch.setattr(mod, "identify_resources",
                        lambda rm, res: {"GPIB0::23::INSTR": "Cryocon Model 34, Rev 3.03A"})
    gui._scan_for_visa()
    assert gui.cc_cb.value == "GPIB0::23::INSTR"
    assert gui.k2400_cb.value == "GPIB0::24::INSTR"
    assert gui.k2182_cb.value == "GPIB0::7::INSTR"


# ---------------------------------------------------------------------------
# 4. Memristor modules: Rear default / Front, 2-Wire default / 4-Wire, headers
# ---------------------------------------------------------------------------

def test_memristor_modules_support_rear_front_and_2_4_wire_in_scpi_reconnect_and_headers():
    sys.path.insert(0, os.path.join(REPO_ROOT, "tests"))
    from memristor_test_support import (
        FakeK2400 as MemFakeK2400, analysis, endurance, make_link, read_file,
        retention, run_endurance, run_retention, run_sweep, sweep,
    )

    # Link reconnect preserves Front + 4-Wire across all 3 modules
    for mod in (sweep, endurance, retention):
        fake = MemFakeK2400()
        link = make_link(mod, fake)
        link.open()
        link.configure(20, 20.0, 1e-5, 0.1,
                       terminals=mod.TERMINAL_FRONT, sense=mod.SENSE_4WIRE)
        fake.writes.clear()
        link.reconnect()
        assert ":ROUT:TERM FRON" in fake.writes
        assert ":SYST:RSEN ON" in fake.writes

        with pytest.raises(ValueError):
            link.configure(20, 20.0, 1e-5, 0.1, terminals="Side")
        with pytest.raises(ValueError):
            link.configure(20, 20.0, 1e-5, 0.1, sense="3-Wire")

    # Data file headers record selected terminals and sense
    with tempfile.TemporaryDirectory() as d:
        _, _, spath = run_sweep(MemFakeK2400(1e6), d,
                                terminals=sweep.TERMINAL_REAR, sense=sweep.SENSE_4WIRE)
        hdr, _, _ = read_file(spath)
        blk = analysis.header_blocks(hdr)["instrument"]
        assert blk["terminals"] == "REAR" and blk["sense"] == "4-wire"

    with tempfile.TemporaryDirectory() as d:
        _, _, epath, rpath = run_endurance(MemFakeK2400(1e6), d, n_cycles=1,
                                           terminals=endurance.TERMINAL_FRONT,
                                           sense=endurance.SENSE_4WIRE)
        for p in (epath, rpath):
            hdr, _, _ = read_file(p)
            blk = analysis.header_blocks(hdr)["instrument"]
            assert blk["terminals"] == "FRONT" and blk["sense"] == "4-wire"

    with tempfile.TemporaryDirectory() as d:
        _, _, wpath, rdpath = run_retention(MemFakeK2400(1e6), d,
                                            terminals=retention.TERMINAL_REAR,
                                            sense=retention.SENSE_4WIRE)
        for p in (wpath, rdpath):
            hdr, _, _ = read_file(p)
            blk = analysis.header_blocks(hdr)["instrument"]
            assert blk["terminals"] == "REAR" and blk["sense"] == "4-wire"


# ---------------------------------------------------------------------------
# 5. Compliance-trip detection across all 10 R-T backends
# ---------------------------------------------------------------------------

ALL_RT_SPECS = [
    (key, rel, be_cls, gui_cls, kind, False)
    for key, rel, be_cls, gui_cls, kind in K2400_RT_SPECS
] + [
    (key, rel, be_cls, gui_cls, kind, True)
    for key, rel, be_cls, gui_cls, kind in K2400_2182_RT_SPECS
]


@pytest.mark.parametrize("key,rel,be_cls,gui_cls,kind,with_2182", ALL_RT_SPECS,
                         ids=[s[0] for s in ALL_RT_SPECS])
def test_rt_backends_detect_compliance_trip(key, rel, be_cls, gui_cls, kind, with_2182):
    mod = _load(f"sib_comp_{key}", rel)

    be_ok = _attach_fakes(mod, be_cls, kind,
                          k2400=FakeK2400(compliance_tripped=False),
                          with_2182=with_2182)
    be_ok.get_measurement()
    assert be_ok.last_compliance_tripped is False, key
    assert ("ask", ":SENS:VOLT:PROT:TRIP?") in be_ok.k2400.events, key

    be_trip = _attach_fakes(mod, be_cls, kind,
                            k2400=FakeK2400(compliance_tripped=True),
                            with_2182=with_2182)
    be_trip.get_measurement()
    assert be_trip.last_compliance_tripped is True, key

    be_trip.shutdown()
    assert be_trip.last_compliance_tripped is False, key


# ---------------------------------------------------------------------------
# 6. R-T GUI validation & set_ui_state across all 10 R-T GUIs (headless)
# ---------------------------------------------------------------------------

class _FakeWidget:
    def __init__(self, value=""):
        self.value = value
        self.state = "normal"

    def get(self):
        return self.value

    def set(self, v):
        self.value = v

    def config(self, **kw):
        if "state" in kw:
            self.state = kw["state"]

    configure = config


def _make_headless_rt_gui(mod, gui_cls, kind, with_2182, save_dir, overrides=None):
    gui = object.__new__(getattr(mod, gui_cls))
    entries = {
        "Sample Name": "TestSample",
        "Save Location": save_dir,
        "Source Current (mA)": "1.0",
        "Compliance (V)": "10.0",
        "Logging Delay (s)": "1.0",
        "Start Temp (K)": "300.0",
        "End Temp (K)": "320.0",
        "Ramp Rate (K/min)": "2.0",
        "Safety Cutoff (K)": "350.0",
    }
    if overrides:
        entries.update(overrides)
    gui.entries = {k: _FakeWidget(v) for k, v in entries.items()}
    gui.ls_cb = _FakeWidget("GPIB0::12::INSTR")
    gui.cc_cb = _FakeWidget("GPIB0::23::INSTR")
    gui.k2400_cb = _FakeWidget("GPIB0::24::INSTR")
    gui.k2182_cb = _FakeWidget("GPIB0::7::INSTR")
    gui.input_var = _FakeWidget("A")
    gui.sensor_var = _FakeWidget("A")
    gui.heater_off_var = _FakeWidget(True)
    gui.terminals_var = _FakeWidget(mod.TERMINAL_REAR)
    gui.terminals_cb = _FakeWidget(mod.TERMINAL_REAR)
    if not with_2182:
        gui.sense_mode_var = _FakeWidget(mod.SENSE_4WIRE)
        gui.sense_mode_cb = _FakeWidget(mod.SENSE_4WIRE)
    gui.start_button = _FakeWidget()
    gui.stop_button = _FakeWidget()
    gui.input_cb = _FakeWidget("A")
    gui.sensor_cb = _FakeWidget("A")
    gui.heater_off_cb = _FakeWidget()
    return gui


@pytest.mark.parametrize("key,rel,be_cls,gui_cls,kind,with_2182", ALL_RT_SPECS,
                         ids=[s[0] for s in ALL_RT_SPECS])
def test_rt_gui_validation_and_set_ui_state(key, rel, be_cls, gui_cls, kind, with_2182):
    mod = _load(f"sib_gui_{key}", rel)
    with tempfile.TemporaryDirectory() as d:
        gui = _make_headless_rt_gui(mod, gui_cls, kind, with_2182, d)
        params = gui._validate_and_get_params()
        assert params["terminals"] == mod.TERMINAL_REAR, key
        if not with_2182:
            assert params["sense_mode"] == mod.SENSE_4WIRE and params["wires"] == 4, key

        # Reject 0 mA, > 1.05 A, bad compliance, 0 or negative delay, bad terminals
        for bad in (
            {"Source Current (mA)": "0"},
            {"Source Current (mA)": "1500"},
            {"Compliance (V)": "0"},
            {"Compliance (V)": "250"},
            {"Logging Delay (s)": "0"},
            {"Logging Delay (s)": "-0.5"},
        ):
            g_bad = _make_headless_rt_gui(mod, gui_cls, kind, with_2182, d, overrides=bad)
            with pytest.raises(ValueError):
                g_bad._validate_and_get_params()

        g_term = _make_headless_rt_gui(mod, gui_cls, kind, with_2182, d)
        g_term.terminals_var.set("Side")
        with pytest.raises(ValueError):
            g_term._validate_and_get_params()

        if not with_2182:
            g_sense = _make_headless_rt_gui(mod, gui_cls, kind, with_2182, d)
            g_sense.sense_mode_var.set("3-Wire")
            with pytest.raises(ValueError):
                g_sense._validate_and_get_params()

        # set_ui_state locks comboboxes while running and restores readonly when idle
        gui.set_ui_state(True)
        assert gui.terminals_cb.state == "disabled", key
        if not with_2182:
            assert gui.sense_mode_cb.state == "disabled", key
        gui.set_ui_state(False)
        assert gui.terminals_cb.state == "readonly", key
        if not with_2182:
            assert gui.sense_mode_cb.state == "readonly", key


# ---------------------------------------------------------------------------
# 7. IV K2182 set_ui_state, Memristor collect_common_params, DirectControl sync
# ---------------------------------------------------------------------------

def test_iv_k2400_k2182_set_ui_state_locks_terminals_cb():
    mod = _load("sib_iv_k2182_ui",
                "pica/keithley/k2400_2182/IV_K2400_K2182_GUI.py")
    gui = object.__new__(mod.IV_GUI)
    gui.start_button = _FakeWidget()
    gui.stop_button = _FakeWidget()
    gui.entries = {"Sample Name": _FakeWidget("S1")}
    gui.k2400_cb = _FakeWidget()
    gui.k2182_cb = _FakeWidget()
    gui.terminals_cb = _FakeWidget(mod.TERMINAL_REAR)
    gui.sweep_type_cb = _FakeWidget(mod.SWEEP_NEG_MAX_TO_MAX)
    gui.custom_list_text = _FakeWidget()
    gui._on_sweep_type_change = lambda: None

    gui.set_ui_state(True)
    assert gui.terminals_cb.state == "disabled"
    gui.set_ui_state(False)
    assert gui.terminals_cb.state == "readonly"


def test_memristor_collect_common_params_defaults_and_validation():
    sys.path.insert(0, os.path.join(REPO_ROOT, "tests"))
    from memristor_test_support import endurance, retention, sweep

    for mod, cls_name in (
        (sweep, "SweepGUI"),
        (endurance, "EnduranceGUI"),
        (retention, "RetentionGUI"),
    ):
        with tempfile.TemporaryDirectory() as d:
            app = object.__new__(getattr(mod, cls_name))
            app.file_location_path = d
            vals = {
                "sample_name": "Dev1",
                "visa_address": "GPIB0::24::INSTR",
                "protection": "20",
                "terminals": "",
                "sense": "",
            }
            app.get_str = lambda k, _v=vals: _v.get(k, "")
            p = app.collect_common_params()
            assert p["terminals"] == mod.TERMINAL_REAR
            assert p["sense"] == mod.SENSE_2WIRE

            vals["terminals"] = "Side"
            with pytest.raises(ValueError, match="Terminals"):
                app.collect_common_params()
            vals["terminals"] = mod.TERMINAL_FRONT
            vals["sense"] = "3-Wire"
            with pytest.raises(ValueError, match="Sensing"):
                app.collect_common_params()
            vals["sense"] = mod.SENSE_4WIRE
            p2 = app.collect_common_params()
            assert p2["terminals"] == mod.TERMINAL_FRONT
            assert p2["sense"] == mod.SENSE_4WIRE


def test_direct_control_headless_connect_syncs_and_handles_query_error():
    mod = _load("sib_dc_sync",
                "pica/keithley/k2400/K2400_DirectControl_GUI.py")

    def _run_connect(rear_reply, four_wire_reply, raise_err=False):
        writes = []

        class _FakeDCBackend:
            def __init__(self):
                self.limits = mod.SourceMeterLimits("2400")

            def connect(self, addr):
                return "KEITHLEY INSTRUMENTS INC.,MODEL 2400,123,C32"

            def set_read_elements(self):
                pass

            def get_terminals(self):
                if raise_err:
                    raise RuntimeError("timeout")
                return rear_reply

            def get_sense_mode(self):
                if raise_err:
                    raise RuntimeError("timeout")
                return four_wire_reply

            def get_output_state(self):
                return False

            def set_terminals(self, rear):
                writes.append(("terminals", rear))

            def set_sense_mode(self, four_wire):
                writes.append(("sense", four_wire))

        gui = object.__new__(mod.K2400DirectControlGUI)
        gui.backend = _FakeDCBackend()
        gui.visa_cb = _FakeWidget("GPIB0::24::INSTR")
        gui.rear_var = _FakeWidget(True)
        gui.four_wire_var = _FakeWidget(True)
        gui.poll_var = _FakeWidget(False)
        gui.status_label = _FakeWidget()
        gui.connect_btn = _FakeWidget()
        gui.disconnect_btn = _FakeWidget()
        gui.scan_btn = _FakeWidget()
        gui.model_label = _FakeWidget()
        gui.output_btn = _FakeWidget()
        gui.is_connected = False
        gui.output_live = False
        gui.compliance_confirmed = False
        gui.logs = []
        gui.log = gui.logs.append
        gui._set_controls_enabled = lambda enabled: None
        gui._do_connect()
        return gui, writes

    # Normal read-only sync: Front + 2-Wire reflected without writing, logged before separator
    gui, writes = _run_connect(False, False)
    assert writes == []
    assert gui.rear_var.get() is False
    assert gui.four_wire_var.get() is False
    sep_idx = next(i for i, line in enumerate(gui.logs) if line.startswith("-----"))
    term_idx = next(i for i, line in enumerate(gui.logs) if "Terminals" in line)
    sense_idx = next(i for i, line in enumerate(gui.logs) if "Sensing" in line)
    assert term_idx < sep_idx and sense_idx < sep_idx

    # Query failure: logs unverified warning without crashing or writing
    gui_err, writes_err = _run_connect(False, False, raise_err=True)
    assert writes_err == []
    assert any("unverified" in line for line in gui_err.logs)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
