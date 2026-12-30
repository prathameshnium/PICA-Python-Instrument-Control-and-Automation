"""CCR heating modules: after an automatic range 4 -> 5 change Output 1 stays on
range 5 when T drops back into a range 4 zone, so that zone's P and fixed MOUT
are rescaled to the same heater power (26 Dec 2026). Simulated bus, no window."""
import math
import os
import sys
import types
from collections import defaultdict
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_ccr_dead_bus_shutdown as D  # noqa: E402

T_CONTROL = "pica/lakeshore/T_Control_L350_L340_CCR_GUI.py"
KEITHLEY = [r for r in D.KEITHLEY if "T_Control" in r]


def test_every_copy_is_the_one_of_the_dielectric_modules():
    def body(rel):
        s = D.S.read_text(rel)
        i = s.index("    def _zone_settings(")
        return s[i:s.index("        return p, mout\n", i)]
    copies = KEITHLEY + [T_CONTROL] + [r for r in D.E4980A + D.ALPHA if "Passive" not in r]
    assert len({body(r) for r in copies}) == 1


DUAL_HEATER_PRESET = "CCR Dual-Heater (Out 2 < 6 K -> Out 1, starting point)"


def _zones(mod, mout):
    """The dual-heater table; a number instead of "auto" as MOUT of the R4 zone."""
    zones = [list(z) for z in mod.CCR_ZONE_PRESETS[DUAL_HEATER_PRESET]["zones"]]
    zones[1][2] = zones[1][2][:3] + (mout, zones[1][2][4])
    return [tuple(z) for z in zones]


def _pairs(sent):
    """[(P, MOUT, range)] of Output 1, one for each time the range was sent."""
    p, m, got = None, None, []
    for w in sent:
        if w.startswith("PID 1,"):
            p = float(w.split(",")[1])
        elif w.startswith("MOUT 1,"):
            m = float(w.split(",")[1])
        elif w.startswith("RANGE 1,") and not w.endswith(",0"):
            got.append((p, m, int(w.split(",")[1])))
    return got


@D.each(KEITHLEY)
@pytest.mark.parametrize("mout", ["auto", 30.0])
def test_back_in_the_r4_zone_with_the_gain_of_r5(rel, mout, monkeypatch, tmp_path):
    def ls350():
        d = _plain()
        d.replies.update({"HTR? 1": "100.0", "SETP? 1": "200.0", "SETP? 2": "200.0"})
        return d
    _plain = D.ls350_device
    monkeypatch.setattr(D, "ls350_device", ls350)
    r = D.run_worker(rel, monkeypatch, tmp_path, (), after=460, delay=2.0,
                     zones=_zones(D.S.load(rel), mout),
                     temps=lambda n: 10.0 if n < 320 else (20.0 if n < 400 else 12.0))
    got = _pairs(r.ls350.log)
    assert got[0][0] == 1.6 and got[0][2] == 4                         # R4 zone as configured
    p, m, rng = got[-1]                                                 # back in the same zone
    assert rng == 5 and math.isclose(p, 1.6 / math.sqrt(10), abs_tol=0.01), got
    if mout != "auto":
        assert math.isclose(m, mout / math.sqrt(10), abs_tol=0.02), got


def _t_control(mod):
    g = object.__new__(mod.CCRTempControlGUI)
    for name in ("_add_event_marker", "_update_pid_tile", "lbl_zone_status", "ls350"):
        setattr(g, name, MagicMock())
    g.logs = []
    g.log = g.logs.append
    g.params = defaultdict(float, input="A", target=100.0, rate=1.0)
    g._out_full_power = lambda n: 75.0 if n == 1 else 0.25
    g._display_flags = lambda: (False, False)
    g.zones, g.reached, g._switch = _zones(mod, 30.0), False, None
    g.lag_watchdog = types.SimpleNamespace(paused=False)
    g.handover_state = h = mod.HandoverState()
    h.active_zone, h.active_output, h.active_range = 2, 1, {1: 5, 2: 0}
    h.forced_range_override = {1: 5}
    return g


def test_t_control_rescales_and_says_so():
    g = _t_control(D.S.load(T_CONTROL))
    msg = g._execute_handover_action({"action": "zone", "zone_idx": 1, "reason": ""}, 17.0, 60.0, {1: 5, 2: 0}, 0.0)
    n, p, i, d, mout, rng = g.ls350.send_output_settings.call_args.args
    assert (n, i, d, rng) == (1, 4.0, 0.0, 5)
    assert math.isclose(p, 0.51) and math.isclose(mout, 30 / math.sqrt(10), abs_tol=0.02)
    assert "stays on R5" in msg and "P=0.51" in msg


def test_t_control_retry_keeps_the_range_after_a_live_zone_table():
    g = _t_control(D.S.load(T_CONTROL))
    g.ls350.send_output_settings.side_effect = [D.Timeout("lost"), None]
    action = {"action": "zone", "zone_idx": 1, "reason": ""}
    g._execute_handover_action(action, 17.0, 60.0, {1: 5, 2: 0}, 0.0)
    assert g._switch is action
    g.handover_state.forced_range_override.clear()                      # "Apply zones" meanwhile
    g._execute_handover_action(action, 17.0, 60.0, {1: 5, 2: 0}, 1.0)
    first, second = [c.args for c in g.ls350.send_output_settings.call_args_list]
    assert first == second and g._switch is None


def test_every_heating_module_keeps_the_range_for_a_retry():
    """A live zone table clears forced_range_override before a retry (28 Dec 2026)."""
    import glob
    root = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pica")
    files = [p for p in glob.glob(os.path.join(root, "**", "*CCR*GUI.py"), recursive=True)
             if "def _zone_settings(" in open(p, encoding="utf-8").read()]
    assert len(files) == 10, files
    for p in files:
        assert 'action.setdefault("zone_range", {})' in open(p, encoding="utf-8").read(), p
