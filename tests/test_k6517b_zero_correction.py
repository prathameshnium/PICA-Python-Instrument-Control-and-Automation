"""Zero correction at Start in the eight K6517B programs that send it.

The lab 6517B (28 Dec 2026, 3 of 3 runs) refused :SYST:ZCOR:ACQ with -200 after
*RST, because no reading had been taken. The simulated meter below follows
that rule. Each program must take one reading first, and must not say
"Complete" if the meter did not accept the correction.
"""

import importlib.util
import os
import re
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
HR = os.path.join(ROOT, "pica", "keithley", "k6517b", "High_Resistance")
RT = ["RT_K6517B_CC34_T_Sensing_GUI.py", "RT_K6517B_L340_T_Control_GUI.py",
      "RT_K6517B_L340_T_Sensing_GUI.py", "RT_K6517B_L350_T_Control_GUI.py",
      "RT_K6517B_L350_T_Sensing_GUI.py"]
CLI = [os.path.join("Instrument_Control", n) for n in (
    "IV_K6517B_L350_T_Control_Instrument_Control.py", "IV_K6517B_Simple_Instrument_Control.py")]
ALL = ["IV_K6517B_GUI.py"] + RT + CLI


def load(rel):
    name = "zc_" + re.sub(r"\W", "_", rel)
    spec = importlib.util.spec_from_file_location(name, os.path.join(HR, rel))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Meter:
    """A 6517B after *RST: no reading yet, zero check on."""

    def __init__(self, read_fails=False):
        self.sent, self.errors, self.has_reading, self.cleared = [], [], False, 0
        self.timeout, self.waits = 20000, []
        self.read_fails = read_fails
        self.adapter = type("A", (), {})()
        self.adapter.connection = self

    def clear(self):
        self.cleared += 1

    def reset(self):
        self.sent.append("*RST")
        self.errors, self.has_reading = [], False

    def measure_resistance(self):
        self.sent.append("RES")

    def write(self, cmd):
        self.sent.append(cmd)
        if "ACQ" in cmd and not self.has_reading:
            self.errors.append('-200,"Execution error"')

    def ask(self, cmd):
        self.sent.append(cmd)
        self.waits.append(self.timeout)
        if cmd == ":READ?":
            if self.read_fails:
                raise TimeoutError("no reply")
            self.has_reading = True
            return "+9.910000E+37ZOHM,+0000303.770880secs,+00518RDNG#"
        if "ERR" in cmd.upper():
            reply = self.errors.pop(0) if self.errors else '0,"No Error"'
            if isinstance(reply, Exception):
                raise reply
            return reply
        raise AssertionError(cmd)


def block(rel):
    text = open(os.path.join(HR, rel), encoding="utf-8").read()
    a, b = "# --- K6517B ZERO CORRECTION BLOCK", "# --- END OF K6517B ZERO CORRECTION BLOCK"
    assert text.count(a) == text.count(b) == 1, rel
    return text[text.index(a):text.index(b)]


def test_the_block_is_the_same_everywhere_and_no_program_sends_acq_alone():
    assert len({block(rel) for rel in ALL}) == 1
    for rel in ALL:
        text = open(os.path.join(HR, rel), encoding="utf-8").read()
        assert text.count("ZCORrect:ACQuire") == 1, rel          # only in the block
        assert text.count("acquire_zero_correction(") == 2, rel  # defined and used
        assert len(re.findall(r"= zero_correction_problem\(", text)) == 1, rel


@pytest.mark.parametrize("rel", ALL)
def test_a_reading_comes_before_the_acquire_and_the_meter_accepts_it(rel, monkeypatch):
    m = load(rel)
    monkeypatch.setattr(m.time, "sleep", lambda s: None)
    meter = Meter()
    assert m.acquire_zero_correction(meter) == ""
    assert meter.sent == [":READ?", ":SYSTem:ZCORrect:ACQuire"]
    assert m.zero_correction_problem(meter) == ""
    assert meter.waits == [3000, 3000] and meter.timeout == 20000 and meter.cleared == 0


@pytest.mark.parametrize("rel", ALL)
def test_a_missed_reading_does_not_end_the_start_but_is_reported(rel, monkeypatch):
    m = load(rel)
    monkeypatch.setattr(m.time, "sleep", lambda s: None)
    meter = Meter(read_fails=True)
    missed = m.acquire_zero_correction(meter)
    assert meter.cleared == 1 and meter.timeout == 20000
    asked = len(meter.sent)
    assert "no reply" in m.zero_correction_problem(meter, missed)
    assert len(meter.sent) == asked             # a silent meter is not asked again


@pytest.mark.parametrize("rel", ALL)
@pytest.mark.parametrize("bad", [TimeoutError("late"), "+1.234567E-12", "+0.000000E+00", "0", "", "0.5",
                                 "+9.910000E+37ZOHM,+0000303.77secs,+00518RDNG#", "garbage"])
def test_an_odd_or_missing_error_reply_is_never_taken_as_good(rel, bad, monkeypatch):
    m = load(rel)
    monkeypatch.setattr(m.time, "sleep", lambda s: None)
    meter = Meter()
    meter.errors = [bad, '-200,"Execution error"']
    assert "error queue not read" in m.zero_correction_problem(meter)
    assert meter.cleared == (1 if isinstance(bad, Exception) else 0) and meter.timeout == 20000


def test_an_endless_error_queue_ends(monkeypatch):
    m = load(ALL[0])
    meter = Meter()
    meter.errors = ['-200,"Execution error"'] * 50
    assert m.zero_correction_problem(meter).count("-200") == 10


@pytest.mark.parametrize("rel", RT)
@pytest.mark.parametrize("fails", [False, True])
def test_the_program_says_complete_only_if_it_is(rel, fails, monkeypatch, capsys):
    m = load(rel)
    monkeypatch.setattr(m.time, "sleep", lambda s: None)
    backend_cls = next(c for c in vars(m).values()
                       if isinstance(c, type) and hasattr(c, "_perform_keithley_zero_check"))
    backend = object.__new__(backend_cls)
    backend.keithley = Meter(read_fails=fails)
    backend._perform_keithley_zero_check()
    out = capsys.readouterr().out
    assert ("Zero Correction Complete" in out) is not fails
    assert ("NOT confirmed" in out and "no reading" in out) is fails
    order = [c for c in backend.keithley.sent if "ERR" not in c.upper()]
    assert order == ["*RST", "RES", ":SYSTem:ZCHeck ON", ":READ?", ":SYSTem:ZCORrect:ACQuire",
                     ":SYSTem:ZCHeck OFF", ":SYSTem:ZCORrect ON"]
