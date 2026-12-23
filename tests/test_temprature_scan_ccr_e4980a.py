"""
Tests for pica/keysight/Temprature_Scan_CCR_E4980A_GUI.py (Issue #53 E & F):
E4980A dielectric T-scan on a CCR warming ramp, LS350 dual heater, LS340
A/B side log. The worker runs against fake instruments; no Tk window.

Runs under pytest or as plain python:
    python tests/test_temprature_scan_ccr_e4980a.py
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ccr_dielectric_safety_test_support as safety  # noqa: E402
import ccr_dielectric_test_support as S  # noqa: E402

REL = "pica/keysight/Temprature_Scan_CCR_E4980A_GUI.py"
M = S.load(REL)
FREQS = (1000.0, 10000.0, 100000.0)


def _run(script=None, **cfg_over):
    ls350 = S.FakeLS350(t0=4.0, goal=12.0, step=0.25)
    ls340 = S.FakeLS340()
    fake = S.fake_adapter_class(M, script)
    g = S.make_gui(M, "DielectricCCRHeatingGUI", ls350, ls340, fake)
    try:
        cfg = S.heating_cfg(M, FREQS, target=12.0, **cfg_over)
        msgs = S.run_worker(g, cfg)
    finally:
        g._restore()
    return msgs, cfg, ls350, ls340, fake


def test_full_heating_run_writes_files_and_ends_heaters_off():
    msgs, cfg, ls350, ls340, fake = _run()
    text = "\n".join(S.logs(msgs))
    assert not [p for k, p in msgs if k == "error"], text
    assert "Run complete after sweep" in text
    assert msgs[-1] == ("done", None)
    # every sweep measured the whole list, low to high
    measured = fake.CALLS["measured"]
    assert len(measured) % len(FREQS) == 0 and measured[:3] == list(FREQS)
    # heaters were turned on by the ramp and off at the end (RANGE n,0 last)
    assert any(c.startswith("RAMP ") and ",1," in c for c in ls350.writes)
    tail = ls350.writes[-6:]
    assert "RANGE 1,0" in tail and "RANGE 2,0" in tail
    assert all("*RST" not in c for c in ls350.writes + ls340.writes)
    assert fake.CALLS["close"] == 1


def test_per_frequency_files_keep_the_19_column_layout():
    msgs, cfg, *_ = _run()
    for f in FREQS:
        path = os.path.join(cfg['out_dir'], f"{cfg['base']}-{M.freq_tag(f)}Hz.txt")
        lines = S.read_lines(path)
        assert lines[0] == M.DATA_HEADER
        assert len(lines) > 1
        for row in lines[1:]:
            vals = row.split("\t")
            assert len(vals) == 19
            assert 4.0 <= float(vals[0]) <= 12.0          # LS350 T, mean of the bracket
            assert 0 < float(vals[5]) < 1e-10              # Cp column (parallel C, F)


def test_run_log_diagnostics_and_metadata():
    msgs, cfg, *_ = _run()
    h, rows, data = S.run_log_table(cfg)
    assert h == 4
    header = rows[h]
    assert header[:4] == ["Timestamp", "Elapsed_s", "Sweep", "Freq_Hz"]
    assert "Heater1_pct" in header and "Zone" in header
    assert {r[3] for r in data} == {M.freq_tag(f) for f in FREQS}
    j = S.check_ccr_files(M, REL, "DielectricCCRHeatingGUI", cfg, "E4980A")
    assert j["end_status"] == "finished" and j["parameters"]["rate_applied"] == 1.0


def test_a_silent_meter_does_not_end_the_run():
    msgs, cfg, ls350, _, fake = _run(script=[None, RuntimeError("bus"), RuntimeError("bus"),
                                             RuntimeError("bus")])
    assert not [p for k, p in msgs if k == "error"], msgs
    assert any(k == "log" and "the ramp and T go on" in p for k, p in msgs)
    _h, _rows, data = S.run_log_table(cfg)
    assert len([r for r in data if "NaN" in r]) == 3 and len(data) > 6      # T kept, then real points
    assert "RANGE 1,0" in ls350.writes[-6:] and "RANGE 2,0" in ls350.writes[-6:]


def test_stop_before_start_never_heats():
    ls350 = S.FakeLS350(t0=4.0, goal=12.0, step=0.25)
    fake = S.fake_adapter_class(M)
    g = S.make_gui(M, "DielectricCCRHeatingGUI", ls350, S.FakeLS340(), fake)
    try:
        g.stop_event.set()
        msgs = S.run_worker(g, S.heating_cfg(M, FREQS))
    finally:
        g._restore()
    assert any("never turned on" in p for p in S.logs(msgs))
    assert not any(c.startswith("RAMP ") and ",1," in c for c in ls350.writes)
    assert not [c for c in ls350.writes if c.startswith("RANGE ") and not c.endswith(",0")]


def test_missing_ls340_does_not_stop_the_run():
    ls350 = S.FakeLS350(t0=4.0, goal=12.0, step=0.25)
    fake = S.fake_adapter_class(M)
    g = S.make_gui(M, "DielectricCCRHeatingGUI", ls350, S.FakeLS340(), fake)
    try:
        cfg = S.heating_cfg(M, FREQS, ls340_visa="GPIB0::30::INSTR")
        msgs = S.run_worker(g, cfg)
    finally:
        g._restore()
    assert not [p for k, p in msgs if k == "error"]
    assert any("LS340 not answering" in p for p in S.logs(msgs))
    h, rows, data = S.run_log_table(cfg)
    assert "not answering at start" in rows[h - 2][0]
    assert data and all(r[-3:] == ["NaN", "NaN", "1"] for r in data)


def test_frequency_list_parsing_and_limits():
    assert M.parse_frequency_list("2000, 1000,1000,\n500") == [500.0, 1000.0, 2000.0]
    for bad in ("", "10", "3e6", "abc"):
        try:
            M.parse_frequency_list(bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"accepted {bad!r}")


def test_identify_skips_serial_ports_and_uses_newline_framing():
    opened = []

    class Inst:
        def __init__(self, addr):
            self.addr = addr

        def query(self, cmd):
            assert self.write_termination == "\n"
            return "Keysight Technologies,E4980A,MY1,A.02"

        def close(self):
            pass

    class RM:
        def open_resource(self, addr):
            opened.append(addr)
            return Inst(addr)

    out = M.E4980ADielectric.identify(RM(), ["ASRL1::INSTR", "GPIB0::17::INSTR"])
    assert opened == ["GPIB0::17::INSTR"]
    assert M.E4980ADielectric.is_mine(out["GPIB0::17::INSTR"])


# Issue #53 K: Scan VISA must auto-select the E4980A (no fixed lab address)
BUS = {
    "ASRL1::INSTR": "never probed",
    "GPIB0::5::INSTR": "LSCI,MODEL350,LSA1,1.0",
    "GPIB0::7::INSTR": "LSCI,MODEL340,340A,1.0",
    "GPIB0::22::INSTR": "Keysight Technologies,34401A,MY2,1.0",
    "GPIB0::17::INSTR": "Keysight Technologies,E4980A,MY1,A.02",
}


def test_scan_visa_auto_selects_e4980a_ls350_and_ls340_by_idn():
    g = S.visa_gui(M, "DielectricCCRHeatingGUI")
    S.run_scan(M, g, BUS)
    assert g._selected_addr(g.lcr_cb) == "GPIB0::17::INSTR"
    assert g._selected_addr(g.ls350_cb) == "GPIB0::5::INSTR"
    assert g._selected_addr(g.ls340_cb) == "GPIB0::7::INSTR"
    assert "E4980A" in g.lcr_cb.get()                 # 'address  [IDN]' label
    assert all("ASRL" not in v for v in g.lcr_cb['values'])
    assert "E4980A=OK" in g.lbl_conn.text and "LS340=OK" in g.lbl_conn.text


def test_scan_visa_keeps_an_address_the_user_picked():
    g = S.visa_gui(M, "DielectricCCRHeatingGUI")
    S.run_scan(M, g, BUS)
    lbl22 = next(v for v in g.lcr_cb['values'] if v.startswith("GPIB0::22::"))
    S.user_picks(g, g.lcr_cb, lbl22)
    S.run_scan(M, g, BUS)                              # second scan
    assert g._selected_addr(g.lcr_cb) == "GPIB0::22::INSTR"
    assert g._selected_addr(g.ls350_cb) == "GPIB0::5::INSTR"
    S.run_identify(M, g, BUS)                          # Identify button too
    assert g._selected_addr(g.lcr_cb) == "GPIB0::22::INSTR"


def test_scan_visa_replaces_a_user_pick_that_left_the_bus():
    g = S.visa_gui(M, "DielectricCCRHeatingGUI")
    S.user_picks(g, g.lcr_cb, "GPIB0::30::INSTR")
    S.run_scan(M, g, BUS)
    assert g._selected_addr(g.lcr_cb) == "GPIB0::17::INSTR"
    assert g.lcr_cb not in g._user_picked


def test_scan_clears_a_stale_address_and_keeps_a_present_hand_pick():
    S.check_stale_address_cleared(M, "DielectricCCRHeatingGUI",
                                  "GPIB0::17::INSTR", "Keysight Technologies,E4980A,MY1,A.02")



def test_ls340_dropout_writes_nan_rows_and_recovers():
    cfg = S.heating_cfg(M, FREQS, target=12.0)
    msgs, ls340 = S.run_dropout(M, "DielectricCCRHeatingGUI",
                                S.FakeLS350(t0=4.0, goal=12.0, step=0.25), cfg)
    S.check_dropout(M, cfg, msgs, ls340)


# ---- safety and data-quality audit, 22 Dec 2026

def test_window_close_waits_for_the_worker():
    safety.check_window_close(M, safety.HEATING)


def test_ls350_range_off_ends_the_run():
    safety.check_range_off_ends_run(M, safety.HEATING)


def test_single_zero_range_reply_is_not_a_trip():
    safety.check_single_zero_range_reply_is_not_a_trip(M, safety.HEATING)


def test_partial_ls350_failure_and_cutoff():
    safety.check_partial_read_failure(M, safety.HEATING)


def test_cutoff_reason_in_metadata():
    safety.check_cutoff_reason_in_metadata(M)


def test_invalid_ls350_reading_is_nan_in_data_files():
    safety.check_invalid_reading_is_nan(M, safety.HEATING)


def test_point_kept_when_ls350_read_after_it_fails():
    safety.check_post_read_miss_keeps_point(M, safety.HEATING)


def test_long_delay_watches_stop_and_cutoff():
    safety.check_delay_watches_stop_and_cutoff(M, safety.HEATING)


def test_zone_gain_after_auto_upshift():
    safety.check_zone_gain_after_upshift(M, safety.HEATING)


def test_handover_while_lag_paused_keeps_setpoint():
    safety.check_heating_handover_while_lag_paused(M)


def test_identify_tints_only_the_matching_selection():
    safety.check_identify_tint(M, safety.HEATING, safety.E4980A_IDN)


def test_backend_init_display_page_and_option_001():
    safety.check_backend_init(M)


def test_backend_warns_about_stored_corrections():
    safety.check_backend_correction_warnings(M)


def test_backend_close_always_turns_bias_off():
    safety.check_backend_close_isolated(M)


def test_backend_delay_and_reconnect_obey_stop():
    safety.check_backend_stop_aware(M)


def test_status_codes_text_and_masking():
    safety.check_status_codes(M, safety.HEATING)


def test_heating_miss_clears_bus_then_reconnects():
    safety.check_heating_miss_recovery(M)


def test_heater_state_unknown_is_shown_in_red():
    safety.check_heater_unknown_banner(M, safety.HEATING)


def test_hardware_tlimit_is_only_read_when_the_box_is_off():
    safety.check_tlimit_read_only(M, safety.HEATING)


if __name__ == "__main__":
    sys.exit(S.run_tests(dict(globals())))
