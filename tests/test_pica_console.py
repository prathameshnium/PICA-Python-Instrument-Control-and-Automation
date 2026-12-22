"""
Tests for pica/utils/PICA_Console_GUI.py (Issue #53 X).

The console parses a pasted parameter-API command, shows the target module,
each field and what will happen, asks the module for a --check --json dry
run, and only then allows Launch. These tests check its parser against the
module's own, the preview logic, and the window logic on a fake tkinter
(no real window; the dry run and the launch are mocked or run in-process).
Runnable as plain python too.
"""

import ast
import contextlib
import importlib.util
import io
import os
import sys
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import parameter_api_test_support as sup  # noqa: E402

CONSOLE_REL = "pica/utils/PICA_Console_GUI.py"
K2400_REL, K2400_CLS = sup.CCR_MODULES[10]       # RT_K2400_CCR_T_Control_GUI
PARSER_FUNCS = ("api_clean", "api_key", "api_split_command", "api_split_pair", "api_parse_argv")
_console = {}


def console():
    """The console module, imported on the fake tkinter (cached)."""
    if "mod" not in _console:
        spec = importlib.util.spec_from_file_location(
            "pica_console_under_test", os.path.join(sup.ROOT, CONSOLE_REL))
        mod = importlib.util.module_from_spec(spec)
        with mock.patch.dict(sys.modules, sup.make_fake_tk()):
            spec.loader.exec_module(mod)
        _console["mod"] = mod
    return _console["mod"]


def _func_sources(text):
    tree = ast.parse(text)
    return {n.name: ast.get_source_segment(text, n) for n in tree.body
            if isinstance(n, (ast.FunctionDef, ast.ClassDef))}


# ------------------------------------------------------------ parser copy

def test_parser_copy_matches_the_module_block():
    block = _func_sources(sup.api_block(K2400_REL))
    mine = _func_sources(sup.read_text(CONSOLE_REL))
    for name in PARSER_FUNCS + ("ApiError",):
        assert mine.get(name) == block[name], f"PICA Console {name} differs from the API block"
    c, m = console(), sup.load_with_fake_tk(K2400_REL)
    assert c.API_HELP_FLAGS == m.API_HELP_FLAGS


def test_console_has_no_instrument_code():
    text = sup.read_text(CONSOLE_REL)
    assert "pyvisa" not in text.replace("no VISA code", "")
    text.encode("ascii")


def test_every_listed_module_exists_and_has_the_block():
    c = console()
    assert len(c.CCR_MODULES) == len(sup.CCR_FILES) == 18
    for stem in c.CCR_MODULES:
        path = c.module_path(stem)
        assert os.path.isfile(path), path
        with open(path, encoding="utf-8") as f:
            assert "# PARAMETER API BLOCK" in f.read(), stem


# ------------------------------------------------------------ parsing a pasted command

def test_parse_full_command_line_with_windows_path():
    c = console()
    text = ('C:\\Python310\\python.exe -u "F:\\PICA\\pica\\keithley\\k2400\\RT_K2400_CCR_T_Control_GUI.py" '
            '--set "Sample Name=Sample_A" --cmd "Ramp Rate (K/min)=2; start"')
    p = c.parse_console_command(text)
    assert p['error'] is None, p
    assert p['stem'] == "RT_K2400_CCR_T_Control_GUI"
    assert p['req']['sets'] == [("Sample Name", "Sample_A"), ("Ramp Rate (K/min)", "2")]
    assert p['req']['start'] is True
    assert p['args'] == ["--set", "Sample Name=Sample_A", "--cmd", "Ramp Rate (K/min)=2; start"]


def test_parse_stem_any_case_and_default_module():
    c = console()
    p = c.parse_console_command('rt_k2400_ccr_t_control_gui --set "Sample Name=Sample_A"')
    assert p['stem'] == "RT_K2400_CCR_T_Control_GUI" and p['error'] is None
    p = c.parse_console_command('--set "Sample Name=Sample_A"', default_stem="T_Sensing_CCR_GUI")
    assert p['stem'] == "T_Sensing_CCR_GUI" and p['error'] is None
    assert p['req']['start'] is False


def test_parse_errors_are_messages_not_exceptions():
    c = console()
    cases = {
        '--set "Sample Name=A"': "No module",
        'NonExistent_Module_GUI --start': "not one of the CCR modules",
        'RT_K2400_CCR_T_Control_GUI': "Nothing to do",
        'RT_K2400_CCR_T_Control_GUI --set "Sample Name=A': "Could not split",
        'RT_K2400_CCR_T_Control_GUI --bogus': "Unknown argument",
        'RT_K2400_CCR_T_Control_GUI --check': "console runs the check",
        'RT_K2400_CCR_T_Control_GUI --help': "console runs the check",
        'RT_K2400_CCR_T_Control_GUI --set "A=1" --set "a=2"': "set twice",
    }
    for text, expect in cases.items():
        p = c.parse_console_command(text)
        assert p['error'] and expect in p['error'], (text, p['error'])


def test_action_text_says_whether_start_is_pressed():
    c = console()
    assert "NOT pressed" in c.action_text({'sets': [("A", "1")], 'start': False})
    assert "press Start" in c.action_text({'sets': [("A", "1"), ("B", "2")], 'start': True})
    assert "2 fields" in c.action_text({'sets': [("A", "1"), ("B", "2")], 'start': True})
    assert "error" in c.action_text(None)


def test_check_argv_keeps_fields_and_drops_start():
    c = console()
    argv = c.check_argv("RT_K2400_CCR_T_Control_GUI",
                        ["--set", "Sample Name=A", "--start", "--cmd", "B=1; start", "--set=C=2"])
    assert argv[0] == sys.executable and argv[1] == c.module_path("RT_K2400_CCR_T_Control_GUI")
    assert argv[2:4] == ["--check", "--json"]
    assert argv[4:] == ["--set", "Sample Name=A", "--cmd", "B=1; start", "--set=C=2"]
    assert "--start" not in argv
    launch = c.launch_argv("RT_K2400_CCR_T_Control_GUI", ["--start"])
    assert launch[0] == sys.executable and launch[1] == "-c"
    assert "run_script_process" in launch[2]
    assert launch[4] == c.module_path("RT_K2400_CCR_T_Control_GUI")
    assert launch[5:] == ["--start"]


def test_read_check_output_takes_the_last_json_line():
    c = console()
    out = 'GPIB warning\n{"bad json\n{"sets": [], "errors": [], "fields": []}\n'
    assert c.read_check_output(out) == {"sets": [], "errors": [], "fields": []}
    assert c.read_check_output("no report here") is None


def test_run_check_reports_a_missing_report():
    c = console()
    done = mock.MagicMock(stdout="", stderr="Traceback ...\nNameError: x")
    with mock.patch.object(c.subprocess, "run", return_value=done) as run:
        report, error = c.run_check("T_Sensing_CCR_GUI", ["--set", "A=1"])
    assert report is None and "NameError" in error
    assert run.call_args[0][0][2:4] == ["--check", "--json"]


# ------------------------------------------------------------ end to end with a module

def _module_check_json(args):
    """The K2400 module's own --check --json output, run in-process on the fake Tk."""
    mod = sup.load_with_fake_tk(K2400_REL)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        mod.api_main(getattr(mod, K2400_CLS), ["--check", "--json"] + list(args))
    return out.getvalue()


def test_end_to_end_preview_against_the_modules_check():
    c = console()
    p = c.parse_console_command('RT_K2400_CCR_T_Control_GUI --set "sample name=Sample_A" '
                                '--cmd "Sensing=2-wire; start"')
    assert p['error'] is None
    stdout = _module_check_json(c.check_argv(p['stem'], p['args'])[4:])
    done = mock.MagicMock(stdout=stdout, stderr="")
    with mock.patch.object(c.subprocess, "run", return_value=done):
        report, error = c.run_check(p['stem'], p['args'])
    assert error is None and report['errors'] == [] and report['started'] is False
    rows = c.preview_rows(p['req'], report)
    assert rows == [("Sample Name", "CCR_Sample", "Sample_A", "ok"),
                    ("Sensing", "4-Wire", "2-Wire", "ok")]


def test_end_to_end_preview_shows_module_errors():
    c = console()
    p = c.parse_console_command('RT_K2400_CCR_T_Control_GUI --set "Nope=1" --set "Sensing=3-Wire"')
    report = c.read_check_output(_module_check_json(c.check_argv(p['stem'], p['args'])[4:]))
    assert len(report['errors']) == 2
    rows = c.preview_rows(p['req'], report)
    assert rows[0][0] == "Nope" and "not found" in rows[0][3]
    assert rows[1][0] == "Sensing" and "not filled" in rows[1][3]
    assert c.preview_rows(p['req'])[0][1] == "(checking...)"


# ------------------------------------------------------------ the window logic (fake Tk)

def _app():
    c = console()
    root = c.tk.Tk()
    return c, c.PICAConsoleApp(root), root


def _type(app, text):
    app.cmd_text.delete('1.0', 'end')
    app.cmd_text.insert('1.0', text)


def _status(app):
    return app.status.get('1.0', 'end')


def _run_preview(c, app, check_result):
    with mock.patch.object(c, "run_check", return_value=check_result), \
            mock.patch.object(c.threading, "Thread") as thread:
        app.preview()
        target = thread.call_args[1]['target']
        args = thread.call_args[1]['args']
        target(*args)             # the worker, run here instead of in a thread
    with mock.patch.object(c, "run_check", side_effect=AssertionError("second check")):
        app._poll_results()


def test_window_launch_needs_a_clean_preview():
    c, app, _root = _app()
    assert not app.can_launch()
    _type(app, 'RT_K2400_CCR_T_Control_GUI --set "Sample Name=Sample_A" --start')
    report = {'sets': [{'name': 'Sample Name', 'old': 'CCR_Sample', 'new': 'Sample_A'}],
              'errors': [], 'fields': [], 'started': False}
    _run_preview(c, app, (report, None))
    assert "RT_K2400_CCR_T_Control_GUI" in app.lbl_module.cget('text')
    assert "press Start" in app.lbl_action.cget('text')
    rows = [app.tree.item(i)['values'] for i in app.tree.get_children()]
    assert rows == [("Sample Name", "CCR_Sample", "Sample_A", "ok")]
    assert "Check OK" in _status(app)
    assert app.can_launch()
    with mock.patch.object(c.subprocess, "Popen") as popen:
        app.launch()
    argv = popen.call_args[0][0]
    kwargs = popen.call_args[1]
    assert argv[0] == sys.executable and argv[1] == "-c"
    assert argv[4].endswith("RT_K2400_CCR_T_Control_GUI.py")
    assert argv[5:] == ["--set", "Sample Name=Sample_A", "--start"]
    assert kwargs["cwd"] == os.path.dirname(argv[4])
    _type(app, 'RT_K2400_CCR_T_Control_GUI --set "Sample Name=Other" --start')
    assert not app.can_launch()                       # changed since the preview
    with mock.patch.object(c.subprocess, "Popen") as popen:
        app.launch()
    assert not popen.called and "Press Preview first" in _status(app)


def test_window_module_errors_block_launch():
    c, app, _root = _app()
    _type(app, 'RT_K2400_CCR_T_Control_GUI --set "Nope=1"')
    report = {'sets': [], 'errors': ["Unknown field 'Nope'."], 'fields': [], 'started': False}
    _run_preview(c, app, (report, None))
    assert not app.can_launch()
    assert "Unknown field 'Nope'" in _status(app)


def test_window_parse_error_starts_no_check():
    c, app, _root = _app()
    _type(app, '--set "Sample Name=Sample_A"')          # no module named or picked
    with mock.patch.object(c.threading, "Thread") as thread:
        app.preview()
    assert not thread.called
    assert "No module" in _status(app) and not app.can_launch()


def test_window_check_that_cannot_run_still_allows_launch_with_warning():
    c, app, _root = _app()
    _type(app, 'T_Sensing_CCR_GUI --set "Ch A=Cold Head"')
    _run_preview(c, app, (None, "The check could not run: boom"))
    assert "WARNING" in _status(app)
    assert app.can_launch()


def test_window_close_cancels_the_poll():
    c, app, root = _app()
    app._poll_id = "after#1"
    app._launch_check_ids.append("after#launch")
    with mock.patch.object(root, "after_cancel", create=True) as cancel:
        app._on_closing()
    cancel.assert_any_call("after#1")
    cancel.assert_any_call("after#launch")
    assert app._poll_id is None
    assert app._launch_check_ids == []


def test_window_launch_warns_on_immediate_exit():
    c, app, root = _app()
    callbacks = []
    root.after = lambda ms, fn: (callbacks.append(fn), "after#early")[1]
    fake_proc = mock.MagicMock()
    fake_proc.poll.return_value = 2
    app._schedule_launch_check(fake_proc, "RT_K2400_CCR_T_Control_GUI")
    assert len(callbacks) == 1
    callbacks[0]()
    assert "exited immediately (exit code 2)" in _status(app)
    assert app._launch_check_ids == []


def test_default_logs_folder_matches_console_log(monkeypatch, tmp_path):
    """Guard against drift between PICA_Console_GUI and pica.console_log."""
    from pica import console_log

    c = console()
    assert c._default_logs_folder() == console_log.default_logs_folder(create=False)

    custom = str(tmp_path / "custom_logs")
    monkeypatch.setenv("PICA_LOG_DIR", custom)
    assert c._default_logs_folder() == console_log.default_logs_folder(create=False)


def test_mapped_modules_route_through_external_runner():
    c = console()
    assert len(c.MAPPED_API_MODULES) >= 100
    for expected in (
        "IV_K2400_GUI",
        "RT_K2400_L350_T_Control_GUI",
        "Step_Frequency_Scan_E4980A_GUI",
        "IV_K2400_K2182_GUI",
        "Function_Gen_AFG3022B_GUI",
        "Pressure_Log_TPG361_GUI",
    ):
        assert expected in c.MAPPED_API_MODULES
    p = c.parse_console_command(
        'IV_K2400_GUI --set "Sample Name=S1" --set "Max Current (uA)=100"'
    )
    assert p["error"] is None and p["stem"] == "IV_K2400_GUI"

    chk = c.check_argv("IV_K2400_GUI", p["args"] + ["--start"])
    assert chk[0] == sys.executable
    assert chk[1] == c.RUNNER_PATH
    assert chk[2:5] == ["IV_K2400_GUI", "--check", "--json"]
    assert "--start" not in chk

    ln = c.launch_argv("IV_K2400_GUI", p["args"])
    assert ln[0] == sys.executable
    assert ln[1] == c.RUNNER_PATH
    assert ln[2:5] == ["IV_K2400_GUI", "--source", "console"]
    assert ln[5:] == p["args"]


def test_window_ccr_start_fails_closed_when_check_cannot_run():
    c, app, _root = _app()
    _type(app, 'RT_K2400_CCR_T_Control_GUI --set "Sample Name=A" --start')
    _run_preview(c, app, (None, "The check could not run: timeout"))
    assert not app.can_launch()


def test_window_blocks_start_when_runner_reports_start_allowed_false():
    c, app, _root = _app()
    _type(app, 'IV_K2400_GUI --set "Sample Name=S1" --start')
    report = {
        "module": "IV_K2400_GUI",
        "start_allowed": False,
        "sets": [{"name": "Sample Name", "old": "", "new": "S1"}],
        "errors": [],
        "fields": [],
        "started": False,
    }
    _run_preview(c, app, (report, None))
    assert not app.can_launch()
    assert "--start is not yet enabled" in _status(app)


def test_window_blocks_mapped_start_fail_closed_when_check_fails_or_missing_flag():
    c, app, _root = _app()
    _type(app, 'IV_K2400_GUI --set "Sample Name=S1" --start')
    # Case 1: check timed out / errored -> MUST NOT allow launch (fail-closed, H4)
    _run_preview(c, app, (None, "The check could not run: timeout"))
    assert not app.can_launch()
    assert "--start blocked" in _status(app)

    # Case 2: report missing start_allowed key -> MUST NOT allow launch (fail-closed, H4)
    _type(app, 'IV_K2400_GUI --set "Sample Name=S2" --start')
    report_missing = {
        "module": "IV_K2400_GUI",
        "sets": [{"name": "Sample Name", "old": "", "new": "S2"}],
        "errors": [],
        "fields": [],
        "started": False,
    }
    _run_preview(c, app, (report_missing, None))
    assert not app.can_launch()
    assert "--start blocked" in _status(app)


def test_window_allows_fill_only_launch_when_start_allowed_false():
    c, app, _root = _app()
    _type(app, 'IV_K2400_GUI --set "Sample Name=S1"')
    report = {
        "module": "IV_K2400_GUI",
        "start_allowed": False,
        "sets": [{"name": "Sample Name", "old": "", "new": "S1"}],
        "errors": [],
        "fields": [],
        "started": False,
    }
    _run_preview(c, app, (report, None))
    assert app.can_launch()
    with mock.patch.object(c.subprocess, "Popen") as popen:
        app.launch()
    argv = popen.call_args[0][0]
    kwargs = popen.call_args[1]
    assert argv[1] == c.RUNNER_PATH
    assert argv[2:5] == ["IV_K2400_GUI", "--source", "console"]
    assert kwargs["cwd"] == os.path.dirname(c.module_path("IV_K2400_GUI"))


def test_window_ui_has_api_branding_and_list_fields_works_for_ccr_and_non_ccr():
    c, app, _root = _app()
    src = sup.read_text(CONSOLE_REL)
    assert "PICA Parameter API Console" in src
    assert hasattr(app, "list_fields_btn")

    # List Fields on a non-CCR mapped module
    for label, stem in app.module_titles.items():
        if stem == "IV_K2400_GUI":
            app.module_cb.set(label)
            break
    fields_rep = {
        "module": "IV_K2400_GUI",
        "start_allowed": False,
        "fields": [
            {"name": "Max Current (uA)", "value": "", "unit": "uA", "choices": [], "disabled": False},
            {"name": "Terminals", "value": "Rear", "unit": "", "choices": ["Rear", "Front"], "disabled": False},
        ],
        "sets": [],
        "errors": [],
    }
    with mock.patch.object(c, "run_check", return_value=(fields_rep, None)), \
            mock.patch.object(c.threading, "Thread") as thread:
        app.list_fields()
        target = thread.call_args[1]["target"]
        args = thread.call_args[1]["args"]
        assert args == ("IV_K2400_GUI", [])
        target(*args)
    app._poll_results()
    rows = [app.tree.item(i)["values"] for i in app.tree.get_children()]
    assert rows[0][0] == "Max Current (uA)" and "unit: uA" in rows[0][2]
    assert rows[1][0] == "Terminals" and "Rear, Front" in rows[1][2]
    assert "Found 2 Parameter API field(s)" in _status(app)
    assert not app.can_launch()


if __name__ == "__main__":
    sup.run_module_tests(dict(globals()))
