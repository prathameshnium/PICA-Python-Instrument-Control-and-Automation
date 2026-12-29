"""K6221LimitWatch: the warning of the eight Delta programs for an open lead.

Lab, 28 Dec 2026: with open leads STAT:MEAS:COND? read 136 (bit 3 set) while
Delta ran, 128 otherwise, and the 2182 gave +9.9E37 or about -1 uV.
"""

import os
import re
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_delta_k6221_recovery as base

NAN = float("nan")


class Inst:
    timeout = 25000

    def __init__(self, cond="128"):
        self.cond, self.asked = cond, []

    def query(self, cmd):
        self.asked.append(cmd)
        if isinstance(self.cond, Exception):
            raise self.cond
        return self.cond + "\n"


@pytest.fixture
def watch(rel, monkeypatch):
    m = base.S.load(rel)
    clock = base.Clock()
    monkeypatch.setattr(m, "time", clock)
    log = []
    w = m.K6221LimitWatch(log.append, 1e-5, 10.0)
    w.log, w.clock = log, clock
    return w


def feed(w, inst, voltage, n, step=1.0):
    for _ in range(n):
        w.after_reading(inst, voltage)
        w.clock.sleep(step)


@base.each_gui
def test_a_good_run_gets_no_message_and_one_question_in_30_s(rel, watch):
    inst = Inst()
    feed(watch, inst, 1e-3, 61)
    assert watch.log == [] and inst.asked == ["STAT:MEAS:COND?"] * 3
    assert inst.timeout == 25000


@base.each_gui
def test_open_current_lead_says_what_to_do_once_then_every_10_min_then_recovers(rel, watch):
    inst = Inst("136")
    feed(watch, inst, -1.1e-6, 120)
    assert len(watch.log) == 1
    text = watch.log[0]
    assert "voltage limit (10 V)" in text and "1e-05 A" in text and "TO FIX" in text
    assert "I+ and I-" in text and "1e+06 ohm" in text and "smaller current" in text
    feed(watch, inst, -1.1e-6, 600)
    assert len(watch.log) == 2
    inst.cond = "128"
    feed(watch, inst, 1e-3, 31)
    assert len(watch.log) == 3 and "gone" in watch.log[2]


@base.each_gui
def test_a_single_bad_first_reading_is_not_reported(rel, watch):
    """Lab: the first row of a good run was an overflow."""
    inst = Inst()
    watch.after_reading(inst, NAN)
    feed(watch, inst, 1e-3, 40)
    assert watch.log == []


@base.each_gui
def test_overflow_without_the_limit_points_to_the_voltage_leads(rel, watch):
    feed(watch, Inst("128"), NAN, 5)
    assert len(watch.log) == 1 and "V+ and V-" in watch.log[0] and "TO FIX" in watch.log[0]


@base.each_gui
@pytest.mark.parametrize("bad", [base.Timeout("x"), "+1.0E-06,+2.1E-01", "", "abc"])
def test_a_silent_or_odd_6221_never_disturbs_the_run(rel, watch, bad):
    inst = Inst(bad)
    feed(watch, inst, 1e-3, 200)
    assert len(inst.asked) == 2                     # then it stops asking
    assert len(watch.log) == 1 and "no voltage-limit warnings" in watch.log[0]


@base.each_gui
def test_a_log_function_that_fails_is_harmless(rel, monkeypatch):
    m = base.S.load(rel)
    monkeypatch.setattr(m, "time", base.Clock())

    def broken(_text):
        raise RuntimeError("window closed")
    w = m.K6221LimitWatch(broken, 1e-5, 10.0)
    for _ in range(3):
        w.after_reading(Inst("136"), 0.0)
    m.K6221LimitWatch(broken, None, None).after_reading(Inst("136"), 0.0)
    m.K6221LimitWatch(broken, 0.0, 10.0).after_reading(Inst("136"), 0.0)


@base.each_gui
def test_every_program_uses_it_after_its_delta_reading(rel):
    text = base.S.read_text(rel)
    assert text.count("= K6221LimitWatch(") == 1
    assert text.count("limit_watch.after_reading(") == 1


@base.each_gui
def test_no_device_clear_around_a_running_delta_reading(rel):
    """A clear puts the 6221 into idle, which ends Delta (6221 manual p. 8-4)."""
    text = base.S.read_text(rel)
    assert text.count("_drop_late_k6221_reply(keithley)      # Delta is not armed yet") == 2
    end = text.index("# END OF K6221 DELTA RECOVERY BLOCK")
    code = "\n".join(ln.split("#", 1)[0] for ln in text[end:].splitlines())
    assert not re.search(r"(?<!last_)keithley\.clear\(\)", code)
    assert "_clear_k6221(self.keithley)" not in code


@base.each_gui
def test_the_off_check_waits_long_enough_after_an_abort(rel, monkeypatch):
    """The lab 6221 took 2.4 s to answer SOUR:DELT:ARM? after the abort."""
    m = base.S.load(rel)
    monkeypatch.setattr(m, "time", base.Clock())
    sim = base.Sim6221(armed=True)
    k = sim.open()
    waits, real = [], k.query

    def query(cmd):
        if cmd == "SOUR:DELT:ARM?":
            waits.append(k.timeout)
        return real(cmd)
    k.query = query
    assert m.recover_k6221_delta(k, timeout_ms=1500, sleep_fn=base.no_sleep) == (True, [])
    assert waits == [5000] and k.timeout == 2000

    # No command got through: no long wait for an answer that cannot come.
    waits.clear()

    def dead(cmd):
        raise base.Timeout(cmd)
    k.write, k.query = dead, lambda cmd: waits.append(k.timeout) or dead(cmd)
    ok, _problems = m.recover_k6221_delta(k, timeout_ms=3000, sleep_fn=base.no_sleep)
    assert not ok and set(waits) == {1000} and k.timeout == 2000


@base.each_gui
def test_a_late_status_number_is_not_saved_as_volts(rel):
    """STAT:MEAS:COND? = 136 or SOUR:DELT:ARM? = 1, read as a Delta reading."""
    m = base.S.load(rel)
    for good in ("+1.000000E-03,+1.0E+00", "+9.9E37,+2.140E-01", "-1.2E-06"):
        m.refuse_status_number(good)
    for bad in ("136\n", "128", "1", "0", "+1"):
        with pytest.raises(ValueError):
            m.refuse_status_number(bad)
    text = base.S.read_text(rel)
    assert len(re.findall(r"FRESh\?.*\n( +try:\n)? +refuse_status_number\(raw", text)) == 1


@base.each_gui
def test_the_overflow_as_the_lab_6221_sends_it_is_nan(rel):
    """Open leads, 28 Dec 2026; read by the real reading function of each program."""
    m = base.S.load(rel)
    k = type("K", (), {"query": lambda self, cmd: "+9.9E37,+2.140E-01\n"})()
    if hasattr(m, "read_keithley_delta_voltage"):
        volts = m.read_keithley_delta_voltage(k)
    else:
        names = ("_read_voltage", "get_delta_measurement", "get_measurement")
        cls, name = next((c, n) for n in names for c in vars(m).values()
                         if isinstance(c, type) and n in vars(c) and "Backend" in c.__name__)
        b = object.__new__(cls)
        b.keithley, b.cryocon, b.params = k, object(), {"apply_current": 1e-5}
        b.read_temperature = lambda: 300.0
        volts = getattr(b, name)()
        volts = volts[1] if isinstance(volts, tuple) else volts
    assert volts != volts


def test_a_late_status_number_costs_the_cc34_program_one_point_not_a_reconnect(monkeypatch):
    m = base.S.load(base.CC34)
    cls = next(c for c in vars(m).values() if isinstance(c, type) and "get_measurement" in vars(c))
    b = object.__new__(cls)
    replies = ["136\n", "+1.0E-03,+2.0E-01"]
    b.keithley = type("K", (), {"query": lambda self, cmd: replies.pop(0)})()
    b.cryocon, b.params = object(), {"apply_current": 1e-5}
    b.read_temperature = lambda: 300.0
    looked = []
    b.limit_watch = type("W", (), {"after_reading": lambda self, inst, volt: looked.append(volt)})()
    r, v, t = b.get_measurement()
    assert v != v and r != r and t == 300.0
    assert looked == []            # not an overflow: the open-lead check is not asked
    r, v, t = b.get_measurement()
    assert v == 1e-3 and abs(r - 100.0) < 1e-9
    assert looked == [1e-3]


@base.each_gui
def test_dropping_a_late_reply_before_arming_is_quick(rel):
    m = base.S.load(rel)
    inst, seen = Inst(), []
    inst.clear = lambda: seen.append(inst.timeout)
    m._drop_late_k6221_reply(inst)
    assert seen == [1000] and inst.timeout == 25000
