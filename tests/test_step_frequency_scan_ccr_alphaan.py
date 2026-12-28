"""
Tests for pica/novocontrol/Step_Frequency_Scan_CCR_AlphaAN_GUI.py (Issue #53 T):
CCR step frequency scan, Alpha-AN + LS350 dual heater + LS340.

Fake LS350 / LS340 / Alpha-AN (tests/step_freq_ccr_test_support.py on top of
tests/ccr_dielectric_test_support.py); the worker runs on a thread, no window
is created. Runs under pytest or as plain python.
"""

import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import step_freq_ccr_test_support as st  # noqa: E402
import ccr_dielectric_safety_test_support as safety  # noqa: E402
import ccr_dielectric_test_support as sup  # noqa: E402
import alpha_sim_test_support as sim  # noqa: E402

REL = "pica/novocontrol/Step_Frequency_Scan_CCR_AlphaAN_GUI.py"
MOD = sup.load(REL)
PICA = "_FreqScan_pica_format.dat"
WINDETA = "_FreqScan_windeta_format.txt"


def test_pure_helpers():
    st.check_pure_helpers(MOD)


def test_window_rule_and_opt_in_heater_rule():
    st.check_window_rule(MOD)


def test_step_config_validation():
    st.check_step_config_validation(MOD)


def test_full_run_two_setpoints_pica_and_windeta_files():
    files, _cfg = st.check_full_run(MOD, (PICA, WINDETA))
    pica = sup.read_lines(files[(2, PICA)])
    meta = [ln for ln in pica if ln.startswith("#")]
    assert meta[0].startswith("# Sample: FakeSample | T_set = 8.0 K | ACV: 1.0 Vrms")
    assert all(ln.isascii() for ln in pica)
    header = pica[len(meta)].split("\t")
    assert header[0] == "Frequency" and header[-1] == "T_set(K)" and len(header) == 20
    rows = [ln.split("\t") for ln in pica[len(meta) + 1:]]
    assert len(rows) == 2 and all(float(r[-1]) == 8.0 for r in rows)

    with open(files[(2, WINDETA)], "rb") as f:
        raw = f.read()
    assert b"\r\n" in raw and b"\n" not in raw.replace(b"\r\n", b"")    # CRLF only
    wl = raw.decode("cp1252").split("\r\n")
    assert wl[0].startswith("FakeSample 8.00 K, ")
    assert wl[1].startswith("Fixed value(s) :  AC Volt  [Vrms]=")
    assert wl[2] == MOD.WINDETA_FSCAN_HEADER and len(wl[2].split("\t")) == 11
    data = [ln.split("\t") for ln in wl[3:] if ln]
    assert len(data) == 2 and all(len(r) == 11 for r in data)
    # eps' = Cp / C0 with Cp = 1e-11 F (fake), C0 from area 10 mm^2, d 0.5 mm
    c0 = MOD.compute_c0_from_area(10.0, 0.5)
    assert math.isclose(float(data[0][1]), 1e-11 / c0, rel_tol=1e-2)


def test_dielectric_conversion_matches_fscan_module():
    zr, zi, f, c0 = 1e6, -1.0 / (2 * math.pi * 1e3 * 1e-11), 1e3, 1.77e-13
    row = MOD.impedance_to_dielectric(zr, zi, f, c0)
    eps1, eps2 = MOD.calculate_eps(f, zr, zi, c0)
    assert math.isclose(row[1], eps1) and math.isclose(row[2], eps2)
    out = MOD.windeta_fscan_row(row, MOD.loss_phase_cp_g(zr, zi, f))
    assert len(out) == 11 and math.isclose(out[3], eps2 / eps1, rel_tol=1e-9)


def test_invalid_status_point_discarded_fatal_status_ends_run():
    cfg = st.step_cfg(MOD, (1000.0, 2000.0), [5.0])
    msgs, _g, fake = st.run_step(MOD, st.FollowLS350(t0=4.8), sup.FakeLS340(), cfg, script=[3, None])
    text = "\n".join(sup.logs(msgs))
    assert "point discarded" in text, text
    assert st.load_meta(cfg)['points_measured'] == 1
    rows = [ln for ln in sup.read_lines(os.path.join(cfg['out_dir'], f"{cfg['base']}_S01_5.00K{PICA}"))
            if not ln.startswith(("#", "Frequency"))]
    assert len(rows) == 1 and float(rows[0].split("\t")[0]) == 2000.0

    cfg = st.step_cfg(MOD, (1000.0,), [5.0])
    ls350 = st.FollowLS350(t0=4.8)
    msgs, _g, fake = st.run_step(MOD, ls350, sup.FakeLS340(), cfg, script=[6])
    errs = [p for k, p in msgs if k == "error"]
    assert errs and "status 6" in errs[0]
    assert fake.CALLS["reconnect"] == 0                  # a hardware fault is not retried
    assert set(st.range_writes(ls350)[-2:]) == {"RANGE 1,0", "RANGE 2,0"}


def test_ls340_dropout_keeps_rows_with_flag():
    st.check_ls340_dropout(MOD)


def test_ls340_dropout_recovers_diagnostics_and_metadata():
    st.check_dropout_recovers(MOD)


def test_skip_first_setpoint():
    st.check_skip_first_setpoint(MOD, PICA)


def test_pause_and_resume_pin_the_setpoint():
    st.check_pause_resume_pins_setpoint(MOD)


def test_stop_before_any_heater_write():
    st.check_stop_before_heaters(MOD)


def test_safety_cutoff_turns_heaters_off():
    st.check_safety_cutoff(MOD)


def test_timeout_still_sweeps():
    st.check_timeout_still_sweeps(MOD, PICA)


def test_opt_in_heater_rule_reaches_worker():
    st.check_heater_rule_reaches_worker(MOD)


def test_alpha_protocol_kept():
    """The Alpha backend is byte-identical to the CCR Alpha T-scan's (every set
    command read as an ack, *RST rejoin wait, no DCV / DCE sent) and the
    terminal log is installed."""
    with open(os.path.join(sup.ROOT, REL), encoding="utf-8") as f:
        text = f.read()
    ref_path = os.path.join(sup.ROOT, "pica/novocontrol/Temprature_Scan_CCR_AlphaAN_GUI.py")
    with open(ref_path, encoding="utf-8") as f:
        ref = f.read()

    def backend(src):
        return src[src.index("class AlphaAN_Backend:"):src.index("class AlphaFatalStatusError")]
    assert backend(text) == backend(ref)
    assert "install_terminal_log(self)" in text.split("class StepFreqScanCCRGUI", 1)[1]


def test_gui_source_rules():
    st.check_gui_source(REL)


def _ncic_fixture(mod):
    class _VisaErr(Exception):
        def __init__(self, code):
            super().__init__(f"VISA error {code}")
            self.error_code = code

    ifc_calls = []

    class _Dev:
        def __init__(self, addr):
            self.addr = addr
            self.timeout = 0

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def query(self, cmd):
            raise _VisaErr(mod.VI_ERROR_NCIC)

        def send_ifc(self):
            ifc_calls.append(self.addr)

        def close(self):
            pass

    class _RM:
        def __init__(self):
            self.opened = []

        def open_resource(self, addr):
            self.opened.append(addr)
            if "INTFC" in addr:
                ifc_calls.append(f"OPEN:{addr}")
            return _Dev(addr)

    return _RM(), ifc_calls


def test_reconnect_and_connect_on_ncic_never_assert_ifc():
    import contextlib
    import io

    rm, ifc_calls = _ncic_fixture(MOD)
    adapter = MOD.AlphaDielectric()
    adapter.params = {'lcr_visa': "GPIB0::10::INSTR"}
    adapter.backend.rm = rm
    adapter.backend.instrument = None

    sic_calls = []
    orig_sic = adapter.backend.send_interface_clear

    def _spy_sic(*args, **kwargs):
        sic_calls.append((args, kwargs))
        return orig_sic(*args, **kwargs)

    adapter.backend.send_interface_clear = _spy_sic

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        try:
            adapter.reconnect()
        except ConnectionError as exc:
            assert "suppressed" in str(exc).lower()
            assert "LS350/LS340" in str(exc)
        else:
            raise AssertionError("Expected ConnectionError on VI_ERROR_NCIC during reconnect()")
    assert sic_calls == []
    assert ifc_calls == []
    assert "suppressed" in buf.getvalue().lower()
    assert "LS350/LS340" in buf.getvalue()

    # Default connect() and send_interface_clear() must also suppress IFC.
    buf2 = io.StringIO()
    with contextlib.redirect_stdout(buf2):
        try:
            adapter.backend.connect("GPIB0::10::INSTR")
        except ConnectionError:
            pass
        else:
            raise AssertionError("Expected ConnectionError on default connect() with VI_ERROR_NCIC")
    assert sic_calls == []
    assert ifc_calls == []

    try:
        orig_sic(0)
    except ConnectionError as exc:
        assert "suppressed" in str(exc).lower()
    else:
        raise AssertionError("Expected ConnectionError on send_interface_clear() without allow_ifc=True")
    assert ifc_calls == []

    # Default identify() must also suppress IFC on VI_ERROR_NCIC.
    out = MOD.AlphaDielectric.identify(rm, ["GPIB0::10::INSTR"])
    assert "IFC suppressed" in out["GPIB0::10::INSTR"]
    assert ifc_calls == []


# ---- safety and data-quality audit, 22 Dec 2026

def test_window_close_waits_for_the_worker():
    safety.check_window_close(MOD, safety.STEP)


def test_ls350_range_off_ends_the_run():
    safety.check_range_off_ends_run(MOD, safety.STEP)


def test_single_zero_range_reply_is_not_a_trip():
    safety.check_single_zero_range_reply_is_not_a_trip(MOD, safety.STEP)


def test_partial_ls350_failure_and_cutoff():
    safety.check_partial_read_failure(MOD, safety.STEP)


def test_long_delay_watches_stop_and_cutoff():
    safety.check_delay_watches_stop_and_cutoff(MOD, safety.STEP)


def test_zone_gain_after_auto_upshift():
    safety.check_zone_gain_after_upshift(MOD, safety.STEP)


def test_handover_while_paused_keeps_setpoint():
    safety.check_step_handover_while_paused(MOD)


def test_always_from_below_never_sends_setp_below_zero():
    safety.check_step_below_zero_guard(MOD)


def test_resume_restores_the_measuring_banner():
    safety.check_step_resume_banner(MOD)


def test_skip_while_paused_clears_the_pause():
    safety.check_step_skip_while_paused(MOD)


def test_invalid_reading_does_not_end_the_pre_ramp():
    safety.check_step_invalid_reading_in_pre_ramp(MOD)


def test_identify_tints_only_the_matching_selection():
    safety.check_identify_tint(MOD, safety.STEP, "NOVOCONTROL,ALPHA-AN,1,1")


def test_heater_state_unknown_is_shown_in_red():
    safety.check_heater_unknown_banner(MOD, safety.STEP)


def test_hardware_tlimit_is_only_read_when_the_box_is_off():
    safety.check_tlimit_read_only(MOD, safety.STEP)



# ---- reconnect to the Alpha-AN with the heaters on (28 Dec 2026)

FREQS = (1000.0, 10000.0, 100000.0)


def _run_real_alpha(on_command=None, before=None, on_wait=None, cutoff=355.0, setpoints=(5.0,)):
    """The real worker, AlphaDielectric and AlphaAN_Backend on the simulated
    Alpha and a virtual clock."""
    clock = sim.SimClock()
    dev = sim.SimAlphaDevice(clock)
    dev.on_command = on_command
    ls350 = st.FollowLS350(t0=4.0)
    ls350.asked = []
    query = ls350.query

    def ask(cmd):
        if cmd.startswith("KRDG?"):
            ls350.asked.append(clock.now)
        return query(cmd)
    ls350.query = ask
    orig_time, orig_init = MOD.time, MOD.AlphaAN_Backend.__init__

    def init(self):
        orig_init(self)
        self.rm = sim.SimAlphaRM(dev)
    MOD.time, MOD.AlphaAN_Backend.__init__ = clock, init
    g = sup.make_gui(MOD, st.GUI_CLASS, ls350, sup.FakeLS340(), MOD.AlphaDielectric)
    g.stop_event = sim.ClockStopEvent(clock, on_wait=on_wait)
    if before is not None:
        before(g, dev, ls350, clock)
    try:
        cfg = st.step_cfg(MOD, FREQS, setpoints, cutoff=cutoff)
        msgs = sup.run_worker(g, cfg)
    finally:
        g._restore()
        MOD.time, MOD.AlphaAN_Backend.__init__ = orig_time, orig_init
    assert any(w == "RANGE 1,0" for w in ls350.writes[-8:]) and any(w == "RANGE 2,0" for w in ls350.writes[-8:])
    assert dev.ifc_calls == []
    return msgs, cfg, ls350, dev, clock, g


def _good_points(dev, setpoints=1):
    """Every frequency once per setpoint, each with the Start settings."""
    assert [f for f, _s in dev.points] == list(FREQS) * setpoints, dev.points
    assert all(s == sim.START_SETTINGS for _f, s in dev.points), dev.points


def test_normal_sweep_commands_are_unchanged():
    _msgs, _cfg, _ls, dev, _clock, g = _run_real_alpha()
    setup = ['*IDN?', 'INTTYP?', '*RST', '*IDN?', 'MODE=IMP', 'INTTYP?', 'ZREFMODE=-3', 'ZLLCOR=1', 'ZSLCAL=1',
             'FRS=2', 'DRS=0 0', 'ACV=1', 'MTM=0.5']
    points = [c for f in FREQS for c in (f"GFR={f:.6e}", 'MST', 'ZRE?', 'ACV?')]
    points.insert(1, 'ACV?')                                    # once before the first MST
    assert [c for _sid, c in dev.log] == setup + points + ['ACV=0', 'ACV=0', 'ZCONSPL=0', '*RST']
    _good_points(dev)
    assert not g._analyzer_problems


def test_missed_points_are_measured_again_with_the_start_settings():
    for mode in ("IMP", "NONE"):                                # restart during a point
        _m, _c, _l, dev, _k, g = _run_real_alpha(
            sim.nth("MST", 2, lambda sess: sess.dev.power_cycle(mode)),
            before=lambda _g, d, _ls, _c: sim.restart_loses_the_point(d), setpoints=(5.0, 6.0))
        _good_points(dev, setpoints=2)
        assert dev.opens == 2 and not g._analyzer_problems
    _m, _c, _l, dev, _k, _g = _run_real_alpha(sim.nth("ZRE?", 2, lambda sess: setattr(sess, "broken", True)))
    _good_points(dev)


def test_reconnect_that_fails_part_way_gives_no_point_with_reset_settings():
    for word in ("MODE=IMP", "ZREFMODE", "FRS", "ACV=1", "MTM"):
        def glitch(_sess):
            raise OSError("one glitch in the set-up")
        lost = sim.nth("ZRE?", 2, lambda sess: setattr(sess, "broken", True))
        setup = sim.nth(word, 2, glitch)

        def on_cmd(sess, cmd):
            lost(sess, cmd)
            setup(sess, cmd)
        msgs, _c, _l, dev, _k, g = _run_real_alpha(on_cmd)
        assert dev.opens == 3, word
        assert sum("Hz again" in p for p in sup.logs(msgs)) == 1, sup.logs(msgs)      # only when it is back
        _good_points(dev)
        assert not g._analyzer_problems, word


def test_dead_alpha_leaves_no_long_time_without_a_cutoff_check():
    """197 s before; now 60 s for the command that finds it dead, then 20 s.
    (After MST it is the time limit of the point, 120 s or more, as before.)"""
    for word, n in (("ZRE?", 2), ("INTTYP?", 3), ("*RST", 2), ("ACV=1", 2)):
        died, gui, clock_ref = [], [], []
        lost = sim.nth("ZRE?", 2, lambda sess: setattr(sess, "broken", True) if word != "ZRE?" else None)

        def die(sess):
            died.append(sess.dev.clock.now)
            sess.dev.dead = True
            sess._check_alive(word)
        dead = sim.nth(word, n, die)

        def on_cmd(sess, cmd):
            lost(sess, cmd)
            dead(sess, cmd)

        def on_wait(_dt):
            if died and clock_ref[0].now - died[0] > 200.0:
                gui[0].stop_event.set()
        msgs, cfg, ls350, _dev, clock, g = _run_real_alpha(
            on_cmd, on_wait=on_wait, before=lambda g, _d, _l, c: (gui.append(g), clock_ref.append(c)))
        assert died, word
        after = [t for t in ls350.asked if t > died[0]]
        gaps = [b - a for a, b in zip([died[0]] + after, after)]
        assert gaps[0] <= 61.0 and max(gaps[1:]) <= 20.0, (word, gaps[:12])
        assert g._analyzer_problems, "no alarm for a generator that is not confirmed off"
        assert st.load_meta(cfg)["end_status"] == "stopped by user", sup.logs(msgs)


def test_cutoff_and_stop_act_during_a_reconnect():
    def dead_alpha(sess):
        sess.dev.dead = True
        sess._check_alive("ZRE?")
    hot = []

    def before(_g, dev, ls350, _clock):
        query = ls350.query
        ls350.query = lambda cmd: ("200.0" if dev.dead and dev.opens >= 2 and cmd.startswith("KRDG?")
                                   and not hot.append(1) else query(cmd))
    msgs, cfg, _ls, _dev, _clock, _g = _run_real_alpha(sim.nth("ZRE?", 2, dead_alpha), before=before, cutoff=50.0)
    assert hot and st.load_meta(cfg)["end_status"].startswith("safety cutoff"), sup.logs(msgs)
    # out of the reconnect itself, not after it has failed
    assert not any("reconnect failed" in p for p in sup.logs(msgs)), sup.logs(msgs)

    gui, stopped = [], []

    def on_wait(dt):
        if gui[0]._dev.opens >= 2 and gui[0]._dev.dead and not stopped:
            stopped.append(gui[0]._clock.now)
            gui[0].stop_event.set()

    def keep(g, dev, _ls, clock):
        g._dev, g._clock = dev, clock
        gui.append(g)
    _m, cfg, ls350, _dev, clock, _g = _run_real_alpha(sim.nth("ZRE?", 2, dead_alpha), before=keep, on_wait=on_wait)
    assert stopped and clock.now - stopped[0] <= 15.0, (stopped, clock.now)
    assert st.load_meta(cfg)["end_status"] == "stopped by user"
    assert not [t for t in ls350.asked if t > stopped[0] + 0.01]


if __name__ == "__main__":
    sys.exit(sup.run_tests(dict(globals())))
