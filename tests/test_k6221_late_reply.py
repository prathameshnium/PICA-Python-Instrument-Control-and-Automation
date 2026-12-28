"""After a missed answer of the 6221 the late one is dropped (device clear),
but only where no sweep or Delta runs: a clear changes no setting and puts the
6221 into idle (6221 manual p. 8-4 and section 12)."""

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


def _read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def _files(*folders):
    return sorted(f for d in folders for f in glob.glob(os.path.join(ROOT, "pica", *d.split("/"), "*.py")))


DC = [f for f in _files("keithley/k6221_2182") if "def k6221_compliance_tripped(" in _read(f)]
AC = [f for f in _files("keithley/k6221_k197a", "lockin/sr830")
      if re.search(r"if attempt: +# drop a late reply", _read(f))]


def _id(path):
    return os.path.basename(path)[:-3]


def load(path):
    spec = importlib.util.spec_from_file_location("late_" + _id(path), path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class K6221:
    timeout = 25000

    def __init__(self, misses):
        self.misses, self.log = misses, []

    def write(self, cmd):
        self.log.append(cmd)

    def clear(self):
        self.log.append("<clear>")
        assert self.timeout == 1000              # a dead link must not hold up the run

    def query(self, cmd):
        self.log.append(cmd)
        if self.misses:
            self.misses -= 1
            raise TimeoutError(cmd)
        return "8\n" if "COND" in cmd else "0\n"


def test_the_expected_programs_are_covered():
    assert len(DC) == 9 and len(AC) == 15


@pytest.mark.parametrize("path", DC, ids=_id)
def test_compliance_question(path, monkeypatch):
    m = load(path)
    monkeypatch.setattr(m.time, "sleep", lambda s: None)
    good = K6221(0)
    assert m.k6221_compliance_tripped(good) is True and "<clear>" not in good.log
    late = K6221(1)
    assert m.k6221_compliance_tripped(late) is None and late.log[-1] == "<clear>"
    assert late.timeout == 25000


@pytest.mark.parametrize("path", AC, ids=_id)
def test_output_off_clears_only_before_the_second_try(path, monkeypatch):
    m = load(path)
    monkeypatch.setattr(m.time, "sleep", lambda s: None)
    cls = next(c for c in vars(m).values() if isinstance(c, type) and "output_off" in vars(c))
    for misses, clears in ((0, 0), (1, 1)):
        b = object.__new__(cls)
        b.instrument = K6221(misses)
        assert b.output_off() is True and b.output_off_verified
        assert b.instrument.log.count("<clear>") == clears
        assert b.instrument.log[-2:] == ["OUTP OFF", "OUTP?"] and b.instrument.timeout == 25000
