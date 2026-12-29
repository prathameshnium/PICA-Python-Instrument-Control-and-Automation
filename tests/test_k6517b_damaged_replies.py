"""29 Dec 2026: the lab 6517B sent characters twice while the link was opened
without a line feed as terminator. A damaged reply is never a name, never a
value; a source that is off is seen before the first point; and no device clear
is sent while the source is on. Simulated instruments."""
import os
import random
import re
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_ccr_dead_bus_shutdown as D  # noqa: E402
import test_link_retry as L  # noqa: E402
import test_meter_reply_faults as F  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
K65 = ROOT / "pica/keithley/k6517b"
START, END = "# --- K6517B REPLY BLOCK", "# --- END OF K6517B REPLY BLOCK ---"
GUIS = sorted(p for p in K65.rglob("*_GUI.py"))
CCR = [p for p in GUIS if "_CCR_" in p.name]
PYM = [p for p in GUIS if p not in CCR]
SCRIPTS = sorted(p for p in K65.rglob("*Instrument_Control.py") if "Keithley6517B(" in p.read_text(encoding="utf-8"))
NAME = "KEITHLEY INSTRUMENTS INC.,MODEL 6517B,1234567,A14/700x"
VOLTAGE_PROGRAMS = [p for p in PYM if "Pyroelectric_" not in p.name]


def stem(p):
    return p.stem


def rel(p):
    return p.relative_to(ROOT).as_posix()


def text(p):
    return p.read_text(encoding="utf-8-sig")


def block(p):
    s = text(p)
    assert s.count(START) == s.count(END) == 1, p.name
    return s[s.index(START):s.index(END)]


def ns():
    import time
    space = {"re": re, "time": types.SimpleNamespace(sleep=lambda s: None, time=time.time)}
    exec(block(GUIS[0]), space)
    return types.SimpleNamespace(**space)


def doubled(reply, seed=1):
    """Each character once or twice, as in the lab; never an intact reply."""
    rng = random.Random(seed)
    return reply[0] * 2 + "".join(c * rng.choice((1, 2)) for c in reply[1:])


def test_the_block_is_the_same_in_the_eleven_programs():
    assert len(GUIS) == 11 and len(SCRIPTS) == 5
    assert len({block(p) for p in GUIS}) == 1


@pytest.mark.parametrize("p", PYM + SCRIPTS, ids=stem)
def test_the_6517b_is_opened_with_a_line_feed_at_both_ends(p):
    s = text(p)
    calls = re.findall(r"= Keithley6517B\((.*?)\)\n", s, flags=re.S)
    assert len(calls) == 1
    assert "**K6517B_LINE_END" in calls[0] or (
        "read_termination='\\n'" in calls[0] and "write_termination='\\n'" in calls[0])
    assert '"6517" not in' not in s


# Damaged names (serial number changed) and readings from the lab logs of 29 Dec 2026.
LAB_NAMES = [
    "KEEITTHLEEYY IINSSTRUMMENTTSS  INC.,MMODEL 66517B,41234567,AA114//7700x",
    "KKEEITHHLLEYY  INNSTTRUMEENTS  INC.,,MODDEL 65117BB,123345567,A14/7000x",
    "KEEITTHLEYY INNSTRRUMENTTS IINC.,MODEEL 665117B,112344567,A114/7700x",
    "KKEITHLEY INSTRUMENTS INC.,MODEL 6517B,1234567,A14/700x",
    "KKEITHHLLEEY INSTTRRUUMMEENNTSS IINNCC..,,MODEL 651177BB,1222334556677,,AA144//700x",
]
LAB_READINGS = ["++9.9E37", "++22.880991334E++009", "++22.976139E+009", "++22.644167E+09", "+1.881416E++04",
                "+3.7708545E++09", "+1.211293E++099", "00.00000000EE+00"]
# These are numbers all the same, and were saved as data on 24 Dec 2026.
VALID_LOOKING = ["+5.437000E+033", "+5.3395000E+03", "+5.437000E+03NOOHM", "+5.437000E+03NNOHM"]


@pytest.mark.parametrize("name", LAB_NAMES)
def test_a_damaged_name_is_refused_and_not_called_a_wrong_address(name):
    got, problem = ns().name_6517b(lambda: name)
    assert got == name and "replies arrive damaged" in problem and "address is right" in problem


def test_a_name_that_changes_between_answers_is_refused():
    answers = iter([NAME, NAME, NAME.replace("1234567", "12234567")])
    assert "arrive damaged" in ns().name_6517b(lambda: next(answers))[1]


@pytest.mark.parametrize("name", ["LSCI,MODEL350,LSA0000,1.7", "KEITHLEY INSTRUMENTS INC.,MODEL 2400,1,C30", "", None])
def test_another_instrument_is_called_another_instrument(name):
    assert "not a Keithley 6517B" in ns().name_6517b(lambda: name)[1]


@pytest.mark.parametrize("name", [NAME, NAME + " ", NAME.replace("6517B", "6517A"), NAME.replace("6517B", "6517")])
def test_a_clean_name_is_accepted(name):
    assert ns().name_6517b(lambda: name) == (name.strip(), "")


@pytest.mark.parametrize("reply", LAB_READINGS + VALID_LOOKING)
def test_a_damaged_reading_is_never_a_value(reply):
    with pytest.raises(ValueError, match="not a 6517B reading"):
        ns().check_6517b_reading(reply + ",+0125750.208000secs,+00507RDNG#")


@pytest.mark.parametrize("reply", [
    # Every form in the lab logs of 28 Dec 2026, and the overflow (manual p. 11-59).
    "+9.910000E+37ZADC", "+9.910000E+37ZOHM", "+9.910000E+37ZVDC", "+0.000000E+00NOHM",
    "-0000.059E-09NADC", "-00.21081E+00NVDC", "+2.644167E+09NOHM", "+9.9E37", "-9.9E37", "+2.644167E+09OOHM"])
def test_every_real_reading_is_accepted(reply):
    ns().check_6517b_reading(reply + ",+0125750.208000secs,+00507RDNG#\n")


def test_any_doubled_reading_is_refused_unless_its_value_is_the_same():
    """Every way to double one character of a real reading."""
    check = ns().check_6517b_reading
    for good in ("+5.431234E+03NOHM", "-0000.059E-09NADC", "-00.21081E+00NVDC"):
        for i in range(len(good)):
            with pytest.raises(ValueError):
                check(good[:i] + good[i] + good[i:])


# ------------------------------------------------ real programs, simulated 6517B

class Meter(F.Source):
    """clear_kills: a device clear switches the source off, as seen in the lab."""

    def __init__(self, clock, damage=None, clear_kills=False, stays_off=False, **kw):
        super().__init__(clock, idn=NAME, **kw)
        self.damage, self.clear_kills, self.stays_off, self.opened_with = damage, clear_kills, stays_off, {}
        self.trace = []

    def write(self, cmd, **kw):
        super().write(cmd, **kw)
        self.trace.append((cmd, self.replies[":OUTP?"], self.replies[":SOUR:VOLT?"]))
        if self.stays_off:
            self.replies["OUTP?"] = self.replies[":OUTP?"] = "0"

    def read(self, **kw):
        reply = super().read(**kw)
        bad = self.damage == "always" or (
            self.damage == "no line feed" and self.opened_with.get("read_termination") != "\n")
        return doubled(reply, len(self.sent)) if bad else reply

    def clear(self):
        self.trace.append(("<clear>", self.replies[":OUTP?"], self.replies[":SOUR:VOLT?"]))
        super().clear()
        if self.clear_kills:
            self.replies["OUTP?"] = self.replies[":OUTP?"] = "0"


def start(p, monkeypatch, volts=20.0, **meter_kw):
    mod, clock = F._load65(rel(p), monkeypatch)
    meter = Meter(clock, **meter_kw)

    def driver(address, **kw):
        meter.opened_with = kw
        return F.k6517b(meter)
    monkeypatch.setattr(mod, "Keithley6517B", driver)
    for name in ("Lakeshore340_Backend", "Lakeshore350_Backend", "Cryocon34_Backend"):
        if hasattr(mod, name):
            ls = F.MagicMock(MAX_CURRENT_CODES={})
            ls.return_value.prepare_loop.return_value = {"sp_limit": 400.0, "max_current": 3, "max_range": 5}
            monkeypatch.setattr(mod, name, ls)
    b = (getattr(mod, "Combined_Backend", None) or mod.Keithley6517B_Backend)()
    params = dict(keithley_visa="K", lakeshore_visa="L", cryocon_visa="C", source_voltage=volts, voltage=volts,
                  max_abs_voltage=volts, delay=0, input="A", sensor="A", start_temp=100.0, end_temp=200.0, rate=1.0,
                  cutoff=250.0, safety_cutoff=250.0)

    def go():
        b.initialize_instruments(params)
        if hasattr(b, "set_voltage"):
            b.set_voltage(volts)
        return b
    return mod, meter, b, go


@pytest.mark.parametrize("p", VOLTAGE_PROGRAMS, ids=stem)
def test_the_lab_fault_is_gone(p, monkeypatch):
    mod, meter, b, go = start(p, monkeypatch, damage="no line feed")
    go()
    assert float(meter.replies[":SOUR:VOLT?"]) == 20.0 and meter.replies[":OUTP?"] == "1"
    if hasattr(b, "_read_resistance"):
        assert b._read_resistance() == 2e9
    b.close_instruments()
    assert meter.replies[":OUTP?"] == "0"


@pytest.mark.parametrize("p", VOLTAGE_PROGRAMS, ids=stem)
def test_a_bus_that_damages_everything_is_refused_before_any_setting(p, monkeypatch):
    mod, meter, b, go = start(p, monkeypatch, damage="always")
    with pytest.raises(ConnectionError, match="arrive damaged"):
        go()
    assert set(meter.sent) == {"*IDN?"} and b.keithley is None


@pytest.mark.parametrize("p", VOLTAGE_PROGRAMS, ids=stem)
def test_a_source_that_stays_off_is_refused_at_0_volts(p, monkeypatch):
    mod, meter, b, go = start(p, monkeypatch, stays_off=True)
    with pytest.raises(ConnectionError, match="output is OFF"):
        go()
    assert {float(v) for _c, _on, v in meter.trace} == {0.0} and meter.asked[":OUTP?"] >= 3


@pytest.mark.parametrize("p", VOLTAGE_PROGRAMS, ids=stem)
def test_a_source_that_needs_a_moment_is_not_refused(p, monkeypatch):
    """The first answer after OUTPUT ON is still 0."""
    mod, meter, b, go = start(p, monkeypatch, bad={(":OUTP?", 1): "0"})
    go()
    assert float(meter.replies[":SOUR:VOLT?"]) == 20.0


def test_poling_knows_that_the_source_is_on_when_the_check_fails(monkeypatch):
    p = next(p for p in PYM if p.name.startswith("Polling"))
    mod, meter, b, go = start(p, monkeypatch, bad={(":OUTP?", n): "11" for n in range(1, 5)})
    with pytest.raises(ValueError, match="was answered with"):
        go()
    assert b._source_enabled and meter.replies[":OUTP?"] == "1"
    assert b.close_instruments()[0] and meter.replies[":OUTP?"] == "0"


@pytest.mark.parametrize("p", VOLTAGE_PROGRAMS, ids=stem)
@pytest.mark.parametrize("volts", [5.0, 10.0, 20.0, -20.0])
def test_the_voltage_is_ramped_down_before_the_device_clear(volts, p, monkeypatch):
    mod, meter, b, go = start(p, monkeypatch, volts, clear_kills=True)
    go()
    if hasattr(b, "measure_at_voltage"):
        assert b.measure_at_voltage(volts, 0)[2] == volts
    b.close_instruments()
    assert getattr(b, "last_shutdown_confirmed", True)
    assert all(float(v) == 0 for cmd, on, v in meter.trace if cmd == "<clear>" and on == "1"), meter.trace
    assert meter.replies[":OUTP?"] == "0"
    assert not [e for e in getattr(b, "_last_shutdown_errors", []) if "Keithley" in e]


@pytest.mark.parametrize("p", VOLTAGE_PROGRAMS, ids=stem)
def test_a_damaged_source_voltage_does_not_stop_the_switch_off(p, monkeypatch):
    """The reply of 29 Dec 2026 on which PyMeasure's shutdown() broke off."""
    mod, meter, b, go = start(p, monkeypatch)
    go()
    meter.bad = {(":SOUR:VOLT?", n): "00.00000000EE+00" for n in range(1, 500)}
    b.close_instruments()
    assert meter.replies[":OUTP?"] == "0" and float(meter.replies[":SOUR:VOLT?"]) == 0


@pytest.mark.parametrize("r", F.K65, ids=L.ids)
def test_a_late_reading_does_not_cost_the_source(r, monkeypatch):
    """A device clear after it switched the source off and ended the run."""
    def kill(self):
        raise AssertionError("device clear while the source is on")
    monkeypatch.setattr(F.Meter, "clear", kill)
    run = F._k65_run(r, monkeypatch, {(":READ?", 4): "late", (":READ?", 9): "++22.644167E+09"})
    assert F._nans(run.ohms) == 2 and {v for v in run.ohms if v == v} == {2e9}, run.log


@pytest.mark.parametrize("p", CCR, ids=stem)
@pytest.mark.parametrize("damage", ["no line feed", "always"])
def test_ccr_programs_on_a_damaged_bus(p, damage, monkeypatch, tmp_path):
    real, write, sent = D.Session.query, D.Session.write, []

    def query(self, cmd):
        reply = real(self, cmd)
        if self.addr == D.SRC:
            sent.append(cmd)
        clean = damage != "always" and getattr(self, "read_termination", None) == "\n"
        return reply if self.addr != D.SRC or clean else doubled(reply, len(self.dev.log))
    monkeypatch.setattr(D.Session, "query", query)
    monkeypatch.setattr(D.Session, "write", lambda self, cmd: (
        sent.append(cmd) if self.addr == D.SRC else None, write(self, cmd))[1])
    if damage == "always":
        with pytest.raises(AssertionError) as no_run:          # the helper expects a run
            D.run_worker(rel(p), monkeypatch, tmp_path, ())
        assert "arrive damaged" in str(no_run.value) and "K6517B left as it was" in str(no_run.value)
        assert set(sent) == {"*IDN?"}, sent
    else:
        run = D.run_worker(rel(p), monkeypatch, tmp_path, ())
        ohms = L._ohms(tmp_path)
        assert ohms and {float(x) for x in ohms} == {1e-3}, (ohms, run.log)


def test_a_dead_6517b_holds_the_loop_for_one_long_timeout_only():
    asked, session = [], types.SimpleNamespace(timeout=25000)

    def ask(q):
        asked.append(session.timeout)
        raise OSError("VI_ERROR_TMO")

    def clear():
        asked.append(session.timeout)
        raise OSError("VI_ERROR_TMO")
    session.clear = clear
    with pytest.raises(OSError):
        ns().check_6517b_source(ask, session)
    assert asked == [25000, 2000] and session.timeout == 25000


@pytest.mark.parametrize("last, error", [("1", None), ("0", ConnectionError)])
def test_every_answer_to_the_source_question_is_looked_at(last, error):
    answers = ["11", "00", "", last]
    session = types.SimpleNamespace(timeout=2000, clear=lambda: pytest.fail("clear"), read=lambda: pytest.fail("read"))
    if error:
        with pytest.raises(error, match="output is OFF"):
            ns().check_6517b_source(lambda q: answers.pop(0), session)
    else:
        ns().check_6517b_source(lambda q: answers.pop(0), session)
    assert not answers


@pytest.mark.parametrize("p", PYM, ids=stem)
@pytest.mark.parametrize("reply, off", [("0", True), ("OFF", True), ("1", False), ("0.0000000E+00", False),
                                        ("00", False), ("", False), ("+2.6E+09NOHM", False)])
def test_only_a_plain_0_proves_that_the_output_is_off(p, reply, off):
    mod = L.load(rel(p))
    check = getattr(mod, "_readback_output_off", None) or mod.Keithley6517B_Backend._readback_output_off
    assert check(types.SimpleNamespace(ask=lambda q: reply)) is off


@pytest.mark.parametrize("p", CCR, ids=stem)
@pytest.mark.parametrize("stuck", [False, True])
def test_ccr_shutdown_with_a_late_reading_in_the_way(p, stuck, monkeypatch, tmp_path):
    mod, late, sent = D.S.load(rel(p)), ["+2.000000E+09NOHM,+0000012.5SECS,+00003RDNG#"], []

    class K:
        timeout = 2000

        def write(self, cmd):
            sent.append(cmd)

        def clear(self):
            sent.append("<clear>")
            late.clear()

        def query(self, cmd):
            late.append("1" if stuck or "OUTP OFF" not in sent else "0")
            return late.pop(0)

        def close(self):
            pass
    problems = mod.shutdown_6517b(K(), 20.0, sleep_fn=lambda s: None)
    assert bool(problems) is stuck and sent.index("OUTP OFF") < sent.index("<clear>"), (problems, sent)


@pytest.mark.parametrize("p", CCR, ids=stem)
def test_ccr_last_resort_opens_the_6517b_with_a_line_feed(p):
    call = re.search(r'PrimaryOff\(\s*"K6517B".*?termination=K6517B_LINE_END\["read_termination"\]\)', text(p), re.S)
    assert call and len(call.group(0)) < 400


@pytest.mark.parametrize("volts, reply, ok", [
    (0.05, "5.0000000E-02", True), (0.05, "5.0000000E-022", False), (100.0, "1.0000000E+02", True),
    (505.0, "5.0500000E+02", True), (505.0, "5.00500000E+02", False), (333.333, "3.3335000E+02", True),
    (-7.501, "-7.5000000E+00", True), (10.0, "NAN", False)])
def test_iv_source_voltage_read_back(volts, reply, ok, monkeypatch):
    p = next(p for p in PYM if p.name.startswith("IV_"))
    mod, meter, b, go = start(p, monkeypatch, volts)
    b.initialize_instruments(dict(keithley_visa="K", max_abs_voltage=abs(volts)))
    b.set_voltage(volts)
    meter.replies[":SOUR:VOLT?"] = reply
    if ok:
        assert b._read_point()[0] == float(reply)
    else:
        with pytest.raises(ValueError, match="source voltage"):
            b._read_point()


def test_iv_stop_during_the_retry_reads_nothing_more(monkeypatch):
    import threading
    p = next(p for p in PYM if p.name.startswith("IV_"))
    mod, meter, b, go = start(p, monkeypatch, bad={(":READ?", 1): "garbage"})
    # the first :READ? is the one of the zero correction, so make the second bad too
    meter.bad[(":READ?", 2)] = "garbage"
    go()
    stop, write = threading.Event(), meter.write

    def pressed(cmd, **kw):
        if cmd == ":OUTP?":
            stop.set()
        write(cmd, **kw)
    meter.write = pressed
    before = meter.asked[":READ?"]
    with pytest.raises(ValueError):
        b.get_measurement(stop_event=stop)
    assert meter.asked[":READ?"] == before + 1


def test_cryocon_program_checks_the_name_anew_at_every_start(monkeypatch):
    p = next(p for p in PYM if "CC34" in p.name)
    mod, meter, b, go = start(p, monkeypatch)
    go()
    b.close_instruments()
    meter.damage = "always"
    meter.sent.clear()
    with pytest.raises(ConnectionError, match="arrive damaged"):
        go()
    assert set(meter.sent) == {"*IDN?"}


class ScanSession:
    """Doubles characters until a line feed ends the replies."""
    read_termination = write_termination = None
    timeout = 0

    def __init__(self, name):
        self.name, self.asked = name, 0

    def query(self, cmd):
        self.asked += 1
        return self.name if self.read_termination == "\n" or "6517" not in self.name else LAB_NAMES[1]

    def close(self):
        pass


@pytest.mark.parametrize("scan", ["cryocon program", "visa scanner"])
def test_a_scan_shows_the_clean_name_and_leaves_others_alone(scan):
    def ask(session):
        if scan == "visa scanner":
            return L.load("pica/utils/VISA_Instrument_Scanner_GUI.py")._query_idn_safe(session, 27)[0]
        mod = L.load(rel(next(p for p in PYM if "CC34" in p.name)))
        rm = types.SimpleNamespace(open_resource=lambda r: session)
        return mod.identify_resources(rm, ["GPIB0::27::INSTR"])["GPIB0::27::INSTR"]
    assert ask(ScanSession(NAME)) == NAME
    other = ScanSession("LSCI,MODEL350,LSA0000,1.7")
    assert ask(other) == other.name and other.asked == 1 and other.read_termination is None


@pytest.mark.parametrize("path", ["pica/main_v2.py", "pica/utils/GPIB_Instrument_Scanner_GUI.py"])
def test_launcher_and_gpib_scanner_have_the_same_check(path):
    assert text(ROOT / path).count('"MODEL 6517" not in idn:') == 1
