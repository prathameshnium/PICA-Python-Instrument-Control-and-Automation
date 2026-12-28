"""SEQ-LOG-1: MultiVu "Log PPMS Data" line in the 6 PPMS E4980A modules.

The reference form was saved from the lab DynaCool's Sequence Editor:
    LOG 0 1 13.00 1022 4194303 0 "<path>.dat" "Title" "Comment" ""
Run with pytest, or plainly: python tests/test_ppms_seq_log_line.py
"""
import importlib
import os
import sys

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

MODULES = [
    "pica.keysight.PPMS_Sync_Freq_Scan_E4980A_GUI",
    "pica.keysight.PPMS_Sync_Freq_Scan_CC34_E4980A_GUI",
    "pica.keysight.PPMS_Sync_Freq_Scan_L340_E4980A_GUI",
    "pica.keysight.PPMS_Dielectric_Master_Tscan_Fscan_E4980A_GUI",
    "pica.keysight.PPMS_Dielectric_Master_Tscan_Fscan_CC34_E4980A_GUI",
    "pica.keysight.PPMS_Dielectric_Master_Tscan_Fscan_L340_E4980A_GUI",
]

# Saved from MultiVu (path made neutral).
REFERENCE = ('LOG 0 1 13.00 1022 4194303 0 '
             '"C:\\QdDynacool\\Data\\LogDynaCoolSeq.dat" '
             '"Title" "Comment" ""')


@pytest.fixture(params=MODULES, ids=[m.rsplit(".", 1)[1] for m in MODULES])
def mod(request):
    return importlib.import_module(request.param)


def test_render_reproduces_the_saved_multivu_line(mod):
    line = mod.render_ppms_log_line(
        "C:\\QdDynacool\\Data\\LogDynaCoolSeq.dat", "Title", "Comment")
    assert line == REFERENCE


def test_validator_accepts_the_saved_line(mod):
    assert mod.validate_ppms_seq(REFERENCE + "\n") == []


@pytest.mark.parametrize("bad", [
    # settings numbers changed
    REFERENCE.replace("13.00", "10.00"),
    REFERENCE.replace("1022", "1023"),
    # relative path / wrong extension
    REFERENCE.replace("C:\\QdDynacool\\Data\\", ""),
    REFERENCE.replace(".dat", ".txt"),
    # missing trailing "" field
    REFERENCE[:-3],
])
def test_validator_rejects_other_log_forms(mod, bad):
    errors = mod.validate_ppms_seq(bad + "\n")
    assert len(errors) == 1 and "LOG line" in errors[0]


def test_validator_accepts_unc_path(mod):
    line = mod.render_ppms_log_line(
        "\\\\ppms-pc\\data\\S1_PPMS_Log.dat", "S1", "c")
    assert mod.validate_ppms_seq(line) == []


def test_log_path_is_next_to_the_seq_and_named_after_the_sample(mod):
    assert (mod.ppms_log_path("D:/runs/2026/S1_Fscan.seq", "S1")
            == "D:\\runs\\2026\\S1_PPMS_Log.dat")
    # characters Windows forbids in file names are replaced (a double
    # quote first becomes a single quote, like in Title/Comment)
    assert (mod.ppms_log_path("D:\\r\\a.seq", 'A/B:C*"x"')
            == "D:\\r\\A_B_C_'x'_PPMS_Log.dat")
    assert mod.ppms_log_path("D:\\r\\a.seq", "  ") == "D:\\r\\Sample_PPMS_Log.dat"


def test_user_text_is_made_ascii_and_quote_free(mod):
    line = mod.render_ppms_log_line(
        "C:\\d\\x.dat", 'BaTiO3 "film" \u00b5m', "AC 1 V \u2192 DC 0 V")
    assert line.isascii()
    assert line.count('"') == 8          # 4 quoted fields, nothing extra
    assert mod.validate_ppms_seq(line) == []


def test_comment_comes_from_entered_values(mod):
    assert (mod.ppms_log_comment("Dielectric Master", "1.0", "0.5")
            == "PICA Dielectric Master | AC 1.0 V, DC 0.5 V")


def test_apply_puts_one_log_line_after_the_header(mod):
    seq = ("REM ==== header ====\n"
           "TMP TEMP 10.000000 3.000000 0\n"
           "WAI WAITFOR 60 1 0 0 0 0\n")
    out = mod.apply_ppms_log_line(seq, REFERENCE)
    lines = out.splitlines()
    assert lines[0] == "REM ==== header ===="
    assert lines[1] == REFERENCE
    # re-applying replaces, never duplicates
    new = REFERENCE.replace("Title", "S2")
    again = mod.apply_ppms_log_line(out, new).splitlines()
    assert sum(ln.startswith("LOG ") for ln in again) == 1
    assert again[1] == new
    assert mod.validate_ppms_seq(mod.apply_ppms_log_line(seq, new)) == []


def test_sync_render_with_log_line_validates():
    for name in MODULES[:3]:
        m = importlib.import_module(name)
        seq = m.render_fscan_seq("S1", [(10.0, 3.0, 600.0),
                                        (20.0, 0.8, 900.0)], 0)
        line = m.render_ppms_log_line(
            m.ppms_log_path("C:\\runs\\S1_Fscan.seq", "S1"), "S1",
            m.ppms_log_comment("PPMS Sync Fscan", "1.0", "0.0"))
        out = m.apply_ppms_log_line(seq, line)
        assert m.validate_ppms_seq(out) == [], name
        assert out.splitlines()[1].startswith("LOG 0 1 13.00 ")


def test_sync_render_with_initial_wait_and_log_line_validates():
    for name in MODULES[:3]:
        m = importlib.import_module(name)
        seq = m.render_fscan_seq(
            "S1", [(10.0, 3.0, 600.0), (20.0, 0.8, 900.0)], 0,
            initial_note="initial hold", initial_wait_s=12600.0)
        line = m.render_ppms_log_line(
            m.ppms_log_path("C:\\runs\\S1_Fscan.seq", "S1"), "S1",
            m.ppms_log_comment("PPMS Sync Fscan", "1.0", "0.0"))
        out = m.apply_ppms_log_line(seq, line)
        assert out.isascii(), name
        assert m.validate_ppms_seq(out) == [], name
        lines = out.splitlines()
        assert lines[1].startswith("LOG 0 1 13.00 "), name
        assert "WAI WAITFOR 12600 0 0 0 0 0" in lines, name


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q", "-rfE"]))
