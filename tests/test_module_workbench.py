"""Module Workbench: pica/staging/, its engine and the launcher overrides.

Everything runs headless except the last section, which drives the real
window and needs PICA_REAL_WINDOWS=1 (see conftest.py). No test writes to the
real pica/staging/: the engine takes a folder, and the rest is monkeypatched.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import time
import types
from unittest import mock

import pytest

from pica import cli, main as v1, main_v2 as v2, module_info as mi
from pica import spawn_target, staging_manager as sm

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT_PATHS = v2.PICALauncherV2.SCRIPT_PATHS
STOCK = sm.stock_modules(SCRIPT_PATHS)
KEY = "Module Workbench"
GUI = "pica/utils/Module_Workbench_GUI.py"


def _read(rel):
    with open(os.path.join(REPO, rel), encoding="utf-8") as f:
        return f.read()


@pytest.fixture
def staging(tmp_path, monkeypatch):
    """An empty staging folder that is also the default one."""
    folder = tmp_path / "pica" / "staging"
    folder.mkdir(parents=True)
    monkeypatch.setattr(sm, "STAGING_DIR", str(folder))
    monkeypatch.delenv(sm.NO_OVERRIDES_ENV, raising=False)
    return folder


@pytest.fixture
def stock(tmp_path):
    """A stock module of a small fake tree -> its path."""
    path = tmp_path / "pica" / "keithley" / "k9" / "IV_K9_GUI.py"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"import os\r\nprint('stock')\r\n")
    return path


def _clone(stock, tmp_path, key="K9 I-V", **kw):
    return sm.clone_module(key, str(stock), pica_dir=str(tmp_path / "pica"), **kw)


# ------------------------------------------------------ depth-matched clones
@pytest.mark.parametrize("stock_rel, staged_rel", [
    ("lakeshore/T_Sensing_CCR_GUI.py", "T_Sensing_CCR_GUI.py"),
    ("keithley/k2400/IV_K2400_GUI.py", "k2400/IV_K2400_GUI.py"),
    ("keithley/k6517b/High_Resistance/IV_K6517B_GUI.py",
     "k6517b/High_Resistance/IV_K6517B_GUI.py"),
])
def test_clone_goes_to_the_depth_of_its_original(stock_rel, staged_rel, staging):
    path = os.path.join(sm.PICA_DIR, *stock_rel.split("/"))
    assert os.path.isfile(path)
    rel = sm.clone_module("some key", path)
    assert rel == staged_rel
    with open(path, "rb") as a, open(sm.staged_path(rel), "rb") as b:
        assert a.read() == b.read()


def test_dotdot_paths_of_every_stock_clone_lead_to_pica():
    assert len(STOCK) > 100
    seen = set()
    for key, path in STOCK.items():
        depth = os.path.relpath(path, sm.PICA_DIR).count(os.sep)
        seen.add(depth)
        clone = os.path.join(sm.PICA_DIR, "staging",
                             *sm.clone_rel_path(path).split("/"))
        up = os.path.join(os.path.dirname(clone), *[".."] * depth)
        assert os.path.normpath(up) == sm.PICA_DIR, key
    assert seen == {1, 2, 3}


@pytest.mark.parametrize("folders", [("a",), ("a", "b"), ("a", "b", "c")])
def test_a_cloned_script_finds_a_shared_file_at_run_time(folders, tmp_path, staging):
    pica = tmp_path / "pica"
    (pica / "utils").mkdir()
    (pica / "utils" / "shared.txt").write_text("found it")
    source = pica.joinpath(*folders, "probe.py")
    source.parent.mkdir(parents=True)
    ups = ", ".join(["'..'"] * len(folders))
    source.write_text("import os\nhere = os.path.dirname(os.path.abspath(__file__))\n"
                      f"print(open(os.path.join(here, {ups}, 'utils', 'shared.txt')).read())\n")
    rel = sm.clone_module("probe", str(source), pica_dir=str(pica))
    done = subprocess.run([sys.executable, sm.staged_path(rel)],
                          capture_output=True, text=True)
    assert done.stdout.strip() == "found it", done.stderr


def test_a_taken_name_is_never_overwritten(stock, tmp_path, staging):
    first = _clone(stock, tmp_path)
    sm.write_source(sm.staged_path(first), "edited = 1\n")
    assert _clone(stock, tmp_path) == "k9/IV_K9_GUI_2.py"
    assert _clone(stock, tmp_path) == "k9/IV_K9_GUI_3.py"
    assert sm.read_source(sm.staged_path(first))[0] == "edited = 1\n"
    with pytest.raises(sm.StagingError, match="already exists"):
        sm.create_module(first, "x = 1\n")


def test_clone_takes_a_file_name_but_not_another_folder(stock, tmp_path, staging):
    assert _clone(stock, tmp_path, filename="My_IV") == "k9/My_IV.py"
    with pytest.raises(sm.StagingError):
        _clone(stock, tmp_path, filename="other/My_IV.py")


def test_only_modules_below_pica_can_be_cloned(tmp_path):
    for bad in (os.path.join(sm.PICA_DIR, "main.py"), os.path.join(REPO, "setup.py"),
                os.path.join(sm.PICA_DIR, "staging", "x.py"),
                os.path.join(REPO, "README.md")):
        with pytest.raises(sm.StagingError):
            sm.clone_rel_path(bad)
    assert "PICA Help" not in STOCK


@pytest.mark.parametrize("bad", ["", "../x.py", "a/../x.py", "/x.py", "C:/x.py",
                                 "a//x.py", ".py", "a/.hidden.py", "a?.py"])
def test_unusable_names_are_refused(bad, staging):
    with pytest.raises(sm.StagingError):
        sm.create_module(bad)
    assert list(staging.iterdir()) == []


# --------------------------------------------------------------- discovery
def test_dropped_files_are_found_without_a_manifest(staging):
    (staging / "Dropped.py").write_text("x = 1\n")
    (staging / "k2400" / "__pycache__").mkdir(parents=True)
    (staging / "k2400" / "Deep_GUI.py").write_text("x = 1\n")
    (staging / "k2400" / "__pycache__" / "Deep_GUI.cpython-310.py").write_text("")
    (staging / "notes.txt").write_text("not a module")
    found = sm.discover_modules()
    assert [m["rel_path"] for m in found] == ["Dropped.py", "k2400/Deep_GUI.py"]
    assert found[0]["display_name"] == "Dropped"
    assert found[0]["based_on_key"] is None and found[0]["override_active"] is False
    assert not (staging / "manifest.json").exists()


def test_discovery_merges_the_manifest_and_survives_a_missing_folder(staging, tmp_path):
    sm.create_module("mine.py", "x = 1\n")
    sm.update_metadata("mine.py", display_name="My tool", notes="n")
    meta = sm.get_module("mine.py")
    assert (meta["display_name"], meta["notes"]) == ("My tool", "n")
    assert meta["updated_at"]
    assert sm.discover_modules(tmp_path / "nowhere") == []


def test_import_copies_bytes_and_leaves_the_source(staging, tmp_path):
    source = tmp_path / "outside.py"
    source.write_bytes(b"# \xc3\xa9\r\nx = 1\r\n")
    assert sm.import_module(str(source)) == "outside.py"
    assert sm.import_module(str(source)) == "outside_2.py"
    assert sm.import_module(str(source), "k2400/in.py") == "k2400/in.py"
    assert (staging / "k2400" / "in.py").read_bytes() == source.read_bytes()


# --------------------------------------------------------------- overrides
STOCK_ANSWER = ("stock.py", False, None)


def test_resolve_without_a_manifest_or_folder(staging, tmp_path):
    assert sm.resolve_override("K", "stock.py") == STOCK_ANSWER
    assert sm.resolve_override("K", "stock.py", tmp_path / "nowhere") == STOCK_ANSWER


@pytest.mark.parametrize("text", [
    "", "{", "null", "[]", "42", '{"modules": []}', '{"modules": {"a.py": 5}}',
    '{"modules": {"a.py": {"override_active": true}}}',
    '{"modules": {"a.py": {"override_active": "yes", "based_on_key": "K"}}}',
    '{"modules": {"a.py": {"override_active": true, "based_on_key": ["K"]}}}',
    '{"modules": {"gone.py": {"override_active": true, "based_on_key": "K"}}}',
    '{"modules": {"../../evil.py": {"override_active": true, "based_on_key": "K"}}}',
    "[" * 100000,
], ids=["empty", "cut-off", "null", "list", "number", "modules-list", "entry-number",
        "no-key", "active-not-bool", "key-not-text", "file-gone", "outside-staging",
        "nested-too-deep"])     # short: the id goes into an environment variable
def test_an_unusable_manifest_means_the_stock_module(text, staging, tmp_path):
    (staging / "a.py").write_text("x = 1\n")
    (tmp_path / "evil.py").write_text("x = 1\n")
    (staging / "manifest.json").write_text(text)
    assert sm.resolve_override("K", "stock.py") == STOCK_ANSWER
    assert sm.resolve_for_launch("K", "stock.py") == STOCK_ANSWER
    assert sm.active_overrides() == {}


def test_a_binary_manifest_or_a_folder_in_its_place(staging):
    (staging / "manifest.json").write_bytes(b"\xff\xfe\x00\x80")
    assert sm.resolve_override("K", "stock.py") == STOCK_ANSWER
    os.remove(staging / "manifest.json")
    (staging / "manifest.json").mkdir()
    assert sm.resolve_override("K", "stock.py") == STOCK_ANSWER


def test_override_on_off_and_file_removed(stock, tmp_path, staging):
    rel = _clone(stock, tmp_path)
    assert sm.resolve_override("K9 I-V", str(stock)) == (str(stock), False, None)
    sm.set_override(rel, True)
    path, on, meta = sm.resolve_override("K9 I-V", str(stock))
    assert on and path == sm.staged_path(rel) and meta["based_on_key"] == "K9 I-V"
    assert sm.resolve_override("Another key", "stock.py") == STOCK_ANSWER
    sm.set_override(rel, False)
    assert sm.resolve_override("K9 I-V", str(stock))[1] is False
    sm.set_override(rel, True)
    os.remove(sm.staged_path(rel))
    assert sm.resolve_override("K9 I-V", str(stock)) == (str(stock), False, None)


def test_one_active_override_per_key(stock, tmp_path, staging):
    one, two = _clone(stock, tmp_path), _clone(stock, tmp_path)
    other = _clone(stock, tmp_path, key="Another key")
    for rel in (one, other, two):
        sm.set_override(rel, True)
    active = {m["rel_path"] for m in sm.discover_modules() if m["override_active"]}
    assert active == {two, other}
    assert sm.resolve_override("K9 I-V", "s")[0] == sm.staged_path(two)


def test_a_hand_edited_double_override_picks_the_newest(stock, tmp_path, staging):
    one, two = _clone(stock, tmp_path), _clone(stock, tmp_path)
    data = json.loads((staging / "manifest.json").read_text())
    for rel, when in ((one, "2026-02-02"), (two, "2026-01-01")):
        data["modules"][rel].update(override_active=True, updated_at=when)
    (staging / "manifest.json").write_text(json.dumps(data))
    assert sm.resolve_override("K9 I-V", "s")[0] == sm.staged_path(one)


def test_override_needs_a_target_and_valid_syntax(stock, tmp_path, staging):
    sm.create_module("alone.py", "x = 1\n")
    with pytest.raises(sm.StagingError, match="Choose the stock module"):
        sm.set_override("alone.py", True)
    rel = _clone(stock, tmp_path)
    sm.write_source(sm.staged_path(rel), "def broken(:\n")
    with pytest.raises(sm.StagingError, match="syntax error"):
        sm.set_override(rel, True)
    assert sm.active_overrides() == {}


def test_the_workbench_itself_is_never_overridden(staging):
    """A copy that cannot start would leave no window to switch it off in."""
    rel = sm.clone_module(KEY, STOCK[KEY])
    with pytest.raises(sm.StagingError, match="stock file"):
        sm.set_override(rel, True)
    sm.update_metadata(rel, override_active=True)       # a hand-edited manifest
    assert sm.resolve_for_launch(KEY, "stock.py") == STOCK_ANSWER


def test_a_file_broken_after_switching_on_falls_back_at_launch(stock, tmp_path, staging):
    rel = _clone(stock, tmp_path)
    sm.set_override(rel, True)
    assert sm.resolve_for_launch("K9 I-V", "s") == (sm.staged_path(rel), True, None)
    sm.write_source(sm.staged_path(rel), "def broken(:\n")
    path, on, warning = sm.resolve_for_launch("K9 I-V", "s")
    assert (path, on) == ("s", False)
    assert rel in warning and "line 1" in warning


def test_a_new_target_switches_the_override_off(stock, tmp_path, staging):
    rel = _clone(stock, tmp_path)
    sm.set_override(rel, True)
    sm.set_target(rel, "Another key", str(stock))
    meta = sm.get_module(rel)
    assert meta["based_on_key"] == "Another key" and not meta["override_active"]
    sm.set_target(rel, None)
    assert sm.drift_status(sm.get_module(rel), None) == sm.STANDALONE


def test_the_environment_switch_turns_all_overrides_off(stock, tmp_path, staging, monkeypatch):
    sm.set_override(_clone(stock, tmp_path), True)
    monkeypatch.setenv(sm.NO_OVERRIDES_ENV, "1")
    assert sm.resolve_override("K9 I-V", "stock.py") == STOCK_ANSWER


def test_a_damaged_manifest_is_kept_when_a_new_one_is_written(staging):
    (staging / "manifest.json").write_text("{ my notes")
    sm.create_module("new.py", "x = 1\n")
    assert (staging / "manifest.json.damaged").read_text() == "{ my notes"
    assert sm.read_manifest()[1] is None
    assert not [n for n in os.listdir(staging) if n.startswith(".tmp_")]


def test_delete_removes_file_entry_and_empty_folder_only(stock, tmp_path, staging):
    one, two = _clone(stock, tmp_path), _clone(stock, tmp_path)
    sm.delete_module(one)
    assert os.path.exists(sm.staged_path(two))
    sm.delete_module(two)
    assert not (staging / "k9").exists() and staging.exists()
    assert sm.read_manifest()[0] == {} and stock.exists()
    with pytest.raises(sm.StagingError):
        sm.delete_module("../keithley/k9/IV_K9_GUI.py")
    assert stock.exists()


# ------------------------------------------------------------ syntax, source
def test_syntax_check_ok():
    assert sm.check_syntax("x = 1\nprint(x)\n", "a.py").ok
    assert sm.check_syntax("", "a.py").ok


@pytest.mark.parametrize("text, line", [
    ("x = 1\ndef f(:\n    pass\n", 2), ("if True:\nx = 1\n", 2), ("x = (1,\n", 1)])
def test_syntax_check_says_where(text, line):
    result = sm.check_syntax(text, "a.py")
    assert not result.ok and result.line == line and result.message
    assert result.col is not None
    assert f"line {line}" in result.describe()


def test_syntax_check_never_runs_or_raises(tmp_path):
    marker = tmp_path / "ran"
    assert sm.check_syntax(f"open({str(marker)!r}, 'w')\n").ok
    assert not marker.exists()
    assert not sm.check_syntax("x = '\0'").ok


@pytest.mark.parametrize("raw", [
    b"a = 1\r\nb = 2\r\n", b"a = 1\nb = 2", b"\xef\xbb\xbfa = '\xc3\xa9'\r\n",
    b"# -*- coding: cp1252 -*-\na = '\xe9'\n"])
def test_saving_unchanged_text_keeps_the_bytes(raw, tmp_path):
    path = tmp_path / "x.py"
    path.write_bytes(raw)
    text, fmt = sm.read_source(path)
    assert "\r" not in text and not text.startswith("\ufeff")
    sm.write_source(str(path), text, fmt)
    assert path.read_bytes() == raw


@pytest.mark.parametrize("before, pasted", [
    (b"# coding: cp1252\na = '\xe9'\n", "a = '\u03a9'\n"),
    (b"a = 1\n", "# coding: cp1252\na = '\xe9'\n"),
    (b"\xef\xbb\xbfa = 1\n", "# coding: cp1252\na = '\xe9'\n")])
def test_replaced_text_is_saved_the_way_python_reads_it(before, pasted, tmp_path):
    path = tmp_path / "x.py"
    path.write_bytes(before)
    sm.write_source(str(path), pasted, sm.read_source(path)[1])
    assert sm.read_source(path)[0] == pasted
    names = {}
    exec(compile(path.read_bytes(), "x.py", "exec"), names)
    assert repr(names["a"]) in pasted


# ------------------------------------------------------------------- drift
def test_drift_follows_the_stock_file(stock, tmp_path, staging):
    rel = _clone(stock, tmp_path)
    meta = sm.get_module(rel)
    assert sm.drift_status(meta, str(stock)) == sm.UNCHANGED
    sm.write_source(sm.staged_path(rel), "edited = 1\n")    # own edits: no drift
    assert sm.drift_status(sm.get_module(rel), str(stock)) == sm.UNCHANGED
    stock.write_bytes(b"print('newer stock')\n")
    assert sm.drift_status(meta, str(stock)) == sm.UPDATED
    sm.reset_to_stock(rel, str(stock))
    assert sm.drift_status(sm.get_module(rel), str(stock)) == sm.UNCHANGED
    with open(sm.staged_path(rel), "rb") as f:
        assert f.read() == stock.read_bytes()
    stock.unlink()
    assert sm.drift_status(sm.get_module(rel), str(stock)) == sm.UNKNOWN


# -------------------------------------------------------------------- diff
def test_diff_of_unsaved_text_against_a_stock_module():
    path = STOCK["K2400 I-V"]
    text, _fmt = sm.read_source(path)
    assert sm.compute_unified_diff(text, "staged", path) == ""
    diff = sm.compute_unified_diff(text + "ADDED = 1\n", "staged", path)
    assert "--- a/pica/keithley/k2400/IV_K2400_GUI.py\n+++ staged\n" in diff
    assert "\n+ADDED = 1\n" in diff
    assert not re.search(r"^-(?!--)", diff, re.M)


def test_diff_against_any_file_on_disk_unsaved_and_saved(tmp_path, staging):
    other = tmp_path / "colleague copy.py"
    other.write_bytes(b"a = 1\r\nb = 2\r\n")
    rel = sm.create_module("mine.py", "a = 1\nb = 3\n")
    saved, _fmt = sm.read_source(sm.staged_path(rel))
    diff = sm.compute_unified_diff(saved, "mine", f'"{other}"')     # pasted with quotes
    assert "-b = 2\n+b = 3\n" in diff and "a = 1\n" in diff
    assert str(other).replace(os.sep, "/") in diff.splitlines()[0]
    unsaved = sm.compute_unified_diff("a = 1\nb = 4\n", "mine", str(other))
    assert "+b = 4\n" in unsaved and "+b = 3" not in unsaved


def test_diff_marks_a_missing_last_newline(tmp_path):
    other = tmp_path / "o.py"
    other.write_text("a\nb")
    diff = sm.compute_unified_diff("a\nc\n", "s", str(other))
    assert diff.endswith("-b\n\\ No newline at end of file\n+c\n")


def test_diff_problems_are_reported_in_words(tmp_path):
    for path, text in (("", "Choose a file"), (str(tmp_path / "no.py"), "not found"),
                       (str(tmp_path), "not found")):
        with pytest.raises(sm.StagingError, match=text):
            sm.compute_unified_diff("a", "s", path)
    (tmp_path / "bin.py").write_bytes(b"\xff\xfe\x00")
    with pytest.raises(sm.StagingError, match="not readable text"):
        sm.compute_unified_diff("a", "s", str(tmp_path / "bin.py"))


def test_a_relative_compare_path_counts_from_the_pica_tree():
    assert sm.resolve_compare_path("pica/cli.py") == os.path.join(REPO, "pica", "cli.py")


# ------------------------------------------------------ running staged files
def _run(command, **kw):
    return subprocess.run(command, capture_output=True, text=True, timeout=60, **kw)


def test_a_staged_run_reports_output_traceback_and_exit_code(staging):
    rel = sm.create_module("boom.py", (
        "import os, sys\nprint('hello', sys.argv[1:], os.environ.get('PICA_STAGED_BADGE'))\n"
        "import pica.staging_manager\ndef f():\n    raise ValueError('deep')\nf()\n"))
    done = _run(sm.run_command(sm.staged_path(rel), ["x"]), env=sm.run_environment(),
                cwd=str(staging))
    assert done.returncode == 1
    assert "hello ['x'] None" in done.stdout        # the flag is used up
    assert "Traceback" in done.stderr and "ValueError: deep" in done.stderr


def test_an_ordinary_run_is_unaffected_by_the_badge_code(tmp_path):
    script = tmp_path / "boom.py"
    script.write_text("import tkinter\nprint(hasattr(tkinter.Wm, '_pica_staged'))\nraise ValueError('x')\n")
    env = {k: v for k, v in os.environ.items() if k != spawn_target.STAGED_BADGE_ENV}
    done = _run(sm.run_command(str(script)), env=env)
    assert done.returncode == 0 and "Traceback" not in done.stderr
    assert done.stdout.startswith("False")


def test_dry_run_command_and_which_modules_have_it():
    assert sm.check_command("x.py")[-3:] == ["x.py", "--check", "--json"]
    assert "PICA_STAGED_BADGE" not in sm.run_environment(badge=False)
    assert sm.is_ccr_module("k2400/RT_K2400_CCR_T_Control_GUI.py")
    assert sm.is_ccr_module("renamed.py", "x/RT_K2400_CCR_T_Control_GUI.py")
    assert not sm.is_ccr_module("k2400/IV_K2400_GUI.py", None)


def test_error_report_has_the_details(stock, tmp_path, staging):
    meta = sm.get_module(_clone(stock, tmp_path))
    text = sm.error_report(meta, "Traceback...\nValueError: x\n", 1, str(stock))
    for part in ("K9 I-V", "k9/IV_K9_GUI.py", "unchanged", "Exit code: 1", "ValueError: x"):
        assert part in text


def test_badge_goes_on_every_title_once(monkeypatch):
    class Wm:
        text = "tk"

        def wm_title(self, string=None):
            if string is None:
                return self.text
            self.text = string
        title = wm_title

    class Tk(Wm):
        def __init__(self):
            pass

    monkeypatch.setitem(sys.modules, "tkinter", types.SimpleNamespace(Wm=Wm, Tk=Tk))
    spawn_target.badge_staged_windows()
    spawn_target.badge_staged_windows()
    root = Tk()
    assert root.title() == "[STAGED] tk"            # never given a title
    root.title("K2400 I-V")
    root.title(root.title() + " *")
    assert root.title() == "[STAGED] K2400 I-V *"


def test_the_flag_is_read_once(monkeypatch):
    monkeypatch.setenv(spawn_target.STAGED_BADGE_ENV, "1")
    assert spawn_target.take_staged_flag() is True
    assert spawn_target.take_staged_flag() is False


@pytest.mark.parametrize("staged", [False, True])
def test_the_warm_spare_passes_the_flag_on(staged, monkeypatch):
    sent, ran = [], []
    spare = spawn_target.WarmSpare()
    spare._proc = types.SimpleNamespace(is_alive=lambda: True)
    spare._conn = types.SimpleNamespace(send=sent.append, close=lambda: None)
    spare.take("x.py", ["a"], **({"staged": True} if staged else {}))
    monkeypatch.setattr(spawn_target, "_prewarm", lambda: None)
    monkeypatch.setattr(spawn_target, "run_script_process", lambda *a: ran.append(("stock",) + a))
    monkeypatch.setattr(spawn_target, "run_staged_process", lambda *a: ran.append(("staged",) + a))
    spawn_target.warm_spare_main(types.SimpleNamespace(recv=sent.pop, close=lambda: None))
    assert ran == [("staged" if staged else "stock", "x.py", ["a"])]


# ---------------------------------------------------------------- launcher
class FakeProc:
    pid = None

    def is_alive(self):
        return True


@pytest.fixture
def launcher(staging, monkeypatch):
    app = object.__new__(v2.PICALauncherV2)
    app.root, app.launched_processes, app.logged, app.spawned = object(), [], [], []
    app.log = app.logged.append
    app._remember_launch = lambda key: None

    def spawn(path, argv=None, **kw):
        app.spawned.append((path, kw))
        return FakeProc()
    monkeypatch.setattr(v2, "_spawn_module", spawn)
    monkeypatch.setattr(v2.messagebox, "showerror", mock.Mock(side_effect=AssertionError))
    return app


def test_launch_script_without_an_override_is_a_plain_launch(launcher):
    launcher.launch_script("K2400 I-V")
    assert launcher.spawned == [(STOCK["K2400 I-V"], {})]
    assert not any("OVERRIDE" in line for line in launcher.logged)


def test_launch_script_runs_the_override_and_says_so(launcher):
    rel = sm.clone_module("K2400 I-V", STOCK["K2400 I-V"])
    launcher.launch_script("K2400 I-V")
    sm.set_override(rel, True)
    launcher.launched_processes = []
    launcher.launch_script("K2400 I-V")
    assert launcher.spawned == [(STOCK["K2400 I-V"], {}), (sm.staged_path(rel), {"staged": True})]
    assert [line for line in launcher.logged if "STAGED OVERRIDE" in line and "K2400 I-V" in line]
    assert launcher.launched_processes[0].pica_script_key == "K2400 I-V"


def test_launch_script_falls_back_from_a_broken_override(launcher):
    rel = sm.clone_module("K2400 I-V", STOCK["K2400 I-V"])
    sm.set_override(rel, True)
    sm.write_source(sm.staged_path(rel), "def broken(:\n")
    launcher.launch_script("K2400 I-V")
    assert launcher.spawned == [(STOCK["K2400 I-V"], {})]
    assert any("WARNING" in line and "syntax" in line.lower() or "line 1" in line
               for line in launcher.logged)


@pytest.mark.parametrize("key, start", [
    ("GPIB Scanner", v2.launch_gpib_scanner), ("Plotter Utility", v2.launch_plotter_utility),
    ("VISA Instrument Scanner", v2.launch_visa_scanner)])
def test_the_direct_utility_launchers_honour_overrides(key, start, launcher):
    start()
    rel = sm.clone_module(key, STOCK[key])
    sm.set_override(rel, True)
    start()
    assert launcher.spawned == [(STOCK[key], {}), (sm.staged_path(rel), {"staged": True})]


def test_the_launcher_shows_active_overrides(launcher):
    titles = []
    launcher.root = types.SimpleNamespace(title=titles.append)
    launcher._adv_win, launcher._staged_keys, launcher._main_title = None, (), "PICA"
    launcher._show_staged_overrides()
    assert titles == [] and launcher.logged == []       # nothing to say, nothing done
    rel = sm.clone_module("K2400 I-V", STOCK["K2400 I-V"])
    sm.set_override(rel, True)
    launcher._show_staged_overrides()
    launcher._show_staged_overrides()
    assert titles == ["PICA  ·  1 staged override(s)"]
    assert len(launcher.logged) == 1 and "K2400 I-V" in launcher.logged[0]
    sm.set_override(rel, False)
    launcher._show_staged_overrides()
    assert titles[-1] == "PICA"


def test_the_workbench_is_registered_everywhere():
    path = os.path.abspath(SCRIPT_PATHS[KEY])
    assert path == os.path.join(REPO, *GUI.split("/")) and os.path.exists(path)
    assert "pica.utils.Module_Workbench_GUI" in cli.ALL_GUI_MODULES
    assert KEY in {k for _label, k, _group in mi.UTILITY_TOOLS}
    info = mi.MODULE_INFO[KEY]
    assert info["what"] and info["instruments"] and info["inputs"]
    groups = v2.PICALauncherV2._utils_groups(v2.PICALauncherV2)
    assert (KEY, KEY) in [tool for _title, tools in groups for tool in tools]
    assert 'label="Module Workbench…"' in _read("pica/main_v2.py")
    assert '("Module Workbench", "Module Workbench")' in _read("pica/main.py")
    index = mi.build_search_index(v2.CATALOG, v2.QUICK_CATALOG, SCRIPT_PATHS, mi.UTILITY_TOOLS)
    assert mi.search_modules(index, "module workbench")[0]["key"] == KEY


def test_both_runners_handle_staged_scripts_alike():
    for source in (_read("pica/spawn_target.py"), _read("pica/main.py")):
        body = source.split("def run_script_process", 1)[1].split("\ndef ", 1)[0]
        for call in ("take_staged_flag()", "badge_staged_windows()", "fail_staged_run()"):
            assert call in body
    assert v1.run_script_process is not spawn_target.run_script_process


def test_the_engine_imports_no_tk_and_no_heavy_modules():
    code = ("import sys; import pica.staging_manager; "
            "print([m for m in ('tkinter', 'pica.main', 'difflib', 'ast', 'numpy') "
            "if m in sys.modules])")
    done = _run([sys.executable, "-S", "-c", code], cwd=REPO)
    assert done.stdout.strip() == "[]", done.stdout + done.stderr


# ---------------------------------------------------------- git and packages
def test_git_tracks_the_readme_only():
    if shutil.which("git") is None or not os.path.isdir(os.path.join(REPO, ".git")):
        pytest.skip("not a git checkout")

    def ignored(rel):
        return _run(["git", "check-ignore", "-q", "--no-index", rel], cwd=REPO).returncode == 0
    assert not ignored("pica/staging/README.md")
    for rel in ("manifest.json", "x.py", "k2400/x.py", "k6517b/High_Resistance/x.py"):
        assert ignored("pica/staging/" + rel), rel


def test_packaging_ships_the_readme_only():
    lines = _read("MANIFEST.in").splitlines()
    assert (lines.index("recursive-include pica *.py") < lines.index("prune pica/staging")
            < lines.index("include pica/staging/README.md"))
    project = _read("pyproject.toml")
    assert 'exclude = ["pica.staging*"]' in project and '"staging/README.md"' in project


def test_neutral_wording():
    for rel in ("pica/staging/README.md", "pica/staging_manager.py", GUI):
        assert not re.search(r"\bA\.?I\b", _read(rel)), rel


# ------------------------------------------------ the real window (opt-in)
@pytest.fixture
def bench(staging, monkeypatch):
    import tkinter as tk
    from unittest.mock import NonCallableMock
    from pica.utils import Module_Workbench_GUI as wb
    assert not isinstance(wb.tk, NonCallableMock), (
        "Module_Workbench_GUI was imported with a mocked tkinter; an earlier "
        "test leaked a mocked submodule onto pica.utils"
    )
    root = tk.Tk()              # skips here unless PICA_REAL_WINDOWS=1
    asked = []
    answers = {"askyesno": True, "askokcancel": True, "askyesnocancel": True}
    for name in ("askyesno", "askokcancel", "askyesnocancel", "showwarning", "showerror",
                 "showinfo"):
        monkeypatch.setattr(wb.messagebox, name, lambda *a, _n=name, **k: (
            asked.append((_n, a[0])), answers.get(_n))[1])
    app = wb.ModuleWorkbenchApp(root)
    app.asked, app.answers = asked, answers
    _pump(app, 0.3)
    yield app
    if app._run:
        app._run["proc"].kill()
    try:
        root.destroy()
    except tk.TclError:
        pass


def _pump(app, seconds=0.1, until=None):
    end = time.monotonic() + seconds
    while time.monotonic() < end and not (until and until()):
        app.root.update()
        time.sleep(0.01)
    if until:
        assert until(), "timed out"


def _open_new(app, text, name="mine.py"):
    rel = sm.create_module(name, text)
    app.refresh_list()
    app.open_module(rel)
    _pump(app)
    return rel


def test_window_edit_check_save(bench):
    rel = _open_new(bench, "x = 1\n")
    assert bench.code_text() == "x = 1\n" and not bench._is_dirty()
    bench.code.insert("end", "def f(:\n")
    _pump(bench)
    assert bench._is_dirty() and "Unsaved" in bench.code_status.cget("text")
    assert bench.check_syntax() is False and bench.code.tag_ranges("error")
    bench.reload()
    assert bench.code_text() == "x = 1\n"
    bench.root.clipboard_clear()
    bench.root.clipboard_append("y = 2\r\n")
    bench.paste_replace()
    assert bench.save() and sm.read_source(sm.staged_path(rel))[0] == "y = 2\n"
    assert bench._run is None                           # Save never runs
    with open(sm.staged_path(rel), "w") as f:           # changed by another program
        f.write("z = 3\n")
    bench.answers["askyesno"] = False
    bench.code.insert("end", "# mine\n")
    assert bench.save() is False
    assert bench.asked[-1] == ("askyesno", "File changed on disk")


def test_window_override_badge_target_and_drift(bench):
    rel = sm.clone_module("K2400 I-V", STOCK["K2400 I-V"])
    bench.refresh_list()
    bench.tree.selection_set(rel)
    _pump(bench)
    assert bench.current == rel and bench.drift_label.cget("text") == "Stock unchanged"
    assert str(bench.stock_folder_btn.cget("state")) == "normal"
    opened = []
    bench._open_path = opened.append
    bench.open_stock_folder()
    assert opened == [os.path.dirname(STOCK["K2400 I-V"])]
    bench.toggle_override()
    assert bench.tree.item(rel, "values")[0].startswith("[OVERRIDE]")
    assert bench.override_btn.cget("text") == "Override: ON"
    bench.code.insert("1.0", "def broken(:\n")          # saving broken code
    assert bench.save()
    assert not sm.get_module(rel)["override_active"]
    assert bench.asked[-1] == ("showwarning", "Override switched off")
    bench.target_box._on_pick("(standalone: no stock module)")
    assert bench.drift_label.cget("text") == "Standalone"
    assert str(bench.override_btn.cget("state")) == "disabled"
    assert str(bench.stock_folder_btn.cget("state")) == "disabled"


def test_window_diff_against_stock_and_any_file(bench, tmp_path):
    rel = sm.clone_module("K2400 I-V", STOCK["K2400 I-V"])
    bench.refresh_list()
    bench.open_module(rel)
    bench.tabs.select(bench.diff_tab)
    done = lambda word: lambda: word in bench.diff_status.cget("text")  # noqa: E731
    _pump(bench, 20, done("Identical"))
    assert bench.compare_box.get() == "K2400 I-V"
    bench.code.insert("1.0", "ADDED = 1\n")
    bench.compare()
    _pump(bench, 20, done("+1  -0"))
    assert bench.diff_view.tag_ranges("add") and bench.diff_view.tag_ranges("hunk")
    bench.buffer_var.set(False)                         # the saved file instead
    bench.compare()
    _pump(bench, 20, done("Identical"))
    other = tmp_path / "other.py"
    other.write_text("ADDED = 2\n")
    bench.compare_var.set(f'"{other}"')
    bench.compare()
    _pump(bench, 20, done("-1 lines"))
    assert sm.get_module(rel)["diff_target_path"] == str(other)
    bench.copy_diff()
    assert "-ADDED = 2" in bench.root.clipboard_get()
    bench._compare_own_stock()
    _pump(bench, 20, done("Identical"))
    assert sm.get_module(rel)["diff_target_path"] is None
    bench.compare_var.set("no such file.py")
    bench.compare()
    _pump(bench, 5, done("not found"))


def test_window_a_late_diff_never_lands_on_another_module(bench, tmp_path):
    other = tmp_path / "other.py"
    other.write_text("b = 1\n")
    _open_new(bench, "a = 1\n", "first.py")
    bench.compare_var.set(str(other))
    bench.compare()                                     # answer not yet shown
    sm.create_module("second.py", "c = 1\n")
    bench.refresh_list()
    bench.open_module("second.py")
    _pump(bench, 0.5)
    assert bench._diff_text == ""
    assert sm.get_module("second.py")["diff_target_path"] is None


def test_window_exported_patch_names_the_stock_file(bench, tmp_path, monkeypatch):
    from pica.utils import Module_Workbench_GUI as wb
    rel = sm.clone_module("K2400 I-V", STOCK["K2400 I-V"])
    bench.refresh_list()
    bench.open_module(rel)
    bench.code.insert("1.0", "ADDED = 1\n")
    bench.compare()
    _pump(bench, 20, lambda: bench._diff_text)
    target = tmp_path / "out.patch"
    monkeypatch.setattr(wb.filedialog, "asksaveasfilename", lambda **k: str(target))
    bench.export_patch()
    lines = target.read_text(encoding="utf-8").splitlines()
    assert lines[:2] == ["--- a/pica/keithley/k2400/IV_K2400_GUI.py",
                         "+++ b/pica/keithley/k2400/IV_K2400_GUI.py"]


def test_window_run_output_error_and_guards(bench):
    rel = _open_new(bench, "import sys, time\nprint('live', flush=True)\n"
                           "time.sleep(3)\nprint('err', file=sys.stderr)\nraise ValueError('bad')\n")
    bench.run_staged()
    _pump(bench, 20, lambda: "live" in bench.output.get("1.0", "end"))
    assert bench._run is not None, "the output must arrive while the program runs"
    before = sm.read_source(sm.staged_path(rel))[0]
    bench.asked.clear()
    bench.code.insert("end", "# x\n")
    for action in (bench.save, bench.toggle_override, bench.delete_current):
        action()
    bench._on_closing()
    assert bench.asked == [("showwarning", "Module is running")] * 4
    assert sm.read_source(sm.staged_path(rel))[0] == before
    _pump(bench, 20, lambda: bench._run is None)
    assert bench.exit_label.cget("text") == "Exit code 1"
    console_txt = bench.output.get("1.0", "end")
    assert "RUN START" in console_txt and "RUN END" in console_txt and "Duration:" in console_txt
    assert bench._last_run["log_path"] and os.path.isfile(bench._last_run["log_path"])
    assert len(sm.list_run_logs(rel)) == 1
    assert [m["rel_path"] for m in sm.discover_modules()] == [rel]   # _logs/ stays hidden
    bench.copy_error()
    report = bench.root.clipboard_get()
    assert "ValueError: bad" in report and "Traceback" in report and "Exit code: 1" in report


def test_window_stop(bench):
    _open_new(bench, "import time\nprint('up', flush=True)\ntime.sleep(60)\n")
    bench.run_staged()
    _pump(bench, 20, lambda: "up" in bench.output.get("1.0", "end"))
    bench.stop()
    _pump(bench, 20, lambda: bench._run is None)
    assert bench.exit_label.cget("text").startswith("Stopped")


def test_window_dry_run_is_for_ccr_modules_only(bench):
    _open_new(bench, "x = 1\n")
    assert str(bench.check_btn.cget("state")) == "disabled"
    _open_new(bench, "import sys\nprint(sys.argv[1:])\n"
                     "print('{\"fields\": [1, 2], \"errors\": [\"no\"]}')\n", "X_CCR_GUI.py")
    assert str(bench.check_btn.cget("state")) == "normal"
    bench.dry_run()
    _pump(bench, 20, lambda: bench._run is None)
    text = bench.output.get("1.0", "end")
    assert "['--check', '--json']" in text and "2 fields found, 1 error(s)" in text


def test_window_clone_dialog_and_delete(bench):
    import tkinter as tk
    from tkinter import ttk
    bench.clone_dialog()
    win = [w for w in bench.root.winfo_children() if isinstance(w, tk.Toplevel)][-1]

    def walk(w):
        yield w
        for c in w.winfo_children():
            yield from walk(c)
    tree = next(w for w in walk(win) if isinstance(w, ttk.Treeview))
    assert len(tree.get_children()) == len(STOCK)
    tree.selection_set("K6517B I-V")
    _pump(bench)
    next(w for w in walk(win) if isinstance(w, ttk.Button) and w.cget("text") == "Clone").invoke()
    _pump(bench)
    rel = bench.current
    assert rel == sm.clone_rel_path(STOCK["K6517B I-V"]) and rel.count("/") == 2
    bench.delete_current()
    assert bench.current is None and not os.path.exists(sm.staged_path(rel))
    assert os.path.exists(STOCK["K6517B I-V"])


def test_a_real_staged_window_is_badged(staging):
    """The hook on real tkinter, in the child process that uses it."""
    if os.environ.get("PICA_REAL_WINDOWS") != "1":
        pytest.skip("opens a real window; set PICA_REAL_WINDOWS=1")
    rel = sm.create_module("w.py", (
        "import tkinter as tk\nr = tk.Tk()\nr.title('Mine')\nt = tk.Toplevel(r)\nt.wm_title('Two')\n"
        "print(r.tk.call('wm', 'title', r._w), '|', r.tk.call('wm', 'title', t._w))\nr.destroy()\n"))
    done = _run(sm.run_command(sm.staged_path(rel)), env=sm.run_environment())
    assert done.stdout.strip() == "[STAGED] Mine | [STAGED] Two", done.stderr


def test_traceback_parser_and_diff_line_mapping():
    from pica.utils import Module_Workbench_GUI as wb
    assert wb.parse_traceback_location(
        '  File "C:\\pica\\staging\\k2400\\IV.py", line 219, in run'
    ) == ("C:\\pica\\staging\\k2400\\IV.py", 219)
    assert wb.parse_traceback_location("ValueError: timeout") is None

    diff = (
        "--- a/stock.py\n"
        "+++ b/staged.py\n"
        "@@ -10,4 +10,5 @@\n"
        " ctx1\n"
        "-old\n"
        "+new1\n"
        "+new2\n"
        " ctx2\n"
    )
    assert wb.diff_line_to_staged_lineno(diff, 3) == 10   # hunk header
    assert wb.diff_line_to_staged_lineno(diff, 4) == 10   # ctx1
    assert wb.diff_line_to_staged_lineno(diff, 6) == 11   # +new1
    assert wb.diff_line_to_staged_lineno(diff, 7) == 12   # +new2
    assert wb.diff_line_to_staged_lineno(diff, 8) == 13   # ctx2


def test_window_scratchpad_paste_copy_diff_save_without_selection(bench, tmp_path, monkeypatch):
    from pica.utils import Module_Workbench_GUI as wb
    assert bench.current is None
    # Paste code directly with no staged module selected and no text selected.
    bench.root.clipboard_clear()
    bench.root.clipboard_append("x = 1\ny = 2\n")
    bench.paste_replace()
    _pump(bench)
    assert bench.code_text() == "x = 1\ny = 2\n"
    assert bench.check_syntax() is True

    # Copy all code with zero text selection.
    bench.root.clipboard_clear()
    bench.copy_all_code()
    assert bench.root.clipboard_get() == "x = 1\ny = 2\n"

    # Diff the unsaved scratchpad directly against any file path on disk.
    ref = tmp_path / "reference.py"
    ref.write_text("x = 1\ny = 99\n")
    bench.compare_var.set(str(ref))
    bench.compare()
    _pump(bench, 15, lambda: "+1  -1" in bench.diff_status.cget("text"))
    assert bench._diff_hunks

    # Save scratchpad prompts for a name and creates the staged module.
    monkeypatch.setattr(wb.simpledialog, "askstring", lambda *a, **k: "quick_paste.py")
    assert bench.save() is True
    assert bench.current == "quick_paste.py"
    assert sm.read_source(sm.staged_path("quick_paste.py"))[0] == "x = 1\ny = 2\n"


def test_window_find_replace_goto_and_hunk_navigation(bench, tmp_path):
    _open_new(bench, "alpha = 1\nbeta = 2\nalpha = 3\nalpha = 4\n", "findme.py")
    bench.toggle_find_bar(show=True)
    bench.find_var.set("alpha")
    _pump(bench)
    assert len(bench._find_matches) == 3
    bench.replace_var.set("gamma")
    bench.replace_all()
    _pump(bench)
    assert "alpha" not in bench.code_text() and bench.code_text().count("gamma") == 3
    bench.goto_var.set("3")
    bench._goto_line_event()
    assert bench.code.index("insert").startswith("3.")
    bench.hide_find_bar()


def test_syntax_check_catches_compile_time_errors_and_counts_stats():
    for bad in ("return 5\n", "break\n", "def f(a, a):\n    pass\n"):
        res = sm.check_syntax(bad, "bad.py")
        assert not res.ok and res.line == 1
    stats = sm.syntax_stats("class A:\n    def m(self):\n        return 1\n\ndef g():\n    pass\n")
    assert stats == {"lines": 6, "functions": 2, "classes": 1}


def test_window_large_file_viewport_highlighting_is_fast(bench):
    big = '"""\nmulti-line\ndocstring\n"""\n' + "\n".join(
        f"@dec\ndef fn_{i}(self, x):\n    return len(str(x)) + {i}  # comment {i}"
        for i in range(2000)
    ) + "\n"
    _open_new(bench, big, "big_module.py")
    t0 = time.monotonic()
    bench.gutter.redraw()
    bench.highlighter.highlight_visible()
    elapsed = time.monotonic() - t0
    assert elapsed < 0.5, f"viewport redraw took {elapsed:.3f}s"
    for tag in ("syn_keyword", "syn_defname", "syn_decorator", "syn_self",
                "syn_builtin", "syn_string", "syn_comment", "syn_number"):
        assert bench.code.tag_ranges(tag), f"expected {tag} to be highlighted"


def test_apply_unified_diff_exact_fuzz_and_errors(tmp_path):
    orig = "a = 1\nb = 2\nc = 3\nd = 4\n"
    ref = tmp_path / "ref.py"
    ref.write_text(orig, encoding="utf-8")
    diff = sm.compute_unified_diff("a = 1\nb = 20\nc = 3\nd = 4\n", "b/ref.py", str(ref))
    patched, stats = sm.apply_unified_diff(orig, diff)
    assert patched == "a = 1\nb = 20\nc = 3\nd = 4\n"
    assert stats["hunks"] == 1 and stats["added"] == 1 and stats["removed"] == 1

    # Line-shifted source still applies cleanly via context fuzz.
    shifted = "# header 1\n# header 2\n" + orig
    patched2, stats2 = sm.apply_unified_diff(shifted, diff)
    assert patched2 == "# header 1\n# header 2\na = 1\nb = 20\nc = 3\nd = 4\n"
    assert stats2["offsets"] == [2]

    with pytest.raises(sm.StagingError, match="did not match"):
        sm.apply_unified_diff("totally unrelated\n", diff)
    with pytest.raises(sm.StagingError, match="No unified diff hunks"):
        sm.apply_unified_diff(orig, "plain text without hunks")


def test_versioned_snapshots_and_zip_context_bundle(stock, tmp_path, staging):
    import zipfile
    rel = _clone(stock, tmp_path)
    s1 = sm.save_snapshot(
        rel, "import os\nprint('v1')\n", note="initial attempt - timeout on GPIB",
        compare_path=str(stock), run_output="VisaIOError: timeout\n", exit_code=1,
        based_on_key="K9 I-V",
    )
    s2 = sm.save_snapshot(
        rel, "import os\nprint('v2 fixed')\n", note="added settle delay - works",
        compare_path=str(stock), run_output="OK\n", exit_code=0,
        based_on_key="K9 I-V",
    )
    assert s1["label"] == "v1" and s2["label"] == "v2"
    snaps = sm.list_snapshots(rel)
    assert [s["version"] for s in snaps] == [1, 2]

    # _history/ must stay hidden from staged module discovery.
    assert [m["rel_path"] for m in sm.discover_modules()] == [rel]

    d2 = sm.read_snapshot(rel, s2["dir_name"])
    assert "-print('v1')" in d2["diff_vs_prev"] and "+print('v2 fixed')" in d2["diff_vs_prev"]
    assert "-print('stock')" in d2["diff_vs_ref"] and "+print('v2 fixed')" in d2["diff_vs_ref"]
    assert "OK" in d2["run_output"] and "added settle delay" in d2["note"]

    # Scratchpad snapshots (rel_path=None) work identically under _history/_scratchpad.
    sc1 = sm.save_snapshot(None, "x = 1\n", note="broken scratch idea",
                           run_output="ZeroDivisionError\n", exit_code=1)
    assert sc1["label"] == "v1" and len(sm.list_snapshots(None)) == 1

    # Single-module zip bundle.
    z1 = tmp_path / "trace.zip"
    out_z, summary = sm.export_context_zip(
        str(z1), rel_path=rel, current_code="import os\nprint('v2 fixed')\n",
        current_note="ready for PR", compare_path=str(stock),
        run_output="OK\n", exit_code=0,
    )
    assert os.path.isfile(out_z) and len(summary["modules"][0]["snapshots"]) == 2
    with zipfile.ZipFile(out_z) as zf:
        names = set(zf.namelist())
        assert "SUMMARY.md" in names and "bundle_summary.json" in names
        assert "current/code.py" in names and "current/note.txt" in names
        assert "current/diff_vs_ref.patch" in names and "current/run_output.log" in names
        assert any(n.endswith("diff_vs_prev.patch") for n in names)
        assert "initial attempt - timeout on GPIB" in zf.read("SUMMARY.md").decode("utf-8")

    # Export-all zip bundle includes both staged module and scratchpad history.
    z_all = tmp_path / "all_staging.zip"
    sm.export_context_zip(str(z_all), include_all=True)
    with zipfile.ZipFile(z_all) as zf:
        md = zf.read("SUMMARY.md").decode("utf-8")
        assert "K9 I-V" in md and "broken scratch idea" in md


def test_workbench_parameter_api_and_pica_console_listing(staging, tmp_path):
    from pica.utils import Module_Workbench_GUI as wb
    from pica.utils import PICA_Console_GUI as pc

    assert "Module_Workbench_GUI" in pc.API_MODULES
    assert pc.find_module("module_workbench_gui.py") == "Module_Workbench_GUI"
    assert os.path.isfile(pc.module_path("Module_Workbench_GUI"))

    parsed = pc.parse_console_command(
        'Module_Workbench_GUI --set "Notes=checking API" --set "Tab=History"'
    )
    assert parsed["error"] is None and parsed["stem"] == "Module_Workbench_GUI"

    # Real subprocess --check --json through PICA Console's run_check().
    report, err = pc.run_check("Module_Workbench_GUI", parsed["args"])
    assert err is None and report is not None
    assert report["module"] == "Module_Workbench_GUI"
    assert report["errors"] == []
    assert {s["name"] for s in report["sets"]} == {"Notes", "Tab"}

    # Bad field / missing file are reported cleanly without modifying anything.
    bad = wb.api_validate_request(wb.api_parse_argv([
        "--set", "UnknownField=1",
        "--set", "Tab=NoSuchTab",
        "--set", f"Apply Diff File={tmp_path / 'missing.patch'}",
    ]))
    assert len(bad["errors"]) == 3


def test_window_syntax_pill_apply_diff_scratchpad_notes_history_and_zip(bench, tmp_path, monkeypatch):
    from pica.utils import Module_Workbench_GUI as wb
    assert bench.current is None
    # Scratchpad Notes stay enabled before selecting or saving any module.
    assert str(bench.notes_entry.cget("state")) == "normal"
    bench.notes_var.set("found compliance glitch in sweep")

    bench.root.clipboard_clear()
    bench.root.clipboard_append("x = 1\ny = 2\n")
    bench.paste_replace()
    _pump(bench)
    assert "Syntax OK" in bench.syntax_pill.cget("text")

    # Apply a unified diff directly onto the editor buffer.
    ref = tmp_path / "base.py"
    ref.write_text("x = 1\ny = 2\n", encoding="utf-8")
    patch = sm.compute_unified_diff("x = 1\ny = 42\n", "b/base.py", str(ref))
    assert bench.apply_diff_text(patch) is True
    assert bench.code_text() == "x = 1\ny = 42\n"
    assert "Syntax OK" in bench.syntax_pill.cget("text")

    # Snapshot v1 on scratchpad, then introduce syntax error -> red pill.
    snap1 = bench.save_snapshot_now(note="v1 after patch")
    assert snap1 is not None and snap1["label"] == "v1"
    bench.code.insert("1.0", "def broken(:\n")
    assert bench.check_syntax() is False
    assert "Syntax Error" in bench.syntax_pill.cget("text") and "Ln 1" in bench.syntax_pill.cget("text")

    # Save v2 with the broken state, then restore v1 from History tab.
    snap2 = bench.save_snapshot_now(note="v2 broke parser")
    assert snap2["label"] == "v2" and len(bench._snapshots) == 2
    bench.hist_tree.selection_set(snap1["dir_name"])
    bench._on_snapshot_selected()
    bench.restore_selected_snapshot()
    assert bench.code_text() == "x = 1\ny = 42\n" and "Syntax OK" in bench.syntax_pill.cget("text")

    # Export context zip and verify contents.
    out_zip = tmp_path / "workbench_bundle.zip"
    assert bench.export_context_zip_to(str(out_zip)) == str(out_zip)
    assert out_zip.is_file()

    # Saving scratchpad carries the note into manifest.json.
    monkeypatch.setattr(wb.simpledialog, "askstring", lambda *a, **k: "noted_scratch.py")
    assert bench.save() is True
    assert sm.get_module("noted_scratch.py")["notes"] == "v1 after patch"

    # Reload button spawns a fresh Module Workbench targeting the current module.
    spawned = []
    monkeypatch.setattr(
        wb.subprocess, "Popen",
        lambda cmd, **kw: (spawned.append((cmd, kw)), types.SimpleNamespace(pid=999))[1],
    )
    assert bench.relaunch_workbench() is True
    assert len(spawned) == 1
    assert "--set" in spawned[0][0] and "Module=noted_scratch.py" in spawned[0][0]


def test_forensic_logs_saved_ignored_and_bundled_in_zip(stock, tmp_path, staging):
    import zipfile
    rel = _clone(stock, tmp_path)
    p = sm.write_run_log(rel, "RUN START\n[06:40:01.000] hello\nRUN END\n", exit_code=0)
    assert os.path.isfile(p)
    sm.append_audit_log("TEST_EVENT", f"module={rel}")
    # _logs/ must never show up in staged module discovery.
    assert [m["rel_path"] for m in sm.discover_modules()] == [rel]
    out_z = tmp_path / "with_logs.zip"
    sm.export_context_zip(str(out_z), rel_path=rel, current_code="x = 1\n")
    with zipfile.ZipFile(out_z) as zf:
        names = set(zf.namelist())
        assert f"logs/{os.path.basename(p)}" in names
        assert "logs/workbench_audit.log" in names


