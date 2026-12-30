"""Tests of two heater options (smooth zone change + ramp-before-range on off
output) and Stage 6a (match Out 1 P and MOUT to the read-back LS350 current
limit), across all 10 CCR heating programs.

All tests run headless with fake tkinter and simulated Lake Shore controllers
using the lab reply formats from section 0 (\\r\\n terminators, signs, leading
zeros, and the one-input-per-output rule). The 1/6 gain factor lives ONLY in
this test's simulated LS350, never in any program.
"""

import math
import os
import sys
import types
from collections import defaultdict
from unittest import mock

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ccr_dielectric_test_support as _diel_sup  # noqa: E402
import parameter_api_test_support as sup  # noqa: E402
import step_freq_ccr_test_support as _step_sup  # noqa: E402
import test_ccr_dead_bus_shutdown as _dead_bus  # noqa: E402

_T_CONTROL = "pica/lakeshore/T_Control_L350_L340_CCR_GUI.py"
_KEITHLEY_HEATING = [r for r in _dead_bus.KEITHLEY if "T_Control" in r]
_TSCAN_HEATING = [
    "pica/keysight/Temprature_Scan_CCR_E4980A_GUI.py",
    "pica/novocontrol/Temprature_Scan_CCR_AlphaAN_GUI.py",
]
_STEP_HEATING = [
    "pica/keysight/Step_Frequency_Scan_CCR_E4980A_GUI.py",
    "pica/novocontrol/Step_Frequency_Scan_CCR_AlphaAN_GUI.py",
]
ALL_10_HEATING = [_T_CONTROL] + _KEITHLEY_HEATING + _TSCAN_HEATING + _STEP_HEATING
ALL_18_CCR = list(sup.CCR_FILES)


class _PopupRecorder:
    def __init__(self, sink):
        self.sink = sink

    def showerror(self, title, msg):
        self.sink.append(("error", title, msg))

    def showwarning(self, title, msg):
        self.sink.append(("warning", title, msg))

    def showinfo(self, title, msg):
        self.sink.append(("info", title, msg))

    def askyesno(self, title, msg):
        self.sink.append(("askyesno", title, msg))
        return False


class LabSimLS350:
    """Simulated Lake Shore 350 with real section-0 reply formatting, the lab
    one-input rule, and the measured heater equation (1/6 in TEST only):
        heater % = clamp((1/6) * P * (SP - T) + integral_pct + MOUT, 0, 100)
    with integral_pct kept in % when P changes.
    """

    def __init__(
        self,
        *,
        temps=None,
        htrset1="1,2,+0.100,1",
        htrset2="1,0,+1.732,1",
        integral_pct=22.0,
        sp_override=None,
        htr_faults=None,
        fail_writes=None,
    ):
        self.temps = list(temps) if temps is not None else [10.0, 19.0]
        self.t_idx = 0
        self.htrset = {1: htrset1, 2: htrset2}
        self.integral_pct = {1: float(integral_pct), 2: 0.0}
        self.sp_override = sp_override
        self.htr_faults = list(htr_faults or [])
        self.fail_writes = list(fail_writes or [])

        self.pid = {1: (30.0, 10.0, 0.0), 2: (10.0, 2.0, 0.0)}
        self.mout = {1: 0.0, 2: 0.0}
        self.rng = {1: 0, 2: 0}
        self.outmode = {1: (1, 1, 0), 2: (1, 0, 0), 3: (0, 0, 0), 4: (0, 0, 0)}
        self.setp = {1: float(self.temps[0]), 2: float(self.temps[0])}
        self.ramp = {1: (0, 0.0), 2: (0, 0.0)}
        self.tlimit = {"A": 315, "B": 0, "C": 0, "D": 0}

        self.writes = []
        self.queries = []
        self.clears = 0
        self.htr_history = []
        self.timeout = 5000
        self.read_termination = "\n"
        self.write_termination = "\n"

    def current_t(self):
        return float(self.temps[min(self.t_idx, len(self.temps) - 1)])

    def advance_t(self):
        if self.t_idx < len(self.temps) - 1:
            self.t_idx += 1

    def heater_pct(self, out):
        out = int(out)
        if self.rng.get(out, 0) <= 0:
            return 0.0
        p = self.pid[out][0]
        sp = float(self.sp_override) if self.sp_override is not None else self.setp[out]
        err = sp - self.current_t()
        raw = (1.0 / 6.0) * p * err + self.integral_pct.get(out, 0.0) + self.mout[out]
        return max(0.0, min(100.0, raw))

    def clear(self):
        self.clears += 1

    def close(self):
        pass

    def write(self, cmd):
        cmd = str(cmd).strip()
        self.writes.append(cmd)
        # Never two heaters on at the same time in single-output runs
        for idx, (prefix, exc) in enumerate(self.fail_writes):
            if cmd.startswith(prefix):
                self.fail_writes.pop(idx)
                raise exc
        head, _, rest = cmd.partition(" ")
        parts = [p.strip() for p in rest.split(",")] if rest else []
        if head == "PID" and len(parts) == 4:
            out = int(parts[0])
            self.pid[out] = (float(parts[1]), float(parts[2]), float(parts[3]))
            self.htr_history.append(("PID", out, self.heater_pct(out)))
        elif head == "MOUT" and len(parts) == 2:
            out = int(parts[0])
            self.mout[out] = float(parts[1])
            self.htr_history.append(("MOUT", out, self.heater_pct(out)))
        elif head == "RANGE" and len(parts) == 2:
            out, r = int(parts[0]), int(parts[1])
            self.rng[out] = r
            self.htr_history.append(("RANGE", out, self.heater_pct(out)))
        elif head == "OUTMODE" and len(parts) == 4:
            out, mode, inp, pwr = int(parts[0]), int(parts[1]), int(parts[2]), int(parts[3])
            self.outmode[out] = (mode, inp, pwr)
            # Lab LS350 rule: giving an input to one output takes it from the other and sets its range to 0.
            if out in (1, 2) and inp > 0:
                other = 2 if out == 1 else 1
                om = self.outmode[other]
                if om[1] == inp:
                    self.outmode[other] = (om[0], 0, om[2])
                    self.rng[other] = 0
        elif head == "SETP" and len(parts) == 2:
            self.setp[int(parts[0])] = float(parts[1])
        elif head == "RAMP" and len(parts) == 3:
            self.ramp[int(parts[0])] = (int(parts[1]), float(parts[2]))
        elif head == "TLIMIT" and len(parts) == 2:
            self.tlimit[parts[0].upper()] = int(float(parts[1]))
        elif head == "HTRSET" and len(parts) == 5:
            out = int(parts[0])
            self.htrset[out] = f"{parts[1]},{parts[2]},+{float(parts[3]):.3f},{parts[4]}"

    def query(self, cmd):
        cmd = str(cmd).strip()
        self.queries.append(cmd)
        if cmd == "*IDN?":
            return "LSCI,MODEL350,LSA2503,1.7\r\n"
        if cmd.startswith("KRDG?"):
            t = self.current_t()
            return f"{t:+08.3f}\r\n"
        if cmd.startswith("RDGST?"):
            return "000\r\n"
        if cmd.startswith("INTYPE?"):
            return "3,1,0,0,1,1\r\n"
        if cmd.startswith("INCRV?"):
            return "21\r\n"
        if cmd.startswith("CRVHDR?"):
            return "CX-1050-CU     ,X12345    ,4,+325.000,1\r\n"
        if cmd.startswith("TLIMIT?"):
            ch = cmd.split()[-1].upper()
            return f"+{self.tlimit.get(ch, 0):04d}\r\n"
        if cmd.startswith("HTRSET?"):
            out = int(cmd.split()[-1])
            return self.htrset[out] + "\r\n"
        if cmd.startswith("OUTMODE?"):
            out = int(cmd.split()[-1])
            m, i, p = self.outmode[out]
            return f"{m},{i},{p}\r\n"
        if cmd.startswith("RANGE?"):
            out = int(cmd.split()[-1])
            return f"{self.rng[out]}\r\n"
        if cmd.startswith("HTR?"):
            out = int(cmd.split()[-1])
            if self.htr_faults:
                nxt = self.htr_faults.pop(0)
                if isinstance(nxt, Exception):
                    raise nxt
                if nxt is not None:
                    return nxt
            return f"{self.heater_pct(out):+06.1f}\r\n"
        if cmd.startswith("MOUT?"):
            out = int(cmd.split()[-1])
            return f"{self.mout[out]:+07.2f}\r\n"
        if cmd.startswith("PID?"):
            out = int(cmd.split()[-1])
            p, i, d = self.pid[out]
            return f"{p:+07.1f},{i:+07.1f},{d:+06.1f}\r\n"
        if cmd.startswith("SETP?"):
            out = int(cmd.split()[-1])
            sp = float(self.sp_override) if self.sp_override is not None else self.setp[out]
            return f"{sp:+08.3f}\r\n"
        if cmd.startswith("RAMP?"):
            out = int(cmd.split()[-1])
            on, rt = self.ramp[out]
            return f"{on},{rt:+06.3f}\r\n"
        if cmd.startswith("HTRST?"):
            return "0\r\n"
        raise RuntimeError(f"Unexpected LS350 query: {cmd}")


def _two_zone_p_drop(p1=15.0, p2=0.5, m1=10.0, m2=10.0, r1=5, r2=5):
    """Two Out-1 zones split at 18 K."""
    return [
        (18.0, 1, (p1, 4.0, 0.0, m1, r1), (10.0, 2.0, 0.0, 0.0, 5)),
        (300.0, 1, (p2, 4.0, 0.0, m2, r2), (10.0, 2.0, 0.0, 0.0, 5)),
    ]


# =============================================================================
# Stage 5: Common block & unit tests (MOUT bleed, HTR? validation, smooth logic)
# =============================================================================

def test_no_hardcoded_one_sixth_in_programs():
    """Lab gain factor 1/6 is measured on one unit and must live in tests only."""
    for rel in ALL_18_CCR:
        src = sup.read_text(rel)
        assert "1 / 6" not in src and "1/6" not in src and "1.0 / 6.0" not in src, rel


def test_mout_bleed_extended_down_and_up_and_default_zero():
    mod = sup.load_with_fake_tk(_T_CONTROL)
    # Default end=0 keeps exact legacy behavior
    st = mod.HandoverState()
    st.active_mout[1] = 30.0
    mod.start_mout_bleed(st, 1, 30.0, now=0.0)
    assert mod.mout_bleed_target(st, 1) == 0.0
    assert mod.mout_bleed_due(st, now=300.0) == [(1, 15.0)]
    assert mod.mout_bleed_due(st, now=601.0) == [(1, 0.0)]
    assert mod.mout_bleed_reached(st, 1, 0.0)

    # Ramp DOWN from 48.67 % to 10.0 % over MOUT_BLEED_S
    st2 = mod.HandoverState()
    st2.active_mout[1] = 48.67
    mod.start_mout_bleed(st2, 1, 48.67, now=0.0, end=10.0)
    assert mod.mout_bleed_target(st2, 1) == 10.0
    assert mod.mout_bleed_due(st2, now=0.0) == []
    assert mod.mout_bleed_due(st2, now=5.0) == []  # < 0.5 % step
    mid = mod.mout_bleed_due(st2, now=300.0)
    assert len(mid) == 1 and math.isclose(mid[0][1], 29.34, abs_tol=0.02)
    assert not mod.mout_bleed_reached(st2, 1, mid[0][1])
    end_due = mod.mout_bleed_due(st2, now=mod.MOUT_BLEED_S + 1.0)
    assert end_due == [(1, 10.0)]
    assert mod.mout_bleed_reached(st2, 1, 10.0)

    # Ramp UP from 0.0 % to 10.0 % (when P went up and MOUT dropped below zone MOUT)
    st3 = mod.HandoverState()
    st3.active_mout[1] = 0.0
    mod.start_mout_bleed(st3, 1, 0.0, now=0.0, end=10.0)
    assert 1 in st3.mout_bleed
    assert mod.mout_bleed_due(st3, now=300.0) == [(1, 5.0)]
    assert not mod.mout_bleed_reached(st3, 1, 5.0)
    assert mod.mout_bleed_due(st3, now=mod.MOUT_BLEED_S + 1.0) == [(1, 10.0)]
    assert mod.mout_bleed_reached(st3, 1, 10.0)

    # Equal seed and end is a no-op
    mod.start_mout_bleed(st3, 1, 10.0, now=0.0, end=10.0)
    assert 1 not in st3.mout_bleed


def test_read_heater_output_checked_validates_clears_and_retries():
    mod = sup.load_with_fake_tk(_T_CONTROL)

    # 1. Valid lab reply '+072.3\r\n'
    sim = LabSimLS350(temps=[18.0], sp_override=34.0, integral_pct=22.0)
    sim.rng[1], sim.pid[1], sim.mout[1] = 5, (15.0, 4.0, 0.0), 10.0
    ctl = mod.LS350Control()
    ctl.lakeshore = sim
    ctl._sleep = lambda _s: None
    assert math.isclose(mod.read_heater_output_checked(ctl, 1), 72.0, abs_tol=0.1)
    assert sim.clears == 0

    # 2. Foreign reply once -> clears and retries -> succeeds
    for bad in ("LSCI,MODEL350,LSA2503,1.7\r\n", "+105.0\r\n", "-001.0\r\n", "1,2\r\n", "\r\n"):
        sim2 = LabSimLS350(temps=[18.0], sp_override=34.0, integral_pct=22.0, htr_faults=[bad])
        sim2.rng[1], sim2.pid[1], sim2.mout[1] = 5, (15.0, 4.0, 0.0), 10.0
        ctl2 = mod.LS350Control()
        ctl2.lakeshore = sim2
        ctl2._sleep = lambda _s: None
        val = mod.read_heater_output_checked(ctl2, 1)
        assert math.isclose(val, 72.0, abs_tol=0.1), bad
        assert sim2.clears == 1, bad

    # 3. Bad reply twice -> raises ValueError after clear + retry
    sim3 = LabSimLS350(htr_faults=["+150.0\r\n", "+150.0\r\n"])
    ctl3 = mod.LS350Control()
    ctl3.lakeshore = sim3
    ctl3._sleep = lambda _s: None
    with pytest.raises(ValueError):
        mod.read_heater_output_checked(ctl3, 1)
    assert sim3.clears == 1


def test_stage5_smooth_zone_core_scenarios():
    """Tests P drop (15->0.5 at e=16 K), P rise (0.5->15), saturation at 100 %,
    MOUT clamp at 0 %, failed HTR? at u0 and u1, retry after lost MOUT write,
    and second zone change mid-ramp."""
    mod = sup.load_with_fake_tk(_T_CONTROL)

    # --- 1. P 15 -> 0.5 at error 16 K: output stays within < 2 pts (vs ~38.7 pts off)
    sim = LabSimLS350(temps=[18.0], sp_override=34.0, integral_pct=22.0)
    sim.rng[1], sim.pid[1], sim.mout[1] = 5, (15.0, 4.0, 0.0), 10.0
    ctl = mod.LS350Control()
    ctl.lakeshore = sim
    sleeps = []
    ctl._sleep = sleeps.append
    st = mod.HandoverState(active_zone=0, active_output=1, active_range={1: 5, 2: 0}, active_mout={1: 10.0, 2: 0.0})
    logs = []
    u_before = sim.heater_pct(1)
    m_sent, m_end = mod.apply_zone_output_smooth(ctl, st, {}, 1, 0.5, 4.0, 0.0, 10.0, 5, False, logs.append)
    u_after = sim.heater_pct(1)
    assert math.isclose(u_before, 72.0, abs_tol=0.1)
    assert abs(u_after - u_before) < 2.0, (u_before, u_after)
    assert math.isclose(m_sent, 48.7, abs_tol=0.2) and m_end == 10.0
    assert mod.SMOOTH_ZONE_WAIT_S in sleeps
    assert not any("could not be carried over fully" in m for m in logs)
    # Check order: HTR? 1 before PID, PID before second HTR? 1, MOUT last
    assert sim.writes[0] == "PID 1,0.5,4,0"
    assert sim.writes[1].startswith("MOUT 1,")

    # Compare with box OFF (send_output_settings directly): ~38.7 point drop
    sim_off = LabSimLS350(temps=[18.0], sp_override=34.0, integral_pct=22.0)
    sim_off.rng[1], sim_off.pid[1], sim_off.mout[1] = 5, (15.0, 4.0, 0.0), 10.0
    ctl_off = mod.LS350Control()
    ctl_off.lakeshore = sim_off
    ctl_off._sleep = lambda _s: None
    u_before_off = sim_off.heater_pct(1)
    ctl_off.send_output_settings(1, 0.5, 4.0, 0.0, 10.0, 5)
    u_after_off = sim_off.heater_pct(1)
    assert abs((u_before_off - u_after_off) - 38.67) < 1.0

    # --- 2. P going UP (0.5 -> 15 at e=10 K, MOUT=40 %): output stays steady, MOUT drops & ramps UP to 20 %
    sim_up = LabSimLS350(temps=[18.0], sp_override=28.0, integral_pct=10.0)
    sim_up.rng[1], sim_up.pid[1], sim_up.mout[1] = 5, (0.5, 4.0, 0.0), 40.0
    ctl_up = mod.LS350Control()
    ctl_up.lakeshore = sim_up
    ctl_up._sleep = lambda _s: None
    st_up = mod.HandoverState(active_zone=0, active_output=1, active_range={1: 5, 2: 0}, active_mout={1: 40.0, 2: 0.0})
    logs_up = []
    u0_up = sim_up.heater_pct(1)
    m_sent_up, m_end_up = mod.apply_zone_output_smooth(ctl_up, st_up, {}, 1, 15.0, 4.0, 0.0, 20.0, 5, False, logs_up.append)
    u1_up = sim_up.heater_pct(1)
    assert abs(u1_up - u0_up) < 2.0
    assert m_sent_up < 20.0 and m_end_up == 20.0
    assert not any("could not be carried over fully" in m for m in logs_up)

    # --- 3. P going UP with small MOUT -> clamped at 0 %, logs warning
    sim_cl = LabSimLS350(temps=[18.0], sp_override=34.0, integral_pct=20.0)
    sim_cl.rng[1], sim_cl.pid[1], sim_cl.mout[1] = 5, (0.5, 4.0, 0.0), 10.0
    ctl_cl = mod.LS350Control()
    ctl_cl.lakeshore = sim_cl
    ctl_cl._sleep = lambda _s: None
    st_cl = mod.HandoverState(active_zone=0, active_output=1, active_range={1: 5, 2: 0}, active_mout={1: 10.0, 2: 0.0})
    logs_cl = []
    m_cl, _ = mod.apply_zone_output_smooth(ctl_cl, st_cl, {}, 1, 15.0, 4.0, 0.0, 10.0, 5, False, logs_cl.append)
    assert m_cl == 0.0 and 0.0 <= sim_cl.mout[1] <= 100.0
    assert any("heater power could not be carried over fully" in m for m in logs_cl)

    # --- 4. Output at 100 % -> logs warning and MOUT stays in 0-100
    sim_sat = LabSimLS350(temps=[18.0], sp_override=60.0, integral_pct=50.0)
    sim_sat.rng[1], sim_sat.pid[1], sim_sat.mout[1] = 5, (15.0, 4.0, 0.0), 10.0
    ctl_sat = mod.LS350Control()
    ctl_sat.lakeshore = sim_sat
    ctl_sat._sleep = lambda _s: None
    st_sat = mod.HandoverState(active_zone=0, active_output=1, active_range={1: 5, 2: 0}, active_mout={1: 10.0, 2: 0.0})
    logs_sat = []
    m_sat, _ = mod.apply_zone_output_smooth(ctl_sat, st_sat, {}, 1, 0.5, 4.0, 0.0, 10.0, 5, False, logs_sat.append)
    assert 0.0 <= m_sat <= 100.0
    assert any("heater power could not be carried over fully (before 100.0 %" in m for m in logs_sat)

    # --- 5. Failed HTR? at u0 -> sends new PID and zone's own MOUT
    sim_f0 = LabSimLS350(temps=[18.0], sp_override=34.0, integral_pct=22.0,
                         htr_faults=["BAD\r\n", "BAD\r\n"])
    sim_f0.rng[1], sim_f0.pid[1], sim_f0.mout[1] = 5, (15.0, 4.0, 0.0), 10.0
    ctl_f0 = mod.LS350Control()
    ctl_f0.lakeshore = sim_f0
    ctl_f0._sleep = lambda _s: None
    logs_f0 = []
    m_f0, end_f0 = mod.apply_zone_output_smooth(ctl_f0, st, {}, 1, 0.5, 4.0, 0.0, 12.0, 5, False, logs_f0.append)
    assert sim_f0.pid[1] == (0.5, 4.0, 0.0) and sim_f0.mout[1] == 12.0
    assert m_f0 == 12.0 and end_f0 == 12.0
    assert any("HTR? 1 failed before PID change" in m for m in logs_f0)

    # --- 6. Failed HTR? at u1 -> keeps new PID and sends zone's own MOUT
    sim_f1 = LabSimLS350(temps=[18.0], sp_override=34.0, integral_pct=22.0,
                         htr_faults=[None, "LSCI,MODEL350\r\n", "LSCI,MODEL350\r\n"])
    sim_f1.rng[1], sim_f1.pid[1], sim_f1.mout[1] = 5, (15.0, 4.0, 0.0), 10.0
    ctl_f1 = mod.LS350Control()
    ctl_f1.lakeshore = sim_f1
    ctl_f1._sleep = lambda _s: None
    logs_f1 = []
    m_f1, end_f1 = mod.apply_zone_output_smooth(ctl_f1, st, {}, 1, 0.5, 4.0, 0.0, 12.0, 5, False, logs_f1.append)
    assert sim_f1.pid[1] == (0.5, 4.0, 0.0) and sim_f1.mout[1] == 12.0
    assert m_f1 == 12.0 and end_f1 == 12.0
    assert any("HTR? 1 or MOUT? 1 failed after PID change" in m for m in logs_f1)

    # --- 7. Second zone change during MOUT ramp starts from last-sent MOUT
    st_mid = mod.HandoverState(active_zone=1, active_output=1, active_range={1: 5, 2: 0}, active_mout={1: 30.0, 2: 0.0})
    mod.start_mout_bleed(st_mid, 1, 48.7, now=0.0, end=10.0)
    sim_mid = LabSimLS350(temps=[25.0], sp_override=41.0, integral_pct=15.0)
    sim_mid.rng[1], sim_mid.pid[1], sim_mid.mout[1] = 5, (6.0, 4.0, 0.0), 30.0
    ctl_mid = mod.LS350Control()
    ctl_mid.lakeshore = sim_mid
    ctl_mid._sleep = lambda _s: None
    u0_mid = sim_mid.heater_pct(1)  # 16 + 15 + 30 = 61 %
    m_mid, end_mid = mod.apply_zone_output_smooth(ctl_mid, st_mid, {}, 1, 3.0, 4.0, 0.0, 5.0, 5, False, lambda _m: None)
    # u1 = 8 + 15 + 30 = 53 %, so m_mid = 30 + (61 - 53) = 38.0 % (NOT 10 + 8 = 18 %)
    assert math.isclose(m_mid, 38.0, abs_tol=0.2) and end_mid == 5.0
    assert abs(sim_mid.heater_pct(1) - u0_mid) < 2.0

    # --- 8. S1 retry semantics:
    # (a) PID arrived despite write error -> keeps original u0, never re-reads u0 after new P
    sim_s1a = LabSimLS350(temps=[18.0], sp_override=34.0, integral_pct=22.0)
    sim_s1a.rng[1], sim_s1a.pid[1], sim_s1a.mout[1] = 5, (15.0, 4.0, 0.0), 10.0
    orig_w_s1a = sim_s1a.write
    pid_err_left = [1]

    def _w_pid_arrived_err(cmd):
        orig_w_s1a(cmd)
        if str(cmd).startswith("PID 1,") and pid_err_left[0] > 0:
            pid_err_left[0] -= 1
            raise TimeoutError("PID write error after arrival")

    sim_s1a.write = _w_pid_arrived_err
    ctl_s1a = mod.LS350Control()
    ctl_s1a.lakeshore = sim_s1a
    ctl_s1a._sleep = lambda _s: None
    act_s1a = {}
    with pytest.raises(TimeoutError):
        mod.apply_zone_output_smooth(ctl_s1a, st, act_s1a, 1, 0.5, 4.0, 0.0, 10.0, 5, False, lambda _m: None)
    assert sim_s1a.pid[1] == (0.5, 4.0, 0.0) and "smooth_u0" in act_s1a
    htr_q_before = sim_s1a.queries.count("HTR? 1")
    m_s1a, _ = mod.apply_zone_output_smooth(ctl_s1a, st, act_s1a, 1, 0.5, 4.0, 0.0, 10.0, 5, False, lambda _m: None)
    assert sim_s1a.queries.count("HTR? 1") == htr_q_before + 1
    assert math.isclose(m_s1a, 48.7, abs_tol=0.2) and abs(sim_s1a.heater_pct(1) - 72.0) < 2.0

    # (b1) Lost MOUT write (< 10 s): reads u1 fresh and recomputes shift (does NOT reuse old shift)
    clk = [100.0]
    fake_t = types.SimpleNamespace(monotonic=lambda: clk[0], time=lambda: clk[0], sleep=lambda _s: None)
    sim_s1b = LabSimLS350(
        temps=[18.0], sp_override=34.0, integral_pct=22.0,
        fail_writes=[("MOUT 1,", TimeoutError("lost mout"))],
    )
    sim_s1b.rng[1], sim_s1b.pid[1], sim_s1b.mout[1] = 5, (15.0, 4.0, 0.0), 10.0
    ctl_s1b = mod.LS350Control()
    ctl_s1b.lakeshore = sim_s1b
    ctl_s1b._sleep = lambda _s: None
    act_s1b = {}
    orig_time = mod.time
    mod.time = fake_t
    try:
        with pytest.raises(TimeoutError):
            mod.apply_zone_output_smooth(ctl_s1b, st, act_s1b, 1, 0.5, 4.0, 0.0, 10.0, 5, False, lambda _m: None)
        clk[0] = 102.0
        sim_s1b.integral_pct[1] = 32.0
        m_s1b, _ = mod.apply_zone_output_smooth(ctl_s1b, st, act_s1b, 1, 0.5, 4.0, 0.0, 10.0, 5, False, lambda _m: None)
        assert math.isclose(m_s1b, 38.7, abs_tol=0.2), m_s1b
        assert abs(sim_s1b.heater_pct(1) - 72.0) < 2.0

        # (b2) Lost MOUT write (> 10 s later): uses zone's own MOUT and logs 'heater power could not be carried over'
        clk[0] = 200.0
        sim_s1c = LabSimLS350(
            temps=[18.0], sp_override=34.0, integral_pct=22.0,
            fail_writes=[("MOUT 1,", TimeoutError("lost mout"))],
        )
        sim_s1c.rng[1], sim_s1c.pid[1], sim_s1c.mout[1] = 5, (15.0, 4.0, 0.0), 10.0
        ctl_s1c = mod.LS350Control()
        ctl_s1c.lakeshore = sim_s1c
        ctl_s1c._sleep = lambda _s: None
        act_s1c, logs_s1c = {}, []
        with pytest.raises(TimeoutError):
            mod.apply_zone_output_smooth(ctl_s1c, st, act_s1c, 1, 0.5, 4.0, 0.0, 12.0, 5, False, logs_s1c.append)
        clk[0] = 212.0
        m_s1c, end_s1c = mod.apply_zone_output_smooth(ctl_s1c, st, act_s1c, 1, 0.5, 4.0, 0.0, 12.0, 5, False, logs_s1c.append)
        assert m_s1c == 12.0 and end_s1c == 12.0 and sim_s1c.mout[1] == 12.0
        assert any("heater power could not be carried over" in m for m in logs_s1c), logs_s1c
    finally:
        mod.time = orig_time


# =============================================================================
# Stage 5: End-to-end across all 10 heating programs
# =============================================================================

def _run_program_stage5(
    rel,
    tmp_path,
    monkeypatch,
    *,
    smooth_on=False,
    scale_on=False,
    zones=None,
    temps=None,
    sp_override=34.0,
    integral_pct=22.0,
    htr_faults=None,
    fail_writes=None,
    htrset1="1,2,+0.100,1",
    htrset_fail=False,
    second_change_temp=None,
    sim_hook=None,
    allow_start_fail=False,
    extra_ticks=0,
):
    """Run one of the 10 CCR heating programs through Start + zone change(s)
    against LabSimLS350 and return writes, logs, heater history, and popups."""
    zones = zones or _two_zone_p_drop()
    temps = list(temps) if temps is not None else [10.0, 19.0, 19.5]
    popups = []

    def _maybe_fail_htrset(sim_obj):
        if not htrset_fail:
            return
        orig_q = sim_obj.query

        def _q(cmd):
            if str(cmd).strip() == "HTRSET? 1":
                raise RuntimeError("VI_ERROR_TMO")
            return orig_q(cmd)

        sim_obj.query = _q

    if rel == _T_CONTROL:
        mod_rel, cls = sup.CCR_MODULES[0]
        mod, g, _root = sup.build_gui(mod_rel, cls)
        monkeypatch.setattr(mod, "messagebox", _PopupRecorder(popups))
        sim = LabSimLS350(
            temps=temps, htrset1=htrset1, integral_pct=integral_pct,
            sp_override=sp_override, htr_faults=htr_faults, fail_writes=fail_writes,
        )
        _maybe_fail_htrset(sim)
        clock_box = [1000.0]
        if sim_hook is not None:
            fake_t = types.SimpleNamespace(
                monotonic=lambda: clock_box[0], time=lambda: clock_box[0], sleep=lambda _s: None
            )
            monkeypatch.setattr(mod, "time", fake_t)
            sim_hook(sim, clock_box)

        class _RM:
            def open_resource(self, addr):
                return sim

        g.save_dir = str(tmp_path)
        g.ctrl_mode_var.set(mod.CTRL_350)
        g._on_ctrl_mode_changed()
        g.entries["target"].delete(0, "end")
        g.entries["target"].insert(0, "100")
        g.smooth_zone_var.set(smooth_on)
        g.scale_pid_var.set(scale_on)
        g._clear_zone_rows()
        for z in zones:
            g._add_zone_row(*z)
        g._refresh_states()
        g.ls350.rm = g.ls340.rm = _RM()
        g.ls350._sleep = lambda _s: None
        g.logs = []
        g.log = g.logs.append
        g._set_status = lambda _t, _c=None: None
        g._schedule_poll = lambda _ms: None
        g.ls350.connect("GPIB0::12::INSTR")
        g.start_ramp()
        if not allow_start_fail:
            assert g.is_running, g.logs
        if g.is_running:
            for _ in range(len(temps) - 1 + extra_ticks):
                sim.advance_t()
                g._monitoring_tick()
            if second_change_temp is not None:
                g.handover_state.active_mout[1] = 30.0
                sim.mout[1] = 30.0
                sim.temps.append(second_change_temp)
                sim.advance_t()
                g._monitoring_tick()
            g.stop_ramp()
        errors = [m for m in g.logs if m.startswith("ERROR starting ramp:")]
        return {
            "writes": list(sim.writes),
            "queries": list(sim.queries),
            "logs": list(g.logs),
            "errors": errors,
            "htr_history": list(sim.htr_history),
            "sim": sim,
            "popups": popups,
            "gui": g,
        }

    if rel in _KEITHLEY_HEATING:
        mod = _dead_bus.S.load(rel)
        monkeypatch.setattr(mod, "messagebox", _PopupRecorder(popups))
        sim = LabSimLS350(
            temps=temps, htrset1=htrset1, integral_pct=integral_pct,
            sp_override=sp_override, htr_faults=htr_faults, fail_writes=fail_writes,
        )
        _maybe_fail_htrset(sim)
        clock_box = [None]
        if sim_hook is not None:
            sim_hook(sim, clock_box)
        t_calls = [0]

        def _krdg_temp(_n):
            idx = min(t_calls[0] // 2, len(temps) - 1)
            sim.t_idx = idx
            t_calls[0] += 1
            return temps[idx]

        real_write = _dead_bus.Session.write
        real_query = _dead_bus.Session.query
        real_clear = _dead_bus.Session.clear

        def write(self, cmd):
            if self.addr == _dead_bus.LS350:
                self._io(cmd)
                if clock_box[0] is None:
                    clock_box[0] = self.bus.clock
                sim.write(cmd)
                return
            real_write(self, cmd)

        def query(self, cmd):
            if self.addr == _dead_bus.LS350:
                self._io(cmd)
                if clock_box[0] is None:
                    clock_box[0] = self.bus.clock
                if self.bus.on_query:
                    self.bus.on_query(self.addr, cmd)
                if cmd.startswith("KRDG?"):
                    t = _krdg_temp(t_calls[0])
                    return f"{t:+08.3f}\r\n"
                return sim.query(cmd)
            return real_query(self, cmd)

        def clear(self):
            if self.addr == _dead_bus.LS350:
                sim.clear()
                return
            real_clear(self)

        with monkeypatch.context() as mp:
            mp.setattr(_dead_bus.Session, "write", write)
            mp.setattr(_dead_bus.Session, "query", query)
            mp.setattr(_dead_bus.Session, "clear", clear)
            r = _dead_bus.run_worker(
                rel, mp, tmp_path, (), after=0 if allow_start_fail else max(3, len(temps) + 1 + extra_ticks),
                zones=zones, target_t=100.0, cutoff=315.0, tlimit=True,
                smooth_zone=smooth_on, scale_pid_to_limit=scale_on,
            )
        logs = [str(p) for k, p in r.msgs if k == "log"]
        errors = [str(p) for k, p in r.msgs if k == "error"]
        return {
            "writes": list(sim.writes),
            "queries": list(sim.queries),
            "logs": logs,
            "errors": errors,
            "htr_history": list(sim.htr_history),
            "sim": sim,
            "popups": popups,
        }

    # Dielectric T-Scan or Step Frequency Scan
    mod = _diel_sup.load(rel)
    monkeypatch.setattr(mod, "messagebox", _PopupRecorder(popups))
    is_step = rel in _STEP_HEATING
    sim = LabSimLS350(
        temps=temps, htrset1=htrset1, integral_pct=integral_pct,
        sp_override=sp_override, htr_faults=htr_faults, fail_writes=fail_writes,
    )
    _maybe_fail_htrset(sim)
    clock_box = [1000.0]
    if sim_hook is not None:
        fake_t = types.SimpleNamespace(
            monotonic=lambda: clock_box[0], time=lambda: clock_box[0], sleep=lambda _s: None
        )
        monkeypatch.setattr(mod, "time", fake_t)
        sim_hook(sim, clock_box)
    krdg_count = [0]
    orig_query = sim.query

    def _diel_query(cmd):
        if cmd.startswith("KRDG?"):
            krdg_count[0] += 1
            if krdg_count[0] >= 3:
                sim.advance_t()
        return orig_query(cmd)

    sim.query = _diel_query
    if is_step:
        cfg = _step_sup.step_cfg(
            mod, (1000.0,), [100.0], str(tmp_path), soak=0.005, poll=0.001,
            cutoff=315.0, tlimit=True, zones=zones,
        )
        cfg["smooth_zone"] = smooth_on
        cfg["scale_pid_to_limit"] = scale_on
        gui_box = []

        def _stop_soon(g):
            gui_box.append(g)

        ls340 = _diel_sup.FakeLS340()
        orig_q2 = sim.query
        max_krdg = len(temps) + 5 + extra_ticks * 2

        def _q_stop(cmd):
            res = orig_q2(cmd)
            if cmd.startswith("KRDG?") and krdg_count[0] >= max_krdg and gui_box:
                gui_box[0].stop_event.set()
            return res

        sim.query = _q_stop
        msgs, _g, _fake = _step_sup.run_step(mod, sim, ls340, cfg, before=_stop_soon)
    else:
        cfg = _diel_sup.heating_cfg(
            mod, (1000.0,), target=100.0, folder=str(tmp_path), rate=5.0,
            dwell=0.05, delay=0.001, cutoff=315.0, tlimit=True, zones=zones,
        )
        cfg["smooth_zone"] = smooth_on
        cfg["scale_pid_to_limit"] = scale_on
        ls340 = _diel_sup.FakeLS340()
        fake = _diel_sup.fake_adapter_class(mod)
        g = _diel_sup.make_gui(mod, "DielectricCCRHeatingGUI", sim, ls340, fake)
        orig_q2 = sim.query
        max_krdg = len(temps) + 5 + extra_ticks * 2

        def _q_stop(cmd):
            res = orig_q2(cmd)
            if cmd.startswith("KRDG?") and krdg_count[0] >= max_krdg:
                g.stop_event.set()
            return res

        sim.query = _q_stop
        try:
            msgs = _diel_sup.run_worker(g, cfg, timeout=60.0)
        finally:
            g._restore()
    logs = [str(p) for k, p in msgs if k == "log"]
    errors = [str(p) for k, p in msgs if k == "error"]
    return {
        "writes": list(sim.writes),
        "queries": list(sim.queries),
        "logs": logs,
        "errors": errors,
        "htr_history": list(sim.htr_history),
        "sim": sim,
        "popups": popups,
    }


@pytest.mark.parametrize("rel,cls_name", [
    (r, c) for r, c in sup.CCR_MODULES if "Sensing" not in r and "Passive" not in r
], ids=lambda x: os.path.basename(x)[:-7] if isinstance(x, str) and x.endswith(".py") else str(x))
def test_stage5_checkbox_default_off_locked_and_in_parameter_api_all_10(rel, cls_name):
    mod, app, root = sup.build_gui(rel, cls_name)
    assert app.smooth_zone_var.get() is False, rel
    report = mod.api_check(app, root, [("Keep heater power at a zone change", "on")])
    assert report["errors"] == [] and report["started"] is False, (rel, report)
    before = {f["name"]: f for f in report["fields"]}
    assert before["Keep heater power at a zone change"]["value"] == "off", rel
    assert app.smooth_zone_var.get() is True, rel
    # Locked during a run
    app.is_running = True
    app._refresh_states()
    assert mod.api_is_disabled(app.smooth_zone_cb), rel


@pytest.mark.parametrize("rel", ALL_10_HEATING, ids=lambda r: os.path.basename(r)[:-7])
def test_stage5_p_drop_smooth_vs_off_byte_identical_all_10(rel, tmp_path, monkeypatch):
    """All 10 heating programs: P 15 -> 0.5 at error 16 K drops output by ~38.7 pts
    with the box OFF (legacy command sequence), and by < 2 pts with the box ON."""
    d_off = tmp_path / "off"
    d_off.mkdir()
    r_off = _run_program_stage5(
        rel, d_off, monkeypatch, smooth_on=False,
        temps=[10.0, 10.0, 19.0, 19.5], sp_override=35.0, integral_pct=22.0,
    )
    d_on = tmp_path / "on"
    d_on.mkdir()
    r_on = _run_program_stage5(
        rel, d_on, monkeypatch, smooth_on=True,
        temps=[10.0, 10.0, 19.0, 19.5], sp_override=35.0, integral_pct=22.0,
    )
    assert r_off["popups"] == [] and r_on["popups"] == []

    # With box OFF: exact legacy zone-change sequence PID 1,0.5,4,0 -> MOUT 1,10.00 -> RANGE 1,5
    i_off = r_off["writes"].index("PID 1,0.5,4,0")
    assert r_off["writes"][i_off:i_off + 3] == ["PID 1,0.5,4,0", "MOUT 1,10.00", "RANGE 1,5"], (rel, r_off["writes"])
    # Output after zone change with box OFF dropped by ~38.7 percentage points
    # Locate the (PID, 1, u) entry for the second zone
    pid_events_off = [u for tag, out, u in r_off["htr_history"] if tag == "PID" and out == 1]
    assert len(pid_events_off) >= 2
    assert pid_events_off[-1] < 40.0, (rel, pid_events_off)

    # With box ON: PID 1,0.5,4,0 followed immediately by shifted MOUT (~48.7 %) and NO RANGE write
    i_on = r_on["writes"].index("PID 1,0.5,4,0")
    mout_cmd = r_on["writes"][i_on + 1]
    assert mout_cmd.startswith("MOUT 1,"), (rel, r_on["writes"][i_on:i_on + 3])
    m_sent = float(mout_cmd.split(",")[1])
    assert 40.0 <= m_sent <= 55.0, (rel, m_sent)
    # Output immediately after MOUT shift matches pre-change output within 2 pts
    # (u_before at T=19, SP=35, e=16, P=15, I_term=22, MOUT=10 -> 40+22+10 = 72.0 %)
    idx_h = [k for k, (tag, out, _u) in enumerate(r_on["htr_history"]) if tag == "PID" and out == 1][-1]
    u_after_on = r_on["htr_history"][idx_h + 1][2]
    assert abs(u_after_on - 72.0) < 2.0, (rel, u_after_on, r_on["htr_history"])


@pytest.mark.parametrize("rel", ALL_10_HEATING, ids=lambda r: os.path.basename(r)[:-7])
def test_stage5_off_output_starts_ramp_before_range_all_10(rel, tmp_path, monkeypatch):
    """Older Stage 5 point across all 10: when kind == 'zone' turns on an output
    whose old range was 0, start_ramp_single (or pin_idle) runs BEFORE RANGE > 0."""
    # Zone 1 uses Out 1 only (R5), Zone 2 uses Both Out 1 + Out 2 (heater code 3),
    # so entering Zone 2 is kind=='zone' turning on Out 2 whose r_old == 0.
    zones_both = [
        (18.0, 1, (15.0, 4.0, 0.0, 10.0, 5), (10.0, 2.0, 0.0, 0.0, 5)),
        (300.0, 3, (15.0, 4.0, 0.0, 10.0, 5), (10.0, 2.0, 0.0, 0.0, 5)),
    ]
    # Allow both outputs on input A by disabling the single-input eviction for this test
    d = tmp_path / "off_out"
    d.mkdir()
    orig_write = LabSimLS350.write

    def _allow_both_write(self, cmd):
        head, _, rest = str(cmd).strip().partition(" ")
        if head == "OUTMODE":
            parts = [p.strip() for p in rest.split(",")]
            self.writes.append(str(cmd).strip())
            self.outmode[int(parts[0])] = (int(parts[1]), int(parts[2]), int(parts[3]))
            return
        orig_write(self, cmd)

    monkeypatch.setattr(LabSimLS350, "write", _allow_both_write)
    r = _run_program_stage5(
        rel, d, monkeypatch, smooth_on=False, zones=zones_both,
        temps=[10.0, 10.0, 19.0, 19.5], sp_override=None,
    )
    writes = r["writes"]
    # Find when Out 2 is switched ON (RANGE 2,5)
    r2_idx = writes.index("RANGE 2,5")
    # Before RANGE 2,5 (after initial Start's pin_idle / RAMP 2,0,0), Out 2's ramp or pin must precede RANGE 2,5
    before_r2 = writes[:r2_idx]
    # Look at the commands for Out 2 right before RANGE 2,5: RAMP 2,1,... or SETP 2,... must occur
    # BEFORE PID 2,... / RANGE 2,5 (not after RANGE 2,5!)
    after_r2 = [w for w in writes[r2_idx + 1:] if w.startswith(("RAMP 2,1,", "SETP 2,")) and not w.startswith("SETP 2,19.")]
    assert any(w.startswith(("RAMP 2,1,", "SETP 2,")) for w in before_r2[writes.index("RANGE 1,5"):]), (rel, writes)
    # Specifically: no RAMP 2,1,... immediately after RANGE 2,5 (before Stop)
    pid2_idx = max(i for i, w in enumerate(before_r2) if w.startswith("PID 2,"))
    between = writes[r2_idx + 1:]
    # Stop sends RAMP 2,0,0; there must be no RAMP 2,1,... right after RANGE 2,5 from kind=='zone'
    assert not (between and between[0].startswith("RAMP 2,0,0") and len(between) > 3 and between[2].startswith("RAMP 2,1,")), (rel, writes[pid2_idx:r2_idx + 6])


def _advance_clock(clock_box, dt):
    if isinstance(clock_box[0], (int, float)):
        clock_box[0] += dt
    elif clock_box[0] is not None:
        clock_box[0].now += dt


@pytest.mark.parametrize("rel", ALL_10_HEATING, ids=lambda r: os.path.basename(r)[:-7])
def test_stage5_failed_htr_and_write_retries_all_10(rel, tmp_path, monkeypatch):
    """S2 across all 10 heating programs: u0, u1, PID write, and MOUT write each
    fail ONCE and TWICE during the smooth zone change. Every case ends with the
    new PID and safe MOUT (shifted when recovered, zone's own 12.0 % on double HTR? failure)."""
    zones = _two_zone_p_drop(p1=15.0, p2=0.5, m1=10.0, m2=12.0)

    def _run_fault(fault_kind, count):
        d = tmp_path / f"{fault_kind}_{count}"
        d.mkdir()
        injected = [0]

        def _hook(sim, _clk):
            orig_q, orig_w = sim.query, sim.write
            state = {"armed_u0": False, "armed_u1": False, "armed_mout": False, "left": count}

            def q(cmd):
                s = str(cmd).strip()
                if s == "OUTMODE? 1" and sim.current_t() >= 18.5 and fault_kind == "u0":
                    state["armed_u0"] = True
                if s == "HTR? 1":
                    if fault_kind == "u0" and state["armed_u0"] and state["left"] > 0:
                        state["left"] -= 1
                        injected[0] += 1
                        return "LSCI,MODEL350,LSA2503,1.7\r\n"
                    if fault_kind == "u1" and state["armed_u1"] and state["left"] > 0:
                        state["left"] -= 1
                        injected[0] += 1
                        return "BAD_REPLY\r\n"
                return orig_q(cmd)

            def w(cmd):
                s = str(cmd).strip()
                if s == "PID 1,0.5,4,0":
                    if fault_kind == "pid" and state["left"] > 0:
                        state["left"] -= 1
                        injected[0] += 1
                        if count == 1:
                            # S1(a): PID arrived on LS350 despite write error
                            orig_w(cmd)
                        else:
                            sim.writes.append(s)
                        raise TimeoutError("PID write error")
                    orig_w(cmd)
                    if fault_kind == "u1":
                        state["armed_u1"] = True
                    if fault_kind == "mout":
                        state["armed_mout"] = True
                    return
                if (s.startswith("MOUT 1,") and fault_kind == "mout_arrived" and sim.pid[1][0] == 0.5
                        and state["left"] > 0):
                    state["left"] -= 1
                    injected[0] += 1
                    orig_w(cmd)
                    raise TimeoutError("MOUT arrived, but the write reported an error")
                if s.startswith("MOUT 1,") and fault_kind == "mout" and state["armed_mout"] and state["left"] > 0:
                    state["left"] -= 1
                    injected[0] += 1
                    sim.writes.append(s)
                    raise TimeoutError("MOUT write lost")
                orig_w(cmd)

            sim.query = q
            sim.write = w

        r = _run_program_stage5(
            rel, d, monkeypatch, smooth_on=True, zones=zones,
            temps=[10.0, 10.0, 19.0, 19.5, 19.6, 19.7, 19.8],
            sp_override=35.0, integral_pct=22.0, sim_hook=_hook, extra_ticks=3,
        )
        assert injected[0] == count, (rel, fault_kind, count, injected[0])
        assert r["popups"] == [], (rel, fault_kind, count)
        assert "PID 1,0.5,4,0" in r["writes"], (rel, fault_kind, count, r["writes"])
        assert r["sim"].pid[1] == (0.5, 4.0, 0.0)
        # Find MOUT writes after PID 1,0.5,4,0 (excluding final stop MOUT 1,0.00)
        p_idx = r["writes"].index("PID 1,0.5,4,0")
        m_after = [
            float(w.split(",")[1])
            for w in r["writes"][p_idx + 1:]
            if w.startswith("MOUT 1,") and w != "MOUT 1,0.00"
        ]
        assert m_after, (rel, fault_kind, count, r["writes"][p_idx:])
        if fault_kind in ("u0", "u1") and count == 2:
            # Double HTR? failure -> falls back to zone's own MOUT (12.0 %)
            assert 12.0 in m_after, (rel, fault_kind, m_after)
            assert any("failed" in m and "HTR? 1" in m for m in r["logs"]), (rel, fault_kind, r["logs"])
        else:
            # Single HTR? failure (recovered via clear+retry) or PID/MOUT write retries -> shifted MOUT (~48.7 %)
            assert any(40.0 <= m <= 55.0 for m in m_after), (rel, fault_kind, count, m_after)

        if fault_kind == "mout_arrived":      # not shifted back and not shifted twice
            assert len(m_after) >= 2 and all(abs(m - m_after[0]) < 3.0 for m in m_after[:2]), (rel, m_after)

    _run_fault("mout_arrived", 1)
    for fk in ("u0", "u1", "pid", "mout"):
        _run_fault(fk, 1)
        _run_fault(fk, 2)


@pytest.mark.parametrize("rel", ALL_10_HEATING, ids=lambda r: os.path.basename(r)[:-7])
def test_stage5_mout_ramp_end_at_zone_change_and_upshift_all_10(rel, tmp_path, monkeypatch):
    """S2 across all 10 heating programs:
    1) After a smooth zone change to zone MOUT = 12 %, MOUT ramps to 12.00 % (NOT 0 %).
    2) After an auto-upshift R4 -> R5 during a smooth MOUT ramp to 20 %, the ramp end
       is rescaled to 20 / sqrt(10) = 6.32 % and MOUT finishes at 6.32 % (NOT 0 % or 20 %)."""
    # --- Part 1: Zone change MOUT ramp ends at 12.00 %
    d1 = tmp_path / "z_end"
    d1.mkdir()
    zones1 = _two_zone_p_drop(p1=15.0, p2=0.5, m1=10.0, m2=12.0)

    def _hook_z_end(sim, clk):
        orig_w, orig_q = sim.write, sim.query
        state = {"armed": False, "stepped": False}

        def w(cmd):
            orig_w(cmd)
            # Arm after shifted MOUT (~48.7 %) is sent; jump clock on next tick's HTR?
            # AFTER start_mout_bleed has recorded t0.
            if not state["armed"] and str(cmd).startswith("MOUT 1,") and float(str(cmd).split(",")[1]) > 25.0:
                state["armed"] = True

        def q(cmd):
            if state["armed"] and not state["stepped"] and str(cmd).strip() == "HTR? 1":
                state["stepped"] = True
                _advance_clock(clk, 650.0)
            return orig_q(cmd)

        sim.write = w
        sim.query = q

    r1 = _run_program_stage5(
        rel, d1, monkeypatch, smooth_on=True, zones=zones1,
        temps=[10.0, 10.0, 19.0, 19.5, 19.6, 19.7], sp_override=35.0,
        integral_pct=22.0, sim_hook=_hook_z_end, extra_ticks=3,
    )
    assert "MOUT 1,12.00" in r1["writes"], (rel, r1["writes"])
    assert any("MOUT 1 ramped to 12 %." in m for m in r1["logs"]), (rel, r1["logs"])
    assert not any("MOUT 1 ramped to 0 %" in m for m in r1["logs"]), (rel, r1["logs"])

    # --- Part 2: Auto-upshift R4 -> R5 during smooth MOUT ramp rescales end 20 % -> 6.32 %
    d2 = tmp_path / "u_end"
    d2.mkdir()
    zones2 = [
        (18.0, 1, (15.0, 4.0, 0.0, 20.0, 4), (10.0, 2.0, 0.0, 0.0, 5)),
        (300.0, 1, (10.0, 4.0, 0.0, 20.0, 4), (10.0, 2.0, 0.0, 0.0, 5)),
    ]

    def _hook_u_end(sim, clk):
        orig_w, orig_q = sim.write, sim.query
        phase = {"shifted": False, "sat_started": False, "upshifted": False, "bled": False}

        def w(cmd):
            orig_w(cmd)
            s = str(cmd).strip()
            if not phase["shifted"] and s == "PID 1,10,4,0":
                phase["shifted"] = True
            elif phase["shifted"] and not phase["upshifted"] and s == "RANGE 1,5":
                phase["upshifted"] = True

        def q(cmd):
            s = str(cmd).strip()
            if s == "HTR? 1":
                if phase["upshifted"] and not phase["bled"]:
                    # Next tick AFTER start_mout_bleed recorded t0 -> jump past MOUT_BLEED_S
                    phase["bled"] = True
                    _advance_clock(clk, 650.0)
                elif phase["shifted"] and not phase["upshifted"] and sim.mout[1] > 21.0:
                    # After smooth zone change on R4, hold HTR? 1 = 100 % past 30 s -> auto-upshift R4 -> R5
                    if not phase["sat_started"]:
                        phase["sat_started"] = True
                    else:
                        _advance_clock(clk, 35.0)
                    return "+100.0\r\n"
            return orig_q(cmd)

        sim.write = w
        sim.query = q

    r2 = _run_program_stage5(
        rel, d2, monkeypatch, smooth_on=True, zones=zones2,
        temps=[10.0, 10.0, 19.0, 19.1, 19.2, 19.3, 19.4, 19.5, 19.6],
        sp_override=35.0, integral_pct=15.0, sim_hook=_hook_u_end, extra_ticks=5,
    )
    assert "RANGE 1,5" in r2["writes"], (rel, r2["writes"])
    assert "MOUT 1,6.32" in r2["writes"], (rel, r2["writes"])
    assert any("MOUT 1 ramped to 6.32 %." in m for m in r2["logs"]), (rel, r2["logs"])
    assert not any("MOUT 1 ramped to 0 %" in m for m in r2["logs"]), (rel, r2["logs"])


# =============================================================================
# Stage 6a: Match P and MOUT to the current limit
# =============================================================================

@pytest.mark.parametrize("rel,cls_name", [
    (r, c) for r, c in sup.CCR_MODULES if "Sensing" not in r and "Passive" not in r
], ids=lambda x: os.path.basename(x)[:-7] if isinstance(x, str) and x.endswith(".py") else str(x))
def test_stage6a_checkbox_default_off_locked_and_in_parameter_api_all_10(rel, cls_name):
    mod, app, root = sup.build_gui(rel, cls_name)
    assert app.scale_pid_var.get() is False, rel
    report = mod.api_check(app, root, [("Match P and MOUT to the current limit", "on")])
    assert report["errors"] == [] and report["started"] is False, (rel, report)
    before = {f["name"]: f for f in report["fields"]}
    assert before["Match P and MOUT to the current limit"]["value"] == "off", rel
    assert app.scale_pid_var.get() is True, rel
    app.is_running = True
    app._refresh_states()
    assert mod.api_is_disabled(app.scale_pid_cb), rel
    if rel == _T_CONTROL:
        app.is_running = False
        app.ctrl_mode_var.set(mod.CTRL_340)
        app._on_ctrl_mode_changed()
        assert mod.api_is_disabled(app.scale_pid_cb), "H1 LS340 mode must disable 6a box"


@pytest.mark.parametrize("amps,disp,exp_p,exp_m", [
    (1.0, 1, 30.0, 10.0),
    (1.0, 2, 30.0, 10.0),
    (1.25, 1, 24.0, 8.0),
    (1.25, 2, 19.2, 6.4),
    (1.414, 1, 21.2, 7.07),
    (1.414, 2, 15.0, 5.0),
    (1.6, 1, 18.8, 6.25),
    (1.6, 2, 11.7, 3.91),
    (1.732, 1, 17.3, 5.77),
    (1.732, 2, 10.0, 3.33),
])
def test_stage6a_scaling_numbers_current_and_power_display(amps, disp, exp_p, exp_m):
    mod = sup.load_with_fake_tk(_T_CONTROL)
    htr_cfg = {"resistance": 1, "max_current": 0, "user_current": amps, "display": disp}
    p_out, m_out = mod.scale_out1_pid_mout(1, 30.0, 10.0, htr_cfg, enabled=True)
    assert p_out == exp_p and m_out == exp_m
    # Out 2 is NEVER scaled
    assert mod.scale_out1_pid_mout(2, 30.0, 10.0, htr_cfg, enabled=True) == (30.0, 10.0)
    # Disabled leaves values untouched
    assert mod.scale_out1_pid_mout(1, 30.0, 10.0, htr_cfg, enabled=False) == (30.0, 10.0)


def test_stage6a_clamping_and_unreadable_limit():
    mod = sup.load_with_fake_tk(_T_CONTROL)
    # High scaling at 0.707 A clamps P to 1000.0 and MOUT to 100.0
    cfg_lo = {"resistance": 1, "max_current": 1, "user_current": 0.0, "display": 1}
    assert mod.scale_out1_pid_mout(1, 900.0, 90.0, cfg_lo, enabled=True) == (1000.0, 100.0)
    # Low scaling clamps P to >= 0.1
    cfg_hi = {"resistance": 1, "max_current": 4, "user_current": 0.0, "display": 2}
    assert mod.scale_out1_pid_mout(1, 0.1, 0.0, cfg_hi, enabled=True) == (0.1, 0.0)
    # Unreadable / unknown / 0 A limit -> does not scale and logs why
    for bad in (None, {"known": False, "resistance": 1, "max_current": 3, "user_current": 0.0, "display": 1},
                {"resistance": 1, "max_current": 0, "user_current": 0.0, "display": 1}):
        logs = []
        assert mod.scale_out1_pid_mout(1, 30.0, 10.0, bad, enabled=True, log_fn=logs.append) == (30.0, 10.0)
        assert any("could not be read" in m for m in logs), bad


@pytest.mark.parametrize("rel", ALL_10_HEATING, ids=lambda r: os.path.basename(r)[:-7])
def test_stage6a_start_and_zone_change_all_10(rel, tmp_path, monkeypatch):
    """All 10 heating programs: at 1.414 A (current display), Start and zone change
    scale Out 1 P and MOUT by 1/1.414 (30 -> 21.2, 10 -> 7.07; 15 -> 10.6, 5 -> 3.54),
    I and D stay unchanged; box OFF keeps exact 1 A commands and Stage 3 log line."""
    zones = [
        (18.0, 1, (30.0, 10.0, 0.0, 10.0, 5), (10.0, 2.0, 0.0, 0.0, 5)),
        (300.0, 1, (15.0, 4.0, 0.0, 5.0, 5), (10.0, 2.0, 0.0, 0.0, 5)),
    ]
    d_on = tmp_path / "on"
    d_on.mkdir()
    r_on = _run_program_stage5(
        rel, d_on, monkeypatch, smooth_on=False, scale_on=True,
        zones=zones, temps=[10.0, 10.0, 19.0, 19.5], htrset1="1,3,+0.100,1",
    )
    assert "PID 1,21.2,10,0" in r_on["writes"], (rel, r_on["writes"])
    assert "MOUT 1,7.07" in r_on["writes"], (rel, r_on["writes"])
    assert "PID 1,10.6,4,0" in r_on["writes"], (rel, r_on["writes"])
    assert "MOUT 1,3.54" in r_on["writes"], (rel, r_on["writes"])
    assert any("Matching Out 1 P and MOUT to 1.414 A" in m for m in r_on["logs"]), (rel, r_on["logs"])
    assert any(
        "Match P and MOUT: the table is taken as made for 1 A. Leave the box off for a table made at another limit." in m
        for m in r_on["logs"]
    ), (rel, r_on["logs"])
    assert any("P21.2/I10/D0 MOUT=7.07%" in m for m in r_on["logs"]), (rel, r_on["logs"])
    assert any("P10.6/I4/D0 MOUT=3.54%" in m for m in r_on["logs"]), (rel, r_on["logs"])
    # Screen table unchanged (check H1)
    if rel == _T_CONTROL:
        assert r_on["gui"]._collect_zones()[0][2][0] == 30.0
        assert r_on["gui"]._collect_zones()[0][2][3] == 10.0

    # With box OFF at 1.414 A: unscaled commands AND Stage 3 hint kept, no S3 note
    d_off = tmp_path / "off"
    d_off.mkdir()
    r_off = _run_program_stage5(
        rel, d_off, monkeypatch, smooth_on=False, scale_on=False,
        zones=zones, temps=[10.0, 10.0, 19.0, 19.5], htrset1="1,3,+0.100,1",
    )
    assert "PID 1,30,10,0" in r_off["writes"] and "MOUT 1,10.00" in r_off["writes"], (rel, r_off["writes"])
    assert "PID 1,15,4,0" in r_off["writes"] and "MOUT 1,5.00" in r_off["writes"], (rel, r_off["writes"])
    assert any("The preset PID is meant for 1 A. At 1.414 A" in m for m in r_off["logs"]), (rel, r_off["logs"])
    assert not any("Match P and MOUT: the table is taken as made for 1 A." in m for m in r_off["logs"]), rel


@pytest.mark.parametrize("rel", ALL_10_HEATING, ids=lambda r: os.path.basename(r)[:-7])
def test_stage6a_unreadable_htrset_stops_start_and_second_start_works_all_10(rel, tmp_path, monkeypatch):
    """M1 across all 10 heating programs: unreadable HTRSET? 1 at Start stops the
    start with both heaters off, no RANGE > 0, and no pop-up (both with 6a box ON
    and OFF), and a second Start works cleanly once HTRSET? 1 answers."""
    zones = _two_zone_p_drop(p1=30.0, p2=15.0, m1=10.0, m2=5.0)
    for tag, scale_on in (("box_on", True), ("box_off", False)):
        d_fail = tmp_path / f"{tag}_fail"
        d_fail.mkdir()
        r_fail = _run_program_stage5(
            rel, d_fail, monkeypatch, smooth_on=False, scale_on=scale_on,
            zones=zones, temps=[10.0, 10.0], htrset_fail=True, allow_start_fail=True,
            sim_hook=lambda sim, _clk: sim.rng.update({1: 5, 2: 0}),      # a heater left on before
        )
        assert r_fail["errors"], (rel, tag, r_fail["logs"])
        assert r_fail["popups"] == [], (rel, tag, r_fail["popups"])
        assert r_fail["sim"].rng == {1: 0, 2: 0}, (rel, tag, r_fail["sim"].rng)
        assert not any(w.startswith("RANGE ") and not w.endswith(",0") for w in r_fail["writes"]), (rel, tag, r_fail["writes"])

        # Second Start works cleanly once HTRSET? 1 responds
        d_ok = tmp_path / f"{tag}_ok"
        d_ok.mkdir()
        r_ok = _run_program_stage5(
            rel, d_ok, monkeypatch, smooth_on=False, scale_on=scale_on,
            zones=zones, temps=[10.0, 10.0, 19.0], htrset1="1,3,+0.100,1",
        )
        assert not r_ok["errors"] and r_ok["popups"] == []
        assert "RANGE 1,5" in r_ok["writes"]
        if scale_on:
            assert "PID 1,21.2,4,0" in r_ok["writes"] and "MOUT 1,7.07" in r_ok["writes"]
        else:
            assert "PID 1,30,4,0" in r_ok["writes"] and "MOUT 1,10.00" in r_ok["writes"]


@pytest.mark.parametrize("htrset1,exp_p,exp_m", [
    ("1,4,+0.100,1", 17.3, 5.77),   # 1.732 A current display
    ("1,1,+0.100,1", 42.4, 14.14),  # 0.707 A current display
    ("1,3,+0.100,2", 15.0, 5.0),    # 1.414 A power display (1/L^2)
])
def test_stage6a_h1_fixed_load_present_pid_unscales_and_refuses_unknown_limit(
    htrset1, exp_p, exp_m, tmp_path, monkeypatch
):
    """M2: H1 Fixed mode 'Copy present PID from controller' converts loaded Out 1
    P and MOUT back to 1 A values when 6a is ON, logs in one line, refuses when
    limit is not known, and behaves as base when box is OFF."""
    mod_rel, cls = sup.CCR_MODULES[0]
    mod, g, _root = sup.build_gui(mod_rel, cls)
    popups = []
    monkeypatch.setattr(mod, "messagebox", _PopupRecorder(popups))
    sim = LabSimLS350(temps=[10.0, 10.0], htrset1=htrset1)

    class _RM:
        def open_resource(self, _addr):
            return sim

    g.save_dir = str(tmp_path)
    g.ctrl_mode_var.set(mod.CTRL_350)
    g._on_ctrl_mode_changed()
    g.pid_mode_var.set("fixed")
    g.scale_pid_var.set(True)
    g.entries["target"].delete(0, "end")
    g.entries["target"].insert(0, "100")
    g._refresh_states()
    g.ls350.rm = g.ls340.rm = _RM()
    g.ls350._sleep = lambda _s: None
    g.logs = []
    g.log = g.logs.append
    g._set_status = lambda _t, _c=None: None
    g._schedule_poll = lambda _ms: None
    g.ls350.connect("GPIB0::12::INSTR")

    # 1. First Start sends scaled P and MOUT
    g.start_ramp()
    assert g.is_running, g.logs
    p0, m0 = sim.pid[1][0], sim.mout[1]
    assert math.isclose(p0, exp_p, abs_tol=0.1) and math.isclose(m0, exp_m, abs_tol=0.02)

    # 2. Load during run converts back to ~1 A values in boxes and logs in one line
    g.logs.clear()
    g._load_present_pid()
    assert any("converted to 1 A values" in m for m in g.logs), g.logs
    assert len([m for m in g.logs if "converted to 1 A values" in m]) == 1

    # 3. Apply live sends same P and MOUT as first Start (tol 0.1 / 0.02)
    sim.writes.clear()
    g._apply_fixed_live()
    p1, m1 = sim.pid[1][0], sim.mout[1]
    assert abs(p1 - p0) <= 0.1 and abs(m1 - m0) <= 0.02, ((p0, m0), (p1, m1))

    # 4. Stop -> Load -> Start sends same P and MOUT as first Start (tol 0.1 / 0.02)
    g.stop_ramp()
    # Restore LS350 live PID/MOUT to what the run had (stop_ramp sets MOUT 0)
    sim.pid[1] = (p0, 10.0, 0.0)
    sim.mout[1] = m0
    sim.rng[1] = 5
    g._load_present_pid()
    g.start_ramp()
    assert g.is_running, g.logs
    p2, m2 = sim.pid[1][0], sim.mout[1]
    assert abs(p2 - p0) <= 0.1 and abs(m2 - m0) <= 0.02, ((p0, m0), (p2, m2))
    g.stop_ramp()

    # 5. Unknown limit with box ON refuses Load and leaves boxes untouched
    g._clear_heater_known()
    before_p = g.out_widgets[1]["p"].get()
    before_m = g.out_widgets[1]["mout"].get()
    sim.pid[1], sim.mout[1] = (9.9, 10.0, 0.0), 3.33
    g.logs.clear()
    sim.htrset[1] = "garbage"        # it is read again, and cannot be read
    g._load_present_pid()
    assert any("Out 1 current limit is not known" in m for m in g.logs), g.logs
    assert g.out_widgets[1]["p"].get() == before_p and g.out_widgets[1]["mout"].get() == before_m

    # 6. Box OFF: Load behaves as base (writes raw controller values directly)
    g.scale_pid_var.set(False)
    g.logs.clear()
    g._load_present_pid()
    assert g.out_widgets[1]["p"].get() == "9.9" and g.out_widgets[1]["mout"].get() == "3.33"
    assert not any("converted to 1 A values" in m for m in g.logs)


def test_stage6a_scale_once_live_handover_upshift_and_retry(tmp_path, monkeypatch):
    """Verify Stage 6a scales EXACTLY ONCE on:
    1) H1 fixed Start & live fixed apply (Out 1 scaled, Out 2 never scaled)
    2) Handover Out 2 -> Out 1 (both MOUT auto and fixed MOUT) + retry after lost command
    3) Auto-upshift R4 -> R5 + retry + return to R4 zone
    4) Live zone table apply + retry after lost command
    5) Power display 1.732 A (1/L^2)
    """
    mod_rel, cls = sup.CCR_MODULES[0]
    mod, g, _root = sup.build_gui(mod_rel, cls)
    popups = []
    monkeypatch.setattr(mod, "messagebox", _PopupRecorder(popups))

    # --- 1. H1 Fixed mode Start & live apply at 1.732 A current display (30->17.3, 10->5.77)
    sim = LabSimLS350(temps=[10.0, 10.0], htrset1="1,4,+0.100,1")

    class _RM:
        def open_resource(self, addr):
            return sim

    g.save_dir = str(tmp_path)
    g.ctrl_mode_var.set(mod.CTRL_350)
    g._on_ctrl_mode_changed()
    g.pid_mode_var.set("fixed")
    g.scale_pid_var.set(True)
    g.entries["target"].delete(0, "end")
    g.entries["target"].insert(0, "100")
    g._refresh_states()
    g.ls350.rm = g.ls340.rm = _RM()
    g.ls350._sleep = lambda _s: None
    g.logs = []
    g.log = g.logs.append
    g._set_status = lambda _t, _c=None: None
    g._schedule_poll = lambda _ms: None
    g.ls350.connect("GPIB0::12::INSTR")
    g.start_ramp()
    assert "PID 1,17.3,10,0" in sim.writes and "MOUT 1,5.77" in sim.writes, sim.writes
    # Live fixed apply with new values (P=20, MOUT=8 -> 11.5 and 4.62)
    w1 = g.out_widgets[1]
    w1["preset_var"].set(mod.PID_CUSTOM)
    g._refresh_states()
    w1["p"].delete(0, "end"); w1["p"].insert(0, "20")
    w1["mout"].delete(0, "end"); w1["mout"].insert(0, "8")
    g._apply_fixed_live()
    assert "PID 1,11.5,10,0" in sim.writes and "MOUT 1,4.62" in sim.writes, sim.writes
    # Screen fields unchanged
    assert w1["p"].get() == "20" and w1["mout"].get() == "8"
    g.stop_ramp()

    # --- 2. Handover Out 2 -> Out 1 + retry after lost command (never double-scaled, never two heaters on)
    sim_h = LabSimLS350(
        temps=[6.5], htrset1="1,3,+0.100,1",
        fail_writes=[("RANGE 1,5", TimeoutError("lost"))],
    )
    sim_h.rng[2] = 5
    ctl_h = mod.LS350Control()
    ctl_h.lakeshore = sim_h
    ctl_h._sleep = lambda _s: None
    gh = object.__new__(mod.CCRTempControlGUI)
    for name in ("_add_event_marker", "_update_pid_tile", "lbl_zone_status"):
        setattr(gh, name, mock.MagicMock())
    gh.logs = []
    gh.log = gh.logs.append
    gh.heat_dev = "LS350"
    gh.heater_cfg = {"resistance": 1, "max_current": 3, "user_current": 0.1, "display": 1, "known": True}
    gh.params = defaultdict(float, input="A", target=100.0, rate=1.0, scale_pid_to_limit=True)
    gh._out_full_power = lambda n: mod.out1_full_power(1, 3, 0.1) if n == 1 else 0.25
    gh._display_flags = lambda: (False, False)
    gh.zones = [
        (6.0, 2, (30.0, 10.0, 0.0, 10.0, 5), (10.0, 2.0, 0.0, 0.0, 5)),
        (300.0, 1, (30.0, 10.0, 0.0, 10.0, 5), (10.0, 2.0, 0.0, 0.0, 5)),
    ]
    gh.reached, gh._switch = False, None
    gh.lag_watchdog = types.SimpleNamespace(paused=False)
    gh.handover_state = mod.HandoverState(active_zone=0, active_output=2, active_range={1: 0, 2: 5}, active_mout={1: 0.0, 2: 0.0})
    gh.ls350 = ctl_h
    act = mod.handover_decision(gh.handover_state, gh.zones, 6.5, 7.0, {1: 0.0, 2: 50.0},
                                out1_full_w=gh._out_full_power(1), out2_full_w=0.25)
    assert act["action"] == "handover" and act["to_output"] == 1
    # Attempt 1 fails on RANGE 1,5 -> kept in _switch
    gh._execute_handover_action(act, 6.5, 7.0, {1: 0, 2: 5}, 1.0)
    assert gh._switch is act
    # Attempt 2 (retry) succeeds: PID and MOUT scaled ONCE (21.2 and 7.07, NEVER 15.0 / 5.0)
    gh._execute_handover_action(act, 6.5, 7.0, {1: 0, 2: 0}, 2.0)
    assert gh._switch is None and sim_h.pid[1] == (21.2, 10.0, 0.0) and sim_h.mout[1] == 7.07
    assert sim_h.rng[2] == 0 and sim_h.rng[1] == 5

    # Also handover with MOUT="auto": P scaled ONCE, auto-seeded MOUT NOT double-scaled!
    sim_ha = LabSimLS350(temps=[6.5], htrset1="1,3,+0.100,1")
    sim_ha.rng[2] = 5
    ctl_ha = mod.LS350Control()
    ctl_ha.lakeshore = sim_ha
    ctl_ha._sleep = lambda _s: None
    gh.ls350 = ctl_ha
    gh.zones = [
        (6.0, 2, (30.0, 10.0, 0.0, "auto", 5), (10.0, 2.0, 0.0, 0.0, 5)),
        (300.0, 1, (30.0, 10.0, 0.0, "auto", 5), (10.0, 2.0, 0.0, 0.0, 5)),
    ]
    gh.handover_state = mod.HandoverState(active_zone=0, active_output=2, active_range={1: 0, 2: 5}, active_mout={1: 0.0, 2: 0.0})
    act_a = mod.handover_decision(gh.handover_state, gh.zones, 6.5, 7.0, {1: 0.0, 2: 100.0},
                                  out1_full_w=gh._out_full_power(1), out2_full_w=0.25)
    expected_seed = act_a["mout"]  # ~7.07 % from 0.25 W / 50 W
    gh._execute_handover_action(act_a, 6.5, 7.0, {1: 0, 2: 5}, 1.0)
    assert sim_ha.pid[1] == (21.2, 10.0, 0.0)
    assert math.isclose(sim_ha.mout[1], expected_seed, abs_tol=0.02)

    # --- 3. Auto-upshift R4 -> R5 + retry + return to R4 zone (6a and upshift work together cleanly)
    sim_u = LabSimLS350(
        temps=[10.0], htrset1="1,3,+0.100,1",
        fail_writes=[("RANGE 1,5", TimeoutError("lost"))],
    )
    # Start on R4 with 6a-scaled P = round(10.0 / 1.414, 1) = 7.1, MOUT = round(10.0 / 1.414, 2) = 7.07
    sim_u.rng[1], sim_u.pid[1], sim_u.mout[1] = 4, (7.1, 4.0, 0.0), 7.07
    ctl_u = mod.LS350Control()
    ctl_u.lakeshore = sim_u
    ctl_u._sleep = lambda _s: None
    gh.ls350 = ctl_u
    gh.zones = [
        (18.0, 1, (10.0, 4.0, 0.0, 10.0, 4), (10.0, 2.0, 0.0, 0.0, 5)),
        (300.0, 1, (30.0, 4.0, 0.0, 10.0, 5), (10.0, 2.0, 0.0, 0.0, 5)),
    ]
    gh.handover_state = mod.HandoverState(active_zone=0, active_output=1, active_range={1: 4, 2: 0}, active_mout={1: 7.07, 2: 0.0})
    act_u = {"action": "upshift", "output": 1, "from_range": 4, "to_range": 5, "reason": "sat"}
    # Attempt 1 fails on RANGE 1,5; Attempt 2 retries -> P scaled by 1/sqrt(10) ONCE only
    gh._execute_handover_action(act_u, 10.0, 50.0, {1: 4, 2: 0}, 1.0)
    assert gh._switch is act_u
    gh._execute_handover_action(act_u, 10.0, 50.0, {1: 4, 2: 0}, 2.0)
    assert gh._switch is None
    exp_u_p = round(mod.bumpless_p(7.1, 4, 5, display_is_power=False), 2)
    exp_u_m = mod.rescale_mout(7.07, mod.range_power(4, gh._out_full_power(1)),
                               mod.range_power(5, gh._out_full_power(1)), display_is_power=False)
    assert sim_u.pid[1][0] == exp_u_p and math.isclose(sim_u.mout[1], exp_u_m, abs_tol=0.02)

    # Subsequent zone change into the R4 zone (stays on R5 via forced_range_override) + retry:
    # table P=10 -> _zone_settings(R4->R5)=3.16 -> 6a(1/1.414)=2.2 (scaled ONCE each!)
    sim_u.fail_writes.append(("MOUT 1,", TimeoutError("lost")))
    # (a real change: with zone 1 still active, equal settings would send nothing)
    mod.record_active_zone_spec(gh.handover_state, gh.zones[1])
    gh.handover_state.active_zone = 1
    act_z = {"action": "zone", "zone_idx": 0, "reason": "back to z1"}
    gh._execute_handover_action(act_z, 12.0, 50.0, {1: 5, 2: 0}, 3.0)
    assert gh._switch is act_z
    gh._execute_handover_action(act_z, 12.0, 50.0, {1: 5, 2: 0}, 4.0)
    assert gh._switch is None
    assert sim_u.pid[1][0] == 2.2 and math.isclose(sim_u.mout[1], 2.24, abs_tol=0.02)

    # --- 4. Power display (display == 2) at 1.732 A -> 1/L^2 (30 -> 10.0, 10 -> 3.33)
    gh.heater_cfg = {"resistance": 1, "max_current": 4, "user_current": 0.0, "display": 2, "known": True}
    gh._out_full_power = lambda n: mod.out1_full_power(1, 4, 0.0) if n == 1 else 0.25
    gh._display_flags = lambda: (True, False)
    gh.handover_state.forced_range_override.clear()
    act_pow = {"action": "zone", "zone_idx": 1, "reason": "power disp"}
    gh._execute_handover_action(act_pow, 25.0, 50.0, {1: 5, 2: 0}, 5.0)
    assert sim_u.pid[1] == (10.0, 4.0, 0.0) and sim_u.mout[1] == 3.33


def test_stage5_and_stage6a_combined_and_h9_live_table(tmp_path, monkeypatch):
    """Combined Stage 5 + Stage 6a at 1.414 A: P and MOUT scale ONCE, smooth zone
    change carries heater power across the scaled P step and sets bleed end to the
    scaled target MOUT (7.07 -> 3.54). Also tests H9 K2400 live zone table apply."""
    zones = [
        (18.0, 1, (30.0, 10.0, 0.0, 10.0, 5), (10.0, 2.0, 0.0, 0.0, 5)),
        (300.0, 1, (15.0, 4.0, 0.0, 5.0, 5), (10.0, 2.0, 0.0, 0.0, 5)),
    ]
    d1 = tmp_path / "combo"
    d1.mkdir()
    r = _run_program_stage5(
        _T_CONTROL, d1, monkeypatch, smooth_on=True, scale_on=True,
        zones=zones, temps=[10.0, 10.0, 19.0], sp_override=35.0,
        integral_pct=15.0, htrset1="1,3,+0.100,1",
    )
    # Start sent scaled Zone 1 (21.2, 7.07); Zone 2 sent scaled P=10.6 and shifted MOUT,
    # with bleed end = scaled Zone 2 MOUT (3.54, NOT unscaled 5.0)
    assert "PID 1,21.2,10,0" in r["writes"] and "MOUT 1,7.07" in r["writes"]
    assert "PID 1,10.6,4,0" in r["writes"]
    g = r["gui"]
    assert mod_bleed_end(g) == 3.54

    # H9 K2400 live zone table apply via cmd_queue scales Out 1 ONCE
    k2400_rel = "pica/keithley/k2400/RT_K2400_CCR_T_Control_GUI.py"
    d2 = tmp_path / "k2400_live"
    d2.mkdir()
    mod = _dead_bus.S.load(k2400_rel)
    sim = LabSimLS350(temps=[10.0, 10.0, 10.0, 10.0], htrset1="1,3,+0.100,1")
    pushed = [False]
    orig_q = _dead_bus.Session.query
    orig_w = _dead_bus.Session.write

    def write(self, cmd):
        if self.addr == _dead_bus.LS350:
            self._io(cmd)
            sim.write(cmd)
            return
        orig_w(self, cmd)

    def query(self, cmd):
        if self.addr == _dead_bus.LS350:
            self._io(cmd)
            if self.bus.on_query:
                self.bus.on_query(self.addr, cmd)
            return sim.query(cmd)
        return orig_q(self, cmd)

    new_zones = [(300.0, 1, (20.0, 5.0, 0.0, 8.0, 5), (10.0, 2.0, 0.0, 0.0, 5))]
    orig_init = _dead_bus.StopOnFakeClock.__init__

    def _run_live():
        cls_k = next(c for c in vars(mod).values() if isinstance(c, type) and hasattr(c, "_run_worker"))
        with monkeypatch.context() as mp:
            mp.setattr(_dead_bus.Session, "write", write)
            mp.setattr(_dead_bus.Session, "query", query)
            real_run_worker = cls_k._run_worker

            def _wrapped_worker(self_g, cfg):
                # Pre-queue a live zone table update so the first loop iteration applies it
                if not pushed[0]:
                    pushed[0] = True
                    self_g.cmd_queue.put(("apply_zones", new_zones))
                return real_run_worker(self_g, cfg)

            mp.setattr(cls_k, "_run_worker", _wrapped_worker)
            return _dead_bus.run_worker(
                k2400_rel, mp, d2, (), after=3,
                zones=zones, target_t=100.0, cutoff=315.0, tlimit=True,
                scale_pid_to_limit=True,
            )

    _run_live()
    # 20 / 1.414 = 14.1, 8 / 1.414 = 5.66 (scaled ONCE!)
    assert "PID 1,14.1,5,0" in sim.writes and "MOUT 1,5.66" in sim.writes, sim.writes
    assert not any(w.startswith("PID 1,10.0,") for w in sim.writes)


def mod_bleed_end(g):
    # Helper to read the end target stored on g.handover_state.mout_bleed[1]
    entry = g.handover_state.mout_bleed.get(1)
    assert entry is not None and len(entry) >= 3, g.handover_state.mout_bleed
    return round(float(entry[2]), 2)


@pytest.mark.parametrize("rel", ALL_10_HEATING, ids=lambda r: os.path.basename(r)[:-7])
def test_stage6a_handover_out2_to_out1_all_10(rel, tmp_path, monkeypatch):
    """All 10: at 1.414 A the handover sends P 21.2 and MOUT 7.07 to Out 1, once, also when
    the first MOUT is lost. Out 2 gets its values from the table."""
    zones = [
        (8.0, 2, (30.0, 10.0, 0.0, 10.0, 5), (12.0, 2.0, 0.0, 3.0, 5)),
        (300.0, 1, (30.0, 10.0, 0.0, 10.0, 5), (12.0, 2.0, 0.0, 3.0, 5)),
    ]
    r = _run_program_stage5(
        rel, tmp_path, monkeypatch, smooth_on=False, scale_on=True, zones=zones,
        temps=[5.0, 5.0, 9.0, 9.1, 9.2, 9.3], sp_override=7.0, htrset1="1,3,+0.100,1",
        fail_writes=[("MOUT 1,7.07", TimeoutError("lost"))], extra_ticks=3,
    )
    w = r["writes"]
    assert "PID 2,12,2,0" in w and "MOUT 2,3.00" in w, (rel, w)
    assert {x for x in w if x.startswith("PID 1,")} == {"PID 1,21.2,10,0"}, (rel, w)
    assert "MOUT 1,7.07" in w and not {"MOUT 1,10.00", "MOUT 1,5.00"} & set(w), (rel, w)
    i = w.index("RANGE 1,5")
    assert "RANGE 2,0" in w[:i], (rel, w)


def test_stage6a_load_reads_the_limit_again(tmp_path):
    """The limit was 1 A when it was read, then 1.732 A was set on the front panel: "Copy
    present PID" converts with the present limit, or refuses when it cannot be read."""
    mod, g, _root = sup.build_gui(*sup.CCR_MODULES[0])
    sim = LabSimLS350(temps=[10.0], htrset1="1,2,+0.100,1")

    class _RM:
        def open_resource(self, _addr):
            return sim

    g.ctrl_mode_var.set(mod.CTRL_350)
    g._on_ctrl_mode_changed()
    g.pid_mode_var.set("fixed")
    g.scale_pid_var.set(True)
    g.ls350.rm = _RM()
    g.ls350._sleep = lambda _s: None
    g.logs = []
    g.log = g.logs.append
    g.ls350.connect("GPIB0::12::INSTR")
    g._read_heater_setup(quiet=True)
    assert mod.out1_limit_scale_factor(g.heater_cfg) == 1.0
    sim.htrset[1] = "1,4,+0.100,1"
    sim.pid[1], sim.mout[1] = (17.3, 10.0, 0.0), 80.0
    g._load_present_pid()
    assert g.out_widgets[1]["p"].get() == "30" and g.out_widgets[1]["mout"].get() == "100"
    assert any("cut to 100%" in m for m in g.logs), g.logs
    sim.htrset[1] = "garbage"
    sim.pid[1] = (5.0, 1.0, 0.0)
    g._load_present_pid()
    assert g.out_widgets[1]["p"].get() == "30" and any("Cannot load present PID" in m for m in g.logs)


@pytest.mark.parametrize("late,times", [("+072.0\r\n", 1), ("LSCI,MODEL350\r\n", 1), ("+072.0\r\n", 2)])
def test_stage5_wrong_reply_to_mout_never_raises_the_heater(late, times):
    """A late HTR? reply to MOUT? was taken as the present MOUT: the heater went from 72 to
    100 %. One wrong reply is asked again; after two, the MOUT of the zone is used."""
    mod, _g, _root = sup.build_gui(*sup.CCR_MODULES[0])
    sim = LabSimLS350(temps=[10.0], sp_override=26.0, integral_pct=22.0)
    sim.rng[1], sim.pid[1], sim.mout[1] = 5, (15.0, 4.0, 0.0), 10.0
    before = sim.heater_pct(1)
    real, left = sim.query, [times]

    def query(cmd):
        if str(cmd).startswith("MOUT?") and left[0]:
            left[0] -= 1
            return late
        return real(cmd)

    sim.query = query
    ctl = mod.LS350Control()
    ctl.lakeshore, ctl._sleep = sim, lambda _s: None
    state = mod.HandoverState(active_zone=0, active_output=1, active_range={1: 5, 2: 0}, active_mout={1: 10.0, 2: 0.0})
    logs = []
    sent, end = mod.apply_zone_output_smooth(ctl, state, {}, 1, 0.5, 4.0, 0.0, 5.0, 5, False, logs.append)
    assert end == 5.0 and sim.heater_pct(1) <= before + 1.0 and sim.clears >= 1
    if times == 1:
        assert abs(sim.heater_pct(1) - before) < 1.0
    else:
        assert sent == 5.0 and any("MOUT? 1" in m for m in logs)


def test_stage5_reply_formats():
    mod, _g, _root = sup.build_gui(*sup.CCR_MODULES[0])
    ctl = mod.LS350Control()
    ctl._sleep = lambda _s: None
    ctl._query = lambda cmd: {"MOUT? 1": "+010.00\r\n", "HTR? 1": "+072.0\r\n"}[cmd]
    assert mod.read_mout_checked(ctl, 1) == 10.0 and mod.read_heater_output_checked(ctl, 1) == 72.0
    ctl._query = lambda cmd: {"MOUT? 1": "+072.0\r\n", "HTR? 1": "+010.00\r\n"}[cmd]
    for read in (mod.read_mout_checked, mod.read_heater_output_checked):
        with pytest.raises(ValueError):
            read(ctl, 1)
