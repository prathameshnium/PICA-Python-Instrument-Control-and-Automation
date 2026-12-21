"""Advanced Options module browser: one row per measurement, one button per
edition (pica/module_info.py measurement_rows and friends).

Tk-free: the grouping, the button text and the filter are plain functions.
Runs under pytest, or directly: python tests/test_launcher_v2_module_browser.py
"""
import importlib.util
import os
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from pica import module_info as mi  # noqa: E402


def _load_catalog():
    spec = importlib.util.spec_from_file_location(
        "pica_main_v2_browser", os.path.join(REPO_ROOT, "pica", "main_v2.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.CATALOG


CATALOG = _load_catalog()


def _cat(name):
    return next(c for c in CATALOG if c['category'].startswith(name))


def _row(cat, name):
    return next(r for r in mi.measurement_rows(cat) if r['name'] == name)


def test_every_program_is_one_button_and_none_is_lost():
    for cat in CATALOG:
        keys = [e['key'] for r in mi.measurement_rows(cat) for e in r['editions']]
        expected = [k for _l, k, _f in cat['modules']]
        expected += [k for _l, k in cat.get('settings', [])]
        assert sorted(keys) == sorted(expected), cat['category']


def test_the_five_r_vs_t_editions_fold_into_one_row():
    row = _row(_cat("Mid Resistance (100"), "R vs. T")
    groups = [(mode, [mi.edition_button_text(e) for e in eds])
              for mode, eds in mi.edition_groups(row['editions'])]
    # ... plus the two CCR editions (LS350 + LS340 together) under a CCR tag.
    assert groups == [('sensing', ["LS350", "LS340", "CC34"]),
                      ('control', ["LS350", "LS340"]),
                      ('ccr', ["Heating ↑", "Passive"])]


def test_the_controller_comes_from_the_instruments_not_the_label():
    # The label says nothing about a controller; the program opens none.
    row = _row(_cat("Impedance"), "Field Step Freq. Scan (PPMS, manual H)")
    (ed,) = row['editions']
    assert ed['mode'] == 'sensing' and ed['controller'] is None
    assert mi.edition_button_text(ed) == "Open"
    # "(T Control)" with no thermometer named is the Lakeshore 350 edition.
    ed = next(e for e in _row(_cat("Mid Resistance (100"), "R vs. T")['editions']
              if e['key'] == "K2400 R-T")
    assert ed['controller'] == 'L350'


def test_ccr_programs_join_their_measurement_under_a_ccr_tag():
    row = _row(_cat("Delta Mode"), "Delta Mode R vs. T")
    groups = [(mode, [mi.edition_button_text(e) for e in eds])
              for mode, eds in mi.edition_groups(row['editions'])]
    assert groups[-1] == ('ccr', ["Heating ↑", "Passive"])
    assert mi.MODE_TAGS['ccr'] == "CCR"
    # Non-Delta K6221 + K2182 CCR twins also fold under a CCR tag.
    nd_row = _row(_cat("Ultra-Low Resistance"), "R vs. T")
    nd_groups = [(mode, [mi.edition_button_text(e) for e in eds])
                 for mode, eds in mi.edition_groups(nd_row['editions'])]
    assert nd_groups[-1] == ('ccr', ["Heating ↑", "Passive"])
    temp = _cat("Temperature Utilities")
    assert "Lakeshore CCR Temp Control" in [
        e['key'] for e in _row(temp, "Temperature Ramp")['editions']]
    assert "Lakeshore CCR Temp Monitor" in [
        e['key'] for e in _row(temp, "Temperature Monitor")['editions']]
    names = [r['name'] for c in CATALOG for r in mi.measurement_rows(c)]
    assert not any("CCR" in n for n in names)          # no separate CCR rows


def test_every_two_controller_ccr_program_is_listed_as_ccr():
    for cat in CATALOG:
        for label, key, family in cat['modules']:
            if mi.edition_controller(key) == 'L350+L340':
                assert key in mi.CCR_EDITIONS, key


def test_ccr_grid_columns_keep_heating_and_passive_apart():
    cols = mi.grid_columns(mi.measurement_rows(_cat("Delta Mode")))
    assert ('ccr', 'L350+L340', 'heating') in cols
    assert ('ccr', 'L350+L340', 'passive') in cols


def test_programs_without_a_temperature_role_carry_no_tag():
    gen = _row(_cat("Signal Generation"), "Function Generator Direct Control")
    assert gen['editions'][0]['mode'] is None          # family is 'control'
    for row in mi.measurement_rows(_cat("Diagnostic Tools")):
        assert all(e['mode'] is None for e in row['editions'])


def test_the_gauge_setting_is_a_row_with_an_open_button():
    row = _row(_cat("Vacuum Gauge"), "Gauge Address Setup")
    (ed,) = row['editions']
    assert ed.get('setting') and mi.edition_button_text(ed) == "Open"


def test_grid_columns_only_for_editions_that_exist():
    cols = mi.grid_columns(mi.measurement_rows(_cat("Pyroelectric")))
    assert cols == [(None, None, None), ('control', 'L350', None),
                    ('control', 'L340', None)]


def test_the_filter_matches_words_controllers_and_roles():
    cat = _cat("Impedance")
    eds = [e for r in mi.measurement_rows(cat) for e in r['editions']]

    def keys(**kw):
        return {e['key'] for e in eds if mi.edition_passes(cat, e, **kw)}

    hits = keys(words=["dielectric"], controllers=("CC34",))
    assert {"LCR Temp. Scan (T_Sensing, CC34)", "PPMS Dielectric Master (CC34)"} <= hits
    assert all("CC34" in k for k in hits)
    assert keys(modes=("master",)) == {
        "PPMS Dielectric Master", "PPMS Dielectric Master (L340)",
        "PPMS Dielectric Master (CC34)"}
    assert "LCR C-V Measurement" in keys(no_controller=True)
    assert "LCR C-V Measurement" not in keys(controllers=("L350",))
    assert len(keys()) == len(eds)                      # no filter: all pass


def test_a_pair_edition_passes_for_either_controller():
    cat = _cat("Delta Mode")
    ed = next(e for e in _row(cat, "Delta Mode R vs. T")['editions']
              if e['key'] == "Delta Mode R-T (CCR)")
    assert mi.edition_passes(cat, ed, controllers=("L340",))
    assert mi.edition_passes(cat, ed, controllers=("L350",))
    assert not mi.edition_passes(cat, ed, controllers=("CC34",))


def test_hide_experimental_rules_out_the_whole_suite():
    cat = _cat("Lock-in")
    ed = mi.measurement_rows(cat)[0]['editions'][0]
    assert not mi.edition_passes(cat, ed, hide_experimental=True)
    assert mi.edition_passes(_cat("Delta Mode"),
                             mi.measurement_rows(_cat("Delta Mode"))[0]['editions'][0],
                             hide_experimental=True)


def test_the_filter_knows_the_lab_spellings():
    cat = _cat("Mid Resistance (100")
    ed = next(e for e in _row(cat, "R vs. T")['editions']
              if e['key'] == "K2400 R-T (T_Sensing, L340)")
    for word in ("ls340", "l340", "lakeshore", "reads", "k2400"):
        assert mi.edition_passes(cat, ed, words=[word]), word


# ---------------------------------------------------------------- F2 filter
def _launcher():
    spec = importlib.util.spec_from_file_location(
        "pica_main_v2_browser_f2", os.path.join(REPO_ROOT, "pica", "main_v2.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


LAUNCHER = _launcher()


def test_every_category_has_a_measure_kind():
    for cat in CATALOG:
        assert mi.measure_kind(cat) in dict(mi.MEASURE_KINDS), cat['category']


def test_the_kind_chip_filters_by_category():
    cat = _cat("Impedance")
    ed = mi.measurement_rows(cat)[0]['editions'][0]
    assert mi.edition_passes(cat, ed, kinds=('dielectric',))
    assert not mi.edition_passes(cat, ed, kinds=('resistance',))


def _runs(key, rig, ctrl=None):
    ed = next(e for c in CATALOG for r in mi.measurement_rows(c)
              for e in r['editions'] if e['key'] == key)
    return LAUNCHER.edition_runs_on(ed, rig, ctrl, LAUNCHER.quick_protocols_by_key())


def test_rig_rules_match_quick_select():
    # Cryo-con editions are not judged runnable with the CCR's 350 & 340.
    assert not _runs("K2400 R-T (T_Sensing, CC34)", 'ccr')
    assert _runs("K2400 R-T (T_Sensing, L340)", 'ccr')
    # The PPMS drives T: no Controls T there; a master sequence is PPMS only.
    assert not _runs("K2400 R-T", 'mfp', '')
    assert _runs("PPMS Dielectric Master (CC34)", 'mfp')
    assert not _runs("PPMS Dielectric Master (CC34)", 'ccr', '')
    # The CCR programs are for the CCR alone; fixed-T runs on every rig.
    assert _runs("Delta Mode R-T (CCR)", 'ccr')
    assert not _runs("Delta Mode R-T (CCR)", 'ln2', '')
    for rig in LAUNCHER.SYSTEM_IDS:
        assert _runs("K2400 I-V", rig)


def _ranked(query):
    V2 = LAUNCHER.PICALauncherV2
    app = V2.__new__(V2)
    app._search_index = mi.build_search_index(
        LAUNCHER.CATALOG, LAUNCHER.QUICK_CATALOG, V2.SCRIPT_PATHS,
        mi.UTILITY_TOOLS, mi.SETTINGS_TOOLS)
    app._system_id, app._controller = 'all', ''
    app._adv_state()['query'] = query
    return app._adv_ranked()


def test_the_filter_box_forgives_typos_and_squashed_names():
    assert "LCR Temp. Scan (T_Control)" in _ranked("dielectic")
    assert sorted(_ranked("k2400rt")) == sorted(
        k for _l, k, _f in _cat("Mid Resistance (100")['modules'] if "R-T" in k)


def test_the_filter_box_takes_lab_words_literally():
    assert sorted(_ranked("ccr cooling")) == sorted(
        ["Delta Mode R-T (T_Sensing, CCR)", "Lakeshore CCR Temp Monitor",
         "K6221_2182 R-T (T_Sensing, CCR)", "K6517B R-T (T_Sensing, CCR)",
         "K2400 R-T (T_Sensing, CCR)", "K2400_2182 R-T (T_Sensing, CCR)",
         "LCR Temp. Scan (T_Sensing, CCR)", "Alpha-AN Temp. Scan (T_Sensing, CCR)"])
    ls340 = _ranked("ls340")
    assert "K2400 R-T (L340)" in ls340 and "K2400 R-T" not in ls340


def test_an_empty_box_ranks_nothing_and_nonsense_matches_nothing():
    assert _ranked("   ") is None
    assert _ranked("xyzzy") == []


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
