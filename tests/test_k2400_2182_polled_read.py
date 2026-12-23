"""Regression tests covering all 8 Keithley 2400 + 2182/2182A GUI modules.

Verifies the manual-backed polled :READ? fix (zero SRQ / bus trigger),
explicit 15 s K2182 timeout, *OPC? after *RST with clear() + sleep fallback,
:SYST:ERR? drain after setup, :TRAC:CLE + :READ? error recovery (clear(),
:ABOR, 2 s timeout cap on :SYST:ERR?, restore timeout in finally),
9.9e37 overflow -> NaN, safe close() on shutdown even when *rst fails,
2182 (non-A) and 2182A compatibility, and no *RST sent to passive
temperature controllers.
"""

import importlib.util
import math
import os
import sys
import types

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import matplotlib  # noqa: E402
matplotlib.use("Agg")

PKG_DIR = os.path.join(REPO_ROOT, "pica", "keithley", "k2400_2182")

EXPECTED_SETUP_WRITES = [
    "*RST",
    "*CLS",
    ":INIT:CONT OFF; :ABOR",
    ":SENS:FUNC 'VOLT:DC'",
    ":SENS:CHAN 1",
    ":SENS:VOLT:CHAN1:RANG:AUTO ON",
    ":FORM:ELEM READ",
    ":TRIG:SOUR IMM",
    ":TRIG:COUN 1",
    ":TRIG:DEL 0.1",
    ":SAMP:COUN 2",
    ":SENS:VOLT:CHAN1:DFIL:TCON REP",
    ":SENS:VOLT:CHAN1:DFIL:WIND 0",
]

NON_CCR_MODULES = [
    ("IV_K2400_K2182_GUI.py", "IV_Backend", "iv"),
    ("RT_K2400_K2182_T_Control_GUI.py", "VT_Backend", "ls350_ctrl"),
    ("RT_K2400_K2182_L340_T_Control_GUI.py", "VT_Backend", "ls340_ctrl"),
    ("RT_K2400_K2182_L350_T_Sensing_GUI.py", "VT_Backend_Passive", "ls350_sens"),
    ("RT_K2400_K2182_L340_T_Sensing_GUI.py", "VT_Backend_Passive", "ls340_sens"),
    ("RT_K2400_K2182_CC34_T_Sensing_GUI.py", "VT_Backend_Passive", "cc34_sens"),
]

CCR_MODULES = [
    "RT_K2400_K2182_CCR_T_Control_GUI.py",
    "RT_K2400_K2182_CCR_T_Sensing_GUI.py",
]

ALL_MODULES = [m[0] for m in NON_CCR_MODULES] + CCR_MODULES


def _load(filename):
    path = os.path.join(PKG_DIR, filename)
    name = "k2400_2182_polled_" + filename[:-3]
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class FakeK2400:
    def __init__(self, address=""):
        self.address = address
        self.id = "KEITHLEY INSTRUMENTS INC.,MODEL 2400,123,C32"
        self.source_current_range = 0.0
        self.compliance_voltage = 0.0
        self.source_current = 0.0

    def reset(self):
        pass

    def use_rear_terminals(self):
        pass

    def use_front_terminals(self):
        pass

    def apply_current(self):
        pass

    def measure_voltage(self, nplc=1, voltage=21.0, auto_range=True):
        self.nplc = nplc

    @property
    def voltage(self):
        self.reads = getattr(self, "reads", 0) + 1
        return 1.0e-3

    def enable_source(self):
        pass

    def ask(self, cmd):
        return "0"

    def write(self, cmd):
        pass

    def shutdown(self):
        pass


class FakeK2182:
    def __init__(self, idn="KEITHLEY INSTRUMENTS INC.,MODEL 2182,123,A01",
                 samples=(1.0e-4, 3.0e-4), opc_error=None, read_error=None,
                 trac_cle_error=None, rst_error=None,
                 syst_err_queue=None, syst_err='0,"No error"'):
        self.idn = idn
        self.samples = list(samples)
        self.opc_error = opc_error
        self.read_error = read_error
        self.trac_cle_error = trac_cle_error
        self.rst_error = rst_error
        self.syst_err_queue = list(syst_err_queue) if syst_err_queue is not None else None
        self.syst_err = syst_err
        self.timeout = None
        self.timeout_at_syst_err = []
        self.writes = []
        self.queries = []
        self.clears = 0
        self.closed = False

    def clear(self):
        self.clears += 1

    def write(self, cmd):
        self.writes.append(cmd)
        if cmd == ":TRAC:CLE" and self.trac_cle_error is not None:
            raise self.trac_cle_error
        if cmd == "*rst" and self.rst_error is not None:
            raise self.rst_error

    def query(self, cmd):
        self.queries.append(cmd)
        if cmd == "*IDN?":
            return self.idn
        if cmd == "*OPC?":
            if self.opc_error is not None:
                raise self.opc_error
            return "1"
        if cmd == ":SENS:VOLT:CHAN1:DFIL?":
            return "1"      # ON after *RST
        if cmd == ":SYST:ERR?":
            self.timeout_at_syst_err.append(self.timeout)
            if self.syst_err_queue is not None:
                if self.syst_err_queue:
                    val = self.syst_err_queue.pop(0)
                    if isinstance(val, Exception):
                        raise val
                    return val
                return '0,"No error"'
            if isinstance(self.syst_err, Exception):
                raise self.syst_err
            return self.syst_err
        return "0"

    def query_ascii_values(self, cmd):
        self.queries.append(cmd)
        if self.read_error is not None:
            raise self.read_error
        return list(self.samples)

    def assert_trigger(self):
        raise AssertionError("assert_trigger must never be called")

    def wait_for_srq(self, timeout=None):
        raise AssertionError("wait_for_srq must never be called")

    def close(self):
        self.closed = True


class FakeK2182NoClear(FakeK2182):
    clear = None  # shadowed below via __getattribute__

    def __getattribute__(self, name):
        if name == "clear":
            raise AttributeError("no clear method")
        return super().__getattribute__(name)


class FakeTempCtrl:
    def __init__(self, idn="LSCI,MODEL340,123,1.0"):
        self.idn = idn
        self.timeout = None
        self.read_termination = None
        self.write_termination = None
        self.writes = []
        self.queries = []

    def write(self, cmd):
        self.writes.append(cmd)

    def query(self, cmd):
        self.queries.append(cmd)
        if cmd == "*IDN?":
            return self.idn
        if cmd == "CSET? 1":
            return "A,1,1,1"
        if cmd == "CMODE? 1":
            return "1"
        if cmd == "CLIMIT? 1":
            return "400,10,10,3,5"
        if cmd == "RANGE?":
            return "0"
        if cmd.startswith("RDGST?"):
            return "0"
        if cmd.startswith("KRDG?"):
            return "300.0"
        return "0"

    def close(self):
        pass


class FakeRM:
    def __init__(self, resources):
        self.resources = dict(resources)

    def open_resource(self, addr):
        return self.resources[addr]


@pytest.mark.parametrize("filename", ALL_MODULES)
def test_no_srq_or_bus_trigger_left_in_k2400_2182(filename):
    text = open(os.path.join(PKG_DIR, filename), encoding="utf-8").read().lower()
    for forbidden in (
        "*sre",
        "wait_for_srq",
        "assert_trigger",
        "trace:data?",
        "trace:feed",
        "status:measurement",
    ):
        assert forbidden not in text, f"{filename} still contains {forbidden!r}"


@pytest.mark.parametrize("filename,cls_name,kind", NON_CCR_MODULES)
def test_non_ccr_connect_setup_read_overflow_and_recovery(filename, cls_name, kind, monkeypatch):
    mod = _load(filename)
    sleeps = []
    monkeypatch.setattr(mod.time, "sleep", lambda s: sleeps.append(s))
    monkeypatch.setattr(mod, "Keithley2400", FakeK2400)
    monkeypatch.setattr(mod, "PYMEASURE_AVAILABLE", True)

    k2182 = FakeK2182(syst_err_queue=['-113,"Undefined header"', '0,"No error"'])
    if kind in ("ls340_ctrl", "ls340_sens"):
        temp = FakeTempCtrl("LSCI,MODEL340,123,1.0")
    else:
        temp = FakeTempCtrl("LSCI,MODEL350,123,1.0")

    be = getattr(mod, cls_name)()
    be.rm = FakeRM({"GPIB0::7::INSTR": k2182, "GPIB0::12::INSTR": temp})

    if kind == "iv":
        be.connect("GPIB0::24::INSTR", "GPIB0::7::INSTR", log=lambda m: None)
        assert k2182.timeout == 15000
        be.configure_instruments(10.0, 1e-3)
    elif kind == "cc34_sens":
        cc = types.SimpleNamespace(query=lambda c: "K" if "UNITS?" in c else "77.3", close=lambda: None)
        monkeypatch.setattr(mod, "open_cryocon_session", lambda addr, log=None: (cc, "Cryocon 34"))
        be.connect("GPIB0::24::INSTR", "GPIB0::7::INSTR", "GPIB0::23::INSTR")
        assert k2182.timeout == 15000
        be.configure_instruments(1.0, 10.0)
    else:
        be.connect("GPIB0::24::INSTR", "GPIB0::7::INSTR", "GPIB0::12::INSTR")
        assert k2182.timeout == 15000
        assert temp.timeout == 10000
        be.configure_instruments(1.0, 10.0)

    # Check exact K2182 setup sequence + :SYST:ERR? queue drain
    assert k2182.timeout == 30000
    assert k2182.writes == EXPECTED_SETUP_WRITES
    assert "*OPC?" in k2182.queries
    assert k2182.queries.count(":SYST:ERR?") == 2
    assert k2182.syst_err_queue == []

    # Passive Lake Shore modules must NEVER send *RST to Lake Shore
    if kind in ("ls350_sens", "ls340_sens"):
        assert not any("RST" in w.upper() for w in temp.writes), temp.writes

    # Read voltage via :TRAC:CLE -> :READ?
    k2182.writes.clear()
    k2182.queries.clear()
    if kind == "iv":
        v, tripped = be.read_voltage()
        assert tripped is False
    else:
        v = be.get_measurement()[1]
    assert k2182.writes == [":TRAC:CLE"]
    assert k2182.queries == [":READ?"]
    assert math.isclose(v, 2.0e-4)

    # Empty, overflow (>= 9.9e37), and non-finite responses -> NaN
    for bad in ([], [9.9e37, 0.0], [9.91e37, 9.91e37], [float("inf"), 0.0], [float("nan"), 0.0]):
        k2182.samples = bad
        v_bad = be.read_voltage()[0] if kind == "iv" else be.get_measurement()[1]
        assert math.isnan(v_bad), (filename, bad, v_bad)

    # Read failure: calls clear(), writes :ABOR, caps timeout to 2000 for :SYST:ERR?, restores 30000
    k2182.writes.clear()
    k2182.queries.clear()
    k2182.timeout_at_syst_err.clear()
    k2182.clears = 0
    k2182.syst_err_queue = None
    k2182.syst_err = '-225,"Out of memory"'
    k2182.read_error = RuntimeError("VI_ERROR_TMO")
    with pytest.raises(RuntimeError) as excinfo:
        be.read_voltage() if kind == "iv" else be.get_measurement()
    msg = str(excinfo.value)
    assert "VI_ERROR_TMO" in msg and ":SYST:ERR?" in msg and "-225" in msg
    assert k2182.clears == 1
    assert ":ABOR" in k2182.writes
    assert k2182.queries == [":READ?", ":SYST:ERR?"]
    assert k2182.timeout_at_syst_err == [2000]
    assert k2182.timeout == 30000

    # Failing :SYST:ERR? must not mask the original error and still restores timeout
    k2182.read_error = RuntimeError("ORIG_READ_ERR")
    k2182.syst_err = RuntimeError("DEAD_BUS")
    with pytest.raises(RuntimeError, match="ORIG_READ_ERR"):
        be.read_voltage() if kind == "iv" else be.get_measurement()
    assert k2182.timeout == 30000

    # :TRAC:CLE failure is also inside the try block and gets full error recovery
    k2182.read_error = None
    k2182.trac_cle_error = RuntimeError("TRAC_CLE_ERR")
    k2182.syst_err = '-410,"Query INTERRUPTED"'
    k2182.timeout_at_syst_err.clear()
    with pytest.raises(RuntimeError) as excinfo:
        be.read_voltage() if kind == "iv" else be.get_measurement()
    assert "TRAC_CLE_ERR" in str(excinfo.value) and "-410" in str(excinfo.value)
    assert k2182.timeout_at_syst_err == [2000]
    assert k2182.timeout == 30000

    # Resource without clear() still recovers cleanly
    k2182_nc = FakeK2182NoClear(read_error=RuntimeError("NO_CLEAR_ERR"))
    k2182_nc.timeout = 30000
    be.k2182 = k2182_nc
    with pytest.raises(RuntimeError, match="NO_CLEAR_ERR"):
        be.read_voltage() if kind == "iv" else be.get_measurement()
    assert ":ABOR" in k2182_nc.writes
    assert k2182_nc.timeout == 30000

    # If *OPC? fails, setup calls clear() before sleep(1.0) and completes
    k2182_fb = FakeK2182(opc_error=RuntimeError("timeout"))
    be.k2182 = k2182_fb
    sleeps.clear()
    if kind == "iv":
        be.configure_instruments(10.0, 1e-3)
    else:
        be.configure_instruments(1.0, 10.0)
    assert k2182_fb.clears == 1
    assert 1.0 in sleeps
    assert k2182_fb.writes == EXPECTED_SETUP_WRITES

    # Shutdown calls close() in finally even when *rst fails
    k2182_sd = FakeK2182(rst_error=RuntimeError("rst failed"))
    be.k2182 = k2182_sd
    be.shutdown()
    assert k2182_sd.closed is True


@pytest.mark.parametrize("filename", CCR_MODULES)
def test_ccr_connect_setup_read_recovery_and_idn(filename, monkeypatch):
    mod = _load(filename)
    sleeps = []
    monkeypatch.setattr(mod.time, "sleep", lambda s: sleeps.append(s))

    # Accepts both 2182 (non-A) and 2182A
    mod.validate_k2182_idn("KEITHLEY INSTRUMENTS INC.,MODEL 2182,123,A01")
    mod.validate_k2182_idn("KEITHLEY INSTRUMENTS INC.,MODEL 2182A,123,C02")
    with pytest.raises(RuntimeError, match="Keithley 2182/2182A nanovoltmeter"):
        mod.validate_k2182_idn("LSCI,MODEL350,123,1.0")

    k2182 = FakeK2182(syst_err_queue=['-225,"Out of memory"', '0,"No error"'])
    rm = FakeRM({"GPIB0::7::INSTR": k2182})
    dev, idn = mod.connect_k2182(rm, "GPIB0::7::INSTR")
    assert dev is k2182 and k2182.timeout == 15000 and "2182" in idn

    mod.setup_k2182(k2182)
    assert k2182.writes == EXPECTED_SETUP_WRITES
    assert "*OPC?" in k2182.queries
    assert k2182.queries.count(":SYST:ERR?") == 2
    assert k2182.syst_err_queue == []

    k2182.writes.clear()
    k2182.queries.clear()
    assert math.isclose(mod.read_k2182_voltage(k2182), 2.0e-4)
    assert k2182.writes == [":TRAC:CLE"]
    assert k2182.queries == [":READ?"]

    # Read error: clear(), :ABOR, 2 s timeout cap on :SYST:ERR?, restore 30000
    k2182.writes.clear()
    k2182.queries.clear()
    k2182.timeout_at_syst_err.clear()
    k2182.clears = 0
    k2182.syst_err_queue = None
    k2182.syst_err = '-225,"Out of memory"'
    k2182.read_error = RuntimeError("VI_ERROR_TMO")
    with pytest.raises(RuntimeError) as excinfo:
        mod.read_k2182_voltage(k2182)
    assert "VI_ERROR_TMO" in str(excinfo.value) and "-225" in str(excinfo.value)
    assert k2182.clears == 1
    assert ":ABOR" in k2182.writes
    assert k2182.timeout_at_syst_err == [2000]
    assert k2182.timeout == 30000

    # Read error with :SYST:ERR? failing must not mask original exception and restores timeout
    k2182.syst_err = RuntimeError("bus dead")
    with pytest.raises(RuntimeError, match="VI_ERROR_TMO"):
        mod.read_k2182_voltage(k2182)
    assert k2182.timeout == 30000

    # *OPC? fallback calls clear() before sleep(1.0)
    k2182_fb = FakeK2182(opc_error=RuntimeError("no opc"))
    sleeps.clear()
    mod.setup_k2182(k2182_fb)
    assert k2182_fb.clears == 1
    assert 1.0 in sleeps
    assert k2182_fb.writes == EXPECTED_SETUP_WRITES


def test_l340_control_initializes_last_compliance_tripped():
    mod = _load("RT_K2400_K2182_L340_T_Control_GUI.py")
    be = mod.VT_Backend()
    assert be.last_compliance_tripped is False


def test_instrument_control_script_polled_read_and_guards(monkeypatch):
    ctrl_path = os.path.join(
        PKG_DIR, "Instrument_Control", "IV_K2400_K2182_Instrument_Control.py"
    )
    text = open(ctrl_path, encoding="utf-8").read()
    assert text.isascii()
    assert "from pica" not in text and "import pica." not in text
    low = text.lower()
    for forbidden in (
        "*sre",
        "wait_for_srq",
        "assert_trigger",
        "trace:data?",
        "trace:feed",
        "status:measurement",
    ):
        assert forbidden not in low, f"Instrument control script still contains {forbidden!r}"

    name = "k2400_2182_polled_instrument_control"
    spec = importlib.util.spec_from_file_location(name, ctrl_path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)

    class _RampK2400(FakeK2400):
        def ramp_to_current(self, val):
            self.source_current = val

    sleeps = []
    k2182 = FakeK2182(syst_err_queue=['-113,"Undefined header"', '0,"No error"'])
    monkeypatch.setattr(mod.time, "sleep", lambda s: sleeps.append(s))
    monkeypatch.setattr(mod, "Keithley2400", _RampK2400)
    monkeypatch.setattr(
        mod.pyvisa, "ResourceManager", lambda: FakeRM({"GPIB::7": k2182})
    )

    be = mod.IV_Combined_Backend()
    be.connect_instruments("GPIB1::24::INSTR", "GPIB::7")
    assert k2182.timeout == 15000
    assert k2182.writes == EXPECTED_SETUP_WRITES
    assert "*OPC?" in k2182.queries
    assert k2182.queries.count(":SYST:ERR?") == 2
    assert k2182.syst_err_queue == []

    # Default measure_point uses polled :TRAC:CLE + :READ?
    k2182.writes.clear()
    k2182.queries.clear()
    v = be.measure_point(1e-3)
    assert k2182.writes == [":TRAC:CLE"]
    assert k2182.queries == [":READ?"]
    assert math.isclose(v, 2.0e-4)

    # Custom sample count / delay updates K2182 before reading
    k2182.writes.clear()
    k2182.queries.clear()
    v2 = be.measure_point(2e-3, num_readings=4, interval=0.5)
    assert k2182.writes == [":TRIG:DEL 0.5", ":SAMP:COUN 4", ":TRAC:CLE"]
    assert k2182.queries == [":READ?"]
    assert math.isclose(v2, 2.0e-4)

    # Overflow (9.9e37), empty, and non-finite responses -> NaN
    for bad in ([], [9.9e37, 0.0], [9.91e37, 9.91e37], [float("inf"), 0.0], [float("nan"), 0.0]):
        k2182.samples = bad
        assert math.isnan(be.measure_point(1e-3)), bad

    # Error-path recovery: clear(), :ABOR, bounded :SYST:ERR?, restore timeout
    k2182.writes.clear()
    k2182.queries.clear()
    k2182.timeout_at_syst_err.clear()
    k2182.clears = 0
    k2182.syst_err_queue = None
    k2182.syst_err = '-225,"Out of memory"'
    k2182.read_error = RuntimeError("VI_ERROR_TMO")
    with pytest.raises(RuntimeError) as excinfo:
        be.measure_point(1e-3)
    msg = str(excinfo.value)
    assert "VI_ERROR_TMO" in msg and ":SYST:ERR?" in msg and "-225" in msg
    assert k2182.clears == 1
    assert ":ABOR" in k2182.writes
    assert k2182.timeout_at_syst_err == [2000]
    assert k2182.timeout == 15000

    # *OPC? failure fallback calls clear() before sleep(1.0)
    k2182_fb = FakeK2182(opc_error=RuntimeError("timeout"))
    be.k2182 = k2182_fb
    sleeps.clear()
    be.configure_voltmeter()
    assert k2182_fb.clears == 1
    assert 1.0 in sleeps
    assert k2182_fb.writes == EXPECTED_SETUP_WRITES

    # Shutdown closes K2182 even when *rst fails
    k2182_sd = FakeK2182(rst_error=RuntimeError("rst failed"))
    be.k2182 = k2182_sd
    be.shutdown()
    assert k2182_sd.closed is True
