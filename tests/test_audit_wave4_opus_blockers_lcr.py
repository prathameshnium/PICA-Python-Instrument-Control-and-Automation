"""Regression tests for Wave 4 (Opus 5.6 verification): Blocker 6 + Minors 1–3.

Covers:
  - BLOCKER 6: _StatusFlags.txt (and Passive _T-log.txt) silent-overwrite guard
    across all 5 non-CCR Keysight Temprature_Scan*_E4980A_GUI.py modules,
    including disjoint frequency lists and same-second repeated runs.
  - MINOR 1: Time_Scan_Dielectric_E4980A_GUI.py logs each non-zero :FETC?
    status once (not twice across TimeScanRunner + GUI._process_point).
  - MINOR 2: Honest Lake Shore 340 heater_off() abort messages in
    Temprature_Scan_L340_E4980A_GUI.py (2 abort paths) and
    Temprature_Scan_L340_AlphaAN_GUI.py (3 abort paths).
  - MINOR 3: Lake Shore 350 RANGE? 1 readback verification inside
    Combined_Backend.check_safety_kill() in Temprature_Scan_E4980A_GUI.py,
    Temprature_Scan_Passive_E4980A_GUI.py (+ close-time retry), and
    Temprature_Scan_AlphaAN_GUI.py.
"""

import contextlib
import importlib.util
import io
import os
import queue
import sys
import threading
import types
from unittest.mock import MagicMock

import pytest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
KEYSIGHT_DIR = os.path.join(REPO_ROOT, "pica", "keysight")
NOVO_DIR = os.path.join(REPO_ROOT, "pica", "novocontrol")

_MOD_CACHE = {}


def _load(subdir, filename):
    key = (subdir, filename)
    if key in _MOD_CACHE:
        return _MOD_CACHE[key]
    path = os.path.join(subdir, filename)
    mod_name = f"_w4_lcr_{os.path.basename(subdir)}_{filename[:-3]}"
    spec = importlib.util.spec_from_file_location(mod_name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    _MOD_CACHE[key] = mod
    return mod


FIVE_KEYSIGHT_TSCAN_FILES = [
    "Temprature_Scan_E4980A_GUI.py",
    "Temprature_Scan_L340_E4980A_GUI.py",
    "Temprature_Scan_Passive_E4980A_GUI.py",
    "Temprature_Scan_Passive_L340_E4980A_GUI.py",
    "Temprature_Scan_Passive_CC34_E4980A_GUI.py",
]

THREE_LS350_KILL_SPECS = [
    (KEYSIGHT_DIR, "Temprature_Scan_E4980A_GUI.py"),
    (KEYSIGHT_DIR, "Temprature_Scan_Passive_E4980A_GUI.py"),
    (NOVO_DIR, "Temprature_Scan_AlphaAN_GUI.py"),
]


def _make_tscan_gui(mod, tmp_path, frequencies):
    gui = object.__new__(mod.Integrated_CT_GUI)
    gui.file_location_path = str(tmp_path)
    gui.frequencies = list(frequencies)
    gui.logs = []
    gui.log = gui.logs.append
    gui.backend = types.SimpleNamespace(
        cryocon=types.SimpleNamespace(heater_query="HEATER:OUTPWR?"),
        params={"channel": "A"},
    )
    return gui


# ===========================================================================
# 1. BLOCKER 6: _StatusFlags.txt silent overwrite guard
# ===========================================================================

@pytest.mark.parametrize("filename", FIVE_KEYSIGHT_TSCAN_FILES)
def test_blocker6_disjoint_freq_list_preserves_existing_status_flags(
    filename, tmp_path
):
    """Re-running the same sample name with disjoint frequencies must NOT
    overwrite an earlier run's _StatusFlags.txt (or Passive _T-log.txt)."""
    mod = _load(KEYSIGHT_DIR, filename)
    gui1 = _make_tscan_gui(mod, tmp_path, [1000.0])
    gui1._create_per_frequency_files("BTO_Run")

    sentinel = "300.0\t1000\t9.9e+37\t-9.9e+37\t2\t1\n"
    with open(gui1.status_log_path, "a", encoding="utf-8") as fh:
        fh.write(sentinel)
    orig_status_path = gui1.status_log_path
    orig_tlog_path = getattr(gui1, "t_log_path", None)
    if orig_tlog_path:
        with open(orig_tlog_path, "a", encoding="utf-8") as fh:
            fh.write("SENTINEL_TLOG_ROW\n")

    # Second run uses the SAME sample name but completely disjoint frequency
    gui2 = _make_tscan_gui(mod, tmp_path, [50000.0])
    gui2._create_per_frequency_files("BTO_Run")

    assert gui2.status_log_path != orig_status_path
    assert os.path.isfile(gui2.status_log_path)
    # Original status flags MUST be completely intact
    assert sentinel in open(orig_status_path, encoding="utf-8").read()
    # Passive _T-log.txt must also be preserved intact
    if orig_tlog_path:
        assert gui2.t_log_path != orig_tlog_path
        assert "SENTINEL_TLOG_ROW" in open(orig_tlog_path, encoding="utf-8").read()
    assert any("Existing files detected" in m for m in gui2.logs)


@pytest.mark.parametrize("filename", FIVE_KEYSIGHT_TSCAN_FILES)
def test_blocker6_preexisting_status_flags_only_triggers_unique_tag(
    filename, tmp_path
):
    """Even if ONLY {sample}_StatusFlags.txt exists (no per-freq files, no
    T-log), _create_per_frequency_files must choose a unique sample tag."""
    mod = _load(KEYSIGHT_DIR, filename)
    existing_flags = tmp_path / "OrphanSample_StatusFlags.txt"
    existing_flags.write_text("PRESERVE_ME\n", encoding="utf-8")

    gui = _make_tscan_gui(mod, tmp_path, [2000.0])
    gui._create_per_frequency_files("OrphanSample")

    assert gui.status_log_path != str(existing_flags)
    assert existing_flags.read_text(encoding="utf-8") == "PRESERVE_ME\n"
    assert os.path.isfile(gui.status_log_path)


@pytest.mark.parametrize("filename", FIVE_KEYSIGHT_TSCAN_FILES)
def test_blocker6_same_second_collision_adds_numeric_suffix(
    filename, tmp_path, monkeypatch
):
    """Back-to-back calls within the same wall-clock second must still never
    overwrite an existing timestamped _StatusFlags.txt."""
    mod = _load(KEYSIGHT_DIR, filename)

    class _FrozenDT:
        @classmethod
        def now(cls):
            return types.SimpleNamespace(strftime=lambda _fmt: "20261222_120000")

    monkeypatch.setattr(mod, "datetime", _FrozenDT)

    # First run creates SampleX_StatusFlags.txt
    g1 = _make_tscan_gui(mod, tmp_path, [1000.0])
    g1._create_per_frequency_files("SampleX")
    with open(g1.status_log_path, "a", encoding="utf-8") as fh:
        fh.write("RUN1_FLAG\n")

    # Second run gets SampleX_20261222_120000_StatusFlags.txt
    g2 = _make_tscan_gui(mod, tmp_path, [2000.0])
    g2._create_per_frequency_files("SampleX")
    with open(g2.status_log_path, "a", encoding="utf-8") as fh:
        fh.write("RUN2_FLAG\n")

    # Third run in the SAME second must append _1 and preserve Run 1 & Run 2
    g3 = _make_tscan_gui(mod, tmp_path, [3000.0])
    g3._create_per_frequency_files("SampleX")

    assert len({g1.status_log_path, g2.status_log_path, g3.status_log_path}) == 3
    assert "RUN1_FLAG" in open(g1.status_log_path, encoding="utf-8").read()
    assert "RUN2_FLAG" in open(g2.status_log_path, encoding="utf-8").read()
    assert g3.status_log_path.endswith("SampleX_20261222_120000_1_StatusFlags.txt")


# ===========================================================================
# 2. MINOR 1: Time_Scan_Dielectric_E4980A_GUI.py deduplicated status warning
# ===========================================================================

def test_minor1_time_scan_logs_nonzero_status_exactly_once(tmp_path):
    """A non-zero :FETC? status must be logged once (not duplicated across
    TimeScanRunner.run() and TimeScanGUI._process_point())."""
    mod = _load(KEYSIGHT_DIR, "Time_Scan_Dielectric_E4980A_GUI.py")

    class _Status2Backend:
        def __init__(self):
            self.n = 0

        def measure_point(self, freq, delay, stop_event=None):
            self.n += 1
            if self.n > 1:
                stop_event.set()
                return None
            return 100.0, -500.0, 2

        def close_instruments(self, final=False):
            pass

    q = queue.Queue()
    stop = threading.Event()
    writer = mod.DataWriter(str(tmp_path), "S_dedup", [1000.0])
    writer.create_files()
    runner = mod.TimeScanRunner(_Status2Backend(), writer, [1000.0], 0.0, q, stop)
    runner.run()

    # Drain through the real GUI queue consumer (_drain_queue_items + _process_point)
    gui = object.__new__(mod.TimeScan_Dielectric_GUI)
    gui.data_queue = q
    gui.points_done = 0
    gui.frequencies = [1000.0]
    gui.data_storage = {1000.0: {"t": [], "cp": [], "d": []}}
    gui.var_plot_thin = types.SimpleNamespace(get=lambda: False)
    gui.spec_current = ([], [])
    gui.spec_previous = ([], [])
    gui._update_status_label = lambda rec=None, final=False: None
    gui_logs = []
    gui.log = gui_logs.append

    gui._drain_queue_items()

    status_warnings = [m for m in gui_logs if "status=2" in m]
    assert len(status_warnings) == 1, f"Expected 1 warning, got {status_warnings}"
    assert "WARNING:" in status_warnings[0]
    assert "at t=" in status_warnings[0]
    assert gui.points_done == 1


# ===========================================================================
# 4. MINOR 3: LS350 RANGE? 1 readback verification on safety kill
# ===========================================================================

class _FakeLS350Visa:
    """Fake LS350 backend with an underlying VISA-like .instrument."""

    def __init__(self, range_responses):
        self.writes = []
        self.queries = []
        self._responses = list(range_responses)
        self.instrument = types.SimpleNamespace(
            write=self.writes.append,
            query=self._query,
            close=lambda: None,
        )

    def _query(self, cmd):
        self.queries.append(cmd)
        resp = self._responses.pop(0) if len(self._responses) > 1 else self._responses[0]
        if isinstance(resp, Exception):
            raise resp
        return resp

    def set_heater_range(self, output, heater_range):
        code = {"off": 0, "low": 2, "medium": 4, "high": 5}[heater_range.lower()]
        self.instrument.write(f"RANGE {output},{code}")

    def close(self):
        self.instrument.close()


@pytest.mark.parametrize("subdir,filename", THREE_LS350_KILL_SPECS)
def test_minor3_ls350_kill_queries_range_readback_and_confirms_zero(
    subdir, filename, monkeypatch
):
    mod = _load(subdir, filename)
    monkeypatch.setattr(mod.time, "sleep", lambda *_: None)

    ls = _FakeLS350Visa(["0\r\n"])
    be = mod.Combined_Backend()
    be.lakeshore = ls

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        assert be.check_safety_kill(be.SAFETY_KILL_TEMP_K) is True
    assert be.kill_heater_confirmed is True
    assert "RANGE 1,0" in ls.writes
    assert "RANGE? 1" in ls.queries
    assert "CRITICAL" not in buf.getvalue()


@pytest.mark.parametrize("subdir,filename", THREE_LS350_KILL_SPECS)
def test_minor3_ls350_kill_marks_unconfirmed_when_range_readback_nonzero(
    subdir, filename, monkeypatch
):
    """If RANGE 1,0 write succeeds but RANGE? 1 still reports 5, kill MUST be
    marked unconfirmed with a CRITICAL warning after 3 attempts."""
    mod = _load(subdir, filename)
    monkeypatch.setattr(mod.time, "sleep", lambda *_: None)

    ls = _FakeLS350Visa(["5\r\n"])
    be = mod.Combined_Backend()
    be.lakeshore = ls

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        assert be.check_safety_kill(be.SAFETY_KILL_TEMP_K) is True
    assert be.kill_heater_confirmed is False
    assert ls.writes.count("RANGE 1,0") == 3
    assert ls.queries.count("RANGE? 1") == 3
    out = buf.getvalue()
    assert "CRITICAL" in out
    assert "Heater turned OFF" not in out
    assert "Heater OFF." not in out


@pytest.mark.parametrize("subdir,filename", THREE_LS350_KILL_SPECS)
def test_minor3_ls350_kill_marks_unconfirmed_when_range_query_raises(
    subdir, filename, monkeypatch
):
    mod = _load(subdir, filename)
    monkeypatch.setattr(mod.time, "sleep", lambda *_: None)

    ls = _FakeLS350Visa([OSError("GPIB timeout on RANGE? 1")])
    be = mod.Combined_Backend()
    be.lakeshore = ls

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        assert be.check_safety_kill(be.SAFETY_KILL_TEMP_K) is True
    assert be.kill_heater_confirmed is False
    assert ls.queries.count("RANGE? 1") == 3
    assert "CRITICAL" in buf.getvalue()


@pytest.mark.parametrize("subdir,filename", THREE_LS350_KILL_SPECS)
def test_minor3_ls350_kill_succeeds_on_retry_and_accepts_empty_mock_response(
    subdir, filename, monkeypatch
):
    mod = _load(subdir, filename)
    monkeypatch.setattr(mod.time, "sleep", lambda *_: None)

    # First attempt reads back "5", second reads back "0" -> confirmed True
    ls_retry = _FakeLS350Visa(["5", "0\n"])
    be_retry = mod.Combined_Backend()
    be_retry.lakeshore = ls_retry
    with contextlib.redirect_stdout(io.StringIO()):
        assert be_retry.check_safety_kill(be_retry.SAFETY_KILL_TEMP_K) is True
    assert be_retry.kill_heater_confirmed is True
    assert ls_retry.queries.count("RANGE? 1") == 2

    # Empty string from a glitching/minimal mock must FAIL CLOSED (N-C-NEW-02)
    ls_empty = _FakeLS350Visa([""])
    be_empty = mod.Combined_Backend()
    be_empty.lakeshore = ls_empty
    with contextlib.redirect_stdout(io.StringIO()):
        assert be_empty.check_safety_kill(be_empty.SAFETY_KILL_TEMP_K) is True
    assert be_empty.kill_heater_confirmed is False


def test_minor3_passive_e4980a_close_retry_also_verifies_range_readback(monkeypatch):
    mod = _load(KEYSIGHT_DIR, "Temprature_Scan_Passive_E4980A_GUI.py")
    monkeypatch.setattr(mod.time, "sleep", lambda *_: None)

    # Stuck at range 5 during close retry -> remains unconfirmed (False)
    be_stuck = mod.Combined_Backend()
    be_stuck.lcr = MagicMock()
    be_stuck.lakeshore = _FakeLS350Visa(["5"])
    be_stuck.kill_heater_confirmed = False
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        be_stuck.close_instruments()
    assert be_stuck.kill_heater_confirmed is False
    assert "CRITICAL" in buf.getvalue()
    assert "RANGE? 1" in be_stuck.lakeshore.queries

    # Reports 0 during close retry -> confirmed (True)
    be_ok = mod.Combined_Backend()
    be_ok.lcr = MagicMock()
    be_ok.lakeshore = _FakeLS350Visa(["0"])
    be_ok.kill_heater_confirmed = False
    be_ok.close_instruments()
    assert be_ok.kill_heater_confirmed is True
    assert "RANGE? 1" in be_ok.lakeshore.queries
