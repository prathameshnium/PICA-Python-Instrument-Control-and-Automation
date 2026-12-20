"""
Purpose: Verify the pure logic of pica/utils/Data_Stitching_GUI.py
(no Tk window, no hardware):

  - file reading: '#' comment-line detection, CSV / tab / whitespace .dat,
    encodings UTF-8, UTF-8-BOM, UTF-16, cp1252; cells kept as text.
  - Exact, Tolerance and Interpolation modes; tolerance edge cases
    (boundary inclusive, exact decimal distance, ties, empty when outside).
  - Interpolation never extrapolates, every interpolated value flagged.
  - Writing: new file only, separate folder, never overwrite; originals
    byte-identical and mtime unchanged after a full run.
  - Verification passes on a clean output and catches a tampered value.

Runnable as plain python too:
    python tests/test_data_stitching.py
"""

import os
import shutil
import sys
import tempfile

project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

from pica.utils import Data_Stitching_GUI as ds


# ------------------------------------------------------------------
# helpers
# ------------------------------------------------------------------
class _TmpDir:
    def __enter__(self):
        self.path = tempfile.mkdtemp(prefix="pica_stitch_")
        self.src = os.path.join(self.path, "src")
        os.makedirs(self.src)
        return self

    def __exit__(self, *a):
        shutil.rmtree(self.path, ignore_errors=True)

    def write(self, name, text, encoding="utf-8"):
        p = os.path.join(self.src, name)
        with open(p, "w", encoding=encoding, newline="") as fh:
            fh.write(text)
        return p


LS350 = ("# PICA Delta scan\n# Sample: Sample_A\n# Started 2026-12-20\n"
         "Time (s),Temperature (K),Resistance (Ohm)\n"
         "0.0,300.000,10.00\n"
         "1.0,299.500,10.10\n"
         "2.0,299.000,10.20\n"
         "3.0,298.500,10.30\n"
         "4.0,298.000,10.40\n")

LS340 = ("# LS340 log\n"
         "Time_s\tT_A_K\tT_B_K\n"
         "0.0\t40.00\t300.10\n"
         "1.0\t40.10\t299.60\n"
         "2.5\t40.20\t298.90\n"
         "4.00\t40.30\t298.10\n")


def _stitch(base_p, other_p, mode, **kw):
    b = ds.read_table(base_p)
    o = ds.read_table(other_p)
    return ds.stitch(b, b["headers"][0], b["headers"],
                     [{"table": o, "key": o["headers"][0], "cols": o["headers"][1:]}],
                     mode=mode, **kw)


def _col(res, name):
    j = res["headers"].index(name)
    return [r[j] for r in res["rows"]]


# ------------------------------------------------------------------
# reading
# ------------------------------------------------------------------
def test_comment_lines_detected_csv():
    with _TmpDir() as d:
        t = ds.read_table(d.write("a.csv", LS350))
        assert t["comment_lines"] == 3
        assert t["headers"] == ["Time (s)", "Temperature (K)", "Resistance (Ohm)"]
        assert t["delimiter"] == ","
        assert len(t["rows"]) == 5
        assert t["rows"][0] == ["0.0", "300.000", "10.00"]   # text kept, no float round-trip
        assert t["line_numbers"][0] == 5


def test_variable_comment_lines_and_whitespace_dat():
    with _TmpDir() as d:
        text = "".join(f"# meta {i}\n" for i in range(7)) + "T  R  V\n1.0  2.0  3.0\n2.0  4.0  6.0\n"
        t = ds.read_table(d.write("b.dat", text))
        assert t["comment_lines"] == 7
        assert t["delimiter"] is None
        assert t["headers"] == ["T", "R", "V"]
        assert t["rows"][1] == ["2.0", "4.0", "6.0"]


def test_tab_file_and_headerless():
    with _TmpDir() as d:
        t = ds.read_table(d.write("c.txt", LS340))
        assert t["delimiter"] == "\t" and t["comment_lines"] == 1
        h = ds.read_table(d.write("h.dat", "# x\n1 2\n3 4\n"))
        assert h["headers"] == ["Col1", "Col2"] and len(h["rows"]) == 2


def test_comment_line_override():
    with _TmpDir() as d:
        p = d.write("o.csv", "title line\nA,B\n1,2\n")
        t = ds.read_table(p, comment_lines=1)
        assert t["headers"] == ["A", "B"] and t["rows"] == [["1", "2"]]


def test_encodings():
    body = "Temp [\u00b0C],R (\u00b5Ohm)\n1.5,2.5\n2.5,3.5\n"
    for enc, expect in (("utf-8", "utf-8"), ("utf-8-sig", "utf-8-sig"),
                        ("utf-16", "utf-16"), ("cp1252", "cp1252")):
        with _TmpDir() as d:
            t = ds.read_table(d.write("e.csv", "# c\n" + body, encoding=enc))
            assert t["encoding"] == expect, enc
            assert t["comment_lines"] == 1, enc       # BOM does not hide the '#'
            assert t["headers"][0] == "Temp [\u00b0C]", enc
            assert t["rows"][1] == ["2.5", "3.5"], enc


def test_empty_cells_kept_in_csv():
    with _TmpDir() as d:
        t = ds.read_table(d.write("m.csv", "A,B,C\n1,,3\n4,5,6\n"))
        assert t["rows"][0] == ["1", "", "3"]


# ------------------------------------------------------------------
# Exact mode
# ------------------------------------------------------------------
def test_exact_mode_only_identical_keys():
    with _TmpDir() as d:
        res = _stitch(d.write("a.csv", LS350), d.write("b.txt", LS340), ds.MODE_EXACT)
        assert _col(res, "b_T_A_K") == ["40.00", "40.10", "", "", "40.30"]  # 4.0 == 4.00 numerically
        assert _col(res, "b_stitched") == ["yes", "yes", "no", "no", "yes"]
        st = res["files"][0]["stats"]
        assert st["matched"] == 3 and st["unmatched"] == 2 and st["interpolated"] == 0
        assert ds.headline(res) == "3 of 5 rows matched"


def test_exact_mode_text_keys():
    with _TmpDir() as d:
        a = d.write("a.csv", "Name,X\nS1,1\nS2,2\n")
        b = d.write("b.csv", "Name,Y\nS2,20\nS3,30\n")
        res = _stitch(a, b, ds.MODE_EXACT)
        assert _col(res, "b_Y") == ["", "20"]


# ------------------------------------------------------------------
# Tolerance mode
# ------------------------------------------------------------------
def test_tolerance_nearest_and_diff():
    with _TmpDir() as d:
        res = _stitch(d.write("a.csv", LS350), d.write("b.txt", LS340), ds.MODE_TOLERANCE,
                      tolerance="0.5")
        assert _col(res, "b_T_B_K") == ["300.10", "299.60", "298.90", "298.90", "298.10"]
        assert _col(res, "b_key_diff") == ["0", "0", "0.5", "-0.5", "0"]
        assert _col(res, "b_stitched") == ["yes"] * 5


def test_tolerance_boundary_is_exact_decimal():
    # 10.05 - 10.00 is 0.0500000000000007 in floats; in decimal it is 0.05.
    with _TmpDir() as d:
        a = d.write("a.csv", "t,x\n10.00,1\n")
        b = d.write("b.csv", "t,y\n10.05,7\n")
        res = _stitch(a, b, ds.MODE_TOLERANCE, tolerance="0.05")
        assert _col(res, "b_y") == ["7"]
        assert _col(res, "b_key_diff") == ["0.05"]
        res = _stitch(a, b, ds.MODE_TOLERANCE, tolerance="0.0499")
        assert _col(res, "b_y") == [""]


def test_tolerance_outside_left_empty_never_filled():
    with _TmpDir() as d:
        a = d.write("a.csv", "t,x\n0,1\n5,2\n10,3\n")
        b = d.write("b.csv", "t,y\n0.1,7\n10.2,9\n")
        res = _stitch(a, b, ds.MODE_TOLERANCE, tolerance="0.2")
        assert _col(res, "b_y") == ["7", "", "9"]
        assert _col(res, "b_stitched") == ["yes", "no", "yes"]
        assert _col(res, "b_key_diff") == ["0.1", "", "0.2"]
        assert res["files"][0]["stats"]["outside_tolerance"] == 1


def test_tolerance_tie_takes_lower_key_and_unsorted_source():
    with _TmpDir() as d:
        a = d.write("a.csv", "t,x\n5,1\n")
        b = d.write("b.csv", "t,y\n6,60\n4,40\n")
        res = _stitch(a, b, ds.MODE_TOLERANCE, tolerance="1")
        assert _col(res, "b_y") == ["40"]


def test_tolerance_zero_and_negative_rejected():
    with _TmpDir() as d:
        a = d.write("a.csv", "t,x\n1,1\n2,2\n")
        b = d.write("b.csv", "t,y\n1,10\n2.001,20\n")
        res = _stitch(a, b, ds.MODE_TOLERANCE, tolerance="0")
        assert _col(res, "b_y") == ["10", ""]
        for bad in ("-1", "abc", ""):
            try:
                _stitch(a, b, ds.MODE_TOLERANCE, tolerance=bad)
            except ValueError:
                pass
            else:
                raise AssertionError(f"tolerance {bad!r} accepted")


def test_bad_main_key_is_unmatched():
    with _TmpDir() as d:
        a = d.write("a.csv", "t,x\n1,1\nnan,2\n")
        b = d.write("b.csv", "t,y\n1,10\n")
        res = _stitch(a, b, ds.MODE_TOLERANCE, tolerance="5")
        assert _col(res, "b_y") == ["10", ""]
        assert res["files"][0]["stats"]["bad_main_key"] == 1


# ------------------------------------------------------------------
# Interpolation mode
# ------------------------------------------------------------------
def test_interpolation_linear_flagged_and_no_extrapolation():
    with _TmpDir() as d:
        a = d.write("a.csv", "t,x\n-1,0\n0,0\n1,0\n2.5,0\n4,0\n5,0\n")
        b = d.write("b.csv", "t,y\n0,10.0\n2,30.0\n4,50.0\n")
        res = _stitch(a, b, ds.MODE_INTERP)
        assert _col(res, "b_y") == ["", "10.0", "20", "35", "50.0", ""]
        assert _col(res, "b_interpolated") == ["no", "no", "yes", "yes", "no", "no"]
        assert _col(res, "b_stitched") == ["no", "yes", "yes", "yes", "yes", "no"]
        st = res["files"][0]["stats"]
        assert st["interpolated"] == 2 and st["matched"] == 2 and st["out_of_range"] == 2


def test_interpolation_max_gap():
    with _TmpDir() as d:
        a = d.write("a.csv", "t,x\n1,0\n15,0\n")
        b = d.write("b.csv", "t,y\n0,0\n2,2\n10,10\n20,20\n")
        res = _stitch(a, b, ds.MODE_INTERP, max_gap="5")
        assert _col(res, "b_y") == ["1", ""]
        assert res["files"][0]["stats"]["gap_too_wide"] == 1


def test_interpolation_skips_non_numeric_neighbour():
    with _TmpDir() as d:
        a = d.write("a.csv", "t,x\n1,0\n")
        b = d.write("b.csv", "t,y,z\n0,0,\n2,2,4\n")
        res = _stitch(a, b, ds.MODE_INTERP)
        assert _col(res, "b_y") == ["1"] and _col(res, "b_z") == [""]


def test_exact_and_tolerance_never_interpolate():
    with _TmpDir() as d:
        a = d.write("a.csv", "t,x\n1,0\n")
        b = d.write("b.csv", "t,y\n0,0\n2,2\n")
        assert _col(_stitch(a, b, ds.MODE_EXACT), "b_y") == [""]
        assert _col(_stitch(a, b, ds.MODE_TOLERANCE, tolerance="0.5"), "b_y") == [""]


# ------------------------------------------------------------------
# writing, verification, read-only originals
# ------------------------------------------------------------------
def _snapshot(paths):
    out = {}
    for p in paths:
        with open(p, "rb") as fh:
            out[p] = (fh.read(), os.path.getmtime(p))
    return out


def test_full_run_originals_unchanged_and_verified():
    with _TmpDir() as d:
        a, b = d.write("a.csv", LS350), d.write("b.txt", LS340)
        before = _snapshot([a, b])
        for mode, kw in ((ds.MODE_EXACT, {}), (ds.MODE_TOLERANCE, {"tolerance": "0.5"}),
                         (ds.MODE_INTERP, {})):
            res = _stitch(a, b, mode, **kw)
            out, rep, ver = ds.save_stitched(res, os.path.join(d.path, "out"), stem="run")
            assert ver["ok"], ver["problems"]
            assert ver["values_checked"] > 0
            assert os.path.dirname(out) == os.path.join(d.path, "out")
            assert os.path.exists(rep) and rep == out[:-4] + "_report.txt"
            text = open(rep, encoding="utf-8").read()
            assert "PASSED" in text and "matched" in text and "outside tolerance" in text
            if mode == ds.MODE_INTERP:
                assert "Interpolation method" in text
        assert _snapshot([a, b]) == before
        # three runs with the same stem -> three distinct files, none overwritten
        outs = sorted(f for f in os.listdir(os.path.join(d.path, "out")) if f.endswith(".csv"))
        assert outs == ["run.csv", "run_2.csv", "run_3.csv"]


def test_output_folder_must_be_separate():
    with _TmpDir() as d:
        res = _stitch(d.write("a.csv", LS350), d.write("b.txt", LS340), ds.MODE_EXACT)
        try:
            ds.save_stitched(res, d.src)
        except ValueError:
            pass
        else:
            raise AssertionError("wrote into a source folder")
        assert sorted(os.listdir(d.src)) == ["a.csv", "b.txt"]


def test_default_output_folder_is_stitched_subfolder():
    with _TmpDir() as d:
        res = _stitch(d.write("a.csv", LS350), d.write("b.txt", LS340), ds.MODE_EXACT)
        out, _, ver = ds.save_stitched(res)
        assert os.path.dirname(out) == os.path.join(d.src, "Stitched") and ver["ok"]


def test_output_headers_ascii_safe():
    with _TmpDir() as d:
        a = d.write("a.csv", "t,R (\u00b5\u03a9)\n1,2\n")
        b = d.write("b.csv", "t,T (\u00b0C)\n1,3\n")
        res = _stitch(a, b, ds.MODE_EXACT)
        out, _, ver = ds.save_stitched(res, os.path.join(d.path, "o"))
        raw = open(out, "rb").read()
        raw.decode("ascii")
        assert ver["ok"], ver["problems"]


def test_verification_catches_tampered_value():
    with _TmpDir() as d:
        res = _stitch(d.write("a.csv", LS350), d.write("b.txt", LS340), ds.MODE_TOLERANCE,
                      tolerance="0.5")
        out, ncom = ds.write_stitched(res, os.path.join(d.path, "o"), stem="t")
        assert ds.verify_output(out, res, ncom)["ok"]
        text = open(out, encoding="utf-8").read()
        # 298.90 -> 298.9: same float, different text: must still be caught
        text = text.replace("298.90", "298.9", 1)
        with open(out, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        ver = ds.verify_output(out, res, ncom)
        assert not ver["ok"]
        assert any("298.9" in p for p in ver["problems"])


def test_verification_key_check_catches_bad_diff():
    with _TmpDir() as d:
        res = _stitch(d.write("a.csv", LS350), d.write("b.txt", LS340), ds.MODE_TOLERANCE,
                      tolerance="0.5")
        out, ncom = ds.write_stitched(res, os.path.join(d.path, "o"), stem="k")
        lines = open(out, encoding="utf-8").read().splitlines()
        hdr = lines[ncom].split(",")
        j = hdr.index("b_key_diff")
        cells = lines[ncom + 3].split(",")
        cells[j] = "0.4"
        lines[ncom + 3] = ",".join(cells)
        with open(out, "w", encoding="utf-8", newline="") as fh:
            fh.write("\n".join(lines) + "\n")
        assert ds.verify_output(out, res, ncom, check_key=False)["ok"]
        ver = ds.verify_output(out, res, ncom, check_key=True)
        assert not ver["ok"] and any("key_diff" in p for p in ver["problems"])


def test_verification_catches_changed_source():
    with _TmpDir() as d:
        a, b = d.write("a.csv", LS350), d.write("b.txt", LS340)
        res = _stitch(a, b, ds.MODE_EXACT)
        out, ncom = ds.write_stitched(res, os.path.join(d.path, "o"), stem="s")
        d.write("b.txt", LS340.replace("40.10", "40.11"))
        assert not ds.verify_output(out, res, ncom)["ok"]


def test_multiple_secondary_files_and_headline():
    with _TmpDir() as d:
        a = d.write("a.csv", "t,x\n1,1\n2,2\n3,3\n4,4\n")
        b = d.write("b.csv", "t,y\n1,10\n2,20\n3,30\n")
        c = d.write("c.csv", "t,z\n2,200\n3,300\n4,400\n")
        ta, tb, tc = ds.read_table(a), ds.read_table(b), ds.read_table(c)
        res = ds.stitch(ta, "t", ["x"], [{"table": tb, "key": "t", "cols": ["y"]},
                                         {"table": tc, "key": "t", "cols": ["z"]}])
        assert res["headers"] == ["t", "x", "b_y", "b_stitched", "c_z", "c_stitched"]
        assert ds.headline(res) == "2 of 4 rows matched"
        out, _, ver = ds.save_stitched(res, os.path.join(d.path, "o"))
        assert ver["ok"], ver["problems"]


if __name__ == "__main__":
    n = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            n += 1
            print(f"PASS {name}")
    print(f"{n} tests passed")
