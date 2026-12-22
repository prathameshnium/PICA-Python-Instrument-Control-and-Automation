"""Source limits of the PyMeasure Keithley 2400 modules (audit, 22 Dec 2026).

  - 100 V compliance cap wherever a 2182/2182A sits across the sample;
  - 22 W power envelope, 21 V cap for a 2400-LV / 2401, 0.2 mV floor;
  - the compliance is read back and :SYST:ERR? emptied before the output
    goes on, and *IDN? is checked before any write;
  - the three headless scripts (K2400 loop, K2400+2182, Delta + LS350).

No hardware and no Tk window.
"""

import importlib.util
import math
import os
import sys
import types

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
import matplotlib  # noqa: E402
matplotlib.use("Agg")

K = "pica/keithley/"
K2400_ONLY = [K + "k2400/" + n for n in (
    "IV_K2400_GUI.py", "RT_K2400_L350_T_Control_GUI.py", "RT_K2400_L350_T_Sensing_GUI.py",
    "RT_K2400_L340_T_Control_GUI.py", "RT_K2400_L340_T_Sensing_GUI.py",
    "RT_K2400_CC34_T_Sensing_GUI.py", "RT_K2400_CCR_T_Control_GUI.py",
    "RT_K2400_CCR_T_Sensing_GUI.py",
    "Instrument_Control/IV_K2400_Loop_Instrument_Control.py")]
WITH_2182 = [K + "k2400_2182/" + n for n in (
    "IV_K2400_K2182_GUI.py", "RT_K2400_K2182_T_Control_GUI.py",
    "RT_K2400_K2182_L350_T_Sensing_GUI.py", "RT_K2400_K2182_L340_T_Control_GUI.py",
    "RT_K2400_K2182_L340_T_Sensing_GUI.py", "RT_K2400_K2182_CC34_T_Sensing_GUI.py",
    "RT_K2400_K2182_CCR_T_Control_GUI.py", "RT_K2400_K2182_CCR_T_Sensing_GUI.py",
    "Instrument_Control/IV_K2400_K2182_Instrument_Control.py")]
LOOP, IV2182 = K2400_ONLY[-1], WITH_2182[-1]
DELTA = K + "delta_mode/Instrument_Control/Delta_K6221_K2182_L350_T_Sensing_Instrument_Control.py"

IDN_2400 = "KEITHLEY INSTRUMENTS INC.,MODEL 2400,1234567,C32"
IDN_2401 = "KEITHLEY INSTRUMENTS INC.,MODEL 2401,1234567,B02"
IDN_2182 = "KEITHLEY INSTRUMENTS INC.,MODEL 2182A,1234567,C02"
IDN_350 = "LSCI,MODEL350,LSA0000,1.0"


def _load(rel):
    name = "k2400_limits_" + os.path.basename(rel)[:-3]
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, rel))
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return sys.modules[name]


def _text(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


class FakeK2400:
    """Records what is set and called, in order."""

    def __init__(self, address="", idn=IDN_2400, readback=None, errors=(), trip=()):
        self.__dict__.update(address=address, id=idn, events=[], readback=readback,
                             err=list(errors), trip=list(trip), _v={}, reads=0, fail_at=None,
                             closed=False)
        self.__dict__["adapter"] = types.SimpleNamespace(
            close=lambda: self.__dict__.update(closed=True))

    def __setattr__(self, name, value):
        self.events.append((name, value))
        self._v[name] = value

    def __getattr__(self, name):            # only for names not set above
        if name == "compliance_voltage":
            return self.readback if self.readback is not None else self._v[name]
        if name.startswith("_"):
            raise AttributeError(name)
        return lambda *a, **k: self.events.append((name, a[0] if a else k.get("nplc")))

    @property
    def voltage(self):
        self.__dict__["reads"] += 1
        if self.fail_at == self.reads:
            raise RuntimeError("VI_ERROR_TMO")
        return 1.0e-3

    def ask(self, cmd):
        self.events.append(("ask", cmd))
        if "SYST:ERR" in cmd:
            return self.err.pop(0) if self.err else '+0,"No error"'
        return self.trip.pop(0) if self.trip else "0"

    def names(self):
        return [e[0] for e in self.events]


# ------------------------------------------------------------------ limits

def test_limit_block_is_the_same_text_everywhere():
    def block(rel):
        t = _text(rel)
        a = t.index("# --- K2400 source limits and start checks")
        return t[a:t.index("# --- end of K2400 source limits")]
    ref = block(K2400_ONLY[0])
    for rel in K2400_ONLY + WITH_2182:
        assert block(rel) == ref, rel


@pytest.mark.parametrize("rel", WITH_2182)
def test_2182_modules_cap_the_compliance_at_100_v(rel):
    m = _load(rel)
    assert m.K2400_MAX_COMPLIANCE_V == 100.0
    m.validate_k2400_source(1e-3, 100.0)
    with pytest.raises(ValueError, match="120 V") as e:
        m.validate_k2400_source(1e-3, 100.1)
    assert "150 V peak" in str(e.value)


@pytest.mark.parametrize("rel", K2400_ONLY)
def test_standalone_modules_allow_210_v(rel):
    m = _load(rel)
    m.validate_k2400_source(1e-3, 210.0)
    with pytest.raises(ValueError):
        m.validate_k2400_source(1e-3, 210.1)


@pytest.mark.parametrize("rel", [K2400_ONLY[1], WITH_2182[1]])
def test_power_envelope_floor_and_model_cap(rel):
    m = _load(rel)
    for cur, comp in ((1.05, 21.0), (-1.05, 21.0), (0.105, 100.0), (1e-6, 200e-6)):
        m.validate_k2400_source(cur, comp)
    for cur, comp in ((0.106, 21.1), (-1.0, 100.0), (1.06, 1.0), (1e-3, 199e-6), (1e-3, 0.0),
                      (1e-3, -5.0), (math.nan, 1.0), (1e-3, math.nan)):
        with pytest.raises(ValueError):
            m.validate_k2400_source(cur, comp)
    for idn in (IDN_2401, IDN_2401.replace("2401", "2400-LV")):
        m.validate_k2400_source(1e-3, 21.0, idn)
        with pytest.raises(ValueError, match="21 V"):
            m.validate_k2400_source(1e-3, 21.5, idn)


def _ccr_setup(m, rel, k, current_ma, comp, idn=IDN_2400):
    return m.setup_k2400(k, current_ma, comp, idn=idn)


@pytest.mark.parametrize("rel", [r for r in K2400_ONLY + WITH_2182 if "_CCR_" in r])
def test_ccr_setup_reads_back_and_drains_before_output(rel):
    m = _load(rel)
    k = FakeK2400(errors=['+802,"Output blocked"'])
    assert _ccr_setup(m, rel, k, 1.0, 10.0) == ['+802,"Output blocked"']
    n = k.names()
    assert n.index("compliance_voltage") < n.index("ask") < n.index("enable_source")
    assert n[-1] == "enable_source" and "voltage_range" not in n
    # below 20 mV the range is lowered first
    k = FakeK2400()
    _ccr_setup(m, rel, k, 1.0, 0.01)
    late = [e for e in k.events if e[0] in ("voltage_range", "compliance_voltage")]
    assert late == [("voltage_range", 0.2), ("compliance_voltage", 0.01)]
    # nothing is written for a pair the model cannot take
    k = FakeK2400()
    with pytest.raises(ValueError):
        _ccr_setup(m, rel, k, 1.0, 50.0, IDN_2401)
    assert k.events == []
    # compliance that did not stick / refused setting: the output stays off
    for bad in (dict(readback=21.0), dict(errors=['-222,"Parameter data out of range"'])):
        k = FakeK2400(**bad)
        with pytest.raises(RuntimeError, match="Output left OFF"):
            _ccr_setup(m, rel, k, 1.0, 10.0)
        assert "enable_source" not in k.names()


@pytest.mark.parametrize("rel", [r for r in K2400_ONLY if "_CCR_" not in r and "Loop" not in r]
                         + [r for r in WITH_2182 if "_CCR_" not in r and "Instrument_C" not in r])
def test_siblings_check_idn_before_any_write(rel, monkeypatch):
    m = _load(rel)
    made = []

    def factory(address):
        made.append(FakeK2400(address, idn=IDN_350))
        return made[-1]
    monkeypatch.setattr(m, "Keithley2400", factory)
    with pytest.raises(RuntimeError, match="not a Keithley 2400"):
        m.open_k2400_checked("GPIB0::24::INSTR")
    assert made[0].events == [] and made[0].closed


# ------------------------------------------------- TRIP? in the 2182 modules

@pytest.mark.parametrize("rel", [r for r in WITH_2182 if "_CCR_" in r])
def test_ccr_trip_query_is_preceded_by_a_reading(rel):
    m = _load(rel)
    k = FakeK2400(trip=["1", "0"])
    assert m.k2400_compliance_tripped(k) is True and k.reads == 1
    assert m.k2400_compliance_tripped(k) is False and k.reads == 2
    k.__dict__["fail_at"] = 3
    assert m.k2400_compliance_tripped(k) == "unknown"
    assert ("write", ":ABOR") in k.events
    assert m.k2400_compliance_tripped(None) is False


def test_2182_idn_matches_the_model_field_only():
    for rel in WITH_2182:
        m = _load(rel)
        m.validate_k2182_idn(IDN_2182)
        for bad in ("KEITHLEY INSTRUMENTS INC.,MODEL 2400,2182001,C32", IDN_350, ""):
            with pytest.raises(RuntimeError):
                m.validate_k2182_idn(bad)


def test_ccr_2182_filters_are_wired():
    for rel in WITH_2182:
        if "_CCR_" not in rel:
            continue
        m, t = _load(rel), _text(rel)
        assert "self.filter_2182_analog_var = tk.BooleanVar(master=self.root, value=False)" in t
        assert "self.filter_2182_digital_var = tk.BooleanVar(master=self.root, value=True)" in t
        assert "k2182_filters=filter_results" in t

        class Dev:
            def __init__(self):
                self.state, self.writes = {"LPAS": "1", "DFIL": "0"}, []

            def write(self, c):
                self.writes.append(c)
                for tag in self.state:
                    if f":{tag} " in c:
                        self.state[tag] = "1" if c.endswith("ON") else "0"

            def query(self, c):
                for tag in self.state:
                    if c.endswith(f"{tag}?"):
                        return self.state[tag]
                return "0"
        dev, logs = Dev(), []
        res = m.setup_k2182(dev, log_fn=logs.append)
        assert dev.state == {"LPAS": "0", "DFIL": "1"}, rel
        assert m.format_k2182_filter_header(results=res) == "Filters: 2182_LPAS=OFF; 2182_DFIL=ON"


# --------------------------------------------------------- headless scripts

def _run_loop(monkeypatch, tmp_path, argv, k):
    m = _load(LOOP)
    opened = []
    monkeypatch.setattr(m, "Keithley2400", lambda a: (opened.append(a), k)[1])
    monkeypatch.setattr(m, "sleep", lambda s: None)
    monkeypatch.setattr(m.plt, "show", lambda: None)
    monkeypatch.setattr(sys, "argv", ["x", "--path", str(tmp_path), "--filename", "t"] + argv)
    return m, opened


def test_k2400_loop_range_order_and_file(monkeypatch, tmp_path):
    k = FakeK2400(trip=["0", "0", "1"])
    m, _ = _run_loop(monkeypatch, tmp_path, ["--range", "100", "--step", "50"], k)
    m.main()
    n = k.names()
    assert n[0] == "reset" and n.index("measure_voltage") < n.index("enable_source")
    assert ("source_current_range", pytest.approx(100e-6)) in k.events
    assert [round(e[1] * 1e6, 6) for e in k.events if e[0] == "ramp_to_current"] == [0, 50, 100]
    assert n[-1] == "shutdown"
    rows = (tmp_path / "t.txt").read_text().splitlines()
    assert rows[0].split("\t") == ["I", "V", "Compliance"] and rows[-1].endswith("\t1")
    assert len(rows) == 4


def test_k2400_loop_error_still_shuts_down_and_keeps_the_points(monkeypatch, tmp_path):
    k = FakeK2400()
    k.__dict__["fail_at"] = 2
    m, _ = _run_loop(monkeypatch, tmp_path, ["--range", "2", "--step", "1"], k)
    with pytest.raises(RuntimeError, match="TMO"):
        m.main()
    assert k.names()[-1] == "shutdown"
    assert len((tmp_path / "t.txt").read_text().splitlines()) == 2


@pytest.mark.parametrize("argv", [["--range", "0"], ["--range=-1"], ["--step", "0"],
                                  ["--range", "2000000"], ["--compliance", "300"],
                                  ["--range", "500000", "--compliance", "50"]])
def test_k2400_loop_refuses_bad_arguments_before_opening(monkeypatch, tmp_path, argv):
    m, opened = _run_loop(monkeypatch, tmp_path, argv, FakeK2400())
    with pytest.raises(SystemExit):
        m.main()
    assert opened == []


def test_k2400_loop_overflow_is_nan():
    m = _load(LOOP)
    dev = types.SimpleNamespace(voltage=9.91e37, ask=lambda c: "0")
    assert math.isnan(m.read_point(dev)[0])


def test_iv_2182_script_defaults_sweep_and_incremental_file(monkeypatch, tmp_path):
    import inspect
    m = _load(IV2182)
    be_cls = m.IV_Combined_Backend
    assert inspect.signature(be_cls.configure_source).parameters["compliance_voltage"].default == 10.0
    assert inspect.signature(be_cls.connect_instruments).parameters["k2182_addr"].default == "GPIB1::7::INSTR"
    assert m.sweep_points(0, 1e-3, 0.5e-3) == [0, 0.5e-3, 1e-3]
    assert m.sweep_points(1, -1, 1) == [1, 0, -1] and m.sweep_points(-1, 1, -1) == [-1, 0, 1]
    with pytest.raises(ValueError):
        m.sweep_points(0, 1, 0)

    monkeypatch.setattr(m.time, "sleep", lambda s: None)
    be = be_cls()
    be.k2400, be.k2400_idn, be.k2182 = FakeK2400(), IDN_2400, object()
    with pytest.raises(ValueError, match="150 V"):
        be.configure_source(compliance_voltage=210)
    assert be.k2400.events == []
    be.configure_source()
    assert ("compliance_voltage", 10.0) in be.k2400.events
    calls = []

    def read():
        calls.append(1)
        if len(calls) == 3:
            raise RuntimeError("K2182 gone")
        return 1.0e-3
    be.read_voltage = read
    out = tmp_path / "s"
    with pytest.raises(RuntimeError):
        be.run_sweep(-2e-3, 2e-3, 1e-3, str(out))
    assert ("source_current_range", 2e-3) in be.k2400.events
    rows = (tmp_path / "s.txt").read_text().splitlines()
    assert rows[0] == "I\tV\tCompliance" and len(rows) == 3     # points before the fault kept


def test_delta_headless_uses_valid_350_commands_heater_off_first(monkeypatch, tmp_path):
    m = _load(DELTA)
    log = []

    class Dev:
        def __init__(self, tag, idn):
            self.tag, self.idn, self.rng = tag, idn, "0"

        def write(self, c):
            log.append((self.tag, c))
            if c.startswith("RANGE 1,"):
                self.rng = c[-1]

        def query(self, c):
            return {"*IDN?": self.idn, "KRDG? A": "303.0", "RDGST? A": "0",
                    "RANGE? 1": self.rng}.get(c, "9.9e37,1")

        def clear(self):
            log.append((self.tag, "<clear>"))

        def close(self):
            log.append((self.tag, "<close>"))
    ls, k = Dev("LS", IDN_350), Dev("K", "KEITHLEY INSTRUMENTS INC.,MODEL 6221,1,D04")
    rm = types.SimpleNamespace(list_resources=lambda: (), open_resource=lambda a: {
        m.LAKESHORE_350_ADDRESS: ls, m.KEITHLEY_6221_ADDRESS: k}[a])
    monkeypatch.setattr(m.pyvisa, "ResourceManager", lambda: rm)
    monkeypatch.setattr(m.time, "sleep", lambda s: None)
    monkeypatch.chdir(tmp_path)
    m.run_combined_measurement()
    w = [c for t, c in log if t == "LS"]
    i = w.index("RAMP 1,0,0")
    assert w[i:i + 5] == ["RAMP 1,0,0", "SETP 1,303.000", "RAMP 1,1,2", "SETP 1,310", "RANGE 1,4"]
    assert "RANGE 0" not in w and "RANGE 4" not in w and "RAMP 2" not in w
    end = log[log.index(("LS", "RANGE 1,4")) + 1:]
    assert end[0] == ("LS", "RANGE 1,0") and ("K", "SOUR:CLE:IMM") in end
    assert "nan" in (tmp_path / m.OUTPUT_FILENAME).read_text().splitlines()[1]
    # swapped addresses: nothing is written to either instrument
    log.clear()
    ls.idn = "LSCI,MODEL340,1,1"
    k.idn = IDN_350
    m.run_combined_measurement()
    assert not [c for _t, c in log if not c.startswith("<")]


# --------------------------------------------------------------- Memristor

@pytest.mark.parametrize("name", ["Sweep", "Endurance", "Retention"])
def test_memristor_refuses_other_keithleys_before_rst(name):
    m = _load(K + f"k2400/Memristor_{name}_K2400_GUI.py")
    assert m.is_k2400_idn(IDN_2400) and m.is_k2400_idn(IDN_2401)
    for bad in (IDN_2182, "KEITHLEY INSTRUMENTS INC.,MODEL 6221,1,D04", "ACME,2400,1,1", ""):
        assert not m.is_k2400_idn(bad)
        writes = []
        link = m.K2400Link("FAKE", sleep=lambda s: None)
        link.query = lambda c, _b=bad: _b
        link.write = lambda c, pace=True: writes.append(c)
        with pytest.raises(m.BusError):
            link.reset_and_identify()
        assert writes == []


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
