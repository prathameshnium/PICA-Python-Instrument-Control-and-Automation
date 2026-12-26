"""The ten R-T windows that read a 2182 stay alive while it measures (SPLIT-READ-1).

All instruments share one GPIB bus. Here a program that waits in read() for the
2182 stops the clock of everything else, as on the real bus, so a blocking
reading shows up as a late cutoff or a frozen window."""
import importlib.util
import math
import os
import sys
import types
from unittest.mock import MagicMock

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)
K = "pica/keithley/"
CONTROL = [K + "k6221_2182/RT_K6221_K2182_L350_T_Control_GUI.py",
           K + "k6221_2182/RT_K6221_K2182_L340_T_Control_GUI.py",
           K + "k2400_2182/RT_K2400_K2182_T_Control_GUI.py",
           K + "k2400_2182/RT_K2400_K2182_L340_T_Control_GUI.py"]
SENSING = [K + f"k6221_2182/RT_K6221_K2182_{c}_T_Sensing_GUI.py" for c in ("L350", "L340", "CC34")] + [
    K + f"k2400_2182/RT_K2400_K2182_{c}_T_Sensing_GUI.py" for c in ("L350", "L340", "CC34")]
ALL = CONTROL + SENSING
DELTA = [K + f"delta_mode/Delta_RT_K6221_K2182_{c}_T_Control_GUI.py" for c in ("L350", "L340")]
_ids = os.path.basename
_mods = {}


def text_of(rel):
    with open(os.path.join(REPO, rel), encoding="utf-8") as fh:
        return fh.read()


def load(rel):
    if rel not in _mods:
        spec = importlib.util.spec_from_file_location("split_" + _ids(rel)[:-3], os.path.join(REPO, rel))
        _mods[rel] = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(_mods[rel])
    return _mods[rel]


class VisaIOError(Exception):
    pass


class Clock:
    now = 100.0

    def monotonic(self):
        return self.now

    time = monotonic

    def sleep(self, seconds):
        self.now += seconds


class K2182:
    """mode: ok, hung (never ready), dead (no answer at all), nsup (no serial
    poll), zero (serial poll always 0)."""

    def __init__(self, clock, mode="ok", takes=4.0):
        self.clock, self.mode, self.takes = clock, mode, takes
        self.timeout, self.queue, self.done, self.log = 30000, None, None, []
        self.value, self.esr, self.closed, self.stamp = 1e-3, 0, False, False

    def _bus(self):
        self.clock.now += 0.005
        if self.mode == "dead":
            self.clock.now += self.timeout / 1000
            raise VisaIOError("VI_ERROR_TMO")

    def _update(self):
        if self.done is not None and self.clock.now >= self.done[0] and self.mode != "hung":
            kind = self.done[1]
            self.done = None
            if self.stamp:
                self.value = self.clock.now * 1e-3     # says when it was measured
            if kind == "READ":
                self.queue = f"{self.value:.6E},{self.value:.6E}"
            else:
                self.esr = 1

    def write(self, command):
        self._bus()
        self._update()
        self.log.append(command)
        if command == ":READ?":
            self.done = (self.clock.now + self.takes, "READ")
        elif command == ":INIT":
            self.done = (self.clock.now + self.takes, "INIT")
        elif command in (":ABOR", "*RST", "*rst"):
            self.done = None

    def read_stb(self):
        self._bus()
        if self.mode == "nsup":
            raise VisaIOError("VI_ERROR_NSUP_OPER (-1073807257)")
        self._update()
        return 16 if self.queue is not None and self.mode != "zero" else 0

    def read(self):
        self._bus()
        self._update()
        assert self.queue is not None, "read() before the 2182 was ready blocks the bus"
        reply, self.queue = self.queue, None
        return reply

    def query(self, command):
        self._bus()
        self._update()
        self.log.append(command)
        if command == "*ESR?":
            reply, self.esr = str(self.esr), 0
            return reply
        if command == ":FETC?":
            return f"{self.value:.6E},{self.value:.6E}"
        if command == "*IDN?":
            return "KEITHLEY INSTRUMENTS INC.,MODEL 2182,1,A07"
        raise AssertionError(command)

    def query_ascii_values(self, command):
        raise AssertionError("one blocking read: the bus would be held")

    def clear(self):
        self._bus()
        self.queue = self.done = None
        self.log.append("clear")

    def close(self):
        self.closed = True


class Root:
    def __init__(self, clock):
        self.clock, self.jobs, self.n, self.longest = clock, {}, 0, 0.0

    def after(self, ms, fn, *args):
        self.n += 1
        self.jobs[self.n] = (self.clock.now + ms / 1000, fn, args)
        return self.n

    def after_cancel(self, job):
        self.jobs.pop(job, None)

    def run(self, seconds, until=lambda: False):
        end = self.clock.now + seconds
        while self.jobs and not until():
            job = min(self.jobs, key=lambda j: self.jobs[j][0])
            due, fn, args = self.jobs[job]
            if due > end:
                break
            del self.jobs[job]
            self.clock.now = max(self.clock.now, due)
            begin = self.clock.now
            fn(*args)
            self.longest = max(self.longest, self.clock.now - begin)


def rig(rel, monkeypatch, mode="ok", rate=60.0, t0=290.0, cutoff=305.0, takes=4.0):
    """The real window class and backend on fakes, in the middle of a run.
    T rises by rate K/min."""
    mod, clock = load(rel), Clock()
    monkeypatch.setattr(mod.SplitRead, "use_opc", False)
    monkeypatch.setattr(mod, "time", clock)
    gui = object.__new__(next(v for k, v in vars(mod).items() if k.startswith("VT_GUI")))
    be = object.__new__(next(v for k, v in vars(mod).items() if k.startswith("VT_Backend")))
    root = Root(clock)
    start = clock.now
    temp = lambda *a: t0 + rate / 60 * (clock.now - start)
    be.k2182 = K2182(clock, mode, takes)
    be.k6221 = be.k2400 = MagicMock()
    be.k6221.query = lambda c: "1" if "OUTP" in c else "0"
    be.meter, be.control_input, be.last_compliance_tripped = None, "A", False
    be._check_compliance_tripped = lambda: False
    be.get_temperature, be.read_temperature = temp, temp
    be.get_reading_status = lambda *a: 0
    link = types.SimpleNamespace(query=lambda c: "0" if "RDGST" in c else f"{temp():.4f}",
                                 write=lambda c: None, clear=lambda: None, close=lambda: None)
    be.lakeshore = be.cryocon = link
    events = []
    be.shutdown = lambda *a, **k: events.append(("shutdown", clock.now)) or True
    gui.backend, gui.root = be, root
    logs, rows = [], []
    gui.log = lambda m: logs.append((clock.now, str(m)))
    for name in ("line_main", "ax_main", "canvas", "start_button", "stop_button", "set_ui_state",
                 "_set_banner", "_beep", "_check_heater_status", "_rescue_pending_rows", "_set_keep_awake",
                 "_flush_pending_rows", "_source_warning", "_refresh_plot"):
        setattr(gui, name, MagicMock(return_value=""))
    gui._pending_rows, gui._plot_dirty = [], False
    gui._write_row = lambda cells: rows.append((clock.now, float(cells[0]), float(cells[1])))
    gui._write_or_buffer = lambda path, row: rows.append(
        (clock.now, float(row.split(",")[0]), float(row.split(",")[1])))
    gui.data_storage = {"temperature": [], "voltage": [], "resistance": []}
    gui.data_filepath, gui.start_time = "x", clock.now
    gui.params = dict(rate=rate, cutoff=cutoff, end_temp=cutoff - 0.001 if rate else 0, current_ma=1.0,
                      delay_s=1.0, sensor="A", ls_visa="", compliance_v=10)
    gui.is_running, gui.experiment_state = True, "ramping"
    gui._comm_failures, gui._after_id = 0, None
    if hasattr(mod, "MeterRetry") and "CC34" not in rel:
        source = types.SimpleNamespace(state="1")
        be.source = source
        be.meter = mod.MeterRetry("K2182", gui.log,
                                  check=lambda: mod.source_is_on(lambda c: source.state, "source"))
    root.after(100, gui._experiment_loop)
    return types.SimpleNamespace(mod=mod, clock=clock, gui=gui, be=be, root=root, temp=temp,
                                 events=events, logs=logs, rows=rows, start=start, k=be.k2182)


@pytest.fixture
def make(monkeypatch):
    return lambda rel, **kw: rig(rel, monkeypatch, **kw)


def block(rel):
    t = text_of(rel)
    return t[t.index("# === SPLIT 2182 READ BLOCK"):t.index("# === end of SPLIT 2182 READ BLOCK")]


def test_all_copies_are_the_same():
    assert len({block(rel) for rel in ALL}) == 1 and block(ALL[0]).isascii()
    def cutoff(rel):
        s = text_of(rel)
        i = s.index("    def _cutoff_while_reading(self):")
        return s[i:s.index("    def _experiment_loop(self):", i)]
    assert len({cutoff(rel) for rel in CONTROL}) == 1


@pytest.mark.parametrize("rel", ALL, ids=_ids)
def test_a_healthy_run_gives_one_row_per_reading_and_never_blocks(rel, make):
    r = make(rel, rate=0.0)
    r.root.run(60)
    assert 10 <= len(r.rows) <= 13 and all(v == 1e-3 for _t, _T, v in r.rows)
    assert r.root.longest < 0.2
    assert len(r.root.jobs) == 1                       # one loop only
    assert r.k.log.count(":TRAC:CLE") == r.k.log.count(":READ?")


@pytest.mark.parametrize("mode, limit", [("ok", 2.0), ("hung", 2.0), ("dead", 7.0), ("nsup", 2.0), ("zero", 2.0)])
@pytest.mark.parametrize("rel", CONTROL, ids=_ids)
def test_the_cutoff_acts_while_the_2182_is_busy_or_silent(rel, mode, limit, make):
    r = make(rel, mode=mode, rate=30.0, cutoff=305.0)       # crossed after 30 s
    r.gui.params["end_temp"] = 1e9
    r.root.run(120, until=lambda: r.events)
    assert r.events, r.logs[-3:]
    assert r.events[0][1] - (r.start + 30) <= limit
    assert any("cutoff" in m for _t, m in r.logs) and r.gui.experiment_state == "idle"
    r.root.run(60)
    assert len(r.events) == 1 and not r.root.jobs


@pytest.mark.parametrize("rel", CONTROL, ids=_ids)
def test_the_cutoff_of_a_cooling_run(rel, make):
    r = make(rel, mode="hung", rate=-30.0, t0=290.0, cutoff=280.0)
    r.gui.params["end_temp"] = -1e9
    r.root.run(120, until=lambda: r.events)
    assert r.events and r.events[0][1] - (r.start + 20) <= 2.0


@pytest.mark.parametrize("rel", ALL, ids=_ids)
def test_stop_in_the_middle_of_a_reading(rel, make):
    r = make(rel, mode="hung", rate=0.0)
    r.root.run(5)
    sent = len(r.k.log)
    r.gui.stop_experiment()
    assert r.events and r.clock.now - r.events[0][1] < 0.5
    r.root.run(60)
    assert len(r.k.log) == sent and not r.root.jobs


@pytest.mark.parametrize("mode", ["nsup", "zero"])
@pytest.mark.parametrize("rel", ALL, ids=_ids)
def test_an_adapter_without_serial_poll_goes_the_other_way(rel, mode, make):
    r = make(rel, mode=mode, rate=0.0)
    r.be.reconnect = lambda: pytest.fail("a reconnect switches the source off and on")
    r.root.run(80)
    good = [v for _t, _T, v in r.rows if v == 1e-3]
    assert len(good) >= 5 and "*ESR?" in r.k.log
    assert sum("*ESR?" in m for _t, m in r.logs) == 1
    assert len(r.rows) == len(good)
    # A new session on the same adapter does not try the first way again.
    r.be.k2182 = K2182(r.clock, mode)
    n = len(r.rows)
    r.root.run(20)
    assert len(r.rows) >= n + 3 and sum("*ESR?" in m for _t, m in r.logs) == 1


@pytest.mark.parametrize("rel", [r for r in ALL if "CC34" not in r], ids=_ids)
def test_a_hung_2182_gives_nan_rows_and_comes_back(rel, make):
    r = make(rel, rate=0.0)
    r.root.run(12)
    r.k.mode = "hung"
    r.root.run(150)
    assert any(math.isnan(v) for _t, _T, v in r.rows) and not r.events
    n = len(r.rows)
    r.k.mode, r.k.value = "ok", 2e-3
    r.root.run(120)
    assert r.rows[-1][2] == 2e-3
    assert all(math.isnan(v) or v == 2e-3 for _t, _T, v in r.rows[n + 1:])


@pytest.mark.parametrize("rel", [r for r in ALL if "CC34" not in r], ids=_ids)
def test_an_old_reply_is_never_taken(rel, make):
    r = make(rel, rate=0.0)
    r.k.queue = "+9.000000E+00,+9.000000E+00"
    r.root.run(20)
    assert r.rows and all(v == 1e-3 for _t, _T, v in r.rows)


@pytest.mark.parametrize("rel", [r for r in ALL if "CC34" not in r], ids=_ids)
def test_a_lost_controller_drops_the_reading_under_way(rel, make):
    r = make(rel, rate=0.0)
    r.root.run(2)
    split = r.be.split
    assert split.pending
    r.be.lakeshore = types.SimpleNamespace(try_later=lambda *a: None)
    r.gui._link_lost(Exception("x"), r.gui._experiment_loop)
    assert not split.pending and split.dirty and split.result is None


def test_an_overflow_is_nan_and_not_a_miss(make):
    r = make(ALL[0], rate=0.0)
    r.k.value = 9.9e37
    r.root.run(20)
    assert r.rows and all(math.isnan(v) for _t, _T, v in r.rows) and r.be.meter.misses == 0


@pytest.mark.parametrize("rel", DELTA, ids=_ids)
def test_delta_cutoff_comes_before_the_6221_is_asked(rel):
    t = text_of(rel)
    loop = t[t.index("    def _update_measurement_loop(self):"):]
    assert loop.index("SAFETY CUTOFF REACHED") < loop.index("get_delta_measurement")
    assert "self.keithley.timeout = 10000" in t
    mod = load(rel)
    gui = object.__new__(mod.Advanced_Delta_GUI)
    asked, stopped = [], []
    gui.is_running, gui.params = True, dict(rate=1.0, cutoff=300.0, end_temp=290.0, current=1e-6)
    gui.log = lambda m: None
    gui.backend = MagicMock(meter=None)
    gui.backend.get_temperature.return_value = 301.0
    gui.backend.get_reading_status.return_value = 0
    gui.backend.get_delta_measurement.side_effect = lambda: asked.append(1)
    gui._read_temperature_status = lambda: (301.0, 0)
    gui.stop_measurement = lambda: stopped.append(1)
    gui._update_measurement_loop()
    assert stopped == [1] and asked == []


@pytest.mark.parametrize("rel", DELTA + [r for r in ALL if "CC34" not in r], ids=_ids)
def test_one_timer_slot(rel):
    mod = load(rel)
    gui = object.__new__(next(v for k, v in vars(mod).items() if k.startswith(("VT_GUI", "Advanced_Delta"))))
    gui.root = Root(Clock())
    gui._loop_later(100, print)
    gui._loop_later(100, print)
    assert len(gui.root.jobs) == 1
    gui._cancel_loop()
    assert not gui.root.jobs


@pytest.mark.parametrize("rel", [r for r in ALL if "CC34" not in r], ids=_ids)
def test_a_voltage_is_not_kept_while_the_source_check_fails(rel, make):
    """After an outage the source is asked first. If that fails, the reading
    of then must not be saved later with the temperature of later."""
    r = make(rel, rate=60.0, cutoff=1e6)
    r.gui.params["end_temp"] = 1e6
    r.k.stamp = True
    r.root.run(8)
    r.be.source.state = "0"
    r.be.meter.recheck()
    r.root.run(60)
    assert math.isnan(r.rows[-1][2])
    r.be.source.state = "1"
    r.root.run(120)
    good = [(t, v * 1e3) for t, _T, v in r.rows if not math.isnan(v)]
    assert good[-1][0] > r.clock.now - 10              # it goes on afterwards
    assert all(saved - measured < 1.0 for saved, measured in good)


@pytest.mark.parametrize("rel", [r for r in ALL if "CC34" not in r], ids=_ids)
def test_resting_is_not_counted_as_a_miss(rel, make):
    r = make(rel, rate=0.0)
    r.root.run(3)
    m = r.be.meter
    r.be.split.drop()
    m.misses, m.next_try = 3, r.clock.now              # the rest is over just now
    assert math.isnan(r.be.get_measurement(*(["A"] if "L340_T_Sensing" in rel else []))[1])
    assert m.misses == 3


@pytest.mark.parametrize("rel", ALL, ids=_ids)
def test_a_dead_session_does_not_end_the_loop(rel, make):
    class Dead(K2182):
        ready = False

        def __setattr__(self, name, value):
            if name == "timeout" and self.ready:
                raise VisaIOError("VI_ERROR_INV_OBJECT")
            object.__setattr__(self, name, value)
    r = make(rel, rate=0.0)
    r.be.k2182 = Dead(r.clock, "dead")
    r.be.k2182.timeout = 2000
    r.be.k2182.ready = True
    r.gui._schedule_reconnect = lambda: r.events.append("reconnect")
    r.root.run(30)
    assert r.events == ["reconnect"] if "CC34" in rel else (r.root.jobs and r.rows)


@pytest.mark.parametrize("rel", ALL, ids=_ids)
def test_the_reader_ends_with_the_run(rel, make):
    r = make(rel, mode="hung", rate=0.0)
    r.root.run(3)
    assert r.be.split.pending
    del r.be.shutdown                                  # the real one
    r.be.lakeshore = r.be.cryocon = None
    r.be._source_off = lambda *a: ""
    r.be.shutdown()
    assert r.be.split is None and r.be.k2182 is None and r.k.closed and "clear" in r.k.log
