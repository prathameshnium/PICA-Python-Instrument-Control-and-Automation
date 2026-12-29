"""PICA runs with PyMeasure 0.15.0 (pinned) and with 0.10.0 (the lab PC).

What differs for PICA: 0.10 asks the ADAPTER for the preprocess_reply hook, 0.15
the instrument; 0.10 adapters have no close(); and the 0.10 error check reads
twice after a short reply. The old kind is imitated here, so both are tested whichever version is installed.
"""
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_meter_reply_faults as F  # noqa: E402

PROGRAMS = sorted(p for p in (ROOT / "pica").rglob("*.py")
                  if "from pymeasure.instruments" in p.read_text(encoding="utf-8-sig"))
IDS = [p.stem for p in PROGRAMS]
START = "# --- PYMEASURE 0.10 BLOCK"
END = "# --- END OF PYMEASURE 0.10 BLOCK ---"
OHMS = F.K65 + [F.CC34, F.IV65]
GOOD_A = F.GOOD.replace("NOHM", "NADC")


def block(path):
    text = path.read_text(encoding="utf-8-sig")
    assert text.count(START) == text.count(END) == 1, path.name
    return text[text.index(START):text.index(END)]


def test_the_block_is_the_same_everywhere():
    assert len(PROGRAMS) == 32
    assert len({block(p) for p in PROGRAMS}) == 1


@pytest.mark.parametrize("path", PROGRAMS, ids=IDS)
def test_the_block_stands_outside_the_shared_ccr_block(path):
    text = path.read_text(encoding="utf-8-sig")
    if "# CCR COMMON BLOCK" in text:
        assert text.index(END) < text.index("# CCR COMMON BLOCK")


class Session:
    closed = 0

    def close(self):
        self.closed += 1


def run_block(monkeypatch, adapter_class):
    import pymeasure.adapters
    from pymeasure.instruments.keithley import Keithley2400, Keithley6517B
    for cls in (Keithley2400, Keithley6517B):       # put back after the test
        monkeypatch.setattr(cls, "check_errors", cls.check_errors)
    monkeypatch.setattr(pymeasure.adapters, "Adapter", adapter_class)
    exec(block(PROGRAMS[0]), {})


def test_an_old_adapter_gets_a_close(monkeypatch):
    class Old:
        connection = None
    run_block(monkeypatch, Old)
    a = Old()
    a.close()                       # never opened: nothing to close
    a.connection = Session()
    a.close()
    assert a.connection.closed == 1
    first = Old.close
    run_block(monkeypatch, Old)     # a second program in the same Python
    assert Old.close is first


def test_a_new_adapter_keeps_its_own_close(monkeypatch):
    class New:
        def close(self):
            return "its own"
    own = New.close
    run_block(monkeypatch, New)
    assert New.close is own


class Replies:
    def __init__(self, *replies):
        self.replies, self.asked = list(replies), []

    def values(self, command):
        self.asked.append(command)
        out = []
        for part in self.replies.pop(0).split(","):
            try:
                out.append(float(part))
            except ValueError:
                out.append(part)
        return out


def test_the_old_error_check_becomes_the_one_of_0_15(monkeypatch):
    from pymeasure.instruments.keithley import Keithley2400, Keithley6517B

    class Old:
        connection = None
    run_block(monkeypatch, Old)
    for check in (Keithley2400.check_errors, Keithley6517B.check_errors):
        k = Replies('+0,"No error"', "never read")
        assert check(k) == [] and k.asked == ["SYST:ERR?"]
        k = Replies('-200,"Execution error"', '0,"No error"', "never read")
        assert len(check(k)) == 1 and len(k.asked) == 2
        for bad in ("", "garbage", "ERR,BAD", F.GOOD):       # one question, no second read, no loop
            k = Replies(bad, "never read")
            with pytest.raises(ValueError):
                check(k)
            assert len(k.asked) == 1


def test_a_new_pymeasure_keeps_its_own_error_check(monkeypatch):
    from pymeasure.instruments.keithley import Keithley2400, Keithley6517B

    class New:
        close = None
    own = Keithley2400.check_errors, Keithley6517B.check_errors
    run_block(monkeypatch, New)
    assert (Keithley2400.check_errors, Keithley6517B.check_errors) == own


def test_no_pymeasure_is_no_crash():
    code = "import sys\nsys.modules['pymeasure'] = None\n" + block(PROGRAMS[0])
    assert subprocess.run([sys.executable, "-c", code], timeout=60).returncode == 0


class OldAdapter:
    """As in PyMeasure 0.10: only its own preprocess_reply is asked."""

    def __init__(self, meter):
        self.connection, self.preprocess_reply = meter, None

    def values(self, command):
        reply = str(self.connection.query(command)).strip()
        if callable(self.preprocess_reply):
            reply = self.preprocess_reply(reply)
        return reply.split(",")


class OldK6517B:
    def __init__(self, meter):
        self.adapter = OldAdapter(meter)

    def _get(self, command):
        vals = self.adapter.values(command)
        m = re.fullmatch(r"([+\-0-9E.]+)[A-Z]{4}", vals[0] if len(vals) > 1 else float(vals[0]))
        return float(m.group(1)) if m else None

    resistance = property(lambda self: self._get(":READ?"))
    current = property(lambda self: self._get(":MEAS?"))


def backend(rel, monkeypatch):
    mod, clock = F._load65(rel, monkeypatch)
    names = ("Combined_Backend", "Keithley6517B_Backend")
    cls = next((getattr(mod, n) for n in names if hasattr(mod, n)), None) or next(
        v for v in vars(mod).values() if isinstance(v, type) and hasattr(v, "_read_current"))
    return object.__new__(cls), clock


@pytest.mark.parametrize("make", [OldK6517B, F.k6517b], ids=["0.10-style", "installed"])
@pytest.mark.parametrize("rel", OHMS + F.PYRO, ids=lambda r: Path(r).stem)
def test_a_reading_in_the_wrong_unit_is_refused(rel, make, monkeypatch):
    b, clock = backend(rel, monkeypatch)
    pyro = rel in F.PYRO
    read = b._read_current if pyro else b._read_resistance
    good = GOOD_A if pyro else F.GOOD
    wrong = [F.GOOD.replace("NOHM", "NVDC"), F.GOOD if pyro else GOOD_A]

    def answer(text):
        b.keithley = make(F.Source(clock, reading=text))
        try:
            return read()
        finally:            # the hook is gone again, on both
            assert b.keithley.adapter.preprocess_reply is None
            assert b.keithley.preprocess_reply is None
    assert answer(good) == 2e9
    assert answer(F.OVERFLOW) != answer(F.OVERFLOW)          # nan
    for text in wrong:
        with pytest.raises(ValueError, match="any more"):
            answer(text)
    for text in F.DAMAGED:
        with pytest.raises(ValueError):
            answer(text)
