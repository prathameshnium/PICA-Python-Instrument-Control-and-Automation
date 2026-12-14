"""Tests for the launcher v2 "System Under Use" selector (issue #53, G).

The pure-Python half: SYSTEM_PROFILES / MFP_CONTROLLERS, the protocol tags,
filter_quick_catalog, the needed-instrument chips and the saved choice. No
Tk window is created here; the live dropdown scenarios are in
tests/launcher_v2_tk_scenarios.py.

Runnable as plain Python as well as under pytest.
"""

import importlib.util
import json
import os
import sys
import tempfile

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

V2_PATH = os.path.join(REPO_ROOT, "pica", "main_v2.py")


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


launcher = _load("pica_main_v2_system_selector", V2_PATH)
SCRIPT_PATHS = launcher.PICALauncherV2.SCRIPT_PATHS

PPMS_KEYS = {
    "PPMS Sync Freq. Scan", "PPMS Sync Freq. Scan (CC34)",
    "PPMS Dielectric Master", "PPMS Dielectric Master (CC34)",
    "LCR Field Step Freq. Scan (PPMS, manual H)",
    "LCR Time Scan (Continuous)",
}


# ------------------------------------------------------------- helpers

def _keys(view):
    return {p["key"] for c in view for m in c["modules"] for p in m["protocols"]}


def _view(system, ctrl="both"):
    return launcher.filter_quick_catalog(None, system, ctrl)


def _all_protocols(catalog=None):
    for cat in (catalog or launcher.QUICK_CATALOG):
        for module in cat["modules"]:
            for proto in module["protocols"]:
                yield cat, module, proto


def _families(view):
    return {p["family"] for c in view for m in c["modules"] for p in m["protocols"]}


def _category(view, name):
    return next(c for c in view if c["category"] == name)


def _module(view, cat, name):
    return next(m for m in _category(view, cat)["modules"] if m["name"] == name)


LCR = "LCR Meter (20 Hz – 2 MHz)"
BDS = "Broadband Dielectric Spectroscopy (3 µHz – 20 MHz)"
IMP = "Impedance Spectroscopy"


def _tmp_path(name="launcher_system.json"):
    return os.path.join(tempfile.mkdtemp(prefix="pica_sys_"), name)


# ------------------------------------------------- profiles and controllers

def test_system_profiles_are_all_ccr_ln2_mfp_in_order():
    ids = [p["id"] for p in launcher.SYSTEM_PROFILES]
    assert ids == ["all", "ccr", "ln2", "mfp"]
    labels = [p["label"] for p in launcher.SYSTEM_PROFILES]
    assert labels == ["All Systems", "CCR", "LN2 Probe", "MFP / PPMS"]
    for profile in launcher.SYSTEM_PROFILES:
        assert profile["title"] and profile["detail"]
    assert "4–350 K" in launcher.SYSTEM_PROFILES[1]["title"]
    assert "77–350 K" in launcher.SYSTEM_PROFILES[2]["title"]
    assert launcher.SYSTEM_IDS == ("ccr", "ln2", "mfp")


def test_mfp_controllers_are_both_ls350_cc34():
    ids = [c["id"] for c in launcher.MFP_CONTROLLERS]
    assert ids == ["both", "ls350", "cc34"]
    labels = [c["label"] for c in launcher.MFP_CONTROLLERS]
    assert labels == ["LS350 & CC34", "Lakeshore 350", "Cryocon 34"]
    by_id = {c["id"]: c["controllers"] for c in launcher.MFP_CONTROLLERS}
    assert by_id == {"both": ("ls350", "cc34"), "ls350": ("ls350",),
                     "cc34": ("cc34",)}
    for ctrls in by_id.values():
        assert set(ctrls) <= set(launcher.CONTROLLER_IDS)


def test_every_controller_id_names_a_temperature_chip():
    assert set(launcher.CONTROLLER_CHIPS.values()) == set(launcher.TEMPERATURE_CHIPS)


def test_the_config_file_sits_next_to_the_launcher_and_is_git_ignored():
    assert launcher.SYSTEM_CONFIG_FILE == os.path.join(
        os.path.dirname(os.path.abspath(V2_PATH)), "launcher_system.json")
    with open(os.path.join(REPO_ROOT, ".gitignore"), encoding="utf-8") as fh:
        assert "pica/launcher_system.json" in fh.read().splitlines()


# --------------------------------------------------- catalogue consistency

def test_every_quick_protocol_resolves_to_a_real_script():
    for _cat, module, proto in _all_protocols():
        assert proto["key"] in SCRIPT_PATHS, proto["key"]
        assert os.path.exists(SCRIPT_PATHS[proto["key"]]), proto["key"]


def test_every_systems_and_controllers_tag_is_valid():
    for _cat, _module_, proto in _all_protocols():
        if "systems" in proto:
            assert isinstance(proto["systems"], tuple) and proto["systems"]
            assert set(proto["systems"]) <= set(launcher.SYSTEM_IDS), proto
        if "controllers" in proto:
            assert isinstance(proto["controllers"], tuple) and proto["controllers"]
            assert set(proto["controllers"]) <= set(launcher.CONTROLLER_IDS), proto
        assert set(launcher.protocol_systems(proto)) <= set(launcher.SYSTEM_IDS)
        assert set(launcher.protocol_controllers(proto)) <= set(launcher.CONTROLLER_IDS)


def test_protocol_labels_are_unique_within_each_module():
    for cat in launcher.QUICK_CATALOG:
        for module in cat["modules"]:
            labels = [p["label"] for p in module["protocols"]]
            assert len(labels) == len(set(labels)), module["name"]


def test_every_thermometer_a_protocol_reads_is_in_its_module_instruments():
    for _cat, module, proto in _all_protocols():
        for ctrl in launcher.protocol_controllers(proto):
            assert launcher.CONTROLLER_CHIPS[ctrl] in module["instruments"], \
                (module["name"], proto["key"])


def test_quick_select_now_carries_the_l340_and_cc34_twins():
    keys = _keys(launcher.QUICK_CATALOG)
    for prefix in ("Delta Mode", "K2400", "K2400_2182", "K6517B",
                   "SR830 AC", "K197A AC"):
        assert f"{prefix} R-T (L340)" in keys
        assert f"{prefix} R-T (T_Sensing, L340)" in keys
        assert f"{prefix} R-T (T_Sensing, CC34)" in keys
    for key in ("Alpha-AN Temp. Scan (T_Control, L340)",
                "Alpha-AN Temp. Scan (T_Sensing, L340)",
                "Alpha-AN Temp. Step Freq. Scan (T_Control, L340)",
                "LCR Temp. Scan (T_Control, L340)",
                "LCR Temp. Scan (T_Sensing, L340)",
                "LCR Temp. Step Freq. Scan (T_Control, L340)",
                "Pyroelectric Current (L340)"):
        assert key in keys, key


def test_every_l340_protocol_is_ccr_only_and_every_cc34_one_mfp_only():
    for _cat, _module_, proto in _all_protocols():
        ctrls = launcher.protocol_controllers(proto)
        if ctrls == ("ls340",):
            assert launcher.protocol_systems(proto) == ("ccr",), proto["key"]
        if ctrls == ("cc34",):
            assert launcher.protocol_systems(proto) == ("mfp",), proto["key"]


def test_the_planned_hf_module_and_memristor_exclusion_are_untouched():
    imp = _category(launcher.QUICK_CATALOG, IMP)
    names = [m["name"] for m in imp["modules"]]
    assert names == [BDS, "High-Frequency Impedance (1 MHz – 3 GHz)", LCR]
    assert imp["modules"][1]["protocols"] == []
    memristor = {"K2400 Memristor Sweep", "K2400 Memristor Retention",
                 "K2400 Memristor Endurance"}
    assert not (memristor & _keys(launcher.QUICK_CATALOG))


# ------------------------------------------------------- tag derivation

def test_protocol_systems_defaults_follow_the_family():
    ps = launcher.protocol_systems
    assert ps({"key": "x", "family": None}) == ("ccr", "ln2", "mfp")
    assert ps({"key": "x", "family": "sensing"}) == ("ccr", "ln2", "mfp")
    assert ps({"key": "x", "family": "control"}) == ("ccr", "ln2")
    assert ps({"key": "x", "family": "master"}) == ("mfp",)
    assert ps({"key": "x", "family": None, "systems": ("ccr",)}) == ("ccr",)


def test_protocol_controllers_come_from_the_key_or_the_tag():
    pc = launcher.protocol_controllers
    assert pc({"key": "K2400 I-V", "family": None}) == ()
    assert pc({"key": "K2400 R-T", "family": "control"}) == ("ls350",)
    assert pc({"key": "K2400 R-T (T_Sensing, L340)", "family": "sensing"}) == ("ls340",)
    assert pc({"key": "K2400 R-T (T_Sensing, CC34)", "family": "sensing"}) == ("cc34",)
    assert pc({"key": "x", "family": "sensing",
               "controllers": ("ls350", "cc34")}) == ("ls350", "cc34")


def test_protocol_matches_system_all_matches_everything():
    for _cat, _module_, proto in _all_protocols():
        assert launcher.protocol_matches_system(proto, "all")
        assert launcher.protocol_matches_system(proto)          # defaults
        assert launcher.protocol_matches_system(proto, "all", "cc34")


def test_protocol_matches_system_examples():
    m = launcher.protocol_matches_system
    fixed = {"key": "LCR Frequency Scan", "family": None}
    l350_ctrl = {"key": "K2400 R-T", "family": "control"}
    l350_sens = {"key": "K2400 R-T (T_Sensing)", "family": "sensing"}
    cc34_sens = {"key": "K2400 R-T (T_Sensing, CC34)", "family": "sensing",
                 "systems": ("mfp",)}
    for system in ("ccr", "ln2", "mfp"):
        assert m(fixed, system)
    assert m(l350_ctrl, "ccr") and m(l350_ctrl, "ln2") and not m(l350_ctrl, "mfp")
    assert m(l350_sens, "mfp", "ls350") and not m(l350_sens, "mfp", "cc34")
    assert m(cc34_sens, "mfp", "cc34") and m(cc34_sens, "mfp", "both")
    assert not m(cc34_sens, "mfp", "ls350")
    assert not m(cc34_sens, "ccr") and not m(cc34_sens, "ln2")


# ------------------------------------------------------ filtering, per rig

def test_all_systems_is_the_full_quick_catalog():
    view = _view("all")
    assert [c["category"] for c in view] == \
        [c["category"] for c in launcher.QUICK_CATALOG]
    for fc, oc in zip(view, launcher.QUICK_CATALOG):
        assert [m["name"] for m in fc["modules"]] == \
            [m["name"] for m in oc["modules"]]
        for fm, om in zip(fc["modules"], oc["modules"]):
            assert fm["protocols"] == om["protocols"]


def test_filtering_never_changes_the_catalogue_itself():
    before = json.dumps(launcher.QUICK_CATALOG, sort_keys=True, default=str)
    for system in ("ccr", "ln2", "mfp"):
        for ctrl in ("both", "ls350", "cc34"):
            _view(system, ctrl)
    assert json.dumps(launcher.QUICK_CATALOG, sort_keys=True, default=str) == before


def test_fixed_t_frequency_scans_are_on_every_rig():
    for system, ctrl in (("all", "both"), ("ccr", "both"), ("ln2", "both"),
                         ("mfp", "both"), ("mfp", "ls350"), ("mfp", "cc34")):
        keys = _keys(_view(system, ctrl))
        for key in ("LCR Frequency Scan", "Alpha-AN Freq. Scan",
                    "LCR C-V Measurement", "K2400 I-V", "K2400 Direct Control",
                    "Alpha-AN Calibration", "SR830 AC Freq. Scan",
                    "K197A AC I-V", "K6517B Polling (Bias)",
                    "Delta Mode I-V Sweep"):
            assert key in keys, (system, ctrl, key)


def test_ccr_has_l350_and_l340_but_no_ppms_or_cc34():
    view = _view("ccr")
    keys = _keys(view)
    for key in ("K2400 R-T", "K2400 R-T (T_Sensing)", "K2400 R-T (L340)",
                "K2400 R-T (T_Sensing, L340)", "LCR Temp. Scan (T_Control)",
                "LCR Temp. Scan (T_Control, L340)",
                "Alpha-AN Temp. Scan (T_Sensing, L340)",
                "SR830 AC R-T (L340)", "K197A AC R-T (T_Sensing, L340)",
                "Pyroelectric Current", "Pyroelectric Current (L340)"):
        assert key in keys, key
    assert not (keys & PPMS_KEYS)
    assert not any("CC34" in k for k in keys)
    assert {"control", "sensing", None} <= _families(view)
    assert "master" not in _families(view)


def test_ln2_has_single_heater_l350_only():
    view = _view("ln2")
    keys = _keys(view)
    for key in ("K2400 R-T", "K2400 R-T (T_Sensing)",
                "LCR Temp. Scan (T_Control)", "LCR Temp. Scan (T_Sensing)",
                "LCR Temp. Step Freq. Scan (T_Control)",
                "Alpha-AN Temp. Scan (T_Control)", "Pyroelectric Current"):
        assert key in keys, key
    assert not (keys & PPMS_KEYS)
    assert not any("CC34" in k or "L340" in k for k in keys)
    for _c, _m, proto in _all_protocols(view):
        assert launcher.protocol_controllers(proto) in ((), ("ls350",)), proto["key"]


def test_mfp_has_passive_sensing_and_ppms_but_no_t_control_or_l340():
    for ctrl in ("both", "ls350", "cc34"):
        view = _view("mfp", ctrl)
        keys = _keys(view)
        assert "control" not in _families(view), ctrl
        assert not any("L340" in k for k in keys), ctrl
        assert "LCR Field Step Freq. Scan (PPMS, manual H)" in keys
        assert "LCR Time Scan (Continuous)" in keys
        assert "Pyroelectric Current" not in keys


def test_mfp_controller_choice_picks_the_thermometer():
    both = _keys(_view("mfp", "both"))
    ls350 = _keys(_view("mfp", "ls350"))
    cc34 = _keys(_view("mfp", "cc34"))
    for key in ("PPMS Sync Freq. Scan", "PPMS Dielectric Master",
                "LCR Temp. Scan (T_Sensing)", "K2400 R-T (T_Sensing)"):
        assert key in both and key in ls350 and key not in cc34, key
    for key in ("PPMS Sync Freq. Scan (CC34)", "PPMS Dielectric Master (CC34)",
                "LCR Temp. Scan (T_Sensing, CC34)",
                "Alpha-AN Temp. Scan (T_Sensing, CC34)",
                "Delta Mode R-T (T_Sensing, CC34)",
                "K2400_2182 R-T (T_Sensing, CC34)"):
        assert key in both and key in cc34 and key not in ls350, key
    assert both == ls350 | cc34


def test_every_rig_keeps_all_four_categories():
    names = [c["category"] for c in launcher.QUICK_CATALOG]
    for system in ("ccr", "ln2", "mfp"):
        for ctrl in ("both", "ls350", "cc34"):
            view = _view(system, ctrl)
            assert [c["category"] for c in view] == names, (system, ctrl)


def test_the_planned_hf_module_survives_every_filter():
    for system in ("all", "ccr", "ln2", "mfp"):
        imp = _category(_view(system), IMP)
        names = [m["name"] for m in imp["modules"]]
        assert "High-Frequency Impedance (1 MHz – 3 GHz)" in names
        assert names == [BDS, "High-Frequency Impedance (1 MHz – 3 GHz)", LCR]


def test_a_future_ccr_only_protocol_needs_only_its_systems_tag():
    """Sections E and F of issue #53 (dual-heater and dual-sensor scans)."""
    future = {"label": "Dual-heater T Scan (Lakeshore 350)",
              "key": "Future CCR Dual Heater", "family": "control",
              "systems": ("ccr",), "desc": "Synthetic."}
    catalog = [{
        "category": "Synthetic", "desc": "",
        "modules": [
            {"name": "CCR only", "desc": "", "instruments": ["Lakeshore 350"],
             "protocols": [future]},
            {"name": "Everywhere", "desc": "", "instruments": [],
             "protocols": [{"label": "IV", "key": "K2400 I-V",
                            "family": None, "desc": ""}]},
        ],
    }]
    for system, shown in (("all", True), ("ccr", True), ("ln2", False),
                          ("mfp", False)):
        for ctrl in ("both", "ls350", "cc34"):
            assert launcher.protocol_matches_system(future, system, ctrl) is shown
            view = launcher.filter_quick_catalog(catalog, system, ctrl)
            names = [m["name"] for m in view[0]["modules"]]
            # A module emptied by the filter is dropped, not left empty.
            assert ("CCR only" in names) is shown
            assert "Everywhere" in names


def test_a_category_emptied_by_the_filter_is_dropped():
    catalog = [{"category": "Only CCR", "desc": "", "modules": [
        {"name": "M", "desc": "", "instruments": [], "protocols": [
            {"label": "p", "key": "k", "family": "control",
             "systems": ("ccr",), "desc": ""}]}]}]
    assert launcher.filter_quick_catalog(catalog, "ln2") == []
    assert len(launcher.filter_quick_catalog(catalog, "ccr")) == 1


# ------------------------------------------------- needed-instrument chips

def test_ln2_lcr_module_needs_the_e4980a_and_the_lakeshore_350_only():
    view = _view("ln2")
    cat = _category(view, IMP)
    module = _module(view, IMP, LCR)
    assert launcher._quick_instruments(cat, module) == {
        "Keysight E4980A", "Lakeshore 350"}


def test_ccr_lcr_module_needs_both_lakeshores_and_no_cryocon():
    view = _view("ccr")
    module = _module(view, IMP, LCR)
    chips = launcher._quick_instruments(_category(view, IMP), module)
    assert chips == {"Keysight E4980A", "Lakeshore 350", "Lakeshore 340"}


def test_mfp_lcr_module_chips_follow_the_controller():
    for ctrl, thermo in (("both", {"Lakeshore 350", "Cryocon 34"}),
                         ("ls350", {"Lakeshore 350"}),
                         ("cc34", {"Cryocon 34"})):
        view = _view("mfp", ctrl)
        module = _module(view, IMP, LCR)
        chips = launcher._quick_instruments(_category(view, IMP), module,
                                            None, ctrl)
        assert chips == {"Keysight E4980A"} | thermo, ctrl


def test_field_step_scan_lights_the_active_mfp_thermometer():
    view = _view("mfp", "both")
    module = _module(view, IMP, LCR)
    proto = next(p for p in module["protocols"]
                 if p["key"] == "LCR Field Step Freq. Scan (PPMS, manual H)")
    pi = launcher._protocol_instruments
    assert set(pi(module, proto, "both")) == {
        "Keysight E4980A", "Lakeshore 350", "Cryocon 34"}
    assert set(pi(module, proto, "ls350")) == {"Keysight E4980A", "Lakeshore 350"}
    assert set(pi(module, proto, "cc34")) == {"Keysight E4980A", "Cryocon 34"}
    assert set(pi(module, proto)) == set(pi(module, proto, "both"))


def test_protocol_chips_name_exactly_one_thermometer_when_the_key_does():
    for _cat, module, proto in _all_protocols():
        chips = set(launcher._protocol_instruments(module, proto))
        thermo = chips & set(launcher.TEMPERATURE_CHIPS)
        ctrls = launcher.protocol_controllers(proto)
        assert thermo == {launcher.CONTROLLER_CHIPS[c] for c in ctrls}, proto["key"]


def test_a_planned_module_keeps_its_own_instruments():
    view = _view("ln2")
    hf = _module(view, IMP, "High-Frequency Impedance (1 MHz – 3 GHz)")
    assert launcher._quick_instruments(_category(view, IMP), hf) == {"Keysight E4991B"}


def test_the_summary_line_names_the_rig_and_the_count():
    s = launcher._system_summary("ccr", "both", 56)
    assert s.startswith("CCR (Closed-Cycle Refrigerator, 4–350 K)")
    assert "Lake Shore 350 & 340" in s and s.endswith("56 protocols available")
    assert "Cryo-con 34" in launcher._system_summary("mfp", "cc34", 3)
    assert "Lake Shore 350 & Cryo-con 34" in launcher._system_summary("mfp", "both", 3)
    assert launcher._system_summary("ln2", "both", 1).endswith("1 protocol available")


# ------------------------------------------------------- saved selection

def test_load_defaults_when_the_file_is_missing():
    path = _tmp_path()
    assert launcher.load_system_selection(path) == {
        "system": "all", "mfp_controller": "both"}


def test_save_and_load_round_trip():
    path = _tmp_path()
    for system in ("all", "ccr", "ln2", "mfp"):
        for ctrl in ("both", "ls350", "cc34"):
            assert launcher.save_system_selection(system, ctrl, path) is True
            assert launcher.load_system_selection(path) == {
                "system": system, "mfp_controller": ctrl}
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    assert "_comment" in data and data["system"] == "mfp"


def test_save_defaults_the_mfp_controller_to_both():
    path = _tmp_path()
    assert launcher.save_system_selection("ccr", path=path)
    assert launcher.load_system_selection(path)["mfp_controller"] == "both"


def test_load_survives_corrupt_json():
    path = _tmp_path()
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("{not json")
    assert launcher.load_system_selection(path) == launcher.DEFAULT_SYSTEM_SELECTION
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("[1, 2, 3]")
    assert launcher.load_system_selection(path) == launcher.DEFAULT_SYSTEM_SELECTION


def test_load_falls_back_field_by_field_on_invalid_values():
    path = _tmp_path()
    for payload, expected in (
            ({"system": "cryostat", "mfp_controller": "cc34"},
             {"system": "all", "mfp_controller": "cc34"}),
            ({"system": "ln2", "mfp_controller": "ls340"},
             {"system": "ln2", "mfp_controller": "both"}),
            ({"system": 3, "mfp_controller": None},
             {"system": "all", "mfp_controller": "both"}),
            ({}, {"system": "all", "mfp_controller": "both"})):
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)
        assert launcher.load_system_selection(path) == expected, payload


def test_save_refuses_unknown_ids_without_writing():
    path = _tmp_path()
    assert launcher.save_system_selection("cryostat", "both", path) is False
    assert launcher.save_system_selection("ccr", "ls340", path) is False
    assert not os.path.exists(path)


def test_save_to_an_unwritable_path_returns_false():
    folder = tempfile.mkdtemp(prefix="pica_sys_")
    # A directory where the file should be: open() fails on every platform.
    assert launcher.save_system_selection("ccr", "both", folder) is False
    missing = os.path.join(folder, "no", "such", "dir", "launcher_system.json")
    assert launcher.save_system_selection("ccr", "both", missing) is False


def test_load_and_save_use_the_module_path_at_call_time():
    path = _tmp_path()
    saved = launcher.SYSTEM_CONFIG_FILE
    launcher.SYSTEM_CONFIG_FILE = path
    try:
        assert launcher.save_system_selection("ln2", "cc34")
        assert os.path.exists(path)
        assert launcher.load_system_selection() == {
            "system": "ln2", "mfp_controller": "cc34"}
    finally:
        launcher.SYSTEM_CONFIG_FILE = saved


def test_init_reads_the_choice_but_never_writes_it():
    """The file is written from _select_system / _select_mfp_controller only."""
    import inspect
    init = inspect.getsource(launcher.PICALauncherV2.__init__)
    assert "load_system_selection()" in init
    assert "save_system_selection" not in init
    build = inspect.getsource(launcher.PICALauncherV2._build_quick)
    build += inspect.getsource(launcher.PICALauncherV2._build_system_bar)
    assert "save_system_selection" not in build


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS {name}")
            except Exception as exc:          # pragma: no cover
                failures += 1
                print(f"FAIL {name}: {exc!r}")
    sys.exit(1 if failures else 0)
