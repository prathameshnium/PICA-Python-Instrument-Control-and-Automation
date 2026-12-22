"""
Tests for pica/keithley/k2400/RT_K2400_CCR_T_Control_GUI.py (Issue #53 E & F).

The LS350 + LS340 CCR COMMON BLOCK is covered by test_ccr_modules.py; here the
Keithley 2400 side and the I/O worker are run against fake VISA sessions.
No Tk window is created.

Runs under pytest or as plain python: python tests/test_rt_k2400_ccr_t_control.py
"""

import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import k2400_ccr_test_support as S  # noqa: E402

REL = "pica/keithley/k2400/RT_K2400_CCR_T_Control_GUI.py"
SIBLING = "pica/keithley/k2400/RT_K2400_L350_T_Control_GUI.py"
GUI = "K2400CCRTControlGUI"
M = S.load(REL)


def _run(**k2400_kwargs):
    rig = S.Rig(M, GUI, k2400_kwargs=k2400_kwargs)
    cfg = S.ctrl_cfg(rig, M, "run_RT_K2400_CCR_Heat.csv", sense_mode="4-Wire", wires=4)
    msgs = rig.run(cfg)
    return rig, cfg, msgs


def test_no_delta_leftovers_and_k2400_shutdown():
    gui = S.gui_part(REL)
    for word in ("6221", "2182", "SOUR:DELT", "validate_keithley_idn",
                 "validate_delta_params", "read_keithley_delta_voltage", "keithley=keithley"):
        assert word not in gui, word
    assert "safe_shutdown_k2400(" in gui and "safe_shutdown(" in gui
    assert "value=TERMINAL_REAR" in gui and "value=SENSE_4WIRE" in gui


def test_idn_and_limits():
    M.validate_k2400_idn(S.K2400_IDN)
    M.validate_k2400_idn("KEITHLEY INSTRUMENTS INC.,MODEL 2410,1,C33")
    for bad in (S.LS350_IDN, S.LS340_IDN, S.K2182_IDN,
                "KEITHLEY INSTRUMENTS INC.,MODEL 6221,1,D04", ""):
        try:
            M.validate_k2400_idn(bad)
        except RuntimeError as e:
            assert "2400" in str(e)
        else:
            raise AssertionError(f"accepted {bad!r}")
    M.validate_k2400_params(1.0, 10.0)
    M.validate_k2400_params(-1050.0, 21.0)
    M.validate_k2400_params(105.0, 210.0)
    for cur, comp in ((0.0, 10.0), (1051.0, 10.0), (1.0, 0.0), (1.0, 211.0), (math.nan, 1.0),
                      (-1050.0, 210.0), (106.0, 21.1), (1.0, 1e-4)):
        try:
            M.validate_k2400_params(cur, comp)
        except ValueError:
            pass
        else:
            raise AssertionError(f"accepted {(cur, comp)}")


def test_setup_matches_sibling_order_front_2wire():
    k = S.FakeK2400()
    M.setup_k2400(k, 0.5, 20.0, terminals="Front", wires=2)
    n = k.names()
    assert n[0] == "reset"
    assert n.index("use_front_terminals") < n.index("wires") < n.index("enable_source")
    assert n.index("measure_voltage") < n.index("compliance_voltage")
    assert n[-1] == "enable_source"
    assert ("set", "wires", 2) in k.events
    assert ("set", "source_current", 0.5e-3) in k.events
    for bad in (dict(terminals="Side"), dict(wires=3)):
        k = S.FakeK2400()
        try:
            M.setup_k2400(k, 1.0, 10.0, **bad)
        except ValueError:
            assert "enable_source" not in k.names()
        else:
            raise AssertionError(bad)


def test_setup_helper_is_the_sibling_code():
    sib = S.read_text(SIBLING)
    for line in ("self.k2400.measure_voltage()",
                 "self.k2400.source_current_range = rng if rng > 0 else 1e-6",
                 "if wires in (4, \"4\", SENSE_4WIRE):"):
        assert line in sib
        assert line.replace("self.", "") in S.gui_part(REL)


def test_overflow_reads_as_nan():
    assert math.isnan(M.read_k2400_voltage(S.FakeK2400(voltage_value=9.9e37)))
    assert M.read_k2400_voltage(S.FakeK2400(voltage_value=[0.25, 1.0])) == 0.25


def test_worker_run_header_columns_and_shutdown():
    rig, cfg, msgs = _run()
    assert S.errors(msgs) == [], msgs
    n = rig.k2400.names()
    # terminals and 4-wire sensing are set before the output is enabled
    assert n.index("use_rear_terminals") < n.index("wires") < n.index("enable_source")
    assert ("set", "wires", 4) in rig.k2400.events
    # safe shutdown: 2400 output off and closed; both LS350 heaters off
    assert n[-1] == "shutdown" and rig.k2400.adapter.closed
    w = rig.ls350.writes
    assert "RANGE 1,0" in w[-12:] and "RANGE 2,0" in w[-12:]
    assert rig.ls350.closed and rig.ls340.closed
    for inst in (rig.ls350, rig.ls340):
        assert not any(c.upper().startswith("*RST") for c in inst.writes)
    assert not any(c.startswith(("RANGE 1", "SETP", "PID")) for c in rig.ls340.writes)

    rows = S.read_csv(cfg['filepath'])
    assert "K2400: Rear terminals, 4-Wire sensing" in ",".join(rows[0])
    idn_line = ",".join(rows[1])
    assert S.K2400_IDN in idn_line and S.LS340_IDN in idn_line
    assert '"' not in S.read_raw(cfg['filepath']).split("Timestamp", 1)[0]   # not csv-quoted
    assert S.check_main_header(rows, S.DATA_COLUMNS_CTRL) == 3
    data = rows[4:]
    assert len(data) == 3
    for r in data:
        assert float(r[6]) == 1.0e-3 and math.isclose(float(r[7]), 1.0)
        assert float(r[8]) == 1.0e-3
        assert r[-3:] == ["45.5000", "47.2500", "0"]
    diag, meta = S.check_companions(M, GUI, REL, cfg, 3, ("LS350", "LS340", "K2400"))
    assert meta["end_status"] == "stopped by user"
    assert meta["parameters"]["rate_applied"] == 1.0


def test_worker_front_2wire_in_header():
    rig = S.Rig(M, GUI)
    cfg = S.ctrl_cfg(rig, M, "front_RT_K2400_CCR_Heat.csv", terminals="Front",
                     sense_mode="2-Wire", wires=2)
    msgs = rig.run(cfg)
    assert S.errors(msgs) == []
    assert "use_front_terminals" in rig.k2400.names()
    assert ("set", "wires", 2) in rig.k2400.events
    assert "K2400: Front terminals, 2-Wire sensing" in ",".join(S.read_csv(cfg['filepath'])[0])


def test_worker_tags_compliance_in_event_column():
    rig, cfg, msgs = _run(compliance_tripped=True)
    data = S.read_csv(cfg['filepath'])[4:]
    assert all("k2400_compliance" in r[S.EVENT_CTRL] for r in data)
    assert any("compliance tripped" in str(p) for k, p in msgs if k == "log")


def test_swapped_address_is_never_written():
    rig, cfg, msgs = _run(idn=S.LS350_IDN)
    assert any("not a Keithley 2400" in e for e in S.errors(msgs))
    assert rig.k2400.names() == [] and rig.k2400.adapter.closed
    assert not os.path.exists(cfg['filepath'])
    assert "RANGE 1,0" in rig.ls350.writes and "RANGE 2,0" in rig.ls350.writes


def test_shutdown_falls_back_to_output_off():
    rig, cfg, msgs = _run(fail_shutdown=True)
    assert ("write", "OUTPUT OFF") in rig.k2400.events
    assert rig.k2400.adapter.closed
    assert "RANGE 1,0" in rig.ls350.writes and "RANGE 2,0" in rig.ls350.writes


def test_safe_shutdown_k2400_reports_but_never_raises():
    class Dead(S.FakeK2400):
        def write(self, cmd):
            raise RuntimeError("bus error")
    k = Dead(fail_shutdown=True)
    probs = M.safe_shutdown_k2400(k2400=k)
    assert probs and "OUTPUT OFF failed" in probs[0] and k.adapter.closed
    assert M.safe_shutdown_k2400() == []



def test_ls340_dropout_keeps_the_run_going():
    rig = S.dropout_rig(M, GUI)
    cfg = S.ctrl_cfg(rig, M, "run_dropout.csv", sense_mode="4-Wire", wires=4)
    msgs = S.run_fast_recovery(M, rig, cfg)
    S.check_dropout_run(M, rig, cfg, S.DATA_COLUMNS_CTRL, msgs)
    assert rig.k2400.names()[-1] == "shutdown"


if __name__ == "__main__":
    sys.exit(S.run_main(dict(globals())))
