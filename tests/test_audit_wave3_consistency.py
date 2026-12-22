"""Wave 3 Audit Regression Tests: Consistency, Launchers, Registry & Test Guards.

Pins fixes for:
  - FINAL-A-014 & FINAL-A-045: K6221_2182 metadata drift in pica/module_info.py
    (no false 'terminals (Rear or Front)'; R-T entries use 'source current (mA)').
  - FINAL-A-073: Launcher registration for PID_Simulator_GUI.py and
    Diagnostics_K6221_Compliance_GUI.py (keeping the SCPI-writing compliance
    diagnostic outside read-only DIAGNOSTIC_TOOLS).
  - FINAL-A-011: Strict RANGE 1,0 heater-off assertion and non-swallowing
    run_module_safely() in tests/test_full_stack_simulation.py.
  - FINAL-A-075 & pica/staging/ exclusions in guard tests
    (test_cryocon_sensor_fault_tolerance.py, test_repo_wide_guards.py,
    test_no_blitting.py).
"""

import inspect
import os
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


# ---------------------------------------------------------------------------
# 1. FINAL-A-014 & FINAL-A-045: K6221_2182 metadata in pica/module_info.py
# ---------------------------------------------------------------------------

K6221_2182_RT_KEYS = (
    "K6221_2182 R-T",
    "K6221_2182 R-T (L340)",
    "K6221_2182 R-T (T_Sensing)",
    "K6221_2182 R-T (T_Sensing, L340)",
    "K6221_2182 R-T (T_Sensing, CC34)",
    "K6221_2182 R-T (CCR)",
    "K6221_2182 R-T (T_Sensing, CCR)",
)

K6221_2182_ALL_NON_TIME_KEYS = ("K6221_2182 I-V",) + K6221_2182_RT_KEYS


def test_k6221_2182_entries_do_not_claim_front_rear_terminals():
    from pica import module_info as mi

    for key in K6221_2182_ALL_NON_TIME_KEYS:
        info = mi.MODULE_INFO[key]
        joined = " ".join(info.values()).lower()
        assert "rear or front" not in joined, f"{key} falsely mentions Rear/Front terminals"
        assert "terminals" not in info["inputs"].lower(), (
            f"{key} inputs falsely mentions terminals: {info['inputs']!r}"
        )


def test_k6221_2182_rt_entries_list_source_current_in_ma():
    from pica import main, module_info as mi

    for key in K6221_2182_RT_KEYS:
        inputs = mi.MODULE_INFO[key]["inputs"]
        assert "source current (mA)" in inputs, f"{key} missing 'source current (mA)': {inputs!r}"
        assert "source current (A)" not in inputs, f"{key} still has wrong unit '(A)': {inputs!r}"

        # Cross-check against the live GUI source on disk.
        script_path = Path(main.PICALauncherApp.SCRIPT_PATHS[key])
        src = script_path.read_text(encoding="utf-8")
        assert "Source Current (mA)" in src, f"{script_path.name} missing 'Source Current (mA)'"


def test_k6221_2182_r_vs_time_keeps_apply_current_in_amps():
    from pica import main, module_info as mi

    inputs = mi.MODULE_INFO["K6221_2182 R vs Time"]["inputs"]
    assert "apply current (A)" in inputs
    src = Path(main.PICALauncherApp.SCRIPT_PATHS["K6221_2182 R vs Time"]).read_text(
        encoding="utf-8"
    )
    assert "Apply Current (A)" in src


# ---------------------------------------------------------------------------
# 2. FINAL-A-073: PID_Simulator_GUI & Diagnostics_K6221_Compliance_GUI wiring
# ---------------------------------------------------------------------------

def test_pid_simulator_registered_across_launchers_and_module_info():
    from pica import main, main_v2, module_info as mi

    key = "PID Simulator"
    expected_name = "PID_Simulator_GUI.py"

    assert key in main.PICALauncherApp.SCRIPT_PATHS
    assert key in main_v2.PICALauncherV2.SCRIPT_PATHS
    resolved = Path(main_v2.PICALauncherV2.SCRIPT_PATHS[key]).resolve()
    assert resolved.is_file() and resolved.name == expected_name

    # Legacy launcher Tools popup references PID Simulator.
    assert '"PID Simulator"' in inspect.getsource(main.PICALauncherApp.open_tools_popup)

    # Launcher v2: CATALOG (Temperature Utilities), _utils_groups, and UTILITY_TOOLS.
    temp_cat = next(c for c in main_v2.CATALOG if c["category"] == "Temperature Utilities")
    assert key in {k for _l, k, _f in temp_cat["modules"]}
    util_keys = {k for _l, k, _g in mi.UTILITY_TOOLS}
    assert key in util_keys
    popup_keys = {
        target
        for _title, tools in main_v2.PICALauncherV2._utils_groups(main_v2.PICALauncherV2)
        for _label, target in tools
        if not callable(target)
    }
    assert key in popup_keys

    # MODULE_INFO entry and Ctrl+F search.
    info = mi.MODULE_INFO[key]
    assert info["what"] and info["instruments"] == "none" and info["inputs"]
    index = mi.build_search_index(
        main_v2.CATALOG, main_v2.QUICK_CATALOG,
        main_v2.PICALauncherV2.SCRIPT_PATHS, mi.UTILITY_TOOLS, mi.SETTINGS_TOOLS,
    )
    hits = [r["key"] for r in mi.search_modules(index, "pid simulator", limit=5)]
    assert key in hits


def test_k6221_compliance_diagnostics_registered_and_excluded_from_readonly_diagnostics():
    from pica import main, main_v2, module_info as mi

    key = "K6221 Compliance Diagnostics"
    expected_name = "Diagnostics_K6221_Compliance_GUI.py"

    assert key in main.PICALauncherApp.SCRIPT_PATHS
    assert key in main_v2.PICALauncherV2.SCRIPT_PATHS
    resolved = Path(main_v2.PICALauncherV2.SCRIPT_PATHS[key]).resolve()
    assert resolved.is_file() and resolved.name == expected_name

    # Legacy launcher Low Resistance (Delta) suite references it.
    assert '"K6221 Compliance Diagnostics"' in inspect.getsource(
        main.PICALauncherApp.create_launcher_panel
    )

    # Launcher v2 CATALOG places it in Delta Mode, NOT in read-only DIAGNOSTIC_TOOLS.
    delta_cat = next(
        c for c in main_v2.CATALOG if c["category"].startswith("Delta Mode")
    )
    assert key in {k for _l, k, _f in delta_cat["modules"]}

    readonly_diag_keys = {k for _l, k in main_v2.DIAGNOSTIC_TOOLS}
    assert key not in readonly_diag_keys
    diag_cat = next(c for c in main_v2.CATALOG if c["category"] == "Diagnostic Tools")
    assert key not in {k for _l, k, _f in diag_cat["modules"]}

    # MODULE_INFO entry and Ctrl+F search.
    info = mi.MODULE_INFO[key]
    assert info["what"] and info["inputs"] and info.get("note")
    assert "Keithley 6221" in info["instruments"]
    index = mi.build_search_index(
        main_v2.CATALOG, main_v2.QUICK_CATALOG,
        main_v2.PICALauncherV2.SCRIPT_PATHS, mi.UTILITY_TOOLS, mi.SETTINGS_TOOLS,
    )
    hits = [r["key"] for r in mi.search_modules(index, "k6221 compliance", limit=5)]
    assert hits and hits[0] == key


# ---------------------------------------------------------------------------
# 3. FINAL-A-011: tests/test_full_stack_simulation.py guards
# ---------------------------------------------------------------------------

def _only_import(real_import_module, target_name, fake_mod):
    """Return fake_mod only for target_name; delegate all other imports.

    On Python 3.11+, unittest.mock.patch resolves dotted targets through
    pkgutil.resolve_name -> importlib.import_module, so an unconditional
    return_value patch hijacks inner patch('pyvisa.ResourceManager') calls.
    """
    def _import(name, *args, **kwargs):
        if name == target_name:
            return fake_mod
        return real_import_module(name, *args, **kwargs)
    return _import


def test_full_stack_run_module_safely_propagates_unexpected_exceptions():
    from tests import test_full_stack_simulation as fss

    case = fss.TestDeepSimulation()
    real_import_module = fss.importlib.import_module

    # Unexpected exception must NOT be swallowed.
    bad_mod = types.ModuleType("_fake_crashing_mod")

    def _boom():
        raise RuntimeError("unexpected instrument crash")

    bad_mod.main = _boom
    with patch.object(
        fss.importlib,
        "import_module",
        side_effect=_only_import(real_import_module, "_fake_crashing_mod", bad_mod),
    ):
        with pytest.raises(RuntimeError, match="unexpected instrument crash"):
            case.run_module_safely("_fake_crashing_mod")

    # Intentional 'Force Test Exit' circuit breaker is still handled cleanly.
    breaker_mod = types.ModuleType("_fake_breaker_mod")

    def _break():
        raise RuntimeError("Force Test Exit")

    breaker_mod.main = _break
    with patch.object(
        fss.importlib,
        "import_module",
        side_effect=_only_import(real_import_module, "_fake_breaker_mod", breaker_mod),
    ):
        case.run_module_safely("_fake_breaker_mod")


@pytest.mark.usefixtures("mock_tkinter")
def test_full_stack_lakeshore_test_strictly_requires_range_1_0():
    from tests import test_full_stack_simulation as fss

    src = inspect.getsource(fss.TestDeepSimulation.test_lakeshore_visa_communication)
    assert "or spy_instr.close.called" not in src
    assert 'any("RANGE 1,0" in c for c in write_calls)' in src

    # Behavioral check: each mock module below breaks exactly one rule, so the
    # test must fail on that rule and not on an earlier one.
    case = fss.TestDeepSimulation()
    case.setUp()

    real_import_module = fss.importlib.import_module
    target = "pica.lakeshore.Instrument_Control.T_Control_L350_Simple_Instrument_Control"

    def _run_with_writes(*commands):
        def _main():
            import pyvisa
            rm = pyvisa.ResourceManager()
            inst = rm.open_resource("GPIB1::12::INSTR")
            for command in commands:
                inst.write(command)
            inst.close()

        fake_mod = types.ModuleType("_fake_ls350")
        fake_mod.main = _main
        with patch.object(
            fss.importlib,
            "import_module",
            side_effect=_only_import(real_import_module, target, fake_mod),
        ):
            case.test_lakeshore_visa_communication()

    # Control: a well-behaved module passes.
    _run_with_writes("SETP 1,10.0", "RANGE 1,0")

    # close() WITHOUT sending RANGE 1,0 must fail.
    with pytest.raises(AssertionError, match="RANGE 1,0"):
        _run_with_writes("SETP 1,10.0")

    # A blind HTRSET must fail even when the heater is turned off.
    with pytest.raises(AssertionError, match="HTRSET"):
        _run_with_writes("HTRSET 1,1,2,0,1", "SETP 1,10.0", "RANGE 1,0")


# ---------------------------------------------------------------------------
# 4. pica/staging/ exclusion in all three repo guard tests
# ---------------------------------------------------------------------------

def test_cryocon_fault_guard_skips_pica_staging(tmp_path, monkeypatch):
    from tests import test_cryocon_sensor_fault_tolerance as cc_guard

    # Create a fake repo root with a staged Cryo-con file declaring CRYOCON_READ_RETRIES.
    staged = tmp_path / "pica" / "staging" / "scratch_cc34_GUI.py"
    staged.parent.mkdir(parents=True)
    staged.write_text("CRYOCON_READ_RETRIES = 3\n", encoding="utf-8")

    monkeypatch.setattr(cc_guard, "REPO_ROOT", str(tmp_path))
    # Must pass cleanly because pica/staging/ is excluded.
    cc_guard.test_every_module_with_a_tolerant_reader_is_tested_here()

    # Sanity check: a non-staged file declaring CRYOCON_READ_RETRIES IS caught.
    tracked = tmp_path / "pica" / "cryocon" / "Untested_CC34_GUI.py"
    tracked.parent.mkdir(parents=True)
    tracked.write_text("CRYOCON_READ_RETRIES = 3\n", encoding="utf-8")
    with pytest.raises(AssertionError):
        cc_guard.test_every_module_with_a_tolerant_reader_is_tested_here()


def test_repo_wide_guards_skip_pica_staging(tmp_path, monkeypatch):
    from tests import test_repo_wide_guards as rwg

    fake_pica = tmp_path / "pica"
    fake_staging = fake_pica / "staging"
    fake_staging.mkdir(parents=True)

    # Staged file violating EVERY AST guard and CCR discovery rule.
    bad_staged = fake_staging / "Bad_CCR_Scratch_GUI.py"
    bad_staged.write_text(
        "from pica import main\n"
        "def identify_resources(rm):\n"
        "    inst = rm.open_resource('GPIB0::1::INSTR')\n"
        "    return 'error: leaked'\n",
        encoding="utf-8",
    )

    # Clean tracked file so discovery is non-empty.
    clean_tracked = fake_pica / "utils" / "Clean_GUI.py"
    clean_tracked.parent.mkdir(parents=True)
    clean_tracked.write_text("X = 1\n", encoding="utf-8")

    monkeypatch.setattr(rwg, "ROOT", tmp_path)
    monkeypatch.setattr(rwg, "PICA_DIR", fake_pica)
    monkeypatch.setattr(rwg, "STAGING_DIR", fake_staging)
    rwg._scan_pica_ast.cache_clear()
    try:
        identify_defs, gui_files, gui_cross_imports = rwg._scan_pica_ast()
        assert identify_defs == ()
        assert gui_cross_imports == ()
        assert gui_files == ("pica/utils/Clean_GUI.py",)
        assert rwg._discover_ccr_guis() == set()
    finally:
        rwg._scan_pica_ast.cache_clear()


def test_no_blitting_guard_skips_pica_staging(tmp_path, monkeypatch):
    from tests import test_no_blitting as nb

    fake_pica = tmp_path / "pica"
    fake_staging = fake_pica / "staging"
    fake_staging.mkdir(parents=True)

    # Staged GUI with forbidden blitting APIs must be skipped.
    bad_staged = fake_staging / "Scratch_Blit_GUI.py"
    bad_staged.write_text(
        "bg = canvas.copy_from_bbox(ax.bbox)\n"
        "canvas.blit(ax.bbox)\n",
        encoding="utf-8",
    )

    # Clean tracked GUI so scan is non-empty.
    clean_tracked = fake_pica / "utils" / "Clean_GUI.py"
    clean_tracked.parent.mkdir(parents=True)
    clean_tracked.write_text("def refresh(): canvas.draw_idle()\n", encoding="utf-8")

    monkeypatch.setattr(nb, "PICA_DIR", fake_pica)
    monkeypatch.setattr(nb, "STAGING_DIR", fake_staging)

    discovered = nb._discover_gui_files()
    assert discovered == [clean_tracked]
    nb.test_no_blitting_apis_in_gui_sources()
