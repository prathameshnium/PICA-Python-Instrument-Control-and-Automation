"""Passive E4980A T-scan (Lakeshore 350): a lost link keeps the points already
measured, and one false reading at/above 400 K does not end the run. The real
backend sweep and the real worker loop run against scripted instruments."""

import math
import os
import queue
import sys
import threading
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from pica.keysight import Temprature_Scan_Passive_E4980A_GUI as mod

FREQS = [1e3, 1e4, 1e5]


class LinkLost(Exception):
    pass


class FakeVisa350:
    """Answers KRDG? from a script, then 300 K. An exception is raised."""

    def __init__(self, temps=()):
        self.temps = list(temps)
        self.range = 3
        self.writes = []

    def query(self, cmd):
        if cmd == "KRDG? A":
            value = self.temps.pop(0) if self.temps else 300.0
            if isinstance(value, Exception):
                raise value
            return f"{value}\r\n"
        if cmd == "RANGE? 1":
            return f"{self.range}\r\n"
        if cmd == "HTR? 1":
            return "+00.0\r\n"
        raise AssertionError(cmd)

    def write(self, cmd):
        self.writes.append(cmd)
        assert cmd == "RANGE 1,0", cmd
        self.range = 0


class FakeLCR:
    def __init__(self, fail_at=()):
        self.n = 0
        self.fail_at = set(fail_at)      # 1-based measurement numbers

    def perform_measurement(self, freq, delay):
        self.n += 1
        if self.n in self.fail_at:
            raise LinkLost("VI_ERROR_TMO")
        return 50.0, -1000.0, 0


@pytest.fixture(autouse=True)
def no_waits():
    with patch.object(mod.time, "sleep", lambda s: None):
        yield


def backend_with(temps=(), fail_at=()):
    backend = object.__new__(mod.Combined_Backend)
    backend.params = {"delay": 0.0}
    ls = object.__new__(mod.Lakeshore350_Backend)
    ls.instrument = FakeVisa350(temps)
    ls.passive_mode = False
    backend.lakeshore = ls
    backend.lcr = FakeLCR(fail_at)
    return backend


def run_worker(backend, cycles):
    """Run the real worker until `cycles` sweeps were queued, or it ends."""
    gui = object.__new__(mod.Integrated_CT_GUI)
    gui.backend = backend
    gui.frequencies = FREQS
    gui.is_running = True
    gui.stop_event = threading.Event()
    gui.reconnects = 0

    class Q(queue.Queue):
        def put(self, item, *a, **k):
            super().put(item, *a, **k)
            if isinstance(item, tuple) and item[0] == "CYCLE":
                self.seen = getattr(self, "seen", 0) + 1
                if self.seen >= cycles:
                    gui.is_running = False

    def reconnect(attempt):
        gui.reconnects += 1
        return gui.reconnects < 10

    gui.data_queue = Q()
    gui._reconnect_with_backoff = reconnect
    gui._measurement_worker()
    items = []
    while not gui.data_queue.empty():
        items.append(gui.data_queue.get())
    assert not [i for i in items if isinstance(i, tuple) and i[0] == "ERROR"], items
    return gui, items


def sweeps(items):
    return [i[1] for i in items if isinstance(i, tuple) and i[0] == "CYCLE"]


def test_points_before_a_lost_link_are_saved_once():
    gui, items = run_worker(backend_with(fail_at=[3]), cycles=2)
    first, second = sweeps(items)
    assert [p[1] for p in first["points"]] == FREQS[:2]
    assert [p[1] for p in second["points"]] == FREQS
    assert first["points"] is not second["points"]
    assert first["wall_time"] and first["heater"] == 0.0
    assert gui.reconnects == 1
    assert gui.backend.take_partial_cycle() is None


def test_thermometer_lost_mid_sweep_keeps_the_points_too():
    _, items = run_worker(backend_with([300.0, LinkLost("TMO")]), cycles=2)
    assert [len(c["points"]) for c in sweeps(items)] == [1, 3]


def test_repeated_failures_never_repeat_or_invent_points():
    # Fails at the first point of three sweeps, then a full one.
    gui, items = run_worker(backend_with(fail_at=[1, 2, 3]), cycles=1)
    assert [len(c["points"]) for c in sweeps(items)] == [3]
    assert gui.reconnects == 3


def test_failure_before_the_sweep_does_not_resend_the_old_one():
    backend = backend_with(fail_at=[2])
    with pytest.raises(LinkLost):
        backend.measure_frequency_sweep(FREQS, 0.0)
    with patch.object(backend.lakeshore, "get_heater_output",
                      side_effect=LinkLost("TMO")):
        with pytest.raises(LinkLost):
            backend.measure_frequency_sweep(FREQS, 0.0)
    assert backend.take_partial_cycle() is None


@pytest.mark.parametrize("false_reading", [400.0, 999.0])
def test_one_false_high_reading_does_not_end_the_run(false_reading):
    backend = backend_with([300.0, false_reading, 301.0])
    _, items = run_worker(backend, cycles=2)
    assert "KILL" not in items
    assert backend.lakeshore.instrument.writes == []       # heater untouched
    temps = [p[0] for c in sweeps(items) for p in c["points"]]
    assert temps == [300.0, 301.0, 300.0, 300.0, 300.0, 300.0]
    logs = [i for i in items if isinstance(i, str) and "not confirmed" in i]
    assert len(logs) == 1 and f"{false_reading:.3f} K" in logs[0]


@pytest.mark.parametrize("second", [400.0, 405.0, 0.0, math.nan, math.inf])
def test_unless_cleared_a_high_reading_still_kills(second):
    # Anything but a clear reading below 400 K leaves the kill in force.
    backend = backend_with([300.0, 401.0, second])
    _, items = run_worker(backend, cycles=99)
    assert items[-1] == "KILL"
    assert backend.kill_heater_confirmed is True
    assert backend.lakeshore.instrument.range == 0
    points = sweeps(items)[-1]["points"]
    assert points[-1][0] == 401.0 and math.isnan(points[-1][2])
    assert backend.lcr.n == 1                 # nothing measured while hot


@pytest.mark.parametrize("bad", [LinkLost("TMO"), "", "garbled"])
def test_a_failed_second_reading_leaves_the_kill_in_force(bad):
    # Nothing says T is safe, so do not leave for the reconnect loop.
    backend = backend_with([300.0, 401.0, bad])
    gui, items = run_worker(backend, cycles=99)
    assert items[-1] == "KILL" and gui.reconnects == 0
    assert backend.lakeshore.instrument.range == 0
    assert [len(c["points"]) for c in sweeps(items)] == [2]


def test_bus_dead_after_a_hot_reading_ends_the_run_unconfirmed():
    backend = backend_with([300.0, 401.0, LinkLost("TMO")])
    with patch.object(backend.lakeshore, "set_heater_range",
                      side_effect=LinkLost("TMO")):
        _, items = run_worker(backend, cycles=99)
    assert items[-1] == "KILL"
    assert backend.kill_heater_confirmed is False     # GUI: turn it off by hand
