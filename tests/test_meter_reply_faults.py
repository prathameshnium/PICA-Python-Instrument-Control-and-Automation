"""26 Dec 2026: a late or damaged meter reply is one missed reading and never
ends the run (6517B, SR830, E4980A); the 6221 I-V window does not close before
the 6221 has been read back. Real run loops on simulated instruments."""
import math
import os
import queue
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
    adapter = Fake()
    adapter.connection = meter            # as with a real VISA session
    return Keithley6517B(adapter)


# ------------------------------------------------------------------ 6517B R-T

def _k65_run(rel, monkeypatch, bad, keeps=True, until=1200, dead=None):
    mod, clock = L.load(rel), L.Clock()
    monkeypatch.setattr(mod, "time", clock)
    meter = Meter(clock, {":READ?": "+2.000000E+09NOHM,+0000012.5SECS,+00003RDNG#", "OUTP?": "1"}, bad, keeps)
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
    assert r.meter.clears == 1 and "read miss 1: not a 6517B reading" in r.log, r.log
    assert _nans(r.ohms) == 1 and {v for v in r.ohms if not math.isnan(v)} == {2e9}, (r.ohms, r.log)
    assert all(math.isfinite(t) for t in r.temps)


@pytest.mark.parametrize("rel", K65, ids=L.ids)
@pytest.mark.parametrize("keeps", [True, False])
@pytest.mark.parametrize("late", [[(":READ?", 4)], [(":READ?", 4), ("OUTP?", 1)]])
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
def test_k6517b_zero_check_reading_is_reported(rel, monkeypatch):
    """+9.91E37: zero check is on, for example after a power cut. Not silent."""
    r = _k65_run(rel, monkeypatch, {(":READ?", n): "+9.91E37" for n in range(4, 500)})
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
