"""Tests for the launcher v2 "System Under Use" selector (issue #53, G).

The pure-Python half: SYSTEM_PROFILES (CCR default, MFP / PPMS, LN2 Probe,
All Systems), the protocol tags, filter_quick_catalog, the needed-instrument
chips and the saved choice. No Tk window is created here; the live dropdown
scenarios are in tests/launcher_v2_tk_scenarios.py.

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


def _view(system):
    return launcher.filter_quick_catalog(None, system)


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


# ------------------------------------------------- profiles and menu

def test_system_profiles_are_ccr_mfp_ln2_all_in_order():
    ids = [p["id"] for p in launcher.SYSTEM_PROFILES]
    assert ids == ["ccr", "mfp", "ln2", "all"]
    labels = [p["label"] for p in launcher.SYSTEM_PROFILES]
    assert labels == [
        "CCR — Closed-Cycle Refrigerator",
        "Multifunctional Probe (MFP / PPMS)",
        "LN2 Probe",
        "All Systems",
    ]
    for profile in launcher.SYSTEM_PROFILES:
        assert profile["title"] and profile["detail"]
    assert "4–350 K" in launcher.SYSTEM_PROFILES[0]["title"]
    assert "77–350 K" in launcher.SYSTEM_PROFILES[2]["title"]
    assert launcher.SYSTEM_IDS == ("ccr", "mfp", "ln2")
    assert launcher.DEFAULT_SYSTEM_SELECTION == {"system": "ccr"}


def test_every_controller_id_names_a_temperature_chip():
    assert set(launcher.CONTROLLER_CHIPS.values()) == set(launcher.TEMPERATURE_CHIPS)


def test_the_config_file_sits_next_to_the_launcher_and_is_git_ignored():
    assert launcher.SYSTEM_CONFIG_FILE == os.path.join(
        os.path.dirname(os.path.abspath(V2_PATH)), "launcher_system.json")
    with open(os.path.join(REPO_ROOT, ".gitignore"), encoding="utf-8") as fh:
        assert "pica/launcher_system.json" in fh.read().splitlines()


def test_system_menu_choices_are_pure_systems_in_order():
    choices = launcher._system_menu_choices()
    assert [c["system"] for c in choices] == ["ccr", "mfp", "ln2", "all"]
    assert [c["label"] for c in choices] == [
        "CCR — Closed-Cycle Refrigerator",
        "Multifunctional Probe (MFP / PPMS)",
        "LN2 Probe",
        "All Systems",
    ]
    # No temperature controller sub-options in the system menu.
    for choice in choices:
        for token in ("LS350", "L340", "CC34", "Cryocon", "Lakeshore"):
            assert token not in choice["label"], choice


# --------------------------------------------------- catalogue consistency

def test_every_quick_protocol_resolves_to_a_real_script():
    for _cat, _module_, proto in _all_protocols():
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


def test_every_l340_protocol_is_ccr_and_ln2_and_every_cc34_one_mfp_only():
    for _cat, _module_, proto in _all_protocols():
        ctrls = launcher.protocol_controllers(proto)
        if ctrls == ("ls340",):
            assert set(launcher.protocol_systems(proto)) == {"ccr", "ln2"}, proto["key"]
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
    assert ps({"key": "x", "family": None}) == ("ccr", "mfp", "ln2")
    assert ps({"key": "x", "family": "sensing"}) == ("ccr", "mfp", "ln2")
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


def test_protocol_matches_system_examples():
    m = launcher.protocol_matches_system
    fixed = {"key": "LCR Frequency Scan", "family": None}
    l350_ctrl = {"key": "K2400 R-T", "family": "control"}
    l340_ctrl = {"key": "K2400 R-T (L340)", "family": "control",
                 "systems": ("ccr", "ln2")}
    cc34_sens = {"key": "K2400 R-T (T_Sensing, CC34)", "family": "sensing",
                 "systems": ("mfp",)}
    for system in ("ccr", "mfp", "ln2", "all"):
        assert m(fixed, system)
    assert m(l350_ctrl, "ccr") and m(l350_ctrl, "ln2") and not m(l350_ctrl, "mfp")
    assert m(l340_ctrl, "ccr") and m(l340_ctrl, "ln2") and not m(l340_ctrl, "mfp")
    assert m(cc34_sens, "mfp") and not m(cc34_sens, "ccr") and not m(cc34_sens, "ln2")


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
    for system in ("ccr", "mfp", "ln2", "all"):
        _view(system)
    assert json.dumps(launcher.QUICK_CATALOG, sort_keys=True, default=str) == before


def test_fixed_t_frequency_scans_are_on_every_rig():
    for system in ("ccr", "mfp", "ln2", "all"):
        keys = _keys(_view(system))
        for key in ("LCR Frequency Scan", "Alpha-AN Freq. Scan",
                    "LCR C-V Measurement", "K2400 I-V", "K2400 Direct Control",
                    "Alpha-AN Calibration", "SR830 AC Freq. Scan",
                    "K197A AC I-V", "K6517B Polling (Bias)",
                    "Delta Mode I-V Sweep"):
            assert key in keys, (system, key)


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


def test_ln2_is_l350_and_l340_compatible_with_no_ppms_or_cc34():
    view = _view("ln2")
    keys = _keys(view)
    for key in ("K2400 R-T", "K2400 R-T (T_Sensing)",
                "K2400 R-T (L340)", "K2400 R-T (T_Sensing, L340)",
                "LCR Temp. Scan (T_Control)", "LCR Temp. Scan (T_Sensing)",
                "LCR Temp. Scan (T_Control, L340)",
                "LCR Temp. Scan (T_Sensing, L340)",
                "LCR Temp. Step Freq. Scan (T_Control)",
                "LCR Temp. Step Freq. Scan (T_Control, L340)",
                "Alpha-AN Temp. Scan (T_Control)",
                "Alpha-AN Temp. Scan (T_Control, L340)",
                "Pyroelectric Current", "Pyroelectric Current (L340)"):
        assert key in keys, key
    assert not (keys & PPMS_KEYS)
    assert not any("CC34" in k for k in keys)
    for _c, _m, proto in _all_protocols(view):
        assert launcher.protocol_controllers(proto) in (
            (), ("ls350",), ("ls340",)), proto["key"]


def test_mfp_has_passive_sensing_and_ppms_for_ls350_and_cc34():
    view = _view("mfp")
    keys = _keys(view)
    assert "control" not in _families(view)
    assert not any("L340" in k for k in keys)
    for key in ("PPMS Sync Freq. Scan", "PPMS Sync Freq. Scan (CC34)",
                "PPMS Dielectric Master", "PPMS Dielectric Master (CC34)",
                "LCR Field Step Freq. Scan (PPMS, manual H)",
                "LCR Time Scan (Continuous)",
                "LCR Temp. Scan (T_Sensing)",
                "LCR Temp. Scan (T_Sensing, CC34)",
                "Alpha-AN Temp. Scan (T_Sensing, CC34)",
                "Delta Mode R-T (T_Sensing, CC34)",
                "K2400_2182 R-T (T_Sensing, CC34)",
                "K2400 R-T (T_Sensing)"):
        assert key in keys, key
    assert "Pyroelectric Current" not in keys


def test_every_rig_keeps_all_four_categories():
    names = [c["category"] for c in launcher.QUICK_CATALOG]
    for system in ("ccr", "mfp", "ln2", "all"):
        view = _view(system)
        assert [c["category"] for c in view] == names, system


def test_the_planned_hf_module_survives_every_filter():
    for system in ("ccr", "mfp", "ln2", "all"):
        imp = _category(_view(system), IMP)
        names = [m["name"] for m in imp["modules"]]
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
        assert launcher.protocol_matches_system(future, system) is shown
        view = launcher.filter_quick_catalog(catalog, system)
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

def test_ccr_and_ln2_lcr_module_need_both_lakeshores_and_no_cryocon():
    for system in ("ccr", "ln2"):
        view = _view(system)
        module = _module(view, IMP, LCR)
        chips = launcher._quick_instruments(_category(view, IMP), module)
        assert chips == {"Keysight E4980A", "Lakeshore 350", "Lakeshore 340"}, system


def test_mfp_lcr_module_needs_e4980a_lakeshore_350_and_cryocon_34():
    view = _view("mfp")
    module = _module(view, IMP, LCR)
    chips = launcher._quick_instruments(_category(view, IMP), module)
    assert chips == {"Keysight E4980A", "Lakeshore 350", "Cryocon 34"}


def test_field_step_scan_lists_both_supported_thermometers():
    view = _view("mfp")
    module = _module(view, IMP, LCR)
    proto = next(p for p in module["protocols"]
                 if p["key"] == "LCR Field Step Freq. Scan (PPMS, manual H)")
    assert set(launcher._protocol_instruments(module, proto)) == {
        "Keysight E4980A", "Lakeshore 350", "Cryocon 34"}


def test_protocol_chips_name_exact_thermometers():
    for _cat, module, proto in _all_protocols():
        chips = set(launcher._protocol_instruments(module, proto))
        thermo = chips & set(launcher.TEMPERATURE_CHIPS)
        ctrls = launcher.protocol_controllers(proto)
        assert thermo == {launcher.CONTROLLER_CHIPS[c] for c in ctrls}, proto["key"]


def test_a_planned_module_keeps_its_own_instruments():
    view = _view("ln2")
    hf = _module(view, IMP, "High-Frequency Impedance (1 MHz – 3 GHz)")
    assert launcher._quick_instruments(_category(view, IMP), hf) == {"Keysight E4991B"}


def test_hero_trigger_label_subtitle_and_summary():
    tl = launcher._system_trigger_label
    sub = launcher._system_subtitle
    sm = launcher._system_summary
    assert tl("ccr") == "CCR — Closed-Cycle Refrigerator"
    assert tl("mfp") == "Multifunctional Probe (MFP / PPMS)"
    assert tl("ln2") == "LN2 Probe"
    assert tl("all") == "All Systems"
    assert "4–350 K" in sub("ccr", 56) and "Lake Shore 350 & 340" in sub("ccr", 56)
    assert "77–350 K" in sub("ln2", 56) and "Lake Shore 350 & 340" in sub("ln2", 56)
    assert "Cryo-con 34" in sub("mfp", 40)
    assert sub("ln2", 1).endswith("1 protocol available")
    assert sm("ccr", 56).startswith("CCR (Closed-Cycle Refrigerator, 4–350 K)")


# ------------------------------------------------------- saved selection

def test_load_defaults_to_ccr_when_the_file_is_missing():
    path = _tmp_path()
    assert launcher.load_system_selection(path) == {"system": "ccr"}


def test_save_and_load_round_trip():
    path = _tmp_path()
    for system in ("ccr", "mfp", "ln2", "all"):
        assert launcher.save_system_selection(system, path) is True
        assert launcher.load_system_selection(path) == {"system": system}
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    assert "_comment" in data and data["system"] == "all"


def test_load_survives_corrupt_json_and_extra_fields():
    path = _tmp_path()
    for raw in ("{not json", "[1, 2, 3]"):
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(raw)
        assert launcher.load_system_selection(path) == launcher.DEFAULT_SYSTEM_SELECTION
    # Legacy files carrying an extra mfp_controller key still load cleanly.
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"system": "mfp", "mfp_controller": "cc34"}, fh)
    assert launcher.load_system_selection(path) == {"system": "mfp"}
    # Unknown system falls back to CCR default.
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"system": "cryostat"}, fh)
    assert launcher.load_system_selection(path) == {"system": "ccr"}


def test_save_refuses_unknown_ids_without_writing():
    path = _tmp_path()
    assert launcher.save_system_selection("cryostat", path) is False
    assert not os.path.exists(path)


def test_save_to_an_unwritable_path_returns_false():
    folder = tempfile.mkdtemp(prefix="pica_sys_")
    assert launcher.save_system_selection("ln2", folder) is False
    missing = os.path.join(folder, "no", "such", "dir", "launcher_system.json")
    assert launcher.save_system_selection("ln2", missing) is False


def test_load_and_save_use_the_module_path_at_call_time():
    path = _tmp_path()
    saved = launcher.SYSTEM_CONFIG_FILE
    launcher.SYSTEM_CONFIG_FILE = path
    try:
        assert launcher.save_system_selection("ln2")
        assert os.path.exists(path)
        assert launcher.load_system_selection() == {"system": "ln2"}
    finally:
        launcher.SYSTEM_CONFIG_FILE = saved


def test_init_reads_the_choice_but_never_writes_it():
    """The file is written from _select_system only."""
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
