"""
Tests for pica/keysight/Step_Frequency_Scan_CCR_E4980A_GUI.py (Issue #53 T):
CCR step frequency scan, E4980A + LS350 dual heater + LS340.

Fake LS350 / LS340 / E4980A (tests/step_freq_ccr_test_support.py on top of
tests/ccr_dielectric_test_support.py); the worker runs on a thread, no window
is created. Runs under pytest or as plain python.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import step_freq_ccr_test_support as st  # noqa: E402
import ccr_dielectric_safety_test_support as safety  # noqa: E402
import ccr_dielectric_test_support as sup  # noqa: E402

REL = "pica/keysight/Step_Frequency_Scan_CCR_E4980A_GUI.py"
MOD = sup.load(REL)
SWEEP = "_FreqScan.txt"


def test_pure_helpers():
    st.check_pure_helpers(MOD)


def test_window_rule_and_opt_in_heater_rule():
    st.check_window_rule(MOD)


def test_step_config_validation():
    st.check_step_config_validation(MOD)


def test_full_run_two_setpoints_with_handover():
    files, _cfg = st.check_full_run(MOD, (SWEEP,))
    lines = sup.read_lines(files[(1, SWEEP)])
    assert lines[0].startswith("# Sample: FakeSample | T_set = 5.0 K")
    assert lines[1].split("\t")[0] == "Frequency" and lines[1].split("\t")[-1] == "T_set(K)"
    assert len(lines[1].split("\t")) == 20
    rows = [ln.split("\t") for ln in lines[2:]]
    assert len(rows) == 2 and all(len(r) == 20 for r in rows)
    assert float(rows[0][0]) == 1000.0 and float(rows[1][0]) == 10000.0
    assert all(float(r[-1]) == 5.0 for r in rows)
    cp = float(rows[0][5])                                   # Cp column
    assert abs(cp - 1e-11) / 1e-11 < 1e-2      # parallel Cp of the fake series R-X


def test_ls340_dropout_keeps_rows_with_flag():
    st.check_ls340_dropout(MOD)


def test_ls340_dropout_recovers_diagnostics_and_metadata():
    st.check_dropout_recovers(MOD)


def test_skip_first_setpoint():
    st.check_skip_first_setpoint(MOD, SWEEP)


def test_pause_and_resume_pin_the_setpoint():
    st.check_pause_resume_pins_setpoint(MOD)


def test_stop_before_any_heater_write():
    st.check_stop_before_heaters(MOD)


def test_safety_cutoff_turns_heaters_off():
    st.check_safety_cutoff(MOD)


def test_timeout_still_sweeps():
    st.check_timeout_still_sweeps(MOD, SWEEP)


def test_opt_in_heater_rule_reaches_worker():
    st.check_heater_rule_reaches_worker(MOD)


def test_analyzer_miss_is_retried_then_kept():
    cfg = st.step_cfg(MOD, (1000.0, 2000.0), [5.0])
    msgs, _g, fake = st.run_step(MOD, st.FollowLS350(t0=4.8), sup.FakeLS340(), cfg,
                                 script=[RuntimeError("VI_ERROR_TMO"), None, None])
    text = "\n".join(sup.logs(msgs))
    assert "miss 1/3 at 1000 Hz" in text and "retrying 1000 Hz" in text, text
    assert fake.CALLS["reconnect"] == 1
    assert fake.CALLS["measured"] == [1000.0, 1000.0, 2000.0]
    assert st.load_meta(cfg)['points_measured'] == 2


def test_three_analyzer_misses_end_the_run_heaters_off():
    cfg = st.step_cfg(MOD, (1000.0,), [5.0])
    ls350 = st.FollowLS350(t0=4.8)
    msgs, _g, _f = st.run_step(MOD, ls350, sup.FakeLS340(), cfg,
                               script=[RuntimeError("boom")] * 3)
    errs = [p for k, p in msgs if k == "error"]
    assert errs and "failed 3 consecutive points" in errs[0]
    assert set(st.range_writes(ls350)[-2:]) == {"RANGE 1,0", "RANGE 2,0"}
    assert st.load_meta(cfg)['end_status'].startswith("error")


def test_gui_source_rules():
    st.check_gui_source(REL)


def test_overflow_and_opt001_validation():
    import math
    import tempfile
    d = MOD.E4980ADielectric()
    with tempfile.TemporaryDirectory() as tmp:
        d.open_files(tmp, "ovf", [1000.0], {})
        assert d.write_point(1000.0, 300.0, 9.9e37, -100.0, 0, 1000.0) is None
        assert d.write_point(1000.0, 300.0, 100.0, -100.0, 1, 1000.0) is None
        rows = sup.read_lines(d.paths[1000.0])[1:]
        assert len(rows) == 2
        for row in rows:
            vals = [float(v) for v in row.split("\t")[1:]]
            assert all(math.isnan(v) for v in vals)
        d.open_sweep_files(tmp, "sw", 300.0, {"sample_name": "s", "ac_bias": 1, "dc_bias": 0, "aper": "MED"})
        assert d.write_sweep_point(100.0, -100.0, -1, 1000.0, 300.0) is None
        srow = sup.read_lines(d.sweep_paths["pica"])[-1].split("\t")
        assert all(math.isnan(float(v)) for v in srow[1:-1])
    g = object.__new__(MOD.StepFreqScanCCRGUI)
    assert all(math.isnan(v) for v in g._point_values(1000.0, 100.0, -100.0, 1000.0, status=1))
    assert all(math.isnan(v) for v in g._point_values(1000.0, 9.1e37, -100.0, 1000.0, status=0))
    # CCR-10: non-Option-001 DC bias check happens BEFORE *RST, and VDC comment is present
    with open(os.path.join(sup.ROOT, REL), encoding="utf-8") as f:
        src = f.read()
    assert src.index("Without Option 001, DC bias must be 0, 1.5 or 2 V.") < src.index('inst.write("*RST; *CLS")')
    assert "# NOTE: VDC/IDC monitors require Option 001" in src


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
    safety.check_identify_tint(MOD, safety.STEP, safety.E4980A_IDN)


def test_backend_init_display_page_and_option_001():
    safety.check_backend_init(MOD)


def test_backend_warns_about_stored_corrections():
    safety.check_backend_correction_warnings(MOD)


def test_backend_close_always_turns_bias_off():
    safety.check_backend_close_isolated(MOD)


def test_backend_delay_and_reconnect_obey_stop():
    safety.check_backend_stop_aware(MOD)


def test_status_codes_text_and_masking():
    safety.check_status_codes(MOD, safety.STEP)


def test_heater_state_unknown_is_shown_in_red():
    safety.check_heater_unknown_banner(MOD, safety.STEP)


def test_hardware_tlimit_is_only_read_when_the_box_is_off():
    safety.check_tlimit_read_only(MOD, safety.STEP)


if __name__ == "__main__":
    sys.exit(sup.run_tests(dict(globals())))
