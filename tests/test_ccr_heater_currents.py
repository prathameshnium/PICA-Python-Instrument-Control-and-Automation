"""
Tests for the heater range current display, Out 2 fixed-limit text,
never sending HTRSET 2, ignoring HTRSET? 2's stale 1.732 A, and manual
HEATER FACTS comments across all CCR programs.
"""

import glob
import math
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import parameter_api_test_support as sup  # noqa: E402
import test_t_control_ccr_heater_trip as trip  # noqa: E402

_T_CONTROL = "pica/lakeshore/T_Control_L350_L340_CCR_GUI.py"
_HEATING = [
    (rel, cls)
    for rel, cls in sup.CCR_MODULES
    if "Sensing" not in rel and "Passive" not in rel
]
_STEP_SCANS = (
    "pica/keysight/Step_Frequency_Scan_CCR_E4980A_GUI.py",
    "pica/novocontrol/Step_Frequency_Scan_CCR_AlphaAN_GUI.py",
)
_EXPECTED_OUT2_TEXT = (
    "Out 2: 0.1 A at most (0.25 W), fixed by the LS350; choose a lower range for less"
)


def _h1_mod():
    return sup.load_with_fake_tk(_T_CONTROL)


def test_range_current_and_format_helpers():
    mod = _h1_mod()
    # Formula: I(r) = I_max * 10^(-(5 - r)/2)
    for i_max in (0.707, 1.0, 1.414, 1.732, 0.1):
        assert mod.range_current(0, i_max) == 0.0
        for r in (5, 4, 3, 2, 1):
            expected = i_max * (10.0 ** (-(5 - r) / 2.0))
            assert math.isclose(mod.range_current(r, i_max), expected, rel_tol=1e-12)

    # Exact current formatting (matches Table 3-3 for Out 2 and 1 A Out 1)
    assert mod.format_current(1.0) == "1 A"
    assert mod.format_current(1.414) == "1.414 A"
    assert mod.format_current(1.732) == "1.732 A"
    assert mod.format_current(0.707) == "707 mA"
    assert mod.format_current(mod.range_current(4, 1.0)) == "316 mA"
    assert mod.format_current(mod.range_current(5, 0.1)) == "100 mA"
    assert mod.format_current(mod.range_current(4, 0.1)) == "31.6 mA"
    assert mod.format_current(mod.range_current(3, 0.1)) == "10 mA"
    assert mod.format_current(mod.range_current(2, 0.1)) == "3.16 mA"
    assert mod.format_current(mod.range_current(1, 0.1)) == "1 mA"

    # Legend before read: no assumed Out 1 number, Out 2 always 0.1 A
    before = mod.format_ls350_range_legend(None, ranges=(5, 4), include_out2_note=True)
    out1_before = before.split("|", 1)[0]
    assert out1_before.strip() == "Out 1: not read yet"
    assert "75 W" not in out1_before and "25 W" not in out1_before and "1.732" not in before
    assert "Out 2: R5 = 100 mA (250 mW), R4 = 31.6 mA (25 mW)" in before
    assert _EXPECTED_OUT2_TEXT in before

    # Legend after read at 1 A (25 ohm)
    cfg_1a = {"resistance": 1, "max_current": 2, "user_current": 0.1, "display": 1}
    after = mod.format_ls350_range_legend(cfg_1a, ranges=(5, 4), include_out2_note=False)
    assert after == (
        "Out 1: R5 = 1 A (25 W), R4 = 316 mA (2.5 W) | "
        "Out 2: R5 = 100 mA (250 mW), R4 = 31.6 mA (25 mW)"
    )

    # Tooltip lists all 5 ranges for both outputs
    tip = mod.format_ls350_range_tooltip(cfg_1a)
    for token in (
        "R5 = 1 A (25 W)", "R4 = 316 mA (2.5 W)", "R3 = 100 mA (250 mW)",
        "R2 = 31.6 mA (25 mW)", "R1 = 10 mA (2.5 mW)",
        "R5 = 100 mA (250 mW)", "R4 = 31.6 mA (25 mW)", "R3 = 10 mA (2.5 mW)",
        "R2 = 3.16 mA (250 uW)", "R1 = 1 mA (25 uW)",
    ):
        assert token in tip


def test_all_10_gui_range_currents_tooltips_out2_text_and_ls340_hide(monkeypatch):
    assert len(_HEATING) == 10
    # Lab replies from section 0: HTRSET? 1 -> 1,2,+0.100,1 (1 A); HTRSET? 2 -> 1,0,+1.732,1
    for rel, cls in _HEATING:
        mod, g, _root = sup.build_gui(rel, cls)
        assert mod.OUT2_FIXED_LIMIT_TEXT == _EXPECTED_OUT2_TEXT, rel

        # 1. Before first read: no assumed Out 1 number; Out 2 currents and fixed note shown
        legend0 = g.lbl_power_legend.cget("text")
        assert "Out 1: not read yet" in legend0, (rel, legend0)
        assert "75 W" not in legend0 and "1.732" not in legend0, (rel, legend0)
        assert "100 mA" in legend0 and "31.6 mA" in legend0, (rel, legend0)
        if rel == _T_CONTROL:
            assert g.lbl_out2_limit.cget("text") == _EXPECTED_OUT2_TEXT
            assert g.lbl_htr_out2_note.cget("text") == _EXPECTED_OUT2_TEXT
        else:
            assert _EXPECTED_OUT2_TEXT in legend0, (rel, legend0)

        # Range comboboxes keep plain number strings and carry 5-range tooltips
        if rel == _T_CONTROL:
            r1_cb = g.zone_rows[0][1]["range"]
            r2_cb = g.zone_rows[0][2]["range"]
            assert g.zone_rows[0][1]["range_var"].get() in ("5", "4", "3", "2", "1", "0")
            assert g.zone_rows[0][2]["range_var"].get() in ("5", "4", "3", "2", "1", "0")
            t1_0 = r1_cb._tooltip.get_text()
            t2_0 = r2_cb._tooltip.get_text()
            assert "Out 1: not read yet" in t1_0 and "1.732" not in t1_0
            for tok in ("100 mA", "31.6 mA", "10 mA", "3.16 mA", "1 mA"):
                assert tok in t2_0
        else:
            rcb = g.zone_rows[0]["range_cb"]
            assert g.zone_rows[0]["range_var"].get() in ("5", "4", "3", "2", "1")
            tip0 = rcb._tooltip.get_text()
            assert "Out 1: not read yet" in tip0 and "1.732" not in tip0
            for tok in ("100 mA", "31.6 mA", "10 mA", "3.16 mA", "1 mA"):
                assert tok in tip0

        # 2. After read-back (1 A on Out 1; lab HTRSET? 2 = 1,0,+1.732,1 must NOT leak into Out 2)
        cfg_1a = {"resistance": 1, "max_current": 2, "user_current": 0.1, "display": 1}
        if rel == _T_CONTROL:
            sim = trip._LabFormattedLS350(t0=10.0)
            sim.htrset_1 = "1,2,+0.100,1"
            g.ls350.rm = g.ls340.rm = trip.RM(s350=sim)
            g.ls350._sleep = lambda s: None
            g.log = lambda m: None
            g.ls350.connect("GPIB0::12::INSTR")
            g._read_heater_setup()
            legend1 = g.lbl_power_legend.cget("text")
            assert "R5 = 1 A (25 W)" in legend1 and "R4 = 316 mA (2.5 W)" in legend1
            assert "R5 = 100 mA (250 mW)" in legend1 and "R1 = 1 mA (25 uW)" in legend1
            assert "1.732" not in legend1
            t1_1 = g.zone_rows[0][1]["range"]._tooltip.get_text()
            t2_1 = g.zone_rows[0][2]["range"]._tooltip.get_text()
            assert "R5 = 1 A (25 W)" in t1_1 and "R1 = 10 mA (2.5 mW)" in t1_1
            assert "R5 = 100 mA (250 mW)" in t2_1 and "1.732" not in t2_1
            # Values stored in zone range boxes are still plain digits
            assert g.zone_rows[0][1]["range_var"].get() in ("5", "4", "3", "2", "1", "0")
            zones = g._collect_zones()
            assert all(isinstance(z[2][4], int) and isinstance(z[3][4], int) for z in zones)

            # 3. LS340 mode hides LS350 Out 2 texts and tooltips
            g._toggle_connect()
            g.ctrl_mode_var.set(mod.CTRL_340)
            g._on_ctrl_mode_changed()
            leg340 = g.lbl_power_legend.cget("text")
            assert leg340 == "Loop 1: not read yet"
            assert "Out 2" not in leg340 and "LS350" not in leg340
            assert g.lbl_out2_limit.cget("text") == ""
            assert g.lbl_htr_out2_note.cget("text") == ""
            assert g.zone_rows[0][2]["range"]._tooltip.get_text() == ""
            assert "Out 2" not in g.lbl_power_legend._tooltip.get_text()
            g.ctrl_mode_var.set(mod.CTRL_350)
            g._on_ctrl_mode_changed()
            assert g.lbl_out2_limit.cget("text") == _EXPECTED_OUT2_TEXT
        else:
            g._show_out1_limit(cfg_1a)
            legend1 = g.lbl_power_legend.cget("text")
            assert "Out 1: R5 = 1 A (25 W), R4 = 316 mA (2.5 W)" in legend1, (rel, legend1)
            assert "Out 2: R5 = 100 mA (250 mW), R4 = 31.6 mA (25 mW)" in legend1, (rel, legend1)
            assert _EXPECTED_OUT2_TEXT in legend1, (rel, legend1)
            assert "1.732" not in legend1, (rel, legend1)
            tip1 = g.zone_rows[0]["range_cb"]._tooltip.get_text()
            assert "R5 = 1 A (25 W)" in tip1 and "R1 = 10 mA (2.5 mW)" in tip1, (rel, tip1)
            assert "R5 = 100 mA (250 mW)" in tip1 and "R1 = 1 mA (25 uW)" in tip1, (rel, tip1)
            assert "1.732" not in tip1, (rel, tip1)
            # Values stored in zone range boxes stay plain numbers
            assert g.zone_rows[0]["range_var"].get() in ("5", "4", "3", "2", "1")
            zones = g._collect_zones()
            assert all(isinstance(z[2][4], int) and isinstance(z[3][4], int) for z in zones)


@pytest.mark.parametrize("change_on", [False, True])
def test_all_10_never_send_htrset_2_and_never_show_out2_1732(monkeypatch, tmp_path, change_on):
    """Whole simulated run across all 10 heating programs with lab replies
    (HTRSET? 1 = 1,2,+0.100,1 and HTRSET? 2 = 1,0,+1.732,1):
    - Never sends any command starting with 'HTRSET 2,' (with box ON or OFF).
    - Out 2 never displays 1.732 from HTRSET? 2.
    """
    assert len(_HEATING) == 10
    for idx, (rel, cls) in enumerate(_HEATING):
        run_dir = tmp_path / f"run_{int(change_on)}_{idx}"
        run_dir.mkdir()
        res = trip._run_stage3_program(
            rel,
            run_dir,
            monkeypatch,
            change_on=change_on,
            choice="1.414 A" if change_on else "1 A",
            init_htrset="1,2,+0.100,1",
        )
        writes = res["writes"]
        assert not any(w.strip().upper().startswith("HTRSET 2,") for w in writes), (rel, writes)
        assert not any(w.strip().upper().startswith("HTRSET 2 ") for w in writes), (rel, writes)
        if not change_on:
            assert not any(w.strip().upper().startswith("HTRSET ") for w in writes), (rel, writes)
        else:
            assert "HTRSET 1,1,3,0.000,1" in writes, (rel, writes)

        # Check the GUI display after the run and verify Out 2 never gets 1.732
        if rel == _T_CONTROL:
            g = res["gui"]
            leg = g.lbl_power_legend.cget("text")
            out2_part = leg.split("\n")[-1]
            tip2 = g.zone_rows[0][2]["range"]._tooltip.get_text()
        else:
            mod, g, _root = sup.build_gui(rel, cls)
            out1_payload = [m for m in res["out1_limit_msgs"] if m is not None][-1]
            g._show_out1_limit(out1_payload)
            leg = g.lbl_power_legend.cget("text")
            out2_part = leg.split("|", 1)[-1]
            tip2 = mod.format_ls350_range_tooltip(g._out1_htr_cfg, output=2)
        assert "100 mA" in out2_part and "31.6 mA" in out2_part, (rel, out2_part)
        assert "1.732" not in out2_part and "1.732" not in tip2, (rel, out2_part, tip2)
        if change_on:
            assert "1.414 A" in leg and "50 W" in leg, (rel, leg)
        else:
            assert "1 A (25 W)" in leg and "316 mA (2.5 W)" in leg, (rel, leg)


def test_heater_facts_comments_agree_with_constants_and_step_scan_headers():
    """Part 3D: all 18 blocks are identical ASCII, constants agree with HEATER FACTS
    comments, LS340 comments agree with LS340 constants, and step scan files keep
    'EXPERIMENTAL' within the first 1500 characters."""
    files = sorted(glob.glob(os.path.join(sup.ROOT, "pica", "**", "*CCR*GUI.py"), recursive=True))
    assert len(files) == 18

    start_mark = "# CCR COMMON BLOCK"
    end_mark = "# END OF CCR COMMON BLOCK"
    blocks = []
    for path in files:
        txt = open(path, encoding="utf-8").read().replace("\r\n", "\n")
        blk = txt[txt.index(start_mark) : txt.index(end_mark) + len(end_mark)]
        blk.encode("ascii")
        blocks.append(blk)
    assert len(set(blocks)) == 1, "CCR COMMON BLOCK differs across the 18 files"

    block = blocks[0]
    mod = _h1_mod()
    # LS350 HEATER FACTS agreement with constants
    assert "HEATER FACTS" in block
    assert "Lake Shore Model 350 Temperature Controller User's Manual" in block
    assert "Rev. 1.6, 25 July 2017, P/N 119-057" in block
    facts_part = block[block.index("# HEATER FACTS"):]
    for choice in mod.OUT1_CURRENT_CHOICES:
        assert choice in facts_part, choice
    assert f"{mod.OUT2_MAX_CURRENT:g} A" in facts_part and "100 mA" in facts_part
    assert f"{mod.OUT2_COMPLIANCE_V:g} V" in facts_part
    assert f"{mod.OUT1_COMPLIANCE_V:g} V" in facts_part

    # LS340 HEATER FACTS agreement in H1
    h1_txt = open(os.path.join(sup.ROOT, _T_CONTROL), encoding="utf-8").read()
    assert "LS340 HEATER FACTS" in h1_txt
    assert "Rev. 3.3, 14 May 2009, P/N 119-011" in h1_txt
    ls340_sec = h1_txt[h1_txt.index("# LS340 HEATER FACTS") : h1_txt.index("LS340_COMPLIANCE_V")]
    for amps in mod.LS340_MAX_CURRENT_A.values():
        assert f"{amps:g} A" in ls340_sec or f"{amps:.1f} A" in ls340_sec, amps
    assert f"{mod.LS340_COMPLIANCE_V:g} V" in ls340_sec
    for cmd in ("CLIMIT", "CLIMI", "CDISP"):
        assert cmd in ls340_sec

    # Step scan EXPERIMENTAL / UNTESTED warning stays in the first 1500 chars
    for rel in _STEP_SCANS:
        txt = open(os.path.join(sup.ROOT, rel), encoding="utf-8").read()
        idx = txt.find("EXPERIMENTAL")
        assert 0 <= idx < 1500, (rel, idx)


def test_50_ohm_load_and_manual_watts():
    mod = _h1_mod()
    cfg = {"resistance": 2, "max_current": 4, "user_current": 0.0}      # 50 ohm: 1 A at most
    assert "Out 1: R5 = 1 A (50 W), R4 = 316 mA (5 W)" in mod.format_ls350_range_legend(cfg)
    with open(os.path.join(sup.ROOT, _T_CONTROL), encoding="utf-8") as f:
        src = f.read()
    assert "1 = 0.707 A (12.5 W into 25 ohm)" in src
    assert "max 1 W at 100 ohm" in src


def test_ls340_ranges_with_the_50_v_limit():
    mod = _h1_mod()
    assert mod.ls340_range_texts(1.0, 25.0)[:2] == ["R5 = 1 A (25 W)", "R4 = 316 mA (2.5 W)"]
    # Model 340 manual, Table 6-2 (p. 6-9): 2 A and 50 ohm give 50 W on range 5, 20 W on range 4
    assert mod.ls340_range_texts(2.0, 50.0)[:2] == ["R5 = 1 A (50 W)", "R4 = 632 mA (20 W)"]
    g = object.__new__(mod.CCRTempControlGUI)
    g.heat_dev = "LS340"
    g.heater_cfg = {"known": True, "amps": 2.0, "ohm": 50.0}
    assert "R4 = 632 mA (20 W)" in g._range_tooltip_text(1)


def test_a_failing_tooltip_text_is_quiet():
    mod = _h1_mod()
    tip = object.__new__(mod._ToolTip)
    tip._tip = None
    tip.text = lambda: 1 / 0
    assert tip._show() is None
