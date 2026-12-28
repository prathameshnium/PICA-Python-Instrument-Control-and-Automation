"""An old reply left in the K2400 must not answer the next question.

The lab 2400 (firmware C20, 28 Dec 2026) keeps unread replies, also when the
link is closed and opened again; a device clear drops them. The simulated
instrument below does the same.
"""

import ast
import glob
import importlib.util
import os
import re
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
KEITHLEY = os.path.join(ROOT, "pica", "keithley")
IDN = "KEITHLEY INSTRUMENTS INC.,MODEL 2400,0793497,C20   Jun 30 2000 17:54:44/A02  /H/H"
A, B = "# --- K2400 OLD REPLY BLOCK", "# --- END OF K2400 OLD REPLY BLOCK"
ALL = sorted(
    os.path.relpath(f, KEITHLEY) for d in ("k2400", "k2400_2182")
    for f in glob.glob(os.path.join(KEITHLEY, d, "**", "*K2400*.py"), recursive=True))


def read(rel):
    with open(os.path.join(KEITHLEY, rel), encoding="utf-8") as fh:
        return fh.read()


OPENERS = [r for r in ALL if "def open_k2400_checked(" in read(r) or "def connect_k2400(" in read(r)]
MEMRISTOR = [r for r in ALL if "Memristor" in r]


class Sim2400:
    """Replies wait in a queue until they are read or a device clear comes."""

    def __init__(self, waiting=()):
        self.queue, self.clears, self.dead = list(waiting), 0, False
        self.timeout = 5000

    def clear(self):
        self.clears += 1
        assert self.timeout == 1000              # a dead link must not hold up the program
        self.queue = []

    def write(self, cmd):
        pass

    def query(self, cmd):
        if self.dead:
            raise TimeoutError(cmd)
        self.queue.append(IDN if cmd == "*IDN?" else "answer to " + cmd)
        return self.queue.pop(0)

    ask = query

    def close(self):
        pass


class Driver(Sim2400):
    """The pymeasure object around it."""

    def __init__(self, waiting=()):
        super().__init__(waiting)
        self.adapter = type("Adapter", (), {"connection": self, "close": lambda s: None})()

    @property
    def id(self):
        return self.query("*IDN?")


def load(rel):
    spec = importlib.util.spec_from_file_location("old_" + re.sub(r"\W", "_", rel), os.path.join(KEITHLEY, rel))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_every_k2400_program_has_the_same_block():
    assert len(ALL) == 22 and len(OPENERS) == 18 and len(MEMRISTOR) == 3
    blocks = set()
    for rel in ALL:
        text = read(rel)
        assert text.count(A) == text.count(B) == 1, rel
        blocks.add(text[text.index(A):text.index(B)])
        ast.parse(text)
    assert len(blocks) == 1


def opener(module):
    return getattr(module, "open_k2400_checked", None) or module.connect_k2400


@pytest.mark.parametrize("rel", OPENERS)
@pytest.mark.parametrize("waiting", [[], ['0,"No error"'], ["1"], [IDN], [IDN, "CURR"],
                                     ["+1.002487E+00,+1.765999E-09,+9.910000E+37,+3.5E+03,+3.9E+04"]])
def test_start_gets_a_clean_2400_whatever_was_left_in_it(rel, waiting, monkeypatch):
    m = load(rel)
    monkeypatch.setattr(m.time, "sleep", lambda s: None)
    dev = Driver(waiting)
    monkeypatch.setattr(m, "Keithley2400", lambda address: dev, raising=False)
    got, idn = opener(m)("GPIB0::24::INSTR")
    assert got is dev and idn == IDN
    assert dev.query(":OUTP?") == "answer to :OUTP?" and dev.timeout == 5000


@pytest.mark.parametrize("rel", OPENERS)
def test_another_instrument_gets_no_device_clear(rel, monkeypatch):
    m = load(rel)
    for idn in ("LSCI,MODEL340,340219,111196", "KEITHLEY INSTRUMENTS INC.,MODEL 6221,4498745,D04",
                "ALPHA Analyzer, Novocontrol Technologies, 6.25_200", "CURR", "+295.430", "128"):
        dev = Driver()
        dev.query = lambda cmd, idn=idn: idn
        monkeypatch.setattr(m, "Keithley2400", lambda address, dev=dev: dev, raising=False)
        with pytest.raises(RuntimeError):
            opener(m)("GPIB0::19::INSTR")
        assert dev.clears == 0, idn


@pytest.mark.parametrize("rel", [r for r in ALL if os.path.basename(r) in (
    "IV_K2400_GUI.py", "IV_K2400_K2182_GUI.py")])
def test_a_late_0_a_is_not_taken_for_output_off(rel, monkeypatch):
    """At 0 A: the ramp's question times out, OUTPUT OFF does not get through."""
    m = load(rel)
    monkeypatch.setattr(m.time, "sleep", lambda s: None)

    class Dev(Driver):
        def shutdown(self):
            self.queue.append("0.000000E+00")            # :SOUR:CURR?, came late
            raise TimeoutError(":SOUR:CURR?")

        def write(self, cmd):
            raise TimeoutError(cmd)

        def query(self, cmd):
            self.queue.append("1")                       # the output is ON
            return self.queue.pop(0)
        ask = query
    cls = next(c for c in vars(m).values() if isinstance(c, type) and "shutdown" in vars(c)
               and "set_current" in vars(c))
    b = object.__new__(cls)
    b.keithley = b.k2400 = Dev()
    b.k2182 = None
    b.shutdown()
    assert b.off_problem, "the output is ON but the program says it is off"

    class NoSecondClear(Dev):
        def clear(self):
            if self.clears:
                raise TimeoutError("viClear")
            super().clear()
    b.keithley = b.k2400 = NoSecondClear()
    b.shutdown()                                         # OUTP? gets the old 0 A
    assert "device clear failed" in b.off_problem
    # The same if OUTPUT OFF was sent but the 2400 did not act on it.
    NoSecondClear.write = lambda self, cmd: None
    b.keithley = b.k2400 = NoSecondClear()
    b.shutdown()
    assert "device clear failed" in b.off_problem


@pytest.mark.parametrize("rel", ALL)
def test_the_clear_says_whether_it_got_through(rel, monkeypatch):
    m = load(rel)
    monkeypatch.setattr(m.time, "sleep", lambda s: None)
    dev = Sim2400(["1"])
    assert m.drop_k2400_reply(dev) is True and dev.queue == []

    def dead():
        raise TimeoutError("viClear")
    dev.clear = dead
    assert m.drop_k2400_reply(dev) is False and dev.timeout == 5000


SOURCE_CHECK = [r for r in ALL if "def source_check():" in read(r)]


def test_the_source_check_of_the_2182_programs_drops_old_replies_first():
    assert len(SOURCE_CHECK) == 4
    for rel in SOURCE_CHECK:
        assert re.search(r"def source_check\(\):\n +if not drop_k2400_reply\(b\.k2400\):.*\n +raise LinkDown\(.*\n +source_is_on\(b\.k2400\.ask",
                         read(rel)), rel
    ccr = [r for r in ALL if "K2182_CCR" in r]
    assert len(ccr) == 2
    for rel in ccr:
        assert re.search(r"if not drop_k2400_reply\(keithley\):.*\n +raise ConnectionError\(\n.*\n +if float\(keithley\.ask\(\":OUTP\?\"\)\) == 0:", read(rel)), rel


def test_the_ccr_programs_without_a_2182_clear_before_the_first_reading_after_a_miss():
    ccr = [r for r in ALL if os.path.basename(r).startswith("RT_K2400_CCR_")]
    assert len(ccr) == 2
    for rel in ccr:
        assert re.search(r"if \(\(k_misses or k_comp_unknown\)\n +and not drop_k2400_reply\(keithley\)\):\n"
                         r" +raise ConnectionError\(\n.*\n +voltage = read_k2400_voltage\(keithley\)", read(rel)), rel


def test_direct_control_connects_past_an_old_reply(monkeypatch):
    m = load(os.path.join("k2400", "K2400_DirectControl_GUI.py"))
    monkeypatch.setattr(m.time, "sleep", lambda s: None)
    cls = next(c for c in vars(m).values() if isinstance(c, type) and "in_compliance" in vars(c)
               and "_query" in vars(c))
    b = object.__new__(cls)
    dev = Sim2400(['0,"No error"'])
    b.rm = type("RM", (), {"open_resource": lambda self, a: dev})()
    assert b.connect("GPIB0::24::INSTR") == IDN and dev.clears == 1 and dev.queue == []


def test_the_ccr_check_button_leaves_nothing_in_the_2400():
    ccr = [r for r in ALL if "_CCR_" in r]
    assert len(ccr) == 4
    for rel in ccr:
        assert re.search(r"validate_k2400_idn\(k_idn\)\n +drop_k2400_reply\(keithley\)", read(rel)), rel


TRIP = [r for r in ALL if "drop_k2400_reply(self.k2400)\n            return False" in read(r)]


def test_the_compliance_question_clears_after_a_miss():
    # The other four (RT_K2400 L340 / L350) clear with their own _drop_late_reply().
    names = {os.path.basename(r) for r in TRIP}
    assert {"RT_K2400_CC34_T_Sensing_GUI.py", "RT_K2400_K2182_CC34_T_Sensing_GUI.py",
            "RT_K2400_K2182_L340_T_Control_GUI.py", "RT_K2400_K2182_L340_T_Sensing_GUI.py",
            "RT_K2400_K2182_L350_T_Sensing_GUI.py", "RT_K2400_K2182_T_Control_GUI.py"} <= names


@pytest.mark.parametrize("rel", MEMRISTOR)
def test_memristor_link_drops_an_old_reply_at_start_and_reconnect(rel, monkeypatch):
    m = load(rel)
    link_cls = next(c for c in vars(m).values() if isinstance(c, type) and "identify" in vars(c)
                    and "reconnect" in vars(c))
    monkeypatch.setattr(m.time, "sleep", lambda s: None)
    link = object.__new__(link_cls)
    link.inst = Sim2400(["+1.0E+00,+1.0E-09", "1"])
    assert link.identify() == IDN
    assert link.query(":OUTP?") == "answer to :OUTP?"
    other = Sim2400()
    other.query = lambda cmd: "LSCI,MODEL350,LSA2FKB,1.7"
    link.inst = other
    link.identify()
    assert other.clears == 0

    # Start with another instrument at the address: it is closed untouched, so
    # the switch-off at the end of the run cannot write to it.
    other.write = lambda cmd: pytest.fail(f"{cmd} was sent to another instrument")
    with pytest.raises(m.BusError):
        link.reset_and_identify()
    assert link.inst is None
    # No *IDN? text at all: it may be a 2400, so the switch-off is still tried.
    link.inst = Sim2400()
    link.inst.query = lambda cmd: "1"
    with pytest.raises(m.BusError):
        link.reset_and_identify()
    assert link.inst is not None


def test_direct_control_clears_after_a_missed_answer(monkeypatch):
    m = load(os.path.join("k2400", "K2400_DirectControl_GUI.py"))
    monkeypatch.setattr(m.time, "sleep", lambda s: None)
    backend_cls = next(c for c in vars(m).values() if isinstance(c, type) and "in_compliance" in vars(c)
                       and "_query" in vars(c))
    b = object.__new__(backend_cls)
    b.instrument = Sim2400()
    b.instrument.dead = True
    with pytest.raises(TimeoutError):
        b._query(":READ?")
    assert b.instrument.clears == 1 and b.instrument.timeout == 5000
