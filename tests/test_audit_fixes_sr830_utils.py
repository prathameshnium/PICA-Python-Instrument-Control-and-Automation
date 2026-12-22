"""Focused regression tests for Neon Fixer 6 audit fixes (Waves 1, 2, 3, 5).

Covers:
  - SR830 + K6221 GUIs & CLI (H7-01..H7-04, H7-07, H7-08, H7-10..H7-12, H7-14, H7-15)
  - Tektronix AFG3022B GUI (H7-04, H7-05, H7-06, H7-09, H7-10)
  - Pfeiffer TPG361 GUI (H7-18)
  - PPMS Visualizer / Plotter / TimeEstimator (H7-04, H7-13, H7-16, H7-17)
  - Core runtime: main.py, main_v2.py, staging_manager.py, cli.py, spawn_target.py
    (N-D-NEW-01, H8-05..H8-08, H8-13, H8-20)
  - pica/utils/* tools (H8-01..H8-03, H8-09..H8-12, H8-14, H8-15, H8-17, H8-18, H8-20)
"""
from collections import deque
from datetime import datetime
from decimal import Decimal
import importlib.util
import math
import os
import queue
import sys
import tempfile
import threading
import types
from unittest import mock

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)


def _load(name, rel_path):
    path = os.path.join(REPO_ROOT, *rel_path.split("/"))
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _read(rel_path):
    path = os.path.join(REPO_ROOT, *rel_path.split("/"))
    with open(path, encoding="utf-8-sig") as fh:
        return fh.read()


# =========================================================================
# Wave 1 — Heater Safety & PyVISA Singleton
# =========================================================================

class _FakeLSInst:
    def __init__(self, range_replies, extra=None):
        self.writes = []
        self.queries = []
        self._range_replies = list(range_replies)
        self._extra = dict(extra or {})

    def write(self, cmd):
        self.writes.append(cmd)

    def query(self, cmd):
        self.queries.append(cmd)
        if cmd.startswith("RANGE?"):
            val = self._range_replies.pop(0) if self._range_replies else "0"
            if isinstance(val, Exception):
                raise val
            return str(val)
        return str(self._extra.get(cmd, "0"))

    def close(self):
        pass


def test_h7_03_l340_shutdown_sends_range0_first_retries_and_alerts():
    mod = _load("sr830_l340_ctrl_t", "pica/lockin/sr830/RT_AC_K6221_SR830_L340_T_Control_GUI.py")
    ctrl = mod.Lakeshore340Controller.__new__(mod.Lakeshore340Controller)
    ctrl.instrument = _FakeLSInst(["5", "0"])
    logs = []
    with mock.patch.object(mod.time, "sleep"):
        ok = ctrl.shutdown(log_fn=logs.append)
    assert ok is True
    assert ctrl.instrument.writes == ["RANGE 0", "RANGE 0", "RAMP 1,0,0"]
    assert not any("CRITICAL" in m for m in logs)

    # Unconfirmed after 3 retries -> False + CRITICAL alert
    ctrl2 = mod.Lakeshore340Controller.__new__(mod.Lakeshore340Controller)
    ctrl2.instrument = _FakeLSInst(["5", "5", "5"])
    logs2 = []
    with mock.patch.object(mod.time, "sleep"):
        ok2 = ctrl2.shutdown(log_fn=logs2.append)
    assert ok2 is False
    assert ctrl2.instrument.writes == ["RANGE 0", "RANGE 0", "RANGE 0", "RAMP 1,0,0"]
    assert any("CRITICAL" in m for m in logs2)


def test_h7_03_l350_shutdown_sends_range0_first_retries_and_alerts():
    mod = _load("sr830_l350_ctrl_t", "pica/lockin/sr830/RT_AC_K6221_SR830_L350_T_Control_GUI.py")
    ctrl = mod.Lakeshore350Controller.__new__(mod.Lakeshore350Controller)
    ctrl.output = 1
    ctrl.instrument = _FakeLSInst(["4", "0"])
    logs = []
    with mock.patch.object(mod.time, "sleep"):
        ok = ctrl.shutdown(log_fn=logs.append)
    assert ok is True
    assert ctrl.instrument.writes == ["RANGE 1,0", "RANGE 1,0", "RAMP 1,0,0"]

    ctrl2 = mod.Lakeshore350Controller.__new__(mod.Lakeshore350Controller)
    ctrl2.output = 1
    ctrl2.instrument = _FakeLSInst(["4", "4", "4"])
    logs2 = []
    with mock.patch.object(mod.time, "sleep"):
        ok2 = ctrl2.shutdown(log_fn=logs2.append)
    assert ok2 is False
    assert ctrl2.instrument.writes == ["RANGE 1,0", "RANGE 1,0", "RANGE 1,0", "RAMP 1,0,0"]
    assert any("CRITICAL" in m for m in logs2)


@pytest.mark.parametrize("rel_path", [
    "pica/lockin/sr830/RT_AC_K6221_SR830_L340_T_Control_GUI.py",
    "pica/lockin/sr830/RT_AC_K6221_SR830_L350_T_Control_GUI.py",
])
def test_h7_02_safe_shutdown_turns_heater_off_before_6221(rel_path):
    mod = _load("sr830_order_" + os.path.basename(rel_path), rel_path)
    order = []

    class _FakeTherm:
        def shutdown(self, log_fn=None):
            order.append("thermometer.shutdown")
            return True

    class _FakeSrc:
        def output_off(self):
            order.append("source.output_off")

    gui = mod.ACResistanceTControlGUI.__new__(mod.ACResistanceTControlGUI)
    gui.io_lock = threading.Lock()
    gui.thermometer = _FakeTherm()
    gui.source = _FakeSrc()
    gui.data_queue = queue.Queue()
    gui._safe_shutdown()
    assert order == ["thermometer.shutdown", "source.output_off"]


def test_h7_01_l340_bad_readings_never_stop_and_preramp_rdgst():
    mod = _load("sr830_l340_h701", "pica/lockin/sr830/RT_AC_K6221_SR830_L340_T_Control_GUI.py")
    assert not hasattr(mod, "MAX_INVALID_READINGS")
    src = _read("pica/lockin/sr830/RT_AC_K6221_SR830_L340_T_Control_GUI.py")
    assert "pin_invalid += 1" in src          # still waits for a good reading
    assert "DO NOT stop the run after N bad temperature readings" in src


def test_h7_05_afg3022b_backend_close_never_closes_shared_rm():
    mod = _load("afg3022b_t", "pica/tektronix/Function_Gen_AFG3022B_GUI.py")
    backend = mod.AFG3022B_Backend.__new__(mod.AFG3022B_Backend)
    inst = mock.MagicMock()
    rm = mock.MagicMock()
    backend.instrument = inst
    backend._rm = rm
    backend.close()
    assert inst.close.called
    assert not rm.close.called
    assert backend.instrument is None
    assert backend._rm is None


def test_nd_new_01_and_h8_05_h8_06_main_v2_singleton_cryocon_and_isfinite():
    from pica import main_v2

    # 1. read_logging_snapshot must NOT close rm
    rm_closed = []

    class _StubRM:
        def open_resource(self, res):
            inst = mock.MagicMock()
            inst.query.return_value = "NaN"
            return inst

        def close(self):
            rm_closed.append(True)

    class _StubVisa:
        @staticmethod
        def ResourceManager():
            return _StubRM()

    with mock.patch.object(main_v2, "_visa", return_value=_StubVisa), \
            mock.patch.object(main_v2, "PYVISA_AVAILABLE", True):
        snap = main_v2.read_logging_snapshot(
            {"Lakeshore 350": "GPIB0::12::INSTR"}, None, read_temperature=True)
    assert rm_closed == []
    assert snap["temperature"] is None

    # 2. scan_instruments must NOT close a real pyvisa.* singleton RM,
    #    must close Cryocon inst in finally even on error, and must reject NaN Cryocon T
    class _PyvisaLikeRM:
        __module__ = "pyvisa.highlevel"

        def __init__(self, cryocon_reply):
            self.closed = False
            self.cryo_inst = mock.MagicMock()
            if isinstance(cryocon_reply, Exception):
                self.cryo_inst.query.side_effect = [
                    "Cryocon,Model 34,204683,3.18A",
                    cryocon_reply,
                ]
            else:
                self.cryo_inst.query.side_effect = [
                    "Cryocon,Model 34,204683,3.18A",
                    cryocon_reply,
                    "K",
                ]

        def list_resources(self):
            return ("GPIB0::12::INSTR",)

        def open_resource(self, res):
            return self.cryo_inst

        def close(self):
            self.closed = True

    for reply in (RuntimeError("boom"), "NaN", "inf"):
        rm = _PyvisaLikeRM(reply)
        with mock.patch.object(main_v2, "_visa", return_value=types.SimpleNamespace(ResourceManager=lambda: rm)), \
                mock.patch.object(main_v2, "PYVISA_AVAILABLE", True), \
                mock.patch.object(main_v2, "load_protected_addresses", return_value=set()), \
                mock.patch.object(main_v2, "load_pressure_gauge", return_value=None):
            res = main_v2.scan_instruments()
        assert rm.closed is False
        assert res["temperature"] is None
        assert rm.cryo_inst.close.call_count >= 2


# =========================================================================
# Wave 2 — Thermal Parity & Validation
# =========================================================================

def test_h7_07_l350_prepare_queries_htrset_never_writes_it_and_checks_tlimit():
    mod = _load("sr830_l350_h707", "pica/lockin/sr830/RT_AC_K6221_SR830_L350_T_Control_GUI.py")
    ctrl = mod.Lakeshore350Controller.__new__(mod.Lakeshore350Controller)
    ctrl.channel = "A"
    ctrl.output = 1
    ctrl.instrument = _FakeLSInst(
        ["0"],
        extra={
            "HTRSET? 1": "1,2,0,0,1",
            "TLIMIT? A": "320.0",
            "OUTMODE? 1": "1,1,0",
        },
    )
    with mock.patch.object(mod.time, "sleep"):
        ctrl.prepare()
    assert not any(w.startswith("HTRSET ") for w in ctrl.instrument.writes)
    assert "HTRSET? 1" in ctrl.instrument.queries
    assert "TLIMIT? A" in ctrl.instrument.queries
    assert ctrl.tlimit == 320.0
    with pytest.raises(ValueError, match="TLIMIT"):
        ctrl.check_tlimit((300.0, 350.0))
    ctrl.check_tlimit((300.0, 320.0))
    src = _read("pica/lockin/sr830/RT_AC_K6221_SR830_L350_T_Control_GUI.py")
    assert "self.heater_cb.current(3)" in src


def test_h7_04_and_h7_09_afg3022b_validation_and_snapshot_guard():
    mod = _load("afg3022b_h704", "pica/tektronix/Function_Gen_AFG3022B_GUI.py")
    base = {
        "shape": "SIN", "frequency": 1000.0, "amplitude": 1.0,
        "unit": "VPP", "offset": 0.0, "phase": 0.0, "load": "50",
    }
    assert mod.validate_channel(base) == []
    assert mod.validate_channel(dict(base, frequency=float("nan")))
    assert mod.validate_channel(dict(base, amplitude=float("inf")))
    assert mod.validate_channel(dict(base, offset=float("nan")))
    assert mod.validate_channel(dict(base, phase=float("nan")))
    assert mod.validate_channel(dict(base, unit="VRMS", amplitude=-0.5))
    assert mod.validate_channel(dict(base, unit="VRMS", offset=6.0))
    assert mod.validate_channel(dict(base, shape="PULS", duty=float("nan")))
    assert mod.validate_channel(dict(base, shape="RAMP", symmetry=float("nan")))

    # save_snapshot guards phase=None
    src = _read("pica/tektronix/Function_Gen_AFG3022B_GUI.py")
    assert "phase_val = state.get('phase')" in src
    assert '"---" if phase_val is None' in src


def test_h7_08_stop_requested_after_auto_functions():
    for rel in (
        "pica/lockin/sr830/Frequency_Scan_K6221_SR830_GUI.py",
        "pica/lockin/sr830/IV_AC_K6221_SR830_GUI.py",
        "pica/lockin/sr830/RT_AC_K6221_SR830_CC34_T_Sensing_GUI.py",
    ):
        src = _read(rel)
        idx = src.index("if self._auto_functions(")
        snippet = src[idx:idx + 350]
        assert "if self.stop_requested:" in snippet, rel


def test_h7_14_thermometer_none_guard_in_all_5_sr830_rt_guis():
    for rel in (
        "pica/lockin/sr830/RT_AC_K6221_SR830_L340_T_Control_GUI.py",
        "pica/lockin/sr830/RT_AC_K6221_SR830_L350_T_Control_GUI.py",
        "pica/lockin/sr830/RT_AC_K6221_SR830_L340_T_Sensing_GUI.py",
        "pica/lockin/sr830/RT_AC_K6221_SR830_L350_T_Sensing_GUI.py",
        "pica/lockin/sr830/RT_AC_K6221_SR830_CC34_T_Sensing_GUI.py",
    ):
        src = _read(rel)
        assert "or self.thermometer is None" in src, rel


def test_h7_15_comms_sr830_cli_interval_and_snap_validation():
    mod = _load("sr830_cli_h715", "pica/lockin/sr830/Instrument_Control/Comms_SR830_Instrument_Control.py")
    backend = mod.SR830Backend.__new__(mod.SR830Backend)
    backend.instrument = mock.MagicMock()
    backend.instrument.query.return_value = "1.0,2.0"
    with pytest.raises(ValueError, match="expected 4 values"):
        backend.snap()
    for bad_iv in (0, -1.0, float("nan"), float("inf")):
        with pytest.raises(ValueError, match="greater than zero"):
            mod.do_monitor(backend, bad_iv, "", "")


# =========================================================================
# Wave 3 — Concurrency & Safety
# =========================================================================

def test_h7_12_no_reentrant_root_update_close_loop_in_sr830_guis():
    for rel in (
        "pica/lockin/sr830/AC_Resistivity_K6221_SR830_GUI.py",
        "pica/lockin/sr830/Frequency_Scan_K6221_SR830_GUI.py",
        "pica/lockin/sr830/IV_AC_K6221_SR830_GUI.py",
        "pica/lockin/sr830/RT_AC_K6221_SR830_CC34_T_Sensing_GUI.py",
        "pica/lockin/sr830/RT_AC_K6221_SR830_L340_T_Control_GUI.py",
        "pica/lockin/sr830/RT_AC_K6221_SR830_L340_T_Sensing_GUI.py",
        "pica/lockin/sr830/RT_AC_K6221_SR830_L350_T_Control_GUI.py",
        "pica/lockin/sr830/RT_AC_K6221_SR830_L350_T_Sensing_GUI.py",
    ):
        src = _read(rel)
        assert "def _poll_close_ready" in src, rel
        assert "for _ in range(50):" not in src, rel


def test_h8_02_pica_console_discards_stale_check_results():
    c = _load("pica_console_h802", "pica/utils/PICA_Console_GUI.py")
    app = c.PICAConsoleApp.__new__(c.PICAConsoleApp)
    app.results = queue.Queue()
    app._poll_id = None
    app._check_job = 2
    app._check_pending = True
    seen = []
    app.show_check = lambda r, e: seen.append((r, e))
    app.root = mock.MagicMock()
    app.root.after.return_value = "after-id"

    # Stale job 1 result arrives first -> discarded, keeps polling
    app.results.put((1, {"errors": [], "sets": []}, None))
    app._poll_results()
    assert seen == []
    assert app._check_pending is True

    # Current job 2 result arrives -> delivered
    app.results.put((2, {"errors": ["bad"], "sets": []}, None))
    app._poll_results()
    assert len(seen) == 1
    assert seen[0][0]["errors"] == ["bad"]
    assert app._check_pending is False


def test_h8_03_scpi_console_defers_disconnect_while_busy():
    mod = _load("scpi_console_h803", "pica/utils/SCPI_Console_GUI.py")
    app = mod.PICASCPIConsoleApp.__new__(mod.PICASCPIConsoleApp)
    app._inst_lock = threading.Lock()
    app.instrument = mock.MagicMock()
    app.busy = True
    app._pending_disconnect = False
    app.disconnect_button = mock.MagicMock()
    app.command_entry = mock.MagicMock()
    app.send_button = mock.MagicMock()
    app.write_button = mock.MagicMock()
    app.read_button = mock.MagicMock()
    app.query_button = mock.MagicMock()
    app.refresh_button = mock.MagicMock()
    app.connect_button = mock.MagicMock()
    app.timeout_entry = mock.MagicMock()
    app.instrument_combobox = mock.MagicMock()
    app.term_combobox = mock.MagicMock()
    app.status_label = mock.MagicMock()
    app.log = mock.MagicMock()

    app._set_busy(True)
    app.disconnect_button.config.assert_called_with(state="disabled")

    app.disconnect()
    # Must defer while busy rather than closing mid-I/O
    assert app._pending_disconnect is True
    assert not app.instrument.close.called

    inst_ref = app.instrument
    app._on_transaction_done(None)
    assert inst_ref.close.called
    assert app.instrument is None


def test_h8_01_gpib_visa_interface_test_skip_filters():
    mod = _load(
        "gpib_simple_h801",
        "pica/utils/GPIB_VISA_InterfaceTest_Simple_Instrument_Control.py",
    )
    assert mod.should_skip_resource("ASRL3::INSTR") is not None
    assert mod.should_skip_resource("GPIB0::12::5::INSTR") is not None
    assert mod.should_skip_resource("GPIB0::10::INSTR") is not None
    assert mod.should_skip_resource("GPIB0::4::INSTR") is None


def test_h8_08_gpib_scanner_guard_in_launchers():
    v2_src = _read("pica/main_v2.py")
    v1_src = _read("pica/main.py")
    fn_v2 = v2_src.split("def _launch_gpib_scanner(self):", 1)[1].split("\n    def ", 1)[0]
    assert "_confirm_second_copy" in fn_v2
    assert "Measurement in progress" in fn_v2
    fn_v1 = v1_src.split("def run_gpib_test(self):", 1)[1].split("\n    def ", 1)[0]
    assert "_confirm_second_copy" in fn_v1
    assert "Measurement in progress" in fn_v1


# =========================================================================
# Wave 5 — Data Integrity & Utility Polish
# =========================================================================

def test_h7_11_overnight_lakeshore_sr830_guis_have_fsync_pending_keepawake():
    for rel in (
        "pica/lockin/sr830/RT_AC_K6221_SR830_L340_T_Control_GUI.py",
        "pica/lockin/sr830/RT_AC_K6221_SR830_L350_T_Control_GUI.py",
        "pica/lockin/sr830/RT_AC_K6221_SR830_L340_T_Sensing_GUI.py",
        "pica/lockin/sr830/RT_AC_K6221_SR830_L350_T_Sensing_GUI.py",
    ):
        src = _read(rel)
        assert "os.fsync(" in src, rel
        assert "_pending_rows" in src, rel
        assert "def _set_keep_awake" in src, rel


def test_h7_13_ppms_seq_visualizer_malformed_and_vsmmh_reps(tmp_path):
    mod = _load("ppms_seq_h713", "pica/PPMS/PPMS_SeqVisualizer_GUI.py")
    seq_file = tmp_path / "test.seq"
    # Malformed TMP/FLD/WAI + negative WAI + VSMMH with 3 repetitions
    vsm_toks = ["VSMMH"] + ["0"] * 13 + ["-10000", "0", "10000", "100", "3", "200", "100"]
    seq_file.write_text(
        "\n".join([
            "TMP TEMP",
            "FLD FIELD 1000",
            "WAI WAITFOR",
            "WAI WAITFOR -50 0 0 0 0 0",
            " ".join(vsm_toks),
        ]) + "\n",
        encoding="utf-8",
    )
    app = mod.SeqVisualizerGUI.__new__(mod.SeqVisualizerGUI)
    app.filepath = str(seq_file)
    app.init_temp_var = types.SimpleNamespace(get=lambda: "300")
    app.init_field_var = types.SimpleNamespace(get=lambda: "0")
    app.mh_time_var = types.SimpleNamespace(get=lambda: "-10")
    app.settle_var = types.SimpleNamespace(get=lambda: "-5")
    app.ac_freq_var = types.SimpleNamespace(get=lambda: "-1")
    app.summary_var = types.SimpleNamespace(set=lambda _v: None)
    logs = []
    app.log = logs.append
    app._parse_sequence(datetime(2026, 1, 1, 0, 0))
    assert any("malformed TMP" in m for m in logs)
    assert any("malformed FLD" in m for m in logs)
    assert any("malformed WAI" in m for m in logs)
    wai_segs = [s for s in app.segments if s["cmd"] == "WAI"]
    assert wai_segs and (wai_segs[0]["t1"] - wai_segs[0]["t0"]) == 0.0
    vsm_segs = [s for s in app.segments if s["cmd"] == "VSMMH"]
    assert len(vsm_segs) == 1
    # travel = |10000 - 0| + 3 * 2 * (10000 - (-10000)) = 10000 + 120000 = 130000 Oe @ 100 Oe/s = 1300 s
    assert pytest.approx(vsm_segs[0]["t1"] - vsm_segs[0]["t0"]) == 1300.0


def test_h7_04_and_h7_17_ppms_time_estimator_nan_and_negative():
    mod = _load("ppms_est_h717", "pica/PPMS/PPMS_TimeEstimator_GUI.py")
    with pytest.raises(ValueError, match="finite"):
        mod.parse_dwell_table("nan:10")
    with pytest.raises(ValueError, match="finite"):
        mod.parse_dwell_table("200:inf")
    with pytest.raises(ValueError, match="> 0 K"):
        mod.parse_dwell_table("-5:10")
    src = _read("pica/PPMS/PPMS_TimeEstimator_GUI.py")
    assert "Settle time cannot be negative" in src
    assert "seconds per point cannot be negative" in src
    assert "def _on_closing" in src


def test_h8_13_staging_manager_diff_hunk_manifest_realpath_eof(tmp_path):
    from pica import staging_manager as sm

    # 1. Removed '-- ' and added '++ ' inside a hunk must NOT truncate the hunk
    src = "a = 1\n-- old comment\nb = 2\n"
    diff = (
        "--- a/foo.py\n"
        "+++ b/foo.py\n"
        "@@ -1,3 +1,3 @@\n"
        " a = 1\n"
        "--- old comment\n"
        "+++ new comment\n"
        " b = 2\n"
    )
    patched, stats = sm.apply_unified_diff(src, diff)
    assert patched == "a = 1\n++ new comment\nb = 2\n"
    assert stats["added"] == 1 and stats["removed"] == 1

    # 2. no_eof_new respected when source_text == ""
    diff_no_nl = (
        "--- /dev/null\n"
        "+++ b/new.py\n"
        "@@ -0,0 +1,1 @@\n"
        "+x = 1\n"
        "\\ No newline at end of file\n"
    )
    patched2, _ = sm.apply_unified_diff("", diff_no_nl)
    assert patched2 == "x = 1"

    # 3. Second damaged manifest rotates prior .damaged rather than overwriting it
    st = tmp_path / "staging"
    st.mkdir()
    (st / "manifest.json").write_text("{first bad")
    sm.write_manifest({}, staging_dir=st)
    assert (st / "manifest.json.damaged").read_text() == "{first bad"
    (st / "manifest.json").write_text("{second bad")
    sm.write_manifest({}, staging_dir=st)
    assert (st / "manifest.json.damaged").read_text() == "{second bad"
    rotated = [p for p in st.iterdir() if p.name.startswith("manifest.json.damaged.")]
    assert len(rotated) == 1 and rotated[0].read_text() == "{first bad"


def test_h8_12_unit_converter_nan_inf_and_below_zero_kelvin():
    mod = _load("unit_conv_h812", "pica/utils/Unit_Converter_GUI.py")

    class _Var:
        def __init__(self, v=""):
            self.v = v

        def get(self):
            return self.v

        def set(self, v):
            self.v = v

    app = mod.PICAUnitConverterApp.__new__(mod.PICAUnitConverterApp)
    app.category_var = _Var("Temperature")
    app.from_unit_var = _Var("Kelvin (K)")
    app.to_unit_var = _Var("Celsius (°C)")
    app.input_value_var = _Var("nan")
    app.result_var = _Var("")
    app.calculate_conversion()
    assert app.result_var.get() == "---"

    app.input_value_var.set("-1")
    app.calculate_conversion()
    assert app.result_var.get() == "Below 0 K"

    app.input_value_var.set("0")
    app.calculate_conversion()
    assert app.result_var.get() == "-273.15"


def test_h8_14_and_h8_20_utf8_sig_bom_readers(tmp_path):
    mem = _load("mem_h814", "pica/utils/Memristor_Analysis_GUI.py")
    f_mem = tmp_path / "bom_mem.csv"
    f_mem.write_bytes(b"\xef\xbb\xbf# PICA memristor sweep\nV,I\n0.1,1e-6\n")
    hdr, cols, rows = mem.parse_pica_csv(str(f_mem))
    assert hdr == ["# PICA memristor sweep"]
    assert cols == ["V", "I"] and len(rows) == 1

    md = _load("md_h820", "pica/utils/MD_Ratio_Calculator_GUI.py")
    f_md = tmp_path / "bom_tscan.dat"
    f_md.write_bytes(b"\xef\xbb\xbf300.0\t0\t0.01\t1e-6\t0\t1e-11\n")
    out = md.load_tscan_file(str(f_md))
    assert len(out["T"]) == 1 and out["T"][0] == 300.0

    pe = _load("pe_h818", "pica/utils/PE_plotter.py")
    f_pe = tmp_path / "bom_pe.txt"
    f_pe.write_bytes(b"\xef\xbb\xbfSample Area: 1.0\nPoint\tTime\tDrive Voltage\tPolarization\n1\t0.0\t5.0\t2.5\n")
    meta, data = pe.PEPlotterAppGUI.parse_file_custom(pe.PEPlotterAppGUI.__new__(pe.PEPlotterAppGUI), str(f_pe))
    assert meta["Sample Area"] == "1.0"
    assert "Drive Voltage" in data


def test_h8_17_data_stitching_negative_comments_and_decimal_sort():
    ds = _load("ds_h817", "pica/utils/Data_Stitching_GUI.py")
    with pytest.raises(ValueError):
        ds.find_header_row(["a,b", "1,2"], comment_lines=-1)

    # High-precision Decimals that round to the same float64 must sort by Decimal
    table = {
        "rows": [
            ["1.0000000000000000000002", "b"],
            ["1.0000000000000000000001", "a"],
        ]
    }
    idx = ds._KeyIndex(table, 0)
    assert idx.decs == [
        Decimal("1.0000000000000000000001"),
        Decimal("1.0000000000000000000002"),
    ]


def test_h8_20_parser_trailing_comma_and_applescript_escape():
    from pica.utils.parser import parse_keithley_output
    from pica import main_v2

    assert parse_keithley_output("+1.0,+2.0,") == [1.0, 2.0]
    assert parse_keithley_output("   ") == []

    # AppleScript escaping check
    app = main_v2.PICALauncherV2.__new__(main_v2.PICALauncherV2)
    with mock.patch.object(main_v2.platform, "system", return_value="Darwin"), \
            mock.patch.object(main_v2.os.path, "abspath", return_value='/tmp/my "lab"/pica/main_v2.py'):
        argv, _cwd = app._cli_command()
    assert argv[0] == "osascript"
    assert '\\"' in argv[2]


def test_h8_09_and_h8_20_misc_source_guards():
    for rel in (
        "pica/utils/GPIB_Scanner_32bit_CLI.py",
        "pica/utils/GPIB_Scanner_32bit_GUI.py",
        "pica/utils/GPIB_Lifeline_CLI.py",
    ):
        src = _read(rel)
        assert "ctypes.c_long" in src and "c_size_t" not in src, rel
    assert "shlex.shlex" in _read("pica/cli.py")
    assert "script_path = os.path.abspath(script_path)" in _read("pica/spawn_target.py")
    assert "script_path = os.path.abspath(script_path)" in _read("pica/main.py")
    assert "deque(maxlen=MAX_OUTPUT_LINES)" in _read("pica/utils/Module_Workbench_GUI.py")


def test_h8_11_pid_simulator_rejects_bad_t_end_and_nan():
    mod = _load("pid_sim_h811", "pica/utils/PID_Simulator_GUI.py")
    src = _read("pica/utils/PID_Simulator_GUI.py")
    assert "0.05 <= t_end <= 1e5" in src
    assert "math.isfinite" in src

    class _Var:
        def __init__(self, v):
            self.v = v

        def get(self):
            return self.v

    app = mod.PIDSimulatorGUI.__new__(mod.PIDSimulatorGUI)
    app.custom_vars = {"P": _Var("nan"), "I": _Var("1"), "D": _Var("0")}
    app.pid_entries = {}
    logs = []
    app.log = logs.append
    app.add_custom()
    assert any("Invalid" in m for m in logs)
    assert app.pid_entries == {}


def test_h8_15_time_utility_cancels_after_and_beeps_off_thread():
    src = _read("pica/utils/Time_Utility_GUI.py")
    assert "_sw_after" in src
    assert "_tm_after" in src
    assert "after_cancel" in src
    assert "threading.Thread(target=_beep_worker, daemon=True).start()" in src


def test_h7_16_and_h7_18_ppms_plotter_and_tpg361_guards():
    pp_src = _read("pica/PPMS/PPMS_Plotter_GUI.py")
    assert "not np.isfinite(cols[t_col]).any()" in pp_src
    assert "(not chi_p and not chi_pp)" in pp_src

    tpg_src = _read("pica/pfeiffer/Pressure_Log_TPG361_GUI.py")
    assert "_plot_flush_id" in tpg_src
    assert "worker.join(timeout=5.0)" in tpg_src
    assert "except (tk.TclError, RuntimeError):" in tpg_src


# =========================================================================
# Opus 5.6 Independent Verification Follow-ups (8 items)
# =========================================================================

@pytest.mark.parametrize("bad_temp", [float("nan"), 0.0, -1.0])
def test_opus_1_l350_run_worker_skips_invalid_temp_with_rdgst_zero(bad_temp):
    """L350 _run_worker must not act on NaN/<=0 T even when RDGST? == 0, and never stops on it."""
    mod = _load("sr830_l350_worker_t", "pica/lockin/sr830/RT_AC_K6221_SR830_L350_T_Control_GUI.py")

    def _make_gui(readings):
        gui = mod.ACResistanceTControlGUI.__new__(mod.ACResistanceTControlGUI)
        gui.io_lock = threading.Lock()
        gui.data_queue = queue.Queue()
        gui.stop_requested = False
        gui.start_time = 0.0
        gui.last_htr_error = 0
        gui._set_keep_awake = lambda _en: None
        gui._sleep_interruptibly = lambda _s: True
        gui._prepare_instruments = lambda: "fake.dat"
        gui._apply_drive = lambda _f, _c: None
        gui._auto_functions = lambda _first: False
        gui._measure_point = lambda _f, _i: {
            "resistance": 10.0, "magnitude": 10.0, "voltage": 1e-3,
            "locked_hz": 17.0, "x": 1e-3, "y": 0.0, "r_volts": 1e-3,
            "theta": 0.0, "problems": [],
        }

        class _Therm:
            channel = "A"
            output = 1
            heater_ranges = []
            shutdown_called = False
            ramp_started = False

            def __init__(self, seq):
                self._seq = list(seq)
                self.reads = 0

            def read_temperature_status(self):
                self.reads += 1
                gui.stop_requested = self.reads >= 50      # the operator's Stop
                return self._seq.pop(0) if len(self._seq) > 1 else self._seq[0]

            def read_heater_status(self):
                return (0, "No error")

            def read_heater_output(self):
                return 0.0

            def set_heater_range(self, r):
                self.heater_ranges.append(r)

            def stop_ramp(self):
                pass

            def set_setpoint(self, _t):
                pass

            def start_ramp(self, *a):
                self.ramp_started = True

            def shutdown(self, log_fn=None):
                self.shutdown_called = True
                return True

        class _Src:
            off_called = False

            def output_off(self):
                self.off_called = True

        gui.thermometer = _Therm(readings)
        gui.source = _Src()
        gui.params = {
            "frequency": 17.0,
            "current_peak": 1e-4,
            "settle": 0.01,
            "geometry": {"code": 0, "width": 0.0, "thickness": 0.0, "length": 0.0},
            "temperature": {
                "channel": "A", "heater_range": "Low",
                "start_temp": 300.0, "end_temp": 320.0, "rate": 1.0,
                "cutoff": 330.0, "stabilise_window": 2.0, "interval": 0.01,
            },
        }
        return gui

    # Phase 1: stabilisation receives bad_temp with status=0 -> never energises the heater
    g1 = _make_gui([(bad_temp, 0)])
    g1._run_worker()
    events1 = []
    while not g1.data_queue.empty():
        events1.append(g1.data_queue.get_nowait())
    assert g1.thermometer.heater_ranges == []
    assert g1.thermometer.shutdown_called is True
    assert g1.thermometer.reads == 50
    assert not any("Aborted" in str(v) for _k, v in events1)

    # Phase 2: stabilise succeeds (300.0, 0), pre-ramp pin gets bad_temp with status=0 -> waits, no ramp
    g2 = _make_gui([(300.0, 0), (bad_temp, 0)])
    g2._run_worker()
    events2 = []
    while not g2.data_queue.empty():
        events2.append(g2.data_queue.get_nowait())
    assert g2.thermometer.ramp_started is False
    assert g2.thermometer.reads == 50
    assert not any("Aborted" in str(v) for _k, v in events2)

    # Phase 3: stabilise + pin succeed, ramp gets bad_temp with status=0 -> goes on & flags it
    g3 = _make_gui([(300.0, 0), (300.0, 0), (bad_temp, 0)])
    g3._run_worker()
    events3 = []
    while not g3.data_queue.empty():
        events3.append(g3.data_queue.get_nowait())
    assert g3.thermometer.ramp_started is True
    pts = [v for k, v in events3 if k == "point"]
    assert len(pts) >= 40
    assert any("invalid temperature reading" in p for p in pts[0]["problems"])
    assert not any("Aborted" in str(v) for _k, v in events3)


@pytest.mark.parametrize("rel_path", [
    "pica/lockin/sr830/RT_AC_K6221_SR830_L340_T_Control_GUI.py",
    "pica/lockin/sr830/RT_AC_K6221_SR830_L350_T_Control_GUI.py",
])
def test_opus_2_disconnect_closes_thermometer_before_source_and_detector(rel_path):
    mod = _load("sr830_disc_" + os.path.basename(rel_path), rel_path)
    order = []

    def _closer(tag):
        return types.SimpleNamespace(close=lambda: order.append(tag))

    gui = mod.ACResistanceTControlGUI.__new__(mod.ACResistanceTControlGUI)
    gui.is_running = False
    gui.io_lock = threading.Lock()
    gui.source = _closer("source")
    gui.detector = _closer("detector")
    gui.thermometer = _closer("thermometer")
    gui.idn_var = mock.MagicMock()
    gui._set_controls_enabled = mock.MagicMock()
    gui.log = mock.MagicMock()
    gui.disconnect()
    assert order == ["thermometer", "source", "detector"]


def test_opus_3_cli_run_script_preserves_backslashes_and_strips_quotes():
    from pica import cli

    captured = {}

    def _fake_run(cmd):
        captured["cmd"] = list(cmd)

    inputs = iter([r'--set "Sample Name=My Sample" --out C:\Lab\Data\run1.csv', ""])
    with mock.patch("builtins.input", side_effect=lambda _p="": next(inputs)), \
            mock.patch.object(cli.subprocess, "run", side_effect=_fake_run):
        cli.run_script("dummy_script.py")
    assert captured["cmd"] == [
        sys.executable,
        "dummy_script.py",
        "--set",
        "Sample Name=My Sample",
        "--out",
        r"C:\Lab\Data\run1.csv",
    ]


def test_opus_4_data_stitching_decimal_interpolation_no_zero_division():
    ds = _load("ds_opus4", "pica/utils/Data_Stitching_GUI.py")
    base = {
        "name": "base.csv",
        "headers": ["K", "B"],
        "rows": [["1.0000000000000000000001", "10"]],
    }
    other = {
        "name": "other.csv",
        "headers": ["K", "Y"],
        "rows": [
            ["1.0000000000000000000000", "100"],
            ["1.0000000000000000000002", "200"],
        ],
    }
    res = ds.stitch(
        base, "K", ["B"],
        [{"table": other, "key": "K", "cols": ["Y"]}],
        mode=ds.MODE_INTERP,
    )
    assert res["fully_matched"] == 1
    # Midpoint between 100 and 200 -> 150
    assert float(res["rows"][0][2]) == pytest.approx(150.0)


def test_opus_5_pica_console_clear_invalidates_inflight_check_job():
    c = _load("pica_console_opus5", "pica/utils/PICA_Console_GUI.py")
    app = c.PICAConsoleApp.__new__(c.PICAConsoleApp)
    app._check_job = 3
    app._check_pending = True
    app.results = queue.Queue()
    app._poll_id = None
    app.cmd_text = mock.MagicMock()
    app.tree = mock.MagicMock()
    app.tree.get_children.return_value = ()
    app.lbl_module = mock.MagicMock()
    app.lbl_action = mock.MagicMock()
    app._clear_status = mock.MagicMock()
    app._refresh_buttons = mock.MagicMock()
    seen = []
    app.show_check = lambda r, e: seen.append((r, e))

    app._clear()
    assert app._check_job == 4
    assert app._check_pending is False

    # Stale job 3 result arriving after _clear() is discarded
    app.results.put((3, {"errors": [], "sets": []}, None))
    app._poll_results()
    assert seen == []


def test_opus_7_l350_header_and_logs_include_htrset_and_tlimit():
    mod = _load("sr830_l350_opus7", "pica/lockin/sr830/RT_AC_K6221_SR830_L350_T_Control_GUI.py")
    params = {
        "start_temp": 300.0, "end_temp": 100.0, "rate": 1.0,
        "heater_range": "Low", "cutoff": 90.0,
        "stabilise_window": 2.0, "interval": 10.0,
    }
    therm_ok = types.SimpleNamespace(
        idn="LSCI,MODEL350,1,1", address="GPIB0::12::INSTR",
        channel="A", output=1, heater_setup="1,2,0,0,1", tlimit=325.0,
    )
    lines_ok = "\n".join(mod.thermometer_header_lines(therm_ok, params))
    assert "# HTRSET? 1: 1,2,0,0,1" in lines_ok
    assert "# TLIMIT? A: 325.000 K" in lines_ok

    therm_none = types.SimpleNamespace(
        idn="LSCI,MODEL350,1,1", address="GPIB0::12::INSTR",
        channel="A", output=1, heater_setup=None, tlimit=None,
    )
    lines_none = "\n".join(mod.thermometer_header_lines(therm_none, params))
    assert "# HTRSET? 1: not read" in lines_none
    assert "# TLIMIT? A: not configured / not read" in lines_none

    gui = mod.ACResistanceTControlGUI.__new__(mod.ACResistanceTControlGUI)
    logs = []
    gui.log = logs.append
    gui.idn_var = mock.MagicMock()
    gui._set_controls_enabled = mock.MagicMock()
    src = types.SimpleNamespace(idn="K6221", address="GPIB0::13::INSTR")
    det = types.SimpleNamespace(idn="SR830", address="GPIB0::8::INSTR")
    gui._on_connected((src, det, therm_none))
    assert any("WARNING" in m and "HTRSET?" in m for m in logs)
    assert any("WARNING" in m and "TLIMIT?" in m for m in logs)


def test_opus_8_afg3022b_disconnect_preserves_pending_all_off():
    mod = _load("afg3022b_opus8", "pica/tektronix/Function_Gen_AFG3022B_GUI.py")
    gui = mod.AFG3022BControlGUI.__new__(mod.AFG3022BControlGUI)
    gui.stop_event = threading.Event()
    gui.connected = True
    gui._result_poll_id = None
    gui.worker_thread = None
    gui.backend_lock = threading.Lock()
    gui.cmd_queue = queue.Queue()
    gui.result_queue = queue.Queue()
    gui.log = mock.MagicMock()
    backend = mock.MagicMock()
    gui.backend = backend

    gui.cmd_queue.put(("all_off", None, None))
    gui._stop_worker_and_close_backend(turn_off_outputs=False)
    assert backend.all_outputs_off.called
    assert backend.close.called
    assert gui.backend is None


