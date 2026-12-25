"""COOL-MIN-1: the PPMS Master refuses a final cooldown so short that the first
Fscan step near base would be missed. Same rule in the three editions."""

import importlib
import os
import sys
import types

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

NAMES = ["", "_CC34", "_L340"]


@pytest.fixture(params=NAMES, ids=["L350", "CC34", "L340"])
def m(request):
    return importlib.import_module(
        f"pica.keysight.PPMS_Dielectric_Master_Tscan_Fscan{request.param}_E4980A_GUI")


def collect(m, final="3:00", schedule=(25.0, 100.0), **proto):
    """The real _collect_protocol_cfg on the window's default values."""
    def box(value):
        return types.SimpleNamespace(get=lambda *a: value)
    values = dict(base_temp="10", top_temp="310", warm_rate="1", cool_rate="3",
                  top_hold="30", field_rate="50", fscan_rate="0.5",
                  final_cooldown=final)
    values.update(proto)
    gui = object.__new__(m.PPMSMasterGUI)
    gui.run_rows = [{"field_oe": 0.0, "cooldown": "12:00"}]
    gui.proto = {k: box(v) for k, v in values.items()}
    gui.det = {k: box(v) for k, v in dict(
        base_arm="30", rise_k="2", top_arm_off="10", fall_k="2",
        confirm_min="3", overdue_min="20", fallback_x="2").items()}
    gui._parse_tscan_freqs = lambda: [1000.0]
    gui._get_targets = lambda: list(schedule)
    gui._update_scan_estimate = lambda: None
    gui._scan_est_s = 600.0
    gui.entries = {k: {"entry": box("7")} for k in ("window_min", "margin_min")}
    gui.var_final_cd_always = gui.var_dwell_table = box(False)
    gui.lcr_entries = {"sample_name": box("S")}
    gui.tscan_mode_cb = gui.fscan_mode_cb = box("Fast settle (0)")
    return gui._collect_protocol_cfg()


@pytest.mark.parametrize("final", ["2:35", "155", "3:00"])
def test_long_enough_is_accepted_unchanged(m, final):
    cfg = collect(m, final)
    assert cfg["final_cooldown_s"] == m.parse_duration_min(final) * 60.0


@pytest.mark.parametrize("final", ["1:40", "2:00", "2:30", "2:34"])
def test_too_short_is_refused_with_the_time_to_use(m, final):
    with pytest.raises(ValueError) as e:
        collect(m, final)
    assert str(e.value) == (f"Final cooldown {final} is too short. Use at least "
                            "2:35, or the first Fscan step (25 K) may be missed.")


def test_slower_cooling_needs_longer_and_the_advice_is_enough(m):
    with pytest.raises(ValueError, match="at least 3:20"):
        collect(m, "3:00", cool_rate="2")
    collect(m, "3:20", cool_rate="2")


@pytest.mark.parametrize("schedule", [(30.5, 100.0), (300.0, 25.0), ()])
def test_no_minimum_when_the_first_step_is_above_the_base_arm(m, schedule):
    collect(m, "1:40", schedule)


def test_first_step_at_the_base_arm_counts_as_near_base(m):
    with pytest.raises(ValueError, match="at least 2:35"):
        collect(m, "2:00", (30.0, 100.0))


def test_shorter_than_the_ramp_keeps_its_own_message(m):
    with pytest.raises(ValueError, match="SHORTER than the PPMS ramp"):
        collect(m, "1:00")
