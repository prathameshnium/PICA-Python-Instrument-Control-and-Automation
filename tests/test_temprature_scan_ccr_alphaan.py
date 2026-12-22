"""
Tests for pica/novocontrol/Temprature_Scan_CCR_AlphaAN_GUI.py (Issue #53 E & F):
Alpha-AN dielectric T-scan on a CCR warming ramp, LS350 dual heater, LS340
A/B side log. The worker runs against fake instruments; no Tk window.

Runs under pytest or as plain python:
    python tests/test_temprature_scan_ccr_alphaan.py
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ccr_dielectric_safety_test_support as safety  # noqa: E402
import ccr_dielectric_test_support as S  # noqa: E402

REL = "pica/novocontrol/Temprature_Scan_CCR_AlphaAN_GUI.py"
M = S.load(REL)
FREQS = (0.5, 1000.0, 100000.0)


def _run(script=None):
    ls350 = S.FakeLS350(t0=4.0, goal=12.0, step=0.25)
    ls340 = S.FakeLS340()
    fake = S.fake_adapter_class(M, script)
    g = S.make_gui(M, "DielectricCCRHeatingGUI", ls350, ls340, fake)
    try:
        cfg = S.heating_cfg(M, FREQS, target=12.0)
        msgs = S.run_worker(g, cfg)
    finally:
        g._restore()
    return msgs, cfg, ls350, ls340, fake


def test_full_heating_run_and_both_file_formats():
    msgs, cfg, ls350, ls340, fake = _run()
    assert not [p for k, p in msgs if k == "error"], S.logs(msgs)
    assert any("Run complete" in p for p in S.logs(msgs))
    assert "RANGE 1,0" in ls350.writes[-6:] and "RANGE 2,0" in ls350.writes[-6:]
    for f in FREQS:
        tag = M.freq_tag(f)
        dat = S.read_lines(os.path.join(cfg['out_dir'], f"{cfg['base']}-{tag}Hz_pica_format.dat"))
        meta = [ln for ln in dat if ln.startswith("#")]
        assert meta and all(ln.isascii() for ln in meta)
        assert dat[len(meta)] == M.DATA_HEADER
        assert all(len(r.split("\t")) == 19 for r in dat[len(meta) + 1:])
        win_path = os.path.join(cfg['out_dir'], f"{cfg['base']}-{tag}Hz_windeta_format.txt")
        with open(win_path, "rb") as fh:
            raw = fh.read()
        assert b"\r\n" in raw and b"\xb0" in raw               # CRLF, cp1252 deg sign
        rows = raw.decode("cp1252").split("\r\n")
        assert rows[3] == M.WINDETA_TSCAN_HEADER
        data = [r for r in rows[4:] if r]
        assert data and float(data[0].split("\t")[0]) < -260   # deg C at ~4 K


def test_freq_tag_keeps_sub_hz_files_apart():
    assert M.freq_tag(0.5) == "0.5" and M.freq_tag(1000.0) == "1000"


def test_invalid_status_point_is_logged_not_written():
    msgs, cfg, *_ = _run(script=[3])
    assert any("status 3" in p for p in S.logs(msgs))
    dat = S.read_lines(os.path.join(cfg['out_dir'], f"{cfg['base']}-0.5Hz_pica_format.dat"))
    rows = [r for r in dat if not r.startswith("#")][1:]
    run_rows = [r.split(",") for r in S.read_lines(cfg['filepath'])[4:]]
    n_sweeps_at_05 = sum(1 for r in run_rows if r[3] == "0.5")
    assert len(rows) == n_sweeps_at_05 - 1


def test_status_6_ends_the_run_with_heaters_off():
    msgs, cfg, ls350, _, fake = _run(script=[None, 6])
    errors = [p for k, p in msgs if k == "error"]
    assert errors and "status 6" in errors[0]
    assert "RANGE 1,0" in ls350.writes[-6:] and "RANGE 2,0" in ls350.writes[-6:]
    assert fake.CALLS["close"] == 1


def test_identify_uses_eoi_only_framing():
    seen = []

    class Dev:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def query(self, cmd):
            seen.append((self.write_termination, self.read_termination, self.send_end))
            return "ALPHA Analyzer, Novocontrol Technologies,FAKE\x10"

    class RM:
        def open_resource(self, addr):
            return Dev()

    out = M.AlphaDielectric.identify(RM(), ["GPIB0::10::INSTR", "ASRL3::INSTR"])
    assert list(out) == ["GPIB0::10::INSTR"]
    assert seen == [("", "", True)]
    assert M.AlphaDielectric.is_mine(out["GPIB0::10::INSTR"])


def test_alpha_settings_checked_before_any_bus_traffic():
    try:
        M.validate_alpha_parameters([1000.0], 5.0, 0.5, "2")       # 5 Vrms > ZG4 ceiling
    except ValueError:
        pass
    else:
        raise AssertionError("ACV above the ZG4 ceiling accepted")


# Issue #53 K: address auto-selection, hand-picked addresses kept
ALPHA = f"GPIB0::{M.DEFAULT_ALPHA_PAD}::INSTR"
BUS = {
    "GPIB0::5::INSTR": "LSCI,MODEL350,LSA1,1.0",
    "GPIB0::7::INSTR": "LSCI,MODEL340,340A,1.0",
    ALPHA: "NOVOCONTROL ALPHA-AN 1.0",
    "GPIB0::12::INSTR": "LSCI,MODEL350,LSB2,1.0",
    "GPIB0::19::INSTR": "LSCI,MODEL340,340B,1.0",
}


def test_scan_visa_picks_alpha_and_lakeshores_by_lab_address():
    g = S.visa_gui(M, "DielectricCCRHeatingGUI")
    S.run_scan(M, g, BUS)          # list only (Alpha has a fixed address): no *IDN?
    assert g.lcr_cb.get() == ALPHA
    assert g.ls350_cb.get() == "GPIB0::12::INSTR"
    assert g.ls340_cb.get() == "GPIB0::19::INSTR"


def test_identify_picks_by_idn_and_keeps_user_choice():
    g = S.visa_gui(M, "DielectricCCRHeatingGUI")
    S.run_identify(M, g, BUS)
    assert g._selected_addr(g.lcr_cb) == ALPHA
    assert g._selected_addr(g.ls350_cb) == "GPIB0::12::INSTR"   # priority hint probed first
    assert g._selected_addr(g.ls340_cb) == "GPIB0::19::INSTR"   # MODEL340 at the lab hint
    # Priority hints + early-stop skip unhinted duplicate LS350/LS340,
    # keeping them visible as [not probed] so they remain selectable.
    assert any(v.startswith("GPIB0::5::") and "[not probed]" in v for v in g.ls350_cb['values'])
    lbl = next(v for v in g.ls350_cb['values'] if v.startswith("GPIB0::19::"))
    S.user_picks(g, g.ls350_cb, lbl)
    S.run_identify(M, g, BUS)
    S.run_scan(M, g, BUS)
    assert g._selected_addr(g.ls350_cb) == "GPIB0::19::INSTR"


def test_scan_clears_a_stale_address_and_keeps_a_present_hand_pick():
    S.check_stale_address_cleared(M, "DielectricCCRHeatingGUI",
                                  f"GPIB0::{M.DEFAULT_ALPHA_PAD}::INSTR", "NOVOCONTROL ALPHA-AN 1.0")



def test_run_log_diagnostics_and_metadata():
    msgs, cfg, *_ = _run()
    S.check_ccr_files(M, REL, "DielectricCCRHeatingGUI", cfg, "Alpha-AN")


def test_ls340_dropout_writes_nan_rows_and_recovers():
    cfg = S.heating_cfg(M, FREQS, target=12.0)
    msgs, ls340 = S.run_dropout(M, "DielectricCCRHeatingGUI",
                                S.FakeLS350(t0=4.0, goal=12.0, step=0.25), cfg)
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
    safety.check_identify_tint(M, safety.HEATING, "NOVOCONTROL,ALPHA-AN,1,1")


def test_heater_state_unknown_is_shown_in_red():
    safety.check_heater_unknown_banner(M, safety.HEATING)


def test_hardware_tlimit_is_only_read_when_the_box_is_off():
    safety.check_tlimit_read_only(M, safety.HEATING)


if __name__ == "__main__":
    sys.exit(S.run_tests(dict(globals())))
