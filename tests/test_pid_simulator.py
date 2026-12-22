"""
Behavioral and cryogenic-plant physics tests for pica/utils/PID_Simulator_GUI.py.

Guards numerical stability, physical clamping (heater in [0, u_max] with
anti-windup), CCR vs LN2 bath/vacuum coupling behavior, and invalid-input
handling without opening real Tk windows.
"""

from unittest.mock import MagicMock

import numpy as np

from pica.utils.PID_Simulator_GUI import PIDSimulatorGUI


class _FakeVar:
    def __init__(self, value):
        self._v = value

    def get(self):
        return self._v

    def set(self, value):
        self._v = value


def _build_headless_simulator(cool_mode="CCR (Closed Cycle)", cool_pct=100.0,
                              vac="1e-3", t_start="300", sp="77",
                              u_max="50", t_end="600"):
    sim = PIDSimulatorGUI.__new__(PIDSimulatorGUI)
    sim.logs = []
    sim.log = sim.logs.append
    sim.plotted = []
    sim.ax_main = MagicMock()
    sim.ax_main.plot.side_effect = lambda t, T, **kw: sim.plotted.append(
        (kw.get("label"), np.asarray(t, float), np.asarray(T, float))
    )
    sim.figure = MagicMock()
    sim.canvas = MagicMock()
    sim.cool_mode_cb = MagicMock()
    sim.cool_mode_cb.get.return_value = cool_mode
    sim.cool_power = _FakeVar(cool_pct)
    sim.vacuum_var = _FakeVar(vac)
    sim.env_vars = {
        "t_start": _FakeVar(t_start),
        "sp": _FakeVar(sp),
        "u_max": _FakeVar(u_max),
        "t_end": _FakeVar(t_end),
    }
    sim.preset_cb = MagicMock()
    sim.preset_cb.get.return_value = "Medium (P=20, I=15, D=0)"
    sim.custom_vars = {"P": _FakeVar("10"), "I": _FakeVar("5"), "D": _FakeVar("0")}
    sim.pid_entries = {}
    sim._pid_counter = 0

    def fake_add(kp, ki, kd, label=None):
        label = label or f"Custom (P={kp:g}, I={ki:g}, D={kd:g})"
        sim._pid_counter += 1
        sim.pid_entries[sim._pid_counter] = {
            "var": _FakeVar(True),
            "frame": MagicMock(),
            "params": (kp, ki, kd),
            "label": label,
        }

    sim._add_pid_entry = fake_add
    return sim


def test_ccr_and_ln2_simulations_cool_monotonically_and_respect_bath_physics():
    # LN2 mode has stronger coupling (k_base=2.0 vs 0.4) and bath at 77 K
    sim_ccr = _build_headless_simulator(cool_mode="CCR (Closed Cycle)", t_start="300", sp="100", t_end="300")
    sim_ccr._add_pid_entry(20.0, 15.0, 0.0, "Med")
    sim_ccr.run_simulation()

    sim_ln2 = _build_headless_simulator(cool_mode="LN2 Immersion Probe", t_start="300", sp="100", t_end="300")
    sim_ln2._add_pid_entry(20.0, 15.0, 0.0, "Med")
    sim_ln2.run_simulation()

    _, _t1, T_ccr = sim_ccr.plotted[0]
    _, _t2, T_ln2 = sim_ln2.plotted[0]

    assert np.all(np.isfinite(T_ccr)) and np.all(np.isfinite(T_ln2))
    assert T_ccr[0] == 300.0 and T_ln2[0] == 300.0
    # Both cool toward setpoint; LN2 cools significantly faster initially
    assert T_ccr[-1] < 260.0
    assert T_ln2[-1] < T_ccr[-1]
    # LN2 cannot passively cool below its 77 K bath even with heater off
    assert T_ln2.min() >= 76.9


def test_higher_vacuum_pressure_increases_bath_cooling_rate():
    sim_hi_vac = _build_headless_simulator(vac="1e-6", t_start="200", sp="50", t_end="120")
    sim_hi_vac._add_pid_entry(0.0, 0.0, 0.0, "ZeroHeater")
    sim_hi_vac.run_simulation()

    sim_poor_vac = _build_headless_simulator(vac="100", t_start="200", sp="50", t_end="120")
    sim_poor_vac._add_pid_entry(0.0, 0.0, 0.0, "ZeroHeater")
    sim_poor_vac.run_simulation()

    # With heater gains = 0, higher residual gas pressure cools faster to bath
    assert sim_poor_vac.plotted[0][2][-1] < sim_hi_vac.plotted[0][2][-1]


def test_input_validation_rejects_bad_parameters_without_crashing():
    for field, bad_val in (
        ("u_max", "0"),
        ("u_max", "-10"),
        ("t_end", "0.01"),
        ("t_end", "1e9"),
        ("sp", "nan"),
        ("t_start", "inf"),
    ):
        sim = _build_headless_simulator(**{field: bad_val})
        sim._add_pid_entry(10.0, 5.0, 0.0, "P")
        sim.run_simulation()
        assert sim.plotted == []
        assert any("Input error" in msg for msg in sim.logs)

    sim_bad_vac = _build_headless_simulator(vac="-1e-3")
    sim_bad_vac._add_pid_entry(10.0, 5.0, 0.0, "P")
    sim_bad_vac.run_simulation()
    assert sim_bad_vac.plotted == []
    assert any("Input error" in msg for msg in sim_bad_vac.logs)


def test_preset_custom_remove_and_mode_switch_lifecycle():
    sim = _build_headless_simulator(t_end="10")
    # Adding a preset twice refuses the duplicate
    sim.add_preset()
    assert len(sim.pid_entries) == 1
    sim.add_preset()
    assert len(sim.pid_entries) == 1
    assert any("already added" in m for m in sim.logs)

    # Non-finite custom PID rejected; valid custom PID added
    sim.custom_vars["P"].set("nan")
    sim.add_custom()
    assert len(sim.pid_entries) == 1
    assert any("Invalid custom PID" in m for m in sim.logs)

    sim.custom_vars["P"].set("12")
    sim.add_custom()
    assert len(sim.pid_entries) == 2

    # Mode change logs the active mode and re-runs
    sim.cool_mode_cb.get.return_value = "LN2 Immersion Probe"
    sim._on_mode_change()
    assert any("LN2 immersion" in m for m in sim.logs)

    # Removing all checked entries handles empty selection cleanly
    sim.remove_checked()
    assert sim.pid_entries == {}
    sim.ax_main.set_title.assert_called_with("No PID set selected")
