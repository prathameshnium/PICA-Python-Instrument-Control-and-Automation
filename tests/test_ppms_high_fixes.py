"""Focused tests for the PPMS Master & Sync Freq Scan HIGH fixes:

1. COOL-DUMP-1 ported from LS350 Master to CC34 and L340 Masters:
   - WAIT_BASE cooldowns and Fscan WAIT_STABLE / plateau-watch intervals
     dump passive multi-frequency E4980A data into save_dir/cooling/<phase>/
     in exact legacy 19-column format + T-log.
   - LCR / folder errors back off (30->60->120->300 s), clear the LCR bus,
     throttle warnings without false "recovered" logs, and never block
     warming confirmation or protocol progression.
   - Paused WAIT_BASE takes zero LCR measurements; empty tscan_freqs falls
     back to DEFAULT_TSCAN_FREQS; rerun creates a unique subfolder.

2. Sync Freq Scan time-estimator agreement across E4980A, CC34, and L340:
   - Left planner (_suggest_ramp_rate) and right sequence table
     (_fill_timing_tab / _seq_render / _seq_recompute_total) share the
     exact same per-setpoint waits (dwell_table floors and manual per-row
     Wait edits), initial sleep mirror, and solved ramp rate, reporting
     identical Total duration and projected finish clock time.
"""

import glob
import os
import queue
import re
import sys
import tempfile
import threading
import time
from collections import deque

import pytest

project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

from pica.keysight import (
    PPMS_Dielectric_Master_Tscan_Fscan_CC34_E4980A_GUI as master_cc34,
    PPMS_Dielectric_Master_Tscan_Fscan_L340_E4980A_GUI as master_l340,
    PPMS_Sync_Freq_Scan_CC34_E4980A_GUI as sync_cc34,
    PPMS_Sync_Freq_Scan_E4980A_GUI as sync_ls350,
    PPMS_Sync_Freq_Scan_L340_E4980A_GUI as sync_l340,
)
from tests.test_ppms_master_worker_sim import (
    FakeLCR, FakeThermometer, _plain_append, drain,
)


MASTER_EDITIONS = [
    ("CC34", master_cc34),
    ("L340", master_l340),
]

SYNC_EDITIONS = [
    ("LS350", sync_ls350),
    ("CC34", sync_cc34),
    ("L340", sync_l340),
]


# ------------------------------------------------------------------
# 1. COOL-DUMP-1 on CC34 and L340 Masters
# ------------------------------------------------------------------

def _make_master_worker(mod, tmpdir, segments, freqs=(1000.0, 10000.0, 100000.0)):
    gui = object.__new__(mod.PPMSMasterGUI)
    gui._durable_append = _plain_append
    gui.is_running = True
    gui._paused = False
    gui._skip_requested = False
    gui._skip_step_requested = False
    gui._worker_phase = None
    gui._last_temp = float("nan")
    gui._glitch_candidate = None
    gui._glitch_total = 0
    gui._invalid_streak = 0
    gui._invalid_recoveries = 0
    gui._sensor_down_logged = False
    gui._pending_rows = deque()
    gui._write_error_logged = False
    gui.gui_queue = queue.Queue()
    gui.cmd_queue = queue.Queue()
    gui.save_dir = tmpdir
    gui.start_time = time.time()
    gui.tlog_path = os.path.join(tmpdir, "TempLog.csv")
    gui.timing_path = os.path.join(tmpdir, "TimingLog.csv")
    gui.protolog_path = None
    gui.runstate_path = None
    gui.fscan_dir = None
    gui.thermo_backend = FakeThermometer(segments)
    gui.lcr_backend = FakeLCR()
    gui.lcr_params = {
        "sample_name": "SimSample",
        "ac_bias": 1.0, "dc_bias": 0.0, "delay": 0.0,
        "aper": "SHOR", "alc_enabled": True, "corr_enabled": False,
        "cable_len": "1", "lcr_visa": "FAKE::E4980A",
    }
    gui.params = {
        "mode": "flat_band",
        "channel": "A", "delay": 0.005,
        "tol": 0.5, "pkpk": 1.0, "drift": 2.0, "window_min": 0.015,
        "stab_timeout": 10.0, "tol_table": None,
        "guard": 0.0, "use_band": True, "margin_min": 1.0,
        "agnostic": True, "agn_min_dT": 2.0,
        "tscan_freqs": list(freqs),
    }
    gui.cfg = {
        "base_arm": 30.0, "rise_k": 5.0, "turn_arm": 60.0, "drop_k": 5.0,
        "confirm_s": 0.05, "overdue_s": 9999.0, "fallback_x": 0.0,
        "tscan_freqs": list(freqs),
    }
    gui.sweep_frequencies = [1000.0, 10000.0]
    gui.schedule = [40.0]
    gui.protocol_phases = []
    gui._bg_session = None
    gui._bg_err_until = 0.0
    gui._bg_err_count = 0
    return gui


@pytest.mark.parametrize("label,mod", MASTER_EDITIONS, ids=[x[0] for x in MASTER_EDITIONS])
def test_cool_dump_wait_base_and_error_backoff(label, mod):
    """WAIT_BASE dumps 19-column LCR rows + T-log; LCR errors clear bus,
    back off, and never block warming confirmation."""
    with tempfile.TemporaryDirectory(prefix=f"pica_cool_{label}_") as tmpdir:
        ph = {"kind": "WAIT_BASE", "label": "Cooldown 1", "detail": "test",
              "expected_s": 100.0, "run": {"label": "Run1_0Oe", "kind": "run"}}
        gui = _make_master_worker(
            mod, tmpdir,
            segments=[(0.25, 25.0, 20.0), (1.0, 20.0, 60.0)])
        gui.protocol_phases = [ph]
        assert gui._phase_wait_base(0, ph) == "warming confirmed"

        seg_dir = os.path.join(tmpdir, "cooling", "P1_Cooldown_Run1_0Oe")
        assert os.path.isdir(seg_dir), seg_dir
        for f in (1000, 10000, 100000):
            fpath = os.path.join(seg_dir, f"SimSample_P1_Cooldown_Run1_0Oe-{f}Hz.txt")
            assert os.path.exists(fpath), fpath
            with open(fpath, encoding="utf-8") as fh:
                lines = fh.read().strip().splitlines()
            assert lines[0].startswith("Temperature\tQ\tD")
            assert len(lines) >= 2
            assert len(lines[1].split("\t")) == 19
        tlog_path = os.path.join(seg_dir, "SimSample_P1_Cooldown_Run1_0Oe_T-log.txt")
        assert os.path.exists(tlog_path)

    # Error backoff + instrument.clear() + no empty cooling/ dir
    class FlakyInst:
        def __init__(self):
            self.cleared = 0

        def clear(self):
            self.cleared += 1

    class BrokenLCR(FakeLCR):
        def __init__(self):
            super().__init__()
            self.instrument = FlakyInst()

        def perform_measurement(self, freq, delay):
            self.n_measurements += 1
            raise IOError("GPIB timeout")

    with tempfile.TemporaryDirectory(prefix=f"pica_cool_err_{label}_") as tmpdir:
        ph = {"kind": "WAIT_BASE", "label": "Cooldown 1", "detail": "test",
              "expected_s": 100.0, "run": None}
        gui = _make_master_worker(
            mod, tmpdir,
            segments=[(0.25, 25.0, 20.0), (1.0, 20.0, 60.0)])
        lcr = BrokenLCR()
        gui.lcr_backend = lcr
        gui.protocol_phases = [ph]
        assert gui._phase_wait_base(0, ph) == "warming confirmed"
        assert lcr.n_measurements == 1
        assert lcr.instrument.cleared == 1
        assert not os.path.exists(os.path.join(tmpdir, "cooling"))
        logs = [x.get("text", "") for x in drain(gui) if x["type"] == "log"]
        assert any("Cooling/wait LCR read error" in t for t in logs), logs


@pytest.mark.parametrize("label,mod", MASTER_EDITIONS, ids=[x[0] for x in MASTER_EDITIONS])
def test_cool_dump_fscan_paused_and_tags(label, mod):
    """Fscan agnostic plateau wait dumps cooling/ rows; paused WAIT_BASE
    stays silent; empty tscan_freqs falls back to DEFAULT_TSCAN_FREQS;
    folder errors throttle without false recovery and recover cleanly."""
    with tempfile.TemporaryDirectory(prefix=f"pica_cool_agn_{label}_") as tmpdir:
        ph = {"kind": "FSCAN", "label": "Step Fscan", "detail": "test",
              "expected_s": 10.0, "run": None}
        gui = _make_master_worker(
            mod, tmpdir, segments=[(9999.0, 40.0, 40.0)])
        gui.protocol_phases = [ph]
        assert gui._phase_fscan(0, ph) == "complete"
        seg_dir = os.path.join(tmpdir, "cooling", "P1_Fscan_WaitStable")
        assert os.path.isdir(seg_dir)
        assert os.path.exists(
            os.path.join(seg_dir, "SimSample_P1_Fscan_WaitStable-1000Hz.txt"))
        sweeps = glob.glob(
            os.path.join(tmpdir, "SimSample_Fscan", "*_FreqScan.txt"))
        assert len(sweeps) == 1

    with tempfile.TemporaryDirectory(prefix=f"pica_cool_pause_{label}_") as tmpdir:
        ph = {"kind": "WAIT_BASE", "label": "Cooldown 1", "detail": "test",
              "expected_s": 100.0, "run": None}
        gui = _make_master_worker(
            mod, tmpdir, segments=[(9999.0, 100.0, 100.0)])
        gui._paused = True
        threading.Timer(0.15, lambda: setattr(gui, "is_running", False)).start()
        assert gui._phase_wait_base(0, ph) == "stopped"
        assert gui.lcr_backend.n_measurements == 0
        assert not os.path.exists(os.path.join(tmpdir, "cooling"))

    with tempfile.TemporaryDirectory(prefix=f"pica_cool_fs_{label}_") as tmpdir:
        gui = _make_master_worker(
            mod, tmpdir, segments=[(9999.0, 50.0, 50.0)], freqs=())
        assert len(gui._bg_get_freqs()) == 20
        gui.cfg["tscan_freqs"] = [1000.0]
        gui._bg_open_session("P1_Test")
        blocker = os.path.join(tmpdir, "cooling")
        with open(blocker, "w", encoding="utf-8") as fh:
            fh.write("block")
        for expected in range(1, 6):
            gui._bg_err_until = 0.0
            gui._bg_measure_one(50.0)
            assert gui._bg_err_count == expected
        logs = [x.get("text", "") for x in drain(gui) if x["type"] == "log"]
        assert not any("recovered" in t for t in logs), logs
        assert len([t for t in logs if "Cooling/wait folder error" in t]) == 3

        os.remove(blocker)
        gui._bg_err_until = 0.0
        gui._bg_measure_one(50.0)
        assert gui._bg_err_count == 0
        rec_logs = [x.get("text", "") for x in drain(gui) if x["type"] == "log"]
        assert any("recovered" in t for t in rec_logs), rec_logs

        assert mod.PPMSMasterGUI._bg_segment_tag(
            2, {"kind": "WAIT_BASE", "label": "Cooldown 3",
                "run": {"label": "Cooldown3_only.", "kind": "cool"}}
        ) == "P3_Cooldown3_only"
        assert mod.PPMSMasterGUI._bg_segment_tag(
            4, {"kind": "WAIT_BASE", "label": "Final cooldown",
                "run": {"label": "FinalCooldown", "kind": "cool"}}
        ) == "P5_FinalCooldown"


# ------------------------------------------------------------------
# 2. Sync Freq Scan time-estimator agreement across all 3 editions
# ------------------------------------------------------------------

class FakeEntry:
    def __init__(self, value=""):
        self._val = str(value)

    def get(self):
        return self._val

    def delete(self, _start, _end=None):
        self._val = ""

    def insert(self, _idx, text):
        self._val = str(text)


class FakeVar:
    def __init__(self, value):
        self._val = value

    def get(self):
        return self._val


class FakeLabel:
    def __init__(self):
        self.text = ""
        self.foreground = ""

    def config(self, **kw):
        if "text" in kw:
            self.text = kw["text"]
        if "foreground" in kw:
            self.foreground = kw["foreground"]


class FakeTree:
    def __init__(self):
        self._items = []

    def get_children(self):
        return list(self._items)

    def delete(self, iid):
        self._items.remove(iid)

    def insert(self, _parent, _pos, iid=None, values=()):
        self._items.append(iid)


def _make_sync_planner_harness(mod, targets, *, window_min=5.0, margin_min=2.0,
                               scan_est_s=180.0, max_rate=5.0,
                               dwell_enabled=True, dwell_text="200:10, 310:20",
                               sleep_enabled=False, sleep_text="0",
                               start_time="10:00", start_ampm="AM",
                               end_time="10:00", end_ampm="PM",
                               start_date="2026-12-20", end_date="2026-12-20"):
    gui = object.__new__(mod.PPMSSyncGUI)
    gui.is_running = False
    gui.seq_rows = []
    gui._scan_est_s = scan_est_s
    gui._targets = list(targets)
    gui._get_targets = lambda: list(gui._targets)
    gui._update_scan_estimate = lambda: None
    gui.logs = []
    gui.log = gui.logs.append
    gui.CLR_ACCENT_GOLD = "#gold"
    gui.CLR_ACCENT_RED = "#red"
    gui.entries = {
        "window_min": {"entry": FakeEntry(str(window_min))},
        "margin_min": {"entry": FakeEntry(str(margin_min))},
        "max_rate": {"entry": FakeEntry(str(max_rate))},
    }
    gui.time_start_entry = FakeEntry(start_time)
    gui.time_start_ampm = FakeVar(start_ampm)
    gui.time_end_entry = FakeEntry(end_time)
    gui.time_end_ampm = FakeVar(end_ampm)
    gui.date_start_entry = FakeEntry(start_date)
    gui.date_end_entry = FakeEntry(end_date)
    gui.sleep_entry = FakeEntry(sleep_text)
    gui.var_sleep_enabled = FakeVar(sleep_enabled)
    gui.seq_init_entry = FakeEntry("99")  # intentionally stale to test mirroring
    gui.var_dwell_table = FakeVar(dwell_enabled)
    gui.dwell_table_entry = FakeEntry(dwell_text)
    gui.timing_tree = FakeTree()
    gui.ramp_sug_lbl = FakeLabel()
    gui.seq_total_lbl = FakeLabel()
    return gui


def _extract_left_total_and_finish(text):
    # Matches either "Total X → finishes ~Y" or "earliest ... ~Y (total X)"
    m_norm = re.search(r"Total\s+(.+?)\s+→\s+finishes\s+~(.+?)(?:\s+—|\s+\(|$)", text)
    if m_norm:
        return m_norm.group(1).strip(), m_norm.group(2).strip()
    m_inf = re.search(r"~(.+?)\s+\(total\s+(.+?)\)\.", text)
    assert m_inf, f"Could not parse total/finish from: {text!r}"
    return m_inf.group(2).strip(), m_inf.group(1).strip()


def _extract_right_total_and_finish(text):
    m = re.search(r"Total:\s+(.+?)\s+\(initial wait.+?finishes\s+~\s+(.+)$", text)
    assert m, f"Could not parse right total/finish from: {text!r}"
    return m.group(1).strip(), m.group(2).strip()


@pytest.mark.parametrize("label,mod", SYNC_EDITIONS, ids=[x[0] for x in SYNC_EDITIONS])
def test_sync_estimators_agree_dwell_table_manual_edits_and_sleep(label, mod):
    """Left planner and right sequence table must report identical Total
    and projected finish clock time across dwell_table seeding, manual
    per-row Wait edits, initial-sleep changes, infeasible windows, and
    zero-span schedules."""
    targets = [100.0, 200.0, 310.0]

    # Case A: empty seq_rows + dwell_table enabled ("200:10, 310:20")
    gui = _make_sync_planner_harness(
        mod, targets,
        window_min=5.0, margin_min=2.0, scan_est_s=180.0,  # base wait = 10 min
        dwell_enabled=True, dwell_text="200:10, 310:20",
        sleep_enabled=True, sleep_text="30",
        start_time="10:00", start_ampm="AM",
        end_time="4:00", end_ampm="PM",
        start_date="2026-12-20", end_date="2026-12-20",
    )
    gui._suggest_ramp_rate()
    assert len(gui.seq_rows) == 3
    assert [r["wait"] for r in gui.seq_rows] == [10.0, 10.0, 20.0]
    assert gui.seq_init_entry.get() == "30"
    assert "dwell table" in gui.ramp_sug_lbl.text
    assert _extract_left_total_and_finish(gui.ramp_sug_lbl.text) == \
        _extract_right_total_and_finish(gui.seq_total_lbl.text)

    # Case B: manual per-row Wait edit (row 2 bumped to 45 min) + sleep toggled OFF
    gui.seq_rows[1]["wait"] = 45.0
    gui.var_sleep_enabled = FakeVar(False)
    gui._suggest_ramp_rate()
    assert gui.seq_rows[1]["wait"] == 45.0  # preserved
    assert gui.seq_init_entry.get() == "0"  # mirrored
    assert "table waits" in gui.ramp_sug_lbl.text
    assert _extract_left_total_and_finish(gui.ramp_sug_lbl.text) == \
        _extract_right_total_and_finish(gui.seq_total_lbl.text)

    # Case C: infeasible window (max_rate applied to both panels)
    gui_inf = _make_sync_planner_harness(
        mod, targets,
        window_min=5.0, margin_min=2.0, scan_est_s=180.0, max_rate=2.0,
        dwell_enabled=True, dwell_text="200:30, 310:45",
        sleep_enabled=True, sleep_text="60",
        start_time="10:00", start_ampm="AM",
        end_time="11:00", end_ampm="AM",
        start_date="2026-12-20", end_date="2026-12-20",
    )
    gui_inf._suggest_ramp_rate()
    assert "INFEASIBLE" in gui_inf.ramp_sug_lbl.text
    assert gui_inf.seq_rows[1]["rate"] == 2.0
    assert gui_inf.seq_rows[2]["rate"] == 2.0
    assert _extract_left_total_and_finish(gui_inf.ramp_sug_lbl.text) == \
        _extract_right_total_and_finish(gui_inf.seq_total_lbl.text)

    # Case D: zero span (single setpoint) with sleep changed
    gui_zero = _make_sync_planner_harness(
        mod, [310.0],
        window_min=5.0, margin_min=2.0, scan_est_s=180.0,
        dwell_enabled=True, dwell_text="200:10, 310:25",
        sleep_enabled=True, sleep_text="15",
        start_time="10:00", start_ampm="AM",
        end_time="12:00", end_ampm="PM",
        start_date="2026-12-20", end_date="2026-12-20",
    )
    gui_zero._suggest_ramp_rate()
    assert [r["wait"] for r in gui_zero.seq_rows] == [25.0]
    assert gui_zero.seq_init_entry.get() == "15"
    assert _extract_left_total_and_finish(gui_zero.ramp_sug_lbl.text) == \
        _extract_right_total_and_finish(gui_zero.seq_total_lbl.text)


@pytest.mark.parametrize("label,mod", MASTER_EDITIONS, ids=[x[0] for x in MASTER_EDITIONS])
def test_ppms3_bg_reconnect_after_3_errors_and_ensure_rx(label, mod):
    """PPMS-3: _bg_measure_one reconnects after 3 consecutive LCR failures
    and ensure_rx_mode() reconnects only on explicit non-RX answers."""
    class RxInst:
        def __init__(self, mode):
            self.mode = mode
            self.cleared = 0

        def query(self, cmd):
            if cmd.strip() == ":FUNC:IMP?":
                return self.mode
            return "0"

        def clear(self):
            self.cleared += 1

    class ReconnectLCR(FakeLCR):
        def __init__(self, mode="RX", fail=False):
            super().__init__()
            self.instrument = RxInst(mode)
            self.fail = fail
            self.reconnects = 0

        def perform_measurement(self, freq, delay):
            self.n_measurements += 1
            if self.fail:
                raise IOError("timeout")
            return 100.0, -50.0, 0

        def reconnect(self):
            self.reconnects += 1
            self.instrument.mode = "RX"

        ensure_rx_mode = mod.LCR_Backend.ensure_rx_mode

    with tempfile.TemporaryDirectory(prefix=f"pica_ppms3_{label}_") as tmpdir:
        gui = _make_master_worker(mod, tmpdir, segments=[(9999.0, 50.0, 50.0)])
        lcr = ReconnectLCR(mode="RX", fail=True)
        gui.lcr_backend = lcr
        gui._bg_open_session("P1_Test")

        for expected in (1, 2):
            gui._bg_err_until = 0.0
            gui._bg_measure_one(50.0)
            assert lcr.reconnects == 0
            assert lcr.instrument.cleared == expected

        gui._bg_err_until = 0.0
        gui._bg_measure_one(50.0)
        assert lcr.reconnects == 1
        assert lcr.instrument.cleared == 2

        # Silent power-cycle: :FUNC:IMP? reports CPD -> reconnects
        lcr2 = ReconnectLCR(mode="CPD", fail=False)
        gui.lcr_backend = lcr2
        gui._bg_err_count = 0
        gui._bg_err_until = 0.0
        gui._bg_measure_one(50.0)
        assert lcr2.reconnects == 1
        assert lcr2.n_measurements == 1

        # Generic dummy reply "0" must NOT trigger reconnect
        lcr3 = ReconnectLCR(mode="0", fail=False)
        assert lcr3.ensure_rx_mode() is False
        assert lcr3.reconnects == 0


def test_ppms5_l340_rdgst_short_circuit():
    """PPMS-5: flagged RDGST? readings must short-circuit before calling
    _validate_probe_reading so _glitch_candidate is not mutated."""
    import inspect
    for mod in (master_l340, sync_l340):
        cls = mod.PPMSMasterGUI if mod is master_l340 else mod.PPMSSyncGUI
        src = inspect.getsource(cls._log_temperature_point)
        assert "valid = (not rdgst_txt) and self._validate_probe_reading(temp)" in src
