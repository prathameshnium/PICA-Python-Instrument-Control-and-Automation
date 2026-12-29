"""26 Dec 2026: a late or damaged meter reply is one missed reading and never
ends the run (6517B, SR830, E4980A); the 6221 I-V window does not close before
the 6221 has been read back. Real run loops on simulated instruments."""
import math
import os
import queue
import re
import sys
import threading
import types
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_link_retry as L  # noqa: E402

HR = "pica/keithley/k6517b/High_Resistance/RT_K6517B_"
K65 = [HR + n + "_GUI.py" for n in ("L340_T_Control", "L340_T_Sensing", "L350_T_Control", "L350_T_Sensing")]
PYRO = ["pica/keithley/k6517b/Pyroelectricity/Pyroelectric_K6517B_%s_GUI.py" % n for n in ("L340", "L350")]
AC = ["pica/lockin/sr830/RT_AC_K6221_SR830_%s_GUI.py" % n
      for n in ("L340_T_Control", "L340_T_Sensing", "L350_T_Control", "L350_T_Sensing")]
TSCAN = ["pica/keysight/Temprature_Scan_%s_GUI.py" % n for n in ("E4980A", "L340_E4980A")]
IV = "pica/keithley/k6221_2182/IV_K6221_K2182_GUI.py"
OVERFLOW = "+9.9E37"                  # no unit: 6517B reference manual, p. 11-59
DAMAGED = ["", "1", "1,2", "garbage"]


class Meter:
    """One instrument. bad[(cmd, n)] is the reply to the n-th cmd, or "late":
    it comes after the timeout. keeps: it then waits to be read, as the SR830
    does; else the next command throws it away (IEEE 488.2)."""

    def __init__(self, clock, replies, bad=None, keeps=True):
        self.clock, self.replies, self.bad, self.keeps = clock, replies, bad or {}, keeps
        self.sent, self.asked, self.waiting, self.clears, self.timeout = [], {}, [], 0, 10000
        self.connection = self                 # as a PyMeasure adapter
        self.dead_until = 0

    def write(self, cmd, **_kw):
        if self.clock.now < self.dead_until:
            self._timeout(cmd)
        self.sent.append(cmd)
        if not self.keeps:
            self.waiting.clear()
        if cmd in self.replies:
            n = self.asked[cmd] = self.asked.get(cmd, 0) + 1
            bad = self.bad.get((cmd, n))
            self.waiting.append(self.replies[cmd] if bad in (None, "late") else bad)
            self.is_late = bad == "late"

    def _timeout(self, cmd):
        self.clock.now += self.timeout / 1000.0
        raise L.VisaIOError(f"VI_ERROR_TMO {cmd}")

    def read(self, **_kw):
        if self.clock.now < self.dead_until or not self.waiting or getattr(self, "is_late", False):
            self.is_late = False
            self._timeout("<read>")
        return self.waiting.pop(0)

    def query(self, cmd):
        self.write(cmd)
        return self.read()

    ask = query

    def clear(self):
        if self.clock.now < self.dead_until:
            self._timeout("<clear>")
        self.clears += 1
        self.waiting.clear()

    def close(self):
        pass


def k6517b(meter):
    """The real PyMeasure driver on a simulated meter."""
    from pymeasure.adapters import Adapter
    from pymeasure.instruments.keithley import Keithley6517B

    class Fake(Adapter):
        def _write(self, command, **kw):
            meter.write(command)

        def _read(self, **kw):
            return meter.read()

        def close(self):
            pass

        if not hasattr(Adapter, "_write"):    # PyMeasure 0.10: no underscore names
            def ask(self, command):
                self._write(command)
                return self._read()
            write, read = _write, _read
    adapter = Fake()
    adapter.connection = meter            # as with a real VISA session
    return Keithley6517B(adapter)


# ------------------------------------------------------------------ 6517B R-T

def _k65_run(rel, monkeypatch, bad, keeps=True, until=1200, dead=None):
    mod, clock = L.load(rel), L.Clock()
    monkeypatch.setattr(mod, "time", clock)
    meter = Meter(clock, {":READ?": "+2.000000E+09NOHM,+0000012.5SECS,+00003RDNG#", ":OUTP?": "1"}, bad, keeps)
    lake = L.Lake(clock, "340" if "L340" in rel else "350", lambda t: 100 + (t - 1000) / 60.0)
    ls = object.__new__(next(v for k, v in vars(mod).items() if k.startswith("Lakeshore3")))
    ls.instrument, ls.control_input = lake, "A"
    b = object.__new__(mod.Combined_Backend)
    b._lock, b.lakeshore, b.keithley = threading.RLock(), ls, k6517b(meter)
    b.params = {'delay': 2.0, 'start_temp': 100.0, 'end_temp': 390.0, 'rate': 1.0, 'cutoff': 395.0,
                'source_voltage': 10.0, 'sensor': "A"}
    g = object.__new__(mod.Integrated_RT_GUI)
    g.backend, g.data_queue, g.root = b, queue.Queue(), L.Root(clock)
    g.stop_event, g.start_time = L.StopEvent(clock), clock.now
    g.is_stabilizing, g.is_running = "T_Control" in rel, "T_Control" not in rel
    g.current_heater_range = "off"
    g._check_heater_status = lambda q: None
    g.log = lambda t: None
    meter.sent.clear()

    def tick(now):
        if dead and now > dead[0] and not meter.dead_until:
            meter.dead_until = dead[1]
        if now > until:
            g.stop_event.set()
    clock.on_sleep = tick
    g._measurement_worker()
    out = L._drain(g.data_queue)
    assert not [x for x in out if isinstance(x, Exception)], out[-3:]
    assert b.keithley.preprocess_reply is None
    rows = [x for x in out if isinstance(x, tuple)]
    assert len(rows) > 30, out[-3:]
    return types.SimpleNamespace(ohms=[r[3] for r in rows], temps=[r[0] for r in rows], meter=meter,
                                 log="\n".join(x for x in out if isinstance(x, str)))


def _nans(values):
    return sum(math.isnan(v) for v in values)


@pytest.mark.parametrize("rel", K65, ids=L.ids)
@pytest.mark.parametrize("reply", DAMAGED)
def test_k6517b_damaged_reply_is_one_missed_reading(reply, rel, monkeypatch):
    r = _k65_run(rel, monkeypatch, {(":READ?", 4): reply})
    assert r.meter.clears == 0 and "read miss 1: not a 6517B reading" in r.log, r.log
    assert _nans(r.ohms) == 1 and {v for v in r.ohms if not math.isnan(v)} == {2e9}, (r.ohms, r.log)
    assert all(math.isfinite(t) for t in r.temps)


@pytest.mark.parametrize("rel", K65, ids=L.ids)
@pytest.mark.parametrize("keeps", [True, False])
@pytest.mark.parametrize("late", [[(":READ?", 4)], [(":READ?", 4), (":OUTP?", 1)]])
def test_k6517b_late_reply_costs_that_reading_only(late, keeps, rel, monkeypatch):
    r = _k65_run(rel, monkeypatch, dict.fromkeys(late, "late"), keeps)
    assert _nans(r.ohms) == len(late) and {v for v in r.ohms if not math.isnan(v)} == {2e9}, (r.ohms, r.log)


@pytest.mark.parametrize("rel", K65, ids=L.ids)
def test_k6517b_overflow_is_nan_and_not_a_silent_meter(rel, monkeypatch):
    """Ten overflows in a row, then the next good value is saved at once."""
    bad = {(":READ?", n): OVERFLOW for n in range(4, 14)}
    r = _k65_run(rel, monkeypatch, bad)
    assert _nans(r.ohms) == 10 and not math.isnan(r.ohms[-1]), r.ohms
    assert len(r.meter.sent) - len(r.ohms) in (0, 1)              # asked once per point
    first = next(i for i, v in enumerate(r.ohms) if math.isnan(v))
    assert _nans(r.ohms[first:first + 10]) == 10
    assert "miss" not in r.log and "not answering" not in r.log and r.meter.clears == 0, r.log


@pytest.mark.parametrize("rel", K65, ids=L.ids)
@pytest.mark.parametrize("reply", ["+9.910000E+37ZVDC,+0000109.807048secs,+00502RDNG#", "+9.91E37"])
def test_k6517b_zero_check_reading_is_reported(reply, rel, monkeypatch):
    """After a power cut: volts with zero check on, as the lab 6517B sends it
    (28 Dec 2026). Without a unit it is no overflow either (that is 9.9E37)."""
    r = _k65_run(rel, monkeypatch, {(":READ?", n): reply for n in range(4, 500)})
    assert "not answering" in r.log and math.isnan(r.ohms[-1])


@pytest.mark.parametrize("rel", K65, ids=L.ids)
def test_k6517b_normal_run_sends_no_extra_command(rel, monkeypatch):
    r = _k65_run(rel, monkeypatch, {})
    # The reading during which Stop came is not saved.
    assert set(r.meter.sent) == {":READ?"} and len(r.meter.sent) - len(r.ohms) in (0, 1)
    assert r.meter.clears == 0 and _nans(r.ohms) == 0


@pytest.mark.parametrize("rel", K65, ids=L.ids)
def test_k6517b_comes_back_after_ten_minutes(rel, monkeypatch):
    r = _k65_run(rel, monkeypatch, {}, until=1900, dead=(1030, 1630))
    assert _nans(r.ohms) > 10 and r.ohms[-1] == 2e9 and "answers again" in r.log


# ------------------------------------------------------------------ pyroelectric

def _pyro_run(rel, monkeypatch, bad, keeps=True):
    mod, clock = L.load(rel), L.Clock()
    monkeypatch.setattr(mod, "time", clock)
    monkeypatch.setattr(mod, "pyvisa", types.SimpleNamespace(
        errors=types.SimpleNamespace(VisaIOError=L.VisaIOError)))
    meter = Meter(clock, {":MEAS?": "+3.000000E-12NADC,+0000012.5SECS,+00003RDNG#"}, bad, keeps)
    b = object.__new__(mod.PyroelectricBackend)
    b._lock, b.control_input = threading.RLock(), "A"
    b.lakeshore = L.Lake(clock, "340" if "L340" in rel else "350", lambda t: 100 + (t - 1000) / 60.0)
    b.params, b.keithley = {'safety_cutoff': 390.0, 'end_temp': 300.0, 'rate': 1.0}, k6517b(meter)
    meter.sent.clear()
    g = object.__new__(mod.PyroelectricAppGUI)
    g.backend, g.root, g.log = b, L.Root(clock), lambda t: None
    g.data_queue, g.stop_event, g.is_running = queue.Queue(), L.StopEvent(clock), True
    g.experiment_state = 'ramping'
    clock.on_sleep = lambda now: g.stop_event.set() if now > 1200 else None
    g._measurement_worker()
    out = [x for x in L._drain(g.data_queue) if x is not None]
    assert not [x for x in out if isinstance(x, Exception)], out[-3:]
    rows = [x for x in out if isinstance(x, tuple)]
    assert len(rows) > 30 and all(math.isfinite(r[0]) for r in rows), rows      # T is never lost
    return types.SimpleNamespace(amps=[r[1] for r in rows], meter=meter,
                                 log="\n".join(x for x in out if isinstance(x, str)))


@pytest.mark.parametrize("rel", PYRO, ids=L.ids)
@pytest.mark.parametrize("reply", DAMAGED)
def test_pyro_damaged_reply_is_one_missed_reading(reply, rel, monkeypatch):
    r = _pyro_run(rel, monkeypatch, {(":MEAS?", 4): reply})
    assert r.meter.clears == 1 and "read miss 1: not a 6517B reading" in r.log, r.log
    assert _nans(r.amps) == 1 and {v for v in r.amps if not math.isnan(v)} == {3e-12}, (r.amps, r.log)


@pytest.mark.parametrize("rel", PYRO, ids=L.ids)
@pytest.mark.parametrize("keeps", [True, False])
def test_pyro_late_reply_costs_that_reading_only(keeps, rel, monkeypatch):
    r = _pyro_run(rel, monkeypatch, {(":MEAS?", 4): "late"}, keeps)
    assert _nans(r.amps) == 1 and not math.isnan(r.amps[-1])
    assert r.meter.clears == 1 and not r.meter.waiting       # nothing left to shift the next reading


@pytest.mark.parametrize("rel", PYRO, ids=L.ids)
def test_pyro_overflow_keeps_the_temperature(rel, monkeypatch):
    """The cutoff needs T. An overflow used to blank it together with I."""
    r = _pyro_run(rel, monkeypatch, {(":MEAS?", n): OVERFLOW for n in range(4, 14)})
    assert _nans(r.amps) == 10 and "miss" not in r.log and r.meter.clears == 0, (r.amps, r.log)


@pytest.mark.parametrize("rel", PYRO, ids=L.ids)
def test_pyro_normal_run_sends_no_extra_command(rel, monkeypatch):
    r = _pyro_run(rel, monkeypatch, {})
    assert set(r.meter.sent) == {":MEAS?"} and len(r.meter.sent) == len(r.amps) and r.meter.clears == 0


# ------------------------------------------------------------------ SR830

LOCKIN = {"FREQ?": "13.0", "SNAP? 1,2,3,4": "1.0e-3,2.0e-5,1.0e-3,1.1", "LIAS?": "0", "SENS?": "20"}


def _ac_run(rel, monkeypatch, bad, keeps=True, dead=None, outp=lambda now: "1"):
    mod, clock = L.load(rel), L.Clock()
    monkeypatch.setattr(mod, "time", clock)
    lake = L.Lake(clock, "340" if "L340" in rel else "350", lambda t: 100 + (t - 1000) / 60.0)
    g = object.__new__(next(v for k, v in vars(mod).items() if k.startswith("ACResistance")))
    th = g.thermometer = object.__new__(next(v for k, v in vars(mod).items() if k.startswith("Lakeshore3")))
    th.instrument, th.channel, th.address, th.output = lake, "A", "", 1
    g.io_lock, g.data_queue, g.stop_requested = threading.Lock(), queue.Queue(), False
    g.source, g.start_time, g.last_htr_error = MagicMock(), clock.now, 0
    g.source.instrument.query = lambda c: outp(clock.now)
    meter = Meter(clock, LOCKIN, bad, keeps)
    g.detector = object.__new__(mod.SR830Lockin)
    g.detector.instrument = meter
    g._prepare_instruments = lambda: "file"
    g._apply_drive = lambda *a: None
    g._auto_functions = lambda *a, **k: False
    g._set_keep_awake = lambda on: None
    points = []

    def emit(point, f, ip, ir, temperature):
        points.append(point)
        g.stop_requested = g.stop_requested or clock.now > (1900 if dead else 1200)
    g._emit_point = emit

    def tick(now):
        if dead and now > dead[0] and not meter.dead_until:
            meter.dead_until = dead[1]
        g.stop_requested = g.stop_requested or now > 4000
    clock.on_sleep = tick
    g.params = {'frequency': 13.0, 'current_peak': 1e-3, 'settle': 0.0, 'compliance': 1.0, 'temperature': {
        'interval': 2.0, 'stop_low': 1.0, 'stop_high': 390.0, 'start_temp': 100.0, 'end_temp': 390.0,
        'cutoff': 395.0, 'rate': 1.0, 'stabilise_window': 5.0, 'heater_range': "High"}}
    if "T_Control" in rel and "High" not in mod.HEATER_RANGE_CODES:
        g.params['temperature']['heater_range'] = next(iter(mod.HEATER_RANGE_CODES))
    g._run_worker()
    events = L._drain(g.data_queue)
    assert not [e for e in events if e[0] == 'failed'], events[-4:]
    assert len(points) > 30, events[-4:]
    return types.SimpleNamespace(x=[p['x'] for p in points], hz=[p['locked_hz'] for p in points], meter=meter,
                                 log="\n".join(str(e[1]) for e in events if e[0] == 'log'), end=clock.now)


def _only_good(r, misses):
    assert _nans(r.x) == misses and {v for v in r.x if not math.isnan(v)} == {1e-3}, r.x
    assert {v for v in r.hz if not math.isnan(v)} == {13.0} and not math.isnan(r.x[-1]), r.hz


@pytest.mark.parametrize("rel", AC, ids=L.ids)
@pytest.mark.parametrize("keeps", [True, False])
@pytest.mark.parametrize("cmd", list(LOCKIN))
def test_sr830_late_reply_costs_that_reading_only(cmd, keeps, rel, monkeypatch):
    _only_good(_ac_run(rel, monkeypatch, {(cmd, 4): "late"}, keeps), 1)


@pytest.mark.parametrize("rel", AC, ids=L.ids)
@pytest.mark.parametrize("reply", ["", "1.0", "1.0,2.0", "1,2,3", "1,2,3,4,5", "garbage"])
def test_sr830_damaged_reply_is_one_missed_reading(reply, rel, monkeypatch):
    _only_good(_ac_run(rel, monkeypatch, {("SNAP? 1,2,3,4", 4): reply}), 1)


@pytest.mark.parametrize("rel", AC, ids=L.ids)
def test_sr830_normal_run_sends_no_extra_command(rel, monkeypatch):
    r = _ac_run(rel, monkeypatch, {})
    assert r.meter.sent == list(LOCKIN) * len(r.x) and r.meter.timeout == 10000
    _only_good(r, 0)


@pytest.mark.parametrize("rel", AC, ids=L.ids)
def test_sr830_comes_back_after_ten_minutes(rel, monkeypatch):
    r = _ac_run(rel, monkeypatch, {}, dead=(1030, 1630))
    assert _nans(r.x) > 10 and r.x[-1] == 1e-3 and r.meter.timeout == 10000


@pytest.mark.parametrize("rel", AC, ids=L.ids)
def test_sr830_with_the_6221_off_never_gives_a_reading(rel, monkeypatch):
    """A power cut of both: the SR830 is back, the 6221 output is off."""
    r = _ac_run(rel, monkeypatch, {}, dead=(1030, 1090), outp=lambda now: "0" if now > 1030 else "1")
    first = next(i for i, v in enumerate(r.x) if math.isnan(v))
    assert first >= 3 and _nans(r.x[first:]) == len(r.x) - first and "output is OFF (power cut?)" in r.log


@pytest.mark.parametrize("rel", AC, ids=L.ids)
def test_sr830_all_old_replies_are_read_away_quickly(rel):
    mod, clock = L.load(rel), L.Clock()
    meter = Meter(clock, LOCKIN)
    meter.waiting = ["13.0", "1.0", "0"]
    lockin = object.__new__(mod.SR830Lockin)
    lockin.instrument, start = meter, clock.now
    lockin.drop_late_replies()
    assert not meter.waiting and clock.now - start <= 0.5 and meter.timeout == 10000


# ------------------------------------------------------------------ E4980A

@pytest.mark.parametrize("rel", TSCAN, ids=L.ids)
@pytest.mark.parametrize("reply", [[], [1.0]])
def test_e4980a_short_reply_is_one_missed_point(reply, rel, monkeypatch):
    mod, clock = L.load(rel), L.Clock()
    monkeypatch.setattr(mod, "time", clock)
    backend = next(v for v in vars(mod).values() if isinstance(v, type) and hasattr(v, "perform_measurement"))
    lcr = object.__new__(backend)
    lcr.instrument = MagicMock()
    lcr.instrument.query.return_value = "RX"        # asked after a failed point
    lcr.instrument.query_ascii_values.side_effect = [[5.0, -7.0, 0.0], reply, [5.0, -7.0, 0.0]]
    log = []
    meter = mod.MeterRetry("E4980A", log.append, check=lambda: None)
    nan = float("nan")
    got = [meter.read(lambda: lcr.perform_measurement(1e3, 0), (nan, nan, -1)) for _ in range(3)]
    assert got[0] == got[2] == (5.0, -7.0, 0) and math.isnan(got[1][0]) and got[1][2] == -1, (got, log)


# ------------------------------------------------------------------ closing the 6221 + 2182 I-V

def _iv(monkeypatch, done_after, problem="", answers=(True,), last_words=()):
    """The window during a run. The worker is done after done_after seconds
    (None: never) and has then read the 6221 back as problem."""
    mod, clock = L.load(IV), L.Clock()
    monkeypatch.setattr(mod, "time", clock)
    box = MagicMock()
    box.askyesno.side_effect = list(answers)
    monkeypatch.setattr(mod, "messagebox", box)
    g = object.__new__(mod.IV_GUI)
    root = g.root = L.Root(clock)
    end = clock.now + done_after if done_after is not None else math.inf
    destroyed, logs = [], []
    root.destroy = lambda: destroyed.append(clock.now)
    g.is_running, g.stop_event, g.result_queue = True, threading.Event(), queue.Queue()

    def is_alive():
        if clock.now >= end and not said:
            said.append(1)
            for item in (*last_words, ("DONE", "stopped")):
                g.result_queue.put(item)
        return clock.now < end
    said = []
    g.measurement_thread = types.SimpleNamespace(is_alive=is_alive, join=clock.sleep)
    g.backend = types.SimpleNamespace(off_problem=problem)
    g.log, g._keeper, g._set_banner = logs.append, lambda: MagicMock(), lambda *a: None
    g.stop_button, g.data_storage, g.data_filepath = MagicMock(), {'current': []}, ""
    g.set_ui_state = lambda running: setattr(g, "is_running", running)

    if done_after is not None:
        root.after(done_after * 1000, is_alive)
    g._process_queue()                    # the real pump; the worker's last words come from is_alive()
    return types.SimpleNamespace(g=g, root=root, box=box, destroyed=destroyed, clock=clock, logs=logs, start=clock.now)


def test_iv_window_waits_for_a_slow_2182_and_then_closes_by_itself(monkeypatch):
    r = _iv(monkeypatch, 36)
    r.g._on_closing()
    assert r.g.stop_event.is_set() and not r.destroyed
    r.root.run(r.start + 100)
    assert len(r.destroyed) == 1 and 36 <= r.destroyed[0] - r.start < 37
    assert r.box.askyesno.call_count == 1 and not r.box.showwarning.called


def test_iv_window_never_closes_silently_with_the_6221_not_confirmed(monkeypatch):
    r = _iv(monkeypatch, 5, problem="VI_ERROR_TMO")
    r.g._on_closing()
    r.root.run(r.start + 100)
    assert len(r.destroyed) == 1 and r.box.showwarning.call_count == 1


def test_iv_worker_that_never_ends_asks_and_keeps_waiting(monkeypatch):
    r = _iv(monkeypatch, None, answers=(True, False, True))
    r.g._on_closing()
    r.root.run(r.start + 200)
    assert r.box.askyesno.call_count == 3 and len(r.destroyed) == 1 and not r.box.showwarning.called
    assert 90 <= r.destroyed[0] - r.start < 92 and any("CRITICAL" in x for x in r.logs)


def test_iv_second_click_on_close_does_nothing(monkeypatch):
    r = _iv(monkeypatch, 20, problem="OUTP? = 1", answers=(True, True, True))
    r.box.showwarning.side_effect = lambda *a, **k: r.g._on_closing()       # and one while it is open
    r.g._on_closing()
    r.root.run(r.start + 2)
    r.g._on_closing()
    r.root.run(r.start + 100)
    assert len(r.destroyed) == 1 and r.box.askyesno.call_count == 1 and r.box.showwarning.call_count == 1


@pytest.mark.parametrize("problem,warned", [("OUTP? = 1", 1), ("", 0)])
def test_iv_closing_is_not_silent_if_the_last_points_cannot_be_shown(problem, warned, monkeypatch):
    r = _iv(monkeypatch, 5, problem=problem, last_words=[("DATA", "broken")] * 2)
    r.g._on_closing()
    with pytest.raises(ValueError):       # Tk would report it and go on
        r.root.run(r.start + 100)
    r.root.run(r.start + 100)
    assert r.g.is_running                 # DONE was never reached
    assert len(r.destroyed) == 1 and r.box.showwarning.call_count == warned


def test_iv_window_closes_even_if_the_last_rows_cannot_be_saved(monkeypatch):
    r = _iv(monkeypatch, 5, problem="OUTP? = 1")
    keeper = MagicMock()
    keeper.finish.side_effect = RuntimeError("disk")
    r.root.run(r.start + 10)
    r.g._keeper = lambda: keeper
    r.g._on_closing()
    assert len(r.destroyed) == 1 and r.box.showwarning.call_count == 1


def test_iv_closing_leaves_no_timer_behind(monkeypatch):
    r = _iv(monkeypatch, None, answers=(True, True))
    r.g._on_closing()
    r.root.run(r.start + 60)
    assert len(r.destroyed) == 1 and not r.root.jobs


def test_iv_answering_no_keeps_the_run_going(monkeypatch):
    r = _iv(monkeypatch, None, answers=(False,))
    r.g._on_closing()
    assert not r.g.stop_event.is_set() and not r.destroyed


@pytest.mark.parametrize("problem,warned", [("", 0), ("OUTP? = 1", 1), ("not connected, state not read", 0)])
def test_iv_closing_after_the_run_has_ended(problem, warned, monkeypatch):
    r = _iv(monkeypatch, 1, problem=problem)
    r.root.run(r.start + 5)
    assert not r.g.is_running
    r.g._on_closing()
    assert len(r.destroyed) == 1 and r.box.showwarning.call_count == warned and not r.box.askyesno.called


def test_iv_failed_start_keeps_the_warning_and_a_clean_run_removes_it(monkeypatch):
    r = _iv(monkeypatch, 1)
    for problem, left in (("OUTP? = 1", "OUTP? = 1"), ("not connected, state not read", "OUTP? = 1"), ("", "")):
        r.g.backend.off_problem = problem
        r.g._finish_run("error")
        assert r.g._output_problem == left


@pytest.mark.parametrize("writes_work,limit", [(True, 33), (False, 36)])
def test_iv_silent_2182_does_not_hold_up_the_6221(writes_work, limit, monkeypatch):
    """From the start of the reading to the end of the 2182 clean-up."""
    mod, clock = L.load(IV), L.Clock()
    monkeypatch.setattr(mod, "time", clock)

    class Dead2182:
        timeout = 30000

        def _wait(self, *_a):
            clock.now += self.timeout / 1000.0
            raise L.VisaIOError("VI_ERROR_TMO")
        query = query_ascii_values = _wait

        def write(self, cmd):
            if not writes_work:
                self._wait()

        def clear(self):
            self.write("")

        def close(self):
            pass
    k2182, start = Dead2182(), clock.now
    with pytest.raises(RuntimeError):
        mod.read_k2182_voltage(k2182)
    assert clock.now - start <= limit and k2182.timeout == 30000

    b = object.__new__(mod.IV_Backend)
    sent = []
    b.k6221 = types.SimpleNamespace(write=sent.append, query=lambda c: "0", close=lambda: None)
    b.k2182, b.last_current_a, start = k2182, 0.0, clock.now
    b.shutdown(log=lambda t: None)
    assert "OUTP OFF" in sent and b.off_problem == "" and clock.now - start < 5


# ------------------------------------------------------------------ 6517B, all programs (26 Dec 2026)

CC34 = HR + "CC34_T_Sensing_GUI.py"
IV65 = "pica/keithley/k6517b/High_Resistance/IV_K6517B_GUI.py"
POLING = "pica/keithley/k6517b/Pyroelectricity/Polling_K6517B_GUI.py"
SCRIPTS = "pica/keithley/k6517b/%s/Instrument_Control/%s.py"
GOOD = "+2.000000E+09NOHM,+0000012.5SECS,+00003RDNG#"
IDN = "KEITHLEY INSTRUMENTS INC.,MODEL 6517B,1,A13"


class Source(Meter):
    """A 6517B that remembers its source voltage, output and function."""

    def __init__(self, clock, bad=None, reading=GOOD, idn=IDN):
        super().__init__(clock, {":READ?": reading, ":MEAS?": reading, "*IDN?": idn, "SYST:ERR?": '0,"No error"', ":system:error?": '0,"No error"',
                                 ":SOUR:VOLT?": "0", "OUTP?": "0", ":OUTP?": "0"}, bad)
        self.volts_when_on, self.function = [], "VOLT"

    def write(self, cmd, **kw):
        super().write(cmd, **kw)
        up = cmd.upper()
        if up.startswith(":SOUR:VOLT:LEV "):
            self.replies[":SOUR:VOLT?"] = f"{float(up.split()[1]):.7E}"
        elif up in ("OUTPUT ON", "OUTPUT OFF", ":OUTP OFF"):
            self.replies["OUTP?"] = self.replies[":OUTP?"] = "1" if up.endswith("ON") else "0"
            if up.endswith("ON"):
                self.volts_when_on.append((self.function, self.replies[":SOUR:VOLT?"]))
        elif up.startswith("*RST"):
            self.function = "VOLT"
        elif ":SENS:FUNC" in up:
            self.function = up.split("'")[1]


def _load65(rel, monkeypatch):
    from pymeasure.instruments.keithley import Keithley6517B
    mod, clock = L.load(rel), L.Clock()
    monkeypatch.setattr(mod, "time", clock)
    monkeypatch.setattr(sys.modules[Keithley6517B.__module__], "time", clock)
    return mod, clock


def _iv65(monkeypatch, bad):
    mod, clock = _load65(IV65, monkeypatch)
    meter, b, log = Source(clock, bad), object.__new__(mod.Keithley6517B_Backend), []
    b.keithley, b.is_connected, b._current_voltage, b._log = k6517b(meter), True, 0.0, log.append
    b.keithley.enable_source()
    return mod, meter, b, log


def test_iv_6517b_overflow_is_nan_and_the_sweep_goes_on(monkeypatch):
    """An overflow is an open circuit; at 0 V the lab 6517B says 0 ohm (23, 28 Dec)."""
    _, meter, b, log = _iv65(monkeypatch, {(":READ?", 1): OVERFLOW})
    got = [b.measure_at_voltage(v, 0) for v in (0.0, 10.0)]
    assert math.isnan(got[0][0]) and got[0][2] == 0.0 and got[1] == (2e9, 10 / 2e9, 10.0)
    assert not log and not meter.clears
    _, meter, b, log = _iv65(monkeypatch, {(":READ?", 1): "+0.000000E+00NOHM,+0000125.750208secs,+00507RDNG#"})
    r, i, v = b.measure_at_voltage(0.0, 0)
    assert (r, v) == (0.0, 0.0) and math.isnan(i) and not log


@pytest.mark.parametrize("cmd", [":READ?", ":SOUR:VOLT?"])
@pytest.mark.parametrize("reply", DAMAGED[-1:] + ["late", GOOD.replace("NOHM", "NOHM,1")])
def test_iv_6517b_one_bad_reply_does_not_end_the_sweep(cmd, reply, monkeypatch):
    if cmd == ":READ?" and reply not in ("late", "garbage"):
        pytest.skip("a good reading")
    _, meter, b, log = _iv65(monkeypatch, {(cmd, 2): reply})
    got = [b.measure_at_voltage(v, 0) for v in (10.0, 20.0, 30.0)]
    assert got == [(2e9, v / 2e9, v) for v in (10.0, 20.0, 30.0)]
    assert meter.clears == 0 and len(log) == 1       # a clear may switch the source off


def test_iv_6517b_a_silent_meter_or_a_power_cut_ends_the_sweep(monkeypatch):
    _, meter, b, _ = _iv65(monkeypatch, {(":READ?", 1): "late", (":READ?", 2): "late"})
    with pytest.raises(L.VisaIOError):
        b.measure_at_voltage(10.0, 0)
    _, meter, b, _ = _iv65(monkeypatch, {(":READ?", 1): "late"})
    b.set_voltage(10.0)
    meter.replies[":OUTP?"] = "0"
    with pytest.raises(ConnectionError, match="power cut"):
        b.get_measurement()


def test_cc34_6517b_overflow_is_nan_and_not_a_reconnect(monkeypatch):
    mod, clock = _load65(CC34, monkeypatch)
    meter, b = Source(clock, {(":READ?", 1): OVERFLOW, (":READ?", 2): "garbage"}), object.__new__(mod.Combined_Backend)
    b._lock, b.keithley, b.cryocon = threading.RLock(), k6517b(meter), MagicMock()
    b.cryocon.get_temperature.return_value, b.params = 77.0, {"delay": 0, "source_voltage": 10.0}
    first = b.get_measurement()
    assert first[0] == 77.0 and math.isnan(first[3])
    with pytest.raises(ValueError, match="not a 6517B reading"):       # the worker reconnects
        b.get_measurement()
    assert b.get_measurement()[3] == 2e9


@pytest.mark.parametrize("rel", PYRO, ids=L.ids)
def test_pyro_volts_after_a_power_cut_are_never_saved_as_amps(rel, monkeypatch):
    r = _pyro_run(rel, monkeypatch, {(":MEAS?", n): "+1.234560E-03NVDC,+0000001.0SECS" for n in range(4, 9999)})
    assert _nans(r.amps) == len(r.amps) - 3 and "not measuring current any more" in r.log


@pytest.mark.parametrize("rel", K65 + PYRO + [CC34, IV65, POLING], ids=L.ids)
def test_6517b_late_reading_at_stop_gives_no_false_warning(rel, monkeypatch):
    mod, clock = _load65(rel, monkeypatch)
    meter = Source(clock, {(":READ?", 1): "late"})
    b = object.__new__(getattr(mod, "Combined_Backend", None) or getattr(mod, "PyroelectricBackend", None)
                       or mod.Keithley6517B_Backend)
    b._lock, b.keithley, b.lakeshore, b.cryocon = threading.RLock(), k6517b(meter), None, None
    b.is_connected, b._source_enabled, b._last_shutdown_errors = True, True, []
    b._current_voltage = b._current_source_voltage = 50.0
    b.keithley.source_voltage = 50.0
    b.keithley.enable_source()
    with pytest.raises(L.VisaIOError):
        meter.query(":READ?")
    assert meter.waiting                                     # it arrives now
    b.close_instruments()
    assert not b._last_shutdown_errors and getattr(b, "last_shutdown_confirmed", True)
    assert meter.replies[":OUTP?"] == "0" and float(meter.replies[":SOUR:VOLT?"]) == 0
    assert meter.clears >= 1 and not meter.waiting
    assert "fallback" not in getattr(b, "last_shutdown_message", "").lower()
    assert meter.sent.index(":SYST:ZCH ON" if ":SYST:ZCH ON" in meter.sent else "SYST:ZCH ON") > 0


@pytest.mark.parametrize("idn", ["KEITHLEY INSTRUMENTS INC.,MODEL 2400,1,C30", None])
@pytest.mark.parametrize("rel", K65 + PYRO + [CC34, IV65, POLING], ids=L.ids)
def test_6517b_programs_send_nothing_to_another_instrument(rel, idn, monkeypatch):
    """idn None: it does not answer *IDN? at all."""
    mod, clock = _load65(rel, monkeypatch)
    meter = Source(clock, idn=idn)
    if idn is None:
        del meter.replies["*IDN?"]
    monkeypatch.setattr(mod, "Keithley6517B", lambda *a, **k: k6517b(meter))
    for name in ("Lakeshore340_Backend", "Lakeshore350_Backend", "Cryocon34_Backend"):
        if hasattr(mod, name):
            ls = MagicMock(MAX_CURRENT_CODES={})
            ls.return_value.prepare_loop.return_value = {"sp_limit": 400.0, "max_current": 3, "max_range": 5}
            monkeypatch.setattr(mod, name, ls)
    cls = getattr(mod, "Combined_Backend", None) or getattr(mod, "PyroelectricBackend", None) or mod.Keithley6517B_Backend
    b = cls()
    if rel in PYRO:
        lake = MagicMock()
        lake.query.side_effect = lambda c: "LSCI,MODEL340,1,1" if "IDN" in c and "L340" in rel else (
            "LSCI,MODEL350,1,1" if "IDN" in c else "0")
        b.rm = MagicMock()
        b.rm.open_resource.return_value = lake
        if "L340" in rel:
            monkeypatch.setattr(mod.PyroelectricBackend, "prepare_loop", lambda self, i: {
                "sp_limit": 400.0, "max_current": 3, "max_range": 5})
    p = dict(keithley_visa="K", lakeshore_visa="L", cryocon_visa="C", source_voltage=10.0, voltage=10.0,
             max_abs_voltage=10.0, delay=0, input="A", sensor="A", start_temp=100.0, end_temp=200.0, rate=1.0,
             cutoff=250.0, safety_cutoff=250.0)
    with pytest.raises(Exception, match="(?i)not a.*6517B"):
        b.initialize_instruments(p)
    assert set(meter.sent) <= {"*IDN?"}, meter.sent
    assert b.keithley is None


def test_poling_puts_the_meter_in_amps_before_the_output_goes_on(monkeypatch):
    """In volts its input is an open circuit and the sample would not be poled."""
    mod, clock = _load65(POLING, monkeypatch)
    meter = Source(clock)
    monkeypatch.setattr(mod, "Keithley6517B", lambda *a, **k: k6517b(meter))
    b = mod.Keithley6517B_Backend()
    b.initialize_instruments({"keithley_visa": "K", "voltage": 500.0})
    assert b.set_voltage(500.0) and float(meter.replies[":SOUR:VOLT?"]) == 500.0
    assert [(f, float(v)) for f, v in meter.volts_when_on] == [("CURR", 0)]
    zch = [c for c in meter.sent if "ZCH" in c]
    assert ":SENS:CURR:RANG:AUTO 0;:SENS:CURR:RANG 0.02" in meter.sent
    order = [next(i for i, c in enumerate(meter.sent) if c.upper().startswith(want)) for want in (
        "*RST", ":SYST:ZCH ON", ":SENS:FUNC 'CURR'", ":SENS:CURR:RANG:AUTO 0", ":SYST:ZCH OFF", "OUTPUT ON")]
    assert order == sorted(order), meter.sent
    assert zch == [":SYST:ZCH ON", ":SYST:ZCH OFF"] and b.close_instruments()[0]


@pytest.mark.parametrize("rel", PYRO, ids=L.ids)
def test_pyro_heater_goes_off_before_the_meter_is_touched(rel, monkeypatch):
    mod, clock = _load65(rel, monkeypatch)
    order = []
    b = object.__new__(mod.PyroelectricBackend)
    b._lock, b.lakeshore, b.keithley, b._last_shutdown_errors = threading.RLock(), MagicMock(), MagicMock(), []
    b.lakeshore.write.side_effect = lambda c, *a: order.append(c)
    b.lakeshore.query.return_value = "0"
    b.keithley.write.side_effect = lambda c: order.append("meter")
    b.keithley.adapter.connection.clear.side_effect = lambda: order.append("meter")
    b.close_instruments()
    assert order[0].startswith("RANGE ") and "meter" in order, order


@pytest.mark.parametrize("folder,name,prop", [
    ("High_Resistance", "IV_K6517B_Simple_Instrument_Control", "resistance"),
    ("High_Resistance", "IV_K6517B_L350_T_Control_Instrument_Control", "resistance"),
    ("Pyroelectricity", "Current_K6517B_Simple_Instrument_Control", "current"),
    ("Pyroelectricity", "Pyroelectric_K6517B_Working_Instrument_Control", "current"),
    ("Pyroelectricity", "Poling_K6517B_Instrument_Control", "current")])
def test_6517b_plain_scripts_take_an_overflow_as_no_reading(folder, name, prop, monkeypatch):
    mod, clock = _load65(SCRIPTS % (folder, name), monkeypatch)
    read = getattr(mod, "_read_" + prop)
    assert read(k6517b(Source(clock, reading=OVERFLOW))) is None
    assert read(k6517b(Source(clock))) == 2e9


@pytest.mark.parametrize("rel", K65 + [CC34, IV65], ids=L.ids)
def test_6517b_volts_or_amps_are_never_saved_as_ohms(rel, monkeypatch):
    mod, clock = _load65(rel, monkeypatch)
    b = object.__new__(getattr(mod, "Combined_Backend", None) or mod.Keithley6517B_Backend)
    for unit in ("NVDC", "NADC"):
        b.keithley = k6517b(Source(clock, reading=GOOD.replace("NOHM", unit)))
        with pytest.raises(ValueError, match="not measuring resistance any more"):
            b._read_resistance()
    b.keithley = k6517b(Source(clock))
    assert b._read_resistance() == 2e9


@pytest.mark.parametrize("rel", [IV65, POLING], ids=L.ids)
def test_6517b_failed_shutdown_does_not_take_an_old_zero_for_output_off(rel, monkeypatch):
    mod, clock = _load65(rel, monkeypatch)
    meter = Source(clock)
    b = object.__new__(mod.Keithley6517B_Backend)
    b._lock, b.keithley, b.is_connected, b._source_enabled = threading.RLock(), k6517b(meter), True, True
    b._current_voltage = 0.0

    def fails():
        meter.waiting.append("0")                # the reply to :SOUR:VOLT?, not read
        raise RuntimeError("shutdown failed")
    b.keithley.shutdown = fails
    write = meter.write

    def stuck_on(cmd, **kw):
        write(cmd, **kw)
        meter.replies[":OUTP?"] = "1"
    meter.write = stuck_on
    meter.replies[":OUTP?"] = "1"
    b.close_instruments()
    assert not b.last_shutdown_confirmed


def test_cc34_a_silent_6517b_in_a_reconnect_can_still_be_switched_off(monkeypatch):
    mod, clock = _load65(CC34, monkeypatch)
    meter = Source(clock)
    monkeypatch.setattr(mod, "Keithley6517B", lambda *a, **k: k6517b(meter))
    b = object.__new__(mod.Combined_Backend)
    b.params, b._verified_visa = {"keithley_visa": "K", "source_voltage": 10.0}, "K"
    del meter.replies["*IDN?"]
    with pytest.raises(ConnectionError, match="did not identify itself"):
        b._open_keithley()
    assert b.keithley is not None


@pytest.mark.parametrize("rel", [IV65, POLING], ids=L.ids)
def test_6517b_not_confirmed_off_stays_until_a_shutdown_is_confirmed(rel, monkeypatch):
    """Closing again, or a Start while the meter is silent, is no proof of output off."""
    mod, clock = _load65(rel, monkeypatch)
    meter = Source(clock)
    monkeypatch.setattr(mod, "Keithley6517B", lambda *a, **k: k6517b(meter))
    b, p = mod.Keithley6517B_Backend(), {"keithley_visa": "K", "voltage": 50.0, "max_abs_voltage": 50.0}
    b.initialize_instruments(p)
    del meter.replies[":OUTP?"], meter.replies["*IDN?"]
    write = meter.write
    meter.write = MagicMock(side_effect=OSError("link lost"))
    b.close_instruments()
    b.close_instruments()
    assert not b.last_shutdown_confirmed and "MANUALLY" in b.last_shutdown_message
    with pytest.raises(Exception):
        b.initialize_instruments(p)
    b.close_instruments()
    assert not b.last_shutdown_confirmed and "MANUALLY" in b.last_shutdown_message
    meter.write, meter.replies["*IDN?"], meter.replies[":OUTP?"] = write, IDN, "1"
    b.initialize_instruments(p)
    b.close_instruments()
    assert b.last_shutdown_confirmed


@pytest.mark.parametrize("message,text", [("", "output state not known"), ("OFF.", "Output is OFF")])
def test_iv_6517b_never_reached_is_not_called_off(message, text, monkeypatch):
    mod, _ = _load65(IV65, monkeypatch)
    g = MagicMock(data_storage={"voltage_applied": []}, data_filepath="")
    g.backend.last_shutdown_confirmed, g.backend.last_shutdown_message = True, message
    mod.HighResistanceIV_GUI._finish_run(g, "error")
    assert text in g.log.call_args_list[0].args[0]


@pytest.mark.parametrize("rel", PYRO, ids=L.ids)
@pytest.mark.parametrize("back", ["0", "5"])
def test_pyro_heater_off_is_read_back(rel, back, monkeypatch):
    mod, _ = _load65(rel, monkeypatch)
    b, lake = object.__new__(mod.PyroelectricBackend), MagicMock()
    b._lock, b.lakeshore, b.keithley, b._last_shutdown_errors = threading.RLock(), lake, None, []
    lake.query.return_value = back
    errors = b.close_instruments()
    assert bool(errors) == (back == "5") and lake.close.called


@pytest.mark.parametrize("rel", PYRO, ids=L.ids)
def test_pyro_sends_no_heater_command_to_another_instrument(rel, monkeypatch):
    mod, _ = _load65(rel, monkeypatch)
    b, lake = mod.PyroelectricBackend(), MagicMock()
    lake.query.return_value = IDN
    b.rm = MagicMock()
    b.rm.open_resource.return_value = lake
    with pytest.raises(Exception, match="(?i)not a Lake Shore"):
        b.initialize_instruments(dict(keithley_visa="K", lakeshore_visa="L", input="A"))
    assert b.lakeshore is None and lake.close.called and not lake.write.called


@pytest.mark.parametrize("idn", ["KEITHLEY INSTRUMENTS INC.,MODEL 2400,1,C30", None])
@pytest.mark.parametrize("folder,name", [
    ("Pyroelectricity", "Current_K6517B_Simple_Instrument_Control"),
    ("Pyroelectricity", "Poling_K6517B_Instrument_Control")])
def test_6517b_plain_scripts_send_nothing_to_another_instrument(folder, name, idn, monkeypatch):
    mod, clock = _load65(SCRIPTS % (folder, name), monkeypatch)
    meter = Source(clock, idn=idn)
    if idn is None:
        del meter.replies["*IDN?"]
    monkeypatch.setattr(mod, "Keithley6517B", lambda *a, **k: k6517b(meter))
    mod.main()
    assert set(meter.sent) <= {"*IDN?"}, meter.sent


def test_poling_script_is_in_amps_on_20_ma_with_the_output_off_first(monkeypatch):
    mod, clock = _load65(SCRIPTS % ("Pyroelectricity", "Poling_K6517B_Instrument_Control"), monkeypatch)
    meter = Source(clock, reading=GOOD.replace("NOHM", "NADC"))
    monkeypatch.setattr(mod, "Keithley6517B", lambda *a, **k: k6517b(meter))
    mod.main(poling_voltage=50.0, duration_s=2)
    sent = [c.upper() for c in meter.sent]
    order = [next(i for i, c in enumerate(sent) if c.startswith(want)) for want in (
        ":OUTP OFF", ":SYST:ZCH ON", ":SENS:FUNC 'CURR'", ":SENS:CURR:RANG:AUTO 0", ":SYST:ZCH OFF", "OUTPUT ON",
        ":SENS:CURR:RANG:AUTO 1", ":MEAS?")]
    assert order == sorted(order), sent
    assert [(f, float(v)) for f, v in meter.volts_when_on] == [("CURR", 0)] and meter.replies[":OUTP?"] == "0"


def test_rt_l340_control_reading_status_has_its_own_column():
    src = open(HR + "L340_T_Control_GUI.py", encoding="utf-8").read()
    head = re.search(r'writer\.writerow\(\["Timestamp",(.*?)\]\)', src, re.S).group(1)
    g = types.SimpleNamespace(_write_row=lambda r: g.rows.append(r), rows=[],
                              backend=types.SimpleNamespace(params={"source_voltage": 10.0}))
    L.load(HR + "L340_T_Control_GUI.py").Integrated_RT_GUI._save_measurement_to_csv(g, 77.0, 0.0, 1e-9, 1e10, 5.0, 32)
    names = ["Timestamp"] + re.findall(r'"([^"]+)"', head)
    assert len(names) == len(g.rows[0]) and names[-1] == "LS340 Reading Status" and g.rows[0][-1] == 32


@pytest.mark.parametrize("name", ["Control", "Sensing"])
def test_ccr_6517b_volts_are_never_saved_as_ohms(name):
    mod, meter = L.load(HR + f"CCR_T_{name}_GUI.py"), MagicMock()
    for unit in ("NVDC", "NADC"):
        meter.query.return_value = GOOD.replace("NOHM", unit)
        with pytest.raises(ValueError, match="not measuring resistance any more"):
            mod.read_6517b_resistance(meter)
    meter.query.return_value = GOOD
    assert mod.read_6517b_resistance(meter) == 2e9
    meter.query.return_value = OVERFLOW
    assert math.isnan(mod.read_6517b_resistance(meter))
