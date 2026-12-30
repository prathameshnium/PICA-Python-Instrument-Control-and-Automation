"""
Shared fakes and checks for the two CCR step frequency scan modules
(Issue #53 T):

  pica/keysight/Step_Frequency_Scan_CCR_E4980A_GUI.py
  pica/novocontrol/Step_Frequency_Scan_CCR_AlphaAN_GUI.py

Builds on tests/ccr_dielectric_test_support.py (fake LS350 / LS340 / resource
manager, fake analyzer subclassing the module's real adapter, GUI object made
without Tk). Adds an LS350 whose temperature follows the setpoint of a heater
that is ON, a step-scan cfg and checks used by both per-module test files.
No hardware, no window.
"""

import json
import math
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ccr_dielectric_test_support as sup  # noqa: E402

GUI_CLASS = "StepFreqScanCCRGUI"


class FollowLS350(sup.FakeLS350):
    """KRDG? moves `step` K per read toward the setpoint of an output whose
    heater range is > 0 (an idle output's pinned setpoint is ignored)."""

    def __init__(self, t0, step=0.25, krdg_override=None):
        super().__init__(t0=t0, goal=t0, step=step)
        self.krdg_override = krdg_override      # callable(n_reads) -> T or None
        self.n_krdg = 0

    def write(self, cmd):
        super().write(cmd)
        head, _, args = cmd.partition(" ")
        parts = args.split(",")
        if head == "SETP" and len(parts) == 2:
            if float(self.state.get(f"RANGE? {parts[0]}", "0")) > 0:
                self.goal = float(parts[1])
        elif head == "RANGE" and len(parts) == 2 and float(parts[1]) > 0:
            self.goal = float(self.state.get(f"SETP? {parts[0]}", self.goal))

    def query(self, cmd):
        if cmd.startswith("KRDG?") and self.krdg_override is not None:
            self.n_krdg += 1
            forced = self.krdg_override(self.n_krdg)
            if forced is not None:
                self.t = float(forced)
                return f"{self.t:.4f}"
        return super().query(cmd)


class DeadLS340(sup.FakeLS340):
    """An LS340 that answered *IDN? at Start and then stopped answering."""

    def query(self, cmd):
        if cmd == "*IDN?":
            return "LSCI,MODEL340,FAKE,1.0"
        raise RuntimeError("VI_ERROR_TMO (-1073807339): Timeout")


def step_cfg(mod, freqs, setpoints, folder=None, **over):
    cfg = sup.base_cfg(mod, freqs, "CCR_Step", folder)
    caps, default_cap = mod.parse_rate_table(mod.RATE_TABLE_CCR_SLOW)
    cfg.update({
        'setpoints': list(setpoints), 'cutoff': 355.0,
        'tol': 0.5, 'soak': 2.0, 'drift': 0.5, 'stab_timeout': 0.0, 'poll': 0.05,
        'heater_rule': False, 'heater_drift': 1.0,
        'adaptive': True, 'fixed_rate': 1.0, 'step_factor': 0.1, 'min_rate': 0.1,
        'max_rate': 2.0, 'first_factor': 0.5, 'rate_table': mod.RATE_TABLE_CCR_SLOW,
        'caps': caps, 'default_cap': default_cap,
        'app_band': 2.0, 'app_rate': 0.2, 'approach_side': "two-stage",
        'ls340_off_start': True, 'tlimit': False,
        'zones': list(mod.CCR_ZONE_PRESETS[mod.DEFAULT_CCR_PRESET]["zones"]),
        'preset_name': mod.DEFAULT_CCR_PRESET,
    })
    cfg['params']['temp_program'] = "test step scan"
    cfg.update(over)
    return cfg


def run_step(mod, ls350, ls340, cfg, script=None, before=None):
    """Run the worker synchronously on a thread -> (msgs, gui, adapter class).

    A Window under 1 s only means "short" in a test. It is replaced by one reading at
    the target: on a slow PC too few readings fit into it, and the step never ends."""
    points = mod.WINDOW_MIN_POINTS
    if cfg["soak"] < 1.0:
        cfg, mod.WINDOW_MIN_POINTS = dict(cfg, soak=0.0), 1
    fake = sup.fake_adapter_class(mod, script)
    g = sup.make_gui(mod, GUI_CLASS, ls350, ls340, fake)
    try:
        if before is not None:
            before(g)
        msgs = sup.run_worker(g, cfg, timeout=90.0)
    finally:
        g._restore()
        mod.WINDOW_MIN_POINTS = points
    return msgs, g, fake


def diag_header(mod, measured):
    """Diagnostics header of a module: COMMON BLOCK columns plus the module's
    extra columns (STEP_DIAG_EXTRA_COLUMNS / CCR_DIAG_HEATER_W_COLUMNS)."""
    extra = getattr(mod, "STEP_DIAG_EXTRA_COLUMNS", None) or getattr(mod, "CCR_DIAG_HEATER_W_COLUMNS", ())
    return mod.CCRDiagnosticsFile(extra_columns=extra).header(measured)


def read_csv(path):
    import csv
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.reader(f))


def data_rows(rows):
    """Rows after the column-header row (first row not starting with '#')."""
    for i, r in enumerate(rows):
        if r and not r[0].startswith("#"):
            return r, rows[i + 1:]
    raise AssertionError("no header row")


def companion_paths(cfg):
    stem = os.path.join(cfg['out_dir'], cfg['base'])
    return {'main': cfg['filepath'], 'diag': stem + "_diagnostics.csv",
            'meta': stem + "_metadata.json", 'summary': stem + "_StabSummary.csv"}


def load_meta(cfg):
    with open(companion_paths(cfg)['meta'], encoding="utf-8") as f:
        return json.load(f)


def range_writes(ls350):
    return [w for w in ls350.writes if w.startswith("RANGE ")]


# ------------------------------------------------------------- shared checks

def check_pure_helpers(mod):
    assert mod.parse_setpoint_list("10, 20;30\n10", 355.0) == [10.0, 20.0, 30.0, 10.0]
    for bad in ("", "10, x", "-1", "400"):
        try:
            mod.parse_setpoint_list(bad, 355.0)
        except ValueError:
            pass
        else:
            raise AssertionError(f"accepted setpoints {bad!r}")
    assert mod.generate_setpoints(10, 30, 10) == [10.0, 20.0, 30.0]
    assert mod.generate_setpoints(30, 10, 10) == [30.0, 20.0, 10.0]
    assert mod.generate_setpoints(10, 25, 10) == [10.0, 20.0, 25.0]

    p = {'step_factor': 0.1, 'min_rate': 0.1, 'max_rate': 2.0, 'first_factor': 0.5,
         'caps': ((20.0, 0.3), (60.0, 0.5), (100.0, 1.0)), 'default_cap': 2.0}
    rate, _ = mod.compute_step_rate(100.0, 200.0, p)            # 10 K/min -> max 2
    assert math.isclose(rate, 2.0)
    rate, _ = mod.compute_step_rate(10.0, 15.0, p)              # cap 0.3 below 20 K
    assert math.isclose(rate, 0.3)
    rate, _ = mod.compute_step_rate(100.0, 110.0, p, is_first_step=True)   # 1.0 x 0.5
    assert math.isclose(rate, 0.5)
    rate, _ = mod.compute_step_rate(150.0, 150.2, p)            # Min rate floor
    assert math.isclose(rate, 0.1)
    r, msg = mod.capped_step_rate(1.0, 12.0, 14.0, p, "Approach")
    assert math.isclose(r, 0.3) and "capped" in msg
    assert mod.capped_step_rate(0.2, 12.0, 14.0, p)[1] is None

    assert mod.choose_pre_target(10.0, 20.0, 2.0, "two-stage") == 18.0
    assert mod.choose_pre_target(30.0, 20.0, 2.0, "two-stage") == 22.0
    assert mod.choose_pre_target(19.0, 20.0, 2.0, "two-stage") is None
    assert mod.choose_pre_target(21.0, 20.0, 2.0, "below") == 18.0      # forced under
    assert mod.choose_pre_target(19.0, 20.0, 2.0, "below") is None
    assert mod.choose_pre_target(19.0, 20.0, 2.0, "above") == 22.0
    assert mod.choose_pre_target(10.0, 20.0, 0.0, "two-stage") is None

    # Issue #53 L/M come from the COMMON BLOCK, not module-own helpers
    for gone in ("ls340_column", "ls340_flag", "write_json_atomic", "pica_version", "LS340LogFile"):
        assert not hasattr(mod, gone), gone
    assert list(mod.CCR_MAIN_COLUMNS) == sup.CCR_COLUMNS
    assert mod.ccr_main_values(45.5, math.nan, True) == ["45.5000", "NaN", "1"]


def check_window_rule(mod):
    p = {'soak': 10.0, 'tol': 0.1, 'drift': 0.05, 'heater_rule': False, 'heater_drift': 1.0}
    flat = [(float(s), 20.0 + (0.01 if s % 2 else -0.01), 30.0 + 0.5 * s) for s in range(11)]
    ok, dev, drift, hd = mod.window_stability(flat, 20.0, p)
    assert ok and dev <= 0.011 and abs(drift) < 0.05 and hd is None
    # the opt-in heater rule: the heater climbs 30 %/min -> not stable yet
    ok, _, _, hd = mod.window_stability(flat, 20.0, dict(p, heater_rule=True))
    assert not ok and math.isclose(hd, 30.0, rel_tol=1e-6)
    steady = [(t, T, 30.0) for t, T, _h in flat]
    assert mod.window_stability(steady, 20.0, dict(p, heater_rule=True))[0]
    # too short a window, out of band, drifting
    assert not mod.window_stability(flat[:4], 20.0, p)[0]
    assert not mod.window_stability(flat[:6], 20.0, p)[0]          # span 5 s < 9.5 s
    assert not mod.window_stability([(t, T + 0.5, h) for t, T, h in flat], 20.0, p)[0]
    ramp = [(float(s), 19.95 + 0.01 * s, 30.0) for s in range(11)]   # in band, 0.6 K/min
    assert not mod.window_stability(ramp, 20.0, p)[0]
    assert math.isclose(mod.linear_slope_per_min([(0, 0.0), (60, 1.0)]), 1.0)


def check_step_config_validation(mod):
    base = step_cfg(mod, (1000.0,), [10.0, 20.0], soak=10.0, poll=1.0)
    mod.validate_step_config(base)
    for over in ({'tol': 0}, {'soak': 0.5}, {'poll': 0.01}, {'soak': 4.0, 'poll': 1.0},
                 {'min_rate': 3.0}, {'first_factor': 1.5}, {'app_rate': 0.0},
                 {'approach_side': "above", 'setpoints': [354.0]},
                 {'heater_rule': True, 'heater_drift': 0.0}):
        try:
            mod.validate_step_config(dict(base, **over))
        except ValueError:
            pass
        else:
            raise AssertionError(f"accepted {over}")


def check_full_run(mod, sweep_suffixes):
    """Two setpoints across the 6 K crossover: Out 2 -> Out 1 handover, both
    sweeps written, L/M files complete, heaters off at the end."""
    folder = tempfile.mkdtemp()
    ls350 = FollowLS350(t0=4.5, step=0.25)
    ls340 = sup.FakeLS340(ta=45.5, tb=47.25)
    dual = "CCR Dual-Heater (Out 2 < 6 K -> Out 1, starting point)"
    cfg = step_cfg(
        mod, (1000.0, 10000.0), [5.0, 8.0], folder,
        zones=list(mod.CCR_ZONE_PRESETS[dual]["zones"]),
        preset_name=dual,
    )
    msgs, g, fake = run_step(mod, ls350, ls340, cfg)
    text = "\n".join(sup.logs(msgs))
    assert not [p for k, p in msgs if k == "error"], text
    assert "Step scan complete: 2 setpoints." in text, text
    assert text.count("STABLE at") == 2, text
    assert "HANDOVER handover_O2_to_O1" in text, text

    # handover safety order: Out 2 off before Out 1 on; both off at the end
    rw = range_writes(ls350)
    i_on2 = rw.index("RANGE 2,5")
    i_off2 = rw.index("RANGE 2,0", i_on2)
    i_on1 = next(i for i, w in enumerate(rw) if w.startswith("RANGE 1,") and w != "RANGE 1,0")
    assert i_on2 < i_off2 < i_on1, rw
    assert set(rw[-2:]) == {"RANGE 1,0", "RANGE 2,0"}, rw
    assert "*RST" not in " ".join(ls350.writes + ls340.writes)
    assert ls350.closed                # session closed by safe_shutdown

    paths = companion_paths(cfg)
    assert not os.path.exists(os.path.splitext(cfg['filepath'])[0] + "_LS340.csv")
    # L: main file, CCR header line + sensor mapping, A/B + dropout columns last
    rows = read_csv(paths['main'])
    assert all("".join(r).isascii() for r in rows)
    comments = [r[0] for r in rows if r and r[0].startswith("#")]
    text = " ".join(comments)
    assert "PICA CCR module" in text and "Step_Frequency_Scan_CCR_" in text
    assert "LS340 labels: A = Cold Head, B = Sample Stage" in text
    assert "LS340: LSCI,MODEL340,FAKE,1.0" in text
    ccr_line = [c for c in comments if c.startswith("# CCR module:")]
    assert len(ccr_line) == 1 and os.path.basename(mod.__file__) in ccr_line[0]
    assert "LS340 A = cold head, LS340 B = sample stage" in ccr_line[0]
    assert "_diagnostics.csv" in ccr_line[0] and "_metadata.json" in ccr_line[0]
    header, data = data_rows(rows)
    assert header[-3:] == sup.CCR_COLUMNS
    assert "LS340_Flag" not in header
    assert data and all(len(r) == len(header) for r in data)
    assert all(r[-3:] == ["45.5000", "47.2500", "0"] for r in data)
    meas = [r for r in data if r[header.index("Measuring")] == "1"]
    assert len(meas) == 4 and {r[header.index("Freq_Hz")] for r in meas} == {"1000", "10000"}
    assert all(float(r[header.index("Cp_F")]) > 0 for r in meas)
    assert {r[header.index("Target_K")] for r in meas} == {"5.0000", "8.0000"}

    # M: diagnostics (COMMON BLOCK CCRDiagnosticsFile), one row per main row
    drows = read_csv(paths['diag'])
    dh = diag_header(mod, "Cp_F")
    ddata = drows[drows.index(dh) + 1:]
    assert len(ddata) == len(data)
    assert [r[dh.index("Timestamp")] for r in ddata] == [r[0] for r in data]
    assert all(r[dh.index("LS340_Dropout")] == "0" for r in ddata)
    assert all(r[dh.index("T_ColdHead_LS340A (K)")] == "45.5000" for r in ddata)
    assert any("handover_O2_to_O1" in r[dh.index("Event")] for r in ddata)
    cps = [r[dh.index("Measured Cp_F")] for r in ddata]
    assert sum(1 for c in cps if c != "NaN" and float(c) > 0) == 4
    # extra columns (wide pre-port diagnostics kept, 20 Dec 2026; Stage 4 active PID last)
    assert dh[-14:] == ["Step", "Target_K", "Phase", "Ramp_Goal_K", "Ramp_Rate_K_min",
                        "Heater1_W", "Heater2_W", "Freq_Hz", "D", "Analyzer_Status",
                        "Active_P", "Active_I", "Active_D", "Active_MOUT_pct"]
    assert all(len(r) == len(dh) for r in ddata)
    assert all("".join(r).isascii() for r in drows)
    col = {c: dh.index(c) for c in dh[-14:]}
    for r, m in zip(ddata, data):              # same values as the main file row
        assert r[col["Step"]] == m[header.index("Step")]
        assert r[col["Target_K"]] == m[header.index("Target_K")]
        assert r[col["Phase"]] == m[header.index("Phase")] and r[col["Phase"]]
        assert r[col["Freq_Hz"]] == m[header.index("Freq_Hz")]
        for c in ("Ramp_Goal_K", "Ramp_Rate_K_min", "Heater1_W", "Heater2_W"):
            assert r[col[c]] != "NaN" and float(r[col[c]]) >= 0, (c, r)
    dmeas = [r for r in ddata if r[col["Freq_Hz"]]]
    assert len(dmeas) == 4 and {r[col["Freq_Hz"]] for r in dmeas} == {"1000", "10000"}
    assert {r[col["Step"]] for r in dmeas} == {"1", "2"}
    assert {r[col["Target_K"]] for r in dmeas} == {"5.0000", "8.0000"}
    assert all(r[col["D"]] != "NaN" and r[col["Analyzer_Status"]] != "" for r in dmeas)
    others = [r for r in ddata if not r[col["Freq_Hz"]]]
    assert others and all(r[col["D"]] == "NaN" and r[col["Analyzer_Status"]] == ""
                          for r in others)
    assert {r[col["Ramp_Goal_K"]] for r in ddata} >= {"5.0000", "8.0000"}
    assert any(float(r[col["Heater1_W"]]) + float(r[col["Heater2_W"]]) > 0 for r in ddata)

    # M: metadata JSON (COMMON BLOCK CCRRunMetadata)
    meta = load_meta(cfg)
    assert meta['end_status'] == "complete" and meta['end_time'] and meta['start_time']
    assert meta['program_file'] == os.path.basename(mod.__file__)
    assert meta['program_version'] == mod.StepFreqScanCCRGUI.PROGRAM_VERSION
    assert meta['pica_version'] == sup.pica_version_text()
    assert set(meta['instruments_idn']) == {"LS350", "LS340", mod.ANALYZER_NAME}
    assert meta['instruments_idn']['LS340'] == "LSCI,MODEL340,FAKE,1.0"
    assert meta['ccr_sensor_mapping']['LS340 A'] == "cold head"
    assert meta['ccr_sensor_mapping']['LS340 B'] == "sample stage"
    assert "passive_mode" not in meta
    assert meta['parameters']['setpoints'] == [5.0, 8.0]
    assert meta['parameters']['label_a'] == "Cold Head"
    assert meta['files']['diagnostics'] == os.path.basename(paths['diag'])
    assert meta['files']['stabilisation_summary'] == os.path.basename(paths['summary'])
    assert meta['points_measured'] == 4

    # stabilisation summary: one row per setpoint
    sheader, sdata = data_rows(read_csv(paths['summary']))
    assert [r[sheader.index("Outcome")] for r in sdata] == ["stable", "stable"]

    # per-setpoint sweep files
    out = {}
    for step_no, t in ((1, 5.0), (2, 8.0)):
        for suf in sweep_suffixes:
            p = os.path.join(folder, f"{cfg['base']}_S{step_no:02d}_{t:.2f}K{suf}")
            assert os.path.exists(p), p
            out[(step_no, suf)] = p
    assert fake.CALLS["measured"] == [1000.0, 10000.0, 1000.0, 10000.0]
    return out, cfg


def check_ls340_dropout(mod):
    """LS340 silent after Start: run completes, A/B NaN + LS340_Dropout = 1
    in every row of the main file and the diagnostics CSV."""
    cfg = step_cfg(mod, (1000.0,), [5.0])
    msgs, _g, _f = run_step(mod, FollowLS350(t0=4.8), DeadLS340(), cfg)
    assert not [p for k, p in msgs if k == "error"], sup.logs(msgs)
    header, data = data_rows(read_csv(cfg['filepath']))
    assert data
    assert all(r[-3:] == ["NaN", "NaN", "1"] for r in data)
    drows = read_csv(companion_paths(cfg)['diag'])
    dh = diag_header(mod, "Cp_F")
    ddata = drows[drows.index(dh) + 1:]
    assert len(ddata) == len(data)
    assert all(r[dh.index("LS340_Dropout")] == "1" for r in ddata)
    assert all("ls340_dropout" in r[dh.index("Event")] for r in ddata)
    assert load_meta(cfg)['end_status'] == "complete"


def check_dropout_recovers(mod):
    """Issue #53 I/M, as the sibling dielectric CCR modules: the LS340 stops
    answering for sweep points 2..4 and comes back. Rows keep coming with
    NaN + LS340_Dropout = 1 only while it is silent, the recovery (device
    clear, *CLS, reopen; no *RST) is logged, the diagnostics CSV flags the
    same rows and the metadata JSON is finalised."""
    dead = (2, 4)
    freqs = (1000.0, 2000.0, 5000.0, 10000.0, 20000.0)
    cfg = step_cfg(mod, freqs, [5.0])
    msgs, ls340 = sup.run_dropout(mod, GUI_CLASS, FollowLS350(t0=4.8), cfg, dead=dead)
    assert not [p for k, p in msgs if k == "error"], sup.logs(msgs)
    header, data = data_rows(read_csv(cfg['filepath']))
    im = header.index("Measuring")
    meas = [r for r in data if r[im] == "1"]
    assert len(meas) == len(freqs)
    want_meas = ["1" if dead[0] <= k <= dead[1] else "0" for k in range(1, len(freqs) + 1)]
    assert [r[-1] for r in meas] == want_meas
    assert all(r[-1] == "0" for r in data if r[im] == "0")   # stabilising rows: LS340 alive
    for r in data:
        if r[-1] == "1":
            assert r[-3:-1] == ["NaN", "NaN"]
        else:
            assert r[-3:-1] == ["45.5000", "47.2500"]
    assert not any("RST" in c.upper() for c in ls340.log), ls340.log
    last = len(ls340.log) - 1 - ls340.log[::-1].index("<device clear>")
    assert ls340.log[last + 1:last + 3] == ["*CLS", "*IDN?"]
    text = "\n".join(sup.logs(msgs))
    assert "could not reopen" in text and "session reopened" in text, text
    drows = read_csv(companion_paths(cfg)['diag'])
    dh = diag_header(mod, "Cp_F")
    ddata = drows[drows.index(dh) + 1:]
    assert [r[dh.index("LS340_Dropout")] for r in ddata] == [r[-1] for r in data]
    meta = load_meta(cfg)
    assert meta['end_status'] == "complete" and meta['end_time']
    assert meta['points_measured'] == len(freqs)


def check_skip_first_setpoint(mod, first_sweep_suffix):
    cfg = step_cfg(mod, (1000.0,), [5.0, 6.0])
    msgs, _g, fake = run_step(mod, FollowLS350(t0=4.8), sup.FakeLS340(), cfg,
                              before=lambda g: g.cmd_queue.put(("skip", None)))
    text = "\n".join(sup.logs(msgs))
    assert "Setpoint 5 K skipped" in text, text
    sheader, sdata = data_rows(read_csv(companion_paths(cfg)['summary']))
    assert [r[sheader.index("Outcome")] for r in sdata] == ["skipped", "stable"]
    assert not os.path.exists(os.path.join(cfg['out_dir'], f"{cfg['base']}_S01_5.00K{first_sweep_suffix}"))
    assert os.path.exists(os.path.join(cfg['out_dir'], f"{cfg['base']}_S02_6.00K{first_sweep_suffix}"))
    assert fake.CALLS["measured"] == [1000.0]


def check_pause_resume_pins_setpoint(mod):
    ls350 = FollowLS350(t0=20.0)
    rm = sup.FakeRM({sup.LS350_ADDR: ls350})
    ctl = mod.LS350Control(resource_manager=rm, sleep_fn=lambda s: None)
    ctl.connect(sup.LS350_ADDR)
    ls350.state["SETP? 1"] = "21.5"
    hs = mod.HandoverState(active_zone=2, active_output=1)
    g = object.__new__(getattr(mod, GUI_CLASS))
    import queue
    g.cmd_queue, g.data_queue = queue.Queue(), queue.Queue()
    run = mod._StepRun(ls350=ctl, hstate=hs, zones=list(mod.ZONES_CCR_DUAL), run_outputs=(1, 2),
                       paused=False, skip=False, ramping=True, ramp_goal=30.0, ramp_rate=1.5,
                       target=30.0)
    ls350.writes.clear()
    g.cmd_queue.put(("pause", None))
    g._drain_commands(run)
    assert run.paused and ls350.writes == ["RAMP 1,0,0", "SETP 1,21.500"], ls350.writes
    ls350.writes.clear()
    g.cmd_queue.put(("resume", None))
    g._drain_commands(run)
    assert not run.paused
    assert ls350.writes == ["RAMP 1,0,0", "SETP 1,21.500", "RAMP 1,1,1.5", "SETP 1,30.000"], ls350.writes
    kinds = []
    while not g.data_queue.empty():
        kinds.append(g.data_queue.get_nowait()[0])
    assert kinds.count("pause_state") == 2


def check_stop_before_heaters(mod):
    cfg = step_cfg(mod, (1000.0,), [5.0])
    ls350 = FollowLS350(t0=4.8)
    msgs, _g, fake = run_step(mod, ls350, sup.FakeLS340(), cfg,
                              before=lambda g: g.stop_event.set())
    assert "heaters were never turned on" in "\n".join(sup.logs(msgs))
    assert ls350.heater_enabling_writes() == [], ls350.writes     # only the off-writes
    assert fake.CALLS["measured"] == []


def check_safety_cutoff(mod):
    cfg = step_cfg(mod, (1000.0,), [10.0], cutoff=20.0)
    ls350 = FollowLS350(t0=9.8, krdg_override=lambda n: 25.0 if n > 6 else None)
    msgs, _g, _f = run_step(mod, ls350, sup.FakeLS340(), cfg)
    text = "\n".join(sup.logs(msgs))
    assert "SAFETY CUTOFF" in text, text
    assert set(range_writes(ls350)[-2:]) == {"RANGE 1,0", "RANGE 2,0"}
    assert load_meta(cfg)['end_status'].startswith("safety cutoff")


def check_timeout_still_sweeps(mod, sweep_suffix):
    # T never moves (step 0): the 0.6 s timeout fires, the sweep still runs
    cfg = step_cfg(mod, (1000.0,), [9.0], stab_timeout=0.01)
    msgs, _g, fake = run_step(mod, FollowLS350(t0=8.0, step=0.0), sup.FakeLS340(), cfg)
    text = "\n".join(sup.logs(msgs))
    assert "STABILISATION TIMEOUT at 9 K" in text, text
    sheader, sdata = data_rows(read_csv(companion_paths(cfg)['summary']))
    assert [r[sheader.index("Outcome")] for r in sdata] == ["timeout"]
    assert os.path.exists(os.path.join(cfg['out_dir'], f"{cfg['base']}_S01_9.00K{sweep_suffix}"))
    assert fake.CALLS["measured"] == [1000.0]


def check_heater_rule_reaches_worker(mod):
    """Opt-in rule on, heater output flat (fake HTR? is constant): still stable."""
    cfg = step_cfg(mod, (1000.0,), [5.0], heater_rule=True)
    msgs, _g, _f = run_step(mod, FollowLS350(t0=4.8), sup.FakeLS340(), cfg)
    text = "\n".join(sup.logs(msgs))
    assert "STABLE at 5 K" in text and "heater +0.00 %/min" in text, text


def check_gui_source(mod_rel):
    """Static checks on the GUI part: no LS340 connect(), no modal dialog in
    the worker, big-readout selector inherited, ASCII headers."""
    with open(os.path.join(sup.ROOT, mod_rel), encoding="utf-8") as f:
        text = f.read()
    gui = text.split("# END OF CCR COMMON BLOCK", 1)[1]
    assert "ls340.connect(" not in gui
    assert "_render_temp_display" in gui and "Big readout:" in gui
    worker = gui[gui.index("    def _run_worker(self, cfg):"):gui.index("    def _process_data_queue(self):")]
    assert "messagebox" not in worker
    assert "EXPERIMENTAL / UNTESTED" in text[:1500] and "20 Dec 2026" in text[:4000]
