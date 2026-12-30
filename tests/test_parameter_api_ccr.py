"""
Tests for the PARAMETER API BLOCK of the 16 _CCR modules (Issue #53 X).

The block fills a module's inputs from the command line and optionally
presses its own Start button. These tests check that:
  * the block is byte-identical (and ASCII) in every _CCR module and is
    wired into main() so that, without a '--' flag, main() starts as before;
  * the command grammar parses as documented and rejects bad input;
  * a bad field name or value fills nothing and starts nothing;
  * --start presses the module's own Start button (same Start path, same
    validation), and --check never starts and never opens VISA.

No real window is opened: the GUIs are built on the fake tkinter in
tests/parameter_api_test_support.py. Runnable as plain python too.
"""

import contextlib
import io
import json
import os
import sys
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import parameter_api_test_support as sup  # noqa: E402

REF_REL, REF_CLS = sup.CCR_MODULES[10]          # RT_K2400_CCR_T_Control_GUI


def _ref():
    return sup.load_with_fake_tk(REF_REL)


def _fields_by_name(mod, root, app):
    return {f['name']: f for f in mod.api_discover_fields(root, app)}


# ------------------------------------------------------------ block identity

def test_api_block_identical_ascii_and_once_in_every_ccr_module():
    ref = sup.api_block(sup.CCR_FILES[0])
    ref.encode('ascii')
    for rel in sup.CCR_FILES:
        text = sup.read_text(rel)
        assert text.count("# PARAMETER API BLOCK") == 1, rel
        assert text.count(sup.API_END) == 1, rel
        assert sup.api_block(rel) == ref, f"{rel}: PARAMETER API BLOCK drifted"


def test_console_list_matches_the_ccr_modules():
    with open(os.path.join(sup.ROOT, "pica", "utils", "PICA_Console_GUI.py"), encoding="utf-8") as f:
        text = f.read()
    for rel in sup.CCR_FILES:
        sub = rel[len("pica/"):]
        assert f'"{sub}"' in text, f"PICA Console does not list {sub}"


def test_main_calls_api_only_behind_the_flag_check():
    for rel in sup.CCR_FILES:
        text = sup.read_text(rel)
        main = text[text.rindex("\ndef main():"):]
        lines = [ln.strip() for ln in main.splitlines()[2:5]]
        assert lines[0].startswith("if api_wants_cli():"), rel
        assert lines[1].startswith("raise SystemExit(api_main("), rel
        assert lines[2] == "root = tk.Tk()", rel


def test_no_flag_means_old_behaviour():
    mod = _ref()
    assert mod.api_wants_cli([]) is False
    assert mod.api_wants_cli(["C:/data/run.csv"]) is False      # stray words: as before
    assert mod.api_wants_cli(["--set", "Sample Name=Sample_A"]) is True
    assert mod.api_wants_cli(["--check"]) is True
    assert mod.api_wants_cli(["-h"]) is True
    assert mod.api_wants_cli(["--strat"]) is True                # a typo is reported, not ignored
    with mock.patch.object(mod._api_sys, "argv", ["x.py"]):
        assert mod.api_wants_cli() is False


# ------------------------------------------------------------ grammar

def test_parse_set_cmd_start_check_json():
    mod = _ref()
    req = mod.api_parse_argv(["--set", "Sample Name=Sample_A", "--set=Ramp Rate (K/min) = 2",
                              "--cmd", " Target Temp (K)=300 ; ; START ", "--json"])
    assert req['sets'] == [("Sample Name", "Sample_A"), ("Ramp Rate (K/min)", "2"),
                           ("Target Temp (K)", "300")]
    assert req['start'] is True and req['json'] is True and req['check'] is False
    req = mod.api_parse_argv(["--start"])
    assert req['start'] is True and req['sets'] == []
    assert mod.api_parse_argv(["--help"])['help'] and mod.api_parse_argv(["-h"])['help']


def test_set_value_may_hold_equals_and_semicolon():
    mod = _ref()
    req = mod.api_parse_argv(["--set", "Rate cap value=20:0.3; 60:0.5", "--set", "X=a=b"])
    assert req['sets'] == [("Rate cap value", "20:0.3; 60:0.5"), ("X", "a=b")]


def test_field_names_are_cleaned():
    mod = _ref()
    assert mod.api_clean("  Sample   Name : ") == "Sample Name"
    assert mod.api_key("SAMPLE name:") == mod.api_key("sample name")


def test_check_never_starts():
    mod = _ref()
    req = mod.api_parse_argv(["--check", "--cmd", "Sample Name=A; start", "--start"])
    assert req['check'] is True and req['start'] is False
    assert mod.api_parse_argv(["--list-fields"])['check'] is True


def test_parse_errors():
    mod = _ref()
    bad = (["--bogus"], ["Sample Name=A"], ["--set"], ["--cmd"], ["--set", "no equals"],
           ["--set", "=value"], ["--cmd", "A=1; go"],
           ["--set", "Sample Name=A", "--set", "sample name:=B"])
    for argv in bad:
        try:
            mod.api_parse_argv(argv)
        except mod.ApiError:
            continue
        raise AssertionError(f"{argv} was accepted")


def test_api_main_bad_argument_returns_2_without_a_window():
    mod = _ref()
    err = io.StringIO()
    with mock.patch.object(mod.tk, "Tk", side_effect=AssertionError("window built")), \
            contextlib.redirect_stderr(err):
        assert mod.api_main(object, ["--nope"]) == 2
    assert "PARAMETER API ERROR" in err.getvalue() and "Nothing was started" in err.getvalue()


def test_api_main_help():
    mod = _ref()
    out = io.StringIO()
    with mock.patch.object(mod.tk, "Tk", side_effect=AssertionError("window built")), \
            contextlib.redirect_stdout(out):
        assert mod.api_main(object, ["--help"]) == 0
    assert "--set" in out.getvalue() and "--check" in out.getvalue()


# ------------------------------------------------------------ every module

def test_every_module_fills_a_field_and_starts_through_its_start_button():
    for rel, cls_name in sup.CCR_MODULES:
        spy = []
        mod, app, root = sup.build_gui(rel, cls_name, start_spy=spy)
        assert getattr(app, 'start_button', None) is not None, rel
        fields = _fields_by_name(mod, root, app)
        assert len(fields) >= 10, rel
        if "Sample Name" in fields:
            name, value = "sample name", "Sample_A"
        else:
            name = next(n for n, f in fields.items() if f['kind'] == 'entry'
                        and not mod.api_is_disabled(f['widget']))
            value = "Test_10ohm"
        report = mod.api_apply(app, root, [(name, value)], start=False, echo=False)
        assert report['errors'] == [] and report['started'] is False, (rel, report)
        assert mod.api_field_value(mod.api_find_field(mod.api_discover_fields(root, app), name)) == value
        assert spy == [], rel                          # filling alone never starts
        report = mod.api_apply(app, root, [], start=True, echo=False)
        assert report['started'] is True and spy == ['START'], (rel, report)


def test_every_module_check_opens_no_visa_and_starts_nothing():
    for rel, cls_name in sup.CCR_MODULES:
        spy = []
        mod, app, root = sup.build_gui(rel, cls_name, start_spy=spy)
        fake_visa = mock.MagicMock(name="pyvisa")
        patches = [mock.patch.dict(sys.modules, {"pyvisa": fake_visa})]
        for attr in ("pyvisa", "pv"):
            if hasattr(mod, attr):
                patches.append(mock.patch.object(mod, attr, fake_visa))
        with contextlib.ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            report = mod.api_check(app, root, [])
        assert report['started'] is False and report['errors'] == [], rel
        assert spy == [], rel
        assert not fake_visa.ResourceManager.called, f"{rel}: --check opened VISA"
        assert report['fields'] and all('name' in f and 'kind' in f for f in report['fields'])
        json.dumps(report['fields'])                  # the console reads it as JSON


def test_every_module_uses_clear_ls350_and_ls340_field_names():
    required = {"LS350 Input", "Use LS340", "LS340 Address", "LS340 A", "LS340 B"}
    old_names = {"In", "LS340", "LS340 value", "LS340 Log A&B",
                 "LS340 Log A&B value", "B", "Ch A", "Ch B", "LS340 Ch A"}
    for rel, cls_name in sup.CCR_MODULES:
        mod, app, root = sup.build_gui(rel, cls_name)
        names = set(_fields_by_name(mod, root, app))
        missing = sorted(required - names)
        assert not missing, f"{rel}: missing clear LS350/LS340 field names: {missing}"
        stale = sorted(old_names & names)
        assert not stale, f"{rel}: still has old cryptic field names: {stale}"


# ------------------------------------------------------------ validation (K2400 heating)

def test_unknown_field_fills_nothing_and_does_not_start():
    spy = []
    mod, app, root = sup.build_gui(REF_REL, REF_CLS, start_spy=spy)
    before = app.entries["Sample Name"].get()
    report = mod.api_apply(app, root, [("Sample Name", "Sample_A"), ("Smaple Nmae", "x")],
                           start=True, echo=False)
    assert report['errors'] and "Unknown field 'Smaple Nmae'" in report['errors'][0]
    assert report['sets'] == [] and report['started'] is False and spy == []
    assert app.entries["Sample Name"].get() == before


def test_bad_choice_and_bad_box_value_are_rejected_before_filling():
    spy = []
    mod, app, root = sup.build_gui(REF_REL, REF_CLS, start_spy=spy)
    report = mod.api_apply(app, root, [("Sample Name", "Sample_A"), ("Sensing", "3-Wire"),
                                       ("Rate cap", "maybe")], start=True, echo=False)
    assert len(report['errors']) == 2, report
    assert "Choices: 4-Wire, 2-Wire" in report['errors'][0]
    assert "tick box" in report['errors'][1]
    assert report['sets'] == [] and spy == []


def test_choice_box_and_case_insensitive_values():
    mod, app, root = sup.build_gui(REF_REL, REF_CLS, start_spy=[])
    report = mod.api_apply(app, root, [("sensing", "2-wire"), ("K2400 terminals", "front"),
                                       ("Rate cap", "YES"), ("Rate cap value", "20:0.5")],
                           start=False, echo=False)
    assert report['errors'] == [], report
    assert app.sense_mode_var.get() == "2-Wire"
    assert app.terminals_var.get() == "Front"
    assert app.rate_cap_var.get() and app.rate_table_entry.get() == "20:0.5"


def test_greyed_out_field_stops_filling():
    spy = []
    mod, app, root = sup.build_gui(REF_REL, REF_CLS, start_spy=spy)
    assert not app.rate_cap_var.get()
    report = mod.api_apply(app, root, [("Sample Name", "Sample_A"), ("Rate cap value", "20:0.5")],
                           start=True, echo=False)
    assert report['errors'] and "greyed out" in report['errors'][0]
    assert [s['name'] for s in report['sets']] == ["Sample Name"]
    assert report['started'] is False and spy == []


def test_start_runs_the_modules_own_validation():
    """A value the window would refuse is refused the same way via the API."""
    mod, app, root = sup.build_gui(REF_REL, REF_CLS)            # real Start handler
    mod.messagebox.reset_mock()
    with mock.patch.object(mod.threading, "Thread", side_effect=AssertionError("run started")):
        report = mod.api_apply(app, root, [("Ramp Rate (K/min)", "abc")], start=True, echo=False)
    assert report['started'] is False                           # rejected -> never falsely started
    assert any("did not begin" in e for e in report['errors']), report
    assert mod.messagebox.showerror.called                      # the module said no
    assert mod.messagebox.showerror.call_args[0][0] == "Start Error"
    assert app.is_running is False


def test_every_module_reports_rejected_start_as_not_started_with_error():
    """Across all 18 CCR modules, a Start handler that refuses to begin reports started=False + error."""
    for rel, cls_name in sup.CCR_MODULES:
        mod = sup.load_with_fake_tk(rel)
        cls = getattr(mod, cls_name)
        handler = sup.start_handler_name(cls)
        spy = []

        def _reject_start(self):
            spy.append('REJECTED')
            self.is_running = False

        root = mod.tk.Tk()
        with mock.patch.object(cls, handler, _reject_start):
            app = cls(root)
        report = mod.api_apply(app, root, [], start=True, echo=False)
        assert spy == ['REJECTED'], rel
        assert report['started'] is False, (rel, report)
        assert any("did not begin" in e for e in report['errors']), (rel, report)


def test_start_callback_exception_reports_error_even_if_is_running_set():
    """A Tk callback exception during Start is captured, forwarded to prev_rce, and reported as an error."""
    mod, app, root = sup.build_gui(REF_REL, REF_CLS)

    forwarded = []

    def orig_rce(exc, val, tb):
        forwarded.append((exc, str(val)))

    root.report_callback_exception = orig_rce

    def _rce_crash():
        app.is_running = True
        root.report_callback_exception(RuntimeError, RuntimeError("boom"), None)

    app.start_button.config(command=_rce_crash)
    report = mod.api_apply(app, root, [], start=True, echo=False)
    assert root.report_callback_exception is orig_rce
    assert forwarded == [(RuntimeError, "boom")]
    assert report['started'] is True
    assert any("Start raised RuntimeError: boom" in e for e in report['errors']), report

    # Direct exception before is_running is set -> started=False + error
    app.is_running = False
    app.start_button.config(command=lambda: (_ for _ in ()).throw(ValueError("bad cfg")))
    report2 = mod.api_apply(app, root, [], start=True, echo=False)
    assert report2['started'] is False
    assert any("Start raised ValueError: bad cfg" in e for e in report2['errors']), report2


def test_api_main_check_json_prints_one_report_and_never_starts():
    mod = _ref()
    cls = getattr(mod, REF_CLS)
    out = io.StringIO()
    with mock.patch.object(cls, sup.start_handler_name(cls),
                           lambda self: (_ for _ in ()).throw(AssertionError("started"))), \
            contextlib.redirect_stdout(out):
        code = mod.api_main(cls, ["--check", "--json", "--cmd", "Sample Name=Sample_A; start"])
    assert code == 0
    report = json.loads(out.getvalue().strip().splitlines()[-1])
    assert report['module'] == "RT_K2400_CCR_T_Control_GUI"
    assert report['started'] is False and report['errors'] == []
    assert report['sets'] == [{'name': 'Sample Name', 'old': 'CCR_Sample', 'new': 'Sample_A'}]


def test_api_main_check_reports_errors_with_exit_1():
    mod = _ref()
    cls = getattr(mod, REF_CLS)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = mod.api_main(cls, ["--check", "--set", "Nope=1"])
    assert code == 1 and "Check FAILED" in out.getvalue()


def test_api_main_start_fills_then_presses_start_after_the_window_is_up():
    mod = _ref()
    cls = getattr(mod, REF_CLS)
    spy, roots = [], []
    real_tk = mod.tk.Tk

    def _accept_start(self):
        spy.append('START')
        self.is_running = True

    def make_root(*a, **k):
        roots.append(real_tk())
        return roots[-1]

    err = io.StringIO()
    with mock.patch.object(cls, sup.start_handler_name(cls), _accept_start), \
            mock.patch.object(mod.tk, "Tk", side_effect=make_root), \
            contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
        # Fake Tk mainloop returns before the 400 ms callback runs -> early-close exit 1
        assert mod.api_main(cls, ["--set", "Sample Name=Sample_A", "--start"]) == 1
        assert "window closed before the request ran" in err.getvalue()
        assert spy == []                                  # nothing before the window is up
        apply_calls = [c for c in roots[0].after_calls if c[0] == mod.API_APPLY_DELAY_MS]
        assert len(apply_calls) == 1
        apply_calls[0][1]()
    assert spy == ['START']


def test_api_main_returns_1_and_prints_outcome_on_error_or_rejected_start():
    mod = _ref()
    cls = getattr(mod, REF_CLS)
    real_tk = mod.tk.Tk

    def make_running_root(*a, **k):
        r = real_tk()

        def _run_scheduled():
            for c in list(r.after_calls):
                if c[0] == mod.API_APPLY_DELAY_MS:
                    c[1]()

        r.mainloop = _run_scheduled
        return r

    # 1. Unknown field -> exit 1 + FAILED outcome line
    out, err = io.StringIO(), io.StringIO()
    with mock.patch.object(mod.tk, "Tk", side_effect=make_running_root), \
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = mod.api_main(cls, ["--set", "Nope=1"])
    assert code == 1
    assert "PARAMETER API OUTCOME: RT_K2400_CCR_T_Control_GUI -> FAILED" in err.getvalue()

    # 2. Real Start validation rejection -> exit 1 + started=False
    out, err = io.StringIO(), io.StringIO()
    with mock.patch.object(mod.tk, "Tk", side_effect=make_running_root), \
            mock.patch.object(mod.threading, "Thread", side_effect=AssertionError("run started")), \
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = mod.api_main(cls, ["--set", "Ramp Rate (K/min)=abc", "--start"])
    assert code == 1
    assert "PARAMETER API OUTCOME: RT_K2400_CCR_T_Control_GUI -> FAILED" in err.getvalue()
    assert "started=False" in err.getvalue()

    # 3. Accepted Start -> exit 0 + START ACCEPTED outcome line
    def _accept_start(self):
        self.is_running = True

    out, err = io.StringIO(), io.StringIO()
    with mock.patch.object(mod.tk, "Tk", side_effect=make_running_root), \
            mock.patch.object(cls, sup.start_handler_name(cls), _accept_start), \
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = mod.api_main(cls, ["--set", "Sample Name=Sample_A", "--start"])
    assert code == 0
    assert "PARAMETER API OUTCOME: RT_K2400_CCR_T_Control_GUI -> START ACCEPTED" in out.getvalue()
    assert "started=True" in out.getvalue()

    # 4. Clean fill-only -> exit 0 + FILLED outcome line
    out, err = io.StringIO(), io.StringIO()
    with mock.patch.object(mod.tk, "Tk", side_effect=make_running_root), \
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = mod.api_main(cls, ["--set", "Sample Name=Sample_B"])
    assert code == 0
    assert "PARAMETER API OUTCOME: RT_K2400_CCR_T_Control_GUI -> FILLED" in out.getvalue()
    assert "started=False" in out.getvalue()

    # 5. Non-ApiError exception while filling (e.g. TclError) -> exit 1 + traceback + FAILED outcome
    out, err = io.StringIO(), io.StringIO()
    with mock.patch.object(mod.tk, "Tk", side_effect=make_running_root), \
            mock.patch.object(mod, "api_set_field", side_effect=RuntimeError("widget destroyed")), \
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = mod.api_main(cls, ["--set", "Sample Name=Sample_C"])
    assert code == 1
    assert "RuntimeError: widget destroyed" in err.getvalue()
    assert "Traceback (most recent call last):" in err.getvalue()
    assert "PARAMETER API OUTCOME: RT_K2400_CCR_T_Control_GUI -> FAILED" in err.getvalue()

    # 6. Window closed before the 400 ms callback runs -> exit 1 + early-close FAILED outcome
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = mod.api_main(cls, ["--set", "Sample Name=Sample_D"])
    assert code == 1
    assert (
        "PARAMETER API OUTCOME: RT_K2400_CCR_T_Control_GUI -> FAILED "
        "(window closed before the request ran)"
    ) in err.getvalue()


def test_stage2b_heating_dry_run_shows_315_and_tlimit_on_without_writing():
    """Stage 2B: --check dry run on all 10 CCR heating programs reports
    Safety Max / Safety Cutoff = 315 and LS350 TLIMIT = True, and opens no VISA."""
    heating = [
        (rel, cls_name) for rel, cls_name in sup.CCR_MODULES
        if "Sensing" not in rel and "Passive" not in rel
    ]
    assert len(heating) == 10
    for rel, cls_name in heating:
        spy = []
        mod, app, root = sup.build_gui(rel, cls_name, start_spy=spy)
        fake_visa = mock.MagicMock(name="pyvisa")
        patches = [mock.patch.dict(sys.modules, {"pyvisa": fake_visa})]
        for attr in ("pyvisa", "pv"):
            if hasattr(mod, attr):
                patches.append(mock.patch.object(mod, attr, fake_visa))
        with contextlib.ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            report = mod.api_check(app, root, [])
        assert report["errors"] == [] and report["started"] is False and spy == [], (rel, report)
        assert not fake_visa.ResourceManager.called, rel
        by_name = {f["name"]: f["value"] for f in report["fields"]}
        assert by_name["LS350 TLIMIT"] == "on", (rel, by_name)
        smax_key = next(k for k in by_name if k.lower() in ("safety max", "safety cutoff (k)", "max_temp"))
        assert by_name[smax_key] == "315", (rel, smax_key, by_name.get(smax_key))


def test_stage3_heating_dry_run_lists_and_sets_out1_limit_without_writing():
    """Stage 3: all 10 CCR heating programs expose the Out 1 current limit fields
    via the Parameter API, allow setting them, and --check writes nothing."""
    heating = [
        (rel, cls_name) for rel, cls_name in sup.CCR_MODULES
        if "Sensing" not in rel and "Passive" not in rel
    ]
    assert len(heating) == 10
    for rel, cls_name in heating:
        spy = []
        mod, app, root = sup.build_gui(rel, cls_name, start_spy=spy)
        fake_visa = mock.MagicMock(name="pyvisa")
        patches = [mock.patch.dict(sys.modules, {"pyvisa": fake_visa})]
        for attr in ("pyvisa", "pv"):
            if hasattr(mod, attr):
                patches.append(mock.patch.object(mod, attr, fake_visa))
        sets = [
            ("Change Out 1 current limit", "on"),
            ("Max current", "User"),
            ("User current (A)", "1.2"),
            ("Heater rated for (W)", "50"),
        ]
        with contextlib.ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            report = mod.api_check(app, root, sets)
        assert report["errors"] == [] and report["started"] is False and spy == [], (rel, report)
        assert not fake_visa.ResourceManager.called, rel
        before = {f["name"]: f for f in report["fields"]}
        assert before["Change Out 1 current limit"]["value"] == "off", rel
        assert before["Max current"]["disabled"] is True, rel
        assert before["User current (A)"]["value"] == "1.0", rel
        assert before["User current (A)"]["disabled"] is True, rel
        assert before["Heater rated for (W)"]["value"] == "", rel
        assert before["Heater rated for (W)"]["disabled"] is False, rel
        assert app.htr_edit_var.get() is True, rel
        assert app.htr_cur_var.get() == "User", rel
        assert app.htr_user_entry.get() == "1.2", rel
        assert app.htr_rated_entry.get() == "50", rel


if __name__ == "__main__":
    sup.run_module_tests(dict(globals()))
