"""
Tests for pica/keysight/Temprature_Scan_Passive_CCR_E4980A_GUI.py (Issue #53 F):
E4980A dielectric T-scan during a passive CCR cooldown, LS350 read only,
LS340 A/B side log. The worker runs against fake instruments; no Tk window.

Runs under pytest or as plain python:
    python tests/test_temprature_scan_passive_ccr_e4980a.py
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ccr_dielectric_safety_test_support as safety  # noqa: E402
import ccr_dielectric_test_support as S  # noqa: E402

REL = "pica/keysight/Temprature_Scan_Passive_CCR_E4980A_GUI.py"
M = S.load(REL)
FREQS = (1000.0, 100000.0)


def _run(script=None, guard=None, stop_temp=295.0):
    ls350 = S.FakeLS350(t0=300.0, goal=290.0, step=0.25)
    ls350.state["RANGE? 1"] = "3"                      # left ON by someone
    ls340 = S.FakeLS340()
    fake = S.fake_adapter_class(M, script)
    g = S.make_gui(M, "DielectricCCRSensingGUI", ls350, ls340, fake)
    old_backoff = M.RECONNECT_BACKOFF_S
    M.RECONNECT_BACKOFF_S = (0,)
    try:
        cfg = S.cooling_cfg(M, FREQS, stop_temp=stop_temp, guard=guard)
        msgs = S.run_worker(g, cfg)
    finally:
        M.RECONNECT_BACKOFF_S = old_backoff
        g._restore()
    return msgs, cfg, ls350, ls340, fake


def test_cooldown_runs_to_stop_temperature():
    msgs, cfg, ls350, ls340, fake = _run()
    text = "\n".join(S.logs(msgs))
    assert not [p for k, p in msgs if k == "error"], text
    assert "Reached stop temperature" in text
    pts = [p for k, p in msgs if k == "point"]
    assert pts and pts[-1]['temp'] <= 295.5
    assert fake.CALLS["close"] == 1


def test_enforce_guard_only_ever_turns_heaters_off():
    msgs, cfg, ls350, ls340, _ = _run()
    assert ls350.heater_enabling_writes() == []
    assert "RANGE 1,0" in ls350.writes and "RANGE 2,0" in ls350.writes
    assert any("forced OFF (was R3)" in p for p in S.logs(msgs))
    assert all("*RST" not in c for c in ls350.writes + ls340.writes)


def test_off_guard_is_strictly_read_only():
    msgs, cfg, ls350, ls340, _ = _run(guard=M.GUARD_MODES[2])
    assert [c for c in ls350.writes if c != "*CLS"] == []
    assert [c for c in ls340.writes if c != "*CLS"] == []


def test_comm_error_reconnects_and_keeps_measuring():
    msgs, cfg, ls350, ls340, fake = _run(script=[None, RuntimeError("VI_ERROR_TMO")])
    assert fake.CALLS["reconnect"] == 1
    text = "\n".join(S.logs(msgs))
    assert "communications recovered" in text
    assert not [p for k, p in msgs if k == "error"]
    assert len([p for k, p in msgs if k == "point"]) > 3


def test_files_and_run_log():
    msgs, cfg, *_ = _run()
    for f in FREQS:
        lines = S.read_lines(os.path.join(cfg['out_dir'], f"{cfg['base']}-{M.freq_tag(f)}Hz.txt"))
        assert lines[0] == M.DATA_HEADER and len(lines) > 1
        assert all(len(r.split("\t")) == 19 for r in lines[1:])
    lines = S.read_lines(cfg['filepath'])
    assert lines[1] == "# Passive mode: Cooling"
    h, rows, data = S.run_log_table(cfg)
    assert h == 5
    assert "dT_dt_K_min" in rows[h] and "Setpoint_K" not in rows[h]
    S.check_ccr_files(M, REL, "DielectricCCRSensingGUI", cfg, "E4980A", passive_mode="Cooling")


# Issue #53 K: Scan VISA must auto-select the E4980A (no fixed lab address)
BUS = {
    "GPIB0::5::INSTR": "LSCI,MODEL350,LSA1,1.0",
    "GPIB0::7::INSTR": "LSCI,MODEL340,340A,1.0",
    "GPIB0::17::INSTR": "Keysight Technologies,E4980A,MY1,A.02",
}


def test_scan_visa_auto_selects_e4980a_ls350_and_ls340_by_idn():
    g = S.visa_gui(M, "DielectricCCRSensingGUI")
    S.run_scan(M, g, BUS)
    assert g._selected_addr(g.lcr_cb) == "GPIB0::17::INSTR"
    assert g._selected_addr(g.ls350_cb) == "GPIB0::5::INSTR"
    assert g._selected_addr(g.ls340_cb) == "GPIB0::7::INSTR"


def test_scan_visa_keeps_an_address_the_user_picked():
    g = S.visa_gui(M, "DielectricCCRSensingGUI")
    S.run_scan(M, g, BUS)
    lbl = next(v for v in g.ls340_cb['values'] if v.startswith("GPIB0::5::"))
    S.user_picks(g, g.ls340_cb, lbl)                   # odd, but the user's call
    S.run_scan(M, g, BUS)
    assert g._selected_addr(g.ls340_cb) == "GPIB0::5::INSTR"
    assert g._selected_addr(g.lcr_cb) == "GPIB0::17::INSTR"


def test_scan_clears_a_stale_address_and_keeps_a_present_hand_pick():
    S.check_stale_address_cleared(M, "DielectricCCRSensingGUI",
                                  "GPIB0::17::INSTR", "Keysight Technologies,E4980A,MY1,A.02")


def test_passive_mode_choice_reaches_the_run_log_header():
    assert M.PASSIVE_MODES == ("Cooling", "Natural warming")
    for mode in M.PASSIVE_MODES:
        cfg = S.run_passive_mode(M, mode)
        lines = S.read_lines(cfg['filepath'])
        assert lines[0].startswith("# Sample:")
        assert lines[1] == f"# Passive mode: {mode}"


def test_stop_rule_follows_the_passive_mode():
    S.check_stop_direction(M)


def test_ls340_dropout_writes_nan_rows_and_recovers():
    cfg = S.cooling_cfg(M, FREQS, stop_temp=295.0)
    msgs, ls340 = S.run_dropout(M, "DielectricCCRSensingGUI",
                                S.FakeLS350(t0=300.0, goal=290.0, step=0.25), cfg,
                                backoff_attr="RECONNECT_BACKOFF_S")
    S.check_dropout(M, cfg, msgs, ls340)


# ---- safety and data-quality audit, 22 Dec 2026

def test_window_close_waits_for_the_worker():
    safety.check_window_close(M, safety.PASSIVE)


def test_invalid_ls350_reading_is_nan_in_data_files():
    safety.check_invalid_reading_is_nan(M, safety.PASSIVE)


def test_point_kept_when_ls350_read_after_it_fails():
    safety.check_post_read_miss_keeps_point(M, safety.PASSIVE)


def test_identify_tints_only_the_matching_selection():
    safety.check_identify_tint(M, safety.PASSIVE, safety.E4980A_IDN)


def test_backend_init_display_page_and_option_001():
    safety.check_backend_init(M)


def test_backend_warns_about_stored_corrections():
    safety.check_backend_correction_warnings(M)


def test_backend_close_always_turns_bias_off():
    safety.check_backend_close_isolated(M)


def test_backend_delay_and_reconnect_obey_stop():
    safety.check_backend_stop_aware(M)


def test_status_codes_text_and_masking():
    safety.check_status_codes(M, safety.PASSIVE)


if __name__ == "__main__":
    sys.exit(S.run_tests(dict(globals())))
