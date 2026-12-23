"""
Tests for pica/keithley/k2400_2182/RT_K2400_K2182_CCR_T_Control_GUI.py
(Issue #53 E & F).

The 2400 sources the current and the 2182A reads the voltage, as in
RT_K2400_K2182_T_Control_GUI.py. The worker is run against fake VISA
sessions. No Tk window is created.

Runs under pytest or as plain python:
    python tests/test_rt_k2400_k2182_ccr_t_control.py
"""

import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import k2400_ccr_test_support as S  # noqa: E402

REL = "pica/keithley/k2400_2182/RT_K2400_K2182_CCR_T_Control_GUI.py"
SIBLING = "pica/keithley/k2400_2182/RT_K2400_K2182_T_Control_GUI.py"
GUI = "K2400K2182CCRTControlGUI"
M = S.load(REL)


def _run(k2400_kwargs=None, k2182_kwargs=None):
    rig = S.Rig(M, GUI, k2182=True, k2400_kwargs=k2400_kwargs, k2182_kwargs=k2182_kwargs)
    cfg = S.ctrl_cfg(rig, M, "run_RT_K2400_K2182_CCR_Heat.csv", k2182_visa=S.ADDR_K2182)
    msgs = rig.run(cfg)
    return rig, cfg, msgs


def test_no_delta_leftovers_and_k2400_shutdown():
    gui = S.gui_part(REL)
    for word in ("6221", "SOUR:DELT", "validate_keithley_idn", "validate_delta_params",
                 "read_keithley_delta_voltage", "keithley=keithley", "sense_mode"):
        assert word not in gui, word
    assert "safe_shutdown_k2400(" in gui and "value=TERMINAL_REAR" in gui


def test_k2182_read_sequence_is_the_sibling_code():
    sib = S.read_text(SIBLING)
    gui = S.gui_part(REL)
    for line in ('write("*RST")',
                 'query("*OPC?")',
                 'write("*CLS")',
                 'write(":INIT:CONT OFF; :ABOR")',
                 'write(":SENS:FUNC \'VOLT:DC\'")',
                 'write(":SENS:CHAN 1")',
                 'write(":SENS:VOLT:CHAN1:RANG:AUTO ON")',
                 'write(":FORM:ELEM READ")',
                 'write(":TRIG:SOUR IMM")',
                 'write(":TRIG:COUN 1")',
                 'write(":TRIG:DEL 0.1")',
                 'write(":SAMP:COUN 2")',
                 'write(":TRAC:CLE")',
                 'query_ascii_values(":READ?")',
                 ':SYST:ERR?'):
        assert line in sib and line in gui, line
    assert "wait_for_srq" not in gui
    assert "assert_trigger" not in gui
    assert "timeout = 30000" in gui


def test_setup_is_terminals_only_and_output_last():
    k = S.FakeK2400()
    M.setup_k2400(k, 2.0, 5.0, terminals="Front")
    n = k.names()
    assert n[0] == "reset" and n[-1] == "enable_source"
    assert n.index("use_front_terminals") < n.index("enable_source")
    assert "wires" not in n
    # 0.1 PLC voltage function, only so that :READ? refreshes TRIP?
    assert n.index("measure_voltage") < n.index("compliance_voltage")
    M.validate_k2182_idn(S.K2182_IDN)
    M.validate_k2182_idn("KEITHLEY INSTRUMENTS INC.,MODEL 2182,1234567,A01")
    try:
        M.validate_k2182_idn(S.K2400_IDN)
    except RuntimeError as exc:
        assert "Keithley 2182/2182A nanovoltmeter" in str(exc)
    else:
        raise AssertionError("2400 accepted as 2182/2182A")


def test_worker_run_header_columns_and_shutdown():
    rig, cfg, msgs = _run()
    assert S.errors(msgs) == [], msgs
    n = rig.k2400.names()
    assert n.index("use_rear_terminals") < n.index("enable_source")
    assert n[-1] == "shutdown" and rig.k2400.adapter.closed
    # 2182/2182A: polled :READ? setup (no SRQ), reset + close at shutdown
    w = rig.k2182.writes
    assert rig.k2182.timeout == 30000
    assert w[:13] == [
        "*RST", "*CLS", ":INIT:CONT OFF; :ABOR", ":SENS:FUNC 'VOLT:DC'",
        ":SENS:CHAN 1", ":SENS:VOLT:CHAN1:RANG:AUTO ON", ":FORM:ELEM READ",
        ":TRIG:SOUR IMM", ":TRIG:COUN 1", ":TRIG:DEL 0.1", ":SAMP:COUN 2",
        ":SENS:VOLT:CHAN1:DFIL:TCON REP", ":SENS:VOLT:CHAN1:DFIL:WIND 0",
    ], w
    assert "*OPC?" in rig.k2182.queries
    assert ":READ?" in rig.k2182.queries
    assert ":TRAC:CLE" in w
    assert w[-1] == "*rst" and rig.k2182.closed
    assert "<GET>" not in w and "<SRQ>" not in w
    assert "RANGE 1,0" in rig.ls350.writes[-12:] and "RANGE 2,0" in rig.ls350.writes[-12:]

    rows = S.read_csv(cfg['filepath'])
    assert "K2400: Rear terminals (voltage from K2182A)" in ",".join(rows[0])
    assert S.K2400_IDN in ",".join(rows[1]) and S.K2182_IDN in ",".join(rows[1])
    assert S.check_main_header(rows, S.DATA_COLUMNS_CTRL) == 3
    data = rows[4:]
    assert len(data) == 3
    for r in data:
        assert float(r[6]) == 2.0e-3 and math.isclose(float(r[7]), 2.0)
        assert r[-3:] == ["45.5000", "47.2500", "0"]
    S.check_companions(M, GUI, REL, cfg, 3, ("LS350", "LS340", "K2400", "K2182A"))


def test_wrong_2182_address_stops_before_any_write():
    rig, cfg, msgs = _run(k2182_kwargs={"idn": S.LS350_IDN})
    assert any("not a Keithley 2182/2182A" in e for e in S.errors(msgs))
    assert rig.k2182.writes == [] and rig.k2182.closed
    assert "enable_source" not in rig.k2400.names()
    assert rig.k2400.names()[-1] == "shutdown"       # safe shutdown still ran


def test_compliance_tagged_in_event_column():
    rig, cfg, msgs = _run(k2400_kwargs={"compliance_tripped": True})
    assert all("k2400_compliance" in r[S.EVENT_CTRL] for r in S.read_csv(cfg['filepath'])[4:])



def test_ls340_dropout_keeps_the_run_going():
    rig = S.dropout_rig(M, GUI, k2182=True)
    cfg = S.ctrl_cfg(rig, M, "run_dropout.csv", k2182_visa=S.ADDR_K2182)
    msgs = S.run_fast_recovery(M, rig, cfg)
    S.check_dropout_run(M, rig, cfg, S.DATA_COLUMNS_CTRL, msgs)


if __name__ == "__main__":
    sys.exit(S.run_main(dict(globals())))
