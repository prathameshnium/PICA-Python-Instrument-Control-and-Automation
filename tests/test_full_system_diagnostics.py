"""Tests for Full System Diagnostics (guided all-in-one wizard):

    pica/utils/Diagnostics_Full_System_GUI.py

Covers:
  1. Read-only & self-contained architecture guards (no subprocess/shell-out,
     no registry/hardware writes, no pica.* cross-imports, atomic report writes).
  2. Sibling loader thread safety, cleanup on failure, and section sync
     (including fallback_sections == live DEEP_SECTIONS).
  3. Headless execution of all 5 steps, mid-step cancellation inside Steps 1–4,
     Step 4 snapshot diff only on individual re-run, and Step 5 VISA scan with
     silent/no_reply detection, protected addresses, probe_s, and cancellation.
  4. Summary aggregation (`complete` flag, `exported_at`, `sections_run` /
     `sections_not_run`), NaN/Inf -> null strict JSON, non-ASCII text, and
     failed atomic save leaving an existing file intact.
  5. Wizard state/lifecycle/safety (without needing PICA_REAL_WINDOWS=1):
     - Stop mid-sequence leaves unstarted steps pending (resumable)
     - Re-run + Stop preserves previously completed results; Skip disabled on
       completed steps
     - `--measurement-active`: unticks Step 1 `resources` and Step 3 `visa`,
       asks confirmation (default No) before single Step 5, and Run All keeps
       an existing completed VISA scan
     - ASRL untick asks confirmation (default No) and reverts if declined
     - Closing mid-scan hides window and waits for worker (`_wait_for_worker_and_destroy`)
     - Headline only updates for the active step
  6. Complete wiring across v1 & v2 launchers (including invoking the v1
     toolbar command & verifying `--measurement-active` forwarding in both v1
     and v2), Ctrl+F search queries, CLI registry, issue templates, and docs.

No hardware. Runnable as plain Python as well as under pytest:
    python tests/test_full_system_diagnostics.py
"""

import importlib.util
import inspect
import json
import os
import sys
import tempfile
import threading
import types
from unittest import mock

import pytest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

FULL_DIAG_PATH = os.path.join(
    REPO_ROOT, "pica", "utils", "Diagnostics_Full_System_GUI.py"
)


def _load(alias, path):
    spec = importlib.util.spec_from_file_location(alias, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[alias] = module
    spec.loader.exec_module(module)
    return module


fdiag = _load("pica_full_system_diagnostics_module", FULL_DIAG_PATH)
SOURCE = open(FULL_DIAG_PATH, encoding="utf-8").read()


# ===========================================================================
# 1. Read-only & self-contained safety guards
# ===========================================================================

def test_no_shell_out_or_system_modification():
    for banned in (
        "subprocess", "os.system", "os.popen", "Popen",
        "check_call", "check_output", "ShellExecute",
        "SetValue", "CreateKey", "DeleteKey", "KEY_WRITE",
        "StartService", "ControlService", "OpenSCManager",
    ):
        assert banned not in SOURCE, banned


def test_only_explicit_report_save_writes_files():
    writes = [
        line for line in SOURCE.splitlines()
        if ("open(" in line or "fdopen(" in line)
        and ('"w"' in line or "'w'" in line or '"a"' in line or "'a'" in line)
    ]
    assert len(writes) == 1, writes
    assert "_atomic_write_text" in SOURCE


def test_step_catalogue_covers_all_five_diagnostic_modules():
    assert len(fdiag.DIAGNOSTIC_STEPS) == 5
    files = [s["module_file"] for s in fdiag.DIAGNOSTIC_STEPS]
    assert files == [
        "Diagnostics_Python_Env_GUI.py",
        "Diagnostics_System_Info_GUI.py",
        "Diagnostics_Comms_Interfaces_GUI.py",
        "Diagnostics_Connected_Devices_GUI.py",
        "VISA_Instrument_Scanner_GUI.py",
    ]
    for filename in files:
        full = os.path.join(REPO_ROOT, "pica", "utils", filename)
        assert os.path.isfile(full), full


# ===========================================================================
# 2. Sibling loader & section discovery
# ===========================================================================

def test_load_sibling_module_caches_rejects_missing_and_cleans_up_on_error():
    cache = {}
    mod1 = fdiag.load_sibling_module("Diagnostics_Python_Env_GUI.py", cache=cache)
    mod2 = fdiag.load_sibling_module("Diagnostics_Python_Env_GUI.py", cache=cache)
    assert mod1 is mod2
    assert hasattr(mod1, "run_survey")
    assert hasattr(mod1, "DEEP_SECTIONS")

    with pytest.raises(FileNotFoundError):
        fdiag.load_sibling_module("NonExistent_Diagnostic_GUI.py", cache=cache)

    with tempfile.TemporaryDirectory() as tmpdir:
        bad = os.path.join(tmpdir, "Broken_Sibling.py")
        with open(bad, "w", encoding="utf-8") as fh:
            fh.write("raise RuntimeError('kaboom')\n")
        with pytest.raises(RuntimeError, match="kaboom"):
            fdiag.load_sibling_module("Broken_Sibling.py", script_dir=tmpdir, cache={})
        assert "_pica_full_diag_sibling_Broken_Sibling" not in sys.modules


def test_fallback_sections_match_live_sibling_deep_sections():
    """Guard against drift between fallback_sections and each sibling's DEEP_SECTIONS."""
    for step in fdiag.DIAGNOSTIC_STEPS:
        sid = step["id"]
        sections = fdiag.get_step_sections(sid)
        if step["kind"] == "visa_scan":
            assert sections == []
        else:
            sibling = fdiag.load_sibling_module(step["module_file"])
            assert list(step["fallback_sections"]) == list(sibling.DEEP_SECTIONS), sid
            assert sections == list(sibling.DEEP_SECTIONS), sid
            defaults = fdiag.get_default_step_options(sid)
            all_opts = fdiag.get_all_step_options(sid)
            assert defaults <= all_opts
            assert len(all_opts) == len(sections)


def test_measurement_active_defaults_untick_visa_enumeration():
    assert "resources" not in fdiag.get_default_step_options(
        "python_env", measurement_active=True
    )
    assert "resources" not in fdiag.get_all_step_options(
        "python_env", measurement_active=True
    )
    assert "visa" not in fdiag.get_default_step_options(
        "comms_interfaces", measurement_active=True
    )
    assert "visa" not in fdiag.get_all_step_options(
        "comms_interfaces", measurement_active=True
    )
    assert "visa" in fdiag.get_default_step_options(
        "comms_interfaces", measurement_active=False
    )


def test_missing_sibling_reports_clean_error_with_traceback():
    def broken_loader(filename):
        raise FileNotFoundError(f"missing {filename}")

    emitted = []
    res = fdiag.run_diagnostic_step(
        "python_env", emit=emitted.append, module_loader=broken_loader
    )
    assert res["status"] == "error"
    assert res["problems"]
    assert "missing" in res["problems"][0]
    assert "FileNotFoundError" in res["extra"].get("traceback", "")
    assert emitted and "missing" in emitted[0]


# ===========================================================================
# 3. Headless step execution (mocked engines + VISA fake RM + real smoke)
# ===========================================================================

def _make_fake_modules(visa_scan_result=None):
    """Build lightweight fake sibling modules for deterministic tests."""
    seen_calls = []

    def make_survey_mod(name, problems=(), warnings=(), sections=None):
        secs = sections or [
            ("s1", "Sec 1", "instant", True),
            ("s2", "Sec 2", "instant", False),
        ]

        def run_survey(selected, emit):
            seen_calls.append((name, sorted(selected)))
            emit(f"{name} header")
            emit(f"selected={sorted(selected)}")
            return list(problems), list(warnings)
        return types.SimpleNamespace(DEEP_SECTIONS=secs, run_survey=run_survey)

    def connected_survey(selected, emit, previous=None):
        seen_calls.append(("connected", sorted(selected), previous is not None))
        emit("Connected Devices header")
        if previous is None:
            emit("first run")
        else:
            emit("second run diff")
        return [], ["One FTDI note"], {"USB\\VID_0403\\1": "FTDI"}

    connected_mod = types.SimpleNamespace(
        DEEP_SECTIONS=[("usb", "USB", "instant", True)],
        run_survey=connected_survey,
    )

    real_visa_mod = fdiag.load_sibling_module("VISA_Instrument_Scanner_GUI.py")

    def fake_scan_instruments(**kwargs):
        seen_calls.append(("visa_scan", kwargs))
        prog = kwargs.get("progress")
        if callable(prog):
            prog({"type": "start", "total": 2, "secondary_skipped": 1, "protected": [10]})
            prog({
                "type": "row", "index": 1, "total": 2,
                "resource": "GPIB0::12::INSTR", "name": "Lakeshore 350",
                "status": "ok", "reply": "LSCI,MODEL350,123,1.0",
                "elapsed_ms": 14.2,
            })
            prog({
                "type": "row", "index": 2, "total": 2,
                "resource": "GPIB0::10::INSTR", "name": "-",
                "status": "skipped", "reply": "[protected]",
                "elapsed_ms": None,
            })
        if visa_scan_result is not None:
            return visa_scan_result
        return {
            "timestamp": "23 Dec 2026 02:30:00",
            "timestamp_iso": "2026-12-23T02:30:00",
            "elapsed_s": 0.12,
            "timeout_ms": kwargs.get("timeout_ms", 900),
            "skip_secondary": kwargs.get("skip_secondary", True),
            "skip_asrl": kwargs.get("skip_asrl", True),
            "secondary_skipped": 1,
            "asrl_skipped": 0,
            "protected_skipped": 1,
            "protected_addresses": [10],
            "cancelled": False,
            "resources": ["GPIB0::12::INSTR", "GPIB0::10::INSTR"],
            "detected": {"Lakeshore 350": "GPIB0::12::INSTR", "Keithley 2400": None},
            "unknown": {},
            "skipped": ["GPIB0::10::INSTR"],
            "skip_reason": {"GPIB0::10::INSTR": "protected GPIB 10"},
            "idns": {"GPIB0::12::INSTR": "LSCI,MODEL350,123,1.0"},
            "probe_s": {"GPIB0::12::INSTR": 0.0142},
            "rows": [
                {
                    "resource": "GPIB0::12::INSTR",
                    "name": "Lakeshore 350",
                    "status": "ok",
                    "reply": "LSCI,MODEL350,123,1.0",
                    "elapsed_ms": 14.2,
                    "is_needed": False,
                }
            ],
            "temperature": 295.4,
            "temp_units": "K",
            "temp_source": "Lakeshore 350",
            "pressure": None,
            "pressure_units": None,
            "pressure_source": None,
            "pressure_error": None,
            "error": None,
        }

    visa_mod = types.SimpleNamespace(
        scan_instruments=fake_scan_instruments,
        format_scan_table=real_visa_mod.format_scan_table,
        load_protected_addresses=lambda: {10},
    )

    mapping = {
        "Diagnostics_Python_Env_GUI.py": make_survey_mod(
            "python_env", problems=["PyMeasure missing"]
        ),
        "Diagnostics_System_Info_GUI.py": make_survey_mod(
            "system_info", warnings=["No NI-488.2 key"]
        ),
        "Diagnostics_Comms_Interfaces_GUI.py": make_survey_mod("comms"),
        "Diagnostics_Connected_Devices_GUI.py": connected_mod,
        "VISA_Instrument_Scanner_GUI.py": visa_mod,
    }
    return mapping, seen_calls


def test_run_full_diagnostics_executes_all_five_steps_in_order():
    mapping, seen_calls = _make_fake_modules()
    starts, dones, lines = [], [], []
    results = fdiag.run_full_diagnostics(
        emit=lines.append,
        on_step_start=starts.append,
        on_step_done=lambda sid, res: dones.append((sid, res["status"])),
        module_loader=mapping.__getitem__,
    )

    assert starts == fdiag.STEP_ORDER
    assert [sid for sid, _st in dones] == fdiag.STEP_ORDER
    assert results["python_env"]["status"] == "problems"
    assert results["python_env"]["extra"]["sections_run"] == ["s1"]
    assert results["python_env"]["extra"]["sections_not_run"] == ["s2"]
    assert results["system_info"]["status"] == "warnings"
    assert results["comms_interfaces"]["status"] == "ok"
    assert results["connected_devices"]["status"] == "warnings"
    assert results["visa_scanner"]["status"] == "ok"
    vs = results["visa_scanner"]["extra"]["visa_scan"]
    assert vs["detected"] == {"Lakeshore 350": "GPIB0::12::INSTR"}
    assert vs["protected_addresses"] == [10]
    assert vs["probe_s"] == {"GPIB0::12::INSTR": 0.0142}
    assert vs["timestamp_iso"] == "2026-12-23T02:30:00"
    assert any("Lakeshore 350" in ln for ln in lines)


def test_connected_devices_snapshot_used_only_on_individual_rerun():
    mapping, _calls = _make_fake_modules()
    state = {}
    r1 = fdiag.run_diagnostic_step(
        "connected_devices", state=state, module_loader=mapping.__getitem__
    )
    r2 = fdiag.run_diagnostic_step(
        "connected_devices", state=state, module_loader=mapping.__getitem__
    )
    assert "first run" in "\n".join(r1["lines"])
    assert "second run diff" in "\n".join(r2["lines"])
    assert state["connected_devices_snapshot"] == {"USB\\VID_0403\\1": "FTDI"}

    # Running a full sequence passes use_previous_snapshot=False so Re-run All
    # does not trigger a spurious "nothing appeared" warning.
    full = fdiag.run_full_diagnostics(
        step_ids=["comms_interfaces", "connected_devices"],
        state=state,
        module_loader=mapping.__getitem__,
    )
    assert "first run" in "\n".join(full["connected_devices"]["lines"])


def test_cancellation_leaves_unstarted_steps_pending_and_stops_mid_step():
    mapping, _calls = _make_fake_modules()
    cancel = threading.Event()

    def stop_after_first(sid, _res):
        if sid == "python_env":
            cancel.set()

    results = fdiag.run_full_diagnostics(
        on_step_done=stop_after_first,
        module_loader=mapping.__getitem__,
        cancel_event=cancel,
    )
    assert list(results.keys()) == ["python_env"]
    summary = fdiag.summarize_results(results)
    assert summary["pending_steps"] == fdiag.STEP_ORDER[1:]
    assert summary["skipped_steps"] == []
    assert summary["complete"] is False

    # Mid-step cancellation inside a survey step keeps partial output.
    mid_cancel = threading.Event()

    def slow_survey(selected, emit):
        emit("line 1 before cancel")
        mid_cancel.set()
        emit("line 2 triggers cancel")
        return [], []

    slow_mod = types.SimpleNamespace(
        DEEP_SECTIONS=[("s1", "S1", "instant", True)],
        run_survey=slow_survey,
    )
    res = fdiag.run_diagnostic_step(
        "python_env",
        module_loader=lambda _f: slow_mod,
        cancel_event=mid_cancel,
    )
    assert res["status"] == "cancelled"
    assert "line 1 before cancel" in res["lines"]
    assert "line 2 triggers cancel" not in res["lines"]


def test_visa_step_with_real_scanner_engine_and_one_silent_instrument():
    """One answering instrument + one timing-out address must NOT be 'ok'."""
    class FakeInst:
        def __init__(self, reply=None, fail=False):
            self._reply = reply
            self._fail = fail
            self.timeout = 0
            self.closed = False

        def query(self, cmd):
            assert cmd == "*IDN?"
            if self._fail:
                raise TimeoutError("VI_ERROR_TMO: timeout")
            return self._reply

        def close(self):
            self.closed = True

    class FakeRM:
        def list_resources(self):
            return (
                "GPIB0::12::INSTR",
                "GPIB0::24::INSTR",
                "GPIB0::10::INSTR",
                "GPIB0::12::5::INSTR",
                "ASRL3::INSTR",
            )

        def open_resource(self, addr):
            if "10" in addr:
                raise AssertionError("Protected address GPIB 10 must never open")
            if "ASRL" in addr:
                raise AssertionError("ASRL port must be skipped by default")
            if "24" in addr:
                return FakeInst(fail=True)
            return FakeInst("KEITHLEY INSTRUMENTS INC.,MODEL 2400,1234,C32")

        def close(self):
            pass

    res = fdiag.run_diagnostic_step(
        "visa_scanner",
        options={
            "skip_secondary": True,
            "skip_asrl": True,
            "read_tp": False,
            "timeout_ms": 500,
            "skip_addresses": {10},
            "rm_factory": FakeRM,
        },
    )
    assert res["status"] == "warnings"
    vs = res["extra"]["visa_scan"]
    assert vs["detected"] == {"Keithley 2400": "GPIB0::12::INSTR"}
    assert vs["no_reply"] == ["GPIB0::24::INSTR"]
    assert vs["secondary_skipped"] == 1
    assert vs["asrl_skipped"] == 1
    assert vs["protected_skipped"] == 1
    assert vs["protected_addresses"] == [10]
    assert any("GPIB0::24::INSTR" in w for w in res["warnings"])
    assert "Identified 1 known instrument(s): Keithley 2400 (GPIB0::12::INSTR)" in "\n".join(res["lines"])


def test_visa_step_reports_error_cancelled_and_all_silent_states():
    err_map, _ = _make_fake_modules(visa_scan_result={
        "error": "PyVISA unavailable", "resources": [], "rows": []
    })
    res_err = fdiag.run_diagnostic_step(
        "visa_scanner", module_loader=err_map.__getitem__
    )
    assert res_err["status"] == "problems"
    assert any("PyVISA unavailable" in p for p in res_err["problems"])

    cancel_map, _ = _make_fake_modules(visa_scan_result={
        "cancelled": True, "resources": ["GPIB0::1::INSTR"], "rows": []
    })
    res_can = fdiag.run_diagnostic_step(
        "visa_scanner", module_loader=cancel_map.__getitem__
    )
    assert res_can["status"] == "cancelled"
    assert any("cancelled" in w.lower() for w in res_can["warnings"])

    silent_map, _ = _make_fake_modules(visa_scan_result={
        "error": None,
        "cancelled": False,
        "resources": ["GPIB0::10::INSTR"],
        "detected": {"Lakeshore 350": None, "Keithley 2400": None},
        "unknown": {},
        "rows": [],
    })
    res_silent = fdiag.run_diagnostic_step(
        "visa_scanner", module_loader=silent_map.__getitem__
    )
    assert res_silent["status"] == "warnings"
    assert any("none answered" in w.lower() for w in res_silent["warnings"])


def test_real_passive_steps_smoke_run_without_hardware():
    results = fdiag.run_full_diagnostics(
        step_ids=["python_env", "system_info", "comms_interfaces", "connected_devices"],
        step_options={
            "python_env": set(),
            "system_info": set(),
            "comms_interfaces": set(),
            "connected_devices": set(),
        },
    )
    for sid in ("python_env", "system_info", "comms_interfaces", "connected_devices"):
        assert results[sid]["status"] in ("ok", "warnings", "problems"), sid
        assert results[sid]["lines"], sid


# ===========================================================================
# 4. Summary, TXT/JSON reports, NaN/non-ASCII, failed atomic save
# ===========================================================================

def test_text_and_json_reports_include_sections_nan_non_ascii_and_atomic_save():
    mapping, _ = _make_fake_modules()
    results = fdiag.run_full_diagnostics(
        step_ids=["python_env", "system_info", "visa_scanner"],
        module_loader=mapping.__getitem__,
    )
    results["comms_interfaces"] = fdiag.make_skipped_result("comms_interfaces")
    # Inject NaN, Inf, and non-ASCII text to verify strict JSON & UTF-8 safety.
    results["visa_scanner"]["extra"]["visa_scan"]["temperature"] = float("nan")
    results["visa_scanner"]["extra"]["visa_scan"]["pressure"] = float("inf")
    results["python_env"]["lines"].append("Unicode check: 10 nΩ – 100 µΩ · μV")

    summary = fdiag.summarize_results(results)
    assert summary["overall_status"] == "problems"
    assert summary["complete"] is False
    assert summary["completed_count"] == 3
    assert summary["skipped_count"] == 1
    assert summary["pending_count"] == 1

    txt = fdiag.build_text_report(results)
    assert "EXECUTIVE SUMMARY" in txt
    assert "Report exported" in txt
    assert "Sections run:     s1" in txt
    assert "Sections not run: s2" in txt
    assert "3 of 5 steps run" in txt
    assert "10 nΩ" in txt
    assert "[Not run in this session.]" in txt

    payload = fdiag.build_json_report(results)
    assert payload["schema_version"] == fdiag.REPORT_SCHEMA_VERSION
    assert payload["exported_at"]
    assert payload["summary"]["complete"] is False
    assert payload["machine"]["pica_version"]
    assert "measurement_active" in payload["machine"]

    by_id = {s["step_id"]: s for s in payload["steps"]}
    assert by_id["visa_scanner"]["extra"]["visa_scan"]["temperature"] is None
    assert by_id["visa_scanner"]["extra"]["visa_scan"]["pressure"] is None

    with tempfile.TemporaryDirectory() as tmpdir:
        txt_path = os.path.join(tmpdir, "diag.txt")
        json_path = os.path.join(tmpdir, "diag.json")
        fdiag.save_text_report(results, txt_path)
        fdiag.save_json_report(results, json_path)

        raw_json = open(json_path, encoding="utf-8").read()
        assert "NaN" not in raw_json and "Infinity" not in raw_json
        loaded = json.loads(raw_json)
        assert loaded["program"] == "Full System Diagnostics"
        assert loaded["steps"][0]["output_lines"][-1].endswith("μV")

        # Failed atomic save must leave an existing file untouched and clean up temp.
        sentinel = "ORIGINAL CONTENT DO NOT CORRUPT\n"
        with open(txt_path, "w", encoding="utf-8") as fh:
            fh.write(sentinel)
        with mock.patch.object(fdiag.os, "replace", side_effect=OSError("disk full")):
            with pytest.raises(OSError, match="disk full"):
                fdiag.save_text_report(results, txt_path)
        assert open(txt_path, encoding="utf-8").read() == sentinel
        assert not [n for n in os.listdir(tmpdir) if n.startswith(".tmp_pica_diag_")]


# ===========================================================================
# 5. Wizard GUI contracts, state preservation, safety dialogs & close-wait
# ===========================================================================

class _FakeVar:
    def __init__(self, val):
        self._v = val

    def get(self):
        return self._v

    def set(self, val):
        self._v = val


class _FakeWidget:
    def __init__(self):
        self.cfg = {}
        self.packed = True
        self.destroyed = False

    def config(self, **kw):
        self.cfg.update(kw)

    configure = config

    def pack(self, **_kw):
        self.packed = True

    def pack_forget(self):
        self.packed = False

    def winfo_manager(self):
        return "pack" if self.packed else ""

    def winfo_children(self):
        return []

    def destroy(self):
        self.destroyed = True

    def start(self, *_a):
        pass

    def stop(self):
        pass

    def delete(self, *_a):
        pass

    def insert(self, *_a):
        pass

    def see(self, *_a):
        pass

    def get(self, *_a):
        return ""


def _make_stub_gui(measurement_active=False):
    """Build a headless FullSystemDiagnosticsGUI instance with fake widgets."""
    app = object.__new__(fdiag.FullSystemDiagnosticsGUI)
    app.measurement_active = measurement_active
    app.root = mock.MagicMock()
    app.root.after.side_effect = lambda _ms, fn: "after_tok"
    app.queue = fdiag.queue.Queue()
    app.worker = None
    app.after_id = None
    app._close_after_id = None
    app.cancel_event = threading.Event()
    app._running = False
    app._advance_to_summary = False
    app._option_widgets = []
    app.step_ids = list(fdiag.STEP_ORDER) + [fdiag.SUMMARY_STEP_ID]
    app.current_index = 0
    app.step_results = {}
    app.shared_state = {}
    app.report_meta = None
    app.section_vars = {
        s["id"]: {k: _FakeVar(d) for k, _l, _c, d in s["fallback_sections"]}
        for s in fdiag.DIAGNOSTIC_STEPS if s["kind"] != "visa_scan"
    }
    app.include_all_sections_var = _FakeVar(False)
    app.visa_skip_secondary = _FakeVar(True)
    app.visa_skip_asrl = _FakeVar(True)
    app.visa_read_tp = _FakeVar(True)
    app.visa_timeout_var = _FakeVar("900")
    app.report_format_var = _FakeVar("txt")
    app.step_buttons = {sid: _FakeWidget() for sid in app.step_ids}
    app.step_card = _FakeWidget()
    app.step_badge_lbl = _FakeWidget()
    app.options_container = _FakeWidget()
    app.run_step_btn = _FakeWidget()
    app.run_all_btn = _FakeWidget()
    app.stop_btn = _FakeWidget()
    app.copy_step_btn = _FakeWidget()
    app.include_all_chk = _FakeWidget()
    app.back_btn = _FakeWidget()
    app.skip_btn = _FakeWidget()
    app.next_btn = _FakeWidget()
    app.headline = _FakeWidget()
    app.progress = _FakeWidget()
    app.console = _FakeWidget()
    app.status_var = _FakeVar("Ready.")
    app.headline_var = _FakeVar("")
    app.step_title_var = _FakeVar("")
    app.step_badge_var = _FakeVar("")
    app.step_what_var = _FakeVar("")
    app.step_runs_var = _FakeVar("")
    app._build_step_options_ui = lambda _sid: None
    return app


def test_wizard_stop_skip_and_rerun_preserve_good_results():
    app = _make_stub_gui(measurement_active=False)
    # Mark step 1 completed.
    good_res = {
        "step_id": "python_env", "number": 1, "title": "Python Environment Diagnostics",
        "module_file": "Diagnostics_Python_Env_GUI.py", "status": "ok",
        "started_at": "2026-12-23T02:00:00", "elapsed_s": 0.2,
        "options": [], "lines": ["ok"], "problems": [], "warnings": [], "extra": {},
    }
    app.step_results["python_env"] = good_res
    app.current_index = 0
    app._update_nav_buttons()

    # I2: Skip is disabled on a completed step and calling it does not overwrite.
    assert app.skip_btn.cfg["state"] == "disabled"
    app._skip_current_step()
    assert app.step_results["python_env"]["status"] == "ok"

    # I2: Re-run cancelled mid-step keeps the previous completed result.
    cancelled_res = dict(good_res, status="cancelled", warnings=["cancelled"])
    app.queue.put(("__step_done__", "python_env", cancelled_res, None))
    app.queue.put(("__all_done__",))
    app._drain()
    assert app.step_results["python_env"]["status"] == "ok"
    assert "previous" in app.headline_var.get().lower()

    # I3: Headline does not change when a different step's done event arrives.
    app.current_index = 1  # viewing system_info
    app.headline_var.set("System headline intact")
    other_res = dict(good_res, status="problems", problems=["Different step"])
    app.queue.put(("__step_done__", "python_env", other_res, None))
    app.queue.put(("__all_done__",))
    app._drain()
    assert app.headline_var.get() == "System headline intact"


def test_wizard_measurement_active_guards_and_asrl_confirmation():
    app = _make_stub_gui(measurement_active=True)
    app.current_index = 4  # Step 5: visa_scanner
    launched = []
    app._launch_steps = lambda sids, advance_to_summary=False: launched.append(
        (list(sids), advance_to_summary)
    )

    # C2: Single Step 5 asks confirmation (default No) when measurement active.
    with mock.patch.object(fdiag.messagebox, "askyesno", return_value=False) as ask:
        app._start_current_step()
    ask.assert_called_once()
    assert ask.call_args.kwargs.get("default") == "no"
    assert launched == []

    with mock.patch.object(fdiag.messagebox, "askyesno", return_value=True):
        app._start_current_step()
    assert launched == [(["visa_scanner"], False)]

    # I2: Run All during a measurement preserves an existing completed VISA scan.
    launched.clear()
    app.step_results["visa_scanner"] = {
        "step_id": "visa_scanner", "number": 5, "title": "VISA Instrument Scanner",
        "module_file": "VISA_Instrument_Scanner_GUI.py", "status": "ok",
        "started_at": "2026-12-23T02:00:00", "elapsed_s": 0.1,
        "options": {}, "lines": ["ok"], "problems": [], "warnings": [], "extra": {},
    }
    app._start_all_remaining()
    assert app.step_results["visa_scanner"]["status"] == "ok"
    assert launched == [
        (["python_env", "system_info", "comms_interfaces", "connected_devices"], True)
    ]

    # I6: Unticking Skip ASRL asks confirmation and reverts if declined.
    app.visa_skip_asrl.set(False)
    with mock.patch.object(fdiag.messagebox, "askyesno", return_value=False) as ask:
        app._on_skip_asrl_toggled()
    ask.assert_called_once()
    assert ask.call_args.kwargs.get("default") == "no"
    assert app.visa_skip_asrl.get() is True

    app.visa_skip_asrl.set(False)
    with mock.patch.object(fdiag.messagebox, "askyesno", return_value=True):
        app._on_skip_asrl_toggled()
    assert app.visa_skip_asrl.get() is False


def test_wizard_close_mid_scan_hides_and_waits_for_worker():
    app = _make_stub_gui(measurement_active=False)
    alive_flag = {"alive": True}

    class FakeWorker:
        def is_alive(self):
            return alive_flag["alive"]

    scheduled = []
    app.root.after.side_effect = lambda ms, fn: (scheduled.append((ms, fn)), "tok")[1]
    app.worker = FakeWorker()

    app._on_closing()
    assert app.cancel_event.is_set()
    app.root.withdraw.assert_called_once()
    app.root.destroy.assert_not_called()
    assert scheduled and scheduled[-1][0] == 50

    # Once worker exits, next poll destroys cleanly.
    alive_flag["alive"] = False
    scheduled[-1][1]()
    app.root.destroy.assert_called_once()


def test_invalid_timeout_reports_status_message():
    app = _make_stub_gui()
    app.visa_timeout_var.set("abc")
    opts = app._collect_step_options("visa_scanner")
    assert opts["timeout_ms"] == 900
    assert app.visa_timeout_var.get() == "900"
    assert "Invalid timeout" in app.status_var.get()


def test_worker_never_touches_tk_and_no_dialogs_during_run():
    src_launch = inspect.getsource(fdiag.FullSystemDiagnosticsGUI._launch_steps)
    work = src_launch.split("def work(", 1)[1].split("self.worker =", 1)[0]
    for banned in ("self.console", "self.status_var", "self.progress",
                   "self.headline", "self.step_results", "self.shared_state"):
        assert banned not in work, banned
    assert "self.queue.put" in work

    for method in ("_launch_steps", "_drain", "_finish_run"):
        assert "messagebox" not in inspect.getsource(
            getattr(fdiag.FullSystemDiagnosticsGUI, method)
        ), method


def test_gui_uses_house_palette_and_headless_runner_touches_no_tk():
    cls = fdiag.FullSystemDiagnosticsGUI
    assert cls.CLR_BG_DARK == "#B8A392"
    assert cls.CLR_HEADER == "#E5DCD3"
    assert cls.CLR_ACCENT_GOLD == "#BA6B5E"
    assert cls.FONT_BASE == ("Segoe UI", 11)

    for fn in (fdiag.run_diagnostic_step, fdiag.run_full_diagnostics,
               fdiag.build_text_report, fdiag.build_json_report):
        src = inspect.getsource(fn)
        for banned in ("tk.", "ttk.", "messagebox", "self."):
            assert banned not in src, (fn.__name__, banned)


def test_parse_cli_args():
    assert fdiag.parse_cli_args([]).measurement_active is False
    assert fdiag.parse_cli_args(["--measurement-active"]).measurement_active is True


def test_live_tk_wizard_navigation_next_back_skip_and_summary():
    try:
        import tkinter as tk
        root = tk.Tk()
        root.withdraw()
    except Exception as exc:
        pytest.skip(f"no usable Tk: {exc}")
    try:
        app = fdiag.FullSystemDiagnosticsGUI(root, measurement_active=True)
        root.update()
        assert app._current_step_id() == "python_env"
        assert app.section_vars["python_env"]["resources"].get() is False
        assert app.section_vars["comms_interfaces"]["visa"].get() is False
        app._go_next()
        assert app._current_step_id() == "system_info"
        app._go_back()
        assert app._current_step_id() == "python_env"
        app._skip_current_step()
        assert app.step_results["python_env"]["status"] == "skipped"
        assert app._current_step_id() == "system_info"
        app._jump_to_step(5)
        assert app._current_step_id() == fdiag.SUMMARY_STEP_ID
        assert app.copy_step_btn.winfo_manager() == ""
        app.report_format_var.set("json")
        app._render_summary_console()
        parsed = json.loads(app.console.get("1.0", "end-1c"))
        assert parsed["summary"]["skipped_count"] == 1
        assert parsed["summary"]["complete"] is False
        assert parsed["machine"]["measurement_active"] is True
        app._on_closing()
    finally:
        try:
            if root.winfo_exists():
                root.destroy()
        except Exception:
            pass


# ===========================================================================
# 6. Wiring everywhere (v1 & v2 launchers, toolbar, search, CLI, templates)
# ===========================================================================

def test_v1_toolbar_resolves_real_file_and_forwards_measurement_active():
    from pica import main as v1

    # C1: v1 toolbar button passes SCRIPT_PATHS["Full System Diagnostics"] (a real file).
    src = inspect.getsource(v1.PICALauncherApp.create_launcher_panel)
    assert 'self.SCRIPT_PATHS["Full System Diagnostics"]' in src
    assert 'self.launch_script("Full System Diagnostics")' not in src

    # C3: v1 launch_script forwards --measurement-active when a measurement is alive,
    # without popping a standby confirmation dialog.
    class FakeAliveMeas:
        pica_script_path = os.path.join(REPO_ROOT, "pica", "keithley", "k2400", "IV_K2400_GUI.py")

        def is_alive(self):
            return True

    app = object.__new__(v1.PICALauncherApp)
    app.log = lambda _m: None
    app._confirm_second_copy = lambda _p: True
    app.launched_processes = [FakeAliveMeas()]

    captured = {}

    def fake_process(target, args):
        captured["args"] = args
        return types.SimpleNamespace(pid=42, is_alive=lambda: True)

    with mock.patch.object(v1, "Process", side_effect=fake_process), \
            mock.patch.object(v1, "_start_in_front", side_effect=lambda p: p), \
            mock.patch.object(v1.messagebox, "askyesno") as ask:
        app.launch_script(v1.PICALauncherApp.SCRIPT_PATHS["Full System Diagnostics"])
    ask.assert_not_called()
    assert len(captured["args"]) == 2
    assert captured["args"][1] == ["--measurement-active"]


def test_v2_launch_script_forwards_measurement_active_only_for_live_measurements():
    from pica import main_v2 as v2

    def make_proc(alive, is_util):
        p = types.SimpleNamespace(pica_is_utility=is_util, pid=100)
        p.is_alive = lambda: alive
        return p

    app = object.__new__(v2.PICALauncherV2)
    app.log = lambda _m: None
    app._confirm_second_copy = lambda _k: True
    app._track_process = lambda *a, **kw: None
    app._remember_launch = lambda _k: None

    # Only a utility running -> no --measurement-active flag.
    app.launched_processes = [make_proc(True, True), make_proc(False, False)]
    spawned = []
    with mock.patch.object(v2, "_spawn_by_key", side_effect=lambda k, p, a: spawned.append(a) or make_proc(True, True)):
        app.launch_script("Full System Diagnostics")
    assert spawned == [None]

    # Live measurement running -> passes --measurement-active.
    app.launched_processes = [make_proc(True, False)]
    spawned.clear()
    with mock.patch.object(v2, "_spawn_by_key", side_effect=lambda k, p, a: spawned.append(a) or make_proc(True, True)):
        app.launch_script("Full System Diagnostics")
    assert spawned == [["--measurement-active"]]


def test_wired_into_launchers_cli_search_toolbar_templates_and_docs():
    from pica import cli, main as v1, main_v2 as v2, module_info as mi, spawn_target

    for paths in (v1.PICALauncherApp.SCRIPT_PATHS, v2.PICALauncherV2.SCRIPT_PATHS):
        p = paths["Full System Diagnostics"]
        assert os.path.basename(p) == "Diagnostics_Full_System_GUI.py"
        assert os.path.isfile(p)

    diag_keys = {k for _l, k in v2.DIAGNOSTIC_TOOLS}
    assert "Full System Diagnostics" in diag_keys
    diag_suite = next(c for c in v2.CATALOG if c["category"] == "Diagnostic Tools")
    assert "Full System Diagnostics" in {k for _l, k, _f in diag_suite["modules"]}

    assert "full_diag" in v2.PICALauncherV2.ICONS
    assert "self._icon('full_diag')" in inspect.getsource(v2.PICALauncherV2._build_toolbar)
    assert "self._icon('full_diag')" in inspect.getsource(v2.PICALauncherV2.open_advanced)

    assert "pica.utils.Diagnostics_Full_System_GUI" in cli.ALL_GUI_MODULES
    assert "Full System Diagnostics" in mi.MODULE_INFO

    index = mi.build_search_index(
        v2.CATALOG, v2.QUICK_CATALOG, v2.PICALauncherV2.SCRIPT_PATHS, mi.UTILITY_TOOLS
    )
    for query in (
        "full system diagnostics",
        "context diagnostic",
        "complete diagnostic",
        "health check",
        "debug",
        "checkup",
        "troubleshoot",
        "not detected",
    ):
        hits = [r["key"] for r in mi.search_modules(index, query, limit=12)]
        assert "Full System Diagnostics" in hits, (query, hits)

    assert spawn_target.should_auto_maximize("pica/utils/Diagnostics_Full_System_GUI.py") is False

    for rel in (
        ".github/ISSUE_TEMPLATE/bug_report.md",
        ".github/ISSUE_TEMPLATE/linux_report.md",
        "CHANGELOG.md",
        "docs/User_Manual.md",
    ):
        txt = open(os.path.join(REPO_ROOT, rel), encoding="utf-8").read()
        assert "Full System Diagnostics" in txt, rel


if __name__ == "__main__":
    tests = [
        (name, func) for name, func in sorted(globals().items())
        if name.startswith("test_") and callable(func)
    ]
    failed = 0
    for name, func in tests:
        try:
            func()
            print(f"PASS  {name}")
        except Exception as exc:
            failed += 1
            print(f"FAIL  {name}: {exc!r}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)
