"""Tests for pica/utils/parameter_api_runner.py (Option 1B external API runner).

Verifies:
  * ASCII cleanliness, AST-level grammar parity with CCR / PICA Console, and
    drift guard against PICA_Console_GUI.MAPPED_API_MODULES;
  * START_ALLOWLIST is empty by default and blocks --start unless allow-listed;
  * VISA stubbing during --check blocks ResourceManager without breaking
    installed pymeasure and restores every pyvisa*/pymeasure* sys.modules entry;
  * Picklability of rebound run_script_process in live module globals (H1);
  * Reviewed field maps for IV_K2400_GUI, RT_K2400_L350_T_Control_GUI, and
    Step_Frequency_Scan_E4980A_GUI enforce physical units, semantic bounds,
    existing absolute folders, VISA format & uniqueness, alias duplicate
    detection, atomic mode validation (active_when + mode-first apply),
    Greek mu normalization, and setpoint dedup warnings;
  * Safe --start execution captures Tk callback exceptions (H2), distinguishes
    running-with-warnings from rejected runs (H3), handles keyword-arg dialogs,
    askyesnocancel -> None, and simpledialog/filedialog blocking (M5);
  * CLI main(): --list-modules, --check --json crash fallback, interactive
    delayed apply + outcome reporting + dependency check.

All tests run on fake tkinter (no real windows, no hardware).
"""

import ast
import atexit
import contextlib
import io
import json
import os
import pickle
import sys
import types
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import parameter_api_test_support as sup  # noqa: E402

from pica.utils import parameter_api_runner as runner  # noqa: E402

RUNNER_REL = "pica/utils/parameter_api_runner.py"
CONSOLE_REL = "pica/utils/PICA_Console_GUI.py"
K2400_CCR_REL, _ = sup.CCR_MODULES[10]
PARSER_FUNCS = ("api_clean", "api_key", "api_split_command", "api_split_pair", "api_parse_argv")


class FakeListbox(sup.FakeWidget):
    """Minimal Listbox widget for Step_Frequency_Scan_E4980A_GUI on fake Tk."""

    TK_CLASS = "Listbox"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._items = []

    def insert(self, index, *elements):
        for el in elements:
            if index in ("end", "END") or str(index).lower() == "end":
                self._items.append(str(el))
            else:
                self._items.insert(int(index), str(el))

    def delete(self, first, last=None):
        if last in ("end", "END") or str(last).lower() == "end":
            start = 0 if first in (0, "0") else int(first)
            del self._items[start:]
        elif last is None:
            del self._items[int(first)]
        else:
            del self._items[int(first):int(last) + 1]

    def get(self, first, last=None):
        if last in ("end", "END") or str(last).lower() == "end":
            start = 0 if first in (0, "0") else int(first)
            return tuple(self._items[start:])
        if last is None:
            return self._items[int(first)]
        return tuple(self._items[int(first):int(last) + 1])

    def curselection(self):
        return ()


def _fake_tk_with_listbox():
    mods = sup.make_fake_tk()
    mods["tkinter"].Listbox = FakeListbox
    mods["tkinter.simpledialog"] = mock.MagicMock(name="simpledialog")
    return mods


def _build_mapped_gui(stem):
    """Load and build a mapped module on fake Tk + stubbed VISA."""
    spec = runner.MAPPED_MODULES[stem]
    with mock.patch.dict(sys.modules, _fake_tk_with_listbox()), \
            runner.stub_visa_for_check():
        _path, ns = runner.load_module_namespace(stem)
        gui_cls = ns[spec["gui_class"]]
        root = ns["tk"].Tk()
        app = gui_cls(root)
    atexit_cb = getattr(app, "_atexit_shutdown", None)
    if atexit_cb is not None:
        atexit.unregister(atexit_cb)
    return ns, app, root


def _ast_dumps(text):
    tree = ast.parse(text)
    return {
        n.name: ast.dump(n, include_attributes=False)
        for n in tree.body
        if isinstance(n, (ast.FunctionDef, ast.ClassDef))
    }


# ------------------------------------------------------------ guards & parity

def test_runner_is_ascii_and_start_allowlist_empty_by_default():
    text = sup.read_text(RUNNER_REL)
    text.encode("ascii")
    assert runner.START_ALLOWLIST == frozenset()
    for stem in runner.MAPPED_MODULES:
        assert runner.is_start_allowed(stem) is False


def test_runner_parser_ast_matches_ccr_api_block():
    ccr_ast = _ast_dumps(sup.api_block(K2400_CCR_REL))
    runner_ast = _ast_dumps(sup.read_text(RUNNER_REL))
    for name in PARSER_FUNCS + ("ApiError",):
        assert runner_ast.get(name) == ccr_ast[name], f"Runner {name} drifted from CCR block"


def test_mapped_modules_exist_and_match_pica_console():
    assert set(runner.MAPPED_MODULES) == {
        "IV_K2400_GUI",
        "RT_K2400_L350_T_Control_GUI",
        "Step_Frequency_Scan_E4980A_GUI",
    }
    for stem in runner.MAPPED_MODULES:
        path = runner.module_script_path(stem)
        assert os.path.isfile(path), path
        assert "_CCR" not in stem

    console_text = sup.read_text(CONSOLE_REL)
    tree = ast.parse(console_text)
    console_mapped = None
    for node in tree.body:
        if isinstance(node, ast.Assign):
            if any(isinstance(t, ast.Name) and t.id == "MAPPED_API_MODULES" for t in node.targets):
                console_mapped = ast.literal_eval(node.value)
                break
    assert console_mapped is not None, "PICA_Console_GUI missing MAPPED_API_MODULES"
    assert set(console_mapped) == set(runner.MAPPED_MODULES)
    for stem, (rel_path, _title) in console_mapped.items():
        assert rel_path == runner.MAPPED_MODULES[stem]["rel_path"]


def test_resolve_module_stem_accepts_stem_filename_and_path():
    assert runner.resolve_module_stem("iv_k2400_gui") == "IV_K2400_GUI"
    assert runner.resolve_module_stem("IV_K2400_GUI.py") == "IV_K2400_GUI"
    assert runner.resolve_module_stem(
        r"pica\keithley\k2400\RT_K2400_L350_T_Control_GUI.py"
    ) == "RT_K2400_L350_T_Control_GUI"
    assert runner.resolve_module_stem("Unknown_Module_GUI") is None


def test_rebind_picklable_helpers_restores_spawn_picklability():
    for stem, spec in runner.MAPPED_MODULES.items():
        ns, _app, _root = _build_mapped_gui(stem)
        live = runner.rebind_picklable_helpers(ns, spec["gui_class"])
        if "run_script_process" in live:
            data = pickle.dumps(live["run_script_process"])
            assert pickle.loads(data) is live["run_script_process"]


# ------------------------------------------------------------ VISA stubbing (M6)

def test_stub_visa_for_check_blocks_real_visa_and_restores_sys_modules():
    poison = types.ModuleType("pyvisa")

    def _boom(*_a, **_k):
        raise AssertionError("Real pyvisa.ResourceManager should never be called during --check")

    poison.ResourceManager = _boom
    with mock.patch.dict(sys.modules, {"pyvisa": poison}):
        with runner.stub_visa_for_check():
            rm = sys.modules["pyvisa"].ResourceManager()
            assert rm.list_resources() == ()
            try:
                rm.open_resource("GPIB0::24::INSTR")
                raise AssertionError("open_resource should fail under --check stub")
            except RuntimeError as exc:
                assert "--check" in str(exc)
        assert sys.modules["pyvisa"].ResourceManager is _boom


def test_stub_visa_for_check_cleans_up_new_pyvisa_and_pymeasure_entries():
    before = {
        k for k in sys.modules
        if k == "pyvisa" or k.startswith("pyvisa.")
        or k == "pymeasure" or k.startswith("pymeasure.")
    }
    with runner.stub_visa_for_check():
        sys.modules["pymeasure._fake_temp_submod"] = types.ModuleType("pymeasure._fake_temp_submod")
    after = {
        k for k in sys.modules
        if k == "pyvisa" or k.startswith("pyvisa.")
        or k == "pymeasure" or k.startswith("pymeasure.")
    }
    assert "pymeasure._fake_temp_submod" not in sys.modules
    assert after == before


# ------------------------------------------------------------ Pilot 1: IV_K2400_GUI

def test_iv_k2400_check_fills_fields_units_aliases_mu_and_save_path(tmp_path):
    _ns, app, _root = _build_mapped_gui("IV_K2400_GUI")
    save_dir = str(tmp_path)
    report = runner.check_app(
        app,
        "IV_K2400_GUI",
        [
            ("Sample Name", "Resistor_1k"),
            ("Max Current (\u03bcA)", "100"),       # Greek mu U+03BC accepted
            ("Step Current (\u00b5A)", "10"),       # Micro sign U+00B5 accepted
            ("Loops", "2"),
            ("Compliance (V)", "5"),
            ("Delay (s)", "0.2"),
            ("Sweep Type", "Loop (0 -> Max -> 0 -> -Max -> 0)"),
            ("Keithley 2400 VISA", "GPIB0::24::INSTR"),
            ("Terminals", "Front"),
            ("Sensing", "2-Wire"),
            ("Save Location", save_dir),
        ],
    )
    assert report["errors"] == [], report["errors"]
    assert report["outcome"] == "checked"
    assert report["started"] is False
    assert report["start_allowed"] is False
    assert report["data_path"] == ""
    assert len(report["fields"]) == 12
    assert app.entries["Sample Name"].get() == "Resistor_1k"
    assert app.entries["Max Current"].get() == "100"
    assert app.entries["Step Current"].get() == "10"
    assert app.entries["Num Loops"].get() == "2"
    assert app.sweep_type_cb.get() == runner.IV_K2400_LOOP_CANONICAL
    assert app.keithley_combobox.get() == "GPIB0::24::INSTR"
    assert app.terminals_cb.get() == "Front"
    assert app.sense_mode_cb.get() == "2-Wire"
    assert app.file_location_path == save_dir


def test_iv_k2400_semantic_unit_duplicate_and_active_when_guards():
    _ns, app, _root = _build_mapped_gui("IV_K2400_GUI")

    # Unit suffix & underscore rejected atomically (no partial fill)
    bad = runner.check_app(
        app,
        "IV_K2400_GUI",
        [("Sample Name", "ShouldNotStick"), ("Max Current (uA)", "1 mA")],
    )
    assert bad["errors"] and "uA" in bad["errors"][0]
    assert app.entries["Sample Name"].get() == ""

    bad_under = runner.check_app(app, "IV_K2400_GUI", [("Num Loops", "1_0")])
    assert bad_under["errors"] and "underscore" in bad_under["errors"][0]

    # Semantic bounds, bad VISA, nonexistent/relative save dir
    for field_name, val in (
        ("Compliance (V)", "99999"),
        ("Num Loops", "-3"),
        ("Delay (s)", "-1"),
        ("Keithley 2400 VISA", "banana"),
        ("Save Location", "Z:/definitely_nonexistent_pica_dir"),
        ("Save Location", "relative/dir"),
    ):
        rep = runner.check_app(app, "IV_K2400_GUI", [(field_name, val)])
        assert rep["errors"], f"Expected error for {field_name}={val!r}"

    # Alias duplicate (M4)
    dup = runner.check_app(app, "IV_K2400_GUI", [("Loops", "2"), ("Num Loops", "7")])
    assert dup["errors"] and "set twice" in dup["errors"][0]

    # Hidden/ignored Custom List while Sweep Type != Custom List (M3)
    ignored = runner.check_app(
        app, "IV_K2400_GUI", [("Custom Current List (uA)", "0, 10, 20, 0")]
    )
    assert ignored["errors"] and "only active when" in ignored["errors"][0]

    # Max Current set alongside Sweep Type=Custom List rejected atomically (M3)
    conflict = runner.check_app(
        app,
        "IV_K2400_GUI",
        [("Max Current (uA)", "50"), ("Sweep Type", "Custom List")],
    )
    assert conflict["errors"] and "inactive when" in conflict["errors"][0]
    assert app.sweep_type_cb.get() == "-Max to Max"

    # Reversed order: Custom Current List BEFORE Sweep Type=Custom List succeeds (M2)
    ok_rev = runner.check_app(
        app,
        "IV_K2400_GUI",
        [("Custom Current List (uA)", "0, 10, 20, 0"), ("Sweep Type", "Custom List")],
    )
    assert ok_rev["errors"] == [], ok_rev["errors"]
    assert app.custom_list_text.get("1.0", "end").strip() == "0, 10, 20, 0"


# ------------------------------------------------------------ Pilot 2: RT_K2400_L350_T_Control_GUI

def test_rt_k2400_l350_check_handles_disabled_save_location_units_and_visa_dup(tmp_path):
    _ns, app, _root = _build_mapped_gui("RT_K2400_L350_T_Control_GUI")
    save_dir = str(tmp_path)
    assert runner.widget_is_disabled(app.entries["Save Location"]) is True
    report = runner.check_app(
        app,
        "RT_K2400_L350_T_Control_GUI",
        [
            ("Sample Name", "STO_Film"),
            ("Save Location", save_dir),
            ("Start Temp (K)", "295"),
            ("End Temp (K)", "350"),
            ("Ramp Rate (K/min)", "1.5"),
            ("Safety Cutoff (K)", "360"),
            ("Source Current (mA)", "0.25"),
            ("Compliance (V)", "5"),
            ("Logging Delay (s)", "2"),
            ("Terminals", "Front"),
            ("Sensing", "2-Wire"),
            ("Lakeshore VISA", "GPIB0::12::INSTR"),
            ("Keithley 2400 VISA", "GPIB0::24::INSTR"),
        ],
    )
    assert report["errors"] == [], report["errors"]
    assert report["outcome"] == "checked"
    assert len(report["fields"]) == 13
    assert app.entries["Save Location"].get() == save_dir
    assert runner.widget_is_disabled(app.entries["Save Location"]) is True
    assert app.ls_cb.get() == "GPIB0::12::INSTR"
    assert app.k2400_cb.get() == "GPIB0::24::INSTR"

    # Unit mismatch, over-current, zero delay, duplicate VISA
    for pairs in (
        [("Source Current (mA)", "250 uA")],
        [("Source Current (mA)", "5000")],
        [("Logging Delay (s)", "0")],
        [("Lakeshore VISA", "GPIB0::12::INSTR"), ("Keithley 2400 VISA", "GPIB0::12::INSTR")],
    ):
        bad = runner.check_app(app, "RT_K2400_L350_T_Control_GUI", pairs)
        assert bad["errors"], f"Expected error for {pairs}"


# ------------------------------------------------------------ Pilot 3: Step_Frequency_Scan_E4980A_GUI

def test_step_freq_e4980a_check_atomic_modes_bounds_and_dedup_warning(tmp_path):
    _ns, app, _root = _build_mapped_gui("Step_Frequency_Scan_E4980A_GUI")
    save_dir = str(tmp_path)

    # Atomic failure: Sample Name must stay 'Sample' when Fixed Rate fails under Adaptive
    dis = runner.check_app(
        app,
        "Step_Frequency_Scan_E4980A_GUI",
        [("Sample Name", "ShouldNotStick"), ("Fixed Rate (K/min)", "1.5")],
    )
    assert dis["errors"] and "only active when" in dis["errors"][0]
    assert app.lcr_entries["sample_name"].get() == "Sample"

    # Reversed order works: Fixed Rate before Ramp Mode=Fixed (M2)
    report = runner.check_app(
        app,
        "Step_Frequency_Scan_E4980A_GUI",
        [
            ("Fixed Rate (K/min)", "1.5"),
            ("Ramp Mode", "Fixed"),
            ("Setpoints (K)", "300, 100, 200"),
            ("Order", "Descending"),
            ("Auto PID", "off"),
            ("ALC", "false"),
            ("Open/Short Corr", "0"),
            ("Aperture", "LONG"),
            ("Cable (m)", "2"),
            ("Lakeshore VISA", "GPIB0::12::INSTR"),
            ("LCR VISA", "GPIB0::17::INSTR"),
            ("Save Location", save_dir),
        ],
    )
    assert report["errors"] == [], report["errors"]
    assert len(report["fields"]) == 31
    assert list(app.listbox.get(0, "end")) == ["300.00", "200.00", "100.00"]
    assert app.ramp_mode_var.get() == "fixed"
    assert app.entries["rate"]["entry"].get() == "1.5"
    assert app.var_auto_pid.get() is False
    assert app.var_alc.get() is False
    assert app.var_corr.get() is False
    assert app.save_dir == save_dir
    assert save_dir in app.save_dir_lbl.cget("text")

    # Semantic bounds & bad ramp table
    for field_name, val in (
        ("Setpoints (K)", "-5, 900"),
        ("Max Temp (K)", "5000"),
        ("Low-T Caps (K:K/min)", "garbage"),
    ):
        bad = runner.check_app(app, "Step_Frequency_Scan_E4980A_GUI", [(field_name, val)])
        assert bad["errors"], f"Expected error for {field_name}={val!r}"

    # Rounding / deduplication warning (L4)
    dedup = runner.check_app(
        app, "Step_Frequency_Scan_E4980A_GUI", [("Setpoints (K)", "4.206, 4.2061")]
    )
    assert dedup["errors"] == []
    assert dedup["warnings"] and "deduplication" in dedup["warnings"][0]


# ------------------------------------------------------------ --start safety & outcomes (H2, H3, M5)

def test_start_is_blocked_unless_in_start_allowlist():
    ns, app, _root = _build_mapped_gui("IV_K2400_GUI")
    report = runner.apply_request(
        app, "IV_K2400_GUI", [("Sample Name", "A")], start=True, echo=False, module_ns=ns
    )
    assert report["started"] is False
    assert report["outcome"] == "rejected"
    assert any("START_ALLOWLIST" in e for e in report["errors"])
    assert app.entries["Sample Name"].get() == ""


def test_start_captures_validation_messagebox_including_kwargs_and_never_false_started():
    ns, app, _root = _build_mapped_gui("IV_K2400_GUI")
    with mock.patch.object(runner, "START_ALLOWLIST", frozenset({"IV_K2400_GUI"})):
        report = runner.apply_request(
            app, "IV_K2400_GUI", [], start=True, echo=False, module_ns=ns
        )
    assert report["started"] is False
    assert report["outcome"] == "rejected"
    assert any("Sample Name" in e for e in report["errors"])

    # Keyword-argument showerror (M5)
    mb = ns["messagebox"]
    app.start_button.configure(
        command=lambda: mb.showerror(title="KW Err", message="Bad limit")
    )
    with mock.patch.object(runner, "START_ALLOWLIST", frozenset({"IV_K2400_GUI"})):
        kw_rep = runner.apply_request(
            app, "IV_K2400_GUI", [], start=True, echo=False, module_ns=ns
        )
    assert kw_rep["started"] is False
    assert kw_rep["outcome"] == "rejected"
    assert any("KW Err: Bad limit" in e for e in kw_rep["errors"])


def test_start_never_auto_accepts_confirmations_and_askyesnocancel_returns_none():
    ns, app, _root = _build_mapped_gui("IV_K2400_GUI")
    mb = ns["messagebox"]
    seen = {}

    def _ask_all():
        seen["yesno"] = mb.askyesno(title="Confirm", message="Apply HV?")
        seen["ync"] = mb.askyesnocancel(title="Save?", message="Save before start?")
        if seen["yesno"]:
            app.is_running = True

    app.start_button.configure(command=_ask_all)
    with mock.patch.object(runner, "START_ALLOWLIST", frozenset({"IV_K2400_GUI"})):
        report = runner.apply_request(
            app, "IV_K2400_GUI", [], start=True, echo=False, module_ns=ns
        )
    assert seen["yesno"] is False
    assert seen["ync"] is None
    assert app.is_running is False
    assert report["started"] is False
    assert report["outcome"] == "rejected"
    assert any("Blocked confirmation dialog" in e for e in report["errors"])


def test_start_running_with_warning_reports_started_with_warnings_h3():
    ns, app, _root = _build_mapped_gui("IV_K2400_GUI")
    mb = ns["messagebox"]

    def _warn_then_run():
        mb.showwarning("Heads Up", "Using fallback range")
        app.is_running = True
        app.data_filepath = "C:/lab/data/Warn_IV.dat"

    app.start_button.configure(command=_warn_then_run)
    with mock.patch.object(runner, "START_ALLOWLIST", frozenset({"IV_K2400_GUI"})):
        report = runner.apply_request(
            app, "IV_K2400_GUI", [], start=True, echo=False, module_ns=ns
        )
    assert report["started"] is True
    assert report["outcome"] == "started_with_warnings"
    assert report["errors"] == []
    assert any("Heads Up: Using fallback range" in w for w in report["warnings"])
    assert report["data_path"] == "C:/lab/data/Warn_IV.dat"


def test_start_captures_tk_callback_exception_even_if_running_flag_set_h2():
    ns, app, root = _build_mapped_gui("IV_K2400_GUI")
    root.report_callback_exception = lambda exc, val, tb: None

    def _crash_after_flag():
        app.is_running = True
        root.report_callback_exception(RuntimeError, RuntimeError("worker init failed"), None)

    app.start_button.configure(command=_crash_after_flag)
    with mock.patch.object(runner, "START_ALLOWLIST", frozenset({"IV_K2400_GUI"})):
        report = runner.apply_request(
            app, "IV_K2400_GUI", [], start=True, echo=False, module_ns=ns, root=root
        )
    assert report["outcome"] == "failed"
    assert report["started"] is True
    assert any("worker init failed" in e for e in report["errors"])
    assert any("still reports running state" in e for e in report["errors"])


def test_start_reports_start_accepted_and_data_path_when_clean():
    ns, app, _root = _build_mapped_gui("IV_K2400_GUI")

    def _fake_start():
        app.is_running = True
        app.data_filepath = "C:/lab/data/Test_IV.dat"

    app.start_button.configure(command=_fake_start)
    with mock.patch.object(runner, "START_ALLOWLIST", frozenset({"IV_K2400_GUI"})):
        report = runner.apply_request(
            app,
            "IV_K2400_GUI",
            [("Sample Name", "Test")],
            start=True,
            echo=False,
            module_ns=ns,
        )
    assert report["errors"] == []
    assert report["started"] is True
    assert report["outcome"] == "start_accepted"
    assert report["data_path"] == "C:/lab/data/Test_IV.dat"


# ------------------------------------------------------------ CLI main()

def test_cli_list_modules_errors_and_flag_inside_set_value():
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = runner.main(["--list-modules", "--json"])
    assert rc == 0
    payload = json.loads(out.getvalue())
    stems = {m["module"] for m in payload["modules"]}
    assert stems == set(runner.MAPPED_MODULES)
    assert all(m["start_allowed"] is False for m in payload["modules"])

    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        rc = runner.main(["Unknown_GUI", "--check"])
    assert rc == 2 and "not a mapped module" in err.getvalue()

    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        rc = runner.main(["IV_K2400_GUI", "--set", "Sample Name=A", "--start"])
    assert rc == 2 and "START_ALLOWLIST" in err.getvalue()

    # --source or --list-modules inside a --set value must not be hijacked
    source, filtered = runner._extract_runner_flags(
        ["IV_K2400_GUI", "--set", "Sample Name=--source", "--source", "console"]
    )
    assert source == "console"
    assert filtered == ["IV_K2400_GUI", "--set", "Sample Name=--source"]


def test_cli_check_json_and_crash_fallback_l2():
    out = io.StringIO()
    with mock.patch.dict(sys.modules, _fake_tk_with_listbox()), \
            contextlib.redirect_stdout(out):
        rc = runner.main([
            "IV_K2400_GUI",
            "--check",
            "--json",
            "--set",
            "Sample Name=CLI_Test",
            "--set",
            "Max Current (uA)=50",
        ])
    assert rc == 0
    report = json.loads(out.getvalue().strip().splitlines()[-1])
    assert report["module"] == "IV_K2400_GUI"
    assert report["errors"] == []
    assert report["start_allowed"] is False

    # Crash during --check --json must still emit valid JSON with errors (L2)
    out2 = io.StringIO()
    with mock.patch.object(runner, "run_check_in_process", side_effect=RuntimeError("tk boom")), \
            contextlib.redirect_stdout(out2):
        rc2 = runner.main(["IV_K2400_GUI", "--check", "--json"])
    assert rc2 == 1
    crash_report = json.loads(out2.getvalue().strip().splitlines()[-1])
    assert crash_report["outcome"] == "failed"
    assert any("tk boom" in e for e in crash_report["errors"])


def test_cli_interactive_path_runs_delayed_apply_and_prints_outcome():
    out = io.StringIO()
    fake_log = mock.MagicMock()
    prev_cwd = os.getcwd()
    try:
        with mock.patch.dict(sys.modules, _fake_tk_with_listbox()), \
                runner.stub_visa_for_check(), \
                mock.patch.object(runner, "_setup_interactive_hooks", return_value=fake_log), \
                contextlib.redirect_stdout(out):
            orig_mainloop = sys.modules["tkinter"].Tk.mainloop

            def _run_scheduled_after(self):
                for _ms, fn, args in list(self.after_calls):
                    if callable(fn) and getattr(fn, "__name__", "") == "_do_apply":
                        fn(*args)

            with mock.patch.object(sys.modules["tkinter"].Tk, "mainloop", _run_scheduled_after):
                rc = runner.main(["IV_K2400_GUI", "--set", "Sample Name=Interactive_OK"])
            assert orig_mainloop is not None
    finally:
        os.chdir(prev_cwd)
    assert rc == 0
    assert "PARAMETER API OUTCOME: outcome=filled started=False" in out.getvalue()
    fake_log.close.assert_called_once_with("window closed")


if __name__ == "__main__":
    sup.run_module_tests(dict(globals()))
