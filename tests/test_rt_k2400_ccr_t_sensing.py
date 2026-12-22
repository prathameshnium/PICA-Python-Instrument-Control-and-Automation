"""
Tests for pica/keithley/k2400/RT_K2400_CCR_T_Sensing_GUI.py (Issue #53 F).

Passive CCR cooldown with a Keithley 2400: the worker is run against fake
VISA sessions. No Tk window is created.

Runs under pytest or as plain python: python tests/test_rt_k2400_ccr_t_sensing.py
"""

import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import k2400_ccr_test_support as S  # noqa: E402

REL = "pica/keithley/k2400/RT_K2400_CCR_T_Sensing_GUI.py"
CTRL = "pica/keithley/k2400/RT_K2400_CCR_T_Control_GUI.py"
GUI = "K2400CCRSensingGUI"
HELPERS = ('TERMINAL_REAR = "Rear"', "class _ToolTip")   # header comment names the sibling
M = S.load(REL)


def _helpers(rel):
    gui = S.gui_part(rel)
    return gui[gui.index(HELPERS[0]):gui.index(HELPERS[1])]


def _run(guard=0, **k2400_kwargs):
    rig = S.Rig(M, GUI, k2400_kwargs=k2400_kwargs)
    cfg = S.sens_cfg(rig, M, "run_RT_K2400_CCR_Cool.csv", sense_mode="4-Wire",
                     wires=4, guard=M.GUARD_MODES[guard])
    msgs = rig.run(cfg)
    return rig, cfg, msgs


def test_k2400_helpers_match_the_heating_module():
    assert _helpers(REL) == _helpers(CTRL)


def test_no_delta_leftovers_and_k2400_shutdown():
    gui = S.gui_part(REL)
    for word in ("6221", "2182", "SOUR:DELT", "validate_keithley_idn",
                 "validate_delta_params", "read_keithley_delta_voltage", "keithley=keithley"):
        assert word not in gui, word
    assert "safe_shutdown_k2400(" in gui
    assert "value=TERMINAL_REAR" in gui and "value=SENSE_4WIRE" in gui


def test_passive_never_enables_heaters():
    gui = S.gui_part(REL)
    for forbidden in ("start_ramp(", "start_ramp_single(", ".handover(",
                      ".set_pid(", ".send_output_settings("):
        assert forbidden not in gui, forbidden


def test_worker_run_enforce_guard():
    rig, cfg, msgs = _run(guard=0)
    assert S.errors(msgs) == [], msgs
    n = rig.k2400.names()
    assert n.index("use_rear_terminals") < n.index("wires") < n.index("enable_source")
    assert n[-1] == "shutdown" and rig.k2400.adapter.closed
    w = rig.ls350.writes
    # passive: only RANGE n,0 / RAMP n,0,0 / MOUT n,0 (guard + shutdown) and *CLS
    for c in w:
        assert c == "*CLS" or c in ("RANGE 1,0", "RANGE 2,0", "RAMP 1,0,0", "RAMP 2,0,0",
                                    "MOUT 1,0", "MOUT 2,0"), c
    assert w.index("RANGE 1,0") < len(w) - 6      # guard at start, not only at shutdown

    rows = S.read_csv(cfg['filepath'])
    assert "Passive CCR |" in ",".join(rows[0])
    assert "K2400: Rear terminals, 4-Wire sensing" in ",".join(rows[0])
    assert rows[1][0] == "# Passive mode: Cooling"
    assert S.K2400_IDN in ",".join(rows[2])
    assert S.check_main_header(rows, S.DATA_COLUMNS_SENS) == 4
    data = rows[5:]
    assert len(data) == 3
    for r in data:
        assert math.isclose(float(r[7]), 1.0) and float(r[8]) == 1.0e-3
        assert r[-3:] == ["45.5000", "47.2500", "0"]
    S.check_companions(M, GUI, REL, cfg, 3, ("LS350", "LS340", "K2400"),
                       passive_mode="Cooling")


def test_worker_strict_read_only_guard_leaves_ls350_alone():
    rig, cfg, msgs = _run(guard=2)
    assert S.errors(msgs) == []
    assert [c for c in rig.ls350.writes if c != "*CLS"] == []
    assert rig.k2400.names()[-1] == "shutdown"


def test_worker_compliance_goes_to_note():
    rig, cfg, msgs = _run(compliance_tripped=True)
    data = S.read_csv(cfg['filepath'])[5:]
    assert all("k2400_compliance" in r[S.NOTE_SENS] for r in data)


def test_overflow_row_is_nan_not_dropped():
    rig, cfg, msgs = _run(voltage_value=9.9e37)
    data = S.read_csv(cfg['filepath'])[5:]
    assert len(data) == 3 and all(r[6] == "NaN" and r[7] == "NaN" for r in data)


def test_passive_mode_choice_reaches_the_header():
    assert M.PASSIVE_MODES == ("Cooling", "Natural warming")
    for mode in M.PASSIVE_MODES:
        rig = S.Rig(M, GUI)
        cfg = S.sens_cfg(rig, M, "run_mode.csv", sense_mode="4-Wire", wires=4,
                         passive_mode=mode)
        msgs = rig.run(cfg)
        assert S.errors(msgs) == [], msgs
        rows = S.read_csv(cfg['filepath'])
        assert "# Sample:" in ",".join(rows[0])
        assert rows[1] == [f"# Passive mode: {mode}"]


def test_swapped_address_is_never_written():
    rig, cfg, msgs = _run(idn=S.LS340_IDN)
    assert any("not a Keithley 2400" in e for e in S.errors(msgs))
    assert rig.k2400.names() == [] and rig.k2400.adapter.closed


def test_stop_rule_follows_the_passive_mode():
    S.check_stop_direction(M, GUI)


def test_ls340_dropout_keeps_the_run_going():
    rig = S.dropout_rig(M, GUI)
    cfg = S.sens_cfg(rig, M, "run_dropout.csv", sense_mode="4-Wire", wires=4)
    msgs = S.run_fast_recovery(M, rig, cfg)
    S.check_dropout_run(M, rig, cfg, S.DATA_COLUMNS_SENS, msgs)


if __name__ == "__main__":
    sys.exit(S.run_main(dict(globals())))
