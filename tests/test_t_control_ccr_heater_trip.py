"""CCR Temp Control: a tripped heater ends the run and stays off (26 Dec 2026).
Before, the next zone, handover or upshift sent its RANGE and switched the
faulty heater on again. Simulated controllers, fake Tk, no window."""
import csv
import glob
import math
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import parameter_api_test_support as sup  # noqa: E402
from test_t_control_ccr_controller_modes import RM, Sim  # noqa: E402


class TripSim(Sim):
    """HTRST? clears when it is read (350 manual), except a `live` code."""

    def __init__(self, model):
        super().__init__(model)
        self.code, self.live, self.lose = {1: 0, 2: 0}, {1: 0, 2: 0}, []

    def trip(self, n, code):
        self.r[n], self.code[n] = 0, code

    def query(self, cmd):
        if self.lose and cmd == self.lose[0]:
            self.lose.pop(0)
            raise RuntimeError("VI_ERROR_TMO")
        if cmd.startswith("HTRST?"):
            self.sent.append(cmd)
            n = 1 if self.model == "340" else int(cmd.split()[1])
            code, self.code[n] = self.code[n] or self.live[n], 0
            return str(code)
        return super().query(cmd)


def _run(tmp_path, model="350", temp=12.0, mode="zones", target="100"):
    rel, cls = sup.CCR_MODULES[0]
    mod, g, _root = sup.build_gui(rel, cls)
    sim = TripSim(model)
    g.save_dir = str(tmp_path)
    g.ctrl_mode_var.set(mod.CTRL_350 if model == "350" else mod.CTRL_340)
    g._on_ctrl_mode_changed()
    g.ls350.rm = g.ls340.rm = RM(**{f"s{model}": sim})
    g.ls350._sleep = lambda s: None
    g.logs, g.status = [], []
    g.log = g.logs.append
    g._set_status = lambda text, color=None: g.status.append(text)
    g._schedule_poll = lambda ms: None
    g.entries["target"].delete(0, "end")
    g.entries["target"].insert(0, target)
    g.pid_mode_var.set(mode)
    if model == "350":
        g.ls350.connect("GPIB0::12::INSTR")
    else:
        g.ls350.connect("GPIB0::19::INSTR")
    _heat(sim, temp)
    g.start_ramp()
    assert g.is_running, g.logs
    return mod, g, sim


def _heat(sim, t):
    sim.temp = {c: t for c in "ABCD"}


def _ranges_on(sim, since):
    return [c for c in sim.sent[since:] if c.startswith("RANGE ") and not c.endswith("0")]


def _stopped(g, sim, since):
    assert not g.is_running and sim.r == {1: 0, 2: 0}
    assert _ranges_on(sim, since) == []
    assert g.status[-1].startswith("HEATER TRIPPED - RUN STOPPED")
    assert any(m.startswith("CRITICAL: ") and "Run stopped" in m for m in g.logs)


def _notes(tmp_path):
    path = [p for p in glob.glob(os.path.join(str(tmp_path), "*.csv")) if "diagnostics" not in p][0]
    with open(path, encoding="utf-8") as f:
        return "\n".join(",".join(r) for r in csv.reader(f))


@pytest.mark.parametrize("code", [1, 2, 0], ids=["open", "short", "no code (TLIMIT)"])
@pytest.mark.parametrize("next_t", [12.0, 40.0], ids=["same zone", "zone change"])
def test_trip_stops_the_run_and_the_heater_stays_off(tmp_path, code, next_t):
    _mod, g, sim = _run(tmp_path)
    g._monitoring_tick()
    assert g.is_running and sim.r[1] > 0
    n = len(sim.sent)
    sim.trip(1, code)
    _heat(sim, next_t)
    g._monitoring_tick()
    _stopped(g, sim, n)
    assert "is at RANGE 0" in _notes(tmp_path)
    assert (f"out1_htrst_{code}" in _notes(tmp_path)) == bool(code)


def test_trip_in_fixed_mode_and_with_a_bad_temperature(tmp_path):
    _mod, g, sim = _run(tmp_path, mode="fixed")
    on = [n for n in (1, 2) if sim.r[n]]
    n = len(sim.sent)
    sim.trip(on[0], 1)
    _heat(sim, math.nan)
    g._monitoring_tick()
    _stopped(g, sim, n)


def test_trip_of_output_2_does_not_hand_over(tmp_path):
    _mod, g, sim = _run(tmp_path, temp=4.0, target="5")
    assert sim.r[2] > 0 and sim.r[1] == 0
    n = len(sim.sent)
    sim.trip(2, 1)
    _heat(sim, 12.0)
    g._monitoring_tick()
    _stopped(g, sim, n)


def test_compliance_of_output_2_alone_keeps_the_run(tmp_path):
    """A live state on the 350, not a trip: logged once, tagged, run goes on."""
    _mod, g, sim = _run(tmp_path, temp=4.0, target="5")
    sim.live[2] = 2
    for _ in range(3):
        g._monitoring_tick()
    assert g.is_running and sum("HTRST? 2" in m for m in g.logs) == 1
    sim.live[2] = 0
    before = _notes(tmp_path).count("out2_htrst_2")
    assert before == 3
    _heat(sim, 12.0)
    g._monitoring_tick()                       # normal handover afterwards
    assert g.is_running and sim.r[1] > 0 and sim.r[2] == 0
    g._monitoring_tick()
    assert g.is_running and _notes(tmp_path).count("out2_htrst_2") == before


def test_earlier_compliance_and_a_sensor_error_in_the_reason(tmp_path):
    _mod, g, sim = _run(tmp_path, temp=4.0, target="5")
    sim.live[2] = 2
    g._monitoring_tick()
    sim.live[2] = 0
    sim.trip(2, 0)
    g.ls350.get_reading_status = lambda inp: "temp overrange"
    n = len(sim.sent)
    g._monitoring_tick()
    _stopped(g, sim, n)
    text = [m for m in g.logs if m.startswith("CRITICAL")][-1]
    assert "temp overrange" in text and "HTRST" not in text


def test_trip_during_an_unfinished_handover(tmp_path):
    """Output 1 went on, the reply was lost, then it tripped: no retry."""
    _mod, g, sim = _run(tmp_path, temp=4.0)
    _heat(sim, 12.0)
    real, lost = g.ls350.handover, []

    def handover(*a, **k):
        real(*a, **k)
        lost.append(1)
        raise ConnectionError("reply lost")
    g.ls350.handover = handover
    g._monitoring_tick()
    assert lost and g._switch and sim.r[1] > 0 and g.is_running
    n = len(sim.sent)
    sim.trip(1, 2)
    g._monitoring_tick()
    _stopped(g, sim, n)


def test_unfinished_handover_without_a_fault_is_still_finished(tmp_path):
    _mod, g, sim = _run(tmp_path, temp=4.0)
    _heat(sim, 12.0)
    real, calls = g.ls350.set_heater_range, []

    def once(out, rng):
        calls.append((out, rng))
        if len(calls) == 2:                    # both heaters off, new one not yet on
            raise ConnectionError("lost")
        return real(out, rng)
    g.ls350.set_heater_range = once
    g._monitoring_tick()
    assert g._switch and sim.r == {1: 0, 2: 0}
    g._monitoring_tick()
    assert g.is_running and g._switch is None and sim.r[1] > 0


def _pending_zone(g, sim):
    """A zone change 12 -> 40 K that lost its PID reply: Output 1 stays on R4."""
    _heat(sim, 40.0)
    real = g.ls350.set_pid

    def lost(*a):
        g.ls350.set_pid = real
        raise ConnectionError("lost")
    g.ls350.set_pid = lost
    g._monitoring_tick()
    assert g._switch and sim.r[1] == 4 and g.is_running


@pytest.mark.parametrize("how", ["TLIMIT", "power cut", "HTRST? reply lost"])
def test_trip_without_a_code_while_a_change_is_pending(tmp_path, how):
    _mod, g, sim = _run(tmp_path)
    _pending_zone(g, sim)
    if how == "power cut":
        sim.fail = 10 ** 6
        g._monitoring_tick()
        assert g.is_running
        sim.fail = 0
    n = len(sim.sent)
    sim.trip(1, 2 if "HTRST" in how else 0)
    if "HTRST" in how:                          # the 350 cleared it, the reply never came
        sim.lose, sim.code[1] = ["HTRST? 1"], 0
    g._monitoring_tick()
    _stopped(g, sim, n)


def test_pending_zone_change_without_a_trip_is_finished(tmp_path):
    _mod, g, sim = _run(tmp_path)
    _pending_zone(g, sim)
    g._monitoring_tick()
    assert g.is_running and g._switch is None and sim.r[1] == 5


def test_trip_while_a_pending_change_was_left_in_fixed_mode(tmp_path):
    _mod, g, sim = _run(tmp_path)
    _pending_zone(g, sim)
    g.pid_mode_var.set("fixed")
    g._on_mode_changed()
    g._monitoring_tick()
    assert g.is_running
    n = len(sim.sent)
    sim.trip(1, 0)
    g._monitoring_tick()
    _stopped(g, sim, n)


@pytest.mark.parametrize("start_t,next_t,out", [(12.0, 40.0, 1), (4.0, 12.0, 2)], ids=["zone", "handover"])
def test_trip_after_the_range_was_read_in_the_same_reading(tmp_path, start_t, next_t, out):
    _mod, g, sim = _run(tmp_path, temp=start_t)
    n = len(sim.sent)
    real = g.ls340.read_ab

    def late():
        sim.trip(out, 0)
        return real()
    g.ls340.read_ab = late
    _heat(sim, next_t)
    g._monitoring_tick()
    _stopped(g, sim, n)
    assert "gone off by itself" in _notes(tmp_path)


def test_trip_before_an_automatic_upshift(tmp_path):
    mod, g, sim = _run(tmp_path)
    n = len(sim.sent)
    g.ls340.read_ab = lambda real=g.ls340.read_ab: (sim.trip(1, 0), real())[1]
    decide = mod.handover_decision
    mod.handover_decision = lambda *a, **k: {"action": "upshift", "from_range": 4, "to_range": 5, "reason": "sat"}
    try:
        g._monitoring_tick()
    finally:
        mod.handover_decision = decide
    _stopped(g, sim, n)


def test_a_range_that_drops_out_at_once_is_sent_only_once(tmp_path):
    _mod, g, sim = _run(tmp_path)
    n = len(sim.sent)
    write = sim.write

    def drops(cmd):
        write(cmd)
        if cmd == "RANGE 1,5":
            sim.r[1] = 0
    sim.write = drops
    _heat(sim, 40.0)
    g._monitoring_tick()
    assert _ranges_on(sim, n) == ["RANGE 1,5"] and not g.is_running
    assert g.status[-1].startswith("HEATER TRIPPED")


def test_a_slow_range_reply_is_not_a_trip(tmp_path):
    _mod, g, sim = _run(tmp_path)
    write, stale = sim.write, []

    def slow(cmd):
        write(cmd)
        if cmd == "RANGE 1,5":
            stale.append(1)
    sim.write = slow
    real = g.ls350._query

    def query(cmd):
        if stale and cmd == "RANGE? 1":
            stale.pop()
            return "0"
        return real(cmd)
    g.ls350._query = query
    _heat(sim, 40.0)
    g._monitoring_tick()
    g._monitoring_tick()
    assert g.is_running and sim.r[1] == 5 and g._switch is None


def test_apply_live_on_a_tripped_heater_stops_the_run(tmp_path):
    _mod, g, sim = _run(tmp_path, mode="fixed")
    out = [n for n in (1, 2) if sim.r[n]][0]
    n = len(sim.sent)
    sim.trip(out, 0)
    g._apply_fixed_live()
    _stopped(g, sim, n)


def test_diagnostics_and_metadata_say_why(tmp_path):
    _mod, g, sim = _run(tmp_path)
    sim.trip(1, 1)
    g._monitoring_tick()
    text = {k: "".join(open(p, encoding="utf-8").read() for p in glob.glob(os.path.join(str(tmp_path), k)))
            for k in ("*_diagnostics.csv", "*_metadata.json")}
    assert all("Heater open load" in t for t in text.values())


def test_hold_at_target_and_front_panel_use_of_an_idle_output(tmp_path):
    mod, g, sim = _run(tmp_path, target="12")
    g.params.update(hold=True, dwell=0.0)
    for _ in range(3):
        g._monitoring_tick()
    assert g.reached and g.is_running
    sim.r[2] = 1                               # somebody switches Output 2 on and off
    g._monitoring_tick()
    sim.r[2] = 0
    g._monitoring_tick()
    assert g.is_running
    g.ls350.set_heater_range(2, 3)             # and PICA can use it afterwards
    g.ls350.set_heater_range(2, 0)
    n = len(sim.sent)
    sim.trip(1, 0)
    g._monitoring_tick()
    _stopped(g, sim, n)


def test_heater_off_not_confirmed_keeps_the_stronger_warning(tmp_path):
    _mod, g, sim = _run(tmp_path)
    sim.trip(1, 1)
    g.ls350.safe_off = lambda outputs, verify: ["RANGE? read back 5"]
    g._monitoring_tick()
    assert not g.is_running and g.status[-1].startswith("HEATER OFF NOT CONFIRMED")


def test_power_cut_seen_after_a_lost_link_stops_the_run(tmp_path):
    _mod, g, sim = _run(tmp_path)
    sim.fail = 10 ** 6
    g._monitoring_tick()
    assert g.is_running and g.ls350_misses == 1          # a dead link alone never stops it
    sim.fail, sim.r = 0, {1: 0, 2: 0}
    n = len(sim.sent)
    g._monitoring_tick()
    _stopped(g, sim, n)


def test_live_fixed_change_with_a_lost_reply_is_not_a_trip(tmp_path):
    mod, g, sim = _run(tmp_path, mode="fixed", temp=12.0)
    g.handover_state.active_range = {1: 5, 2: 3}
    g.run_outputs, sim.r = (1, 2), {1: 5, 2: 3}
    g._fixed_settings = lambda: {1: (50.0, 20.0, 0.0, 0.0, 5)}
    real = g.ls350.set_mout

    def lost(n, v):
        g.ls350.set_mout = real
        raise ConnectionError("lost")
    g.ls350.set_mout = lost
    g._apply_fixed_live()
    assert sim.r[2] == 0
    g._monitoring_tick()
    assert g.is_running


@pytest.mark.parametrize("clears", [True, False])
@pytest.mark.parametrize("range_goes_to_0", [True, False])
def test_ls340_fault_stops_too(tmp_path, range_goes_to_0, clears):
    """The 340 manual does not say what RANGE? reads after a fault, nor whether
    HTRST? clears when it is read: all cases."""
    _mod, g, sim = _run(tmp_path, model="340")
    g._monitoring_tick()
    assert g.is_running
    n = len(sim.sent)
    (sim.code if clears else sim.live)[1] = 5
    if range_goes_to_0:
        sim.r[1] = 0
    _heat(sim, 40.0)
    g._monitoring_tick()
    _stopped(g, sim, n)


def test_a_normal_run_through_all_zones_is_not_stopped(tmp_path):
    _mod, g, sim = _run(tmp_path, temp=4.0)
    for t in (4, 5, 7, 10, 15, 20, 30, 60, 90, 60, 30, 15, 10):
        _heat(sim, float(t))
        for _ in range(3):
            g._monitoring_tick()
    assert g.is_running and not any("CRITICAL" in m or "not finished" in m for m in g.logs), g.logs


def _slow(sim, times=1):
    """The first RANGE? after each RANGE still gives the old range."""
    write, query, old = sim.write, sim.query, []

    def w(cmd):
        n = 1 if sim.model == "340" or not cmd.startswith("RANGE 2") else 2
        before = sim.r[n]
        write(cmd)
        if cmd.startswith("RANGE ") and before != sim.r[n]:
            old[:] = [str(before)] * times

    def q(cmd):
        return old.pop() if old and cmd.startswith("RANGE?") else query(cmd)
    sim.write, sim.query = w, q


@pytest.mark.parametrize("model", ["350", "340"])
def test_slow_controller_start_change_and_stop(tmp_path, model):
    """Heater left on before Start, every RANGE? one reading late."""
    _mod, g, sim = _run(tmp_path, model=model)
    assert g.stop_ramp()
    sim.r[1] = 5
    g._idle_tick()
    _slow(sim)
    g.start_ramp()
    assert g.is_running, g.logs
    for t in (12.0, 40.0, 12.0):
        _heat(sim, t)
        g._monitoring_tick()
        g._monitoring_tick()
    assert g.is_running and g._switch is None and g.ls350.on_range == sim.r


def test_heater_switched_off_by_hand_before_start_is_no_trip(tmp_path):
    _mod, g, sim = _run(tmp_path)
    assert g.stop_ramp()
    sim.r[2] = 4
    g._idle_tick()
    sim.r[2] = 0
    g.start_ramp()
    assert g.is_running, g.logs


def test_slow_controller_handover_leaves_no_false_trip(tmp_path):
    _mod, g, sim = _run(tmp_path, temp=4.0, target="5")
    _slow(sim)
    _heat(sim, 12.0)
    g._monitoring_tick()
    assert g.is_running and sim.r[1] and g.ls350.on_range[2] == 0


def test_front_panel_use_of_the_idle_output_while_a_change_is_pending(tmp_path):
    _mod, g, sim = _run(tmp_path)
    _pending_zone(g, sim)
    g.pid_mode_var.set("fixed")
    g._on_mode_changed()                       # the change stays unfinished
    for r2 in (1, 0, 0):
        sim.r[2] = r2
        g._monitoring_tick()
    assert g.is_running and g.ls350.on_range[2] == 0


def test_apply_live_does_not_hide_a_trip_of_the_other_output(tmp_path):
    _mod, g, sim = _run(tmp_path, temp=4.0, target="5")
    assert sim.r[2]
    n = len(sim.sent)
    g._fixed_settings = lambda: {1: (50.0, 20.0, 0.0, 0.0, 5)}
    sim.trip(2, 0)
    g._apply_fixed_live()
    _stopped(g, sim, n)


def test_zone_change_does_not_hide_a_trip_of_the_outgoing_output(tmp_path):
    _mod, g, sim = _run(tmp_path)
    one = g.zones[0][2], g.zones[0][3]
    g.zones = [(20.0, 3) + one, (350.0, 1) + one]
    g.handover_state.active_zone, g.handover_state.active_output = 0, None
    g.handover_state.active_range, sim.r = {1: 4, 2: 5}, {1: 4, 2: 5}
    g._monitoring_tick()
    assert g.is_running
    n = len(sim.sent)
    real = g.ls340.read_ab
    g.ls340.read_ab = lambda: (sim.trip(2, 0), real())[1]
    _heat(sim, 40.0)
    g._monitoring_tick()
    _stopped(g, sim, n)


def test_one_wrong_zero_is_not_a_trip(tmp_path):
    _mod, g, sim = _run(tmp_path)
    query, wrong = sim.query, [1, 1]            # the reading and its first check
    sim.query = lambda cmd: "0" if cmd == "RANGE? 1" and wrong and wrong.pop() else query(cmd)
    g._monitoring_tick()
    assert g.is_running and not wrong


def test_ls340_trip_without_a_code(tmp_path):
    _mod, g, sim = _run(tmp_path, model="340", temp=5.0)
    n = len(sim.sent)
    real = g.ls340.read_ab
    g.ls340.read_ab = lambda: (sim.trip(1, 0), real())[1]
    _heat(sim, 40.0)
    g._monitoring_tick()
    _stopped(g, sim, n)


def test_ls340_range_that_drops_out_is_sent_once_and_start_works_again(tmp_path):
    _mod, g, sim = _run(tmp_path, model="340", temp=5.0)
    write, drop = sim.write, [1]

    def drops(cmd):
        write(cmd)
        if cmd == "RANGE 5" and drop:
            sim.r[1] = 0
    sim.write = drops
    n = len(sim.sent)
    _heat(sim, 40.0)
    g._monitoring_tick()
    assert not g.is_running and _ranges_on(sim, n) == ["RANGE 5"]
    assert g.ls350.on_range[1] == 0
    drop.clear()
    g.start_ramp()
    g._monitoring_tick()
    assert g.is_running and sim.r[1] == 5


@pytest.mark.parametrize("model,out,temp", [("350", 2, 4.0), ("340", 1, 5.0)])
def test_refused_range_0_does_not_hide_a_later_trip(tmp_path, model, out, temp):
    _mod, g, sim = _run(tmp_path, model=model, temp=temp, target="5")
    write = sim.write
    sim.write = lambda cmd: None if cmd in ("RANGE 2,0", "RANGE 0") else write(cmd)
    with pytest.raises(RuntimeError, match="did not stick"):
        g.ls350.set_heater_range(out, 0)
    sim.write = write
    n = len(sim.sent)
    sim.trip(out, 0)
    g._monitoring_tick()
    _stopped(g, sim, n)


def test_apply_live_after_front_panel_use_of_the_idle_output(tmp_path):
    _mod, g, sim = _run(tmp_path)
    sim.r[2] = 1
    g._monitoring_tick()
    sim.r[2] = 0                               # off again before the next reading
    g._fixed_settings = lambda: {1: (50.0, 20.0, 0.0, 0.0, 5)}
    g._apply_fixed_live()
    g._monitoring_tick()
    assert g.is_running and sim.r == {1: 5, 2: 0}


def test_apply_in_fixed_mode_drops_an_unfinished_zone_change(tmp_path):
    """Before, Output 1 still counted as used: switching it on and off on the
    front panel later stopped a good run as a trip (28 Dec 2026)."""
    _mod, g, sim = _run(tmp_path)
    _pending_zone(g, sim)
    g.pid_mode_var.set("fixed")
    g._on_mode_changed()
    g.run_outputs = (1, 2)
    g._fixed_settings = lambda: {2: (50.0, 20.0, 0.0, 0.0, 3)}
    g._apply_fixed_live()
    assert g._switch is None and sim.r == {1: 0, 2: 3}
    for r in (4, 0):                                     # front panel, idle Output 1
        sim.r[1] = r
        g._monitoring_tick()
        assert g.is_running
