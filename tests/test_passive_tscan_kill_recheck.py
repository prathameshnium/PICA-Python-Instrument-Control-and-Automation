"""The five other passive T-scans (E4980A and Alpha-AN, with Cryocon 34, LS340
and LS350): one false reading at/above 400 K does not end the run, a real one
still does, and a lost link keeps the points already measured. The real
backend sweep and the real worker loop run against scripted instruments."""

import importlib
import math
import os
import queue
import sys
import threading
import types
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

FREQS = [1e3, 1e4, 1e5]
PROGRAMS = {
    "CC34_E4980A": ("pica.keysight.Temprature_Scan_Passive_CC34_E4980A_GUI", "cc34"),
    "L340_E4980A": ("pica.keysight.Temprature_Scan_Passive_L340_E4980A_GUI", "l340"),
    "L350_Alpha": ("pica.novocontrol.Temprature_Scan_Passive_AlphaAN_GUI", "l350"),
    "CC34_Alpha": ("pica.novocontrol.Temprature_Scan_Passive_CC34_AlphaAN_GUI", "cc34"),
    "L340_Alpha": ("pica.novocontrol.Temprature_Scan_Passive_L340_AlphaAN_GUI", "l340"),
}
ALPHA = [n for n in PROGRAMS if n.endswith("Alpha")]
E4980A = [n for n in PROGRAMS if n.endswith("E4980A")]
LAKESHORE = [n for n in PROGRAMS if n.startswith("L3")]


class LinkLost(Exception):
    pass


class FakeController:
    """Temperatures from a script, then 300 K. A tuple is (K, RDGST code);
    an exception is raised; anything else is the raw reply."""

    def __init__(self, temps):
        self.temps = list(temps)
        self.status = 0
        self.range = 3
        self.writes = []
        self.dead_writes = False

    def _next(self):
        value = self.temps.pop(0) if self.temps else 300.0
        value, self.status = value if isinstance(value, tuple) else (value, 0)
        if isinstance(value, Exception):
            raise value
        return f"{value}"

    def query(self, cmd):
        if cmd.startswith(("KRDG?", "INPUT?")):
            return self._next()
        if cmd.startswith("RDGST?"):
            return f"{self.status}"
        if cmd.startswith("RANGE?"):
            return f"{self.range}"
        if cmd.startswith("HTR?") or cmd == "HEATER:OUTPWR?":
            return "0.0"
        if cmd == "*OPC?":
            return "1"
        raise AssertionError(cmd)

    def write(self, cmd):
        if self.dead_writes:
            raise LinkLost("VI_ERROR_TMO")
        self.writes.append(cmd)
        self.range = 0

    is_connected = True


class FakeMeter:
    def __init__(self, fail_at, valid):
        self.n, self.fail_at, self.valid = 0, set(fail_at), valid

    def _tick(self):
        self.n += 1
        if self.n in self.fail_at:
            raise LinkLost("VI_ERROR_TMO")

    def perform_measurement(self, freq, delay):
        self._tick()
        return 50.0, -1000.0, 0

    def measure_point(self, freq):
        self._tick()
        return 50.0, -1000.0, freq, self.valid, 0


class Rig:
    def __init__(self, name, temps=(), fail_at=()):
        path, kind = PROGRAMS[name]
        self.mod = mod = importlib.import_module(path)
        self.bus = FakeController(temps)
        self.meter = FakeMeter(fail_at, getattr(mod, "STATUS_RESULT_VALID", 0))
        self.backend = backend = object.__new__(mod.Combined_Backend)
        backend.params = {"delay": 0.0, "sensor": "A"}
        backend.lcr = self.meter
        if kind == "cc34":
            ctl = object.__new__(mod.Cryocon34_Backend)
            ctl.link, ctl.channel, ctl.log = self.bus, "A", lambda m: None
            ctl.heater_query, ctl.heater_probed = "HEATER:OUTPWR?", True
            ctl.status_reports = 0
            backend.cryocon = ctl
        else:
            cls = (mod.Lakeshore340_Backend if kind == "l340"
                   else mod.Lakeshore350_Backend)
            ctl = object.__new__(cls)
            ctl.instrument, ctl.passive_mode = self.bus, True
            backend.lakeshore = ctl
        self.gui = gui = object.__new__(mod.Integrated_CT_GUI)
        gui.backend, gui.frequencies = backend, FREQS
        gui.is_running, gui.stop_event = True, threading.Event()
        gui.start_time = 0.0
        gui.data_queue = queue.Queue()
        self.reconnects = 0

    def items(self):
        out = []
        while not self.gui.data_queue.empty():
            out.append(self.gui.data_queue.get())
        return out

    def run(self, cycles):
        """Run the real worker until `cycles` sweeps are queued, or it ends."""
        gui, real_put = self.gui, self.gui.data_queue.put
        seen = []

        def put(item, *a, **k):
            real_put(item, *a, **k)
            if isinstance(item, tuple) and item[0] == "CYCLE":
                seen.append(1)
                gui.is_running = len(seen) < cycles

        def reconnect(attempt):
            self.reconnects += 1
            return self.reconnects < 10

        gui.data_queue.put = put
        gui._reconnect_with_backoff = reconnect
        gui._measurement_worker()
        items = self.items()
        assert not [i for i in items if isinstance(i, Exception)
                    or isinstance(i, tuple) and i[0] == "ERROR"], items
        return items


@pytest.fixture(autouse=True)
def no_waits():
    with patch("time.sleep", lambda s: None):
        yield


def sweeps(items):
    return [i[1] for i in items if isinstance(i, tuple) and i[0] == "CYCLE"]


def warnings(items):
    return [i for i in items if isinstance(i, str) and "not confirmed" in i]


every = pytest.mark.parametrize("name", PROGRAMS)


@every
@pytest.mark.parametrize("false_reading", [400.0, 999.0])
def test_one_false_high_reading_does_not_end_the_run(name, false_reading):
    rig = Rig(name, [300.0, false_reading, 301.0])
    items = rig.run(2)
    assert "KILL" not in items and rig.bus.writes == []
    temps = [p[0] for c in sweeps(items) for p in c["points"]]
    assert temps == [300.0, 301.0, 300.0, 300.0, 300.0, 300.0]
    logs = warnings(items)
    assert len(logs) == 1 and f"{false_reading:.3f} K" in logs[0]


@every
@pytest.mark.parametrize(
    "second", [400.0, 405.0, 0.0, -5.0, math.nan, LinkLost("TMO"), "", "junk"])
def test_unless_cleared_a_high_reading_still_kills(name, second):
    # Cryocon status replies are asked again in place, so repeat the reply.
    rig = Rig(name, [300.0, 401.0] + [second] * 6)
    items = rig.run(99)
    assert items[-1] == "KILL" and rig.reconnects == 0
    assert rig.bus.range == 0 and rig.bus.writes
    (cycle,) = sweeps(items)
    last = cycle["points"][-1]
    assert len(cycle["points"]) == 2
    assert last[0] == 401.0 and math.isnan(last[2]) and last[4] == -1
    assert rig.meter.n == 1                     # nothing measured while hot
    assert warnings(items) == []


@pytest.mark.parametrize("name", LAKESHORE)
def test_a_second_reading_flagged_bad_does_not_cancel_the_kill(name):
    rig = Rig(name, [300.0, 401.0, (350.0, 32)])        # RDGST? overrange
    assert rig.run(99)[-1] == "KILL" and rig.bus.range == 0


@pytest.mark.parametrize("name", [n for n in LAKESHORE if "L340" in n])
def test_the_status_of_a_rejected_reading_is_logged_not_kept(name):
    rig = Rig(name, [300.0, 301.0, (999.0, 32), 302.0])
    (cycle,) = sweeps(rig.run(1))
    assert cycle["reading_status"] == [(999.0, FREQS[2], 32)]
    assert cycle["last_reading_status"] == 0


@pytest.mark.parametrize("name", [n for n in LAKESHORE if "L340" in n])
@pytest.mark.parametrize("codes", [(0, 32, 0), (0, 0, 32)])
def test_the_status_logged_is_that_of_the_last_saved_point(name, codes):
    rig = Rig(name, [(300.0, c) for c in codes], fail_at=[3])
    cycle = sweeps(rig.run(2))[0]
    assert len(cycle["points"]) == 2
    assert cycle["last_reading_status"] == codes[1]


@every
def test_the_second_reading_waits_a_moment(name):
    rig, waits = Rig(name, [999.0]), []
    with patch("time.sleep", waits.append):
        rig.run(1)
    assert rig.mod.KILL_CONFIRM_WAIT_S in waits


@every
def test_a_dead_bus_after_a_hot_reading_ends_the_run_unconfirmed(name):
    rig = Rig(name, [300.0, 401.0, LinkLost("TMO")])
    rig.bus.dead_writes = True
    assert rig.run(99)[-1] == "KILL"
    flag = ("heater_off_confirmed" if name == "L350_Alpha"
            else "kill_heater_confirmed")
    assert getattr(rig.backend, flag) is False


@every
def test_points_before_a_lost_meter_are_saved_once(name):
    rig = Rig(name, fail_at=[3])
    first, second = sweeps(rig.run(2))
    assert [p[1] for p in first["points"]] == FREQS[:2]
    assert [p[1] for p in second["points"]] == FREQS
    assert first["wall_time"] and first["heater"] == 0.0
    assert rig.reconnects == 1


@every
def test_points_before_a_lost_controller_are_saved_with_the_warning(name):
    rig = Rig(name, [999.0, 300.0, LinkLost("TMO")])
    items = rig.run(2)
    assert [len(c["points"]) for c in sweeps(items)] == [1, 3]
    assert len(warnings(items)) == 1


@every
def test_repeated_failures_never_repeat_or_invent_points(name):
    rig = Rig(name, fail_at=[1, 2, 3])
    assert [len(c["points"]) for c in sweeps(rig.run(1))] == [3]
    assert rig.reconnects == 3


@pytest.mark.parametrize("name", E4980A)
def test_failure_before_the_sweep_does_not_resend_the_old_one(name):
    rig = Rig(name, fail_at=[2])
    with pytest.raises(LinkLost):
        rig.backend.measure_frequency_sweep(FREQS, 0.0)
    ctl = getattr(rig.backend, "cryocon", None) or rig.backend.lakeshore
    with patch.object(ctl, "get_heater_output", side_effect=LinkLost("TMO")):
        with pytest.raises(LinkLost):
            rig.backend.measure_frequency_sweep(FREQS, 0.0)
    assert rig.backend.take_partial_cycle() is None


@pytest.mark.parametrize("name", ALPHA)
@pytest.mark.parametrize("second, killed", [(300.0, False), (405.0, True),
                                            (LinkLost("TMO"), True)])
def test_the_check_during_an_alpha_outage_is_also_confirmed(name, second, killed):
    rig = Rig(name, [401.0, second])
    rig.gui.stop_event = types.SimpleNamespace(
        is_set=lambda: False, wait=lambda s: False)
    rig.backend.reconnect = lambda: None
    ticks = iter(range(0, 10 ** 7, 100))
    with patch.object(rig.mod.time, "time", lambda: next(ticks)):
        assert rig.gui._reconnect_with_backoff(1) is not killed
    items = rig.items()
    assert ("KILL" in items) is killed
    assert bool(rig.bus.writes) is killed
    assert len(warnings(items)) == (0 if killed else 1)
