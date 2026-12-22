"""Unit tests for launcher v2 updates:
1. Separate Delta Mode vs Ultra-Low Resistance (~1 µΩ – 100 MΩ) grouping.
2. Home-only Recently Used rail height compaction and _focus_main zoom restore.
3. Safe Relaunch PICA button + check_relaunch_blockers() + process tracking.
4. Ctrl+F search overlay per-row Folder button & clean wording.
5. Standalone VISA_Instrument_Scanner_GUI.py wiring (\\uE950 icon) & protected GPIB sync.
"""
import importlib.util
import inspect
import json
import os
import sys
from unittest import mock

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

V2_PATH = os.path.join(REPO_ROOT, "pica", "main_v2.py")
V2_SOURCE = open(V2_PATH, encoding="utf-8").read()


def _load_v2():
    spec = importlib.util.spec_from_file_location("pica_main_v2_updates", V2_PATH)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["pica_main_v2_updates"] = mod
    spec.loader.exec_module(mod)
    return mod


v2 = _load_v2()
from pica import main as v1  # noqa: E402
from pica import module_info as mi  # noqa: E402

NEW_K6221_2182_FILES = {
    "IV_K6221_K2182_GUI.py",
    "RT_K6221_K2182_L350_T_Control_GUI.py",
    "RT_K6221_K2182_L340_T_Control_GUI.py",
    "RT_K6221_K2182_CCR_T_Control_GUI.py",
    "RT_K6221_K2182_L350_T_Sensing_GUI.py",
    "RT_K6221_K2182_L340_T_Sensing_GUI.py",
    "RT_K6221_K2182_CC34_T_Sensing_GUI.py",
    "RT_K6221_K2182_CCR_T_Sensing_GUI.py",
    "R_vs_Time_K6221_K2182_GUI.py",
}


# ------------------------------------------- 1. Separate K6221 + K2182 groups
def test_delta_and_normal_k6221_2182_are_separate_in_catalog():
    delta_cat = next(c for c in v2.CATALOG if c["category"] == "Delta Mode (10 nΩ – 100 MΩ)")
    normal_cat = next(
        c for c in v2.CATALOG
        if c["category"] == "Ultra-Low Resistance (1 µΩ – 100 MΩ)"
    )
    delta_keys = {k for _l, k, _f in delta_cat["modules"]}
    normal_keys = {k for _l, k, _f in normal_cat["modules"]}

    # Linked RS-232 sweep stays inside Delta Mode
    assert "K6221 + 2182A DC Sweep I-V" in delta_keys
    assert "RS-232" in delta_cat["instruments"]
    assert "GPIB" in normal_cat["instruments"]

    # Zero overlap between Delta and Normal
    assert not (delta_keys & normal_keys)
    assert len(normal_keys) == 9

    # All 9 new files resolve in SCRIPT_PATHS, exist on disk, and have MODULE_INFO
    resolved_files = set()
    for key in normal_keys:
        assert key in v1.PICALauncherApp.SCRIPT_PATHS
        assert key in v2.PICALauncherV2.SCRIPT_PATHS
        path = os.path.abspath(v2.PICALauncherV2.SCRIPT_PATHS[key])
        assert os.path.exists(path), path
        assert os.path.basename(os.path.dirname(path)) == "k6221_2182"
        resolved_files.add(os.path.basename(path))
        assert key in mi.MODULE_INFO
    assert resolved_files == NEW_K6221_2182_FILES


def test_delta_and_normal_k6221_2182_are_separate_in_quick_catalog():
    dc = next(c for c in v2.QUICK_CATALOG if c["category"] == "DC Resistance")
    names = [m["name"] for m in dc["modules"]]
    assert "Ultra Low Resistance (~10 nΩ – 1 µΩ)" not in names
    assert "Low Resistance (above ~1 µΩ)" not in names
    assert "Delta Mode (10 nΩ – 100 MΩ)" in names
    assert "Ultra-Low Resistance (~1 µΩ – 100 MΩ)" in names

    delta_mod = next(m for m in dc["modules"] if m["name"] == "Delta Mode (10 nΩ – 100 MΩ)")
    normal_mod = next(
        m for m in dc["modules"]
        if m["name"] == "Ultra-Low Resistance (~1 µΩ – 100 MΩ)"
    )
    delta_keys = {p["key"] for p in delta_mod["protocols"]}
    normal_keys = {p["key"] for p in normal_mod["protocols"]}
    assert "K6221 + 2182A DC Sweep I-V" in delta_keys
    assert not (delta_keys & normal_keys)
    assert len(normal_keys) == 9
    for key in normal_keys:
        assert os.path.exists(os.path.abspath(v2.PICALauncherV2.SCRIPT_PATHS[key]))


# ------------------------------------ 2. Home-only Recent rail & zoom restore
def test_recent_stays_in_home_only_not_advanced_options():
    assert "_recent_box" in inspect.getsource(v2.PICALauncherV2._build_rail)
    for method_name in ("open_advanced", "_build_browse", "_build_adv_sidebar"):
        src = inspect.getsource(getattr(v2.PICALauncherV2, method_name))
        assert "_recent_box" not in src, method_name
        assert "_render_recent" not in src, method_name
    assert 104 <= v2.PICALauncherV2.RAIL_LOGO_SIZE <= 110


def test_focus_main_reapplies_zoomed_and_fits_recent():
    calls = []
    idle_fns = []

    class FakeRoot:
        def __init__(self, initial_state):
            self._state = initial_state

        def state(self, val=None):
            if val is None:
                return self._state
            calls.append(("state", val))
            self._state = val

        def deiconify(self):
            calls.append("deiconify")

        def lift(self):
            calls.append("lift")

        def focus_force(self):
            calls.append("focus_force")

        def after_idle(self, fn):
            idle_fns.append(fn)

    # Hidden (withdrawn) -> restores zoomed
    app = object.__new__(v2.PICALauncherV2)
    app.root = FakeRoot("withdrawn")
    app._reveal = lambda: calls.append("reveal")
    app._fit_recent = lambda: calls.append("fit_recent")
    app._focus_main()
    for fn in idle_fns:
        fn()

    assert "deiconify" in calls
    assert ("state", "zoomed") in calls
    assert "fit_recent" in calls

    # Already visible un-maximized ('normal') -> does NOT force zoomed
    calls.clear()
    idle_fns.clear()
    app.root = FakeRoot("normal")
    app._focus_main()
    assert ("state", "zoomed") not in calls


_SHARED_LIVE_ROOT = None


def _get_live_launcher(tk):
    """Build a launcher on a fresh Toplevel sharing one module-wide Tk root.

    Creating and destroying multiple tk.Tk() roots in one Windows process
    triggers Tcl's 'Can't find a usable tk.tcl' error.
    """
    global _SHARED_LIVE_ROOT
    if _SHARED_LIVE_ROOT is None:
        _SHARED_LIVE_ROOT = tk.Tk()
        _SHARED_LIVE_ROOT.withdraw()
    win = tk.Toplevel(_SHARED_LIVE_ROOT)
    win.withdraw()
    app = v2.PICALauncherV2.__new__(v2.PICALauncherV2)
    app.start_scan = lambda: None
    app._open_startup_status = lambda: None
    app._auto_launch_gpib_scanner = lambda: None
    v2.PICALauncherV2.__init__(app, win)
    return win, app


def test_home_recent_rail_has_generous_height_for_multiple_items():
    try:
        import tkinter as tk
    except Exception as exc:
        pytest.skip(f"no Tk: {exc}")
    if os.environ.get("PICA_REAL_WINDOWS") != "1":
        pytest.skip("set PICA_REAL_WINDOWS=1 to measure live Home rail height")

    from datetime import datetime
    win, app = _get_live_launcher(tk)
    try:
        now = datetime.now()
        entries = [
            {"key": k, "time": now}
            for k in (
                "K2400 R-T",
                "K6221_2182 I-V",
                "Delta Mode R-T",
                "LCR Frequency Scan",
                "K6517B I-V",
            )
        ]
        app._render_recent(entries)
        win.deiconify()
        try:
            win.state("normal")
        except tk.TclError:
            pass
        for w, h in ((1280, 720), (1366, 768), (1536, 810)):
            win.geometry(f"{w}x{h}+0+0")
            win.update()
            win.update_idletasks()
            actual_h = win.winfo_height()
            vp_h = app._recent_vp.winfo_height()
            item_h = app._recent_items[0].winfo_height()
            assert item_h > 0
            # On small CI virtual monitors (e.g. 1024x768), Win32 may clamp
            # a requested window height below `h`; enforce 3 full items for
            # every rendered height >= 720px and >= 2 items if clamped below.
            if actual_h >= 720:
                assert vp_h >= item_h * 3, (
                    f"At {w}x{h} (actual_h={actual_h}): "
                    f"recent viewport {vp_h}px < 3 items ({item_h * 3}px)"
                )
            else:
                assert vp_h >= item_h * 2, (
                    f"At {w}x{h} (clamped actual_h={actual_h}): "
                    f"recent viewport {vp_h}px < 2 items ({item_h * 2}px)"
                )
    finally:
        win.destroy()


# ----------------------------------------- 3. Safe Relaunch PICA & tracking
class _FakeProc:
    def __init__(self, alive=True, label=None, is_utility=False, script_key=None):
        self._alive = alive
        self.pid = 1234
        if label is not None:
            self.pica_label = label
        if script_key is not None:
            self.pica_script_key = script_key
        self.pica_is_utility = is_utility

    def is_alive(self):
        return self._alive


def test_check_relaunch_blockers_prunes_dead_and_separates_types():
    dead = _FakeProc(alive=False, label="Dead Mod", is_utility=False)
    meas = _FakeProc(alive=True, label="K2400 R-T", is_utility=False)
    util = _FakeProc(alive=True, label="Plotter Utility", is_utility=True)

    alive, measurements, utilities = v2.check_relaunch_blockers([dead, meas, util])
    assert alive == [meas, util]
    assert measurements == ["K2400 R-T"]
    assert utilities == ["Plotter Utility"]


def _relaunch_stub(procs):
    destroyed = []

    class FakeRoot:
        def destroy(self):
            destroyed.append(True)

    app = object.__new__(v2.PICALauncherV2)
    app.root = FakeRoot()
    app._adv_win = None
    app.launched_processes = list(procs)
    app.logs = []
    app.log = app.logs.append
    app._dialog_master = lambda: app.root
    return app, destroyed


def test_relaunch_blocked_when_measurement_window_alive():
    dead = _FakeProc(alive=False, label="Closed Scan", is_utility=False)
    live_meas = _FakeProc(alive=True, label="Delta Mode R-T", is_utility=False)
    app, destroyed = _relaunch_stub([dead, live_meas])

    with mock.patch.object(v2.messagebox, "showwarning") as warn, \
            mock.patch.object(v2.subprocess, "Popen") as popen:
        ok = app.relaunch_pica(advanced=True)

    assert ok is False
    warn.assert_called_once()
    assert "Delta Mode R-T" in warn.call_args[0][1]
    assert "Closed Scan" not in warn.call_args[0][1]
    popen.assert_not_called()
    assert destroyed == []
    assert app.launched_processes == [live_meas]


def test_relaunch_prompts_for_utility_only_and_proceeds_when_confirmed():
    util = _FakeProc(alive=True, label="Plotter Utility", is_utility=True)
    app, destroyed = _relaunch_stub([util])

    with mock.patch.object(v2.messagebox, "askyesno", return_value=False) as ask, \
            mock.patch.object(v2.subprocess, "Popen") as popen:
        assert app.relaunch_pica(advanced=False) is False
    ask.assert_called_once()
    assert "Plotter Utility" in ask.call_args[0][1]
    assert "startup GPIB bus scan" in ask.call_args[0][1]
    popen.assert_not_called()
    assert destroyed == []

    with mock.patch.object(v2.messagebox, "askyesno", return_value=True), \
            mock.patch.object(v2.subprocess, "Popen") as popen:
        assert app.relaunch_pica(advanced=False) is True
    popen.assert_called_once()
    assert "advanced=False" in popen.call_args[0][0][2]
    if sys.platform == "win32":
        flags = popen.call_args.kwargs.get("creationflags", 0)
        assert flags & v2.subprocess.CREATE_NO_WINDOW
        assert not (flags & getattr(v2.subprocess, "DETACHED_PROCESS", 0x8))
    assert destroyed == [True]


def test_relaunch_blocked_while_scanning():
    app, destroyed = _relaunch_stub([])
    app._scanning = True
    with mock.patch.object(v2.messagebox, "showwarning") as warn, \
            mock.patch.object(v2.subprocess, "Popen") as popen:
        assert app.relaunch_pica(advanced=False) is False
    warn.assert_called_once()
    assert "scan" in warn.call_args[0][1].lower()
    popen.assert_not_called()
    assert destroyed == []


def test_relaunch_keeps_warm_spare_intact_if_popen_fails():
    app, destroyed = _relaunch_stub([])
    spare = mock.Mock()
    old_spare, old_root = v2._warm_spare, v2._warm_spare_root
    v2._warm_spare, v2._warm_spare_root = spare, app.root
    try:
        with mock.patch.object(v2.subprocess, "Popen", side_effect=OSError("boom")), \
                mock.patch.object(v2.messagebox, "showerror") as err:
            assert app.relaunch_pica(advanced=True) is False
        assert v2._warm_spare is spare
        assert v2._warm_spare_root is app.root
    finally:
        v2._warm_spare, v2._warm_spare_root = old_spare, old_root
    spare.shutdown.assert_not_called()
    err.assert_called_once()
    assert destroyed == []


def test_relaunch_command_frozen_mode():
    with mock.patch.object(v2.sys, "frozen", True, create=True), \
            mock.patch.object(v2.sys, "executable", "C:\\PICA\\pica.exe"):
        cmd_home, _ = v2._relaunch_command(advanced=False)
        cmd_adv, _ = v2._relaunch_command(advanced=True)
    assert cmd_home == ["C:\\PICA\\pica.exe", "--home"]
    assert cmd_adv == ["C:\\PICA\\pica.exe", "--advanced"]
    assert v2._parse_launch_mode(["--advanced"], default_advanced=False) is True
    assert v2._parse_launch_mode(["--home"], default_advanced=True) is False
    assert v2._parse_launch_mode([], default_advanced=True) is True
    assert v2._parse_launch_mode([], default_advanced=False) is False


def test_is_proc_alive_supports_popen_and_process():
    class _FakePopen:
        def __init__(self, rc):
            self._rc = rc

        def poll(self):
            return self._rc

    assert v2._is_proc_alive(_FakePopen(None)) is True
    assert v2._is_proc_alive(_FakePopen(0)) is False
    assert v2._is_proc_alive(_FakeProc(alive=True)) is True
    assert v2._is_proc_alive(_FakeProc(alive=False)) is False
    assert v2._is_proc_alive(None) is False


def test_start_scan_and_tplog_tick_ignore_utility_windows():
    util = _FakeProc(alive=True, label="Plotter Utility", is_utility=True)
    meas = _FakeProc(alive=True, label="K2400 R-T", is_utility=False)

    # start_scan: open utility does NOT prompt; real measurement DOES prompt
    app = object.__new__(v2.PICALauncherV2)
    app._scanning = False
    app._strips = []
    app.launched_processes = [util]
    app.log = lambda _m: None
    app._paint_streamed_rows = lambda _s: None
    app._paint_scan_progress = lambda _s: None

    class _FakeBool:
        def get(self):
            return False

    app._skip_secondary = _FakeBool()

    with mock.patch.object(v2.messagebox, "askyesno") as ask, \
            mock.patch.object(v2.threading, "Thread") as th:
        app.start_scan()
    ask.assert_not_called()
    th.assert_called_once()

    app._scanning = False
    app.launched_processes = [util, meas]
    with mock.patch.object(v2.messagebox, "askyesno", return_value=False) as ask, \
            mock.patch.object(v2.threading, "Thread") as th:
        app.start_scan()
    ask.assert_called_once()
    th.assert_not_called()

    # _tplog_tick: read_t=True when only utility is open; False with measurement
    class _FakeRoot:
        def after(self, _ms, _fn):
            return "after_id"

    app.root = _FakeRoot()
    app._scanning = False
    app._last_scan = {"detected": {}}
    lg = {"interval_s": 5.0, "busy": False, "after": None}
    app._tplog = lg
    app.launched_processes = [util]
    with mock.patch.object(v2.threading, "Thread") as th, \
            mock.patch.object(v2, "load_pressure_gauge", return_value=None):
        app._tplog_tick()
    assert th.call_args.kwargs["args"][3] is True

    lg["busy"] = False
    app.launched_processes = [util, meas]
    with mock.patch.object(v2.threading, "Thread") as th, \
            mock.patch.object(v2, "load_pressure_gauge", return_value=None):
        app._tplog_tick()
    assert th.call_args.kwargs["args"][3] is False


def test_relaunch_buttons_and_menu_wired():
    assert 'label="Relaunch PICA"' in inspect.getsource(v2.PICALauncherV2._build_menubar)
    tb_src = inspect.getsource(v2.PICALauncherV2._build_toolbar)
    adv_src = inspect.getsource(v2.PICALauncherV2.open_advanced)
    assert "relaunch_pica(advanced=False)" in tb_src
    assert "self._icon('relaunch')" in tb_src
    assert "relaunch_pica(advanced=True)" in adv_src
    assert "self._icon('relaunch')" in adv_src
    style_src = inspect.getsource(v2.PICALauncherV2._setup_styles)
    for style_name in ("'Aux.TButton'", "'AuxIcon.TButton'",
                       "'TButton'", "'TCheckbutton'", "'TRadiobutton'",
                       "'TNotebook.Tab'"):
        idx = style_src.index(style_name)
        block = style_src[idx:idx + 260]
        assert "focusthickness=0" in block, style_name
        assert "focuscolor=" in block, style_name


# ------------------------------------------- 4. Ctrl+F Folder button & wording
def test_search_panel_folder_button_and_clean_wording():
    src = inspect.getsource(v2.PICALauncherV2._search_panel_for)
    list_src = inspect.getsource(v2._SearchRowList)
    assert "does not launch" not in V2_SOURCE.lower()
    assert "does not load" not in V2_SOURCE.lower()
    assert "Open containing folder" in list_src
    assert "Folder opens directory" in src
    assert "on_folder=self._search_open_folder" in src

    opened, launched = [], []
    app = object.__new__(v2.PICALauncherV2)
    app.open_script_folder = opened.append
    app.launch_script = launched.append
    ret = app._search_open_folder("K2400 R-T")
    assert ret == "break"
    assert opened == ["K2400 R-T"]
    assert launched == []
    # _add_tooltip must preserve existing hover handlers via add='+'
    tip_src = inspect.getsource(v2.PICALauncherV2._add_tooltip)
    assert 'bind("<Enter>", show, add=\'+\')' in tip_src
    assert 'bind("<Leave>", hide, add=\'+\')' in tip_src


def test_live_search_row_list_see_zero_and_setting_omits_folder():
    try:
        import tkinter as tk
    except Exception as exc:
        pytest.skip(f"no Tk: {exc}")
    if os.environ.get("PICA_REAL_WINDOWS") != "1":
        pytest.skip("set PICA_REAL_WINDOWS=1 to run live Ctrl+F search widget checks")

    win, app = _get_live_launcher(tk)
    try:
        win.geometry("1280x820+0+0")
        win.deiconify()
        win.update()

        entry = app.open_search()
        entry.delete(0, "end")
        entry.insert(0, "rt")
        results = app.run_search(entry)
        win.update()
        win.update_idletasks()
        assert len(results) > 10, f"expected >10 matches for 'rt', got {len(results)}"
        lb = app._search_list
        assert lb._offset == 0
        bbox0 = lb.bbox(0)
        assert bbox0 is not None and bbox0[1] >= 0

        # Setting row ("Pressure Gauge Setup") must omit the Folder pill
        entry.delete(0, "end")
        entry.insert(0, "pressure gauge")
        sres = app.run_search(entry)
        win.update()
        setting_idxs = [i for i, r in enumerate(sres) if r.get("setting")]
        assert setting_idxs, f"expected Pressure Gauge setting in results: {sres}"
        for i in setting_idxs:
            assert lb.folder_buttons[i] is None
    finally:
        win.destroy()


# ----------------------- 5. VISA Instrument Scanner wiring & protected sync
def test_visa_scanner_wiring_and_icon():
    assert os.path.exists(v1.VISA_SCANNER_PATH)
    assert v2.PICALauncherV2.ICONS["visa_scanner"] == ("\uE950", "⚡")
    assert v2.PICALauncherV2.SCRIPT_PATHS["VISA Instrument Scanner"]
    assert "VISA Instrument Scanner" in mi.MODULE_INFO
    assert ("VISA Instrument Scanner (Live Status)", "VISA Instrument Scanner") in v2.DIAGNOSTIC_TOOLS
    assert "command=self.open_instrument_status" in inspect.getsource(v2.PICALauncherV2._build_toolbar)
    assert "command=self.open_instrument_status" in inspect.getsource(v2.PICALauncherV2.open_advanced)
    assert 'label="VISA Instrument Scanner (Live Status)"' in inspect.getsource(v2.PICALauncherV2._build_menubar)

    app = object.__new__(v2.PICALauncherV2)
    app.launched_processes = []
    fake_proc = _FakeProc(alive=True)
    with mock.patch.object(v2, "PYVISA_AVAILABLE", True), \
            mock.patch.object(v2, "launch_visa_scanner", return_value=fake_proc):
        app._launch_visa_scanner()
    assert app.launched_processes == [fake_proc]
    assert fake_proc.pica_is_utility is True
    assert fake_proc.pica_script_key == "VISA Instrument Scanner"


def test_protected_addresses_union_and_atomic_dual_save(tmp_path, monkeypatch):
    local_cfg = tmp_path / "local_data" / "launcher_protected_gpib.json"
    legacy_cfg = tmp_path / "launcher_protected_gpib.json"
    local_cfg.parent.mkdir(parents=True)
    local_cfg.write_text(json.dumps({"skip_addresses": [10]}), encoding="utf-8")
    legacy_cfg.write_text(json.dumps({"skip_addresses": [20]}), encoding="utf-8")

    monkeypatch.setattr(v2, "LOCAL_PROTECTED_ADDRESS_FILE", str(local_cfg))
    monkeypatch.setattr(v2, "PROTECTED_ADDRESS_FILE", str(legacy_cfg))

    assert v2.load_protected_addresses() == {10, 20}
    assert v2.save_protected_addresses({5, 10, 99, -1}) is True
    assert json.loads(local_cfg.read_text(encoding="utf-8"))["skip_addresses"] == [5, 10]
    assert json.loads(legacy_cfg.read_text(encoding="utf-8"))["skip_addresses"] == [5, 10]
    assert not list(local_cfg.parent.glob(".tmp_protected_*"))
    assert not list(legacy_cfg.parent.glob(".tmp_protected_*"))
