"""
Purpose: End-to-end simulation of the PPMS Dielectric Master worker
state machine (PPMS_Dielectric_Master_Tscan_Fscan_E4980A_GUI.py) with
mocked instruments — no Tk, no hardware, compressed timescale.

A scripted probe-temperature profile mimics one full protocol:
    310 K -> cooldown -> ~20 K (sit) -> warming Tscan -> 310 K hold ->
    cooldown -> ~20 K -> rise to the 25 K Fscan setpoint -> stable.
The REAL worker methods run against it and must:
    - confirm warming / cooling turnarounds (never on a blip),
    - execute WAIT_BASE -> TSCAN -> WAIT_BASE -> FSCAN in order,
    - write the Tscan per-frequency files, Fscan sweep file and all
      master logs to disk,
    - finish with a 'sequence_complete' message.

Runnable as plain python too:
    python tests/test_ppms_master_worker_sim.py
"""

import glob
import importlib
import math
import os
import queue
import sys
import tempfile
import threading
import time
import types
from unittest import mock

import numpy as np
import pytest

# Setup path
project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

from pica.keysight import PPMS_Dielectric_Master_Tscan_Fscan_E4980A_GUI as m


# ------------------------------------------------------------------
# Fakes
# ------------------------------------------------------------------
class FakeThermometer:
    """Time-based fake PPMS probe: temperature is a piecewise-linear
    function of WALL TIME (compressed timescale), like the real world.
    This makes the simulation independent of how fast the worker polls
    — a per-read script would let a fast machine (or a slow CI runner)
    consume the trajectory at the wrong rate and starve later phases.
    All the worker's turnaround conditions are latched state (min/max
    history), so arbitrarily sparse polling still detects every
    transition."""

    def __init__(self, segments):
        # segments: [(duration_s, T_start, T_end), ...]; after the last
        # segment the final temperature holds forever (with a tiny
        # deterministic wobble so stability windows see realistic noise).
        self.segments = list(segments)
        self.t0 = None
        self.rm = None

    def connect(self, visa_address):
        return "FAKE,MODEL350,SIM,1.0"

    def reconnect(self):
        return self.connect(None)

    def get_temperature(self, channel, retries=2):
        now = time.time()
        if self.t0 is None:
            self.t0 = now
        t = now - self.t0
        for dur, T_a, T_b in self.segments:
            if t <= dur:
                return T_a + (T_b - T_a) * (t / dur)
            t -= dur
        last_T = self.segments[-1][2]
        return last_T + 0.02 * math.sin(3.0 * t)

    def shutdown(self):
        pass


class FakeLCR:
    def __init__(self):
        self.rm = None
        self.params = {}
        self.n_measurements = 0

    def initialize_instrument(self, p):
        self.params = p

    def perform_measurement(self, freq, delay):
        self.n_measurements += 1
        return 100.0, -50.0, 0     # R, X, status

    def reconnect(self):
        pass

    def close_instrument(self):
        pass


def build_profile():
    """The synthetic PPMS run, compressed to ~25 s of wall time:
    (duration_s, T_start, T_end) segments. After the last segment the
    probe sits at 25 K (the Fscan setpoint) forever."""
    return [
        (4.0, 310.0, 20.0),    # cooldown 1
        (2.0, 20.0, 20.0),     # sit at base
        (10.0, 20.0, 310.0),   # warming (the Tscan run)
        (2.0, 310.0, 310.0),   # hold at top
        (4.0, 310.0, 20.0),    # final cooldown
        (1.0, 20.0, 20.0),     # sit at base
        (2.0, 20.0, 25.0),     # PPMS moves to the 25 K setpoint
    ]


def _plain_append(path, text):
    """fsync-free replacement for _durable_append: the sim writes
    thousands of rows and per-row fsync can exceed the test timeout on
    slow CI disks. Durability mechanics are covered by the dedicated
    write-buffer tests, not this simulation."""
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(text)


def make_worker(tmpdir):
    """Assemble a worker harness around the real class methods."""
    gui = object.__new__(m.PPMSMasterGUI)
    gui._durable_append = _plain_append   # instance attr beats staticmethod
    gui.thermo_backend = FakeThermometer(build_profile())
    gui.lcr_backend = FakeLCR()
    gui.cmd_queue = queue.Queue()
    gui.gui_queue = queue.Queue()
    gui.is_running = True
    gui._paused = False
    gui._skip_requested = False
    gui._worker_phase = None
    gui._phase_index = -1
    gui._pending_rows = {}
    gui._write_error_logged = False
    gui._measured_point_s = None
    gui.save_dir = tmpdir
    gui.sweep_frequencies = np.array([100.0, 1000.0, 10000.0,
                                      100000.0, 1000000.0])
    gui.params = {
        "mode": "flat_band",
        "tol": 0.5,
        "window_min": 0.03,       # ~2 s rolling window (compressed)
        "drift": 60.0,            # generous on the compressed timescale
        "guard": 2.0,
        "stab_timeout": 2.0,      # min; proceeds anyway if missed
        "delay": 0.004,           # poll delay (s)
        "margin_min": 1.0,
        "thermo_visa": "FAKE::LS350",
        "channel": "A",
    }
    gui.lcr_params = {
        "sample_name": "SimSample",
        "ac_bias": 1.0, "dc_bias": 0.0, "delay": 0.0,
        "aper": "SHOR", "alc_enabled": True, "corr_enabled": False,
        "cable_len": "1", "lcr_visa": "FAKE::E4980A",
    }
    cfg = {
        "sample": "SimSample",
        "runs": [{"label": "Run1_0Oe", "field_oe": 0.0,
                  "cooldown_wait_s": 5.0}],
        "base_temp": 10.0,
        "top_temp": 310.0,
        "warm_rate": 1000.0,      # only used for the ETA display
        "cool_rate": 3.0,
        "top_hold_s": 0.0,
        "final_cooldown_s": 5.0,
        "field_rate": 50.0,
        "fscan_rate": 1.0,
        "base_arm": 30.0,
        "rise_k": 2.0,
        "top_arm_off": 10.0,
        "fall_k": 2.0,
        "confirm_s": 0.15,        # compressed 'definitely sure' hold
        "overdue_s": 3600.0,
        "tscan_freqs": [1000.0, 10000.0, 100000.0],
        "schedule": [25.0],
        "step_wait_s": 60.0,
    }
    gui.cfg = cfg
    gui.schedule = cfg["schedule"]
    gui.protocol_phases = m.build_protocol_phases(cfg)
    return gui


def drain(gui):
    msgs = []
    while True:
        try:
            msgs.append(gui.gui_queue.get_nowait())
        except queue.Empty:
            return msgs


def test_full_protocol_simulation():
    tmpdir = tempfile.mkdtemp(prefix="pica_master_sim_")
    gui = make_worker(tmpdir)

    kinds = [p["kind"] for p in gui.protocol_phases]
    assert kinds == ["WAIT_BASE", "TSCAN", "WAIT_BASE", "FSCAN"]

    t = threading.Thread(target=gui._hardware_worker_loop, daemon=True)
    # DIP-1: the hour the probe needs to settle, compressed like the rest
    with mock.patch.object(m, "BASE_SETTLED_S", 0.5):
        t.start()
        t.join(timeout=300)   # generous: shared CI runners can be very slow
    if t.is_alive():
        gui.is_running = False
        t.join(timeout=10)
        raise AssertionError("worker did not finish the simulated "
                             "protocol within 300 s")

    msgs = drain(gui)
    types = [x["type"] for x in msgs]
    assert "sequence_complete" in types, "protocol did not complete"
    assert "worker_done" in types

    # Phase outcomes, in order, from the phase_status messages
    done = [x["status"] for x in msgs
            if x["type"] == "phase_status" and x["status"] != "ACTIVE"]
    assert len(done) == 4, f"expected 4 finished phases, got {done}"
    assert "warming confirmed" in done[0]
    assert "cooling confirmed" in done[1]
    assert "warming confirmed" in done[2]
    assert done[3].endswith("complete")

    # --- Files on disk ---
    # Master logs
    assert glob.glob(os.path.join(tmpdir, "*_Master_TempLog.csv"))
    proto_logs = glob.glob(os.path.join(tmpdir, "*_Master_ProtocolLog.csv"))
    assert proto_logs
    with open(proto_logs[0], encoding="utf-8") as fh:
        proto_rows = fh.read().strip().splitlines()
    assert len(proto_rows) == 1 + 4        # header + 4 phases

    # Tscan run folder: one file per frequency + run T-log
    run_dir = os.path.join(tmpdir, "SimSample_Run1_0Oe")
    assert os.path.isdir(run_dir)
    for f in (1000, 10000, 100000):
        path = os.path.join(run_dir, f"SimSample_Run1_0Oe-{f}Hz.txt")
        assert os.path.exists(path), f"missing Tscan file {path}"
        with open(path, encoding="utf-8") as fh:
            lines = fh.read().strip().splitlines()
        assert lines[0].startswith("Temperature\tQ\tD")
        assert len(lines) > 10, "Tscan file has too few data rows"
        # 19 columns: temperature + 18 derived parameters
        assert len(lines[1].split("\t")) == 19
    assert os.path.exists(os.path.join(
        run_dir, "SimSample_Run1_0Oe_T-log.txt"))

    # Fscan folder: one sweep file at 25 K. DATA-1: column 20 is the
    # MEASURED probe temperature (sim probe sits at 25 K ± wobble);
    # FNAME-1: the filename carries the measured median with a 'p'
    # decimal mark, and the median is a second '#' TOP comment.
    fscan_dir = os.path.join(tmpdir, "SimSample_Fscan")
    assert os.path.isdir(fscan_dir)
    sweeps = glob.glob(os.path.join(fscan_dir, "*_FreqScan.txt"))
    assert len(sweeps) == 1
    temp_token = os.path.basename(sweeps[0]).split("_")[1]
    assert temp_token.endswith("K") and "p" in temp_token \
        and "." not in temp_token, temp_token   # e.g. '25p01K'
    with open(sweeps[0], encoding="utf-8") as fh:
        lines = fh.read().strip().splitlines()
    assert lines[0].startswith("#") and "T_set = 25.0" in lines[0]
    assert lines[1].startswith("# T_sample_median")
    assert lines[2].startswith("Frequency\tQ\tD")
    assert lines[2].rstrip().endswith("T_sample(K)")
    data = [l for l in lines if not l.startswith(("#", "Frequency"))]
    assert len(data) == 5                  # 5 sweep frequencies
    cols = data[0].split("\t")
    assert len(cols) == 20
    # measured T ≈ the 25 K plateau (± sim wobble), not an exact label
    assert abs(float(cols[-1]) - 25.0) < 0.5

    # Timing log has the one Fscan step row
    timing = glob.glob(os.path.join(tmpdir, "*_Master_TimingLog.csv"))
    assert timing
    with open(timing[0], encoding="utf-8") as fh:
        rows = fh.read().strip().splitlines()
    assert len(rows) == 2                  # header + 1 step

    # AID-1: RUNSTATE crash aid ends the run saying COMPLETE
    runstates = glob.glob(os.path.join(tmpdir, "*_Master_RUNSTATE.txt"))
    assert runstates, "RUNSTATE file was not written"
    with open(runstates[0], encoding="utf-8") as fh:
        state = fh.read()
    assert "status: COMPLETE" in state, state
    assert "phase: 4/4" in state, state

    # COOL-DUMP-1: non-ramp phases (cooldowns + Fscan stability wait)
    # dumped to save_dir/cooling/<phase>/ in legacy 19-column format
    # without altering Measuring=0 semantics in Master_TempLog.csv.
    cooling_root = os.path.join(tmpdir, "cooling")
    assert os.path.isdir(cooling_root), "missing cooling/ subfolder"
    # Exactly the 3 non-ramp segments (TSCAN must create nothing in cooling/)
    assert set(os.listdir(cooling_root)) == {
        "P1_Cooldown_Run1_0Oe", "P3_Final_cooldown", "P4_Fscan_WaitStable"
    }, os.listdir(cooling_root)
    for seg_tag in ("P1_Cooldown_Run1_0Oe", "P3_Final_cooldown",
                    "P4_Fscan_WaitStable"):
        seg_dir = os.path.join(cooling_root, seg_tag)
        assert os.path.isdir(seg_dir), f"missing cooling segment {seg_dir}"
        for f in (1000, 10000, 100000):
            cpath = os.path.join(
                seg_dir, f"SimSample_{seg_tag}-{f}Hz.txt")
            assert os.path.exists(cpath), f"missing cooling file {cpath}"
            with open(cpath, encoding="utf-8") as fh:
                clines = fh.read().strip().splitlines()
            assert clines[0].startswith("Temperature\tQ\tD")
            assert len(clines) >= 2, f"no data rows in {cpath}"
            assert len(clines[1].split("\t")) == 19
        seg_tlog = os.path.join(seg_dir, f"SimSample_{seg_tag}_T-log.txt")
        assert os.path.exists(seg_tlog)
        with open(seg_tlog, encoding="utf-8") as fh:
            tlog_lines = fh.read().strip().splitlines()
        assert tlog_lines[0] == "DateTime\tElapsed_s\tTemperature_K"
        assert len(tlog_lines) >= 2, f"no T-log rows in {seg_tlog}"

    # Confirm Cooldown 1 actually captured the cooling trajectory (high->low)
    p1_1k = os.path.join(
        cooling_root, "P1_Cooldown_Run1_0Oe",
        "SimSample_P1_Cooldown_Run1_0Oe-1000Hz.txt")
    with open(p1_1k, encoding="utf-8") as fh:
        temps_cool = [float(ln.split("\t")[0])
                      for ln in fh.read().strip().splitlines()[1:]]
    assert max(temps_cool) > 200.0 and min(temps_cool) < 30.0, (
        f"unexpected cooling T range: {min(temps_cool)}..{max(temps_cool)}")

    # Master_TempLog.csv Measuring flag must stay 0 for WAIT_BASE/WAIT_STABLE
    tlog = glob.glob(os.path.join(tmpdir, "*_Master_TempLog.csv"))[0]
    with open(tlog, encoding="utf-8") as fh:
        trows = [ln.split(",") for ln in fh.read().strip().splitlines()[1:]]
    wait_rows = [r for r in trows if r[5] in ("WAIT_BASE", "WAIT_STABLE")]
    assert wait_rows
    assert all(r[4] == "0" for r in wait_rows), "Measuring flag changed!"


# ------------------------------------------------------------------
# FALL-1: WAIT_BASE fallback ceiling (v1.2)
# ------------------------------------------------------------------
def make_wait_base_harness(tmpdir, fallback_x, segments,
                           expected_s, confirm_s=0.05):
    """Minimal harness around the REAL _phase_wait_base."""
    gui = object.__new__(m.PPMSMasterGUI)
    gui._durable_append = _plain_append
    gui.thermo_backend = FakeThermometer(segments)
    gui.cmd_queue = queue.Queue()
    gui.gui_queue = queue.Queue()
    gui.is_running = True
    gui._paused = False
    gui._skip_requested = False
    gui._worker_phase = None
    gui._phase_index = 0
    gui._pending_rows = {}
    gui._write_error_logged = False
    gui.save_dir = tmpdir
    gui.start_time = time.time()
    gui.tlog_path = os.path.join(tmpdir, "TempLog.csv")
    gui.params = {"delay": 0.01, "channel": "A", "tol": 0.5,
                  "window_min": 0.05, "drift": 0.05, "guard": 2.0}
    gui.cfg = {"base_arm": 30.0, "rise_k": 2.0, "confirm_s": confirm_s,
               "overdue_s": 3600.0, "fallback_x": fallback_x}
    phase = {"kind": "WAIT_BASE", "label": "Cooldown 1",
             "detail": "test", "expected_s": expected_s, "run": None}
    gui.protocol_phases = [phase]
    return gui, phase


def test_wait_base_fallback_ceiling_fires():
    """Probe never dips below Base arm (detection can never fire): the
    fallback ceiling must end the phase at fallback_x * expected."""
    tmpdir = tempfile.mkdtemp(prefix="pica_fallback_")
    gui, ph = make_wait_base_harness(
        tmpdir, fallback_x=2.0, segments=[(9999.0, 300.0, 300.0)],
        expected_s=0.4)
    t0 = time.time()
    outcome = gui._phase_wait_base(0, ph)
    took = time.time() - t0
    assert outcome == "fallback (time ceiling)", outcome
    assert took >= 0.8, f"fired before the ceiling ({took:.2f} s)"
    logs = [x.get("text", "") for x in drain(gui) if x["type"] == "log"]
    assert any("FALLBACK" in t for t in logs), logs


def test_wait_base_fallback_off_never_fires():
    """fallback_x = 0 disables the ceiling: only detection or Stop can
    end the phase (unattended never-abort policy unchanged)."""
    tmpdir = tempfile.mkdtemp(prefix="pica_fallback_")
    gui, ph = make_wait_base_harness(
        tmpdir, fallback_x=0.0, segments=[(9999.0, 300.0, 300.0)],
        expected_s=0.2)
    threading.Timer(1.2, lambda: setattr(gui, "is_running", False)).start()
    outcome = gui._phase_wait_base(0, ph)
    assert outcome == "stopped", outcome   # waited well past 2x expected


def test_wait_base_detection_wins_over_fallback():
    """Warming detection stays primary: with a generous ceiling armed,
    a real base-dip-then-rise must still confirm warming."""
    tmpdir = tempfile.mkdtemp(prefix="pica_fallback_")
    gui, ph = make_wait_base_harness(
        tmpdir, fallback_x=2.0,
        segments=[(0.3, 25.0, 20.0), (3.0, 20.0, 60.0)],
        expected_s=100.0)
    outcome = gui._phase_wait_base(0, ph)
    assert outcome == "warming confirmed", outcome


# ------------------------------------------------------------------
# SKIP-1: Skip Freq Step (v1.2)
# ------------------------------------------------------------------
def test_skip_freq_only_arms_inside_fscan_step():
    """The skip_freq command must be ignored outside WAIT_STABLE/SCAN —
    a stale flag would silently skip the FIRST Fscan step hours later."""
    tmpdir = tempfile.mkdtemp(prefix="pica_skipfreq_")
    gui, _ = make_wait_base_harness(
        tmpdir, 0.0, [(9999.0, 300.0, 300.0)], 1.0)

    gui._worker_phase = "WAIT_BASE"          # a cooldown, not an Fscan step
    gui.cmd_queue.put(("skip_freq",))
    assert gui._process_cmd_queue() is False
    assert gui._skip_step_requested is False
    logs = [x.get("text", "") for x in drain(gui)]
    assert any("ignored" in t for t in logs), logs

    gui._worker_phase = "WAIT_STABLE"        # inside an Fscan step
    gui.cmd_queue.put(("skip_freq",))
    gui._process_cmd_queue()
    assert gui._skip_step_requested is True


def test_skip_freq_abandons_stability_wait():
    """During the stability wait, Skip Freq Step returns 'step_skipped'
    so the Fscan loop moves to the NEXT setpoint without sweeping."""
    tmpdir = tempfile.mkdtemp(prefix="pica_skipfreq_")
    gui, _ = make_wait_base_harness(
        tmpdir, 0.0, [(9999.0, 25.0, 25.0)], 1.0)
    gui._skip_step_requested = True
    outcome, wait_s = gui._wait_for_stability(25.0)
    assert outcome == "step_skipped", outcome
    assert gui._skip_step_requested is False   # flag consumed


# ------------------------------------------------------------------
# COOL-DUMP-1: cooling / wait-phase background dump (v1.6)
# ------------------------------------------------------------------
def _attach_bg_lcr(gui, lcr=None, freqs=(1000.0, 10000.0)):
    gui.lcr_backend = lcr if lcr is not None else FakeLCR()
    gui.lcr_params = {
        "sample_name": "SimSample",
        "ac_bias": 1.0, "dc_bias": 0.0, "delay": 0.0,
        "aper": "SHOR", "alc_enabled": True, "corr_enabled": False,
        "cable_len": "1", "lcr_visa": "FAKE::E4980A",
    }
    gui.cfg["tscan_freqs"] = list(freqs)
    gui._bg_session = None
    gui._bg_err_until = 0.0
    gui._bg_err_count = 0
    return gui.lcr_backend


def test_cooling_dump_lcr_error_never_blocks_wait_base():
    """An E4980A comm error during WAIT_BASE must back off and NEVER
    block or break warming detection (unattended protocol safety)."""
    class BrokenLCR(FakeLCR):
        def perform_measurement(self, freq, delay):
            self.n_measurements += 1
            raise IOError("GPIB timeout")

    tmpdir = tempfile.mkdtemp(prefix="pica_cool_err_")
    gui, ph = make_wait_base_harness(
        tmpdir, fallback_x=0.0,
        segments=[(0.25, 25.0, 20.0), (1.0, 20.0, 60.0)],
        expected_s=100.0, confirm_s=0.05)
    lcr = _attach_bg_lcr(gui, BrokenLCR())
    outcome = gui._phase_wait_base(0, ph)
    assert outcome == "warming confirmed", outcome
    # 30 s backoff means it only attempted once during this short test
    assert lcr.n_measurements == 1, lcr.n_measurements
    # No empty cooling directory created when zero valid points succeeded
    assert not os.path.exists(os.path.join(tmpdir, "cooling"))
    logs = [x.get("text", "") for x in drain(gui) if x["type"] == "log"]
    assert any("Cooling/wait LCR read error" in t for t in logs), logs


def test_cooling_dump_paused_takes_no_lcr_measurements():
    """While paused in WAIT_BASE, background LCR dumping stays silent."""
    tmpdir = tempfile.mkdtemp(prefix="pica_cool_pause_")
    gui, ph = make_wait_base_harness(
        tmpdir, fallback_x=0.0, segments=[(9999.0, 100.0, 100.0)],
        expected_s=100.0)
    lcr = _attach_bg_lcr(gui)
    gui._paused = True
    threading.Timer(0.15, lambda: setattr(gui, "is_running", False)).start()
    outcome = gui._phase_wait_base(0, ph)
    assert outcome == "stopped", outcome
    assert lcr.n_measurements == 0, lcr.n_measurements
    assert not os.path.exists(os.path.join(tmpdir, "cooling"))


def test_cooling_dump_agnostic_plateau_wait():
    """Agnostic Fscan (_wait_for_plateau) also dumps background points
    into cooling/<phase>/ without disturbing plateau detection or sweeps."""
    tmpdir = tempfile.mkdtemp(prefix="pica_cool_agn_")
    gui = make_worker(tmpdir)
    gui.thermo_backend = FakeThermometer([(9999.0, 40.0, 40.0)])
    gui.params["agnostic"] = True
    gui.params["agn_min_dT"] = 2.0
    gui.params["window_min"] = 0.015       # ~0.9 s window
    gui.params["delay"] = 0.005
    gui.start_time = time.time()
    gui.tlog_path = os.path.join(tmpdir, "TempLog.csv")
    gui.timing_path = os.path.join(tmpdir, "TimingLog.csv")
    ph = {"kind": "FSCAN", "label": "Step Fscan", "detail": "test",
          "expected_s": 10.0, "run": None}
    gui.protocol_phases = [ph]

    outcome = gui._phase_fscan(0, ph)
    assert outcome == "complete", outcome
    seg_dir = os.path.join(tmpdir, "cooling", "P1_Fscan_WaitStable")
    assert os.path.isdir(seg_dir)
    for f in (1000, 10000, 100000):
        cpath = os.path.join(
            seg_dir, f"SimSample_P1_Fscan_WaitStable-{f}Hz.txt")
        assert os.path.exists(cpath), f"missing {cpath}"
    sweeps = glob.glob(
        os.path.join(tmpdir, "SimSample_Fscan", "*_FreqScan.txt"))
    assert len(sweeps) == 1


def test_cooling_dump_rerun_never_overwrites():
    """A second run in the same save_dir keeps save_dir/cooling/ and
    allocates a distinct segment subfolder instead of mixing files."""
    tmpdir = tempfile.mkdtemp(prefix="pica_cool_rerun_")
    for _ in range(2):
        gui, ph = make_wait_base_harness(
            tmpdir, fallback_x=0.0,
            segments=[(0.2, 25.0, 20.0), (1.0, 20.0, 60.0)],
            expected_s=100.0, confirm_s=0.05)
        _attach_bg_lcr(gui, freqs=(1000.0,))
        outcome = gui._phase_wait_base(0, ph)
        assert outcome == "warming confirmed", outcome
    cooling_root = os.path.join(tmpdir, "cooling")
    subdirs = sorted(os.listdir(cooling_root))
    assert len(subdirs) == 2, subdirs
    assert subdirs[0] == "P1_Cooldown_1"
    assert subdirs[1].startswith("P1_Cooldown_1_")
    for sd in subdirs:
        fpath = os.path.join(
            cooling_root, sd, "SimSample_P1_Cooldown_1-1000Hz.txt")
        assert os.path.exists(fpath), fpath
        with open(fpath, encoding="utf-8") as fh:
            assert len(fh.read().strip().splitlines()) >= 2


def test_cooling_dump_folder_error_throttles_and_recovers_cleanly():
    """Persistent folder-creation OSError must NOT emit a false
    'recovered' message, must escalate/throttle warnings cleanly, and
    must recover once the path becomes writable."""
    tmpdir = tempfile.mkdtemp(prefix="pica_cool_fs_")
    gui, ph = make_wait_base_harness(
        tmpdir, fallback_x=0.0, segments=[(9999.0, 50.0, 50.0)],
        expected_s=100.0)
    _attach_bg_lcr(gui, freqs=(1000.0,))
    gui._bg_open_session("P1_Test")

    # Block creation of save_dir/cooling by placing a regular file there
    blocker = os.path.join(tmpdir, "cooling")
    with open(blocker, "w", encoding="utf-8") as fh:
        fh.write("block")

    for expected_cnt in range(1, 6):
        gui._bg_err_until = 0.0   # simulate backoff expiry
        gui._bg_measure_one(50.0)
        assert gui._bg_err_count == expected_cnt, gui._bg_err_count

    logs = [x.get("text", "") for x in drain(gui) if x["type"] == "log"]
    assert not any("recovered" in t for t in logs), logs
    folder_warns = [t for t in logs if "Cooling/wait folder error" in t]
    assert len(folder_warns) == 3, folder_warns   # capped at <= 3 before % 10

    # Unblock and verify clean recovery
    os.remove(blocker)
    gui._bg_err_until = 0.0
    gui._bg_measure_one(50.0)
    assert gui._bg_err_count == 0
    assert gui._bg_err_until == 0.0
    rec_logs = [x.get("text", "") for x in drain(gui) if x["type"] == "log"]
    assert any("recovered" in t for t in rec_logs), rec_logs
    assert os.path.exists(os.path.join(
        tmpdir, "cooling", "P1_Test", "SimSample_P1_Test-1000Hz.txt"))


def test_cooling_dump_lcr_recovery_clear_and_edge_cases():
    """Verify: (a) LCR error clears instrument & recovers after backoff,
    (b) empty tscan_freqs falls back to DEFAULT_TSCAN_FREQS,
    (c) fractional Hz naming + GLITCH NaN skip/fallback + status warn cap,
    (d) COOL-1/COOL-2 tags and trailing-dot stripping."""
    class FlakyInst:
        def __init__(self):
            self.cleared = 0

        def clear(self):
            self.cleared += 1

    class FlakyLCR(FakeLCR):
        def __init__(self):
            super().__init__()
            self.instrument = FlakyInst()
            self.fail_next = True
            self.status_code = 2

        def perform_measurement(self, freq, delay):
            self.n_measurements += 1
            if self.fail_next:
                self.fail_next = False
                raise IOError("transient bus glitch")
            return 100.0, -50.0, self.status_code

    tmpdir = tempfile.mkdtemp(prefix="pica_cool_edge_")
    gui, _ = make_wait_base_harness(
        tmpdir, fallback_x=0.0, segments=[(9999.0, 80.0, 80.0)],
        expected_s=100.0)

    # Empty tscan_freqs -> DEFAULT_TSCAN_FREQS fallback (20 frequencies)
    lcr = _attach_bg_lcr(gui, FlakyLCR(), freqs=())
    assert len(gui._bg_get_freqs()) == 20

    # Fractional Hz + NaN glitch handling + LCR error/clear/recovery + warn cap
    gui.cfg["tscan_freqs"] = [1500.5]
    gui._bg_open_session("P1_Frac")
    gui._last_temp = float("nan")
    gui._bg_measure_one(float("nan"))    # skipped: no valid T yet
    assert lcr.n_measurements == 0

    gui._last_temp = 77.5
    gui._bg_measure_one(float("nan"))    # uses fallback 77.5 -> triggers fail
    assert lcr.n_measurements == 1
    assert lcr.instrument.cleared == 1
    assert gui._bg_err_count == 1

    # Simulate backoff expiry; take 5 measurements with status_code=2
    for _ in range(5):
        gui._bg_err_until = 0.0
        gui._bg_measure_one(float("nan"))
    assert gui._bg_err_count == 0
    logs = [x.get("text", "") for x in drain(gui) if x["type"] == "log"]
    assert any("recovered" in t for t in logs), logs
    status_warns = [t for t in logs if "E4980A status 2" in t]
    assert len(status_warns) == 3, status_warns   # capped at 3 per session
    frac_path = os.path.join(
        tmpdir, "cooling", "P1_Frac", "SimSample_P1_Frac-1500p5Hz.txt")
    assert os.path.exists(frac_path), frac_path
    with open(frac_path, encoding="utf-8") as fh:
        flines = fh.read().strip().splitlines()
    assert len(flines) == 1 + 5
    assert abs(float(flines[1].split("\t")[0]) - 77.5) < 1e-3

    # Segment tag branches (COOL-1, COOL-2, trailing dot)
    assert m.PPMSMasterGUI._bg_segment_tag(
        2, {"kind": "WAIT_BASE", "label": "Cooldown 3 (standalone)",
            "run": {"label": "Cooldown3_only.", "kind": "cool"}}
    ) == "P3_Cooldown3_only"
    assert m.PPMSMasterGUI._bg_segment_tag(
        4, {"kind": "WAIT_BASE", "label": "Final cooldown",
            "run": {"label": "FinalCooldown", "kind": "cool"}}
    ) == "P5_FinalCooldown"


# ------------------------------------------------------------------
# DIP-1 / TOP-1: phase ends on a real-shaped probe curve, all siblings.
# The probe does not settle straight to base: it dips to 14 K, comes back
# to 23 K and drifts to 20 K. Virtual clock, minutes on the PPMS side.
# ------------------------------------------------------------------
SIBLINGS = {
    key: importlib.import_module(
        f"pica.keysight.PPMS_Dielectric_Master_Tscan_Fscan_{key}E4980A_GUI")
    for key in ("", "L340_", "CC34_")}
all_siblings = pytest.mark.parametrize(
    "mod", list(SIBLINGS.values()), ids=["L350", "L340", "CC34"])
WARM_MIN = 180.0          # the PPMS starts to warm this long after cooling


def probe_curve(minute, warm_min=WARM_MIN, dip=True):
    """300 K, 3 K/min down, dip and rebound, base, then 1 K/min to 310 K,
    30 min hold, and down again at 3 K/min."""
    if minute >= warm_min:
        top = warm_min + 290.0 + 30.0
        up = min(310.0, 20.4 + (minute - warm_min))
        return up if minute < top else max(20.4, 310.0 - 3 * (minute - top))
    if not dip:
        return max(20.4, 300.0 - 3 * max(0.0, minute))
    return float(np.interp(
        minute, [0, 90, 104, 122, 165, 200], [300, 30, 14, 23.4, 21, 20.4]))


class VirtualRun:
    """The real phase methods on a virtual clock. PICA is started
    `pica_late_min` after the PPMS (negative = before it)."""

    def __init__(self, mod, monkeypatch, curve, pica_late_min=0.0,
                 poll_s=10.0):
        self.t = 1.0e6
        self.t0, self.late = self.t, pica_late_min * 60.0
        self.curve, self.events, self.dead = curve, [], []
        clock = types.SimpleNamespace(
            time=lambda: self.t, sleep=self.sleep, monotonic=lambda: self.t)
        monkeypatch.setattr(mod, "time", clock)
        gui = self.gui = object.__new__(mod.PPMSMasterGUI)
        gui.thermo_backend = types.SimpleNamespace(
            get_temperature=self.read, reconnect=lambda: self.read("A"))
        gui.lcr_backend = None
        gui.cmd_queue, gui.gui_queue = queue.Queue(), queue.Queue()
        gui.is_running, gui._paused = True, False
        gui._skip_requested = False
        gui._worker_phase, gui._phase_index = None, 0
        gui._pending_rows, gui._write_error_logged = {}, False
        gui.save_dir, gui.start_time, gui.tlog_path = "", self.t, "T"
        gui.rows = []
        gui._write_or_buffer = lambda path, text: gui.rows.append((path, text))
        gui.params = {"delay": poll_s, "channel": "A"}
        gui.cfg = {"base_arm": 30.0, "rise_k": 2.0, "confirm_s": 180.0,
                   "overdue_s": 1200.0, "fallback_x": 2.0,
                   "base_temp": 10.0, "top_temp": 310.0,
                   "top_arm_off": 10.0, "fall_k": 2.0,
                   "warm_rate": 1.0, "top_hold_s": 1800.0,
                   "tscan_freqs": [1000.0]}

    @property
    def ppms_min(self):
        return (self.t - self.t0 + self.late) / 60.0

    def at(self, ppms_min, action):
        self.events.append((ppms_min, action))

    def sleep(self, seconds):
        self.t += seconds
        for item in [e for e in self.events if e[0] <= self.ppms_min]:
            self.events.remove(item)
            item[1]()

    def read(self, channel, retries=2):
        if any(a <= self.ppms_min < b for a, b in self.dead):
            self.sleep(10.0)
            raise OSError("no reply")
        return self.curve(self.ppms_min)

    def wait_base(self, expected_min=WARM_MIN, kind="run", idx=0):
        phase = {"kind": "WAIT_BASE", "label": "Cooldown 2", "detail": "",
                 "expected_s": expected_min * 60.0,
                 "run": {"label": "Run2_5000Oe", "field_oe": 5000.0,
                         "cooldown_wait_s": expected_min * 60.0,
                         "kind": kind}}
        self.gui.protocol_phases = [phase]
        return self.gui._phase_wait_base(idx, phase)

    def tscan(self, tmp_path, lcr=None):
        gui = self.gui
        gui.lcr_params = {"sample_name": "SimSample", "delay": 0.0}
        gui.save_dir = str(tmp_path)

        def measure(freq, read_t):
            self.sleep(10.0)
            lost = False
            while any(a <= self.ppms_min < b for a, b in (lcr or [])):
                self.sleep(60.0)
                lost = True
            for _ in range(5 if lost else 0):     # as _lcr_measure_forever does
                if np.isfinite(read_t()) or not gui.is_running:
                    break
            return 100.0, -50.0, 0
        gui._lcr_measure_forever = measure
        phase = {"kind": "TSCAN", "label": "Tscan Run1_0Oe", "detail": "",
                 "expected_s": 320 * 60.0,
                 "run": {"label": "Run1_0Oe", "field_oe": 0.0}}
        gui.protocol_phases = [phase]
        return gui._phase_tscan(0, phase)

    def logs(self):
        return [x["text"] for x in drain(self.gui) if x["type"] == "log"]


@all_siblings
@pytest.mark.parametrize("late", [-60, -10, 0, 10, 60, 85])
def test_probe_dip_is_not_taken_for_the_warm_up(mod, monkeypatch, late):
    """PICA started before, with or after the PPMS sequence."""
    run = VirtualRun(mod, monkeypatch, probe_curve, pica_late_min=late)
    assert run.wait_base() == "warming confirmed"
    assert WARM_MIN + 2 <= run.ppms_min <= WARM_MIN + 16, run.ppms_min
    if late < 90:
        said = " ".join(run.logs())
        assert "T reached 14." in said, said      # the phase's true minimum


@all_siblings
def test_wait_base_without_a_dip_starts_as_before(mod, monkeypatch):
    run = VirtualRun(mod, monkeypatch, lambda t: probe_curve(t, dip=False))
    assert run.wait_base() == "warming confirmed"
    assert 5.0 <= run.ppms_min - WARM_MIN <= 6.5, run.ppms_min


@all_siblings
@pytest.mark.parametrize("before,delay", [(70, 6.5), (15, 16)])
def test_wait_base_with_the_probe_already_cold(
        mod, monkeypatch, before, delay):
    """Started at base (also in the dip), `before` min ahead of the
    warm-up. Within the first hour it is seen only above 30 K."""
    run = VirtualRun(mod, monkeypatch, probe_curve,
                     pica_late_min=WARM_MIN - before)
    assert run.wait_base() == "warming confirmed"
    assert 5.0 <= run.ppms_min - WARM_MIN <= delay, run.ppms_min


@all_siblings
def test_wait_base_without_a_planned_time(mod, monkeypatch):
    run = VirtualRun(mod, monkeypatch, lambda t: probe_curve(t, dip=False))
    assert run.wait_base(expected_min=0) == "warming confirmed"
    assert 5.0 <= run.ppms_min - WARM_MIN <= 6.5, run.ppms_min


@all_siblings
@pytest.mark.parametrize("dead", [(130, 165), (120, 200), (0, 104),
                                  (-10, 40), (60, 200)])
def test_wait_base_thermometer_lost(mod, monkeypatch, dead):
    """At base, into the warm-up, from the start to the bottom of the dip
    (first reading cold), and across the start of cooling."""
    run = VirtualRun(mod, monkeypatch, probe_curve, pica_late_min=-10)
    run.dead.append(dead)
    if dead == (60, 200):       # never seen cold: the 2x ceiling decides
        assert run.wait_base() == "fallback (time ceiling)"
        return
    assert run.wait_base() == "warming confirmed"
    back = max(dead[1], WARM_MIN)
    assert WARM_MIN + 2 <= run.ppms_min <= back + 7, run.ppms_min


@all_siblings
@pytest.mark.parametrize("stall", [
    lambda m: max(40.0, 300 - 3 * m) + 1.25 * math.sin(m / 4.0),
    lambda m: 300 - 3 * m if m < 50 else 150 + 3.0 * (60 < m < 90)])
def test_wait_base_cooldown_that_stalls(mod, monkeypatch, stall):
    """Never cold: no warm-up can be seen, the 2x ceiling decides."""
    run = VirtualRun(mod, monkeypatch, stall)
    assert run.wait_base() == "fallback (time ceiling)"
    assert run.ppms_min >= 2 * WARM_MIN


@all_siblings
@pytest.mark.parametrize("paused", [(100, 170), (50, 200)])
def test_wait_base_paused_around_the_dip(mod, monkeypatch, paused):
    run = VirtualRun(mod, monkeypatch, probe_curve)
    run.at(paused[0], lambda: setattr(run.gui, "_paused", True))
    run.at(paused[1], lambda: setattr(run.gui, "_paused", False))
    assert run.wait_base() == "warming confirmed"
    back = max(paused[1], WARM_MIN)
    assert WARM_MIN <= run.ppms_min <= back + 8, run.ppms_min


@all_siblings
def test_standalone_cooldown_keeps_its_time_and_the_early_heating(
        mod, monkeypatch):
    """The dip does not end it, its planned time does; heating started
    early by the user still does."""
    run = VirtualRun(mod, monkeypatch, probe_curve)
    assert run.wait_base(kind="cool") == "timed wait complete"
    assert abs(run.ppms_min - WARM_MIN) < 1
    run = VirtualRun(mod, monkeypatch,
                     lambda t: probe_curve(t, warm_min=130))
    assert run.wait_base(kind="cool") == "warming confirmed"
    assert 130 <= run.ppms_min <= 146, run.ppms_min


@all_siblings
@pytest.mark.parametrize("dead", [None, (485, 560), (400, 575)])
@pytest.mark.parametrize("who", ["thermometer", "E4980A"])
def test_tscan_ends_when_the_top_was_not_seen(
        mod, monkeypatch, tmp_path, dead, who):
    """Top reached at 470 min, held to 500 min, cooling after that."""
    run = VirtualRun(mod, monkeypatch, probe_curve, pica_late_min=186)
    lcr = []
    if dead:
        dead = (dead[0] - 35, dead[1] - 35) if dead[0] > 450 else dead
        (run.dead if who == "thermometer" else lcr).append(dead)
    run.at(700, lambda: setattr(run.gui, "is_running", False))
    assert run.tscan(tmp_path, lcr) == "complete (cooling confirmed)"
    said = " ".join(run.logs())
    assert "COMPLETE" in said
    if dead is None:
        assert 503 <= run.ppms_min <= 505, run.ppms_min
        assert "top was not seen" not in said
    else:
        # 30 min hold (UNSEEN_HOLD_S): 3 min were enough for a sensor
        # fault in the warm-up to end the scan.
        assert run.ppms_min <= dead[1] + 45, run.ppms_min
        assert "top was not seen" in said


@all_siblings
@pytest.mark.parametrize("low", [2.5, -2.5])
def test_one_wrong_reading_when_the_dip_is_over(mod, monkeypatch, low):
    """The watch at base starts 60 min after 30 K. One wrong reading just then
    must not become its minimum, whichever reading it is."""
    for poll in range(8):
        begin = 150.0 + poll / 6.0
        run = VirtualRun(mod, monkeypatch, lambda m: probe_curve(m, dip=False)
                         - (low if begin <= m < begin + 0.17 else 0.0))
        assert run.wait_base() == "warming confirmed"
        assert 5.0 <= run.ppms_min - WARM_MIN <= 6.5, (poll, run.ppms_min)


@all_siblings
@pytest.mark.parametrize("off_k", [-40.0, 45.0])
@pytest.mark.parametrize("then", ["thermometer lost", "0 K", "E4980A lost", "paused"])
@pytest.mark.parametrize("freqs", [1, 3])
def test_tscan_wrong_readings_and_then_none(
        mod, monkeypatch, tmp_path, off_k, then, freqs):
    """A false fall followed by 32 min without a reading: time in which
    nothing was read does not confirm that the PPMS is cooling."""
    for wrong in (1.0, 1.5, 2.0):
        a = 300.0 + wrong + (0.0 if off_k < 0 else 1.5)
        b = a + 32.0

        def curve(m):
            if then == "0 K" and a <= m < b:
                return 0.0
            return probe_curve(m) + (off_k if 300 <= m < 300 + wrong else 0.0)
        run = VirtualRun(mod, monkeypatch, curve, pica_late_min=186)
        run.gui.cfg["tscan_freqs"] = [1000.0 * (n + 1) for n in range(freqs)]
        if then == "thermometer lost":
            run.dead.append((a, b))
        if then == "paused":
            run.at(a, lambda: setattr(run.gui, "_paused", True))
            run.at(b, lambda: setattr(run.gui, "_paused", False))
        run.at(700, lambda: setattr(run.gui, "is_running", False))
        folder = tmp_path / str(wrong)
        folder.mkdir()
        assert run.tscan(folder, [(a, b)] if then == "E4980A lost" else None) \
            == "complete (cooling confirmed)"
        assert 503 <= run.ppms_min <= 506, (wrong, run.ppms_min)


@all_siblings
def test_tscan_fall_rule_needs_a_warm_up_first(mod, monkeypatch, tmp_path):
    """Started while the probe still cools (Skip Phase, or the 2x ceiling):
    the end of the cooldown is not the end of the run. Nor are glitches."""
    def curve(minute):
        if 300 < minute < 301:
            return 0.0
        return probe_curve(minute) - (15.0 if 330 < minute < 332 else 0.0)
    run = VirtualRun(mod, monkeypatch, curve, pica_late_min=20)
    run.at(700, lambda: setattr(run.gui, "is_running", False))
    assert run.tscan(tmp_path) == "complete (cooling confirmed)"
    assert 503 <= run.ppms_min <= 505, run.ppms_min


def protocol_curve(idle_min=0.0, idle=None, warm_after=(180.0, 240.0),
                   start=300.0, top=310.0, cool=3.0, warm_rate=1.0,
                   base=20.0):
    """Probe curve of a whole PPMS sequence, one warm-up per cooldown, and
    per run the minutes (cooling starts, warming starts, top hold ends)."""
    x, y, marks, t, T0 = [], [], [], idle_min, start
    for wait in list(warm_after) + [None]:
        cold = t + (T0 - 30.0) / cool
        cx = [t, cold, cold + 14, cold + 32, cold + 75]
        cy = [T0, 30.0, max(3.0, base - 6.0), base + 3.4, base + 1.0]
        if wait is None:
            x, y = x + cx, y + cy
            break
        warm = t + wait
        at_warm = float(np.interp(warm, cx + [cold + 110], cy + [base + 0.4]))
        kept = [(a, b) for a, b in zip(cx, cy) if a < warm]
        up = warm + (top - at_warm) / warm_rate
        x += [a for a, _ in kept] + [warm, up, up + 30]
        y += [b for _, b in kept] + [at_warm, top, top]
        marks.append((t, warm, up + 30))
        t, T0 = up + 30, top

    def curve(minute):
        if minute < idle_min and idle is not None:
            return idle(minute)
        return float(np.interp(minute, x, y))
    return curve, marks


def run_chain(mod, monkeypatch, tmp_path, curve, marks, late=0.0, dead=(),
              paused=None, top=310.0):
    """The whole chain of cooldown waits and Tscans: each Tscan must end
    with the warm-up of its own run. Returns per run (wait outcome,
    minutes from the real warm-up to the Tscan start, end minute)."""
    run = VirtualRun(mod, monkeypatch, curve, pica_late_min=late)
    run.gui.cfg["top_temp"] = top
    run.dead += list(dead)
    if paused:
        run.at(paused[0], lambda: setattr(run.gui, "_paused", True))
        run.at(paused[1], lambda: setattr(run.gui, "_paused", False))
    run.at(marks[-1][2] + 400, lambda: setattr(run.gui, "is_running", False))
    seen, last_end = [], float("-inf")
    for n, (cool, warm, top_end) in enumerate(marks):
        waited = run.wait_base(expected_min=warm - cool, idx=2 * n)
        began = run.ppms_min
        ended = run.tscan(tmp_path)
        seen.append((waited, round(began - warm, 1), run.ppms_min))
        assert last_end < began < top_end, (seen, marks)
        assert ended == "complete (cooling confirmed)", (seen, marks)
        next_warm = (marks + [(0, top_end + 90, 0)])[n + 1][1]
        assert top_end <= run.ppms_min < next_warm, (seen, marks)
        last_end = top_end
    return seen


def assert_seen(seen, *latest):
    """Every wait ended after the real warm-up began (never on the
    rebound) and at most so many minutes later."""
    assert [s[0] for s in seen] == ["warming confirmed"] * len(seen), seen
    assert all(2 <= s[1] <= most for s, most in zip(seen, latest)), seen


@all_siblings
@pytest.mark.parametrize("idle_min", [60, 120, 170, 240])
def test_chain_probe_drifting_before_the_ppms_starts(
        mod, monkeypatch, tmp_path, idle_min):
    """PICA armed up to 4 h early; the idle probe goes 306 -> 297.5 ->
    300.3 K. That drift is neither a cooldown nor a warm-up."""
    curve, marks = protocol_curve(
        idle_min, start=300.3, idle=lambda m: float(np.interp(
            m, [0, 40, 100], [306.0, 297.5, 300.3])))
    seen = run_chain(mod, monkeypatch, tmp_path, curve, marks)
    if idle_min == 240:          # 2 x 3 h after Start is up at base already
        assert seen[0][0] == "fallback (time ceiling)" and seen[0][1] > -65
        seen = seen[1:]
    assert_seen(seen, 7, 7)


@all_siblings
@pytest.mark.parametrize("idle", [
    lambda m: 300.0 + 2.5 * max(0.0, 1 - m / 30.0),
    lambda m: 300.0 + 2.5 * (20 < m < 40)])
@pytest.mark.parametrize("paused", [None, (30, 90)])
def test_chain_chamber_settling_before_the_ppms_starts(
        mod, monkeypatch, tmp_path, idle, paused):
    """PICA 60 min early, also with a Pause across the start of cooling."""
    curve, marks = protocol_curve(60, idle=idle)
    assert_seen(run_chain(mod, monkeypatch, tmp_path, curve, marks,
                          paused=paused), 7, 7)


@all_siblings
@pytest.mark.parametrize("late", [-30, 0, 45, 60, 85])
@pytest.mark.parametrize("start,top", [(300, 310), (330, 310), (100, 310),
                                       (300, 250)])
def test_chain_any_start_temperature(
        mod, monkeypatch, tmp_path, late, start, top):
    """The first cooldown may begin above or far below the top T."""
    curve, marks = protocol_curve(start=float(start), top=float(top))
    assert_seen(run_chain(mod, monkeypatch, tmp_path, curve, marks,
                          late=late, top=float(top)), 7, 7)


@all_siblings
@pytest.mark.parametrize("kw,latest", [
    (dict(warm_after=(60, 240), start=100.0), (22, 7)),
    (dict(warm_after=(200, 220), cool=1.5), (22, 22)),
    (dict(warm_after=(200, 200), cool=2.0), (12, 12)),
    (dict(warm_after=(180, 180), cool=2.0), (22, 22)),
    (dict(warm_after=(180, 120)), (7, 22)),
    (dict(warm_after=(180, 150)), (7, 12))])
def test_chain_short_time_at_base(
        mod, monkeypatch, tmp_path, kw, latest):
    """Warm-up during the dip or the rebound, or soon after: seen above
    30 K at the latest, never before it began."""
    curve, marks = protocol_curve(**kw)
    assert_seen(run_chain(mod, monkeypatch, tmp_path, curve, marks), *latest)


@all_siblings
def test_chain_plan_too_short_to_get_cold(mod, monkeypatch, tmp_path):
    """1.5 K/min in 3 h stops just above 30 K, and 1 h from 300 K already
    turns at 120 K. The 2x ceiling ends the wait and every run keeps its
    own label."""
    curve, marks = protocol_curve(warm_after=(178, 240), cool=1.5)
    seen = run_chain(mod, monkeypatch, tmp_path, curve, marks)
    assert seen[0][0] == "fallback (time ceiling)"
    assert_seen(seen[1:], 12)
    x = [0, 60, 250, 280]
    y = [300, 120, 310, 310]
    late_part = protocol_curve(280, warm_after=(240,), start=310.0)
    marks = [(0, 60, 280)] + late_part[1]
    seen = run_chain(
        mod, monkeypatch, tmp_path,
        lambda m: float(np.interp(m, x, y)) if m < 280 else late_part[0](m),
        marks)
    assert seen[0][0] == "fallback (time ceiling)"
    assert_seen(seen[1:], 7)


@all_siblings
@pytest.mark.parametrize("base", [5.0, 10.0, 20.0])
@pytest.mark.parametrize("warm_rate", [0.5, 1.0])
def test_chain_pica_late_with_other_bases_and_rates(
        mod, monkeypatch, tmp_path, base, warm_rate):
    curve, marks = protocol_curve(base=base, warm_rate=warm_rate)
    assert_seen(run_chain(mod, monkeypatch, tmp_path, curve, marks,
                          late=60), 10, 10)


@all_siblings
@pytest.mark.parametrize("top,at,off_k,minutes", [
    (310, 130, -40, 4), (310, 130, -40, 15), (310, 130, -35, 15),
    (310, 130, 45, 1), (310, 130, 45, 4), (310, 130, 120, 2),
    (60, 28, -25, 4), (60, 10, 15, 2)])
def test_chain_sensor_fault_in_the_warm_up(
        mod, monkeypatch, tmp_path, top, at, off_k, minutes):
    """A few minutes of wrong readings (150 K, and in a scan to only 60 K)
    do not end the Tscan, and a false maximum does not end it later."""
    curve, marks = protocol_curve(top=float(top))
    at += marks[0][1]
    seen = run_chain(
        mod, monkeypatch, tmp_path,
        lambda m: curve(m) + (off_k if at < m < at + minutes else 0.0),
        marks, top=float(top))
    assert seen[0][2] <= marks[0][2] + 8, (seen, marks)


@all_siblings
@pytest.mark.parametrize("top,dead", [
    (310, (-60, 20)), (310, (-60, 45)), (310, (-60, 100)),
    (310, (-60, 135)), (310, (-20, 100)), (60, (-37, 5))])
def test_chain_thermometer_lost_over_the_first_top(
        mod, monkeypatch, tmp_path, top, dead):
    """Back while cooling, in the dip or at base: Run 2 keeps its own
    label and starts with its own warm-up."""
    curve, marks = protocol_curve(top=float(top))
    end = marks[0][2]
    seen = run_chain(mod, monkeypatch, tmp_path, curve, marks,
                     dead=[(end + dead[0], end + dead[1])], top=float(top))
    assert_seen(seen, 7, 7)


@all_siblings
@pytest.mark.parametrize("late", [0, 45, 60, 85, 130])
def test_late_start_keeps_the_first_cold_setpoint(mod, monkeypatch, late):
    """Final cooldown, then Fscan steps 25 / 35 / 50 K at 0.5 K/min with
    60 min each. The 25 K step never leaves the base region. It is lost
    only if PICA first sees the probe cold less than 1 h before it."""
    x, y, warm = [], [], WARM_MIN
    T0 = 20.4
    for setpoint in (25.0, 35.0, 50.0):
        warm += (setpoint - T0) / 0.5
        x += [warm, warm + 60]
        y += [setpoint, setpoint]
        warm, T0 = warm + 60, setpoint

    def curve(minute):
        if minute <= WARM_MIN:
            return probe_curve(minute)
        return float(np.interp(minute, [WARM_MIN] + x, [20.4] + y))
    run = VirtualRun(mod, monkeypatch, curve, pica_late_min=late)
    assert run.wait_base() == "warming confirmed"
    first = x[0] if late < 120 else x[2]
    assert WARM_MIN < run.ppms_min < first + 5, run.ppms_min


# ------------------------------------------------------------------
# Locked files (open in Excel): every file keeps its own waiting rows
# ------------------------------------------------------------------
class LockedFiles:
    """The real writing methods; paths in `locked` refuse every write, and
    every change of name, the way Excel does. Reading still works."""

    def __init__(self, mod, monkeypatch, folder):
        gui = self.gui = object.__new__(mod.PPMSMasterGUI)
        self.mod, self.locked, self.folder = mod, set(), str(folder)
        gui._pending_rows, gui._write_error_logged = {}, False
        self.msgs = []
        gui._put_gui_msg = lambda kind, **kw: self.msgs.append(
            kw.get("text", kind))
        gui.save_dir = gui.fscan_dir = self.folder
        gui.lcr_params = {"sample_name": "SimSample"}

        def guarded_open(path, mode="r", **kw):
            if path in self.locked and "r" not in mode:
                raise PermissionError(13, "Permission denied", path)
            return open(path, mode, **kw)
        monkeypatch.setattr(mod, "open", guarded_open, raising=False)

    def path(self, name):
        return os.path.join(self.folder, name)

    def text(self, name):
        with open(self.path(name), encoding="utf-8") as fh:
            return fh.read()

    def names(self):
        return sorted(os.listdir(self.folder))


@all_siblings
def test_one_locked_file_holds_back_only_its_own_rows(
        mod, monkeypatch, tmp_path):
    lf = LockedFiles(mod, monkeypatch, tmp_path)
    log, data = lf.path("TempLog.csv"), lf.path("Run-1000Hz.txt")
    lf.gui._write_or_buffer(log, "t0\n")
    lf.locked.add(log)
    for n in range(1, 4):
        lf.gui._write_or_buffer(log, f"t{n}\n")
        lf.gui._write_or_buffer(data, f"d{n}\n")
    assert lf.text("Run-1000Hz.txt") == "d1\nd2\nd3\n"
    assert lf.text("TempLog.csv") == "t0\n"
    assert sum("WRITE ERROR" in s for s in lf.msgs) == 1, lf.msgs
    lf.locked.clear()                          # Excel closed
    lf.gui._write_or_buffer(data, "d4\n")
    assert lf.text("TempLog.csv") == "t0\nt1\nt2\nt3\n"
    assert lf.text("Run-1000Hz.txt") == "d1\nd2\nd3\nd4\n"
    assert not lf.gui._pending_rows
    lf.gui._close_data_file()
    assert lf.msgs[-1] == "All data rows are on disk."
    assert lf.names() == ["Run-1000Hz.txt", "TempLog.csv"]


@all_siblings
def test_rows_of_a_file_still_locked_at_the_end_are_rescued(
        mod, monkeypatch, tmp_path):
    lf = LockedFiles(mod, monkeypatch, tmp_path)
    log = lf.path("TempLog.csv")
    lf.gui._write_or_buffer(log, "Timestamp,T_K\n")
    lf.gui._write_or_buffer(log, "t0\n")
    lf.locked.add(log)
    lf.gui._write_or_buffer(log, "t1\n")
    lf.gui._write_or_buffer(log, "t2\n")
    lf.gui._close_data_file()
    rescued = [n for n in lf.names() if n.startswith("TempLog_RESCUED_")]
    assert len(rescued) == 1 and rescued[0].endswith(".csv"), lf.names()
    assert lf.text("TempLog.csv") == "Timestamp,T_K\nt0\n"
    assert lf.text(rescued[0]) == "Timestamp,T_K\nt1\nt2\n"   # with header
    assert "Its last 2 row(s) are in " + rescued[0] in lf.msgs[-1], lf.msgs


@all_siblings
def test_a_failed_sync_to_disk_does_not_write_a_row_twice(
        mod, monkeypatch, tmp_path):
    lf = LockedFiles(mod, monkeypatch, tmp_path)

    def no_sync(fd):
        raise OSError(5, "network share")
    monkeypatch.setattr(mod.os, "fsync", no_sync)
    lf.gui._write_or_buffer(lf.path("TempLog.csv"), "t1\n")
    lf.gui._write_or_buffer(lf.path("TempLog.csv"), "t2\n")
    assert lf.text("TempLog.csv") == "t1\nt2\n"


@all_siblings
def test_half_written_row_is_taken_back(mod, monkeypatch, tmp_path):
    """Disk full in the middle of a row: no half row, nothing twice."""
    lf = LockedFiles(mod, monkeypatch, tmp_path)
    log, room = lf.path("TempLog.csv"), [12]
    real_open = mod.open

    class SmallDisk:
        def __init__(self, fh):
            self.fh = fh

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.fh.close()

        def __getattr__(self, name):
            return getattr(self.fh, name)

        def write(self, data):
            part = data[:max(0, room[0])]
            room[0] -= len(part)
            done = self.fh.write(part)
            self.fh.flush()
            if len(part) < len(data) and not part:
                raise OSError(28, "No space left on device")
            return done
    monkeypatch.setattr(mod, "open", lambda path, mode="r", **kw: (
        SmallDisk(real_open(path, mode, **kw)) if "a" in mode
        else real_open(path, mode, **kw)))
    lf.gui._write_or_buffer(log, "row1-abc\n")
    lf.gui._write_or_buffer(log, "row2-abc\n")
    assert lf.text("TempLog.csv") == "row1-abc\n"
    room[0] = 999
    lf.gui._write_or_buffer(log, "row3-abc\n")
    assert lf.text("TempLog.csv") == "row1-abc\nrow2-abc\nrow3-abc\n"


@all_siblings
def test_waiting_rows_do_not_slow_down_every_write(
        mod, monkeypatch, tmp_path):
    """A night with one file open in Excel: the rows are not joined again
    for each write while that file cannot even be opened."""
    lf = LockedFiles(mod, monkeypatch, tmp_path)
    log = lf.path("TempLog.csv")
    lf.locked.add(log)
    lf.gui._write_or_buffer(log, "t\n")
    tried = []
    lf.gui._durable_append = lambda path, text: tried.append(path)
    for n in range(20):
        lf.gui._write_or_buffer(log, "t\n")
        lf.gui._write_or_buffer(lf.path("Run-1000Hz.txt"), "d\n")
    assert log not in tried and len(tried) == 20


@all_siblings
def test_failed_finalize_leaves_no_tmp_file(mod, monkeypatch, tmp_path):
    lf = LockedFiles(mod, monkeypatch, tmp_path)
    name = "SimSample_60p20K_20261225_120000_FreqScan.txt"
    lf.gui._write_or_buffer(lf.path(name), SCAN_HEAD + "1000\t1\n")

    def refuse(a, b):
        raise PermissionError(13, "Permission denied", b)
    monkeypatch.setattr(mod.os, "replace", refuse)
    assert lf.gui._finalize_scan_header(
        lf.path(name), 60.0, [60.0], "20261225_120000") is None
    assert lf.names() == [name]
    assert lf.text(name) == SCAN_HEAD + "1000\t1\n"


SCAN_HEAD = "# Sample: SimSample | T_set = 60.0 K\nFrequency\tQ\n"


@all_siblings
@pytest.mark.parametrize("closed_later", [True, False])
def test_locked_frequency_scan_is_never_split_without_a_header(
        mod, monkeypatch, tmp_path, closed_later):
    """The scan file is opened in Excel in the middle of the sweep."""
    lf = LockedFiles(mod, monkeypatch, tmp_path)
    name = "SimSample_60p20K_20261225_120000_FreqScan.txt"
    scan = lf.path(name)
    lf.gui._write_or_buffer(scan, SCAN_HEAD)
    lf.gui._write_or_buffer(scan, "1000\t1\n")
    lf.locked.add(scan)
    lf.gui._write_or_buffer(scan, "2000\t2\n")
    assert lf.gui._finalize_scan_header(
        scan, 60.0, [60.0, 60.1], "20261225_120000") is None
    assert lf.names() == [name], "the scan was split"
    assert any("locked" in s and "60.0500 K" in s for s in lf.msgs), lf.msgs
    if closed_later:
        lf.locked.clear()
        lf.gui._close_data_file()
        assert lf.names() == [name]
        assert lf.text(name) == SCAN_HEAD + "1000\t1\n2000\t2\n"
        return
    lf.gui._close_data_file()
    rescued = [n for n in lf.names() if "_RESCUED_" in n]
    assert len(rescued) == 1, lf.names()
    lines = lf.text(rescued[0]).splitlines()
    assert lines == SCAN_HEAD.splitlines() + ["2000\t2"]


@all_siblings
def test_other_locked_file_does_not_split_a_frequency_scan(
        mod, monkeypatch, tmp_path):
    lf = LockedFiles(mod, monkeypatch, tmp_path)
    log = lf.path("TempLog.csv")
    lf.gui._write_or_buffer(log, "t0\n")
    lf.locked.add(log)
    lf.gui._write_or_buffer(log, "t1\n")
    scan = lf.path("SimSample_60p20K_20261225_120000_FreqScan.txt")
    lf.gui._write_or_buffer(scan, SCAN_HEAD)
    lf.gui._write_or_buffer(scan, "1000\t1\n")
    lf.gui._write_or_buffer(scan, "2000\t2\n")
    final = lf.gui._finalize_scan_header(
        scan, 60.0, [60.0, 60.1], "20261225_120000")
    assert final == "SimSample_60p05K_20261225_120000_FreqScan.txt"
    lf.locked.clear()
    lf.gui._close_data_file()
    assert lf.names() == [final, "TempLog.csv"]
    lines = lf.text(final).splitlines()
    assert lines[1].startswith("# T_sample_median")
    assert lines[3:] == ["1000\t1", "2000\t2"]


if __name__ == "__main__":
    for _name in ("test_full_protocol_simulation",
                  "test_wait_base_fallback_ceiling_fires",
                  "test_wait_base_fallback_off_never_fires",
                  "test_wait_base_detection_wins_over_fallback",
                  "test_skip_freq_only_arms_inside_fscan_step",
                  "test_skip_freq_abandons_stability_wait",
                  "test_cooling_dump_lcr_error_never_blocks_wait_base",
                  "test_cooling_dump_paused_takes_no_lcr_measurements",
                  "test_cooling_dump_agnostic_plateau_wait",
                  "test_cooling_dump_rerun_never_overwrites",
                  "test_cooling_dump_folder_error_throttles_and_recovers_cleanly",
                  "test_cooling_dump_lcr_recovery_clear_and_edge_cases"):
        globals()[_name]()
        print(f"PASS  {_name}")
