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

from pica import spawn_target as _spawn_target_preloaded  # noqa: E402,F401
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

    class FakeScale(sup.FakeWidget):
        TK_CLASS = "Scale"

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._val = kwargs.get("from_", 0)

        def get(self):
            var = self._opts.get("variable")
            return var.get() if isinstance(var, sup.FakeVar) else self._val

        def set(self, v):
            var = self._opts.get("variable")
            if isinstance(var, sup.FakeVar):
                var.set(v)
            else:
                self._val = v

    mods["tkinter"].Scale = FakeScale
    mods["tkinter.ttk"].Scale = sup._ttk(FakeScale, "TScale")
    mods["tkinter.simpledialog"] = mock.MagicMock(name="simpledialog")
    pil_tk = types.ModuleType("PIL.ImageTk")
    pil_tk.PhotoImage = mock.MagicMock(name="PhotoImage")
    mods["PIL.ImageTk"] = pil_tk
    return mods


@contextlib.contextmanager
def _fake_tk_installed():
    """Put the fake tkinter and ImageTk in place, whatever was imported before.

    `from PIL import ImageTk` reads the attribute on the PIL package first, so
    once another test has loaded the real ImageTk, replacing it in sys.modules
    alone is not enough: the logo would then need a real Tk window.
    """
    import PIL
    mods = _fake_tk_with_listbox()
    with mock.patch.dict(sys.modules, mods), \
            mock.patch.object(PIL, "ImageTk", mods["PIL.ImageTk"], create=True):
        yield


def _build_mapped_gui(stem):
    """Load and build a mapped module on fake Tk + stubbed VISA."""
    spec = runner.MAPPED_MODULES[stem]
    with _fake_tk_installed(), \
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


def test_mapped_modules_cover_all_non_ccr_guis_and_match_catalog_and_console():
    pica_dir = os.path.join(sup.ROOT, "pica")
    disk_non_ccr = {}
    for dirpath, _dirnames, filenames in os.walk(pica_dir):
        rel_dir = os.path.relpath(dirpath, pica_dir).replace("\\", "/")
        top = rel_dir.split("/")[0]
        if top in ("staging", "utils"):
            continue
        for fn in filenames:
            if fn.endswith("_GUI.py") and "_CCR" not in fn:
                stem = fn[:-3]
                rel = f"{rel_dir}/{fn}" if rel_dir != "." else fn
                disk_non_ccr[stem] = rel

    mapped = set(runner.MAPPED_MODULES)
    excluded = set(runner.EXCLUDED_NON_CCR_MODULES)
    assert not (mapped & excluded), f"Overlap between mapped and excluded: {mapped & excluded}"
    assert mapped | excluded == set(disk_non_ccr), (
        f"Non-CCR GUI coverage mismatch: "
        f"missing={sorted(set(disk_non_ccr) - (mapped | excluded))}, "
        f"extra={sorted((mapped | excluded) - set(disk_non_ccr))}"
    )
    assert len(mapped) >= 100

    for stem, spec in runner.MAPPED_MODULES.items():
        path = runner.module_script_path(stem)
        assert os.path.isfile(path), path
        assert "_CCR" not in stem
        assert len(spec["fields"]) >= 1, f"{stem} has no mapped fields"
        seen_names = set()
        for f in spec["fields"]:
            assert len(f["name"]) <= 45, f"{stem}: overly long field name {f['name']!r}"
            assert "row " not in f["name"].lower(), f"{stem}: heuristic Row name {f['name']!r}"
            assert "~0:" not in f["name"], f"{stem}: dynamic timer name {f['name']!r}"
            for bad_ch in ("=", ";", " #"):
                assert bad_ch not in f["name"], f"{stem}: illegal token {bad_ch!r} in {f['name']!r}"
            for alias in f.get("aliases", ()):
                for bad_ch in ("=", ";", " #"):
                    assert bad_ch not in alias, f"{stem}: illegal token {bad_ch!r} in alias {alias!r}"
            if (f.get("numeric") or f.get("numeric_list")) and any(
                tok in f["name"].lower()
                for tok in (
                    "current", "voltage", "compliance", "temp", "rate", "bias",
                    "cutoff", "setpoint", "custom", "sweep start", "sweep stop",
                    "test level", "acv", "ladder", "p (", "i (", "d (",
                    "zone t", "htr user", "htr res",
                )
            ):
                assert any(
                    f.get(b) is not None for b in ("min_val", "max_val", "max_abs")
                ), f"{stem}: physical field {f['name']!r} missing bounds"
            if f.get("allow_unlisted") and not f.get("is_visa"):
                allowed_non_visa = {
                    ("Sensor_Curve_Loader_L340_L350_GUI", "Target user curve"),
                    ("Pressure_Log_TPG361_GUI", "Port"),
                    ("PPMS_Plotter_GUI", "X-Axis Column"),
                    ("PPMS_Plotter_GUI", "Y-Axis Column"),
                }
                assert (stem, f["name"]) in allowed_non_visa, (
                    f"{stem}: allow_unlisted field {f['name']!r} must set is_visa=True "
                    "or be explicitly allow-listed"
                )
            key = runner._lookup_key(f["name"])
            assert key not in seen_names, f"{stem}: duplicate field name {f['name']!r}"
            seen_names.add(key)

    # Packaging guard (H7): catalog JSON must be listed in pyproject.toml and MANIFEST.in
    assert "utils/parameter_api_catalog.json" in sup.read_text("pyproject.toml")
    assert "pica/utils/parameter_api_catalog.json" in sup.read_text("MANIFEST.in")

    # Every api_maps/*.py file must be pure ASCII
    maps_dir = os.path.join(sup.ROOT, "pica", "utils", "api_maps")
    for fn in os.listdir(maps_dir):
        if fn.endswith(".py"):
            sup.read_text(f"pica/utils/api_maps/{fn}").encode("ascii")

    # Pure JSON catalog must match runner.MAPPED_MODULES exactly
    cat_path = os.path.join(sup.ROOT, "pica", "utils", "parameter_api_catalog.json")
    with open(cat_path, encoding="utf-8") as f:
        catalog = json.load(f)
    assert set(catalog) == mapped
    for stem, (rel_path, title) in catalog.items():
        assert rel_path == runner.MAPPED_MODULES[stem]["rel_path"]
        assert title == runner.MAPPED_MODULES[stem]["title"]


def test_all_mapped_modules_build_and_resolve_every_field():
    """Live check across every mapped non-CCR GUI on fake Tk + stubbed VISA."""
    failures = []
    with _fake_tk_installed(), \
            runner.stub_visa_for_check(), \
            mock.patch.object(atexit, "register", lambda fn, *a, **k: fn):
        for stem, spec in sorted(runner.MAPPED_MODULES.items()):
            try:
                _path, ns = runner.load_module_namespace(stem)
                gui_cls = ns[spec["gui_class"]]
                tk_mod = ns.get("tk") or sys.modules["tkinter"]
                root = tk_mod.Tk()
                app = gui_cls(root)
                for fspec in spec["fields"]:
                    runner._resolve_target(app, fspec)
                    # Default-value self-validation (catches H1, M1, L1 across all 107 modules)
                    default_val = runner.read_field_value(app, fspec)
                    if (
                        default_val
                        and not fspec.get("is_dir")
                        and not fspec.get("is_visa")
                        and fspec["kind"] not in ("listbox_floats", "listbox_strings", "attr_float_list")
                        and not runner.field_is_disabled(app, fspec)
                    ):
                        try:
                            runner.check_field_value(app, fspec, default_val)
                        except runner.ApiError as derr:
                            failures.append(
                                f"{stem}.{fspec['name']}: default {default_val!r} failed validation: {derr}"
                            )
                rep = runner.check_app(app, stem, [])
                if rep["errors"]:
                    failures.append(f"{stem}: check errors {rep['errors']}")
                visa_fields = [f for f in spec["fields"] if f.get("is_visa")]
                if len(visa_fields) >= 2:
                    bad_v = runner.check_app(app, stem, [(visa_fields[0]["name"], "banana")])
                    if not bad_v["errors"]:
                        failures.append(f"{stem}: accepted invalid VISA 'banana' on {visa_fields[0]['name']}")
                    dup_v = runner.check_app(
                        app,
                        stem,
                        [
                            (visa_fields[0]["name"], "GPIB0::12::INSTR"),
                            (visa_fields[1]["name"], "GPIB0::12::INSTR"),
                        ],
                    )
                    if not dup_v["errors"]:
                        failures.append(
                            f"{stem}: accepted duplicate VISA on "
                            f"{visa_fields[0]['name']} & {visa_fields[1]['name']}"
                        )
                if len(rep["fields"]) != len(spec["fields"]):
                    failures.append(
                        f"{stem}: field count {len(rep['fields'])} != {len(spec['fields'])}"
                    )
                if spec["start_button"] and getattr(app, spec["start_button"], None) is None:
                    failures.append(f"{stem}: missing start_button '{spec['start_button']}'")
                live = runner.rebind_picklable_helpers(ns, spec["gui_class"])
                if "run_script_process" in live:
                    data = pickle.dumps(live["run_script_process"])
                    if pickle.loads(data) is not live["run_script_process"]:
                        failures.append(f"{stem}: run_script_process round-trip pickle mismatch")
                root.destroy()
            except Exception as exc:
                failures.append(f"{stem}: {type(exc).__name__}: {exc}")
    assert not failures, "Mapped module live-resolution failures:\n  " + "\n  ".join(failures)


def test_resolve_module_stem_accepts_stem_filename_and_path():
    assert runner.resolve_module_stem("iv_k2400_gui") == "IV_K2400_GUI"
    assert runner.resolve_module_stem("IV_K2400_GUI.py") == "IV_K2400_GUI"
    assert runner.resolve_module_stem(
        r"pica\keithley\k2400\RT_K2400_L350_T_Control_GUI.py"
    ) == "RT_K2400_L350_T_Control_GUI"
    assert runner.resolve_module_stem("Unknown_Module_GUI") is None


def test_rebind_picklable_helpers_restores_spawn_picklability():
    for stem in ("IV_K2400_GUI", "RT_K2400_L350_T_Control_GUI", "Step_Frequency_Scan_E4980A_GUI"):
        spec = runner.MAPPED_MODULES[stem]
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
    with _fake_tk_installed(), \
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
        with _fake_tk_installed(), \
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


def test_opus_review_regression_guards_across_families():
    # M3: TCPIP0::192.168.1.5::INSTR accepted
    _ns, iv_app, _root = _build_mapped_gui("IV_K2400_GUI")
    rep_tcp = runner.check_app(iv_app, "IV_K2400_GUI", [("Keithley 2400 VISA", "TCPIP0::192.168.1.5::INSTR")])
    assert rep_tcp["errors"] == [], rep_tcp["errors"]

    # C1: IV_K6221_DC_Sweep_GUI Sample Name vs Stop Current (uA) write to distinct widgets
    _ns, k6221_app, _root = _build_mapped_gui("IV_K6221_DC_Sweep_GUI")
    rep_c1 = runner.check_app(
        k6221_app,
        "IV_K6221_DC_Sweep_GUI",
        [("Sample Name", "S1"), ("Stop Current (uA)", "100")],
    )
    assert rep_c1["errors"] == [], rep_c1["errors"]
    assert k6221_app.entries["Sample Name"].get() == "S1"
    assert k6221_app.entries["Stop Current"].get() == "100"

    # C2: Field_Step_Freq_Scan_E4980A_GUI updates model self.fields and re-renders listbox
    _ns, fs_app, _root = _build_mapped_gui("Field_Step_Freq_Scan_E4980A_GUI")
    rep_c2 = runner.check_app(fs_app, "Field_Step_Freq_Scan_E4980A_GUI", [("Fields (Oe)", "0, 5000, 10000")])
    assert rep_c2["errors"] == [], rep_c2["errors"]
    assert fs_app.fields == [0.0, 5000.0, 10000.0]
    assert len(fs_app.listbox.get(0, "end")) == 3

    # H2 + M1: T_Control_L350_DirectControl_GUI PID Preset runs callback & Output Mode rejects bogus
    _ns, ls_app, _root = _build_mapped_gui("T_Control_L350_DirectControl_GUI")
    bad_mode = runner.check_app(ls_app, "T_Control_L350_DirectControl_GUI", [("Output Mode", "bogus")])
    assert bad_mode["errors"], "Expected invalid Output Mode choice to be rejected"
    rep_pid = runner.check_app(
        ls_app, "T_Control_L350_DirectControl_GUI", [("PID Preset", "Fast (P=50, I=20, D=0)")]
    )
    assert rep_pid["errors"] == [], rep_pid["errors"]
    assert float(ls_app.pid_p_entry.get()) == 50.0

    # H3: Step_Frequency_Scan_L340_E4980A_GUI has Ramp Mode + Fixed Rate active_when
    _ns, l340_sf, _root = _build_mapped_gui("Step_Frequency_Scan_L340_E4980A_GUI")
    rep_h3 = runner.check_app(
        l340_sf,
        "Step_Frequency_Scan_L340_E4980A_GUI",
        [("Fixed Rate (K/min)", "1.5"), ("Ramp Mode", "Fixed")],
    )
    assert rep_h3["errors"] == [], rep_h3["errors"]
    assert l340_sf.entries["rate"]["entry"].get() == "1.5"

    # H6 + H2: CV_KE4980A_GUI Cycle Mode works and triggers callback
    _ns, cv_app, _root = _build_mapped_gui("CV_KE4980A_GUI")
    rep_cv = runner.check_app(cv_app, "CV_KE4980A_GUI", [("Cycle Mode", "on")])
    assert rep_cv["errors"] == [], rep_cv["errors"]
    cm_spec = runner.find_field_spec(runner.MAPPED_MODULES["CV_KE4980A_GUI"], "Cycle Mode")
    cyc_spec = runner.find_field_spec(runner.MAPPED_MODULES["CV_KE4980A_GUI"], "No. of Cycles")
    assert runner.read_field_value(cv_app, cm_spec) == "on"
    assert runner.field_is_disabled(cv_app, cyc_spec) is False

    # M2 + M5: AC_Resistivity_K6221_SR830_GUI validates VISA and exposes SR830 Sensitivity
    _ns, sr_app, _root = _build_mapped_gui("AC_Resistivity_K6221_SR830_GUI")
    bad_visa = runner.check_app(
        sr_app,
        "AC_Resistivity_K6221_SR830_GUI",
        [("SR830 VISA", "GPIB0::13::INSTR"), ("Keithley 6221 VISA", "GPIB0::13::INSTR")],
    )
    assert bad_visa["errors"] and "Duplicate VISA" in bad_visa["errors"][0]
    ok_sr = runner.check_app(sr_app, "AC_Resistivity_K6221_SR830_GUI", [("SR830 Sensitivity", "1 mV/nA")])
    assert ok_sr["errors"] == [], ok_sr["errors"]


def test_opus_b1_to_b5_blocker_guards():
    # B1: K2400_DirectControl_GUI must not expose Unlock; blocking dialog during --check rolls back
    assert runner.find_field_spec(runner.MAPPED_MODULES["K2400_DirectControl_GUI"], "Unlock") is None
    ns_iv, iv_app, _root = _build_mapped_gui("IV_K2400_GUI")
    orig_cb = iv_app._on_sweep_type_change

    def _dialog_on_change(event=None):
        ns_iv["messagebox"].askyesno("Safety", "Confirm?")
        orig_cb(event)

    with mock.patch.object(iv_app, "_on_sweep_type_change", _dialog_on_change):
        rep_dlg = runner.apply_request(
            iv_app,
            "IV_K2400_GUI",
            [("Sample Name", "ShouldRollback"), ("Sweep Type", "0 to Max")],
            start=False,
            echo=False,
            module_ns=ns_iv,
        )
    assert rep_dlg["outcome"] == "rejected"
    assert rep_dlg["sets"] == []
    assert any("blocking dialog" in e for e in rep_dlg["errors"])
    assert iv_app.entries["Sample Name"].get() == ""
    assert iv_app.sweep_type_cb.get() == "-Max to Max"

    # B2: Polling Voltage, K6221 AC rms, custom lists, AC_Resistivity Sweep stop
    _ns, pol_app, _root = _build_mapped_gui("Polling_K6517B_GUI")
    assert runner.check_app(pol_app, "Polling_K6517B_GUI", [("Voltage (V)", "99999")])["errors"]
    assert runner.check_app(pol_app, "Polling_K6517B_GUI", [("Voltage (V)", "banana")])["errors"]
    assert runner.check_app(pol_app, "Polling_K6517B_GUI", [("Voltage (V)", "100")])["errors"] == []

    _ns, k6221_dc, _root = _build_mapped_gui("IV_K6221_DC_Sweep_GUI")
    assert runner.check_app(
        k6221_dc,
        "IV_K6221_DC_Sweep_GUI",
        [("Sweep Type", "Custom List"), ("Custom List", "0, 900000")],
    )["errors"]

    _ns, k6221_iv, _root = _build_mapped_gui("IV_K6221_K2182_GUI")
    assert runner.check_app(
        k6221_iv,
        "IV_K6221_K2182_GUI",
        [("Sweep Type", "Custom List"), ("Custom List", "0, 5000")],
    )["errors"]

    _ns, k2400_2182, _root = _build_mapped_gui("IV_K2400_K2182_GUI")
    assert runner.check_app(
        k2400_2182,
        "IV_K2400_K2182_GUI",
        [("Sweep Type", "Custom List"), ("Custom List", "0, 5000")],
    )["errors"]

    _ns, sr_app, _root = _build_mapped_gui("AC_Resistivity_K6221_SR830_GUI")
    assert runner.check_app(
        sr_app, "AC_Resistivity_K6221_SR830_GUI", [("Current (A rms)", "0.105")]
    )["errors"]
    assert runner.check_app(
        sr_app,
        "AC_Resistivity_K6221_SR830_GUI",
        [("Mode", "Current sweep (ohmic / linearity check)"), ("Sweep stop", "5")],
    )["errors"]
    assert runner.check_app(
        sr_app,
        "AC_Resistivity_K6221_SR830_GUI",
        [("Mode", "Current sweep (ohmic / linearity check)"), ("Sweep stop", "0.05")],
    )["errors"] == []

    # B3: Bad & duplicate VISA rejected on multi-instrument AC / lock-in modules
    _ns, rt_sr, _root = _build_mapped_gui("RT_AC_K6221_SR830_L350_T_Control_GUI")
    assert runner.check_app(
        rt_sr, "RT_AC_K6221_SR830_L350_T_Control_GUI", [("SR830 lock-in", "banana")]
    )["errors"]
    dup_rt = runner.check_app(
        rt_sr,
        "RT_AC_K6221_SR830_L350_T_Control_GUI",
        [("Lakeshore 350", "GPIB0::12::INSTR"), ("Keithley 6221 VISA", "GPIB0::12::INSTR")],
    )
    assert dup_rt["errors"] and "Duplicate VISA" in dup_rt["errors"][0]

    # B4: Atomic rollback on write failure (no partial fill on CV_KE4980A_GUI) + mode ordering
    _ns, cv_app, _root = _build_mapped_gui("CV_KE4980A_GUI")
    sample_spec = runner.find_field_spec(runner.MAPPED_MODULES["CV_KE4980A_GUI"], "Sample Name")
    orig_sample = runner.read_field_value(cv_app, sample_spec)
    cm_spec = runner.find_field_spec(runner.MAPPED_MODULES["CV_KE4980A_GUI"], "Cycle Mode")
    orig_cm = runner.read_field_value(cv_app, cm_spec)
    rep_part = runner.check_app(
        cv_app,
        "CV_KE4980A_GUI",
        [("Sample Name", "PARTIAL"), ("Cycle Mode", "on"), ("V Start (V)", "1")],
    )
    assert rep_part["errors"] and rep_part["sets"] == []
    assert runner.read_field_value(cv_app, sample_spec) == orig_sample
    assert runner.read_field_value(cv_app, cm_spec) == orig_cm

    _ns, mem_app, _root = _build_mapped_gui("Memristor_Endurance_K2400_GUI")
    rep_mem_rev = runner.check_app(
        mem_app,
        "Memristor_Endurance_K2400_GUI",
        [("Pulse Set (V)", "2.5"), ("Mode", "pulse")],
    )
    assert rep_mem_rev["errors"] == [], rep_mem_rev["errors"]

    # B5: Corrected delay & trigger-line bounds
    _ns, k197_rt, _root = _build_mapped_gui("RT_AC_K6221_K197A_L350_T_Control_GUI")
    assert runner.check_app(
        k197_rt, "RT_AC_K6221_K197A_L350_T_Control_GUI", [("Settle after a setpoint (s)", "0")]
    )["errors"] == []
    assert runner.check_app(
        k197_rt, "RT_AC_K6221_K197A_L350_T_Control_GUI", [("Settle after a setpoint (s)", "600")]
    )["errors"] == []

    _ns, tscan, _root = _build_mapped_gui("Temprature_Scan_E4980A_GUI")
    assert runner.check_app(
        tscan, "Temprature_Scan_E4980A_GUI", [("Delay per Freq (s)", "0.1")]
    )["errors"] == []
    assert runner.check_app(
        tscan, "Temprature_Scan_E4980A_GUI", [("Delay per Freq (s)", "2000000")]
    )["errors"]

    assert runner.check_app(
        sr_app, "AC_Resistivity_K6221_SR830_GUI", [("Phase marker line", "3")]
    )["errors"] == []
    assert runner.check_app(
        sr_app, "AC_Resistivity_K6221_SR830_GUI", [("Phase marker line", "99")]
    )["errors"]

    # Non-blocking polish items from Opus re-verification: Acv, CC34/L340 PID, CV ladder, RangeControl
    _ns, corr_app, _root = _build_mapped_gui("Correction_OpenShort_AlphaAN_GUI")
    assert runner.check_app(corr_app, "Correction_OpenShort_AlphaAN_GUI", [("Acv", "9999")])["errors"]
    assert runner.check_app(corr_app, "Correction_OpenShort_AlphaAN_GUI", [("Acv", "1.0")])["errors"] == []

    _ns, cc34_dc, _root = _build_mapped_gui("T_Control_CC34_DirectControl_GUI")
    assert runner.check_app(cc34_dc, "T_Control_CC34_DirectControl_GUI", [("P (0-1000, unitless)", "99999")])["errors"]
    assert runner.check_app(cc34_dc, "T_Control_CC34_DirectControl_GUI", [("I (0-1000 seconds)", "-5")])["errors"]
    assert runner.check_app(cc34_dc, "T_Control_CC34_DirectControl_GUI", [("D (0-1000 /second)", "50")])["errors"] == []

    _ns, l340_dc, _root = _build_mapped_gui("T_Control_L340_DirectControl_GUI")
    assert runner.check_app(l340_dc, "T_Control_L340_DirectControl_GUI", [("P (0-1000)", "99999")])["errors"]
    assert runner.check_app(l340_dc, "T_Control_L340_DirectControl_GUI", [("I (0-1000)", "-5")])["errors"]
    assert runner.check_app(l340_dc, "T_Control_L340_DirectControl_GUI", [("D (0-1000 s)", "50")])["errors"] == []

    assert runner.check_app(cv_app, "CV_KE4980A_GUI", [("ladder", "banana 9999")])["errors"]
    assert runner.check_app(cv_app, "CV_KE4980A_GUI", [("ladder", "1, 2, 50")])["errors"]
    _ns, cv_aa, _root = _build_mapped_gui("CV_AlphaAN_GUI")
    assert runner.check_app(cv_aa, "CV_AlphaAN_GUI", [("ladder", "banana 9999")])["errors"]
    _ns, ms_lad, _root = _build_mapped_gui("Memristor_Sweep_K2400_GUI")
    assert runner.check_app(ms_lad, "Memristor_Sweep_K2400_GUI", [("Ladder", "211")])["errors"]
    assert runner.check_app(ms_lad, "Memristor_Sweep_K2400_GUI", [("Ladder", "-5")])["errors"]
    assert runner.check_app(ms_lad, "Memristor_Sweep_K2400_GUI", [("Ladder", "0")])["errors"]
    assert runner.check_app(ms_lad, "Memristor_Sweep_K2400_GUI", [("Ladder", "nan")])["errors"]
    assert runner.check_app(
        ms_lad, "Memristor_Sweep_K2400_GUI", [("Waveform", "ladder"), ("Ladder", "1, 2, 5")]
    )["errors"] == []

    _ns, rc340, _root = _build_mapped_gui("T_Control_L340_RangeControl_GUI")
    assert runner.check_app(rc340, "T_Control_L340_RangeControl_GUI", [("Zone Tmin", "-10")])["errors"]
    assert runner.check_app(rc340, "T_Control_L340_RangeControl_GUI", [("Zone Tmax", "9999")])["errors"]
    assert runner.check_app(rc340, "T_Control_L340_RangeControl_GUI", [("Htr User", "50")])["errors"]
    assert runner.check_app(rc340, "T_Control_L340_RangeControl_GUI", [("Htr Res", "99999")])["errors"]


def _snapshot_all_field_states(app, stem):
    spec = runner.MAPPED_MODULES[stem]
    return {
        f["name"]: (runner.read_field_value(app, f), runner.field_is_disabled(app, f))
        for f in spec["fields"]
    }


def test_atomic_rollback_restores_all_values_and_disabled_states():
    # 1. Memristor_Endurance_K2400_GUI: Mode=pulse greys V Set; rollback must restore all 11+ widget states
    ns_me, me_app, root_me = _build_mapped_gui("Memristor_Endurance_K2400_GUI")
    try:
        before = _snapshot_all_field_states(me_app, "Memristor_Endurance_K2400_GUI")
        rep = runner.apply_request(
            me_app,
            "Memristor_Endurance_K2400_GUI",
            [("Mode", "pulse"), ("V Set (V)", "2")],
            start=False,
            echo=False,
            module_ns=ns_me,
        )
        assert rep["outcome"] == "rejected" and rep["sets"] == []
        assert _snapshot_all_field_states(me_app, "Memristor_Endurance_K2400_GUI") == before
    finally:
        root_me.destroy()

    # 2. Function_Gen_AFG3022B_GUI: Ch1 Waveform=Noise greys Ch1 Frequency; rollback restores frequency & phase states
    ns_afg, afg_app, root_afg = _build_mapped_gui("Function_Gen_AFG3022B_GUI")
    try:
        before = _snapshot_all_field_states(afg_app, "Function_Gen_AFG3022B_GUI")
        rep = runner.apply_request(
            afg_app,
            "Function_Gen_AFG3022B_GUI",
            [("Ch1 Waveform", "Noise"), ("Ch1 Frequency", "500")],
            start=False,
            echo=False,
            module_ns=ns_afg,
        )
        assert rep["outcome"] == "rejected" and rep["sets"] == []
        assert _snapshot_all_field_states(afg_app, "Function_Gen_AFG3022B_GUI") == before
    finally:
        root_afg.destroy()

    # 3. Memristor_Sweep_K2400_GUI: Waveform=unipolar - greys Vmax Plus; rollback restores + and - states
    ns_ms, ms_app, root_ms = _build_mapped_gui("Memristor_Sweep_K2400_GUI")
    try:
        before = _snapshot_all_field_states(ms_app, "Memristor_Sweep_K2400_GUI")
        rep = runner.apply_request(
            ms_app,
            "Memristor_Sweep_K2400_GUI",
            [("Waveform", "unipolar -"), ("Vmax Plus (V)", "5")],
            start=False,
            echo=False,
            module_ns=ns_ms,
        )
        assert rep["outcome"] == "rejected" and rep["sets"] == []
        assert _snapshot_all_field_states(ms_app, "Memristor_Sweep_K2400_GUI") == before
    finally:
        root_ms.destroy()

    # 4. PID Preset side-effect rollback: forced failure after PID Preset must restore P/I/D entries too
    ns_pid, pid_app, root_pid = _build_mapped_gui("T_Control_L340_DirectControl_GUI")
    try:
        before = _snapshot_all_field_states(pid_app, "T_Control_L340_DirectControl_GUI")
        orig_write = runner.write_field_value

        def _fail_on_setpoint(app, spec, val):
            if spec["name"] == "Setpoint (K)":
                raise runner.ApiError("Simulated failure after PID Preset")
            return orig_write(app, spec, val)

        with mock.patch.object(runner, "write_field_value", side_effect=_fail_on_setpoint):
            rep = runner.apply_request(
                pid_app,
                "T_Control_L340_DirectControl_GUI",
                [("PID Preset", "CCR below 20 K (P=5, I=4, D=0, range 3)"), ("Setpoint (K)", "50")],
                start=False,
                echo=False,
                module_ns=ns_pid,
            )
        assert rep["outcome"] == "rejected" and rep["sets"] == []
        assert _snapshot_all_field_states(pid_app, "T_Control_L340_DirectControl_GUI") == before
    finally:
        root_pid.destroy()

    # 5. Non-ApiError exception (e.g. TclError) mid-write must also roll back Sample Name cleanly
    ns_iv, iv_app, root_iv = _build_mapped_gui("IV_K2400_GUI")
    try:
        before = _snapshot_all_field_states(iv_app, "IV_K2400_GUI")
        orig_write = runner.write_field_value

        def _boom_on_loops(app, spec, val):
            if spec["name"] == "Num Loops":
                raise ns_iv["tk"].TclError("Simulated Tk error")
            return orig_write(app, spec, val)

        with mock.patch.object(runner, "write_field_value", side_effect=_boom_on_loops):
            rep = runner.apply_request(
                iv_app,
                "IV_K2400_GUI",
                [("Sample Name", "ShouldNotStick"), ("Num Loops", "2")],
                start=False,
                echo=False,
                module_ns=ns_iv,
            )
        assert rep["outcome"] == "rejected" and rep["sets"] == []
        assert any("TclError" in e for e in rep["errors"])
        assert _snapshot_all_field_states(iv_app, "IV_K2400_GUI") == before
    finally:
        root_iv.destroy()


if __name__ == "__main__":
    sup.run_module_tests(dict(globals()))
