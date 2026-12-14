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
    assert groups == [('sensing', ["LS350", "LS340", "CC34"]),
                      ('control', ["LS350", "LS340"])]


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


def test_the_ccr_pair_is_its_own_edition_not_a_lakeshore_340():
    row = _row(_cat("Low Resistance"), "Delta Mode R vs. T (CCR Heating)")
    (ed,) = row['editions']
    assert mi.edition_button_text(ed) == "LS350+340"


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
    assert cols == [(None, None), ('control', 'L350'), ('control', 'L340')]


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
    cat = _cat("Low Resistance")
    ed = _row(cat, "Delta Mode R vs. T (CCR Heating)")['editions'][0]
    assert mi.edition_passes(cat, ed, controllers=("L340",))
    assert mi.edition_passes(cat, ed, controllers=("L350",))
    assert not mi.edition_passes(cat, ed, controllers=("CC34",))


def test_hide_experimental_rules_out_the_whole_suite():
    cat = _cat("Lock-in")
    ed = mi.measurement_rows(cat)[0]['editions'][0]
    assert not mi.edition_passes(cat, ed, hide_experimental=True)
    assert mi.edition_passes(_cat("Low Resistance"),
                             mi.measurement_rows(_cat("Low Resistance"))[0]['editions'][0],
                             hide_experimental=True)


def test_the_filter_knows_the_lab_spellings():
    cat = _cat("Mid Resistance (100")
    ed = next(e for e in _row(cat, "R vs. T")['editions']
              if e['key'] == "K2400 R-T (T_Sensing, L340)")
    for word in ("ls340", "l340", "lakeshore", "reads", "k2400"):
        assert mi.edition_passes(cat, ed, words=[word]), word


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
