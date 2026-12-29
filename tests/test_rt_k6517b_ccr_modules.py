"""
Tests for the Keithley 6517B side of the two high-resistance CCR modules:

  pica/keithley/k6517b/High_Resistance/RT_K6517B_CCR_T_Control_GUI.py
  pica/keithley/k6517b/High_Resistance/RT_K6517B_CCR_T_Sensing_GUI.py

The LS350 + LS340 CCR COMMON BLOCK is covered by test_ccr_modules.py; here
the 6517B helpers (outside the block) are run against a fake VISA session.
No Tk window is created.

Runs under pytest or as plain python: python tests/test_rt_k6517b_ccr_modules.py
"""

import importlib.util
import math
import os
import sys
import types

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

FILES = (
    "pica/keithley/k6517b/High_Resistance/RT_K6517B_CCR_T_Control_GUI.py",
    "pica/keithley/k6517b/High_Resistance/RT_K6517B_CCR_T_Sensing_GUI.py",
)
END = "# END OF CCR COMMON BLOCK"
HELPERS_START = "KEITHLEY6517B_ADDRESS_HINT"
HELPERS_END = "class _ToolTip"


def _read(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


def _load(rel):
    name = "k6517b_ccr_under_test_" + os.path.basename(rel)[:-3]
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, rel))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


MODS = [_load(rel) for rel in FILES]


class Fake6517B:
    def __init__(self, reading="+1.234500E+09OHMS,+0000012.34secs,+00001RDNG#",
                 fail_writes=()):
        self.writes = []
        self.reading = reading
        self.fail_writes = set(fail_writes)
        self.closed = False

    def write(self, cmd):
        if cmd in self.fail_writes:
            raise RuntimeError("bus error")
        self.writes.append(cmd)

    def query(self, cmd):
        self.writes.append(cmd)
        if cmd == ":READ?":
            return self.reading
        if cmd == ":SYST:ERR?":
            return '0,"No error"'
        if cmd == ":OUTP?":
            return "1" if "OUTP OFF" not in self.writes and "OUTP ON" in self.writes else "0"
        return ""

    def close(self):
        self.closed = True


def test_helpers_identical_in_both_modules():
    def part(rel):
        text = _read(rel).split(END, 1)[1]
        return text[text.index(HELPERS_START):text.index(HELPERS_END)]
    assert part(FILES[0]) == part(FILES[1])


def test_no_delta_leftovers_outside_common_block():
    for rel in FILES:
        gui = _read(rel).split(END, 1)[1]
        for word in ("6221", "2182", "SOUR:DELT", "validate_keithley_idn",
                     "validate_delta_params", "read_keithley_delta_voltage"):
            assert word not in gui, f"{rel}: {word}"
        # The common safe_shutdown speaks 6221 SCPI: never hand it the 6517B.
        assert "keithley=keithley" not in gui, rel
        assert "shutdown_6517b(" in gui, rel


def test_launch_paths_reach_pica_root():
    for rel, mod in zip(FILES, MODS):
        src = _read(rel)
        assert '"..", "..", "..", "utils"' in src and '"..", "..", "utils"' not in src.replace(
            '"..", "..", "..", "utils"', "")
        assert "resolve_logo_path" in src
        logo_path = mod._pica_logo_path()
        assert logo_path and os.path.isfile(logo_path), f"{rel}: {logo_path!r}"


def test_idn_check():
    def check(M, name):
        session = types.SimpleNamespace(query=lambda q: name, close=lambda: None)
        rm = types.SimpleNamespace(open_resource=lambda address: session)
        assert M.open_6517b(rm, "GPIB0::27::INSTR", 3000) == (session, name)
        assert session.read_termination == session.write_termination == "\n"

    for M in MODS:
        check(M, "KEITHLEY INSTRUMENTS INC.,MODEL 6517B,4096017,A13/700x")
        for bad in ("KEITHLEY INSTRUMENTS INC.,MODEL 6221,1,D04",
                    "LSCI,MODEL350,1,1", ""):
            try:
                check(M, bad)
            except RuntimeError as e:
                assert "6517B" in str(e)
            else:
                raise AssertionError(f"accepted {bad!r}")


def test_source_voltage_validation():
    M = MODS[0]
    for ok in (10.0, -10.0, 0.1, 100.0, -100.0):
        M.validate_6517b_source(ok)
    for bad in (0.0, 100.5, -250.0, math.nan, math.inf):
        try:
            M.validate_6517b_source(bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"accepted {bad}")


def test_setup_sequence_matches_pymeasure_modules():
    M = MODS[0]
    k = Fake6517B()
    sleeps = []
    M.setup_keithley_6517b(k, 10.0, sleep_fn=sleeps.append)
    w = [c for c in k.writes if not c.endswith("?")]
    assert w[0].startswith("*RST")
    assert (
        w.index(":SYST:ZCH ON")
        < w.index(":SYST:ZCOR OFF")
        < w.index(":INIT")
        < w.index(":SYST:ZCOR:ACQ")
        < w.index(":SYST:ZCH OFF")
        < w.index(":SYST:ZCOR ON")
    )
    assert ":SENS:CURR:NPLC 1" not in w
    assert w.index(":SYST:ZCOR ON") < w.index(":SOUR:VOLT:LEV 10") < w.index("OUTP ON")
    assert w[-1] == "OUTP ON"
    assert sleeps == [2, 1, 3, 1, 1]


def test_parse_reading():
    M = MODS[0]
    assert M.parse_6517b_reading("+1.234500E+09OHMS,+12.3secs,+1RDNG#") == 1.2345e9
    assert M.parse_6517b_reading("-4.5E+03") == -4.5e3
    assert math.isnan(M.parse_6517b_reading("+9.9E37OHMS,+1secs"))
    try:
        M.parse_6517b_reading("garbage")
    except ValueError:
        pass
    else:
        raise AssertionError("parsed garbage")


def test_read_resistance_queries_read():
    k = Fake6517B()
    assert MODS[1].read_6517b_resistance(k) == 1.2345e9
    assert k.writes == [":READ?"]


def test_shutdown_ramps_to_zero_then_off_even_on_errors():
    M = MODS[0]
    k = Fake6517B()
    assert M.shutdown_6517b(k, 30.0, sleep_fn=lambda s: None) == []
    levels = [float(c.split()[-1]) for c in k.writes if c.startswith(":SOUR:VOLT:LEV")]
    assert levels[0] < 30.0 and levels[-1] == 0.0 and levels == sorted(levels, reverse=True)
    assert "OUTP OFF" in k.writes and k.writes[-1] == ":SYST:ZCH ON"
    assert k.writes.index("OUTP OFF") < k.writes.index(":SYST:ZCH ON") and k.closed

    k = Fake6517B(fail_writes={":SOUR:VOLT:LEV 29"})
    probs = M.shutdown_6517b(k, 30.0, sleep_fn=lambda s: None)
    assert any("ramp" in p for p in probs)
    assert "OUTP OFF" in k.writes and k.closed
    assert M.shutdown_6517b(None) == []


def test_passive_module_never_enables_heaters():
    gui = _read(FILES[1]).split(END, 1)[1]
    for forbidden in ("start_ramp(", "start_ramp_single(", ".handover(",
                      ".set_pid(", ".send_output_settings("):
        assert forbidden not in gui, forbidden


if __name__ == "__main__":
    failures = 0
    for _name, _fn in sorted(globals().items()):
        if _name.startswith("test_") and callable(_fn):
            try:
                _fn()
                print("PASS", _name)
            except Exception as exc:  # noqa: BLE001
                failures += 1
                print("FAIL", _name, "-", exc)
    sys.exit(1 if failures else 0)
