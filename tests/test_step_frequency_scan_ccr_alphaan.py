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


if __name__ == "__main__":
    sys.exit(sup.run_tests(dict(globals())))
