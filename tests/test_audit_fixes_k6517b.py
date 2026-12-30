"""Regression tests for Group 3 (Keithley 6517B High Resistance & Pyroelectricity)
verified audit fixes (Waves 1, 2, 3, 5).

Covers:
  - H3-01: Pyroelectric_K6517B_Working_Instrument_Control.py LS350 SCPI, IDN,
           T_final <= Tset, overflow guard, isolated heater-first & HV-off shutdown.
  - H3-02: IV_K6517B_GUI.py & Poling_K6517B_Instrument_Control.py <= 10 V/step
           HV ramp-up/down, stop_event interruption, raw fallback, ZCH ON, :OUTP?
           readback, adapter.close().
  - H3-03 / H3-08 / H3-14 / H3-21 / H3-25: IV_K6517B_L350_T_Control CLI
           safety_cutoff forwarded to stabilize_temperature, no live *RST, SETP
           before RANGE, HTRST? polling, hidden tk.Tk() destroyed.
  - H3-04: RT_K6517B_CCR_T_{Control,Sensing}_GUI.py k_sourcing race eliminated.
  - N-B-NEW-01 / H3-06: RT_K6517B_CCR_T_Control_GUI.py latched HTRST?, tripped
           heater RANGE?==0 abort, cutoff before handover, finite t0 check.
  - H3-05: *IDN? verification across K6517B & LS350 modules.
  - H3-09 / H3-23: Pyroelectric_K6517B_L350_GUI.py HTRST? error not masked as 0,
           locked status read, RANGE? 1 verify on shutdown.
  - H3-11: math.isfinite() validation in IV GUI & CCR Control/Sensing GUIs.
  - H3-12: Current_K6517B_Simple CLI finally shutdown on non-Ctrl+C exception,
           *IDN?, ZCH ON, overflow guard, adapter.close().
  - H3-13: PyroDataVisualization_Simple CLI comment='#', cancel guard, no deiconify.
  - H3-14 / H3-15 / H3-16 / H3-17 / H3-18 / H3-19 / H3-20 / H3-21 / H3-24 / H3-26.
"""

import importlib.util
import inspect
import math
import os
import pathlib
import queue
import sys
import threading
import types
from unittest.mock import MagicMock

import matplotlib
matplotlib.use("Agg")
import pytest  # noqa: E402

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
K6517B = REPO_ROOT / "pica" / "keithley" / "k6517b"


def _load(rel_path, prefix="audit_k6517b_"):
    path = REPO_ROOT / rel_path
    name = prefix + path.stem
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class _FakeAdapter:
    def __init__(self):
        self.closed = False
        self.connection = types.SimpleNamespace(timeout=2000, clear=lambda: None)

    def close(self):
        self.closed = True


class _FakeK6517B:
    def __init__(self, address="GPIB1::27::INSTR", timeout=None,
                 idn="KEITHLEY INSTRUMENTS INC.,MODEL 6517B,12345,A13",
                 outp_reply="0", fail_shutdown=False, **kwargs):
        self.address = address
        self.timeout = timeout
        self.id = idn
        self.adapter = _FakeAdapter()
        self.writes = []
        self.queries = []
        self.calls = []
        self.voltage_history = []
        self._sv = 0.0
        self.current = 1.0e-11
        self.resistance = 1.0e9
        self.resistance_nplc = None
        self.current_nplc = None
        self.outp_reply = outp_reply
        self.fail_shutdown = fail_shutdown
        self.source_enabled = False

    @property
    def source_voltage(self):
        return self._sv

    @source_voltage.setter
    def source_voltage(self, val):
        self._sv = float(val)
        self.voltage_history.append(float(val))
        self.calls.append(("source_voltage", float(val)))

    def reset(self):
        self.calls.append(("reset",))

    def measure_current(self, **_kw):
        self.calls.append(("measure_current",))

    def measure_resistance(self):
        self.calls.append(("measure_resistance",))

    def write(self, cmd):
        self.writes.append(cmd)
        self.calls.append(("write", cmd))
        if cmd in (":OUTP OFF", "OUTPUT OFF"):
            self.source_enabled = False

    def ask(self, cmd):
        self.queries.append(cmd)
        if cmd == ":OUTP?":
            return "1" if self.source_enabled else self.outp_reply
        return "0"

    def enable_source(self):
        self.source_enabled = True
        self.calls.append(("enable_source", self._sv))

    def disable_source(self):
        self.source_enabled = False
        self.calls.append(("disable_source", self._sv))

    def shutdown(self):
        self.calls.append(("shutdown",))
        if self.fail_shutdown:
            raise RuntimeError("simulated shutdown error")
        self.source_enabled = False
        self._sv = 0.0


class _FakeLS350:
    def __init__(self, idn="LSCI,MODEL350,12345,1.0", temps=(300.0, 356.0),
                 range_readback=None, fail_htrst=False):
        self.idn = idn
        self.temps = list(temps)
        self.writes = []
        self.queries = []
        self.range_val = 0
        self.range_readback = range_readback
        self.fail_htrst = fail_htrst
        self.closed = False
        self.timeout = 10000

    def write(self, cmd):
        self.writes.append(cmd)
        if cmd.startswith("RANGE 1,"):
            self.range_val = int(cmd.split(",")[1].strip())

    def query(self, cmd):
        self.queries.append(cmd)
        if cmd == "*IDN?":
            return self.idn
        if cmd.startswith("KRDG?"):
            return str(self.temps.pop(0) if len(self.temps) > 1 else self.temps[0])
        if cmd.startswith("RDGST?"):
            return "0"
        if cmd.startswith("HTRST?"):
            if self.fail_htrst:
                raise RuntimeError("HTRST? timeout")
            return "0"
        if cmd.startswith("HTR?"):
            return "5.0"
        if cmd.startswith("RANGE?"):
            return str(self.range_readback if self.range_readback is not None else self.range_val)
        return "0"

    def close(self):
        self.closed = True


class _Entry:
    def __init__(self, val):
        self._v = str(val)

    def get(self, *a):
        return self._v


# ===========================================================================
# H3-01: Pyroelectric_K6517B_Working_Instrument_Control.py
# ===========================================================================

def test_h3_01_pyro_working_ls350_scpi_idn_overflow_and_shutdown(monkeypatch, tmp_path):
    mod = _load(
        "pica/keithley/k6517b/Pyroelectricity/Instrument_Control/"
        "Pyroelectric_K6517B_Working_Instrument_Control.py"
    )
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    csv_path = tmp_path / "pyro_out.csv"

    fake_root = MagicMock()
    monkeypatch.setattr(mod.tk, "Tk", lambda: fake_root)
    monkeypatch.setattr(mod.filedialog, "asksaveasfilename", lambda **k: str(csv_path))

    ls = _FakeLS350(temps=[300.0, 355.5])
    fake_k = _FakeK6517B()
    fake_k.current = 9.9e37  # overflow -> must become NaN

    fake_rm = types.SimpleNamespace(
        list_resources=lambda: ("GPIB1::12::INSTR", "GPIB1::27::INSTR"),
        open_resource=lambda addr: ls,
    )
    monkeypatch.setattr(mod.pyvisa, "ResourceManager", lambda: fake_rm)
    monkeypatch.setattr(mod, "Keithley6517B", lambda addr, **kw: fake_k)

    mod.main()

    # No destructive *RST, no LS340-only CLIMIT, no bare RANGE 0 / RANGE 1
    assert not any("*RST" in w for w in ls.writes), ls.writes
    assert not any("CLIMIT" in w for w in ls.writes), ls.writes
    assert "RANGE 0" not in ls.writes and "RANGE 1" not in ls.writes
    # Verified LS350 ramp order: SETP 1,<T_now> before RAMP 1,1,... before RANGE 1,<n>
    i_pin = ls.writes.index("SETP 1,300.000")
    i_ramp = next(i for i, w in enumerate(ls.writes) if w.startswith("RAMP 1,1,"))
    i_setp = next(i for i, w in enumerate(ls.writes) if i > i_ramp and w.startswith("SETP 1,"))
    i_rng = next(i for i, w in enumerate(ls.writes) if i > i_setp and w.startswith("RANGE 1,"))
    assert i_pin < i_ramp < i_setp < i_rng, ls.writes
    # Shutdown sent RANGE 1,0 + RAMP 1,0,0 + verified RANGE? 1 + closed
    assert ls.writes[-2:] == ["RANGE 1,0", "RAMP 1,0,0"]
    assert "RANGE? 1" in ls.queries and ls.closed is True
    # Keithley HV off + ZCH ON + adapter closed
    assert ":SOUR:VOLT:LEV 0" in fake_k.writes
    assert ":OUTP OFF" in fake_k.writes
    assert ":SYST:ZCH ON" in fake_k.writes
    assert fake_k.adapter.closed is True
    # Overflow mapped to nan in CSV
    body = csv_path.read_text(encoding="utf-8").splitlines()
    assert len(body) == 2 and "nan" in body[1].lower()
    fake_root.destroy.assert_called_once()


def test_h3_01_pyro_working_rejects_wrong_ls350_idn(monkeypatch, tmp_path):
    mod = _load(
        "pica/keithley/k6517b/Pyroelectricity/Instrument_Control/"
        "Pyroelectric_K6517B_Working_Instrument_Control.py"
    )
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    monkeypatch.setattr(mod.tk, "Tk", lambda: MagicMock())
    monkeypatch.setattr(mod.filedialog, "asksaveasfilename", lambda **k: str(tmp_path / "x.csv"))

    ls_wrong = _FakeLS350(idn="LSCI,MODEL340,1,1")
    fake_rm = types.SimpleNamespace(
        list_resources=lambda: ("GPIB1::12::INSTR",),
        open_resource=lambda addr: ls_wrong,
    )
    monkeypatch.setattr(mod.pyvisa, "ResourceManager", lambda: fake_rm)

    mod.main()
    assert not any(w.startswith("OUTMODE") or w.startswith("SETP") for w in ls_wrong.writes)
    assert ls_wrong.closed is True


# ===========================================================================
# H3-02: IV_K6517B_GUI.py & Poling_K6517B_Instrument_Control.py HV ramp
# ===========================================================================

def test_h3_02_iv_gui_stepped_hv_ramp_stop_fallback_readback_and_adapter_close(monkeypatch):
    mod = _load("pica/keithley/k6517b/High_Resistance/IV_K6517B_GUI.py")
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    monkeypatch.setattr(mod, "PYMEASURE_AVAILABLE", True)

    fake_k = _FakeK6517B()
    monkeypatch.setattr(mod, "Keithley6517B", lambda addr, **kw: fake_k)

    be = mod.Keithley6517B_Backend()
    be.initialize_instruments({"keithley_visa": "GPIB1::27::INSTR", "max_abs_voltage": 500.0},
                              log=lambda m: None)
    # Ramp 0 -> 500 V in <= 10 V steps
    assert be.set_voltage(500.0, dwell_s=0.0) is True
    up = list(fake_k.voltage_history)
    assert up[0] == 0.0 and up[-1] == 500.0 and len(up) >= 50
    for a, b in zip(up, up[1:]):
        assert abs(b - a) <= 10.0 + 1e-9

    # Interrupt mid-ramp with stop_event
    stop_ev = threading.Event()
    stop_ev.set()
    assert be.measure_at_voltage(-500.0, 0.0, stop_event=stop_ev) is None
    assert fake_k.source_voltage == 500.0

    # Shutdown ramps down to 0 V in <= 10 V steps, sends :SYST:ZCH ON, closes adapter
    pre = len(fake_k.voltage_history)
    be.close_instruments(log=lambda m: None)
    down = fake_k.voltage_history[pre:]
    assert down and down[-1] == 0.0
    prev = 500.0
    for v in down:
        assert abs(v - prev) <= 10.0 + 1e-9
        prev = v
    assert ":SYST:ZCH ON" in fake_k.writes
    assert ":OUTP?" in fake_k.queries
    assert fake_k.adapter.closed is True
    assert be.last_shutdown_confirmed is True

    # Stuck :OUTP? == "1" marks shutdown unconfirmed
    fake_k2 = _FakeK6517B(outp_reply="1")
    monkeypatch.setattr(mod, "Keithley6517B", lambda addr, **kw: fake_k2)
    be2 = mod.Keithley6517B_Backend()
    be2.initialize_instruments({"keithley_visa": "GPIB1::27::INSTR", "max_abs_voltage": 50.0},
                               log=lambda m: None)
    be2.close_instruments(log=lambda m: None)
    assert be2.last_shutdown_confirmed is False

    # Wrong *IDN? rejected before *RST
    fake_bad = _FakeK6517B(idn="LSCI,MODEL350,1,1")
    monkeypatch.setattr(mod, "Keithley6517B", lambda addr, **kw: fake_bad)
    be3 = mod.Keithley6517B_Backend()
    with pytest.raises(ConnectionError, match="not a Keithley 6517B"):
        be3.initialize_instruments({"keithley_visa": "GPIB1::12::INSTR", "max_abs_voltage": 50.0},
                                   log=lambda m: None)
    assert ("reset",) not in fake_bad.calls
    assert fake_bad.adapter.closed is True


def test_h3_02_poling_cli_stepped_hv_ramp_idn_and_fallback(monkeypatch):
    mod = _load(
        "pica/keithley/k6517b/Pyroelectricity/Instrument_Control/"
        "Poling_K6517B_Instrument_Control.py"
    )
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)

    fake_k = _FakeK6517B()
    monkeypatch.setattr(mod, "Keithley6517B", lambda addr, **kw: fake_k)
    mod.main(poling_voltage=100.0, duration_s=1)

    assert ("enable_source", 0.0) in fake_k.calls
    vh = fake_k.voltage_history
    assert vh[0] == 0.0 and max(vh) == 100.0 and vh[-1] == 0.0
    for a, b in zip(vh, vh[1:]):
        assert abs(b - a) <= 10.0 + 1e-9
    assert ":SYST:ZCH ON" in fake_k.writes
    assert ":OUTP?" in fake_k.queries
    assert fake_k.adapter.closed is True

    # Shutdown failure triggers raw fallback + adapter.close()
    fake_k2 = _FakeK6517B(fail_shutdown=True)
    monkeypatch.setattr(mod, "Keithley6517B", lambda addr, **kw: fake_k2)
    mod.main(poling_voltage=50.0, duration_s=0)
    assert ":SOUR:VOLT:LEV 0" in fake_k2.writes
    assert ":OUTP OFF" in fake_k2.writes
    assert ":SYST:ZCH ON" in fake_k2.writes
    assert fake_k2.adapter.closed is True

    # Wrong *IDN? never enables HV
    fake_bad = _FakeK6517B(idn="LSCI,MODEL350,1,1")
    monkeypatch.setattr(mod, "Keithley6517B", lambda addr, **kw: fake_bad)
    mod.main(poling_voltage=100.0, duration_s=0)
    assert not any(c[0] == "enable_source" for c in fake_bad.calls)
    assert fake_bad.adapter.closed is True


# ===========================================================================
# H3-03 / H3-08 / H3-14 / H3-21 / H3-25: IV_K6517B_L350_T_Control CLI
# ===========================================================================

def test_h3_03_08_14_21_25_iv_l350_cli_fixes(monkeypatch, tmp_path):
    mod = _load(
        "pica/keithley/k6517b/High_Resistance/Instrument_Control/"
        "IV_K6517B_L350_T_Control_Instrument_Control.py"
    )
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)

    # H3-08: reset_and_clear never sends *RST
    ls_sess = _FakeLS350()
    ls = object.__new__(mod.Lakeshore350)
    ls.instrument = ls_sess
    ls.reset_and_clear()
    assert "*RST" not in ls_sess.writes
    assert "*CLS" in ls_sess.writes and "RANGE 1,0" in ls_sess.writes

    # H3-14 & H3-21: stabilize_temperature writes SETP before RANGE and polls HTRST?
    ls_sess2 = _FakeLS350(temps=[295.0, 300.0])
    ls2 = object.__new__(mod.Lakeshore350)
    ls2.instrument = ls_sess2
    mod.stabilize_temperature(ls2, 300.0, safety_cutoff=350.0)
    i_setp = ls_sess2.writes.index("SETP 1,300.0")
    i_rng = ls_sess2.writes.index("RANGE 1,4")
    assert i_setp < i_rng, ls_sess2.writes
    assert "HTRST? 1" in ls_sess2.queries

    # H3-03 & H3-25: main() forwards safety_cutoff to stabilize_temperature & destroys tk root
    received = {}
    fake_root = MagicMock()
    monkeypatch.setattr(mod.tk, "Tk", lambda: fake_root)
    monkeypatch.setattr(mod.filedialog, "asksaveasfilename", lambda **k: str(tmp_path / "rt.csv"))
    monkeypatch.setattr(mod, "get_user_parameters", lambda: (300.0, 310.0, 2.0, 325.0, 10.0, 0.0))

    class _LSStub:
        def __init__(self, addr):
            pass
        def reset_and_clear(self):
            pass
        def setup_heater(self, *a):
            pass
        def start_ramp(self, *a, **k):
            pass
        def close(self):
            pass

    monkeypatch.setattr(mod, "Lakeshore350", _LSStub)
    monkeypatch.setattr(mod, "Keithley6517B", lambda addr, **kw: _FakeK6517B())
    monkeypatch.setattr(
        mod, "stabilize_temperature",
        lambda ls_obj, t, safety_cutoff=None: received.update(t=t, cutoff=safety_cutoff))
    monkeypatch.setattr(mod, "run_measurement_loop", lambda *a, **k: None)
    monkeypatch.setattr(mod.plt, "ion", lambda: None)
    monkeypatch.setattr(mod.plt, "ioff", lambda: None)
    monkeypatch.setattr(mod.plt, "show", lambda: None)

    mod.main()
    assert received == {"t": 300.0, "cutoff": 325.0}
    fake_root.destroy.assert_called_once()


# ===========================================================================
# H3-04: RT_K6517B_CCR_T_{Control,Sensing}_GUI.py k_sourcing race fix
# ===========================================================================

@pytest.mark.parametrize(
    "rel_path",
    [
        "pica/keithley/k6517b/High_Resistance/RT_K6517B_CCR_T_Control_GUI.py",
        "pica/keithley/k6517b/High_Resistance/RT_K6517B_CCR_T_Sensing_GUI.py",
    ],
)
def test_h3_04_ccr_k_sourcing_callback_runs_before_outp_on(rel_path):
    mod = _load(rel_path)
    events = []

    class _K:
        def write(self, cmd):
            events.append(("write", cmd))
        def query(self, cmd):
            return "1" if "OUTP" in cmd else '0,"No error"'

    mod.setup_keithley_6517b(
        _K(), 20.0, sleep_fn=lambda s: None,
        on_before_output=lambda: events.append(("mark_sourcing",)))

    i_mark = events.index(("mark_sourcing",))
    i_lev = events.index(("write", ":SOUR:VOLT:LEV 20"))
    i_on = events.index(("write", "OUTP ON"))
    assert i_mark < i_lev < i_on, events


# ===========================================================================
# N-B-NEW-01 & H3-06: RT_K6517B_CCR_T_Control_GUI.py heater-safety parity
# ===========================================================================

def test_nb_new_01_and_h3_06_ccr_k6517b_control_heater_safety_parity():
    src = (K6517B / "High_Resistance" / "RT_K6517B_CCR_T_Control_GUI.py").read_text(encoding="utf-8")
    # Latched HTRST? (never logs "heater fault cleared")
    assert "heater fault cleared" not in src
    assert "htr_fault = {1: 0, 2: 0}" in src
    # Tripped heater RANGE? == 0 detection & abort
    assert "out{n}_range0_expected_R{want}" in src
    assert "HEATER TRIPPED - RUN STOPPED" in src
    assert 'startswith(("COMPLETE", "SAFETY CUTOFF", "HEATER TRIPPED"))' in src
    # Cutoff evaluated BEFORE handover_decision() and checks math.isfinite(t0)
    assert "if not math.isfinite(t0):" in src
    i_cutoff = src.index("cutoff_hit = math.isfinite(t_after) and t_after >= cfg['cutoff']")
    i_handover = src.index("action = switch or handover_decision(")
    assert i_cutoff < i_handover


# ===========================================================================
# H3-05: *IDN? verification across K6517B & LS350 backends
# ===========================================================================

@pytest.mark.parametrize(
    "rel_path,cls_name",
    [
        ("pica/keithley/k6517b/High_Resistance/RT_K6517B_L350_T_Control_GUI.py", "Lakeshore350_Backend"),
        ("pica/keithley/k6517b/High_Resistance/RT_K6517B_L350_T_Sensing_GUI.py", "Lakeshore350_Backend"),
        ("pica/keithley/k6517b/High_Resistance/Instrument_Control/IV_K6517B_L350_T_Control_Instrument_Control.py", "Lakeshore350"),
    ],
)
def test_h3_05_ls350_backends_reject_wrong_idn(rel_path, cls_name, monkeypatch):
    mod = _load(rel_path)
    wrong_sess = _FakeLS350(idn="LSCI,MODEL340,1,1")
    fake_rm = types.SimpleNamespace(open_resource=lambda addr, **kw: wrong_sess)
    monkeypatch.setattr(mod.pyvisa, "ResourceManager", lambda: fake_rm)

    with pytest.raises((RuntimeError, ConnectionError), match="Model 350"):
        getattr(mod, cls_name)("GPIB1::19::INSTR")
    assert wrong_sess.writes == []
    assert wrong_sess.closed is True


@pytest.mark.parametrize(
    "rel_path",
    [
        "pica/keithley/k6517b/Pyroelectricity/Pyroelectric_K6517B_L350_GUI.py",
        "pica/keithley/k6517b/Pyroelectricity/Pyroelectric_K6517B_L340_GUI.py",
    ],
)
def test_h3_05_pyro_rejects_wrong_keithley_idn(rel_path, monkeypatch):
    mod = _load(rel_path)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    model = "MODEL340" if "L340" in rel_path else "MODEL350"
    ls_sess = _FakeLS350(idn=f"LSCI,{model},1,1")
    # For L340 prepare_loop queries CSET?, CMODE?, CLIMIT?
    orig_q = ls_sess.query
    def _q(cmd):
        if cmd.startswith("CSET?"):
            return "A,1,1,1"
        if cmd.startswith("CMODE?"):
            return "1"
        if cmd.startswith("CLIMIT?"):
            return "400.0,10.0,10.0,3,5"
        return orig_q(cmd)
    ls_sess.query = _q

    wrong_k = _FakeK6517B(idn="KEITHLEY INSTRUMENTS INC.,MODEL 2400,1,1")
    monkeypatch.setattr(mod, "Keithley6517B", lambda addr, **kw: wrong_k)

    be = mod.PyroelectricBackend()
    be.rm = types.SimpleNamespace(open_resource=lambda addr: ls_sess)
    with pytest.raises(ConnectionError, match="not a Keithley 6517B"):
        be.initialize_instruments({
            "lakeshore_visa": "GPIB0::12::INSTR",
            "keithley_visa": "GPIB0::24::INSTR",
            "input": "A",
            "start_temp": 300.0, "end_temp": 350.0, "rate": 5.0, "safety_cutoff": 380.0,
        })
    assert wrong_k.adapter.closed is True
    assert ls_sess.closed is True


# ===========================================================================
# H3-09 & H3-23: Pyroelectric_K6517B_L350_GUI.py
# ===========================================================================

def test_h3_09_and_h3_23_pyro_l350_htrst_error_and_range_verify(monkeypatch):
    mod = _load("pica/keithley/k6517b/Pyroelectricity/Pyroelectric_K6517B_L350_GUI.py")
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)

    be = mod.PyroelectricBackend()
    ls = _FakeLS350(fail_htrst=True, range_readback=5)
    be.lakeshore = ls
    be.keithley = _FakeK6517B()

    t, cur = be.get_measurement()
    assert math.isfinite(t)
    rd, (htr_code, htr_text) = be.get_last_status()
    assert htr_code == -1 and "HTRST? 1" in htr_text

    # RANGE? 1 stays 5 even after RANGE 1,0 -> close_instruments reports error!
    errs = be.close_instruments()
    assert any("RANGE? 1" in e for e in errs), errs


# ===========================================================================
# H3-11: math.isfinite() validation in IV GUI & CCR GUIs
# ===========================================================================

def test_h3_11_iv_gui_rejects_nan_and_inf():
    mod = _load("pica/keithley/k6517b/High_Resistance/IV_K6517B_GUI.py")

    with pytest.raises(ValueError, match="non-finite"):
        mod.check_sweep_limits([0.0, float("nan")], 1000.0, "V")
    with pytest.raises(ValueError, match="non-finite"):
        mod.check_sweep_limits([0.0, float("inf")], 1000.0, "V")
    with pytest.raises(ValueError, match="finite"):
        mod.build_sweep_points(mod.SWEEP_LINEAR, start_val=0.0, stop_val=float("nan"), num_points=5)
    with pytest.raises(ValueError, match="finite"):
        mod.build_sweep_points(mod.SWEEP_ZERO_TO_MAX, max_val=float("inf"), step_val=10.0)


@pytest.mark.parametrize(
    "rel_path,cls_name,bad_field",
    [
        ("pica/keithley/k6517b/High_Resistance/RT_K6517B_CCR_T_Control_GUI.py",
         "K6517BCCRTControlGUI", "Read Delay (s)"),
        ("pica/keithley/k6517b/High_Resistance/RT_K6517B_CCR_T_Control_GUI.py",
         "K6517BCCRTControlGUI", "Safety Cutoff (K)"),
        ("pica/keithley/k6517b/High_Resistance/RT_K6517B_CCR_T_Sensing_GUI.py",
         "K6517BCCRSensingGUI", "Read Delay (s)"),
        ("pica/keithley/k6517b/High_Resistance/RT_K6517B_CCR_T_Sensing_GUI.py",
         "K6517BCCRSensingGUI", "Stop at T (K, opt)"),
    ],
)
def test_h3_11_ccr_guis_reject_nan_params(rel_path, cls_name, bad_field, monkeypatch):
    mod = _load(rel_path)
    shown = []
    monkeypatch.setattr(mod.messagebox, "showerror", lambda *a, **k: shown.append(a))

    gui = object.__new__(getattr(mod, cls_name))
    gui.is_running = False
    gui.logs = []
    gui.log = gui.logs.append
    gui._passive_word = lambda form="title": "Cooling"
    entries = {
        "Sample Name": _Entry("S1"),
        "Source Voltage (V)": _Entry("10"),
        "Target Temp (K)": _Entry("300"),
        "Ramp Rate (K/min)": _Entry("2"),
        "Tolerance (K)": _Entry("0.5"),
        "Dwell at Target (s)": _Entry("10"),
        "Safety Cutoff (K)": _Entry("350"),
        "Read Delay (s)": _Entry("1.0"),
        "dT/dt Window (s)": _Entry("30"),
        "Stop at T (K, opt)": _Entry(""),
    }
    entries[bad_field] = _Entry("nan")
    gui.entries = entries
    gui.rate_table_entry = _Entry("")
    gui.rate_cap_var = MagicMock(get=lambda: False)
    gui.htr_edit_var = MagicMock(get=lambda: False)
    gui.htr_cur_var = MagicMock(get=lambda: "1 A")
    gui.htr_user_entry = _Entry("1.0")
    gui.htr_rated_entry = _Entry("")

    gui.start_measurement()
    assert gui.is_running is False
    assert shown and "finite" in str(shown[0]).lower(), shown


# ===========================================================================
# H3-12: Current_K6517B_Simple_Instrument_Control.py
# ===========================================================================

def test_h3_12_current_simple_cli_finally_shutdown_and_overflow(monkeypatch, tmp_path):
    mod = _load(
        "pica/keithley/k6517b/Pyroelectricity/Instrument_Control/"
        "Current_K6517B_Simple_Instrument_Control.py"
    )
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)

    class _FailAfterOne(_FakeK6517B):
        def __init__(self):
            super().__init__()
            self._n = 0

        @property
        def current(self):
            self._n += 1
            if self._n == 1:
                return 9.9e37  # overflow -> NaN
            raise RuntimeError("GPIB cable pulled")

        @current.setter
        def current(self, v):
            pass

    fk = _FailAfterOne()
    monkeypatch.setattr(mod, "Keithley6517B", lambda addr, **kw: fk)
    out_file = tmp_path / "curr.dat"

    mod.main(output_path=str(out_file))

    assert ":SOUR:VOLT:LEV 0" in fk.writes
    assert ":OUTP OFF" in fk.writes
    assert ":SYST:ZCH ON" in fk.writes
    assert ("shutdown",) in fk.calls
    assert fk.adapter.closed is True
    assert out_file.exists()


# ===========================================================================
# H3-13: PyroDataVisualization_Simple_Instrument_Control.py
# ===========================================================================

def test_h3_13_pyro_viz_comment_hash_cancel_and_no_deiconify(monkeypatch):
    mod = _load(
        "pica/keithley/k6517b/Pyroelectricity/Instrument_Control/"
        "PyroDataVisualization_Simple_Instrument_Control.py"
    )
    src = (
        K6517B / "Pyroelectricity" / "Instrument_Control"
        / "PyroDataVisualization_Simple_Instrument_Control.py"
    ).read_text(encoding="utf-8")
    assert "comment='#'" in src or 'comment="#"' in src
    assert "deiconify" not in src

    # Cancel dialog -> returns cleanly without opening matplotlib
    monkeypatch.setattr(mod, "select_file", lambda: "")
    show_called = []
    monkeypatch.setattr(mod.plt, "show", lambda: show_called.append(True))
    mod.main()
    assert show_called == []


# ===========================================================================
# H3-08 / H3-14 / H3-15 / H3-16 / H3-18 / H3-19 / H3-20 / H3-21 / H3-24
# ===========================================================================

def test_h3_08_15_20_21_rt_l350_control_fixes(monkeypatch, tmp_path):
    mod = _load("pica/keithley/k6517b/High_Resistance/RT_K6517B_L350_T_Control_GUI.py")
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)

    # H3-08: reset_and_clear never sends *RST
    ls_sess = _FakeLS350()
    ls = object.__new__(mod.Lakeshore350_Backend)
    ls.instrument = ls_sess
    ls.reset_and_clear()
    assert "*RST" not in ls_sess.writes
    assert "RANGE 1,0" in ls_sess.writes

    # H3-15: no messagebox in run-end / stop handlers
    for fn_name in ("_handle_cutoff_event", "_handle_complete_event",
                    "_handle_runtime_error", "stop_measurement"):
        assert "messagebox." not in inspect.getsource(getattr(mod.Integrated_RT_GUI, fn_name))

    # H3-20: negative ramp rate rejected at start_measurement
    shown = []
    monkeypatch.setattr(mod.messagebox, "showerror", lambda *a, **k: shown.append(a))
    gui = object.__new__(mod.Integrated_RT_GUI)
    gui.logs = []
    gui.log = gui.logs.append
    gui.is_running = False
    gui.is_stabilizing = False
    gui.file_location_path = str(tmp_path)
    gui.start_button = MagicMock()
    gui.stop_button = MagicMock()
    gui.backend = MagicMock()
    gui.entries = {
        "Sample Name": _Entry("S1"),
        "Start Temp": _Entry("300"),
        "End Temp": _Entry("310"),
        "Rate": _Entry("-2"),
        "Cutoff": _Entry("320"),
        "Source Voltage": _Entry("10"),
        "Delay": _Entry("0.5"),
    }
    gui.lakeshore_cb = _Entry("GPIB1::12::INSTR")
    gui.keithley_cb = _Entry("GPIB1::27::INSTR")
    gui.start_measurement()
    assert shown and "positive" in str(shown[0]).lower()
    gui.backend.initialize_instruments.assert_not_called()

    # H3-14: stabilization writes SETP before RANGE
    src = inspect.getsource(mod.Integrated_RT_GUI._measurement_worker)
    i_setp = src.index("set_setpoint(")
    i_rng = src.index("set_heater_range(1, 'high')")
    assert i_setp < i_rng


def test_h3_15_16_21_rt_l350_sensing_passive_opt_in_and_no_modals(monkeypatch):
    mod = _load("pica/keithley/k6517b/High_Resistance/RT_K6517B_L350_T_Sensing_GUI.py")
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)

    # H3-16: default heater_off=False MUST NOT send RANGE 1,0
    ls_sess = _FakeLS350()
    fake_rm = types.SimpleNamespace(open_resource=lambda addr, **kw: ls_sess)
    monkeypatch.setattr(mod.pyvisa, "ResourceManager", lambda: fake_rm)
    fake_k = _FakeK6517B()
    monkeypatch.setattr(mod, "Keithley6517B", lambda addr, **kw: fake_k)

    be = mod.Combined_Backend()
    be.initialize_instruments({
        "lakeshore_visa": "GPIB1::12::INSTR",
        "keithley_visa": "GPIB1::27::INSTR",
        "source_voltage": 10.0,
        "delay": 0.0,
    })
    assert "RANGE 1,0" not in ls_sess.writes
    be.close_instruments()

    # H3-15: no messagebox in stop_measurement or _process_data_queue
    for fn_name in ("stop_measurement", "_process_data_queue"):
        assert "messagebox." not in inspect.getsource(getattr(mod.Integrated_RT_GUI, fn_name))


def test_h3_14_18_rt_l340_control_setp_before_range_and_temp_now_validation():
    mod = _load("pica/keithley/k6517b/High_Resistance/RT_K6517B_L340_T_Control_GUI.py")
    src = inspect.getsource(mod.Integrated_RT_GUI._measurement_worker)
    assert src.index("ls.set_setpoint(params['start_temp'])") < src.index("ls.set_heater_range('high')")

    # Invalid temp_now at ramp handoff must raise RuntimeError (queued to GUI) and NOT call start_ramp
    gui = object.__new__(mod.Integrated_RT_GUI)
    gui.is_stabilizing = False
    gui.is_running = True
    gui.last_htr_error = 0
    gui.data_queue = queue.Queue()
    gui.stop_event = threading.Event()
    ramp_calls = []

    class _BadTempLS:
        control_input = "A"
        def get_temperature(self):
            return float("nan")
        def get_reading_status(self):
            return 1
        def set_setpoint(self, sp):
            pass
        def set_heater_range(self, r):
            pass
        def start_ramp(self, *a):
            ramp_calls.append(a)

    be = mod.Combined_Backend()
    be.lakeshore = _BadTempLS()
    be.params = {"start_temp": 300.0, "end_temp": 350.0, "rate": 5.0, "cutoff": 380.0, "delay": 0.0}
    gui.backend = be

    gui._measurement_worker(gui.data_queue)
    assert ramp_calls == []
    items = []
    while not gui.data_queue.empty():
        items.append(gui.data_queue.get_nowait())
    assert any(isinstance(x, RuntimeError) and "invalid temperature" in str(x) for x in items)


def test_h3_19_cc34_backend_has_rlock_and_zch_readback(monkeypatch):
    mod = _load("pica/keithley/k6517b/High_Resistance/RT_K6517B_CC34_T_Sensing_GUI.py")
    be = mod.Combined_Backend()
    assert isinstance(be._lock, type(threading.RLock()))

    fk = _FakeK6517B(outp_reply="1")
    be.keithley = fk
    errs = be.close_instruments()
    assert ":SYST:ZCH ON" in fk.writes
    assert ":OUTP?" in fk.queries
    assert any(":OUTP?" in e for e in errs)


def test_h3_24_on_closing_warns_when_shutdown_unconfirmed(monkeypatch):
    for rel_path, cls_name, flag in (
        ("pica/keithley/k6517b/Pyroelectricity/Pyroelectric_K6517B_L350_GUI.py",
         "PyroelectricAppGUI", "_last_heater_off_confirmed"),
        ("pica/keithley/k6517b/Pyroelectricity/Pyroelectric_K6517B_L340_GUI.py",
         "PyroelectricAppGUI", "_last_heater_off_confirmed"),
        ("pica/keithley/k6517b/High_Resistance/RT_K6517B_L350_T_Control_GUI.py",
         "Integrated_RT_GUI", "_last_shutdown_confirmed"),
        ("pica/keithley/k6517b/High_Resistance/RT_K6517B_L340_T_Control_GUI.py",
         "Integrated_RT_GUI", "_last_shutdown_confirmed"),
    ):
        mod = _load(rel_path)
        errs = []
        monkeypatch.setattr(mod.messagebox, "askyesno", lambda *a, **k: True)
        monkeypatch.setattr(mod.messagebox, "showerror", lambda *a, **k: errs.append(a))

        gui = object.__new__(getattr(mod, cls_name))
        gui.root = MagicMock()
        gui.is_running = True
        gui.is_stabilizing = False
        gui.stop_measurement = lambda *a, **k: setattr(gui, flag, False)

        gui._on_closing()
        assert errs, f"{rel_path}: _on_closing did not warn when shutdown was unconfirmed!"
        gui.root.destroy.assert_called_once()


# ===========================================================================
# OPUS 5.6 RE-AUDIT REGRESSIONS (Items 1-8)
# ===========================================================================

@pytest.mark.parametrize(
    "kind",
    ["poling", "iv_simple", "iv_l350"],
)
def test_opus_blocker1_second_ctrl_c_during_ramp_down_still_kills_hv(kind, monkeypatch, tmp_path):
    """Second KeyboardInterrupt mid-ramp-down at ~950 V MUST still execute raw
    :SOUR:VOLT:LEV 0 -> :OUTP OFF -> :SYST:ZCH ON -> :OUTP? -> adapter.close()."""

    class _InterruptOnRampDownK(_FakeK6517B):
        def __init__(self):
            super().__init__()
            self._saw_peak = False
            self._interrupted = False

        @property
        def source_voltage(self):
            return self._sv

        @source_voltage.setter
        def source_voltage(self, val):
            val = float(val)
            if abs(val) >= 900.0:
                self._saw_peak = True
            elif self._saw_peak and not self._interrupted:
                self._interrupted = True
                raise KeyboardInterrupt("second Ctrl+C mid-ramp-down!")
            self._sv = val
            self.voltage_history.append(val)
            self.calls.append(("source_voltage", val))

    fk = _InterruptOnRampDownK()

    if kind == "poling":
        mod = _load(
            "pica/keithley/k6517b/Pyroelectricity/Instrument_Control/"
            "Poling_K6517B_Instrument_Control.py"
        )
        monkeypatch.setattr(mod.time, "sleep", lambda s: None)
        monkeypatch.setattr(mod, "Keithley6517B", lambda addr, **kw: fk)
        mod.main(poling_voltage=950.0, duration_s=0)
    elif kind == "iv_simple":
        mod = _load(
            "pica/keithley/k6517b/High_Resistance/Instrument_Control/"
            "IV_K6517B_Simple_Instrument_Control.py"
        )
        monkeypatch.setattr(mod.time, "sleep", lambda s: None)
        monkeypatch.setattr(
            mod, "get_sweep_parameters",
            lambda: (0.0, 950.0, 2, 0.0, str(tmp_path / "iv.csv")))
        monkeypatch.setattr(mod, "Keithley6517B", lambda addr, **kw: fk)
        monkeypatch.setattr(mod, "plot_results", lambda data: None)
        mod.main()
    else:
        mod = _load(
            "pica/keithley/k6517b/High_Resistance/Instrument_Control/"
            "IV_K6517B_L350_T_Control_Instrument_Control.py"
        )
        monkeypatch.setattr(mod.time, "sleep", lambda s: None)
        monkeypatch.setattr(mod.tk, "Tk", lambda: MagicMock())
        monkeypatch.setattr(mod.filedialog, "asksaveasfilename", lambda **k: str(tmp_path / "rt.csv"))
        monkeypatch.setattr(mod, "get_user_parameters", lambda: (300.0, 310.0, 2.0, 320.0, 950.0, 0.0))

        class _LS:
            def __init__(self, addr):
                pass
            def reset_and_clear(self):
                pass
            def setup_heater(self, *a):
                pass
            def start_ramp(self, *a, **k):
                pass
            def close(self):
                pass

        monkeypatch.setattr(mod, "Lakeshore350", _LS)
        monkeypatch.setattr(mod, "Keithley6517B", lambda addr, **kw: fk)
        monkeypatch.setattr(mod, "stabilize_temperature", lambda ls, t, safety_cutoff=None: None)
        monkeypatch.setattr(mod, "run_measurement_loop", lambda *a, **k: None)
        monkeypatch.setattr(mod.plt, "ion", lambda: None)
        monkeypatch.setattr(mod.plt, "ioff", lambda: None)
        monkeypatch.setattr(mod.plt, "show", lambda: None)
        mod.main()

    assert fk._interrupted is True, "Test did not trigger KeyboardInterrupt mid-ramp-down!"
    assert ":SOUR:VOLT:LEV 0" in fk.writes
    assert ":OUTP OFF" in fk.writes
    assert ":SYST:ZCH ON" in fk.writes
    assert ":OUTP?" in fk.queries
    assert fk.adapter.closed is True


def test_opus_blocker1_cli_l350_ctrl_c_during_lakeshore_close_still_kills_hv(monkeypatch, tmp_path):
    """KeyboardInterrupt inside lakeshore.close() MUST NOT skip Keithley HV shutdown."""
    mod = _load(
        "pica/keithley/k6517b/High_Resistance/Instrument_Control/"
        "IV_K6517B_L350_T_Control_Instrument_Control.py"
    )
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    monkeypatch.setattr(mod.tk, "Tk", lambda: MagicMock())
    monkeypatch.setattr(mod.filedialog, "asksaveasfilename", lambda **k: str(tmp_path / "rt.csv"))
    monkeypatch.setattr(mod, "get_user_parameters", lambda: (300.0, 310.0, 2.0, 320.0, 200.0, 0.0))

    class _InterruptingLS:
        def __init__(self, addr):
            pass
        def reset_and_clear(self):
            pass
        def setup_heater(self, *a):
            pass
        def start_ramp(self, *a, **k):
            pass
        def close(self):
            raise KeyboardInterrupt("Ctrl+C during lakeshore.close()!")

    fk = _FakeK6517B()
    monkeypatch.setattr(mod, "Lakeshore350", _InterruptingLS)
    monkeypatch.setattr(mod, "Keithley6517B", lambda addr, **kw: fk)
    monkeypatch.setattr(mod, "stabilize_temperature", lambda ls, t, safety_cutoff=None: None)
    monkeypatch.setattr(mod, "run_measurement_loop", lambda *a, **k: None)
    monkeypatch.setattr(mod.plt, "ion", lambda: None)
    monkeypatch.setattr(mod.plt, "ioff", lambda: None)
    monkeypatch.setattr(mod.plt, "show", lambda: None)

    mod.main()
    assert fk.voltage_history[-1] == 0.0
    assert ("shutdown",) in fk.calls
    assert ":SYST:ZCH ON" in fk.writes
    assert fk.adapter.closed is True


def test_opus_high2_iv_gui_unconfirmed_shutdown_shows_critical_banner_and_warns_on_close(monkeypatch):
    mod = _load("pica/keithley/k6517b/High_Resistance/IV_K6517B_GUI.py")
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    monkeypatch.setattr(mod, "PYMEASURE_AVAILABLE", True)

    fk = _FakeK6517B(outp_reply="1")
    monkeypatch.setattr(mod, "Keithley6517B", lambda addr, **kw: fk)
    be = mod.Keithley6517B_Backend()
    be.initialize_instruments({"keithley_visa": "GPIB1::27::INSTR", "max_abs_voltage": 50.0},
                              log=lambda m: None)
    be.close_instruments(log=lambda m: None)
    assert be.last_shutdown_confirmed is False

    gui = object.__new__(mod.HighResistanceIV_GUI)
    gui.root = MagicMock()
    gui.ax_iv = MagicMock()
    gui.canvas = MagicMock()
    gui.start_button = MagicMock()
    gui.stop_button = MagicMock()
    gui.backend = be
    gui.params = {"sample_name": "S1"}
    gui.data_filepath = None
    gui.data_storage = {"voltage_applied": [0.0, 10.0]}
    gui.is_running = True
    gui.logs = []
    gui.log = gui.logs.append
    gui.beeps = []
    gui._beep = lambda times=2: gui.beeps.append(times)

    gui._finish_run("finished")
    joined = "\n".join(gui.logs)
    assert "SWEEP COMPLETE" not in joined
    assert "Output is OFF." not in joined
    assert "HV OFF NOT CONFIRMED" in joined
    assert gui.beeps == [3]
    # Red critical title set
    assert gui.ax_iv.set_title.call_args.kwargs.get("color") == mod.HighResistanceIV_GUI.CLR_ACCENT_RED

    # Even AFTER run ended (is_running is False), _on_closing MUST still warn!
    warns = []
    monkeypatch.setattr(mod.messagebox, "showwarning", lambda *a, **k: warns.append(a))
    gui._on_closing()
    assert warns and "Not Confirmed" in warns[0][0]
    gui.root.destroy.assert_called_once()


def test_opus_high3_cc34_unconfirmed_hv_off_alerts_critical_and_warns_on_close(monkeypatch):
    mod = _load("pica/keithley/k6517b/High_Resistance/RT_K6517B_CC34_T_Sensing_GUI.py")
    gui = object.__new__(mod.Integrated_RT_GUI)
    gui.root = MagicMock()
    gui.canvas = MagicMock()
    gui.start_button = MagicMock()
    gui.stop_button = MagicMock()
    gui.is_running = False
    gui._stopping = True
    gui._close_after_stop = False
    gui._pending_rows = []
    gui.data_filepath = "x.dat"
    gui.logs = []
    gui.log = gui.logs.append
    gui.alerts = []
    gui._alert = lambda msg, beeps=1: gui.alerts.append((msg, beeps))
    gui._set_keep_awake = lambda on: None
    gui._process_data_queue = lambda: None
    gui._flush_pending_rows = lambda: None
    gui._refresh_plot = lambda: None

    class _FailCloseBe:
        def close_instruments(self):
            return ["Keithley 6517B :OUTP? did not confirm OFF"]

    gui.backend = _FailCloseBe()
    gui._finalize_stop(from_user=True)

    assert gui._last_shutdown_confirmed is False
    assert gui.alerts, "Expected CRITICAL _alert call!"
    assert "NOT CONFIRMED" in gui.alerts[0][0] and gui.alerts[0][1] == 3
    assert not any("instruments disconnected" in a[0] for a in gui.alerts)

    warns = []
    monkeypatch.setattr(mod.messagebox, "showwarning", lambda *a, **k: warns.append(a))
    gui._on_closing()
    assert warns and "Not Confirmed" in warns[0][0]
    gui.root.destroy.assert_called_once()


@pytest.mark.parametrize(
    "rel_path",
    [
        "pica/keithley/k6517b/High_Resistance/RT_K6517B_L340_T_Sensing_GUI.py",
        "pica/keithley/k6517b/High_Resistance/RT_K6517B_L350_T_Sensing_GUI.py",
    ],
)
def test_opus_high4_sensing_guis_preserve_hv_warning_title_on_comms_error(rel_path):
    mod = _load(rel_path)
    gui = object.__new__(mod.Integrated_RT_GUI)
    gui.root = MagicMock()
    gui.ax_main = MagicMock()
    gui.canvas = MagicMock()
    gui.is_running = True
    gui.data_queue = queue.Queue()
    gui.logs = []
    gui.log = gui.logs.append
    gui._beep = lambda: None

    def _fail_stop(from_user=True):
        gui.is_running = False
        gui._last_shutdown_confirmed = False
        gui.ax_main.set_title("CRITICAL: KEITHLEY HV OFF NOT CONFIRMED!", fontweight="bold")

    gui.stop_measurement = _fail_stop
    gui.data_queue.put(RuntimeError("GPIB lost"))
    gui._process_data_queue()

    last_title = gui.ax_main.set_title.call_args[0][0]
    assert "CRITICAL: KEITHLEY HV OFF NOT CONFIRMED" in last_title
    assert "ERROR: logging stopped" not in last_title


@pytest.mark.parametrize(
    "rel_path,cls_name",
    [
        ("pica/keithley/k6517b/High_Resistance/RT_K6517B_CCR_T_Control_GUI.py", "K6517BCCRTControlGUI"),
        ("pica/keithley/k6517b/High_Resistance/RT_K6517B_CCR_T_Sensing_GUI.py", "K6517BCCRSensingGUI"),
    ],
)
def test_opus_med5_ccr_shutdown_6517b_checks_outp_before_zch_and_surfaces_banner_and_close_dialog(
    rel_path, cls_name, monkeypatch
):
    mod = _load(rel_path)

    class _StuckOnK:
        def __init__(self):
            self.ops = []
            self.closed = False
        def write(self, cmd):
            self.ops.append(("write", cmd))
        def query(self, cmd):
            self.ops.append(("query", cmd))
            if cmd == ":OUTP?":
                return "1"
            return "0"
        def close(self):
            self.closed = True

    k = _StuckOnK()
    probs = mod.shutdown_6517b(k, 20.0, steps=2, sleep_fn=lambda s: None)
    assert any(":OUTP?" in p for p in probs), probs
    # :OUTP? MUST be queried BEFORE final :SYST:ZCH ON write
    i_outp_q = k.ops.index(("query", ":OUTP?"))
    i_zch_w = k.ops.index(("write", ":SYST:ZCH ON"))
    assert i_outp_q < i_zch_w and k.ops[-1] == ("write", ":SYST:ZCH ON")

    # Banner & close dialog surface K6517B problems even when _heater_problems is empty
    gui = object.__new__(getattr(mod, cls_name))
    gui.data_queue = queue.Queue()
    gui.data_queue.put(("done", None))
    for name in ("root", "lbl_heater_pill", "lbl_status", "log", "_beep",
                 "_redraw_plots", "_refresh_states"):
        setattr(gui, name, MagicMock())
    gui.is_running = True
    gui._closing_pending = False
    gui._terminal_status = None
    gui.worker_done = threading.Event()
    gui.worker_done.set()
    gui._heater_problems = []
    gui._keithley_problems = list(probs)
    gui._process_data_queue()

    shown = gui.lbl_status.config.call_args.kwargs["text"]
    assert "HV OFF NOT CONFIRMED" in shown and "K6517B" in shown

    warns = []
    monkeypatch.setattr(mod.messagebox, "showwarning", lambda *a, **k: warns.append(a))
    gui._on_closing()
    assert warns and "6517B" in str(warns[0])
    gui.root.destroy.assert_called_once()


def test_opus_med5_ccr_k6517b_control_live_worker_tripped_heater_latched_htrst_and_cutoff(
    monkeypatch, tmp_path
):
    """Run-based test of RT_K6517B_CCR_T_Control_GUI._run_worker covering:
      1. Tripped heater (RANGE? 1 drops to 0) + latched HTRST? fault + stuck :OUTP?
      2. Safety cutoff checked BEFORE handover_decision() / ls350.handover().
    """
    mod = _load("pica/keithley/k6517b/High_Resistance/RT_K6517B_CCR_T_Control_GUI.py")
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    monkeypatch.setattr(mod, "set_keep_awake", lambda on: None)
    if hasattr(mod, "LS_COMMAND_GAP_S"):
        monkeypatch.setattr(mod, "LS_COMMAND_GAP_S", 0.0)

    def _run_scenario(scenario):
        polls = {"n": 0, "fault_once": 1 if scenario == "trip" else 0}
        ls_writes = []

        class _FastEvent(threading.Event):
            def wait(self, timeout=None):
                return self.is_set()

        class _FakeLS350Visa:
            timeout = 5000
            def __init__(self):
                self.r1 = 0
                self.r2 = 0
                self.sp = {1: 200.0, 2: 3.0}
                self.outmode = {1: "1,1,0", 2: "1,1,0"}
                self.ramp2_started = False
            def write(self, cmd):
                ls_writes.append(cmd)
                if cmd.startswith("RANGE 1,"):
                    self.r1 = int(cmd.split(",")[1])
                elif cmd.startswith("RANGE 2,"):
                    self.r2 = int(cmd.split(",")[1])
                elif cmd.startswith("OUTMODE "):
                    parts = cmd.split(" ", 1)[1].split(",")
                    self.outmode[int(parts[0])] = ",".join(parts[1:])
                elif cmd.startswith("RAMP 2,1"):
                    self.ramp2_started = True
                elif cmd.startswith("SETP 1,"):
                    self.sp[1] = float(cmd.split(",")[1])
                elif cmd.startswith("SETP 2,"):
                    self.sp[2] = float(cmd.split(",")[1])
            def query(self, cmd):
                if cmd == "*IDN?":
                    return "LSCI,MODEL350,12345,1.7"
                if cmd.startswith("INTYPE?"):
                    return "3,1,0,0,1,1"  # field 6 = 1 (Kelvin)
                if cmd.startswith("OUTMODE? "):
                    return self.outmode.get(int(cmd.split()[1]), "1,1,0")
                if cmd.startswith("RDGST?"):
                    return "0"
                if cmd.startswith("HTRSET?"):
                    return "1,4,0,1"
                if cmd.startswith("PID?"):
                    return "50,20,0"
                if cmd.startswith("TLIMIT?"):
                    return "350.0"
                if cmd.startswith("KRDG?"):
                    if scenario == "cutoff":
                        return "356.0" if self.ramp2_started else "3.0"
                    return "200.0"
                if cmd.startswith("SETP? 1"):
                    return str(self.sp[1])
                if cmd.startswith("SETP? 2"):
                    return str(self.sp[2])
                if cmd.startswith("HTR?"):
                    return "25.0"
                if cmd == "RANGE? 1":
                    polls["n"] += 1
                    if scenario == "trip" and polls["n"] >= 6:
                        self.r1 = 0
                    return str(self.r1)
                if cmd == "RANGE? 2":
                    return str(self.r2)
                if cmd == "HTRST? 1":
                    if scenario == "trip" and polls["n"] >= 3 and polls["fault_once"]:
                        polls["fault_once"] = 0
                        return "1"  # clears on read like real LS350
                    return "0"
                if cmd.startswith("HTRST?"):
                    return "0"
                return "0"
            def clear(self):
                pass
            def close(self):
                pass

        class _FakeKVisa:
            timeout = 25000
            def __init__(self):
                self.writes = []
            def write(self, cmd):
                self.writes.append(cmd)
                if cmd.startswith("OUTP "):
                    self.on = cmd == "OUTP ON"
            def query(self, cmd):
                if cmd == "*IDN?":
                    return "KEITHLEY INSTRUMENTS INC.,MODEL 6517B,1,A13"
                if cmd == ":READ?":
                    return "+1.0E+09OHMS,+1secs,+1RDNG#"
                if cmd == ":SYST:ERR?":
                    return '0,"No error"'
                if cmd == ":OUTP?":
                    return "1" if self.on or scenario == "trip" else "0"
                return "0"
            def clear(self):
                pass
            def close(self):
                pass

        ls_inst = _FakeLS350Visa()
        k_inst = _FakeKVisa()

        class _FakeRM:
            def open_resource(self, addr, **kw):
                return ls_inst if "12" in addr else k_inst

        monkeypatch.setattr(mod.pyvisa, "ResourceManager", lambda: _FakeRM())

        gui = object.__new__(mod.K6517BCCRTControlGUI)
        gui.data_queue = queue.Queue()
        gui.cmd_queue = queue.Queue()
        gui.stop_event = _FastEvent()
        gui.worker_done = threading.Event()
        gui._heater_problems = []
        gui._keithley_problems = []

        zones = [
            (20.0, "Out 2 (50W)", (50, 20, 0, 0.0, 0), (50, 20, 0, 0.0, 5)),
            (350.0, "Out 1 (100W)", (50, 20, 0, 0.0, 5), (50, 20, 0, 0.0, 0)),
        ]
        if "Out 2 (50W)" not in mod.HEATER_OUTPUTS:
            out2_key = next(k for k, v in mod.HEATER_OUTPUTS.items() if v == (2,))
            out1_key = next(k for k, v in mod.HEATER_OUTPUTS.items() if v == (1,))
            zones = [
                (20.0, out2_key, (50, 20, 0, 0.0, 0), (50, 20, 0, 0.0, 5)),
                (350.0, out1_key, (50, 20, 0, 0.0, 5), (50, 20, 0, 0.0, 0)),
            ]
        fp = str(tmp_path / f"ccr_{scenario}.csv")
        cfg = {
            "sample": "S1", "source_v": 10.0, "target_t": 300.0, "rate": 2.0,
            "tol": 0.5, "dwell": 10.0, "hold": False, "cutoff": 350.0, "delay": 0.0,
            "input": "A", "k_visa": "GPIB1::27::INSTR", "ls350_visa": "GPIB1::12::INSTR",
            "ls340_visa": "", "label_a": "A", "label_b": "B", "ls340_off_start": False,
            "tlimit": False, "lag_guard": False, "rate_cap": False, "rate_table": "",
            "zones": zones, "filepath": fp, "preset_name": "Test",
        }
        gui._run_worker(cfg)
        msgs = []
        while not gui.data_queue.empty():
            msgs.append(gui.data_queue.get_nowait())
        assert pathlib.Path(fp).exists(), f"Worker failed before CSV open: {msgs}"
        return gui, msgs, pathlib.Path(fp).read_text(encoding="utf-8")

    # Scenario 1: Tripped heater + latched HTRST? + stuck :OUTP? == "1"
    gui1, msgs1, csv1 = _run_scenario("trip")
    statuses1 = [p[0] for k, p in msgs1 if k == "status"]
    logs1 = [str(p) for k, p in msgs1 if k == "log"]
    assert "HEATER TRIPPED - RUN STOPPED" in statuses1
    assert "out1_range0_expected_R5" in csv1
    assert "out1_htrst_1" in csv1
    assert not any("heater fault cleared" in m for m in logs1)
    assert any(":OUTP?" in p for p in gui1._keithley_problems)

    # Scenario 2: Safety cutoff hits BEFORE handover_decision() / ls350.handover()
    _gui2, msgs2, csv2 = _run_scenario("cutoff")
    statuses2 = [p[0] for k, p in msgs2 if k == "status"]
    assert any("SAFETY CUTOFF AT 356" in s for s in statuses2)
    assert "handover" not in csv2


@pytest.mark.parametrize(
    "rel_path,is_l340",
    [
        ("pica/keithley/k6517b/High_Resistance/RT_K6517B_L350_T_Control_GUI.py", False),
        ("pica/keithley/k6517b/High_Resistance/RT_K6517B_L340_T_Control_GUI.py", True),
    ],
)
def test_opus_med6_rt_control_close_turns_heater_off_before_hv_ramp_down(
    rel_path, is_l340, monkeypatch
):
    mod = _load(rel_path)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    timeline = []

    class _TrackedLS:
        def __init__(self):
            self.instrument = self
        def write(self, cmd):
            timeline.append(("ls_write", cmd))
        def query(self, cmd):
            timeline.append(("ls_query", cmd))
            return "0"
        def close(self):
            timeline.append(("ls_close",))

    ls_cls = mod.Lakeshore340_Backend if is_l340 else mod.Lakeshore350_Backend
    ls = object.__new__(ls_cls)
    ls.instrument = _TrackedLS()
    ls.control_input = "A"

    class _TrackedK(_FakeK6517B):
        @property
        def source_voltage(self):
            return self._sv

        @source_voltage.setter
        def source_voltage(self, val):
            timeline.append(("k_set_v", float(val)))
            self._sv = float(val)

        def shutdown(self):
            timeline.append(("k_shutdown",))

    k = _TrackedK()
    be = mod.Combined_Backend()
    be.lakeshore = ls
    be.keithley = k
    be._current_source_voltage = 50.0

    be.close_instruments()

    off_cmd = "RANGE 0" if is_l340 else "RANGE 1,0"
    i_heater_off = timeline.index(("ls_write", off_cmd))
    i_first_k_ramp = next(i for i, e in enumerate(timeline) if e[0] == "k_set_v")
    i_k_shutdown = timeline.index(("k_shutdown",))
    i_ls_close = timeline.index(("ls_close",))
    assert i_heater_off < i_first_k_ramp < i_k_shutdown < i_ls_close, timeline


def test_opus_med7_stale_shutdown_errors_cleared_on_reconnect_and_reinit(monkeypatch):
    # 1. CC34 clears _last_shutdown_errors after successful reconnect()
    mod_cc = _load("pica/keithley/k6517b/High_Resistance/RT_K6517B_CC34_T_Sensing_GUI.py")
    monkeypatch.setattr(mod_cc.time, "sleep", lambda s: None)

    class _FakeCC:
        def __init__(self, addr):
            self.heater_query = "HEATER:OUTPWR?"
            self.heater_probed = True
        def verify_units(self, ch):
            pass
        def close(self):
            pass

    monkeypatch.setattr(mod_cc, "Cryocon34_Backend", _FakeCC)
    monkeypatch.setattr(mod_cc, "Keithley6517B", lambda addr, **kw: _FakeK6517B())

    be = mod_cc.Combined_Backend()
    be.params = {"cryocon_visa": "GPIB0::23::INSTR", "keithley_visa": "GPIB0::27::INSTR",
                 "source_voltage": 10.0, "delay": 0.0}
    be._last_shutdown_errors = ["stale error from pre-reconnect"]
    be.reconnect()
    assert be._last_shutdown_errors == []

    # 2. L340 T_Sensing clears _last_shutdown_errors on initialize_instruments()
    mod_340 = _load("pica/keithley/k6517b/High_Resistance/RT_K6517B_L340_T_Sensing_GUI.py")
    monkeypatch.setattr(mod_340.time, "sleep", lambda s: None)

    class _FakeLS340:
        idn = "LSCI,MODEL340,1,1"
        def __init__(self, addr):
            pass
        def is_model_340(self):
            return True
        def configure_for_monitoring(self, heater_off=True):
            return 0
        def close(self):
            pass

    monkeypatch.setattr(mod_340, "Lakeshore340_Backend", _FakeLS340)
    monkeypatch.setattr(mod_340, "Keithley6517B", lambda addr, **kw: _FakeK6517B())

    be2 = mod_340.Combined_Backend()
    be2._last_shutdown_errors = ["stale error from run 1"]
    be2.initialize_instruments({
        "lakeshore_visa": "GPIB0::19::INSTR", "keithley_visa": "GPIB0::27::INSTR",
        "source_voltage": 10.0, "delay": 0.0, "heater_off": False,
    })
    assert be2._last_shutdown_errors == []
    be2.close_instruments()


def test_opus_low8_working_cli_idn_rejection_writes_nothing_and_iv_l350_reports_range_verify(
    monkeypatch, tmp_path, capsys
):
    # 1. Pyroelectric_K6517B_Working_Instrument_Control writes NOTHING to IDN-rejected LS350
    mod_w = _load(
        "pica/keithley/k6517b/Pyroelectricity/Instrument_Control/"
        "Pyroelectric_K6517B_Working_Instrument_Control.py"
    )
    monkeypatch.setattr(mod_w.time, "sleep", lambda s: None)
    monkeypatch.setattr(mod_w.tk, "Tk", lambda: MagicMock())
    monkeypatch.setattr(mod_w.filedialog, "asksaveasfilename", lambda **k: str(tmp_path / "x.csv"))
    ls_wrong = _FakeLS350(idn="LSCI,MODEL340,1,1")
    monkeypatch.setattr(
        mod_w.pyvisa, "ResourceManager",
        lambda: types.SimpleNamespace(
            list_resources=lambda: ("GPIB1::12::INSTR",),
            open_resource=lambda addr: ls_wrong,
        ),
    )
    mod_w.main()
    assert ls_wrong.writes == [], f"Wrote SCPI to IDN-rejected instrument: {ls_wrong.writes}"
    assert ls_wrong.closed is True

    # 2. IV_K6517B_L350_T_Control CLI reports heater off not confirmed on RANGE? error
    mod_cli = _load(
        "pica/keithley/k6517b/High_Resistance/Instrument_Control/"
        "IV_K6517B_L350_T_Control_Instrument_Control.py"
    )
    monkeypatch.setattr(mod_cli.time, "sleep", lambda s: None)

    class _FailRangeQueryLS(_FakeLS350):
        def query(self, cmd):
            if cmd.startswith("RANGE?"):
                raise RuntimeError("VISA timeout on RANGE?")
            return super().query(cmd)

    ls_cli = object.__new__(mod_cli.Lakeshore350)
    ls_cli.instrument = _FailRangeQueryLS()
    ls_cli.close()
    captured = capsys.readouterr().out.lower()
    assert "heater off not confirmed" in captured


def test_l340_sensing_goes_on_after_a_late_6517b_reply(monkeypatch):
    """A reply that comes after its timeout made every answer one question late;
    the 1 of OUTP? was then read as a reading, and its TypeError ended the run."""
    mod = _load("pica/keithley/k6517b/High_Resistance/RT_K6517B_L340_T_Sensing_GUI.py")
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    late, reads = [], []

    class K:
        """Answers in order, like the 6517B's output queue."""
        def _answer(self, reply, lost=False):
            late.append(reply)
            if lost:
                raise OSError("VI_ERROR_TMO")
            return late.pop(0)

        def ask(self, _cmd):
            return self._answer("1")

        @property
        def resistance(self):
            reads.append(1)
            reply = self._answer("5e9,1,2", lost=len(reads) == 2)
            if "," not in reply:
                raise TypeError("'float' object is not subscriptable")
            return float(reply.split(",")[0])
    k = K()
    k.adapter = types.SimpleNamespace(connection=types.SimpleNamespace(
        timeout=2000, clear=late.clear, read=lambda: late.pop(0)))
    b = object.__new__(next(v for n, v in vars(mod).items()
                            if isinstance(v, type) and hasattr(v, "_read_resistance")))
    b.keithley, b.lakeshore = k, types.SimpleNamespace(instrument=None)
    gui = object.__new__(mod.Integrated_RT_GUI)
    gui.backend, gui.log_from_worker = b, lambda *_a: None
    gui._arm_link(threading.Event())
    got = [b.meter.read(b._read_resistance) for _ in range(4)]
    assert math.isnan(got[1]) and got[0] == got[2] == got[3] == 5e9, got
