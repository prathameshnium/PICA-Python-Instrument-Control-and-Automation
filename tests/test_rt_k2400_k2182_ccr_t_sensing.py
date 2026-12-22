"""
Tests for pica/keithley/k2400_2182/RT_K2400_K2182_CCR_T_Sensing_GUI.py
(Issue #53 F).

Passive CCR cooldown with a Keithley 2400 current source and a 2182A
nanovoltmeter. The worker is run against fake VISA sessions. No Tk window is
created.

Runs under pytest or as plain python:
    python tests/test_rt_k2400_k2182_ccr_t_sensing.py
"""

import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import k2400_ccr_test_support as S  # noqa: E402

REL = "pica/keithley/k2400_2182/RT_K2400_K2182_CCR_T_Sensing_GUI.py"
CTRL = "pica/keithley/k2400_2182/RT_K2400_K2182_CCR_T_Control_GUI.py"
GUI = "K2400K2182CCRSensingGUI"
HELPERS = ('TERMINAL_REAR = "Rear"', "class _ToolTip")   # header comment names the sibling
M = S.load(REL)


def _helpers(rel):
    gui = S.gui_part(rel)
    return gui[gui.index(HELPERS[0]):gui.index(HELPERS[1])]


def _run(guard=0, k2400_kwargs=None, k2182_kwargs=None):
    rig = S.Rig(M, GUI, k2182=True, k2400_kwargs=k2400_kwargs, k2182_kwargs=k2182_kwargs)
    cfg = S.sens_cfg(rig, M, "run_RT_K2400_K2182_CCR_Cool.csv",
                     k2182_visa=S.ADDR_K2182, guard=M.GUARD_MODES[guard])
    msgs = rig.run(cfg)
    return rig, cfg, msgs


def test_helpers_match_the_heating_module():
    assert _helpers(REL) == _helpers(CTRL)


def test_no_delta_leftovers_and_passive():
    gui = S.gui_part(REL)
    for word in ("6221", "SOUR:DELT", "validate_keithley_idn", "keithley=keithley",
                 "start_ramp(", ".handover(", ".set_pid(", ".send_output_settings("):
        assert word not in gui, word
    assert "safe_shutdown_k2400(" in gui


def test_worker_run_enforce_guard():
    rig, cfg, msgs = _run()
    assert S.errors(msgs) == [], msgs
    assert rig.k2400.names()[-1] == "shutdown" and rig.k2400.adapter.closed
    assert rig.k2182.timeout == 15000
    assert "*OPC?" in rig.k2182.queries and ":READ?" in rig.k2182.queries
    assert "<GET>" not in rig.k2182.writes and "<SRQ>" not in rig.k2182.writes
    assert rig.k2182.writes[-1] == "*rst" and rig.k2182.closed
    for c in rig.ls350.writes:
        assert c == "*CLS" or c.startswith(("RANGE 1,0", "RANGE 2,0", "RAMP", "MOUT")), c
        assert not c.startswith("RAMP") or c.endswith(",0,0")

    rows = S.read_csv(cfg['filepath'])
    assert "K2400: Rear terminals (voltage from K2182A)" in ",".join(rows[0])
    assert rows[1][0] == "# Passive mode: Cooling"
    assert S.K2182_IDN in ",".join(rows[2])
    assert S.check_main_header(rows, S.DATA_COLUMNS_SENS) == 4
    data = rows[5:]
    assert len(data) == 3
    assert all(math.isclose(float(r[7]), 2.0) for r in data)
    assert all(r[-3:] == ["45.5000", "47.2500", "0"] for r in data)
    S.check_companions(M, GUI, REL, cfg, 3, ("LS350", "LS340", "K2400", "K2182A"),
                       passive_mode="Cooling")


def test_passive_mode_choice_reaches_the_header():
    assert M.PASSIVE_MODES == ("Cooling", "Natural warming")
    for mode in M.PASSIVE_MODES:
        rig = S.Rig(M, GUI, k2182=True)
        cfg = S.sens_cfg(rig, M, "run_mode.csv", k2182_visa=S.ADDR_K2182, passive_mode=mode)
        msgs = rig.run(cfg)
        assert S.errors(msgs) == [], msgs
        rows = S.read_csv(cfg['filepath'])
        assert "# Sample:" in ",".join(rows[0])
        assert rows[1] == [f"# Passive mode: {mode}"]


def test_empty_2182_trace_logs_a_nan_row():
    rig, cfg, msgs = _run(k2182_kwargs={"volts": ()})   # empty trace -> NaN row, kept
    data = S.read_csv(cfg['filepath'])[5:]
    assert len(data) == 3 and all(r[6] == "NaN" for r in data)


def test_overflow_2182_reading_returns_nan():
    rig, cfg, msgs = _run(k2182_kwargs={"volts": (9.91e37, 9.91e37)})
    data = S.read_csv(cfg['filepath'])[5:]
    assert len(data) == 3 and all(r[6] == "NaN" for r in data)


def test_stop_rule_follows_the_passive_mode():
    S.check_stop_direction(M, GUI, k2182=True)


def test_ls340_dropout_keeps_the_run_going():
    rig = S.dropout_rig(M, GUI, k2182=True)
    cfg = S.sens_cfg(rig, M, "run_dropout.csv", k2182_visa=S.ADDR_K2182)
    msgs = S.run_fast_recovery(M, rig, cfg)
    S.check_dropout_run(M, rig, cfg, S.DATA_COLUMNS_SENS, msgs)


if __name__ == "__main__":
    sys.exit(S.run_main(dict(globals())))
