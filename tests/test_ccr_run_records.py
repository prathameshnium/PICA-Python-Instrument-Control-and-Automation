"""CCR run records, active PID diagnostics, and dielectric TLIMIT once.

Covers all 10 CCR heating programs using lab-formatted LS350/LS340 replies
(section 0):
  1. metadata `heater_settings` (18 keys) via one common-block builder,
     preserving `parameters` untouched;
  2. metadata `heater_changes` (capped at 500 + `heater_changes_not_listed`)
     via `_note_heater_change(what, **values)` for live zone apply (only when
     really applied), handover, auto-upshift, and zone change;
  3. `finish()` preserves both blocks; a failed metadata or diagnostics write
     (full disk / lost drive) never stops, slows, or blocks a run;
  4. diagnostics CSV appends `Active_P`, `Active_I`, `Active_D`,
     `Active_MOUT_pct` last (old columns unmoved), tracking last-sent values
     across upshift and MOUT ramp-down, and `NaN` when no output is active;
  5. live zone table apply writes a note in the main data file's Note/Event
     column (no new column in any main data file);
  6. with TLIMIT box off, all 4 dielectric heating programs log the
     TLIMIT-below-target warning once, not twice;
  7. PlotterUtil_GUI and Data_Stitching_GUI still read main & diagnostics CSVs.
"""

import builtins
import csv
import errno
import importlib.util
import inspect
import json
import math
import os
import sys
import time
from pathlib import Path

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
TESTS = os.path.dirname(os.path.abspath(__file__))
for p in (ROOT, TESTS):
    if p not in sys.path:
        sys.path.insert(0, p)

import test_t_control_ccr_heater_trip as ht  # noqa: E402
import test_ccr_dead_bus_shutdown as dead_bus  # noqa: E402
import ccr_dielectric_test_support as diel_sup  # noqa: E402
import step_freq_ccr_test_support as step_sup  # noqa: E402
from pica.utils import Data_Stitching_GUI as stitch_mod  # noqa: E402


ALL_10_HEATING = ht._ALL_10_HEATING
KEITHLEY_5 = ht._KEITHLEY_HEATING
STEP_2 = ht._STEP_HEATING
DIEL_4 = tuple(r for r in ALL_10_HEATING if r != ht._T_CONTROL and r not in KEITHLEY_5)
TSCAN_2 = tuple(r for r in DIEL_4 if r not in STEP_2)

ACTIVE_PID_COLS = ["Active_P", "Active_I", "Active_D", "Active_MOUT_pct"]
HEATER_SETTINGS_KEYS = {
    "preset", "zones", "mode",
    "out1_limit_A", "out1_full_W", "out1_resistance_ohm", "out1_display",
    "out1_limit_changed_by_program",
    "rate_asked", "rate_applied", "rate_cap_on", "rate_table", "lag_guard", "match_pid_to_limit", "keep_power_at_zone_change", "rate_by_temperature",
    "tlimit", "curve_upper_limit_K", "out2_display", "out3_mode", "out4_mode",
}

DUAL_PRESET = "CCR 1, dual-heater (Out 2 <= 6 K -> Out 1, matched power)"


def _read_csv(path):
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.reader(f))


def _diag_table(path):
    rows = _read_csv(path)
    h = next(i for i, r in enumerate(rows) if r and r[0] == "Timestamp")
    return rows[h], rows[h + 1:]


def _main_table(path):
    rows = _read_csv(path)
    h = next(i for i, r in enumerate(rows) if r and r[0] == "Timestamp")
    return rows[h], rows[h + 1:]


def _find_run_files(folder):
    meta_paths = sorted(Path(folder).glob("*_metadata.json"))
    diag_paths = sorted(Path(folder).glob("*_diagnostics.csv"))
    assert len(meta_paths) == 1, meta_paths
    assert len(diag_paths) == 1, diag_paths
    meta_path = str(meta_paths[0])
    diag_path = str(diag_paths[0])
    main_path = meta_path[:-len("_metadata.json")] + ".csv"
    assert os.path.exists(main_path), main_path
    return main_path, diag_path, meta_path


def _lab_ls350_replies(init_tl=None, crv_limit=325.0, out3_mode="1,1,0", out4_mode="0,0,0"):
    tl = {"A": 355, "B": 1, "C": 0, "D": 0}
    if init_tl:
        tl.update(init_tl)
    return {
        "*IDN?": "LSCI,MODEL350,LSA2503,1.7\r\n",
        "HTRSET? 1": "1,2,+0.100,1\r\n",
        "HTRSET? 2": "1,0,+1.732,1\r\n",
        "OUTMODE? 1": "0,0,0\r\n",
        "OUTMODE? 2": "0,0,0\r\n",
        "OUTMODE? 3": f"{out3_mode}\r\n",
        "OUTMODE? 4": f"{out4_mode}\r\n",
        "RANGE? 1": "0\r\n",
        "RANGE? 2": "0\r\n",
        "HTR? 1": "+010.0\r\n",
        "HTR? 2": "+000.0\r\n",
        "MOUT? 1": "+000.00\r\n",
        "MOUT? 2": "+000.00\r\n",
        "PID? 1": "+0000.5,+0004.0,+000.0\r\n",
        "PID? 2": "+0010.0,+0002.0,+000.0\r\n",
        "SETP? 1": "+163.201\r\n",
        "SETP? 2": "+163.201\r\n",
        "RAMP? 1": "0,+0.000\r\n",
        "RAMP? 2": "0,+0.000\r\n",
        "HTRST? 1": "0\r\n",
        "HTRST? 2": "0\r\n",
        "RDGST? A": "000\r\n",
        "INCRV? A": "21\r\n",
        "CRVHDR? 21": f"CX-1050-CU     ,X12345    ,4,+{crv_limit:.3f},1\r\n",
        "TLIMIT? A": f"+{tl['A']:04d}\r\n",
        "TLIMIT? B": f"+{tl['B']:04d}\r\n",
        "TLIMIT? C": f"+{tl['C']:04d}\r\n",
        "TLIMIT? D": f"+{tl['D']:04d}\r\n",
    }


def _run_basic_program(
    rel,
    tmp_path,
    monkeypatch,
    *,
    tlimit_on=True,
    cutoff=315.0,
    target=25.0,
    init_tlimit=None,
    change_out1=False,
    out1_code=3,
    out1_user=0.0,
):
    """Run one of the 10 heating programs against a lab-formatted LS350/LS340."""
    tl = {"A": 355, "B": 1, "C": 0, "D": 0}
    if init_tlimit:
        tl.update(init_tlimit)
    popups = []

    if rel == ht._T_CONTROL:
        mod_rel, cls = ht.sup.CCR_MODULES[0]
        mod, g, _root = ht.sup.build_gui(mod_rel, cls)
        monkeypatch.setattr(mod, "messagebox", ht._PopupRecorder(popups))

        class Sim350(ht._LabFormattedLS350):
            def __init__(self):
                super().__init__(t0=10.0)
                self.tlimit = dict(tl)
                self.outmode[3] = "1,1,0"
                self.outmode[4] = "0,0,0"
                self.crvhdr[21] = "CX-1050-CU     ,X12345    ,4,+325.000,1"
                self.htrset = {1: "1,2,+0.100,1", 2: "1,0,+1.732,1"}

            def write(self, cmd):
                if cmd.startswith("HTRSET "):
                    self.sent.append(cmd)
                    parts = [p.strip() for p in cmd[7:].split(",")]
                    self.htrset[int(parts[0])] = ",".join(parts[1:])
                    return
                super().write(cmd)

            def query(self, cmd):
                if cmd.startswith("HTRSET? "):
                    return self.htrset[int(cmd.split()[1])] + "\r\n"
                return super().query(cmd)

        sim = Sim350()
        g.save_dir = str(tmp_path)
        g.ctrl_mode_var.set(mod.CTRL_350)
        g._on_ctrl_mode_changed()
        g.tlimit_var.set(tlimit_on)
        g.entries["max_temp"].delete(0, "end")
        g.entries["max_temp"].insert(0, f"{cutoff:g}")
        g.entries["target"].delete(0, "end")
        g.entries["target"].insert(0, f"{target:g}")
        if change_out1:
            g.htr_edit_var.set(True)
            g.htr_cur_var.set(mod.OUT1_CODE_TO_CURRENT_LABEL[out1_code])
            if out1_code == 0:
                g.htr_user_entry.delete(0, "end")
                g.htr_user_entry.insert(0, f"{out1_user:g}")
        g.ls350.rm = g.ls340.rm = ht.RM(s350=sim)
        g.ls350._sleep = lambda s: None
        g.logs, g.status = [], []
        g.log = g.logs.append
        g._set_status = lambda text, color=None: g.status.append(text)
        g._schedule_poll = lambda ms: None
        g.ls350.connect("GPIB0::12::INSTR")
        g._read_heater_setup(quiet=True)
        g.start_ramp()
        assert g.is_running, g.logs
        g._monitoring_tick()
        g.stop_ramp()
        main_p, diag_p, meta_p = _find_run_files(tmp_path)
        return mod, main_p, diag_p, meta_p, list(g.logs), list(sim.sent)

    if rel in KEITHLEY_5:
        mod = dead_bus.S.load(rel)
        monkeypatch.setattr(mod, "messagebox", ht._PopupRecorder(popups))
        real_write = dead_bus.Session.write
        real_ls350 = dead_bus.ls350_device
        real_ls340 = dead_bus.ls340_device
        outmodes = {1: "0,0,0", 2: "0,0,0", 3: "1,1,0", 4: "0,0,0"}
        ranges = {1: 0, 2: 0}

        def ls350_dev():
            dev = real_ls350()
            dev.replies.update(_lab_ls350_replies(tl))
            return dev

        def ls340_dev():
            dev = real_ls340()
            dev.replies.update({
                "KRDG? A": "+297.223E+0\r\n",
                "KRDG? B": "+296.500E+0\r\n",
                "HTRST?": "00\r\n",
                "RANGE?": "0\r\n",
            })
            return dev

        def write(self, cmd):
            real_write(self, cmd)
            if self.addr == dead_bus.LS350:
                head, _, args = cmd.partition(" ")
                parts = [p.strip() for p in args.split(",")]
                if head == "OUTMODE" and len(parts) >= 4:
                    outmodes[int(parts[0])] = ",".join(parts[1:])
                    ht._apply_lab_outmode_rule(outmodes, ranges, cmd)
                    for n in (1, 2):
                        self.dev.replies[f"OUTMODE? {n}"] = f"{outmodes[n]}\r\n"
                        self.dev.replies[f"RANGE? {n}"] = f"{ranges[n]}\r\n"
                elif head == "RANGE" and len(parts) == 2:
                    ranges[int(parts[0])] = int(parts[1])
                    self.dev.replies[f"RANGE? {parts[0]}"] = f"{parts[1]}\r\n"
                elif head == "SETP" and len(parts) == 2:
                    self.dev.replies[f"SETP? {parts[0]}"] = f"{float(parts[1]):+08.3f}\r\n"
                elif head == "HTRSET" and len(parts) == 5:
                    self.dev.replies[f"HTRSET? {parts[0]}"] = ",".join(parts[1:]) + "\r\n"
                elif head == "PID" and len(parts) == 4:
                    self.dev.replies[f"PID? {parts[0]}"] = (
                        f"{float(parts[1]):+07.1f},{float(parts[2]):+07.1f},{float(parts[3]):+06.1f}\r\n"
                    )
                elif head == "MOUT" and len(parts) == 2:
                    self.dev.replies[f"MOUT? {parts[0]}"] = f"{float(parts[1]):+07.2f}\r\n"

        extra_cfg = {}
        if change_out1:
            extra_cfg.update({
                "change_out1_limit": True,
                "out1_limit_code": out1_code,
                "out1_user_current": out1_user,
            })

        with monkeypatch.context() as mp:
            mp.setattr(dead_bus, "ls350_device", ls350_dev)
            mp.setattr(dead_bus, "ls340_device", ls340_dev)
            mp.setattr(dead_bus.Session, "write", write)
            r = dead_bus.run_worker(
                rel, mp, tmp_path, (), after=2,
                tlimit=tlimit_on, cutoff=cutoff, target_t=target,
                temps=lambda n: 10.0 + 0.5 * n, **extra_cfg,
            )
        errors = [p for k, p in r.msgs if k == "error"]
        assert not errors, (rel, errors)
        main_p, diag_p, meta_p = _find_run_files(tmp_path)
        logs = [str(p) for k, p in r.msgs if k == "log"]
        return mod, main_p, diag_p, meta_p, logs, list(r.ls350.log)

    # Dielectric (T-scan or Step scan)
    mod = diel_sup.load(rel)
    monkeypatch.setattr(mod, "messagebox", ht._PopupRecorder(popups))
    is_step = rel in STEP_2

    class LabDielLS350(step_sup.FollowLS350 if is_step else diel_sup.FakeLS350):
        def __init__(self):
            if is_step:
                super().__init__(t0=10.0, step=5.0)
            else:
                super().__init__(t0=10.0, goal=target, step=5.0)
            rep = _lab_ls350_replies(tl)
            rep.pop("SETP? 1", None)
            rep.pop("SETP? 2", None)
            rep.pop("RAMP? 1", None)
            rep.pop("RAMP? 2", None)
            self.state.update(rep)

        def write(self, cmd):
            super().write(cmd)
            head, _, args = cmd.partition(" ")
            parts = [p.strip() for p in args.split(",")]
            if head == "OUTMODE" and len(parts) >= 4:
                om = {1: self.state["OUTMODE? 1"].strip(), 2: self.state["OUTMODE? 2"].strip()}
                rm = {1: int(self.state["RANGE? 1"].strip()), 2: int(self.state["RANGE? 2"].strip())}
                ht._apply_lab_outmode_rule(om, rm, cmd)
                for n in (1, 2):
                    self.state[f"OUTMODE? {n}"] = f"{om[n]}\r\n"
                    self.state[f"RANGE? {n}"] = f"{rm[n]}\r\n"
            elif head == "TLIMIT" and len(parts) == 2:
                self.state[f"TLIMIT? {parts[0].upper()}"] = f"+{int(float(parts[1])):04d}\r\n"
            elif head == "HTRSET" and len(parts) == 5:
                self.state[f"HTRSET? {parts[0]}"] = ",".join(parts[1:]) + "\r\n"

    ls350 = LabDielLS350()
    ls340 = diel_sup.FakeLS340()
    extra_cfg = {}
    if change_out1:
        extra_cfg.update({
            "change_out1_limit": True,
            "out1_limit_code": out1_code,
            "out1_user_current": out1_user,
        })
    if is_step:
        cfg = step_sup.step_cfg(
            mod, (1000.0,), [target], str(tmp_path),
            soak=0.2, poll=0.01, tol=5.0, drift=100.0,
            cutoff=cutoff, tlimit=tlimit_on, **extra_cfg,
        )
        msgs, _g, _fake = step_sup.run_step(mod, ls350, ls340, cfg)
    else:
        cfg = diel_sup.heating_cfg(
            mod, (1000.0,), target=target, folder=str(tmp_path), rate=5.0,
            dwell=0.0, delay=0.005, tol=5.0, cutoff=cutoff, tlimit=tlimit_on, **extra_cfg,
        )
        fake = diel_sup.fake_adapter_class(mod)
        g = diel_sup.make_gui(mod, "DielectricCCRHeatingGUI", ls350, ls340, fake)
        try:
            msgs = diel_sup.run_worker(g, cfg, timeout=60.0)
        finally:
            g._restore()
    errors = [p for k, p in msgs if k == "error"]
    assert not errors, (rel, errors)
    main_p, diag_p, meta_p = _find_run_files(tmp_path)
    logs = [str(p) for k, p in msgs if k == "log"]
    return mod, main_p, diag_p, meta_p, logs, list(ls350.writes)


# ----------------------------------------------------------------- 1. All 10: heater_settings + diagnostics + main CSV


@pytest.mark.parametrize("rel", ALL_10_HEATING, ids=lambda r: os.path.basename(r)[:-7])
def test_all_10_heater_settings_and_diagnostics_columns(rel, tmp_path, monkeypatch):
    """All 10 heating programs write valid JSON with heater_settings, keep parameters,
    append Active_P/I/D/MOUT_pct last in diagnostics, and add no column to main CSV."""
    mod, main_p, diag_p, meta_p, _logs, _writes = _run_basic_program(
        rel, tmp_path, monkeypatch, tlimit_on=True, cutoff=315.0, target=25.0,
    )
    raw = Path(meta_p).read_text(encoding="utf-8")
    assert raw.isascii()
    meta = json.loads(raw)

    assert "parameters" in meta and isinstance(meta["parameters"], dict)
    assert meta["end_time"] and meta["end_status"]
    assert "heater_settings" in meta and "heater_changes" in meta
    hs = meta["heater_settings"]
    assert set(hs.keys()) == HEATER_SETTINGS_KEYS
    assert hs["preset"] == mod.DEFAULT_CCR_PRESET
    assert hs["mode"] == "zones"
    assert len(hs["zones"]) == 3
    for row in hs["zones"]:
        assert set(row.keys()) == {"up_to_K", "heater", "out1", "out2"}
        for key in ("out1", "out2"):
            assert set(row[key].keys()) == {"P", "I", "D", "MOUT", "range"}
    assert hs["out1_limit_A"] == pytest.approx(1.0)
    assert hs["out1_full_W"] == pytest.approx(25.0)
    assert hs["out1_resistance_ohm"] == pytest.approx(25.0)
    assert hs["out1_display"] == "current"
    assert hs["out1_limit_changed_by_program"] is False
    assert hs["out2_display"] == "current"
    assert hs["tlimit"] == {
        "read": {"A": 355.0, "B": 1.0, "C": 0.0, "D": 0.0},
        "written": {"A": 315.0},
    }
    assert hs["curve_upper_limit_K"] == pytest.approx(325.0)
    assert hs["out3_mode"] == 1
    assert hs["out4_mode"] == 0
    assert isinstance(hs["rate_cap_on"], bool)
    assert isinstance(hs["lag_guard"], bool)
    assert isinstance(hs["rate_table"], str) and hs["rate_table"]

    # Diagnostics CSV: 4 new columns LAST, old columns unmoved, values = last sent
    dh, drows = _diag_table(diag_p)
    assert drows, rel
    assert dh[:19] == [c if c != "Measured" else dh[14] for c, _k, _f in mod.CCRDiagnosticsFile.FIELDS]
    assert dh[-4:] == ACTIVE_PID_COLS
    if rel in STEP_2:
        assert dh[19:-4] == [
            "Step", "Target_K", "Phase", "Ramp_Goal_K", "Ramp_Rate_K_min",
            "Heater1_W", "Heater2_W", "Freq_Hz", "D", "Analyzer_Status",
        ]
    else:
        assert dh[19:-4] == ["Heater1_W", "Heater2_W"]
    for r in drows:
        assert len(r) == len(dh)
        assert float(r[dh.index("Active_P")]) == pytest.approx(30.0)
        assert float(r[dh.index("Active_I")]) == pytest.approx(10.0)
        assert float(r[dh.index("Active_D")]) == pytest.approx(0.0)
        assert float(r[dh.index("Active_MOUT_pct")]) == pytest.approx(10.0)

    # Main CSV gets NO new column (none of the Active_* columns)
    mh, mrows = _main_table(main_p)
    assert mrows
    for col in ACTIVE_PID_COLS:
        assert col not in mh
    assert mh[-3:] == list(mod.CCR_MAIN_COLUMNS)


@pytest.mark.parametrize("rel", [ht._T_CONTROL, KEITHLEY_5[0], TSCAN_2[0], STEP_2[0]],
                         ids=lambda r: os.path.basename(r)[:-7])
def test_out1_limit_changed_by_program_flag(rel, tmp_path, monkeypatch):
    """heater_settings records out1_limit_changed_by_program=True and updated A/W."""
    _mod, _main, _diag, meta_p, _logs, _writes = _run_basic_program(
        rel, tmp_path, monkeypatch, change_out1=True, out1_code=3,
    )
    hs = json.loads(Path(meta_p).read_text(encoding="utf-8"))["heater_settings"]
    assert hs["out1_limit_changed_by_program"] is True
    assert hs["out1_limit_A"] == pytest.approx(1.414)
    assert hs["out1_full_W"] == pytest.approx(1.414 ** 2 * 25.0, rel=1e-3)


# ----------------------------------------------------------------- 2. All 10: heater_changes + upshift + MOUT bleed + live zone note


def _run_events_program(rel, tmp_path, monkeypatch, *, setup_mod=None, logs_out=None):
    """Drive handover, auto-upshift, MOUT bleed, zone change, refused live zones,
    and accepted live zones on one of the 10 heating programs."""
    popups = []
    # Custom zones:
    #   Z1 <= 6 K:   Out 2 R5 (P=10, I=2, D=0, M=0)
    #   Z2 <= 18 K:  Out 1 R4 (P=15, I=4, D=0, M=auto)  -> triggers handover + MOUT bleed, then upshift R4->R5
    #   Z3 <= 350 K: Out 1 R5 (P=0.5, I=4, D=0, M=auto) -> triggers zone change
    zones = [
        (6.0, 2, (15.0, 4.0, 0.0, "auto", 4), (10.0, 2.0, 0.0, 0.0, 5)),
        (18.0, 1, (15.0, 4.0, 0.0, "auto", 4), (10.0, 2.0, 0.0, 0.0, 5)),
        (350.0, 1, (0.5, 4.0, 0.0, "auto", 5), (10.0, 2.0, 0.0, 0.0, 5)),
    ]
    live_zones = [
        (6.0, 2, (15.0, 4.0, 0.0, "auto", 4), (10.0, 2.0, 0.0, 0.0, 5)),
        (18.0, 1, (15.0, 4.0, 0.0, "auto", 4), (10.0, 2.0, 0.0, 0.0, 5)),
        (350.0, 1, (2.5, 6.0, 0.0, 5.0, 5), (10.0, 2.0, 0.0, 0.0, 5)),
    ]
    refused_both_zones = [
        (350.0, 3, (15.0, 4.0, 0.0, 0.0, 4), (10.0, 2.0, 0.0, 0.0, 5)),
    ]

    if rel == ht._T_CONTROL:
        mod_rel, cls = ht.sup.CCR_MODULES[0]
        mod, g, _root = ht.sup.build_gui(mod_rel, cls)
        if setup_mod is not None:
            setup_mod(mod)
        monkeypatch.setattr(mod, "messagebox", ht._PopupRecorder(popups))
        orig_hd = mod.handover_decision
        monkeypatch.setattr(mod, "handover_decision", lambda *a, **kw: orig_hd(*a, sat_upshift_s=0.0, **kw))
        orig_mb = mod.mout_bleed_due
        monkeypatch.setattr(mod, "mout_bleed_due", lambda *a, **kw: orig_mb(*a, duration_s=0.05, **kw))

        class EvSim(ht._LabFormattedLS350):
            def __init__(self):
                super().__init__(t0=5.0)
                self.htr = {1: 99.0, 2: 80.0}
                self.sp = {1: 15.0, 2: 7.0}
                self.tlimit = {"A": 315, "B": 1, "C": 0, "D": 0}
                self.outmode[3] = "0,0,0"

            def query(self, cmd):
                if cmd == "HTR? 1":
                    return f"+{self.htr[1]:05.1f}\r\n"
                if cmd == "HTR? 2":
                    return f"+{self.htr[2]:05.1f}\r\n"
                if cmd == "SETP? 1":
                    return f"+{self.sp[1]:07.3f}\r\n"
                if cmd == "SETP? 2":
                    return f"+{self.sp[2]:07.3f}\r\n"
                return super().query(cmd)

        sim = EvSim()
        g.save_dir = str(tmp_path)
        g.ctrl_mode_var.set(mod.CTRL_350)
        g._on_ctrl_mode_changed()
        g.entries["target"].delete(0, "end")
        g.entries["target"].insert(0, "25")
        g.ls350.rm = g.ls340.rm = ht.RM(s350=sim)
        g.ls350._sleep = lambda s: None
        g.logs, g.status = [], []
        g.log = g.logs.append
        g._set_status = lambda text, color=None: g.status.append(text)
        g._schedule_poll = lambda ms: None
        g.ls350.connect("GPIB0::12::INSTR")
        g._read_heater_setup(quiet=True)
        dual_name = next(k for k in mod.CCR_ZONE_PRESETS if "dual" in k.lower())
        g.preset_var.set(dual_name)
        g._on_preset_selected()
        g._collect_zones = lambda: list(zones)
        g.start_ramp()
        assert g.is_running, g.logs
        # 1) Handover Out 2 -> Out 1 at T=6.5 K (sets MOUT seed & starts bleed)
        sim.temp["A"] = 6.5
        sim.sp[2] = 7.0
        g._monitoring_tick()
        # 2) Auto-upshift Out 1 R4 -> R5 (sat timer starts then fires on next tick)
        sim.temp["A"] = 8.0
        sim.sp[1] = 15.0
        sim.htr[1] = 99.5
        g._monitoring_tick()
        g._monitoring_tick()
        # 3) Wait for MOUT bleed to step down and ramp to 0
        time.sleep(0.06)
        sim.htr[1] = 40.0
        g._monitoring_tick()
        # 4) Zone change at T=20 K
        sim.temp["A"] = 20.0
        sim.sp[1] = 25.0
        g._monitoring_tick()
        # 5) Live zone table: first refused (both outputs), then accepted
        g._collect_zones = lambda: list(refused_both_zones)
        assert g._apply_zone_table() is False
        g._collect_zones = lambda: list(live_zones)
        assert g._apply_zone_table() is True
        sim.temp["A"] = 21.0
        g._monitoring_tick()
        g.stop_ramp()
        if logs_out is not None:
            logs_out.extend(g.logs)
        return mod, _find_run_files(tmp_path)

    if rel in KEITHLEY_5:
        mod = dead_bus.S.load(rel)
        if setup_mod is not None:
            setup_mod(mod)
        monkeypatch.setattr(mod, "messagebox", ht._PopupRecorder(popups))
        orig_hd = mod.handover_decision
        monkeypatch.setattr(mod, "handover_decision", lambda *a, **kw: orig_hd(*a, sat_upshift_s=0.0, **kw))
        orig_mb = mod.mout_bleed_due
        monkeypatch.setattr(mod, "mout_bleed_due", lambda *a, **kw: orig_mb(*a, duration_s=0.05, **kw))

        real_write = dead_bus.Session.write
        real_ls350 = dead_bus.ls350_device
        real_ls340 = dead_bus.ls340_device
        outmodes = {1: "0,0,0", 2: "0,0,0", 3: "0,0,0", 4: "0,0,0"}
        ranges = {1: 0, 2: 0}
        # Temp sequence per KRDG? call (2 calls per loop tick + 2 at start):
        # Start(t0=5.0, t_fresh=5.0), tick1(6.5 -> handover), tick2(8.0 -> sat start),
        # tick3(8.5 -> upshift), tick4(9.0 -> bleed), tick5(20.0 -> zone), tick6(21.0 -> live zones)
        tick_temps = [5.0, 5.0, 6.5, 6.5, 8.0, 8.0, 8.5, 8.5, 9.0, 9.0, 20.0, 20.0, 21.0, 21.0, 21.5, 21.5]
        gui_box = []

        def ls350_dev():
            dev = real_ls350()
            dev.replies.update(_lab_ls350_replies({"A": 315, "B": 1, "C": 0, "D": 0}, out3_mode="0,0,0"))
            dev.replies["HTR? 1"] = "+099.5\r\n"
            dev.replies["HTR? 2"] = "+080.0\r\n"
            dev.replies["SETP? 1"] = "+015.000\r\n"
            dev.replies["SETP? 2"] = "+007.000\r\n"
            return dev

        def ls340_dev():
            dev = real_ls340()
            dev.replies.update({"KRDG? A": "+297.223E+0\r\n", "KRDG? B": "+296.500E+0\r\n", "HTRST?": "00\r\n"})
            return dev

        def write(self, cmd):
            real_write(self, cmd)
            if self.addr == dead_bus.LS350:
                head, _, args = cmd.partition(" ")
                parts = [p.strip() for p in args.split(",")]
                if head == "OUTMODE" and len(parts) >= 4:
                    outmodes[int(parts[0])] = ",".join(parts[1:])
                    ht._apply_lab_outmode_rule(outmodes, ranges, cmd)
                    for n in (1, 2):
                        self.dev.replies[f"OUTMODE? {n}"] = f"{outmodes[n]}\r\n"
                        self.dev.replies[f"RANGE? {n}"] = f"{ranges[n]}\r\n"
                elif head == "RANGE" and len(parts) == 2:
                    ranges[int(parts[0])] = int(parts[1])
                    self.dev.replies[f"RANGE? {parts[0]}"] = f"{parts[1]}\r\n"
                elif head == "PID" and len(parts) == 4:
                    self.dev.replies[f"PID? {parts[0]}"] = (
                        f"{float(parts[1]):+07.1f},{float(parts[2]):+07.1f},{float(parts[3]):+06.1f}\r\n"
                    )
                elif head == "MOUT" and len(parts) == 2:
                    self.dev.replies[f"MOUT? {parts[0]}"] = f"{float(parts[1]):+07.2f}\r\n"

        def temp_fn(n):
            idx = min(n - 1, len(tick_temps) - 1)
            if n == 9:
                time.sleep(0.06)  # allow MOUT bleed to reach 0
            if n == 11 and gui_box:
                # Queue a refused table (both outputs) then an accepted live zone table
                gui_box[0].cmd_queue.put(("apply_zones", list(refused_both_zones)))
                gui_box[0].cmd_queue.put(("apply_zones", list(live_zones)))
            return tick_temps[idx]

        orig_open = dead_bus.S.open_gui if hasattr(dead_bus.S, "open_gui") else None
        del orig_open

        with monkeypatch.context() as mp:
            mp.setattr(dead_bus, "ls350_device", ls350_dev)
            mp.setattr(dead_bus, "ls340_device", ls340_dev)
            mp.setattr(dead_bus.Session, "write", write)
            # Capture GUI instance via _run_worker wrapper
            gui_cls = next(
                v for v in vars(mod).values()
                if isinstance(v, type) and hasattr(v, "_run_worker") and hasattr(v, "_note_heater_change")
            )
            orig_rw = gui_cls._run_worker

            def wrap_rw(self, cfg):
                gui_box.append(self)
                return orig_rw(self, cfg)

            mp.setattr(gui_cls, "_run_worker", wrap_rw)
            r = dead_bus.run_worker(
                rel, mp, tmp_path, (), after=7,
                tlimit=True, cutoff=315.0, target_t=25.0,
                zones=list(zones), preset_name=DUAL_PRESET,
                temps=temp_fn,
            )
        errors = [p for k, p in r.msgs if k == "error"]
        assert not errors, (rel, errors)
        if logs_out is not None:
            logs_out.extend(str(p) for k, p in r.msgs if k == "log")
        return mod, _find_run_files(tmp_path)

    # Dielectric (T-scan or Step scan)
    mod = diel_sup.load(rel)
    if setup_mod is not None:
        setup_mod(mod)
    monkeypatch.setattr(mod, "messagebox", ht._PopupRecorder(popups))
    orig_hd = mod.handover_decision
    monkeypatch.setattr(mod, "handover_decision", lambda *a, **kw: orig_hd(*a, sat_upshift_s=0.0, **kw))
    orig_mb = mod.mout_bleed_due
    monkeypatch.setattr(mod, "mout_bleed_due", lambda *a, **kw: orig_mb(*a, duration_s=0.05, **kw))
    is_step = rel in STEP_2
    gui_box = []

    class EvDielLS350(step_sup.FollowLS350 if is_step else diel_sup.FakeLS350):
        def __init__(self):
            if is_step:
                super().__init__(t0=5.0, step=0.0)
            else:
                super().__init__(t0=5.0, goal=25.0, step=0.0)
            rep = _lab_ls350_replies({"A": 315, "B": 1, "C": 0, "D": 0}, out3_mode="0,0,0")
            rep["HTR? 1"] = "+099.5\r\n"
            rep["HTR? 2"] = "+080.0\r\n"
            rep.pop("SETP? 1", None)
            rep.pop("SETP? 2", None)
            rep.pop("RAMP? 1", None)
            rep.pop("RAMP? 2", None)
            self.state.update(rep)
            self.krdg_calls = 0
            self.injected_live = False

        def query(self, cmd):
            if cmd.startswith("KRDG?"):
                self.krdg_calls += 1
                if is_step:
                    # Start(t0=5), then ticks: handover, sat start, upshift, bleed, zone, live zones, reach 25
                    seq = [5.0, 6.5, 8.0, 8.5, 9.0, 20.0, 21.0, 25.0, 25.0, 25.0]
                    if self.krdg_calls == 5:
                        time.sleep(0.06)
                    if self.krdg_calls == 6 and gui_box and not self.injected_live:
                        self.injected_live = True
                        gui_box[0].cmd_queue.put(("apply_zones", list(refused_both_zones)))
                        gui_box[0].cmd_queue.put(("apply_zones", list(live_zones)))
                else:
                    # Start(t0=5, t_fresh=5), then 2 KRDG? per point
                    seq = [5.0, 5.0, 6.5, 6.5, 8.0, 8.0, 8.5, 8.5, 9.0, 9.0, 20.0, 20.0, 21.0, 21.0, 25.0, 25.0]
                    if self.krdg_calls == 9:
                        time.sleep(0.06)
                    if self.krdg_calls == 11 and gui_box and not self.injected_live:
                        self.injected_live = True
                        gui_box[0].cmd_queue.put(("apply_zones", list(refused_both_zones)))
                        gui_box[0].cmd_queue.put(("apply_zones", list(live_zones)))
                self.t = seq[min(self.krdg_calls - 1, len(seq) - 1)]
                return f"+{self.t:07.3f}\r\n"
            if cmd == "SETP? 1":
                return "+025.000\r\n"
            if cmd == "SETP? 2":
                return "+007.000\r\n"
            return super().query(cmd)

        def write(self, cmd):
            super().write(cmd)
            head, _, args = cmd.partition(" ")
            parts = [p.strip() for p in args.split(",")]
            if head == "OUTMODE" and len(parts) >= 4:
                om = {1: self.state["OUTMODE? 1"].strip(), 2: self.state["OUTMODE? 2"].strip()}
                rm = {1: int(self.state["RANGE? 1"].strip()), 2: int(self.state["RANGE? 2"].strip())}
                ht._apply_lab_outmode_rule(om, rm, cmd)
                for n in (1, 2):
                    self.state[f"OUTMODE? {n}"] = f"{om[n]}\r\n"
                    self.state[f"RANGE? {n}"] = f"{rm[n]}\r\n"
            elif head == "TLIMIT" and len(parts) == 2:
                self.state[f"TLIMIT? {parts[0].upper()}"] = f"+{int(float(parts[1])):04d}\r\n"

    ls350 = EvDielLS350()
    ls340 = diel_sup.FakeLS340()
    if is_step:
        cfg = step_sup.step_cfg(
            mod, (1000.0,), [25.0], str(tmp_path),
            soak=0.1, poll=0.01, tol=1.0, drift=100.0,
            cutoff=315.0, tlimit=True, zones=list(zones), preset_name=DUAL_PRESET,
        )
        msgs, _g, _fake = step_sup.run_step(mod, ls350, ls340, cfg, before=gui_box.append)
    else:
        cfg = diel_sup.heating_cfg(
            mod, (1000.0,), target=25.0, folder=str(tmp_path), rate=5.0,
            dwell=0.0, delay=0.005, tol=1.0, cutoff=315.0, tlimit=True,
            zones=list(zones), preset_name=DUAL_PRESET,
        )
        fake = diel_sup.fake_adapter_class(mod)
        g = diel_sup.make_gui(mod, "DielectricCCRHeatingGUI", ls350, ls340, fake)
        gui_box.append(g)
        try:
            msgs = diel_sup.run_worker(g, cfg, timeout=60.0)
        finally:
            g._restore()
    errors = [p for k, p in msgs if k == "error"]
    assert not errors, (rel, errors)
    if logs_out is not None:
        logs_out.extend(str(p) for k, p in msgs if k == "log")
    return mod, _find_run_files(tmp_path)


@pytest.mark.parametrize("rel", ALL_10_HEATING, ids=lambda r: os.path.basename(r)[:-7])
def test_all_10_heater_changes_upshift_bleed_and_live_zone_note(rel, tmp_path, monkeypatch):
    """All 10 record handover, upshift, zone, and accepted live_zones (not refused),
    Active_P/MOUT follow upshift and MOUT bleed, and live apply writes a CSV note."""
    mod, (main_p, diag_p, meta_p) = _run_events_program(rel, tmp_path, monkeypatch)
    meta = json.loads(Path(meta_p).read_text(encoding="utf-8"))
    changes = meta["heater_changes"]
    whats = [c["what"] for c in changes]
    for expected in ("handover", "upshift", "zone", "live_zones"):
        assert expected in whats, (rel, whats)
    for entry in changes:
        assert "time" in entry and "elapsed_s" in entry and "what" in entry
    # Refused both-outputs table (heater=3) must NOT appear in live_zones
    live_entries = [c for c in changes if c["what"] == "live_zones"]
    assert len(live_entries) == 1
    assert all(z["heater"] != 3 for z in live_entries[0]["zones"])
    assert live_entries[0]["zones"][-1]["out1"]["P"] == pytest.approx(2.5)

    # Upshift P (bumpless_p(15, 4, 5) == 4.74) and MOUT bleed (drops to 0.00) appear in diagnostics
    dh, drows = _diag_table(diag_p)
    p_vals = [float(r[dh.index("Active_P")]) for r in drows]
    m_vals = [float(r[dh.index("Active_MOUT_pct")]) for r in drows]
    upshift_p = round(mod.bumpless_p(15.0, 4, 5, display_is_power=False), 2)
    assert any(abs(v - upshift_p) < 1e-2 for v in p_vals), (rel, upshift_p, p_vals)
    # Seeded MOUT > 0 after handover, then bled down to 0.00
    assert any(v > 0.0 for v in m_vals), (rel, m_vals)
    assert any(v == 0.0 for v in m_vals), (rel, m_vals)
    # Live-zone apply note in diagnostics Event column (all 10)
    ev_i = dh.index("Event")
    if rel != ht._T_CONTROL:
        assert any("zone_table_applied" in r[ev_i] for r in drows), (rel, [r[ev_i] for r in drows])

    # Main data file note in the present Note or Event column (for the 8 programs that have one)
    mh, mrows = _main_table(main_p)
    if "Note" in mh:
        ni = mh.index("Note")
        assert any("zone_table_applied" in r[ni] for r in mrows), (rel, [r[ni] for r in mrows])
    elif "Event" in mh:
        ei = mh.index("Event")
        assert any("zone_table_applied" in r[ei] for r in mrows), (rel, [r[ei] for r in mrows])
    # And no new column was added to any main CSV
    for col in ACTIVE_PID_COLS:
        assert col not in mh


# ----------------------------------------------------------------- 3. Edge cases: NaN when inactive, 500 cap, failed disk


def test_active_pid_nan_when_no_output_active(tmp_path):
    """When no heater output is active, Active_P/I/D/MOUT_pct write NaN."""
    mod = dead_bus.S.load(ht._T_CONTROL)
    ls = mod.LS350Control(resource_manager=object())
    hs = mod.HandoverState()  # active_output=None, active_range={1: 0, 2: 0}
    vals = mod.active_pid_diag_values(ls, hs)
    assert all(math.isnan(vals[c]) for c in ACTIVE_PID_COLS)

    # Also when active_output is set, but its range is 0
    hs.active_output = 1
    hs.active_range = {1: 0, 2: 0}
    ls.last_pid[1] = (30.0, 10.0, 0.0)
    ls.last_mout[1] = 10.0
    vals2 = mod.active_pid_diag_values(ls, hs)
    assert all(math.isnan(vals2[c]) for c in ACTIVE_PID_COLS)

    # Formatted through CCRDiagnosticsFile -> "NaN"
    diag = mod.CCRDiagnosticsFile(extra_columns=mod.CCR_DIAG_HEATER_W_COLUMNS)
    row = diag.row({"stamp": "2026-12-30 10:00:00", "elapsed": 1.0}, extra=vals2)
    assert row[-4:] == ["NaN", "NaN", "NaN", "NaN"]


def test_heater_changes_capped_at_500_with_not_listed_count(tmp_path):
    """heater_changes holds at most 500 entries; overflow counted in heater_changes_not_listed."""
    mod = dead_bus.S.load(ht._T_CONTROL)
    meta = mod.CCRRunMetadata()
    data_p = str(tmp_path / "cap_run.csv")
    assert meta.start(data_p, __file__, "1.0", {"a": 1}, {"LS350": "SIM"}) is None
    assert meta.update(heater_settings=mod.build_heater_settings(preset="p"), heater_changes=[]) is None
    # Speed up 505 calls by skipping repeated disk fsyncs except first & finish
    orig_write = meta._write
    meta._write = lambda: None
    for idx in range(505):
        mod.record_heater_change(meta, float(idx), "zone", zone=(idx % 3) + 1)
    meta._write = orig_write
    assert meta.finish("finished") is None
    saved = json.loads(Path(meta.path).read_text(encoding="utf-8"))
    assert len(saved["heater_changes"]) == 500
    assert saved["heater_changes_not_listed"] == 5
    assert "heater_settings" in saved
    assert saved["end_status"] == "finished"


@pytest.mark.parametrize("rel", [ht._T_CONTROL, KEITHLEY_5[0], TSCAN_2[0], STEP_2[0]],
                         ids=lambda r: os.path.basename(r)[:-7])
def test_failed_metadata_and_diag_write_never_stops_run(rel, tmp_path, monkeypatch):
    """A full disk / lost drive on metadata and diagnostics writes never stops or blocks a run."""
    mod = dead_bus.S.load(rel) if rel in (ht._T_CONTROL, *KEITHLEY_5) else diel_sup.load(rel)
    write_calls = [0]

    def failing_meta_write(self):
        write_calls[0] += 1
        return f"metadata file not written: [Errno {errno.ENOSPC}] No space left on device"

    def failing_diag_write(self, values, extra=None):
        return "diagnostics write failed: No space left on device"

    monkeypatch.setattr(mod.CCRRunMetadata, "_write", failing_meta_write)
    monkeypatch.setattr(mod.CCRDiagnosticsFile, "write", failing_diag_write)
    # Prevent rescue from dropping files into user's home/Documents during test
    rescued = []
    monkeypatch.setattr(mod, "ccr_rescue_file", lambda path, data, skip=None: (rescued.append((path, data)), str(tmp_path / "RESCUED.json"))[1])

    # Run with failing metadata & diagnostics writes
    if rel == ht._T_CONTROL:
        mod_rel, cls = ht.sup.CCR_MODULES[0]
        mod2, g, _root = ht.sup.build_gui(mod_rel, cls)
        monkeypatch.setattr(mod2.CCRRunMetadata, "_write", failing_meta_write)
        monkeypatch.setattr(mod2.CCRDiagnosticsFile, "write", failing_diag_write)
        monkeypatch.setattr(mod2, "ccr_rescue_file", lambda path, data, skip=None: (rescued.append((path, data)), str(tmp_path / "RESCUED.json"))[1])
        sim = ht._LabFormattedLS350(t0=10.0)
        g.save_dir = str(tmp_path)
        g.ctrl_mode_var.set(mod2.CTRL_350)
        g._on_ctrl_mode_changed()
        g.entries["target"].delete(0, "end")
        g.entries["target"].insert(0, "25")
        g.ls350.rm = g.ls340.rm = ht.RM(s350=sim)
        g.ls350._sleep = lambda s: None
        g.logs, g.status = [], []
        g.log = g.logs.append
        g._set_status = lambda text, color=None: g.status.append(text)
        g._schedule_poll = lambda ms: None
        g.ls350.connect("GPIB0::12::INSTR")
        g.start_ramp()
        assert g.is_running, g.logs
        g._monitoring_tick()
        g._note_heater_change("zone", zone=2)
        g._note_heater_change("zone", zone=3)  # skipped mid-run write after first failure
        g.stop_ramp()
        assert sim.r == {1: 0, 2: 0}
        assert rescued, "finish() should rescue metadata when write fails"
        rescued_json = json.loads(rescued[-1][1].decode("ascii"))
        assert "heater_settings" in rescued_json and len(rescued_json["heater_changes"]) == 2
        return

    if rel in KEITHLEY_5:
        with monkeypatch.context() as mp:
            r = dead_bus.run_worker(rel, mp, tmp_path, (), after=2, tlimit=True, cutoff=315.0, target_t=25.0)
        assert not [p for k, p in r.msgs if k == "error"], r.msgs
        assert rescued
        rescued_json = json.loads(rescued[-1][1].decode("ascii"))
        assert "heater_settings" in rescued_json
        return

    ls350 = (step_sup.FollowLS350(t0=10.0, step=5.0) if rel in STEP_2
             else diel_sup.FakeLS350(t0=10.0, goal=25.0, step=5.0))
    ls340 = diel_sup.FakeLS340()
    if rel in STEP_2:
        cfg = step_sup.step_cfg(mod, (1000.0,), [25.0], str(tmp_path), soak=0.1, poll=0.01, tol=5.0, drift=100.0, cutoff=315.0, tlimit=True)
        msgs, _g, _f = step_sup.run_step(mod, ls350, ls340, cfg)
    else:
        cfg = diel_sup.heating_cfg(mod, (1000.0,), target=25.0, folder=str(tmp_path), rate=5.0, dwell=0.0, delay=0.005, tol=5.0, cutoff=315.0, tlimit=True)
        fake = diel_sup.fake_adapter_class(mod)
        g = diel_sup.make_gui(mod, "DielectricCCRHeatingGUI", ls350, ls340, fake)
        try:
            msgs = diel_sup.run_worker(g, cfg, timeout=60.0)
        finally:
            g._restore()
    assert not [p for k, p in msgs if k == "error"], msgs
    assert rescued
    rescued_json = json.loads(rescued[-1][1].decode("ascii"))
    assert "heater_settings" in rescued_json


# ----------------------------------------------------------------- 4. Dielectric TLIMIT off: warning logged ONCE


@pytest.mark.parametrize("rel", DIEL_4, ids=lambda r: os.path.basename(r)[:-7])
def test_dielectric_4_tlimit_off_logs_warning_once(rel, tmp_path, monkeypatch):
    """With TLIMIT box off and hardware TLIMIT <= target, log the warning ONCE (not twice)."""
    _mod, _main, _diag, meta_p, logs, writes = _run_basic_program(
        rel, tmp_path, monkeypatch, tlimit_on=False, cutoff=315.0, target=25.0,
        init_tlimit={"A": 20, "B": 0, "C": 0, "D": 0},
    )
    assert not any(w.startswith("TLIMIT ") for w in writes), writes
    tl_warns = [m for m in logs if ("switch the heaters off at" in m or "highest target" in m or "TLIMIT" in m)]
    assert len(tl_warns) == 1, (rel, tl_warns)
    assert "The LS350 will switch the heaters off at 20 K, before the target." in tl_warns[0]
    hs = json.loads(Path(meta_p).read_text(encoding="utf-8"))["heater_settings"]
    assert hs["tlimit"] == {"read": {"A": 20.0, "B": 0.0, "C": 0.0, "D": 0.0}, "written": None}


# ----------------------------------------------------------------- 5. Plotter and Data Stitching tool still read the files


def _plotter_reader():
    path = os.path.join(ROOT, "pica", "utils", "PlotterUtil_GUI.py")
    spec = importlib.util.spec_from_file_location("plotter_util_stage4_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return object.__new__(mod.PlotterAppGUI)


@pytest.mark.parametrize("rel", [ht._T_CONTROL, KEITHLEY_5[0], TSCAN_2[0], STEP_2[0]],
                         ids=lambda r: os.path.basename(r)[:-7])
def test_plotter_and_stitcher_read_files(rel, tmp_path, monkeypatch):
    """PlotterUtil_GUI and Data_Stitching_GUI read main and diagnostics CSVs cleanly."""
    _mod, (main_p, diag_p, _meta_p) = _run_events_program(rel, tmp_path, monkeypatch)
    reader = _plotter_reader()

    for path in (main_p, diag_p):
        headers, delim, data = reader._read_data_from_file(path)
        assert delim == ","
        assert "Timestamp" in headers and "Elapsed_s" in headers
        assert data.shape[1] == len(headers) and data.shape[0] >= 1

        tbl = stitch_mod.read_table(path)
        assert list(tbl["headers"]) == list(headers)
        assert len(tbl["rows"]) >= 1
        # SHOULD 5: plotter must keep EVERY row (no comma-split row drops)
        assert data.shape[0] == len(tbl["rows"]), (rel, path, data.shape[0], len(tbl["rows"]))

    # Stitch main CSV with diagnostics CSV on Timestamp (exact match)
    main_tbl = stitch_mod.read_table(main_p)
    diag_tbl = stitch_mod.read_table(diag_p)
    stitched = stitch_mod.stitch(
        main_tbl, "Timestamp", list(main_tbl["headers"]),
        [{"table": diag_tbl, "key": "Timestamp", "cols": ["Active_P", "Active_MOUT_pct"]}],
        mode="exact",
    )
    assert any("Active_P" in h for h in stitched["headers"]), stitched["headers"]
    assert any("Active_MOUT_pct" in h for h in stitched["headers"]), stitched["headers"]
    assert len(stitched["rows"]) == len(main_tbl["rows"])


# ----------------------------------------------------------------- 6. Structural checks: _note_heater_change & 18 blocks


def test_all_10_have_note_heater_change_and_18_blocks_identical():
    """All 10 heating programs define _note_heater_change(what, **values);
    all 18 CCR COMMON BLOCKs are byte-identical and plain ASCII."""
    start_tag, end_tag = "# CCR COMMON BLOCK", "# END OF CCR COMMON BLOCK"
    blocks = set()
    ccr_files = sorted(
        p for p in Path(ROOT, "pica").rglob("*.py")
        if start_tag in p.read_text(encoding="utf-8", errors="replace")
    )
    assert len(ccr_files) == 18
    for p in ccr_files:
        txt = p.read_text(encoding="utf-8").replace("\r\n", "\n")
        blk = txt[txt.index(start_tag):txt.index(end_tag) + len(end_tag)]
        assert blk.isascii(), str(p)
        blocks.add(blk)
    assert len(blocks) == 1, "CCR COMMON BLOCKs differ across the 18 files!"

    for rel in ALL_10_HEATING:
        mod = dead_bus.S.load(rel) if rel in (ht._T_CONTROL, *KEITHLEY_5) else diel_sup.load(rel)
        gui_classes = [
            v for v in vars(mod).values()
            if isinstance(v, type) and hasattr(v, "_note_heater_change")
        ]
        assert gui_classes, rel
        sig = inspect.signature(gui_classes[0]._note_heater_change)
        params = list(sig.parameters.values())
        assert [p.name for p in params[:2]] == ["self", "what"], (rel, sig)
        assert params[-1].kind == inspect.Parameter.VAR_KEYWORD, (rel, sig)


# ----------------------------------------------------------------- 7. MUST 2: direct mid-run writes, OS write errors, finish()


@pytest.mark.parametrize("rel", ALL_10_HEATING, ids=lambda r: os.path.basename(r)[:-7])
def test_all_10_midrun_disk_json_before_finish_and_finish_after_change(rel, tmp_path, monkeypatch):
    """MUST 2(a) & 2(c): on disk BEFORE finish(), the metadata file is valid JSON
    containing the mid-run heater_changes; finish() directly after a change writes
    end_time and end_status and keeps all heater_changes and heater_settings."""
    pre_snapshot = {}

    def hook(mod):
        real_finish = mod.CCRRunMetadata.finish

        def spy_finish(self, status, **fields):
            if self.path and os.path.exists(self.path):
                raw = Path(self.path).read_text(encoding="utf-8")
                pre_snapshot["data"] = json.loads(raw)
                pre_snapshot["has_tmp"] = os.path.exists(self.path + ".tmp")
            return real_finish(self, status, **fields)

        monkeypatch.setattr(mod.CCRRunMetadata, "finish", spy_finish)

    _mod, (_main_p, _diag_p, meta_p) = _run_events_program(rel, tmp_path, monkeypatch, setup_mod=hook)

    # MUST 2(a): valid JSON on disk BEFORE finish() with mid-run entries already present
    assert "data" in pre_snapshot, rel
    assert pre_snapshot["has_tmp"] is False, rel
    pre = pre_snapshot["data"]
    assert pre["end_time"] is None, (rel, pre["end_time"])
    assert "running" in pre["end_status"], (rel, pre["end_status"])
    pre_whats = [c["what"] for c in pre.get("heater_changes", [])]
    for expected in ("handover", "upshift", "zone", "live_zones"):
        assert expected in pre_whats, (rel, pre_whats)

    # MUST 2(c): finish() directly after a change writes end_time & end_status and keeps heater_changes
    post = json.loads(Path(meta_p).read_text(encoding="utf-8"))
    assert post["end_time"], (rel, post["end_time"])
    assert post["end_status"] and "running" not in post["end_status"], (rel, post["end_status"])
    assert post["heater_changes"] == pre["heater_changes"], (rel, post.get("heater_changes"))
    assert post["heater_settings"] == pre["heater_settings"], rel
    assert not os.path.exists(meta_p + ".tmp")


_MIDRUN_FAIL_MODES = (
    ("open", lambda: PermissionError(errno.EACCES, "Permission denied")),
    ("open", lambda: OSError(errno.ENOSPC, "No space left on device")),
    ("replace", lambda: PermissionError(errno.EACCES, "Permission denied")),
    ("replace", lambda: OSError(errno.ENOSPC, "No space left on device")),
)


@pytest.mark.parametrize(
    "rel,fail_idx",
    [(r, i % len(_MIDRUN_FAIL_MODES)) for i, r in enumerate(ALL_10_HEATING)],
    ids=lambda x: os.path.basename(x)[:-7] if isinstance(x, str) else f"mode{x}",
)
def test_all_10_midrun_write_failure_warns_once_and_finish_writes_all(rel, fail_idx, tmp_path, monkeypatch):
    """MUST 2(b): a failed mid-run metadata write (PermissionError or ENOSPC from
    open or os.replace) never stops the run, logs exactly ONE warning, skips further
    mid-run writes, and finish() writes every entry once writes work again."""
    where, err_factory = _MIDRUN_FAIL_MODES[fail_idx]
    armed = [False]
    fail_hits = [0]
    logs = []

    real_open = builtins.open
    real_replace = os.replace

    def wrapped_open(file, *a, **kw):
        if armed[0] and where == "open" and str(file).endswith("_metadata.json.tmp"):
            fail_hits[0] += 1
            raise err_factory()
        return real_open(file, *a, **kw)

    def wrapped_replace(src, dst, *a, **kw):
        if armed[0] and where == "replace" and str(dst).endswith("_metadata.json"):
            fail_hits[0] += 1
            raise err_factory()
        return real_replace(src, dst, *a, **kw)

    monkeypatch.setattr(builtins, "open", wrapped_open)
    monkeypatch.setattr(os, "replace", wrapped_replace)

    def hook(mod):
        real_update = mod.CCRRunMetadata.update
        real_finish = mod.CCRRunMetadata.finish

        def spy_update(self, **fields):
            res = real_update(self, **fields)
            if "heater_settings" in fields:
                armed[0] = True
            return res

        def spy_finish(self, status, **fields):
            armed[0] = False
            return real_finish(self, status, **fields)

        monkeypatch.setattr(mod.CCRRunMetadata, "update", spy_update)
        monkeypatch.setattr(mod.CCRRunMetadata, "finish", spy_finish)

    _mod, (_main_p, _diag_p, meta_p) = _run_events_program(
        rel, tmp_path, monkeypatch, setup_mod=hook, logs_out=logs,
    )

    assert fail_hits[0] == 1, (rel, where, fail_hits[0])
    meta_warns = [m for m in logs if "metadata file not written" in m]
    assert len(meta_warns) == 1, (rel, where, meta_warns)
    assert not os.path.exists(meta_p + ".tmp")

    saved = json.loads(Path(meta_p).read_text(encoding="utf-8"))
    assert saved["end_time"] and saved["end_status"] and "running" not in saved["end_status"]
    whats = [c["what"] for c in saved["heater_changes"]]
    for expected in ("handover", "upshift", "zone", "live_zones"):
        assert expected in whats, (rel, where, whats)


@pytest.mark.parametrize("where,err_factory", _MIDRUN_FAIL_MODES, ids=["open_perm", "open_enospc", "replace_perm", "replace_enospc"])
def test_record_heater_change_all_four_os_errors_and_raising_update(where, err_factory, tmp_path, monkeypatch):
    """Direct check of all 4 (open|os.replace) x (PermissionError|ENOSPC) failures
    plus a meta.update() that raises directly: record_heater_change never raises,
    warns once, keeps all entries in memory, and finish() writes everything."""
    mod = dead_bus.S.load(ht._T_CONTROL)
    meta = mod.CCRRunMetadata()
    data_p = str(tmp_path / f"err_{where}.csv")
    assert meta.start(data_p, __file__, "1.0", {"a": 1}, {"LS350": "SIM"}) is None
    assert meta.update(heater_settings=mod.build_heater_settings(preset="p"), heater_changes=[]) is None

    real_open = builtins.open
    real_replace = os.replace
    hits = [0]

    def fail_open(file, *a, **kw):
        if str(file).endswith("_metadata.json.tmp"):
            hits[0] += 1
            raise err_factory()
        return real_open(file, *a, **kw)

    def fail_replace(src, dst, *a, **kw):
        if str(dst).endswith("_metadata.json"):
            hits[0] += 1
            raise err_factory()
        return real_replace(src, dst, *a, **kw)

    with monkeypatch.context() as mp:
        if where == "open":
            mp.setattr(builtins, "open", fail_open)
        else:
            mp.setattr(os, "replace", fail_replace)
        w1 = mod.record_heater_change(meta, 1.0, "zone", zone=2)
        w2 = mod.record_heater_change(meta, 2.0, "upshift", to_range=5)
    assert w1 and "metadata file not written" in w1
    assert w2 is None
    assert hits[0] == 1
    assert not os.path.exists(meta.path + ".tmp")
    assert meta.finish("finished") is None
    saved = json.loads(Path(meta.path).read_text(encoding="utf-8"))
    assert [c["what"] for c in saved["heater_changes"]] == ["zone", "upshift"]
    assert saved["end_time"] and saved["end_status"] == "finished"

    # Also prove an exception raised straight out of meta.update() never leaves record_heater_change
    meta2 = mod.CCRRunMetadata()
    data_p2 = str(tmp_path / f"raise_{where}.csv")
    assert meta2.start(data_p2, __file__, "1.0", {"a": 1}, {"LS350": "SIM"}) is None
    assert meta2.update(heater_settings=mod.build_heater_settings(preset="p"), heater_changes=[]) is None
    real_upd = meta2.update

    def boom(**fields):
        raise err_factory()

    meta2.update = boom
    w3 = mod.record_heater_change(meta2, 3.0, "zone", zone=2)
    w4 = mod.record_heater_change(meta2, 4.0, "zone", zone=3)
    assert w3 and "metadata file not written" in w3
    assert w4 is None
    meta2.update = real_upd
    assert meta2.finish("finished") is None
    saved2 = json.loads(Path(meta2.path).read_text(encoding="utf-8"))
    assert [c["what"] for c in saved2["heater_changes"]] == ["zone", "zone"]
    assert saved2["end_status"] == "finished"


# ----------------------------------------------------------------- 8. SHOULD 3: NaN on tripped heater & unfinished handover


@pytest.mark.parametrize("rel", [ht._T_CONTROL, KEITHLEY_5[0], TSCAN_2[0], STEP_2[0]],
                         ids=lambda r: os.path.basename(r)[:-7])
def test_active_pid_nan_after_tripped_heater(rel, tmp_path, monkeypatch):
    """SHOULD 3(a): after a tripped heater (RANGE? reads 0 in this reading),
    Active_P, Active_I, Active_D, Active_MOUT_pct are NaN."""
    popups = []

    if rel == ht._T_CONTROL:
        mod_rel, cls = ht.sup.CCR_MODULES[0]
        mod, g, _root = ht.sup.build_gui(mod_rel, cls)
        monkeypatch.setattr(mod, "messagebox", ht._PopupRecorder(popups))
        sim = ht._LabFormattedLS350(t0=10.0)
        g.save_dir = str(tmp_path)
        g.ctrl_mode_var.set(mod.CTRL_350)
        g._on_ctrl_mode_changed()
        g.entries["target"].delete(0, "end")
        g.entries["target"].insert(0, "25")
        g.ls350.rm = g.ls340.rm = ht.RM(s350=sim)
        g.ls350._sleep = lambda s: None
        g.logs, g.status = [], []
        g.log = g.logs.append
        g._set_status = lambda text, color=None: g.status.append(text)
        g._schedule_poll = lambda ms: None
        g.ls350.connect("GPIB0::12::INSTR")
        g.start_ramp()
        assert g.is_running, g.logs
        g._monitoring_tick()
        sim.r[1] = 0  # hardware trip -> RANGE? 1 returns 0
        g._monitoring_tick()
        assert not g.is_running
    elif rel in KEITHLEY_5:
        mod = dead_bus.S.load(rel)
        monkeypatch.setattr(mod, "messagebox", ht._PopupRecorder(popups))
        real_write = dead_bus.Session.write
        real_ls350 = dead_bus.ls350_device
        outmodes = {1: "0,0,0", 2: "0,0,0", 3: "0,0,0", 4: "0,0,0"}
        ranges = {1: 0, 2: 0}
        dev_box = []

        def ls350_dev():
            dev = real_ls350()
            dev.replies.update(_lab_ls350_replies({"A": 315, "B": 1, "C": 0, "D": 0}, out3_mode="0,0,0"))
            dev_box.append(dev)
            return dev

        def write(self, cmd):
            real_write(self, cmd)
            if self.addr == dead_bus.LS350:
                head, _, args = cmd.partition(" ")
                parts = [p.strip() for p in args.split(",")]
                if head == "OUTMODE" and len(parts) >= 4:
                    outmodes[int(parts[0])] = ",".join(parts[1:])
                    ht._apply_lab_outmode_rule(outmodes, ranges, cmd)
                    for n in (1, 2):
                        self.dev.replies[f"OUTMODE? {n}"] = f"{outmodes[n]}\r\n"
                        self.dev.replies[f"RANGE? {n}"] = f"{ranges[n]}\r\n"
                elif head == "RANGE" and len(parts) == 2:
                    ranges[int(parts[0])] = int(parts[1])
                    self.dev.replies[f"RANGE? {parts[0]}"] = f"{parts[1]}\r\n"

        def temp_fn(n):
            if n >= 5 and dev_box:
                dev_box[0].replies["RANGE? 1"] = "0\r\n"
            return 10.0 + 0.5 * n

        with monkeypatch.context() as mp:
            mp.setattr(dead_bus, "ls350_device", ls350_dev)
            mp.setattr(dead_bus.Session, "write", write)
            dead_bus.run_worker(rel, mp, tmp_path, (), after=5, tlimit=True, cutoff=315.0, target_t=25.0, temps=temp_fn)
    else:
        mod = diel_sup.load(rel)
        monkeypatch.setattr(mod, "messagebox", ht._PopupRecorder(popups))
        is_step = rel in STEP_2

        class TripDielLS350(step_sup.FollowLS350 if is_step else diel_sup.FakeLS350):
            def __init__(self):
                if is_step:
                    super().__init__(t0=10.0, step=0.5)
                else:
                    super().__init__(t0=10.0, goal=25.0, step=0.5)
                rep = _lab_ls350_replies({"A": 315, "B": 1, "C": 0, "D": 0}, out3_mode="0,0,0")
                for k in ("SETP? 1", "SETP? 2", "RAMP? 1", "RAMP? 2"):
                    rep.pop(k, None)
                self.state.update(rep)
                self.krdg = 0

            def query(self, cmd):
                if cmd.startswith("KRDG?"):
                    self.krdg += 1
                    trip_at = 3 if is_step else 5
                    if self.krdg >= trip_at:
                        self.state["RANGE? 1"] = "0\r\n"
                return super().query(cmd)

        ls350 = TripDielLS350()
        ls340 = diel_sup.FakeLS340()
        if is_step:
            cfg = step_sup.step_cfg(mod, (1000.0,), [25.0], str(tmp_path), soak=0.1, poll=0.01, tol=1.0, drift=100.0, cutoff=315.0, tlimit=True)
            step_sup.run_step(mod, ls350, ls340, cfg)
        else:
            cfg = diel_sup.heating_cfg(mod, (1000.0,), target=25.0, folder=str(tmp_path), rate=5.0, dwell=0.0, delay=0.005, tol=1.0, cutoff=315.0, tlimit=True)
            fake = diel_sup.fake_adapter_class(mod)
            g = diel_sup.make_gui(mod, "DielectricCCRHeatingGUI", ls350, ls340, fake)
            try:
                diel_sup.run_worker(g, cfg, timeout=60.0)
            finally:
                g._restore()

    _main_p, diag_p, _meta_p = _find_run_files(tmp_path)
    dh, drows = _diag_table(diag_p)
    assert len(drows) >= 2, (rel, drows)
    # First row (healthy): finite Active_P
    assert math.isfinite(float(drows[0][dh.index("Active_P")])), (rel, drows[0])
    # Last row (tripped, RANGE? == 0): all 4 Active_* columns are NaN
    last = drows[-1]
    assert last[dh.index("Range1")] == "0" and last[dh.index("Range2")] == "0", (rel, last)
    for col in ACTIVE_PID_COLS:
        assert last[dh.index(col)] == "NaN", (rel, col, last)


@pytest.mark.parametrize("rel", [ht._T_CONTROL, KEITHLEY_5[0], TSCAN_2[0], STEP_2[0]],
                         ids=lambda r: os.path.basename(r)[:-7])
def test_active_pid_nan_during_unfinished_handover(rel, tmp_path, monkeypatch):
    """SHOULD 3(b): during an unfinished handover where the old output is already
    turned off and the new output fails to turn on, Active_P/I/D/MOUT_pct are NaN."""
    popups = []
    dual_zones = [
        (6.0, 2, (15.0, 4.0, 0.0, "auto", 4), (10.0, 2.0, 0.0, 0.0, 5)),
        (350.0, 1, (15.0, 4.0, 0.0, "auto", 4), (10.0, 2.0, 0.0, 0.0, 5)),
    ]

    if rel == ht._T_CONTROL:
        mod_rel, cls = ht.sup.CCR_MODULES[0]
        mod, g, _root = ht.sup.build_gui(mod_rel, cls)
        monkeypatch.setattr(mod, "messagebox", ht._PopupRecorder(popups))

        class GlitchSim(ht._LabFormattedLS350):
            def __init__(self):
                super().__init__(t0=5.0)
                self.htr = {1: 0.0, 2: 80.0}
                self.sp = {1: 7.0, 2: 5.5}
                self.tlimit = {"A": 315, "B": 1, "C": 0, "D": 0}
                self.outmode[3] = "0,0,0"
                self.fails_left = 2

            def query(self, cmd):
                if cmd == "SETP? 2":
                    return f"+{self.sp[2]:07.3f}\r\n"
                return super().query(cmd)

            def write(self, cmd):
                if cmd == "RANGE 1,4" and self.fails_left > 0:
                    self.fails_left -= 1
                    raise OSError("bus timeout on RANGE 1,4")
                super().write(cmd)

        sim = GlitchSim()
        g.save_dir = str(tmp_path)
        g.ctrl_mode_var.set(mod.CTRL_350)
        g._on_ctrl_mode_changed()
        g.entries["target"].delete(0, "end")
        g.entries["target"].insert(0, "25")
        g.ls350.rm = g.ls340.rm = ht.RM(s350=sim)
        g.ls350._sleep = lambda s: None
        g.logs, g.status = [], []
        g.log = g.logs.append
        g._set_status = lambda text, color=None: g.status.append(text)
        g._schedule_poll = lambda ms: None
        g.ls350.connect("GPIB0::12::INSTR")
        g._read_heater_setup(quiet=True)
        dual_name = next(k for k in mod.CCR_ZONE_PRESETS if "dual" in k.lower())
        g.preset_var.set(dual_name)
        g._on_preset_selected()
        g._collect_zones = lambda: list(dual_zones)
        g.start_ramp()
        assert g.is_running, g.logs
        sim.temp["A"] = 5.5
        sim.sp[2] = 5.5
        g._monitoring_tick()        # row 0: Out 2 active (P=10)
        sim.temp["A"] = 6.5
        sim.sp[2] = 7.0
        g._monitoring_tick()        # row 1: handover starts, Out 2 off, RANGE 1,4 fails -> NaN
        sim.temp["A"] = 6.6
        g._monitoring_tick()        # row 2: retry fails again (R1=0, R2=0) -> NaN
        sim.temp["A"] = 6.7
        g._monitoring_tick()        # row 3: retry finishes -> Out 1 active (P=15)
        g.stop_ramp()
    elif rel in KEITHLEY_5:
        mod = dead_bus.S.load(rel)
        monkeypatch.setattr(mod, "messagebox", ht._PopupRecorder(popups))
        real_write = dead_bus.Session.write
        real_ls350 = dead_bus.ls350_device
        outmodes = {1: "0,0,0", 2: "0,0,0", 3: "0,0,0", 4: "0,0,0"}
        ranges = {1: 0, 2: 0}
        fails_left = [2]
        dev_box = []

        def ls350_dev():
            dev = real_ls350()
            dev.replies.update(_lab_ls350_replies({"A": 315, "B": 1, "C": 0, "D": 0}, out3_mode="0,0,0"))
            dev.replies["HTR? 2"] = "+080.0\r\n"
            dev.replies["SETP? 2"] = "+005.500\r\n"
            dev_box.append(dev)
            return dev

        def write(self, cmd):
            if self.addr == dead_bus.LS350 and cmd == "RANGE 1,4" and fails_left[0] > 0:
                fails_left[0] -= 1
                raise OSError("bus timeout on RANGE 1,4")
            real_write(self, cmd)
            if self.addr == dead_bus.LS350:
                head, _, args = cmd.partition(" ")
                parts = [p.strip() for p in args.split(",")]
                if head == "OUTMODE" and len(parts) >= 4:
                    outmodes[int(parts[0])] = ",".join(parts[1:])
                    ht._apply_lab_outmode_rule(outmodes, ranges, cmd)
                    for n in (1, 2):
                        self.dev.replies[f"OUTMODE? {n}"] = f"{outmodes[n]}\r\n"
                        self.dev.replies[f"RANGE? {n}"] = f"{ranges[n]}\r\n"
                elif head == "RANGE" and len(parts) == 2:
                    ranges[int(parts[0])] = int(parts[1])
                    self.dev.replies[f"RANGE? {parts[0]}"] = f"{parts[1]}\r\n"

        seq = [5.0, 5.0, 5.5, 5.5, 6.5, 6.5, 6.6, 6.6, 6.7, 6.7]

        def temp_fn(n):
            if n >= 5 and dev_box:
                dev_box[0].replies["SETP? 2"] = "+007.000\r\n"
            return seq[min(n - 1, len(seq) - 1)]

        with monkeypatch.context() as mp:
            mp.setattr(dead_bus, "ls350_device", ls350_dev)
            mp.setattr(dead_bus.Session, "write", write)
            r = dead_bus.run_worker(
                rel, mp, tmp_path, (), after=4, tlimit=True, cutoff=315.0, target_t=25.0,
                zones=list(dual_zones), preset_name=DUAL_PRESET,
                temps=temp_fn,
            )
        assert not [p for k, p in r.msgs if k == "error"], r.msgs
    else:
        mod = diel_sup.load(rel)
        monkeypatch.setattr(mod, "messagebox", ht._PopupRecorder(popups))
        is_step = rel in STEP_2

        class GlitchDielLS350(step_sup.FollowLS350 if is_step else diel_sup.FakeLS350):
            def __init__(self):
                if is_step:
                    super().__init__(t0=5.0, step=0.0)
                else:
                    super().__init__(t0=5.0, goal=25.0, step=0.0)
                rep = _lab_ls350_replies({"A": 315, "B": 1, "C": 0, "D": 0}, out3_mode="0,0,0")
                rep["HTR? 2"] = "+080.0\r\n"
                for k in ("SETP? 1", "SETP? 2", "RAMP? 1", "RAMP? 2"):
                    rep.pop(k, None)
                self.state.update(rep)
                self.krdg = 0
                self.fails_left = 2

            def query(self, cmd):
                if cmd.startswith("KRDG?"):
                    self.krdg += 1
                    seq = ([5.0, 5.5, 6.5, 6.6, 6.7, 25.0, 25.0] if is_step
                           else [5.0, 5.0, 5.5, 5.5, 6.5, 6.5, 6.6, 6.6, 6.7, 6.7, 25.0, 25.0])
                    self.t = seq[min(self.krdg - 1, len(seq) - 1)]
                    return f"+{self.t:07.3f}\r\n"
                if cmd == "SETP? 2":
                    return "+005.500\r\n" if self.t < 6.0 else "+007.000\r\n"
                return super().query(cmd)

            def write(self, cmd):
                if cmd == "RANGE 1,4" and self.fails_left > 0:
                    self.fails_left -= 1
                    raise OSError("bus timeout on RANGE 1,4")
                super().write(cmd)
                head, _, args = cmd.partition(" ")
                parts = [p.strip() for p in args.split(",")]
                if head == "OUTMODE" and len(parts) >= 4:
                    om = {1: self.state["OUTMODE? 1"].strip(), 2: self.state["OUTMODE? 2"].strip()}
                    rm = {1: int(self.state["RANGE? 1"].strip()), 2: int(self.state["RANGE? 2"].strip())}
                    ht._apply_lab_outmode_rule(om, rm, cmd)
                    for n in (1, 2):
                        self.state[f"OUTMODE? {n}"] = f"{om[n]}\r\n"
                        self.state[f"RANGE? {n}"] = f"{rm[n]}\r\n"

        ls350 = GlitchDielLS350()
        ls340 = diel_sup.FakeLS340()
        if is_step:
            cfg = step_sup.step_cfg(mod, (1000.0,), [25.0], str(tmp_path), soak=0.1, poll=0.01, tol=1.0, drift=100.0, cutoff=315.0, tlimit=True, zones=list(dual_zones), preset_name=DUAL_PRESET)
            msgs, _g, _f = step_sup.run_step(mod, ls350, ls340, cfg)
        else:
            cfg = diel_sup.heating_cfg(mod, (1000.0,), target=25.0, folder=str(tmp_path), rate=5.0, dwell=0.0, delay=0.005, tol=1.0, cutoff=315.0, tlimit=True, zones=list(dual_zones), preset_name=DUAL_PRESET)
            fake = diel_sup.fake_adapter_class(mod)
            g = diel_sup.make_gui(mod, "DielectricCCRHeatingGUI", ls350, ls340, fake)
            try:
                msgs = diel_sup.run_worker(g, cfg, timeout=60.0)
            finally:
                g._restore()
        assert not [p for k, p in msgs if k == "error"], msgs

    _main_p, diag_p, _meta_p = _find_run_files(tmp_path)
    dh, drows = _diag_table(diag_p)
    assert len(drows) >= 4, (rel, drows)
    # Row 0: Out 2 active (P=10)
    assert float(drows[0][dh.index("Active_P")]) == pytest.approx(10.0)
    # Rows 1 & 2: handover unfinished (Out 2 already OFF, Out 1 failed twice) -> all 4 Active_* are NaN
    ev_i = dh.index("Event")
    unfinished_rows = [r for r in drows if ("not_finished" in r[ev_i] or "not finished" in r[ev_i])]
    assert len(unfinished_rows) == 2, (rel, [r[ev_i] for r in drows])
    for ur in unfinished_rows:
        for col in ACTIVE_PID_COLS:
            assert ur[dh.index(col)] == "NaN", (rel, col, ur)
    # Row after retry succeeds: Out 1 active (P=15)
    assert any(
        r[dh.index("Active_P")] != "NaN" and abs(float(r[dh.index("Active_P")]) - 15.0) < 1e-6
        for r in drows
    ), (rel, [r[dh.index("Active_P")] for r in drows])


# ----------------------------------------------------------------- 9. SHOULD 4: H1 Fixed mode metadata & manual Apply


def test_h1_fixed_mode_metadata_and_manual_apply(tmp_path, monkeypatch):
    """SHOULD 4: Fixed mode in CCR Temp Control writes mode='fixed', preset=null,
    zones=[], and fixed P/I/D/MOUT/range per output; manual Apply during a run
    appends one heater_changes entry ('fixed_settings')."""
    popups = []
    mod_rel, cls = ht.sup.CCR_MODULES[0]
    mod, g, _root = ht.sup.build_gui(mod_rel, cls)
    monkeypatch.setattr(mod, "messagebox", ht._PopupRecorder(popups))
    sim = ht._LabFormattedLS350(t0=10.0)
    g.save_dir = str(tmp_path)
    g.ctrl_mode_var.set(mod.CTRL_350)
    g._on_ctrl_mode_changed()
    g.pid_mode_var.set("fixed")
    g._on_mode_changed()
    g.entries["target"].delete(0, "end")
    g.entries["target"].insert(0, "25")
    w1 = g.out_widgets[1]
    for k, val in (("p", "25"), ("i", "8"), ("d", "1"), ("mout", "5")):
        w1[k].config(state="normal")
        w1[k].delete(0, "end")
        w1[k].insert(0, val)
    w1["range_var"].set(mod.range_label(4, 25.0))
    g.ls350.rm = g.ls340.rm = ht.RM(s350=sim)
    g.ls350._sleep = lambda s: None
    g.logs, g.status = [], []
    g.log = g.logs.append
    g._set_status = lambda text, color=None: g.status.append(text)
    g._schedule_poll = lambda ms: None
    g.ls350.connect("GPIB0::12::INSTR")
    g._read_heater_setup(quiet=True)

    g.start_ramp()
    assert g.is_running, g.logs
    _main_p, diag_p, meta_p = _find_run_files(tmp_path)

    # Check metadata on disk BEFORE finish()
    pre = json.loads(Path(meta_p).read_text(encoding="utf-8"))
    hs = pre["heater_settings"]
    assert hs["mode"] == "fixed"
    assert hs["preset"] is None
    assert hs["zones"] == []
    assert hs["fixed"] == {"out1": {"P": 25.0, "I": 8.0, "D": 1.0, "MOUT": 5.0, "range": 4}}
    assert pre["heater_changes"] == []

    # Manual Apply of fixed settings during run -> one heater_changes entry ('fixed_settings')
    for k, val in (("p", "12"), ("i", "5"), ("d", "0.5"), ("mout", "2")):
        w1[k].config(state="normal")
        w1[k].delete(0, "end")
        w1[k].insert(0, val)
    w1["range_var"].set(mod.range_label(5, 25.0))
    g._apply_fixed_live()

    mid = json.loads(Path(meta_p).read_text(encoding="utf-8"))
    assert len(mid["heater_changes"]) == 1
    assert mid["heater_changes"][0]["what"] == "fixed_settings"
    assert mid["heater_changes"][0]["outputs"] == {
        "out1": {"P": 12.0, "I": 5.0, "D": 0.5, "MOUT": 2.0, "range": 5}
    }

    g._monitoring_tick()
    g.stop_ramp()

    post = json.loads(Path(meta_p).read_text(encoding="utf-8"))
    assert post["end_time"] and post["end_status"] and "running" not in post["end_status"]
    assert post["heater_settings"] == hs
    assert post["heater_changes"] == mid["heater_changes"]

    dh, drows = _diag_table(diag_p)
    assert float(drows[-1][dh.index("Active_P")]) == pytest.approx(12.0)
    assert float(drows[-1][dh.index("Active_I")]) == pytest.approx(5.0)
    assert float(drows[-1][dh.index("Active_D")]) == pytest.approx(0.5)
    assert float(drows[-1][dh.index("Active_MOUT_pct")]) == pytest.approx(2.0)


def test_slow_disk_is_waited_for_once(monkeypatch):
    """A disk that needs 5 s for each write but never fails: one warning, no further
    writes during the run, and the entries stay in memory for the end of the run."""
    mod = ht._load(ALL_10_HEATING[0]) if hasattr(ht, "_load") else __import__(
        "parameter_api_test_support").load_with_fake_tk(ALL_10_HEATING[0])
    clock = [100.0]
    monkeypatch.setattr(mod.time, "monotonic", lambda: clock[0])

    class Meta:
        path, data, writes = "x.json", {}, 0

        def update(self, **_kw):
            self.writes += 1
            clock[0] += 5.0
            return None

    meta = Meta()
    warns = [mod.record_heater_change(meta, float(k), "zone", zone=k) for k in range(20)]
    assert meta.writes == 1 and len(meta.data["heater_changes"]) == 20
    assert "took 5.0 s" in warns[0] and warns[1:] == [None] * 19


def test_ramp_rate_change_is_recorded():
    """Once per change that was sent, in every program with the option."""
    for rel in ALL_10_HEATING:
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), rel), encoding="utf-8") as f:
            src = f.read()
        want = 0 if "Step_Frequency" in rel else 1
        assert src.count('self._note_heater_change("ramp_rate", ') == want, rel
        if want:
            body = src[src.index("def _apply_ramp_rate_change"):]
            body = body[:body.index('self._note_heater_change("ramp_rate", ')]
            lines = body.rstrip().split("\n")
            assert "Ramp rate changed" in lines[-2] and "abs(new_rate - old_rate)" in lines[-1], rel
