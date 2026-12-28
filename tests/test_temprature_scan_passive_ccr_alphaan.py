"""
Tests for pica/novocontrol/Temprature_Scan_Passive_CCR_AlphaAN_GUI.py
(Issue #53 F): Alpha-AN dielectric T-scan during a passive CCR cooldown,
LS350 read only, LS340 A/B side log. Fake instruments; no Tk window.

Runs under pytest or as plain python:
    python tests/test_temprature_scan_passive_ccr_alphaan.py
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ccr_dielectric_safety_test_support as safety  # noqa: E402
import ccr_dielectric_test_support as S  # noqa: E402
import alpha_sim_test_support as sim  # noqa: E402

REL = "pica/novocontrol/Temprature_Scan_Passive_CCR_AlphaAN_GUI.py"
M = S.load(REL)
FREQS = (1000.0, 100000.0)


def _run(script=None, guard=None):
    ls350 = S.FakeLS350(t0=300.0, goal=290.0, step=0.25)
    ls340 = S.FakeLS340()
    fake = S.fake_adapter_class(M, script)
    g = S.make_gui(M, "DielectricCCRSensingGUI", ls350, ls340, fake)
    old_backoff = M.RECONNECT_BACKOFF_S
    M.RECONNECT_BACKOFF_S = (0,)
    try:
        msgs = S.run_worker(g, S.cooling_cfg(M, FREQS, stop_temp=295.0, guard=guard))
    finally:
        M.RECONNECT_BACKOFF_S = old_backoff
        g._restore()
    return msgs, ls350, ls340, fake


def test_cooldown_runs_and_never_enables_a_heater():
    msgs, ls350, ls340, fake = _run()
    assert not [p for k, p in msgs if k == "error"], S.logs(msgs)
    assert any("Reached stop temperature" in p for p in S.logs(msgs))
    assert ls350.heater_enabling_writes() == []
    assert all("*RST" not in c for c in ls350.writes + ls340.writes)


def test_comm_error_is_retried_but_status_6_is_not():
    msgs, _, _, fake = _run(script=[RuntimeError("VI_ERROR_TMO")])
    assert fake.CALLS["reconnect"] == 1
    assert not [p for k, p in msgs if k == "error"]

    msgs, _, _, fake = _run(script=[None, 6])
    assert fake.CALLS["reconnect"] == 0
    errors = [p for k, p in msgs if k == "error"]
    assert errors and "status 6" in errors[0]


def test_warn_guard_reports_a_heater_left_on():
    ls350 = S.FakeLS350(t0=300.0, goal=290.0, step=0.25)
    ls350.state["RANGE? 2"] = "2"
    fake = S.fake_adapter_class(M)
    g = S.make_gui(M, "DielectricCCRSensingGUI", ls350, S.FakeLS340(), fake)
    try:
        msgs = S.run_worker(g, S.cooling_cfg(M, FREQS, guard=M.GUARD_MODES[1]))
    finally:
        g._restore()
    assert any("WARN LS350 Out2 ON (R2)" in p for p in S.logs(msgs))
    assert [c for c in ls350.writes if c.startswith("RANGE")] == []


# Issue #53 K: address auto-selection, hand-picked addresses kept
def test_identify_picks_by_idn_and_keeps_user_choice():
    alpha = f"GPIB0::{M.DEFAULT_ALPHA_PAD}::INSTR"
    bus = {"GPIB0::5::INSTR": "LSCI,MODEL350,LSA1,1.0",
           "GPIB0::7::INSTR": "LSCI,MODEL340,340A,1.0",
           alpha: "NOVOCONTROL ALPHA-AN 1.0"}
    g = S.visa_gui(M, "DielectricCCRSensingGUI")
    S.run_identify(M, g, bus)
    assert g._selected_addr(g.lcr_cb) == alpha
    assert g._selected_addr(g.ls350_cb) == "GPIB0::5::INSTR"
    assert g._selected_addr(g.ls340_cb) == "GPIB0::7::INSTR"
    S.user_picks(g, g.lcr_cb, next(v for v in g.lcr_cb['values'] if v.startswith("GPIB0::7::")))
    S.run_scan(M, g, bus)
    assert g.lcr_cb.get() == "GPIB0::7::INSTR"         # user's pick survives the relabel
    # The LS350 was auto-picked (not by hand) under its Identify label; the
    # plain Scan has no such label and nothing at the LS350 hint address, so
    # the stale text is cleared instead of being passed on as an address.
    assert g.ls350_cb.get() == ""


def test_scan_clears_a_stale_address_and_keeps_a_present_hand_pick():
    S.check_stale_address_cleared(M, "DielectricCCRSensingGUI",
                                  f"GPIB0::{M.DEFAULT_ALPHA_PAD}::INSTR", "NOVOCONTROL ALPHA-AN 1.0")


def test_passive_mode_choice_reaches_the_run_log_header():
    assert M.PASSIVE_MODES == ("Cooling", "Natural warming")
    for mode in M.PASSIVE_MODES:
        cfg = S.run_passive_mode(M, mode)
        lines = S.read_lines(cfg['filepath'])
        assert lines[0].startswith("# Sample:")
        assert lines[1] == f"# Passive mode: {mode}"


def test_stop_rule_follows_the_passive_mode():
    S.check_stop_direction(M)


def test_run_log_diagnostics_and_metadata():
    cfg = S.cooling_cfg(M, FREQS, stop_temp=295.0)
    fake = S.fake_adapter_class(M)
    g = S.make_gui(M, "DielectricCCRSensingGUI",
                   S.FakeLS350(t0=300.0, goal=290.0, step=0.25), S.FakeLS340(), fake)
    try:
        msgs = S.run_worker(g, cfg)
    finally:
        g._restore()
    assert not [p for k, p in msgs if k == "error"], S.logs(msgs)
    S.check_ccr_files(M, REL, "DielectricCCRSensingGUI", cfg, "Alpha-AN", passive_mode="Cooling")


def test_ls340_dropout_writes_nan_rows_and_recovers():
    cfg = S.cooling_cfg(M, FREQS, stop_temp=295.0)
    msgs, ls340 = S.run_dropout(M, "DielectricCCRSensingGUI",
                                S.FakeLS350(t0=300.0, goal=290.0, step=0.25), cfg,
                                backoff_attr="RECONNECT_BACKOFF_S")
    S.check_dropout(M, cfg, msgs, ls340)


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

    rm, ifc_calls = _ncic_fixture(M)
    adapter = M.AlphaDielectric()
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
    out = M.AlphaDielectric.identify(rm, ["GPIB0::10::INSTR"])
    assert "IFC suppressed" in out["GPIB0::10::INSTR"]
    assert ifc_calls == []


# ---- safety and data-quality audit, 22 Dec 2026

def test_window_close_waits_for_the_worker():
    safety.check_window_close(M, safety.PASSIVE)


def test_invalid_ls350_reading_is_nan_in_data_files():
    safety.check_invalid_reading_is_nan(M, safety.PASSIVE)


def test_point_kept_when_ls350_read_after_it_fails():
    safety.check_post_read_miss_keeps_point(M, safety.PASSIVE)


def test_identify_tints_only_the_matching_selection():
    safety.check_identify_tint(M, safety.PASSIVE, "NOVOCONTROL,ALPHA-AN,1,1")



def _run_real_alpha(on_command, stop_when=None):
    """The real worker and adapter on the simulated Alpha and a virtual clock."""
    clock = sim.SimClock()
    dev = sim.SimAlphaDevice(clock)
    dev.on_command = on_command
    orig_time, orig_init = M.time, M.AlphaAN_Backend.__init__

    def init(self):
        orig_init(self)
        self.rm = sim.SimAlphaRM(dev)
    M.time, M.AlphaAN_Backend.__init__ = clock, init
    g = S.make_gui(M, "DielectricCCRSensingGUI", S.FakeLS350(t0=300.0, goal=290.0, step=0.5), S.FakeLS340(),
                   M.AlphaDielectric)
    stopped = []

    def on_wait(_dt):
        if stop_when is not None and not stopped and stop_when(dev):
            stopped.append(clock.now)
            g.stop_event.set()
    g.stop_event = sim.ClockStopEvent(clock, on_wait=on_wait)
    try:
        cfg = S.cooling_cfg(M, FREQS, stop_temp=295.0)
        msgs = S.run_worker(g, cfg)
    finally:
        g._restore()
        M.time, M.AlphaAN_Backend.__init__ = orig_time, orig_init
    assert dev.ifc_calls == [] and dev.points
    assert all(s == sim.START_SETTINGS for _f, s in dev.points), dev.points
    return msgs, cfg, dev, clock, stopped, g


def test_lost_link_is_back_with_the_start_settings():
    _msgs, _cfg, dev, _clock, _stopped, g = _run_real_alpha(
        sim.nth("ZRE?", 2, lambda sess: setattr(sess, "broken", True)))
    assert dev.opens == 2 and len(dev.points) > 2 and not g._analyzer_problems


def test_stop_during_a_reconnect_to_a_dead_alpha():
    def die(sess):
        sess.dev.dead = True
        sess._check_alive("ZRE?")
    msgs, cfg, _dev, clock, stopped, g = _run_real_alpha(
        sim.nth("ZRE?", 2, die), stop_when=lambda dev: dev.dead and dev.opens >= 2)
    assert stopped and clock.now - stopped[0] <= 15.0, (stopped, clock.now)
    assert not [p for k, p in msgs if k == "error"], S.logs(msgs)
    assert safety.meta_of(M, cfg)["end_status"] == "stopped by user"
    assert g._analyzer_problems, "no alarm for a generator that is not confirmed off"
    assert not any("while connecting" in p for p in S.logs(msgs)), S.logs(msgs)


if __name__ == "__main__":
    sys.exit(S.run_tests(dict(globals())))
