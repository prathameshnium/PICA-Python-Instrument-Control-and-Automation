"""Tests for the launcher v2 "System Under Use" + controller selector (#53, G).

Pure-Python coverage: SYSTEM_PROFILES (CCR default, MFP / PPMS, LN2 Probe,
All Systems), per-system controller defaults and choices (CCR: LS350 & 340,
MFP: CC34 default with all 3 options, LN2: LS340 default with all 3 options,
All Systems: empty default), filter_quick_catalog, needed-instrument chips,
and saved selection. Live Tk scenarios live in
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
    "PPMS Sync Freq. Scan", "PPMS Sync Freq. Scan (L340)",
    "PPMS Sync Freq. Scan (CC34)",
    "PPMS Dielectric Master", "PPMS Dielectric Master (L340)",
    "PPMS Dielectric Master (CC34)",
    "LCR Field Step Freq. Scan (PPMS, manual H)",
    "LCR Time Scan (Continuous)",
}


# ------------------------------------------------------------- helpers

def _keys(view):
    return {p["key"] for c in view for m in c["modules"] for p in m["protocols"]}


def _view(system, controller=None):
    return launcher.filter_quick_catalog(None, system, controller)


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


# ------------------------------------------------- profiles and defaults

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
    assert launcher.SYSTEM_IDS == ("ccr", "mfp", "ln2")
    assert launcher.DEFAULT_SYSTEM_SELECTION == {
        "system": "ccr", "controller": "ls350_340"}


def test_per_system_controller_defaults_and_options():
    assert launcher.default_controller_for("ccr") == "ls350_340"
    assert launcher.default_controller_for("mfp") == "cc34"
    assert launcher.default_controller_for("ln2") == "ls340"
    assert launcher.default_controller_for("all") == ""

    assert [c["id"] for c in launcher.controller_choices_for("ccr")] == [
        "ls350_340", "ls350", "ls340"]
    assert [c["id"] for c in launcher.controller_choices_for("mfp")] == [
        "cc34", "ls350", "ls340", ""]
    assert [c["id"] for c in launcher.controller_choices_for("ln2")] == [
        "ls340", "ls350", "cc34", ""]
    assert [c["id"] for c in launcher.controller_choices_for("all")] == [
        "", "ls350", "ls340", "cc34"]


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


def test_quick_select_carries_l340_cc34_and_ppms_l340_variants():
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
                "PPMS Sync Freq. Scan (L340)",
                "PPMS Dielectric Master (L340)",
                "Pyroelectric Current (L340)"):
        assert key in keys, key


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


def test_all_systems_empty_default_matches_everything():
    for _cat, _module_, proto in _all_protocols():
        assert launcher.protocol_matches_system(proto, "all")
        assert launcher.protocol_matches_system(proto, "all", "")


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
    for profile in launcher.SYSTEM_PROFILES:
        for cid in profile["controller_choices"]:
            _view(profile["id"], cid)
    assert json.dumps(launcher.QUICK_CATALOG, sort_keys=True, default=str) == before


def test_fixed_t_frequency_scans_are_on_every_rig_and_controller():
    for profile in launcher.SYSTEM_PROFILES:
        for cid in profile["controller_choices"]:
            keys = _keys(_view(profile["id"], cid))
            for key in ("LCR Frequency Scan", "Alpha-AN Freq. Scan",
                        "LCR C-V Measurement", "K2400 I-V",
                        "K2400 Direct Control", "Alpha-AN Calibration",
                        "SR830 AC Freq. Scan", "K197A AC I-V",
                        "K6517B Polling (Bias)", "K6221 + 2182A DC Sweep I-V"):
                assert key in keys, (profile["id"], cid, key)


def test_ccr_defaults_to_ls350_and_ls340_both_and_excludes_ppms_and_cc34():
    view = _view("ccr")
    keys = _keys(view)
    for key in ("K2400 R-T", "K2400 R-T (T_Sensing)", "K2400 R-T (L340)",
                "K2400 R-T (T_Sensing, L340)", "LCR Temp. Scan (T_Control)",
                "LCR Temp. Scan (T_Control, L340)",
                "Alpha-AN Temp. Scan (T_Sensing, L340)",
                "Pyroelectric Current", "Pyroelectric Current (L340)"):
        assert key in keys, key
    assert not (keys & PPMS_KEYS)
    assert not any("CC34" in k for k in keys)
    # Narrowing CCR to LS350 or LS340 keeps only that controller.
    assert not any("L340" in k for k in _keys(_view("ccr", "ls350")))
    assert "K2400 R-T (L340)" in _keys(_view("ccr", "ls340"))
    assert "K2400 R-T" not in _keys(_view("ccr", "ls340"))


def test_ccr_places_ccr_protocols_right_below_fixed_t_iv():
    view = _view("ccr")
    delta_labels = [
        p["label"] for p in _module(
            view, "DC Resistance", "Delta Mode (10 nΩ – 100 MΩ)")["protocols"]]
    # I-V first, then CCR Passive, then CCR Heating, then the rest
    assert delta_labels[:3] == [
        "K6221 + 2182A DC Sweep I-V",
        "R vs. T (CCR Passive, Lakeshore 350 + 340)",
        "R vs. T (CCR Heating, Lakeshore 350 + 340)",
    ], delta_labels
    assert delta_labels[3:] == [
        "R vs. T (T Sensing, Lakeshore 350)",
        "R vs. T (T Control, Lakeshore 350)",
        "R vs. T (T Sensing, Lakeshore 340)",
        "R vs. T (T Control, Lakeshore 340)",
        "R vs. Time (fixed current)",
    ], delta_labels

    normal_labels = [
        p["label"] for p in _module(
            view, "DC Resistance",
            "Ultra-Low Resistance (~1 µΩ – 100 MΩ)")["protocols"]]
    assert normal_labels[:3] == [
        "I-V Sweep",
        "R vs. T (CCR Passive, Lakeshore 350 + 340)",
        "R vs. T (CCR Heating, Lakeshore 350 + 340)",
    ], normal_labels
    assert normal_labels[3:] == [
        "R vs. T (T Sensing, Lakeshore 350)",
        "R vs. T (T Control, Lakeshore 350)",
        "R vs. T (T Sensing, Lakeshore 340)",
        "R vs. T (T Control, Lakeshore 340)",
        "R vs. Time (fixed current)",
    ], normal_labels

    # Dielectric: Frequency Scan first, then CCR Passive, then CCR Heating, then rest
    lcr_labels = [
        p["label"] for p in _module(view, IMP, LCR)["protocols"]]
    assert lcr_labels[:3] == [
        "Dielectric Frequency Scan",
        "Dielectric Temp. Scan (CCR Passive, Lakeshore 350 + 340)",
        "Dielectric Temp. Scan (CCR Heating, Lakeshore 350 + 340)",
    ], lcr_labels
    bds_labels = [
        p["label"] for p in _module(view, IMP, BDS)["protocols"]]
    assert bds_labels[:4] == [
        "Frequency Scan (fixed T)",
        "Frequency Scan (fixed T, 32-bit GPIB)",
        "Dielectric Temp. Scan (CCR Passive, Lakeshore 350 + 340)",
        "Dielectric Temp. Scan (CCR Heating, Lakeshore 350 + 340)",
    ], bds_labels


def test_mfp_defaults_to_cc34_and_supports_all_three_controllers():
    # Default: Cryo-con 34
    cc34 = _keys(_view("mfp"))
    assert "PPMS Sync Freq. Scan (CC34)" in cc34
    assert "PPMS Dielectric Master (CC34)" in cc34
    assert "LCR Temp. Scan (T_Sensing, CC34)" in cc34
    assert "LCR Field Step Freq. Scan (PPMS, manual H)" in cc34
    assert "LCR Time Scan (Continuous)" in cc34
    assert "PPMS Sync Freq. Scan" not in cc34
    assert "PPMS Sync Freq. Scan (L340)" not in cc34
    assert "control" not in _families(_view("mfp"))

    # LS350 on MFP
    ls350 = _keys(_view("mfp", "ls350"))
    assert "PPMS Sync Freq. Scan" in ls350
    assert "PPMS Dielectric Master" in ls350
    assert "K2400 R-T (T_Sensing)" in ls350
    assert not any("CC34" in k or "L340" in k for k in ls350)

    # LS340 on MFP
    ls340 = _keys(_view("mfp", "ls340"))
    assert "PPMS Sync Freq. Scan (L340)" in ls340
    assert "PPMS Dielectric Master (L340)" in ls340
    assert "K2400 R-T (T_Sensing, L340)" in ls340
    assert "LCR Time Scan (Continuous)" in ls340
    assert not any("CC34" in k for k in ls340)
    assert "control" not in _families(_view("mfp", "ls340"))

    # All Controllers on MFP
    all_mfp = _keys(_view("mfp", ""))
    assert {"PPMS Sync Freq. Scan", "PPMS Sync Freq. Scan (L340)",
            "PPMS Sync Freq. Scan (CC34)"} <= all_mfp
    assert "control" not in _families(_view("mfp", ""))


def test_ln2_defaults_to_l340_and_supports_all_three_controllers():
    # Default: Lake Shore 340
    ls340 = _keys(_view("ln2"))
    assert "K2400 R-T (L340)" in ls340
    assert "K2400 R-T (T_Sensing, L340)" in ls340
    assert "LCR Temp. Scan (T_Control, L340)" in ls340
    assert "Pyroelectric Current (L340)" in ls340
    assert "K2400 R-T" not in ls340
    assert not (ls340 & PPMS_KEYS)
    assert not any("CC34" in k for k in ls340)

    # LS350 on LN2
    ls350 = _keys(_view("ln2", "ls350"))
    assert "K2400 R-T" in ls350
    assert "LCR Temp. Scan (T_Control)" in ls350
    assert not any("L340" in k or "CC34" in k for k in ls350)
    assert not (ls350 & PPMS_KEYS)

    # CC34 on LN2 (passive T-sensing + fixed-T, no PPMS, no T-Control)
    cc34 = _keys(_view("ln2", "cc34"))
    assert "LCR Temp. Scan (T_Sensing, CC34)" in cc34
    assert "K2400 R-T (T_Sensing, CC34)" in cc34
    assert not (cc34 & PPMS_KEYS)
    assert "control" not in _families(_view("ln2", "cc34"))

    # All Controllers on LN2
    all_ln2 = _keys(_view("ln2", ""))
    assert {"K2400 R-T", "K2400 R-T (L340)",
            "K2400 R-T (T_Sensing, CC34)"} <= all_ln2
    assert not (all_ln2 & PPMS_KEYS)


def test_every_rig_keeps_all_four_categories():
    names = [c["category"] for c in launcher.QUICK_CATALOG]
    for profile in launcher.SYSTEM_PROFILES:
        for cid in profile["controller_choices"]:
            view = _view(profile["id"], cid)
            assert [c["category"] for c in view] == names, (profile["id"], cid)


def test_the_planned_hf_module_survives_every_filter():
    for profile in launcher.SYSTEM_PROFILES:
        imp = _category(_view(profile["id"]), IMP)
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

def test_default_lcr_chips_match_each_rigs_default_controller():
    for system, ctrl, expected in (
        ("ccr", "ls350_340",
         {"Keysight E4980A", "Lakeshore 350", "Lakeshore 340"}),
        ("mfp", "cc34", {"Keysight E4980A", "Cryocon 34"}),
        ("ln2", "ls340", {"Keysight E4980A", "Lakeshore 340"}),
        ("all", "",
         {"Keysight E4980A", "Lakeshore 350", "Lakeshore 340", "Cryocon 34"}),
    ):
        view = _view(system, ctrl)
        module = _module(view, IMP, LCR)
        chips = launcher._quick_instruments(
            _category(view, IMP), module, None, ctrl)
        assert chips == expected, (system, ctrl)


def test_field_step_scan_chips_follow_active_controller():
    view = _view("mfp", "")
    module = _module(view, IMP, LCR)
    proto = next(p for p in module["protocols"]
                 if p["key"] == "LCR Field Step Freq. Scan (PPMS, manual H)")
    pi = launcher._protocol_instruments
    assert set(pi(module, proto, "")) == {
        "Keysight E4980A", "Lakeshore 350", "Cryocon 34"}
    assert set(pi(module, proto, "ls350")) == {"Keysight E4980A", "Lakeshore 350"}
    assert set(pi(module, proto, "cc34")) == {"Keysight E4980A", "Cryocon 34"}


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


def test_trigger_labels_and_summary():
    assert launcher._system_trigger_label("ccr") == "CCR — Closed-Cycle Refrigerator"
    assert launcher._system_trigger_label("mfp") == "Multifunctional Probe (MFP / PPMS)"
    assert launcher._system_trigger_label("ln2") == "LN2 Probe"
    assert launcher._system_trigger_label("all") == "All Systems"
    assert launcher._controller_trigger_label("") == "All Controllers"
    assert launcher._controller_trigger_label("ls350_340") == "Lake Shore 350 & 340"
    assert launcher._controller_trigger_label("cc34") == "Cryo-con 34"
    assert launcher._controller_trigger_label("ls340") == "Lake Shore 340"
    assert launcher._system_summary("ccr", 56).startswith(
        "CCR (Closed-Cycle Refrigerator, 4–350 K)")


# ------------------------------------------------------- saved selection

def test_load_defaults_to_ccr_ls350_340_when_missing():
    path = _tmp_path()
    assert launcher.load_system_selection(path) == {
        "system": "ccr", "controller": "ls350_340"}


def test_save_and_load_round_trip():
    path = _tmp_path()
    for profile in launcher.SYSTEM_PROFILES:
        sid = profile["id"]
        for cid in profile["controller_choices"]:
            assert launcher.save_system_selection(sid, cid, path) is True
            assert launcher.load_system_selection(path) == {
                "system": sid, "controller": cid}
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    assert "_comment" in data and data["system"] == "all"


def test_save_uses_system_default_when_controller_omitted():
    path = _tmp_path()
    for sid, expected in (("ccr", "ls350_340"), ("mfp", "cc34"),
                          ("ln2", "ls340"), ("all", "")):
        assert launcher.save_system_selection(sid, path=path) is True
        assert launcher.load_system_selection(path) == {
            "system": sid, "controller": expected}


def test_load_falls_back_cleanly_on_corrupt_or_disallowed_values():
    path = _tmp_path()
    for raw in ("{not json", "[1, 2, 3]"):
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(raw)
        assert launcher.load_system_selection(path) == launcher.DEFAULT_SYSTEM_SELECTION
    # Saved controller not allowed on CCR (cc34) -> CCR's default (ls350_340).
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"system": "ccr", "controller": "cc34"}, fh)
    assert launcher.load_system_selection(path) == {
        "system": "ccr", "controller": "ls350_340"}
    # Saved system without controller -> that system's default controller.
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"system": "mfp"}, fh)
    assert launcher.load_system_selection(path) == {
        "system": "mfp", "controller": "cc34"}
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"system": "all"}, fh)
    assert launcher.load_system_selection(path) == {
        "system": "all", "controller": ""}


def test_save_refuses_unknown_or_disallowed_ids_without_writing():
    path = _tmp_path()
    assert launcher.save_system_selection("cryostat", "ls350", path) is False
    assert launcher.save_system_selection("ccr", "cc34", path) is False
    assert launcher.save_system_selection("mfp", "ls350_340", path) is False
    assert not os.path.exists(path)


def test_save_to_an_unwritable_path_returns_false():
    folder = tempfile.mkdtemp(prefix="pica_sys_")
    assert launcher.save_system_selection("ln2", "ls340", folder) is False
    missing = os.path.join(folder, "no", "such", "dir", "launcher_system.json")
    assert launcher.save_system_selection("ln2", "ls340", missing) is False


def test_load_and_save_use_the_module_path_at_call_time():
    path = _tmp_path()
    saved = launcher.SYSTEM_CONFIG_FILE
    launcher.SYSTEM_CONFIG_FILE = path
    try:
        assert launcher.save_system_selection("ln2", "ls350")
        assert os.path.exists(path)
        assert launcher.load_system_selection() == {
            "system": "ln2", "controller": "ls350"}
    finally:
        launcher.SYSTEM_CONFIG_FILE = saved


def test_init_reads_the_choice_but_never_writes_it():
    """The file is written from _select_system / _select_controller only."""
    import inspect
    init = inspect.getsource(launcher.PICALauncherV2.__init__)
    assert "load_system_selection()" in init
    assert "save_system_selection" not in init
    build = inspect.getsource(launcher.PICALauncherV2._build_quick)
    build += inspect.getsource(launcher.PICALauncherV2._build_system_bar)
    assert "save_system_selection" not in build


# ------------------------------------------- selected-item style (#53 Q)

class _FakeWidget:
    """Records config() calls; stands in for a Tk widget, no window."""

    def __init__(self):
        self.cfg = {}

    def config(self, **kw):
        self.cfg.update(kw)


def _bare_launcher(parts_attr):
    app = object.__new__(launcher.PICALauncherV2)
    parts = (_FakeWidget(), _FakeWidget(), _FakeWidget())
    setattr(app, parts_attr, parts)
    return app, parts


def test_selected_style_is_accent_text_with_no_box():
    cls = launcher.PICALauncherV2
    style = cls.SELECTED_PICK_STYLE
    assert style["fg"] == cls.CLR_ACCENT
    assert style["bg"] == cls.CLR_PANEL           # same as the hero panel
    assert style["bg"] != cls.CLR_ACCENT_SOFT
    assert "bold" in cls.FONT_SUB_PICK and "bold" in cls.FONT_TITLE


def test_build_no_longer_paints_a_soft_pill_at_rest():
    import inspect
    build = inspect.getsource(launcher.PICALauncherV2._build_system_bar)
    assert "CLR_ACCENT_SOFT" not in build
    assert "SELECTED_PICK_STYLE" in build
    # Padding kept, so the layout does not jump.
    assert "padx=7, pady=1" in build and "padx=10, pady=3" in build


def test_controller_hover_out_returns_to_plain_accent_text():
    cls = launcher.PICALauncherV2
    app, (frame, lbl, chev) = _bare_launcher("_controller_trigger_parts")
    app._hover_controller_trigger(True)            # text-only hover, no box
    assert frame.cfg["bg"] == cls.CLR_PANEL
    assert lbl.cfg == {"bg": cls.CLR_PANEL, "fg": cls.CLR_HOVER}
    assert chev.cfg == {"bg": cls.CLR_PANEL, "fg": cls.CLR_HOVER}
    app._hover_controller_trigger(False)
    assert frame.cfg["bg"] == cls.CLR_PANEL
    assert lbl.cfg == {"bg": cls.CLR_PANEL, "fg": cls.CLR_ACCENT}
    assert chev.cfg == {"bg": cls.CLR_PANEL, "fg": cls.CLR_ACCENT}


def test_system_hover_out_returns_to_plain_accent_text():
    cls = launcher.PICALauncherV2
    app, (frame, lbl, chev) = _bare_launcher("_system_trigger_parts")
    app._hover_system_trigger(True)                # text-only hover, no box
    assert frame.cfg["bg"] == cls.CLR_PANEL
    assert lbl.cfg == {"bg": cls.CLR_PANEL, "fg": cls.CLR_HOVER}
    assert chev.cfg == {"bg": cls.CLR_PANEL, "fg": cls.CLR_HOVER}
    app._hover_system_trigger(False)
    assert frame.cfg["bg"] == cls.CLR_PANEL
    assert lbl.cfg == {"bg": cls.CLR_PANEL, "fg": cls.CLR_ACCENT}


def test_system_and_controller_keyboard_focus_is_text_only():
    cls = launcher.PICALauncherV2
    app, (frame, lbl, chev) = _bare_launcher("_system_trigger_parts")
    app._focus_system_trigger(True)
    assert frame.cfg["bg"] == cls.CLR_PANEL
    assert lbl.cfg == {"bg": cls.CLR_PANEL, "fg": cls.CLR_HOVER}
    # Mouse hover-out while keyboard focus remains keeps text highlighted
    app._hover_system_trigger(True)
    app._hover_system_trigger(False)
    assert lbl.cfg == {"bg": cls.CLR_PANEL, "fg": cls.CLR_HOVER}
    app._focus_system_trigger(False)
    assert lbl.cfg == {"bg": cls.CLR_PANEL, "fg": cls.CLR_ACCENT}

    app2, (cframe, clbl, cchev) = _bare_launcher("_controller_trigger_parts")
    app2._focus_controller_trigger(True)
    assert cframe.cfg["bg"] == cls.CLR_PANEL
    assert clbl.cfg == {"bg": cls.CLR_PANEL, "fg": cls.CLR_HOVER}
    assert cchev.cfg == {"bg": cls.CLR_PANEL, "fg": cls.CLR_HOVER}
    app2._focus_controller_trigger(False)
    assert clbl.cfg == {"bg": cls.CLR_PANEL, "fg": cls.CLR_ACCENT}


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
