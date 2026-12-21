"""PPMS Time Estimator: the timeline redraw only re-runs tight_layout when
the layout would change, and still looks the same as before.

Every edit in the estimator (debounced 500 ms) replots the whole timeline,
so skipping a needless tight_layout matters most here.

_plot_timeline used to call figure.tight_layout() on every redraw. It now
compares a cheap signature (figure size, labels, tick label text, banners
that can poke out of the axes) and skips tight_layout when nothing that
affects the margins changed. Checked here against the always-tight_layout
behaviour, on a bare instance with an Agg canvas: no Tk window.
Synthetic segments only. Runnable as plain Python as well as under pytest.
"""

import importlib.util
import os
import sys
from datetime import datetime, timedelta

import numpy as np
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EST_PATH = os.path.join(REPO_ROOT, "pica", "PPMS", "PPMS_TimeEstimator_GUI.py")


def _load_module():
    spec = importlib.util.spec_from_file_location("ppms_timeest_under_test",
                                                  EST_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


timeest = _load_module()
START = datetime(2026, 1, 5, 9, 30)


def _segments(scale=1.0, field=5000.0, rems=("Block A", "Block B")):
    """A generic plan: cool, two measurements, a field step, block heads."""
    segs, t, T, H = [], 0.0, 300.0, 0.0

    def add(dur, T1, H1, cmd, desc, kind='op'):
        nonlocal t, T, H
        segs.append(dict(t0=t, t1=t + dur, T0=T, T1=T1, H0=H, H1=H1,
                         desc=desc, kind=kind))
        t += dur
        T, H = T1, H1

    add(0, T, H, 'BLK', rems[0], kind='blk')
    add(3600 * scale, 10.0, 0.0, 'TMP', 'cool to 10 K')
    add(600, 10.0, field, 'FLD', f'field to {field:g} Oe')
    add(5400 * scale, 300.0, field, 'VSMMT', 'M(T) warming', kind='meas')
    if len(rems) > 1:
        add(0, T, H, 'BLK', rems[1], kind='blk')
    add(1800, 10.0, field, 'TMP', 'cool to 10 K')
    add(3000, 10.0, -field, 'VSMMH', 'M(H) loop', kind='meas')
    add(600, 10.0, 0.0, 'FLD', 'field to zero')
    return segs


def _bare_app(always_tight=False):
    cls = timeest.TimeEstimatorGUI
    if always_tight:
        class Old(cls):
            def _relayout_if_needed(self):
                self.figure.tight_layout()
        cls = Old
    app = object.__new__(cls)
    app.figure = Figure(figsize=(9, 6), dpi=60)
    FigureCanvasAgg(app.figure)
    app.canvas = app.figure.canvas
    app.ax_T = app.figure.add_subplot(211)
    app.ax_H = app.figure.add_subplot(212, sharex=app.ax_T)
    app.figure.tight_layout()
    app.segments = []
    return app


def _render(fig):
    fig.canvas.draw()
    return np.asarray(fig.canvas.buffer_rgba()).copy()


REDRAWS = [
    dict(start=START, segs=_segments()),
    dict(start=START, segs=_segments()),                     # identical
    dict(start=START + timedelta(minutes=5), segs=_segments()),
    dict(start=START, segs=_segments(scale=1.4)),            # longer ramps
    dict(start=START, segs=_segments(field=70000.0)),        # wider ticks
    dict(start=START, segs=_segments(rems=("Only one block",))),
    dict(start=START, segs=_segments()),
]


def test_timeline_redraws_keep_the_tight_layout_look():
    """Margins stay those of tight_layout-on-every-redraw (to well under a
    tick-label height; the old code itself drifted that much between two
    identical redraws, because a new axes height re-spaces the ticks), and
    nothing - labels, ticks, block banners, suptitle - is pushed off the
    figure."""
    new, old = _bare_app(), _bare_app(always_tight=True)
    for step, r in enumerate(REDRAWS):
        for app in (new, old):
            app.segments = r['segs']
            app._plot_timeline(r['start'])
        for a, b in zip(new.figure.axes, old.figure.axes):
            assert np.allclose(a.get_position().bounds,
                               b.get_position().bounds,
                               rtol=0, atol=0.01), step
        _render(new.figure)
        _assert_everything_on_the_figure(new.figure, step)


def _assert_everything_on_the_figure(fig, step):
    renderer = fig.canvas.get_renderer()
    W, H = fig.bbox.width, fig.bbox.height
    boxes = [ax.get_tightbbox(renderer) for ax in fig.axes]
    if fig._suptitle is not None:
        boxes.append(fig._suptitle.get_window_extent(renderer))
    for bb in boxes:
        assert bb.x0 >= -1 and bb.y0 >= -1, (step, bb)
        assert bb.x1 <= W + 1 and bb.y1 <= H + 1, (step, bb, W, H)


def test_an_unchanged_redraw_skips_tight_layout():
    app = _bare_app()
    calls = []
    real = app.figure.tight_layout
    app.figure.tight_layout = lambda *a, **k: (calls.append(1), real())
    app.segments = _segments()
    app._plot_timeline(START)
    assert len(calls) == 1
    app._plot_timeline(START)                 # same plan again
    assert len(calls) == 1
    app.segments = _segments(field=70000.0)   # tick labels change
    app._plot_timeline(START)
    assert len(calls) == 2


def test_a_resized_figure_is_laid_out_again():
    app = _bare_app()
    calls = []
    real = app.figure.tight_layout
    app.figure.tight_layout = lambda *a, **k: (calls.append(1), real())
    app.segments = _segments()
    app._plot_timeline(START)
    app.figure.set_size_inches(12, 7)
    app._plot_timeline(START)
    assert len(calls) == 2


def test_synced_ppms_e4980a_defaults_and_helpers():
    assert timeest.DWELL_TABLE_DEFAULT == "200:10, 310:20"
    assert timeest.WINDOW_MIN_DEFAULT == 7.0
    assert timeest.MARGIN_MIN_DEFAULT == 10.0
    assert timeest.INITIAL_COOL_RATE_DEFAULT == 3.0

    table = timeest.parse_dwell_table(timeest.DWELL_TABLE_DEFAULT)
    assert table == [(200.0, 10.0), (310.0, 20.0)]
    assert timeest.dwell_from_table(table, 50.0) == 10.0
    assert timeest.dwell_from_table(table, 200.0) == 10.0
    assert abs(timeest.dwell_from_table(table, 255.0) - 15.0) < 1e-9
    assert timeest.dwell_from_table(table, 350.0) == 20.0

    assert timeest.fscan_step_rate(10.0, 100.0) == 0.8
    assert timeest.fscan_step_rate(100.0, 120.0) == 0.5
    assert timeest.fscan_step_rate(150.0, 100.0) == 0.5
    assert timeest.fscan_step_rate(150.0, 200.0) == 0.3


def test_dielectric_fscan_plan_uses_synced_waits_and_step_tiers():
    class _V:
        def __init__(self, v):
            self._v = v

        def get(self):
            return self._v

    app = object.__new__(timeest.TimeEstimatorGUI)
    app.init_temp_var = _V("300")
    app.final_temp_var = _V("")
    app.fast_rate_var = _V("8")
    app.slow_rate_var = _V("2")
    app.slow_below_var = _V("30")
    app.field_rate_var = _V("50")
    app.settle_var = _V("300")
    app.mt_on_var = _V(False)
    app.mh_on_var = _V(False)
    app.di_on_var = _V(True)
    app.di_fields_var = _V("0")
    app.di_base_var = _V("10")
    app.di_top_var = _V("310")
    app.di_warm_var = _V("1")
    app.di_cool_var = _V("3")
    app.di_hold_var = _V("0")
    app.di_soak_var = _V("0")
    app.di_fscan_var = _V(True)
    app.di_fscan_temps_var = _V("100, 150, 310")
    app.di_stab_var = _V("7")
    app.di_margin_var = _V("10")
    app.di_dwell_var = _V("200:10, 310:40")
    app.di_slope_tiers_var = _V(True)
    app.di_pts_var = _V("10")
    app.di_delay_var = _V("0.0")
    app.di_aper_cb = _V("MED")

    app._build_plan()
    sweep_s = timeest.estimate_fscan_sweep_seconds(10, "MED", 0.0)
    descs = [sg["desc"] for sg in app.segments]
    assert any("Step to 100 K @ 0.8 K/min" in d for d in descs)
    assert any("Step to 150 K @ 0.5 K/min" in d for d in descs)
    assert any("Step to 310 K @ 0.3 K/min" in d for d in descs)

    # 100 K uses window+sweep+margin (dwell 10 min < base_wait_s).
    # 310 K uses dwell floor 40 min > base_wait_s.
    w100 = [sg for sg in app.segments if "Stabilize/margin at 100 K" in sg["desc"]][0]
    w310 = [sg for sg in app.segments if "Stabilize/margin at 310 K" in sg["desc"]][0]
    assert abs((w100["t1"] - w100["t0"]) - (7 + 10) * 60.0) < 1e-6
    assert abs((w310["t1"] - w310["t0"]) - (40 * 60.0 - sweep_s)) < 1e-6


class _V:
    def __init__(self, v):
        self._v = v

    def get(self):
        return self._v


def _est_app(**overrides):
    app = object.__new__(timeest.TimeEstimatorGUI)
    defaults = dict(
        init_temp_var="300",
        final_temp_var="",
        fast_rate_var="8",
        slow_rate_var="2",
        slow_below_var="30",
        field_rate_var="50",
        settle_var="300",
        mt_on_var=False,
        mt_tlo_var="5",
        mt_thi_var="300",
        mt_rate_var="2",
        zfc_var=True,
        fcc_var=False,
        fcw_var=False,
        mt_fields_var="1000",
        mt_soak_var="0",
        mh_on_var=False,
        mh_hmax_var="10000",
        mh_frate_var="100",
        mh_pts_var="0",
        mh_spp_var="0",
        mh_temps_var="10",
        di_on_var=False,
        di_fields_var="1000",
        di_base_var="10",
        di_top_var="310",
        di_warm_var="1",
        di_cool_var="3",
        di_hold_var="0",
        di_soak_var="0",
        di_fscan_var=False,
        di_final_cd_var=True,
        di_fscan_temps_var="100",
        di_stab_var="7",
        di_margin_var="10",
        di_dwell_var="",
        di_slope_tiers_var=False,
        di_pts_var="10",
        di_delay_var="0.0",
        di_aper_cb="MED",
    )
    defaults.update(overrides)
    for k, v in defaults.items():
        setattr(app, k, _V(v))
    return app


def test_parse_dwell_table_rejects_duplicates_and_non_positive():
    for bad in ("200:0", "200:-5", "200:10, 200:20", "bad"):
        try:
            timeest.parse_dwell_table(bad)
        except ValueError:
            continue
        raise AssertionError(f"expected ValueError for {bad!r}")


def test_remove_field_uses_20_oe_per_s_rate():
    app = _est_app(di_on_var=True, di_fields_var="1000", di_fscan_var=False,
                   di_final_cd_var=False, field_rate_var="50")
    app._build_plan()
    rm = [sg for sg in app.segments if "remove field" in sg["desc"]][0]
    assert abs((rm["t1"] - rm["t0"]) - (1000.0 / 20.0)) < 1e-6


def test_unticked_slope_tiers_uses_0_5_k_per_min_fallback():
    app = _est_app(di_on_var=True, di_fields_var="0", di_fscan_var=True,
                   di_fscan_temps_var="100", di_warm_var="1",
                   di_slope_tiers_var=False)
    app._build_plan()
    step = [sg for sg in app.segments if "Step to 100 K" in sg["desc"]][0]
    assert "@ 0.5 K/min" in step["desc"]


def test_final_cooldown_added_when_fscan_unchecked():
    app_on = _est_app(di_on_var=True, di_fields_var="0", di_fscan_var=False,
                      di_final_cd_var=True)
    app_on._build_plan()
    assert any("Final cooldown (no Fscan)" in sg["desc"]
               for sg in app_on.segments)
    app_off = _est_app(di_on_var=True, di_fields_var="0", di_fscan_var=False,
                       di_final_cd_var=False)
    app_off._build_plan()
    assert not any("Final cooldown (no Fscan)" in sg["desc"]
                   for sg in app_off.segments)


def test_mh_loop_travel_is_6x_hmax():
    app = _est_app(mh_on_var=True, mh_hmax_var="10000", mh_frate_var="100",
                   mh_pts_var="0", mh_temps_var="300")
    app._build_plan()
    loop = [sg for sg in app.segments if sg["kind"] == "meas"][0]
    assert abs((loop["t1"] - loop["t0"]) - (6.0 * 10000.0 / 100.0)) < 1e-6


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS  {name}")
            except AssertionError as exc:
                failures += 1
                print(f"FAIL  {name}: {exc}")
    print(f"\n{failures} failure(s)")
    sys.exit(1 if failures else 0)
