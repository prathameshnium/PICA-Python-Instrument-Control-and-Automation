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


DUAL_HEATER_PRESET = "CCR Dual-Heater (Out 2 < 6 K -> Out 1, starting point)"


class _PopupRecorder:
    """Stands in for the messagebox of one program and lists every pop-up. The
    fake tkinter.messagebox is shared by all test files, so it is not changed."""

    def __init__(self, popups):
        self._popups = popups

    def __getattr__(self, name):
        return lambda *a, **k: self._popups.append((name,) + a)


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
    if model == "350":
        g.preset_var.set(DUAL_HEATER_PRESET)
        g._on_preset_selected()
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


class _LabOutmodeSim(TripSim):
    """Simulates LS350 firmware 1.7 lab behaviour (likely, not proven): setting
    OUTMODE of one output to an input already held by the other output clears
    the other output's input to 0 and sets its RANGE to 0."""

    def __init__(self):
        super().__init__("350")
        self.both_on = False

    def write(self, cmd):
        super().write(cmd)
        head, _, args = cmd.partition(" ")
        parts = [p.strip() for p in args.split(",")]
        if head == "OUTMODE" and len(parts) >= 4:
            out, inp = int(parts[0]), int(parts[2])
            other = 3 - out
            om = self.outmode[other].split(",")
            if inp != 0 and int(om[1]) == inp:
                self.outmode[other] = f"{om[0]},0,{om[2]}"
                self.r[other] = 0
        if self.r[1] > 0 and self.r[2] > 0:
            self.both_on = True


class _AnyCmdDropsOldSim(TripSim):
    """Stricter fake: ANY write or query addressed to `new_out` drops `old_out`
    to RANGE 0."""

    def __init__(self, old_out):
        super().__init__("350")
        self.old_out = old_out
        self.new_out = 3 - old_out
        self.armed = False
        self.both_on = False

    def _drop_if_new(self, cmd):
        if not self.armed:
            return
        head, _, args = cmd.partition(" ")
        first = args.split(",", 1)[0].strip()
        if first == str(self.new_out) and head != "*IDN?":
            self.r[self.old_out] = 0

    def write(self, cmd):
        self._drop_if_new(cmd)
        super().write(cmd)
        if self.r[1] > 0 and self.r[2] > 0:
            self.both_on = True

    def query(self, cmd):
        self._drop_if_new(cmd)
        return super().query(cmd)


def _run_with_sim(tmp_path, sim, temp=4.0, target="100"):
    rel, cls = sup.CCR_MODULES[0]
    mod, g, _root = sup.build_gui(rel, cls)
    g.save_dir = str(tmp_path)
    g.ctrl_mode_var.set(mod.CTRL_350)
    g._on_ctrl_mode_changed()
    g.ls350.rm = g.ls340.rm = RM(s350=sim)
    g.ls350._sleep = lambda s: None
    g.logs, g.status = [], []
    g.log = g.logs.append
    g._set_status = lambda text, color=None: g.status.append(text)
    g._schedule_poll = lambda ms: None
    g.preset_var.set(DUAL_HEATER_PRESET)
    g._on_preset_selected()
    g.entries["target"].delete(0, "end")
    g.entries["target"].insert(0, target)
    g.pid_mode_var.set("zones")
    g.ls350.connect("GPIB0::12::INSTR")
    _heat(sim, temp)
    g.start_ramp()
    assert g.is_running, g.logs
    return mod, g, sim


def _setup_direction(tmp_path, sim, direction):
    """Prepare a running GUI ready to hand over in `direction` ('2->1' or '1->2')."""
    if direction == "2->1":
        mod, g, sim = _run_with_sim(tmp_path, sim, temp=4.0, target="100")
        assert sim.r == {1: 0, 2: 5}
        _heat(sim, 7.0)
        sim.reg["SETP? 2"] = "6.800"
        return mod, g, sim, 2, 1, 4
    mod, g, sim = _run_with_sim(tmp_path, sim, temp=10.0, target="4")
    assert sim.r == {1: 4, 2: 0}
    assert sim.outmode[1] == "1,1,0"
    g.handover_state.out2_latched_off = False
    _heat(sim, 4.5)
    sim.reg["SETP? 1"] = "4.500"
    real_q = sim.query
    sim.query = lambda cmd: "1.0" if cmd == "HTR? 1" else real_q(cmd)
    return mod, g, sim, 1, 2, 5


@pytest.mark.parametrize("fake_kind", ["lab_outmode", "any_cmd"])
@pytest.mark.parametrize("direction", ["2->1", "1->2"])
def test_gui_handover_survives_lab_and_strict_fakes_both_directions(tmp_path, fake_kind, direction):
    old_out = 2 if direction == "2->1" else 1
    sim = _LabOutmodeSim() if fake_kind == "lab_outmode" else _AnyCmdDropsOldSim(old_out)
    _mod, g, sim, f_out, t_out, r_to = _setup_direction(tmp_path, sim, direction)
    ho_start = []
    real_ho = g.ls350.handover

    def track_ho(*a, **k):
        ho_start.append(len(sim.sent))
        if fake_kind == "any_cmd":
            sim.armed = True
        try:
            return real_ho(*a, **k)
        finally:
            if fake_kind == "any_cmd":
                sim.armed = False

    g.ls350.handover = track_ho
    g._monitoring_tick()
    assert ho_start and g.is_running and g._switch is None, g.logs
    assert sim.r == {f_out: 0, t_out: r_to} and g.ls350.on_range == sim.r
    assert not sim.both_on
    # One more tick confirms no delayed false trip
    g._monitoring_tick()
    assert g.is_running and sim.r == {f_out: 0, t_out: r_to}
    sent = [c for c in sim.sent[ho_start[0]:] if "?" not in c]
    first_to = next(i for i, c in enumerate(sent) if " " in c and c.split(" ", 1)[1].startswith(f"{t_out},"))
    assert sent.index(f"RANGE {f_out},0") < sent.index(f"MOUT {f_out},0.00") < first_to, sent
    assert sent.index(f"SETP {t_out},{'6.800' if direction == '2->1' else '4.500'}") < sent.index(f"RAMP {t_out},1,1")


@pytest.mark.parametrize("direction", ["2->1", "1->2"])
@pytest.mark.parametrize("arrived", [False, True], ids=["write_lost", "reply_lost"])
def test_lost_command_at_each_handover_step_then_retry(tmp_path, direction, arrived):
    """Lose every single I/O step inside handover() (before or after it reaches
    the controller), then confirm the next tick finishes cleanly with no false
    trip, never both heaters on, and no setpoint jump."""
    # First count exact I/O steps inside a clean handover()
    probe_dir = tmp_path / "probe"
    probe_dir.mkdir()
    _m, g0, sim0, f_out, t_out, r_to = _setup_direction(probe_dir, _LabOutmodeSim(), direction)
    ho_span = []
    real_ho0 = g0.ls350.handover

    def measure_ho(*a, **k):
        a0 = len(sim0.sent)
        try:
            return real_ho0(*a, **k)
        finally:
            ho_span.append((a0, len(sim0.sent)))

    g0.ls350.handover = measure_ho
    g0._monitoring_tick()
    assert g0.is_running and g0._switch is None and len(ho_span) == 1
    ho_cmds = sim0.sent[ho_span[0][0]:ho_span[0][1]]
    total_steps = len(ho_cmds)
    assert total_steps >= 15 and ho_cmds[:2] == [f"RANGE? {f_out}", f"RANGE {f_out},0"], ho_cmds

    for step in range(1, total_steps + 1):
        sub = tmp_path / f"s{step}"
        sub.mkdir()
        _m, g, sim, f_out, t_out, r_to = _setup_direction(sub, _LabOutmodeSim(), direction)
        real_w, real_q, real_ho = sim.write, sim.query, g.ls350.handover
        state = {"in_ho": False, "n": 0, "lost": None}

        def wrapped_ho(*a, **k):
            state["in_ho"] = True
            try:
                return real_ho(*a, **k)
            finally:
                state["in_ho"] = False

        def intercept(fn, cmd):
            if state["lost"] is not None:
                # Keep link down for the rest of this tick so _query()'s
                # immediate retry also fails and retry_handover() is exercised.
                raise ConnectionError(f"VI_ERROR_TMO {cmd}")
            if state["in_ho"]:
                state["n"] += 1
                if state["n"] == step:
                    state["lost"] = cmd
                    if arrived:
                        fn(cmd)
                    raise ConnectionError(f"VI_ERROR_TMO {cmd}")
            return fn(cmd)

        g.ls350.handover = wrapped_ho
        sim.write = lambda cmd, _w=real_w: intercept(_w, cmd)
        sim.query = lambda cmd, _q=real_q: intercept(_q, cmd)

        g._monitoring_tick()
        assert state["lost"] is not None, (direction, arrived, step)
        assert g.is_running, (direction, arrived, step, state["lost"], g.logs)
        assert g._switch is not None, (direction, arrived, step, state["lost"])
        assert not sim.both_on, (direction, arrived, step, state["lost"])

        # Restore link and let the next tick run retry_handover()
        sim.write, sim.query = real_w, real_q
        g._monitoring_tick()
        assert g.is_running and g._switch is None, (direction, arrived, step, state["lost"], g.logs)
        assert sim.r == {f_out: 0, t_out: r_to}, (direction, arrived, step, sim.r)
        assert g.ls350.on_range == sim.r
        assert not sim.both_on

        # One more tick confirms no delayed trip
        g._monitoring_tick()
        assert g.is_running and sim.r == {f_out: 0, t_out: r_to}


@pytest.mark.parametrize("direction", ["2->1", "1->2"])
def test_real_trip_just_before_handover_stops_and_never_touches_new_output(tmp_path, direction):
    """A genuine trip of the outgoing output right before handover() must still
    stop the run and never send any config write to the incoming output."""
    _mod, g, sim, f_out, t_out, _r_to = _setup_direction(tmp_path, _LabOutmodeSim(), direction)
    ho_start = []
    real_ho = g.ls350.handover

    def trip_right_before_handover(*a, **k):
        sim.trip(f_out, 0)
        ho_start.append(len(sim.sent))
        return real_ho(*a, **k)

    g.ls350.handover = trip_right_before_handover
    g._monitoring_tick()
    assert ho_start
    _stopped(g, sim, ho_start[0])
    assert "gone off by itself" in _notes(tmp_path)
    # No config write went to t_out before safe_off (safe_off only sends 0s)
    writes_to_new = [
        c for c in sim.sent[ho_start[0]:]
        if "?" not in c and " " in c and c.split(" ", 1)[1].startswith(f"{t_out},")
        and c not in (f"RANGE {t_out},0", f"RAMP {t_out},0,0", f"MOUT {t_out},0")
    ]
    assert writes_to_new == [], writes_to_new


# --------------------------------- Round 2: Start prepare order & both-outputs

import ccr_dielectric_test_support as _diel_sup  # noqa: E402
import step_freq_ccr_test_support as _step_sup  # noqa: E402
import test_ccr_dead_bus_shutdown as _dead_bus  # noqa: E402

_KEITHLEY_HEATING = [r for r in _dead_bus.KEITHLEY if "T_Control" in r]
_DIEL_TSCAN_HEATING = [
    "pica/keysight/Temprature_Scan_CCR_E4980A_GUI.py",
    "pica/novocontrol/Temprature_Scan_CCR_AlphaAN_GUI.py",
]
_STEP_HEATING = [
    "pica/keysight/Step_Frequency_Scan_CCR_E4980A_GUI.py",
    "pica/novocontrol/Step_Frequency_Scan_CCR_AlphaAN_GUI.py",
]
_T_CONTROL = "pica/lakeshore/T_Control_L350_L340_CCR_GUI.py"
_ALL_10_HEATING = [_T_CONTROL] + _KEITHLEY_HEATING + _DIEL_TSCAN_HEATING + _STEP_HEATING


def _rel_id(rel):
    return os.path.basename(rel)[:-7]


def _apply_lab_outmode_rule(outmode_map, range_map, cmd):
    """Apply the lab-like LS350 OUTMODE rule (likely, not proven): setting
    OUTMODE of one output to a non-zero input clears the other output's input
    to 0 and sets its RANGE to 0."""
    head, _, args = cmd.partition(" ")
    parts = [p.strip() for p in args.split(",")]
    if head == "OUTMODE" and len(parts) >= 4:
        out, inp = int(parts[0]), int(parts[2])
        other = 3 - out
        om = str(outmode_map.get(other, "0,0,0")).split(",")
        if inp != 0 and len(om) >= 3 and int(om[1]) == inp:
            outmode_map[other] = f"{om[0]},0,{om[2]}"
            range_map[other] = 0


def _both_zones(mod):
    z = mod.ZONES_CCR_DUAL
    return [(350.0, 3, z[1][2], z[0][3])]


def _run_any_heating(rel, tmp_path, monkeypatch, start_side="below_6K",
                     lab_fake=True, zones_override=None, live_zones=None):
    """Run any of the 10 CCR heating programs against a lab-like or permissive
    fake LS350. Returns dict with first_on, errors, logs, statuses, ranges,
    popups, handed_over, and meta_closed."""
    first_on = []
    popups = []

    if rel == _T_CONTROL:
        sim = _LabOutmodeSim() if lab_fake else TripSim("350")
        real_w = sim.write

        def track_w(cmd):
            head, _, args = cmd.partition(" ")
            parts = args.split(",")
            if head == "RANGE" and len(parts) == 2 and int(parts[1]) > 0 and not first_on:
                out = int(parts[0])
                first_on.append((out, int(sim.outmode[out].split(",")[1])))
            real_w(cmd)

        sim.write = track_w
        mod_rel, cls = sup.CCR_MODULES[0]
        mod, g, _root = sup.build_gui(mod_rel, cls)
        monkeypatch.setattr(mod, "messagebox", _PopupRecorder(popups))
        g.save_dir = str(tmp_path)
        g.ctrl_mode_var.set(mod.CTRL_350)
        g._on_ctrl_mode_changed()
        g.ls350.rm = g.ls340.rm = RM(s350=sim)
        g.ls350._sleep = lambda s: None
        g.logs, g.status = [], []
        g.log = g.logs.append
        g._set_status = lambda text, color=None: g.status.append(text)
        g._schedule_poll = lambda ms: None
        g.preset_var.set(DUAL_HEATER_PRESET)
        g._on_preset_selected()
        t_start = 4.0 if start_side == "below_6K" else 10.0
        target = "100" if start_side == "below_6K" else "4"
        g.entries["target"].delete(0, "end")
        g.entries["target"].insert(0, target)
        g.pid_mode_var.set("zones")
        if zones_override is not None:
            z_use = zones_override(mod)
            g._collect_zones = lambda _z=z_use: list(_z)
        g.ls350.connect("GPIB0::12::INSTR")
        _heat(sim, t_start)
        real_q = sim.query
        sim.query = lambda cmd: "1.0" if cmd == "HTR? 1" else real_q(cmd)
        g.start_ramp()
        live_refused = False
        old_zones = list(g.zones)
        if g.is_running and live_zones is not None:
            g._collect_zones = lambda _z=live_zones(mod): list(_z)
            ok = g._apply_zone_table()
            live_refused = (not ok) and (g.zones == old_zones)
        handed_over = False
        if g.is_running and zones_override is None:
            g.handover_state.out2_latched_off = False
            if start_side == "below_6K":
                _heat(sim, 7.0)
                sim.reg["SETP? 2"] = "6.800"
            else:
                _heat(sim, 4.5)
                sim.reg["SETP? 1"] = "4.500"
            g._monitoring_tick()
            handed_over = g.is_running and g._switch is None and any("HANDOVER" in m for m in g.logs)
        meta_closed = (g.data_file is None) if not g.is_running else True
        return {
            "running": g.is_running,
            "first_on": first_on,
            "errors": [m for m in g.logs if "ERROR" in m],
            "logs": list(g.logs),
            "statuses": list(g.status),
            "ranges": dict(sim.r),
            "popups": popups,
            "handed_over": handed_over,
            "live_refused": live_refused,
            "meta_closed": meta_closed,
            "writes": list(sim.sent),
        }

    if rel in _KEITHLEY_HEATING:
        real_write = _dead_bus.Session.write
        real_ls350 = _dead_bus.ls350_device
        outmodes = {1: "0,0,0", 2: "0,0,0"}
        ranges = {1: 0, 2: 0}
        live_sent = []
        live_refused_check = {"ok": False}

        def ls350_dev():
            dev = real_ls350()
            dev.replies["OUTMODE? 1"] = "0,0,0"
            dev.replies["OUTMODE? 2"] = "0,0,0"
            dev.replies["HTR? 1"] = "1.0"
            return dev

        def write(self, cmd):
            real_write(self, cmd)
            if self.addr == _dead_bus.LS350:
                head, _, args = cmd.partition(" ")
                parts = [p.strip() for p in args.split(",")]
                if head == "OUTMODE" and len(parts) >= 4:
                    outmodes[int(parts[0])] = ",".join(parts[1:])
                    if lab_fake:
                        _apply_lab_outmode_rule(outmodes, ranges, cmd)
                        for n in (1, 2):
                            self.dev.replies[f"OUTMODE? {n}"] = outmodes[n]
                            self.dev.replies[f"RANGE? {n}"] = str(ranges[n])
                elif head == "RANGE" and len(parts) == 2:
                    out, code = int(parts[0]), int(parts[1])
                    if code > 0 and not first_on:
                        first_on.append((out, int(outmodes[out].split(",")[1])))
                    ranges[out] = code
                elif head == "SETP" and len(parts) == 2:
                    self.dev.replies[f"SETP? {parts[0]}"] = parts[1]

        with monkeypatch.context() as mp:
            mp.setattr(_dead_bus, "ls350_device", ls350_dev)
            mp.setattr(_dead_bus.Session, "write", write)
            mod = _dead_bus.S.load(rel)
            extra = {
                "zones": list(mod.CCR_ZONE_PRESETS[DUAL_HEATER_PRESET]["zones"]),
                "preset_name": DUAL_HEATER_PRESET,
            }
            if zones_override is not None:
                extra["zones"] = zones_override(mod)
            if start_side == "below_6K":
                temps = lambda n: 4.0 if n <= 2 else 7.0
                extra["target_t"] = 100.0
            else:
                temps = lambda n: 10.0 if n <= 2 else 4.5
                extra["target_t"] = 4.0
            if live_zones is not None:
                _lz = live_zones(mod)
                cls = next(c for c in vars(mod).values() if isinstance(c, type) and hasattr(c, "_run_worker"))
                orig_rw = cls._run_worker

                def inject_live(self, cfg):
                    self.cmd_queue.put(("apply_zones", _lz))
                    live_sent.append(True)
                    return orig_rw(self, cfg)

                mp.setattr(cls, "_run_worker", inject_live)
            after_n = 1 if (zones_override is not None and lab_fake) else 8
            r = _dead_bus.run_worker(rel, mp, tmp_path, (), after=after_n, temps=temps, **extra)
        errors = [str(p) for k, p in r.msgs if k == "error"]
        logs = [str(p) for k, p in r.msgs if k == "log"]
        statuses = [p[0] for k, p in r.msgs if k == "status"]
        live_refused_check["ok"] = (
            bool(live_sent)
            and any("Live zone table refused" in m for m in logs)
            and any("LIVE ZONE TABLE REFUSED" in s for s in statuses)
            and not errors
        )
        return {
            "running": not errors,
            "first_on": first_on,
            "errors": errors,
            "logs": logs,
            "statuses": statuses,
            "ranges": {1: int(r.ls350.replies["RANGE? 1"]), 2: int(r.ls350.replies["RANGE? 2"])},
            "popups": popups,
            "handed_over": any("HANDOVER" in m for m in logs),
            "live_refused": live_refused_check["ok"],
            "meta_closed": os.path.exists(str(tmp_path / "run_metadata.json")),
            "writes": list(r.ls350.log),
        }

    # Dielectric T-Scan or Step Frequency Scan
    mod = _diel_sup.load(rel)
    is_step = rel in _STEP_HEATING
    t0 = 4.0 if start_side == "below_6K" else 10.0
    goal = 8.0 if start_side == "below_6K" else 4.0

    class LabDielLS350(_step_sup.FollowLS350 if is_step else _diel_sup.FakeLS350):
        def __init__(self):
            if is_step:
                super().__init__(t0=t0, step=0.6)
            else:
                super().__init__(t0=t0, goal=goal, step=0.8)
            self.state["OUTMODE? 1"] = "0,0,0"
            self.state["OUTMODE? 2"] = "0,0,0"
            self.state["HTR? 1"] = "1.0"
            self.state["HTR? 2"] = "40.0"

        def write(self, cmd):
            super().write(cmd)
            head, _, args = cmd.partition(" ")
            parts = [p.strip() for p in args.split(",")]
            if head == "OUTMODE" and len(parts) >= 4 and lab_fake:
                om = {1: self.state["OUTMODE? 1"], 2: self.state["OUTMODE? 2"]}
                rm = {1: int(self.state["RANGE? 1"]), 2: int(self.state["RANGE? 2"])}
                _apply_lab_outmode_rule(om, rm, cmd)
                for n in (1, 2):
                    self.state[f"OUTMODE? {n}"] = om[n]
                    self.state[f"RANGE? {n}"] = str(rm[n])
            elif head == "RANGE" and len(parts) == 2 and int(parts[1]) > 0 and not first_on:
                out = int(parts[0])
                first_on.append((out, int(self.state[f"OUTMODE? {out}"].split(",")[1])))

    ls350 = LabDielLS350()
    ls340 = _diel_sup.FakeLS340()
    if is_step:
        sps = [5.0, 8.0] if start_side == "below_6K" else [9.5, 4.2]
        cfg = _step_sup.step_cfg(
            mod, (1000.0,), sps, str(tmp_path), soak=0.2, poll=0.02,
            zones=list(mod.CCR_ZONE_PRESETS[DUAL_HEATER_PRESET]["zones"]),
            preset_name=DUAL_HEATER_PRESET,
        )
        if zones_override is not None:
            cfg["zones"] = zones_override(mod)
        before = (lambda g: g.cmd_queue.put(("apply_zones", live_zones(mod)))) if live_zones else None
        msgs, _g, _fake = _step_sup.run_step(mod, ls350, ls340, cfg, before=before)
        meta_path = _step_sup.companion_paths(cfg)["meta"]
    else:
        cfg = _diel_sup.heating_cfg(
            mod, (1000.0,), str(tmp_path), target_t=goal, rate=2.0, dwell=0.05, delay=0.01,
            zones=list(mod.CCR_ZONE_PRESETS[DUAL_HEATER_PRESET]["zones"]),
            preset_name=DUAL_HEATER_PRESET,
        )
        if zones_override is not None:
            cfg["zones"] = zones_override(mod)
        cls_name = "DielectricCCRHeatingGUI"
        fake = _diel_sup.fake_adapter_class(mod)
        g = _diel_sup.make_gui(mod, cls_name, ls350, ls340, fake)
        try:
            if live_zones is not None:
                g.cmd_queue.put(("apply_zones", live_zones(mod)))
            msgs = _diel_sup.run_worker(g, cfg, timeout=60.0)
        finally:
            g._restore()
        meta_path = mod.CCRRunMetadata.path_for(cfg["filepath"])
    errors = [str(p) for k, p in msgs if k == "error"]
    logs = [str(p) for k, p in msgs if k == "log"]
    statuses = [p[0] for k, p in msgs if k == "status"]
    return {
        "running": not errors,
        "first_on": first_on,
        "errors": errors,
        "logs": logs,
        "statuses": statuses,
        "ranges": {1: int(ls350.state["RANGE? 1"]), 2: int(ls350.state["RANGE? 2"])},
        "popups": popups,
        "handed_over": any("HANDOVER" in m for m in logs),
        "live_refused": (
            live_zones is not None
            and any("Live zone table refused" in m for m in logs)
            and any("LIVE ZONE TABLE REFUSED" in s for s in statuses)
            and not errors
        ),
        "meta_closed": os.path.exists(meta_path),
        "writes": list(ls350.writes),
    }


@pytest.mark.parametrize("rel", _ALL_10_HEATING, ids=_rel_id)
@pytest.mark.parametrize("start_side", ["below_6K", "above_6K"])
def test_all_10_heating_programs_start_order_and_handover_on_lab_fake(
        rel, start_side, tmp_path, monkeypatch):
    """For all 10 CCR heating programs: starting below 6 K (Out 2 first) and
    above 6 K (Out 1 first) against the lab-like fake always leaves the first
    heating output holding the control input when its RANGE goes on, and a
    subsequent handover completes cleanly."""
    res = _run_any_heating(rel, tmp_path, monkeypatch, start_side=start_side, lab_fake=True)
    assert res["running"] and not res["errors"], (rel, start_side, res["errors"], res["logs"])
    want_out = 2 if start_side == "below_6K" else 1
    assert res["first_on"] == [(want_out, 1)], (rel, start_side, res["first_on"])
    assert res["handed_over"], (rel, start_side, res["logs"])
    # Starting on Out 2 prepares Out 1 then Out 2 (identical command order as before)
    om_writes = [c for c in res["writes"] if c.startswith("OUTMODE ")]
    if start_side == "below_6K":
        assert om_writes[:2] == ["OUTMODE 1,1,1,0", "OUTMODE 2,1,1,0"], (rel, om_writes[:4])
    else:
        assert om_writes[:2] == ["OUTMODE 2,1,1,0", "OUTMODE 1,1,1,0"], (rel, om_writes[:4])


@pytest.mark.parametrize("rel", _ALL_10_HEATING, ids=_rel_id)
def test_both_outputs_zone_checked_at_start_and_refused_live(rel, tmp_path, monkeypatch):
    """Both-outputs zone (code 3): lab-like fake aborts Start cleanly (heaters
    off, no pop-up, error logged, files closed); permissive fake starts cleanly;
    live zone table with a both row is refused without stopping the run."""
    # 1. Lab-like fake: Start fails cleanly, both heaters off, no pop-up
    d1 = tmp_path / "lab_fail"
    d1.mkdir()
    r_fail = _run_any_heating(rel, d1, monkeypatch, start_side="above_6K",
                              lab_fake=True, zones_override=_both_zones)
    assert not r_fail["running"], (rel, r_fail)
    assert r_fail["ranges"] == {1: 0, 2: 0}, (rel, r_fail["ranges"])
    assert r_fail["first_on"] == [], (rel, r_fail["first_on"])
    assert not r_fail["popups"], (rel, r_fail["popups"])
    assert any("did not let input A control Out 1 and Out 2 together" in m
               for m in r_fail["errors"] + r_fail["logs"]), (rel, r_fail)
    assert r_fail["meta_closed"], rel

    # 2. Permissive fake (allows two outputs on one input): Start succeeds
    d2 = tmp_path / "perm_ok"
    d2.mkdir()
    r_ok = _run_any_heating(rel, d2, monkeypatch, start_side="above_6K",
                            lab_fake=False, zones_override=_both_zones)
    assert r_ok["running"] and not r_ok["errors"], (rel, r_ok["errors"], r_ok["logs"])
    assert r_ok["first_on"] and r_ok["first_on"][0][1] == 1, (rel, r_ok["first_on"])

    # 3. Live zone table with a "both" row: refused, old table kept, run goes on
    d3 = tmp_path / "live_refuse"
    d3.mkdir()
    r_live = _run_any_heating(rel, d3, monkeypatch, start_side="below_6K",
                              lab_fake=True, live_zones=_both_zones)
    assert r_live["running"] and not r_live["errors"], (rel, r_live["errors"], r_live["logs"])
    assert r_live["live_refused"], (rel, r_live["logs"], r_live["statuses"])
    assert r_live["handed_over"], (rel, r_live["logs"])


def test_t_control_fixed_both_outputs_and_ls340_heating(tmp_path, monkeypatch):
    """Fixed mode with both outputs is checked at Start on LS350; LS340 heating
    never runs OUTMODE? and starts normally."""
    rel, cls = sup.CCR_MODULES[0]
    # Fixed mode both outputs on lab-like fake -> fails cleanly, no pop-up
    d1 = tmp_path / "fixed_fail"
    d1.mkdir()
    mod, g, _root = sup.build_gui(rel, cls)
    popups = []
    monkeypatch.setattr(mod, "messagebox", _PopupRecorder(popups))
    sim = _LabOutmodeSim()
    g.save_dir = str(d1)
    g.ctrl_mode_var.set(mod.CTRL_350)
    g._on_ctrl_mode_changed()
    g.ls350.rm = g.ls340.rm = RM(s350=sim)
    g.ls350._sleep = lambda s: None
    g.logs, g.status = [], []
    g.log = g.logs.append
    g._set_status = lambda text, color=None: g.status.append(text)
    g._schedule_poll = lambda ms: None
    g.pid_mode_var.set("fixed")
    g.fixed_heater_var.set(mod.FIXED_HEATER_LABELS[3])
    g.ls350.connect("GPIB0::12::INSTR")
    _heat(sim, 10.0)
    g.start_ramp()
    assert not g.is_running and sim.r == {1: 0, 2: 0} and not popups
    assert any("did not let input A control Out 1 and Out 2 together" in m for m in g.logs)
    assert g.status and "ERROR:" in g.status[-1]
    assert g.data_file is None

    # LS340 heating mode -> never sends OUTMODE? and starts cleanly
    d2 = tmp_path / "ls340_ok"
    d2.mkdir()
    _m2, g2, sim340 = _run(d2, model="340", temp=10.0)
    assert g2.is_running and sim340.r[1] > 0
    assert not any(c.startswith("OUTMODE") for c in sim340.sent)


def test_live_fixed_settings_during_a_zone_run_on_the_lab_fake(tmp_path):
    """A zone run on Out 1 left Out 2 without its input. Fixed settings applied
    live: both outputs refused, Out 2 alone gets the input back before its range."""
    _mod, g, sim = _run_with_sim(tmp_path, _LabOutmodeSim(), temp=10.0)
    assert sim.r == {1: 4, 2: 0} and sim.outmode[2] == "1,0,0"
    g.pid_mode_var.set("fixed")
    g._fixed_settings = lambda: {n: (15.0, 1.0, 0.0, 0.0, 5) for n in (1, 2)}
    n = len(sim.sent)
    g._apply_fixed_live()
    assert g.is_running and len(sim.sent) == n and sim.r == {1: 4, 2: 0}
    assert any("Live fixed settings refused" in m for m in g.logs)
    g._fixed_settings = lambda: {2: (15.0, 1.0, 0.0, 0.0, 5)}
    g._apply_fixed_live()
    assert g.is_running and sim.r == {1: 0, 2: 5} and sim.outmode[2] == "1,1,0"
    sent = sim.sent[n:]
    assert sent.index("RANGE 1,0") < sent.index("OUTMODE 2,1,1,0") < sent.index("RANGE 2,5")
    # Out 1 stops its ramp, Out 2 ramps from the present temperature.
    assert sent.index("RANGE 1,0") < sent.index("RAMP 1,0,0") < sent.index("SETP 1,10.000")
    ramp = [c for c in sent if c.startswith(("RAMP 2,", "SETP 2,"))]
    assert ramp[:2] == ["RAMP 2,0,0", "SETP 2,10.000"] and ramp[2].startswith("RAMP 2,1,")
    assert ramp[3] == "SETP 2,100.000" and sent.index(ramp[3]) < sent.index("RANGE 2,5")
    # The same output again: its ramp is left alone.
    n = len(sim.sent)
    g._apply_fixed_live()
    assert not [c for c in sim.sent[n:] if c.startswith(("RAMP 2,", "SETP 2,"))]


def test_live_fixed_output_change_needs_a_valid_temperature(tmp_path):
    _mod, g, sim = _run_with_sim(tmp_path, _LabOutmodeSim(), temp=10.0)
    g.pid_mode_var.set("fixed")
    g._fixed_settings = lambda: {2: (15.0, 1.0, 0.0, 0.0, 5)}
    _heat(sim, math.nan)
    g._apply_fixed_live()
    assert g.is_running and sim.r == {1: 4, 2: 0}
    assert any("no valid temperature" in m for m in g.logs)


@pytest.mark.parametrize("new_out", [1, 2])
def test_live_fixed_settings_stop_for_a_trip_without_a_temperature(tmp_path, new_out):
    _mod, g, sim = _run_with_sim(tmp_path, _LabOutmodeSim(), temp=10.0)
    g.pid_mode_var.set("fixed")
    g._fixed_settings = lambda: {new_out: (15.0, 1.0, 0.0, 0.0, 5)}
    _heat(sim, math.nan)
    n = len(sim.sent)
    sim.trip(1, 0)
    g._apply_fixed_live()
    _stopped(g, sim, n)


@pytest.mark.parametrize("reached", [False, True])
def test_live_output_change_ends_a_lag_guard_pause(tmp_path, reached):
    _mod, g, sim = _run_with_sim(tmp_path, _LabOutmodeSim(), temp=10.0)
    g.lag_watchdog.enabled = g.lag_watchdog.paused = True
    g.reached = reached
    g.pid_mode_var.set("fixed")
    g._fixed_settings = lambda: {2: (15.0, 1.0, 0.0, 0.0, 5)}
    g._apply_fixed_live()
    assert not g.lag_watchdog.paused and sim.r == {1: 0, 2: 5}
    assert [c for c in sim.sent if c.startswith("SETP 2,")][-1] == "SETP 2,100.000"


@pytest.mark.parametrize("bad", ["nan", "status"])
def test_an_output_that_goes_off_stops_its_ramp_without_a_temperature(tmp_path, bad):
    _mod, g, sim = _run_with_sim(tmp_path, TripSim("350"), temp=10.0)
    g._both_allowed = True
    g.pid_mode_var.set("fixed")
    g._fixed_settings = lambda: {n: (15.0, 1.0, 0.0, 0.0, 5) for n in (1, 2)}
    g._apply_fixed_live()
    assert sim.r == {1: 5, 2: 5}
    if bad == "nan":
        _heat(sim, math.nan)
    else:
        _heat(sim, 0.0)
        g.ls350.get_reading_status = lambda inp: "temp underrange"
    n = len(sim.sent)
    g._fixed_settings = lambda: {1: (15.0, 1.0, 0.0, 0.0, 5)}
    g._apply_fixed_live()
    sent = sim.sent[n:]
    assert g.is_running and sim.r == {1: 5, 2: 0} and "RAMP 2,0,0" in sent
    assert not [c for c in sent if c.startswith("SETP 2,")]


def test_lost_reply_in_a_live_output_change_says_so_and_a_later_trip_is_seen(tmp_path):
    _mod, g, sim = _run_with_sim(tmp_path, _LabOutmodeSim(), temp=10.0)
    g.pid_mode_var.set("fixed")
    g._fixed_settings = lambda: {2: (15.0, 1.0, 0.0, 0.0, 5)}
    real = sim.query

    def lose_after_on(cmd):
        if cmd == "RANGE? 2" and sim.r[2] > 0:
            raise RuntimeError("VI_ERROR_TMO")
        return real(cmd)

    sim.query = lose_after_on
    g._apply_fixed_live()
    sim.query = real
    assert g.is_running and sim.r == {1: 0, 2: 5}
    assert g.status[-1].startswith("LIVE SETTINGS NOT FINISHED")
    g._monitoring_tick()
    assert g.is_running
    n = len(sim.sent)
    sim.trip(2, 0)
    g._monitoring_tick()
    _stopped(g, sim, n)


def test_a_typing_mistake_in_live_fixed_settings_changes_nothing(tmp_path):
    _mod, g, sim = _run_with_sim(tmp_path, _LabOutmodeSim(), temp=10.0)
    g.pid_mode_var.set("fixed")

    def typo():
        raise ValueError("could not convert string to float: 'abc'")

    g._fixed_settings = typo
    n, status = len(sim.sent), list(g.status)
    g._apply_fixed_live()
    assert g.is_running and len(sim.sent) == n and g.status == status
    assert any("Nothing was changed" in m for m in g.logs)


def test_refused_then_allowed_live_table_and_the_next_start(tmp_path):
    mod, g, sim = _run_with_sim(tmp_path, _LabOutmodeSim(), temp=10.0)
    old, both = g.zones, _both_zones(mod)
    collect = g._collect_zones
    g._collect_zones = lambda: list(both)
    assert g._apply_zone_table() is False and g.zones is old
    g._collect_zones = collect
    g.lbl_status.config(text="LIVE ZONE TABLE REFUSED (BOTH OUTPUTS)")
    assert g._apply_zone_table() is True
    assert g.status[-1].startswith("RAMPING TO")
    # A check passed in an earlier run does not count for the next one.
    g.stop_ramp()
    g._both_allowed = True
    g.start_ramp()
    assert g.is_running and g._both_allowed is False


def test_old_start_order_fails_above_6k_on_lab_fake():
    """Show the old Start prepare loop (Out 1 then Out 2) leaves Out 1 with
    input 0 on the lab-like fake when starting above 6 K, whereas the new
    order (first heating output prepared last) keeps Out 1 on input A."""
    rel, cls = sup.CCR_MODULES[0]
    mod = sup.load_with_fake_tk(rel)
    zones = mod.ZONES_CCR_DUAL
    run_outputs = (1, 2)
    t0 = 10.0

    # Old order: Out 1 then Out 2 -> Out 1 loses input A before RANGE 1,4
    sim_old = _LabOutmodeSim()
    ctl_old = mod.LS350Control(resource_manager=RM(s350=sim_old), sleep_fn=lambda s: None)
    ctl_old.connect("GPIB0::12::INSTR")
    for n in run_outputs:
        ctl_old.prepare_output(n, "A")
    assert ctl_old.get_output_mode(1)["input"] == 0, sim_old.outmode

    # New order: first heating output (Out 1 at 10 K) prepared last -> keeps input A
    sim_new = _LabOutmodeSim()
    ctl_new = mod.LS350Control(resource_manager=RM(s350=sim_new), sleep_fn=lambda s: None)
    ctl_new.connect("GPIB0::12::INSTR")
    first = mod.HEATER_OUTPUTS[zones[mod.select_zone(zones, t0)][1]]
    for n in sorted(run_outputs, key=lambda n: n in first):
        ctl_new.prepare_output(n, "A")
    assert ctl_new.get_output_mode(1)["input"] == 1, sim_new.outmode


class _LabFormattedLS350(_LabOutmodeSim):
    """Lab-like LS350 using real wire reply strings (signs, leading zeros, \\r\\n)
    and the single-input OUTMODE rule (likely, not proven on firmware 1.7)."""

    def __init__(self, t0=4.0):
        super().__init__()
        self.temp = {c: float(t0) for c in "ABCD"}
        self.pid = {1: (0.5, 4.0, 0.0), 2: (10.0, 2.0, 0.0)}
        self.mout = {1: 0.0, 2: 0.0}
        self.setp = {1: float(t0), 2: float(t0)}
        self.ramp = {1: (0, 0.0), 2: (0, 0.0)}

    def write(self, cmd):
        super().write(cmd)
        head, _, args = cmd.partition(" ")
        parts = [p.strip() for p in args.split(",")]
        if head == "PID" and len(parts) == 4:
            self.pid[int(parts[0])] = (float(parts[1]), float(parts[2]), float(parts[3]))
        elif head == "MOUT" and len(parts) == 2:
            self.mout[int(parts[0])] = float(parts[1])
        elif head == "SETP" and len(parts) == 2:
            self.setp[int(parts[0])] = float(parts[1])
        elif head == "RAMP" and len(parts) == 3:
            self.ramp[int(parts[0])] = (int(parts[1]), float(parts[2]))

    def query(self, cmd):
        if cmd == "*IDN?":
            return "LSCI,MODEL350,LSA2503,1.7\r\n"
        if cmd.startswith("KRDG?"):
            self.sent.append(cmd)
            ch = cmd.split()[1]
            return f"{self.temp[ch]:+08.3f}\r\n"
        if cmd.startswith("RDGST?"):
            self.sent.append(cmd)
            return "000\r\n"
        if cmd.startswith("HTRSET?"):
            self.sent.append(cmd)
            n = int(cmd.split()[1])
            return ("1,2,+0.100,1\r\n" if n == 1 else "1,0,+1.732,1\r\n")
        if cmd.startswith("OUTMODE?"):
            self.sent.append(cmd)
            return f"{self.outmode[int(cmd.split()[1])]}\r\n"
        if cmd.startswith("RANGE?"):
            self.sent.append(cmd)
            return f"{self.r[int(cmd.split()[1])]}\r\n"
        if cmd.startswith("HTR?"):
            self.sent.append(cmd)
            n = int(cmd.split()[1])
            val = self.mout[n] if self.r[n] > 0 else 0.0
            return f"{val:+06.1f}\r\n"
        if cmd.startswith("MOUT?"):
            self.sent.append(cmd)
            n = int(cmd.split()[1])
            return f"{self.mout[n]:+07.2f}\r\n"
        if cmd.startswith("PID?"):
            self.sent.append(cmd)
            p, i, d = self.pid[int(cmd.split()[1])]
            return f"{p:+07.1f},{i:+06.1f},{d:+05.1f}\r\n"
        if cmd.startswith("SETP?"):
            self.sent.append(cmd)
            return f"{self.setp[int(cmd.split()[1])]:+08.3f}\r\n"
        if cmd.startswith("RAMP?"):
            self.sent.append(cmd)
            on, rt = self.ramp[int(cmd.split()[1])]
            return f"{on},{rt:+06.3f}\r\n"
        if cmd.startswith("HTRST?"):
            self.sent.append(cmd)
            return "0\r\n"
        if cmd.startswith("TLIMIT?"):
            self.sent.append(cmd)
            ch = cmd.split()[1].strip().upper()
            return f"+{self.tlimit.get(ch, 0):04d}\r\n"
        if cmd.startswith("INCRV?"):
            self.sent.append(cmd)
            return "21\r\n"
        if cmd.startswith("CRVHDR?"):
            self.sent.append(cmd)
            n = int(cmd.split()[1])
            return f"{self.crvhdr.get(n, '               ,          ,0,+000.000,1')}\r\n"
        return super().query(cmd)


def _check_default_preset_writes(writes, label):
    """Verify untouched default-preset Start/ramp writes:
    OUTMODE 1, PID 1,30,10,0, MOUT 1,10.00, RANGE 1,5 only (never R1..R4),
    never RANGE 2 > 0, and no change of PID or MOUT values across 6 K and 18 K
    (including rejecting MOUT 'auto', which sends MOUT 1,0.00)."""
    assert any(w == "OUTMODE 1,1,1,0" for w in writes), (label, writes)
    pids = [w for w in writes if w.startswith("PID 1,")]
    assert pids, (label, writes)
    for w in pids:
        vals = tuple(float(x) for x in w.split(",")[1:])
        assert vals == (30.0, 10.0, 0.0), (label, w, writes)

    r1_codes = [int(w.split(",")[1]) for w in writes if w.startswith("RANGE 1,")]
    assert 5 in r1_codes and all(c in (0, 5) for c in r1_codes), (label, r1_codes, writes)
    assert not any(
        w.startswith("RANGE 2,") and int(w.split(",")[1]) > 0 for w in writes
    ), (label, writes)

    # Active heating window: from first PID 1 until final shutdown RANGE 1,0
    # after the last RANGE 1,5. Every MOUT 1 in this window must be 10.0
    # (an "auto" MOUT sends MOUT 1,0.00 and fails here).
    first_pid = next(i for i, w in enumerate(writes) if w.startswith("PID 1,"))
    last_on = max(i for i, w in enumerate(writes) if w == "RANGE 1,5")
    shutdown_idx = next(
        (i for i in range(last_on + 1, len(writes)) if writes[i] == "RANGE 1,0"),
        len(writes),
    )
    active_mouts = [
        float(w.split(",")[1])
        for w in writes[first_pid:shutdown_idx]
        if w.startswith("MOUT 1,")
    ]
    assert active_mouts and all(m == 10.0 for m in active_mouts), (label, active_mouts, writes)


@pytest.mark.parametrize("rel", _ALL_10_HEATING, ids=lambda r: os.path.basename(r)[:-7])
@pytest.mark.parametrize("start_t", [4.0, 30.0], ids=["from_4K", "from_30K"])
def test_all_10_heating_programs_default_preset_start_and_ramp_through_6k_and_18k(
    rel, start_t, tmp_path, monkeypatch
):
    """Stage 2: Start with untouched defaults on all 10 heating programs against
    a lab-formatted, single-input simulated LS350 (from 4 K and from 30 K) sends
    OUTMODE 1, PID 1,30,10,0, MOUT 1,10.00, RANGE 1,5, never RANGE 2 > 0, and
    going through 6 K and 18 K causes no change of PID or MOUT values."""
    if rel == _T_CONTROL:
        sim = _LabFormattedLS350(t0=start_t)
        mod_rel, cls = sup.CCR_MODULES[0]
        mod, g, _root = sup.build_gui(mod_rel, cls)
        g.save_dir = str(tmp_path)
        g.ctrl_mode_var.set(mod.CTRL_350)
        g._on_ctrl_mode_changed()
        g.ls350.rm = g.ls340.rm = RM(s350=sim)
        g.ls350._sleep = lambda s: None
        g.logs, g.status = [], []
        g.log = g.logs.append
        g._set_status = lambda text, color=None: g.status.append(text)
        g._schedule_poll = lambda ms: None
        g.ls350.connect("GPIB0::12::INSTR")
        g.start_ramp()
        assert g.is_running, g.logs
        if start_t == 4.0:
            for t in (5.0, 7.0, 12.0, 20.0, 25.0):
                _heat(sim, t)
                g._monitoring_tick()
                assert g.is_running, g.logs
        else:
            _heat(sim, 35.0)
            g._monitoring_tick()
            assert g.is_running, g.logs
        _check_default_preset_writes(sim.sent, (rel, start_t))
        return

    if rel in _KEITHLEY_HEATING:
        real_write = _dead_bus.Session.write
        real_ls350 = _dead_bus.ls350_device
        real_ls340 = _dead_bus.ls340_device
        outmodes = {1: "0,0,0", 2: "0,0,0"}
        ranges = {1: 0, 2: 0}

        def ls350_dev():
            dev = real_ls350()
            dev.replies.update({
                "*IDN?": "LSCI,MODEL350,LSA2503,1.7\r\n",
                "HTRSET? 1": "1,2,+0.100,1\r\n",
                "HTRSET? 2": "1,0,+1.732,1\r\n",
                "OUTMODE? 1": "0,0,0\r\n",
                "OUTMODE? 2": "0,0,0\r\n",
                "RANGE? 1": "0\r\n",
                "RANGE? 2": "0\r\n",
                "HTR? 1": "+010.0\r\n",
                "HTR? 2": "+000.0\r\n",
                "MOUT? 1": "+010.00\r\n",
                "MOUT? 2": "+000.00\r\n",
                "PID? 1": "+0030.0,+0010.0,+000.0\r\n",
                "PID? 2": "+0010.0,+0002.0,+000.0\r\n",
                "SETP? 1": f"{start_t:+08.3f}\r\n",
                "SETP? 2": f"{start_t:+08.3f}\r\n",
                "RAMP? 1": "0,+0.000\r\n",
                "RAMP? 2": "0,+0.000\r\n",
                "HTRST? 1": "0\r\n",
                "HTRST? 2": "0\r\n",
                "RDGST? A": "000\r\n",
                "TLIMIT? A": "+0315\r\n",
            })
            return dev

        def ls340_dev():
            dev = real_ls340()
            dev.replies.update({
                "KRDG? A": "+297.223E+0\r\n",
                "KRDG? B": "+296.500E+0\r\n",
                "HTRST?": "00\r\n",
                "RANGE?": "0\r\n",
            })
            return dev

        def write(self, cmd):
            real_write(self, cmd)
            if self.addr == _dead_bus.LS350:
                head, _, args = cmd.partition(" ")
                parts = [p.strip() for p in args.split(",")]
                if head == "OUTMODE" and len(parts) >= 4:
                    outmodes[int(parts[0])] = ",".join(parts[1:])
                    _apply_lab_outmode_rule(outmodes, ranges, cmd)
                    for n in (1, 2):
                        self.dev.replies[f"OUTMODE? {n}"] = f"{outmodes[n]}\r\n"
                        self.dev.replies[f"RANGE? {n}"] = f"{ranges[n]}\r\n"
                elif head == "RANGE" and len(parts) == 2:
                    ranges[int(parts[0])] = int(parts[1])
                    self.dev.replies[f"RANGE? {parts[0]}"] = f"{parts[1]}\r\n"
                elif head == "SETP" and len(parts) == 2:
                    self.dev.replies[f"SETP? {parts[0]}"] = f"{float(parts[1]):+08.3f}\r\n"

        seq = [4.0, 4.0, 5.5, 7.0, 12.0, 20.0, 25.0] if start_t == 4.0 else [30.0, 30.0, 32.0, 35.0]
        with monkeypatch.context() as mp:
            mp.setattr(_dead_bus, "ls350_device", ls350_dev)
            mp.setattr(_dead_bus, "ls340_device", ls340_dev)
            mp.setattr(_dead_bus.Session, "write", write)
            r = _dead_bus.run_worker(
                rel, mp, tmp_path, (), after=len(seq),
                temps=lambda n, s=seq: s[min(n - 1, len(s) - 1)],
            )
        errors = [str(p) for k, p in r.msgs if k == "error"]
        assert not errors, (rel, errors, r.log)
        _check_default_preset_writes(r.ls350.log, (rel, start_t))
        return

    # Dielectric T-Scan or Step Frequency Scan
    mod = _diel_sup.load(rel)
    is_step = rel in _STEP_HEATING
    goal = 25.0 if start_t == 4.0 else 35.0

    class LabFmtDielLS350(_step_sup.FollowLS350 if is_step else _diel_sup.FakeLS350):
        def __init__(self):
            if is_step:
                super().__init__(t0=start_t, step=2.5)
            else:
                super().__init__(t0=start_t, goal=goal, step=2.5)
            self.state.update({
                "*IDN?": "LSCI,MODEL350,LSA2503,1.7\r\n",
                "HTRSET? 1": "1,2,+0.100,1\r\n",
                "HTRSET? 2": "1,0,+1.732,1\r\n",
                "OUTMODE? 1": "0,0,0\r\n",
                "OUTMODE? 2": "0,0,0\r\n",
                "RANGE? 1": "0\r\n",
                "RANGE? 2": "0\r\n",
                "HTR? 1": "+010.0\r\n",
                "HTR? 2": "+000.0\r\n",
                "MOUT? 1": "+010.00\r\n",
                "MOUT? 2": "+000.00\r\n",
                "PID? 1": "+0030.0,+0010.0,+000.0\r\n",
                "PID? 2": "+0010.0,+0002.0,+000.0\r\n",
                "HTRST? 1": "0\r\n",
                "HTRST? 2": "0\r\n",
                "RDGST? A": "000\r\n",
                "TLIMIT? A": "+0315\r\n",
            })

        def write(self, cmd):
            super().write(cmd)
            head, _, args = cmd.partition(" ")
            parts = [p.strip() for p in args.split(",")]
            if head == "OUTMODE" and len(parts) >= 4:
                om = {1: self.state["OUTMODE? 1"].strip(), 2: self.state["OUTMODE? 2"].strip()}
                rm = {1: int(self.state["RANGE? 1"].strip()), 2: int(self.state["RANGE? 2"].strip())}
                _apply_lab_outmode_rule(om, rm, cmd)
                for n in (1, 2):
                    self.state[f"OUTMODE? {n}"] = f"{om[n]}\r\n"
                    self.state[f"RANGE? {n}"] = f"{rm[n]}\r\n"

    ls350 = LabFmtDielLS350()
    ls340 = _diel_sup.FakeLS340()
    if is_step:
        sps = [5.0, 10.0, 22.0] if start_t == 4.0 else [33.0]
        cfg = _step_sup.step_cfg(mod, (1000.0,), sps, str(tmp_path), soak=0.8, poll=0.02)
        msgs, _g, _fake = _step_sup.run_step(mod, ls350, ls340, cfg)
    else:
        cfg = _diel_sup.heating_cfg(mod, (1000.0,), str(tmp_path), target_t=goal, rate=2.0, dwell=0.05, delay=0.01)
        fake = _diel_sup.fake_adapter_class(mod)
        g = _diel_sup.make_gui(mod, "DielectricCCRHeatingGUI", ls350, ls340, fake)
        try:
            msgs = _diel_sup.run_worker(g, cfg, timeout=60.0)
        finally:
            g._restore()
    errors = [str(p) for k, p in msgs if k == "error"]
    assert not errors, (rel, start_t, errors)
    _check_default_preset_writes(ls350.writes, (rel, start_t))


def test_t_control_fixed_mode_defaults_start_on_lab_fake(tmp_path):
    """H1 untouched Fixed mode defaults: Out 1 only, R5, P 30, I 10, D 0, MOUT 10, rate 1 K/min."""
    sim = _LabFormattedLS350(t0=4.0)
    mod_rel, cls = sup.CCR_MODULES[0]
    mod, g, _root = sup.build_gui(mod_rel, cls)
    g.save_dir = str(tmp_path)
    g.ctrl_mode_var.set(mod.CTRL_350)
    g._on_ctrl_mode_changed()
    g.pid_mode_var.set("fixed")
    g.ls350.rm = g.ls340.rm = RM(s350=sim)
    g.ls350._sleep = lambda s: None
    g.logs, g.status = [], []
    g.log = g.logs.append
    g._set_status = lambda text, color=None: g.status.append(text)
    g._schedule_poll = lambda ms: None
    g.ls350.connect("GPIB0::12::INSTR")
    g.start_ramp()
    assert g.is_running, g.logs
    _check_default_preset_writes(sim.sent, ("H1 fixed", 4.0))
    assert any(w == "RAMP 1,1,1" or w == "RAMP 1,1,1.0" or w.startswith("RAMP 1,1,1") for w in sim.sent), sim.sent


# ------------------------------------------------ Stage 2B: safe TLIMIT defaults

def _run_stage2b_program(
    rel,
    tmp_path,
    monkeypatch,
    *,
    tlimit_on=True,
    cutoff=315.0,
    target=25.0,
    init_tlimit=None,
    tlimit_sticky=True,
    crv_limit=325.0,
    out3_mode="0,0,0",
    fail_query=None,
    step_extra=None,
):
    """Run Start of one of the 10 CCR heating programs against a lab-formatted,
    single-input simulated LS350. Returns (writes, logs, statuses, errors, popups, end_ranges)."""
    init_tl = dict({"A": 0, "B": 0, "C": 0, "D": 0}, **(init_tlimit or {}))
    crvhdr_reply = f"CX-1050-CU     ,X12345    ,4,+{crv_limit:.3f},1\r\n"
    popups = []

    if rel == _T_CONTROL:
        mod_rel, cls = sup.CCR_MODULES[0]
        mod, g, _root = sup.build_gui(mod_rel, cls)
        monkeypatch.setattr(mod, "messagebox", _PopupRecorder(popups))

        class Stage2BSim(_LabFormattedLS350):
            def __init__(self):
                super().__init__(t0=10.0)
                self.tlimit = dict(init_tl)
                self.outmode[3] = out3_mode
                self.crvhdr[21] = crvhdr_reply.strip()

            def write(self, cmd):
                if cmd.startswith("TLIMIT ") and not tlimit_sticky:
                    self.sent.append(cmd)
                    return
                super().write(cmd)

            def query(self, cmd):
                if fail_query and cmd.startswith(fail_query):
                    self.sent.append(cmd)
                    raise RuntimeError("VI_ERROR_TMO")
                return super().query(cmd)

        sim = Stage2BSim()
        g.save_dir = str(tmp_path)
        g.ctrl_mode_var.set(mod.CTRL_350)
        g._on_ctrl_mode_changed()
        g.tlimit_var.set(tlimit_on)
        g.entries["max_temp"].delete(0, "end")
        g.entries["max_temp"].insert(0, f"{cutoff:g}")
        g.entries["target"].delete(0, "end")
        g.entries["target"].insert(0, f"{target:g}")
        g.ls350.rm = g.ls340.rm = RM(s350=sim)
        g.ls350._sleep = lambda s: None
        g.logs, g.status = [], []
        g.log = g.logs.append
        g._set_status = lambda text, color=None: g.status.append(text)
        g._schedule_poll = lambda ms: None
        g.ls350.connect("GPIB0::12::INSTR")
        g.start_ramp()
        if g.is_running:
            g._monitoring_tick()
            g.stop_ramp()
        errors = [m for m in g.logs if m.startswith("ERROR starting ramp:")]
        # Verify data files are closed
        assert getattr(g, "csv_file", None) is None
        return list(sim.sent), list(g.logs), list(g.status), errors, popups, dict(sim.r)

    if rel in _KEITHLEY_HEATING:
        mod = _dead_bus.S.load(rel)
        monkeypatch.setattr(mod, "messagebox", _PopupRecorder(popups))
        real_write = _dead_bus.Session.write
        real_query = _dead_bus.Session.query
        real_ls350 = _dead_bus.ls350_device
        real_ls340 = _dead_bus.ls340_device
        outmodes = {1: "0,0,0", 2: "0,0,0", 3: out3_mode, 4: "0,0,0"}
        ranges = {1: 0, 2: 0}

        def ls350_dev():
            dev = real_ls350()
            dev.replies.update({
                "*IDN?": "LSCI,MODEL350,LSA2503,1.7\r\n",
                "HTRSET? 1": "1,2,+0.100,1\r\n",
                "HTRSET? 2": "1,0,+1.732,1\r\n",
                "OUTMODE? 1": "0,0,0\r\n",
                "OUTMODE? 2": "0,0,0\r\n",
                "OUTMODE? 3": f"{out3_mode}\r\n",
                "OUTMODE? 4": "0,0,0\r\n",
                "RANGE? 1": "0\r\n",
                "RANGE? 2": "0\r\n",
                "HTR? 1": "+010.0\r\n",
                "HTR? 2": "+000.0\r\n",
                "MOUT? 1": "+010.00\r\n",
                "MOUT? 2": "+000.00\r\n",
                "PID? 1": "+0030.0,+0010.0,+000.0\r\n",
                "PID? 2": "+0010.0,+0002.0,+000.0\r\n",
                "SETP? 1": "+010.000\r\n",
                "SETP? 2": "+010.000\r\n",
                "RAMP? 1": "0,+0.000\r\n",
                "RAMP? 2": "0,+0.000\r\n",
                "HTRST? 1": "0\r\n",
                "HTRST? 2": "0\r\n",
                "RDGST? A": "000\r\n",
                "INCRV? A": "21\r\n",
                "CRVHDR? 21": crvhdr_reply,
                "TLIMIT? A": f"+{init_tl['A']:04d}\r\n",
                "TLIMIT? B": f"+{init_tl['B']:04d}\r\n",
                "TLIMIT? C": f"+{init_tl['C']:04d}\r\n",
                "TLIMIT? D": f"+{init_tl['D']:04d}\r\n",
            })
            return dev

        def ls340_dev():
            dev = real_ls340()
            dev.replies.update({
                "KRDG? A": "+297.223E+0\r\n",
                "KRDG? B": "+296.500E+0\r\n",
                "HTRST?": "00\r\n",
                "RANGE?": "0\r\n",
            })
            return dev

        def write(self, cmd):
            if self.addr == _dead_bus.LS350 and cmd.startswith("TLIMIT ") and not tlimit_sticky:
                self._io(cmd)
                return
            real_write(self, cmd)
            if self.addr == _dead_bus.LS350:
                head, _, args = cmd.partition(" ")
                parts = [p.strip() for p in args.split(",")]
                if head == "OUTMODE" and len(parts) >= 4:
                    outmodes[int(parts[0])] = ",".join(parts[1:])
                    _apply_lab_outmode_rule(outmodes, ranges, cmd)
                    for n in (1, 2):
                        self.dev.replies[f"OUTMODE? {n}"] = f"{outmodes[n]}\r\n"
                        self.dev.replies[f"RANGE? {n}"] = f"{ranges[n]}\r\n"
                elif head == "RANGE" and len(parts) == 2:
                    ranges[int(parts[0])] = int(parts[1])
                    self.dev.replies[f"RANGE? {parts[0]}"] = f"{parts[1]}\r\n"
                elif head == "SETP" and len(parts) == 2:
                    self.dev.replies[f"SETP? {parts[0]}"] = f"{float(parts[1]):+08.3f}\r\n"

        def query(self, cmd):
            if self.addr == _dead_bus.LS350 and fail_query and cmd.startswith(fail_query):
                self._io(cmd)
                raise _dead_bus.Timeout(cmd)
            return real_query(self, cmd)

        with monkeypatch.context() as mp:
            mp.setattr(_dead_bus, "ls350_device", ls350_dev)
            mp.setattr(_dead_bus, "ls340_device", ls340_dev)
            mp.setattr(_dead_bus.Session, "write", write)
            mp.setattr(_dead_bus.Session, "query", query)
            r = _dead_bus.run_worker(
                rel, mp, tmp_path, (), after=1,
                tlimit=tlimit_on, cutoff=cutoff, target_t=target,
                temps=lambda n: 10.0 + 0.5 * n,
            )
        logs = [str(p) for k, p in r.msgs if k == "log"]
        statuses = [str(p[0]) for k, p in r.msgs if k == "status"]
        errors = [str(p) for k, p in r.msgs if k == "error"]
        end_ranges = {1: int(r.ls350.replies["RANGE? 1"].strip()), 2: int(r.ls350.replies["RANGE? 2"].strip())}
        return list(r.ls350.log), logs, statuses, errors, popups, end_ranges

    # Dielectric T-Scan or Step Frequency Scan
    mod = _diel_sup.load(rel)
    monkeypatch.setattr(mod, "messagebox", _PopupRecorder(popups))
    is_step = rel in _STEP_HEATING

    class LabStage2BDielLS350(_step_sup.FollowLS350 if is_step else _diel_sup.FakeLS350):
        def __init__(self):
            if is_step:
                super().__init__(t0=10.0, step=5.0)
            else:
                super().__init__(t0=10.0, goal=target, step=5.0)
            self.state.update({
                "*IDN?": "LSCI,MODEL350,LSA2503,1.7\r\n",
                "HTRSET? 1": "1,2,+0.100,1\r\n",
                "HTRSET? 2": "1,0,+1.732,1\r\n",
                "OUTMODE? 1": "0,0,0\r\n",
                "OUTMODE? 2": "0,0,0\r\n",
                "OUTMODE? 3": f"{out3_mode}\r\n",
                "OUTMODE? 4": "0,0,0\r\n",
                "RANGE? 1": "0\r\n",
                "RANGE? 2": "0\r\n",
                "HTR? 1": "+010.0\r\n",
                "HTR? 2": "+000.0\r\n",
                "MOUT? 1": "+010.00\r\n",
                "MOUT? 2": "+000.00\r\n",
                "PID? 1": "+0030.0,+0010.0,+000.0\r\n",
                "PID? 2": "+0010.0,+0002.0,+000.0\r\n",
                "HTRST? 1": "0\r\n",
                "HTRST? 2": "0\r\n",
                "RDGST? A": "000\r\n",
                "INCRV? A": "21\r\n",
                "CRVHDR? 21": crvhdr_reply,
                "TLIMIT? A": f"+{init_tl['A']:04d}\r\n",
                "TLIMIT? B": f"+{init_tl['B']:04d}\r\n",
                "TLIMIT? C": f"+{init_tl['C']:04d}\r\n",
                "TLIMIT? D": f"+{init_tl['D']:04d}\r\n",
            })

        def write(self, cmd):
            if cmd.startswith("TLIMIT ") and not tlimit_sticky:
                self.writes.append(cmd)
                return
            super().write(cmd)
            head, _, args = cmd.partition(" ")
            parts = [p.strip() for p in args.split(",")]
            if head == "OUTMODE" and len(parts) >= 4:
                om = {1: self.state["OUTMODE? 1"].strip(), 2: self.state["OUTMODE? 2"].strip()}
                rm = {1: int(self.state["RANGE? 1"].strip()), 2: int(self.state["RANGE? 2"].strip())}
                _apply_lab_outmode_rule(om, rm, cmd)
                for n in (1, 2):
                    self.state[f"OUTMODE? {n}"] = f"{om[n]}\r\n"
                    self.state[f"RANGE? {n}"] = f"{rm[n]}\r\n"
            elif head == "TLIMIT" and len(parts) == 2:
                self.state[f"TLIMIT? {parts[0].upper()}"] = f"+{int(float(parts[1])):04d}\r\n"

        def query(self, cmd):
            if fail_query and cmd.startswith(fail_query):
                raise RuntimeError("VI_ERROR_TMO")
            return super().query(cmd)

    ls350 = LabStage2BDielLS350()
    ls340 = _diel_sup.FakeLS340()
    if is_step:
        cfg = _step_sup.step_cfg(
            mod, (1000.0,), [target], str(tmp_path), soak=0.5, poll=0.01,
            cutoff=cutoff, tlimit=tlimit_on,
        )
        cfg.update(step_extra or {})
        msgs, _g, _fake = _step_sup.run_step(mod, ls350, ls340, cfg)
    else:
        cfg = _diel_sup.heating_cfg(
            mod, (1000.0,), str(tmp_path), target_t=target, rate=5.0,
            dwell=0.05, delay=0.01, cutoff=cutoff, tlimit=tlimit_on,
        )
        fake = _diel_sup.fake_adapter_class(mod)
        g = _diel_sup.make_gui(mod, "DielectricCCRHeatingGUI", ls350, ls340, fake)
        try:
            msgs = _diel_sup.run_worker(g, cfg, timeout=60.0)
        finally:
            g._restore()
    logs = [str(p) for k, p in msgs if k == "log"]
    statuses = [str(p[0]) for k, p in msgs if k == "status"]
    errors = [str(p) for k, p in msgs if k == "error"]
    end_ranges = {1: int(ls350.state["RANGE? 1"].strip()), 2: int(ls350.state["RANGE? 2"].strip())}
    return list(ls350.writes), logs, statuses, errors, popups, end_ranges


def test_stage2b_all_10_windows_defaults_and_presets():
    """Stage 2B: every one of the 10 heating programs opens with LS350 TLIMIT ON
    and Safety Max / Safety Cutoff = 315; choosing every CCR preset keeps 315 and
    never brings 355 back; LN2 keeps 340."""
    heating = [
        (rel, cls) for rel, cls in sup.CCR_MODULES
        if "Sensing" not in rel and "Passive" not in rel
    ]
    assert len(heating) == 10
    for rel, cls in heating:
        mod, g, _root = sup.build_gui(rel, cls)
        assert g.tlimit_var.get() is True, rel
        key = "max_temp" if rel == _T_CONTROL else "Safety Cutoff (K)"
        assert g.entries[key].get() == "315", (rel, g.entries[key].get())
        for name in mod.CCR_ZONE_PRESETS:
            g.preset_var.set(name)
            g._on_preset_selected()
            want = "340" if name.startswith("LN2 ") else "315"
            assert g.entries[key].get() == want, (rel, name, g.entries[key].get())


@pytest.mark.parametrize("rel", _ALL_10_HEATING, ids=lambda r: os.path.basename(r)[:-7])
@pytest.mark.parametrize("present,expect_write", [
    (0, True), (355, True), (315, False), (100, False),
], ids=["tlimit_0", "tlimit_355", "tlimit_315", "tlimit_100"])
def test_stage2b_all_10_start_tlimit_never_raises_upwards(
    rel, present, expect_write, tmp_path, monkeypatch
):
    writes, logs, _statuses, errors, popups, end_ranges = _run_stage2b_program(
        rel, tmp_path, monkeypatch, tlimit_on=True, cutoff=315.0, target=25.0,
        init_tlimit={"A": present},
    )
    assert not errors, (rel, present, errors, logs)
    assert popups == [], (rel, popups)
    assert end_ranges == {1: 0, 2: 0}, (rel, end_ranges)
    tl_writes = [w for w in writes if w.startswith("TLIMIT ")]
    if expect_write:
        assert tl_writes == ["TLIMIT A,315"], (rel, present, tl_writes)
        first_tl = writes.index("TLIMIT A,315")
        first_on = next(i for i, w in enumerate(writes) if w.startswith("RANGE ") and not w.endswith(",0"))
        assert first_tl < first_on, (rel, first_tl, first_on, writes)
    else:
        assert tl_writes == [], (rel, present, tl_writes)
        assert any(
            f"LS350 TLIMIT A stays at {present} K (Safety Max is 315 K)." in m
            and "To raise it, use the front panel or LS350 Direct Control." in m
            for m in logs
        ), (rel, present, logs)


@pytest.mark.parametrize("rel", _ALL_10_HEATING, ids=lambda r: os.path.basename(r)[:-7])
def test_stage2b_all_10_box_off_writes_no_tlimit(rel, tmp_path, monkeypatch):
    writes, _logs, _statuses, errors, popups, end_ranges = _run_stage2b_program(
        rel, tmp_path, monkeypatch, tlimit_on=False, cutoff=315.0, target=25.0,
        init_tlimit={"A": 0},
    )
    assert not errors, (rel, errors)
    assert popups == [], (rel, popups)
    assert end_ranges == {1: 0, 2: 0}
    assert not any(w.startswith("TLIMIT ") for w in writes), (rel, writes)


@pytest.mark.parametrize("rel", _ALL_10_HEATING, ids=lambda r: os.path.basename(r)[:-7])
def test_stage2b_all_10_wrong_tlimit_readback_aborts_cleanly_no_popup(rel, tmp_path, monkeypatch):
    writes, logs, _statuses, errors, popups, end_ranges = _run_stage2b_program(
        rel, tmp_path, monkeypatch, tlimit_on=True, cutoff=315.0, target=25.0,
        init_tlimit={"A": 355}, tlimit_sticky=False,
    )
    assert errors and any("did not stick" in e for e in errors), (rel, errors, logs)
    assert popups == [], (rel, popups)
    assert end_ranges == {1: 0, 2: 0}, (rel, end_ranges)
    assert not any(w.startswith("RANGE ") and not w.endswith(",0") for w in writes), (rel, writes)


@pytest.mark.parametrize("rel", _ALL_10_HEATING, ids=lambda r: os.path.basename(r)[:-7])
def test_stage2b_all_10_start_warnings_and_failed_read_continues(rel, tmp_path, monkeypatch):
    # All 4 warnings: TLIMIT A=20 <= target 25, curve ends at 325 < cutoff 330, Input B=1, Out 3 active
    writes, logs, statuses, errors, popups, end_ranges = _run_stage2b_program(
        rel, tmp_path, monkeypatch, tlimit_on=True, cutoff=330.0, target=25.0,
        init_tlimit={"A": 20, "B": 1}, crv_limit=325.0, out3_mode="1,1,0",
    )
    assert not errors, (rel, errors, logs)
    assert popups == [], (rel, popups)
    assert end_ranges == {1: 0, 2: 0}
    assert not any(w.startswith("TLIMIT ") for w in writes), (rel, writes)
    assert any("The LS350 will switch the heaters off at 20 K, before the target." in m for m in logs), logs
    assert any("The sensor curve ends at 325 K." in m for m in logs), logs
    assert any("Input B has a limit of 1 K: above it the LS350 switches both heaters off." in m for m in logs), logs
    assert any("LS350 analog out [3] active (not changed)." in m for m in logs), logs
    assert any("The LS350 will switch the heaters off at 20 K, before the target." in s for s in statuses), statuses
    assert any("The sensor curve ends at 325 K." in s for s in statuses), statuses
    assert not any("Input B has a limit" in s for s in statuses), statuses
    assert not any("analog out" in s for s in statuses), statuses
    if rel in _STEP_HEATING:            # stays on the line while the first setpoint is reached
        moving = [s for s in statuses if s.startswith(("RAMPING TO", "APPROACHING"))]
        assert moving and all("The sensor curve ends at 325 K." in s for s in moving), statuses

    # A failed read in warnings logs one line and the start goes on
    fail_dir = tmp_path / "fail_read"
    fail_dir.mkdir()
    _w2, logs2, _st2, errors2, popups2, _r2 = _run_stage2b_program(
        rel, fail_dir, monkeypatch, tlimit_on=True, cutoff=315.0, target=25.0,
        init_tlimit={"A": 315}, fail_query="INCRV?",
    )
    assert not errors2, (rel, errors2, logs2)
    assert popups2 == [], (rel, popups2)
    assert any("could not read sensor curve" in m for m in logs2), (rel, logs2)


@pytest.mark.parametrize("rel", _STEP_HEATING, ids=lambda r: os.path.basename(r)[:-7])
@pytest.mark.parametrize("side, warned", [("above", True), ("below", False)])
def test_stage2b_step_scan_from_above_checks_the_highest_ramp_goal(rel, side, warned, tmp_path, monkeypatch):
    """Setpoint 25 K from above ramps to 27 K first: a 26 K limit is in the way."""
    writes, logs, _statuses, errors, _popups, _ranges = _run_stage2b_program(
        rel, tmp_path, monkeypatch, init_tlimit={"A": 26},
        step_extra={"approach_side": side, "app_band": 2.0},
    )
    assert not errors, (errors, logs)
    assert any("switch the heaters off at 26 K" in m for m in logs) is warned, logs


def test_stage2b_ls340_mode_sends_nothing_to_ls350(tmp_path, monkeypatch):
    """H1 in LS340-only mode (even with TLIMIT box ON by default) sends nothing to an LS350."""
    mod_rel, cls = sup.CCR_MODULES[0]
    mod, g, _root = sup.build_gui(mod_rel, cls)
    popups = []
    monkeypatch.setattr(mod, "messagebox", _PopupRecorder(popups))
    sim340 = Sim("340")
    g.save_dir = str(tmp_path)
    g.ctrl_mode_var.set(mod.CTRL_340)
    g._on_ctrl_mode_changed()
    assert g.tlimit_var.get() is True
    g.ls350.rm = g.ls340.rm = RM(s340=sim340)
    g.ls350._sleep = lambda s: None
    g.logs, g.status = [], []
    g.log = g.logs.append
    g._set_status = lambda text, color=None: g.status.append(text)
    g._schedule_poll = lambda ms: None
    g.ls350.connect("GPIB0::19::INSTR")
    g.start_ramp()
    assert g.is_running, g.logs
    assert popups == []
    assert not any(c.startswith(("TLIMIT", "INCRV", "CRVHDR", "OUTMODE")) for c in sim340.sent), sim340.sent
    g.stop_ramp()
